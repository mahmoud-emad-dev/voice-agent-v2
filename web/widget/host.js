// The host page, as the widget sees it (docs/HOST-CONTRACT.md).
//
// A site that embeds the widget implements `window.AgentHost`; the widget only calls these
// methods and never touches the host's DOM except to read element positions for its own
// highlight. Sites built on the Nabd demo store expose `window.NabdPage` instead; the
// adapter below maps it onto the same contract, so the widget has one code path.
//
// AgentHost {
//   version: 1
//   getPage(): Promise<PageState>            what the visitor sees (shape: server PageState)
//   onChange(callback): void                 called after every page change
//   showSearch(search, extra?): Promise<{ok, product_ids?: string[], policy?, missing?, error?}>
//                                            extra: {product_ids, total, match_policy}; with
//                                            match_policy "exact_ids" it lists exactly those
//                                            products in that order (if capabilities.exact_ids)
//   capabilities?: {filters, sorts, exact_ids, page_size}   what its listing can do, in
//                                            search_products' terms (server HostCapabilities)
//   locate(productId, {reveal}): Promise<Element|null>   the element to frame; never scrolls
//   openProduct(productId): Promise<{ok}>
//   openCart(): Promise<{ok}>
//   mount?(element): void                    optional slot for the launcher
//   navigate?(command): Promise<{ok}>        optional: a `navigate` command (product, quick
//                                            view, category, cart, checkout, home)
//   showCart?(): Promise<{ok}>               optional: open the shop's cart drawer
//   A host that keeps its cart in the page re-reads it on document.body's
//   "wc-blocks_added_to_cart" / "wc-blocks_removed_from_cart": the widget sends them after it
//   changed the same shop cart from the server (shopCartChanged), as WooCommerce blocks do.
//   softNavigation?: true                    pages open in the tab (voice continues)
//   keepVoice?(on): void                     optional: keep the visitor's own clicks in the tab
// }

import { wooDeclaration, wooHost } from "./woo.js";

const SORT_TO_SERVER = { "price-asc": "price_asc", "price-desc": "price_desc" };
const SORT_TO_STORE = { price_asc: "price-asc", price_desc: "price-desc" };
const VIEWS = new Set(["home", "listing", "search", "product", "compare", "cart", "policy", "faq"]);

/** The widget changed the shop cart behind the page (an offer added, a line edited in the
 * guided checkout): classic Woo themes refresh their cart fragments, block themes and hosts
 * that keep the cart in the page re-read it. Without this the page shows the old cart. */
export function shopCartChanged() {
  window.jQuery?.(document.body).trigger("wc_fragment_refresh");
  document.body.dispatchEvent(new Event("wc-blocks_added_to_cart"));
}

export function findHost() {
  if (window.AgentHost?.version === 1) return window.AgentHost;
  if (window.NabdPage) return nabdHost(window.NabdPage);
  // A WooCommerce shop that declares its page actions (its companion snippet): woo.js.
  const woo = wooDeclaration();
  return woo ? wooHost(woo) : null;
}

function nabdHost(nabd) {
  return {
    version: 1,
    async getPage() {
      return toPageState(nabd._last || (await nabd.getContext()));
    },
    onChange(callback) {
      document.addEventListener("nabd:context", (e) => callback(toPageState(e.detail)));
    },
    async showSearch(search) {
      const query = [search.query, search.use].filter(Boolean).join(" ") || undefined;
      const result = await nabd.actions.applyFilters({
        replace: true,
        category: search.category ?? undefined,
        q: query,
        brand: search.brand ? [search.brand] : [],
        color: search.color ? [search.color] : [],
        min_price: search.min_price ?? undefined,
        max_price: search.max_price ?? undefined,
        // Storage is a variant option; the store filters it as its "storage" facet.
        attributes: search.storage_gb ? { storage: [String(search.storage_gb)] } : undefined,
        in_stock: search.in_stock ?? undefined,
        sort: SORT_TO_STORE[search.sort] ?? search.sort ?? undefined,
      });
      if (!result.ok) return { ok: false, error: result.error };
      return { ok: true, product_ids: (result.visible || []).map((v) => v.sku) };
    },
    locate: (productId, options) => nabd.locate(productId, options),
    openProduct: (productId) => nabd.actions.openProduct(productId),
    openCart: () => nabd.actions.navigate("/cart"),
    addToCart: (productId, { quantity, options }) =>
      nabd.actions.addToCart(productId, { quantity, variation: options }),
    mount: nabd.mount ? (el) => nabd.mount(el) : undefined,
  };
}

// The store's context -> the server's PageState (ids are SKUs; only bounded, useful fields).
function toPageState(ctx) {
  const f = ctx.filters || {};
  const state = {
    v: 1,
    view: VIEWS.has(ctx.view) ? ctx.view : "other",
    route: String(ctx.route || "/").slice(0, 200),
    lang: ctx.lang === "en" ? "en" : "ar",
    category: ctx.category || null,
    query: ctx.query ? String(ctx.query).slice(0, 120) : null,
    filters: {
      brand: (f.brand || []).slice(0, 10),
      color: (f.color || []).slice(0, 10),
      min_price: f.min_price ?? null,
      max_price: f.max_price ?? null,
      in_stock: !!f.in_stock,
      on_sale: !!f.on_sale,
    },
    sort: f.sort ? SORT_TO_SERVER[f.sort] || f.sort : null,
    total: Number.isInteger(ctx.total) ? ctx.total : null,
    visible: (ctx.visible || [])
      .filter((v) => v.sku)
      .slice(0, 60)
      .map((v, i) => ({ position: v.position || i + 1, id: v.sku })),
    product: ctx.product?.sku
      ? { id: ctx.product.sku, selected: pickStrings(ctx.product.selected) }
      : null,
    cart_count: ctx.cart?.items_count ?? null,
  };
  if (state.view === "product") state.visible = []; // rails on a product page are not "the list"
  return state;
}

function pickStrings(obj) {
  const out = {};
  for (const [k, v] of Object.entries(obj || {}).slice(0, 4)) {
    if (v != null) out[String(k).slice(0, 80)] = String(v).slice(0, 80);
  }
  return out;
}
