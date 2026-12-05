"""The reading of a finding: what the code found, which way it points and what follows, in plain words.

A finding's evidence is numbers. Turning numbers into a conclusion is where an explanation goes wrong:
a direction flipped (is lower better here?), a comparison misread (which candidates were within the
tolerance?), a consequence invented. So the code that computed the numbers also writes the conclusion,
from fixed sentences per finding code with the evidence filled in. The teacher rephrases the reading for
the person; it does not derive one. The judge of the agent evaluation checks a paragraph against it.

Every figure in a reading is a value of the finding's evidence, written as the evidence has it (a share
may be written as a percentage), or belongs to the fixed scale of a measure (an AUC of 0.5 is guessing).
A reading never fails a run: a finding whose evidence lacks what its sentence needs gets an empty reading.
"""

from runner.evaluate import HIGHER

METRIC = {"roc_auc": "ROC AUC", "pr_auc": "PR AUC", "log_loss": "log loss", "accuracy": "accuracy", "f1": "F1",
          "recall": "recall", "precision": "precision", "macro_f1": "macro F1", "mae": "MAE", "rmse": "RMSE",
          "r2": "R²", "cost": "cost per row"}
# What each metric measures, for METRIC_CHOSEN.
MEASURES = {
    "roc_auc": "how well the model ranks a yes above a no, from 0.5 for guessing to 1 for perfect",
    "pr_auc": "how well the model finds the rare answer without false alarms, from the rare answer's share for "
              "guessing to 1 for perfect",
    "log_loss": "how far the predicted probabilities are from what happened, where 0 is perfect",
    "accuracy": "the share of rows the model gets right",
    "f1": "precision and recall in one number",
    "recall": "of the real cases, the share the model flags",
    "precision": "of the rows the model flags, the share that is right",
    "macro_f1": "precision and recall averaged over the answers, each answer counting the same",
    "mae": "how far off the model is on average, in the target's unit",
    "rmse": "how far off the model is, with large errors counting extra, in the target's unit",
    "r2": "the share of the differences between rows that the model explains, from 0 to 1",
}
CANDIDATE = {"baseline": "the baseline (always guessing)", "linear": "the linear model", "xgboost": "XGBoost"}
SCALE = {"auc": "AUC runs from 0.5, no better than guessing, to 1, perfect",
         "r2": "R² runs from 0, no relation, to 1, perfect"}
# A check that found nothing, as TABLE_SUMMARY and TEST_RESULTS list under `clear`.
CLEAR = {
    "IDENTIFIER": "no column that only names the row", "CONSTANT_COLUMN": "no column with one value only",
    "MOSTLY_MISSING": "no mostly empty column", "FREE_TEXT": "no free text", "HIGH_CARDINALITY":
    "no column with very many different values", "DUPLICATE_ROWS": "no duplicate rows", "REPEATED_ENTITY":
    "no entity that repeats over rows", "FEW_ROWS": "enough rows", "LEAKAGE_SUSPECT":
    "no column that gives the answer away", "STRONG_PREDICTOR": "no further column that predicts the target "
    "strikingly well on its own", "TARGET_MISSING": "no row without a target", "KNOWN_AFTER_PREDICTION_TIME":
    "no date that lies after the moment of prediction", "OVERFIT": "no overfitting", "TOO_GOOD_TO_BE_TRUE":
    "no score that is too good to be true", "WEAK_MODEL": "not a weak model", "NOT_BETTER_THAN_BASELINE":
    "better than always guessing", "ONE_FEATURE_DOMINATES": "no single column that carries the model",
    "WEAK_SEGMENT": "no group of rows where the model is clearly worse", "MORE_ROWS_WOULD_HELP":
    "no sign that more rows would help", "POORLY_CALIBRATED": "probabilities that mean what they say",
    "NOT_BETTER_THAN_CURRENT_PRACTICE": "better than what is done today",
}


def n(value):
    """A number as a reading writes it: whole numbers with thousands, others to three decimals."""
    if value is None:
        return "unknown"
    if isinstance(value, bool):
        return "yes" if value else "no"
    if isinstance(value, str):
        return value
    value = float(value)
    if value.is_integer():
        return f"{int(value):,}"
    if abs(value) >= 100:
        return f"{value:,.1f}"
    text = f"{value:.4f}" if abs(value) < 0.01 else f"{value:.3f}"
    text = text.rstrip("0").rstrip(".")
    return "0" if text in ("", "-0") else text


def pct(share):
    return f"{float(share) * 100:.1f}".rstrip("0").rstrip(".") + "%"


def direction(higher):
    return "higher is better" if higher else "lower is better"


def name(metric):
    return METRIC.get(metric, metric)


def listed(items):
    items = list(items)
    return items[0] if len(items) == 1 else ", ".join(items[:-1]) + " and " + items[-1]


def cleared(evidence):
    found = [CLEAR[code] for code in evidence.get("clear") or [] if code in CLEAR]
    return f" Checked, and fine: {listed(found)}." if found else ""


# Why a plan leaves a column out, by the code of the finding that says so.
LEFT_OUT = {"IDENTIFIER": "it only names the row", "LEAKAGE_SUSPECT": "it gives the answer away",
            "KNOWN_AFTER_PREDICTION_TIME": "it is known only after the moment of prediction", "FREE_TEXT": "free text",
            "CONSTANT_COLUMN": "one value only", "MOSTLY_MISSING": "mostly empty",
            "REPEATED_ENTITY": "it names the entity that repeats over rows",
            "COLUMN_LEFT_OUT": "a type a model cannot learn from"}


def chance(lead, against, level):
    """Whether a lead is more than chance explains: its range over the redraws of the test rows."""
    if not lead or lead.get("low") is None:
        return ""
    text = (f" With other test rows of the same kind the model's lead over {against} would lie between "
            f"{n(lead['low'])} and {n(lead['high'])} about {n(level * 100)} times in 100.")
    if lead["low"] > 0:
        return text + " That whole range is a lead, so the difference is more than chance explains."
    return text + " That range includes no lead at all, so the difference can be chance."


# One function per finding code: (evidence, column) → text.

def table_summary(e, column):
    profiled = "" if e["rowsProfiled"] == e["rows"] else \
        f"; the profile looked closely at {n(e['rowsProfiled'])} of them"
    return f"The table has {n(e['rows'])} rows and {n(e['columns'])} columns{profiled}.{cleared(e)}"


def target_summary(e, column):
    if e.get("classes"):
        classes = [f"'{value}' in {pct(found['share'])} of the rows ({n(found['rows'])})"
                   for value, found in list(e["classes"].items())[:5]]
        return f"The target {column} has {len(e['classes'])} answers: {listed(classes)}."
    return (f"The target {column} runs from {n(e['min'])} to {n(e['max'])}; the middle value is {n(e['median'])} "
            f"and the average {n(e['mean'])}.")


def relations(e, column):
    measure = "AUC" if e["measure"] == "auc" else "R²"
    top = [f"{c} ({measure} {n(v)})" for c, v in list(e["columns"].items())[:3]]
    return (f"On its own, {top[0]} tells most about {column}" + (f", then {listed(top[1:])}" if top[1:] else "") +
            f". {SCALE[e['measure']]}. A column that is strong alone is not a cause, and need not add much once the "
            "other columns are in.")


def identifier(e, column):
    end = ("A model would learn the values by heart and fail on new rows, so it is left out of the inputs; it can "
           "travel next to each prediction as a key.")
    if e.get("looksLike"):
        return f"{column} looks like an {e['looksLike']}: it names one person per row. {end}"
    return (f"{column} has {n(e['distinct'])} different values in {n(e['rows'])} rows ({pct(e['uniqueShare'])}): it "
            f"names the row, it does not describe it. {end}")


def high_cardinality(e, column):
    return (f"{column} has {n(e['distinct'])} different values. The model keeps the {n(e['kept'])} most common ones "
            "and counts every other value as 'other', so rare values tell it nothing.")


def leakage(e, column):
    measure = "AUC" if e["measure"] == "auc" else "R²"
    text = (f"{column} alone predicts the target almost perfectly ({measure} {n(e['value'])}, where 1 is perfect). A "
            "column that good is usually filled in after the outcome is known, or computed from it: the model would "
            "look excellent in testing and fail in use, because it would not have the column in time.")
    if e.get("filledShareByClass"):
        filled = [f"{pct(share)} of the rows with target '{value}'" for value, share in e["filledShareByClass"].items()]
        text += f" It is filled in for {listed(filled)}: whether it is filled in already gives the answer away."
    return text + " It is left out, unless you know it is available at the moment of prediction."


def strong_predictor(e, column):
    measure = "AUC" if e["measure"] == "auc" else "R²"
    return (f"{column} alone predicts much of the target ({measure} {n(e['value'])}, where 1 is perfect), though not "
            "all of it. That can be genuine, so it stays in the plan. Check that it is known at the moment of "
            "prediction: a column that is only known later gives the answer away.")


def known_after(e, column):
    return (f"{column} lies after {e['predictionTime']} in {pct(e['laterShare'])} of the rows, typically "
            f"{n(e['medianDaysLater'])} days later. It is not known yet when the prediction is made, so it is left "
            "out.")


def time_column(e, column):
    return (f"The rows run from {e['from']} to {e['to']} in {column}, {n(e['spanDays'])} days. New rows will come "
            "after these, so the model should be tested on the latest rows: on what comes next.")


def class_imbalance(e, column):
    return (f"The answer '{e['minorityClass']}' is rare: {pct(e['minorityShare'])} of the rows "
            f"({n(e['minorityRows'])} rows). A model that never predicts it would be right almost every time and "
            "still be useless, so the model is judged by a metric that looks at the rare answer, not by the share of "
            "rows it gets right.")


def few_rows(e, column):
    if e.get("minorityClass") is not None:
        return (f"Only {n(e['minorityRows'])} rows have the answer '{e['minorityClass']}', fewer than the "
                f"{n(e['minimum'])} needed: too few examples of it to learn from and to test on.")
    return (f"{n(e['rows'])} rows is fewer than the {n(e['minimum'])} needed to learn from and to test on. A model "
            "trained on so few rows says little about new rows.")


def duplicates(e, column):
    return (f"{n(e['duplicateRows'])} rows ({pct(e['share'])}) are exact copies of another row. Copies can land on "
            "both sides of the split, so the model is tested on rows it has already seen and looks better than it "
            "is. Check what one row stands for.")


def repeated_entity(e, column):
    return (f"{column} has {n(e['distinct'])} values in {n(e['rows'])} rows, about {n(e['rowsPerValue'])} rows each: "
            f"the same one comes back in several rows. Splitting by {column} keeps all its rows on one side, so the "
            "model is tested on ones it has not seen.")


def target_unusable(e, column):
    reasons = {"not_found": f"The table has no column {column}.",
               "type": f"{column} is of type {e.get('type')}, which cannot be predicted here.",
               "one_class": f"{column} has one answer only in these rows, so there is nothing to tell apart.",
               "too_many_classes": f"{column} has {n(e.get('classes'))} different answers, more than a model here "
                                   "tells apart. Group them into fewer.",
               "constant": f"{column} is the same number in every row, so there is nothing to predict."}
    return reasons[e["reason"]] + " No plan can be made with this target."


def time_split(e, column):
    return (f"The latest {n(e['testRows'])} rows by {column} are the test part, from {e['testFrom']} on; the model "
            f"learns from the {n(e['trainRows'])} earlier rows. So it is tested on the future, as it will be used.")


def group_split(e, column):
    return (f"{n(e['testGroups'])} of the {n(e['groups'])} values of {column} went to the test part with all their "
            f"rows ({n(e['testRows'])} rows); the model learns from the other {n(e['trainRows'])} rows. So it is "
            "tested on ones it has not seen.")


def random_split(e, column):
    return (f"{n(e['testRows'])} rows picked at random are the test part; the model learns from the other "
            f"{n(e['trainRows'])}." + (" Each answer keeps its share on both sides." if e.get("stratified") else ""))


def metric_chosen(e, column):
    why = {"plan": "The plan names it.", "imbalance": "It was chosen because one answer is rare.",
           "default": "It is the usual one for this kind of question."}[e["reason"]]
    return (f"The candidates are judged by {name(e['metric'])}: {MEASURES[e['metric']]}. "
            f"{direction(e['higherIsBetter']).capitalize()}. {why}")


def column_left_out(e, column):
    if isinstance(e.get("columns"), list):
        why = [LEFT_OUT.get(c.get("code")) or c.get("reason") for c in e["columns"][:8]]
        left = [f"{c['column']} ({reason})" if reason else c["column"]
                for c, reason in zip(e["columns"][:8], why, strict=True)]
        more = len(e["columns"]) - len(left)
        return f"The plan leaves out {listed(left)}" + (f" and {n(more)} more" if more > 0 else "") + "."
    if e.get("reason") == "type":
        return f"{column} is of type {e['type']}, which a model cannot learn from. It is left out."
    return f"The table has {n(e['columns'])} columns; only the first {n(e['kept'])} are looked at."


def model_chosen(e, column):
    cv = e["cv"]
    metric = name(e["metric"])
    scores = {c: f"{CANDIDATE[c]} ({n(cv[c]['mean'])})" for c in cv if cv[c]["mean"] is not None}
    text = (f"In cross-validation {CANDIDATE[e['best']]} scored best: {metric} {n(cv[e['best']]['mean'])} "
            f"({direction(e['higherIsBetter'])}). A candidate counts as about as good when it is within "
            f"{n(e['tolerance'])} of that. About as good: {listed(scores[c] for c in e['within'])}.")
    if e["outside"]:
        text += f" Clearly behind: {listed(scores[c] for c in e['outside'])}."
    text += f" The rule takes the simplest candidate that is about as good: {CANDIDATE[e['chosen']]}."
    if e["chosen"] == "baseline":
        return text + " So in cross-validation no model was clearly better than always guessing."
    if e["chosen"] != e["best"]:
        return text + " It is simpler than the best one and about as good, which makes it easier to trust."
    return text


def overfit(e, column):
    return (f"On the rows it learned from the model scores {name(e['metric'])} {n(e['train'])}; in "
            f"cross-validation, on rows it had not seen, {n(e['cv'])}. A gap that large means it learned noise by "
            "heart. A simpler model or more rows help.")


def results(e):
    metric, higher = name(e["metric"]), e["higherIsBetter"]
    return f"{metric} {n(e['test'])} against {n(e['baseline'])} for always guessing ({direction(higher)})"


def test_results(e, column):
    if e["chosen"] == "baseline":
        text = (f"The rule chose the baseline, always guessing. On the {n(e['testRows'])} test rows it scores "
                f"{name(e['metric'])} {n(e['test'])} ({direction(e['higherIsBetter'])}).")
    else:
        text = (f"On the {n(e['testRows'])} test rows the chosen model, {CANDIDATE[e['chosen']]}, scores "
                f"{results(e)}. Its skill is {n(e['skill'])}, where 0 is always guessing and 1 is perfect.")
        if e.get("interval"):
            text += (f" Other test rows of the same kind would give another score: it would land between "
                     f"{n(e['interval']['low'])} and {n(e['interval']['high'])} about {n(e['level'] * 100)} times "
                     "in 100.")
    others = [f"{CANDIDATE[c]} {n(v)}" for c, v in (e.get("candidates") or {}).items()
              if c not in (e["chosen"], "baseline") and v is not None]
    if others:
        text += f" The other candidates on the same rows: {listed(others)}."
    return text + cleared(e)


def beats_baseline(e, column):
    return (f"On the test part the model scores {results(e)}." +
            chance(e.get("lead"), "always guessing", e["level"]) + " The model is better than always guessing.")


def not_better_than_baseline(e, column):
    end = " The columns do not predict the target, or not yet."
    if e["chosen"] == "baseline":
        return ("In cross-validation no candidate was clearly better than always guessing, so the rule chose the "
                "baseline itself." + end)
    lead = e.get("lead") or {}
    if lead.get("value") is not None and lead["value"] > 0:
        return (f"On the test part the model scores {results(e)}: a little better on these rows." +
                chance(lead, "always guessing", e["level"]) +
                " The model is not shown to be better than always guessing. A "
                "larger test part would settle it; more rows or more telling columns could make a real difference.")
    return f"On the test part the model scores {results(e)}: not better than always guessing." + end


def weak_model(e, column):
    return (f"The model is better than always guessing, but by little: {results(e)}. That is a skill of "
            f"{n(e['skill'])}, where 0 is always guessing and 1 is perfect, and {n(e['weakBelow'])} is the least for "
            "a usable model. Its predictions are right only a little more often than a guess.")


def too_good(e, column):
    return (f"The model scores {name(e['metric'])} {n(e['test'])} on the test part, close to perfect. Real data is "
            "rarely that predictable: almost always a column gives the answer away. Check the columns the model "
            "relies on most before you use it.")


def practice(e, column, shown):
    rows = f"On the {n(e['rows'])} test rows that have a value in {column}"
    if e["measure"] == "cost":
        today, model, costs = e["practiceCounts"], e["modelCounts"], e["costs"]

        def flags(found):
            return (f"flags {n(found['flagged'])} rows, {n(found['correct'])} rightly and {n(found['wrong'])} "
                    f"wrongly, and misses {n(found['missed'])}")
        text = (f"{rows}, what is done today ({column}) {flags(today)}. The model, at its cut-off of "
                f"{n(e['threshold'])}, {flags(model)}. With a false alarm costing {n(costs['falsePositive'])} and a "
                f"miss {n(costs['falseNegative'])}, that is {n(e['currentPractice'])} per row today and "
                f"{n(e['model'])} with the model (lower is better).")
    elif e["measure"] == "accuracy":
        text = (f"{rows}, the model gets {pct(e['model'])} right and what is done today ({column}) "
                f"{pct(e['currentPractice'])}.")
    else:
        text = (f"{rows}, the model scores {name(e['measure'])} {n(e['model'])} and what is done today ({column}) "
                f"{n(e['currentPractice'])} ({direction(e['higherIsBetter'])}).")
    lead = e.get("gap") or {}
    if shown:
        return (text + chance(lead, "what is done today", e["level"]) +
                " The model is better than what is done today.")
    if lead.get("value") is not None and lead["value"] > 0:
        return (text + " The model is a little better on these rows." +
                chance(lead, "what is done today", e["level"]) +
                " The model is not shown to be better than what is done today.")
    return text + " The model is not better than what is done today, so it adds nothing to it yet."


def poorly_calibrated(e, column):
    return (f"The probabilities are off by {pct(e['error'])} on average: when the model gives a row a chance, the "
            "share of such rows that turn out yes differs clearly from it. Use the probabilities to rank rows from "
            "most to least likely, not as chances.")


def weak_segment(e, column):
    higher = HIGHER.get(e["metric"], True)
    return (f"For the {n(e['rows'])} test rows where {column} is '{e['level']}' the model scores {name(e['metric'])} "
            f"{n(e['segment'])}, against {n(e['overall'])} overall ({direction(higher)}): clearly worse. Predictions "
            "for that group deserve less trust.")


def more_rows(e, column):
    first, last = e["curve"][-3], e["curve"][-1]
    return (f"Trained on {n(first['rows'])} rows the model scored {name(e['metric'])} {n(first['value'])}, on "
            f"{n(last['rows'])} rows {n(last['value'])} ({direction(HIGHER.get(e['metric'], True))}): it was still "
            "getting better when the rows ran out. More rows would likely help.")


def threshold(e, column):
    costs = e["costs"]
    return (f"With a false alarm costing {n(costs['falsePositive'])} and a miss {n(costs['falseNegative'])}, the "
            f"cut-off with the lowest cost is {n(e['threshold'])}: a row counts as yes from that probability on. On "
            f"the {n(e['rows'])} test rows the model then flags {n(e['flagged'])}, {n(e['correct'])} rightly and "
            f"{n(e['wrong'])} wrongly, and misses {n(e['missed'])}. A lower cut-off flags more rows and misses "
            "fewer, with more false alarms.")


READERS = {
    "TABLE_SUMMARY": table_summary,
    "TARGET_SUMMARY": target_summary,
    "RELATIONS": relations,
    "IDENTIFIER": identifier,
    "CONSTANT_COLUMN": lambda e, c: f"{c} has the same value in every row, so it cannot tell rows apart. It is "
                                    "left out.",
    "MOSTLY_MISSING": lambda e, c: f"{c} is empty in {pct(e['missingShare'])} of the rows, so a model would learn "
                                   "little from it. It is left out.",
    "FREE_TEXT": lambda e, c: f"{c} holds free text. This release does not learn from text, so it is left out.",
    "HIGH_CARDINALITY": high_cardinality,
    "LEAKAGE_SUSPECT": leakage,
    "STRONG_PREDICTOR": strong_predictor,
    "KNOWN_AFTER_PREDICTION_TIME": known_after,
    "TIME_COLUMN": time_column,
    "CLASS_IMBALANCE": class_imbalance,
    "FEW_ROWS": few_rows,
    "DUPLICATE_ROWS": duplicates,
    "REPEATED_ENTITY": repeated_entity,
    "TARGET_MISSING": lambda e, c: f"{n(e['missingRows'])} rows ({pct(e['missingShare'])}) have no value in {c}. "
                                   "They are left out of training and testing.",
    "TARGET_UNUSABLE": target_unusable,
    "SAMPLED": lambda e, c: f"The table has {n(e['rows'])} rows, more than the {n(e['limit'])} a training run "
                            f"reads. The run trained on an even random sample of {n(e['rowsUsed'])} rows.",
    "TIME_SPLIT_CHOSEN": time_split,
    "GROUP_SPLIT_CHOSEN": group_split,
    "RANDOM_SPLIT_CHOSEN": random_split,
    "METRIC_CHOSEN": metric_chosen,
    "COLUMN_LEFT_OUT": column_left_out,
    "MODEL_CHOSEN": model_chosen,
    "OVERFIT": overfit,
    "SEARCH_BUDGET_REACHED": lambda e, c: f"The search for XGBoost settings stopped after {n(e['minutes'])} minutes "
                                          f"and {n(e['trials'])} tries. A longer search might do a little better.",
    "TEST_RESULTS": test_results,
    "BEATS_BASELINE": beats_baseline,
    "NOT_BETTER_THAN_BASELINE": not_better_than_baseline,
    "WEAK_MODEL": weak_model,
    "TOO_GOOD_TO_BE_TRUE": too_good,
    "BEATS_CURRENT_PRACTICE": lambda e, c: practice(e, c, True),
    "NOT_BETTER_THAN_CURRENT_PRACTICE": lambda e, c: practice(e, c, False),
    "POORLY_CALIBRATED": poorly_calibrated,
    "WEAK_SEGMENT": weak_segment,
    "ONE_FEATURE_DOMINATES": lambda e, c: f"{c} carries {pct(e['share'])} of what the model relies on. When that "
                                          "column is wrong, late or missing, the predictions are too. Check that it "
                                          "is known at the moment of prediction.",
    "MORE_ROWS_WOULD_HELP": more_rows,
    "THRESHOLD_SUGGESTED": threshold,
    "COLUMN_MISSING": lambda e, c: f"The scored table has no column {c}, which the model was trained on. It counts "
                                   "as empty in every row, so the predictions are less reliable.",
    "UNSEEN_CATEGORY": lambda e, c: f"{pct(e['share'])} of the values in {c} are ones the model never saw; in "
                                    f"training that was {pct(e['trainingShare'])}. The model treats them all as "
                                    "'other', so predictions for those rows are less reliable. Train again on newer "
                                    "data.",
    "DISTRIBUTION_SHIFTED": lambda e, c: f"{c} averages {n(e['scoredMean'])} in the scored table and "
                                         f"{n(e['trainingMean'])} in the training data, "
                                         f"{n(e['standardDeviations'])} standard deviations apart. The model "
                                         "predicts outside what it learned from there, so those predictions are "
                                         "less reliable. Train again on newer data.",
}


def reading(finding):
    reader = READERS.get(finding["code"])
    if reader is None:
        return ""
    try:
        return reader(finding.get("evidence") or {}, finding.get("column"))
    except (KeyError, IndexError, TypeError, ValueError):
        return ""
