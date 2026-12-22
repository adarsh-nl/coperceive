# Bring your own model

You can register a model codebase of your own, or someone else's, by its https address and one full commit, and have coperceive clone exactly that commit on your cluster.

!!! warning "Running a registered model runs that repository's code"
    When a model from a registered codebase runs, coperceive imports the repository's Python package. That code runs under **your own cluster account**, with everything your account may do: read and change your files and the data you can read, use the network where the node has one, and start processes. Loading weights strictly and leaving pickle trust off do not limit this. Pinning a commit makes what runs fixed and visible, not safe. Register only code you would run by hand.

## What registering records

| Value | Rule |
|---|---|
| Address | `https://github.com/<owner>/<repository>`, optionally ending in `.git`. No user name or token, no port, nothing after the repository name. SSH, `git://`, `http://`, `file://` and `ext::` addresses are refused, so only public repositories can be registered. |
| Commit | The full 40-character commit id in lowercase, as `git rev-parse HEAD` prints it. Never a branch, a tag or a short id: those can point to another commit later. |
| Package | The top-level Python package to import from the repository, for example `opencood`. |
| Interpreter | Optional: the full path of the Python on the cluster that runs the model. It is checked and printed, not stored: a run sets its interpreter with its own option. Empty means the plugin's own. |

An experiment records the forge, owner, repository name, commit and package (`model.code` in the [capsule format](../spec/repro-card.md)). It never records the address or a path, so a shared capsule says which code produced a result without naming your site.

## Clone the commit

Run this on the cluster's login node, with the results folder of your cluster profile (a full path without spaces, quotes, `!`, `#`, `$`, backticks or backslashes):

```bash
coperceive model clone \
  --url https://github.com/<owner>/<repository> \
  --commit <40-character commit id> \
  --package <package> \
  --results-root /data/<you>/results
```

It checks every value, then prints the clone folder, the `model.code` record and the exact command, and runs nothing. Read the command. To run it, add `--run`:

```bash
coperceive model clone --url ... --commit ... --package ... --results-root ... --run
```

The clone goes into `<results-root>/coperceive-models/github.com/<owner>/<repository>/<commit>`. The command runs only `git`, `mkdir` (to create the folders), `find` and `id` (to check who can change them) and, where it exists, `timeout`, and no code from the repository:

- git reads neither the system's nor your own git configuration files, and no git settings passed in your environment (`GIT_CONFIG_PARAMETERS`, `GIT_CONFIG_COUNT`); it runs no askpass program (some editors' terminals set one), never prompts and asks no credential helper. So no token or address rewrite from your git set-up is used. If your site's git needs a proxy or a certificate authority, set it in the environment (`https_proxy`, `GIT_SSL_CAINFO`), not only in a git configuration file;
- hooks are switched off, submodules are not fetched and Git LFS content is not downloaded;
- only https is used;
- everything it creates is writable by you only;
- each git step is stopped after 600 seconds where the `timeout` program exists, a transfer that stalls is stopped by git, and no file it writes may pass 2 GiB.

After the clone, and every time the command runs again, it checks three things: that nothing from the `coperceive-models` folder down can be changed by another account (no group or world write, no folder or file owned by someone else), that the folder is at the registered commit, and that it holds exactly the commit's files (nothing changed, deleted or added, including files the repository's `.gitignore` names). If not, it stops, says why and asks you to remove the folder; it never deletes anything itself. A folder that is already correct is checked again, not cloned again.

The `coperceive-models` folder must be writable by you only. The command creates it that way, also inside a results folder your group can write, and refuses a clone someone else could have changed. In such a shared results folder another member could still swap `coperceive-models` for a folder of their own between two checks; the next check refuses it, but a results folder writable by you only rules this out.

Symbolic links: `coperceive-models` and the three folders between it and the clone folder (`github.com`, `<owner>` and `<repository>`) must be real folders; a symbolic link in place of one of them is refused with exit code 8, even your own. The clone folder itself may be your own symbolic link: the command follows it and checks the folder it points to and everything in it, but not the folders above that folder, so point such a link only into a place that only you can change. Symbolic links inside the clone are not followed. The results folder and the folders above `coperceive-models` are not checked.

| Exit code | Meaning |
|---|---|
| 0 | The folder is at the registered commit with no changes. |
| 3 | The folder exists and is not a git clone. |
| 4 | The commit could not be checked out: it is not in the repository, or downloading or writing its files failed. Remove the folder before you try again. |
| 5 | The folder is at another commit. |
| 6 | Files in the folder were changed, deleted or added. |
| 7 | The clone failed, took too long or reached the 2 GiB file limit. |
| 8 | Another account could change the folder or a folder above it, or a folder above it is a symbolic link. |

## What comes next

The OpenCOOD plugin's options that run a model from the clone, and the app's register form and confirmation dialog, are separate changes. Until they are in your version, the clone is a pinned copy you can read and check.

## More detail

- [Run a model](run-a-model.md)
- [OpenCOOD plugin](../models/opencood.md)
- `coperceive model clone --help` and the [CLI reference](../reference/cli.md)
