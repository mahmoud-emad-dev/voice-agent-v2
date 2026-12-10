// The embeddable agent widget. Host pages load the small loader (widget.js), which imports
// this module from the release's versioned folder and calls `start`.
// It mounts in a Shadow DOM (styles cannot leak either way), talks to the host page only
// through host.js, and to the agent only through stream.js. All text is set with
// textContent; nothing from the server or the page is ever parsed as HTML.

import { productImage, useImageHost } from "./media.js";
import { COMPARISON, Comparison } from "./comparison.js";
import { GuidedCheckout } from "./checkout.js";
import { Effects, PACED, QUICK_VIEW, configureLook, refusedAsk } from "./effects.js";
import { HighlightCues, mentions, textPacing, textQuickCues } from "./highlight-cues.js";
import { findHost } from "./host.js";
import { Orb } from "./orb.js";
import { BLOCKED, PHONE, Placement, covered as regionShare, importantRegions } from "./placement.js";
import { Reveal, formatMoney, textDirection } from "./render.js";
import { Failure, Outbox, Status, fromError, fromStreamError, recover } from "./runtime.js";
import { AgentApi } from "./stream.js";
import { Toasts } from "./toast.js";
import { Visualizer } from "./visualizer.js";
import { VoiceLink } from "./voice.js";
import { Overlays } from "./overlays.js";
import { Workspace } from "./workspace.js";

// This module's own folder (the stylesheet and the voice worklet are beside it), the
// agent's API and the site id: set once by `start`.
const BASE = new URL(".", import.meta.url);
let API;
let SITE;
let LOOK; // the host's choice of look (data-look on the loader), if any
let AVATAR; // the host's face for the assistant (data-avatar on the loader), if any
const MAX_LOG = 40;
const INTERRUPT_BEAT_MS = 700;
// A cart offer outside the panel (the chip by the launcher or the compact bar): unanswered
// for this long it goes, as a "Not now"; its answer stays readable for a moment.
const CHIP_MS = 20000;
// The five views (view()); a site may list fewer (bootstrap `views`). A view it does not list
// is never shown. closed and standard are always listed (the server checks).
const VIEWS = ["closed", "ambient", "compact", "standard", "expanded"];
const CHIP_ANSWER_MS = 3500;
// Static icons (inline SVG, currentColor): no emoji font differences between phones.
const MIC_ICON = `<svg viewBox="0 0 24 24" width="20" height="20" aria-hidden="true" fill="none" stroke="currentColor"
  stroke-width="2" stroke-linecap="round"><rect x="9" y="3" width="6" height="11" rx="3"/><path d="M5 11a7 7 0 0 0 14 0M12 18v3"/></svg>`;
const SPARKLE_ICON = `<svg class="sparkle" viewBox="0 0 24 24" width="24" height="24" aria-hidden="true" fill="currentColor">
  <path d="M12 2.5c.6 4.6 2.9 6.9 7.5 7.5-4.6.6-6.9 2.9-7.5 7.5-.6-4.6-2.9-6.9-7.5-7.5 4.6-.6 6.9-2.9 7.5-7.5z"/>
  <path d="M19 15.5c.3 1.9 1.1 2.7 3 3-1.9.3-2.7 1.1-3 3-.3-1.9-1.1-2.7-3-3 1.9-.3 2.7-1.1 3-3z" opacity=".8"/></svg>`;
const MIN_ICON = `<svg viewBox="0 0 24 24" width="18" height="18" aria-hidden="true" fill="none" stroke="currentColor"
  stroke-width="2.2" stroke-linecap="round"><path d="M6 13h12"/></svg>`;
const SHIELD_ICON = `<svg viewBox="0 0 24 24" width="18" height="18" aria-hidden="true" fill="none" stroke="currentColor"
  stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><path d="M12 3l7 3v5c0 4.5-3 8-7 10-4-2-7-5.5-7-10V6z"/></svg>`;
const RETRY_ICON = `<svg viewBox="0 0 24 24" width="14" height="14" aria-hidden="true" fill="none" stroke="currentColor"
  stroke-width="2.2" stroke-linecap="round" stroke-linejoin="round"><path d="M20 11a8 8 0 1 0-2.3 5.7M20 4v7h-7"/></svg>`;
const EXPAND_ICON = `<svg viewBox="0 0 24 24" width="16" height="16" aria-hidden="true" fill="none" stroke="currentColor"
  stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><path d="M14 4h6v6M10 20H4v-6M20 4l-7 7M4 20l7-7"/></svg>`;
const MUTE_ICON = `<svg viewBox="0 0 24 24" width="16" height="16" aria-hidden="true" fill="none" stroke="currentColor"
  stroke-width="2" stroke-linecap="round"><rect x="9" y="3" width="6" height="11" rx="3"/><path d="M5 11a7 7 0 0 0 14 0M12 18v3"/>
  <path class="slash" d="M4 4l16 16"/></svg>`;
const STOP_ICON = `<svg viewBox="0 0 24 24" width="14" height="14" aria-hidden="true" fill="currentColor"><rect x="6" y="6" width="12" height="12" rx="2"/></svg>`;
const TYPE_ICON = `<svg viewBox="0 0 24 24" width="20" height="20" aria-hidden="true" fill="none" stroke="currentColor"
  stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round"><rect x="3" y="6" width="18" height="12" rx="2.5"/><path d="M7 10h.01M11 10h.01M15 10h.01M8 14h8"/></svg>`;
const SEND_ICON = `<svg viewBox="0 0 24 24" width="20" height="20" aria-hidden="true" fill="currentColor">
  <path d="M3.4 20.4 21 12 3.4 3.6l-.1 6.5L15 12 3.3 13.9z"/></svg>`;

const TEXT = {
  en: {
    title: "Shopping assistant", switchLang: "العربية", open: "Chat with the assistant", close: "Close", send: "Send",
    placeholder: "Ask about a product…", thinking: "Thinking…", ready: "Ask me anything about the shop",
    greeting: "How can I help you today?", eyebrow: "SHOP BY VOICE",
    retry: "Try again", failed: "Something went wrong.",
    conn: { connecting: "Connecting…", reconnecting: "Reconnecting…", offline: "You're offline. We'll reconnect when you're back.",
            unavailable: "The assistant isn't reachable right now.", retry: "Try again", notSent: "Not sent",
            interrupted: "The reply was cut off.", regenerate: "Regenerate", timeout: "This is taking too long.",
            modelFailed: "The assistant couldn't finish this reply.", refused: "This message couldn't be sent.",
            busyWait: "Busy, retrying in a moment…", micOn: "Microphone on", stopMic: "Stop the microphone" },
    notice: (days) => `Messages are kept for ${days} days to improve the assistant; please don't share personal data.`,
    checkoutHere: "Check out here", viewCart: "View cart",
    limited: { rate_limited: "Too many messages at once: wait a moment, then try again.",
               busy: "Busy right now: try again in a few seconds.",
               demo_resting: "The assistant is unavailable for the rest of today. Please come back tomorrow." }, offline: "You are offline.", openProduct: "Open",
    outOfStock: "Out of stock",
    forget: "Your privacy", forgetSure: "Delete everything? Click again",
    privacy: { title: "Your privacy", body: "We keep the conversation so you can pick up where you left off.",
               keep: "Keep conversation", del: "Delete conversation" },
    forgotten: "Deleted: this conversation and your saved preferences are gone.",
    forgetPending: "Cleared here. The shop's copy will be deleted as soon as it can be reached.",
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
    typeHere: "Type a message", minimise: "Minimise", restore: "Open the assistant", expand: "Expand", collapse: "Smaller", backToPage: "Back to the page", dismiss: "Dismiss",
    latest: "Latest",
    done: { shown: (n) => (n ? `Showing ${n} product${n === 1 ? "" : "s"}` : "Showing the results"), sorted: "Sorted for you",
            product: "Opened the product", cart: "Opened your bag", category: "Opened the category", checkout: "Opened checkout",
            home: "Back to the home page", page: "Opened the page", added: "Added to your bag", updated: "Your bag was updated",
            inChat: "The results are in the chat: open it to see them", failed: "That didn't work on the page" },
    mute: "Mute the microphone", unmute: "Turn the microphone back on", end: "End voice", move: "Drag to move (Alt + arrow keys); double-click to reset",
    resize: "Drag to resize",
    voice: { beta: "Beta", talk: "Talk to me", start: "Talk to the assistant", stop: "Stop voice", connecting: "Connecting…", listening: "Listening…", hearing: "Hearing you…",
             speaking: "Speaking…", checking: "Checking…", reconnecting: "Reconnecting…", interrupted: "Go ahead…",
             unavailable: "Voice unavailable — type instead", retry: "Try voice again",
             typing: "Voice is on: stop it to type", typed: "Type here, voice stays on…",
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
    greeting: "كيف أقدر أساعدك اليوم؟", eyebrow: "تسوّق بصوتك",
    retry: "حاول مرة أخرى", failed: "حدث خطأ.",
    conn: { connecting: "جارٍ الاتصال…", reconnecting: "جارٍ إعادة الاتصال…", offline: "أنت غير متصل. سنعيد الاتصال عند عودة الشبكة.",
            unavailable: "المساعد غير متاح الآن.", retry: "حاول مرة أخرى", notSent: "لم تُرسل",
            interrupted: "انقطع الرد.", regenerate: "أعد الرد", timeout: "استغرق الأمر وقتًا أطول من المعتاد.",
            modelFailed: "لم يتمكن المساعد من إكمال هذا الرد.", refused: "تعذر إرسال هذه الرسالة.",
            busyWait: "مشغول، سنعيد المحاولة بعد لحظة…", micOn: "الميكروفون يعمل", stopMic: "أوقف الميكروفون" },
    notice: (days) => `تُحفظ الرسائل ${days} يومًا لتحسين المساعد؛ من فضلك لا تشارك بيانات شخصية.`,
    checkoutHere: "أكمل الطلب هنا", viewCart: "اعرض السلة",
    limited: { rate_limited: "رسائل كثيرة في وقت قصير: انتظر قليلًا ثم حاول مرة أخرى.",
               busy: "الخدمة مشغولة الآن: حاول مرة أخرى بعد ثوانٍ.",
               demo_resting: "المساعد غير متاح لبقية اليوم. عد غدًا من فضلك." }, offline: "أنت غير متصل.", openProduct: "افتح",
    outOfStock: "غير متوفر",
    forget: "خصوصيتك", forgetSure: "حذف كل شيء؟ اضغط مرة أخرى",
    privacy: { title: "خصوصيتك", body: "نحتفظ بالمحادثة لتكمل من حيث توقفت.",
               keep: "احتفظ بالمحادثة", del: "احذف المحادثة" },
    forgotten: "تم الحذف: لم تعد المحادثة ولا تفضيلاتك المحفوظة موجودة.",
    forgetPending: "مُسحت هنا، وسيُحذف ما لدى المتجر فور الوصول إليه.",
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
    typeHere: "اكتب رسالة", minimise: "تصغير", restore: "افتح المساعد", expand: "تكبير", collapse: "تصغير الحجم", backToPage: "العودة إلى الصفحة", dismiss: "إغلاق",
    latest: "الأحدث",
    done: { shown: (n) => (n ? `عرضت لك ${n} منتج` : "عرضت لك النتائج"), sorted: "رتّبتها لك",
            product: "فتحت صفحة المنتج", cart: "فتحت سلتك", category: "فتحت القسم", checkout: "فتحت صفحة الدفع",
            home: "رجعت للصفحة الرئيسية", page: "فتحت الصفحة", added: "انضاف إلى سلتك", updated: "تحدّثت سلتك",
            inChat: "النتائج في المحادثة: افتحها تشوفها", failed: "ما قدرت أنفّذ هذا على الصفحة" },
    mute: "كتم الميكروفون", unmute: "تشغيل الميكروفون", end: "إنهاء المحادثة الصوتية", move: "اسحب للتحريك (Alt + الأسهم)؛ نقرتان لإعادته",
    resize: "اسحب لتغيير الحجم",
    voice: { beta: "تجريبي", talk: "كلّمني بصوتك", start: "تحدث مع المساعد بصوتك", stop: "أوقف الصوت", connecting: "جارٍ الاتصال…", listening: "أستمع…", hearing: "أسمعك…",
             speaking: "أتحدث…", checking: "أراجع…", reconnecting: "أعيد الاتصال…", interrupted: "تفضل…",
             unavailable: "الصوت غير متاح — اكتب بدلًا منه", retry: "جرّب الصوت مرة أخرى",
             typing: "الصوت يعمل: أوقفه لتكتب", typed: "اكتب هنا والصوت شغال…",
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
  /** moveBefore() keeps the running state and calls this instead of a disconnect/connect. */
  connectedMoveCallback() {
    this.replan?.(true);
  }

  connectedCallback() {
    // Moved by the host (into an open modal dialog and back): place again, so the panel keeps
    // off what that dialog shows (a cart drawer on the panel's side).
    if (this.shadowRoot) return this.replan?.(true);
    this.host = findHost();
    useImageHost(this.host);
    this.api = new AgentApi(API, SITE, this.host);
    this.api.retryForget().catch(() => {}); // a delete left pending on an earlier visit
    this.sessionKey = `vagent:${SITE}:session`;
    this.logKey = `vagent:${SITE}:log`;
    this.langKey = `vagent:${SITE}:lang`;
    // The visitor's own choice (the ع / EN switch), else the site's language (bootstrap
    // `language`, kept from the last visit), else Arabic. The page's <html lang> does not
    // decide: a shop's theme may say "en" on an Arabic shop.
    const saved = localStorage.getItem(this.langKey);
    this.lang = ["ar", "en"].includes(saved) ? saved
      : localStorage.getItem(`vagent:${SITE}:site-lang`) === "en" ? "en" : "ar";
    this.lastPage = null; // JSON of the page state last sent: send it again only when it changed
    this.recent = [];
    this.turnId = null;
    this.busy = false;
    // Connection, conversation and voice: three states, read together (runtime.js).
    this.status = new Status();
    this.outbox = new Outbox(`vagent:${SITE}:outbox`);
    this.debug = new URLSearchParams(location.search).has("debug");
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
    this.status.on(() => this.paintConnection());
    this.api.onTransport = (state) => this.status.set(state);
    this.connect(); // at load: a token now, so the first message does not wait for it
    this.host?.onChange((page) => this.pageChanged(page));
    // No view picker inside the shop's preview: the widget's views are its
    // own controls; a host's bindQuickViewModes stays unused.
    // During voice the server hears what is on screen after the visitor scrolls (coalesced:
    // once scrolling stops, and only when the products in view changed).
    addEventListener("scroll", () => {
      clearTimeout(this.scrollTimer);
      this.scrollTimer = setTimeout(() => {
        if (!this.voice?.active || !this.page || this.effects.rings.length) return;
        const inView = [...this.effects.products()].filter(([, p]) => p.inView).map(([id]) => id).join();
        if (inView === this.lastInView) return;
        this.lastInView = inView;
        this.voice.pageMoved({ ...this.pageState(), rev: Date.now() });
      }, 1000);
    }, { passive: true });
    this.host?.getPage().then((page) => (this.page = page), () => {});
    // Arrived through go_to_page: show the section asked for, with the conversation open.
    if (this.effects.resume()) this.toggle(true);
  }

  render() {
    const root = this.attachShadow({ mode: "open" });
    const css = document.createElement("link");
    css.rel = "stylesheet";
    css.href = new URL("widget.css", BASE).href;
    // The default look lives in its own sheet: layout (widget.css) and look stay apart.
    const look = document.createElement("link");
    look.rel = "stylesheet";
    look.href = new URL("look-studio.css", BASE).href;
    root.append(css, look);
    root.append(...this.make(`
      <div class="fx" aria-hidden="true"></div>
      <button class="launcher" type="button"><span class="orb"></span>${SPARKLE_ICON}<span class="launcher-face"></span><span class="launcher-mark" aria-hidden="true"></span><span class="launcher-x" aria-hidden="true">×</span></button>
      <p class="greeting" hidden><button class="greeting-text" type="button"></button><button class="greeting-close" type="button">×</button></p>
      <div class="pill" role="group" hidden><button class="pill-open" type="button"><span class="pill-dot"></span><span class="pill-label"></span>
        <span class="pill-caption" dir="auto"></span></button><button class="vc-mute" type="button" data-act="mute">${MUTE_ICON}</button><button class="vc-end" type="button" data-act="end">${STOP_ICON}</button><button class="pill-type" type="button">${TYPE_ICON}</button><button class="pill-close" type="button"></button>
        <form class="pill-form"><input type="text" maxlength="2000" enterkeyhint="send" autocomplete="off"><button class="pill-send" type="submit">${SEND_ICON}</button></form>
        <button class="pill-reply" type="button" dir="auto" hidden></button></div>
      <div class="dock" role="group" hidden><button class="vc-mute" type="button" data-act="mute">${MUTE_ICON}</button><button class="vc-end" type="button" data-act="end">${STOP_ICON}</button></div>
      <div class="ws-backdrop" hidden></div>
      <section class="panel" role="dialog" hidden>
        <div class="handle" aria-hidden="true"></div>
        <header><div><span class="orb"></span><h2></h2><p class="status-row"><span class="conn" aria-hidden="true"></span><span class="status" role="status" aria-live="polite"></span></p></div>
          <span class="langs" role="group"><button type="button" lang="ar" data-lang="ar">ع</button><button type="button" lang="en" data-lang="en">EN</button></span>
          <button class="forget" type="button">${SHIELD_ICON}<span class="forget-text"></span></button><button class="expand" type="button">${EXPAND_ICON}<span class="expand-text"></span></button><button class="minimise" type="button">${MIN_ICON}</button><button class="close" type="button">×</button></header>
        <div class="privacy" role="dialog" hidden><strong></strong><p></p><div><button class="keep" type="button"></button><button class="delete" type="button"></button></div></div>
        <p class="execution" dir="ltr" hidden><span class="langs modes" role="group" aria-label="Voice execution mode"><button type="button" data-mode="direct">Direct</button><button type="button" data-mode="hybrid">Hybrid</button><button type="button" data-mode="auto">Auto</button></span><output></output></p>
        <p class="notice" hidden></p>
        <p class="alert" role="alert" hidden><span class="alert-text"></span><button class="alert-retry" type="button" hidden></button></p>
        <button class="talk-cta" type="button" hidden><span class="talk-cta-mark" aria-hidden="true"></span><span class="talk-cta-text"></span></button>
        <div class="stage" hidden><button class="stage-orb" type="button"><canvas aria-hidden="true"></canvas></button>
          <div class="face" aria-hidden="true"></div><p class="stage-label" aria-hidden="true"></p>
          <p class="stage-caption" aria-hidden="true" dir="auto"></p><div class="stage-ctl" role="group"><button class="vc-mute" type="button" data-act="mute">${MUTE_ICON}</button><button class="vc-end" type="button" data-act="end">${STOP_ICON}</button></div></div>
        <ol class="log"></ol>
        <div class="ws-surface" hidden></div>
        <button class="jump" type="button" hidden><svg viewBox="0 0 24 24" width="14" height="14" aria-hidden="true" fill="none"
          stroke="currentColor" stroke-width="2.4" stroke-linecap="round" stroke-linejoin="round"><path d="M12 5v14M6 13l6 6 6-6"/></svg><span></span></button>
        <pre class="debug" hidden></pre>
        <form><textarea rows="1" maxlength="2000"></textarea><button class="mic" type="button" hidden aria-pressed="false">${MIC_ICON}</button><button class="send" type="submit">${SEND_ICON}</button></form>
      </section>`));
    const $ = (s) => root.querySelector(s);
    this.ui = { launcher: $(".launcher"), panel: $(".panel"), log: $(".log"), status: $(".status"),
                notice: $(".notice"), input: $("textarea"), form: $(".panel > form"),
                pillForm: $(".pill-form"), pillInput: $(".pill-form input"), pillReply: $(".pill-reply"), title: $("h2"), close: $(".close"), send: $(".send"),
                forget: $(".forget"), langs: $(".langs"), mic: $(".mic"), stage: $(".stage"), talk: $(".talk-cta"), stageLabel: $(".stage-label"),
                stageCaption: $(".stage-caption"), face: $(".face"), header: $("header"), handle: $(".handle"),
                minimise: $(".minimise"), pill: $(".pill"), pillLabel: $(".pill-label"), pillCaption: $(".pill-caption"),
                execution: $(".execution"), alert: $(".alert"), alertText: $(".alert-text"), alertRetry: $(".alert-retry"),
                conn: $(".conn"), jump: $(".jump"), pillOpen: $(".pill-open"), dock: $(".dock"), expand: $(".expand"), debug: $(".debug"), launcherMark: $(".launcher-mark") };
    // Mute and end, wherever voice shows (the panel's stage, the compact bar, the ambient dock).
    root.addEventListener("click", (e) => {
      const act = e.target.closest?.("[data-act]")?.dataset.act;
      if (!act || !this.voice?.active) return;
      if (act === "end") this.endVoice();
      else this.voice.mute(!this.voice.muted);
    });
    this.ui.expand.addEventListener("click", () => this.expand(!this.expanded));
    // Follow the newest words only while the visitor is at the bottom; reading back up, they
    // keep their place and get a way back down.
    this.following = true;
    this.logTop = 0;
    this.handAt = -Infinity;
    for (const type of ["wheel", "touchmove", "pointerdown", "keydown"]) {
      this.ui.log.addEventListener(type, () => { this.handAt = performance.now(); }, { passive: true });
    }
    this.ui.log.addEventListener("scroll", () => {
      const log = this.ui.log;
      if (!log.clientHeight) return; // folded or under a comparison: no place to keep
      // Only a move up by their hand is the visitor reading back. Words that arrive between our
      // own scroll and this report leave the end out of sight too, and a bubble taken away moves
      // the view up, with nobody having scrolled.
      const end = log.scrollHeight - log.scrollTop - log.clientHeight < 48;
      const up = log.scrollTop < this.logTop - 1 && performance.now() - this.handAt < 1000;
      if (up) this.handAt = performance.now(); // a thrown scroll goes on after the finger left
      this.following = end || this.following && !up;
      this.logTop = log.scrollTop;
      if (end || !this.following) this.gliding = false;
      if (this.following && !end) return void (this.gliding || this.scrollLog());
      this.ui.jump.hidden = this.following || log.childElementCount < 2; // the welcome alone needs no way down
    }, { passive: true });
    // While a comparison shows, the log has no size (compact bar, or hidden in the workspace)
    // and the browser brings it back at its old place: the reply and the compared pair's cards
    // added meanwhile would sit below older listings. Back in sight, follow the newest.
    new ResizeObserver(() => {
      this.placeJump();
      if (this.following && this.ui.log.clientHeight) this.scrollLog();
    }).observe(this.ui.log);
    // A picture that loads makes its card taller after the words were followed.
    this.ui.log.addEventListener("load", () => { if (this.following && this.ui.log.clientHeight) this.scrollLog(); }, true);
    this.ui.jump.addEventListener("click", () => this.scrollLog(true));
    $(".stage-orb").addEventListener("click", () => this.toggleVoice());
    this.orb = new Orb($(".stage canvas"), () => this.voice?.levels?.() ?? {}, () => this.dataset.phase,
                       matchMedia("(prefers-reduced-motion: reduce)").matches,
                       () => this.ui.face.childElementCount > 0);
    // The studio look draws its own visual around the disc (its centre: the CSS disc's).
    this.visual = new Visualizer($(".stage canvas"), () => this.voice?.levels?.() ?? {}, () => this.dataset.phase,
                                 matchMedia("(prefers-reduced-motion: reduce)").matches, pickViz(null),
                                 () => ({ x: this.ui.stage.clientWidth / 2, y: this.stageCy ?? 74, r: this.stageDisc }));
    // showCard answers whether the card is in sight: the panel is hidden in closed, ambient and compact.
    configureLook(this.host?.highlightLook); // a site's own focus look (effects.js LOOK)
    this.effects = new Effects(this.host, $(".fx"), (card) => (this.addCard(card), ["standard", "expanded"].includes(this.view())),
                               matchMedia("(prefers-reduced-motion: reduce)").matches,
                               (elements) => this.dockAway(elements),
                               // A framed card still under the panel or sheet: fold to the compact bar.
                               () => this.autoCompact());
    // The comparison overlay; it reports its open set to the server like any page change.
    // The expanded view is a centred workspace; it hosts comparison, checkout and a product sheet.
    this.workspace = new Workspace(this, root);
    this.effects.workspace = this.workspace;
    this.effects.comparison = new Comparison(root, {
      embed: () => this.workspace.container(),
      // The overlay sits on the shop page and shows its values: it speaks the page's language.
      language: () => this.lang, // the assistant's: its words fill the values
      change: () => {
        this.refresh();
        if (this.voice?.active && this.page) this.voice.pageMoved({ ...this.pageState(), rev: Date.now() });
      },
      backToChat: () => { if (this.ui.panel.hidden) this.toggle(true); },
      // The visitor wants to talk while comparing: the workspace shows the comparison with the
      // composer under it (an over-the-page modal makes the chat unreachable).
      openChat: () => {
        if (!this.workspace.active && !(this.placement.movable && this.allows("expanded"))) return false;
        if (!this.workspace.active) this.expand(true);
        this.ui.input.focus({ preventScroll: true });
        return true;
      },
      canQuickView: () => !!this.host?.quickView,
      quickViewOpen: () => !!this.page?.quick_view,
      quickView: async (id) => {
        const comparison = this.effects.comparison;
        comparison.suspend(false);
        // Through run(): inside the workspace this opens its product sheet, else the shop's preview.
        const result = await this.effects.run({ type: "open_quick_view", product_id: id }, {});
        // The sheet opened for the comparison: its Back returns there.
        const sheet = this.workspace.sheet;
        if (sheet && !sheet.hidden && sheet.dataset.productId === id) this.workspace.returnTo = comparison;
        return result;
      },
      openProduct: (id) => { this.effects.comparison.dismiss(); return this.host?.openProduct(id); },
    });
    // The guided checkout on the shop's own cart; the agent opens it, an order needs the visitor's confirmation.
    this.checkout = new GuidedCheckout(root, {
      turn: () => this.turnId,
      api: this.api,
      // Never inside the workspace: the two are each nearly the page.
      language: () => this.lang,
      changed: () => this.cartChanged(), // a redraw, and a voice session hears the new state
      openNative: () => this.effects.run({ type: "navigate", page: "checkout" }, {}),
      shopName: () => this.api.siteNames?.[this.lang] || this.api.siteName || "",
      // Its "ask the assistant" card: the conversation, ready to type in (voice hears anyway).
      ask: () => {
        if (this.ui.panel.hidden) this.toggle(true);
        if (this.minimised) this.minimise(false);
        this.ui.input.focus({ preventScroll: true });
      },
    });
    // The agent changed the shop's cart (an offer accepted aloud, a quantity, a code): a short
    // notice and the storefront's own cart view re-read, as after the card's Add. The view the
    // visitor has never changes for it.
    this.effects.onCartUpdated = async (change) => {
      void this.checkout.sync(); // an open checkout follows (and marks the line it changed)
      await this.refreshShopCart();
      // An add is "added" only when this browser's own shop cart shows it (see the card's Add).
      const seen = change.action === "add" && change.product_id && this.api.shop ? await this.api.shopCartHas([change.product_id]) : true;
      // With the checkout open its own soft mark on the line is the notice: no toast over it.
      if (!this.checkout.open) this.toasts.show("success", change.action !== "add" ? this.t.done.updated : seen ? this.t.done.added : this.t.offer.unchecked);
      // The offer it answered (a spoken yes) stops offering Add.
      if (change.action === "add" && seen) await this.overlays.added(change.product_id);
      if (change.action === "add") this.offers?.get(change.product_id)?.(seen ? this.t.offer.added : this.t.offer.unchecked, seen);
      return seen ? { status: "done", detail: "notice shown, shop cart re-read" }
        : { status: "partial", detail: seen === false ? "line not seen in this browser's shop cart" : "shop cart unreadable" };
    };
    this.effects.onCheckoutUpdated = (command) => this.checkout.updated(command);
    this.registerOverlays();
    // A click on the shop itself (outside the widget) closes what floats over it;
    // never while an order is being placed (Overlays: busy).
    document.addEventListener("pointerdown", (e) => {
      const path = e.composedPath();
      if (!path.includes(this)) this.overlays.outside(path);
    }, true);
    // The guided checkout is the last step of an order, a view of its own.
    // It never shows with the workspace: from expanded the widget first goes back to the view
    // the visitor had, and the checkout opens in the middle of the page beside the chat.
    this.effects.pageProduct = () => this.page?.product?.id;
    this.effects.onCheckout = (step, orderId) => {
      if (!this.checkout.open) this.checkoutBar = false;
      if (this.view() === "expanded") this.expand(false);
      // One overlay at a time: the checkout replaces a preview or comparison (not itself).
      this.overlays.opening("checkout");
      const shown = this.checkout.show(step, orderId);
      this.refresh(); // it is open now (a phone folds the chat sheet under it)
      return shown;
    };
    this.ui.launcher.addEventListener("click", () => {
      if (this.talkingInCheckout()) { // the circle over the checkout opens the small bar there
        this.checkoutBar = true;
        return this.refresh();
      }
      if (this.minimised) return this.minimise(false);
      this.toggle(this.ui.panel.hidden);
    });
    // Voice first: with voice off, one big tap starts it again (never on its own).
    this.ui.talk.addEventListener("click", () => { if (!this.voice?.active) this.toggleVoice(); });
    // Intent (a pointer over the launcher, focus, a touch) opens the application socket ahead
    // of the click, so the first message does not wait for it; idle visitors never open one.
    // It warms only the connection: no model session starts before a message.
    const intent = () => { if (this.status.get("connection") === "ready") this.api.socket.connect(); };
    for (const type of ["pointerenter", "focus", "touchstart"]) {
      this.ui.launcher.addEventListener(type, intent, { passive: true });
    }
    root.querySelector(".greeting-text").addEventListener("click", () => this.toggle(true));
    root.querySelector(".greeting-close").addEventListener("click", () => this.hideGreeting());
    this.ui.close.addEventListener("click", () => this.toggle(false));
    // The privacy button opens a small choice; only "Delete" forgets.
    this.ui.privacy = root.querySelector(".privacy");
    this.ui.forget.addEventListener("click", () => this.showPrivacy(this.ui.privacy.hidden));
    this.ui.privacy.querySelector(".keep").addEventListener("click", () => this.showPrivacy(false));
    this.ui.privacy.querySelector(".delete").addEventListener("click", () => { this.showPrivacy(false); this.forget(); });
    this.ui.privacy.addEventListener("keydown", (e) => { if (e.key === "Escape") { e.stopPropagation(); this.showPrivacy(false); } });
    this.ui.langs.addEventListener("click", (e) => { if (e.target.dataset.lang) this.switchLanguage(e.target.dataset.lang); });
    this.ui.execution.addEventListener("click", (e) => {
      if (!e.target.dataset.mode || this.voice?.active) return; // fixed while a connection lasts
      this.api.voiceMode = e.target.dataset.mode;
      this.paintModes();
    });
    this.ui.minimise.addEventListener("click", () => { this.autoCompacted = false; this.minimise(true); });
    // A phone has no standard view: the bar's disc is the microphone, the
    // rest of it (or a swipe up) opens the full-screen assistant, and so does its arrow; a swipe down leaves (ambient with voice on).
    // Folded to the disc alone, or with no words beside it, the disc opens the assistant.
    this.ui.pillOpen.addEventListener("click", (e) => {
      if (!PHONE.matches) return this.minimise(false);
      const says = this.ui.pillLabel.offsetWidth && !this.ui.mic.hidden;
      // With the voice off its words are "Talk to me": one tap on them talks.
      // By place: the bar captures the pointer (it can be swiped), which hides the click's target.
      const hit = this.shadowRoot.elementFromPoint(e.clientX, e.clientY);
      const talk = hit?.closest(".pill-dot") || !this.voice?.active && this.phase() === "idle" && hit?.closest(".pill-label");
      if (talk && says && this.api.voice) return this.toggleVoice();
      this.fillScreen(true);
    });
    // The arrow points where it goes: up opens the assistant; down puts the typing field away,
    // or over the checkout the bar itself.
    root.querySelector(".pill-close").addEventListener("click", () => {
      if (this.typing || this.talkingInCheckout()) this.foldBar();
      else this.fillScreen(true);
    });
    root.querySelector(".pill-type").addEventListener("click", () => this.typeInBar(true));
    this.ui.pillForm.addEventListener("submit", (e) => {
      e.preventDefault();
      if (this.busy || !this.ui.pillInput.value.trim()) return; // still answering: the words wait
      void this.submit(this.ui.pillInput.value);
      this.ui.pillInput.value = "";
    });
    this.ui.pillReply.addEventListener("click", () => this.fillScreen(true));
    new MutationObserver(() => this.paintBarReply()).observe(this.ui.log, { subtree: true, childList: true, characterData: true });
    PHONE.addEventListener("change", () => this.refresh());
    addEventListener("popstate", () => this.wentBack());
    // Leaving the page from the full screen: coming back to it lands where the visitor was.
    addEventListener("pagehide", () => { if (this.scrollMode) history.scrollRestoration = this.scrollMode; });
    this.ui.alertRetry.addEventListener("click", () => {
      if (this.connectionProblem()) return this.connect(true); // a new bounded cycle
      this.voiceProblem = null;
      this.toggleVoice();
    });
    this.placement = new Placement(this, `vagent:${SITE}:pos`);
    this.toasts = new Toasts(root, () => this.t.dismiss);
    let views = null;
    try { views = JSON.parse(localStorage.getItem(`vagent:${SITE}:views`)); } catch { /* none yet */ }
    this.applyViews(views);
    // A stored workspace this site no longer allows is not restored.
    this.expanded = sessionStorage.getItem(`vagent:${SITE}:expanded`) === "1" && this.allows("expanded");
    // A phone: the bar the visitor left open is there on the shop's next page (never the full
    // screen over a page they just asked for).
    if (PHONE.matches) {
      this.expanded = false;
      if (sessionStorage.getItem(`vagent:${SITE}:bar`) && this.allows("compact")) {
        this.ui.panel.hidden = false;
        this.minimised = this.phoneStandard;
      }
    }
    let cached = null;
    try { cached = JSON.parse(localStorage.getItem(`vagent:${SITE}:theme`)); } catch { /* none yet */ }
    this.dataset.side = this.placement.side(cached?.side);
    if (cached) this.applyTheme(cached);
    // The widget keeps off the page's important controls: measured on load, after each page
    // change (the store's kitra:listing fires once a listing is drawn) and on resize.
    const replan = (this.replan = (urgent = false) => {
      clearTimeout(this.autoTimer);
      this.autoTimer = setTimeout(() => this.autoPlace(urgent === true), 250);
    });
    for (const type of ["load", "kitra:listing", "popstate", "hashchange", "resize"]) addEventListener(type, replan);
    this.ui.input.addEventListener("input", () => { this.typedAt = Date.now(); });
    replan();
    this.ui.mic.addEventListener("click", () => this.toggleVoice());
    this.ui.form.addEventListener("submit", (e) => { e.preventDefault(); this.submit(); });
    // Typed text takes its own direction; the empty field (its placeholder) the widget's.
    const direction = () => { this.ui.input.dir = this.ui.input.value ? "auto" : ""; };
    this.ui.input.addEventListener("input", direction);
    this.ui.input.addEventListener("keydown", (e) => {
      if (e.key === "Enter" && !e.shiftKey) { e.preventDefault(); this.submit(); }
    });
    // The browser knows first: offline at once; back online, one recovery cycle.
    addEventListener("offline", () => this.connectionDown(new Failure("offline"), false));
    addEventListener("online", () => { if (this.status.get("connection") !== "ready") this.connect(true); });
    // Back to the tab (or the laptop woke up): look once if something was wrong.
    document.addEventListener("visibilitychange", () => {
      if (document.visibilityState === "visible" && this.status.get("connection") !== "ready") this.connect(true);
    });
    this.applyLanguage();
    for (const item of this.savedLog()) {
      // The welcome is drawn in the current language, never as it was saved.
      if (item.role === "welcome") this.welcomeCard(false, this.greetingText(), false);
      else this.addBubble(item.role, item.text, false);
    }
    // Sent but never answered before a refresh: shown again, ready to send.
    for (const m of this.outbox.all()) {
      const user = this.addBubble("user", m.text, false);
      user.classList.add("unsent");
      this.note(user, this.t.conn.notSent, "", () => this.submit(m.text, { user, outboxId: m.id }), this.t.conn.retry);
    }
  }

  /** An element centred on the orb, empty by default: a face (an animated avatar) can be
   * mounted in it. While it holds anything, the orb draws no microphone icon under it. */
  get faceSlot() {
    return this.ui.face;
  }

  /** The composer: while voice is on it is open only if the voice link takes typed words;
   * otherwise it says to stop voice first. */
  paintComposer() {
    const voice = !!this.voice?.active;
    const typed = voice && this.voice.typed === true;
    this.ui.input.placeholder = !voice ? this.t.placeholder : typed ? this.t.voice.typed : this.t.voice.typing;
    this.ui.send.disabled = voice ? !typed : !!this.busy;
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
    this.shadowRoot.querySelector(".pill-type").setAttribute("aria-label", this.t.typeHere);
    this.shadowRoot.querySelector(".pill-send").setAttribute("aria-label", this.t.send);
    this.ui.pillInput.placeholder = this.t.typeHere;
    this.ui.pillInput.setAttribute("aria-label", this.t.typeHere);
    this.paintForget(false);
    this.paintLanguages();
    this.ui.minimise.setAttribute("aria-label", this.t.minimise);
    this.ui.pillOpen.setAttribute("aria-label", this.t.restore);
    this.ui.jump.querySelector("span").textContent = this.t.latest;
    if (this.ui.mic.dataset.beta) this.ui.mic.dataset.beta = this.t.voice.beta;
    this.paintExpand();
    this.ui.minimise.setAttribute("aria-label", this.t.minimise);
    this.ui.header.title = this.placement.movable ? this.t.move : "";
    this.ui.handle.title = this.t.resize;
    this.ui.alertRetry.textContent = this.t.voice.retry;
    this.ui.send.setAttribute("aria-label", this.t.send);
    this.ui.mic.setAttribute("aria-label", this.voice?.active ? this.t.voice.stop : this.t.voice.start);
    this.paintComposer();
    this.shadowRoot.querySelector(".greeting-text").textContent = this.greetingText("nudge");
    this.shadowRoot.querySelector(".greeting-close").setAttribute("aria-label", this.t.close);
    this.ui.panel.setAttribute("aria-label", this.t.title);
    this.ui.notice.hidden = this.noticeDays === null;
    this.ui.notice.textContent = this.noticeDays === null ? "" : this.t.notice(this.noticeDays);
    const voiceState = this.voice?.active && this.t.voice[this.dataset.voice];
    if (voiceState) this.setStatus(voiceState, this.dataset.voice === "listening" ? "idle" : "busy");
    else if (!this.busy) this.setStatus(this.t.ready);
    if (this.offerChip) {
      this.offerChip.chip.setAttribute("aria-label", this.t.add);
      this.offerChip.yes.textContent = this.t.add;
      this.offerChip.no.textContent = this.t.notNow;
    }
    this.relanguageWelcome();
    this.refresh();
  }

  /** On a phone the button is an icon; armed (a second press deletes) it shows its words there
   * too, so the visitor sees what the next press does. */
  paintForget(armed) {
    const p = this.t.privacy, box = this.ui.privacy;
    if (box) {
      box.querySelector("strong").textContent = p.title;
      box.querySelector("p").textContent = p.body;
      box.querySelector(".keep").textContent = p.keep;
      box.querySelector(".delete").textContent = p.del;
    }
    const text = armed ? this.t.forgetSure : this.t.forget;
    this.ui.forget.querySelector(".forget-text").textContent = text;
    this.ui.forget.setAttribute("aria-label", text);
    this.ui.forget.classList.toggle("armed", armed);
  }

  /** The two-way switch: the current language is pressed. */
  paintLanguages() {
    for (const button of this.ui.langs.children) {
      button.setAttribute("aria-pressed", String(button.dataset.lang === this.lang));
    }
    this.ui.langs.setAttribute("aria-label", this.t.switchLang);
  }

  toggle(open) {
    // Closing with voice on is ambient; where the site does not list it, the compact bar
    // keeps voice in sight, else voice ends with the panel.
    if (!open && this.voice?.active && !this.allows("ambient")) {
      if (this.allows("compact") && !this.ui.panel.hidden) return this.minimise(true);
      this.endVoice();
    }
    // Closing while voice is on keeps the conversation going (ambient): the launcher stays,
    // lit, with mute and end beside it.
    // Opening while the agent is unreachable starts one recovery cycle.
    if (open && ["unavailable", "offline"].includes(this.status.get("connection"))) this.connect(true);
    // The application socket lives while the widget is in use: opened with the panel,
    // closed a quiet minute after it closes (no socket for visitors who never open it).
    clearTimeout(this.socketTimer);
    if (open && this.status.get("connection") === "ready") this.api.socket.connect();
    if (!open) this.socketTimer = setTimeout(() => this.api.socket.close(), 60000);
    // The visitor closed the assistant: its checkout goes with it (what was typed is
    // kept; it reopens at the items), unless the order is being placed.
    if (!open) void this.overlays?.close("checkout", "widget closed");
    // A phone opens at the compact bar again, never straight into the full-screen assistant.
    if (!open && PHONE.matches && this.expanded) {
      this.expanded = false;
      sessionStorage.setItem(`vagent:${SITE}:expanded`, "");
      this.paintExpand();
    }
    this.minimised = open && this.phoneStandard;
    this.ui.panel.hidden = !open;
    // The launcher stays where it is (the panel opens above it) and closes it again; a phone's
    // sheet covers it instead (widget.css).
    this.ui.launcher.setAttribute("aria-expanded", String(open));
    if (open) this.hideGreeting();
    if (open) this.greetOnOpen();
    if (open) this.launcherFace?.stop();
    else this.launcherFace?.start();
    this.refresh();
    if (open && this.view() === "compact") this.ui.pillOpen.focus();
    else if (open) (this.ui.talk.hidden ? this.ui.input : this.ui.talk).focus();
    else this.ui.launcher.focus();
  }

  /** On a phone, a site without the expanded view: its standard view is what fills the screen. */
  get phoneStandard() {
    return PHONE.matches && this.allows("compact") && !this.allows("expanded");
  }

  /** Typing in the phone's bar, without leaving the shop's page; the reply shows over the bar. */
  typeInBar(on) {
    this.typing = on;
    this.refresh();
    (on ? this.ui.pillInput : this.ui.pillOpen).focus();
  }

  /** One step down from the phone's bar: the typing field goes first, then the bar. */
  foldBar() {
    if (this.typing) return this.typeInBar(false);
    if (!this.talkingInCheckout()) return this.toggle(false);
    this.checkoutBar = false; // back to the circle: closing the assistant would close the checkout
    this.refresh();
  }

  /** The latest reply over the bar while the visitor types there (a voice reply is heard). */
  paintBarReply() {
    const last = this.typing ? this.ui.log.lastElementChild?.closest(".msg.assistant") ??
      [...this.ui.log.querySelectorAll(".msg.assistant")].at(-1) : null;
    const text = last?.textContent.trim() || "";
    this.ui.pillReply.hidden = !text;
    if (this.ui.pillReply.textContent !== text) this.ui.pillReply.textContent = text;
  }

  /** A phone's Back closes what fills the screen instead of leaving the shop's page: one
   * history entry, at the same address, stands while something does. Closed another way, the
   * entry goes too, a moment later: a page opened meanwhile has its own entry and stays. */
  holdBack(view = this.view()) {
    const ours = PHONE.matches &&
      (view === "expanded" || view === "standard" || !!this.checkout?.open || !!this.effects?.comparison?.open);
    this.holdPage(ours);
    if (!PHONE.matches) return;
    const full = ours || !!this.page?.quick_view; // the shop's own product view covers a phone too
    clearTimeout(this.backTimer);
    if (full && !history.state?.vagentFull) {
      // Going back to the entry under ours must not put the page where it was when we opened.
      this.scrollMode ??= history.scrollRestoration;
      history.scrollRestoration = "manual";
      history.pushState({ ...history.state, vagentFull: true }, "");
      this.backAt = location.href;
    } else if (!full && history.state?.vagentFull && this.backAt === location.href) {
      this.backTimer = setTimeout(() => { if (history.state?.vagentFull && this.backAt === location.href) history.back(); }, 400);
    }
  }

  /** While the widget fills a phone's screen the shop's page keeps its place: a swipe on the
   * talk's end or on the composer would scroll it unseen. The agent can still move it. */
  holdPage(on) {
    const root = document.documentElement.style;
    if (on === (this.pageHeld !== undefined)) return;
    if (on) {
      this.pageHeld = [root.getPropertyValue("overflow"), root.getPropertyPriority("overflow")];
      root.setProperty("overflow", "hidden", "important");
    } else {
      root.setProperty("overflow", ...this.pageHeld);
      this.pageHeld = undefined;
    }
  }

  wentBack() {
    if (this.scrollMode && !history.state?.vagentFull) {
      history.scrollRestoration = this.scrollMode; // the shop's own way again
      this.scrollMode = undefined;
    }
    // A link inside the page also reports here: only the same address is our own entry's.
    if (!PHONE.matches || history.state?.vagentFull || this.backAt !== location.href) return;
    if (this.page?.quick_view) void this.overlays.close("quick_view", "back").then(() => this.refresh());
    else if (this.effects.comparison.open) this.effects.comparison.suspend(false);
    else if (this.checkout.open && this.checkout.stepBack()) { /* one step at a time */ }
    else if (this.checkout.open) void this.overlays.close("checkout", "back");
    else if (["expanded", "standard"].includes(this.view())) this.fillScreen(false);
    else return;
    this.refresh(); // whatever still fills the screen holds the next Back
  }

  /** A phone: from the bar to the full-screen assistant, and back. */
  fillScreen(on) {
    if (this.phoneStandard) this.minimise(!on);
    else this.expand(on);
  }

  /** Out of the way without ending anything: the pill shows the state and reopens the panel. */
  minimise(on) {
    if ((this.ui.panel.hidden && !this.minimised) || (on && !this.allows("compact"))) return;
    this.minimised = on;
    // Restored by the visitor over the shop's preview: the panel stays up (to type about it).
    this.overPreview = !on && !!this.page?.quick_view;
    this.refresh();
    if (on) this.ui.pillOpen.focus();
    else this.ui.input.focus();
  }

  // ---- page state ----------------------------------------------------------------------

  /** The ع / EN switch: the single source of truth for the widget's words and the agent's
   * replies (typed and spoken); it is kept for this visitor. During voice the server hears
   * it like a page change (no reply is asked for). `chosen` false: the site's default. */
  switchLanguage(lang, chosen = true) {
    if (lang === this.lang) return;
    this.lang = lang;
    if (chosen) localStorage.setItem(this.langKey, this.lang);
    this.lastPage = null; // the server learns the choice with the next message
    this.applyLanguage();
    if (this.voice?.active && this.page) this.voice.pageMoved({ ...this.pageState(), rev: Date.now() });
  }

  pageChanged(page) {
    const before = this.page;
    this.page = page;
    // The visitor's own move (not the agent's listing, nor its reveal of a later page): what
    // was being pointed at no longer applies.
    if (before && before.route !== page.route && !this.voicePageMoves && !this.effects.revealing) {
      this.highlightCues?.cancel("the visitor moved the page");
      if (!this.busy) this.dismissOverlays(); // they went on by themselves: nothing stays over the page
    }
    this.effects.pageMoved(page.route);
    // The shop's cart changed (its own page, a card's Add): an open checkout reads it again.
    if (before && before.cart_count !== page.cart_count) void this.checkout?.sync();
    if (!!before?.quick_view !== !!page.quick_view) {
      this.overPreview = false;
      this.refresh();
    }
    const step = before && describeChange(before, page);
    if (step && this.recent.at(-1) !== step) this.recent = [...this.recent, step].slice(-6);
    // During voice, the conversation follows the page: later spoken turns plan against it.
    if (this.voice?.active) {
      this.voice.pageMoved({ ...this.pageState(), rev: Date.now() });
      this.lastPage = null; // the server now holds this one: the next typed turn sends its own
    }
  }

  /** The widget's mode changed during voice: the server hears it with a page update once
   * the visitor stops switching (no reply is asked for; the server tells the model later). */
  viewMoved() {
    clearTimeout(this.viewTimer);
    this.viewTimer = setTimeout(() => {
      if (!this.voice?.active || !this.page) return; // no host page: nothing to update
      this.voice.pageMoved({ ...this.pageState(), rev: Date.now() });
      this.lastPage = null;
    }, 400);
  }

  /** The page as the server reads it. The language field carries the visitor's choice. */
  pageState() {
    // Which of the listed products are in the viewport now (the widget's live index).
    const index = this.effects.products();
    const visible = this.page?.visible?.map((item) => (index.get(item.id)?.inView ? { ...item, in_view: true } : item));
    return { ...this.page, ...(visible && { visible }), lang: this.lang, highlighted: this.effects.highlighted.slice(0, 8), recent: this.recent,
             widget: this.view(), // what the widget itself shows: the agent points only at that
             presentation_mode: this.view(), // Expanded = the workspace covers the page
             ...(this.view() === "expanded" && { workspace_cards: this.workspace.shownCards() }),
             ...(this.effects.comparison?.context && { comparison: this.effects.comparison.context }),
             ...(this.host?.capabilities && { capabilities: this.host.capabilities }), // what its listing can do
             ...(this.api.pageCheckout && this.checkout && { checkout: this.checkout.state() }) };
  }

  async pageToSend() {
    if (!this.host) return null;
    try { this.page = await this.host.getPage(); } catch { return null; }
    const page = this.pageState();
    const json = JSON.stringify(page);
    if (json === this.lastPage) return null; // unchanged: the server still has it
    this.lastPage = json;
    // When it was read: the server keeps the newest page it was sent, whatever arrives late.
    return { ...page, rev: Date.now() };
  }

  // ---- a turn ----------------------------------------------------------------------------

  /** Send a message. `again` re-sends one that failed: its own bubble (`user`) and, when the
   * reply broke off, the bubble to replace (`reply`), so a retry never adds a duplicate. */
  async submit(retryText, again = {}) {
    const text = (retryText ?? this.ui.input.value).trim();
    if (!text) return;
    if (this.voice?.active) {
      // Voice on: the words join the live conversation (when the link takes them), never a
      // second turn beside it.
      if (this.voice.type?.(text)) {
        if (retryText === undefined) { this.ui.input.value = ""; this.ui.input.dir = ""; }
        this.follow();
      }
      return;
    }
    if (this.busy) return;
    this.follow(); // sending is coming back to the conversation's end
    let user = again.user;
    if (!user) {
      this.ui.input.value = ""; this.ui.input.dir = "";
      user = this.addBubble("user", text, false);
    }
    // Kept until the reply is complete: a refresh or a lost connection does not lose it.
    const outboxId = again.outboxId || this.outbox.add(text);
    user.classList.remove("unsent");
    this.busy = true;
    this.voiceProblem = null; // they typed instead: the row has done its job
    this.ui.send.disabled = true;
    // A highlight still running stops; the products it showed stay marked until this turn's
    // first highlight, or its end when it no longer talks about them (movedOn).
    this.effects.keep();
    const startedAt = performance.now();
    const reply = again.reply || this.addBubble("assistant", "", false);
    reply.textContent = "";
    reply.classList.remove("interrupted");
    reply.classList.add("streaming");
    // Each send has its own identity: events of an older, abandoned stream are ignored.
    const attempt = (this.attempt = {});
    this.turnAbort?.abort();
    const abort = (this.turnAbort = new AbortController());
    this.status.set({ conversation: "preparing", turnId: null, traceId: null, turn: "sending" });
    this.refresh();

    let replyText = "";
    let turn = null;
    let accepted = false;
    const reveal = new Reveal(reply, { lang: this.lang, onPaint: () => this.scrollLog() });
    const quickCue = textQuickCues(reveal);
    let chain = Promise.resolve(); // page commands run one after another, in order
    let hurry; // the model waits for an action's outcome: nothing holds for the reply's words
    const awaited = new Promise((resolve) => { hurry = resolve; });
    const acks = [];
    const presentations = [];
    let streamFailure = null; // the server's own error event

    const onEvent = (event) => {
      if (this.attempt !== attempt) return; // a newer send owns the screen
      switch (event.type) {
        case "turn_started":
          turn = event.turn_id;
          this.turnId = turn;
          reply.dataset.turn = turn; // one bubble per turn
          sessionStorage.setItem(this.sessionKey, event.session_id);
          this.status.set({ conversation: "thinking", turnId: turn, sessionId: event.session_id, turn: "started" });
          break;
        case "tool_started":
          this.setStatus(this.t.tools[event.name] || this.t.thinking, "busy");
          break;
        case "tool_finished":
          this.setStatus(this.t.thinking, "busy");
          break;
        case "ui_commands":
          if (event.confirm) hurry();
          event.commands.forEach((command, i) => {
            const received = performance.now();
            const ticket = this.effects.ticket(command); // the page as it is now, before the wait
            this.effects.note(turn, command);
            chain = chain.then(async () => {
              // Text first: wait for the reply's first words, but never long.
              if (!event.confirm) await Promise.race([reveal.started, awaited, new Promise((r) => setTimeout(r, 1500))]);
              // A highlight follows the reply's visible words (textPacing).
              const pacing = (c) => textPacing(reveal, c.products);
              const outcome = turn === this.turnId
                ? await this.effects.run(command, { turn, seq: event.seq + i, ticket, pacing, ...(!event.confirm && { quickCue, comparisonCue: quickCue }) })
                : { status: "stale" };
              this.feedback(command, outcome);
              const { settled, ...facts } = outcome;
              const ack = { seq: event.seq + i, type: String(command.type).slice(0, 40), ...(["host", "workspace"].includes(command.surface) && { surface: command.surface }), ...facts,
                            ms: Math.round(performance.now() - received) };
              // Told at once: the reply is written from what the page really did.
              if (event.confirm) void this.api.ack(turn, sessionStorage.getItem(this.sessionKey), [cleanAck(ack)]);
              else acks.push(ack);
              if (settled && acks.length <= 20) {
                presentations.push(settled.catch(() => ({ status: "failed", detail: "presentation failed" })).then((result) => {
                  const update = { ...ack, ...result, ms: Math.round(performance.now() - received) };
                  if (reveal.completedAt !== null || reveal.stopped) return { ...update, final: true };
                  Object.assign(ack, update); // finished during generation: one ack suffices
                  return null;
                }));
              }
            });
          });
          break;
        case "assistant_text_delta":
          if (!replyText) this.status.set({ conversation: "streaming", turn: "streaming" });
          replyText += event.text;
          reveal.push(event.text);
          break;
        case "assistant_done":
          replyText = event.result.reply;
          recommended = event.result.ui?.findLast((c) => c.type === "highlight_products" && c.reason === "recommended")?.product_ids ?? [];
          reveal.finish(replyText);
          break;
        case "error":
          streamFailure = fromStreamError(event);
          break;
      }
    };

    let failure = null;
    let completed = false;
    let recommended = [];
    try {
      // Only what never reached the server is sent again by itself (offline, the agent
      // down, a busy answer with Retry-After). A reply that started is never replayed
      // automatically: its tools may have run.
      completed = await recover(async () => {
        if (this.attempt !== attempt) throw new Failure("cancelled");
        this.status.set({ conversation: "preparing", turn: "sending" });
        user.classList.add("sending");
        const page = await this.pageToSend();
        // The socket when it can be had quickly; SSE otherwise (and as the fallback).
        if (!this.api.socket.open && this.status.get("connection") === "ready") {
          await Promise.race([this.api.socket.connect(), new Promise((r) => setTimeout(r, 3000))]);
        }
        // A lost network is often silent (Wi-Fi off, no "offline" event): a request just
        // hangs. The watchdog probes the agent when an answer is late or a stream goes quiet,
        // and when the probe fails it ends this attempt at once as a connection failure.
        const one = new AbortController();
        abort.signal.addEventListener("abort", () => one.abort(abort.signal.reason), { once: true });
        const watch = this.watchdog(one);
        let done;
        try {
          done = await this.api.sendTurn({ id: outboxId, sessionId: sessionStorage.getItem(this.sessionKey), message: text, page }, (e) => { watch.saw(); onEvent(e); }, {
          signal: one.signal,
          onAccepted: (requestId) => {
            watch.saw();
            user.classList.remove("sending");
            accepted = true;
            this.status.ok();
            this.status.set({ traceId: requestId, turn: "accepted" });
            this.connectionUp();
          },
          });
        } finally {
          watch.stop();
          user.classList.remove("sending");
        }
        return done;
      }, {
        signal: abort.signal,
        onWait: ({ attempt: n, ms, failure: f }) => {
          if (this.attempt !== attempt) return;
          this.status.set({ error: f.kind, attempts: n });
          this.connectionDown(f, true);
          this.setStatus(f.kind === "limit" ? this.t.conn.busyWait : this.t.conn.reconnecting, "busy");
        },
      });
    } catch (error) {
      failure = fromError(error);
    }
    if (this.attempt !== attempt || failure?.kind === "cancelled") return; // replaced by a newer send

    // The conversation is unknown here (expired): start a new one and send once more.
    const lost = streamFailure?.kind === "session" ? streamFailure : null;
    if (lost && !again.newSession) {
      sessionStorage.removeItem(this.sessionKey);
      this.lastPage = null;
      reveal.cancel();
      this.busy = false;
      return this.submit(text, { user, reply, outboxId, newSession: true });
    }
    failure ??= streamFailure;
    if (!failure && !completed && accepted) failure = new Failure("stream", { code: "ended" });
    // A reply that broke off (or is still running elsewhere) may have finished on the server:
    // ask before showing it as cut off, and never send it again while it may run.
    if (accepted && (failure?.kind === "stream" || failure?.code === "turn_in_progress")) {
      const found = await this.reconcile(outboxId);
      if (this.attempt !== attempt) return;
      if (found?.state === "done" && found.result?.reply) {
        failure = null;
        completed = true;
        replyText = found.result.reply;
        turn = found.result.turn_id;
        this.status.set({ turnId: turn, turn: "recovered" });
        reveal.finish(replyText);
      }
    }

    if (failure) reveal.cancel();
    await Promise.race([reveal.done, new Promise((r) => setTimeout(r, 15000))]);
    reveal.flush();
    if (reveal.completedAt !== null && reveal.visibleAt !== null) {
      this.lastTiming = { turn, model_done_to_visible_ms: Math.round(reveal.visibleAt - reveal.completedAt) };
    }
    await chain;
    this.orderCards(user, recommended);
    // The streaming width was fixed (widget.css); settle to the reply's own size smoothly.
    const wide = reply.offsetWidth;
    reply.classList.remove("streaming");
    const fit = reply.offsetWidth;
    if (fit < wide && reply.isConnected) {
      reply.animate?.([{ width: `${wide}px` }, { width: `${fit}px` }], { duration: 180, easing: "ease-out" });
    }

    if (!failure && replyText) {
      this.outbox.remove(outboxId);
      this.saveLog("user", text);
      this.saveLog("assistant", replyText);
      if (this.attempt === attempt) this.movedOn(turn, startedAt, replyText, text);
      this.status.set({ conversation: "completed", turn: "completed", error: null });
      this.setStatus(this.t.ready);
    } else {
      failure ??= new Failure("model", { retry: true, code: "empty_reply" });
      this.lastPage = null; // the server may not have the page: send it again next time
      this.turnFailed({ failure, text, user, reply, outboxId, accepted, partial: !!replyText });
    }
    if (turn) {
      const session = sessionStorage.getItem(this.sessionKey);
      const initial = this.api.ack(turn, session, acks.map(cleanAck));
      for (const presentation of presentations) {
        // Keep the original turn/session even if a newer turn interrupts this presentation.
        Promise.all([initial, presentation]).then(([, ack]) => {
          if (ack) return this.api.ack(turn, session, [cleanAck(ack)]);
        }).catch(() => {}); // best-effort measurement, never blocks the reply
      }
    }
    this.busy = false;
    this.ui.send.disabled = false;
    this.refresh();
    this.effects.leave(); // last: the reply is saved, so it is there on the next page
  }

  /** Ask the server what became of a message: wait while it is still running (up to ~8 s).
   * null when it could not be asked. */
  async reconcile(id) {
    for (let i = 0; i < 8; i++) {
      const found = await this.api.clientTurn(id);
      if (!found || found.state !== "running") return found;
      await new Promise((r) => setTimeout(r, 1000));
    }
    return { state: "running" };
  }

  /** Probe the agent when nothing has come for a while: 4 s before the answer starts,
   * 8 s between stream events. A failed probe aborts the attempt with that failure (a
   * "stream" failure once the reply has started) and marks the connection down at once. */
  watchdog(controller) {
    let last = performance.now();
    let started = false;
    let probing = false;
    const timer = setInterval(async () => {
      const quiet = performance.now() - last;
      if (probing || quiet < (started ? 8000 : 4000)) return;
      probing = true;
      try {
        await this.api.ping(3000);
        last = performance.now(); // the agent answers: the model is just slow
      } catch (error) {
        const lost = fromError(error);
        controller.abort(started ? new Failure("stream", { code: lost.kind }) : lost);
        // The connection gets its own recovery cycle, so its mark always ends as ready or
        // unavailable, whatever happens to this message.
        this.connect(true);
      } finally {
        probing = false;
      }
    }, 1000);
    return {
      saw: () => { last = performance.now(); started = true; },
      stop: () => clearInterval(timer),
    };
  }

  /** Show a failed send where it happened, with the one action that fits:
   * never reached the server → the message is marked "not sent" with Try again;
   * broke off or the model failed → what arrived stays, marked, with Regenerate (the
   * server stores no unfinished turn, so the new reply replaces this one, not a duplicate);
   * refused for good (the day's cap, a refused request) → said once, no button. */
  turnFailed({ failure, text, user, reply, outboxId, accepted, partial }) {
    const c = this.t.conn;
    const conversation = accepted ? (failure.kind === "stream" ? "interrupted" : "failed") : "failed";
    this.status.set({ conversation, error: failure.code ? `${failure.kind}:${failure.code}` : failure.kind,
                      turn: accepted ? (failure.kind === "stream" ? "interrupted" : "failed") : "not_sent" });
    const message = {
      offline: c.offline, backend: c.unavailable, timeout: c.timeout, auth: c.unavailable, session: c.unavailable,
      limit: this.t.limited.busy, quota: this.t.limited.demo_resting, model: c.modelFailed, stream: c.interrupted,
      invalid: c.refused,
    }[failure.kind] || this.t.failed;
    // A reply bubble is reused only when it is still shown (it had words); a removed one is not.
    const resend = () => this.submit(text, accepted && partial ? { user, reply, outboxId } : { user, outboxId });
    if (!accepted) {
      reply.remove();
      user.classList.add("unsent");
      // When the row at the top already says the agent is unreachable, the note only marks the message.
      const said = ["offline", "backend", "timeout", "auth"].includes(failure.kind);
      this.note(user, failure.kind === "quota" || failure.kind === "invalid" ? null : c.notSent, said ? "" : message,
                failure.kind === "quota" || failure.kind === "invalid" ? null : resend, c.retry);
      if (["offline", "backend", "timeout", "auth"].includes(failure.kind)) this.connectionDown(failure, false);
    } else {
      if (!partial) reply.remove();
      else reply.classList.add("interrupted");
      if (this.status.get("connection") !== "ready") this.connect(true);
      const anchor = partial ? reply : user;
      this.note(anchor, null, message, failure.kind === "quota" || failure.kind === "invalid" ? null : resend,
                partial ? c.regenerate : c.retry, partial ? reply : null);
    }
    this.setStatus(message, "error");
  }

  /** A small line under a bubble: what happened, and its action. Removed when acted on. */
  note(after, label, message, action, actionText, replaced = null) {
    after.nextElementSibling?.classList.contains("note") && after.nextElementSibling.remove();
    const item = document.createElement("li");
    item.className = "msg note";
    item.setAttribute("role", "status");
    const text = document.createElement("span");
    text.textContent = [label, message].filter(Boolean).join(" · ");
    item.append(text);
    if (action) {
      const button = document.createElement("button");
      button.type = "button";
      button.innerHTML = `${RETRY_ICON}<span></span>`;
      button.querySelector("span").textContent = actionText;
      button.addEventListener("click", () => { item.remove(); action(); });
      item.append(button);
    }
    after.after(item);
    this.scrollLog();
    return item;
  }

  // ---- connection ------------------------------------------------------------------------

  /** Get ready: a visitor token (which proves the agent answers). Up to three more tries
   * with backoff, then "unavailable" and a Try again; one cycle at a time. */
  connect(manual = false) {
    if (this.connecting) return this.connecting;
    const s = this.status;
    if (s.get("connection") === "ready" && !manual) return Promise.resolve(true);
    const since = performance.now();
    const first = s.get("readyMs") === null;
    s.set({ connection: first ? "connecting" : "reconnecting", attempts: 0 });
    this.connecting = recover(async () => {
      if (this.api.token) await this.api.ping(4000); else await this.api.visitorToken();
    }, {
      onWait: ({ attempt, failure }) => s.set({
        connection: failure.kind === "offline" ? "offline" : "reconnecting", attempts: attempt, error: failure.kind }),
    }).then(() => {
      if (first) s.set({ readyMs: Math.round(performance.now() - s.get("startedAt")) });
      else s.set({ recoveryMs: Math.round(performance.now() - since) });
      this.connectionUp();
      return true;
    }, (failure) => {
      this.connectionDown(failure, false);
      return false;
    }).finally(() => { this.connecting = null; });
    return this.connecting;
  }

  /** Something answered: ready, and the first time, show what the site offers. */
  connectionUp() {
    const s = this.status;
    if (s.get("connection") !== "ready" && this.problemSince) {
      s.set({ recoveryMs: Math.round(performance.now() - this.problemSince) });
    }
    this.problemSince = null;
    this.rechecks = 0;
    clearTimeout(this.recheckTimer);
    s.set({ connection: "ready", auth: this.api.token ? "ok" : "none", error: null });
    s.ok();
    if (!this.offered) {
      this.offered = true;
      this.armGreeting();
      this.ui.mic.hidden = !this.api.voice;
      this.paintModes();
      if (this.api.voiceBeta) this.ui.mic.dataset.beta = this.t.voice.beta; // a visible label
    }
    this.refresh();
  }

  /** While unreachable with the panel open, look again now and then (every 15 s, at most
   * 8 times): a network that comes back quietly is noticed without a click. */
  recheckLater() {
    clearTimeout(this.recheckTimer);
    this.rechecks = (this.rechecks || 0) + 1;
    if (this.rechecks > 8) return;
    this.recheckTimer = setTimeout(() => {
      const open = !this.ui.panel.hidden || this.minimised;
      if (open && ["unavailable", "offline"].includes(this.status.get("connection"))) this.connect(true);
    }, 15000);
  }

  /** Nothing answered. `trying`: an automatic retry is under way. */
  connectionDown(failure, trying) {
    this.problemSince ??= performance.now();
    const offline = failure.kind === "offline" || navigator.onLine === false;
    const permanent = failure.kind === "invalid" || failure.kind === "quota";
    this.status.set({
      connection: offline ? "offline" : trying ? "reconnecting" : "unavailable",
      auth: failure.kind === "auth" ? "refused" : this.status.get("auth"),
      error: failure.code ? `${failure.kind}:${failure.code}` : failure.kind,
      permanent,
    });
    if (!trying && !permanent) this.recheckLater();
    this.refresh();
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
    if (this.voice.active) return this.endVoice();
    if (this.busy) return;
    this.voiceProblem = null;
    this.effects.clear();
    const page = await this.pageToSend();
    const shopCart = await this.api.shopCart();
    await this.voice.start({ sessionId: sessionStorage.getItem(this.sessionKey), page, shopCart });
  }

  /** The visitor ends voice: page commands still queued from it do not run any more. */
  endVoice() {
    this.effects.cancel();
    this.voice.stop();
  }

  /** What the voice connection tells the widget. Transcript bubbles fill as words arrive;
   * a turn's bubbles are saved to the log when the turn is done. */
  voiceEvents() {
    let heard = null;
    let said = null;
    let greetingTurn = false; // the server said the next spoken turn is the greeting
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
    let navigation = Promise.resolve();
    let cueCommands = Promise.resolve();
    const timedWords = new Map();
    let words = Promise.resolve(); // the reply's words, each shown when its turn is heard
    const began = new Map(); // agent turn -> when the widget first heard of it (movedOn)
    const begin = (turn) => {
      if (turn == null || began.has(turn)) return;
      began.set(turn, performance.now());
      if (began.size > 20) began.delete(began.keys().next().value);
    };
    const bubble = (role, current, text) => {
      const item = current ?? this.addBubble(role, "", false);
      item.textContent += text;
      this.scrollLog();
      return item;
    };
    // Told to the live call too: quick view runs after the reply is heard, so the reply already
    // said it was shown. Only what the visitor asked for (refusedAsk): told of a dropped
    // highlight, the model broke off a good answer to apologise.
    const refused = (msg, acks) => {
      const failed = acks.filter((a) => refusedAsk(msg.commands[a.seq - msg.seq], a)).map(cleanAck);
      if (failed.length) this.voice?.send({ type: "ui_failed", acks: failed });
    };
    const timedUI = (msg) => {
      const turn = msg.turn_id;
      begin(turn);
      if (turn === this.voice.latestReply) this.turnId = turn;
      const jobs = msg.commands.map((command, i) => {
        const received = performance.now();
        const ticket = this.effects.ticket(command);
        this.effects.note(turn, command);
        const seq = msg.seq + i;
        const quick = QUICK_VIEW.has(command.type) || COMPARISON.has(command.type);
        const spa = command.type === "show_products" || command.type === "navigate" || command.type === "open_product_page";
        const category = !!(command.search?.category || command.page === "category" || command.category);
        const paced = PACED.has(command.type);
        const previousNav = navigation;
        const run = async () => {
          let sound;
          if (spa || paced || quick && !command.type.startsWith("close_")) sound = await this.voice?.whenHeard(turn);
          if (paced || quick) await previousNav;
          const current = () => turn === this.turnId && turn === this.voice?.latestReply;
          const expired = () => {
            if (!current()) return "newer turn";
            if ((spa || paced || quick && !command.type.startsWith("close_")) &&
                (sound === "timeout" || this.voice.replies.get(turn)?.drained)) return "playback ended";
            if (paced && sound === "ended") return "no reply audio";
            return null;
          };
          const browse = () => this.highlightCues.reply?.browse || this.highlightCues.reply?.category;
          const where = {
            turn, seq, ticket, timed: true, expired,
            category: browse,
            validSection: () => !expired() && !browse() && !this.highlightCues.reply?.cancelled,
            stage: (candidate) => this.highlightCues.stageHighlight(turn, candidate),
            quickCue: (candidate, valid) => this.highlightCues.quickCue(turn, candidate, valid),
            comparisonCue: (cue, valid) => this.highlightCues.quickCue(turn, cue, valid),
          };
          if (spa) this.voicePageMoves = (this.voicePageMoves || 0) + 1;
          let outcome;
          try {
            outcome = await this.effects.run(command, where);
            if (spa && !quick && ["done", "partial"].includes(outcome.status) && current()) this.highlightCues.stage(turn, command, category);
          } finally {
            if (spa) this.voicePageMoves -= 1;
          }
          this.feedback(command, outcome);
          return outcome;
        };
        const job = (quick || paced ? cueCommands : spa ? navigation : chain).then(run);
        if (quick || paced) cueCommands = job.catch(() => {});
        else if (spa) navigation = job.catch(() => {});
        else chain = job.catch(() => {});
        return job.then(async (outcome) => ({
          seq, type: String(command.type).slice(0, 40), ...(["host", "workspace"].includes(command.surface) && { surface: command.surface }), ...(await (outcome.confirmation || outcome)),
          ms: Math.round(performance.now() - received),
        }));
      });
      Promise.all(jobs).then((acks) => {
        refused(msg, acks);
        return this.api.ack(turn, sessionStorage.getItem(this.sessionKey), acks.map(cleanAck));
      }).catch(() => {});
    };
    return {
      state: (state, info = {}) => {
        this.toggleAttribute("data-muted", !!info.muted);
        if (state !== "off") this.hideGreeting(); // the conversation is under way
        if (state === "reconnecting") {
          this.highlightCues?.cancel();
          words = words.then(finish);
        }
        this.ui.mic.setAttribute("aria-pressed", String(state !== "off"));
        this.ui.mic.setAttribute("aria-label", state === "off" ? this.t.voice.start : this.t.voice.stop);
        this.dataset.voice = state;
        if (state !== "listening") delete this.dataset.thinking;
        this.paintComposer();
        this.paintLanguages();
        this.paintModes();
        this.host?.keepVoice?.(state !== "off"); // the visitor's clicks stay in the tab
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
        if (this.voice?.replies.get(this.voice.latestReply)?.drained) this.highlightCues?.cancel("new visitor turn");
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
      level: () => {}, // --va-level follows the active speaker instead (speakerTimer)
      greeting: () => { greetingTurn = true; },
      // The reply's words appear once the visitor hears that reply start (voice.whenHeard),
      // never ahead of its audio; in order, and before the turn is saved. Words of a turn cut
      // before its audio began still show: they are what the model said and is stored.
      replyStart: (turn) => {
        begin(turn);
        this.turnId = turn;
        this.highlightCues ??= new HighlightCues(this.effects);
        this.highlightCues.buffering = () => !!this.voice?.buffering; // visual advance pauses
        this.highlightCues.begin(turn);
      },
      anchored: (turn, text, anchor) => this.highlightCues.transcript(turn, text, anchor),
      anchoredEnd: (turn, received) => this.highlightCues.ended(turn, received),
      playback: (turn, played, drained, final) =>
        this.highlightCues.playback(turn, played, drained, final, this.voice.outputRate || 24000),
      replyFinished: (turn) => {
        const item = timedWords.get(turn);
        if (item?.textContent) this.saveLog("assistant", item.textContent);
        timedWords.delete(turn);
        if (greetingTurn) { greetingTurn = false; this.welcomeCard(false); }
      },
      said: (text, turn, timed, caption = true) => {
        begin(turn);
        // The spoken greeting is the welcome card's: it plays, its words are not repeated.
        if (greetingTurn) { this.welcomeCard(true, null, true); return; }
        if (timed) {
          const item = bubble("assistant", timedWords.get(turn), text);
          timedWords.set(turn, item);
          if (caption) this.stageCaption("assistant", item.textContent);
          return;
        }
        words = words.then(() => this.voice?.whenHeard(turn)).then(() => {
          // A new turn's words never join the last reply's bubble (its turn_done may come later).
          if (said && turn && said.dataset.turn && said.dataset.turn !== turn) {
            if (said.textContent) this.saveLog("assistant", said.textContent);
            said = null;
          }
          said = bubble("assistant", said, text);
          if (turn) said.dataset.turn = turn;
          this.stageCaption("assistant", said.textContent);
        });
      },
      tool: (msg) => { if (msg.status === "started") this.setStatus(this.t.tools[msg.name] || this.t.thinking, "busy"); },
      ui: (msg) => {
        begin(msg.turn_id);
        if (this.voice?.timedReplies) return timedUI(msg);
        this.turnId = msg.turn_id;
        const acks = [];
        msg.commands.forEach((command, i) => {
          const received = performance.now();
          const ticket = this.effects.ticket(command);
          this.effects.note(msg.turn_id, command);
          chain = chain.then(async () => {
            const where = { turn: msg.turn_id, seq: msg.seq + i, ticket };
            // A highlight points at what is being said: it waits until this reply is heard.
            // Page changes (results, navigation) run at once: the reply speaks about them.
            if (PACED.has(command.type) || (QUICK_VIEW.has(command.type) || COMPARISON.has(command.type)) && !command.type.startsWith("close_")) {
              await this.voice?.whenHeard(msg.turn_id);
            }
            // A newer turn (spoken or typed) owns the page now.
            const outcome = msg.turn_id === this.turnId ? await this.effects.run(command, where) : { status: "stale" };
            this.feedback(command, outcome);
            acks.push({ seq: where.seq, type: String(command.type).slice(0, 40), ...(["host", "workspace"].includes(command.surface) && { surface: command.surface }), ...outcome,
                        ms: Math.round(performance.now() - received) });
          });
        });
        // Delivery is not execution: the server learns what the page actually did.
        chain = chain.then(() => {
          refused(msg, acks);
          return this.api.ack(msg.turn_id, sessionStorage.getItem(this.sessionKey), acks.map(cleanAck));
        }).catch(() => {});
      },
      interrupted: (msg) => {
        this.effects.dropTurn(msg?.turn_id);
        this.highlightCues?.cancel("interrupted");
        const item = timedWords.get(msg?.turn_id);
        if (item) item.textContent += " …";
        words = words.then(() => { if (said) said.textContent += " …"; });
        // A short visible beat: the visitor sees the agent stopped for them.
        clearTimeout(this.interruptTimer);
        this.interruptTimer = setTimeout(() => { this.interruptTimer = null; this.refresh(); }, INTERRUPT_BEAT_MS);
        this.refresh();
      },
      turn_done: (msg) => {
        if (!this.voice?.timedReplies && greetingTurn) { greetingTurn = false; this.welcomeCard(false); }
        const turn = msg?.turn_id;
        begin(turn);
        // What the turn said and heard, for movedOn: a timed reply's whole transcript is the
        // highlight cues' (its bubble fills as the audio plays); otherwise its bubble.
        const cues = this.highlightCues?.reply?.turn === turn ? this.highlightCues.reply.spans.map((x) => x.text).join("") : "";
        // A late turn_done of an earlier reply leaves the newer reply's bubble open.
        words = words.then(() => {
          const own = !(turn && said?.dataset.turn && said.dataset.turn !== turn);
          if (!msg?.interrupted) this.movedOn(turn, began.get(turn), cues || timedWords.get(turn)?.textContent || (own ? said?.textContent : ""), heard?.textContent);
          if (own) finish();
        });
        delete this.dataset.thinking;
        this.refresh();
      },
      error: (code) => {
        // The saved conversation is gone on the server (expired or forgotten): start a fresh
        // one and open the voice again, once, like a typed message does.
        if (code === "unknown_session" && sessionStorage.getItem(this.sessionKey)) {
          sessionStorage.removeItem(this.sessionKey);
          this.lastPage = null;
          setTimeout(() => { if (!this.voice) this.toggleVoice(); }, 400); // after this link has closed
          return;
        }
        if (code !== "transport_failed") this.setStatus(this.t.voice.error[code] || this.t.failed, "error");
      },
      closed: (reason) => {
        this.highlightCues?.cancel();
        for (const [turn, item] of timedWords) {
          if (item.textContent) this.saveLog("assistant", item.textContent);
          timedWords.delete(turn);
        }
        words = words.then(() => { heard = said = null; }); // after words already on their way
        if (greetingTurn) { greetingTurn = false; this.welcomeCard(false); }
        dropInterim();
        this.stageCaption("user", "");
        delete this.dataset.speech;
        delete this.dataset.thinking;
        clearTimeout(this.interruptTimer);
        this.interruptTimer = null;
        this.stopSpeakerLevel();
        if (reason === "transport_failed") {
          // WebRTC could not reach its server from here: the same voice over the socket.
          this.voiceSocketOnly = true;
          this.voice = null;
          this.toggleVoice();
          return;
        }
        this.voiceReason = reason;
        this.dataset.voice = "off";
        this.paintComposer();
        this.paintLanguages();
        this.paintModes();
        this.host?.keepVoice?.(false);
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
    const voice = this.dataset.voice || "off";
    // Closed with voice live is ambient: the launcher shows the voice's real phase.
    if (this.ui.panel.hidden && !this.minimised && voice === "off") return "launcher";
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
    this.status.set({ voice: this.voiceState(phase) });
    this.ui.stageLabel.textContent = failed ? "" : label; // the row above says it, with its retry
    this.ui.pillLabel.textContent = PHONE.matches && phase === "idle" && !this.ui.mic.hidden ? v.talk : label;
    this.ui.talk.hidden = !this.api.voice || voice !== "off";
    this.ui.talk.querySelector(".talk-cta-text").textContent = v.talk;
    const view = this.view();
    const previous = this.dataset.view;
    if (PHONE.matches && (view === "expanded" || view === "standard")) this.dataset.sheet = "full"; // the phone's assistant fills the screen
    // Over the shop's own preview a phone's bar folds to its disc, clear of the preview's buttons.
    this.toggleAttribute("data-over-preview", PHONE.matches && view === "compact" && !!this.page?.quick_view);
    if (previous && PHONE.matches) sessionStorage.setItem(`vagent:${SITE}:bar`, view === "closed" ? "" : "1");
    if (view !== "compact") this.typing = false;
    this.toggleAttribute("data-typing", !!this.typing);
    this.toggleAttribute("data-in-checkout", this.talkingInCheckout());
    this.shadowRoot.querySelector(".pill-close").setAttribute("aria-label",
      this.typing || this.talkingInCheckout() ? this.t.minimise : this.t.restore);
    this.paintBarReply();
    this.holdBack(view);
    if (view !== previous) {
      this.toggleAttribute("data-minimised", view === "compact");
      this.ui.pill.hidden = view !== "compact";
      // Entering the workspace drops pending cues for the shop's own preview; comparison and
      // checkout move into (or out of) the workspace without losing their state.
      if (view === "expanded") this.effects.cancelQuickView();
      if (this.voice?.active) this.viewMoved();
      // A highlight in progress moves to what is still visible in the new mode, or stops.
      if (this.dataset.view) {
        this.effects.reroute(view).then((kept) => { if (!kept) this.highlightCues?.cancel(`mode ${view}`); });
      }
      this.dataset.view = view;
      if (view === "expanded" || previous === "expanded") {
        this.workspace.viewChanged(view);
        // Leaving the workspace dismisses what it showed (the comparison can be resumed).
        // (the shop's own preview, the offer chip and the guided checkout are not the
        // workspace's: they stay).
        if (previous === "expanded") queueMicrotask(() => this.overlays.closeAll("left the workspace", ["quick_view", "offer_chip", "checkout"]));
        else this.effects.comparison.rehome();
        this.stageCy = parseFloat(getComputedStyle(this.ui.stage).getPropertyValue("--va-stage-cy")) || 74;
        // The disc is smaller in the workspace's dock: the rings follow its real size.
        this.stageDisc = parseFloat(getComputedStyle(this.ui.stage.querySelector(".stage-orb"), "::after").width) / 2 || undefined;
        this.visual.restyle(); // and its colours follow the surface it is drawn on
      }
    }
    if (view === "standard" || view === "expanded") this.dropOfferChip(); // its card is in sight
    this.ui.dock.hidden = this.dataset.view !== "ambient";
    const muted = !!this.voice?.muted;
    for (const b of this.shadowRoot.querySelectorAll(".vc-mute")) {
      b.setAttribute("aria-pressed", String(muted));
      b.setAttribute("aria-label", muted ? this.t.unmute : this.t.mute);
    }
    for (const b of this.shadowRoot.querySelectorAll(".vc-end")) b.setAttribute("aria-label", this.t.end);
    // One row for what needs the visitor: the connection first (it blocks everything), then voice.
    const conn = this.connectionProblem();
    this.ui.alert.hidden = !this.hint && !failed && !conn;
    this.ui.alert.dataset.kind = conn ? "connection" : "voice";
    this.ui.alertText.textContent = this.hint || conn || v.unavailable;
    this.ui.alertRetry.textContent = conn ? this.t.conn.retry : v.retry;
    // No button while a cycle runs (it would only join it) or offline (the browser tells us).
    this.ui.alertRetry.hidden = !!this.hint || (conn ? this.status.get("permanent") || ["offline", "reconnecting"].includes(this.status.get("connection"))
      : !failed || this.ui.mic.hidden);
    const open = view === "standard" || view === "expanded";
    // The orb look keeps its orb in view (it is the microphone); the others show it with voice.
    const on = (voice !== "off" || this.dataset.look === "orb") && open && !this.ui.mic.hidden;
    this.ui.stage.hidden = !on;
    this.ui.stage.querySelector(".stage-orb").setAttribute("aria-label", voice !== "off" ? v.stop : v.start);
    if (voice !== "off") this.startSpeakerLevel();
    const drawer = this.dataset.look === "studio" ? this.visual : this.orb;
    (drawer === this.visual ? this.orb : this.visual).stop();
    if (!on) {
      this.face?.stop();
      return drawer.stop();
    }
    drawer.start();
    this.face?.start();
  }

  /** Which of the five presentations shows: closed (the launcher), ambient (voice on, only
   * the launcher, lit), compact (the small bar), standard or expanded (the panel). One
   * runtime under all of them: changing view never touches the conversation or voice. */
  view() {
    const preferred = this.preferredView();
    // On a phone the checkout covers the assistant, so with the voice on
    // its circle stays over it: the visitor sees it is there, listening or speaking.
    if (this.talkingInCheckout()) return this.checkoutBar && this.allows("compact") ? "compact" : "ambient";
    // The top-layer dialog owns the screen; the normal placement ladder's compact
    // step is temporary and does not change the visitor's preference or saved position.
    // On a phone the guided checkout is a bottom sheet of its own: the chat sheet folds the same way.
    const covering = this.page?.quick_view && !this.overPreview || this.effects?.comparison?.open || this.checkout?.open && !this.placement.movable;
    return preferred === "standard" && this.allows("compact") && covering ? "compact" : preferred;
  }

  talkingInCheckout() {
    return PHONE.matches && !!this.checkout?.open && !!this.voice?.active && this.allows("ambient");
  }

  /** The site's views (bootstrap `views`, kept for the next first paint); null: all five. A
   * view left out loses its button, and a view showing now that is left out steps down. */
  applyViews(list) {
    const views = Array.isArray(list) ? list.filter((v) => VIEWS.includes(v)) : [];
    this.views = new Set(views.length ? [...views, "closed", "standard"] : VIEWS);
    try { localStorage.setItem(`vagent:${SITE}:views`, JSON.stringify([...this.views])); } catch { /* storage blocked */ }
    this.ui.expand.hidden = !this.allows("expanded");
    this.ui.minimise.hidden = !this.allows("compact");
    if (this.expanded && !this.allows("expanded")) this.expand(false);
    if (this.minimised && !this.allows("compact")) this.minimise(false);
    if (this.dataset.view === "ambient" && !this.allows("ambient")) this.toggle(false);
  }

  allows(view) {
    return this.views?.has(view) ?? true;
  }

  preferredView() {
    if (this.minimised) return "compact";
    if (!this.ui.panel.hidden) return this.expanded ? "expanded" : PHONE.matches && this.allows("expanded") ? "compact" : "standard";
    return this.voice?.active ? "ambient" : "closed";
  }

  /** The workspace on or off. Leaving it restores the view the visitor had before (standard,
   * compact or ambient); the conversation, voice and placement are never touched. */
  expand(on) {
    if (on && !this.allows("expanded")) return;
    if (on === this.expanded && on === (this.view() === "expanded")) return;
    const before = this.preferredView();
    if (on && before !== "expanded") this.beforeExpand = before;
    // One layer: the workspace replaces the shop's preview (it has its own product sheet) and
    // the guided checkout (it reopens at the items).
    if (on) {
      const kept = this.overlays.open().filter((name) => !["quick_view", "checkout"].includes(name));
      if (kept.length < this.overlays.open().length) void this.overlays.closeAll("opening the workspace", kept);
    }
    this.expanded = on;
    sessionStorage.setItem(`vagent:${SITE}:expanded`, on ? "1" : "");
    this.paintExpand();
    if (on) {
      if (this.ui.panel.hidden) this.toggle(true);
      if (this.minimised) this.minimise(false);
    } else {
      const back = this.beforeExpand;
      this.beforeExpand = null;
      if (back === "compact") this.minimise(true);
      else if (back === "ambient" || back === "closed") this.toggle(false);
    }
    this.refresh();
    this.scrollLog();
    if (on) (this.ui.talk.hidden ? this.ui.input : this.ui.talk).focus({ preventScroll: true });
    else if (!this.ui.panel.hidden && !this.minimised) this.ui.expand.focus({ preventScroll: true });
  }

  /** In the workspace the expand button is its "back to the page" control, with words. */
  paintExpand() {
    const label = this.expanded ? this.t.backToPage : this.t.expand;
    this.ui.expand.setAttribute("aria-label", label);
    this.ui.expand.querySelector(".expand-text").textContent = this.expanded ? this.t.backToPage : "";
  }

  /** Every overlay the widget shows, in one coordinator (overlays.js). */
  registerOverlays() {
    const o = (this.overlays = new Overlays());
    this.effects.overlays = o;
    o.register("quick_view", {
      isOpen: () => !!this.page?.quick_view,
      element: () => this.host?.quickViewContext?.().element ?? null,
      ids: () => (this.page?.quick_view?.product_id ? [this.page.quick_view.product_id] : []),
      revision: () => this.host?.quickViewContext?.().revision ?? 0,
      close: async () => {
        const id = this.page?.quick_view?.product_id;
        if (id) await this.host?.quickView?.({ type: "close_quick_view", product_id: id }, { valid: () => true, look: {} });
        try { this.page = await this.host.getPage(); } catch { /* the next change event updates it */ }
      },
    });
    o.register("comparison", {
      isOpen: () => this.effects.comparison.open,
      ids: () => this.effects.comparison.context?.product_ids ?? [],
      close: () => { this.effects.comparison.suspend(false); this.effects.comparison.change(); }, // Resume stays
    });
    o.register("checkout", {
      isOpen: () => this.checkout.open,
      close: () => this.checkout.close(), // what was typed is kept; it reopens at the items
      busy: () => this.checkout.busy === this.checkout.t.placing,
    });
    o.register("product_sheet", {
      isOpen: () => !!this.workspace.sheet && !this.workspace.sheet.hidden,
      close: () => this.workspace.closeSheet(false),
      ids: () => (this.workspace.sheet?.dataset.productId ? [this.workspace.sheet.dataset.productId] : []),
    });
    o.register("offer_chip", { isOpen: () => !!this.offerChip, close: () => this.dropOfferChip() });
  }

  /** An agent turn (typed or spoken) that started at `startedAt` ended: the product views an
   * earlier agent turn opened, and the products an earlier turn's highlight left marked, go
   * unless this turn still talked about those products (its
   * commands pointed at them, or the reply or the visitor's words named them). A follow-up
   * answered without naming the product ("it comes in black") counts as moving on: the shop
   * cannot tell it from a new subject, and the view should go away. */
  movedOn(turn, startedAt, ...texts) {
    if (turn == null || startedAt == null || !this.overlays) return;
    const pointed = this.effects.pointed.get(turn) ?? new Set();
    const spans = texts.filter(Boolean).map((text) => [{ text: `${text} ` }]);
    const talked = (ids) => ids.some((id) => pointed.has(id)) ||
      spans.some((span) => mentions(span, ids, this.effects.facts).length > 0);
    void this.overlays.movedOn(startedAt, talked);
    const kept = this.effects.keptIds();
    if (kept.length && this.effects.set?.turn !== turn && !talked(kept)) this.effects.clear();
  }

  /** The visitor left the overlays behind (a page move, leaving the workspace). */
  dismissOverlays() {
    return this.overlays.closeAll("dismissed");
  }

  /** A framed product is still under the panel: fold to the compact bar, and come back to the
   * panel once the highlight is over (unless the visitor changed the view meanwhile). */
  autoCompact() {
    if (this.view() !== "standard" || !this.allows("compact")) return;
    this.minimise(true);
    if (PHONE.matches) return; // it would cover the whole page again: the visitor opens it
    this.autoCompacted = true;
    this.autoCompactCount = (this.autoCompactCount || 0) + 1;
    clearInterval(this.autoCompactTimer);
    this.autoCompactTimer = setInterval(() => {
      if (!this.autoCompacted || this.view() !== "compact") return clearInterval(this.autoCompactTimer);
      if (this.effects.rings.length || this.effects.presentation) return;
      clearInterval(this.autoCompactTimer);
      this.autoCompacted = false;
      this.minimise(false);
    }, 400);
  }

  /** The visitor's click changed the shop cart (workspace cards and sheet). */
  cartChanged() {
    this.refresh();
    if (this.voice?.active && this.page) this.voice.pageMoved({ ...this.pageState(), rev: Date.now() });
  }

  /** --va-level and data-speaker follow whoever is talking (the assistant while it speaks,
   * else the visitor), so the launcher and compact halos answer the assistant's voice too.
   * A 10 Hz timer that runs only while voice is on. */
  startSpeakerLevel() {
    if (this.speakerTimer) return;
    this.speakerTimer = setInterval(() => {
      const { mic = 0, agent = 0 } = this.voice?.levels?.() ?? {};
      const agentTalks = this.dataset.phase === "speaking";
      this.dataset.speaker = agentTalks ? "agent" : "visitor";
      this.style.setProperty("--va-level", Math.min(1, (agentTalks ? agent : mic) * 8).toFixed(2));
    }, 100);
  }

  stopSpeakerLevel() {
    clearInterval(this.speakerTimer);
    this.speakerTimer = null;
    delete this.dataset.speaker;
    this.style.setProperty("--va-level", "0");
  }

  /** The site's look (bootstrap `theme`): its colours, type and radius as --va-* tokens, and
   * the side it starts on. Kept for the next page, so the launcher is drawn right at once. */
  applyTheme(theme) {
    if (!theme) return;
    this.visual.kind = pickViz(theme.visualizer);
    try { localStorage.setItem(`vagent:${SITE}:theme`, JSON.stringify(theme)); } catch { /* storage blocked */ }
    const tokens = { accent: "--va-accent", text: "--va-text", muted: "--va-muted", line: "--va-line",
                     surface: "--va-surface", font: "--va-font" };
    for (const [key, name] of Object.entries(tokens)) if (theme[key]) this.style.setProperty(name, theme[key]);
    if (Number.isFinite(theme.radius_px)) this.style.setProperty("--va-radius", `${theme.radius_px}px`);
    if (theme.accent) this.style.setProperty("--va-ring", theme.accent);
    this.dataset.side = this.autoSide ?? this.placement.side(theme.side);
  }

  /** A note outside the panel for what a page command did, from its verified outcome only
   * (status "done" means the host reported success). Highlights and cards need none: they
   * are seen where they happen. */
  feedback(command, outcome) {
    const d = this.t.done;
    if (PACED.has(command.type)) return;
    // Products were found, only the shop's page cannot list them: their cards are in the chat.
    if (outcome?.status === "failed" && command.type === "show_products" && command.cards?.length) {
      return ["standard", "expanded"].includes(this.view()) ? undefined : this.toasts.show("info", d.inChat);
    }
    if (refusedAsk(command, outcome)) return this.toasts.show("error", d.failed);
    if (outcome?.status !== "done" || outcome.deferred) return; // confirmed outcomes only
    let text = null;
    if (command.type === "show_products") {
      const n = command.total ?? command.product_ids?.length ?? 0;
      text = n || !command.search?.sort ? d.shown(n) : d.sorted;
    } else if (command.type === "open_cart") text = d.cart;
    else if (command.type === "navigate") text = d[command.page] || d.page;
    else if (command.type === "go_to_page") text = d.page;
    if (text) this.toasts.show("success", text);
  }

  /** The voice state for the status (runtime.js VOICE), from the link's phase. */
  voiceState(phase) {
    if ((this.dataset.voice || "off") === "off") {
      if (this.voiceProblem && this.voiceReason === "mic_denied") return "denied";
      return this.voiceProblem ? "unavailable" : "inactive";
    }
    return { opening: "connecting", reconnecting: "connecting", listening: "listening", hearing: "listening",
             thinking: "processing", speaking: "speaking", interrupted: "interrupted" }[phase] || "listening";
  }

  /** What to tell the visitor about the connection, or null when there is nothing to say.
   * Quiet while ready, and while a first connection is still being made. */
  connectionProblem() {
    const c = this.status.get("connection");
    if (c === "offline") return this.t.conn.offline;
    if (c === "unavailable") return this.t.conn.unavailable;
    if (c === "reconnecting") return this.t.conn.reconnecting;
    return null;
  }

  /** The connection as the visitor sees it: a mark by the title (shape and text, not only
   * colour), a small mark on the launcher when something is wrong, and the debug view. */
  paintConnection() {
    if (!this.ui) return;
    const c = this.status.get("connection");
    this.dataset.conn = c;
    this.dataset.conv = this.status.get("conversation");
    const words = { initializing: this.t.conn.connecting, connecting: this.t.conn.connecting,
                    reconnecting: this.t.conn.reconnecting, offline: this.t.conn.offline, unavailable: this.t.conn.unavailable };
    this.ui.launcher.title = words[c] || "";
    if (this.debug) {
      this.ui.debug.hidden = false;
      this.ui.debug.textContent = Object.entries(this.status.snapshot()).map(([k, v]) => `${k}: ${v ?? "—"}`).join("\n");
    }
    this.refresh();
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
    setTimeout(() => this.nudge(), 1200);
  }

  // Greetings (site profile `greeting`, domain/sites.py): fixed words, no model call, no
  // sound. Each kind shows once per browser session: never again on navigation, reconnect
  // or reload. Whether the visitor is "returning" is decided by the session's first
  // bootstrap (later page loads of the same visit carry the kept token too).
  greetingText(kind = "open") {
    const g = this.api.greeting || {};
    const returning = sessionStorage.getItem(`vagent:${SITE}:returning`) === "true";
    if (kind === "nudge" && g[`nudge_${this.lang}`]) return g[`nudge_${this.lang}`]; // short, beside the launcher
    return (returning && g[`returning_${this.lang}`]) || g[this.lang] || this.t.greeting;
  }

  armGreeting() {
    const key = `vagent:${SITE}:returning`;
    if (sessionStorage.getItem(key) === null) sessionStorage.setItem(key, String(this.api.returning === true));
    // The site's language, until the visitor picks one (kept for the next first paint).
    if (this.api.language) {
      localStorage.setItem(`vagent:${SITE}:site-lang`, this.api.language);
      if (!["ar", "en"].includes(localStorage.getItem(this.langKey))) this.switchLanguage(this.api.language, false);
    }
    this.shadowRoot.querySelector(".greeting-text").textContent = this.greetingText("nudge");
    this.applyTheme(this.api.theme);
    this.applyViews(this.api.views);
    this.effects.hostCheckout = this.api.checkoutMode === "host";
    this.relanguageWelcome(); // the site's words, name, voice and suggestions are known now
    const g = this.api.greeting;
    if (!g) return;
    if (!this.ui.panel.hidden) this.greetOnOpen(); // opened before the site's words arrived
    if (g.nudge_after_s) setTimeout(() => this.nudge(), g.nudge_after_s * 1000);
    // Only events the site approved; anything else a page dispatches is ignored.
    addEventListener("vagent:greet", (e) => { if (g.events?.includes(e.detail?.event)) this.nudge(); });
  }

  /** The opening line in an empty conversation, typed like a reply. */
  greetOnOpen() {
    const key = `vagent:${SITE}:greeted-open`;
    if (!this.api.greeting?.on_open || this.ui.log.childElementCount || sessionStorage.getItem(key)) return;
    sessionStorage.setItem(key, "1");
    this.welcomeCard(false, this.greetingText(), true);
    this.status.set({ greeting: "shown_on_open" });
  }

  /** The site's name in the widget's language (site profile name_ar / name_en), else its name. */
  siteTitle() {
    return this.api.siteNames?.[this.lang] || this.api.siteName || this.t.title;
  }

  /** The welcome card: the first thing in a conversation, set apart from replies (the site's
   * name, a wave, its own entrance). Created once; `speaking` marks it while voice says it
   * (the spoken greeting adds no bubble of its own). */
  welcomeCard(speaking, text = null, animate = false) {
    let card = this.ui.log.querySelector(".msg.welcome");
    if (!card) {
      if (this.ui.log.childElementCount && !text) return; // a conversation already under way
      const words = text || this.greetingText();
      card = document.createElement("li");
      card.className = "msg welcome";
      card.dir = textDirection(words, this.lang === "ar" ? "rtl" : "ltr");
      const head = document.createElement("div");
      head.className = "welcome-head";
      const wave = document.createElement("span");
      wave.className = "welcome-wave";
      wave.textContent = "👋";
      const name = document.createElement("strong");
      name.textContent = this.siteTitle();
      head.append(wave, name);
      const body = document.createElement("p");
      body.className = "welcome-text";
      card.append(head, body);
      this.ui.log.prepend(card);
      this.paintWelcome(card);
      card.dataset.words = words;
      if (animate) {
        card.classList.add("enter");
        this.welcomeReveal = new Reveal(body, { lang: this.lang, onPaint: () => this.scrollLog() });
        this.welcomeReveal.finish(words);
      } else {
        body.textContent = words;
      }
      if (!this.savedLog().some((m) => m.role === "welcome")) this.saveLog("welcome", words);
      sessionStorage.setItem(`vagent:${SITE}:greeted-open`, "1");
    }
    card.classList.toggle("speaking", speaking);
  }

  /** The welcome card's actions, in the current language: an obvious way to start talking
   * (where voice is on for the site) and the site's one or two suggested questions. They
   * belong to an empty conversation (CSS hides them once it has started). */
  paintWelcome(card = this.ui.log.querySelector(".msg.welcome")) {
    if (!card) return;
    card.querySelector(".welcome-head").dataset.eyebrow = this.t.eyebrow;
    let row = card.querySelector(".welcome-actions");
    if (!row) {
      row = document.createElement("div");
      row.className = "welcome-actions";
      card.append(row);
    }
    row.replaceChildren();
    if (this.api.voice) {
      const talk = document.createElement("button");
      talk.type = "button";
      talk.className = "welcome-talk";
      talk.innerHTML = MIC_ICON;
      talk.append(this.t.voice.talk);
      talk.addEventListener("click", () => { if (!this.voice?.active) this.toggleVoice(); });
      row.append(talk);
    }
    for (const text of this.api.greeting?.[`suggestions_${this.lang}`] || []) {
      const ask = document.createElement("button");
      ask.type = "button";
      ask.className = "welcome-ask";
      ask.textContent = text;
      ask.addEventListener("click", () => this.submit(text));
      row.append(ask);
    }
  }

  /** On a language switch the one welcome card changes language with everything else, also
   * once the conversation is under way (it is never added a second time). */
  relanguageWelcome() {
    const card = this.ui.log?.querySelector(".msg.welcome");
    if (!card) return;
    const name = card.querySelector(".welcome-head strong");
    if (name) name.textContent = this.siteTitle();
    const words = this.greetingText();
    this.paintWelcome(card);
    if (card.dataset.words === words) return;
    card.dataset.words = words;
    this.welcomeReveal?.flush(); // a typing reveal ends first, so it cannot overwrite these words
    card.dir = textDirection(words, this.lang === "ar" ? "rtl" : "ltr");
    const body = card.querySelector(".welcome-text");
    body.textContent = words;
    body.dir = card.dir; // the reveal that typed the first words set its own direction
    const log = this.savedLog().map((m) => (m.role === "welcome" ? { role: m.role, text: words } : m));
    sessionStorage.setItem(this.logKey, JSON.stringify(log));
  }

  /** A short note beside the closed launcher. */
  nudge() {
    const key = `vagent:${SITE}:greeted`;
    // Not over a conversation already going (voice on, the panel closed: ambient).
    if (sessionStorage.getItem(key) || !this.ui.panel.hidden || this.minimised || this.busy || this.voice?.active) return;
    sessionStorage.setItem(key, "1");
    this.shadowRoot.querySelector(".greeting-text").textContent = this.greetingText("nudge");
    this.shadowRoot.querySelector(".greeting").hidden = false;
    this.status.set({ greeting: "nudge" });
  }

  hideGreeting() {
    this.shadowRoot.querySelector(".greeting").hidden = true;
  }

  /** The words of the moment under the orb: the visitor's while they speak, then the
   * agent's (its last two lines). The log keeps every word; this is for the eye only. */
  stageCaption(role, text) {
    // No caption under the orb: the words are read in the bubbles only.
    // The compact bar shows only the state: its caption is hidden too (widget.css).
    const tail = text.length > 110 ? `… ${text.slice(-110).replace(/^\S*\s/, "")}` : text;
    this.ui.pillCaption.textContent = tail;
  }

  /** Move the panel to the other side of the screen when it would cover highlighted products.
   * Only horizontal overlap counts: it does not change while the page scrolls. */
  dockAway(elements) {
    this.discussed = elements; // also kept clear when the page changes (autoPlace)
    const panel = this.ui.panel.getBoundingClientRect();
    if (this.ui.panel.hidden || panel.width >= innerWidth * 0.9) return; // closed, or a mobile sheet
    if (this.placement.moved) return; // the visitor put it where they want it
    const covered = (left, right) =>
      elements.filter((e) => { const r = e.getBoundingClientRect(); return r.left < right && r.right > left; }).length;
    const flipped = innerWidth - panel.right; // the panel's left edge on the other side
    // Never onto the page's own controls (the bag's summary and checkout button, filters, a
    // buy box): auto placement chose this side to keep them clear.
    const there = { left: flipped, right: flipped + panel.width, top: panel.top, bottom: panel.bottom };
    if (regionShare(importantRegions(), there) > BLOCKED) return;
    if (covered(flipped, flipped + panel.width) < covered(panel.left, panel.right)) {
      this.dataset.dock = this.dataset.dock === "flip" ? "" : "flip";
    }
  }

  /** The widget picks its side, and if both sides would cover the page's
   * important controls a smaller view, by itself. Never while the visitor types, talks or drags,
   * and never after they moved it themselves (their spot wins until they reset it). */
  autoPlace(urgent = false) {
    if (this.page?.quick_view) return;
    const p = this.placement;
    if (!p.movable || p.moved) return; // a phone's sheet keeps its own logic
    // `urgent`: the host just moved the widget into (or out of) a modal dialog; that dialog covers
    // the page whatever the visitor is doing, so the widget steps aside without waiting.
    if (!urgent && (p.tracking || this.ui.input.value.trim() || Date.now() - (this.typedAt || 0) < 2000
        || ["hearing", "speaking"].includes(this.dataset.phase))) {
      clearTimeout(this.autoTimer);
      this.autoTimer = setTimeout(() => this.autoPlace(), 1500);
      return;
    }
    const now = this.view();
    if (now === "expanded" && !this.autoView) return; // the workspace is centred: no side to choose
    if (this.autoView && this.autoView.to !== now) this.autoView = null; // the visitor changed the view
    const chosen = this.autoView?.from ?? now;
    const regions = importantRegions(this.discussed ?? []);
    // A dialog's move is temporary: the side the widget had before it is tried first once the
    // dialog closes, so a cart drawer does not leave the widget on the other side for good.
    const inDialog = !!this.parentElement?.closest("dialog[open]");
    if (urgent && inDialog) this.homeSide ??= this.dataset.side;
    const side = urgent && !inDialog && this.homeSide ? this.homeSide : this.dataset.side;
    if (!inDialog) this.homeSide = null;
    // Closed (or ambient), the panel it would open decides the side; open, a covered view steps
    // down: standard or expanded, then compact, then (voice on) ambient.
    const ladder = { standard: ["standard", "compact"], expanded: ["expanded", "compact"], compact: ["compact"] }[chosen]
      ?.filter((v) => v === chosen || this.allows(v)); // only the site's views
    if (!ladder) return this.moveSide(p.fit(this.expanded ? "expanded" : "standard", side, regions) ?? side);
    if (this.voice?.active && this.allows("ambient")) ladder.push("ambient");
    for (const [i, view] of ladder.entries()) {
      // Back up to a larger view only with a clear margin, so a borderline page does not flap.
      const fits = p.fit(view, side, regions, this.autoView && i < ladder.indexOf(now) ? 0.03 : undefined);
      if (fits || view === ladder.at(-1)) {
        this.moveSide(fits ?? side);
        return this.stepView(view, chosen);
      }
    }
  }

  /** The 240 ms move to a side: each visible part slides from where it was (FLIP). */
  moveSide(side) {
    if (side === this.dataset.side) return;
    const parts = [this.ui.launcher, this.ui.panel, this.ui.pill, this.ui.dock,
                   ...this.shadowRoot.querySelectorAll(".greeting, .cart-chip")].filter((e) => e.getClientRects().length);
    const before = parts.map((e) => e.getBoundingClientRect().left);
    this.autoSide = side;
    this.dataset.side = side;
    this.dataset.dock = ""; // a highlight's flip was relative to the old side
    if (matchMedia("(prefers-reduced-motion: reduce)").matches) return;
    parts.forEach((e, i) => {
      const dx = before[i] - e.getBoundingClientRect().left;
      if (dx) e.animate([{ translate: `${dx}px 0` }, { translate: "0 0" }], { duration: 240, easing: "ease" });
    });
  }

  /** Steps the view down (remembering what the visitor had) or back up to it. */
  stepView(view, chosen) {
    const now = this.view();
    if (view === now) return;
    this.autoView = view === chosen ? null : { from: chosen, to: view };
    if (view === "ambient") return this.toggle(false); // voice goes on, the launcher stays lit
    if (now === "ambient") this.toggle(true);
    this.minimise(view === "compact");
  }

  // ---- transcript ------------------------------------------------------------------------

  addBubble(role, text, save = true) {
    const item = document.createElement("li");
    item.className = `msg ${role}`;
    // Its own direction, fixed: an English reply on an Arabic page keeps its punctuation in
    // place, and a reply opening with a code or a price does not flip (render.js).
    item.dir = textDirection(text, this.lang === "ar" ? "rtl" : "ltr");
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
      this.workspace?.remember(card.cards);
      if (this.view() === "expanded") this.viewMoved(); // during voice the model learns what the workspace shows
      for (const each of card.cards) {
        const [mini, body] = this.cardBase("div", each, each.price);
        mini.classList.add("mini");
        this.fillProduct(mini, body, each);
        strip.append(mini);
      }
      // One row of products per reply: a later listing in the same reply (the agent refining
      // its search) takes the earlier row's place instead of stacking rows.
      const last = this.ui.log.lastElementChild;
      if (last?.classList.contains("strip")) last.replaceWith(strip);
      else this.ui.log.append(strip);
      this.scrollLog();
      return;
    }
    if (card.kind === "preview") {
      this.workspace?.remember([card]);
      if (this.view() === "expanded") this.viewMoved();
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

  /** The products a reply recommended come first among the turn's cards, in the reply's order
   * (the search's own order stays for the others). */
  orderCards(user, ids) {
    const strip = [...this.ui.log.querySelectorAll(".strip")].at(-1);
    if (!strip || !(user.compareDocumentPosition(strip) & Node.DOCUMENT_POSITION_FOLLOWING)) return;
    for (const id of ids.toReversed()) {
      const card = [...strip.children].find((c) => c.dataset.productId === id);
      if (card) strip.prepend(card);
    }
    strip.scrollLeft = 0;
  }

  /** A card's picture, name and price (with the old price struck when it is on sale). */
  cardBase(tag, card, amount) {
    const item = document.createElement(tag);
    item.className = "card";
    item.dir = "auto";
    item.dataset.productId = card.product_id;
    const img = document.createElement("img"); // the shop's own picture; none rather than a broken one
    item.append(img);
    productImage(img, { sku: card.product_id, fallback: card.image, alt: card.name });
    const body = document.createElement("div");
    const name = document.createElement("strong");
    name.textContent = card.name;
    const price = document.createElement("span");
    price.className = "price";
    price.textContent = formatMoney(amount, card.currency);
    if (card.regular_price) {
      const was = document.createElement("s");
      was.textContent = formatMoney(card.regular_price, card.currency);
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
    open.className = "open";
    open.addEventListener("click", () => this.host?.openProduct(card.product_id)); // a visitor click
    // In the workspace (expanded) a card opens its sheet there and adds to the cart in place;
    // outside it, Open (the shop's page) shows instead (CSS).
    const details = document.createElement("button");
    details.type = "button";
    details.className = "ws-details";
    details.textContent = this.workspace.t.details;
    details.addEventListener("click", () => this.workspace.openSheet(card.product_id, details));
    const actions = document.createElement("p");
    actions.className = "card-actions";
    actions.append(open, details);
    if (card.in_stock !== false && this.host?.addToCart) actions.append(this.workspace.addButton(card.product_id, null, "ws-card-add"));
    body.append(actions);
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

  /** The storefront re-reads its cart (count, mini-cart) after the agent or a card changed it. */
  async refreshShopCart() {
    const refreshed = this.host?.refreshCart ? await this.host.refreshCart().then(() => true, () => false) : false;
    if (!refreshed) document.body.dispatchEvent(new Event("wc-blocks_added_to_cart")); // block themes listen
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

    const settle = (text) => { actions.remove(); note.textContent = text; this.offerChipSays(card.proposal_id, text, "final"); };
    // In the shop's cart (by this Add, or by a "yes" the agent heard): the card says so and
    // offers the shop's own cart; it never shows Add again.
    const added = (text, seen) => {
      this.offers.delete(card.product_id);
      settle(text);
      if (this.offerChip?.id === card.proposal_id) this.dropOfferChip();
      if (seen === false) return;
      const view = document.createElement("button");
      view.type = "button";
      view.className = "va-cart-open";
      view.textContent = this.t.viewCart;
      view.addEventListener("click", () => this.effects.openHostCart("drawer"));
      note.after(view);
      this.scrollLog();
    };
    (this.offers ??= new Map()).set(card.product_id, added);
    later.addEventListener("click", () => {
      settle(this.t.offer.dismissed);
      if (this.offerChip?.id === card.proposal_id) this.dropOfferChip(); // answered: nothing to read
    });
    // One key per offer: a retry or second click is the same effect. (randomUUID needs a
    // secure context; getRandomValues does not.)
    const key = Array.from(crypto.getRandomValues(new Uint8Array(16)), (b) => b.toString(16).padStart(2, "0")).join("");
    add.addEventListener("click", async () => {
      add.disabled = later.disabled = true;
      add.textContent = this.t.adding;
      this.offerChipSays(card.proposal_id, this.t.adding, "busy");
      const sessionId = sessionStorage.getItem(this.sessionKey);
      const result = await this.api.confirm(card.proposal_id, sessionId, key);
      if (result.status === "error" || result.status === "unknown") {
        // Unknown: the server re-reads the shop cart before sending anything again.
        add.disabled = later.disabled = false;
        add.textContent = this.t.add;
        note.textContent = this.t.offer[result.status] || this.t.offer.error;
        this.offerChipSays(card.proposal_id, note.textContent, "retry");
        return;
      }
      if (result.status === "added") this.cardAnswered("cart", card.proposal_id);
      if (result.status === "added" && this.api.shop) {
        // "Added" is said only when this browser's own shop cart shows the line: a cart
        // token the shop handed out can name a session the browser does not hold (a first
        // visit without the storefront's session snippet, docs/HOST-CONTRACT.md).
        const seen = await this.api.shopCartHas([result.line?.sku, card.product_id].filter(Boolean));
        added(seen === true ? this.t.offer.added : seen === false ? this.t.offer.not_in_shop_cart : this.t.offer.unchecked, seen);
        // Ask the storefront to show its cart (block themes listen for this event); the
        // line is never added a second time through the host.
        if (seen && !this.effects.hostCheckout) { // a site with its own checkout gets no guided one
          const go = document.createElement("button");
          go.type = "button";
          go.className = "va-checkout-open";
          go.textContent = this.t.checkoutHere;
          go.addEventListener("click", () => this.effects.onCheckout());
          note.after(go);
          this.toasts.show("success", this.t.done.added);
          await this.refreshShopCart(); // its count; the drawer opens only when asked
        }
        const mirror = seen === true ? { status: "done", detail: "shop cart" }
          : { status: "failed", detail: seen === false ? "not in this browser's shop cart" : "shop cart unreadable" };
        if (card.turn) this.api.ack(card.turn, sessionId, [{ seq: card.seq, type: "cart_mirror", ...mirror }]);
        return;
      }
      if (result.status === "already_added") { // the agent added it already (a spoken yes)
        await this.refreshShopCart();
        const seen = this.api.shop ? await this.api.shopCartHas([card.product_id]) : null;
        return added(this.t.offer.already_added, seen);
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
    if (!["standard", "expanded"].includes(this.view())) this.showOfferChip(card, add, later);
  }

  /** Closed, ambient or compact: the chat is hidden, so the offer also shows as a chip by the
   * launcher or the compact bar. Its buttons press the card's own: one confirm path, one
   * idempotency key, the same answers. One chip at a time; a newer offer takes its place. */
  showOfferChip(card, add, later) {
    this.dropOfferChip();
    // The chip belongs to the turn that offered it: a later command of that same turn (the
    // page moving to the product's listing) must not close it as a stale overlay.
    if (card.turn != null) this.overlays.turns.set("offer_chip", card.turn);
    const [chip, body] = this.cardBase("div", card, card.unit_price * card.quantity);
    chip.className = "card cart-chip";
    chip.setAttribute("role", "dialog");
    chip.setAttribute("aria-label", this.t.add);
    const terms = document.createElement("small");
    terms.textContent = [Object.values(card.options || {}).join(" · "), `× ${card.quantity}`].filter(Boolean).join("  ");
    const note = document.createElement("small");
    note.className = "note";
    note.setAttribute("role", "status");
    const yes = document.createElement("button");
    yes.type = "button";
    yes.className = "primary";
    yes.textContent = this.t.add;
    const no = document.createElement("button");
    no.type = "button";
    no.textContent = this.t.notNow;
    const actions = document.createElement("p");
    actions.className = "actions";
    actions.append(yes, no);
    body.append(terms, actions, note);
    chip.append(body);
    yes.addEventListener("click", () => add.click());
    no.addEventListener("click", () => later.click());
    this.shadowRoot.append(chip);
    this.offerChip = { id: card.proposal_id, chip, yes, no, note, actions, later };
    this.armOfferChip(CHIP_MS, () => later.click()); // unanswered counts as Not now: nothing added
  }

  armOfferChip(ms, then) {
    clearTimeout(this.offerChip.timer);
    this.offerChip.timer = setTimeout(then, ms);
  }

  /** The card's progress, on its chip: busy (adding), retry (try again) or final (the answer). */
  offerChipSays(id, text, state) {
    const c = this.offerChip;
    if (c?.id !== id) return;
    c.note.textContent = text;
    c.yes.disabled = c.no.disabled = state === "busy";
    if (state === "busy") clearTimeout(c.timer);
    else if (state === "retry") this.armOfferChip(CHIP_MS, () => c.later.click());
    else {
      c.actions.remove();
      this.armOfferChip(CHIP_ANSWER_MS, () => this.dropOfferChip());
    }
  }

  dropOfferChip() {
    clearTimeout(this.offerChip?.timer);
    this.offerChip?.chip.remove();
    this.offerChip = null;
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

  /** "Latest" sits just over what follows the conversation: the composer, the talk button or
   * the voice dock, which reaches up over the conversation's end. */
  placeJump() {
    const { log, panel, stage, talk, jump } = this.ui;
    if (!log.clientHeight) return;
    const below = [stage, talk].filter((e) => e.offsetHeight && e.offsetTop > log.offsetTop).map((e) => e.offsetTop);
    const edge = Math.min(log.offsetTop + log.offsetHeight, ...below);
    jump.style.insetBlockEnd = `${Math.round(panel.clientHeight - edge + 10)}px`;
  }

  /** The visitor chose the newest words: their last scroll is over, so a move up right after
   * (a bubble taken away) is not them reading back. */
  follow() {
    this.following = true;
    this.handAt = -Infinity;
  }

  scrollLog(force = false) {
    if (!force && !this.following) return void (this.ui.jump.hidden = false); // new words below
    this.ui.log.scrollTo({ top: this.ui.log.scrollHeight, behavior: force ? "smooth" : "auto" });
    this.gliding = force; // on its way down
    this.logTop = this.ui.log.scrollTop;
    if (force) this.follow();
    this.ui.jump.hidden = true;
  }

  /** Open or close the privacy choice. */
  showPrivacy(open) {
    this.paintForget(false);
    this.ui.privacy.hidden = !open;
    this.ui.forget.setAttribute("aria-expanded", String(open));
    if (open) this.ui.privacy.querySelector(".keep").focus();
    else this.ui.forget.focus();
  }

  /** Delete this visitor on the server (confirmed in the privacy popover), then everything this tab kept. */
  async forget() {
    // The visitor's wish is applied here at once; the server copy follows (now or on a later
    // visit) and the message says which, so a failed request never leaves the chat in place.
    this.voice?.stop?.();
    const ok = await this.api.forgetMe().catch(() => false);
    for (const key of [this.sessionKey, this.logKey]) sessionStorage.removeItem(key);
    // A new visitor from here on: greeted again, as a first-time visitor (not "welcome back").
    for (const k of ["greeted", "greeted-open"]) sessionStorage.removeItem(`vagent:${SITE}:${k}`);
    sessionStorage.setItem(`vagent:${SITE}:returning`, "false");
    this.ui.log.replaceChildren();
    this.paintForget(false);
    this.setStatus(ok ? this.t.forgotten : this.t.forgetPending);
    this.greetOnOpen();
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
  const { seq, type, status, detail, ms, shown, missing, policy, cards_visible, timing, final } = ack;
  const ids = (list) => (Array.isArray(list) ? list.slice(0, 20).map(String) : undefined);
  // A highlight's timing: where its pace came from and each focus's lag behind its cue.
  const steps = (timing?.steps || []).slice(0, 10).map((s) => ({ id: String(s.id), n: s.n, skew_ms: s.skew_ms }));
  return { seq, type, status, ms, detail: detail ? String(detail).slice(0, 120) : null,
           shown: ids(shown), missing: ids(missing), policy, cards_visible, final,
           timing: timing ? { source: timing.source, steps, paused_ms: timing.paused_ms } : undefined };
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
 * browsing), else the host's, else "studio" (neutral, in the site's own theme). */
const LOOKS = ["studio", "orb", "glass", "classic"];
function pickLook(host) {
  const asked = new URLSearchParams(location.search).get("vagent_look");
  if (LOOKS.includes(asked)) sessionStorage.setItem("vagent:look", asked);
  const kept = sessionStorage.getItem("vagent:look");
  return LOOKS.includes(kept) ? kept : LOOKS.includes(host) ? host : "studio";
}

/** The studio look's voice visual: `?vagent_viz=` on the page (kept for the tab), else the
 * site theme's, else "ring". */
const VIZ = ["ring", "radial"];
function pickViz(host) {
  const asked = new URLSearchParams(location.search).get("vagent_viz");
  if (VIZ.includes(asked)) sessionStorage.setItem("vagent:viz", asked);
  const kept = sessionStorage.getItem("vagent:viz");
  return VIZ.includes(kept) ? kept : VIZ.includes(host) ? host : "ring";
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

// A page may install its host after its own data loads (a single-page shop), later than this
// module runs: wait a moment for it, then start without one (text only, no page commands).
async function hostReady(waitMs = 5000) {
  for (const until = performance.now() + waitMs; performance.now() < until; ) {
    const host = findHost();
    if (host) return host;
    await new Promise((resolve) => setTimeout(resolve, 50));
  }
  return null;
}

export async function start({ api, site, look, avatar }) {
  if (customElements.get("agent-widget")) return; // started already (a second loader)
  API = api;
  SITE = site;
  LOOK = look;
  AVATAR = avatar;
  customElements.define("agent-widget", AgentWidget);
  const host = await hostReady();
  const element = document.createElement("agent-widget");
  if (host?.mount) host.mount(element);
  else document.body.append(element);
}
