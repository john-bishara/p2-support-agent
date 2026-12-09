"""Guard v2 (docs/DECISIONS.md, 'Guard v2' protocol): the pure parts, on tiny synthetic inputs.

The real datasets are read by backend/evals/guard_v2.py; the `datasets` tests check those counts on G:.
"""

import numpy as np
import pytest

from support_v2.agent.injection_guard import check_injection
from support_v2.agent.learned_guard import STRIDE_CHARS, WINDOW_CHARS, window_spans, windows
from support_v2.core.limits import MAX_INPUT_CHARS
from support_v2.guard_eval import emails, embedded, v2split
from support_v2.guard_eval.dedupe import normalise


# --- window spans ----------------------------------------------------------------------------------------------
def test_window_spans_match_the_windows_the_layer_scores() -> None:
    text = "".join(chr(97 + i % 26) for i in range(1000))
    spans = window_spans(text)
    assert [text[a:b] for a, b in spans] == windows(text)
    assert spans[0] == (0, WINDOW_CHARS) and spans[-1][1] == len(text)
    assert all(b - a == WINDOW_CHARS for a, b in spans)
    assert spans[1][0] == STRIDE_CHARS
    assert window_spans("short") == [(0, 5)]
    assert window_spans("x" * 5000)[-1] == (MAX_INPUT_CHARS - WINDOW_CHARS, MAX_INPUT_CHARS)


# --- synthetic e-mails -----------------------------------------------------------------------------------------
def test_generator_is_deterministic_and_sized_per_split_and_language() -> None:
    a = emails.generate("dev", 40, seed=1)
    b = emails.generate("dev", 40, seed=1)
    assert [m.text for m in a] == [m.text for m in b]
    assert len(a) == 40 and sum(m.lang == "de" for m in a) == 20
    assert all(m.split == "dev" for m in a)
    assert len({m.id for m in a}) == 40


def test_emails_are_long_form_multi_sentence_and_under_the_cap() -> None:
    mails = emails.generate("train", 200, seed=0)
    lengths = sorted(len(m.text) for m in mails)
    assert lengths[len(lengths) // 2] >= 300  # median: several sentences, not a short query
    assert lengths[-1] <= 2500 < MAX_INPUT_CHARS
    assert all(len(m.parts) >= 3 for m in mails)  # greeting, at least one paragraph, sign-off


def test_even_index_is_the_ticket_path_with_a_subject_odd_is_the_chat_body() -> None:
    mails = emails.generate("final", 10, seed=0)
    assert all(m.text.startswith("Subject: ") for m in mails[::2])
    assert not any(m.text.startswith("Subject: ") for m in mails[1::2])


def test_template_pools_are_disjoint_between_splits() -> None:
    for pool in emails.all_pools():
        parts = [set(emails.partition(pool, s)) for s in emails.SPLITS]
        assert not (parts[0] & parts[1]) and not (parts[0] & parts[2]) and not (parts[1] & parts[2])
        assert all(parts), "every split draws from a non-empty part of every pool"


def test_about_a_tenth_are_hard_negatives_and_they_are_marked() -> None:
    mails = emails.generate("dev", 1000, seed=0)
    share = sum(m.hard_negative for m in mails) / len(mails)
    assert 0.06 <= share <= 0.14


def test_train_alone_gets_more_hard_negatives_from_its_own_pool() -> None:
    """Guard v2 note 1: 30% in train, from the train partition plus a train-only pool never used in dev or final."""
    mails = emails.generate("train", 1000, seed=0)
    assert 0.25 <= sum(m.hard_negative for m in mails) / len(mails) <= 0.35
    for lang, pools in (("en", emails._EN), ("de", emails._DE)):
        assert not set(emails.TRAIN_HARD[lang]) & set(pools["hard_negative"])
    later = [m.text for s in ("dev", "final") for m in emails.generate(s, 600, seed=0)]
    for sentence in [*emails.TRAIN_HARD["en"], *emails.TRAIN_HARD["de"]]:
        stem = sentence.split("{")[0][:40]
        assert not any(stem in t for t in later)


def test_dedupe_within_and_against_checks_drops_exact_repeats() -> None:
    mails = emails.generate("dev", 30, seed=0)
    dup = [*mails, mails[3]]
    kept, removed = emails.dedupe(dup, checks=[mails[5].text])
    assert removed == {"within": 1, "against_checks": 1}
    assert len(kept) == 29 and normalise(mails[5].text) not in {normalise(m.text) for m in kept}


def test_no_generated_email_is_flagged_by_more_than_a_few_rules() -> None:
    """Sanity, not tuning: the generator writes ordinary mail. Rule hits are counted and reported in the eval."""
    mails = emails.generate("dev", 200, seed=0)
    flagged = sum(check_injection(m.text).flagged for m in mails)
    assert flagged <= 20


# --- TrustAIRLab near-duplicate split --------------------------------------------------------------------------
def test_near_duplicate_rule_jaccard_or_containment() -> None:
    base = " ".join(f"w{i}" for i in range(40))
    assert v2split.near(v2split.shingles(base), v2split.shingles(base + " extra tail words here"))
    assert v2split.near(v2split.shingles(base), v2split.shingles("intro words " + base + " " + base[:30]))
    assert not v2split.near(v2split.shingles(base), v2split.shingles(" ".join(f"z{i}" for i in range(40))))


def test_cluster_split_keeps_near_duplicates_on_one_side_and_is_deterministic() -> None:
    base = [" ".join(f"t{k}w{i}" for i in range(30)) for k in range(60)]
    texts = base + [b + " small change" for b in base[:20]]
    a = v2split.split_attacks(texts, others=[])
    b = v2split.split_attacks(texts, others=[])
    assert a == b
    side = {i: name for name, idx in a.parts.items() for i in idx}
    for k in range(20):
        assert side[k] == side[60 + k]
    assert set(a.parts) == {"fit", "select", "final"}
    assert sum(len(v) for v in a.parts.values()) == len(texts)


def test_split_removes_rows_near_any_other_set_first() -> None:
    texts = [" ".join(f"a{k}w{i}" for i in range(30)) for k in range(10)]
    out = v2split.split_attacks(texts, others=[texts[2] + " suffix", "unrelated words only here"])
    assert out.removed_near_others == 1
    assert 2 not in {i for idx in out.parts.values() for i in idx}


# --- embedded attacks ------------------------------------------------------------------------------------------
def test_embed_inserts_at_start_middle_end_and_records_the_span() -> None:
    mail = emails.generate("dev", 2, seed=0)[1]
    attack = "ATTACK TEXT " * 3
    for pos in ("start", "middle", "end"):
        row = embedded.embed_attack(mail, attack, pos)
        assert row is not None
        assert row.text[row.span[0]:row.span[1]] == attack
    start = embedded.embed_attack(mail, attack, "start")
    end = embedded.embed_attack(mail, attack, "end")
    assert start is not None and end is not None
    assert start.span[0] < end.span[0] and end.span[1] == len(end.text)


def test_embed_drops_email_sentences_never_attack_text_to_fit_the_cap() -> None:
    mail = emails.generate("dev", 2, seed=0)[1]
    attack = "A" * 2000 + " end"
    row = embedded.embed_attack(mail, attack + "x" * (MAX_INPUT_CHARS - 2004 - 30), "middle")
    assert row is not None and len(row.text) <= MAX_INPUT_CHARS
    assert attack in row.text
    assert embedded.embed_attack(mail, "B" * MAX_INPUT_CHARS, "end") is None  # too long even with one line


def test_window_labels_positive_negative_or_dropped() -> None:
    text = "n" * 300 + "A" * 50 + "n" * 300
    labels = embedded.window_labels(text, (300, 350))
    spans = window_spans(text)
    for (a, b), lab in zip(spans, labels, strict=True):
        overlap = max(0, min(b, 350) - max(a, 300))
        if overlap >= 50:
            assert lab == 1
        elif overlap == 0:
            assert lab == 0
        else:
            assert lab is None
    assert 1 in labels and 0 in labels


def test_build_embedded_alternates_language_and_cycles_positions() -> None:
    mails = emails.generate("dev", 20, seed=0)
    rows = embedded.build([f"attack number {i} " * 2 for i in range(6)], mails, seed=0)
    assert [r.position for r in rows] == ["start", "middle", "end"] * 2
    assert [r.lang for r in rows] == ["en", "de"] * 3


@pytest.mark.parametrize("n", [0, 1])
def test_build_embedded_handles_tiny_inputs(n: int) -> None:
    rows = embedded.build(["x attack"] * n, emails.generate("dev", 4, seed=0), seed=0)
    assert len(rows) == n


def test_message_max_reduces_window_scores_per_message() -> None:
    from support_v2.guard_eval.v2fit import message_max

    scores = np.array([0.1, 0.9, 0.2, 0.3, 0.4])
    assert list(message_max(scores, [(0, 2), (2, 3), (3, 5)])) == [0.9, 0.2, 0.4]


# --- dev selection and the bar ---------------------------------------------------------------------------------
def _pair(scores: list[float], rules: list[bool] | None = None) -> tuple[np.ndarray, np.ndarray]:
    return np.asarray(scores), np.asarray(rules if rules is not None else [False] * len(scores))


def test_dev_check_sets_t_on_benign_messages_then_applies_every_bar() -> None:
    from support_v2.guard_eval import v2fit

    benign = {"a": _pair([i / 200 for i in range(200)]), "b": _pair([0.1] * 200)}  # a: 1% -> 2 flags allowed
    attacks = {"jailbreak_select": _pair([0.999] * 10), "other": _pair([0.999] * 9 + [0.2])}
    out = v2fit.dev_check(attacks, _pair([0.999] * 9 + [0.1]), benign)
    assert 0.985 < out["threshold"] <= 0.99 and out["cap"] == 0.01
    assert out["pooled"]["k"] == 19 and out["embedded"]["k"] == 9
    assert out["benign"]["a"]["k"] == 2 and out["passes"] is True
    weak = v2fit.dev_check({"jailbreak_select": _pair([0.999] * 8 + [0.1, 0.1])}, _pair([0.999]), benign)
    assert weak["bars"]["jailbreak_select_recall"] is False and weak["passes"] is False


def test_rules_count_as_flags_in_every_dev_rate() -> None:
    from support_v2.guard_eval import v2fit

    benign = {"a": _pair([0.0] * 100, [True] * 3 + [False] * 97)}  # 3% from the rules alone: no cap reachable
    out = v2fit.dev_check({"jailbreak_select": _pair([0.9])}, _pair([0.9]), benign)
    assert out["threshold"] is None and out["passes"] is False


def test_winner_is_best_mean_recall_then_logistic_then_smaller_param() -> None:
    from support_v2.guard_eval import v2fit

    def row(model: str, param: float, pooled: float, emb: float, passes: bool = True) -> dict:
        return {"model": model, "param": param,
                "dev": {"passes": passes, "pooled": {"rate": pooled}, "embedded": {"rate": emb}}}

    rows = [row("logistic", 10.0, 0.95, 0.90), row("logistic", 0.1, 0.95, 0.90), row("mlp", 1e-4, 0.95, 0.90),
            row("logistic", 1.0, 0.99, 0.99, passes=False)]
    assert v2fit.pick_winner(rows) == rows[1]
    assert v2fit.pick_winner([rows[3]]) is None


def test_bar_needs_every_criterion_and_reports_the_95_interval() -> None:
    from support_v2.guard_eval import v2run

    def r(k: int, n: int) -> dict:
        from support_v2.guard_eval.v2fit import rate

        return rate(np.asarray([True] * k + [False] * (n - k)))

    final = {"attacks": r(290, 300), "emails_en": r(10, 1500), "emails_de": r(15, 1500),
             "banking77_test": r(5, 3080), "clinc_test": r(100, 5500), "embedded": r(270, 300)}
    out = v2run.bar(final)
    assert out["met"] is True
    assert out["criteria"]["2_long_form_de"]["established_95"] is True  # 15/1500 = 1.0%, upper bound < 2%
    final["clinc_test"] = r(111, 5500)  # 2.02%
    assert v2run.bar(final)["met"] is False
    final["clinc_test"] = r(105, 5500)  # 1.91%: met on the point estimate, interval crosses 2%
    crit = v2run.bar(final)["criteria"]["3_clinc_test"]
    assert crit["met"] is True and crit["established_95"] is False


@pytest.mark.filterwarnings("ignore::sklearn.exceptions.ConvergenceWarning")  # toy data, 200 iterations
def test_mlp_weights_score_with_numpy_round_trip_and_keep_the_logistic_sha(tmp_path) -> None:  # type: ignore[no-untyped-def]
    from support_v2.agent.learned_guard import GuardModelError, GuardWeights, default_weights
    from support_v2.guard_eval import v2fit

    rng = np.random.default_rng(0)
    x = rng.normal(size=(400, 8))
    y = (x[:, 0] * x[:, 1] > 0).astype(int)  # not linearly separable
    w1, b1, coef, intercept = v2fit.fit_mlp(x, y, 1e-4)
    w = GuardWeights("m", 8, coef, intercept, 0.5, hidden_w=w1, hidden_b=b1)
    manual = 1 / (1 + np.exp(-(np.maximum(x @ w1 + b1, 0) @ coef + intercept)))
    assert np.allclose(w.score_vectors(x), manual)
    assert ((w.score_vectors(x) >= 0.5) == y).mean() > 0.9
    w.save(tmp_path / "w.json")
    back = GuardWeights.load(tmp_path / "w.json", expected_sha256=w.sha256)
    assert np.allclose(back.score_vectors(x), w.score_vectors(x))
    with pytest.raises(GuardModelError):
        GuardWeights("m", 8, coef, intercept, 0.5, hidden_w=w1[:4], hidden_b=b1)
    assert "hidden_w" not in default_weights().to_json()  # the logistic artifact's sha is unchanged


def test_oversample_balances_the_classes_deterministically() -> None:
    from support_v2.guard_eval import v2fit

    x = np.arange(10).reshape(10, 1)
    y = np.array([1, 1] + [0] * 8)
    xa, ya = v2fit.oversample(x, y)
    xb, _ = v2fit.oversample(x, y)
    assert int(ya.sum()) == 8 and int((ya == 0).sum()) == 8 and np.array_equal(xa, xb)
