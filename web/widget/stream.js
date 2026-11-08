// The agent API as the widget uses it: a streamed turn (Server-Sent Events over a POST,
// which EventSource cannot send) and the acks for page commands.
//
// Every call after the bootstrap carries the visitor token the server signed for this site
// (kept in the site's localStorage, so the same anonymous visitor comes back in later visits).
// The site and visitor come from the token; the bodies name neither.

export class AgentApi {
  constructor(base, siteId) {
    this.base = base.replace(/\/$/, "");
    this.siteId = siteId;
    this.tokenKey = `vagent:${siteId}:visitor`;
    this.token = null;
    this.pending = null;
  }

  /** The visitor token: asked for once per page load, renewed when the server refuses it. */
  visitorToken() {
    if (this.token) return Promise.resolve(this.token);
    this.pending ??= this.bootstrap().finally(() => { this.pending = null; });
    return this.pending;
  }

  async bootstrap() {
    let kept = null;
    try { kept = localStorage.getItem(this.tokenKey); } catch { /* storage blocked */ }
    try {
      const response = await fetch(`${this.base}/api/v1/widget/bootstrap`, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify(kept ? { site_id: this.siteId, token: kept } : { site_id: this.siteId }),
      });
      if (!response.ok) return null;
      this.token = (await response.json()).token;
      try { localStorage.setItem(this.tokenKey, this.token); } catch { /* storage blocked */ }
      return this.token;
    } catch {
      return null;
    }
  }

  /** Delete this visitor and everything kept for it; the next call starts a new visitor. */
  async forgetMe() {
    const token = await this.visitorToken();
    const response = await fetch(`${this.base}/api/v1/widget/visitor`, {
      method: "DELETE",
      headers: { Authorization: `Bearer ${token}` },
    });
    this.token = null;
    try { localStorage.removeItem(this.tokenKey); } catch { /* storage blocked */ }
    return response.ok;
  }

  /** A POST with the visitor token. On 401 (expired token, or the visitor was deleted) the
   * widget gets a new token once and sends again. */
  async post(path, body, extra = {}, retry = true) {
    const token = await this.visitorToken();
    const response = await fetch(`${this.base}${path}`, {
      method: "POST",
      headers: { "Content-Type": "application/json", Authorization: `Bearer ${token}` },
      body: JSON.stringify(body),
      ...extra,
    });
    if (response.status === 401 && retry) {
      this.token = null;
      try { localStorage.removeItem(this.tokenKey); } catch { /* storage blocked */ }
      return this.post(path, body, extra, false);
    }
    return response;
  }

  /** This deployment's widget settings; empty when they cannot be read. */
  async config() {
    try {
      const response = await fetch(`${this.base}/api/v1/widget/config`);
      return response.ok ? await response.json() : {};
    } catch {
      return {};
    }
  }

  /** Run one turn; `onEvent({type, ...})` gets every event. Resolves when the stream ends. */
  async turn({ sessionId, message, page }, onEvent, signal) {
    const body = { message };
    if (sessionId) body.session_id = sessionId;
    if (page) body.page = page;
    const response = await this.post("/api/v1/turns/stream", body, { signal });
    if (response.status === 429) {
      // A rate limit (wait and retry) or the demo's daily cap (no retry today).
      const detail = (await response.json().catch(() => ({}))).detail || {};
      onEvent({ type: "error", code: detail.code || "rate_limited", retryable: detail.code !== "demo_resting" });
      return;
    }
    if (!response.ok || !response.body) {
      onEvent({ type: "error", code: response.status === 422 ? "invalid_request" : "http_error", retryable: response.status >= 500 });
      return;
    }
    const reader = response.body.pipeThrough(new TextDecoderStream()).getReader();
    let buffer = "";
    for (;;) {
      const { value, done } = await reader.read();
      if (done) break;
      buffer += value;
      let end;
      while ((end = buffer.indexOf("\n\n")) >= 0) {
        const block = buffer.slice(0, end);
        buffer = buffer.slice(end + 2);
        const data = block.split("\n").find((line) => line.startsWith("data: "));
        if (data) onEvent(JSON.parse(data.slice(6)));
      }
    }
  }

  /** The visitor confirmed a cart offer. One retry on a network error, with the same key, so a
   * lost answer cannot add twice. Resolves to the server's result or {status: "error"}. */
  async confirm(proposalId, sessionId, key) {
    const body = { session_id: sessionId, idempotency_key: key };
    for (let attempt = 0; attempt < 2; attempt++) {
      try {
        const response = await this.post(`/api/v1/cart/proposals/${encodeURIComponent(proposalId)}/confirm`, body);
        return response.ok ? await response.json() : { status: "error", detail: String(response.status) };
      } catch {
        /* network: try once more with the same key */
      }
    }
    return { status: "error", detail: "network" };
  }

  /** Report what happened to a turn's page commands. Best effort: never throws. */
  async ack(turnId, sessionId, acks) {
    if (!acks.length) return;
    try {
      await this.post(
        `/api/v1/turns/${turnId}/ui-acks`,
        { session_id: sessionId, acks: acks.slice(0, 20) },
        { keepalive: true },
      );
    } catch {
      /* acks are measurement only */
    }
  }
}
