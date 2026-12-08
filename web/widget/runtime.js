// The widget's runtime state and its recovery policy. No DOM, no styling, no site: the
// panel, the launcher and any future look read this and draw it their own way.
//
// Three states, independent but read together:
//   connection   initializing → connecting → ready | reconnecting → offline | unavailable
//   conversation idle → preparing → thinking → streaming → completed | interrupted | failed
//   voice        inactive | connecting | muted | listening | processing | speaking |
//                interrupted | denied | unavailable
// The backend can be ready while a reply is thinking and the microphone is muted; each
// changes on its own, and the view combines them.

export const CONNECTION = ["initializing", "connecting", "ready", "reconnecting", "offline", "unavailable"];
export const CONVERSATION = ["idle", "preparing", "thinking", "streaming", "completed", "interrupted", "failed"];
export const VOICE = ["inactive", "connecting", "muted", "listening", "processing", "speaking", "interrupted",
                      "denied", "unavailable"];

/** A failure, named by where it came from. `retry`: worth trying again by itself;
 * `waitMs`: what the server asked for (Retry-After), if anything. */
export class Failure extends Error {
  constructor(kind, { retry = false, waitMs = null, code = null, status = null } = {}) {
    super(kind);
    this.kind = kind;
    this.retry = retry;
    this.waitMs = waitMs;
    this.code = code; // the server's own code, for the debug view
    this.status = status;
  }
}

// What each kind means for recovery. "auth" and "session" are fixed by the client itself
// (a new token, a new conversation) before any retry; "limit" waits as long as told.
export const KINDS = {
  offline: { retry: true }, // the browser has no network: wait for "online"
  backend: { retry: true }, // the agent did not answer (down, restarting, 5xx)
  timeout: { retry: true }, // no answer in time
  auth: { retry: true }, // token expired or refused: get a new one
  session: { retry: true }, // the conversation is unknown here: start a new one
  limit: { retry: true }, // rate limit or busy: wait as told
  quota: { retry: false }, // the day's cap: not today
  model: { retry: true }, // the model failed or timed out: regenerate
  stream: { retry: false }, // the reply broke off mid-way: the visitor decides
  invalid: { retry: false }, // the request itself was refused
  mic: { retry: false }, // microphone permission denied
  voice: { retry: true }, // the voice connection failed
  action: { retry: false }, // a page or tool action failed
};

function retryAfter(response) {
  const value = response?.headers?.get?.("Retry-After");
  const s = Number(value);
  return Number.isFinite(s) && s >= 0 ? s * 1000 : null;
}

/** A failure for an HTTP answer that was not ok. */
export function fromResponse(response, detail = {}) {
  const s = response.status;
  const code = detail.code || null;
  if (s === 401) return new Failure("auth", { retry: true, code, status: s });
  if (s === 403) return new Failure("invalid", { code, status: s });
  if (s === 429 && code === "demo_resting") return new Failure("quota", { code, status: s });
  if (s === 429 || s === 503) return new Failure("limit", { retry: true, waitMs: retryAfter(response), code, status: s });
  if (s >= 500) return new Failure("backend", { retry: true, code, status: s });
  return new Failure("invalid", { code, status: s });
}

/** A failure for a thrown error (fetch rejects only when nothing came back). */
export function fromError(error) {
  if (error instanceof Failure) return error;
  if (typeof navigator !== "undefined" && navigator.onLine === false) return new Failure("offline", { retry: true });
  if (error?.name === "TimeoutError") return new Failure("timeout", { retry: true });
  return new Failure("backend", { retry: true, code: error?.name || null });
}

/** A failure for a stream's own error event ({code, retryable}). */
export function fromStreamError(event) {
  const code = event.code || "internal_error";
  if (code === "unknown_session") return new Failure("session", { retry: true, code });
  if (code === "model_rate_limited" || code === "session_busy") return new Failure("limit", { retry: true, code });
  if (code.startsWith("model_")) return new Failure("model", { retry: true, code });
  if (code === "demo_resting") return new Failure("quota", { code });
  return new Failure(event.retryable ? "backend" : "invalid", { retry: !!event.retryable, code });
}

/** The waits between automatic attempts: about 1, 2 and 4 s, each moved by up to ±25% so
 * many visitors after one outage do not all come back in the same second. */
export function backoff(attempt, random = Math.random) {
  const base = 1000 * 2 ** attempt;
  return Math.round(base * (0.75 + random() * 0.5));
}

// A wait ends early when the network comes back: no reason to sit out a backoff then.
const sleep = (ms, signal) => new Promise((resolve, reject) => {
  const timer = setTimeout(resolve, ms);
  addEventListener("online", () => { clearTimeout(timer); resolve(); }, { once: true });
  signal?.addEventListener("abort", () => { clearTimeout(timer); reject(new Failure("cancelled")); }, { once: true });
});

/** Run `attempt` up to 1 + `tries` times: the first try, then up to three more after the
 * backoff waits. Only failures marked `retry` are tried again; a server's Retry-After
 * replaces the wait (up to `maxWaitMs`, else it is given back as is). While the browser
 * is offline the waits do not count: it waits for "online" instead. */
export async function recover(attempt, { tries = 3, signal, onWait, maxWaitMs = 15000, random } = {}) {
  for (let n = 0; ; n++) {
    try {
      return await attempt(n);
    } catch (error) {
      const failure = fromError(error);
      if (!failure.retry || n >= tries || signal?.aborted) throw failure;
      if (failure.waitMs !== null && failure.waitMs > maxWaitMs) throw failure;
      if (failure.kind === "offline") {
        onWait?.({ attempt: n + 1, ms: null, failure });
        await new Promise((resolve) => addEventListener("online", resolve, { once: true }));
        continue;
      }
      const ms = failure.waitMs ?? backoff(n, random);
      onWait?.({ attempt: n + 1, ms, failure });
      await sleep(ms, signal);
    }
  }
}

/** The three states and what the debug view shows. `set` merges and tells every listener. */
export class Status {
  constructor() {
    this.s = {
      connection: "initializing", conversation: "idle", voice: "inactive",
      transport: "http+sse", auth: "none", error: null, attempts: 0,
      startedAt: performance.now(), readyMs: null, lastOkAt: null, recoveryMs: null,
      sessionId: null, turnId: null, traceId: null, turn: null, wsHandshakeMs: null, wsRttMs: null, socket: null,
    };
    this.listeners = new Set();
  }

  get(key) { return this.s[key]; }

  set(patch) {
    let changed = false;
    for (const [k, v] of Object.entries(patch)) {
      if (this.s[k] !== v) { this.s[k] = v; changed = true; }
    }
    if (changed) for (const fn of this.listeners) fn(this.s);
  }

  ok() { this.set({ lastOkAt: Date.now() }); }

  on(fn) { this.listeners.add(fn); fn(this.s); return () => this.listeners.delete(fn); }

  /** What the debug view prints: states, timings and ids. Never a token or visitor text. */
  snapshot() {
    const s = this.s;
    const ago = s.lastOkAt ? `${Math.round((Date.now() - s.lastOkAt) / 1000)} s ago` : "never";
    return {
      connection: s.connection, transport: s.transport, socket: s.socket, ws_handshake_ms: s.wsHandshakeMs,
      ws_rtt_ms: s.wsRttMs, greeting: s.greeting ?? null, auth: s.auth, conversation: s.conversation, voice: s.voice,
      ready_in_ms: s.readyMs, reconnect_attempts: s.attempts, recovery_ms: s.recoveryMs, last_ok: ago,
      last_error: s.error, session: s.sessionId, turn: s.turnId, trace: s.traceId, turn_status: s.turn,
    };
  }
}

/** Messages sent but not yet answered, kept in this tab (sessionStorage): a refresh or a
 * lost connection shows them again as "not sent" instead of losing them. */
export class Outbox {
  constructor(key) { this.key = key; }

  all() {
    try { return JSON.parse(sessionStorage.getItem(this.key) || "[]"); } catch { return []; }
  }

  add(text) {
    // Also the message's client turn id (server turn_ledger): the same on every resend.
    const id = (globalThis.crypto?.randomUUID?.() || `${Date.now()}${Math.random()}`).replace(/[^A-Za-z0-9]/g, "").slice(0, 20);
    this.save([...this.all(), { id, text }].slice(-5));
    return id;
  }

  remove(id) { this.save(this.all().filter((m) => m.id !== id)); }

  save(list) {
    try { sessionStorage.setItem(this.key, JSON.stringify(list)); } catch { /* storage blocked */ }
  }
}
