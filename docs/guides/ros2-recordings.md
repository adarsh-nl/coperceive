# ROS 2 recordings

`coperceive ros2 convert` turns a recorded ROS 2 bag into one scene: each agent's poses, LiDAR sweeps, camera images and detected boxes. It needs no ROS 2 installation and imports nothing of ROS; it reads the recording file directly and never writes to it.

`coperceive ros2 live` takes the same topics from a running ROS 2 system instead, through your own ROS 2 installation, shows them in the viewer as they arrive and can record them into a scene: see [Live topics](#live-topics).

**Not yet verified on a real recording.** The reader follows the public message definitions and is tested with synthetic recordings only. Check the first scene you convert against what you know of the drive, and treat a wrong-looking result as a defect to report.

## What is read

| | |
| --- | --- |
| Storage | The rosbag2 **sqlite3** storage: one `.db3` file, or the folder that holds it and `metadata.yaml`. A `metadata.yaml` beside the `.db3` file is read also when you give the file itself; only its list of files is then not used. MCAP and compressed recordings are refused with a message that says how to convert them. |
| Poses | `geometry_msgs/msg/PoseStamped` and `nav_msgs/msg/Odometry` (the pose; covariance and twist are not read). |
| Point clouds | `sensor_msgs/msg/PointCloud2` with fields named `x`, `y`, `z` (32- or 64-bit float) and, if present, `intensity`. |
| Camera images | `sensor_msgs/msg/Image` in the encodings `rgb8`, `bgr8`, `rgba8`, `bgra8`, `mono8` and `mono16`. Each image is written as a PNG file inside the scene folder. Other encodings (Bayer patterns, YUV, the `8UC3` and `16UC1` style types whose meaning is not stated, depth images in floating point) are skipped and counted with their name. Compressed images (`sensor_msgs/msg/CompressedImage`) are not read. |
| Boxes | `vision_msgs/msg/Detection3DArray` of `vision_msgs` 1, 2, 3 and 4. They are written as a detector's predictions, or as ground truth only when you say so: see [Detected boxes](#detected-boxes). |
| Not read yet | Camera calibration (`CameraInfo`), `tf`. Other topics in the recording are counted in the summary and left alone. |

## Steps

1. Write a topic configuration, for example `topics.yaml`:

    ```yaml
    version: 1
    world_frame: map
    agents:
      - id: car1
        type: vehicle
        pose: {topic: /car1/odom, frame: world}
        point_clouds:
          - topic: /car1/points
            sensor: lidar
            frame: sensor
            body_from_sensor: {translation: [0.0, 0.0, 1.8], rotation_xyzw: [0, 0, 0, 1]}
        cameras:
          - topic: /car1/camera/image_raw
            sensor: front
            frame: link
            body_from_sensor: {translation: [1.5, 0.0, 1.5], rotation_xyzw: [0, 0, 0, 1]}
      - id: rsu1
        type: infrastructure
        pose: {fixed: {translation: [12.0, -4.0, 6.0], rotation_xyzw: [0, 0, 0, 1]}, frame: world}
        point_clouds:
          - {topic: /rsu1/points, sensor: lidar, frame: body}
    time:
      frames: {topic: /car1/points, tolerance_ms: 50, max_pose_gap_ms: 200}
    ```

2. Convert. The output folder must be new or empty, and outside the recording's folder. Its name becomes the scene's id (here `yard-run-3`):

    ```bash
    coperceive ros2 convert /data/bags/yard-run-3 --config topics.yaml --out /data/scenes/yard-run-3
    ```

    For a part of a long recording, add `--start` and `--end` in seconds after the recording's first message, for example `--start 60 --end 90` (see [A part of a recording](#a-part-of-a-recording)).

3. Read the summary it prints, then check and open the scene:

    ```bash
    coperceive validate /data/scenes/yard-run-3
    coperceive serve --root /data/scenes
    ```

## Configuration fields

An unknown key is an error, so a typing mistake is never silently ignored.

| Key | Required | Meaning |
| --- | --- | --- |
| `version` | yes | `1`. |
| `world_frame` | yes | The name of the frame all poses are in. A pose message whose `frame_id` is another name is skipped, so per-robot `odom` frames cannot be mixed up with a shared map frame. |
| `agents[].id` | yes | Letters, digits, dot, dash, underscore. Unique. |
| `agents[].type` | yes | `vehicle`, `uav`, `infrastructure` or `other`. |
| `agents[].pose.frame` | yes | `world`: the pose places the agent's body (x forward, y left, z up) in the world frame. |
| `agents[].pose.topic` | one of the two | A `PoseStamped` or `Odometry` topic. |
| `agents[].pose.fixed` | one of the two | `translation: [x, y, z]` in metres and `rotation_xyzw: [x, y, z, w]`, for an agent that never moves. It is written at the times of the agent's own point clouds, camera images and detections, or at the time steps of `time.frames`; an agent with a fixed pose and none of these is refused. |
| `agents[].point_clouds[].topic` | yes | A `PointCloud2` topic. A topic has one role on one agent. |
| `agents[].point_clouds[].sensor` | yes | The sensor's id in the scene. Unique on the agent. |
| `agents[].point_clouds[].frame` | yes | `body` when the points are in the agent's body frame; `sensor` when they are in the sensor's own frame, and then `body_from_sensor` says where the sensor sits. |
| `agents[].point_clouds[].body_from_sensor` | with `frame: sensor` | `translation` and `rotation_xyzw`, as for `fixed`. The converter does not read `tf`. |
| `agents[].cameras[].topic` | yes | An `Image` topic. |
| `agents[].cameras[].sensor` | yes | The camera's id in the scene. Unique on the agent, among its point cloud sensors too. |
| `agents[].cameras[].frame` | yes | Which frame `body_from_sensor` places. `optical`: the camera's optical frame, x right, y down, z forward (out of the lens), which is the usual ROS convention for an optical frame and the scene's own camera frame. `link`: a camera frame with x forward, y left, z up, which the converter turns into the optical frame. |
| `agents[].cameras[].body_from_sensor` | yes | Where that frame sits on the agent: `translation` and `rotation_xyzw`, as for `fixed`. |
| `agents[].detections[].topic` | yes | A `Detection3DArray` topic. |
| `agents[].detections[].frame` | yes | `body` or `sensor`, as for point clouds, or `world`: the boxes are in the world frame, and a message whose `frame_id` is not `world_frame` is skipped. |
| `agents[].detections[].body_from_sensor` | with `frame: sensor` | As for point clouds. |
| `agents[].detections[].classes` | yes | A mapping from the detector's class ids to the scene's classes, for example `{"0": car, "1": pedestrian}`. Ids are compared as text; a number is read as its digits. A box of a class that is not listed is left out, and the summary names the class. |
| `agents[].detections[].source` | unless `ground_truth` | The name of the boxes in the predictions run, for example `single` for the agent's own detector or `fused` for a cooperative one. Unique on the agent. |
| `agents[].detections[].min_score` | no | Boxes with a lower score are left out. |
| `agents[].detections[].ground_truth` | no | `true`: the topic holds the truth (for example from a simulator or a labelling tool), and its boxes become the scene's annotations. Then `source` and `min_score` are not allowed. At most one such topic on an agent. |
| `agents[].detections[].shared_ids` | no | Only with `ground_truth: true`. `true`: the same id on two agents is the same object. Without it an id is written as `<agent>/<id>`, because two robots that number their objects from 1 do not mean the same ones. |
| `agents[].detections[].layout` | sometimes | `vision_msgs_1`, `vision_msgs_2`, `vision_msgs_3` or `vision_msgs_4`: the major version of `vision_msgs` the publisher was built with. Needed for a recording that does not carry its message definitions, and for `ros2 live`. |
| `time.stamp` | no | `header` (default): the message header's stamp. `header_or_receive`: the recording's receive time where the header's stamp is zero. `receive`: always the receive time. With `header`, the summary counts the stamps that are zero: if a topic's stamps are all zero, only one of its messages can be kept, and `header_or_receive` is the setting to use. |
| `time.frames` | no | Common time steps: `topic` (one of the point cloud topics), `tolerance_ms` and `max_pose_gap_ms`. See below. |

A quaternion is written in ROS order, `x, y, z, w`, and must have length 1: `[0, 0, 0, 1]` is no rotation, `[0, 0, 0.7071068, 0.7071068]` is a quarter turn to the left.

## Time steps

The viewer steps through the scene's pose times and draws a sweep or a camera image only at a step where its agent has a pose at exactly that time. In a ROS recording every topic has its own stamps, so:

- Without `time.frames`, every message keeps its own time. Nothing is moved or computed, and the summary warns how many sweeps and images have no pose at their time. This fits a recording whose poses are stamped with the scan times. From any other recording the scene still holds every pose, sweep and image, but the viewer draws only those that share a time with a pose of their agent, and `coperceive validate` counts a pose time that another agent lacks as a hard failure (with `--strict` it then exits 1).
- With `time.frames`, the stamps of the named point cloud topic become the time steps. Every other sweep and every camera image moves to the nearest step when it is at most `tolerance_ms` away, and is skipped otherwise; of two that move to one step, the nearer is kept (of two equally near, the earlier). Each agent's pose at a step is the recorded pose at that time, or is interpolated between the two recorded poses around it (straight-line position, the shortest rotation between the two) when they are at most `max_pose_gap_ms` apart. A step before the first or after the last recorded pose gets no pose: nothing is extrapolated. Interpolated poses are computed, not recorded: the scene's clock note says so, and moving a sweep or an image relabels its time by up to the tolerance.

Times are whole microseconds: `sec * 1 000 000 + nanosec // 1000`.

## Camera images

Each converted image is a PNG file at `images/<agent>/<sensor>/<time in microseconds>.png` inside the scene folder, listed in the scene's image table with that path. The pixels are the message's own: `bgr8` and `bgra8` are reordered to RGB, `mono16` keeps its 16 bits, and nothing is scaled or colour-corrected. The app's camera strip shows a small 8-bit copy, so a `mono16` image may look almost white there although the PNG file holds every value. When every image of a camera has the same size, the size is written to the camera; no focal length or principal point is written, because calibration is not read.

Before an image is copied, its sizes are checked against the message: at most 16 384 pixels a side and 67 108 864 pixels, a row length (`step`) of at least the width times the bytes of one pixel, and `step` times the height equal to the bytes of the image. An image that fails a check is skipped with the reason.

## Detected boxes

A detector's boxes are its output, not the truth, and evaluation reads a scene's annotations as ground truth. So the boxes of a `detections` topic never become annotations unless the configuration says `ground_truth: true` for that topic:

```yaml
version: 1
world_frame: map
agents:
  - id: car1
    type: vehicle
    pose: {topic: /car1/odom, frame: world}
    detections:
      - topic: /car1/detections
        frame: sensor
        body_from_sensor: {translation: [0.0, 0.0, 1.8], rotation_xyzw: [0, 0, 0, 1]}
        classes: {"0": car, "1": pedestrian}
        source: single
        min_score: 0.1
        layout: vision_msgs_4
      - topic: /simulator/car1/objects
        frame: world
        classes: {car: car, walker: pedestrian}
        ground_truth: true
        layout: vision_msgs_4
```

- **A detector's boxes** go to a [predictions run](../spec/predictions.md) beside the scene: `/data/scenes/predictions/ros2-detections/yard-run-3/boxes.parquet` for the scene `/data/scenes/yard-run-3`. `--run NAME` chooses another run name. More scenes may be added to a run when they come from the same topics with the same `source`, `classes` (each id with its class) and `min_score`, which `run.json` records; otherwise the command asks for another name. `frame` and `body_from_sensor` are not compared, because a sensor's place may change between recordings. Nothing is written over: when the run already holds the scene, for example after a conversion that was interrupted, the command names the folder and says what to do.
- **Ground truth boxes** go into the scene's annotations. The scene format has no score, so theirs is not kept.

The summary says for every topic which of the two was done, and how many boxes were written. The scene's `manifest.json` says it too, in the agent's `platform` (`ros2_predictions_<source>` or `ros2_ground_truth`), and `run.json` states that its boxes are a detector's output.

To see a detector's boxes in the viewer, score the run first; the viewer draws runs that have been scored:

```bash
coperceive eval run ros2-detections --root /data/scenes
```

Without ground truth in the scene every box counts as a false alarm, so such a scoring says nothing about the detector. With ground truth, a time step that has ground truth and no message of the detector counts its objects as missed. A run covers a scene as a whole: when one of two detector topics had no message converted, the scene is still in the run because of the other, and evaluation counts all ground truth of the agent in it as missed by the silent one, if that one has boxes in another scene of the run. The summary says so at the silent topic; to keep it out of the count, convert the scene with another `--run` name and without that topic.

**Which layout.** The message has changed between versions of `vision_msgs`. Recordings made with ROS 2 Iron or later carry the definitions of their messages; the converter reads the layout there, and a definition it does not know, or cannot read, is refused, as are two that differ. An older recording carries none: then `layout` says it, and without `layout` the command stops and asks for it. ROS 2 Dashing to Foxy released version 2, Galactic version 3, Humble and later version 4; versions 3 and 4 are the same for this message. With a wrong `layout` messages are almost always skipped as `not decoded`, but a message without boxes looks the same in every version.

**What is taken of a box.** The class with the highest score, and that score. The centre, the size (x, y, z of the box's own axes: length, width, height) and the whole orientation, placed through `body_from_sensor`. Evaluation compares headings only, so the summary counts boxes that lean more than 5 degrees. The id the tracker gave, when it gave one. Not read: the pose and covariance of each class, and the point cloud older versions carry.

**What is left out, and counted.** A box whose own header names another frame than the message; without a finite score; of a class that is not listed; below `min_score`; whose orientation is not a unit quaternion (an all-zero one, for example); whose centre is not finite or whose size is not above zero.

**Times.** A message of boxes takes its time as a sweep does, `time.frames` included. A message at a time where its agent has no recorded pose is skipped and counted, because its boxes have no place in the world; the summary then warns, and names `time.frames` when it is not set. An agent with a fixed pose has it at the time of every message of boxes, so none is skipped for that reason.

## A part of a recording

`--start SECONDS` and `--end SECONDS` read only the messages received from `--start` up to, not including, `--end` seconds after the first message of the recording file. The times are the recording's receive times, so the choice is made before any message is decoded, and the bytes of messages outside it are never read. The scene's times are still the stamps `time.stamp` chooses, so a message stamped just inside the part but received just outside it is left out. Either option may be given alone. The seconds may have decimals; digits finer than a nanosecond are rounded. The summary prints the part that was read, with the first message's receive time in nanoseconds. Topics that are not read are counted inside the part too.

## The summary

One line per configured topic gives the messages read, converted and skipped, then one line per reason (for example `skipped 3: frame_id is not the world_frame of the configuration`, or `points left out because x, y or z is not finite: 12`) and the `frame_id` values seen on that topic. With `time.frames`, "converted" on a pose topic counts the recorded poses that were read, and the line `poses written at the time steps` gives the number in the scene. The topics of the recording that were not read are counted by type, with their messages. For a `detections` topic, the class ids that are not in `classes`, the layout and where it was read, and where the boxes were written. What cannot be converted is counted and left out; nothing is guessed. A message whose bytes do not fit the expected layout is skipped as `not decoded`.

## Limits

One recording file becomes one scene, held in memory while it is written: at most 4 GiB of points, 4 GiB of PNG images, 1 000 000 boxes, 256 MiB per message. For a long drive, convert parts of it with `--start` and `--end`, or record with a split size or duration and convert one `.db3` file at a time. A recording with a non-empty `-wal` or `-journal` file beside it is refused: it was probably not closed, and part of it may be only in that file. The design note `docs/design/v02-b10-ros2-bridge.md` lists every field that is read and every limit.

## Live topics

`coperceive ros2 live` subscribes to the topics of a topic configuration on a running ROS 2 system and serves what they carry on this machine's loopback address, `127.0.0.1`, only. The viewer of that address shows them as they arrive, and **Record** makes a scene of them. You start the command, and it runs until you stop it with Ctrl-C; nothing else starts it.

**Not yet verified with a real ROS 2 system.** It is tested with a small stand-in for the ROS 2 Python client only. The calls it makes to that client are listed in the design note; check the first session against what you know your robots publish, and treat a wrong-looking result as a defect to report.

### What it needs

The ROS 2 Python client, `rclpy`, of your own ROS 2 installation, importable by the Python that runs Coperceive (3.11 or later). Coperceive installs nothing of ROS and downloads nothing: in a shell where `rclpy` cannot be imported, the command says so and stops before it opens a port. `rclpy` is built for one Python version, so a ROS 2 installation built for an older Python than 3.11 cannot be used.

### Steps

1. Use the topic configuration of `ros2 convert` (see [Configuration fields](#configuration-fields)). The same file serves both commands.
2. In a shell where your ROS 2 setup file is sourced (for example `source /opt/ros/<distro>/setup.bash`, the place depends on your installation), start the session. `--root` is the folder of scenes the server also serves, as for `coperceive serve`; it may hold no scene yet:

    ```bash
    coperceive ros2 live --config topics.yaml --root /data/scenes
    ```

3. Open `http://127.0.0.1:8731/#/viewer` in a browser on the same computer. With a token, enter it under the gear button. The viewer opens on **Live ROS 2 session**, the first entry of its scene list.
4. To keep a part of the drive, give a name and press **Record**, then **Stop and save**. **Open** shows the new scene.
5. Stop with Ctrl-C, after saving.

### What it does

- **Topics.** Each configured topic waits until the ROS graph lists it (the graph is asked once a second), then is checked by its type as `ros2 convert` checks a recording's: a pose topic must be a `PoseStamped` or `Odometry`, a point cloud topic a `PointCloud2`, a camera topic an `Image`, a detections topic a `Detection3DArray`. Live messages do not carry their definition, so a detections topic without `layout` in the configuration is refused. A topic listed with another type, or with several types, is refused, and its state says why; the other topics go on. A refused topic is not looked at again: correct the configuration or the publisher and start the session again.
- **Conversion.** Messages are taken in their serialised form and converted by the code of `ros2 convert`: the same frames, the same stamps (`time.stamp`), the same checks, the same reasons for what is skipped, and the same counts as in the summary of `ros2 convert`. The receive time that `time.stamp: receive` and `header_or_receive` use is this machine's clock when the ROS 2 client hands the message on. In `/api/live/items` every item keeps its own time; the time steps of the viewer and of a recording follow `time.frames`.
- **Quality of service.** Topics are subscribed to with the ROS 2 client's sensor-data profile. As far as is known, and not verified with a real ROS 2 system (see the note at the top of this section), that profile keeps only the newest few messages that the session has not taken yet: when messages arrive faster than they are converted (large camera images become PNG files, which takes time), the client drops the older ones before the session sees them, and those are not counted.
- **The buffer.** Converted items wait in memory, numbered from 1 in the order they were converted. Each pose topic keeps its newest 2000 items, each point cloud and camera topic its newest 20, each detections topic its newest 200, and the sweeps, images and boxes (counted as 1 KiB each) of all topics together at most 512 MiB; past a limit the oldest leave first. Nothing waits for a reader: a reader that falls behind finds that the items it did not fetch in time are gone. `/api/live/items` says how many of the items after its `after` number it missed (`missed`), and a sweep, image or message of boxes that has left answers 410. A message larger than the whole buffer is skipped and counted.

### The timeline

The viewer shows the time steps that `ros2 convert` would make of the same messages (see [Time steps](#time-steps)). **Set `time.frames`** unless your poses are stamped with the scan times: without it, a robot whose topics are stamped independently, the usual case, shows its poses and no lidar at all, because no pose has exactly the time of a sweep. The card below then says **No lidar is drawn** and names this setting; add it to the configuration and start the session again. A step appears once every topic has sent something later, usually one message period after it happened; a topic that is silent for 2 seconds is no longer waited for. While the playhead is on the newest step it moves on with the session. Step back, scrub or play to look at something, then press **Go to the newest step** (or End on the timeline).

The **Live session** card at the top of the right panel says what is missing:

- **No pose.** An agent without a pose at the step is named, and its sweep is not drawn. No pose is guessed.
- **On no step.** Sweeps whose agent has no pose at their time, or that are further than `tolerance_ms` from a step, are counted, with the setting that helps.
- **Points not read in time.** No step or pose is lost when the page is slow: the server makes the steps in time by itself. The points can be: the server keeps the newest 20 sweeps of a topic, and a sweep that leaves before the page has read it is gone, because the page is slow or because its step was held back (below). Its step is shown without it and says so, and the card counts these sweeps. The page reads the newest sweeps first. It also counts the steps it did not read before they left the timeline (the newest 1200 are kept), for example in a background tab.
- **Held back too long.** A step waits until every topic has gone past it, and the buffer keeps only the newest 20 sweeps of a topic: two seconds at ten sweeps a second, one at twenty. When a topic sends much less often than the LiDARs do, or the clock of one robot is that far behind the others', sweeps leave the buffer before their step can be made. They are missing from the timeline (with `time.frames`, whole steps are, when the sweeps of its topic leave), and the card counts them and names the topics it waited for. Leave a slow topic you do not need out of the configuration, or set the robots' clocks together. A recording is not affected: it keeps every message.
- **Too late.** Messages with a time the timeline has already passed are counted. When you start a replay again, start the session again too.
- **Topics.** A topic without a publisher, a refused topic, and a topic none of whose messages could be converted are listed with the reason.
- **Detected boxes.** The boxes of a detections topic are not drawn and not recorded, and the card says so for each such topic. The timeline does not wait for these topics. The boxes can be read from the [routes](#routes) below.
- **The end.** When the ROS 2 client stops, or the server no longer answers, the card says so. The steps read so far stay.

A step joins the timeline once its points are read or known to be gone, so with large sweeps the timeline can lag behind the session. The timeline holds the newest 1200 steps. The points of older steps stay available as long as the browser's memory limit (Settings, Viewer) allows; a step whose points are gone says so. Camera images are not shown live; they are recorded.

### Recording

**Record** keeps every message the session converts, also those the page did not show in time, until **Stop and save**. The scene is then written by the code of `ros2 convert`, `time.frames` included, into a new folder under `--root`, and is the scene `ros2 convert` would write for a recording of the same messages, without the boxes of detections topics. **What was written** shows the same summary; for a detections topic it says that its boxes are not recorded. Without `time.frames`, an agent with a fixed pose then has no pose at the times of its boxes either. To keep them, record the topics with ROS 2 and [convert the recording](#detected-boxes).

- A name that already exists is refused; nothing is ever written over.
- Everything is held in memory until you save (at most 4 GiB of points and 4 GiB of images, then it stops by itself and asks you to save). **Discard** forgets it.
- When saving fails, the recording is kept: choose another name or free some space, then press **Save**.
- Save before you stop the command. A recording that was not saved is lost with it, and the command says so.

### Routes

The routes are under `/api`, with the token and address rules below. All but the last are `GET` routes that change nothing.

| Route | Answer |
| --- | --- |
| `/api/live/status` | The world frame, the stamp choice, each agent (with its fixed pose, if any), each sensor's place on its agent, each topic's state (`waiting`, `subscribed` or `refused`, with the problem), its counts (read, converted, skipped by reason, notes, `frame_id` values, items that left the buffer; for detections also the source, whether the configuration calls them ground truth, and class ids that are not listed), whether the ROS 2 client is running, and the buffer's size and limits. |
| `/api/live/items?after=N&limit=M` | The items numbered above `N` (default 0), oldest first, at most `M` (1 to 1000, default 200): topic, agent, sensor, kind (`pose`, `points`, `image` or `boxes`), time in microseconds, receive time, the pose (`world ← body`) of a pose, the number of points of a sweep, the size of an image, the number of boxes. Then the newest number, the oldest number still held, and `missed`. |
| `/api/live/items/{seq}/points` | One sweep as the scene format stores it: little-endian float32 `x y z intensity` per point, in the sensor's own frame (its place is in the status). |
| `/api/live/items/{seq}/image` | One camera image as the PNG file `ros2 convert` would write for it. |
| `/api/live/items/{seq}/boxes` | The boxes of one detections message: class, score, id, centre, size and rotation, in the frame the answer names (`body` or `world`), with `ground_truth` and `source` as the configuration gives them. |
| `/api/live/scene`, `/api/live/frame?time_us=T`, `/api/live/points?time_us=T&agent_id=A&sensor_id=S` | The session's summary, one time step, and one sweep in the world, in the form of the scene routes the viewer uses. A step or sweep that is no longer kept answers 410. |
| `/api/live/steps?after=N&limit=M` | The time steps numbered above `N`, oldest first, then the server's counts for the card above (sweeps drawn and on no step, messages held back too long or too late), the `time.frames` topic and the state of the recording. |
| `POST /api/live/recording`, `/api/live/recording/save`, `/api/live/recording/discard` | Start a recording (`{"scene_id": "yard-run-4"}`), write it, or forget it. They need the header `X-Coperceive-Request: 1`, as every writing route of the app. |

On a server not started by `coperceive ros2 live` these routes answer 404, the desktop app's own server included: a live session is a second server beside it, on its own port, with its own token.

### Address and token

The server is the app's own server, bound to `127.0.0.1` only; there is no option for another address. `--port` chooses its port (default 8731), and `--port 0` with `--port-file PATH` lets the system pick a free one and writes `port=<n>` to that file, as `coperceive serve --port-file` does. With a token (`--token-file PATH`, a file you own with mode 0600 or 0400, or the `COPERCEIVE_TOKEN` environment variable), every `/api` request needs `Authorization: Bearer <token>`. Without one, only requests addressed to `127.0.0.1`, `localhost` or `[::1]` on the server's port are answered, as for `coperceive serve`. The session subscribes and reads: it publishes nothing to the ROS 2 system. It writes nothing but the scenes you record.

