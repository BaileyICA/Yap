"""Check that Yap's moving parts work on this machine.

Run with:  .venv\\Scripts\\python selftest.py
"""
import contextlib
import os
import sys
import tempfile
import threading
import time
from types import SimpleNamespace
from unittest import mock

os.environ.setdefault("HF_HUB_DISABLE_SYMLINKS_WARNING", "1")
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import numpy as np  # noqa: E402

from yap import config, textproc  # noqa: E402

PASS, FAIL = "  [ok]", "  [FAIL]"
failures = []


def check(name, fn):
    print(name)
    try:
        detail = fn()
        print(f"{PASS} {detail}")
    except Exception as e:  # noqa: BLE001
        print(f"{FAIL} {type(e).__name__}: {e}")
        failures.append(name)


def _config():
    cfg = config.load()
    return f"hold={cfg['hold_hotkey']}  toggle={cfg['toggle_hotkey']}  engine={cfg['engine']}"


def _mic():
    import sounddevice as sd

    from yap.audio import Recorder, SAMPLE_RATE

    dev = sd.query_devices(kind="input")["name"]
    r = Recorder()
    r.start()
    time.sleep(1.0)
    a = r.stop()
    if len(a) < SAMPLE_RATE * 0.5:
        raise RuntimeError(f"captured only {len(a) / SAMPLE_RATE:.2f}s")
    return f"{dev.strip()} | {len(a) / SAMPLE_RATE:.2f}s, peak {np.abs(a).max():.3f}"


def _clipboard():
    import pyperclip

    token = "yap-selftest"
    before = pyperclip.paste()
    pyperclip.copy(token)
    got = pyperclip.paste()
    pyperclip.copy(before or "")
    if got != token:
        raise RuntimeError("clipboard round-trip failed")
    return "copy/paste round-trip and restore"


def _text():
    cfg = {**config.load(), "replacements": {"open ai": "OpenAI", "e g": "e.g."}, "snippets": {"my sign off": "Cheers,\nBo"}}
    cases = [
        ("I use open ai. It is good, open ai, yes", "I use OpenAI. It is good, OpenAI, yes"),
        ("bring food, e g. fruit", "Bring food, e.g. fruit"),
        ("my sign off.", "Cheers,\nBo"),
        ("a 25 mm bolt and a 100 Ah battery, um, in the ER", "A 25 mm bolt and a 100 Ah battery, in the ER"),
        ("ten mm wide, mm, I think, ah, yes", "10 mm wide, I think, yes"),
        ("add a new line to the table", "Add a new line to the table"),
        ("there is one new line item on the next line of the quote", "There is one new line item on the next line of the quote"),
        ("show a list of the drives, motors and sensors", "Show a list of the drives, motors and sensors"),
        ("shopping list of eggs, milk and bread", "Shopping list:\n- Eggs\n- Milk\n- Bread"),
        ("um so, uh, hello there", "So, hello there"),
        ("can you can you send the, um, the file", "Can you send the file"),
        ("I want to, I want to go", "I want to go"),
        ("when I saw it, it was gone and gone and gone", "When I saw it, it was gone and gone and gone"),
        ("I think that that is very very good", "I think that that is very very good"),
        ("click on it it should open, and if you can you can go", "Click on it it should open, and if you can you can go"),
        ("meet tuesday, scratch that, meet friday", "Meet friday"),
        ("Hi. Meet Tuesday. Scratch that. Meet Friday.", "Hi. Meet Friday."),
        ("can you delete that file for me?", "Can you delete that file for me?"),
        ("I will strike that deal today.", "I will strike that deal today."),
        ("let's meet tomorrow, um.", "Let's meet tomorrow."),
        ("line one new line line two", "Line one\nline two"),
        ("meet on tuesday, no wait, wednesday", "Meet on wednesday"),
        ("by thursday the fourteenth, four and a half percent over", "By thursday the 14th, 4.5% over"),
        ("count one two three four five", "Count one two three four five"),
        ("my pin is four seven two nine", "My pin is 4729"),
        ("it costs twenty dollars and fifty cents", "It costs $20.50"),
        ("grocery list, add apples, bananas, vanilla ice cream, no wait, actually chocolate ice cream, barbecue sauce",
         "Grocery list:\n- Apples\n- Bananas\n- Chocolate ice cream\n- Barbecue sauce"),
    ]
    for src, want in cases:
        got = textproc.clean(src, cfg)
        if got != want:
            raise RuntimeError(f"{src!r} -> {got!r}, expected {want!r}")
    named = {**cfg, "vocabulary": ["Marck", "Wondai"],
             "replacements": {"mark": "Marck", "open ai": "OpenAI", "clawed": "Claude", "teh": "the"}}
    names = [  # a dictionary name must not take over the everyday word or the month it sounds like
        ("Hey Mark, can we mark it off?", "Hey Marck, can we mark it off?"),
        ("It is due in March, on March 5.", "It is due in March, on March 5."),
        ("I use open ai and clawed on teh laptop", "I use OpenAI and Claude on the laptop"),
        ("We stopped at Wandai", "We stopped at Wondai"),
    ]
    for src, want in names:
        got = textproc.clean(src, named)
        if got != want:
            raise RuntimeError(f"{src!r} -> {got!r}, expected {want!r}")
    times = [
        ("booked for Tuesday the twenty first at ten thirty, so", "Booked for Tuesday the 21st at 10:30, so"),
        ("it runs from nine fifteen to ten forty five", "It runs from 9:15 to 10:45"),
        ("call me at two thirty pm", "Call me at 2:30 pm"),
        ("the seven twenty am flight", "The 7:20 am flight"),
        ("move the ten thirty meeting to Friday", "Move the 10:30 meeting to Friday"),
        ("with two forty volt relays", "With two 40 volt relays"),
        ("an offer of twenty two fifty on orders", "An offer of 22 50 on orders"),
        ("after two thirty minute calls", "After two 30 minute calls"),
        ("we got it at four fifty dollars", "We got it at four $50"),
        ("by ten twenty foot containers", "By 10 20 foot containers"),
        ("at ten thirty percent", "At 10 30%"),
        ("around four twenty milliamps", "Around four 20 milliamps"),
    ]
    for src, want in times:
        got = textproc.clean(src, cfg)
        if got != want:
            raise RuntimeError(f"{src!r} -> {got!r}, expected {want!r}")
    emails = [
        ("Hey Ben, I need you to look at this for me, thanks.",
         "Hey Ben,\n\nI need you to look at this for me.\n\nThanks,"),
        ("Dear Mr. Smith, the invoice is attached. Kind regards, Bailey Long.",
         "Dear Mr. Smith,\n\nThe invoice is attached.\n\nKind regards,\nBailey Long"),
        ("Hey, can you send me the file? Thanks so much!", "Hey,\n\nCan you send me the file?\n\nThanks so much,"),
        ("Sounds good, see you then.", "Sounds good, see you then."),
        ("I wanted to say thank you.", "I wanted to say thank you."),
    ]
    for src, want in emails:
        got = textproc.format_email(src)
        if got != want:
            raise RuntimeError(f"email {src!r} -> {got!r}, expected {want!r}")
    fits = [  # (dictation, before the cursor, after it, wanted)
        ("Because it works.", "I like it", "", " because it works."),
        ("Because it works.", "I like it. ", "", "Because it works."),
        ("The next one.", "Done.", "", " The next one."),
        ("Sarah is here.", "I think", "", " Sarah is here."),  # could be a name, so it keeps its capital
        ("I went.", "and ", "", "I went."),
        ("The red.", "I like ", "car a lot", "the red "),
        ("Hello.", "Hi Ben,\n", "", "Hello."),
        ("Hello.", "", "", "Hello."),
        ("The file.", "PS C:\\> ", "", "The file."),
        ("The file.", None, "", "The file."),
    ]
    for src, before, after, want in fits:
        got = textproc.fit(src, before, after)
        if got != want:
            raise RuntimeError(f"fit {src!r} after {before!r} -> {got!r}, expected {want!r}")
    said = "Ask cloud about it."
    edits = [  # (field after paste, field now, user's version of the dictation)
        ("Hi. Ask cloud about it. Bye", "Hi. Ask Claude about it. Bye", "Ask Claude about it."),
        ("Ask cloud about it.", "Ask Claude about it. And more", "Ask Claude about it. And more"),
        ("Hi. Ask cloud about it.", "Hello. Ask Claude about it.", None),  # edit reaches outside it
        ("Hi there", "Hi there!", None),  # dictation not in the field
        ("Ask cloud about it.", "Meeting minutes for the project team. " * 20, None),  # the page changed, not a fix
        ("Ask cloud about it.", "Sorry, wrong window entirely", None),
    ]
    for before, after, want in edits:
        got = textproc.edited_dictation(before, after, said)
        if got != want:
            raise RuntimeError(f"edit {before!r} -> {after!r} gave {got!r}, expected {want!r}")
    undos = [("Scratch that, meet Friday", (True, "meet Friday")), ("Delete that.", (True, "")),
             ("Delete that email from my drafts", (False, "Delete that email from my drafts"))]
    for src, want in undos:
        got = textproc.undo_command(src)
        if got != want:
            raise RuntimeError(f"undo {src!r} -> {got!r}, expected {want!r}")
    return f"{len(cases) + len(names) + len(times)} cleanup cases, {len(fits)} cursor cases, {len(emails)} email cases, {len(edits)} edit cases, {len(undos)} undo cases"


def _stats():
    from datetime import date

    from yap import stats
    days = {"2026-10-12": [1, 5], "2026-10-19": [2, 10], "2026-10-21": [1, 3], "2026-10-22": [4, 40, 12.0, 30]}
    today = date(2026, 10, 22)  # a Thursday
    daily, weekly = stats.daily(days, 3, today), stats.weekly(days, 2, today)
    want_daily = [(date(2026, 10, 20), 0, 0), (date(2026, 10, 21), 1, 3), (date(2026, 10, 22), 4, 40)]
    want_weekly = [(date(2026, 10, 12), 1, 5), (date(2026, 10, 19), 7, 53)]
    if daily != want_daily or weekly != want_weekly:
        raise RuntimeError(f"daily {daily}, weekly {weekly}")
    wpm = stats.speaking_wpm(days)
    if wpm != 150 or stats.minutes_saved(150, wpm) != 2.75:
        raise RuntimeError(f"speaking {wpm} wpm, saved {stats.minutes_saved(150, wpm)} min")
    with _sandbox():
        with open(stats.PATH, "w", encoding="utf-8") as f:
            f.write('{"2026-10-12": [50, 900, 300, 900]}')
        def locked(path, mode="r", **kwargs):
            if mode == "r":
                raise PermissionError("locked")
            return open(path, mode, **kwargs)

        with mock.patch.object(stats, "open", locked, create=True):
            if stats.load() != {}:
                raise RuntimeError("a locked stats file should show as empty")
            with contextlib.suppress(OSError):
                stats.record("hello there", 2)
        if stats.load().get("2026-10-12") != [50, 900, 300, 900]:
            raise RuntimeError(f"a locked stats file was overwritten: {stats.load()}")
        with open(stats.PATH, "w", encoding="utf-8") as f:
            f.write("{broken")
        stats.record("hello there", 2)
        if not os.path.exists(stats.PATH + ".bad"):
            raise RuntimeError("a damaged stats file was overwritten without a copy")
    return "daily and weekly totals, speaking speed, time saved, locked and damaged files"


@contextlib.contextmanager
def _sandbox():
    """Point Yap's settings, history, stats and log at a temporary folder."""
    from yap import stats

    with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as folder:
        paths = {name: os.path.join(folder, file) for name, file in (
            ("CONFIG_PATH", "config.json"), ("HISTORY_PATH", "history.jsonl"), ("LOG_PATH", "yap.log"))}
        with mock.patch.multiple(config, DATA_DIR=folder, **paths), \
                mock.patch.object(stats, "PATH", os.path.join(folder, "stats.json")):
            yield folder


class _Pill:
    """Stands in for the overlay and remembers what it was told to show."""

    def __init__(self, _style=None):
        self.shown = None

    def show(self, _kind, text):
        self.shown = text

    def hide(self):
        self.shown = None

    def level(self, _value):
        pass

    def live(self, text):
        self.words = text


@contextlib.contextmanager
def _dictation(transcribe, insert, live_words=False, load=None):
    """A real App with a pretend mic, speech model, pill and paste, and its worker running."""
    from yap import app

    with _sandbox(), mock.patch.object(app, "Overlay", _Pill), mock.patch.object(app, "insert", insert), \
            mock.patch.object(app.keyboard, "send"):
        a = app.App()
        a.cfg.update(learn_hand_fixes=False, fit_cursor=False, email_formatting=False, live_words=live_words)
        a.recorder = SimpleNamespace(start=lambda: None, stop=lambda: np.zeros(16000, dtype=np.float32),
                                     tail=lambda _seconds: (np.zeros(8000, dtype=np.float32), False))
        a.tr = SimpleNamespace(load=load or (lambda: None), device="cpu", transcribe=transcribe)
        threading.Thread(target=a.worker, daemon=True).start()
        if not load:
            _wait(lambda: a.state == "idle", "the model to load")
        yield a


def _wait(ready, what):
    deadline = time.monotonic() + 5
    while not ready():
        if time.monotonic() > deadline:
            raise RuntimeError(f"timed out waiting for {what}")
        time.sleep(0.01)


def _press(a, *names):
    for name in names:
        a.on_key(SimpleNamespace(name=name, event_type="down"))


def _release(a, *names):
    for name in names:
        a.on_key(SimpleNamespace(name=name, event_type="up"))


def _dictate():
    """Paste failures, privacy of the log, and dictating again before the last one is finished."""
    from yap import history

    def held_clipboard(*_):
        raise RuntimeError("clipboard is held by another app")

    with _dictation(lambda _audio: "a long thought", held_clipboard) as a:
        a.start_rec("hold")
        a.stop_rec()
        _wait(lambda: a.state == "idle", "the failed paste")
        if [item["text"] for item in history.recent()] != ["A long thought"]:
            raise RuntimeError(f"a dictation that couldn't be pasted was lost: {history.recent()}")

    pasted, transcribing = [], threading.Event()

    def slow(_audio):
        transcribing.wait(5)
        return "secret words"

    with _dictation(slow, lambda text, _method: pasted.append(text)) as a:
        _press(a, "ctrl", "windows")  # straight after "Ready", whose timer must not hide the pill
        time.sleep(1.7)
        if a.overlay.shown != "Listening...":
            raise RuntimeError(f"pill showed {a.overlay.shown!r} while recording")
        _release(a, "ctrl", "windows")
        if a.state != "busy":
            raise RuntimeError(f"expected busy, got {a.state}")
        _press(a, "ctrl", "windows")  # the next dictation starts before the first is transcribed
        if a.state != "recording":
            raise RuntimeError("a dictation started while transcribing was ignored")
        transcribing.set()
        time.sleep(0.5)
        if pasted or a.overlay.shown != "Listening...":
            raise RuntimeError(f"pasted {pasted} with the hotkey still held; pill {a.overlay.shown!r}")
        _release(a, "ctrl", "windows")
        _wait(lambda: len(pasted) == 2 and a.state == "idle", "both dictations")
        transcribing.clear()
        _press(a, "ctrl", "windows")
        time.sleep(0.4)
        _release(a, "ctrl", "windows")
        _press(a, "ctrl", "windows")
        _press(a, "esc")  # cancelling the second must not strand the first
        _release(a, "esc", "ctrl", "windows")
        if a.state != "busy":
            raise RuntimeError(f"cancelling the next dictation left state {a.state} with one still transcribing")
        transcribing.set()
        _wait(lambda: len(pasted) == 3 and a.state == "idle", "the dictation before the cancelled one")
        _wait(lambda: a.overlay.shown is None, "the pill to hide")

        with open(config.LOG_PATH, encoding="utf-8") as f:
            if "secret" in f.read().lower():
                raise RuntimeError("the log contains dictated words")
        with open(config.LOG_PATH, "a", encoding="utf-8") as f:  # as written by 1.9.2 and earlier
            f.write("2026-01-01 10:00:00 1.0s audio -> 0.5s: 'secret words'\n"
                    "2026-01-01 10:00:01 Hand fix spotted: 'secret' -> 'words'\n"
                    "2026-01-01 10:00:02 Scratched 'secret words'\n2026-01-01 10:00:02 Learned: 'secret' -> 'words'\n2026-01-01 10:00:03 Model ready\n")
        history.clear()
        with open(config.LOG_PATH, encoding="utf-8") as f:
            log = f.read()
        if "secret" in log or "10:00:03 Model ready" not in log:
            raise RuntimeError(f"clearing history left the log as {log!r}")
    return "failed paste kept, back-to-back dictations, cancel, pill, private log"


def _dictate_while_loading():
    """The hotkey records before the model is ready; the words arrive once it is, in the window they were meant for."""
    from yap import app, inputwatch

    window, pasted, copied = [7], [], []

    @contextlib.contextmanager
    def loading(error=None):
        go = threading.Event()

        def load():
            go.wait(5)
            if error:
                raise RuntimeError(error)

        with _dictation(lambda _audio: "early words", lambda text, _method: pasted.append(text), load=load) as a, \
                mock.patch.object(inputwatch, "foreground", lambda: window[0]), \
                mock.patch.object(app.pyperclip, "copy", copied.append):
            yield a, go

    def dictate(a, want):
        a.start_rec("hold")
        if a.state != "recording":
            raise RuntimeError(f"the hotkey was ignored while loading (state {a.state})")
        a.stop_rec()
        if a.state != want:
            raise RuntimeError(f"expected {want} after dictating while loading, got {a.state}")

    with loading() as (a, go):
        a.start_rec("hold")
        a.stop_rec(discard=True)
        if a.state != "loading":
            raise RuntimeError(f"cancelling while loading left state {a.state}")
        dictate(a, "busy")
        dictate(a, "busy")
        if pasted:
            raise RuntimeError("pasted before the model was ready")
        go.set()
        _wait(lambda: a.state == "idle", "the early dictations")
    if pasted != ["Early words"] * 2 or copied:
        raise RuntimeError(f"pasted {pasted}, copied {copied}")

    with loading() as (a, go):  # still talking when the model becomes ready
        a.start_rec("hold")
        go.set()
        _wait(a.model_ready.is_set, "the model to load")
        time.sleep(0.1)
        if a.state != "recording" or a.overlay.shown != "Listening...":
            raise RuntimeError(f"loading interrupted the recording: {a.state}, pill {a.overlay.shown!r}")
        a.stop_rec()
        _wait(lambda: a.state == "idle", "the dictation")
    if len(pasted) != 3:
        raise RuntimeError(f"pasted {pasted}")

    with loading() as (a, go):  # another window is in front by the time the model is ready
        dictate(a, "busy")
        window[0] = 8
        go.set()
        _wait(lambda: a.state == "idle", "the dictation")
        if a.overlay.shown != "Copied, press Ctrl+V":
            raise RuntimeError(f"pill showed {a.overlay.shown!r}")
    if len(pasted) != 3 or copied != ["Early words"]:
        raise RuntimeError(f"pasted {pasted}, copied {copied}")

    with loading("no model") as (a, go):
        dictate(a, "busy")
        a.start_rec("hold")
        go.set()
        _wait(lambda: a.model_error, "the load to fail")
        a.stop_rec()
        a.start_rec("hold")
        if a.state != "loading" or a.jobs.unfinished_tasks:
            raise RuntimeError(f"a failed load left state {a.state}")
    return "recorded while loading, pasted when ready, copied if the window changed, failed load handled"


def _live_words():
    """Words appear while recording, and nothing about them can disturb the dictation itself."""
    from yap.audio import Recorder

    cfg = {**config.DEFAULTS, "replacements": {"open ai": "OpenAI"}}
    for heard, cut, want in (("um ask open ai about it.", False, "ask OpenAI about it"),
                             ("aph ask open ai?", True, "…ask OpenAI"), ("", False, ""), ("aph", True, "")):
        if (got := textproc.preview(heard, cfg, cut)) != want:
            raise RuntimeError(f"preview {heard!r} -> {got!r}, expected {want!r}")

    r = Recorder()
    r._chunks = [np.full(8000, n, dtype=np.float32) for n in range(4)]
    (short, cut), (whole, uncut) = r.tail(0.75), r.tail(12)
    if (len(short), short[0], short[-1], cut, len(whole), uncut) != (12000, 2, 3, True, 32000, False):
        raise RuntimeError("the recorder gave the wrong piece of audio")

    pasted = []
    with _dictation(lambda _audio: "hello there", lambda text, _method: pasted.append(text), live_words=True) as a:
        a.start_rec("hold")
        _wait(lambda: getattr(a.overlay, "words", "") == "hello there", "live words")
        a.stop_rec()
        _wait(lambda: a.state == "idle", "the dictation")
        a.overlay.words = None
        a.cfg["live_words"] = False
        a.start_rec("hold")
        time.sleep(0.8)
        a.stop_rec()
        _wait(lambda: a.state == "idle", "the dictation")
        if a.overlay.words is not None:
            raise RuntimeError("live words shown with the setting off")

    def broken(_audio):
        if a.state == "recording":
            raise RuntimeError("preview failed")
        return "still works"

    with _dictation(broken, lambda text, _method: pasted.append(text), live_words=True) as a:
        a.start_rec("hold")
        time.sleep(0.8)
        a.stop_rec()
        _wait(lambda: a.state == "idle", "the dictation")
    if pasted != ["Hello there", "Hello there", "Still works"]:
        raise RuntimeError(f"pasted {pasted}")
    return "shown while recording, off when turned off, a failed preview is harmless"


def _lock_screen():
    """Win+L hides the key releases from Yap; Ctrl on its own must not start a recording afterwards."""
    from yap import app, inject, inputwatch

    clock, held = [1000.0], set()
    fake_time = SimpleNamespace(time=lambda: clock[0], strftime=time.strftime, sleep=time.sleep,
                                monotonic=time.monotonic)
    with _dictation(lambda _audio: "", lambda *_: None) as a, mock.patch.object(app, "time", fake_time), \
            mock.patch.object(inputwatch, "held", held.__contains__, create=True):
        _press(a, "left windows", "l")
        clock[0] += 60
        _press(a, "ctrl")
        if a.state != "idle":
            raise RuntimeError("Ctrl alone started a recording after Win+L")
        _release(a, "ctrl")
        held.add("ctrl")
        _press(a, "ctrl")
        clock[0] += 60  # a key that really is still down still counts
        _press(a, "windows")
        if a.state != "recording":
            raise RuntimeError("holding Ctrl for a while, then Win, did not record")
        held.clear()  # locked mid-dictation: neither release is seen
        clock[0] += 60
        _press(a, "a")
        if a.state != "idle":
            raise RuntimeError(f"still {a.state} after the screen was locked mid-dictation")
        with mock.patch.object(inject.keyboard, "is_pressed", return_value=True):
            if not inject.wait_for_modifiers_release(timeout=0.1):
                raise RuntimeError("pasting waits for a key that isn't down")
    return "stuck Win key ignored, real holds kept"


def _crash_video():
    """A copy of screen.mp4 taken mid-recording is what a crash would leave; it must play."""
    import av
    from PIL import Image

    from yap import meetings

    def noise(**_):
        return Image.fromarray(np.random.default_rng().integers(0, 255, (240, 320, 3), dtype=np.uint8))

    def frames(path):
        with av.open(path) as video:
            return sum(1 for _ in video.decode(video=0))

    with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as folder, \
            mock.patch.object(meetings, "MEETINGS_DIR", folder), mock.patch.object(meetings, "SCREEN_FPS", 50), \
            mock.patch.object(meetings.ImageGrab, "grab", noise):
        capture = meetings.MeetingCapture("Test", monitor=(0, 0, 320, 240))
        t = threading.Thread(target=capture._record_screen, daemon=True)
        t.start()
        time.sleep(3)
        with open(capture.screen_path, "rb") as f:
            partial = f.read()
        capture._stop.set()
        t.join(10)
        if capture._screen_error:
            raise RuntimeError(capture._screen_error)
        crashed = os.path.join(folder, "crashed.mp4")
        with open(crashed, "wb") as f:
            f.write(partial)
        whole = frames(capture.screen_path)
        saved = frames(crashed)
        if not 0 < saved <= whole:
            raise RuntimeError(f"{saved} of {whole} frames survive a crash")
    return f"{saved} of {whole} frames survive a crash"


def _minutes():
    """Both sides of a meeting end up in one transcript, in order, and Claude is opened with it."""
    import json
    import wave
    from urllib.parse import parse_qs, urlsplit

    from yap import minutes

    talk = [(t, t + 0.9, " word." if t in (30, 55) else " word") for t in range(70)]
    if [round(start) for start, _speaker, _text in minutes._turns([("Microphone", 0, talk)])] != [0, 56]:
        raise RuntimeError("a long line was not split at the end of a sentence")

    said = {"microphone.wav": [(1.0, 1.3, " Hello"), (1.3, 1.6, " open"), (1.6, 1.9, " ai."), (9.0, 9.5, " Agreed.")],
            "computer.wav": [(5.5, 6.0, " Hi"), (6.0, 6.5, " there.")]}
    opened, updates = [], []

    def words(path):
        if len(minutes.read_wav(path)) != 1600:
            raise RuntimeError("the recording was read wrongly")
        return said[os.path.basename(path)]

    with tempfile.TemporaryDirectory() as folder, _dictation(lambda _audio: "", lambda _text, _method: None) as a, \
            mock.patch.object(minutes, "claude_installed", lambda: installed), \
            mock.patch.object(minutes.os, "startfile", opened.append, create=True):
        for name in said:
            with wave.open(os.path.join(folder, name), "wb") as f:
                f.setnchannels(1)
                f.setsampwidth(2)
                f.setframerate(16000)
                f.writeframes(bytes(3200))
        with open(os.path.join(folder, "meeting.json"), "w", encoding="utf-8") as f:
            json.dump({"title": "Test & plan", "created": "2026-12-29T09:00:00", "duration": 3700,
                       "computer_offset": -0.5}, f)
        a.window = SimpleNamespace(update=lambda *_: updates.append(a.minutes_folder))
        a.tr.words = words
        a.cfg.update(replacements={"open ai": "OpenAI"}, minutes_prompt="Minutes, please: who & what?")

        def make():
            a.make_minutes(folder)
            _wait(lambda: not a.minutes_folder, "the minutes")
            return a.minutes_result

        installed = True
        result = make()
        if result != (folder, "Opened in Claude. Click Attach there, then press Send.", True) or updates != [folder, None]:
            raise RuntimeError(f"finished with {result}, updates {updates}")
        path = os.path.join(folder, minutes.TRANSCRIPT)
        with open(path, encoding="utf-8") as f:
            text = f.read()
        lines = [line for line in text.splitlines() if line.startswith("**[")]
        want = ["**[00:01] Microphone:** Hello OpenAI.", "**[00:05] Computer audio:** Hi there.",
                "**[00:09] Microphone:** Agreed."]
        if lines != want or "# Test & plan" not in text or "Length: 1:01:40" not in text:
            raise RuntimeError(f"transcript is wrong: {text}")
        link = urlsplit(opened[0])
        if (link.scheme, link.netloc, link.path) != ("claude", "cowork", "/new") or \
                parse_qs(link.query) != {"q": ["Minutes, please: who & what?"], "file": [path]}:
            raise RuntimeError(f"opened {opened[0]}")

        a.cfg["minutes_prompt"] = "Be thorough. " * 300  # too long for a link, so it goes in a file
        make()
        files = parse_qs(urlsplit(opened[1]).query)["file"]
        if len(opened[1]) > minutes.MAX_LINK or files != [path, os.path.join(folder, minutes.INSTRUCTIONS)]:
            raise RuntimeError(f"long instructions opened {opened[1][:200]}")
        installed = False
        if make()[2] or len(opened) != 2:
            raise RuntimeError("a missing Claude app went unnoticed")
        said = {name: [] for name in said}
        if make()[1] != "No speech was found in this recording.":
            raise RuntimeError(f"a silent meeting gave {a.minutes_result}")
        if len(minutes.claude_link(path, config.DEFAULTS["minutes_prompt"])) > minutes.MAX_LINK - 300:
            raise RuntimeError("the default instructions barely fit in a link")
    return "both sides in order, names fixed, Claude opened with the transcript"


def _dog():
    """The sprite sheet holds every frame the pill asks for, each drawn and none cut off by its cell."""
    from yap import overlay

    frames = overlay.dog_frames(1.5)
    for name, (count, _seconds) in overlay.DOG_ANIMS.items():
        if len(frames[name]) != count:
            raise RuntimeError(f"{name}: {len(frames[name])} frames, expected {count}")
        for index, frame in enumerate(frames[name]):
            box = frame.getchannel("A").point(lambda a: 255 * (a > 40)).getbbox()
            if not box or box[0] == 0 or box[1] == 0 or box[2] == frame.width:
                raise RuntimeError(f"{name} frame {index} is blank or cut off: {box} in {frame.size}")
    return f"{sum(map(len, frames.values()))} frames, all whole"


def _shown_pill():
    """(left, top, right, bottom) of this process's visible pill in physical pixels, or None."""
    import ctypes
    from ctypes import wintypes

    user32 = ctypes.WinDLL("user32")
    user32.SetThreadDpiAwarenessContext(ctypes.c_void_p(-4))
    found = []

    @ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)
    def look(hwnd, _):
        pid, name, rect = wintypes.DWORD(), ctypes.create_unicode_buffer(50), wintypes.RECT()
        user32.GetWindowThreadProcessId(wintypes.HWND(hwnd), ctypes.byref(pid))
        user32.GetClassNameW(wintypes.HWND(hwnd), name, 50)
        if pid.value == os.getpid() and name.value == "TkTopLevel" and user32.IsWindowVisible(wintypes.HWND(hwnd)):
            user32.GetWindowRect(wintypes.HWND(hwnd), ctypes.byref(rect))
            found.append((rect.left, rect.top, rect.right, rect.bottom))
        return True

    user32.EnumWindows(look, 0)
    if len(found) > 1:
        raise RuntimeError(f"more than one pill showing: {found}")
    return found[0] if found else None


def _monitors():
    """The pill opens on the monitor in use, at that monitor's scale. Pretend monitors, off every real screen."""
    from yap import meetings, overlay

    *rect, scale = overlay.active_monitor()
    if tuple(rect) not in meetings.monitors() or not 1 <= scale <= 5:
        raise RuntimeError(f"active monitor {rect} at {scale} isn't one of {meetings.monitors()}")

    small, large = (-20000, -9000, -18080, -7920, 1.0), (-18080, -9000, -14240, -6840, 2.0)
    now = [small]
    with mock.patch.object(overlay, "active_monitor", lambda: now[0]):
        pill = overlay.Overlay("bars")
        for screen, kind, home in ((small, "listening", small), (large, "working", small),  # stays put mid-dictation
                                   (large, "listening", large), (small, "listening", small)):
            now[0] = screen
            pill.show(kind, "Test")
            left, _top, right, bottom, k = home
            width, height = overlay.LIVE_W * k, (overlay.LIVE_H + overlay.BASE_H) * k
            x, y = (left + right - width) // 2, bottom - height - 70 * k
            want = tuple(int(v) for v in (x, y, x + width, y + height))
            _wait(lambda want=want: _shown_pill() == want, f"the pill at {want}; it is at {_shown_pill()}")
        pill.hide()
        _wait(lambda: _shown_pill() is None, "the pill to hide")
    return "follows the monitor in use, at its scale, and stays put mid-dictation"


def _junk():
    from yap.transcribe import Transcriber

    tr = Transcriber(config.DEFAULTS)
    heard = SimpleNamespace(text="-.", tokens=["-", "."], timestamps=[0.1, 0.2])
    tr.model = SimpleNamespace(with_timestamps=lambda: SimpleNamespace(recognize=lambda _audio: heard))
    if out := tr.transcribe(np.zeros(16000, dtype=np.float32)):
        raise RuntimeError(f"punctuation on its own was typed: {out!r}")
    return "punctuation-only result dropped"


def _paragraph_breaks():
    """A pause after a finished sentence starts a paragraph; one mid-sentence, or after a few words, doesn't."""
    from yap.transcribe import Transcriber

    def said(*sentences):
        tokens, times, at = [], [], 0.0
        for sentence, pause in sentences:
            for word in sentence.split():
                stop = word[-1] in ".?!"
                tokens += [" " + word.rstrip(".?!")] + [word[-1]] * stop
                times += [at] + [at + 0.1] * stop
                at += 0.3
            at += pause
        tr = Transcriber(config.DEFAULTS)
        result = SimpleNamespace(text=" ".join(s for s, _ in sentences), tokens=tokens, timestamps=times)
        tr.model = SimpleNamespace(with_timestamps=lambda: SimpleNamespace(recognize=lambda _audio: result))
        return tr.transcribe(np.zeros(16000 * 20, dtype=np.float32))

    long = "one two three four five six seven eight nine ten eleven twelve thirteen fourteen fifteen sixteen."
    for sentences, breaks in ((((long, 2), ("and then this one here.", 0)), 1),
                              (((long, 0.3), ("and then this one here.", 0)), 0),
                              (((long[:-1], 2), ("and then this one here.", 0)), 0),
                              ((("just a second.", 2), (long, 0)), 0)):
        out = said(*sentences)
        if out.count("\n\n") != breaks or out.split() != " ".join(s for s, _ in sentences).split():
            raise RuntimeError(f"expected {breaks} breaks: {out!r}")
    # The model stamps the last word and full stop late; the sound says how long the pause really was.
    from yap.transcribe import _fit_pauses
    hiss = np.random.default_rng(0).normal(0, 0.001, 16000 * 8).astype(np.float32)
    hiss[:16000 * 3] *= 100
    hiss[int(16000 * 4.5):] *= 100
    fitted = _fit_pauses([(1.0, 1.4, " one"), (2.9, 4.0, " two."), (4.4, 4.8, " three")], hiss)
    if [round(t, 1) for word in fitted for t in word[:2]] != [1.0, 1.4, 2.9, 3.0, 4.5, 4.8]:
        raise RuntimeError(f"pause edges not found in the sound: {fitted}")
    pasted = []
    for on, want in ((True, "First part.\n\nSecond part."), (False, "First part. Second part.")):
        from yap import apps
        with _dictation(lambda _audio: "First part.\n\nSecond part.", lambda text, _method: pasted.append(text)) as a, \
                mock.patch.object(apps, "foreground", lambda: ("notepad.exe", "")) as _:
            a.cfg["auto_paragraphs"] = on
            a.start_rec("hold")
            a.stop_rec()
            _wait(lambda: a.state == "idle", "the dictation")
        if pasted.pop() != want:
            raise RuntimeError(f"wrong paragraphs with the setting {on}")
    return "after a finished sentence and a pause, never mid-sentence, off when turned off"


def _search():
    from yap import history

    with _sandbox():
        for n in range(150):
            history.append("", f"Note {n} about the {'Pump' if n % 10 == 0 else 'valve'}", 0)
        (items, total), (everything, count) = history.search("pump NOTE"), history.search("")
        if total != 15 or items[0]["text"] != "Note 140 about the Pump" or (len(everything), count) != (100, 150):
            raise RuntimeError(f"found {total}, first {items[:1]}, all {len(everything)} of {count}")
        if history.search("nothing here") != ([], 0):
            raise RuntimeError("found something that isn't there")
    return "every word, any case, newest first, beyond the latest 100"


def _voice_edit():
    """The selection is replaced, or left alone with a reason; never pasted over something else."""
    from yap import app, apps, history, inputwatch, llm, uia

    pasted, copied, asked = [], [], []
    selection, window, program = ["  the long version\n"], [1], ["notepad.exe"]

    def chat(_cfg, _system, text, _timeout, _examples):
        asked.append(text)
        if not asked[1:]:
            return '"Short."'
        window[0] += switch
        if missing:
            raise llm.Unavailable("Ollama isn't running")
        return "Here is the shorter text:\n\nShort.\n\nSincerely,\n[Your Name]"

    switch, missing = 0, False
    with _dictation(lambda _audio: "Make this shorter.", lambda text, _method: pasted.append(text)) as a, \
            mock.patch.object(llm, "chat", chat), mock.patch.object(llm, "warm_up", lambda _cfg: None), \
            mock.patch.object(uia, "cursor", lambda: ("", selection[0], "")), \
            mock.patch.object(inputwatch, "foreground", lambda: window[0]), \
            mock.patch.object(apps, "foreground", lambda: (program[0], "")), \
            mock.patch.object(app.pyperclip, "copy", copied.append):
        def edit(want):
            a.on_edit()
            if a.state != "recording":
                raise RuntimeError(f"the shortcut left state {a.state}")
            a.on_edit()
            _wait(lambda: a.state == "idle", "the edit")
            if a.overlay.shown != want:
                raise RuntimeError(f"pill showed {a.overlay.shown!r}, expected {want!r}")

        edit("Edited")
        edit("Edited")
        if pasted != ["  Short.\n"] * 2 or "Make this shorter." not in asked[0] or "long version" not in asked[0]:
            raise RuntimeError(f"pasted {pasted} after asking {asked}")
        if history.recent()[0]["text"] != "Short.":
            raise RuntimeError("the edit isn't in the history")
        switch = 1
        edit("Copied, press Ctrl+V")
        switch, missing = 0, True
        edit("Ollama isn't running")
        selection[0] = ""
        edit("Select text first")
        program[0] = "WindowsTerminal.exe"
        edit("Can't edit here")
        a.start_rec("hold")
        a.stop_rec()
        _wait(lambda: a.state == "idle", "a normal dictation")
    if pasted[2:] != ["Make this shorter."] or copied != ["  Short.\n"]:
        raise RuntimeError(f"pasted {pasted}, copied {copied}")
    return "replaced, copied if the window changed, and left alone with a reason otherwise"


def _model():
    """The real model, in its own process: loading must not freeze this one, and it can be replaced if it dies."""
    from yap.speech import SpeechProcess, SpeechStopped

    tr = SpeechProcess(config.load(), log=lambda m: print(f"       {m}"))
    ticks, loading = [], threading.Event()

    def tick():
        while not loading.is_set():
            ticks.append(time.monotonic())
            time.sleep(0.01)

    threading.Thread(target=tick, daemon=True).start()
    t = time.time()
    tr.load()
    load = time.time() - t
    loading.set()
    freeze = max(b - a for a, b in zip(ticks, ticks[1:]))
    if freeze > 0.5:
        raise RuntimeError(f"loading froze Yap for {freeze:.1f}s")

    # 3 seconds of silence: must come back empty, not hallucinated text.
    silence = np.zeros(16000 * 3, dtype=np.float32)
    t = time.time()
    out = tr.transcribe(silence)
    took = time.time() - t
    with tempfile.TemporaryDirectory() as folder:
        import wave

        path = os.path.join(folder, "silence.wav")
        with wave.open(path, "wb") as f:
            f.setnchannels(1)
            f.setsampwidth(2)
            f.setframerate(16000)
            f.writeframes(bytes(2 * len(silence)))
        if tr.words(path):
            raise RuntimeError("words heard in a silent meeting")
    tr._process.kill()
    try:
        tr.transcribe(silence)
    except SpeechStopped:
        pass
    else:
        raise RuntimeError("a dead speech process went unnoticed")
    tr.load()
    if tr.transcribe(silence) != out:
        raise RuntimeError("the reloaded model answers differently")
    return f"on {tr.device}  load={load:.1f}s, longest freeze {freeze:.2f}s  silence->{out!r} in {took:.2f}s"


def main():
    check("config.json", _config)
    check("microphone", _mic)
    check("clipboard", _clipboard)
    check("text cleanup", _text)
    check("usage stats", _stats)
    check("dictation", _dictate)
    check("dictating while loading", _dictate_while_loading)
    check("live words", _live_words)
    check("lock screen", _lock_screen)
    check("meeting video", _crash_video)
    check("meeting minutes", _minutes)
    check("dog", _dog)
    check("monitors", _monitors)
    check("noise", _junk)
    check("paragraphs", _paragraph_breaks)
    check("history search", _search)
    check("editing by voice", _voice_edit)
    check("speech model", _model)

    print()
    if failures:
        print("FAILED:", ", ".join(failures))
        sys.exit(1)
    print("All checks passed.")


if __name__ == "__main__":  # the speech process imports this file too
    main()
