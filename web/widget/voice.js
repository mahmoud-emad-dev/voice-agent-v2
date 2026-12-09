// Voice for the widget: one connection to the agent's voice socket, the microphone in and
// the model's voice out. The widget owns the screen; this module tells it what happens
// through `on` callbacks: state, heard, said, tool, ui, interrupted, turn_done, closed, error.
//
// Audio. The microphone runs with the browser's echo cancellation, noise suppression and
// gain control; it streams all the time while voice is on (silence included: the provider
// stops listening when audio stops), as 100 ms frames of 16 kHz PCM. When the browser
// cannot cancel echo (the track says so), the microphone is muted while the agent speaks
// (half duplex): the agent then cannot be interrupted by voice, but never by itself either.
//
// Barge-in. The server says when the visitor interrupted (the provider's turn detection, or
// the application's own when the site sets it); the player then drops everything queued at
// once. With the application's, "hold" pauses the agent as soon as speech starts and
// "release" resumes it if that speech was not a takeover. Timings measured here, on the
// visitor's side, are sent back once per turn ("metric"): end of speech to first sound,
// interruption to silence. "Speech" here is a simple level detector: enough for timing,
// not a turn detector.
//
// While the visitor speaks. The page shows that it hears them at once: the microphone's level
// ("level", ten times a second) and when speech starts and stops ("speech"). The provider
// says what it heard only after the turn ends (gemini-4-live: one piece, about a second
// after the visitor stops), so where the browser can listen to this same microphone track
// (Chrome's SpeechRecognition.start(track)) its own words fill a caption as the visitor
// speaks ("caption"). They are shown only; the provider's words replace them and are the
// ones stored. A server that streams the visitor's words itself sends "partial" (the words so
// far, each replacing the last); from the first one the browser's recognizer is stopped for
// the session: one source of live words, and the same on every phone.
//
// On native Live over the socket, PCM, transcript anchors and worklet positions share
// a turn-scoped source-sample clock. Other transports retain the start-only gate.

const HEARD_WAIT_MS = 4000; // the most anything waits for a turn to be heard (a stalled player)
const TURNS_KEPT = 24; // how many turns' "heard" state is remembered (late ui messages)

// Per Live model, measured: 3.8 plays 1.05x faster and
// sends its text ahead of its audio; 4 Live plays as sent and sends its text after it.
// `lead`: seconds queued before a reply starts. 3.8 sends its audio closer to real time, and
// 1.05x playback eats the rest of the margin: with the default 0.3 s it ran dry mid-reply in
// 16 of 34 turns, against 2 of 92 on 4 Live.
const MODEL_VOICE = {
  "gemini-3.8-live": { speed: 1.05, paceCaptions: true, lead: 0.6 },
  "gemini-4-live": { speed: 1 },
};
// The device, not the window's width: a narrow desktop window keeps its volume.
const IS_PHONE = navigator.userAgentData?.mobile ?? /Android.*Mobile|iPhone|iPod/.test(navigator.userAgent);
const CHARS_PER_S = 14; // a first guess at spoken Arabic's pace, until a reply has measured it
const SPEECH_RMS = 0.02; // frame level above which the microphone hears speech
const SILENCE_MS = 600; // speech ended after this much quiet
const CUE_EVERY_MS = 2200;
const MAX_QUEUED_BYTES = 32000; // one second of 16 kHz 16-bit audio
// A dropped connection may be a release restarting the service: keep asking for a ticket
// this long (beyond a restart's few seconds), with growing pauses, before giving up.
const RECONNECT_FOR_MS = 30000;
// A dead link (a phone that changed network) closes nothing: neither side hears of it, and
// the microphone's backlog would flood the server when it comes back. The widget pings; once
// the server has answered one (it may not know "ping"), a ping left without any frame for
// DEAD_LINK_MS gives the socket up and reconnects. Timed from the ping, not from the last
// frame, so a background tab's slowed timers never make a live link look dead.
const PING_MS = 2000;
const DEAD_LINK_MS = 6000;
const MIC = { echoCancellation: true, noiseSuppression: true, autoGainControl: true, channelCount: 1 };

/** Persian yeh and kaf, which a model's Arabic transcript sometimes carries, as Arabic letters. */
function arabicLetters(text) {
  return text.replace(/\u06CC/g, "\u064A").replace(/\u06A9/g, "\u0643");
}

export class VoiceLink {
  constructor(api, base, on) {
    this.api = api;
    this.base = base; // the widget's own folder: the worklet is beside it
    this.on = on;
    this.socket = null;
    this.ctx = null;
    this.stream = null;
    this.state = "off";
    this.muted = false;
    this.closedReason = null;
    this.reconnects = 0;
    this.captions = null;
    this.audioTurn = null; // the turn whose audio arrived last
    this.turnSound = new Map(); // turn id -> "heard" | "ended" | "cut"
    this.heardWaits = []; // {turn, resolve}
    this.replies = new Map();
    this.clockEvents = [];
    this.timedReplies = false;
    this.typed = false; // the server takes typed words into this conversation (its "ready" says)
  }

  /** Resolves when the visitor starts hearing this turn: "heard", "ended" (it had no audio) or
   * "cut" (interrupted or voice closed first). Never waits more than HEARD_WAIT_MS. */
  whenHeard(turn) {
    if (!turn || !this.active) return Promise.resolve("ended");
    const known = this.turnSound.get(turn);
    if (known) return Promise.resolve(known);
    return new Promise((resolve) => {
      const wait = { turn, resolve };
      this.heardWaits.push(wait);
      setTimeout(() => {
        if (!this.heardWaits.includes(wait)) return;
        this.heardWaits = this.heardWaits.filter((w) => w !== wait);
        resolve(this.timedReplies ? "timeout" : "ended");
        if (!this.timedReplies) this.markTurn(turn, "ended");
      }, HEARD_WAIT_MS);
    });
  }

  markTurn(turn, sound) {
    if (!turn || this.turnSound.has(turn)) return;
    this.turnSound.set(turn, sound);
    if (this.turnSound.size > TURNS_KEPT) this.turnSound.delete(this.turnSound.keys().next().value);
    const ready = this.heardWaits.filter((w) => w.turn === turn);
    this.heardWaits = this.heardWaits.filter((w) => w.turn !== turn);
    ready.forEach((w) => w.resolve(sound));
  }

  get active() {
    return this.state !== "off";
  }

  async start({ sessionId, page, shopCart }) {
    if (this.active) return;
    this.setState("connecting");
    this.closedReason = null;
    this.reconnects = 0;
    this.wasReady = false;
    this.serverPartials = false;
    this.start_ = { page, shopCart };
    try {
      await this.openAudio();
    } catch (error) {
      this.fail(error?.name === "NotAllowedError" ? "mic_denied" : "mic_unavailable");
      return;
    }
    await this.connect(sessionId);
  }

  /** Visitor's stop: the server ends the session and answers "closed". */
  stop() {
    if (!this.active) return;
    this.send({ type: "stop" });
    this.closedReason = "visitor";
    this.shutdown("visitor");
  }

  /** Typed words into the live conversation, answered like spoken ones; voice stays on. Only
   * when the server announced it takes them: it cuts a reply being spoken the way speech does
   * ("interrupted") and sends the words back as "heard", so they show once, in order. */
  type(text) {
    if (!this.typed || this.socket?.readyState !== WebSocket.OPEN) return false;
    this.send({ type: "text", text });
    return true;
  }

  mute(muted) {
    this.muted = muted;
    if (muted) this.send({ type: "mic_pause" });
    this.on.state?.(this.state, { muted });
  }

  // ---- connection ------------------------------------------------------------------------

  /** What opens a connection: a ticket for the voice socket. */
  issue(sessionId) {
    return this.api.voiceTicket(sessionId);
  }

  async connect(sessionId) {
    let issued = await this.issue(sessionId);
    const until = Date.now() + RECONNECT_FOR_MS;
    for (let wait = 1000; this.state === "reconnecting" && issued.retryable; wait = Math.min(wait * 2, 5000)) {
      if (Date.now() + wait > until) break;
      await new Promise((resolve) => setTimeout(resolve, wait));
      if (this.state !== "reconnecting") return; // the visitor stopped meanwhile
      issued = await this.issue(sessionId);
    }
    if (!this.active) return;
    if (issued.code) return this.fail(issued.code);
    await this.open(issued);
  }

  open(issued) {
    const socket = new WebSocket(issued.url);
    socket.binaryType = "arraybuffer";
    this.socket = socket;
    socket.onopen = () => {
      this.watchLink(socket);
      const start = { type: "start", ticket: issued.ticket };
      if (this.start_.page) start.page = this.start_.page;
      if (this.start_.shopCart) start.shop_cart = this.start_.shopCart;
      if (this.api.voiceMode) start.mode = this.api.voiceMode;
      socket.send(JSON.stringify(start));
    };
    socket.onmessage = ({ data }) => {
      this.unanswered = undefined; // the link is alive
      if (typeof data === "string") this.message(JSON.parse(data));
      else this.play(data);
    };
    socket.onclose = () => this.lost(socket);
  }

  watchLink(socket) {
    clearInterval(this.pinger);
    this.unanswered = undefined;
    this.pongs = false;
    this.pinger = setInterval(() => {
      if (socket !== this.socket) return clearInterval(this.pinger);
      const now = performance.now();
      if (this.pongs && this.unanswered !== undefined && now - this.unanswered > DEAD_LINK_MS) {
        clearInterval(this.pinger);
        this.lost(socket);
        socket.close();
        return;
      }
      this.unanswered ??= now;
      this.send({ type: "ping" });
    }, PING_MS);
  }

  /** The socket closed, or its link died: reconnect on the same conversation, or give up. */
  lost(socket) {
    if (socket !== this.socket || !this.active) return;
    // The socket dropped without "closed": open a new one on the same conversation.
    if (!this.closedReason && this.sessionId && this.reconnects < 2) {
      // The reply in flight is cut (its rest never comes) and silenced. The network made
      // that silence, not the visitor: the turn's timings are dropped, not reported with
      // the next turn as an interruption.
      if (this.timedReplies) {
        this.cutPlayback();
        this.player?.port.postMessage({ type: "flush", at: performance.now() });
      }
      this.timing = {};
      this.reconnects += 1;
      this.socket = null; // its own close, if it ever comes, is not a second loss
      this.setState("reconnecting");
      setTimeout(() => this.connect(this.sessionId), 400 * this.reconnects);
      return;
    }
    this.shutdown(this.closedReason || "network");
  }

  message(msg) {
    switch (msg.type) {
      case "ready":
        this.sessionId = msg.session_id;
        this.wasReady = true;
        this.inputRate = msg.input_rate;
        this.outputRate = msg.output_rate;
        this.waitCueMs = msg.wait_cue_ms ?? 900;
        this.typed = msg.typed === true;
        // Per connection (a fallback model opens a new one), by the model it runs: the speed its
        // voice plays at, pitch kept (the player stretches it), and whether its words arrive
        // long before its audio (3.8 Live: a whole reply's text in about 2 s) and are paced to
        // the audio instead of shown at once. No model named: as sent, anchored where they
        // arrive (as before).
        const voice = MODEL_VOICE[String(msg.model || "").replace(/^models\//, "")] || {};
        this.player?.port.postMessage({ type: "speed", speed: voice.speed ?? 1, lead: voice.lead });
        this.paceCaptions = voice.paceCaptions === true;
        this.setVolume(IS_PHONE ? 10 ** ((msg.phone_gain_db ?? 0) / 20) : 1);
        // The native session advertises the tool-wait cue; cascade does not.
        this.timedReplies = !!this.socket && msg.wait_cue_ms != null;
        this.reconnects = 0;
        this.on.ready?.(msg);
        this.setState("listening");
        if (!this.captions && !this.serverPartials) this.startCaptions();
        break;
      case "state":
        if (msg.state === "speaking") {
          this.audioTurn = msg.turn_id || null;
          if (this.timedReplies) this.reply(this.audioTurn);
          else if (this.playing) this.markTurn(this.audioTurn, "heard"); // right behind the last reply
          this.setState("speaking");
        }
        else if (msg.state === "reconnecting") this.setState("reconnecting");
        break;
      case "heard":
        // The provider's words replace the caption. The recognizer starts over for the next
        // turn: its results are a short window it keeps rewriting (none final), which runs on
        // across turns, so they cannot be split by index.
        this.captions?.abort();
        this.on.heard?.(msg.text);
        break;
      case "partial":
        if (!this.serverPartials) {
          this.serverPartials = true;
          this.stopCaptions();
        }
        if (typeof msg.text === "string" && msg.text.trim()) this.on.caption?.(msg.text.trim());
        break;
      case "greeting": // the next spoken turn is the site's greeting (shown once, as its card)
        this.on.greeting?.();
        break;
      case "said":
        if (this.timedReplies) {
          const r = this.reply(msg.turn_id);
          const text = this.paceCaptions ? arabicLetters(msg.text) : msg.text;
          const anchor = this.paceCaptions ? this.pacedAnchor(r, text) : r.received;
          r.words.push({ text, anchor });
          this.on.anchored?.(msg.turn_id, text, anchor);
          this.reveal(r);
        } else this.on.said?.(this.paceCaptions ? arabicLetters(msg.text) : msg.text, msg.turn_id);
        break;
      case "tool":
        this.toolProgress(msg);
        this.on.tool?.(msg);
        break;
      case "ui":
        if (this.timedReplies) this.reply(msg.turn_id);
        this.on.ui?.(msg);
        break;
      case "pong":
        this.pongs = true;
        break;
      case "execution": // demonstration deployments only
        this.on.execution?.(msg);
        break;
      case "interrupted":
        this.markTurn(msg.turn_id, "cut");
        if (this.timedReplies) this.cutPlayback(msg.turn_id);
        this.interrupted();
        this.on.interrupted?.(msg);
        break;
      case "hold":
        this.timing.interruptedAt = performance.now();
        this.player?.port.postMessage({ type: "hold", at: this.timing.interruptedAt });
        break;
      case "release":
        this.timing.interruptedAt = this.timing.silentAt = undefined; // not an interruption
        this.player?.port.postMessage({ type: "release" });
        break;
      case "turn_done":
        if (this.timedReplies) {
          const r = this.reply(msg.turn_id);
          r.done = true;
          if (msg.interrupted && !r.cut) {
            this.cutPlayback(msg.turn_id);
            this.interrupted();
          }
          if (r.received && !r.cut) this.player?.port.postMessage({ type: "end", turn: r.turn, timed: true });
          else this.markTurn(r.turn, r.cut ? "cut" : "ended");
          if (!r.cut) this.on.anchoredEnd?.(r.turn, r.received);
          this.endCue();
          this.report(r.turn);
          this.on.turn_done?.(msg);
          this.reveal(r);
          this.finishReply(r);
          break;
        }
        this.player?.port.postMessage({ type: "end" }); // play the reply's tail without waiting
        this.endCue();
        this.report(msg.turn_id);
        if (msg.interrupted) this.markTurn(msg.turn_id, "cut");
        else if (msg.turn_id !== this.audioTurn) this.markTurn(msg.turn_id, "ended"); // no audio
        this.on.turn_done?.(msg);
        if (this.state === "speaking" && !this.playing) this.setState("listening");
        break;
      case "error":
        this.closedReason = msg.code;
        this.on.error?.(msg.code, msg.retryable);
        break;
      case "closed":
        // A release restarts the service: the connection drops next and is opened again on
        // the same conversation (tickets are retried through the restart), as after a drop.
        if (msg.reason === "shutdown" && this.wasReady && this.reconnects < 2) break;
        this.closedReason = msg.reason;
        this.shutdown(msg.reason);
        break;
    }
  }

  /** The visitor's page moved: the server hears it now, and a reconnect starts from it
   * (not from the page voice began on). */
  pageMoved(page) {
    if (this.start_) this.start_.page = page;
    this.send({ type: "page", page });
  }

  send(msg) {
    if (this.socket?.readyState === WebSocket.OPEN) this.socket.send(JSON.stringify(msg));
  }

  fail(code) {
    this.on.error?.(code, false);
    this.shutdown(code);
  }

  shutdown(reason) {
    if (!this.active) return;
    clearInterval(this.pinger);
    this.endCue();
    if (this.timedReplies) this.cutPlayback();
    this.stopCaptions();
    const socket = this.socket;
    this.socket = null;
    if (socket && socket.readyState <= WebSocket.OPEN) socket.close();
    document.removeEventListener("visibilitychange", this.onVisible);
    this.stream?.getTracks().forEach((t) => t.stop());
    this.ctx?.close();
    this.ctx = this.stream = this.source = this.mic = this.player = this.outMeter = null;
    this.micRms = 0;
    this.speaking = false;
    this.state = "off";
    const waits = this.heardWaits;
    this.heardWaits = [];
    waits.forEach((w) => w.resolve("cut"));
    this.turnSound.clear();
    this.audioTurn = null;
    this.latestReply = null;
    this.replies.clear();
    this.on.closed?.(reason);
  }

  setState(state) {
    this.state = state;
    this.on.state?.(state, { muted: this.muted });
  }

  // ---- audio -----------------------------------------------------------------------------

  async openAudio() {
    this.stream = await navigator.mediaDevices.getUserMedia({ audio: MIC });
    const settings = this.stream.getAudioTracks()[0].getSettings();
    this.echoCancellation = settings.echoCancellation === true;
    this.ctx = new AudioContext({ latencyHint: "interactive" });
    await this.ctx.resume(); // started by the visitor's click
    await this.ctx.audioWorklet.addModule(new URL("voice-worklet.js", this.base).href);
    this.source = this.ctx.createMediaStreamSource(this.stream);
    this.mic = new AudioWorkletNode(this.ctx, "vagent-mic");
    const sink = this.ctx.createGain();
    sink.gain.value = 0; // keeps the mic node running without playing it back
    this.source.connect(this.mic).connect(sink).connect(this.ctx.destination);
    this.watchMic();
    document.addEventListener("visibilitychange", this.onVisible);
    this.player = new AudioWorkletNode(this.ctx, "vagent-player", { numberOfInputs: 0, outputChannelCount: [1] });
    // The player's own output, before the phone volume, so the orb moves the same everywhere
    // (WebRTC sets agentRms instead).
    this.outMeter = this.ctx.createAnalyser();
    this.outMeter.fftSize = 512;
    this.volume = this.ctx.createGain();
    this.player.connect(this.outMeter).connect(this.volume).connect(this.ctx.destination);
    this.micRms = 0;
    this.mic.port.onmessage = ({ data }) => this.micFrame(data);
    this.player.port.onmessage = ({ data }) => this.playerEvent(data);
    this.playing = false;
    this.timing = {};
  }

  // Phones take the microphone away while voice is on: another app or a call takes it, the
  // screen locks, a one-time permission runs out (the track ends), and the audio context is
  // suspended in the background. Voice stays on: the context is resumed and an ended track
  // asked for again as soon as the page is visible (a hidden page cannot ask).
  watchMic() {
    this.stream.getAudioTracks()[0].onended = () => this.recoverMic();
    this.ctx.onstatechange = () => this.recoverMic();
  }

  onVisible = () => this.recoverMic();

  async recoverMic() {
    if (!this.ctx || document.visibilityState !== "visible") return;
    if (this.ctx.state !== "running" && this.ctx.state !== "closed") this.ctx.resume().catch(() => {});
    if (this.stream?.getAudioTracks()[0]?.readyState !== "ended" || this.reacquiring) return;
    this.reacquiring = true;
    try {
      const stream = await navigator.mediaDevices.getUserMedia({ audio: MIC });
      if (!this.ctx) return stream.getTracks().forEach((t) => t.stop()); // stopped meanwhile
      this.source.disconnect();
      this.stream = stream;
      this.source = this.ctx.createMediaStreamSource(stream);
      this.source.connect(this.mic);
      this.watchMic();
      if (this.captions) {
        this.stopCaptions();
        this.startCaptions();
      }
    } catch (error) {
      this.fail(error?.name === "NotAllowedError" ? "mic_denied" : "mic_unavailable");
    } finally {
      this.reacquiring = false;
    }
  }

  micFrame({ pcm, rms }) {
    if (!this.active) return; // frames still queued when voice ended: nobody is listening
    const now = performance.now();
    const speech = rms > SPEECH_RMS;
    const live = !this.muted && this.state !== "connecting" && this.state !== "reconnecting";
    if (speech) {
      if (!this.speaking) {
        this.speaking = true;
        if (this.playing) this.timing.bargeSpeech ??= now;
        if (live) this.on.speech?.(true, this.playing);
      }
      this.lastSpeech = now;
    } else if (this.speaking && now - this.lastSpeech > SILENCE_MS) {
      this.speaking = false;
      this.timing.speechEnd = this.lastSpeech;
      this.on.speech?.(false, this.playing);
    }
    this.micRms = live ? rms : 0;
    this.on.level?.(this.micRms);
    if (!live) return;
    // Half duplex without echo cancellation: silence instead of the agent's own voice.
    const out = !this.echoCancellation && this.playing ? new ArrayBuffer(pcm.byteLength) : pcm;
    const socket = this.socket;
    // After a network stall, frames queue in the socket; sent all at once they would be
    // faster than speech (the server closes such a connection). Old audio is useless
    // anyway: drop frames while more than about a second is waiting.
    if (socket?.readyState === WebSocket.OPEN && socket.bufferedAmount < MAX_QUEUED_BYTES) socket.send(out);
  }

  /** How loud the agent's voice plays: 1 is as sent. */
  setVolume(gain) {
    if (this.volume) this.volume.gain.value = gain;
  }

  /** Levels now (RMS): the visitor's microphone and the agent's voice. */
  levels() {
    let agent = this.agentRms;
    if (agent === undefined && this.outMeter) {
      const buf = (this.levelBuf ??= new Float32Array(this.outMeter.fftSize));
      this.outMeter.getFloatTimeDomainData(buf);
      let sum = 0;
      for (const v of buf) sum += v * v;
      agent = Math.sqrt(sum / buf.length);
    }
    return { mic: this.muted ? 0 : this.micRms || 0, agent: agent || 0 };
  }

  play(buffer) {
    this.endCue();
    const data = { type: "pcm", pcm: buffer, rate: this.outputRate || 24000 };
    if (this.timedReplies) {
      const r = this.reply(this.audioTurn);
      if (r.cut || r.drained) return;
      Object.assign(data, { turn: r.turn, start: r.received, timed: true });
      r.received += Math.floor(buffer.byteLength / 2);
    }
    this.player?.port.postMessage(data, [buffer]);
  }

  reply(turn) {
    if (!this.replies.has(turn)) {
      this.replies.set(turn, { turn, received: 0, played: -1, words: [] });
      this.latestReply = turn;
      this.on.replyStart?.(turn);
      for (const [id, r] of this.replies) {
        if (this.replies.size <= TURNS_KEPT) break;
        if (id !== turn && r.finished) this.replies.delete(id);
      }
    }
    return this.replies.get(turn);
  }

  /** Where words that arrive ahead of their audio are shown: after the words before them have
   * had the time they take to say (this voice's pace, learnt from each finished reply), and
   * never before the audio received so far. Positions are source samples, so the playback
   * speed does not change them. */
  pacedAnchor(r, text) {
    const rate = this.outputRate || 24000;
    this.samplesPerChar ??= rate / CHARS_PER_S;
    r.chars = (r.chars || 0) + text.length;
    r.pacedAt = Math.max(r.received, r.pacedAt ?? 0);
    const anchor = r.pacedAt;
    r.pacedAt += text.length * this.samplesPerChar;
    return anchor;
  }

  reveal(r) {
    if (r.cut) return;
    // Paced words never wait for the turn's end (3.8 holds it back about as long as the audio):
    // once the reply has played out, whatever is left shows.
    const out = this.paceCaptions ? r.drained || (r.done && !r.received) : r.done && (!r.received || r.drained);
    const position = out ? Infinity : r.played;
    while (r.words.length && r.words[0].anchor <= position) {
      this.on.said?.(r.words.shift().text, r.turn, true);
    }
  }

  finishReply(r) {
    if (r.finished || !r.done || !(r.drained || r.cut || !r.received)) return;
    r.finished = true;
    if (this.paceCaptions && r.drained && !r.cut && r.chars > 20) {
      // Learn this voice's pace (source samples per character), smoothed, within sane bounds.
      const measured = Math.min(3200, Math.max(700, r.received / r.chars));
      this.samplesPerChar = 0.7 * this.samplesPerChar + 0.3 * measured;
    }
    this.on.replyFinished?.(r.turn);
  }

  cutPlayback(turn) {
    clearTimeout(this.clockTimer);
    this.clockEvents.length = 0;
    for (const r of this.replies.values()) {
      if (r.finished) continue;
      // Keep the interrupted reply in chat, but never send unreached deltas to live captions.
      if (r.turn === turn) {
        for (const { text } of r.words) this.on.said?.(text, r.turn, true, false);
      }
      r.cut = true;
      r.words.length = 0;
      this.markTurn(r.turn, "cut");
    }
    this.markTurn(turn, "cut");
  }

  schedulePosition(data, at) {
    const last = this.clockEvents.at(-1)?.at ?? at;
    this.clockEvents.push({ data, at: Math.max(at, last) });
    if (this.clockEvents.length === 1) this.advanceClock();
  }

  advanceClock() {
    while (this.clockEvents[0]?.at <= performance.now()) {
      const { data } = this.clockEvents.shift();
      const r = this.replies.get(data.turn);
      if (!r || r.cut || r.drained) continue;
      r.played = data.played;
      if (data.type === "started") this.markTurn(r.turn, "heard");
      if (data.type === "drained") r.drained = true;
      this.reveal(r);
      this.on.playback?.(r.turn, r.played, data.type === "drained", !!data.final);
      this.finishReply(r);
    }
    if (this.clockEvents.length) {
      this.clockTimer = setTimeout(() => this.advanceClock(), this.clockEvents[0].at - performance.now());
    }
  }

  interrupted() {
    // Already silent since "hold": the interruption began there.
    if (this.timing.interruptedAt === undefined) this.timing.interruptedAt = performance.now();
    this.player?.port.postMessage({ type: "flush", at: this.timing.interruptedAt });
  }

  /** The audio thread's clock to the page's, plus the device's output delay: when it is heard. */
  heardAt(audioTime) {
    const ctx = this.ctx;
    const lag = ((ctx.outputLatency || 0) + (ctx.baseLatency || 0)) * 1000;
    return performance.now() - (ctx.currentTime - audioTime) * 1000 + lag;
  }

  playerEvent(data) {
    if (!this.ctx) return;
    const timed = this.timedReplies && ["started", "position", "drained"].includes(data.type);
    if (timed) this.schedulePosition(data, this.heardAt(data.at));
    if (data.type === "started" || data.type === "resumed") {
      this.playing = true;
      this.buffering = false;
      if (!timed && data.type === "started") this.markTurn(this.audioTurn, "heard");
      const heard = this.heardAt(data.at);
      if (this.timing.speechEnd && this.timing.firstSound === undefined) {
        this.timing.firstSound = heard;
      }
      this.setState("speaking");
    } else if (data.type === "drained") {
      this.playing = false;
      this.buffering = false;
      // The server holds the microphone back while the agent may still be heard: this tells
      // it when the agent's audio really ended (the room plays behind what was sent).
      this.send({ type: "drained" });
      if (this.state === "speaking") this.setState("listening");
    } else if (data.type === "underrun") {
      // The agent's audio came late and the player paused to refill: counted per turn.
      this.timing.underruns = (this.timing.underruns || 0) + 1;
      this.buffering = true; // until it resumes: the highlight's visual advance waits too
      this.leadMs = Math.round(data.lead * 1000);
    } else if (data.type === "flushed") {
      // The first silence counts: a takeover's flush after a hold is not the moment it fell silent.
      // Only an interruption is timed (a reconnect's flush has none).
      const t = this.timing;
      if (t.interruptedAt !== undefined && t.silentAt === undefined) t.silentAt = this.heardAt(data.at);
      this.playing = false;
      this.buffering = false;
      // A reconnect also flushes the old audio; its confirmation must not stop ticket retries.
      if (this.state !== "reconnecting") this.setState("listening");
      if (this.pendingReport) this.flushReport();
    }
  }

  /** The browser's timings for the turn that ended, to the server's records. */
  report(turnId) {
    const t = this.timing || {};
    if (t.interruptedAt !== undefined && t.silentAt === undefined && this.ctx) {
      // The audio thread has not confirmed silence yet: report when it does (or soon).
      this.pendingReport = turnId;
      setTimeout(() => this.pendingReport === turnId && this.flushReport(), 1000);
      return;
    }
    const ms = (a, b) => (a !== undefined && b !== undefined && b >= a ? Math.round(b - a) : undefined);
    this.send({
      type: "metric",
      turn_id: turnId,
      speech_end_to_playback_ms: ms(t.speechEnd, t.firstSound),
      interrupt_to_silence_ms: ms(t.interruptedAt, t.silentAt),
      speech_to_silence_ms: ms(t.bargeSpeech, t.silentAt),
      echo_cancellation: this.echoCancellation,
      concealed_ms: t.concealedMs,
      concealment_events: t.concealments,
      route: t.route,
      jitter_buffer_ms: t.jitterBufferMs ?? this.leadMs,
      underruns: t.underruns ?? (this.player ? 0 : undefined),
      live_caption: this.captions !== null || this.serverPartials,
    });
    this.timing = {};
  }

  flushReport() {
    const turnId = this.pendingReport;
    this.pendingReport = null;
    const t = this.timing;
    if (t.silentAt === undefined) t.interruptedAt = undefined; // never confirmed: no number
    this.report(turnId);
  }

  // ---- live caption ----------------------------------------------------------------------

  /** The browser's own recognizer on the microphone track, where it takes a track. Without
   * that (Safari, Chrome on Android, older Chrome) it would open a second capture of the
   * microphone, which phones refuse or which stops ours: then there is no caption, only the
   * level. */
  async startCaptions() {
    const Recognizer = globalThis.SpeechRecognition;
    const track = this.stream?.getAudioTracks()[0];
    if (!Recognizer || !("processLocally" in Recognizer.prototype) || !track) return;
    // Chrome on Android has no start(track) (2026-12): it would ignore the track and capture
    // the microphone itself, a second capture beside ours. No caption there.
    if (/Android/i.test(navigator.userAgent)) return;
    const rec = new Recognizer();
    this.captions = rec; // claimed before the await: one recognizer per connection
    rec.lang = this.on.captionLanguage?.() || "ar-SA";
    // On the device when the browser has the language installed there; else its service.
    try {
      const where = await Recognizer.available?.({ langs: [rec.lang], processLocally: true });
      rec.processLocally = where === "available";
    } catch {
      rec.processLocally = false;
    }
    if (this.captions !== rec || !this.active || this.serverPartials) return;
    rec.continuous = true;
    rec.interimResults = true;
    let failures = 0;
    rec.onresult = (event) => {
      let text = "";
      for (const result of event.results) text += result[0].transcript;
      // While the agent speaks the microphone may still carry a trace of its voice: no caption.
      if (text.trim() && (!this.playing || this.speaking)) this.on.caption?.(text.trim());
    };
    rec.onerror = ({ error }) => {
      if (error !== "no-speech" && error !== "aborted") failures += 1;
    };
    // It stops by itself after a while or a long silence: go on while voice is on.
    rec.onend = () => {
      if (this.captions !== rec || !this.active) return;
      if (failures >= 3) return void (this.captions = null); // not allowed here, or no service
      try {
        rec.start(track);
      } catch {
        this.captions = null;
      }
    };
    try {
      rec.start(track);
    } catch {
      this.captions = null;
    }
  }

  stopCaptions() {
    const captions = this.captions;
    this.captions = null; // first: its "end" then does not start it again
    captions?.abort();
  }

  // ---- spoken wait -----------------------------------------------------------------------

  /** The cue is for a tool that is still running: one that finished (in a few hundred ms,
   * the usual case) ends it, even while the model has not spoken yet. Before, a cue started
   * `waitCueMs` after any tool began and rang until the reply's audio came, so nearly every
   * tool turn rang while the visitor was waiting. Several tools may run at once. */
  toolProgress(msg) {
    this.running = Math.max(0, (this.running || 0) + (msg.status === "started" ? 1 : -1));
    if (msg.status === "started") {
      if (!this.cueTimer && !this.cueEvery) this.cueTimer = setTimeout(() => this.startCue(), this.waitCueMs);
    } else if (!this.running) this.endCue();
  }

  /** A tool is taking a while: show it and play a quiet tone now and then. No words. */
  startCue() {
    if (!this.ctx || this.playing) return;
    this.setState("checking");
    const tone = () => {
      const ctx = this.ctx;
      if (!ctx) return;
      const osc = ctx.createOscillator();
      const gain = ctx.createGain();
      osc.frequency.value = 660;
      gain.gain.setValueAtTime(0.0001, ctx.currentTime);
      gain.gain.exponentialRampToValueAtTime(0.04, ctx.currentTime + 0.03);
      gain.gain.exponentialRampToValueAtTime(0.0001, ctx.currentTime + 0.18);
      osc.connect(gain).connect(ctx.destination);
      osc.start();
      osc.stop(ctx.currentTime + 0.2);
    };
    tone();
    this.cueEvery = setInterval(tone, CUE_EVERY_MS);
  }

  endCue() {
    clearTimeout(this.cueTimer);
    clearInterval(this.cueEvery);
    this.cueTimer = this.cueEvery = null;
    this.running = 0; // a turn that ended or spoke: no tool of it is waited on any more
    if (this.state === "checking") this.setState("listening");
  }
}
