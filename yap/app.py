import os
import queue
import sys
import threading
import time
import winsound

import keyboard
import pyperclip
import pystray
from . import apps, autostart, config, history, inputwatch, llm, minutes, stats, textproc, uia, updater
from .audio import Recorder, SAMPLE_RATE
from .branding import icon as _icon
from .inject import copy_selection, erase, insert
from .overlay import Overlay
from .speech import SpeechProcess, SpeechStopped
from .meetings import MeetingCapture
from .window import Window


MAX_EDIT_CHARS = 6000  # about what the local language model can take in one go
_COPIED = "Copied, press Ctrl+V"
LIVE_SECONDS = 12  # live words re-read this much audio each time: about two lines of speech


def _norm(name):
    name = (name or "").lower()
    for p in ("left ", "right "):
        if name.startswith(p):
            name = name[len(p):]
    return {"win": "windows", "escape": "esc"}.get(name, name)


def _combo(s):
    return {_norm(k.strip()) for k in s.split("+")}


def _since_launch():
    """Seconds since Windows started this process, so start-up times in the log include loading Python itself."""
    import ctypes
    from ctypes import wintypes

    kernel = ctypes.WinDLL("kernel32")
    kernel.GetCurrentProcess.restype = wintypes.HANDLE
    kernel.GetProcessTimes.argtypes = (wintypes.HANDLE,) + (ctypes.POINTER(wintypes.FILETIME),) * 4
    times = [wintypes.FILETIME() for _ in range(4)]  # created, exited, kernel, user
    if not kernel.GetProcessTimes(kernel.GetCurrentProcess(), *map(ctypes.byref, times)):
        return 0.0
    # FILETIME counts 100 ns steps from 1601.
    return time.time() - (((times[0].dwHighDateTime << 32) + times[0].dwLowDateTime) / 1e7 - 11644473600)


def _typing_keys(combo):
    """Keys in a hotkey that inputwatch counts as typing (everything but modifiers)."""
    return len(combo - inputwatch.MODIFIER_NAMES)


class App:
    def __init__(self):
        self.cfg = config.load()
        self.overlay = Overlay(self.cfg["overlay_style"])
        self.recorder = Recorder(on_level=self.overlay.level, log=self.log)
        self.recorder.microphone = self.cfg["microphone"]
        self.tr = SpeechProcess(self.cfg, log=self.log)
        self.hold = _combo(self.cfg["hold_hotkey"])
        self.toggle = _combo(self.cfg["toggle_hotkey"])
        self.edit = _combo(self.cfg["edit_hotkey"])
        self.cancel = _combo(self.cfg["cancel_key"])
        self.down = set()
        self.last_down = 0.0  # when a key last went down
        self.state = "loading"  # loading | idle | recording | busy
        self.mode = None        # hold | toggle
        self.t0 = 0.0
        self.combo_active = False   # is the whole hold hotkey currently down?
        self.combo_t = 0.0
        self.combo_clean = True     # False if another key joined the combo (it's a different shortcut)
        self.swallow_release = False
        self.last_tap = 0.0
        self.enabled = True
        self.jobs = queue.Queue()
        self.state_lock = threading.Lock()  # held while moving in or out of "busy" or "recording"
        self.tray = None
        self.window = None
        self.key_capture_callback = None
        self.hotkey_ids = {}  # setting name -> the registered shortcut
        self.editing = False  # the current recording is an instruction for the selected text
        self.meeting_capture = None
        self.minutes_folder = None  # the meeting being turned into a transcript for Claude
        self.minutes_result = (None, "", True)  # (meeting folder, message, worked) from the last one
        self.model_ready = threading.Event()
        self.model_error = None
        # "Scratch that": what the last dictations inserted, newest last, while nothing has been
        # typed or clicked since and the same window is in front.
        self.undo_stack = []
        self.undo_hwnd = 0
        self.undo_seq = 0
        self.rec_allowance = 0  # hotkey presses inputwatch will have counted for this recording
        self.edit_watch = 0  # bumps per dictation, so only the newest one is watched for hand fixes
        self.update_info = None   # newest release on GitHub, if it's newer than this copy
        self.updating = False
        self.update_notified = None

    def log(self, msg):
        line = f"{time.strftime('%Y-%m-%d %H:%M:%S')} {msg}"
        print(line, flush=True)  # no-op when running windowless under pythonw
        try:
            with open(config.LOG_PATH, "a", encoding="utf-8") as f:
                f.write(line + "\n")
        except OSError:
            pass

    # ---- recording control (called from keyboard hook thread; keep it fast) ----
    def _hotkey_presses(self, via):
        return _typing_keys({"hold": self.hold, "toggle": self.toggle, "edit": self.edit}[via])

    def start_rec(self, mode, via="hold"):
        if self.state not in ("loading", "idle", "busy") or self.model_error or not self.enabled:
            return
        self.rec_allowance = self._hotkey_presses(via)
        self.editing = via == "edit"
        try:
            self.recorder.start()
        except Exception as e:  # noqa: BLE001
            self.overlay.show("info", "No microphone")
            self.log(f"mic error: {e}")
            self._hide_soon(1.5)
            return
        with self.state_lock:
            self.state, self.mode, self.t0 = "recording", mode, time.time()
        self.overlay.show("listening", "Listening (edit)" if self.editing
                          else "Listening..." if mode == "hold" else "Listening (hands-free)")
        self._tray_status()
        self._beep(880)
        if self.cfg["live_words"]:
            threading.Thread(target=self._live_words, args=(self.t0,), daemon=True).start()

    def _live_words(self, started):
        """Show roughly what has been said so far. The finished dictation is still transcribed whole."""
        pause = 0.4
        while True:
            time.sleep(pause)
            if self.state != "recording" or self.t0 != started or not self.cfg["live_words"]:
                return
            if not self.model_ready.is_set():
                continue
            audio, cut = self.recorder.tail(LIVE_SECONDS)
            t = time.monotonic()
            try:
                words = textproc.preview(self.tr.transcribe(audio), self.cfg, cut)
            except Exception as e:  # noqa: BLE001  # the dictation itself reports and recovers from errors
                self.log(f"live words stopped: {type(e).__name__}: {e}")
                return
            if words and self.state == "recording" and self.t0 == started:
                self.overlay.live(words)
            pause = max(0.4, 2 * (time.monotonic() - t))  # leave a slow CPU mostly free

    def stop_rec(self, discard=False, via=None):
        if self.state != "recording":
            return
        if via:
            self.rec_allowance += self._hotkey_presses(via)
        try:
            audio = self.recorder.stop()
        except Exception as e:  # noqa: BLE001  # mic unplugged mid-recording: don't stay stuck "recording"
            self.log(f"mic error: {e}")
            audio, discard = None, True
        self.mode = None
        keep = not discard and len(audio) / SAMPLE_RATE >= self.cfg["min_recording_seconds"]
        with self.state_lock:
            keep = keep and not self.model_error
            loading = not self.model_ready.is_set()
            if keep:
                # Loading can take long enough to switch windows, so remember where this was meant to go.
                self.jobs.put((audio, self.rec_allowance, inputwatch.foreground() if loading else None,
                               self.editing))
            # An earlier dictation can still be in progress when this one is thrown away.
            self.state = ("busy" if self.jobs.unfinished_tasks
                          else "loading" if loading or self.model_error else "idle")
        self._tray_status()
        if self.model_error:
            self.overlay.show("info", "Model failed to load")
            self._hide_soon(1.5)
        elif loading:
            self.overlay.show("working", "Loading model...")
        elif self.state == "busy":
            self.overlay.show("working", "Transcribing...")
        else:
            self.overlay.hide()
        if keep:
            self._beep(660)

    def _hide_soon(self, seconds):
        """Hide the pill after a moment, unless a dictation has started using it."""
        threading.Timer(seconds, lambda: self.state in ("recording", "busy") or self.overlay.hide()).start()

    def _result(self, kind, text):
        """Show how a dictation went, unless the next one is already being recorded."""
        if self.state != "recording":
            self.overlay.show(kind, text)

    def _beep(self, freq):
        if self.cfg["beep"]:
            threading.Thread(target=winsound.Beep, args=(freq, 60), daemon=True).start()

    def _defuse_win(self):
        # A Win press that ends with no other key in between opens the Start menu on
        # release. A bare Shift tap is a no-op everywhere and breaks that sequence.
        if "windows" in self.hold:
            try:
                keyboard.send("shift")
            except Exception:  # noqa: BLE001
                pass

    def _combo_pressed(self, now):
        self.combo_t = now
        self.combo_clean = True
        self.swallow_release = False
        self._defuse_win()
        double = self.cfg["double_tap_hands_free"] and now - self.last_tap <= self.cfg["double_tap_window"]
        if self.state in ("loading", "idle", "busy"):
            if double:
                self.last_tap = 0.0
                self.swallow_release = True
                self.start_rec("toggle")
            else:
                self.start_rec("hold")
        elif self.state == "recording" and self.mode == "toggle" and double:
            self.last_tap = 0.0
            self.swallow_release = True
            self.stop_rec(via="hold")

    def _combo_released(self, now):
        is_tap = self.combo_clean and now - self.combo_t <= self.cfg["tap_max_seconds"]
        if self.state == "recording" and self.mode == "hold":
            # A tap is too short to be dictation: throw the audio away and remember the tap
            # so a second one, straight after, can switch hands-free mode on.
            if is_tap:
                self.stop_rec(discard=True)
                self.last_tap = now
            else:
                self.stop_rec()
        elif is_tap and not self.swallow_release:
            self.last_tap = now  # first tap of a double-tap to stop hands-free mode

    def on_key(self, e):
        if self.key_capture_callback:
            self.key_capture_callback(e)
            return
        k = _norm(e.name)
        now = time.time()
        if e.event_type == "down":
            if now - self.last_down > 1:
                self._drop_stuck_keys()
            self.last_down = now
            if k in self.down:
                return  # auto-repeat
            self.down.add(k)
            if self.combo_active:
                if k not in self.hold:
                    self.combo_clean = False  # part of another shortcut, e.g. Ctrl+Win+Left
            elif self.hold <= self.down:
                self.combo_active = True
                self._combo_pressed(now)
            if self.state == "recording":
                if self.cancel <= self.down:
                    self.stop_rec(discard=True)
                elif self.mode == "hold" and k not in self.hold and now - self.t0 < 0.5:
                    self.stop_rec(discard=True)  # it was a shortcut like Ctrl+Win+Arrow, not dictation
        else:
            self.down.discard(k)
            if self.combo_active and k in self.hold:
                self.combo_active = False
                self._combo_released(now)

    def _drop_stuck_keys(self):
        """Forget modifiers whose release was never seen, e.g. Win after Win+L locked the screen."""
        self.down -= {key for key in self.down & inputwatch.MODIFIER_NAMES if not inputwatch.held(key)}
        if self.combo_active and not self.hold <= self.down:
            self.combo_active = False
            if self.state == "recording" and self.mode == "hold":
                self.stop_rec(discard=True)

    def on_toggle(self):
        if self.state == "recording":
            self.stop_rec(via="toggle")
        elif self.state in ("loading", "idle", "busy"):
            self.start_rec("toggle", via="toggle")

    def on_edit(self):
        """Start or finish saying how to change the selected text."""
        if self.state == "recording":
            self.stop_rec(via="edit")
        elif self.state in ("loading", "idle", "busy"):
            self.start_rec("toggle", via="edit")
            if self.state == "recording":
                threading.Thread(target=llm.warm_up, args=(self.cfg,), daemon=True).start()

    def _add_hotkeys(self):
        for setting, action in (("toggle_hotkey", self.on_toggle), ("edit_hotkey", self.on_edit)):
            if setting not in self.hotkey_ids:
                self.hotkey_ids[setting] = keyboard.add_hotkey(self.cfg[setting], action)

    def _remove_hotkeys(self):
        while self.hotkey_ids:
            keyboard.remove_hotkey(self.hotkey_ids.popitem()[1])

    def begin_key_capture(self, callback):
        """Temporarily route the global keyboard hook to the shortcut recorder."""
        self.key_capture_callback = callback
        self.down.clear()
        self.combo_active = False
        self._remove_hotkeys()

    def end_key_capture(self):
        self.key_capture_callback = None
        self.down.clear()
        self.combo_active = False
        self._add_hotkeys()

    def set_keybind(self, setting, hotkey):
        if setting not in ("hold_hotkey", "toggle_hotkey", "edit_hotkey", "cancel_key"):
            raise ValueError("Unknown shortcut setting")
        if setting in ("toggle_hotkey", "edit_hotkey"):
            keyboard.parse_hotkey(hotkey)  # raises ValueError before a bad name is saved
        config.save_updates(**{setting: hotkey})
        self.cfg[setting] = hotkey
        if setting == "hold_hotkey":
            self.hold = _combo(hotkey)
        elif setting == "cancel_key":
            self.cancel = _combo(hotkey)
        elif setting == "toggle_hotkey":
            self.toggle = _combo(hotkey)
        else:
            self.edit = _combo(hotkey)
        if self.hotkey_ids:  # not while a new shortcut is being recorded; end_key_capture() puts them back
            self._remove_hotkeys()
            self._add_hotkeys()
        self.down.clear()
        self.combo_active = False

    # ---- worker: transcribe -> clean -> insert ----
    def worker(self):
        try:
            self.tr.load()
        except Exception as e:  # noqa: BLE001
            with self.state_lock:
                self.model_error = str(e)
                self.model_ready.set()
                while self.jobs.unfinished_tasks:  # dictated while loading; nothing can transcribe it
                    self.jobs.get()
                    self.jobs.task_done()
                if self.state == "busy":
                    self.state = "loading"
            self.log(f"FATAL: could not load any speech model: {type(e).__name__}: {e}")
            self.overlay.show("info", "Model failed to load")
            self._tray_status("#ff453a", "model failed to load - see data/yap.log")
            if self.window:
                self.window.update(f"Speech model failed to load: {e}")
            return
        with self.state_lock:
            self.model_ready.set()
            if self.state == "loading":
                self.state = "idle"
        self.log(f"Ready to transcribe {_since_launch():.1f}s after launch.")
        if self.state == "busy":  # dictated while the model was loading
            self.overlay.show("working", "Transcribing...")
        else:
            self._result("done", f"Ready ({self.tr.device.upper()})")
            self._hide_soon(1.5)
        self._tray_status()
        if self.window:
            self.window.update(f"Ready — speech model on {self.tr.device.upper()}")
        while True:
            audio, allowance, target, editing = self.jobs.get()
            t = time.time()
            saved = moved = False
            try:
                raw = self.tr.transcribe(audio)
                took = time.time() - t
                while self.state == "recording" and self.mode == "hold":
                    time.sleep(0.02)  # the next dictation's hotkey is down; Ctrl+V would become Ctrl+Win+V
                if editing:
                    ok, message = self._edit_selection(raw, target)
                    moved = message == _COPIED
                    self._result("done" if ok else "info", message)
                    self.log(f"{len(audio) / SAMPLE_RATE:.1f}s edit instruction -> {took:.2f}s: {message}")
                    continue
                undo, raw = textproc.undo_command(raw)
                scratched = undo and self._scratch_last(allowance)
                exe, title = apps.foreground()
                if (not self.cfg["auto_paragraphs"] or self.cfg["insert_method"] == "type"
                        or apps.matches(apps.TERMINALS, exe, title)):
                    raw = raw.replace("\n\n", " ")  # only pauses put these here; "new paragraph" is still a word
                text = textproc.clean(raw, self.cfg)
                text = textproc.polish(text, self.cfg)
                moved = target is not None and inputwatch.foreground() != target
                if not moved:
                    text = self._format_for_app(text)
                if text:
                    if self.cfg["add_trailing_space"]:
                        text += " "
                    try:  # before pasting, so the words survive if that fails
                        history.append(raw, text, self.cfg["history_days"])
                        saved = self.cfg["history_days"] >= 0
                    except OSError as e:
                        self.log(f"history not saved: {e}")
                    if moved:
                        pyperclip.copy(text)
                    else:
                        text = self._fit_cursor(text, allowance)
                        insert(text, self.cfg["insert_method"])
                        self._remember(text, allowance)
                    self.edit_watch += 1
                    if self.cfg["learn_hand_fixes"] and not moved:
                        threading.Thread(target=self._watch_edits, args=(self.edit_watch, text.strip()),
                                         daemon=True).start()
                    try:
                        stats.record(text, len(audio) / SAMPLE_RATE)
                    except OSError as e:
                        self.log(f"stats not saved: {e}")
                    self._result("done", _COPIED if moved else "Done")
                elif undo:
                    self._result("done" if scratched else "info", "Scratched" if scratched else "Nothing to scratch")
                else:
                    self._result("info", "Nothing heard")
                self.log(f"{len(audio) / SAMPLE_RATE:.1f}s audio -> {took:.2f}s: {len(text.split())} words")
            except Exception as e:  # noqa: BLE001
                self.log(f"error: {type(e).__name__}: {e}")
                self._result("info", "Not pasted, see History" if saved else "Error (see data/yap.log)")
                # A dead CUDA context (driver reset, sleep) fails every clip until the model is reloaded.
                if isinstance(e, SpeechStopped) or (self.tr.device == "cuda" and "CUDA failure" in str(e)):
                    self.log("Reloading the speech model")
                    try:
                        self.tr.load()  # retries GPU, falls back to CPU in auto mode
                    except Exception as reload_error:  # noqa: BLE001
                        self.log(f"reload failed: {type(reload_error).__name__}: {reload_error}")
            finally:
                with self.state_lock:
                    self.jobs.task_done()
                    if self.state == "busy" and not self.jobs.unfinished_tasks:
                        self.state = "idle"
                self._tray_status()
                self._hide_soon(2.5 if moved or editing else 0.6)

    def _edit_selection(self, instruction, target):
        """Change the selected text the way the user just asked. Returns (worked, message for the pill)."""
        instruction = textproc.fix_words(" ".join(instruction.split()), self.cfg)
        if not instruction:
            return False, "Nothing heard"
        window, seen = inputwatch.foreground(), inputwatch.seq
        if target is not None and window != target:
            return False, "Window changed"
        if apps.matches(apps.TERMINALS, *apps.foreground()):
            return False, "Can't edit here"
        around = uia.cursor()
        # Some apps don't report a selection, and copying with nothing selected takes the whole line in others.
        text = around[1] if around else copy_selection()
        if not text.strip():
            return False, "Select text first"
        if len(text) > MAX_EDIT_CHARS:
            return False, "Too much text"
        self._result("working", "Editing...")
        try:
            edited = textproc.edit(text, instruction, self.cfg)
        except llm.Unavailable as e:
            return False, str(e)
        if not edited:
            return False, "No change made"
        try:
            history.append(instruction, edited.strip(), self.cfg["history_days"])
        except OSError as e:
            self.log(f"history not saved: {e}")
        while self.state == "recording" and self.mode == "hold":
            time.sleep(0.02)
        if inputwatch.foreground() != window or inputwatch.seq != seen:
            pyperclip.copy(edited)  # the selection may be gone, so don't paste over something else
            return True, _COPIED
        insert(edited, "paste")
        self.undo_stack.clear()  # "scratch that" can't bring the old text back; Ctrl+Z in the app can
        self.edit_watch += 1
        return True, "Edited"

    def _fit_cursor(self, text, allowance):
        """Add a space or drop a capital so the dictation reads on from the text around the cursor."""
        if not self.cfg["fit_cursor"]:
            return text
        around = uia.cursor()
        if around:
            return textproc.fit(text, around[0], around[2])
        # The app won't say what is there, but straight after a dictation the cursor follows that.
        return textproc.fit(text, self.undo_stack[-1] if self._undo_ready(allowance) else None)

    def _format_for_app(self, text):
        """Shape the text for the app it's going into: emails get greeting and sign-off lines."""
        if not text or not self.cfg["email_formatting"]:
            return text
        exe, title = apps.foreground()
        if apps.matches(self.cfg["email_apps"], exe, title):
            self.log(f"Email formatting for {exe or title!r}")
            return textproc.format_email(text)
        return text

    def _undo_ready(self, allowance):
        """True if the caret is still right after the last dictation: same window, nothing typed or clicked."""
        return (bool(self.undo_stack) and inputwatch.foreground() == self.undo_hwnd
                and inputwatch.seq - self.undo_seq <= allowance)

    def _remember(self, text, allowance):
        if not self._undo_ready(allowance):
            self.undo_stack.clear()  # the caret moved; earlier dictations are no longer next to it
        self.undo_stack = self.undo_stack[-19:] + [text]
        self.undo_hwnd, self.undo_seq = inputwatch.foreground(), inputwatch.seq

    def _scratch_last(self, allowance):
        """Delete the previous dictation, if it's safe to. Returns whether anything was removed."""
        if not self._undo_ready(allowance):
            self.undo_stack.clear()
            self.log("Scratch that: nothing to remove (typed, clicked or switched windows since)")
            return False
        text = self.undo_stack.pop()
        erase(len(text))
        self.undo_seq = inputwatch.seq
        self.log(f"Scratched {len(text)} characters")
        time.sleep(0.1)  # let the app catch up before anything looks at what is left
        return True

    def _watch_edits(self, watch, dictated):
        """Offer to learn words the user fixes by hand in the field a dictation just went into."""
        hwnd, seen = self.undo_hwnd, self.undo_seq
        for _ in range(3):  # give the app a moment to show the paste
            time.sleep(0.3)
            before = uia.focused_text()
            if before and dictated in before:
                break
        else:
            return  # this field can't be read, or the app changed the text as it went in
        last, quiet = seen, time.monotonic()
        deadline = quiet + 120
        while self.edit_watch == watch and time.monotonic() < deadline and inputwatch.foreground() == hwnd:
            time.sleep(0.5)
            if inputwatch.seq != last:
                last, quiet = inputwatch.seq, time.monotonic()
                continue
            if last == seen or time.monotonic() - quiet < 2:
                continue  # nothing typed yet, or still typing
            seen = last  # check each pause in typing once
            fixed = textproc.edited_dictation(before, uia.focused_text() or "", dictated)
            rules = textproc.learn_corrections(dictated, fixed) if fixed else []
            # Grammar fixes ("their" -> "there") don't interrupt; a name typed over a word ("cloud" -> "Claude") does.
            if self.window and any(rule["suggested"] or (rule["written"][:1].isupper()
                                                         and rule["written"].lower() not in textproc._COMMON)
                                   for rule in rules):
                self.log(f"Hand fix spotted: {len(rules)} change(s)")
                self.window.offer_fixes(rules)
                return

    def set_history_days(self, days):
        """Save the history retention setting and apply it now. Returns how many entries were removed."""
        config.save_updates(history_days=days)
        self.cfg["history_days"] = days
        return history.prune(days)

    def set_microphone(self, name):
        """Use this microphone ("" = Windows default) from the next recording on."""
        config.save_updates(microphone=name)
        self.cfg["microphone"] = name
        self.recorder.microphone = name

    def set_option(self, name, on):
        """Save an on/off setting that the next dictation reads from self.cfg."""
        config.save_updates(**{name: bool(on)})
        self.cfg[name] = bool(on)

    def set_learn_hand_fixes(self, on):
        config.save_updates(learn_hand_fixes=bool(on))
        self.cfg["learn_hand_fixes"] = bool(on)
        if not on:
            self.edit_watch += 1  # stop watching the last dictation now

    def set_overlay_style(self, style):
        """Save the speaking visual and switch the pill to it now, with a short preview when idle."""
        config.save_updates(overlay_style=style)
        self.cfg["overlay_style"] = style
        self.overlay.set_style(style)
        if self.state == "idle":
            self.overlay.show("done", "Preview")
            self._hide_soon(1.5)

    # ---- updates ----
    def _update_loop(self):
        time.sleep(20)  # let the speech model start loading first
        while True:
            if self.cfg["check_for_updates"]:
                self.check_for_updates()
            time.sleep(6 * 3600)

    def check_for_updates(self):
        """Ask GitHub for a newer release. Returns a short result for Settings; blocks, so call it off the UI thread."""
        try:
            info = updater.check()
        except Exception as e:  # noqa: BLE001
            self.log(f"Update check failed: {type(e).__name__}: {e}")
            return "Couldn't reach GitHub to check for updates."
        self.update_info = info
        if self.window:
            self.window.refresh_update()
        if not info:
            return f"You're up to date (v{updater.__version__})."
        self.log(f"Update available: v{info['version']}")
        if self.tray:
            self.tray.update_menu()
            if self.update_notified != info["version"]:
                self.update_notified = info["version"]
                try:
                    self.tray.notify("Open Yap and click Update to install it.", f"Yap v{info['version']} is available")
                except Exception:  # noqa: BLE001
                    pass
        return f"Yap v{info['version']} is available."

    def install_update(self):
        """Download the new version, then quit so the helper can swap the exe and start it again."""
        info = self.update_info
        if not info or self.updating:
            return
        if not updater.can_self_update(info):
            os.startfile(info["page"])  # running from source, or the exe's folder isn't writable
            return
        if (self.meeting_capture or self.minutes_folder
                or self.state in ("recording", "busy", "meeting_starting", "meeting_saving")):
            self.window.update("Finish the current recording or meeting, then update.")
            return
        self.updating = True
        self.window.refresh_update()
        shown = [-1]

        def progress(fraction):
            percent = int(fraction * 100)
            if percent != shown[0]:
                shown[0] = percent
                self.window.update(f"Downloading update... {percent}%")

        def run():
            try:
                new_exe = updater.download(info, progress)
                updater.launch_installer(new_exe)
            except Exception as e:  # noqa: BLE001
                self.log(f"Update failed: {type(e).__name__}: {e}")
                self.updating = False
                self.window.refresh_update()
                self.window.update(f"Update failed: {e}")
                return
            self.log(f"Installing Yap v{info['version']} and restarting")
            self.window.update(f"Restarting into Yap v{info['version']}...")
            self.overlay.show("working", f"Updating to v{info['version']}...")
            time.sleep(1.0)
            self.tray.stop()

        threading.Thread(target=run, daemon=True).start()

    # ---- dictionary ----
    def update_dictionary(self, vocabulary=None, replacements=None):
        """Save vocabulary/replacements; the next dictation uses them (the worker reads self.cfg)."""
        updates = {}
        if vocabulary is not None:
            updates["vocabulary"] = list(vocabulary)
        if replacements is not None:
            updates["replacements"] = dict(replacements)
        config.save_updates(**updates)
        self.cfg.update(updates)

    def learn(self, fixes):
        """Remember (heard, written) corrections as replacements; new names also join the vocabulary."""
        replacements = dict(self.cfg["replacements"])
        vocabulary = list(self.cfg["vocabulary"])
        known = {word.lower() for word in vocabulary}
        for heard, written in fixes:
            replacements[heard.lower()] = written
            if any(c.isupper() for c in written) and "'" not in written and written.lower() not in known:
                vocabulary.append(written)
                known.add(written.lower())
        self.update_dictionary(vocabulary, replacements)
        self.log(f"Learned {len(fixes)} fix(es)")

    # ---- tray ----
    def _tray_status(self, color=None, text=None):
        """Green = ready, grey = paused, red = recording, yellow = loading."""
        if not self.tray:
            return
        if color is None:
            if self.state in ("recording", "meeting"):
                color = "#ff453a"
            elif self.state in ("loading", "busy", "meeting_starting", "meeting_saving"):
                color = "#ffd60a"
            else:
                color = "#30d158" if self.enabled else "#8e8e93"
        if text is None:
            text = "paused" if not self.enabled else {
                "loading": "loading model...", "recording": "listening", "busy": "transcribing",
                "meeting": "recording meeting", "meeting_starting": "starting meeting",
                "meeting_saving": "saving meeting",
            }.get(self.state, "ready")
        self.tray.icon = _icon(color)
        self.tray.title = f"Yap ({self.tr.device or 'starting'}) - {text}"

    def _toggle_enabled(self, *_):
        self.enabled = not self.enabled
        self._tray_status()

    def start_meeting(self, title, computer_audio=True, screen=True, monitor=None):
        if self.state != "idle" or self.meeting_capture:
            if self.window:
                self.window.update("Wait until dictation or the speech model finishes.")
            return
        self.state = "meeting_starting"
        self._tray_status()
        if self.window:
            self.window.update("Starting recording...")

        def begin():
            try:
                capture = MeetingCapture(title, computer_audio, self.cfg["microphone"], self.log, screen,
                                         monitor, self._meeting_warning)
                capture.start()
                self.meeting_capture = capture
                self.state = "meeting"
                self.log(f"Meeting recording started: {capture.folder}")
                self._tray_status()
                self.window.update("Recording in progress")
            except Exception as exc:  # noqa: BLE001
                self.log(f"Meeting recording failed: {type(exc).__name__}: {exc}")
                self.state = "idle"
                self._tray_status()
                self.window.update(f"Could not start recording: {exc}")

        threading.Thread(target=begin, daemon=True).start()

    def _meeting_warning(self, message):
        self.tray.notify(message, "Yap meeting recording")
        if self.window:
            self.window.update(message)

    def stop_meeting(self):
        capture = self.meeting_capture
        if not capture:
            return
        self.meeting_capture = None
        self.state = "meeting_saving"
        self._tray_status()
        if self.window:
            self.window.update("Saving recording...")

        def finish():
            try:
                folder = capture.stop()
                self.log(f"Meeting recording saved: {folder}")
                self.window.update("Recording saved")
            except Exception as exc:  # noqa: BLE001
                self.log(f"Could not stop meeting: {type(exc).__name__}: {exc}")
                self.window.update(f"Recording error: {exc}")
            finally:
                self.state = "idle"
                self._tray_status()

        threading.Thread(target=finish, daemon=False).start()

    def make_minutes(self, folder):
        """Write the meeting's transcript, then open it in Claude with the minutes instructions filled in."""
        if self.minutes_folder:
            return
        if self.model_error or not self.model_ready.is_set():
            self.minutes_result = (folder, "The speech model failed to load." if self.model_error
                                   else "The speech model is still loading. Try again in a few seconds.", False)
            self.window.update("")
            return
        self.minutes_folder = folder
        self.window.update("")

        def run():
            started = time.monotonic()
            try:
                path = minutes.write_transcript(folder, self.tr.words, self.cfg)
                self.log(f"Meeting transcript written in {time.monotonic() - started:.1f}s")
                minutes.open_in_claude(path, self.cfg["minutes_prompt"].strip()
                                       or config.DEFAULTS["minutes_prompt"])
                result = "Opened in Claude. Click Attach there, then press Send.", True
            except minutes.MinutesError as e:
                result = str(e), False
            except SpeechStopped:
                result = "The speech model stopped. Dictate something to restart it, then try again.", False
            except Exception as e:  # noqa: BLE001
                self.log(f"Minutes failed: {type(e).__name__}: {e}")
                result = f"Could not make the minutes: {e}", False
            self.minutes_result = (folder, *result)
            self.minutes_folder = None
            self.window.update("")

        threading.Thread(target=run, daemon=True).start()

    def _toggle_autostart(self, *_):
        autostart.set_enabled(not autostart.enabled())

    def _open(self, path):
        # .json/.jsonl often have no file association; Notepad always works.
        try:
            os.startfile(path)
        except OSError:
            os.system(f'notepad.exe "{path}"')

    def run(self, show_window=True):
        history.scrub_log()  # before anything else writes to the log
        threading.Thread(target=self.worker, daemon=True).start()  # early, as the model takes the longest
        try:
            history.prune(self.cfg["history_days"])
        except (OSError, ValueError) as e:
            self.log(f"Could not prune history: {e}")
        began = _since_launch()
        self.window = Window(self, visible=show_window)
        opened = _since_launch()
        if self.model_error:  # failed before there was a window to say so
            self.window.update(f"Speech model failed to load: {self.model_error}")
        threading.Thread(target=_wait_for_open, args=(self.window,), daemon=True).start()
        threading.Thread(target=self._update_loop, daemon=True).start()
        inputwatch.start()
        keyboard.hook(self.on_key)
        for setting in ("toggle_hotkey", "edit_hotkey"):
            try:
                keyboard.parse_hotkey(self.cfg[setting])
            except ValueError as e:  # misspelled key in config.json
                self.log(f"Bad {setting}, using the default: {e}")
                self.cfg[setting] = config.DEFAULTS[setting]
        self.toggle, self.edit = _combo(self.cfg["toggle_hotkey"]), _combo(self.cfg["edit_hotkey"])
        self._add_hotkeys()
        self.log(f"Start-up: code loaded at {began:.1f}s, window built at {opened:.1f}s, "
                 f"shortcuts working at {_since_launch():.1f}s after launch.")
        if self.state == "loading":  # not if a dictation has started already
            self.overlay.show("info", "Loading model...")
        hint = f"Hold {self.cfg['hold_hotkey']} to dictate"
        menu = pystray.Menu(
            pystray.MenuItem(hint, None, enabled=False),
            pystray.Menu.SEPARATOR,
            pystray.MenuItem(lambda _: f"⬆  Update to v{self.update_info['version']}" if self.update_info else "Update",
                             lambda *_: self.install_update(), visible=lambda _: bool(self.update_info)),
            pystray.MenuItem("🏠  Open Yap", lambda *_: self.window.show(), default=True),
            pystray.MenuItem("🎙  Record a meeting", lambda *_: self.window.show("Meetings")),
            pystray.MenuItem("🕘  Dictation history", lambda *_: self.window.show("History")),
            pystray.Menu.SEPARATOR,
            pystray.MenuItem("Dictation enabled", self._toggle_enabled, checked=lambda _: self.enabled),
            pystray.MenuItem("Start with Windows", self._toggle_autostart, checked=lambda _: autostart.enabled()),
            pystray.Menu.SEPARATOR,
            pystray.MenuItem("🛠  Advanced", pystray.Menu(
                pystray.MenuItem("Edit config.json", lambda *_: self._open(config.CONFIG_PATH)),
                pystray.MenuItem("Open history file", lambda *_: self._open(config.HISTORY_PATH) if os.path.exists(config.HISTORY_PATH) else None),
                pystray.MenuItem("Open log", lambda *_: self._open(config.LOG_PATH) if os.path.exists(config.LOG_PATH) else None),
            )),
            pystray.MenuItem("Quit Yap", lambda icon, _: icon.stop()),
        )
        self.tray = pystray.Icon("Yap", _icon("#ffd60a"), "Yap (loading)", menu)
        self.log(f"Hold {self.cfg['hold_hotkey']} to dictate; double-tap it (or press {self.cfg['toggle_hotkey']}) for hands-free.")
        self.tray.run()  # blocks until Quit
        if self.meeting_capture:
            self.meeting_capture.stop()
        keyboard.unhook_all()


def _already_running():
    """Named mutex: a second copy would double-fire every hotkey and fight over the mic.
    """
    import ctypes
    from ctypes import wintypes

    kernel = ctypes.windll.kernel32
    kernel.CreateMutexW.restype = wintypes.HANDLE
    kernel.CreateMutexW(None, False, "Local\\YapSingleInstance")
    return ctypes.windll.kernel32.GetLastError() == 183  # ERROR_ALREADY_EXISTS


def _open_event():
    import ctypes
    from ctypes import wintypes

    kernel = ctypes.windll.kernel32
    kernel.CreateEventW.restype = wintypes.HANDLE
    return kernel.CreateEventW(None, False, False, "Local\\YapOpenWindow")


def _wait_for_open(window):
    import ctypes

    event = _open_event()
    while True:
        if ctypes.windll.kernel32.WaitForSingleObject(event, 1000) == 0:
            window.app.log("Opening Yap window from shortcut")
            window.show()


def _signal_existing():
    import ctypes
    from ctypes import wintypes

    kernel = ctypes.windll.kernel32
    kernel.OpenEventW.restype = wintypes.HANDLE
    event = kernel.OpenEventW(0x0002, False, "Local\\YapOpenWindow")
    if event:
        kernel.SetEvent(event)
        kernel.CloseHandle(event)


def main():
    # Register before creating any windows so Windows uses Yap's name and dog
    # icon for its taskbar button instead of treating it as generic pythonw.exe.
    from .branding import register_windows_app_id

    register_windows_app_id()
    if _already_running():
        _signal_existing()
        return
    try:
        app = App()
    except config.ConfigError as e:
        # No console under pythonw/the exe, so say it where the user will see it.
        _fatal(f"{e}\n\nFix the file (or delete it to go back to the defaults), then start Yap again.")
        return
    app.run(show_window="--hidden" not in sys.argv)


def _fatal(message):
    import ctypes

    try:
        os.makedirs(config.DATA_DIR, exist_ok=True)
        with open(config.LOG_PATH, "a", encoding="utf-8") as f:
            f.write(f"{time.strftime('%Y-%m-%d %H:%M:%S')} FATAL: {message}\n")
    except OSError:
        pass
    ctypes.windll.user32.MessageBoxW(None, message, "Yap can't start", 0x10)  # MB_ICONERROR
