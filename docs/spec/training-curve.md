# Training curve file, version 1

`coperceive model train` writes `curves.jsonl` into the run folder while a training runs:
the loss terms of the training steps and the validation values, as points a program can
plot. It is a small text file on the same storage as the run, so it can be read while the
job is still running, by byte offset, like any growing log. The design note is
`docs/design/v02-a4-training-runs.md` in the repository.

## Framing

UTF-8, one JSON object per line, `\n` terminated, no line breaks inside an object. The file
only grows: lines are appended and never rewritten. A reader takes complete lines only; a
last line without its `\n` is still being written. The file holds no path, host name or
user name.

## Header

The first line:

| Key | Type | Meaning |
| --- | --- | --- |
| `format` | str | `coperceive-training-curve`. |
| `format_version` | int | `1`. |
| `kind` | str | `header`. |
| `plugin` | str | The manifest's `name`. |
| `model` | str | The model key the run was started for. |
| `run_id` | str | The run id. |
| `created_utc` | str | When the file was created, ISO 8601 `Z`. |

## Points

Every later line has a `kind`:

| Key | In | Type | Meaning |
| --- | --- | --- | --- |
| `kind` | all | str | `train` (one training step) or `validation` (one validated epoch). |
| `epoch` | both | int | The epoch, counted from 1, whatever the training's own log counts from. The validation point of epoch N belongs to the checkpoint of epoch N. |
| `iteration` | `train` | int | The step within the epoch, from 1. |
| `of` | `train` | int | Steps per epoch, when the log states it; left out otherwise. |
| `elapsed_s` | both | float | Seconds of training time when the point was read, summed over the parts of a resumed run (each part continues from the last value). Its resolution is the follower's polling interval, one second. |
| `values` | both | map str → float or null | The named values: for `train` the loss terms the log prints, with names in lower case and `_` for anything that is not a letter or digit (`Conf Loss` becomes `conf_loss`); for `validation` one value under the name the plugin's `train` block gives (`validation_metric`). `null` stands for a value the log printed that is not a finite number. At most 16 names per point. |

One more kind may end the file: `{"kind": "truncated", "elapsed_s": ...}`. The file stops
growing at 32 MiB; that line says points were left out after it.

A reader ignores a line whose `kind` it does not know and a point that does not fit this
table, or whose epoch or step is above 1,000,000,000 (counted as skipped, not an error), so
later versions can add kinds. A file without
the header line, or with another `format_version`, is refused.

Example:

```json
{"format":"coperceive-training-curve","format_version":1,"kind":"header","plugin":"opencood","model":"fcooper-lidar-opv2v","run_id":"fcooper-a","created_utc":"2026-12-22T10:00:00Z"}
{"kind":"train","epoch":1,"iteration":1,"of":120,"elapsed_s":14.2,"values":{"loss":1.25,"conf_loss":0.5,"loc_loss":0.75}}
{"kind":"validation","epoch":1,"elapsed_s":95.0,"values":{"loss":0.61}}
```

The numbers in the example are invented.

## How it is written

The training process writes its own log (`train.log` in the run folder: its standard output
and error). A follower inside `coperceive model train` reads that log with the line patterns
of the plugin's `train` block ([model plugin spec](model-plugin.md#training)) and appends
points:

- Only text that ends in a line end or a carriage return is read, so a log that is cut in
  the middle of a line gives no point for that line. Progress bars end their updates with a
  carriage return; each update is one line here.
- A line can hold more than one point. A progress bar that ends without a line end has the
  next sentence of the log (for example the validation sentence) written straight after its
  last text, so both are in one line. Every match of the step pattern and of the validation
  pattern in a line is read once, in the order of the text: a match that overlaps an
  earlier one is not read (where both start at the same place, the step is read), and a
  step's terms are searched only up to the next match, so no text counts for two points.
- A line longer than 8 KiB is skipped.
- A `train` point is written only when its (epoch, iteration) is later than the last one
  written, a `validation` point only for a later epoch. A progress bar that repeats a step,
  a follower that starts again and a resumed run therefore never repeat a point. When a
  resumed run trains part of an epoch again, the steps already in the file keep their first
  values. The same holds for a second start in a run folder whose first start wrote no
  checkpoint: a run folder has one curve file, and it never repeats a point.
- The follower keeps no state of its own. When it starts and the file exists, it reads the
  log from its beginning and continues after the file's last point. A log that became
  shorter or was replaced is read again from its beginning in the same way.
- A file holds the points of one plugin and model. When the existing file's header names
  another plugin or model, `coperceive model train` refuses to start; move the file away
  or choose another run id.
- When the file's last line has no line end (an earlier follower was stopped in the middle
  of a write, for example by a kill at a time limit), the follower first ends that line. A
  reader then skips it as a line that is not a point, and later points stay intact.
- A step line whose epoch or step comes out below 1 gives no point, so that the follower
  writes only what a reader takes.
- If the file cannot be written while the training runs (a full disk or a quota), the
  follower stops and says so once; the training goes on, and the next start in the run
  folder (a resume) fills the file in from the log.

## Reading it

`coperceive.models.curve.read_curve(path)` returns the header, the points, the number of
skipped lines and whether the file was truncated. It reads at most 64 MiB and one million
points and says so through the same `truncated` flag. `coperceive model checkpoints` uses
it to name a run's best checkpoint ([Train a model](../guides/train-a-model.md)).

`coperceive model curve` prints the same points thinned, as text or with `--json` as one
document (`format` `coperceive-training-curve-view`, `format_version` 1): `train` and
`validation` hold the shown points, `train_points` and `validation_points` how many the file
has, and `position` is the step in epochs (1.5 is the middle of the second epoch). `value` and
`metric` name the values a chart draws; `train_not_finite` and `validation_not_finite` count
the points of the file where that value is null, and a thinned curve keeps such a point
between two others wherever the file has one there. The steps hold at most 16 names in all,
`value` among them, and `names_left_out` counts the others. `skipped` and `truncated` are the
reader's. It holds no path. A last line that is not written to its end is left out, and a file
without a complete first line, like no file, gives `curve_file` false.
