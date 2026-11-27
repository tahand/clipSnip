# ClipSnip
Capture clips from video and audio files, with a "look-back" so you can grab something *after* you've heard it.

## Using it
The application folder (the one containing `ClipSnip.exe`) has two folders:

| Folder    | Purpose |
|-----------|---------|
| `source\` | Put the audio/video files you want to snip from here. |
| `target\` | One sub folder per project. Each holds that project's snippets plus a `snippets.json` log. |

1. **Project → New project** (Ctrl+N) and give it a name. This creates `target\<name>\`.
2. Click a file in the **Source files** list to load and play it. Use the slider, the ±5s buttons or the arrow keys to move through it.
3. When you hear something you want, press **● Start snippet** (or `S`). The snippet starts **5 seconds before** the press. You can change this with the *Look back* setting.
4. Press **■ Stop snippet** (`S`) when you've got what you want. The snippet is saved in the background to `target\<project>\`, e.g. `003_interview_00-12-04.5_to_00-12-31.0.mp4`. `Esc` cancels a snippet you've started.

Keys: `Space` play/pause, `←`/`→` skip 5s, `S` start/stop snippet, `Esc` cancel snippet.

Snippets keep the source's format where possible: video formats mp4, mkv, mov, avi, wmv, webm, flv, mpg, ts, 3gp and ogv; audio formats mp3, wav, flac, aac, m4a, ogg, opus, wma, aiff and ac3. They're re-encoded so they start exactly at the requested time. If a format can't be written, the snippet is saved as `.mp4` (video) or `.wav` (audio) instead.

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
