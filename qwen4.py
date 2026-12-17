"""Qwen 4 for Hark's clean-up and commands: asks a local MTPLX server, and keeps one running.

    engine = Engine("models/qwen4-mtplx/pack")          # returns at once; the model loads in its own process
    engine.add_spec("clean", spec)
    engine.run("clean", {"text": "..."}, deadline=1.5)  # {"output", "finish"}; finish is "loading" until the model is up

The model (Qwen4-35B-A3B, about 25 GB in memory) lives in a separate process: MTPLX's server, started through
qwen4_server.py with the Python environment in mtplx/. It listens on the loopback address only, wants a key
that only this user can read, cannot reach the network (qwen4_guard.py), keeps nothing that was dictated on
disk, and stops by itself half a minute after the last Hark process has gone.

Powered by MTPLX (https://github.com/youssofal/mtplx).
"""
import http.client
import json
import math
import os
import re
import signal
import socket
import subprocess
import threading
import time
from pathlib import Path

HERE = Path(__file__).resolve().parent
HOME = Path(os.environ.get("HARK_HOME") or HERE)
RUNTIME = HOME / "mtplx"                                 # MTPLX's source, its Python environment, its engine module
STATE = Path(os.environ.get("HARK_QWEN4_STATE") or Path.home() / "Library/Application Support/Hark/qwen4")
LOG = Path(os.environ.get("HARK_QWEN4_LOG") or Path.home() / "Library/Logs/Hark/qwen4-server.log")
PORT = int(os.environ.get("HARK_QWEN4_PORT") or 47631)
NAME = "Qwen 4 (35B-A3B)"
CREDIT = "Powered by MTPLX, https://github.com/youssofal/mtplx"
SESSION = os.environ.get("HARK_QWEN4_SESSION") or "hark"    # the server keeps one evaluated prompt per (session, job)
PLACEHOLDER = re.compile(r"\{\{\s*(\w+)\s*\}\}")
OPTIONAL = re.compile(r"\[\[(.*?)\]\]", re.DOTALL)
PIECE = re.compile(r"\[\[(.*?)\]\]|\{\{\s*(\w+)\s*\}\}", re.DOTALL)
BLOCK = 256                                              # tokens: the server restores an evaluated prompt at multiples of this only
CONTROL = re.compile(r"<\|")                             # how the model's own control marks begin (<|im_end|>): never taken from a document
FINAL = re.compile(r"""[.?!]["'\u201d\u2019)\]]*$""")     # the end of a sentence, with a closing quote or bracket after it or not
HESITATION = frozenset("um umm uh uhh uhm erm hmm".split())    # sounds that clean-up always takes out
SEVERAL = re.compile(r"(?:[.?!]{2}|\u2026)\W*$")           # a dictation that ends "...", "?!" or "…": so may its answer, mark by mark


def is_pack(folder):
    """True for a folder that holds a model in MTPLX's format."""
    return (Path(folder) / "mtplx_runtime.json").is_file()


def problem(pack):
    """Why Qwen 4 cannot be used from this folder, or "" when everything it needs is in place (nothing is loaded
    or started to find out)."""
    pack = Path(pack)
    for name in ("config.json", "mtplx_runtime.json", "ngram-table.safetensors", "tokenizer-compat/tokenizer.json"):
        if not (pack / name).is_file():
            return f"the model folder is incomplete ({name} is missing)"
    if not any(pack.glob("model-*.safetensors")):
        return "the model folder holds no weights (model-*.safetensors)"
    if not (RUNTIME / "venv/bin/python").exists():
        return f"MTPLX's Python environment is missing ({RUNTIME / 'venv'})"
    if not (RUNTIME / "src/mtplx/__init__.py").is_file():
        return f"MTPLX's source is missing ({RUNTIME / 'src'})"
    if not any((RUNTIME / "src/native/build").glob("*/_engine*.so")):
        return "MTPLX's engine module is not built (mtplx/build_engine.sh)"
    if not any((RUNTIME / "venv/lib").glob("python*/site-packages/hark_guard.py")):
        return "the offline guard is not installed in MTPLX's Python environment"
    if not (HERE / "qwen4_server.py").is_file():
        return "qwen4_server.py is not beside qwen4.py"
    return ""


def render(template, fields):
    """{{name}} is replaced by that field; a [[...]] block disappears when a field it names is empty."""
    def value(name):
        found = fields.get(name)
        return "" if found is None else str(found)

    def piece(match):                                    # in one pass: a field's own text is never read as a template
        if match.group(2):
            return value(match.group(2))
        names = PLACEHOLDER.findall(match.group(1))
        return "" if any(not value(name) for name in names) else PLACEHOLDER.sub(lambda m: value(m.group(1)), match.group(1))

    return PIECE.sub(piece, template)


def tokens(text):
    """About how many tokens a text is, on the generous side (the server counts exactly; this only sizes a limit)."""
    plain = sum(1 for character in text if character.isascii())
    return math.ceil(plain / 3.0 + (len(text) - plain) * 1.2)


def plain(word):
    """A word's letters and digits, in lower case."""
    return "".join(character for character in word if character.isalnum()).casefold()


def complete(said, sofar):
    """True when `sofar`, a clean-up answer as far as it has arrived, is clearly the whole answer to the dictation
    `said`, so that nobody has to wait for the server to say that it is finished. All of this must hold:

      * it ends with . ? or ! (a closing quote or bracket may follow), and no quote or bracket in it is left open;
      * its last word is the last word that was said (letters and digits only, capitals aside);
      * it has at least as many words as were said, not counting what clean-up takes out anyway: um / uh sounds,
        and a word said twice in a row (but not the last word: see below).

    Strict on purpose: an answer that left out more than that, turned "four" into "4" at the end, or ends without
    a mark is not recognised, and is then read to its end as before; so is every answer to a dictation that itself
    ends in more than one mark ("wait..."), whose first mark is not yet its end."""
    sofar = sofar.rstrip()
    if not FINAL.search(sofar) or sofar.count('"') % 2 or SEVERAL.search(said):
        return False
    if any(sofar.count(left) != sofar.count(right) for left, right in ("()", "[]", "\u201c\u201d")):
        return False
    spoken = [word for word in map(plain, said.split()) if word]
    written = [word for word in map(plain, sofar.split()) if word]
    if not spoken or not written or written[-1] != spoken[-1]:
        return False
    end = len(spoken) - 1                                # the last word said twice may be meant, and written "No. No.": then
    while end and spoken[end - 1] == spoken[end]:        # the answer has that word at the end of a sentence before its own
        end -= 1                                         # end, so a repetition there is counted as words still to come
    spare = sum(1 for index, word in enumerate(spoken[:end + 1]) if word in HESITATION or (index and word == spoken[index - 1]))
    return len(written) >= len(spoken) - spare


class Busy(ConnectionError):
    """The server is still answering an earlier request of the same session; a moment later it will take this one."""


class Dropped(ConnectionError):
    """A context that was being read ahead is not wanted any more (Engine.cancel)."""


class Counter:
    """Counts tokens as the server does, with the tokenizer file of the model pack. That takes the `tokenizers`
    library, which Hark's Python has for its small model; without it (or the file) nothing is counted, and a
    context is then sized by estimate and not padded to a block edge: slower by some 0.1 s, otherwise the same."""

    def __init__(self, pack):
        self.tokenizer = None
        try:
            import tokenizers
            self.tokenizer = tokenizers.Tokenizer.from_file(str(Path(pack) / "tokenizer-compat/tokenizer.json"))
        except Exception:                                # not installed, no such file, a format it does not read
            pass

    def __call__(self, text):
        return len(self.tokenizer.encode(text, add_special_tokens=False).ids) if self.tokenizer is not None else None


class Ahead:
    """A context on its way to the server ahead of its dictation (Engine.prepare): the block of text that will
    open the request, and how far the server is with reading it."""

    def __init__(self):
        self.block = ""                                  # the context as the request will carry it; "" when there is none to send
        self.tokens = 0                                  # its size, as the server counts (by estimate without a Counter)
        self.edge = None                                 # how many tokens of the request the server should then have at hand
        self.ok = False                                  # the server has read it
        self.cancelled = False
        self.ms = None                                   # how long the server took
        self.link = None                                 # the connection it is being sent through, while it is
        self.cached = None                               # how much of the request the server had at hand before it read this
        self.started = None                              # when it was sent off, and about how many seconds the server
        self.expect = 0.0                                # then needs (measured: 0.4 s for 500 tokens, 0.9 s for 2,000)
        self.done = threading.Event()                    # set when the reading has ended, well or not

    def left(self):
        """About how many seconds until the server has read it (0 when it has, or when it was never sent)."""
        if self.done.is_set() or self.started is None:
            return 0.0
        return max(0.0, self.started + self.expect - time.monotonic())


def alive(pid):
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except OSError:
        return True
    return True


class Prompt:
    """One job's prompt: the fixed part (instructions and examples, which the server keeps evaluated) and the
    way a request is written after it. Same file format as the prompts of the small model."""

    def __init__(self, spec):
        self.static = dict(spec.get("static") or {})
        self.defaults = dict(spec.get("defaults") or {})
        self.template = spec.get("template") or "{{text}}"
        self.limit = {"factor": 1.5, "extra": 48, "limit": 2048}
        if isinstance(spec.get("max_tokens"), dict):
            self.limit.update(spec["max_tokens"])
        elif spec.get("max_tokens"):
            self.limit = {"factor": 0, "extra": int(spec["max_tokens"]), "limit": int(spec["max_tokens"])}
        system = render(spec.get("system") or "", self.static).strip()
        shots = []
        for shot in spec.get("shots") or []:
            if "user" in shot:
                shots.append((render(shot["user"], self.static), shot["assistant"]))
            else:
                shots.append((render(self.template, self.fields(shot)), shot["output"]))
        if spec.get("shots_in") == "system":
            # The examples go inside the system message. MTPLX keeps a restore point at the end of a system
            # message of 2,048 tokens or more, in every request's cache entry, so each request then re-reads only
            # its own text. Examples given as turns are re-read in full once a few long requests have passed.
            head = spec.get("shots_head") or "Examples. Each shows a record and the exact reply to it."
            system += "\n\n" + head + "\n\n" + "\n\n".join(f"<record>\n{user}\n</record>\n<reply>\n{reply}\n</reply>" for user, reply in shots)
            shots = []
        self.head = [{"role": "system", "content": system}] if system else []
        for user, reply in shots:
            self.head += [{"role": "user", "content": user}, {"role": "assistant", "content": reply}]
        self.reference = dict(spec.get("context") or {})  # how the text around the cursor is shown; {}: this prompt takes none
        marks = "|".join(sorted(set(re.findall(r"</(\w+)>", self.reference.get("template", "")))))
        self.marks = re.compile(rf"</?(?:{marks})>") if marks else None

    def fields(self, request):
        merged = {**self.static, **self.defaults}
        merged.update({key: value for key, value in request.items() if value is not None})
        return merged

    def messages(self, request):
        return self.head + [{"role": "user", "content": render(self.template, self.fields(request))}]

    def context(self, parts, count=None, base=None, margin=16):
        """(block, tokens): the text around the cursor as the request shows it to the model, in front of
        everything else of the request, so that the server can read it before the dictation exists. `parts` are
        the texts by the names the template uses (before, selected, after, screen); ("", 0) when all are empty.

        A document can hold anything. What could be taken for the end of the block or for one of the model's own
        control marks is taken out of it; that it is data and never a request is said in the template.

        The block is kept within the template's token limit (the far end of each part goes first: the oldest
        text before the cursor, then the latest after it, then the middle of the selection). With `count`
        (a Counter) and `base` (the tokens of a request beyond its user message) it is then padded with the
        template's filler so that it ends `margin` tokens past a multiple of BLOCK: the server restores an
        evaluated prompt at those multiples only, and without the padding the request reads again whatever
        stands between the last one and the dictation, a millisecond a token."""
        template = self.reference.get("template")
        if not template:
            return "", 0

        def tidy(value):
            value = CONTROL.sub("< |", str(value or "").replace("\r\n", "\n").replace("\r", "\n").replace("\x00", ""))
            return (self.marks.sub("", value) if self.marks else value).strip("\n")
        parts = {name: tidy(value) for name, value in parts.items()}
        if not any(value.strip() for value in parts.values()):
            return "", 0
        exact = count is not None and count("a") is not None
        size = count if exact else tokens
        limit = int(self.reference.get("tokens") or 2304)
        made = render(template, parts)
        for _ in range(8):
            over = size(made) - limit
            if over <= 0:
                break
            name = next((name for name in ("before", "screen", "after", "selected") if len(parts.get(name) or "") > 40), None)
            if name is None:
                return "", 0
            value = parts[name]
            cut = min(len(value) - 20, int(over * len(value) / max(1, size(value)) * 1.03) + 8)
            if name in ("before", "screen"):             # the oldest goes; then on to the next word
                value = value[cut:]
                value = value[value.find(" ") + 1:] if 0 <= value.find(" ") < 30 else value
            elif name == "after":
                value = value[:len(value) - cut]
                value = value[:value.rfind(" ")] if len(value) - value.rfind(" ") < 30 and " " in value else value
            else:
                keep = len(value) - cut - 5
                value = value[:keep * 3 // 5].rstrip() + " [...] " + value[len(value) - keep * 2 // 5:].lstrip()
            parts[name] = value
            made = render(template, parts)
        else:
            return "", 0
        filler = self.reference.get("filler")
        if exact and base is not None and filler:
            units = 0
            for _ in range(4):                           # the filler counts one token a piece or near it: this settles at once
                short = (margin - base - size(made)) % BLOCK
                if not short:
                    break
                units = (units + short) % BLOCK
                made = render(template, {**parts, "filler": filler * units})
        return made, size(made)

    def cap(self, request):
        return min(self.limit["limit"], int(self.limit["factor"] * tokens(str(request.get("text") or ""))) + self.limit["extra"])


class Server:
    """The process that holds the model: found when one is running, started when not."""

    def __init__(self, pack, *, log=None):
        self.pack = Path(pack)
        self.log = log or (lambda message: None)
        self.port = PORT
        self.key_file, self.owners_file, self.pid_file = STATE / "key", STATE / "owners", STATE / "server.pid"
        self.process = None                              # the server, when this process started it

    def headers(self):
        try:
            key = self.key_file.read_text().strip()
        except OSError:
            key = ""
        return {"Authorization": f"Bearer {key}", "Content-Type": "application/json"}

    def state(self):
        """"ready", "loading" (the server process is there and not answering yet), "down", or "foreign"
        (something answers on the port that is not our server)."""
        link = http.client.HTTPConnection("127.0.0.1", self.port, timeout=1.5)
        try:
            link.request("GET", "/health", headers=self.headers())
            answer = link.getresponse()
            body = answer.read()
        except OSError:
            return "loading" if self.running() else "down"
        finally:
            link.close()
        if answer.status == 200:
            try:
                return "ready" if json.loads(body).get("ok") else "loading"
            except (ValueError, AttributeError):
                return "foreign"
        return "loading" if answer.status == 503 and self.running() else "foreign"

    def pid(self):
        if self.process is not None:
            return self.process.pid if self.process.poll() is None else 0
        try:
            return int(self.pid_file.read_text().split()[0])
        except (OSError, ValueError, IndexError):
            return 0

    def running(self):
        pid = self.pid()
        return pid > 1 and alive(pid)

    def register(self, present=True):
        """Puts this process on (or takes it off) the list of processes the server lives for."""
        STATE.mkdir(parents=True, exist_ok=True)
        os.chmod(STATE, 0o700)
        try:
            listed = {int(word) for word in self.owners_file.read_text().split() if word.isdigit()}
        except OSError:
            listed = set()
        wanted = {pid for pid in listed if pid != os.getpid() and alive(pid)} | ({os.getpid()} if present else set())
        if wanted != listed or not self.owners_file.exists():
            spare = self.owners_file.with_name(f"owners.{os.getpid()}")
            spare.write_text("".join(f"{pid}\n" for pid in sorted(wanted)))
            os.replace(spare, self.owners_file)

    def start(self):
        why = problem(self.pack)
        if why:
            raise RuntimeError(why)
        self.register()
        LOG.parent.mkdir(parents=True, exist_ok=True)
        output = os.open(LOG, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)    # a fresh log per start; it names the key, so 0600
        try:
            command = [str(RUNTIME / "venv/bin/python"), "-I", str(HERE / "qwen4_server.py"), "--pack", str(self.pack),
                       "--port", str(self.port), "--key-file", str(self.key_file), "--state", str(STATE / "home"),
                       "--owners", str(self.owners_file)]
            environment = {"PATH": "/usr/bin:/bin:/usr/sbin:/sbin", "LANG": "en_US.UTF-8",
                           **{name: os.environ[name] for name in ("TMPDIR", "USER", "LOGNAME") if name in os.environ}}
            self.process = subprocess.Popen(command, stdin=subprocess.DEVNULL, stdout=output, stderr=subprocess.STDOUT,
                                            cwd=str(STATE), env=environment, start_new_session=True)
        finally:
            os.close(output)
        self.pid_file.write_text(f"{self.process.pid}\n")

    def stop(self):
        """Ends the server now (otherwise it ends by itself once no Hark process is left)."""
        pid = self.pid()
        if pid > 1 and alive(pid):
            os.kill(pid, signal.SIGTERM)
            for _ in range(50):
                if not alive(pid) or (self.process is not None and self.process.poll() is not None):
                    break
                time.sleep(0.1)
            else:
                os.kill(pid, signal.SIGKILL)
        if self.process is not None:
            self.process.wait(timeout=10)
            self.process = None

    def tail(self, lines=6):
        """The end of the server's own log, for an error message."""
        try:
            with open(LOG, "rb") as file:
                file.seek(max(0, os.path.getsize(LOG) - 6000))
                text = file.read().decode("utf-8", "replace")
        except OSError:
            return ""
        kept = [line.strip()[:200] for line in text.splitlines() if line.strip() and "api_key" not in line.lower() and "api key" not in line.lower()]
        return " | ".join(kept[-lines:])


class Engine:
    PATIENCE = 300.0        # seconds a start may take before it counts as failed (a first start takes about 90)
    TRIES = 3               # starts in a row that may fail before the engine gives up until asked again
    Ahead = Ahead
    EARLY = ("clean",)      # jobs whose answer is the request's text again, tidied: its end can be recognised (complete)
    MARGIN = 16             # tokens past a block edge at which a context ends: more than what the chat format puts after a user
                            # message (the count that is known includes those), so that the edge lies inside the context

    def __init__(self, pack, *, log=None):
        self.log = log or (lambda message: None)
        self.server = Server(pack, log=self.log)
        self.prompts = {}
        self.fresh = set()                               # prompts the server has not evaluated yet
        self.link = None
        self.turn = threading.Lock()                     # one request at a time from this process
        self.count = None                                # counts tokens as the server does (Counter), once there is time to load it
        self.base = {}                                   # per prompt: the tokens of a request beyond its user message, as the server counted
        self.margin = self.MARGIN
        self.reading = None                              # the context being read ahead right now (Ahead)
        self.read = 0.0                                  # when a context was last sent ahead
        self.up = False
        self.why = "starting"
        self.closed = False
        self.wake = threading.Event()
        self.ready = threading.Event()
        self.server.register()
        self.minder = threading.Thread(target=self.mind, daemon=True, name="hark-qwen4")
        self.minder.start()

    # ------------------------------------------------------------------ the server's keeper (its own thread)

    def mind(self):
        failures, since = 0, time.monotonic()
        while not self.closed:
            try:
                state = self.server.state()
                if state == "ready":
                    failures = 0
                    if not self.up:
                        self.up, self.why = True, ""
                        self.ready.set()
                        self.log(f"{NAME} is ready ({time.monotonic() - since:.0f} s). {CREDIT}")
                    self.prime()
                else:
                    if self.up:
                        self.log(f"{NAME}: the server stopped answering")
                        since = time.monotonic()
                    self.up = False
                    self.ready.clear()
                    self.fresh = set(self.prompts)
                    if state == "foreign":
                        self.why = f"port {self.server.port} is in use by something else"
                    elif state == "loading":
                        if time.monotonic() - since > self.PATIENCE:
                            self.log(f"{NAME}: no answer {self.PATIENCE:.0f} s after its start; starting over. {self.server.tail()}")
                            self.server.stop()
                        else:
                            self.why = "loading (about a minute and a half)"
                    elif failures >= self.TRIES:
                        self.why = "its server does not start (see qwen4-server.log)"
                    else:
                        if failures or self.server.process is not None:
                            self.log(f"{NAME}: its server ended. {self.server.tail()}")
                        failures += 1
                        since = time.monotonic()
                        self.why = "loading (about a minute and a half)"
                        self.server.start()
                        self.log(f"{NAME}: starting its server (pid {self.server.process.pid}); the model takes about a minute and a half to load")
                self.server.register()
            except Exception as trouble:                 # the keeper must outlive any single failure
                self.why = str(trouble)
                self.log(f"{NAME}: {trouble}")
                failures += 1
            self.wake.wait(5.0 if self.up or failures >= self.TRIES else 1.0)
            self.wake.clear()

    def prime(self):
        """Has the server evaluate each prompt's fixed part once, so that no dictation waits for it."""
        if self.count is None:
            self.count = Counter(self.server.pack)
        for name in sorted(self.fresh):
            try:
                messages = self.prompts[name].messages({"text": "ok"})
                usage = self.chat(messages, 1, 60.0, session=f"{SESSION}-{name}")[2]
                self.measure(name, messages[-1]["content"], usage)
                self.fresh.discard(name)
            except (OSError, ValueError, http.client.HTTPException):
                return

    # ------------------------------------------------------------------ requests

    def add_spec(self, name, spec):
        self.prompts[name] = Prompt(spec)
        self.fresh.add(name)
        self.wake.set()

    def measure(self, name, content, usage):
        """Learns from a request's token count what a request of this prompt has beyond its user message."""
        total, own = (usage or {}).get("prompt_tokens"), self.count(content) if self.count is not None else None
        if isinstance(total, int) and own is not None:
            self.base[name] = total - own

    def prepare(self, name, parts, deadline=3.0, ahead=None):
        """Has the server read the text around the cursor now, while the dictation is still being spoken: a
        request that ends where the context ends, for one token. The dictation's own request, which begins with
        the same block (run, with this Ahead), then finds it evaluated and pays for the dictation only.
        Returns the Ahead, filled in; its `ok` says whether the server has the block at hand."""
        ahead = ahead or Ahead()
        prompt = self.prompts.get(name)
        try:
            if not self.up or prompt is None or ahead.cancelled:
                return ahead
            ahead.block, ahead.tokens = prompt.context(parts, self.count, self.base.get(name), self.margin)
            if not ahead.block:
                return ahead
            if self.count is not None and name in self.base and self.count(ahead.block) is not None:
                ahead.edge = self.base[name] + ahead.tokens - self.margin
            start = time.monotonic()
            self.reading, self.read = ahead, start
            ahead.started, ahead.expect = start, 0.3 + 0.0003 * ahead.tokens
            try:
                usage = self.chat(prompt.head + [{"role": "user", "content": ahead.block}], 1, deadline,
                                  session=f"{SESSION}-{name}", ahead=ahead)[2]
                ahead.ok = not ahead.cancelled and isinstance(usage.get("prompt_tokens"), int)
                ahead.cached = (usage.get("prompt_tokens_details") or {}).get("cached_tokens")
                if ahead.ok:
                    self.measure(name, ahead.block, usage)
            except (OSError, ValueError, http.client.HTTPException):
                pass                                     # too slow, dropped, or the server is gone: the dictation goes without
            ahead.ms = round((time.monotonic() - start) * 1000)
            return ahead
        finally:
            if self.reading is ahead:
                self.reading = None
            ahead.done.set()

    def cancel(self, ahead):
        """Stops a context that is still being read ahead: its connection is shut, which wakes the thread that
        waits on it and makes the server drop the request. The Ahead then never becomes `ok`."""
        ahead.cancelled = True
        sock = getattr(getattr(ahead, "link", None), "sock", None)
        if sock is not None and not ahead.done.is_set():
            try:
                sock.shutdown(socket.SHUT_RDWR)
            except OSError:
                pass

    def chat(self, messages, cap, deadline, session="hark", said=None, ahead=None):
        """One request, streamed. Returns (text, finish reason, usage). Raises TimeoutError past the deadline:
        the connection is closed then, which makes the server drop the request. `session` names the job to the
        server: requests of one session share what the server keeps evaluated of their common prompt, and the
        server takes one request of a session at a time, so a request that finds it busy (this process's own
        warm-up, a second Hark process, or the end of an answer that was accepted early) waits its turn.
        `said` is the dictation, when the answer is its clean-up: see request. `ahead` marks a context read
        ahead of its dictation (prepare), which gives way as soon as it is cancelled."""
        end = time.monotonic() + deadline
        if not self.turn.acquire(timeout=max(0.0, deadline)):
            raise TimeoutError("deadline")
        try:
            while True:
                if ahead is not None and ahead.cancelled:
                    raise Dropped("cancelled")
                try:
                    return self.request(messages, cap, max(0.05, end - time.monotonic()), session, said, ahead)
                except Busy:
                    if time.monotonic() + 0.02 >= end:
                        raise TimeoutError("deadline") from None
                    time.sleep(0.02)
        finally:
            self.turn.release()

    def request(self, messages, cap, deadline, session, said=None, ahead=None):
        """Each request has a connection of its own: the server closes one that sat unused for five seconds, and a
        request sent down such a connection is lost (the next dictation after any pause was, before this).

        The server says that an answer is finished some 50 ms after its last word has arrived. With `said` (the
        dictation that the answer is the clean-up of) the answer is taken as soon as its text is clearly whole
        (complete), as a normal "stop"; the connection is closed, as it is past the deadline, and the server
        drops what was left of the request. The token counts then come from the server's progress note, which
        is ahead of the text; without that note nothing is taken early."""
        end = time.monotonic() + deadline
        body = json.dumps({"model": "qwen4", "messages": messages, "temperature": 0, "max_tokens": int(cap),
                           "enable_thinking": False, "stream": True, "stream_options": {"include_usage": True}})
        headers = {**self.server.headers(), "X-MTPLX-Session-Id": session}
        link = http.client.HTTPConnection("127.0.0.1", self.server.port, timeout=max(0.05, min(deadline, 5.0)))
        self.link = link                                 # close() ends a request in flight through this
        try:
            if ahead is not None:
                link.connect()
                ahead.link = link                        # cancel() ends this request through it
                if ahead.cancelled:
                    raise Dropped("cancelled")
            link.request("POST", "/v1/chat/completions", body=body, headers=headers)
            link.sock.settimeout(max(0.05, end - time.monotonic()))
            answer = link.getresponse()
            if answer.status != 200:
                detail = answer.read(2000).decode("utf-8", "replace")
                raise (Busy if answer.status == 409 else ConnectionError)(f"the server answered {answer.status}: {detail[:300]}")
            pieces, finish, usage, first, progress = [], "", {}, None, {}
            while True:
                left = end - time.monotonic()
                if left <= 0:
                    raise TimeoutError("deadline")
                link.sock.settimeout(left)
                line = answer.readline()
                if not line:
                    break
                if not line.startswith(b"data:"):
                    continue
                data = line[5:].strip()
                if data == b"[DONE]":
                    break
                event = json.loads(data)
                if event.get("error"):                   # a refusal arrives inside the stream
                    detail = json.dumps(event["error"])[:300]
                    raise (Busy if "in flight" in detail else ConnectionError)(f"the server answered: {detail}")
                usage = event.get("usage") or usage
                progress = event.get("mtplx_progress") or progress
                grown = False
                for choice in event.get("choices") or ():
                    piece = (choice.get("delta") or {}).get("content")
                    if piece:
                        first = first or time.monotonic()
                        pieces.append(piece)
                        grown = True
                    finish = choice.get("finish_reason") or finish
                if grown and said and not finish and not usage and complete(said, "".join(pieces)):
                    kept, read = progress.get("cached_tokens"), progress.get("new_prefill_tokens")
                    if isinstance(kept, int) and isinstance(read, int):    # what run() needs to know about the prompt
                        usage = {"prompt_tokens": kept + read, "prompt_tokens_details": {"cached_tokens": kept}}
                        finish = "stop"
                        break
        finally:
            self.link = None
            if ahead is not None:
                ahead.link = None
            link.close()                                 # also what makes the server drop a request that ran out of time,
                                                         # or one whose answer was whole before the server said so
        return "".join(pieces), finish, {**usage, "first_ms": round((first - end + deadline) * 1000) if first else None}

    def run(self, name, request, *, deadline=None, max_tokens=None, ahead=None, **unused):
        """{"output", "finish", ...}: finish is "stop" for a complete answer, "length" when the limit cut it,
        "deadline" when it took too long, "loading" while the model is not up, "error" otherwise. With `ahead`
        (a context that prepare() had the server read) the request begins with that context's block."""
        prompt = self.prompts[name]
        block = ahead.block if ahead is not None and ahead.ok else ""
        request = {**request, "context": block}
        if not self.up:
            self.wake.set()
            return {"output": "", "finish": "loading", "why": self.why}
        start = time.monotonic()
        said = str(request.get("text") or "") if name in self.EARLY else None
        try:
            text, finish, usage = self.chat(prompt.messages(request), max_tokens or prompt.cap(request), deadline or 60.0,
                                            session=f"{SESSION}-{name}", said=said)
        except TimeoutError:
            if block:
                self.fresh.add(name)                     # (see below: after a context the fixed part is evaluated again)
                self.wake.set()
            return {"output": "", "finish": "deadline", "ms": round((time.monotonic() - start) * 1000)}
        except (OSError, ValueError, http.client.HTTPException) as trouble:
            self.wake.set()                              # the keeper finds out what happened to the server
            return {"output": "", "finish": "error", "why": str(trouble), "ms": round((time.monotonic() - start) * 1000)}
        cached = (usage.get("prompt_tokens_details") or {}).get("cached_tokens")
        if block and cached is not None and ahead.edge is not None and ahead.edge % BLOCK == 0 and cached == ahead.edge - BLOCK:
            self.margin = min(self.margin + 16, 96)      # the edge lay just past the context's end: the chat format puts more
                                                         # after a user message than MARGIN allows for
        if block or cached is not None and (usage.get("prompt_tokens") or 0) - cached > 600:
            self.fresh.add(name)                         # the server had let go of this prompt (it does when memory is
            self.wake.set()                              # short): have it evaluated again, for the next request. And it
                                                         # lets go of it after every request with a context: the few restore
                                                         # points it keeps then all lie in that context (measured: the next
                                                         # request without one read all 1,850 tokens again, 0.5 s more)
        return {"output": text.strip(), "finish": finish if finish in ("stop", "length") else finish or "error",
                "ms": round((time.monotonic() - start) * 1000), "gen_tokens": usage.get("completion_tokens"),
                "prompt_tokens": usage.get("prompt_tokens"),
                "cached_tokens": (usage.get("prompt_tokens_details") or {}).get("cached_tokens"), "first_ms": usage.get("first_ms")}

    def warm(self):
        """After a pause: one token's worth of work, so that the GPU has the model at hand again."""
        if self.reading is not None or time.monotonic() - self.read < 5.0:
            return                                       # a context is being read ahead, or just was: the model is at hand
        if self.up and "clean" in self.prompts:
            try:
                self.chat(self.prompts["clean"].messages({"text": "ok"}), 1, 5.0, session=f"{SESSION}-clean")
            except (OSError, ValueError, http.client.HTTPException):
                pass

    def wait(self, seconds):
        """True once the model answers; False if it does not within that many seconds."""
        return self.ready.wait(seconds)

    @property
    def label(self):
        return f"{NAME} · Powered by MTPLX" if self.up else f"{NAME}: {self.why}"

    def close(self, stop=False):
        """Takes this process off the server's list; the server ends by itself half a minute after the last one
        (or at once with stop=True)."""
        self.closed = True
        self.wake.set()
        link = self.link
        if link is not None:
            link.close()
        try:
            self.server.register(present=False)
            if stop:
                self.server.stop()
        except OSError:
            pass
