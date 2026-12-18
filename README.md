# ClipSnip
Cut audio and video files in a two-stage workflow: first **split** a long file into two parts, then **clip** the start and end of a part to just what you need.

## Using it
The application folder (the one containing `ClipSnip.exe`) has two folders:

| Folder    | Purpose |
|-----------|---------|
| `source\` | Put the audio/video files you want to work on here. |
| `target\` | One sub folder per project, holding each stage's output plus a `workflow.json` log. |

Each project's files move through the stages like this:

```
source\  --1. Split-->  target\<project>\split\  --2. Clip-->  target\<project>\clipped\
```

Start with **Project → New project** (Ctrl+N). Pick a stage with the **Workflow** buttons at the top (or Ctrl+1 / Ctrl+2). The left list shows the files that stage works on. The right list shows the files it has made.

### 1. Split
1. Click a file in **Source files** to load and play it. Move through it with the slider, the ±5s buttons or the arrow keys (Shift+arrow moves 1s).
2. At the point you want, press **✂ Split here** (`X`). Two new files appear in `split\`: `<name>_part1` (start → that point) and `<name>_part2` (that point → end). The source file is not changed.

### 2. Clip
1. Click a split file in the left list. You can also select one on the right in stage 1 and press **Clip the selected file →**.
2. Go to where the clip should begin and press **[ Set start here** (`I`). Go to where it should end and press **Set end here ]** (`O`). The kept part is shaded on the slider.
3. **▶ Preview clip** (`P`) plays from start to end. **▶ Check end** plays the last 3 seconds before the end mark.
4. Press **✓ Save clip** (Ctrl+S). The clip is written to `clipped\` under the same name. If that name is already used, it becomes `<name> (2)` and so on.

### Auto clip at quiet parts
Instead of marking cuts by hand, let ClipSnip find the pauses in a file's audio (for a video, its audio track). It works in both stages.

1. Load a file and set **Auto clip where quiet for at least** to the number of seconds (default 2).
2. Press **Auto clip** (`A`). Every section between the quiet parts is saved as its own file, and the quiet parts are left out. In stage 1 the files go to `split\` as `<name>_part1`, `_part2`, …; in stage 2 to `clipped\` as `<name>_clip1`, `_clip2`, …

The **dB** value sets what counts as quiet (default -35). Raise it (e.g. -25) if background noise hides the pauses; lower it (e.g. -50) if soft speech is being cut away. Up to 0.25s of quiet is kept around each section, and sounds shorter than 0.1s are ignored. The whole file is scanned; the start/end marks are not used. Both settings are remembered.

Keys: `Space` play/pause, `←`/`→` skip 5s, `Shift+←`/`→` skip 1s, `X` split, `I`/`O` set start/end, `P` preview, `Ctrl+S` save clip, `A` auto clip, `Ctrl+1`/`Ctrl+2` switch stage.

Output files keep the source's format where possible: video formats mp4, mkv, mov, avi, wmv, webm, flv, mpg, ts, 3gp and ogv; audio formats mp3, wav, flac, aac, m4a, ogg, opus, wma, aiff and ac3. They're re-encoded so they start exactly at the requested time. If a format can't be written, the file is saved as `.mp4` (video) or `.wav` (audio) instead.

## Building the exe
Needs Python 3.10+ on Windows.

```powershell
.\build.ps1
```

This produces `dist\ClipSnip\ClipSnip.exe` with `source\` and `target\` next to it. Copy the whole `dist\ClipSnip` folder wherever you like. ffmpeg is bundled inside it, so nothing else needs installing. To use a different ffmpeg, drop an `ffmpeg.exe` next to `ClipSnip.exe`.

## Running from source
```powershell
python -m venv .venv
.\.venv\Scripts\pip install -r requirements.txt
.\.venv\Scripts\python main.py        # source\ and target\ are created in the repo root
.\.venv\Scripts\pip install pytest; .\.venv\Scripts\python -m pytest tests
```
