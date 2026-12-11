#!/usr/bin/env bash
# SPDX-License-Identifier: Apache-2.0
#
# Fake ssh used by the HPC portability tests (Rust unit tests and the CI
# packaged-app e2e step). It never touches a network: it answers from committed
# cluster fixtures so the same detection flow is exercised for several profile
# shapes, including a ProxyJump alias and a server without a scheduler.
#
# Usage is the real ssh shape: fake_ssh.sh <ssh options> <destination> <command>
set -u

all_args="$*"
remote="${!#:-}"

log_command() {
    if [ -n "${FAKE_SSH_LOG:-}" ]; then
        printf '%s\n' "$1" >> "${FAKE_SSH_LOG}"
    fi
}


# Invalid JSON injection (the output looks like it may hold a token).
if [[ "${all_args}" == *"--fail-json"* ]]; then
    echo '{"status": "running", "token": "supersecret-token-value", broken'
    exit 0
fi

# Error injection tests
if [[ "${all_args}" == *"--fail-unreachable"* ]]; then
    echo "ssh: connect to host hpc-test port 22: No route to host" >&2
    exit 255
fi

if [[ "${all_args}" == *"--fail-auth"* ]]; then
    echo "Permission denied (publickey)." >&2
    exit 255
fi

# Tunnel invocation
if [[ "${all_args}" == *"-N -L"* ]]; then
    while true; do
        sleep 1
    done
    exit 0
fi

# Remote session management
case "${all_args}" in
    *"coperceive remote start"*)
        log_command "${remote}"
        if [[ "${all_args}" == *"--root /queued"* ]]; then
            echo '{"status": "pending", "state": "PENDING", "reason": "Priority", "uuid": "test-queued", "job_id": 5560, "token": "tokq"}'
        elif [[ "${all_args}" == *"--root /slow-session"* ]]; then
            echo '{"status": "pending", "state": "PENDING", "reason": "Resources", "uuid": "test-slow", "job_id": 5570, "token": "toks"}'
        elif [[ "${all_args}" == *"--root /stuck"* ]]; then
            echo '{"status": "pending", "state": "PENDING", "reason": "ReqNodeNotAvail", "uuid": "test-pending", "job_id": 5556, "token": "tokp"}'
        else
            echo '{"status": "running", "uuid": "test-uuid-99", "job_id": 5555, "node": "hpc-node11", "ip": "10.20.240.48", "port": 52657, "token": "tok12345"}'
        fi
        exit 0
        ;;
    *"coperceive remote status"*)
        if [[ "${all_args}" == *"test-slow"* && "${all_args}" != *"--job-id"* ]]; then
            printf '%s\n' '{' '  "status": "stopped",' '  "state": "RUNNING",' '  "stopped_reason": "unknown",' '  "uuid": "test-slow",' '  "job_id": 5570,' '  "healthy": false' '}'
        elif [[ "${all_args}" == *"test-slow"* ]]; then
            echo '{"status": "running", "state": "RUNNING", "uuid": "test-slow", "job_id": 5570, "node": "hpc-node3", "ip": "10.20.240.50", "port": 52700, "healthy": true}'
        elif [[ "${all_args}" == *"test-pending"* ]]; then
            echo '{"status": "pending", "state": "PENDING", "uuid": "test-pending", "job_id": 5556, "reason": "ReqNodeNotAvail"}'
        elif [[ "${all_args}" == *"test-timeout"* ]]; then
            echo '{"status": "stopped", "state": "TIMEOUT", "stopped_reason": "timeout", "uuid": "test-timeout", "job_id": 5557, "last_heartbeat_age_s": 650.0}'
        else
            echo '{"status": "running", "state": "RUNNING", "uuid": "test-uuid-99", "job_id": 5555, "node": "hpc-node11", "ip": "10.20.240.48", "port": 52657, "healthy": true, "last_heartbeat_age_s": 12.5}'
        fi
        exit 0
        ;;
    *"coperceive remote stop"*)
        log_command "${remote}"
        echo '{"status": "stopped", "uuid": "test-uuid-99", "job_id": 5555, "cancelled": true}'
        exit 0
        ;;
    *"coperceive remote heartbeat"*)
        echo '{"status": "ok", "uuid": "test-uuid-99", "timestamp": 1792500000.0}'
        exit 0
        ;;
    *"coperceive remote token"*)
        echo '{"status": "running", "token": "tok-reattach-99"}'
        exit 0
        ;;
    *"coperceive remote list"*)
        echo '{"sessions": [{"uuid": "test-uuid-99", "job_id": 5555, "state": "RUNNING", "ip": "10.20.240.48", "port": 52657, "is_orphan": false}]}'
        exit 0
        ;;
esac

# The packaged-app e2e sets this so a regression back to bare `coperceive`
# (ignoring the saved venv argv) fails loudly instead of being silently accepted.
if [ "${COPERCEIVE_E2E_REQUIRE_PREFIX:-}" = "1" ]; then
    case "${remote}" in
        "coperceive"|"coperceive "*)
            echo "fake_ssh: bare coperceive is not on PATH; use the saved argv" >&2
            exit 127
            ;;
    esac
fi

# Optional simulated remote filesystem for the "New evaluation" plan flow.
# Paths in the plan fixtures are absolute on the cluster; here they map under
# $FAKE_REMOTE_ROOT so the packaged-app e2e can inspect what was written.
map_remote() {
    if [ -z "${FAKE_REMOTE_ROOT:-}" ]; then
        return 1
    fi
    printf '%s%s' "${FAKE_REMOTE_ROOT}" "$1"
}

# The remote command ends with `sh '<path>'` or `sh '<path1>' '<path2>'`;
# take everything after the final " sh " and unquote it (fixture paths are plain).
quoted_last() {
    local rest="${1##* sh }"
    printf '%s' "${rest}" | sed "s/^'//; s/'\$//"
}

quoted_pair() {
    local rest="${1##* sh }"
    printf '%s' "${rest}" | sed -E "s/^'?([^' ]+)'? '?([^' ]+)'?\$/\1|\2/"
}


case "${all_args}" in
    *"-G cluster-a"*)
        printf 'host cluster-a\nuser alice\nhostname cluster-a.example.org\nport 22\nproxyjump none\nproxycommand none\nidentityfile ~/.ssh/id_ed25519\n'
        exit 0
        ;;
    *"-G cluster-b"*)
        printf 'host cluster-b\nuser bob\nhostname cluster-b.internal.example.org\nport 22\nproxyjump jump.example.org\nproxycommand none\n'
        exit 0
        ;;
    *"-G cluster-none"*)
        printf 'host cluster-none\nuser carol\nhostname cluster-none.example.org\nport 2222\nproxyjump none\nproxycommand none\n'
        exit 0
        ;;
    *"-G cluster-save"*)
        printf 'host cluster-save\nuser dana\nhostname cluster-save.example.org\nport 22\nproxyjump none\nproxycommand none\n'
        exit 0
        ;;
esac

case "${remote}" in
    *unreachable*)
        # Failure injection: the alias "unreachable" is not reachable.
        echo "ssh: connect to host cluster-x.example.org port 22: No route to host" >&2
        exit 255
        ;;
    *"Permission denied"*)
        echo "alice@cluster-a.example.org: Permission denied (publickey)." >&2
        exit 255
        ;;
esac

case "$*" in
    *"unreachable"*)
        echo "ssh: connect to host cluster-x.example.org port 22: No route to host" >&2
        exit 255
        ;;
    *"-G locked"*)
        # ssh -G never fails for a locked host; detection reaches it, then auth fails.
        printf 'host locked\nuser alice\nhostname cluster-a.example.org\nport 22\nproxyjump none\nproxycommand none\n'
        exit 0
        ;;
    *"locked"*)
        echo "alice@cluster-a.example.org: Permission denied (publickey)." >&2
        exit 255
        ;;
    *"-G "*)
        printf 'host unknown\nuser alice\nhostname unknown.example.org\nport 22\nproxyjump none\nproxycommand none\n'
        exit 0
        ;;
esac

# The version-check aliases `cluster-a-same`, `cluster-a-older` and
# `cluster-a-garbled` answer like cluster-a except for coperceive's version
# (the Rust tests compare it with an app version of 0.1.3).
capabilities_reply() {
    # $1: the version `capabilities` reports; $2: the first line of `--version`.
    printf '{"schema": "coperceive-capabilities-1", "version": "%s", "capabilities": ["cluster-datasets-2", "cluster-datasets-3", "cluster-datasets-4", "cluster-datasets-5"]}\n' "$1"
    printf 'VERSION=%s\n' "$2"
}

case "${remote}" in
    *"coperceive --version"*)
        case "${all_args}" in
            *cluster-a-same*) echo "coperceive 0.1.3" ;;
            *cluster-a-older*) echo "coperceive 0.1.1" ;;
            *cluster-a*) echo "coperceive 0.4.0" ;;
            *cluster-b*) echo "coperceive 0.4.1" ;;
            # cluster-save-gone: cluster-save after its coperceive was removed.
            *cluster-save-gone*) ;;
            *cluster-save*) echo "coperceive 0.0.0" ;;
            *) echo "coperceive 0.0.0" ;;
        esac
        exit 0
        ;;
    true)
        exit 0
        ;;
    *"coperceive-check:scheduler"*)
        case "${all_args}" in
            *cluster-b*|*cluster-a*|*cluster-save*) echo slurm ;;
            *) echo none ;;
        esac
        exit 0
        ;;
    *"coperceive-check:sinfo"*)
        case "${all_args}" in
            *cluster-a*)
                printf 'gpu-a100*|up|2-00:00:00|8|gpu:a100:4\nmain-cpu|up|4:00:00|32|(null)\n'
                ;;
            *cluster-b*)
                printf 'main-cpu*|up|2-00:00:00|64|(null)\ngpu-h100|up|1-00:00:00|32|gpu:h100:2\n'
                ;;
            *cluster-save*)
                printf 'main-cpu*|up|infinite|50|(null)\ngpu-a100|up|infinite|10|gpu:a100:2\n'
                ;;
            *)
                printf ''
                ;;
        esac
        exit 0
        ;;
    *"coperceive-check:environment"*)
        case "${all_args}" in
            *cluster-a*)
                cat <<'EOF'
MODULE=
LMOD=
CONDA=
CONDA_ENV=
VIRTUAL_ENV=/home/alice/venvs/coperceive
PYTHON=/home/alice/venvs/coperceive/bin/python
APPTAINER=
SINGULARITY=
COPERCEIVE=/home/alice/venvs/coperceive/bin/coperceive
SCRATCH=/scratch/alice
WORK=
TMPDIR=/tmp
HOME=/home/alice
EOF
                ;;
            *cluster-save*)
                cat <<'EOF'
MODULE=
LMOD=
CONDA=
CONDA_ENV=
VIRTUAL_ENV=
PYTHON=/usr/bin/python3
APPTAINER=
SINGULARITY=
COPERCEIVE=
SCRATCH=
WORK=
TMPDIR=/tmp
HOME=/home/dana
EOF
                ;;
            *cluster-b*)
                cat <<'EOF'
MODULE=/usr/share/lmod/lmod/libexec/lmod
LMOD=/usr/share/lmod/lmod/libexec/lmod
CONDA=
CONDA_ENV=
VIRTUAL_ENV=
PYTHON=/usr/bin/python3
APPTAINER=
SINGULARITY=
COPERCEIVE=/apps/coperceive/bin/coperceive
SCRATCH=
WORK=/work/alice
TMPDIR=/tmp
HOME=/home/bob
EOF
                ;;
            *)
                cat <<'EOF'
MODULE=
LMOD=
CONDA=
CONDA_ENV=
VIRTUAL_ENV=
PYTHON=/usr/bin/python3
APPTAINER=
SINGULARITY=
COPERCEIVE=
SCRATCH=
WORK=
TMPDIR=/tmp
HOME=/home/carol
EOF
                ;;
        esac
        exit 0
        ;;
    *"coperceive-check:capabilities"*)
        # The probe script's output: the capabilities line (these builds have
        # no install block and run a bare command or an interpreter outside
        # this fake, so no LOCATION lines), then the --version line.
        case "${all_args}" in
            *cluster-a-same*) capabilities_reply 0.1.3 "coperceive 0.1.3" ;;
            *cluster-a-older*) capabilities_reply 0.1.1 "coperceive 0.1.1" ;;
            *cluster-a-garbled*) capabilities_reply garbled "coperceive: error: unreadable version" ;;
            *cluster-a*) capabilities_reply 0.4.0 "coperceive 0.4.0" ;;
            *cluster-b*) capabilities_reply 0.4.1 "coperceive 0.4.1" ;;
            *cluster-save*) capabilities_reply 0.0.0 "coperceive 0.0.0" ;;
            *) exit 127 ;;
        esac
        exit 0
        ;;
    *"coperceive-check:coperceive-version"*)
        case "${all_args}" in
            *cluster-a*) echo "coperceive 0.4.0" ;;
            *cluster-b*) echo "coperceive 0.4.1" ;;
            *cluster-save-gone*) exit 1 ;;
            *cluster-save*) echo "coperceive 0.0.0" ;;
            *) exit 1 ;;
        esac
        exit 0
        ;;
    *"coperceive-check:scratch"*)
        case "${all_args}" in
            *"/scratch/alice"*)
                printf 'WRITABLE\n/dev/sdb1 1024 10 500000 1%% /scratch\nDisk quotas for user alice (uid 1001):\n     Filesystem  blocks   quota   limit   grace   files   quota   limit   grace\n'
                ;;
            *"/local/alice"*)
                printf 'NOT_WRITABLE\n'
                ;;
            *"/work/alice"*)
                printf 'WRITABLE\n/dev/sdc1 1024 20 250000 1%% /work\n'
                ;;
            *"/tmp"*)
                printf 'WRITABLE\n/dev/sda1 1024 100 100000 1%% /\n'
                ;;
            *)
                printf 'NOT_WRITABLE\n'
                ;;
        esac
        exit 0
        ;;
esac

case "${remote}" in
    *"coperceive-check:plan-path"*)
        log_command "plan-path ${remote}"
        if [ -z "${FAKE_REMOTE_ROOT:-}" ]; then
            echo "fake_ssh: no FAKE_REMOTE_ROOT" >&2
            exit 1
        fi
        path=$(quoted_last "${remote}")
        local_path=$(map_remote "${path}")
        if [ ! -e "${local_path}" ]; then
            printf 'EXISTS=0\nREADABLE=0\nEXEC=0\n'
            exit 0
        fi
        sha=""
        if [ -f "${local_path}" ]; then
            sha=$(sha256sum < "${local_path}" 2>/dev/null | awk '{print $1}' | tr -dc 'a-f0-9A-F')
            if [ -z "${sha}" ]; then
                sha=$(shasum -a 256 < "${local_path}" 2>/dev/null | awk '{print $1}' | tr -dc 'a-f0-9A-F')
            fi
        fi
        exec_flag=0
        if [ -x "${local_path}" ]; then exec_flag=1; fi
        dir_flag=0
        if [ -d "${local_path}" ]; then dir_flag=1; fi
        printf 'EXISTS=1\nREADABLE=1\nEXEC=%s\nISDIR=%s\nREALPATH=%s\nSHA256=%s\n' \
            "${exec_flag}" "${dir_flag}" "${path}" "${sha}"
        exit 0
        ;;
    *"coperceive-check:plan-folders"*)
        log_command "plan-folders ${remote}"
        if [ -z "${FAKE_REMOTE_ROOT:-}" ]; then
            echo "fake_ssh: no FAKE_REMOTE_ROOT" >&2
            exit 1
        fi
        pair=$(quoted_pair "${remote}")
        results=$(printf '%s' "${pair}" | cut -d'|' -f2)
        results_ok=0
        if [ -d "$(map_remote "${results}")" ]; then results_ok=1; fi
        printf 'SCRATCH_OK=1\nRESULTS_OK=%s\n' "${results_ok}"
        exit 0
        ;;
    *"coperceive-check:plan-read"*)
        log_command "plan-read ${remote}"
        path=$(quoted_last "${remote}")
        local_path=$(map_remote "${path}") || { echo "fake_ssh: no FAKE_REMOTE_ROOT" >&2; exit 1; }
        if [ ! -f "${local_path}" ]; then
            echo "cat: ${path}: No such file or directory" >&2
            exit 1
        fi
        cat "${local_path}"
        exit 0
        ;;
    *"coperceive-check:plan-write"*)
        log_command "plan-write ${remote}"
        path=$(quoted_last "${remote}")
        local_path=$(map_remote "${path}") || { echo "fake_ssh: no FAKE_REMOTE_ROOT" >&2; exit 1; }
        mkdir -p "$(dirname "${local_path}")"
        cat > "${local_path}.tmp"
        chmod 600 "${local_path}.tmp"
        mv "${local_path}.tmp" "${local_path}"
        echo "wrote ${path}"
        exit 0
        ;;
    *"coperceive-check:plan-env"*)
        log_command "plan-env"
        cat <<'EOF'
MODULE=/usr/share/lmod/lmod/libexec/lmod
LMOD=/usr/share/lmod/lmod/libexec/lmod
APPTAINER=/usr/bin/apptainer
SINGULARITY=
PYTHON3=/usr/bin/python3
COPERCEIVE=/apps/coperceive/bin/coperceive
HOME=/home/bob
EOF
        exit 0
        ;;
    *"coperceive-check:model-list"*)
        log_command "model-list"
        printf 'griffin  entry-point  /data/code/griffin/manifest.yaml\n'
        exit 0
        ;;
esac

# --- Browse: `coperceive remote scan` -------------------------------------
# Metadata-only listings for the committed cluster fixtures. The scan bounds
# (depth/entries/time) are exercised by the Rust and Python unit tests; here the
# fake answers with the same JSON shape, including one truncated listing and one
# refused path so the UI's plain-language messages are covered end to end.
#
# Targets are matched on `--root R --path P`, so the depth-limited scan, the
# old-build `--depth 1` listing and the one-level `--shallow --progress-json`
# listing all get the same document. With `--progress-json` it arrives as the
# NDJSON envelope of coperceive/progress_json.py: `started`, `listing`, then one
# `result` line. Test-only targets under `--root /data/scenes`: `--path slow`
# (start-up lines 0.3 s apart, then a listing), `--path stuck` (started, then
# silence); `--root /data/old` is a build without `--shallow`/`--progress-json`.
scan_reply() {
    # $1: exit code; the document on stdin.
    local document listing_path
    document="$(cat)"
    if [[ "${remote}" == *"--progress-json"* ]]; then
        listing_path="$(printf '%s\n' "${document}" | sed -n 's/^  "path": "\(.*\)",$/\1/p' | head -n 1)"
        printf '%s\n' '{"schema":"coperceive-progress-1","event":"started"}'
        printf '{"schema":"coperceive-progress-1","event":"listing","path":"%s"}\n' "${listing_path}"
        printf '{"schema":"coperceive-progress-1","event":"result","document":%s}\n' \
            "$(printf '%s' "${document}" | tr -d '\n')"
    else
        printf '%s\n' "${document}"
    fi
    exit "$1"
}

case "${remote}" in
    *"coperceive remote scan"*)
        case "${remote}" in
            *"--root /data/old"*"--progress-json"*|*"--root /data/old"*"--shallow"*)
                echo "usage: coperceive [-h] [--version] {schema,serve,dataset,remote} ..." >&2
                echo "coperceive: error: unrecognized arguments: --shallow --progress-json" >&2
                exit 2
                ;;
            *"--root /data/old"*)
                scan_reply 0 <<'JSON'
{
  "status": "ok",
  "root": "/data/old",
  "path": "/data/old",
  "relative_path": ".",
  "depth": 1,
  "timeout_s": 10.0,
  "max_entries": 200,
  "max_total": 2000,
  "elapsed_ms": 2.0,
  "truncated": false,
  "truncated_reason": null,
  "folder_count": 2,
  "scene_count": 0,
  "dataset_count": 0,
  "folders": [
    {"path": ".", "depth": 0, "is_scene": false, "scene_id": null, "dataset": false,
     "scene_count": 0, "has_manifest": false, "has_complete": false,
     "subfolder_count": 1, "file_count": 0},
    {"path": "raw", "depth": 1, "is_scene": false, "scene_id": null, "dataset": false,
     "scene_count": 0, "has_manifest": false, "has_complete": false,
     "subfolder_count": 0, "file_count": 2}
  ],
  "scenes": [],
  "datasets": [],
  "skipped": []
}
JSON
                ;;
            *"--root /data/scenes"*"--path stuck"*)
                if [[ "${remote}" == *"--progress-json"* ]]; then
                    printf '%s\n' '{"schema":"coperceive-progress-1","event":"started"}'
                fi
                exec sleep 600
                ;;
            *"--root /data/scenes"*"--path slow"*)
                if [[ "${remote}" == *"--progress-json"* ]]; then
                    printf '%s\n' '{"schema":"coperceive-progress-1","event":"started"}'
                    for elapsed in 5 10 15; do
                        sleep 0.3
                        printf '{"schema":"coperceive-progress-1","event":"loading","elapsed_s":%s}\n' "${elapsed}"
                    done
                    printf '%s\n' '{"schema":"coperceive-progress-1","event":"listing","path":"/data/scenes/slow"}'
                    printf '%s\n' '{"schema":"coperceive-progress-1","event":"result","document":{"status":"ok","root":"/data/scenes","path":"/data/scenes/slow","relative_path":"slow","depth":0,"folder_count":1,"folders":[{"path":"slow","depth":0,"counted":true}],"scenes":[],"datasets":[],"skipped":[]}}'
                    exit 0
                fi
                sleep 1
                printf '%s\n' '{"status":"ok","root":"/data/scenes","path":"/data/scenes/slow","relative_path":"slow","depth":1,"folder_count":1,"folders":[{"path":"slow","depth":0}],"scenes":[],"datasets":[],"skipped":[]}'
                exit 0
                ;;
            *"coperceive remote scan"*"--root /data/files"*)
                scan_reply 0 <<'JSON'
{
  "status": "ok",
  "root": "/data/files",
  "path": "/data/files",
  "relative_path": ".",
  "depth": 2,
  "timeout_s": 10.0,
  "max_entries": 200,
  "max_total": 2000,
  "elapsed_ms": 3.5,
  "truncated": false,
  "truncated_reason": null,
  "folder_count": 2,
  "scene_count": 1,
  "dataset_count": 0,
  "folders": [
    {"path": ".", "depth": 0, "is_scene": false, "scene_id": null, "dataset": false,
     "scene_count": 0, "has_manifest": false, "has_complete": false,
     "subfolder_count": 1, "file_count": 0},
    {"path": "Files-001", "depth": 1, "is_scene": true, "scene_id": "Files-001",
     "dataset": false, "scene_count": 0, "has_manifest": true, "has_complete": true,
     "subfolder_count": 0, "file_count": 4}
  ],
  "scenes": [{"path": "Files-001", "scene_id": "Files-001", "folder_name": "Files-001"}],
  "datasets": [],
  "skipped": []
}
JSON
                ;;
            *"--root /data/scenes"*"--path linked"*)
                scan_reply 0 <<'JSON'
{
  "status": "ok",
  "root": "/data/scenes",
  "path": "/data/scenes/linked",
  "relative_path": "linked",
  "depth": 2,
  "timeout_s": 10.0,
  "max_entries": 200,
  "max_total": 2000,
  "elapsed_ms": 2.0,
  "truncated": false,
  "truncated_reason": null,
  "folder_count": 2,
  "scene_count": 0,
  "dataset_count": 0,
  "folders": [
    {"path": "linked", "depth": 0, "is_scene": false, "scene_id": null,
     "dataset": false, "scene_count": 0, "has_manifest": false, "has_complete": false,
     "subfolder_count": 1, "file_count": 0},
    {"path": "linked/child", "depth": 1, "is_scene": false, "scene_id": null,
     "dataset": false, "scene_count": 0, "has_manifest": false, "has_complete": false,
     "subfolder_count": 0, "file_count": 1}
  ],
  "scenes": [],
  "datasets": [],
  "skipped": []
}
JSON
                ;;
            *"--root /data/scenes"*"--path datasets"*)
                scan_reply 0 <<'JSON'
{
  "status": "ok",
  "root": "/data/scenes",
  "path": "/data/scenes/datasets",
  "relative_path": "datasets",
  "depth": 2,
  "timeout_s": 10.0,
  "max_entries": 200,
  "max_total": 2000,
  "elapsed_ms": 9.0,
  "truncated": true,
  "truncated_reason": "entry limit",
  "folder_count": 4,
  "scene_count": 2,
  "dataset_count": 1,
  "folders": [
    {"path": "datasets", "depth": 0, "is_scene": false, "scene_id": null, "dataset": true,
     "scene_count": 2, "has_manifest": false, "has_complete": false,
     "subfolder_count": 3, "file_count": 1},
    {"path": "datasets/Town03-007", "depth": 1, "is_scene": true, "scene_id": "Town03-007",
     "dataset": false, "scene_count": 0, "has_manifest": true, "has_complete": true,
     "subfolder_count": 0, "file_count": 7},
    {"path": "datasets/Town06-002", "depth": 1, "is_scene": true, "scene_id": "Town06-002",
     "dataset": false, "scene_count": 0, "has_manifest": true, "has_complete": true,
     "subfolder_count": 0, "file_count": 7},
    {"path": "datasets/notes", "depth": 1, "is_scene": false, "scene_id": null,
     "dataset": false, "scene_count": 0, "has_manifest": false, "has_complete": false,
     "subfolder_count": 0, "file_count": 2}
  ],
  "scenes": [
    {"path": "datasets/Town03-007", "scene_id": "Town03-007", "folder_name": "Town03-007"},
    {"path": "datasets/Town06-002", "scene_id": "Town06-002", "folder_name": "Town06-002"}
  ],
  "datasets": [{"path": "datasets", "scene_count": 2}],
  "skipped": [{"path": "datasets/camera-link", "reason": "symlink target is outside the data root"}]
}
JSON
                ;;
            *"--root /data/scenes"*"--path escape-link"*)
                scan_reply 1 <<'JSON'
{"status": "error", "error": "the path is a symlink that points outside the data root: /data/scenes/escape-link -> /etc"}
JSON
                ;;
            *"--root /data/scenes"*"--path loose-folder"*)
                scan_reply 0 <<'JSON'
{
  "status": "ok",
  "root": "/data/scenes",
  "path": "/data/scenes/loose-folder",
  "relative_path": "loose-folder",
  "depth": 2,
  "timeout_s": 10.0,
  "max_entries": 200,
  "max_total": 2000,
  "elapsed_ms": 1.5,
  "truncated": false,
  "truncated_reason": null,
  "folder_count": 1,
  "scene_count": 0,
  "dataset_count": 0,
  "folders": [
    {"path": "loose-folder", "depth": 0, "is_scene": false, "scene_id": null,
     "dataset": false, "scene_count": 0, "has_manifest": false, "has_complete": false,
     "subfolder_count": 0, "file_count": 3}
  ],
  "scenes": [],
  "datasets": [],
  "skipped": []
}
JSON
                ;;
            *"escape"*)
                scan_reply 1 <<'JSON'
{"status": "error", "error": "the path is outside the data root: /etc"}
JSON
                ;;
            *"--root /data/scenes"*)
                scan_reply 0 <<'JSON'
{
  "status": "ok",
  "root": "/data/scenes",
  "path": "/data/scenes",
  "relative_path": ".",
  "depth": 2,
  "timeout_s": 10.0,
  "max_entries": 200,
  "max_total": 2000,
  "elapsed_ms": 6.0,
  "truncated": false,
  "truncated_reason": null,
  "folder_count": 3,
  "scene_count": 1,
  "dataset_count": 1,
  "folders": [
    {"path": ".", "depth": 0, "is_scene": false, "scene_id": null, "dataset": true,
     "scene_count": 1, "has_manifest": false, "has_complete": false,
     "subfolder_count": 3, "file_count": 0},
    {"path": "Town03-000", "depth": 1, "is_scene": true, "scene_id": "Town03-000",
     "dataset": false, "scene_count": 0, "has_manifest": true, "has_complete": true,
     "subfolder_count": 0, "file_count": 7},
    {"path": "datasets", "depth": 1, "is_scene": false, "scene_id": null, "dataset": true,
     "scene_count": 1, "has_manifest": false, "has_complete": false,
     "subfolder_count": 3, "file_count": 0},
    {"path": "linked", "depth": 1, "is_scene": false, "scene_id": null, "dataset": false,
     "scene_count": 0, "has_manifest": false, "has_complete": false,
     "subfolder_count": 1, "file_count": 0}
  ],
  "scenes": [{"path": "Town03-000", "scene_id": "Town03-000", "folder_name": "Town03-000"}],
  "datasets": [{"path": ".", "scene_count": 1}, {"path": "datasets", "scene_count": 1}],
  "skipped": []
}
JSON
                ;;
        esac
        echo "fake_ssh: unsupported scan target: ${remote}" >&2
        exit 127
        ;;
esac

# --- Remote HPC 4/6: submission ------------------------------------------
case "${remote}" in
    *"sbatch --parsable"*)
        log_command "sbatch"
        cat >/dev/null 2>&1 || true
        if [ -n "${FAKE_SSH_REJECT_SUBMIT:-}" ]; then
            echo "sbatch: error: invalid partition" >&2
            exit 1
        fi
        printf '424242;cluster-b\n'
        exit 0
        ;;
    *"cat -- \"\$1\""*)
        log_command "plan-read"
        path=$(quoted_last "${remote}")
        local_path=$(map_remote "${path}") || { echo "fake_ssh: no FAKE_REMOTE_ROOT" >&2; exit 1; }
        if [ ! -f "${local_path}" ]; then
            echo "cat: ${path}: No such file or directory" >&2
            exit 1
        fi
        cat "${local_path}"
        exit 0
        ;;
    *"squeue -h -j 424242 -o '%.256j"*)
        log_command "squeue-watch"
        printf '%s|%s|%s|00:00:12|03:59:48|%s|%s\n' \
            "${FAKE_JOB_NAME:-coperceive-run-plan}" \
            "${FAKE_JOB_STATE:-PENDING}" \
            "${FAKE_JOB_REASON:-Resources}" \
            "${FAKE_JOB_NODE:-node00}" \
            "bob"
        exit 0
        ;;
    *"sacct -j 424242 -n -X -o JobName"*)
        log_command "sacct-watch"
        printf '%s %s 01:00:00 04:00:00 bob\n' \
            "${FAKE_JOB_NAME:-coperceive-run-plan}" \
            "${FAKE_JOB_STATE:-COMPLETED}"
        exit 0
        ;;
    *"ls -1 --"*)
        log_command "plan-list"
        printf '%s.json\n' "${FAKE_PLAN_ID:-plan-1793222864-c5af819dbd2b}"
        exit 0
        ;;
    *"sacct -u"*)
        log_command "history"
        plan="${FAKE_PLAN_ID:-plan-1793222864-c5af819dbd2b}"
        printf '424243|coperceive-run-%s|RUNNING|00:10:00|04:00:00|main-cpu|2026-10-29T09:00:00|Unknown\n' "${plan}"
        printf '424242|coperceive-run-%s|COMPLETED|01:00:00|04:00:00|main-cpu|2026-10-28T10:00:00|2026-10-28T11:00:00\n' "${plan}"
        exit 0
        ;;
    *"predictions import"*)
        log_command "predictions-import"
        mkdir -p "${FAKE_REMOTE_ROOT}/data/scenes/predictions/test-run" 2>/dev/null || true
        if [ -n "${FAKE_REMOTE_ROOT:-}" ]; then
            mkdir -p "${FAKE_REMOTE_ROOT}/data/scenes/predictions/test-run"
            printf '{"format":"coperceive-predictions","format_version":1}\n' \
                > "${FAKE_REMOTE_ROOT}/data/scenes/predictions/test-run/run.json"
        fi
        exit 0
        ;;
    *"test -s"*)
        log_command "test-predictions"
        exit 0
        ;;
    *"tail -c +"*)
        log_command "predictions-tail"
        if [ -z "${FAKE_PREDICTIONS_PATH:-}" ] || [ ! -f "${FAKE_PREDICTIONS_PATH}" ]; then
            echo "fake_ssh: no FAKE_PREDICTIONS_PATH" >&2
            exit 1
        fi
        wc -c < "${FAKE_PREDICTIONS_PATH}"
        cat "${FAKE_PREDICTIONS_PATH}"
        exit 0
        ;;
    *"head -c 262144"*)
        log_command "metrics"
        if [ -z "${FAKE_METRICS_PATH:-}" ] || [ ! -f "${FAKE_METRICS_PATH}" ]; then
            exit 1
        fi
        cat "${FAKE_METRICS_PATH}"
        exit 0
        ;;
    *"tail -n "*)
        log_command "tail"
        rest="${remote#*-- }"
        path="${rest% 2>/dev/null}"
        path="${path#\'}"; path="${path%\'}"
        local_path=$(map_remote "${path}") || { echo "fake_ssh: no FAKE_REMOTE_ROOT" >&2; exit 1; }
        if [ ! -f "${local_path}" ]; then
            exit 1
        fi
        cat "${local_path}"
        exit 0
        ;;
    *"scancel 424242"*)
        log_command "scancel"
        exit 0
        ;;
    *"squeue -h -j 424242"*)
        log_command "squeue-pending"
        printf 'PENDING|Resources\n'
        exit 0
        ;;
    *"squeue -h -j"*)
        printf 'RUNNING|None\n'
        exit 0
        ;;
    *"sacct -j"*)
        printf 'COMPLETED\n'
        exit 0
        ;;
esac

echo "fake_ssh: unsupported command: ${remote}" >&2
exit 127
