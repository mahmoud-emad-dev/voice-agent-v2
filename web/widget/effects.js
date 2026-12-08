// Page effects: the only place UI commands are executed. Each known command type maps to a
// host call or to something the widget draws itself; anything else is rejected. The
// highlight is drawn by the widget around the element the host locates, so it works on
// sites whose styles we do not own, and it follows the element while the page scrolls.

export const KNOWN = new Set(["show_products", "highlight_products", "show_product_preview", "open_cart",
                              "show_cart_proposal", "show_return_proposal", "go_to_page", "highlight_section", "navigate"]);
const RING_MS = 9000; // a highlight fades after this, or earlier when replaced or stale
// KITRA highlight look, set inline so the host page's own styles cannot weaken it: a thin
// orange ring with one soft shadow, and a black numbered badge in the order the agent named the products.
const ORANGE = "#ff5917";
const RING_LOOK = {
  border: `2px solid ${ORANGE}`,
  boxShadow: "0 6px 22px rgb(255 89 23 / 0.22)", background: "rgb(255 89 23 / 0.04)",
};
const BADGE_LOOK = {
  position: "absolute", zIndex: "1", display: "grid", placeItems: "center", boxSizing: "border-box",
  width: "19px", height: "19px", insetBlockStart: "-9px", insetInlineStart: "-9px", background: "#151515",
  color: "#fff", font: "700 11px/1 system-ui, sans-serif", boxShadow: "0 0 0 1.5px #fff",
};
const PENDING = "vagent:section"; // the section to frame once the page go_to_page opened has loaded
// Commands that act on the page itself: dropped as stale when the visitor moved the page
// after they arrived. Cards in the panel (preview, offers, returns) do not depend on the page.
const ON_PAGE = new Set(["show_products", "highlight_products", "open_cart", "go_to_page", "highlight_section", "navigate"]);
const SEEN_MAX = 200; // (turn, seq) pairs remembered against a second delivery
// Highlights only point at what is said: one that would replace another sooner than this
// waits until the first has been seen (a minimum dwell, not a fixed delay: an earlier one that
// has stood long enough is replaced at once). A highlight of an interrupted turn is dropped.
export const PACED = new Set(["highlight_products", "highlight_section"]);
const DWELL_MS = 1200;

export class Effects {
  /** `layer`: a fixed, pointer-transparent element for rings; `showCard(card)`: puts a card in the
   * panel; `avoid(elements)`: lets the panel move off the products about to be highlighted. */
  constructor(host, layer, showCard, reduceMotion, avoid = () => {}) {
    this.host = host;
    this.layer = layer;
    this.showCard = showCard;
    this.avoid = avoid;
    this.reduceMotion = reduceMotion;
    this.rings = [];
    this.highlighted = [];
    this.timer = null;
    this.frame = null;
    this.leaving = null; // a page go_to_page will open when the turn ends
    this.seen = new Set(); // "turn:seq" of commands already run: a command runs once
    this.epoch = 0; // bumped by cancel(): commands that arrived before it do not run
    this.moves = 0; // page commands done so far, and the last routes they left (trail)
    this.trail = [];
    this.ringAt = 0; // when the rings on screen were drawn
    this.cut = new Set(); // turns the visitor interrupted: their pending highlights do not run
    this.unlisted = new Set(); // ids of the last agent listing the host did not show
  }

  /** The visitor interrupted this turn: highlights of it still waiting are dropped. Commands
   * that change the page (search results, navigation) still run: the model was already told
   * they happened. */
  dropTurn(turn) {
    if (turn == null) return;
    this.cut.add(turn);
    if (this.cut.size > SEEN_MAX) this.cut.delete(this.cut.values().next().value);
  }

  /** Taken when a command arrives, before it waits its turn: run() then knows whether the
   * conversation was cancelled or the visitor moved the page in between. */
  async ticket() {
    return { epoch: this.epoch, route: await this.route(), moves: this.moves };
  }

  /** Commands that arrived before this do not run (the visitor ended the conversation). */
  cancel() {
    this.epoch += 1;
    this.leaving = null;
  }

  async route() {
    try { return (await this.host?.getPage?.())?.route ?? null; } catch { return null; }
  }

  /** Run one command (`where`: its turn, seq and ticket); resolves to an ack {status, detail}.
   * Never throws. */
  async run(command, where = {}) {
    if (!command || !KNOWN.has(command.type)) return { status: "rejected", detail: `unknown ${command?.type}` };
    const key = where.turn != null && where.seq != null ? `${where.turn}:${where.seq}` : null;
    if (key) {
      if (this.seen.has(key)) return { status: "rejected", detail: "duplicate" };
      this.seen.add(key);
      if (this.seen.size > SEEN_MAX) this.seen.delete(this.seen.values().next().value);
    }
    if (PACED.has(command.type)) {
      const wait = this.ringAt + DWELL_MS - performance.now();
      if (this.rings.length && wait > 0) await new Promise((resolve) => setTimeout(resolve, wait));
      if (this.cut.has(where.turn)) return { status: "stale", detail: "interrupted" };
    }
    const stale = await this.stale(command, await where.ticket);
    if (stale) {
      // The products still reach the chat; only the page is left as the visitor set it.
      if (command.type === "show_products" && command.cards?.length) this.showCard({ kind: "strip", cards: command.cards });
      return { status: "stale", detail: stale };
    }
    const outcome = await this.execute(command, where);
    if (ON_PAGE.has(command.type) && outcome.status === "done") {
      this.moves += 1;
      this.trail = [...this.trail, { n: this.moves, route: await this.route() }].slice(-20);
    }
    return outcome;
  }

  /** Why a command may no longer run, or null. The page counts as moved when its route is
   * neither the one at arrival nor one an agent command opened since. */
  async stale(command, ticket) {
    if (!ticket) return null;
    if (ticket.epoch !== this.epoch) return "cancelled";
    if (!ON_PAGE.has(command.type) || ticket.route == null) return null;
    const now = await this.route();
    const ours = [ticket.route, ...this.trail.filter((t) => t.n > ticket.moves).map((t) => t.route)];
    return now == null || ours.includes(now) ? null : "the visitor moved the page";
  }

  async execute(command, where) {
    try {
      switch (command.type) {
        case "show_products":
          return await this.showProducts(command);
        case "highlight_products":
          return await this.highlight(command.product_ids, command.reason);
        case "show_product_preview":
          this.showCard({ kind: "preview", ...command });
          return { status: "done" };
        case "show_cart_proposal":
          // Only shows the offer: the visitor's click on its button is what adds it.
          this.showCard({ kind: "offer", ...command, ...where });
          return { status: "done" };
        case "show_return_proposal":
          // Only shows the request: the visitor's click on its button is what sends it.
          this.showCard({ kind: "return", ...command });
          return { status: "done" };
        case "open_cart": {
          const result = await this.host.openCart();
          return result?.ok === false ? { status: "failed", detail: result.error } : { status: "done" };
        }
        case "go_to_page":
          return await this.goToPage(command.path, command.section);
        case "highlight_section":
          return await this.highlightSection(command.section);
        case "navigate":
          return await this.navigate(command);
      }
    } catch (error) {
      return { status: "failed", detail: String(error?.message || error).slice(0, 120) };
    }
    return { status: "rejected" };
  }

  async showProducts(command) {
    this.clear(); // the list is about to change: old rings would point at nothing
    // The first products also go to the chat as cards, whether or not the host can list them.
    if (command.cards?.length) this.showCard({ kind: "strip", cards: command.cards });
    // The ids let a host show exactly the agent's products when its own filters cannot.
    const extra = { product_ids: command.product_ids, total: command.total };
    let result = await this.host.showSearch(command.search, extra);
    // The category is the shop's slug; a host that keys categories by name gets the shop's name.
    if (result?.error === "unknown_category" && command.category_name) {
      result = await this.host.showSearch({ ...command.search, category: command.category_name }, extra);
    }
    // What the host could not list cannot be highlighted afterwards either (see highlight).
    this.unlisted = new Set(command.product_ids.filter((id) => !result?.ok || !(result.product_ids || []).includes(id)));
    if (!result?.ok) return { status: "failed", detail: result?.error || "host refused" };
    const shown = new Set(result.product_ids || []);
    const matched = command.product_ids.filter((id) => shown.has(id)).length;
    return { status: "done", detail: `${matched}/${command.product_ids.length} shown` };
  }

  /** A page of the shop, by kind. A host with its own `navigate` maps it to the shop's
   * address; others get the closest contract call. The page then frames what it opened. */
  async navigate(command) {
    this.clear();
    this.unlisted = new Set(); // another page: the last listing no longer applies
    let result;
    if (this.host?.navigate) result = await this.host.navigate(command);
    else if (command.page === "product") result = await this.host.openProduct(command.product_id);
    else if (command.page === "cart") result = await this.host.openCart();
    else if (command.page === "category") result = await this.host.showSearch({ category: command.category });
    else if (command.page === "policy") return { status: "rejected", detail: "host has no policy pages" };
    else return { status: "failed", detail: `host cannot show ${command.page}` };
    // A host without a page for this (a policy it does not publish) declines; that is not a fault.
    if (result?.ok === false) return { status: result.quiet ? "rejected" : "failed", detail: result.error || "host refused" };
    if (command.page === "policy" && !result?.reload && result?.section) {
      const element = await this.host.locateSection?.(result.section);
      if (element) this.drawRings([{ id: result.section, element }], "referenced", 1);
    }
    if (command.page === "product" && !result?.reload) {
      // Verify, not trust: a router may "open" any address (an unknown product included).
      const page = await this.host.getPage?.().catch(() => null);
      const shown = page?.view === "product" && (!page.product || page.product.id === command.product_id);
      if (page && !shown) return { status: "failed", detail: "product page not shown" };
      const element = await this.host.locate(command.product_id, { reveal: true });
      if (element) this.drawRings([{ id: command.product_id, element }], "referenced", 1, false);
    }
    return { status: "done" };
  }

  /** Open another page of this site once the turn ends (leave), so the reply is not cut off;
   * the section is framed when that page has loaded (resume). A host that opens pages in the
   * tab (softNavigation) opens it now, and frames the section at once. */
  async goToPage(path, section) {
    // Same-site paths only: the server sends one of the site's own pages, and the widget
    // never follows anything else ("//host" or a scheme would leave the site).
    if (typeof path !== "string" || !path.startsWith("/") || path.startsWith("//")) {
      return { status: "rejected", detail: "not a path on this site" };
    }
    if (!this.host?.openPage) return { status: "failed", detail: "host cannot open pages" };
    if (this.host.softNavigation) {
      const result = await this.host.openPage(path);
      if (result?.ok === false) return { status: "failed", detail: result.error };
      return section ? this.highlightSection(section) : { status: "done" };
    }
    if (section) sessionStorage.setItem(PENDING, JSON.stringify({ path, section }));
    else sessionStorage.removeItem(PENDING);
    this.leaving = path;
    // Opened after the reply, so not confirmed yet: no "opened" note for it.
    return { status: "done", detail: "opens after the reply", deferred: true };
  }

  /** After the turn: open the page go_to_page asked for, if any. */
  leave() {
    const path = this.leaving;
    this.leaving = null;
    if (path) this.host.openPage(path);
  }

  /** After a go_to_page load: frame the section it asked for. True when there was one. */
  resume() {
    let pending = null;
    try { pending = JSON.parse(sessionStorage.getItem(PENDING) || "null"); } catch {}
    sessionStorage.removeItem(PENDING);
    if (!pending || pending.path !== location.pathname) return false;
    this.highlightSection(pending.section);
    return true;
  }

  async highlightSection(section) {
    const element = (await this.host?.locateSection?.(section)) || null;
    if (!element) return { status: "failed", detail: "section not on the page" };
    return this.drawRings([{ id: section, element }], "referenced", 1);
  }

  async highlight(ids, reason) {
    const targets = [];
    for (const id of ids) {
      const element = await this.host.locate(id, { reveal: true });
      if (element) targets.push({ id, element });
    }
    // Missing because the host did not list them: already reported by that listing's ack.
    const unlisted = ids.filter((id) => this.unlisted.has(id) && !targets.some((t) => t.id === id));
    if (unlisted.length === ids.length) return { status: "stale", detail: "not listed by the host" };
    return this.drawRings(targets, reason, ids.length - unlisted.length);
  }

  /** Draw rings around located elements (scrolling the first into view). */
  drawRings(targets, reason, asked, scroll = true) {
    this.clear();
    if (!targets.length) return { status: "failed", detail: "not on the page" };
    this.avoid(targets.map((t) => t.element));
    const first = targets[0].element.getBoundingClientRect();
    if (scroll && (first.top < 0 || first.bottom > innerHeight)) {
      targets[0].element.scrollIntoView({ block: "center", behavior: this.reduceMotion ? "auto" : "smooth" });
    }
    targets.forEach(({ id, element }, i) => {
      const ring = document.createElement("div");
      ring.className = `ring ${reason}`;
      ring.dataset.productId = id;
      if (targets.length > 1) {
        const badge = document.createElement("span");
        badge.className = "badge";
        badge.textContent = String(i + 1);
        Object.assign(badge.style, BADGE_LOOK);
        ring.append(badge);
      }
      ring.style.animationDelay = this.reduceMotion ? "0ms" : `${i * 80}ms`;
      Object.assign(ring.style, RING_LOOK, { borderRadius: `${(parseFloat(getComputedStyle(element).borderTopLeftRadius) || 8) + 6}px` });
      ring.style.zIndex = String(targets.length - i); // earlier badges stay on top where cards touch
      const saved = this.lift(element);
      this.layer.append(ring);
      this.rings.push({ ring, element, saved });
    });
    this.highlighted = targets.map((t) => t.id);
    this.ringAt = performance.now();
    this.follow();
    this.timer = setTimeout(() => this.clear(), RING_MS);
    return { status: targets.length === asked ? "done" : "failed", detail: `${targets.length}/${asked} located` };
  }

  /** Keep rings on their elements while the page scrolls or re-renders. */
  follow() {
    const place = () => {
      this.rings = this.rings.filter(({ ring, element }) => {
        if (!element.isConnected) {
          ring.remove(); // the product left the page: never keep a stale highlight
          return false;
        }
        const r = element.getBoundingClientRect();
        Object.assign(ring.style, {
          transform: `translate(${r.left - 6}px, ${r.top - 6}px)`,
          width: `${r.width + 12}px`,
          height: `${r.height + 12}px`,
        });
        return true;
      });
      if (!this.rings.length) this.highlighted = [];
      this.frame = this.rings.length ? requestAnimationFrame(place) : null;
    };
    cancelAnimationFrame(this.frame);
    place();
  }

  /** Scale the card up a little (transform only: no layout shift); returns its inline style to restore. */
  lift(element) {
    const s = element.style;
    const saved = { transform: s.transform, transformOrigin: s.transformOrigin, transition: s.transition, zIndex: s.zIndex, position: s.position };
    if (this.reduceMotion) return saved; // reduced motion: the glow alone, no scale
    if (getComputedStyle(element).position === "static") s.position = "relative";
    Object.assign(s, { transition: "transform 250ms ease-out", transformOrigin: "center", zIndex: "5" });
    requestAnimationFrame(() => { if (this.rings.some((r) => r.element === element)) s.transform = "scale(1.06)"; });
    return saved;
  }

  clear() {
    clearTimeout(this.timer);
    cancelAnimationFrame(this.frame);
    for (const { ring, element, saved } of this.rings) {
      ring.remove();
      Object.assign(element.style, saved); // the card returns to exactly its own inline style
    }
    this.rings = [];
    this.highlighted = [];
  }
}
