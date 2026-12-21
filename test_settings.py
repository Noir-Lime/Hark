"""Tests for Hark's settings page (settings_data.py, settings_web.py), and a way to run its real server without Hark.

    .venv/bin/python test_settings.py            the tests: PASS / FAIL lines, then ALL PASS; a few seconds
    .venv/bin/python test_settings.py --serve FOLDER       the server alone, for trying the page against it
    .venv/bin/python test_settings.py --serve FOLDER --sample      … with three history entries to look at

Nothing here reads the real config, dictionary or history: every path goes to a temporary folder (or to
FOLDER). No window, no browser, no microphone, no speech model. The tests bring their own tiny "built
page", so they do not need web/dist.

--serve starts the server with a stand-in for the app whose files live in FOLDER (config.toml,
dictionary.txt, history.jsonl: created when missing; corrections.jsonl and kept/ appear there with the
first correction and the first recording), prints one line of JSON on standard output,
{"address": "http://127.0.0.1:{PORT}/SECRET/", "folder": "…"}, and serves until standard input closes or
the process is ended. Changes are applied the way the real app applies them. --idle SECONDS shortens
the 15 minutes after which the server stops for want of use; --dist FOLDER serves another built page
than web/dist.

--sample writes three history entries (SAMPLE below: their ids are fixed) into a folder whose history is
empty; the newest of them has a recording, one second of a 440 Hz tone. The config stays the example's,
so Keep history and Keep recordings are off until the page switches them on: the entries are listed all
the same. The stand-in never dictates, so nothing is added to the history by itself: add a line to
history.jsonl (as hark.py's record() writes it) to see one arrive.
"""
import contextlib, http.client, json, math, os, queue, random, re, shutil, socket, stat, struct, subprocess, sys, tempfile, threading, time, tomllib, wave
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
with contextlib.redirect_stdout(sys.stderr):  # (standard output is kept for --serve's one line)
    import hark
FRESH = "settings_web" not in sys.modules and "settings_data" not in sys.modules  # Hark starts without the settings page
import settings_data, settings_web
from settings_data import Refused


class FakeHark:
    """What the settings page needs of the running Hark: its config, the clean-up model (none) and
    set(), which is hark.py's own."""
    polisher = None
    set = hark.Hark.set

    def __init__(self, config):
        self.config, self.flashed, self.settings = config, [], None

    def flash(self, text):
        self.flashed.append(text)


class Main:
    """Stands in for the app's main thread: one thread that runs what it is handed, in order."""
    def __init__(self):
        self.jobs = queue.SimpleQueue()
        threading.Thread(target=self.run, daemon=True).start()

    def run(self):
        while True:
            self.jobs.get()()

    def __call__(self, function, *args):
        self.jobs.put(lambda: function(*args))


def stand_in(folder):
    """Points hark.py at the files in `folder`, creating them when missing, and returns the stand-in for the app."""
    hark.STATE, hark.CONFIG, hark.DICTIONARY = folder, folder / "config.toml", folder / "dictionary.txt"
    if not hark.CONFIG.exists():
        shutil.copyfile(HERE / "config.example.toml", hark.CONFIG)
    hark.dictionary_file()
    if not (folder / "history.jsonl").exists():
        os.close(os.open(folder / "history.jsonl", os.O_WRONLY | os.O_CREAT, 0o600))
    return FakeHark(hark.load_config())


SAMPLE = (  # --sample: what three dictations leave in the history, oldest first; the last one has a recording
    {"id": "20261216-091500-0789ab", "time": "2026-12-16 09:15:00", "app": "Slack", "kind": "dictation", "heard": "sounds good see you tomorrow", "text": "sounds good, see you tomorrow", "audio": ""},
    {"id": "20261216-092000-d4e5f6", "time": "2026-12-16 09:20:00", "app": "Mail", "kind": "command", "heard": "make this more formal", "text": "Dear all,\nthank you for coming yesterday.", "audio": ""},
    {"id": "20261216-093000-a1b2c3", "time": "2026-12-16 09:30:00", "app": "Notes", "kind": "dictation", "heard": "um can you send shavon the q3 numbers", "text": "Can you send Shavon the Q3 numbers?",
     "audio": "20261216-093000-a1b2c3.wav"},
)


def tone(seconds=1.0, pitch=440):
    """A plain tone as the app has a recording: float32 samples at hark.RATE."""
    return struct.pack(f"<{int(seconds * hark.RATE)}f", *(0.3 * math.sin(2 * math.pi * pitch * number / hark.RATE) for number in range(int(seconds * hark.RATE))))


def sample(folder):
    """--sample: the three entries, written the way hark.py writes them — unless the folder has a history already."""
    if (folder / "history.jsonl").stat().st_size or (folder / "corrections.jsonl").exists() or (folder / "kept").exists():
        return print("--sample: this folder has a history already, which stays as it is", file=sys.stderr)
    for entry in SAMPLE:
        hark.record(entry)
    settings_data.keep(folder, SAMPLE[-1]["id"], hark.wav16(tone()))


def serve(arguments):
    folder = Path(arguments[0]).resolve()
    with_sample, arguments = "--sample" in arguments[1:], [arguments[0], *(argument for argument in arguments[1:] if argument != "--sample")]
    options = dict(zip(arguments[1::2], arguments[2::2]))
    if len(arguments) % 2 != 1 or not set(options) <= {"--idle", "--dist"}:
        print("usage: test_settings.py --serve FOLDER [--sample] [--idle SECONDS] [--dist FOLDER]", file=sys.stderr)
        return 2
    folder.mkdir(parents=True, exist_ok=True)
    hark.log = lambda message: print(time.strftime("%H:%M:%S"), message, file=sys.stderr, flush=True)
    person = stand_in(folder)
    if with_sample:
        sample(folder)
    server = settings_web.Server(settings_web.App(person, hark), Main(), hark.log, idle=float(options.get("--idle", settings_web.IDLE)),
                                 dist=Path(options.get("--dist", settings_web.DIST)))
    print(json.dumps({"address": server.address(), "folder": str(folder)}), flush=True)
    sys.stdin.buffer.read()  # until standard input closes
    server.stop()
    return 0


if sys.argv[1:2] == ["--serve"] and len(sys.argv) > 2:
    sys.exit(serve(sys.argv[2:]))
if sys.argv[1:]:
    sys.exit(print(__doc__, file=sys.stderr) or 2)

# ------------------------------------------------------------------ the tests
SCRATCH = Path(tempfile.mkdtemp(prefix="hark-settings-test-"))
hark.HOME = SCRATCH / "home"; hark.HOME.mkdir()
EXAMPLE = (HERE / "config.example.toml").read_text()
(hark.HOME / "config.example.toml").write_text(EXAMPLE)
hark.STATE, hark.CONFIG, hark.DICTIONARY = SCRATCH / "none", SCRATCH / "none/config.toml", SCRATCH / "none/dictionary.txt"  # until stand_in() says where
logged = []
hark.log = logged.append

failures = []
def check(name, condition, detail=""):
    print(("PASS " if condition else "FAIL ") + name + (f" — {detail}" if detail and not condition else ""))
    if not condition: failures.append(name)

def refuses(function, *args, kind=Refused):
    try: function(*args)
    except kind as problem: return str(problem) or True
    return False

check("hark.py starts without the settings page: nothing of it is imported", FRESH)

# ------------------------------------------------------------------ what was typed
D = settings_data
check("term: spaces at the ends go, runs of spaces become one", D.term("  Claude \t Code \n") == "Claude Code")
check("term: more than one line, nothing, a comment sign, control characters and half characters are refused",
      all(refuses(D.term, typed) for typed in ("one\ntwo", "one\r\ntwo", "one\u2028two", "", "   ", "#tag", "a\x00b", "a\x7fb", "a\ud800b")))
check("term: at most 100 characters", D.term("x" * 100) == "x" * 100 and refuses(D.term, "x" * 101))
check("term: the refusal is a sentence for the user", refuses(D.term, "one\ntwo") == "A term is one line.")
check("listed_term: a term to remove is taken as the file has it", D.listed_term(" Claude  Code ") == "Claude  Code" and refuses(D.listed_term, "a\nb") and refuses(D.listed_term, " "))
check("pair: the phrase is one line, the text may have several", D.pair(" my  address ", " 1 Main St\r\nSpringfield \n") == ("my address", "1 Main St\nSpringfield"))
check("pair: what cannot be is refused", all(refuses(D.pair, *typed) for typed in (("", "x"), ("a\nb", "x"), ("a", ""), ("a", " \n "), ("a\x01", "x"), ("a", "x\x00"),
                                                                              ("a", "\ud83d"), ("p" * 201, "x"), ("a", "x" * 5001))))
check("pair: the limits themselves pass", D.pair("p" * 200, "x" * 5000) == ("p" * 200, "x" * 5000) and D.pair("a", "tab\there") == ("a", "tab\there"))

# ------------------------------------------------------------------ the dictionary file
words = SCRATCH / "words.txt"
check("dictionary: no file, no terms", D.terms(words) == [])
check("dictionary: the first term creates the file", D.add_term(words, "Siobhan") is None and words.read_bytes() == b"Siobhan\n")
start = "# Names\nAcme\n\n  # more\nPyObjC\n\nClaude Code"
words.write_text(start)
check("dictionary: a term is added at the end; comments, blank lines and the rest stay as they are",
      D.add_term(words, "Zoë 😀") is None and words.read_text() == start + "\nZoë 😀\n", repr(words.read_text()))
check("dictionary: terms as hark.py reads them, in the file's order", D.terms(words) == ["Acme", "PyObjC", "Claude Code", "Zoë 😀"])
before = words.read_bytes()
check("dictionary: a term that is there is not added again", D.add_term(words, "PyObjC") == "PyObjC" and words.read_bytes() == before)
check("dictionary: nor one that differs only in capitals — the spelling that is there is named", D.add_term(words, "pyobjc") == "PyObjC" and D.add_term(words, "ZOË 😀") == "Zoë 😀" and words.read_bytes() == before)
check("dictionary: removing takes out that line and nothing else", D.remove_term(words, "PyObjC") is True and words.read_text() == "# Names\nAcme\n\n  # more\n\nClaude Code\nZoë 😀\n", repr(words.read_text()))
before = words.read_bytes()
check("dictionary: removing what is not there changes nothing (capitals count)", D.remove_term(words, "acme") is False and D.remove_term(words, "Nobody") is False and words.read_bytes() == before)
words.write_text("# Acme\nAcme\n  Acme  \nOther\n")
check("dictionary: every line with that term goes; a comment that names it stays", D.remove_term(words, "Acme") and words.read_text() == "# Acme\nOther\n", repr(words.read_text()))
words.write_bytes(b"\xef\xbb\xbf# names\r\nZo\xc3\xab\r\n")
check("dictionary: a byte-order mark and Windows line breaks are kept", D.add_term(words, "Hark") is None and words.read_bytes() == b"\xef\xbb\xbf# names\r\nZo\xc3\xab\r\nHark\r\n"
      and D.remove_term(words, "Zoë") and words.read_bytes() == b"\xef\xbb\xbf# names\r\nHark\r\n", repr(words.read_bytes()))
utf16 = "Zoë\nClaude Code\n".encode("utf-16"); words.write_bytes(utf16)
check("dictionary: a file that is not UTF-8 is refused and left alone", refuses(D.add_term, words, "Hark") and refuses(D.remove_term, words, "Zoë") and refuses(D.terms, words) and words.read_bytes() == utf16)
words.write_text("One\n"); words.chmod(0o600); D.add_term(words, "Two")
check("dictionary: the file keeps its permissions", stat.S_IMODE(words.stat().st_mode) == 0o600 and words.read_text() == "One\nTwo\n")
words.chmod(0o400)
check("dictionary: a read-only file is left alone, and nothing is left beside it",
      refuses(D.add_term, words, "Three", kind=OSError) and refuses(D.remove_term, words, "One", kind=OSError) and words.read_text() == "One\nTwo\n"
      and sorted(entry.name for entry in SCRATCH.iterdir() if entry.name.startswith("words")) == ["words.txt"])
words.chmod(0o600)
link = SCRATCH / "words-link.txt"; link.symlink_to(words); D.add_term(link, "Three")
check("dictionary: a symbolic link stays a link", link.is_symlink() and words.read_text() == "One\nTwo\nThree\n")
link.unlink()

# ------------------------------------------------------------------ the tables of the config file
toml = SCRATCH / "table.toml"
ODD = {'say "hi"': 'He said "hi" and \'bye\'', "back\\slash": "C:\\Users\\zoë\\", "Zoë à la carte": "naïve café — “quoted”", "emoji 😀": "👍🏽 and 🇨🇭",
       "lines": "first\nsecond\n\tthird", "# not a comment": "[not] a = table", "a = b": "x # y", "'single'": "it's", "odd": "nul \x00 del \x7f sep \u2028 bell \x07", "": "empty phrase",
       "trailing space ": " leading space", '"""': "'''", "日本語": "かな"}
check("table: no file — it is created holding just the table", D.write_table(toml, "replacements", ODD) == ODD and tomllib.loads(toml.read_text()) == {"replacements": ODD}, repr(toml.read_text()))
check("table: every entry is written on one line", toml.read_text().count("\n") == len(ODD) + 1)
check("table: quotes, backslashes, accents, emoji and line breaks come back as they went in", list(tomllib.loads(toml.read_text())["replacements"].items()) == list(ODD.items()))
before = toml.read_bytes()
check("table: writing the same again leaves the file alone", D.write_table(toml, "replacements", ODD) == ODD and toml.read_bytes() == before)
toml.unlink()
check("table: no file and nothing to write — no file", D.write_table(toml, "snippets", {}) == {} and not toml.exists())
check("table: no file but an example — the file starts from the example, which stays as it is around the new line",
      D.change_table(toml, "replacements", lambda table: table.update({"teh": "the"}), hark.HOME / "config.example.toml") == {"teh": "the"}
      and toml.read_text() == EXAMPLE.replace('# "cloud code" = "Claude Code"\n', '# "cloud code" = "Claude Code"\n"teh" = "the"\n') and toml.read_text() != EXAMPLE, toml.read_text()[-600:])
mine = ('# mine\nhotkey = "fn"   # the key\nvocabulary = """\nlong\n[replacements]\n"""\nlist = [\n  "a",  # [snippets]\n  "b",\n]\n\n'
        '[styles]\n"Notes" = "casual"\n\n  [transforms]  # kept\n"Polish" = \'\'\'Rewrite\n[replacements]\n"x" = "y"\n\'\'\'\n# the end')
toml.write_text(mine)
check("table: a missing table is added at the end, and all that was there stays byte for byte",
      D.write_table(toml, "replacements", {"teh": "the"}) == {"teh": "the"} and toml.read_text() == mine + '\n\n[replacements]\n"teh" = "the"\n', repr(toml.read_text()[len(mine):]))
tricky = ('# mine\r\nhotkey = "fn"\r\n\r\n[snippets] # said aloud\r\n# cue = text\r\n"sig" = "Best,\\nZoë"   # mine\r\n\r\n# about the next one\r\n'
          "'addr' = '''\r\n1 Main St\r\n[replacements]\r\n'''\r\nplain = 'kept as written'\r\n\r\n# before replacements\r\n[replacements]\r\n\"a\" = \"b\"\r\n\r\n[transforms]\r\n\"Polish\" = \"x\"")
toml.write_bytes(tricky.encode())
def wrote(): return toml.read_bytes().decode()
D.change_table(toml, "snippets", lambda table: table.update({"new": "N\nn"}))
check("table: a new entry follows the last one of its table; Windows line breaks are kept; nothing else moves",
      wrote() == tricky.replace("plain = 'kept as written'\r\n", "plain = 'kept as written'\r\n\"new\" = \"N\\nn\"\r\n"), repr(wrote()))
D.change_table(toml, "snippets", lambda table: table.update({"sig": "Cheers"}))
check("table: a changed entry is rewritten where it stood", '# cue = text\r\n"sig" = "Cheers"\r\n\r\n# about the next one\r\n' in wrote() and wrote().count("\r\n") == tricky.count("\r\n") + 1, repr(wrote()))
D.change_table(toml, "snippets", lambda table: table.pop("addr"))
check("table: an entry over several lines is removed whole; what is written by hand stays as written",
      wrote() == ('# mine\r\nhotkey = "fn"\r\n\r\n[snippets] # said aloud\r\n# cue = text\r\n"sig" = "Cheers"\r\n\r\n# about the next one\r\nplain = \'kept as written\'\r\n"new" = "N\\nn"\r\n'
                  '\r\n# before replacements\r\n[replacements]\r\n"a" = "b"\r\n\r\n[transforms]\r\n"Polish" = "x"'), repr(wrote()))
D.write_table(toml, "snippets", {})
check("table: emptied, its header and every comment stay",
      wrote() == '# mine\r\nhotkey = "fn"\r\n\r\n[snippets] # said aloud\r\n# cue = text\r\n\r\n# about the next one\r\n\r\n# before replacements\r\n[replacements]\r\n"a" = "b"\r\n\r\n[transforms]\r\n"Polish" = "x"', repr(wrote()))
D.change_table(toml, "transforms", lambda table: table.update({"More": "y"}))
check("table: the last line of the file gets its line break when something follows it", wrote().endswith('[transforms]\r\n"Polish" = "x"\r\n"More" = "y"\r\n'), repr(wrote()[-60:]))
toml.write_text("[replacements]")
check("table: a header alone at the end of the file", D.write_table(toml, "replacements", {"a": "b"}) == {"a": "b"} and toml.read_text() == '[replacements]\n"a" = "b"\n', repr(toml.read_text()))
toml.write_text('[ "replacements" ]\na.b = 1\na.c = 2\n"two" = 2\nwhen = 2026-12-16\n')
check("table: entries of other kinds stay as they are written", D.change_table(toml, "replacements", lambda table: table.update({"x": "y"}))["two"] == 2
      and toml.read_text() == '[ "replacements" ]\na.b = 1\na.c = 2\n"two" = 2\nwhen = 2026-12-16\n"x" = "y"\n', repr(toml.read_text()))
for broken in ('hotkey = "fn\n[replacements]\n"a" = "b"\n', "[replacements]\n\"a\" = \"b\"\n[replacements]\n", "\xff".encode("latin-1")):
    toml.write_bytes(broken if isinstance(broken, bytes) else broken.encode()); before = toml.read_bytes()
    check(f"table: a config file that is not TOML ({'not UTF-8' if isinstance(broken, bytes) else 'a mistake in it'}) is refused and left as it was",
          refuses(D.change_table, toml, "replacements", lambda table: table.update({"x": "y"})) and refuses(D.write_table, toml, "snippets", {}) and toml.read_bytes() == before
          and sorted(entry.name for entry in SCRATCH.iterdir() if entry.name.startswith("table")) == ["table.toml"])
for odd in ('replacements = { a = "b" }\n', 'replacements.a = "b"\n', '[[replacements]]\n"a" = "b"\n', '[replacements.inner]\n"a" = "b"\n', 'replacements = "text"\n'):
    toml.write_text(odd)
    check(f"table: written as {odd.splitlines()[0]!r}, it is refused and left as it was", refuses(D.change_table, toml, "replacements", lambda table: table.update({"x": "y"})) and toml.read_text() == odd)
toml.write_text('[replacements]\n"a" = "b"\n'); toml.chmod(0o400)
check("table: a read-only config file is left alone", refuses(D.write_table, toml, "replacements", {}, kind=OSError) and toml.read_text() == '[replacements]\n"a" = "b"\n')
toml.chmod(0o640); D.write_table(toml, "replacements", {"c": "d"})
check("table: the config file keeps its permissions", stat.S_IMODE(toml.stat().st_mode) == 0o640)

# Many changes one after the other, on a file with everything in it: after each, the table is what was
# asked for, and the file without the table's own lines is what it was.
dice, alphabet = random.Random(20261216), 'ab "\'\\#[]={}\n\t,.éß😀\u2028\x00\x1b—'
base = EXAMPLE + '\n[styles2]\n"x" = """\nmulti\n[snippets]\n"""\n'
toml.write_text(base)
expected, wrong = {"snippets": {}, "replacements": {}}, []
rest = {key: value for key, value in tomllib.loads(base).items() if key not in expected}
for step in range(400):
    name = dice.choice(list(expected))
    table = expected[name]
    if table and dice.random() < 0.4:
        del table[dice.choice(list(table))]
    else:
        key = dice.choice(list(table)) if table and dice.random() < 0.3 else "".join(dice.choice(alphabet) for _ in range(dice.randint(0, 6)))
        table[key] = "".join(dice.choice(alphabet) for _ in range(dice.randint(0, 12)))
    try:
        D.write_table(toml, name, table)
    except Refused as problem:
        wrong.append((step, str(problem)))
        break
    now = tomllib.loads(toml.read_text())
    if any(list(now[name].items()) != list(expected[name].items()) for name in expected) or {key: value for key, value in now.items() if key not in expected} != rest:
        wrong.append((step, "reads differently"))
        break
check("table: 400 changes in a row, with every awkward character — each reads back as asked, the rest of the file never changes", not wrong, repr(wrong))
D.write_table(toml, "snippets", {}); D.write_table(toml, "replacements", {})
check("table: … and with both tables emptied again the file is the one it started as, byte for byte", toml.read_text() == base)

# ------------------------------------------------------------------ the history file
past = SCRATCH / "past.jsonl"
check("history: no file, no entries", D.history(past) == [])
past.write_bytes(b'{"time": "t1", "app": "Notes", "text": "one"}\n\n{"time": "t2", "text": "two\xe2\x80\xa8lines"}\n{"time": "t3", "app": "Mail", "text": "caf\xc3\n[1, 2]\n"text"\n'
                 b'{"time": "t4", "app": "Mail", "kind": "command", "heard": "h", "text": "four"}\nnot json\n')
check("history: newest first; a line that cannot be read or is no entry is left out", [entry["time"] for entry in D.history(past)] == ["t4", "t2", "t1"] and D.history(past)[1]["text"] == "two\u2028lines")
check("history: only as many as asked for", [entry["time"] for entry in D.history(past, 2)] == ["t4", "t2"] and len(D.history(past, 1)) == 1)
with past.open("w") as file:
    for number in range(20000): file.write(json.dumps({"time": str(number), "text": "word " * (number % 40)}) + "\n")
check("history: of a long file only the end is read", [entry["time"] for entry in D.history(past, 500)] == [str(number) for number in range(19999, 19499, -1)] and past.stat().st_size > 1_000_000
      and len(D.history(past, 50, most=64 * 1024)) == 50)

# ------------------------------------------------------------------ the history: ids, corrections, recordings
store = SCRATCH / "store"; store.mkdir()
past, notes, kept = D.places(store)
def mode(path): return stat.S_IMODE(path.stat().st_mode)
def noted(): return [line for raw in notes.read_bytes().split(b"\n") if (line := D.decoded(raw))]   # the lines of the corrections file that can be read
def shown_ids(): return [entry["id"] for entry in D.shown(store)["entries"]]
check("history: no files — nothing listed, nothing counted, nothing to trim", D.shown(store) == {"total": 0, "corrected": 0, "audio_seconds": 0.0, "entries": []} and D.corrections(notes) == {} and D.trim(store, 0) == 0
      and not notes.exists() and not kept.exists())
old = b'{"time": "2026-12-01 10:00:00", "app": "Notes", "kind": "dictation", "heard": "send shavon the numbers", "text": "Send Shavon the numbers."}\n'   # as Hark wrote it before entries had ids
NEW = "20261216-091500-a1b2c3"
new = json.dumps({"id": NEW, "time": "2026-12-16 09:15:00", "app": "Mail", "kind": "dictation", "heard": "hello zoe", "text": "Hello Zoë.", "audio": NEW + ".wav"}, ensure_ascii=False).encode() + b"\n"
junk = b'{"time": "cut sho\nnot json\n[1, 2]\n\n' + b"x" * (2 * D.LINE + 7) + b"\n"   # lines that are no entries, one of them longer than any entry
pathy = b'{"id": "../../etc/passwd", "time": "t-path", "text": "an id that wants to be a path"}\n'
twice = b'{"id": "' + NEW.encode() + b'", "time": "t-twice", "text": "the same id again"}'   # … and the last line has no line break
past.write_bytes(old + junk + pathy + old + new + twice); past.chmod(0o600)
whole = past.read_bytes()
listed = D.shown(store)
ids = [entry["id"] for entry in listed["entries"]]
OLD1, OLD2, PATHY, TWICE = ids[4], ids[2], ids[3], ids[0]
import hashlib
check("ids: every entry has one — newest first, broken lines left out, all counted", [entry["time"] for entry in listed["entries"]] == ["t-twice", "2026-12-16 09:15:00", "2026-12-01 10:00:00", "t-path", "2026-12-01 10:00:00"]
      and listed["total"] == 5 and listed["corrected"] == 0 and listed["audio_seconds"] == 0.0, repr(listed)[:300])
check("ids: a new line keeps the id it was written with; an old line gets one made from its own bytes", ids[1] == NEW and OLD1 == "old-" + hashlib.sha256(old.strip()).hexdigest()[:16], repr(ids))
check("ids: each is an id and nothing else, and no two entries share one — not two lines that are the same, not a line that repeats an id, not an id that is a path",
      all(D.ID.fullmatch(name) for name in ids) and len(set(ids)) == 5 and OLD2 != OLD1 and TWICE != NEW and PATHY.startswith("old-"), repr(ids))
check("ids: the same every time the file is read", shown_ids() == ids and [name for name, entry, _ in D.scan(past) if entry] == ids[::-1])
check("ids: an entry as the page gets it", listed["entries"][1] == {"id": NEW, "time": "2026-12-16 09:15:00", "app": "Mail", "kind": "dictation", "heard": "hello zoe", "text": "Hello Zoë.", "has_audio": False, "correction": ""}
      and listed["entries"][0] == {"id": TWICE, "time": "t-twice", "app": "", "kind": "", "heard": "", "text": "the same id again", "has_audio": False, "correction": ""})
check("ids: only as many entries as asked for, the count over all of them", [entry["id"] for entry in D.shown(store, 2)["entries"]] == ids[:2] and D.shown(store, 2)["total"] == 5 and len(D.shown(store, 500)["entries"]) == 5)
check("ids: what is no id is refused before anything is looked for", all(refuses(D.entry_id, name) for name in ("", "short", "../x", "a/b", "..", "20261216.091500", "ABCDEFGH", "x" * 41, NEW + "\n", NEW + ".wav", " " + NEW, 5, None, [NEW]))
      and D.entry_id(NEW) == NEW and D.entry_id(OLD1) == OLD1)
check("correction: as typed → as stored; nothing, control characters, half characters and more than 5,000 characters are refused", D.correction("  Send Siobhan\r\nthe numbers.\t \n") == "Send Siobhan\nthe numbers."
      and D.correction("x" * 5000) == "x" * 5000 and all(refuses(D.correction, typed) for typed in ("", " \n ", "a\x00b", "bell \x07", "a\ud800b", "x" * 5001))
      and refuses(D.correction, "") == "Type what you said first.")

first = D.correct(store, OLD1, "Send Siobhan the numbers.")
check("correct: what was really said is noted in a file of its own, which only its owner can read — with a copy of the entry; the history file is not touched",
      first == (True, json.loads(old)) and mode(notes) == 0o600 and len(noted()) == 1 and past.read_bytes() == whole
      and {key: value for key, value in noted()[0].items() if key != "at"} == {"id": OLD1, "correction": "Send Siobhan the numbers.", "time": "2026-12-01 10:00:00", "app": "Notes", "kind": "dictation",
                                                                              "heard": "send shavon the numbers", "text": "Send Shavon the numbers.", "audio": ""}
      and re.fullmatch(r"\d{4}-\d\d-\d\d \d\d:\d\d:\d\d", noted()[0]["at"]) and list(noted()[0])[:3] == ["id", "at", "correction"], repr(notes.read_text()))
check("correct: the entry is listed with it, and counted — the other line with the same words is another entry", D.shown(store)["entries"][4]["correction"] == "Send Siobhan the numbers."
      and [entry["correction"] for entry in D.shown(store)["entries"][:4]] == [""] * 4 and D.shown(store)["corrected"] == 1)
was = notes.read_bytes()
check("correct: the same again changes nothing", D.correct(store, OLD1, "Send Siobhan the numbers.")[0] is False and notes.read_bytes() == was)
D.correct(store, OLD1, "Send Siobhan\nthe Q3 numbers.")
check("correct again: the new line stands in the place of the old one — one line for the entry, and the earlier words are gone from the file", len(noted()) == 1 and notes.read_bytes().count(b"\n") == 1 and b"Send Siobhan the numbers." not in notes.read_bytes()
      and D.shown(store)["entries"][4]["correction"] == "Send Siobhan\nthe Q3 numbers." and D.corrections(notes) == {OLD1: "Send Siobhan\nthe Q3 numbers."} and D.shown(store)["corrected"] == 1
      and mode(notes) == 0o600 and sorted(path.name for path in store.iterdir()) == ["corrections.jsonl", "history.jsonl"])
check("uncorrect: the correction's line is taken out of the file — nothing of it stays on the disk; the entry stays", D.uncorrect(store, OLD1) is True and notes.read_bytes() == b"" and D.corrections(notes) == {} and D.shown(store)["corrected"] == 0
      and D.shown(store)["entries"][4]["correction"] == "" and past.read_bytes() == whole and mode(notes) == 0o600 and sorted(path.name for path in store.iterdir()) == ["corrections.jsonl", "history.jsonl"])
was = notes.read_bytes()
check("uncorrect: an entry without a correction — nothing to do, nothing written", D.uncorrect(store, OLD1) is False and D.uncorrect(store, NEW) is False and notes.read_bytes() == was)
check("an id that no entry has is refused, whatever is asked", refuses(D.correct, store, "20200101-000000-ffffff", "x") == "That entry is not in the history any more." and refuses(D.uncorrect, store, "20200101-000000-ffffff")
      and refuses(D.delete, store, "20200101-000000-ffffff") and refuses(D.find, store, "../../etc/passwd") and notes.read_bytes() == was and past.read_bytes() == whole)
with notes.open("ab") as file: file.write(b'not json\n{"id": 5, "correction": "x"}\n{"id": "' + OLD2.encode() + b'", "correction": ""}\n{"id": "' + OLD2.encode() + b'", "at": "cut sho')   # … a crash, a full disk
check("corrections: lines that cannot be read hide only themselves", D.corrections(notes) == {} and D.shown(store)["corrected"] == 0)
D.correct(store, NEW, "Hello Zoë, it's Siobhan.")
check("corrections: … and the next change takes them out of the file, which then holds the corrections and nothing else", D.corrections(notes) == {NEW: "Hello Zoë, it's Siobhan."}
      and notes.read_bytes().count(b"\n") == 1 and notes.read_bytes().startswith(b'{"id": "' + NEW.encode()) and D.shown(store)["corrected"] == 1, repr(notes.read_bytes()[-200:]))

# the recordings
sound = hark.wav16(tone())
check("keep: a recording is written for an entry among the newest — in a folder and a file that only their owner can read, and nothing is left beside it",
      D.keep(store, NEW, sound) is True and mode(kept) == 0o700 and [path.name for path in kept.iterdir()] == [NEW + ".wav"] and mode(kept / (NEW + ".wav")) == 0o600 and (kept / (NEW + ".wav")).read_bytes() == sound)
with wave.open(str(kept / (NEW + ".wav"))) as read:
    check("keep: it is a WAV file of 16 kHz, mono, 16 bits", (read.getnchannels(), read.getframerate(), read.getsampwidth(), read.getnframes()) == (1, 16000, 2, 16000))
check("keep: no recording for an entry that is gone from the history (deleted meanwhile), and none under a name that is no id", D.keep(store, "20200101-000000-ffffff", sound) is False and refuses(D.keep, store, "../outside", sound)
      and [path.name for path in kept.iterdir()] == [NEW + ".wav"] and not (store.parent / "outside.wav").exists())
check("keep: the entry is listed with its recording, and the seconds are counted", D.shown(store)["entries"][1]["has_audio"] is True and [entry["has_audio"] for entry in D.shown(store)["entries"]].count(True) == 1
      and D.shown(store)["audio_seconds"] == 1.0 and D.recording(store, NEW) == kept / (NEW + ".wav"))
D.correct(store, NEW, "Hello Zoë, this is Siobhan.")
check("correct: a correction names the recording that goes with it", noted()[-1]["audio"] == NEW + ".wav" and noted()[-1]["correction"] == "Hello Zoë, this is Siobhan." and noted()[-1]["text"] == "Hello Zoë.")
size = len(sound)
def record(name, age):   # a recording that was made `age` days ago
    (kept / f"{name}.wav").write_bytes(sound); os.utime(kept / f"{name}.wav", (time.time() - 86400 * age,) * 2)
record(PATHY, 9); record("20261201-000000-00000b", 8); record("20261202-000000-00000c", 7); record("20261203-000000-00000d", 6); os.utime(kept / (NEW + ".wav"), (time.time() - 86400 * 30,) * 2)
D.correct(store, PATHY, "An old one, with a correction.")
(kept / "half.wav.part").write_bytes(b"RIFF"); (kept / "notes.txt").write_bytes(b"mine"); (kept / "Not An Id.wav").write_bytes(sound)
def recordings(): return sorted(path.name for path in kept.iterdir())
check("trim: within the limit nothing is deleted — but what a killed Hark left half-written goes", D.trim(store, 3 * size) == 0 and recordings() == sorted([NEW + ".wav", PATHY + ".wav", "20261201-000000-00000b.wav", "20261202-000000-00000c.wav",
                                                                                                                                                       "20261203-000000-00000d.wav", "notes.txt", "Not An Id.wav"]), repr(recordings()))
check("trim: beyond the limit the oldest recording without a correction goes, and no more than needed; those with a correction do not count and stay, however old",
      D.trim(store, 2 * size) == 1 and recordings() == sorted([NEW + ".wav", PATHY + ".wav", "20261202-000000-00000c.wav", "20261203-000000-00000d.wav", "notes.txt", "Not An Id.wav"]), repr(recordings()))
notes.chmod(0)
check("trim: when the corrections cannot be read, nothing is deleted", refuses(D.trim, store, 0, kind=OSError) and len(recordings()) == 6)
notes.chmod(0o600)
check("trim: a limit of nothing leaves the recordings with a correction, and the files that are not Hark's", D.trim(store, 0) == 2 and recordings() == sorted([NEW + ".wav", PATHY + ".wav", "notes.txt", "Not An Id.wav"]), repr(recordings()))
check("counts: the seconds of all recordings that are kept", D.shown(store)["audio_seconds"] == 2.0 and D.shown(store)["corrected"] == 2)

# deleting
lines = len(noted())
(kept / (NEW + ".wav.part")).write_bytes(b"RIFF half")   # … and what a Hark that was killed while writing this entry's recording left
check("delete: the entry's line leaves the history file — every other entry's line stays byte for byte, the last one gets its line break, the file is its owner's alone and nothing is left beside it",
      D.delete(store, NEW) is True and past.read_bytes() == old + pathy + old + twice + b"\n" and mode(past) == 0o600 and sorted(path.name for path in store.iterdir()) == ["corrections.jsonl", "history.jsonl", "kept"])
check("delete: … the lines that were no entries (cut short, not JSON, overlong) go with it: the page lists them nowhere, so nothing else could remove them", b"cut sho" not in past.read_bytes() and b"not json" not in past.read_bytes() and b"xxxx" not in past.read_bytes())
check("delete: … its recording is removed, a half-written one too, and its correction is gone from the corrections file — not a word of it is left there", recordings() == sorted([PATHY + ".wav", "notes.txt", "Not An Id.wav"])
      and len(noted()) == lines - 1 and NEW not in D.corrections(notes) and NEW.encode() not in notes.read_bytes() and b"Zo\xc3\xab" not in notes.read_bytes() and mode(notes) == 0o600, repr(notes.read_bytes()[:300]))
check("delete: the entries that are left keep their ids — and the line that repeated the deleted one's id now has it, without the correction", shown_ids() == [NEW, OLD2, PATHY, OLD1]
      and D.shown(store)["entries"][0]["text"] == "the same id again" and D.shown(store)["entries"][0]["correction"] == "" and D.shown(store)["total"] == 4 and D.shown(store)["corrected"] == 1)
check("delete: an entry without a recording or a correction — only its line goes; the same line elsewhere in the file stays", D.delete(store, OLD2) is False and past.read_bytes() == old + pathy + twice + b"\n"
      and len(noted()) == lines - 1 and shown_ids() == [NEW, PATHY, OLD1] and recordings() == sorted([PATHY + ".wav", "notes.txt", "Not An Id.wav"]))
past.chmod(0o400)
check("delete: when the history file cannot be written, the file is left as it is and the entry stays listed, to be deleted again — its correction and its recording went first",
      refuses(D.delete, store, PATHY, kind=OSError) and past.read_bytes() == old + pathy + twice + b"\n" and shown_ids() == [NEW, PATHY, OLD1] and D.shown(store)["entries"][1]["has_audio"] is False
      and D.shown(store)["entries"][1]["correction"] == "" and sorted(path.name for path in store.iterdir()) == ["corrections.jsonl", "history.jsonl", "kept"])
past.chmod(0o600)
check("delete: … and it is, once the file can be written; when the last entry has gone, nothing is left in the history file", D.delete(store, PATHY) is False and D.delete(store, NEW) is False and D.delete(store, OLD1) is False
      and past.read_bytes() == b"" and D.shown(store)["total"] == 0 and recordings() == ["Not An Id.wav", "notes.txt"] and mode(past) == 0o600)
check("the corrections file holds what holds and nothing else: after all that, not one of the corrections that were written is left in it", notes.read_bytes() == b"" and D.corrections(notes) == {})
shutil.rmtree(kept); notes.unlink(); past.unlink()

# a corrections file as Hark wrote it before the file was kept tidy: only ever added to, the latest line for an entry counting, "removed" lines
A, B, C, E = "20261216-080000-00000a", "20261216-080100-00000b", "20261216-080200-00000c", "20261216-080300-00000e"
def said(name, words): return json.dumps({"id": name, "time": f"t-{name[-1]}", "app": "Notes", "kind": "dictation", "heard": words.lower(), "text": words}).encode() + b"\n"
def fixed_line(name, words, more=b""): return b'{"id": "' + name.encode() + b'",  "at": "2026-12-16 08:30:00", "correction": "' + words + b'", "text": "typed ' + words + b'"' + more + b"}"
def gone_line(name): return b'{"id": "' + name.encode() + b'", "at": "2026-12-16 08:31:00", "removed": true}'
stays_a, stays_e = fixed_line(A, b"ALPHA second", b', "extra": [1,  2]'), fixed_line(E, b"ECHO said")   # (written with spaces of their own: carried over byte for byte or not at all)
def before():
    """A (corrected twice), B (corrected, taken back; still in the history), C (corrected, then deleted: no entry any more), E (corrected)."""
    past.write_bytes(said(A, "Alpha.") + said(B, "Bravo.") + said(E, "Echo.")); past.chmod(0o644)
    notes.write_bytes(b"\n".join([fixed_line(A, b"ALPHA first"), fixed_line(B, b"BRAVOWORD"), fixed_line(C, b"CHARLIEWORD"), stays_a, gone_line(B), b'{"id": "cut sho', stays_e, gone_line(C)]) + b"\n"); notes.chmod(0o644)
    shutil.rmtree(kept, ignore_errors=True)
TIDY = stays_a + b"\n" + stays_e + b"\n"
before()
check("an older corrections file is read as it was meant: the latest line for an entry counts, and one that was taken back leaves none", D.corrections(notes) == {A: "ALPHA second", E: "ECHO said"} and D.shown(store)["corrected"] == 2
      and [entry["correction"] for entry in D.shown(store)["entries"]] == ["ECHO said", "", "ALPHA second"])
check("an older corrections file: deleting an entry that has only lines that no longer hold takes them out all the same — and with them every other line that no longer holds; what holds stays byte for byte",
      D.delete(store, B) is False and notes.read_bytes() == TIDY and mode(notes) == 0o600 and mode(past) == 0o600 and sorted(path.name for path in store.iterdir()) == ["corrections.jsonl", "history.jsonl"], repr(notes.read_bytes()))
before()
check("an older corrections file: so does “Not wrong after all” on such an entry, though it has nothing to take back", D.uncorrect(store, B) is False and notes.read_bytes() == TIDY and mode(notes) == 0o600)
before()
check("an older corrections file: so does a new correction, which stands where the entry's line stood", D.correct(store, A, "ALPHA third")[0] is True and noted()[0]["correction"] == "ALPHA third" and len(noted()) == 2
      and notes.read_bytes().endswith(b"\n" + stays_e + b"\n") and not any(word in notes.read_bytes() for word in (b"first", b"second", b"BRAVOWORD", b"CHARLIEWORD", b"removed", b"cut sho")))
before()
(store / "history.jsonl.new").write_bytes(b"DELTAWORD"); (store / "corrections.jsonl.new").write_bytes(b"DELTAWORD"); kept.mkdir(); (kept / (A + ".wav.part")).write_bytes(b"RIFF half"); (kept / (E + ".wav")).write_bytes(b"RIFF whole")
whole = past.read_bytes()
check("tidy: without waiting for a change — the older corrections file is written anew with only what holds, and what a killed Hark left half-done beside the files is removed; the history file is not touched",
      D.tidy(store) is True and notes.read_bytes() == TIDY and mode(notes) == 0o600 and past.read_bytes() == whole and sorted(path.name for path in store.iterdir()) == ["corrections.jsonl", "history.jsonl", "kept"]
      and [path.name for path in kept.iterdir()] == [E + ".wav"], repr(sorted(path.name for path in store.iterdir())))
stamp = notes.stat().st_ino
check("tidy: a folder that is tidy is left alone — nothing is written; and with no files at all there is nothing to do", D.tidy(store) is False and notes.stat().st_ino == stamp and notes.read_bytes() == TIDY
      and D.tidy(SCRATCH / "nothing here") is False and not (SCRATCH / "nothing here").exists())
opened, really = [], os.open
def watched(path, flags, mode=0o777, **more):
    if flags & os.O_CREAT: opened.append((Path(path).name, oct(mode)))
    return really(path, flags, mode, **more)
before(); os.open = watched
try: D.correct(store, B, "Bravo again."); D.delete(store, A)
finally: os.open = really
check("the files that a change writes the corrections and the history through are their owner's alone from the first byte, and a wider file is not left wider", opened == [("corrections.jsonl.new", "0o600")] * 2 + [("history.jsonl.new", "0o600")]
      and mode(notes) == 0o600 and mode(past) == 0o600, repr(opened))
D.correct(store, E, "Line separator and paragraph separator.")
check("a correction with a line separator in it (U+2028, U+2029: pasted from a web page) is one line to every reader, and reads back as typed", len(notes.read_text().splitlines()) == notes.read_bytes().count(b"\n") == 2
      and D.corrections(notes)[E] == "Line separator and paragraph separator." and all(json.loads(line) for line in notes.read_text().splitlines()), repr(notes.read_bytes()[-120:]))
notes.unlink(); past.unlink(); shutil.rmtree(kept, ignore_errors=True)

# what a correction offers for the dictionary
S = D.suggestions
check("suggestions: the system's word list (2.5 MB) is not read when Hark's files are imported — only when a suggestion first needs it", D.listed_words is None)
check("suggestions: a name in the middle of a sentence that Hark did not write", S("Can you send Siobhan the Q3 numbers?", "Can you send Shavon the Q3 numbers?", ()) == ["Siobhan"])
check("suggestions: capitals inside a word, digits among letters, and names of several words as one term", S("I'm using Claude Code with PyObjC on my M5.", "I'm using cloud code with pie obj c on my m5.", ()) == ["Claude Code", "PyObjC", "M5"])
check("suggestions: the capital that begins a sentence does not count — unless the typed text has no such word", S("The Siobhan thing. Then we left.", "The shavon thing. Then we left.", ()) == ["Siobhan"]
      and S("Siobhan called. Saoirse too.", "Shavon called. Sersha too.", ()) == ["Siobhan", "Saoirse"])
check("suggestions: not what the typed text has as it is, not what the dictionary has in any capitals, not “I”, not plain numbers or times",
      S("I think I'm seeing Siobhan O'Neill on Monday at 3pm, in 2026, at 10:30.", "I think I'm seeing Shavon O'Neill on Monday at 3 PM, in 2026, at 10:30.", ("monday",)) == ["Siobhan O'Neill"]
      and S("Ask Siobhan about Claude Code", "Ask shavon about cloud code", ("siobhan", "CLAUDE CODE")) == [] and S("hello world", "hello word", ()) == [])
TABLE = [   # typed text, correction, offered
    ("Banks for coming.", "Thanks for coming.", []),
    ("Can you send Shavon the Q3 numbers?", "Ask Siobhan about the kubectl notes.", ["Siobhan"]),
    ("Shavon said so.", "Siobhan said so.", ["Siobhan"]),
    ("sounds good see you tomorrow", "Sounds good, see you tomorrow.", []),
    ("okay let's go", "Okay, let's go.", []),
    ("I asked cloud code.", "I asked Claude Code.", ["Claude Code"]),
    ("running the tests on gpt four", "Running the tests on GPT-4.", ["GPT-4"]),
    ("email mark about it", "Email Mark about it.", ["Mark"]),
]
ORDINARY = ("Thanks", "Ask", "Coming", "Running", "Sounds", "Asked", "Tests", "Really", "Used", "Okay", "Email", "Gonna", "Let's", "Isn't", "Can't", "Follow-up", "We've", "You'll", "They’ll", "Emails", "Apps")
check("suggestions: an ordinary word that begins a sentence is not offered, a name there is — the table of examples", all(S(correction, typed, ()) == offered for typed, correction, offered in TABLE),
      repr([(correction, S(correction, typed, ())) for typed, correction, offered in TABLE if S(correction, typed, ()) != offered]))
check("suggestions: ordinary — in the system's word list in lower case, also without a common ending, or one of a few everyday words the list lacks; a name is not, though the list has it with a capital",
      all(D.ordinary(word) for word in ORDINARY) and not any(D.ordinary(word) for word in ("Siobhan", "Saoirse", "Kubernetes", "Zoë", "Xcode", "Qwen")) and len(D.listed_words) > 100000 and "Mark" not in D.listed_words,
      repr([word for word in ORDINARY if not D.ordinary(word)]))
check("suggestions: more of the kind — a sentence's first word after a full stop, a contraction, an everyday word the typed text lacks", S("Thanks. Sounds good. Let's go. Okay? Yep.", "banks", ()) == []
      and S("Thanks, Siobhan. Running late.", "banks", ()) == ["Siobhan"] and S("We've got the numbers. You'll see. Emails went out.", "Weave got the numbers. Yule see. E-mails went out.", ()) == []
      and S("Siobhan's here. We've met Saoirse.", "Shavon's here. Weave met Sersha.", ()) == ["Siobhan's", "Saoirse"])
listed_before, D.listed_words, D.WORDS = D.listed_words, None, SCRATCH / "no such word list"
check("suggestions: without the word list a capital that begins a sentence does not count at all — the others count as before", S("Siobhan said so. Thanks.", "Shavon said so.", ()) == [] and S("Ask Siobhan about GPT-4 and PyObjC.", "x", ()) == ["Siobhan", "GPT-4", "PyObjC"]
      and D.listed_words == frozenset())
D.listed_words, D.WORDS = listed_before, Path("/usr/share/dict/words")
check("suggestions: three at most, each once, and never a shout", S("Meet Anna, Bob, Cleo, Dora and Anna", "meet", ()) == ["Anna", "Bob", "Cleo"] and S("STOP SHOUTING AT ME NOW PLEASE", "stop", ()) == [])

# ------------------------------------------------------------------ the server, over HTTP
HEADERS = {  # of the contract: on every answer
    "Cache-Control": "no-store", "Referrer-Policy": "no-referrer", "X-Content-Type-Options": "nosniff", "X-Frame-Options": "DENY",
    "Cross-Origin-Resource-Policy": "same-origin", "Cross-Origin-Opener-Policy": "same-origin",
    "Content-Security-Policy": "default-src 'none'; script-src 'self'; style-src 'self'; img-src 'self' data:; connect-src 'self'; media-src blob:; form-action 'none'; base-uri 'none'; frame-ancestors 'none'",
}
JSON = "application/json; charset=utf-8"
answers, flawed = [], []   # every answer seen, and those whose headers are not the contract's

class Answer:
    def __init__(self, status, headers, body, whole=True):
        self.status, self.headers, self.body = status, {name.lower(): value for name, value in headers}, body
        self.kind = self.headers.get("content-type", "")
        try: self.json = json.loads(body) if self.kind == JSON else None
        except ValueError: self.json = None
        if not status:
            return   # the connection was closed without an answer
        answers.append(self)
        if any(self.headers.get(name.lower()) != value for name, value in HEADERS.items()) or any(name.startswith("access-control") for name in self.headers) \
                or whole and self.headers.get("content-length") != str(len(body)):
            flawed.append((status, self.headers))

    def problem(self, status):
        """Whether this is a refusal as the contract has it: that status, and a Problem in JSON with one sentence."""
        return (self.status == status and self.kind == JSON and isinstance(self.json, dict) and self.json.keys() == {"ok", "error"} and self.json["ok"] is False
                and isinstance(self.json["error"], str) and self.json["error"].endswith(".") and len(self.json["error"]) > 10)

def port_of(address): return int(address.split(":")[2].split("/")[0])
def base_of(address): return "/" + address.split("/", 3)[3]

def get(address, name="", method="GET", headers=None, body=None, base=None):
    """One request to the server at `address`, for BASE + name (or another base)."""
    connection = http.client.HTTPConnection("127.0.0.1", port_of(address), timeout=10)
    try:
        connection.request(method, (base_of(address) if base is None else base) + name, body=body, headers=headers or {})
        response = connection.getresponse()
        return Answer(response.status, response.getheaders(), response.read(), whole=method != "HEAD")
    finally:
        connection.close()

def raw(address, request):
    """The same, with the request written out by hand: for what http.client would not send."""
    with socket.create_connection(("127.0.0.1", port_of(address)), timeout=10) as connection:
        connection.sendall(request.replace(b"{BASE}", base_of(address).encode()).replace(b"{PORT}", str(port_of(address)).encode()))
        connection.shutdown(socket.SHUT_WR)   # that was all
        data = b""
        try:
            while chunk := connection.recv(65536): data += chunk
        except ConnectionResetError:
            pass   # (the server had not read all of it: what came before counts)
    head, _, body = data.partition(b"\r\n\r\n")
    lines = head.decode("latin-1").split("\r\n")
    return Answer(int(lines[0].split()[1]) if lines[0] else 0, [tuple(line.split(": ", 1)) for line in lines[1:]], body)

def bare(answer): return answer.status == 404 and answer.body == b"" and "content-type" not in answer.headers   # the answer to whoever does not show the secret

token = ""
def post(address, name, content, drop=(), **headers):
    """A change, sent the way the page sends it — with some of that left out or replaced."""
    sent = {"Content-Type": "application/json", "X-Hark-Token": token, "Origin": address[:address.index("/", 8)], "Sec-Fetch-Site": "same-origin"}
    sent.update({key.replace("_", "-"): value for key, value in headers.items()})
    for key in drop: del sent[key]
    return get(address, "api/" + name, "POST", sent, content if isinstance(content, bytes) else json.dumps(content).encode())

home = SCRATCH / "files"; home.mkdir()
person = stand_in(home)
config_file, words, past = home / "config.toml", home / "dictionary.txt", home / "history.jsonl"
check("stand-in: the files are created — the config from the example, a history only its owner can read",
      config_file.read_text() == EXAMPLE and words.read_text().startswith("# Names") and past.read_bytes() == b"" and stat.S_IMODE(past.stat().st_mode) == 0o600)
dist = SCRATCH / "dist"; (dist / "sub").mkdir(parents=True)
PAGE = b'<!doctype html><title>Hark settings</title><script type="module" src="./chunk-ab12cd34.js"></script><link rel="stylesheet" href="./chunk-ab12cd34.css"><div id="app"></div>\n'
(dist / "index.html").write_bytes(PAGE); (dist / "chunk-ab12cd34.js").write_bytes("console.log('é')\n".encode()); (dist / "chunk-ab12cd34.css").write_bytes(b"body{margin:0}\n")
(dist / "icon.svg").write_bytes(b"<svg xmlns='http://www.w3.org/2000/svg'/>"); (dist / "notes.txt").write_bytes(b"not for the browser"); (dist / "bad name.js").write_bytes(b"1")
(dist / "sub/inner.js").write_bytes(b"1"); (SCRATCH / "outside.js").write_bytes(b"outside"); (dist / "link.js").symlink_to(SCRATCH / "outside.js")
main = Main()
app = settings_web.App(person, hark)
server = settings_web.Server(app, main, hark.log, dist=dist)
check("server: nothing listens until the address is asked for", not server.running())
address = server.address()
secrets_seen = {base_of(address).strip("/")}
check("server: its address is on 127.0.0.1, on a port of its own, behind a long random part", address.startswith("http://127.0.0.1:") and address.endswith("/") and len(base_of(address)) >= 40
      and server.address() == address and server.listener.server_address[0] == "127.0.0.1")

page = get(address)
check("page: BASE gives the built index.html", page.status == 200 and page.body == PAGE and page.kind == "text/html; charset=utf-8")
check("page: opened from the menu or typed (Sec-Fetch-Site: none), or reloaded from itself", get(address, headers={"Sec-Fetch-Site": "none"}).body == PAGE and get(address, headers={"Sec-Fetch-Site": "same-origin"}).body == PAGE)
files = {name: get(address, name, headers={"Sec-Fetch-Site": "same-origin"}) for name in ("chunk-ab12cd34.js", "chunk-ab12cd34.css", "icon.svg", "index.html")}
check("page: its built files, each as what it is", [(found.status, found.kind) for found in files.values()] == [(200, "text/javascript; charset=utf-8"), (200, "text/css; charset=utf-8"), (200, "image/svg+xml"), (200, "text/html; charset=utf-8")]
      and files["chunk-ab12cd34.js"].body == "console.log('é')\n".encode() and files["index.html"].body == PAGE)
outside = ["notes.txt", "bad%20name.js", "bad name.js", "sub/inner.js", "sub", "sub/", "link.js", "../outside.js", "..%2foutside.js", "%2e%2e/outside.js", "..", "../", "./index.html", "/index.html",
           "index.html/", "INDEX.HTML", "chunk-ab12cd34.js%00", "../../settings_web.py", "..%2f..%2fsettings_web.py", "%2e%2e%2f%2e%2e%2fhark.py", "api", "api/", "api/nothing", "api/state/", "missing.js"]
found = [get(address, name) if " " not in name else raw(address, b"GET {BASE}" + name.encode() + b" HTTP/1.1\r\nHost: 127.0.0.1:{PORT}\r\n\r\n") for name in outside]
check("page: nothing else is served — no other kind of file, no folder, no link, no way out with .. or %2f", all(answer.problem(404) or answer.status == 400 and name == "bad name.js" for name, answer in zip(outside, found)),
      repr([(name, answer.status) for name, answer in zip(outside, found) if answer.status != 404]))

state = get(address, "api/state", headers={"Sec-Fetch-Site": "same-origin"})
token = (state.json or {}).get("token", "")
shape = {"token": str, "dictionary": list, "vocabulary": list, "replacements": list, "snippets": list, "choices": list, "switches": list, "history_kept": bool, "limits": dict, "problem": str}
check("state: every field of the contract, each of its kind", state.status == 200 and state.kind == JSON and state.json.keys() == shape.keys() and all(type(state.json[key]) is kind for key, kind in shape.items()), repr(state.body[:300]))
check("state: the token is a second secret", len(token) >= 40 and token not in address)
check("state: the limits", state.json["limits"] == {"term": 100, "phrase": 200, "text": 5000})
choices = {choice["key"]: choice for choice in state.json["choices"]}
check("state: the choices carry their titles, values and options from hark.py's own tables",
      list(choices) == ["cleanup", "style", "insert"] and all(choice.keys() == {"key", "title", "value", "note", "options"} for choice in choices.values())
      and choices["cleanup"]["options"] == [{"value": level, "title": title} for level, title in hark.LEVELS.items()] and choices["cleanup"]["value"] == "light" and choices["cleanup"]["title"] == "Clean-up"
      and [option["value"] for option in choices["style"]["options"]] == ["auto", *hark.STYLES] and all(option.keys() == {"value", "title"} and option["title"] for option in choices["style"]["options"])
      and choices["style"]["value"] == "auto"
      and choices["insert"]["options"] == [{"value": way, "title": title} for way, title in hark.INSERTS.items()] and choices["insert"]["value"] == "type", repr(choices))
check("state: a choice's note says when it has no effect (here: no clean-up model)", "clean-up model is not loaded" in choices["cleanup"]["note"] and "clean-up model" in choices["style"]["note"])
switches = {switch["key"]: switch for switch in state.json["switches"]}
check("state: the switches carry their titles and hints, and are on or off as the config says",
      all(switch.keys() == {"key", "title", "hint", "value"} and switch["title"] and switch["hint"] and switch["value"] is getattr(person.config, key) for key, switch in switches.items())
      and {"hands_free", "press_enter", "mute_while_recording", "history", "log_transcripts"} <= switches.keys() and all(type(hark.DEFAULTS[key]) is bool for key in switches))
check("state: Keep recordings is a switch, off unless asked for, right after Keep history; its hint says what is kept, where, and that it needs Keep history",
      switches["keep_audio"]["title"] == "Keep recordings" and switches["keep_audio"]["value"] is False and list(switches)[list(switches).index("history") + 1] == "keep_audio"
      and all(word in switches["keep_audio"]["hint"] for word in ("Keep history", "sound", "Application Support", "only you can read")), repr(switches.get("keep_audio")))
check("state: nothing in it yet", state.json["dictionary"] == [] and state.json["replacements"] == [] and state.json["snippets"] == [] and state.json["history_kept"] is False and state.json["problem"] == "")

def done(answer, changed):
    """Whether this is a Done as the contract has it, with the full new state."""
    return (answer.status == 200 and answer.kind == JSON and answer.json.keys() == {"ok", "changed", "said", "state"} and answer.json["ok"] is True and answer.json["changed"] is changed
            and isinstance(answer.json["said"], str) and answer.json["said"].endswith(".") and answer.json["state"].keys() == shape.keys() and answer.json["state"]["token"] == token)
def table(name): return tomllib.loads(config_file.read_text()).get(name)
def terms(): return [line for line in words.read_text().splitlines() if not line.startswith("#")]

# the dictionary
added = post(address, "dictionary", {"action": "add", "term": "  Siobhan  "})
check("dictionary: a term is added — in the file, in the answer's state, and said", done(added, True) and added.json["said"] == "Added “Siobhan”." and added.json["state"]["dictionary"] == ["Siobhan"] and terms() == ["Siobhan"], repr(added.body[:200]))
for term in ("zebra", "Ångström", "Claude Code", "apple 😀"): post(address, "dictionary", {"action": "add", "term": term})
again, other = post(address, "dictionary", {"action": "add", "term": "Siobhan"}), post(address, "dictionary", {"action": "add", "term": "SIOBHAN"})
check("dictionary: a term that is there is not added again, in any capitals", done(again, False) and again.json["said"] == "“Siobhan” is already in the dictionary." and done(other, False)
      and other.json["said"] == "“SIOBHAN” is already in the dictionary, as “Siobhan”." and terms() == ["Siobhan", "zebra", "Ångström", "Claude Code", "apple 😀"], repr(terms()))
check("dictionary: the state lists the terms sorted without regard to capitals", other.json["state"]["dictionary"] == sorted(terms(), key=str.casefold) == ["apple 😀", "Claude Code", "Siobhan", "zebra", "Ångström"])
check("dictionary: hark.py reads what the page wrote", hark.dictionary(person.config) == tuple(terms()))
removed, gone = post(address, "dictionary", {"action": "remove", "term": "zebra"}), post(address, "dictionary", {"action": "remove", "term": "zebra"})
check("dictionary: a term is removed; removing it again changes nothing", done(removed, True) and removed.json["said"] == "Removed “zebra”." and "zebra" not in removed.json["state"]["dictionary"] and done(gone, False)
      and terms() == ["Siobhan", "Ångström", "Claude Code", "apple 😀"] and words.read_text().startswith("# Names"), repr(words.read_text()))
with words.open("a") as file: file.write("typed  by\thand\n")
by_hand = get(address, "api/state").json["dictionary"]
check("dictionary: a term typed into the file by hand is shown, and can be removed as it is", "typed  by\thand" in by_hand and done(post(address, "dictionary", {"action": "remove", "term": "typed  by\thand"}), True) and "typed  by\thand" not in terms())
person.config.vocabulary = "Kubernetes, Siobhan, , kubectl,Kubernetes"
check("state: vocabulary from the config is shown beside the dictionary, without what the dictionary has", get(address, "api/state").json["vocabulary"] == ["Kubernetes", "kubectl"])

# replacements and snippets
put = post(address, "replacements", {"action": "put", "phrase": " cloud  code ", "text": "Claude Code"})
check("replacements: an entry is added — in the config file, in the running app, in the state", done(put, True) and put.json["said"] == "Added “cloud code” → “Claude Code”." and table("replacements") == {"cloud code": "Claude Code"}
      and person.config.replacements == {"cloud code": "Claude Code"} and put.json["state"]["replacements"] == [{"phrase": "cloud code", "text": "Claude Code"}], repr(put.body[:200]))
check("replacements: the rest of the config file is as it was, byte for byte", config_file.read_text() == EXAMPLE.replace('# "cloud code" = "Claude Code"\n', '# "cloud code" = "Claude Code"\n"cloud code" = "Claude Code"\n'))
awkward = 'He said "hi" \\ C:\\dir — naïve 😀'
post(address, "replacements", {"action": "put", "phrase": 'quote " back\\slash é', "text": awkward})
changed, same = post(address, "replacements", {"action": "put", "phrase": "cloud code", "text": "Claude Code!"}), post(address, "replacements", {"action": "put", "phrase": "cloud code", "text": "Claude Code!"})
check("replacements: put on a phrase that is there changes its text; the same again changes nothing", done(changed, True) and changed.json["said"].startswith("Changed ") and done(same, False)
      and table("replacements") == {"cloud code": "Claude Code!", 'quote " back\\slash é': awkward} == person.config.replacements, repr(table("replacements")))
check("replacements: the state has them in the config file's order", same.json["state"]["replacements"] == [{"phrase": "cloud code", "text": "Claude Code!"}, {"phrase": 'quote " back\\slash é', "text": awkward}])
check("replacements: hark.py applies them to the next dictation", hark.expand("I use cloud code.", person.config.replacements) == "I use Claude Code!.")
dropped, absent = post(address, "replacements", {"action": "remove", "phrase": "cloud code", "text": "ignored"}), post(address, "replacements", {"action": "remove", "phrase": "cloud code"})
check("replacements: an entry is removed, with or without a text in the request; removing it again changes nothing", done(dropped, True) and done(absent, False)
      and table("replacements") == {'quote " back\\slash é': awkward} == person.config.replacements, repr(table("replacements")))
letter = "Dear all,\n\n\tthanks — “see you”\nZoë 😀"
snippet = post(address, "snippets", {"action": "put", "phrase": "my sign off", "text": letter + "\r\n"})
check("snippets: a text of several lines goes in and comes back as typed", done(snippet, True) and snippet.json["said"] == "Added the snippet “my sign off”." and table("snippets") == {"my sign off": letter} == person.config.snippets
      and snippet.json["state"]["snippets"] == [{"phrase": "my sign off", "text": letter}] and table("replacements") == {'quote " back\\slash é': awkward}, repr(table("snippets")))
check("snippets: removed", done(post(address, "snippets", {"action": "remove", "phrase": "my sign off"}), True) and table("snippets") == {} == person.config.snippets)
post(address, "snippets", {"action": "put", "phrase": "my sign off", "text": letter})
config_file.write_text(config_file.read_text().replace('"my sign off"', '"hand made" = "by hand"\n"my sign off"').replace("[styles]\n", '[styles]\n"Notes" = "casual"\n'))   # the file is edited while Hark runs …
later = post(address, "snippets", {"action": "put", "phrase": "another", "text": "one"})
check("snippets: what was typed into the config file by hand meanwhile is kept, and used from then on", done(later, True) and table("snippets") == {"hand made": "by hand", "my sign off": letter, "another": "one"} == person.config.snippets
      and table("styles") == {"Notes": "casual"})

# settings
level = post(address, "settings", {"key": "cleanup", "value": "medium"})
check("settings: a choice is set — in the running app and in the config file", done(level, True) and level.json["said"] == "Clean-up is now Medium." and person.config.cleanup == "medium"
      and tomllib.loads(config_file.read_text())["cleanup"] == "medium" and {choice["key"]: choice["value"] for choice in level.json["state"]["choices"]}["cleanup"] == "medium", repr(level.body[:200]))
check("settings: the same value again changes nothing", done(post(address, "settings", {"key": "cleanup", "value": "medium"}), False))
way = post(address, "settings", {"key": "insert", "value": "paste"})
check("settings: how the text goes in is a choice of the page", done(way, True) and way.json["said"] == "Insertion is now Paste." and person.config.insert == "paste"
      and tomllib.loads(config_file.read_text())["insert"] == "paste", repr(way.body[:200]))
post(address, "settings", {"key": "insert", "value": "type"})
styled = post(address, "settings", {"key": "style", "value": "very casual"})
check("settings: the style", done(styled, True) and styled.json["said"] == "Style is now Very casual." and person.config.style == "very casual" and tomllib.loads(config_file.read_text())["style"] == "very casual")
kept = post(address, "settings", {"key": "history", "value": True})
check("settings: a switch is switched on", done(kept, True) and kept.json["said"] == "Keep history is now on." and person.config.history is True and tomllib.loads(config_file.read_text())["history"] is True
      and kept.json["state"]["history_kept"] is True and {switch["key"]: switch["value"] for switch in kept.json["state"]["switches"]}["history"] is True)
flipped = [post(address, "settings", {"key": key, "value": not hark.DEFAULTS[key]}) for key in switches if key != "history"]
check("settings: every switch can be switched, and each is written to the config file", all(done(answer, True) for answer in flipped)
      and all(getattr(person.config, key) is (not hark.DEFAULTS[key]) and tomllib.loads(config_file.read_text())[key] is (not hark.DEFAULTS[key]) for key in switches))
back = [post(address, "settings", {"key": key, "value": hark.DEFAULTS[key]}) for key in switches if key != "history"]
check("settings: … and back", all(done(answer, True) for answer in back) and all(getattr(person.config, key) is hark.DEFAULTS[key] for key in switches if key != "history"))
none = post(address, "settings", {"key": "cleanup", "value": "none"})
check("settings: with clean-up None, the style's note says that it has no effect", "None" in {choice["key"]: choice["note"] for choice in none.json["state"]["choices"]}["style"])
person.polisher = object()
check("settings: with a clean-up model and a clean-up level, no notes", [choice["note"] for choice in post(address, "settings", {"key": "cleanup", "value": "light"}).json["state"]["choices"]][:2] == ["", ""])
person.polisher = None
loaded = hark.load_config()
check("settings: the config file still loads, and holds what the page set", loaded.cleanup == "light" and loaded.style == "very casual" and loaded.history is True and loaded.snippets == person.config.snippets
      and loaded.replacements == person.config.replacements and loaded.transforms == hark.DEFAULTS["transforms"] and config_file.read_text().startswith(EXAMPLE[:200]))
config_file.chmod(0o400)
unsaved = post(address, "settings", {"key": "style", "value": "formal"})
check("settings: when the config file cannot be written, the change holds until Hark restarts, and the answer says so",
      done(unsaved, True) and unsaved.json["said"].startswith("Style is now Formal. The config file could not be written") and person.config.style == "formal"
      and tomllib.loads(config_file.read_text())["style"] == "very casual" and len(person.flashed) == 1, repr(unsaved.body[:200]))
locked, was = post(address, "replacements", {"action": "put", "phrase": "new one", "text": "x"}), dict(person.config.replacements)
check("replacements: when the config file cannot be written, nothing changes and the answer says why", locked.problem(500) and "config file could not be changed" in locked.json["error"]
      and person.config.replacements == was and "new one" not in table("replacements"), repr(locked.body))
config_file.chmod(0o644)
whole = config_file.read_bytes(); config_file.write_bytes(whole + b'\noops = "\n')
damaged = post(address, "snippets", {"action": "remove", "phrase": "another"})
check("snippets: a config file with a mistake in it is refused and left as it was", damaged.problem(500) and "mistake" in damaged.json["error"] and config_file.read_bytes() == whole + b'\noops = "\n' and "another" in person.config.snippets)
config_file.write_bytes(whole)
kept_words = words.read_bytes(); words.write_bytes("Zoë\n".encode("utf-16"))
unread = get(address, "api/state")
check("state: a dictionary file that cannot be read is said in “problem”, and adding to it is refused", unread.status == 200 and unread.json["dictionary"] == [] and "UTF-8" in unread.json["problem"]
      and post(address, "dictionary", {"action": "add", "term": "Hark"}).problem(500) and words.read_bytes() == "Zoë\n".encode("utf-16"))
words.write_bytes(kept_words)

# history
HISTORY = {"kept": bool, "audio_kept": bool, "total": int, "corrected": int, "audio_seconds": float, "entries": list}
ENTRY = {"id": str, "time": str, "app": str, "kind": str, "heard": str, "text": str, "has_audio": bool, "correction": str}
def history(answer):
    """Whether this is a History as the contract has it."""
    return (answer.status == 200 and answer.kind == JSON and answer.json.keys() == HISTORY.keys() and all(type(answer.json[key]) is kind for key, kind in HISTORY.items())
            and all(entry.keys() == ENTRY.keys() and all(type(entry[key]) is kind for key, kind in ENTRY.items()) for entry in answer.json["entries"]))
person.config.history = person.config.keep_audio = False
past.write_bytes(b'{"time": "2026-12-16 03:40:24", "app": "Notes", "kind": "dictation", "heard": "um hello", "text": "Hello."}\n{"time": "t2", "app": null, "text": 2}\ncut sho\n'
                 b'{"time": "2026-12-16 03:41:00", "app": "Mail", "kind": "command", "heard": "make it formal", "text": "Dear Zo\xc3\xab,\\nhello \xf0\x9f\x98\x80"}\n')
off = get(address, "api/history")
check("history: when history is not kept, what the file holds is listed all the same — and the answer says that nothing is being added", history(off) and off.json["kept"] is False and off.json["audio_kept"] is False
      and off.json["total"] == 3 and len(off.json["entries"]) == 3, repr(off.body[:200]))
person.config.history = True
shown = get(address, "api/history")
before_ids = [entry["id"] for entry in shown.json["entries"]]
check("history: newest first, every field as text, a missing field empty, a line that cannot be read left out; each entry with an id, no recording, no correction", history(shown) and shown.json == {
    "kept": True, "audio_kept": False, "total": 3, "corrected": 0, "audio_seconds": 0.0, "entries": [
        {"id": before_ids[0], "time": "2026-12-16 03:41:00", "app": "Mail", "kind": "command", "heard": "make it formal", "text": "Dear Zoë,\nhello 😀", "has_audio": False, "correction": ""},
        {"id": before_ids[1], "time": "t2", "app": "", "kind": "", "heard": "", "text": "2", "has_audio": False, "correction": ""},
        {"id": before_ids[2], "time": "2026-12-16 03:40:24", "app": "Notes", "kind": "dictation", "heard": "um hello", "text": "Hello.", "has_audio": False, "correction": ""}]}
    and all(name.startswith("old-") and D.ID.fullmatch(name) for name in before_ids) and len(set(before_ids)) == 3, repr(shown.body))
MADE = "20261216-034200-0a1b2c"
hark.record({"id": MADE, "time": "2026-12-16 03:42:00", "app": "Notes", "kind": "dictation", "heard": "one more for sersha", "text": "One more for Sersha.", "audio": MADE + ".wav"})
check("history: what hark.py writes is shown, under the id it wrote; count limits the list but not the total", [entry["text"] for entry in get(address, "api/history?count=2").json["entries"]] == ["One more for Sersha.", "Dear Zoë,\nhello 😀"]
      and get(address, "api/history?count=2").json["total"] == 4 and get(address, "api/history").json["entries"][0]["id"] == MADE
      and len(get(address, "api/history?count=500").json["entries"]) == 4 and len(get(address, "api/history?count=1").json["entries"]) == 1)
check("history: a count that is no count from 1 to 500 is refused", all(get(address, "api/history?" + query).problem(400) for query in ("count=0", "count=501", "count=abc", "count=", "count=5&count=6", "n=5", "count=5&x=1", "count=-1", "count=1e2")))
post(address, "settings", {"key": "keep_audio", "value": True})
check("history: recordings are said to be kept only while history and Keep recordings are both on", get(address, "api/history").json["audio_kept"] is True and person.config.keep_audio is True
      and tomllib.loads(config_file.read_text())["keep_audio"] is True and (setattr(person.config, "history", False), get(address, "api/history").json["audio_kept"], setattr(person.config, "history", True))[1] is False)

# corrections
notes, kept = home / "corrections.jsonl", home / "kept"
def amended(answer, changed):
    """Whether this is the answer to a change of the history as the contract has it: a Done, with the list after the change and the terms to offer."""
    return (answer.status == 200 and answer.kind == JSON and answer.json.keys() == {"ok", "changed", "said", "state", "history", "suggestions"} and answer.json["ok"] is True and answer.json["changed"] is changed
            and isinstance(answer.json["said"], str) and answer.json["said"].endswith(".") and answer.json["state"].keys() == shape.keys() and answer.json["state"]["token"] == token
            and answer.json["history"].keys() == HISTORY.keys() and all(entry.keys() == ENTRY.keys() for entry in answer.json["history"]["entries"])
            and isinstance(answer.json["suggestions"], list) and all(isinstance(term, str) for term in answer.json["suggestions"]))
def corrections_of(answer): return {entry["id"]: entry["correction"] for entry in answer.json["history"]["entries"] if entry["correction"]}
def lines_noted(): return [json.loads(line) for line in notes.read_text().splitlines()] if notes.exists() else []
fixed = post(address, "history", {"action": "correct", "id": MADE, "correction": "  One more for Saoirse — in Claude Code, with PyObjC.\r\n"})
check("correct: what was really said is saved — in the corrections file, in the answer's list, and said (also that this entry has no recording, where recordings are kept); the history file is not touched",
      amended(fixed, True) and fixed.json["said"] == "Saved what you said. This entry has no recording."
      and corrections_of(fixed) == {MADE: "One more for Saoirse — in Claude Code, with PyObjC."} and fixed.json["history"]["corrected"] == 1 and fixed.json["history"]["total"] == 4 and len(lines_noted()) == 1
      and lines_noted()[0]["correction"] == "One more for Saoirse — in Claude Code, with PyObjC." and lines_noted()[0]["text"] == "One more for Sersha." and lines_noted()[0]["id"] == MADE
      and stat.S_IMODE(notes.stat().st_mode) == 0o600 and past.read_bytes().count(b"\n") == 5, repr(fixed.body[:300]))
check("correct: its names and jargon are offered for the dictionary — without what the dictionary has (Claude Code)", fixed.json["suggestions"] == ["Saoirse", "PyObjC"] and "Claude Code" in fixed.json["state"]["dictionary"], repr(fixed.json and fixed.json["suggestions"]))
same = post(address, "history", {"action": "correct", "id": MADE, "correction": "One more for Saoirse — in Claude Code, with PyObjC."})
check("correct: the same again changes nothing", amended(same, False) and len(lines_noted()) == 1 and corrections_of(same) == corrections_of(fixed))
post(address, "dictionary", {"action": "add", "term": "Saoirse"})
again = post(address, "history", {"action": "correct", "id": MADE, "correction": "One more for Saoirse,\nin PyObjC.", "count": 1})
check("correct again: the new one stands in the old one's place — in the file too, which holds no word of the old one; a term that has gone into the dictionary is offered no more; count limits the list in the answer",
      amended(again, True) and corrections_of(again) == {MADE: "One more for Saoirse,\nin PyObjC."} and again.json["suggestions"] == ["PyObjC"] and len(again.json["history"]["entries"]) == 1 and again.json["history"]["total"] == 4
      and len(lines_noted()) == 1 and b"Claude Code" not in notes.read_bytes() and len(same.json["history"]["entries"]) == 4)
post(address, "dictionary", {"action": "remove", "term": "Saoirse"})
order = post(address, "history", {"action": "correct", "id": before_ids[0], "correction": "make it formal for Siobhan"})
check("correct: for a command the correction stands in for the instruction that was heard; a line written before entries had ids can be corrected too", amended(order, True)
      and corrections_of(order) == {MADE: "One more for Saoirse,\nin PyObjC.", before_ids[0]: "make it formal for Siobhan"} and order.json["history"]["corrected"] == 2 and lines_noted()[-1]["heard"] == "make it formal"
      and lines_noted()[-1]["kind"] == "command" and order.json["suggestions"] == [])   # (Siobhan is in the dictionary)
back = post(address, "history", {"action": "uncorrect", "id": before_ids[0]})
check("uncorrect: the correction is taken back; again, there is nothing to take back", amended(back, True) and back.json["said"] == "Took the correction back." and corrections_of(back) == {MADE: "One more for Saoirse,\nin PyObjC."}
      and back.json["suggestions"] == [] and [line["id"] for line in lines_noted()] == [MADE] and b"formal for Siobhan" not in notes.read_bytes() and b"removed" not in notes.read_bytes()
      and amended(post(address, "history", {"action": "uncorrect", "id": before_ids[0]}), False) and len(lines_noted()) == 1)

# recordings
settings_data.keep(home, MADE, hark.wav16(tone(0.5)))   # what hark.py's Keeper does a moment after a dictation
heard = get(address, "api/audio?id=" + MADE, headers={"Sec-Fetch-Site": "same-origin"})
with_sound = post(address, "history", {"action": "correct", "id": MADE, "correction": "One more for Saoirse, in PyObjC."})
check("correct: an entry whose recording is there — nothing is said about recordings, and the correction names the file", amended(with_sound, True) and with_sound.json["said"] == "Saved what you said." and lines_noted()[0]["audio"] == MADE + ".wav")
check("audio: the recording of an entry, whole, as audio/wav", heard.status == 200 and heard.kind == "audio/wav" and heard.body == (kept / (MADE + ".wav")).read_bytes() and heard.body[:4] == b"RIFF" and len(heard.body) == 44 + 16000)
listed = get(address, "api/history").json
check("audio: the list says which entry has a recording, and how many seconds are kept", [entry["has_audio"] for entry in listed["entries"]] == [True, False, False, False] and listed["audio_seconds"] == 0.5)
check("audio: no recording — 404 that says so", get(address, "api/audio?id=" + before_ids[0]).problem(404) and get(address, "api/audio?id=20200101-000000-ffffff").problem(404)
      and get(address, "api/audio?id=" + before_ids[0]).json["error"] == "There is no recording of that entry.")
(home / "secret.wav").write_bytes(b"RIFFsecret"); (kept / "sub").mkdir(); (kept / "sub" / (MADE + ".wav")).write_bytes(b"RIFFinner")
paths = ["id=../secret", "id=..%2fsecret", "id=%2e%2e%2fsecret", "id=../config.toml", "id=/etc/passwd", "id=sub/" + MADE, "id=sub%2f" + MADE, "id=" + MADE + ".wav", "id=" + MADE + "/", "id=./" + MADE, "id=" + MADE + "%00",
         "id=" + MADE.upper(), "id=", "", "id", "ID=" + MADE, "id=" + MADE + "&x=1", "id=x&id=" + MADE, "file=" + MADE, "id=" + "a" * 41, "id=secret", "id=..", "id=" + MADE + "?"]
found = [get(address, "api/audio" + ("?" + query if query else "")) for query in paths]
check("audio: an id that tries to be a path, or is no id at all — 400, and nothing of any file", all(answer.problem(400) for answer in found) and not any(b"RIFF" in answer.body or b"secret" in answer.body for answer in found),
      repr([(query, answer.status) for query, answer in zip(paths, found) if answer.status != 400]))
shutil.rmtree(kept / "sub"); (home / "secret.wav").unlink()
check("audio: not for another site's page, not without the secret, not by POST", get(address, "api/audio?id=" + MADE, headers={"Sec-Fetch-Site": "cross-site"}).problem(403) and get(address, "api/audio?id=" + MADE, headers={"Sec-Fetch-Site": "none"}).problem(403)
      and get(address, "api/audio?id=" + MADE, headers={"Origin": "http://evil.example"}).problem(403) and bare(get(address, "api/audio?id=" + MADE, base="/"))
      and post(address, "audio?id=" + MADE, {}).problem(405) and get(address, "api/audio?id=" + MADE, "HEAD").status == 405)

# what a change of the history refuses
kept_before = (past.read_bytes(), notes.read_bytes(), sorted(path.name for path in kept.iterdir()))
unknown = post(address, "history", {"action": "correct", "id": "20200101-000000-ffffff", "correction": "x"})
check("history, refused: an id that no entry has — 400, with the reason", unknown.problem(400) and unknown.json["error"] == "That entry is not in the history any more."
      and post(address, "history", {"action": "uncorrect", "id": "20200101-000000-ffffff"}).problem(400) and post(address, "history", {"action": "delete", "id": "20200101-000000-ffffff"}).problem(400))
check("history, refused: an id that is none, or tries to be a path — 400", all(post(address, "history", {"action": action, "id": name, **({"correction": "x"} if action == "correct" else {})}).problem(400)
                                                                                 for action in ("correct", "uncorrect", "delete") for name in ("", "../config", "..", "a/b", MADE + ".wav", MADE.upper(), 5, None, [MADE], {"id": MADE})))
check("history, refused: a correction that is empty, too long, no text, or has control characters — 400", all(post(address, "history", {"action": "correct", "id": MADE, "correction": text}).problem(400)
                                                                                                                 for text in ("", "  \n ", "x" * 5001, "bell \u0007", "nul \u0000", 5, None, ["x"]))
      and post(address, "history", b'{"action": "correct", "id": "' + MADE.encode() + b'", "correction": "half \\ud83d"}').problem(400)
      and post(address, "history", {"action": "correct", "id": MADE, "correction": ""}).json["error"] == "Type what you said first.")
check("history: … and 5,000 characters, line breaks and tabs are taken", amended(post(address, "history", {"action": "correct", "id": before_ids[2], "correction": "é" * 4990 + "\n\ttab"}), True)
      and amended(post(address, "history", {"action": "uncorrect", "id": before_ids[2]}), True))
kept_before = (past.read_bytes(), notes.read_bytes(), sorted(path.name for path in kept.iterdir()))
check("history, refused: an action that is none, a missing field, an unknown one, a correction where none belongs — 400", all(post(address, "history", body).problem(400) for body in (
    {"action": "remove", "id": MADE}, {"action": "put", "id": MADE, "correction": "x"}, {"action": None, "id": MADE}, {"action": "correct", "id": MADE}, {"action": "correct", "correction": "x"}, {"id": MADE, "correction": "x"},
    {"action": "delete"}, {}, {"action": "delete", "id": MADE, "extra": 1}, {"action": "delete", "id": MADE, "correction": "x"}, {"action": "uncorrect", "id": MADE, "correction": ""},
    {"action": "correct", "id": MADE, "correction": "x", "text": "y"}, {"action": "delete", "id": MADE, "term": "x"})))
check("history, refused: a count that is no whole number from 1 to 500 — 400", all(post(address, "history", {"action": "uncorrect", "id": before_ids[2], "count": count}).problem(400) for count in (0, 501, -1, "5", 1.5, True, None, [5]))
      and amended(post(address, "history", {"action": "uncorrect", "id": before_ids[2], "count": 500}), False))
check("history, refused: a change without the token, from another site, as a form, or with something after a question mark", post(address, "history", {"action": "delete", "id": MADE}, drop=("X-Hark-Token",)).problem(403)
      and post(address, "history", {"action": "delete", "id": MADE}, Origin="http://evil.example").problem(403) and post(address, "history", {"action": "delete", "id": MADE}, Sec_Fetch_Site="cross-site").problem(403)
      and post(address, "history", {"action": "delete", "id": MADE}, Content_Type="text/plain").problem(415) and post(address, "history?count=5", {"action": "delete", "id": MADE}).problem(400)
      and all(get(address, "api/history", method).problem(405) and get(address, "api/history", method).headers.get("allow") == "GET, POST" for method in ("PUT", "DELETE", "OPTIONS")))
check("history, refused: … and none of that changed the history, the corrections or the recordings", (past.read_bytes(), notes.read_bytes(), sorted(path.name for path in kept.iterdir())) == kept_before)
past.chmod(0o400)
stuck = post(address, "history", {"action": "delete", "id": before_ids[1]})
check("delete: when the history file cannot be written, the answer says why and the entry stays", stuck.problem(500) and "history file could not be changed" in stuck.json["error"] and past.read_bytes() == kept_before[0]
      and len(get(address, "api/history").json["entries"]) == 4)
past.chmod(0o600)

# deleting
gone = post(address, "history", {"action": "delete", "id": MADE})
check("delete: the entry goes — from the history file and the list — with its recording and its correction", amended(gone, True) and gone.json["said"] == "Deleted the entry and its recording."
      and [entry["id"] for entry in gone.json["history"]["entries"]] == before_ids and gone.json["history"]["total"] == 3 and gone.json["history"]["corrected"] == 0 and gone.json["history"]["audio_seconds"] == 0.0
      and b"Sersha" not in past.read_bytes() and past.read_bytes().count(b"\n") == 3 and b"cut sho" not in past.read_bytes() and list(kept.iterdir()) == []
      and notes.read_bytes() == b"" and get(address, "api/audio?id=" + MADE).problem(404), repr(gone.body[:300]))
check("delete: the file keeps its permissions; the same entry again is not there any more", stat.S_IMODE(past.stat().st_mode) == 0o600 and post(address, "history", {"action": "delete", "id": MADE}).problem(400)
      and sorted(path.name for path in home.iterdir()) == ["config.toml", "corrections.jsonl", "dictionary.txt", "history.jsonl", "kept"])
plain = post(address, "history", {"action": "delete", "id": before_ids[1]})
check("delete: an entry without a recording — said so; the entries around it keep their ids", amended(plain, True) and plain.json["said"] == "Deleted the entry." and [entry["id"] for entry in plain.json["history"]["entries"]] == [before_ids[0], before_ids[2]])
person.config.keep_audio = False

# the refusals
files_before = (config_file.read_bytes(), words.read_bytes(), past.read_bytes(), notes.read_bytes())
state_before = get(address, "api/state").json
good = {"action": "add", "term": "Refused"}
port, base, origin = port_of(address), base_of(address), address[:address.index("/", 8)]
check("refused: without the secret — an empty 404, whatever is asked", all(bare(get(address, name, base="/")) for name in ("", "api/state", "index.html", "favicon.ico"))
      and bare(get(address, "api/dictionary", "POST", {"Content-Type": "application/json", "X-Hark-Token": token}, json.dumps(good).encode(), base="/")) and bare(get(address, "", "OPTIONS", base="/")))
wrong_secret = "/" + "A" * (len(base) - 2) + "/"
check("refused: with a wrong secret — an empty 404", all(bare(get(address, name, base=other)) for name in ("", "api/state") for other in (wrong_secret, base[:-2] + "/", base.rstrip("/"), base.lower() if base.lower() != base else base.upper(), "/x" + base))
      and bare(get(address, "", base=base.rstrip("/"))))
check("refused: a wrong Host — 403", all(get(address, name, headers={"Host": host}).problem(403) for name in ("", "api/state") for host in ("evil.example", f"evil.example:{port}", f"localhost:{port}", "127.0.0.1", f"127.0.0.1:{port + 1}", f"127.0.0.1:{port}.evil.example", f"[::1]:{port}"))
      and raw(address, b"GET {BASE}api/state HTTP/1.1\r\n\r\n").problem(403) and raw(address, b"GET {BASE}api/state HTTP/1.1\r\nHost: 127.0.0.1:{PORT}\r\nHost: evil.example\r\n\r\n").problem(403))
check("refused: a change from another site's page (Origin) — 403", all(post(address, "dictionary", good, Origin=other).problem(403) for other in ("http://evil.example", "null", f"http://localhost:{port}", f"https://127.0.0.1:{port}", f"http://127.0.0.1:{port + 1}", "http://127.0.0.1")))
check("refused: a request from another site's page (Sec-Fetch-Site) — 403", all(get(address, name, headers={"Sec-Fetch-Site": site}).problem(403) for name in ("", "api/state", "api/history", "api/audio", "chunk-ab12cd34.js") for site in ("cross-site", "same-site"))
      and all(get(address, name, headers={"Sec-Fetch-Site": "none"}).problem(403) for name in ("api/state", "api/history", "api/audio", "chunk-ab12cd34.js", "index.html"))
      and all(post(address, "dictionary", good, Sec_Fetch_Site=site).problem(403) for site in ("cross-site", "same-site", "none")))
check("refused: a change without the token, or with a wrong one — 403", post(address, "dictionary", good, drop=("X-Hark-Token",)).problem(403) and post(address, "dictionary", good, X_Hark_Token="").problem(403)
      and post(address, "dictionary", good, X_Hark_Token="A" * len(token)).problem(403) and post(address, "dictionary", good, X_Hark_Token=token[:-1]).problem(403)
      and post(address, "dictionary", good, X_Hark_Token=base.strip("/")).problem(403) and post(address, "dictionary", good, X_Hark_Token="é").problem(403))
check("refused: the token in the body instead of the header — 403", post(address, "dictionary", {**good, "token": token}, drop=("X-Hark-Token",)).problem(403))
check("refused: GET for a change — 405", all(get(address, "api/" + name).problem(405) and get(address, "api/" + name).headers.get("allow") == "POST" for name in ("dictionary", "replacements", "snippets", "settings")))
methods = [get(address, name, method) for method in ("OPTIONS", "PUT", "DELETE", "PATCH", "BREW") for name in ("", "api/state", "api/dictionary", "chunk-ab12cd34.js")] + [get(address, name, "POST", {"Content-Type": "application/json", "X-Hark-Token": token}, b"{}") for name in ("", "api/state", "api/audio", "index.html")]
check("refused: OPTIONS and every other method, and POST for a read — 405", all(answer.problem(405) for answer in methods), repr([answer.status for answer in methods]))
head = get(address, "api/state", "HEAD")
check("refused: HEAD — 405, without a body", head.status == 405 and head.body == b"")
check("refused: OPTIONS as a browser asks before a cross-site request — 405 and no permission", get(address, "api/dictionary", "OPTIONS", {"Origin": "http://evil.example", "Access-Control-Request-Method": "POST", "Access-Control-Request-Headers": "x-hark-token,content-type"}).problem(405))
check("refused: a change that is not JSON by its content type — 415", all(post(address, "dictionary", good, Content_Type=kind).problem(415) for kind in ("text/plain", "application/x-www-form-urlencoded", "multipart/form-data", "application/jsonx", ""))
      and post(address, "dictionary", good, drop=("Content-Type",)).problem(415) and done(post(address, "settings", {"key": "cleanup", "value": "light"}, Content_Type="application/json; charset=utf-8"), False))
check("refused: more than 64 KB — 413", post(address, "dictionary", json.dumps({"action": "add", "term": "x" * 70000}).encode()).problem(413) and post(address, "dictionary", b" " * (64 * 1024 + 1)).problem(413)
      and post(address, "dictionary", b"x" * 500_000).problem(413))
check("refused: … and 64 KB itself is taken", post(address, "dictionary", json.dumps(good).encode().ljust(64 * 1024)).status == 200 and done(post(address, "dictionary", {"action": "remove", "term": "Refused"}), True))
headers = f"Host: 127.0.0.1:{port}\r\nContent-Type: application/json\r\nX-Hark-Token: {token}\r\n".encode()
check("refused: a change without its length — 411", raw(address, b"POST {BASE}api/dictionary HTTP/1.1\r\n" + headers + b"\r\n").problem(411)
      and raw(address, b"POST {BASE}api/dictionary HTTP/1.1\r\n" + headers + b"Transfer-Encoding: chunked\r\n\r\n0\r\n\r\n").problem(411)
      and raw(address, b"POST {BASE}api/dictionary HTTP/1.1\r\n" + headers + b"Content-Length: abc\r\n\r\n").problem(411))
check("refused: a body shorter than its length — 400", raw(address, b"POST {BASE}api/dictionary HTTP/1.1\r\n" + headers + b"Content-Length: 50\r\n\r\n{}").problem(400))
check("refused: a body that is not JSON — 400", all(post(address, "dictionary", body).problem(400) for body in (b"", b"{", b"action=add&term=x", b"\xff\xfe{\x00}\x00", b'{"action": "add", "term": "x"} x', b"[" * 30000)))
check("refused: a body that is not an object — 400", all(post(address, "dictionary", body).problem(400) for body in ([], [good], "add", 3, None, True)))
check("refused: an unknown field, or a missing one — 400", all(post(address, name, body).problem(400) for name, body in (
    ("dictionary", {**good, "extra": 1}), ("dictionary", {"action": "add"}), ("dictionary", {"term": "x"}), ("dictionary", {}), ("dictionary", {**good, "text": "x"}),
    ("replacements", {"action": "put", "phrase": "p"}), ("replacements", {"action": "put", "phrase": "p", "text": "t", "term": "x"}), ("replacements", {"action": "remove"}), ("snippets", {"phrase": "p", "text": "t"}),
    ("settings", {"key": "style"}), ("settings", {"value": "casual"}), ("settings", {"key": "style", "value": "casual", "was": "auto"}))))
check("refused: a field of the wrong kind, or an action that is none — 400", all(post(address, name, body).problem(400) for name, body in (
    ("dictionary", {"action": "add", "term": 5}), ("dictionary", {"action": "add", "term": ["x"]}), ("dictionary", {"action": "put", "term": "x"}), ("dictionary", {"action": None, "term": "x"}),
    ("replacements", {"action": "add", "phrase": "p", "text": "t"}), ("replacements", {"action": "put", "phrase": 1, "text": "t"}), ("replacements", {"action": "put", "phrase": "p", "text": None}),
    ("snippets", {"action": "remove", "phrase": "p", "text": 3}), ("snippets", {"action": "remove", "phrase": ""}), ("settings", {"key": 1, "value": True}), ("settings", {"key": "style", "value": 1}),
    ("settings", {"key": "style", "value": None}), ("settings", {"key": "style", "value": ["casual"]}))))
line_break = post(address, "dictionary", {"action": "add", "term": "one\ntwo"})
check("refused: a term with a line break — 400, with the reason", line_break.problem(400) and line_break.json["error"] == "A term is one line." and post(address, "dictionary", {"action": "remove", "term": "one\ntwo"}).problem(400))
check("refused: a term, a phrase or a text that cannot be — 400", all(post(address, name, body).problem(400) for name, body in (
    ("dictionary", {"action": "add", "term": ""}), ("dictionary", {"action": "add", "term": "x" * 101}), ("dictionary", {"action": "add", "term": "#comment"}), ("dictionary", {"action": "add", "term": "a\u0000b"}),
    ("dictionary", {"action": "remove", "term": "  "}), ("replacements", {"action": "put", "phrase": "a\nb", "text": "t"}), ("replacements", {"action": "put", "phrase": "p" * 201, "text": "t"}),
    ("replacements", {"action": "put", "phrase": "p", "text": ""}), ("snippets", {"action": "put", "phrase": "p", "text": "t" * 5001}), ("snippets", {"action": "put", "phrase": "", "text": "t"}),
    ("snippets", {"action": "put", "phrase": "p", "text": "bell \u0007"}))) and post(address, "dictionary", b'{"action": "add", "term": "half \\ud83d"}').problem(400))
check("refused: a setting that is none, or a value it cannot have — 400", all(post(address, "settings", {"key": key, "value": value}).problem(400) for key, value in (
    ("hotkey", "rightOption"), ("language", "de"), ("vocabulary", "x"), ("cleanup_model", ""), ("config", "x"), ("__class__", "x"), ("", True), ("cleanup", "extreme"), ("cleanup", True), ("cleanup", "Light"),
    ("style", "loud"), ("style", ""), ("history", "true"), ("history", "on"), ("sounds", "false"), ("snippets", "x"), ("transforms", "x"))))
check("refused: something after a question mark — 400", all(get(address, name).problem(400) for name in ("?x=1", "api/state?count=5", "chunk-ab12cd34.js?v=2", "?" + token)) and post(address, "dictionary?x=1", good).problem(400))
check("refused: a request that is no HTTP gets an answer with the same headers, or none", raw(address, b"GET {BASE} HTTP/9.9\r\n\r\n").status in (400, 505) and raw(address, b"\r\n").status == 0 and raw(address, b"GET {BASE}\r\n").status == 0
      and raw(address, b"GET /" + b"x" * 70000 + b" HTTP/1.1\r\n\r\n").status in (414, 0))
check("refused: … and none of all that changed a file, the running app or what the page shows",
      (config_file.read_bytes(), words.read_bytes(), past.read_bytes(), notes.read_bytes()) == files_before and get(address, "api/state").json == state_before and "Refused" not in terms())

# when Hark itself fails, or is busy
def broken(term): raise RuntimeError(term.upper())
app.add_term, real_add = broken, app.add_term
failed = post(address, "dictionary", {"action": "add", "term": "Unspeakable"})
app.add_term = real_add
check("server: when Hark's own code fails — 500 that says no more than that; the log gets where, not what", failed.problem(500) and failed.json["error"] == "Hark could not do that (see its log)."
      and any("internal error" in line and "RuntimeError" in line and "in broken" in line for line in logged) and not any("UNSPEAKABLE" in line for line in logged))
slow = settings_web.Server(app, main, hark.log, patience=0.3, dist=dist)
slow_address, release = slow.address(), threading.Event()
secrets_seen.add(base_of(slow_address).strip("/"))
slow_token = get(slow_address, "api/state").json["token"]
main(release.wait)   # the main thread is at something else
began = time.monotonic()
busy = get(slow_address, "api/state")
late = get(slow_address, "api/dictionary", "POST", {"Content-Type": "application/json", "X-Hark-Token": slow_token}, json.dumps({"action": "add", "term": "Too late"}).encode())
check("server: when the main thread does not answer in time — 503, soon", busy.problem(503) and late.problem(503) and time.monotonic() - began < 3 and get(slow_address).body == PAGE)
release.set(); time.sleep(0.3)
check("server: … and what was given up on is not done later, behind the user's back", "Too late" not in terms() and get(slow_address, "api/state").status == 200 and "Too late" not in terms())
slow.stop()
check("server: stopped — nothing listens any more", not slow.running() and refuses(get, slow_address, kind=OSError))

# many at once
def adder(number): results[number] = post(address, "dictionary", {"action": "add", "term": f"Together {number}"})
results = {}
threads = [threading.Thread(target=adder, args=(number,)) for number in range(12)]
for thread in threads: thread.start()
for thread in threads: thread.join()
check("server: twelve changes at once all arrive, one after the other", all(number in results and done(results[number], True) for number in range(12)) and {f"Together {number}" for number in range(12)} <= set(terms()))

# the page not built; the idle stop; the start after it
empty = SCRATCH / "empty-dist"; empty.mkdir(); (empty / "chunk-only.js").write_bytes(b"1")
brief = settings_web.Server(app, main, hark.log, idle=1.0, dist=empty)
first = brief.address()
secrets_seen.add(base_of(first).strip("/"))
unbuilt = get(first)
check("page: not built — 503 in plain words that say how to build it; the rest works", unbuilt.status == 503 and unbuilt.kind == "text/plain; charset=utf-8" and b"cd web && bun install && bun run build" in unbuilt.body
      and get(first, "api/state").status == 200 and get(first, "chunk-only.js").status == 200 and get(first, "index.html").problem(404) and any("has not been built" in line for line in logged))
time.sleep(0.5); get(first, "api/state"); time.sleep(0.5)
check("idle: a request keeps the server up", brief.running() and get(first, "api/state").status == 200)
get(first, base="/"); get(first, base=wrong_secret)   # (requests without the secret do not count as use)
time.sleep(0.7); get(first, base="/"); time.sleep(0.7)
check("idle: without use it stops by itself, and says so in the log", not brief.running() and refuses(get, first, kind=OSError) and any("closed after" in line and "without use" in line for line in logged))
(empty / "index.html").write_bytes(b"<!doctype html><title>built since</title>\n")
second = brief.address()
secrets_seen.add(base_of(second).strip("/"))
check("idle: asked for again, it starts again — with a new secret, a new token, and the page as it is built by then", brief.running() and base_of(second) != base_of(first) and get(second).body == b"<!doctype html><title>built since</title>\n"
      and get(second, "api/state").json["token"] not in (token, slow_token) and bare(get(second, "api/state", base=base_of(first))))
# what an earlier Hark left in the folder is cleared when the page first looks at the history — not only with the next change
notes.write_bytes(b'{"id": "%s", "at": "t", "correction": "TIDYWORD one"}\n{"id": "%s", "at": "t", "removed": true}\n' % ((before_ids[0].encode(),) * 2)
                  + b'{"id": "20200101-000000-ffffff", "at": "t", "correction": "GONEWORD of an entry that was deleted"}\n{"id": "20200101-000000-ffffff", "at": "t", "removed": true}\n')
(home / "history.jsonl.new").write_bytes(b"KILLEDWORD"); (home / "corrections.jsonl.new").write_bytes(b"KILLEDWORD"); (kept / "20200101-000000-ffffff.wav.part").write_bytes(b"RIFF half")
whole, state_only = past.read_bytes(), get(second, "api/state")
untouched = notes.read_bytes().count(b"\n") == 4 and (home / "history.jsonl.new").exists()   # (the state alone does not look at the history)
looked = get(second, "api/history")
check("tidy: the first look at the history in a run of the server clears what an earlier Hark left — corrections that were taken back or whose entry was deleted, files of a Hark killed half-way; the history itself stays",
      untouched and history(looked) and looked.json["corrected"] == 0 and notes.read_bytes() == b"" and stat.S_IMODE(notes.stat().st_mode) == 0o600 and past.read_bytes() == whole
      and sorted(path.name for path in home.iterdir()) == ["config.toml", "corrections.jsonl", "dictionary.txt", "history.jsonl", "kept"] and list(kept.iterdir()) == [], repr(sorted(path.name for path in home.iterdir())))
check("tidy: the log says that it was done, without a word of what was there; a look at a tidy folder says nothing", logged.count("settings page: cleared what an earlier Hark had left beside the history") == 1
      and get(second, "api/history").status == 200 and logged.count("settings page: cleared what an earlier Hark had left beside the history") == 1 and not any("WORD" in line for line in logged))
brief.stop()
check("idle: stop() ends it at once", not brief.running() and refuses(get, second, kind=OSError))

# hark.py's own hook: Menu → Settings…
from Foundation import NSDate, NSRunLoop
class Workspace:   # in place of NSWorkspace: the address goes here, not to a browser
    opened = []
    @classmethod
    def sharedWorkspace(cls): return cls
    @classmethod
    def openURL_(cls, url): cls.opened.append(str(url.absoluteString())); return True
real_workspace, hark.NSWorkspace = hark.NSWorkspace, Workspace
menu = FakeHark(person.config)
hark.Hark.open_settings(menu)
hooked = Workspace.opened[0] if Workspace.opened else ""
secrets_seen.add(base_of(hooked).strip("/") if hooked else "")
result = {}
asker = threading.Thread(target=lambda: result.update(state=get(hooked, "api/state"), page=get(hooked)))
asker.start()
until = time.monotonic() + 10
while asker.is_alive() and time.monotonic() < until:   # hark.py's on_main() hands the request to this thread's run loop
    NSRunLoop.currentRunLoop().runUntilDate_(NSDate.dateWithTimeIntervalSinceNow_(0.05))
asker.join(1)
check("hark.py: Settings… starts the server and hands its address to the browser, once", len(Workspace.opened) == 1 and hooked.startswith("http://127.0.0.1:") and menu.settings is not None and menu.settings.running() and not menu.flashed)
check("hark.py: … and the page's requests are answered on the main thread", "state" in result and result["state"].status == 200 and result["state"].json["dictionary"] == get(address, "api/state").json["dictionary"]
      and result["page"].status in (200, 503))
hark.Hark.open_settings(menu)
check("hark.py: Settings… again opens the same page", Workspace.opened == [hooked, hooked])
menu.settings.stop()
hark.NSWorkspace = real_workspace
check("hark.py: the server stops when asked to (as quit() does)", not menu.settings.running() and refuses(get, hooked, kind=OSError))

# --serve, as the other tools use it
folder = SCRATCH / "served"
process = subprocess.Popen([sys.executable, str(HERE / "test_settings.py"), "--serve", str(folder), "--sample", "--idle", "600", "--dist", str(dist)], stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
try:
    line = json.loads(process.stdout.readline() or b"{}")
    served = get(line["address"], "api/state")
    served_page = get(line["address"])
    sent = get(line["address"], "api/dictionary", "POST", {"Content-Type": "application/json", "X-Hark-Token": served.json["token"]}, json.dumps({"action": "add", "term": "Served"}).encode())
    sampled = get(line["address"], "api/history")
    tone_heard = get(line["address"], "api/audio?id=" + SAMPLE[-1]["id"])
    told = get(line["address"], "api/history", "POST", {"Content-Type": "application/json", "X-Hark-Token": served.json["token"]}, json.dumps({"action": "correct", "id": SAMPLE[-1]["id"], "correction": "Can you send Siobhan the Q3 numbers?"}).encode())
    secrets_seen.add(base_of(line["address"]).strip("/"))
    process.stdin.close()
    rest, errors = process.stdout.read(), process.stderr.read().decode()
    check("--serve: one line of JSON with the address and the folder, the real server behind it, the files in the folder", line.keys() == {"address", "folder"} and Path(line["folder"]) == folder.resolve()
          and served.status == 200 and served_page.body == PAGE and sent.status == 200 and "Served" in (folder / "dictionary.txt").read_text()
          and (folder / "config.toml").read_text() == EXAMPLE and (folder / "history.jsonl").exists(), repr((line, served.status, sent.body[:100])))
    check("--serve --sample: three entries with ids, the newest with a recording of one second; history and recordings are not switched on", history(sampled) and sampled.json["kept"] is False and sampled.json["audio_kept"] is False
          and sampled.json["total"] == 3 and [entry["id"] for entry in sampled.json["entries"]] == [entry["id"] for entry in SAMPLE[::-1]] and [entry["has_audio"] for entry in sampled.json["entries"]] == [True, False, False]
          and sampled.json["audio_seconds"] == 1.0 and [entry["kind"] for entry in sampled.json["entries"]] == ["dictation", "command", "dictation"]
          and tone_heard.status == 200 and tone_heard.kind == "audio/wav" and len(tone_heard.body) == 44 + 32000, repr(sampled.body[:300]))
    check("--serve --sample: the stand-in takes a correction as the real app does — into corrections.jsonl in the folder", told.status == 200 and told.json["suggestions"] == ["Siobhan"] and told.json["history"]["corrected"] == 1
          and json.loads((folder / "corrections.jsonl").read_text())["audio"] == SAMPLE[-1]["audio"] and sorted(path.name for path in (folder / "kept").iterdir()) == [SAMPLE[-1]["audio"]], repr(told.body[:200]))
    check("--serve: nothing else on standard output; it ends when standard input closes", rest == b"" and process.wait(10) == 0 and base_of(line["address"]).strip("/") not in errors and "Served" not in errors and "Siobhan" not in errors, errors[-300:])
except Exception as problem:
    check("--serve: starts and answers", False, repr(problem) + process.stderr.read().decode()[-500:] if process.poll() is not None else repr(problem))
finally:
    if process.poll() is None: process.kill()
again_served = subprocess.run([sys.executable, str(HERE / "test_settings.py"), "--serve", str(folder), "--sample", "--dist", str(dist)], stdin=subprocess.DEVNULL, capture_output=True, timeout=30)
check("--serve --sample: a folder that has a history keeps it as it is", again_served.returncode == 0 and b"has a history already" in again_served.stderr and (folder / "history.jsonl").read_bytes().count(b"\n") == 3
      and (folder / "corrections.jsonl").read_bytes().count(b"\n") == 1)

# all the answers together, and the log
server.stop()
kinds = sorted({answer.status for answer in answers})
check(f"headers: every header of the contract on every answer — {len(answers)} answers, statuses {kinds}; none has an Access-Control header; each gives its length", not flawed and {200, 400, 403, 404, 405, 411, 413, 415, 500, 503} <= set(kinds), repr(flawed[:2]))
check("headers: JSON is sent as application/json; charset=utf-8, in plain ASCII", all(answer.kind == JSON and answer.body.isascii() for answer in answers if answer.json is not None) and sum(answer.json is not None for answer in answers) > 100)
typed = ["Siobhan", "SIOBHAN", "zebra", "Ångström", "Claude Code", "apple", "cloud code", "back\\slash", "sign off", "Dear all", "another", "hand made", "Unspeakable", "Too late", "Together", "Refused", "one more", "Hello.",
         "Saoirse", "Sersha", "PyObjC", "make it formal", "One more", "tab", MADE, before_ids[0], before_ids[1]]
text = "\n".join(logged)
check("log: neither a secret nor a token is in it", all(secret and secret not in text for secret in secrets_seen) and token not in text and slow_token not in text and len(secrets_seen) == 6)
check("log: nothing that was typed or dictated is in it", not any(word in text for word in typed), repr([word for word in typed if word in text]))
check("log: what was done is — without the words", all(any(line == wanted for line in logged) for wanted in (
    "settings page: started, for this Mac only", "settings page: a dictionary term was added", "settings page: a dictionary term was removed", "settings page: a replacement was added",
    "settings page: a replacement was changed", "settings page: a replacement was removed", "settings page: a snippet was added", "settings page: a snippet was removed",
    "settings page: cleanup set to medium", "settings page: style set to very casual", "settings page: history set to on", "settings page: keep_audio set to on", "settings page: a history entry was corrected",
    "settings page: a correction was taken back", "settings page: a history entry was deleted", "settings page: stopped")), repr(sorted(set(logged))[:40]))

shutil.rmtree(SCRATCH, ignore_errors=True)
print("ALL PASS" if not failures else f"{len(failures)} FAILED: {failures}")
sys.exit(1 if failures else 0)
