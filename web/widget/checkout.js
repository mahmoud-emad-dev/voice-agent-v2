// The guided checkout: the shop's own cart, edited and ordered beside the assistant.
// The server owns prices, discounts, delivery, payment options and the order; this only shows
// its answers. An order is placed by the Place order
// click, or by the visitor's own spoken or typed confirmation, which the server checks.
import { productImage } from "./media.js";
import { shopCartChanged } from "./host.js";
import { formatMoney } from "./render.js";

const COPY = {
  en: {
    title: "Checkout", close: "Close checkout", native: "Use the shop's checkout",
    subtitle: (shop) => [shop, "A few simple steps, with your assistant beside you"].filter(Boolean).join(" · "),
    secure: "Secure payment by the shop",
    steps: ["Items", "Delivery", "Payment", "Confirm"],
    stepSub: [(n) => (n === 1 ? "1 item" : `${n} items`), "Who and where", "How you pay", "Place it"],
    nextTo: ["", "Continue to delivery", "Continue to payment", "Continue to confirm"],
    stepOf: (n, all) => `Step ${n} of ${all}`, total: "Total",
    back: "Back", edit: "Edit", remove: "Remove", less: "Less", more: "More",
    coupon: "Promo code", apply: "Apply", removeCoupon: "Remove code", empty: "Your cart is empty.",
    itemsTitle: "Your items", itemsNote: "Check quantities and options before we go on", each: (p) => `${p} each`,
    whoWhere: "Who and where?", delivery: "Delivery", payHow: "How will you pay?",
    reviewTitle: "Review your order", reviewNote: "You can change anything", shipTo: "Ship to",
    summary: "Order summary", items: "Items", discount: "Discount", shipping: "Delivery", tax: "Tax", total: "Total", free: "Free",
    ask: "Have a question? Ask the assistant by voice or text", askExamples: "“Which delivery is fastest?” · “Is there a promo code?”",
    recommended: "Recommended",
    fields: { first_name: "First name", last_name: "Last name", email: "Email", phone: "Phone",
              address_1: "District and street", city: "City", postcode: "Postcode" },
    required: "Required", badEmail: "Enter a valid email", noRates: "Delivery is calculated when your address is complete.",
    chooseRate: "Choose a delivery option to continue.",
    pay: { cod: "Pay on delivery", cheque: "Online payment", bacs: "Bank transfer",
           mada: "mada", card: "Visa / Mastercard", applepay: "Apple Pay", tabby: "Tabby", tamara: "Tamara" },
    payNote: { cod: "Pay when your order arrives.", bacs: "Transfer the total after ordering.",
               tabby: "Split into 4 payments.", tamara: "Split your payment." },
    noCharge: "This is a demonstration: no amount is charged and no card details are asked for.",
    place: "Place order", placing: "Placing your order…", loading: "Loading…",
    stale: "Something changed in your order. Please check it again, then place it.",
    incomplete: "Something is still missing here. Complete it, then place your order.",
    busy: "Your order is already being placed.", unknown: "We could not confirm your order. Check your email before trying again.",
    failed: "That did not work. Please try again.", retry: "Try again", couponBad: "This code cannot be used on your cart.",
    done: "Thank you! Your order is placed.", orderNo: (n) => `Order #${n}`, nextSteps: "A confirmation is on its way to your email.",
    payWith: "Payment", keepShopping: "Continue shopping",
    choosePayment: "Choose a payment method to continue.",
  },
  ar: {
    title: "إتمام الطلب", close: "إغلاق", native: "صفحة الدفع في المتجر",
    subtitle: (shop) => [shop, "خطوات بسيطة ومساعدك معاك"].filter(Boolean).join(" · "),
    secure: "دفع آمن من المتجر",
    steps: ["المنتجات", "الشحن", "الدفع", "التأكيد"],
    stepSub: [(n) => (n === 1 ? "قطعة واحدة" : n === 2 ? "قطعتين" : n <= 10 ? `${n} قطع` : `${n} قطعة`), "لمين وفين", "طريقة الدفع", "اطلب"],
    nextTo: ["", "متابعة للشحن", "متابعة للدفع", "متابعة للتأكيد"],
    stepOf: (n, all) => `خطوة ${n} من ${all}`, total: "الإجمالي",
    back: "رجوع", edit: "تعديل", remove: "إزالة", less: "أقل", more: "أكثر",
    coupon: "كود الخصم", apply: "تطبيق", removeCoupon: "إزالة الكود", empty: "سلتك فارغة.",
    itemsTitle: "منتجاتك", itemsNote: "راجع الكميات والألوان قبل ما نكمل", each: (p) => `${p} للقطعة`,
    whoWhere: "لمين وفين؟", delivery: "التوصيل", payHow: "كيف تبي تدفع؟",
    reviewTitle: "راجع طلبك", reviewNote: "كل حاجة تقدر تعدلها", shipTo: "الشحن إلى",
    summary: "ملخص الطلب", items: "المنتجات", discount: "الخصم", shipping: "التوصيل", tax: "الضريبة", total: "الإجمالي", free: "مجاني",
    ask: "عندك سؤال؟ اسأل المساعد بصوتك أو بالكتابة", askExamples: "«أي توصيل أسرع؟» · «فيه كود خصم؟»",
    recommended: "موصى به",
    fields: { first_name: "الاسم الأول", last_name: "اسم العائلة", email: "البريد الإلكتروني", phone: "الجوال",
              address_1: "الحي والشارع", city: "المدينة", postcode: "الرمز البريدي" },
    required: "مطلوب", badEmail: "أدخل بريدًا إلكترونيًا صحيحًا", noRates: "تُحسب رسوم التوصيل بعد اكتمال العنوان.",
    chooseRate: "اختر طريقة التوصيل للمتابعة.",
    pay: { cod: "الدفع عند الاستلام", cheque: "دفع إلكتروني", bacs: "تحويل بنكي",
           mada: "مدى", card: "فيزا / ماستركارد", applepay: "Apple Pay", tabby: "تابي", tamara: "تمارا" },
    payNote: { cod: "ادفع عند وصول طلبك.", bacs: "حوّل المبلغ بعد الطلب.",
               tabby: "قسّمها على 4 دفعات.", tamara: "قسّم دفعتك." },
    noCharge: "هذا عرض تجريبي: لا يُخصم أي مبلغ ولا نطلب بيانات بطاقتك.",
    place: "تأكيد الطلب", placing: "جارٍ تأكيد طلبك…", loading: "جارٍ التحميل…",
    stale: "تغيّر شيء في طلبك. راجعه مرة أخرى ثم أكّده.",
    incomplete: "باقي شيء ناقص هنا. أكمله ثم أكّد طلبك.",
    busy: "طلبك قيد التأكيد الآن.", unknown: "تعذر التأكد من طلبك. راجع بريدك قبل المحاولة مرة أخرى.",
    failed: "لم ينجح ذلك. حاول مرة أخرى.", retry: "حاول مرة أخرى", couponBad: "لا يمكن استخدام هذا الكود على سلتك.",
    done: "شكرًا لك! تم تأكيد طلبك.", orderNo: (n) => `طلب رقم ${n}`, nextSteps: "ستصلك رسالة التأكيد على بريدك.",
    payWith: "الدفع", keepShopping: "متابعة التسوق",
    choosePayment: "اختر طريقة الدفع للمتابعة.",
  },
};
const FIELDS = ["first_name", "last_name", "phone", "email", "city", "address_1", "postcode"];
const AUTOCOMPLETE = { first_name: "given-name", last_name: "family-name", email: "email", phone: "tel",
                       address_1: "street-address", city: "address-level2", postcode: "postal-code" };
// The demonstration shops take no real payment: their one offline method ("cheque" in WooCommerce)
// stands for the ways a shopper pays online. Every choice sends that same method; the choice
// itself is only shown. A shop that really takes cheques needs its own words here.
const OFFLINE = "cheque";
const ONLINE = ["mada", "card", "applepay", "tabby", "tamara"];
const PAY_ICON = { cod: "💵", bacs: "🏦", mada: "mada", card: "VISA", applepay: "Pay", tabby: "tabby", tamara: "tamara" };
const LAST = 3; // the review: four steps, 0..3
// The step names the backend uses (the agent's state contract), by index; "placed" is the thank-you.
export const STEP_IDS = ["cart", "shipping", "payment", "review"];
const SAVE_AFTER_MS = 900; // details complete and no key pressed for this long: the shop gets them
const TOUCH_MS = 2000; // how long the assistant's touch stays visible
const KEY = "kitra-checkout"; // the payment choice, kept over a reload

const el = (tag, cls, text) => {
  const n = document.createElement(tag);
  if (cls) n.className = cls;
  if (text != null) n.textContent = text;
  return n;
};
const button = (cls, text, onClick, label) => {
  const b = el("button", cls, text);
  b.type = "button";
  if (label) b.setAttribute("aria-label", label);
  b.addEventListener("click", onClick);
  return b;
};
const picture = (line, cls) => {
  // The shop's own picture first; one that fails to load is dropped, never shown broken.
  const box = el("span", cls);
  const img = el("img");
  img.loading = "lazy";
  box.append(img);
  productImage(img, { sku: line.sku || line.product_id, colours: Object.values(line.options || {}), fallback: line.image, alt: line.name });
  return box;
};

/** What changed between two views, as the keys the render marks (`line:<key>`, `field:<name>`,
 * `rate:<id>`, `coupon:<code>`): a change the visitor did not make here is shown briefly. */
export function changedKeys(before, after) {
  const keys = new Set();
  if (!before || !after) return keys;
  const old = new Map(before.lines.map((l) => [l.key, l]));
  for (const l of after.lines) {
    const o = old.get(l.key);
    if (!o || o.quantity !== l.quantity || JSON.stringify(o.options) !== JSON.stringify(l.options)) keys.add(`line:${l.key}`);
  }
  for (const f of FIELDS) if ((before.address[f] || "") !== (after.address[f] || "")) keys.add(`field:${f}`);
  const rate = (v) => v.shipping_rates.find((r) => r.selected)?.rate_id;
  if (rate(after) && rate(after) !== rate(before)) keys.add(`rate:${rate(after)}`);
  const codes = new Set(before.coupons.map((c) => c.code));
  for (const c of after.coupons) if (!codes.has(c.code)) keys.add(`coupon:${c.code}`);
  return keys;
}

export class GuidedCheckout {
  /** A view of its own beside the assistant, never inside the workspace. */
  constructor(root, { api, language, changed, openNative, shopName, ask, turn }) {
    Object.assign(this, { root, api, language, changed, openNative, shopName, ask, turn });
    this.dialog = el("dialog", "va-checkout");
    this.dialog.setAttribute("aria-labelledby", "va-checkout-title");
    this.dialog.addEventListener("cancel", (e) => { e.preventDefault(); this.close(); });
    // It opens non-modal (show()), and Esc sends "cancel" only to a modal dialog: Esc inside it,
    // or on the page's body when focus fell there (a step re-rendered under it), closes it here,
    // but never while the order is being placed.
    document.addEventListener("keydown", (e) => {
      if (e.key !== "Escape" || e.defaultPrevented || !this.dialog.open || this.busy === this.t.placing) return;
      if (!e.composedPath().includes(this.dialog) && e.target !== document.body) return;
      e.preventDefault();
      e.stopPropagation();
      this.close();
    });
    root.append(this.dialog);
    const saved = JSON.parse(sessionStorage.getItem(KEY) || "{}");
    this.step = 0;
    this.payment = saved.payment || "";
    this.payAs = saved.payAs || ""; // which of ONLINE the visitor picked, for the words only
    this.message = "";
    this.draft = {}; // what the visitor typed and has not saved yet: it survives a redraw
    this.touched = new Map(); // key -> when the assistant (or the shop) changed it
    this.events = { started: 0, actions: 0 };
  }

  get open() { return this.dialog.open; }
  get t() { return COPY[this.language() === "ar" ? "ar" : "en"]; }

  /** Every opening starts at the items: the visitor sees what they are
   * ordering before anything is asked of them. While it is open, `step` moves it on: "cart"
   * after the agent edited the cart, "review" when it asked to place the order: the Place order
   * button is then focused and marked, never pressed (only the visitor does).
   * Resolves to the command's ack: open on the screen is not enough, the order must be read. */
  async show(step, orderId) {
    const siteHead = document.querySelector("header, .site-header, #masthead")?.getBoundingClientRect();
    this.dialog.style.setProperty("--va-site-top", `${siteHead && siteHead.bottom > 0 ? Math.round(siteHead.bottom) : 0}px`);
    const wasOpen = this.dialog.open && !!this.view;
    if (!this.dialog.open) {
      this.step = 0;
      this.openedIn = this.turn?.();
      this.mount(); // non-modal: the assistant stays usable beside it
    }
    if (step === "placed") { // a spoken confirmation the shop accepted: the same thank-you
      Object.assign(this, { order: { order_id: orderId, lines: this.view?.lines || [] }, step: 0, armed: false, busy: "", message: "" });
      sessionStorage.removeItem(KEY);
      shopCartChanged();
      this.changed?.();
      this.render();
      return { status: "done" };
    }
    this.events.started ||= performance.now();
    this.order = null;
    this.armed = false;
    this.asked = step; // for a retry
    this.busy = this.t.loading;
    this.render();
    const before = this.view;
    // The window is open and offers a retry: "failed" would have the assistant say it never opened.
    if (!await this.load(this.read())) return { status: "partial", detail: `checkout open, order not read: ${this.why}` };
    if (wasOpen) this.touch(changedKeys(before, this.view)); // the assistant changed it while open
    if (step === "cart") {
      this.step = 0;
      shopCartChanged(); // the shop's own cart drawer
      this.changed?.();
    } else if (STEP_IDS.includes(step) && wasOpen) {
      const target = this.reachable(step);
      // The assistant moves the visitor on: Continue shows a short press first.
      if (target > this.step) await this.pressContinue();
      this.step = target;
      this.armed = step === "review" && this.step === LAST;
      // The agent asked to place it but no payment is chosen (its review says missing:
      // payment): the same hint as Continue gives, on the choices.
      if (step === "review" && this.step === 2) {
        this.askPayment();
        return { status: "done" };
      }
    }
    this.render();
    this.changed?.();
    if (this.armed) this.dialog.querySelector(".va-place")?.focus();
    return { status: "done" };
  }

  /** The cart changed outside this view (the shop's own page, the assistant): read it again and
   * mark what changed. Calls that arrive while one runs are folded into one more read. */
  async sync() {
    if (!this.open || this.order || !this.view) return;
    if (this.syncing || this.busy) { this.syncAgain = true; return; }
    this.syncing = true;
    try {
      do {
        this.syncAgain = false;
        const r = await this.api.checkout("/view", { payment_method: this.payment || "" });
        if (!r.ok || !this.open || r.data.revision === this.revision) continue;
        const keys = changedKeys(this.view, r.data.view);
        this.adopt(r.data);
        if (!this.view.lines.length) this.step = 0;
        this.touch(keys);
        this.render();
      } while (this.syncAgain && this.open);
    } finally {
      this.syncing = false;
    }
  }

  /** Mark what the visitor did not change here: a soft tint that fades (widget CSS). */
  touch(keys) {
    const now = performance.now();
    for (const k of keys) {
      this.touched.set(k, now);
      if (k.startsWith("field:")) delete this.draft[k.slice(6)]; // the new value wins over an old draft
    }
    if (!keys.size) return;
    clearTimeout(this.touchTimer);
    this.touchTimer = setTimeout(() => {
      this.touched.clear();
      for (const n of this.dialog.querySelectorAll(".va-touched")) n.classList.remove("va-touched");
    }, TOUCH_MS);
  }

  /** Give `node` the assistant's touch if `key` changed a moment ago (the fade continues
   * where it was across a redraw). */
  mark(node, key) {
    const at = this.touched.get(key);
    if (at == null) return node;
    node.classList.add("va-touched");
    node.style.setProperty("--va-touch-delay", `${-Math.round(performance.now() - at)}ms`);
    return node;
  }

  /** The assistant moves on for the visitor: Continue glows as pressed for a moment. */
  async pressContinue() {
    const next = this.dialog.querySelector(".va-next");
    if (!next) return;
    next.classList.add("va-pressed");
    await new Promise((resolve) => setTimeout(resolve, matchMedia("(prefers-reduced-motion: reduce)").matches ? 0 : 450));
  }

  /** No payment chosen at the payment step: say so beside the choices and focus the first. */
  askPayment() {
    this.payHint = true;
    this.render();
    this.dialog.querySelector(".va-option[data-method]")?.focus();
  }

  mount() {
    this.dialog.show();
  }

  /** The phone's Back: the step before, if there is one (never away from an order being placed). */
  stepBack() {
    if (this.busy === this.t.placing) return true;
    if (this.order || !this.step) return false;
    this.go(this.step - 1);
    return true;
  }

  close() {
    this.dialog.close();
    this.changed?.();
  }

  /** The step the assistant's `step` leads to: never past a gap, and never past the items in the
   * same reply that opened them (the visitor has not answered yet). */
  reachable(step) {
    if (this.step === 0 && this.openedIn && this.openedIn === this.turn?.()) return 0;
    return Math.min(STEP_IDS.indexOf(step), this.firstOpenStep());
  }

  firstOpenStep() {
    const v = this.view;
    if (!v?.lines.length) return 0;
    if (!this.complete(v.address)) return 1;
    if (v.needs_shipping && !v.shipping_rates.some((r) => r.selected)) return 1;
    return this.payment && v.payment_methods.includes(this.payment) ? LAST : 2;
  }

  /** Every detail is required, the postcode only where the shop asks for one. */
  required(field) { return field !== "postcode" || !!this.view?.needs_postcode; }

  complete(a) { return FIELDS.every((f) => !this.required(f) || (a[f] || "").trim()) && /.+@.+\..+/.test(a.email); }

  /** Reading changes nothing, so a call lost on a weak connection is made again (three in all). */
  async read() {
    const started = performance.now();
    for (let attempt = 1; ; attempt++) {
      const r = await this.api.checkout("/view", { payment_method: this.payment || "" });
      const lost = r.status === 0 || r.status === 429 || r.status >= 500;
      if (r.ok || !lost || attempt === 3 || !this.open || performance.now() - started > 8000) return r;
      await new Promise((next) => setTimeout(next, attempt * 600));
    }
  }

  async load(call, failText) {
    this.busy = this.busy || this.t.loading;
    this.render();
    const r = await call;
    this.busy = "";
    if (r.ok) {
      this.adopt(r.data);
      this.message = "";
      this.save();
    } else {
      this.why = r.data?.detail?.code || r.data?.code || (r.status ? `http ${r.status}` : "network");
      this.message = failText || this.t.failed;
    }
    this.render();
    if (this.syncAgain) queueMicrotask(() => this.sync()); // a change from outside arrived meanwhile
    return r.ok;
  }

  async edit(body) {
    this.events.actions += 1;
    const ok = await this.load(this.api.checkout("/cart", { ...body, payment_method: this.payment }),
                               body.op === "apply_coupon" ? this.t.couponBad : undefined);
    if (ok) {
      shopCartChanged(); // the shop's own cart drawer
      this.changed?.();
    }
  }

  /** The backend's answer becomes the view; a payment it noted (the assistant chose it) wins. */
  adopt(data) {
    this.view = data.view;
    this.revision = data.revision;
    if (typeof data.payment_method === "string" && data.payment_method && data.view.payment_methods.includes(data.payment_method)) {
      this.payment = data.payment_method;
    }
  }

  /** What the backend reads in the page state: open, the step's name, and what is still
   * missing (field names only, never values). */
  state() {
    if (!this.open) return { open: false, step: null, missing: [] };
    if (this.order) return { open: true, step: "placed", missing: [] };
    const v = this.view;
    const missing = [];
    if (v?.lines.length) {
      for (const f of FIELDS) if (this.required(f) && !(v.address[f] || "").trim()) missing.push(f);
      if (v.needs_shipping && !v.shipping_rates.some((r) => r.selected)) missing.push("rate");
      if (!this.payment || !v.payment_methods.includes(this.payment)) missing.push("payment");
    }
    return { open: true, step: STEP_IDS[this.step], missing };
  }

  /** The assistant changed the checkout on the backend (`checkout_updated`): read the newest
   * state (never the command's own payload), move to `step` when given, and mark what changed. */
  async updated({ changed = [], step, pay_as } = {}) {
    if (!this.open || this.order) return { status: "skipped", detail: "checkout not open" };
    const before = this.view;
    // A payment the visitor named to the assistant: the backend holds it, not this view.
    const paid = Array.isArray(changed) && changed.includes("payment");
    if (paid) this.payAs = pay_as || "";
    const ok = await this.load(this.api.checkout("/view", { payment_method: paid ? "" : this.payment || "" }));
    if (!ok) return { status: "failed", detail: "checkout view unreadable" };
    const keys = changedKeys(before, this.view);
    for (const c of Array.isArray(changed) ? changed : []) {
      if (c === "rate") keys.add(`rate:${this.view.shipping_rates.find((r) => r.selected)?.rate_id}`);
      else if (c === "payment") keys.add(`pay:${this.payment}`);
      else if (c === "coupon") this.view.coupons.forEach((x) => keys.add(`coupon:${x.code}`));
      else if (typeof c === "string") keys.add(c);
    }
    this.touch(keys);
    const target = STEP_IDS.includes(step) ? this.reachable(step) : this.step;
    if (target !== this.step) {
      if (target > this.step) await this.pressContinue();
      this.go(target);
    } else {
      this.render();
    }
    this.changed?.();
    return { status: "done", detail: `checkout re-read at ${STEP_IDS[this.step]}` };
  }

  save() { sessionStorage.setItem(KEY, JSON.stringify({ payment: this.payment, payAs: this.payAs })); }

  /** The chosen payment in the visitor's words ("" when none is chosen). */
  payName() {
    const name = this.payment === OFFLINE && ONLINE.includes(this.payAs) ? this.payAs : this.payment;
    return this.t.pay[name] || name;
  }

  go(step) {
    this.step = Math.max(0, Math.min(LAST, step));
    this.message = "";
    this.payHint = false;
    this.rateHint = false;
    this.save();
    this.render();
    this.dialog.querySelector(".va-checkout-main")?.scrollTo?.({ top: 0 });
    this.changed?.(); // the page state names the step
  }

  money(amount) {
    const currency = this.view?.totals.currency || "SAR";
    return formatMoney(amount, currency);
  }

  count() { return (this.view?.lines || []).reduce((n, l) => n + l.quantity, 0); }

  render() {
    const t = this.t;
    const d = this.dialog;
    const host = d.getRootNode().host;
    host.style.setProperty("--va-co-foot", "0px");
    // A redraw keeps the field the visitor is typing in, and where.
    const focused = d.querySelector("input:focus");
    const caret = focused && { name: focused.name, start: focused.selectionStart, end: focused.selectionEnd };
    d.dir = this.language() === "ar" ? "rtl" : "ltr";
    d.replaceChildren();
    d.dataset.step = this.order ? "done" : String(this.step);
    d.append(this.renderHead());
    if (this.order) return this.renderDone(d);
    const body = el("div", "va-checkout-body");
    const main = el("div", "va-checkout-main");
    body.append(main);
    d.append(body);
    if (!this.view) {
      main.append(el("p", "va-checkout-note", this.busy || this.message || t.loading));
      // The first read failed: a way on from here, never a dead end.
      if (!this.busy && this.message) {
        const ways = el("div", "va-checkout-btns");
        ways.append(button("va-primary va-retry", t.retry, () => this.show(this.asked)),
                    button("va-link va-native", t.native, () => { this.close(); this.openNative?.(); }));
        main.append(ways);
      }
      return;
    }
    [this.renderCart, this.renderShipping, this.renderPayment, this.renderReview][this.step].call(this, main);
    if (this.message) {
      const alert = el("p", "va-checkout-error", this.message);
      alert.setAttribute("role", "alert");
      main.append(alert);
    }
    body.append(this.renderSide());
    const foot = d.appendChild(this.renderFoot());
    host.style.setProperty("--va-co-foot", `${foot.offsetHeight}px`); // the voice's circle stands above it
    if (this.busy) d.setAttribute("aria-busy", "true");
    else d.removeAttribute("aria-busy");
    if (caret) {
      const input = d.querySelector(`input[name="${caret.name}"]`);
      input?.focus({ preventScroll: true });
      try { input?.setSelectionRange(caret.start, caret.end); } catch { /* type=email has no selection */ }
    }
  }

  renderHead() {
    const t = this.t;
    const head = el("div", "va-checkout-head"); // not a <header>: the looks style the chat's header
    const title = el("div", "va-checkout-title");
    const words = el("div");
    const h2 = el("h2", null, t.title);
    h2.id = "va-checkout-title";
    words.append(h2, el("small", null, t.subtitle(this.shopName?.())));
    title.append(el("span", "va-checkout-mark"), words);
    head.append(el("p", "va-checkout-secure", t.secure), title, button("va-checkout-x", "×", () => this.close(), t.close));
    if (this.order) return head;
    const steps = el("ol", "va-checkout-steps");
    steps.style.setProperty("--va-progress", String(this.step / LAST));
    const subs = [t.stepSub[0](this.count()), t.stepSub[1], this.payName() || t.stepSub[2], t.stepSub[3]];
    t.steps.forEach((name, i) => {
      const li = el("li", i === this.step ? "current" : i < this.step ? "done" : "");
      // A step already done is a way back to it.
      const dot = i < this.step ? button("va-step-dot", "✓", () => this.go(i), `${t.edit}: ${name}`) : el("span", "va-step-dot", String(i + 1));
      li.append(dot, el("span", "va-step-name", name), el("small", null, subs[i]));
      if (i === this.step) li.setAttribute("aria-current", "step");
      steps.append(li);
    });
    head.append(steps);
    // A phone shows one step at a time: back, "Step n of 4" over the step's
    // name and a thin progress line, in place of the strip of tabs (widget.css hides one or the other).
    const phone = el("div", "va-co-phone");
    if (this.step > 0) phone.append(button("va-co-up", "", () => this.go(this.step - 1), t.back));
    const where = el("div", "va-co-where");
    where.append(el("small", null, t.stepOf(this.step + 1, LAST + 1)), el("strong", null, t.steps[this.step]));
    phone.append(where, el("span", "va-co-bar"));
    head.append(phone);
    return head;
  }

  renderFoot() {
    const t = this.t;
    const foot = el("div", "va-checkout-foot");
    const buttons = el("div", "va-checkout-btns");
    if (this.step > 0) buttons.append(button("va-secondary va-back", t.back, () => this.go(this.step - 1)));
    if (this.step < LAST) {
      const next = button("va-primary va-next", t.nextTo[this.step + 1], () => this.continue());
      next.disabled = !this.view.lines.length || !!this.busy;
      buttons.append(next);
    } else {
      const place = button("va-primary va-place", this.busy || `${t.place} · ${this.money(this.view.totals.total)}`, () => this.place());
      place.disabled = !!this.busy || !this.payment || !this.view.lines.length;
      place.classList.toggle("va-armed", !!this.armed);
      buttons.append(place);
    }
    // The phone's foot carries the total (its summary shows only on the last step).
    if (this.view.lines.length) {
      const total = el("p", "va-co-total");
      total.append(el("span", null, t.total), el("strong", null, this.money(this.view.totals.total)));
      foot.append(total);
    }
    foot.append(el("span", "va-checkout-spacer"), buttons, button("va-link va-native", t.native, () => { this.close(); this.openNative?.(); }));
    return foot;
  }

  section(title, note) {
    const h = el("h3", "va-checkout-sec", title);
    if (note) h.append(el("span", null, note));
    return h;
  }

  renderCart(main) {
    const t = this.t;
    main.append(this.section(t.itemsTitle, t.itemsNote));
    if (!this.view.lines.length) return main.append(el("p", "va-checkout-note va-card", t.empty));
    const list = el("ul", "va-checkout-lines");
    for (const line of this.view.lines) {
      const li = this.mark(el("li", "va-line va-card"), `line:${line.key}`);
      li.dataset.key = line.key;
      const info = el("div", "va-line-info");
      info.append(el("strong", null, line.name));
      const options = Object.values(line.options || {});
      if (options.length) {
        const chips = el("div", "va-chips");
        for (const o of options) chips.append(el("span", "va-chip", o));
        info.append(chips);
      }
      info.append(el("small", null, t.each(this.money(line.unit_price))));
      const side = el("div", "va-line-side");
      const step = el("div", "va-stepper");
      const minus = button("va-step", "−", () => this.edit({ op: "set_quantity", value: line.key, quantity: line.quantity - 1 }), t.less);
      minus.disabled = line.quantity <= 1;
      step.append(minus, el("output", null, String(line.quantity)),
                  button("va-step", "+", () => this.edit({ op: "set_quantity", value: line.key, quantity: line.quantity + 1 }), t.more));
      side.append(el("span", "va-line-total", this.money(line.line_total)), step,
                  button("va-remove", t.remove, () => this.edit({ op: "remove", value: line.key }), `${t.remove} ${line.name}`));
      li.append(picture(line, "va-line-pic"), info, side);
      list.append(li);
    }
    main.append(list);
  }

  renderCoupon() {
    const t = this.t;
    const card = el("div", "va-card va-coupon-card");
    const form = el("form", "va-coupon");
    const input = el("input");
    input.name = "coupon";
    input.placeholder = t.coupon;
    input.setAttribute("aria-label", t.coupon);
    form.append(input, el("button", "va-secondary", t.apply));
    form.addEventListener("submit", (e) => {
      e.preventDefault();
      if (input.value.trim()) this.edit({ op: "apply_coupon", value: input.value.trim() });
    });
    card.append(form);
    for (const c of this.view.coupons) {
      const chip = this.mark(el("p", "va-coupon-chip", `${c.code.toUpperCase()} −${this.money(c.discount)}`), `coupon:${c.code}`);
      chip.append(button("va-link", t.removeCoupon, () => this.edit({ op: "remove_coupon", value: c.code })));
      card.append(chip);
    }
    return card;
  }

  /** Who and where, then how it travels: one step (the rates follow the saved address). */
  renderShipping(main) {
    const t = this.t;
    const who = el("section", "va-card");
    who.append(this.section(t.whoWhere));
    const form = el("form", "va-details");
    form.noValidate = true;
    form.addEventListener("submit", (e) => { e.preventDefault(); this.continue(); });
    // The postcode only when the shop asks for one (or already holds one): many never need it.
    const fields = FIELDS.filter((f) => f !== "postcode" || this.view.needs_postcode || this.view.address.postcode);
    for (const f of fields) {
      const label = el("label", `va-field-${f}`, t.fields[f]);
      const input = this.mark(el("input"), `field:${f}`);
      input.name = f;
      input.value = this.draft[f] ?? this.view.address[f] ?? "";
      input.autocomplete = AUTOCOMPLETE[f];
      if (f === "email") input.type = "email";
      if (f === "phone") input.type = "tel";
      input.addEventListener("input", () => {
        this.draft[f] = input.value;
        if (!input.value.trim()) return; // it has a value now: what was said about it is over
        input.setAttribute("aria-invalid", "false");
        input.nextElementSibling.textContent = "";
      });
      input.addEventListener("input", () => {
        clearTimeout(this.saveTimer);
        this.saveTimer = setTimeout(() => this.saveDetails(), SAVE_AFTER_MS);
      });
      label.append(input, el("small", "va-invalid"));
      form.append(label);
    }
    this.form = form;
    who.append(form);
    main.append(who);
    const rates = this.view.shipping_rates;
    if (!this.view.needs_shipping && !rates.length) return;
    const how = el("section", "va-card");
    how.append(this.section(t.delivery));
    if (!rates.length) {
      how.append(el("p", "va-checkout-note", t.noRates));
    } else {
      const group = el("div", "va-options");
      group.setAttribute("role", "radiogroup");
      group.setAttribute("aria-label", t.delivery);
      for (const r of rates) {
        group.append(this.option({ selected: r.selected, icon: "🚚", name: r.name, recommended: r.recommended,
          note: [r.delivery_time, r.description].filter(Boolean).join(" · "), // the shop's words only
          price: r.price ? this.money(r.price) : t.free, key: `rate:${r.rate_id}`, onPick: () => {
            this.events.actions += 1;
            this.rateHint = false;
            this.load(this.api.checkout("/details", { package_id: r.package_id, rate_id: r.rate_id, payment_method: this.payment }));
          } }));
      }
      how.append(group);
      if (this.rateHint) how.append(this.hint(t.chooseRate, group));
    }
    main.append(how);
  }

  /** One radio card: the icon tile, the name (and a badge only when the shop marks one), a
   * note, the price. */
  option({ selected, icon, name, note, price, recommended, key, onPick }) {
    const card = this.mark(button(`va-option${selected ? " selected" : ""}`, "", onPick), key);
    card.setAttribute("role", "radio");
    card.setAttribute("aria-checked", String(!!selected));
    const words = el("span", "va-option-words");
    const title = el("strong", null, name);
    if (recommended) title.append(el("em", "va-badge", this.t.recommended));
    words.append(title);
    if (note) words.append(el("small", null, note));
    card.append(el("span", "va-radio"), el("span", "va-option-icon", icon), words, el("span", "va-option-price", price || ""));
    return card;
  }

  hint(text, group) {
    const hint = el("p", "va-checkout-error va-pay-hint", text);
    hint.id = "va-pay-hint";
    hint.setAttribute("role", "alert");
    group.setAttribute("aria-describedby", hint.id);
    return hint;
  }

  renderPayment(main) {
    const t = this.t;
    const card = el("section", "va-card");
    card.append(this.section(t.payHow));
    const group = el("div", "va-options");
    group.setAttribute("role", "radiogroup");
    group.setAttribute("aria-label", t.payHow);
    const choices = this.view.payment_methods.flatMap((m) => (m === OFFLINE ? ONLINE.map((as) => [m, as]) : [[m, m]]));
    for (const [m, as] of choices) {
      const selected = m === this.payment && (m !== OFFLINE || as === this.payAs);
      const option = this.option({ selected, icon: PAY_ICON[as] || "💳", name: t.pay[as] || as,
        note: t.payNote[as] || "", key: selected ? `pay:${m}` : `pay:${as}`, onPick: async () => {
          this.events.actions += 1;
          this.payment = m;
          this.payAs = m === OFFLINE ? as : "";
          this.payHint = false;
          await this.load(this.api.checkout("/view", { payment_method: m }));
        } });
      option.dataset.method = as;
      group.append(option);
    }
    card.append(group);
    if (this.view.payment_methods.includes(OFFLINE)) card.append(el("p", "va-pay-note", t.noCharge));
    if (this.payHint && !this.payment) card.append(this.hint(t.choosePayment, group));
    main.append(card);
  }

  renderReview(main) {
    const t = this.t;
    const v = this.view;
    const card = el("section", "va-card va-review");
    card.append(this.section(t.reviewTitle, t.reviewNote));
    const part = (title, step, ...content) => {
      const box = el("div", "va-review-part");
      const h = el("h4", null, title);
      h.append(button("va-link", t.edit, () => this.go(step), `${t.edit}: ${title}`));
      box.append(h, ...content);
      return box;
    };
    const thumbs = el("ul", "va-review-items");
    for (const l of v.lines) {
      const li = el("li");
      li.append(picture(l, "va-review-pic"), el("span", null, `${l.quantity} × ${l.name}`));
      thumbs.append(li);
    }
    const items = part(`${t.items} (${this.count()})`, 0, thumbs);
    items.classList.add("va-review-wide");
    const a = v.address;
    const rate = v.shipping_rates.find((r) => r.selected);
    const ship = el("p");
    for (const row of [[`${a.first_name} ${a.last_name}`.trim(), a.phone].filter(Boolean).join(" · "),
                       [a.city, a.address_1].filter(Boolean).join("، "), rate?.name].filter(Boolean)) {
      ship.append(el("span", null, row));
    }
    const pay = el("p");
    pay.append(el("span", null, this.payName()));
    if (this.payment === OFFLINE) pay.append(el("small", null, t.noCharge));
    card.append(items, part(t.shipTo, 1, ship), part(t.payWith, 2, pay));
    main.append(card);
  }

  renderSide() {
    const t = this.t;
    const side = el("aside", "va-checkout-side");
    side.append(this.renderSummary());
    if (this.step === 0 && this.view.lines.length) side.append(this.renderCoupon());
    const ask = button("va-checkout-ask", "", () => this.ask?.());
    ask.append(el("span", "va-checkout-mark"), el("strong", null, t.ask), el("small", null, t.askExamples));
    side.append(ask);
    return side;
  }

  renderSummary() {
    const t = this.t;
    const s = this.view.totals;
    const card = el("section", "va-card va-summary-card");
    card.append(this.section(t.summary));
    const dl = el("dl", "va-checkout-summary");
    const row = (k, v, cls) => { dl.append(el("dt", cls, k), el("dd", cls, v)); };
    row(`${t.items} (${this.count()})`, this.money(s.items));
    if (s.discount) row(t.discount, `−${this.money(s.discount)}`);
    if (s.shipping != null) row(t.shipping, s.shipping ? this.money(s.shipping) : t.free);
    if (s.tax) row(t.tax, this.money(s.tax));
    row(t.total, this.money(s.total), "total");
    card.append(dl);
    return card;
  }

  /** What was ordered, so the thank-you reads like a real receipt. */
  doneItems() {
    const list = el("ul", "va-done-items");
    for (const line of this.order.lines || []) {
      const li = el("li");
      li.append(picture(line, "va-done-pic"), el("span", null, line.name), el("small", null, `× ${line.quantity}`));
      list.append(li);
    }
    return list;
  }

  renderDone(d) {
    const t = this.t;
    const box = el("div", "va-checkout-done");
    box.append(el("p", "va-done-mark", "✓"), el("h3", null, t.done), el("p", null, t.orderNo(this.order.order_id)), this.doneItems(),
               ...(this.order.total == null ? [] : [el("p", null, this.money(this.order.total))]), el("p", "va-checkout-note", t.nextSteps),
               button("va-primary", t.keepShopping, () => this.close()));
    d.append(box);
  }

  /** Every detail is filled in: the shop gets them without waiting for Continue, so a visitor
   * who tells the assistant "I'm done" is taken on. Quiet: Continue still checks each field. */
  async saveDetails() {
    if (!this.open || this.step !== 1 || this.busy) return;
    const sent = { ...this.draft };
    const address = { ...this.view.address, ...sent };
    if (!this.complete(address)) return;
    const r = await this.api.checkout("/details", { address, payment_method: this.payment });
    if (!r.ok || !this.open || this.order) return;
    for (const f of FIELDS) if (this.draft[f] === sent[f]) delete this.draft[f];
    this.adopt(r.data);
    this.render(); // the delivery options follow the address
    this.changed?.();
  }

  async continue() {
    if (this.step === 1) {
      const address = {};
      let ok = true;
      for (const input of this.form.querySelectorAll("input")) {
        const value = input.value.trim();
        address[input.name] = value;
        const bad = this.required(input.name) && !value ? this.t.required
          : input.name === "email" && !/.+@.+\..+/.test(value) ? this.t.badEmail : "";
        input.setAttribute("aria-invalid", String(!!bad));
        input.nextElementSibling.textContent = bad;
        ok &&= !bad;
      }
      if (!ok) return this.form.querySelector('[aria-invalid="true"]')?.focus();
      this.events.actions += 1;
      if (!(await this.load(this.api.checkout("/details", { address, payment_method: this.payment })))) return;
      this.draft = {};
      const v = this.view;
      // Delivery is part of this step: when the shop offers options, one must be chosen.
      if (v.needs_shipping && v.shipping_rates.length && !v.shipping_rates.some((r) => r.selected)) {
        this.rateHint = true;
        return this.render();
      }
    }
    if (this.step === 2 && !this.payment) return this.askPayment();
    this.go(this.step + 1);
  }

  async place() {
    this.armed = false;
    const t = this.t;
    this.busy = t.placing;
    this.render();
    // One key per confirmation: a retry of this click (timeout, reconnect) reuses it.
    this.placeKey ||= `ord-${crypto.randomUUID().replaceAll("-", "")}`.slice(0, 40);
    const body = { revision: this.revision, idempotency_key: this.placeKey, payment_method: this.payment, address: this.view.address };
    let r = await this.api.checkout("/place", body);
    if (r.status === 0) r = await this.api.checkout("/place", body); // the same key: at most one order
    this.busy = "";
    // No answer, or the shop's answer was lost: the order may exist. The key stays, so another
    // press asks about the same order and never makes a second one.
    const lost = r.status === 0 || r.data?.detail?.code === "unknown";
    const status = r.ok ? r.data.status : lost ? "unknown" : "error";
    if (status === "placed") {
      this.order = { ...r.data.order, lines: this.view.lines };
      this.placeKey = null;
      this.step = 0;
      sessionStorage.removeItem(KEY);
      shopCartChanged();
      this.changed?.();
    } else if (status === "stale" || status === "incomplete") {
      this.placeKey = null; // a new review needs a new confirmation
      this.view = r.data.view;
      this.revision = r.data.revision;
      this.message = t[status];
      if (status === "incomplete") this.step = this.firstOpenStep(); // where it is missing
    } else {
      if (status === "refused" || status === "error") this.placeKey = null;
      this.message = status === "in_progress" ? t.busy : status === "unknown" ? t.unknown : t.failed;
    }
    this.render();
  }
}
