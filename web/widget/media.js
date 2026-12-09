// Product photos come from the shop's own media map (data/index.json: SKU -> picture, per
// colour), the same pictures its pages show. The URL the agent sent is the one fallback; a
// picture that still fails is removed, never shown broken. A host with `imageUrl(url)`
// (docs/HOST-CONTRACT.md) names where this page loads each of them. Both paths are the shop's
// own, relative to its page (a shop served under a sub-path keeps them there), not the origin.

let rewrite = null;
/** The host's `imageUrl(url)` hook, if it has one (the widget calls this once it has found it). */
export function useImageHost(host) {
  rewrite = typeof host?.imageUrl === "function" ? (url) => host.imageUrl(url) : null;
}

/** The address this page loads `url` from: the host's answer, or `url` when it has none,
 * throws or answers nothing usable. */
function hosted(url) {
  if (!url || !rewrite) return url;
  try {
    const own = rewrite(url);
    return typeof own === "string" && own ? new URL(own, document.baseURI).href : url;
  } catch {
    return url;
  }
}

let map;
/** The shop's media map, read once. Same-origin credentials: a shop behind a sign-in gate
 * (an access proxy in front of a staging store) answers a cookieless read with a redirect to
 * its login, and every picture would be dropped. A failed read is not kept: the next card
 * tries again. */
function mediaMap() {
  map ??= fetch(new URL("data/index.json", document.baseURI), { credentials: "same-origin" })
    .then((r) => { if (!r.ok) throw new Error(`media map ${r.status}`); return r.json(); })
    .then((d) => new Map((Array.isArray(d) ? d : d.products || []).map((p) => [p.sku, p])))
    .catch(() => { map = undefined; return new Map(); });
  return map;
}

/** The shop's picture for this SKU, in the chosen colour when it has one. */
async function shopPicture(sku, colours) {
  const all = await mediaMap();
  // A cart line may name the variant ("KT-033-00"): its product's entry has the pictures.
  let p = all.get(sku);
  for (let at = sku?.lastIndexOf("-") ?? -1; !p && at > 0; at = sku.lastIndexOf("-", at - 1)) p = all.get(sku.slice(0, at));
  if (!p) return null;
  const wanted = colours.map((c) => String(c).trim().toLowerCase());
  const colour = (p.colours || []).find((c) => wanted.includes(c.en?.toLowerCase()) || wanted.includes(c.ar));
  const tile = colour?.tile || p.tile;
  return tile ? new URL(`img/${tile}.webp`, document.baseURI).href : null;
}

/** Fill `img` for a product: the shop's picture first, then `fallback`, then `onMissing()`. */
export async function productImage(img, { sku, colours = [], fallback, alt = "" }, onMissing = () => img.remove()) {
  img.alt = alt;
  const tries = [await shopPicture(sku, colours), fallback && new URL(fallback, document.baseURI).href]
    .map(hosted).filter((u, i, all) => u && all.indexOf(u) === i);
  const next = () => (tries.length ? (img.src = tries.shift()) : onMissing());
  img.addEventListener("error", next);
  next();
}
