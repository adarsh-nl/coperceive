# Live ROS 2 topics

`coperceive ros2 live` subscribes to the topics of a topic configuration on a running ROS 2 system and serves what they carry on this machine's loopback address, `127.0.0.1`, only. The viewer of that address shows poses, LiDAR sweeps and detected boxes as they arrive, and **Record** makes a scene of them, with the camera images. You start the command, and it runs until you stop it with Ctrl-C; nothing else starts it.

!!! warning "Never tried with a real ROS 2 system"

    No real ROS 2 system was reachable where this was built. Everything on this page is tested with a small stand-in for the ROS 2 Python client and with synthetic messages only. Not tried: any real `rclpy`, any real publisher, camera, LiDAR or detector, how many messages the ROS 2 client drops under load, and Ctrl-C with a real client. Commands of ROS 2 itself on this page are named from memory. Check the first session against what you know your robots publish ([First session](#first-session) takes ten steps), and treat a wrong-looking result as a defect to report.

## What it needs

- **Your own ROS 2 installation**, with its Python client `rclpy` importable by the Python that runs Coperceive (3.11 or later). `rclpy` is built for one Python version, so a ROS 2 installation built for an older Python than 3.11 cannot be used.
- **Coperceive with its app** (the extra `app`), installed for that same Python. Coperceive has no extra for ROS 2 and installs nothing of it: `rclpy` belongs to a ROS 2 installation and must fit its version, its middleware and its message packages, so a copy that Coperceive brought along could not talk to your robots reliably.

With ROS 2 sourced in the shell, a virtual environment that can also see the packages of the system's Python is one way:

```bash
source /opt/ros/<distro>/setup.bash
python3 -m venv --system-site-packages ~/coperceive-ros2
~/coperceive-ros2/bin/pip install -e "/path/to/coperceive[app]"
~/coperceive-ros2/bin/python -c "import rclpy, coperceive"
```

The last line prints nothing when both are found. In a shell where `rclpy` cannot be imported, `coperceive ros2 live` says so and stops before it opens a port.

## Configuration

The file is the one `ros2 convert` reads, so it serves a recording and a live session alike ([every key](ros2-recordings.md#configuration-fields)). Two cars, each with a pose, a LiDAR, a camera and a detector:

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
        body_from_sensor: &roof {translation: [0.0, 0.0, 1.8], rotation_xyzw: [0, 0, 0, 1]}
    cameras:
      - topic: /car1/camera/image_raw
        sensor: front
        frame: link
        body_from_sensor: &front {translation: [1.5, 0.0, 1.5], rotation_xyzw: [0, 0, 0, 1]}
    detections:
      - &detector
        topic: /car1/detections
        frame: sensor
        body_from_sensor: *roof
        classes: {"0": car, "1": pedestrian}
        source: single
        layout: vision_msgs_4
  - id: car2
    type: vehicle
    pose: {topic: /car2/odom, frame: world}
    point_clouds:
      - {topic: /car2/points, sensor: lidar, frame: sensor, body_from_sensor: *roof}
    cameras:
      - {topic: /car2/camera/image_raw, sensor: front, frame: link, body_from_sensor: *front}
    detections:
      - {<<: *detector, topic: /car2/detections}
time:
  frames: {topic: /car1/points, tolerance_ms: 50, max_pose_gap_ms: 200}
```

- **Set `time.frames`** unless your poses are stamped with the scan times. Without it, a robot whose topics are stamped independently, the usual case, shows its poses and no LiDAR and no boxes at all, because no pose has exactly their time.
- **Give each detections topic its `layout`.** A live message does not carry its definition; without `layout` the topic is refused.
- All poses must be in the one `world_frame`, and the robots' clocks must agree.

## Look and record

1. In the shell where ROS 2 is sourced, start the session. `--root` is the folder of scenes the server also serves, as for `coperceive serve`; it may hold no scene yet:

    ```bash
    coperceive ros2 live --config topics.yaml --root /data/scenes
    ```

2. Open `http://127.0.0.1:8731/#/viewer` in a browser on the same computer. With a token, enter it under the gear button. The viewer opens on **Live ROS 2 session**, the first entry of its scene list.
3. To keep a part of the drive, give a name and press **Record**, then **Stop and save**. **Open** shows the new scene, with its predictions run if a detector is configured.
4. Stop with Ctrl-C, after saving.

## Topics and messages

- **Topics.** Each configured topic waits until the ROS graph lists it (the graph is asked once a second), then is checked by its type as `ros2 convert` checks a recording's: a pose topic must be a `PoseStamped` or `Odometry`, a point cloud topic a `PointCloud2`, a camera topic an `Image`, a detections topic a `Detection3DArray`. Live messages do not carry their definition, so a detections topic without `layout` in the configuration is refused. A topic listed with another type, or with several types, is refused, and its state says why; the other topics go on. A refused topic is not looked at again: correct the configuration or the publisher and start the session again.
- **Conversion.** Messages are taken in their serialised form and converted by the code of `ros2 convert`: the same frames, the same stamps (`time.stamp`), the same checks, the same reasons for what is skipped, and the same counts as in the summary of `ros2 convert`. The receive time that `time.stamp: receive` and `header_or_receive` use is this machine's clock when the ROS 2 client hands the message on. In `/api/live/items` every item keeps its own time; the time steps of the viewer and of a recording follow `time.frames`.
- **Quality of service.** Topics are subscribed to with the ROS 2 client's sensor-data profile. As far as is known, and not verified with a real ROS 2 system (see the note at the top of this page), that profile keeps only the newest few messages that the session has not taken yet: when messages arrive faster than they are converted (large camera images become PNG files, which takes time), the client drops the older ones before the session sees them, and those are not counted.
- **The buffer.** Converted items wait in memory, numbered from 1 in the order they were converted. Each pose topic keeps its newest 2000 items, each point cloud and camera topic its newest 20, each detections topic its newest 200, and the sweeps, images and boxes (counted as 1 KiB each) of all topics together at most 512 MiB; past a limit the oldest leave first. Nothing waits for a reader: a reader that falls behind finds that the items it did not fetch in time are gone. `/api/live/items` says how many of the items after its `after` number it missed (`missed`), and a sweep, image or message of boxes that has left answers 410. A message larger than the whole buffer is skipped and counted.

## The timeline

The viewer shows the time steps that `ros2 convert` would make of the same messages (see [Time steps](ros2-recordings.md#time-steps)), with the same sweeps and boxes at the same places (one exception is under **Boxes** below). A step appears once every topic has sent something later, usually one message period after it happened; a topic that is silent for 2 seconds is no longer waited for. A step is made once and never changes. While the playhead is on the newest step it moves on with the session. Step back, scrub or play to look at something, then press **Go to the newest step** (or End on the timeline).

**Boxes.** The boxes of a detector are drawn as predictions, in a colour and dash of their own (**Prediction, not evaluated**), and the Predictions block of the left panel hides a source or sets a lowest score (from 0 to 1, or wider when the scores of the step lie outside). Click one to see its class, score, source and, when the detector gives one, its track id. Only the boxes of a topic with `ground_truth: true` are drawn as ground truth. A detector is often slower than the sensors, so a step that is otherwise ready waits for a detector that is behind, at most 1 second; it does not wait for one that has sent nothing yet or is silent for 2 seconds. Boxes that come after their step was made are counted as too late and never drawn at another time.

- **The wait can be shorter than 1 second.** A step has to be made before its poses, sweeps and boxes leave the [buffer](#topics-and-messages), which keeps the newest 20 sweeps of a topic. With a LiDAR at 20 sweeps a second a step is therefore made when it is about 1 second old, at 40 sweeps when it is half a second old, whether its boxes are there or not. Large sweeps that fill the 512 MiB earlier shorten it too. Camera images do not, except those of an agent with a fixed pose when `time.frames` is not set, because they make time steps.
- **One difference from `ros2 convert`.** With `time.frames`, a step takes the message of a detections topic that is nearest to it. When a step was made with the boxes of one message and a nearer one comes afterwards, the live step keeps the boxes it has, and the nearer ones count as too late. A recording takes the nearer message, as `ros2 convert` does.

**Camera images are recorded, and not shown while the session is live.** They would compete with the sweeps for the browser's few connections to the server and for the time of the page. Open the recording to see them.

The **Live session** card at the top of the right panel says what is missing. For each detections topic it counts the boxes that came, that are on the timeline, and that are not, with the reason:

| Count | What it means | What helps |
| --- | --- | --- |
| on the timeline | On their step. | |
| waits for a step | Their step is not made yet. There are always a few. | |
| too late | They came after their step was made. | A faster detector, clocks that agree, or fewer sweeps a second. A recording has these boxes. |
| on no step | The agent has no pose at their time; with `time.frames`, no step is within `tolerance_ms`, or another message of the topic is nearer to the step. | `time.frames`, or a larger tolerance. |
| lost from the live buffer | They left the buffer before their step was made, because another topic held it back. | Leave a slow topic out. |

The other notes of the card:

- **No pose.** An agent without a pose at the step is named, and its sweep is not drawn. No pose is guessed.
- **On no step.** Sweeps whose agent has no pose at their time, or that are further than `tolerance_ms` from a step, are counted, with the setting that helps.
- **Points not read in time.** No step or pose is lost when the page is slow: the server makes the steps in time by itself. The points can be: the server keeps the newest 20 sweeps of a topic, and a sweep that leaves before the page has read it is gone, because the page is slow or because its step was held back (below). Its step is shown without it and says so, and the card counts these sweeps. The page reads the newest sweeps first. It also counts the steps it did not read before they left the timeline (the newest 1200 are kept), for example in a background tab.
- **Held back too long.** A step waits until every topic has gone past it, and the buffer keeps only the newest 20 sweeps of a topic: two seconds at ten sweeps a second, one at twenty. When a topic sends much less often than the LiDARs do, or the clock of one robot is that far behind the others', sweeps leave the buffer before their step can be made. They are missing from the timeline (with `time.frames`, whole steps are, when the sweeps of its topic leave), and the card counts them and names the topics it waited for. Leave a slow topic you do not need out of the configuration, or set the robots' clocks together. A recording is not affected: it keeps every message.
- **Too late.** Messages with a time the timeline has already passed are counted. When you start a replay again, start the session again too.
- **Topics.** A topic without a publisher, a refused topic, and a topic none of whose messages could be converted are listed with the reason.
- **Boxes not shown.** A step shows at most 500 boxes: ground truth first, then the highest scores. The timeline holds at most 50 000; the oldest steps lose theirs first. Both are said at the step.
- **The end.** When the ROS 2 client stops, or the server no longer answers, the card says so. The steps read so far stay.

A step joins the timeline once its points are read or known to be gone, so with large sweeps the timeline can lag behind the session. The timeline holds the newest 1200 steps. The points of older steps stay available as long as the browser's memory limit (Settings, Viewer) allows; a step whose points are gone says so.

## Recording

**Record** keeps every message the session converts, also those the page did not show in time, until **Stop and save**. The scene is then written by the code of `ros2 convert`, `time.frames` included, into a new folder under `--root`. The boxes of detectors go to a predictions run beside it (`predictions/ros2-detections` unless you give another name), and ground truth boxes into the scene, by the [rules of `ros2 convert`](ros2-recordings.md#detected-boxes). A detector that sent no message, or whose topic was refused, gets no run. **What was written** shows the same summary.

- A name that already exists is refused; nothing is ever written over. The same holds for a predictions run that already has a scene of that name, or that was made from other topics or classes.
- Everything is held in memory until you save (at most 4 GiB of points, 4 GiB of images and 1 000 000 boxes, then it stops by itself and asks you to save). **Discard** forgets it.
- When saving fails, neither the scene nor its predictions are left behind, and the recording is kept: choose another name or free some space, then press **Save**.
- Save before you stop the command. A recording that was not saved is lost with it, and the command says so.

**Compared with `ros2 convert`.** For the same messages the scene folder and the predictions run are byte for byte those of `ros2 convert`, apart from the time of writing in `run.json`, and from receive times when `time.stamp` uses them, which are then this computer's. The summary names the configuration as the origin of a detections topic's `layout`.

## First session

This checks a live session against a recording of the same messages. ROS 2 options are from memory; `ros2 bag record --help` and `ros2 bag play --help` show those of your version.

1. In a shell with ROS 2 sourced, run `python -c "import sys, rclpy; print(sys.version)"` with the Python of Coperceive. Expected: a version from 3.11 on, and no error.
2. With the robots publishing, record about a minute of the configured topics: `ros2 bag record -s sqlite3 -o drive <topic> <topic> ...`, then stop with Ctrl-C. Expected: a folder `drive` with `metadata.yaml` and one `.db3` file.
3. Convert it: `coperceive ros2 convert drive --config topics.yaml --out /data/check/drive-1`. Expected: a summary in which every topic has converted messages, and a reason for each one skipped. Then stop the robots' publishers.
4. Start `coperceive ros2 live --config topics.yaml --root /data/live` and open the address it prints. Expected: **Live ROS 2 session** opens, and the card lists every topic as without a publisher.
5. In a second shell, replay without starting: `ros2 bag play drive --start-paused`. Expected: within about two seconds no topic is listed as without a publisher, and none as refused.
6. In the card, give the name `drive-1` and press **Record**; then press the space bar in the replay. Expected: steps appear within one to two seconds of the replay, the LiDAR sweeps and the boxes stand where they should, and the timeline follows.
7. Let the replay end and look at the card. Expected: the boxes of each detections topic are on the timeline; "too late", "on no step" and "lost" are 0, or small with a reason that fits your detector.
8. Press **Stop and save**. Expected: "Saved as drive-1", and under **What was written** the counts of step 3.
9. Run `diff -r /data/check/drive-1 /data/live/drive-1`, and the same for `/data/check/predictions` and `/data/live/predictions`. Expected: no difference but `created_utc` in `run.json` (with `time.stamp: header`). If counts are lower in the live scene, the ROS 2 client dropped messages: replay slower with `--rate 0.5`.
10. Press Ctrl-C in the shell of the live session. Expected: it ends within a few seconds without an error. Report what differed, with your ROS 2 distribution, middleware and Python version.

## Troubleshooting

| What you see | What to do |
| --- | --- |
| The command says that `rclpy` cannot be imported | Source ROS 2 in this shell, and use a Python of the version ROS 2 was built for. |
| A topic stays without a publisher | Compare its name with `ros2 topic list` in the same shell, and `ROS_DOMAIN_ID` with the robots'. |
| A topic is refused | The note says why: usually another message type, or a detections topic without `layout`. Correct it and start the session again. |
| "none of N messages converted" | The reason follows. `frame_id is not the world_frame` means that poses are in another frame than the configuration names. |
| No LiDAR is drawn | Set `time.frames`. |
| Boxes are always too late | The detector is more than about a second behind (less with a [fast LiDAR](#the-timeline)), or its messages carry the time of the result instead of the time of the sweep. |
| Boxes stand turned or beside the objects | `frame` or `body_from_sensor` of the topic is wrong, or the detector's x axis is not the length of the box. |
| The session was fine and shows nothing after a replay starts again | Its times are in the past of the timeline. Start the session again too. |

## Routes

The routes are under `/api`, with the token and address rules below. All but the last are `GET` routes that change nothing.

| Route | Answer |
| --- | --- |
| `/api/live/status` | The world frame, the stamp choice, each agent (with its fixed pose, if any), each sensor's place on its agent, each topic's state (`waiting`, `subscribed` or `refused`, with the problem), its counts (read, converted, skipped by reason, notes, `frame_id` values, items that left the buffer; for detections also the source, whether the configuration calls them ground truth, and class ids that are not listed), whether the ROS 2 client is running, and the buffer's size and limits. |
| `/api/live/items?after=N&limit=M` | The items numbered above `N` (default 0), oldest first, at most `M` (1 to 1000, default 200): topic, agent, sensor, kind (`pose`, `points`, `image` or `boxes`), time in microseconds, receive time, the pose (`world ← body`) of a pose, the number of points of a sweep, the size of an image, the number of boxes. Then the newest number, the oldest number still held, and `missed`. |
| `/api/live/items/{seq}/points` | One sweep as the scene format stores it: little-endian float32 `x y z intensity` per point, in the sensor's own frame (its place is in the status). |
| `/api/live/items/{seq}/image` | One camera image as the PNG file `ros2 convert` would write for it. |
| `/api/live/items/{seq}/boxes` | The boxes of one detections message: class, score, id, centre, size and rotation, in the frame the answer names (`body` or `world`), with `ground_truth` and `source` as the configuration gives them. |
| `/api/live/scene`, `/api/live/frame?time_us=T`, `/api/live/points?time_us=T&agent_id=A&sensor_id=S` | The session's summary, one time step, and one sweep in the world, in the form of the scene routes the viewer uses. A step or sweep that is no longer kept answers 410. |
| `/api/live/steps?after=N&limit=M` | The time steps numbered above `N`, oldest first, each with its boxes, then the server's counts for the card above (sweeps drawn and on no step, messages held back too long or too late, the boxes of each detections topic), the `time.frames` topic and the state of the recording. |
| `POST /api/live/recording`, `/api/live/recording/save`, `/api/live/recording/discard` | Start a recording (`{"scene_id": "yard-run-4"}`, with `run_id` for another name of the predictions run), write it, or forget it. They need the header `X-Coperceive-Request: 1`, as every writing route of the app. |

On a server not started by `coperceive ros2 live` these routes answer 404, the desktop app's own server included: a live session is a second server beside it, on its own port, with its own token.

## Address and token

The server is the app's own server, bound to `127.0.0.1` only; there is no option for another address. `--port` chooses its port (default 8731), and `--port 0` with `--port-file PATH` lets the system pick a free one and writes `port=<n>` to that file, as `coperceive serve --port-file` does. With a token (`--token-file PATH`, a file you own with mode 0600 or 0400, or the `COPERCEIVE_TOKEN` environment variable), every `/api` request needs `Authorization: Bearer <token>`. Without one, only requests addressed to `127.0.0.1`, `localhost` or `[::1]` on the server's port are answered, as for `coperceive serve`. The session subscribes and reads: it publishes nothing to the ROS 2 system. It writes nothing but the scenes you record and their predictions runs.

