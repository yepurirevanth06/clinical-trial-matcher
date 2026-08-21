"""Golden tests for the eligibility parser, against real CT.gov text.

These are verbatim excerpts (or close paraphrases preserving the exact
phrasing that matters) from trials in the dev DB, chosen to cover the
patterns the parser is scoped to handle and a few it deliberately doesn't.
"""
from __future__ import annotations

import uuid

import pytest

from app.models.criteria import Operator
from app.models.trial import Trial, TrialStatus
from app.services.parser import parse_eligibility


@pytest.fixture
def trial() -> Trial:
    t = Trial(nct_id="NCT00000000", title="test", status=TrialStatus.RECRUITING)
    t.id = uuid.uuid4()
    return t


def _leaf(nodes, field, operator=None):
    if not nodes:
        return []
    root = nodes[0]
    return [
        n for n in root.children
        if n.field == field and (operator is None or n.operator == operator)
    ]


def test_age_range_with_gender_not_restricted(trial):
    text = (
        "Inclusion Criteria:\n\n"
        "1. During the screening visit, the age range is 40 to 80 years "
        "(including the threshold value), and gender is not restricted;"
    )
    nodes = parse_eligibility(trial, text)
    ages = _leaf(nodes, "age")
    assert {(n.operator, n.value) for n in ages} == {
        (Operator.GTE, "40"),
        (Operator.LTE, "80"),
    }
    # "gender is not restricted" must NOT produce a sex constraint.
    assert _leaf(nodes, "sex") == []


def test_age_single_bound_with_symbol(trial):
    text = "Inclusion Criteria:\n\n* Subject age \u2265 18 years old."
    nodes = parse_eligibility(trial, text)
    ages = _leaf(nodes, "age")
    assert len(ages) == 1
    assert ages[0].operator == Operator.GTE
    assert ages[0].value == "18"


def test_age_or_older_phrasing(trial):
    text = "Inclusion Criteria:\n\n* 18 years or older"
    nodes = parse_eligibility(trial, text)
    ages = _leaf(nodes, "age")
    assert len(ages) == 1
    assert (ages[0].operator, ages[0].value) == (Operator.GTE, "18")


def test_age_hyphenated_range_with_unrestricted_sex(trial):
    text = (
        "Inclusion Criteria:\n\n"
        "* Age 18-75 years old, male or female sex, English or Spanish speaking"
    )
    nodes = parse_eligibility(trial, text)
    ages = {(n.operator, n.value) for n in _leaf(nodes, "age")}
    assert ages == {(Operator.GTE, "18"), (Operator.LTE, "75")}
    assert _leaf(nodes, "sex") == []


def test_lab_threshold_with_markdown_escaped_symbols(trial):
    # CT.gov serves this text with backslash-escaped symbols, e.g. "\>=".
    text = (
        "Inclusion Criteria:\n\n"
        "* Post-bronchodilator forced expiratory volume in 1 second "
        "(post-BD FEV1) \\>= 20% and \\<= 70% of predicted value"
    )
    nodes = parse_eligibility(trial, text)
    fev1 = _leaf(nodes, "lab_values.fev1")
    assert len(fev1) == 1
    assert (fev1[0].operator, fev1[0].value) == (Operator.GTE, "20")


def test_eosinophil_count_with_escaped_bracket_and_symbol(trial):
    text = (
        "Inclusion Criteria:\n\n"
        "* Documented asthma with an eosinophilic phenotype as evidenced by "
        "a blood eosinophil count of \\>=300 cells/microliter \\[NICE, 2024\\]"
    )
    nodes = parse_eligibility(trial, text)
    eos = _leaf(nodes, "lab_values.eosinophils")
    assert len(eos) == 1
    assert (eos[0].operator, eos[0].value) == (Operator.GTE, "300")


def test_exclusion_section_sets_is_exclusion(trial):
    text = (
        "Inclusion Criteria:\n\n"
        "* 18 years or older\n\n"
        "Exclusion Criteria:\n\n"
        "* Age \u2265 65 years"
    )
    nodes = parse_eligibility(trial, text)
    inclusion_ages = [n for n in _leaf(nodes, "age") if not n.is_exclusion]
    exclusion_ages = [n for n in _leaf(nodes, "age") if n.is_exclusion]
    assert len(inclusion_ages) == 1
    assert len(exclusion_ages) == 1


def test_pure_clinical_narrative_parses_to_nothing(trial):
    # Disease-specific diagnostic criteria are explicitly out of scope.
    text = (
        "Inclusion Criteria:\n\n"
        "* Documented clinical diagnosis of asthma for greater than or "
        "equal to 2 years as per NHLBI guidelines or GINA guidelines"
    )
    nodes = parse_eligibility(trial, text)
    assert nodes == []


def test_no_criteria_text_returns_empty_list(trial):
    assert parse_eligibility(trial, None) == []
    assert parse_eligibility(trial, "") == []


def test_unwhitelisted_lab_name_is_skipped(trial):
    # "CAAT" score isn't in the whitelist -- must not be guessed at.
    text = "Inclusion Criteria:\n\n* Chronic Airways Assessment Test (CAAT) \u226510"
    nodes = parse_eligibility(trial, text)
    assert nodes == []


def test_parsed_leaves_are_wrapped_in_a_single_root_and_node(trial):
    text = "Inclusion Criteria:\n\n* 18 years or older"
    nodes = parse_eligibility(trial, text)
    assert len(nodes) == 1
    root = nodes[0]
    assert root.node_type.value == "and"
    assert root.is_exclusion is False
    assert root.parent_id is None
    assert len(root.children) == 1
    assert root.children[0].parent is root
