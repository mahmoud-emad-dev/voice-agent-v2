// The expanded view's presentation: a centred workspace over the dimmed page. It only presents:
// the conversation, voice and comparison keep their own logic and state. While it
// covers the page, products are pointed at on the workspace's own cards, never on the page
// behind it, and an ack says "shown" only for what the workspace actually rendered.
import { productImage } from "./media.js";
import { formatMoney } from "./render.js";

const COPY = {
  en: { back: "Back to the conversation", details: "Details", add: "Add to cart", adding: "Adding…", added: "Added to your cart",
        addFailed: "This item could not be added. Try again or open its page.", inStock: "In stock", outOfStock: "Out of stock",
        page: "Open product page", product: "Product details", options: "Choose the colour or option in the shop's preview." },
  ar: { back: "العودة إلى المحادثة", details: "التفاصيل", add: "أضف للسلة", adding: "جارٍ الإضافة…", added: "أُضيف إلى سلتك",
        addFailed: "تعذرت إضافة هذا المنتج. حاول مرة أخرى أو افتح صفحته.", inStock: "متوفر", outOfStock: "غير متوفر",
        page: "افتح صفحة المنتج", product: "تفاصيل المنتج", options: "اختر اللون أو الخيار من عرض المتجر." },
};
const DWELL_MS = 1400; // each product of a set is focused this long, in recommendation order
const FOCUSABLE = "button:not([disabled]):not([hidden]), textarea:not([disabled]), a[href], select, input, [tabindex]:not([tabindex='-1'])";

const el = (tag, cls, text) => {
  const n = document.createElement(tag);
  if (cls) n.className = cls;
  if (text != null) n.textContent = text;
  return n;
};

export class Workspace {
  /** widget: the agent-widget element (view, lang, expand, host); root: its shadow root. */
  constructor(widget, root) {
    this.w = widget;
    this.root = root;
    this.products = new Map(); // product id -> the card facts the agent sent in this conversation
    this.backdrop = root.querySelector(".ws-backdrop");
    this.surface = root.querySelector(".ws-surface");
    this.panel = root.querySelector(".panel");
    this.focusTimer = 0;
    this.focusEpoch = 0;
    // A click on the dimmed page returns to the previous view; it never reaches the page.
    this.backdrop.addEventListener("click", () => this.w.expand(false));
    this.backdrop.addEventListener("wheel", (e) => e.preventDefault(), { passive: false });
    this.panel.addEventListener("keydown", (e) => this.keydown(e));
    // Focus can fall back to the page's body (a surface re-rendered under it, a click on the
    // backdrop): keys there still belong to the workspace while it is modal, except while the
    // shop's own preview is open over it (its Esc is its own).
    document.addEventListener("keydown", (e) => {
      if (e.composedPath().includes(this.w) || this.w.host?.quickViewContext?.().element?.open) return;
      this.keydown(e);
    });
    // The comparison closes itself; the surface follows its open state.
    new MutationObserver(() => this.sync()).observe(this.surface, { subtree: true, childList: true, attributeFilter: ["open", "hidden"] });
  }

  get t() { return COPY[this.w.lang === "ar" ? "ar" : "en"]; }
  get active() { return this.w.view() === "expanded"; }

  /** Where the comparison renders: inside the workspace while it shows, else null. */
  container() { return this.active ? this.surface : null; }

  remember(cards = []) {
    for (const card of cards) if (card?.product_id) this.products.set(card.product_id, card);
  }

  /** The view changed: the host attributes and the backdrop follow; the product sheet is the
   * workspace's own and closes when it does not show. */
  viewChanged(view) {
    const on = view === "expanded";
    this.backdrop.hidden = !on;
    if (on) this.panel.setAttribute("aria-modal", "true");
    else {
      this.panel.removeAttribute("aria-modal");
      this.closeSheet(false);
      this.clear();
    }
    this.sync();
  }

  /** Shows the surface while it holds something open, and hides the conversation under it
   * (its scroll position is kept). */
  sync() {
    const open = [...this.surface.children].find((c) => (c.localName === "dialog" ? c.open : !c.hidden));
    const kind = open ? (open.dataset.kind || open.className.split(" ")[0]) : "";
    if (!!kind === !this.surface.hidden && this.w.dataset.surface === (kind || undefined)) return;
    const log = this.w.ui.log;
    if (kind && this.surface.hidden) this.logTop = log.scrollTop;
    this.surface.hidden = !kind;
    if (kind) this.w.dataset.surface = kind;
    else {
      delete this.w.dataset.surface;
      if (this.logTop != null) log.scrollTop = this.logTop;
      this.logTop = null;
    }
  }

  keydown(e) {
    if (!this.active) return;
    if (e.key === "Escape" && !e.defaultPrevented) {
      e.preventDefault();
      e.stopPropagation();
      return this.escape();
    }
    if (e.key === "Tab") this.trap(e);
  }

  /** Esc closes the innermost thing: the product sheet, the comparison, then the
   * workspace itself (back to the previous view; the conversation and voice go on). */
  escape() {
    if (this.sheet && !this.sheet.hidden) return this.closeSheet(true, false);
    const comparison = this.w.effects?.comparison;
    if (comparison?.open && this.surface.contains(comparison.dialog)) return comparison.suspend(true);
    this.w.expand(false);
  }

  /** Keyboard focus stays inside the workspace while it is a modal surface. */
  trap(e) {
    const items = [...this.panel.querySelectorAll(FOCUSABLE)].filter((n) => n.getClientRects().length && !n.closest("[hidden]"));
    if (!items.length) return;
    const now = this.root.activeElement;
    const [first, last] = [items[0], items.at(-1)];
    if (e.shiftKey && (now === first || !this.panel.contains(now))) { e.preventDefault(); last.focus(); }
    else if (!e.shiftKey && (now === last || !this.panel.contains(now))) { e.preventDefault(); first.focus(); }
  }

  /** Back to the view the visitor had (the conversation and voice go on). */
  leave() { this.w.expand(false); }

  // ---- the product sheet (quick view inside the workspace) -----------------------------

  /** Quick view commands while the workspace shows. Only what it can render is "done". */
  quickView(command) {
    const id = command.product_id;
    if (command.type === "close_quick_view") {
      if (!this.sheet || this.sheet.hidden || this.sheet.dataset.productId !== id) return { status: "skipped", detail: "no product sheet open" };
      this.closeSheet();
      return { status: "done" };
    }
    if (command.type === "open_quick_view" || command.type === "navigate") {
      return this.openSheet(id) ? { status: "done", detail: "workspace product sheet", shown: [id] }
        : { status: "failed", detail: "product not in this conversation", missing: [id] };
    }
    if (command.type === "show_image" && command.image === 1 && this.sheet?.dataset.productId === id && !this.sheet.hidden) {
      return { status: "done", detail: "workspace product sheet", shown: [id] };
    }
    // Gallery, variants and specs live in the shop's own preview, not in the workspace sheet.
    return { status: "skipped", detail: `${command.type} is not available in the workspace`, missing: [id] };
  }

  openSheet(id, opener = null) {
    const card = this.products.get(id);
    if (!card) return false;
    const t = this.t;
    this.sheet ??= Object.assign(el("section", "ws-sheet"), { hidden: true });
    if (this.sheet.parentNode !== this.surface) this.surface.append(this.sheet);
    const sheet = this.sheet;
    sheet.dataset.kind = "product";
    sheet.dataset.productId = id;
    sheet.setAttribute("role", "region");
    sheet.setAttribute("aria-label", t.product);
    sheet.dir = "auto";
    const head = el("div", "ws-sheet-head");
    const back = el("button", "ws-back", t.back);
    back.type = "button";
    back.addEventListener("click", () => this.closeSheet());
    head.append(back);
    const media = el("div", "ws-sheet-media");
    const img = el("img");
    img.decoding = "async";
    img.addEventListener("load", () => media.classList.add("loaded"));
    media.append(img);
    productImage(img, { sku: card.product_id, fallback: card.image, alt: card.name || "" },
      () => { img.remove(); media.classList.add("empty"); });
    const info = el("div", "ws-sheet-info");
    info.append(el("h3", "", card.name || id));
    const price = el("p", "ws-price", formatMoney(card.price, card.currency));
    if (card.regular_price) price.append(" ", el("s", "", formatMoney(card.regular_price, card.currency)));
    info.append(price);
    if (card.key) info.append(el("p", "ws-key", card.key));
    if (typeof card.in_stock === "boolean") info.append(el("p", `ws-stock${card.in_stock ? "" : " out"}`, card.in_stock ? t.inStock : t.outOfStock));
    const actions = el("div", "ws-actions");
    const note = el("p", "ws-note");
    note.setAttribute("role", "status");
    if (card.in_stock !== false) actions.append(this.addButton(id, note, "primary"));
    if (this.w.host?.openProduct) {
      const page = el("button", "ws-link", t.page);
      page.type = "button";
      // The page opens behind the workspace: leave it first, so the visitor sees what they asked for.
      page.addEventListener("click", () => { this.leave(); this.w.host.openProduct(id); });
      actions.append(page);
    }
    info.append(actions, note);
    const body = el("div", "ws-sheet-body");
    body.append(media, info);
    sheet.replaceChildren(head, body);
    this.opener = opener;
    this.returnTo = null; // the comparison, when it stepped aside for this sheet (app.js)
    sheet.hidden = false;
    this.sync();
    back.focus({ preventScroll: true });
    return true;
  }

  /** `back`: return to the comparison that stepped aside for this sheet (Back, the agent's
   * close). Esc closes the sheet only: it never brings back a comparison. */
  closeSheet(focus = true, back = true) {
    if (!this.sheet || this.sheet.hidden) return;
    this.sheet.hidden = true;
    this.sync();
    const opener = this.opener, comparison = this.returnTo;
    this.opener = this.returnTo = null;
    if (!focus) return;
    if (back && comparison?.suspended && comparison.command && this.active) {
      comparison.resume();
      comparison.change();
      return;
    }
    if (opener?.isConnected) opener.focus({ preventScroll: true });
    else this.w.ui.input.focus({ preventScroll: true });
  }

  /** Add to cart: the visitor's click, through the shop's own cart (one request per click). */
  addButton(id, note, cls = "") {
    const t = this.t;
    const add = el("button", `ws-add ${cls}`.trim(), t.add);
    add.type = "button";
    add.addEventListener("click", async () => {
      if (add.disabled || !this.w.host?.addToCart) return;
      add.disabled = true;
      add.textContent = t.adding;
      let result;
      try { result = await this.w.host.addToCart(id, { quantity: 1 }); } catch { result = { ok: false }; }
      add.disabled = false;
      add.textContent = t.add;
      const ok = result?.ok !== false;
      // A product with options (colour, size) is added from the shop's own preview, which
      // shows them: the workspace steps aside and opens it.
      if (result?.error === "choose_option") {
        if (note) note.textContent = t.options;
        this.leave();
        this.w.effects?.run({ type: "open_quick_view", product_id: id }, {});
        return;
      }
      if (note) note.textContent = ok ? t.added : t.addFailed;
      if (ok) {
        window.jQuery?.(document.body).trigger("wc_fragment_refresh");
        this.w.cartChanged?.();
        if (!note) this.markAdded(add);
      }
    });
    return add;
  }

  /** A card's Add that reached the shop's cart says so in place and offers the shop's own
   * cart, as the offer card does; pressing it again would add a second one by surprise. */
  markAdded(add) {
    add.textContent = `✓ ${this.t.added}`;
    add.disabled = true;
    add.classList.add("is-added");
    const view = el("button", "va-cart-open", this.w.t.viewCart);
    view.type = "button";
    view.addEventListener("click", () => this.w.effects.openHostCart("drawer"));
    add.after(view);
  }

  // ---- pointing at products inside the workspace ---------------------------------------

  /** The products whose cards the workspace has rendered (newest last, at most 12). */
  shownCards() {
    const ids = [...this.w.ui.log.querySelectorAll(".card[data-product-id]")].map((c) => c.dataset.productId);
    return [...new Set(ids.reverse())].slice(0, 12).reverse();
  }

  /** The newest card of each product in the conversation. */
  card(id) {
    const all = this.w.ui.log.querySelectorAll(`.card[data-product-id="${CSS.escape(id)}"]`);
    return all[all.length - 1] || null;
  }

  /** highlight_products while the workspace covers the page: every card of the set gets its
   * ordinal (recommendation order), then each is focused in turn. Products without a card in
   * the workspace are reported missing, never framed on the page behind it. A later set of the
   * same turn (the server resends the reply's named products each time it names one more)
   * continues from the first card not focused yet; once the set is over, every card of it stays
   * marked (keep) until the next turn's first highlight. */
  highlight(ids = [], turn = null) {
    const before = turn != null && this.set?.turn === turn ? this.set.shown : new Set();
    this.clear(); // in one task with the marks below: nothing flickers
    const epoch = this.focusEpoch;
    const targets = [], missing = [];
    ids.slice(0, 8).forEach((id, i) => {
      const card = this.card(id);
      if (card) targets.push({ id, card, n: i + 1 });
      else missing.push(id);
    });
    if (!targets.length) return { status: "failed", detail: "no card in the workspace", shown: [], missing: missing.slice(0, 20) };
    const shown = new Set([...before].filter((id) => targets.some((t) => t.id === id)));
    this.set = { turn, shown, targets };
    for (const t of targets) if (targets.length > 1) t.card.dataset.ordinal = String(t.n);
    const step = (i) => {
      if (epoch !== this.focusEpoch) return;
      if (i >= targets.length) return this.keep();
      for (const t of targets) t.card.classList.toggle("ws-focus", t === targets[i]);
      for (const t of targets) t.card.classList.toggle("ws-kept", t !== targets[i] && shown.has(t.id));
      shown.add(targets[i].id);
      this.scrollTo(targets[i].card);
      // The last one is held as long, then the set is kept (a single card keeps its focus).
      if (targets.length > 1) this.focusTimer = setTimeout(() => step(i + 1), DWELL_MS);
    };
    const next = targets.findIndex((t) => !shown.has(t.id));
    if (next >= 0) step(next);
    else {
      // Nothing new: the cards keep the look they had.
      for (const t of targets) t.card.classList.add(targets.length > 1 ? "ws-kept" : "ws-focus");
    }
    return { status: missing.length ? "partial" : "done", detail: "workspace cards",
             shown: targets.map((t) => t.id), missing: missing.slice(0, 20) };
  }

  /** The set is over (or a new turn began): every card of it that was focused stays marked,
   * with its ordinal; the focus ring goes. A single card keeps its focus. */
  keep() {
    const set = this.set;
    if (!set || set.targets.length < 2) return;
    this.focusEpoch += 1;
    clearTimeout(this.focusTimer);
    for (const t of set.targets) {
      t.card.classList.remove("ws-focus");
      t.card.classList.toggle("ws-kept", set.shown.has(t.id));
      if (!set.shown.has(t.id)) delete t.card.dataset.ordinal;
    }
  }

  /** The products the kept set marks. */
  keptIds() {
    return this.set ? [...this.set.shown] : [];
  }

  /** Stops a focus sequence and removes the marks (a new turn, an interruption, a mode change). */
  clear() {
    this.focusEpoch += 1;
    clearTimeout(this.focusTimer);
    this.set = null;
    for (const card of this.w.ui.log.querySelectorAll(".card.ws-focus, .card.ws-kept, .card[data-ordinal]")) {
      card.classList.remove("ws-focus", "ws-kept");
      delete card.dataset.ordinal;
    }
  }

  /** Scrolls the conversation (never the page) so the card is in sight. */
  scrollTo(card) {
    const log = this.w.ui.log, r = card.getBoundingClientRect(), box = log.getBoundingClientRect();
    if (r.top >= box.top + 8 && r.bottom <= box.bottom - 8) return;
    const smooth = !matchMedia("(prefers-reduced-motion: reduce)").matches;
    log.scrollBy({ top: r.top - box.top - Math.max(16, (box.height - r.height) / 2), behavior: smooth ? "smooth" : "instant" });
  }
}
