// The agent API as the widget uses it: a streamed turn (Server-Sent Events over a POST,
// which EventSource cannot send) and the acks for page commands.

export class AgentApi {
  constructor(base, siteId) {
    this.base = base.replace(/\/$/, "");
    this.siteId = siteId;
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
    const body = { site_id: this.siteId, message };
    if (sessionId) body.session_id = sessionId;
    if (page) body.page = page;
    const response = await fetch(`${this.base}/api/v1/turns/stream`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(body),
      signal,
    });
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
    const body = JSON.stringify({ site_id: this.siteId, session_id: sessionId, idempotency_key: key });
    for (let attempt = 0; attempt < 2; attempt++) {
      try {
        const response = await fetch(`${this.base}/api/v1/cart/proposals/${encodeURIComponent(proposalId)}/confirm`, {
          method: "POST", headers: { "Content-Type": "application/json" }, body,
        });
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
      await fetch(`${this.base}/api/v1/turns/${turnId}/ui-acks`, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ site_id: this.siteId, session_id: sessionId, acks: acks.slice(0, 20) }),
        keepalive: true,
      });
    } catch {
      /* acks are measurement only */
    }
  }
}
