// Where the panel sits.
//
// The launcher, panel and compact bar share one physical horizontal anchor per site.
// CSS clamps each box around it using its current size and the visible viewport.
// On phones a vertical gesture on the handle/header still sizes the sheet or drops it to
// the compact bar, independently of horizontal placement; dragging the bar up restores it.

const STEP = 24; // px per Alt + arrow
export const PHONE = matchMedia("(max-width: 640px)");

const clamp = (v, lo, hi) => Math.min(Math.max(v, lo), Math.max(lo, hi));

// What the widget must not sit on. A store that marks its regions is taken at its word;
// otherwise the usual shapes of a shop's controls (filters, the buy box).
const MARKED = "[data-kitra-region]";
const GUESSED = ["aside", "[role=complementary]", "form:has(input[type=checkbox])", "fieldset:has(input[type=checkbox])",
                 "[class*=filter]", "[data-product-id]:not(article, :has(img))"].join(",");
export const BLOCKED = 0.06; // share of a footprint over important regions that counts as covering them

/** The rectangles of the page's important regions in view, plus any extra elements (the
 * products being discussed). A guessed region wider than half the screen is a page wrapper,
 * not a control: counting it would block both sides everywhere. */
export function importantRegions(extra = []) {
  const marked = document.querySelectorAll(MARKED);
  const guessed = !marked.length;
  return [...(guessed ? document.querySelectorAll(GUESSED) : marked), ...extra]
    .filter((e) => e.isConnected)
    .map((e) => e.getBoundingClientRect())
    .filter((r) => r.width && r.height && r.bottom > 0 && r.top < innerHeight && (!guessed || r.width < innerWidth / 2));
}

/** The share of a box that the regions cover (overlaps are counted once per region). */
export function covered(regions, box) {
  let area = 0;
  for (const r of regions) {
    area += Math.max(0, Math.min(r.right, box.right) - Math.max(r.left, box.left))
      * Math.max(0, Math.min(r.bottom, box.bottom) - Math.max(r.top, box.top));
  }
  return area / ((box.right - box.left) * (box.bottom - box.top) || 1);
}

export class Placement {
  constructor(widget, storeKey) {
    this.w = widget;
    this.storeKey = storeKey;
    const { panel, header, handle, pill, launcher } = widget.ui;
    this.panel = panel;
    this.x = null;
    try {
      const { center } = JSON.parse(localStorage.getItem(storeKey)) ?? {};
      if (Number.isFinite(center)) this.x = center;
    } catch { /* storage unavailable */ }
    widget.dataset.sheet = "half";
    for (const part of [header, handle]) part.addEventListener("pointerdown", (e) => this.grab(e));
    pill.addEventListener("pointerdown", (e) => this.grabPill(e));
    launcher.addEventListener("pointerdown", (e) => this.track(e, launcher));
    for (const part of [launcher, pill]) part.addEventListener("click", (e) => {
      if (this.suppressClick !== part || !e.detail) return;
      this.suppressClick = null;
      e.stopImmediatePropagation();
    }, true);
    header.addEventListener("dblclick", (e) => {
      if (this.movable && !e.target.closest("button")) this.reset();
    });
    panel.addEventListener("keydown", (e) => this.nudge(e));
    if (globalThis.visualViewport) {
      for (const type of ["resize", "scroll"]) visualViewport.addEventListener(type, () => this.keyboard());
      this.keyboard();
    }
    // An invisible box sized like a view (widget.css .probe): where it would sit, open or not.
    this.probe = Object.assign(document.createElement("div"), { className: "probe" });
    widget.shadowRoot.append(this.probe);
    this.apply();
  }

  /** The rectangle a view takes on one side of the screen, the launcher below it included. */
  footprint(view, side) {
    this.probe.dataset.view = view;
    const { left, right, top, bottom } = this.probe.getBoundingClientRect(); // laid out on the right
    const vw = document.documentElement.clientWidth;
    return side === "right" ? { left, right, top, bottom } : { left: vw - right, right: vw - left, top, bottom };
  }

  /** Where a view fits: the current side unless it covers the page's important regions and the
   * other side does not (hysteresis: a kept choice needs no improvement to stay). Null: neither. */
  fit(view, side, regions, limit = BLOCKED) {
    const other = side === "left" ? "right" : "left";
    if (covered(regions, this.footprint(view, side)) <= limit) return side;
    if (covered(regions, this.footprint(view, other)) <= limit) return other;
    return null;
  }

  get movable() {
    return !PHONE.matches;
  }

  /** After a manual move, automatic product docking must leave placement alone. */
  get moved() {
    return this.x !== null;
  }

  apply() {
    this.w.toggleAttribute("data-moved", this.moved);
    if (this.moved) this.w.style.setProperty("--va-x", `${this.x}px`);
    else this.w.style.removeProperty("--va-x");
    // Which half the dragged launcher is in: the greeting bubble opens toward the page's middle.
    if (this.moved) this.w.setAttribute("data-half", this.x < innerWidth / 2 ? "left" : "right");
    else this.w.removeAttribute("data-half");
  }

  /** Save a position in physical layout coordinates. The CSS clamp is non-destructive
   * on resize: a temporarily narrow viewport does not overwrite the visitor's spot. */
  place(x) {
    this.x = this.inViewport(x);
    this.apply();
  }

  inViewport(x) {
    const vv = globalThis.visualViewport;
    const visible = PHONE.matches && vv && Math.abs(vv.scale - 1) <= 0.01;
    const left = visible ? vv.offsetLeft : 0;
    const width = visible ? vv.width : document.documentElement.clientWidth;
    return clamp(x, left, left + width);
  }

  save() {
    try { localStorage.setItem(this.storeKey, JSON.stringify({ center: this.x })); }
    catch { /* placement still works for this page */ }
  }

  reset() {
    this.x = null;
    try { localStorage.removeItem(this.storeKey); } catch { /* storage unavailable */ }
    this.apply();
  }

  nudge(e) {
    const step = { ArrowLeft: -STEP, ArrowRight: STEP }[e.key];
    // In the text field Alt + arrows belong to the caret (word moves on a Mac).
    if (!e.altKey || !step || !this.movable || e.target.localName === "textarea" || this.w.dataset.view === "expanded") return;
    e.preventDefault();
    this.place(this.center(this.panel) + step);
    this.save();
  }

  center(box) {
    // Layout geometry ignores the launcher's hover transform and the panel's opening motion.
    return box.offsetLeft + box.offsetWidth / 2;
  }

  /** A horizontal drag moves the panel; a vertical drag on a phone sizes the sheet. */
  grab(e) {
    if (!PHONE.matches && this.w.dataset.view === "expanded") return; // the workspace stays centred
    const height = this.panel.offsetHeight;
    this.track(e, this.panel, {
      vertical: PHONE.matches,
      slide: (dy) => { this.panel.style.height = `${Math.max(0, height - dy)}px`; },
      finish: (axis, dy, cancelled, part) => {
        this.panel.style.height = "";
        if (cancelled) return;
        // A phone has no half sheet: a short swipe down goes back to the compact bar.
        if (axis === "y" && PHONE.matches) { if (dy > 80) this.w.fillScreen(false); }
        else if (axis === "y") this.snap(height - dy);
        else if (!axis && part === this.w.ui.handle)
          this.w.dataset.sheet = this.w.dataset.sheet === "full" ? "half" : "full";
      },
    });
  }

  /** The sheet settles at the nearest size: full, half, or the peek bar (minimised). */
  snap(height) {
    const vh = innerHeight;
    if (height < vh * 0.3) return this.w.minimise(true);
    this.w.dataset.sheet = height > vh * 0.78 ? "full" : "half";
  }

  /** The peek bar dragged up opens the sheet again (a tap does too: its click). */
  grabPill(e) {
    this.track(e, this.w.ui.pill, {
      vertical: PHONE.matches,
      finish: (axis, dy, cancelled) => {
        if (cancelled || axis !== "y") return;
        if (dy > 40 && PHONE.matches) return this.w.foldBar(); // swiped down: out of the way
        if (dy >= -40) return;
        if (PHONE.matches) return this.w.fillScreen(true); // the bar swiped up: the full-screen assistant
        this.w.dataset.sheet = -dy > innerHeight * 0.6 ? "full" : "half";
        this.w.minimise(false);
      },
    });
  }

  /** The side the widget sits on: the visitor's choice, else the site's, else the page's
   * reading side (a right-to-left page: left). */
  side(siteSide) {
    let kept;
    try { kept = localStorage.getItem(`${this.storeKey}:side`); } catch { /* storage unavailable */ }
    if (kept === "left" || kept === "right") return kept;
    if (siteSide === "left" || siteSide === "right") return siteSide;
    return document.documentElement.dir === "rtl" ? "left" : "right";
  }

  track(e, box, { vertical = false, slide, finish } = {}) {
    if (e.button !== 0 || !e.isPrimary) return;
    // A new press while a drag still tracks: that drag's release was lost (released outside the
    // window, a swallowed pointerup). It ends where it last moved, and this press starts fresh,
    // so the visitor's tap is not taken for the old drag's end (and its click not dropped).
    if (this.tracking) this.endTrack?.();
    if (this.tracking) return;
    const part = e.currentTarget;
    this.suppressClick = null;
    if (part !== this.w.ui.launcher && e.target.closest("button:not(.pill-open), input")) return;
    // A wider, edge-clamped panel must not re-anchor the launcher on the first move.
    // The launcher itself starts at its visible center so it always follows the grab.
    const anchor = box === this.w.ui.launcher || !this.moved ? this.center(box) : this.inViewport(this.x);
    const start = { x: e.clientX, y: e.clientY, anchor, saved: this.x };
    const pointer = e.pointerId;
    let axis;
    this.tracking = true;
    // Keep a compact tap aimed at its open button; capture still bubbles moves to the bar.
    const capture = e.target.closest(".pill-open") || part;
    capture.setPointerCapture(pointer);
    let last = e;
    const move = (m) => {
      if (m.pointerId !== pointer) return;
      last = m;
      const dx = m.clientX - start.x;
      const dy = m.clientY - start.y;
      if (!axis) {
        if ((vertical ? Math.max(Math.abs(dx), Math.abs(dy)) : Math.abs(dx)) < 6) return;
        axis = vertical && Math.abs(dy) > Math.abs(dx) ? "y" : "x";
        this.w.dataset.dragging = "";
      }
      if (axis === "x") this.place(start.anchor + dx);
      else slide?.(dy);
    };
    const up = (u) => {
      if (u.pointerId !== pointer) return;
      this.endTrack = null;
      const cancelled = u.type !== "pointerup";
      if (!cancelled) move(u);
      part.removeEventListener("pointermove", move);
      for (const type of ["pointerup", "pointercancel", "lostpointercapture"]) part.removeEventListener(type, up);
      this.tracking = false;
      delete this.w.dataset.dragging;
      if (axis && !cancelled) this.suppressClick = part;
      if (axis === "x") {
        if (cancelled) {
          this.x = start.saved;
          this.apply();
        } else this.save();
      }
      finish?.(axis, u.clientY - start.y, cancelled, part);
    };
    part.addEventListener("pointermove", move);
    for (const type of ["pointerup", "pointercancel", "lostpointercapture"]) part.addEventListener(type, up);
    this.endTrack = () => up({ pointerId: pointer, type: "pointerup", clientX: last.clientX, clientY: last.clientY });
  }

  /** Fit the phone sheet to what the visitor actually sees (the visual viewport): the on-screen
   * keyboard covers the bottom of the layout viewport, and a shop page wider than the screen
   * makes a phone browser widen its layout viewport, so `width: 100%` would push the sheet's
   * close button off the screen. A pinch zoom also shrinks the visual viewport; then nothing
   * is fitted (the visitor is looking at a detail of the page on purpose). */
  keyboard() {
    const vv = visualViewport;
    const zoomed = Math.abs(vv.scale - 1) > 0.01;
    const covered = zoomed ? 0 : Math.max(0, innerHeight - vv.height - vv.offsetTop);
    this.w.style.setProperty("--va-kb", `${Math.round(covered)}px`);
    for (const [name, value] of [["--va-vvh", vv.height], ["--va-vvw", vv.width], ["--va-vvl", vv.offsetLeft]]) {
      if (zoomed) this.w.style.removeProperty(name);
      else this.w.style.setProperty(name, `${Math.round(value)}px`);
    }
  }
}
