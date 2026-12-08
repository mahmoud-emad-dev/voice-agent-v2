// One place that decides which overlay floats over the page or the workspace: the shop's quick
// view, the comparison, the guided checkout, the workspace's product sheet and the cart offer chip.
// Rules: one primary overlay at a time (opening one closes the others); an agent command aimed
// at what an overlay covers closes it first; an outside click, a page move or Esc closes it;
// nothing closes while an order is being placed. Each overlay keeps its own state and logic:
// this only knows how to ask whether it is open and how to close it.

export class Overlays {
  constructor() {
    this.items = new Map(); // name -> {isOpen(), close(reason), busy()}
  }

  /** busy(): true while closing would break something (an order being placed); element():
   * the overlay's own element, so a click inside it is not an outside click. */
  register(name, { isOpen, close, busy = () => false, element = () => null }) {
    this.items.set(name, { isOpen, close, busy, element });
  }

  /** A pointer down outside the widget: closes every overlay the click is not inside. */
  outside(path) {
    const inside = [...this.items.values()].some((o) => o.isOpen() && path.includes(o.element()));
    return inside ? Promise.resolve(false) : this.closeAll("outside click");
  }

  open() {
    return [...this.items].filter(([, o]) => o.isOpen()).map(([name]) => name);
  }

  /** Before `name` opens: every other open overlay closes (or steps aside). */
  async opening(name, reason = `opening ${name}`) {
    await this.closeAll(reason, name);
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
    }
    return all;
  }
}
