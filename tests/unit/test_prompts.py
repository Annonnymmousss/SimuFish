"""The prompt registry: files in, versioned renders out."""

from __future__ import annotations

from pathlib import Path

import pytest
from app.agents.prompts import (
    REQUIRED_SECTIONS,
    PromptContractError,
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
        # Literal JSON examples are supported (see escaped-brace test above).
        # The failure is an unexpanded variable, not the presence of any brace.
        assert all(f"{{{variable}}}" not in rendered.text for variable in template.variables)


# ------------------------------------------------------------------ the contract


def _agent_prompt(tmp_path: Path, name: str, *, sections: list[str]) -> PromptRegistry:
    body = "\n\n".join(f"## {section}\nText for {section.lower()}." for section in sections)
    (tmp_path / f"{name}.md").write_text(body)
    return PromptRegistry(tmp_path)


def test_a_complete_agent_prompt_validates(tmp_path: Path) -> None:
    registry = _agent_prompt(tmp_path, "persona.turn", sections=list(REQUIRED_SECTIONS))
    registry.get("persona.turn").validate()
    assert registry.validate_all() == ["persona.turn"]


def test_a_prompt_without_an_abstention_rule_is_rejected(tmp_path: Path) -> None:
    """The section most easily forgotten, and the one the PRD's abstention target needs."""
    registry = _agent_prompt(
        tmp_path, "persona.turn", sections=["Role", "Task", "Output", "Constraints"]
    )
    with pytest.raises(PromptContractError, match="When you do not know"):
        registry.validate_all()


def test_the_error_lists_every_missing_section(tmp_path: Path) -> None:
    registry = _agent_prompt(tmp_path, "analyst.report", sections=["Role"])
    with pytest.raises(PromptContractError) as caught:
        registry.get("analyst.report").validate()
    assert "Task" in str(caught.value) and "Output" in str(caught.value)


def test_section_headings_are_matched_case_insensitively(tmp_path: Path) -> None:
    (tmp_path / "a.b.md").write_text(
        "## role\nx\n\n## TASK\nx\n\n## inputs\nx\n\n## Output\nx\n\n"
        "## constraints\nx\n\n## When You Do Not Know\nx"
    )
    PromptRegistry(tmp_path).get("a.b").validate()


def test_utility_prompts_are_exempt_but_everything_else_is_not(tmp_path: Path) -> None:
    (tmp_path / "smoke.ping.md").write_text("Answer briefly.")
    (tmp_path / "judge.verdict.md").write_text("Answer briefly.")
    registry = PromptRegistry(tmp_path)

    assert registry.get("smoke.ping").is_utility is True
    registry.get("smoke.ping").validate()  # exempt: plumbing, no agent behind it

    assert registry.get("judge.verdict").is_utility is False
    with pytest.raises(PromptContractError):
        registry.get("judge.verdict").validate()


def test_sections_are_reported_in_order(tmp_path: Path) -> None:
    registry = _agent_prompt(tmp_path, "x.y", sections=["Role", "Task", "Output"])
    assert registry.get("x.y").sections == ("Role", "Task", "Output")
    assert registry.get("x.y").missing_sections() == (
        "Inputs",
        "Constraints",
        "When you do not know",
    )


def test_every_shipped_template_satisfies_the_contract() -> None:
    """Runs in CI, so a non-compliant agent prompt cannot land."""
    assert PromptRegistry().validate_all()


def test_a_heading_with_no_body_does_not_satisfy_the_contract(tmp_path: Path) -> None:
    """Five empty headings used to pass. A section is its content, not its title."""
    (tmp_path / "persona.turn.md").write_text(
        "## Role\n\n## Task\nDecide.\n\n## Inputs\n- feed: posts\n\n"
        "## Output\nJSON.\n\n## Constraints\nUse the feed.\n\n## When you do not know\nSay unknown."
    )
    template = PromptRegistry(tmp_path).get("persona.turn")

    assert template.missing_sections() == ()
    assert template.empty_sections() == ("Role",)
    with pytest.raises(PromptContractError, match="empty section"):
        template.validate()


def test_every_problem_is_reported_in_one_pass(tmp_path: Path) -> None:
    (tmp_path / "persona.turn.md").write_text(
        "## Role\n\n## Task\nAct as {name} using {feed}.\n\n## Inputs\n- name: who you are\n"
    )
    with pytest.raises(PromptContractError) as caught:
        PromptRegistry(tmp_path).get("persona.turn").validate()

    message = str(caught.value)
    assert "missing section(s)" in message  # Output, Constraints, abstention
    assert "empty section(s): Role" in message
    assert "feed" in message, "the undocumented variable should be named too"


def test_inputs_must_explain_every_declared_variable(tmp_path: Path) -> None:
    """The placeholders tell the code what to substitute; Inputs tells the model what it means."""
    (tmp_path / "persona.turn.md").write_text(
        "## Role\nYou are {name}.\n\n## Task\nChoose.\n\n"
        "## Inputs\n- name: who you are\n\n"
        "## Output\nJSON.\n\n## Constraints\nOnly the feed.\n\n## When you do not know\nSay so."
        "\n\nFeed: {feed}\nMemories: {memories}"
    )
    template = PromptRegistry(tmp_path).get("persona.turn")

    assert template.undocumented_variables() == ("feed", "memories")
    with pytest.raises(PromptContractError, match="not explained under 'Inputs'"):
        template.validate()


def test_a_fully_documented_prompt_passes(tmp_path: Path) -> None:
    (tmp_path / "persona.turn.md").write_text(
        "## Role\nYou are {name}, a {archetype}.\n\n"
        "## Task\nChoose exactly one action.\n\n"
        "## Inputs\n- name: who you are\n- archetype: your kind of actor\n"
        "- feed: public posts since your last turn, newest first\n\n"
        '## Output\nJSON: {{"action": "..."}}\n\n'
        "## Constraints\nUse only the feed.\n\n"
        "## When you do not know\nChoose `wait` rather than inventing a reason.\n\n"
        "Feed:\n{feed}"
    )
    template = PromptRegistry(tmp_path).get("persona.turn")
    template.validate()
    assert template.variables == {"name", "archetype", "feed"}


@pytest.mark.parametrize(
    ("documented_as", "still_undocumented"),
    [
        ("feed: public posts since your last turn", False),
        ("feedback: how customers responded", True),
        ("the feed, newest first", False),
        ("feeds: a list of feeds", True),
    ],
    ids=["exact", "longer-word", "in-prose", "plural"],
)
def test_variables_are_matched_as_whole_words(
    tmp_path: Path, documented_as: str, still_undocumented: bool
) -> None:
    """A substring test would accept `feed` as documented by the word `feedback`."""
    (tmp_path / "p.q.md").write_text(
        "## Role\nYou are x.\n\n## Task\nAct on the feed.\n\n"
        f"## Inputs\n- {documented_as}\n\n"
        "## Output\nJSON.\n\n## Constraints\nOnly the feed.\n"
        "\n## When you do not know\nSay so.\n\nFeed: {feed}"
    )
    template = PromptRegistry(tmp_path).get("p.q")
    assert (template.undocumented_variables() == ("feed",)) is still_undocumented


def test_an_underscored_name_does_not_document_its_prefix(tmp_path: Path) -> None:
    """`agent` is not documented by `agent_id` alone: `_` is a word character."""
    (tmp_path / "p.q.md").write_text(
        "## Role\nx\n\n## Task\nx\n\n## Inputs\n- agent_id: identifier of the actor\n\n"
        "## Output\nx\n\n## Constraints\nx\n\n## When you do not know\nx\n\nActor: {agent}"
    )
    assert PromptRegistry(tmp_path).get("p.q").undocumented_variables() == ("agent",)
