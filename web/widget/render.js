// One streamed reply, shown in one bubble.
//
// Why it is built this way:
// - Direction is chosen once per bubble and then kept. Before, the bubble took dir="auto"
//   from whatever text had arrived so far, so a reply opening with "KT-289" or a number
//   started left-to-right and flipped to right-to-left later, and every line jumped across
//   the bubble.
// - Text is revealed a whole word at a time. Cutting inside a word changes how Arabic
//   letters join (a letter's shape depends on its neighbour), so the end of the line kept
//   changing shape. It also split numbers, prices and product codes.
// - The speed follows the backlog: about 36 letters a second while the model is ahead, and
//   faster when text piles up. Once the reply is complete, what is left is shown within
//   about a second, so the reply never trails the model for long.
// - The final text replaces the streamed one without starting over: only what differs
//   after the shared beginning is redrawn.
//
// policy "text": the reply paces itself (typed replies).
// policy "follow": the caller moves the visible end (advanceTo), e.g. a voice clock later on.

const BASE_CPS = 36; // letters a second when nothing is waiting: easy to read along
const STREAM_LAG_S = 1.6; // while streaming, try not to trail the model by more than this
const DRAIN_S = 0.8; // once complete, show the rest within about this long
const RTL = /[\u0590-\u08FF\uFB1D-\uFDFF\uFE70-\uFEFF]/;
const LTR = /[A-Za-z\u00C0-\u024F\u0370-\u03FF\u0400-\u04FF]/;

/** "rtl" or "ltr" for a text, from its first strong letters; null while none has arrived. */
export function textDirection(text, fallback = null) {
  let rtl = 0;
  let ltr = 0;
  for (const ch of text) {
    if (RTL.test(ch)) rtl++;
    else if (LTR.test(ch)) ltr++;
    if (rtl + ltr >= 12) break; // a dozen letters are enough to tell
  }
  if (!rtl && !ltr) return fallback;
  // A product name or code at the start must not decide it: Arabic letters count double.
  return rtl * 2 >= ltr ? "rtl" : "ltr";
}

const segmenter = typeof Intl !== "undefined" && Intl.Segmenter
  ? new Intl.Segmenter(undefined, { granularity: "word" }) : null;

/** The largest whole-word end at or before `limit`. When `complete` is false, a word still
 * touching the end of the text may get more letters, so it is held back. */
export function wordEnd(text, limit, complete) {
  if (limit >= text.length) {
    if (complete) return text.length;
    limit = text.length;
  }
  let end = 0;
  if (segmenter) {
    for (const { index, segment } of segmenter.segment(text)) {
      const stop = index + segment.length;
      if (stop > limit) break;
      if (stop === text.length && !complete && /\S$/.test(segment)) break;
      end = stop;
    }
  } else {
    const re = /\s+/g;
    let m;
    while ((m = re.exec(text)) && m.index + m[0].length <= limit) end = m.index + m[0].length;
    if (complete && limit >= text.length) end = text.length;
  }
  return end;
}

function commonPrefix(a, b) {
  let i = 0;
  while (i < a.length && i < b.length && a[i] === b[i]) i++;
  return i;
}

export class Reveal {
  /**
   * @param {HTMLElement} el the bubble
   * @param {{lang?: string, policy?: "text"|"follow", now?: () => number,
   *          frame?: (cb: Function) => any, onPaint?: () => void}} options
   */
  constructor(el, { lang = "en", policy = "text", now, frame, onPaint } = {}) {
    this.el = el;
    this.fallback = lang === "ar" ? "rtl" : "ltr";
    this.policy = policy;
    this.now = now || (() => performance.now());
    this.frame = frame || ((cb) => requestAnimationFrame(cb));
    this.onPaint = onPaint || (() => {});
    this.text = "";
    this.shown = 0;
    this.target = 0; // "follow" only
    this.complete = false;
    this.stopped = false;
    this.dirLocked = false;
    this.credit = 0;
    this.last = this.now();
    this.completedAt = null; // when the model finished (assistant_done)
    this.visibleAt = null; // when the last word was on screen
    this.done = new Promise((resolve) => { this.resolve = resolve; });
    // The first words on screen: cards and page effects wait for them, so the reply speaks
    // first and what it talks about follows.
    this.started = new Promise((resolve) => { this.markStarted = resolve; });
    this.done.then(() => this.markStarted());
    el.dir = this.fallback; // the visitor's language until the reply's own letters arrive
    if (policy === "text") this.frame((t) => this.tick(t));
  }

  /** A streamed piece (appended). */
  push(piece) {
    if (this.stopped || !piece) return;
    this.text += piece;
    this.lockDirection();
  }

  /** The final text. Keeps what is already on screen when it is still the beginning. */
  finish(full = this.text) {
    if (this.stopped) return;
    if (full !== this.text) {
      const same = commonPrefix(this.text, full);
      if (same < this.shown) this.shown = wordEnd(full, same, true);
      this.text = full;
      this.lockDirection();
    }
    this.complete = true;
    this.completedAt = this.now();
    // Fixed at this moment: a rate recomputed from the shrinking rest would slow down
    // towards the end and never finish on time.
    this.drainCps = Math.max(BASE_CPS, (this.text.length - this.shown) / DRAIN_S);
    if (this.policy === "follow") this.target = this.text.length;
    if (!this.text) this.end();
  }

  /** "follow" policy: show up to this letter (rounded down to a whole word). */
  advanceTo(index) {
    if (this.stopped) return;
    this.target = Math.max(this.target, index);
    this.paint(wordEnd(this.text, this.target, this.complete));
  }

  /** Stop now (a newer turn, an error): what is shown stays, nothing more is typed. */
  cancel() {
    if (this.stopped) return;
    this.stopped = true;
    this.resolve();
  }

  /** Show everything at once (the reply is being saved, the tab was hidden...). */
  flush() {
    this.paint(this.text.length);
    this.end();
  }

  lockDirection() {
    if (this.dirLocked) return;
    const dir = textDirection(this.text);
    if (!dir) return;
    // Decide once enough letters are in, or when the reply ends shorter than that.
    const letters = [...this.text].filter((c) => RTL.test(c) || LTR.test(c)).length;
    if (letters < 12 && !this.complete) { this.el.dir = dir; return; }
    this.el.dir = dir;
    this.dirLocked = true;
  }

  rate() {
    const waiting = this.text.length - this.shown;
    if (this.complete) return this.drainCps;
    return Math.max(BASE_CPS, waiting / STREAM_LAG_S);
  }

  tick(t = this.now()) {
    if (this.stopped) return;
    const dt = Math.min(0.1, Math.max(0, (t - this.last) / 1000));
    this.last = t;
    if (this.shown < this.text.length) {
      this.credit += dt * this.rate();
      const next = wordEnd(this.text, this.shown + Math.floor(this.credit), this.complete);
      if (next > this.shown) {
        this.credit = Math.max(0, this.credit - (next - this.shown));
        this.paint(next);
      }
    } else this.credit = 0;
    if (this.complete && this.shown >= this.text.length) return this.end();
    this.frame((n) => this.tick(n));
  }

  paint(end) {
    this.shown = end;
    const visible = this.text.slice(0, end);
    if (this.el.textContent !== visible) {
      this.el.textContent = visible;
      if (visible) this.markStarted();
      this.onPaint();
    }
    if (this.policy === "follow" && this.complete && end >= this.text.length) this.end();
  }

  end() {
    if (this.stopped) return;
    if (this.visibleAt === null) this.visibleAt = this.now();
    this.stopped = true;
    this.resolve();
  }
}

/** One price format across the widget (cards, comparison, checkout), as the store prints it:
 * Western digits, no forced ",00" decimals, the currency code after the amount. */
export function formatMoney(amount, currency = "SAR") {
  const n = Number(amount);
  if (!Number.isFinite(n)) return `${amount} ${currency}`;
  return `${n.toLocaleString("en", { maximumFractionDigits: 2 })} ${currency}`;
}
