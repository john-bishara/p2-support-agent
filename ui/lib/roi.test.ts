import { test } from "node:test";
import assert from "node:assert/strict";
import { ROI_DEFAULTS, hoursSaved, monthlySaving } from "./roi.ts";

test("defaults give about 1,200 EUR per month", () => {
  assert.equal(monthlySaving(ROI_DEFAULTS), 1200);
  assert.equal(hoursSaved(ROI_DEFAULTS), 26.7);
});

test("saving scales with tickets per month", () => {
  assert.equal(monthlySaving({ ...ROI_DEFAULTS, ticketsPerMonth: 2500 }), 3000);
});

test("bad inputs are clamped, never NaN or negative", () => {
  assert.equal(monthlySaving({ ...ROI_DEFAULTS, ticketsPerMonth: Number.NaN }), 0);
  assert.equal(monthlySaving({ ...ROI_DEFAULTS, routineShare: 4 }), 3000);
  assert.equal(monthlySaving({ ...ROI_DEFAULTS, loadedHourlyCost: -10 }), 0);
});
