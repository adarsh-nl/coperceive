# What agents send

In cooperative perception each agent shares something with the others: its raw lidar points (early fusion), its own detected boxes (late fusion) or feature maps (intermediate fusion). The viewer's **What agents send** section shows, per sample and per agent, how many bytes the first two take. The details, including the exact layouts that are counted, are in [Viewer, "What agents send"](../viewer.md#what-agents-send).

## Steps

1. Open a prepared scene in the viewer. When the scene has prediction runs, the boxes are those of the run chosen in the **Predictions** block: choose the run whose boxes you want counted. The scene's annotations are counted only for a scene without any prediction run.
2. In the right panel, under **What agents send**, choose **Show**.
3. Choose **Raw points** or **Boxes** under **Payload**. The line above the chart says what is counted and where the boxes come from.
4. Read the current sample under the chart, or move with the chart: click or drag on it, or focus it with Tab and use Left, Right, Home and End. Playback pauses, as with the timeline.
5. Choose **Show table** for every sample at once, or **Export CSV** to save the numbers for a script or a spreadsheet.

## What the numbers are

- **Raw points** are the agent's sweeps at that sample as the scene store keeps them: 16 bytes a point (x, y, z, intensity as float32). They are read from the scene's point index, so the point data does not have to be on this machine.
- **Boxes** are 46 bytes a box (position, size, rotation, score, class). With a run, only the run's `single` output counts: what each agent found on its own.
- These are sizes of stated layouts, not of a transmission: no compression, no message headers, no link. Feature maps of intermediate fusion are not shown here; a run can measure them ([Measure and quantise transmitted features](../models/opencood.md#measure-and-quantise-transmitted-features)). [Communication budget](communication-budget.md) sets measured sizes beside the accuracy of evaluated runs.
- A missing value is shown as missing, with the reason, and never as zero. An agent with a pose and no box at a sample is 0 bytes only when the source has boxes of some agent at that sample: an annotation, or for a run a `single` box. A run's `fused` boxes there, or a record that the run finished the scene, do not count. So a run from `coperceive predictions import` that holds per-agent boxes at some samples only (keyframes, say) is missing at the others, and so is a sample where no agent detected anything.
- A hollow mark under a column means some agent has no value at that sample.

## When something is missing

| You see | Why | What you can do |
| --- | --- | --- |
| Raw points "not measured" for every agent | The scene has no point index. | Prepare the scene again with its lidar data. |
| Boxes "not measured" for one agent, with a run | The run has no `single` boxes for that agent; fused output is not what an agent sends. | Choose another run of the scene that writes per-agent output. Annotations are counted only for a scene without prediction runs. |
| "the run has no single boxes of any agent at this sample" | The run holds no `single` box of any agent at that sample (it may hold `fused` boxes there). | Count it with a run that writes per-agent boxes at every sample you want measured. |
| "Could not measure what the agents send" | The scene's tables cannot be read, or its point index is damaged. | Prepare the scene again, then choose **Hide** and **Show**. |
