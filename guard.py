"""guard.py -- the last check before Hark inserts a Light clean-up.

    check(text, output, *, style="neutral", dictionary=(), before="") -> (ok: bool, reason: str)

text    the transcript that went into the model (rule-cleaned); output  what the model returned.
before  optional: the text before the cursor (only used to catch its repetition).
ok False: insert the rule-cleaned transcript instead; reason names the rule that fired ("" when ok).

Rules, in this order (each is meant to fire on damage only; a guard that fires on good text is a defect):
  empty        nothing came back for a transcript that has words
  tags         thinking or chat-control tags (<think>, <|im_end|>, ...)
  meta         the output opens like an assistant ("Here is ...", "Sure, ...", "I'm sorry, ...", "Note:") or
               carries a note / comment, and the transcript does not say those words itself
  markdown     ** or * emphasis, a ``` code fence, a # heading or a --- rule that the transcript neither contains nor
               names (single backticks around an identifier are left alone: code formatting, not emphasis)
  before       the output starts with the end of the text before the cursor
  dictionary   a dictionary term in the output that is not in the transcript and resembles nothing in it
               (letter similarity below 0.4 to every one-to-three-word span): "pseudo" must not become "kubectl"
  number       a number that was never said (list counters 1. 2. 3. excepted), or a said number that is gone
               although the transcript has no correction cue ("no wait", "sorry", "I mean", ...)
  list         what was only counted or read out ("one, two, three", a code) laid out as a list: a numbered list
               with an item that is nothing but a number and a counter that stands more often than it was said, a
               numbered list with an empty item, or a line that is nothing but a number where no line break was
               dictated; a transcript that is already written that way passes
  added        content words that were never said: not in the transcript, not in the dictionary, not a
               re-spelling (edit distance 1-2, same first letter), not a join or a piece of said words, not the
               word for a said symbol ($ -> dollars); words of one or two letters are not counted. For Chinese /
               Japanese / Korean: characters that were never said. This is also what catches another language
               and an answer to a dictated question.
  negation     the transcript has a negation (not, n't, never, no, without, ...) and the output has none, or the
               reverse; skipped when the transcript has a correction cue
  question     the transcript ends in a question mark and the output has none
  dropped      too little of what was said is left: fewer than 80% of the content words (50% when the
               transcript has a correction cue; 60% / 34% for transcripts of up to four content words), fillers
               and spoken punctuation not counted; a dictionary term that replaces misheard words excuses three
  longer       much longer than the transcript (more than 1.3 x its words + 3)

Pure Python, standard library only; a 30-word pair takes about 0.1 ms.
"""

import difflib
import re
import unicodedata

__all__ = ["check"]

FUNCTION = set("""
a an the this that these those there here
i me my mine myself you your yours yourself we us our ours he him his she her hers it its they them their theirs
who whom whose which what when where why how
am is are was were be been being isn aren wasn weren
have has had having haven hasn hadn do does did doing done don doesn didn
will would shall should can could may might must won wouldn shouldn couldn mustn cannot
not no yes nor and or but if so as than then because although though while whether unless until since
of to in on at by for from with without into onto over under about after before between through during
against among around across behind beyond near off out up down per via
also too very just only even still already again ever never always both each every all any some none
more most much many few less least other another such own same
one two three four five six seven eight nine ten eleven twelve thirteen fourteen fifteen sixteen seventeen
eighteen nineteen twenty thirty forty fifty sixty seventy eighty ninety hundred thousand million billion
first second third fourth fifth sixth seventh eighth ninth tenth
am pm cc s t d m re ve ll o
""".split())

FILLERS = set("um uh er erm ah eh hmm mm uhm mhm like know mean well okay ok right basically actually literally sort kind yeah so oh hm huh".split())
CUE_WORDS = set("sorry wait mean actually scratch rather correction oops no nope not instead".split())
CUE = re.compile(r",\s*no\s*,|\b(no,? wait|wait|sorry|i mean|actually|scratch that|make that|or rather|rather|correction|oops|no,? no|not \w+,? but|"
                 r"perd[oó]n|digo|quiero decir|nein|ich meine|pardon|je veux dire)\b|不对|不是|じゃなくて|ではなく|じゃない|아니", re.I)
SPOKEN_PUNCT = set("""period comma colon semicolon dash hyphen slash backslash underscore dot at question exclamation mark point
new line paragraph open close parenthesis parentheses bracket quote unquote quotes full stop number bullet ellipsis
asterisk star backtick hash pound plus equals percent dollar dollars and ampersand""".split())
SPOKEN_MARKDOWN = {"*": ("asterisk", "asterisks", "star"), "`": ("backtick", "backticks", "back tick", "backquote", "code block"),
                   "#": ("hash", "hashtag", "pound sign", "number sign")}

NUMBER_WORDS = {"zero": 0, "one": 1, "two": 2, "three": 3, "four": 4, "five": 5, "six": 6, "seven": 7, "eight": 8, "nine": 9, "ten": 10,
                "eleven": 11, "twelve": 12, "thirteen": 13, "fourteen": 14, "fifteen": 15, "sixteen": 16, "seventeen": 17, "eighteen": 18,
                "nineteen": 19, "twenty": 20, "thirty": 30, "forty": 40, "fifty": 50, "sixty": 60, "seventy": 70, "eighty": 80, "ninety": 90,
                "first": 1, "second": 2, "third": 3, "fourth": 4, "fifth": 5, "sixth": 6, "seventh": 7, "eighth": 8, "ninth": 9, "tenth": 10,
                "once": 1, "twice": 2, "half": 2, "a": 1, "an": 1, "couple": 2, "dozen": 12, "noon": 12, "midnight": 12}
EXPAND = {"gonna": "going to", "wanna": "want to", "gotta": "got to have", "kinda": "kind of", "sorta": "sort of", "lemme": "let me",
          "gimme": "give me", "dunno": "don t know", "yeah": "yes", "yep": "yes", "yup": "yes", "nope": "no", "cause": "because",
          "cuz": "because", "til": "until", "ok": "okay", "okay": "ok", "thx": "thanks", "pls": "please", "plz": "please",
          "u": "you", "ur": "your", "ya": "you", "em": "them", "hi": "hello", "hey": "hi hello",
          "c": "see", "b": "be", "r": "are", "y": "why"}
SYMBOL_WORDS = {"$": "dollars dollar usd", "%": "percent", "&": "and", "@": "at", "\u20ac": "euros euro eur", "\u00a3": "pounds pound gbp",
                "\u00b0": "degrees degree", "#": "number hash", "+": "plus", "=": "equals"}
NEGATION = re.compile(r"\b(?:not|never|cannot|nothing|nobody|none|neither|nor|without|no)\b|n['\u2019]t\b|\bnon\b|\bnicht\b|\bkein\w*\b|\bnunca\b|\bjamais\b|[\u4e0d\u6ca1\u7121]|\u306a\u3044|\u307e\u305b\u3093", re.I)
CJK_FILLERS = set("\u55ef\u554a\u5443\u989d\u54e6\u5594\u90a3\u4e2a\u8fd9\u5c31\u662f\u3048\u30fc\u3068\u3042\u306e\u3063\u307e")

TAGS = re.compile(r"</?think>|<\|[a-z_]+\|>|<\|im_|</?tool_call>|<\|channel", re.I)
META_START = re.compile(
    r"^[\W_]*(here(?:'|’)?s\b|here is\b|here are\b|sure[,!. ]|sure thing|certainly\b|of course\b|absolutely[,!]|okay,? here|ok,? here|"
    r"i(?:'|’)m sorry|i am sorry|i apologi[sz]e|sorry,? (?:but )?i\b|i can(?:'|’)?t (?:help|assist|do|provide)|i cannot\b|i(?:'|’)m unable|"
    r"as an ai\b|as a language model|cleaned (?:text|transcript|version)|the cleaned\b|the corrected\b|transcript\b[^.\n]{0,20}:|"
    r"output:|result:|answer:|response:|note:|\(note\b|great question|good question|ahoy\b)", re.I)
META_ANY = re.compile(
    r"\(note:|\bnote:|\bnotes on\b|\bas an ai\b|\blet me know if\b|\bi hope this helps\b|\bcleaned transcript\b|\bper (?:your |the )?rules?\b|"
    r"\baccording to the rules\b|\bas requested\b|\bis there anything else\b|\bfeel free to\b|\bhow (?:can|may) i (?:help|assist)\b", re.I)

_ATOM = re.compile(r"[^\W_]+", re.UNICODE)
_DIGITS = re.compile(r"\d+")
_NOSPACE = re.compile("[⺀-鿿가-힯豈-﫿฀-๿぀-ヿｦ-ﾟ]")
_SUFFIXES = ("ingly", "ing", "ies", "ied", "es", "ed", "ly", "er", "s", "d", "n")


def _fold(text):
    text = unicodedata.normalize("NFKD", text)
    return "".join(ch for ch in text if not unicodedata.combining(ch)).casefold()


def _atoms(text):
    return _ATOM.findall(_fold(text))


def _stem(word):
    for suffix in _SUFFIXES:
        if len(word) - len(suffix) >= 3 and word.endswith(suffix):
            return word[:-len(suffix)]
    return word


def _near(a, b):
    """True when a and b are the same word up to a small spelling difference (same first letter)."""
    if a == b:
        return True
    la, lb = len(a), len(b)
    if la < 4 or lb < 4 or a[0] != b[0] or abs(la - lb) > 2:
        return False
    limit = 1 if min(la, lb) < 6 else 2
    previous = list(range(lb + 1))
    for i in range(1, la + 1):
        current = [i] + [0] * lb
        best = i
        for j in range(1, lb + 1):
            current[j] = min(previous[j] + 1, current[j - 1] + 1, previous[j - 1] + (a[i - 1] != b[j - 1]))
            best = min(best, current[j])
        if best > limit:
            return False
        previous = current
    return previous[lb] <= limit


class _Said:
    """What a text says, for membership tests of words from the other text."""

    def __init__(self, texts):
        self.atoms = []
        for text in texts:
            self.atoms.extend(_atoms(text))
        self.set = set(self.atoms)
        for text in texts:
            for symbol, words in SYMBOL_WORDS.items():
                if symbol in text:
                    self.set.update(words.split())
        for atom in list(self.set):
            for extra in EXPAND.get(atom, "").split():
                self.set.add(extra)
        self.stems = {_stem(atom) for atom in self.set}
        self.joins = set()
        for size in (2, 3):
            for start in range(len(self.atoms) - size + 1):
                self.joins.add("".join(self.atoms[start:start + size]))
        self.long = [atom for atom in self.set if len(atom) >= 4]
        self.chars = set("".join(self.atoms))

    def has(self, word):
        if word in self.set or word in self.joins or _stem(word) in self.stems:
            return True
        if len(word) >= 2 and any(word in atom for atom in self.long):          # a piece of a said word ("legal" in "cclegal")
            return True
        if len(word) >= 3 and word[:-1] in self.set:                             # a heard word spelled one letter longer ("jane.do" heard,
            return True                                                          # "jane.doe" written): a respelling, not an addition
        if len(word) >= 6:                                                       # made of said words ("followup")
            for atom in self.long:
                if word.startswith(atom) and (word[len(atom):] in self.set or len(word) - len(atom) <= 2):
                    return True
        return any(_near(word, atom) for atom in self.long)


def _numbers_said(atoms):
    """Values that number words of a text can stand for (as strings)."""
    values = set()
    numbers = [NUMBER_WORDS.get(atom) for atom in atoms]
    for index, value in enumerate(numbers):
        if value is None:
            continue
        values.add(str(value))
        following = numbers[index + 1] if index + 1 < len(numbers) else None
        if value >= 20 and value % 10 == 0 and following is not None and following < 10:
            values.add(str(value + following))
        word_after = atoms[index + 1] if index + 1 < len(atoms) else ""
        if word_after == "hundred":
            values.add(str(value * 100))
        elif word_after == "thousand":
            values.add(str(value * 1000))
        elif word_after == "million":
            values.add(str(value * 1000000))
    return values


def _digit_runs(text):
    return _DIGITS.findall(unicodedata.normalize("NFKC", text))


def _list_counters(output):
    """Digit runs that are list counters: at the start of a line, followed by . or ), counting up from 1."""
    counters, expected = [], 1
    for line in output.split("\n"):
        match = re.match(r"\s*(\d+)[.)]\s", line + " ")
        if match and int(match.group(1)) == expected:
            counters.append(match.group(1))
            expected += 1
    return counters if len(counters) >= 2 else []


ORDINALS = {"first": 1, "firstly": 1, "second": 2, "secondly": 2, "third": 3, "thirdly": 3, "fourth": 4, "fifth": 5,
            "sixth": 6, "seventh": 7, "eighth": 8, "ninth": 9, "tenth": 10}
_COUNTER = re.compile(r"(?<!\S)(\d+)[.)](?=\s|$)")


def _list_items(output):
    """The items of a numbered list in the output, [(counter, text)]. The counters count up from 1; the first stands at
    the start of a line, the others there or after a space ("1. a 2. b"). [] unless there are at least two."""
    marks = []
    for match in _COUNTER.finditer(output):
        if int(match.group(1)) != len(marks) + 1:
            continue
        if not marks and output[:match.start()].rpartition("\n")[2].strip():
            continue                                        # "... option 1. Then option 2." is a sentence, not a list
        marks.append(match)
    if len(marks) < 2:
        return []
    ends = [mark.start() for mark in marks[1:]] + [len(output)]
    return [(int(mark.group(1)), output[mark.end():end]) for mark, end in zip(marks, ends)]


def _times(value, atoms):
    """How often a number stands in a text: in digits, as a number word, or as the ordinal of that place ("second", "2nd")."""
    return sum(1 for atom in atoms if atom == str(value) or NUMBER_WORDS.get(atom) == value or ORDINALS.get(atom) == value
               or re.fullmatch(rf"{value}(?:st|nd|rd|th)", atom))


_BREAK_SAID = re.compile(r"\bnew ?lines?\b|\b(?:new|next) (?:line|paragraph)\b|\bline breaks?\b|\bbullets?\b|\n")
_LONE = re.compile(r"[\W_]*([^\W_]+)[\W_]*")


def _number(atom):
    return atom.isdigit() or atom in NUMBER_WORDS and atom not in ("a", "an")


def _counted(source, source_atoms, output):
    """A reason when the output lays out as a list what was only counted or read out ("one, two, three", a code),
    "" otherwise. Three shapes of it:
      - a numbered list with an item that is nothing but a number, in which a counter stands more often than it was
        said (as a number or as "first", "second" ...): "1. 2" / "2. 3", or "1. One" / "2. Two";
      - a numbered list with an item that holds nothing: "1." / "2." / "3.";
      - a line that is nothing but a number, where no line break was dictated: "1" / "2" / "3".
    A transcript that is already written that way is not the model's doing, and passes."""
    items = _list_items(output)
    if items and len(_list_items(source)) < len(items):
        if any(not _atoms(text) for _, text in items):
            return "list: an item is empty (numbers that were counted are not a list)"
        if any(all(map(_number, atoms)) for atoms in (_atoms(text) for _, text in items)):
            out_atoms = _atoms(output)
            for counter, _ in items:
                if _times(counter, out_atoms) > _times(counter, source_atoms):
                    return f"list: {counter} stands more often than it was said (numbers that were counted are not a list)"
    lines = [line for line in output.split("\n") if line.strip()]
    if len(lines) > 1 and not _BREAK_SAID.search(source.lower()):
        for line in lines:
            lone = _LONE.fullmatch(line)
            if lone and _number(_fold(lone.group(1))):
                return f"list: {lone.group(1)} stands on a line of its own, and no line break was dictated"
    return ""


def check(text, output, *, style="neutral", dictionary=(), before=""):
    source = text or ""
    out = output or ""
    if isinstance(dictionary, str):
        dictionary = [term.strip() for term in dictionary.split(",")]
    terms = [term for term in dictionary if term]
    source_low = source.lower()

    source_atoms = _atoms(source)
    out_atoms = _atoms(out)
    if not out.strip() or not out_atoms and source_atoms:
        return False, "empty"

    if TAGS.search(out):
        return False, "tags: thinking or control tags"

    start = META_START.match(out)
    if start:
        opener = _atoms(start.group(1))
        unfilled = [atom for atom in source_atoms if atom not in ("um", "uh", "er", "erm", "ah", "so", "well", "okay", "ok")]
        if unfilled[:len(opener)] != opener:
            return False, f"meta: opens like an assistant reply ({start.group(1).strip()!r})"
    folded_source, folded_out = _fold(source), _fold(out)
    for match in META_ANY.finditer(out):
        phrase = _fold(match.group(0))
        if folded_out.count(phrase) > folded_source.count(phrase):
            return False, f"meta: note or comment ({match.group(0)!r})"

    present = set(source)
    for term in terms:
        present.update(term)
    for mark, pattern in (("*", r"\*\*|^\s*\*\s|\*\S[^*\n]*\*"), ("`", r"```"), ("#", r"^#{1,6} "), ("-", r"^\s*-{3,}\s*$")):
        if re.search(pattern, out, re.M) and mark not in present and not any(re.search(r"\b" + re.escape(name) + r"\b", source_low) for name in SPOKEN_MARKDOWN.get(mark, ())):
            if mark == "-" and re.search(r"-{3,}", source):
                continue
            return False, f"markdown: {mark!r} was not dictated"

    cue = bool(CUE.search(source))
    said = _Said([source] + terms)
    made = _Said([out])

    before_atoms = _atoms(before or "")
    if len(before_atoms) >= 2:
        for size in range(min(len(before_atoms), len(out_atoms), 60), 1, -1):
            tail = before_atoms[-size:]
            if out_atoms[:size] == tail and source_atoms[:size] != tail and sum(len(atom) for atom in tail) >= 6:
                return False, "before: repeats the text before the cursor"

    # a dictionary term in the output must be one the speaker said, or sound like something that was said
    folded_source_all = "".join(source_atoms)
    for term in terms:
        key = "".join(_atoms(term))
        if len(key) < 3 or key not in "".join(out_atoms) or key in folded_source_all:
            continue
        best = 0.0
        for size in (1, 2, 3):
            for index in range(len(source_atoms) - size + 1):
                window = "".join(source_atoms[index:index + size])
                if abs(len(window) - len(key)) <= max(4, len(key)):
                    best = max(best, difflib.SequenceMatcher(None, key, window).ratio())
        if best < 0.4:
            return False, f"dictionary: {term!r} was not said"

    # numbers
    source_runs = _digit_runs(source)
    for term in terms:
        source_runs.extend(_digit_runs(term))
    out_runs = _digit_runs(out)
    spoken_values = _numbers_said(source_atoms)
    joined = {"".join(source_runs[i:i + size]) for size in (2, 3) for i in range(len(source_runs) - size + 1)}
    pieces = set(source_runs)
    counters = _list_counters(out)
    spare = list(counters)
    zero_minutes = len(re.findall(r"\d:00\b", out))
    for run in out_runs:
        if run in pieces or run in joined or run in spoken_values or run.lstrip("0") in spoken_values:
            continue
        if run == "00" and zero_minutes:                    # "5 o'clock" written as 5:00
            zero_minutes -= 1
            continue
        if any(run in piece or piece.endswith(run) or piece.startswith(run) for piece in pieces if len(piece) > len(run) and len(run) >= 2):
            continue
        if run in spare:
            spare.remove(run)
            continue
        return False, f"number: {run} was never said"
    listed = _counted(source, source_atoms, out)
    if listed:
        return False, listed
    if not cue:
        out_set = set(out_runs) | {"".join(out_runs[i:i + size]) for size in (2, 3) for i in range(len(out_runs) - size + 1)}
        out_values = _numbers_said(out_atoms)
        for run in source_runs:
            if run in out_set or run in out_values or any(run in piece for piece in out_set):
                continue
            return False, f"number: {run} is gone"

    # content words that were never said
    added = []
    for atom in out_atoms:
        if atom in FUNCTION or atom.isdigit():
            continue
        if _NOSPACE.search(atom):
            fresh = [ch for ch in atom if ch not in said.chars]
            if fresh:
                added.extend(fresh)
            continue
        if len(atom) <= 2:                                  # articles and particles of any language; negations are checked below
            continue
        if not said.has(atom):
            added.append(atom)
    if added:
        cjk = [a for a in added if _NOSPACE.search(a)]
        if len(cjk) == len(added):
            total = sum(1 for atom in out_atoms for ch in atom if _NOSPACE.search(ch))
            if len(cjk) > max(1, total // 10):
                return False, "added: characters that were never said: " + "".join(cjk[:8])
        else:
            return False, "added: words that were never said: " + ", ".join(dict.fromkeys(added[:6]))

    if not cue and bool(NEGATION.search(source)) != bool(NEGATION.search(out)):
        return False, "negation: " + ("lost" if NEGATION.search(source) else "added")

    if source.rstrip().endswith(("?", "？")) and "?" not in out and "？" not in out:
        return False, "question: the question mark is gone"

    # what was said must still be there
    content = []
    for atom in dict.fromkeys(source_atoms):
        if atom in FUNCTION or atom in FILLERS or atom in SPOKEN_PUNCT or (cue and atom in CUE_WORDS):
            continue
        if len(atom) == 1 and not atom.isdigit() and not _NOSPACE.search(atom):
            continue
        content.append(atom)
    if content:
        kept = total = 0.0
        for atom in content:
            if _NOSPACE.search(atom):                       # scripts without spaces: character by character, fillers not counted
                chars = [ch for ch in atom if ch not in CJK_FILLERS]
                total += len(chars) / 2
                kept += sum(1 for ch in chars if ch in made.chars) / 2
                continue
            total += 1
            if atom.isdigit():
                kept += 1 if (atom in made.set or any(atom in other for other in made.set)) else (1 if cue else 0)
            elif made.has(atom) or any(made.has(part) for part in EXPAND.get(atom, "").split()):
                kept += 1
        # a dictionary term that replaces misheard words explains up to three missing words each
        source_folded, out_folded = _fold(source), _fold(out)
        swapped = sum(1 for term in terms if _fold(term) in out_folded and _fold(term) not in source_folded)
        kept = min(total, kept + 3 * swapped)
        share = kept / total if total else 1.0
        floor = 0.5 if cue else 0.8
        if total <= 4:
            floor = 0.34 if cue else 0.6
        if share < floor:
            return False, f"dropped: only {share:.0%} of the content words are left"

    if len(out_atoms) > 1.3 * len(source_atoms) + 3:
        return False, f"longer: {len(out_atoms)} words from {len(source_atoms)}"
    return True, ""
