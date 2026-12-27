"""Section order rule: editorial weight first, then config.yaml section_seeds as a guideline."""
from pathlib import Path

from lib.llm import get_prompt
from lib.prompts._section_order import section_order_text

SEEDS = ["Cybersecurity and Hacks", "AI Safety and Risk", "Culture, Media and Social Trends"]
LIST = "1. Cybersecurity and Hacks\n2. AI Safety and Risk\n3. Culture, Media and Social Trends"
OLD_RULE = "markets/compute, policy, security"


def test_text_has_rule_and_numbered_list():
    t = section_order_text(SEEDS)
    assert "editorial weight and newsworthiness first" in t
    assert "guideline" in t and "related stories together" in t
    assert "lighter items" in t and "end" in t
    assert LIST in t


def test_text_without_seeds_keeps_rule():
    t = section_order_text([])
    assert "editorial weight and newsworthiness first" in t
    assert "1." not in t


def _render_edition(name, **extra):
    from lib.prompts import critique_edition_issue, edit_edition, improve_edition_issue
    mod = {"edit_edition": edit_edition, "critique_edition_issue": critique_edition_issue,
           "improve_edition_issue": improve_edition_issue}[name]
    base = dict(kicker_count=3, recent_kickers=[], docs="D", section_order=SEEDS)
    if name == "edit_edition":
        inp = mod.EditEditionInput(sections=[], **base)
    elif name == "critique_edition_issue":
        inp = mod.CritiqueEditionIssueInput(issue_json="{}", **base)
    else:
        inp = mod.ImproveEditionIssueInput(issue_json="{}", feedback="f", **base)
    return mod.render_user_prompt(inp), get_prompt(name).system_prompt


def test_edition_prompts_carry_order_and_drop_old_rule():
    for name in ("edit_edition", "critique_edition_issue", "improve_edition_issue"):
        user, system = _render_edition(name)
        assert LIST in user, name
        assert OLD_RULE not in user and OLD_RULE not in system, name


def test_house_style_drops_fixed_middle_order():
    hs = Path("docs/style/house-style.md").read_text()
    assert OLD_RULE not in hs
    assert "section_seeds" in hs


def test_daily_newsletter_prompts_carry_order():
    from lib.prompts.critique_newsletter import CritiqueNewsletterInput
    from lib.prompts.improve_newsletter import ImproveNewsletterInput
    c = get_prompt("critique_newsletter")
    i = get_prompt("improve_newsletter")
    cu = c.user_prompt.format(**CritiqueNewsletterInput(
        newsletter_markdown="NL", section_order=SEEDS).model_dump())
    iu = i.user_prompt.format(**ImproveNewsletterInput(
        newsletter_markdown="NL", critique="C", section_order=SEEDS).model_dump())
    assert LIST in cu and LIST in iu


def test_consolidate_says_seed_order_is_used_later():
    s = get_prompt("consolidate_cluster_names").system_prompt
    assert "has no order" not in s
    assert "order of `final_names` does not matter" in s
