// SPDX-License-Identifier: Apache-2.0
import { JobsIndicator } from "./JobsIndicator";
import { ViewLinkNotice } from "./ViewLinkNotice";
import { useStudioAsks } from "./studioJob";
import { useEffect, useState } from "react";
import {
  LocalExecutionTarget,
  cancelDemoScene,
  cancelImport,
  ensureDemoScene,
  getPersistentState,
  getStorageInfo,
  inspectFolder,
  isTauriEnvironment,
  listServerProfiles,
  onDemoProgress,
  onImportProgress,
  pickDataRoot,
  onFolderDrop,
  startImport,
  type FolderCheck,
  type ImportImages,
} from "./local";
import type { ConnectionSession } from "./types";
import { goToViewLocation, type ViewLocation } from "../viewer/viewLocation";
import { BrandWordmark } from "./Brand";
import IdentifierInput from "./IdentifierInput";
import HpcWorkspace, { type ActiveDatasetPayload, type WorkspaceTab } from "./HpcWorkspace";
import LibraryScreen, { DemoProgressBanner } from "./LibraryScreen";
import GetDataScreen from "./GetDataScreen";
import { UpdateCard, UpdateDot, useUpdater } from "./UpdateBanner";
import PanelState from "./PanelState";
import { PANEL_DEFINITIONS } from "./panelStates";
import { errorText } from "./errors";
import { datasetSplits, detectForSplit, splitLabel } from "./clusterDatasets";
import { pruneIndexCache } from "./indexCache";
import { DEMO_APPROX_SIZE_LABEL, runDemoOpenFlow } from "./demoMeta";
import { Sidebar } from "./components/Sidebar";
import { IconButton } from "./components/IconButton";
import { SettingsModal } from "./SettingsView";
import { EXPERIMENT_BUILDER_EVENT, loadExperimentBuilder } from "./experimentBuilderFlag";
import { isTitlebarOverlay, getModifierKey, getSshConfigLabel, formatShortcut } from "./platform";
import type { ServerEntry } from "./hpc";
import {
  GridTable,
  MiniBar,
  NavCountButton,
  PageHeaderProvider,
  PageLayout,
  PublishedActions,
  PublishedMeta,
  createPageHeaderStore,
} from "./components/Page";
import { FolderCheckPanel, OpenFolderHeader, recentColumns as folderColumns } from "./OpenFolder";
import {
  datasetJobs as currentDatasetJobs,
  setViewerOpen,
  subscribeDatasetJobs,
  type DatasetJobs,
} from "./jobsStore";

interface ConnectScreenProps {
  onConnected: (session: ConnectionSession) => void;
}

type TabMode = "library" | "get_data" | "local" | "remote";

export default function ConnectScreen({ onConnected }: ConnectScreenProps) {
  const [activeTab, setActiveTab] = useState<TabMode>(() => {
    if (typeof window !== "undefined") {
      try {
        if (sessionStorage.getItem("coperceive-connect-tab") === "remote") {
          sessionStorage.removeItem("coperceive-connect-tab");
          return "remote";
        }
      } catch {}
      if (window.location.hash.includes("evaluation")) {
        return "remote";
      }
    }
    return "library";
  });
  // A tab mounts the first time it is shown and then stays mounted (hidden),
  // so nothing remote is read at launch and nothing is lost by switching.
  const [visitedTabs, setVisitedTabs] = useState<ReadonlySet<TabMode>>(() => new Set([activeTab]));
  useEffect(() => {
    setVisitedTabs((current) => (current.has(activeTab) ? current : new Set([...current, activeTab])));
  }, [activeTab]);
  // Bumped when the Library is asked for again, so it re-reads the scenes.
  const [libraryKey, setLibraryKey] = useState(0);
  const [sidebarOpen, setSidebarOpen] = useState(true);
  // "Update available" lives in the sidebar (a card above Settings, or a dot on
  // the collapsed sidebar's toggle).
  const updater = useUpdater();
  const openSidebarOnUpdate = () => {
    setSidebarOpen(true);
    window.setTimeout(() => document.getElementById("update-card")?.focus(), 250);
  };
  const [settingsOpen, setSettingsOpen] = useState(false);
  const [dataRoot, setDataRoot] = useState<string>("");
  const [recentRoots, setRecentRoots] = useState<string[]>([]);
  const [status, setStatus] = useState<string>("");
  const [error, setError] = useState<string>("");
  const [busy, setBusy] = useState<boolean>(false);
  const [generatingDemo, setGeneratingDemo] = useState(false);
  const [demoElapsedSec, setDemoElapsedSec] = useState(0);
  const [demoStage, setDemoStage] = useState("Starting bundled Python generator…");

  // HPC sidebar state synced with HpcWorkspace
  const [hpcServers, setHpcServers] = useState<ServerEntry[]>([]);
  const [hpcSubTab, setHpcSubTab] = useState<WorkspaceTab>("servers");
  const [activeHpcDataset, setActiveHpcDataset] = useState<ActiveDatasetPayload | null>(null);
  // Settings → General → "Experiment builder (preview)": New experiment is listed only while it is on.
  const [experimentBuilder, setExperimentBuilder] = useState(false);
  useEffect(() => {
    let live = true;
    void loadExperimentBuilder()
      .then((on) => {
        if (live) setExperimentBuilder(on);
      })
      .catch(() => undefined);
    const changed = (event: Event) => {
      const on = (event as CustomEvent<boolean>).detail === true;
      setExperimentBuilder(on);
      // Turned off while it is the workspace's screen: the workspace shows New evaluation in
      // its place (HpcWorkspace does the same); the window stays on the screen it shows.
      if (!on) setHpcSubTab((tab) => (tab === "experiment" ? "evaluation" : tab));
    };
    window.addEventListener(EXPERIMENT_BUILDER_EVENT, changed);
    return () => {
      live = false;
      window.removeEventListener(EXPERIMENT_BUILDER_EVENT, changed);
    };
  }, []);
  // What each page shows in the one-line header and as its sidebar count.
  // Held outside this component's state: see createPageHeaderStore.
  const [headerStore] = useState(createPageHeaderStore);
  const [datasetJobs, setDatasetJobs] = useState<DatasetJobs[]>(() => currentDatasetJobs());
  useEffect(() => subscribeDatasetJobs(() => setDatasetJobs(currentDatasetJobs())), []);
  const [collapsedDatasets, setCollapsedDatasets] = useState<ReadonlySet<string>>(() => new Set());
  // Open Folder: the folder check for the chosen path and each recent folder.
  const [folderChecks, setFolderChecks] = useState<Record<string, FolderCheck | null>>({});
  const [dropHover, setDropHover] = useState(false);
  useEffect(() => {
    const wanted = [dataRoot, ...recentRoots].filter((root) => root && !(root in folderChecks));
    if (wanted.length === 0) return;
    let cancelled = false;
    const timer = window.setTimeout(() => {
      for (const root of wanted) {
        void inspectFolder(root)
          .then((check) => {
            if (!cancelled) setFolderChecks((current) => ({ ...current, [root]: check }));
          })
          .catch(() => undefined);
      }
    }, 250);
    return () => {
      cancelled = true;
      window.clearTimeout(timer);
    };
  }, [dataRoot, recentRoots, folderChecks]);
  useEffect(() => {
    let stop: (() => void) | undefined;
    let disposed = false;
    void onFolderDrop(
      (path) => {
        setDataRoot(path);
        setError("");
        setActiveTab("local");
      },
      setDropHover,
    ).then((unlisten) => {
      if (disposed) unlisten();
      else stop = unlisten;
    });
    return () => {
      disposed = true;
      stop?.();
    };
  }, []);
  const recentColumns = folderColumns(folderChecks);

  // Import dialog state
  const [getDataTarget, setGetDataTarget] = useState<{ datasetId?: string; presetId?: string } | null>(null);
  const [importOpen, setImportOpen] = useState<boolean>(false);
  const [importSource, setImportSource] = useState<string>("");
  const [importDest, setImportDest] = useState<string>("");
  const [importImages, setImportImages] = useState<ImportImages>("full");
  const [importMedia, setImportMedia] = useState<string>("");
  const [importGriffin, setImportGriffin] = useState<string>("");
  const [importing, setImporting] = useState<boolean>(false);
  const [importPercent, setImportPercent] = useState<number>(0);
  const [importNote, setImportNote] = useState<string>("");

  useEffect(() => {
    const applyTestImport = () => {
      const src = window.__COPERCEIVE_TEST_IMPORT_SOURCE__;
      if (typeof src === "string" && src.length > 0) {
        setImportSource(src);
        setImportImages("none");
      }
    };
    applyTestImport();
    window.addEventListener("coperceive-test-import", applyTestImport);

    const handleTestPanelState = (event: Event) => {
      if (
        typeof window !== "undefined" &&
        !window.__COPERCEIVE_TEST_ENV__ &&
        import.meta.env.MODE !== "test"
      ) {
        return;
      }
      const custom = event as CustomEvent<{ busy?: boolean; error?: string; tab?: TabMode }>;
      if (typeof custom.detail?.busy === "boolean") setBusy(custom.detail.busy);
      if (typeof custom.detail?.error === "string") setError(custom.detail.error);
      if (custom.detail?.tab) setActiveTab(custom.detail.tab);
    };
    window.addEventListener("coperceive-test-panel-state", handleTestPanelState);

    const handleOpenFolderSeed = (event: Event) => {
      const custom = event as CustomEvent<{
        dataRoot?: string;
        recentRoots?: string[];
        checks?: Record<string, FolderCheck | null>;
      }>;
      if (custom.detail?.dataRoot !== undefined) setDataRoot(custom.detail.dataRoot);
      if (custom.detail?.recentRoots !== undefined) setRecentRoots(custom.detail.recentRoots);
      if (custom.detail?.checks !== undefined) setFolderChecks(custom.detail.checks);
    };
    window.addEventListener("coperceive-test-open-folder-seed", handleOpenFolderSeed);

    const handleHpcState = (event: Event) => {
      const custom = event as CustomEvent<{
        tab?: WorkspaceTab;
        activeDataset?: ActiveDatasetPayload | null;
      }>;
      if (custom.detail?.tab) setHpcSubTab(custom.detail.tab);
      if (custom.detail?.activeDataset !== undefined) {
        setActiveHpcDataset(custom.detail.activeDataset);
        if (custom.detail.activeDataset?.profile) {
          const prof = custom.detail.activeDataset.profile;
          setHpcServers((prev) =>
            prev.some((s) => s.id === prof.id) ? prev : [prof, ...prev],
          );
        }
      }
    };
    window.addEventListener("coperceive-hpc-state", handleHpcState);

    const handleHpcProfilesUpdated = (event: Event) => {
      const custom = event as CustomEvent<{ profiles?: ServerEntry[] }>;
      if (custom.detail?.profiles) {
        setHpcServers(custom.detail.profiles);
        pruneIndexCache(custom.detail.profiles.map((entry) => entry.id));
      }
    };
    window.addEventListener("coperceive-hpc-profiles-updated", handleHpcProfilesUpdated);

    const handleOpenDatasetNav = () => {
      setActiveTab("remote");
    };
    window.addEventListener("coperceive-open-dataset", handleOpenDatasetNav);

    void (async () => {
      const state = await getPersistentState();
      if (state?.recent_roots && state.recent_roots.length > 0) {
        setRecentRoots(state.recent_roots);
        if (!dataRoot && state.last_data_root) {
          setDataRoot(state.last_data_root);
        }
      }
      const stats = await getStorageInfo();
      if (stats?.library_root) {
        setImportDest(stats.library_root);
      }
      try {
        const profiles = await listServerProfiles();
        if (Array.isArray(profiles) && profiles.length > 0) {
          setHpcServers(profiles);
          pruneIndexCache(profiles.map((entry) => entry.id));
        }
      } catch {}
    })();

    const handleKeyDown = (e: KeyboardEvent) => {
      if ((e.metaKey || e.ctrlKey) && e.key === ",") {
        e.preventDefault();
        setSettingsOpen((prev) => !prev);
      }
    };
    window.addEventListener("keydown", handleKeyDown);

    const triggerOpenDemo = async () => {
      setBusy(true);
      setError("");
      setDemoElapsedSec(0);
      setDemoStage("Starting bundled Python generator…");
      try {
        const res = await runDemoOpenFlow({
          ensureDemo: ensureDemoScene,
          subscribeProgress: onDemoProgress,
          onGeneratingStart: () => {
            setGeneratingDemo(true);
            setStatus(`Generating demo scene… (${DEMO_APPROX_SIZE_LABEL} demo cache)`);
          },
          onGeneratingEnd: () => {
            setGeneratingDemo(false);
          },
          onProgress: (stage, elapsed) => {
            if (stage) setDemoStage(stage);
            setDemoElapsedSec(elapsed);
          },
        });
        setBusy(false);
        setStatus("");
        await handleConnectLocal(res.path);
      } catch (err) {
        setGeneratingDemo(false);
        setBusy(false);
        setStatus("");
        const msg = errorText(err);
        if (!msg.toLowerCase().includes("cancelled")) {
          setError(msg);
        }
      }
    };

    const handleOpenDemoCustom = () => {
      void triggerOpenDemo();
    };
    window.addEventListener("coperceive-open-demo", handleOpenDemoCustom);

    if (!isTauriEnvironment()) {
      return () => {
        window.removeEventListener("coperceive-test-import", applyTestImport);
        window.removeEventListener("coperceive-test-panel-state", handleTestPanelState);
        window.removeEventListener("coperceive-test-open-folder-seed", handleOpenFolderSeed);
        window.removeEventListener("coperceive-hpc-state", handleHpcState);
        window.removeEventListener("coperceive-hpc-profiles-updated", handleHpcProfilesUpdated);
        window.removeEventListener("coperceive-open-dataset", handleOpenDatasetNav);
        window.removeEventListener("coperceive-open-demo", handleOpenDemoCustom);
        window.removeEventListener("keydown", handleKeyDown);
      };
    }

    let unlistenImport: (() => void) | undefined;
    let unlistenGetData: (() => void) | undefined;
    let unlistenLibrary: (() => void) | undefined;
    let unlistenOpenFolder: (() => void) | undefined;
    let unlistenHpcWorkspace: (() => void) | undefined;
    let unlistenToggleSidebar: (() => void) | undefined;
    let unlistenSettings: (() => void) | undefined;
    let unlistenOpenDemo: (() => void) | undefined;

    void (async () => {
      const { listen } = await import("@tauri-apps/api/event");
      unlistenImport = await listen("import-request", () => {
        setImportOpen(true);
        setActiveTab("local");
      });
      unlistenGetData = await listen("navigate-get-data", () => {
        setActiveTab("get_data");
      });
      unlistenLibrary = await listen("navigate-library", () => {
        setActiveTab("library");
        setLibraryKey((key) => key + 1);
      });
      unlistenOpenFolder = await listen("navigate-open-folder", () => {
        setActiveTab("local");
      });
      unlistenHpcWorkspace = await listen("navigate-hpc-workspace", () => {
        setActiveTab("remote");
      });
      unlistenToggleSidebar = await listen("toggle-sidebar", () => {
        setSidebarOpen((open) => !open);
      });
      unlistenSettings = await listen("open-settings", () => {
        setSettingsOpen(true);
      });
      unlistenOpenDemo = await listen("coperceive-open-demo", () => {
        void triggerOpenDemo();
      });
    })();

    const handleOpenEval = () => {
      setActiveTab("remote");
    };
    window.addEventListener("coperceive-open-evaluation", handleOpenEval);

    return () => {
      window.removeEventListener("coperceive-test-import", applyTestImport);
      window.removeEventListener("coperceive-test-panel-state", handleTestPanelState);
      window.removeEventListener("coperceive-test-open-folder-seed", handleOpenFolderSeed);
      window.removeEventListener("coperceive-hpc-state", handleHpcState);
      window.removeEventListener("coperceive-hpc-profiles-updated", handleHpcProfilesUpdated);
      window.removeEventListener("coperceive-open-dataset", handleOpenDatasetNav);
      window.removeEventListener("coperceive-open-evaluation", handleOpenEval);
      window.removeEventListener("coperceive-open-demo", handleOpenDemoCustom);
      window.removeEventListener("keydown", handleKeyDown);
      unlistenImport?.();
      unlistenGetData?.();
      unlistenLibrary?.();
      unlistenOpenFolder?.();
      unlistenHpcWorkspace?.();
      unlistenToggleSidebar?.();
      unlistenSettings?.();
      unlistenOpenDemo?.();
    };
  }, []);

  const navigateHpcSection = (section: WorkspaceTab) => {
    setActiveTab("remote");
    setVisitedTabs((current) => (current.has("remote") ? current : new Set([...current, "remote"])));
    setHpcSubTab(section);
    setTimeout(() => {
      window.dispatchEvent(new CustomEvent("coperceive-hpc-section", { detail: { tab: section } }));
    }, 0);
  };

  useStudioAsks(() => navigateHpcSection("experiment"));

  const handlePickFolder = async () => {
    try {
      const folder = await pickDataRoot();
      if (folder) {
        setDataRoot(folder);
        setError("");
      }
    } catch (e) {
      setError(String(e));
    }
  };

  const handleImport = async () => {
    if (!importSource) {
      setError("Choose the scene folder to import.");
      return;
    }
    setImporting(true);
    setImportPercent(0);
    setImportNote("Starting…");
    setError("");
    const stop = await onImportProgress((event) => {
      if (event.event === "file" && event.total) {
        setImportPercent(Math.round(((event.done ?? 0) / event.total) * 100));
        setImportNote(`${event.done ?? 0} / ${event.total}${event.skipped ? " (already copied)" : ""}`);
      } else if (event.event === "error") {
        setImportNote(event.error ?? "A file was skipped.");
      } else if (event.event === "exit") {
        setImporting(false);
        stop();
        if (event.code === 0) {
          setImportNote("Import finished.");
          if (importDest) {
            setDataRoot(importDest);
          }
        } else {
          setError("Import stopped. Choose the same folders to resume.");
        }
      }
    });
    try {
      await startImport({
        source: importSource,
        dest: importDest,
        images: importImages,
        mediaRoots: importMedia ? [importMedia] : [],
        griffinRoot: importGriffin,
      });
    } catch (e) {
      setImporting(false);
      setError(errorText(e));
      stop();
    }
  };

  const handleConnectLocal = async (targetRoot?: string, startFresh = false, viewLocation?: ViewLocation) => {
    const rootToUse = targetRoot || dataRoot;
    if (!rootToUse) {
      setError("Please select a dataset folder first.");
      return;
    }
    setBusy(true);
    setError("");
    let seconds = 0;
    setStatus(`Starting server… ${seconds} s`);
    const timer = setInterval(() => {
      seconds += 1;
      setStatus(`Starting server… ${seconds} s`);
    }, 1000);

    const target = new LocalExecutionTarget();
    try {
      setViewerOpen(false);
      const session = await target.connect({
        type: "local",
        dataRoot: rootToUse,
        startFresh,
        viewLocation,
      });
      clearInterval(timer);
      setBusy(false);
      setStatus("");
      onConnected(session);
      // The desktop shell opened the viewer window at the place; this window's own viewer
      // (the only one in a browser) follows it through the hash.
      if (viewLocation) goToViewLocation(viewLocation);
    } catch (err: unknown) {
      clearInterval(timer);
      setBusy(false);
      setStatus("");
      setError(errorText(err));
    }
  };

  const activeFooterServer = activeHpcDataset?.profile ?? hpcServers[0] ?? null;
  const pageKey = activeTab === "remote" ? hpcSubTab : activeTab;
  const pageTitle =
    ({
      library: "Library",
      get_data: "Get Data",
      local: "Open Folder",
      servers: "Servers",
      evaluation: "New evaluation",
      experiment: "New experiment",
      history: "Run history",
      sweeps: "Sweeps",
      training: "Training",
    } as Record<string, string>)[pageKey] ?? "HPC Workspace";

  return (
    <PageHeaderProvider value={headerStore}>
    <div
      style={{
        position: "relative",
        display: "flex",
        height: "100vh",
        width: "100vw",
        overflow: "hidden",
        backgroundColor: "var(--bg)",
        color: "var(--text)",
        fontFamily: "'Geist', system-ui, -apple-system, sans-serif",
      }}
    >
      <Sidebar
        collapsed={!sidebarOpen}
        onToggle={() => setSidebarOpen((open) => !open)}
        footer={
          <div style={{ display: "flex", flexDirection: "column", gap: "10px" }}>
            {activeTab === "remote" && activeFooterServer ? (
              <div
                style={{
                  display: "flex",
                  flexDirection: "column",
                  gap: "8px",
                  paddingBottom: "10px",
                  borderBottom: "1px solid var(--line-subtle)",
                }}
              >
                <div
                  style={{
                    display: "grid",
                    gridTemplateColumns: "auto 1fr",
                    columnGap: "10px",
                    rowGap: "3px",
                    fontSize: "11.5px",
                  }}
                >
                  <span style={{ color: "var(--text-subtle)" }}>Host</span>
                  <span
                    style={{
                      fontFamily: "'Geist Mono', ui-monospace, monospace",
                      color: "var(--text-secondary)",
                      overflow: "hidden",
                      textOverflow: "ellipsis",
                      whiteSpace: "nowrap",
                    }}
                  >
                    {activeFooterServer.profile.host ||
                      activeFooterServer.ssh?.hostname ||
                      activeFooterServer.profile.ssh_alias ||
                      activeFooterServer.profile.name}
                  </span>
                  <span style={{ color: "var(--text-subtle)" }}>Scheduler</span>
                  <span style={{ color: "var(--text-secondary)" }}>
                    {activeFooterServer.profile.scheduler === "slurm"
                      ? `Slurm${
                          activeFooterServer.profile.defaults?.partition
                            ? ` · partition ${activeFooterServer.profile.defaults.partition}`
                            : ""
                        }`
                      : "Files only"}
                  </span>
                  {activeFooterServer.discovered?.partitions ? (
                    <>
                      <span style={{ color: "var(--text-subtle)" }}>Checked</span>
                      <span style={{ color: "var(--text-secondary)" }}>
                        {activeFooterServer.discovered.partitions.length} partitions found
                      </span>
                    </>
                  ) : null}
                </div>
                <p
                  style={{
                    margin: 0,
                    fontSize: "11px",
                    lineHeight: 1.4,
                    color: "var(--text-subtle)",
                  }}
                >
                  Signs in with your ssh-agent and {getSshConfigLabel()}. Never asks for a password or key.
                </p>
              </div>
            ) : null}

            <UpdateCard updater={updater} />

            <div style={{ display: "flex", alignItems: "center", justifyContent: "space-between" }}>
              <button
                type="button"
                aria-label={`Settings (${formatShortcut("⌘,")})`}
                onClick={() => setSettingsOpen(true)}
                className="c-sidebar-item"
                style={{
                  display: "flex",
                  alignItems: "center",
                  gap: "8px",
                  background: "transparent",
                  border: "none",
                  color: "var(--text-secondary)",
                  padding: "5px 8px",
                  borderRadius: "var(--radius-md)",
                  cursor: "pointer",
                  fontSize: "12.5px",
                  width: "100%",
                  textAlign: "left",
                }}
              >
                <svg viewBox="0 0 16 16" width="13" height="13" fill="currentColor">
                  <path d="M8 4.75a3.25 3.25 0 1 0 0 6.5 3.25 3.25 0 0 0 0-6.5zM6 8a2 2 0 1 1 4 0 2 2 0 0 1-4 0z" />
                  <path d="M9.22 1.077a1.75 1.75 0 0 0-2.44 0l-.287.288a1.75 1.75 0 0 1-1.428.514l-.403-.048a1.75 1.75 0 0 0-1.724 1.724l.048.403a1.75 1.75 0 0 1-.514 1.428l-.288.287a1.75 1.75 0 0 0 0 2.44l.288.287a1.75 1.75 0 0 1 .514 1.428l-.048.403a1.75 1.75 0 0 0 1.724 1.724l.403-.048a1.75 1.75 0 0 1 1.428.514l.287.288a1.75 1.75 0 0 0 2.44 0l.287-.288a1.75 1.75 0 0 1 1.428-.514l.403.048a1.75 1.75 0 0 0 1.724-1.724l-.048-.403a1.75 1.75 0 0 1 .514-1.428l.288-.287a1.75 1.75 0 0 0 0-2.44l-.288-.287a1.75 1.75 0 0 1-.514-1.428l.048-.403a1.75 1.75 0 0 0-1.724-1.724l-.403.048a1.75 1.75 0 0 1-1.428-.514l-.287-.288z" />
                </svg>
                <span>Settings</span>
                <span
                  style={{
                    marginLeft: "auto",
                    fontSize: "11px",
                    color: "var(--text-subtle)",
                    fontFamily: "'Geist Mono', monospace",
                  }}
                >
                  ({formatShortcut("⌘,")})
                </span>
              </button>
            </div>
          </div>
        }
      >
        {/* Local */}
        <div className="c-sidebar-group">Local</div>
        <nav
          style={{ display: "flex", flexDirection: "column", gap: "1px" }}
          role="tablist"
          aria-label="Connect navigation"
        >
          {(
            [
              ["library", "Library"],
              ["get_data", "Get Data"],
              ["local", "Open Folder"],
            ] as const
          ).map(([tabKey, label]) => {
            const selected = activeTab === tabKey;
            return (
              <NavCountButton
                key={tabKey}
                page={tabKey}
                type="button"
                role="tab"
                aria-selected={selected}
                onClick={() => setActiveTab(tabKey)}
                className={`c-sidebar-item c-nav-item ${selected ? "active" : ""}`}
              >
                {label}
              </NavCountButton>
            );
          })}
        </nav>

        {/* HPC workspace. The group label is a button inside this nav whose text is
            exactly "HPC Workspace": scripts/desktop/e2e_mac.sh (Step 5h) selects it so. */}
        <nav style={{ display: "flex", flexDirection: "column", gap: "1px" }} aria-label="HPC workspace navigation">
          <button
            type="button"
            className="c-sidebar-group c-sidebar-group-button"
            style={{ marginTop: "12px" }}
            onClick={() => navigateHpcSection("servers")}
          >
            HPC Workspace
          </button>
          {(
            [
              ["servers", "Servers", hpcServers.length > 0 ? String(hpcServers.length) : undefined],
              ["evaluation", "New evaluation", undefined],
              ...(experimentBuilder ? ([["experiment", "New experiment", undefined]] as const) : []),
              ["history", "Run history", undefined],
              ["sweeps", "Sweeps", undefined],
              ["training", "Training", undefined],
            ] as const
          ).map(([secKey, label, count]) => {
            const isSelected = activeTab === "remote" && hpcSubTab === secKey;
            return (
              <NavCountButton
                key={secKey}
                page={secKey}
                count={count}
                liveClassName={secKey === "history" ? "is-live" : undefined}
                type="button"
                onClick={() => navigateHpcSection(secKey)}
                className={`c-sidebar-item c-nav-item ${isSelected ? "active" : ""}`}
                aria-current={isSelected ? "page" : undefined}
              >
                {label}
              </NavCountButton>
            );
          })}
        </nav>

        {/* Servers tree: server, its dataset, the split's progress, browse */}
        <div style={{ marginTop: "12px", display: "flex", flexDirection: "column", gap: "1px" }}>
          <div className="c-sidebar-group" style={{ display: "flex", alignItems: "center", justifyContent: "space-between" }}>
            <span>Servers</span>
            <button
              type="button"
              title="Add server"
              aria-label="New server profile"
              className="c-sidebar-add"
              onClick={() => {
                navigateHpcSection("servers");
                setTimeout(() => {
                  window.dispatchEvent(new CustomEvent("coperceive-hpc-add-server"));
                }, 0);
              }}
            >
              +
            </button>
          </div>

          {hpcServers.map((srv) => {
            const srvName = srv.profile?.name || srv.id;
            const hasDataset = activeHpcDataset && activeHpcDataset.profile.id === srv.id;
            const dsDoc = hasDataset ? activeHpcDataset.dataset : null;
            const isDatasetSelected = activeTab === "remote" && hpcSubTab === "dataset" && Boolean(hasDataset);
            const jobs = dsDoc ? datasetJobs.find((entry) => entry.profileId === srv.id) : undefined;
            const expanded = !collapsedDatasets.has(srv.id);
            const adapter = (dsDoc?.adapter || "dataset").toUpperCase();
            return (
              <div key={srv.id} style={{ display: "flex", flexDirection: "column", gap: "1px" }}>
                <div className="c-tree-server">
                  <span className="c-dot" style={{ backgroundColor: "#3fb950" }} />
                  <span className="c-tree-name">{srvName}</span>
                </div>
                {dsDoc ? (
                  <>
                    <button
                      type="button"
                      className="c-sidebar-item c-tree-dataset"
                      aria-expanded={expanded}
                      onClick={() =>
                        setCollapsedDatasets((current) => {
                          const next = new Set(current);
                          if (next.has(srv.id)) next.delete(srv.id);
                          else next.add(srv.id);
                          return next;
                        })
                      }
                    >
                      <span aria-hidden="true" className="c-tree-caret">{expanded ? "▾" : "▸"}</span>
                      {adapter}
                    </button>
                    {expanded
                      ? datasetSplits(dsDoc).map((split) => {
                          const splitActive = hasDataset && (dsDoc.split ?? "all") === split.name;
                          const splitJobs = splitActive ? jobs : undefined;
                          const splitSelected = isDatasetSelected && splitActive;
                          return (
                            <button
                              key={split.name}
                              type="button"
                              onClick={() => {
                                navigateHpcSection("dataset");
                                if (!splitActive) {
                                  // Another recognised split of the same folder:
                                  // detect already listed its adapter and count.
                                  window.dispatchEvent(
                                    new CustomEvent("coperceive-open-dataset", {
                                      detail: { profile: srv, dataset: detectForSplit(dsDoc, split) },
                                    }),
                                  );
                                }
                              }}
                              className={`c-sidebar-item c-tree-split ${splitSelected ? "active" : ""}`}
                              aria-current={splitSelected ? "page" : undefined}
                              title={
                                splitJobs
                                  ? `${splitJobs.ready} of ${splitJobs.total} scenes ready`
                                  : `${split.scene_count} scene${split.scene_count === 1 ? "" : "s"}`
                              }
                            >
                              <span>{splitLabel(split)}</span>
                              {splitJobs && splitJobs.total > 0 ? (
                                <>
                                  <MiniBar value={splitJobs.ready / splitJobs.total} tone="ok" />
                                  <span className="c-tree-count">
                                    {splitJobs.ready}/{splitJobs.total}
                                  </span>
                                </>
                              ) : (
                                <span className="c-tree-count" style={{ marginLeft: "auto" }}>
                                  {split.scene_count}
                                </span>
                              )}
                            </button>
                          );
                        })
                      : null}
                  </>
                ) : null}
                <button
                  type="button"
                  onClick={() => {
                    navigateHpcSection("servers");
                    setTimeout(() => {
                      window.dispatchEvent(
                        new CustomEvent("coperceive-hpc-browse-server", {
                          detail: { profile: srv },
                        }),
                      );
                    }, 0);
                  }}
                  className="c-sidebar-item c-tree-browse"
                >
                  Browse data…
                </button>
              </div>
            );
          })}
        </div>
      </Sidebar>

      <div
        style={{
          display: "flex",
          flexDirection: "column",
          flex: 1,
          minWidth: 0,
          minHeight: 0,
          overflow: "hidden",
        }}
      >
        {/* Top Header */}
        <header
          data-tauri-drag-region
          style={{
            height: "52px",
            flexShrink: 0,
            display: "flex",
            alignItems: "center",
            justifyContent: "space-between",
            padding: !sidebarOpen ? "0 20px 0 0" : "0 20px",
            borderBottom: "1px solid var(--line, rgba(255, 255, 255, 0.08))",
            backgroundColor: "var(--panel, #1a1a1c)",
            zIndex: 10,
          }}
        >
          <div style={{ display: "flex", alignItems: "center", gap: "12px", minWidth: 0 }}>
            {!sidebarOpen && (
              <div style={{ display: "flex", alignItems: "center", gap: "8px" }}>
                {isTitlebarOverlay() && (
                  <div
                    data-tauri-drag-region
                    className="traffic-lights-spacer"
                    style={{ width: "78px", flexShrink: 0, height: "100%" }}
                    aria-hidden="true"
                  />
                )}
                <span className="update-dot-host">
                  <IconButton
                    size="sm"
                    label={`Open sidebar (${getModifierKey()}\\)`}
                    onClick={() => setSidebarOpen(true)}
                  >
                    <svg viewBox="0 0 16 16" width="14" height="14" fill="currentColor">
                      <path d="M1.5 2.5A1 1 0 0 1 2.5 1.5h11a1 1 0 0 1 1 1v11a1 1 0 0 1-1 1h-11a1 1 0 0 1-1-1v-11zm1 0v11h3.5v-11h-3.5zm4.5 0v11h6.5v-11H7z" />
                    </svg>
                  </IconButton>
                  <UpdateDot updater={updater} onOpen={openSidebarOnUpdate} />
                </span>
                <BrandWordmark fontSize="13px" />
              </div>
            )}
            <div className="c-header-title">
              <h1>{pageTitle}</h1>
              <PublishedMeta page={pageKey} />
            </div>
          </div>

          <div style={{ display: "flex", alignItems: "center", gap: "12px", flexShrink: 0 }}>
            {status && (
              <div style={{ fontSize: "12px", color: "var(--primary, #1f6feb)", fontWeight: 500 }}>
                {status}
              </div>
            )}
            <JobsIndicator onOpenWorkspace={() => setActiveTab("remote")} />
            {/* A shared link (coperceive://open?…) opens its library scene as a click in the Library does. */}
            <ViewLinkNotice
              onOpenScene={(scenePath, location) => void handleConnectLocal(scenePath, false, location)}
              working={busy || generatingDemo || importing}
              occupied={settingsOpen || importOpen || activeTab !== "library"}
            />
            <PublishedActions page={pageKey} />
          </div>
        </header>

        <main style={{ flex: 1, minHeight: 0, overflowY: "auto", position: "relative" }}>
          {generatingDemo && (
            <DemoProgressBanner
              stage={demoStage}
              elapsedSec={demoElapsedSec}
              onCancel={() => {
                void cancelDemoScene().finally(() => {
                  setGeneratingDemo(false);
                  setBusy(false);
                  setStatus("");
                });
              }}
            />
          )}
          {/* Every tab stays mounted (hidden when not shown): an open dataset,
              scroll and filters survive switching tabs. */}
          <div className="tab-panel" hidden={activeTab !== "library"}>
            <LibraryScreen
              key={libraryKey}
              onOpenScene={(scenePath, viewLocation) => void handleConnectLocal(scenePath, false, viewLocation)}
              onNavigateGetData={(datasetId, presetId) => {
                setGetDataTarget(datasetId ? { datasetId, presetId } : null);
                setActiveTab("get_data");
              }}
              onNavigateOpenFolder={() => setActiveTab("local")}
              onNavigateServers={() => navigateHpcSection("servers")}
            />
          </div>

          <div className="tab-panel" hidden={activeTab !== "get_data"}>
            <GetDataScreen
              onOpenScene={(scenePath) => void handleConnectLocal(scenePath)}
              onOpenLibrary={() => setActiveTab("library")}
              initialDatasetId={getDataTarget?.datasetId}
              initialPresetId={getDataTarget?.presetId}
              onOpenImportFolder={(folder) => {
                if (folder) setImportSource(folder);
                setImportOpen(true);
                setActiveTab("local");
              }}
            />
          </div>

          {/* Open Folder Tab: Left-aligned full-width compact form + Dense Recent Datasets table */}
          <div className="tab-panel" hidden={activeTab !== "local"}>
            <OpenFolderHeader active={activeTab === "local"} />
            <div style={{ display: "flex", flexDirection: "column", minHeight: "calc(100vh - 52px)", fontSize: "13px" }}>
              <PageLayout
                inspectorLabel="Folder check"
                inspector={
                  dataRoot ? (
                    <FolderCheckPanel
                      check={dataRoot in folderChecks ? folderChecks[dataRoot] : undefined}
                      busy={busy}
                      onOpen={() => handleConnectLocal()}
                      onOpenFresh={() => handleConnectLocal(undefined, true)}
                    />
                  ) : null
                }
              >
                <section className="c-open-form">
                  {busy && (
                    <PanelState
                      compact
                      kind="loading"
                      title={PANEL_DEFINITIONS.connect.loading.title}
                      description={PANEL_DEFINITIONS.connect.loading.description}
                      actionLabel={PANEL_DEFINITIONS.connect.loading.actionLabel}
                      onAction={() => {
                        setBusy(false);
                        setStatus("");
                      }}
                    />
                  )}
                  {!busy && !dataRoot && recentRoots.length === 0 && (
                    <PanelState
                      compact
                      kind="empty"
                      title={PANEL_DEFINITIONS.connect.empty.title}
                      description={PANEL_DEFINITIONS.connect.empty.description}
                      actionLabel={PANEL_DEFINITIONS.connect.empty.actionLabel}
                      onAction={handlePickFolder}
                    />
                  )}
                  <label className="c-inspector-label" htmlFor="open-folder-path">
                    Folder path
                  </label>
                  <div style={{ display: "flex", gap: "8px", maxWidth: "760px" }}>
                    <IdentifierInput
                      id="open-folder-path"
                      type="text"
                      placeholder="/path/to/scenes"
                      value={dataRoot}
                      onChange={(event) => {
                        setDataRoot(event.target.value);
                        setError("");
                      }}
                      aria-label="Selected dataset folder"
                      className="c-path-input"
                    />
                    <button
                      type="button"
                      onClick={handlePickFolder}
                      disabled={busy}
                      aria-label="Choose dataset folder"
                      className="c-secondary"
                    >
                      Choose…
                    </button>
                  </div>
                  <p className={`c-drop-note${dropHover ? " is-hover" : ""}`}>
                    {dropHover ? "Drop the folder to check it." : "Or drop a folder anywhere on this window."}
                  </p>
                  {error ? (
                    <p role="alert" className="dataset-error-msg" style={{ color: "var(--danger)", margin: 0, fontSize: "12.5px" }}>
                      {error}
                    </p>
                  ) : null}
                  <div className="c-open-import">
                  {/* Import from folder section */}
                  <div style={{ borderTop: "1px solid var(--line-subtle)", paddingTop: "10px" }}>
                    <button
                      type="button"
                      onClick={() => setImportOpen((open) => !open)}
                      disabled={busy}
                      style={{
                        background: "transparent",
                        border: "1px solid var(--line-elevated)",
                        borderRadius: "6px",
                        padding: "5px 10px",
                        color: "var(--text)",
                        fontSize: "12.5px",
                        cursor: "pointer",
                        width: "100%",
                      }}
                    >
                      {importOpen ? "Hide Import from folder" : "Import from folder…"}
                    </button>
                    {importOpen && (
                      <div
                        style={{
                          marginTop: "10px",
                          display: "flex",
                          flexDirection: "column",
                          gap: "8px",
                        }}
                      >
                        <p style={{ fontSize: "12px", color: "var(--text-tertiary)", margin: 0 }}>
                          Copies and packages the scene directly into your library folder.
                        </p>
                        <button
                          type="button"
                          onClick={async () => {
                            const folder = await pickDataRoot();
                            if (folder) setImportSource(folder);
                          }}
                          style={{
                            padding: "5px 8px",
                            textAlign: "left",
                            background: "var(--sunken)",
                            border: "1px solid var(--line-elevated)",
                            borderRadius: "5px",
                            color: "var(--text)",
                            fontSize: "12px",
                            cursor: "pointer",
                          }}
                        >
                          Scene source: {importSource || "Choose folder…"}
                        </button>
                        <button
                          type="button"
                          onClick={async () => {
                            const folder = await pickDataRoot();
                            if (folder) setImportDest(folder);
                          }}
                          style={{
                            padding: "5px 8px",
                            textAlign: "left",
                            background: "var(--sunken)",
                            border: "1px solid var(--line-elevated)",
                            borderRadius: "5px",
                            color: "var(--text)",
                            fontSize: "12px",
                            cursor: "pointer",
                          }}
                        >
                          Library dest: {importDest || "Default library"}
                        </button>
                        <button
                          type="button"
                          onClick={async () => {
                            const folder = await pickDataRoot();
                            if (folder) setImportMedia(folder);
                          }}
                          style={{
                            padding: "5px 8px",
                            textAlign: "left",
                            background: "var(--sunken)",
                            border: "1px solid var(--line-elevated)",
                            borderRadius: "5px",
                            color: "var(--text)",
                            fontSize: "12px",
                            cursor: "pointer",
                          }}
                        >
                          Media root: {importMedia || "optional"}
                        </button>
                        <button
                          type="button"
                          onClick={async () => {
                            const folder = await pickDataRoot();
                            if (folder) setImportGriffin(folder);
                          }}
                          style={{
                            padding: "5px 8px",
                            textAlign: "left",
                            background: "var(--sunken)",
                            border: "1px solid var(--line-elevated)",
                            borderRadius: "5px",
                            color: "var(--text)",
                            fontSize: "12px",
                            cursor: "pointer",
                          }}
                        >
                          Griffin root: {importGriffin || "optional"}
                        </button>
                        <label
                          style={{
                            fontSize: "12px",
                            color: "var(--text-secondary)",
                            display: "flex",
                            alignItems: "center",
                          }}
                        >
                          Images:
                          <select
                            aria-label="Image copy mode"
                            value={importImages}
                            onChange={(event) =>
                              setImportImages(event.target.value as ImportImages)
                            }
                            style={{
                              marginLeft: "8px",
                              background: "var(--sunken)",
                              color: "var(--text)",
                              border: "1px solid var(--line-elevated)",
                              borderRadius: "4px",
                              padding: "3px 6px",
                              fontSize: "12px",
                            }}
                          >
                            <option value="full">full</option>
                            <option value="preview">preview</option>
                            <option value="none">none</option>
                          </select>
                        </label>

                        <div
                          role="progressbar"
                          aria-valuemin={0}
                          aria-valuemax={100}
                          aria-valuenow={importPercent}
                          aria-label="Import progress"
                          style={{
                            height: "6px",
                            background: "var(--sunken)",
                            borderRadius: "3px",
                          }}
                        >
                          <div
                            style={{
                              width: `${importPercent}%`,
                              height: "100%",
                              background: "var(--accent)",
                              borderRadius: "3px",
                            }}
                          />
                        </div>
                        <p style={{ fontSize: "11.5px", color: "var(--text-tertiary)", margin: 0 }}>
                          {importNote}
                        </p>

                        <div style={{ display: "flex", gap: "8px", marginTop: "2px" }}>
                          <button
                            type="button"
                            onClick={() => void handleImport()}
                            disabled={importing || !importSource}
                            style={{
                              flex: 1,
                              padding: "5px 10px",
                              borderRadius: "5px",
                              border: "none",
                              background:
                                importing || !importSource ? "var(--sunken)" : "var(--accent)",
                              color:
                                importing || !importSource ? "var(--muted)" : "var(--accent-ink)",
                              fontWeight: 500,
                              cursor: importing || !importSource ? "not-allowed" : "pointer",
                              fontSize: "12px",
                            }}
                          >
                            {importing ? "Importing…" : "Start import"}
                          </button>
                          <button
                            type="button"
                            onClick={() => void cancelImport()}
                            disabled={!importing}
                            style={{
                              padding: "5px 10px",
                              borderRadius: "5px",
                              border: "1px solid var(--line-elevated)",
                              background: "transparent",
                              color: "var(--danger)",
                              cursor: !importing ? "not-allowed" : "pointer",
                              fontSize: "12px",
                            }}
                          >
                            Cancel
                          </button>
                        </div>
                      </div>
                    )}
                  </div>
                  </div>
                </section>

                {recentRoots.length > 0 ? (
                  <>
                    <div className="c-inspector-label" style={{ padding: "16px 24px 8px" }}>
                      Recent
                    </div>
                    <GridTable
                      label="Recent folders"
                      columns={recentColumns}
                      rows={recentRoots}
                      rowKey={(root) => root}
                      selectedKey={dataRoot || null}
                      onSelect={(root) => {
                        setDataRoot(root);
                        setError("");
                      }}
                      onActivate={(root) => void handleConnectLocal(root)}
                      rowHeight={34}
                    />
                  </>
                ) : null}
              </PageLayout>
            </div>
          </div>

          <div className="tab-panel" hidden={activeTab !== "remote"}>
            {visitedTabs.has("remote") ? <HpcWorkspace /> : null}
          </div>

          {error && (
            <div role="alert" style={{ padding: "16px 24px", maxWidth: "560px" }}>
              <PanelState
                kind="error"
                title={PANEL_DEFINITIONS.connect.error.title}
                description={PANEL_DEFINITIONS.connect.error.description}
                actionLabel={PANEL_DEFINITIONS.connect.error.actionLabel}
                onAction={() => void handlePickFolder()}
              />
            </div>
          )}
        </main>
      </div>

      <SettingsModal open={settingsOpen} onClose={() => setSettingsOpen(false)} />
    </div>
    </PageHeaderProvider>
  );
}
