// Page effects: the only place UI commands are executed. Each known command type maps to a
// host call or to something the widget draws itself; anything else is rejected. The
// highlight is drawn by the widget around the element the host locates, so it works on
// sites whose styles we do not own, and it follows the element while the page scrolls.

import { COMPARISON } from "./comparison.js";

export const QUICK_VIEW = new Set(["open_quick_view", "close_quick_view", "focus_spec", "show_image",
                                   "select_variant", "switch_tab", "open_product_page"]);
export const KNOWN = new Set(["show_products", "highlight_products", "show_product_preview", "open_cart", "cart_updated", "checkout_updated",
                               "show_cart_proposal", "show_return_proposal", "go_to_page", "highlight_section", "navigate",
                                ...QUICK_VIEW, ...COMPARISON]);
const RING_MS = 9000; // a single (non-sequence) highlight fades after this, or earlier when replaced or stale
const PENDING = "vagent:section"; // the section to frame once the page go_to_page opened has loaded
// Commands that act on the page itself: dropped as stale when the visitor moved the page
// after they arrived. Cards in the panel (preview, offers, returns) do not depend on the page.
const ON_PAGE = new Set(["show_products", "highlight_products", "open_cart", "go_to_page", "highlight_section", "navigate", ...QUICK_VIEW, ...COMPARISON]);
const SEEN_MAX = 200; // (turn, seq) pairs remembered against a second delivery
// Highlights only point at what is said: one that would replace another sooner than this
// waits until the first has been seen (a minimum dwell, not a fixed delay: an earlier one that
// has stood long enough is replaced at once). A highlight of an interrupted turn is dropped.
export const PACED = new Set(["highlight_products", "highlight_section"]);
// What a visitor asks for by name. Only these are worth a word when the page refuses them; the
// rest is the page's own touch (highlights, focus, a search's listing) or a notice of something
// the server's own record decides (the cart, the order): their failure is only recorded.
const ASKED = new Set(["navigate", "go_to_page", "open_cart", "open_quick_view", "open_product_page", "show_image", "switch_tab",
                       "select_variant", "show_comparison", "filter_comparison", "show_cart_proposal", "show_return_proposal"]);
/** Whether the visitor should hear that this did not happen. Stale, cancelled and skipped are no
 * failures: something newer took its place. A category asked for counts unless its cards are shown. */
export function refusedAsk(command, outcome) {
  if (!["failed", "rejected"].includes(outcome?.status) || outcome.detail === "duplicate") return false;
  return ASKED.has(command.type) || command.type === "show_products" && !!command.browse && !command.cards?.length;
}
const DWELL_MS = 1200;
const FACTS_MAX = 300;
/** The products a command is about. */
const aboutIds = (command) => [...new Set([...(command.product_ids ?? []), ...(command.product_id ? [command.product_id] : []),
  ...[...(command.products ?? []), ...(command.cards ?? [])].map((p) => p?.product_id).filter(Boolean)])];

/** Every visual and pacing parameter of the product focus, in one place.
 * Colours are theme tokens of the widget's look (look-studio.css sets the accent); a
 * site may override any of it with `configureLook` (host.highlightLook). */
export const LOOK = {
  // The frame sits `offset` px outside the card (less when the grid gap is narrower), so the
  // card's text never touches it; its corners follow the card's own radius.
  frame: { width: 2, offset: 10, color: "var(--va-highlight, var(--va-accent, #ff5917))", radiusFallback: 16 },
  shadow: "0 10px 28px rgb(23 23 23 / 9%)",
  tint: "transparent",
  // The whole card, by transform only (no reflow); none when its neighbours or the screen edge
  // are too close, or the card does not fit the free part of the screen.
  scale: 1.025, // clearly visible yet restrained, 1.02-1.03 (capped at MAX_SCALE)
  // A small dark pill inside the first corner clear of host tags.
  badge: { size: 22, quietSize: 20, inset: 10, background: "var(--va-highlight-badge, #171717)", color: "#fff", quietOpacity: 0.75 },
  transitionMs: 240,
  // Paced sequences (no playback cue): per-product dwell, bounded; text follows reading speed.
  dwell: { cueMin: 900, min: 2000, base: 2500, max: 4000, readCps: 16 },
  scroll: { gap: 12, minRoom: 160 },
  group: { default: 5, max: 10 }, // the server sends at most MAX_HIGHLIGHT (10)
};
export function configureLook(overrides = {}) {
  for (const [key, value] of Object.entries(overrides || {})) {
    if (!(key in LOOK)) continue;
    LOOK[key] = value && typeof value === "object" && typeof LOOK[key] === "object" ? { ...LOOK[key], ...value } : value;
  }
}
// Kept for callers and tests that use the older names.
export const FADE_MS = LOOK.transitionMs;
export const STEP_MS = LOOK.dwell.base;
export const MAX_SEQUENCE = LOOK.group.max;
const clamp = (ms) => Math.round(Math.min(LOOK.dwell.max, Math.max(LOOK.dwell.min, ms)));
export const boundedDwell = clamp;
const MAX_SCALE = 1.03;
// The widget's own chrome that can cover a lit card: the sheet/panel, the compact bar, the
// launcher, the ambient dock and the greeting bubble.
const CHROME = ".panel, .pill, .launcher, .dock, .greeting";

export class Effects {
  /** `layer`: a fixed, pointer-transparent element for rings; `showCard(card)`: puts a card in the
   * panel; `avoid(elements)`: lets the panel move off the products about to be highlighted. */
  /** `collapse()`: the widget folds to its compact bar when scrolling cannot clear a framed card. */
  constructor(host, layer, showCard, reduceMotion, avoid = () => {}, collapse = () => {}) {
    this.host = host;
    this.layer = layer;
    this.showCard = showCard;
    this.avoid = avoid;
    this.collapse = collapse;
    // The products on the page (id -> element, position, in view): rebuilt after any change
    // of the page (sort, filter, pagination, navigation re-render it), read on demand.
    this.index = null;
    new MutationObserver(() => { this.index = null; }).observe(document.body, { childList: true, subtree: true });
    host?.onChange?.(() => { this.index = null; });
    this.reduceMotion = reduceMotion;
    this.rings = [];
    this.releases = new Map();
    this.highlighted = [];
    this.timer = null;
    this.frame = null;
    this.leaving = null; // a page go_to_page will open when the turn ends
    this.seen = new Set(); // "turn:seq" of commands already run: a command runs once
    this.epoch = 0; // bumped by cancel(): commands that arrived before it do not run
    this.quickEpoch = 0; // entering expanded drops pending native preview cues
    this.comparisonEpoch = 0;
    this.moves = 0; // page commands done so far, and the last routes they left (trail)
    this.trail = [];
    this.ringAt = 0; // the non-native lane uses this for its dwell
    this.cut = new Set(); // turns the visitor interrupted: their pending highlights do not run
    this.unlisted = new Set(); // ids of the last agent listing the host did not show
    this.marks = new Map(); // product id -> quiet set marker (its number, no frame)
    this.active = null; // the framed product of the running sequence
    this.facts = new Map(); // product id -> names the commands carried (cues, cards, columns)
    this.pointed = new Map(); // agent turn -> ids of the products its commands were about
    this.presentation = null; // the running sequence: its route, steps, cancel reason
    this.revealing = 0; // inside the host's locate: a listing it lengthens is the agent's move
    this.log = []; // the last sequences' outcomes and timing (tests, diagnostics)
    // The site's checkout (bootstrap `checkout`): true when it is the shop's own ("host"), so
    // the cart and checkout commands open the shop's cart and never the guided checkout.
    this.hostCheckout = false;
  }

  /** The visitor interrupted this turn: highlights of it still waiting are dropped. Commands
   * that change the page (search results, navigation) still run: the model was already told
   * they happened. */
  dropTurn(turn) {
    if (turn == null) return;
    this.workspace?.clear();
    this.cut.add(turn);
    if (this.cut.size > SEEN_MAX) this.cut.delete(this.cut.values().next().value);
    this.host?.clearQuickViewFocus?.();
    this.comparison?.cancelCues();
  }

  /** A command of agent turn `turn` arrived: remember the products it is about (and their
   * names), so the end of the turn can tell whether it still talked about an open product view
   * (app.movedOn). Kept for the last few turns only. */
  note(turn, command) {
    if (turn == null || !command) return;
    for (const p of [...(command.products ?? []), ...(command.cards ?? [])]) {
      if (!p?.product_id || !p.name) continue;
      const old = this.facts.get(p.product_id);
      // The first name stays (cues carry the English one, cards the visitor's): others are aliases.
      this.facts.set(p.product_id, old ? { ...p, ...old, aliases: [...new Set([...(old.aliases ?? []), ...(p.aliases ?? []), p.name])] } : { ...p });
      if (this.facts.size > FACTS_MAX) this.facts.delete(this.facts.keys().next().value);
    }
    const ids = this.pointed.get(turn) ?? new Set();
    for (const id of aboutIds(command)) ids.add(id);
    // A step, a criterion or a filter is about the compared products, though it names none.
    if (COMPARISON.has(command.type) && command.type !== "close_comparison") {
      for (const id of this.comparison?.context?.product_ids ?? []) ids.add(id);
    }
    this.pointed.set(turn, ids);
    if (this.pointed.size > 20) this.pointed.delete(this.pointed.keys().next().value);
  }

  /** Taken when a command arrives, before it waits its turn: run() then knows whether the
   * conversation was cancelled or the visitor moved the page in between. */
  async ticket(command) {
    const quick = QUICK_VIEW.has(command?.type) || command?.type === "navigate" && command.page === "quick_view";
    const preview = quick ? { quickEpoch: this.quickEpoch, revision: this.host?.quickViewContext?.().revision } : null;
    const compare = COMPARISON.has(command?.type) ?
      { comparisonEpoch: this.comparisonEpoch, comparisonRevision: this.comparison?.revision } : null;
    return { epoch: this.epoch, route: await this.route(), moves: this.moves, ...preview, ...compare };
  }

  cancelQuickView() {
    this.quickEpoch += 1;
    this.host?.clearQuickViewFocus?.();
  }

  /** Commands that arrived before this do not run (the visitor ended the conversation). */
  cancel() {
    this.epoch += 1;
    this.leaving = null;
    this.host?.clearQuickViewFocus?.();
    this.comparison?.cancelCues();
  }

  async route() {
    try { return (await this.host?.getPage?.())?.route ?? null; } catch { return null; }
  }

  /** Run one command (`where`: its turn, seq and ticket); resolves to an ack {status, detail}.
   * Never throws. */
  async run(command, where = {}) {
    if (!command || !KNOWN.has(command.type)) return { status: "rejected", detail: `unknown ${command?.type}` };
    const key = where.turn != null && where.seq != null ? `${where.turn}:${where.seq}` : null;
    if (key) {
      if (this.seen.has(key)) return { status: "rejected", detail: "duplicate" };
      this.seen.add(key);
      if (this.seen.size > SEEN_MAX) this.seen.delete(this.seen.values().next().value);
    }
    if (PACED.has(command.type) && !where.timed) {
      const wait = this.ringAt + DWELL_MS - performance.now();
      if (this.rings.length && wait > 0) await new Promise((resolve) => setTimeout(resolve, wait));
      if (this.cut.has(where.turn)) return { status: "cancelled", detail: "interrupted" };
    }
    // A recommendation naming products the listing's chat cards lack carries their cards:
    // those are the chat's cards for this reply (the page and its rings follow below).
    if (command.type === "highlight_products" && command.cards?.length) this.showCard({ kind: "strip", cards: command.cards });
    const stale = await this.stale(command, await where.ticket);
    if (stale) {
      // The products still reach the chat; only the page is left as the visitor set it.
      if (command.type === "show_products" && command.cards?.length) this.showCard({ kind: "strip", cards: command.cards });
      return { status: stale === "cancelled" ? "cancelled" : "stale", detail: stale };
    }
    if (where.timed && PACED.has(command.type) && this.cut.has(where.turn)) {
      return { status: "cancelled", detail: "interrupted" };
    }
    const expired = where.expired?.();
    if (expired) {
      if (expired === "playback ended" && command.type === "show_products" && command.cards?.length) {
        this.showCard({ kind: "strip", cards: command.cards });
      }
      return { status: "stale", detail: expired };
    }
    const before = ON_PAGE.has(command.type) ? await this.route() : null;
    const outcome = await this.execute(command, where);
    if (ON_PAGE.has(command.type)) {
      // A page the agent's command opened is the agent's, whatever its ack says (a search the
      // shop shows with none of the wanted products still moved the page): later commands of
      // the turn are not dropped as if the visitor had moved it.
      const now = await this.route();
      if (["done", "partial"].includes(outcome.status) && !outcome.confirmation || now !== before) {
        this.moves += 1;
        this.trail = [...this.trail, { n: this.moves, route: now }].slice(-20);
      }
    }
    return outcome;
  }

  /** Why a command may no longer run, or null. The page counts as moved when its route is
   * neither the one at arrival nor one an agent command opened since. */
  async stale(command, ticket) {
    if (!ticket) return null;
    if (ticket.epoch !== this.epoch) return "cancelled";
    if (!ON_PAGE.has(command.type) || ticket.route == null) return null;
    const now = await this.route();
    const ours = [ticket.route, ...this.trail.filter((t) => t.n > ticket.moves).map((t) => t.route)];
    return now == null || ours.includes(now) ? null : "the visitor moved the page";
  }

  async execute(command, where) {
    try {
      const covered = await this.coordinate(command, where.turn);
      if (covered) return { status: "skipped", detail: `covered by ${covered}` };
      // The workspace (expanded view) covers the page: products are shown and pointed at
      // inside it, never framed on the page behind it.
      const inside = this.workspace?.active ? this.inWorkspace(command, where) : null;
      if (inside) return inside;
      if (QUICK_VIEW.has(command.type)) return await this.runQuickView(command, where);
      if (COMPARISON.has(command.type)) return await this.runComparison(command, where);
      switch (command.type) {
        case "show_products":
          return await this.showProducts(command);
        case "highlight_products":
          if (where.timed) return where.stage(command);
          return await this.highlight(command.product_ids, command.reason, where.pacing?.(command), where.turn);
        case "show_product_preview":
          this.showCard({ kind: "preview", ...command });
          return { status: "done" };
        case "show_cart_proposal":
          // Only shows the offer: the visitor's click on its button is what adds it.
          this.showCard({ kind: "offer", ...command, ...where });
          return { status: "done" };
        case "show_return_proposal":
          // Only shows the request: the visitor's click on its button is what sends it.
          this.showCard({ kind: "return", ...command });
          return { status: "done" };
        case "open_cart": // "show me my cart": the shop's side mini-cart where it has one
          return await this.openHostCart("drawer");
        case "cart_updated": // the agent changed the shop's cart: a notice, no view change
          return this.onCartUpdated ? await this.onCartUpdated(command) : { status: "skipped", detail: "no cart notice" };
        case "checkout_updated": // the agent changed the open checkout: re-read, move, mark
          return this.onCheckoutUpdated ? await this.onCheckoutUpdated(command) : { status: "skipped", detail: "no guided checkout" };
        case "go_to_page":
          return await this.goToPage(command.path, command.section);
        case "highlight_section":
          if (where.timed && where.category()) return { status: "stale", detail: "category browse" };
          return await this.highlightSection(command.section, where.validSection);
        case "navigate":
          if (command.page === "quick_view" && this.host?.quickView) {
            return await this.runQuickView({ ...command, type: "open_quick_view" }, where);
          }
          return await this.navigate(command, where.timed);
      }
    } catch (error) {
      return { status: "failed", detail: String(error?.message || error).slice(0, 120) };
    }
    return { status: "rejected" };
  }

  /** Overlays (overlays.js) before a command: the one it opens replaces the others, and a
   * command aimed at what an overlay covers (the listing, the conversation's cards) closes it,
   * unless this same turn opened that overlay: then the overlay stays, and a pointer at what it
   * covers returns the overlay's name (the command is skipped, never acked as seen). */
  async coordinate(command, turn = null) {
    const o = this.overlays;
    if (!o) return;
    const type = command.type, inside = !!this.workspace?.active;
    // The cart is always the shop's own (its side mini-cart, or its bag page); only the
    // guided checkout is ours, and the shop's checkout replaces it on a "host" site.
    const cart = type === "open_cart" || type === "navigate" && command.page === "cart";
    const guided = type === "navigate" && command.page === "guided_checkout";
    const opens = type === "open_quick_view" || type === "navigate" && command.page === "quick_view" ? (inside ? "product_sheet" : "quick_view")
      : type === "show_comparison" ? "comparison"
      : guided && !this.hostCheckout ? "checkout" : null;
    if (opens) return void await o.opening(opens, undefined, turn, aboutIds(command));
    const behind = ["show_products", "highlight_products", "highlight_section", "go_to_page", "show_product_preview"].includes(type) ||
      type === "navigate" && !["quick_view", "cart", "guided_checkout"].includes(command.page) ||
      cart || guided && this.hostCheckout; // the shop's cart replaces what floats over this page
    if (!behind) return null;
    const ours = o.openedBy(turn);
    // Pointing at a product the open comparison already shows (a later turn talking about the
    // compared pair) keeps the comparison: it is the view of those products.
    const compared = [...(this.comparison?.productElements?.keys() ?? [])];
    const ids = command.product_ids ?? (command.product_id ? [command.product_id] : []);
    if (o.open().includes("comparison") && !ours.includes("comparison") && ids.length &&
        ["highlight_products", "show_product_preview"].includes(type) && ids.every((id) => compared.includes(id)))
      return "comparison";
    await o.closeAll(`${type} needs what it covers`, ours);
    return ours.length && PACED.has(type) ? ours[0] : null;
  }

  /** A command's outcome while the workspace shows, or null when it runs as usual. */
  inWorkspace(command, where) {
    const type = command.type;
    // A page the visitor asked for by name (surface host), or the shop's cart (always its own,
    // never in the workspace): leave the workspace to show it.
    const cart = type === "open_cart" || type === "navigate" && command.page === "cart";
    if (type === "navigate" && command.surface === "host" && !["quick_view", "cart", "checkout", "guided_checkout"].includes(command.page) ||
        cart || type === "navigate" && command.page === "guided_checkout" && this.hostCheckout) {
      this.workspace.leave();
      return null;
    }
    // Cards for the workspace: rendered there; the hidden listing behind it is not touched.
    if (type === "show_products" && command.surface === "workspace") {
      const wanted = command.product_ids?.length ? command.product_ids : (command.cards || []).map((c) => c.product_id);
      const shown = command.cards?.length && this.showCard({ kind: "strip", cards: command.cards })
        ? command.cards.map((c) => c.product_id) : [];
      const seen = wanted.filter((id) => shown.includes(id));
      return { status: seen.length === wanted.length ? "done" : seen.length ? "partial" : "failed",
               detail: `${seen.length}/${wanted.length} shown in the workspace`, cards_visible: shown.length > 0,
               shown: seen.slice(0, 20), missing: wanted.filter((id) => !seen.includes(id)).slice(0, 20) };
    }
    const product = type === "navigate" && ["quick_view", "product"].includes(command.page);
    // The shop's own preview still open over the workspace (the visitor switched mode inside
    // it) is the visible surface: its commands keep their quick-view handling.
    const native = this.host?.quickViewContext?.().element?.open;
    if ((QUICK_VIEW.has(type) || product) && !native) {
      if (this.cut.has(where.turn)) return { status: "cancelled", detail: "interrupted" };
      return this.workspace.quickView(product ? { ...command, type: "navigate" } : command);
    }
    if (type === "highlight_products") {
      if (this.cut.has(where.turn)) return { status: "cancelled", detail: "interrupted" };
      return this.workspace.highlight(command.product_ids, where.turn);
    }
    if (type === "highlight_section") return { status: "skipped", detail: "the page is behind the workspace" };
    return null;
  }

  async runQuickView(command, where) {
    if (!this.host?.quickView) return { status: "failed", detail: "host has no quick view" };
    const ticket = await where.ticket;
    const revision = ticket?.revision ?? this.host.quickViewContext?.().revision;
    const close = command.type === "close_quick_view";
    const expired = () => {
      if (this.cut.has(where.turn) || ticket && ticket.epoch !== this.epoch) return "interrupted";
      if (!close && (ticket && ticket.quickEpoch !== this.quickEpoch ||
                     this.layer.getRootNode().host?.dataset.view === "expanded")) return "mode expanded";
      if (this.host.quickViewContext?.().revision !== revision) return "visitor changed the preview";
      return where.expired?.();
    };
    let why = expired();
    if (!why && where.quickCue && !close) why = await where.quickCue(command, expired);
    why ||= expired() || await this.stale(command, ticket);
    if (why) return { status: why === "interrupted" || why === "mode expanded" ? "cancelled" : "stale", detail: why };
    if (command.type === "open_quick_view") this.cancelPresentation("opening quick view");
    const result = await this.host.quickView(command, {
      valid: () => !expired(),
      look: { width: LOOK.frame.width, transitionMs: LOOK.transitionMs,
              color: LOOK.frame.color.replace("var(--va-highlight, var(--va-accent, #ff5917))", "#ff5917"),
              reduceMotion: matchMedia("(prefers-reduced-motion: reduce)").matches },
    });
    return { status: result.stale ? (expired() === "interrupted" ? "cancelled" : "stale") : result.ok ? "done" : "failed",
             detail: result.error, shown: result.shown, missing: result.missing };
  }

  async runComparison(command, where) {
    if (!this.comparison) return { status: "failed", detail: "comparison surface unavailable" };
    const ticket = await where.ticket;
    const close = command.type === "close_comparison";
    const valid = () => {
      if (this.cut.has(where.turn) || ticket && ticket.epoch !== this.epoch) return "interrupted";
      if (!close && ticket && ticket.comparisonEpoch !== this.comparisonEpoch) return "mode changed";
      if (ticket && ticket.comparisonRevision !== this.comparison.revision) return "visitor changed comparison";
      return where.expired?.();
    };
    const reason = valid();
    if (reason) return { status: ["interrupted", "mode changed"].includes(reason) ? "cancelled" : "stale", detail: reason };
    if (command.type === "show_comparison") this.cancelPresentation("opening comparison");
    if (command.type === "show_comparison") {
      this.workspace?.remember((command.products || []).map((p) => ({ ...p, in_stock: p.stock_status ? p.stock_status !== "outofstock" : undefined })));
    }
    const outcome = await this.comparison.run(command, where, valid);
    if (command.type === "show_comparison" && outcome.status === "done") this.comparisonRoute = await this.route();
    return outcome;
  }

  /** The agent's search on the page. `match_policy` filter: the site's listing with these filters
   * (it may list more, in its own order); exact_ids: exactly these products in this order. A
   * filter listing the host cannot apply gives way to the exact set when the host can show one;
   * products a native listing lacks are reported missing, never swapped for another page. The ack says which products the page shows
   * (rendered cards), which it lacks, and whether the chat cards were in sight. */
  async showProducts(command) {
    this.clear(); // the list is about to change: old rings would point at nothing
    // The first products also go to the chat as cards, whether or not the host can list them;
    // seen only when the panel is open (showCard says so).
    const cardsVisible = command.cards?.length ? !!this.showCard({ kind: "strip", cards: command.cards }) : null;
    const wanted = command.product_ids || [];
    const policy = command.browse ? "filter" : command.match_policy || "filter";
    // The ids let a host show exactly the agent's products when its own filters cannot.
    // One that cannot list exactly them gets the ids of a browse too, to bring them onto its page.
    const extra = command.browse && this.host.capabilities?.exact_ids !== false ? undefined
      : { product_ids: wanted, total: command.total, match_policy: policy };
    let search = command.search;
    let result = await this.host.showSearch(search, extra);
    // The category is the shop's slug; a host that keys categories by name gets the shop's name.
    if (result?.error === "unknown_category" && command.category_name) {
      search = { ...search, category: command.category_name };
      result = await this.host.showSearch(search, extra);
    }
    // So is the brand ("sony"). A host whose brand filter wants the name ("Sony") lists
    // nothing for the slug although the agent found products: list them by the name.
    const empty = result?.ok && Array.isArray(result.product_ids) && !result.product_ids.length;
    if (empty && command.product_ids.length && command.brand_name && command.brand_name !== search.brand) {
      result = await this.host.showSearch({ ...search, brand: command.brand_name }, extra);
    }
    const lacks = (r) => wanted.filter((id) => !r?.ok || !(r.product_ids || []).includes(id));
    let note = "";
    // Last resort only: the host could not apply the filters at all. A native listing that
    // lacks some products stays; the ack names them missing.
    if (!command.browse && policy === "filter" && wanted.length && !result?.ok && this.host.capabilities?.exact_ids) {
      note = `; filters listed ${wanted.length - lacks(result).length}/${wanted.length}${result?.ok ? "" : ` (${result?.error})`}, exact set shown`;
      result = await this.host.showSearch(search, { ...extra, match_policy: "exact_ids" });
    }
    const missing = lacks(result);
    // What the host could not list cannot be highlighted afterwards either (see highlight).
    this.unlisted = new Set(missing);
    const facts = { policy: result?.policy || policy, missing: missing.slice(0, 20), cards_visible: cardsVisible };
    // None of them is on the shop's page (it lists nothing for these words, say), but the
    // visitor sees their cards in the open chat: shown there, and the ack says where.
    const inChat = cardsVisible ? command.cards.map((c) => c.product_id).filter((id) => wanted.includes(id)) : [];
    const chatOnly = (why) => ({ status: "partial", detail: `${inChat.length}/${wanted.length} shown in the chat; ${why}`.slice(0, 120), ...facts,
                                 shown: inChat.slice(0, 20), missing: wanted.filter((id) => !inChat.includes(id)).slice(0, 20) });
    if (!result?.ok) {
      const why = (result?.error || "host refused") + note;
      return inChat.length ? chatOnly(why) : { status: "failed", detail: why, shown: [], ...facts };
    }
    // Shown: a card for it is on the page now; listed further down (a later page of the
    // listing) is not shown yet.
    if (this.workspace?.active) {
      // The listing changed behind the workspace; what the visitor sees are its cards.
      const seen = wanted.filter((id) => inChat.includes(id));
      return { status: seen.length === wanted.length ? "done" : seen.length ? "partial" : "failed",
               detail: `${seen.length}/${wanted.length} shown in the workspace`, ...facts, shown: seen.slice(0, 20),
               missing: wanted.filter((id) => !inChat.includes(id)).slice(0, 20) };
    }
    const page = await this.host.getPage?.().catch(() => null);
    const onPage = new Set((page?.visible || []).map((item) => item.id));
    const shown = wanted.filter((id) => onPage.has(id) && !this.unlisted.has(id));
    const later = wanted.length - missing.length - shown.length;
    const status = command.browse || shown.length === wanted.length ? "done" : missing.length < wanted.length ? "partial" : "failed";
    if (status === "failed" && inChat.length) return chatOnly("none on the shop's page");
    const detail = `${shown.length}/${wanted.length} shown${later > 0 ? `, ${later} further down the listing` : ""}${note}`;
    return { status, detail: detail.slice(0, 120), shown: shown.slice(0, 20), ...facts };
  }

  /** The shop's own cart: its openCart() (`view` "drawer": its side mini-cart, a host without
   * one shows its bag page), else its cart page; the ack says which, or why not. */
  async openHostCart(view = "page") {
    const open = view === "drawer" && this.host?.showCart ? () => this.host.showCart() // a Woo shop's drawer
      : this.host?.openCart ? () => this.host.openCart({ view })
      : this.host?.navigate ? () => this.host.navigate({ type: "navigate", page: "cart" }) : null;
    if (!open) return { status: "failed", detail: "host has no cart" };
    const result = await open();
    // Nothing to show is not a failure: the agent read the cart itself and says it is empty.
    if (result?.error === "the cart is empty") return { status: "skipped", detail: result.error };
    return result?.ok === false ? { status: "failed", detail: result.error || "host refused" } : { status: "done", detail: "the shop's cart" };
  }

  /** A page of the shop, by kind. A host with its own `navigate` maps it to the shop's
   * address; others get the closest contract call. The page then frames what it opened. */
  async navigate(command, timed) {
    this.clear();
    this.unlisted = new Set(); // another page: the last listing no longer applies
    if (command.page === "cart" || this.hostCheckout && command.page === "guided_checkout") return await this.openHostCart();
    if (command.page === "guided_checkout") return this.onCheckout ? await this.onCheckout(command.step, command.order_id) : { status: "rejected", detail: "no guided checkout" };
    let result;
    if (this.host?.navigate) result = await this.host.navigate(command);
    else if (command.page === "product") result = await this.host.openProduct(command.product_id);
    else if (command.page === "category") result = await this.host.showSearch({ category: command.category });
    else if (command.page === "policy") return { status: "rejected", detail: "host has no policy pages" };
    else return { status: "failed", detail: `host cannot show ${command.page}` };
    // A host without a page for this (a policy it does not publish) declines; that is not a fault.
    if (result?.ok === false) return { status: result.quiet ? "rejected" : "failed", detail: result.error || "host refused" };
    if (command.page === "policy" && !result?.reload && result?.section) {
      const element = await this.host.locateSection?.(result.section);
      if (element) this.drawRings([{ id: result.section, element }], "referenced", 1);
    }
    if (command.page === "product" && !result?.reload) {
      // Verify, not trust: a router may "open" any address (an unknown product included).
      const page = await this.host.getPage?.().catch(() => null);
      const shown = page?.view === "product" && (!page.product || page.product.id === command.product_id);
      if (page && !shown) return { status: "failed", detail: "product page not shown" };
      if (!timed) {
        const element = this.openProduct = await this.locate(command.product_id);
        if (element && this.visible(element)) this.drawRings([{ id: command.product_id, element }], "referenced", 1, false, null, false, true);
      }
    }
    return { status: "done" };
  }

  /** Open another page of this site once the turn ends (leave), so the reply is not cut off;
   * the section is framed when that page has loaded (resume). A host that opens pages in the
   * tab (softNavigation) opens it now, and frames the section at once. */
  async goToPage(path, section) {
    // Same-site paths only: the server sends one of the site's own pages, and the widget
    // never follows anything else ("//host" or a scheme would leave the site).
    if (typeof path !== "string" || !path.startsWith("/") || path.startsWith("//")) {
      return { status: "rejected", detail: "not a path on this site" };
    }
    if (!this.host?.openPage) return { status: "failed", detail: "host cannot open pages" };
    if (this.host.softNavigation) {
      const result = await this.host.openPage(path);
      if (result?.ok === false) return { status: "failed", detail: result.error };
      return section ? this.highlightSection(section) : { status: "done" };
    }
    if (section) sessionStorage.setItem(PENDING, JSON.stringify({ path, section }));
    else sessionStorage.removeItem(PENDING);
    this.leaving = path;
    // Opened after the reply, so not confirmed yet: no "opened" note for it.
    return { status: "done", detail: "opens after the reply", deferred: true };
  }

  /** After the turn: open the page go_to_page asked for, if any. */
  leave() {
    const path = this.leaving;
    this.leaving = null;
    if (path) this.host.openPage(path);
  }

  /** After a go_to_page load: frame the section it asked for. True when there was one. */
  resume() {
    let pending = null;
    try { pending = JSON.parse(sessionStorage.getItem(PENDING) || "null"); } catch {}
    sessionStorage.removeItem(PENDING);
    if (!pending || pending.path !== location.pathname) return false;
    this.highlightSection(pending.section);
    return true;
  }

  async highlightSection(section, valid) {
    const element = (await this.host?.locateSection?.(section)) || null;
    if (valid && !valid()) return { status: "stale", detail: "reply no longer active" };
    if (!element) return { status: "failed", detail: "section not on the page" };
    return this.drawRings([{ id: section, element }], "referenced", 1);
  }

  /** A product highlight: one product, or an ordered set lit one at a time. With more than
   * one, every product of the set gets a quiet number at once (its ordinal in the set, kept
   * even when another is missing) and the active one is framed; a framed one fades back to its
   * quiet number. `pacing` (optional, from the reply that speaks about them): {source,
   * cueAt(target, i) -> cue time, dwell(i, target) -> ms, settle(i) -> Promise, paused(),
   * stale()}; without it a bounded fixed dwell. Resolves at the first focus (or when nothing
   * can be shown); `settled` resolves when the sequence ends, with every step's timing. */
  async highlight(ids, reason, pacing, turn = null) {
    let first;
    const started = new Promise((resolve) => { first = resolve; });
    const settled = this.sequence(ids, reason, pacing, first, turn);
    return { ...(await Promise.race([started, settled])), settled };
  }

  /** Locate (and reveal: a later page of the listing, a closed tab) each product before any
   * is shown. Hidden or absent ones are never highlighted; ordinals follow `ids`. */
  async prepare(ids) {
    const targets = [], missing = [], hidden = [];
    for (const [i, id] of ids.entries()) {
      const element = await this.locate(id);
      if (!element) missing.push(id);
      else if (!this.visible(element)) hidden.push(id);
      else targets.push({ id, element, n: i + 1 });
    }
    // Revealing a later page re-renders the listing: cards located before it are replaced.
    for (const t of targets) if (!t.element.isConnected) t.element = (await this.locate(t.id)) || t.element;
    return { targets, missing, hidden };
  }

  /** The host's locate; a listing it lengthens to reveal the card is the agent's own move. */
  async locate(id) {
    // On the page already: the index has it (no host call, no page change).
    const known = this.products().get(id)?.element;
    if (known?.isConnected && this.visible(known)) return known;
    this.revealing += 1;
    try { return (await this.host?.locate(id, { reveal: true })) || null; } catch { return null; } finally { this.revealing -= 1; }
  }

  /** On the page and rendered: not display:none/visibility:hidden/transparent, not zero-sized,
   * and not behind one of the site's own open dialogs or drawers. */
  visible(element) {
    if (!element?.isConnected) return false;
    if (element.checkVisibility && !element.checkVisibility({ opacityProperty: true, visibilityProperty: true })) return false;
    const r = element.getBoundingClientRect();
    if (r.width < 2 || r.height < 2) return false;
    const overlay = [...document.querySelectorAll("dialog[open], [aria-modal='true']")]
      .find((d) => d.checkVisibility?.() !== false && d.getBoundingClientRect().width > 0);
    return !overlay || overlay.contains(element);
  }

  async sequence(ids, reason, pacing = {}, started = () => {}, turn = null) {
    // The server sends a reply's named products again each time it names one more (the whole
    // set so far). A later set of the same turn continues the running one: the products
    // already shown keep their marks and are not shown again. Any other set starts afresh.
    const same = turn != null && this.set?.turn === turn;
    const before = same ? this.set.steps : new Map();
    if (same && this.presentation) {
      this.presentation.reason ||= "superseded";
      this.presentation = null;
    } else if (!same) this.cancelPresentation("superseded");
    const p = (this.presentation = { reason: null, route: null, steps: [], pausedMs: 0 });
    this.set = { turn, steps: before };
    const asked = ids.slice(0, LOOK.group.max);
    for (const id of before.keys()) if (!asked.includes(id)) before.delete(id);
    const { targets, missing, hidden } = await this.prepare(asked);
    // Missing because the host did not list them: already reported by that listing's ack.
    const unlisted = missing.filter((id) => this.unlisted.has(id));
    const facts = () => ({ shown: p.steps.map((step) => step.id), missing: [...missing, ...hidden],
                           timing: { source: pacing.source || "paced", steps: [...p.steps], paused_ms: Math.round(p.pausedMs) } });
    const end = (status, detail) => {
      const outcome = { status, detail, ...facts() };
      this.log = [...this.log, { at: Math.round(performance.now()), ids: asked, ...outcome }].slice(-20);
      started(outcome);
      return outcome;
    };
    if (p.reason) return end("cancelled", p.reason);
    if (!targets.length) {
      this.presentation = this.presentation === p ? null : this.presentation;
      if (missing.length && unlisted.length === asked.length) return end("stale", "not listed by the host");
      return end("failed", hidden.length ? "not visible on the page" : "not on the page");
    }
    p.route = await this.route();
    if (this.set?.turn === turn) this.set.route = p.route;
    const expected = asked.length;
    const located = `${targets.length}/${expected} located`;
    // Products of the earlier set that this one no longer names lose their marks (the server
    // corrects a name it matched on a reply cut mid-word: "Galaxy S26" then "Galaxy S26 Ultra").
    for (const [id, m] of this.marks) if (!asked.includes(id)) { m.mark.remove(); this.marks.delete(id); }
    if (this.active && !asked.includes(this.active.id)) {
      this.clear(true);
      this.active = null;
    }
    if (targets.length > 1) this.mark(targets);
    let why = null;
    for (const [i, target] of targets.entries()) {
      const seen = before.get(target.id);
      if (seen) {
        p.steps.push({ ...seen, n: target.n });
        if (this.active?.id !== target.id) this.markAs(target, "previous");
        if (p.steps.length === 1) started({ status: targets.length === expected ? "done" : "partial", detail: located, ...facts() });
        continue;
      }
      const cue = pacing.cueAt ? await pacing.cueAt(target, i, p) : performance.now();
      why = p.reason || pacing.stale?.() || null;
      if (why) break;
      if (!target.element.isConnected) target.element = (await this.locate(target.id)) || target.element;
      if (p.reason || pacing.stale?.()) break;
      if (!this.visible(target.element) || this.focus(target, reason, targets.length > 1).status !== "done") {
        hidden.push(target.id);
        continue;
      }
      p.steps.push({ id: target.id, n: target.n, skew_ms: Math.round(performance.now() - cue) });
      before.set(target.id, p.steps.at(-1));
      // The first focus is the command's outcome for the turn; the rest follows (settled).
      if (p.steps.length === 1) started({ status: targets.length === expected ? "done" : "partial", detail: located, ...facts() });
      if (pacing.settle && !(await pacing.settle(i, () => p.reason || this.presentation !== p, targets.length))) break;
      const dwell = pacing.dwell ? pacing.dwell(i, target) : LOOK.dwell.base;
      const next = targets[i + 1];
      const ready = next && pacing.ready ? () => pacing.ready(next) : null;
      if (!(await this.hold(dwell, p, pacing, ready))) {
        why = p.reason || pacing.stale?.() || "cancelled";
        break;
      }
    }
    // Done (or the speech it followed ended): the set stays in sight (keep). Cancelled:
    // cancelPresentation already cleared everything.
    if (this.presentation === p) this.keep();
    const all = p.steps.length === expected;
    // The reply ended with every product already shown: nothing was cancelled.
    if (p.reason && !(all && p.reason === "kept")) return end(p.reason === "the visitor moved the page" ? "stale" : "cancelled", p.reason);
    if (all) why = null;
    if (why) return end(p.steps.length ? "partial" : "stale", `${why}: ${p.steps.length}/${expected} shown`);
    return end(all ? "done" : p.steps.length ? "partial" : "failed", located);
  }

  /** Wait `ms` of unpaused time (buffering audio pauses it). False when the presentation was
   * cancelled or replaced, or the speech it follows has ended. */
  async hold(ms, p, pacing = {}, ready = null) {
    let left = ms, last = performance.now();
    while (left > 0) {
      await new Promise((resolve) => setTimeout(resolve, Math.min(left, 50)));
      const now = performance.now(), dt = now - last;
      last = now;
      if (p.reason || this.presentation !== p || pacing.stale?.()) return false;
      if (pacing.paused?.()) p.pausedMs += dt;
      else {
        left -= dt;
        if (ready && ms - left >= LOOK.dwell.cueMin && ready()) return true;
      }
    }
    return true;
  }

  /** Stop the running presentation (interrupted, a newer turn, a mode without the page). */
  cancelPresentation(reason) {
    if (this.presentation) this.presentation.reason ||= reason;
    this.presentation = null;
    if (this.rings.length || this.marks.size) this.clear();
  }

  /** The products a presentation showed stay in sight once it is over (the
   * agent talked about two or three, they all stay marked, not only the last one): the frame
   * fades and each of them keeps its number. A single product just fades. The set goes with
   * the next turn's first highlight, a new listing, a page move, or a later turn that no longer
   * talks about it (app.movedOn). Also ends a presentation still running (a new turn began). */
  keep(set = this.set) {
    if (this.presentation) this.presentation.reason ||= "kept";
    this.presentation = null;
    this.set = set;
    this.workspace?.keep?.();
    const shown = [...(set?.steps.keys() ?? [])];
    for (const [id, m] of this.marks) if (!shown.includes(id)) { m.mark.remove(); this.marks.delete(id); }
    const last = this.active, fading = this.fade();
    setTimeout(() => {
      if (this.presentation || this.active !== last) return;
      if (!this.marks.size) { if (last) this.clear(); return; } // a single product just fades
      this.clear(true);
      this.active = null;
      for (const [id, m] of this.marks) this.markAs({ id, element: m.element, n: m.n }, "kept");
      this.follow();
    }, fading);
  }

  /** The products the kept set (keep) marks on the page or in the workspace. */
  keptIds() {
    return this.presentation ? [] : [...this.marks.keys(), ...(this.workspace?.keptIds?.() ?? [])];
  }

  /** The page's route changed: a presentation planned for another page stops (the agent's
   * own reveal of a later listing page is not a move). */
  pageMoved(route) {
    const p = this.presentation;
    if (p?.route && route !== p.route && !this.revealing) this.cancelPresentation("the visitor moved the page");
    else if (!p && this.set?.route && route !== this.set.route && !this.revealing) this.clear(); // a kept set belongs to its page
    if (this.comparisonRoute != null && route !== this.comparisonRoute) {
      this.comparisonRoute = null;
      this.comparison?.dismiss();
    }
  }

  /** The widget changed mode. Expanded: the workspace is the surface, host cards are not
   * framed behind it (stop). Otherwise the panel moves off the framed card and the card is
   * scrolled clear of the new chrome; stop when it still cannot be seen. True when kept. */
  async reroute(view) {
    const active = this.rings.find((r) => r.product);
    if (!active && !this.marks.size && !this.presentation) return true;
    if (view === "expanded") {
      this.cancelPresentation(`mode ${view}`);
      return false;
    }
    if (!active) return true;
    this.avoid([active.element]);
    await new Promise((resolve) => requestAnimationFrame(() => requestAnimationFrame(resolve)));
    this.reveal(active.element, "instant");
    if (this.inSight(active.element) >= 0.5) return true;
    this.cancelPresentation(`mode ${view}: no room on screen`);
    return false;
  }

  /** The share of the element not covered by the widget's chrome nor outside the viewport. */
  inSight(element) {
    const r = element.getBoundingClientRect();
    const area = r.width * r.height;
    if (!area) return 0;
    const cut = (a) => Math.max(0, Math.min(r.right, a.right) - Math.max(r.left, a.left)) *
                       Math.max(0, Math.min(r.bottom, a.bottom) - Math.max(r.top, a.top));
    let covered = area - cut({ left: 0, top: 0, right: innerWidth, bottom: innerHeight });
    for (const el of this.layer.getRootNode().querySelectorAll?.(CHROME) ?? []) {
      if (el.hidden || getComputedStyle(el).display === "none" || getComputedStyle(el).visibility === "hidden") continue;
      covered += cut(el.getBoundingClientRect());
    }
    return Math.max(0, 1 - covered / area);
  }

  /** Quiet set markers: every product of the set gets its number at once. */
  mark(targets) {
    for (const t of targets) this.markAs(t, "upcoming");
    this.follow();
  }

  markAs(target, state) {
    let m = this.marks.get(target.id);
    if (!m) {
      const mark = document.createElement("div");
      mark.className = "mark";
      mark.dataset.productId = target.id;
      mark.append(this.badge(target.n, true));
      this.layer.append(mark);
      m = { mark, element: target.element, n: target.n };
      this.marks.set(target.id, m);
    }
    m.element = target.element;
    if (m.n !== target.n) {
      m.n = target.n;
      m.mark.firstElementChild.textContent = String(target.n);
    }
    m.mark.dataset.state = state;
    m.mark.hidden = state === "active";
  }

  badge(n, quiet = false) {
    const { size, quietSize, background, color, quietOpacity } = LOOK.badge;
    const px = quiet ? quietSize : size;
    const badge = document.createElement("span");
    badge.className = quiet ? "badge quiet" : "badge";
    badge.textContent = String(n);
    Object.assign(badge.style, { minWidth: `${px}px`, height: `${px}px`, borderRadius: `${px / 2}px`, background, color,
                                  opacity: quiet ? String(quietOpacity) : "", fontSize: `${Math.round(px / 2)}px` });
    return badge;
  }

  /** Reserve the first free logical corner. A host tag takes priority if all three are full. */
  placeBadge(box, element, rect, pad) {
    const badge = box.firstElementChild;
    if (!badge) return;
    const rtl = getComputedStyle(element).direction === "rtl";
    box.style.direction = rtl ? "rtl" : "ltr";
    // Measure the actual pill (two digits and host fonts can make it wider).
    badge.hidden = false;
    const { width, height } = badge.getBoundingClientRect();
    const { inset } = LOOK.badge;
    const overlaps = (a, b) => a.left < b.right && a.right > b.left && a.top < b.bottom && a.bottom > b.top;
    const tags = [];
    for (const child of element.querySelectorAll("*")) {
      const named = child.matches("[class*=tag i], [class*=badge i], [class*=pill i]");
      if (!named && getComputedStyle(child).position !== "absolute") continue;
      const r = child.getBoundingClientRect();
      if (!r.width || !r.height || !overlaps(r, rect) ||
          (!named && (r.width > rect.width * 0.8 || r.height > 48)) ||
          child.checkVisibility?.({ opacityProperty: true, visibilityProperty: true }) === false) continue;
      tags.push(r);
    }
    const corner = [[false, false], [true, false], [false, true]].find(([bottom, end]) => {
      const left = rtl !== end ? rect.right - inset - width : rect.left + inset;
      const top = bottom ? rect.bottom - inset - height : rect.top + inset;
      // Include the pill's outline in the collision margin.
      const area = { left: left - 2, right: left + width + 2, top: top - 2, bottom: top + height + 2 };
      return !tags.some((tag) => overlaps(area, tag));
    });
    badge.hidden = !corner;
    if (!corner) return;
    const [bottom, end] = corner, offset = `${pad + inset}px`;
    Object.assign(badge.style, { insetBlockStart: bottom ? "auto" : offset, insetBlockEnd: bottom ? offset : "auto",
                                insetInlineStart: end ? "auto" : offset, insetInlineEnd: end ? offset : "auto" });
  }

  /** How far outside the card the frame goes: LOOK.frame.offset, less where the grid's gap
   * (minus the card's own growth when lifted) is narrower, never under 3 px. */
  framePad(element) {
    const parent = element.parentElement && getComputedStyle(element.parentElement);
    const gaps = [parent?.columnGap, parent?.rowGap].map(parseFloat).filter((g) => g > 0);
    const rect = element.getBoundingClientRect();
    const grow = Math.max(0, (rect.width * (this.scaleOf(element) - 1)) / 2);
    const room = gaps.length ? Math.min(...gaps) - grow - 2 : LOOK.frame.offset;
    return Math.round(Math.max(3, Math.min(LOOK.frame.offset, room)));
  }

  scaleOf(element) {
    const t = getComputedStyle(element).transform;
    return t && t !== "none" ? new DOMMatrixReadOnly(t).a : 1;
  }

  /** Prefer scrolling; when the card is still under the widget once the scroll has settled
   * (a phone's half sheet, a panel with no room beside it), fold the widget to compact. */
  unblock(element) {
    clearTimeout(this.unblockTimer);
    this.unblockTimer = setTimeout(() => {
      if (!this.rings.some((r) => r.element === element) || this.chromeOver(element) < 0.02) return;
      this.collapse();
      setTimeout(() => { if (this.rings.some((r) => r.element === element)) this.reveal(element, "instant"); }, 60);
    }, this.reduceMotion ? 50 : 300);
  }

  /** The share of the element covered by the widget's chrome. */
  chromeOver(element) {
    const r = element.getBoundingClientRect();
    const area = r.width * r.height;
    if (!area) return 0;
    let covered = 0;
    for (const el of this.layer.getRootNode().querySelectorAll?.(CHROME) ?? []) {
      if (el.hidden || getComputedStyle(el).display === "none" || getComputedStyle(el).visibility === "hidden") continue;
      const a = el.getBoundingClientRect();
      covered += Math.max(0, Math.min(r.right, a.right) - Math.max(r.left, a.left)) *
                 Math.max(0, Math.min(r.bottom, a.bottom) - Math.max(r.top, a.top));
    }
    return covered / area;
  }

  /** The live index of the products on the page (host.products(): id + element), with their
   * screen position and whether each is in the viewport now. Rebuilt after the page changed. */
  products() {
    if (!this.index) {
      let items = [];
      try { items = this.host?.products?.() || []; } catch { items = []; }
      this.index = new Map(items.filter((p) => p?.id && p.element).map((p, i) => [p.id, { element: p.element, position: i + 1 }]));
    }
    for (const entry of this.index.values()) {
      const r = entry.element.getBoundingClientRect();
      entry.inView = entry.element.isConnected && r.width > 0 && r.bottom > 0 && r.top < innerHeight && r.right > 0 && r.left < innerWidth;
    }
    return this.index;
  }

  /** Frame one product of a sequence (`numbered`: part of a set, shown with its number); the
   * previously framed one keeps a quiet number, no frame. */
  focus(target, reason = "recommended", numbered = true) {
    const before = this.active;
    // The product whose own page is open is in front of the visitor already: framed where it
    // is, never scrolled to (on a phone that went past its photos, down to the price).
    const own = this.pageProduct?.() === target.id;
    if (own) this.openProduct = target.element;
    const { top, bottom } = target.element.getBoundingClientRect();
    if (own && (top >= innerHeight || bottom <= 0)) return { status: "done", detail: "its page is open" };
    const outcome = this.drawRings([target], reason, 1, true, numbered ? target.n : null, true, true);
    if (outcome.status !== "done") return outcome;
    if (before && before.id !== target.id && numbered && before.n != null && before.element.isConnected) {
      this.markAs(before, "previous");
    }
    if (numbered) this.markAs(target, "active");
    this.active = target;
    return outcome;
  }

  /** Draw only one ring. Products are framed and lifted; sections are framed only. */
  drawRings(targets, reason, asked, scroll = true, number = null, timed = false, product = number != null) {
    this.clear(timed);
    if (!targets.length) return { status: "failed", detail: "not on the page" };
    const { id, element } = targets[0];
    this.releases.get(element)?.cancel();
    this.avoid([element]);
    // Following a smoothly scrolling card can lag by one frame, crossing its neighbours.
    if (scroll) this.reveal(element, timed || this.reduceMotion ? "instant" : "smooth");
    if (timed && product) {
      const intersectsViewport = () => {
        const { top, bottom, left, right } = element.getBoundingClientRect();
        return bottom > 0 && top < innerHeight && right > 0 && left < innerWidth;
      };
      // The window scroll did not reach it (for example, in a nested scroller).
      if (!intersectsViewport()) element.scrollIntoView({ block: "nearest", inline: "nearest", behavior: "instant" });
      if (!intersectsViewport()) return { status: "failed", detail: "could not scroll to the product" };
    }
    const ring = document.createElement("div");
    const style = getComputedStyle(element);
    const saved = product ? this.lift(element, element.getBoundingClientRect()) : null;
    const pad = product ? this.framePad(element) : 0;
    // Some themes round the card's media, but leave the located outer tile unstyled.
    const radius = parseFloat(style.borderTopLeftRadius) || LOOK.frame.radiusFallback;
    ring.className = `ring ${reason}`;
    ring.dataset.productId = id;
    Object.assign(ring.style, {
      direction: style.direction,
      borderRadius: `${radius + pad}px`,
      boxShadow: `inset 0 0 0 ${LOOK.frame.width}px ${LOOK.frame.color}, ${LOOK.shadow}`,
      backgroundColor: LOOK.tint,
    });
    if (number != null) ring.append(this.badge(number));
    this.layer.append(ring);
    if (!this.reduceMotion) ring.animate?.([{ opacity: 0 }, { opacity: 1 }], { duration: LOOK.transitionMs, easing: "ease-out" });
    this.rings.push({ ring, element, saved, product, pad });
    if (product) this.unblock(element);
    this.highlighted = [id];
    this.ringAt = performance.now();
    this.follow();
    // A single framed element (a section, a product page opened) fades on its own.
    if (!timed) this.timer = setTimeout(() => this.clear(), RING_MS);
    return { status: targets.length === asked ? "done" : "failed", detail: `${targets.length}/${asked} located` };
  }

  /** The part of the viewport where a card is seen in full, for a card spanning `rect`
   * horizontally: below the page's own sticky header and clear of the widget's chrome that
   * overlaps those columns (a phone's bottom sheet, the compact bar, the launcher). */
  freeBand(rect) {
    const { gap, minRoom } = LOOK.scroll;
    let top = 0, bottom = innerHeight;
    const x = Math.min(Math.max(rect.left + rect.width / 2, 1), innerWidth - 1);
    // A fixed or sticky bar at the top of the page (the shop's header).
    for (const el of document.elementsFromPoint(x, 1)) {
      if (this.layer.getRootNode().host === el) continue;
      for (let node = el; node && node !== document.body; node = node.parentElement) {
        const position = getComputedStyle(node).position;
        if (position === "fixed" || position === "sticky") {
          top = Math.max(top, node.getBoundingClientRect().bottom);
          break;
        }
      }
    }
    for (const el of this.layer.getRootNode().querySelectorAll?.(CHROME) ?? []) {
      const r = el.getBoundingClientRect();
      if (el.hidden || !r.width || !r.height || r.right <= rect.left || r.left >= rect.right) continue;
      const style = getComputedStyle(el);
      if (style.display === "none" || style.visibility === "hidden" || +style.opacity === 0) continue;
      // Keep the larger side of it. A side panel that leaves no room for the card is not
      // scrolled around (it docks away instead); a phone's sheet or bar spans the width, so
      // the card goes above it even when only its top part fits there (not a full sheet).
      const [t, b] = r.top - top >= bottom - r.bottom ? [top, Math.min(bottom, r.top)] : [Math.max(top, r.bottom), bottom];
      const spans = r.width >= innerWidth * 0.8;
      if (b - t >= rect.height + 2 * gap || (spans && b - t >= minRoom)) [top, bottom] = [t, b];
    }
    return { top: top + gap, bottom: bottom - gap };
  }

  /** Scroll so the card is fully visible inside the free band (centred in it when it fits);
   * no scroll at all when it already is. A card in a sideways carousel is brought into its row first. */
  reveal(element, behavior) {
    if (element === this.openProduct) return; // its own page: the visitor is in front of it
    let rect = element.getBoundingClientRect();
    if (rect.left < 0 || rect.right > innerWidth) {
      element.scrollIntoView({ block: "nearest", inline: "nearest", behavior: "instant" });
      rect = element.getBoundingClientRect();
    }
    const { top, bottom } = this.freeBand(rect);
    if (rect.top >= top && rect.bottom <= bottom) return;
    const room = bottom - top;
    const target = rect.height <= room ? top + (room - rect.height) / 2 : top;
    scrollBy({ top: rect.top - target, behavior });
  }

  /** Keep rings and markers on their elements while the page scrolls or re-renders. */
  follow() {
    const measured = new WeakMap();
    const at = (box, element, pad = 0) => {
      const r = element.getBoundingClientRect();
      Object.assign(box.style, { transform: `translate(${r.left - pad}px, ${r.top - pad}px)`,
                                 width: `${r.width + 2 * pad}px`, height: `${r.height + 2 * pad}px` });
      const key = `${Math.round(r.width)}:${Math.round(r.height)}:${innerWidth}:${innerHeight}`;
      const last = measured.get(box);
      if (box.firstElementChild && (last?.element !== element || last.key !== key)) {
        this.placeBadge(box, element, r, pad);
        measured.set(box, { element, key });
      }
    };
    const place = () => {
      this.rings = this.rings.filter(({ ring, element, saved, pad }) => {
        if (!element.isConnected) {
          ring.remove();
          if (saved) Object.assign(element.style, saved);
          return false;
        }
        at(ring, element, pad);
        return true;
      });
      for (const [id, m] of this.marks) {
        if (!m.element.isConnected) {
          m.mark.remove();
          this.marks.delete(id);
        } else if (!m.mark.hidden) at(m.mark, m.element);
      }
      if (!this.rings.length) this.highlighted = [];
      this.frame = this.rings.length || this.marks.size ? requestAnimationFrame(place) : null;
    };
    cancelAnimationFrame(this.frame);
    place();
  }

  /** Scale the whole card up a little (transform only: no layout shift, no clipping of its
   * text); none when cramped. Returns its inline style to restore. */
  lift(element, rect) {
    const s = element.style;
    const scale = Math.min(LOOK.scale, MAX_SCALE);
    if (this.reduceMotion || scale <= 1) return null;
    const x = rect.width * (scale - 1) / 2 + 2, y = rect.height * (scale - 1) / 2 + 2;
    const overlaps = (r) => r.width && r.height && r.left < rect.right + x && r.right > rect.left - x
                                                && r.top < rect.bottom + y && r.bottom > rect.top - y;
    const { top, bottom } = this.freeBand(rect);
    if (rect.left - x < 0 || rect.right + x > innerWidth || rect.height + 2 * y > bottom - top ||
        [...element.parentElement.children].some((el) => el !== element && overlaps(el.getBoundingClientRect()))) return null;
    const saved = { transform: s.transform, transformOrigin: s.transformOrigin, transition: s.transition, zIndex: s.zIndex, position: s.position };
    const transform = getComputedStyle(element).transform;
    if (getComputedStyle(element).position === "static") s.position = "relative";
    Object.assign(s, { transition: `transform ${LOOK.transitionMs}ms ease-out`, transformOrigin: "center", zIndex: "5",
                       transform: `${transform === "none" ? "" : `${transform} `}scale(${scale})` });
    return saved;
  }

  fade(duration = LOOK.transitionMs) {
    if (this.reduceMotion || !this.rings.length || duration <= 0) return 0;
    for (const { ring, element, saved } of this.rings) {
      ring.style.transition = `opacity ${duration}ms ease`;
      ring.style.opacity = "0";
      if (saved) {
        element.style.transition = `transform ${duration}ms ease-out`;
        element.style.transform = saved.transform;
      }
    }
    return duration;
  }

  /** Remove the rings. `handover`: the next ring of the same sequence follows (the set's
   * markers stay and the outgoing card settles on its own); otherwise everything goes. */
  clear(handover = false) {
    clearTimeout(this.timer);
    if (!handover) this.workspace?.clear();
    cancelAnimationFrame(this.frame);
    if (!handover) {
      for (const animation of this.releases.values()) animation.cancel();
      this.releases.clear();
      for (const m of this.marks.values()) m.mark.remove();
      this.marks.clear();
      this.active = null;
      this.set = null;
      if (this.presentation) this.presentation.reason ||= "replaced";
      this.presentation = null;
    }
    for (const { ring, element, saved } of this.rings) {
      ring.remove();
      if (!saved) continue;
      if (!handover || !element.isConnected || this.reduceMotion) {
        Object.assign(element.style, saved);
        continue;
      }
      // Only the incoming card gets a ring; let the outgoing card settle independently.
      const from = getComputedStyle(element).transform;
      element.style.transition = "none";
      element.style.transform = saved.transform;
      const to = getComputedStyle(element).transform;
      const animation = element.animate([{ transform: from }, { transform: to }], { duration: LOOK.transitionMs, easing: "ease-out" });
      Object.assign(element.style, saved);
      this.releases.set(element, animation);
      const forget = () => {
        if (this.releases.get(element) === animation) this.releases.delete(element);
      };
      animation.onfinish = animation.oncancel = forget;
    }
    this.rings = [];
    this.highlighted = [];
    if (handover && this.marks.size) this.follow();
  }
}
