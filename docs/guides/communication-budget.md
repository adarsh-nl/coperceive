# Communication budget

How much accuracy do the bytes buy? This report sets the accuracy of two or more evaluated runs beside the bytes per frame their agents sent: features (intermediate fusion), boxes (late fusion), raw points (early fusion) or nothing (a single agent). Every size is measured. A size that cannot be measured is left empty, with the reason. It is a command, and the viewer shows the same report ([In the app](#in-the-app)).

## A complete example

Run names, paths and every number in this example are made up.

1. Run the model once per bit width on the same scenes, each time under its own run id. `transmit_bits` measures the features and quantises them ([Measure and quantise transmitted features](../models/opencood.md#measure-and-quantise-transmitted-features)); 32 measures and changes nothing.

    ```bash
    for bits in 32 8 2; do
      coperceive model run opencood --model cobevt-lidar-v2xset \
        --scenes /data/scenes --out /data/scenes/predictions --run-id cobevt-$bits \
        --option checkpoint=/data/checkpoints/cobevt.zip --option transmit_bits=$bits
    done
    ```

2. Evaluate every run in the same way. Here `late` is a late-fusion run on the same scenes that you already have. It needs a `fused` output, which is scored, and the `single` boxes of every other agent, which are what is sent. The built-in plugins do not write such a run today. Merge the boxes of your single-agent runs yourself and import them with `coperceive predictions import`: each agent's own boxes with source `single`, and the merged boxes with source `fused`. Your own plugin can write the same. A frame in which no agent has a `single` box leaves the whole run without a size, because the boxes do not say whether that frame was processed.

    ```bash
    for run in cobevt-32 cobevt-8 cobevt-2 late; do
      coperceive eval run $run --root /data/scenes
    done
    ```

3. Make the report. `run.json` says which runs sent features. It does not say what `late` sent, so you do.

    ```bash
    coperceive eval budget cobevt-32 cobevt-8 cobevt-2 late --root /data/scenes \
      --payload late=boxes --out /data/reports/budget
    ```

The command prints the table and writes the [files](../spec/communication-budget.md) into the folder:

|  | Run | Sent | Bits | mAP@0.5 (BEV) | mAP@0.7 (BEV) | Mean bytes per frame | Median | Maximum | Frames without a sender | Remark |
| --- | --- | --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | --- |
| 1 | late | boxes |  | 0.700 | 0.500 | 1,200.0 | 1,150.0 | 2,300.0 | 4 |  |
| 2 | cobevt-2 | features | 2 | 0.650 | 0.400 | 25,000.0 | 25,000.0 | 50,000.0 | 4 |  |
| 3 | cobevt-8 | features | 8 | 0.790 | 0.590 | 100,000.0 | 100,000.0 | 200,000.0 | 4 |  |
| 4 | cobevt-32 | features | 32 | 0.800 | 0.600 | 400,000.0 | 400,000.0 | 800,000.0 | 4 |  |

In the plot, a line joins the three `cobevt` points. `late` is another checkpoint and stands alone.

## In the app

The viewer shows the same report, made by the same code.

1. Open a scene that the runs were scored on. In the right panel, under **Accuracy against bytes**, choose **Open**.
2. Tick the runs. For a run like `late`, choose what its agents sent in the list beside it; this is `--payload`. **Accuracy at** is `--threshold`.
3. Choose **Compare**. You get the plot, the caption, every warning and note, and the table; or the reason why the runs cannot be compared, in the command's words.
4. **Save the files** gives you one zip with the files that `--out` writes, for the report on the screen. The bytes are the same as the command's.

A run on a cluster has its `transmitted.json` copied with the run when you choose **Open predictions**. If the report says that the file is missing, the run was copied by an earlier version of the app: choose **Open predictions** again. Scenes that are not open in the app are left out and named, never counted as 0.

## Read it with care

- **Only the width is a sweep.** Runs of one checkpoint whose recorded settings differ in `transmit_bits` alone are joined by a line ([what is compared](../spec/communication-budget.md#lines)). Models with different trained compression are different training runs: their points are never joined, and a difference between them is not the effect of the bytes alone.
- **Bytes per frame** are what the other agents send one receiver. Its own data is not counted, and a frame in which it is alone counts as 0. The sizes are those of stated layouts (46 bytes a box, 16 bytes a point), without compression of these two, message headers or a link.
- **One figure, full width.** Place the plot across the full text width (about 17 cm); in a single column its text is too small to read.
- **A run whose plugin added noise to its own inputs** (`eval_noise` in `run.json`) is named in the caption, the table and the plot.
- **A run with a fault spec** is labelled. Its features are what the model really used; its boxes and raw points are not measured, because the stored files are not what the faults left.
- For boxes and raw points, every other agent with a pose at the frame counts, limited to those of `model run --agents` when the run records them. A model may have left out a distant agent that is counted here.
- **Camera images are not a payload here.** Leave out a run that fuses the images of several agents. Do not pass `raw_points` for it: that measures lidar points.

## When the command refuses

| Message | What to do |
| --- | --- |
| `run.json of run ... does not say what its agents sent` | Add `--payload RUN=KIND` with `features`, `boxes`, `raw_points` or `none`. |
| `... is older than its boxes` | The run was written again after it was scored. Run `coperceive eval run` again. |
| `... is not the one that run ... was evaluated on` | The scene was prepared again, so its agents and boxes are not those that were scored. Run `coperceive eval run` again, and the model before it if the run was made on the earlier scene. |
| `... mixes bit widths`, `... has transmitted sizes for 1 of its 2 evaluated scenes` | One run id was used with different `transmit_bits`. Use one run id per width. |
| `transmitted sizes of run ...` | A `transmitted.json` is missing or is not the one the run wrote. Run the model again with `--force`. |
| `... scored against different ground truth` | Evaluate every run on the same prepared scenes. To set a single agent's own result (`single`) beside a cooperative one (`fused`), evaluate both with a config that says `gt_scope: ego_only`. |
| `... not evaluated on the same scenes`, `... different protocols` and the like | Run every model on the same scenes and evaluate every run with one config. |

No plot is written when matplotlib is missing: install `coperceive[plot]`. `--threshold 0.7` draws another evaluated threshold.
