---
name: watch
description: "Review an authorized UI recording, find visual changes at specific timestamps, or answer follow-up questions from a local recording index."
disable-model-invocation: true
---

Use the bundled Watch Skill 1.4.3 engine. Run the launcher relative to this skill's directory, keeping the working directory at the project. It uses uv, obtains the Python dependencies on first use, and reuses uv's managed cache.

    python /path/to/this/skill/watch.py watch /absolute/path/to/recording.mp4 --start 0 --end 20 --max-frames 8 --no-whisper --no-ocr
    python /path/to/this/skill/watch.py ask VIDEO_ID "When did the dialog disappear?"

Use Python 3 (on Windows, `py -3` is also suitable). For OCR add `--extras ocr` before the command and drop `--no-ocr`; for local speech transcription add `--extras whisper` and drop `--no-whisper`. Multiple extras use commas. Inspect local input with FFmpeg and ffprobe available: use the OS media tools on PATH, or provision `~/.watch-skill/bin`. Set `WATCHSKILL_BIN_DIR` if selecting a different managed path. On first use optional OCR/speech models need provisioning. Use `python /path/to/this/skill/watch.py doctor --json` for missing prerequisites. If uv is unavailable, use Python 3.11+ and pip in a dedicated venv: install `watch-skill[perceive] @ file:///ABSOLUTE/PATH/TO/engine/watch_skill-1.4.3-py3-none-any.whl` and run the environment's `watch-skill` directly.

Read the actual frames and report timestamped observations. Reuse the returned video ID for follow-up questions. The index is local to the device and `WATCHSKILL_DATA_DIR` selects its location. For authorized network media, download a local copy or set `WATCHSKILL_OFFLINE=false` in the environment to enable acquisition for that task. Cloud transcription and remote vision are separate data transfers.
