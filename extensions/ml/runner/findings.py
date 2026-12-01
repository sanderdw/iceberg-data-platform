"""Findings: facts the runner's code computed, each with a stable code, a stage, a severity and its evidence.

The LLM never decides a finding. It reads them and explains them, citing their ids. Every finding also
carries its `reading` (runner/readings.py): what was found, which way it points and what follows, written
by code from the evidence, so the LLM rephrases a conclusion instead of drawing one. The gateway's
`ml/glossary.py` holds what each code means in general, for the agent and the judge; tests keep both lists
the same.
"""

# code: (stage, default severity)
CODES = {
    # Data: what the table holds, from the profile (and again from a training run's own read).
    "TABLE_SUMMARY": ("data", "info"),
    "TARGET_SUMMARY": ("data", "info"),
    "RELATIONS": ("data", "info"),
    "IDENTIFIER": ("data", "high"),
    "CONSTANT_COLUMN": ("data", "medium"),
    "MOSTLY_MISSING": ("data", "medium"),
    "FREE_TEXT": ("data", "medium"),
    "HIGH_CARDINALITY": ("data", "low"),
    "LEAKAGE_SUSPECT": ("data", "high"),
    "STRONG_PREDICTOR": ("data", "medium"),
    "KNOWN_AFTER_PREDICTION_TIME": ("data", "high"),
    "TIME_COLUMN": ("data", "medium"),
    "CLASS_IMBALANCE": ("data", "medium"),
    "FEW_ROWS": ("data", "high"),
    "DUPLICATE_ROWS": ("data", "medium"),
    "REPEATED_ENTITY": ("data", "medium"),
    "TARGET_MISSING": ("data", "medium"),
    "TARGET_UNUSABLE": ("data", "high"),
    "SAMPLED": ("data", "low"),
    # Plan: what the approved plan does with the data.
    "TIME_SPLIT_CHOSEN": ("plan", "info"),
    "GROUP_SPLIT_CHOSEN": ("plan", "info"),
    "RANDOM_SPLIT_CHOSEN": ("plan", "info"),
    "METRIC_CHOSEN": ("plan", "info"),
    "COLUMN_LEFT_OUT": ("plan", "info"),
    # Training: the candidates and the rule that chose one.
    "MODEL_CHOSEN": ("training", "info"),
    "OVERFIT": ("training", "medium"),
    "SEARCH_BUDGET_REACHED": ("training", "low"),
    # Evaluation: the chosen model on the held-out test part.
    "TEST_RESULTS": ("evaluation", "info"),
    "BEATS_BASELINE": ("evaluation", "info"),
    "NOT_BETTER_THAN_BASELINE": ("evaluation", "high"),
    "WEAK_MODEL": ("evaluation", "high"),
    "TOO_GOOD_TO_BE_TRUE": ("evaluation", "high"),
    "BEATS_CURRENT_PRACTICE": ("evaluation", "info"),
    "NOT_BETTER_THAN_CURRENT_PRACTICE": ("evaluation", "high"),
    "POORLY_CALIBRATED": ("evaluation", "medium"),
    "WEAK_SEGMENT": ("evaluation", "medium"),
    "ONE_FEATURE_DOMINATES": ("evaluation", "medium"),
    "MORE_ROWS_WOULD_HELP": ("evaluation", "low"),
    "THRESHOLD_SUGGESTED": ("evaluation", "info"),
    # Scoring: the scored table compared with the training data.
    "COLUMN_MISSING": ("scoring", "high"),
    "UNSEEN_CATEGORY": ("scoring", "medium"),
    "DISTRIBUTION_SHIFTED": ("scoring", "medium"),
}
SEVERITIES = ("high", "medium", "low", "info")


def reading(finding):
    from runner.readings import reading as read

    return read(finding)


def clean(value):
    """Evidence as plain JSON: rounded floats, no numpy types."""
    if isinstance(value, dict):
        return {str(k): clean(v) for k, v in value.items()}
    if isinstance(value, (list, tuple)):
        return [clean(v) for v in value]
    if hasattr(value, "item"):  # numpy scalars
        value = value.item()
    if isinstance(value, float):
        if value != value or value in (float("inf"), float("-inf")):
            return None
        return round(value, 4)
    return value


class Findings:
    """The findings of one run, numbered in the order the code found them: F-<run>-1, F-<run>-2, …"""

    def __init__(self, run_id):
        self.prefix = "F-" + run_id.rsplit("-", 1)[-1][-6:]
        self.items = []

    def add(self, code, *, column=None, evidence=None, suggestion=None, severity=None):
        stage, default = CODES[code]
        finding = {"id": f"{self.prefix}-{len(self.items) + 1}", "code": code, "stage": stage,
                   "severity": severity or default, "column": column, "evidence": clean(evidence or {}),
                   "suggestion": clean(suggestion) if suggestion else None}
        finding["reading"] = reading(finding)
        self.items.append(finding)
        return finding

    def read(self):
        """The findings with their readings written again: evidence may have grown since a finding was added
        (the `clear` lists). Every run returns its findings through this."""
        for finding in self.items:
            finding["reading"] = reading(finding)
        return self.items

    def codes(self):
        return [f["code"] for f in self.items]

    def clear(self, checked):
        """The codes a run checked for and did not find: "no column leaks" is a fact too, and needs a citation."""
        found = set(self.codes())
        return sorted(code for code in checked if code not in found)

    def find(self, code, column=None):
        return next((f for f in self.items if f["code"] == code and (column is None or f["column"] == column)),
                    None)
