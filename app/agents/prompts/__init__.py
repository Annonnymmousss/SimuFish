"""Prompt registry: prompts are files, and every call records which version it used.

A prompt is a Markdown file under `templates/`. Its *version* is a hash of its
bytes, which is attached to each request and therefore forms part of the response
cache key and the token-ledger row — editing a prompt automatically invalidates
its recordings instead of silently replaying answers to the old wording.

Agent prompts must satisfy a **contract**: every one declares who the model is,
what to produce, the exact output shape, the constraints, and when to abstain.
The abstention section is not decoration — the PRD targets >=90% abstention on
unanswerable questions, and an agent cannot refuse if its prompt never told it
how. See `README.md` in this package; `PromptRegistry.validate_all()` enforces it
and a unit test runs it over everything shipped.

    prompts = PromptRegistry()
    rendered = prompts.render("smoke.ping", question="what is agent memory for?")
    request = ChatRequest(messages=..., prompt_version=rendered.version)

Variables use `{name}` and are checked at render time: a missing one is an error
here rather than a literal `{name}` reaching a model.
"""

from __future__ import annotations

import hashlib
import re
from dataclasses import dataclass
from functools import cached_property
from pathlib import Path

TEMPLATE_DIR = Path(__file__).parent / "templates"
TEMPLATE_SUFFIX = ".md"

#: Sections every agent prompt must have, as `## ` headings, each with a body.
#: `Inputs` is not redundant with the `{placeholders}`: those tell the code what to
#: substitute, while this tells the model what each value *means* ("memories:
#: retrieved observations whose ids you must cite").
REQUIRED_SECTIONS = ("Role", "Task", "Inputs", "Output", "Constraints", "When you do not know")
#: The section that must document every declared variable.
INPUTS_SECTION = "Inputs"
#: Name prefixes exempt from the contract: plumbing with no agent behind it.
#: `smoke.*` are health probes; `system.*` are formatting and repair instructions
#: appended by the structured-output runner. They are still templates — every
#: instruction we send a model lives in a file — but they have no role, no task
#: and nothing to abstain from. Everything else is an agent prompt.
UTILITY_PREFIXES = ("smoke.", "system.")
_SECTION = re.compile(r"^##\s+(.+?)\s*$", re.MULTILINE)
#: `{variable}` but not `{{escaped}}`.
_PLACEHOLDER = re.compile(r"(?<!\{)\{([a-z_][a-z0-9_]*)\}(?!\})")
_VERSION_LENGTH = 12


class PromptNotFoundError(KeyError):
    """The template does not exist. A typo, not a runtime condition."""


class PromptVariableError(ValueError):
    """Variables were missing or unexpected at render time."""


class PromptContractError(ValueError):
    """An agent prompt is missing part of the contract (see REQUIRED_SECTIONS)."""


@dataclass(frozen=True, slots=True)
class RenderedPrompt:
    name: str
    version: str
    text: str


# No slots: `cached_property` needs a __dict__, and there are only a handful of
# templates, so the memory saving would be meaningless anyway.
@dataclass(frozen=True)
class PromptTemplate:
    name: str
    source: str

    @cached_property
    def version(self) -> str:
        """Short content hash — stable across machines, changes on any edit."""
        digest = hashlib.sha256(self.source.encode()).hexdigest()[:_VERSION_LENGTH]
        return f"{self.name}@{digest}"

    @cached_property
    def variables(self) -> frozenset[str]:
        return frozenset(_PLACEHOLDER.findall(self.source))

    @cached_property
    def sections(self) -> tuple[str, ...]:
        """`## ` headings, in order."""
        return tuple(_SECTION.findall(self.source))

    @cached_property
    def blocks(self) -> dict[str, str]:
        """Casefolded heading -> body text, so emptiness is checkable."""
        # re.split with a capturing group yields [preamble, heading, body, ...].
        parts = _SECTION.split(self.source)
        return {
            parts[i].strip().casefold(): parts[i + 1].strip() for i in range(1, len(parts) - 1, 2)
        }

    @property
    def is_utility(self) -> bool:
        """Utility prompts are plumbing and exempt from the agent contract."""
        return self.name.startswith(UTILITY_PREFIXES)

    def missing_sections(self) -> tuple[str, ...]:
        return tuple(s for s in REQUIRED_SECTIONS if s.casefold() not in self.blocks)

    def empty_sections(self) -> tuple[str, ...]:
        """Present but blank. A heading alone satisfies nothing."""
        return tuple(
            s
            for s in REQUIRED_SECTIONS
            if s.casefold() in self.blocks and not self.blocks[s.casefold()]
        )

    def undocumented_variables(self) -> tuple[str, ...]:
        """Variables the `Inputs` section never explains to the model.

        Matched on whole words: a substring test would accept `feed` as documented
        because the section happens to mention `feedback`. Since `\b` treats `_` as a
        word character, the name `agent_id` does not document a variable called
        `agent` either — though prose mentioning `agent` on the same line does, which
        is the right outcome: the point is whether the model was told what it means.
        """
        inputs = self.blocks.get(INPUTS_SECTION.casefold(), "")
        return tuple(
            sorted(
                name for name in self.variables if not re.search(rf"\b{re.escape(name)}\b", inputs)
            )
        )

    def validate(self) -> None:
        """Raise unless this prompt satisfies the contract (utilities are exempt).

        Reports every problem at once: fixing a prompt should take one pass.
        """
        if self.is_utility:
            return
        problems: list[str] = []
        if missing := self.missing_sections():
            problems.append(f"missing section(s): {', '.join(missing)}")
        if empty := self.empty_sections():
            problems.append(f"empty section(s): {', '.join(empty)}")
        if undocumented := self.undocumented_variables():
            problems.append(
                f"variable(s) not explained under '{INPUTS_SECTION}': {', '.join(undocumented)}"
            )
        if problems:
            raise PromptContractError(
                f"{self.name} breaks the prompt contract — "
                + "; ".join(problems)
                + f". Agent prompts declare: {', '.join(REQUIRED_SECTIONS)}."
            )

    def render(self, **values: object) -> RenderedPrompt:
        missing = self.variables - values.keys()
        unexpected = values.keys() - self.variables
        if missing or unexpected:
            raise PromptVariableError(
                f"{self.name}: missing={sorted(missing)} unexpected={sorted(unexpected)}"
            )
        text = self.source
        for key, value in values.items():
            text = text.replace(f"{{{key}}}", str(value))
        return RenderedPrompt(
            name=self.name, version=self.version, text=text.replace("{{", "{").replace("}}", "}")
        )


class PromptRegistry:
    """Loads templates from disk once and renders them by name."""

    def __init__(self, directory: Path | None = None) -> None:
        self._directory = directory or TEMPLATE_DIR
        self._templates: dict[str, PromptTemplate] = {}

    def _load(self, name: str) -> PromptTemplate:
        # Flat files named `<area>.<prompt>.md`; dots are part of the name, not a path.
        path = self._directory / f"{name}{TEMPLATE_SUFFIX}"
        if not path.is_file():
            raise PromptNotFoundError(f"no prompt template at {path}")
        return PromptTemplate(name=name, source=path.read_text().strip())

    def get(self, name: str) -> PromptTemplate:
        if name not in self._templates:
            self._templates[name] = self._load(name)
        return self._templates[name]

    def render(self, name: str, /, **values: object) -> RenderedPrompt:
        """Positional-only `name`, so a template may itself have a `{name}` variable."""
        return self.get(name).render(**values)

    def version(self, name: str) -> str:
        return self.get(name).version

    def validate_all(self) -> list[str]:
        """Validate every template on disk. Returns the names checked."""
        names = self.names()
        for name in names:
            self.get(name).validate()
        return names

    def names(self) -> list[str]:
        return sorted(
            path.name.removesuffix(TEMPLATE_SUFFIX)
            for path in self._directory.glob(f"*{TEMPLATE_SUFFIX}")
        )
