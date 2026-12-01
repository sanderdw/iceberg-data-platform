"""Code checks on what the agent tells the person: the same verdict every time, no LLM.

An explanation is paragraphs. A paragraph that states a fact cites the findings it rests on, as
[F-3a9c1d-4]. The checks:

- `grounded`: every figure in a paragraph is a value of a finding it cites, of the plan the agent saved, or one
  the person gave. Dates are not figures.
- `cited`: every paragraph with a figure about the data (not from the plan or the person) cites a finding.
- `covered`: every finding of high severity was explained (cited, or shown with show_finding) before
  the plan was saved.
- `terms_explained`: a term of the glossary is used only after its concept card was shown, or is explained
  in the sentence that first uses it.

The chat runs `grounded` and `cited` on every answer; the agent evaluation runs all four.
"""

import json
import math
import re

from ml.glossary import FINDINGS as MEANINGS

CITATION = re.compile(r"\[((?:F-[a-f0-9]{6}-\d{1,4})(?:\s*,\s*F-[a-f0-9]{6}-\d{1,4})*)\]")
FINDING = re.compile(r"F-[a-f0-9]{6}-\d{1,4}")
NUMBER = re.compile(r"(?<![\w.])[-−]?\d{1,3}(?:,\d{3})+(?:\.\d+)?%?|(?<![\w.])[-−]?\d+(?:\.\d+)?%?")
# Framing numbers that are not facts about the data: "1 in 10", "of 100 rows", "five folds".
FRAMING = {0, 1, 2, 3, 4, 5, 10, 100, 1000}
TERMS = {
    "leakage": ("leakage", "leaks", "leak"),
    "baseline": ("baseline",),
    "holdout": ("test part", "held-out", "holdout"),
    "cross_validation": ("cross-validation", "cross-validated"),
    "overfitting": ("overfitting", "overfit"),
    "calibration": ("calibration", "calibrated"),
    "threshold": ("threshold", "cut-off"),
    "precision_recall": ("precision", "recall"),
    "skill": ("skill",),
}


def paragraphs(text):
    return [p.strip() for p in re.split(r"\n\s*\n", text or "") if p.strip()]


def citations(paragraph):
    return [i for group in CITATION.findall(paragraph) for i in FINDING.findall(group)]


def figures(paragraph):
    """The numbers a paragraph states, without the citations and list numbering."""
    text = CITATION.sub(" ", paragraph)
    text = re.sub(r"(?m)^\s*\d+[.)]\s", " ", text)  # "1. First step"
    text = re.sub(r"`[^`]*`", " ", text)  # column names and ids in code spans
    text = re.sub(r"\b\d{4}-\d{2}-\d{2}(?:[ T]\d{2}:\d{2}(?::\d{2})?)?\b", " ", text)  # dates and times
    found = []
    for match in NUMBER.finditer(text):
        raw = match.group().replace("−", "-")
        percent = raw.endswith("%")
        value = float(raw.rstrip("%").replace(",", ""))
        decimals = len(raw.rstrip("%").split(".")[1]) if "." in raw else 0
        found.append({"text": match.group(), "value": value, "percent": percent, "decimals": decimals})
    return found


def numbers(value):
    """Every number in a finding's evidence (or an answer), nested or not."""
    if isinstance(value, bool):
        return []
    if isinstance(value, (int, float)):
        return [float(value)] if math.isfinite(value) else []
    if isinstance(value, dict):
        return [n for v in value.values() for n in numbers(v)]
    if isinstance(value, (list, tuple)):
        return [n for v in value for n in numbers(v)]
    if isinstance(value, str):
        return [float(m.group().replace(",", "")) for m in re.finditer(r"-?\d+(?:\.\d+)?", value)]
    return []


def matches(figure, allowed):
    """A figure matches a value when it is that value as written: rounded, as a percentage, or with thousands."""
    value, decimals = figure["value"], figure["decimals"]
    if not figure["percent"] and value.is_integer() and abs(value) in FRAMING:
        return True
    tolerance = 0.5 * 10 ** -decimals + 1e-9
    for candidate in allowed:
        options = [candidate, candidate * 100] if figure["percent"] or abs(candidate) <= 1 else [candidate]
        for option in options:
            if abs(option - value) <= tolerance or (abs(option) >= 100 and abs(option - value) <= abs(option) * 0.005):
                return True
    return False


def check_answer(text, findings, answers=(), plan_numbers=()):
    """grounded and cited for one answer. `findings` maps id → finding; `answers` is what the person said;
    `plan_numbers` are the numbers of the plans the agent saved (the test share, the costs)."""
    known = [n for a in answers for n in numbers(a)] + list(plan_numbers)
    ungrounded, uncited, unknown = [], [], []
    for index, paragraph in enumerate(paragraphs(text)):
        cited = citations(paragraph)
        unknown += [i for i in cited if i not in findings]
        # A cited finding's evidence, its reading (the same figures in words, with the fixed scale of a measure)
        # and the fixed meaning of its code ("AUC from 0.5, no better than guessing").
        allowed = [n for i in cited if i in findings for n in numbers(findings[i].get("evidence")) +
                   numbers(findings[i].get("reading") or "") +
                   numbers(MEANINGS.get(findings[i].get("code"), ""))] + known
        about_data = []
        for figure in figures(paragraph):
            if not matches(figure, allowed):
                ungrounded.append({"paragraph": index, "figure": figure["text"]})
            if not matches(figure, known):
                about_data.append(figure)
        if about_data and not cited and not paragraph.rstrip().endswith("?"):
            uncited.append(index)
    return {"grounded": not ungrounded and not unknown, "cited": not uncited, "ungrounded": ungrounded,
            "uncited": uncited, "unknownCitations": unknown}


def findings_in(value):
    """Findings in a tool result, as the agent saw them: {id: finding}."""
    found = {}
    if isinstance(value, str):
        try:
            value = json.loads(value)
        except ValueError:
            return found
    if isinstance(value, dict):
        if isinstance(value.get("id"), str) and FINDING.fullmatch(value["id"]) and "code" in value:
            found[value["id"]] = value
        for item in value.values():
            found.update(findings_in(item))
    elif isinstance(value, list):
        for item in value:
            found.update(findings_in(item))
    return found


def terms_used(text):
    lowered = (text or "").lower()
    return {concept for concept, words in TERMS.items() if any(re.search(rf"\b{re.escape(w)}\b", lowered)
                                                               for w in words)}


# A term explained where it is used: "cross-validation (several rounds of ...)", "leakage, which means ...",
# "the baseline: always guessing ...", "a leak means ...". The agent often explains in the sentence rather than
# with a card, so the check reads the text too (DECISIONS.md, spike 6).
EXPLAINS = r"\s*(?:\(|,\s*which\b|:|\s[-–—]\s|\s+(?:means|is when|is an? |are |is that|that is|happens when))"


def sentences(text):
    return [s for s in re.split(r"(?<=[.!?])\s+|\n+", text or "") if s.strip()]


def unexplained_terms(texts, shown_by_turn):
    """The glossary terms the conversation used before their card was shown and without explaining them.

    `texts` are (turn, text) in order and `shown_by_turn(turn)` the concept keys whose card was shown up to that
    turn. Only a term's first use counts: once used it is explained or it is not.
    """
    first, unexplained = set(), set()
    for turn, text in texts:
        shown = shown_by_turn(turn)
        for sentence in sentences(text):
            lowered = sentence.lower()
            for concept, words in TERMS.items():
                if concept in first:
                    continue
                matches = [m for w in words for m in re.finditer(rf"\b{re.escape(w)}\b", lowered)]
                if not matches:
                    continue
                first.add(concept)
                inline = any(re.match(EXPLAINS, lowered[m.end():]) for m in matches)
                if concept not in shown and not inline:
                    unexplained.add(concept)
    return unexplained
