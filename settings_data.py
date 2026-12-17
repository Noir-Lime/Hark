"""What Hark's settings page reads and writes: the dictionary file, the tables of the config file
(replacements, snippets), and the history with its corrections and its kept recordings.

Files and text only — no AppKit, no server, nothing of the running app — so that all of it can be
tested alone (test_settings.py). Whatever is changed is written to a new file beside the old one
and then moved into its place: a write that fails half-way costs nothing that was there. And a file
that something else has saved since it was read here (an editor) is not written over.
"""

import codecs
import hashlib
import json
import os
import re
import stat
import threading
import time
import tomllib
import unicodedata
from collections import deque
from pathlib import Path

TERM_LIMIT, KEY_LIMIT, VALUE_LIMIT = 100, 200, 5000  # characters: a dictionary term, a phrase, the text it stands for


class Refused(ValueError):
    """What was asked for is not done. Its text is the reason, one sentence for the user: show it,
    never log it."""


# ---------------------------------------------------------------------------- what was typed

def controls(text, allowed=""):
    """Whether the text holds control characters (other than the allowed ones), or halves of
    characters that no file can hold (JSON can spell them)."""
    return any(unicodedata.category(char) in ("Cc", "Cs") and char not in allowed for char in text)


def term(typed):
    """A dictionary term as typed → as it is stored: one line, single spaces, at most TERM_LIMIT characters."""
    typed = typed.strip()
    if len(typed.splitlines()) > 1:  # the dictionary is read line by line: the rest would become a term of its own
        raise Refused("A term is one line.")
    typed = " ".join(typed.split())
    if not typed:
        raise Refused("Type a term first.")
    if controls(typed):
        raise Refused("A term cannot contain control characters.")
    if typed.startswith("#"):
        raise Refused("A term cannot begin with “#” (in the dictionary file such a line is a comment).")
    if len(typed) > TERM_LIMIT:
        raise Refused(f"A term can be at most {TERM_LIMIT} characters.")
    return typed


def listed_term(typed):
    """A term to take out of the dictionary: as the file has it, which may be more than term() lets in
    (a line typed by hand). Only what no line can be is refused."""
    typed = typed.strip()
    if not typed or len(typed.splitlines()) > 1:
        raise Refused("A term is one line." if typed else "Say which term first.")
    return typed


def plain(text):
    """The text of a replacement or a snippet as it is stored: without the white space at its two
    ends, and with one kind of line break (a text box may give CR LF)."""
    return text.replace("\r\n", "\n").replace("\r", "\n").strip()


def pair(phrase, text):
    """A replacement or a snippet as typed → as it is stored. The phrase is one line; the text may have several."""
    phrase = phrase.strip()
    if len(phrase.splitlines()) > 1:
        raise Refused("The phrase is one line.")
    phrase = " ".join(phrase.split())
    if not phrase:
        raise Refused("Type the phrase first.")
    if controls(phrase):
        raise Refused("The phrase cannot contain control characters.")
    if len(phrase) > KEY_LIMIT:
        raise Refused(f"The phrase can be at most {KEY_LIMIT} characters.")
    text = plain(text)
    if not text:
        raise Refused("Type the text first.")
    if controls(text, allowed="\n\t"):
        raise Refused("The text cannot contain control characters.")
    if len(text) > VALUE_LIMIT:
        raise Refused(f"The text can be at most {VALUE_LIMIT:,} characters.")
    return phrase, text


# ---------------------------------------------------------------------------- files

UNSEEN = object()  # replace_file(): the caller has not read the file, so it is not compared


def content(path):
    """The file's bytes, or None when there is no such file."""
    try:
        return Path(path).read_bytes()
    except FileNotFoundError:
        return None


def replace_file(path, data, was=UNSEEN, private=False):
    """Puts `data` in the file's place in one step: written beside it, then moved over it. The file
    keeps its permissions, a symbolic link stays a link, and a read-only file is left alone. With
    `was` — what content() gave when the file was read — the file is left alone as well, and the
    change Refused, when it holds something else by now: saved by an editor a moment ago. With
    `private` the file is its owner's alone afterwards, whatever it was (the history, the corrections)."""
    target = Path(os.path.realpath(path))
    target.parent.mkdir(parents=True, exist_ok=True)
    mode = None
    if target.exists():
        if not os.access(target, os.W_OK):
            raise PermissionError(f"{target} is read-only")
        mode = stat.S_IMODE(target.stat().st_mode)
    fresh = target.with_name(target.name + ".new")  # always this name: what a Hark that was killed half-way left there goes with the next change
    fresh.unlink(missing_ok=True)
    try:
        closed = private or mode is not None  # the new file is its owner's alone from its first byte — never open wider than the old one, not for a moment
        with open(os.open(fresh, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600 if closed else 0o666), "wb") as file:
            if mode is not None and not private:
                os.fchmod(file.fileno(), mode)
            file.write(data)
            file.flush()
            os.fsync(file.fileno())
        if was is not UNSEEN and content(target) != was:
            raise Refused("The file was saved by something else just now, so nothing was changed: try again.")
        os.replace(fresh, target)
    finally:
        fresh.unlink(missing_ok=True)  # (gone already when all went well)


# ---------------------------------------------------------------------------- the dictionary file

def dictionary_text(path):
    """The dictionary file as text, whether it begins with a byte-order mark (which it then keeps),
    and its bytes as they were read (None: no file, and so no text)."""
    raw = content(path)
    try:
        return (raw or b"").decode("utf-8-sig"), (raw or b"").startswith(codecs.BOM_UTF8), raw
    except UnicodeDecodeError:
        raise Refused("The dictionary file is not UTF-8 text: save it as UTF-8 first (Edit Dictionary… in Hark's menu).") from None


def listed(text):
    """The terms in the dictionary's text, read the way hark.py reads them: one per line, “#” lines are comments."""
    return list(dict.fromkeys(line.strip() for line in text.splitlines() if line.strip() and not line.lstrip().startswith("#")))


def terms(path):
    """The terms in the dictionary file, in the file's order."""
    return listed(dictionary_text(path)[0])


def add_term(path, word):
    """Adds a term at the end of the dictionary file; everything that is there stays as it is. Returns
    None — or, when the term is there already in any capitals, the spelling that is there, and then
    nothing is changed."""
    text, marked, was = dictionary_text(path)
    there = next((known for known in listed(text) if known.casefold() == word.casefold()), None)
    if there is not None:
        return there
    newline = "\r\n" if "\r\n" in text else "\n"  # the file's own kind of line break
    text += ("" if not text or text.endswith(("\n", "\r")) else newline) + word + newline
    replace_file(path, (codecs.BOM_UTF8 if marked else b"") + text.encode("utf-8"), was)
    return None


def remove_term(path, word):
    """Takes a term's line out of the dictionary file (every line that holds exactly that term);
    comments and all other lines stay byte for byte. False if it was not there."""
    text, marked, was = dictionary_text(path)
    lines = text.splitlines(keepends=True)
    kept = [line for line in lines if line.strip() != word or line.lstrip().startswith("#")]
    if len(kept) == len(lines):
        return False
    replace_file(path, (codecs.BOM_UTF8 if marked else b"") + "".join(kept).encode("utf-8"), was)
    return True


# ---------------------------------------------------------------------------- tables of the config file

ESCAPES = {"\\": "\\\\", '"': '\\"', "\b": "\\b", "\t": "\\t", "\n": "\\n", "\f": "\\f", "\r": "\\r"}


def quoted(text):
    """Text as a TOML string on one line: quotes, backslashes, line breaks and invisible control
    characters are written as escapes, everything else as it is."""
    return '"' + "".join(ESCAPES.get(char) or (f"\\u{ord(char):04X}" if unicodedata.category(char) in ("Cc", "Zl", "Zp") else char)
                         for char in text) + '"'


def written(value):
    """A value as TOML writes it: text, yes/no or a number — all that these tables hold."""
    if isinstance(value, str):
        return quoted(value)
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, int):
        return str(value)
    if isinstance(value, float):
        return {"inf": "inf", "-inf": "-inf", "nan": "nan"}.get(str(value), repr(value))
    raise Refused("The settings page can only write text into the config file.")


def parsed(text):
    """TOML text as a dict, or None when it is not TOML."""
    try:
        return tomllib.loads(text)
    except tomllib.TOMLDecodeError:
        return None


def same(one, other):
    """Equal, and of the same kind all the way down (to Python, 1 == 1.0 == True)."""
    if type(one) is not type(other):
        return False
    if isinstance(one, dict):
        return one.keys() == other.keys() and all(same(one[key], other[key]) for key in one)
    if isinstance(one, list):
        return len(one) == len(other) and all(map(same, one, other))
    return one == other or (isinstance(one, float) and one != one and other != other)  # (not-a-number equals nothing, itself included)


def after_string(text, at):
    """`at` is at a quote: the position after the string that it opens, in any of TOML's four kinds."""
    quote, size = text[at], len(text)
    long = text.startswith(quote * 3, at)
    at += 3 if long else 1
    while at < size:
        if quote == '"' and text[at] == "\\":
            at += 2                      # an escaped character, whatever it is
        elif text[at] != quote:
            at += 1
        elif not long:
            return at + 1
        else:
            run = at
            while run < size and text[run] == quote:
                run += 1
            if run - at >= 3:
                return run               # (one or two quotes may stand right before the closing three)
            at = run
    return size


def after_pair(text, at):
    """`at` is where a `key = value` statement starts: the position after the line break that ends it.
    A string may run over several lines, and so may a value in brackets."""
    depth, size = 0, len(text)
    while at < size:
        char = text[at]
        if char in "\"'":
            at = after_string(text, at)
        elif char == "#":
            end = text.find("\n", at)
            at = size if end < 0 else end  # (the line break itself is looked at next)
        elif char == "\n" and depth <= 0:
            return at + 1
        else:
            depth += (char in "[{") - (char in "]}")
            at += 1
    return size


def pieces(text):
    """TOML text cut into its statements, each with the whole lines it covers: (kind, start, end), kind
    being "header" ([table]), "pair" (key = value), "comment" or "blank". Knows only as much TOML as
    that takes — the text has been through tomllib before, and the result goes through it again."""
    found, at, size = [], 0, len(text)
    while at < size:
        start = at
        while at < size and text[at] in " \t":
            at += 1
        if at < size and text[at] not in "#[\r\n":
            kind, at = "pair", after_pair(text, at)
        else:
            kind = "blank" if at >= size or text[at] in "\r\n" else "comment" if text[at] == "#" else "header"
            end = text.find("\n", at)
            at = size if end < 0 else end + 1
        found.append((kind, start, at))
    return found


def joined(chunks, newline):
    """Runs of whole lines, one after the other. The one that ended the file without a line break
    gets one when something follows it now."""
    chunks = [chunk for chunk in chunks if chunk]
    return "".join(chunk + (newline if index < len(chunks) - 1 and not chunk.endswith("\n") else "") for index, chunk in enumerate(chunks))


def rewritten(text, name, entries):
    """Config text in which the table [name] holds exactly `entries`, and everything else is as it was,
    byte for byte: other settings, other tables, every comment outside the table and the comment lines
    right under its header. Inside the table an entry that does not change keeps the line it is written
    on, a changed one is rewritten where it stood, new ones follow the last, and a missing table is
    added at the end. The result is read back before it is returned: the table must be what was asked
    for and all the rest what it was, or else Refused."""
    try:
        old = tomllib.loads(text)
    except tomllib.TOMLDecodeError as problem:
        raise Refused(f"The config file has a mistake in it ({problem}): correct it first, with Edit Config… in Hark's menu.") from None
    cannot = Refused(f"[{name}] is written in the config file in a way this page cannot change: edit the file instead, with Edit Config… in Hark's menu.")
    current = old.get(name, {})
    if not isinstance(current, dict):
        raise cannot
    newline = "\r\n" if "\r\n" in text else "\n"

    def line(key, value):
        return f"{quoted(key)} = {written(value)}{newline}"
    parts = pieces(text)
    headers = [index for index, part in enumerate(parts) if part[0] == "header"]
    mine = next((index for index in headers if same(parsed(text[parts[index][1]:parts[index][2]]), {name: {}})), None)
    if mine is None:
        if name in old:  # an inline table, dotted keys, or nothing but [name.something] headers
            raise cannot
        if not entries:
            return text
        chunks = [text, newline if text.strip() else "", f"[{name}]{newline}", *(line(key, value) for key, value in entries.items())]
    else:
        following = next((index for index in headers if index > mine), len(parts))
        lead = mine + 1
        while lead < following and parts[lead][0] == "comment":  # the comment lines right under the header stay there
            lead += 1
        keys = {}  # which entry each statement of the table writes
        for index in range(lead, following):
            if parts[index][0] == "pair":
                statement = parsed(text[parts[index][1]:parts[index][2]])
                if statement is None or len(statement) != 1:
                    raise cannot
                keys[index] = next(iter(statement))
        first, last = (min(keys), max(keys) + 1) if keys else (lead, lead)  # the entries: from the first to the last of them
        start = parts[first][1] if first < len(parts) else len(text)
        end = parts[last][1] if last < len(parts) else len(text)
        body, done = [], set()
        for index in range(first, last):
            key = keys.get(index)
            if index not in keys or key in entries and same(current.get(key), entries[key]):
                body.append(text[parts[index][1]:parts[index][2]])  # a comment or a blank line between entries, or an entry that stays as it is written
            elif key in entries and key not in done:
                body.append(line(key, entries[key]))
                done.add(key)
        stated = set(keys.values())
        body += [line(key, value) for key, value in entries.items() if key not in stated and not (key in current and same(current[key], value))]
        chunks = [text[:start], *body, text[end:]]
    result = joined(chunks, newline)
    new = parsed(result)

    def rest(document):
        return {key: value for key, value in document.items() if key != name}
    if new is None or not same(new.get(name, {}), dict(entries)) or not same(rest(new), rest(old)):
        raise cannot
    return result


def config_text(path, example=None):
    """The config file's text, and its bytes as they were read (None: no config file). With no config
    file the text is the example's — what `hark config` would create — or nothing."""
    was = content(path)
    raw = was if was is not None or example is None else content(example)
    try:
        return (raw or b"").decode("utf-8"), was
    except UnicodeDecodeError:
        raise Refused("The config file is not UTF-8 text: save it as UTF-8 first (Edit Config… in Hark's menu).") from None


def change_table(path, name, edit, example=None):
    """Reads the config file, lets `edit` change a copy of the entries of [name], and writes the file if
    that changed anything (creating it from the example when there is none). Returns the table as the
    file now gives it. Refused, with the file as it was, when the change cannot be made safely; OSError
    when the file cannot be written."""
    text, was = config_text(path, example)
    table = (parsed(text) or {}).get(name, {})
    entries = dict(table) if isinstance(table, dict) else {}
    edit(entries)
    result = rewritten(text, name, entries)
    if result != text:
        try:
            data = result.encode("utf-8")
        except UnicodeEncodeError:
            raise Refused("There is a character in it that cannot be saved.") from None
        replace_file(path, data, was)
    return tomllib.loads(result).get(name, {})


def write_table(path, name, entries, example=None):
    """Makes the table [name] of the config file hold exactly `entries`; see rewritten() for what stays."""
    def edit(table):
        table.clear()
        table.update(entries)
    return change_table(path, name, edit, example)


# ---------------------------------------------------------------------------- the history: entries, corrections, recordings
#
# Three things in Hark's folder:
#   history.jsonl       one line per dictation, added by hark.py (record)
#   corrections.jsonl   what was really said: exactly the corrections that hold, one line for each corrected entry
#   kept/<id>.wav       the recordings, when they are kept (hark.py: Keeper)
# The last two together are what a speech model can later be taught from, so a correction carries a
# copy of its entry and can be read without the history file. What is taken back or deleted is gone
# from the disk: the corrections file is written anew with every change (replace_file), without the
# lines that no longer hold. A file from before that rule — several lines for one entry, of which
# the latest counts, and "removed" lines — is read as it was meant, and put right by the next change
# or by tidy(). Entries and corrections are changed on Hark's main thread only. The recordings are
# also written, and deleted beyond the size limit, by a thread of their own: LOCK is held wherever a
# recording or a correction is written or deleted.

ID = re.compile(r"[0-9a-z-]{8,40}")                # an entry's id, which is also the name of its recording: nothing that could be a path
FIELDS = ("time", "app", "kind", "heard", "text")  # of a history entry, beside its id
WORD = re.compile(r"[^\W_]+(?:['’.-][^\W_]+)*")    # O'Neill, GPT-4, v1.2
LINE = 1024 * 1024                                 # bytes: no entry is this long; a longer line is passed over piece by piece
SECOND = 16000 * 2                                 # bytes that one second of a kept recording takes: 16 kHz, mono, 16 bits
LOCK = threading.Lock()


def history(path, count=50, most=8 * 1024 * 1024):
    """The newest entries of the history file, newest first and at most `count`: each a dict as
    hark.py wrote it. A line that cannot be read is left out. Only the end of the file is read (at
    most `most` bytes), however long the history has grown: for a look at what was just added
    (keep); what the page lists is read by scan()."""
    try:
        with open(path, "rb") as file:
            size, block = file.seek(0, os.SEEK_END), 64 * 1024
            while True:
                start = max(0, size - block)
                file.seek(start)
                data = file.read(size - start)
                if start == 0 or data.count(b"\n") > count or block >= most:
                    break
                block *= 4
    except OSError:
        return []
    lines = data.split(b"\n")  # (splitlines would also cut at a U+2028 inside a text)
    if start > 0:
        lines = lines[1:]      # the first line in the block began before it
    entries = []
    for line in reversed(lines):
        try:
            entry = json.loads(line.decode("utf-8")) if line.strip() else None
        except (ValueError, RecursionError):  # cut short by a crash or a full disk: hides only itself
            entry = None
        if isinstance(entry, dict):
            entries.append(entry)
            if len(entries) == count:
                break
    return entries


def places(folder):
    """In Hark's folder: the history file, the corrections file, the folder of recordings."""
    folder = Path(folder)
    return folder / "history.jsonl", folder / "corrections.jsonl", folder / "kept"


def recording(folder, name):
    """Where the recording of the entry with this id is kept — if it is."""
    return places(folder)[2] / f"{name}.wav"


def entry_id(typed):
    """An id as the page sends it. Refused unless it is exactly an id: only such a one is ever looked for, or made into a file's name."""
    if not isinstance(typed, str) or not ID.fullmatch(typed):
        raise Refused("That is not an entry of the history.")
    return typed


def correction(typed):
    """What was really said, as typed → as it is stored: 1 to 5,000 characters; it may have several lines."""
    typed = plain(typed)
    if not typed:
        raise Refused("Type what you said first.")
    if controls(typed, allowed="\n\t"):
        raise Refused("A correction cannot contain control characters.")
    if len(typed) > VALUE_LIMIT:
        raise Refused(f"A correction can be at most {VALUE_LIMIT:,} characters.")
    return typed


def as_text(value):
    """A field of a history entry as the page gets it: text, and nothing for a field that is missing."""
    return value if isinstance(value, str) else "" if value is None else str(value)


def decoded(raw):
    """One line of history.jsonl or corrections.jsonl as a dict — or None: a line cut short by a crash or a full disk hides only itself."""
    try:
        found = json.loads(raw.decode("utf-8")) if raw.strip() else None
    except (ValueError, RecursionError):
        return None
    return found if isinstance(found, dict) else None


def derived(raw):
    """An id for a history line that has none (written before entries had ids): made from the line itself, so it is the same every time."""
    return "old-" + hashlib.sha256(raw).hexdigest()[:16]


def scan(path):
    """Every line of the history file, oldest first: (id, entry, the line's bytes) — id and entry are
    None for a line that is no entry. Each entry has an id of its own: the one it was written with,
    or one derived from its line; a line that repeats the id of an earlier one gets another.
    No file: no lines. A file that cannot be read: OSError."""
    seen = {}
    try:
        file = open(path, "rb")
    except FileNotFoundError:
        return
    with file:
        begins = True  # a line begins here
        while raw := file.readline(LINE):
            whole = begins and (raw.endswith(b"\n") or len(raw) < LINE)  # not a piece of an overlong line
            begins = raw.endswith(b"\n")
            entry = decoded(raw) if whole else None
            if entry is None:
                yield None, None, raw
                continue
            name = entry.get("id")
            if not (isinstance(name, str) and ID.fullmatch(name)):
                name = derived(raw.strip())
            seen[name] = times = seen.get(name, 0) + 1
            yield name if times == 1 else derived(raw.strip() + b" %d" % times), entry, raw


def find(folder, name):
    """The history entry with this id; Refused when there is none."""
    for found, entry, _ in scan(places(folder)[0]):
        if found == name:
            return entry
    raise Refused("That entry is not in the history any more.")


def held(path):
    """The lines of the corrections file that hold, in the file's order: id → (what was really said,
    the line's bytes). Of several lines for one id the latest counts, and one that takes the
    correction back leaves none (a file from before the corrections file was kept tidy); a line
    that cannot be read hides only itself. A file that cannot be read: OSError."""
    found = {}
    for raw in (content(path) or b"").split(b"\n"):
        line = decoded(raw)
        if line and isinstance(line.get("id"), str):
            if line.get("correction") and isinstance(line["correction"], str) and line.get("removed") is not True:
                found[line["id"]] = line["correction"], raw  # (a later line takes the place of the earlier one)
            else:
                found.pop(line["id"], None)
    return found


def corrections(path):
    """The corrections that hold: id → what was really said. A file that cannot be read: OSError."""
    return {name: said for name, (said, _) in held(path).items()}


def spelled(line):
    """One line of the corrections file, as bytes: JSON on a single line for every reader — the two
    line separators that JSON lets through as they are (U+2028, U+2029) are written as escapes."""
    try:
        data = json.dumps(line, ensure_ascii=False).encode("utf-8")
    except UnicodeEncodeError:  # half a character in an old entry: written as an escape
        data = json.dumps(line).encode("ascii")
    return data.replace("\u2028".encode(), b"\\u2028").replace("\u2029".encode(), b"\\u2029")


def settle(path, lines):
    """Makes the corrections file hold exactly these lines (as held() gives them) — whole or not at
    all, and readable by its owner only. Lines that stay are carried over byte for byte; everything
    else that was in the file is gone from the disk. Nothing is written when the file is that already."""
    data = b"".join(raw + b"\n" for _, raw in lines.values())
    if data != (content(path) or b""):
        replace_file(path, data, private=True)


def now():
    return time.strftime("%Y-%m-%d %H:%M:%S")  # local time, as hark.py writes it into the entries


def correct(folder, name, said):
    """Notes what was really said in place of the entry with this id, with a copy of the entry: the
    one line of the corrections file for this entry, in the place of the one that was there.
    Returns (whether that changed anything, the entry)."""
    with LOCK:
        entry, file, audio = find(folder, name), places(folder)[1], recording(folder, name)
        lines = held(file)
        changed = name not in lines or lines[name][0] != said
        if changed:
            lines[name] = said, spelled({"id": name, "at": now(), "correction": said, **{field: as_text(entry.get(field)) for field in FIELDS},
                                         "audio": audio.name if audio.is_file() else ""})
        settle(file, lines)
        return changed, entry


def uncorrect(folder, name):
    """Takes the correction of the entry with this id back: every line of the corrections file that
    names the entry goes. False if it had no correction."""
    with LOCK:
        find(folder, name)
        file = places(folder)[1]
        lines = held(file)
        had = lines.pop(name, None) is not None
        settle(file, lines)  # (also when it had none: an earlier line for it, taken back long ago, may still be in the file)
        return had


def delete(folder, name):
    """Deletes the entry with this id: its correction is taken out of the corrections file, its
    recording removed (also one that was left half-written), its line taken out of the history file
    — in this order, so that whatever fails half-way leaves an entry that can be deleted again. The
    other entries' lines stay byte for byte, and the last one gets its line break if it had none
    (the next dictation is added right after it). Lines that are no entries — cut short by a crash
    or a full disk — go as well: the page shows them nowhere, so nothing else could remove them.
    Both files are their owner's alone afterwards. Returns whether there was a recording."""
    past, file, _ = places(folder)
    with LOCK:
        entries = [(found, raw) for found, _, raw in scan(past) if found is not None]
        if all(found != name for found, _ in entries):
            raise Refused("That entry is not in the history any more.")
        lines = held(file)
        lines.pop(name, None)
        settle(file, lines)
        audio = recording(folder, name)
        had = audio.is_file()
        audio.unlink(missing_ok=True)
        audio.with_name(audio.name + ".part").unlink(missing_ok=True)
        data = b"".join(raw for found, raw in entries if found != name)
        replace_file(past, data + (b"" if not data or data.endswith(b"\n") else b"\n"), private=True)
        return had


def tidy(folder):
    """Puts right what an earlier Hark left in its folder: a corrections file from before it was kept
    tidy is written anew with only the corrections that hold, and what a Hark that was killed
    half-way left beside the files — a history or corrections file not yet moved into place, a
    half-written recording — is removed. Nothing here touches the history file itself. Returns
    whether anything was there to put right."""
    past, file, kept = places(folder)
    with LOCK:  # (whoever writes these holds it: what lies there now is nobody's work in progress)
        stale = [path for path in (past.with_name(past.name + ".new"), file.with_name(file.name + ".new")) if path.exists()]
        try:
            stale += [Path(one.path) for one in os.scandir(kept) if one.name.endswith(".wav.part")]
        except FileNotFoundError:
            pass  # nothing has been kept yet
        for path in stale:
            path.unlink(missing_ok=True)
        was = content(file)
        settle(file, held(file))
        return bool(stale) or content(file) != was


def keep(folder, name, data):
    """Writes the recording of the entry with this id: kept/<id>.wav, in a folder and a file that only
    their owner can read, under another name until it is whole. Not written — False — when the entry
    is not among the newest of the history: it was deleted on the settings page meanwhile."""
    past, _, kept = places(folder)
    target = recording(folder, entry_id(name))
    with LOCK:
        if not any(entry.get("id") == name for entry in history(past)):
            return False
        kept.mkdir(mode=0o700, exist_ok=True)
        kept.chmod(0o700)
        part = target.with_name(target.name + ".part")
        part.unlink(missing_ok=True)
        try:
            with open(os.open(part, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600), "wb") as file:
                file.write(data)
            os.replace(part, target)
        finally:
            part.unlink(missing_ok=True)  # (gone already when all went well)
    return True


def trim(folder, limit):
    """Holds the recordings that have no correction to `limit` bytes: beyond it the oldest are deleted.
    A recording with a correction is never deleted here and does not count. What a Hark that was
    killed left half-written goes too. When the corrections cannot be read, nothing is deleted
    (OSError). Returns how many recordings were deleted."""
    _, file, kept = places(folder)
    with LOCK:
        corrected, loose = corrections(file), []
        try:
            found = list(os.scandir(kept))
        except FileNotFoundError:
            return 0
        for one in found:
            name, ending = os.path.splitext(one.name)
            if ending == ".part":
                os.unlink(one.path)
            elif ending == ".wav" and ID.fullmatch(name) and name not in corrected and one.is_file(follow_symlinks=False):
                made = one.stat(follow_symlinks=False)
                loose.append((made.st_mtime_ns, one.name, made.st_size, one.path))
        size, gone = sum(one[2] for one in loose), 0
        for _, _, room, path in sorted(loose):
            if size <= limit:
                break
            os.unlink(path)
            size, gone = size - room, gone + 1
        return gone


def shown(folder, count=50):
    """The history as the page shows it: the newest entries first and at most `count` — each with its
    id, whether its recording is there, and its correction ("" for none) — and, over the whole file,
    how many entries there are, how many of them have a correction, and how many seconds of
    recordings are kept. A file that cannot be read: OSError."""
    past, file, kept = places(folder)
    corrected, last, total, fixed, room = corrections(file), deque(maxlen=count), 0, 0, 0
    for name, entry, _ in scan(past):
        if entry is not None:
            total, fixed = total + 1, fixed + (name in corrected)
            last.append((name, entry))
    try:
        room = sum(max(0, one.stat().st_size - 44) for one in os.scandir(kept) if one.name.endswith(".wav") and ID.fullmatch(one.name[:-4]) and one.is_file())
    except FileNotFoundError:
        pass  # nothing has been kept yet
    return {"total": total, "corrected": fixed, "audio_seconds": round(room / SECOND, 1),
            "entries": [{"id": name, **{field: as_text(entry.get(field)) for field in FIELDS}, "has_audio": recording(folder, name).is_file(),
                         "correction": corrected.get(name, "")} for name, entry in reversed(last)]}


WORDS = Path("/usr/share/dict/words")  # the system's word list: 236,000 words, 2.5 MB
ENDINGS = ("s", "es", "ed", "d", "ing", "ly")  # that list has few inflected forms
EVERYDAY = frozenset("okay ok email online website internet app hi yep nope gonna wanna".split())  # … and, being from 1934, none of these
listed_words = None  # the list's lower-case entries, read the first time a suggestion needs them (never at import)


def ordinary(word):
    """Whether a word is an ordinary one, which a capital at the start of a sentence does not make
    a name: its lower-case form is in the system's word list as a lower-case entry — also after
    taking off a common ending ("coming" is "come", "running" is "run") — or it is one of a few
    everyday words that the list lacks (“Emails” is “email”). Of “Let's”, “We've” and “Follow-up”
    each part is looked at, and “Isn't” is “is”. Without the word list every word is ordinary: then
    no such capital counts."""
    global listed_words
    if listed_words is None:
        try:
            listed_words = frozenset(line for line in WORDS.read_text(encoding="utf-8", errors="replace").split("\n") if line and line == line.lower())
        except OSError:
            listed_words = frozenset()
    if not listed_words:
        return True

    def plain(part):
        if len(part) < 2 or part in listed_words or part in EVERYDAY or part in ("ll", "ve"):  # (a letter alone: the s of “let's”; the ends of “we'll” and “you've”)
            return True
        for ending in ENDINGS:
            stem = part[:-len(ending)]
            if part.endswith(ending) and len(stem) > 1 and (stem in listed_words or stem in EVERYDAY or stem + "e" in listed_words or stem[-1] == stem[-2] and stem[:-1] in listed_words):
                return True
        return False
    word = word.lower()
    return any(all(plain(part) for part in re.split(r"['’.-]", form)) for form in (word, re.sub(r"n['’]t$", "", word)))


def suggestions(said, typed, known, most=3):
    """Terms of a correction that look like names or jargon and that Hark did not write: for the page
    to offer for the dictionary. A word counts when it has a capital after its first letter or a
    digit among its letters, or when it begins with a capital where no sentence begins; at the
    beginning of a sentence a capital counts only when the typed text does not have the word at all
    and the word is not an ordinary one (“Siobhan said so.”, but not “Thanks for coming.”).
    Words that count and stand side by side are one term ("Claude Code"). Left out: what the typed
    text has as it is, and what is in the dictionary (`known`) in any capitals."""
    typed = " ".join(typed.split())
    have, typed_words = {term.casefold() for term in known}, {word.casefold() for word in WORD.findall(typed)}
    offered, run, end = [], [], 0

    def close():
        term, words = " ".join(run), len(run)
        run.clear()
        if (term and words <= 4 and len(term) <= TERM_LIMIT and term.casefold() not in have  # (five capitals in a row are a shout, not a name)
                and not re.search(r"(?<!\w)" + re.escape(term) + r"(?!\w)", typed)):
            have.add(term.casefold())
            offered.append(term)
    for found in WORD.finditer(said):
        word, gap = found.group(), said[end:found.start()]
        opens = not end or any(mark in gap for mark in ".!?…:\n")  # the word begins a sentence: the first one, or after a full stop or a line break
        end = found.end()
        special = any(char.isupper() for char in word[1:]) or any(char.isdigit() for char in word) and any(char.isalpha() for char in word)
        counts = (len(word) > 1 and not re.match(r"I['’]", word) and not re.fullmatch(r"[\d.,]+[a-z]{1,2}", word)  # not “I’m”, not “3pm” or “1st”
                  and (special or word[0].isupper() and (not opens or word.casefold() not in typed_words and not ordinary(word))))
        if not (counts and run and gap == " "):
            close()
        if counts:
            run.append(word)
    close()
    return offered[:most]
