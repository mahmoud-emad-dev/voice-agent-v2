// The help site as the widget sees it (docs/HOST-CONTRACT.md): pages and their sections, no
// products. It implements the AgentHost contract, then loads the widget for this site from
// the same server.

const page = () => ({
  v: 1,
  view: "other",
  route: location.pathname,
  lang: document.documentElement.lang === "en" ? "en" : "ar",
});

window.AgentHost = {
  version: 1,
  texts: {
    en: { title: "Help assistant", ready: "Ask about setting up or fixing your hub", placeholder: "Ask a question…" },
    ar: { title: "مساعد المساعدة", ready: "اسأل عن إعداد جهازك أو حل مشكلاته", placeholder: "اكتب سؤالك…" },
  },
  async getPage() {
    return page();
  },
  onChange() {}, // static pages: a new page is a new load
  async showSearch() {
    return { ok: false, error: "no products on this site" };
  },
  async locate() {
    return null;
  },
  async openProduct() {
    return { ok: false };
  },
  async openCart() {
    return { ok: false };
  },
  openPage(path) {
    location.assign(path);
  },
  locateSection(anchor) {
    // Only this page's own sections: an id elsewhere (navigation, the header) is not one.
    const element = document.getElementById(anchor);
    return element?.matches("main section") ? element : null;
  },
};

const widget = document.createElement("script");
widget.type = "module";
widget.src = "/widget/widget.js";
widget.dataset.api = location.origin;
widget.dataset.site = "demo-docs";
document.body.append(widget);
