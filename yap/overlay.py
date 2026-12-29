import ctypes
import gc
import math
import queue
import threading
import time
import tkinter as tk
from ctypes import wintypes
from types import SimpleNamespace

from PIL import Image, ImageTk

from .branding import RESOURCE_ROOT

BASE_W, BASE_H = 300, 64  # logical pixels; scaled by the display DPI at runtime
LIVE_W, LIVE_H = 460, 64  # room above the pill for two lines of live words
BG = "#101015"
KEY = "#010101"  # transparent colour, so the pill can be rounded

# Per state: (glow colours, bright colours) for the three layered waves, plus the label colour.
PALETTES = {
    "listening": (("#0b4f5c", "#5a1250", "#33206b"), ("#00e5ff", "#ff2fd6", "#8b5cf6")),
    "working": (("#5c3f08", "#5c2a00", "#5c4d05"), ("#ffb020", "#ff6a00", "#ffd60a")),
    "done": (("#0d4a22", "#0a3a1c", "#0d4a22"), ("#30d158", "#7dffa0", "#30d158")),
    "info": (("#2a2a30", "#222228", "#2a2a30"), ("#8e8e93", "#a5a5ab", "#8e8e93")),
}
# (cycles across the pill, phase speed rad/s, amplitude scale) for each of the three waves
WAVES = ((1.6, 5.2, 1.00), (2.3, -3.6, 0.72), (3.1, 7.4, 0.48))
STYLES = ("dog", "bars", "wave", "orb", "dots")
BAR_COUNT = 27
DOT_COUNT = 7
# "Soft bars": a two-tone gradient per state (dim -> bright), blended per bar by how tall it is,
# instead of the wave/dot styles' fixed per-item colour cycling.
SOFT_BARS = {
    "listening": ("#3a2f70", "#c2b3ff"),
    "working": ("#5c4106", "#ffd580"),
    "done": ("#0d4a22", "#8affc0"),
    "info": ("#38383f", "#c7c7cf"),
}
# The dog's animations in assets/dog.png, in sheet order: (frames, seconds per loop). dog.html draws the sheet.
DOG_ANIMS = {"run": (16, 1.0), "chase": (24, 1.2), "pant": (32, 2.0), "done": (24, 1.5), "puzzled": (32, 3.2),
             "nap": (40, 4.0)}
DOG_CELL, DOG_X, DOG_COLS = (110, 64), 40, 16  # logical cell size, where the dog stands in it, cells per row
DOG_STRIDE = 44  # logical pixels covered by one loop of "run", so the paws don't slide
NAP_AFTER = 8  # seconds of quiet before it lies down


def dog_frames(scale):
    """{animation: [image, ...]} at this display scale."""
    size = tuple(round(side * scale) for side in DOG_CELL)
    with Image.open(RESOURCE_ROOT / "assets" / "dog.png") as sheet:
        sheet.load()
        w = sheet.width // DOG_COLS
        h = w * DOG_CELL[1] // DOG_CELL[0]
        cells = [(x, y, x + w, y + h) for y in range(0, sheet.height, h) for x in range(0, sheet.width, w)]
        frames, start = {}, 0
        for name, (count, _seconds) in DOG_ANIMS.items():
            # Crop first: resizing straight from the sheet reworks all of it for every frame.
            frames[name] = [sheet.crop(box).resize(size, Image.Resampling.LANCZOS) for box in cells[start:start + count]]
            start += count
        return frames


def _lerp_hex(c1, c2, t):
    t = max(0.0, min(1.0, t))
    a = tuple(int(c1[i:i + 2], 16) for i in (1, 3, 5))
    b = tuple(int(c2[i:i + 2], 16) for i in (1, 3, 5))
    return "#" + "".join(f"{round(a[i] + (b[i] - a[i]) * t):02x}" for i in range(3))

GWL_EXSTYLE, WS_EX_NOACTIVATE, WS_EX_TOOLWINDOW = -20, 0x08000000, 0x00000080
FPS_MS = 25


def active_monitor():
    """(left, top, right, bottom, display scale) of the monitor showing the window in use, in physical pixels."""
    class Info(ctypes.Structure):
        _fields_ = [("size", wintypes.DWORD), ("monitor", wintypes.RECT), ("work", wintypes.RECT),
                    ("flags", wintypes.DWORD)]

    u = ctypes.WinDLL("user32")  # our own copy, so these types don't affect other modules
    u.GetForegroundWindow.restype = u.MonitorFromWindow.restype = wintypes.HANDLE
    u.MonitorFromWindow.argtypes = (wintypes.HANDLE, wintypes.DWORD)
    u.GetMonitorInfoW.argtypes = (wintypes.HANDLE, ctypes.POINTER(Info))
    u.SetThreadDpiAwarenessContext.restype = ctypes.c_void_p
    old = u.SetThreadDpiAwarenessContext(ctypes.c_void_p(-4))
    try:
        monitor = wintypes.HANDLE(u.MonitorFromWindow(u.GetForegroundWindow(), 2))  # MONITOR_DEFAULTTONEAREST
        info = Info(size=ctypes.sizeof(Info))
        u.GetMonitorInfoW(monitor, ctypes.byref(info))
        dpi = wintypes.UINT(96)
        ctypes.WinDLL("shcore").GetDpiForMonitor(monitor, 0, ctypes.byref(dpi), ctypes.byref(wintypes.UINT()))
    finally:
        if old:
            u.SetThreadDpiAwarenessContext(ctypes.c_void_p(old))
    m = info.monitor
    return m.left, m.top, m.right, m.bottom, max(1.0, dpi.value / 96)


class Overlay:
    """Always-on-top wave pill that never takes focus, so the target app keeps the caret."""

    def __init__(self, style="dog"):
        self._q = queue.Queue()
        self._level = 0.0
        self.style = style if style in STYLES else "dog"
        threading.Thread(target=self._run, daemon=True).start()

    def show(self, kind, text):
        self._q.put(("show", kind, text))

    def hide(self):
        self._q.put(("hide", None, None))

    def set_style(self, style):
        self._q.put(("style", style if style in STYLES else "dog", None))

    def live(self, text):
        """Words heard so far, shown above the pill while listening."""
        self._q.put(("live", text, None))

    def level(self, v):
        self._level = v

    def _run(self):
        # Per-monitor DPI awareness for this thread only (it must not change the tray icon's
        # window). Without it, Windows bitmap-scales the pill and the thin waves go blurry.
        try:
            ctypes.windll.user32.SetThreadDpiAwarenessContext(ctypes.c_void_p(-4))
        except (AttributeError, OSError):
            pass
        root = tk.Tk()
        root.withdraw()
        pills = {}  # one window per display scale, made the first time a monitor needs it
        pill = None

        def tick():
            nonlocal pill
            try:
                while True:
                    cmd, kind, text = self._q.get_nowait()
                    if cmd == "style":
                        self.style = kind
                    elif cmd == "show" and (pill is None or kind == "listening" or not pill.showing()):
                        *rect, scale = active_monitor()
                        if scale not in pills:
                            pills[scale] = self._pill(root, scale)
                        if pill and pill is not pills[scale]:
                            pill.run("hide")
                        pill = pills[scale]
                        pill.place(*rect)
                    if pill:
                        pill.run(cmd, kind, text)
            except queue.Empty:
                pass
            if pill and pill.showing():
                pill.draw(time.time())
            root.after(FPS_MS, tick)

        tick()
        root.mainloop()

    def _pill(self, root, S):
        """The pill's window at display scale `S` (1.5 on a 150% display), hidden until it is shown."""
        def font(family, points):
            return family, -round(points * S * 96 / 72)  # negative = pixels, so it suits this monitor's scale

        W, H = int(BASE_W * S), int(BASE_H * S)
        LW, LH = int(LIVE_W * S), int(LIVE_H * S)
        window = tk.Toplevel(root, bg=KEY)
        window.withdraw()
        window.overrideredirect(True)
        window.attributes("-topmost", True, "-alpha", 0.96, "-transparentcolor", KEY)
        words_cv = tk.Canvas(window, width=LW, height=LH, bg=KEY, highlightthickness=0)
        words_cv.pack()
        cv = tk.Canvas(window, width=W, height=H, bg=KEY, highlightthickness=0)
        cv.pack()
        r = H // 2
        cv.create_oval(0, 0, H, H, fill=BG, outline="")
        cv.create_oval(W - H, 0, W, H, fill=BG, outline="")
        cv.create_rectangle(r, 0, W - r, H, fill=BG, outline="")
        label = cv.create_text(int(28 * S), r, text="", fill="white", anchor="w", font=font("Segoe UI Semibold", 11))
        caption = cv.create_text(W // 2, H - int(8 * S), text="", fill="#8e8e93", font=font("Segoe UI", 7))

        st = {"kind": None, "text": "", "amp": 0.0, "t0": time.time(), "last": time.time(), "live_w": 0}
        # The dog: position, strides run, seconds of quiet, distance since the last paw print, and its prints.
        pup = {"x": 0.0, "strides": 0.0, "quiet": 0.0, "dist": 0.0, "foot": 0, "prints": [], "n": 0}
        sprites = {}
        # Only the selected visual exists; its coordinates are rewritten every frame.
        vis = {"glows": [], "lines": [], "bars": [], "orbs": [], "dots": [], "dog": []}
        styled, built = False, None

        def build():
            cv.delete("visual")
            for items in vis.values():
                items.clear()
            pup["prints"].clear()
            tag = ("visual",)
            if self.style == "wave":
                vis["glows"] = [cv.create_line(0, r, 1, r, width=max(2, round(7 * S)), smooth=True,
                                               capstyle="round", tags=tag) for _ in WAVES]
                vis["lines"] = [cv.create_line(0, r, 1, r, width=max(1, round(2 * S)), smooth=True,
                                               capstyle="round", tags=tag) for _ in WAVES]
            elif self.style == "bars":
                vis["bars"] = [cv.create_line(0, r, 0, r, width=max(2, round(3 * S)), capstyle="round", tags=tag)
                               for _ in range(BAR_COUNT)]
            elif self.style == "orb":
                vis["orbs"] = [cv.create_oval(0, 0, 1, 1, tags=tag) for _ in range(3)]
            elif self.style == "dots":
                vis["dots"] = [cv.create_oval(0, 0, 1, 1, outline="", tags=tag) for _ in range(DOT_COUNT)]
            else:
                if not sprites:
                    sprites.update({name: [ImageTk.PhotoImage(frame, master=window) for frame in frames]
                                    for name, frames in dog_frames(S).items()})
                vis["dog"] = [cv.create_image(0, 0, anchor="nw", tags=tag)]
                # Tk can't clip, so the dog runs off the rounded ends under two see-through masks.
                for cx, a0, a1, step, edge in ((r, 90, 271, 6, 0), (W - r, 90, -91, -6, W)):
                    arc = [(cx + r * math.cos(math.radians(a)), r - r * math.sin(math.radians(a)))
                           for a in range(a0, a1, step)]
                    pts = [(edge, 0)] + arc + [(edge, H)]
                    cv.create_polygon(*[c for p in pts for c in p], fill=KEY, outline="", tags=("visual", "mask"))
            cv.tag_raise(label)
            cv.tag_raise(caption)

        def style_noactivate():
            # GA_ROOT walks to the real top-level; GetParent can hand back the desktop
            # for a popup window, and styling that would be a bad idea.
            u = ctypes.windll.user32
            hwnd = u.GetAncestor(window.winfo_id(), 2) or window.winfo_id()
            ex = u.GetWindowLongW(hwnd, GWL_EXSTYLE)
            u.SetWindowLongW(hwnd, GWL_EXSTYLE, ex | WS_EX_NOACTIVATE | WS_EX_TOOLWINDOW)

        def show_live(text):
            """Draw the end of `text` in a rounded box: as many words as fit on two lines."""
            pad, bottom = int(14 * S), LH - int(8 * S)
            words_cv.delete("all")
            item = words_cv.create_text(LW // 2, bottom - int(8 * S), text=text, fill="#e8e8ee", anchor="s",
                                        width=LW - 2 * pad, font=font("Segoe UI", 11))
            words = text.split()
            while len(words) > 1 and words_cv.bbox(item)[1] < int(6 * S):
                words = words[1:]
                words_cv.itemconfig(item, text="…" + " ".join(words))
            x0, y0, x1, _ = words_cv.bbox(item)
            # A box that only ever grows doesn't jitter as the words change.
            st["live_w"] = half = max(st["live_w"], (x1 - x0) // 2 + pad)
            left, right, top, c = LW // 2 - half, LW // 2 + half, y0 - int(6 * S), int(14 * S)
            words_cv.create_polygon(left, top, left + c, top, right - c, top, right, top, right, top + c,
                                    right, bottom - c, right, bottom, right - c, bottom, left + c, bottom,
                                    left, bottom, left, bottom - c, left, top + c, smooth=True, fill=BG, outline="")
            words_cv.tag_raise(item)

        def clear_live():
            words_cv.delete("all")
            st["live_w"] = 0

        def apply(kind, text):
            clear_live()
            if kind != st["kind"]:
                cv.delete("paw")
                pup.update(x=45 * S, strides=0.0, quiet=0.0, dist=0.0, prints=[])
            st["kind"], st["text"] = kind, text
            glow_c, main_c = PALETTES.get(kind, PALETTES["info"])
            for i in range(len(vis["glows"])):
                cv.itemconfig(vis["glows"][i], fill=glow_c[i])
                cv.itemconfig(vis["lines"][i], fill=main_c[i])
            for i, bar in enumerate(vis["bars"]):
                cv.itemconfig(bar, fill=main_c[i % len(main_c)])
            orbs = vis["orbs"]
            if orbs:
                cv.itemconfig(orbs[0], fill="", outline=glow_c[0], width=max(2, round(6 * S)))
                cv.itemconfig(orbs[1], fill="", outline=main_c[1], width=max(1, round(2 * S)))
                cv.itemconfig(orbs[2], fill=main_c[0], outline=main_c[2], width=max(1, round(2 * S)))
            for i, dot in enumerate(vis["dots"]):
                cv.itemconfig(dot, fill=main_c[i % len(main_c)])
            if kind == "listening":
                cv.itemconfig(label, text="")
                cv.itemconfig(caption, text=next((c for c in ("hands-free", "edit") if c in text), ""))
            else:
                cv.itemconfig(label, text=text, fill=main_c[0])
                cv.itemconfig(caption, text="")

        def dog(x, name, turns):
            """Show `name` at `x`, `turns` loops in."""
            frames = sprites[name]
            cv.itemconfig(vis["dog"][0], image=frames[int(turns * len(frames)) % len(frames)])
            cv.coords(vis["dog"][0], round(x - DOG_X * S), 0)

        def paw(x, y, color, tag):
            pad = (1.8 * S, 1.5 * S)
            cv.create_oval(x - pad[0], y - pad[1], x + pad[0], y + pad[1], fill=color, outline="", tags=("visual", "paw", tag))
            for dx, dy in ((2.4, -1.8), (3.2, 0.0), (2.4, 1.8)):
                cx, cy, tr = x + dx * S, y + dy * S, 0.9 * S
                cv.create_oval(cx - tr, cy - tr, cx + tr, cy + tr, fill=color, outline="", tags=("visual", "paw", tag))

        def draw_dog(kind, amp, t, dt):
            accent = SOFT_BARS.get(kind, SOFT_BARS["info"])[1]
            alive = []
            for p in pup["prints"]:
                p["life"] -= dt / 1.3
                if p["life"] <= 0:
                    cv.delete(p["tag"])
                else:
                    cv.itemconfig(p["tag"], fill=_lerp_hex(BG, accent, 0.7 * p["life"]))
                    alive.append(p)
            pup["prints"] = alive

            if kind == "listening":
                # Runs while you talk (faster when louder) and pants when you pause, then naps if it stays quiet,
                # though it always finishes trotting back into view first.
                pup["quiet"] = 0.0 if amp > 0.18 else pup["quiet"] + dt
                if amp > 0.18 or not 40 * S <= pup["x"] <= W - 50 * S:
                    speed = (25 + max(amp, 0.2) * 150) * S
                    pup["x"] += speed * dt
                    pup["dist"] += speed * dt
                    pup["strides"] += speed * dt / (DOG_STRIDE * S)
                    if pup["dist"] > 15 * S:
                        pup["dist"] = 0.0
                        pup["foot"] ^= 1
                        pup["n"] += 1
                        tag = f"paw{pup['n']}"
                        paw(pup["x"] - 14 * S, (58 if pup["foot"] else 61) * S, _lerp_hex(BG, accent, 0.7), tag)
                        pup["prints"].append({"tag": tag, "life": 1.0})
                    if pup["x"] > W + 45 * S:
                        pup["x"] = -40 * S
                    dog(pup["x"], "run", pup["strides"])
                else:
                    name = "nap" if pup["quiet"] > NAP_AFTER else "pant"
                    dog(pup["x"], name, t / DOG_ANIMS[name][1])
            else:
                name, x = {"working": ("chase", 0.64), "done": ("done", 0.72)}.get(
                    kind, ("pant" if st["text"].endswith("...") else "puzzled", 0.74))
                dog(W * x, name, t / DOG_ANIMS[name][1])
            cv.tag_raise("mask")

        def draw(now):
            kind = st["kind"]
            t = now - st["t0"]
            dt = min(0.1, now - st["last"])
            st["last"] = now
            # Loudness -> 0..1 with a fast attack and a slow decay, so peaks pop and fall smoothly.
            if kind == "listening":
                target = min(1.0, (self._level * 16) ** 0.6)
                target = max(target, 0.10)  # always a little alive
            elif kind == "working":
                target = 0.30 + 0.12 * math.sin(t * 6)
            else:
                target = 0.10
            rate = 0.55 if target > st["amp"] else 0.10
            st["amp"] += (target - st["amp"]) * rate
            amp = st["amp"]

            if self.style == "dog":
                draw_dog(kind, amp, t, dt)
                return
            # Text states squeeze the waves into the right side; listening uses the whole pill.
            if kind == "listening":
                x0, x1 = r, W - r
            else:
                x0, x1 = int(W * 0.58), W - r
            span = x1 - x0
            half = H / 2 - 9 * S
            if self.style == "wave":
                for i, (cycles, speed, scale) in enumerate(WAVES):
                    pts = []
                    for k in range(0, span + 1, max(3, int(5 * S))):
                        u = k / span
                        env = math.sin(math.pi * u) ** 1.4  # pinch to zero at both ends
                        y = r + half * amp * scale * env * math.sin(2 * math.pi * cycles * u + t * speed)
                        pts += (x0 + k, y)
                    cv.coords(vis["glows"][i], *pts)
                    cv.coords(vis["lines"][i], *pts)
            elif self.style == "bars":
                dim_c, bright_c = SOFT_BARS.get(kind, SOFT_BARS["info"])
                gap = span / max(1, BAR_COUNT - 1)
                for i, bar in enumerate(vis["bars"]):
                    u = i / max(1, BAR_COUNT - 1)
                    shape = math.exp(-((u - 0.5) / 0.33) ** 2)  # gaussian envelope, tallest in the middle
                    flutter = math.sin(t * 3.1 + i * 0.9) * math.sin(t * 7.3 + i * 0.41)
                    height = max(2.4 * S, half * amp * shape * (0.35 + 0.65 * max(0.0, flutter)))
                    x = x0 + i * gap
                    cv.coords(bar, x, r - height, x, r + height)
                    cv.itemconfig(bar, fill=_lerp_hex(dim_c, bright_c, shape * amp * 1.3 + 0.15))
            elif self.style == "orb":
                cx = (x0 + x1) / 2
                base = min(half, span * 0.30)
                pulse = 1.0 + 0.10 * math.sin(t * 5.5)
                radii = (base * (0.85 + amp * 0.35) * pulse, base * (0.58 + amp * 0.18), base * (0.22 + amp * 0.16))
                for item, radius in zip(vis["orbs"], radii):
                    cv.coords(item, cx - radius, r - radius, cx + radius, r + radius)
            else:
                gap = span / max(1, DOT_COUNT - 1)
                radius = max(2 * S, 2.8 * S + amp * 1.8 * S)
                for i, dot in enumerate(vis["dots"]):
                    x = x0 + i * gap
                    y = r + half * amp * 0.65 * math.sin(t * 5.5 + i * 0.85)
                    cv.coords(dot, x - radius, y - radius, x + radius, y + radius)

        def place(left, top, right, bottom):
            window.geometry(f"{LW}x{LH + H}+{(left + right - LW) // 2}+{bottom - H - LH - int(70 * S)}")

        def run(cmd, kind=None, text=None):
            nonlocal styled, built
            if cmd == "hide":
                window.withdraw()
                clear_live()
                st["kind"] = None
            elif cmd == "live":
                if st["kind"] == "listening":
                    show_live(kind)
            elif cmd == "show" or st["kind"]:  # a new style redraws what is showing
                if built != self.style:
                    build()
                    built = self.style
                if cmd == "style":
                    kind, text, st["kind"] = st["kind"], st["text"], None
                apply(kind, text)
                window.deiconify()
                if not styled:
                    window.update_idletasks()
                    style_noactivate()
                    styled = True

        return SimpleNamespace(place=place, run=run, draw=draw, showing=lambda: st["kind"] is not None)


WS_EX_LAYERED, WS_EX_TRANSPARENT, WDA_EXCLUDEFROMCAPTURE = 0x00080000, 0x00000020, 0x11


class ScreenBorder:
    """Red frame around the monitor being recorded. Click-through, and kept out of the recording."""

    def __init__(self, rect=None):
        self._done = threading.Event()
        threading.Thread(target=self._run, args=(rect,), daemon=True).start()

    def close(self):
        self._done.set()

    def _run(self, rect):
        try:
            ctypes.windll.user32.SetThreadDpiAwarenessContext(ctypes.c_void_p(-4))
        except (AttributeError, OSError):
            pass
        root = tk.Tk()
        left, top, right, bottom = rect or (0, 0, root.winfo_screenwidth(), root.winfo_screenheight())
        w, h = right - left, bottom - top
        t = max(3, round(4 * root.winfo_fpixels("1i") / 96.0))
        root.overrideredirect(True)
        root.attributes("-topmost", True, "-transparentcolor", KEY)
        root.configure(bg=KEY)
        root.geometry(f"{w}x{h}+{left}+{top}")
        cv = tk.Canvas(root, width=w, height=h, bg=KEY, highlightthickness=0)
        cv.pack()
        cv.create_rectangle(t // 2, t // 2, w - t // 2 - 1, h - t // 2 - 1, outline="#ff3b30", width=t)
        root.update_idletasks()
        u = ctypes.windll.user32
        hwnd = u.GetAncestor(root.winfo_id(), 2) or root.winfo_id()
        ex = u.GetWindowLongW(hwnd, GWL_EXSTYLE)
        u.SetWindowLongW(hwnd, GWL_EXSTYLE,
                         ex | WS_EX_NOACTIVATE | WS_EX_TOOLWINDOW | WS_EX_LAYERED | WS_EX_TRANSPARENT)
        u.SetWindowDisplayAffinity(hwnd, WDA_EXCLUDEFROMCAPTURE)  # Win10 2004+; older shows it in the video

        def poll():
            if self._done.is_set():
                root.destroy()
            else:
                root.after(200, poll)

        poll()
        root.mainloop()
        # poll() keeps root in a reference cycle; free Tcl here, as freeing it from another thread aborts.
        del root, cv, poll
        gc.collect()
