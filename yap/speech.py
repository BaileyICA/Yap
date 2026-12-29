"""Runs the speech model in a process of its own.

ONNX Runtime holds Python's global lock for seconds while it sets a model up on the GPU. In Yap's own
process that froze the hotkeys, the microphone and the window until loading was over.
"""
import itertools
import multiprocessing
import os
import threading
from concurrent.futures import Future


class SpeechStopped(RuntimeError):
    """The speech process ended, so it has to be loaded again."""


def _serve(conn, cfg):
    """The speech process: answer (job, action, data) requests until Yap goes away."""
    from .minutes import read_wav
    from .transcribe import Transcriber

    sending = threading.Lock()

    def reply(*message):
        with sending:
            try:
                conn.send(message)
            except OSError:
                pass  # Yap has quit; the loop below notices

    def run(job, work):
        try:
            reply("done", job, work())
        except Exception as e:  # noqa: BLE001
            reply("failed", job, f"{type(e).__name__}: {e}")

    model = Transcriber(cfg, log=lambda message: reply("log", None, message))

    def load():
        model.load()
        return model.device

    def transcribe(audio, latest):
        cfg.update(latest)  # the dictionary can change while Yap runs
        return model.transcribe(audio)

    def words(path):
        return model.words(read_wav(path))  # read here, as an hour of sound is slow to hand over

    while True:
        try:
            job, action, data = conn.recv()
        except (EOFError, OSError):
            os._exit(0)  # skip clean-up: freeing a dead CUDA session can crash
        if action == "load":
            run(job, load)
        elif action == "words":
            threading.Thread(target=run, args=(job, lambda path=data: words(path)), daemon=True).start()
        else:
            threading.Thread(target=run, args=(job, lambda data=data: transcribe(*data)), daemon=True).start()


class SpeechProcess:
    """Transcriber's load(), transcribe() and words(), carried out in the speech process."""

    def __init__(self, cfg, log=print):
        self.cfg = cfg
        self.log = log
        self.device = None
        self._process = None
        self._conn = None
        self._jobs = {}
        self._ids = itertools.count()
        self._lock = threading.Lock()

    def load(self):
        """Start the speech process and wait for the model. Calling it again replaces the process."""
        if self._process:
            self._process.terminate()
            self._process.join(5)
        spawn = multiprocessing.get_context("spawn")
        ours, theirs = spawn.Pipe()
        process = spawn.Process(target=_serve, args=(theirs, dict(self.cfg)), name="Yap speech", daemon=True)
        process.start()
        theirs.close()  # so that reading fails once the process is gone
        jobs = {}
        with self._lock:
            self._process, self._conn, self._jobs = process, ours, jobs
        threading.Thread(target=self._listen, args=(ours, jobs), daemon=True).start()
        self.device = self._ask("load")

    def transcribe(self, audio):
        return self._ask("transcribe", (audio, dict(self.cfg)))

    def words(self, path):
        """[(start_s, end_s, text)] for each word in a WAV file."""
        return self._ask("words", path)

    def _ask(self, action, data=None):
        answer, job = Future(), next(self._ids)
        with self._lock:
            self._jobs[job] = answer
            try:
                self._conn.send((job, action, data))
            except OSError as e:
                self._jobs.pop(job, None)
                raise SpeechStopped("the speech process stopped") from e
        return answer.result()

    def _listen(self, conn, jobs):
        while True:
            try:
                kind, job, value = conn.recv()
            except (EOFError, OSError):
                break
            if kind == "log":
                self.log(value)
            elif kind == "done":
                jobs.pop(job).set_result(value)
            else:
                jobs.pop(job).set_exception(RuntimeError(value))
        with self._lock:
            conn.close()
            for answer in jobs.values():
                answer.set_exception(SpeechStopped("the speech process stopped"))
            jobs.clear()
