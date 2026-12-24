# F9: links that open the app at a scene, time and run

Design note for v0.2 item F9 (shareable view links), against `release/v0.2.0` at `2e18f74`
(part 1) and `c571fa4` (part 2), with the code. User documentation:
[Share a place with a link](../guides/links.md).

**Why.** A place in the viewer could be named only by the viewer's own address, which holds
the port of one running session. A `coperceive://` link names the same place for the desktop
app on another day or another machine that has the scene.

## What exists

| What | Where | Used how |
| --- | --- | --- |
| The place and its query | `web/src/viewer/viewLocation.ts` (`ViewLocation`, `formatViewLocation`, `parseViewLocation`, the id rules) | The link's query is this query. No second grammar, no second parser. |
| Id rules held to the server | `tests/fixtures/view_location/ids.json` | The link readers use the same rules. `links.json` beside it holds whole links for three readers: `parseViewLink` (`viewLink.ts`: the viewer's parser, written back and compared), `view_link::parse` (`src-tauri/src/view_link.rs`, pure) and a reference reader in `tests/test_view_link_fixture.py`. |
| Opening a library scene at a place | Library `onOpenScene(path, location)`, `start_local` with a checked `view_query` (`src-tauri/src/main.rs`) | The only thing a link leads to. |
| Capabilities; single-instance handling | `src-tauri/capabilities/*.json`; none | Unchanged; see "What the operating system hands over". |

## The link

```text
coperceive://open?scene=<id>&time_us=<µs>&predictions=<run>&output=<agent>%7C<source>&compare=<run>&viewpoint=<view>&color_by=<colouring>&camera=<agent>%2F<sensor>
```

- One scheme, one host (`open`), a query, nothing else: no path, port, credentials or fragment.
- The keys are the eight of the viewer's place, in this order, each at most once; `scene` is
  required, and `camera` is taken only after `viewpoint=camera`. Values follow
  [Viewer, "Link to a place"](../viewer.md#link-to-a-place).
- **One written form.** A link is read only when it is, character for character, what
  "Copy link" writes for its place: upper-case percent-encoding, only `A-Z a-z 0-9 - _ . ~`
  plain. Anything else (a `+`, `%7c`, another key order, an unknown, repeated or empty key)
  refuses the whole link. The viewer's address stays lenient; a link comes from another
  program, so it is all or nothing.
- At most 512 characters. "Copy link" writes no link for a place whose names need more.
- "Copy link" is the first button under the title of the viewer's Export dialog (after
  Close), with a line beside it. In the top bar it overlapped the scene breadcrumb at the
  minimum window size.

### Where this differs from the task specification, and why

| Specification | Here | Reason |
| --- | --- | --- |
| `coperceive://view?…` | `coperceive://open?…` | The link opens a place; "view" also names the viewer's viewpoint, which a link names with its own key (`viewpoint`). |
| `t=<seconds>`, at most 3 decimals, 0 to 86,400 | `time_us=<microseconds>`, the sample time | The place parameter that was merged first. Sample times of real scenes are not offsets from zero and need microseconds; a round trip must give the same sample. |
| `view`: orbit, birdseye, chase, camera | `viewpoint`: `orbit`, `bird`, `chase`, `drone`, `camera` (part 2) | The viewer's own word and ids (the toolbar's Viewpoint group, the saved `viewpoint`): Bird's-eye is `bird`, and the Drone viewpoint, which the specification does not list, exists. |
| `color`: type, agent | `color_by`: `agent`, `class`, `seen` (part 2) | The viewer's "Colour by" and the field figures send (`color_by`). "Type" and "Agent" of the specification are the figure-export choice of F7; the viewer itself always gives each agent its own colour, and what a user can change there is what boxes are coloured by. |
| `cam=<agent_id>:<sensor_id>` | `camera=<agent_id>%2F<sensor_id>` (part 2) | The viewer's camera key (`cameraKey`, the saved `selected_camera`) joins the two with a slash. As in the specification, only with the Camera viewpoint. |
| Scene id: the session-id pattern as a fallback | the viewer's `isSceneId` | The specification asks for the check the app already applies; that check now exists and is held to the server. |

## What the operating system hands over, and when

`tauri-plugin-deep-link` is added once, with `plugins.deep-link.desktop.schemes =
["coperceive"]` in `tauri.conf.json`. The bundler writes the registration from that:
`CFBundleURLTypes` (macOS), the scheme's registry key (Windows installer) and
`MimeType=x-scheme-handler/coperceive` in the Linux package's desktop entry. Its stock entry
has no field code on `Exec`, so a desktop would start the app without the link:
`src-tauri/linux/desktop-entry.hbs` (`bundle.linux.deb.desktopTemplate`) is that entry with
`Exec={{exec}} %u`, the form the plugin writes when it registers at run time. The app never
registers at run time (that would write to the user's desktop settings).

| | App not running | App running |
| --- | --- | --- |
| macOS | The app starts; the link arrives as an open-URL event after start-up. | The same event; the app comes to the front. |
| Windows, Linux | The app starts with the link as its only argument; the plugin reads it. | The system starts a **second** copy of the app with the link. This part does not forward it to the first copy (that needs `tauri-plugin-single-instance`, which this part does not add). The second copy handles the link in its own windows, as starting the app twice by hand does. |

Both ways end in `receive_view_links` (`main.rs`), which only logs and stores:
`view_link::receive` reads exactly one link per hand-over and gives the delivery and, for a
refusal, the fixed line for the log. The main window is told (`view-link`, whose payload is
the kind of delivery: `open` or `refused`). For a link that was read it is first shown,
unminimised and focused, and its top level goes to the Library; for a refused one neither
(`Delivery::brings_main_window_forward`, `linkNeedsLibrary`), so text another program sent
takes no focus and changes no page, and the notice shows on the page the window is on (the
main window's own viewer has a notice without the Library's actions). The window takes the
delivery with the app command `take_view_link`, which adds whether a
viewer window is open, checks the query again with `parseViewLink` and finds the scene id in
the library list (`viewLinks.ts`). The outcome waits in an inbox that outlives the Library
shell. A link at start also stops "Reopen last session" for that start.

**When the scene opens.** `ViewLinkNotice` calls `onOpenScene(path, place without the scene)`
at once only when no viewer window is open and the main window shows the Library page,
is not opening, importing or generating, and has no Settings, import form or dialog open.
Otherwise it shows an **Open scene** button and nothing changes until that is pressed,
because `onOpenScene` stops the running session, replaces the viewer window and unmounts the
Library with every dialog in it. A link for the scene that is already open goes the same way
(a restart, by the user's press): moving the open viewer needs a new shell command.

Notices (not dialogs): "This link couldn't be opened. …" (the reason goes to `desktop.log`
as one word, never the link), "This scene isn't in your library. …", "<n> scenes in your
library have the id in this link …", "A link asks to open a scene from your library. …" and,
when the window cannot ask the shell, "A link was opened, but the app couldn't read it. …".
The scene id follows the last three as quoted data: after the sentence, in a
direction-isolated element of its own, cut to 64 characters.

## Security analysis

- **Input.** The link is the only new input, read by a pure function with no I/O. The
  vectors cover other schemes and hosts, paths, credentials, ports, fragments, unknown and
  repeated keys, control characters, percent-encoded separators and over-long text; a fixed
  pseudo-random run in Rust and TypeScript adds the rest.
- **What reaches a window.** The query of a link that was read (ASCII from
  `A-Z a-z 0-9 - _ . ~ % & =`), or `{"kind": "refused"}`, and the event's payload `open` or
  `refused`. The plugin also sends every
  link, as raw text, as its own event `deep-link://new-url`. No page listens for it (a web
  test fails if a file under `web/src` names it or imports the plugin's JavaScript API), and
  the viewer window has no event permission.
- **What is shown.** In the main window's notice, of a link's text only the scene id, as
  above; the sentences are fixed. Once a scene is open, the viewer's status line names a run
  id or output key of the place that the scene does not have, in full (at most 255 and 511
  characters, as React text), as part 1 does for any address. The camera is never named: its
  note is one fixed sentence.
- **What a link can cause.** One thing: `onOpenScene` for a folder the library lists under
  that id, by itself only when nothing is open or under way. Its viewpoint, colouring and
  camera choose among what the opened scene offers, as a press in the toolbar does, and are
  then kept as such a press is (the colouring in the viewer's local storage, the viewpoint
  and camera in the desktop state file). No link text is joined to a
  path, passed to a command or sent anywhere. Opening writes what every Library click
  writes: `start_local` saves the folder as the last one opened and in the recent list, and
  clears the saved playhead and agent visibility of the session before. The specification
  says a link never causes a write; this one stays, because the viewer keeps its place in
  that file and a start that skipped the save would leave the old folder beside the new
  scene's playhead, which "Reopen last session" cannot open. Time and runs only select among what the opened scene has.
- **Permissions.** None added. The plugin's commands stay closed to both windows;
  `take_view_link` is an app command, which Tauri refuses for a page that is not the app's
  own (the viewer window). `src-tauri/tests/deep_link_capability.rs` pins this.
- **Before the reader.** The operating system and the plugin's URL type normalise the text
  (scheme case, tabs and line breaks, some percent-encoding). The reader judges the result,
  so what is opened is what was checked.
- **Left open.** Any program, also a web page, can make the system open a link: the app
  comes to the front and, while nothing is open, opens a scene the user already has. The
  page cannot learn whether the scene exists. One program per account owns the scheme.

## Parts

| Part | What | State |
| --- | --- | --- |
| 1 | Grammar, readers, registration, hand-over, "Copy link", docs. | Done. |
| 2 | View, colour and camera (the specification's `view`, `color`, `cam`): three new fields of the viewer's place, applied when a place is opened, the same keys in the link; and the two follow-ups of part 1's review (below). | Done. |
| 3 | One running copy on Windows and Linux. It needs `tauri-plugin-single-instance`, which is not among the approved plugins. | Not started: Adarsh's decision. Until then two copies save to one settings file; the last save wins. |

## Part 2: view, colour and camera

**Fields.** `ViewLocation` (`viewLocation.ts`) gets `viewpoint` (the toolbar's ids, one list
`VIEWPOINT_IDS` that Settings' default viewpoint uses too), `colorBy` (the "Colour by"
choices) and `camera` (`agent_id/sensor_id`, `isCameraKey`). The query keys are `viewpoint`,
`color_by` and `camera`, after the five of part 1, so every part-1 link and address is still
the same text. A camera without `viewpoint=camera` is dropped by `cleanViewLocation`, so the
builder never writes one and the strict readers refuse one (Rust and Python say so
explicitly; the web reader by writing the place back).

**One builder, one parser.** The address and the link are still written by
`formatViewLocation` and read by `parseViewLocation`. What differs is which fields the viewer
hands in: the hash keeper writes the place without its view (scene, time and runs, as in
part 1), and "Copy link" adds the viewpoint, the colouring shown and, in the Camera viewpoint,
the selected camera. Options were (a) the address names the view too, (b) only the link
does. Chosen (b): the view is then kept as a toolbar press is kept, no more and no less
(the colouring in the viewer's local storage; the viewpoint and camera only by the desktop
app, in its state file, where a default viewpoint from Settings wins at the next open; a
browser reload shows the start viewpoint), (a) would rewrite the address on every press of
a viewpoint key and change the address of every place users and the app's lists have, and
(b) leaves part 1's addresses byte for byte. An address that names a view is still applied.
The cost: in a web browser a reload loses a viewpoint that an address named.

**When it applies.** Viewpoints, cameras and Seen by data all come from the scene's summary,
so the view is decided where the time lands (`landInScene`), in both places that do it: when
the summary is read (it then wins over the default and the saved viewpoint, as the time wins
over the saved playhead) and when the hash changes in the scene shown. A place for a scene
that is not listed yet keeps its view and waits whole. `splitView` takes the view off the
place before the run list sees the rest, so a view is applied once and never again on the
next scene. `chooseView` takes what the scene has (`sceneViews` in `capabilities.ts`) and
for the rest keeps the viewer's own choice and says so in the status line, on every sample,
until another place or scene.

**Follow-ups of part 1.** (1) A refused link no longer shows, unminimises or focuses the main
window or sends it to the Library (above). (2) `scripts/desktop/smoke_test.sh` skipped the
scheme check when `Info.plist` or `plutil` was missing; it now fails for a bundle with a
`Contents/MacOS` folder (every built bundle has one: the app's program is in it) or with an
`Info.plist`, when the file or `plutil` is missing. Only a folder with neither, like the
stand-in bundles of the script's own tests, is not checked.

## Risks

- Whether macOS itself brings the app to the front when it hands over a link, refused or
  not, is the system's choice and was not tried; the app adds nothing to it for a refusal.
- Registration is the bundler's work and was not run here, the Linux desktop template
  included. The macOS and Linux smoke scripts check the built bundle (on Linux also the
  `%u`); Windows is checked by hand. Nothing was tried on a real desktop.
- On macOS the link that starts the app comes after start-up; "Reopen last session" waits
  0.3 s, and a link that comes later races with it.
- An AppImage that is not integrated into the desktop has no registration.
