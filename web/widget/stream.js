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

import { Failure, fromError, fromResponse } from "./runtime.js";
import { AppSocket } from "./socket.js";

const CALL_TIMEOUT_MS = 10000; // bootstrap and health: a short answer or none
const FIRST_EVENT_MS = 30000; // a turn's stream must start within this (tools included)
const STALL_MS = 45000; // and never go quiet longer than this once started

export class AgentApi {
  constructor(base, siteId, host = null) {
    this.base = base.replace(/\/$/, "");
    this.siteId = siteId;
    // A storefront that is not served by WordPress (a headless shop) holds the Store API cart
    // itself: its host hands over the token and the cart's SKUs (docs/HOST-CONTRACT.md).
    this.host = host;
    this.tokenKey = `vagent:${siteId}:visitor`;
    this.token = null;
    this.pending = null;
    this.shop = null; // "woocommerce" when the shop owns the cart
    this.voice = false; // whether this site offers voice here
    this.voiceBeta = false; // shown as a beta (a "Beta" label on the microphone)
    this.voiceTransport = "socket"; // or "livekit": WebRTC through the deployment's LiveKit
    this.voiceMode = null; // set on a demonstration deployment: the execution mode to ask for
    this.cartToken = null;
    this.socket = new AppSocket(this, (state) => this.onTransport?.(state));
  }

  /** Send one turn over the socket when it is open, else over SSE. Never both: a turn has one
   * transport per attempt, and its client id makes a resend of the same message harmless. */
  sendTurn(turn, onEvent, options) {
    if (this.socket.open) {
      return this.shopCart().then((shopCart) => this.socket.turn({ ...turn, shopCart }, onEvent, options));
    }
    return this.turn(turn, onEvent, options);
  }

  /** What became of a message (server turn_ledger): {state: unknown|running|done, result?}. */
  async clientTurn(id) {
    try {
      const token = await this.visitorToken();
      const response = await fetch(`${this.base}/api/v1/turns/by-client/${encodeURIComponent(id)}`, {
        headers: { Authorization: `Bearer ${token}` }, signal: AbortSignal.timeout(CALL_TIMEOUT_MS),
      });
      return response.ok ? await response.json() : { state: "unknown" };
    } catch {
      return null; // could not ask: the caller does not resend blindly
    }
  }

  /** The visitor token: asked for once per page load, renewed when the server refuses it. */
  visitorToken() {
    if (this.token) return Promise.resolve(this.token);
    this.pending ??= this.bootstrap().finally(() => { this.pending = null; });
    return this.pending;
  }

  /** A visitor token for this site. Throws a Failure (offline, backend, invalid...) so the
   * widget can tell "the agent is down" from "this site is not allowed here". */
  async bootstrap() {
    let kept = null;
    try { kept = localStorage.getItem(this.tokenKey); } catch { /* storage blocked */ }
    let response;
    try {
      response = await fetch(`${this.base}/api/v1/widget/bootstrap`, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify(kept ? { site_id: this.siteId, token: kept } : { site_id: this.siteId }),
        signal: AbortSignal.timeout(CALL_TIMEOUT_MS),
      });
    } catch (error) {
      throw fromError(error);
    }
    if (!response.ok) throw fromResponse(response, (await response.json().catch(() => ({}))).detail || {});
    const issued = await response.json();
    this.token = issued.token;
    this.shop = issued.shop || null;
    this.voice = issued.voice === true;
    this.voiceBeta = issued.voice_beta === true;
    this.voiceLanguage = typeof issued.voice_language === "string" ? issued.voice_language : null;
    this.voiceTransport = issued.voice_transport === "livekit" ? "livekit" : "socket";
    this.voiceMode ??= issued.voice_mode || null;
    this.greeting = issued.greeting || null; // the site's opening words (fixed text)
    this.siteName = typeof issued.site_name === "string" ? issued.site_name : null;
    this.siteNames = { ar: issued.site_name_ar || null, en: issued.site_name_en || null };
    this.views = Array.isArray(issued.views) && issued.views.length ? issued.views : null; // null: all
    // "host": the shop's own cart and checkout pages; the guided checkout never opens.
    this.checkoutMode = issued.checkout === "host" ? "host" : "guided";
    this.pageCheckout = issued.page_checkout === true; // the server reads the checkout's state
    this.language = ["ar", "en"].includes(issued.language) ? issued.language : null; // the widget's default
    this.theme = issued.theme && typeof issued.theme === "object" ? issued.theme : null;
    this.returning = issued.returning === true;
    try { localStorage.setItem(this.tokenKey, this.token); } catch { /* storage blocked */ }
    return this.token;
  }

  /** Is the agent answering? A cheap unauthenticated GET; throws a Failure when not. */
  async ping(timeoutMs = CALL_TIMEOUT_MS) {
    let response;
    try {
      response = await fetch(`${this.base}/health/live`, { cache: "no-store", signal: AbortSignal.timeout(timeoutMs) });
    } catch (error) {
      throw fromError(error);
    }
    if (!response.ok) throw fromResponse(response);
  }

  /** Forget this visitor: the browser lets go at once (the next call is a new visitor with a
   * new conversation), and the server copy is deleted now or, if that fails, retried later
   * with the old key kept for that one purpose. Resolves true when the server confirmed. */
  async forgetMe() {
    let old = this.token;
    try { old ??= localStorage.getItem(this.tokenKey); } catch { /* storage blocked */ }
    this.token = null;
    try { localStorage.removeItem(this.tokenKey); } catch { /* storage blocked */ }
    if (!old) return true; // nothing was ever kept for this browser
    try { localStorage.setItem(`${this.tokenKey}:forget`, old); } catch { /* storage blocked */ }
    return this.retryForget();
  }

  /** Delete a visitor the browser already let go of. 401/404: the server has nothing left. */
  async retryForget() {
    let old = null;
    try { old = localStorage.getItem(`${this.tokenKey}:forget`); } catch { return true; }
    if (!old) return true;
    let response;
    try {
      response = await fetch(`${this.base}/api/v1/widget/visitor`, {
        method: "DELETE", headers: { Authorization: `Bearer ${old}` }, signal: AbortSignal.timeout(CALL_TIMEOUT_MS),
      });
    } catch { return false; }
    const done = response.ok || response.status === 401 || response.status === 404;
    if (done) try { localStorage.removeItem(`${this.tokenKey}:forget`); } catch { /* storage blocked */ }
    return done;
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

  /** The storefront's cart token in this browser (WooCommerce Store API). A host page is asked
   * every time: signing in or out there changes whose cart it is without a reload, and a kept
   * token would put the line in the cart the shopper just left. Without a host it is read once
   * and again when the server says the cart expired. Same origin: the page is the storefront. */
  async shopCart(fresh = false) {
    await this.visitorToken().catch(() => null); // bootstrap tells whether there is a shop
    if (this.shop !== "woocommerce") return null;
    if (this.host?.cartToken) return (await this.host.cartToken().catch(() => null)) || null;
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
    if (this.host?.cartSkus) {
      const held = await this.host.cartSkus().catch(() => null);
      return Array.isArray(held) ? held.some((sku) => skus.includes(sku)) : null;
    }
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

  /** Run one turn; `onEvent({type, ...})` gets every event. `onAccepted(requestId)` is
   * called once the server has taken the request (its answer started), so the caller can
   * tell "never sent" from "broke off". Throws a Failure: before acceptance for anything
   * that kept the request from the server, after it as kind "stream" (cut or stalled).
   * Resolves to true when the reply ended with assistant_done. */
  async turn({ id, sessionId, message, page }, onEvent, { signal, onAccepted } = {}) {
    const body = { message };
    if (id) body.client_turn_id = id;
    if (sessionId) body.session_id = sessionId;
    if (page) body.page = page;
    const cart = await this.shopCart();
    if (cart) body.shop_cart = cart;
    // The answer must start in time; once it has, only the stall timer below applies (a
    // timeout signal on the fetch itself would also cut a long reply).
    const starting = new AbortController();
    const late = setTimeout(() => starting.abort(new DOMException("no answer in time", "TimeoutError")), FIRST_EVENT_MS);
    let response;
    try {
      response = await this.post("/api/v1/turns/stream", body,
        { signal: signal ? AbortSignal.any([signal, starting.signal]) : starting.signal });
    } catch (error) {
      if (signal?.aborted) throw signal.reason instanceof Failure ? signal.reason : new Failure("cancelled");
      throw fromError(error);
    } finally {
      clearTimeout(late);
    }
    if (!response.ok || !response.body) throw fromResponse(response, (await response.json().catch(() => ({}))).detail || {});
    onAccepted?.(response.headers.get("X-Request-ID"));
    const reader = response.body.pipeThrough(new TextDecoderStream()).getReader();
    let buffer = "";
    let done = false;
    for (;;) {
      let stall;
      const quiet = new Promise((_, reject) => { stall = setTimeout(() => reject(new Failure("stream", { code: "stalled" })), STALL_MS); });
      let chunk;
      const aborted = new Promise((_, reject) => signal?.addEventListener("abort", () => reject(signal.reason), { once: true }));
      try {
        chunk = await Promise.race([reader.read(), quiet, aborted]);
      } catch (error) {
        reader.cancel().catch(() => {});
        if (signal?.aborted) throw signal.reason instanceof Failure ? signal.reason : new Failure("cancelled");
        throw error instanceof Failure ? error : new Failure("stream", { code: navigator.onLine ? "cut" : "offline" });
      } finally {
        clearTimeout(stall);
      }
      if (chunk.done) break;
      buffer += chunk.value;
      let end;
      while ((end = buffer.indexOf("\n\n")) >= 0) {
        const block = buffer.slice(0, end);
        buffer = buffer.slice(end + 2);
        const data = block.split("\n").find((line) => line.startsWith("data: "));
        if (!data) continue;
        const event = JSON.parse(data.slice(6));
        if (event.type === "assistant_done") done = true;
        onEvent(event);
      }
    }
    return done;
  }

  /** The guided checkout on the storefront's own cart (path "/view", "/cart", "/details",
   * "/place"). The cart token goes in the body, as with a cart offer: a proxy in front of the
   * site may drop a custom header. Resolves to {ok, status, data}; never throws (a network
   * error is {ok: false, status: 0}). */
  async checkout(path, body = {}) {
    const cart = await this.shopCart();
    if (!cart) return { ok: false, status: 0, data: { detail: { code: "no_cart" } } };
    try {
      const token = await this.visitorToken();
      const response = await fetch(`${this.base}/api/v1/checkout${path}`, {
        method: "POST",
        headers: { "Content-Type": "application/json", Authorization: `Bearer ${token}` },
        body: JSON.stringify({ ...body, shop_cart: cart }),
        signal: AbortSignal.timeout(CALL_TIMEOUT_MS),
      });
      return { ok: response.ok, status: response.status, data: await response.json().catch(() => ({})) };
    } catch {
      return { ok: false, status: 0, data: {} };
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
    if (this.socket.open) return this.socket.send({ type: "ack", turn_id: turnId, session_id: sessionId, acks: acks.slice(0, 20) });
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
