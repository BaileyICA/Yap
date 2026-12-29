"""Talks to Ollama (https://ollama.com), which runs a language model on this PC, for AI polish and editing by voice."""
import json
import urllib.error
import urllib.request

DOWNLOAD_PAGE = "https://ollama.com/download"


class Unavailable(RuntimeError):
    """Ollama isn't running, or doesn't have the model. The message is short enough for the pill."""


def _open(cfg, path, body=None, timeout=5):
    # Windows tries IPv6 first for "localhost", which Ollama doesn't answer: 2 seconds lost on every request.
    url = cfg["polish"]["url"].replace("//localhost", "//127.0.0.1").rstrip("/")
    request = urllib.request.Request(url + path,
                                     None if body is None else json.dumps(body).encode(),
                                     {"Content-Type": "application/json"})
    try:
        return urllib.request.urlopen(request, timeout=timeout)
    except urllib.error.HTTPError as e:
        if e.code == 404:
            raise Unavailable("AI model not downloaded") from e
        raise
    except urllib.error.URLError as e:
        raise Unavailable("Ollama isn't running") from e


def chat(cfg, system, text, timeout, examples=()):
    """The model's reply to `text`. `examples` are (text, good reply) pairs for it to copy."""
    shown = [{"role": role, "content": said} for pair in examples for role, said in zip(("user", "assistant"), pair)]
    body = {"model": cfg["polish"]["model"], "stream": False, "keep_alive": "30m",
            "messages": [{"role": "system", "content": system}, *shown, {"role": "user", "content": text}],
            "options": {"temperature": 0.1}}
    with _open(cfg, "/api/chat", body, timeout) as response:
        return json.load(response)["message"]["content"].strip()


def warm_up(cfg):
    """Load the model now, so that it is ready by the time the instruction has been spoken."""
    try:
        with _open(cfg, "/api/generate", {"model": cfg["polish"]["model"], "keep_alive": "30m"}, 60):
            pass
    except (Unavailable, OSError):
        pass  # the edit itself reports it


def status(cfg):
    """"ready", "no model" or "no ollama"."""
    try:
        with _open(cfg, "/api/tags", timeout=2) as response:
            names = {model["name"] for model in json.load(response)["models"]}
    except (Unavailable, OSError, ValueError, KeyError):
        return "no ollama"
    model = cfg["polish"]["model"]
    return "ready" if model in names or model + ":latest" in names else "no model"


def pull(cfg, progress):
    """Download the model. progress(fraction) follows the largest file."""
    with _open(cfg, "/api/pull", {"model": cfg["polish"]["model"]}, 120) as response:
        for line in response:
            step = json.loads(line)
            if step.get("error"):
                raise RuntimeError(step["error"])
            if step.get("total", 0) > 1e8:
                progress(step.get("completed", 0) / step["total"])
