// SPDX-License-Identifier: Apache-2.0
/**
 * Browse a remote server's data folders (v0.1.1 Servers layout):
 * an editable path, breadcrumbs, the folders listed under it, and an
 * inspector for the selected folder.
 *
 * Metadata only, one level at a time: one `coperceive remote scan` over the
 * reused SSH connection lists the folder that is open (newer cluster builds
 * read only that folder; older ones also count and recognise each child).
 * Each folder is read once and kept by its data folder and its path inside
 * it, so going back is instant; a slow or failing folder affects only itself.
 * A listing the scan cut short is not final: it says why and offers Retry,
 * which reads the folder again. Selecting a folder runs the usual `dataset
 * detect` on it once the selection rests on the row; nothing starts on the
 * cluster before the user selects a row, and moving to another row stops the
 * check still running, so at most one detect runs at a time.
 */
import { useEffect, useMemo, useRef, useState } from "react";
import type React from "react";
import {
  browseCrumbs,
  detectDelayMs,
  detectionIsCurrent,
  folderCheckState,
  folderCountsKnown,
  joinBrowsePath,
  parentBrowsePath,
  readingLabel,
  relativeBrowsePath,
  resolveTypedPath,
  shouldDetectFolder,
  skippedMessages,
  truncatedMessage,
} from "./browse";
import type { FolderInfo, ScanDocument, ServerEntry } from "./hpc";
import { remoteScan } from "./local";
import {
  cancelClusterCommand,
  datasetDetect,
  formatLicenceInfo,
  newRequestId,
  splitVersionHint,
  type ClusterDetectDocument,
} from "./clusterDatasets";
import { errorDetails, errorText } from "./errors";
import { GridTable, InspectorSection, PageLayout, PageToolbar, type GridColumn } from "./components/Page";

function nameOf(path: string): string {
  const parts = path.split("/").filter(Boolean);
  return parts[parts.length - 1] ?? path;
}

function isChild(current: string, path: string): boolean {
  if (path === "." || path === current) return false;
  const prefix = current ? `${current}/` : "";
  return path.startsWith(prefix) && !path.slice(prefix.length).includes("/");
}

/** A relative folder path without empty or "." segments ("" is the root). */
function cleanRelative(path: string): string {
  return path
    .split("/")
    .filter((part) => part.length > 0 && part !== ".")
    .join("/");
}

/** The label shown in "Recognised as": what the scan read, else nothing. */
function recognisedOf(folder: FolderInfo): string | null {
  return folder.recognised ?? null;
}

/**
 * The cache key of one folder: its data folder and its path inside it, not the
 * joined full path. With nested data folders (`/data` and `/data/cv`) the same
 * full path is listed from either root, and the listing's rows are relative to
 * the root it was read under, so a listing read under one root must never be
 * reused under the other (its `cv/x` rows would read `/data/cv/cv/x`).
 */
function entryKey(root: string, relative: string): string {
  return `${root}\u0000${cleanRelative(relative)}`;
}

/**
 * One folder's listing, kept by `entryKey`. `path` is its full path, for what
 * the user reads. `requestId` is the request whose reply may fill it: a reply
 * for any other id is ignored.
 */
interface FolderEntry {
  status: "loading" | "ok" | "error" | "cancelled";
  path: string;
  requestId: string;
  startedAt: number;
  document: ScanDocument | null;
  error: string;
}

type FolderEntries = Record<string, FolderEntry>;

export default function HpcBrowse({
  profile,
  header,
  onOpenDataset,
}: {
  profile: ServerEntry;
  /** The server's own row (name, host, Test / Edit), shown above the path. */
  header?: React.ReactNode;
  onOpenDataset?: (detected: ClusterDetectDocument) => void;
}) {
  const roots = profile.profile.data_roots.filter((root) => root.trim().length > 0);
  const firstRoot = roots[0] ?? "";
  const [root, setRoot] = useState<string>(firstRoot);
  // The folder on screen, relative to `root` ("" is the root itself).
  const [current, setCurrent] = useState("");
  const [entries, setEntries] = useState<FolderEntries>({});
  // The same entries, read synchronously by `load` and the reply guards.
  const entriesRef = useRef<FolderEntries>({});
  // The cache key of the folder on screen, for cancelling it when the user moves on.
  const shownKeyRef = useRef("");
  const [pathDraft, setPathDraft] = useState(firstRoot);
  const [pathError, setPathError] = useState("");
  const [now, setNow] = useState(() => Date.now());
  const [selected, setSelected] = useState<string | null>(null);
  const [detected, setDetected] = useState<ClusterDetectDocument | null>(null);
  // The folder path `detected` was read for: a detection that finished for a
  // folder the user has moved off must never open the wrong dataset.
  const [detectedFor, setDetectedFor] = useState<string | null>(null);
  // The folder path whose check finished, whatever it found: an answered
  // "not a dataset" must replace "Checking what this folder holds…".
  const [checkedFor, setCheckedFor] = useState<string | null>(null);
  const [detecting, setDetecting] = useState(false);
  const [detectError, setDetectError] = useState("");

  // Set once a test seed arrives: the seeded listing then stands.
  const seeded = useRef(false);

  const updateEntries = (change: (all: FolderEntries) => FolderEntries) => {
    entriesRef.current = change(entriesRef.current);
    setEntries(entriesRef.current);
  };

  /**
   * Stop reading one folder. With `keep`, the folder says it was stopped and
   * offers Retry; without, it is forgotten, so the next visit reads it again.
   */
  const cancelEntry = (key: string, keep: boolean) => {
    const entry = entriesRef.current[key];
    if (!entry || entry.status !== "loading") return;
    void cancelClusterCommand(entry.requestId).catch(() => undefined);
    updateEntries((all) => {
      const next = { ...all };
      if (keep) next[key] = { ...entry, status: "cancelled", error: `Stopped reading ${entry.path}.` };
      else delete next[key];
      return next;
    });
  };

  /** Stop every read still running (another server, or the browser closes). */
  const cancelAll = () => {
    for (const entry of Object.values(entriesRef.current)) {
      if (entry.status === "loading") void cancelClusterCommand(entry.requestId).catch(() => undefined);
    }
    entriesRef.current = {};
  };

  /**
   * Show a folder: from the cache when it was read, else by one listing.
   * Moving off a folder that is still being read stops that read, so at most
   * one listing per server runs on the login node; `force` reads again (Retry).
   */
  const load = (nextRoot: string, nextPath: string, force = false) => {
    if (seeded.current) return;
    const relative = cleanRelative(nextPath);
    const path = joinBrowsePath(nextRoot, relative);
    const key = entryKey(nextRoot, relative);
    const previousKey = shownKeyRef.current;
    if (previousKey && previousKey !== key) cancelEntry(previousKey, false);
    shownKeyRef.current = key;
    setRoot(nextRoot);
    setCurrent(relative);
    setSelected(null);
    setPathDraft(path);
    setPathError("");

    const existing = entriesRef.current[key];
    if (!force && existing && (existing.status === "ok" || existing.status === "loading")) return;
    if (existing?.status === "loading") cancelEntry(key, false);

    const requestId = newRequestId();
    const startedAt = Date.now();
    setNow(startedAt);
    updateEntries((all) => ({
      ...all,
      [key]: { status: "loading", path, requestId, startedAt, document: null, error: "" },
    }));
    const isLatest = () => {
      const entry = entriesRef.current[key];
      return entry !== undefined && entry.requestId === requestId && entry.status === "loading";
    };
    remoteScan(profile.id, nextRoot, relative, requestId).then(
      (document) => {
        // A late reply (cancelled, retried, or another server) changes nothing.
        if (!isLatest()) return;
        updateEntries((all) => ({
          ...all,
          [key]: { status: "ok", path, requestId, startedAt, document, error: "" },
        }));
      },
      (e: unknown) => {
        if (!isLatest()) return;
        updateEntries((all) => ({
          ...all,
          [key]: { status: "error", path, requestId, startedAt, document: null, error: errorDetails(e) || errorText(e) },
        }));
      },
    );
  };

  useEffect(() => {
    cancelAll();
    setEntries({});
    shownKeyRef.current = "";
    setRoot(firstRoot);
    setCurrent("");
    setSelected(null);
    setPathDraft(firstRoot);
    setPathError("");
    if (firstRoot) load(firstRoot, "");
    // Leaving this server (or the page) stops its reads on the login node.
    return () => cancelAll();
    // Rescan only when another server is shown.
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [profile.id]);

  // Test-only: a seeded scan, as the screenshot tests have no cluster.
  useEffect(() => {
    const handleSeed = (event: Event) => {
      const custom = event as CustomEvent<{ document?: ScanDocument; root?: string }>;
      const seedDocument = custom.detail?.document;
      if (seedDocument) {
        seeded.current = true;
        cancelAll();
        const seedRoot = custom.detail.root ?? seedDocument.root;
        const relative = relativeBrowsePath(seedDocument);
        const path = joinBrowsePath(seedRoot, relative);
        const key = entryKey(seedRoot, relative);
        updateEntries(() => ({
          [key]: { status: "ok", path, requestId: "seed", startedAt: Date.now(), document: seedDocument, error: "" },
        }));
        shownKeyRef.current = key;
        setRoot(seedRoot);
        setCurrent(relative);
        setSelected(null);
        setPathDraft(path);
        setPathError("");
      }
    };
    window.addEventListener("coperceive-test-hpc-scan-seed", handleSeed);
    return () => window.removeEventListener("coperceive-test-hpc-scan-seed", handleSeed);
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, []);

  const shownKey = entryKey(root, current);
  const shownPath = joinBrowsePath(root, current);
  const entry = entries[shownKey] ?? null;
  const document = entry?.status === "ok" ? entry.document : null;
  const reading = entry?.status === "loading";
  // Rows are filtered by the path the reply itself names (its folder paths are relative to it).
  const listed = relativeBrowsePath(document);
  const crumbs = browseCrumbs(root, current);
  const rows = useMemo(
    () =>
      (document?.folders ?? [])
        .filter((folder) => isChild(listed, folder.path))
        .sort((left, right) => nameOf(left.path).localeCompare(nameOf(right.path))),
    [document, listed],
  );
  // What the folder on screen itself was recognised as (one check on the target).
  const shownFolder = document?.folders.find((row) => row.path === "." || row.path === listed) ?? null;
  const shownLabel = shownFolder ? recognisedOf(shownFolder) : null;
  // No folder is selected until the user picks one: selecting is what runs the check.
  const folder = rows.find((row) => row.path === selected) ?? null;
  const fullPath = (relative: string) => joinBrowsePath(root, relative);

  // "Reading <path>… N s" counts while the folder on screen is read.
  useEffect(() => {
    if (!reading) return;
    setNow(Date.now());
    const timer = window.setInterval(() => setNow(Date.now()), 1000);
    return () => window.clearInterval(timer);
  }, [reading, shownKey]);

  // What "Open dataset" would open: the usual detect, on the folder the user selected.
  useEffect(() => {
    setDetected(null);
    setDetectedFor(null);
    setCheckedFor(null);
    setDetectError("");
    if (!folder || !shouldDetectFolder(folder)) {
      setDetecting(false);
      return;
    }
    const target = fullPath(folder.path);
    let active = true;
    // The id of this row's detect while it runs on the cluster (sent, not yet
    // settled): only that one is cancelled when the user moves on.
    let running: string | null = null;
    setDetecting(true);
    const timer = window.setTimeout(() => {
      const requestId = newRequestId();
      running = requestId;
      datasetDetect(profile.id, target, requestId)
        .then((result) => {
          if (!active) return;
          setCheckedFor(target);
          if (result.status === "ok") {
            setDetected(result);
            setDetectedFor(target);
          } else if (result.status === "error") {
            setDetectError(result.reason || "The cluster refused the detection.");
          }
        })
        .catch((e: unknown) => {
          if (active) {
            setCheckedFor(target);
            setDetectError(errorText(e));
          }
        })
        .finally(() => {
          if (running === requestId) running = null;
          if (active) setDetecting(false);
        });
    }, detectDelayMs(folder));
    return () => {
      active = false;
      window.clearTimeout(timer);
      // Another row (or leaving the browser) stops this check on the login
      // node before the next one starts.
      if (running) void cancelClusterCommand(running).catch(() => undefined);
    };
    // fullPath depends on root, which the folder path is relative to.
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [profile.id, folder?.path, root]);

  const selectedPath = folder ? fullPath(folder.path) : null;
  // Only the selected folder's own completed check may open its dataset: not
  // another folder's leftover result, and not a check still running.
  const detectedIsCurrent = detected !== null && detectionIsCurrent(detectedFor, selectedPath);
  const checkState = folderCheckState({
    detectedIsCurrent,
    detecting,
    detectError,
    checkedFor,
    selectedPath,
  });

  const openDataset = () => {
    if (!detected || !detectedIsCurrent) return;
    if (onOpenDataset) onOpenDataset(detected);
    else window.dispatchEvent(new CustomEvent("coperceive-open-dataset", { detail: { profile, dataset: detected } }));
  };

  const goToTyped = () => {
    const resolved = resolveTypedPath(roots, root, pathDraft);
    if ("error" in resolved) {
      setPathError(resolved.error);
      return;
    }
    load(resolved.root, resolved.relative);
  };

  const columns: GridColumn<FolderInfo>[] = [
    {
      key: "folder",
      header: "Folder",
      min: 180,
      max: 360,
      render: (row) => (
        <span className="c-mono" style={{ color: "var(--text)" }}>
          {nameOf(row.path)}
        </span>
      ),
    },
    // A one-level listing does not count a child's contents: no number rather than a wrong one.
    {
      key: "folders",
      header: "Folders",
      min: 64,
      max: 64,
      align: "right",
      render: (row) => (folderCountsKnown(row) ? row.subfolder_count : ""),
    },
    {
      key: "files",
      header: "Files",
      min: 52,
      max: 52,
      align: "right",
      render: (row) => (folderCountsKnown(row) ? row.file_count : ""),
    },
    {
      key: "recognised",
      header: "Recognised as",
      min: 160,
      max: 320,
      render: (row) => {
        const label = recognisedOf(row);
        return label ? (
          <span style={{ display: "flex", alignItems: "center", gap: "6px" }}>
            <span className="c-dot" style={{ width: "6px", height: "6px", background: "#8e8e93" }} />
            {label}
          </span>
        ) : (
          <span style={{ color: "var(--text-subtle)" }}>—</span>
        );
      },
    },
    {
      key: "go",
      header: "",
      min: 24,
      max: 24,
      align: "right",
      render: (row) => (
        <button
          type="button"
          className="c-link"
          aria-label={`Open folder ${nameOf(row.path)}`}
          onClick={(event) => {
            event.stopPropagation();
            load(root, row.path);
          }}
        >
          ›
        </button>
      ),
    },
  ];

  const note = truncatedMessage(document);
  const skipped = skippedMessages(document);
  const failed = entry && (entry.status === "error" || entry.status === "cancelled") ? splitVersionHint(entry.error) : null;

  return (
    <PageLayout
      inspectorLabel="Selected folder"
      inspector={
        folder ? (
          <>
            <InspectorSection title="Selected folder">
              <div className="c-mono" style={{ fontSize: "14px", color: "var(--text)" }}>
                {nameOf(folder.path)}
              </div>
              <div className="c-mono" style={{ fontSize: "11.5px", color: "var(--text-subtle)", overflowWrap: "anywhere" }}>
                {fullPath(folder.path)}
              </div>
            </InspectorSection>
            <InspectorSection>
              {folderCountsKnown(folder) ? (
                <dl className="c-facts">
                  <div className="c-fact">
                    <dt>Folders</dt>
                    <dd>{folder.subfolder_count}</dd>
                  </div>
                  <div className="c-fact">
                    <dt>Files</dt>
                    <dd>{folder.file_count}</dd>
                  </div>
                </dl>
              ) : null}
              {recognisedOf(folder) ? (
                <div>
                  <div className="c-inspector-label">Recognised as</div>
                  <div style={{ color: detected ? "var(--ok)" : "var(--text)", marginTop: "2px" }}>{recognisedOf(folder)}</div>
                </div>
              ) : null}
              {checkState === "detected" && detected ? (
                <span style={{ fontSize: "12px" }}>
                  {[
                    detected.split ? `split ${detected.split}` : null,
                    `${detected.scene_count} scene${detected.scene_count === 1 ? "" : "s"}`,
                    detected.licence ? formatLicenceInfo(detected.licence).statusText : null,
                  ]
                    .filter(Boolean)
                    .join(" · ")}
                </span>
              ) : checkState === "checking" ? (
                <span style={{ fontSize: "12px", color: "var(--text-subtle)" }}>Checking what this folder holds…</span>
              ) : checkState === "error" ? (
                <span style={{ fontSize: "12px", color: "var(--danger)" }}>{detectError}</span>
              ) : checkState === "none" ? (
                <span style={{ fontSize: "12px", color: "var(--text-subtle)" }}>
                  No dataset coperceive recognises in this folder.
                </span>
              ) : null}
            </InspectorSection>
            <InspectorSection>
              <button type="button" className="c-primary-wide is-blue" onClick={openDataset} disabled={!detectedIsCurrent}>
                Open dataset
              </button>
              <button type="button" className="c-secondary" onClick={() => load(root, folder.path)}>
                Open folder
              </button>
            </InspectorSection>
          </>
        ) : null
      }
    >
      <section aria-label={`Browse data folders on ${profile.profile.name}`} style={{ display: "contents" }}>
        {header}
        {roots.length === 0 ? (
          <p className="c-page-note" style={{ color: "#d29922" }}>
            This server has no data folder yet. Add a data folder in its settings, then browse again.
          </p>
        ) : (
          <>
            <PageToolbar>
              {roots.length > 1 ? (
                <select
                  aria-label="Data folder"
                  value={root}
                  onChange={(event) => load(event.target.value, "")}
                  className="c-select"
                >
                  {roots.map((candidate) => (
                    <option key={candidate} value={candidate}>
                      {candidate}
                    </option>
                  ))}
                </select>
              ) : null}
              {/* Type or paste a full path; it stays editable while a folder is read. */}
              <form
                aria-label="Go to a folder"
                style={{ display: "flex", gap: "6px", flex: "1 1 320px", minWidth: 0 }}
                onSubmit={(event) => {
                  event.preventDefault();
                  goToTyped();
                }}
              >
                <input
                  type="text"
                  aria-label="Folder to open"
                  className="c-path-input"
                  value={pathDraft}
                  spellCheck={false}
                  autoComplete="off"
                  onChange={(event) => {
                    setPathDraft(event.target.value);
                    setPathError("");
                  }}
                />
                <button type="submit" className="c-secondary">
                  Go
                </button>
              </form>
              <span className="c-toolbar-end">
                {reading && entry ? (
                  <span role="status" style={{ display: "inline-flex", alignItems: "center", gap: "8px" }}>
                    {readingLabel(shownPath, now - entry.startedAt)}
                    <button type="button" className="c-secondary" onClick={() => cancelEntry(shownKey, true)}>
                      Cancel
                    </button>
                  </span>
                ) : document ? (
                  [
                    `${rows.length} folder${rows.length === 1 ? "" : "s"}`,
                    shownLabel,
                    `read in ${Math.round(document.elapsed_ms)} ms`,
                    "read-only",
                  ]
                    .filter(Boolean)
                    .join(" · ")
                ) : (
                  ""
                )}
              </span>
            </PageToolbar>
            <PageToolbar>
              <nav aria-label="Folder path" className="c-crumbs">
                {crumbs.map((crumb, index) => (
                  <span key={`${crumb.path}-${index}`}>
                    {index > 0 ? <span className="c-crumb-sep">/</span> : null}
                    {index === crumbs.length - 1 ? (
                      <strong>{crumb.label}</strong>
                    ) : (
                      <button type="button" className="c-link c-mono" onClick={() => load(root, crumb.path)}>
                        {crumb.label}
                      </button>
                    )}
                  </span>
                ))}
              </nav>
            </PageToolbar>
            {pathError ? (
              <p role="alert" className="c-page-note" style={{ color: "var(--danger)" }}>
                {pathError}
              </p>
            ) : null}
            {failed ? (
              <div role="alert" className="c-page-note" style={{ display: "flex", flexDirection: "column", gap: "6px" }}>
                <span style={{ color: "var(--danger)", whiteSpace: "pre-wrap" }}>
                  {failed.error || "Something went wrong. Try again."}
                </span>
                {failed.hint ? <span style={{ color: "#d29922", whiteSpace: "pre-wrap" }}>{failed.hint}</span> : null}
                <span style={{ display: "flex", gap: "8px" }}>
                  <button type="button" className="c-secondary" onClick={() => load(root, current, true)}>
                    Retry
                  </button>
                  {current ? (
                    <button type="button" className="c-secondary" onClick={() => load(root, parentBrowsePath(current))}>
                      Up
                    </button>
                  ) : null}
                </span>
              </div>
            ) : null}
            {document ? (
              <GridTable
                label="Folders"
                columns={columns}
                rows={rows}
                rowKey={(row) => row.path}
                selectedKey={selected}
                onSelect={(row) => setSelected(row.path)}
                onActivate={(row) => load(root, row.path)}
                rowHeight={32}
                empty="No folders here."
              />
            ) : null}
            {note ? (
              <p className="c-page-note" style={{ display: "flex", alignItems: "center", gap: "8px", flexWrap: "wrap" }}>
                <span>{note}</span>
                {/* A cut-short listing is not final: read the folder again, past the cache. */}
                <button type="button" className="c-secondary" onClick={() => load(root, current, true)}>
                  Retry
                </button>
              </p>
            ) : null}
            {skipped.length ? (
              <ul aria-label="Skipped entries" className="c-page-note" style={{ margin: 0 }}>
                {skipped.map((line) => (
                  <li key={line}>{line}</li>
                ))}
              </ul>
            ) : null}
          </>
        )}
      </section>
    </PageLayout>
  );
}
