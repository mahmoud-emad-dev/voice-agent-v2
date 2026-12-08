// Product photos come from the shop's own media map (data/index.json: SKU -> picture, per
// colour), the same pictures its pages show. The URL the agent sent is the one fallback; a
// picture that still fails is removed, never shown broken.

let map;
function mediaMap() {
  map ??= fetch(new URL("/data/index.json", location.origin), { credentials: "omit" })
    .then((r) => (r.ok ? r.json() : []))
    .then((d) => new Map((Array.isArray(d) ? d : d.products || []).map((p) => [p.sku, p])))
    .catch(() => new Map());
  return map;
}

/** The shop's picture for this SKU, in the chosen colour when it has one. */
async function shopPicture(sku, colours) {
  const p = (await mediaMap()).get(sku);
  if (!p) return null;
  const wanted = colours.map((c) => String(c).trim().toLowerCase());
  const colour = (p.colours || []).find((c) => wanted.includes(c.en?.toLowerCase()) || wanted.includes(c.ar));
  const tile = colour?.tile || p.tile;
  return tile ? new URL(`/img/${tile}.webp`, location.origin).href : null;
}

/** Fill `img` for a product: the shop's picture first, then `fallback`, then `onMissing()`. */
export async function productImage(img, { sku, colours = [], fallback, alt = "" }, onMissing = () => img.remove()) {
  img.alt = alt;
  const tries = [await shopPicture(sku, colours), fallback && new URL(fallback, document.baseURI).href]
    .filter((u, i, all) => u && all.indexOf(u) === i);
  const next = () => (tries.length ? (img.src = tries.shift()) : onMissing());
  img.addEventListener("error", next);
  next();
}
