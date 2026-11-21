// The page-actions bridge for WooCommerce shops: the host contract (docs/HOST-CONTRACT.md)
// built from the shop's own pages, so the agent changes the real storefront (its listing,
// filters, product page, cart) and not only the widget.
//
// It runs only on a page that declares it (a `<script type="application/json"
// id="vagent-site">` printed by the shop's companion snippet): the platform, the shop's own
// addresses and the actions the shop allows. Everything it does is one of those actions,
// on the shop's own addresses (same origin); nothing from the agent is run as code or
// written as HTML. Product ids are SKUs, as in the catalog.
//
// Navigation stays in the tab: a page the agent (or, during voice, the visitor) opens is
// fetched and its content swapped in, with the address updated, so the widget and its voice
// connection live on. A page that cannot be swapped is opened normally.

const ACTIONS = new Set(["navigate", "search", "highlight", "quick_view", "select_options", "cart_drawer"]);
const SORT_TO_WOO = { price_asc: "price", price_desc: "price-desc", rating: "rating", newest: "date" };
const SORT_FROM_WOO = { price: "price_asc", "price-desc": "price_desc", rating: "rating", date: "newest" };
const DRAWER_MS = 6000;

/** The shop's declaration, or null when this page does not offer page actions. */
export function wooDeclaration(doc = document) {
  const node = doc.getElementById("vagent-site");
  if (!node) return null;
  let site;
  try { site = JSON.parse(node.textContent || "{}"); } catch { return null; }
  if (site?.version !== 1 || site.platform !== "woocommerce") return null;
  const urls = site.urls || {};
  const own = (u) => { try { const url = new URL(u, location.href); return url.origin === location.origin ? url.href : null; } catch { return null; } };
  return {
    actions: new Set((site.actions || []).filter((a) => ACTIONS.has(a))),
    content: typeof site.content === "string" ? site.content : "#content",
    // The theme's cart drawer (opened with the class "vagent-open") and cart count; the
    // defaults are Storefront's header cart.
    drawer: typeof site.cart_drawer === "string" ? site.cart_drawer : ".site-header-cart",
    count: typeof site.cart_count === "string" ? site.cart_count : ".site-header-cart .count",
    urls: { home: own(urls.home || "/"), shop: own(urls.shop || "/shop/"), cart: own(urls.cart || "/cart/"),
            checkout: own(urls.checkout || "/checkout/") },
    // The shop's own pages for its policies ({"returns": "/returns/"}): the agent opens the one
    // it answered from. Same-site addresses only; a topic without one is not shown.
    policies: Object.fromEntries(Object.entries(site.policies || {})
      .map(([topic, u]) => [topic, typeof u === "string" ? own(u) : null]).filter(([, u]) => u)),
  };
}

export function wooHost(site) {
  const listeners = [];
  const permalinks = new Map(); // sku -> product page address (Store API)
  let categories = null; // slug -> address
  let drawerTimer = null;
  let navigating = null;
  const allowed = (action) => site.actions.has(action);
  const changed = () => { const page = readPage(site); listeners.forEach((cb) => cb(page)); };

  async function storeApi(path) {
    const response = await fetch(new URL(`/wp-json/wc/store/v1/${path}`, location.origin), { credentials: "same-origin" });
    if (!response.ok) throw new Error(`store api ${response.status}`);
    return response.json();
  }

  async function productUrl(sku) {
    if (!permalinks.has(sku)) {
      const [product] = await storeApi(`products?sku=${encodeURIComponent(sku)}`);
      if (!product?.permalink) return null;
      permalinks.set(sku, product.permalink);
    }
    return permalinks.get(sku);
  }

  async function categoryUrl(slug) {
    if (!categories) {
      categories = new Map((await storeApi("products/categories?per_page=100")).map((c) => [c.slug, c.permalink]));
    }
    return categories.get(slug) || null;
  }

  /** Open an address of this shop in the tab; the content swap keeps the widget alive. */
  async function go(href, { push = true } = {}) {
    const url = new URL(href, location.href);
    if (url.origin !== location.origin) return { ok: false, error: "not this shop" };
    const ticket = (navigating = {});
    let doc;
    try {
      const response = await fetch(url, { credentials: "same-origin", headers: { Accept: "text/html" } });
      if (!response.ok || !(response.headers.get("content-type") || "").includes("text/html")) throw new Error(`${response.status}`);
      doc = new DOMParser().parseFromString(await response.text(), "text/html");
    } catch {
      location.assign(url.href); // a normal page load: voice ends, the conversation does not
      return { ok: true, reload: true };
    }
    if (ticket !== navigating) return { ok: false, error: "superseded" };
    const fresh = doc.querySelector(site.content);
    const current = document.querySelector(site.content);
    if (!fresh || !current) {
      location.assign(url.href);
      return { ok: true, reload: true };
    }
    current.replaceWith(document.importNode(fresh, true));
    for (const selector of [".site-header-cart", "#site-navigation"]) {
      const a = document.querySelector(selector), b = doc.querySelector(selector);
      if (a && b) a.replaceWith(document.importNode(b, true));
    }
    document.body.className = doc.body.className.replace("woocommerce-no-js", "woocommerce-js");
    document.title = doc.title;
    if (push) {
      // Mark the entry we leave too, so Back to it is swapped in as well.
      if (!history.state?.vagent) history.replaceState({ ...history.state, vagent: true }, "");
      history.pushState({ vagent: true }, "", url.href);
    }
    scrollTo({ top: 0, behavior: "instant" });
    revive();
    changed();
    return { ok: true };
  }

  // Scripts of a swapped page do not run by themselves: start what WooCommerce and the theme
  // start on a page load (variation forms, the gallery, the cart count), then tell the theme.
  function revive() {
    const $ = window.jQuery;
    if ($) {
      if ($.fn.wc_variation_form) $(".variations_form").each(function () { $(this).wc_variation_form(); });
      if ($.fn.wc_product_gallery && window.wc_single_product_params) {
        $(".woocommerce-product-gallery").each(function () { $(this).wc_product_gallery(window.wc_single_product_params); });
      }
      $(document.body).trigger("wc_fragment_refresh");
    }
    document.dispatchEvent(new CustomEvent("vagent:navigated"));
  }

  addEventListener("popstate", (e) => { if (e.state?.vagent) go(location.href, { push: false }); });
  // Variation choices and cart updates change what the agent should know about the page.
  document.addEventListener("change", (e) => { if (e.target?.closest?.(".variations_form")) changed(); });
  window.jQuery?.(document.body).on("added_to_cart removed_from_cart wc_fragments_refreshed", changed);

  function card(sku) {
    const marker = document.querySelector(`${site.content} [data-vagent-sku="${CSS.escape(sku)}"]`);
    if (marker) return marker.closest("li.product, .product") || marker.parentElement;
    const button = document.querySelector(`${site.content} li.product [data-product_sku="${CSS.escape(sku)}"]`);
    return button?.closest("li.product") || null;
  }

  async function selectOptions(options) {
    const form = document.querySelector(`${site.content} .variations_form, dialog.vagent-quickview .variations_form`);
    if (!form) return { ok: false, error: "no options on this page" };
    let missing = 0;
    for (const [axis, value] of Object.entries(options || {})) {
      const select = form.querySelector(`select[name="attribute_pa_${CSS.escape(axis)}"], select[name="attribute_${CSS.escape(axis)}"]`);
      const option = select && [...select.options].find((o) => optionMatches(o, value));
      if (!option) { missing += 1; continue; }
      select.value = option.value;
      if (window.jQuery) window.jQuery(select).trigger("change");
      else select.dispatchEvent(new Event("change", { bubbles: true }));
    }
    changed();
    return missing ? { ok: false, error: `${missing} option(s) not on the page` } : { ok: true };
  }

  async function quickView(sku) {
    const href = await productUrl(sku);
    if (!href) return { ok: false, error: "unknown product" };
    const response = await fetch(href, { credentials: "same-origin" });
    if (!response.ok) return { ok: false, error: `${response.status}` };
    const doc = new DOMParser().parseFromString(await response.text(), "text/html");
    const summary = doc.querySelector(".product .summary");
    if (!summary) return { ok: false, error: "no product here" };
    document.querySelector("dialog.vagent-quickview")?.remove();
    const dialog = document.createElement("dialog");
    dialog.className = "vagent-quickview";
    dialog.setAttribute("aria-label", summary.querySelector(".product_title")?.textContent?.trim() || "");
    const image = doc.querySelector(".woocommerce-product-gallery__image img");
    const close = document.createElement("button");
    close.type = "button";
    close.className = "vagent-qv-close";
    close.textContent = "×";
    close.setAttribute("aria-label", document.documentElement.lang.startsWith("ar") ? "إغلاق" : "Close");
    close.addEventListener("click", () => dialog.close());
    const body = document.createElement("div");
    body.className = "vagent-qv-body";
    if (image) {
      const img = document.importNode(image, true);
      img.removeAttribute("srcset");
      img.src = image.getAttribute("data-large_image") || image.src;
      body.append(img);
    }
    const info = document.importNode(summary, true);
    const more = document.createElement("a");
    more.href = href;
    more.className = "button vagent-qv-open";
    more.textContent = document.documentElement.lang.startsWith("ar") ? "صفحة المنتج" : "Product page";
    more.addEventListener("click", (e) => { e.preventDefault(); dialog.close(); go(href); });
    info.append(more);
    body.append(info);
    dialog.append(close, body);
    dialog.addEventListener("click", (e) => { if (e.target === dialog) dialog.close(); });
    dialog.addEventListener("close", () => dialog.remove());
    document.body.append(dialog);
    window.jQuery?.(dialog).find(".variations_form").each(function () { window.jQuery(this).wc_variation_form?.(); });
    dialog.showModal();
    return { ok: true };
  }

  function showCartDrawer() {
    const cart = document.querySelector(site.drawer);
    if (!cart) return { ok: false, error: "no cart drawer" };
    window.jQuery?.(document.body).trigger("wc_fragment_refresh");
    cart.classList.add("focus", "vagent-open"); // the theme's own "open" state
    clearTimeout(drawerTimer);
    drawerTimer = setTimeout(() => cart.classList.remove("focus", "vagent-open"), DRAWER_MS);

    return { ok: true };
  }

  // While voice is on, the visitor's own clicks on the shop's links (and its search form)
  // open in the tab too, so a click does not end the conversation.
  const onClick = (e) => {
    if (e.defaultPrevented || e.button !== 0 || e.metaKey || e.ctrlKey || e.shiftKey || e.altKey) return;
    const link = e.target.closest?.("a[href]");
    if (!link || link.target || link.hasAttribute("download") || link.closest("dialog.vagent-quickview")) return;
    const url = new URL(link.href, location.href);
    if (url.origin !== location.origin || /\/wp-(admin|login)|\/checkout\b|add-to-cart=/.test(url.href)) return;
    if (url.pathname === location.pathname && url.search === location.search) return; // an anchor here
    e.preventDefault();
    go(url.href);
  };
  const onSubmit = (e) => {
    const form = e.target;
    if (e.defaultPrevented || (form.method || "get").toLowerCase() !== "get" || form.target) return;
    const url = new URL(form.action || location.href, location.href);
    if (url.origin !== location.origin) return;
    url.search = new URLSearchParams(new FormData(form)).toString();
    e.preventDefault();
    go(url.href);
  };

  return {
    version: 1,
    softNavigation: true,
    keepVoice(on) {
      const method = on ? "addEventListener" : "removeEventListener";
      document[method]("click", onClick);
      document[method]("submit", onSubmit);
    }, // pages open in the tab: voice can go on while the page changes
    async getPage() { return readPage(site); },
    onChange(callback) { listeners.push(callback); },

    async showSearch(search, { product_ids: ids = [], total = 0 } = {}) {
      if (!allowed("search")) return { ok: false, error: "search not allowed here" };
      const base = (search.category && (await categoryUrl(search.category))) || site.urls.shop;
      const url = new URL(base);
      if (search.brand) url.searchParams.set("product_brand", search.brand);
      if (search.min_price != null) url.searchParams.set("min_price", String(Math.floor(search.min_price)));
      if (search.max_price != null) url.searchParams.set("max_price", String(Math.ceil(search.max_price)));
      if (SORT_TO_WOO[search.sort]) url.searchParams.set("orderby", SORT_TO_WOO[search.sort]);
      // What the shop's own filters cannot express (words, a use, a colour, an option, stock),
      // or a complete answer: the listing shows exactly the agent's products, in its order.
      const exact = search.query || search.use || search.color || search.storage_gb || search.in_stock || ids.length >= total;
      if (exact && ids.length) url.searchParams.set("vagent_ids", ids.slice(0, 24).join(","));
      const result = await go(url.href);
      if (!result.ok) return result;
      return { ok: true, product_ids: readPage(site).visible.map((v) => v.id) };
    },

    async locate(sku) { return card(sku) || productHere(sku); },
    async openProduct(sku) { return this.navigate({ page: "product", product_id: sku }); },
    async openCart() { return this.navigate({ page: "cart" }); },
    async openPage(path) { return allowed("navigate") ? go(path) : { ok: false, error: "navigation not allowed here" }; },
    locateSection: async (anchor) => document.querySelector(`[data-vagent-section="${CSS.escape(anchor)}"]`) || document.getElementById(anchor),
    showCart: async () => (allowed("cart_drawer") ? showCartDrawer() : { ok: false, error: "not allowed here" }),

    /** The `navigate` command: one of the shop's pages, by kind. */
    async navigate({ page, product_id: sku, options, category, topic }) {
      if (page === "quick_view") return allowed("quick_view") ? quickView(sku) : { ok: false, error: "not allowed here" };
      if (!allowed("navigate")) return { ok: false, error: "navigation not allowed here" };
      if (page === "product") {
        const here = readPage(site).product?.id === sku;
        if (!here) {
          const href = await productUrl(sku);
          if (!href) return { ok: false, error: "unknown product" };
          const result = await go(href);
          if (!result.ok || result.reload) return result;
        }
        if (options && Object.keys(options).length && allowed("select_options")) return selectOptions(options);
        productHere(sku)?.scrollIntoView({ block: "start", behavior: "smooth" });
        return { ok: true };
      }
      if (page === "category") {
        const href = await categoryUrl(category);
        return href ? go(href) : { ok: false, error: "unknown category" };
      }
      if (page === "policy") {
        const href = site.policies[topic];
        if (!href) return { ok: false, error: "no page for this policy", quiet: true };
        // "/refund_returns/#warranty": the page, then its section (an id or data-vagent-section).
        const url = new URL(href);
        const result = url.pathname === location.pathname ? { ok: true } : await go(url.pathname + url.search);
        return { ...result, section: decodeURIComponent(url.hash.slice(1)) || null };
      }
      const href = site.urls[page];
      return href ? go(href) : { ok: false, error: `no ${page} page` };
    },
  };
}

function productHere(sku) {
  const marker = document.querySelector(`.single-product div.product [data-vagent-sku="${CSS.escape(sku)}"]`);
  return marker?.closest("div.product") || null;
}

/** What the visitor sees, as the server's PageState (bounded; ids are SKUs). */
function readPage(site) {
  const body = document.body.classList;
  const params = new URLSearchParams(location.search);
  const view = body.contains("single-product") ? "product"
    : body.contains("woocommerce-cart") ? "cart"
    : body.contains("search-results") ? "search"
    : body.contains("home") ? "home"
    : body.contains("archive") || body.contains("post-type-archive-product") ? "listing" : "other";
  const term = [...body].find((c) => c.startsWith("term-") && !/^term-\d+$/.test(c));
  const visible = [];
  for (const item of document.querySelectorAll(`${site.content} ul.products > li.product`)) {
    const sku = item.querySelector("[data-vagent-sku]")?.dataset.vagentSku
      || item.querySelector("[data-product_sku]")?.dataset.product_sku;
    if (sku && /^[A-Za-z0-9_-]{1,40}$/.test(sku)) visible.push({ position: visible.length + 1, id: sku });
    if (visible.length >= 60) break;
  }
  let product = null;
  const marker = document.querySelector(".single-product div.product [data-vagent-sku]");
  if (view === "product" && marker) {
    const selected = {};
    for (const select of document.querySelectorAll(`${site.content} .variations_form select`)) {
      if (!select.value) continue;
      const axis = select.name.replace(/^attribute_(pa_)?/, "");
      selected[axis.slice(0, 80)] = optionValue(select.selectedOptions[0]).slice(0, 80);
      if (Object.keys(selected).length >= 4) break;
    }
    product = { id: marker.dataset.vagentSku, selected };
  }
  const count = Number.parseInt(document.querySelector(site.count)?.textContent?.replace(/\D+/g, "") || "", 10);
  const price = (k) => (params.has(k) && Number.isFinite(+params.get(k)) ? Math.max(0, +params.get(k)) : null);
  return {
    v: 1,
    view,
    route: (location.pathname + location.search).slice(0, 200),
    lang: document.documentElement.lang.toLowerCase().startsWith("en") ? "en" : "ar",
    category: view === "listing" && term ? term.slice(5, 65) : null,
    query: params.get("s")?.slice(0, 120) || null,
    filters: {
      brand: params.get("product_brand") ? [params.get("product_brand").slice(0, 80)] : [],
      color: [], min_price: price("min_price"), max_price: price("max_price"), in_stock: false, on_sale: false,
    },
    sort: SORT_FROM_WOO[params.get("orderby")] || null,
    total: null,
    visible: view === "product" ? [] : visible,
    product,
    cart_count: Number.isInteger(count) ? count : null,
  };
}

// WooCommerce option values are term slugs ("512-gb", "1-tb"); the catalog's are plain
// ("512", "1024"). Both directions, for storage-like sizes and plain words.
function optionValue(option) {
  const slug = option?.value || "";
  const tb = slug.match(/^(\d+)-tb$/);
  if (tb) return String(Number(tb[1]) * 1024);
  const gb = slug.match(/^(\d+)-gb$/);
  return gb ? gb[1] : slug;
}

function optionMatches(option, value) {
  if (!option.value) return false;
  const want = String(value).toLowerCase();
  return option.value === want || optionValue(option) === want || option.textContent.trim().toLowerCase() === want;
}
