// SPDX-License-Identifier: Apache-2.0
import { useCallback, useEffect, useRef, useState } from "react";

import {
  cameraImageChoices,
  datasetPreviews,
  datasetPreviewsCommand,
  formatBytes,
  getCameraImagesSetting,
  remoteViewCache,
  setCameraImagesSetting,
  VIEWING_CACHE_CAPS,
  type CameraImagesMode,
  type CameraImagesSetting,
  type CameraPreviewsUsage,
  type RemoteViewCache,
} from "./clusterDatasets";
import { ConfirmCommandDialog, type ConfirmCommandText } from "./components/ConfirmCommandDialog";
import { useFocusAfterDialog } from "./components/useFocusAfterDialog";
import { errorSentence, errorText } from "./errors";
import type { ServerEntry } from "./hpc";
import { listServerProfiles } from "./local";
import { SettingRow } from "./SettingRow";

const ALL = "";

const inScenes = (size: { bytes: number; scenes: number }) =>
  `${formatBytes(size.bytes)} in ${size.scenes} scene${size.scenes === 1 ? "" : "s"}`;

/** What the "Remove previews" dialog asks about, fixed when it opens; only the text arrives later. */
interface Removal {
  profileId: string;
  serverName: string;
  usage: CameraPreviewsUsage;
  text: ConfirmCommandText;
}

/**
 * Settings → Cluster datasets: what the next prepare preview starts with for
 * camera images, per server (or for every server), and the disk the saved
 * previews use with a confirmed "Remove previews". Changing the choice never
 * changes scenes that are already prepared. Also the local "Viewing cache" of
 * sweeps and images read over SSH: its size cap and "Clear cache".
 */
export function ClusterDatasetSettings() {
  const [servers, setServers] = useState<ServerEntry[]>([]);
  const [scope, setScope] = useState<string>(ALL);
  const [setting, setSetting] = useState<CameraImagesSetting | null>(null);
  const [usage, setUsage] = useState<CameraPreviewsUsage | null>(null);
  const [usageError, setUsageError] = useState<string | null>(null);
  const [confirming, setConfirming] = useState<Removal | null>(null);
  const [removed, setRemoved] = useState("");
  const usageRef = useRef<HTMLDivElement>(null);
  const focusUsage = useFocusAfterDialog(confirming !== null, () => usageRef.current);
  const [viewingCache, setViewingCache] = useState<RemoteViewCache | null>(null);

  const changeViewingCache = useCallback(async (change: { capBytes?: number; clear?: boolean } = {}) => {
    try {
      setViewingCache(await remoteViewCache(change));
    } catch {
      setViewingCache(null);
    }
  }, []);

  useEffect(() => {
    void changeViewingCache();
  }, [changeViewingCache]);

  useEffect(() => {
    void listServerProfiles()
      .then((list) => setServers(Array.isArray(list) ? list : []))
      .catch(() => setServers([]));
  }, []);

  const profileId = scope === ALL ? null : scope;

  const loadUsage = useCallback(async (id: string) => {
    setUsage(null);
    setUsageError(null);
    try {
      const value = await datasetPreviews(id, null);
      setUsage(value && typeof value.bytes === "number" ? value : null);
    } catch (err) {
      setUsageError(errorText(err, "Could not read the previews on this server."));
    }
  }, []);

  useEffect(() => {
    setConfirming(null);
    setRemoved("");
    void getCameraImagesSetting(profileId)
      .then((value) => setSetting(value && typeof value.effective === "string" ? value : null))
      .catch(() => setSetting(null));
    if (profileId) {
      void loadUsage(profileId);
    } else {
      setUsage(null);
      setUsageError(null);
    }
  }, [profileId, loadUsage]);

  // For one server the choice is its own, or "same as for every server".
  const chosen: CameraImagesMode | "inherit" | null = setting
    ? profileId
      ? (setting.profile ?? "inherit")
      : setting.default
    : null;

  const choose = async (mode: CameraImagesMode | null) => {
    const value = await setCameraImagesSetting(profileId, mode);
    if (value && typeof value.effective === "string") setSetting(value);
  };

  const askToRemove = (id: string, shown: CameraPreviewsUsage) => {
    const serverName = servers.find((server) => server.id === id)?.profile.name || id;
    const asked: Removal = { profileId: id, serverName, usage: shown, text: { state: "loading" } };
    setRemoved("");
    setConfirming(asked);
    const settle = (text: ConfirmCommandText) =>
      setConfirming((current) => (current === asked ? { ...asked, text } : current));
    datasetPreviewsCommand(id).then(
      (text) => settle({ state: "ready", text }),
      (error: unknown) => settle({ state: "failed", message: errorSentence(error) }),
    );
  };

  // Called by the dialog once confirmed; a failure is thrown so the dialog says what happened.
  const removePreviews = async (asked: Removal, text: string) => {
    let done: CameraPreviewsUsage;
    try {
      done = await datasetPreviews(asked.profileId, text);
    } catch (error) {
      throw new Error(errorSentence(error));
    }
    setRemoved(done?.removed ? `Removed ${inScenes(done.removed)}.` : "");
    focusUsage();
    setConfirming(null);
    void loadUsage(asked.profileId);
  };

  return (
    <section className="settings-section" aria-label="Cluster datasets">
      <h3 className="settings-heading">Cluster datasets</h3>
      <label className="settings-field">
        <span>Camera images when preparing</span>
        <select value={scope} onChange={(event) => setScope(event.target.value)} aria-label="Server">
          <option value={ALL}>Every server</option>
          {servers.map((server) => (
            <option key={server.id} value={server.id}>
              {server.profile.name || server.id}
            </option>
          ))}
        </select>
      </label>
      {chosen === null ? null : (
        <div role="radiogroup" aria-label="Camera images when preparing">
          {profileId ? (
            <SettingRow
              type="radio"
              name="camera-images-setting"
              value="inherit"
              checked={chosen === "inherit"}
              title="Same as for every server"
              description={`Now: ${setting?.default === "previews" ? "save previews" : "read originals"}.`}
              onChange={() => void choose(null)}
            />
          ) : null}
          {cameraImageChoices(0).map((choice) => (
            <SettingRow
              key={choice.mode}
              type="radio"
              name="camera-images-setting"
              value={choice.mode}
              checked={chosen === choice.mode}
              title={choice.label}
              description={
                choice.mode === "previews"
                  ? "Uses disk in the results folder; the prepare preview shows how much."
                  : choice.detail
              }
              onChange={() => void choose(choice.mode)}
            />
          ))}
          <p className="setting-note">Applies to the next prepare; prepared scenes keep theirs. You can still change it in each prepare preview.</p>
        </div>
      )}
      {profileId ? (
        <div
          ref={usageRef}
          className="previews-usage"
          role="group"
          aria-label="Camera previews on this server"
          aria-live="polite"
          tabIndex={-1}
        >
          {removed ? <p className="setting-note">{removed}</p> : null}
          {usageError ? <p className="setting-note error">{usageError}</p> : null}
          {usage ? (
            <p className="setting-note">
              Previews on this server: {usage.bytes > 0 ? inScenes(usage) : "none"}.
            </p>
          ) : usageError ? null : (
            <p className="setting-note">Reading previews on this server…</p>
          )}
          {usage && usage.bytes > 0 ? (
            <button
              type="button"
              className="ghost"
              onClick={(event) => {
                // Some webviews do not focus a button on a mouse click; the dialog gives the focus back to it.
                event.currentTarget.focus();
                askToRemove(profileId, usage);
              }}
            >
              Remove previews…
            </button>
          ) : null}
          {confirming ? (
            <ConfirmCommandDialog
              title="Remove the camera previews?"
              serverName={confirming.serverName}
              effect="this runs the command below on the login node: it deletes the saved camera previews and submits no job"
              details={
                <ul style={{ margin: 0, paddingLeft: "1.1rem" }}>
                  <li>Previews on this server: {inScenes(confirming.usage)}</li>
                  <li>Only the previews are deleted; the scenes stay viewable from the dataset's originals.</li>
                </ul>
              }
              command={confirming.text}
              commandLabel="Command"
              confirmLabel="Remove previews"
              busyLabel="Removing…"
              onConfirm={(text) => removePreviews(confirming, text)}
              onCancel={() => setConfirming(null)}
            />
          ) : null}
        </div>
      ) : null}
      {viewingCache ? (
        <div className="viewing-cache" aria-live="polite">
          <label className="settings-field">
            <span>Viewing cache</span>
            <select
              aria-label="Viewing cache size"
              value={viewingCache.cap_bytes}
              onChange={(event) => void changeViewingCache({ capBytes: Number(event.target.value) })}
            >
              {[...new Set([...VIEWING_CACHE_CAPS, viewingCache.cap_bytes])]
                .sort((a, b) => a - b)
                .map((cap) => (
                  <option key={cap} value={cap}>
                    {formatBytes(cap)}
                  </option>
                ))}
            </select>
          </label>
          <p className="setting-note">
            Prepared scenes are read over SSH, with no cluster job; sweeps and images you viewed are kept on this Mac up to this size. In use: {formatBytes(viewingCache.used_bytes)}.
          </p>
          <button
            type="button"
            className="ghost"
            onClick={() => void changeViewingCache({ clear: true })}
            disabled={viewingCache.used_bytes === 0}
          >
            Clear cache
          </button>
        </div>
      ) : null}
    </section>
  );
}
