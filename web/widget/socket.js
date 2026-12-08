// The widget's application socket (server: adapters/inbound/http/app_socket.py): text turns,
// their acks and a heartbeat over one WebSocket while the widget is open. It runs the same
// turn as the SSE path (stream.js) and hands the caller the same events, so app.js does not
// care which carried a turn. Audio never travels here.
//
// Opened when the visitor opens the panel (or sends), closed after a quiet minute with the
// panel closed: no socket for visitors who never use the widget. If it cannot open (a
// network that blocks WebSockets, a proxy without upgrade), the widget stays on SSE and
// tries the socket again later.

import { Failure } from "./runtime.js";

const PROTOCOL = 1;
const READY_MS = 5000; // the hello must be answered within this
const PONG_MS = 10000; // a ping not answered within this: the socket is dead
// A turn not confirmed within this: the path carries the socket's opening but not its frames
// (seen through a proxy in front of a store). The turn goes over SSE instead (same client id,
// so it can never run twice) and the socket is not tried again during this page visit.
const ACCEPT_MS = 4000;

export class AppSocket {
  /** @param {import("./stream.js").AgentApi} api  @param {(state: object) => void} onState */
  constructor(api, onState = () => {}) {
    this.api = api;
    this.onState = onState;
    this.ws = null;
    this.ready = null; // the promise of the open in progress
    this.turns = new Map(); // client turn id -> {onEvent, next, resolve, reject, accepted}
    this.handshakeMs = null;
    this.rttMs = null;
    this.failedAt = 0; // when it last could not open (SSE until a minute later)
  }

  get open() { return this.ws?.readyState === WebSocket.OPEN && this.isReady; }

  /** Open (or join the open in progress). Resolves true when ready, false when it could not. */
  connect() {
    if (this.open) return Promise.resolve(true);
    if (this.broken || brokenHere() || Date.now() - this.failedAt < 60000) return Promise.resolve(false);
    this.ready ??= this.handshake().then(() => true, () => {
      this.failedAt = Date.now();
      this.onState({ transport: "http+sse", socket: "unavailable" });
      return false;
    }).finally(() => { this.ready = null; });
    return this.ready;
  }

  async handshake() {
    const started = performance.now();
    const response = await this.api.post("/api/v1/widget/tickets", {});
    if (!response.ok) throw new Failure("backend", { status: response.status });
    const { ticket, path } = await response.json();
    const url = new URL(`${this.api.base}${path}`);
    url.protocol = url.protocol === "https:" ? "wss:" : "ws:";
    const ws = new WebSocket(url.href);
    this.isReady = false;
    await new Promise((resolve, reject) => {
      const late = setTimeout(() => { ws.close(); reject(new Failure("timeout")); }, READY_MS);
      ws.onopen = () => ws.send(JSON.stringify({ type: "hello", v: PROTOCOL, ticket }));
      ws.onerror = () => { clearTimeout(late); reject(new Failure("backend", { code: "socket" })); };
      ws.onclose = () => { clearTimeout(late); reject(new Failure("backend", { code: "socket_closed" })); };
      ws.onmessage = (e) => {
        const frame = parse(e.data);
        if (frame?.type !== "ready") { clearTimeout(late); ws.close(); return reject(new Failure("invalid", { code: frame?.code })); }
        clearTimeout(late);
        this.heartbeatMs = (frame.heartbeat_s || 25) * 1000;
        resolve();
      };
    });
    this.ws = ws;
    this.isReady = true;
    this.handshakeMs = Math.round(performance.now() - started);
    ws.onmessage = (e) => this.receive(e.data);
    ws.onclose = () => this.dropped();
    ws.onerror = () => {};
    this.beat();
    this.onState({ transport: "ws", socket: "ready", wsHandshakeMs: this.handshakeMs });
  }

  /** Ping while open; a missing pong closes it (a half-dead connection sends nothing). */
  beat() {
    clearInterval(this.beatTimer);
    this.beatTimer = setInterval(() => {
      if (!this.open) return;
      const t = Math.round(performance.now());
      this.pingAt = t;
      this.send({ type: "ping", t });
      clearTimeout(this.pongTimer);
      this.pongTimer = setTimeout(() => this.ws?.close(), PONG_MS);
    }, this.heartbeatMs);
  }

  /** One round trip now (for the debug view and the measurements). */
  ping() {
    return new Promise((resolve) => {
      const t = Math.round(performance.now());
      this.pingWaiter = resolve;
      this.send({ type: "ping", t });
    });
  }

  send(frame) {
    if (this.ws?.readyState === WebSocket.OPEN) this.ws.send(JSON.stringify(frame));
  }

  receive(data) {
    const frame = parse(data);
    if (!frame || typeof frame.type !== "string") return; // not ours: ignored
    if (frame.type === "pong") {
      clearTimeout(this.pongTimer);
      this.rttMs = Math.round(performance.now() - frame.t);
      this.pingWaiter?.(this.rttMs);
      this.pingWaiter = null;
      this.onState({ wsRttMs: this.rttMs });
      return;
    }
    const turn = frame.id ? this.turns.get(frame.id) : null;
    if (!turn) return; // a cancelled or finished turn's late frame, or a connection-level error
    if (frame.type === "accepted") {
      clearTimeout(turn.acceptTimer);
      turn.accepted = true;
      turn.onAccepted?.(null);
      return;
    }
    if (frame.type === "rejected") return this.settle(frame.id, rejected(frame));
    // Turn events: in order on one socket; a repeat (n already seen) is dropped. "n" is the
    // socket's frame number; "seq" inside ui_commands is the event's own and is kept.
    if (typeof frame.n === "number") {
      if (frame.n < turn.next) return;
      turn.next = frame.n + 1;
    }
    const { id: _id, n: _n, ...event } = frame;
    turn.onEvent(event);
    if (frame.type === "assistant_done") this.settle(frame.id, null, true);
    else if (frame.type === "error") this.settle(frame.id, null, false);
  }

  /** Run one turn; the same contract as AgentApi.turn (resolves true when it completed). */
  turn({ id, sessionId, message, page, shopCart }, onEvent, { signal, onAccepted } = {}) {
    return new Promise((resolve, reject) => {
      if (!this.open) return reject(new Failure("backend", { code: "socket_closed" }));
      const acceptTimer = setTimeout(() => {
        this.broken = true;
        try { sessionStorage.setItem(BROKEN_KEY, "1"); } catch { /* storage blocked */ }
        this.send({ type: "cancel", id });
        this.settle(id, new Failure("backend", { retry: true, code: "socket_no_answer" }));
        this.ws?.close();
        this.onState({ transport: "http+sse", socket: "no_answer" });
      }, ACCEPT_MS);
      this.turns.set(id, { onEvent, onAccepted, next: 0, resolve, reject, accepted: false, acceptTimer });
      const frame = { type: "turn", id, message };
      if (sessionId) frame.session_id = sessionId;
      if (page) frame.page = page;
      if (shopCart) frame.shop_cart = shopCart;
      this.send(frame);
      signal?.addEventListener("abort", () => {
        this.send({ type: "cancel", id });
        this.settle(id, signal.reason instanceof Failure ? signal.reason : new Failure("cancelled"));
      }, { once: true });
    });
  }

  settle(id, error, done) {
    const turn = this.turns.get(id);
    if (!turn) return;
    this.turns.delete(id);
    clearTimeout(turn.acceptTimer);
    if (error) turn.reject(error);
    else turn.resolve(done);
  }

  /** The socket went away: its turns fail as "never reached" or "broke off". */
  dropped() {
    clearInterval(this.beatTimer);
    clearTimeout(this.pongTimer);
    this.isReady = false;
    this.ws = null;
    for (const [id, turn] of this.turns) {
      this.settle(id, turn.accepted ? new Failure("stream", { code: "socket_closed" })
        : new Failure("backend", { retry: true, code: "socket_closed" }));
    }
    this.onState({ transport: "http+sse", socket: "closed" });
  }

  /** Close on purpose (the panel has been closed for a while). */
  close() {
    if (this.turns.size) return; // never under a running turn
    clearInterval(this.beatTimer);
    this.ws?.close(1000);
  }
}

// Remembered for the browser session: the next pages go straight to SSE instead of losing
// ACCEPT_MS on their first message.
const BROKEN_KEY = "vagent:socket-no-answer";
function brokenHere() {
  try { return sessionStorage.getItem(BROKEN_KEY) === "1"; } catch { return false; }
}

function parse(data) {
  if (typeof data !== "string") return null; // binary never comes here
  try { return JSON.parse(data); } catch { return null; }
}

function rejected(frame) {
  const s = frame.status;
  const code = frame.code;
  const waitMs = typeof frame.retry_after_s === "number" ? frame.retry_after_s * 1000 : null;
  if (s === 401) return new Failure("auth", { retry: true, code, status: s });
  if (s === 429 && code === "demo_resting") return new Failure("quota", { code, status: s });
  if (s === 429 || s === 503) return new Failure("limit", { retry: true, waitMs, code, status: s });
  if (s === 409) return new Failure("limit", { retry: true, waitMs: 1000, code, status: s });
  return new Failure("invalid", { code, status: s });
}
