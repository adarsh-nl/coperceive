// SPDX-License-Identifier: Apache-2.0
/**
 * Remote HPC workspace: add a server, test the connection, review what was
 * detected, and override anything. Sign-in uses the user's own ssh-agent and
 * ~/.ssh/config; there is no password or key field anywhere.
 */
import { useEffect, useRef, useState } from "react";
import { usePageHeader } from "./components/Page";
import PanelState from "./PanelState";
import { PANEL_DEFINITIONS } from "./panelStates";
import {
  deleteServerProfile,
  listServerProfiles,
  listSshConfigHosts,
  readSshHostSettings,
  saveServerProfile,
  testServerConnection,
} from "./local";
import HpcBrowse from "./HpcBrowse";
import { ClusterVersionBanner } from "./hpc/DatasetView";
import { clusterCoperceiveStatus } from "./clusterDatasets";
import { ImportPanel, SharePanel } from "./LabShare";
import {
  applyDiscovery,
  cardVersionStatus,
  connectionWords,
  emptyEntry,
  environmentLabel,
  formatBytes,
  groupPartitions,
  gpuTypesFor,
  missingExplanations,
  partitionNames,
  rememberVersionStatus,
  reportSummary,
  validateConnectionShape,
  validateDraft,
  type ClusterVersionStatus,
  type DetectionReport,
  type EnvironmentKind,
  type SchedulerKind,
  type ServerEntry,
  splitFolderList,
  updateServer,
} from "./hpc";
import { errorText } from "./errors";

const input = {
  width: "100%",
  boxSizing: "border-box" as const,
  padding: "5px 9px",
  fontSize: "12.5px",
  borderRadius: "6px",
  border: "1px solid var(--line-elevated, rgba(255, 255, 255, 0.14))",
  backgroundColor: "var(--sunken)",
  color: "var(--text)",
};

const labelStyle = {
  display: "block",
  fontSize: "11px",
  fontWeight: 500,
  color: "var(--text-subtle)",
  marginBottom: "4px",
} as const;

const field = { marginBottom: "10px" } as const;

const primaryButton = {
  padding: "6px 14px",
  borderRadius: "6px",
  border: "none",
  backgroundColor: "var(--primary, #1f6feb)",
  color: "#fff",
  fontSize: "13px",
  fontWeight: 500,
  cursor: "pointer",
} as const;

const secondaryButton = {
  padding: "4px 10px",
  borderRadius: "5px",
  border: "1px solid var(--line-elevated, rgba(255, 255, 255, 0.14))",
  backgroundColor: "transparent",
  color: "var(--text)",
  fontSize: "12px",
  fontWeight: 500,
  cursor: "pointer",
  whiteSpace: "nowrap" as const,
} as const;

function CheckRow({
  ok,
  notChecked,
  label,
  detail,
  hint,
}: {
  ok: boolean;
  notChecked?: boolean;
  label: string;
  detail: string;
  hint?: string | null;
}) {
  const passed = ok && !notChecked;
  return (
    <div style={{ display: "flex", gap: "8px", padding: "4px 0", fontSize: "12px" }}>
      <span aria-hidden style={{ color: passed ? "var(--ok)" : "var(--vehicle)", flex: "0 0 auto" }}>
        {passed ? "✓" : "!"}
      </span>
      <div>
        <span style={{ color: ok ? "var(--text)" : "var(--vehicle)", fontWeight: 500 }}>{label}</span>
        <span style={{ color: "var(--text-tertiary)" }}>
          {notChecked ? " (not checked)" : ""} — {detail}
        </span>
        {!passed && hint ? (
          <div style={{ color: "var(--text-subtle)", marginTop: "2px" }}>{hint}</div>
        ) : null}
      </div>
    </div>
  );
}

export default function HpcServers() {
  const [profiles, setProfiles] = useState<ServerEntry[]>([]);
  const [hosts, setHosts] = useState<string[]>([]);
  const [draft, setDraft] = useState<ServerEntry | null>(null);
  const [report, setReport] = useState<DetectionReport | null>(null);
  const [cardReports, setCardReports] = useState<Record<string, DetectionReport>>({});
  // The cluster's coperceive per server, from the status command or the last Test.
  const [versionStatuses, setVersionStatuses] = useState<Record<string, ClusterVersionStatus | null>>({});
  const [busy, setBusy] = useState<"test" | "save" | "card" | null>(null);
  const [loading, setLoading] = useState(true);
  const [loadError, setLoadError] = useState<string | null>(null);
  const [error, setError] = useState("");
  const [note, setNote] = useState("");
  const [selectedServerId, setSelectedServerId] = useState<string | null>(null);
  const [openMenuId, setOpenMenuId] = useState<string | null>(null);
  const [shareEntry, setShareEntry] = useState<ServerEntry | null>(null);
  const [importing, setImporting] = useState(false);
  const formErrorRef = useRef<HTMLDivElement | null>(null);

  useEffect(() => {
    if (!openMenuId) return;
    const handleClick = () => setOpenMenuId(null);
    window.addEventListener("click", handleClick);
    return () => window.removeEventListener("click", handleClick);
  }, [openMenuId]);

  const updateProfilesList = (next: ServerEntry[]) => {
    setProfiles(next);
    window.dispatchEvent(
      new CustomEvent("coperceive-hpc-profiles-updated", { detail: { profiles: next } }),
    );
  };

  const refreshServers = async () => {
    setLoading(true);
    setLoadError(null);
    try {
      const [loadedProfiles, loadedHosts] = await Promise.all([
        listServerProfiles(),
        listSshConfigHosts(),
      ]);
      updateProfilesList(loadedProfiles);
      setHosts(loadedHosts);
    } catch (e) {
      setLoadError(errorText(e));
    } finally {
      setLoading(false);
    }
  };

  useEffect(() => {
    void refreshServers();
  }, []);

  useEffect(() => {
    const handleSeed = (event: Event) => {
      const custom = event as CustomEvent<{ profiles?: ServerEntry[]; hosts?: string[] }>;
      if (custom.detail?.profiles !== undefined) {
        updateProfilesList(custom.detail.profiles);
        setLoading(false);
        setLoadError(null);
      }
      if (custom.detail?.hosts) {
        setHosts(custom.detail.hosts);
      }
    };
    const handleAddServer = () => {
      setDraft(emptyEntry());
      setReport(null);
      setError("");
      setNote("");
    };
    const handleBrowseServer = (event: Event) => {
      const custom = event as CustomEvent<{ profile?: ServerEntry }>;
      if (custom.detail?.profile) {
        setSelectedServerId(custom.detail.profile.id);
        setDraft(null);
      }
    };
    window.addEventListener("coperceive-test-hpc-servers-seed", handleSeed);
    window.addEventListener("coperceive-hpc-add-server", handleAddServer);
    window.addEventListener("coperceive-hpc-browse-server", handleBrowseServer);
    return () => {
      window.removeEventListener("coperceive-test-hpc-servers-seed", handleSeed);
      window.removeEventListener("coperceive-hpc-add-server", handleAddServer);
      window.removeEventListener("coperceive-hpc-browse-server", handleBrowseServer);
    };
  }, []);

  const updateProfile = (patch: Partial<ServerEntry["profile"]>) => {
    setDraft((current) =>
      current ? { ...current, profile: { ...current.profile, ...patch } } : current,
    );
  };

  const updateDefaults = (patch: Partial<ServerEntry["profile"]["defaults"]>) => {
    setDraft((current) =>
      current
        ? {
            ...current,
            profile: {
              ...current.profile,
              defaults: { ...current.profile.defaults, ...patch },
            },
          }
        : current,
    );
  };

  const updateEnvironment = (patch: Partial<ServerEntry["profile"]["environment"]>) => {
    setDraft((current) =>
      current
        ? {
            ...current,
            profile: {
              ...current.profile,
              environment: { ...current.profile.environment, ...patch },
            },
          }
        : current,
    );
  };

  const startAdd = () => {
    setDraft(emptyEntry());
    setReport(null);
    setError("");
    setNote("");
  };

  const chooseAlias = async (alias: string) => {
    if (!draft) return;
    if (!alias) {
      updateProfile({ ssh_alias: null });
      return;
    }
    updateProfile({ ssh_alias: alias, name: draft.profile.name || alias });
    const settings = await readSshHostSettings(alias);
    if (settings) {
      setDraft((current) =>
        current
          ? {
              ...current,
              ssh: settings,
              profile: {
                ...current.profile,
                name: current.profile.name || settings.hostname || alias,
                ssh_alias: alias,
              },
            }
          : current,
      );
    }
  };

  const runTest = async (entry: ServerEntry, forCard: boolean) => {
    const validation = validateConnectionShape(entry);
    if (validation.length > 0) {
      setError(validation.join(" "));
      return;
    }
    setError("");
    setNote("");
    setBusy(forCard ? "card" : "test");
    try {
      const result = await testServerConnection(entry);
      setReport(result);
      // Test always reads the version again; it replaces what the card showed.
      if (result.cluster_version !== undefined) {
        const tested = result.cluster_version;
        setVersionStatuses((current) => ({ ...current, [entry.id]: tested }));
      }
      if (forCard) {
        setCardReports((current) => ({ ...current, [entry.id]: result }));
      }
    } catch (e) {
      setError(errorText(e));
    } finally {
      setBusy(null);
    }
  };

  const applyDetected = () => {
    if (!draft || !report) return;
    setDraft(applyDiscovery(draft, report));
    setNote(
      "Detected settings were applied where you had not chosen a value. You can change anything below.",
    );
  };

  const save = async () => {
    if (!draft) return;
    const validation = validateDraft(draft);
    if (validation.length > 0) {
      setError(validation.join(" "));
      setNote("");
      requestAnimationFrame(() => formErrorRef.current?.scrollIntoView({ block: "center" }));
      return;
    }
    setError("");
    setNote("");
    setBusy("save");
    try {
      const saved = await saveServerProfile(draft);
      updateProfilesList(await listServerProfiles());
      setDraft(saved);
      setNote(`Saved “${saved.profile.name}”.`);
    } catch (e) {
      setError(errorText(e));
      setNote("");
      requestAnimationFrame(() => formErrorRef.current?.scrollIntoView({ block: "center" }));
    } finally {
      setBusy(null);
    }
  };

  const remove = async (entry: ServerEntry) => {
    if (
      !window.confirm(
        `Remove the server “${entry.profile.name}”? Saved data folders are not touched.`,
      )
    ) {
      return;
    }
    try {
      await deleteServerProfile(entry.id);
      updateProfilesList(await listServerProfiles());
      if (draft?.id === entry.id) setDraft(null);
    } catch (e) {
      setError(errorText(e));
    }
  };

  const closeEditor = () => {
    setDraft(null);
    setReport(null);
    setError("");
    setNote("");
  };

  const discoveredPartitions = draft?.discovered?.partitions ?? [];
  const partitionChoices = [
    ...new Set([
      ...partitionNames(draft ?? emptyEntry()),
      ...discoveredPartitions.map((p) => p.name),
    ]),
  ];
  const gpuChoices = gpuTypesFor(draft ?? emptyEntry(), draft?.profile.defaults.partition ?? null);
  const selectedGpu = (() => {
    const gres = draft?.profile.defaults.gres ?? "";
    if (!gres.startsWith("gpu")) return "";
    const parts = gres.split(":");
    if (parts.length >= 2 && !/^\d+$/.test(parts[1])) return parts[1];
    return "gpu";
  })();

  usePageHeader("servers", {
    meta: "SSH via ssh-agent and ~/.ssh/config · never asks for a password or key",
    actions: (
      <div style={{ display: "flex", gap: "0.4rem" }}>
        <button
          type="button"
          className="c-header-action"
          onClick={() => {
            setImporting(true);
            setShareEntry(null);
            setError("");
          }}
        >
          Import lab profile
        </button>
        {/* The "+" is drawn by CSS: e2e_mac.sh (Step 5h) finds this button by its exact text. */}
        <button type="button" className="c-header-action has-plus" onClick={startAdd}>
          Add server
        </button>
      </div>
    ),
  });
  const selectedServer = profiles.find((entry) => entry.id === selectedServerId) ?? profiles[0] ?? null;
  const cardReport = selectedServer ? cardReports[selectedServer.id] : undefined;
  const partitionsKnown = cardReport?.partitions?.length ?? selectedServer?.discovered?.partitions?.length ?? 0;
  const selectedId = selectedServer?.id ?? null;
  // Read once per server for the session (the app caches it); never waited on.
  // A Test that answered first stored a fresher status: this reply keeps it.
  useEffect(() => {
    if (!selectedId) return;
    let active = true;
    clusterCoperceiveStatus(selectedId, false).then(
      (status) => {
        if (active) setVersionStatuses((current) => rememberVersionStatus(current, selectedId, status));
      },
      () => undefined,
    );
    return () => {
      active = false;
    };
  }, [selectedId]);
  // The freshest status wins: a Test from the editor updates it, not the card report.
  const cardVersion = cardVersionStatus(versionStatuses, selectedId, cardReport);

  const serverRow = selectedServer ? (
    <section className="c-server-row" aria-label={`Server ${selectedServer.profile.name}`}>
      <div className="c-server-cell">
        <span className="c-inspector-label">Server</span>
        {profiles.length > 1 ? (
          <select
            aria-label="Server"
            className="c-select"
            value={selectedServer.id}
            onChange={(event) => setSelectedServerId(event.target.value)}
          >
            {profiles.map((entry) => (
              <option key={entry.id} value={entry.id}>
                {entry.profile.name}
              </option>
            ))}
          </select>
        ) : (
          <span style={{ display: "flex", alignItems: "center", gap: "8px", fontWeight: 600, color: "var(--text)" }}>
            <span className="c-dot" style={{ background: "#3fb950" }} />
            {selectedServer.profile.name}
          </span>
        )}
      </div>
      <div className="c-server-cell" style={{ minWidth: 0 }}>
        <span className="c-inspector-label">Host · scheduler</span>
        <span className="c-ellipsis" style={{ fontSize: "12px", color: "var(--text-secondary)" }}>
          <span className="c-mono">
            {selectedServer.ssh?.hostname || selectedServer.profile.host || selectedServer.profile.ssh_alias || "—"}
          </span>
          {" · "}
          {selectedServer.profile.scheduler === "slurm"
            ? `Slurm${selectedServer.profile.defaults?.partition ? ` · ${selectedServer.profile.defaults.partition}` : ""}`
            : "Files only"}
        </span>
      </div>
      {partitionsKnown > 0 || cardReport ? (
        <div className="c-server-cell">
          <span className="c-inspector-label">Last check</span>
          <span style={{ fontSize: "12px", color: "var(--text-secondary)" }}>
            {cardReport ? "This session" : "Saved"}
            {partitionsKnown > 0 ? ` · ${partitionsKnown} partitions` : ""}
          </span>
        </div>
      ) : null}
      <div className="c-server-actions">
        <button
          type="button"
          className="c-secondary"
          disabled={busy !== null}
          onClick={() => void runTest(selectedServer, true)}
          aria-label={`Test connection to ${selectedServer.profile.name}`}
        >
          {busy === "card" ? "Testing…" : "Test"}
        </button>
        <button
          type="button"
          className="c-secondary"
          onClick={() => {
            setDraft(selectedServer);
            setReport(cardReports[selectedServer.id] ?? null);
            setError("");
            setNote("");
          }}
        >
          Edit
        </button>
        <button
          type="button"
          className="c-secondary"
          disabled={busy !== null}
          onClick={() => {
            setShareEntry(selectedServer);
            setImporting(false);
            setError("");
          }}
        >
          Share with your lab…
        </button>
        <div style={{ position: "relative" }}>
          <button
            type="button"
            className="c-secondary"
            aria-label={`More actions for ${selectedServer.profile.name}`}
            aria-haspopup="menu"
            aria-expanded={openMenuId === selectedServer.id}
            onClick={(event) => {
              event.stopPropagation();
              setOpenMenuId(openMenuId === selectedServer.id ? null : selectedServer.id);
            }}
          >
            ⋯
          </button>
          {openMenuId === selectedServer.id ? (
            <div role="menu" className="c-menu" onClick={(event) => event.stopPropagation()}>
              <button
                type="button"
                role="menuitem"
                className="c-menu-item is-danger"
                onClick={() => {
                  setOpenMenuId(null);
                  void remove(selectedServer);
                }}
              >
                Remove server…
              </button>
            </div>
          ) : null}
        </div>
      </div>
      {cardReport ? (
        <div className="c-server-report" role="status">
          {connectionWords(cardReport)}
        </div>
      ) : null}
      <ClusterVersionBanner
        key={selectedServer.id}
        status={cardVersion}
        style={{ flexBasis: "100%", margin: 0 }}
        server={updateServer(selectedServer)}
        onUpdated={(status) => setVersionStatuses((current) => ({ ...current, [selectedServer.id]: status }))}
      />
    </section>
  ) : null;

  return (
    <div style={{ display: "flex", flexDirection: "column", minHeight: "calc(100vh - 52px)", fontSize: "13px" }}>
      {error && !draft ? (
        <div role="alert" className="c-banner is-danger">
          {error}
        </div>
      ) : null}
      {note ? (
        <div role="status" className="c-banner">
          {note}
        </div>
      ) : null}

      {loading && !draft ? (
        <div style={{ padding: "24px" }}>
          <PanelState
            kind="loading"
            title={PANEL_DEFINITIONS.hpc_workspace.loading.title}
            description={PANEL_DEFINITIONS.hpc_workspace.loading.description}
          />
        </div>
      ) : null}

      {!loading && loadError && !draft ? (
        <div style={{ padding: "24px" }}>
          <PanelState
            kind="error"
            title={PANEL_DEFINITIONS.hpc_workspace.error.title}
            description={PANEL_DEFINITIONS.hpc_workspace.error.description}
            actionLabel={PANEL_DEFINITIONS.hpc_workspace.error.actionLabel}
            onAction={() => void refreshServers()}
          />
        </div>
      ) : null}

      {!loading && !loadError && profiles.length === 0 && !draft ? (
        <div style={{ padding: "24px" }}>
          <PanelState
            kind="empty"
            title={PANEL_DEFINITIONS.hpc_workspace.empty.title}
            description={PANEL_DEFINITIONS.hpc_workspace.empty.description}
            actionLabel={PANEL_DEFINITIONS.hpc_workspace.empty.actionLabel}
            onAction={startAdd}
          />
        </div>
      ) : null}

      {selectedServer && !draft ? <HpcBrowse profile={selectedServer} header={serverRow} /> : null}

      {shareEntry ? (
        <div style={{ margin: "16px 24px" }}>
          <SharePanel
            entry={shareEntry}
            onClose={() => setShareEntry(null)}
            onSaved={(message) => {
              setNote(message);
              setShareEntry(null);
            }}
          />
        </div>
      ) : null}

      {importing ? (
        <div style={{ margin: "16px 24px" }}>
          <ImportPanel
            onClose={() => setImporting(false)}
            onSaved={(message) => {
              setNote(message);
              setImporting(false);
              void refreshServers();
            }}
          />
        </div>
      ) : null}

      {/* Compact Inline Server Editor */}
      {draft ? (
        <div
          style={{
            margin: "16px 24px 32px",
            backgroundColor: "var(--panel)",
            border: "1px solid var(--line, rgba(255, 255, 255, 0.08))",
            borderRadius: "8px",
            padding: "16px 20px",
          }}
        >
          <div
            style={{
              display: "flex",
              justifyContent: "space-between",
              alignItems: "center",
              marginBottom: "14px",
              paddingBottom: "10px",
              borderBottom: "1px solid var(--line-subtle)",
            }}
          >
            <h3 style={{ margin: 0, fontSize: "14px", fontWeight: 600, color: "var(--text)" }}>
              {draft.id ? "Edit server" : "Add a server"}
            </h3>
            <button type="button" style={secondaryButton} onClick={closeEditor}>
              Close
            </button>
          </div>

          <div style={{ display: "grid", gridTemplateColumns: "1fr 1fr", gap: "10px" }}>
            <div style={field}>
              <label style={labelStyle} htmlFor="hpc-name">
                Server name
              </label>
              <input
                id="hpc-name"
                autoCapitalize="off"
                autoCorrect="off"
                spellCheck={false}
                autoComplete="off"
                style={input}
                value={draft.profile.name}
                placeholder="My cluster"
                onChange={(event) => updateProfile({ name: event.target.value })}
              />
            </div>

            <div style={field}>
              <label style={labelStyle} htmlFor="hpc-alias">
                Host from ~/.ssh/config
              </label>
              <select
                id="hpc-alias"
                style={input}
                value={draft.profile.ssh_alias ?? ""}
                onChange={(event) => void chooseAlias(event.target.value)}
              >
                <option value="">Type a host manually instead</option>
                {hosts.map((host) => (
                  <option key={host} value={host}>
                    {host}
                  </option>
                ))}
              </select>
              {draft.ssh &&
              (draft.ssh.hostname ||
                draft.ssh.alias ||
                draft.ssh.user ||
                draft.ssh.port ||
                draft.ssh.proxy_jump) ? (
                <p style={{ color: "var(--text-subtle)", fontSize: "11.5px", margin: "4px 0 0" }}>
                  Read from your SSH config: {draft.ssh.hostname ?? draft.ssh.alias}
                  {draft.ssh.user ? ` as ${draft.ssh.user}` : ""}
                  {draft.ssh.port ? ` on port ${draft.ssh.port}` : ""}
                  {draft.ssh.proxy_jump ? ` through ${draft.ssh.proxy_jump}` : ""}.
                </p>
              ) : null}
            </div>
          </div>

          {!draft.profile.ssh_alias ? (
            <div style={{ display: "flex", gap: "10px" }}>
              <div style={{ ...field, flex: 2 }}>
                <label style={labelStyle} htmlFor="hpc-host">
                  Host name
                </label>
                <input
                  id="hpc-host"
                  autoCapitalize="off"
                  autoCorrect="off"
                  spellCheck={false}
                  autoComplete="off"
                  style={input}
                  value={draft.profile.host ?? ""}
                  placeholder="cluster.example.org"
                  onChange={(event) => updateProfile({ host: event.target.value || null })}
                />
              </div>
              <div style={{ ...field, flex: 1 }}>
                <label style={labelStyle} htmlFor="hpc-user">
                  User name (optional)
                </label>
                <input
                  id="hpc-user"
                  autoCapitalize="off"
                  autoCorrect="off"
                  spellCheck={false}
                  autoComplete="off"
                  style={input}
                  value={draft.profile.user ?? ""}
                  placeholder="your account"
                  onChange={(event) => updateProfile({ user: event.target.value || null })}
                />
              </div>
            </div>
          ) : null}

          <div style={{ display: "flex", gap: "10px" }}>
            <div style={{ ...field, flex: 1 }}>
              <label style={labelStyle} htmlFor="hpc-data-root">
                Data folder on the cluster
              </label>
              <input
                id="hpc-data-root"
                autoCapitalize="off"
                autoCorrect="off"
                spellCheck={false}
                autoComplete="off"
                style={input}
                value={draft.profile.data_roots[0] ?? ""}
                placeholder="/path/your/account/owns"
                onChange={(event) =>
                  updateProfile({ data_roots: event.target.value ? [event.target.value] : [] })
                }
              />
            </div>
            <div style={{ ...field, flex: 1 }}>
              <label style={labelStyle} htmlFor="hpc-scratch">
                Per-user scratch folder
              </label>
              <input
                id="hpc-scratch"
                autoCapitalize="off"
                autoCorrect="off"
                spellCheck={false}
                autoComplete="off"
                style={input}
                value={draft.profile.scratch_template}
                placeholder="your cluster's scratch path, for example /scratch/$USER"
                onChange={(event) => updateProfile({ scratch_template: event.target.value })}
              />
              {!draft.profile.scratch_template.trim() ? (
                <p style={{ color: "var(--text-subtle)", fontSize: "11px", margin: "4px 0 0" }}>
                  This is a hint, not a saved value. Enter the per-user scratch folder your cluster gives you.
                </p>
              ) : null}
            </div>
          </div>

          <div style={{ display: "flex", gap: "10px" }}>
            <div style={{ ...field, flex: 1 }}>
              <label style={labelStyle} htmlFor="hpc-results-root">
                Shared results folder
              </label>
              <input
                id="hpc-results-root"
                autoCapitalize="off"
                autoCorrect="off"
                spellCheck={false}
                autoComplete="off"
                style={input}
                value={draft.profile.results_root}
                placeholder="/path/your/account/can/write (not scratch)"
                onChange={(event) => updateProfile({ results_root: event.target.value })}
              />
              <p style={{ color: "var(--text-subtle)", fontSize: "11px", margin: "4px 0 0" }}>
                Run outputs and predictions are written here, on shared storage the login node can read. Coperceive never puts outputs in scratch.
              </p>
            </div>
            <div style={{ ...field, flex: 1 }}>
              <label style={labelStyle} htmlFor="hpc-code-roots">
                Pipeline code folders (optional, comma separated)
              </label>
              <input
                id="hpc-code-roots"
                autoCapitalize="off"
                autoCorrect="off"
                spellCheck={false}
                autoComplete="off"
                style={input}
                value={draft.profile.code_roots.join(", ")}
                placeholder="/project/you/code, /project/you/tools"
                onChange={(event) =>
                  updateProfile({ code_roots: splitFolderList(event.target.value) })
                }
              />
            </div>
          </div>

          <div style={{ borderTop: "1px solid var(--line-subtle)", margin: "6px 0 10px" }} />

          <div style={{ display: "flex", gap: "10px" }}>
            <div style={{ ...field, flex: 1 }}>
              <label style={labelStyle} htmlFor="hpc-scheduler">
                Scheduler
              </label>
              <select
                id="hpc-scheduler"
                style={input}
                value={draft.profile.scheduler}
                onChange={(event) =>
                  updateProfile({ scheduler: event.target.value as SchedulerKind })
                }
              >
                <option value="slurm">Slurm</option>
                <option value="none">No scheduler (files only)</option>
              </select>
            </div>
            <div style={{ ...field, flex: 1 }}>
              <label style={labelStyle} htmlFor="hpc-partition">
                Partition
              </label>
              <input
                id="hpc-partition"
                autoCapitalize="off"
                autoCorrect="off"
                spellCheck={false}
                autoComplete="off"
                list="hpc-partition-choices"
                style={input}
                disabled={draft.profile.scheduler !== "slurm"}
                value={draft.profile.defaults.partition ?? ""}
                placeholder="choose or type a partition"
                onChange={(event) => updateDefaults({ partition: event.target.value || null })}
              />
              <datalist id="hpc-partition-choices">
                {partitionChoices.map((name) => (
                  <option key={name} value={name} />
                ))}
              </datalist>
            </div>
            <div style={{ ...field, flex: 1 }}>
              <label style={labelStyle} htmlFor="hpc-gpu">
                GPU type
              </label>
              <select
                id="hpc-gpu"
                style={input}
                value={selectedGpu}
                disabled={gpuChoices.length === 0}
                onChange={(event) => {
                  const type = event.target.value;
                  updateDefaults({
                    gres: type ? (type === "gpu" ? "gpu:1" : `gpu:${type}:1`) : null,
                  });
                }}
              >
                <option value="">{gpuChoices.length === 0 ? "no GPUs detected" : "no GPU"}</option>
                {gpuChoices.map((type) => (
                  <option key={type} value={type}>
                    {type}
                  </option>
                ))}
              </select>
            </div>
          </div>

          <div style={{ display: "flex", gap: "10px" }}>
            <div style={{ ...field, flex: 1 }}>
              <label style={labelStyle} htmlFor="hpc-time">
                Walltime
              </label>
              <input
                id="hpc-time"
                autoCapitalize="off"
                autoCorrect="off"
                spellCheck={false}
                autoComplete="off"
                style={input}
                value={draft.profile.defaults.time_limit ?? ""}
                placeholder="from the cluster, e.g. 2-00:00:00"
                onChange={(event) => updateDefaults({ time_limit: event.target.value || null })}
              />
              {!draft.profile.defaults.time_limit ? (
                <p style={{ color: "var(--text-subtle)", fontSize: "11px", margin: "4px 0 0" }}>
                  Leave empty for the partition default. Use HH:MM:SS or D-HH:MM:SS; discovery does not copy “infinite”.
                </p>
              ) : null}
            </div>
            <div style={{ ...field, flex: 1 }}>
              <label style={labelStyle} htmlFor="hpc-cpus">
                CPUs per task
              </label>
              <input
                id="hpc-cpus"
                type="number"
                min={1}
                autoCapitalize="off"
                autoCorrect="off"
                spellCheck={false}
                autoComplete="off"
                style={input}
                value={draft.profile.defaults.cpus_per_task ?? ""}
                placeholder="from the profile"
                onChange={(event) =>
                  updateDefaults({
                    cpus_per_task: event.target.value ? Number(event.target.value) : null,
                  })
                }
              />
            </div>
            <div style={{ ...field, flex: 1 }}>
              <label style={labelStyle} htmlFor="hpc-mem">
                Memory
              </label>
              <input
                id="hpc-mem"
                autoCapitalize="off"
                autoCorrect="off"
                spellCheck={false}
                autoComplete="off"
                style={input}
                value={draft.profile.defaults.memory ?? ""}
                placeholder="e.g. 16G"
                onChange={(event) => updateDefaults({ memory: event.target.value || null })}
              />
            </div>
          </div>

          <div style={{ display: "flex", gap: "10px" }}>
            <div style={{ ...field, flex: 1 }}>
              <label style={labelStyle} htmlFor="hpc-env-kind">
                Environment on compute nodes
              </label>
              <select
                id="hpc-env-kind"
                style={input}
                value={draft.profile.environment.kind}
                onChange={(event) =>
                  updateEnvironment({ kind: event.target.value as EnvironmentKind })
                }
              >
                {(["none", "modules", "conda", "venv", "container"] as EnvironmentKind[]).map(
                  (kind) => (
                    <option key={kind} value={kind}>
                      {environmentLabel(kind)}
                    </option>
                  ),
                )}
              </select>
            </div>
            <div style={{ ...field, flex: 2 }}>
              <label style={labelStyle} htmlFor="hpc-interpreter">
                Python interpreter
              </label>
              <input
                id="hpc-interpreter"
                autoCapitalize="off"
                autoCorrect="off"
                spellCheck={false}
                autoComplete="off"
                style={input}
                value={draft.profile.environment.interpreter ?? ""}
                placeholder="/path/to/python"
                onChange={(event) => updateEnvironment({ interpreter: event.target.value || null })}
              />
              <p style={{ color: "var(--text-subtle)", fontSize: "11px", margin: "4px 0 0" }}>
                Runs:{" "}
                {draft.profile.environment.coperceive_command.length > 0
                  ? draft.profile.environment.coperceive_command.join(" ")
                  : "(no coperceive command yet)"}
              </p>
            </div>
          </div>

          {draft.profile.environment.kind === "modules" ? (
            <div style={field}>
              <label style={labelStyle} htmlFor="hpc-modules">
                Modules to load (comma separated)
              </label>
              <input
                id="hpc-modules"
                autoCapitalize="off"
                autoCorrect="off"
                spellCheck={false}
                autoComplete="off"
                style={input}
                value={draft.profile.environment.modules.join(", ")}
                placeholder="python/3.12"
                onChange={(event) =>
                  updateEnvironment({
                    modules: event.target.value
                      .split(",")
                      .map((module) => module.trim())
                      .filter(Boolean),
                  })
                }
              />
            </div>
          ) : null}

          {draft.profile.environment.kind === "container" ? (
            <div style={field}>
              <label style={labelStyle} htmlFor="hpc-image">
                Container image
              </label>
              <input
                id="hpc-image"
                autoCapitalize="off"
                autoCorrect="off"
                spellCheck={false}
                autoComplete="off"
                style={input}
                value={draft.profile.environment.container_image ?? ""}
                placeholder="/path/to/coperceive.sif"
                onChange={(event) =>
                  updateEnvironment({ container_image: event.target.value || null })
                }
              />
            </div>
          ) : null}

          <div style={field}>
            <label style={labelStyle} htmlFor="hpc-wheelhouse">
              Pre-downloaded wheels folder (optional)
            </label>
            <input
              id="hpc-wheelhouse"
              autoCapitalize="off"
              autoCorrect="off"
              spellCheck={false}
              autoComplete="off"
              style={input}
              value={draft.profile.environment.wheelhouse ?? ""}
              placeholder="/path/to/wheelhouse"
              onChange={(event) => updateEnvironment({ wheelhouse: event.target.value || null })}
            />
          </div>

          <label
            style={{
              display: "flex",
              gap: "8px",
              alignItems: "center",
              fontSize: "12.5px",
              color: "var(--text-secondary)",
              marginBottom: "12px",
            }}
          >
            <input
              type="checkbox"
              checked={draft.profile.environment.compute_has_internet}
              onChange={(event) =>
                updateEnvironment({ compute_has_internet: event.target.checked })
              }
            />
            Compute nodes on this server can download packages. Leave this off unless you know they can; Coperceive never installs anything on offline nodes.
          </label>

          {error ? (
            <div
              ref={formErrorRef}
              role="alert"
              style={{
                marginTop: "8px",
                padding: "8px 10px",
                borderRadius: "6px",
                backgroundColor: "rgba(248, 81, 73, 0.12)",
                border: "1px solid rgba(248, 81, 73, 0.35)",
                color: "var(--danger)",
                fontSize: "12px",
              }}
            >
              {error}
            </div>
          ) : null}

          <div style={{ display: "flex", gap: "8px", marginTop: "8px" }}>
            <button
              type="button"
              style={primaryButton}
              disabled={busy !== null}
              onClick={() => void runTest(draft, false)}
            >
              {busy === "test" ? "Testing… (up to 1 minute)" : "Test connection"}
            </button>
            <button
              type="button"
              style={secondaryButton}
              disabled={busy !== null}
              onClick={() => void save()}
            >
              {busy === "save" ? "Saving…" : "Save server"}
            </button>
          </div>

          {report ? (
            <div
              style={{
                marginTop: "14px",
                borderTop: "1px solid var(--line-subtle)",
                paddingTop: "12px",
              }}
            >
              <div
                style={{
                  display: "flex",
                  justifyContent: "space-between",
                  alignItems: "center",
                  marginBottom: "6px",
                }}
              >
                <h4 style={{ margin: 0, fontSize: "13px", color: "var(--text)" }}>
                  Connection test
                </h4>
                <span style={{ fontSize: "11.5px", color: "var(--text-subtle)" }}>
                  {reportSummary(report)}
                </span>
              </div>
              {report.checks.map((check) => (
                <CheckRow
                  key={check.name}
                  ok={check.ok}
                  notChecked={check.not_checked}
                  label={check.label}
                  detail={check.detail}
                  hint={check.hint}
                />
              ))}
              <ClusterVersionBanner status={report.cluster_version} style={{ margin: "8px 0 0" }} />

              {report.partitions.length > 0 ? (
                <div style={{ marginTop: "10px" }}>
                  <div style={{ ...labelStyle, marginBottom: "6px" }}>Partitions offered</div>
                  <div style={{ display: "flex", flexWrap: "wrap", gap: "6px" }}>
                    {groupPartitions(report.partitions).map((partition) => (
                      <button
                        key={partition.name}
                        type="button"
                        onClick={() =>
                          updateDefaults({
                            partition: partition.name,
                            gres: partition.gpuTypes[0]
                              ? partition.gpuTypes[0] === "gpu"
                                ? "gpu:1"
                                : `gpu:${partition.gpuTypes[0]}:1`
                              : (partition.gres ?? null),
                          })
                        }
                        style={{
                          padding: "4px 10px",
                          borderRadius: "999px",
                          fontSize: "11.5px",
                          cursor: "pointer",
                          border:
                            draft.profile.defaults.partition === partition.name
                              ? "1px solid #1f6feb"
                              : "1px solid var(--line-elevated)",
                          backgroundColor:
                            draft.profile.defaults.partition === partition.name
                              ? "rgba(31,111,235,0.22)"
                              : "transparent",
                          color: "var(--text)",
                        }}
                      >
                        <span>{partition.name}</span>
                        {partition.gpuTypes.length > 0 ? (
                          <span style={{ marginLeft: "6px", opacity: 0.85 }}>
                            {partition.gpuTypes.map((gpu) => (
                              <span
                                key={gpu}
                                style={{
                                  marginLeft: "4px",
                                  padding: "0 5px",
                                  borderRadius: "999px",
                                  backgroundColor: "var(--line)",
                                  fontSize: "10.5px",
                                }}
                              >
                                {gpu}
                              </span>
                            ))}
                          </span>
                        ) : null}
                        {partition.maxTime ? ` · max ${partition.maxTime}` : ""}
                        {partition.nodes ? ` · ${partition.nodes} nodes` : ""}
                        {partition.down ? " · unavailable" : ""}
                      </button>
                    ))}
                  </div>
                </div>
              ) : null}

              {report.scratch.writable ? (
                <p style={{ fontSize: "12px", color: "var(--text-tertiary)", marginTop: "8px" }}>
                  Scratch: {report.scratch.path} — {formatBytes(report.scratch.free_bytes)} free
                  {report.scratch.quota ? ` · quota: ${report.scratch.quota.split("\n")[0]}` : ""}
                </p>
              ) : null}

              {missingExplanations(report).length > 0 ? (
                <ul
                  style={{
                    margin: "8px 0 0",
                    paddingLeft: "18px",
                    color: "var(--text-tertiary)",
                    fontSize: "12px",
                  }}
                >
                  {missingExplanations(report).map((text) => (
                    <li key={text} style={{ marginBottom: "4px" }}>
                      {text}
                    </li>
                  ))}
                </ul>
              ) : null}

              <div style={{ display: "flex", gap: "8px", marginTop: "10px" }}>
                <button type="button" style={secondaryButton} onClick={applyDetected}>
                  Use detected settings
                </button>
              </div>
              <p style={{ fontSize: "11.5px", color: "var(--text-subtle)", marginTop: "8px" }}>
                Detected values are suggestions. Nothing is submitted without your confirmation, and every job script is shown in full first.
              </p>
            </div>
          ) : null}
        </div>
      ) : null}
    </div>
  );
}
