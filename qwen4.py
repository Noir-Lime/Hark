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

    def block(match):
        names = PLACEHOLDER.findall(match.group(1))
        return "" if any(not value(name) for name in names) else PLACEHOLDER.sub(lambda m: value(m.group(1)), match.group(1))

    return PLACEHOLDER.sub(lambda m: value(m.group(1)), OPTIONAL.sub(block, template))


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


def alive(pid):
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except OSError:
        return True
    return True


def command(pid):
    """The command line of the process with this number, as ps prints it: "" when the process has ended, or when
    ps could not be asked. The locale makes ps print the letters of a path as they are, whatever Hark was started with."""
    try:
        listing = subprocess.run(["/bin/ps", "-ww", "-o", "command=", "-p", str(pid)], stdin=subprocess.DEVNULL, capture_output=True,
                                 env={"LC_ALL": "en_US.UTF-8"}, timeout=5)
    except (OSError, subprocess.SubprocessError):
        return ""
    return listing.stdout.decode("utf-8", "replace").strip()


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

    def fields(self, request):
        merged = {**self.static, **self.defaults}
        merged.update({key: value for key, value in request.items() if value is not None})
        return merged

    def messages(self, request):
        return self.head + [{"role": "user", "content": render(self.template, self.fields(request))}]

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

    def ours(self, pid):
        """Whether the process with this number, read from the pid file, is this Hark's model server: True, False,
        or None when ps did not say. The file outlives its server (which ends by itself, or with the Mac), and by
        then the number may belong to any other process. The server's command line names this Hark's key file from
        its first moment to its last: after --key-file while qwen4_server.py sets up, after --api-key-file once
        MTPLX's server has taken that process over."""
        line = command(pid)
        return str(self.key_file) in line if line else None

    def running(self):
        pid = self.pid()
        if pid <= 1 or not alive(pid):
            return False
        if self.process is None and self.ours(pid) is False:
            # Some other process has the number by now: no server is running, and the file goes, unless another
            # Hark process has started a server meanwhile and written its number there. (When ps did not say, the
            # number counts as the server's, as it always did: a second server beside a real one would be worse.)
            try:
                if self.pid() == pid:
                    self.pid_file.unlink()
            except OSError:
                pass
            return False
        return True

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
        """Ends the server now (otherwise it ends by itself once no Hark process is left). A number read from the
        pid file is signalled only when ps says that it is the server (ours): never on trust."""
        pid = self.pid()
        if pid > 1 and alive(pid) and (self.process is not None or self.ours(pid)):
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
    EARLY = ("clean",)      # jobs whose answer is the request's text again, tidied: its end can be recognised (complete)

    def __init__(self, pack, *, log=None):
        self.log = log or (lambda message: None)
        self.server = Server(pack, log=self.log)
        self.prompts = {}
        self.fresh = set()                               # prompts the server has not evaluated yet
        self.link = None
        self.turn = threading.Lock()                     # one request at a time from this process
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
        for name in sorted(self.fresh):
            try:
                self.chat(self.prompts[name].messages({"text": "ok"}), 1, 60.0, session=f"{SESSION}-{name}")
                self.fresh.discard(name)
            except (OSError, ValueError, http.client.HTTPException):
                return

    # ------------------------------------------------------------------ requests

    def add_spec(self, name, spec):
        self.prompts[name] = Prompt(spec)
        self.fresh.add(name)
        self.wake.set()

    def chat(self, messages, cap, deadline, session="hark", said=None):
        """One request, streamed. Returns (text, finish reason, usage). Raises TimeoutError past the deadline:
        the connection is closed then, which makes the server drop the request. `session` names the job to the
        server: requests of one session share what the server keeps evaluated of their common prompt, and the
        server takes one request of a session at a time, so a request that finds it busy (this process's own
        warm-up, a second Hark process, or the end of an answer that was accepted early) waits its turn.
        `said` is the dictation, when the answer is its clean-up: see request."""
        end = time.monotonic() + deadline
        if not self.turn.acquire(timeout=max(0.0, deadline)):
            raise TimeoutError("deadline")
        try:
            while True:
                try:
                    return self.request(messages, cap, max(0.05, end - time.monotonic()), session, said)
                except Busy:
                    if time.monotonic() + 0.05 >= end:
                        raise TimeoutError("deadline") from None
                    time.sleep(0.05)
        finally:
            self.turn.release()

    def request(self, messages, cap, deadline, session, said=None):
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
            link.close()                                 # also what makes the server drop a request that ran out of time,
                                                         # or one whose answer was whole before the server said so
        return "".join(pieces), finish, {**usage, "first_ms": round((first - end + deadline) * 1000) if first else None}

    def run(self, name, request, *, deadline=None, max_tokens=None, **unused):
        """{"output", "finish", ...}: finish is "stop" for a complete answer, "length" when the limit cut it,
        "deadline" when it took too long, "loading" while the model is not up, "error" otherwise."""
        prompt = self.prompts[name]
        if not self.up:
            self.wake.set()
            return {"output": "", "finish": "loading", "why": self.why}
        start = time.monotonic()
        said = str(request.get("text") or "") if name in self.EARLY else None
        try:
            text, finish, usage = self.chat(prompt.messages(request), max_tokens or prompt.cap(request), deadline or 60.0,
                                            session=f"{SESSION}-{name}", said=said)
        except TimeoutError:
            return {"output": "", "finish": "deadline", "ms": round((time.monotonic() - start) * 1000)}
        except (OSError, ValueError, http.client.HTTPException) as trouble:
            self.wake.set()                              # the keeper finds out what happened to the server
            return {"output": "", "finish": "error", "why": str(trouble), "ms": round((time.monotonic() - start) * 1000)}
        cached = (usage.get("prompt_tokens_details") or {}).get("cached_tokens")
        if cached is not None and (usage.get("prompt_tokens") or 0) - cached > 600:
            self.fresh.add(name)                         # the server had let go of this prompt (it does when memory is
            self.wake.set()                              # short): have it evaluated again, for the next request
        return {"output": text.strip(), "finish": finish if finish in ("stop", "length") else finish or "error",
                "ms": round((time.monotonic() - start) * 1000), "gen_tokens": usage.get("completion_tokens"),
                "prompt_tokens": usage.get("prompt_tokens"),
                "cached_tokens": (usage.get("prompt_tokens_details") or {}).get("cached_tokens"), "first_ms": usage.get("first_ms")}

    def warm(self):
        """After a pause: one token's worth of work, so that the GPU has the model at hand again."""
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
