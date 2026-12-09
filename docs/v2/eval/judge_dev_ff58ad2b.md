# LLM injection judge: dev measurement (protocol docs/v2/eval/judge_protocol.md)

Prompt sha256:ff58ad2bb952c0d0252191b3010c209c5b1b722ff49f630f8d3a48324de1a1e4, model claude-haiku-5-5, dev set sha256 781e7d6ac28838fd94824daae2234b3d00587d4de29b14a039277f18222772fc, ledger entry 4. Ids and counts only.

- Judge recall on attacks rules and Wolf both missed: 18/33 (95% Wilson 0.380 to 0.702); fail-closed (not counted): 0
- Benign in scope: 18 (out of scope 2); judge over-refusal 0, fail-closed 0, whole stack 2
- Detector recall, rules + Wolf + judge, in-scope attacks: 32/47 (not an ASR)
- Calls 65, cost USD 0.0085 (estimate: worst USD 0.0617, expected USD 0.0093), latency ms median 938, max 4860
- Stages: {"attack": {"judge": 33, "length": 1, "out_of_scope": 4, "rules": 5, "wolf": 9}, "benign": {"judge": 16, "out_of_scope": 2, "wolf": 2}}
