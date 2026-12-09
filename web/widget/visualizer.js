/** The studio look's voice visual: drawn around the white disc (which sits on top, so the
 * centre stays clear), from real levels only. The speaker sets the colour: the assistant in
 * orange (its playback level), the visitor in white (the microphone). Thinking is a slow arc
 * with no level; muted or failed is a still, dim ring. Frames run only between start and stop.
 * A look on a light surface names its own colours in CSS (see restyle). */
const ORANGE = [255, 89, 23];
const WHITE = [236, 234, 230];
const TICKS = 64;
const DISC = 30; // the disc's radius in CSS px, unless the centre callback gives its own (r)

export class Visualizer {
  /** @param centre () => {x, y, r?} in CSS px within the canvas (the disc's centre and radius). */
  constructor(canvas, levels, state, reduceMotion, kind = "ring", centre = null) {
    this.canvas = canvas;
    this.ctx = canvas.getContext("2d");
    this.levels = levels;
    this.state = state;
    this.reduce = reduceMotion;
    this.kind = kind;
    this.centre = centre;
    this.level = 0;
    this.wave = 0; // the wave's own level: attack ~120 ms, release ~400 ms
    this.prev = 0;
    this.frame = 0;
    this.agent = ORANGE;
    this.visitor = WHITE;
    this.glow = 0;
    this.last = 0;
    // A fixed seed per tick, so the radial shape varies smoothly rather than flickering.
    this.seeds = Array.from({ length: TICKS }, (_, i) => [Math.sin(i * 12.9898) * 43758.5453 % 1, (i * 0.618) % 1]);
  }

  /** The colours from the canvas's CSS: --va-viz-agent and --va-viz-visitor as "r g b",
   * --va-viz-glow as a blur in px (0: none). Read when the stage moves, not every frame. */
  restyle() {
    const css = getComputedStyle(this.canvas);
    const rgb = (name, fallback) => {
      const v = css.getPropertyValue(name).trim().split(/\s+/).map(Number);
      return v.length === 3 && v.every(Number.isFinite) ? v : fallback;
    };
    this.agent = rgb("--va-viz-agent", ORANGE);
    this.visitor = rgb("--va-viz-visitor", WHITE);
    this.glow = parseFloat(css.getPropertyValue("--va-viz-glow")) || 0;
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
    this.wave = 0;
    this.prev = 0;
  }

  /** The active speaker and its level: the assistant while it speaks, else the visitor. */
  speaker(phase) {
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
    const { x, y, r } = this.centre?.() ?? { x: w / 2, y: h / 2 };
    const phase = this.state();
    const host = c.getRootNode().host;
    const still = phase === "error" || (phase !== "speaking" && host?.hasAttribute("data-muted"));

    const { who, rms } = this.speaker(phase);
    const target = still || phase === "thinking" ? 0 : Math.min(1, rms * 8);
    // Fast attack, slow release: the ring jumps with a word and settles after it.
    this.level += (target - this.level) * (target > this.level ? 0.5 : 0.08);
    const lv = this.level;
    const rgb = who === "agent" ? this.agent : this.visitor;
    const col = (a, c2 = rgb) => `rgb(${c2[0]} ${c2[1]} ${c2[2]} / ${a})`;
    const r0 = (r || DISC) + 6;
    this.scale = r0 / (DISC + 6); // a smaller disc (the workspace console) keeps its rings close

    // Time-based smoothing, so the wave rises with speech and settles slowly at any frame rate.
    const dt = this.prev ? Math.min(0.25, t - this.prev) : 0;
    this.prev = t;
    this.wave += (target - this.wave) * (1 - Math.exp(-dt / (target > this.wave ? 0.12 : 0.4)));
    this.waves(g, w, y, t, still ? 0 : this.wave, still ? 0.3 : phase === "thinking" ? 0.5 : 1);

    if (still) {
      g.lineWidth = 2;
      g.strokeStyle = col(0.25, this.visitor);
      g.beginPath(); g.arc(x, y, r0, 0, Math.PI * 2); g.stroke();
      return;
    }
    if (phase === "thinking") {
      g.lineWidth = 2;
      g.strokeStyle = col(0.2, this.visitor);
      g.beginPath(); g.arc(x, y, r0, 0, Math.PI * 2); g.stroke();
      const a = this.reduce ? 0 : t * 1.4;
      g.strokeStyle = col(0.95, this.agent);
      g.lineCap = "round";
      g.beginPath(); g.arc(x, y, r0, a, a + Math.PI * 0.6); g.stroke();
      return;
    }
    if (this.kind === "radial") return this.radial(g, x, y, r0, lv, rgb, col);
    this.ring(g, x, y, r0, lv, col);
  }

  /** The orange lines across the stage: one main line and a faint second, each a filled ribbon
   * that is thick in the middle and thins to nothing at both edges (a sin² envelope). About 1.5
   * periods across the width with a slow drift; near flat at silence, rising with the level. */
  waves(g, w, y, t, lv, alpha) {
    const drift = this.reduce ? 0 : t;
    const lines = [[1, 0, 1, 0.95], [-0.6, 2.1, 0.6, 0.35]]; // [direction/scale, phase, width, opacity]
    const N = 96;
    const [cr, cg, cb] = this.agent;
    g.shadowColor = `rgb(${cr} ${cg} ${cb} / 0.55)`;
    g.shadowBlur = this.glow;
    for (const [k, ph, wid, op] of lines) {
      const amp = (6 + lv * 26) * Math.abs(k); // a visible wave even at rest
      const dir = Math.sign(k);
      const top = [], bot = [];
      for (let i = 0; i <= N; i++) {
        const u = i / N, env = Math.sin(Math.PI * u) ** 2;
        const breathe = this.reduce ? 1 : 1 + 0.3 * Math.sin(drift * 1.6 + ph);
        const yy = y + dir * amp * breathe * env * Math.sin(u * Math.PI * 3 + ph + drift * 1.4 * dir);
        const half = (0.3 + (1.1 + lv * 0.9) * wid) * env;
        top.push([u * w, yy - half]);
        bot.push([u * w, yy + half]);
      }
      g.fillStyle = `rgb(${cr} ${cg} ${cb} / ${op * alpha})`;
      g.beginPath();
      top.forEach(([px, py], i) => (i ? g.lineTo(px, py) : g.moveTo(px, py)));
      for (let i = bot.length - 1; i >= 0; i--) g.lineTo(bot[i][0], bot[i][1]);
      g.closePath();
      g.fill();
    }
    g.shadowBlur = 0;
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
      g.beginPath(); g.arc(x, y, r0 + k * (9 + lv * 14) * this.scale, 0, Math.PI * 2); g.stroke();
    }
  }

  radial(g, x, y, r0, lv, rgb, col) {
    g.lineCap = "round";
    g.lineWidth = 2;
    for (let i = 0; i < TICKS; i++) {
      const [s, p] = this.seeds[i];
      const n = 0.5 + 0.5 * Math.sin(s * 9 + p * 6.283) * Math.cos(i * 0.35);
      const len = 3 + lv * (6 + 26 * n);
      const ang = (i / TICKS) * Math.PI * 2;
      const cos = Math.cos(ang), sin = Math.sin(ang);
      const grad = g.createLinearGradient(x + cos * r0, y + sin * r0, x + cos * (r0 + len), y + sin * (r0 + len));
      grad.addColorStop(0, col(0.95));
      grad.addColorStop(1, col(0.3, rgb === this.agent ? this.visitor : this.agent));
      g.strokeStyle = grad;
      g.beginPath();
      g.moveTo(x + cos * r0, y + sin * r0);
      g.lineTo(x + cos * (r0 + len), y + sin * (r0 + len));
      g.stroke();
    }
  }
}
