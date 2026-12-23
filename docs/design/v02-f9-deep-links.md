# F9: links that open the app at a scene, time and run

Design note for v0.2 item F9 (shareable view links), against `release/v0.2.0` at `2e18f74`,
with the code. User documentation: [Share a place with a link](../guides/links.md).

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
coperceive://open?scene=<id>&time_us=<µs>&predictions=<run>&output=<agent>%7C<source>&compare=<run>
```

- One scheme, one host (`open`), a query, nothing else: no path, port, credentials or fragment.
- The keys are the five of the viewer's place, in this order, each at most once; `scene` is
  required. Values follow [Viewer, "Link to a place"](../viewer.md#link-to-a-place).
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
| `coperceive://view?…` | `coperceive://open?…` | The link opens a place; "view" is also the name of a viewer setting it does not carry. |
| `t=<seconds>`, at most 3 decimals, 0 to 86,400 | `time_us=<microseconds>`, the sample time | The place parameter that was merged first. Sample times of real scenes are not offsets from zero and need microseconds; a round trip must give the same sample. |
| `view`, `color`, `cam` | not in this part | The viewer's place has no viewpoint, colour mode or camera yet. They are part 2 (below). An unknown key refuses a link, so an app of this part refuses a part-2 link whole and never opens it half. |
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
refusal, the fixed line for the log. The main window is shown and told (`view-link`, no
payload); it takes the delivery with the app command `take_view_link`, which adds whether a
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
- **What reaches a window.** Through this part: the query of a link that was read (ASCII
  from `A-Z a-z 0-9 - _ . ~ % & =`), or `{"kind": "refused"}`. The plugin also sends every
  link, as raw text, as its own event `deep-link://new-url`. No page listens for it (a web
  test fails if a file under `web/src` names it or imports the plugin's JavaScript API), and
  the viewer window has no event permission.
- **What is shown.** Of a link's text only the scene id, as above. The sentences are fixed.
- **What a link can cause.** One thing: `onOpenScene` for a folder the library lists under
  that id, by itself only when nothing is open or under way. No link text is joined to a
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

1. **This part:** grammar, readers, registration, hand-over, "Copy link", docs.
2. **View, colour and camera** (the specification's `view`, `color`, `cam`): three new fields
   of the viewer's place, applied when a place is opened, then the same keys in the link.
3. **One running copy on Windows and Linux:** needs a decision on
   `tauri-plugin-single-instance`. Until then two copies save to one settings file; the
   last save wins.

## Risks

- Registration is the bundler's work and was not run here, the Linux desktop template
  included. The macOS and Linux smoke scripts check the built bundle (on Linux also the
  `%u`); Windows is checked by hand. Nothing was tried on a real desktop.
- On macOS the link that starts the app comes after start-up; "Reopen last session" waits
  0.3 s, and a link that comes later races with it.
- An AppImage that is not integrated into the desktop has no registration.
