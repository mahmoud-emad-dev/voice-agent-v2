// Voice over WebRTC: the same link as the voice socket's (VoiceLink), through a LiveKit room.
// The server makes the room, gives this page a token for it and joins it as the agent; the
// session and its messages are the socket's. What changes is how audio travels:
//
// - In: the microphone track (with the browser's echo cancellation) is published to the
//   room; the level detector still runs here, for timings only.
// - Out: the agent's track plays through an audio element (WebRTC's own jitter buffer and
//   echo reference). The agent pauses, resumes and cuts its own voice ("hold", "release",
//   "interrupted"), so nothing is queued here; a level meter on that track tells when the
//   visitor starts and stops hearing it, for the same timings as the socket's player.
// - Messages: to the agent as data packets, from it as text streams, on topic "vagent".
//
// A start sent while the room's data channel opens can be lost, so it is sent again until
// the agent answers "ready". A room that drops (a release restarts the service and ends
// every room) is replaced by a new one on the same conversation, as a dropped socket is.
// A first room that never gets ready (the LiveKit server cannot be reached from this network,
// its client did not load) ends with "transport_failed": the widget then starts the same
// voice over the socket instead.
//
// Playback quality: WebRTC conceals audio that did not arrive in time (a choppy reply). Its
// receiver counts that; each turn's metric carries the audible part, for the records.

import { VoiceLink } from "./voice.js";

const TOPIC = "vagent";
const SOUND_RMS = 0.01; // the agent's track level above which it is audible
const QUIET_MS = 300; // the agent fell silent after this much quiet
const START_EVERY_MS = 500;

export class LiveKitLink extends VoiceLink {
  issue(sessionId) {
    return this.api.voiceRoom(sessionId);
  }

  async open(issued) {
    let lk;
    try {
      lk = await import(new URL("vendor/livekit-client.esm.mjs", this.base).href);
    } catch {
      return this.fail("transport_failed"); // the client did not load: the socket instead
    }
    // The microphone track outlives a room: a replacement room publishes the same track, so
    // leaving a room must not stop it (LiveKit's default does).
    const room = new lk.Room({ adaptiveStream: false, dynacast: false, stopLocalTrackOnUnpublish: false });
    this.room = room;
    this.joined = false;
    room.registerTextStreamHandler(TOPIC, async (reader) => {
      const msg = JSON.parse(await reader.readAll());
      if (room !== this.room) return;
      if (msg.type === "ready") this.joined = true;
      this.message(msg);
    });
    room.on(lk.RoomEvent.TrackSubscribed, (track, _, who) => {
      if (who.identity === "agent" && track.kind === "audio") this.agentTrack(track);
    });
    room.on(lk.RoomEvent.Disconnected, () => this.dropped(room));
    // The agent leaving (its side failed or gave up) ends the room for this visitor too.
    room.on(lk.RoomEvent.ParticipantDisconnected, (who) => {
      if (who.identity === "agent") this.dropped(room);
    });
    try {
      await room.connect(issued.url, issued.token);
      const mic = this.stream.getAudioTracks()[0];
      this.micPublication = await room.localParticipant.publishTrack(mic, { source: lk.Track.Source.Microphone });
    } catch {
      if (room === this.room) this.dropped(room);
      return;
    }
    const start = { type: "start" };
    if (this.start_.page) start.page = this.start_.page;
    if (this.start_.shopCart) start.shop_cart = this.start_.shopCart;
    if (this.api.voiceMode) start.mode = this.api.voiceMode;
    for (let tries = 0; tries < 30 && room === this.room && !this.joined; tries++) {
      this.send(start);
      await new Promise((resolve) => setTimeout(resolve, START_EVERY_MS));
    }
    if (room === this.room && !this.joined) this.dropped(room); // the agent never answered
  }

  /** The room ended without "closed": a new room on the same conversation. */
  dropped(room) {
    if (room !== this.room || !this.active) return;
    this.room = null;
    if (!this.wasReady) {
      room.disconnect();
      return this.fail("transport_failed");
    }
    this.releaseAgent();
    // A room the agent left may still be connected. disconnect() stops local tracks by
    // default (stopLocalTrackOnUnpublish does not apply to it): keep the microphone alive,
    // or the replacement room publishes an ended track and the agent hears nothing.
    room.disconnect(false);
    if (!this.closedReason && this.sessionId && this.reconnects < 2) {
      this.reconnects += 1;
      this.setState("reconnecting");
      setTimeout(() => this.connect(this.sessionId), 400 * this.reconnects);
      return;
    }
    this.shutdown(this.closedReason || "network");
  }

  send(msg) {
    const room = this.room;
    if (!room || room.state !== "connected") return;
    const data = new TextEncoder().encode(JSON.stringify(msg));
    room.localParticipant.publishData(data, { reliable: true, topic: TOPIC }).catch(() => {});
  }

  mute(muted) {
    if (muted) this.micPublication?.mute();
    else this.micPublication?.unmute();
    super.mute(muted);
  }

  // The microphone track carries the audio; frames here only feed the level detector.
  micFrame(frame) {
    const socket = this.socket;
    this.socket = null;
    super.micFrame(frame);
    this.socket = socket;
  }

  agentTrack(track) {
    this.releaseAgent();
    this.agentTrack_ = track;
    track.getReceiverStats?.().then((stats) => { if (this.agentTrack_ === track) this.lastStats ??= stats; }, () => {});
    this.agentAudio = track.attach();
    this.agentAudio.volume = this.agentVolume ?? 1;
    if (!this.ctx) return;
    const source = this.ctx.createMediaStreamSource(new MediaStream([track.mediaStreamTrack]));
    this.meter = new AudioWorkletNode(this.ctx, "vagent-mic");
    const sink = this.ctx.createGain();
    sink.gain.value = 0; // measured only; the audio element plays it
    source.connect(this.meter).connect(sink).connect(this.ctx.destination);
    this.meter.port.onmessage = ({ data }) => this.agentLevel(data.rms);
  }

  // The audio element plays the voice here (iOS ignores its volume: the voice stays as sent).
  setVolume(gain) {
    this.agentVolume = gain;
    if (this.agentAudio) this.agentAudio.volume = gain;
  }

  /** The agent's voice as the visitor hears it: when it starts, and when it stops. */
  agentLevel(rms) {
    if (!this.ctx) return;
    const now = performance.now();
    this.agentRms = rms;
    if (rms > SOUND_RMS) {
      this.lastSound = now;
      if (!this.playing) this.playerEvent({ type: "started", at: this.ctx.currentTime });
    } else if (this.playing && now - this.lastSound > QUIET_MS) {
      const cut = this.timing.interruptedAt !== undefined;
      this.playerEvent({ type: cut ? "flushed" : "drained", at: this.ctx.currentTime - QUIET_MS / 1000 });
    }
  }

  /** Concealment since the last report: how much of the agent's voice WebRTC had to invent
   * because it came late or never (silence it filled in does not count). */
  report(turnId) {
    const track = this.agentTrack_;
    if (!track?.getReceiverStats) return super.report(turnId);
    const timing = this.timing;
    track.getReceiverStats().then(
      (now) => {
        let before = this.lastStats;
        this.lastStats = now;
        if (now && (!before || before.streamId === now.streamId)) {
          before ??= {}; // the track's first turn: everything so far
          const audible = (s) => (s.concealedSamples || 0) - (s.silentConcealedSamples || 0);
          // inbound-rtp counts samples at the decoder's rate (48 kHz for Opus)
          timing.concealedMs = Math.max(0, Math.round((audible(now) - audible(before)) / 48));
          timing.concealments = Math.max(0, (now.concealmentEvents || 0) - (before.concealmentEvents || 0));
        }
        return this.route(track, timing);
      },
      () => {},
    ).finally(() => super.report(turnId));
  }

  /** How the agent's audio arrives (UDP or TCP, direct or relayed) and how long the browser
   * buffers it: a phone that falls back to TCP is choppy whatever the agent does. */
  async route(track, timing) {
    const report = await track.receiver?.getStats().catch(() => null);
    if (!report) return;
    let pair;
    report.forEach((s) => {
      if (s.type === "candidate-pair" && s.state === "succeeded" && (s.nominated || !pair)) pair = s;
      if (s.type === "inbound-rtp" && s.kind === "audio" && s.jitterBufferEmittedCount) {
        timing.jitterBufferMs = Math.round((1000 * s.jitterBufferDelay) / s.jitterBufferEmittedCount);
      }
    });
    const local = pair && report.get(pair.localCandidateId);
    if (local?.protocol && local?.candidateType) timing.route = `${local.protocol}/${local.candidateType}`;
  }

  releaseAgent() {
    this.meter?.disconnect();
    this.agentTrack_?.detach().forEach((element) => element.remove());
    this.meter = this.agentAudio = this.agentTrack_ = this.lastStats = null;
    this.agentRms = 0;
  }

  shutdown(reason) {
    if (!this.active) return;
    const room = this.room;
    this.room = null;
    this.releaseAgent();
    room?.disconnect();
    super.shutdown(reason);
  }
}
