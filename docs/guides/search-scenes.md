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

## In the app

The Library has a **Search scenes** box above its list. It searches the scenes in your library folder with the same query language and the same index as the commands above.

1. Type a query, for example `agents >= 3` or `sample.boxes[pedestrian] >= 2 and sample.range.min < 10m`, and press Enter or choose **Search**.
2. The first time, the app says that the scene index has not been built yet. Choose **Build index**. The app reads the scenes in steps of about 10 seconds and shows how many it has read; point clouds and images are not read. When it has finished it runs your search again.
3. Each result is one scene: its name, its folder, how many samples match (or "Whole scene" for a query without a `sample.` test), and the sample and time of the first match. Choose a result to open that scene in the viewer [at that time](../viewer.md#link-to-a-place). Tab moves through the box, the buttons and the results; Enter or Space opens the result that has the focus.

What else the box can say:

- **The scene index is out of date**, with the number of changed, new or unreadable, and removed scenes. Results still come from the index as it is, as with the command. Choose **Update index**; only new and changed scenes are read. The app never builds or updates the index by itself, and a search never does.
- **A scene could not be indexed.** The scene is named with the reason and cannot be found by a search until its folder is repaired or removed.
- **A query error**, with the column, what is allowed there, and the query with a `^` under the problem, exactly as the command prints it.
- **`no value` and `unknown class` lines**, as the command prints them ([Not recorded is not "no"](#not-recorded-is-not-no)).
- **A `no weather stored` line**, when a query asks for the weather or the time of day of Griffin scenes that do not have it. It says how many and what to do ([Weather and time of day](#weather-and-time-of-day)).
- **No scene matches this query**, with the number of scenes searched.
- **This scene is not in the Library's list, so it cannot be opened from here**, on a result that has no row in the list below. If the scene was removed after the index was built, update the index and it goes. A folder directly in the library folder that has `manifest.json` but no `COMPLETE.json` (for example an import that did not finish) is searched all the same, because the index reads every such folder, while the Library lists only folders that have both files; updating the index does not change that. Import that scene again, or remove the folder.
- **Scene search did not answer within 120 seconds, so it was stopped**, in the desktop app, when one answer (the state of the index, a search or one build step) takes longer than two minutes (for example when the library folder is on a disk or a network folder that stopped answering). Check that the folder opens, then try again. A very large library can be indexed without a time limit with `coperceive scenes index` in a terminal; the box then uses that index.

The index is the file the command writes, `.coperceive-index/scenes.json` in the library folder, so a search in the app and `coperceive scenes search` on that folder give the same scenes. When you change the library's location the box starts empty again; the index moves with the folder. The built-in demo scene is kept outside the library folder and is not searched. Search runs on this computer only: the app starts the `coperceive` command that is bundled with it, and nothing is sent anywhere. The optional [plain-English part](#plain-english-with-a-local-model) sends a sentence to a model server on this computer, and only when you ask it to.

The same box appears in the Library of a page served by `coperceive serve --root FOLDER` started without a token, where it asks that server. (A page served with a token, from `COPERCEIVE_TOKEN` or `--token-file`, lists no scenes in its Library today, so the box does not appear there.) That page lists, and so opens, only the scenes directly in the served folder: a scene one folder below it (`<dataset>/<scene>`) is found by a search but shown as not in the list; serve the dataset folder itself to open it. A folder that is itself one scene has no index, because the index is never written inside a scene folder; the box says so. A cluster dataset viewed over SSH and an opened result bundle are not searched.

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
| `id`, `dataset`, `town`, `weather`, `time_of_day` | text, scene only | Scene id; the adapter that prepared the scene (`opv2v`, `v2xset`, `griffin`, …); the last part of the map name; weather and time of day, when the scene states them ([below](#weather-and-time-of-day)). |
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

`weather` and `time_of_day` are read from the agents' `platform` values named `weather` and `time_of_day` in the scene's `manifest.json`, when every agent that states one agrees; `town` comes from `platform.map_name` the same way.

Values: a number may carry a unit, `m` or `km` for a distance and `s` or `ms` for a duration; without a unit a distance is in metres and a duration in seconds. A unit is exact: `700ms` and `0.7s` are the same value, and `sample.time = 700ms` matches the sample 0.7 s after the first. Text is a plain word (letters, digits, `_`, `-`, starting with a letter or `_`) or anything in double quotes; inside quotes write `\"` for a quote and `\\` for a backslash. Text that starts with a digit, contains a space, or is one of the reserved words (`and`, `or`, `not`, `in`, `has`, `any`, `all`, `contains`, `recorded`, `sample`) needs the quotes. Reserved words may be written in any case; field names are lower case.

### Weather and time of day

The values are the dataset's own words. Nothing is translated, and nothing is worked out from numbers or images.

| Dataset | `weather` | `time_of_day` |
| --- | --- | --- |
| Griffin | The whole text of the raw file, four words joined by `+`: `Noon+norain+clear+softwind` | Its first word: `Noon`, `Sunset` or `Night` |
| OPV2V, V2XSet, V2V4Real, V2X-Real, DAIR-V2X-C, bring your own | no value | no value |
| A custom adapter manifest | what its [`platform` block](../datasets/add-a-dataset.md#4-ingest-it) sets | the same |

- `weather contains softrain` finds the Griffin scenes with rain and `weather contains foggy` those with fog. The words in the release are `norain` or `softrain`, `clear` or `foggy`, and `nowind`, `softwind` or `hardwind`. Write the whole word: `contains` compares plain text, so `weather contains rain` also finds `norain`.
- `time_of_day = Night` compares the word exactly, with its capital letter. `time_of_day = Night and weather contains softrain` asks for both.
- A Griffin weather text of another form is kept as `weather` and gives no `time_of_day`.
- OPV2V's scene description files (`data_protocol.yaml`) state no weather. V2XSet's state it as simulator numbers, the same ones for every scene, so no search could tell its scenes apart; they are not indexed, and not turned into words such as "clear", which would be a guess.

#### Griffin scenes prepared earlier

Griffin scenes prepared by an earlier version have neither value. Their entry in the index has no `weather` and no `time_of_day`, and a search that asks for one adds a line such as `no weather stored: griffin in 12 of 12 scenes (…)`. The value is only in the raw dataset, so building the index again is not enough:

1. Check that the raw folder still holds the same files as the first time. **The old scene folder, with anything you put inside it, is removed before the new one is written.** If the scenes have LiDAR points, `vehicle-side/lidar` must be there: from a metadata-only download the new scenes have no points, and the command does not warn about it. If a pose, a label or a point cloud of a scene is missing, the command names the scene and that scene is gone until you prepare it from complete files. To be safe, prepare into a new folder first (another `--out`), look at the scenes there, and keep the old folder until then.
2. Prepare the scenes again, with the command you used before, for example `coperceive convert griffin --subset 25m --raw-root /data/griffin/griffin-release --out /data/griffin-scenes`. In the same folder it builds the scenes that were prepared by other conversion rules again and skips the rest. On a cluster the app shows these scenes as **Stale**: it does not open them and New experiment does not offer them until they are prepared again. Choose **Re-prepare** on a scene, or **Prepare remaining** for all of them. The cluster job replaces a scene only once the new one is complete, but it too writes no points from a raw folder without LiDAR.
3. Choose **Update index**, or run `coperceive scenes index` on the folder.

If the line stays after that, the raw release states no weather for those scenes (look for `info.weather` in `vehicle-side/scene_infos.json`), and preparing them once more changes nothing.

### Not recorded is not "no"

Most datasets store no weather or time of day, most store no visibility, and only two record who saw an object. A test on a fact the scene does not have is neither true nor false, and `not` does not turn it into true: `not weather = rain` finds scenes whose recorded weather is something else, not scenes without weather. The result says so, for example `no value: weather in 12 of 12 scenes`. Use `recorded(weather)` or `not recorded(weather)` to ask for exactly that. A fact can also be missing for one sample only: `sample.range.min` has no value at a sample without boxes.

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

## Plain English with a local model

This part is optional and off by default. A language model that runs on your own computer can turn a sentence such as "moments with two or more pedestrians closer than 10 m" into a query. The query is always shown so that you can read and change it, and it runs only when you choose **Search**. The query language works the same without it.

What you need: a model server on this computer that offers the OpenAI-style chat endpoint `/v1/chat/completions`, and a model you have installed in it. Local servers such as llama.cpp's server or Ollama are often used for this; check in your server's own documentation that it offers that endpoint. Coperceive installs no model and downloads nothing. Which servers and models work well is **unverified**: the app was tested with a made-up server that answers in that form, not with a real model.

In the app:

1. In the Library's search box, choose **Describe in plain English**. The fields appear; choose the button again to hide them.
2. Enter the **Model server** address, exactly `http://127.0.0.1:PORT` with the port your server listens on, for example `http://127.0.0.1:8080`. If the server needs a model name, enter it under **Model name, if the server needs one**. The box keeps both, and whether the part is on, in the window's own storage; a page served on another port starts off again.
3. Type what you are looking for under **Describe the scenes** and choose **Translate**. The model's query goes into the query box below, with the keyboard there.
4. Check the query, change it if needed, and choose **Search**.

From a terminal:

```bash
coperceive scenes translate 'scenes with three or more agents' --endpoint http://127.0.0.1:8080
```

It prints the query, for example `agents >= 3`. It never searches: run the query with `coperceive scenes search`. Add `--model NAME` for a server that needs a model name. The command exits 1 when the model's query is not valid (the error and the caret are printed as for a search), and 2 when there is no query. `--json` prints `query`, `error` (as in a search answer) and `problem` (why there is no query) and exits 0; the desktop app runs the command this way.

What is sent, and where:

- **Only to `http://127.0.0.1:PORT`.** Any other address is refused before anything is sent: another host name (`localhost` included, because it can name another address), another IP address, `https`, a user name or password in the address, a missing port or a path after it. No proxy setting is used and a redirect is never followed, so the request cannot leave your computer.
- **Only the sentence and a description of the query language**: its fields, tests, units and a few examples. Nothing about your scenes, the library folder or the index is sent. The model's name goes with it when you set one.
- **One request per Translate.** Each step of it (connecting, and each read of the answer) waits at most 60 seconds, and no further read starts once 60 seconds have passed since the request; a server that is slow at every step can take longer, and the desktop app stops the command after two minutes. At most 1,000,000 bytes of the answer are read. The query is the first line of the model's message; code marks around it are removed.

What the box can say:

- **The model's query is in the search box.** Check it, change it if needed, then choose Search.
- **The model's query is in the search box, but it has a mistake**, with the same query error and caret as a search. Correct it, or describe the scenes in other words.
- **The model server address … cannot be used**, with the reason. Enter it as `http://127.0.0.1:PORT`.
- **Nothing answered at http://127.0.0.1:PORT.** Start the model server, or check the port.
- **The model server … answered HTTP 404** (or another status), **did not answer as an OpenAI-style chat server does**, or **did not answer within 60 seconds**. Check that the server offers `/v1/chat/completions` and, if it needs one, the model name; a large model can be slow.

On a page served by `coperceive serve`, the server sends the request, so the plain-English part works only when that server runs without a token (it then listens on a loopback address only, and the model server it asks is on the computer that runs `coperceive serve`); a server with a token refuses it, because it may run on another computer. If you reach that server through a port forward, 127.0.0.1 is the server's computer, not yours.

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

### What the app asks

The app's search box gets one JSON answer per request, from one place in the code whichever way it asks:

| Request | Desktop app | Served page (`coperceive serve`) |
| --- | --- | --- |
| The state of the index. Changes nothing. | `coperceive scenes app ROOT state` | `GET /api/scene-search/index` |
| One step of building or updating the index: about 10 seconds of reading, then the file is written. | `coperceive scenes app ROOT build` | `POST /api/scene-search/index` |
| A search, from the index as it is. | `coperceive scenes app ROOT search --query=QUERY` | `POST /api/scene-search` with `{"query": "QUERY"}` |
| A sentence in plain English to a query ([optional](#plain-english-with-a-local-model)). Searches nothing. | `coperceive scenes translate --endpoint=URL [--model=NAME] --json -- SENTENCE` | `POST /api/scene-search/translate` with `{"sentence": …, "endpoint": …, "model": …}`, on a server without a token |

Every answer has `index`: its `state` (`missing`, `current`, `out_of_date`, `unreadable`, `unavailable`, or `building` while a build step runs on that server), the counts `scenes_found`, `scenes_indexed`, `changed`, `new` and `removed`, and for `unavailable` a `detail` sentence that says why and what to do. A build answer adds `build`: `indexed`, `reused`, `removed`, `failed` (path and reason) and `more`, which is `true` while scenes are still to be read; ask again until it is `false`. The 10 seconds limit the reading of scenes and count from the start of that reading, but a step always indexes at least one scene before it stops, so every step makes progress; listing the folder comes on top in every step, and a scene that cannot be read is tried again in every step. A search answer adds `result`, the document `coperceive scenes search --json` prints, and `notes`, the `no value` and `unknown class` lines; or, for a wrong query, `error` with `code`, `message`, `position` (counted from 0) and `pointer`. The server's OpenAPI document (`web/openapi.json`) has the schema of all of it. The routes need the server's token like every other `/api` route, and the two `POST` routes the `X-Coperceive-Request: 1` header.

## More detail

- [CLI reference](../reference/cli.md)
- [On-disk format](../spec/format.md)
- [JSON schemas](../reference/schemas.md)
