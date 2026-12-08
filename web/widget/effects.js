// Page effects: the only place UI commands are executed. Each known command type maps to a
// host call or to something the widget draws itself; anything else is rejected. The
// highlight is drawn by the widget around the element the host locates, so it works on
// sites whose styles we do not own, and it follows the element while the page scrolls.

export const KNOWN = new Set(["show_products", "highlight_products", "show_product_preview", "open_cart",
                               "show_cart_proposal", "show_return_proposal", "go_to_page", "highlight_section", "navigate"]);
const RING_MS = 9000; // a highlight fades after this, or earlier when replaced or stale
const ORANGE = "#ff5917";
export const FADE_MS = 400;
const LIFT_MS = 220;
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
// A sequence (text replies, or a voice reply that names none of its products) lights one
// product at a time, this long each, in order; at most MAX_SEQUENCE (server MAX_HIGHLIGHT).
export const STEP_MS = 2500;
export const MAX_SEQUENCE = 10;
// The widget's own chrome that can cover a lit card: the sheet/panel, the compact bar, the
// launcher, the ambient dock and the greeting bubble.
const CHROME = ".panel, .pill, .launcher, .dock, .greeting";
const GAP = 12; // space kept between a lit card and what covers the page
const MIN_ROOM = 160; // less than this above a phone's sheet: it is a full sheet, not avoided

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
    this.releases = new Map();
    this.highlighted = [];
    this.timer = null;
    this.frame = null;
    this.leaving = null; // a page go_to_page will open when the turn ends
    this.seen = new Set(); // "turn:seq" of commands already run: a command runs once
    this.epoch = 0; // bumped by cancel(): commands that arrived before it do not run
    this.moves = 0; // page commands done so far, and the last routes they left (trail)
    this.trail = [];
    this.ringAt = 0; // the non-native lane uses this for its dwell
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
    if (PACED.has(command.type) && !where.timed) {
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
    if (where.timed && PACED.has(command.type) && this.cut.has(where.turn)) {
      return { status: "stale", detail: "interrupted" };
    }
    const expired = where.expired?.();
    if (expired) {
      if (expired === "playback ended" && command.type === "show_products" && command.cards?.length) {
        this.showCard({ kind: "strip", cards: command.cards });
      }
      return { status: "stale", detail: expired };
    }
    const outcome = await this.execute(command, where);
    if (ON_PAGE.has(command.type) && outcome.status === "done" && !outcome.confirmation) {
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
          if (where.timed) return where.stage(command);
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
          if (where.timed && where.category()) return { status: "stale", detail: "category browse" };
          return await this.highlightSection(command.section, where.validSection);
        case "navigate":
          return await this.navigate(command, where.timed);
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
    const extra = command.browse ? undefined : { product_ids: command.product_ids, total: command.total };
    let search = command.search;
    let result = await this.host.showSearch(search, extra);
    // The category is the shop's slug; a host that keys categories by name gets the shop's name.
    if (result?.error === "unknown_category" && command.category_name) {
      search = { ...search, category: command.category_name };
      result = await this.host.showSearch(search, extra);
    }
    // So is the brand ("sony"). A host whose brand filter wants the name ("Sony") lists
    // nothing for the slug although the agent found products: list them by the name.
    const empty = result?.ok && Array.isArray(result.product_ids) && !result.product_ids.length;
    if (empty && command.product_ids.length && command.brand_name && command.brand_name !== search.brand) {
      result = await this.host.showSearch({ ...search, brand: command.brand_name }, extra);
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
  async navigate(command, timed) {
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
      if (!timed) {
        const element = await this.host.locate(command.product_id, { reveal: true });
        if (element) this.drawRings([{ id: command.product_id, element }], "referenced", 1, false, 1);
      }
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

  async highlightSection(section, valid) {
    const element = (await this.host?.locateSection?.(section)) || null;
    if (valid && !valid()) return { status: "stale", detail: "reply no longer active" };
    if (!element) return { status: "failed", detail: "section not on the page" };
    return this.drawRings([{ id: section, element }], "referenced", 1);
  }

  async highlight(ids, reason) {
    const targets = [];
    for (const id of ids.slice(0, MAX_SEQUENCE)) {
      const element = await this.host.locate(id, { reveal: true });
      if (element) targets.push({ id, element });
    }
    // Missing because the host did not list them: already reported by that listing's ack.
    const unlisted = ids.filter((id) => this.unlisted.has(id) && !targets.some((t) => t.id === id));
    if (unlisted.length === ids.length) return { status: "stale", detail: "not listed by the host" };
    return this.drawRings(targets, reason, ids.length - unlisted.length, true, 1);
  }

  /** Draw only one ring. Numbered targets are products; sections are not zoomed. */
  drawRings(targets, reason, asked, scroll = true, number = null, timed = false) {
    this.clear(timed);
    if (!targets.length) return { status: "failed", detail: "not on the page" };
    const { id, element } = targets[0];
    this.releases.get(element)?.cancel();
    this.avoid([element]);
    // Following a smoothly scrolling card can lag by one frame, crossing its neighbours.
    if (scroll) this.reveal(element, timed || this.reduceMotion ? "instant" : "smooth");
    const ring = document.createElement("div");
    const style = getComputedStyle(element);
    // Some themes round the card's media, but leave the located outer tile unstyled.
    const radius = style.borderRadius;
    const rounded = radius && radius.split(/[\s/]+/).some((part) => parseFloat(part) !== 0);
    ring.className = `ring ${reason}`;
    ring.dataset.productId = id;
    Object.assign(ring.style, {
      direction: style.direction,
      borderRadius: rounded ? radius : "16px",
      boxShadow: `inset 0 0 0 2px ${ORANGE}, 0 8px 24px rgba(0,0,0,.08)`,
      backgroundColor: "rgb(255 89 23 / 4%)",
    });
    if (number != null) {
      const badge = document.createElement("span");
      badge.className = "badge";
      badge.textContent = String(number);
      ring.append(badge);
    }
    this.layer.append(ring);
    const saved = number == null ? null : this.lift(element, element.getBoundingClientRect());
    this.rings.push({ ring, element, saved });
    this.highlighted = [id];
    this.ringAt = performance.now();
    this.follow();
    if (!timed) {
      const rest = targets.slice(1).filter((t) => t.element.isConnected);
      const fade = this.reduceMotion ? 0 : FADE_MS;
      this.timer = rest.length ? setTimeout(() => {
        this.fade();
        this.timer = setTimeout(() => this.drawRings(rest, reason, rest.length, scroll, number + 1), fade);
      }, STEP_MS - fade) : setTimeout(() => this.clear(), RING_MS);
    }
    return { status: targets.length === asked ? "done" : "failed", detail: `${targets.length}/${asked} located` };
  }

  /** The part of the viewport where a card is seen in full, for a card spanning `rect`
   * horizontally: below the page's own sticky header and clear of the widget's chrome that
   * overlaps those columns (a phone's bottom sheet, the compact bar, the launcher). */
  freeBand(rect) {
    let top = 0, bottom = innerHeight;
    const x = Math.min(Math.max(rect.left + rect.width / 2, 1), innerWidth - 1);
    // A fixed or sticky bar at the top of the page (the shop's header).
    for (const el of document.elementsFromPoint(x, 1)) {
      if (this.layer.getRootNode().host === el) continue;
      for (let node = el; node && node !== document.body; node = node.parentElement) {
        const position = getComputedStyle(node).position;
        if (position === "fixed" || position === "sticky") {
          top = Math.max(top, node.getBoundingClientRect().bottom);
          break;
        }
      }
    }
    for (const el of this.layer.getRootNode().querySelectorAll?.(CHROME) ?? []) {
      const r = el.getBoundingClientRect();
      if (el.hidden || !r.width || !r.height || r.right <= rect.left || r.left >= rect.right) continue;
      const style = getComputedStyle(el);
      if (style.display === "none" || style.visibility === "hidden" || +style.opacity === 0) continue;
      // Keep the larger side of it. A side panel that leaves no room for the card is not
      // scrolled around (it docks away instead); a phone's sheet or bar spans the width, so
      // the card goes above it even when only its top part fits there (not a full sheet).
      const [t, b] = r.top - top >= bottom - r.bottom ? [top, Math.min(bottom, r.top)] : [Math.max(top, r.bottom), bottom];
      const spans = r.width >= innerWidth * 0.8;
      if (b - t >= rect.height + 2 * GAP || (spans && b - t >= MIN_ROOM)) [top, bottom] = [t, b];
    }
    return { top: top + GAP, bottom: bottom - GAP };
  }

  /** Scroll so the card is fully visible inside the free band (centred in it when it fits).
   * A card in a sideways carousel is brought into its row first. */
  reveal(element, behavior) {
    let rect = element.getBoundingClientRect();
    if (rect.left < 0 || rect.right > innerWidth) {
      element.scrollIntoView({ block: "nearest", inline: "nearest", behavior: "instant" });
      rect = element.getBoundingClientRect();
    }
    const { top, bottom } = this.freeBand(rect);
    if (rect.top >= top && rect.bottom <= bottom) return;
    const room = bottom - top;
    const target = rect.height <= room ? top + (room - rect.height) / 2 : top;
    scrollBy({ top: rect.top - target, behavior });
  }

  /** Keep rings on their elements while the page scrolls or re-renders. */
  follow() {
    const place = () => {
      this.rings = this.rings.filter(({ ring, element, saved }) => {
        if (!element.isConnected) {
          ring.remove();
          if (saved) Object.assign(element.style, saved);
          return false;
        }
        const r = element.getBoundingClientRect();
        Object.assign(ring.style, {
           transform: `translate(${r.left}px, ${r.top}px)`,
           width: `${r.width}px`,
           height: `${r.height}px`,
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
  lift(element, rect) {
    const s = element.style;
    if (this.reduceMotion) return null;
    const x = rect.width * 0.02, y = rect.height * 0.02;
    const overlaps = (r) => r.width && r.height && r.left < rect.right + x && r.right > rect.left - x
                                                && r.top < rect.bottom + y && r.bottom > rect.top - y;
    if (rect.left - x < 0 || rect.right + x > innerWidth ||
        [...element.parentElement.children].some((el) => el !== element && overlaps(el.getBoundingClientRect()))) return null;
    const saved = { transform: s.transform, transformOrigin: s.transformOrigin, transition: s.transition, zIndex: s.zIndex, position: s.position };
    const transform = getComputedStyle(element).transform;
    if (getComputedStyle(element).position === "static") s.position = "relative";
    Object.assign(s, { transition: `transform ${LIFT_MS}ms ease-out`, transformOrigin: "center", zIndex: "5",
                       transform: `${transform === "none" ? "" : `${transform} `}scale(1.04)` });
    return saved;
  }

  fade(duration = FADE_MS) {
    if (this.reduceMotion || !this.rings.length || duration <= 0) return 0;
    for (const { ring, element, saved } of this.rings) {
      ring.style.transition = `opacity ${duration}ms ease`;
      ring.style.opacity = "0";
      if (saved) {
        element.style.transition = `transform ${duration}ms ease-out`;
        element.style.transform = saved.transform;
      }
    }
    return duration;
  }

  clear(handover = false) {
    clearTimeout(this.timer);
    cancelAnimationFrame(this.frame);
    if (!handover) {
      for (const animation of this.releases.values()) animation.cancel();
      this.releases.clear();
    }
    for (const { ring, element, saved } of this.rings) {
      ring.remove();
      if (!saved) continue;
      if (!handover || !element.isConnected || this.reduceMotion) {
        Object.assign(element.style, saved);
        continue;
      }
      // Only the incoming card gets a ring; let the outgoing card settle independently.
      const from = getComputedStyle(element).transform;
      element.style.transition = "none";
      element.style.transform = saved.transform;
      const to = getComputedStyle(element).transform;
      const animation = element.animate([{ transform: from }, { transform: to }], { duration: FADE_MS, easing: "ease-out" });
      Object.assign(element.style, saved);
      this.releases.set(element, animation);
      const forget = () => {
        if (this.releases.get(element) === animation) this.releases.delete(element);
      };
      animation.onfinish = animation.oncancel = forget;
    }
    this.rings = [];
    this.highlighted = [];
  }
}
