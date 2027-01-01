# v0.2 F10: a notification when a watched cluster job ends

Written on 2026-12-22 against `release/v0.2.0` at `d5ea9b5`. User documentation: [Desktop settings, General](../desktop/settings.md#general) and [Evaluate a model on the HPC from the app, Notifications](../guides/evaluate-on-hpc.md#notifications-when-a-job-ends).

## What the feature is

**Settings → General → "Notify me when a cluster job finishes"**, off by default. When it is on, the app shows one native notification when a cluster job it is already watching finishes, fails or is cancelled: `<job name>: finished`, `<job name>: failed. <one sentence>`, `<job name>: cancelled`. A click on the notification brings the main window forward at that job. Nothing is sent anywhere: the notification is handed to the operating system on the same computer.

Not in this feature: new polling, new cluster commands, a background service, notifications while the app is closed, e-mail or other channels, sounds.

## The watchers that exist

Both are timers in the main window's page; the desktop shell has none.

| Watcher | Where | Reads | When it runs |
| --- | --- | --- | --- |
| Run jobs (evaluations and model runs) | `web/src/desktop/JobWatch.tsx` | `job_watch_status`, every 10 s while pending or running, and on **Refresh now** | From **Submit job** in New evaluation until that plan's job panel is replaced or the app closes; from **Submit job** in New experiment, which shows a panel for every job submitted from it, until the app closes |
| Prepare jobs | `web/src/desktop/hpc/DatasetView.tsx` (`fetchStatus`) | `dataset_prepare_job_status` per submitted job, every 5 s | While the dataset view that submitted them is open in the HPC workspace |
| Trainings (added with their curves, [a4c2 in detail](v02-a4-training-runs.md#a4c2-in-detail)) | `web/src/desktop/trainingWatch.ts` | `training_status`, every 60 s until the job has ended, and on **Refresh** | From **Submit training**, or from the first opening of the Training page after a start, until the job ends or the app closes |

Run history reads on demand and is not a watcher. Local import and download jobs are not cluster jobs. So "a job the app is watching" means a job submitted in this session whose view is still mounted. A job from an earlier session is not watched, and nothing is notified for it, except a training: it is kept on this computer and watched again, and announced if this session saw it waiting or running.

Two in-app signals existed and are unchanged: the job panel's own state line, and the "preparation finished, N scenes ready" toast, raised once per dataset by `publishDatasetJobs` (`jobsStore.ts`). That signal is per dataset and knows only "nothing in flight any more"; it cannot tell failed from cancelled and it is not per job, so the notification does not hang on it. The toast stays as it is.

## One place raises a notification

`web/src/desktop/jobNotifications.ts`. The watchers call `observeJob(job, state)` with every state they hold or read; they decide nothing.

```ts
interface WatchedJob { profileId: string; jobId: string; name: string; failureSummary?: string; open?: () => void }
observeJob(job, state): void                               // watchers
requestJobNotificationPermission(): Promise<PermissionAnswer>   // the settings switch
createJobNotifier(deps)                                    // the same logic over injected functions, for tests
```

Rules, all in `createJobNotifier`:

- **The first known state is never news.** Pending or running opens the job. Finished, failed or cancelled closes it for good: a job that had already ended when the app first saw it is never announced. `unknown` decides nothing, at first sight or later: a submit can return it when the scheduler has not listed the job yet, and the next known state then counts as the first. `JobWatch` hands over the state the submit returned before any polled state, and a polled state only for the job it was read for (the panel is reused when the same plan is submitted again); the dataset view hands over the state it held before each poll.
- **Once.** The first finished, failed or cancelled state of an open job is announced, and the job is closed. The key is `profile id | job id`, so two views of one job, repeated reads, a failed poll followed by a good one, or a state that changes afterwards produce nothing more.
- **Not after a restart either.** Closed keys are kept in `localStorage` (`coperceive-job-notified`, the newest 200). A job found there at first sight is closed even if the scheduler reports it as running again. `localStorage` and not `state.json`, because every state save rewrites the whole file.
- **The setting is read when a job ends**, through `get_persistent_state`, so there is no cached copy to go stale. Off: the job is still closed (turning the setting on later does not announce old ends) and no function of the plugin is called. On: `isPermissionGranted()`; if not granted, nothing is sent and nothing is asked. Then `sendNotification({ id, title: "Coperceive", body })`.
- **No extra reads.** The notifier has no function that reaches the cluster. Two jsdom tests (`jobWatchNotifications.test.ts`, `hpc/datasetViewNotifications.test.ts`) run the same job life with the setting off and on and compare every command each watcher sent.
- **Errors.** A failed send or a failed permission check is swallowed: the job's own view still shows how it ended.

## What the text may contain

`<job name>` is the name the app already shows: `Job <number>` for a run (the title of its job panel; the app has no friendlier name for a run), `Preparation of <DATASET · split> (job <number>)` for a prepare job. The sentence after `failed.` is fixed text of the app, never the job's error output (that holds cluster paths): for a run "Open the job in Coperceive to see its error output.", for a prepare job "Check the job log on the cluster, then prepare again." (the sentence the dataset view already shows).

What keeps a path, host name, user name or token out is how the text is built: only from the job number, the adapter name, the split folder's name and fixed sentences. `safeJobName` and `notificationText` add a check on top. Control characters become spaces, the name is cut at 80 characters and the sentence at 120, and a name or sentence that holds `/`, `\`, `@`, `~`, `..`, a host name of three or more dotted labels or an unbroken run of 24 or more letters and digits is not shown: the name becomes "Cluster job <number>" (the number only when it is all digits), the sentence is left out. That check cannot recognise a bare word (a user name, a host name of one or two labels), a numeric network address or a token shorter than 24 characters; it does not need to as long as no watcher puts one into a name.

## The setting

`notify_job_finished: bool` in `AppPersistentState` (`src-tauri/src/state.rs`): `#[serde(default)]`, `false` in `Default`, written only through the main window's patch scope (the viewer window's scope refuses the key). `SETTINGS_DEFAULTS.general.notify_job_finished = false` in `settingsDefaults.ts`, pinned by the test beside it. The row is `JobNotificationSetting.tsx`, shown in the main window only.

- Turning it **on**: the switch shows on while `requestJobNotificationPermission()` runs (`isPermissionGranted()`, and `requestPermission()` only if that says no). Meanwhile it ignores clicks and is marked `aria-disabled`; it is not `disabled`, so it keeps the keyboard focus. Granted: the value is saved. Refused, or the request threw: the switch goes back to off, nothing is saved, and a `role="alert"` note under the row, tied to the switch with `aria-describedby`, says why and what to do.
- Turning it **off**, and **Reset to defaults**: saved at once; the system is not asked anything. A reset while the system is still being asked wins: the late answer is dropped.

## Permission, platform by platform

Read in the plugin's source, `tauri-plugin-notification` 2.8.1 from the Cargo registry (file paths are inside that crate):

- `src/desktop.rs`, `Notification::request_permission` and `permission_state`: "Desktop applications do not need to ask for this permission, so this always resolves to `PermissionState::Granted` without prompting the user." So on macOS, Windows and Linux the plugin itself never shows a prompt and never reports a refusal; the app's refusal path is for a platform or a later plugin version that does.
- `src/init-iife.js`: the plugin puts its own `window.Notification` into every window. On macOS and Linux that script calls `is_permission_granted` once per page load; on Windows it assumes "granted".
- `src/desktop.rs`, `imp::Notification::build`: the notification is sent through the `notify-rust` crate. On macOS it is sent under the app's bundle identifier (a development build is sent as the Terminal app). On Windows the app identity is set only for an installed app, not for a build run from a `target` folder. On Linux it goes to the session's notification service over D-Bus; without one, the send fails and is ignored.
- `README.md`: Rust 1.90 or newer is needed to build the plugin.

Unverified, because no desktop session exists where this was written: whether macOS asks the user on the first notification, how each system shows it, and what the system does when the user has turned notifications off for the app (the plugin gives the app no way to know; the notification is then simply not shown). The user docs say where to allow notifications in general terms.

## Capabilities

`src-tauri/capabilities/default.json` (main window, the app's own page) gains exactly three permissions: `notification:allow-is-permission-granted`, `notification:allow-request-permission`, `notification:allow-notify`. Not `notification:default`, which also allows action types, listeners, removal and the mobile-only commands. The viewer window's capability is unchanged. `tauri.conf.json` is unchanged; it turns capabilities on by identifier. `src-tauri/tests/notification_capability.rs` pins both permission lists, that list of identifiers and the names of the files in the capabilities folder, so a third capability cannot be added or turned on unnoticed.

Consequence: the plugin's page script also runs in the viewer window, where its one `is_permission_granted` call is refused by the shell. That refusal reaches the page as an unhandled promise rejection, which `globalErrors.ts` would record as the window's last error. `isExpectedNotificationRefusal` recognises exactly that refusal (the shell's text in a development build and in a release build, read in `tauri` 2.12.4, `src/ipc/authority.rs` and `src/webview/mod.rs`) and leaves it out of the record. The other choice, giving the viewer window that one permission, was not taken: the viewer window keeps no notification command at all. The filter only matters when the refusal arrives after the app has mounted (the recorder is installed in a React effect, the plugin's script runs at document start); a refusal that arrives earlier is not recorded either way. In both cases the webview's own console may show one "unhandled rejection" line per viewer page load on macOS and Linux. Unverified.

## A click on the notification

The plugin reports a click on desktop (`src/desktop.rs`, `NotificationBuilder::show` and `Notification::on_action`): "a click on the notification (`tap`) … is reported …, as far as the notification server reports it", only for notifications shown while a handler exists, and on Windows "a click is only reported while the toast is on screen, not once it moved to the Action Center".

- The shell registers one handler at start-up (`register_job_notification_clicks` in `main.rs`). For a `tap` on a notification with an identifier (`job_notifications::clicked_notification`), it brings the main window forward (`present_main_window`, also when the viewer has hidden it), sends the existing `navigate-hpc-workspace` event, and sends `job-notification-clicked` with the identifier to the main window's label (`emit_to`). In `tauri` 2.12.4 a page listener registered without a target still matches every event (`src/event/listener.rs`, `match_any_or_filter`), so what keeps the events inside the main window is that the viewer window's capability holds no event permission. It reads no text of the notification and runs no command.
- The page keeps, for the newest 20 notifications of the session, what each identifier opens, and calls it at most once: for a run, the page it was submitted from (New evaluation or New experiment, which `JobWatch` is told as `section`), with the job's panel scrolled into view on the next frame; for a prepare job, the dataset view (the `coperceive-open-dataset` event the jobs indicator already sends).
- Handled in the shell, so no listener permission is added to any window.
- Where the system reports no click (the cases above, or a notification service that reports none), the system's own behaviour applies and the app does nothing more. The user docs say so. Click behaviour on each system is unverified until tried on a desktop.

## Tests

- `jobNotifications.test.ts`: the plugin's functions faked. Off means no plugin call; the three texts; once per job (two views, repeats, a failed poll, a changed state); already ended at first sight; unknown at submit, then seen running or already ended; unknown in between; not again after a restart; the bounded list; no permission at send time; send and listener failures; the settings answer for granted, asked, refused, thrown; the text rules, with what they cannot see; click once.
- `jobWatchNotifications.test.ts`: `JobWatch` rendered in jsdom over a fake shell and a fake `window.Notification`: the real chain down to the plugin's JavaScript package, a second submit on the same panel, an unknown state at submit, the page a click leads to, and the command comparison.
- `newExperimentScreen.test.ts`: of two jobs submitted from New experiment, a click on the notification of the older one leads to that page and to that job's panel.
- `hpc/datasetViewNotifications.test.ts`: the same for the dataset view and a prepare job it holds: finished, failed, cancelled, already ended, the click, the command comparison, and the unchanged "preparation finished" signal.
- `jobNotificationSetting.test.ts`: the switch in jsdom: on, refused, failed, pending, off, reset, reset while pending.
- `globalErrors.test.ts`: the expected refusal is not recorded; every other rejection is.
- `settingsDefaults.test.ts`: the pinned General defaults gain the key.
- Rust: `state.rs` (off by default, off for an older file, main window only), `job_notifications.rs` (only a tap with an identifier), `tests/notification_capability.rs` (the exact permission lists, the capabilities the configuration turns on, and the files in the capabilities folder).

No test shows a real notification, and none reaches a scheduler.

## Risks

- **Only while a view watches.** Close the dataset view, replace the plan in New evaluation, or quit, and that job is no longer watched. The docs say it in the first sentence.
- **Hidden window.** While the viewer is shown the main window is hidden; if the system slows a hidden page's timers, a notification comes later. Unverified.
- **One waiting thread per notification** on macOS and Windows while a click handler exists (`src/desktop.rs`, `show_tracked` and `wait`). Job notifications are few.
- **A prepare job the user cancels on the cluster** is announced as cancelled; one the app stops tracking without a poll is not announced. Nor is one whose status read answers `unknown`: the dataset view already treats that as ended and stops reading it, so its real end is never seen.
- **A job that ends between the submit and the first read that lists it** (unknown at submit, ended at the first known state) is not announced: the app never saw it pending or running.
- **The refusal text** recognised in `globalErrors.ts` is the shell's wording at `tauri` 2.12.4. If a later version words it differently, the viewer window's diagnostics would list one harmless refusal again; the test names both texts.
