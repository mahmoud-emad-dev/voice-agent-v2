// The embeddable agent widget's loader. Load it as a module script:
//   <script type="module" src="<api>/widget/widget.js" data-api="<api>" data-site="<site id>"
//           data-look="orb|glass|classic" data-avatar="saudi-youth"></script>
// data-avatar (optional, off when absent) puts the assistant's face on the orb and the launcher.
//
// This file keeps one address for every release, so a browser or a CDN may keep an old copy
// for hours whatever the server says (some CDNs rewrite the browser lifetime). It therefore
// holds no widget code: it asks the agent for the current release's asset version and
// imports the widget from that release's own folder (/widget/v/<version>/), whose files
// never change and are cached for good. A release changes the version, so the next page load
// runs the new widget, and one page never mixes modules of two releases.

const script = document.querySelector('script[src*="/widget/widget.js"]');
const HERE = new URL(".", import.meta.url);
const api = script?.dataset.api || new URL("..", HERE).href;
const site = script?.dataset.site;
const look = script?.dataset.look; // "orb" (default), "glass" or "classic"
const avatar = script?.dataset.avatar; // "saudi-youth", or none

async function assetVersion() {
  try {
    const response = await fetch(`${api.replace(/\/$/, "")}/api/v1/widget/config`, { cache: "no-store" });
    return response.ok ? (await response.json()).asset_version : null;
  } catch {
    return null;
  }
}

const version = await assetVersion();
// Without a version (the API unreachable right now) the unversioned files still work: they
// are revalidated on every load.
const folder = version ? `v/${encodeURIComponent(version)}/` : "";
// Ask for the whole module graph at once instead of level by level (app.js -> stream.js ->
// socket.js...): one round trip instead of three on a cold visit. Keep this list in step
// with the imports; a name missing here is still loaded, only later.
for (const name of ["app", "effects", "host", "woo", "orb", "placement", "render", "runtime", "stream", "socket", "voice", "toast", "visualizer"]) {
  const link = document.createElement("link");
  link.rel = "modulepreload";
  link.href = new URL(`${folder}${name}.js`, HERE).href;
  document.head.append(link);
}
const { start } = await import(new URL(`${folder}app.js`, HERE).href);
start({ api, site, look, avatar });
