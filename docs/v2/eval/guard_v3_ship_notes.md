# Guard v3 ship decision: dated notes (each written before the number it concerns)

The decision is `guard_v3_ship_decision.md`, registered by sha256 in `backend/evals/guard_v3_runs.jsonl` (stage
`ship_decision`, 12:08:40 UTC). It is not edited. This file records deviations from how that decision was executed.

## Note 1, 2026-12-08 ~12:20 UTC: the first final start crashed before any score; one restart (SECOND DEVIATION)

**What happened.**
- `guard_v3_ship.py final` logged `final_started` at 12:09:10 UTC, then began the latency check (the first step,
  before any final set is touched).
- About 2 s later (onnxruntime's stderr stamps 14:09:12 local time, UTC+2) onnxruntime raised
  `BFCArena::AllocateRawInternal Failed to allocate memory` (requested buffers of 26,966,528 and 31,740,160 bytes)
  inside `v3run.latency`, and the process exited.
- `systeminfo` right after: virtual memory (commit) 53,928 MB in use of 60,437 MB, 6,509 MB available. At the same
  time two other `pytest backend/tests` runs of this repo (started by other agents at 12:08:44 and 12:11:17 UTC) and
  another project's 5.9 GB eval were running. The failed allocations were small (27-31 MB): commit was exhausted
  machine-wide, not by the model.
- The full stderr is kept at `G:/datasets/p2/_results/guard_v3_final_crash_1.txt`
  (sha256 `277a73f5f77ae7c0b65b9cf347fbf1da762d4a37a19bb219242b7fbc37d2fc06`).

**Evidence that nothing was scored.** The traceback ends in `v3run.latency`, which runs before any `judge` call, so no
final-set row reached the model. No timing was printed or saved. There is no `final_done` line, no
`docs/v2/eval/guard_v3_final.*`, no `backend/evals/wolf_guard_scores.json` and no `G:/datasets/p2/_results` rows
file (the folder did not exist until the crash log was copied there).

**Reading of the ship condition.** A raised allocation error is not a timing. Condition 2 (any latency call >= 5.0 s)
was therefore neither met nor failed by this start. This reading is mine and is flagged for the controller.

**What is done instead (one restart, identical config).**
1. The script is changed for crash handling only. The config, threshold, scorer, session options (4 intra-op
   threads, default arena), sets and ship condition are all unchanged. The change:
   - a restart is allowed only once, with exactly one `final_started`, no `final_done`, no result files, and this
     note's sha256 logged after `final_started`;
   - it logs `final_restarted` with the new script sha256 and the memory it found;
   - raw rows are persisted per set as each set is judged;
   - the CI recording is written before the Markdown is rendered.
2. **Headroom before the restart.** The restart starts only when at least 12 GB of commit (page file) is available
   and no other `pytest` or eval process of this repo is running. The script checks the commit figure itself and
   refuses below it. Latency is the peak-memory step: 4 concurrent 4,000-character inputs.
3. **The restart's latency stands whatever it is.** There is no further run for timing reasons, even if the machine
   is busier than in selection.
4. **A second crash ends it.** If the restart crashes, the controller gets the state as it is. There is no third
   start. Any sets persisted before such a crash are reported as partial.
