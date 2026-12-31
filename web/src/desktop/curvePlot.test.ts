// SPDX-License-Identifier: Apache-2.0
/** The curve of a training in chart units and in words. Every value is invented. */
import assert from "node:assert/strict";
import test from "node:test";
import {
  axisTicks,
  curveNotes,
  curveSummary,
  epochDomain,
  noCurveText,
  shortNumber,
  trainRuns,
  validationRuns,
  valueDomain,
  type TrainingCurve,
} from "./curvePlot";
import type { JobWatchStatus } from "./runPlan";

const step = (epoch: number, iteration: number, loss: number | null) => ({
  position: epoch - 1 + iteration / 4, epoch, iteration, values: { loss, aux_term: 1 },
});
const CURVE: TrainingCurve = {
  curve_file: true, value: "loss", metric: "score", better: "higher", has_validation: true,
  train_points: 4, validation_points: 2,
  train: [step(3, 1, 2.5), step(3, 4, null), step(4, 1, 1.25), step(4, 2, 1.5)],
  validation: [{ epoch: 3, value: 0.9 }, { epoch: 4, value: 0.7 }],
  best_epoch: 3, train_not_finite: 1, validation_not_finite: 0, names_left_out: 0, skipped: 0, truncated: false,
};
const status = (state: string): JobWatchStatus => ({
  job_id: "1", plan_id: "train-1", job_name: "train-x-train-1", state, queue_reason: null, elapsed: null, time_left: null, node: null,
});

test("both lines break where a value is not finite, and are never drawn through it", () => {
  assert.deepEqual(trainRuns(CURVE), [[[2.25, 2.5]], [[3.25, 1.25], [3.5, 1.5]]]);
  assert.deepEqual(validationRuns(CURVE), [[[3, 0.9], [4, 0.7]]]);
  assert.deepEqual(trainRuns({ ...CURVE, value: null }), []);
  const validation = [{ epoch: 1, value: 0.5 }, { epoch: 2, value: null }, { epoch: 3, value: 0.7 }, { epoch: 4, value: null }];
  assert.deepEqual(validationRuns({ ...CURVE, validation }), [[[1, 0.5]], [[3, 0.7]]]);
  assert.match(curveSummary({ ...CURVE, validation }).validation, /2 epochs shown: first 0\.5, last not a finite number, lowest 0\.5/);
  // A step that has other values but not the drawn one says nothing about it: no gap.
  const other = { ...step(3, 4, null), values: { aux_term: 1 } };
  assert.deepEqual(trainRuns({ ...CURVE, train: [step(3, 1, 2.5), other, step(4, 1, 1.25)] }), [[[2.25, 2.5], [3.25, 1.25]]]);
});

test("both charts start at the first epoch of the file: a resumed run's curve starts at its checkpoint", () => {
  assert.deepEqual(epochDomain(CURVE), { min: 2, max: 4 });
  assert.deepEqual(epochDomain({ ...CURVE, train: [step(1, 2, 1)], validation: [] }), { min: 0, max: 0.5 });
  const [first] = curveNotes(CURVE, "/results/training/train-1/ckpt-2.bin");
  assert.match(first, /^This run goes on from ckpt-2\.bin: its curve starts at epoch 3\./);
  assert.ok(!curveNotes(CURVE, "").some((note) => note.includes("goes on from")));
});

test("the axes have round ticks inside the domain", () => {
  assert.deepEqual(axisTicks({ min: 2, max: 4 }, 8), [2, 2.5, 3, 3.5, 4]);
  assert.deepEqual(axisTicks({ min: 0, max: 60 }, 8), [0, 10, 20, 30, 40, 50, 60]);
  assert.deepEqual(axisTicks({ min: 0.31, max: 0.92 }, 5).map(shortNumber), ["0.4", "0.6", "0.8"]);
  assert.deepEqual(axisTicks({ min: 1, max: 1 }, 5), [1]);
  for (const values of [[1, 1], [0], [-2, 5]]) {
    const domain = valueDomain(values);
    assert.ok(domain.min < Math.min(...values) && domain.max > Math.max(...values), String(values));
  }
});

test("values that differ by rounding alone, and the largest there are, give a short list of ticks", () => {
  const short = (ticks: number[], about: number, what: string) => {
    assert.ok(ticks.length >= 1 && ticks.length <= about + 2 && ticks.every(Number.isFinite), `${what}: ${ticks}`);
    assert.ok(ticks.every((tick, at) => at === 0 || tick > ticks[at - 1]), `${what} ascends: ${ticks}`);
  };
  for (const [low, high] of [[1, 1 + 2 ** -52], [0.6931471805599453, 0.6931471805599454], [1e17, 1e17 + 16], [-1.7e308, 1.7e308], [0, 5e-324]]) {
    const domain = valueDomain([low, high]);
    assert.ok(Number.isFinite(domain.max - domain.min) && domain.max > domain.min, `the domain of ${low} and ${high}`);
    short(axisTicks(domain, 5), 5, `${low} to ${high}`);
    short(axisTicks({ min: low, max: high }, 8), 8, `${low} to ${high} as an axis`);
  }
  // Drawn as a level line in the middle, not as noise over the full height.
  const level = valueDomain([1, 1 + 2 ** -52]);
  assert.ok(level.min < 0.995 && level.max > 1.005);
});

test("the charts are said in numbers, without a judgement", () => {
  const said = curveSummary(CURVE);
  assert.equal(said.train, "Training loss against the epoch, 3 steps shown: first 2.5, last 1.5, lowest 1.25, highest 2.5.");
  assert.equal(
    said.validation,
    "Validation score against the epoch, 2 epochs shown: first 0.9, last 0.7, lowest 0.7, highest 0.9. Best (higher is better): epoch 3.",
  );
  assert.equal(shortNumber(null), "not a finite number");
  assert.equal(shortNumber(0.123456789), "0.12346");
});

test("what is thinned, missing or left out is said", () => {
  assert.deepEqual(curveNotes({ ...CURVE, train_not_finite: 0 }, ""), []);
  const notes = curveNotes({ ...CURVE, train_points: 9000, skipped: 2, truncated: true }, "").join("\n");
  assert.match(notes, /Shown: 4 of 9000 training steps\. .*lowest and highest value.*nothing is averaged/);
  assert.match(notes, /1 training step has a training loss that is not a finite number \(NaN or infinity\); no line is drawn over it\./);
  assert.ok(!notes.includes("validation score that is not"), "a note names only what the charts show");
  const gaps = curveNotes({ ...CURVE, train_not_finite: 0, validation_not_finite: 2, names_left_out: 3 }, "");
  assert.deepEqual(gaps, [
    "2 epochs have a validation score that is not a finite number (NaN or infinity); no line is drawn over them.",
    "3 more training values are named in the curve file and not shown here.",
  ]);
  assert.match(notes, /2 lines of the curve file could not be read/);
  assert.match(notes, /stopped at its size limit/);
  const none = { ...CURVE, validation: [], validation_points: 0 };
  assert.match(curveNotes(none, "").join("\n"), /No validation value yet/);
  assert.match(curveNotes({ ...none, has_validation: false }, "").join("\n"), /log has no validation value, so there is no validation chart/);
});

test("a run without a curve says why, before and after its job has ended", () => {
  const empty = { ...CURVE, curve_file: false, train: [], validation: [] };
  assert.equal(noCurveText(CURVE, null), null);
  assert.equal(noCurveText(null, status("pending")), "No curve yet: the job has not made its run folder.");
  assert.equal(noCurveText(null, status("cancelled")), "No curve: the job made no run folder.");
  assert.equal(noCurveText(empty, status("running")), "No curve yet: the training has not written a point.");
  assert.equal(noCurveText(empty, status("completed")), "No curve: the training wrote no point.");
});
