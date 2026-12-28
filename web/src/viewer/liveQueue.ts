// SPDX-License-Identifier: Apache-2.0
/**
 * The steps of a live session whose sweeps are still being read. The page asks for steps on its
 * own clock (useLiveSession.ts) and puts them here; the sweeps are read beside that, the newest
 * first. A step is handed on, in order, once each of its sweeps is read or known to be gone.
 */
import { dropSweep } from "./live.ts";
import type { FrameDocument, FrameSensorKey } from "./types.ts";

/** Sweeps read at once. A browser opens about six connections to one server: the next steps and
 * the Record button need theirs whatever the sweeps are doing. */
const LOADS = 4;
/** The server keeps the newest 20 sweeps of a topic. A sweep that still waits when that many newer
 * ones of its sensor have come is gone there: it is given up, and its step says so. Newer ones
 * that were read count too, or a page that is a little too slow would hold every step back for
 * a sweep it can no longer get. */
export const HELD_PER_SENSOR = 20;

export type LiveStep = {
  /** The server's number of the step. */
  number: number;
  frame: FrameDocument;
  /** How many of its sweeps were gone before this page could have read them. */
  goneBefore: number;
};

type Pending = { step: LiveStep; open: number };
/** `turn` numbers the sweeps of one sensor (`key`) in the order they came. */
type Sweep = { pending: Pending; sensor: FrameSensorKey; key: string; turn: number };

export type StepQueue = {
  add: (steps: LiveStep[]) => void;
  /** Steps not handed on yet. */
  size: () => number;
  /** Forget every step that is not handed on, and stop reading its sweeps. */
  clear: () => void;
};

export function createStepQueue(
  /** The points of one sweep, empty when they have left the live buffer. */
  load: (frame: FrameDocument, sensor: FrameSensorKey, signal: AbortSignal) => Promise<ArrayBuffer>,
  hand: (steps: LiveStep[]) => void,
): StepQueue {
  let steps: Pending[] = []; // oldest first
  let waiting: Sweep[] = []; // oldest first, not asked for yet
  const came = new Map<string, number>(); // the turn of each sensor's newest sweep
  // One controller per request: a signal kept for the whole session would keep every sweep.
  const underWay = new Set<AbortController>();

  const giveUp = ({ pending, sensor }: Sweep) => {
    dropSweep(pending.step.frame, sensor.agent_id, sensor.sensor_id);
    pending.open -= 1;
  };

  const handOn = () => {
    const blocked = steps.findIndex((pending) => pending.open > 0);
    const ready = steps.splice(0, blocked < 0 ? steps.length : blocked);
    if (ready.length > 0) hand(ready.map((pending) => pending.step));
  };

  const read = async (sweep: Sweep) => {
    const controller = new AbortController();
    const { pending, sensor } = sweep;
    underWay.add(controller);
    let gone = false;
    try {
      gone = (await load(pending.step.frame, sensor, controller.signal)).byteLength === 0;
    } catch {
      // The view asks again when it draws the step, and says what went wrong.
    }
    if (controller.signal.aborted) return;
    underWay.delete(controller);
    if (gone) giveUp(sweep);
    else pending.open -= 1;
    readNext();
    handOn();
  };

  const readNext = () => {
    while (underWay.size < LOADS) {
      const newest = waiting.pop();
      if (!newest) return;
      void read(newest);
    }
  };

  return {
    add(added) {
      for (const step of added) {
        const sensors = step.frame.point_sensors.filter((sensor) => sensor.count > 0);
        const pending = { step, open: sensors.length };
        steps.push(pending);
        for (const sensor of sensors) {
          const key = JSON.stringify([sensor.agent_id, sensor.sensor_id]);
          const turn = (came.get(key) ?? 0) + 1;
          came.set(key, turn);
          waiting.push({ pending, sensor, key, turn });
        }
      }
      waiting = waiting.filter((sweep) => {
        const held = (came.get(sweep.key) ?? 0) - sweep.turn < HELD_PER_SENSOR;
        if (!held) giveUp(sweep);
        return held;
      });
      readNext();
      handOn();
    },
    size: () => steps.length,
    clear() {
      for (const controller of underWay) controller.abort();
      underWay.clear();
      steps = [];
      waiting = [];
      came.clear();
    },
  };
}
