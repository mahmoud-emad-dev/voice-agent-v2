// Native Live: names come from verified commands, never from host text or model selectors.
// A product lights when the voice says its name (or a token only it has), on the playback
// clock (timing source "playback"). When the whole reply is known, half of it has played and it
// names none of its products, they light anyway, one at a time in set order, paced over the
// audio still to play ("paced"); never after the speech ended. Typed replies: textPacing.
import { comparisonCueLabels } from "./comparison.js";
import { LOOK, boundedDwell } from "./effects.js";

const TAIL_MS = 1500;
const ONSET_MS = 150;
const MAX_SEQUENCE = LOOK.group.max;
const fold = (text) => String(text ?? "").normalize("NFKD").toLowerCase()
  .replace(/[\p{M}\u0640]/gu, "").replace(/ى/g, "ي").replace(/ة/g, "ه")
  .replace(/[٠-٩]/g, (d) => d.charCodeAt(0) - 0x660).replace(/[۰-۹]/g, (d) => d.charCodeAt(0) - 0x6f0);

// How a voice says the parts of a model code, in either script: letter names, small numbers
// (Roman ones too) and common model words. "إكس تي فايف" and "X-T5" both read "x t 5", "زد في
// إي 10 مارك تو" and "ZV-E10 II" both "z v e 10 2". Applied alike to the reply and to every
// name; "" drops a filler word. a/e/i and b/p share one sound each.
const SPOKEN = new Map(Object.entries({
  e: "a i اي ايه", b: "p بي", c: "سي", d: "دي", f: "اف", g: "جي", h: "اتش ايتش", j: "جاي",
  k: "كي", l: "ايل", m: "ام", n: "ان", o: "او", q: "كيو", r: "ار", s: "اس", t: "تي", u: "يو",
  v: "في", w: "دبليو", x: "اكس", y: "واي", z: "زد زي",
  1: "one ون واحد", 2: "two ii تو اثنين اتنين ثاني ثانيه", 3: "three iii ثري ثلاثه تلاته ثالث ثالثه",
  4: "four iv فور اربعه رابع رابعه", 5: "five فايف خمسه خامس خامسه", 6: "six vi سكس سته سادس سادسه",
  7: "seven vii سفن سبعه سابع سابعه", 8: "eight viii ايت ثمانيه تمانيه ثامن ثامنه", 9: "nine ناين تسعه",
  10: "ten تن عشره", pro: "برو", max: "ماكس", ultra: "الترا", mini: "ميني", plus: "بلس", air: "اير",
  lite: "لايت", fold: "فولد", flip: "فليب", note: "نوت", alpha: "α الفا", "": "mark مارك",
  redmi: "ريدمي", buds: "بادز بدز", active: "اكتيف اكتف",
}).flatMap(([key, words]) => words.split(" ").map((word) => [word, key])));
// Model words that may name a product alone ("plus", "air", "note" are too common in speech).
const MODEL_WORDS = new Set(["pro", "max", "ultra", "mini", "lite", "fold", "flip"]);
const PREFIXES = ["وال", "بال", "ال", "و"]; // "الآيفون", "والجالكسي"
const arabic = (word) => /\p{Script=Arabic}/u.test(word);

/** A folded word as spoken tokens: "s26" -> s 26, "الرابعه" -> 4, "zv" (in a code) -> z v. */
function tokens(word) {
  const coded = /[0-9]/.test(word);
  const out = [];
  for (const piece of word.match(/[0-9]+|\p{Script=Arabic}+|\p{L}+/gu) || []) {
    const letters = !SPOKEN.has(piece) && /^[a-z]+$/.test(piece) &&
      (piece.length <= 2 || (coded && piece.length <= 3));
    for (const t of letters ? [...piece] : [piece]) {
      const bare = arabic(t) && PREFIXES.find((p) => t.startsWith(p) && SPOKEN.has(t.slice(p.length)));
      const key = SPOKEN.get(t) ?? (bare ? SPOKEN.get(t.slice(bare.length)) : t);
      if (key) out.push(key);
    }
  }
  return out;
}

const phrase = (text) => (fold(text).match(/[\p{L}\p{N}]+/gu) || []).flatMap(tokens);
const cueWords = (command) => command.type === "focus_spec" ? [command.spec] :
  command.type === "focus_criterion" ? [...comparisonCueLabels(command), ...(command.products || []).map((p) => p.name)] :
  command.type === "show_image" ? ["image", "picture", "photo", "صورة"] : [];
const quickOffset = (text, labels, from = 0) => {
  const wanted = labels.map(phrase).filter((words) => words.length);
  const words = [...text.matchAll(/[\p{L}\p{M}\p{N}]+/gu)].flatMap((m) =>
    phrase(m[0]).map((t) => ({ t, offset: m.index })));
  return words.find((w, i) => w.offset >= from && wanted.some((label) =>
    label.every((t, j) => words[i + j] && same(words[i + j].t, t))))?.offset;
};
const tick = () => new Promise((resolve) => setTimeout(resolve, 40));
// A spoken token stands for a name's token as is or with a leading article/conjunction.
const same = (said, name) => said === name ||
  (name.length >= 3 && arabic(name) && PREFIXES.some((p) => said === p + name));

/**
 * Where the reply names its products, in reply order. A name counts when it is said whole
 * (name, model, a vocabulary spelling) or by a token only that product has among the
 * results: a model number of two digits or more, a line or model word ("الترا"). A brand
 * alone counts when one product of that brand is left unnamed at that point, or when it is said
 * apart as many times as products of it are unnamed (then in set order).
 * Exported for tests.
 */
export function mentions(spans, ids, facts) {
  // The reply's words with the character position each starts at.
  const said = [];
  let word = "", at = null, offset = 0;
  const flush = () => {
    if (word) for (const t of tokens(word)) said.push({ t, ...at });
    word = "";
  };
  for (const [span, delta] of spans.entries()) {
    let c = 0;
    for (const raw of delta.text) {
      for (const char of fold(raw)) {
        if (/[\p{L}\p{N}]/u.test(char)) {
          if (!word) at = { span, c, offset };
          word += char;
        } else flush();
      }
      c += raw.length;
      offset += raw.length;
    }
  }
  flush();

  const names = new Map();
  const brands = new Map();
  const own = (map, words, id) => {
    const key = words.join(" ");
    if (!key) return;
    if (!map.has(key)) map.set(key, { words, owners: new Set() });
    map.get(key).owners.add(id);
  };
  for (const id of ids) {
    const p = facts.get(id);
    if (!p) continue;
    const spellings = [id, p.name, p.name_ar, p.model, ...(p.aliases || [])];
    for (const value of spellings) own(names, phrase(value), id);
    for (const t of new Set(spellings.flatMap(phrase))) {
      if (/^[0-9]{2,}$/.test(t) || MODEL_WORDS.has(t)) own(names, [t], id);
    }
    for (const value of [p.brand, ...(p.brand_aliases || [])]) own(brands, phrase(value), id);
  }
  const found = (words, i) => words.every((w, j) => said[i + j] && same(said[i + j].t, w));
  const matches = [];
  for (const { words, owners } of names.values()) {
    if (owners.size !== 1) continue;
    const [id] = owners;
    for (let i = 0; i < said.length; i++) if (found(words, i)) matches.push({ id, at: i, end: i + words.length });
  }
  matches.sort((a, b) => (b.end - b.at) - (a.end - a.at) || a.at - b.at);
  const chosen = [];
  for (const m of matches) {
    if (!chosen.some((o) => m.at < o.end && o.at < m.end)) chosen.push(m);
  }
  // A brand alone: only when one product of that brand is still unnamed when it is said.
  const spokenBrands = [];
  for (const { words, owners } of brands.values()) {
    for (let i = 0; i < said.length; i++) {
      if (found(words, i)) spokenBrands.push({ owners, at: i, end: i + words.length });
    }
  }
  spokenBrands.sort((a, b) => a.at - b.at);
  for (const b of spokenBrands) {
    if (chosen.some((o) => b.at < o.end && o.at < b.end)) continue;
    const named = new Set(chosen.filter((o) => o.at < b.at).map((o) => o.id));
    const left = [...b.owners].filter((id) => !named.has(id));
    // "سوني ألفا 6700": the brand right before the product's own name is not another mention.
    if (left.length === 1 && !chosen.some((o) => o.id === left[0] && o.at === b.end)) {
      chosen.push({ id: left[0], at: b.at, end: b.end });
    }
  }
  // A brand said apart two or more times over as many unnamed products of it stands for them in
  // set order: "سوني ... وسوني ..." over two Sony models whose codes the voice said in number
  // words ("سبعمية وعشرين"). Said once over several, it names none (still ambiguous).
  const claimed = (b) => chosen.some((o) => b.at < o.end && o.at < b.end) ||
    chosen.some((o) => b.owners.has(o.id) && o.at === b.end);
  for (const { owners } of brands.values()) {
    const apart = spokenBrands.filter((b) => b.owners === owners && !claimed(b));
    const unnamed = ids.filter((id) => owners.has(id) && !chosen.some((o) => o.id === id));
    if (apart.length < 2 || unnamed.length !== apart.length) continue;
    apart.forEach((b, i) => chosen.push({ id: unnamed[i], at: b.at, end: b.end }));
  }
  chosen.sort((a, b) => a.at - b.at);
  return chosen.map(({ id, at }) => {
    const { span, c, offset } = said[at];
    return { id, span, c, offset };
  });
}

export class HighlightCues {
  constructor(effects) {
    this.effects = effects;
  }

  begin(turn) {
    this.cancel();
    this.reply = { turn, spans: [], ids: [], facts: new Map(), plan: [], named: [],
                   played: -1, cursor: -1, holdUntil: 0, steps: [], source: "playback" };
  }

  /** What the highlight did in this reply, for its ack: the products framed, in order, with
   *  the timing source and each focus's lag behind its cue (ms). */
  facts(r) {
    return { shown: r.steps.map((s) => s.id), timing: { source: r.source, steps: r.steps.slice(0, MAX_SEQUENCE) } };
  }

  /** Stop this reply's highlights: an interruption, a newer turn, a page or mode change. */
  cancel(detail = "reply no longer active") {
    const r = this.reply;
    if (!r || r.kept) return; // a finished reply's set stays (effects.keep)
    r.cancelled = true;
    clearTimeout(r.timer);
    const cut = detail === "interrupted" || detail.startsWith("mode");
    this.confirm(r, { status: cut ? "cancelled" : "stale", detail, ...this.facts(r) });
    this.effects.cancelPresentation(detail);
    this.effects.clear();
  }

  confirm(r, outcome) {
    r.confirm?.(outcome);
    r.confirm = null;
  }

  transcript(turn, text, anchor) {
    const r = this.reply;
    if (r?.turn !== turn || r.cancelled || r.drained) return;
    r.spans.push({ text, anchor });
    this.plan(r);
  }

  ended(turn, received) {
    const r = this.reply;
    if (r?.turn !== turn || r.cancelled || r.drained) return;
    r.end = received;
    this.advance(r);
  }

  stage(turn, command, category = false) {
    const r = this.reply;
    if (r?.turn !== turn || r.cancelled || r.drained) return false;
    const highlight = command.type === "highlight_products";
    if (highlight) {
      r.highlight = true;
    } else {
      r.browse = command.browse === true || command.page === "category";
      r.category = command.browse === undefined && category; // old senders have no intent flag
      r.highlight = false;
      r.ids = [];
      r.facts.clear();
    }
    for (const p of command.products || []) {
      const id = p.product_id;
      if (command.product_ids?.includes(id)) r.facts.set(id, { ...r.facts.get(id), ...p });
    }
    // The short recommendation batch must not drop verified listing candidates beyond its cap.
    const ids = highlight && command.reason === "recommended" ? r.ids : [];
    r.ids = [...new Set([...ids, ...(command.product_ids || [])])];
    // Prepared before they are spoken: a later page of the listing is revealed now, not at
    // the mention (the host's locate is idempotent).
    if (highlight && r.ids.length) r.prepared = this.effects.prepare(r.ids.slice(0, MAX_SEQUENCE)).catch(() => null);
    if (r.browse || (r.category && !r.highlight)) {
      this.effects.clear();
      clearTimeout(r.timer);
      r.timer = null;
      r.lit = null;
      r.holdUntil = 0;
    }
    this.plan(r);
    return true;
  }

  stageHighlight(turn, command) {
    const r = this.reply;
    if (r?.turn !== turn || r.cancelled || r.drained) return { status: "stale", detail: "reply no longer active" };
    this.confirm(r, { status: "stale", detail: "superseded highlight" });
    const confirmation = new Promise((resolve) => { r.confirm = resolve; });
    this.stage(turn, command);
    if (r.browse) this.confirm(r, { status: "stale", detail: "category browse" });
    return { status: "done", deferred: true, confirmation };
  }

  /** One native presentation cue; shares the highlight's transcript anchors and actual playback clock.
   * Without a reliable mention, use remaining spoken audio rather than fire after drain. */
  async quickCue(turn, command, expired) {
    const r = this.reply, labels = cueWords(command);
    if (r?.turn !== turn) return "reply no longer active";
    const deadline = performance.now() + 30_000;
    for (let why; !(why = expired()); await tick()) {
      if (r.cancelled || r.drained) return "reply no longer active";
      if (performance.now() > deadline) return "no playable cue";
      if (!this.buffering?.() && r.played >= 0) {
        if (!labels.length) return null;
        const text = r.spans.map((s) => s.text).join("");
        const at = quickOffset(text, labels, r.quickOffset ?? 0);
        let start = 0;
        for (const [i, span] of r.spans.entries()) {
          const end = r.spans[i + 1]?.anchor ?? r.end;
          if (at !== undefined && at < start + span.text.length && end !== undefined) {
            const sample = span.anchor + (end - span.anchor) * (at - start) / span.text.length;
            if (r.played >= sample + r.rate * ONSET_MS / 1000) {
              r.quickOffset = at + 1;
              return null;
            }
            break;
          }
          start += span.text.length;
        }
        const fallback = Math.max((r.quickPlayed ?? -Infinity) + r.rate * 0.35, (r.end ?? Infinity) * 0.55);
        if (at === undefined && r.played >= fallback) {
          r.quickPlayed = r.played;
          return null;
        }
      }
    }
    return expired() || "reply no longer active";
  }

  plan(r) {
    r.plan = r.browse || (r.category && !r.highlight) ? [] : mentions(r.spans, r.ids, r.facts);
    r.named = [...new Set(r.plan.map((cue) => cue.id))].slice(0, MAX_SEQUENCE);
    this.advance(r);
  }

  /** Half the reply has played and it names none of its products (nothing lit, no mention
   *  ahead): waiting for its end would light them too late. */
  unnamedAtHalf(r) {
    return r.highlight && r.ids.length > 0 && !r.steps.length && !r.plan.length && !r.busy &&
      r.end !== undefined && r.played >= r.end / 2;
  }

  /** The reply named none of its products: light them in set order, paced over the audio
   *  still to play (bounded dwell each), paused while the audio is buffering, and stopped when
   *  the speech ends. */
  async sequence(r) {
    if (r.sequenced) return;
    r.sequenced = true;
    r.source = "paced";
    clearTimeout(r.timer);
    const ids = r.ids.slice(0, MAX_SEQUENCE);
    const pacing = {
      source: "paced",
      dwell: (i) => {
        const left = r.end === undefined ? 0 : Math.max(0, (r.end - r.played) / (r.rate || 24000) * 1000);
        return boundedDwell(left / Math.max(1, ids.length - i));
      },
      paused: () => !!this.buffering?.(),
      stale: () => (r.cancelled ? "cancelled" : r.drained ? "speech ended" : null),
    };
    const outcome = await this.effects.sequence(ids, "recommended", pacing);
    if (r.cancelled) return;
    r.steps = outcome.timing?.steps || [];
    this.confirm(r, { ...outcome, detail: outcome.status === "done" ? "shown in set order" : outcome.detail });
  }

  playback(turn, played, drained, final, rate) {
    const r = this.reply;
    if (r?.turn !== turn || r.cancelled) return;
    Object.assign(r, { played, drained, final, rate });
    if (drained) {
      // A result-order sequence runs its course; the next reply or a page change clears it.
      if (r.sequenced) return;
      if (r.finishing) return;
      r.finishing = true;
      clearTimeout(r.timer);
      void this.finishNamed(r);
    } else this.advance(r);
  }

  async finishNamed(r) {
    const ids = r.named;
    const facts = this.facts(r);
    const missing = ids.filter((id) => !facts.shown.includes(id));
    // The listing stays the shop's own: a named product it does not show is reported missing.
    const status = facts.shown.length ? (missing.length ? "partial" : "done") :
      ids.length ? "failed" : "stale";
    const detail = missing.length ?
      `${facts.shown.length}/${ids.length} cues shown` : ids.length ? "matching cues shown" : "no playable mention";
    this.confirm(r, { status, detail, missing, ...facts });
    if (r.steps.length > 1) {
      // Two or more were lit: they all stay marked once the speech is over (effects.keep).
      r.timer = setTimeout(() => {
        if (r.cancelled) return;
        r.cancelled = r.kept = true;
        this.effects.keep({ turn: r.turn, steps: new Map(r.steps.map((step) => [step.id, step])) });
      }, TAIL_MS);
    } else if (r.lit && this.effects.highlighted.includes(r.lit)) {
      r.timer = setTimeout(() => {
        const duration = this.effects.fade(LOOK.transitionMs);
        if (duration) r.timer = setTimeout(() => this.cancel(), duration);
        else this.cancel();
      }, TAIL_MS);
    } else this.cancel();
  }

  /** Keep a frame already on screen rather than swap it in the final sliver of speech. */
  nearEnd(r) {
    return r.lit && this.effects.highlighted.includes(r.lit) && r.end !== undefined &&
      r.end - r.played < r.rate * LOOK.dwell.cueMin / 1000;
  }

  async advance(r) {
    if (r.cancelled || r.drained || r.sequenced) return;
    if (this.unnamedAtHalf(r)) return this.sequence(r);
    if (r.final || r.busy || r.played < 0 || this.buffering?.() || this.nearEnd(r)) return;
    for (const next of r.plan) {
      if (next.offset <= r.cursor) continue;
      const { text, anchor } = r.spans[next.span];
      const end = r.spans[next.span + 1]?.anchor ?? r.end;
      const said = end === undefined ? Infinity : anchor + (end - anchor) * next.c / text.length;
      if (r.played < said + r.rate * ONSET_MS / 1000) return;
      const number = r.named.indexOf(next.id) + 1;
      if (!number) {
        r.cursor = next.offset;
        continue;
      }
      const now = performance.now();
      const lit = r.lit && this.effects.highlighted.includes(r.lit);
      if (lit && r.lit === next.id) {
        r.cursor = next.offset;
        continue;
      }
      if (lit && now < r.holdUntil) {
        r.timer ??= setTimeout(() => {
          r.timer = null;
          this.advance(r);
        }, r.holdUntil - now);
        return;
      }
      r.busy = true;
      // This reply's first light: an earlier reply's kept set goes.
      if (!r.steps.length && this.effects.keptIds().length) this.effects.clear();
      // When the name was heard: position updates arrive as their samples are heard.
      const heardAt = performance.now() - Math.max(0, r.played - said) / r.rate * 1000;
      try {
        await r.prepared;
        const element = await this.effects.locate(next.id);
        if (this.buffering?.() || this.nearEnd(r)) return;
        r.cursor = next.offset;
        if (this.effects.visible(element) && !r.cancelled && !r.drained && !r.final && r.ids.includes(next.id) &&
            !r.browse && (!r.category || r.highlight)) {
          if (this.effects.focus({ id: next.id, element, n: number }, "referenced", r.ids.length > 1).status !== "done") return;
          r.lit = next.id;
          r.holdUntil = performance.now() + LOOK.dwell.cueMin;
          if (!r.steps.some((s) => s.id === next.id)) {
            r.steps.push({ id: next.id, n: number, skew_ms: Math.round(performance.now() - heardAt) });
          }
        }
      } catch { r.cursor = next.offset; /* An unavailable card is not a cue. */ }
      finally {
        r.busy = false;
        this.advance(r);
      }
      return;
    }
  }
}

/** Typed replies: the highlight follows the reply's visible text. Product i is framed once the
 * words naming it are on screen (or at once when the reply does not name it), and held for the
 * time it takes to read its part of the reply, bounded (LOOK.dwell); the last one is held until
 * the reply is fully shown. Timing source "text" (named) or "paced" (not named). */
export function textPacing(reveal, products) {
  const facts = new Map((products || []).map((p) => [p.product_id, p]));
  const ids = [...facts.keys()];
  let scanned, found;
  const offsets = () => {
    if (scanned === reveal.text) return found;
    scanned = reveal.text;
    found = new Map();
    for (const m of mentions([{ text: reveal.text }], ids, facts)) if (!found.has(m.id)) found.set(m.id, m.offset);
    return found;
  };
  const sleep = (ms) => new Promise((resolve) => setTimeout(resolve, ms));
  const pacing = {
    source: "paced",
    ready: (target) => reveal.shown > (offsets().get(target.id) ?? Infinity),
    async cueAt(target, i, p) {
      for (;;) {
        const at = offsets().get(target.id);
        if (at === undefined) {
          if (reveal.complete || reveal.stopped) return performance.now(); // not named: paced
        } else {
          pacing.source = "text";
          if (reveal.shown > at || reveal.stopped) return performance.now();
        }
        if (p?.reason) return performance.now();
        await sleep(40);
      }
    },
    dwell(i, target) {
      const found = offsets();
      const at = found.get(target.id);
      const text = reveal.text || "";
      if (at === undefined) return boundedDwell(text.length / Math.max(1, ids.length) / LOOK.dwell.readCps * 1000);
      const next = Math.min(text.length, ...[...found.values()].filter((o) => o > at));
      return boundedDwell((next - at) / LOOK.dwell.readCps * 1000);
    },
    async settle(i, cancelled, count = ids.length) {
      if (i < count - 1) return true;
      while (!(reveal.stopped || (reveal.complete && reveal.shown >= reveal.text.length))) {
        if (cancelled()) return false;
        await sleep(50);
      }
      return true;
    },
  };
  return pacing;
}

/** Spec and image cues follow words as they become visible, just as a product highlight does. */
export function textQuickCues(reveal) {
  let from = 0;
  return async (command, expired) => {
    const labels = cueWords(command);
    if (!labels.length) return expired();
    // The reveal is checked before `stopped`: a reply that finished typing between two ticks
    // also stops the reveal, and its last words still count (only a cancel interrupts).
    while (!expired()) {
      const offset = quickOffset(reveal.text, labels, from);
      if (offset !== undefined && reveal.shown > offset) { from = offset + 1; return null; }
      if (reveal.complete && reveal.shown >= reveal.text.length) return null;
      if (reveal.stopped) return "interrupted";
      await tick();
    }
    return expired();
  };
}
