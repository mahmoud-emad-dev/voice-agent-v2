// Audio thread for voice: two small processors, loaded with audioWorklet.addModule().
//
// "vagent-mic": the microphone, resampled to 16 kHz, as 16-bit PCM frames of 100 ms, with
// the frame's level so the page can tell speech from silence without a second pass.
//
// "vagent-player": the model's 24 kHz 16-bit PCM, resampled to the device rate and played
// from a queue. "flush" empties the queue at once (barge-in): the next render quantum
// (about 3 ms) is silent, and the player says when that happened. "hold" pauses it the same
// way but keeps the queue (speech started, the server has not decided yet); "release" goes
// on from where it stopped.
//
// Jitter buffer. The provider sends speech only ~1.13x faster than it plays (measured: 11.1 s
// of audio over 9.8 s), so a player that starts on the first chunk runs dry at the smallest
// network or main-thread delay, and the voice cuts in and out. A reply starts once `lead`
// seconds are queued; if it still runs dry, the player waits for `lead` again (one short
// pause, not a stutter) and keeps a longer lead for the rest of the session. While it waits
// the agent is still speaking (a slow network, not the end of the reply): the page keeps
// showing it, and the server keeps the echo guard, for up to STALL_S. "end" (the
// turn is complete) plays whatever is left at once. A wait mid-reply is not the end of the
// reply: "drained" is said only when the reply has played out (or nothing came for STALL_S).
//
// Linear resampling is enough for speech here: the provider's own models are robust to it
// and it costs nothing on a phone.

const MIC_RATE = 16000;
const LEAD_S = 0.3; // queued before a reply starts
const LEAD_STEP_S = 0.2; // added after each run-dry
const MAX_LEAD_S = 1.5;
const STALL_S = 8; // waiting this long with nothing coming: the reply is over
const FRAME = 1600; // 100 ms at 16 kHz

class Mic extends AudioWorkletProcessor {
  constructor() {
    super();
    this.step = sampleRate / MIC_RATE; // device samples per 16 kHz sample
    this.pos = 0; // fractional position in the device stream of the next 16 kHz sample
    this.last = 0; // the previous device sample, to interpolate across render quanta
    this.frame = new Int16Array(FRAME);
    this.filled = 0;
    this.energy = 0;
  }

  process(inputs) {
    const input = inputs[0]?.[0];
    if (!input) return true;
    while (this.pos < input.length) {
      const i = Math.floor(this.pos);
      const frac = this.pos - i;
      const a = i === 0 ? this.last : input[i - 1];
      const b = input[i];
      const s = Math.max(-1, Math.min(1, a + (b - a) * frac));
      this.energy += s * s;
      this.frame[this.filled++] = s < 0 ? s * 0x8000 : s * 0x7fff;
      if (this.filled === FRAME) {
        const pcm = this.frame.buffer.slice(0);
        this.port.postMessage({ pcm, rms: Math.sqrt(this.energy / FRAME) }, [pcm]);
        this.filled = 0;
        this.energy = 0;
      }
      this.pos += this.step;
    }
    this.pos -= input.length;
    this.last = input[input.length - 1];
    return true;
  }
}

class Player extends AudioWorkletProcessor {
  constructor() {
    super();
    this.chunks = []; // Float32Array, at the device rate
    this.offset = 0; // position in chunks[0]
    this.queued = 0; // samples waiting to play
    this.lead = LEAD_S;
    this.waiting = true; // filling up to `lead` before playing
    this.waitSince = 0; // audio time the current wait began
    this.ended = false; // the turn is complete: nothing more comes for this reply
    this.inReply = false; // a reply has started and not played out
    this.playing = false; // what the page was last told
    this.flushAsked = null;
    this.held = false;
    this.port.onmessage = ({ data }) => {
      if (data.timed) this.replies ??= [];
      if (this.replies) return this.timedMessage(data);
      if (data.type === "pcm") {
        const chunk = this.resample(new Int16Array(data.pcm), data.rate);
        this.chunks.push(chunk);
        this.queued += chunk.length;
        if (this.waiting && this.queued >= this.lead * sampleRate) this.waiting = false;
      } else if (data.type === "end") {
        this.ended = true;
        this.waiting = false;
      } else if (data.type === "flush") {
        this.chunks = [];
        this.offset = 0;
        this.queued = 0;
        this.waiting = true;
        this.ended = false;
        this.inReply = false;
        this.held = false;
        this.flushAsked = data.at;
      } else if (data.type === "hold") {
        this.held = true;
        this.flushAsked = data.at;
      } else if (data.type === "release") {
        this.held = false;
      }
    };
  }

  resample(pcm, rate) {
    const n = Math.floor((pcm.length * sampleRate) / rate);
    const out = new Float32Array(n);
    const step = rate / sampleRate;
    for (let j = 0; j < n; j++) {
      const x = j * step;
      const i = Math.floor(x);
      const a = pcm[i] / 0x8000;
      const b = (i + 1 < pcm.length ? pcm[i + 1] : pcm[i]) / 0x8000;
      out[j] = a + (b - a) * (x - i);
    }
    return out;
  }

  process(_inputs, outputs) {
    const out = outputs[0][0];
    if (this.replies) return this.playReplies(out);
    let written = 0;
    while (!this.held && !this.waiting && written < out.length && this.chunks.length) {
      const chunk = this.chunks[0];
      const take = Math.min(out.length - written, chunk.length - this.offset);
      out.set(chunk.subarray(this.offset, this.offset + take), written);
      written += take;
      this.offset += take;
      this.queued -= take;
      if (this.offset === chunk.length) {
        this.chunks.shift();
        this.offset = 0;
      }
    }
    out.fill(0, written);
    if (written > 0) this.inReply = true;
    if (!this.chunks.length && !this.waiting) {
      if (this.ended || !this.inReply) {
        this.inReply = false; // played out; the next reply fills up again
      } else {
        // Ran dry mid-reply: the audio came late. Wait for a longer lead before going on.
        this.lead = Math.min(MAX_LEAD_S, this.lead + LEAD_STEP_S);
        this.port.postMessage({ type: "underrun", lead: this.lead, at: currentTime });
      }
      this.ended = false;
      this.waiting = true;
      this.waitSince = currentTime;
    }
    if (this.inReply && this.waiting && currentTime - this.waitSince > STALL_S) this.inReply = false;
    if (this.flushAsked !== null) {
      // currentTime is the audio clock; the page converts it to its own clock.
      this.port.postMessage({ type: "flushed", asked: this.flushAsked, at: currentTime });
      this.flushAsked = null;
    }
    const now = this.inReply && !this.held;
    if (now !== this.playing) {
      this.playing = now;
      this.port.postMessage({ type: now ? "started" : "drained", at: currentTime });
    }
    return true;
  }

  timedMessage(data) {
    if (data.type === "pcm") {
      let reply = this.replies.at(-1);
      if (reply?.turn !== data.turn || !reply) {
        reply = { turn: data.turn, chunks: [], queued: 0, offset: 0, played: 0, waiting: true };
        this.replies.push(reply);
      }
      const pcm = new Int16Array(data.pcm);
      const frames = this.resample(pcm, data.rate);
      if (frames.length) reply.chunks.push({ frames, start: data.start, samples: pcm.length });
      reply.queued += frames.length;
      if (reply.queued >= this.lead * sampleRate) reply.waiting = false;
    } else if (data.type === "end") {
      const reply = this.replies.find((r) => r.turn === data.turn);
      if (reply) reply.ended = true;
    } else if (data.type === "hold" || data.type === "flush") {
      this.held = data.type === "hold";
      if (!this.held) this.replies.length = 0;
      else if (this.replies[0]?.started) this.replies[0].resuming = true;
      this.flushAsked = data.at;
    } else if (data.type === "release") {
      this.held = false;
    }
  }

  playReplies(out) {
    out.fill(0);
    if (this.flushAsked !== null) {
      this.port.postMessage({ type: "flushed", asked: this.flushAsked, at: currentTime });
      this.flushAsked = null;
    }
    if (this.held) return true;
    let written = 0;
    while (written < out.length && this.replies.length) {
      const r = this.replies[0];
      if (r.waiting && !r.ended && (r.waitSince === undefined || currentTime - r.waitSince < STALL_S)) break;
      const at = () => currentTime + written / sampleRate;
      if (r.chunks.length) {
        if (!r.started) {
          r.started = true;
          this.port.postMessage({ type: "started", turn: r.turn, at: at(), played: 0 });
        } else if (r.resuming) {
          r.resuming = false;
          this.port.postMessage({ type: "resumed", turn: r.turn, at: at() });
        }
        const { frames, start, samples } = r.chunks[0];
        const take = Math.min(out.length - written, frames.length - r.offset);
        out.set(frames.subarray(r.offset, r.offset + take), written);
        written += take;
        r.offset += take;
        r.queued -= take;
        // Convert device frames to source samples without accumulating resampling roundoff.
        r.played = start + Math.floor(r.offset * samples / frames.length);
        if (r.offset === frames.length) {
          r.chunks.shift();
          r.offset = 0;
        }
        if (!r.chunks.length || at() >= (r.reportAt ?? 0)) {
          this.port.postMessage({ type: "position", turn: r.turn, at: at(), played: r.played,
                                  final: r.ended && !r.chunks.length });
          r.reportAt = at() + 0.02;
        }
      }
      if (!r.chunks.length) {
        if (r.ended || r.waiting) {
          this.replies.shift();
          this.port.postMessage({ type: "drained", turn: r.turn, at: at(), played: r.played });
        } else {
          r.waiting = r.resuming = true;
          r.waitSince = at();
          this.lead = Math.min(MAX_LEAD_S, this.lead + LEAD_STEP_S);
          this.port.postMessage({ type: "underrun", lead: this.lead, at: at() });
          break;
        }
      }
    }
    return true;
  }
}

registerProcessor("vagent-mic", Mic);
registerProcessor("vagent-player", Player);
