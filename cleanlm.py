"""The clean-up model's engine: one model, a prompt per job, an answer per request.

    engine = Engine(model_dir, module=".../nanbeige.py")
    engine.add_spec("clean", spec)                      # evaluates and keeps the prompt's fixed part
    result = engine.run("clean", {"text": "..."}, deadline=1.5)   # {"output", "finish", ...}

Every call on the thread that created it. First version: the benchmark runner's decoder (prefix cache,
copy-ahead decoding from the transcript, a deadline) behind the interface the faster engine will keep.
"""
import importlib.util
import json
import os
import sys
import threading
from pathlib import Path

for name in ("HF_HUB_OFFLINE", "TRANSFORMERS_OFFLINE"):
    os.environ[name] = "1"                              # the model is on disk; nothing may reach the network
for name, value in (("TRANSFORMERS_VERBOSITY", "error"), ("HF_HUB_DISABLE_TELEMETRY", "1"), ("HF_HUB_DISABLE_PROGRESS_BARS", "1"),
                    ("HF_HUB_DISABLE_IMPLICIT_TOKEN", "1"), ("TOKENIZERS_PARALLELISM", "false")):
    os.environ.setdefault(name, value)

CODE = (".py", ".pyc", ".so", ".dylib")
PICKLES = (".bin", ".pt", ".pth", ".pkl", ".pickle", ".ckpt")


class Refused(ValueError):
    """The folder is not a model this engine will load."""


def check_folder(folder):
    """A local folder of weights and JSON, and nothing that would run: or Refused."""
    path = Path(folder)
    if not (path / "config.json").is_file():
        raise Refused(f"{path}: no model there (no config.json)")
    names = [item.name for item in path.iterdir()]
    odd = sorted(name for name in names if name.endswith(CODE + PICKLES))
    if odd:
        raise Refused(f"{path}: holds code or pickled data ({', '.join(odd[:3])})")
    if not any(name.endswith(".safetensors") for name in names):
        raise Refused(f"{path}: no weights (*.safetensors)")
    for name in ("config.json", "tokenizer_config.json"):
        if (path / name).is_file():
            named = [key for key in ("auto_map", "model_file") if key in json.loads((path / name).read_text())]
            if named:
                raise Refused(f"{path}: {name} names code to run ({', '.join(named)})")
    return path


def register(module_file):
    """Let mlx-lm find a model type it does not ship: FILE.py answers for mlx_lm.models.FILE."""
    module_file = Path(module_file)
    wanted = "mlx_lm.models." + module_file.stem

    class Finder:
        @staticmethod
        def find_spec(fullname, path=None, target=None):
            return importlib.util.spec_from_file_location(wanted, module_file) if fullname == wanted else None

    if not any(getattr(finder, "answers_for", None) == wanted for finder in sys.meta_path):
        Finder.answers_for = wanted
        sys.meta_path.insert(0, Finder)


class Engine:
    def __init__(self, model_dir, *, module=None, log=None):
        import labrunner
        self.log = log or (lambda message: None)
        self.thread = threading.get_ident()
        path = check_folder(model_dir)
        if module:
            register(module)
        import warnings
        from transformers.utils import logging as hf_logging
        level = hf_logging.get_verbosity()
        hf_logging.set_verbosity_error()                # "a model of type nanbeige …": expected, and not for the log
        try:
            with warnings.catch_warnings():
                warnings.simplefilter("ignore")
                self.first = labrunner.Engine(path).load()
        finally:
            hf_logging.set_verbosity(level)
        self.tokenizer = self.first.tokenizer
        self.specs = {}

    def here(self):
        if threading.get_ident() != self.thread:
            raise RuntimeError("the clean-up model was called from a second thread")

    def add_spec(self, name, spec):
        self.here()
        inner = self.first if not self.specs else self.first.sibling()
        inner.set_spec(spec, thinking="off")
        self.specs[name] = inner

    def prime(self, name, request):
        """(The faster engine evaluates the request's context here, while the user still speaks.)"""

    def run(self, name, request, *, lookup="auto", allowed=None, drafts=(), deadline=None, max_tokens=None, watch=None):
        """watch: callable(text so far) -> True to stop at once; the result's finish is then "refused"."""
        self.here()
        inner = self.specs[name]
        inner.watch = watch
        try:
            return inner.run(request, max_tokens=max_tokens, lookup=None if lookup == "auto" else bool(lookup),
                             deadline_ms=deadline * 1000 if deadline else None)
        finally:
            inner.watch = None

    def warm(self):
        self.here()
        for inner in self.specs.values():
            inner.run({"text": "ok"}, max_tokens=1, lookup=False)
            break

    def close(self):
        self.specs.clear()
