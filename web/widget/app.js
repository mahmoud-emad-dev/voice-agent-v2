// The embeddable agent widget. Host pages load the small loader (widget.js), which imports
// this module from the release's versioned folder and calls `start`.
// It mounts in a Shadow DOM (styles cannot leak either way), talks to the host page only
// through host.js, and to the agent only through stream.js. All text is set with
// textContent; nothing from the server or the page is ever parsed as HTML.

import { Effects } from "./effects.js";
import { findHost } from "./host.js";
import { Orb } from "./orb.js";
import { Placement } from "./placement.js";
import { AgentApi } from "./stream.js";
import { VoiceLink } from "./voice.js";

// This module's own folder (the stylesheet and the voice worklet are beside it), the
// agent's API and the site id: set once by `start`.
const BASE = new URL(".", import.meta.url);
let API;
let SITE;
let LOOK; // the host's choice of look (data-look on the loader), if any
let AVATAR; // the host's face for the assistant (data-avatar on the loader), if any
const MAX_LOG = 40;
const INTERRUPT_BEAT_MS = 700;
// Static icons (inline SVG, currentColor): no emoji font differences between phones.
const MIC_ICON = `<svg viewBox="0 0 24 24" width="20" height="20" aria-hidden="true" fill="none" stroke="currentColor"
  stroke-width="2" stroke-linecap="round"><rect x="9" y="3" width="6" height="11" rx="3"/><path d="M5 11a7 7 0 0 0 14 0M12 18v3"/></svg>`;
const SPARKLE_ICON = `<svg class="sparkle" viewBox="0 0 24 24" width="24" height="24" aria-hidden="true" fill="currentColor">
  <path d="M12 2.5c.6 4.6 2.9 6.9 7.5 7.5-4.6.6-6.9 2.9-7.5 7.5-.6-4.6-2.9-6.9-7.5-7.5 4.6-.6 6.9-2.9 7.5-7.5z"/>
  <path d="M19 15.5c.3 1.9 1.1 2.7 3 3-1.9.3-2.7 1.1-3 3-.3-1.9-1.1-2.7-3-3 1.9-.3 2.7-1.1 3-3z" opacity=".8"/></svg>`;
const MIN_ICON = `<svg viewBox="0 0 24 24" width="18" height="18" aria-hidden="true" fill="none" stroke="currentColor"
  stroke-width="2.2" stroke-linecap="round"><path d="M6 13h12"/></svg>`;
const TRASH_ICON = `<svg viewBox="0 0 24 24" width="18" height="18" aria-hidden="true" fill="none" stroke="currentColor"
  stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><path d="M4 7h16M10 11v6M14 11v6M6 7l1 13h10l1-13M9 7V4h6v3"/></svg>`;
const SEND_ICON = `<svg viewBox="0 0 24 24" width="20" height="20" aria-hidden="true" fill="currentColor">
  <path d="M3.4 20.4 21 12 3.4 3.6l-.1 6.5L15 12 3.3 13.9z"/></svg>`;

const TEXT = {
  en: {
    title: "Shopping assistant", switchLang: "العربية", open: "Chat with the assistant", close: "Close", send: "Send",
    placeholder: "Ask about a product…", thinking: "Thinking…", ready: "Ask me anything about the shop",
    greeting: "How can I help you today?",
    retry: "Try again", failed: "Something went wrong.",
    notice: (days) => `Demo: messages are logged for ${days} days to improve the agent; please don't share personal data.`,
    limited: { rate_limited: "Too many messages at once: wait a moment, then try again.",
               busy: "Busy right now: try again in a few seconds.",
               demo_resting: "The demo is resting for today. Please come back tomorrow." }, offline: "You are offline.", openProduct: "Open",
    outOfStock: "Out of stock",
    forget: "Delete my data", forgetSure: "Delete everything? Click again",
    forgotten: "Deleted: this conversation and your saved preferences are gone.",
    add: "Add to cart", notNow: "Not now", adding: "Adding…",
    offer: { added: "Added to your cart", already_added: "Already added", changed: "The price or stock changed: ask again",
             expired: "This offer expired: ask again", error: "Could not add it: try again", dismissed: "Not added",
             refused: "The shop could not add it: ask again", cart_expired: "Your cart could not be found: reload the page",
             unknown: "Not sure it was added: check your cart, or press Add again", in_progress: "Adding…",
             not_in_shop_cart: "The shop added it, but not to the cart of this browser: reload the page and ask again",
             unchecked: "The shop added it: open your cart to check" },
    tools: { search_products: "Searching the shop…", get_product: "Checking the product…",
             get_policy: "Checking the shop's policy…", get_cart: "Checking your cart…",
             propose_add_to_cart: "Preparing your cart…", lookup_order: "Checking your order…",
             request_return: "Checking the return with the shop…", check_return: "Checking the return with the shop…",
             delegate: "One moment, checking that…" },
    returns: { title: (order) => `Return from order #${order}`, send: "Request the return", sending: "Sending…",
               completed: (id) => `Return requested (${id})`, cancelled: "No return requested",
               expired: "This request expired: ask again", rejected: "The shop no longer allows this return",
               failed: "The shop refused the return", effect_pending: "Sending to the shop: check back shortly",
               busy: "Already being sent…", error: "Could not send it: try again" },
    minimise: "Minimise", restore: "Open the assistant", move: "Drag to move (Alt + arrow keys); double-click to reset",
    resize: "Drag to resize",
    voice: { beta: "Beta", start: "Talk to the assistant", stop: "Stop voice", connecting: "Connecting…", listening: "Listening…", hearing: "Hearing you…",
             speaking: "Speaking…", checking: "Checking…", reconnecting: "Reconnecting…", interrupted: "Go ahead…",
             unavailable: "Voice unavailable — type instead", retry: "Try voice again",
             langLocked: "Stop voice to switch language",
             typing: "Voice is on: stop it to type",
             ended: { session_cap: "Voice ended after its time limit: press the microphone to go on, or type.",
                      provider_error: "Voice is not available right now: you can type instead.",
                      state_error: "Voice stopped: you can type instead.", network: "Voice lost its connection: you can type instead.",
                      audio_flood: "Voice stopped: you can type instead.", superseded: "Voice moved to another tab." },
             error: { mic_denied: "The microphone is blocked: allow it in the browser, or type.",
                      mic_unavailable: "No microphone found: you can type instead.",
                      voice_busy: "Voice is busy: try again in a minute, or type.",
                      voice_daily_cap: "Voice time for today is used up: you can type instead.",
                      session_busy: "Wait for the current answer, then try again.",
                      voice_unavailable: "Voice could not start here: you can type instead." } },
  },
  ar: {
    title: "مساعد التسوق", switchLang: "English", open: "تحدث مع المساعد", close: "إغلاق", send: "إرسال",
    placeholder: "اسأل عن أي منتج…", thinking: "أفكر…", ready: "اسألني عن أي شيء في المتجر",
    greeting: "كيف أقدر أساعدك اليوم؟",
    retry: "حاول مرة أخرى", failed: "حدث خطأ.",
    notice: (days) => `عرض تجريبي: تُحفظ الرسائل ${days} يومًا لتحسين المساعد؛ من فضلك لا تشارك بيانات شخصية.`,
    limited: { rate_limited: "رسائل كثيرة في وقت قصير: انتظر قليلًا ثم حاول مرة أخرى.",
               busy: "الخدمة مشغولة الآن: حاول مرة أخرى بعد ثوانٍ.",
               demo_resting: "العرض التجريبي في استراحة اليوم. عد غدًا من فضلك." }, offline: "أنت غير متصل.", openProduct: "افتح",
    outOfStock: "غير متوفر",
    forget: "احذف بياناتي", forgetSure: "حذف كل شيء؟ اضغط مرة أخرى",
    forgotten: "تم الحذف: لم تعد المحادثة ولا تفضيلاتك المحفوظة موجودة.",
    add: "أضف إلى السلة", notNow: "ليس الآن", adding: "جارٍ الإضافة…",
    offer: { added: "أضيف إلى سلتك", already_added: "أضيف من قبل", changed: "تغير السعر أو المخزون: اطلب مرة أخرى",
             expired: "انتهت صلاحية العرض: اطلب مرة أخرى", error: "تعذرت الإضافة: حاول مرة أخرى", dismissed: "لم تتم الإضافة",
             refused: "رفض المتجر الإضافة: اطلب مرة أخرى", cart_expired: "تعذر العثور على سلتك: أعد تحميل الصفحة",
             unknown: "لسنا متأكدين أنه أضيف: راجع سلتك أو اضغط إضافة مرة أخرى", in_progress: "جارٍ الإضافة…",
             not_in_shop_cart: "أضافه المتجر لكن ليس إلى سلة هذا المتصفح: أعد تحميل الصفحة واطلب مرة أخرى",
             unchecked: "أضافه المتجر: افتح سلتك للتأكد" },
    tools: { search_products: "أبحث في المتجر…", get_product: "أراجع المنتج…",
             get_policy: "أراجع سياسة المتجر…", get_cart: "أراجع سلتك…",
             propose_add_to_cart: "أجهز السلة…", lookup_order: "أراجع طلبك…",
             request_return: "أراجع الإرجاع مع المتجر…", check_return: "أراجع الإرجاع مع المتجر…",
             delegate: "لحظة، أتأكد لك…" },
    returns: { title: (order) => `إرجاع من الطلب رقم ${order}`, send: "اطلب الإرجاع", sending: "جارٍ الإرسال…",
               completed: (id) => `تم طلب الإرجاع (${id})`, cancelled: "لم يُطلب إرجاع",
               expired: "انتهت صلاحية الطلب: اطلب مرة أخرى", rejected: "لم يعد المتجر يسمح بهذا الإرجاع",
               failed: "رفض المتجر الإرجاع", effect_pending: "يُرسل إلى المتجر: راجع بعد قليل",
               busy: "يُرسل الآن…", error: "تعذر الإرسال: حاول مرة أخرى" },
    minimise: "تصغير", restore: "افتح المساعد", move: "اسحب للتحريك (Alt + الأسهم)؛ نقرتان لإعادته",
    resize: "اسحب لتغيير الحجم",
    voice: { beta: "تجريبي", start: "تحدث مع المساعد بصوتك", stop: "أوقف الصوت", connecting: "جارٍ الاتصال…", listening: "أستمع…", hearing: "أسمعك…",
             speaking: "أتحدث…", checking: "أراجع…", reconnecting: "أعيد الاتصال…", interrupted: "تفضل…",
             unavailable: "الصوت غير متاح — اكتب بدلًا منه", retry: "جرّب الصوت مرة أخرى",
             langLocked: "أوقف الصوت لتغيير اللغة",
             typing: "الصوت يعمل: أوقفه لتكتب",
             ended: { session_cap: "انتهت مدة المحادثة الصوتية: اضغط الميكروفون للمتابعة، أو اكتب.",
                      provider_error: "الصوت غير متاح الآن: يمكنك الكتابة.",
                      state_error: "توقف الصوت: يمكنك الكتابة.", network: "انقطع اتصال الصوت: يمكنك الكتابة.",
                      audio_flood: "توقف الصوت: يمكنك الكتابة.", superseded: "انتقل الصوت إلى نافذة أخرى." },
             error: { mic_denied: "الميكروفون محظور: اسمح به في المتصفح، أو اكتب.",
                      mic_unavailable: "لا يوجد ميكروفون: يمكنك الكتابة.",
                      voice_busy: "الصوت مشغول: حاول بعد دقيقة، أو اكتب.",
                      voice_daily_cap: "انتهى وقت الصوت لليوم: يمكنك الكتابة بدلًا منه.",
                      session_busy: "انتظر انتهاء الرد الحالي ثم حاول مرة أخرى.",
                      voice_unavailable: "تعذّر تشغيل الصوت هنا: يمكنك الكتابة." } },
  },
};

class AgentWidget extends HTMLElement {
  connectedCallback() {
    if (this.shadowRoot) return;
    this.host = findHost();
    this.api = new AgentApi(API, SITE);
    this.sessionKey = `vagent:${SITE}:session`;
    this.logKey = `vagent:${SITE}:log`;
    this.langKey = `vagent:${SITE}:lang`;
    // The visitor's own choice (the AR/EN switch), else the page's language. Compare the
    // prefix only: WordPress and most CMSs send a region ("en-US", "en-GB").
    const saved = localStorage.getItem(this.langKey);
    this.lang = saved === "en" || saved === "ar" ? saved
      : document.documentElement.lang.toLowerCase().split("-")[0] === "en" ? "en" : "ar";
    this.lastPage = null; // JSON of the page state last sent: send it again only when it changed
    this.recent = [];
    this.turnId = null;
    this.busy = false;
    this.noticeDays = null; // set when this deployment keeps visitor text
    this.dataset.look = pickLook(LOOK);
    const avatar = pickAvatar(AVATAR);
    if (avatar) this.dataset.avatar = avatar;
    this.render();
    if (avatar) this.mountAvatar();
    this.api.config().then((config) => {
      this.noticeDays = config.visitor_text_days ?? null;
      this.applyLanguage();
    });
    this.api.visitorToken().then(() => {
      this.ui.mic.hidden = !this.api.voice;
      this.paintModes();
      if (this.api.voiceBeta) this.ui.mic.dataset.beta = this.t.voice.beta; // a visible label
      this.refresh();
    });
    this.host?.onChange((page) => this.pageChanged(page));
    this.host?.getPage().then((page) => (this.page = page), () => {});
    // Arrived through go_to_page: show the section asked for, with the conversation open.
    if (this.effects.resume()) this.toggle(true);
  }

  render() {
    const root = this.attachShadow({ mode: "open" });
    const css = document.createElement("link");
    css.rel = "stylesheet";
    css.href = new URL("widget.css", BASE).href;
    root.append(css);
    root.append(...this.make(`
      <div class="fx" aria-hidden="true"></div>
      <button class="launcher" type="button"><span class="orb"></span>${SPARKLE_ICON}<span class="launcher-face"></span></button>
      <p class="greeting" hidden><button class="greeting-text" type="button"></button><button class="greeting-close" type="button">×</button></p>
      <button class="pill" type="button" hidden><span class="pill-dot"></span><span class="pill-label"></span>
        <span class="pill-caption" dir="auto"></span></button>
      <section class="panel" role="dialog" hidden>
        <div class="handle" aria-hidden="true"></div>
        <header><span class="orb"></span><div><h2></h2><p class="status" role="status" aria-live="polite"></p></div>
          <span class="langs" role="group"><button type="button" lang="ar" data-lang="ar">ع</button><button type="button" lang="en" data-lang="en">EN</button></span>
          <button class="forget" type="button">${TRASH_ICON}<span class="forget-text"></span></button><button class="minimise" type="button">${MIN_ICON}</button><button class="close" type="button">×</button></header>
        <p class="execution" dir="ltr" hidden><span class="langs modes" role="group" aria-label="Voice execution mode"><button type="button" data-mode="direct">Direct</button><button type="button" data-mode="hybrid">Hybrid</button><button type="button" data-mode="auto">Auto</button></span><output></output></p>
        <p class="notice" hidden></p>
        <p class="alert" role="alert" hidden><span class="alert-text"></span><button class="alert-retry" type="button" hidden></button></p>
        <div class="stage" hidden><button class="stage-orb" type="button"><canvas aria-hidden="true"></canvas></button>
          <div class="face" aria-hidden="true"></div><p class="stage-label" aria-hidden="true"></p>
          <p class="stage-caption" aria-hidden="true" dir="auto"></p></div>
        <ol class="log"></ol>
        <form><textarea rows="1" maxlength="2000"></textarea><button class="mic" type="button" hidden aria-pressed="false">${MIC_ICON}</button><button class="send" type="submit">${SEND_ICON}</button></form>
      </section>`));
    const $ = (s) => root.querySelector(s);
    this.ui = { launcher: $(".launcher"), panel: $(".panel"), log: $(".log"), status: $(".status"),
                notice: $(".notice"), input: $("textarea"), form: $("form"), title: $("h2"), close: $(".close"), send: $(".send"),
                forget: $(".forget"), langs: $(".langs"), mic: $(".mic"), stage: $(".stage"), stageLabel: $(".stage-label"),
                stageCaption: $(".stage-caption"), face: $(".face"), header: $("header"), handle: $(".handle"),
                minimise: $(".minimise"), pill: $(".pill"), pillLabel: $(".pill-label"), pillCaption: $(".pill-caption"),
                execution: $(".execution"), alert: $(".alert"), alertText: $(".alert-text"), alertRetry: $(".alert-retry") };
    $(".stage-orb").addEventListener("click", () => this.toggleVoice());
    this.orb = new Orb($(".stage canvas"), () => this.voice?.levels?.() ?? {}, () => this.dataset.phase,
                       matchMedia("(prefers-reduced-motion: reduce)").matches,
                       () => this.ui.face.childElementCount > 0);
    this.effects = new Effects(this.host, $(".fx"), (card) => this.addCard(card),
                               matchMedia("(prefers-reduced-motion: reduce)").matches,
                               (elements) => this.dockAway(elements));
    this.ui.launcher.addEventListener("click", () => this.toggle(true));
    root.querySelector(".greeting-text").addEventListener("click", () => this.toggle(true));
    root.querySelector(".greeting-close").addEventListener("click", () => this.hideGreeting());
    this.ui.close.addEventListener("click", () => this.toggle(false));
    this.ui.forget.addEventListener("click", () => this.forget());
    this.ui.langs.addEventListener("click", (e) => { if (e.target.dataset.lang) this.switchLanguage(e.target.dataset.lang); });
    this.ui.execution.addEventListener("click", (e) => {
      if (!e.target.dataset.mode || this.voice?.active) return; // fixed while a connection lasts
      this.api.voiceMode = e.target.dataset.mode;
      this.paintModes();
    });
    this.ui.minimise.addEventListener("click", () => this.minimise(true));
    this.ui.pill.addEventListener("click", () => this.minimise(false));
    this.ui.alertRetry.addEventListener("click", () => { this.voiceProblem = null; this.toggleVoice(); });
    this.placement = new Placement(this, `vagent:${SITE}:pos`);
    this.ui.mic.addEventListener("click", () => this.toggleVoice());
    this.ui.form.addEventListener("submit", (e) => { e.preventDefault(); this.submit(); });
    // Typed text takes its own direction; the empty field (its placeholder) the widget's.
    const direction = () => { this.ui.input.dir = this.ui.input.value ? "auto" : ""; };
    this.ui.input.addEventListener("input", direction);
    this.ui.input.addEventListener("keydown", (e) => {
      if (e.key === "Enter" && !e.shiftKey) { e.preventDefault(); this.submit(); }
    });
    addEventListener("offline", () => this.setStatus(this.t.offline, "error"));
    addEventListener("online", () => this.setStatus(this.t.ready));
    this.applyLanguage();
    for (const item of this.savedLog()) this.addBubble(item.role, item.text, false);
  }

  /** An element centred on the orb, empty by default: a face (an animated avatar) can be
   * mounted in it. While it holds anything, the orb draws no microphone icon under it. */
  get faceSlot() {
    return this.ui.face;
  }

  /** A demonstration deployment's execution modes; hidden everywhere else. */
  paintModes() {
    this.ui.execution.hidden = !this.api.voiceMode;
    for (const button of this.ui.execution.querySelectorAll("button")) {
      button.setAttribute("aria-pressed", String(button.dataset.mode === this.api.voiceMode));
      button.setAttribute("aria-disabled", String(this.voice?.active === true));
    }
  }

  make(html) {
    const template = document.createElement("template");
    template.innerHTML = html.trim(); // static markup only, never server or page text
    return [...template.content.childNodes];
  }

  // A host may name the assistant for its own site (title, ready, placeholder: plain strings).
  get t() {
    const own = this.host?.texts?.[this.lang] || {};
    const pick = (key) => (typeof own[key] === "string" ? own[key].slice(0, 80) : TEXT[this.lang][key]);
    return { ...TEXT[this.lang], title: pick("title"), ready: pick("ready"), placeholder: pick("placeholder"),
             greeting: pick("greeting") };
  }

  applyLanguage() {
    const dir = this.lang === "ar" ? "rtl" : "ltr";
    this.setAttribute("dir", dir);
    this.ui.title.textContent = this.t.title;
    this.ui.launcher.setAttribute("aria-label", this.t.open);
    this.ui.close.setAttribute("aria-label", this.t.close);
    this.paintForget(false);
    this.paintLanguages();
    this.ui.minimise.setAttribute("aria-label", this.t.minimise);
    this.ui.pill.setAttribute("aria-label", this.t.restore);
    this.ui.header.title = this.placement.movable ? this.t.move : "";
    this.ui.handle.title = this.t.resize;
    this.ui.alertRetry.textContent = this.t.voice.retry;
    this.ui.send.setAttribute("aria-label", this.t.send);
    this.ui.mic.setAttribute("aria-label", this.voice?.active ? this.t.voice.stop : this.t.voice.start);
    this.ui.input.placeholder = this.t.placeholder;
    this.shadowRoot.querySelector(".greeting-text").textContent = this.t.greeting;
    this.shadowRoot.querySelector(".greeting-close").setAttribute("aria-label", this.t.close);
    this.ui.panel.setAttribute("aria-label", this.t.title);
    this.ui.notice.hidden = this.noticeDays === null;
    this.ui.notice.textContent = this.noticeDays === null ? "" : this.t.notice(this.noticeDays);
    if (!this.busy) this.setStatus(this.t.ready);
    this.refresh();
  }

  /** On a phone the button is an icon; armed (a second press deletes) it shows its words there
   * too, so the visitor sees what the next press does. */
  paintForget(armed) {
    const text = armed ? this.t.forgetSure : this.t.forget;
    this.ui.forget.querySelector(".forget-text").textContent = text;
    this.ui.forget.setAttribute("aria-label", text);
    this.ui.forget.classList.toggle("armed", armed);
  }

  /** The two-way switch: the current language is pressed. While voice is on it stays
   * focusable and says why it waits, instead of being a dead button. */
  paintLanguages() {
    const locked = !!this.voice?.active;
    for (const button of this.ui.langs.children) {
      button.setAttribute("aria-pressed", String(button.dataset.lang === this.lang));
      button.setAttribute("aria-disabled", String(locked));
      button.title = locked ? this.t.voice.langLocked : "";
    }
    this.ui.langs.setAttribute("aria-label", this.t.switchLang);
  }

  toggle(open) {
    this.minimised = false;
    delete this.dataset.minimised;
    this.ui.pill.hidden = true;
    this.ui.panel.hidden = !open;
    this.ui.launcher.hidden = open;
    if (open) this.hideGreeting();
    if (open) this.launcherFace?.stop();
    else this.launcherFace?.start();
    if (open) this.placement.restore();
    this.refresh();
    if (open) this.ui.input.focus();
    else this.ui.launcher.focus();
  }

  /** Out of the way without ending anything: voice goes on, the pill (a peek bar on a
   * phone) shows its state and words; a tap or Enter on it brings the panel back. */
  minimise(on) {
    if (this.ui.panel.hidden && !this.minimised) return;
    this.minimised = on;
    if (on) this.placement.pinPill(this.ui.pill);
    this.toggleAttribute("data-minimised", on);
    this.ui.pill.hidden = !on;
    this.refresh();
    if (on) this.ui.pill.focus();
    else this.ui.input.focus();
  }

  // ---- page state ----------------------------------------------------------------------

  /** The AR/EN switch: the widget's words and the agent's replies (by text and by voice)
   * follow it; it is kept for this visitor. While voice is on it waits (voice keeps the
   * language it started in). */
  switchLanguage(lang) {
    if (lang === this.lang) return;
    if (this.voice?.active) return this.showHint(this.t.voice.langLocked);
    this.lang = lang;
    localStorage.setItem(this.langKey, this.lang);
    this.lastPage = null; // the server learns the choice with the next message
    this.applyLanguage();
  }

  pageChanged(page) {
    const before = this.page;
    this.page = page;
    // During voice, the conversation follows the page: later spoken turns plan against it.
    if (this.voice?.active) this.voice.send({ type: "page", page: { ...page, lang: this.lang } });
    if (!before) return;
    const step = describeChange(before, page);
    if (step && this.recent.at(-1) !== step) this.recent = [...this.recent, step].slice(-6);
  }

  async pageToSend() {
    if (!this.host) return null;
    try { this.page = await this.host.getPage(); } catch { return null; }
    // The page's language field carries the visitor's choice: the server answers in it.
    const page = { ...this.page, lang: this.lang, highlighted: this.effects.highlighted.slice(0, 8), recent: this.recent };
    const json = JSON.stringify(page);
    if (json === this.lastPage) return null; // unchanged: the server still has it
    this.lastPage = json;
    return page;
  }

  // ---- a turn ----------------------------------------------------------------------------

  async submit(retryText) {
    const text = (retryText ?? this.ui.input.value).trim();
    if (!text || this.busy || this.voice?.active) return;
    if (!retryText) { this.ui.input.value = ""; this.ui.input.dir = ""; this.addBubble("user", text); }
    this.busy = true;
    this.voiceProblem = null; // they typed instead: the row has done its job
    this.ui.send.disabled = true;
    this.refresh();
    this.effects.clear(); // an old highlight must not outlive the turn it belonged to
    this.setStatus(this.t.thinking, "busy");
    const reply = this.addBubble("assistant", "", false);
    reply.classList.add("streaming");
    let replyText = "";
    let turn = null;
    let chain = Promise.resolve(); // page commands run one after another, in order
    const acks = [];
    let failure = null;

    const onEvent = (event) => {
      switch (event.type) {
        case "turn_started":
          turn = event.turn_id;
          this.turnId = turn;
          sessionStorage.setItem(this.sessionKey, event.session_id);
          break;
        case "tool_started":
          this.setStatus(this.t.tools[event.name] || this.t.thinking, "busy");
          break;
        case "tool_finished":
          this.setStatus(this.t.thinking, "busy");
          break;
        case "ui_commands":
          event.commands.forEach((command, i) => {
            const received = performance.now();
            chain = chain.then(async () => {
              const outcome = turn === this.turnId
                ? await this.effects.run(command, { turn, seq: event.seq + i })
                : { status: "stale" };
              acks.push({ seq: event.seq + i, type: String(command.type).slice(0, 40), ...outcome,
                          ms: Math.round(performance.now() - received) });
            });
          });
          break;
        case "assistant_text_delta":
          replyText += event.text;
          reply.textContent = replyText;
          this.scrollLog();
          break;
        case "assistant_done":
          replyText = event.result.reply;
          reply.textContent = replyText;
          break;
        case "error":
          failure = event;
          break;
      }
    };

    try {
      const page = await this.pageToSend();
      const sessionId = sessionStorage.getItem(this.sessionKey);
      await this.api.turn({ sessionId, message: text, page }, onEvent);
      if (failure?.code === "unknown_session" && sessionId) {
        sessionStorage.removeItem(this.sessionKey); // expired: start a new conversation
        this.lastPage = null;
        reply.remove();
        this.busy = false;
        return this.submit(text);
      }
    } catch {
      failure = { code: "network", retryable: true };
    }
    await chain;
    reply.classList.remove("streaming");
    if (failure || !replyText) {
      this.lastPage = null; // the server may not have the page: send it again next time
      reply.remove();
      this.addError(text, failure?.retryable !== false, this.t.limited[failure?.code]);
    } else {
      this.saveLog("assistant", replyText);
      this.setStatus(this.t.ready);
    }
    if (turn) this.api.ack(turn, sessionStorage.getItem(this.sessionKey), acks.map(cleanAck));
    this.busy = false;
    this.ui.send.disabled = false;
    this.refresh();
    this.effects.leave(); // last: the reply is saved, so it is there on the next page
  }

  // ---- voice -----------------------------------------------------------------------------

  async toggleVoice() {
    if (!this.voice) {
      if (this.voiceLoading) return; // a second click while the link loads
      this.voiceLoading = true;
      try {
        // WebRTC's client is loaded only when a visitor starts voice on such a deployment.
        const webrtc = this.api.voiceTransport === "livekit" && !this.voiceSocketOnly;
        const Link = webrtc ? (await import("./voice-livekit.js")).LiveKitLink : VoiceLink;
        this.voice = new Link(this.api, BASE, this.voiceEvents());
      } catch {
        this.voiceProblem = "error";
        this.refresh();
        return this.setStatus(this.t.voice.error.voice_unavailable, "error");
      } finally {
        this.voiceLoading = false;
      }
    }
    if (this.voice.active) return this.voice.stop();
    if (this.busy) return;
    this.voiceProblem = null;
    this.effects.clear();
    const page = await this.pageToSend();
    const shopCart = await this.api.shopCart();
    await this.voice.start({ sessionId: sessionStorage.getItem(this.sessionKey), page, shopCart });
  }

  /** What the voice connection tells the widget. Transcript bubbles fill as words arrive;
   * a turn's bubbles are saved to the log when the turn is done. */
  voiceEvents() {
    let heard = null;
    let said = null;
    let interim = null; // the visitor's words while they speak, before the provider's
    let interimTimer = null;
    const dropInterim = () => {
      clearTimeout(interimTimer);
      interim?.remove();
      interim = null;
      if (this.dataset.thinking !== undefined) {
        delete this.dataset.thinking; // it was a noise: nothing to think about
        this.refresh();
      }
    };
    // A turn's bubbles go to the log when it is done, or when the connection drops mid-turn
    // (its "turn_done" never comes): the next words start new bubbles.
    const finish = () => {
      for (const [role, item] of [["user", heard], ["assistant", said]]) {
        if (item?.textContent) this.saveLog(role, item.textContent);
      }
      heard = said = null;
    };
    const showInterim = () => {
      clearTimeout(interimTimer);
      if (!interim && !heard) interim = this.addBubble("user interim", "", false);
      return interim;
    };
    let chain = Promise.resolve();
    const bubble = (role, current, text) => {
      const item = current ?? this.addBubble(role, "", false);
      item.textContent += text;
      this.scrollLog();
      return item;
    };
    return {
      state: (state) => {
        if (state === "reconnecting") finish();
        this.ui.mic.setAttribute("aria-pressed", String(state !== "off"));
        this.ui.mic.setAttribute("aria-label", state === "off" ? this.t.voice.start : this.t.voice.stop);
        this.dataset.voice = state;
        if (state !== "listening") delete this.dataset.thinking;
        this.ui.send.disabled = state !== "off";
        this.paintLanguages();
        this.paintModes();
        this.host?.keepVoice?.(state !== "off"); // the visitor's clicks stay in the tab
        this.ui.input.placeholder = state === "off" ? this.t.placeholder : this.t.voice.typing;
        if (this.t.voice[state]) this.setStatus(this.t.voice[state], state === "listening" ? "idle" : "busy");
        this.refresh();
      },
      ready: (msg) => sessionStorage.setItem(this.sessionKey, msg.session_id),
      // Which path served the last delegated request, and why.
      execution: (msg) => {
        const who = msg.specialist || msg.role;
        const why = msg.dropped || msg.escalation || msg.reason;
        this.ui.execution.querySelector("output").textContent =
          `${msg.path} · ${who} · ${msg.model_tier} · ${(msg.ms / 1000).toFixed(1)} s · ${msg.status} (${why})`;
      },
      heard: (text) => {
        this.stageCaption("user", (heard?.textContent || "") + text);
        if (!heard && interim) {
          clearTimeout(interimTimer);
          [heard, interim] = [interim, null];
          heard.classList.remove("interim");
          heard.textContent = "";
        }
        heard = bubble("user", heard, text);
      },
      speech: (on, playing) => {
        if (on) this.dataset.speech = "";
        else delete this.dataset.speech;
        // The visitor stopped: the agent is thinking until it speaks (or nothing comes).
        if (on) delete this.dataset.thinking;
        if (on && !playing) this.stageCaption("user", "");
        else if (!playing && interim) this.dataset.thinking = "";
        this.refresh();
        if (on && !playing) {
          showInterim();
          this.setStatus(this.t.voice.hearing, "busy");
          this.scrollLog();
        } else if (!on && interim) {
          // No words from the provider after a while: it was not speech to it (a noise).
          interimTimer = setTimeout(() => { if (!interim?.textContent) dropInterim(); }, 8000);
        }
      },
      // The visitor's words so far: the browser's recognizer, or the server's own streaming
      // words ("partial", which replace the recognizer). Each one replaces the last.
      caption: (text) => {
        if (!heard) this.stageCaption("user", text);
        const item = heard ?? showInterim();
        if (item === interim) {
          item.textContent = text;
          this.scrollLog();
        }
      },
      // The page's language is the visitor's (a recognizer in another language writes
      // nonsense); for Arabic, the site's own dialect when its voice names one.
      captionLanguage: () => {
        if (this.lang === "en") return "en-US";
        return this.api.voiceLanguage?.startsWith("ar") ? this.api.voiceLanguage : "ar-SA";
      },
      level: (rms) => this.style.setProperty("--va-level", Math.min(1, rms * 8).toFixed(2)),
      said: (text) => {
        said = bubble("assistant", said, text);
        this.stageCaption("assistant", said.textContent);
      },
      tool: (msg) => { if (msg.status === "started") this.setStatus(this.t.tools[msg.name] || this.t.thinking, "busy"); },
      ui: (msg) => {
        this.turnId = msg.turn_id;
        msg.commands.forEach((command, i) => {
          chain = chain.then(() => this.effects.run(command, { turn: msg.turn_id, seq: msg.seq + i }));
        });
      },
      interrupted: () => {
        if (said) said.textContent += " …";
        // A short visible beat: the visitor sees the agent stopped for them.
        clearTimeout(this.interruptTimer);
        this.interruptTimer = setTimeout(() => { this.interruptTimer = null; this.refresh(); }, INTERRUPT_BEAT_MS);
        this.refresh();
      },
      turn_done: () => {
        finish();
        delete this.dataset.thinking;
        this.refresh();
      },
      error: (code) => {
        if (code !== "transport_failed") this.setStatus(this.t.voice.error[code] || this.t.failed, "error");
      },
      closed: (reason) => {
        heard = said = null;
        dropInterim();
        this.stageCaption("user", "");
        delete this.dataset.speech;
        delete this.dataset.thinking;
        clearTimeout(this.interruptTimer);
        this.interruptTimer = null;
        this.style.setProperty("--va-level", "0");
        if (reason === "transport_failed") {
          // WebRTC could not reach its server from here: the same voice over the socket.
          this.voiceSocketOnly = true;
          this.voice = null;
          this.toggleVoice();
          return;
        }
        this.dataset.voice = "off";
        this.ui.send.disabled = false;
        this.paintLanguages();
        this.paintModes();
        this.host?.keepVoice?.(false);
        this.ui.input.placeholder = this.t.placeholder;
        this.ui.mic.setAttribute("aria-pressed", "false");
        this.ui.mic.setAttribute("aria-label", this.t.voice.start);
        const ended = this.t.voice.ended[reason];
        if (ended) this.setStatus(ended, "error");
        else if (!this.t.voice.error[reason]) this.setStatus(this.t.ready);
        // Refused at the start (microphone, limits) or lost on the way: say so and offer
        // typing, with the caret in the field. "superseded" is not a failure here.
        this.voiceProblem = this.t.voice.error[reason] ? "error"
          : ended && reason !== "superseded" ? "text-fallback" : null;
        this.refresh();
        if (this.voiceProblem && !this.ui.panel.hidden && !this.minimised) this.ui.input.focus();
        this.effects.leave();
      },
    };
  }

  /** What the widget is doing now, as one word: derived from the voice link's state and the
   * turn's signals (never stored on its own), set as data-phase for the orb, the face, the
   * labels and the stylesheet. */
  phase() {
    if (this.ui.panel.hidden && !this.minimised) return "launcher";
    const voice = this.dataset.voice || "off";
    if (voice === "off") return this.voiceProblem || (this.busy ? "thinking" : "idle");
    if (this.interruptTimer) return "interrupted";
    if (voice === "connecting") return "opening";
    if (voice === "reconnecting" || voice === "speaking") return voice;
    if (voice === "checking" || this.dataset.thinking !== undefined) return "thinking";
    return this.dataset.speech !== undefined ? "hearing" : "listening";
  }

  /** Brings everything that reads the phase up to date: the stage (shown with its orb
   * running while voice is on, or always in the orb look, with the panel open), its label,
   * the minimised pill's label and the "type instead" row. */
  refresh() {
    const phase = this.phase();
    this.dataset.phase = phase;
    const voice = this.dataset.voice || "off";
    const v = this.t.voice;
    const label = { idle: this.ui.mic.hidden ? this.t.title : v.start, opening: v.connecting, listening: v.listening,
                    hearing: v.hearing, thinking: voice === "checking" ? v.checking : this.t.thinking, speaking: v.speaking,
                    interrupted: v.interrupted, reconnecting: v.reconnecting, error: v.unavailable,
                    "text-fallback": v.unavailable }[phase] || "";
    const failed = phase === "error" || phase === "text-fallback";
    this.ui.stageLabel.textContent = failed ? "" : label; // the row above says it, with its retry
    this.ui.pillLabel.textContent = label;
    this.ui.alert.hidden = !this.hint && !failed;
    this.ui.alertText.textContent = this.hint || v.unavailable;
    this.ui.alertRetry.hidden = !!this.hint || !failed || this.ui.mic.hidden;
    const open = !this.ui.panel.hidden && !this.minimised;
    // The orb look keeps its orb in view (it is the microphone); the others show it with voice.
    const on = (voice !== "off" || this.dataset.look === "orb") && open && !this.ui.mic.hidden;
    this.ui.stage.hidden = !on;
    this.ui.stage.querySelector(".stage-orb").setAttribute("aria-label", voice !== "off" ? v.stop : v.start);
    if (!on) {
      this.face?.stop();
      return this.orb.stop();
    }
    this.orb.start();
    this.face?.start();
  }

  /** A short visible note in the panel (the status line is hidden in the orb look). */
  showHint(text) {
    this.hint = text;
    this.setStatus(text, "busy");
    clearTimeout(this.hintTimer);
    this.hintTimer = setTimeout(() => { this.hint = null; this.refresh(); }, 3500);
    this.refresh();
  }

  /** The assistant's face (data-avatar): over the orb, on the launcher, and a greeting
   * beside the launcher once per visit. Loaded only when a site asks for it. */
  async mountAvatar() {
    const { Avatar } = await import(new URL("avatar.js", BASE).href);
    const reduce = matchMedia("(prefers-reduced-motion: reduce)").matches;
    this.face = new Avatar(this.faceSlot, () => this.voice?.levels?.() ?? {}, () => this.dataset.phase, reduce);
    this.launcherFace = new Avatar(this.shadowRoot.querySelector(".launcher-face"), () => ({}), () => "off", reduce);
    if (!this.ui.stage.hidden) this.face.start();
    if (!this.ui.launcher.hidden) this.launcherFace.start();
    const seen = `vagent:${SITE}:greeted`;
    if (sessionStorage.getItem(seen)) return;
    setTimeout(() => {
      if (!this.ui.launcher.hidden) this.shadowRoot.querySelector(".greeting").hidden = false;
      sessionStorage.setItem(seen, "1");
    }, 1200);
  }

  hideGreeting() {
    this.shadowRoot.querySelector(".greeting").hidden = true;
  }

  /** The words of the moment under the orb: the visitor's while they speak, then the
   * agent's (its last two lines). The log keeps every word; this is for the eye only. */
  stageCaption(role, text) {
    this.ui.stageCaption.className = `stage-caption ${role}`;
    // A long reply: its tail, from a word start, so the words being spoken stay in view.
    const tail = text.length > 110 ? `… ${text.slice(-110).replace(/^\S*\s/, "")}` : text;
    this.ui.stageCaption.textContent = tail;
    this.ui.pillCaption.textContent = tail;
  }

  /** Move the panel to the other side of the screen when it would cover highlighted products.
   * Only horizontal overlap counts: it does not change while the page scrolls. */
  dockAway(elements) {
    const panel = this.ui.panel.getBoundingClientRect();
    if (this.ui.panel.hidden || panel.width >= innerWidth * 0.9) return; // closed, or a mobile sheet
    if (this.placement.moved) return; // the visitor put it where they want it
    const covered = (left, right) =>
      elements.filter((e) => { const r = e.getBoundingClientRect(); return r.left < right && r.right > left; }).length;
    const flipped = innerWidth - panel.right; // the panel's left edge on the other side
    if (covered(flipped, flipped + panel.width) < covered(panel.left, panel.right)) {
      this.dataset.dock = this.dataset.dock === "start" ? "end" : "start";
    }
  }

  // ---- transcript ------------------------------------------------------------------------

  addBubble(role, text, save = true) {
    const item = document.createElement("li");
    item.className = `msg ${role}`;
    item.dir = "auto"; // an English reply on an Arabic page keeps its punctuation in place
    item.textContent = text;
    this.ui.log.append(item);
    if (save && text) this.saveLog(role, text);
    this.scrollLog();
    return item;
  }

  /** A card in the chat: a product preview, a cart offer, or the strip of a search's first
   * products (scrolls sideways inside the chat; Open is the only action on its cards). */
  addCard(card) {
    if (card.kind === "return") return this.addReturnCard(card);
    if (card.kind === "strip") {
      const strip = document.createElement("li");
      strip.className = "strip";
      for (const each of card.cards) {
        const [mini, body] = this.cardBase("div", each, each.price);
        mini.classList.add("mini");
        this.fillProduct(mini, body, each);
        strip.append(mini);
      }
      this.ui.log.append(strip);
      this.scrollLog();
      return;
    }
    const amount = card.kind === "offer" ? card.unit_price * card.quantity : card.price;
    const [item, body] = this.cardBase("li", card, amount);
    if (card.kind === "offer") {
      this.fillOffer(item, body, card);
      return;
    }
    this.fillProduct(item, body, card);
    this.ui.log.append(item);
    this.scrollLog();
  }

  /** A card's picture, name and price (with the old price struck when it is on sale). */
  cardBase(tag, card, amount) {
    const item = document.createElement(tag);
    item.className = "card";
    item.dir = "auto";
    item.dataset.productId = card.product_id;
    if (card.image) {
      const img = document.createElement("img");
      img.alt = card.name;
      img.addEventListener("error", () => img.remove()); // no photo is better than a broken one
      img.src = new URL(card.image, document.baseURI).href;
      item.append(img);
    }
    const body = document.createElement("div");
    const name = document.createElement("strong");
    name.textContent = card.name;
    const price = document.createElement("span");
    price.className = "price";
    price.textContent = `${amount.toLocaleString("en")} ${card.currency}`;
    if (card.regular_price) {
      const was = document.createElement("s");
      was.textContent = `${card.regular_price.toLocaleString("en")} ${card.currency}`;
      price.append(" ", was);
    }
    body.append(name, price);
    return [item, body];
  }

  /** A product card's key facts, stock and Open (a visitor click opens its page). */
  fillProduct(item, body, card) {
    if (card.key) {
      const key = document.createElement("small");
      key.textContent = card.key;
      body.append(key);
    }
    if (!card.in_stock) {
      const stock = document.createElement("small");
      stock.className = "stock";
      stock.textContent = this.t.outOfStock;
      body.append(stock);
    }
    const open = document.createElement("button");
    open.type = "button";
    open.textContent = this.t.openProduct;
    open.addEventListener("click", () => this.host?.openProduct(card.product_id)); // a visitor click
    body.append(open);
    item.append(body);
  }

  /** A return request: nothing is sent until the visitor clicks its button (an explicit event).
   * One key per card: a retry or second click is the same request, and the server sends once. */
  addReturnCard(card) {
    const t = this.t.returns;
    const item = document.createElement("li");
    item.className = "card offer";
    item.dir = "auto";
    const body = document.createElement("div");
    const title = document.createElement("strong");
    title.textContent = t.title(card.order_id);
    const terms = document.createElement("small");
    terms.textContent = `${card.item}  × ${card.quantity}`;
    const note = document.createElement("small");
    note.className = "note";
    note.setAttribute("role", "status");
    const send = document.createElement("button");
    send.type = "button";
    send.className = "primary";
    send.textContent = t.send;
    const later = document.createElement("button");
    later.type = "button";
    later.textContent = this.t.notNow;
    const actions = document.createElement("p");
    actions.className = "actions";
    actions.append(send, later);
    body.append(title, terms, actions, note);
    item.append(body);
    this.ui.log.append(item);
    this.scrollLog();

    const key = Array.from(crypto.getRandomValues(new Uint8Array(16)), (b) => b.toString(16).padStart(2, "0")).join("");
    const decide = async (decision) => {
      send.disabled = later.disabled = true;
      if (decision === "confirm") send.textContent = t.sending;
      const result = await this.api.decideReturn(card.workflow_id, decision, key);
      // Still waiting for the visitor (the shop could not be asked just now) is also "try again".
      if (["error", "awaiting_confirmation"].includes(result.status) || result.busy) {
        send.disabled = later.disabled = false;
        send.textContent = t.send;
        note.textContent = result.busy ? t.busy : t.error;
        return;
      }
      if (result.status !== "effect_pending") actions.remove();
      this.cardAnswered("return", card.workflow_id);
      const said = t[result.status];
      note.textContent = typeof said === "function" ? said(result.return_id) : said || t.error;
    };
    send.addEventListener("click", () => decide("confirm"));
    later.addEventListener("click", () => decide("cancel"));
  }

  /** An exact cart offer: nothing is added until the visitor clicks Add (an explicit event). */
  fillOffer(item, body, card) {
    item.classList.add("offer");
    const terms = document.createElement("small");
    const options = Object.values(card.options || {}).join(" · ");
    terms.textContent = [options, `× ${card.quantity}`].filter(Boolean).join("  ");
    const note = document.createElement("small");
    note.className = "note";
    note.setAttribute("role", "status");
    const add = document.createElement("button");
    add.type = "button";
    add.className = "primary";
    add.textContent = this.t.add;
    const later = document.createElement("button");
    later.type = "button";
    later.textContent = this.t.notNow;
    const actions = document.createElement("p");
    actions.className = "actions";
    actions.append(add, later);
    body.append(terms, actions, note);
    item.append(body);
    this.ui.log.append(item);
    this.scrollLog();

    const settle = (text) => { actions.remove(); note.textContent = text; };
    later.addEventListener("click", () => settle(this.t.offer.dismissed));
    // One key per offer: a retry or second click is the same effect. (randomUUID needs a
    // secure context; getRandomValues does not.)
    const key = Array.from(crypto.getRandomValues(new Uint8Array(16)), (b) => b.toString(16).padStart(2, "0")).join("");
    add.addEventListener("click", async () => {
      add.disabled = later.disabled = true;
      add.textContent = this.t.adding;
      const sessionId = sessionStorage.getItem(this.sessionKey);
      const result = await this.api.confirm(card.proposal_id, sessionId, key);
      if (result.status === "error" || result.status === "unknown") {
        // Unknown: the server re-reads the shop cart before sending anything again.
        add.disabled = later.disabled = false;
        add.textContent = this.t.add;
        note.textContent = this.t.offer[result.status] || this.t.offer.error;
        return;
      }
      if (result.status === "added") this.cardAnswered("cart", card.proposal_id);
      if (result.status === "added" && this.api.shop) {
        // "Added" is said only when this browser's own shop cart shows the line: a cart
        // token the shop handed out can name a session the browser does not hold (a first
        // visit without the storefront's session snippet, docs/HOST-CONTRACT.md).
        const seen = await this.api.shopCartHas([result.line?.sku, card.product_id].filter(Boolean));
        settle(seen === true ? this.t.offer.added : seen === false ? this.t.offer.not_in_shop_cart : this.t.offer.unchecked);
        // Ask the storefront to show its cart (block themes listen for this event); the
        // line is never added a second time through the host.
        if (seen) {
          document.body.dispatchEvent(new Event("wc-blocks_added_to_cart"));
          this.host?.showCart?.(); // the shop's own cart drawer, where the host has one
        }
        const mirror = seen === true ? { status: "done", detail: "shop cart" }
          : { status: "failed", detail: seen === false ? "not in this browser's shop cart" : "shop cart unreadable" };
        if (card.turn) this.api.ack(card.turn, sessionId, [{ seq: card.seq, type: "cart_mirror", ...mirror }]);
        return;
      }
      settle(this.t.offer[result.status] || this.t.offer.error);
      if (result.status !== "added") return;
      // Our cart changed; the page's own cart follows it (a mirror, reported as an ack).
      let mirror = { status: "done", detail: "no host cart" };
      try {
        const done = await this.host?.addToCart?.(card.product_id, { quantity: card.quantity, options: card.options });
        if (done) mirror = done.ok === false ? { status: "failed", detail: String(done.error).slice(0, 120) } : { status: "done" };
      } catch (error) {
        mirror = { status: "failed", detail: String(error?.message || error).slice(0, 120) };
      }
      if (card.turn) this.api.ack(card.turn, sessionId, [{ seq: card.seq, type: "cart_mirror", ...mirror }]);
    });
  }

  /** A live voice connection learns that a card was answered; the server reads the outcome. */
  cardAnswered(card, id) {
    if (this.voice?.active) this.voice.send({ type: "card", card, id });
  }

  addError(text, retryable, message = this.t.failed) {
    const item = this.addBubble("error", message, false);
    if (retryable) {
      const button = document.createElement("button");
      button.type = "button";
      button.textContent = this.t.retry;
      button.addEventListener("click", () => { item.remove(); this.submit(text); });
      item.append(" ", button);
    }
    this.setStatus(message, "error");
  }

  setStatus(text, state = "idle") {
    this.ui.status.textContent = text;
    this.dataset.state = state;
  }

  scrollLog() {
    this.ui.log.scrollTop = this.ui.log.scrollHeight;
  }

  /** Delete this visitor on the server (two clicks), then everything this tab kept. */
  async forget() {
    if (!this.forgetArmed) {
      this.forgetArmed = true;
      this.paintForget(true);
      setTimeout(() => { this.forgetArmed = false; this.paintForget(false); }, 5000);
      return;
    }
    this.forgetArmed = false;
    const ok = await this.api.forgetMe().catch(() => false);
    if (!ok) { this.setStatus(this.t.failed, "error"); return; }
    for (const key of [this.sessionKey, this.logKey]) sessionStorage.removeItem(key);
    this.ui.log.replaceChildren();
    this.paintForget(false);
    this.setStatus(this.t.forgotten);
  }

  savedLog() {
    try { return JSON.parse(sessionStorage.getItem(this.logKey) || "[]"); } catch { return []; }
  }

  saveLog(role, text) {
    const log = [...this.savedLog(), { role, text }].slice(-MAX_LOG);
    sessionStorage.setItem(this.logKey, JSON.stringify(log));
  }
}

function cleanAck(ack) {
  const { seq, type, status, detail, ms } = ack;
  return { seq, type, status, ms, detail: detail ? String(detail).slice(0, 120) : null };
}

// One short line for what the visitor did, e.g. "category earbuds", "sort price_asc".
function describeChange(a, b) {
  if (b.view === "product" && b.product && b.product.id !== a.product?.id) return `opened ${b.product.id}`;
  if (b.category !== a.category && b.category) return `category ${b.category}`;
  if (b.query !== a.query && b.query) return `search ${b.query}`.slice(0, 80);
  if (b.sort !== a.sort && b.sort) return `sort ${b.sort}`;
  if (JSON.stringify(b.filters) !== JSON.stringify(a.filters)) return "changed filters";
  if (b.view !== a.view) return `view ${b.view}`;
  if (b.cart_count !== a.cart_count && b.cart_count != null) return `cart ${b.cart_count} items`;
  return null;
}

/** The widget's look: `?vagent_look=` on the page (kept for the tab, to compare looks while
 * browsing), else the host's, else "orb". */
const LOOKS = ["orb", "glass", "classic"];
function pickLook(host) {
  const asked = new URLSearchParams(location.search).get("vagent_look");
  if (LOOKS.includes(asked)) sessionStorage.setItem("vagent:look", asked);
  const kept = sessionStorage.getItem("vagent:look");
  return LOOKS.includes(kept) ? kept : LOOKS.includes(host) ? host : "orb";
}

/** The assistant's face: `?vagent_avatar=` on the page (kept for the tab; "off" removes it),
 * else the host's. Off unless a site asks for it. */
const AVATARS = ["saudi-youth"];
function pickAvatar(host) {
  const asked = new URLSearchParams(location.search).get("vagent_avatar");
  if (asked === "off" || AVATARS.includes(asked)) sessionStorage.setItem("vagent:avatar", asked);
  const kept = sessionStorage.getItem("vagent:avatar");
  if (kept === "off") return null;
  return AVATARS.includes(kept) ? kept : AVATARS.includes(host) ? host : null;
}

export function start({ api, site, look, avatar }) {
  if (customElements.get("agent-widget")) return; // started already (a second loader)
  API = api;
  SITE = site;
  LOOK = look;
  AVATAR = avatar;
  customElements.define("agent-widget", AgentWidget);
  const element = document.createElement("agent-widget");
  const host = findHost();
  if (host?.mount) host.mount(element);
  else document.body.append(element);
}
