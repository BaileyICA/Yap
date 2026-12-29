# Yap

Free, local, offline voice dictation for Windows — a Wispr Flow-style tool. Hold a hotkey, speak, release: your words are transcribed on your own PC (NVIDIA Parakeet on the GPU, CPU fallback; Whisper optional) and pasted into whatever app has focus.

## Run

### Download the Windows app

**[Download Yap for Windows](https://github.com/BaileyICA/Yap/releases/latest/download/Yap-Windows-x64.zip)** (latest release; older versions and release notes are on the [Releases page](https://github.com/BaileyICA/Yap/releases)). Extract the ZIP and run `Yap.exe`. Windows may show a SmartScreen prompt because the app is not code-signed; choose **More info → Run anyway** if you trust the download. The app stores settings, logs, history, meetings, and downloaded speaker models in `%LOCALAPPDATA%\Yap`. The speech model downloads on first launch, so allow time and disk space for that download.

Every push to `main` also builds a downloadable ZIP under the GitHub Actions run's **Artifacts**. To publish a version under **Releases**, push a version tag such as `v1.4.0`; the workflow stamps that version into the app and attaches the ZIP to the release.

### Updates

Yap checks GitHub for a newer release shortly after it starts and every six hours (only the version number is fetched). When one is out, an **Update available** card appears in the sidebar, the tray menu gets an **Update to vX** item, and Windows shows a notification. Click **Update now**: Yap downloads the new version, closes, replaces `Yap.exe` in place and starts again, with your settings and history untouched. Turn the check off or run it by hand under **Settings → Updates**. If `Yap.exe` sits in a folder it can't write to (such as Program Files) or you run from source, the button opens the release page instead.

### Run from source

- **Start menu / Desktop → Yap** — opens the Yap window and keeps dictation in the system tray (bottom-right, next to the clock). Made by `.venv\Scripts\python create_shortcuts.py`.
- **Bottom taskbar → dog icon** — pin the Yap desktop shortcut once and it stays available even when the window is closed.
- `start.bat` — same app but with a console, handy for debugging.
- Only one copy runs at a time; launching the shortcut again brings the existing window forward.

Tray icon: green = ready, yellow = loading/processing, red = listening or meeting recording, grey = paused. Right-click for the menu (Open Yap, Record a meeting, pause, **Start with Windows**, settings, history, log, quit). Windows 11 hides new tray icons behind the `^` arrow — drag Yap's icon out onto the taskbar, or turn it on under Settings → Personalization → Taskbar → Other system tray icons.

Errors are written to `data/yap.log`.

First run downloads the speech model once (Parakeet: ~2.5 GB for the GPU, ~650 MB int8 for CPU); after that nothing leaves your PC.

The Windows download includes the CUDA 12 runtime needed for Parakeet GPU mode. An NVIDIA GPU and a current NVIDIA driver are still required; Auto uses the GPU when available and falls back to CPU otherwise.

To enable an NVIDIA GPU when running from source, swap ONNX Runtime for its CUDA 12 build:

```
.venv\Scripts\python -m pip uninstall -y onnxruntime
.venv\Scripts\python -m pip install -r requirements-gpu.txt
```

## Use

| Action | Default |
|---|---|
| Dictate (hold) | `Ctrl + Win` |
| Hands-free start | **Double-tap** `Ctrl + Win` |
| Hands-free stop | **Double-tap** `Ctrl + Win` again |
| Hands-free (alternative) | `Ctrl + Alt + Space` toggles it |
| Edit selected text | `Ctrl + Alt + J`, say the change, then `Ctrl + Alt + J` again |
| Cancel | `Esc` while recording |

The shortcuts work while the speech model is still loading: talk straight away and Yap types it once the model is ready. If you've switched windows by then, the text goes on the clipboard instead.

Voice commands: "new line", "new paragraph", "scratch that" (drops what you just said in that sentence).

Start a dictation with **"scratch that"** (or "delete that" / "undo that") to remove the previous dictation from the app you're typing in; say it again to remove the one before. Anything after it is typed as usual ("scratch that, meet on Friday"). For safety Yap only removes text while the same window is in front and nothing has been typed or clicked since that dictation; otherwise it shows "Nothing to scratch" and leaves the text alone.

Pause for a bit over a second after a sentence and Yap starts a new paragraph. It never does this in a terminal, where a line break could run a command. Yap also looks at the text around your cursor, so a dictation gets a space before it when it needs one and a small letter when it carries on a sentence. Some apps don't let Yap see that text; there it only does this straight after another dictation. Words said twice by accident ("can you can you") are written once. Each of these has a switch in **Settings**.

### Editing by voice

Select some text, press `Ctrl + Alt + J`, say how to change it ("make this shorter", "turn this into bullet points", "make it friendlier") and press `Ctrl + Alt + J` again. The new version replaces the selection; `Ctrl + Z` brings the old one back. If you click or type while it's working, the result goes on the clipboard instead.

This uses a language model that runs on your PC through [Ollama](https://ollama.com), a free app. **Settings → Edit by voice** shows whether it's installed and downloads the model (about 2 GB). To use a different model, change `polish` → `model` in `config.json`.

In email apps (Outlook, Gmail, Thunderbird, …) Yap lays dictation out as an email. Saying "hey Ben, I need you to look at this for me, thanks" gives:

```
Hey Ben,

I need you to look at this for me.

Thanks,
```

A name after the sign-off ("…thanks, Bailey") goes on the line below it. A dictation with no greeting or sign-off is typed as usual, and other apps are unaffected. Turn it off under **Settings → Format emails**.

## Settings

Open **Yap → Settings → Speech model** to choose the speech engine, where to run it, and the Whisper models. **Auto** tries an NVIDIA GPU and falls back to CPU; **GPU** requires an NVIDIA GPU and a working driver; **CPU** keeps transcription on the CPU. Changes take effect after restarting Yap. The downloadable Windows build includes the CUDA runtime libraries for Parakeet GPU mode; source installs still need the GPU dependencies installed as described above. Advanced settings remain available in `config.json` (created on first run; restart to apply).

- `microphone` — the input to record from (pick it under **Settings → Microphone**, with a **Test** level meter); empty uses the Windows default, and Yap falls back to the default if the chosen mic is unplugged
- `engine` — `parakeet` (default; fastest and most accurate for English) or `whisper` (other languages)
- `inference_device` — `auto` (default; GPU then CPU), `gpu` (require GPU), or `cpu`
- `parakeet_model` — `nemo-parakeet-tdt-0.6b-v2` (English) or `nemo-parakeet-tdt-0.6b-v3` (25 European languages)
- `vocabulary` — names/jargon to spell your way. Near-misses in a transcript are snapped to these (`Greymont` → `Graymont`, `Lamin-X` → `Laminex`); Whisper also uses them as a hint
- `numbers_as_digits` — write spoken numbers as digits (`the fourteenth` → `the 14th`, `four and a half percent` → `4.5%`, `twenty twenty six` → `2026`); numbers under ten stay words unless they carry a unit (`5 pm`, `3%`)
- `replacements` — fix consistent mis-hearings (`"open ai": "OpenAI"`)
- `snippets` — say a phrase, get a block of text (`"my sign off": "Kind regards,\nBailey"`)
- `language` — `en`, `fr`, … or `auto`
- `gpu_model` / `cpu_model` — any faster-whisper model name (Whisper engine only)
- `insert_method` — `paste` (fast) or `type`
- `email_formatting` / `email_apps` — email layout on or off, and where it applies: a program (`"outlook.exe"`) or a word in the window title (`"Gmail"`, which covers Gmail in any browser)
- `check_for_updates` — look for new releases on GitHub (also in Settings)
- `auto_paragraphs` / `paragraph_pause` — new paragraph after a finished sentence and a pause this long, in seconds (`1.2`)
- `fit_cursor` — match spacing and capitals to the text around the cursor
- `remove_repeats` — drop words said twice by accident
- `overlay_style` — speaking visual: `dog`, `bars`, `wave`, `orb`, or `dots` (also in Settings)
- `live_words` — show the words above the visual while you talk (also in Settings); the pasted text is transcribed again from the whole recording, so it can differ slightly
- `polish` — optional AI rewrite (grammar, self-corrections, tone) using a free local LLM through [Ollama](https://ollama.com): install it, `ollama pull llama3.2:3b`, set `"enabled": true`

History of every dictation is in `data/history.jsonl`, and the **History** page searches all of it. **Settings → Keep dictation history** deletes old entries automatically (`history_days`: `0` keeps everything, `-1` saves nothing), and **Clear** empties it.

## Teaching Yap your words

**Settings → Dictionary** lists your vocabulary and learned fixes; add or remove entries there and they apply to the next dictation. To teach Yap from a real mistake, open **History**, click the pencil on a dictation, and correct it. Yap compares your version with what it wrote and offers each changed word as a fix (`Taze → Teys`); names are added to the vocabulary too, so similar mis-hearings get caught as well. Swaps of everyday words (`their → there`) are left unticked, since those are usually grammar edits rather than mis-hearings. Neither speech model is retrained: Yap applies your dictionary to the text after transcription, for dictation and meeting transcripts alike.

## Meeting recordings

Open **Yap → Meetings**, enter an optional title, and click **Start recording**. Yap records your microphone, your default Windows speaker output (for Zoom/Teams/browser calls, optional) and your primary screen (optional). Click **Stop & save** when the meeting ends.

To get minutes, open the meeting and click **Make minutes with Claude**. Yap turns the recording into text on your PC, with your microphone and the computer audio labelled separately, and opens a new Cowork task in [Claude's desktop app](https://claude.com/download) with your instructions filled in. Claude asks whether to attach the transcript: click **Attach**, then press Send. The audio and video are never sent. Change what it asks for under **Settings → Meeting recordings → Minutes instructions**.

Each meeting stays in `data/meetings/<timestamp>/` as `microphone.wav`, `computer.wav`, `screen.mp4` (5 fps, up to 1920 px wide) and `meeting.json`, plus `transcript-for-claude.md` once you make minutes. The screen recording has no sound; the WAV files are 16 kHz mono and the computer audio may start slightly after the microphone (`computer_offset` in `meeting.json`).

On a fresh environment, install Python dependencies with `.venv\Scripts\python -m pip install -r requirements.txt`. The dashboard and meeting capture use the same `python -m yap` launcher as dictation. Auto-start remains tray-only; opening the desktop shortcut shows the window.

## Comparing speech models (`bench.py`)

Scores Whisper turbo, Whisper large-v3 and NVIDIA Parakeet on the same audio against a reference paragraph (word error rate, plus the exact words each got wrong).

```
.venv\Scripts\python bench.py              # shows the paragraph, records 15 s, runs everything
.venv\Scripts\python bench.py --reuse      # re-run on your last recording
.venv\Scripts\python bench.py --wav x.wav  # any WAV (converted to 16 kHz mono automatically)
```

Parakeet runs from `.venv` (or `.venv-parakeet` if present), with models in `models/`. On the GPU it needs ONNX Runtime **1.24.4** (the last CUDA 12 build; see `requirements-gpu.txt`); newer ONNX Runtime wants CUDA 13. The bench scores the raw model output, before Yap's dictionary is applied.

## Notes

- Some elevated (admin) windows ignore synthetic paste unless Yap is also run as admin.
- The overlay pill never takes focus, so your cursor stays where it was. With several monitors it opens on the one with the window you are typing in.
