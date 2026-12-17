"""The language-model step of Hark: clean-up of a dictation, and spoken commands.

    polisher = Polisher("models/cleanup")               # on the thread that will use it
    polisher.clean("um so the the meeting is at three", style="casual")
    polisher.command("make this shorter", "the selected text")

The model is whichever the folder holds. A Qwen 4 pack (Qwen4-35B-A3B in MTPLX's format) is served by a local
MTPLX server that qwen4.py keeps running: about 25 GB of memory, a 25-word dictation in about 0.4 s. Anything
else is taken for Nanbeige4.3-3B with its authors' 4-bit weights, run in this process by cleanlm.py through MLX:
about 5 GB, slower, and weaker at commands.

What comes out goes through guard.py and guard2.py before Hark sees it: an answer that is not the dictation
itself — a reply, a remark, words that were never said, a "not" that went missing, the wrong side of a
correction — is set aside and the caller keeps its own text.

Qwen 4 is Powered by MTPLX (https://github.com/youssofal/mtplx).
"""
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


def relevant(dictionary, text, most=40):
    """The dictionary terms this text could be about: all of a list of ordinary size (a misheard term rarely
    looks like its spelling, so guessing which ones matter loses the very terms that do), else the ones that
    resemble something in it."""
    terms = [term for term in dictionary if term and term.strip()]
    if len(terms) <= most:
        return terms
    said = {word.lower() for word in WORD.findall(text)}
    def close(term):
        return any(piece.lower() in said or any(piece[:1].lower() == word[:1] and abs(len(piece) - len(word)) <= 2
                                                  and piece[:3].lower() == word[:3] for word in said)
                   for piece in WORD.findall(term))
    return [term for term in terms if close(term)][:most]


class Polisher:
    SHORTEST = 2        # words: a single word has nothing for a model to improve, and should not wait for one
    LONGEST = 120       # words: beyond this a dictation is left as the rules tidy it (the model would take too long)
    PATIENCE = 4.0      # seconds: the longest anyone waits for the model, whatever the length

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

    def clean(self, text, *, style="neutral", app="", before="", dictionary=()):
        """The dictation as the speaker meant to type it — or the text as given, when the model has nothing
        to add, takes too long, or returns something that is not the dictation."""
        words = length(text)
        self.last = {"job": "clean", "words": words, "used": False}
        if words < self.SHORTEST or words > self.LONGEST:
            return text                                 # too short to improve; too long to be worth the wait (for now)
        terms = relevant(dictionary, text)
        request = {"text": text, "style": style if style in ("casual", "formal", "code") else "neutral", "app": app,
                   "dictionary": ", ".join(terms)}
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
                     + (f": {result['why']}" if result.get("why") else "") + "): the text stays as tidied by rule")
            return text
        output = result["output"]
        ok, why = self.guard.check(text, output, style=style, dictionary=terms, before=before)
        if not ok:
            self.last["set_aside"] = why
            self.log(f"clean-up model: answer set aside ({why}); the text stays as tidied by rule [{took} ms]")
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
                               f"the model gave no answer ({result['finish']}" + (f": {result['why']})" if result.get("why") else ")"))
        output = THINK.sub("", result["output"]).strip()
        self.last["used"] = bool(output)
        return output

    def warm(self):
        self.engine.warm()
