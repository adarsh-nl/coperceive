# Compare two models

Which boxes does one model find that another misses, and at what range? Coperceive sets two evaluated runs of the same scene against each other box by box. Nothing is matched again: every status is the one each run's own evaluation stored.

## 1. Evaluate both runs on the same scenes

Run both models on the same prepared scenes and evaluate both with one config, for example with `coperceive model run <plugin> ... --run-id model-a --evaluate` and the same for `model-b`. Evaluate both on the same copy of each scene: a run evaluated on a copy without point data holds other ground-truth rows for a `fused` output (see [Evaluate](../eval.md#two-runs-on-one-scene-box-by-box)).

## 2. Compare them on the command line

```bash
coperceive eval compare model-a model-b --root SCENES --box-comparison SCENE_ID comparison.json
```

prints the usual comparison table of the two runs and writes the box comparison of one scene: every ground-truth box with its status in each run and its class (found by both, only by A, only by B, by neither, or not compared), counts per sample and for the scene, and each run's AP per distance and occlusion bin. The two runs must use the same thresholds and protocol; `eval compare` refuses them otherwise and says why. The format is described in [Evaluate](../eval.md#two-runs-on-one-scene-box-by-box).

## 3. Compare them in the viewer

1. Open the scene. In the **Predictions** block choose `model-a` as **Run** and `model-b` under **Compare**. Only runs evaluated under the same protocol are offered.
2. Turn on **Show model comparison** in the **Model comparison** block.
3. Read the class table for the sample shown and the whole scene, each run's totals, and the range and occlusion tables. Choose the threshold under **AP at**. A bin without ground truth says **no objects**.
4. Choose a class, for example **Only A found**, to draw only those boxes: run A's true positives on them and run B's misses. **Draw every box** draws everything again.
5. Turn on **Show run A and run B side by side** to see the output from above, run A on the left and run B on the right, each box with its status letter: **T** true positive, **F** false positive, **M** miss, **I** ignored.

The block follows the output chosen under **Output** in the Predictions block. Each control and every number is described in [Viewer: model comparison](../viewer.md#model-comparison).

## 4. Make a figure of both runs

```bash
coperceive export bev SCENES/SCENE_ID --out pair.png --time-us TIME_US \
  --run model-a --against model-b --colour-by agent --theme light
```

draws one sample from above twice, `model-a` (A) first and `model-b` (B) to its right or below it, on the same extent, with one legend. Every box has the letter of its status. Below are the AP bars of both runs per distance and occlusion bin over the whole scene, with the number of objects under each bin. A bin without objects says **no objects**. When the boxes are too small to compare, because the scene is long or crowded, add `--radius-m 40` to show only what lies within 40 m of the output's agent. The boxes farther away are then counted over each panel. The two runs must have evaluated the scene with the same thresholds and protocol, as in step 2. What is drawn, and how to choose the output, is described in [Viewer: two runs side by side](../viewer.md#two-runs-side-by-side).

For a paper, `coperceive export paper` with `--against` adds the same panels and bars to its zip as separate PNG, PDF and SVG files; the panels only for a dataset whose frames it may export ([Paper export: two runs side by side](../spec/paper-export.md#two-runs-side-by-side)). In the app, choose run A and run B in the Predictions block, open **Export**, tick **Qualitative frames** and then **Run A beside run B** in the Paper panel. **Radius around the agent (m)** there is `--radius-m`.
