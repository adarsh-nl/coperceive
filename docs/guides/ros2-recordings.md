# ROS 2 recordings

`coperceive ros2 convert` turns a recorded ROS 2 bag into one scene: each agent's poses and LiDAR sweeps. It needs no ROS 2 installation and imports nothing of ROS; it reads the recording file directly and never writes to it.

**Not yet verified on a real recording.** The reader was written from memory of the public message definitions and is tested with synthetic recordings only. Check the first scene you convert against what you know of the drive, and treat a wrong-looking result as a defect to report.

## What is read

| | |
| --- | --- |
| Storage | The rosbag2 **sqlite3** storage: one `.db3` file, or the folder that holds it and `metadata.yaml`. A `metadata.yaml` beside the `.db3` file is read also when you give the file itself; only its list of files is then not used. MCAP and compressed recordings are refused with a message that says how to convert them. |
| Poses | `geometry_msgs/msg/PoseStamped` and `nav_msgs/msg/Odometry` (the pose; covariance and twist are not read). |
| Point clouds | `sensor_msgs/msg/PointCloud2` with fields named `x`, `y`, `z` (32- or 64-bit float) and, if present, `intensity`. |
| Not read yet | Images, detections, `tf`. Other topics in the recording are counted in the summary and left alone. |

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
      - id: rsu1
        type: infrastructure
        pose: {fixed: {translation: [12.0, -4.0, 6.0], rotation_xyzw: [0, 0, 0, 1]}, frame: world}
        point_clouds:
          - {topic: /rsu1/points, sensor: lidar, frame: body}
    ```

2. Convert. The output folder must be new or empty, and outside the recording's folder. Its name becomes the scene's id (here `yard-run-3`):

    ```bash
    coperceive ros2 convert /data/bags/yard-run-3 --config topics.yaml --out /data/scenes/yard-run-3
    ```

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
| `agents[].pose.fixed` | one of the two | `translation: [x, y, z]` in metres and `rotation_xyzw: [x, y, z, w]`, for an agent that never moves. It is written at the times of the agent's own point clouds; an agent with a fixed pose and no point cloud topic is refused. |
| `agents[].point_clouds[].topic` | yes | A `PointCloud2` topic. A topic has one role on one agent. |
| `agents[].point_clouds[].sensor` | yes | The sensor's id in the scene. Unique on the agent. |
| `agents[].point_clouds[].frame` | yes | `body` when the points are in the agent's body frame; `sensor` when they are in the sensor's own frame, and then `body_from_sensor` says where the sensor sits. |
| `agents[].point_clouds[].body_from_sensor` | with `frame: sensor` | `translation` and `rotation_xyzw`, as for `fixed`. The converter does not read `tf`. |
| `time.stamp` | no | `header` (default): the message header's stamp. `header_or_receive`: the recording's receive time where the header's stamp is zero. `receive`: always the receive time. With `header`, the summary counts the stamps that are zero: if a topic's stamps are all zero, only one of its messages can be kept, and `header_or_receive` is the setting to use. |

A quaternion is written in ROS order, `x, y, z, w`, and must have length 1: `[0, 0, 0, 1]` is no rotation, `[0, 0, 0.7071068, 0.7071068]` is a quarter turn to the left.

## Time steps

The viewer steps through the scene's pose times and draws a sweep only at a step where its agent has a pose at exactly that time. In a ROS recording every topic has its own stamps, and the converter keeps every message's own time: nothing is moved and nothing is interpolated. The summary warns how many sweeps have no pose at their time.

This fits a recording whose poses are stamped with the scan times. From any other recording the scene still holds every pose and every sweep, but the viewer draws only the sweeps that share a time with a pose of their agent, and `coperceive validate` counts a pose time that another agent lacks as a hard failure (with `--strict` it then exits 1).

Times are whole microseconds: `sec * 1 000 000 + nanosec // 1000`.

## The summary

One line per configured topic gives the messages read, converted and skipped, then one line per reason (for example `skipped 3: frame_id is not the world_frame of the configuration`, or `points left out because x, y or z is not finite: 12`) and the `frame_id` values seen on that topic. The topics of the recording that were not read are counted by type, with their messages. What cannot be converted is counted and left out; nothing is guessed. A message whose bytes do not fit the expected layout is skipped as `not decoded`.

## Limits

One recording file becomes one scene, held in memory while it is written: at most 4 GiB of points, 256 MiB per message. For a long drive, record with a split size or duration and convert one `.db3` file at a time. A recording with a non-empty `-wal` or `-journal` file beside it is refused: it was probably not closed, and part of it may be only in that file. The design note `docs/design/v02-b10-ros2-bridge.md` lists every field that is read and every limit.
