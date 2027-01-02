# View a scene

Open one schema 1 scene in the app or in the local page. The screenshot is the scene viewer with synthetic fixtures, not a real dataset frame.

![The scene viewer on a Griffin Town03 scene: several agents, LiDAR and camera views](../media/viewer-griffin-town03.png)

## Steps

1. Produce a scene directory. The demo is `coperceive demo create /data/demo`, which writes `/data/demo/scenes/demo-junction`.
2. Start the page with the parent of the scene directories:

    ```bash
    coperceive serve --root /data/demo/scenes
    ```

3. Open `http://127.0.0.1:8731/`. The default host and port are in `coperceive serve --help`.

In the desktop app, open the scene from the library after **Open the demo** or **Open Folder**. When the window is too narrow for the whole table, the Library leaves out the columns Modalities, Agents, Size and Duration, in that order, until the rest fits. Select a scene to read its sensors, agents, size and duration in the panel beside the table (below it in a window up to 1100 px wide).

To point someone else, or yourself tomorrow, at the sample you are looking at, use **Export → Copy link**: see [Share a place with a link](links.md).

## Colours and the chase view

Both changed in v0.1.3.

- **Colour by → Agent** gives each agent its own colour. It is the same in the points, the boxes, the agent list, the legend and the radar, and it stays the same in every frame of the scene. There are eight colours; the ninth and later agents are grey, and the legend says "+N more (grey)".
- **Chase** (key `3`) looks from behind and above the scene's first vehicle. At a sample where that vehicle has no pose, the camera holds the vehicle's last known pose, and the status line says so: "No pose for Vehicle 1 at this sample, so chase is holding its pose from 3.5 s." It never keeps the camera of the view you came from.
- Exported figures (**Bird's-eye**, **Camera overlay** and the paper export's qualitative frames) use the viewer's agent colours when **Colour agents by** in the Export dialog is **Agent**, which is where it starts. Choose **Type** there for one colour per agent type, as figures were drawn before v0.2. On the command line the default is the other way round: `--colour-by type`, and `--colour-by agent` for the viewer's colours.

The details are in [Viewer](../viewer.md).

## Pose over time

In the right panel, choose **Show** beside **Pose over time** to chart one agent's roll, pitch, yaw and speed over the whole scene. Click or drag on a chart to go to that time. Ticks on a chart's axis mark samples where the agent has no pose, and hatched parts are not loaded yet. Units, axes and signs are in [Viewer: Pose over time](../viewer.md#pose-over-time).

## Measure a distance

Press `M`, or **Measure** in the top bar, then click two boxes or lidar points. The Measure card in the right panel shows the 3D distance, the ground distance and the height difference, in metres in the scene's world frame. `Esc` clears the measurement. With the keyboard, `Tab` steps through the boxes in view and `Enter` picks one. See [Measure](../viewer.md#measure) for what each number means and what happens when the time changes.

## More detail

- [Viewer](../viewer.md)
- [On-disk format](../spec/format.md)
- [Demo](../datasets/demo.md)
