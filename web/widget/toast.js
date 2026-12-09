// Short notes about what the assistant did on the page ("Showing 12 phones", "Opened your
// bag", or that it could not), outside the panel, so they are seen in every view: closed,
// ambient, compact or open. Shown only from a command's verified outcome (effects.js), never
// from the model's words. At most three; the same note again refreshes the one shown.

const LIFE_MS = { success: 3500, info: 6000, error: 6000 };
const MAX = 3;
const ICON = {
  success: `<svg viewBox="0 0 24 24" width="16" height="16" aria-hidden="true" fill="none" stroke="currentColor"
    stroke-width="2.4" stroke-linecap="round" stroke-linejoin="round"><path d="M5 12.5l4.5 4.5L19 7.5"/></svg>`,
  info: `<svg viewBox="0 0 24 24" width="16" height="16" aria-hidden="true" fill="none" stroke="currentColor"
    stroke-width="2.2" stroke-linecap="round"><circle cx="12" cy="12" r="9"/><path d="M12 11v5.5M12 7.5v.5"/></svg>`,
  error: `<svg viewBox="0 0 24 24" width="16" height="16" aria-hidden="true" fill="none" stroke="currentColor"
    stroke-width="2.2" stroke-linecap="round"><circle cx="12" cy="12" r="9"/><path d="M12 7.5v5.5M12 16.5v.5"/></svg>`,
};

export class Toasts {
  constructor(root, dismissLabel) {
    this.box = document.createElement("div");
    this.box.className = "toasts";
    this.box.setAttribute("role", "status");
    this.box.setAttribute("aria-live", "polite");
    root.append(this.box);
    this.dismissLabel = dismissLabel;
    this.shown = new Map(); // key -> { el, timer }
  }

  show(kind, text) {
    const key = `${kind}:${text}`;
    const old = this.shown.get(key);
    if (old) return this.arm(key, old, kind);
    while (this.shown.size >= MAX) this.drop(this.shown.keys().next().value);
    const el = document.createElement("div");
    el.className = `toast ${kind}`;
    el.innerHTML = `${ICON[kind] || ICON.success}<span dir="auto"></span><button type="button">×</button>`;
    el.querySelector("span").textContent = text;
    el.querySelector("button").setAttribute("aria-label", this.dismissLabel());
    el.querySelector("button").addEventListener("click", () => this.drop(key));
    // Paused while the visitor reads it with the pointer or the keyboard.
    el.addEventListener("pointerenter", () => clearTimeout(this.shown.get(key)?.timer));
    el.addEventListener("pointerleave", () => this.shown.has(key) && this.arm(key, this.shown.get(key), kind));
    this.box.append(el);
    this.arm(key, { el }, kind);
  }

  arm(key, entry, kind) {
    clearTimeout(entry.timer);
    entry.timer = setTimeout(() => this.drop(key), LIFE_MS[kind] || LIFE_MS.success);
    this.shown.set(key, entry);
  }

  drop(key) {
    const entry = this.shown.get(key);
    if (!entry) return;
    clearTimeout(entry.timer);
    entry.el.remove();
    this.shown.delete(key);
  }
}
