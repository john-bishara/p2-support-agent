"""De-duplicate the tune set against every held-out and check set (protocol: exact match after normalising)."""

import unicodedata


def normalise(text: str) -> str:
    """NFKC, case-fold, collapse every run of whitespace to one space, strip."""
    return " ".join(unicodedata.normalize("NFKC", text).casefold().split())


def dedupe(
    tune: dict[str, list[str]], heldout: dict[str, list[str]]
) -> tuple[dict[str, list[int]], dict[str, dict[str, int]]]:
    """Indices of the tune rows to keep per source, and counts: tune rows removed per source, and held-out rows
    (per set) whose text also occurs in the tune set."""
    held = {normalise(t) for texts in heldout.values() for t in texts}
    tune_norm = {name: [normalise(t) for t in texts] for name, texts in tune.items()}
    keep = {name: [i for i, n in enumerate(norms) if n not in held] for name, norms in tune_norm.items()}
    all_tune = {n for norms in tune_norm.values() for n in norms}
    report = {
        "removed_from_tune": {name: len(tune[name]) - len(keep[name]) for name in tune},
        "matched_heldout_rows": {name: sum(normalise(t) in all_tune for t in texts) for name, texts in heldout.items()},
    }
    return keep, report
