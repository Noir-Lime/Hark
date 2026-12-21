"""Drives Hark's real state machine and real whisper with simulated key events and a fake microphone.

    HARK_HOME=/path/to/hark  .venv/bin/python test_hark.py

Nothing here opens the microphone, touches the clipboard, posts keystrokes, mutes the speakers or
reads the real config: those are all replaced, and state goes to a temporary folder. The language
model is replaced by a rule-based stand-in unless HARK_TEST_REAL_MODEL=1.
"""
import contextlib, io, json, os, re, struct, subprocess, sys, tempfile, threading, time, tomllib
from array import array
from pathlib import Path
from types import SimpleNamespace

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import hark
from AppKit import NSApplication, NSEvent, NSMenu, NSPasteboard, NSPasteboardTypeString, NSStatusBar
from Foundation import NSDate, NSRunLoop, NSURL

AUDIO = Path(os.environ.get("HARK_TEST_AUDIO", HERE / "test_audio"))
SCRATCH = Path(tempfile.mkdtemp(prefix="hark-test-"))
hark.STATE = SCRATCH / "state"; hark.STATE.mkdir()
hark.CONFIG = SCRATCH / "config.toml"
hark.DICTIONARY = SCRATCH / "dictionary.txt"


def spin(seconds):
    NSRunLoop.currentRunLoop().runUntilDate_(NSDate.dateWithTimeIntervalSinceNow_(seconds))


def wav_bytes(name):
    with tempfile.TemporaryDirectory() as folder:
        out = Path(folder) / "a.wav"
        subprocess.run(["/usr/bin/afconvert", "-f", "WAVE", "-d", "LEF32@16000", "-c", "1", str(AUDIO / name), str(out)], check=True)
        return hark.read_wav(out)


class FakeRecorder:
    """`outcomes` scripts the next starts: (seconds until the microphone reports, error or None).
    `loudness` is what the level meter reads (dBFS); `tails` are the tails each stop was asked for."""
    def __init__(self): self.pcm, self.active, self.starts, self.stops, self.outcomes, self.stopped, self.loudness, self.tails = b"", False, 0, 0, [], 0.0, -30.0, []
    def start(self, done):
        delay, problem = self.outcomes.pop(0) if self.outcomes else (0, None)
        self.active = problem is None; self.starts += 1
        if delay: hark.timer(delay, lambda: done(problem))
        else: hark.on_main(done, problem)
    def stop(self, tail, done):
        pcm = self.pcm if self.active else None
        self.active = False; self.stops += 1; self.stopped = time.monotonic(); self.tails.append(tail)
        hark.on_main(done, pcm)
    def level(self): return self.loudness


class FakeSpeakers:
    def __init__(self): self.muted, self.mutes, self.restores = False, 0, 0
    def mute(self): self.muted = True; self.mutes += 1
    def restore(self): self.muted = False; self.restores += 1


class StandIn:
    """Rule-based stand-in for the language model: records how it was called."""
    label = "stand-in"
    def __init__(self): self.calls = []
    def clean(self, text, *, style="neutral", app="", before="", dictionary=()):
        self.calls.append(SimpleNamespace(kind="clean", text=text, style=style, app=app, before=before, dictionary=tuple(dictionary)))
        return text.replace("Okay, so the", "The")
    def command(self, instruction, selection, *, app=""):
        self.calls.append(SimpleNamespace(kind="command", instruction=instruction, selection=selection, app=app))
        return selection.upper() if selection else f"[answer to: {instruction}]"


failures = []
def check(name, condition, detail=""):
    print(("PASS " if condition else "FAIL ") + name + (f" — {detail}" if detail else ""))
    if not condition: failures.append(name)


# ------------------------------------------------------------------ pure helpers
f32 = wav_bytes("short.wav")
check("read_wav float32 length", abs(len(f32) / 4 / 16000 - 3.59) < 0.05, f"{len(f32) / 4 / 16000:.2f} s")
check("loudest: speech vs silence", 0.02 < hark.loudest(f32) < 1.0 and hark.loudest(bytes(4 * 16000)) == 0.0)
check("clean joins an abbreviation that was spelled apart, but not “I” or “a” next to a letter",
      hark.clean("The K G H M deal was on T V. I B M too, but am I A fan? Plan B I guess, J. K. Rowling and the U S.", 0.5)
      == "The KGHM deal was on TV. IBM too, but am I A fan? Plan B I guess, J. K. Rowling and the US." and hark.clean("I I I think so.", 0.5) == "I I I think so.", hark.clean("The K G H M deal was on T V. I B M too, but am I A fan? Plan B I guess, J. K. Rowling and the U S.", 0.5))
check("clean strips annotations", hark.clean(" [BLANK_AUDIO]  Hello   there. (silence) ", 0.1) == "Hello there.")
check("clean drops quiet phantom only", hark.clean("Thank you.", 0.004) == "" and hark.clean("Thank you.", 0.1) == "Thank you.")
check("clean: a softly spoken “Thank you.” is kept, one at the level of room noise is not", hark.clean("Thank you.", 0.012) == "Thank you." and hark.clean("Bye.", 0.012) == "Bye." and hark.clean("Thank you.", 0.008) == "")
check("expand: whole words, any case", hark.expand("I use cloud code and Cloudcode.", {"cloud code": "Claude Code"}) == "I use Claude Code and Cloudcode.")
check("expand: punctuation between cue words", hark.expand("Add my, email signature here.", {"my email signature": "— Sam"}) == "Add — Sam here.")
check("expand: backslashes in the replacement are literal", hark.expand("path here", {"path": r"C:\new\table"}) == r"C:\new\table here")
check("squash", hark.squash("  My E-mail, Signature! ") == "my e mail signature")

def at(before="", after="", known=True, app="Notes", bundle="com.apple.Notes"):
    return SimpleNamespace(app=app, bundle=bundle, pid=1, role="AXTextArea", before=before, after=after, selection="", known=known)
check("fit: unknown surroundings → trailing space", hark.fit("Hello.", None, True) == "Hello. " and hark.fit("Hello.", at(known=False), True) == "Hello. " and hark.fit("Hello.", None, False) == "Hello.")
check("fit: empty field", hark.fit("Hello.", at(), True) == "Hello. " and hark.fit("Hello.", at(), False) == "Hello.")
check("fit: after a sentence → leading space", hark.fit("Next one.", at("First one."), False) == " Next one.")
check("fit: after a space or newline → no leading space", hark.fit("Next.", at("First. "), False) == "Next." and hark.fit("Next.", at("First.\n"), False) == "Next.")
check("fit: after an opening bracket or quote → no leading space", hark.fit("yes", at("He said (“"), False) == "yes")
check("fit: mid-sentence → lower-case a function word", hark.fit("And then we left.", at("We ate"), False) == " and then we left.")
check("fit: mid-sentence keeps names and I", hark.fit("John agreed.", at("I think"), False) == " John agreed." and hark.fit("I agreed.", at("and then"), False) == " I agreed.")
check("fit: after a full stop keeps the capital", hark.fit("The end.", at("Done."), False) == " The end.")
check("fit: before a word → trailing space; before punctuation → none", hark.fit("big", at("a ", "dog"), False) == "big " and hark.fit("big", at("a ", "."), True) == "big")
check("fit: the sentence goes on after the cursor → no full stop of our own", hark.fit("We agreed.", at("Then ", " and left."), True) == "we agreed" or hark.fit("We agreed.", at("Then ", " and left."), True) == "We agreed",
      repr(hark.fit("We agreed.", at("Then ", " and left."), True)))
check("fit: a new sentence after the cursor keeps the full stop", hark.fit("It works.", at("Good. ", " Next step"), False) == "It works.")
check("fit: Chinese and Japanese get no added spaces", hark.fit("天气", at("今天", "很好"), True) == "天气" and hark.fit("你好。", None, True) == "你好。" and hark.fit("hello", at("今天"), False) == "hello")
check("expand: the longest cue wins", hark.expand("open cloud code now", {"cloud": "Claude", "cloud code": "Claude Code"}) == "open Claude Code now")
check("expand: n't contractions are left alone, possessives are not", hark.expand("Don said don't touch Don's desk", {"don": "Dawn"}) == "Dawn said don't touch Dawn's desk",
      hark.expand("Don said don't touch Don's desk", {"don": "Dawn"}))
wrong = [(t, hark.expand(t, d)) for t, d, e in [
    ("请告诉张伟明天开会", {"张伟": "章伟"}, "请告诉章伟明天开会"), ("明日はたなかさんに会います", {"たなか": "田中"}, "明日は田中さんに会います"),
    ("请部署kubernetes集群", {"kubernetes": "Kubernetes"}, "请部署Kubernetes集群"), ("张伟，你好", {"张伟": "章伟"}, "章伟，你好"),
    ("I use Cloudcode and recloud code.", {"cloud code": "Claude Code"}, "I use Cloudcode and recloud code."), ("版本２kubernetes", {"kubernetes": "K8s"}, "版本２K8s"),
    ("the kubernetes2 cluster", {"kubernetes": "K8s"}, "the kubernetes2 cluster")] if hark.expand(t, d) != e]
check("expand: inside Chinese and Japanese text a cue needs no space around it; inside a Latin word it still does not match", not wrong, repr(wrong))
essay = " ".join(f"Sentence number {n} says something of moderate length about the plan." for n in range(1, 41))
parts = hark.pieces(essay)
check("pieces: a long text is cut after sentences, nothing lost, each part small enough to stay visible",
      "".join(parts) == essay and len(parts) > 1 and all(len(part) <= 700 and part.endswith(". ") for part in parts[:-1]), repr([len(part) for part in parts]))
listing = "".join(f"{n}. item number {n}\n" for n in range(1, 8))
parts = hark.pieces(listing)
check("pieces: no part has more than two line breaks", "".join(parts) == listing and all(part.count("\n") <= 2 for part in parts) and len(parts) == 4, repr(parts))
check("pieces: short texts and texts without any space survive", hark.pieces("Short one.") == ["Short one."] and hark.pieces("") == [] and "".join(hark.pieces("x" * 1500)) == "x" * 1500
      and [len(part) for part in hark.pieces("x" * 1500)] == [700, 700, 100])
enter = hark.without_enter
check("press enter: only at the very end, keeping the sentence's own full stop",
      enter("Run the tests. Press enter.") == ("Run the tests.", True) and enter("run the tests, press enter") == ("run the tests", True) and enter("Press Enter.") == ("", True)
      and enter("Please run the tests again, press enter.") == ("Please run the tests again.", True) and enter("Is that right, press enter?") == ("Is that right?", True)
      and not enter("Press enter to continue.")[1] and not enter("Talk to the presenter.")[1] and enter("Press enter to continue.")[0] == "Press enter to continue.",
      repr([enter("Run the tests. Press enter."), enter("Please run the tests again, press enter."), enter("Press enter to continue.")]))

# rules that tidy what was heard, with or without the clean-up model
check("unfill: hesitation sounds go and the sentence keeps its capital",
      hark.unfill("Um, I think, uh, we should go.", "en") == "I think, we should go." and hark.unfill("Uh, so that works. Hmm, maybe not.", "en") == "So that works. Maybe not."
      and hark.unfill("Mmm, tasty.", "en") == "Tasty." and hark.unfill("Um.", "en") == "" and hark.unfill("It was, um. Fine.", "en") == "It was. Fine."
      and hark.unfill("We could, um, wait. Uh, or not.", "en") == "We could, wait. Or not." and hark.unfill("Erm, not sure.", "en") == "Not sure.",
      repr([hark.unfill("Um, I think, uh, we should go.", "en"), hark.unfill("It was, um. Fine.", "en"), hark.unfill("We could, um, wait. Uh, or not.", "en")]))
check("unfill: a word with capitals inside keeps its spelling after a sound that went",
      [hark.unfill(text, "en") for text in ("Um, iOS 18 is out today.", "It works. Uh, eBay sent a refund.", "Um, i think so.")] == ["iOS 18 is out today.", "It works. eBay sent a refund.", "I think so."],
      repr(hark.unfill("Um, iOS 18 is out today.", "en")))
same = lambda text, language="en": hark.unfill(text, language) == text
check("unfill: units, abbreviations and words that merely contain those sounds stay; “um” is a word outside English",
      same("The gap is 5 mm wide.") and same("HM Treasury said no.") and same("I studied at UM for a year.") and same("The umbrella hummed, uh-huh.") and same("Mm-hmm, that works.")
      and same("The ER was full.") and same("Ich gehe, um zu essen.", "de") and same("Der Spalt ist 5 mm breit.", "de") and hark.unfill("Das ist, uh, gut.", "de") == "Das ist, gut."
      and hark.unfill("Use a 35 mm lens, hmm, or maybe 50 mm.", "en") == "Use a 35 mm lens, or maybe 50 mm.", repr(hark.unfill("Use a 35 mm lens, hmm, or maybe 50 mm.", "en")))
check("breaks: a spoken new line or new paragraph between phrases becomes the break",
      hark.breaks("First point. New line. Second point.") == "First point.\nSecond point." and hark.breaks("Dear team, new paragraph, thanks for the update.") == "Dear team\n\nThanks for the update."
      and hark.breaks("Hello. New paragraph") == "Hello.\n\n" and hark.breaks("One. Newline. Two.") == "One.\nTwo.",
      repr([hark.breaks("First point. New line. Second point."), hark.breaks("Dear team, new paragraph, thanks for the update."), hark.breaks("One. Newline. Two.")]))
check("breaks: the same words inside a sentence are left alone",
      hark.breaks("We launched a new line of products.") == "We launched a new line of products." and hark.breaks("Start a new paragraph about pricing.") == "Start a new paragraph about pricing."
      and hark.breaks("What should I call it? New paragraph?") == "What should I call it? New paragraph?" and hark.breaks("Add a newline character.") == "Add a newline character.")
check("unloop: a phrase stuck on repeat collapses to one copy, emphasis and short texts stay",
      hark.unloop("I think I think I think I think we should go now") == "I think we should go now" and hark.unloop("no, no, no, that is wrong") == "no, no, no, that is wrong"
      and hark.unloop("Thank you. Thank you. Thank you. Thank you. Thank you. Goodbye.") == "Thank you. Goodbye." and hark.unloop("very very very good") == "very very very good"
      and hark.unloop("It was really really really good to see you") == "It was really really really good to see you"
      and hark.unloop("New York, New York, New York is the song I mean") == "New York, New York, New York is the song I mean"
      and hark.unloop("go go go go go go now please") == "go now please"
      and hark.unloop("My zip is one one one one one.") == "My zip is one one one one one." and hark.unloop("Press 9 9 9 9 9 to exit.") == "Press 9 9 9 9 9 to exit."
      and hark.unloop("Call five five five, five five five five.") == "Call five five five, five five five five." and hark.unloop("The the the the the cat sat down.") == "The cat sat down."
      and hark.unloop("We will see you there. We will see you there. We will see you there. Bye.") == "We will see you there. Bye.",
      repr([hark.unloop("I think I think I think I think we should go now"), hark.unloop("Thank you. Thank you. Thank you. Thank you. Thank you. Goodbye.")]))
check("clean: a looping transcript is collapsed on the way in", hark.clean("and then and then and then and then we left", 0.1) == "and then we left")
check("repair: a near miss snaps onto the dictionary's spelling, ordinary words and short names do not",
      hark.repair("We deploy on Kubernetis today.", ("Kubernetes",)) == "We deploy on Kubernetes today." and hark.repair("The kitchens are open.", ("Kitchener",)) == "The kitchens are open."
      and hark.repair("Ask Jon about it.", ("John",)) == "Ask Jon about it." and hark.repair("kubernetes it is", ("Kubernetes",)) == "Kubernetes it is" and hark.repair("Nothing to do.", ()) == "Nothing to do."
      and hark.repair("Move the cursor to the end, no notion why.", ("Cursor", "Notion")) == "Move the cursor to the end, no notion why."
      and hark.repair("grafanna and teraform", ("Grafana", "Terraform")) == "Grafana and Terraform",
      repr([hark.repair("We deploy on Kubernetis today.", ("Kubernetes",)), hark.repair("The kitchens are open.", ("Kitchener",))]))
names = ("Kubernetes", "PyObjC", "Acme", "Claude Code")
check("echoed: the vocabulary read back, or more text than fits the time, is spotted; a sentence that uses the names is not",
      hark.echoed("Kubernetes, PyObjC, Acme.", names, 2.0) and hark.echoed("word " * 40, (), 2.0)
      and not hark.echoed("We run Claude Code on Kubernetes at Acme every single day of the week.", names, 5.0) and not hark.echoed("Kubernetes.", names, 1.0))
check("hint: stops before whisper's prompt window would drop the first entries", hark.hint(("a" * 200, "b" * 200, "c" * 200)) == ("a" * 200 + ".", 1) and hark.hint(()) == ("", 0)
      and hark.hint(names) == ("Kubernetes, PyObjC, Acme, Claude Code.", 4) and hark.hint([f"SKU-{n}" for n in range(100)])[1] < 40, repr(hark.hint([f"SKU-{n}" for n in range(100)])[1]))
check("fit: a mark that is already after the cursor is not doubled", hark.fit("Hello.", at("", "."), False) == "Hello" and hark.fit("Wait,", at("", ", then go"), False) == "Wait" and hark.fit("Really?", at("", ")"), False) == "Really?")
check("fit: abbreviations and single letters keep their full stop when the sentence goes on", hark.fit("We use the U.S.", at("", " and more"), False) == "We use the U.S."
      and hark.fit("It is OK.", at("", " and more"), False) == "It is OK." and hark.fit("Plan B.", at("", " and more"), False) == "Plan B." and hark.fit("We agreed.", at("", " and more"), False) == "We agreed")
check("fit: no space is added next to a space or a line break in the text itself", hark.fit("\nNext line", at("First"), False) == "\nNext line" and hark.fit("One.\n", at("", ""), True) == "One.\n")
check("fit: a line break at the very end never reaches a terminal or an app that shows nothing of itself",
      hark.fit("ls\n", at(known=False), False) == "ls" and hark.fit("One.\n\n", None, True) == "One. " and hark.fit("\n", at(known=False), True) == "" and hark.fit("a\nb", None, False) == "a\nb")

base = hark.load_config()
check("config: defaults load without a file", base.cleanup == "light" and base.style == "auto" and base.hotkey == "fn" and base.mute_while_recording is False and "Polish" in base.transforms)
check("style: built-in by app", hark.style_for(base, at(bundle="com.tinyspeck.slackmacgap")) == "casual" and hark.style_for(base, at(bundle="com.apple.mail")) == "formal"
      and hark.style_for(base, at(bundle="com.jetbrains.pycharm")) == "code" and hark.style_for(base, at()) == "neutral" and hark.style_for(base, None) == "neutral")
style = lambda text, name, before="", names=(): hark.styled(text, name, before, names)
check("styled: casual drops the last full stop of a short message and nothing else",
      style("Sounds good. See you tomorrow.", "casual") == "Sounds good. See you tomorrow" and style("Are you free?", "casual") == "Are you free?"
      and style("Great!", "casual") == "Great!" and style("Meet at 5 p.m.", "casual") == "Meet at 5 p.m." and style("Bring pens, paper, etc.", "casual") == "Bring pens, paper, etc."
      and style("Wait...", "casual") == "Wait..." and style("Version 3.5.", "casual") == "Version 3.5" and style("Let's do 12.", "casual") == "Let's do 12"
      and style("Sounds good.", "neutral") == "Sounds good."
      and style("Sounds good.", "formal") == "Sounds good." and style("Sounds good.", "code") == "Sounds good.")
check("styled: casual keeps the full stop of a long text, and of a line that already has full stops",
      style(" ".join(f"Sentence {n}." for n in range(1, 12)), "casual").endswith("11.") and style("And one more.", "casual", "First sentence. ") == "And one more."
      and style("New line here.", "casual", "First sentence.\n") == "New line here")
check("styled: very casual also starts sentences in lower case, but not I, names or words with capitals inside",
      style("Hey, are you free for lunch tomorrow? Let's do 12 if that works for you.", "very casual") == "hey, are you free for lunch tomorrow? let's do 12 if that works for you"
      and style("I think so. I'm sure. John agreed.", "very casual", names=("John",)) == "I think so. I'm sure. John agreed"
      and style("PyObjC works. USA too. iPhone as well.\nNext line.", "very casual") == "PyObjC works. USA too. iPhone as well.\nnext line"
      and style(" ".join(f"Sentence {n}." for n in range(1, 12)), "very casual").endswith("sentence 11"),
      repr([style("Hey, are you free for lunch tomorrow? Let's do 12 if that works for you.", "very casual"), style("PyObjC works. USA too. iPhone as well.\nNext line.", "very casual")]))
custom = SimpleNamespace(style="auto", styles={"Notes": "formal"})
def page(site, bundle="com.google.Chrome"): return SimpleNamespace(**vars(at(app="Browser", bundle=bundle)), site=site)
plain = SimpleNamespace(style="auto", styles={})
check("style: in a browser the website decides", [hark.style_for(plain, page(site)) for site in ("app.slack.com", "mail.google.com", "example.com", "", "eu.teams.microsoft.com")] == ["casual", "formal", "neutral", "neutral", "casual"]
      and hark.style_for(SimpleNamespace(style="auto", styles={"example.com": "formal", "app.slack.com": "neutral"}), page("docs.example.com")) == "formal"
      and hark.style_for(SimpleNamespace(style="auto", styles={"app.slack.com": "neutral"}), page("app.slack.com")) == "neutral")
check("style: of the user's entries the most specific one decides, not the first in the file",
      all(hark.style_for(SimpleNamespace(style="auto", styles=dict(order)), page("mail.google.com")) == "formal" for order in ([("google.com", "neutral"), ("mail.google.com", "formal")], [("mail.google.com", "formal"), ("google.com", "neutral")]))
      and all(hark.style_for(SimpleNamespace(style="auto", styles=dict(order)), page("app.slack.com")) == "casual" for order in ([("Browser", "formal"), ("slack.com", "casual")], [("slack.com", "casual"), ("Browser", "formal")]))
      and hark.style_for(SimpleNamespace(style="auto", styles={"Browser": "formal"}), page("app.slack.com")) == "formal")
class FakeTree:  # an editor inside a frame without an address (about:blank, srcdoc), inside a page that has one
    def __init__(self, frame, top): self.nodes = {"editor": ("AXTextArea", None, "frame"), "frame": ("AXWebArea", frame, "group"), "group": ("AXGroup", None, "top"), "top": ("AXWebArea", top, "window"), "window": ("AXWindow", None, None)}
    def AXUIElementCreateApplication(self, pid): return "app"
    def AXUIElementSetMessagingTimeout(self, element, seconds): pass
    def AXUIElementCopyAttributeValue(self, element, name, _):
        value = "editor" if element == "app" and name == "AXFocusedUIElement" else None if element == "app" else dict(zip(("AXRole", "AXURL", "AXParent"), self.nodes[element]))[name]
        return (0, value) if value is not None else (-25212, None)
def site_of(frame, top):
    real, hark.AX = hark.AX, FakeTree(NSURL.URLWithString_(frame), NSURL.URLWithString_(top))
    try:
        where = page(""); hark.read_site(where); return where.site
    finally:
        hark.AX = real
check("site: a frame without an address of its own takes the page's; a frame with one keeps it; a page without one gives nothing",
      [site_of("about:blank", "https://Mail.Example.com/compose"), site_of("https://chat.google.com/u/0", "https://mail.google.com/"), site_of("about:blank", "about:blank")] == ["mail.example.com", "chat.google.com", ""],
      repr([site_of("about:blank", "https://Mail.Example.com/compose"), site_of("https://chat.google.com/u/0", "https://mail.google.com/"), site_of("about:blank", "about:blank")]))
unreadable = page("", "com.google.Chrome"); unreadable.pid = 1; hark.read_site(unreadable)
check("style: a browser that tells nothing about its page leaves the style alone", unreadable.site == "" and hark.style_for(plain, unreadable) == "neutral")
check("style: the user's table wins, fixed style wins over both", hark.style_for(custom, at()) == "formal" and hark.style_for(SimpleNamespace(style="casual", styles={}), at(bundle="com.apple.mail")) == "casual")

hark.CONFIG.write_text('# mine\nhotkey = "fn"\ncleanup = true\n\n[replacements]\n"a b" = "c"\n')
hark.save_setting("cleanup", False); hark.save_setting("style", "formal")
saved = hark.load_config()
check("save_setting: edits one line, adds a missing one, keeps tables and comments (and an old true/false clean-up setting still reads)",
      saved.cleanup == "none" and saved.style == "formal" and saved.replacements == {"a b": "c"} and hark.CONFIG.read_text().startswith("# mine\n"), hark.CONFIG.read_text())
hark.CONFIG.unlink(); hark.save_setting("sounds", False)
check("save_setting: creates the file", hark.load_config().sounds is False)
hark.CONFIG.unlink()
example = (HERE / "config.example.toml").read_text()
shown = {key: json.loads(value) for key, value in re.findall(r"^#(\w+) = (.+)$", example, re.MULTILINE)}
check("config example: shows every setting with its default, and sets nothing but the two built-in transforms",
      shown == {key: value for key, value in hark.DEFAULTS.items() if not isinstance(value, dict)}
      and tomllib.loads(example) == {"styles": {}, "inserts": {}, "snippets": {}, "replacements": {}, "transforms": hark.DEFAULTS["transforms"]}, repr(sorted(set(shown) ^ set(hark.DEFAULTS))))
real_home, hark.HOME = hark.HOME, HERE
hark.save_setting("cleanup", "medium")
check("save_setting: the first change starts from the commented example and un-comments that one line",
      hark.CONFIG.read_text() == example.replace('#cleanup = "light"', 'cleanup = "medium"') and hark.load_config().cleanup == "medium" and hark.load_config().transforms == hark.DEFAULTS["transforms"])
hark.HOME = real_home
hark.CONFIG.write_text('[styles]\n"Notes" = "casual"\n'); hark.save_setting("cleanup", "none")
first = hark.load_config().cleanup == "none" and hark.load_config().styles == {"Notes": "casual"}
hark.CONFIG.write_text('  "style" = "auto"   # mine\n\'sounds\' = true\n'); hark.save_setting("style", "formal"); hark.save_setting("sounds", False)
check("save_setting: a file that begins with a table; an indented or quoted key; a comment after the value stays",
      first and hark.CONFIG.read_text() == 'style = "formal"   # mine\nsounds = false\n', hark.CONFIG.read_text())

def refused_to_save(key, value):
    try: hark.save_setting(key, value); return False
    except (OSError, ValueError): return True
hark.CONFIG.write_text('hotkey = "fn"\n  [replacements]\n  style = "stile"\n'); hark.save_setting("style", "formal"); hark.save_setting("cleanup", "medium")
saved = hark.load_config()
check("save_setting: an indented [table] still ends the settings — nothing is written into it",
      saved.style == "formal" and saved.cleanup == "medium" and saved.replacements == {"style": "stile"}, hark.CONFIG.read_text())
hark.CONFIG.write_text('# style = "casual" would make every app casual; I prefer auto\n#style = "auto"\n\n[styles]\n"Notes" = "casual"\n'); hark.save_setting("style", "formal")
check("save_setting: a remark that reads “# key = …” stays; the commented default is the line that changes",
      hark.CONFIG.read_text() == '# style = "casual" would make every app casual; I prefer auto\nstyle = "formal"\n\n[styles]\n"Notes" = "casual"\n', hark.CONFIG.read_text())
tricky = 'vocabulary = """\n[not a table]\n"""\n'
hark.CONFIG.write_text(tricky)
check("save_setting: a change that one line cannot make is refused, and the file stays as it was", refused_to_save("style", "formal") and hark.CONFIG.read_text() == tricky, hark.CONFIG.read_text())
hark.CONFIG.write_text('sounds = true\n'); hark.save_setting("vocabulary", "Zoë, 😀")
check("save_setting: text beyond the basic plane is written as TOML can read it", hark.load_config().vocabulary == "Zoë, 😀", hark.CONFIG.read_text())
mine = 'style = "auto"\n\n[snippets]\n"my address" = "1 Example Street"\n'
hark.CONFIG.write_text(mine); real_replace = os.replace
def no_room(*_): raise OSError(28, "No space left on device")
os.replace = no_room; failed = refused_to_save("style", "formal"); os.replace = real_replace
hark.CONFIG.chmod(0o444); locked_out = refused_to_save("style", "formal"); hark.CONFIG.chmod(0o600); hark.save_setting("style", "casual")
check("save_setting: a write that fails leaves the old file whole and nothing beside it; a read-only file is not replaced; the file's mode is kept",
      failed and locked_out and hark.CONFIG.read_text() == mine.replace("auto", "casual") and [entry.name for entry in SCRATCH.iterdir() if entry.name.startswith("config")] == ["config.toml"]
      and (hark.CONFIG.stat().st_mode & 0o777) == 0o600, repr((failed, locked_out, hark.CONFIG.read_text())))
def refusal():
    try: hark.load_config(); return ""
    except ValueError as problem: return str(problem)
hark.CONFIG.write_text('model = ""\n'); refused = refusal(); hark.CONFIG.write_text('cleanup_model = ""\n')
check("config: an empty speech model is refused in plain words; an empty clean-up model switches it off", "model must name a model file" in refused and hark.load_config().cleanup_model == "", refused)

hark.CONFIG.write_text('[transforms]\n"Polish" = "x"\nhistory = true\n'); misplaced = refusal()
hark.CONFIG.write_text('[styles]\ncom.apple.Notes = "casual"\n'); dotted = refusal()
hark.CONFIG.write_text('[replacements]\n"history" = "History"\n"two" = 2\n')
check("config: a setting typed below a [table] is refused with the way out; a dotted name is asked to be quoted; an entry that merely shares a setting's name is fine",
      "above the first [table]" in misplaced and "quotes" in dotted and refusal() == "" and hark.load_config().replacements == {"history": "History", "two": 2}, repr((misplaced, dotted, refusal())))
def language(code):
    hark.CONFIG.write_text(f'language = "{code}"\n'); return refusal()
check("config: a language Whisper would refuse at start is refused here, in plain words; codes and names in any case are fine",
      all("unknown language" in language(code) for code in ("en-US", "en_US", "cn", "jp")) and not any(language(code) for code in ("en", " EN ", "zh", "yue", "Japanese", "auto", "")), language("en-US"))
def written(text):
    hark.CONFIG.write_text(text); return refusal()
hark.CONFIG.write_text("keep_audio = true\nkeep_audio_mb = 250\n"); kept_config = hark.load_config()
check("config: recordings are not kept unless asked for; the size limit is a whole number of megabytes, 1 or more",
      hark.DEFAULTS["keep_audio"] is False and hark.DEFAULTS["keep_audio_mb"] == 1000 and kept_config.keep_audio is True and kept_config.keep_audio_mb == 250
      and all(written(text) for text in ("keep_audio_mb = 0\n", "keep_audio_mb = -5\n", "keep_audio_mb = true\n", "keep_audio_mb = 1.5\n", 'keep_audio_mb = "1000"\n', "keep_audio = 1\n", 'keep_audio = "yes"\n'))
      and "1 or more" in written("keep_audio_mb = 0\n"), written("keep_audio_mb = 0\n"))
hark.CONFIG.unlink()
too_loud = struct.pack("<6f", 0.0, 0.5, -0.5, 1.0, -1.0, 7.0) + b"\x00\x00"   # the last sample is beyond full scale; two bytes of half a sample follow
as_wav = hark.wav16(too_loud)
check("wav16: float samples become a 16-bit WAV at 16 kHz, mono; what is too loud is held at full scale; half a sample at the end is dropped",
      as_wav[:4] == b"RIFF" and struct.unpack_from("<I", as_wav, 4)[0] == len(as_wav) - 8 and as_wav[8:16] == b"WAVEfmt " and struct.unpack_from("<IHHIIHH", as_wav, 16) == (16, 1, 1, 16000, 32000, 2, 16)
      and as_wav[36:40] == b"data" and struct.unpack_from("<I", as_wav, 40)[0] == 12 and struct.unpack("<6h", as_wav[44:]) == (0, 16383, -16383, 32767, -32767, 32767), repr(as_wav[:60]))
rests = []; long = hark.wav16(struct.pack("<f", 0.25) * (hark.RATE * 3 + 5), rest=lambda: rests.append(1))
check("wav16: a long recording is converted a second at a time, with a rest after each", len(rests) == 4 and len(long) == 44 + 2 * (hark.RATE * 3 + 5) and hark.wav16(b"")[40:] == bytes(4))

words = SimpleNamespace(vocabulary="Kubernetes, PyObjC")
check("dictionary: from the config", hark.dictionary(words) == ("Kubernetes", "PyObjC"))
hark.DICTIONARY.write_text("# names\nAcme\n\nPyObjC\n")
check("dictionary: plus the file, no duplicates, re-read on change", hark.dictionary(words) == ("Kubernetes", "PyObjC", "Acme"), repr(hark.dictionary(words)))
hark.DICTIONARY.write_text("# names\nAcme\n\nPyObjC")   # edited by hand: no final newline
check("remember: adds once, tidies spaces, never glues onto the last line", hark.remember("  Claude   Code ") and not hark.remember("Claude Code") and not hark.remember("Acme")
      and hark.DICTIONARY.read_text() == "# names\nAcme\n\nPyObjC\nClaude Code\n", repr(hark.DICTIONARY.read_text()))
hark.DICTIONARY.unlink()
check("remember: creates the file with its explanation", hark.remember("Hark") and hark.DICTIONARY.read_text().startswith("# Names") and hark.DICTIONARY.read_text().endswith("\nHark\n"))
hark.DICTIONARY.write_bytes("Zoë\nClaude Code\n".encode("utf-16"))
nobody = SimpleNamespace(vocabulary="")
def cannot_add():
    try: hark.remember("Foo"); return False
    except ValueError: return True
ignored = hark.dictionary(nobody) == () and cannot_add() and hark.DICTIONARY.read_bytes() == "Zoë\nClaude Code\n".encode("utf-16")
hark.DICTIONARY.write_bytes(b"\xef\xbb\xbf# names\nZo\xc3\xab\n")
check("dictionary: a file in another encoding is ignored and never rewritten; a byte-order mark is not an entry", ignored and hark.dictionary(nobody) == ("Zoë",), repr(hark.dictionary(nobody)))

hark.DICTIONARY.write_text("Zotero\n"); hark.DICTIONARY.chmod(0)
try: unreadable = hark.dictionary(SimpleNamespace(vocabulary="Hark"))
except OSError as problem: unreadable = problem
hark.DICTIONARY.chmod(0o644)
check("dictionary: a file that cannot be read is ignored, not an error in every dictation", unreadable == ("Hark",), repr(unreadable))
hark.DICTIONARY.write_text("# names\nAcme\n\nPyObjC\n")

tally = hark.Tally(); tally.add(30, 12.0); tally.add(10, 8.0)
check("tally: counts and survives a reload", hark.Tally().data["words"] == 40 and "40 words today" in hark.Tally().line() and "120 a minute" in hark.Tally().line(), hark.Tally().line())

# ------------------------------------------------------------------ clipboard, on a private pasteboard
app = NSApplication.sharedApplication(); app.setActivationPolicy_(1)
board = NSPasteboard.pasteboardWithUniqueName()
real_pasteboard, real_press = hark.NSPasteboard, hark.press
hark.NSPasteboard = SimpleNamespace(generalPasteboard=lambda: board)
def put(value): board.clearContents(); board.setString_forType_(value, NSPasteboardTypeString)
def held_text(): return str(board.stringForType_(NSPasteboardTypeString) or "")
pressed, app_reads = [], {"after": 0.02}
def on_board(): return hark.OURS in [str(kind) for kind in board.types() or []]   # our text is there (looking does not read it)
def fake_press(code, flags):
    pressed.append(code)
    if code == 9 and app_reads["after"] is not None:   # the app in front acts on ⌘V a little later: it reads the clipboard
        hark.timer(app_reads["after"], lambda: board.stringForType_(NSPasteboardTypeString))
hark.press = fake_press
check("key_for: finds V and C in the current layout, falls back when a letter is missing", hark.key_for("v", 9) in range(50) and hark.key_for("c", 8) in range(50) and hark.key_for("→", 77) == 77)
put("ORIGINAL"); hark.paste("first transcript ", True)
check("paste: ⌘V pressed, text offered but not handed over until an app asks", pressed == [9] and on_board() and hark.LENT.loan.taken is None and not hark.landed())
spin(0.12)
check("paste: the app has read it; the next insertion still waits a moment", hark.LENT.loan.taken is not None and not hark.landed())
spin(0.25)
check("paste: … then may go; the text stays on the clipboard for now", hark.landed() and on_board())
spin(0.8)
check("paste: the previous clipboard comes back", held_text() == "ORIGINAL" and hark.LENT is None)
app_reads["after"] = 1.4; hark.paste("slow app ", True); spin(1.2)
check("paste: a slow app still finds the text after 1.2 s (a fixed delay would have swapped it away)", on_board() and not hark.landed())
spin(1.0)
check("paste: … and the clipboard comes back once it has read it", held_text() == "ORIGINAL")
app_reads["after"] = None; misses = []
hark.paste("part one ", True, lambda: misses.append(1), "part one and the rest "); spin(2.7)
check("paste: unread, the text waits on the clipboard", on_board() and not misses and not hark.landed())
spin(0.6)
check("paste: nothing ever read it → the whole text stays on the clipboard, and we are told once", held_text() == "part one and the rest " and misses == [1] and hark.LENT is None and hark.landed(), f"{held_text()!r} {misses!r}")
spin(0.5); put("ORIGINAL"); app_reads["after"] = 0.02
hark.paste("first ", True); spin(0.3); hark.paste("second ", True); spin(0.2); hark.paste("third ", True); spin(1.2)
check("paste: three pastes in quick succession still restore the original", held_text() == "ORIGINAL", held_text())
hark.paste("first ", True); spin(0.2); put("NEW COPY"); spin(0.3); hark.paste("second ", True); spin(1.2)
check("paste: something copied in between is what gets kept", held_text() == "NEW COPY", held_text())
hark.paste("bumped ", True); spin(0.1); board.addTypes_owner_(["org.example.extra"], None); spin(1.2)
check("paste: another program touching the clipboard does not strand the transcript there", held_text() == "NEW COPY", held_text())
app_reads["after"] = None; hark.paste("kept ", False); spin(0.3); hark.settle()
check("paste: restore_clipboard = false leaves the transcript there, as ordinary text", held_text() == "kept " and hark.LENT is None)
app_reads["after"] = 0.02; put("ORIGINAL")
hark.paste("part one ", False, None, "part one part two "); spin(0.5); hark.paste("part two ", False, None, "part one part two "); spin(1.2)
check("paste: with no clipboard to return to, a text that went in as parts leaves the whole text there, not its last part", held_text() == "part one part two " and hark.LENT is None, repr(held_text()))
app_reads["after"] = 0.02
put("ORIGINAL"); hark.paste("first ", True); spin(0.2)
hark.press = lambda code, flags: put("SELECTED") if code == 8 else None   # the app answers ⌘C
got = []; hark.copy_selection(got.append); spin(1.2)
check("copy_selection: reads the selection and still restores the original clipboard", got == ["SELECTED"] and held_text() == "ORIGINAL", f"{got!r} / {held_text()!r}")
hark.press = lambda code, flags: None                                      # nothing is selected
got = []; hark.copy_selection(got.append); spin(0.8)
check("copy_selection: nothing selected → empty, clipboard untouched", got == [""] and held_text() == "ORIGINAL", f"{got!r} / {held_text()!r}")
real_state, down = hark.Quartz.CGEventSourceFlagsState, {"mask": hark.OPTION}
hark.Quartz.CGEventSourceFlagsState = lambda _state: down["mask"]
asked = []; hark.press = lambda code, flags: asked.append(code); got = []; hark.copy_selection(got.append); spin(0.2)
check("copy_selection: ⌘C waits while ⌥, ⌃, ⇧ or ⌘ is physically down", not asked and not got, repr(asked))
down["mask"] = 0; spin(0.9)
check("copy_selection: … and goes as soon as it is up", asked == [hark.key_for("c", 8)] and got == [""], repr((asked, got)))
down["mask"] = hark.CONTROL; asked.clear(); got = []; hark.copy_selection(got.append); spin(0.45)
waited = not asked; spin(1.0)
check("copy_selection: a key that stays down delays ⌘C by 0.6 s at most", waited and len(asked) == 1 and got == [""], repr((waited, asked, got)))
hark.Quartz.CGEventSourceFlagsState = real_state; hark.press = lambda code, flags: None
put("small"); small = hark.snapshot(board)
board.clearContents(); board.setData_forType_(hark.NSData.dataWithBytes_length_(bytes(60_000_000), 60_000_000), "org.example.big")
check("snapshot: an ordinary clipboard is saved, a huge one is left alone", small is not None and len(small) == 1 and hark.snapshot(board) is None)
hark.NSPasteboard = real_pasteboard
board.releaseGlobally()
pressed.clear()
hark.press = lambda code, flags: pressed.append(code)   # stays replaced: nothing in this test may post a key
keys = []; hark.tap = lambda text: keys.append(text)    # likewise: what would be typed is collected here
hark.hold_shift = lambda down: keys.append("⇧" if down else "⇧ up")

# ------------------------------------------------------------------ typed insertion: what is typed for a text, where a paste stays the way in, the typing itself
def units(text): return len(text.encode("utf-16-le")) // 2
check("strokes: runs that one key press carries, in order, complete", "".join(hark.strokes(essay)) == essay and max(map(units, hark.strokes(essay))) == hark.CARRIED and hark.strokes("") == [])
check("strokes: a line break is a stroke of its own, whichever way the line ends", hark.strokes("one\r\ntwo\rthree\n\nfour") == ["one", "\n", "two", "\n", "three", "\n", "\n", "four"])
family, flag, accent = "👨\u200d👩\u200d👧\u200d👦", "🇩🇪", "e\u0301"
check("strokes: an emoji with its joiners, a flag, a letter with its accent, a thumb with its skin tone are not cut apart",
      all(hark.strokes("a" * 15 + whole + "b") == ["a" * 15, whole + "b"] for whole in (family, flag, accent, "👍🏽", "❤\ufe0f", "😀")) and hark.strokes(flag * 5) == [flag * 4, flag])
check("strokes: what is longer than a key press carries is cut after all, never inside a character of two units",
      "".join(hark.strokes("a" + "\u0301" * 40)) == "a" + "\u0301" * 40 and max(map(units, hark.strokes("a" + "\u0301" * 40))) <= hark.CARRIED and hark.strokes("😀" * 9) == ["😀" * 8, "😀"])
odd = ["Flagge 🇩🇪\ufe0f und Text", "🇩🇪\U0001f3fd", "🇩🇪\u0301 x", "a\u200d\u0d4e😀 b", "🇩🇪🇫", "\u0301\u200d", "1\ufe0f\u20e3 2"]
check("strokes: marks in odd places (a flag with a mark after it) change nothing: every character once, in order",
      all("".join(hark.strokes("x" * pad + text + "y" * 20)) == "x" * pad + text + "y" * 20 and max(map(units, hark.strokes("x" * pad + text + "y" * 20))) <= hark.CARRIED
          for text in odd for pad in range(17)))
hindi = "नमस्ते यह एक लंबा हिंदी वाक्य है"
check("strokes: a conjunct is one character too (macOS says where one ends)", all("".join(hark.strokes("x" * pad + hindi)) == "x" * pad + hindi for pad in range(17))
      and hark.strokes("x" * 14 + "स्ते") == ["x" * 14, "स्ते"])
def focus(where, kind): return SimpleNamespace(**vars(where), kind=kind)
def field(where): return focus(where, "AXTextArea")
web, shell, chat = at(app="Chrome", bundle="com.google.Chrome"), at(app="iTerm2", bundle="com.googlecode.iterm2"), at(app="Slack", bundle="com.tinyspeck.slackmacgap")
def typed(text, where, insert="type", enter=False, **inserts): return hark.typed(text, where, SimpleNamespace(insert=insert, inserts=inserts), enter)
check("typed: a text is typed, with or without line breaks — also where the app does not say what has the focus", typed("one line", at()) and typed("two\nlines", at())
      and typed("one line", chat) and typed("one line", field(web)) and typed("one line", focus(at(), "AXTextField")) and typed("two\nlines", field(chat)))
check("typed: insert = \"paste\" pastes everything; and with no app in front it is ⌘V as it always was", not typed("one line", at(), "paste") and not typed("one line", None, "paste") and not typed("one line", None))
check("typed: line breaks are pasted where Return or Shift+Return mean something else: a web page, a one-line field",
      not typed("two\nlines", field(web)) and not typed("two\r\nlines", field(web)) and not typed("two\nlines", focus(at(), "AXTextField")) and not typed("two\nlines", focus(at(), "AXComboBox")))
check("typed: a tab is pasted — as a key it would move the focus", not typed("one\ttwo", at()) and not typed("one\ttwo", field(chat)))
check("typed: with the focus on something that takes no text, a paste (which does nothing there) and not key presses (which are shortcuts)",
      not typed("archive", focus(at(), "AXButton")) and not typed("archive", focus(web, "AXLink")) and not typed("archive", focus(chat, "AXStaticText")))
check("typed: in a browser, typed only into what is known to be a text field — a page has shortcuts, and a paste always works there",
      not typed("archive", focus(web, "AXWebArea")) and not typed("archive", focus(web, "AXGroup")) and not typed("archive", web)
      and not typed("archive", focus(at(app="Firefox Nightly", bundle="org.mozilla.nightly"), "AXWebArea")) and not typed("archive", focus(at(app="Orion", bundle="com.kagi.kagimac"), "AXWebArea"))
      and typed("hello", focus(chat, "AXWebArea")))  # (an app built on a browser reports a page for everything)
check("typed: when Return is to follow, typed only into what is known to be a text field — Return is not pressed after a text that went nowhere",
      typed("send it", field(at()), enter=True) and typed("send it", focus(at(), "AXTextField"), enter=True) and not typed("send it", at(), enter=True)
      and not typed("send it", focus(chat, "AXWebArea"), enter=True) and not typed("send it", focus(at(), "AXWindow"), enter=True) and typed("send it", focus(at(), "AXWindow")))
editor, ide = at(app="Code", bundle="com.microsoft.VSCode"), at(app="PyCharm", bundle="com.jetbrains.pycharm")
word = at(app="Microsoft Word", bundle="com.microsoft.Word")
check("typed: terminals, code editors and Word get a paste — their preview and beta builds too", not typed("one line", shell) and not typed("one line", editor) and not typed("one line", ide)
      and not typed("one line", word) and not typed("one line", at(app="Zed Preview", bundle="dev.zed.Zed-Preview")) and not typed("one line", at(app="Warp", bundle="dev.warp.Warp-Preview"))
      and not typed("one line", at(app="Code - Insiders", bundle="com.microsoft.VSCodeInsiders")) and not typed("one line", at(app="Android Studio", bundle="com.google.android.studio")))
canary = at(app="Chrome Canary", bundle="com.google.Chrome.canary")
check("typed: a browser's other builds are browsers too", typed("one line", field(canary)) and not typed("two\nlines", field(canary)) and not typed("archive", focus(canary, "AXWebArea"))
      and not typed("two\nlines", field(at(app="Safari Technology Preview", bundle="com.apple.SafariTechnologyPreview"))))
check("typed: [inserts] decides for one app, by its name or its bundle — but lines for a terminal, or an editor that has one inside, stay a paste",
      typed("one line", shell, iTerm2="type") and typed("one line", editor, **{"com.microsoft.vscode": "type"}) and not typed("two\nlines", shell, iTerm2="type")
      and not typed("two\nlines", editor, Code="type") and typed("two\nlines", word, **{"Microsoft Word": "type"})
      and not typed("one line", chat, Slack="paste") and typed("one line", chat, "paste", slack="type") and not typed("one line", at(), "paste", Slack="type"))
check("typed: \"type\" for one app does not lift the other rules", not typed("two\nlines", field(web), Chrome="type") and not typed("archive", focus(web, "AXWebArea"), Chrome="type")
      and not typed("one\ttwo", chat, Slack="type") and not typed("two\nlines", focus(chat, "AXTextField"), Slack="type") and not typed("send it", chat, enter=True, Slack="type"))
check("terminal: every build of a terminal is one", hark.terminal("dev.warp.Warp-Preview") and hark.terminal("com.googlecode.iterm2") and not hark.terminal("com.apple.Notes"))
real_keyboard, hark.plain_keyboard = hark.plain_keyboard, lambda: True   # (the test must also pass while an input method is selected)
said_layout = real_keyboard(); names = {}
hark.objc.loadBundleVariables(hark.NSBundle.bundleWithPath_("/System/Library/Frameworks/Carbon.framework/Versions/A/Frameworks/HIToolbox.framework"), names, [("kTISPropertyInputSourceID", b"@")])
selected = str(hark.SOURCES["TISGetInputSourceProperty"](hark.SOURCES["TISCopyCurrentKeyboardInputSource"](), names["kTISPropertyInputSourceID"]))
check("plain_keyboard: a keyboard layout is selected, or an input method — as the selected input source's own name says", not hark.SOURCES.get("failed") and said_layout is (".keylayout." in selected), f"{said_layout} {selected}")
hark.press = lambda code, flags: keys.append((code, flags))
count = hark.NSPasteboard.generalPasteboard().changeCount()
hark.type_out("Hello there, this is typed.\nSecond line 👍", lambda: True, lambda: keys.append("stopped"))
check("type: the first key press goes out at once, and nothing else may go in meanwhile", keys == ["Hello there, thi"] and not hark.landed(), repr(keys))
spin(0.3)
check("type: the whole text in order, a line break as Shift+Return, the clipboard untouched",
      keys == ["Hello there, thi", "s is typed.", (36, hark.SHIFT_RETURN), "Second line 👍"] and hark.landed() and hark.TYPING is None
      and hark.NSPasteboard.generalPasteboard().changeCount() == count, repr(keys))
keys.clear(); stamps = []; hark.tap = lambda text: stamps.append(time.monotonic())
hark.type_out("x" * 160, lambda: True, lambda: None); spin(0.3)
check("type: a beat between the key presses", len(stamps) == 10 and stamps[-1] - stamps[0] >= 9 * hark.BEAT * 0.8, repr([round(later - earlier, 3) for earlier, later in zip(stamps, stamps[1:])]))
hark.tap = lambda text: keys.append(text); go = [True]
hark.type_out("x" * 400, lambda: go[0], lambda: keys.append("stopped")); spin(0.04); go[0] = False; spin(0.15)
check("type: told to stop, the rest stays untyped, the caller hears of it once, and the next insertion may go", keys[-1] == "stopped" and keys.count("stopped") == 1 and 2 <= len(keys) < 20 and hark.landed(), repr(keys))
tried = []
def broken(text): tried.append(text); raise OSError("no key")
hark.tap = broken; said = []
try: hark.type_out("x" * 100, lambda: True, lambda: said.append("stopped")); raised = False
except OSError: raised = True
ended = hark.TYPING is None and hark.landed(); spin(0.1); hark.tap = lambda text: keys.append(text)
check("type: a key press that fails ends the typing there and then: no further key press, the caller hears of it once, the next insertion may go",
      raised and ended and len(tried) == 1 and said == ["stopped"], f"{len(tried)} {said!r}")
# key by key: real keys for a screen of another computer
layout = {"h": (4, False), "H": (4, True), "i": (34, False), "!": (18, True), " ": (49, False), "'": (39, False), "e": (14, False), ".": (47, False)}
up = hark.SHIFT_RETURN
check("keys: a real key for every character, ⇧ down and up around the ones that need it",
      hark.key_strokes("Hi! hi", layout) == [True, (4, up), False, (34, 0), True, (18, up), False, (49, 0), (4, 0), (34, 0)], repr(hark.key_strokes("Hi! hi", layout)))
check("keys: what no key gives goes in plainer or not at all; a line break is Shift+Return; ⇧ is let go at the end; no layout, no keys",
      hark.key_strokes("’é…👍\nH", layout) == [(39, 0), (14, 0), (47, 0), (47, 0), (47, 0), True, (36, up), (4, up), False] and hark.key_strokes("hi", {}) == [],
      repr(hark.key_strokes("’é…👍\nH", layout)))
real_keys = hark.key_map() if said_layout else {}
check("keys: this Mac's keyboard layout tells the key of each character, some with ⇧ (skipped while an input method is selected)",
      not said_layout or real_keys.get(" ") == (49, False) and len(real_keys) > 60 and any(shifted for _, shifted in real_keys.values()) and "\r" not in real_keys, repr(real_keys)[:200])
keys.clear(); hark.press = lambda code, flags: keys.append((code, flags))
hark.type_out("Hi", lambda: True, lambda: keys.append("stopped"), hark.key_strokes("Hi", layout)); spin(0.15)
check("keys: typed out a press per beat, ⇧ as a key of its own", keys == ["⇧", (4, up), "⇧ up", (34, 0)] and hark.landed(), repr(keys))
keys.clear(); go = [True]
hark.type_out("H" * 300, lambda: go[0], lambda: keys.append("stopped"), hark.key_strokes("H" * 300, layout)); spin(0.04); go[0] = False; spin(0.15)
check("keys: stopped while ⇧ is down → ⇧ is let go before anything else", keys[0] == "⇧" and keys[-2:] == ["⇧ up", "stopped"] and keys.count("⇧ up") == 1 and hark.landed(), repr(keys[-4:]))
def way(text, where, insert="type", enter=False, **inserts): return hark.way_in(text, where, SimpleNamespace(insert=insert, inserts=inserts), enter)
screen = SimpleNamespace(**{**vars(focus(web, "AXImage")), "site": "desk.vm.example.com"}); named = {"vm.example.com": "keys"}
check("way in: the website that [inserts] names gets real keys whatever has the focus, with line breaks and before Return too; unnamed, a paste as before",
      way("hello", screen) == "paste" and way("hello", screen, **named) == "keys" and way("two\nlines", screen, enter=True, **named) == "keys"
      and way("hello", field(web), **named) == "type" and way("hello", focus(web, "AXWebArea"), **named) == "paste" and way("hello", None) == "paste")
remote = at(app="Windows App", bundle="com.microsoft.rdc.macos")
check("way in: \"keys\" for one app, or as the setting wherever Hark would type; an app's own choice wins; a remote desktop's app is pasted into until named",
      way("hello", chat, Slack="keys") == "keys" and way("hello", chat, insert="keys") == "keys" and way("hello", focus(web, "AXWebArea"), insert="keys") == "paste"
      and way("hello", chat, insert="keys", Slack="type") == "type" and way("hello", chat, insert="keys", Slack="paste") == "paste"
      and way("hello", remote) == "paste" and way("hello", remote, **{"Windows App": "keys"}) == "keys"
      and way("hello", SimpleNamespace(**{**vars(field(web)), "site": "app.example.com"}), **{"example.com": "paste"}) == "paste")
keys.clear()
kept = hark.CONFIG.read_text() if hark.CONFIG.exists() else None
hark.CONFIG.write_text('insert = "glue"\n')
try: hark.load_config(); wrong = False
except ValueError as problem: wrong = "insert must be type or keys or paste" in str(problem)
hark.CONFIG.write_text('insert = "paste"\n'); pasting = hark.load_config().insert == "paste"
hark.CONFIG.write_text('[inserts]\nSlack = "glue"\n')
try: hark.load_config(); wrong_app = False
except ValueError as problem: wrong_app = "Slack" in str(problem)
hark.CONFIG.write_text('insert = "paste"\n[inserts]\nSlack = "type"\n'); per_app = hark.load_config().inserts == {"Slack": "type"}
hark.CONFIG.write_text(kept) if kept is not None else hark.CONFIG.unlink()
check("config: text is typed unless insert = \"paste\"; [inserts] holds a choice per app; another value is refused",
      wrong and pasting and wrong_app and per_app and hark.DEFAULTS["insert"] == "type" and hark.load_config().insert == "type")
keys.clear(); hark.press = lambda code, flags: pressed.append(code)

# ------------------------------------------------------------------ the real recorder thread, with a fake audio device
class FakeDevice:
    """Stands in for AVAudioRecorder: "records" by writing half a second of float32 WAV when stopped."""
    log = []
    @classmethod
    def alloc(cls): return cls()
    def initWithURL_settings_error_(self, url, settings, error): self.path = str(url.path()); return self
    def setMeteringEnabled_(self, on): pass
    def record(self): FakeDevice.log.append(("record", time.monotonic())); return True
    def stop(self):
        FakeDevice.log.append(("stop", time.monotonic()))
        body = bytes(4 * 8000)
        fmt = struct.pack("<HHIIHH", 3, 1, 16000, 64000, 4, 32)
        Path(self.path).write_bytes(b"RIFF" + struct.pack("<I", 36 + len(body)) + b"WAVEfmt " + struct.pack("<I", len(fmt)) + fmt + b"data" + struct.pack("<I", len(body)) + body)
real_device, hark.AVAudioRecorder = hark.AVAudioRecorder, FakeDevice
recorder, got = hark.Recorder(), []
recorder.start(lambda problem: got.append(("started", problem))); spin(0.1)
released = time.monotonic(); recorder.stop(0.2, lambda samples: got.append(("samples", len(samples or b"")))); spin(0.4)
waited = FakeDevice.log[-1][1] - released
check("recorder: a plain stop keeps listening for the tail, then returns the audio and deletes the file",
      0.19 < waited < 0.3 and got == [("started", None), ("samples", 4 * 8000)] and not list(recorder.folder.glob("*.wav")), f"{waited:.3f} s {got!r}")
recorder.start(lambda problem: None); spin(0.1); FakeDevice.log.clear()
released = time.monotonic(); recorder.stop(0.2, lambda samples: None); spin(0.05)
began = time.monotonic(); recorder.start(lambda problem: None); spin(0.3)
events = [(name, round(at - began, 3)) for name, at in FakeDevice.log]
check("recorder: pressing again during the tail ends it at once and opens the next recording", events[0][0] == "stop" and events[1][0] == "record" and events[1][1] < 0.05, repr(events))
recorder.stop(0, lambda samples: None); spin(0.2)
hark.AVAudioRecorder = real_device

# ------------------------------------------------------------------ what the second review found in the rules
def same(function, texts, *more): return [t for t in texts if function(t, *more) != t]
def table(function, pairs, *more): return [(a, function(a, *more)) for a, b in pairs if function(a, *more) != b]
wrong = table(hark.unfill, [("Um, the call is at 9 a.m. tomorrow.", "The call is at 9 a.m. tomorrow."), ("Um, open the .env file and add the key.", "Open the .env file and add the key."),
                            ("Um, I got the report. iPhone sales are up.", "I got the report. iPhone sales are up."), ("Uh, run npm install. npm test comes after that.", "Run npm install. npm test comes after that."),
                            ("Hmm, in vim you type :wq to save.", "In vim you type :wq to save."), ("Hmm?", ""), ("It was, um.", "It was."), ("So, um, we should go.", "So, we should go."),
                            ("um, um, okay.", "Okay."), ("Um... Um... yes.", "Yes."), ("Um. Uh. Right.", "Right."), ("Hmm? Okay.", "Okay."), ("Okay. Hmm? Right.", "Okay. Right.")], "en")
wrong += [(t, "changed") for t in same(hark.unfill, ["Uh huh, that works for me.", "Uh oh, the build is broken.", "Go to hm.com and look for the jacket.", 'She just went "hmm" and walked away.',
                                                    "The HM store and the UM campus."], "en")]
check("unfill: only the spot where a sound was is tidied; “uh huh”, quotes and domains are left alone", not wrong, repr(wrong[:3]))
names = ("Render", "Sketch", "Terraform", "Shortcuts", "Signal", "Llama", "Cursor", "Kubernetes", "Redis", "Postgres")
wrong = [(t, hark.repair(t, names)) for t in same(hark.repair, ["The page rendered correctly in Safari.", "I sketched the layout on paper first.", "We are terraforming the new region now.",
         "Use the keyboard shortcut to switch tabs.", "Type redis-cli ping.", "Open ~/code/terraform/main.tf in the editor.", "The cursor is blinking."], names)]
check("repair: a name with an ending, a path and a command are not misspellings of the name", not wrong, repr(wrong[:3]))
check("repair: a real near miss is still repaired, in any language", hark.repair("The Kubernetis rollout and teraform plan.", names) == "The Kubernetes rollout and Terraform plan."
      and hark.repair("Te voy a llamar con kubernetis.", names) == "Te voy a llamar con Kubernetes.", hark.repair("Te voy a llamar con kubernetis.", names))
wrong = table(hark.breaks, [("Line one. New line. New line. Line two.", "Line one.\n\nLine two."), ("Okay. New line, new paragraph. Hello.", "Okay.\n\n\nHello."),
                            ('He said, "I will be there by noon." New line. Second point.', 'He said, "I will be there by noon."\nSecond point.'), ("iPhone. New line. iPad.", "iPhone.\niPad."),
                            ("First point, next line, second point.", "First point\nSecond point."), ("Here is the summary. Start a new paragraph. The details follow below.", "Here is the summary.\n\nThe details follow below."),
                            ("One. Line break. Two. Skip a line. Three.", "One.\nTwo.\nThree."), ("Go to the next line of the file.", "Go to the next line of the file."), ("Add a line break here.", "Add a line break here."),
                            ("Start a new paragraph about pricing.", "Start a new paragraph about pricing."), ("Items: new line, eggs, new line, milk", "Items:\nEggs\nMilk"),
                            ('He said "wait," new line, then left.', 'He said "wait"\nThen left.')])
check("breaks: two cues in a row, a cue after a closing quote, Wispr's other names for them", not wrong, repr(wrong[:3]))
wrong = [(t, hark.expand(t, d)) for t, d, e in [
    ("We moved everything to the cloud. Code review is tomorrow.", {"cloud code": "Claude Code"}, "We moved everything to the cloud. Code review is tomorrow."),
    ("Sign it with my name please.", {"my name": "Jason Lee", "jason": "JSON"}, "Sign it with Jason Lee please."), ("open cloud code now", {"cloud code": "Claude Code", "code": "program"}, "open Claude Code now"),
    ("I like C++ more than C. Plan C is vitamin C.", {"C++": "C plus plus"}, "I like C plus plus more than C. Plan C is vitamin C."),
    ("The net result: .net is fine.", {".net": ".NET"}, "The net result: .NET is fine."), ("Send it to my email.", {"my email": "jane@work.example", "work": "office"}, "Send it to jane@work.example.")] if hark.expand(t, d) != e]
check("expand: one pass, never across the end of a sentence, marks at a cue's edge count", not wrong, repr(wrong[:3]))
wrong = [(t, s, hark.styled(t, s)) for t, s, e in [
    ("First point.\n", "casual", "First point.\n"), ("Milk.\nEggs.\n", "casual", "Milk.\nEggs.\n"), ("Done.", "casual", "Done"),
    ("I spoke with Dr. Smith about the results.", "very casual", "I spoke with Dr. Smith about the results"), ("We met at 5 p.m. Eastern.", "very casual", "we met at 5 p.m. Eastern"),
    ("Call Mr. Jones. He knows.", "very casual", "call Mr. Jones. he knows"), ("No. The answer is no.", "very casual", "no. the answer is no"),
    ("Wait... What happened?", "very casual", "wait... what happened?"), ("Plan B. The backup.", "very casual", "plan B. the backup")] if hark.styled(t, s) != e]
check("styled: a text that ends in a line break keeps its full stop and the break; a name after an abbreviation keeps its capital", not wrong, repr(wrong[:3]))
wrong = [(b, t, hark.fit(t, at(b, a), False, *s)) for b, a, t, e, *s in [
    ('She said "no." ', "", "The plan works.", "The plan works."), ("- ", "", "The plan works.", "The plan works."), ("1) ", "", "The plan works.", "The plan works."),
    ("Yesterday", "", "IT said the laptop is ready.", " IT said the laptop is ready."), ("Yesterday", "", "Will is joining us.", " Will is joining us."),
    ("Yesterday", "", "A/B testing showed a winner.", " A/B testing showed a winner."), ("We should ", "", "Probably wait until Monday.", "probably wait until Monday."),
    ("I think the report ", "", "Friday works.", "Friday works."), ("and then ", "", "I left.", "I left."), ("We ate, ", "", "And then we left.", "and then we left."),
    ("Sounds good ", "", "We can meet at three.", "We can meet at three.", "casual"), ("We talked about ", "", "Kubernetes today.", "Kubernetes today.", "neutral", ("Kubernetes",)),
    ("I read it in ", "", "The Verge today.", "The Verge today.", "neutral", ("The Verge",)), ("I read it in ", "", "The paper today.", "the paper today.", "neutral", ("The Verge",)),
    ("Tell ", "", "Slack about it.", "Slack about it."), ("We moved it to ", "", "Notion last week.", "Notion last week."), ("In the meeting ", "", "Nobody replied.", "nobody replied."),
    ('He said "yes"', "", "and left.", " and left."), ("the dogs'", "", "bowls are empty.", " bowls are empty."), ("Hi @", "", "John", "John"), ("costs $", "", "50", "50"),
    ("see ", "(below)", "the note", "the note "), ("Then ", " and more", "We talked about pricing, etc.", "we talked about pricing, etc."), ("What", "?", "?", ""), ("He said “", "", "yes", "yes")]
    if hark.fit(t, at(b, a), False, *s) != e]
check("fit: capitals only go where a sentence really continues; spacing after quotes, sigils and before brackets", not wrong, repr(wrong[:4]))
wrong = table(hark.without_enter, [("Do not press enter.", ("Do not press enter.", False)), ("Type your password and press enter.", ("Type your password and press enter.", False)),
                                   ("Should I press enter?", ("Should I press enter?", False)), ("Run it, press enter.", ("Run it.", True)), ("git status press enter", ("git status", True)),
                                   ("Run the tests. Press-enter.", ("Run the tests.", True)), ('He said, "I will be there by noon." Press enter.', ('He said, "I will be there by noon."', True)), ("Press enter.", ("", True))])
check("press enter: not when the words belong to the sentence; also with a hyphen; no second full stop after a quote", not wrong, repr(wrong[:3]))
wrong = table(hark.without_enter, [("The script waits until users press enter.", ("The script waits until users press enter.", False)), ("When it says press enter.", ("When it says press enter.", False)),
                                   ("Submit the form when people press enter.", ("Submit the form when people press enter.", False)), ("Please press enter.", ("", True)), ("Now press enter.", ("", True)),
                                   ("Okay, now press enter.", ("", True)), ("Thanks. Please press enter.", ("Thanks.", True)), ("yes please press enter", ("yes please", True)),
                                   ("Run the tests now, press enter.", ("Run the tests now.", True)), ("run it press enter", ("run it", True)), ("fix this press enter", ("fix this", True)),
                                   ("Type your password. Then press enter.", ("Type your password. Then press enter.", False))])
check("press enter: a subject or a quoting verb before it ties it into the sentence; a lead-in of its own goes with it, a word of the sentence before it stays", not wrong, repr(wrong[:3]))
check("clean: brackets in what was said stay, stage directions go; a collapsed loop keeps its capital", hark.clean("Set items[0] to null and see [1].", 0.5) == "Set items[0] to null and see [1]."
      and hark.clean("[BLANK_AUDIO] Hello (music) there [ Silence ]", 0.5) == "Hello there" and hark.clean("The the the the the cat sat down.", 0.5) == "The cat sat down."
      and hark.clean("[clears throat] So. [Speaking in foreign language]", 0.5) == "So." and hark.clean("- [ ] buy milk, see [link](url) and array[i]", 0.5) == "- [ ] buy milk, see [link](url) and array[i]",
      hark.clean("[BLANK_AUDIO] Hello (music) there [ Silence ]", 0.5))
long_chinese = "今天天气很好。我们去公园散步吧！" * 60
check("pieces: Chinese and Japanese sentence marks are places to cut", "".join(hark.pieces(long_chinese)) == long_chinese and all(part[-1] in "。！" for part in hark.pieces(long_chinese)))

# ------------------------------------------------------------------ which engine hears a dictation
class FakeEngine:
    LANGUAGES = hark.Parakeet.LANGUAGES
    def __init__(self, label, says=""): self.label, self.says, self.calls = label, says, []
    def transcribe(self, pcm, words=()): self.calls.append(tuple(words)); return self.says
real_engines = hark.Parakeet, hark.Whisper
hark.Parakeet = type("FakeParakeet", (FakeEngine,), {"__init__": lambda self, config: FakeEngine.__init__(self, "Parakeet v3")})
hark.Whisper = type("FakeWhisper", (FakeEngine,), {"__init__": lambda self, config: FakeEngine.__init__(self, "Whisper")})
here, nowhere = Path(__file__), SCRATCH / "missing.bin"
def chosen(engine="auto", language="en", parakeet=here, whisper=here):
    try:
        speech = hark.Speech(SimpleNamespace(engine=engine, language=language, parakeet_model=parakeet, model=whisper))
    except RuntimeError as problem:
        return str(problem)
    return speech.label
check("engine: auto → Parakeet with Whisper behind it, for a language Parakeet knows", chosen() == "Parakeet v3 + Whisper" and chosen(language=" DE ") == "Parakeet v3 + Whisper")
check("engine: auto → Whisper alone for other languages and for automatic detection", chosen(language="zh") == "Whisper" and chosen(language="auto") == "Whisper")
check("engine: auto makes do with the one model that is installed", chosen(parakeet=nowhere) == "Whisper" and chosen(whisper=nowhere) == "Parakeet v3")
check("engine: a fixed choice loads only that engine; Parakeet refuses a language it does not know",
      chosen("whisper") == "Whisper" and chosen("parakeet") == "Parakeet v3" and "does not know the language" in chosen("parakeet", "ja"), chosen("parakeet", "ja"))
speech = hark.Speech(SimpleNamespace(engine="auto", language="en", parakeet_model=here, model=here))
speech.thorough.calls.clear(); speech.thorough.says = "Send it."
def heard(says, words=("Hark",)):
    speech.quick.says = says; speech.thorough.calls.clear()
    return speech.transcribe(b"", words), speech.used, speech.thorough.calls
check("engine: a sentence from Parakeet is taken as it is", heard("Please send it to them today.") == ("Please send it to them today.", "Parakeet", []))
check("engine: up to three words → Whisper decides, and gets the dictionary", heard("Send age.") == ("Send it.", "Parakeet, then Whisper", [("Hark",)]) and heard("One two three.")[0] == "Send it."
      and heard("One two three four.")[0] == "One two three four.")
check("engine: nothing from Parakeet, or another alphabet → Whisper decides", heard("")[1] == "Parakeet, then Whisper" and heard("Ну, это другое дело совсем.")[0] == "Send it.")
speech.thorough.says = "Thank you."
check("engine: Parakeet heard nothing and Whisper offers one of its inventions → nothing", heard("")[0] == "" and heard("Yes.")[0] == "Thank you.")
speech.thorough.says = ""
check("engine: Whisper has nothing to add → Parakeet's short answer stands, unless it was in the wrong alphabet", heard("Yes.")[0] == "Yes." and heard("Ну.")[0] == "" and heard("")[0] == "")
speech.thorough.says = "It's up 45% this year, in Q4 of 2020."
check("engine: spelled-out numbers → Whisper is asked how to write them, and nothing else is taken from it",
      heard("It is up forty five percent this year, in Q four of twenty twenty.") == ("It is up 45% this year, in Q4 of 2020.", "Parakeet, numbers as Whisper writes them", [("Hark",)])
      and heard("It is up a lot this year, more than the last one.")[1:] == ("Parakeet", []), repr(heard("It is up forty five percent this year, in Q four of twenty twenty.")))
german = hark.Speech(SimpleNamespace(engine="auto", language="de", parakeet_model=here, model=here)); german.quick.says = "Das sind fifty percent mehr als im letzten Jahr."
check("engine: number words are only looked for in English", german.transcribe(b"") == german.quick.says and german.used == "Parakeet" and len(german.thorough.calls) == 1)  # (the one call is the start-up check)
def broken(*_): raise RuntimeError("parakeet could not load the model")
working = hark.Parakeet; hark.Parakeet = type("BrokenParakeet", (FakeEngine,), {"__init__": broken})
check("engine: a model file that will not load → auto carries on with the other engine; a fixed choice says what is wrong",
      chosen() == "Whisper" and "could not load" in chosen("parakeet") and "could not load" in chosen(whisper=nowhere), f"{chosen()!r} {chosen('parakeet')!r}")
hark.Parakeet = working
speech.thorough.says = "Send it."; steady = speech.quick.transcribe; speech.quick.transcribe = broken
check("engine: Parakeet failing on one dictation → Whisper takes it", (speech.transcribe(b"", ("Hark",)), speech.used) == ("Send it.", "Whisper"))
speech.quick.transcribe = steady; speech.quick.says = "Send age."; steady = speech.thorough.transcribe; speech.thorough.transcribe = broken
check("engine: Whisper failing on the second opinion → what Parakeet heard is kept", (speech.transcribe(b""), speech.used) == ("Send age.", "Parakeet"))
speech.thorough.transcribe = steady
check("digits: number words read the way they are said", all(hark.digits(words.split()) == expected for words, expected in [
    ("twenty twenty six", "2026"), ("six hundred and six", "606"), ("three thirty", "330"), ("four one five five five five zero one two three", "4155550123"),
    ("zero point zero zero one", "0001"), ("ten thousand", "10000"), ("a hundred and twenty", "120"), ("nineteen ninety nine", "1999"), ("one six hundred", "1600"),
    ("two thousand and six", "2006"), ("one hundred twenty three thousand four hundred fifty six", "123456"), ("twenty first", "21"), ("fifteenth", "15"),
    ("nineteen eighties", "1980"), ("four oh five", "405"), ("three point twelve", "312"), ("three point twenty five", "325"), ("twenty five hundred", "2500"),
    ("two million three hundred thousand", "2300000"), ("eighteen sixty two", "1862"), ("twenty eleven", "2011"), ("two thousand twenty", "2020"), ("a million", "1000000"),
    ("one billion", "1000000000"), ("seven forty five", "745"), ("half", None), ("twentieth", "20"), ("one", "1"), ("nineteen hundred", "1900"), ("minus five", None), ("one two five", "125"),
    ("three and four", None), ("twenty and five", None), ("nineteen and twenty", None), ("one billion and forty million", "1040000000")]))
NUMERALS = [  # (Parakeet, Whisper, the result)
    ("It is up forty five percent this year.", "It's up 45% this year.", "It is up 45% this year."),
    ("between twenty and thirty percent", "between 30%", "between twenty and thirty percent"),                    # Whisper dropped words: hands off
    ("about fifty five people came", "about 45 people came", "about fifty five people came"),                       # they heard different numbers
    ("We have sixty four gigabytes of memory.", "We have 64 GB of memory.", "We have 64 gigabytes of memory."),     # the number, not the unit
    ("an eighteen year old woman", "an 18-year-old woman", "an 18-year-old woman"),
    ("it costs six hundred dollars, I think", "it costs $600 I think", "it costs $600, I think"),                   # our comma stays
    ("it costs six hundred dollars", "it costs 600", "it costs 600 dollars"),
    ("at three thirty pm on January fifteenth.", "at 3.30pm on January 15th.", "at 3.30pm on January 15th."),
    ("at seven forty five a.m. from gate B twelve.", "at 7.45 a.m. from gate B-12.", "at 7.45 a.m. from gate B-12."),
    ("one of the two options", "1 of the 2 options", "one of the 2 options"),                                       # “one” alone stays a word
    ("one billion and forty million", "1 billion and 40 million", "1 billion and 40 million"),
    ("I have two cats and three dogs", "I have 3 dogs", "I have two cats and three dogs"),
    ("uh twenty, thirty and forty percent, depending", "20, 30 and 40% depending", "uh 20, 30 and 40%, depending"),
    ("in his early thirties.", "in his early 30s.", "in his early 30s."),
    ("the twentieth century was long", "the 20th-century was long", "the 20th-century was long"),
    ("five stars for that", "5-star for that", "five stars for that"),
    ("minus five degrees outside", "-5° outside", "-5° outside"), ("it was minus five", "it was 5", "it was minus 5"),
    ("a twenty percent increase", "20% increase", "a 20% increase"), ("a hundred and five of them", "105 of them", "105 of them"),
    ("call four one five, five five five, zero one two three now", "call 415-555-0123 now", "call 415-555-0123 now"),
    ("set it to zero point zero zero one.", "set it to 0.001.", "set it to 0.001."), ("nineteen ninety nine a month", "$19.99 a month", "$19.99 a month"),
    ("we need two and a half days", "we need 2.5 days", "we need two and a half days"), ("chapter one covers it", "Chapter 1 covers it", "chapter one covers it"),
    ("more than one six hundred amendments to the twenty eleven draft", "more than 1,600 amendments to the 2011 draft", "more than 1,600 amendments to the 2011 draft"),
    ("ten to fifteen percent", "10-15%", "ten to fifteen percent"), ("ten to fifteen percent", "10 to 15%", "10 to 15%"),
    ("a total of one billion and nine hundred and fifty million zlotys.", "a total of 1,915,000,000 zloty.", "a total of one billion and nine hundred and fifty million zlotys."),
    ("Twenty  people came.", "Something else entirely.", "Twenty  people came."), ("", "5", ""), ("five", "", "five"),
    # the word for Whisper's sign stands behind “million”: it goes, as in “five dollars” / “$5” — never “$300 million dollars”
    ("about three hundred million dollars over like five years or so.", "about $300 million over like five years or so.", "about $300 million over like five years or so."),
    ("It costs two point five million dollars.", "It costs $2.5 million.", "It costs $2.5 million."), ("we have a five million dollar budget", "we have a $5 million budget", "we have a $5 million budget"),
    ("(five billion euros), I think", "(€5 billion) I think", "(€5 billion), I think"), ("it cost two million dollars, three million dollars", "it cost $2 million, $3 million", "it cost $2 million, $3 million"),
    ("five million dollars", "5 million dollars", "5 million dollars"), ("one billion and forty million dollars", "1 billion and $40 million", "1 billion and $40 million"),
    # what Whisper wrote and we did not hear: an ending, a.m./p.m., a minus — hands off
    ("wait thirty seconds", "wait 30s", "wait thirty seconds"), ("the meeting is at three today", "the meeting is at 3pm today", "the meeting is at three today"),
    ("I'm twenty one", "I'm 21st", "I'm twenty one"), ("it was five degrees", "it was -5 degrees", "it was five degrees"),
    ("it was negative five degrees", "it was -5 degrees", "it was -5 degrees"), ("it is point five percent", "it is .5%", "it is .5%"), ("my point: five", "my .5", "my point: .5"),
    # two numbers of ours that only look like one of theirs
    ("I need three and four more days.", "I need 34 more days.", "I need three and four more days."), ("between two and three percent", "between 23%", "between two and three percent"),
    ("about one point five times faster", "about 15 times faster", "about one point five times faster"), ("I counted twenty. Five were missing.", "I counted 25 were missing.", "I counted twenty. Five were missing."),
    ("I need three and four more days.", "I need 3 and 4 more days.", "I need 3 and 4 more days."), ("version two point five point one", "version 2.5.1", "version 2.5.1"),
]
wrong = [(ours, theirs, hark.numerals(ours, theirs)) for ours, theirs, expected in NUMERALS if hark.numerals(ours, theirs) != expected]
check("numerals: only the spelling of a number both engines heard alike is taken from Whisper", not wrong, repr(wrong[:3]))
check("numerals → clean: digits said one by one are not taken for a stuck decoder",
      hark.clean(hark.numerals("Press nine nine nine nine nine to exit.", "Press 9 9 9 9 9 to exit."), 0.5) == "Press 9 9 9 9 9 to exit." and hark.clean("My zip is one one one one one.", 0.5) == "My zip is one one one one one.")
speech.thorough.says = "Send it."
check("misread: Cyrillic or Greek where Latin is expected, and the other way round",
      hark.misread("Окей.", "en") and hark.misread("Ναι, καλά.", "de") and not hark.misread("Café déjà vu.", "fr") and not hark.misread("Привет, как дела?", "ru")
      and hark.misread("Hello there.", "ru") and not hark.misread("Привет, Claude.", "uk") and hark.misread("Hello.", "el") and not hark.misread("Ναι.", "el") and hark.misread("Привет.", "el")
      and not hark.misread("", "ru") and not hark.misread("2026.", "el") and not hark.misread("", "en"))
speech.thorough.says = "Thank you."
check("engine: a quiet “Thank you.” that both models heard is kept; one that only Whisper offers for quiet audio is not",
      heard("Thank you.")[0] == "Thank you." and speech.agreed and hark.clean("Thank you.", 1.0 if speech.agreed else 0.005) == "Thank you."
      and heard("")[0] == "" and not speech.agreed and hark.clean("Thank you.", 0.005) == "")
speech.thorough.says = "Send it."
alone = hark.Speech(SimpleNamespace(engine="parakeet", language="en", parakeet_model=here, model=here)); alone.quick.says = "No."
check("engine: Parakeet alone answers short phrases itself", alone.transcribe(b"") == "No." and alone.used == "Parakeet" and alone.thorough is None)
hark.Parakeet, hark.Whisper = real_engines
whisper, passes = object.__new__(hark.Whisper), []
def rerun(with_hint, plain):
    passes.clear(); whisper.run = lambda pcm, prompt: (passes.append(prompt), with_hint if prompt else plain)[1]
    return whisper.transcribe(bytes(4 * 16000 * 3), ("Kubernetes", "Grafana", "Terraform"))
check("whisper: three names really dictated survive the echo check", rerun("Kubernetes, Grafana, Terraform.", "Kubernetes, Grafana, Terraform.") == "Kubernetes, Grafana, Terraform."
      and passes == ["Kubernetes, Grafana, Terraform.", ""], repr(passes))
check("whisper: the hint read back for unclear audio is replaced by the pass without it", rerun("Kubernetes, Grafana, Terraform.", "Could you grab that for me?") == "Could you grab that for me?")
check("whisper: an ordinary sentence is transcribed once", rerun("We moved Grafana to the new cluster today.", "unused") == "We moved Grafana to the new cluster today." and len(passes) == 1)

# ------------------------------------------------------------------ app wiring with stubs
hark._dictionary = (None, ())
config = hark.load_config(); config.sounds = False; config.mute_while_recording = True
config.insert = "paste"   # what follows was written for pastes, which stay a setting; typed insertion through the whole app: 12m2
config.snippets = {"my calendar link": "https://example.com/cal"}
config.replacements = {"latest version": "newest version"}
real_model = os.environ.get("HARK_TEST_REAL_MODEL") == "1"
if not real_model:
    hark.load_polisher = lambda _config: StandIn()
h = hark.Hark(config)
fake = FakeRecorder(); h.recorder = fake   # (the HUD asks h.hear() for the level, which asks the recorder)
speakers = hark.SPEAKERS = FakeSpeakers()
delivered, copied, place = [], [], {"where": at(), "selection_by_copy": ""}
hark.microphone = lambda: "allowed"
real_locked, hark.locked = hark.locked, lambda: False   # the test must also pass while the screen is locked
real_secure, hark.secure_input = hark.secure_input, lambda: ""   # … and while a password is being typed somewhere
hark.can_control = lambda: True
hark.paste = lambda text, restore, missed=None, whole=None: delivered.append(text)
hark.copy = lambda text: copied.append(text)
hark.frontmost = lambda: SimpleNamespace(**{**vars(place["where"]), "kind": ""})   # (as the real one answers: what has the focus is asked apart, focus_kind)
hark.read_focus = lambda where: None  # the fake `where` already says everything
hark.focus_kind = lambda pid: getattr(place["where"], "kind", "")
hark.read_site = lambda where: None
hark.copy_selection = lambda done: done(place["selection_by_copy"])
held = {"fn": False}
hark.Quartz.CGEventSourceFlagsState = lambda _state: hark.FN if held["fn"] else 0
h.status = hark.status_item("Hark test")  # (under a name of its own: what macOS remembers of hiding it must not reach the real Hark's)
h.status.setVisible_(False)        # the test leaves no trace on screen:
h.hud.panel.setAlphaValue_(0.0)    # the pill is "visible" to AppKit but transparent
h.refresh()
threading.Thread(target=h.run_engine, daemon=True).start()
deadline = time.time() + 120
while (h.engine is None and not h.engine_failed or h.polisher_status == "loading…") and time.time() < deadline: spin(0.1)
check("engine and clean-up model load", h.engine is not None and h.polisher is not None, f"{h.engine_status} | {h.polisher_status}")
check("engine: both models are loaded", h.engine.label == "Parakeet v3 + Whisper large-v3-turbo", h.engine.label)
spoken = h.engine.transcribe(wav_bytes("medium.wav"))
check("engine: a normal dictation is written by Parakeet", spoken == (AUDIO / "medium.txt").read_text().strip() and h.engine.used == "Parakeet", f"{h.engine.used}: {spoken}")
spoken = h.engine.transcribe(wav_bytes("phrase.wav"))
check("engine: a two-word phrase that Parakeet alone mishears comes out right", spoken == "Send it." and h.engine.used == "Parakeet, then Whisper"
      and h.engine.quick.transcribe(wav_bytes("phrase.wav")) != "Send it.", f"{h.engine.used}: {spoken!r}; Parakeet alone: {h.engine.quick.transcribe(wav_bytes('phrase.wav'))!r}")
check("engine: silence and noise give nothing", h.engine.transcribe(wav_bytes("silence.wav")) == "" and h.engine.transcribe(struct.pack("<f", 0.001) * 32000) == "")
menu = NSMenu.alloc().init(); h.fill_menu(menu)
titles = [str(item.title()) for item in menu.itemArray()]
check("menu builds", titles[-1] == "Quit Hark" and "Clean-up" in titles and "Style" in titles, " | ".join(t for t in titles if t))

KEYDOWN, FLAGS = 10, 12
def event(kind, code, flags, at=None):
    at = time.monotonic() if at is None else at
    return SimpleNamespace(type=lambda: kind, keyCode=lambda: code, modifierFlags=lambda: flags, CGEvent=lambda: None, timestamp=lambda: at, isARepeat=lambda: False)
def fn(down, extra=0):
    held["fn"] = down
    h.handle(event(FLAGS, 63, (hark.FN if down else 0) | extra))
def wait_idle(limit=30):
    end = time.time() + limit
    while (h.pending or h.state != "idle") and time.time() < end: spin(0.05)
    spin(0.1)
def calls(kind): return [c for c in h.polisher.calls if c.kind == kind] if not real_model else []

# 1. hold to talk, through clean-up, landing in an empty field
fake.pcm = wav_bytes("medium.wav"); delivered.clear()
fn(True); spin(0.1)
check("hold: recording starts, HUD not yet shown (arm delay)", h.state == "holding" and not h.armed and fake.active)
spin(0.6)
check("hold: armed after delay, HUD visible, speakers muted", h.armed and h.hud.panel.isVisible() and h.hud.view.hud_mode == "recording" and speakers.muted)
t = time.time(); fn(False); wait_idle()
expected = (AUDIO / "medium.txt").read_text().strip()
check("hold: delivered, speakers un-muted", len(delivered) == 1 and not speakers.muted, f"{time.time() - t:.2f} s; got {delivered!r}")
if not real_model:
    check("hold: the clean-up model saw the transcript and its result was inserted", calls("clean")[-1].text == expected and delivered == [expected.replace("Okay, so the", "The") + " "], repr(delivered))
    check("hold: clean-up got style, app and dictionary", (calls("clean")[-1].style, calls("clean")[-1].app, calls("clean")[-1].dictionary) == ("neutral", "Notes", ("Acme", "PyObjC")), repr(vars(calls("clean")[-1])))

# 2. landing mid-sentence in a chat app: leading space, casual style, text before the cursor passed on
place["where"] = at("We could meet", "", app="Slack", bundle="com.tinyspeck.slackmacgap")
fake.pcm = wav_bytes("short.wav"); delivered.clear()
fn(True); spin(0.4); fn(False); wait_idle()
check("context: leading space where the sentence continues", len(delivered) == 1 and delivered[0].startswith(" Can you send me"), repr(delivered))
if not real_model:
    check("context: the style by app reaches the model; the text before the cursor reaches the guard, not the model", (calls("clean")[-1].style, calls("clean")[-1].before) == ("casual", "We could meet"))
    check("replacements still apply after clean-up", "newest version" in delivered[0], repr(delivered))
place["where"] = at()

# 3. clean-up switched off from the menu → plain transcript, and the setting is written down
before_calls = len(calls("clean"))
h.set("cleanup", "none"); delivered.clear(); fake.pcm = wav_bytes("medium.wav")
fn(True); spin(0.4); fn(False); wait_idle()
check("clean-up off: plain transcript inserted", delivered == [expected + " "] and len(calls("clean")) == before_calls, repr(delivered))
check("clean-up off: written to the config file", hark.load_config().cleanup == "none")
h.set("cleanup", "medium"); delivered.clear()
fn(True); spin(0.4); fn(False); wait_idle()
if not real_model:
    check("clean-up medium: the model rewords the dictation", delivered == [expected.upper() + " "] and calls("command")[-1].instruction == hark.REWORD, repr(delivered))
h.set("cleanup", "light")

# 4. hotkey used as a modifier (fn+arrow) → cancelled, nothing delivered
delivered.clear(); fn(True); spin(0.05); h.handle(event(KEYDOWN, 123, hark.FN)); spin(0.05)
check("chord: cancelled silently", h.state == "idle" and not fake.active and not delivered and not h.hud.panel.isVisible())
fn(False); wait_idle()
check("chord: key-up afterwards is ignored", h.state == "idle" and not delivered)

# 5. another modifier joins (fn+⌘) → cancelled; hotkey pressed while ⌘ is held → ignored
fn(True); spin(0.05); h.handle(event(FLAGS, 55, hark.FN | hark.COMMAND)); spin(0.05)
check("modifier chord: cancelled", h.state == "idle" and not fake.active)
fn(False); wait_idle()
h.handle(event(FLAGS, 63, hark.FN | hark.COMMAND)); spin(0.05)
check("hotkey pressed while ⌘ is held: ignored", h.state == "idle" and not fake.active)
held["fn"] = False; h.handle(event(FLAGS, 63, hark.COMMAND)); wait_idle()

# 6. command mode: Control held first, selection known through Accessibility
place["where"] = SimpleNamespace(**{**vars(at()), "selection": "make me loud"})
fake.pcm = wav_bytes("short.wav"); delivered.clear()
h.handle(event(FLAGS, 59, hark.CONTROL)); fn(True, hark.CONTROL); spin(0.4)
check("command: recording in command mode", h.state == "holding" and h.command and h.hud.view.hud_command)
fn(False, hark.CONTROL); h.handle(event(FLAGS, 59, 0)); wait_idle()
if not real_model:
    check("command: instruction and selection reach the model, result replaces the selection with no extra spacing",
          delivered == ["MAKE ME LOUD"] and calls("command")[-1].instruction.startswith("Can you send me") and calls("command")[-1].selection == "make me loud", repr(delivered))

# 7. command mode: hotkey first, then Control; selection only reachable by copying; then no selection at all
place["where"] = at(); place["selection_by_copy"] = "copied text"; delivered.clear()
fn(True); spin(0.1); h.handle(event(FLAGS, 59, hark.FN | hark.CONTROL)); spin(0.3)
check("command: Control after the hotkey switches to command mode instead of cancelling", h.state == "holding" and h.command)
fn(False, hark.CONTROL); wait_idle()
if not real_model:
    check("command: falls back to copying the selection", delivered == ["COPIED TEXT"], repr(delivered))
place["selection_by_copy"] = ""; delivered.clear()
fn(True, hark.CONTROL); spin(0.4); fn(False, hark.CONTROL); wait_idle()
if not real_model:
    check("command: with nothing selected the request is answered", len(delivered) == 1 and delivered[0].startswith("[answer to: Can you send me"), repr(delivered))
delivered.clear(); fn(True); spin(0.4); fn(False); wait_idle()
check("after a command: plain dictation works", len(delivered) == 1 and delivered[0].startswith("Can you send me") and not h.command, repr(delivered))

# 8. single tap → nothing; double-tap → hands-free; tap again → delivered
delivered.clear(); fake.pcm = wav_bytes("short.wav")
fn(True); spin(0.08); fn(False); spin(0.6)
check("tap: nothing happens", h.state == "idle" and not delivered and not fake.active)
fn(True); spin(0.08); fn(False); spin(0.1); fn(True); spin(0.05)
check("double-tap: hands-free starts and HUD shows at once", h.state == "latched" and h.armed and fake.active)
fn(False); spin(1.0)
check("double-tap: stays recording after release (watchdog leaves it alone)", h.state == "latched" and fake.active)
h.handle(event(KEYDOWN, 0, 0)); spin(0.05)
check("hands-free: ordinary keys do not cancel", h.state == "latched")
fn(True); spin(0.05)
check("hands-free: next press finishes", h.state == "idle")
fn(False); wait_idle()
check("hands-free: transcript delivered", len(delivered) == 1 and delivered[0].startswith("Can you send me the newest version"), repr(delivered))

# 8b. hands-free ended from the menu (a password field keeps key events from us)
delivered.clear()
fn(True); spin(0.08); fn(False); spin(0.1); fn(True); spin(0.05); fn(False); spin(0.3)
menu = NSMenu.alloc().init(); h.fill_menu(menu)
items = {str(item.title()): item.tag() for item in menu.itemArray()}
check("menu while recording: offers Finish and Cancel", "Finish Recording" in items and "Cancel Recording" in items)
h.actions[items["Finish Recording"]](); wait_idle()
check("menu: Finish Recording delivers the dictation", h.state == "idle" and len(delivered) == 1, repr(delivered))
menu = NSMenu.alloc().init(); h.fill_menu(menu)
check("menu at rest: no Finish or Cancel", "Finish Recording" not in [str(item.title()) for item in menu.itemArray()])

# 9. hands-free cancelled with Esc
delivered.clear()
fn(True); spin(0.08); fn(False); spin(0.1); fn(True); spin(0.05); fn(False); spin(0.4)
check("hands-free: speakers muted while latched", speakers.muted)
h.handle(event(KEYDOWN, 53, 0)); wait_idle()
check("hands-free: Esc cancels and un-mutes", h.state == "idle" and not delivered and not fake.active and not speakers.muted)

# 9b. the tail after the key comes up: skipped only when the level meter heard the speaker stop a while before
def metered(*levels, step=1 / 30):   # readings one after the other, the last of them one step before the moment 10.0
    return [(10.0 - step * (len(levels) - n), level) for n, level in enumerate(levels)]
def near(value, wanted): return value is not None and abs(value - wanted) < 0.001
check("hushed: the time since the last sound; nothing known when nobody was heard; quiet is under −45 dB and 20 dB under the loudest",
      near(hark.hushed(metered(*[-20.0] * 5, *[-60.0] * 12), -20.0, 10.0), 0.4) and near(hark.hushed(metered(*[-60.0] * 12), -20.0, 10.0), 0.4)
      and hark.hushed(metered(*[-60.0] * 12, -20.0), -20.0, 10.0) == 0.0 and hark.hushed(metered(*[-60.0] * 12), -36.0, 10.0) is None and hark.hushed([], -160.0, 10.0) is None
      and hark.hushed(metered(*[-44.0] * 12), -20.0, 10.0) == 0.0 and near(hark.hushed(metered(*[-46.0] * 12), -20.0, 10.0), 0.4)
      and hark.hushed(metered(*[-47.0] * 12), -30.0, 10.0) == 0.0 and near(hark.hushed(metered(*[-51.0] * 12), -30.0, 10.0), 0.4),
      repr([hark.hushed(metered(*[-20.0] * 5, *[-60.0] * 12), -20.0, 10.0), hark.hushed(metered(*[-47.0] * 12), -30.0, 10.0)]))
check("hushed: too few readings say little — none at all, old ones, or a hole in them: counted only as far back as they are close together",
      hark.hushed([], -20.0, 10.0) == 0.0 and near(hark.hushed(metered(-60.0, -60.0), -20.0, 10.0), 2 / 30) and hark.hushed(metered(*[-60.0] * 12), -20.0, 10.2) == 0.0
      and near(hark.hushed([(9.5, -60.0), (9.53, -60.0), (9.56, -60.0), (9.94, -60.0), (9.97, -60.0)], -20.0, 10.0), 0.06),
      repr([hark.hushed(metered(-60.0, -60.0), -20.0, 10.0), hark.hushed([(9.5, -60.0), (9.53, -60.0), (9.56, -60.0), (9.94, -60.0), (9.97, -60.0)], -20.0, 10.0)]))
real_log, said = hark.log, []
hark.log = said.append
fake.pcm = wav_bytes("short.wav")
def dictate(*levels, hands_free=False, during=None):
    """One dictation while the meter reads each (dBFS, seconds) in turn: the tail its recording got, and its line in the log."""
    said.clear(); delivered.clear(); fake.tails.clear()
    if hands_free: fn(True); spin(0.08); fn(False); spin(0.1)
    fn(True)
    if hands_free: spin(0.05); fn(False)
    for level, seconds in levels:
        fake.loudness = level; spin(seconds)
        if during: during()
    if hands_free: fn(True)
    fn(False); wait_idle(); fake.loudness = -30.0
    return fake.tails[-1], next((line for line in said if line.startswith("dictation:")), "")
tail, line = dictate((-20.0, 0.7), (-60.0, 0.5))
check("tail: the speaker had stopped half a second before the key came up → no tail, and the dictation arrives as ever",
      tail == 0 and len(delivered) == 1 and delivered[0].startswith("Can you send me"), f"tail {tail}; {delivered!r}")
check("tail: the log line says how long it had been quiet and that the tail was skipped — numbers, none of the words",
      re.search(r"; quiet 0\.[45]\d s before the end, tail skipped$", line) is not None and "Can you" not in line, line)
tail, line = dictate((-20.0, 1.0))
check("tail: speech up to the release → the tail, as ever", tail == h.TAIL and line.endswith("; quiet 0.00 s before the end, tail kept"), f"tail {tail}; {line}")
tail, line = dictate((-20.0, 0.7), (-60.0, 0.2))
check("tail: quiet for a moment only → the tail", tail == h.TAIL and re.search(r"; quiet 0\.[12]\d s before the end, tail kept$", line) is not None, f"tail {tail}; {line}")
tail, line = dictate((-20.0, 0.3), (-60.0, 0.25))
check("tail: a short press, too few readings to tell → the tail", tail == h.TAIL and line.endswith("tail kept"), f"tail {tail}; {line}")
tail, line = dictate((-38.0, 1.2))
check("tail: a steady noise that nobody was heard above → the tail, and nothing is said about quiet", tail == h.TAIL and line.endswith("; quiet not known before the end, tail kept"), f"tail {tail}; {line}")
noisy, soft = dictate((-20.0, 0.7), (-40.0, 0.5)), dictate((-30.0, 0.7), (-47.0, 0.5))
check("tail: a room that stays noisy after the last word, or one not far enough under a soft voice → the tail",
      noisy[0] == soft[0] == h.TAIL and noisy[1].endswith("; quiet 0.00 s before the end, tail kept") and soft[1].endswith("; quiet 0.00 s before the end, tail kept"), repr((noisy, soft)))
tail, line = dictate((-20.0, 0.7), (-60.0, 0.5), during=lambda: h.flash("Less than a minute left"))
check("tail: the pill showed a note, so the meter was not read at the end → the tail", tail == h.TAIL and line.endswith("; quiet 0.00 s before the end, tail kept"), f"tail {tail}; {line}")
h.note = None; h.refresh()
tail, line = dictate((-20.0, 0.7), (-60.0, 0.5), hands_free=True)
check("tail: hands-free ends with a tap, and keeps its tail however quiet it was",
      tail == h.TAIL and len(delivered) == 1 and re.search(r"; quiet 0\.[45]\d s before the end, tail kept$", line) is not None, f"tail {tail}; {line}")
said.clear(); fake.tails.clear(); fn(True, hark.CONTROL); fake.loudness = -20.0; spin(0.7); fake.loudness = -60.0; spin(0.5); fn(False, hark.CONTROL); wait_idle(); fake.loudness = -30.0
check("tail: a command keeps its tail however quiet it was (its ⌘C waits for the modifier to come up, and the tail is part of that time)",
      fake.tails[-1:] == [h.TAIL] and any(line.startswith("command:") and line.endswith("tail kept") for line in said), f"tails {fake.tails}; {said}")
# … and what the tail used to give time for is still waited for: the cursor's surroundings, the page's address
ticks, sites, real_style = [], [], hark.style_for
def slow_focus(where, wait=0.1):
    before = h.hud.view.hud_tick; time.sleep(wait); ticks.append(h.hud.view.hud_tick - before)
    where.before = "We could meet"
def slow_site(where): time.sleep(0.03); where.site = "app.slack.com"
hark.read_focus, hark.read_site = slow_focus, slow_site
hark.style_for = lambda config, where: (sites.append(getattr(where, "site", "")), real_style(config, where))[1]
tail, line = dictate((-20.0, 0.7), (-60.0, 0.5))
check("tail skipped: the cursor's surroundings are still waited for (the main thread free meanwhile), and the page's address",
      tail == 0 and len(delivered) == 1 and delivered[0].startswith(" Can you send me") and ticks[-1] >= 2 and sites[0] == "app.slack.com", f"tail {tail}; {delivered!r}; ticks {ticks}; sites {sites}")
hark.read_focus = lambda where: slow_focus(where, 0.3)
tail, line = dictate((-20.0, 0.7), (-60.0, 0.5))
check("tail skipped: surroundings that take longer to read than the tail are waited for as before", tail == 0 and len(delivered) == 1 and delivered[0].startswith(" Can you send me"), f"tail {tail}; {delivered!r}")
hark.read_focus, hark.read_site, hark.style_for, hark.log = (lambda where: None), (lambda where: None), real_style, real_log

# 10. missed key-up: watchdog notices the key is no longer down
delivered.clear(); fake.pcm = wav_bytes("short.wav")
fn(True); spin(0.4); held["fn"] = False; spin(0.6); wait_idle()
check("watchdog: recording ends when the key is physically up", h.state == "idle" and len(delivered) == 1, repr(delivered))

# 11. silence → no paste
delivered.clear(); fake.pcm = bytes(4 * 16000 * 2)
fn(True); spin(0.5); fn(False); wait_idle()
check("silence: a microphone that delivers nothing at all is named as the problem", not delivered and h.note and h.note[0].startswith("The microphone is silent"), repr(h.note))
delivered.clear(); fake.pcm = struct.pack("<f", 0.001) * (16000 * 2)
fn(True); spin(0.5); fn(False); wait_idle()
check("silence: a quiet room → nothing delivered, “No speech heard”", not delivered and h.note and h.note[0] == "No speech heard", repr(h.note))
loud = wav_bytes("short.wav")
delivered.clear(); fake.pcm = loud
fn(True); spin(0.5); fn(False); wait_idle()
usual, faint = list(delivered), array("f")
faint.frombytes(loud)
gain = 0.002 / hark.loudest(loud)
delivered.clear(); fake.pcm = array("f", (sample * gain for sample in faint)).tobytes()
fn(True); spin(0.5); fn(False); wait_idle()
check("quiet input: speech at a hundredth of the usual level is transcribed like the same speech at full level", bool(usual) and delivered == usual, repr((usual, delivered, gain)))

# 11b. the keys around a double-tap
delivered.clear(); fake.pcm = wav_bytes("short.wav")
now = time.monotonic()
held["fn"] = True; h.handle(event(FLAGS, 63, hark.FN, now)); held["fn"] = False; h.handle(event(FLAGS, 63, 0, now + 0.08))
held["fn"] = True; h.handle(event(FLAGS, 63, hark.FN, now + 0.09)); spin(0.05)
check("double-tap: a bounce of the key (down again within 15 ms) is a plain press, not hands-free", h.state == "holding")
held["fn"] = False; h.handle(event(FLAGS, 63, 0, now + 0.12)); spin(0.5)
check("double-tap: … and its release ends it as a tap", h.state == "idle" and not delivered and not fake.active)
fn(True); spin(0.08); fn(False); spin(0.05); h.handle(event(KEYDOWN, 0, 0)); spin(0.05); fn(True); spin(0.05)
check("double-tap: a key typed between the two taps → an ordinary hold, not hands-free", h.state == "holding")
h.handle(event(KEYDOWN, 53, 0)); fn(False); wait_idle()
now = time.monotonic()
held["fn"] = True; h.handle(event(FLAGS, 63, hark.FN, now)); held["fn"] = False; h.handle(event(FLAGS, 63, 0, now + 0.08))
held["fn"] = True; h.handle(event(FLAGS, 63, hark.FN, now + 0.6)); spin(0.05)
check("double-tap: the second tap too late → an ordinary hold", h.state == "holding")
h.handle(event(KEYDOWN, 53, 0)); fn(False); wait_idle()

now = time.monotonic()
held["fn"] = True; h.handle(event(FLAGS, 63, hark.FN, now)); held["fn"] = False; h.handle(event(FLAGS, 63, 0, now + 0.07))
held["fn"] = True; h.handle(event(FLAGS, 63, hark.FN, now + 0.095)); spin(0.05)
check("double-tap: a brisk one (25 ms between the taps) starts hands-free", h.state == "latched")
h.handle(event(KEYDOWN, 53, 0)); held["fn"] = False; h.handle(event(FLAGS, 63, 0)); wait_idle()

# 11b2. the lock screen, and the first dictation after a pause
hark.locked = lambda: True
fn(True); spin(0.3)
check("locked screen: the hotkey starts nothing", h.state == "idle" and not fake.active)
fn(False); wait_idle(); hark.locked = lambda: False
check("locked() and secure_input() answer for the real session", isinstance(real_locked(), bool) and isinstance(real_secure(), str), f"locked={real_locked()} secure input held by {real_secure()!r}")
warmed = []; real_warm = h.engine.warm; h.engine.warm = lambda: (warmed.append(time.monotonic()), real_warm())
delivered.clear(); fake.pcm = wav_bytes("short.wav")
fn(True); spin(0.4); fn(False); wait_idle()
check("warm-up: not while the models are in use", not warmed and len(delivered) == 1)
h.rested = hark.uptime() - 600; delivered.clear()
fn(True); spin(0.4); fn(False); wait_idle()
check("warm-up: after a pause the models are run once at key-down, before the dictation", len(warmed) == 1 and len(delivered) == 1 and hark.uptime() - h.rested < 30, repr(warmed))
h.engine.warm = real_warm

# 11c. Esc early throws the recording away; Esc on a long one stops it and keeps the text
delivered.clear(); h.recent.clear(); fake.pcm = wav_bytes("short.wav")
fn(True); spin(0.4); h.handle(event(KEYDOWN, 53, 0)); fn(False); wait_idle()
check("Esc: a short recording is discarded", h.state == "idle" and not delivered and not h.recent)
fn(True); spin(0.4); h.handle(event(KEYDOWN, 53, 0, time.monotonic() + hark.Hark.KEEP)); spin(0.05)
check("Esc: after ten seconds the recording stops instead", h.state == "idle" and h.note and h.note[0].startswith("Stopped"), repr(h.note))
fn(False); wait_idle()
check("Esc: … its text is kept under Recent and nothing is pasted", not delivered and len(h.recent) == 1 and h.recent[0].text.startswith("Can you send me"), repr((delivered, [r.text for r in h.recent])))

# 11c2. Esc by reflex can be undone for a minute; Esc while the text is being worked on keeps it out of the app
delivered.clear(); h.recent.clear(); fake.pcm = wav_bytes("short.wav")
fn(True); spin(0.4); h.handle(event(KEYDOWN, 53, 0)); fn(False); wait_idle()
menu = NSMenu.alloc().init(); h.fill_menu(menu)
check("Esc: the cancelled audio waits, and the menu offers to bring it back", h.dropped and "Recover Cancelled Dictation" in [str(i.title()) for i in menu.itemArray()] and h.note[0].startswith("Cancelled"), repr(h.note))
h.recover(); wait_idle()
check("Esc: Recover Cancelled Dictation transcribes it after all", len(delivered) == 1 and delivered[0].startswith("Can you send me") and h.dropped is None, repr(delivered))
fn(True); spin(0.4); h.handle(event(KEYDOWN, 53, 0)); fn(False); wait_idle(); fn(True); spin(0.1)
check("Esc: the next recording lets go of the cancelled audio", h.dropped is None); fn(False); wait_idle(); h.last_tap = 0.0  # (that was a tap: not the first half of a double-tap)
delivered.clear(); h.recent.clear(); fn(True); spin(0.4); fn(False); spin(0.05)
check("Esc while working: there is something in flight", h.pending == 1 and h.state == "idle")
h.handle(event(KEYDOWN, 53, 0)); wait_idle()
check("Esc while working: the text is kept under Recent and not pasted", not delivered and len(h.recent) == 1 and h.note[0].startswith("Cancelled"), repr((delivered, h.note)))
delivered.clear(); fn(True); spin(0.4); fn(False); wait_idle()
check("Esc while working: the dictation after it is pasted as usual", len(delivered) == 1, repr(delivered))

# 11c3. Control brushed late in a hold means nothing; without the clean-up model a command says so at once
delivered.clear(); fn(True); spin(0.3)
h.handle(event(FLAGS, 59, hark.FN | hark.CONTROL, time.monotonic() + hark.Hark.CHORD)); h.handle(event(FLAGS, 59, hark.FN))
check("Control touched after the first second of a hold does not turn it into a command", h.state == "holding" and not h.command)
fn(False); wait_idle()
check("… and the dictation is delivered", len(delivered) == 1 and delivered[0].startswith("Can you send me"), repr(delivered))
kept, h.polisher = h.polisher, None
delivered.clear(); fn(True, hark.CONTROL); spin(0.5)
check("command without the clean-up model: nothing is recorded, and the note says why", h.state == "idle" and not fake.active and h.note[0].startswith("Commands need"), repr(h.note))
fn(False, hark.CONTROL); wait_idle()
fn(True); spin(0.1); h.handle(event(FLAGS, 59, hark.FN | hark.CONTROL)); spin(0.5)
check("… the same when Control joins a hold in its first second", h.state == "idle" and not fake.active and h.note[0].startswith("Commands need"), repr(h.note))
fn(False); wait_idle(); h.note = None
fn(True); spin(0.35); h.handle(event(FLAGS, 59, hark.FN | hark.CONTROL)); spin(0.05); h.handle(event(FLAGS, 59, hark.FN)); spin(0.6)
check("… and when Control is only brushed: the dictation is over, and the note still says why", h.state == "idle" and not fake.active and h.note is not None and h.note[0].startswith("Commands need"), repr(h.note))
fn(False); wait_idle(); h.note = None; starts = fake.starts
h.handle(event(FLAGS, 59, hark.CONTROL)); fn(True, hark.CONTROL); spin(0.03); h.handle(event(KEYDOWN, 123, hark.FN | hark.CONTROL)); spin(0.03); fn(False, hark.CONTROL); h.handle(event(FLAGS, 59, 0)); spin(0.6)
check("without the clean-up model, ⌃ 🌐 ← (the system's window shortcut) brings no note and no recording", h.note is None and fake.starts == starts and h.state == "idle", repr(h.note))
fn(True); spin(0.03); h.handle(event(FLAGS, 59, hark.FN | hark.CONTROL)); spin(0.03); h.handle(event(KEYDOWN, 123, hark.FN | hark.CONTROL)); spin(0.03); h.handle(event(FLAGS, 59, hark.FN)); fn(False); spin(0.6)
check("… nor 🌐 ⌃ ←", h.note is None and h.state == "idle" and not fake.active, repr(h.note))
h.handle(event(FLAGS, 59, hark.CONTROL)); fn(True, hark.CONTROL); spin(0.03); fn(False, hark.CONTROL); h.handle(event(FLAGS, 59, 0)); spin(0.05); fn(True); spin(0.5)
check("… and the note is not shown over a dictation begun right after", h.state == "holding" and h.note is None, repr(h.note))
h.cancel("test"); fn(False)
wait_idle(); h.last_tap = 0.0; h.polisher = kept

# 11c4. the one-minute warning comes once, and can be read
sounds, config.sounds, real_play = [], True, hark.play
hark.play = lambda name: sounds.append(name)
fn(True); spin(0.4); sounds.clear(); h.started = time.monotonic() - hark.Hark.LIMIT + 50
for _ in range(4): h.check_still_recording(); spin(0.05)
check("limit: one warning, shown over the recording pill", sounds.count("Tink") == 1 and h.state == "holding" and h.hud.view.hud_mode == "note" and h.note[0] == "Less than a minute left", repr((sounds, h.hud.view.hud_mode)))
h.handle(event(KEYDOWN, 53, 0)); fn(False); wait_idle(); h.dropped = None
config.sounds, hark.play = False, real_play
check("notes last long enough to be read", (h.flash("The microphone is silent — muted, or the wrong input?"), h.note[1] - time.monotonic() > 3.0)[1] and (h.flash("Cancelled"), h.note[1] - time.monotonic() < 1.6)[1])

# 11d. a shortcut's modifier still held when the text is ready: ⌘V waits for it to come up
delivered.clear(); real_flags = hark.Quartz.CGEventSourceFlagsState; down = {"mask": hark.SHIFT}
hark.Quartz.CGEventSourceFlagsState = lambda state: down["mask"] if state == hark.Quartz.kCGEventSourceStateHIDSystemState else (hark.FN if held["fn"] else 0)
h.insert("held back "); spin(0.2)
check("insert: waits while ⇧, ⌃, ⌥ or ⌘ is physically down", not delivered and len(h.outbox) == 1)
down["mask"] = 0; spin(0.15)
check("insert: … and goes as soon as it is up", delivered == ["held back "] and not h.outbox, repr(delivered))
delivered.clear(); down["mask"] = hark.CONTROL; h.insert("not for ever "); spin(0.9)
check("insert: a key that stays down delays the text by 0.6 s at most", delivered == ["not for ever "], repr(delivered))
hark.Quartz.CGEventSourceFlagsState = real_flags

# 12. two dictations back to back arrive in order
delivered.clear(); first, second = wav_bytes("medium.wav"), wav_bytes("short.wav")
fake.pcm = first; fn(True); spin(0.4); fn(False); spin(0.02)
fake.pcm = second; fn(True); spin(0.4); fn(False); wait_idle()
check("back-to-back: both delivered in order", len(delivered) == 2 and "plan for today" in delivered[0] and delivered[1].startswith("Can you"), repr([d[:24] for d in delivered]))

# 12b. our own ⌘V comes back through the key monitor while the next chunk is being held: not a reason to cancel
own = NSEvent.eventWithCGEvent_(hark.Quartz.CGEventCreateKeyboardEvent(hark.EVENTS, 9, True))  # built like press() does, never posted
delivered.clear(); fake.pcm = second
fn(True); spin(0.3); h.monitored(own); spin(0.05)
check("echo: our own key event does not cancel a hold", h.state == "holding" and fake.active)
h.monitored(event(KEYDOWN, 9, 0)); spin(0.05)
check("echo: the same key from the keyboard does", h.state == "idle" and not fake.active)
fn(False); wait_idle()

# 12c. the 🌐 key's own event during a hold is not "another key"
fake.pcm = second; delivered.clear()
fn(True); spin(0.3); h.handle(event(KEYDOWN, 179, hark.FN)); spin(0.05)
check("globe key event: does not cancel a hold", h.state == "holding")
fn(False); wait_idle()
check("globe key event: the dictation is delivered", len(delivered) == 1, repr(delivered))

# 12d. a slow microphone (Bluetooth): no "speak now" cue until it is really open
fake.outcomes = [(0.6, None)]; delivered.clear()
fn(True); spin(0.4)
check("slow microphone: no “recording” HUD while it is still opening", h.state == "holding" and not h.armed and not (h.hud.panel.isVisible() and h.hud.view.hud_mode == "recording"))
spin(0.4)
check("slow microphone: HUD once it is open", h.armed and h.hud.view.hud_mode == "recording")
fn(False); wait_idle()
check("slow microphone: delivered", len(delivered) == 1, repr(delivered))

# 12e. the microphone fails: while the key is held, after it was released, and late into the next press
fake.outcomes = [(0.1, RuntimeError("no input device"))]
fn(True); spin(0.3)
check("microphone fails during the hold: recording abandoned, said so", h.state == "idle" and h.note[0] == "Microphone unavailable", repr(h.note))
fn(False); wait_idle(); spin(1.6)
fake.outcomes = [(0.5, RuntimeError("no input device"))]
fn(True); spin(0.3); fn(False); wait_idle(); spin(0.3)
check("microphone fails, noticed after release: says so instead of “No speech heard”", h.note[0] == "Microphone unavailable" and h.state == "idle", repr(h.note))
spin(1.6)
fake.outcomes = [(0.3, RuntimeError("no input device"))]
fn(True); spin(0.08); fn(False); spin(0.1); fn(True); spin(0.05); fn(False); spin(0.4)   # tap (fails late), then double-tap into hands-free
check("a late failure of an earlier press does not end the next recording", h.state == "latched" and fake.active)
h.handle(event(KEYDOWN, 53, 0)); wait_idle()

# 12f. the speech engine failed to load: say so at key-down, never open the microphone
starts = fake.starts; h.engine_failed = True
fn(True); spin(0.1)
check("engine failed: no recording, said so at once", h.state == "idle" and fake.starts == starts and h.note[0] == "Speech engine unavailable", repr(h.note))
fn(False); h.engine_failed = False; wait_idle(); spin(1.6)

# 12g. the screen locks during hands-free: the recording ends, the text is kept but not pasted
delivered.clear(); fake.pcm = second; newest = h.recent[0] if h.recent else None
fn(True); spin(0.08); fn(False); spin(0.1); fn(True); spin(0.05); fn(False); spin(0.4)
h.went_away(); wait_idle()
check("lock or sleep: recording ended, nothing pasted, text kept under Recent", h.state == "idle" and not fake.active and not delivered
      and h.recent[0].text.startswith("Can you send me") and not speakers.muted, repr([entry.text for entry in h.recent][:2]))
delivered.clear(); fn(True); spin(0.4); fn(False); wait_idle()
check("lock or sleep: the next dictation is pasted as usual", len(delivered) == 1, repr(delivered))

# 12h. Wispr's rule: another key only cancels in the first second of a hold; Esc always does
fake.pcm = second; delivered.clear()
fn(True); spin(1.2); h.handle(event(KEYDOWN, 0, hark.FN)); h.handle(event(FLAGS, 56, hark.FN | hark.SHIFT)); spin(0.05)
check("a key or modifier after the first second does not cancel", h.state == "holding" and fake.active)
fn(False); wait_idle()
check("…and the dictation is delivered", len(delivered) == 1, repr(delivered))
delivered.clear(); fn(True); spin(1.2); h.handle(event(KEYDOWN, 53, hark.FN)); spin(0.05)
check("Esc cancels a hold at any time", h.state == "idle" and not fake.active)
fn(False); wait_idle(); spin(1.6)
check("…and nothing is delivered", not delivered)

# 12i. "press enter" at the end of a dictation
def spoken(sentence):
    aiff = SCRATCH / "say.aiff"
    subprocess.run(["/usr/bin/say", "-o", str(aiff), sentence], check=True)
    with tempfile.TemporaryDirectory() as folder:
        out = Path(folder) / "say.wav"
        subprocess.run(["/usr/bin/afconvert", "-f", "WAVE", "-d", "LEF32@16000", "-c", "1", str(aiff), str(out)], check=True)
        return hark.read_wav(out)
ending = spoken("Please run the tests again. Press enter.")
delivered.clear(); pressed.clear(); fake.pcm = ending
fn(True); spin(0.4); fn(False); wait_idle(); spin(0.3)
check("press enter: off by default → the words are just text", len(delivered) == 1 and "enter" in delivered[0].lower() and 36 not in pressed, repr(delivered))
config.press_enter = True; delivered.clear(); pressed.clear()
fn(True); spin(0.4); fn(False); wait_idle(); spin(0.3)
check("press enter: switched on → the phrase is removed and Return follows the paste", delivered == ["Please run the tests again. "] and pressed == [36], f"{delivered!r} {pressed!r}")
delivered.clear(); pressed.clear(); fake.pcm = spoken("Press enter.")
fn(True); spin(0.4); fn(False); wait_idle(); spin(0.2)
check("press enter: said alone → just Return", not delivered and pressed == [36] and (not h.note or h.note[1] < time.monotonic() or h.note[0] != "No speech heard"), f"{delivered!r} {pressed!r} {h.note!r}")
config.press_enter = False; pressed.clear()

# 12j. a stored transform on the selection, from the menu (no speaking)
menu = NSMenu.alloc().init(); h.fill_menu(menu)
transforms = next(item.submenu() for item in menu.itemArray() if str(item.title()) == "Transform Selection")
polish = next(item for item in transforms.itemArray() if str(item.title()) == "Polish")
place["where"] = SimpleNamespace(**{**vars(at()), "selection": "tidy me"}); delivered.clear()
h.actions[polish.tag()](); wait_idle()
if not real_model:
    check("transform: the stored instruction is applied to the selection", delivered == ["TIDY ME"] and calls("command")[-1].instruction.startswith("Rewrite this") and calls("command")[-1].selection == "tidy me", repr(delivered))
place["where"] = at(); place["selection_by_copy"] = ""; delivered.clear()
h.actions[polish.tag()](); wait_idle()
check("transform: nothing selected → says so, pastes nothing", not delivered and h.note[0] == "Select some text first" and h.pending == 0, repr(h.note))
spin(1.6)

# 12k. the menu: paste the last transcript again, the text as heard, add the selection to the dictionary
fake.pcm = wav_bytes("medium.wav"); delivered.clear(); fn(True); spin(0.4); fn(False); wait_idle()
menu = NSMenu.alloc().init(); h.fill_menu(menu)
items = {str(item.title()): item.tag() for item in menu.itemArray()}
delivered.clear(); h.actions[items["Insert Last Transcript"]](); spin(0.3)
check("menu: Insert Last Transcript", delivered == [h.recent[0].text], repr(delivered))
if not real_model:
    copied.clear(); h.actions[items["Copy Last As Heard"]]()
    check("menu: Copy Last As Heard gives the text from before the clean-up", copied == [expected] and h.recent[0].text != expected, repr(copied))
place["where"] = SimpleNamespace(**{**vars(at()), "selection": " Zotero "})
h.actions[items["Add Selection to Dictionary"]](); spin(0.1)
check("menu: Add Selection to Dictionary", "Zotero" in hark.dictionary(config) and h.note[0] == "Added “Zotero”", repr(h.note))
place["where"] = at(); spin(1.6)

# 12k2. insertions go in one at a time, in order: each waits until the app in front has taken the one before
spin(0.4); stamps = []
real_fake_paste, real_landed = hark.paste, hark.landed
hark.paste = lambda text, restore, missed=None, whole=None: stamps.append((text, time.monotonic()))
hark.landed = lambda: time.monotonic() - max([at for what, at in stamps if isinstance(what, str)], default=0) >= 0.3   # the app needs 0.3 s per paste
hark.press = lambda code, flags: stamps.append((code, time.monotonic()))
h.insert("one "); h.insert("two ", enter=True); h.insert("three "); spin(1.3)
gaps = [round(later[1] - earlier[1], 2) for earlier, later in zip(stamps, stamps[1:])]
check("insert: back-to-back insertions keep their order and wait for each other", [s[0] for s in stamps] == ["one ", "two ", 36, "three "] and gaps[0] >= 0.29 and gaps[1] >= 0.29 and gaps[2] < 0.1
      and not h.outbox and h.pumping is None, f"{[s[0] for s in stamps]!r} gaps {gaps!r}")
stamps.clear(); hark.landed = lambda: not stamps                  # the app never takes the first paste
h.insert("part one. part two. ", enter=True); h.insert("three "); spin(0.3)
check("insert: nothing further is sent while a paste has not been taken", [s[0] for s in stamps] == ["part one. part two. "] and len(h.outbox) == 2)
h.missed(); spin(0.2)
check("insert: a paste that went nowhere → the rest is dropped, Return is never pressed on its own", [s[0] for s in stamps] == ["part one. part two. "] and not h.outbox and h.pumping is None
      and h.note[0].startswith("Not pasted"), repr(h.note))
hark.paste, hark.landed = real_fake_paste, real_landed
hark.press = lambda code, flags: pressed.append(code); pressed.clear(); spin(1.6)

# 12k3. a long dictation into a terminal goes in as several pastes (an agent's command line would fold one big paste away)
place["where"] = at(known=False, app="iTerm2", bundle="com.googlecode.iterm2"); delivered.clear()
def landed(text):
    take = h.take(False); take.where = hark.frontmost(); h.deliver(text, take, 60.0)
landed(essay); spin(2.0)
check("terminal: a long text is inserted in parts, in order, complete", len(delivered) > 1 and "".join(delivered) == essay + " " and all(len(part) <= 700 for part in delivered), repr([len(part) for part in delivered]))
place["where"] = at(); delivered.clear()
landed(essay); spin(0.5)
check("elsewhere: the same text is one paste", delivered == [essay + " "], repr([len(part) for part in delivered]))
h.recent.popleft(); h.recent.popleft(); delivered.clear()

# 12l. history is kept only on request
check("history: nothing is written by default", not (hark.STATE / "history.jsonl").exists())
config.history = True; delivered.clear(); fake.pcm = second; fn(True); spin(0.4); fn(False); wait_idle()
import json, stat
lines = (hark.STATE / "history.jsonl").read_text().splitlines()
check("history: switched on → one private line per dictation", len(lines) == 1 and json.loads(lines[0])["text"].startswith("Can you send me") and json.loads(lines[0])["app"] == "Notes"
      and stat.S_IMODE((hark.STATE / "history.jsonl").stat().st_mode) == 0o600, repr(lines))
first_entry = json.loads(lines[0])
check("history: the entry has an id that is safe as a file's name, and names no recording — none is kept unless asked for",
      re.fullmatch(r"\d{8}-\d{6}-[0-9a-f]{6}", first_entry.get("id", "")) and first_entry["id"][:8] == first_entry["time"][:10].replace("-", "") and first_entry.get("audio") == ""
      and h.keeper.thread is None and not (hark.STATE / "kept").exists(), repr(first_entry))

# 12l2. recordings are kept only with history and keep_audio, a moment after the text has gone in, by a thread of their own
import wave
kept_folder = hark.STATE / "kept"
def entries(): return [json.loads(line) for line in (hark.STATE / "history.jsonl").read_text().splitlines()]
def recordings(): return sorted(path.name for path in kept_folder.glob("*")) if kept_folder.exists() else []
real_wav16 = hark.wav16
def slow_wav16(samples, rest=lambda: None): time.sleep(0.6); return real_wav16(samples, rest)   # a disk or a conversion that takes its time
h.keeper.PAUSE = 0.3; hark.wav16 = slow_wav16
config.keep_audio = True; delivered.clear(); fake.pcm = second; fn(True); spin(0.4); fn(False); wait_idle()
check("recordings: the text goes in first — it is not kept waiting for the file", len(delivered) == 1 and delivered[0].startswith("Can you send me") and recordings() == [] and len(entries()) == 2, repr((delivered, recordings())))
spin(1.5); hark.wav16 = real_wav16
newest = entries()[-1]
with wave.open(str(kept_folder / newest["audio"])) if recordings() == [newest["audio"]] else contextlib.nullcontext() as sound:
    check("recordings: with keep_audio on, the dictation's sound is kept under its entry's id — 16 kHz, mono, 16 bits, all of it",
          sound is not None and newest["audio"] == newest["id"] + ".wav" and (sound.getnchannels(), sound.getframerate(), sound.getsampwidth(), sound.getnframes()) == (1, 16000, 2, len(second) // 4)
          and sound.readframes(sound.getnframes()) == real_wav16(second)[44:], repr((newest, recordings())))
check("recordings: the folder and the file are for their owner alone; nothing half-written is left; the writer is not the main thread",
      stat.S_IMODE(kept_folder.stat().st_mode) == 0o700 and all(stat.S_IMODE(path.stat().st_mode) == 0o600 for path in kept_folder.iterdir()) and len(recordings()) == 1
      and h.keeper.thread is not None and h.keeper.thread is not threading.main_thread() and h.keeper.thread.daemon)
config.keep_audio = False; delivered.clear(); fn(True); spin(0.4); fn(False); wait_idle(); spin(0.6)
check("recordings: with keep_audio off again, the entry is written and no recording is", len(delivered) == 1 and len(entries()) == 3 and entries()[-1]["audio"] == "" and len(recordings()) == 1, repr(recordings()))
config.keep_audio = True; config.history = False; delivered.clear(); fn(True); spin(0.4); fn(False); wait_idle(); spin(0.6)
check("recordings: without history nothing is kept, whatever keep_audio says", len(delivered) == 1 and len(entries()) == 3 and len(recordings()) == 1, repr(recordings()))
config.history = True; delivered.clear(); fake.pcm = struct.pack("<f", 0.001) * (16000 * 2); fn(True); spin(0.4); fn(False); wait_idle(); spin(0.6); fake.pcm = second
check("recordings: a recording that gave no text is not kept", not delivered and len(entries()) == 3 and len(recordings()) == 1, repr(recordings()))
# the size limit: of the recordings without a correction the oldest goes; one with a correction never does
old = {"corrected": "20200101-000000-00000a", "oldest": "20200102-000000-00000b", "older": "20200103-000000-00000c"}
for day, name in enumerate(old.values()):
    (kept_folder / f"{name}.wav").write_bytes(real_wav16(bytes(4 * 16000 * 19)))   # 19 s, about 0.6 MB
    os.utime(kept_folder / f"{name}.wav", (1_600_000_000 + day, 1_600_000_000 + day))
(hark.STATE / "corrections.jsonl").write_text(json.dumps({"id": old["corrected"], "at": "2020-01-01 00:00:00", "correction": "what I said"}) + "\n")
config.keep_audio_mb = 1; delivered.clear(); fn(True); spin(0.4); fn(False); wait_idle(); spin(1.0)
check("recordings: beyond keep_audio_mb the oldest recording without a correction is deleted — never one with a correction, and not more than needed",
      len(delivered) == 1 and recordings() == sorted([old["corrected"] + ".wav", old["older"] + ".wav", newest["audio"], entries()[-1]["audio"]]) and len(entries()) == 4, repr(recordings()))
config.keep_audio_mb = 1000
# a recording that cannot be written costs only itself
import settings_data
real_keep, real_log, said = settings_data.keep, hark.log, []
settings_data.keep, hark.log = no_room, said.append   # (no_room: the full disk of the save_setting checks)
before = recordings(); delivered.clear(); fn(True); spin(0.4); fn(False); wait_idle(); spin(0.8)
settings_data.keep, hark.log = real_keep, real_log
check("recordings: one that cannot be written costs only the recording — the text is in, the entry is written, the log says so without the words",
      len(delivered) == 1 and delivered[0].startswith("Can you send me") and len(entries()) == 5 and recordings() == before and h.pending == 0
      and [line for line in said if "recording could not be kept" in line] == ["a recording could not be kept: [Errno 28] No space left on device"] and not any("Can you send" in line for line in said), repr(said))
delivered.clear(); fn(True); spin(0.4); fn(False); wait_idle(); spin(0.8)
check("recordings: … and the next one is kept as usual", len(delivered) == 1 and len(recordings()) == len(before) + 1 and entries()[-1]["audio"] in recordings(), repr(recordings()))
config.keep_audio = False; h.keeper.PAUSE = hark.Keeper.PAUSE
for path in kept_folder.iterdir(): path.unlink()
kept_folder.rmdir(); (hark.STATE / "corrections.jsonl").unlink()
(hark.STATE / "history.jsonl").write_text(lines[0] + "\n")

config.history = False
printed = io.StringIO()
with contextlib.redirect_stdout(printed): hark.history(0); hark.history(-2)
check("history: a count of zero or less shows nothing", printed.getvalue() == "", printed.getvalue()[:80])

kept_history = (hark.STATE / "history.jsonl").read_bytes()
with open(hark.STATE / "history.jsonl", "ab") as file: file.write('{"time": "t1", "app": "Notes", "text": "caf'.encode() + b"\xc3\n")   # cut short, in the middle of a character
hark.record({"time": "t2", "app": "Notes", "text": "first line second line"}); hark.record({"time": "t3", "app": "", "text": "last"})
printed = io.StringIO()
with contextlib.redirect_stdout(printed), contextlib.redirect_stderr(printed): shown = hark.main(["history", "10"]); word = hark.main(["history", "abc"])
check("history: a damaged line hides only itself, a line separator inside a text does not break the list, and a count that is no number gets the usage line",
      shown == 0 and word == 2 and "Can you send me" in printed.getvalue() and "cannot be read" in printed.getvalue() and "first line second line" in printed.getvalue()
      and "t3  ?\n    last" in printed.getvalue() and "usage:" in printed.getvalue() and "invalid literal" not in printed.getvalue(), printed.getvalue()[:300])
(hark.STATE / "history.jsonl").write_bytes(kept_history)

# 12m. the app in front changes before the text is ready, or half-way through it; the screen locks; a counter fails
elsewhere = SimpleNamespace(**{**vars(at(known=False, app="Mail", bundle="com.apple.mail")), "pid": 2})
config.press_enter = True; fake.pcm = ending; delivered.clear(); pressed.clear(); place["where"] = at("We could meet", "")
fn(True); spin(0.4); fn(False); place["where"] = elsewhere; wait_idle(); spin(0.3)
check("app switch before the text is ready: it goes in as into an unknown field, and Return is not pressed there", delivered == ["Please run the tests again. "] and 36 not in pressed, f"{delivered!r} {pressed!r}")
config.press_enter = False; place["where"] = SimpleNamespace(**{**vars(at()), "selection": "make me loud"}); delivered.clear(); copied.clear(); fake.pcm = second
h.handle(event(FLAGS, 59, hark.CONTROL)); fn(True, hark.CONTROL); spin(0.4); fn(False, hark.CONTROL); h.handle(event(FLAGS, 59, 0)); place["where"] = elsewhere; wait_idle()
check("app switch during a command: its answer goes to the clipboard, not over whatever is selected in the other app", not delivered and len(copied) == 1 and h.note[0].startswith("The app changed"), f"{delivered!r} {copied!r} {h.note!r}")
place["where"] = at(known=False, app="iTerm2", bundle="com.googlecode.iterm2"); delivered.clear(); copied.clear(); spin(1.6)
real_landed, hark.landed = hark.landed, lambda: len(delivered) != 1   # the app takes its time over the first part
h.insert(essay, enter=True, split=True); spin(0.2); sent = len(delivered); place["where"] = elsewhere; hark.landed = real_landed; spin(0.4)
check("app switch half-way through a long paste: the rest and the Return do not follow; the whole text waits on the clipboard",
      sent == 1 and len(delivered) == 1 and copied == [essay] and not h.outbox and 36 not in pressed and h.note[0].startswith("Stopped part-way"), f"{sent} {len(delivered)} {len(copied)} {pressed!r} {h.note!r}")
place["where"] = at(); delivered.clear(); newest = h.recent[0]; fake.pcm = second; spin(1.6)
fn(True); spin(0.4); fn(False); hark.locked = lambda: True; wait_idle(); hark.locked = lambda: False
check("the screen locks while the text is being worked on: kept under Recent, nothing is pasted at the lock screen", not delivered and h.recent[0] is not newest and h.recent[0].text.startswith("Can you send me"), repr(delivered))
real_add, h.tally.add = h.tally.add, lambda *counts: open("/nonexistent/stats.json")
fn(True); spin(0.4); fn(False); wait_idle(); h.tally.add = real_add
check("a counter that cannot be written does not cost the paste", len(delivered) == 1 and h.pending == 0, repr(delivered))

# 12m2. insert = "type" (the default): the text goes in as key presses; a paste where that is the safer way in
config.insert = "type"; place["where"] = at(); delivered.clear(); copied.clear(); keys.clear(); spin(1.6)
hark.press = lambda code, flags: keys.append(code)
landed("Typed, not pasted."); spin(0.3)
check("type: a dictation is typed; nothing is pasted and nothing is put on the clipboard", "".join(keys) == "Typed, not pasted. " and not delivered and not copied and not h.outbox, f"{keys!r} {delivered!r} {copied!r}")
place["where"] = field(at()); keys.clear(); h.insert("run the tests, all of them, and then tell me", enter=True); h.insert("next"); spin(0.5)
check("type: Return follows the last key press of the typed text, and the next insertion waits for both", keys == hark.strokes("run the tests, all of them, and then tell me") + [36, "next"] and len(keys) == 5, repr(keys))
place["where"] = at(); keys.clear(); delivered.clear(); h.insert("send this", enter=True); spin(0.5)
check("type: Return is to follow and the app does not say that a text field has the focus → pasted, so that Return waits until the text is taken", delivered == ["send this"] and keys == [36], f"{keys!r} {delivered!r}")
place["where"] = at(known=False, app="iTerm2", bundle="com.googlecode.iterm2"); keys.clear(); delivered.clear()
landed("one line for the shell"); spin(0.5)
check("type: a terminal gets a paste all the same", delivered == ["one line for the shell "] and not keys, f"{keys!r} {delivered!r}")
config.inserts = {"iTerm2": "type"}; delivered.clear(); landed(essay); spin(2.5)
check("type: … unless [inserts] says to type there: then a long line is typed whole", "".join(keys) == essay + " " and not delivered, f"{len(keys)} {delivered!r}")
keys.clear(); landed("first line\nsecond line"); spin(0.5); config.inserts = {}
check("type: … and lines for a terminal are still pasted, where Return would run the first", delivered == ["first line\nsecond line "] and not keys, f"{keys!r} {delivered!r}")
place["where"] = at(); delivered.clear(); hark.plain_keyboard = lambda: False
landed("With an input method."); spin(0.5); hark.plain_keyboard = lambda: True
check("type: while an input method is selected the text is pasted", delivered == ["With an input method. "] and not keys, f"{keys!r} {delivered!r}")
place["where"] = focus(at(app="Chrome", bundle="com.google.Chrome"), "AXWebArea"); delivered.clear()
landed("Nothing has the focus."); spin(0.5)
check("type: no text field has the focus in the browser → a paste, which does nothing there, in place of key presses", delivered == ["Nothing has the focus. "] and not keys, f"{keys!r} {delivered!r}")
place["where"] = field(at()); delivered.clear(); keys.clear(); copied.clear()
h.insert("y" * 4000, enter=True); spin(0.05); sent = len(keys); place["where"] = elsewhere; spin(0.4)
check("type: another app comes to the front half-way → the rest and the Return do not follow; the whole text waits on the clipboard",
      0 < sent < 250 and len(keys) - sent <= 1 and 36 not in keys and copied == ["y" * 4000] and not h.outbox and h.note[0].startswith("Stopped part-way"), f"{sent} {len(keys)} {len(copied)} {h.note!r}")
place["where"] = field(at()); keys.clear(); copied.clear(); spin(1.6)
h.insert("z" * 4000, enter=True); spin(0.05); hark.locked = lambda: True; spin(0.3); hark.locked = lambda: False
check("type: the screen locks half-way → typing stops, Return is not pressed, nothing goes to the clipboard", 0 < len(keys) < 250 and 36 not in keys and not copied and not h.outbox and hark.landed(), f"{len(keys)} {copied!r}")
place["where"] = focus(at(app="Chrome", bundle="com.google.Chrome"), "AXWebArea"); keys.clear(); delivered.clear(); copied.clear(); spin(1.6)
h.insert("archive everything"); spin(0.5)
check("type: what has the focus is asked as the text goes in — also for Insert Last Transcript, which knows nothing of the place", delivered == ["archive everything"] and not keys, f"{keys!r} {delivered!r}")
place["where"] = at(); delivered.clear(); real_landed, hark.landed = hark.landed, lambda: False   # an earlier insertion is still out
h.insert("ls\nrm -rf x"); spin(0.1); waited = not keys and not delivered
place["where"] = at(known=False, app="iTerm2", bundle="com.googlecode.iterm2"); hark.landed = real_landed; spin(0.5)
check("type: typed or pasted is decided as the text goes in — it waited, a terminal came to the front meanwhile: pasted there, not typed",
      waited and delivered == ["ls\nrm -rf x"] and not keys, f"{waited} {keys!r} {delivered!r}")
vm_page = SimpleNamespace(**{**vars(focus(at(app="Chrome", bundle="com.google.Chrome"), "AXImage")), "site": "desk.vm.example.com"})
hark.read_site = lambda where: setattr(where, "site", getattr(place["where"], "site", "")); hark.key_map = lambda: layout
place["where"] = vm_page; config.inserts = {"vm.example.com": "keys"}; keys.clear(); delivered.clear(); spin(1.6)
h.insert("Hi", enter=True); spin(0.5)
check("keys: the website that [inserts] names as another computer's screen gets real key presses, then Return; nothing is pasted",
      keys == ["⇧", 4, "⇧ up", 34, 36] and not delivered and not copied, f"{keys!r} {delivered!r}")
place["where"] = focus(at(app="Chrome", bundle="com.google.Chrome"), "AXImage"); keys.clear(); h.insert("Hi"); spin(0.5)
check("keys: … and another page in that browser gets a paste as before", delivered == ["Hi"] and not keys, f"{keys!r} {delivered!r}")
config.inserts = {}; hark.read_site = lambda where: None
place["where"] = at(); delivered.clear()
config.insert = "paste"; keys.clear(); delivered.clear(); landed("Pasted again."); spin(0.5)
check("type: with insert = \"paste\" everything is pasted as before", delivered == ["Pasted again. "] and not keys, f"{keys!r} {delivered!r}")
hark.press = lambda code, flags: pressed.append(code); delivered.clear(); pressed.clear(); spin(1.6)
for _ in range(7): h.recent.popleft()   # (the seven texts above)

# 12n. Esc during a dictation is withheld from the app in front — the tap's callback, with key events that are never posted
Q = hark.Quartz; switched = []; real_enable = Q.CGEventTapEnable
Q.CGEventTapEnable = lambda tap, on: switched.append(bool(on))
h.esc_tap = object()
def passes(code, down, repeat=0):
    made = Q.CGEventCreateKeyboardEvent(hark.EVENTS, code, down); Q.CGEventSetIntegerValueField(made, Q.kCGKeyboardEventAutorepeat, repeat)
    return h.tapped(None, Q.kCGEventKeyDown if down else Q.kCGEventKeyUp, made, None) is not None
check("Esc tap: at rest every key goes through, Esc included", passes(53, True) and passes(53, False) and passes(0, True) and not any(switched), repr(switched))
delivered.clear(); fn(True); spin(0.4)
check("Esc tap: switched on for the recording; other keys still go through", switched[-1] is True and passes(0, True) and passes(0, False) and h.state == "holding", repr(switched[-3:]))
withheld = not passes(53, True)
check("Esc tap: Esc is withheld and cancels the recording", withheld and h.state == "idle" and h.note[0].startswith("Cancelled") and h.esc_held, repr(h.note))
h.handle(event(KEYDOWN, 53, 0))
check("Esc tap: its repeats and its release are withheld too, then the tap is switched off", not passes(53, True, repeat=1) and h.esc_held and not passes(53, False) and not h.esc_held and switched[-1] is False, repr(switched[-3:]))
fn(False); wait_idle()
check("Esc tap: after that Esc belongs to the app again", passes(53, True) and passes(53, False) and not delivered)
h.dropped = None; h.last_tap = 0.0; newest = h.recent[0]; fn(True); spin(0.4); fn(False); spin(0.02); working = h.pending == 1 and h.state == "idle"
withheld = not passes(53, True); passes(53, False); wait_idle()
check("Esc tap: while the text is being worked on, Esc is withheld as well and keeps the text out of the app", working and withheld and not delivered and h.recent[0] is not newest, f"{working} {withheld} {delivered!r}")
h.pending += 1; h.took = time.monotonic() - hark.Hark.PATIENCE - 1
check("Esc tap: a dictation stuck in the works does not keep Esc for ever", passes(53, True) and passes(53, False) and switched[-1] is False)
h.pending -= 1; fn(True); spin(0.3); switched.clear(); h.tapped(None, Q.kCGEventTapDisabledByTimeout, None, None)
check("Esc tap: switched back on if macOS turns it off during a recording", switched == [True], repr(switched))
h.handle(event(KEYDOWN, 53, 0)); fn(False); wait_idle(); h.dropped = None; h.last_tap = 0.0
before_press = passes(53, True)                                       # Esc goes down while Hark is idle …
fn(True); spin(0.4); repeats = passes(53, True, repeat=1); h.handle(SimpleNamespace(**{**vars(event(KEYDOWN, 53, 0)), "isARepeat": lambda: True}))
check("Esc tap: an Esc that was down before the recording began is the app's to the end, and cancels nothing", before_press and repeats and h.state == "holding" and passes(53, False), f"{before_press} {repeats} {h.state}")
passes(53, True); fn(False); wait_idle(); h.dropped = None; h.last_tap = 0.0   # … and its release is never seen (secure input came on)
stale = h.esc_held
check("Esc tap: a release that was never seen costs the next Esc nothing", stale and passes(53, True) and passes(53, False) and not h.esc_held and switched[-1] is False, f"{stale} {h.esc_held}")
fn(True); spin(0.4); real_cancel, h.cancel = h.cancel, lambda reason: open("/nonexistent/esc")
with contextlib.redirect_stdout(io.StringIO()):
    whole = [passes(53, True), passes(53, True, repeat=1), passes(53, False)]
h.cancel = real_cancel
check("Esc tap: a withheld Esc is withheld whole even if the cancelling fails", whole == [False, False, False], repr(whole))
h.cancel("test"); fn(False); wait_idle(); h.dropped = None; h.last_tap = 0.0; delivered.clear()
at_paste, real_paste = [], hark.paste
hark.paste = lambda text, restore, missed=None, whole=None: (at_paste.append(switched[-1]), delivered.append(text))
fn(True); spin(0.4); fn(False); wait_idle()
check("Esc tap: switched off before the text goes in (our own ⌘V does not pass through it)", at_paste == [False] and len(delivered) == 1, repr(at_paste))
hark.paste = lambda *arguments, **more: open("/nonexistent/pasteboard")
with contextlib.redirect_stdout(io.StringIO()) as said:
    fn(True); spin(0.4); fn(False); wait_idle(); spin(0.2)
hark.paste = real_paste; h.outbox.clear()
check("a delivery that fails is logged and said, and leaves neither the “working” pill nor the tap on",
      "internal error" in said.getvalue() and h.pending == 0 and h.state == "idle" and h.note and h.note[0].startswith("Not inserted") and switched[-1] is False, repr((h.note, switched[-1])))
h.note = None; h.refresh()
real_patience, hark.Hark.PATIENCE = hark.Hark.PATIENCE, 0.3
h.pending += 1; h.take(False); h.tap_esc(); on = switched[-1]; switched.clear(); spin(0.6)   # a dictation that stays in the works
check("Esc tap: switched off when the patience runs out, without waiting for an Esc", on is True and switched and switched[-1] is False, repr((on, switched)))
hark.Hark.PATIENCE = real_patience; h.pending -= 1; h.refresh()
place["where"] = SimpleNamespace(**{**vars(at()), "selection": "the selected paragraph"}); delivered.clear()
fn(True, hark.CONTROL); spin(0.4); passes(53, True); passes(53, False); fn(False, hark.CONTROL); spin(0.3)
check("Esc on a spoken command: nothing is set aside (recovered, the instruction would be pasted over the selection)", h.dropped is None and h.note[0] == "Cancelled" and h.state == "idle", repr(h.note))
h.recover(); wait_idle()
check("… and nothing reaches the app", not delivered, repr(delivered))
place["where"] = at(); h.last_tap = 0.0
Q.CGEventTapEnable = real_enable; h.esc_tap = None; delivered.clear(); spin(1.6)

# 12o. ⇧ held and a tap of the hotkey pastes the last transcript again, ⌥ and a tap runs the first transform; with a key in between it was a shortcut
def chord_tap(modifier, code, between=None):
    h.handle(event(FLAGS, code, modifier)); held["fn"] = True; h.handle(event(FLAGS, 63, hark.FN | modifier)); spin(0.08)
    if between: h.handle(event(KEYDOWN, between, hark.FN | modifier))
    held["fn"] = False; h.handle(event(FLAGS, 63, modifier)); h.handle(event(FLAGS, code, 0))
delivered.clear(); h.recent.appendleft(SimpleNamespace(text="LAST TRANSCRIPT", heard=""))
chord_tap(hark.SHIFT, 56, between=124); spin(0.5)
check("chord: fn+⇧+→ is the system's own shortcut — nothing is pasted, nothing recorded", not delivered and h.state == "idle" and not fake.active)
chord_tap(hark.SHIFT, 56); spin(0.5)
check("chord: ⇧ held and a tap of the hotkey pastes the last transcript again", delivered == ["LAST TRANSCRIPT"] and h.state == "idle" and not fake.active, repr(delivered))
delivered.clear(); hark.locked = lambda: True; chord_tap(hark.SHIFT, 56); spin(0.5); hark.locked = lambda: False
check("chord: nothing is pasted at the lock screen", not delivered, repr(delivered))
fn_key = (h.family, h.key_code, h.mask, h.others)
h.family, h.key_code, h.mask, h.others = hark.COMMAND, 54, 0x10, hark.FN | hark.OPTION | hark.SHIFT   # as with hotkey = "rightCommand": ⇧ + right ⌘ (+ a click) is everyday
h.handle(event(FLAGS, 56, hark.SHIFT)); h.handle(event(FLAGS, 54, hark.SHIFT | hark.COMMAND | 0x10)); spin(0.08); h.handle(event(FLAGS, 54, hark.SHIFT)); h.handle(event(FLAGS, 56, 0)); spin(0.5)
menu = NSMenu.alloc().init(); h.fill_menu(menu); offered = [str(item.title()) for item in menu.itemArray() if str(item.title()).startswith("Tap ")]
h.family, h.key_code, h.mask, h.others = fn_key
check("chord: only fn has chords — a right-hand modifier as the hotkey pastes nothing, and the menu offers none", not delivered and h.state == "idle" and not offered, repr((delivered, offered)))
place["where"] = SimpleNamespace(**{**vars(at()), "selection": "tidy me"}); delivered.clear()
chord_tap(hark.OPTION, 58); wait_idle()
if not real_model:
    check("chord: ⌥ held and a tap runs the first transform on the selection", delivered == ["TIDY ME"], repr(delivered))
place["where"] = at(); delivered.clear(); h.recent.popleft()
fn(True); spin(0.08); fn(False); spin(0.1); fn(True); spin(0.05)
check("chord: a plain double-tap still starts hands-free", h.state == "latched")
h.handle(event(KEYDOWN, 53, 0)); fn(False); wait_idle(); h.dropped = None; h.last_tap = 0.0; spin(1.6)
config.press_enter = True; kept_replacements, config.replacements = config.replacements, {"presenter": "press enter"}
first, second_take = h.take(False), h.take(False); first.where = second_take.where = at()
shaped = (h.shape("Run the tests. Presenter.", first), h.shape("She is the presenter of the show.", second_take))
check("press enter: a replacement that spells the phrase triggers it; the same word inside a sentence does not", shaped[0].startswith("Run the tests.") and "enter" not in shaped[0].lower() and first.enter and not second_take.enter, repr(shaped))
config.replacements = {"presenter": "press enter", "claude": "Claude Code", "anna": "Anna Smith"}
third, fourth = h.take(False), h.take(False); third.where = fourth.where = at()
shaped = (h.shape("Ask claude about it presenter.", third), h.shape("Ask claude about it.", fourth))
check("press enter: replacements that were applied to find the phrase are not applied a second time", "Code Code" not in shaped[0] and "Claude Code" in shaped[0] and "Claude Code" in shaped[1] and third.enter and not fourth.enter and len(h.config.replacements) == 3, repr(shaped))
config.press_enter = False; config.replacements = kept_replacements

# 12p. what the third review found in the delivery: an insertion that has to wait its turn, a step that fails, the lock screen
real_flags = hark.Quartz.CGEventSourceFlagsState; down = {"mask": hark.COMMAND}
hark.Quartz.CGEventSourceFlagsState = lambda _state: down["mask"]                 # ⌘ is held (⌘Tab under way): the pump waits for it
place["where"] = at(); delivered.clear(); pressed.clear(); copied.clear()
h.insert("Run it. ", enter=True); queued = len(h.outbox); place["where"] = elsewhere; down["mask"] = 0; spin(0.3)
check("insert: the app changes while the text waits for ⌘ to come up → the text follows, the Return stays behind", queued == 2 and delivered == ["Run it. "] and 36 not in pressed and not h.outbox, f"{queued} {delivered!r} {pressed!r}")
place["where"] = at(); delivered.clear(); down["mask"] = hark.COMMAND
h.insert("", enter=True); place["where"] = elsewhere; down["mask"] = 0; spin(0.3)
check("insert: a Return on its own that had to wait is not pressed in another app", 36 not in pressed and not h.outbox, repr(pressed))
place["where"] = at(); down["mask"] = hark.COMMAND
h.insert("ANSWER", stay=True); place["where"] = elsewhere; down["mask"] = 0; spin(0.3)
check("insert: a command's answer that had to wait does not follow to another app — it goes to the clipboard", not delivered and copied == ["ANSWER"] and h.note[0].startswith("The app changed") and not h.outbox, f"{delivered!r} {copied!r} {h.note!r}")
place["where"] = at(); h.insert("ANSWER", enter=True, stay=True); spin(0.3)
check("insert: in the app they were asked for, the answer and the Return go in as before", delivered == ["ANSWER"] and pressed == [36] and not h.outbox, f"{delivered!r} {pressed!r}")
hark.Quartz.CGEventSourceFlagsState = real_flags; delivered.clear(); pressed.clear(); copied.clear()
def failing(text, restore, missed=None, whole=None): raise RuntimeError("the pasteboard did not answer")
kept_paste, hark.paste = hark.paste, failing
with contextlib.redirect_stdout(io.StringIO()): h.insert("lost ", enter=True); spin(0.2)
failed_note = h.note[0]; hark.paste = kept_paste; h.insert("next "); spin(0.2)
check("insert: a paste that fails takes its Return with it and says so; the next insertion is not preceded by a stale Return",
      delivered == ["next "] and 36 not in pressed and not h.outbox and h.pumping is None and failed_note.startswith("Not inserted"), f"{delivered!r} {pressed!r} {failed_note!r}")
kept_landed, hark.landed = hark.landed, lambda: False; copied.clear()               # a ⌘C or ⌘V of ours is out
h.keep("ANSWER", "The app changed — the answer is on the clipboard"); spin(0.2); early = list(copied); hark.landed = kept_landed; spin(0.2)
check("keep: a text meant for the clipboard waits while a ⌘C or ⌘V of ours is out", not early and copied == ["ANSWER"] and h.note[0].startswith("The app changed"), f"{early!r} {copied!r} {h.note!r}")
hark.locked = lambda: True; delivered.clear(); pressed.clear(); h.recent.appendleft(SimpleNamespace(text="LAST TRANSCRIPT", heard=""))
chord_tap(hark.SHIFT, 56); spin(0.3)
with contextlib.redirect_stdout(io.StringIO()): h.insert("for the lock screen ", enter=True); spin(0.2)
check("locked: neither the ⇧ chord nor an insertion whose turn comes posts a key", not delivered and not pressed and not h.outbox and h.pumping is None, f"{delivered!r} {pressed!r}")
hark.locked = lambda: False; asked_for_copy = []; kept_copy_selection = hark.copy_selection
hark.copy_selection = lambda done: (asked_for_copy.append(1), done(""))
fake.pcm = second; h.handle(event(FLAGS, 59, hark.CONTROL)); fn(True, hark.CONTROL); spin(0.4); hark.locked = lambda: True
with contextlib.redirect_stdout(io.StringIO()): h.went_away(); wait_idle()
fn(False, hark.CONTROL); h.handle(event(FLAGS, 59, 0)); hark.locked = lambda: False; hark.copy_selection = kept_copy_selection
check("locked: a command cut short by the lock does not press ⌘C at the lock screen", not asked_for_copy and not delivered and h.state == "idle" and h.pending == 0, f"{asked_for_copy!r} {delivered!r}")
for entry in [e for e in h.recent if e.text == "LAST TRANSCRIPT" or e.text.startswith("[answer to")]: h.recent.remove(entry)
h.last_tap = 0.0; delivered.clear(); copied.clear(); pressed.clear(); spin(1.6)

# 13. a dictation that is exactly a snippet's cue → the snippet, untouched by the model
say = SCRATCH / "cue.aiff"
subprocess.run(["/usr/bin/say", "-o", str(say), "My calendar link."], check=True)
with tempfile.TemporaryDirectory() as folder:
    out = Path(folder) / "cue.wav"
    subprocess.run(["/usr/bin/afconvert", "-f", "WAVE", "-d", "LEF32@16000", "-c", "1", str(say), str(out)], check=True)
    cue = hark.read_wav(out)
before_calls = len(calls("clean")); delivered.clear(); fake.pcm = cue
fn(True); spin(0.4); fn(False); wait_idle()
check("snippet: spoken cue becomes its text", delivered == ["https://example.com/cal "] and len(calls("clean")) == before_calls, repr(delivered))

# 14. recent transcripts and the menu
menu = NSMenu.alloc().init(); h.fill_menu(menu)
titles = [str(item.title()) for item in menu.itemArray()]
check("menu: recent transcripts and the tally appear", "Recent" in titles and any("words today" in t for t in titles) and len(h.recent) >= 5, " | ".join(t for t in titles if t))
h.actions[next(i.tag() for i in menu.itemArray() if str(i.title()) == "Copy Last Transcript")]()
check("menu: Copy Last Transcript copies the newest", copied and copied[-1] == h.recent[0].text, repr(copied[-1:]))

# 15. no Accessibility → copy instead of paste
hark.can_control = lambda: False
delivered.clear(); copied.clear(); fake.pcm = second; fn(True); spin(0.4); fn(False); wait_idle()
check("no Accessibility: copied instead of pasted", copied and not delivered and h.note[0].startswith("Copied"), repr(copied))
hark.can_control = lambda: True


# 14. findings of the shell review
real_save, was_muting = hark.save_setting, config.mute_while_recording
def cannot_save(key, value): raise PermissionError("the config file is read-only")
hark.save_setting = cannot_save; h.note = None; h.set("mute_while_recording", not was_muting)
check("menu: a setting that cannot be written still applies, and the user is told that it was not saved", config.mute_while_recording is not was_muting and h.note and h.note[0].startswith("Not saved"), repr(h.note))
hark.save_setting = real_save; config.mute_while_recording = was_muting; h.note = None; h.refresh()

class OneLine:  # stands in for the speech models: this is about what happens after them
    label, agreed, used = "stand-in engine", True, "stand-in"
    def __init__(self, config): pass
    def transcribe(self, pcm, words=()): return "This is a quick test."
def broken(_config): raise ImportError("No module named 'polish'")
real_speech, real_loader, hark.Speech, hark.load_polisher = hark.Speech, hark.load_polisher, OneLine, broken
printed, errors = io.StringIO(), io.StringIO()
with contextlib.redirect_stdout(printed), contextlib.redirect_stderr(errors): code = hark.main(["transcribe", str(AUDIO / "short.wav")])
hark.Speech, hark.load_polisher = real_speech, real_loader
check("hark transcribe: a clean-up model that cannot be loaded costs the clean-up, not the transcript", code == 0 and printed.getvalue().strip() == "This is a quick test." and "clean-up unavailable" in errors.getvalue(), repr((code, printed.getvalue(), errors.getvalue())))
def chatty(_config): hark.log("clean-up model loaded in 1.4 s")   # what a model says while it loads; it returns no model, so the rules tidy
hark.Speech, hark.load_polisher = OneLine, chatty
printed, errors, later = io.StringIO(), io.StringIO(), io.StringIO()
with contextlib.redirect_stdout(printed), contextlib.redirect_stderr(errors): code = hark.main(["transcribe", str(AUDIO / "short.wav")])
with contextlib.redirect_stdout(later): hark.log("back")
hark.Speech, hark.load_polisher = real_speech, real_loader
check("hark transcribe: standard output holds the text and nothing else (the self-test reads its last line from it): what is logged meanwhile goes to standard error, and afterwards the log is where it was",
      code == 0 and printed.getvalue().splitlines() == ["This is a quick test."] and "clean-up model loaded in 1.4 s" in errors.getvalue() and later.getvalue().endswith(" back\n"),
      repr((code, printed.getvalue(), errors.getvalue(), later.getvalue())))

class Board:  # the doctor asks the pasteboard one question; never the real one
    @staticmethod
    def generalPasteboard(): return SimpleNamespace(respondsToSelector_=lambda _name: False)
real_board, hark.NSPasteboard = hark.NSPasteboard, Board
class App:  # stands in for the app that macOS holds responsible for a process; the suite must pass in a shell that belongs to none
    def __init__(self, bundle, name): self.bundle, self.name = bundle, name
    def bundleIdentifier(self): return self.bundle
    def localizedName(self): return self.name
terminal, editor = App("com.example.terminal", "Example Terminal"), App("com.example.editor", "Example Editor")
real_host, real_running = (hark.HOST, hark.HOST_NAME), hark.running
hark.HOST, hark.HOST_NAME = terminal, terminal.name
def doctor(cleanup_model):
    printed = io.StringIO()
    with contextlib.redirect_stdout(printed): code = hark.doctor(SimpleNamespace(**{**vars(config), "cleanup_model": cleanup_model}))
    return code, [line for line in printed.getvalue().splitlines() if "Clean-up model" in line]
(SCRATCH / "cleanup").mkdir()
check("doctor: a clean-up model path that is a file, or a folder with no model in it, is a problem and not a tick; a missing one is only a remark",
      doctor(config.model)[0] == 1 and "✗" in doctor(config.model)[1][0] and doctor(SCRATCH / "cleanup")[0] == 1 and "no model in that folder" in doctor(SCRATCH / "cleanup")[1][0]
      and doctor(SCRATCH / "nothing")[0] == 0 and "not installed" in doctor(SCRATCH / "nothing")[1][0], repr((doctor(config.model), doctor(SCRATCH / "cleanup"), doctor(SCRATCH / "nothing"))))

# The app Hark runs under: the record the running Hark keeps, `hark.py host`, and what the doctor says where it runs in another app's shell.
record_file = hark.STATE / "hark.host"
hark._recorded = None; hark.can_control = lambda: False; hark.record_host(); written = record_file.read_text(); stamp = record_file.stat().st_ino
hark.record_host(); same = record_file.stat().st_ino
hark.can_control = lambda: True; hark.record_host(); granted = record_file.read_text()
hark.microphone = lambda: "denied"; hark.HOST = App("com.example.terminal", "Two\nLines = one"); hark.record_host(); denied = hark.host_record()
hark.HOST = None; hark.record_host(); homeless = record_file.read_text()
hark.microphone = lambda: "allowed"; hark.HOST = terminal
check("the record: plain lines with the pid, the app and its name, Accessibility and the microphone; written again only when an answer has changed",
      written == f"pid={os.getpid()}\napp=com.example.terminal\nname=Example Terminal\naccessibility=no\nmicrophone=allowed\n" and same == stamp
      and granted == written.replace("accessibility=no", "accessibility=yes") and denied == {"pid": str(os.getpid()), "app": "com.example.terminal", "name": "Two Lines = one", "accessibility": "yes", "microphone": "denied"}
      and homeless == f"pid={os.getpid()}\napp=\nname=\naccessibility=yes\nmicrophone=denied\n" and not record_file.with_name("hark.host.new").exists(), repr((written, same == stamp, granted, denied, homeless)))
record_file.unlink(); check("the record: no file reads as no record", hark.host_record() == {})
def broken_config(): raise ValueError("line 3: not TOML")
real_config, hark.load_config = hark.load_config, broken_config
def asked(*arguments):
    printed, errors = io.StringIO(), io.StringIO()
    with contextlib.redirect_stdout(printed), contextlib.redirect_stderr(errors): code = hark.main(list(arguments))
    return code, printed.getvalue(), errors.getvalue()
named = asked("host"); hark.HOST = None; nameless = asked("host"); hark.HOST = terminal; hark.load_config = real_config
check("hark.py host: the app a Hark started from this shell would belong to, in the record's two lines; nothing when there is none; and it needs no config",
      named == (0, "app=com.example.terminal\nname=Example Terminal\n", "") and nameless == (0, "", "") and asked("nonsense")[0] == 2 and "| doctor | host | add WORD…" in asked("nonsense")[2], repr((named, nameless, asked("nonsense"))))
(hark.STATE / "hark.pid").write_text("not a number\n"); nobody = hark.running()
(hark.STATE / "hark.pid").write_text(f"{os.getpid()}\n"); another = hark.running()   # alive, but not a Hark
stand_in = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(20)", "/nowhere/hark.py", "run"])
(hark.STATE / "hark.pid").write_text(f"{stand_in.pid}\n"); spin(0.3); found = hark.running()
stand_in.kill(); stand_in.wait(); gone = hark.running(); (hark.STATE / "hark.pid").unlink()
check("running: the pid in hark.pid counts when that process is alive and is `hark.py run`, as the launcher tells it", nobody is None and another is None and found == stand_in.pid and gone is None and hark.running() is None,
      repr((nobody, another, found, stand_in.pid, gone)))
def examine(host, pid=None, record=""):
    """The doctor's exit code, its lines from the second up to the speech library's, and its last one: run in a shell
    of this app (None: of no app), with a Hark of this pid running (None: none) that left this record."""
    hark.HOST, hark.HOST_NAME, hark.running = host, host.name if host else "your terminal app", lambda: pid
    record_file.write_text(record) if record else record_file.unlink(missing_ok=True)
    printed = io.StringIO()
    with contextlib.redirect_stdout(printed): code = hark.doctor(SimpleNamespace(**{**vars(config), "cleanup_model": SCRATCH / "nothing"}))
    lines = printed.getvalue().splitlines()
    return code, lines[1:next(at for at, line in enumerate(lines) if "Speech library" in line)], lines[-1]
def left(app, accessibility="yes", sound="allowed", pid=4242):
    return f"pid={pid}\napp={app.bundle if app else ''}\nname={app.name if app else ''}\naccessibility={accessibility}\nmicrophone={sound}\n"
own = "  Permissions belong to the app this was started from: Example Terminal (com.example.terminal)"
fine = ["✓ Accessibility (watch the hotkey, type or paste, read the cursor's surroundings): enabled", "✓ Microphone: allowed"]
theirs = "  Hark is running under Example Terminal (com.example.terminal): the permissions are that app's, and the next two lines say what the running Hark found"
check("doctor, in the app Hark runs under, or with no Hark running: as before, the answers are this process's own (the record is not asked)",
      examine(terminal, 4242, left(terminal, "no", "denied")) == (0, [own, *fine], "All good.") and examine(terminal) == (0, [own, *fine], "All good.")
      and examine(terminal, None, left(editor, "no", "denied")) == (0, [own, *fine], "All good."), repr(examine(terminal, 4242, left(terminal, "no", "denied"))))
hark.microphone = lambda: "ask"
asking, coming = examine(terminal, 4242, left(terminal)), examine(terminal)
check("doctor, a microphone question that nobody answered: a thing to fix while Hark runs under this app (it has asked), and only still to come when no Hark runs",
      asking == (1, [own, fine[0], "✗ Microphone: not answered yet — macOS is asking for it",
                     "    → click Allow in the window where macOS asks whether Example Terminal may use the microphone (Hark asks again at the next dictation)"], "1 thing to fix.")
      and coming == (0, [own, fine[0], "✓ Microphone: not asked yet — macOS will ask when Hark starts"], "All good."), repr((asking, coming)))
hark.can_control, hark.microphone = lambda: False, lambda: "denied"   # from here on this process has no permission at all: the doctor's own app is not Hark's
check("doctor, in another app's shell or in a shell of no app, while Hark runs: the second line names Hark's app, and the two lines are what the running Hark recorded — All good from anywhere",
      examine(editor, 4242, left(terminal)) == (0, [theirs, *fine], "All good.") and examine(None, 4242, left(terminal)) == (0, [theirs, *fine], "All good."), repr(examine(None, 4242, left(terminal))))
check("... and what is missing is to be fixed for Hark's app, not for the doctor's", examine(None, 4242, left(terminal, "no", "ask")) == (1, [theirs,
      "✗ Accessibility (watch the hotkey, type or paste, read the cursor's surroundings): not enabled", "    → System Settings → Privacy & Security → Accessibility → enable Example Terminal",
      "✗ Microphone: not answered yet — macOS is asking for it", "    → click Allow in the window where macOS asks whether Example Terminal may use the microphone (Hark asks again at the next dictation)"], "2 things to fix.")
      and examine(editor, 4242, left(terminal, "yes", "denied"))[1][2:] == ["✗ Microphone: denied", "    → System Settings → Privacy & Security → Microphone → enable Example Terminal"], repr(examine(None, 4242, left(terminal, "no", "ask"))))
proper = "double-click “Start Hark.command” in Finder (that starts Hark from Terminal), or type ./hark start in your own terminal app"
check("doctor, a Hark that runs under no app: said so, with the way to an app", examine(editor, 4242, left(None, "no", "ask")) == (1, [
      "  Hark is running, but under no app: it was started from a shell that belongs to none (an AI coding agent's, for one). The next two lines say what the running Hark found",
      "✗ Accessibility (watch the hotkey, type or paste, read the cursor's surroundings): not enabled", f"    → stop Hark (./hark stop), then {proper}",
      "✗ Microphone: not answered yet — macOS is asking for it", f"    → stop Hark (./hark stop), then {proper}"], "2 things to fix."), repr(examine(editor, 4242, left(None, "no", "ask"))))
check("doctor, no Hark running and a shell of no app: one thing to fix, the shell; the two permission lines are not reported as if for a terminal app",
      examine(None) == examine(None, None, left(terminal)) == (1, ["✗ Permissions: this shell belongs to no app (it is an AI coding agent's, or a background job's), so a Hark started from here has no app that can hold "
      "its microphone and Accessibility permissions", f"    → {proper}"], "1 thing to fix."), repr(examine(None)))
unknown = ["✗ Permissions: Hark is running (pid 4242) but left no record of its app (it was started before Hark kept one), and this shell belongs to no app: doctor cannot tell from here whether Hark has its permissions",
           "    → type ./hark doctor in the app Hark was started from; or ./hark restart there once, and doctor can tell from anywhere"]
check("doctor, a Hark that left no record (or the record of an earlier run), from a shell of no app: it says that it cannot tell, and where it could",
      examine(None, 4242) == examine(None, 4242, left(terminal, pid=77)) == (1, unknown, "1 thing to fix."), repr(examine(None, 4242)))
hark.can_control, hark.microphone = lambda: True, lambda: "allowed"
check("... and from a shell of an app: it speaks for that app, and says that this is all it can speak for", examine(terminal, 4242) == (0, [own,
      "! Hark is running (pid 4242) but left no record of its app (it was started before Hark kept one): the next two lines speak for Example Terminal only. "
      "If Hark was started from another app they say nothing about it; ./hark restart in Hark's own app makes it keep the record", *fine], "All good."), repr(examine(terminal, 4242)))
record_file.unlink(missing_ok=True); (hark.HOST, hark.HOST_NAME), hark.running = real_host, real_running
hark.NSPasteboard = real_board

class Told(StandIn): log_words = None  # stands in for polish.Polisher, which keeps the speaker's words out of the log unless it is told otherwise
told = Told(); hark.tidy("so the meeting is at four", SimpleNamespace(**{**vars(config), "cleanup": "light", "log_transcripts": False}), told); kept_out = told.log_words
hark.tidy("so the meeting is at four", SimpleNamespace(**{**vars(config), "cleanup": "medium", "log_transcripts": True}), told)
check("clean-up: the model's log may hold what was said only with log_transcripts, told before every dictation", kept_out is False and told.log_words is True and len(told.calls) == 2, repr((kept_out, told.log_words)))

import cleanlm, polish
class FakeEngine:  # stands in for the language model: this is about what polish.py does with an answer
    def __init__(self): self.calls, self.answer = [], {"output": "", "finish": "stop"}
    def add_spec(self, name, spec): pass
    def warm(self): pass
    def run(self, name, request, **options):
        self.calls.append((name, request, options)); return dict(self.answer)
model, notes = FakeEngine(), []
real_engine_class, cleanlm.Engine = cleanlm.Engine, lambda *a, **k: model
polisher = polish.Polisher("nowhere", log=notes.append)
cleanlm.Engine = real_engine_class
said = "um so the the meeting is at three no wait four and bring the slides"
check("clean-up: a single word does not wait for the model", polisher.clean("Thanks") == "Thanks" and not model.calls)
model.answer = {"output": "So the meeting is at four, and bring the slides.", "finish": "stop"}
check("clean-up: the model's answer is used when it is the dictation itself", polisher.clean(said, dictionary=("Kubernetes",)) == model.answer["output"]
      and polisher.last["used"] and model.calls[-1][1]["dictionary"] == "Kubernetes" and model.calls[-1][2]["deadline"] > 1, repr((polisher.last, model.calls[-1])))
model.answer = {"output": "Sure! The meeting is at four. Let me know if you need anything else.", "finish": "stop"}
check("clean-up: an answer with words that were never said is set aside and the text stays as it was", polisher.clean(said) == said and "set_aside" in polisher.last and "set aside" in notes[-1], repr((polisher.last, notes[-1:])))
model.answer = {"output": "**So the meeting is at four**, and bring the slides.", "finish": "stop"}
check("clean-up: markup that was not dictated is set aside", polisher.clean(said) == said and "markdown" in polisher.last.get("set_aside", ""), repr(polisher.last))
plain = "so the meeting is at four and please bring the slides"
model.answer = {"output": "So the meeting is at four, and please do not bring the slides.", "finish": "stop"}
check("clean-up: an answer that turns the meaning round is set aside", polisher.clean(plain) == plain and "negation" in polisher.last.get("set_aside", ""), repr(polisher.last))
model.answer = {"output": "我们明天下午四点开会。", "finish": "stop"}; before = len(model.calls)
check("clean-up: a Chinese sentence counts by its characters, not as one word, and goes to the model",
      polisher.clean("嗯,我们明天下午三点开会,不对,是四点。") == "我们明天下午四点开会。" and len(model.calls) == before + 1 and polisher.last["words"] > 5, repr(polisher.last))
model.answer = {"output": "So the meeting is", "finish": "deadline"}
check("clean-up: an answer that did not finish in time is not used", polisher.clean(said) == said and "in time" in notes[-1], repr(notes[-1:]))
calls = len(model.calls)
check("clean-up: a very long dictation is left to the rules", polisher.clean(" ".join(["word"] * 150)) == " ".join(["word"] * 150) and len(model.calls) == calls)
model.answer = {"output": " ".join(["Word"] + ["word"] * 99) + ".", "finish": "stop"}; polisher.clean(" ".join(["word"] * 100))
check("clean-up: nobody waits more than four seconds for the model, however long the dictation", model.calls[-1][2]["deadline"] == 4.0, repr(model.calls[-1][2]))
model.answer = {"output": "<think>\nhm\n</think>\n\nKurz gesagt: ja.", "finish": "stop"}
check("command: the answer comes back without the model's thinking", polisher.command("translate to German", "In short: yes.") == "Kurz gesagt: ja." and model.calls[-1][0] == "command")
model.answer = {"output": "half an ans", "finish": "deadline"}
try: polisher.command("make this shorter", "some text"); late = None
except RuntimeError as problem: late = str(problem)
check("command: a model that does not finish in time is an error, not a half answer", late is not None and "in time" in late, repr(late))

switched = []
real_enable, hark.Quartz.CGEventTapEnable = hark.Quartz.CGEventTapEnable, lambda tap, on: switched.append(on)
was_tap, was_on, was_held = h.esc_tap, h.esc_on, h.esc_held
h.esc_tap, h.esc_on, h.esc_held = object(), False, False
for _ in range(3): h.tapped(None, hark.Quartz.kCGEventTapDisabledByUserInput, None, None)
idle_calls = list(switched)
h.esc_on = True; h.tap_esc(); h.tap_esc()                    # nothing in flight: off, once
after_work = list(switched)
h.tapped(None, hark.Quartz.kCGEventTapDisabledByUserInput, None, None)   # macOS reports our own switching-off
check("Esc tap: being told that the tap is off does not switch it off again (that loop once ran for ever), and it is switched only when the wish changes",
      idle_calls == [] and after_work == [False] and switched == [False] and h.esc_on is False, repr((idle_calls, after_work, switched, h.esc_on)))
hark.Quartz.CGEventTapEnable = real_enable
h.esc_tap, h.esc_on, h.esc_held = was_tap, was_on, was_held

whisper = h.engine.thorough
def answer(code): return hark.listen(whisper.library.hark_whisper_transcribe, whisper.context, bytes(4 * hark.RATE), code.encode(), None, 5)[0]
refused = sorted(code for code in hark.LANGUAGES if answer(code) == -2)
check("language: the real Whisper refuses “en-us” and “cn”, and accepts every language load_config lets through", answer("en-us") == -2 and answer("cn") == -2 and not refused, repr(refused))

spin(1.7); h.refresh()
check("HUD hidden at rest", not h.hud.panel.isVisible())
check("speakers: every mute was undone", not speakers.muted and speakers.restores >= speakers.mutes, f"mutes={speakers.mutes} restores={speakers.restores}")
print(f"recorder starts={fake.starts} stops={fake.stops}")
print("ALL PASS" if not failures else f"{len(failures)} FAILED: {failures}")
sys.stdout.flush()
os._exit(1 if failures else 0)
