// SPDX-License-Identifier: Apache-2.0
import test from "node:test";
import assert from "node:assert";
import { readFileSync } from "node:fs";
import {
  applyDiscovery,
  checksPassing,
  connectionWords,
  discoveredWalltime,
  emptyEntry,
  environmentLabel,
  formatBytes,
  gpuTypesFor,
  missingExplanations,
  groupPartitions,
  partitionNames,
  profileSummary,
  rememberVersionStatus,
  cardVersionStatus,
  reportSummary,
  schedulerLabel,
  scratchTemplateError,
  validateConnectionShape,
  validateDraft,
  type ClusterVersionStatus,
  type DetectionReport,
  type DiscoveredPartition,
} from "./hpc.ts";

const partitions: DiscoveredPartition[] = [
  {
    name: "gpu-a100",
    nodes: 8,
    state: "up",
    max_time: "2-00:00:00",
    gres: "gpu:a100:4",
    gpu_types: ["a100"],
  },
  {
    name: "main-cpu",
    nodes: 32,
    state: "up",
    max_time: "4:00:00",
    gres: null,
    gpu_types: [],
  },
];

function report(overrides: Partial<DetectionReport> = {}): DetectionReport {
  return {
    reachable: true,
    signed_in: true,
    scheduler: "slurm",
    scheduler_note: null,
    partitions,
    gpu_types: ["a100"],
    environment: {
      kind: "modules",
      modules: ["python/3.12"],
      interpreter: "/apps/python/3.12/bin/python",
      container_image: null,
      coperceive_command: ["/apps/coperceive/bin/coperceive"],
      wheelhouse: null,
      compute_has_internet: false,
    },
    discovered: {
      partitions,
      gpu_types: ["a100"],
      environment: {
        module_system: true,
        conda: null,
        virtualenv: null,
        python: "/usr/bin/python3",
        container_runtime: null,
        coperceive_path: "/apps/coperceive/bin/coperceive",
        coperceive_version: "0.4.0",
        scratch_candidates: ["/scratch/alice"],
      },
      checked_unix: 1,
    },
    scratch: {
      path: "/scratch/alice",
      writable: true,
      free_bytes: 500_000 * 1024,
      quota: null,
      detail: "Scratch folder is writable, with about 0.5 GB free.",
    },
    checks: [],
    ssh: {
      alias: "cluster-a",
      hostname: "cluster-a.example.org",
      user: "alice",
      port: 22,
      proxy_jump: null,
      proxy_command: null,
    },
    total_ms: 1200,
    ...overrides,
  };
}

test("empty profile carries no site default and no secrets", () => {
  const entry = emptyEntry("New server");
  const profile = entry.profile;
  assert.strictEqual(profile.scheduler, "none");
  assert.strictEqual(profile.defaults.partition, null);
  assert.strictEqual(profile.defaults.gres, null);
  assert.strictEqual(profile.environment.interpreter, null);
  assert.strictEqual(profile.environment.compute_has_internet, false);
  assert.strictEqual(profile.scratch_template, "");
  assert.strictEqual(profile.results_root, "");
  const serialised = JSON.stringify(entry).toLowerCase();
  for (const forbidden of ["password", "private_key", "token", "secret", "\"ps\""]) {
    assert.ok(!serialised.includes(forbidden), `must not contain ${forbidden}`);
  }
});

test("connection shape and save validation explain missing pieces", () => {
  const empty = emptyEntry("");
  const shapeErrors = validateConnectionShape(empty);
  assert.ok(shapeErrors.some((error) => error.includes("name")));
  assert.ok(shapeErrors.some((error) => error.includes("host")));
  assert.deepStrictEqual(validateConnectionShape(emptyEntry("Cluster")), [
    "Choose a host from ~/.ssh/config, or type a host name.",
  ]);

  const reachableShape = emptyEntry("Cluster");
  reachableShape.profile.ssh_alias = "cluster-a";
  assert.deepStrictEqual(validateConnectionShape(reachableShape), []);
  // Reaching the cluster does not need folders, but saving does.
  assert.ok(validateDraft(reachableShape).some((error) => error.includes("data folder")));
  assert.ok(validateDraft(reachableShape).some((error) => error.includes("scratch")));
  assert.ok(validateDraft(reachableShape).some((error) => error.includes("results folder")));

  const escaped = emptyEntry("Cluster");
  escaped.profile.ssh_alias = "cluster-a";
  escaped.profile.data_roots = ["/data/../../etc"];
  escaped.profile.scratch_template = "/scratch/alice";
  escaped.profile.results_root = "/data/results";
  assert.ok(validateDraft(escaped).some((error) => error.includes("..")));

  const resultsInScratch = emptyEntry("Cluster");
  resultsInScratch.profile.ssh_alias = "cluster-a";
  resultsInScratch.profile.data_roots = ["/data/scenes"];
  resultsInScratch.profile.scratch_template = "/scratch/$USER";
  resultsInScratch.profile.results_root = "/scratch/alice/results";
  assert.ok(validateDraft(resultsInScratch).some((error) => error.includes("shared storage")));

  const noPartitionOnSlurm = emptyEntry("Cluster");
  noPartitionOnSlurm.profile.ssh_alias = "cluster-a";
  noPartitionOnSlurm.profile.data_roots = ["/data/scenes"];
  noPartitionOnSlurm.profile.scratch_template = "/scratch/$USER";
  noPartitionOnSlurm.profile.scheduler = "none";
  noPartitionOnSlurm.profile.defaults.partition = "gpu-a100";
  assert.ok(validateDraft(noPartitionOnSlurm).some((error) => error.includes("scheduler")));

  const both = emptyEntry("Cluster");
  both.profile.ssh_alias = "cluster-a";
  both.profile.host = "typed.example.org";
  assert.ok(validateConnectionShape(both).some((error) => error.includes("not both")));
});

test("applyDiscovery fills blanks from detection without inventing site defaults", () => {
  const entry = emptyEntry("Cluster A");
  entry.profile.ssh_alias = "cluster-a";
  entry.profile.data_roots = ["/data/scenes"];
  entry.profile.scratch_template = "/scratch/$USER";
  const applied = applyDiscovery(entry, report());
  assert.strictEqual(applied.profile.scheduler, "slurm");
  assert.strictEqual(applied.profile.defaults.partition, "gpu-a100");
  assert.strictEqual(applied.profile.defaults.gres, null);
  assert.strictEqual(applied.profile.defaults.time_limit, "2-00:00:00");
  assert.strictEqual(applied.profile.defaults.memory, null);
  assert.strictEqual(applied.profile.defaults.cpus_per_task, null);
  assert.strictEqual(applied.profile.scratch_template, "/scratch/$USER");
  assert.strictEqual(applied.profile.environment.kind, "modules");
  assert.ok(applied.discovered);
  assert.ok(applied.ssh);
});

test("applyDiscovery keeps what the user chose", () => {
  const entry = emptyEntry("Cluster A");
  entry.profile.ssh_alias = "cluster-a";
  entry.profile.defaults.partition = "main-cpu";
  entry.profile.defaults.time_limit = "01:00:00";
  entry.profile.data_roots = ["/data/mine"];
  entry.profile.scratch_template = "/scratch/me";
  entry.profile.environment.kind = "venv";
  entry.profile.environment.interpreter = "/home/alice/venvs/coperceive/bin/python";
  const applied = applyDiscovery(entry, report());
  assert.strictEqual(applied.profile.data_roots[0], "/data/mine");
  assert.strictEqual(applied.profile.defaults.partition, "main-cpu");
  assert.strictEqual(applied.profile.defaults.time_limit, "01:00:00");
  assert.strictEqual(applied.profile.scratch_template, "/scratch/me");
  assert.strictEqual(applied.profile.environment.kind, "venv");
  assert.strictEqual(
    applied.profile.environment.interpreter,
    "/home/alice/venvs/coperceive/bin/python",
  );
});

test("partition and GPU choices come from discovery, not constants", () => {
  const entry = applyDiscovery(emptyEntry("Cluster A"), report());
  assert.deepStrictEqual(partitionNames(entry), ["gpu-a100", "main-cpu"]);
  assert.deepStrictEqual(gpuTypesFor(entry, "gpu-a100"), ["a100"]);
  assert.deepStrictEqual(gpuTypesFor(entry, "main-cpu"), []);
  assert.deepStrictEqual(gpuTypesFor(entry, null), ["a100"]);
});

test("summaries are truthful and explain missing things in plain words", () => {
  const base = emptyEntry("Cluster A");
  base.profile.ssh_alias = "cluster-a";
  const entry = applyDiscovery(base, report());
  assert.ok(profileSummary(entry).includes("ssh cluster-a"));
  assert.ok(profileSummary(entry).includes("Slurm"));
  assert.ok(!profileSummary(entry).toLowerCase().includes("university"));
  assert.ok(reportSummary(report()).includes("Slurm"));
  assert.ok(reportSummary(null).includes("Not tested"));

  const offline = report({ reachable: false, signed_in: false, partitions: [] });
  const notes = missingExplanations(offline);
  assert.ok(notes.some((note) => note.includes("VPN")));
  assert.ok(!notes.join(" ").toLowerCase().includes("university"));

  const lockedReport = report({ signed_in: false });
  assert.ok(missingExplanations(lockedReport).some((note) => note.includes("ssh-add")));

  const filesOnly = report({ scheduler: "none", partitions: [], scheduler_note: "No scheduler was found on this server." });
  assert.ok(missingExplanations(filesOnly).some((note) => note.includes("No scheduler")));

  // A scratch folder the login node does not have is no folder "Coperceive could not write to".
  const scratch = { path: "/local/$SLURM_JOB_ID", writable: false, free_bytes: null, quota: null, detail: "" };
  const refused = (note: string) => note.includes("could not write to the scratch folder");
  assert.ok(missingExplanations(report({ scratch })).some(refused));
  const absent = report({ scratch: { ...scratch, not_checked: true } });
  assert.ok(!missingExplanations(absent).some(refused));
  assert.ok(reportSummary(absent).includes("scratch not checked"));
  // Nor is its row a failure of the connection test: the server's card and the lab import.
  const row = (name: string, ok: boolean, not_checked = false) => ({
    name, label: `Label ${name}`, ok, not_checked, duration_ms: 1, detail: `Detail ${name}.`, hint: null,
  });
  const signedIn = row("sign-in", true);
  const unlooked = row("scratch", true, true);
  const said = [[signedIn], [signedIn, unlooked], [signedIn, unlooked, row("a", false)]].map((checks) => [
    connectionWords({ checks }),
    checksPassing({ checks }),
  ]);
  assert.deepStrictEqual(said, [
    ["Connection works.", "1 of 1 checks passing"],
    ["Connection works. Not checked: Label scratch.", "1 of 2 checks passing, 1 not checked"],
    ["Detail a.", "1 of 3 checks passing, 1 not checked"],
  ]);

  assert.strictEqual(schedulerLabel("none"), "No scheduler (files only)");
  assert.strictEqual(environmentLabel("container"), "Container (Apptainer/Singularity)");
  assert.strictEqual(formatBytes(1024 ** 3), "1.0 GB");
  assert.strictEqual(formatBytes(null), "unknown");
});

test("the HPC tab source has no site-specific values or false connection claim", () => {
  const source = readFileSync(new URL("./hpc.ts", import.meta.url), "utf8").toLowerCase();
  for (const forbidden of ["university", "utwente", "hpc-node", "\"ps\"", "hpc-head"]) {
    assert.ok(!source.includes(forbidden), `hpc.ts must not contain ${forbidden}`);
  }
  assert.ok(!source.includes("cloud gpu partitions"));
});

test("partitions are grouped one chip per name with GPU types inside", () => {
  const groups = groupPartitions([
    { name: "main-cpu", nodes: 8, state: "up", max_time: "4:00:00", gres: "gpu:a100:2", gpu_types: ["a100"] },
    { name: "main-cpu", nodes: 4, state: "up", max_time: null, gres: "gpu:h100:1", gpu_types: ["h100"] },
    { name: "cpu", nodes: 32, state: "down", max_time: null, gres: null, gpu_types: [] },
  ]);
  assert.strictEqual(groups.length, 2);
  assert.deepStrictEqual(groups[0].gpuTypes, ["a100", "h100"]);
  assert.strictEqual(groups[0].nodes, 12);
  assert.strictEqual(groups[1].down, true);
  assert.deepStrictEqual(groups[1].gpuTypes, []);
});

test("a kind-none cluster with infinite walltimes saves after detection, no manual edits", () => {
  // The real cluster login shape: Slurm, every partition reports max_time "infinite",
  // detection finds coperceive only through the interpreter the user typed first.
  const interpreter = "/home/alice/coperceive-app/.venv/bin/python";
  const infinitePartitions: DiscoveredPartition[] = [
    { name: "main-cpu", nodes: 50, state: "up", max_time: "infinite", gres: null, gpu_types: [] },
    { name: "gpu-a100", nodes: 10, state: "up", max_time: "infinite", gres: "gpu:a100:2", gpu_types: ["a100"] },
  ];
  const cluster = report({
    scheduler: "slurm",
    partitions: infinitePartitions,
    gpu_types: ["a100"],
    environment: {
      kind: "none",
      modules: [],
      // Detection sees plain python3; the user typed the venv interpreter.
      interpreter: "/usr/bin/python3",
      container_image: null,
      coperceive_command: ["coperceive"],
      wheelhouse: null,
      compute_has_internet: false,
    },
    discovered: {
      partitions: infinitePartitions,
      gpu_types: ["a100"],
      environment: {
        module_system: false,
        conda: null,
        virtualenv: interpreter,
        python: interpreter,
        container_runtime: null,
        coperceive_path: null,
        coperceive_version: "0.0.0",
        scratch_candidates: ["/local/alice"],
      },
      checked_unix: 1,
    },
    scratch: { path: "/local/alice", writable: true, free_bytes: null, quota: null, detail: "" },
  });

  const entry = emptyEntry("cluster-login");
  entry.profile.ssh_alias = "cluster-login";
  // The user types the interpreter BEFORE pressing "Use detected settings".
  entry.profile.environment.interpreter = interpreter;
  entry.profile.data_roots = ["/home/alice/data"];
  entry.profile.scratch_template = "/local/alice";
  entry.profile.results_root = "/home/alice/results";

  const applied = applyDiscovery(entry, cluster);
  assert.strictEqual(applied.profile.defaults.time_limit, null);
  assert.deepStrictEqual(applied.profile.environment.coperceive_command, [
    interpreter,
    "-m",
    "coperceive",
  ]);
  assert.deepStrictEqual(validateDraft(applied), []);
  assert.strictEqual(discoveredWalltime("infinite"), null);
  assert.strictEqual(discoveredWalltime("UNLIMITED"), null);
  assert.strictEqual(discoveredWalltime("02:30:00"), "02:30:00");
});

test("scratch templates reject shell syntax but keep the known tokens", () => {
  for (const good of [
    "/scratch/$USER/$SLURM_JOB_ID",
    "/scratch/${USER}/${SLURM_JOB_ID}/work",
    "/local/alice",
  ]) {
    assert.strictEqual(scratchTemplateError(good), null);
  }
  for (const bad of ['/scratch/$USER/"quoted"', "/scratch/$(id)", "/scratch/$OTHER", "/scratch/a b"]) {
    assert.notStrictEqual(scratchTemplateError(bad), null, bad);
  }
  const error = scratchTemplateError("/scratch/$(id)");
  assert.ok(error?.includes("scratch folder"));
});

test("a background version read never replaces a status a Test already stored", () => {
  const status = (verdict: ClusterVersionStatus["verdict"], found: string | null): ClusterVersionStatus => ({
    verdict,
    found,
    appVersion: "0.1.3",
    install: { kind: "pip_git", location: "<data-root>/env", gitCommit: null, gitRef: null },
    update: "<python> -m pip install --upgrade 'git+<repo-url>@v0.1.3'",
    updateNote: null,
    message: verdict === "same" ? null : `The cluster's coperceive is ${found ?? "unreadable"}.`,
  });
  const stale = status("older", "0.1.1");
  const tested = status("same", "0.1.3");
  // Nothing stored yet: the background read is kept.
  assert.deepStrictEqual(rememberVersionStatus({}, "profile-1", stale), { "profile-1": stale });
  // Test finished first: its fresher status stays.
  const afterTest = { "profile-1": tested };
  assert.strictEqual(rememberVersionStatus(afterTest, "profile-1", stale), afterTest);
  // A Test that stored null (no status from that build) is also kept.
  const afterNullTest = { "profile-1": null };
  assert.strictEqual(rememberVersionStatus(afterNullTest, "profile-1", stale), afterNullTest);
  // Other servers are untouched.
  assert.deepStrictEqual(rememberVersionStatus(afterTest, "profile-2", stale), { "profile-1": tested, "profile-2": stale });
});

test("the server card shows the freshest version status, not its older card Test", () => {
  const status = (verdict: ClusterVersionStatus["verdict"], found: string | null): ClusterVersionStatus => ({
    verdict,
    found,
    appVersion: "0.1.3",
    install: { kind: "pip_git", location: "<data-root>/env", gitCommit: null, gitRef: null },
    update: "<python> -m pip install --upgrade 'git+<repo-url>@v0.1.3'",
    updateNote: null,
    message: verdict === "same" ? null : `The cluster's coperceive is ${found ?? "unreadable"}.`,
  });
  const older = status("older", "0.1.1");
  const same = status("same", "0.1.3");
  const cardReport = { cluster_version: older } as unknown as DetectionReport;
  // The card's Test said older; a later Test from the editor stored same: the card shows same.
  assert.strictEqual(cardVersionStatus({ "profile-1": same }, "profile-1", cardReport), same);
  // A stored null is fresher than the card report too.
  assert.strictEqual(cardVersionStatus({ "profile-1": null }, "profile-1", cardReport), null);
  // Nothing stored for this server: the card report's status.
  assert.strictEqual(cardVersionStatus({ "profile-2": same }, "profile-1", cardReport), older);
  assert.strictEqual(cardVersionStatus({}, "profile-1", undefined), null);
  assert.strictEqual(cardVersionStatus({ "profile-1": same }, null, cardReport), older);
});
