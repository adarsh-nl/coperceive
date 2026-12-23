# Share a place with a link

A link such as

```text
coperceive://open?scene=Town03-000&time_us=200000&predictions=run-a&output=vehicle%7Cfused&compare=run-b
```

opens the desktop app at one place in the viewer: a scene, a sample, a prediction run with one of its outputs, and a compared run. You copy it in the viewer and paste it into a chat, a note or an issue. It carries no data: whoever opens it needs the scene in their own library.

## Copy a link

1. Open the scene in the viewer and go to the sample you mean. Choose the run, the output and the compared run in the Predictions block if they matter.
2. Choose **Export** in the top bar, then **Copy link**, the first button under the dialog's title, after **Close** (Tab reaches it, Enter or Space presses it).
3. The line beside the button reads **Link copied.** The link is on the clipboard. Close the dialog.

The link names what is on screen at that moment: the scene, the sample time, and the run, output and compared run when one is selected. While the viewer plays, it names the sample shown when you pressed the button.

When there is no link, the line beside the button says why and what to do:

| Beside the button | What happened |
| --- | --- |
| `The link couldn't be put on the clipboard. Select it here and copy it yourself: coperceive://open?…` | The clipboard refused. The link is in that line. |
| `This place has no link: the names of its scene and runs are too long for one (a link holds at most 512 characters). …` | Share the scene id and the time from the status line instead. |
| `This scene has no link: a link takes a scene id that is a plain folder name …` | The scene's id has a character a link does not take. |
| `There is no link yet, because no scene is shown. Open a scene, then choose Copy link.` | The button cannot be pressed until a scene is on screen. |

**Copy link** is also there in the browser page (`coperceive serve`) and for a scene on a cluster. The link then opens the desktop app, on a machine whose library has a scene with that id.

## Open a link

Click the link, or open it from a terminal (see "Check that links work" below). The system starts Coperceive, or brings it to the front, and the main window does one of three things.

**It opens the scene** from your library in the viewer, at that sample, with that run, output and compared run when the scene has them. What the scene does not have is said in the viewer's status line, as for [an address of the viewer](../viewer.md#link-to-a-place). This happens by itself only when nothing is in the way: no scene is open, the main window shows the Library, and it is not opening, importing or generating something and has no dialog, Settings or import form open.

**It asks first**, in a notice at the bottom of the main window with an **Open scene** button, when a scene is open, or the main window is busy, is on another page than the Library, or has a dialog, Settings or the import form open:

```text
A link asks to open a scene from your library. Opening it closes any scene that is open now. Finish what you are doing in this window first, then choose Open scene. Scene id in the link: <id>
```

Nothing changes until you press **Open scene** (Tab reaches it): the scene that is open stays open, and a dialog that is open is neither answered nor closed. The button waits while the window is opening or importing something. **Dismiss** (×) drops the link.

**It says why nothing can be opened:**

| Notice | What to do |
| --- | --- |
| `This scene isn't in your library. Add it under Get Data or Open Folder, then open the link again. Scene id in the link: <id>` | Get the scene first. The link holds no data. |
| `<n> scenes in your library have the id in this link, so the link can't say which one to open. Open the one you want from the Library. Scene id in the link: <id>` | Open the scene from the Library. A link names a scene only by its id. |
| `This link couldn't be opened. It isn't a link that Coperceive made, or it was changed on the way. Copy the link again with Copy link in the viewer, then open it again.` | The text is not a link in the form the app writes. Some chat programs change links; paste it as plain text or as code. |
| `A link was opened, but the app couldn't read it. Open the link again.` | The main window could not get the link from the app's desktop shell. Open the link again. |

The scene id after "Scene id in the link:" is text from the link, not from the app: whoever wrote the link chose it. The app shows at most its first 64 characters and nothing else of a link.

Opening a scene from a link is the same as opening it from the Library: the local session that was running stops, the viewer window shows the new scene, and the app remembers that scene's folder as the last one opened (it is in the recent list, and "Reopen last session" opens it at the next start). A link that starts the app also replaces "Reopen last session" for that start: the app shows the Library and handles the link.

On Windows and Linux, a link that is opened while the app is already running starts a second copy of the app, which handles the link in its own windows. Close the copy you do not need. On macOS the running app takes the link. This comes from reading the link plugin; it has not been tried on any of the three systems yet.

## What a link can and cannot do

A link can do one thing: choose a scene **that your library already lists**, and a sample and runs in it. It cannot:

- name a file or a folder, a server, a cluster profile, a command, or an address to fetch;
- start a job, a download or any network request, delete or export anything, or change a setting;
- carry scene data, predictions or metrics;
- open a scene on a cluster, or one that is only in a folder you have not opened;
- replace a scene that is open, or answer a dialog, without your press on **Open scene**.

The one thing the app writes because of a link is what it writes for every scene you open, in its own settings file: the folder becomes the last one opened and the first of the recent list, and the saved sample and agent visibility of the scene that was open before are forgotten.

The app reads a link strictly. It takes the five keys below, each at most once and in this order, and refuses the whole link for anything else: another key, a key twice, a path, a port, a name and password, a `#` part, a space or `+`, a control character, more than 512 characters, or a value that breaks its rule.

| Key | Names | Rule |
| --- | --- | --- |
| `scene` (required) | The scene, by its id. | A plain folder name of at most 255 characters: no slash or backslash, no leading dot, no `..`, no control characters, not ending in `.partial`. |
| `time_us` | The sample time in microseconds, the number in the status line. | Digits only, no leading zero, at most 9007199254740991. |
| `predictions` | The prediction run, by its run id. | A plain folder name, as `scene`; `..` inside the name is allowed. |
| `output` | One output of that run: agent id, a bar, the source. | Contains a bar (`%7C` in a link), no control characters, at most 511 characters. |
| `compare` | The run to compare with. | As `predictions`. |

Values are percent-encoded: everything but letters, digits and `- _ . ~` is written as `%XX` with capital letters, as **Copy link** does. A link written another way (for example with `%7c`, or with the keys in another order) is refused, so write links by copying them. The keys and their meaning are the same as in the viewer's own address; only the strictness differs.

The viewpoint, the colour mode and the selected camera are not part of a link yet.

## Check that links work

The installers are built to register the `coperceive` scheme: the macOS app in its bundle, the Windows installer for your account, the Linux `.deb` package in its desktop entry. An AppImage that is only downloaded and run is not registered; install the `.deb`, or integrate the AppImage with your desktop's AppImage tool.

These steps come from reading the link plugin and the bundler. They have not been tried on a Windows or a Linux desktop, and not yet on a Mac either; the automated checks read the macOS bundle and the installed Linux package for the registration only.

Use the demo scene (Library → **Open the demo**), then quit the app and open this link from a terminal.

macOS:

```bash
open "coperceive://open?scene=demo-junction&time_us=0"
```

Windows (PowerShell):

```powershell
Start-Process "coperceive://open?scene=demo-junction&time_us=0"
```

Linux:

```bash
xdg-open "coperceive://open?scene=demo-junction&time_us=0"
```

Coperceive starts and opens the demo scene at its first sample. If the system says that no application opens the link:

- **macOS:** open Coperceive once from the Applications folder and try again. `/usr/bin/plutil -p /Applications/Coperceive.app/Contents/Info.plist | grep -A6 CFBundleURL` lists `coperceive` when the bundle declares the scheme.
- **Windows:** `Get-ItemProperty "Registry::HKEY_CLASSES_ROOT\coperceive\shell\open\command"` shows the program that is registered. Install the app again if there is none.
- **Linux:** `xdg-mime query default x-scheme-handler/coperceive` names the desktop entry that is registered, and `grep '^Exec=' /usr/share/applications/<that entry>` must end in `%u`, which is what hands the link to the app. For an AppImage see above.

Then try a link the app must refuse, for example `coperceive://open?scene=demo-junction&run=1`. The main window shows "This link couldn't be opened. …" and nothing else happens (on Windows and Linux in the second copy while the app is running). Why a link was refused is one word in the app's log file `desktop.log` (on macOS in `~/Library/Logs/Coperceive`), for example `[view-link] a link was not opened: unknown_key`. The link itself is never written there.
