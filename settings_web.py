"""Hark's settings page: a small web server inside the running Hark, for the browser on this Mac.

Menu → Settings… starts it (hark.py: open_settings) and opens its address. It serves two things: the
page — the built files in web/dist (Svelte and TypeScript, built with Bun from web/) — and the few
addresses under api/ that the page talks to in JSON: the dictionary, replacements, snippets, the
settings that can change while Hark runs, and the history — with what the user says was really said
in place of an entry, and the recordings that are kept. A change applies to the running Hark at
once and is written to the same files as before; settings_data.py does the reading and writing.

Who can reach it: the server listens on 127.0.0.1 only, on a port the system picks, and every
address begins with a random part that only the browser is told — it is never logged or printed. A
request must name this server in its Host header and must not come from another site's page.
Changes are made by POST only; a POST must be JSON, must carry a second secret that the page was
given with the state, and is limited in size. The server stops with Hark, and by itself after 15
minutes without a request. It serves a few connections at a time; one that does not show the secret
address within seconds is hung up on, and is the first to go when a place is needed.

The server's threads never touch the app: whatever a request reads or changes is handed to the main
thread, the way hark.py does for all work that comes from other threads, and waited for with a limit.
Nothing that the user typed or dictated goes into the log.
"""

import hmac
import json
import re
import secrets
import socket
import socketserver
import sys
import threading
import time
import traceback
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import settings_data
from settings_data import KEY_LIMIT, TERM_LIMIT, VALUE_LIMIT, Refused

IDLE = 15 * 60          # seconds without a request after which the server stops
PATIENCE = 5.0          # seconds a request waits for the main thread
BODY_LIMIT = 64 * 1024  # bytes in what the page posts
PLACES = 16             # connections at a time: more than a browser opens for one page
HEAD = 3.0              # seconds a connection has to ask for something at the secret address
DIST = Path(__file__).resolve().parent / "web" / "dist"  # the built page
NAME = re.compile(r"[A-Za-z0-9._-]+")                    # a file of the built page: a plain name, never a path
KINDS = {".html": "text/html; charset=utf-8", ".js": "text/javascript; charset=utf-8", ".css": "text/css; charset=utf-8",
         ".svg": "image/svg+xml", ".png": "image/png", ".ico": "image/x-icon"}
JSON = "application/json; charset=utf-8"
HEADERS = (             # on every answer: nothing is kept, nothing is told or shown to other sites, the page loads only its own files
    ("Cache-Control", "no-store"),
    ("Referrer-Policy", "no-referrer"),
    ("X-Content-Type-Options", "nosniff"),
    ("X-Frame-Options", "DENY"),
    ("Cross-Origin-Resource-Policy", "same-origin"),
    ("Cross-Origin-Opener-Policy", "same-origin"),
    ("Content-Security-Policy", "default-src 'none'; script-src 'self'; style-src 'self'; img-src 'self' data:; connect-src 'self'; "
                                "media-src blob:; form-action 'none'; base-uri 'none'; frame-ancestors 'none'"),  # (blob: a recording that the page fetched plays from one)
)
READS = ("api/state", "api/history", "api/audio")
CHANGES = ("api/dictionary", "api/replacements", "api/snippets", "api/settings", "api/history")  # (the history is read and changed at one address)
NOUNS = {"replacements": "replacement", "snippets": "snippet"}
NOT_BUILT = ("Hark's settings page has not been built. In the Hark folder, run\n\n    cd web && bun install && bun run build\n\n"
             "and then choose Settings… in Hark's menu again.\n")

# The settings the page offers: those that hark.py reads anew for every dictation, so none needs a restart.
CHOICES = {"cleanup": "Clean-up", "style": "Style", "insert": "Insertion"}  # one of several values; the values come from hark.py's LEVELS, STYLES and INSERTS
STYLE_TITLES = {
    "auto": "By app — chat apps casual, mail formal, terminals and editors literal",
    "neutral": "Neutral — capitals and punctuation as spoken",
    "casual": "Casual — a short message ends without a full stop",
    "very casual": "Very casual — the same, and sentences start in lower case",
    "formal": "Formal — complete sentences and punctuation",
    "code": "Code — literal: commands and identifiers are left as they are",
}
SWITCHES = {                                          # on or off: key → (title, hint)
    "hands_free": ("Hands-free", "Double-tap the hotkey to record without holding it; tap again to finish."),
    "press_enter": ("Press enter", "End a dictation with the words “press enter” and Return is pressed after the text."),
    "mute_while_recording": ("Mute sound while recording", "Music or a call is not transcribed."),
    "sounds": ("Sounds", "A soft click when recording starts and when the text lands."),
    "context": ("Look at the text around the cursor", "Spacing, capitals and the final full stop fit what is already there; in a browser, Hark also reads which "
                                                      "website is in front, for the style."),
    "trailing_space": ("End with a space", "Where the cursor's surroundings are unknown, each dictation ends with a space."),
    "restore_clipboard": ("Put the clipboard back", "When a text goes in through the clipboard, what was on it before is there again afterwards."),
    "history": ("Keep history", "What you dictate is kept in a file only you can read, and shown on this page."),
    "keep_audio": ("Keep recordings", "Needs Keep history. The sound of each dictation is kept too, in files only you can read (in Hark's folder in "
                                      "Application Support, under “kept”): under History you can play it and say what you really said."),
    "log_transcripts": ("Log transcripts", "The log also records what you said, not only timings."),
}


class Busy(Exception):
    """The main thread did not get to a request in time."""


class Failed(Exception):
    """Hark could not make a change: a file that cannot be read or written. Its text is one sentence for the page."""


# ---------------------------------------------------------------------------- the running Hark, as the page sees it

def usable(entries):
    """A table read from the config file, as the app keeps it: without tables inside it, which load_config() refuses too."""
    return {key: value for key, value in entries.items() if not isinstance(value, dict)}


def short(text, limit=60):
    """A text on one line and of a length that fits a message."""
    text = " ".join(str(text).split())
    return text if len(text) <= limit else text[:limit - 1] + "…"


def cue(phrase):
    """A phrase as Hark listens for it: neither its spacing nor its capitals make a difference (hark.py: expand)."""
    return " ".join(phrase.split()).lower()


def name_of(title):
    """“Light — fillers, corrections, …” → “Light”."""
    return title.split(" — ")[0]


class App:
    """What the settings page sees and changes in the running Hark. Made from the Hark object and from
    hark.py's own names — its paths, log() and so on, looked up each time, because the tests move them.
    Main thread only: every method reads or changes what dictations use. A change returns (changed,
    a sentence for the page); it raises Refused for a value that cannot be, Failed when a file would not do."""

    def __init__(self, hark, module):
        self.hark, self.module = hark, module

    def example(self):
        return self.module.HOME / "config.example.toml"  # what a config file starts from, as with `hark config`

    def options(self):
        """The values each choice can take, with their titles."""
        return {"cleanup": dict(self.module.LEVELS),
                "style": {style: STYLE_TITLES.get(style, style.capitalize()) for style in ("auto", *self.module.STYLES)},
                "insert": dict(self.module.INSERTS)}

    def notes(self):
        """For each choice, when it has no effect at the moment — or nothing."""
        cleanup = style = ""
        if self.hark.polisher is None:  # see hark.py: tidy() and styled()
            cleanup = "The clean-up model is not loaded: until it is, Light and Medium both only take out hesitation sounds."
            style = "The clean-up model is not loaded: without it, only Casual and Very casual change anything."
        if self.hark.config.cleanup == "none":
            style = "Clean-up is set to None, so the text goes in as heard, whatever the style."
        way = self.hark.config.insert
        insert = ("" if way == "paste" else
                  ("Key by key is for a remote desktop or a VM, and better set for that one app or website: [inserts] in the config file. "
                   "Curly quotes and accents go in plain, an emoji not at all. " if way == "keys" else "") +
                  "Where typing would do harm, the text is pasted all the same: in terminals, code editors and Word, for line breaks in a web page, and "
                  "in a browser while no text field has the focus. The README lists every case.")
        return {"cleanup": cleanup, "style": style, "insert": insert}

    def state(self):
        """All that the page shows, copied: the server's thread works with it after this has returned."""
        config, options, notes = self.hark.config, self.options(), self.notes()
        try:
            terms, problem = settings_data.terms(self.module.DICTIONARY), ""
        except (Refused, OSError) as error:
            terms, problem = [], str(error) if isinstance(error, Refused) else f"The dictionary file could not be read ({error.strerror or error})."

        def pairs(table):
            return [{"phrase": str(phrase), "text": str(text)} for phrase, text in table.items()]
        return {
            "dictionary": sorted(terms, key=str.casefold),
            "vocabulary": [word for word in dict.fromkeys(word.strip() for word in config.vocabulary.split(",")) if word and word not in terms],
            "replacements": pairs(config.replacements),
            "snippets": pairs(config.snippets),
            "choices": [{"key": key, "title": title, "value": str(getattr(config, key)), "note": notes[key],
                         "options": [{"value": value, "title": name} for value, name in options[key].items()]} for key, title in CHOICES.items()],
            "switches": [{"key": key, "title": title, "hint": hint, "value": bool(getattr(config, key))} for key, (title, hint) in SWITCHES.items()],
            "history_kept": bool(config.history),
            "limits": {"term": TERM_LIMIT, "phrase": KEY_LIMIT, "text": VALUE_LIMIT},
            "problem": problem,
        }

    def done(self, change, *args):
        """A change and the state after it, in one go on the main thread: (changed, said, state)."""
        changed, said = change(*args)
        return changed, said, self.state()

    def history(self):
        """Whether history is kept, whether the recordings are kept as well, and the folder all of it is in."""
        config = self.hark.config
        return bool(config.history), bool(config.history and config.keep_audio), self.module.STATE

    def recording(self, name):
        """Where the recording of a history entry is kept — if it is."""
        return settings_data.recording(self.module.STATE, name)

    def amend(self, action, name, said):
        """A change to one history entry: what was really said in its place (correct), that taken back
        (uncorrect), or the entry deleted with its recording and its correction. Returns (changed, a
        sentence for the page, terms of the correction to offer for the dictionary). Refused for an
        entry that is not there."""
        folder, offered = self.module.STATE, []
        try:
            if action == "correct":
                changed, entry = settings_data.correct(folder, name, said)
                typed = entry.get("heard") if entry.get("kind") == "command" else entry.get("text")  # what the correction stands in for
                offered = settings_data.suggestions(said, typed if isinstance(typed, str) else "", self.module.dictionary(self.hark.config))
                did, sentence = "a history entry was corrected", "Saved what you said." if changed else "That was saved already."
                if changed and self.history()[1] and not self.recording(name).is_file():  # recordings are kept, but not this one: the size limit took it, or it is older
                    sentence += " This entry has no recording."
            elif action == "uncorrect":
                changed = settings_data.uncorrect(folder, name)
                did, sentence = "a correction was taken back", "Took the correction back." if changed else "There was no correction to take back."
            else:
                changed, had = True, settings_data.delete(folder, name)
                did, sentence = "a history entry was deleted", "Deleted the entry and its recording." if had else "Deleted the entry."
        except OSError as problem:
            raise self.failed(problem, "history") from None
        if changed:
            self.module.log(f"settings page: {did}")
        return changed, sentence, offered

    def amended(self, *change):
        """A change to the history and what the page needs after it, in one go on the main thread:
        (changed, said, terms to offer, the state, where the history is)."""
        return *self.amend(*change), self.state(), self.history()

    def failed(self, problem, file):
        """A file that would not be read or changed, as Failed for the page; the log gets a line without anything that was typed."""
        if isinstance(problem, Refused):
            self.module.log(f"settings page: the {file} file is in no state to be changed")
            return Failed(str(problem))
        why = problem.strerror or str(problem)
        self.module.log(f"settings page: the {file} file could not be changed ({why})")
        return Failed(f"The {file} file could not be changed ({why}).")

    def add_term(self, term):
        try:
            there = settings_data.add_term(self.module.dictionary_file(), term)
        except (Refused, OSError) as problem:
            raise self.failed(problem, "dictionary") from None
        if there is not None:
            return False, f"“{term}” is already in the dictionary" + ("." if there == term else f", as “{there}”.")
        self.module.log("settings page: a dictionary term was added")
        return True, f"Added “{term}”."

    def remove_term(self, term):
        try:
            removed = settings_data.remove_term(self.module.DICTIONARY, term)
        except (Refused, OSError) as problem:
            raise self.failed(problem, "dictionary") from None
        if not removed:
            return False, f"“{term}” was not in the dictionary any more."
        self.module.log("settings page: a dictionary term was removed")
        return True, f"Removed “{term}”."

    def put(self, table, phrase, text):
        """A replacement or a snippet, new or changed: into the config file first, then into the running Hark.
        A phrase that Hark hears as one that is there (other capitals, other spacing) changes that one:
        beside it, the new entry would never be used. A text that differs from the one there only in
        the white space at its ends — which the page leaves out, and a hand-written entry may have — stays."""
        config, before, written = self.hark.config, {}, [phrase]

        def edit(found):
            before.update(found)
            written[0] = phrase if phrase in found else next((known for known in found if cue(known) == cue(phrase)), phrase)
            there = found.get(written[0])
            if not (isinstance(there, str) and settings_data.plain(there) == text):
                found[written[0]] = text
        try:
            entries = settings_data.change_table(self.module.CONFIG, table, edit, self.example())
        except (Refused, OSError) as problem:
            raise self.failed(problem, "config") from None
        phrase, running = written[0], getattr(config, table)
        new = phrase not in before and phrase not in running
        same = entries.get(phrase) == before.get(phrase) == running.get(phrase)
        setattr(config, table, usable(entries))  # a new table, never the old one changed: a dictation may be reading that one right now
        if same:
            return False, f"Nothing to change: “{phrase}” was that already."
        self.module.log(f"settings page: a {NOUNS[table]} was {'added' if new else 'changed'}")
        return True, ("Added " if new else "Changed ") + (f"“{phrase}” → “{short(text)}”." if table == "replacements" else f"the snippet “{phrase}”.")

    def drop(self, table, phrase):
        """A replacement or a snippet, removed from the config file and from the running Hark."""
        config, before = self.hark.config, {}

        def edit(found):
            before.update(found)
            found.pop(phrase, None)
        try:
            entries = settings_data.change_table(self.module.CONFIG, table, edit, self.example())
        except (Refused, OSError) as problem:
            raise self.failed(problem, "config") from None
        there = phrase in before or phrase in getattr(config, table)
        setattr(config, table, usable(entries))
        if not there:
            return False, f"“{phrase}” was not there any more."
        self.module.log(f"settings page: a {NOUNS[table]} was removed")
        return True, f"Removed “{phrase}”." if table == "replacements" else f"Removed the snippet “{phrase}”."

    def choose(self, key, value):
        """One setting: a choice takes one of its values, a switch takes on or off. It applies now and is
        written to the config file (hark.py: set)."""
        config, options = self.hark.config, self.options()
        if key in options and isinstance(value, str) and value in options[key]:
            title, name = CHOICES[key], name_of(options[key][value])
        elif key in SWITCHES and isinstance(value, bool):
            title, name = SWITCHES[key][0], "on" if value else "off"
        else:
            raise Refused("That is not a setting of this page, or not a value it can have.")
        if getattr(config, key) == value:
            return False, f"Nothing to change: {title} was {name} already."
        saved = self.hark.set(key, value) is not False
        self.module.log(f"settings page: {key} set to {value if key in options else name}")
        return True, f"{title} is now {name}." + ("" if saved else " The config file could not be written, so this holds until Hark restarts (see the log).")


# ---------------------------------------------------------------------------- what the page sends

def fields(sent, required, optional=()):
    """Refused unless what was sent has exactly these fields."""
    if not (set(required) <= sent.keys() <= {*required, *optional}):
        raise Refused("That is not what Hark's settings page sends: it does not have the right fields.")


def one_of(value, allowed):
    if not isinstance(value, str) or value not in allowed:
        raise Refused("That is not what Hark's settings page sends: the action is not one it knows.")
    return value


def text_of(value, what):
    if not isinstance(value, str):
        raise Refused(f"That is not what Hark's settings page sends: {what} must be text.")
    return value


def wanted(query):
    """How many history entries are asked for: count=N, or 50."""
    found = re.fullmatch(r"count=([0-9]{1,3})", query)
    if query and not (found and 1 <= int(found.group(1)) <= 500):
        raise Refused("The number of entries to show must be from 1 to 500.")
    return int(found.group(1)) if found else 50


def built(folder):
    """The built page: the files that lie directly in the folder, each with its kind — name → (content
    type, bytes). Read once; a request is looked up here and nowhere else, so no address reaches any other file."""
    files = {}
    try:
        entries = sorted(Path(folder).iterdir())
    except OSError:
        return files
    for entry in entries:
        kind = KINDS.get(entry.suffix)
        try:
            if kind and NAME.fullmatch(entry.name) and entry.is_file() and not entry.is_symlink():
                files[entry.name] = (kind, entry.read_bytes())
        except OSError:
            pass
    return files


# ---------------------------------------------------------------------------- the server

def trace(problem):
    """Where our own code failed, for the log: the kind of error and the lines it passed through, but
    not its message, which may quote what the user typed."""
    return "".join(traceback.format_tb(problem.__traceback__)) + type(problem).__name__


class Handler(BaseHTTPRequestHandler):
    """One request. Refused unless it names this server, begins with the secret part of the address,
    does not come from another site and, for a change, carries the page's token."""

    timeout = 15  # seconds one read or write may take; how long a whole request may take: Listener.sweep

    def log_message(self, format, *args):
        pass  # the request line holds the secret address, and none of it belongs in Hark's log

    def version_string(self):
        return "Hark"

    def send_error(self, code, message=None, explain=None):
        self.answer(code)  # what http.server itself refuses (a request it cannot read): bare, with our headers

    def __getattr__(self, name):
        if name.startswith("do_"):  # GET, POST, OPTIONS and whatever else: all through the same checks
            return self.respond
        raise AttributeError(name)

    def answer(self, status, body=b"", kind="", extra=()):
        self.send_response(status)
        for name, value in (*((("Content-Type", kind),) if kind else ()), ("Content-Length", str(len(body))), *HEADERS, *extra, ("Connection", "close")):
            self.send_header(name, value)
        self.end_headers()
        self.answered = True
        if body and self.command != "HEAD":
            self.wfile.write(body)

    def reply(self, status, content, extra=()):
        self.answer(status, json.dumps(content).encode("ascii"), JSON, extra)  # (every character beyond ASCII written as an escape)

    def problem(self, status, error, extra=()):
        self.reply(status, {"ok": False, "error": error}, extra)

    def respond(self):
        """Every request comes through here. When our own code fails, the answer is a 500 that says no
        more than that, and the log gets a line that holds nothing of the request."""
        self.answered = False
        if not hasattr(self.headers, "get_all"):
            return  # HTTP/0.9: no headers, so no Host to check and nothing to answer
        length = (self.headers.get("Content-Length") or "").strip()
        self.unread = int(length) if length.isascii() and length.isdigit() and len(length) < 12 else 0  # of the request's body
        try:
            self.route()
        except Refused as problem:
            self.problem(400, str(problem))
        except Failed as problem:
            self.problem(500, str(problem))
        except Busy:
            self.problem(503, "Hark is busy right now: try again in a moment.")
        except (ConnectionError, TimeoutError):
            raise  # the browser hung up: nobody to answer
        except Exception as problem:
            self.server.owner.log("settings page: internal error\n" + trace(problem))
            if not self.answered:
                self.problem(500, "Hark could not do that (see its log).")
        finally:
            self.drain()

    def drain(self):
        """Reads what is left of a refused request and throws it away (up to 1 MB): a connection closed
        on unread data is reset, and the browser would show that instead of the answer."""
        left, self.unread = min(self.unread, 1024 * 1024), 0
        try:
            if left:
                self.connection.settimeout(2)
            while left > 0:
                chunk = self.rfile.read(min(left, 64 * 1024))
                if not chunk:
                    break
                left -= len(chunk)
        except OSError:
            pass

    def route(self):
        """The checks, in this order: the Host, the secret, the site the request comes from, the address,
        its method and the origin; for a change also the content type, the token and the size."""
        listener, headers = self.server, self.headers
        hosts = headers.get_all("Host") or []
        if len(hosts) != 1 or str(hosts[0]).strip() != listener.host:  # a name that merely points at this Mac is some other site's page
            return self.problem(403, "This is not the address of Hark's settings page.")
        path, _, query = self.path.partition("?")
        secret, slash, name = path[1:].partition("/")
        if not path.startswith("/") or not slash or not hmac.compare_digest(secret.encode("latin-1", "replace"), listener.secret.encode()):
            return self.answer(404)
        listener.used = time.monotonic()
        listener.trusted(self.connection)
        allowed = ("same-origin", "none") if not name else ("same-origin",)  # the page itself may be opened from outside any page: by Hark's menu, or typed
        if any(str(site).strip().lower() not in allowed for site in headers.get_all("Sec-Fetch-Site") or []):
            return self.problem(403, "This did not come from Hark's settings page.")
        if name not in CHANGES and name not in READS and name and name not in listener.files:
            return self.problem(404, "There is nothing at this address.")
        methods = [method for method, names in (("GET", READS), ("POST", CHANGES)) if name in names] or ["GET"]
        method = self.command
        if method not in methods:
            return self.problem(405, "Hark's settings page does not take that kind of request here.", extra=(("Allow", ", ".join(methods)),))
        if any(str(origin).strip().lower() != listener.origin for origin in headers.get_all("Origin") or []):
            return self.problem(403, "This did not come from Hark's settings page.")  # (a browser does not always send Sec-Fetch-Site: not after a redirect from another site)
        if method == "POST":
            if (headers.get("Content-Type") or "").partition(";")[0].strip().lower() != "application/json":
                return self.problem(415, "That is not what Hark's settings page sends: it must be JSON.")
            tokens = headers.get_all("X-Hark-Token") or []
            if len(tokens) != 1 or not hmac.compare_digest(str(tokens[0]).strip().encode("latin-1", "replace"), listener.token.encode()):
                return self.problem(403, "This did not come from Hark's settings page as it is now: choose Settings… in Hark's menu again.")
            lengths = [str(length).strip() for length in headers.get_all("Content-Length") or []]
            if len(lengths) != 1 or not (lengths[0].isascii() and lengths[0].isdigit()):
                return self.problem(411, "The request came without its length.")
            if len(lengths[0]) > 9 or int(lengths[0]) > BODY_LIMIT:
                return self.problem(413, f"That is more than Hark's settings page takes at once ({BODY_LIMIT // 1024} KB).")
        if query and (method == "POST" or name not in ("api/history", "api/audio")):
            raise Refused("This address takes nothing after a question mark.")
        if method == "POST":
            self.change(name[4:], self.sent(int(lengths[0])))
        elif name == "api/state":
            self.reply(200, {"token": listener.token, **listener.owner.ask(listener.owner.app.state)})
        elif name == "api/history":
            count = wanted(query)
            self.reply(200, self.history(listener.owner.ask(listener.owner.app.history), count))
        elif name == "api/audio":
            self.audio(query)
        elif name or "index.html" in listener.files:
            self.answer(200, listener.files[name or "index.html"][1], listener.files[name or "index.html"][0])
        else:
            self.answer(503, NOT_BUILT.encode("utf-8"), "text/plain; charset=utf-8")

    def sent(self, length):
        """The body of a POST: one JSON object."""
        body, self.unread = self.rfile.read(length), 0
        try:
            if len(body) < length:
                raise ValueError("cut short")
            sent = json.loads(body.decode("utf-8"))
        except (ValueError, RecursionError):  # cut short, not UTF-8, not JSON, or brackets nested without end
            raise Refused("That is not what Hark's settings page sends: it could not be read as JSON.") from None
        if not isinstance(sent, dict):
            raise Refused("That is not what Hark's settings page sends: it must be one JSON object.")
        return sent

    def change(self, what, sent):
        """Carries out a change: what was sent is checked here, the change itself is made on the main
        thread, and the answer carries the whole state after it."""
        owner, app = self.server.owner, self.server.owner.app
        if what == "history":
            return self.amend(sent)
        if what == "settings":
            fields(sent, ("key", "value"))
            if not isinstance(sent["value"], (str, bool)):
                raise Refused("That is not what Hark's settings page sends: a setting's value is text, or on or off.")
            call = (app.choose, text_of(sent["key"], "the key"), sent["value"])
        elif what == "dictionary":
            fields(sent, ("action", "term"))
            action, term = one_of(sent["action"], ("add", "remove")), text_of(sent["term"], "the term")
            call = (app.add_term, settings_data.term(term)) if action == "add" else (app.remove_term, settings_data.listed_term(term))
        else:  # replacements, snippets
            fields(sent, ("action", "phrase"), optional=("text",))
            action, phrase = one_of(sent["action"], ("put", "remove")), text_of(sent["phrase"], "the phrase")
            text = text_of(sent.get("text", ""), "the text")
            if action == "put":
                fields(sent, ("action", "phrase", "text"))
                call = (app.put, what, *settings_data.pair(phrase, text))
            elif not phrase:
                raise Refused("Say which phrase first.")
            else:
                call = (app.drop, what, phrase)  # as the file has it: it may be more than pair() lets in
        changed, said, state = owner.ask(app.done, *call)
        self.reply(200, {"ok": True, "changed": changed, "said": said, "state": {"token": self.server.token, **state}})

    def amend(self, sent):
        """A change to one entry of the history. The answer also carries the list as it is afterwards,
        and after a correction the terms of it that the page may offer for the dictionary."""
        owner = self.server.owner
        fields(sent, ("action", "id"), optional=("correction", "count"))
        action, name, count = one_of(sent["action"], ("correct", "uncorrect", "delete")), settings_data.entry_id(sent["id"]), sent.get("count", 50)
        fields(sent, ("action", "id", "correction") if action == "correct" else ("action", "id"), optional=("count",))
        if type(count) is not int or not 1 <= count <= 500:
            raise Refused("The number of entries to show must be from 1 to 500.")
        said = settings_data.correction(text_of(sent["correction"], "the correction")) if action == "correct" else ""
        changed, sentence, offered, state, where = owner.ask(owner.app.amended, action, name, said)
        self.reply(200, {"ok": True, "changed": changed, "said": sentence, "state": {"token": self.server.token, **state},
                         "history": self.history(where, count), "suggestions": offered})

    def history(self, where, count):
        """The history as the page lists it. Its files are read here, on the server's thread: only
        where they are, and whether history is kept, is the app's to say."""
        kept, audio_kept, folder = where
        listener = self.server
        try:
            if not listener.tidied:  # once in each run of the server, before the first look
                listener.tidied = True
                self.tidy(folder)
            return {"kept": kept, "audio_kept": audio_kept, **settings_data.shown(folder, count)}
        except OSError as problem:
            why = problem.strerror or type(problem).__name__
            listener.owner.log(f"settings page: the history could not be read ({why})")
            raise Failed(f"The history could not be read ({why}).") from None

    def tidy(self, folder):
        """Clears what an earlier Hark left in the history's folder: lines of the corrections file that
        no longer hold (it used to keep them), and files that a Hark killed half-way left behind.
        The page must not wait for a change to be rid of words that were deleted long ago."""
        log = self.server.owner.log
        try:
            if settings_data.tidy(folder):
                log("settings page: cleared what an earlier Hark had left beside the history")
        except OSError as problem:
            log(f"settings page: the history's folder could not be tidied ({problem.strerror or type(problem).__name__})")

    def audio(self, query):
        """The recording of one history entry, whole: the page plays it from memory. Only where it is
        kept is asked of the main thread; the file, which can be tens of MB, is read here."""
        found = re.fullmatch(r"id=(.*)", query)
        name = settings_data.entry_id(found.group(1) if found else None)  # exactly an id, or refused: no path can come out of it
        owner = self.server.owner
        path = owner.ask(owner.app.recording, name)
        try:
            data = path.read_bytes()
        except (FileNotFoundError, IsADirectoryError):
            return self.problem(404, "There is no recording of that entry.")
        except OSError as problem:
            raise Failed(f"The recording could not be read ({problem.strerror or type(problem).__name__}).") from None
        self.answer(200, data, "audio/wav")


def hang_up(connection):
    """Ends a connection from outside its thread: what that thread is reading or writing ends at once, and so does the thread."""
    try:
        connection.shutdown(socket.SHUT_RDWR)
    except OSError:
        pass  # closed already


class Listener(ThreadingHTTPServer):
    """One run of the server: its port, its two secrets and the built page as it was when the run began."""

    allow_reuse_address = False  # a fresh port every time: nothing to share it with
    request_queue_size = 32      # connections that may wait their turn: a browser opens several at once, one per request
    timeout = 0.1                # how long handle_request() waits: a stop and the idle limit are noticed this soon

    def __init__(self, owner):
        super().__init__(("127.0.0.1", 0), Handler)
        self.owner = owner
        self.secret = secrets.token_urlsafe(32)  # the start of every address
        self.token = secrets.token_urlsafe(32)   # sent back by the page with every change
        self.host = f"127.0.0.1:{self.server_address[1]}"
        self.origin = f"http://{self.host}"
        self.address = f"{self.origin}/{self.secret}/"
        self.files = built(owner.dist)
        self.used = time.monotonic()             # when the page was last asked for
        self.tidied = False                      # whether the history's folder has been tidied in this run (Handler.history)
        self.whole = 2 * owner.patience + 20     # seconds a request of the page may take in all: the main thread's time, and sending the answer
        self.places = {}                         # the open connections, oldest first: socket → (when it is hung up on, whether it has yet to show the secret)
        self.lock = threading.Lock()             # for `places`: the handlers' threads use it too
        self.thread = threading.Thread(target=self.run, name="hark-settings", daemon=True)

    def server_bind(self):
        socketserver.TCPServer.server_bind(self)  # (http.server's own also looks up this Mac's name, which can take seconds and serves nothing)
        self.server_name, self.server_port = "127.0.0.1", self.server_address[1]

    def run(self):
        try:
            while not self.owner.rested(self):
                self.handle_request()
                self.sweep()
        finally:
            self.server_close()
            self.sweep(everyone=True)  # after a stop nobody is answered any more

    def process_request(self, request, client_address):
        """A place for a new connection. When all are taken, the oldest connection that has not shown
        the secret loses its place: whoever only knows the port cannot keep the page out by holding
        connections open. Only when every place is the page's own is the newcomer turned away."""
        with self.lock:
            full = len(self.places) >= PLACES
            oldest = next((one for one, (_, stranger) in self.places.items() if stranger), None) if full else None
            if oldest is not None:
                del self.places[oldest]
            if not full or oldest is not None:
                self.places[request] = (time.monotonic() + HEAD, True)
        if oldest is not None:
            hang_up(oldest)
        elif full:
            return self.shutdown_request(request)
        try:
            super().process_request(request, client_address)
        except BaseException:
            self.leave(request)
            raise

    def process_request_thread(self, request, client_address):
        try:
            super().process_request_thread(request, client_address)
        finally:
            self.leave(request)

    def leave(self, request):
        with self.lock:
            self.places.pop(request, None)

    def trusted(self, request):
        """The connection has shown the secret: it is the page's, and keeps its place for one whole request."""
        with self.lock:
            if request in self.places:  # (not one that has just lost its place)
                self.places[request] = (time.monotonic() + self.whole, False)

    def sweep(self, everyone=False):
        """Hangs up on the connections whose time is over — or on all of them. Their threads end at once and give up their places."""
        now = time.monotonic()
        with self.lock:
            late = [one for one, (until, _) in self.places.items() if everyone or until <= now]
        for one in late:
            hang_up(one)

    def handle_error(self, request, client_address):
        problem = sys.exception()
        if not isinstance(problem, OSError):  # a browser that hangs up early is no news
            self.owner.log("settings page: internal error\n" + trace(problem))


class Server:
    """The settings page's server. It starts when its address is first asked for and stops with stop()
    or after `idle` seconds without a request; the next call of address() starts it again, on a new
    port, with new secrets and with the page as it is built by then."""

    def __init__(self, app, on_main, log=None, idle=IDLE, patience=PATIENCE, dist=DIST):
        self.app, self.on_main, self.idle, self.patience, self.dist = app, on_main, idle, patience, dist
        self.log = log or (lambda message: None)
        self.lock = threading.Lock()
        self.listener = None

    def address(self):
        """Where the page is, starting the server if it is not running. For the browser alone: never log or print it."""
        with self.lock:
            if self.listener is None:
                self.listener = Listener(self)
                self.listener.thread.start()
                self.log("settings page: started, for this Mac only" + ("" if "index.html" in self.listener.files else
                                                                         " — the page itself has not been built (cd web && bun install && bun run build)"))
            self.listener.used = time.monotonic()
            return self.listener.address

    def running(self):
        return self.listener is not None

    def stop(self):
        with self.lock:
            listener, self.listener = self.listener, None
        if listener is not None:
            listener.thread.join(2)  # it looks ten times a second whether it is still wanted
            self.log("settings page: stopped")

    def rested(self, listener):
        """Asked by a listener between requests: True when it is to stop — stop() was called, or nobody
        has asked for the page for `idle` seconds."""
        with self.lock:
            if self.listener is not listener:
                return True
            if time.monotonic() - listener.used < self.idle:
                return False
            self.listener = None
        self.log(f"settings page: closed after {self.idle / 60:g} minutes without use")
        return True

    def ask(self, function, *args):
        """Has the main thread run function(*args) and returns what it gave: how the server's threads
        read and change the app. Busy when the main thread does not get to it within `patience`
        seconds — it is then not run later either, behind the user's back."""
        box, gate, done = {"state": "waiting"}, threading.Lock(), threading.Event()

        def run():
            with gate:
                if box["state"] != "waiting":
                    return  # given up on
                box["state"] = "running"
            try:
                box["result"] = function(*args)
            except Exception as problem:  # goes back to the request that asked
                box["problem"] = problem
            finally:
                done.set()
        self.on_main(run)
        if not done.wait(self.patience):
            with gate:
                if box["state"] == "waiting":
                    box["state"] = "abandoned"
                    raise Busy
            if not done.wait(self.patience):  # it has begun: a moment more for its file to be written
                raise Busy
        if "problem" in box:
            raise box["problem"]
        return box["result"]
