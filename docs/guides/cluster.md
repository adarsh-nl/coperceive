# Open a dataset on a cluster

Point Coperceive at a raw tree that is already on the cluster. The app does not contain a site path. Use `/data/<dataset>` as the stand-in below.

## Steps

1. In the app, open **Servers** and add an SSH profile (release README). Partitions and accounts come from that profile ([ADR 0015](../adr/0015-cluster-profiles-scheduler-adapter.md)).
2. Detect the tree:

    ```bash
    coperceive dataset detect --path /data/opv2v
    ```

3. Index one split, then prepare scenes into a cache. `--adapter` is `griffin`, `opv2v`, `v2xset`, `v2v4real`, or `dair-v2x-c`:

    ```bash
    coperceive dataset index --adapter opv2v --raw-root /data/opv2v --split test
    coperceive dataset prepare --adapter opv2v --raw-root /data/opv2v --split test \
      --cache /data/opv2v-cache --all
    ```

`--split` help text names OPV2V and V2XSet. Pass the split the adapter allows: `train` or `test` for V2V4Real, `train` or `val` for DAIR-V2X-C. Griffin's manifest has subsets, not those splits. `coperceive dataset prepare --help` says `--split` with an adapter that has no splits is not described there; the cluster contract page says a `--split` on Griffin is refused.

4. Stream a prepared cache with `coperceive dataset stream --root /data/opv2v-cache` over the SSH session the app opens. The help text calls it a read-only file streamer.

## In the desktop app

From v0.1.3 the app does three things differently when it talks to the cluster.

### Browse the data folders

1. Open **Servers** and choose **Browse data…** under the server.
2. The app lists one folder level at a time. Open a folder from the list, or select it and choose **Open folder**. The path line above the list takes you back up.
3. To jump to a folder, type or paste its full path into the box next to **Go** and press Enter.
    - The path starts with `/` and lies inside one of the server's data folders.
    - A path outside them is refused, and the message says how to change the data folder (**Servers**, **Edit**, "Data folder on the cluster").
    - `~` is not expanded.
4. While a folder is being read, the toolbar shows `Reading <path>… <n> s` and a **Cancel** button.
    - **Cancel** stops waiting for that folder only. Other folders still open.
    - The command on the cluster is not stopped. It ends at its own time limit.
5. If a folder cannot be read, the error has **Retry** and **Up**.

### Progress while a dataset is indexed

When you open a dataset split in **Datasets**, the status line names what the cluster is doing and counts the seconds:

| Line | Meaning |
|---|---|
| `Loading the dataset reader… 12 s` | Python and the adapter are starting on the cluster. This can take a while on a busy node. |
| `Listing scenes… 14 s` | The split's scene folders are being listed. |
| `Reading scenes: 3 of 12 · 21 s` | Scene metadata is being read, one scene at a time. |
| `Checking files (1,234) · 25 s` | The raw files are being compared with the prepared scenes. |
| `Indexing scenes on the cluster (metadata only)… 40 s` | The cluster's coperceive is older and reports no progress. The index still runs. |

### When the cluster's coperceive is older than the app

The app compares its own version with the coperceive installed on the cluster.

- **Where you see it:** a yellow note under **Servers** → **Test** (the connection test) and in the dataset view. It says which version the cluster has and where it is installed.
- **The command:** the note shows the command that updates that copy to the app's release, with a **Copy command** button. Run it in a terminal on the cluster. For a git checkout it has this shape:

    ```bash
    git -C /home/<you>/coperceive-app fetch --tags origin && git -C /home/<you>/coperceive-app checkout v0.1.3 && /home/<you>/venv/bin/python -m pip install -e /home/<you>/coperceive-app
    ```

- **In errors:** an error that came from the cluster ends with "This may come from the cluster's coperceive, which is … older than this app (…). Update it with: …". Update first, then try again.
- The note switches nothing off in the app. With an older copy a step can still fail on the cluster; its error then ends with the sentence above.

## More detail

- [Cluster contract](../datasets/cluster-datasets.md)
- [Prepare timing](../datasets/prepare-profile.md)
- [Local and cluster](../get-started/local-and-cluster.md)
