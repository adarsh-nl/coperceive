// SPDX-License-Identifier: Apache-2.0
/** The HPC workspace: saved servers, dataset view, and the evaluation and experiment run-plan panels. */
import { useEffect, useState } from "react";
import HpcServers from "./HpcServers";
import NewEvaluation from "./NewEvaluation";
import NewExperiment from "./NewExperiment";
import { EXPERIMENT_BUILDER_EVENT } from "./experimentBuilderFlag";
import RunHistory from "./RunHistory";
import SweepArray from "./SweepArray";
import Training from "./Training";
import DatasetView, { type SubmittedJob } from "./hpc/DatasetView";
import type { ServerEntry } from "./hpc";
import {
  lastClusterDataset,
  openableDetectDocument,
  rememberClusterDataset,
  type ClusterDetectDocument,
  type ClusterIndexDocument,
  type ClusterSceneStatusEntry,
} from "./clusterDatasets";
import { listServerProfiles } from "./local";

export type WorkspaceTab = "servers" | "evaluation" | "experiment" | "history" | "sweeps" | "training" | "dataset";

export interface ActiveDatasetPayload {
  profile: ServerEntry;
  dataset: ClusterDetectDocument;
  useNewView?: boolean;
  indexDoc?: ClusterIndexDocument | null;
  statuses?: ClusterSceneStatusEntry[];
  submittedJobs?: SubmittedJob[];
  cacheRoot?: string;
  selectedSceneId?: string;
}

export default function HpcWorkspace() {
  const [tab, setTab] = useState<WorkspaceTab>(() => {
    if (typeof window !== "undefined") {
      try {
        if (sessionStorage.getItem("coperceive-hpc-tab") === "evaluation") {
          sessionStorage.removeItem("coperceive-hpc-tab");
          return "evaluation";
        }
      } catch {}
      if (window.location.hash.includes("evaluation")) {
        return "evaluation";
      }
    }
    return "servers";
  });

  const [activeDatasetData, setActiveDatasetData] = useState<ActiveDatasetPayload | null>(null);
  // Sections stay mounted once shown, so an open dataset, its scroll and
  // filters survive switching sections (and the app's own tabs).
  const [visited, setVisited] = useState<ReadonlySet<WorkspaceTab>>(() => new Set([tab]));
  useEffect(() => {
    setVisited((current) => (current.has(tab) ? current : new Set([...current, tab])));
  }, [tab]);

  useEffect(() => {
    window.dispatchEvent(
      new CustomEvent("coperceive-hpc-state", {
        detail: { tab, activeDataset: activeDatasetData },
      }),
    );
  }, [tab, activeDatasetData]);

  // Reopen the dataset that was open before the app restarted.
  useEffect(() => {
    let cancelled = false;
    void (async () => {
      try {
        const last = await lastClusterDataset();
        if (!last || cancelled) return;
        const profile = (await listServerProfiles()).find((entry) => entry.id === last.profile_id);
        if (!profile || cancelled) return;
        setActiveDatasetData((current) => current ?? { profile, dataset: last.dataset });
        setTab((current) => (current === "servers" ? "dataset" : current));
      } catch {
        // Nothing to reopen.
      }
    })();
    return () => {
      cancelled = true;
    };
  }, []);

  useEffect(() => {
    const handleOpenEval = () => {
      setTab("evaluation");
    };
    const handleSelectSection = (event: Event) => {
      const custom = event as CustomEvent<{ tab?: WorkspaceTab }>;
      if (custom.detail?.tab) {
        setTab(custom.detail.tab);
      }
    };
    const handleOpenDataset = (event: Event) => {
      const customEvent = event as CustomEvent<ActiveDatasetPayload>;
      const detail = customEvent.detail;
      // A folder whose check failed or was still running must not open: its
      // "scene_count" and raw root are not what the sidebar would then show.
      if (!detail || !openableDetectDocument(detail.dataset)) return;
      setActiveDatasetData(detail);
      setTab("dataset");
      if (!detail.indexDoc) {
        void rememberClusterDataset(detail.profile.id, detail.dataset).catch(() => undefined);
      }
    };
    // The experiment builder turned off while New experiment is shown: New evaluation instead.
    const handleBuilder = (event: Event) => {
      if ((event as CustomEvent<boolean>).detail !== true) setTab((tab) => (tab === "experiment" ? "evaluation" : tab));
    };
    window.addEventListener("coperceive-open-evaluation", handleOpenEval);
    window.addEventListener("coperceive-hpc-section", handleSelectSection);
    window.addEventListener(EXPERIMENT_BUILDER_EVENT, handleBuilder);
    window.addEventListener("coperceive-open-dataset", handleOpenDataset);
    return () => {
      window.removeEventListener("coperceive-open-evaluation", handleOpenEval);
      window.removeEventListener("coperceive-hpc-section", handleSelectSection);
      window.removeEventListener(EXPERIMENT_BUILDER_EVENT, handleBuilder);
      window.removeEventListener("coperceive-open-dataset", handleOpenDataset);
    };
  }, []);

  const handleCloseDataset = () => {
    if (activeDatasetData) {
      void rememberClusterDataset(activeDatasetData.profile.id, null).catch(() => undefined);
    }
    setActiveDatasetData(null);
    setTab("servers");
  };

  return (
    <div style={{ minHeight: "100%", flex: 1, display: "flex", flexDirection: "column" }}>
      <div className="c-hpc-tab" hidden={tab !== "servers"}>{visited.has("servers") ? <HpcServers /> : null}</div>
      <div className="c-hpc-tab" hidden={tab !== "dataset"}>
        {activeDatasetData ? (
          <DatasetView
            key={`${activeDatasetData.profile.id}|${activeDatasetData.dataset.path}|${activeDatasetData.dataset.split ?? ""}`}
            profile={activeDatasetData.profile}
            dataset={activeDatasetData.dataset}
            onBack={() => setTab("servers")}
            onClose={handleCloseDataset}
            initialIndexDoc={activeDatasetData.indexDoc ?? null}
            initialStatuses={activeDatasetData.statuses}
            initialSubmittedJobs={activeDatasetData.submittedJobs}
            initialCacheRoot={activeDatasetData.cacheRoot}
            initialSelectedSceneId={activeDatasetData.selectedSceneId}
          />
        ) : null}
      </div>
      <div className="c-hpc-tab" hidden={tab !== "evaluation"}>{visited.has("evaluation") ? <NewEvaluation /> : null}</div>
      <div className="c-hpc-tab" hidden={tab !== "experiment"}>{visited.has("experiment") ? <NewExperiment /> : null}</div>
      <div className="c-hpc-tab" hidden={tab !== "history"}>{visited.has("history") ? <RunHistory /> : null}</div>
      <div className="c-hpc-tab" hidden={tab !== "sweeps"}>{visited.has("sweeps") ? <SweepArray shown={tab === "sweeps"} /> : null}</div>
      <div className="c-hpc-tab" hidden={tab !== "training"}>{visited.has("training") ? <Training /> : null}</div>
    </div>
  );
}
