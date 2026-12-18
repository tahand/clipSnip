# ClipSnip
Cut audio and video files in stages: **split** a long file into two parts, **clip** the start and end of a part to just what you need, and **loop** any part of a file as many times as you like.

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

Start with **Project → New project** (Ctrl+N). Pick a stage with the **Workflow** buttons at the top (or Ctrl+1 / Ctrl+2 / Ctrl+3). The left list shows the files that stage works on. The right list shows the files it has made.

### 1. Split
1. Click a file in **Source files** to load and play it. Move through it with the slider, the ±5s buttons or the arrow keys (Shift+arrow moves 1s).
2. At the point you want, press **✂ Split here** (`X`). Two new files appear in `split\`: `<name>_part1` (start → that point) and `<name>_part2` (that point → end). The source file is not changed.

### 2. Clip
1. Click a split file in the left list. You can also select one on the right in stage 1 and press **Clip the selected file →**.
2. Go to where the clip should begin and press **[ Set start here** (`I`). Go to where it should end and press **Set end here ]** (`O`). The kept part is shaded on the slider.
3. **▶ Preview clip** (`P`) plays from start to end. **▶ Check end** plays the last 3 seconds before the end mark.
4. Press **✓ Save clip** (Ctrl+S). The clip is written to `clipped\` under the same name. If that name is already used, it becomes `<name> (2)` and so on.

### 3. Loop
1. Click a file in the left list, which shows the project's clipped and split files and your source files. **Choose another file…** opens one from anywhere else. You can also select a clip on the right in stage 2 and press **Loop the selected file →**. If a file is already open when you switch to this stage, it stays open with its marks.
2. Mark the part to repeat with **[ Set start here** (`I`) and **Set end here ]** (`O`). Without marks the whole file is looped.
3. Set the **Number of loops**: how many times the part plays in total before it stops.
4. If the timing needs it, set a **Pause**. This much empty space (silence, and a black picture for video) is added at the end of every loop, including the last.
5. **▶ Preview loop** (`P`) prepares the loop and plays it with the repeats and pauses, so you hear what will be saved. `Space` stops it. If your sound output is slow to start, a video preview can run unevenly for the first few seconds; the saved file is not affected. Very long loops are previewed for about 5 minutes.
6. Press **✓ Save loop** (Ctrl+S). All the repeats are written as one file, `looped\<name>_loop`.

### Tascam DP-004 backups
The **Tascam import** screen (Ctrl+4) gets the audio out of song backups made by a Tascam DP-004 (`SONG….001`), without needing the recorder.

1. Press **Choose backup file…** and pick the backup. Its recorded tracks are listed with their lengths.
2. Untick any you don't want and press **Save as WAV**. Each track becomes a 16-bit, 44.1 kHz mono WAV file in `source\`, named `<backup>_track1.wav` and so on, with exactly the recorded samples. Silence before the first track starts is left out, and the tracks stay in step with each other.
3. **Open the first one in Split →** carries on with the normal workflow.

A recording that no track plays in full, such as a take that was partly replaced, is listed as well, unticked. Level, pan, effects and other mixer settings are not applied. Tascam doesn't publish this format; it was worked out from real backups. If a track has edits ClipSnip can't read, it says so and offers the complete recordings instead.

### Auto clip at quiet parts
Instead of marking cuts by hand, let ClipSnip find the pauses in a file's audio (for a video, its audio track). It works in stages 1 and 2.

1. Load a file and set **Auto clip where quiet for at least** to the number of seconds (default 2).
2. Press **Auto clip** (`A`). Every section between the quiet parts is saved as its own file, and the quiet parts are left out. In stage 1 the files go to `split\` as `<name>_part1`, `_part2`, …; in stage 2 to `clipped\` as `<name>_clip1`, `_clip2`, …

The **dB** value sets what counts as quiet (default -35). Raise it (e.g. -25) if background noise hides the pauses; lower it (e.g. -50) if soft speech is being cut away. Up to 0.25s of quiet is kept around each section, and sounds shorter than 0.1s are ignored. The whole file is scanned; the start/end marks are not used. Both settings are remembered.

Keys: `Space` play/pause, `←`/`→` skip 5s, `Shift+←`/`→` skip 1s, `X` split, `I`/`O` set start/end, `P` preview, `Ctrl+S` save clip or loop, `A` auto clip, `Ctrl+1`/`Ctrl+2`/`Ctrl+3` switch stage, `Ctrl+4` Tascam import.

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
