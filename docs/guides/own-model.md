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

## Run a model from the clone

Give the OpenCOOD plugin the clone folder and the package with two options:

```bash
coperceive model run opencood \
  --scenes /path/to/staged-scenes \
  --out /path/to/predictions \
  --run-id own-model \
  --model cobevt-lidar-v2xset \
  --option checkpoint=/path/to/checkpoint.zip \
  --option code_dir=/data/<you>/results/coperceive-models/github.com/<owner>/<repository>/<commit> \
  --option code_package=<package> \
  --plugin-python /path/to/envs/<environment>/bin/python
```

| Option | Meaning |
|---|---|
| `code_dir` | The clone folder exactly as `coperceive model clone` printed it. Any other folder is refused, so the code always comes from a pinned clone. Empty (the default) means the package installed in the environment, as before. |
| `code_package` | The top-level package to import, for example `v2xvit`. Empty (the default) means `opencood`. |

The two options are for `model run` only. `coperceive model train opencood` refuses them with a value when the training starts (for a Slurm run, at the start of the job), before it writes the run's config: training always starts the `opencood` package installed in the environment.

The package must have OpenCOOD's layout: `<package>.data_utils.datasets` (with `COM_RANGE` and the fusion dataset classes), `<package>.hypes_yaml.yaml_utils` and `<package>.tools.train_utils.create_model`. As for every OpenCOOD run, `--model` is a label: the architecture comes from the checkpoint's own config, and strict weights and the pickle trust switch work as before.

When the run loads the model, and before anything from the folder is imported, the plugin:

1. checks the folder again as the clone command does, and a little more strictly: nothing from `coperceive-models` down can be changed by another account, none of `coperceive-models` and the three folders below it down to the clone folder is a symbolic link, the clone's `.git` is a real folder (not a file or a symbolic link that points to git data elsewhere), the path of the folder that holds the clone has no `:` (after following symbolic links: git's list of folders where it stops looking for a repository cannot name such a folder), the folder is at the commit it is named after, and it holds exactly that commit's files (nothing changed, deleted, added or ignored);
2. puts the folder on the import path after the plugin's own folder and before the environment's packages, switches off bytecode files (a `__pycache__` folder in the clone would make the next check refuse it), and imports the package;
3. refuses the package unless it was imported from that folder, and after the model is built refuses it if any module of the package came from somewhere else. The message names both paths.

Any refusal stops the run before it processes a frame; the check and the first location check come before the model is built. The plugin writes nothing into the clone. If the repository's own code writes files into its folder while it runs (a cache next to its sources, a log, a build product), the next run's check refuses the clone; remove the folder and run `coperceive model clone --run` again. The run's `plugin.log` has one line that says where the code came from, for example `code: v2xvit imported from <folder>/v2xvit, inside the code folder <folder> ...`, and `run.json` records both options under `provenance.options`.

What the run needs:

- **git** on the `PATH` of the machine that runs the model (for a Slurm run, the compute node), for the check. git runs there with the same settings as the clone command and writes nothing.
- **The repository's own dependencies** in the environment of `--plugin-python`. coperceive installs nothing. An environment that has another copy of the same package installed (for example an editable install of another checkout) is fine: the clone comes first, and the check refuses the other copy if it is used.
- **A results folder whose full path, after following symbolic links, has no `:`.** The clone command accepts a folder with `:`, but the run's check refuses a clone inside it; clone into another results folder instead.
- **For a Slurm run**, a results folder that compute nodes can read. `--slurm` passes both options to the job's `model run` unchanged; the check runs inside the job, just before the import.

Not supported in this version: a repository that needs a build step in its own folder, such as compiled extensions built with `python setup.py build_ext --inplace`. The build writes files into the clone, and the check refuses a clone that holds files the commit does not have. Such a repository fails at the import with the name of the module it could not find.

The check holds at the moment it runs. In a results folder others can write, someone could still swap the `coperceive-models` folder between the check and the import; the check right before the import makes that window short, and a results folder writable by you only closes it.

## What comes next

The app's register form and confirmation dialog, and a run record that names the imported commit in its own field, are separate changes.

## More detail

- [Run a model](run-a-model.md)
- [OpenCOOD plugin](../models/opencood.md)
- `coperceive model clone --help` and the [CLI reference](../reference/cli.md)
