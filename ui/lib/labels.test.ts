import { test } from "node:test";
import assert from "node:assert/strict";
import { AI_LABEL, countBy, intentLabel, statusLabel, statusTone } from "./labels.ts";

test("AI label matches the backend label exactly", () => {
  assert.equal(AI_LABEL, "KI-generiert / AI-generated");
});

test("status labels and tones", () => {
  assert.equal(statusLabel("escalated"), "Escalated to human");
  assert.equal(statusTone("needs_human"), "warn");
  assert.equal(statusTone("unknown"), "muted");
});

test("intent labels fall back to the raw value", () => {
  assert.equal(intentLabel("b2b_quote_request"), "B2B quote");
  assert.equal(intentLabel("new_thing"), "new_thing");
});

test("countBy counts per key", () => {
  assert.deepEqual(countBy(["a", "b", "a"], (x) => x), { a: 2, b: 1 });
});
