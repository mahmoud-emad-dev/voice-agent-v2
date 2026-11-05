// A minimal shop page that implements the widget's host contract (docs/HOST-CONTRACT.md)
// over the catalog fixture. It exists so the widget can be tested without the demo store.
// Query parameters: catalog=<url of catalog.json>, api=<agent base url> (loads the widget).

const params = new URLSearchParams(location.search);
const PAGE_SIZE = 8;
const catalog = await (await fetch(params.get("catalog") || "../../src/vagent/fixtures/demo-electronics/catalog.json")).json();
const byId = new Map(catalog.products.map((p) => [p.id, p]));
const children = (slug) => [slug, ...catalog.categories.filter((c) => c.parent === slug).map((c) => c.slug)];
const SORTS = {
  featured: (a, b) => b.rank - a.rank, price_asc: (a, b) => a.price - b.price, price_desc: (a, b) => b.price - a.price,
  rating: (a, b) => b.rating - a.rating, newest: (a, b) => b.date.localeCompare(a.date),
};
const listeners = [];
let state = { view: "listing", search: { category: "smartphones", sort: "featured" }, shown: PAGE_SIZE, product: null };
const cart = [];

function results(search) {
  const words = (search.query || "").toLowerCase().split(/\s+/).filter(Boolean);
  const rows = catalog.products.filter((p) =>
    (!search.category || children(search.category).includes(p.category)) &&
    (!search.brand || p.brand === search.brand) &&
    (!search.color || p.colors.some((c) => c.includes(search.color))) &&
    (search.min_price == null || p.price >= search.min_price) &&
    (search.max_price == null || p.price <= search.max_price) &&
    (!search.in_stock || p.stock_status !== "outofstock") &&
    (!search.storage_gb || p.variants.some((v) => v.options.storage === String(search.storage_gb))) &&
    (!search.use || p.fixture_tags.includes(search.use)) &&
    words.every((w) => p.name.en.toLowerCase().includes(w)));
  return rows.sort(SORTS[search.sort] || SORTS.featured);
}

function render() {
  const main = document.getElementById("main");
  main.replaceChildren();
  document.getElementById("cart-count").textContent = String(cart.length);
  if (state.view === "product") {
    const p = byId.get(state.product);
    const box = el("section", { className: "pp", dataset: { sku: p.id } }, [el("h2", { textContent: p.name.en }),
      el("p", { className: "price", textContent: `${p.price} SAR` }), el("p", { textContent: p.short.en })]);
    main.append(box);
  } else if (state.view === "cart") {
    main.append(el("h2", { textContent: "Cart" }), el("p", { textContent: cart.length ? cart.join(", ") : "Empty" }));
  } else {
    const rows = results(state.search);
    main.append(el("p", { className: "meta", textContent: `${rows.length} products` }));
    const grid = el("div", { id: "grid" });
    for (const p of rows.slice(0, state.shown)) {
      grid.append(el("article", { className: "card", dataset: { sku: p.id } }, [
        el("div", { className: "thumb", textContent: p.brand.toUpperCase() }), el("h3", { textContent: p.name.en }),
        el("span", { className: "price", textContent: `${p.price} SAR` })]));
    }
    main.append(grid);
    if (rows.length > state.shown) {
      const more = el("button", { id: "more", textContent: "Load more" });
      more.onclick = () => { state.shown += PAGE_SIZE; render(); };
      main.append(more);
    }
  }
  document.getElementById("category").value = state.search.category || "";
  document.getElementById("sort").value = state.search.sort || "featured";
  const page = getPageSync();
  for (const listener of listeners) listener(page);
}

function el(tag, { dataset, ...props } = {}, kids = []) {
  const node = Object.assign(document.createElement(tag), props);
  if (dataset) Object.assign(node.dataset, dataset);
  node.append(...kids);
  return node;
}

function getPageSync() {
  const s = state.search;
  const rows = state.view === "listing" ? results(s).slice(0, state.shown) : [];
  return {
    v: 1, view: state.view, route: location.hash.slice(1) || "/", lang: "en",
    category: state.view === "listing" ? s.category || null : null, query: s.query || null,
    filters: { brand: s.brand ? [s.brand] : [], color: s.color ? [s.color] : [], min_price: s.min_price ?? null,
               max_price: s.max_price ?? null, in_stock: !!s.in_stock, on_sale: false },
    sort: s.sort || null, total: state.view === "listing" ? results(s).length : null,
    visible: rows.map((p, i) => ({ position: i + 1, id: p.id })),
    product: state.view === "product" ? { id: state.product, selected: {} } : null,
    cart_count: cart.length,
  };
}

window.AgentHost = {
  version: 1,
  getPage: async () => getPageSync(),
  onChange: (callback) => listeners.push(callback),
  async showSearch(search) {
    state = { view: "listing", search: { ...search }, shown: PAGE_SIZE, product: null };
    render();
    return { ok: true, product_ids: getPageSync().visible.map((v) => v.id) };
  },
  async locate(productId, { reveal = false } = {}) {
    const find = () => document.querySelector(`#main [data-sku="${CSS.escape(productId)}"]`);
    if (!find() && reveal && state.view === "listing") {
      const index = results(state.search).findIndex((p) => p.id === productId);
      if (index >= state.shown) { state.shown = index + 1; render(); }
    }
    return find();
  },
  async openProduct(productId) {
    if (!byId.has(productId)) return { ok: false, error: "unknown_product" };
    state = { ...state, view: "product", product: productId };
    render();
    return { ok: true };
  },
  async openCart() { state = { ...state, view: "cart" }; render(); return { ok: true }; },
  // The page's own cart follows the agent's after a confirmed add (quantity per line).
  async addToCart(productId, { quantity }) {
    for (let i = 0; i < quantity; i++) cart.push(productId);
    render();
    return { ok: true };
  },
};

const categorySelect = document.getElementById("category");
for (const c of catalog.categories) {
  categorySelect.append(el("option", { value: c.slug, textContent: c.name.en }));
}
categorySelect.onchange = () => window.AgentHost.showSearch({ category: categorySelect.value, sort: state.search.sort });
document.getElementById("sort").onchange = (e) => window.AgentHost.showSearch({ ...state.search, sort: e.target.value });
render();

if (params.get("api")) {
  const script = el("script", { type: "module", src: `${params.get("api").replace(/\/$/, "")}/widget/widget.js` });
  script.dataset.api = params.get("api");
  script.dataset.site = "demo-electronics";
  document.head.append(script);
}
