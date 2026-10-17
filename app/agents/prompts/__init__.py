"""Prompt registry: prompts are files, and every call records which version it used.

A prompt is a Markdown file under `templates/`. Its *version* is a hash of its
bytes, which is attached to each request and therefore forms part of the response
cache key — editing a prompt automatically invalidates its recordings instead of
silently replaying answers to the old wording.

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
#: `{variable}` but not `{{escaped}}`.
_PLACEHOLDER = re.compile(r"(?<!\{)\{([a-z_][a-z0-9_]*)\}(?!\})")
_VERSION_LENGTH = 12


class PromptNotFoundError(KeyError):
    """The template does not exist. A typo, not a runtime condition."""


class PromptVariableError(ValueError):
    """Variables were missing or unexpected at render time."""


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

    def names(self) -> list[str]:
        return sorted(
            path.name.removesuffix(TEMPLATE_SUFFIX)
            for path in self._directory.glob(f"*{TEMPLATE_SUFFIX}")
        )
