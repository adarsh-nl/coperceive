# Search scenes

Find the prepared scenes, and the moments in them, that match a description such as "three or more agents and a pedestrian within 10 m". You write the description in a small query language. The search is deterministic: the same scenes and the same query always give the same list, in the same order.

## Steps

Build the index once. It reads each scene's manifest and its pose, box and object tables; point clouds and images are not read.

```bash
coperceive scenes index /data/scenes
```

`/data/scenes` is the folder that holds your scene folders, directly or one folder below (`/data/scenes/<dataset>/<scene>`, the layout of the app's library; there a scene counts once it is complete, that is, once it has `COMPLETE.json`). A folder you may not list is skipped, as the app's library skips it. The index is written to `/data/scenes/.coperceive-index/scenes.json`. Use `--index PATH` to keep it somewhere else, for example when the scenes folder is read-only: the command checks that it can write the file before it reads any scene, and says so if it cannot. The index is never written inside a scene folder.

Then search:

```bash
coperceive scenes search /data/scenes 'agents >= 3 and sample.boxes[pedestrian] >= 2'
```

It prints, for example:

```text
query: agents >= 3 and sample.boxes[pedestrian] >= 2
scenes searched: 12, matching: 2
junction-a	opv2v/junction-a	time_us=4200000	sample=42	matched=7
junction-c	opv2v/junction-c	time_us=600000	sample=6	matched=1
```

Each line is one scene: its id, its path under the folder, the time and the number of the first matching sample, and how many samples match (`matched=scene` when the query has no per-sample test). Open the scene in the viewer and move the scrubber to that sample; sample numbers start at 0. Put the query in single quotes so the shell leaves `>`, `(` and `"` alone. `--json` prints the same result for a program, with every matching sample time.

Run `coperceive scenes index` again after you add, change or remove scenes. Only new and changed scenes are read. A search tells you when the index is out of date and still answers from the index as it is; `--no-check` skips that comparison. A scene that could not be indexed (the index command names it and why) is counted there as new or unreadable until its folder is repaired or removed.

## Writing a query

A query is one or more tests joined with `and`, `or` and `not`. `and` binds tighter than `or`; use parentheses to group.

| Test | Meaning |
| --- | --- |
| `agents >= 3` | A number field compared with `=`, `!=`, `<`, `<=`, `>` or `>=`. |
| `duration in 10s..20s` | A number in a range, both ends included. |
| `agents in (2, 4)` | A number, or a text, that is one of a list. |
| `dataset = opv2v`, `town != "Town 03"` | A text field equal, or not equal, to a value. Text is case sensitive. |
| `id contains "2021_08"` | A text field that contains the value. |
| `classes has pedestrian` | A set field that has the value. |
| `classes has any (car, truck)`, `classes has all (car, truck)` | A set field that has at least one, or every one, of a list. |
| `recorded(weather)` | True when the scene has a value for the field. |

A field on its own describes the whole scene. With `sample.` in front it describes one sample (one step of the viewer's scrubber), and the search lists the samples where the whole query is true: `agents >= 3 and sample.range.min < 10m` finds the moments with a box closer than 10 m, in scenes with three or more agents. For a whole scene a count runs over every sample and a distance over every box and sample; write `sample.` in front to ask about one moment.

| Field | Kind | What it is |
| --- | --- | --- |
| `id`, `dataset`, `town`, `weather`, `time_of_day` | text, scene only | Scene id; the adapter that prepared the scene (`opv2v`, `v2xset`, `griffin`, …); the last part of the map name; weather and time of day, when the scene states them (see below). |
| `samples`, `duration` | number, scene only | Number of samples (distinct pose times); time from the first to the last sample, so 150 samples at 10 Hz are 14.9 s. The app's Library shows one sample step more (15.0 s) and takes its sample count from `COMPLETE.json`, so its two columns can differ from these. |
| `agents`, `agents[TYPE]` | number | Agents, or agents of one type: `vehicle`, `uav`, `infrastructure`, `other`. Per sample: the agents with a pose at that sample. |
| `agent_types` | set | The agent types present. |
| `boxes`, `boxes[CLASS]` | number | Annotation boxes, or boxes of one class: one for each agent that annotates the object, so a pedestrian that two agents annotate counts twice at a sample. For a whole scene the count runs over every sample (that pedestrian in 100 samples is 200); use `sample.boxes` for one moment. |
| `classes` | set | The classes with at least one box (for a whole scene: in any sample). |
| `range.min`, `range.median`, `range.max` | distance | Horizontal distance from a box to the agent that recorded it. |
| `agent_distance.min`, `agent_distance.max` | distance | Horizontal distance between two agents at the same sample. |
| `seen_by.one`, `seen_by.many` | number | Tracked objects that one agent, or more than one agent, has in its own box list at the same sample. For a whole scene: `seen_by.many` counts the objects that more than one agent has in at least one sample, and `seen_by.one` the other tracked objects. Only for datasets that record who observed an object (OPV2V, Griffin). |
| `visibility.min` | number | The smallest visibility value stored with a box, as the dataset writes it. The scene format sets no range for it; the evaluation's occlusion bins read it as a fraction from 0 to 1. |
| `sample.time`, `sample.index` | number, sample only | Time since the scene's first sample; the sample's number, from 0. |

`weather` and `time_of_day` are read from the agents' `platform` values named `weather` and `time_of_day` in the scene's `manifest.json`, when every agent that states one agrees; `town` comes from `platform.map_name` the same way. No built-in dataset adapter writes those two today, and neither does the bring-your-own (generic) adapter. A scene has them when the `platform` block of a custom adapter manifest sets them, or when the scene was written with them.

Values: a number may carry a unit, `m` or `km` for a distance and `s` or `ms` for a duration; without a unit a distance is in metres and a duration in seconds. A unit is exact: `700ms` and `0.7s` are the same value, and `sample.time = 700ms` matches the sample 0.7 s after the first. Text is a plain word (letters, digits, `_`, `-`, starting with a letter or `_`) or anything in double quotes; inside quotes write `\"` for a quote and `\\` for a backslash. Text that starts with a digit, contains a space, or is one of the reserved words (`and`, `or`, `not`, `in`, `has`, `any`, `all`, `contains`, `recorded`, `sample`) needs the quotes. Reserved words may be written in any case; field names are lower case.

### Not recorded is not "no"

No built-in dataset stores weather or time of day today, most datasets store no visibility, and only two record who saw an object. A test on a fact the scene does not have is neither true nor false, and `not` does not turn it into true: `not weather = rain` finds scenes whose recorded weather is something else, not scenes without weather. The result says so, for example `no value: weather in 12 of 12 scenes`. Use `recorded(weather)` or `not recorded(weather)` to ask for exactly that. A fact can also be missing for one sample only: `sample.range.min` has no value at a sample without boxes.

A class name that occurs in no indexed scene is reported as `unknown class`, which usually means a typo.

### More examples

```text
dataset = griffin and agents[uav] >= 1 and classes has any (pedestrian, cyclist)
sample.agent_distance.max > 80m and sample.boxes >= 20
seen_by.many = 0 and recorded(seen_by.one)
sample.time in 2s..5s and sample.boxes[car] in 5..10 and not sample.classes has truck
(town = Town03 or town = Town05) and duration >= 10s
sample.visibility.min < 0.2 and sample.range.max < 30m
```

### When a query is wrong

The message gives the column and what is allowed there, and the command changes nothing:

```text
Query error at column 17: Unknown field "agent". Fields: id, dataset, town, …
  agents >= 3 and agent = 2
                  ^
```

A query is at most 2,000 characters, with at most 24 nested `not` or `(` levels.

## Grammar

```text
query   = or ;
or      = and { "or" and } ;
and     = unary { "and" unary } ;
unary   = "not" unary | "(" or ")" | test ;
test    = "recorded" "(" field ")"
        | field compare value
        | field "in" number ".." number
        | field "in" list
        | field "has" ( value | ( "any" | "all" ) list )
        | field "contains" value ;
field   = [ "sample" "." ] name { "." name } [ "[" text "]" ] ;
compare = "=" | "==" | "!=" | "<" | "<=" | ">" | ">=" ;
list    = "(" value { "," value } ")" ;
value   = number | text ;
number  = [ "-" ] digits [ "." digits ] [ "m" | "km" | "s" | "ms" ] ;
text    = word | '"' { character | '\"' | '\\' } '"' ;
word    = ( letter | "_" ) { letter | digit | "_" | "-" } ;
```

`==` means the same as `=`. Which comparisons a field takes depends on its kind, as in the first table; a unit must fit the field.

## The index file and the JSON result

The index is one JSON file, format `coperceive-scene-index` version 1; its schema is [scene-index.schema.json](../spec/scene-index.schema.json). It holds, per scene and per sample, the facts in the table above and nothing else: no points, no images, no absolute paths. A fact the scene does not record is absent from the file. Each scene entry carries a digest of the scene's `manifest.json`, `COMPLETE.json` and the size and modification time of its pose, box and object tables; that is how a later run knows which scenes to read again. Distances are rounded to a millimetre.

`coperceive scenes search --json` prints `query`, `scenes_searched`, `hits` (each with `scene_id`, `path`, `time_us`, `sample_index`, `samples_matched` and `times_us`; the last two are `null` when the query has no per-sample test), `no_value` (field to number of scenes), `unknown_classes` and `index_check` (the changed, new and removed scene paths, or `null` with `--no-check`; a scene that could not be indexed is listed under `new`).

## More detail

- [CLI reference](../reference/cli.md)
- [On-disk format](../spec/format.md)
- [JSON schemas](../reference/schemas.md)
