# Transmitted features, format 1

In intermediate fusion every agent but one sends its feature maps to the agent that fuses them. A model plugin can count the bytes of what each agent sends, frame by frame, and `coperceive model run` writes the counts beside the boxes. This page is the contract: what is counted, the record it is the length of, the `result` key that carries the sizes, the file of a scene, and the entry in `run.json`. The OpenCOOD plugin is the first writer, with its option `transmit_bits` ([its page](../models/opencood.md#measure-and-quantise-transmitted-features)).

## What a size is

A size is the length in bytes of a **record that was written**: the plugin takes the agent's tensor out of the model during the forward pass, serialises it as below, and counts the result. It is never worked out from a shape or a configuration. With fewer than 32 bits, the record is also decoded again and the model goes on with the decoded values, so the run's boxes are those a receiver of exactly these bytes gets.

Not included: message headers, framing, retransmission, the pose and time a real message needs, and any further lossless compression.

A size that was not measured is **absent, never zero**. A frame without an entry was not measured (the model did not run, or the plugin did not report it). An agent that a measured frame does not name sent nothing in it (out of communication range, over the model's limit on the number of agents (`max_cav` in OpenCOOD), left out by `--agents`, no data at that time, or the receiver itself). A measured frame with no agents at all is a receiver that was alone.

## The record

One record per agent and transmitted tensor. All numbers are little-endian.

| Offset | Type | Meaning |
| --- | --- | --- |
| 0 | uint32 × 3 | `channels`, `rows`, `cols` |
| 12 | uint32 | `bits`: 32, 16, 8, 4 or 2 |
| 16 | float64 | `offset`: the tensor's smallest value; 0 for 32 bits |
| 24 | float64 | `step`; 0 for 32 bits |
| 32 | | the values, channel by channel, row by row |

- **32 bits**: each value as float32. Nothing is lost, and the boxes are those of a run that does not measure.
- **16, 8, 4 or 2 bits**: uniform quantisation over the tensor's own range. With `n = 2^bits - 1`, `step = (max - min) / n`, the stored code is `q = round((value - min) / step)` with halves rounded to even, and the receiver reads `min + step · q`. The error is at most `step / 2`, plus the rounding to float32. A constant tensor has `step` 0 and codes 0. A value that is not finite has no code: the frame is answered with an error.
- **Packing**: 16-bit codes are uint16 and 8-bit codes one byte each. Below 8 bits, several codes share a byte, the first in its lowest bits; unused bits of the last byte are 0.

So a record of `V` values has `32 + ceil(V · bits / 8)` bytes. The formula describes the record and is not how the size is obtained.

**Worked example.** The five values 0, 1, 2, 3, 6 at 2 bits: `step` is 6 / 3 = 2, the codes are 0, 0 (0.5 rounds to even), 1, 2 (1.5 rounds to even), 3. The first byte is 0 + 0·4 + 1·16 + 2·64 = 144, the second is 3: 34 bytes with the header. The receiver reads 0, 0, 2, 4, 6.

## The `result` key

A child adds `transmitted` to the `result` of a frame it measured ([model-plugin spec](model-plugin.md#protocol)):

```json
"transmitted": {"bits": 8, "layers": ["naive_compressor.encoder"], "receiver": "650", "agents": {"641": 67616}}
```

(The number is an illustration, not a measurement.)

| Key | Meaning |
| --- | --- |
| `bits` | The bit width of the records: 32, 16, 8, 4 or 2. |
| `layers` | The tensors every agent sends, 1 to 64 different names, as the plugin names them. For people; nothing is looked up by them. |
| `receiver` | The agent that receives: the one the model fuses into. |
| `agents` | Agent id to bytes, summed over `layers`. A whole number above 0. The receiver is not listed. |

The parent refuses any other key, type or value, an agent that is not one of the run's agents in the scene, and a scene whose frames differ in `bits` or `layers`. Such a run ends as `partial` with a reason that starts `plugin_error: result.transmitted`, and the scene is not written.

## The file of a scene

`<predictions root>/<run_id>/<scene_id>/transmitted.json` is written by the parent, whole, when the scene is complete and at least one of its frames was measured. It holds no path. A scene folder that is a link is not written through: the run ends as `partial` with that reason.

```json
{"format": "coperceive-transmitted", "format_version": 1, "scene_id": "coop", "bits": 8,
 "layers": ["naive_compressor.encoder"],
 "frames": [{"time_us": 100000, "receiver": "650", "agents": {"641": 67616}}]}
```

`frames` is in time order. A reader refuses any other key (`coperceive.models.transmitted.parse_sizes`).

## `run.json`

`provenance.transmitted_features` is present when a scene of the run folder has a sizes file: `format`, `format_version` and `scenes`, one entry per scene with `file` (relative to the run folder), `sha256` of the file, `bits`, `frames` (measured frames) and `transmitted_bytes` (summed over the scene's frames and agents).

- A scene that is written again loses its file and its entry first: they belonged to the earlier boxes.
- Every other scene keeps its entry while its file is still the recorded one (same SHA-256).
- The sizes are part of the cached result of a scene, so a scene served from the cache has the same file. An option that changes them is part of the cache's comparison like every other option.

A plugin that reports no sizes writes none of these: no key, no file, no entry.
