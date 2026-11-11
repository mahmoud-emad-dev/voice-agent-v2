// Page effects: the only place UI commands are executed. Each known command type maps to a
// host call or to something the widget draws itself; anything else is rejected. The
// highlight is drawn by the widget around the element the host locates, so it works on
// sites whose styles we do not own, and it follows the element while the page scrolls.

export const KNOWN = new Set(["show_products", "highlight_products", "show_product_preview", "open_cart",
                              "show_cart_proposal", "go_to_page", "highlight_section"]);
const RING_MS = 9000; // a highlight fades after this, or earlier when replaced or stale
const PENDING = "vagent:section"; // the section to frame once the page go_to_page opened has loaded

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
  }

  /** Run one command (`where`: its turn and seq); resolves to an ack {status, detail}. Never throws. */
  async run(command, where = {}) {
    if (!command || !KNOWN.has(command.type)) return { status: "rejected", detail: `unknown ${command?.type}` };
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
        case "open_cart": {
          const result = await this.host.openCart();
          return result?.ok === false ? { status: "failed", detail: result.error } : { status: "done" };
        }
        case "go_to_page":
          return this.goToPage(command.path, command.section);
        case "highlight_section":
          return await this.highlightSection(command.section);
      }
    } catch (error) {
      return { status: "failed", detail: String(error?.message || error).slice(0, 120) };
    }
    return { status: "rejected" };
  }

  async showProducts(command) {
    this.clear(); // the list is about to change: old rings would point at nothing
    const result = await this.host.showSearch(command.search);
    if (!result?.ok) return { status: "failed", detail: result?.error || "host refused" };
    const shown = new Set(result.product_ids || []);
    const matched = command.product_ids.filter((id) => shown.has(id)).length;
    return { status: "done", detail: `${matched}/${command.product_ids.length} shown` };
  }

  /** Open another page of this site once the turn ends (leave), so the reply is not cut off;
   * the section is framed when that page has loaded (resume). */
  goToPage(path, section) {
    // Same-site paths only: the server sends one of the site's own pages, and the widget
    // never follows anything else ("//host" or a scheme would leave the site).
    if (typeof path !== "string" || !path.startsWith("/") || path.startsWith("//")) {
      return { status: "rejected", detail: "not a path on this site" };
    }
    if (!this.host?.openPage) return { status: "failed", detail: "host cannot open pages" };
    if (section) sessionStorage.setItem(PENDING, JSON.stringify({ path, section }));
    else sessionStorage.removeItem(PENDING);
    this.leaving = path;
    return { status: "done" };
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
    return this.drawRings(targets, reason, ids.length);
  }

  /** Draw rings around located elements (scrolling the first into view). */
  drawRings(targets, reason, asked) {
    this.clear();
    if (!targets.length) return { status: "failed", detail: "not on the page" };
    this.avoid(targets.map((t) => t.element));
    const first = targets[0].element.getBoundingClientRect();
    if (first.top < 0 || first.bottom > innerHeight) {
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
        ring.append(badge);
      }
      ring.style.animationDelay = this.reduceMotion ? "0ms" : `${i * 80}ms`;
      this.layer.append(ring);
      this.rings.push({ ring, element });
    });
    this.highlighted = targets.map((t) => t.id);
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

  clear() {
    clearTimeout(this.timer);
    cancelAnimationFrame(this.frame);
    for (const { ring } of this.rings) ring.remove();
    this.rings = [];
    this.highlighted = [];
  }
}
