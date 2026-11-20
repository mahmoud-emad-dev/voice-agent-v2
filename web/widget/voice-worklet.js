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
// Linear resampling is enough for speech here: the provider's own models are robust to it
// and it costs nothing on a phone.

const MIC_RATE = 16000;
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
    this.playing = false;
    this.flushAsked = null;
    this.held = false;
    this.port.onmessage = ({ data }) => {
      if (data.type === "pcm") this.chunks.push(this.resample(new Int16Array(data.pcm), data.rate));
      else if (data.type === "flush") {
        this.chunks = [];
        this.offset = 0;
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
    let written = 0;
    while (!this.held && written < out.length && this.chunks.length) {
      const chunk = this.chunks[0];
      const take = Math.min(out.length - written, chunk.length - this.offset);
      out.set(chunk.subarray(this.offset, this.offset + take), written);
      written += take;
      this.offset += take;
      if (this.offset === chunk.length) {
        this.chunks.shift();
        this.offset = 0;
      }
    }
    out.fill(0, written);
    if (this.flushAsked !== null) {
      // currentTime is the audio clock; the page converts it to its own clock.
      this.port.postMessage({ type: "flushed", asked: this.flushAsked, at: currentTime });
      this.flushAsked = null;
    }
    const now = written > 0;
    if (now !== this.playing) {
      this.playing = now;
      this.port.postMessage({ type: now ? "started" : "drained", at: currentTime });
    }
    return true;
  }
}

registerProcessor("vagent-mic", Mic);
registerProcessor("vagent-player", Player);
