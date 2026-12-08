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
    steps: ["Cart", "Details", "Delivery", "Payment", "Review"],
    back: "Back", next: "Continue", edit: "Edit", remove: "Remove", less: "Less", more: "More",
    coupon: "Promo code", apply: "Apply", removeCoupon: "Remove code", empty: "Your cart is empty.",
    items: "Items", discount: "Discount", shipping: "Delivery", tax: "Tax", total: "Total", free: "Free",
    fields: { first_name: "First name", last_name: "Last name", email: "Email", phone: "Phone",
              address_1: "Address", city: "City", postcode: "Postcode" },
    required: "Required", badEmail: "Enter a valid email", noRates: "Delivery is calculated when your address is complete.",
    pay: { cod: "Cash on delivery", cheque: "Cheque", bacs: "Bank transfer" },
    payNote: { cod: "Pay when your order arrives.", cheque: "Pay by cheque after ordering.", bacs: "Transfer the total after ordering." },
    place: "Place order", placing: "Placing your order…", loading: "Loading…",
    stale: "Something changed in your order. Please check it again, then place it.",
    busy: "Your order is already being placed.", unknown: "We could not confirm your order. Check your email before trying again.",
    failed: "That did not work. Please try again.", couponBad: "This code cannot be used on your cart.",
    done: "Thank you! Your order is placed.", orderNo: (n) => `Order #${n}`, nextSteps: "A confirmation is on its way to your email.",
    deliverTo: "Deliver to", payWith: "Payment", keepShopping: "Continue shopping",
    choosePayment: "Choose a payment method to continue.",
  },
  ar: {
    title: "إتمام الطلب", close: "إغلاق", native: "استخدم صفحة الدفع في المتجر",
    steps: ["السلة", "البيانات", "التوصيل", "الدفع", "المراجعة"],
    back: "رجوع", next: "متابعة", edit: "تعديل", remove: "إزالة", less: "أقل", more: "أكثر",
    coupon: "كود الخصم", apply: "تطبيق", removeCoupon: "إزالة الكود", empty: "سلتك فارغة.",
    items: "المنتجات", discount: "الخصم", shipping: "التوصيل", tax: "الضريبة", total: "الإجمالي", free: "مجاني",
    fields: { first_name: "الاسم الأول", last_name: "اسم العائلة", email: "البريد الإلكتروني", phone: "الجوال",
              address_1: "العنوان", city: "المدينة", postcode: "الرمز البريدي" },
    required: "مطلوب", badEmail: "أدخل بريدًا إلكترونيًا صحيحًا", noRates: "تُحسب رسوم التوصيل بعد اكتمال العنوان.",
    pay: { cod: "الدفع عند الاستلام", cheque: "شيك", bacs: "تحويل بنكي" },
    payNote: { cod: "ادفع عند وصول طلبك.", cheque: "ادفع بشيك بعد الطلب.", bacs: "حوّل المبلغ بعد الطلب." },
    place: "تأكيد الطلب", placing: "جارٍ تأكيد طلبك…", loading: "جارٍ التحميل…",
    stale: "تغيّر شيء في طلبك. راجعه مرة أخرى ثم أكّده.",
    busy: "طلبك قيد التأكيد الآن.", unknown: "تعذر التأكد من طلبك. راجع بريدك قبل المحاولة مرة أخرى.",
    failed: "لم ينجح ذلك. حاول مرة أخرى.", couponBad: "لا يمكن استخدام هذا الكود على سلتك.",
    done: "شكرًا لك! تم تأكيد طلبك.", orderNo: (n) => `طلب رقم ${n}`, nextSteps: "ستصلك رسالة التأكيد على بريدك.",
    deliverTo: "التوصيل إلى", payWith: "الدفع", keepShopping: "متابعة التسوق",
    choosePayment: "اختر طريقة الدفع للمتابعة.",
  },
};
const FIELDS = ["first_name", "last_name", "email", "phone", "address_1", "city", "postcode"];
const OPTIONAL = new Set(["postcode"]);
const KEY = "kitra-checkout"; // step and payment choice, so a reload resumes where it was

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

export class GuidedCheckout {
  /** embed() returns the workspace element to render in, or null (beside the assistant). */
  constructor(root, { api, language, changed, openNative, embed = () => null }) {
    Object.assign(this, { root, api, language, changed, openNative, embed });
    this.dialog = el("dialog", "va-checkout");
    this.dialog.setAttribute("aria-labelledby", "va-checkout-title");
    this.dialog.addEventListener("cancel", (e) => { e.preventDefault(); this.close(); });
    root.append(this.dialog);
    const saved = JSON.parse(sessionStorage.getItem(KEY) || "{}");
    this.step = saved.step || 0;
    this.payment = saved.payment || "";
    this.message = "";
    this.events = { started: 0, actions: 0 };
  }

  get open() { return this.dialog.open; }
  get t() { return COPY[this.language() === "ar" ? "ar" : "en"]; }

  /** step: "cart" after the agent edited the cart, "review" when it asked to place the order:
   * the Place order button is then focused and marked, never pressed (only the visitor does). */
  async show(step, orderId) {
    const siteHead = document.querySelector("header, .site-header, #masthead")?.getBoundingClientRect();
    this.dialog.style.setProperty("--va-site-top", `${siteHead && siteHead.bottom > 0 ? Math.round(siteHead.bottom) : 0}px`);
    if (!this.dialog.open) this.mount(); // non-modal: the assistant stays usable beside it
    if (step === "placed") { // a spoken confirmation the shop accepted: the same thank-you
      Object.assign(this, { order: { order_id: orderId, lines: this.view?.lines || [] }, step: 0, armed: false, busy: "", message: "" });
      sessionStorage.removeItem(KEY);
      shopCartChanged();
      this.changed?.();
      return this.render();
    }
    this.events.started ||= performance.now();
    this.order = null;
    this.busy = this.t.loading;
    this.render();
    await this.load(this.api.checkout("/view", { payment_method: this.payment || "" }));
    // Resume: skip steps already valid (details complete, a delivery option chosen).
    if (!this.resumed && this.step === 0 && sessionStorage.getItem(KEY)) this.step = this.firstOpenStep();
    this.resumed = true;
    this.armed = false;
    if (step === "cart") {
      this.step = 0;
      shopCartChanged(); // the shop's own cart drawer
      this.changed?.();
    } else if (step === "review") {
      this.step = this.firstOpenStep();
      this.armed = this.step === 4;
      // The agent asked to place it but no payment is chosen (its review says missing:
      // payment): the same hint as Continue gives, on the choices.
      if (this.step === 3) return this.askPayment();
    }
    this.render();
    if (this.armed) this.dialog.querySelector(".va-place")?.focus();
  }

  /** No payment chosen at the payment step: say so beside the choices and focus the first. */
  askPayment() {
    this.payHint = true;
    this.render();
    this.dialog.querySelector(".va-option[data-method]")?.focus();
  }

  /** Into the workspace when it shows (named mount: place() is the order). */
  mount() {
    const box = this.embed();
    if (this.dialog.parentNode !== (box || this.root)) (box || this.root).append(this.dialog);
    this.dialog.dataset.embedded = box ? "1" : "";
    this.dialog.show();
  }

  /** The view changed: an open checkout moves into or out of the workspace, same step. */
  rehome() {
    if (!this.open) {
      if (!this.embed() && this.dialog.parentNode !== this.root) this.root.append(this.dialog);
      return;
    }
    this.dialog.close();
    this.mount();
  }

  close() {
    this.dialog.close();
    this.changed?.();
  }

  firstOpenStep() {
    const v = this.view;
    if (!v?.lines.length) return 0;
    if (!this.complete(v.address)) return 1;
    if (v.needs_shipping && !v.shipping_rates.some((r) => r.selected)) return 2;
    return this.payment && v.payment_methods.includes(this.payment) ? 4 : 3;
  }

  complete(a) { return FIELDS.every((f) => OPTIONAL.has(f) || (a[f] || "").trim()) && /.+@.+\..+/.test(a.email); }

  async load(call, failText) {
    this.busy = this.busy || this.t.loading;
    this.render();
    const r = await call;
    this.busy = "";
    if (r.ok) {
      this.view = r.data.view;
      this.revision = r.data.revision;
      this.message = "";
    } else {
      this.message = failText || this.t.failed;
    }
    this.save();
    this.render();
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

  save() { sessionStorage.setItem(KEY, JSON.stringify({ step: this.step, payment: this.payment })); }

  go(step) {
    this.step = Math.max(0, Math.min(4, step));
    this.message = "";
    this.payHint = false;
    this.save();
    this.render();
  }

  money(amount) {
    const currency = this.view?.totals.currency || "SAR";
    return formatMoney(amount, currency);
  }

  render() {
    const t = this.t;
    const d = this.dialog;
    d.dir = this.language() === "ar" ? "rtl" : "ltr";
    d.replaceChildren();
    const head = el("header", "va-checkout-head");
    const title = el("h2", null, t.title);
    title.id = "va-checkout-title";
    head.append(title, button("va-checkout-x", "×", () => this.close(), t.close));
    d.append(head);
    if (this.order) return this.renderDone(d);
    const progress = el("ol", "va-checkout-steps");
    t.steps.forEach((name, i) => {
      const li = el("li", i === this.step ? "current" : i < this.step ? "done" : "", name);
      if (i < this.step) li.append(button("va-link", t.edit, () => this.go(i)));
      if (i === this.step) li.setAttribute("aria-current", "step");
      progress.append(li);
    });
    d.append(progress);
    const body = el("div", "va-checkout-body");
    d.append(body);
    if (!this.view) {
      body.append(el("p", "va-checkout-note", this.busy || this.message || t.loading));
      return;
    }
    [this.renderCart, this.renderDetails, this.renderDelivery, this.renderPayment, this.renderReview][this.step].call(this, body);
    if (this.message) {
      const alert = el("p", "va-checkout-error", this.message);
      alert.setAttribute("role", "alert");
      body.append(alert);
    }
    d.append(this.renderSummary());
    const foot = el("footer", "va-checkout-foot");
    foot.append(button("va-link", t.native, () => { this.close(); this.openNative?.(); }));
    if (this.step > 0) foot.append(button("va-secondary", t.back, () => this.go(this.step - 1)));
    if (this.step < 4) {
      const next = button("va-primary", t.next, () => this.continue());
      next.disabled = !this.view.lines.length || !!this.busy;
      foot.append(next);
    }
    d.append(foot);
    if (this.busy) d.setAttribute("aria-busy", "true");
  }

  renderCart(body) {
    const t = this.t;
    if (!this.view.lines.length) return body.append(el("p", "va-checkout-note", t.empty));
    const list = el("ul", "va-checkout-lines");
    for (const line of this.view.lines) {
      const li = el("li", "va-line");
      li.dataset.key = line.key;
      { // the shop's own picture first; one that fails to load is dropped, never shown broken
        const img = el("img"); img.loading = "lazy"; li.append(img);
        productImage(img, { sku: line.product_id, colours: Object.values(line.options || {}), fallback: line.image, alt: line.name }); }
      const info = el("div", "va-line-info");
      info.append(el("strong", null, line.name));
      const opts = Object.values(line.options).join(" · ");
      if (opts) info.append(el("small", null, opts));
      info.append(el("small", null, this.money(line.unit_price)));
      const step = el("div", "va-stepper");
      const minus = button("va-step", "−", () => this.edit({ op: "set_quantity", value: line.key, quantity: line.quantity - 1 }), t.less);
      minus.disabled = line.quantity <= 1;
      const qty = el("output", null, String(line.quantity));
      step.append(minus, qty, button("va-step", "+", () => this.edit({ op: "set_quantity", value: line.key, quantity: line.quantity + 1 }), t.more));
      li.append(info, step, el("span", "va-line-total", this.money(line.line_total)),
                button("va-remove", "×", () => this.edit({ op: "remove", value: line.key }), `${t.remove} ${line.name}`));
      list.append(li);
    }
    body.append(list);
    const form = el("form", "va-coupon");
    const input = el("input");
    input.name = "coupon";
    input.placeholder = t.coupon;
    input.setAttribute("aria-label", t.coupon);
    const apply = el("button", "va-secondary", t.apply);
    form.append(input, apply);
    form.addEventListener("submit", (e) => {
      e.preventDefault();
      if (input.value.trim()) this.edit({ op: "apply_coupon", value: input.value.trim() });
    });
    body.append(form);
    for (const c of this.view.coupons) {
      const chip = el("p", "va-coupon-chip", `${c.code.toUpperCase()} −${this.money(c.discount)}`);
      chip.append(button("va-link", t.removeCoupon, () => this.edit({ op: "remove_coupon", value: c.code })));
      body.append(chip);
    }
  }

  renderDetails(body) {
    const t = this.t;
    const form = el("form", "va-details");
    form.noValidate = true;
    for (const f of FIELDS) {
      const label = el("label", null, t.fields[f]);
      const input = el("input");
      input.name = f;
      input.value = this.view.address[f] || "";
      input.autocomplete = { first_name: "given-name", last_name: "family-name", email: "email", phone: "tel",
                             address_1: "street-address", city: "address-level2", postcode: "postal-code" }[f];
      if (f === "email") input.type = "email";
      if (f === "phone") input.type = "tel";
      label.append(input, el("small", "va-invalid"));
      form.append(label);
    }
    this.form = form;
    body.append(form);
  }

  renderDelivery(body) {
    const rates = this.view.shipping_rates;
    if (!rates.length) return body.append(el("p", "va-checkout-note", this.t.noRates));
    const group = el("div", "va-options");
    group.setAttribute("role", "radiogroup");
    for (const r of rates) {
      const card = button(`va-option${r.selected ? " selected" : ""}`, "", () => {
        this.events.actions += 1;
        this.load(this.api.checkout("/details", { package_id: r.package_id, rate_id: r.rate_id, payment_method: this.payment }));
      });
      card.setAttribute("role", "radio");
      card.setAttribute("aria-checked", String(r.selected));
      card.append(el("strong", null, r.name), el("span", null, r.price ? this.money(r.price) : this.t.free));
      group.append(card);
    }
    body.append(group);
  }

  renderPayment(body) {
    const t = this.t;
    const group = el("div", "va-options");
    group.setAttribute("role", "radiogroup");
    for (const m of this.view.payment_methods) {
      const card = button(`va-option${m === this.payment ? " selected" : ""}`, "", async () => {
        this.events.actions += 1;
        this.payment = m;
        await this.load(this.api.checkout("/view", { payment_method: m }));
      });
      card.dataset.method = m;
      card.setAttribute("role", "radio");
      card.setAttribute("aria-checked", String(m === this.payment));
      card.append(el("strong", null, t.pay[m] || m), el("small", null, t.payNote[m] || ""));
      group.append(card);
    }
    body.append(group);
    if (this.payHint && !this.payment) {
      const hint = el("p", "va-checkout-error va-pay-hint", t.choosePayment);
      hint.id = "va-pay-hint";
      hint.setAttribute("role", "alert");
      group.setAttribute("aria-describedby", hint.id);
      body.append(hint);
    }
  }

  renderReview(body) {
    const t = this.t;
    const v = this.view;
    const list = el("ul", "va-review");
    for (const l of v.lines) list.append(el("li", null, `${l.quantity} × ${l.name} — ${this.money(l.line_total)}`));
    body.append(list);
    const a = v.address;
    body.append(el("p", null, `${t.deliverTo}: ${a.first_name} ${a.last_name}, ${a.address_1}, ${a.city}`));
    const rate = v.shipping_rates.find((r) => r.selected);
    if (rate) body.append(el("p", null, `${t.shipping}: ${rate.name}`));
    body.append(el("p", null, `${t.payWith}: ${t.pay[this.payment] || this.payment}`));
    const place = button("va-primary va-place", this.busy || t.place, () => this.place());
    place.disabled = !!this.busy || !this.payment;
    place.classList.toggle("va-armed", !!this.armed);
    body.append(place);
  }

  renderSummary() {
    const t = this.t;
    const s = this.view.totals;
    const dl = el("dl", "va-checkout-summary");
    const row = (k, v, cls) => { dl.append(el("dt", cls, k), el("dd", cls, v)); };
    row(t.items, this.money(s.items));
    if (s.discount) row(t.discount, `−${this.money(s.discount)}`);
    if (s.shipping != null) row(t.shipping, s.shipping ? this.money(s.shipping) : t.free);
    if (s.tax) row(t.tax, this.money(s.tax));
    row(t.total, this.money(s.total), "total");
    return dl;
  }

  /** What was ordered, so the thank-you reads like a real receipt. */
  doneItems() {
    const list = el("ul", "va-done-items");
    for (const line of this.order.lines || []) {
      const li = el("li");
      { // the shop's own picture first; one that fails to load is dropped, never shown broken
        const img = el("img"); img.loading = "lazy"; li.append(img);
        productImage(img, { sku: line.product_id, colours: Object.values(line.options || {}), fallback: line.image, alt: line.name }); }
      li.append(el("span", null, line.name), el("small", null, `× ${line.quantity}`));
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

  async continue() {
    if (this.step === 1) {
      const address = {};
      let ok = true;
      for (const input of this.form.querySelectorAll("input")) {
        const value = input.value.trim();
        address[input.name] = value;
        const bad = !OPTIONAL.has(input.name) && !value ? this.t.required
          : input.name === "email" && !/.+@.+\..+/.test(value) ? this.t.badEmail : "";
        input.setAttribute("aria-invalid", String(!!bad));
        input.nextElementSibling.textContent = bad;
        ok &&= !bad;
      }
      if (!ok) return;
      this.events.actions += 1;
      if (!(await this.load(this.api.checkout("/details", { address, payment_method: this.payment })))) return;
    }
    if (this.step === 3 && !this.payment) return this.askPayment();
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
    const status = r.ok ? r.data.status : "error";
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
      this.message = t.stale;
    } else {
      if (status === "refused" || status === "error") this.placeKey = null;
      this.message = status === "in_progress" ? t.busy : status === "unknown" ? t.unknown : t.failed;
    }
    this.render();
  }
}
