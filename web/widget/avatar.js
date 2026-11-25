// The assistant's face: a young Saudi man in a red shemagh, drawn as SVG and moved by code
// (no images, no 3D, no model). It sits over the voice orb: lips follow the agent's voice,
// eyes blink and look around, and the expression follows the voice state.
//
// Same shape as the Orb: `levels()` gives {mic, agent} (RMS, plus `bands` {low, mid, high}
// when the caller has a spectrum), `state()` the widget's phase. With reduced motion the face
// keeps its expressions and its mouth but does not sway, wander or nod.

const clamp = (v, a = 0, b = 1) => Math.min(b, Math.max(a, v));
const lerp = (a, b, k) => a + (b - a) * k;

// Expression per state: smile -1..1, brow raise -1..1, furrow/squint 0..1, gaze -1..1, tilt deg.
const MOODS = {
  idle: { smile: 0.35, brow: 0.05, furrow: 0, squint: 0.08, gx: 0, gy: 0, tilt: 0 },
  listening: { smile: 0.25, brow: 0.4, furrow: 0, squint: 0, gx: 0, gy: 0, tilt: 3 },
  thinking: { smile: -0.05, brow: 0.15, furrow: 0.55, squint: 0.15, gx: 0.6, gy: -0.75, tilt: -3 },
  speaking: { smile: 0.3, brow: 0.15, furrow: 0, squint: 0.05, gx: 0, gy: 0, tilt: 0 },
  happy: { smile: 1, brow: 0.3, furrow: 0, squint: 0.5, gx: 0, gy: 0, tilt: 2 },
};
// The widget's phases, as moods.
const MOOD_OF = { launcher: "idle", error: "idle", "text-fallback": "idle", opening: "thinking",
                  reconnecting: "thinking", hearing: "listening", interrupted: "listening" };

// Geometry of the drawing (viewBox 0 0 200 200).
const G = { eyeY: 104, eyeL: 86.5, eyeR: 113.5, eyeW: 8, eyeH: 3.6, browY: 95.5, mouthX: 100, mouthY: 137.5, mouthW: 8.8 };

let seq = 0;

export class Avatar {
  /** Draws the face into `slot` (an empty element) and animates it while started. */
  constructor(slot, levels, state, reduceMotion = false) {
    this.levels = levels;
    this.state = state;
    this.reduceMotion = reduceMotion;
    const template = document.createElement("template");
    template.innerHTML = drawing(`va-av${++seq}`); // static markup, no page or server text
    this.svg = template.content.firstElementChild;
    slot.append(this.svg);
    const part = (id) => this.svg.querySelector(`[data-part="${id}"]`);
    this.p = Object.fromEntries(["head", "mouth", "lips", "lip-hl", "teeth", "tongue", "jaw", "upper",
      "brow-l", "brow-r", "lid-l", "lid-r", "lash-l", "lash-r", "low-l", "low-r", "iris-l", "iris-r", "dots"]
      .map((id) => [id, part(id)]));
    this.s = { ...MOODS.idle, open: 0, wide: 0, round: 0, blink: 0, nod: 0, emph: 0, dots: 0 };
    this.peak = 0.03;
    this.nextBlink = 1.5;
    this.blinkAt = -1;
    this.gaze = { x: 0, y: 0, until: 0 };
    this.wasSpeaking = false;
    this.happyUntil = 0;
    this.last = 0;
    this.running = false;
    this.render(0);
  }

  start() {
    if (this.running) return;
    this.running = true;
    const tick = (now) => {
      if (!this.running) return;
      this.update(now / 1000);
      // Reduced motion: a few frames a second are enough for the mouth and the blinks.
      if (this.reduceMotion) this.timer = setTimeout(() => tick(performance.now()), 120);
      else this.frame = requestAnimationFrame(tick);
    };
    tick(performance.now());
  }

  stop() {
    this.running = false;
    cancelAnimationFrame(this.frame);
    clearTimeout(this.timer);
  }

  update(t) {
    const dt = this.last ? clamp(t - this.last, 0, 0.1) : 1 / 60;
    this.last = t;
    const voice = this.state() || "off";
    const speaking = voice === "speaking";
    // A reply just ended: a short smile before listening again.
    if (this.wasSpeaking && !speaking) this.happyUntil = t + 1.2;
    this.wasSpeaking = speaking;
    const listening = (MOOD_OF[voice] || voice) === "listening";
    const moodName = t < this.happyUntil && listening ? "happy" : MOOD_OF[voice] || voice;
    const mood = MOODS[moodName] || MOODS.idle;
    const { mic = 0, agent = 0, bands } = (this.running && this.levels()) || {};
    const s = this.s;
    const ease = (key, target, speed) => { s[key] += (target - s[key]) * (1 - Math.exp(-speed * dt)); };
    const motion = this.reduceMotion ? 0 : 1;

    // Mouth from the agent's voice. Loudness opens the jaw against a running peak (sources
    // differ in level); a spectrum, when given, spreads the lips for bright sounds (ee, s)
    // and rounds them for dark ones (o, u). Without one, a slow variation stands in.
    let open = 0, wide = 0, round = 0;
    if (speaking) {
      this.peak = Math.max(this.peak * Math.exp(-0.25 * dt), agent, 0.02);
      const lvl = clamp((agent - 0.006) / (this.peak * 0.85));
      open = Math.pow(lvl, 0.75);
      if (bands) {
        const total = bands.low + bands.mid + bands.high + 1e-6;
        wide = clamp((bands.high / total) * 3.2 - 0.35);
        round = clamp((bands.low / total) * 1.8 - 0.85) * (1 - wide);
      } else {
        wide = clamp(0.45 + 0.55 * Math.sin(t * 7.3) * Math.sin(t * 2.9)) * 0.8;
        round = clamp(Math.sin(t * 4.1 + 1) - 0.4) * (1 - wide);
      }
      ease("emph", lvl > 0.75 ? 1 : 0, lvl > 0.75 ? 10 : 3);
    } else {
      ease("emph", 0, 3);
    }
    ease("open", open, open > s.open ? 28 : 16); // quick to open, a little slower to close
    ease("wide", wide, 12);
    ease("round", round, 12);

    for (const k of ["smile", "brow", "furrow", "squint", "tilt"]) ease(k, mood[k], 5);
    ease("nod", listening ? clamp(Math.sqrt(mic) * 3) : 0, 6);
    ease("dots", moodName === "thinking" ? 1 : 0, 6);

    if (t > this.gaze.until) {
      const wander = (moodName === "thinking" ? 0.15 : moodName === "listening" ? 0.08 : 0.3) * motion;
      this.gaze = { x: (Math.random() * 2 - 1) * wander, y: (Math.random() * 2 - 1) * wander * 0.5,
        until: t + 0.6 + Math.random() * 2.2 };
    }
    ease("gx", mood.gx + this.gaze.x, 14);
    ease("gy", mood.gy + this.gaze.y, 14);

    // Blinks every 2-6 s, now and then a double one; each about 140 ms.
    if (this.blinkAt < 0 && t > this.nextBlink) this.blinkAt = t;
    s.blink = 0;
    if (this.blinkAt >= 0) {
      const k = (t - this.blinkAt) / 0.14;
      if (k >= 1) {
        this.blinkAt = -1;
        this.nextBlink = t + (Math.random() < 0.15 ? 0.25 : 2 + Math.random() * 4);
      } else s.blink = k < 0.5 ? k * 2 : 2 - k * 2;
    }
    this.render(t, motion);
  }

  render(t, motion = 0) {
    const { p, s } = this;
    const set = (el, name, value) => el?.setAttribute(name, value);
    const f = (v) => v.toFixed(2);
    const sway = Math.sin(t * 0.9) * 1.2 * motion;
    const bob = Math.sin(t * 1.7) * 0.6 * motion + Math.sin(t * 6) * s.nod * 1.4 * motion - s.emph * 1.2;
    set(p.head, "transform", `rotate(${f(s.tilt + sway)} 100 170) translate(0 ${f(bob)})`);

    // Eyes: the lid's edge moves from the eye's top line (open) to its lower line (shut).
    const { eyeY: y, eyeW: w, eyeH: h } = G;
    for (const [x, side] of [[G.eyeL, "l"], [G.eyeR, "r"]]) {
      const close = clamp(Math.max(s.blink, s.squint * 0.35 + (side === "r" ? s.furrow * 0.1 : 0)));
      const cy = lerp(y - h * 2, y + h * 1.2, close);
      set(p[`lid-${side}`], "d", `M${x - w - 2} ${y}V${y - h * 2}H${x + w + 2}V${y}H${x + w}Q${x} ${f(cy)} ${x - w} ${y}Z`);
      set(p[`lash-${side}`], "d", `M${x - w} ${y}Q${x} ${f(cy)} ${x + w} ${y}`);
      const ly = lerp(y + h * 1.2, y + h * 0.1, s.squint * 0.8); // cheeks push the lower lid up
      set(p[`low-${side}`], "d", `M${x - w - 2} ${y}H${x - w}Q${x} ${f(ly)} ${x + w} ${y}H${x + w + 2}V${y + h * 2}H${x - w - 2}Z`);
      set(p[`iris-${side}`], "transform", `translate(${f(s.gx * w * 0.45)} ${f(s.gy * h * 0.35)})`);
    }

    // Brows are drawn shapes: raised as a whole, tilted inward when frowning; while thinking
    // the right one lifts a little (one brow up reads as "let me see").
    for (const [x, side] of [[G.eyeL, -1], [G.eyeR, 1]]) {
      const lift = (s.brow + s.emph * 0.3) * 2.6 + (side > 0 ? s.furrow * 1.6 : 0);
      const tilt = -side * s.furrow * 7;
      set(p[side < 0 ? "brow-l" : "brow-r"], "transform", `translate(0 ${f(-lift)}) rotate(${f(tilt)} ${x} ${G.browY})`);
    }

    // Mouth: corners from width and smile, the gap from the jaw, rounding narrows it.
    const mx = G.mouthX, my = G.mouthY;
    const mw = G.mouthW * (1 + s.wide * 0.22 - s.round * 0.32 + s.smile * 0.08);
    const open = s.open * 9 * (1 - s.wide * 0.35);
    const corner = my - s.smile * 2.4;
    const up = my - open * 0.22 - s.round * 1.2 + s.smile * 0.6;
    const lo = my + open + s.smile * 2 + s.round;
    const lx = mx - mw, rx = mx + mw;
    set(p.mouth, "d", `M${f(lx)} ${f(corner)}Q${mx} ${f(up - Math.abs(my - corner) * 0.2)} ${f(rx)} ${f(corner)}Q${mx} ${f(lo + 1)} ${f(lx)} ${f(corner)}Z`);
    set(p.lips, "d", `M${f(lx - 1.6)} ${f(corner)}Q${mx} ${f(up - 5)} ${f(rx + 1.6)} ${f(corner)}Q${mx} ${f(lo + 6.2)} ${f(lx - 1.6)} ${f(corner)}Z`);
    set(p.teeth, "transform", `translate(0 ${f(up - my)})`);
    set(p.upper, "transform", `translate(0 ${f(up - my)})`);
    set(p.tongue, "transform", `translate(0 ${f(lo - my)})`);
    set(p["lip-hl"], "transform", `translate(0 ${f(lo - my)})`);
    set(p.jaw, "transform", `translate(0 ${f(open * 0.55)})`);
    if (p.dots) {
      p.dots.setAttribute("opacity", f(s.dots));
      [...p.dots.children].forEach((c, i) => c.setAttribute("opacity", f(0.35 + 0.65 * Math.max(0, Math.sin(t * 5 - i * 0.9)))));
    }
  }
}

function eye(id, x, side) {
  const { eyeY: y, eyeW: w, eyeH: h } = G;
  const k = side === "l" ? -1 : 1; // outer corner side
  const almond = `M${x - w} ${y + 0.4}Q${x - k * 1} ${y - 2 * h} ${x + w} ${y - 0.2}Q${x} ${y + 1.25 * h} ${x - w} ${y + 0.4}Z`;
  return `<clipPath id="${id}-e${side}"><path d="${almond}"/></clipPath>
  <path d="M${x - w - 1.5} ${y + 1}Q${x} ${y - 9} ${x + w + 1.5} ${y + 1}" fill="#7a4a30" opacity=".22" filter="url(#${id}-s1)"/>
  <path d="M${x - w + 0.5} ${y - 3.2}Q${x} ${y - 2 * h - 4.4} ${x + w + 0.2} ${y - 2.6}" stroke="#6e4128" stroke-width=".8" fill="none" opacity=".55"/>
  <g clip-path="url(#${id}-e${side})"><path d="${almond}" fill="#ece3da"/>
    <g data-part="iris-${side}"><circle cx="${x}" cy="${y - 0.2}" r="3.9" fill="url(#${id}-iris)"/>
      <circle cx="${x}" cy="${y - 0.2}" r="1.75" fill="#0b0705"/><circle cx="${x + 1.2}" cy="${y - 1.5}" r=".9" fill="#fff" opacity=".9"/></g>
    <path d="M${x - w} ${y}Q${x} ${y - 2 * h} ${x + w} ${y}" stroke="#2a160c" stroke-opacity=".35" stroke-width="2.4" fill="none"/>
    <path data-part="lid-${side}" fill="#b98058"/><path data-part="low-${side}" fill="#bf875f"/></g>
  <path d="M${x - w + 1.5} ${y + 1.6}Q${x} ${y + 1.25 * h + 1.2} ${x + w - 1.5} ${y + 1.4}" stroke="#6e4128" stroke-width=".55" fill="none" opacity=".55"/>
  <path data-part="lash-${side}" stroke="#120b08" stroke-width="1.35" stroke-linecap="round" fill="none"/>`;
}

// A groomed brow, thick at the inner end and tapering out; `k` -1 left, 1 right.
function brow(k) {
  const X = (v) => (k < 0 ? v : 200 - v);
  return `M${X(94)} 98.4L${X(93.4)} 94.4C${X(89)} 92.6 ${X(83)} 92.2 ${X(76.6)} 94C${X(76)} 94.4 ${X(76.4)} 95.2 ${X(77.2)} 95.2C${X(82.6)} 95 ${X(88.6)} 96 ${X(94)} 98.4Z`;
}

// The drawing. Every id is prefixed: two faces may share one shadow root (stage and launcher).
function drawing(id) {
  const face = "M68 96C68 76 82 66 100 66C118 66 132 76 132 96V106C132 124 128.5 134 120.5 142.5C113 150 106 154 100 154C94 154 87 150 79.5 142.5C71.5 134 68 124 68 106Z";
  const beard = "M68.3 104C68.6 124 72 134.5 80 142.6C87 149.6 94 154 100 154C106 154 113 149.6 120 142.6C128 134.5 131.4 124 131.7 104L129.6 104.6Q127 120 120.6 127.6Q115.5 130.4 111 130.4Q105.5 129.2 100 129.6Q94.5 129.2 89 130.4Q84.5 130.4 79.4 127.6Q73 120 70.4 104.6Z";
  // The shemagh: a peaked crown, the hem framing the face, the ends falling on the shoulders.
  const cloth = "M100 15C121 17 143 29 151 52C157 70 157 92 157 112C158 140 165 172 178 204H131C131 180 133 160 135 140C134.5 124 134 108 133 94C131 84 118 77 100 77C82 77 69 84 67 94C66 108 65.5 124 65 140C67 160 69 180 69 204H22C35 172 42 140 43 112C43 92 43 70 49 52C57 29 79 17 100 15Z";
  const hem = "M69 204C69 180 67 160 65 140C65.5 124 66 108 67 94C69 84 82 77 100 77C118 77 131 84 133 94C134 108 134.5 124 135 140C133 160 131 180 131 204";
  return `<svg viewBox="0 0 200 200" xmlns="http://www.w3.org/2000/svg" aria-hidden="true">
<defs>
  <radialGradient id="${id}-bg" cx=".5" cy=".3" r=".8"><stop offset="0" style="stop-color:var(--va-face-bg-1,#f2f5f4)"/><stop offset="1" style="stop-color:var(--va-face-bg-2,#c9d6d2)"/></radialGradient>
  <radialGradient id="${id}-skin" cx=".44" cy=".42" r=".66"><stop offset="0" stop-color="#dfab86"/><stop offset=".6" stop-color="#c48f6b"/><stop offset="1" stop-color="#966346"/></radialGradient>
  <linearGradient id="${id}-light" x1="0" x2="1"><stop offset="0" stop-color="#fff" stop-opacity=".07"/><stop offset=".5" stop-color="#fff" stop-opacity="0"/><stop offset="1" stop-color="#3b1a08" stop-opacity=".2"/></linearGradient>
  <radialGradient id="${id}-iris" cx=".42" cy=".38" r=".65"><stop offset="0" stop-color="#7a4b2a"/><stop offset=".6" stop-color="#3d2312"/><stop offset="1" stop-color="#170c06"/></radialGradient>
  <linearGradient id="${id}-lip" x1="0" y1="0" x2="0" y2="1"><stop offset="0" stop-color="#7f4336"/><stop offset=".55" stop-color="#9b5a49"/><stop offset="1" stop-color="#a86553"/></linearGradient>
  <linearGradient id="${id}-beard" x1="0" y1="0" x2="0" y2="1"><stop offset="0" stop-color="#22160f" stop-opacity=".22"/><stop offset=".35" stop-color="#22160f" stop-opacity=".55"/><stop offset="1" stop-color="#1a100a" stop-opacity=".7"/></linearGradient>
  <linearGradient id="${id}-neck" x1="0" y1="0" x2="0" y2="1"><stop offset="0" stop-color="#6e4129"/><stop offset=".45" stop-color="#ad7752"/></linearGradient>
  <linearGradient id="${id}-thobe" x1="0" x2="1"><stop offset="0" stop-color="#d8d9d6"/><stop offset=".5" stop-color="#fbfbfa"/><stop offset="1" stop-color="#d2d3cf"/></linearGradient>
  <pattern id="${id}-check" width="3.6" height="3.6" patternUnits="userSpaceOnUse" patternTransform="rotate(45 100 100)">
    <rect width="3.6" height="3.6" fill="#f4efeb"/><rect width="1.9" height="1.9" fill="#b0141f"/><rect x="1.9" y="1.9" width=".8" height=".8" fill="#b0141f"/><rect x="2.4" y=".4" width=".6" height=".6" fill="#b0141f"/></pattern>
  <linearGradient id="${id}-fold" x1="0" x2="1"><stop offset="0" stop-color="#2b0207" stop-opacity=".45"/><stop offset=".2" stop-color="#2b0207" stop-opacity=".08"/><stop offset=".5" stop-color="#fff" stop-opacity=".06"/><stop offset=".8" stop-color="#2b0207" stop-opacity=".12"/><stop offset="1" stop-color="#2b0207" stop-opacity=".5"/></linearGradient>
  <linearGradient id="${id}-inside" x1="0" x2="1"><stop offset="0" stop-color="#6d2a2e"/><stop offset=".5" stop-color="#2c1214"/><stop offset="1" stop-color="#6d2a2e"/></linearGradient>
  <linearGradient id="${id}-cord" x1="0" y1="0" x2="0" y2="1"><stop offset="0" stop-color="#3a3a3a"/><stop offset=".4" stop-color="#111"/><stop offset="1" stop-color="#050505"/></linearGradient>
  <filter id="${id}-s1" x="-50%" y="-50%" width="200%" height="200%"><feGaussianBlur stdDeviation="1.6"/></filter>
  <filter id="${id}-s2" x="-50%" y="-50%" width="200%" height="200%"><feGaussianBlur stdDeviation="3"/></filter>
  <clipPath id="${id}-c"><circle cx="100" cy="100" r="100"/></clipPath>
  <clipPath id="${id}-f"><path d="${face}"/></clipPath>
  <clipPath id="${id}-m"><use href="#${id}-mp"/></clipPath>
</defs>
<g clip-path="url(#${id}-c)">
  <circle cx="100" cy="100" r="100" fill="url(#${id}-bg)"/>
  <g transform="translate(100 106) scale(1.42) translate(-100 -111)">
  <path d="${hem}Z" fill="url(#${id}-inside)"/>
  <path d="M14 204C22 178 58 165 85 159L100 171 115 159C142 165 178 178 186 204Z" fill="url(#${id}-thobe)"/>
  <path d="M86 140V162Q100 171 114 162V140Z" fill="url(#${id}-neck)"/>
  <path d="M84.5 157.5Q100 168 115.5 157.5L116 163.5Q100 174 84 163.5Z" fill="#f7f7f5" stroke="#cfcfca" stroke-width=".7"/>
  <path d="M100 168.5V204" stroke="#cfcfca" stroke-width=".9"/><circle cx="100" cy="176" r="1.3" fill="#e2e2de" stroke="#bdbdb7" stroke-width=".5"/>
  <g data-part="head">
    <path d="${face}" fill="url(#${id}-skin)"/>
    <path d="${face}" fill="url(#${id}-light)"/>
    <g clip-path="url(#${id}-f)">
      <path d="M62 90Q100 70 138 90" stroke="#3a1a08" stroke-width="9" fill="none" opacity=".32" filter="url(#${id}-s2)"/>
      <ellipse cx="80" cy="114" rx="7.5" ry="4.5" fill="#fff" opacity=".1" filter="url(#${id}-s1)"/>
      <ellipse cx="120" cy="114" rx="7" ry="4.2" fill="#fff" opacity=".06" filter="url(#${id}-s1)"/>
      <path d="M100 84Q99 92 100 98" stroke="#fff" stroke-width="5" opacity=".07" filter="url(#${id}-s1)"/>
      <path d="M92 124Q87 128 86 134M108 124Q113 128 114 134" stroke="#5a2f18" stroke-width="1.6" fill="none" opacity=".25" filter="url(#${id}-s1)"/>
      <path d="M66 100Q70 90 76 86M134 100Q130 90 124 86" stroke="#5a2f18" stroke-width="4" fill="none" opacity=".2" filter="url(#${id}-s1)"/>
    </g>
    <path d="${beard}" fill="url(#${id}-beard)"/>
    <path d="M70.4 104.6Q73 120 79.4 127.6M129.6 104.6Q127 120 120.6 127.6" stroke="#22160f" stroke-width=".8" fill="none" opacity=".35"/>
    <g data-part="jaw"><path d="M97.6 141.6Q100 143 102.4 141.6L100 145.4Z" fill="#0f0806" opacity=".6"/></g>
    ${eye(id, G.eyeL, "l")}${eye(id, G.eyeR, "r")}
    <g data-part="brow-l"><path d="${brow(-1)}" fill="#160e0a"/></g>
    <g data-part="brow-r"><path d="${brow(1)}" fill="#160e0a"/></g>
    <path d="M102.6 101C103.6 109 105 116 106 120.5" stroke="#7a4527" stroke-width="2.2" fill="none" opacity=".4" filter="url(#${id}-s1)"/>
    <path d="M97 101C96.2 109 95.2 116 94.4 120.5" stroke="#7a4527" stroke-width="1.2" fill="none" opacity=".18" filter="url(#${id}-s1)"/>
    <path d="M94.6 123.2Q93.4 126.6 96.6 126.9M105.4 123.2Q106.6 126.6 103.4 126.9" stroke="#7a4527" stroke-width="1" fill="none" opacity=".75"/>
    <ellipse cx="97" cy="126" rx="1.6" ry=".8" fill="#4a2616"/><ellipse cx="103" cy="126" rx="1.6" ry=".8" fill="#4a2616"/>
    <ellipse cx="100" cy="122" rx="3" ry="2" fill="#fff" opacity=".13"/>
    <path d="M95.5 128.2Q100 129.4 104.5 128.2" stroke="#4a2616" stroke-width="1.4" opacity=".35" filter="url(#${id}-s1)"/>
    <path data-part="lips" fill="url(#${id}-lip)"/>
    <path id="${id}-mp" data-part="mouth" fill="#331013"/>
    <g clip-path="url(#${id}-m)"><g data-part="teeth"><rect x="90" y="135.9" width="20" height="3" rx="1.2" fill="#f3eee6"/></g>
      <g data-part="tongue"><ellipse cx="100" cy="138.6" rx="6" ry="3" fill="#b5555d"/></g></g>
    <g data-part="lip-hl"><ellipse cx="100" cy="138.4" rx="3.2" ry=".8" fill="#fff" opacity=".16"/></g>
    <g data-part="upper"><path d="M87 133.4Q92 129.4 100 130.6Q108 129.4 113 133.4Q108 133.2 100 134.6Q92 133.2 87 133.4Z" fill="#1a100a" opacity=".82"/></g>
    <path d="${cloth}" fill="url(#${id}-check)"/>
    <path d="${cloth}" fill="url(#${id}-fold)"/>
    <path d="M100 16Q103 42 100 66" stroke="#fff" stroke-width="3" fill="none" opacity=".12" filter="url(#${id}-s1)"/>
    <path d="M104 18Q108 44 106 66" stroke="#2b0207" stroke-width="4" fill="none" opacity=".22" filter="url(#${id}-s1)"/>
    <path d="M52 72Q47 120 52 180M148 72Q153 120 148 180M60 120Q58 160 62 200M140 120Q142 160 138 200" stroke="#2b0207" stroke-width="5" fill="none" opacity=".16" filter="url(#${id}-s2)"/>
    <path d="${hem}" stroke="#f6f2ee" stroke-width="2.4" fill="none"/>
    <path d="${hem}" stroke="#7a0e16" stroke-width=".6" fill="none" opacity=".5" transform="translate(0 -1.6) scale(1 1)"/>
    <path d="M48 66Q100 80 152 66" stroke="url(#${id}-cord)" stroke-width="5.8" fill="none" stroke-linecap="round"/>
    <path d="M49 59.5Q100 73.5 151 59.5" stroke="url(#${id}-cord)" stroke-width="5.4" fill="none" stroke-linecap="round"/>
    <path d="M54 58.4Q100 71.2 146 58.4M53 65Q100 77.6 147 65" stroke="#8a8a8a" stroke-width=".7" fill="none" opacity=".5"/>
  </g>
  </g>
</g>
<g data-part="dots" opacity="0" stroke="#fff" stroke-width="1.6" style="fill:var(--va-accent,#0b6bcb)">
  <circle cx="148" cy="64" r="3.6"/><circle cx="159" cy="55" r="3.6"/><circle cx="170" cy="46" r="3.6"/></g>
</svg>`;
}
