// One place that decides which overlay floats over the page or the workspace: the shop's quick
// view, the comparison, the guided checkout, the workspace's product sheet and the cart offer chip.
// Rules: one primary overlay at a time (opening one closes the others); an agent command aimed
// at what an overlay covers closes it first, except an overlay the same agent turn opened (a
// turn that opens the checkout and then points at a product keeps the checkout: the pointer is
// skipped); an outside click, a page move or Esc closes it; a product view an earlier agent
// turn opened closes once a later turn no longer talks about its products (movedOn); nothing
// closes while an order is being placed. Each overlay keeps its own state and logic:
// this only knows how to ask whether it is open and how to close it.

export class Overlays {
  constructor() {
    this.items = new Map(); // name -> {isOpen(), close(reason), busy()}
    this.turns = new Map(); // name -> the agent turn that opened it
    this.about = new Map(); // name -> {ids, at}: the products an agent turn opened it on, and when
  }

  /** busy(): true while closing would break something (an order being placed); element():
   * the overlay's own element, so a click inside it is not an outside click; ids(): the
   * products it shows now; revision(): changes when the visitor uses it. */
  register(name, { isOpen, close, busy = () => false, element = () => null, ids = () => [], revision = () => 0 }) {
    this.items.set(name, { isOpen, close, busy, element, ids, revision });
  }

  /** A pointer down outside the widget: closes every overlay the click is not inside. */
  outside(path) {
    const inside = [...this.items.values()].some((o) => o.isOpen() && path.includes(o.element()));
    return inside ? Promise.resolve(false) : this.closeAll("outside click");
  }

  open() {
    return [...this.items].filter(([, o]) => o.isOpen()).map(([name]) => name);
  }

  /** Before `name` opens (by agent turn `turn`, if any, on products `ids`): every other open
   * overlay closes (or steps aside). */
  async opening(name, reason = `opening ${name}`, turn = null, ids = []) {
    await this.closeAll(reason, name);
    if (turn != null) this.turns.set(name, turn); // turn ids are unique: an older entry never matches
    if (turn != null && ids.length) this.about.set(name, { ids, at: performance.now(), revision: this.items.get(name)?.revision() });
    else this.about.delete(name);
  }

  /** An agent turn that started at `startedAt` ended: a product view (the shop's quick view,
   * the workspace's product sheet, the comparison) an earlier agent turn opened closes when this
   * turn did not talk about its products (`talked(ids)`: pointed at or named them). It stays
   * when the visitor opened it or has since moved it to other products (theirs to close), while
   * busy, and the guided checkout and the cart offer are never closed here.
   * The agent's quick view goes away once the conversation moves on. */
  async movedOn(startedAt, talked) {
    for (const name of ["quick_view", "product_sheet", "comparison"]) {
      const o = this.items.get(name), about = this.about.get(name);
      if (!o?.isOpen() || !about || about.at >= startedAt || o.busy()) continue;
      const now = o.ids();
      if (now.some((id) => !about.ids.includes(id)) || talked(about.ids)) continue;
      await o.close("the conversation moved on");
      this.about.delete(name);
    }
  }

  /** Product `id` is in the visitor's cart: the view of it an agent turn opened has done its
   * work and closes. One the visitor opened, moved to another product or is using stays. */
  async added(id) {
    for (const name of ["quick_view", "product_sheet"]) {
      const o = this.items.get(name), about = this.about.get(name);
      if (!about?.ids.includes(id) || !o?.isOpen() || !o.ids().includes(id) || o.revision() !== about.revision) continue;
      await this.close(name, "added to the cart");
    }
  }

  /** The open overlays agent turn `turn` opened itself. */
  openedBy(turn) {
    return turn == null ? [] : this.open().filter((name) => this.turns.get(name) === turn);
  }

  /** Closes one overlay, unless it is busy; false when it stayed. */
  async close(name, reason) {
    const o = this.items.get(name);
    if (!o?.isOpen() || o.busy()) return false;
    await o.close(reason);
    this.about.delete(name);
    return true;
  }

  /** Closes every open overlay except `keep` (a name or names); false when one could not
   * close (busy). */
  async closeAll(reason, keep = []) {
    const kept = [keep].flat();
    let all = true;
    for (const [name, o] of this.items) {
      if (kept.includes(name) || !o.isOpen()) continue;
      if (o.busy()) { all = false; continue; }
      await o.close(reason);
      this.about.delete(name);
    }
    return all;
  }
}
