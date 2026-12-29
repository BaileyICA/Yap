import bisect
import contextlib
import os
import re
import sys
import glob
import threading
import time

import numpy as np

from . import config


def _add_cuda_dlls():
    """pip-installed nvidia-* wheels keep their DLLs under site-packages/nvidia/*/bin."""
    # PyInstaller extracts bundled CUDA wheels under _MEIPASS; that directory is
    # not guaranteed to appear in sys.path, but Windows must register the DLL
    # directories before ONNX Runtime initializes its CUDA provider.
    roots = list(sys.path)
    bundle_dir = getattr(sys, "_MEIPASS", None)
    if bundle_dir:
        roots.append(bundle_dir)
    for p in dict.fromkeys(roots):
        for d in glob.glob(os.path.join(p, "nvidia", "*", "bin")):
            try:
                os.add_dll_directory(d)
            except OSError:
                pass
            os.environ["PATH"] = d + os.pathsep + os.environ.get("PATH", "")


_add_cuda_dlls()

# Whisper tends to invent these on near-silence.
_HALLUCINATIONS = {
    "thank you.", "thanks for watching.", "thank you for watching.", "you", "bye.", ".",
    "thank you so much.", "please subscribe.",
}

# Parakeet reads a whole clip at once; past this, split on pauses so memory stays flat.
_PARAKEET_MAX_CLIP_S = 90
# Parakeet's encoder emits one step per 80 ms, so a word's last token is at least this long.
_PARAKEET_STEP_S = 0.08
_PARAGRAPH_MIN_WORDS = 15


def _paragraphs(units, pause):
    """Join [(start_s, end_s, text)] into text, with a blank line where a finished sentence is followed by a pause."""
    out, words = [], 0
    left = sum(len(text.split()) for _start, _end, text in units)
    last_end = last_text = None
    for start, end, text in units:
        if out:
            # Stopping to think after a few words isn't a new paragraph.
            new = (start - last_end >= pause and last_text.rstrip("\"'”’)").endswith((".", "!", "?"))
                   and words >= _PARAGRAPH_MIN_WORDS and left >= 4)
            out.append("\n\n" if new else " ")
            words = 0 if new else words
        out.append(text)
        count = len(text.split())
        words, left = words + count, left - count
        last_end, last_text = end, text
    return "".join(out)


def _fit_pauses(words, audio):
    """Move word times to the edges of the pauses in the sound.

    Parakeet stamps the last word before a pause, and its full stop, up to a second late.
    """
    frames = audio[:len(audio) // 320 * 320].reshape(-1, 320)  # 20 ms each
    level = 20 * np.log10(np.sqrt((frames ** 2).mean(axis=1)) + 3e-4)
    low, high = np.percentile(level, [10, 95])
    quiet = np.concatenate([[0], level < low + 0.35 * (high - low), [0]])
    edges = np.flatnonzero(np.diff(quiet)) / 50
    starts, words = [word[0] for word in words], list(words)
    for begin, finish in zip(edges[::2].tolist(), edges[1::2].tolist()):
        after = bisect.bisect(starts, (begin + finish) / 2)
        if finish - begin >= 0.5 and 0 < after < len(words):
            words[after - 1] = (words[after - 1][0], begin, words[after - 1][2])
            words[after] = (finish, *words[after][1:])
    return words


class Transcriber:
    """Speech-to-text with NVIDIA Parakeet (default) or Whisper, GPU first with a CPU fallback."""

    def __init__(self, cfg, log=print):
        self.cfg = cfg
        self.log = log
        self.engine = cfg.get("engine", "parakeet")
        self.device_preference = cfg.get("inference_device", "auto").lower()
        if self.device_preference not in ("auto", "gpu", "cpu"):
            self.device_preference = "auto"
        self.model = None
        self.vad = None
        self.device = None
        self.name = None
        self.beam = 1
        self._lock = threading.Lock()  # live words and finished dictations take turns with the model
        self._vad_lock = threading.Lock()  # dictation and meeting processing can both reach for it
        # Freeing a CUDA session after the GPU context dies aborts the whole process (0xc0000409),
        # so models replaced by a reload are parked here for the life of the process instead.
        self._retired = []

    def load(self):
        started = time.monotonic()
        self._stages = []
        with self._lock:
            if self.device == "cuda":
                self._retired.append((self.model, self.vad))
            self.vad = None  # wraps the old model; rebuilt from the new one on next use
            if self.engine == "whisper":
                self._load_whisper()
            else:
                self._load_parakeet()
        stages = ", ".join(f"{name} {seconds:.1f}s" for name, seconds in self._stages)
        self.log(f"Model ready: {self.name} on {self.device}. Took {time.monotonic() - started:.1f}s"
                 f"{f' ({stages})' if stages else ''}.")

    @contextlib.contextmanager
    def _stage(self, name):
        """Time one part of loading, for the log."""
        started = time.monotonic()
        try:
            yield
        finally:
            self._stages.append((name, time.monotonic() - started))

    def transcribe(self, audio):
        """What was said, with a blank line wherever a longer pause suggests a new paragraph."""
        pause = self.cfg["paragraph_pause"]
        with self._lock:
            if self.engine == "whisper":
                text = _paragraphs([(s.start, s.end, s.text.strip()) for s in self._whisper_segments(audio)], pause)
            else:
                if len(audio) > 16000 * _PARAKEET_MAX_CLIP_S:
                    segments = list(self._parakeet_vad().recognize(audio))
                    text = " ".join(s.text.strip() for s in segments)
                    words = [word for s in segments for word in self._token_words(s, s.start)]
                else:
                    result = self.model.with_timestamps().recognize(audio)
                    text, words = result.text, self._token_words(result)
                parts = text.split()
                if len(parts) == len(words):  # the times can only be trusted if they line up with the text
                    words = _fit_pauses(words, audio)
                    text = _paragraphs([(start, end, part) for (start, end, _), part in zip(words, parts)], pause)
            text = text.strip()
        if not re.search(r"\w", text) or (len(audio) < 16000 * 2 and text.lower() in _HALLUCINATIONS):
            return ""  # a breath or click can come back as "-."
        return text

    def words(self, audio):
        """[(start_s, end_s, text)] per word, each text with its leading space, for meeting transcripts."""
        if self.engine == "whisper":
            return self._whisper_words(audio)
        return self._parakeet_words(audio)

    # ---- Parakeet (onnx-asr + ONNX Runtime) ----
    def _load_parakeet(self):
        with self._stage("runtime"):
            import onnxruntime as ort

        name = self.cfg["parakeet_model"]
        self.name = name.removeprefix("nemo-")
        if self.name.endswith("-v2") and self.cfg["language"] != "en":
            self.log(f"{self.name} only understands English; use nemo-parakeet-tdt-0.6b-v3 or Whisper for other languages.")
        silence = np.zeros(16000, dtype=np.float32)
        if self.device_preference != "cpu" and "CUDAExecutionProvider" in ort.get_available_providers():
            model = None
            try:
                self.log(f"Loading {self.name} on GPU...")
                with self._stage("GPU model"):
                    model = self._parakeet_session(name, ["CUDAExecutionProvider", "CPUExecutionProvider"], None)
                encoder = getattr(model.asr, "_encoder", None)
                if encoder is not None and "CUDAExecutionProvider" not in encoder.get_providers():
                    raise RuntimeError("CUDA provider did not load")
                with self._stage("GPU warm-up"):
                    model.recognize(silence)  # surfaces missing CUDA DLLs now
                self.model, self.device = model, "cuda"
                return
            except Exception as e:  # noqa: BLE001
                if self.device_preference == "gpu":
                    raise RuntimeError(f"GPU was selected, but Parakeet could not start on CUDA: {e}") from e
                self._retired.append(model)  # may hold a CUDA context; freeing it can abort
                self.log(f"GPU unavailable ({type(e).__name__}: {e}); using CPU")
        elif self.device_preference == "gpu":
            available = ", ".join(ort.get_available_providers())
            raise RuntimeError("GPU was selected, but CUDA is unavailable in this Yap installation. "
                               f"Available ONNX providers: {available or 'none'}")
        else:
            if self.device_preference == "cpu":
                self.log(f"CPU selected; loading {self.name} on CPU...")
            else:
                self.log(f"No CUDA build of ONNX Runtime; loading {self.name} on CPU...")
        # int8 is ~4x smaller and much faster on CPU, for a small accuracy cost.
        with self._stage("CPU model"):
            self.model = self._parakeet_session(name, ["CPUExecutionProvider"], "int8")
        with self._stage("CPU warm-up"):
            self.model.recognize(silence)
        self.device = "cpu"

    def _parakeet_session(self, name, providers, quantization):
        import onnxruntime as ort
        from onnx_asr.loader import Manager

        options = ort.SessionOptions()
        options.intra_op_num_threads = int(self.cfg["cpu_threads"])
        options.log_severity_level = 3  # hide CUDA graph-placement warnings
        folder = os.path.join(config.MODELS_DIR, self.name)
        if not os.path.exists(os.path.join(folder, f"encoder-model{'.' + quantization if quantization else ''}.onnx")):
            self.log(f"Downloading {self.name}{' ' + quantization if quantization else ''} (first run only)...")
        # offline=False lets a folder that holds one precision fetch the other.
        return Manager(options, providers).create_asr(name, folder, quantization=quantization, offline=False)

    def _parakeet_vad(self):
        """Parakeet behind Silero VAD: audio split on pauses, with per-segment token timestamps."""
        with self._vad_lock:
            if self.vad is None:
                import onnxruntime as ort
                from onnx_asr.loader import Manager

                options = ort.SessionOptions()
                options.intra_op_num_threads = 2
                vad = Manager(options, ["CPUExecutionProvider"]).create_vad(
                    "silero", os.path.join(config.MODELS_DIR, "silero-vad"), offline=False)
                self.vad = self.model.with_vad(vad, min_silence_duration_ms=500, max_speech_duration_s=30,
                                               batch_size=4).with_timestamps()
        return self.vad

    @staticmethod
    def _token_words(result, offset=0.0):
        """[(start_s, end_s, text)] per word from a timestamped result's tokens."""
        words = []
        for token, at in zip(result.tokens or [], result.timestamps or []):
            at += offset
            if not words or token.startswith(" "):
                words.append([at, at + _PARAKEET_STEP_S, " " + token.lstrip()])
            else:
                words[-1][1] = at + _PARAKEET_STEP_S
                words[-1][2] += token
        return [tuple(word) for word in words]

    def _parakeet_words(self, audio):
        words = [word for seg in self._parakeet_vad().recognize(audio) for word in self._token_words(seg, seg.start)]
        # A word ends by the time the next one starts.
        limits = [w[0] for w in words[1:]] + [len(audio) / 16000]
        return [(start, min(end, limit), text) for (start, end, text), limit in zip(words, limits)]

    # ---- Whisper (faster-whisper / CTranslate2) ----
    def _load_whisper(self):
        import ctranslate2
        from faster_whisper import WhisperModel

        silence = np.zeros(16000, dtype=np.float32)
        if self.device_preference == "cpu":
            self._load_whisper_cpu(WhisperModel)
            return
        try:
            # faster-whisper downloads before it checks the device; don't fetch the big GPU model for nothing.
            if ctranslate2.get_cuda_device_count() == 0:
                raise RuntimeError("no NVIDIA GPU found")
            self.log(f"Loading {self.cfg['gpu_model']} on GPU (downloads on first run)...")
            m = WhisperModel(self.cfg["gpu_model"], device="cuda", compute_type="float16")
            list(m.transcribe(silence, beam_size=1)[0])  # warm-up; surfaces missing CUDA kernels/DLLs now
            self.model, self.device, self.beam, self.name = m, "cuda", 5, self.cfg["gpu_model"]
        except Exception as e:  # noqa: BLE001
            if self.device_preference == "gpu":
                raise RuntimeError(f"GPU was selected, but Whisper could not start on CUDA: {e}") from e
            self.log(f"GPU unavailable ({type(e).__name__}: {e}); using CPU model {self.cfg['cpu_model']} "
                     "(downloads on first run)")
            self._load_whisper_cpu(WhisperModel)

    def _load_whisper_cpu(self, WhisperModel):
        self.log(f"Loading {self.cfg['cpu_model']} on CPU (downloads on first run)...")
        self.model = WhisperModel(
            self.cfg["cpu_model"], device="cpu", compute_type="int8",
            cpu_threads=int(self.cfg["cpu_threads"]),
        )
        self.device, self.beam, self.name = "cpu", 1, self.cfg["cpu_model"]

    def _whisper_segments(self, audio, **extra):
        lang = self.cfg["language"]
        segments, _info = self.model.transcribe(
            audio,
            language=None if lang == "auto" else lang,
            beam_size=self.beam,
            vad_filter=True,
            vad_parameters={"min_silence_duration_ms": 500},
            condition_on_previous_text=False,
            initial_prompt=", ".join(self.cfg["vocabulary"]) or None,
            **extra,
        )
        return segments

    def _whisper_words(self, audio):
        words = []
        for segment in self._whisper_segments(audio, word_timestamps=True):
            if segment.words:
                for w in segment.words:
                    if w.word.strip():
                        words.append((max(0.0, w.start), max(w.start, w.end), w.word))
            elif segment.text.strip():
                words.append((segment.start, segment.end, segment.text))
        return words
