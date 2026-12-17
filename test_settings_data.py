"""Tests that try to make Hark's settings page lose or damage what the user has: the config file, the
dictionary and the history (settings_data.py, and settings_web.App with a stand-in for the running Hark).

    python test_settings_data.py        PASS / FAIL lines, then ALL PASS; a few seconds

Beside test_settings.py, which shows that the page works: this one feeds it awkward text, config files
written by hand in every valid way, files that cannot be read or written, changes at the same moment,
and then loads what the page wrote the way hark.py does. Nothing here reads the real config, dictionary
or history: every path goes to a temporary folder. No window, no browser, no microphone, no speech model.

A line that begins with OPEN is a weakness that a review found and that is still there (FIXED once it
is gone): it is reported, and does not fail the run. (None at present: what the first review found
has been put right, and is checked here like everything else.)
"""
import contextlib, http.client, io, json, os, queue, random, shutil, stat, sys, tempfile, threading, tomllib
from pathlib import Path
from types import SimpleNamespace

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
with contextlib.redirect_stdout(sys.stderr):
    import hark
import settings_data as D, settings_web
from settings_data import Refused

SCRATCH = Path(tempfile.mkdtemp(prefix="hark-settings-data-test-"))
hark.HOME = SCRATCH / "home"; hark.HOME.mkdir()
EXAMPLE = (HERE / "config.example.toml").read_text()
(hark.HOME / "config.example.toml").write_text(EXAMPLE)
hark.STATE, hark.CONFIG, hark.DICTIONARY = SCRATCH / "none", SCRATCH / "none/config.toml", SCRATCH / "none/dictionary.txt"  # until fresh() says where
logged = []
hark.log = logged.append

failures, still_open = [], []
def check(name, condition, detail=""):
    print(("PASS " if condition else "FAIL ") + name + (f" — {detail}" if detail and not condition else ""))
    if not condition: failures.append(name)

def known(name, gone):
    """A weakness found in review: OPEN while it is there, FIXED when it is not. Never a failure."""
    print(("FIXED " if gone else "OPEN  ") + name)
    if not gone: still_open.append(name)

def refuses(function, *args, kind=Refused):
    try: function(*args)
    except kind as problem: return str(problem) or True
    return False

def beside(file): return sorted(entry.name for entry in file.parent.iterdir() if entry.name.startswith(file.name))  # the file, and what was left next to it

# ------------------------------------------------------------------ 1. the config writer: random round trips
dice = random.Random(20261216)
BITS = ['"', "'", "\\", "\t", "\n", "\r", "\r\n", "#", "=", "[", "]", "{", "}", ",", ".", " ", "a", "Z", "é", "ß", "😀", "👍🏽", "🇨🇭", "‏", "שלום", "مرحبا", "‮", " ", "\x00", "\x1b",
        "\x7f", "\x85", "﻿", "\U0010ffff", '"""', "'''", "\\u0041", "\\n", "[replacements]", "# c", "日本語", "́", "\x0b", "\xa0", "true", "1"]
def awkward(most):
    roll = dice.random()
    return "" if roll < 0.03 else dice.choice(BITS) * dice.randint(1000, 20000) if roll < 0.05 else "".join(dice.choice(BITS) for _ in range(dice.randint(0, most)))
BASES = ["", "\n", "# only a comment", 'hotkey = "fn"', 'hotkey = "fn"\r\n\r\n[styles]\r\n"Notes" = "casual"\r\n', "[replacements]", "[snippets]\n[replacements]\n", EXAMPLE,
         'a = """\n[replacements]\n"x" = "y"\n"""\n[styles]\nb = \'\'\'\n[snippets]\n\'\'\'\n[replacements] # mine\n# under the header\nteh = "the" # c\n\n# between\n\'x y\' = \'z\'\n\n# after\n[snippets]\n# s\n[transforms]\n"P" = "q"']
toml, wrong, trips = SCRATCH / "trips.toml", [], 0
for number in range(700):
    base = dice.choice(BASES)
    toml.write_bytes(base.encode())
    was = tomllib.loads(base)
    expected = {name: dict(was.get(name, {})) for name in ("replacements", "snippets")}
    for step in range(dice.randint(1, 6)):
        name = dice.choice(list(expected))
        table = expected[name]
        if table and dice.random() < 0.3: del table[dice.choice(list(table))]
        else: table[dice.choice(list(table)) if table and dice.random() < 0.3 else awkward(6)] = awkward(12)
        try:
            got = D.write_table(toml, name, table)
        except Exception as problem:
            wrong.append((number, step, type(problem).__name__, str(problem)[:80])); break
        now = tomllib.loads(toml.read_bytes().decode()) if toml.exists() else {}
        trips += 1
        if got != table or any(now.get(name, {}) != expected[name] for name in expected) or not D.same({k: v for k, v in now.items() if k not in expected}, {k: v for k, v in was.items() if k not in expected}):
            wrong.append((number, step, "reads differently")); break
check(f"writer: {trips} random changes on {len(BASES)} kinds of file — quotes, backslashes, line breaks, #, =, brackets, emoji, right-to-left, nothing, very long: each reads back as sent, the rest as it was",
      not wrong and trips > 2000, repr(wrong[:3]))
check("writer: nothing is left beside the file", beside(toml) == ["trips.toml"])

# ------------------------------------------------------------------ 2. config files written by hand
def change(text, name, edit):
    """What the file holds after a change to the table — or the refusal, with the file as it was."""
    toml.write_bytes(text.encode())
    try: D.change_table(toml, name, edit)
    except Refused as problem: return f"refused, file as it was: {toml.read_bytes() == text.encode()}"
    return toml.read_bytes().decode()
add = lambda table: table.update({"new": "N"})
REFUSED = "refused, file as it was: True"
BY_HAND = [  # (what it is, the file, the table, the change, the file afterwards)
    ("the table at the very end, no final line break", 'x = 1\n[replacements]\n"a" = "b"', "replacements", add, 'x = 1\n[replacements]\n"a" = "b"\n"new" = "N"\n'),
    ("the table missing, no final line break", "x = 1 # c", "replacements", add, 'x = 1 # c\n\n[replacements]\n"new" = "N"\n'),
    ("dotted keys instead of a table", 'snippets."a" = "b"\n', "snippets", add, REFUSED),
    ("an inline table", 'replacements = { a = "b" }\n', "replacements", add, REFUSED),
    ("a header with a comment after it", '[replacements] # mine\n"a" = "b" # c\n', "replacements", add, '[replacements] # mine\n"a" = "b" # c\n"new" = "N"\n'),
    ("a header with spaces and quotes", '  [ "replacements" ]  \n"a" = "b"\n[x]\n', "replacements", add, '  [ "replacements" ]  \n"a" = "b"\n"new" = "N"\n[x]\n'),
    ("CRLF line endings", '[replacements]\r\n"a" = "b"\r\n\r\n[other]\r\nx = 1\r\n', "replacements", add, '[replacements]\r\n"a" = "b"\r\n"new" = "N"\r\n\r\n[other]\r\nx = 1\r\n'),
    ("a byte-order mark (hark.py cannot load such a file either)", '﻿[replacements]\n"a" = "b"\n', "replacements", add, REFUSED),
    ("literal strings, one changed", "[replacements]\n'a' = 'b\\c'\n'd' = 'e\\f' # kept\n", "replacements", lambda t: t.update({"a": "x"}), "[replacements]\n\"a\" = \"x\"\n'd' = 'e\\f' # kept\n"),
    ("multi-line strings of both kinds, one removed", '[snippets]\nsig = """\\\n  Best,\nZoë"""\naddr = \'\'\'\n1 Main\n[replacements]\n# no comment\n\'\'\'\n[replacements]\nx = "y"\n', "snippets",
     lambda t: t.pop("sig"), '[snippets]\naddr = \'\'\'\n1 Main\n[replacements]\n# no comment\n\'\'\'\n[replacements]\nx = "y"\n'),
    ("comments and blank lines between entries", '[replacements]\n# one\n"a" = "b"\n\n# two\n"c" = "d"\n\n# end\n[x]\n', "replacements", lambda t: t.pop("a"), '[replacements]\n# one\n\n# two\n"c" = "d"\n\n# end\n[x]\n'),
    ("other tables and settings after it", '[replacements]\n"a" = "b"\n\n[styles]\n"Notes" = "casual"\nlist = [\n  "[replacements]", # c\n]\n', "replacements", add,
     '[replacements]\n"a" = "b"\n"new" = "N"\n\n[styles]\n"Notes" = "casual"\nlist = [\n  "[replacements]", # c\n]\n'),
    ("keys that need quoting", '[replacements]\n"a.b" = "1"\n"# c" = "2"\n\'[x]\' = "3"\n"" = "4"\n', "replacements", lambda t: t.pop("# c"), '[replacements]\n"a.b" = "1"\n\'[x]\' = "3"\n"" = "4"\n'),
    ("the same key bare in one table and quoted in the other", '[snippets]\nteh = "1"\n[replacements]\n"teh" = "2"\n', "replacements", lambda t: t.update({"teh": "3"}), '[snippets]\nteh = "1"\n[replacements]\n"teh" = "3"\n'),
    ("a bare key, changed", '[replacements]\nteh = "the"\nother = "x" # kept\n', "replacements", lambda t: t.update({"teh": "THE"}), '[replacements]\n"teh" = "THE"\nother = "x" # kept\n'),
    ("a table inside it, written first", '[replacements.sub]\nx = 1\n[replacements]\n"a" = "b"\n', "replacements", add, '[replacements.sub]\nx = 1\n[replacements]\n"a" = "b"\n"new" = "N"\n'),
    ("a setting written below the table by mistake", '[replacements]\n"a" = "b"\nhistory = true\n', "replacements", add, '[replacements]\n"a" = "b"\nhistory = true\n"new" = "N"\n'),
    ("the only entry removed, no final line break", '[replacements]\n"a" = "b"', "replacements", lambda t: t.clear(), "[replacements]\n"),
    ("the last entry removed before a comment that ends the file", '[replacements]\n"a" = "b"\n"c" = "d"\n# tail', "replacements", lambda t: t.pop("c"), '[replacements]\n"a" = "b"\n# tail'),
    ("nothing to change", 'x = 1\n[replacements]\n"a" = "b"', "replacements", lambda t: t.pop("not there", None), 'x = 1\n[replacements]\n"a" = "b"'),
]
for what, text, name, edit, after in BY_HAND:
    got = change(text, name, edit)
    check(f"by hand: {what}", got == after, repr(got))

# The same at random: a table written in many ways among other things; after a change, every other line is where it was.
def spelled(key): return dice.choice([key, f'"{key}"', f"'{key}'"] if key.replace("-", "").isalnum() and key.isascii() else [D.quoted(key)] if "'" in key else [D.quoted(key), f"'{key}'"])
def valued(value, nl): return dice.choice([D.quoted(value), f"'{value}'", f'"""{nl}{value}{nl}[replacements]{nl}# no comment"""', f"'''{nl}{value}{nl}[snippets]'''"])
OTHER = ['hotkey = "fn"   # the key', "", "# [replacements]", 'list = [\n  "a",  # [snippets]\n  "[replacements]",\n]', 'vocabulary = """\nlong\n[replacements]\n"x" = "y"\n"""', "when = 2026-12-16", "inline = { a = 'b' }"]
wrong, made = [], 0
for number in range(1500):
    nl = dice.choice(["\n", "\r\n"])
    name = dice.choice(["replacements", "snippets"])
    top = [line.replace("\n", nl) for line in dice.sample(OTHER, dice.randint(0, 4))]
    below = [dice.choice(["[styles]", "[[more]]", f"[{name}.inner]"]), *(line.replace("\n", nl) for line in dice.sample(OTHER, dice.randint(0, 3)))] if dice.random() < 0.7 else []
    header = dice.choice([f"[{name}]", f"[ {name} ]", f'["{name}"]', f"[{name}] # mine", f"  [{name}]\t#[x]"])
    keys = dice.sample(["teh", "a b", "x-y", "Zoë", "say hi", "[x]", "a = b", "é😀", "1", "a.b", "x#y"], dice.randint(1, 4))
    entries = [dice.choice(["", "  "]) + spelled(key) + dice.choice([" = ", "=", "  =\t"]) + valued("v " + key, nl) + dice.choice(["", "  # mine", ' # [x] "y" \'']) for key in keys]
    lines = [*top, header, "# under the header"]
    for entry in entries: lines += [entry, *dice.choice([[], [""], ["# between"], ["", "  # more"]])]
    text = nl.join(lines + below) + dice.choice([nl, ""])
    if "\r\n" not in text: nl = "\n"
    at = dice.randrange(len(keys))
    marker = nl.join(lines).index(entries[at])  # where the entry stands
    kind = dice.choice(["remove", "put", "new"])
    if kind == "remove": edit, fresh = (lambda t: t.pop(keys[at])), ""
    elif kind == "put": edit, fresh = (lambda t: t.update({keys[at]: "changed"})), f"{D.quoted(keys[at])} = \"changed\"{nl}"
    else: edit, fresh = add, f'"new" = "N"{nl}'
    toml.write_bytes(text.encode())
    try: D.change_table(toml, name, edit)
    except Exception as problem:
        wrong.append((type(problem).__name__, text)); continue
    out, made = toml.read_bytes().decode(), made + 1
    if kind == "new":
        last = nl.join(lines).index(entries[-1]) + len(entries[-1])
        want = text[:last] + nl + fresh + text[last + len(nl):]
    else:
        end = marker + len(entries[at])
        want = text[:marker] + fresh + text[end + len(nl):] if text[end:end + len(nl)] == nl else text[:marker] + fresh.rstrip("\r\n")
    if out != want and out != want + nl:  # (a file that ended without a line break may end with one now)
        wrong.append((kind, text, out, want))
check(f"by hand, at random: {made} files with the table written in many ways among other things — after a change, every byte outside the changed entry is where it was", not wrong and made == 1500, repr(wrong[:1]))

# ------------------------------------------------------------------ 3. what must be refused, with the file as it was
good = '# mine\nhotkey = "fn"\n\n[replacements]\n"a" = "b"\n'
for what, data in (("a mistake in it", b'hotkey = "fn\n[replacements]\n"a" = "b"\n'), ("half an entry", b'[replacements]\n"a" = "b"\n"half" = \n'), ("Latin-1", b'[replacements]\n"a" = "caf\xe9"\n'),
                   ("UTF-16", good.encode("utf-16")), ("a NUL byte", good.encode() + b"\x00"), ("old Mac line ends", good.encode().replace(b"\n", b"\r"))):
    toml.write_bytes(data)
    check(f"refused: a config file with {what} — left as it was, nothing beside it", refuses(D.change_table, toml, "replacements", add) and refuses(D.write_table, toml, "snippets", {"x": "y"})
          and toml.read_bytes() == data and beside(toml) == ["trips.toml"])
toml.write_text(good); toml.chmod(0o444)
check("refused: a read-only config file", refuses(D.change_table, toml, "replacements", add, kind=PermissionError) and toml.read_text() == good and beside(toml) == ["trips.toml"])
toml.chmod(0o644); os.chflags(toml, stat.UF_IMMUTABLE)
check("refused: a locked config file (the Finder's Locked box)", refuses(D.change_table, toml, "replacements", add, kind=OSError) and toml.read_text() == good and beside(toml) == ["trips.toml"])
os.chflags(toml, 0); toml.chmod(0)
check("refused: a config file that cannot be read", refuses(D.change_table, toml, "replacements", add, kind=PermissionError) and beside(toml) == ["trips.toml"])
toml.chmod(0o600)
locked = SCRATCH / "locked"; locked.mkdir(); inner = locked / "config.toml"; inner.write_text(good); locked.chmod(0o555)
check("refused: a config file in a read-only folder", refuses(D.change_table, inner, "replacements", add, kind=PermissionError) and inner.read_text() == good and beside(inner) == ["config.toml"])
locked.chmod(0o755)
real = SCRATCH / "dotfiles"; real.mkdir(); target = real / "hark.toml"; target.write_text(good); target.chmod(0o600)
for what, link, to in (("a symbolic link", SCRATCH / "link.toml", target), ("a relative symbolic link", SCRATCH / "relative.toml", "dotfiles/hark.toml"), ("a link to a link", SCRATCH / "chain.toml", SCRATCH / "link.toml")):
    link.symlink_to(to); before = len(tomllib.loads(target.read_text())["replacements"])
    D.change_table(link, "replacements", lambda table: table.update({what: "x"}))
    check(f"link: {what} stays a link, the file it points to is changed and keeps its permissions; nothing is left in either folder",
          link.is_symlink() and os.readlink(link) == str(to) and len(tomllib.loads(target.read_text())["replacements"]) == before + 1 and stat.S_IMODE(target.stat().st_mode) == 0o600
          and beside(target) == ["hark.toml"] and beside(link) == [link.name])
dangling = SCRATCH / "dangling.toml"; dangling.symlink_to(real / "not-yet.toml")
check("link: one that points to no file yet — the file is made where it points", D.change_table(dangling, "replacements", add) == {"new": "N"} and dangling.is_symlink() and (real / "not-yet.toml").read_text() == '[replacements]\n"new" = "N"\n')
toml.write_text(good)
for what, name, error in (("putting the new file in place", "replace", OSError(28, "No space left on device")), ("writing the new file to the disk", "fsync", OSError(5, "Input/output error")), ("… or Hark is interrupted there", "replace", KeyboardInterrupt())):
    original = getattr(os, name)
    def fail(*args, error=error): raise error
    setattr(os, name, fail)
    try: stopped = refuses(D.change_table, toml, "replacements", add, kind=type(error))
    finally: setattr(os, name, original)
    check(f"crash: {what} fails — the config is whole and as it was, no half-written file stays", stopped and toml.read_text() == good and beside(toml) == ["trips.toml"])

# ------------------------------------------------------------------ 5. the dictionary file
words = SCRATCH / "dictionary.txt"
hark.DICTIONARY = words
def heard():
    """The dictionary as hark.py reads it for a dictation."""
    hark._dictionary = (None, ())
    return list(hark.dictionary(SimpleNamespace(vocabulary="")))
def after(data, action, *args):
    words.write_bytes(data)
    return action(words, *args), words.read_bytes()
check("dictionary: comments, blank lines, no final line break", after(b"# Names\n\nAnthropic\n  # indented\n\nPyObjC", D.add_term, "Zoë") == (None, "# Names\n\nAnthropic\n  # indented\n\nPyObjC\nZoë\n".encode())
      and heard() == D.terms(words) == ["Anthropic", "PyObjC", "Zoë"])
check("dictionary: CRLF, no final line break", after(b"# Names\r\nAnthropic\r\nPyObjC", D.add_term, "Hark") == (None, b"# Names\r\nAnthropic\r\nPyObjC\r\nHark\r\n") and heard() == ["Anthropic", "PyObjC", "Hark"])
check("dictionary: a byte-order mark before the first term", after(b"\xef\xbb\xbfAnthropic\nPyObjC\n", D.add_term, "anthropic") == ("Anthropic", b"\xef\xbb\xbfAnthropic\nPyObjC\n")
      and after(b"\xef\xbb\xbfAnthropic\nPyObjC\n", D.remove_term, "Anthropic") == (True, b"\xef\xbb\xbfPyObjC\n") and heard() == ["PyObjC"] and after(b"\xef\xbb\xbf", D.add_term, "Hark") == (None, b"\xef\xbb\xbfHark\n"))
check("dictionary: terms that differ in capitals — a third is not added, one is removed alone", after(b"claude\nClaude\n", D.add_term, "CLAUDE") == ("claude", b"claude\nClaude\n")
      and after(b"claude\nClaude\nCLAUDE\n", D.remove_term, "Claude") == (True, b"claude\nCLAUDE\n"))
check("dictionary: a term that is there twice goes whole; a comment and a longer term that hold it stay", after(b"Hark\nOther\nHark\n  Hark \n# Hark\nHarken\n", D.remove_term, "Hark") == (True, b"Other\n# Hark\nHarken\n") and heard() == ["Other", "Harken"])
check("dictionary: a line that begins with # is a comment — never listed, never removed, never added", after(b"#tag\n  #other\nreal\n", D.remove_term, "#tag") == (False, b"#tag\n  #other\nreal\n") and D.terms(words) == heard() == ["real"]
      and refuses(D.term, "#tag") and refuses(D.term, "  #tag") and D.term("C# and F#") == "C# and F#")
check("dictionary: a term typed by hand with spaces at the ends, or spaces and a tab inside, is removed as it is listed", after(b"  Claude   Code  \nx\n", D.terms)[0] == ["Claude   Code", "x"]
      and after(b"  Claude   Code  \nx\n", D.remove_term, D.listed_term("Claude   Code")) == (True, b"x\n") and after(b"typed  by\thand\nx\n", D.remove_term, D.listed_term("typed  by\thand")) == (True, b"x\n"))
check("dictionary: old Mac and mixed line ends", after(b"One\rTwo\r", D.add_term, "Three")[0] is None and heard() == ["One", "Two", "Three"] and after(b"One\r\nTwo\nThree", D.add_term, "Four") == (None, b"One\r\nTwo\nThree\r\nFour\r\n"))
check("dictionary: no term can break a line of the file", all(refuses(D.term, typed) for typed in ("a\nb", "a\rb", "a b", "a b", "a\x85b", "a\x0bb", "a\x0cb", "a\x1cb", "a\x1db", "a\x1eb")))
check("dictionary: a file that is not UTF-8 is refused and left alone", refuses(lambda: after(b"caf\xe9\n", D.add_term, "First")) and refuses(D.remove_term, words, "caf") and words.read_bytes() == b"caf\xe9\n" and beside(words) == ["dictionary.txt"])
head, have, wrong = "# Names\n\n  # second comment\n", [], []
words.write_text(head)
for step in range(1200):
    if have and dice.random() < 0.4:
        gone = have.pop(dice.randrange(len(have)))
        if not D.remove_term(words, D.listed_term(gone)): wrong.append(("not removed", gone))
    else:
        with contextlib.suppress(Refused):
            term = D.term("".join(dice.choice(["a", "B", "é", "😀", " ", "  ", "#", "\t", "'", '"', "-", "日本", "ß", "İ", "‏", "﻿", "\xa0"]) for _ in range(dice.randint(1, 5))))
            there = D.add_term(words, term)
            if there is None: have.append(term)
            elif there.casefold() != term.casefold(): wrong.append(("said to be there", term, there))
    if step % 40 == 0 and not (heard() == D.terms(words) == have and words.read_text().startswith(head)): wrong.append(("differs", step))
check("dictionary: 1,200 terms added and removed at random — hark.py reads exactly what is left, in order; the comments stay", not wrong and heard() == have, repr(wrong[:3]))

# ------------------------------------------------------------------ 6. what the page saves is what the running Hark uses
class FakeHark:
    """What the settings page needs of the running Hark (as in test_settings.py)."""
    polisher = None
    set = hark.Hark.set
    def __init__(self, config): self.config, self.flashed, self.settings = config, [], None
    def flash(self, text): self.flashed.append(text)

def fresh(name, config=None):
    """A folder with a config file (the example's, or the one given) and the stand-in that has loaded it."""
    home = SCRATCH / name; home.mkdir()
    hark.STATE, hark.CONFIG, hark.DICTIONARY, hark._dictionary = home, home / "config.toml", home / "dictionary.txt", (None, ())
    hark.CONFIG.write_bytes((EXAMPLE if config is None else config).encode())
    person = FakeHark(hark.load_config())
    return person, settings_web.App(person, hark)

def restarted():
    """The config as Hark loads it at its next start."""
    with contextlib.redirect_stderr(io.StringIO()):
        return hark.load_config()

person, app = fresh("uses")
rest = {key: value for key, value in tomllib.loads(EXAMPLE).items() if key not in ("replacements", "snippets")}
TYPED = ['"', "'", "\\", "\t", "\n", "#", "=", "[", "]", "{", ",", ".", " ", "a", "Z", "é", "😀", "‏", "שלום", '"""', "\\n", "[replacements]", "日本語", "(", ")", "|", "*", "+", "?", "^", "$", "C++", ".net", "100%", "\xa0"]
sent, wrong = {"replacements": {}, "snippets": {}}, []
for step in range(400):
    table = dice.choice(list(sent))
    try:
        if sent[table] and dice.random() < 0.35:
            app.drop(table, phrase := dice.choice(list(sent[table]))); del sent[table][phrase]
        else:
            try: phrase, text = D.pair(dice.choice(list(hark.DEFAULTS)) if dice.random() < 0.1 else "".join(dice.choice(TYPED) for _ in range(dice.randint(1, 8))), "".join(dice.choice(TYPED) for _ in range(dice.randint(1, 20))))
            except Refused: continue
            app.put(table, phrase, text); sent[table][phrase] = text
        if getattr(person.config, table) != sent[table]: wrong.append(("the running Hark differs", step))
        if step % 20 == 0:
            loaded = restarted()
            if loaded.replacements != sent["replacements"] or loaded.snippets != sent["snippets"]: wrong.append(("a restarted Hark differs", step))
            if {key: value for key, value in tomllib.loads(hark.CONFIG.read_text()).items() if key not in sent} != rest: wrong.append(("the other settings changed", step))
            hark.expand("I use cloud code. a Z é 😀 C++ .net 100% (x) [replacements]", {**loaded.replacements, **loaded.snippets})
    except Exception as problem:
        wrong.append((step, type(problem).__name__, str(problem)[:100])); break
check("uses: 400 replacements and snippets put and removed through the page — the running Hark, a restarted Hark and the file agree after each; a dictation goes through them", not wrong, repr(wrong[:3]))
check("uses: nothing that was typed is in the log", not any("“" in line or "cloud" in line for line in logged) and any(line == "settings page: a snippet was added" for line in logged))
person, app = fresh("names")
for name in hark.DEFAULTS: app.put("replacements", name, "x"), app.put("snippets", name, "y")
check("uses: a phrase that is also the name of a setting does not keep Hark from starting", len(restarted().replacements) == len(hark.DEFAULTS) and restarted().hotkey == "fn")
person, app = fresh("words")
for term in ("Siobhan", "C++", "a|b (c)", "x" * 100, "Zoë 😀", "日本語"): app.add_term(D.term(term))
check("uses: the terms the page adds are the ones a dictation is given, and repair() takes them", list(hark.dictionary(person.config)) == ["Siobhan", "C++", "a|b (c)", "x" * 100, "Zoë 😀", "日本語"]
      and hark.repair("I met Siobahn today.", hark.dictionary(person.config)) == "I met Siobhan today.")
app.put("replacements", 'sounds = "x"', "s\nounds"); app.choose("sounds", False); app.choose("cleanup", "medium"); app.put("snippets", "history", "true"); app.choose("history", True)
loaded = restarted()
check("uses: switches and choices set between changes to the tables — all of it is there after a restart",
      (loaded.sounds, loaded.cleanup, loaded.history, loaded.replacements, loaded.snippets) == (False, "medium", True, {'sounds = "x"': "s\nounds"}, {"history": "true"}) and not person.flashed)

# tables changed by hand while Hark runs
person, app = fresh("by-hand", '# mine\nhotkey = "fn"\n\n[replacements]\n"teh" = "the"\n\n[snippets]\n"sig" = "Best"\n')
hark.CONFIG.write_text('# mine\nhotkey = "fn"\n\n[replacements]\n"teh" = "the"\n"by hand" = "added by hand"\n\n[snippets]\n# sig removed by hand\n"hand snippet" = "H"\n')
check("by hand while Hark runs: the page goes on showing what the running Hark uses", app.state()["replacements"] == [{"phrase": "teh", "text": "the"}] and app.state()["snippets"] == [{"phrase": "sig", "text": "Best"}])
app.put("replacements", "new", "N")
check("by hand while Hark runs: a change through the page keeps what was typed into that table, and Hark uses it from then on",
      person.config.replacements == {"teh": "the", "by hand": "added by hand", "new": "N"} == restarted().replacements and "# sig removed by hand\n" in hark.CONFIG.read_text())
check("by hand while Hark runs: an entry that the page still shows but the file no longer has can be removed", app.drop("snippets", "sig")[0] is True and person.config.snippets == {"hand snippet": "H"} == restarted().snippets)
hark.CONFIG.write_text('# mine\nhotkey = "fn"\n')
check("by hand while Hark runs: the whole table taken out by hand — the next change puts it back with the new entry alone", app.put("replacements", "again", "A")[0] and person.config.replacements == {"again": "A"}
      and hark.CONFIG.read_text() == '# mine\nhotkey = "fn"\n\n[replacements]\n"again" = "A"\n')
broken = '# mine\nhotkey = "fn\n[replacements]\n"teh" = "the"\n'
hark.CONFIG.write_text(broken)
check("by hand while Hark runs: a mistake typed into the file — changes to the tables are refused in words, the file is left alone",
      "has a mistake in it" in str(refuses(app.put, "replacements", "x", "y", kind=settings_web.Failed)) and refuses(app.drop, "replacements", "again", kind=settings_web.Failed) and hark.CONFIG.read_text() == broken)
said = app.choose("sounds", not person.config.sounds)[1]
check("by hand while Hark runs: a switch set on the page while the file has a mistake in it — the file is left alone, and the page says that it was not written (hark.py: save_setting)",
      hark.CONFIG.read_text() == broken and "could not be written" in said and person.flashed, said)
in_text = 'vocabulary = """\nsounds = true\n"""\nhotkey = \n'
hark.CONFIG.write_text(in_text)
check("by hand while Hark runs: … nor is a line inside the user's own text taken for the setting", "could not be written" in app.choose("sounds", not person.config.sounds)[1] and hark.CONFIG.read_text() == in_text)
person, app = fresh("crlf", '# mine\r\nhotkey = "fn"\r\nsounds = true\r\n\r\n[replacements]\r\n"teh" = "the"\r\n')
app.put("replacements", "new", "N")
check("by hand: a config with Windows line ends keeps them through a change to a table", hark.CONFIG.read_bytes() == b'# mine\r\nhotkey = "fn"\r\nsounds = true\r\n\r\n[replacements]\r\n"teh" = "the"\r\n"new" = "N"\r\n')
app.choose("sounds", False)
check("by hand: … and through a switch, a choice and a setting that the file did not have (hark.py: save_setting)", app.choose("cleanup", "none")[0] and app.choose("history", not person.config.history)[0]
      and hark.CONFIG.read_bytes() == b'# mine\r\nhotkey = "fn"\r\nsounds = false\r\ncleanup = "none"\r\nhistory = ' + (b"true" if person.config.history else b"false") + b'\r\n\r\n[replacements]\r\n"teh" = "the"\r\n"new" = "N"\r\n'
      and restarted().sounds is False, repr(hark.CONFIG.read_bytes()))

# a phrase that Hark hears as one that is there already
person, app = fresh("same-cue", '[snippets]\n"my  address" = "1 Main St"\n\n[replacements]\n"Teh" = "the"\n')
shown = app.state()["snippets"][0]
edited = app.put("snippets", *D.pair(shown["phrase"], "2 Oak Ave"))  # what the page's Edit and Change send
check("same cue: Edit on a snippet whose phrase was typed by hand with two spaces changes that entry — not a second one beside it, which Hark would never use",
      edited == (True, "Changed the snippet “my  address”.") and restarted().snippets == {"my  address": "2 Oak Ave"} == person.config.snippets and hark.expand("send it to my address", restarted().snippets) == "send it to 2 Oak Ave", repr(edited))
capitals = app.put("replacements", *D.pair("teh", "THE"))
check("same cue: a replacement put in other capitals than the one that is there changes that one", capitals == (True, "Changed “Teh” → “THE”.") and restarted().replacements == {"Teh": "THE"} and hark.expand("teh cat", restarted().replacements) == "THE cat", repr(capitals))
hark.CONFIG.write_text('[replacements]\n"net" = "N"\n".net" = "dot"\n"C" = "see"\n"c" = "sea"\n')
app.put("replacements", "c", "lower"); app.put("replacements", "C++", "plus"); app.put("replacements", ".NET", "DOT")
check("same cue: the very phrase comes before one in other capitals, and marks at the edges make another cue (“C++” beside “C”)", restarted().replacements == {"net": "N", ".net": "DOT", "C": "see", "c": "lower", "C++": "plus"}, repr(restarted().replacements))

# the white space at the ends of a text, which the page leaves out and an entry written by hand may have
by_hand = '[snippets]\n"long form" = """\nDear all,\n\nBest\n"""\n\n[replacements]\n"teh" = "the "\n'
person, app = fresh("ends", by_hand)
shown = app.state()["snippets"][0]
untouched = app.put("snippets", *D.pair(shown["phrase"], shown["text"])), app.put("replacements", *D.pair("teh", "the "))  # Edit, then Change, with nothing typed
check("white space at the ends: Edit and Change without a change is “nothing to change”, and the file keeps the entry as it was written", [done[0] for done in untouched] == [False, False] and hark.CONFIG.read_text() == by_hand
      and shown["text"] == "Dear all,\n\nBest\n" and person.config.snippets == {"long form": "Dear all,\n\nBest\n"}, repr((untouched, hark.CONFIG.read_text())))
check("white space at the ends: a text that was changed is stored without it", app.put("snippets", *D.pair("long form", "Dear all,\n\nBye\n"))[0] is True and restarted().snippets == {"long form": "Dear all,\n\nBye"})

# a change while a hand edit lands: the file is saved by an editor between the page's reading and its writing
person, app = fresh("lands", good)
by_hand = '# mine\nhotkey = "rightOption"\n\n[replacements]\n"a" = "b"\n"by hand" = "just saved"\n'
put_in_place = D.replace_file
def lands(path, data, *more):
    hark.CONFIG.write_text(by_hand)  # the editor's save
    put_in_place(path, data, *more)
D.replace_file = lands
try: outcome = refuses(app.put, "replacements", "new", "N", kind=settings_web.Failed)
finally: D.replace_file = put_in_place
now = tomllib.loads(hark.CONFIG.read_text())
check("a hand edit saved between the page's reading of the config and its writing is not written over: the page's change is refused in words, and nothing is left beside the file",
      "saved by something else just now" in str(outcome) and hark.CONFIG.read_text() == by_hand and person.config.replacements == {"a": "b"} and beside(hark.CONFIG) == ["config.toml"], repr((outcome, now)))
check("… and the next try makes it, with the hand edit kept", app.put("replacements", "new", "N")[0] and restarted().replacements == {"a": "b", "by hand": "just saved", "new": "N"} and restarted().hotkey == "rightOption")
person, app = fresh("lands-dictionary")
hark.DICTIONARY.write_text("Zoë\n")
def lands(path, data, *more):
    hark.DICTIONARY.write_text(hark.DICTIONARY.read_text() + "by hand\n")
    put_in_place(path, data, *more)
D.replace_file = lands
try: outcomes = refuses(app.add_term, "Siobhan", kind=settings_web.Failed), refuses(app.remove_term, "Zoë", kind=settings_web.Failed)
finally: D.replace_file = put_in_place
check("the same for the dictionary: a term added or removed while an editor saves the file does not cost the editor's lines", all("saved by something else just now" in str(outcome) for outcome in outcomes)
      and hark.DICTIONARY.read_text() == "Zoë\nby hand\nby hand\n" and beside(hark.DICTIONARY) == ["dictionary.txt"], repr(outcomes))

# a Hark that was killed between writing the new file and putting it in place
person, app = fresh("killed", good)
for file in (hark.CONFIG, hark.DICTIONARY):
    file.with_name(file.name + ".new").write_text("what a Hark that was killed half-way left here")
app.put("replacements", "new", "N"); app.add_term("Siobhan")
check("a new file left behind by a Hark that was killed half-way is gone after the next change, and the change is made",
      beside(hark.CONFIG) == ["config.toml"] and beside(hark.DICTIONARY) == ["dictionary.txt"] and restarted().replacements == {"a": "b", "new": "N"} and hark.dictionary(restarted()) == ("Siobhan",), repr((beside(hark.CONFIG), beside(hark.DICTIONARY))))

# ------------------------------------------------------------------ 4. changes at the same moment, through the real server
class Main:
    """Stands in for the app's main thread: one thread that runs what it is handed, in order."""
    def __init__(self):
        self.jobs = queue.SimpleQueue()
        threading.Thread(target=self.run, daemon=True).start()
    def run(self):
        while True: self.jobs.get()()
    def __call__(self, function, *args): self.jobs.put(lambda: function(*args))

person, app = fresh("together")
past = hark.STATE / "history.jsonl"
dist = SCRATCH / "dist"; dist.mkdir(); (dist / "index.html").write_text("<!doctype html><title>Hark settings</title>\n")
server = settings_web.Server(app, Main(), hark.log, dist=dist)
address = server.address()
port, base = int(address.split(":")[2].split("/")[0]), "/" + address.split("/", 3)[3]
def ask(name, content=None, token=""):
    connection = http.client.HTTPConnection("127.0.0.1", port, timeout=20)
    try:
        headers = {"Content-Type": "application/json", "X-Hark-Token": token, "Origin": f"http://127.0.0.1:{port}"} if content is not None else {}
        connection.request("GET" if content is None else "POST", base + "api/" + name, body=None if content is None else json.dumps(content).encode(), headers={"Sec-Fetch-Site": "same-origin", **headers})
        response = connection.getresponse()
        return response.status, json.loads(response.read())
    finally:
        connection.close()
token = ask("state")[1]["token"]
statuses = []
def many(number):
    for index in range(12):
        for name, content in (("replacements", {"action": "put", "phrase": f"r{number} {index}", "text": f'R{number} "{index}" \\ é😀'}), ("snippets", {"action": "put", "phrase": f"s{number} {index}", "text": f"S{number}\n{index}"}),
                              ("dictionary", {"action": "add", "term": f"Term{number}x{index}"}), ("settings", {"key": "sounds", "value": (index + number) % 2 == 0})):
            statuses.append(ask(name, content, token)[0])
threads = [threading.Thread(target=many, args=(number,)) for number in range(6)]
for thread in threads: thread.start()
for thread in threads: thread.join()
file = tomllib.loads(hark.CONFIG.read_text())
check("together: six pages making 288 changes of four kinds at the same moment — every one is answered and every one is in the files",
      statuses == [200] * 288 and file["replacements"] == {f"r{n} {i}": f'R{n} "{i}" \\ é😀' for n in range(6) for i in range(12)} and file["snippets"] == {f"s{n} {i}": f"S{n}\n{i}" for n in range(6) for i in range(12)}
      and sorted(D.terms(hark.DICTIONARY)) == sorted(f"Term{n}x{i}" for n in range(6) for i in range(12)), repr(sorted(set(statuses))))
check("together: the running Hark has what the files have; the rest of the config is the example's; nothing is left beside the files",
      person.config.replacements == file["replacements"] and person.config.snippets == file["snippets"] and person.config.sounds is file["sounds"]
      and {key: value for key, value in file.items() if key not in ("replacements", "snippets", "sounds")} == {key: value for key, value in tomllib.loads(EXAMPLE).items() if key not in ("replacements", "snippets", "sounds")}
      and sorted(entry.name for entry in hark.STATE.iterdir()) == ["config.toml", "dictionary.txt"])

# ------------------------------------------------------------------ 7. the history reader
def entry(number, size=20): return json.dumps({"time": f"t{number}", "app": "Notes", "kind": "dictation", "heard": "h" * size, "text": "é😀" * size}, ensure_ascii=False).encode() + b"\n"
def times(data, count=50):
    past.write_bytes(data)
    return [found.get("time") for found in D.history(past, count)]
check("history: no file, an empty file, blank lines, a folder in its place, a file that cannot be read — no entries, no error",
      D.history(past) == [] and times(b"") == [] and times(b"\n\n\n") == [] and D.history(SCRATCH) == [] and (past.chmod(0), D.history(past), past.chmod(0o600))[1] == [])
cut = entry(3)
check("history: a last line that is partly written — cut short, cut inside a character, without its line break", times(entry(1) + entry(2) + cut[:25]) == ["t2", "t1"]
      and times(entry(1) + entry(2) + cut[:cut.index("é".encode()) + 1]) == ["t2", "t1"] and times(entry(1) + entry(2)[:-1]) == ["t2", "t1"])
check("history: lines that are not UTF-8 hide only themselves", times(entry(1) + b'{"time": "t2", "text": "caf\xe9"}\n' + b"\xff\xfe\x00\n" + entry(4)) == ["t4", "t1"])
check("history: lines that are not objects — lists, text, numbers, brackets nested 200,000 deep, a number of 10,000 digits",
      times(entry(1) + b'[1, 2]\n"text"\n42\nnull\ntrue\n' + b"[" * 200000 + b"\n" + b'{"a":' * 200000 + b"\n" + b"9" * 10000 + b"\n" + entry(5)) == ["t5", "t1"])
with past.open("wb") as file:  # 300 MB that take no room on the disk, then 600 entries
    file.truncate(300 * 1024 * 1024); file.seek(0, os.SEEK_END)
    for number in range(600): file.write(entry(number))
check("history: a file of 300 MB — the newest 500 entries, in order, without reading the rest", past.stat().st_size > 300 * 1024 * 1024
      and [found["time"] for found in D.history(past, 500)] == [f"t{number}" for number in range(599, 99, -1)] and len(D.history(past)) == 50)
with past.open("wb") as file:  # two entries, then 300 MB without a line break
    file.write(entry(1) + entry(2)); file.truncate(300 * 1024 * 1024)
check("history: 300 MB without a line break after the entries — no entries, no error, and it stays 300 MB", D.history(past, 500) == [] and past.stat().st_size == 300 * 1024 * 1024)
past.write_bytes(entry(1) + b'{"time": 5, "app": null, "kind": ["x"], "text": {"a": 1}}\n')
person.config.history = True
status, shown = ask("history?count=500")
old = D.derived(b'{"time": 5, "app": null, "kind": ["x"], "text": {"a": 1}}')  # the id of a line that was written without one
check("history: over the page's address, with history kept — every field comes as text, and a line without an id has one made from the line", status == 200 and shown["kept"] is True
      and [found["time"] for found in shown["entries"]] == ["5", "t1"] and (shown["audio_kept"], shown["total"], shown["corrected"], shown["audio_seconds"]) == (False, 2, 0, 0)
      and shown["entries"][0] == {"id": old, "time": "5", "app": "", "kind": "['x']", "heard": "", "text": "{'a': 1}", "has_audio": False, "correction": ""}, repr(shown))
person.config.history = False
before = past.read_bytes()
status, shown = ask("history")
check("history: switched off — what the file holds is still listed, nothing new is being added, and the file stays", status == 200 and shown["kept"] is False and shown["audio_kept"] is False
      and [found["time"] for found in shown["entries"]] == ["5", "t1"] and ask("state")[1]["history_kept"] is False and past.read_bytes() == before, repr(shown))
past.unlink()
server.stop()

shutil.rmtree(SCRATCH, ignore_errors=True)
if still_open: print(f"{len(still_open)} OPEN (found in review, not failures)")
print("ALL PASS" if not failures else f"{len(failures)} FAILED: {failures}")
sys.exit(1 if failures else 0)
