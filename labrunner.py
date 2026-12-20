"""labrunner.py — one MLX language model, one cached prompt prefix, JSONL requests in, JSONL results out.

    python -I labrunner.py --model KEY_OR_PATH --spec SPEC.json --requests IN.jsonl --out OUT.jsonl
    python -I labrunner.py --model KEY_OR_PATH --spec SPEC.json --serve      (JSONL on stdin -> JSONL on stdout)
                           [--summary SUMMARY.json] [--repeat N] [--warmup K] [--passes natural,forced,nocache]
                           [--force-tokens same|N] [--thinking off|on] [--max-tokens N]
                           [--lookup] [--interleave] [--thread] [--wired auto|off] [--probe] [--gauge] [--trace] [--quiet]
                           [--normal-exit]

What it does
  * loads the model from a local snapshot (never downloads: HF_HUB_OFFLINE=1 is set before any import);
  * builds the chat prompt  system + few-shot turns + final user turn  from SPEC.json, finds the longest token
    prefix that every request shares, evaluates it once and keeps that state (the "prefix cache");
  * for every request copies the prefix state and evaluates only the request's own tokens, then decodes
    greedily (argmax) up to a token cap; writes one JSON line per request with the text and the timings.

SPEC.json
  {
    "system":   "text" or "@file.txt" (path relative to the spec),
    "static":   {"dictionary": "Kubernetes, PyObjC"},   run-wide constants, usable as {{dictionary}} anywhere
    "defaults": {"style": "neutral"},                   per-request fallbacks
    "shots":    [{"text": "...", "style": "...", "output": "..."},      rendered through "template"
                 {"user": "...", "assistant": "..."}],                   or given verbatim
    "template": "[[App: {{app}}\n]][[Style: {{style}}\n]]Transcript: {{text}}",
    "assistant_prefix": "",                             text the answer is forced to start with
    "chat_template_kwargs": {},                         extra arguments for the model's chat template
    "max_tokens": {"factor": 1.5, "extra": 48, "limit": 2048},   cap = min(limit, factor * tokens(text) + extra)
    "stop": [],                                         extra stop strings
    "lookup": false,                                    true: prompt-lookup decoding (see below); a request's own "lookup" field overrides
    "system_role": "system"                             or "user": fold the system text into the first user turn
  }
  {{name}} is replaced by the request's field of that name (then defaults, then static). A [[...]] block is
  dropped when any placeholder inside it is empty, so optional context lines cost nothing when unused.

Requests (JSONL): any fields; "id" (or "key") names the request, "text" is the transcript, "max_tokens"
overrides the cap, "deadline_ms" gives up that many milliseconds after the request started (checked after
every model call; finish is then "deadline" and the output is only what was produced so far: use the
transcript instead), "group" labels it for the summary. Everything else is template data.

Results (JSONL): id, pass, output, raw (only when it differs: e.g. a stripped <think> block), finish
("stop" | "length" | "stop_string" | "deadline"), prompt_tokens, cached_tokens, new_tokens, gen_tokens, and milliseconds:
render_ms (template + tokenise), copy_ms (prefix state copy), ttft_ms (request start to first token),
total_ms (request start to complete text), plus gen_tps (model steps after the first, per second).
With --gauge also gpu_ms (GPU time the request consumed, from the I/O registry: on a GPU shared with other
processes this stays near the request's cost while total_ms grows with the waiting) and probe_ms; with
--trace also gap_ms (spread of the time between tokens; best8 = mean of the fastest 8 consecutive ones).

Passes (for measurements; the default is just "natural")
  natural  the request as an app would run it: stops at end-of-turn or at the cap
  forced   generates exactly --force-tokens tokens ("same" = as many as the transcript has), ignoring
           end-of-turn, so that every model is timed on the same amount of work
  nocache  like natural, but evaluates the whole prompt instead of reusing the prefix state
  lookup   like natural, but with prompt-lookup decoding (for comparing the two in one run)

Prompt-lookup decoding (--lookup, spec "lookup": true, or "lookup": true in a request; off by default)
  A clean-up answer is mostly a copy of the transcript. Instead of one model call per token, the tokens that
  would follow if the model simply went on copying are fed in ONE call together with the last token; the
  model's own choice at each position is compared with them, the agreeing run is accepted at once and the
  first disagreement is replaced by the model's own token. What comes out is the greedy answer (differences
  can only come from floating-point rounding between evaluating positions together and one at a time), in
  fewer model calls: results then also carry model_calls, drafted and accepted. Worth it only where the answer
  copies its input (clean-up); for commands such as "translate" it only adds work.

Importable: Engine(model_path).load(); engine.set_spec(spec); engine.run(request, deadline_ms=None) -> dict. Keep every call on
ONE thread (see --thread, which runs the whole session in a worker thread while the main thread idles).
engine.sibling() gives a second Engine on the same loaded weights for another spec (its own cached prefix).

Safety: a snapshot containing *.py or a config.json with "model_file" is refused (mlx_lm would execute it),
and the tokenizer is loaded with trust_remote_code=False.
"""

import argparse
import copy
import ctypes
import json
import os
import re
import resource
import statistics
import subprocess
import sys
import threading
import time
from pathlib import Path

os.environ.setdefault("HF_HUB_OFFLINE", "1")          # files are local; nothing may reach the network
os.environ.setdefault("TRANSFORMERS_OFFLINE", "1")
os.environ.setdefault("HF_HUB_DISABLE_TELEMETRY", "1")
os.environ.setdefault("TOKENIZERS_PARALLELISM", "false")

ROOT = Path(__file__).resolve().parent.parent
MANIFEST = ROOT / "models.json"     # optional, beside the Hark folder: short names for model folders, for the command line. Hark itself gives a path
THINK = re.compile(r"<think>.*?</think>\s*|<\|channel>thought.*?<channel\|>\s*", re.DOTALL)
OPEN_THINK = re.compile(r"<think>|<\|channel>thought")
PLACEHOLDER = re.compile(r"\{\{\s*(\w+)\s*\}\}")
OPTIONAL = re.compile(r"\[\[(.*?)\]\]", re.DOTALL)


def now():
    return time.perf_counter()


def percentile(values, q):
    """Nearest-rank percentile; q in 0..100."""
    ordered = sorted(values)
    if not ordered:
        return None
    return ordered[max(1, -(-len(ordered) * q // 100)) - 1]


def memory():
    """Process memory as macOS accounts for it. 'footprint' is what Activity Monitor shows as Memory."""
    out = {"ru_maxrss": resource.getrusage(resource.RUSAGE_SELF).ru_maxrss}
    try:
        buffer = (ctypes.c_uint64 * 66)()  # rusage_info_v4: 16 bytes of uuid, then uint64 fields
        if ctypes.CDLL(None).proc_pid_rusage(os.getpid(), 4, ctypes.byref(buffer)) == 0:
            out.update(wired=buffer[2 + 5], resident=buffer[2 + 6], footprint=buffer[2 + 7], footprint_peak=buffer[2 + 28])
    except Exception:
        pass
    return out


CLIENT = re.compile(r"AGXDeviceUserClient, id (0x[0-9a-f]+)")


def gpu_clients(pid=None):
    """GPU time used so far, per GPU client: ({client id: ns} of this process, {client id: ns} of all other
    processes). Source: the per-client "accumulatedGPUTime" that the Apple GPU driver publishes in the I/O
    registry (the figure behind Activity Monitor's GPU Time column). The driver hands the GPU to one client at
    a time, so these are exclusive time slices: this process's figure is what a request cost, however long it
    had to wait, and the others' figure tells how much of the GPU they took meanwhile. (None, None) if unavailable."""
    pid = pid or os.getpid()
    try:
        text = subprocess.run(["/usr/sbin/ioreg", "-r", "-c", "AGXDeviceUserClient", "-w", "0", "-d", "1"],
                              capture_output=True, text=True, timeout=5).stdout
    except Exception:
        return None, None
    mine, others = {}, {}
    for block in text.split("+-o ")[1:]:
        client = CLIENT.search(block)
        if not client:
            continue
        used = sum(int(value) for value in re.findall(r'"accumulatedGPUTime"=(\d+)', block))
        (mine if f'"IOUserClientCreator" = "pid {pid},' in block else others)[client.group(1)] = used
    return (mine, others) if mine else (None, None)


def gpu_delta(before, after):
    """Nanoseconds of GPU time between two readings of one side of gpu_clients(). A client that vanished in
    between (its process ended) is left out; one that appeared counts from zero."""
    return sum(used - before.get(client, 0) for client, used in after.items())


def gpu_time_ns(pid=None):
    """GPU time this process has used so far, in nanoseconds (see gpu_clients)."""
    mine = gpu_clients(pid)[0]
    return sum(mine.values()) if mine else None


def render(template, fields):
    """{{name}} substitution with [[optional blocks]]."""
    def value(name):
        found = fields.get(name)
        return "" if found is None else str(found)

    def block(match):
        inner = match.group(1)
        names = PLACEHOLDER.findall(inner)
        return "" if any(not value(name) for name in names) else PLACEHOLDER.sub(lambda m: value(m.group(1)), inner)

    return PLACEHOLDER.sub(lambda m: value(m.group(1)), OPTIONAL.sub(block, template))


def common_prefix(a, b):
    n = 0
    for x, y in zip(a, b):
        if x != y:
            break
        n += 1
    return n


def resolve_model(name):
    """A key from models.json, or a path to a snapshot folder."""
    path = Path(name)
    if not path.exists() and MANIFEST.exists():
        entry = json.loads(MANIFEST.read_text()).get(name)
        if entry:
            path = Path(entry["path"])
    if not (path / "config.json").exists():
        raise SystemExit(f"no model at {name!r} (not a snapshot folder and not a key in {MANIFEST})")
    if any(path.glob("*.py")) or "model_file" in json.loads((path / "config.json").read_text()):
        raise SystemExit(f"refusing {path}: it ships Python code that mlx_lm would execute")
    return path


def load_spec(path):
    path = Path(path)
    spec = json.loads(path.read_text())
    if isinstance(spec.get("system"), str) and spec["system"].startswith("@"):
        spec["system"] = (path.parent / spec["system"][1:]).read_text()
    return spec


class Engine:
    """Model + tokenizer + prefix cache. Not thread-safe: use it from one thread only."""

    def __init__(self, model_path, wired="auto", materialize=True):
        self.path = Path(model_path)
        self.wired = wired
        self.materialize = materialize  # False only for the experiment that shows why it is needed
        self.trace = False              # True: results carry "gap_ms", the spread of the time between tokens
        self.reuse_detokenizer = True   # False: a new detokenizer per request, as mlx_lm.stream_generate does
        self.lookup = False             # True: prompt-lookup decoding unless a request says otherwise
        self.watch = None               # callable(text so far) -> True to stop the answer at once (finish "refused")
        self.names = {}                 # token id -> its text, stripped and lower-cased (for lookup decoding)
        self.model = self.tokenizer = self.spec = None
        self.prefix = []          # token ids shared by every request
        self.prefix_cache = None  # model state after evaluating self.prefix
        self.stats = {}

    # ---- loading

    def load(self):
        start = now()
        import mlx.core as mx
        from mlx.utils import tree_flatten
        from mlx_lm import load
        from mlx_lm.generate import generate_step, generation_stream
        from mlx_lm.models import cache as cache_module
        self.mx, self.generate_step, self.cache_module, self.stream = mx, generate_step, cache_module, generation_stream
        imported = now()
        self.model, self.tokenizer = load(str(self.path), tokenizer_config={"trust_remote_code": False})
        # mlx_lm evaluates model.parameters() only. Arrays kept in private attributes (the RoPE frequency tables
        # of Gemma 4, "_freqs") stay lazy and remain tied to the GPU stream of THIS thread; the first use from
        # another thread then fails with "There is no Stream(gpu, N) in current thread". Evaluating them here
        # makes the loaded model usable from any single thread.
        hidden = [value for _, module in self.model.named_modules() for key, value in module.items()
                  if key.startswith("_") and isinstance(value, mx.array)]
        if hidden and self.materialize:
            mx.eval(hidden)
        self.stats["hidden_arrays"] = len(hidden)
        loaded = now()
        if self.wired == "auto" and mx.metal.is_available():
            # Keep the weights resident (mlx_lm does this around every stream_generate call; once is enough).
            mx.set_wired_limit(mx.device_info()["max_recommended_working_set_size"])
        # MLX keeps the buffers of one generation for the next and hands none back by itself: after a few dictations
        # the process holds some 2.6 GB that the model does not need (measured with the 3B clean-up model). A quarter
        # of a gigabyte of them is kept, which costs no time that could be measured.
        mx.set_cache_limit(256 * 1024 * 1024)
        self.eos = set(self.tokenizer.eos_token_ids)
        # mlx_lm builds a NEW streaming detokenizer on every access of tokenizer.detokenizer, and for BPE and
        # SentencePiece tokenizers that walks the whole vocabulary twice: 35-200 ms of pure Python per request
        # (measured: Qwen3.5 130-150 ms, Gemma 4 140-200 ms, Qwen3 60-70 ms, Granite 35-45 ms), during which the
        # GIL is held. mlx_lm.stream_generate pays that on every call. One instance, reset per request, is enough.
        self.detokenizer = self.tokenizer.detokenizer if self.reuse_detokenizer else None
        self.stats.update(import_s=imported - start, load_s=loaded - imported, mlx=mx.__version__,
                          model_bytes=sum(v.nbytes for _, v in tree_flatten(self.model.parameters())),
                          mx_peak_load_bytes=mx.get_peak_memory())
        return self

    def sibling(self):
        """A second Engine on the SAME loaded model, for another spec with its own cached prefix (command mode next
        to clean-up): no second copy of the weights. Same rule as for the first: one thread, one call at a time."""
        other = Engine(self.path, wired=self.wired, materialize=self.materialize)
        for name in ("mx", "generate_step", "cache_module", "stream", "model", "tokenizer", "eos", "detokenizer", "names",
                     "reuse_detokenizer", "trace"):
            setattr(other, name, getattr(self, name))
        other.stats = dict(self.stats)
        return other

    def probe(self, repeats=5):
        """Milliseconds for a fixed GPU job (median): a rough gauge of how busy the shared GPU is right now."""
        mx = self.mx
        a = mx.random.normal((1536, 1536))
        mx.eval(a)
        times = []
        for _ in range(repeats):
            start = now()
            b = a
            for _ in range(6):
                b = (b @ a) * 1e-3
            mx.eval(b)
            times.append((now() - start) * 1000)
        return round(statistics.median(times), 2)

    # ---- prompt construction

    def set_spec(self, spec, thinking="off", use_cache=True):
        """Parse the spec, pick the shared prefix and evaluate it once."""
        self.spec = spec
        self.static = dict(spec.get("static") or {})
        self.defaults = dict(spec.get("defaults") or {})
        self.template = spec.get("template") or "{{text}}"
        self.system = render(spec.get("system") or "", self.static)
        self.kwargs = {"enable_thinking": thinking == "on"}
        self.kwargs.update(spec.get("chat_template_kwargs") or {})
        self.assistant_prefix = spec.get("assistant_prefix") or ""
        self.stop = list(spec.get("stop") or [])
        self.lookup = bool(spec.get("lookup", self.lookup))
        self.cap = {"factor": 1.5, "extra": 48, "limit": 2048}
        if isinstance(spec.get("max_tokens"), dict):
            self.cap.update(spec["max_tokens"])
        elif spec.get("max_tokens"):
            self.cap = {"factor": 0, "extra": int(spec["max_tokens"]), "limit": int(spec["max_tokens"])}
        self.system_role = spec.get("system_role") or "system"
        self.shots = []
        for shot in spec.get("shots") or []:
            if "user" in shot:
                self.shots.append((render(shot["user"], self.static), shot["assistant"]))
            else:
                self.shots.append((render(self.template, self.fields(shot)), shot["output"]))
        try:
            self.tokens_for({"text": "x"})
        except Exception as problem:  # a chat template without a system role
            if self.system_role == "system" and self.system:
                self.system_role = "user"
                self.tokens_for({"text": "x"})
                self.stats["system_role_fallback"] = repr(problem)[:200]
            else:
                raise
        self.build_prefix(use_cache)
        return self

    def fields(self, request):
        merged = dict(self.static)
        merged.update(self.defaults)
        merged.update({k: v for k, v in request.items() if v is not None})
        return merged

    def messages(self, request):
        user = render(self.template, self.fields(request))
        turns = []
        system = self.system
        if system and self.system_role == "system":
            turns.append({"role": "system", "content": system})
            system = ""
        for shot_user, shot_assistant in self.shots:
            turns.append({"role": "user", "content": (system + "\n\n" + shot_user) if system else shot_user})
            turns.append({"role": "assistant", "content": shot_assistant})
            system = ""
        turns.append({"role": "user", "content": (system + "\n\n" + user) if system else user})
        return turns

    def prompt_text(self, request):
        text = self.tokenizer.apply_chat_template(self.messages(request), add_generation_prompt=True, tokenize=False, **self.kwargs)
        return text + self.assistant_prefix

    def tokens_for(self, request):
        text = self.prompt_text(request)
        bos = self.tokenizer.bos_token
        return self.tokenizer.encode(text, add_special_tokens=bos is None or not text.startswith(bos))

    def build_prefix(self, use_cache=True):
        """The prefix is what all requests have in common: probe with very different field values."""
        names = sorted(set(PLACEHOLDER.findall(self.template)) - set(self.static))
        probes = ["Alpha one", "bravo two", "7 seven", "\"quoted\"", "(paren)", "Ünïcode", "\nline", " space", "中文", ""]
        renderings = [self.tokens_for({name: probe for name in names}) for probe in probes]
        shared = renderings[0]
        for other in renderings[1:]:
            shared = shared[:common_prefix(shared, other)]
        self.prefix = shared if use_cache else []
        self.prefix_cache = None
        self.stats.update(prefix_tokens=len(self.prefix), prefix_build_ms=0.0, prefix_cache_bytes=0)
        if self.prefix:
            start = now()
            cache = self.cache_module.make_prompt_cache(self.model)
            self.model(self.mx.array(self.prefix)[None], cache=cache)
            self.mx.eval([c.state for c in cache])
            self.mx.clear_cache()   # hand back the buffers that evaluating the prefix needed (about 1 GB for a 2B model)
            self.prefix_cache = cache
            self.stats.update(prefix_build_ms=(now() - start) * 1000,
                              prefix_cache_bytes=sum(c.nbytes for c in cache),
                              cache_classes=sorted({type(c).__name__ for c in cache}),
                              cache_trimmable=self.cache_module.can_trim_prompt_cache(cache))

    # ---- one request

    def run(self, request, force_tokens=None, max_tokens=None, use_cache=True, lookup=None, deadline_ms=None):
        """Returns the result dict. force_tokens: generate exactly that many tokens, ignoring end-of-turn
        (for speed measurements); "same" means as many as the transcript has. lookup: True/False chooses
        prompt-lookup decoding for this call; None leaves it to the request's "lookup" field, then the spec.
        deadline_ms (or the request's "deadline_ms"): stop after the first model call that ends later than
        that; finish is then "deadline". Only an answer whose finish is "stop" is complete."""
        mx = self.mx
        start = now()
        if deadline_ms is None:
            deadline_ms = request.get("deadline_ms")
        limit = start + float(deadline_ms) / 1000 if deadline_ms else None
        tokens = self.tokens_for(request)
        text_tokens = len(self.tokenizer.encode(str(request.get("text", "")), add_special_tokens=False))
        rendered = now()
        if force_tokens == "same":
            force_tokens = max(1, text_tokens)
        cap = max_tokens or request.get("max_tokens") or min(self.cap["limit"], int(self.cap["factor"] * text_tokens) + self.cap["extra"])
        if force_tokens:
            cap = int(force_tokens)

        shared = common_prefix(tokens, self.prefix) if (use_cache and self.prefix_cache is not None) else 0
        shared = min(shared, len(tokens) - 1)  # at least one token must be evaluated
        if shared and shared == len(self.prefix):
            cache = copy.deepcopy(self.prefix_cache)
        elif shared and self.stats.get("cache_trimmable"):
            cache = copy.deepcopy(self.prefix_cache)
            self.cache_module.trim_prompt_cache(cache, len(self.prefix) - shared)
        else:
            shared, cache = 0, self.cache_module.make_prompt_cache(self.model)
        copied = now()

        detokenizer = self.detokenizer or self.tokenizer.detokenizer
        detokenizer.reset()
        first = None
        finish, steps, count, eos_at = "length", 0, 0, None
        text_at_eos = None
        stamps = []
        if lookup is None:
            lookup = request.get("lookup", self.lookup)
        tally = {} if lookup and not force_tokens else None
        if tally is not None:   # several tokens per model call
            batches = self.lookup_step(tokens[shared:], cache, cap, tally)
        else:                   # mlx_lm's own loop: one token per model call
            batches = ((token,) for token, _ in self.generate_step(mx.array(tokens[shared:]), self.model, max_tokens=cap, prompt_cache=cache))
        for batch in batches:
            if first is None:
                first = now()
            if self.trace:
                stamps.append(now())
            for token in batch:
                steps += 1  # every token the model produced, including the end-of-turn token
                if token in self.eos:
                    if not force_tokens:
                        finish = "stop"
                        break
                    if eos_at is None:
                        eos_at = count
                        detokenizer.finalize()
                        text_at_eos = detokenizer.text
                    continue
                if eos_at is None:
                    count += 1  # tokens of the answer itself
                    detokenizer.add_token(token)
                    if self.stop and any(mark in detokenizer.text for mark in self.stop):
                        finish = "stop_string"
                        break
                    if self.watch is not None and self.watch(detokenizer.text):
                        finish = "refused"          # the caller has seen enough: this answer will not be used
                        break
                    if tally is not None and count >= cap:
                        break
            if finish != "length" or (tally is not None and count >= cap):
                break
            if limit is not None and now() > limit:
                finish = "deadline"
                break
        if eos_at is None:
            detokenizer.finalize()
        raw = text_at_eos if text_at_eos is not None else detokenizer.text
        end = now()
        if first is None:
            first = end
        mx.synchronize(self.stream)  # let the one-token look-ahead finish outside the timed section, as it would in an app

        for mark in self.stop:
            raw = raw.split(mark)[0]
        output = THINK.sub("", raw)
        if OPEN_THINK.search(output):  # an unterminated thinking block: nothing usable came out
            output = ""
        output = (self.assistant_prefix + output).strip()
        result = {
            "id": request.get("id", request.get("key")), "output": output, "finish": finish,
            "prompt_tokens": len(tokens), "cached_tokens": shared, "new_tokens": len(tokens) - shared,
            "text_tokens": text_tokens, "gen_tokens": count, "steps": steps, "max_tokens": cap,
            "render_ms": round((rendered - start) * 1000, 2), "copy_ms": round((copied - rendered) * 1000, 2),
            "ttft_ms": round((first - start) * 1000, 2), "total_ms": round((end - start) * 1000, 2),
            "gen_tps": round((steps - 1) / (end - first), 1) if steps > 1 and end > first else None,
        }
        if tally is not None:
            result.update(model_calls=tally["calls"], drafted=tally["drafted"], accepted=tally["accepted"])
        if len(stamps) > 1:  # milliseconds between consecutive tokens (lookup decoding: between model calls)
            series = [(b - a) * 1000 for a, b in zip(stamps, stamps[1:])]
            gaps = sorted(series)
            result["gap_ms"] = {"p10": round(percentile(gaps, 10), 2), "p50": round(percentile(gaps, 50), 2),
                                "p90": round(percentile(gaps, 90), 2), "min": round(gaps[0], 2), "n": len(gaps)}
            if len(series) >= 8:  # mean gap of the fastest stretch of 8 consecutive tokens (least disturbed moment)
                window = best = sum(series[:8])
                for index in range(8, len(series)):
                    window += series[index] - series[index - 8]
                    best = min(best, window)
                result["gap_ms"]["best8"] = round(best / 8, 2)
        if raw.strip() != output:
            result["raw"] = raw
        if eos_at is not None:
            result["eos_at"] = eos_at
        if "group" in request:
            result["group"] = request["group"]
        return result

    # ---- prompt-lookup decoding

    def lookup_step(self, new, cache, cap, tally, first_draft=8, longest_draft=32, retry_draft=4):
        """Greedy decoding with several tokens per model call (see the module text). `new` are the request's
        tokens after the cached prefix; they are also where the copies come from. Yields tuples of tokens.
        tally gets "calls" (model calls), "drafted" (copied tokens offered) and "accepted" (of those, kept)."""
        mx, model = self.mx, self.model
        plain = self.cache_module.KVCache
        tally.update(calls=0, drafted=0, accepted=0)
        source = list(new)
        for token in set(source):
            if token not in self.names:
                self.names[token] = self.tokenizer.decode([token]).strip().lower()
        with mx.stream(self.stream):
            if len(source) > 1:      # as generate_step does: everything but the last token first, without its logits
                model(mx.array(source[:-1])[None], cache=cache)
                mx.eval([c.state for c in cache])
        pending = [source[-1]]       # accepted tokens that the cache has not seen yet
        out = []
        place = None                 # index in source of the token that comes next if the model goes on copying
        size = first_draft           # how many copied tokens to offer with the next call (0: none)
        misses = 0                   # calls in a row whose offer was wrong from its first token
        while len(out) < cap:
            draft = source[place:place + size][:max(0, cap - len(out) - 1)] if place is not None and len(pending) <= 16 else []
            inputs = pending + draft
            copies = {}
            if draft:                # a cache that cannot be cut back afterwards is copied first (no data is copied)
                for index, entry in enumerate(cache):
                    if type(entry) is plain or (hasattr(entry, "max_size") and entry.offset + len(inputs) < entry.max_size):
                        continue
                    copies[index] = copy.deepcopy(entry)
            with mx.stream(self.stream):
                logits = model(mx.array(inputs)[None], cache=cache)
                choices = mx.argmax(logits[0, len(pending) - 1:], axis=-1).tolist()   # the model's token after pending and after each draft token
            agreed = 0
            while agreed < len(draft) and choices[agreed] == draft[agreed]:
                agreed += 1
            own = choices[agreed]
            tally["calls"] += 1
            tally["drafted"] += len(draft)
            tally["accepted"] += agreed
            if agreed == len(draft):
                pending = [own]
            elif not copies:         # cut the rejected positions off again
                for entry in cache:
                    entry.trim(len(draft) - agreed)
                pending = [own]
            else:                    # back to the state before this call; the accepted run is fed again with the next one
                for index, entry in enumerate(cache):
                    if index in copies:
                        cache[index] = copies[index]
                    else:
                        entry.trim(len(inputs))
                pending = pending + draft[:agreed] + [own]
            batch = tuple(draft[:agreed]) + (own,)
            out.extend(batch)
            yield batch
            if place is not None:
                place += agreed
            place, strength = self.lookup_place(out, source, place)
            misses = misses + 1 if draft and not agreed else 0
            mostly = tally["accepted"] * 2 >= len(out)       # so far most of the answer was copied
            if draft:
                if agreed == len(draft):                     # all of it was right: offer twice as much
                    size = min(longest_draft, max(2, size) * 2)
                elif agreed >= 2:                            # a run was right, then an edit: the model is copying
                    size = retry_draft
                elif (agreed or strength) and misses < 2:    # an edit right away, but the answer is still on the transcript
                    size = retry_draft if mostly else 2
                else:                                        # the answer has left the transcript: offer nothing for now
                    size = 0
            elif size == 0:
                if strength >= 2:                            # back on it: two answer tokens in a row are in the transcript
                    size = retry_draft if mostly else 2
            else:                                            # nothing could be offered (first call, or the transcript is used up)
                size = first_draft if strength else 0

    def lookup_place(self, out, source, place):
        """Where in `source` the answer is: (index of the token expected next or the old place, how sure:
        3 or 2 = that many answer tokens in a row found, 1 = the last token found nearby, 0 = not found)."""
        def nearest(hits):
            return min(hits, key=lambda hit: abs(hit - place) if place is not None else hit)
        for length in (3, 2):        # the last 2-3 answer tokens found verbatim, wherever: the occurrence nearest to the old place
            if len(out) >= length:
                tail = out[-length:]
                hits = [start + length for start in range(len(source) - length + 1) if source[start:start + length] == tail]
                if hits:
                    return nearest(hits), length
        own = out[-1]
        if own not in self.names:
            self.names[own] = self.tokenizer.decode([own]).strip().lower()
        lower = 0 if place is None else max(0, place - 3)
        upper = len(source) if place is None else min(len(source), place + 16)
        for same in (lambda at: source[at] == own, lambda at: bool(self.names[source[at]]) and self.names[source[at]] == self.names[own]):
            hits = [at + 1 for at in range(lower, upper) if same(at)]   # one token (verbatim, then re-cased): only near the old place
            if hits:
                return nearest(hits), 1
        return place, 0              # an inserted comma or a replaced word does not move the place


def session(args):
    """Load, warm up, run every request, write results and a summary. Runs on whichever thread calls it."""
    spec = load_spec(args.spec)
    requests = [json.loads(line) for line in Path(args.requests).read_text().splitlines() if line.strip()]
    engine = Engine(resolve_model(args.model), wired=args.wired)
    engine.reuse_detokenizer = not args.fresh_detokenizer
    engine.load()
    engine.set_spec(spec, thinking=args.thinking)
    mx = engine.mx

    engine.trace = args.trace

    def run_pass(request, name):
        before = engine.probe(3) if args.gauge else None
        mine_before, others_before = gpu_clients() if args.gauge else (None, None)
        result = engine.run(request, force_tokens=args.force_tokens if name == "forced" else None,
                            max_tokens=args.max_tokens, use_cache=name != "nocache",
                            lookup=True if name == "lookup" else (True if args.lookup else None))
        if args.gauge:
            mine_after, others_after = gpu_clients()
            if mine_before is not None and mine_after is not None:
                # GPU time this request consumed (includes the one look-ahead token that mlx_lm always computes)
                # and GPU time other processes consumed between the two readings (a few ms more than the request)
                result["gpu_ms"] = round(gpu_delta(mine_before, mine_after) / 1e6, 2)
                result["others_gpu_ms"] = round(gpu_delta(others_before, others_after) / 1e6, 2)
            result["probe_ms"] = [before, engine.probe(3)]  # how busy the shared GPU was just before and just after
        return result

    passes = [name.strip() for name in args.passes.split(",") if name.strip()]
    warm = [run_pass(requests[index % len(requests)], passes[0])["total_ms"] for index in range(args.warmup)]
    probe_before = engine.probe() if args.probe else None
    mx.reset_peak_memory()

    results = []
    with open(args.out, "w") as out:
        for round_index in range(args.repeat):
            if args.interleave:   # request by request through all passes: the passes then see the same load
                order = [(name, request) for request in requests for name in passes]
            else:
                order = [(name, request) for name in passes for request in requests]
            for name, request in order:
                result = run_pass(request, name)
                result.update({"pass": name, "round": round_index})
                results.append(result)
                out.write(json.dumps(result, ensure_ascii=False) + "\n")
                out.flush()
    peak = mx.get_peak_memory()
    probe_after = engine.probe() if args.probe else None

    groups = {}
    for result in results:
        groups.setdefault(f"{result['pass']}:{result.get('group') or result['id']}", []).append(result)

    def spread(rows, key):
        values = [row[key] for row in rows if row.get(key) is not None]
        if not values:
            return None
        return {"median": round(statistics.median(values), 1), "p90": round(percentile(values, 90), 1),
                "min": round(min(values), 1), "n": len(values)}

    keys = ("total_ms", "ttft_ms", "gen_tps", "gpu_ms", "copy_ms", "render_ms", "gen_tokens", "steps", "new_tokens", "cached_tokens", "prompt_tokens")
    summary = {
        "model": str(engine.path), "spec": str(args.spec), "thread": threading.current_thread().name,
        "passes": passes, "force_tokens": args.force_tokens, "thinking": args.thinking, "wired": args.wired,
        **{k: (round(v, 3) if isinstance(v, float) else v) for k, v in engine.stats.items()},
        "warmup_ms": warm, "requests": len(results), "gpu_probe_ms": [probe_before, probe_after],
        "mx_peak_bytes": peak, "mx_active_bytes": mx.get_active_memory(), "mx_cache_bytes": mx.get_cache_memory(),
        "process": memory(),
        "generation_prompt_tail": engine.prompt_text(requests[0])[-160:],
        "groups": {name: {key: spread(rows, key) for key in keys} for name, rows in groups.items()},
    }
    if args.summary:
        Path(args.summary).write_text(json.dumps(summary, indent=1))
    if not args.quiet:
        print(json.dumps({k: v for k, v in summary.items() if k != "groups"}, indent=1), file=sys.stderr)
    for name, group in summary["groups"].items():
        t, f, g = group["total_ms"], group["ttft_ms"], group["gen_tps"]
        print(f"  {name:<16} total {t['median']:>7.1f} ms (p90 {t['p90']:>7.1f})  first token {f['median']:>6.1f} ms  "
              f"{group['gen_tokens']['median']:>5.0f} tokens out  {g['median'] if g else 0:>6.1f} tok/s  "
              f"prompt {group['prompt_tokens']['median']:.0f} = {group['cached_tokens']['median']:.0f} cached + {group['new_tokens']['median']:.0f} new",
              file=sys.stderr)
    return summary


def serve(args):
    """--serve: keep the model loaded; one JSON request per line on standard input, one JSON result per line on
    standard output, written as soon as it is done. The first output line is {"event": "ready", ...}."""
    engine = Engine(resolve_model(args.model), wired=args.wired)
    engine.reuse_detokenizer = not args.fresh_detokenizer
    engine.load()
    engine.set_spec(load_spec(args.spec), thinking=args.thinking)
    engine.trace = args.trace
    if args.lookup:
        engine.lookup = True
    warm = [engine.run({"id": "warm-up", "text": "okay so um this is just a short warm up sentence"})["total_ms"] for _ in range(args.warmup)]
    ready = {"event": "ready", "model": str(engine.path), "prefix_tokens": len(engine.prefix), "warmup_ms": warm}
    ready.update({k: (round(v, 3) if isinstance(v, float) else v) for k, v in engine.stats.items()})
    print(json.dumps(ready), flush=True)
    for line in sys.stdin:
        if not line.strip():
            continue
        try:
            result = engine.run(json.loads(line), max_tokens=args.max_tokens)
        except Exception as problem:  # a bad request must not end the session
            result = {"error": repr(problem)[:300]}
        print(json.dumps(result, ensure_ascii=False), flush=True)


def main():
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("--model", required=True, help="key in models.json or path to a snapshot folder")
    parser.add_argument("--spec", required=True)
    parser.add_argument("--requests", help="JSONL file of requests (not with --serve)")
    parser.add_argument("--out", help="JSONL file for the results (not with --serve)")
    parser.add_argument("--serve", action="store_true", help="requests on standard input, results on standard output, model stays loaded")
    parser.add_argument("--summary")
    parser.add_argument("--repeat", type=int, default=1)
    parser.add_argument("--warmup", type=int, default=1)
    parser.add_argument("--passes", default="natural", help="comma list of natural, forced, nocache, lookup")
    parser.add_argument("--interleave", action="store_true", help="with several passes: run each request through all passes before the next request (default: pass after pass)")
    parser.add_argument("--lookup", action="store_true", help="prompt-lookup decoding for natural passes and for --serve (several tokens per model call where the answer copies the transcript)")
    parser.add_argument("--force-tokens", default="same", help="for the forced pass: 'same' or a number of tokens")
    parser.add_argument("--max-tokens", type=int)
    parser.add_argument("--thinking", choices=["off", "on"], default="off")
    parser.add_argument("--wired", choices=["auto", "off"], default="auto")
    parser.add_argument("--probe", action="store_true", help="time a fixed GPU job before and after (load gauge)")
    parser.add_argument("--gauge", action="store_true", help="per request: GPU time it consumed (gpu_ms) and that GPU job timed before and after it (probe_ms)")
    parser.add_argument("--trace", action="store_true", help="record the spread of the time between tokens (adds gap_ms)")
    parser.add_argument("--fresh-detokenizer", action="store_true", help="build a new detokenizer per request like mlx_lm.stream_generate (slower; for comparison)")
    parser.add_argument("--quiet", action="store_true")
    parser.add_argument("--thread", action="store_true", help="run the session in a worker thread; the main thread only waits")
    parser.add_argument("--normal-exit", action="store_true", help="leave through the interpreter instead of os._exit")
    args = parser.parse_args()
    if args.force_tokens != "same":
        args.force_tokens = int(args.force_tokens)
    if not args.serve and not (args.requests and args.out):
        parser.error("--requests and --out are required (or use --serve)")
    job = serve if args.serve else session

    code = 0
    if args.thread:
        box = {}

        def work():
            try:
                job(args)
            except BaseException as problem:  # report from the worker, fail the process
                box["problem"] = problem

        worker = threading.Thread(target=work, name="mlx-worker")
        worker.start()
        while worker.is_alive():
            time.sleep(0.05)
        if "problem" in box:
            print(f"worker failed: {box['problem']!r}", file=sys.stderr)
            code = 1
    else:
        job(args)
    sys.stdout.flush()
    sys.stderr.flush()
    if args.normal_exit:
        return code
    os._exit(code)


if __name__ == "__main__":
    sys.exit(main())
