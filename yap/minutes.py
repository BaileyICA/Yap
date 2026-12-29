"""Turn a recorded meeting into a transcript, and open it in Claude to write the minutes."""
import ctypes
import json
import os
import wave
from datetime import datetime
from urllib.parse import quote, urlencode

import numpy as np

from . import textproc

RATE = 16000
TRANSCRIPT = "transcript-for-claude.md"
INSTRUCTIONS = "instructions-for-claude.md"
TRACKS = (("microphone.wav", "Microphone"), ("computer.wav", "Computer audio"))
PHRASE_GAP_S = 1.0  # a pause this long ends a phrase
MAX_TURN_S = 45     # start a new line, with a new time, at the first sentence that ends after this
MAX_LINK = 2000     # kept short to be safe; Windows 11 opened links of 30,000 characters


class MinutesError(Exception):
    """Minutes can't be made; the message says why, for the user."""


def read_wav(path):
    with wave.open(path, "rb") as f:
        if (f.getframerate(), f.getnchannels(), f.getsampwidth()) != (RATE, 1, 2):
            raise ValueError(f"Unsupported recording format: {path}")
        return np.frombuffer(f.readframes(f.getnframes()), dtype="<i2").astype(np.float32) / 32768


def _fits(line, end):
    """Whether a [start_s, end_s, speaker, text] line can run on to end: a long one stops at a sentence if it can."""
    finished = line[3].rstrip().endswith((".", "!", "?"))
    return end - line[0] < (MAX_TURN_S if finished else 2 * MAX_TURN_S)


def _turns(tracks):
    """[(start_s, speaker, text)] in the order things were said, from [(speaker, offset_s, words)]."""
    phrases = []
    for speaker, offset, words in tracks:
        last = None
        for start, end, text in words:
            if last and start + offset - last[1] < PHRASE_GAP_S and _fits(last, end + offset):
                last[1], last[3] = end + offset, last[3] + text
            else:
                last = [start + offset, end + offset, speaker, text]
                phrases.append(last)
    turns = []
    for start, end, speaker, text in sorted(phrases, key=lambda phrase: phrase[0]):
        if turns and turns[-1][2] == speaker and _fits(turns[-1], end):
            turns[-1][1], turns[-1][3] = end, turns[-1][3].rstrip() + " " + text.lstrip()
        else:
            turns.append([start, end, speaker, text])
    return [(max(0.0, start), speaker, " ".join(text.split())) for start, _end, speaker, text in turns]


def _clock(seconds):
    minutes, seconds = divmod(int(seconds), 60)
    hours, minutes = divmod(minutes, 60)
    return f"{hours}:{minutes:02d}:{seconds:02d}" if hours else f"{minutes:02d}:{seconds:02d}"


def write_transcript(folder, words_in, cfg):
    """Write the meeting's transcript into its folder and return the path.

    words_in(path) gives [(start_s, end_s, text)] for a WAV file.
    """
    with open(os.path.join(folder, "meeting.json"), encoding="utf-8") as f:
        meeting = json.load(f)
    if not os.path.exists(os.path.join(folder, TRACKS[0][0])):
        raise MinutesError("This meeting has no microphone recording.")
    tracks = []
    for name, speaker in TRACKS:
        path = os.path.join(folder, name)
        if os.path.exists(path):
            offset = meeting.get("computer_offset", 0) if name == "computer.wav" else 0
            tracks.append((speaker, offset, words_in(path)))
    turns = _turns(tracks)
    if not turns:
        raise MinutesError("No speech was found in this recording.")

    lines = [f"# {meeting.get('title', 'Meeting')}", ""]
    try:
        lines.append(f"Recorded: {datetime.fromisoformat(meeting['created']):%A %d %B %Y, %I:%M %p}  ")
    except (KeyError, TypeError, ValueError):
        pass
    if meeting.get("duration"):
        lines.append(f"Length: {_clock(meeting['duration'])}  ")
    if {speaker for _start, speaker, _text in turns} == {"Microphone"}:
        lines += ["", "Everything was picked up by one microphone, so different people can share a line."]
    else:
        lines += ["", "- Microphone: whoever recorded the meeting, and anyone in the room with them.",
                  "- Computer audio: the people on the call. Several people can share a line.", "",
                  "If both say the same thing at about the same time, the call was playing through speakers "
                  "and the microphone heard it too. Count it once, as Computer audio."]
    if meeting.get("capture_warning"):
        lines += ["", f"Recording problem: {meeting['capture_warning']}"]
    lines += ["", "## Transcript", ""]
    for start, speaker, text in turns:
        lines += [f"**[{_clock(start)}] {speaker}:** {textproc.fix_words(text, cfg)}", ""]
    return _write(folder, TRANSCRIPT, "\n".join(lines))


def _write(folder, name, text):
    path = os.path.join(folder, name)
    with open(path + ".tmp", "w", encoding="utf-8") as f:
        f.write(text)
    os.replace(path + ".tmp", path)
    return path


def claude_link(transcript, prompt):
    """A link that opens a new Cowork task in Claude's desktop app, filled in but not sent."""
    def link(text, *files):
        return "claude://cowork/new?" + urlencode([("q", text), *(("file", path) for path in files)], quote_via=quote)

    url = link(prompt, transcript)
    if len(url) > MAX_LINK:
        instructions = _write(os.path.dirname(transcript), INSTRUCTIONS, prompt)
        url = link(f"Write the minutes for the attached transcript, following my instructions in {INSTRUCTIONS}.",
                   transcript, instructions)
    return url


def claude_installed():
    """Whether a program is registered to open claude:// links."""
    size = ctypes.c_uint(260)
    name = ctypes.create_unicode_buffer(size.value)
    # ASSOCF_IS_PROTOCOL, ASSOCSTR_FRIENDLYAPPNAME; covers Microsoft Store style installs, unlike the registry.
    return ctypes.windll.shlwapi.AssocQueryStringW(0x1000, 4, "claude", None, name, ctypes.byref(size)) == 0


def open_in_claude(transcript, prompt):
    if not claude_installed():
        raise MinutesError(f"Claude's desktop app isn't installed. The transcript is saved below as {TRANSCRIPT}.")
    os.startfile(claude_link(transcript, prompt))
