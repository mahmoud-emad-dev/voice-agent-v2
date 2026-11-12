# ADR 0010: A help site is a site with pages, not a second agent (P7)

- Status: accepted
- Date: 2026-11-11
- Evidence: `tests/test_docs.py` (import, retrieval, tools, dispatcher, isolation),
  `tests/test_browser_e2e.py` (the page moves and the section is framed in Chrome),
  `evals/e2e/docs_v1.yaml` (frozen before tuning, real-model run in `docs/phases/P07.md`)

## Context
The core is a website agent; until P7 every site it served was a shop. P7 adds a second
kind of website, a product's help pages, to prove the core is not a shop agent with a
different prompt. The visitor asks a question, gets an answer grounded in the site's own
pages, and is taken to the section that answers it.

## Options
1. **A docs agent**: its own TurnService, prompt chain and UI path. Fast to write, but it
   copies the turn, session, context, tool and page-effect code that P1–P6 built and
   tested, and every later change would be made twice.
2. **`if site_type == "docs"` inside the turn**: one service, but every layer learns the
   list of site kinds, and a third kind adds branches everywhere.
3. **Capabilities from data** (chosen): a site is described by what it has. A site with a
   `docs` path has help pages; tools declare the data they need (`requires`), so a help
   site is offered `search_docs` and `show_docs_section`, a shop its catalog tools, and
   neither branches on a kind. The core prompt is a per-site choice (`prompt = "docs_v1"`),
   since base prompts are written per kind of website.

## Decision
- Pages are read from the HTML the deployment serves (`web/docs-site/`, served at `/docs/`),
  so the agent knows exactly the pages a visitor can open. The site's own structure is the
  chunking: `<h1>` is the page title, each `<section id>` with its `<h2>` one unit; a page
  with no sections (an index) is not imported. The library version is a digest of the files.
- Retrieval is the same `Retriever` with a `docs` unit kind and a lexical profile
  (`docs-lexical`) that drops question words (`stop_words = "common_v1"`, a normalization
  option that stays off for catalogs) and abstains under a score floor, so an unrelated
  question finds nothing. Search ranks the visitor's language first (each language is its
  own pages).
- `show_docs_section` is checked against the imported pages and emits `DocsSectionShown`;
  the InteractionDispatcher turns it into `go_to_page` (another page) or `highlight_section`
  (this page). The dispatcher works without a catalog.
- The widget moves only after the reply is complete (a mid-stream navigation would cut the
  reply), restores the conversation on the new page and frames the section. Paths that leave
  the site are rejected by the widget as well as by the command's schema.
- The shopping memory tools now need a catalog: preferences are shopping ones.

## Consequences
- The help site uses the same TurnService, sessions, context assembly, ToolRunner,
  dispatcher, records and widget; it added one adapter (HTML import), one service, two
  tools, one event and two UI commands.
- A section is the answer unit; very long sections would need splitting (none here).
- Lexical retrieval misses wording the light stemmer cannot join (Egyptian "اغير" vs the
  page's "تغيير"); a dense leg for docs is the next step if the dev questions show it.
- Pages are imported at startup: a changed help site needs a restart (or a later refresh).
