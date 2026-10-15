// Page effects: the only place UI commands are executed. Each known command type maps to a
// host call or to something the widget draws itself; anything else is rejected. The
// highlight is drawn by the widget around the element the host locates, so it works on
// sites whose styles we do not own, and it follows the element while the page scrolls.

export const KNOWN = new Set(["show_products", "highlight_products", "show_product_preview", "open_cart",
                              "show_cart_proposal"]);
const RING_MS = 9000; // a highlight fades after this, or earlier when replaced or stale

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

  async highlight(ids, reason) {
    const targets = [];
    for (const id of ids) {
      const element = await this.host.locate(id, { reveal: true });
      if (element) targets.push({ id, element });
    }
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
    return { status: targets.length === ids.length ? "done" : "failed", detail: `${targets.length}/${ids.length} located` };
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
