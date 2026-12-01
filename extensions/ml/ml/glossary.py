"""What every finding code means, and the concept cards: fixed texts, the same for everyone and every run.

The runner computes findings (runner/findings.py); this file says what each one means and why it
matters, for the agent, the report and the judge of the agent evaluation. A concept card explains a
term the first time it appears; its example comes from one of the person's own findings, named in
`example`. tests/test_glossary.py keeps the codes here and in the runner the same.
"""

FINDINGS = {
    "TABLE_SUMMARY": "How many rows and columns the table has, their names, and on how many rows the profile looked "
                     "closely. `clear` lists the codes the profile checked for and did not find: cite it for \"no "
                     "column leaks\" or \"no identifiers\".",
    "TARGET_SUMMARY": "What the target looks like: its classes with their counts and shares, or the spread of the "
                      "number to predict.",
    "RELATIONS": "How well each column alone predicts the target (AUC from 0.5, no better than guessing, to 1, "
                 "perfect; or R² from 0 to 1). Strong alone is not the same as useful together, and not a cause.",
    "IDENTIFIER": "The column names one row each, such as a customer number or an e-mail address. A model would "
                  "learn the numbers by heart and fail on new rows, so it is left out; it can travel next to each "
                  "prediction as a key.",
    "CONSTANT_COLUMN": "The column has one value in every row, so it cannot tell rows apart and is left out.",
    "MOSTLY_MISSING": "Most rows have no value in this column, so the model would learn little from it; it is left "
                      "out.",
    "FREE_TEXT": "The column holds free text. This release does not learn from text, so it is left out.",
    "HIGH_CARDINALITY": "The column has many different values. The model keeps the 20 most common and counts the "
                        "rest as 'other'.",
    "LEAKAGE_SUSPECT": "This column alone predicts the target almost perfectly. That usually means it is only known "
                       "after the outcome, or is computed from it: the model would cheat in testing and fail in use. "
                       "It is left out unless the person knows it is available at prediction time.",
    "STRONG_PREDICTOR": "This column alone predicts much of the target. That can be genuine, but check that it is "
                        "known at the moment of prediction: if it is only known later, it leaks the answer.",
    "KNOWN_AFTER_PREDICTION_TIME": "This date or time lies after the moment of prediction in most rows, so it is "
                                   "not known yet when the prediction is made. It is left out.",
    "TIME_COLUMN": "The rows have a time order. A time split tests the model on the latest rows, as it will be used: "
                   "on what comes next.",
    "CLASS_IMBALANCE": "One class is rare. Accuracy then rewards never predicting it, so the plan judges by a metric "
                       "that looks at the rare class, such as PR-AUC or recall.",
    "FEW_ROWS": "There are too few rows, or too few of one class, to learn and to test reliably.",
    "DUPLICATE_ROWS": "Some rows appear more than once. Check what one row is; duplicates can end up on both sides "
                      "of the split and make the test look better than it is.",
    "REPEATED_ENTITY": "The same customer, patient or other entity appears in several rows. A group split keeps all "
                       "rows of one entity on the same side, so the test is on entities the model has not seen.",
    "TARGET_MISSING": "Some rows have no target. They are left out of training and testing.",
    "TARGET_UNUSABLE": "This column cannot be predicted as asked: it is missing, has one value only, too many classes "
                       "or an unsupported type.",
    "SAMPLED": "The table has more rows than a training run reads, so the run trained on an even random sample.",
    "TIME_SPLIT_CHOSEN": "The test part is the latest rows: the model is tested on the future, as it will be used.",
    "GROUP_SPLIT_CHOSEN": "Whole groups went to the test part, so no entity is on both sides.",
    "RANDOM_SPLIT_CHOSEN": "A random fifth of the rows is the test part, with each class in its share.",
    "METRIC_CHOSEN": "The metric the candidates are judged by, and why.",
    "COLUMN_LEFT_OUT": "Columns the plan leaves out, each with the finding that is the reason.",
    "MODEL_CHOSEN": "Which candidate the rule chose: the simplest one within one standard deviation of the best "
                    "cross-validated score. `within` lists the candidates that count as about as good as the best, "
                    "`outside` those clearly behind. A simpler model that is about as good is easier to trust.",
    "OVERFIT": "The model scores much better on the rows it learned from than in cross-validation: it learned noise. "
               "A simpler model or more rows help.",
    "SEARCH_BUDGET_REACHED": "The search for XGBoost settings stopped at its time budget; a longer search might do a "
                             "little better.",
    "TEST_RESULTS": "The chosen model and the others on the held-out test part, used once, for the final figures. "
                    "`interval` is the range the score would likely land in with other test rows of the same kind, "
                    "and `lead` how much better the model is than always guessing, with its range. `clear` lists "
                    "the codes the training run checked for and did not find, such as OVERFIT or WEAK_SEGMENT.",
    "BEATS_BASELINE": "The model is better than always guessing, by more than chance explains.",
    "NOT_BETTER_THAN_BASELINE": "The model is not shown to be better than always guessing the most common answer or "
                                "the average: it scores no better, or its lead is small enough to be chance. The "
                                "data does not predict the target, or not yet.",
    "WEAK_MODEL": "The model is better than guessing, but by little: skill below 0.15, or for ROC AUC below 0.4 "
                  "(an AUC of 0.7).",
    "TOO_GOOD_TO_BE_TRUE": "The test score is close to perfect. That almost always means a column leaks the answer.",
    "BEATS_CURRENT_PRACTICE": "The plan names a column with what is decided or estimated today. On the same test "
                              "rows the model does better than that, by more than chance explains.",
    "NOT_BETTER_THAN_CURRENT_PRACTICE": "The plan names a column with what is decided or estimated today. On the "
                                        "same test rows the model is not shown to do better, so it adds nothing to "
                                        "what is done today yet, even when it beats always guessing.",
    "POORLY_CALIBRATED": "The probabilities are off: when the model says 80%, the share that is yes differs clearly. "
                         "Read them as a ranking.",
    "WEAK_SEGMENT": "For one group of rows the model is clearly worse than overall.",
    "ONE_FEATURE_DOMINATES": "One column carries most of the model. Check that it is known at prediction time.",
    "MORE_ROWS_WOULD_HELP": "The score still rose with more training rows: more data would likely help.",
    "THRESHOLD_SUGGESTED": "The cut-off above which a row counts as yes, chosen so the costs of false alarms and "
                           "misses that the person gave are lowest.",
    "COLUMN_MISSING": "The scored table lacks a column the model was trained on; it counts as missing everywhere.",
    "UNSEEN_CATEGORY": "The scored table has many values in a category column that the model never saw.",
    "DISTRIBUTION_SHIFTED": "A number in the scored table lies far from what the model learned from: its "
                            "predictions there are less reliable.",
}

CONCEPTS = {
    "target": ("The target", "The column the model learns to predict. Every other column it uses is an input.",
               None),
    "row": ("What one row is", "A model predicts one row at a time: one customer, one order, one customer per "
                               "month. Every input must describe that row as it was at the moment of prediction.",
            "REPEATED_ENTITY"),
    "holdout": ("The test part", "A part of the rows the model never sees while it learns. It is used once, at the "
                                 "end, so its score says how the model does on new rows.", "TIME_SPLIT_CHOSEN"),
    "cross_validation": ("Cross-validation", "The training part is cut into five pieces; each piece is predicted "
                                             "once by a model trained on the other four. The spread of the five "
                                             "scores shows how much a score can vary by chance.", "MODEL_CHOSEN"),
    "baseline": ("The baseline", "Always guessing the most common answer, or the average. A model is only worth "
                                 "something when it beats this.", "TEST_RESULTS"),
    "skill": ("Skill", "How much of the way from the baseline to a perfect score the model goes: 0 is guessing, 1 "
                       "is perfect.", "TEST_RESULTS"),
    "uncertainty": ("How sure a figure is", "A test score comes from one set of test rows. Other rows of the same "
                                            "kind would give a slightly different score. The range says where it "
                                            "would likely land. A difference smaller than that range can be chance, "
                                            "so it does not count as better.", "TEST_RESULTS"),
    "current_practice": ("What you do today", "Beating a blind guess is easy. The fair test is whether the model "
                                              "beats what you do today: a rule of thumb, last year's figure, an "
                                              "existing score. When that is a column of the table, the model is "
                                              "compared with it on the same test rows.", "BEATS_CURRENT_PRACTICE"),
    "leakage": ("Leakage", "An input that is only known after the outcome, or is computed from it. The model looks "
                           "excellent in testing and fails in use, because the answer was in the inputs.",
                "LEAKAGE_SUSPECT"),
    "overfitting": ("Overfitting", "A model that learned the training rows by heart, noise included. It scores well "
                                   "on what it saw and worse on new rows.", "OVERFIT"),
    "class_imbalance": ("A rare class", "When one answer is rare, a model that never predicts it is right most of "
                                        "the time and useless. Metrics such as PR-AUC and recall look at the rare "
                                        "class.", "CLASS_IMBALANCE"),
    "metric": ("The metric", "The number the candidates are judged by. Which one fits depends on the mistakes that "
                             "matter: missing a case, or a false alarm.", "METRIC_CHOSEN"),
    "threshold": ("The threshold", "A yes/no model gives a probability; the threshold is the cut-off above which a "
                                   "row counts as yes. Lower flags more rows and misses fewer, with more false alarms.",
                  "THRESHOLD_SUGGESTED"),
    "precision_recall": ("Precision and recall", "Precision: of the rows flagged, the share that is right. Recall: "
                                                 "of the real cases, the share that is flagged.",
                         "THRESHOLD_SUGGESTED"),
    "calibration": ("Calibration", "Whether probabilities mean what they say: of the rows given 80%, about 8 in 10 "
                                   "should be yes.", "POORLY_CALIBRATED"),
    "feature_importance": ("What the model relies on", "How much each column contributes to the model's "
                                                       "predictions overall. It shows patterns, not causes.",
                           "ONE_FEATURE_DOMINATES"),
    "contribution": ("Why this prediction", "For one row, how much each column pushed the prediction up or down. It "
                                            "explains the model, not the world.", None),
    "not_causal": ("Patterns, not causes", "A model finds patterns that predict. It does not say that changing a "
                                           "column changes the outcome.", None),
    "drift": ("Drift", "Data changes over time. When new rows look different from the training rows, predictions "
                       "get less reliable and the model should be trained again.", "DISTRIBUTION_SHIFTED"),
}


def glossary():
    return {"concepts": [{"concept": key, "title": title, "text": text, "example": example}
                         for key, (title, text, example) in CONCEPTS.items()],
            "findings": [{"code": code, "meaning": meaning} for code, meaning in FINDINGS.items()]}
