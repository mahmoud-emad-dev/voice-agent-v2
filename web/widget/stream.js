// The agent API as the widget uses it: a streamed turn (Server-Sent Events over a POST,
// which EventSource cannot send) and the acks for page commands.
//
// Every call after the bootstrap carries the visitor token the server signed for this site
// (kept in the site's localStorage, so the same anonymous visitor comes back in later visits).
// The site and visitor come from the token; the bodies name neither.
//
// On a site whose shop owns the cart (bootstrap says `shop: "woocommerce"`), the widget runs
// on the storefront itself and sends the cart token the storefront gave this browser (a
// same-origin read of the Store API cart), so the agent adds to the cart the shopper sees.

export class AgentApi {
  constructor(base, siteId) {
    this.base = base.replace(/\/$/, "");
    this.siteId = siteId;
    this.tokenKey = `vagent:${siteId}:visitor`;
    this.token = null;
    this.pending = null;
    this.shop = null; // "woocommerce" when the shop owns the cart
    this.voice = false; // whether this site offers voice here
    this.voiceBeta = false; // shown as a beta (a "Beta" label on the microphone)
    this.voiceTransport = "socket"; // or "livekit": WebRTC through the deployment's LiveKit
    this.voiceMode = null; // set on a demonstration deployment: the execution mode to ask for
    this.cartToken = null;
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
      const issued = await response.json();
      this.token = issued.token;
      this.shop = issued.shop || null;
      this.voice = issued.voice === true;
      this.voiceBeta = issued.voice_beta === true;
      this.voiceLanguage = typeof issued.voice_language === "string" ? issued.voice_language : null;
      this.voiceTransport = issued.voice_transport === "livekit" ? "livekit" : "socket";
      this.voiceMode ??= issued.voice_mode || null;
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

  /** The storefront's cart token in this browser (WooCommerce Store API), read once and
   * again when the server says the cart expired. Same origin: the page is the storefront. */
  async shopCart(fresh = false) {
    await this.visitorToken(); // bootstrap tells whether there is a shop
    if (this.shop !== "woocommerce") return null;
    if (this.cartToken && !fresh) return this.cartToken;
    try {
      const response = await fetch("/wp-json/wc/store/v1/cart", { credentials: "same-origin" });
      this.cartToken = response.ok ? response.headers.get("Cart-Token") : null;
    } catch {
      this.cartToken = null;
    }
    return this.cartToken;
  }

  /** Whether the storefront's cart in this browser holds a line with one of these SKUs:
   * true/false, or null when it cannot be read. The agent's read-back proves the line is in
   * the cart its token names; only this read proves it is the cart the shopper sees. */
  async shopCartHas(skus) {
    try {
      const response = await fetch("/wp-json/wc/store/v1/cart", { credentials: "same-origin" });
      if (!response.ok) return null;
      const cart = await response.json();
      return (cart.items || []).some((item) => skus.includes(item.sku));
    } catch {
      return null;
    }
  }

  /** A one-use ticket for the voice socket and its URL; or {code} when refused. */
  /** A ticket for the voice socket, or {code, retryable}: retryable when the service could
   *  not answer (network, 5xx: a restart) rather than refused (401, 404, 429, voice off). */
  async voiceTicket(sessionId) {
    try {
      const response = await this.post("/api/v1/voice/tickets", sessionId ? { session_id: sessionId } : {});
      const body = await response.json().catch(() => ({}));
      if (!response.ok) {
        const code = body.detail?.code || "voice_unavailable";
        return { code, retryable: response.status >= 500 && code !== "voice_off" };
      }
      const url = new URL(`${this.base}${body.path}`);
      url.protocol = url.protocol === "https:" ? "wss:" : "ws:";
      return { ticket: body.ticket, url: url.href };
    } catch {
      return { code: "network", retryable: true };
    }
  }

  /** A LiveKit room for voice over WebRTC (the same checks as a ticket). */
  async voiceRoom(sessionId) {
    try {
      const response = await this.post("/api/v1/voice/livekit", sessionId ? { session_id: sessionId } : {});
      const body = await response.json().catch(() => ({}));
      if (!response.ok) {
        const code = body.detail?.code || "voice_unavailable";
        return { code, retryable: response.status >= 500 && code !== "voice_off" };
      }
      return { url: body.url, token: body.token };
    } catch {
      return { code: "network", retryable: true };
    }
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
    const cart = await this.shopCart();
    if (cart) body.shop_cart = cart;
    const response = await this.post("/api/v1/turns/stream", body, { signal });
    if (response.status === 429 || response.status === 503) {
      // A rate limit or a busy moment (wait and retry), or the demo's daily cap (no retry today).
      const detail = (await response.json().catch(() => ({}))).detail || {};
      const code = detail.code || (response.status === 429 ? "rate_limited" : "http_error");
      onEvent({ type: "error", code, retryable: code !== "demo_resting" });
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
    const path = `/api/v1/cart/proposals/${encodeURIComponent(proposalId)}/confirm`;
    let fresh = false;
    for (let attempt = 0; attempt < 3; attempt++) {
      const body = { session_id: sessionId, idempotency_key: key };
      const cart = await this.shopCart(fresh);
      if (cart) body.shop_cart = cart;
      try {
        const response = await this.post(path, body);
        if (!response.ok) return { status: "error", detail: String(response.status) };
        const result = await response.json();
        // The shop no longer knows our cart token: read the storefront's cart again, once.
        if (result.status === "cart_expired" && this.shop && !fresh) { fresh = true; continue; }
        return result;
      } catch {
        /* network: try again with the same key (the server adds at most once) */
      }
    }
    return { status: "error", detail: "network" };
  }

  /** The visitor's answer on a return card. One retry on a network error, with the same key:
   * the server sends the return at most once whatever repeats. */
  async decideReturn(workflowId, decision, key) {
    const path = `/api/v1/returns/${encodeURIComponent(workflowId)}`;
    for (let attempt = 0; attempt < 2; attempt++) {
      try {
        const response = await this.post(path, { decision, idempotency_key: key });
        if (!response.ok) return { status: "error", detail: String(response.status) };
        return await response.json();
      } catch {
        /* network: try again with the same key */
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
