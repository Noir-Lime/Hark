"""The language-model step of Hark: clean-up of a dictation, and spoken commands.

    polisher = Polisher("models/cleanup")               # on the thread that will use it
    polisher.clean("um so the the meeting is at three", style="casual")
    polisher.command("make this shorter", "the selected text")

The model is whichever the folder holds. A Qwen 4 pack (Qwen4-35B-A3B in MTPLX's format) is served by a local
MTPLX server that qwen4.py keeps running: about 25 GB of memory, a 25-word dictation in about 0.4 s. Anything
else is taken for Nanbeige4.3-3B with its authors' 4-bit weights, run in this process by cleanlm.py through MLX:
about 5 GB, slower, and weaker at commands. A single word, and a short sentence that is already written the way
it is typed (see plain), are not sent to either: the answer is known without the wait.

What comes out goes through guard.py and guard2.py before Hark sees it: an answer that is not the dictation
itself — a reply, a remark, words that were never said, a "not" that went missing, the wrong side of a
correction — is set aside and the caller keeps its own text.

Qwen 4 is Powered by MTPLX (https://github.com/youssofal/mtplx).
"""
import difflib
import json
import re
import threading
import time
from pathlib import Path

HERE = Path(__file__).resolve().parent
PROMPTS = HERE / "prompts"
WORD = re.compile(r"[^\W_]+")
PACKED = re.compile("[\u2e80-\u9fff\uac00-\ud7af\uf900-\ufaff\u0e00-\u0e7f\u3040-\u30ff\uff66-\uff9f]")   # scripts written without spaces
THINK = re.compile(r"<think>.*?</think>\s*", re.DOTALL)


def spec(name):
    data = json.loads((PROMPTS / f"{name}.json").read_text())
    if str(data.get("system", "")).startswith("@"):
        data["system"] = (PROMPTS / data["system"][1:]).read_text()
    return data


def length(text):
    """How long a dictation is, in words. Chinese, Japanese, Korean and Thai put no spaces between words, so
    there a whole sentence would count as one: two of their characters count as a word."""
    return len(text.split()) + len(PACKED.findall(text)) // 2


def close(term, said):
    """Does this dictionary term look like one of these lower-case words?"""
    return any(piece.lower() in said or any(piece[:1].lower() == word[:1] and abs(len(piece) - len(word)) <= 2
                                              and piece[:3].lower() == word[:3] for word in said)
               for piece in WORD.findall(term))


def relevant(dictionary, text, most=40):
    """The dictionary terms this text could be about: all of a list of ordinary size (a misheard term rarely
    looks like its spelling, so guessing which ones matter loses the very terms that do), else the ones that
    resemble something in it."""
    terms = [term for term in dictionary if term and term.strip()]
    if len(terms) <= most:
        return terms
    said = {word.lower() for word in WORD.findall(text)}
    return [term for term in terms if close(term, said)][:most]


# A short sentence that the speech engine already wrote the way it is typed needs no model: plain words, a capital
# at the start, one mark at the end. "Thanks, that works for me." is one; "file.txt", "3 pm", "a-b" and "GitHub" are not.
ONE = r"(?:[A-Z]?[a-z]+|[A-Z]+)(?:['’][a-z]+)?"
SENTENCE = re.compile(rf"(?=[A-Z]){ONE}(?:,? {ONE})*[.?!]")
# Words that may be work for the model, and so keep it: a hesitation or filler, a correction, punctuation or layout
# that was spoken, items counted off, a shell command. ("like" and "at" are innocent most of the time; telling when
# takes the model.)
CUES = frozenset("""um umm uh uhh uhm er err erm hmm hm mm mhm ah eh huh like well basically literally kinda sorta
    no nope wait sorry actually rather scratch instead oops correction meant strike pardon rephrase delete erase undo nevermind
    comma period colon semicolon dash hyphen slash backslash underscore quote quotes unquote bracket brackets
    parenthesis parentheses paren parens exclamation ellipsis asterisk backtick hash hashtag ampersand newline paragraph
    bullet caps at dot
    first second third firstly secondly thirdly number
    git npm npx pnpm yarn bun deno node pip uv cargo sudo brew docker kubectl python bash zsh curl ssh grep cd ls mkdir chmod""".split())
CUE_PHRASES = ("you know", "i mean", "sort of", "kind of", "my bad", "make that", "never mind", "hold on", "should say",
               "start over", "full stop", "question mark", "new line", "next line", "line break")
DRAWN = re.compile(r"u+[hm]+|h+m+|m{2,}|e+r+m+|a+h+|e+h+")       # a hesitation however long it was drawn out: "ummm", "hmmm"
COUNTED = frozenset("one two three four five".split())             # one of them is a number; two may be a list being counted off
MAIL = frozenset("hi hello hey dear regards sincerely cheers".split())   # in an e-mail the model sets a greeting on a line of its own
ABBREVIATIONS = frozenset("etc inc ltd co jr sr vs st ave mr mrs ms dr prof".split())   # their full stop is theirs
ALIKE = str.maketrans("bvfcqgjzd", "pppkkkkst")


def sound(word):
    """Roughly how a word sounds: its consonants, the ones that are easily heard for each other written alike,
    after "a" when it begins with a vowel ("Shivon" and "Siobhan" are both "spn")."""
    word = word.lower().replace("ph", "f").replace("x", "ks").translate(ALIKE)
    return ("a" if word[:1] in tuple("aeiou") else "") + re.sub(r"(.)\1+", r"\1", re.sub("[^a-z]|[aeiouyhw]", "", word))


def slip(one, other):
    """Are these two words of four letters or more one letter apart: one changed, missing or added ("hawk", "Hark")?"""
    if len(one) > len(other):
        one, other = other, one
    if len(one) < 4 or len(other) - len(one) > 1:
        return False
    at = next((index for index, (mine, theirs) in enumerate(zip(one, other)) if mine != theirs), len(one))
    return one[at + (len(one) == len(other)):] == other[at + 1:]


def resembles(dictionary, said):
    """Could one of these words be a dictionary term, spelled right or misheard? By its letters, as in relevant()
    or one letter apart, or by its sound, alone or run together with the next word ("post gress", "cube control").
    Sounds of fewer than three consonants say too little: such a term is found by its letters only."""
    heard = {sound(word) for word in [*said, *map("".join, zip(said, said[1:]))]}
    heard = {theirs for theirs in heard if len(theirs) > 2}
    def alike(mine):
        return len(mine) > 2 and any(mine == theirs or min(len(mine), len(theirs)) > 3 and (mine in theirs or theirs in mine)
                                     or mine[0] == theirs[0] and difflib.SequenceMatcher(None, mine, theirs).ratio() >= 0.8
                                     for theirs in heard)
    return any(close(term, set(said)) or any(slip(piece.lower(), word) for piece in WORD.findall(term) for word in said)
               or any(alike(sound(piece)) for piece in (*WORD.findall(term), "".join(WORD.findall(term))))
               for term in dictionary if term and term.strip())


def plain(text, style="neutral", dictionary=(), most=8):
    """What the model would make of a short plain sentence, without asking it: the sentence itself, in a chat
    without its full stop. None when it is not that plain; then the model is asked, as before."""
    if not SENTENCE.fullmatch(text) or text.count(" ") >= most:
        return None                                     # not written like one plain sentence, or a long one
    said = [word.strip(",.?!").lower() for word in text.split()]
    spoken = " " + " ".join(said) + " "
    if (CUES.intersection(said) or any(map(DRAWN.fullmatch, said)) or any(f" {phrase} " in spoken for phrase in CUE_PHRASES)
            or sum(word in COUNTED for word in said) > 1
            or any(said[at:at + size] == said[at + size:at + 2 * size] for size in (1, 2, 3) for at in range(len(said) - 2 * size + 1))):
        return None                                     # a cue, or words said twice in a row
    if resembles(dictionary, said):
        return None                                     # a name or term of the user's may be in it, misheard
    if style == "casual":                               # "a single short sentence gets no full stop at the end"
        if text[-1] != ".":
            return text
        return text[:-1] if len(said[-1]) > 1 and said[-1] not in ABBREVIATIONS else None
    if style == "formal":
        return None if "," in text or MAIL.intersection(said) else text
    return text if style == "neutral" else None         # in a code editor a sentence may be a command


class Polisher:
    SHORTEST = 2        # words: a single word has nothing for a model to improve, and should not wait for one
    PLAIN = 8           # words: up to here a plain sentence (see plain) is not sent to the model either; 0: every one is sent
    LONGEST = 120       # words: beyond this a dictation is left as the rules tidy it (the model would take too long)
    PATIENCE = 4.0      # seconds: the longest anyone waits for the model, whatever the length
    log_words = False   # True (hark.py sets it, from log_transcripts): the log may hold words that were said

    def __init__(self, model, *, log=print):
        import guard2
        self.log, self.guard = log, guard2
        self.thread = threading.get_ident()
        self.last = {}                                  # what the latest call did, for the log and the tests
        self.told = 0.0                                 # when the log last said that the model is still loading
        start = time.monotonic()
        if (Path(model) / "mtplx_runtime.json").is_file():       # a Qwen 4 pack: the model lives in MTPLX's server
            import qwen4
            self.engine = qwen4.Engine(model, log=log)  # returns at once; the model takes a minute and a half to load
            self.LONGEST = 400                          # at some 200 tokens a second a long dictation is worth the wait
            names = ("qwen4_clean", "qwen4_command")
        else:
            import cleanlm
            self.engine = cleanlm.Engine(model, module=HERE / "nanbeige.py", log=log)
            names = ("spec_clean", "spec_command")
            log(f"clean-up model loaded in {time.monotonic() - start:.1f} s")
        for job, name, fallback in zip(("clean", "command"), names, ("spec_clean", "spec_command")):
            self.engine.add_spec(job, spec(name if (PROMPTS / f"{name}.json").is_file() else fallback))

    @property
    def label(self):
        return getattr(self.engine, "label", "Nanbeige4.3-3B, 4-bit")

    def wait(self, seconds):
        """True once the model can answer (Qwen 4 loads in its own process, after this object exists)."""
        return self.engine.wait(seconds) if hasattr(self.engine, "wait") else True

    def close(self):
        self.engine.close()

    def kind(self, why):
        """A reason, as the log may hold it. The guard's reasons name words and numbers that were said ("number:
        4829 is gone"), and a server's error may quote what it was sent: unless the log may hold what was said
        (log_words), only the kind of reason goes there, which is what stands before its first colon. (The text
        of an error that command raises goes to the log as well: hark.py writes it there.)"""
        return str(why) if self.log_words else str(why).split(":")[0]

    def clean(self, text, *, style="neutral", app="", before="", dictionary=()):
        """The dictation as the speaker meant to type it — or the text as given, when the model has nothing
        to add, takes too long, or returns something that is not the dictation."""
        words, dictionary = length(text), tuple(dictionary)
        self.last = {"job": "clean", "words": words, "used": False}
        if words < self.SHORTEST or words > self.LONGEST:
            self.last["skipped"] = "short" if words < self.SHORTEST else "long"
            return text                                 # too short to improve; too long to be worth the wait (for now)
        terms = relevant(dictionary, text)
        request = {"text": text, "style": style if style in ("casual", "formal", "code") else "neutral", "app": app,
                   "dictionary": ", ".join(terms)}
        try:
            ready = plain(text, request["style"], dictionary, self.PLAIN)   # the whole dictionary: terms may be only a part of it
        except Exception as problem:                    # a slip in the rule costs its shortcut, not the model's work
            ready = None
            self.log(f"clean-up: could not tell whether this is a plain sentence ({problem if self.log_words else type(problem).__name__}); the model is asked")
        if ready is not None and (ready == text or self.guard.check(text, ready, style=style, dictionary=terms, before=before)[0]):
            self.last["skipped"] = "plain"              # what the model would answer is known: nobody waits for it
            return ready
        start = time.monotonic()
        result = self.engine.run("clean", request, deadline=min(0.8 + 0.035 * words, self.PATIENCE))
        took = round((time.monotonic() - start) * 1000)
        self.last.update(ms=took, finish=result["finish"], calls=result.get("model_calls"))
        if result["finish"] == "loading":
            if time.monotonic() - self.told > 60:
                self.told = time.monotonic()
                self.log(f"clean-up model: {result.get('why') or 'still loading'}; until it is up, text stays as tidied by rule")
            return text
        if result["finish"] != "stop":
            self.log(f"clean-up model: no answer in time ({took} ms for {words} words, {result['finish']}"
                     + (f": {self.kind(result['why'])}" if result.get("why") else "") + "): the text stays as tidied by rule")
            return text
        output = result["output"]
        ok, why = self.guard.check(text, output, style=style, dictionary=terms, before=before)
        if not ok:
            self.last["set_aside"] = why                # the whole reason, for the tests; the log gets its kind (see kind)
            self.log(f"clean-up model: answer set aside ({self.kind(why)}); the text stays as tidied by rule [{took} ms]")
            return text
        self.last["used"] = True
        return output

    def command(self, instruction, selection, *, app=""):
        """The selection with the spoken instruction carried out; with no selection, the request answered."""
        self.last = {"job": "command", "words": len(selection.split()), "used": False}
        start = time.monotonic()
        result = self.engine.run("command", {"text": instruction, "selection": selection, "app": app}, lookup=bool(selection),
                                 deadline=10 + len(selection) / 30, max_tokens=300 + 2 * len(selection.split()))
        self.last.update(ms=round((time.monotonic() - start) * 1000), finish=result["finish"])
        if result["finish"] == "loading":
            raise RuntimeError(f"the clean-up model is not up yet ({result.get('why') or 'loading'})")
        if result["finish"] not in ("stop", "length"):
            raise RuntimeError(f"the model did not finish in time ({self.last['ms']} ms)" if result["finish"] == "deadline" else
                               f"the model gave no answer ({result['finish']}" + (f": {self.kind(result['why'])})" if result.get("why") else ")"))
        output = THINK.sub("", result["output"]).strip()
        self.last["used"] = bool(output)
        return output

    def warm(self):
        self.engine.warm()
