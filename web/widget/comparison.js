// The comparison surface presents only resolved data, in canonical SKU and criterion order.
import { productImage } from "./media.js";
import { formatMoney } from "./render.js";
export const COMPARISON = new Set(["show_comparison", "focus_criterion", "next_comparison_criterion", "previous_comparison_criterion",
                                   "filter_comparison", "close_comparison"]);

const COPY = {
  en: {
    title: "Compare your options", close: "Close comparison", criteria: "Comparison criteria", unknown: "Not listed",
    differences: "Differences only", none: "No confirmed differences in these criteria.",
    inStock: "In stock", outOfStock: "Out of stock", backorder: "On backorder", stockUnknown: "Stock unknown", priceUnknown: "Price unknown",
    preview: "Quick View", product: "View product", articleLink: "Read the comparison", native: "Open full comparison",
    previous: "Previous", next: "Next", chat: "Ask the assistant", resume: "Resume comparison", count: (n) => `${n} products`,
    quick: "Quick comparison", guided: "Guided comparison", full: "Full specifications",
    needs: "Needs-based comparison", article: "Comparison article",
  },
  ar: {
    title: "قارن بين خياراتك", close: "إغلاق المقارنة", criteria: "معايير المقارنة", unknown: "غير مذكور",
    differences: "الاختلافات فقط", none: "لا توجد اختلافات مؤكدة في هذه المعايير.",
    inStock: "متوفر", outOfStock: "غير متوفر", backorder: "متاح بالطلب المسبق", stockUnknown: "التوفر غير معروف", priceUnknown: "السعر غير معروف",
    preview: "عرض سريع", product: "عرض المنتج", articleLink: "اقرأ المقارنة", native: "افتح المقارنة الكاملة",
    previous: "السابق", next: "التالي", chat: "اسأل المساعد", resume: "متابعة المقارنة", count: (n) => `${n} منتجات`,
    quick: "مقارنة سريعة", guided: "مقارنة موجّهة", full: "المواصفات الكاملة",
    needs: "مقارنة حسب احتياجاتك", article: "مقال المقارنة",
  },
};

// Labels double as bilingual cue aliases; values and their units are always supplied by the backend.
const CRITERIA = {
  noise_cancellation: ["Noise cancellation", "إلغاء الضوضاء", "ANC", "العزل", "عزل الضوضاء"],
  anc: ["Noise cancellation", "إلغاء الضوضاء", "ANC", "العزل", "عزل الضوضاء"],
  battery: ["Battery", "البطارية", "battery life", "عمر البطارية"],
  battery_life: ["Battery life", "عمر البطارية", "battery", "البطارية"],
  price: ["Price", "السعر", "cost", "التكلفة"],
  stock: ["Availability", "التوفر", "stock", "متوفر"],
  availability: ["Availability", "التوفر", "stock", "متوفر"],
  comfort: ["Comfort", "الراحة", "مريح"],
  portability: ["Portability", "سهولة الحمل", "التنقل"],
  travel: ["Travel", "السفر"],
  travel_experience: ["Travel", "السفر"],
  foldable: ["Foldable", "قابلية الطي", "الطي"],
  weight: ["Weight", "الوزن"],
  build: ["Build", "جودة التصنيع"],
  connectivity: ["Connectivity", "الاتصال"],
  bluetooth: ["Bluetooth", "بلوتوث"],
  compatibility: ["Compatibility", "التوافق"],
  microphone: ["Microphone", "الميكروفون", "mic"],
  latency: ["Latency", "زمن الاستجابة", "lag", "التأخير"],
  audio: ["Audio", "الصوت"],
  sound: ["Sound", "الصوت"],
  drivers: ["Drivers", "وحدات الصوت"],
  codec: ["Codec", "ترميز الصوت"],
  charging: ["Charging", "الشحن"],
  display: ["Display", "الشاشة", "screen"],
  camera: ["Camera", "الكاميرا"],
  performance: ["Performance", "الأداء", "processor", "المعالج"],
  storage: ["Storage", "التخزين"],
  ram: ["RAM", "الذاكرة"],
  water_resistance: ["Water resistance", "مقاومة الماء"],
  warranty: ["Warranty", "الضمان"],
};
const humanize = (key) => key.replaceAll("_", " ").replace(/^\p{L}/u, (s) => s.toUpperCase());
const criterionNames = (key) => Object.hasOwn(CRITERIA, key) ? CRITERIA[key] : [humanize(key)];
export const comparisonCueLabels = ({ criterion, labels }) => criterion ? [...(labels || []), ...criterionNames(criterion)] : [];

function node(tag, className = "", text = "") {
  const el = document.createElement(tag);
  if (className) el.className = className;
  if (text) el.textContent = text;
  return el;
}

function safeUrl(value, image = false) {
  if (typeof value !== "string" || !value) return null;
  try {
    const url = new URL(value, location.href);
    if (!["http:", "https:"].includes(url.protocol)) return null;
    return image || url.origin === location.origin ? url.href : null;
  } catch { return null; }
}

const validPayload = (c) => {
  const ids = c.product_ids, rows = c.rows;
  return typeof c.comparison_id === "string" && Array.isArray(ids) && ids.length >= 2 && ids.length <= 4 &&
    new Set(ids).size === ids.length && Array.isArray(c.products) && c.products.length === ids.length &&
    c.products.every((p, i) => p?.product_id === ids[i] && (p.name || p.name_ar)) &&
    Array.isArray(rows) && rows.length === c.criteria?.length && new Set(c.criteria).size === rows.length &&
    rows.every((r, i) => typeof r?.criterion === "string" && r.criterion === c.criteria[i] &&
      Array.isArray(r.values) && r.values.length === ids.length &&
      r.values.every((v) => v == null || typeof v === "string"));
};

const sameProducts = (a, b) => a.length === b.length && a.every((id) => b.includes(id));
const normalize = (value) => value?.trim().toLowerCase().replace(/\s+/g, " ") || null;
const differs = (row) => new Set(row.values.map(normalize).filter(Boolean)).size > 1;
const reduced = () => matchMedia("(prefers-reduced-motion: reduce)").matches;

export class Comparison {
  /** embed() returns the workspace element to render in (a non-modal part of it), or null for
   * the usual top-layer dialog over the page. openChat(): true when the conversation can show
   * beside the comparison (the workspace); otherwise the comparison steps aside for the chat. */
  constructor(root, { language, change, backToChat, openChat = () => false, quickView, canQuickView, quickViewOpen, openProduct, embed = () => null }) {
    Object.assign(this, { root, language, change, backToChat, openChat, quickView, canQuickView, quickViewOpen, openProduct, embed });
    this.revision = 0;
    this.cueEpoch = 0;
    this.dialog = node("dialog", "va-comparison");
    this.dialog.setAttribute("aria-labelledby", "va-comparison-title");
    this.dialog.addEventListener("cancel", (e) => { e.preventDefault(); this.dismiss(); });
    this.dialog.addEventListener("close", () => { if (!this.dialog.open && !this.suspended) this.dismiss(); });
    // A click outside the modal card (its backdrop) steps it aside, like Esc; Resume brings it back.
    this.dialog.addEventListener("click", (e) => { if (e.target === this.dialog && this.dialog.matches(":modal")) this.suspend(true); });
    root.append(this.dialog);
    this.resumeButton = node("button", "va-comparison-resume");
    this.resumeButton.type = "button";
    this.resumeButton.hidden = true;
    this.resumeButton.dataset.comparisonAction = "resume";
    this.resumeButton.addEventListener("click", () => { this.resume(); this.change(); });
    root.querySelector(".panel")?.insertBefore(this.resumeButton, root.querySelector(".log"));
  }

  get open() { return this.dialog.open; }
  get context() {
    const c = this.command;
    return c ? { comparison_id: c.comparison_id, product_ids: c.product_ids,
                 criteria: c.criteria, presentation: c.presentation } : null;
  }

  dismiss() {
    if (!this.command && !this.open) return;
    this.revision += 1;
    this.command = this.aliases = null;
    this.criterion = this.productId = this.anchor = null;
    this.suspended = false;
    this.resumeButton.hidden = true;
    this.dialog.close();
    this.change();
  }

  suspend(manual = true) {
    this.revision += 1;
    this.suspended = true;
    this.resumeButton.hidden = false;
    this.dialog.close();
    if (manual) {
      this.change();
      this.backToChat();
    }
  }

  resume() {
    if (!this.command || this.open || this.quickViewOpen()) return;
    this.suspended = false;
    this.resumeButton.hidden = true;
    this.place();
  }

  /** Opens where it belongs now: inside the workspace (non-modal) or over the page (modal). */
  place() {
    const box = this.embed();
    if (this.dialog.parentNode !== (box || this.root)) (box || this.root).append(this.dialog);
    this.dialog.dataset.embedded = box ? "1" : "";
    if (box) this.dialog.show();
    else this.dialog.showModal();
  }

  /** The view changed: an open comparison moves with it and keeps its state (its close event
   * fires after it is open again, so it does not dismiss). */
  rehome() {
    if (!this.open) {
      if (!this.embed() && this.dialog.parentNode !== this.root) this.root.append(this.dialog);
      return;
    }
    const focus = this.dialog.contains(this.dialog.getRootNode().activeElement);
    this.dialog.close();
    this.place();
    if (focus) this.dialog.querySelector("[data-comparison-action=close]")?.focus({ preventScroll: true });
  }

  cancelCues() {
    this.cueEpoch += 1;
    if (!this.automatic || !this.command) return;
    this.criterion = this.productId = null;
    this.paintFocus();
  }

  async run(command, where, valid) {
    const type = command.type;
    if (type === "show_comparison") {
      if (!validPayload(command)) return { status: "failed", detail: "invalid comparison data" };
      if (this.quickViewOpen()) return { status: "stale", detail: "quick view is open" };
      // The same products again (the agent rebuilt the comparison on screen, e.g. for "next"):
      // it is the same comparison, so it keeps its row and filter, and its earlier ids still
      // address it (a step the same turn sends with the old id applies here).
      const prev = this.command, same = !!prev && sameProducts(prev.product_ids, command.product_ids);
      const filters = (same || prev?.comparison_id === command.comparison_id) && this.filtered;
      const kept = same ? { criterion: this.criterion, productId: this.productId } : {};
      this.aliases = same ? new Set([...(this.aliases ?? []), prev.comparison_id]) : new Set();
      this.aliases.delete(command.comparison_id);
      this.command = command;
      this.automatic = false;
      this.manualUntil = 0;
      this.filtered = !!filters;
      this.criterion = this.visibleRows().some((r) => r.criterion === kept.criterion) ? kept.criterion : null;
      if (!same) this.anchor = null;
      this.productId = command.product_ids.includes(kept.productId) ? kept.productId : null;
      this.render();
      this.resume();
      if (this.open) this.dialog.querySelector("[data-comparison-action=close]").focus({ preventScroll: true });
      this.change();
      return { status: "done", detail: command.comparison_id, shown: command.product_ids };
    }

    const c = this.command;
    // "Close the comparison" means the one on screen, whatever id the request carries.
    if (type === "close_comparison" && c) {
      this.dismiss();
      return { status: "done", detail: c.comparison_id };
    }
    if (!c || c.comparison_id !== command.comparison_id && !this.aliases?.has(command.comparison_id)) {
      return { status: "stale", detail: "comparison changed" };
    }
    if (this.quickViewOpen()) return { status: "stale", detail: "quick view is open" };
    // "Only the differences" (or all rows again): the same switch as the toolbar's button, on
    // the comparison the agent talks about, shown again if it stepped aside for the chat.
    if (type === "filter_comparison") {
      this.setFiltered(command.differences_only !== false);
      this.resume();
      this.change();
      return { status: "done", detail: `${c.comparison_id} ${this.filtered ? "differences" : "all"}` };
    }
    const stepping = type === "next_comparison_criterion" ? 1 : type === "previous_comparison_criterion" ? -1 : 0;
    const criterion = stepping ? this.step(stepping) : command.criterion;
    // Past the first or last row: nothing to move to, but the comparison the agent talks about
    // is shown (it may have stepped aside for the chat), and the ack says why it did not move.
    if (stepping && !criterion) {
      this.resume();
      this.change();
      return { status: "skipped", detail: stepping < 0 ? "already at the first criterion" : "already at the last criterion" };
    }
    const productId = command.product_id;
    if (criterion && !this.visibleRows().some((r) => r.criterion === criterion)) {
      return { status: "skipped", detail: "criterion unavailable or filtered" };
    }
    if ((!criterion && !productId) || (productId && !c.product_ids.includes(productId))) {
      return { status: "skipped", detail: "comparison focus target unavailable" };
    }
    const epoch = this.cueEpoch;
    const expired = () => valid() || (this.command !== c ? "comparison changed" :
      this.cueEpoch !== epoch ? "cancelled" : this.quickViewOpen() ? "quick view is open" : null);
    const products = c.products.filter((p) => p.product_id === productId);
    const row = c.rows.find((r) => r.criterion === criterion);
    const cue = { type: "focus_criterion", criterion, products, labels: [row?.label, row?.label_ar].filter(Boolean) };
    const timing = where.comparisonCue ? await where.comparisonCue(cue, expired) : null;
    const reason = expired() || (typeof timing === "string" ? timing : null);
    if (reason) return { status: ["interrupted", "cancelled", "mode expanded"].includes(reason) ? "cancelled" : "stale", detail: reason };
    this.resume();
    this.focus(criterion, productId, true);
    return { status: "done", detail: [c.comparison_id, criterion, productId].filter(Boolean).join(" "),
             ...(productId && { shown: [productId] }), ...(timing && { timing }) };
  }

  setFiltered(on) {
    this.revision += 1;
    this.filtered = on;
    if (!this.visibleRows().some((r) => r.criterion === this.criterion)) this.criterion = null;
    this.filterButton.setAttribute("aria-pressed", String(on));
    this.drawRows();
  }

  visibleRows() {
    // A row no product has a value for says nothing (unless that is all there is).
    const rows = this.command.rows, said = rows.filter((r) => r.values.some(normalize));
    return this.filtered ? rows.filter(differs) : said.length ? said : rows;
  }

  /** The row `delta` away among the shown rows, counted from the focused row, or else from the
   * last one focused (an automatic focus ends with the agent's sentence, and "differences only"
   * may hide it): its place in the full table keeps next/previous where the visitor was. */
  step(delta) {
    const rows = this.command.rows, shown = new Set(this.visibleRows().map((r) => r.criterion));
    const from = rows.findIndex((r) => r.criterion === (this.criterion ?? this.anchor));
    for (let i = from + delta; i >= 0 && i < rows.length; i += delta) {
      if (shown.has(rows[i].criterion)) return rows[i].criterion;
    }
  }

  focus(criterion, productId, automatic = false) {
    this.automatic = automatic;
    this.criterion = criterion;
    if (criterion) this.anchor = criterion;
    this.productId = productId;
    this.paintFocus();
    if (!automatic || performance.now() > (this.manualUntil ?? 0)) this.reveal();
  }

  reveal() {
    const target = this.criterion ? this.rowElements.get(this.criterion) : this.productElements.get(this.productId);
    if (!target) return;
    const bounds = this.scroll.getBoundingClientRect(), rect = target.getBoundingClientRect();
    if (rect.top >= bounds.top && rect.bottom <= bounds.bottom && rect.left >= bounds.left && rect.right <= bounds.right) return;
    target.scrollIntoView({ behavior: reduced() ? "instant" : "smooth", block: "nearest", inline: "nearest" });
  }

  paintFocus() {
    for (const [k, el] of this.rowElements) {
      el.dataset.active = String(k === this.criterion);
      if (k === this.criterion) el.querySelector("th").setAttribute("aria-current", "true");
      else el.querySelector("th").removeAttribute("aria-current");
    }
    for (const [k, el] of this.productElements) el.dataset.active = String(k === this.productId);
    const keys = this.visibleRows().map((r) => r.criterion);
    const index = keys.indexOf(this.criterion);
    this.previous.disabled = !this.step(-1);
    this.next.disabled = !this.step(1);
    this.progress.textContent = keys.length ? `${index + 1} / ${keys.length}` : "—";
  }

  render() {
    const c = this.command;
    if (!c) return;
    const lang = this.language(), t = COPY[lang] || COPY.en;
    this.resumeButton.textContent = t.resume;
    // A short "A vs B" title names the products; the generic title is kept for larger sets.
    const names = c.products.map(p => (lang === "ar" && p.name_ar) || p.name || p.name_ar).filter(Boolean);
    const title = node("h2", "", names.length === 2 ? names.join(lang === "ar" ? " مقابل " : " vs ") : t.title);
    title.dir = "auto";
    title.id = "va-comparison-title";
    const header = node("div", "va-comparison-header"), heading = node("div");
    heading.append(title, node("p", "", `${t.count(c.product_ids.length)} · ${t[c.presentation] || t.guided}`));
    const button = (action, text, click) => {
      const b = node("button", "", text);
      b.type = "button";
      b.dataset.comparisonAction = action;
      b.addEventListener("click", click);
      return b;
    };
    const close = button("close", "×", () => this.dismiss());
    close.setAttribute("aria-label", t.close);
    close.autofocus = true;
    header.append(heading, close);

    const bar = node("div", "va-comparison-toolbar");
    const filter = this.filterButton = button("differences", t.differences, () => {
      this.setFiltered(!this.filtered);
      this.change();
    });
    filter.setAttribute("aria-pressed", String(this.filtered));
    bar.append(node("strong", "", t.criteria), filter);
    this.scroll = node("div", "va-comparison-scroll");
    this.scroll.tabIndex = 0;
    this.scroll.setAttribute("role", "region");
    this.scroll.setAttribute("aria-label", t.criteria);
    const manual = () => { this.manualUntil = performance.now() + 4000; };
    for (const event of ["wheel", "pointerdown", "touchstart", "keydown"]) this.scroll.addEventListener(event, manual, { passive: true });

    const table = node("table", "va-comparison-table");
    table.style.setProperty("--products", c.product_ids.length);
    const head = node("thead"), productRow = node("tr");
    const first = node("th");
    first.scope = "col";
    first.append(node("span", "va-comparison-sr", t.criteria));
    productRow.append(first);
    this.productElements = new Map();
    for (const p of c.products) {
      const th = node("th", "va-comparison-product");
      th.scope = "col";
      th.dataset.productId = p.product_id;
      const card = node("div", "va-comparison-card");
      const name = node("strong", "", (lang === "ar" && p.name_ar) || p.name || p.name_ar);
      name.dir = "auto";
      const img = node("img");
      card.append(img);
      productImage(img, { sku: p.product_id, colours: Object.values(p.options || {}),
        fallback: safeUrl(p.image_url || p.image, true), alt: name.textContent });
      card.append(name);
      let price = t.priceUnknown;
      // The store's own card format ("1,799 SAR"), as in the widget's product cards.
      if (Number.isFinite(p.price) && p.currency) price = formatMoney(p.price, p.currency);
      card.append(node("b", "", price));
      const state = p.stock_status ?? (p.in_stock === true ? "instock" : p.in_stock === false ? "outofstock" : null);
      const stock = node("small", "", { instock: t.inStock, outofstock: t.outOfStock, onbackorder: t.backorder }[state] || t.stockUnknown);
      stock.dataset.stock = state || "unknown";
      card.append(stock);
      const actions = node("div", "va-comparison-actions");
      if (this.canQuickView()) {
        const quick = button("quick-view", t.preview, async () => {
          this.revision += 1;
          if (quick.disabled) return;
          quick.disabled = true;
          try { await this.quickView(p.product_id); }
          finally { quick.disabled = false; }
        });
        quick.dataset.productId = p.product_id;
        quick.setAttribute("aria-label", `${t.preview}: ${name.textContent}`);
        actions.append(quick);
      }
      const product = button("product", t.product, () => this.openProduct(p.product_id));
      product.setAttribute("aria-label", `${t.product}: ${name.textContent}`);
      actions.append(product);
      card.append(actions);
      th.append(card);
      productRow.append(th);
      this.productElements.set(p.product_id, th);
    }
    head.append(productRow);
    const body = node("tbody");
    table.append(head, body);
    this.scroll.append(table);

    const foot = node("div", "va-comparison-footer");
    const links = node("div", "va-comparison-links");
    links.append(button("chat", t.chat, () => this.openChat() || this.suspend()));
    for (const [action, raw, label] of [["article", c.article_url, t.articleLink], ["native", c.native_url, t.native]]) {
      const href = safeUrl(raw);
      if (!href) continue;
      const link = node("a", "", label);
      link.href = href;
      link.dataset.comparisonAction = action;
      links.append(link);
    }
    const nav = node("div", "va-comparison-nav");
    const step = (direction) => {
      const criterion = this.step(direction);
      if (!criterion) return;
      this.revision += 1;
      this.focus(criterion, null);
    };
    this.previous = button("previous", t.previous, () => step(-1));
    this.next = button("next", t.next, () => step(1));
    this.progress = node("output");
    this.progress.setAttribute("aria-live", "polite");
    nav.append(this.previous, this.progress, this.next);
    foot.append(links, nav);
    const drawRows = this.drawRows = () => {
      const rows = this.visibleRows();
      this.rowElements = new Map();
      body.replaceChildren();
      for (const row of rows) {
        const tr = node("tr", "va-comparison-row");
        tr.dataset.criterion = row.criterion;
        tr.dataset.different = String(differs(row));
        const label = lang === "ar" ? row.label_ar || criterionNames(row.criterion)[1] || row.label :
          row.label || criterionNames(row.criterion)[0];
        const th = node("th", "", label || humanize(row.criterion));
        th.scope = "row";
        tr.append(th);
        for (const value of row.values) {
          const known = typeof value === "string" && !!value.trim();
          const td = node("td", known ? "" : "va-comparison-unknown", known ? value : t.unknown);
          td.dir = "auto";
          tr.append(td);
        }
        this.rowElements.set(row.criterion, tr);
        body.append(tr);
      }
      if (!rows.length) {
        const empty = node("tr"), cell = node("td", "va-comparison-empty", this.filtered ? t.none : t.unknown);
        cell.colSpan = c.product_ids.length + 1;
        empty.append(cell);
        body.append(empty);
      }
      this.paintFocus();
    };
    drawRows();
    this.dialog.dataset.comparisonId = c.comparison_id;
    this.dialog.dataset.presentation = c.presentation;
    this.dialog.lang = lang;
    this.dialog.dir = lang === "ar" ? "rtl" : "ltr";
    this.dialog.replaceChildren(header, bar, this.scroll, foot);
  }
}
