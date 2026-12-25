# Check a scene

Run the dataset validator on one scene of your library from the desktop app, see what it found check by check, jump to a finding in the viewer, and save the report. The app runs the same command as [`coperceive validate`](../validate.md), so its result is the command's result for that scene.

## Checking a scene

1. In the **Library**, select a scene. The inspector on the right has a **Dataset check** section.
2. Choose **Check this scene**. The check runs in the background; the line above the buttons says what it is doing, for example "Reading the scene…" or "Checking 3 of 6 checks…". The button turns into **Cancel** while it runs, so the keyboard stays on it. Cancel stops the check at once and keeps nothing: an earlier result of the scene stays as it was.
3. When the check ends, the line says how many findings there are, for example "1 hard failure and 3 warnings." or "No findings." The **Check** column of the scene list shows the new answer (a hard failure makes the scene **Check failed**).

The findings are grouped by the check that reported them, in the order the checks run:

| Group | What it lists |
| --- | --- |
| Reading the scene | The scene could not be read, with the reader's error. No other check runs then. |
| Time sync and gaps | Missing frames: a gap in an agent's poses, with the count per agent. |
| Cross-agent sync | An agent that has no pose at another agent's sample times. |
| Pose sanity | A speed above 40 m/s or an acceleration above 20 m/s² (the validator's default limits), per agent and sample time. |

Each finding shows the report's own level, **Hard failure** or **Warning**, as a word (a hard failure also has a heavier outline), and a one-line explanation. Altitude, cross-agent boxes and coverage are statistics rather than findings: the result names them under "No findings from …", and their numbers are in the saved report. No check looks at sensors, so a camera or LiDAR that is missing from a scene is not reported; a scene with a missing table is reported as one that cannot be read.

The report lists at most 20 pose warnings per scene, the largest first. When a scene has more, the **Pose sanity** group says so, for example "20 of 57 pose warnings are listed".

### Go to a finding

A pose warning has a time. Its **Go to 3.7 s** button opens the scene in the viewer at that sample, so you can look at the pose that was flagged. The time is the scene's own clock, as the viewer's timeline shows it. A gap, a sync miss or an unreadable scene has no single time, so it has no button.

### Save the report

**Save report…** asks for a folder and writes the two report files of the last check there, `coperceive-validate.json` and `coperceive-validate.md`, byte for byte what `coperceive validate <full path of the scene folder>` writes for the scene as it was checked (the reports name the scene by the path the command is given, so run with a relative path the command writes other bytes). The button is available once the scene has a result. The app:

- never writes into the folder of the scene you checked: that folder, a folder inside it, or a link to either is refused (it does not look at whether another folder is a scene, so choose one outside your library);
- never overwrites a file: if the folder already holds one of the two names, nothing is written and the app says which file is in the way;
- writes both files or neither.

The reports name the scene by its full path, as the command line's reports do. Keep that in mind before you share them.

### What is kept

The last result of each scene is kept in the app's data folder, never in the scene folder, until the scene changes on disk (the app compares the modification time of the scene's `manifest.json`). When the scene changes, the app checks it again in the background for the Library's **Check** column, and that result is kept in turn. Removing a scene from the Library with **Remove…** removes its kept result too.

## Limits

- Only scenes in the local library can be checked from the app. For a scene on a cluster, run `coperceive validate` there.
- A check stops after 30 minutes. For a scene that takes longer, run `coperceive validate <scene folder>` in a terminal.
- The page that `coperceive serve` serves in a browser has no dataset check: it runs only in the desktop app.
