/** The studio look's voice visual: drawn around the white disc (which sits on top, so the
 * centre stays clear), from real levels only. The speaker sets the colour: the assistant in
 * orange (its playback level), the visitor in white (the microphone). Thinking is a slow arc
 * with no level; muted or failed is a still, dim ring. Frames run only between start and stop. */
const ORANGE = [255, 89, 23];
const WHITE = [236, 234, 230];
const TICKS = 64;
const DISC = 30; // the disc's radius in CSS px

export class Visualizer {
  /** @param centre () => {x, y} in CSS px within the canvas (the disc's centre). */
  constructor(canvas, levels, state, reduceMotion, kind = "ring", centre = null) {
    this.canvas = canvas;
    this.ctx = canvas.getContext("2d");
    this.levels = levels;
    this.state = state;
    this.reduce = reduceMotion;
    this.kind = kind;
    this.centre = centre;
    this.level = 0;
    this.frame = 0;
    this.last = 0;
    // A fixed seed per tick, so the radial shape varies smoothly rather than flickering.
    this.seeds = Array.from({ length: TICKS }, (_, i) => [Math.sin(i * 12.9898) * 43758.5453 % 1, (i * 0.618) % 1]);
  }

  set kind(value) { this._kind = value === "radial" ? "radial" : "ring"; }
  get kind() { return this._kind; }

  start() {
    if (this.frame) return;
    const tick = (now) => {
      this.frame = requestAnimationFrame(tick);
      if (this.reduce && now - this.last < 250) return; // about 4 fps
      this.last = now;
      this.draw(now / 1000);
    };
    this.frame = requestAnimationFrame(tick);
  }

  stop() {
    cancelAnimationFrame(this.frame);
    this.frame = 0;
    this.level = 0;
  }

  /** The active speaker and its level: the assistant while it speaks, else the visitor. */
  speaker() {
    const phase = this.state();
    const { mic = 0, agent = 0 } = this.levels() || {};
    return phase === "speaking" ? { who: "agent", rms: agent } : { who: "visitor", rms: mic };
  }

  draw(t) {
    const c = this.canvas, dpr = window.devicePixelRatio || 1;
    const w = c.clientWidth, h = c.clientHeight;
    if (!w || !h) return;
    if (c.width !== Math.round(w * dpr) || c.height !== Math.round(h * dpr)) {
      c.width = Math.round(w * dpr);
      c.height = Math.round(h * dpr);
    }
    const g = this.ctx;
    g.setTransform(dpr, 0, 0, dpr, 0, 0);
    g.clearRect(0, 0, w, h);
    const { x, y } = this.centre?.() ?? { x: w / 2, y: h / 2 };
    const phase = this.state();
    const host = c.getRootNode().host;
    const still = !!host?.hasAttribute("data-muted") || phase === "error";

    const { who, rms } = this.speaker();
    const target = still || phase === "thinking" ? 0 : Math.min(1, rms * 8);
    // Fast attack, slow release: the ring jumps with a word and settles after it.
    this.level += (target - this.level) * (target > this.level ? 0.5 : 0.08);
    const lv = this.level;
    const rgb = who === "agent" ? ORANGE : WHITE;
    const col = (a, c2 = rgb) => `rgb(${c2[0]} ${c2[1]} ${c2[2]} / ${a})`;
    const r0 = DISC + 6;

    if (still) {
      g.lineWidth = 2;
      g.strokeStyle = col(0.25, WHITE);
      g.beginPath(); g.arc(x, y, r0, 0, Math.PI * 2); g.stroke();
      return;
    }
    if (phase === "thinking") {
      g.lineWidth = 2;
      g.strokeStyle = col(0.2, WHITE);
      g.beginPath(); g.arc(x, y, r0, 0, Math.PI * 2); g.stroke();
      const a = this.reduce ? 0 : t * 1.4;
      g.strokeStyle = col(0.95, ORANGE);
      g.lineCap = "round";
      g.beginPath(); g.arc(x, y, r0, a, a + Math.PI * 0.6); g.stroke();
      return;
    }
    if (this.kind === "radial") return this.radial(g, x, y, r0, lv, t, rgb, col);
    this.ring(g, x, y, r0, lv, col);
  }

  ring(g, x, y, r0, lv, col) {
    g.lineWidth = 2.5;
    g.strokeStyle = col(0.95);
    g.shadowColor = col(0.6);
    g.shadowBlur = 8 + lv * 16;
    g.beginPath(); g.arc(x, y, r0 + lv * 4, 0, Math.PI * 2); g.stroke();
    g.shadowBlur = 0;
    g.lineWidth = 1.5;
    for (const [k, a] of [[1, 0.35], [2, 0.16]]) {
      g.strokeStyle = col(a * (0.4 + lv));
      g.beginPath(); g.arc(x, y, r0 + k * (9 + lv * 14), 0, Math.PI * 2); g.stroke();
    }
  }

  radial(g, x, y, r0, lv, t, rgb, col) {
    const drift = this.reduce ? 0 : t * 0.6;
    g.lineCap = "round";
    g.lineWidth = 2;
    for (let i = 0; i < TICKS; i++) {
      const [s, p] = this.seeds[i];
      const n = 0.5 + 0.5 * Math.sin(drift + s * 9 + p * 6.283) * Math.cos(drift * 0.7 + i * 0.35);
      const len = 3 + lv * (6 + 26 * n);
      const ang = (i / TICKS) * Math.PI * 2;
      const cos = Math.cos(ang), sin = Math.sin(ang);
      const grad = g.createLinearGradient(x + cos * r0, y + sin * r0, x + cos * (r0 + len), y + sin * (r0 + len));
      grad.addColorStop(0, col(0.95));
      grad.addColorStop(1, col(0.3, rgb === ORANGE ? WHITE : ORANGE));
      g.strokeStyle = grad;
      g.beginPath();
      g.moveTo(x + cos * r0, y + sin * r0);
      g.lineTo(x + cos * (r0 + len), y + sin * (r0 + len));
      g.stroke();
    }
  }
}
