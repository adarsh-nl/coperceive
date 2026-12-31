# Bring your own model

You can register a model codebase of your own, or someone else's, by its https address and one full commit, have coperceive clone exactly that commit on your cluster, build its compiled extensions there if it has any, and evaluate a checkpoint with it. The desktop app and the command line take the same steps with the same commands:

| Step | In the app | With the command line |
|---|---|---|
| 1. Register | **Bring your own model…**, then **Register** | the options of `coperceive model clone` |
| 2. Clone | **Clone…** | `coperceive model clone --run` |
| 3. Build, only for code with compiled extensions | **Build…** | `coperceive model build --run` |
| 4. Run and score | **Use this code**, **Check plan**, save, **Submit job…** | `coperceive model run --evaluate --slurm` with `code_dir` |
| 5. Read the result | Job watch, then Run history | `coperceive eval report` |

!!! warning "Running a registered model runs that repository's code"
    When a model from a registered codebase runs, coperceive imports the repository's Python package. That code runs under **your own cluster account**, with everything your account may do: read and change your files and the data you can read, use the network where the node has one, and start processes. Loading weights strictly and leaving pickle trust off do not limit this. Pinning a commit makes what runs fixed and visible, not safe. Register only code you would run by hand.

## What registering records

| Value | Rule |
|---|---|
| Address | `https://github.com/<owner>/<repository>`, optionally ending in `.git`. No user name or token, no port, nothing after the repository name. SSH, `git://`, `http://`, `file://` and `ext::` addresses are refused, so only public repositories can be registered. |
| Commit | The full 40-character commit id in lowercase, as `git rev-parse HEAD` prints it. Never a branch, a tag or a short id: those can point to another commit later. |
| Package | The top-level Python package to import from the repository, for example `opencood`. |
| Interpreter | Optional: the full path of the Python on the cluster that runs the model, without spaces, control characters, `$`, backticks, double quotes, backslashes or `!` (it becomes part of the clone command, which a csh login shell would expand at a `!`). Empty means the plugin's own. The clone command records it beside the clone (see below); the experiment does not, because it is a path on one site. |
| Setup script | Optional: the path of the build script inside the clone, for example `opencood/utils/setup.py`, only for code with compiled extensions. In the app it needs an interpreter; on the command line it is `--setup` of `coperceive model build`. The experiment does not record it. |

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
| 9 | The interpreter could not be recorded beside the clone (the clone command only; the build command uses 13 for its own refusal). |

When the checks pass, the command writes one more file, beside the clone and not in it: `<clone folder>.python`, one line with the interpreter you gave with `--python` (an empty line without it). Each run of the command writes it again, so running it with another `--python` changes the record; nothing else changes.

## Register, clone and build in the app

The desktop app does these steps for a server you have added, over your own SSH connection. **Bring your own model…** is under the model step of New experiment (turn it on in Settings → General → Experiment builder (preview)), and under the pipeline step of New evaluation when the chosen model can take such code (a model of the OpenCOOD plugin).

- **Register.** Fill in the address, the commit, the package and, if you need them, the interpreter and the setup script, then **Register**. A refused value shows its reason at its field, in the command line's own words. The app saves the values in its own state file for this server. Nothing runs.
- **Clone…** shows the exact command with the commit, the package and the interpreter. Only **Clone** in that dialog sends it.
- **Build…** is offered after the clone when you registered a setup script and an interpreter. **It runs the repository's setup script under your account.** Its dialog shows the exact command, the commit, the interpreter and the script, and opens with the focus on Cancel.

The app and the command line build the same text, byte for byte, so a clone made by one is checked and reused by the other. The app differs in four ways:

- **The folder** is under the results folder of the server's profile. If you change that folder, the app shows the model as not cloned there.
- **The interpreter for the build** must be registered: the app does not take the one recorded beside a clone. Running Clone writes the record again with the interpreter you registered in the app, or an empty line if you left it out.
- **The state** (not cloned, cloned, cloned and built, needs attention, unknown) is what the last command from this app reported, with its time. The app never looks at the cluster in the background, so it does not know about a clone you made or removed another way. Choose Clone again to check a folder; the state is then Cloned even if a build folder is there, because that command looks only at the clone.
- **Where it runs** is the login node. A build can be heavy: if your site does not allow builds there, copy the command from the dialog into a CPU job.

The app waits up to 41 minutes for a clone and 30 minutes for a build, and runs one of them at a time per server. You can leave the screen meanwhile: open the panel again to see the new output or to choose **Stop waiting**. If the connection is lost, the limit is reached, the app is closed or you choose **Stop waiting**, the state is **Unknown**: the command may still be running on the cluster. It is safe to run it again. Clone only checks a folder that exists and refuses one that is not exactly the commit. Build never builds over a build folder that exists: it asks you to remove it, which you should do only when no build of yours is running there any more.

**Remove from list** takes the registration off the app's list. It deletes nothing on the cluster: the clone, its `.build` folder and its `.python` file stay until you remove them.

## Run it from the app

1. Choose a model of the OpenCOOD plugin and the checkpoint of your model. The model's name is a label here: the architecture comes from the checkpoint's own config.
2. In **Bring your own model…**, choose **Use this code** at the registration. If the code needs its compiled modules, also tick **Use the compiled modules of its build folder**. It is off by default.
3. Leave **Plugin interpreter** empty to run with the interpreter recorded with the clone. Choosing the code empties the field, also when the server has a default interpreter (Settings → Model runs). A path you type there is used instead of the record.
4. **Check plan.** The app asks the login node once, with one read-only command, whether the clone and the build are there and which interpreter is recorded. The check named **Model code** says what it found. If the answer does not come, the clone or the build is missing, another account could have written the record, or the recorded interpreter is gone or not executable, there is no plan, and the message says what to do.
5. Save the plan and choose **Submit job…**. Saving reads the record once more. The dialog shows the job script and, read from the saved plan together with that script: the address and the commit, the package, the interpreter and where it comes from, whether compiled modules are used, whether weights are loaded strictly, and whether the checkpoint's pickled objects are trusted. Pickle trust is off unless you turn it on. The dialogs of **Run again from a capsule…** and **Re-run with same plan** in Run history show the same lines.

The job line is the one `coperceive model run --slurm` writes for the same state, with `--plugin-python <path>` or `--no-recorded-python` at its end, so the job itself never reads the record. The job scores the run when **Score the run after it finishes** is on (always, for an experiment).

A saved plan holds to its registration. If you remove the registration from the list, or register the same commit again with another package or interpreter, the plan is refused when you prepare or submit the job; choose the code again and check a new plan. The Sweeps screen does not offer registered code.

In New experiment, registered code and [config overrides](experiments.md#config-overrides-in-the-app) can be used together. The check of the overrides then uses the same clone folder, package, build choice and interpreter as the job, and imports none of the code. Choose the code first: a check that passed before does not count after you change it. The app also reads the clone's state and the recorded interpreter when it prepares and runs that check, and **Check plan** then reads them twice: to hold the plan to the check, and to build it.

The experiment names the code in `model.code`, and so does the capsule of the finished run, once the worker has reported the same commit. The app also writes the job spec of such a run, so its capsule can be run again: **Run again from a capsule…** then asks for the clone folder and, when the job named one, the interpreter, because a capsule holds no path.

### Save feature maps

A run of registered code can also save [feature maps](../models/opencood.md#capture-feature-maps): **Save feature maps** in New evaluation, or `--capture-features` on the command line. Whether there are any depends on the model class the code builds, which is known only once the job has loaded the model. The plugin looks for its feature modules by class name (`PointPillarCoBEVT`, `PointPillarFCooper` and `PointPillarIntermediate`), so code derived from OpenCOOD that kept such a class and its modules has maps wherever OpenCOOD's own model would (not with early fusion, for example). Any other class has none: the run is not refused, it finishes with the same boxes, and `run.json` and the viewer say why there are no maps. The plugin knows these classes from OpenCOOD itself. It cannot tell a class of your code that kept the name and changed what the modules compute, so check in that case that the maps show what you expect.

Each agent's [share in the fusion](../models/opencood.md#capture-feature-maps) is looked for by class name too. For attentive fusion the shares are checked on every frame against the fusion module's own output, so a changed attention gives no shares instead of wrong ones. For CoBEVT and F-Cooper only the size of the map and the sum over the agents are checked: if your code kept those names and changed the fusion, for example the order of the attention's tokens, the shares can be wrong without a message, so compare them with your module before you use them.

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
  --option code_package=<package>
```

Add `--evaluate --slurm` to score it in one Slurm job (this prints the script; `--submit` sends it). In an experiment file, `model.code` names the code and the clone folder is given when you plan it: `coperceive experiment plan ... --bind option-code_dir=<clone folder> --option code_package=<package>`.

Without `--plugin-python`, a run whose `code_dir` names a clone takes the interpreter recorded beside it, if the clone command was given one, and says so on its error output (`interpreter: <path>, recorded with the clone <folder>`). It then runs exactly as if you had given `--plugin-python <path>`: a Slurm job's `model run` line carries it, the job spec records it as the `plugin_python` binding and `run.json` as `provenance.plugin_python`. `--plugin-python` always wins. The record is read where you plan the run: with `--slurm`, the job's `model run` line carries the interpreter taken from the record as `--plugin-python`, or, when there was no record, `--no-recorded-python` (a switch not shown in the help), so the job runs what its job spec names even if a record appears or changes before the job starts. The app reads the record the same way when it checks and when it saves a plan. The record must be yours: if it, or one of the four folders from `coperceive-models` down to the one that holds the clone, could be changed by another account, or it does not hold one full interpreter path, the run is refused before anything starts. A clone made before the record existed has none, and the plugin's own interpreter is used.

| Option | Meaning |
|---|---|
| `code_dir` | The clone folder exactly as `coperceive model clone` printed it. Any other folder is refused, so the code always comes from a pinned clone. Empty (the default) means the package installed in the environment, as before. |
| `code_package` | The top-level package to import, for example `v2xvit`. Empty (the default) means `opencood`. |
| `code_build` | `true` to take the package's compiled extension modules from the build folder of `coperceive model build` (next section). Needs `code_dir`. Default `false`. |

The two options are for `model run` only. `coperceive model train opencood` refuses them with a value when the training starts (for a Slurm run, at the start of the job), before it writes the run's config: training always starts the `opencood` package installed in the environment.

The package must have OpenCOOD's layout: `<package>.data_utils.datasets` (with `COM_RANGE` and the fusion dataset classes), `<package>.hypes_yaml.yaml_utils` and `<package>.tools.train_utils.create_model`. As for every OpenCOOD run, `--model` is a label: the architecture comes from the checkpoint's own config, and strict weights and the pickle trust switch work as before.

When the run loads the model, and before anything from the folder is imported, the plugin:

1. checks the folder again as the clone command does, and a little more strictly: nothing from `coperceive-models` down can be changed by another account, none of `coperceive-models` and the three folders below it down to the clone folder is a symbolic link, the clone's `.git` is a real folder (not a file or a symbolic link that points to git data elsewhere), the path of the folder that holds the clone has no `:` (after following symbolic links: git's list of folders where it stops looking for a repository cannot name such a folder), the folder is at the commit it is named after, and it holds exactly that commit's files (nothing changed, deleted, added or ignored);
2. puts the folder on the import path after the plugin's own folder and before the environment's packages, switches off bytecode files (a `__pycache__` folder in the clone would make the next check refuse it), and imports the package;
3. refuses the package unless it was imported from that folder, and after the model is built refuses it if any module of the package came from somewhere else. The message names both paths.

Any refusal stops the run before it processes a frame; the check and the first location check come before the model is built. The plugin writes nothing into the clone. If the repository's own code writes files into its folder while it runs (a cache next to its sources, a log, a build product), the next run's check refuses the clone; remove the folder and run `coperceive model clone --run` again. The run's `plugin.log` has one line that says where the code came from, for example `code: v2xvit imported from <folder>/v2xvit, inside the code folder <folder> ...`, and `run.json` records the options under `provenance.options`.

`run.json` also records the commit in its own field, `provenance.code_commit`. The plugin checks the folder when it starts, without importing anything, and reports the commit it is at; every scene checks it again right before the import and refuses the folder if it changed, so the boxes of the run come from exactly that commit. `code_commit` is `null` when the run named no code folder (the package was the environment's own), and absent when the folder failed that first check (every scene then fails with the reason). `coperceive experiment fetch` compares it with the experiment's `model.code.commit` and warns when they differ, or when the run imported the environment's package instead.

What the run needs:

- **git** on the `PATH` of the machine that runs the model (for a Slurm run, the compute node), for the check. git runs there with the same settings as the clone command and writes nothing.
- **The repository's own dependencies** in the environment of `--plugin-python`. coperceive installs nothing. An environment that has another copy of the same package installed (for example an editable install of another checkout) is fine: the clone comes first, and the check refuses the other copy if it is used.
- **A results folder whose full path, after following symbolic links, has no `:`.** The clone command accepts a folder with `:`, but the run's check refuses a clone inside it; clone into another results folder instead.
- **For a Slurm run**, a results folder that compute nodes can read. `--slurm` passes both options to the job's `model run` unchanged; the check runs inside the job, just before the import.

## Build compiled extensions beside the clone

Some repositories import a compiled extension module that their commit holds only as source (a Cython `.pyx` file, for example): their instructions say to run `python <package>/utils/setup.py build_ext --inplace`. Building in the clone would write files the commit does not have, and the check refuses such a clone, naming the first such file (`holds files a build writes`). Build beside it instead:

```bash
coperceive model build \
  --code-dir /data/<you>/results/coperceive-models/github.com/<owner>/<repository>/<commit> \
  --setup <package>/utils/setup.py
```

It checks the values and prints the build folder, the interpreter and the exact command, and runs nothing. Add `--run` to run it. `--python` names the interpreter to build with; without it, the interpreter recorded with the clone is used, and the command refuses to plan without either. Build with the interpreter the model runs with: a compiled module loads only in the Python it was built for.

The command:

1. checks the clone as the clone command does (who can change it, its `.git` folder, its commit, its files);
2. refuses if `<setup>` is not a file in the clone, or if the build folder `<clone folder>.build` exists already (remove it to build again);
3. copies the clone's files, without `.git`, into `<clone folder>.build/src` with the interpreter's standard library;
4. runs `<python> <setup> build_ext --inplace` in that copy, so every file the build writes lands in the copy;
5. checks the clone again, also after a failed copy or build, and lists the compiled modules (`.so` or `.pyd` files) the build made.

Running the setup script runs the repository's code under your account, like running the model does. It uses the compiler and the packages of the interpreter's environment; coperceive installs nothing. Run it where that environment and a compiler are available, for example in a short CPU job. It never writes into the clone and never deletes anything.

| Exit code | Meaning |
|---|---|
| 0 | Built; the clone is still exactly its commit. |
| 3 | The folder is not a clone made by `coperceive model clone`. |
| 5, 6, 8 | As for the clone command, before the build, after it, or after a failed copy or build (the message says which). |
| 10 | The setup script is not in the clone. |
| 11 | The copy or the build failed (the messages above say why); the clone is still exactly its commit. Remove the build folder before you try again. |
| 12 | The build made no compiled module. |
| 13 | The build folder exists already (remove it to build again; nothing was built). |

Then run the model with `--option code_build=true` next to `code_dir`. Before the import the plugin checks the build folder like the clone (a real folder, everything in it yours and writable by you only), and it takes from the build folder only compiled extension modules of the package that the clone itself does not provide; Python files always come from the clone. The `code:` line of `plugin.log` counts the modules that came from each folder.

The check holds at the moment it runs. In a results folder others can write, someone could still swap the `coperceive-models` folder between the check and the import; the check right before the import makes that window short, and a results folder writable by you only closes it.

## More detail

- [Run a model](run-a-model.md)
- [OpenCOOD plugin](../models/opencood.md)
- `coperceive model clone --help`, `coperceive model build --help` and the [CLI reference](../reference/cli.md)
