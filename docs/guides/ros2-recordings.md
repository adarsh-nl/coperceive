# ROS 2 recordings

`coperceive ros2 convert` turns a recorded ROS 2 bag into one scene: each agent's poses, LiDAR sweeps and camera images. It needs no ROS 2 installation and imports nothing of ROS; it reads the recording file directly and never writes to it.

**Not yet verified on a real recording.** The reader was written from memory of the public message definitions and is tested with synthetic recordings only. Check the first scene you convert against what you know of the drive, and treat a wrong-looking result as a defect to report.

## What is read

| | |
| --- | --- |
| Storage | The rosbag2 **sqlite3** storage: one `.db3` file, or the folder that holds it and `metadata.yaml`. A `metadata.yaml` beside the `.db3` file is read also when you give the file itself; only its list of files is then not used. MCAP and compressed recordings are refused with a message that says how to convert them. |
| Poses | `geometry_msgs/msg/PoseStamped` and `nav_msgs/msg/Odometry` (the pose; covariance and twist are not read). |
| Point clouds | `sensor_msgs/msg/PointCloud2` with fields named `x`, `y`, `z` (32- or 64-bit float) and, if present, `intensity`. |
| Camera images | `sensor_msgs/msg/Image` in the encodings `rgb8`, `bgr8`, `rgba8`, `bgra8`, `mono8` and `mono16`. Each image is written as a PNG file inside the scene folder. Other encodings (Bayer patterns, YUV, the `8UC3` and `16UC1` style types whose meaning is not stated, depth images in floating point) are skipped and counted with their name. Compressed images (`sensor_msgs/msg/CompressedImage`) are not read. |
| Not read yet | Detections, camera calibration (`CameraInfo`), `tf`. Other topics in the recording are counted in the summary and left alone. |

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
| `agents[].pose.fixed` | one of the two | `translation: [x, y, z]` in metres and `rotation_xyzw: [x, y, z, w]`, for an agent that never moves. It is written at the times of the agent's own point clouds and camera images, or at the time steps of `time.frames`; an agent with a fixed pose and none of these is refused. |
| `agents[].point_clouds[].topic` | yes | A `PointCloud2` topic. A topic has one role on one agent. |
| `agents[].point_clouds[].sensor` | yes | The sensor's id in the scene. Unique on the agent. |
| `agents[].point_clouds[].frame` | yes | `body` when the points are in the agent's body frame; `sensor` when they are in the sensor's own frame, and then `body_from_sensor` says where the sensor sits. |
| `agents[].point_clouds[].body_from_sensor` | with `frame: sensor` | `translation` and `rotation_xyzw`, as for `fixed`. The converter does not read `tf`. |
| `agents[].cameras[].topic` | yes | An `Image` topic. |
| `agents[].cameras[].sensor` | yes | The camera's id in the scene. Unique on the agent, among its point cloud sensors too. |
| `agents[].cameras[].frame` | yes | Which frame `body_from_sensor` places. `optical`: the camera's optical frame, x right, y down, z forward (out of the lens), which is the usual ROS convention for an optical frame and the scene's own camera frame. `link`: a camera frame with x forward, y left, z up, which the converter turns into the optical frame. |
| `agents[].cameras[].body_from_sensor` | yes | Where that frame sits on the agent: `translation` and `rotation_xyzw`, as for `fixed`. |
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

## A part of a recording

`--start SECONDS` and `--end SECONDS` read only the messages received from `--start` up to, not including, `--end` seconds after the first message of the recording file. The times are the recording's receive times, so the choice is made before any message is decoded, and the bytes of messages outside it are never read. The scene's times are still the stamps `time.stamp` chooses, so a message stamped just inside the part but received just outside it is left out. Either option may be given alone. The seconds may have decimals; digits finer than a nanosecond are rounded. The summary prints the part that was read, with the first message's receive time in nanoseconds. Topics that are not read are counted inside the part too.

## The summary

One line per configured topic gives the messages read, converted and skipped, then one line per reason (for example `skipped 3: frame_id is not the world_frame of the configuration`, or `points left out because x, y or z is not finite: 12`) and the `frame_id` values seen on that topic. With `time.frames`, "converted" on a pose topic counts the recorded poses that were read, and the line `poses written at the time steps` gives the number in the scene. The topics of the recording that were not read are counted by type, with their messages. What cannot be converted is counted and left out; nothing is guessed. A message whose bytes do not fit the expected layout is skipped as `not decoded`.

## Limits

One recording file becomes one scene, held in memory while it is written: at most 4 GiB of points, 4 GiB of PNG images, 256 MiB per message. For a long drive, convert parts of it with `--start` and `--end`, or record with a split size or duration and convert one `.db3` file at a time. A recording with a non-empty `-wal` or `-journal` file beside it is refused: it was probably not closed, and part of it may be only in that file. The design note `docs/design/v02-b10-ros2-bridge.md` lists every field that is read and every limit.
