"""The prompt registry: files in, versioned renders out."""

from __future__ import annotations

from pathlib import Path

import pytest
from app.agents.prompts import (
    PromptNotFoundError,
    PromptRegistry,
    PromptTemplate,
    PromptVariableError,
)


@pytest.fixture
def registry(tmp_path: Path) -> PromptRegistry:
    (tmp_path / "persona.turn.md").write_text(
        "You are {name}, a {archetype}.\n\nThe feed says: {feed}"
    )
    (tmp_path / "static.note.md").write_text("No variables here.")
    return PromptRegistry(tmp_path)


def test_a_template_renders_its_variables(registry: PromptRegistry) -> None:
    rendered = registry.render("persona.turn", name="Priya", archetype="investor", feed="price cut")
    assert rendered.text == "You are Priya, a investor.\n\nThe feed says: price cut"
    assert rendered.name == "persona.turn"


def test_the_version_is_a_stable_content_hash(registry: PromptRegistry) -> None:
    first = registry.version("persona.turn")
    assert first.startswith("persona.turn@")
    assert first == PromptRegistry(registry._directory).version("persona.turn")


def test_editing_a_template_changes_its_version(tmp_path: Path) -> None:
    """This is what invalidates recorded responses after a prompt edit."""
    path = tmp_path / "p.md"
    path.write_text("Answer briefly: {q}")
    before = PromptRegistry(tmp_path).version("p")

    path.write_text("Answer in one sentence: {q}")
    after = PromptRegistry(tmp_path).version("p")
    assert before != after


def test_a_missing_variable_fails_before_the_model_sees_it(registry: PromptRegistry) -> None:
    with pytest.raises(PromptVariableError, match="missing=\\['feed'\\]"):
        registry.render("persona.turn", name="Priya", archetype="investor")


def test_an_unexpected_variable_is_also_an_error(registry: PromptRegistry) -> None:
    """A renamed placeholder would otherwise silently drop the value."""
    with pytest.raises(PromptVariableError, match="unexpected=\\['rounds'\\]"):
        registry.render("static.note", rounds=20)


def test_an_unknown_template_names_the_path_it_looked_for(registry: PromptRegistry) -> None:
    with pytest.raises(PromptNotFoundError, match=r"persona\.missing\.md"):
        registry.render("persona.missing")


def test_templates_are_read_once(registry: PromptRegistry, tmp_path: Path) -> None:
    first = registry.render("static.note").text
    (tmp_path / "static.note.md").write_text("Changed on disk.")
    assert registry.render("static.note").text == first, "the registry should cache"


def test_escaped_braces_survive_rendering() -> None:
    template = PromptTemplate(name="json", source='Return {{"verdict": "..."}} for {claim}')
    assert template.variables == {"claim"}
    assert template.render(claim="x").text == 'Return {"verdict": "..."} for x'


def test_names_lists_what_is_on_disk(registry: PromptRegistry) -> None:
    assert registry.names() == ["persona.turn", "static.note"]


def test_the_shipped_templates_all_render_with_their_declared_variables() -> None:
    """Guards against a template that cannot be rendered at all."""
    shipped = PromptRegistry()
    for name in shipped.names():
        template = shipped.get(name)
        rendered = template.render(**dict.fromkeys(template.variables, "x"))
        assert rendered.version == template.version
        assert "{" not in rendered.text.replace("{{", "").replace("}}", "")
