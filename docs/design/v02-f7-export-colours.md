# Exports colour agents the way the viewer does

Status: implemented with this document. Scope: the bird's-eye figure, the camera-overlay figure and the paper export's qualitative frames (which are those two figures). The sequence export, the "This view" export and the Rerun export draw no agent colours of their own and are not touched.

## What existed

- **The viewer's palette.** `web/src/viewer/agentPalette.ts` held eight colours, a fallback grey and the slot rule: agents sort by type (vehicle, uav, infrastructure, other), then by id (integer ids numerically first, the rest by code unit); the first eight get slots 0 to 7 and the rest are grey. The colours were written in that file only.
- **The figures' colours.** `coperceive/plot.py` coloured an agent by its **type** (`_AGENT_COLORS`), for lidar points, trails, the marker at each agent's position and, unless boxes were class-coloured, boxes. Its `color_by` option (`agent` or `class`, `--color` on the command line) only chose what a *box* takes its colour from; `agent` there means "the agent's type colour".
- **The viewer has no type mode.** Its "Colour by" is Agent, Class or Seen by, and points and frustums are always per agent. So "what the exports do today" and "what the viewer shows" were two different things with one shared word.
- **The export dialog** sent the viewer's "Colour by" value as `color_by`. With "Seen by" chosen the server answered 400, because it only knows `agent` and `class`.
- **Legend.** The bird's-eye legend listed one line per trail, labelled with the raw agent id, then the prediction statuses. The camera figure has no legend.
- **No byte-level reference existed** for any figure, and the figures are not reproducible as files: matplotlib writes the current date into SVG and PDF metadata and salts SVG element ids with a random value. Paper plots set process-wide matplotlib settings (fonts, SVG text mode, id salt) that later bird's-eye and camera figures in the same process inherit.

## What this change builds

1. **One palette file.** `coperceive/agent_palette.json` holds `slots`, `fallback` and `type_order`. `agentPalette.ts` imports it; `coperceive/agent_palette.py` reads it with `importlib.resources`, the way the repro card schema is read. Neither reader may spell a colour out, and tests on both sides fail if one does.
2. **A separate option, not a third value of the old one.** `agent_colors` is `type` (the default) or `agent`. `color_by` keeps its meaning and its values. The viewer's Agent mode is `agent_colors=agent, color_by=agent`; its Class mode is `agent_colors=agent, color_by=class`.
3. **Defaults.** Library, command line and HTTP default to `type`, so nothing that exists changes. The export dialog starts on Agent, the viewer's mode, so the app's figures now match the 3D view unless the user chooses Type.
4. **Legend in agent mode.** One entry per shown agent, labelled with the display name (the raw id when the scene has none), in slot order, which is the order of the viewer's legend. Agents after the eighth share one entry, `+N more (grey)`, the viewer's wording. Type mode keeps its legend unchanged. The camera figure gets no legend: adding one would change its layout.
5. **"Seen by" in the dialog** is sent as `color_by=agent`, with a line in the dialog that says so. This removes the 400 on the line this change edits anyway.

## Interfaces

| Where | Addition |
|---|---|
| `coperceive.agent_palette` | `AGENT_PALETTE`, `AGENT_FALLBACK`, `AGENT_TYPE_ORDER`, `AGENT_COLOR_MODES`, `UNKNOWN_AGENT_COLOR_MODE` (the refusal text), `agent_order(pairs)`, `agent_colors(pairs)`; `pairs` are `(agent_id, agent_type)` of the scene's whole agent set |
| `render_bev`, `render_overlay` | `agent_colors: str = "type"`; an unknown value raises `PlotError` with `agent colours must be type or agent (--colour-by on the command line, agent_colors in a request)`. The text names the option because the same call also has `color_by`, whose refusal is `color must be agent or class` |
| `PaperOptions`, `paper_inputs_from_cli` | `agent_colors: str = "type"`; unknown value raises `PaperExportError` with the same text |
| HTTP `PlotRequest`, `OverlayRequest`, `PaperExportRequest` | `agent_colors: str = "type"`; unknown value answers 400 with the same text |
| CLI `export bev`, `export overlay`, `export paper` | `--colour-by type\|agent`, default `type`; `--color-by` is the same flag |
| Web | `exportColours.ts` (mode type, dialog options, request fields); "Colour agents by" in the plot bar and, while "Qualitative frames" is ticked, in the Paper panel; `PaperOptions.agentColours` |

The Python palette API is deliberately small: five constants and two functions over `(id, type)` pairs, no dependency on the scene model, so a later figure that compares two runs can colour agents the same way without importing `plot.py`.

The Python order mirrors the viewer's comparison step by step rather than reusing the display-name order of `adapters/naming.py`: that one uses `int()`, which accepts `"1_0"`, `" 5"` and non-ASCII digits that the viewer treats as text. The shared vector file `tests/fixtures/agent_palette/vectors.json` pins those cases, and both test suites read it.

## How "type is unchanged" is proven

- `tests/plot_reference_base.py` is `coperceive/plot.py` as it was before this change, verbatim. It is a test fixture, not shipped.
- `tests/test_plot_agent_colours.py` starts one fresh process per figure kind (bird's-eye, camera overlay, paper zip) and per variant (current module with defaults, frozen module), and compares every output file whole: PNG, SVG, PDF and each member of the zip.
- The two volatile inputs are pinned for those processes instead of editing the output: `SOURCE_DATE_EPOCH=0` (the date in SVG and PDF metadata) and a one-line `matplotlibrc` with `svg.hashsalt` (SVG ids). This is the one departure from "SVG compared as text" with nothing pinned: without it a figure does not equal itself between two runs of the unchanged code.
- A fresh process per kind matters because of the process-wide settings described above. The paper kind evaluates a synthetic run first, so its precision-recall plot is drawn before the frames, as in a real export.
- **What the frozen copy covers, and what it does not.** It covers the two figure functions: the bird's-eye and camera figures, and the four qualitative frames inside the paper zip. For the paper kind both variants run the current `paper_export.py` and only the figure functions are swapped, so the test cannot show that the rest of the zip (tables, plots, manifest, README, notes) is unchanged. That part is shown by rendering every export kind of a synthetic scene at the commit before this change and at the head, one fresh process per kind, and comparing the sha256 of every file; the comparison is in the pull request.
- No binary reference files are committed; they would pin one matplotlib version.

## Contrast on the light theme

The palette was chosen for the dark 3D view. Against the light figure background (`#fffcf7`) the contrast ratios are: yellow 1.29, blue 5.07, vermillion 3.78, sky blue 2.25, orange 2.20, bluish green 3.34, reddish purple 2.99, light grey 1.70, fallback grey 4.98 (computed in `tests/test_agent_palette.py`). Five of eight are below 3:1. Changing a colour would break "same colour as the viewer", so the colours stay and the bird's-eye figure adds a second cue on the light theme in agent mode only, in the theme's text colour:

- **Lines** (trails, box wires, heading ticks, legend swatches) get an edge 1.2 pt wider than the line, as a stroke effect that follows the line's own opacity, so a dimmed matched box keeps a dimmed edge.
- **Filled boxes** get that edge as a separate outline drawn under the box. A stroke effect on a filled patch would paint the face a second time, and a matched box dimmed to 40 % would end at about 64 %.
- **Lidar points** get a 0.3 pt edge. Without it the first vehicle's sweep is yellow on near-white at 1.29:1, and that is what the app's paper frames draw by default. The edge is thin on purpose (a point is about 2.4 pt across), so a light-coloured sweep stays fainter than on the dark theme; the user docs say so.
- Position markers already had an edge. The camera figure draws on the image, not on the theme background, and gets none.

With `type` none of this is drawn: the scatter call gets the values matplotlib assumes anyway, and the byte comparison above covers lidar points.

## Risks and limits

- **The app's default figures change appearance** (per agent instead of per type). That is the purpose; it is listed as a behaviour change, and Type is one click away.
- **Process state.** In the long-lived app server, a bird's-eye figure drawn after a paper export still inherits the paper style, in both modes, as before. Not changed here.
- **Abbreviated flags.** argparse accepts a unique prefix of a flag. On `export bev` and `export overlay`, `--colo` and shorter prefixes of `--color` are now ambiguous with `--colour-by` and refused; the full `--color` is unaffected. On `export paper`, `--c` and `--co` used to mean `--compare` and are now ambiguous too; `--com` and longer still work.
- **Web build.** `agentPalette.ts` imports a JSON file outside `web/`. The production build and the unit tests read it. `vite.config.ts` gains a `server.fs.allow` entry that lets the development server serve that one file; whether the entry is required was not checked on a running development server.
- **More than eight agents** are indistinguishable in grey, as in the viewer; the legend counts them.
- **The frozen copy turns red on any change to default rendering.** `tests/plot_reference_base.py` is the figure module before this option. A change to how default figures are drawn, from this branch or merged in from another one whose authors do not have that file, fails the byte comparison after the merge. The copy must then be replaced with the new pre-option rendering in the same change (its header says how).
- **Packaging and the import-time read.** `plot.py` and `paper_export.py` read the palette file when they are imported, so a build that lost the JSON would break every figure export, `type` included. The JSON ships like the other data files inside the `coperceive` package: the wheel is built from the whole package folder, and the desktop bundle's strip step removes tests, headers, static libraries and bytecode, not JSON. Both statements come from reading the build configuration, not from a built artefact.
- **A newer page with an older server.** The request models ignore unknown fields, so a server from before this change would drop `agent_colors` and draw type colours while the dialog shows Agent, with no message. Whether the desktop app can reach such a server in practice is unverified.
