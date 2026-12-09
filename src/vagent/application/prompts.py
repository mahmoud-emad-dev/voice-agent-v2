"""PromptRegistry: the versioned prompt fragments a turn is built from.

A few purposeful fragments, not one giant prompt and not a file per sentence:
- the core behaviour contract (`base_vN.md`): the same for every site and every model;
- the site profile template (`site_vN.md`), filled from the site's configuration;
- optionally, the rules for using the tools (`tools_vN.md`), kept apart from the core so the
  tool surface can change without rewriting the behaviour contract;
- optional model overlays (`overlays.toml`): small additions for one model profile, allowed
  only with a recorded reason and evaluation evidence (see `Overlay`).

Each fragment's version is its file name and its hash catches silent edits. Every turn
records the fragments it used, so the effective prompt can be reproduced from the repository.
"""

import hashlib
import re
import tomllib
from collections.abc import Collection
from dataclasses import dataclass
from pathlib import Path
from string import Template
from typing import Literal

from vagent.application.store_profile import abilities
from vagent.domain.sites import Site

_DIALECTS = {
    "saudi": "Saudi",
    "egyptian": "Egyptian",
    "gulf": "Gulf",
    "msa": "Modern Standard",
}
_LANGUAGES = {"ar": "Arabic", "en": "English"}
# An overlay is a short, measured mitigation, never a second prompt.
MAX_OVERLAY_CHARS = 800


@dataclass(frozen=True)
class Fragment:
    version: str
    sha: str
    text: str

    @classmethod
    def load(cls, prompt_dir: Path, version: str) -> Fragment:
        text = (prompt_dir / f"{version}.md").read_text(encoding="utf-8")
        return cls(version=version, sha=_sha(text), text=text)

    @property
    def source(self) -> str:
        return f"prompt:{self.version}#{self.sha}"


@dataclass(frozen=True)
class Overlay:
    """A model-specific addition to the core prompt for the listed model profiles.

    It may clarify formatting, placement or a measured weakness of one model. It must not
    redefine business rules, site facts, identity, authority or safety: those live in the
    core contract for every model.
    """

    version: str
    profiles: tuple[str, ...]
    text: str
    sha: str
    reason: str
    evidence: str
    date: str

    @property
    def source(self) -> str:
        return f"overlay:{self.version}#{self.sha}"


class PromptRegistry:
    def __init__(
        self,
        prompt_dir: Path,
        *,
        core: str,
        site: str,
        tools: str | None = None,
        voice: str = "voice_v2",
        cascade: str = "voice_cascade_v1",
        front: str = "voice_front_v1",
        delegate: str = "voice_delegate_v1",
        delegated: str = "delegated_v1",
    ) -> None:
        self._dir = prompt_dir
        self.core = Fragment.load(prompt_dir, core)
        self._cores = {core: self.core}
        self.site = Fragment.load(prompt_dir, site)
        # Rules for the tools, when the core leaves them out (base_v6); None: it holds them.
        self.tools = Fragment.load(prompt_dir, tools) if tools else None
        # The voice channel's rules, added after the core and site sections.
        self.voice = Fragment.load(prompt_dir, voice)
        # The cascade lane's: its reply is also the stored text, so numbers stay digits there
        # and are turned into speech afterwards (application/spoken.py).
        self.cascade = Fragment.load(prompt_dir, cascade)
        # Voice that delegates: the front's whole core prompt, the rules for passing work on
        # (also added to a connection that does both), and what a delegated worker is told
        # about its reader.
        self.front = Fragment.load(prompt_dir, front)
        self.delegate = Fragment.load(prompt_dir, delegate)
        self.delegated = Fragment.load(prompt_dir, delegated)
        self._site_template = Template(self.site.text)
        self._overlays = _load_overlays(prompt_dir / "overlays.toml")

    def overlay_for(self, profile_id: str) -> Overlay | None:
        return next((o for o in self._overlays if profile_id in o.profiles), None)

    def core_for(self, site: Site) -> Fragment:
        """The site's core prompt: the deployment's, unless its profile names its own (a
        site that is not a shop, such as a help centre: base prompts are written per kind of
        website, never branched on in code)."""
        if site.prompt is None:
            return self.core
        return self.core_named(site.prompt)

    def core_named(self, version: str) -> Fragment:
        """A core prompt by version: a site kind's, a role's or a specialist's."""
        if version not in self._cores:
            self._cores[version] = Fragment.load(self._dir, version)
        return self._cores[version]

    def version(self, core: Fragment, *, tools: bool) -> str:
        """The prompt's name in records: the core and, beside it, the tool rules it uses."""
        rules = self.tool_rules(core, tools=tools)
        return f"{core.version}+{rules.version}" if rules else core.version

    def tool_rules(self, core: Fragment, *, tools: bool) -> Fragment | None:
        """The separate tool rules for a turn with tools. Only the deployment's core leaves
        them out; a role's, a specialist's or another site kind's prompt holds its own."""
        return self.tools if tools and core is self.core else None

    def prompt_sha(self, overlay: Overlay | None, core: Fragment | None = None) -> str:
        """One hash for the effective instruction prompt: core, site template, overlay."""
        parts = [(core or self.core).sha, self.site.sha, overlay.sha if overlay else ""]
        if self.tools:
            parts.append(self.tools.sha)
        return _sha("|".join(parts))

    def render_site(
        self, site: Site, *, tools: bool = False, offered: Collection[str] = (), profile: str = ""
    ) -> str:
        """The site profile; with `tools`, the capabilities and limits of a tool turn.

        A template that names $can and $cannot (site_v3) gets them from the tools `offered`,
        not from the site's hand-written lines, and the store's business `profile`."""
        capabilities = site.capabilities + (site.tool_capabilities if tools else [])
        constraints = site.constraints
        if tools and site.tool_constraints is not None:
            constraints = site.tool_constraints
        can, cannot = abilities(offered) if tools else ([], constraints)
        dialect = ""
        if site.dialect:
            dialect = f" Most visitors write {_DIALECTS[site.dialect]} Arabic."
        # substitute (not safe_substitute): a missing placeholder is a bug, not a blank.
        return self._site_template.substitute(
            name=site.name,
            kind=site.kind,
            country=site.country,
            currency=site.currency,
            primary_language={"ar": "Arabic", "en": "English"}[site.primary_language],
            dialect_line=dialect,
            tone=site.tone,
            capabilities="; ".join(capabilities),
            constraints="; ".join(constraints) or "none",
            can="; ".join([*site.capabilities, *can]),
            cannot="; ".join(cannot) or "none",
            profile=f"\n\n{profile}" if profile else "",
        ).strip()


# Everyday English words: with none of them, Latin letters are a name ("Sony WH-1000XM6").
_ENGLISH = {
    *("a", "an", "and", "any", "are", "can", "do", "does", "for", "how", "i", "in", "is", "it"),
    *("me", "my", "of", "on", "the", "this", "that", "to", "under", "what", "where", "which"),
    *("who", "why", "with", "you", "your", "yes", "no", "hello", "hey", "hi", "thanks", "thank"),
    *("cheap", "cheapest", "compare", "help", "looking", "need", "please", "recommend", "show"),
    *("want", "good"),
}


def in_other_language(message: str, chosen: Literal["ar", "en"]) -> bool:
    """Whether the visitor really speaks the other language: a product's name does not."""
    arabic = any("\u0600" <= ch <= "\u06ff" for ch in message)
    if chosen == "en":
        return arabic and not any(ch.isascii() and ch.isalpha() for ch in message)
    return not arabic and any(w in _ENGLISH for w in re.findall(r"[a-z]+", message.lower()))


_SWITCH_HINT = {
    "ar": "«وإذا تفضّل الإنجليزي، غيّر اللغة من زر ع / EN فوق المحادثة.»",
    "en": '"If you prefer Arabic, the ع / EN button above the chat changes the language."',
}


def render_language(site: Site, chosen: Literal["ar", "en"], message: str = "") -> str:
    """The reply-language rule of a turn: the visitor's choice in the widget (its ع / EN
    switch, else the site's language) decides every reply, typed or spoken. A message in the
    other language is still answered in the chosen one, with a pointer to the switch. A
    site that names a dialect gets every Arabic reply in it.
    """
    language, other = _LANGUAGES[chosen], _LANGUAGES["en" if chosen == "ar" else "ar"]
    lines = [
        "Languages: you speak only Arabic and English, never any other language.",
        f"The visitor chose {language} in the chat widget: write and speak every reply, "
        f"the first one included, in {language}, whatever language their message is in.",
        f"If they write or speak {other} or any other language, still answer in {language}. "
        f"You cannot change it yourself: if they ask you to use {other}, you do not switch and "
        f"never say you did or that {language} is what they asked for. Tell them warmly in one "
        f"short {language} sentence that the ع / EN button at the top of the chat changes it, "
        "then go on helping.",
    ]
    # The pointer to the switch only when this message is in the other language: given as a
    # standing rule, the model added it to most replies, spoken ones included.
    if in_other_language(message, chosen):
        lines.append(
            f"This message is in {other}. Use every detail in it (who it is for, the budget, "
            f"the taste) as written, and write one reply, all of it in {language}, after the "
            f"searches it needs. It may end, only this once, with: {_SWITCH_HINT[chosen]}"
        )
    if chosen == "ar" and site.dialect and site.dialect != "msa":
        lines.append(
            f"Every Arabic reply is in everyday {_DIALECTS[site.dialect]} Arabic, the way "
            "people in the shop's country speak, even if the visitor uses another dialect."
        )
    return " ".join(lines)


def _load_overlays(path: Path) -> list[Overlay]:
    if not path.exists():
        return []
    overlays = []
    for version, entry in tomllib.loads(path.read_text(encoding="utf-8")).items():
        text = (path.parent / entry["file"]).read_text(encoding="utf-8").strip()
        if len(text) > MAX_OVERLAY_CHARS:
            raise ValueError(f"overlay {version} has {len(text)} chars (max {MAX_OVERLAY_CHARS})")
        missing = [key for key in ("profiles", "reason", "evidence", "date") if not entry.get(key)]
        if missing:
            raise ValueError(f"overlay {version} lacks {missing}")
        overlays.append(
            Overlay(
                version=version,
                profiles=tuple(entry["profiles"]),
                text=text,
                sha=_sha(text),
                reason=entry["reason"],
                evidence=entry["evidence"],
                date=str(entry["date"]),
            )
        )
    return overlays


def _sha(text: str) -> str:
    return hashlib.sha256(text.encode()).hexdigest()[:12]
