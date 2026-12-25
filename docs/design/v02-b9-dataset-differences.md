# B9: dataset differences report

Design note for v0.2 item B9. Written against `release/v0.2.0` at `11c31a0` with the
first part, brought up to date with the second part against `b492a0c` and with the third
part against `7384023`. The item lands in three parts (see Parts); this note covers all
three and says which part builds what.
User documentation: [Compare datasets](../guides/compare-datasets.md).

## Why

"How does this dataset differ from that one?" is asked before every cross-dataset
experiment: how far away are the objects, how many agents see a moment, which classes,
how big the boxes, how regular the timing, how well the agents agree. Nothing answered
it. The item asks for those distributions for whichever datasets are prepared, a
comparison report, and an export.

## What exists

| What | Where | Used how |
| --- | --- | --- |
| Timing, pose step and cross-agent agreement per scene, pooled | `coperceive/validate.py` (`time_sync`, `cross_sync`, `pose_steps`, `agreement`, `Pools`) | Called, not copied. They were private; part b9a makes them public. The report of `coperceive validate` is unchanged. |
| The six-number summary | `validate.distribution` | The `summary` of every measure. |
| Scene folders of a root | `viewdata.scene_directories` (skips dot names and `.partial`) | The scenes that are read. |
| A scene without its points | `store.read_scene(points=False)` | The only reader. |
| The adapter a prepared scene came from | `seen_by.adapter_name` (`COMPLETE.json`) | The default label, and the `adapters` table. |
| Schema checker | `evaluation/schemautil.validate_schema` | Checks the document against the shipped schema. |
| Figure palette | `plot_style.PALETTE` | The bar colour of the report (part b9a2), light and dark. |
| The raw-tree index (`dataset index`) | `cluster_datasets.py` | Not enough: it has no boxes, classes or poses. |
| Class or range statistics | none | Built in part b9a. |
| A dataset comparison, an HTML writer | none | Built in part b9a2. |

`validate_root` writes the absolute root into its report. The documents here must not,
because they are meant to be shared.

## The two documents and the report

**Statistics** (part b9a; `coperceive-dataset-stats` version 1,
`docs/spec/dataset-stats.schema.json`, the same file ships in the package): one per
folder of scenes.

- `label`, `adapters`, `totals`, `scenes` (id, samples, agents, boxes), `unreadable`
  (folder name and error type only), `agent_types`, `classes`, and `definitions`: what
  each of those counts means, so the file explains itself to a person it is sent to.
- `coverage`: boxes with a visibility value, boxes with a track id. Counts and a share,
  not a histogram: the format gives visibility no range, so its scale is the dataset's own.
- `timing`: gaps, missing frames, cross-agent queries and misses, and the three limits
  they were computed with (gap factor, same-time tolerance, nearest-pose limit). The
  definitions name those fields instead of repeating their values, so the comparison
  can refuse documents whose limits differ.
- `measures`: fourteen distributions, the three box sizes once per class. Each has its
  definition, unit, `status`, `reason`, `left_out`, the summary and a histogram. The
  checker requires exactly these rows, and that totals and coverage add up.

Definitions that are choices of this part:

- A **sample** is one distinct pose time of a scene (the viewer's scrubber steps).
- **Object range** is measured in the world x-y plane from the annotating agent's pose at
  exactly the box time; a box without such a pose is left out and counted.
- **Histogram edges are fixed per format version** and listed in the guide. A bin holds
  `edge <= value < next edge`; `below` holds what is under the first edge and `above`
  what is at or over the last. The checker refuses a document whose edges are not this
  version's, so a comparison never re-bins.
- `status` is `measured`, `not_recorded` (the scenes do not hold it: no visibility value,
  no shared track id) or `not_applicable` (these scenes cannot have it: one agent). A
  measure without values has no histogram, never a row of zeros. Its `reason` is chosen
  from what was counted: "no boxes" is not said of boxes that were left out.
- **"Pose noise" is not in the data.** What can be measured is how well two agents agree
  on a shared track (centre, yaw, size) and how regular the pose steps are. The entries
  are named `shared_track_…` and `pose_step_…`, and their definitions say so.

**Comparison** (part b9a2; `coperceive-dataset-diff` version 1): N statistics documents,
the first is the reference. Every input is checked first (format version, schema, bin
edges, sums, the complete set of measure rows) and a document computed with other timing
limits than the first is refused, naming each limit and both values. For
every count table and measure: per dataset the counts, the share per bin, the share minus
the reference's, and a distance (half the sum of the absolute share differences: 0 the
same shape, 1 no overlap). `differing` names what is not the same in all datasets (for a
measure: counts, summary, status, reason or the number left out). It has no schema file
of its own; the guide lists its fields and the tests pin them.

**Report** (part b9a2): one HTML file rendered from the comparison alone. Inline CSS and
inline SVG drawn by a small function of our own (matplotlib is an optional extra and its
output is not byte-stable across versions). No script, no address, nothing fetched. Every
string from the data is escaped; that is the control, and a content security policy in
the page (own inline style, nothing else) stands behind it. Each dataset has its own
labelled row of bars and every number is in a table, so colour carries nothing alone;
every column of numbers is headed with its dataset's label and every value of a
distribution with its unit; light and dark follow `prefers-color-scheme`. An output that
would replace one of the compared files, or the other output, is refused before anything
is read. It starts by saying that it compares the
scenes it was given. Its ranking lists distances first, then what only one dataset has
values for.

Both documents and the report are deterministic: no time stamp, no path, no user, no
host; scenes in order of their ids; fixed key order.

## Decisions

- **Command names: `dataset stats` (part b9a) and `dataset diff` (part b9a2).** "Profile"
  already means a server or cluster profile in this product, `dataset index` already
  lists a raw tree and `eval compare` already compares runs.
- **Where the statistics are stored and computed.** By default in
  `<root>/.coperceive-index/dataset-stats.json`, beside the scenes, as predictions sit
  beside scenes; `--out` writes elsewhere. Nothing is written inside a scene folder, and
  the place is checked before any scene is read. On a cluster the command runs in the
  user's own job; the app does not submit one in v0.2 (that would need the plan-parity
  rule and a confirmation dialog).
- **One renderer.** Python writes the HTML (part b9a2) and the app view (part b9b) shows
  the same file, which is also the export. This holds only while the file needs no script.
- **The scenes' tables are read directly.** The scene index of the scene-search item
  holds per-sample facts, not per-box values. A later part may build the statistics from
  that index if it grows the needed columns.
- **Cost before features.** The agreement helper is called once per sample time on a
  scene cut down to that time's boxes of shared tracks. It pairs shared ids first and in
  box order, so the shared-track pairs are the ones it finds on the whole scene (tests
  hold the two equal), without scanning every box for every time and without its
  nearest-centre stage, whose pairs are not used. One difference, kept on purpose: on a
  whole scene the helper gives up on two agents at a time when another of their boxes
  cannot be placed in the world; the statistics still count their shared tracks.
- **A character UTF-8 cannot hold** (half a surrogate pair in a scene id or label) is
  written as its JSON escape, which reads back unchanged, instead of failing at the end.
- **An unreadable scene does not stop the run.** It is listed and the command says what
  to do; a root with no readable scene is an error.

## Parts

The item was planned as two parts. The statistics, the comparison and the report together
came to well over the size a pull request may have, so the first part was split by files
at the place where the comparison begins to read statistics documents.

| Part | What | State |
| --- | --- | --- |
| b9a (statistics) | `coperceive/dataset_stats/` (`spec`: the format and its checker; `compute`: reads the scenes), `coperceive dataset stats`, the schema, the validate helpers made public, the guide, tests | done |
| b9a2 (comparison and HTML report) | `compare` and `report` in the same package, the plain title of each measure in `spec`, `coperceive dataset diff`, the comparison sections of the guide, tests | done (with the second update of this note) |
| b9b (app view) | `dataset_stats/app` (one answer for the list and the report), `coperceive dataset app`, the routes `GET /api/dataset-stats` and `POST /api/dataset-stats/report`, the Tauri command `library_dataset_report`, the Library's Compare datasets section, the guide's "In the app", tests | done (with the third update of this note) |

## Part b9b: the report in the app

**Desktop command or server route.** The desktop app starts its local server only with a
viewer window, on the scene's folder; while the Library is shown no server reads the
library folder (the scene-search note found the same). Options: (a) a server route only,
which leaves the desktop Library, the product's main surface, without the report; (b) a
Tauri command only, which leaves pages served by `coperceive serve` without it and puts the
browser test outside CI, which runs served pages only; (c) both, answering with one
function. Chosen: (c), the shape the Library's scene search already has. `answer(root,
request, folders)` in `coperceive/dataset_stats/app.py` answers `list` and `report`; the
routes return it, `coperceive dataset app ROOT list|report [--folder=NAME ...]` prints it
(ASCII JSON), and the command `library_dataset_report` runs that on the library folder for
the main window only and waits at most a minute. Tests hold route and command equal.

- **Where documents are found.** In the folder itself and in each folder directly in it,
  at the default place of `dataset stats`. The Library keeps one folder per dataset, so
  this finds one document per dataset without a setting. Names the scene lists skip (a
  leading dot, `.partial`) are skipped. `--out` files elsewhere are not found; the guide
  says to compare those with `dataset diff`.
- **A report names its documents by folder**, `.` for the folder itself, in the order the
  user ticked them (the first is the reference). A name is only compared with the folders
  listed and never joined into a path, so `../x` or `a/b` is "no statistics document there".
- **One page.** The report is `render_html` of `compare_stats` over the checked documents,
  so it is the page `dataset diff --html` writes for the same documents in the same order;
  the export saves that string as UTF-8, so the file equals the command's (tests hold both).
- **The frame** is an `iframe` with `srcdoc` and an empty `sandbox`: no script, form,
  pop-up or top navigation, and an opaque origin, so neither the page nor the app reaches
  the other. `srcdoc` rather than a blob address, because the desktop app's content
  security policy allows frames from its own origin only. Escaping in the renderer, the
  page's own policy and the sandbox are three separate walls.
- **Section links in the frame.** A `srcdoc` page resolves a link such as `#s3` against
  the address of the page that embeds it, so in the frame a click on a row of "Where they
  differ most" would load the app's own address into the frame in place of the report. The
  report's policy sets `base-uri 'none'`, so a `<base>` element cannot fix that. The frame
  therefore gets a copy whose section links start with `about:srcdoc#`, the frame's own
  address, and a click scrolls the frame (browser test). Only the frame's copy changes: the
  answer and the export keep the page as `dataset diff --html` writes it, where `#s3` is
  right. The renderer escapes every quote that comes from the data, so `href="#` occurs
  only in the report's own links. The browser test runs in Chromium; the desktop app's
  webviews are checked by hand, not in CI.
- **Errors are data** for what a user can cause (fewer than two documents, a document that
  fails its check, documents with other timing limits): the answer's `error` says what to
  do. A folder that cannot be read is an error of the command or route.
- **Nothing is asked until the section is opened**, so showing the Library does not start
  Python. Changing the ticks takes the report away.

Not in this part: computing statistics from the app (that would read every scene and, on a
cluster, need a job with the confirmation dialog), and reports of cluster datasets viewed
over SSH or of opened bundles (refused with a sentence).

## Risks

- **Small samples.** Prepared subsets can be one scene. The statistics carry a note that
  says so and list every scene id; the report starts with what it compared and how many
  scenes.
- **Single-class datasets.** Three built-in adapters write one class, so class mix and
  per-class sizes show a difference only against a multi-class dataset.
- **Visibility scale** differs per dataset, so only its presence is compared.
- **Memory** grows with the number of boxes and poses (every value is kept until the
  end). A full training split has not been measured.
- **Time** on long scenes with many agents: the cross-agent time difference costs poses
  per agent squared times agents squared per scene, inside the shared validate helper.
- **Shared track ids that are not the same object** (a dataset that reuses ids across
  agents) would show as large agreement errors; the definition says what is paired.
- **Licences.** Scene ids and class names are in the documents. Reports made from
  datasets whose licence is unknown stay out of this repository; the guide says to check.
