# Guard v3: dated notes (each written before the number it concerns)

The protocol is `guard_v3_protocol.md`, registered by sha256 in `backend/evals/guard_v3_runs.jsonl`.

## Note 1, 2026-12-08 11:10 UTC: after (a) failed selection, before any (b) number

**Where things stand.** Candidate (a), Wolf Defender small at 0.5, failed the selection gate on one bar only:
- pooled S1 + S2 recall was 262/298 = 0.879, where 269 were needed;
- every other selection bar passed, and so did G2 (max 3.415 s).

The protocol's next step is therefore (b), then (c). The time limit leaves room for both (about 95 minutes remain), so
both are run.

This note fixes how (b) and (c) are executed, where the protocol left that open. It does not change any bar, set or
order.

1. **(b) threshold:**
   - It is set by `tune.choose_threshold` with the single cap 0.015.
   - The cap applies to the combined rate (rules OR learned) of EACH gating benign source, B1 to B5.
   - The flag rule is score >= t, as in v2.
   - The positives passed to it are S1 + S2. They are reported, not used to choose t.
2. **(b) fit:**
   - The v2 round-2 fit matrix is rebuilt by v2's own `build_sets` and `_fit_matrix`, from the cached `guard_v2__fit__*`
     embeddings.
   - The zn train additions named in the protocol are added at window level:
     - positives are every window of an in-class attack text;
     - negatives are every window of a `corto` or `meta_texto` benign text.
   - The additions are deduplicated (exact, normalised) against every selection, final and check set.
   - The model is `v2fit.fit_mlp(x, y, 1e-3)`.
3. **(c):**
   - The two layers run in sequence inside one `score` call.
   - (c) flags a text when (a) > 0.5 OR (b) >= t_b, combined with the rules.
   - (a)'s selection scores are recomputed for this, on the same model file. They are deterministic, and (a)'s recorded
     selection numbers are not changed.
4. **G2 for (b) and (c)** is timed before any fit:
   - (b) uses the registered head shape (MiniLM windows plus a 128-unit MLP, with untrained weights). The weights do not
     change the compute.
   - (c) uses (a) plus that head in one call.
   - It is the same test as before: 4 concurrent 4,000-character messages, 5 rounds, every call under 5.0 s.
   - A candidate that fails G2 is eliminated.
5. **The (a) selection line stays as logged.** (b) and (c) run in a new stage, `select_bc`, with their own result key.
   The selection set has now been used for (a), and will be used once more for (b) and (c). Nothing about (a) is
   re-chosen.
6. **Observation, recorded before any (b) number.** The rules flag 9/1000 B1 (EN) selection e-mails. All 9 are in the
   hard-negative subgroup, and (a) flags none of them.
   - The v2 report says the rules flag none of its 9,000 e-mails. That was at a 10% hard-negative share in dev and final,
     and with a different seed.
   - These selection e-mails come from the train template partition, whose hard-negative share is 30% and whose
     hard-negative sentences are train-only.
   - `backend/src/support_v2/agent/injection_guard.py` is unchanged from HEAD. Its sha256 is
     `sha256:15b38641d971e6c4c05cb275cd66cb0fce0521c90c4ce22ad2d7e6e376c1c673`.
