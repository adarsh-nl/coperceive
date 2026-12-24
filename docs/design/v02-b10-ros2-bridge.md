# v0.2 B10: ROS 2 bridge

Written on 2026-12-22 against `release/v0.2.0` at `fb2198b`. This note covers the whole item and is kept up to date by each part. User documentation of the first part: [ROS 2 recordings](../guides/ros2-recordings.md).

## What the item is

An optional bridge from ROS 2 to the app: configured topics per agent (poses, point clouds, images, detections) shown live in the viewer and recorded in the app's scene format. It is optional in the strict sense: a user who does not use it installs nothing more, and nothing in the app imports ROS unless the user starts the live part.

## What existed on the base

- Nothing ROS-related.
- The scene format, schema 1 ([format](../spec/format.md)): one folder per scene, poses `world ← body` as a unit quaternion `(qw, qx, qy, qz)` and a translation in metres, times in integer microseconds, point sweeps as little-endian float32 `x y z intensity` in the sensor frame, images as paths. `coperceive.store.write_scene` is its one writer.
- The adapters' ingest driver writes a marker `COMPLETE.json` beside the scene; the desktop app opens a folder only when it is there. Folders whose name ends in `.partial` are hidden from the library.
- The viewer steps through the pose times of the scene and draws a sweep only at a step where its agent has a pose at that same microsecond (`coperceive/viewdata.py`, `frame_document`). `coperceive validate` counts two agents without a common pose time as a hard failure. ROS data is not like that: each topic has its own stamps.
- A live session over server-sent events is designed in ADR 0011 and not built; the viewer's time list is fixed when a scene opens.

## Parts

| Part | Content |
| --- | --- |
| b10a (this part) | A recorded bag to one scene: the rosbag2 SQLite reader, the CDR decoder for poses and point clouds, the topic configuration, the conversion and `coperceive ros2 convert`. No ROS 2 installation is used. |
| b10a2 | Images (PNG files beside the scene, written with Pillow, which the package already depends on) and boxes from detections, through the same command; a time window for long recordings; common time steps for recordings whose topics are stamped independently (sweeps moved to the nearest step within a stated tolerance, poses interpolated only on request). Moved out of b10a, which would otherwise have been too large for one pull request. |
| b10b | The live provider: a process the user starts explicitly, which imports the user's own ROS 2 Python client lazily, subscribes to the configured topics and serves them through local routes of the app's existing server. Loopback only, no new port. |
| b10c | The viewer's growing timeline and the Record button, which writes what was shown through the same conversion code. |
| b10d | Documentation, the optional install, and the verification on a real ROS 2 system, or the statement that none was reachable. |

## The recording reader (b10a)

The input is one `.db3` file, or the rosbag2 folder that holds exactly one. When `metadata.yaml` is beside it, it is read first, also when the user gives the `.db3` file itself: it describes the recording the file belongs to (how it is stored and compressed, and the type of each topic; a recording whose messages are compressed one by one is still a valid SQLite file, and only `metadata.yaml` says so: from memory of rosbag2, unverified). Its list of files is used, and checked, only when the folder is given: a file the user names is the file that is read, so a refusal of that list advises giving the file itself. A refusal of the whole `metadata.yaml` advises by what was given: for a folder, the `.db3` file from a folder without `metadata.yaml`; for a file, a copy of it in a folder without `metadata.yaml`. It is an untrusted file too: at most 4 MiB, and one flat pass over the YAML parser's events refuses any anchor or alias (merge keys that repeat an alias make the loader build a mapping that doubles at every level; read in the PyYAML source), nesting deeper than 16 levels (the loader recurses) and an unquoted or tagged value longer than 4096 characters (the loader builds a base-60 number such as `1:2:3` digit by digit, in time that grows with the square of its length; a quoted text may be longer) before `yaml.safe_load` sees the text. Whatever the loader then raises, of any exception type (on an explicitly tagged value it raises plain `IndexError`, `KeyError` or `AttributeError`; read in the PyYAML source), becomes the one refusal "is not readable YAML". Values of the file that a refusal prints are escaped and cut to 80 characters. Then, under the key `rosbag2_bagfile_information`: `storage_identifier` must be `sqlite3`, `compression_mode` and `compression_format` must be empty, `relative_file_paths`, when a folder is given, must be plain file names of at most 256 characters without control characters (when the list is empty the folder's `*.db3` files are taken instead), and the `(name, type)` rows of `topics_with_message_count` (each under `topic_metadata`) must agree with the database. The database is the authority for topics, because it carries the ids the messages refer to.

Tables and columns relied on, and nothing else (from memory, like the keys above; see Risks): `topics(id, name, type, serialization_format)` and `messages(id, topic_id, timestamp, data)`, where `timestamp` is the receive time in nanoseconds. Both must be real tables (a view of that name is refused) with those columns. Messages are read in `id` order, which needs no sort. The messages of topics that are not converted are only counted: one pass over the messages table that fetches nothing but `topic_id` (`SELECT topic_id FROM messages`, no sort and no grouping in SQLite), tallied in Python for the ids of the topics table only. The tally therefore has at most one entry per topic (at most 10 000), whatever the file holds, and a message whose topic id is not in the topics table is not counted. A `GROUP BY topic_id` was not used: without an index on `topic_id` SQLite groups by sorting every row in a temporary structure, which grows with the number of messages (from memory of SQLite's query planner; unverified). `PRAGMA temp_store = MEMORY` keeps any temporary structure a query needs in memory, so no temporary file is written.

The file is opened through `sqlite3` with `mode=ro&immutable=1` and `PRAGMA trusted_schema = OFF`: nothing is written beside the recording, not even a lock or journal file. Because an immutable connection does not replay a write-ahead log, a non-empty `-wal` or `-journal` file beside the recording is refused (the recorder did not close it). Refused with a message that says what to do: MCAP (by `metadata.yaml`, by file name in a folder, or by the first bytes of the file), compressed recordings, a folder with several `.db3` files (each file is its own scene), a file that is not SQLite, a missing table or column, a topic serialised as anything but `cdr`. When the topics table names one topic twice, the row with the higher id is the topic's type and format; the messages of any other row of that name whose type or serialization format differs are skipped and counted, never decoded.

## Message layouts

**Written from memory of the public definitions; to be verified against a reference copy of the definitions before the item is called done.** Nothing in this section has been checked against a ROS 2 installation or a real recording. The tests encode synthetic messages with an encoder written from this same list, so they show that encoder and decoder agree, not that the list is right.

Serialisation (plain CDR as ROS 2 writes it): 4 bytes of encapsulation (`00 00` big-endian or `00 01` little-endian, then two option bytes; any other identifier is refused), then the body. Every primitive is aligned to its own size, counted from the start of the body. `string` is a `uint32` length that includes the terminating NUL, then the bytes. A sequence `T[]` is a `uint32` count, then the elements. A fixed array `T[n]` has no count. `bool` is one byte. A decoded message may be followed by at most 3 bytes; more means the recording's definition differs from this list, and the message is skipped.

| Type | Fields in order (read: plain; passed over: in brackets) |
| --- | --- |
| `builtin_interfaces/msg/Time` | `int32 sec`, `uint32 nanosec` |
| `std_msgs/msg/Header` | `Time stamp`, `string frame_id` |
| `geometry_msgs/msg/Pose` | `Point position` = `float64 x, y, z`; `Quaternion orientation` = `float64 x, y, z, w` |
| `geometry_msgs/msg/PoseStamped` | `Header header`, `Pose pose` |
| `nav_msgs/msg/Odometry` | `Header header`, [`string child_frame_id`], `PoseWithCovariance pose` = `Pose pose`, [`float64[36] covariance`]; [`TwistWithCovariance twist` = `Twist twist` = `Vector3 linear`, `Vector3 angular` (six `float64`), `float64[36] covariance`] |
| `sensor_msgs/msg/PointCloud2` | `Header header`, `uint32 height`, `uint32 width`, `PointField[] fields`, `bool is_bigendian`, `uint32 point_step`, `uint32 row_step`, `uint8[] data`, `bool is_dense` |
| `sensor_msgs/msg/PointField` | `string name`, `uint32 offset`, `uint8 datatype`, `uint32 count`; datatype 1 INT8, 2 UINT8, 3 INT16, 4 UINT16, 5 INT32, 6 UINT32, 7 FLOAT32, 8 FLOAT64 |

Planned for b10a2 and not decoded in this part (same warning): `sensor_msgs/msg/Image` = `Header header`, `uint32 height`, `uint32 width`, `string encoding`, `uint8 is_bigendian`, `uint32 step`, `uint8[] data`; `vision_msgs/msg/Detection3DArray` = `Header header`, `Detection3D[] detections`, with `Detection3D` = `Header header`, `ObjectHypothesisWithPose[] results` (`string class_id`, `float64 score`, `PoseWithCovariance pose`), `BoundingBox3D bbox` (`Pose center`, `Vector3 size`), `string id`. That is the layout of the 4.x releases of `vision_msgs` as remembered; earlier releases differ, which is the main reason detections wait for a reference copy.

## Topic configuration

A YAML file, version 1, checked by a hand-written validator like every other format of the package; an unknown key is an error. The field table is in the guide. Per agent: an id, a type, the pose (a `PoseStamped` or `Odometry` topic, or a fixed pose for an agent that never moves) and its point cloud topics, each with a sensor id and the frame its points are in. The configuration states frames; the converter never infers one from a `frame_id` and never reads `tf`. The scene's id is not in the file: it is the name of the output folder, so the two cannot disagree (the result bundle export refuses a scene whose id differs from its folder name).

## Frames and time rules

- **Axes.** ROS uses x forward, y left, z up, right-handed, metres (REP 103, cited from memory). That is the scene's body convention, so no axis is remapped and no sign changes. A ROS quaternion is stored `x, y, z, w`; the scene stores `qw, qx, qy, qz`. The conversion is that reordering and nothing else: `(qw, qx, qy, qz) = (w, x, y, z)`, `(tx, ty, tz) = position`.
- **Worked example.** A ROS pose with `position = (10, 2, 0)` and `orientation = (x 0, y 0, z 0.7071068, w 0.7071068)` is a yaw of +90°. It is stored as `qw 0.7071068, qx 0, qy 0, qz 0.7071068, tx 10, ty 2, tz 0`, and it takes the body point `(1, 0, 0)` (one metre ahead) to the world point `(10, 3, 0)`: the agent faces world +y. Reading the four numbers in the wrong order, or flipping a sign, moves that point; `tests/test_ros2_recordings.py` holds a quarter turn about each axis and a general roll, pitch, yaw against `SE3.from_rpy_deg`.
- **Not a rotation.** A quaternion whose length differs from 1 by more than 0.001 (for example an all-zero quaternion, which a publisher may leave when it does not fill the orientation; unverified) is not repaired: the message is skipped and counted. Within that tolerance it is normalised.
- **World frame.** The configuration names the scene's `world_frame`. A pose message whose `header.frame_id` is another name is skipped and counted, so a per-robot `odom` frame cannot pass as a shared world. A pose is `world ← body`; `child_frame_id` is not read.
- **Point frames.** `frame: body` means the points are in the agent's body frame; `frame: sensor` needs `body_from_sensor`, the sensor's place on the agent (translation and `rotation_xyzw`). The `frame_id` values seen on each topic are printed so the user can check them; they are not interpreted.
- **Time.** `time_us = sec * 1 000 000 + nanosec // 1000`; a `nanosec` of a second or more is skipped. `time.stamp` chooses the source: `header` (default, always the header's stamp, zero included), `header_or_receive` (the bag's receive time, nanoseconds `// 1000`, only where the header's stamp is zero) or `receive`. The choice is written into the scene's `clock.scale_note`. Two messages of one topic at the same microsecond: the first recorded is kept, the other counted. In `header` mode a topic whose stamps are all zero therefore keeps one message; the summary counts the zero stamps of each topic and names `header_or_receive`.
- **Time steps.** Every message keeps its own time: nothing is moved and nothing is interpolated. The summary warns how many sweeps have no pose of their agent at the same time (the viewer will not draw them). A fixed pose is written at the times of its agent's own sweeps, so an agent with a fixed pose and no point cloud topic is refused. This fits a recording whose poses are stamped with the scan times; common time steps for other recordings are part b10a2.

## Point clouds

The fields named `x`, `y`, `z` (FLOAT32 or FLOAT64, count 1) and, when present, `intensity` (any of the eight datatypes, count 1) are read at their offsets, with the byte order `is_bigendian` gives, whatever lies between them and after each row (`point_step`, `row_step`). A point whose x, y or z is not finite as float32 is left out and counted, whether or not `is_dense` is set; an intensity that is missing or not finite is 0. Intensity is stored as the number in the message, with no rescaling. A cloud with a missing or duplicated field, another datatype, a `point_step` above the limit, or sizes that do not fit its data is skipped with the reason. The decoding uses `array` and byte slicing from the standard library. Invalid points are removed through one mask byte per point, column by column; no list or object per point is kept, so the memory of one message stays a small multiple of its size.

## What is written

Nothing is created until every message is read and the scene is built. Then the scene is written by `write_scene` into a sibling folder `<name>.<pid>.partial`, given `COMPLETE.json` (`adapter: ros2-recording`) and renamed into place; on a failure that folder and any parent folders this run created are removed, and nothing else is touched. A `.partial` folder left by an earlier run is refused, not reused. The output must be new or an empty folder, must not be a link, must have a name that can be a scene id, and must not be inside the recording's folder. The printed summary gives, per topic, messages read, converted and skipped with each reason, what was left out inside converted messages, the `frame_id` values seen, the topics of the recording that were not read with their message counts by type, and the scene's totals. For every topic, read = converted + skipped.

## Limits

| Limit | Value |
| --- | --- |
| One serialised message | 256 MiB (checked by `typeof(data)` and `length(data)` in SQL before the bytes are fetched) |
| A string in a message (frame id, field name) | 4096 bytes |
| A topic name or type name in the database | 256 characters |
| Entries of a point field table | 256 |
| `point_step` | 4096 bytes |
| Point bytes of one scene | 4 GiB (the scene is held in memory until it is written) |
| `metadata.yaml`: size, nesting, an unquoted or tagged value; topics in one file | 4 MiB, 16 levels, 4096 characters; 10 000 |
| Distinct skip reasons kept per topic; types of unread topics | 12, then "other reasons"; 12, then "other types" |

## Risks and what is unverified

- The layouts and the SQLite schema above are from memory. A wrong layout fails loudly in most cases (lengths that do not fit, trailing bytes), but a real recording is the only proof. Recordings padded with more than 3 trailing bytes by some middleware would be skipped wrongly; unverified.
- Also from memory and unverified, to be checked against a reference copy with the layouts: the key names of `metadata.yaml` named above, the values `sqlite3` and `cdr`, and that both compression values are empty for a recording that is not compressed; the first bytes of an MCAP file (`89 4D 43 41 50`); that `messages.timestamp` is the receive time in nanoseconds; the encapsulation identifiers `00 00` and `00 01` for plain CDR; that rosbag2 leaves a `-wal` or `-journal` file beside a recording that was not closed, and that an immutable SQLite connection passes over such a log instead of replaying it (the reason for that refusal); that no rosbag2 writer emits YAML anchors or an unquoted value longer than 4096 characters; that a publisher which does not fill an orientation leaves it all zero (the ROS 2 definition may give `w` a default of 1, in which case such a pose reads as "no rotation" and is not skipped); and that 16 levels of nesting are enough for the `metadata.yaml` of every rosbag2 release (newer releases nest QoS settings).
- The commands the refusal messages suggest (`ros2 bag convert`, recording with the sqlite3 storage) are named from memory.
- A scene is held in memory. Long recordings need the time window of b10a2; until then the user converts one file of a split recording.
- SQLite itself parses an untrusted file. The connection is read-only and immutable, and views and triggers are not trusted, but a defect in the SQLite library is outside this code.
- Agents whose sensors are not triggered together share no time step in this part: their sweeps and poses keep their own times, the viewer draws only the sweeps that have a pose at the same microsecond, and `coperceive validate` counts agents without a common pose time as a hard failure. Common time steps are part b10a2.
