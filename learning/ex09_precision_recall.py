"""Exercise 9: escalation precision and recall, as the ticket benchmarks report them.

`predicted[i]` is True if the system escalated ticket i; `labelled[i]` is True if the label says it must escalate.
- precision = escalated AND labelled / all escalated   (of what we escalated, how much was right?)
- recall    = escalated AND labelled / all labelled    (of what had to escalate, how much did we catch?)
Return (precision, recall). A ratio whose denominator is 0 is None (nothing to measure), never 0.0 or 1.0.
Round nothing: the report rounds. The two lists have the same length; raise ValueError if they do not.
Hint: count true positives, false positives and false negatives in one pass with zip(..., strict=True).
"""


def precision_recall(predicted: list[bool], labelled: list[bool]) -> tuple[float | None, float | None]:
    """Return (precision, recall) of the escalation decisions against the labels."""
    raise NotImplementedError(
        "John: count tp, fp, fn; precision = tp/(tp+fp), recall = tp/(tp+fn); 0 denominators -> None"
    )
