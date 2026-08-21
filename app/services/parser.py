"""Free-text eligibility criteria parser -- narrow by design.

CT.gov eligibility text is unstructured prose with wide variation across
~1,800 trials and no shared schema. Rather than attempt a general parser,
this handles a deliberately small set of patterns worth getting right:
numeric age bounds, explicit single-sex restriction, and a short whitelist
of named lab/measurement thresholds. Everything else -- disease-specific
diagnostic criteria, prior-therapy history, procedural requirements -- is
left unparsed rather than guessed at. Coverage is measured, not assumed;
see scripts/measure_parser_coverage.py and the README for the real number.
"""

from __future__ import annotations

import re

from app.models.criteria import CriteriaNode, NodeType, Operator
from app.models.trial import Trial

# --- preprocessing -----------------------------------------------------------

# CT.gov serves eligibility text as CommonMark, which backslash-escapes
# characters that would otherwise read as markdown syntax (*, [, ], <, >).
# That escaping is meaningless once we're just pattern-matching prose, and
# left in place it silently breaks every symbol-based regex below --
# "\>=" never matches ">=". Strip it before anything else runs.
_MD_ESCAPE = re.compile(r"\\([\\`*_{}\[\]()#+\-.!<>])")


def _unescape(text: str) -> str:
    return _MD_ESCAPE.sub(r"\1", text)


_HEADER_RE = re.compile(r"(?im)^\s*\*?\s*(inclusion|exclusion)\s+criteria\s*:?\s*$")

# List items appear as "1.", "*", or "-" across different trials; sometimes
# one item per physical line, sometimes wrapped. Each bullet/number marker
# starts a new item; wrapped continuation lines ride along until the next
# marker.
_ITEM_SPLIT_RE = re.compile(r"(?m)^\s*(?:\d+\.|\*|-)\s+")


def _split_sections(text: str) -> list[tuple[bool, str]]:
    """Split raw eligibility text into (is_exclusion, section_text) chunks.

    Trials that never write an explicit "Exclusion Criteria:" header (some
    don't) are treated as entirely inclusion criteria -- correct in every
    case observed so far, since CT.gov trials without an exclusion section
    simply don't have exclusion-specific requirements.
    """
    text = _unescape(text)
    matches = list(_HEADER_RE.finditer(text))
    if not matches:
        return [(False, text)]

    sections: list[tuple[bool, str]] = []
    for idx, m in enumerate(matches):
        is_exclusion = m.group(1).lower() == "exclusion"
        start = m.end()
        end = matches[idx + 1].start() if idx + 1 < len(matches) else len(text)
        sections.append((is_exclusion, text[start:end]))
    return sections


def _split_items(section_text: str) -> list[str]:
    parts = _ITEM_SPLIT_RE.split(section_text)
    # First element is whatever preceded the first marker (usually blank).
    return [p.strip() for p in parts[1:] if p.strip()]


# --- age --------------------------------------------------------------------

_SYM_GTE = r"(?:>=|≥)"
_SYM_LTE = r"(?:<=|≤)"

_AGE_RANGE_RE = re.compile(
    r"(?i)\bage\b[^.\n]{0,25}?\b(\d{1,3})\s*(?:to|-|–)\s*(\d{1,3})\s*years"
)
_AGE_BETWEEN_RE = re.compile(
    r"(?i)\bbetween\b\s*(\d{1,3})\s*(?:to|-|–)\s*(\d{1,3})\s*years"
)
_AGE_GTE_RE = re.compile(rf"(?i)\bage\b[^.\n]{{0,10}}?{_SYM_GTE}\s*(\d{{1,3}})\s*years")
_AGE_LTE_RE = re.compile(rf"(?i)\bage\b[^.\n]{{0,10}}?{_SYM_LTE}\s*(\d{{1,3}})\s*years")
_AGE_OR_OLDER_RE = re.compile(r"(?i)\b(\d{1,3})\s*years?(?:\s*of age)?\s*or older\b")


def _parse_age(line: str) -> list[tuple[Operator, str]]:
    """Return [(GTE, low), (LTE, high)] for a range, or a single bound."""
    for range_re in (_AGE_RANGE_RE, _AGE_BETWEEN_RE):
        m = range_re.search(line)
        if m:
            low, high = int(m.group(1)), int(m.group(2))
            return [(Operator.GTE, str(low)), (Operator.LTE, str(high))]

    m = _AGE_OR_OLDER_RE.search(line)
    if m:
        return [(Operator.GTE, m.group(1))]

    m = _AGE_GTE_RE.search(line)
    if m:
        return [(Operator.GTE, m.group(1))]

    m = _AGE_LTE_RE.search(line)
    if m:
        return [(Operator.LTE, m.group(1))]

    return []


# --- sex ----------------------------------------------------------------

# Deliberately narrow: "male or female", "regardless of gender", and
# "gender is not restricted" are statements that sex is NOT a constraint --
# parsing them as a constraint would silently exclude eligible patients.
# Only phrasing that names a single sex as a requirement is parsed.
_SEX_UNRESTRICTED_RE = re.compile(
    r"(?i)\b(male or female|female or male|regardless of (?:sex|gender)|"
    r"gender is not restricted|sex is not restricted|any (?:sex|gender))\b"
)
_SEX_RE = re.compile(r"(?i)\b(male|female|women|men)\s+only\b|\bmust be (male|female)\b")


def _parse_sex(line: str) -> str | None:
    if _SEX_UNRESTRICTED_RE.search(line):
        return None
    m = _SEX_RE.search(line)
    if not m:
        return None
    word = (m.group(1) or m.group(2)).lower()
    return "female" if word in ("female", "women") else "male"


# --- lab thresholds -------------------------------------------------------

# Small whitelist on purpose, matching the evaluator's own whitelisted
# field registry: an unrecognised label is more likely a mis-parse than a
# genuinely new field, so unknown names are skipped rather than guessed.
_LAB_ALIASES: dict[str, str] = {
    "fev1": "fev1",
    "egfr": "egfr",
    "hba1c": "hba1c",
    "eosinophil count": "eosinophils",
    "blood eosinophil count": "eosinophils",
}

_SYMBOL_TO_OP = {
    ">=": Operator.GTE, "≥": Operator.GTE,
    "<=": Operator.LTE, "≤": Operator.LTE,
    ">": Operator.GT, "<": Operator.LT,
}
_LAB_RE = re.compile(
    r"(?i)\b(" + "|".join(re.escape(k) for k in _LAB_ALIASES) + r")\b"
    r"[^.\n]{0,15}?(>=|<=|≥|≤|>|<)\s*(\d+(?:\.\d+)?)"
)


def _parse_lab(line: str) -> tuple[str, Operator, str] | None:
    m = _LAB_RE.search(line)
    if not m:
        return None
    name, symbol, value = m.group(1).lower(), m.group(2), m.group(3)
    key = _LAB_ALIASES.get(name)
    if key is None:
        return None
    return key, _SYMBOL_TO_OP[symbol], value


# --- entry point -----------------------------------------------------------


def parse_eligibility(trial: Trial, text: str | None) -> list[CriteriaNode]:
    """Best-effort parse of free-text eligibility criteria into leaf nodes.

    Returns an empty list if nothing recognisable was found -- callers
    should not create a node for a trial with zero parsed leaves, since an
    AND over zero children evaluates to PASS (see _combine_and), which
    would silently claim "no criteria" as "everyone is eligible".
    """
    if not text:
        return []

    leaves: list[CriteriaNode] = []
    ordering = 0

    for is_exclusion, section_text in _split_sections(text):
        for item in _split_items(section_text):
            age_bounds = _parse_age(item)
            for op, value in age_bounds:
                leaves.append(
                    CriteriaNode(
                        trial_id=trial.id,
                        node_type=NodeType.LEAF,
                        is_exclusion=is_exclusion,
                        ordering=ordering,
                        field="age",
                        operator=op,
                        value=value,
                        raw_text=item[:1000],
                    )
                )
                ordering += 1
            if age_bounds:
                continue  # one criterion per item, avoid double-parsing a line

            sex = _parse_sex(item)
            if sex is not None:
                leaves.append(
                    CriteriaNode(
                        trial_id=trial.id,
                        node_type=NodeType.LEAF,
                        is_exclusion=is_exclusion,
                        ordering=ordering,
                        field="sex",
                        operator=Operator.EQ,
                        value=sex,
                        raw_text=item[:1000],
                    )
                )
                ordering += 1
                continue

            lab = _parse_lab(item)
            if lab is not None:
                key, op, value = lab
                leaves.append(
                    CriteriaNode(
                        trial_id=trial.id,
                        node_type=NodeType.LEAF,
                        is_exclusion=is_exclusion,
                        ordering=ordering,
                        field=f"lab_values.{key}",
                        operator=op,
                        value=value,
                        raw_text=item[:1000],
                    )
                )
                ordering += 1
                continue
            # No match: skip, per the narrow-scope design.

    if not leaves:
        return []

    root = CriteriaNode(
        trial_id=trial.id,
        node_type=NodeType.AND,
        is_exclusion=False,
        ordering=0,
    )
    for leaf in leaves:
        leaf.parent = root
    return [root]
