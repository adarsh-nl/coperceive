// SPDX-License-Identifier: Apache-2.0
/**
 * Native notifications for the cluster jobs the app is already watching
 * (Settings → General → "Notify me when a cluster job finishes", off by default).
 *
 * The job watchers (JobWatch for run jobs, the dataset view for prepare jobs,
 * trainingWatch for trainings) hand every state they read to `observeJob`. This module alone decides
 * whether that is news: one notification per job, when a job that was seen
 * pending or running reaches finished, failed or cancelled. It starts no timer
 * and reads nothing from the cluster; with the setting off it calls nothing of
 * the notification plugin.
 */
import { getPersistentState, isTauriEnvironment, isViewerWindow } from "./local";
import { isJobActive } from "./runPlan";

export type JobOutcome = "finished" | "failed" | "cancelled";

/** A job as a watcher describes it. */
export interface WatchedJob {
  /** The server profile the job runs on; with `jobId` it identifies the job. */
  profileId: string;
  jobId: string;
  /** The name the app shows for the job, for example "Job 700001". */
  name: string;
  /** One sentence of the app's own wording for a failed job. */
  failureSummary?: string;
  /** Shows the job in the app. Called at most once, after a click on its notification. */
  open?: () => void;
}

export type PermissionAnswer = { ok: true } | { ok: false; message: string };

/** What the notifier needs from outside: the setting and the plugin's JavaScript API. */
export interface NotifierDeps {
  enabled: () => Promise<boolean>;
  isPermissionGranted: () => Promise<boolean>;
  requestPermission: () => Promise<string>;
  sendNotification: (options: { id: number; title: string; body: string }) => void | Promise<void>;
  /** Calls `handler` with the identifier of a notification the user clicked. */
  onClicked: (handler: (id: number) => void) => Promise<unknown>;
  storage: Pick<Storage, "getItem" | "setItem"> | null;
  /** The identifier of the first notification; random when absent. */
  firstId?: number;
}

/** The event the desktop shell sends for a click (src-tauri/src/job_notifications.rs). */
export const CLICKED_EVENT = "job-notification-clicked";
export const NOTIFICATION_TITLE = "Coperceive";
export const FALLBACK_JOB_NAME = "Cluster job";
export const PERMISSION_REFUSED =
  "This computer does not allow Coperceive to show notifications, so the setting stays off. Allow notifications for Coperceive in the system settings, then turn it on again.";
export const PERMISSION_FAILED =
  "Coperceive could not ask this computer for permission to show notifications, so the setting stays off. Restart Coperceive and try again; the job's own view still shows how it ended.";

const NOTIFIED_KEY = "coperceive-job-notified";
const NOTIFIED_LIMIT = 200;
const TARGET_LIMIT = 20;
const NAME_LIMIT = 80;
const SUMMARY_LIMIT = 120;
const LAST_ID = 2_000_000_000;

/** The outcome a scheduler state stands for, or null while there is none to report. */
export function jobOutcome(state: string): JobOutcome | null {
  if (state === "completed") return "finished";
  if (state === "failed" || state === "cancelled") return state;
  return null;
}

/** Control characters become spaces; runs of white space become one space. */
function clean(text: string): string {
  let out = "";
  for (const ch of text) {
    const code = ch.codePointAt(0) ?? 0;
    out += code < 0x20 || (code >= 0x7f && code <= 0x9f) ? " " : ch;
  }
  return out.replace(/\s+/g, " ").trim();
}

/**
 * True for text with the shape of a path, an address, a full host name or a
 * secret: a slash, backslash, "@" or "~", "..", a host name of three or more
 * dotted labels, or an unbroken run of 24 or more letters and digits. A bare
 * word (a user name, a host name of one or two labels), a numeric network
 * address and a shorter token have no such shape and pass: what keeps those
 * out is that the watchers build the name from the job number, the adapter
 * name, the split folder name and fixed words only.
 */
function couldIdentify(text: string): boolean {
  return /[\\/@~]|\.\.|[A-Za-z0-9-]+\.[A-Za-z0-9-]+\.[A-Za-z]{2,}|[A-Za-z0-9+_=-]{24,}/.test(text);
}

function capped(text: string, limit: number): string {
  return text.length > limit ? `${text.slice(0, limit - 1).trimEnd()}…` : text;
}

/**
 * The job name as a notification may show it. A name that is empty or has one
 * of the shapes above is replaced by a generic one, which keeps the job number
 * (digits only) so that two such notifications can be told apart.
 */
export function safeJobName(name: string, jobId = ""): string {
  const cleaned = clean(name);
  if (cleaned && !couldIdentify(cleaned)) return capped(cleaned, NAME_LIMIT);
  return /^\d{1,20}$/.test(jobId) ? `${FALLBACK_JOB_NAME} ${jobId}` : FALLBACK_JOB_NAME;
}

/**
 * The notification's text: "<job name>: finished", "<job name>: cancelled", or
 * "<job name>: failed. <summary>" with the first line of the summary, which is
 * left out when it is empty or has one of the shapes above.
 */
export function notificationText(name: string, outcome: JobOutcome, failureSummary = "", jobId = ""): string {
  const text = `${safeJobName(name, jobId)}: ${outcome}`;
  if (outcome !== "failed") return text;
  const summary = clean(failureSummary.split(/\r?\n/, 1)[0] ?? "");
  return summary && !couldIdentify(summary) ? `${text}. ${capped(summary, SUMMARY_LIMIT)}` : text;
}

export function createJobNotifier(deps: NotifierDeps) {
  /** Jobs seen in this session; true once there is nothing more to say about one. */
  const settled = new Map<string, boolean>();
  /** What a click on a sent notification opens, by notification identifier. */
  const targets = new Map<number, () => void>();
  let nextId = deps.firstId ?? 1 + Math.floor(Math.random() * 1_000_000_000);
  let listening: Promise<unknown> | null = null;

  const notified = (): string[] => {
    try {
      const parsed: unknown = JSON.parse(deps.storage?.getItem(NOTIFIED_KEY) ?? "[]");
      return Array.isArray(parsed) ? parsed.filter((item): item is string => typeof item === "string") : [];
    } catch {
      return [];
    }
  };

  const remember = (key: string) => {
    try {
      const keys = [...notified().filter((item) => item !== key), key].slice(-NOTIFIED_LIMIT);
      deps.storage?.setItem(NOTIFIED_KEY, JSON.stringify(keys));
    } catch {
      // Not persisted; this session still announces the job only once.
    }
  };

  /** A click on notification `id`: show its job, once. */
  const clicked = (id: number) => {
    const open = targets.get(id);
    if (!open) return;
    targets.delete(id);
    open();
  };

  const deliver = async (job: WatchedJob, outcome: JobOutcome): Promise<void> => {
    try {
      if (!(await deps.enabled())) return;
      // Asking happens only when the setting is turned on, never here.
      if (!(await deps.isPermissionGranted())) return;
      listening ??= deps.onClicked(clicked).catch(() => undefined);
      await listening;
      const id = nextId;
      nextId = nextId >= LAST_ID ? 1 : nextId + 1;
      if (job.open) {
        targets.set(id, job.open);
        for (const oldest of targets.keys()) {
          if (targets.size <= TARGET_LIMIT) break;
          targets.delete(oldest);
        }
      }
      await deps.sendNotification({
        id,
        title: NOTIFICATION_TITLE,
        body: notificationText(job.name, outcome, job.failureSummary, job.jobId),
      });
    } catch {
      // A notification is an extra: the job's own view still shows how it ended.
    }
  };

  /**
   * A watcher read `state` for `job`. The first known state of a job is never
   * news: a job that is finished, failed or cancelled then is old, and so is
   * one that was announced before a restart. A state that says neither
   * (`unknown`, which a submit can return when the scheduler has not listed
   * the job yet) decides nothing; the next state does. After a job was seen
   * pending or running, the first finished, failed or cancelled state is
   * announced once, whichever view reads it first.
   */
  const observe = (job: WatchedJob, state: string): Promise<void> => {
    const key = `${job.profileId}|${job.jobId}`;
    const known = settled.get(key);
    const outcome = jobOutcome(state);
    if (known === undefined) {
      if (notified().includes(key) || outcome !== null) settled.set(key, true);
      else if (isJobActive(state)) settled.set(key, false);
      return Promise.resolve();
    }
    if (known || outcome === null) return Promise.resolve();
    settled.set(key, true);
    remember(key);
    return deliver(job, outcome);
  };

  /** For the settings switch: is the app allowed to notify? Asks the system only if it must. */
  const askPermission = async (): Promise<PermissionAnswer> => {
    try {
      if (await deps.isPermissionGranted()) return { ok: true };
      const answer = await deps.requestPermission();
      return answer === "granted" ? { ok: true } : { ok: false, message: PERMISSION_REFUSED };
    } catch {
      return { ok: false, message: PERMISSION_FAILED };
    }
  };

  return { observe, askPermission, clicked };
}

/** Only the desktop app's main window may notify; a browser page or the viewer window may not. */
function mainDesktopWindow(): boolean {
  return isTauriEnvironment() && !isViewerWindow();
}

async function plugin() {
  if (!mainDesktopWindow()) throw new Error("Notifications need the desktop app's main window.");
  return await import("@tauri-apps/plugin-notification");
}

/** The store that remembers announced jobs across restarts; null where there is none. */
function browserStorage(): Storage | null {
  try {
    return typeof localStorage === "undefined" ? null : localStorage;
  } catch {
    return null;
  }
}

const notifier = createJobNotifier({
  enabled: async () => mainDesktopWindow() && (await getPersistentState())?.notify_job_finished === true,
  isPermissionGranted: async () => (await plugin()).isPermissionGranted(),
  requestPermission: async () => (await plugin()).requestPermission(),
  sendNotification: async (options) => (await plugin()).sendNotification(options),
  onClicked: async (handler) => {
    const { listen } = await import("@tauri-apps/api/event");
    return await listen<number>(CLICKED_EVENT, (event) => handler(event.payload));
  },
  storage: browserStorage(),
});

/** Called by a job watcher with every state it reads for a job. */
export function observeJob(job: WatchedJob, state: string): void {
  void notifier.observe(job, state);
}

/** Called when the setting is turned on. */
export function requestJobNotificationPermission(): Promise<PermissionAnswer> {
  return notifier.askPermission();
}
