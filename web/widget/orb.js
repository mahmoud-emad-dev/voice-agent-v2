// The voice stage: an orb drawn on a canvas that moves with real audio, the visitor's
// microphone while they speak and the agent's voice while it answers (levels the voice link
// measures; nothing here is faked).
//
// The orb is a lit sphere: a core of three colours (the accent, cyan and pink) that turns
// slowly, a sheen sweeping across it and a glint, inside thin halo rings. Listening turns the
// core cyan and sends ripples out with the visitor's voice; speaking swells it with the
// agent's voice; thinking or connecting makes its edge morph and its sheen spin faster.
// Interrupted: a bright ring closes in on it (the agent stopped for the visitor). Reconnecting:
// an arc runs round it. Voice off: it breathes, with a microphone drawn on it (a tap starts
// voice); when voice failed the stylesheet dims it.
//
// It draws only while it is shown (voice on, or the orb look's idle orb, with the panel open).
// With reduced motion it does not move on its own: it redraws a few times a second and only
// its size follows the level.

const POINTS = 96;
const TAU = Math.PI * 2;
const CYAN = "#22d3ee";
const PINK = "#f472b6";
const LISTEN = "#0891b2";

export class Orb {
  /** `levels()`: {mic, agent} RMS levels now; `state()`: the widget's phase ("listening", ...);
   * `face()`: true while a face is shown on the orb (then no microphone icon is drawn). */
  constructor(canvas, levels, state, reduceMotion, face = () => false) {
    this.canvas = canvas;
    this.levels = levels;
    this.state = state;
    this.face = face;
    this.reduceMotion = reduceMotion;
    this.level = 0; // smoothed 0..1
    this.listen = 0; // 0..1: how far the core has turned to the listening colours
    this.ripples = []; // [born at, strength]: rings sent out by loud moments
    this.cutAt = null; // when the last interruption began (its ring's start)
    this.running = false;
  }

  start() {
    if (this.running) return;
    this.running = true;
    const tick = (now) => {
      if (!this.running) return;
      this.draw(now / 1000);
      if (this.reduceMotion) this.timer = setTimeout(() => tick(performance.now()), 250);
      else this.frame = requestAnimationFrame(tick);
    };
    tick(performance.now());
  }

  stop() {
    this.running = false;
    cancelAnimationFrame(this.frame);
    clearTimeout(this.timer);
    this.level = 0;
    this.ripples = [];
  }

  draw(t) {
    const canvas = this.canvas;
    const ratio = Math.min(2, devicePixelRatio || 1);
    const w = canvas.clientWidth;
    const h = canvas.clientHeight;
    if (!w || !h) return;
    if (canvas.width !== Math.round(w * ratio) || canvas.height !== Math.round(h * ratio)) {
      canvas.width = Math.round(w * ratio);
      canvas.height = Math.round(h * ratio);
    }
    const ctx = canvas.getContext("2d");
    ctx.setTransform(ratio, 0, 0, ratio, 0, 0);
    ctx.clearRect(0, 0, w, h);

    const state = this.state();
    const idle = !state || ["idle", "launcher", "error", "text-fallback"].includes(state);
    const speaking = state === "speaking";
    const busy = state === "opening" || state === "reconnecting" || state === "thinking";
    const listening = state === "listening" || state === "hearing" || state === "interrupted";
    const motion = this.reduceMotion ? 0 : 1;
    const { mic = 0, agent = 0 } = this.levels() || {};
    // Speech RMS is small (0.02-0.2): a curve that makes quiet speech visible without
    // pinning loud speech at the top. Voice off: the orb only breathes.
    const target = idle ? 0.06 * (1 + Math.sin(t * 1.6)) * motion
      : Math.min(1, Math.sqrt(Math.max(0, (speaking ? agent : mic) - 0.004)) * 2.6);
    const k = target > this.level ? 0.35 : 0.08; // fast attack, slow release
    this.level += (target - this.level) * (this.reduceMotion ? 1 : k);
    this.listen += ((listening ? 1 : 0) - this.listen) * (this.reduceMotion ? 1 : 0.06);
    const level = this.level;

    const style = getComputedStyle(canvas);
    const accent = style.getPropertyValue("--va-accent").trim() || "#4f46e5";
    const cx = w / 2;
    const cy = h * 0.4;
    const base = Math.min(w, h) * 0.17;
    const r0 = base * (1 + level * 0.22);

    // Ripples: a loud moment sends a ring out (listening and speaking).
    if (motion && !idle && !busy && level > 0.35 && (!this.ripples.length || t - this.ripples.at(-1)[0] > 0.45)) {
      this.ripples.push([t, level]);
    }
    this.ripples = this.ripples.filter(([born]) => t - born < 1.6);
    for (const [born, strength] of this.ripples) {
      const age = (t - born) / 1.6;
      ctx.beginPath();
      ctx.arc(cx, cy, r0 * (1.05 + age * 0.9), 0, TAU);
      ctx.strokeStyle = rgba(this.listen > 0.5 ? CYAN : accent, (1 - age) * 0.5 * strength);
      ctx.lineWidth = 1.5;
      ctx.stroke();
    }
    // Interrupted: one bright ring closing in, over 0.7 s (with reduced motion: held still).
    if (state === "interrupted") this.cutAt ??= t;
    else this.cutAt = null;
    if (this.cutAt !== null) {
      const age = motion ? Math.min(1, (t - this.cutAt) / 0.7) : 0.5;
      ctx.beginPath();
      ctx.arc(cx, cy, r0 * (1.7 - age * 0.6), 0, TAU);
      ctx.strokeStyle = rgba("#ffffff", 0.85 * (1 - age * 0.7));
      ctx.lineWidth = 3;
      ctx.stroke();
    }
    // Reconnecting: an arc running round the orb, the way a spinner does.
    if (state === "reconnecting") {
      const a = t * 4 * motion;
      ctx.beginPath();
      ctx.arc(cx, cy, r0 * 1.32, a, a + TAU * 0.28);
      ctx.strokeStyle = rgba(accent, 0.9);
      ctx.lineWidth = 3;
      ctx.lineCap = "round";
      ctx.stroke();
    }
    // Three thin halos that open with the voice.
    for (const [spread, color] of [[0.18, CYAN], [0.32, accent], [0.5, PINK]]) {
      ctx.beginPath();
      ctx.arc(cx, cy, r0 * (1.12 + level * spread), 0, TAU);
      ctx.strokeStyle = rgba(color, 0.14 + level * 0.4);
      ctx.lineWidth = 1.5;
      ctx.stroke();
    }

    // The sphere's outline: round, rippling a little with the voice; morphing while busy.
    const wobble = busy ? 0.06 : 0.012 + level * 0.05;
    ctx.save();
    ctx.beginPath();
    for (let i = 0; i <= POINTS; i++) {
      const a = (i / POINTS) * TAU;
      const ripple = Math.sin(a * 3 + t * 2.1 * motion) * 0.5 + Math.sin(a * 5 - t * 1.7 * motion) * 0.3
        + Math.sin(a * 2 + t * 0.9 * motion) * 0.2;
      const r = r0 * (1 + ripple * wobble * motion);
      if (i === 0) ctx.moveTo(cx + Math.cos(a) * r, cy + Math.sin(a) * r);
      else ctx.lineTo(cx + Math.cos(a) * r, cy + Math.sin(a) * r);
    }
    ctx.closePath();
    ctx.shadowColor = rgba(this.listen > 0.5 ? CYAN : accent, 0.6);
    ctx.shadowBlur = 24 + level * 50;
    ctx.fillStyle = mix(accent, LISTEN, this.listen);
    ctx.fill();
    ctx.shadowBlur = 0;
    ctx.clip();

    // The core: colour spots that turn slowly (faster while busy).
    const spin = t * (busy ? 1.6 : 0.45) * motion;
    const spot = (angle, dist, color, size, alpha) => {
      const x = cx + Math.cos(angle) * r0 * dist;
      const y = cy + Math.sin(angle) * r0 * dist;
      const g = ctx.createRadialGradient(x, y, 0, x, y, r0 * size);
      g.addColorStop(0, rgba(color, alpha));
      g.addColorStop(1, rgba(color, 0));
      ctx.fillStyle = g;
      ctx.fillRect(cx - r0 * 1.2, cy - r0 * 1.2, r0 * 2.4, r0 * 2.4);
    };
    spot(spin + 0.8, 0.45, this.listen > 0.5 ? "#67e8f9" : CYAN, 1.0, 0.85);
    spot(spin + 2.6, 0.5, this.listen > 0.5 ? accent : PINK, 0.95, 0.95);
    spot(-spin * 0.7 + 4.2, 0.35, mix(accent, "#ffffff", 0.15), 0.8, 0.5 + level * 0.3);
    // Shade at the bottom: a sphere, not a disc.
    const shade = ctx.createRadialGradient(cx, cy - r0 * 0.3, r0 * 0.4, cx, cy, r0 * 1.15);
    shade.addColorStop(0, "rgba(0,0,0,0)");
    shade.addColorStop(1, "rgba(0,0,0,0.38)");
    ctx.fillStyle = shade;
    ctx.fillRect(cx - r0 * 1.2, cy - r0 * 1.2, r0 * 2.4, r0 * 2.4);
    // The sheen: a band of light sweeping round.
    ctx.translate(cx, cy);
    ctx.rotate(-t * (busy ? 3.2 : 0.9) * motion);
    const sheen = ctx.createLinearGradient(-r0, 0, r0, 0);
    sheen.addColorStop(0.45, "rgba(255,255,255,0)");
    sheen.addColorStop(0.62, "rgba(255,255,255,0.22)");
    sheen.addColorStop(0.75, "rgba(255,255,255,0)");
    ctx.fillStyle = sheen;
    ctx.fillRect(-r0 * 1.3, -r0 * 1.3, r0 * 2.6, r0 * 2.6);
    ctx.restore();
    // The glint, top left.
    const gx = cx - r0 * 0.36;
    const gy = cy - r0 * 0.42;
    const glint = ctx.createRadialGradient(gx, gy, 0, gx, gy, r0 * 0.3);
    glint.addColorStop(0, "rgba(255,255,255,0.8)");
    glint.addColorStop(1, "rgba(255,255,255,0)");
    ctx.fillStyle = glint;
    ctx.beginPath();
    ctx.arc(gx, gy, r0 * 0.3, 0, TAU);
    ctx.fill();

    if (idle && !this.face()) micIcon(ctx, cx, cy + r0 * 0.05, r0 * 0.5);
  }
}

/** A microphone, white, centred at (x, y), `s` high. */
function micIcon(ctx, x, y, s) {
  ctx.save();
  ctx.strokeStyle = "rgba(255,255,255,0.95)";
  ctx.lineWidth = Math.max(1.5, s * 0.11);
  ctx.lineCap = "round";
  ctx.shadowColor = "rgba(0,0,0,0.35)";
  ctx.shadowBlur = 4;
  const bw = s * 0.36;
  ctx.beginPath();
  ctx.roundRect(x - bw / 2, y - s * 0.62, bw, s * 0.72, bw / 2);
  ctx.stroke();
  ctx.beginPath();
  ctx.arc(x, y - s * 0.12, s * 0.38, 0.1 * Math.PI, 0.9 * Math.PI);
  ctx.moveTo(x, y + s * 0.26);
  ctx.lineTo(x, y + s * 0.45);
  ctx.stroke();
  ctx.restore();
}

/** Colour `a` mixed towards `b` by `p` (0..1), as rgb(). */
function mix(a, b, p) {
  const ca = rgb(a);
  const cb = rgb(b);
  if (!ca || !cb) return a;
  const q = Math.max(0, Math.min(1, p));
  return `rgb(${ca.map((v, i) => Math.round(v + (cb[i] - v) * q)).join(",")})`;
}

/** Any CSS colour at opacity `alpha`. */
function rgba(color, alpha) {
  const c = rgb(color);
  return c ? `rgba(${c[0]},${c[1]},${c[2]},${Math.max(0, Math.min(1, alpha)).toFixed(3)})` : color;
}

let probe;
function rgb(color) {
  // Any CSS colour a host sets, normalized by the canvas itself ("#rrggbb" when opaque).
  probe ??= document.createElement("canvas").getContext("2d");
  probe.fillStyle = "#000000";
  probe.fillStyle = color;
  const m = /^#([0-9a-f]{6})$/i.exec(probe.fillStyle);
  return m ? [0, 2, 4].map((i) => parseInt(m[1].slice(i, i + 2), 16)) : null;
}
