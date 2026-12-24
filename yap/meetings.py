"""Record a meeting to local files: microphone and computer audio as WAV, the screen as MP4."""

import ctypes
import json
import os
import queue
import shutil
import threading
import time
import wave
from datetime import datetime
from fractions import Fraction

import numpy as np
import soundcard as sc
from ctypes import wintypes

from PIL import ImageDraw, ImageGrab

from . import config
from .audio import open_input
from .overlay import ScreenBorder

RATE = 16000
SCREEN_FPS = 5
SCREEN_MAX_WIDTH = 1920
MEETINGS_DIR = os.path.join(config.DATA_DIR, "meetings")


def _pcm(data):
    return (np.clip(data, -1, 1) * 32767).astype("<i2").tobytes()


def monitors():
    """Each monitor as physical (left, top, right, bottom), primary first."""
    u = ctypes.windll.user32
    u.SetThreadDpiAwarenessContext.restype = ctypes.c_void_p
    old = u.SetThreadDpiAwarenessContext(ctypes.c_void_p(-4))
    rects = []
    proc = ctypes.WINFUNCTYPE(ctypes.c_int, ctypes.c_void_p, ctypes.c_void_p,
                              ctypes.POINTER(wintypes.RECT), ctypes.c_void_p)
    cb = proc(lambda _m, _dc, r, _d: rects.append((r[0].left, r[0].top, r[0].right, r[0].bottom)) or 1)
    try:
        u.EnumDisplayMonitors(None, None, cb, 0)
    finally:
        if old:
            u.SetThreadDpiAwarenessContext(ctypes.c_void_p(old))
    return sorted(rects, key=lambda r: (r[:2] != (0, 0), r[0], r[1]))


def _draw_cursor(img, left, top):
    """GDI screen grabs leave the pointer out; ring where it is so viewers can follow it."""
    pt = wintypes.POINT()
    if not ctypes.windll.user32.GetCursorPos(ctypes.byref(pt)):
        return
    x, y = pt.x - left, pt.y - top
    if not (0 <= x < img.width and 0 <= y < img.height):
        return
    d = ImageDraw.Draw(img)
    for radius, color, width in ((16, "black", 6), (14, "#ffd60a", 3)):
        d.ellipse((x - radius, y - radius, x + radius, y + radius), outline=color, width=width)
    d.ellipse((x - 3, y - 3, x + 3, y + 3), fill="#ffd60a", outline="black")


def _writer(path):
    f = wave.open(path, "wb")
    f.setnchannels(1)
    f.setsampwidth(2)
    f.setframerate(RATE)
    return f


class MeetingCapture:
    def __init__(self, title, computer_audio=True, microphone="", log=None, screen=True, monitor=None,
                 on_warning=None):
        os.makedirs(MEETINGS_DIR, exist_ok=True)
        self.created = datetime.now()
        self.id = self.created.strftime("%Y%m%d-%H%M%S-%f")
        self.folder = os.path.join(MEETINGS_DIR, self.id)
        os.makedirs(self.folder)
        self.title = title.strip() or self.created.strftime("Meeting %d %b %Y, %I:%M %p")
        self.computer_audio = computer_audio
        self.screen = screen
        self.monitor = monitor  # physical (left, top, right, bottom); None = primary
        self._border = None
        self.microphone = microphone
        self.log = log
        self.mic_path = os.path.join(self.folder, "microphone.wav")
        self.system_path = os.path.join(self.folder, "computer.wav")
        self.screen_path = os.path.join(self.folder, "screen.mp4")
        self._screen_error = None
        self._mic_queue = queue.Queue()
        self._stop = threading.Event()
        self._loop_ready = threading.Event()
        self._loop_error = None
        self._loop_down = False
        self._loop_drops = 0
        self.on_warning = on_warning  # called from capture threads while recording
        self._mic_stream = None
        self._threads = []
        self.started = None
        self._loop_started = None

    def start(self):
        try:
            self._start()
        except Exception:
            # Nothing was recorded; don't leave an empty folder that never shows up in the list.
            self._stop.set()
            if self._border:
                self._border.close()
            if self._mic_stream:
                self._mic_stream.close()
                self._mic_stream = None
            for t in self._threads:
                t.join(timeout=4)
            shutil.rmtree(self.folder, ignore_errors=True)
            raise

    def _start(self):
        if self.computer_audio:
            t = threading.Thread(target=self._record_loopback, daemon=True)
            t.start()
            self._threads.append(t)
            if not self._loop_ready.wait(5):
                raise RuntimeError("Computer audio capture did not start.")
            if self._loop_error:
                raise RuntimeError(f"Computer audio capture failed: {self._loop_error}")

        def mic_callback(indata, _frames, _time_info, _status):
            self._mic_queue.put(indata[:, 0].copy())

        self._mic_stream = open_input(self.microphone, mic_callback, self.log)
        self.started = time.monotonic()
        for target in (self._write_mic, *([self._record_screen] if self.screen else [])):
            t = threading.Thread(target=target, daemon=True)
            t.start()
            self._threads.append(t)
        if self.screen:
            self._border = ScreenBorder(self.monitor)
        self._write_meta("recording")

    def _write_mic(self):
        with _writer(self.mic_path) as out:
            while not self._stop.is_set() or not self._mic_queue.empty():
                try:
                    out.writeframes(_pcm(self._mic_queue.get(timeout=0.2)))
                except queue.Empty:
                    pass

    def _record_screen(self):
        # shortcut: 5 fps; raise SCREEN_FPS if slides move faster.
        import av

        try:
            # Physical pixels, so the grab box and cursor position match on scaled displays.
            ctypes.windll.user32.SetThreadDpiAwarenessContext(ctypes.c_void_p(-4))
        except (AttributeError, OSError):
            pass
        try:
            box = self.monitor or monitors()[0]
            # Written in playable pieces, so a crash or power cut loses seconds rather than the whole video.
            container = av.open(self.screen_path, "w",
                                options={"movflags": "hybrid_fragmented", "flush_packets": "1"})
            try:
                stream = None
                origin = time.monotonic()
                last = -1
                while not self._stop.is_set():
                    pts = int((time.monotonic() - origin) * SCREEN_FPS)
                    if pts <= last:
                        time.sleep(0.02)
                        continue
                    img = ImageGrab.grab(bbox=box, all_screens=True).convert("RGB")
                    _draw_cursor(img, box[0], box[1])
                    if stream is None:
                        w = min(img.width, SCREEN_MAX_WIDTH) // 2 * 2
                        h = round(img.height * w / img.width) // 2 * 2
                        stream = container.add_stream("libx264", rate=SCREEN_FPS)
                        stream.width, stream.height, stream.pix_fmt = w, h, "yuv420p"
                        stream.codec_context.time_base = Fraction(1, SCREEN_FPS)
                        stream.options = {"crf": "30", "preset": "veryfast", "g": "25"}  # a piece every 5 s
                    if img.size != (stream.width, stream.height):
                        img = img.resize((stream.width, stream.height))
                    frame = av.VideoFrame.from_image(img)
                    frame.pts = last = pts
                    frame.time_base = Fraction(1, SCREEN_FPS)
                    container.mux(stream.encode(frame))
                if stream is not None:
                    container.mux(stream.encode())
            finally:
                container.close()
        except Exception as exc:
            self._screen_error = str(exc)
            self._warn(f"Screen recording stopped ({exc}). Audio is still recording.")

    def _record_loopback(self):
        import ctypes

        # SoundCard is imported by the app's main thread; each recording thread also
        # needs a COM apartment for WASAPI calls. Keep it alive until capture closes.
        ctypes.windll.ole32.CoInitializeEx(None, 0)
        try:
            with _writer(self.system_path) as out:
                written = 0
                origin = None
                while not self._stop.is_set():
                    try:
                        speaker = sc.default_speaker()
                        if speaker is None:
                            raise RuntimeError("No default computer audio output was found.")
                        device = sc.get_microphone(id=speaker.id, include_loopback=True)
                        with device.recorder(samplerate=RATE, blocksize=2048) as source:
                            if origin is None:
                                origin = self._loop_started = time.monotonic()
                                self._loop_ready.set()
                            elif self._loop_down:
                                self._loop_down = False
                                self._warn("Computer audio reconnected. Recording continues.")
                            while not self._stop.is_set():
                                block = source.record(numframes=2048)
                                if block is not None and len(block):
                                    mono = np.asarray(block, dtype=np.float32).mean(axis=1)
                                    out.writeframes(_pcm(mono))
                                    written += len(mono)
                                else:
                                    time.sleep(0.03)
                                # WASAPI can return no frames during silence. Preserve timing.
                                elapsed = int((time.monotonic() - origin) * RATE)
                                if elapsed - written > RATE // 4:
                                    pad = elapsed - written - RATE // 8
                                    out.writeframes(b"\0\0" * pad)
                                    written += pad
                    except Exception as exc:
                        if origin is None:
                            raise
                        # SoundCard raises on harmless S_FALSE ("Error 0x100000001") and on device
                        # changes; reopen the default output instead of losing the rest of the meeting.
                        self._loop_error = str(exc)
                        if not self._loop_down:
                            self._loop_down = True
                            self._loop_drops += 1
                            self._warn(f"Computer audio dropped ({exc}). Reconnecting...")
                        self._stop.wait(1)
        except Exception as exc:
            self._loop_error = str(exc)
            self._loop_ready.set()
        finally:
            ctypes.windll.ole32.CoUninitialize()

    def stop(self):
        if self._border:
            self._border.close()
        if self._mic_stream:
            self._mic_stream.stop()
            self._mic_stream.close()
            self._mic_stream = None
        self._stop.set()
        for t in self._threads:
            t.join(timeout=4)
        duration = time.monotonic() - self.started if self.started else 0
        offset = (self._loop_started - self.started) if self._loop_started and self.started else 0
        if self._loop_drops:
            loop = (f"Computer audio dropped {self._loop_drops} time(s) ({self._loop_error}); "
                    f"gaps are silent{' and it never came back' if self._loop_down else ''}.")
        else:
            loop = f"Computer audio capture stopped: {self._loop_error}." if self._loop_error else ""
        warning = " ".join(m for m in (
            loop,
            f"Screen recording stopped: {self._screen_error}." if self._screen_error else "") if m) or None
        self._write_meta("saved", duration=duration, computer_offset=round(offset, 3),
                         capture_warning=warning)
        return self.folder

    def _warn(self, message):
        if self.log:
            self.log(f"Meeting: {message}")
        if self.on_warning:
            try:
                self.on_warning(message)
            except Exception:  # noqa: BLE001 - an alert failing must not stop the recording
                pass

    def _write_meta(self, status, **extra):
        path = os.path.join(self.folder, "meeting.json")
        data = {"id": self.id, "title": self.title, "created": self.created.isoformat(timespec="seconds"),
                "status": status, "computer_audio": self.computer_audio, "screen": self.screen, **extra}
        with open(path, "w", encoding="utf-8") as f:
            json.dump(data, f, indent=2)


def list_meetings():
    if not os.path.isdir(MEETINGS_DIR):
        return []
    items = []
    for name in sorted(os.listdir(MEETINGS_DIR), reverse=True):
        path = os.path.join(MEETINGS_DIR, name, "meeting.json")
        try:
            with open(path, encoding="utf-8") as f:
                item = json.load(f)
            item["folder"] = os.path.dirname(path)
            items.append(item)
        except (OSError, ValueError, TypeError):  # TypeError: meeting.json isn't an object
            pass
    return items


def load_meeting(folder):
    with open(os.path.join(folder, "meeting.json"), encoding="utf-8") as f:
        return json.load(f)


def set_group(folder, group):
    """File a meeting under a user folder such as "ICA"; blank takes it out of any folder."""
    data = load_meeting(folder)
    data["group"] = group.strip()
    with open(os.path.join(folder, "meeting.json"), "w", encoding="utf-8") as f:
        json.dump(data, f, indent=2)


def _folders_path():
    return os.path.join(MEETINGS_DIR, "folders.json")


def list_folders(meetings=None):
    """Folder names, including empty ones the user made and any a meeting is filed under."""
    try:
        with open(_folders_path(), encoding="utf-8") as f:
            names = set(json.load(f))
    except (OSError, ValueError, TypeError):
        names = set()
    names |= {m.get("group") for m in (list_meetings() if meetings is None else meetings) if m.get("group")}
    return sorted(names, key=str.lower)


def _save_folders(names):
    os.makedirs(MEETINGS_DIR, exist_ok=True)
    with open(_folders_path(), "w", encoding="utf-8") as f:
        json.dump(sorted(names, key=str.lower), f, indent=2)


def add_folder(name):
    _save_folders(set(list_folders()) | {name.strip()})


def remove_folder(name):
    """Drop a folder; its meetings move back to the top level, not deleted."""
    meetings = list_meetings()
    for m in meetings:
        if m.get("group") == name:
            set_group(m["folder"], "")
    _save_folders(set(list_folders(meetings)) - {name})


def delete_meeting(folder):
    # Only ever remove a folder this module created under MEETINGS_DIR.
    if os.path.dirname(os.path.abspath(folder)) != os.path.abspath(MEETINGS_DIR):
        raise ValueError(f"Not a meeting folder: {folder}")
    shutil.rmtree(folder)
