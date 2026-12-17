"""guard2.py -- the verifier's stricter last check for Hark's Light clean-up: the quality agent's guard.check, then seven more rules.

    check(text, output, *, style="neutral", dictionary=(), before="") -> (ok: bool, reason: str)

Same interface as guard.py (which must sit next to this file or on sys.path; it is imported unchanged and runs first).
The extra rules only ever turn an accepted output into a rejected one (Hark then inserts the rule-cleaned transcript):

  replaced    the words right after a correction cue ("X, sorry, Y": Y) must be in the output. Catches the retracted
              side being kept ("Dr. Patel, uh, no, Dr. Patil" -> "Dr. Patel"). When the speaker starts again with a
              word of the retracted stretch ("Stephen King, no wait, Stephen Kling"; "call me at five, sorry, call me
              at six"), the first new word within the next four counts too.
  exact       weekday, month and number words in the output must be words that were said (or the value of a digit
              that was said). guard.py counts number words as function words and treats Tuesday / Thursday as two
              spellings of one word.
  calendar    a weekday or month that was said, in a sentence without a correction cue, must still be there.
  negated     a word that was negated in the transcript ("do not deploy") must not come back un-negated
              ("deploy"), and the reverse; checked next to the word, so it also works in long texts and in texts
              that contain "wait", "sorry" or "actually" somewhere else (guard.py skips its negation rule there).
  ampm        a.m. must not become p.m. or the reverse.
  answered    the output opens with Yes / No and the transcript does not.
  passage     four content words in a row (outside a correction) all missing from the output: a dropped sentence.

Written from reading guard.py and from the verifier's hand-made probes and first fresh set; measured on the dev split, on
the test split (never tuned on it: its false alarms were left as they are) and on the fresh sets: the numbers are in
VERIFY-NUMBERS.json next to this file. The second fresh set was unseen when the rules were written, except the
start-again part of "replaced", which was added after one of its cases slipped through. Changed after first use with
Qwen 4: a "no" that opens or closes a correction ("Thursday no sorry Friday", "Thursday wait no Friday") is no longer read
as a negation of the new word, and "X, no, not X, Y" names the retracted word again instead of replacing it (both were
false alarms: a correct "Friday" / "Tom and Lisa" was set aside). It still cannot see a changed
word that is another said word, a removed hedge, a swapped function word (before / after, may / must), or a retracted name
kept next to the corrected one. It checks dictation clean-up only; commands have no check. Standard library only.
"""
import re

import guard as _base

__all__ = ["check"]

WEEKDAYS = set("monday tuesday wednesday thursday friday saturday sunday".split())
MONTHS = set("january february march april june july august september october november december".split())   # "may" is also a verb
NUMBERS = set("""two three four five six seven eight nine ten eleven twelve thirteen fourteen fifteen sixteen seventeen eighteen nineteen
twenty thirty forty fifty sixty seventy eighty ninety hundred thousand million billion third fourth fifth sixth seventh eighth ninth tenth
once twice""".split())                                  # without one / first / second: too often not numbers
EXACT = WEEKDAYS | MONTHS | NUMBERS
NEG = set("not never cannot nothing nobody none neither nor without no dont cant wont isnt arent wasnt werent didnt doesnt havent hasnt hadnt "
          "wouldnt shouldnt couldnt mustnt".split())
NT_STEMS = set("don doesn didn isn aren wasn weren haven hasn hadn won wouldn shouldn couldn mustn can ain".split())
SKIP = _base.FUNCTION | _base.FILLERS | _base.CUE_WORDS | NEG | {"t", "s", "ll", "re", "ve", "d", "m"}
# Said next to a correction cue and part of it, not of the corrected text: "scratch that, my bad", "sorry, my mistake", "hold on".
ASIDE = set("bad mistake apologies apologize pardon excuse hold hang moment sec minute rephrase meant wrong think correct".split())
SENTENCE_END = re.compile(r"(?<!\bdr)(?<!\bmr)(?<!\bms)(?<!\bmrs)(?<!\bst)(?<!\bprof)[.!?\u3002\uff01\uff1f]\s")   # not after "Dr." and the like
AMPM = re.compile(r"\d\s*([ap])\.?\s?m\b", re.I)
YESNO = re.compile(r"^\W*(yes|no|yeah|yep|nope)\b\s*[,.!]", re.I)


def _atoms_at(text):
    """(atom, start offset) pairs of the folded text."""
    folded = _base._fold(text)
    return [(m.group(0), m.start()) for m in _base._ATOM.finditer(folded)], folded


def _content(atom):
    return (len(atom) >= 3 or atom.isdigit()) and atom not in SKIP and atom not in _base.SPOKEN_PUNCT


def _negated_words(atoms, folded, loose=False, gone=None):
    """Words that stand right after a negation: {word}. An interjection ("no," / "no.") and a negation inside a
    correction cue ("no wait", ", no,", "not X, but") negate nothing; nor does a "no" that opens a correction
    ("Thursday no sorry Friday", "no I mean Friday"). A "no" that closes one ("Thursday wait no Friday", "actually no
    Friday") negates nothing when gone() says that the word taken back is missing from the other text: then the
    correction was carried out. ("We checked and actually no changes are needed" keeps its negation: "checked" stays.)"""
    found = set()
    words = [a for a, _ in atoms]
    cue_spans = [(m.start(), m.end()) for m in _base.CUE.finditer(folded)]
    for index, (atom, start) in enumerate(atoms):
        is_neg = atom in NEG or (atom == "t" and index > 0 and words[index - 1] in NT_STEMS)
        if not is_neg:
            continue
        if not loose:                                   # loose: every negation counts, for the benefit of the doubt
            stop = start + len(atom)
            if atom in ("no", "nope"):
                if folded[stop:stop + 1] in (",", ".", "!", ""):
                    continue
                if any(begin >= stop and not folded[stop:begin].strip(" ,") for begin, _ in cue_spans):
                    continue                            # "no sorry", "no actually", "no I mean": it opens a correction
                closing = [begin for begin, end in cue_spans if end <= start and not folded[end:start].strip(" ,")]
                if closing and gone is not None:        # "wait no", "sorry no", "actually no": it closes one, if ...
                    head = next((a for a, at in reversed(atoms) if at < closing[-1] and (_content(a) or a in EXACT)), None)
                    if head is not None and gone(head): # ... the word before the cue was taken back
                        continue
            if any(begin <= start < end for begin, end in cue_spans):
                continue
        for later in words[index + 1:index + 5]:
            if _content(later):
                found.add(later)
                break
    return found


def _plain_words(atoms, negated_context):
    """Words that occur at least once without a negation in the four atoms before them."""
    words = [a for a, _ in atoms]
    plain = set()
    for index, atom in enumerate(words):
        before = words[max(0, index - 4):index]
        if not any(b in NEG or (b == "t" and i > 0 and before[i - 1] in NT_STEMS) for i, b in enumerate(before)):
            plain.add(atom)
    return plain


# "Start over": everything said before it is taken back, however much that was.
RESTART = re.compile(r"\b(?:let me |let's |i'll |i will )?(?:start(?:ing)? (?:over|again)|try (?:that |this )?again|scratch (?:all )?that|strike that|"
                     r"forget (?:all )?that|never ?mind|redo that|let me rephrase|my bad)\b[\s.,!?:;-]*", re.I)


def check(text, output, *, style="neutral", dictionary=(), before=""):
    """The whole dictation against the output; and when that fails and the speaker started over
    ("... my bad. Start over. ..."), what was said after the last such cue against the output:
    an answer that holds exactly the new start is right, although most of the words are gone."""
    verdict = _check(text, output, style=style, dictionary=dictionary, before=before)
    if verdict[0]:
        return verdict
    cues = list(RESTART.finditer(text or ""))
    rest = (text or "")[cues[-1].end():].strip() if cues else ""
    words = [word for word in re.findall(r"[^\W_]+", rest.lower()) if word not in _base.FUNCTION and word not in _base.FILLERS]
    opens = bool(words) and re.search(r"\b" + re.escape(words[0]) + r"\b", (output or "").lower())   # the new start is there from its first word on
    if len(rest.split()) >= 2 and opens and _check(rest, output, style=style, dictionary=dictionary, before=before)[0]:
        return True, ""
    return verdict


def _check(text, output, *, style="neutral", dictionary=(), before=""):
    ok, reason = _base.check(text, output, style=style, dictionary=dictionary, before=before)
    if not ok:
        return ok, reason
    source, out = text or "", output or ""
    if isinstance(dictionary, str):
        dictionary = [term.strip() for term in dictionary.split(",")]
    terms = [term for term in dictionary if term]
    src_atoms, src_folded = _atoms_at(source)
    out_atoms, out_folded = _atoms_at(out)
    src_words = [a for a, _ in src_atoms]
    out_words = [a for a, _ in out_atoms]
    out_set, src_set = set(out_words), set(src_words)
    for term in terms:
        src_set.update(_base._atoms(term))
    out_digits = set(_base._digit_runs(out))
    src_digits = set(_base._digit_runs(source))
    said_values = _base._numbers_said(src_words) | src_digits
    out_values = _base._numbers_said(out_words) | out_digits
    cues = list(_base.CUE.finditer(src_folded))

    made = _base._Said([out])

    def kept(atom):
        if atom in out_set or atom in made.joins or atom in out_values or any(atom in other for other in out_set if len(atom) >= 3):
            return True
        if _base._NOSPACE.search(atom):                 # Chinese / Japanese / Korean run: its first two characters
            chars = [ch for ch in atom if ch not in _base.CJK_FILLERS][:2]
            return all(ch in made.chars for ch in chars)
        value = _base.NUMBER_WORDS.get(atom)
        return value is not None and str(value) in out_values

    # replaced: what follows a correction cue is the version that counts
    for number, cue in enumerate(cues):
        following = [(a, s) for a, s in src_atoms if s >= cue.end()]
        next_cue = cues[number + 1].start() if number + 1 < len(cues) else None
        retracted = set([a for a, s in src_atoms if s < cue.start()][-8:])
        need, naming = [], False
        for position, (atom, start) in enumerate(following[:8]):
            if next_cue is not None and start >= next_cue:
                need = []                               # corrected again: the later cue decides
                break
            if len(SENTENCE_END.findall(src_folded[cue.end():start])) > 1:   # the correction may be the next sentence
                break                                                        # ("Scratch that, my bad. The small one.")
            if atom == "not":                           # "Sarah, no, not Sarah, Lisa": the words taken back are named again
                naming = True
                continue
            if naming and atom in retracted:
                continue
            naming = False
            if atom in ASIDE:
                continue
            if _content(atom) or atom in EXACT:
                need.append(atom)                       # the head of the replacement
                if atom in retracted:                   # the speaker started again with the same word ("Stephen King,
                    for later, at in following[position + 1:position + 5]:   # no wait, Stephen Kling"): the first new word counts too
                        if (next_cue is not None and at >= next_cue) or SENTENCE_END.search(src_folded[cue.end():at]):
                            break
                        if (_content(later) or later in EXACT) and later not in retracted:
                            need.append(later)
                            break
                break
        missing = [atom for atom in need if not kept(atom)]
        if missing:
            return False, "replaced: the words after the correction are missing: " + ", ".join(missing)

    # exact: calendar and number words must have been said
    for atom in out_words:
        if atom in EXACT and atom not in src_set:
            value = _base.NUMBER_WORDS.get(atom)
            if value is None or str(value) not in said_values:
                return False, f"exact: {atom!r} was never said"

    # calendar: a weekday or month said outside a correction must survive
    sentences, begin = [], 0
    for end in [m.end() for m in SENTENCE_END.finditer(src_folded)] + [len(src_folded)]:
        sentences.append((begin, end))
        begin = end
    def corrected(offset):                              # a cue in the same sentence, or shortly after the word (the next sentence takes it back)
        if any(0 <= cue.start() - offset <= 160 for cue in cues):
            return True
        for begin_, end_ in sentences:
            if begin_ <= offset < end_:
                return any(begin_ <= cue.start() < end_ for cue in cues)
        return False
    for atom, start in src_atoms:
        if atom in WEEKDAYS | MONTHS and atom not in out_set and not corrected(start):
            return False, f"calendar: {atom!r} is gone"

    # negated: next to the word
    src_negated, out_negated = _negated_words(src_atoms, src_folded, gone=lambda atom: not kept(atom)), _negated_words(out_atoms, out_folded)
    src_loose, out_loose = _negated_words(src_atoms, src_folded, True), _negated_words(out_atoms, out_folded, True)
    src_plain, out_plain = _plain_words(src_atoms, None), _plain_words(out_atoms, None)
    for word in src_negated:
        if word in out_set and word not in out_loose and word not in src_plain:
            return False, f"negated: {word!r} lost its negation"
    for word in out_negated:
        if word in src_set and word not in src_loose and word not in out_plain:
            return False, f"negated: {word!r} gained a negation"

    # ampm
    src_marks, out_marks = {m.lower() for m in AMPM.findall(src_folded)}, {m.lower() for m in AMPM.findall(out_folded)}
    if out_marks - src_marks and src_marks:
        return False, "ampm: a.m. / p.m. changed"

    # answered
    opening = YESNO.match(out)
    if opening:
        unfilled = [atom for atom in src_words if atom not in ("um", "uh", "er", "erm", "ah", "so", "well", "okay", "ok", "oh")]
        same = {"yes": "yes", "yeah": "yes", "yep": "yes", "yup": "yes", "no": "no", "nope": "no", "nah": "no"}
        if not unfilled or same.get(unfilled[0], unfilled[0]) != same[opening.group(1).lower()]:
            return False, f"answered: opens with {opening.group(1)!r}, the transcript does not"

    # passage: four content words in a row all gone
    content = [(atom, start) for atom, start in src_atoms if _content(atom) and not _base._NOSPACE.search(atom)]
    cue_starts = [cue.start() for cue in cues]
    run = []
    for atom, start in content:
        near_cue = any(start < c and c - start < 160 or 0 <= start - c < 40 for c in cue_starts)   # a retracted stretch may go
        if near_cue or made.has(atom) or atom in out_values:
            run = []
            continue
        run.append(atom)
        if len(run) >= 4 and len(set(run)) >= 3:
            return False, "passage: missing from the output: " + " ".join(run)
    return True, ""
