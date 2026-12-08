// Where the panel sits.
//
// A phone: a bottom sheet, half or full height, dragged by its handle or its header; dragged
// low it drops to the peek bar (the widget's minimised state), and the peek bar dragged up
// brings it back. It stays above the on-screen keyboard (visualViewport).
// Wider screens: the panel is dragged by its header (not its buttons) or moved with Alt +
// arrow keys, always kept inside the viewport; the spot is kept per site, and a double click
// on the header puts it back in its corner. Until the visitor moves it, the widget may still
// dock it away from highlighted products.
//
// The launcher is dragged sideways to the other edge of the screen: launcher, bar and panel
// all sit on that side (data-side, physical: switching Arabic/English never moves them).
// The side and the panel's spot are kept per site, not per language.
//
// Only the launcher, the handle, the header and the peek bar take pointer drags (touch-action: none on
// them), so the page's own scrolling and the conversation's never compete with a drag.

const STEP = 24; // px per Alt + arrow
const MARGIN = 8; // px kept between the panel and the viewport's edge
const PHONE = matchMedia("(max-width: 640px)");

const clamp = (v, lo, hi) => Math.min(Math.max(v, lo), Math.max(lo, hi));

export class Placement {
  constructor(widget, storeKey) {
    this.w = widget;
    this.storeKey = storeKey;
    const { panel, header, handle, pill } = widget.ui;
    this.panel = panel;
    widget.dataset.sheet = "half";
    for (const part of [header, handle]) part.addEventListener("pointerdown", (e) => this.grab(e));
    pill.addEventListener("pointerdown", (e) => this.grabPill(e));
    widget.ui.launcher.addEventListener("pointerdown", (e) => this.grabLauncher(e));
    header.addEventListener("dblclick", (e) => {
      if (this.movable && !e.target.closest("button")) this.reset();
    });
    panel.addEventListener("keydown", (e) => this.nudge(e));
    addEventListener("resize", () => this.apply());
    PHONE.addEventListener("change", () => this.apply());
    if (globalThis.visualViewport) {
      for (const type of ["resize", "scroll"]) visualViewport.addEventListener(type, () => this.keyboard());
      this.keyboard();
    }
  }

  get movable() {
    return !PHONE.matches;
  }

  get saved() {
    try {
      const pos = JSON.parse(localStorage.getItem(this.storeKey));
      return Number.isFinite(pos?.x) && Number.isFinite(pos?.y) ? pos : null;
    } catch {
      return null;
    }
  }

  /** The visitor placed the panel themselves (then nothing moves it for them). */
  get moved() {
    return this.movable && !!this.saved;
  }

  /** Called when the panel opens: its saved spot (clamped to this viewport) or its corner. */
  restore() {
    this.apply();
  }

  apply() {
    if (PHONE.matches) this.w.ui.pill.style.inset = "";
    const pos = this.moved ? this.saved : null;
    this.w.toggleAttribute("data-moved", !!pos);
    if (!pos) this.panel.style.inset = "";
    else this.place(pos.x);
  }

  /** Wider screens: the panel moves only sideways; it stays docked above the bottom edge
   * (CSS sets its bottom) and is anchored on the widget's side, so it grows away from that
   * edge (expanding on the right grows leftwards). y is kept in storage only for old spots. */
  place(x) {
    const r = this.panel.getBoundingClientRect();
    if (!r.width) return; // hidden: placed when it opens
    const left = clamp(x, MARGIN, innerWidth - r.width - MARGIN);
    const s = this.panel.style;
    s.inset = "";
    if (this.w.dataset.side === "left") s.left = `${Math.round(left)}px`;
    else s.right = `${Math.round(innerWidth - left - r.width)}px`;
  }

  save() {
    const r = this.panel.getBoundingClientRect();
    localStorage.setItem(this.storeKey, JSON.stringify({ x: Math.round(r.left), y: Math.round(r.top) }));
    this.w.toggleAttribute("data-moved", true);
  }

  reset() {
    localStorage.removeItem(this.storeKey);
    localStorage.removeItem(`${this.storeKey}:side`);
    this.apply();
  }

  nudge(e) {
    const step = { ArrowLeft: [-STEP, 0], ArrowRight: [STEP, 0] }[e.key];
    // In the text field Alt + arrows belong to the caret (word moves on a Mac).
    if (!e.altKey || !step || !this.movable || e.target.localName === "textarea") return;
    e.preventDefault();
    const r = this.panel.getBoundingClientRect();
    this.place(r.left + step[0]);
    this.save();
  }

  /** A drag on the handle or the header: the sheet's height on a phone, else the panel. */
  grab(e) {
    if (e.button !== 0 || e.target.closest("button")) return;
    const part = e.currentTarget;
    const start = { x: e.clientX, y: e.clientY };
    const r = this.panel.getBoundingClientRect();
    const phone = PHONE.matches;
    let dragged = false;
    part.setPointerCapture(e.pointerId);
    const move = (m) => {
      const dx = m.clientX - start.x;
      const dy = m.clientY - start.y;
      if (!dragged && Math.hypot(dx, dy) < 5) return; // a tap, not a drag
      dragged = true;
      this.w.dataset.dragging = "";
      if (phone) this.panel.style.height = `${Math.max(0, r.height - dy)}px`;
      else this.place(r.left + dx);
    };
    const up = (u) => {
      part.removeEventListener("pointermove", move);
      part.removeEventListener("pointerup", up);
      part.removeEventListener("pointercancel", up);
      delete this.w.dataset.dragging;
      if (!phone) return dragged && this.save();
      this.panel.style.height = "";
      if (dragged) this.snap(r.height - (u.clientY - start.y));
      else if (part === this.w.ui.handle) this.w.dataset.sheet = this.w.dataset.sheet === "full" ? "half" : "full";
    };
    part.addEventListener("pointermove", move);
    part.addEventListener("pointerup", up);
    part.addEventListener("pointercancel", up);
  }

  /** The sheet settles at the nearest size: full, half, or the peek bar (minimised). */
  snap(height) {
    const vh = innerHeight;
    if (height < vh * 0.3) return this.w.minimise(true);
    this.w.dataset.sheet = height > vh * 0.78 ? "full" : "half";
  }

  /** The peek bar dragged up opens the sheet again (a tap does too: its click). */
  grabPill(e) {
    if (!PHONE.matches || e.button !== 0) return;
    const pill = e.currentTarget;
    const startY = e.clientY;
    pill.setPointerCapture(e.pointerId);
    const up = (u) => {
      pill.removeEventListener("pointerup", up);
      pill.removeEventListener("pointercancel", up);
      if (startY - u.clientY > 40) {
        this.w.dataset.sheet = startY - u.clientY > innerHeight * 0.6 ? "full" : "half";
        this.w.minimise(false);
      }
    };
    pill.addEventListener("pointerup", up);
    pill.addEventListener("pointercancel", up);
  }

  /** The pill sits at the panel's lower corner on the widget's side (a phone: the CSS peek bar). */
  pinPill(pill) {
    if (PHONE.matches) return void (pill.style.inset = "");
    const r = this.panel.getBoundingClientRect();
    const bottom = `${Math.round(innerHeight - r.bottom)}px`;
    pill.style.inset = this.w.dataset.side === "left"
      ? `auto auto ${bottom} ${Math.round(r.left)}px`
      : `auto ${Math.round(innerWidth - r.right)}px ${bottom} auto`;
  }

  /** The side the widget sits on: the visitor's choice, else the site's, else the page's
   * reading side (a right-to-left page: left). */
  side(siteSide) {
    const kept = localStorage.getItem(`${this.storeKey}:side`);
    if (kept === "left" || kept === "right") return kept;
    if (siteSide === "left" || siteSide === "right") return siteSide;
    return document.documentElement.dir === "rtl" ? "left" : "right";
  }

  /** True once after a drag, so the click that ends it does not open the panel. */
  dragged() {
    const was = this.wasDragged;
    this.wasDragged = false;
    return was;
  }

  /** The launcher follows a sideways drag; let go, it settles on the nearer edge. */
  grabLauncher(e) {
    if (e.button !== 0) return;
    const launcher = e.currentTarget;
    const startX = e.clientX;
    let moved = false;
    launcher.setPointerCapture(e.pointerId);
    const move = (m) => {
      const dx = m.clientX - startX;
      if (!moved && Math.abs(dx) < 8) return;
      moved = true;
      launcher.style.transform = `translateX(${dx}px)`;
      launcher.style.transition = "none";
    };
    const up = (u) => {
      launcher.removeEventListener("pointermove", move);
      launcher.removeEventListener("pointerup", up);
      launcher.removeEventListener("pointercancel", up);
      launcher.style.transform = launcher.style.transition = "";
      if (!moved) return;
      this.wasDragged = true;
      const side = u.clientX < innerWidth / 2 ? "left" : "right";
      localStorage.setItem(`${this.storeKey}:side`, side);
      if (side !== this.w.dataset.side) localStorage.removeItem(this.storeKey); // the old spot was on the other side
      this.w.dataset.side = side;
      this.apply();
    };
    launcher.addEventListener("pointermove", move);
    launcher.addEventListener("pointerup", up);
    launcher.addEventListener("pointercancel", up);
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
