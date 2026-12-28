// SPDX-License-Identifier: Apache-2.0
import assert from "node:assert/strict";
import test from "node:test";
import { LIVE_SCENE_ID } from "./live.ts";
import { HELD_PER_SENSOR, createStepQueue, type LiveStep } from "./liveQueue.ts";

function step(number: number, sensors: string[] = ["lidar"]): LiveStep {
  return {
    number,
    goneBefore: 0,
    frame: {
      scene_id: LIVE_SCENE_ID,
      time_us: number,
      agents: [],
      boxes: [],
      frustums: [],
      point_sensors: sensors.map((sensor) => ({ agent_id: "car1", sensor_id: sensor, count: 2 })),
    },
  };
}

/** A queue whose requests are answered by the test. */
function held() {
  const asked: { time: number; signal: AbortSignal; answer: (bytes: number) => void; fail: () => void }[] = [];
  const handed: LiveStep[] = [];
  const queue = createStepQueue(
    (frame, _sensor, signal) =>
      new Promise((resolve, reject) => {
        asked.push({
          time: frame.time_us,
          signal,
          answer: (bytes) => resolve(new ArrayBuffer(bytes)),
          fail: () => reject(new Error("refused")),
        });
      }),
    (steps) => handed.push(...steps),
  );
  const settle = () => new Promise((resolve) => setImmediate(resolve));
  return { asked, handed, queue, settle, numbers: () => handed.map((one) => one.number) };
}

function goneOf(one: LiveStep): string[] {
  return (one.frame.gone_sensors ?? []).map((row) => row.sensor_id);
}

test("a step is handed on when its sweeps are read, and never before an older one", async () => {
  const { asked, queue, settle, numbers } = held();
  queue.add([step(1), step(2, ["left", "right"]), step(3, [])]);
  assert.deepEqual(asked.map((one) => one.time), [2, 2, 1]);
  asked[0]?.answer(24);
  asked[1]?.answer(24);
  await settle();
  assert.deepEqual(numbers(), []);
  assert.equal(queue.size(), 3);
  asked[2]?.answer(24);
  await settle();
  assert.deepEqual(numbers(), [1, 2, 3]);
  assert.equal(queue.size(), 0);
});

test("a step without sweeps is handed on at once", () => {
  const { queue, numbers } = held();
  queue.add([step(1, []), step(2, [])]);
  assert.deepEqual(numbers(), [1, 2]);
});

test("a sweep that has left the buffer is marked on its step; a failed request is not", async () => {
  const { asked, handed, queue, settle } = held();
  queue.add([step(1), step(2)]);
  asked[0]?.fail(); // step 2: the newest is read first
  asked[1]?.answer(0);
  await settle();
  assert.deepEqual(handed.map(goneOf), [["lidar"], []]);
  assert.deepEqual(handed.map((one) => one.frame.point_sensors.length), [0, 1]);
});

test("while requests hang, the newest sweeps wait and the older ones are given up and marked", async () => {
  const { asked, handed, queue, settle, numbers } = held();
  queue.add([step(1), step(2), step(3), step(4)]);
  for (let number = 5; number <= 54; number += 1) queue.add([step(number)]);
  assert.equal(asked.length, 4); // the other connections stay free
  for (const one of asked.slice()) one.answer(24);
  await settle();
  // Steps 5 to 34 were given up; the newest twenty wait, the last of them asked for first.
  assert.deepEqual(numbers(), Array.from({ length: 34 }, (_, index) => index + 1));
  assert.deepEqual(handed.map((one) => goneOf(one).length), [...Array(4).fill(0), ...Array(30).fill(1)]);
  assert.deepEqual(asked.slice(4).map((one) => one.time), [54, 53, 52, 51]);
  assert.equal(queue.size(), HELD_PER_SENSOR);
});

test("a page that is a little too slow stays close to the session, and marks what it did not get", async () => {
  const { asked, handed, queue, settle, numbers } = held();
  let answered = 0;
  const answerAll = async () => {
    for (const one of asked.slice(answered)) one.answer(24);
    answered = asked.length;
    await settle();
  };
  // Five sweeps come for every four that are read.
  for (let newest = 5; newest <= 300; newest += 5) {
    queue.add([4, 3, 2, 1, 0].map((back) => step(newest - back)));
    await answerAll();
    assert.ok(queue.size() <= HELD_PER_SENSOR, `${queue.size()} steps wait at step ${newest}`);
  }
  while (queue.size() > 0) await answerAll();
  assert.deepEqual(numbers(), Array.from({ length: 300 }, (_, index) => index + 1));
  const gone = handed.filter((one) => goneOf(one).length === 1).length;
  assert.ok(gone > 0);
  assert.equal(gone + asked.length, 300); // each sweep was read or marked, never both
});

test("a queue that is cleared hands on nothing more, and takes in the next session", async () => {
  const { asked, queue, settle, numbers } = held();
  queue.add([step(7), step(8), step(9), step(10), step(11)]);
  queue.clear();
  assert.ok(asked.every((one) => one.signal.aborted));
  for (const one of asked) one.answer(24);
  await settle();
  assert.deepEqual(numbers(), []);
  assert.equal(asked.length, 4); // the one that waited is never asked for
  queue.add([step(1)]);
  asked[4]?.answer(24);
  await settle();
  assert.deepEqual(numbers(), [1]);
});
