"""Hark — local dictation for macOS, in the spirit of Wispr Flow.

  Hold the hotkey (fn by default), speak, release: the text is tidied and inserted at the cursor.
  Double-tap the hotkey for hands-free mode; tap again to finish, Esc to cancel.
  Hold the hotkey together with Control and speak an instruction: the selected text is rewritten
  (or, with nothing selected, the request is answered at the cursor).

Everything runs on this Mac. Speech recognition is Parakeet and Whisper, both from one library
built out of whisper.cpp (see whisper/); clean-up and commands are a small language model (see
polish.py). Audio exists only while you dictate and is deleted right after — unless you ask for
the recordings to be kept (history and keep_audio), for the corrections on the settings page.

Start it through ./hark, from the terminal app that has the Microphone and Accessibility
permissions: a script has no identity of its own, so macOS attributes its permissions to
the app that launched it.
"""

import ctypes
import difflib
import fcntl
import importlib.util
import json
import math
import os
import queue
import re
import signal
import struct
import subprocess
import sys
import tempfile
import threading
import time
import tomllib
import traceback
import unicodedata
from array import array
from collections import deque
from pathlib import Path
from types import SimpleNamespace

import ApplicationServices as AX  # the Accessibility API lives here
import objc
import Quartz
from AppKit import (
    NSApplication, NSApplicationActivationPolicyAccessory, NSBackingStoreBuffered, NSBezierPath, NSColor,
    NSEvent, NSEventMaskFlagsChanged, NSEventMaskKeyDown, NSEventTypeKeyDown, NSFont, NSFontAttributeName,
    NSFontWeightMedium, NSForegroundColorAttributeName, NSGraphicsContext, NSImage, NSInsetRect, NSLineCapStyleRound,
    NSMakeRect, NSMenu, NSMenuItem,
    NSPanel, NSPasteboard, NSPasteboardContentsCurrentHostOnly, NSPasteboardItem, NSPasteboardTypeString,
    NSRunningApplication, NSScreen, NSSound,
    NSStatusBar, NSStatusWindowLevel, NSView, NSWindowCollectionBehaviorCanJoinAllSpaces,
    NSWindowCollectionBehaviorFullScreenAuxiliary, NSWindowCollectionBehaviorIgnoresCycle,
    NSWindowCollectionBehaviorStationary, NSWindowStyleMaskBorderless, NSWindowStyleMaskNonactivatingPanel,
    NSWindingRuleEvenOdd, NSWorkspace, NSWorkspaceDidTerminateApplicationNotification,
)
from Foundation import (
    NSActivityUserInitiatedAllowingIdleSystemSleep, NSBundle, NSData,
    NSDistributedNotificationCenter, NSObject, NSProcessInfo, NSRunLoop, NSRunLoopCommonModes, NSString, NSTimer, NSURL,
    NSUserDefaults,
)
from PyObjCTools import AppHelper, MachSignals

HOME = Path(os.environ.get("HARK_HOME") or Path(__file__).resolve().parent)
CONFIG = Path.home() / ".config/hark/config.toml"
DICTIONARY = CONFIG.parent / "dictionary.txt"
STATE = Path.home() / "Library/Application Support/Hark"
LIBRARY = HOME / "whisper/build/libhark-whisper.dylib"
RATE = 16000  # samples per second that speech models expect
DEBUG_KEYS = os.environ.get("HARK_DEBUG_KEYS") == "1"  # log what the hotkey detector sees (modifier keys only)


LOG_ASIDE = False  # True while a command runs whose standard output is its answer (transcribe, polish): the log goes to standard error


def log(message):
    try:
        print(time.strftime("%Y-%m-%d %H:%M:%S"), message, file=sys.stderr if LOG_ASIDE else None, flush=True)
    except OSError:
        pass  # a log that cannot be written (the disk is full) must never cost a dictation


def leave(code):
    """Exit without C++ static destructors: ggml's Metal backend asserts in its global teardown
    while a model is loaded, and the kernel reclaims everything anyway."""
    try:
        if SPEAKERS is not None:
            SPEAKERS.restore()
        settle()  # a transcript still on loan to the clipboard would vanish with us
        sys.stdout.flush()
        sys.stderr.flush()
    finally:
        os._exit(code)


def uptime():
    """Seconds since boot with sleep included. time.monotonic() stands still while the Mac sleeps:
    a night with the lid closed would count as no pause at all."""
    return time.clock_gettime(time.CLOCK_MONOTONIC)


def guarded(function):
    """AppKit callbacks must not raise into Objective-C; log the traceback and carry on."""
    def wrapper(*args):
        try:
            return function(*args)
        except Exception:
            log("internal error:\n" + traceback.format_exc())
    return wrapper


def timer(delay, function, repeats=False):
    """A main-thread timer that also fires while a menu is open. Cancel with .invalidate()."""
    call = guarded(function)

    def fire(_timer):  # the block must return nothing, whatever the function returns
        call()
    made = NSTimer.timerWithTimeInterval_repeats_block_(delay, repeats, fire)
    NSRunLoop.mainRunLoop().addTimer_forMode_(made, NSRunLoopCommonModes)
    return made


def on_main(function, *args):
    AppHelper.callAfter(guarded(function), *args)


# ---------------------------------------------------------------------------- config

CLEANUP_MODELS = ("models/qwen4-mtplx/pack", "models/cleanup")   # what cleanup_model = "auto" looks for, best first

DEFAULTS = {
    "hotkey": "fn",                 # fn | rightOption | rightCommand | rightControl | rightShift
    "language": "en",               # spoken language ("en", "zh", "de", …) or "auto"
    "vocabulary": "",               # names and jargon, comma separated (see also dictionary.txt)
    "engine": "auto",               # auto (Parakeet, with Whisper for what Parakeet is weak at) | parakeet | whisper
    "model": "models/ggml-large-v3-turbo.bin",                   # Whisper
    "parakeet_model": "models/ggml-parakeet-tdt-0.6b-v3-q8_0.bin",
    "cleanup": "light",             # none (as heard) | light (fillers, corrections, grammar, lists) | medium (also reworded)
    "cleanup_model": "auto",        # folder holding that model; auto = Qwen 4 if installed, else the small one; "" = never load it
    "style": "auto",                # auto (by app) | neutral | casual | formal | code
    "context": True,                # look at the text around the cursor for spacing, casing and the final full stop; in a browser, at which website is in front (for the style)
    "insert": "type",               # type (key presses that carry the text; the clipboard is left alone) | paste (clipboard + ⌘V)
    "restore_clipboard": True,      # put your previous clipboard back after pasting
    "trailing_space": True,         # where the cursor's surroundings are unknown, end with a space
    "hands_free": True,             # double-tap the hotkey to record without holding
    "sounds": True,
    "mute_while_recording": False,  # silence the speakers while the microphone is open
    "press_enter": False,           # ending a dictation with "press enter" presses Return after the text
    "history": False,               # keep what you dictate in history.jsonl (`hark history`)
    "keep_audio": False,            # with history: keep each dictation's recording too (kept/), to play and correct on the settings page
    "keep_audio_mb": 1000,          # the most room for kept recordings without a correction; beyond it the oldest go
    "log_transcripts": False,       # off: the log records timings only, never what you said
    "styles": {},                   # "App name" = "casual" — overrides the built-in choices
    "inserts": {},                  # "App name" or "website.com" = "type", "keys" or "paste" — overrides `insert` there
    "snippets": {},                 # "what you say" = "what gets inserted"
    "replacements": {},             # "what it writes" = "what you want"
    "transforms": {                 # menu → Transform Selection: a stored instruction, no speaking
        "Polish": "Rewrite this so it is clearer and more concise. Keep my meaning and my tone.",
        "Turn into a prompt": "Turn these rough notes into a clear, well-structured prompt for an AI assistant.",
    },
}
STYLES = ("neutral", "casual", "very casual", "formal", "code")
INSERTS = {"type": "Type — as key presses; the clipboard is left alone",
           "keys": "Key by key — a real key for every character, as a remote desktop or a VM needs it; plain characters only",
           "paste": "Paste — through the clipboard and ⌘V"}
LEVELS = {"none": "None — exactly as heard", "light": "Light — fillers, corrections, grammar, lists", "medium": "Medium — also reworded for clarity"}
LANGUAGES = frozenset(  # what Whisper accepts as `language`: the codes and the names in whisper.cpp's table
    "en zh de es ru ko fr ja pt tr pl ca nl ar sv it id hi fi vi he uk el ms cs ro da hu ta no th ur hr bg lt la mi ml cy sk te fa lv bn sr az "
    "sl kn et mk br eu is hy ne mn bs kk sq sw gl mr pa si km sn yo so af oc ka be tg sd gu am yi lo uz fo ht ps tk nn mt sa lb my bo tl mg as "
    "tt haw ln ha ba jw su yue".split()
    + "english,chinese,german,spanish,russian,korean,french,japanese,portuguese,turkish,polish,catalan,dutch,arabic,swedish,italian,indonesian,"
      "hindi,finnish,vietnamese,hebrew,ukrainian,greek,malay,czech,romanian,danish,hungarian,tamil,norwegian,thai,urdu,croatian,bulgarian,"
      "lithuanian,latin,maori,malayalam,welsh,slovak,telugu,persian,latvian,bengali,serbian,azerbaijani,slovenian,kannada,estonian,macedonian,"
      "breton,basque,icelandic,armenian,nepali,mongolian,bosnian,kazakh,albanian,swahili,galician,marathi,punjabi,sinhala,khmer,shona,yoruba,"
      "somali,afrikaans,occitan,georgian,belarusian,tajik,sindhi,gujarati,amharic,yiddish,lao,uzbek,faroese,haitian creole,pashto,turkmen,"
      "nynorsk,maltese,sanskrit,luxembourgish,myanmar,tibetan,tagalog,malagasy,assamese,tatar,hawaiian,lingala,hausa,bashkir,javanese,"
      "sundanese,cantonese".split(","))
REWORD = ("This is dictated text. Remove filler words and false starts, apply the speaker's own corrections, fix grammar and "
          "punctuation, and reword it for clarity and conciseness. Keep the meaning, every fact and the tone.")

FN, COMMAND, OPTION, CONTROL, SHIFT = 1 << 23, 1 << 20, 1 << 19, 1 << 18, 1 << 17
# name → (label, key code, flag bit set while that physical key is down, generic modifier).
# Right-hand modifiers are told apart from left-hand ones by device-dependent bits (IOLLEvent.h).
HOTKEYS = {
    "fn": ("fn", 63, FN, FN),
    "rightoption": ("right ⌥", 61, 0x40, OPTION),
    "rightcommand": ("right ⌘", 54, 0x10, COMMAND),
    "rightcontrol": ("right ⌃", 62, 0x2000, CONTROL),
    "rightshift": ("right ⇧", 60, 0x04, SHIFT),
}

# Bundle identifiers (or their prefixes) → the tone that suits what people write there.
APP_STYLES = {
    "com.tinyspeck.slackmacgap": "casual", "com.apple.MobileSMS": "casual", "com.hnc.Discord": "casual",
    "net.whatsapp.WhatsApp": "casual", "ru.keepcoder.Telegram": "casual", "org.whispersystems.signal-desktop": "casual",
    "com.apple.mail": "formal", "com.microsoft.Outlook": "formal",
    "com.googlecode.iterm2": "code", "com.apple.Terminal": "code", "com.mitchellh.ghostty": "code",
    "dev.warp.Warp-Stable": "code", "net.kovidgoyal.kitty": "code", "com.github.wez.wezterm": "code",
    "com.microsoft.VSCode": "code", "com.apple.dt.Xcode": "code", "dev.zed.Zed": "code", "com.jetbrains": "code",
    "com.todesktop.230313mzl4w4u92": "code",  # Cursor
}
# Terminals expose their whole screen as "the text field"; what precedes the cursor there is not prose.
TERMINALS = ("com.googlecode.iterm2", "com.apple.Terminal", "com.mitchellh.ghostty", "dev.warp.Warp",  # (each also the beginning of its other builds' names)
             "net.kovidgoyal.kitty", "com.github.wez.wezterm", "org.alacritty")
# In a browser the page decides the tone, not the browser: its host name (or a domain above it) → style.
BROWSERS = ("com.apple.Safari", "com.google.Chrome", "company.thebrowser.Browser", "company.thebrowser.dia", "com.brave.Browser", "org.mozilla.nightly",
            "org.chromium.Chromium", "com.kagi.kagimac", "com.duckduckgo.macos.browser", "app.zen-browser.zen",
            "com.microsoft.edgemac", "org.mozilla.firefox", "com.operasoftware.Opera", "com.vivaldi.Vivaldi")
SITE_STYLES = {
    "app.slack.com": "casual", "web.whatsapp.com": "casual", "discord.com": "casual", "web.telegram.org": "casual",
    "messages.google.com": "casual", "chat.google.com": "casual", "messenger.com": "casual", "teams.microsoft.com": "casual",
    "mail.google.com": "formal", "outlook.office.com": "formal", "outlook.office365.com": "formal", "outlook.live.com": "formal",
}


def load_config():
    """Missing file → defaults. Unknown keys are reported, wrong types are errors."""
    values, written = dict(DEFAULTS), ()
    if CONFIG.exists():
        with CONFIG.open("rb") as file:
            written = tomllib.load(file)
            for key, value in written.items():
                if key == "cleanup" and isinstance(value, bool):
                    value = "light" if value else "none"  # how earlier versions wrote it
                if key not in DEFAULTS:
                    print(f"config: ignoring unknown key “{key}”", file=sys.stderr)
                elif type(value) is not type(DEFAULTS[key]):
                    raise ValueError(f"{key} must be a {type(DEFAULTS[key]).__name__}")
                else:
                    values[key] = value
    if values["hotkey"].lower() not in HOTKEYS:
        raise ValueError(f"unknown hotkey “{values['hotkey']}” (use fn, rightOption, rightCommand, rightControl or rightShift)")
    if values["style"] not in ("auto", *STYLES):
        raise ValueError("style must be auto, " + ", ".join(STYLES))
    for table in ("styles", "inserts", "snippets", "replacements", "transforms"):
        for name, entry in values[table].items():
            if isinstance(entry, dict):  # com.apple.Notes = "casual" is read as a table inside a table
                raise ValueError(f"[{table}]: put the name that begins with “{name}.” in quotes")
            if name in DEFAULTS and name not in written and type(entry) is type(DEFAULTS[name]):
                if not isinstance(entry, str):  # history = true at the end of the file: no table has entries like that
                    raise ValueError(f"“{name}” is written below [{table}], where it is read as one of its entries: move that line above the first [table]")
                print(f"config: “{name}” below [{table}] is one of its entries, not the setting (settings go above the first [table])", file=sys.stderr)
    for app, style in values["styles"].items():
        if style not in STYLES:
            raise ValueError(f"styles: “{app}” must be one of " + ", ".join(STYLES))
    if values["cleanup"] not in LEVELS:
        raise ValueError("cleanup must be " + ", ".join(LEVELS))
    if values["insert"] not in INSERTS:
        raise ValueError("insert must be " + " or ".join(INSERTS))
    for app, way in values["inserts"].items():
        if way not in INSERTS:
            raise ValueError(f"inserts: “{app}” must be " + " or ".join(INSERTS))
    if values["keep_audio_mb"] < 1:
        raise ValueError("keep_audio_mb must be 1 or more (megabytes)")
    if values["engine"] not in ("auto", "parakeet", "whisper"):
        raise ValueError("engine must be auto, parakeet or whisper")
    if values["language"].strip().lower() not in ("", "auto", *LANGUAGES):  # ("en-US", "cn": Whisper would refuse them at start)
        raise ValueError(f"unknown language “{values['language']}” (use a code such as en, de, zh or ja, or auto)")
    if values["cleanup_model"].strip().lower() == "auto":
        values["cleanup_model"] = next((name for name in CLEANUP_MODELS if (HOME / name).exists()), CLEANUP_MODELS[-1])
    for key in ("model", "parakeet_model", "cleanup_model"):
        if values[key]:
            path = Path(values[key]).expanduser()
            values[key] = path if path.is_absolute() else HOME / path
        elif key != "cleanup_model":
            raise ValueError(f"{key} must name a model file")
    return SimpleNamespace(**values)


def save_setting(key, value):
    """Changes one top-level `key = value` line of the config file and leaves the rest alone. The
    first change starts from the commented example, the way `hark config` does. Raises, with the
    file as it was, when it cannot be written, when one line cannot make the change, or when the
    file has a mistake in it (Hark could not read the setting back from it anyway)."""
    example = HOME / "config.example.toml"
    source = CONFIG if CONFIG.exists() else example if example.exists() else None
    text = ""
    if source:
        with source.open(newline="") as file:  # line ends as they are: a file with Windows line ends keeps them. (Not
            text = file.read()                 # read_text(newline=""): Python 3.12 does not have that argument.)
    newline = "\r\n" if "\r\n" in text else "\n"
    line = f"{key} = {json.dumps(value, ensure_ascii=False)}"  # JSON spells booleans and plain strings the way TOML does (escaped, 😀 would not be TOML)
    table = re.search(r"^[ \t]*\[", text, re.MULTILINE)  # top-level keys come before the first [table], indented or not
    head, tail = (text[:table.start()], text[table.start():]) if table else (text, "")

    def read(source):
        try:
            return tomllib.loads(source)
        except tomllib.TOMLDecodeError:
            return None
    for start in ("", r"#[ \t]*"):  # the line that sets it, or else the commented one that shows the default
        pattern = rf'''^[ \t]*{start}["']?{re.escape(key)}["']?[ \t]*=[^#\r\n]*?(?=[ \t]*(?:#.*)?\r?$)'''  # a comment after the value stays
        found = next((found for found in re.finditer(pattern, head, re.MULTILINE)  # "# style = whatever suits the app" is a remark: it stays
                      if not start or key in (read(found.group().lstrip("# \t")) or ())), None)
        if found:
            head = head[:found.start()] + line + head[found.end():]
            break
    else:
        head = (head.rstrip() + newline if head.strip() else "") + line + newline + (newline if tail else "")
    was, now = read(text), read(head + tail)
    if was is None:
        raise ValueError(f"{CONFIG} has a mistake in it: correct it first (Edit Config… in the menu)")
    if now != {**was, key: value}:  # a """ string in the way, a value TOML cannot hold: never a file that reads differently from what was meant
        raise ValueError(f"{key} cannot be changed in {CONFIG} by rewriting one line")
    target = Path(os.path.realpath(CONFIG))  # a symlinked dotfile stays a symlink
    target.parent.mkdir(parents=True, exist_ok=True)
    if target.exists() and not os.access(target, os.W_OK):
        raise PermissionError(f"{target} is read-only")
    fresh = target.with_name(target.name + ".new")
    try:  # all of it or none of it: a write that fails half-way (a full disk) must not cost the settings already there
        fresh.write_text(head + tail, newline="")
        if target.exists():
            os.chmod(fresh, target.stat().st_mode & 0o7777)
        os.replace(fresh, target)
    finally:
        fresh.unlink(missing_ok=True)  # (gone already when all went well)


_dictionary = (None, ())


def dictionary(config):
    """Names and jargon to spell right: `vocabulary` from the config plus one entry per line of
    dictionary.txt (`hark add WORD`). Re-read whenever the file changes."""
    global _dictionary
    try:
        stamp = DICTIONARY.stat().st_mtime_ns
    except OSError:
        stamp = 0
    if _dictionary[0] != stamp:
        words = config.vocabulary.split(",")
        if stamp:
            try:
                words += [line for line in DICTIONARY.read_text(encoding="utf-8-sig").splitlines() if not line.lstrip().startswith("#")]
            except (UnicodeDecodeError, OSError) as problem:  # another encoding, or not readable: do without the list rather than fail every dictation
                log(f"{DICTIONARY} is ignored: " + ("it is not UTF-8 text (save it as UTF-8)" if isinstance(problem, UnicodeDecodeError) else str(problem)))
        _dictionary = (stamp, tuple(dict.fromkeys(word.strip() for word in words if word.strip())))
    return _dictionary[1]


def dictionary_file():
    """The dictionary's path, creating the file with a word of explanation the first time."""
    if not DICTIONARY.exists():
        DICTIONARY.parent.mkdir(parents=True, exist_ok=True)
        DICTIONARY.write_text("# Names and jargon Hark should spell exactly like this, one per line. Used from the next dictation on.\n")
    return DICTIONARY


def remember(word):
    """Adds one spelling to the dictionary. False if it was there already (or is not a usable entry)."""
    word = " ".join(word.split())
    try:
        text = dictionary_file().read_text(encoding="utf-8-sig")
    except UnicodeDecodeError:
        raise ValueError(f"{DICTIONARY} is not UTF-8 text: save it as UTF-8 first") from None
    if not word or word.startswith("#") or word in text.splitlines():
        return False
    DICTIONARY.write_text(text + ("" if text.endswith("\n") else "\n") + word + "\n")
    return True


def record(entry):
    """One line per dictation in a file only you can read. Only with `history = true`."""
    with open(os.open(STATE / "history.jsonl", os.O_WRONLY | os.O_APPEND | os.O_CREAT, 0o600), "a") as file:
        file.write(json.dumps(entry, ensure_ascii=False) + "\n")


# ---------------------------------------------------------------------------- macOS glue

# AVFoundation is reached directly, without the pyobjc-framework-AVFoundation package.
objc.loadBundle("AVFoundation", {}, bundle_path="/System/Library/Frameworks/AVFoundation.framework")
AVAudioRecorder = objc.lookUpClass("AVAudioRecorder")
AVCaptureDevice = objc.lookUpClass("AVCaptureDevice")
objc.registerMetaDataForSelector(  # the completion handler is a block taking one BOOL
    b"AVCaptureDevice", b"requestAccessForMediaType:completionHandler:",
    {"arguments": {3: {"callable": {"retval": {"type": b"v"}, "arguments": {0: {"type": b"^v"}, 1: {"type": b"Z"}}}}}})


def can_control():
    """Accessibility permission: needed to watch the hotkey, to paste, and to read the cursor's surroundings."""
    return bool(AX.AXIsProcessTrusted())


def ask_to_control():
    AX.AXIsProcessTrustedWithOptions({"AXTrustedCheckOptionPrompt": True})


def microphone():
    """'allowed', 'ask' (macOS has not asked yet) or 'denied'."""
    return {0: "ask", 3: "allowed"}.get(AVCaptureDevice.authorizationStatusForMediaType_("soun"), "denied")


def host_app():
    """The app macOS holds responsible for this process — the one whose permissions we use."""
    try:
        lookup = ctypes.CDLL(None).responsibility_get_pid_responsible_for_pid
        lookup.restype = ctypes.c_int
        pid = lookup(os.getpid())
    except AttributeError:
        return None
    return NSRunningApplication.runningApplicationWithProcessIdentifier_(pid) if pid > 0 and pid != os.getpid() else None


HOST = host_app()
HOST_NAME = str(HOST.localizedName()) if HOST else "your terminal app"


def host_identity():
    """(bundle identifier, name) of the app this process belongs to. Two empty strings when it belongs to none
    that macOS knows by an identifier: the shell of an AI coding agent inside a desktop app, a background job."""
    app = " ".join(str(HOST.bundleIdentifier() or "").split()) if HOST else ""
    return (app, " ".join(str(HOST.localizedName() or "").split()) or app) if app else ("", "")


_recorded = None


def record_host():
    """Writes down which app this Hark runs under and whether it has its permissions, for `hark doctor` and the
    launcher: they run in other processes, often in another app's shell, where macOS would answer for that app
    instead. Plain lines of the form key=value, which zsh reads without a parser. The pid tells the record of
    the running Hark from one that an earlier run left behind; that one stays, because `hark start` reads from
    it which app holds Hark's permissions. Called at launch and every two seconds; written when an answer changed."""
    global _recorded
    app, name = host_identity()
    lines = [f"pid={os.getpid()}", f"app={app}", f"name={name}", f"accessibility={'yes' if can_control() else 'no'}", f"microphone={microphone()}"]
    if lines == _recorded:
        return
    try:
        (STATE / "hark.host.new").write_text("\n".join(lines) + "\n", encoding="utf-8")
        os.replace(STATE / "hark.host.new", STATE / "hark.host")  # in one step: a reader never finds half a record
        _recorded = lines
    except (OSError, ValueError):
        pass  # a record that cannot be written (the disk is full, a name that is no text) must never cost a dictation, or the start


def host_record():
    """What the last Hark wrote down about itself (see record_host), as a dict; empty when there is no record."""
    try:
        lines = (STATE / "hark.host").read_text(encoding="utf-8").splitlines()
    except (OSError, UnicodeDecodeError):
        return {}
    return dict(line.split("=", 1) for line in lines if "=" in line)


def running():
    """The pid of the Hark that is running, or None: found the way the launcher finds it."""
    try:
        pid = int((STATE / "hark.pid").read_text())
        os.kill(pid, 0)
    except (OSError, ValueError):
        return None
    command = subprocess.run(["/bin/ps", "-o", "command=", "-p", str(pid)], capture_output=True, text=True).stdout
    return pid if command.strip().endswith("/hark.py run") else None


def secure_input():
    """The name of the app that has secure input switched on (a password field, a terminal's
    Secure Keyboard Entry), or "". While it is on, key presses are hidden from every other program:
    Esc and the "another key" rule do not reach Hark."""
    session = Quartz.CGSessionCopyCurrentDictionary() or {}
    pid = session.get("kCGSSessionSecureInputPID")
    if not pid:
        return ""
    app = NSRunningApplication.runningApplicationWithProcessIdentifier_(pid)
    return str(app.localizedName() or "") if app is not None and app.localizedName() else "an app"


def locked():
    """The screen is locked: no dictation starts until it is unlocked."""
    return bool((Quartz.CGSessionCopyCurrentDictionary() or {}).get("CGSSessionScreenIsLocked"))


def globe_key_hint():
    """The system's own 🌐/fn action fires when the key is released, on top of dictation."""
    # 0 = Do Nothing, 1 = Change Input Source, 2 = Show Emoji & Symbols, 3 = Start Dictation
    if Quartz.CFPreferencesCopyAppValue("AppleFnUsageType", "com.apple.HIToolbox") == 0:
        return None
    return "releasing fn also triggers the system 🌐 action — set System Settings → Keyboard → “Press 🌐 key to” → Do Nothing"


def frontmost():
    """The app that will receive the text. Main thread."""
    app = NSWorkspace.sharedWorkspace().frontmostApplication()
    if app is None:
        return None
    return SimpleNamespace(app=str(app.localizedName() or ""), bundle=str(app.bundleIdentifier() or ""),
                           pid=app.processIdentifier(), role="", kind="", before="", after="", selection="", known=False, site="")


def read_focus(where, limit=200):
    """Fills in what the focused text field tells Accessibility: the selection and the characters
    around the cursor. Read-only, any thread; apps that expose nothing leave `where` as it was."""
    element = AX.AXUIElementCreateApplication(where.pid)
    AX.AXUIElementSetMessagingTimeout(element, 0.25)  # never wait on a hung app
    error, focused = AX.AXUIElementCopyAttributeValue(element, "AXFocusedUIElement", None)
    if error or focused is None:
        return

    def attribute(name):
        error, value = AX.AXUIElementCopyAttributeValue(focused, name, None)
        return None if error else value

    def text(start, count):
        if count <= 0:
            return ""
        span = AX.AXValueCreate(AX.kAXValueTypeCFRange, (start, count))
        error, value = AX.AXUIElementCopyParameterizedAttributeValue(focused, "AXStringForRange", span, None)
        return str(value) if not error and isinstance(value, str) else None

    where.kind = str(attribute("AXRole") or "")
    where.role = str(attribute("AXSubrole") or where.kind)
    if where.role == "AXSecureTextField":
        return
    selection = attribute("AXSelectedText")
    if isinstance(selection, str):
        where.selection = str(selection)
    span = attribute("AXSelectedTextRange")
    if span is None:
        return
    ok, caret = AX.AXValueGetValue(span, AX.kAXValueTypeCFRange, None)
    if not ok or caret is None:
        return
    location, length = caret
    before = text(max(0, location - limit), min(limit, location))
    if before is not None:
        where.before, where.after = before, text(location + length, 20) or ""
        where.known = not terminal(where.bundle)


def focus_kind(pid):
    """What Accessibility calls the thing that has the focus in that app (AXTextArea, AXButton,
    AXWebArea …), or "" where the app does not say. Asked on the main thread as a text is about to
    go in, when it decides between typing and pasting: an app that hangs costs half a second."""
    element = AX.AXUIElementCreateApplication(pid)
    AX.AXUIElementSetMessagingTimeout(element, 0.25)
    error, focused = AX.AXUIElementCopyAttributeValue(element, "AXFocusedUIElement", None)
    if error or focused is None:
        return ""
    AX.AXUIElementSetMessagingTimeout(focused, 0.25)
    error, role = AX.AXUIElementCopyAttributeValue(focused, "AXRole", None)
    return "" if error else str(role or "")


def read_site(where):
    """In a browser: the host name of the page that has the focus, found by walking up from the
    focused element to its web area. Read-only, any thread; a browser that tells nothing leaves it empty."""
    if not where.bundle.startswith(BROWSERS):
        return
    application = AX.AXUIElementCreateApplication(where.pid)
    AX.AXUIElementSetMessagingTimeout(application, 0.25)
    error, element = AX.AXUIElementCopyAttributeValue(application, "AXFocusedUIElement", None)
    for _ in range(40):
        if error or element is None:
            return
        AX.AXUIElementSetMessagingTimeout(element, 0.1)
        error, role = AX.AXUIElementCopyAttributeValue(element, "AXRole", None)
        if not error and role == "AXWebArea":
            error, url = AX.AXUIElementCopyAttributeValue(element, "AXURL", None)
            if not error and url is not None and url.host():
                where.site = str(url.host()).lower()
                return
        error, element = AX.AXUIElementCopyAttributeValue(element, "AXParent", None)


_audio = ctypes.CDLL("/System/Library/Frameworks/CoreAudio.framework/CoreAudio")


class _Address(ctypes.Structure):
    _fields_ = [("selector", ctypes.c_uint32), ("scope", ctypes.c_uint32), ("element", ctypes.c_uint32)]


def audio_property(device, selector, scope, value=None):
    """Reads (value=None) or writes one 32-bit CoreAudio property. None when the device lacks it."""
    address = _Address(*(int.from_bytes(code.encode(), "big") for code in (selector, scope)), 0)
    box, size = ctypes.c_uint32(value or 0), ctypes.c_uint32(4)
    if value is None:
        status = _audio.AudioObjectGetPropertyData(ctypes.c_uint32(device), ctypes.byref(address), 0, None, ctypes.byref(size), ctypes.byref(box))
    else:
        status = _audio.AudioObjectSetPropertyData(ctypes.c_uint32(device), ctypes.byref(address), 0, None, size, ctypes.byref(box))
    return box.value if status == 0 else None


class Speakers:
    """Mutes the system output while recording, so music or a call does not end up in the dictation."""

    def __init__(self):
        self.mark = STATE / "muted"  # survives a crash: the next start un-mutes
        self.device = None
        if self.mark.exists():
            self.device = audio_property(1, "dOut", "glob")
            self.restore()

    def mute(self):
        device = audio_property(1, "dOut", "glob")  # the default output device
        if device and audio_property(device, "mute", "outp") == 0 and audio_property(device, "mute", "outp", 1) is not None:
            self.device = device
            self.mark.touch()

    def restore(self):
        if self.device:
            audio_property(self.device, "mute", "outp", 0)
        self.device = None
        self.mark.unlink(missing_ok=True)


SPEAKERS = None  # set by run(); leave() un-mutes through it


# ---------------------------------------------------------------------------- audio

def read_wav(path):
    """16 kHz mono samples as float32 bytes, from the 32-bit float WAVs that the recorder and afconvert write."""
    data = Path(path).read_bytes()
    if data[:4] != b"RIFF" or data[8:12] != b"WAVE":
        raise ValueError("not a WAV file")
    form, body, position = None, None, 12
    while position + 8 <= len(data):
        chunk, size = data[position:position + 4], struct.unpack_from("<I", data, position + 4)[0]
        content = data[position + 8:position + 8 + size]
        if chunk == b"fmt ":
            form = content
        elif chunk == b"data":
            body = content
            break
        position += 8 + size + (size & 1)
    if form is None or body is None:
        raise ValueError("WAV file has no audio")
    tag, channels, rate, _, _, bits = struct.unpack_from("<HHIIHH", form)
    if tag == 0xFFFE:  # WAVE_FORMAT_EXTENSIBLE keeps the real format in the sub-format field
        tag = struct.unpack_from("<H", form, 24)[0]
    if (channels, rate) != (1, RATE):
        raise ValueError(f"expected 16 kHz mono audio, got {rate} Hz × {channels}")
    if tag == 3 and bits == 32:
        return body[:len(body) // 4 * 4]
    raise ValueError(f"unsupported WAV encoding (format {tag}, {bits} bits)")


def wav16(samples, rest=lambda: None):
    """Float32 samples at RATE → the bytes of a WAV file with 16-bit samples: half the size, and what
    recordings are kept as. Pure Python, so it is done one second of sound at a time, with `rest`
    called in between: a thread that does this beside the app lets the app go first."""
    floats, pcm = array("f"), array("h")
    floats.frombytes(samples[:len(samples) // 4 * 4])
    for start in range(0, len(floats), RATE):
        second = floats[start:start + RATE]
        if max(second) <= 1.0 and min(second) >= -1.0:  # nearly always (a sample that is not a number may fail here: that costs the recording)
            pcm.extend([int(value * 32767.0) for value in second])
        else:
            pcm.extend([int(max(-1.0, min(1.0, value)) * 32767.0) for value in second])
        rest()
    if sys.byteorder == "big":
        pcm.byteswap()
    data = pcm.tobytes()
    return b"RIFF" + struct.pack("<I4s4sIHHIIHH4sI", 36 + len(data), b"WAVE", b"fmt ", 16, 1, 1, RATE, RATE * 2, 2, 16, b"data", len(data)) + data


class Keeper:
    """Keeps the recordings of dictations, when history and keep_audio are both on: for the
    corrections on the settings page (settings_data.py has the files' side: kept/<id>.wav, the
    size limit). A thread of its own writes each recording a moment after its text has gone in:
    nothing waits for it, and whatever fails costs that one recording, never a dictation."""

    PAUSE = 1.0  # seconds before a recording is written: by then its text is in

    def __init__(self):
        self.jobs = queue.SimpleQueue()
        self.thread = None  # started with the first recording there is to keep

    def keep(self, name, samples, megabytes):
        """Main thread: takes the recording of the history entry `name` and returns at once."""
        if self.thread is None:
            self.thread = threading.Thread(target=self._work, name="hark-keeper", daemon=True)
            self.thread.start()
        self.jobs.put((time.monotonic() + self.PAUSE, name, samples, megabytes))

    def _work(self):
        while True:
            due, name, samples, megabytes = self.jobs.get()
            try:
                time.sleep(max(0.0, due - time.monotonic()))
                import settings_data  # only when there is something to keep: Hark starts without it
                if settings_data.keep(STATE, name, wav16(samples, rest=lambda: time.sleep(0.002))):
                    settings_data.trim(STATE, megabytes * 1_000_000)
            except Exception as problem:  # (an OSError names a file, never what was said)
                log(f"a recording could not be kept: {problem if isinstance(problem, OSError) else type(problem).__name__}")
            samples = None  # (a long recording is not held on to until the next one comes)


def loudest(pcm):
    """RMS of the loudest 100 ms: tells "someone spoke" from "the key was held in a quiet room"."""
    samples = array("f")
    samples.frombytes(pcm)
    window, best = RATE // 10, 0.0
    for start in range(0, len(samples) - window + 1, window):
        piece = samples[start:start + window]
        best = max(best, math.sumprod(piece, piece))
    return math.sqrt(best / window)


# The recorder's level meter, in dBFS, as the HUD reads it while a recording shows. For comparison:
# clean() draws the line between a soft voice and room noise at an RMS of 0.01, which is −40 dB, and
# the HUD's bars start at −55 dB.
VOICE = -35.0   # a recording whose loudest reading is over this had someone speaking
ROOM = -45.0    # a reading under this, and …
DROP = 20.0     # … this far under the loudest of its recording, is the room and not the voice


def hushed(readings, loud, now):
    """For how long a recording has been quiet as it ends, going by the level meter: `readings` are
    its latest (when, dBFS) pairs, oldest first, `loud` the loudest reading of the whole recording.
    Counted back from `now` to the last sound, and only as far as the readings follow each other
    closely: a hole in them could hide a word — so never more than the readings span (Hark.hear()
    keeps half a second). None when the meter never heard anyone speak."""
    if loud < VOICE:
        return None
    quiet, since = min(ROOM, loud - DROP), now
    for when, level in reversed(readings):
        if level >= quiet or since - when > 0.08:  # (0.08 s: one reading of 30 a second may be missed, not two)
            break
        since = when
    return now - since


class Recorder:
    """Microphone capture. A fresh AVAudioRecorder per dictation (robust to AirPods and docks coming
    and going) writes a WAV into a private folder; it is read back and deleted as recording stops."""

    SETTINGS = {
        "AVFormatIDKey": 0x6C70636D,  # 'lpcm'
        "AVSampleRateKey": float(RATE),
        "AVNumberOfChannelsKey": 1,
        "AVLinearPCMBitDepthKey": 32,
        "AVLinearPCMIsFloatKey": True,
        "AVLinearPCMIsBigEndianKey": False,
    }

    def __init__(self):
        self.folder = STATE / "recording"
        self.folder.mkdir(parents=True, exist_ok=True)
        self.folder.chmod(0o700)
        for stale in self.folder.glob("*.wav"):  # left behind only if a previous run was killed mid-sentence
            stale.unlink()
        self.lock = threading.Lock()
        self.recorder = None
        self.path = None
        self.stopped = 0.0               # when the latest recording ended
        self.jobs = queue.SimpleQueue()  # start and stop run in order, off the main thread
        self.hurry = threading.Event()   # set by start(): a tail still being waited out ends at once
        threading.Thread(target=self._work, daemon=True).start()

    def _work(self):
        while True:
            job = self.jobs.get()
            with objc.autorelease_pool():
                job()

    def start(self, done):
        """Begins capturing; `done(error or None)` is called on the main thread."""
        def job():
            error = None
            try:
                path = self.folder / f"{time.time_ns()}.wav"
                made = AVAudioRecorder.alloc().initWithURL_settings_error_(NSURL.fileURLWithPath_(str(path)), self.SETTINGS, None)
                recorder = made[0] if isinstance(made, tuple) else made
                if recorder is None:
                    raise RuntimeError("could not create the audio recorder")
                recorder.setMeteringEnabled_(True)
                if not recorder.record():
                    raise RuntimeError("the microphone could not be opened")
                with self.lock:
                    self.recorder, self.path = recorder, path
            except Exception as problem:
                error = problem
            on_main(done, error)
        self.hurry.set()
        self.jobs.put(job)

    def stop(self, tail, done):
        """Stops after `tail` seconds (the last syllable is still in flight when the key comes up).
        `done(samples)` gets float32 bytes on the main thread, or None if nothing was recording."""
        def job():
            samples = None
            with self.lock:
                recorder, path, self.recorder, self.path = self.recorder, self.path, None, None
            if recorder is not None:
                try:
                    self.hurry.wait(tail)
                    recorder.stop()
                    self.stopped = time.monotonic()
                    samples = read_wav(path)
                except Exception as problem:
                    log(f"could not read the recording: {problem}")
                finally:
                    path.unlink(missing_ok=True)
            on_main(done, samples)
        self.hurry.clear()
        self.jobs.put(job)

    def level(self):
        """Loudness right now in dBFS (−160 = silence), for the level bars."""
        if not self.lock.acquire(blocking=False):
            return -160.0
        try:
            if self.recorder is None:
                return -160.0
            self.recorder.updateMeters()
            return self.recorder.averagePowerForChannel_(0)
        finally:
            self.lock.release()


# ---------------------------------------------------------------------------- speech engines
#
# Both come out of the library that whisper/build.sh makes. Every model parameter lives in the C
# shim next to it; Python only sees plain C functions that take float32 audio and return text.

def shim():
    if not LIBRARY.exists():
        raise RuntimeError("the speech library is not built yet — run: ./hark setup")
    library = ctypes.CDLL(str(LIBRARY))
    samples, text = ctypes.POINTER(ctypes.c_float), ctypes.c_char_p
    try:
        for name, extra in (("whisper", [text, text, ctypes.c_int]), ("parakeet", [])):
            load, run = getattr(library, f"hark_{name}_init"), getattr(library, f"hark_{name}_transcribe")
            load.restype, load.argtypes = ctypes.c_void_p, [text, ctypes.c_int]
            run.restype, run.argtypes = ctypes.c_int, [ctypes.c_void_p, samples, ctypes.c_int, *extra, text, ctypes.c_int]
        library.hark_warm.restype, library.hark_warm.argtypes = None, [ctypes.c_void_p]
    except AttributeError:
        raise RuntimeError("the speech library is older than this Hark — run: ./hark setup") from None
    return library


def listen(function, context, pcm, *settings):
    """float32 bytes at 16 kHz in; (bytes written or an error code, text) out. One call at a time
    for each model (the GIL is released meanwhile)."""
    count = len(pcm) // 4
    audio = (ctypes.c_float * count).from_buffer_copy(pcm)
    out = ctypes.create_string_buffer(256 * 1024)
    written = function(context, audio, count, *settings, out, len(out))
    return written, out.value.decode("utf-8", "replace")


class Whisper:
    """OpenAI's Whisper large-v3-turbo: every language, and it takes the dictionary as a hint."""

    def __init__(self, config):
        if not config.model.exists():
            raise RuntimeError(f"no Whisper model at {config.model} — run: ./hark setup")
        self.library = shim()
        self.context = self.library.hark_whisper_init(str(config.model).encode(), 1)
        if not self.context:
            raise RuntimeError(f"whisper could not load {config.model}")
        self.language = config.language.strip().lower().encode()
        self.label = "Whisper " + config.model.stem.removeprefix("ggml-")
        self.warm = lambda: self.library.hark_warm(self.context)

    def run(self, pcm, prompt):
        written, text = listen(self.library.hark_whisper_transcribe, self.context, pcm, self.language, prompt.encode() or None, 5)
        if written == -2:
            raise RuntimeError(f"whisper does not know the language “{self.language.decode()}” (use a code such as en, de or zh, or auto)")
        if written < 0:
            raise RuntimeError(f"whisper failed (code {written})")
        return text

    def transcribe(self, pcm, words=()):
        """`words` are spellings to prefer."""
        text = self.run(pcm, hint(words)[0])
        if words and echoed(text, words, len(pcm) / 4 / RATE):
            plain = self.run(pcm, "")  # without the hint: the same again means the names were really said
            if len(plain.split()) != len(text.split()) or difflib.SequenceMatcher(None, squash(plain), squash(text)).ratio() < 0.8:
                log("the transcript looked like an echo of the dictionary: using one made without it")
                return plain
        return text


class Parakeet:
    """NVIDIA's Parakeet TDT v3: several times faster than Whisper and at least as accurate on the
    25 European languages it knows. It picks the language by itself and takes no dictionary."""
    LANGUAGES = frozenset("bg cs da de el en es et fi fr hr hu it lt lv mt nl pl pt ro ru sk sl sv uk".split())

    def __init__(self, config):
        if not config.parakeet_model.exists():
            raise RuntimeError(f"no Parakeet model at {config.parakeet_model} — run: ./hark setup")
        self.library = shim()
        self.context = self.library.hark_parakeet_init(str(config.parakeet_model).encode(), 1)
        if not self.context:
            raise RuntimeError(f"parakeet could not load {config.parakeet_model}")
        self.label = "Parakeet v3"
        self.warm = lambda: self.library.hark_warm(self.context)

    def transcribe(self, pcm, words=()):
        written, text = listen(self.library.hark_parakeet_transcribe, self.context, pcm)
        if written < 0:
            raise RuntimeError(f"parakeet failed (code {written})")
        return text


def misread(text, language):
    """Parakeet has chosen the wrong language: letters of another alphabet than the one expected.
    (It does that to a single word or a noisy start now and then: “Ну.” for “No.”)"""
    cyrillic = any("\u0400" <= char <= "\u04ff" for char in text)
    greek = any("\u0370" <= char <= "\u03ff" for char in text)
    latin = any(char.isalpha() and char < "\u0370" for char in text)
    if language in ("bg", "ru", "uk"):
        return greek or latin and not cyrillic
    if language == "el":
        return cyrillic or latin and not greek
    return cyrillic or greek


# Parakeet spells most numbers out when the speech is spontaneous (“forty five percent”); Whisper
# writes them the way one would type them (“45%”). So Whisper is asked how the numbers are written.
SMALL = {word: value for value, word in enumerate("zero one two three four five six seven eight nine ten eleven twelve thirteen fourteen fifteen sixteen seventeen eighteen nineteen".split())}
SMALL.update({word: value for value, word in enumerate("first second third fourth fifth sixth seventh eighth ninth tenth eleventh twelfth thirteenth fourteenth fifteenth sixteenth seventeenth eighteenth nineteenth".split(), 1)}, oh=0)
TENS = {word: 10 * value for value, word in enumerate("twenty thirty forty fifty sixty seventy eighty ninety".split(), 2)}
TENS.update({word[:-1] + end: value for word, value in list(TENS.items()) for end in ("ieth", "ies")})  # twentieth, twenties
SCALES = {"hundred": 100, "thousand": 1000, "million": 10 ** 6, "billion": 10 ** 9, "trillion": 10 ** 12}
JOINTS = ("and", "a", "an", "point")  # inside a spoken number, adding no digit of their own
SIGNS = {"percent": "%", "dollar": "$", "dollars": "$", "cent": "$", "cents": "$", "euro": "€", "euros": "€", "pound": "£", "pounds": "£", "degree": "°", "degrees": "°"}
COUNTS = (SMALL.keys() | TENS.keys() | SCALES.keys() | {"percent"}) - {"one", "oh", "first", "second", "third"}  # words that are numbers and little else
SPOKEN = re.compile(r"\b(?:" + "|".join(sorted(COUNTS)) + r")\b", re.IGNORECASE)


def digits(words):
    """The digits a run of number words stands for, read the way people say them: “twenty twenty
    six” is 2026, “six hundred and six” 606, “three thirty” 330. None: this is not a number."""
    out, total, group, last = "", 0, 0, ""
    for word in words:
        value = SMALL.get(word, TENS.get(word))
        if value is None and word not in SCALES and word != "point":
            if word in JOINTS and (word != "and" or last == "scale"):  # “six hundred and six”, but not “three and four”
                continue
            return None
        if value is not None and last == "point" and word in SMALL:
            out += str(value)                                                  # point zero zero one
        elif value is not None and (last == "scale" or last == "tens" and word in SMALL and value < 10):
            group, last = group + value, "tens" if word in TENS else "small"   # six hundred (and) six · twenty one
        elif word in SCALES and last not in ("", "point"):
            total, group, last = (total, group * 100, "scale") if word == "hundred" else (total + (group or 1) * SCALES[word], 0, "scale")
        else:                                                                  # the next number begins: twenty | twenty
            out += str(total + group) if last not in ("", "point") else ""
            total, group = (SCALES[word], 0) if word in SCALES and word != "hundred" else (0, 100 if word in SCALES else value or 0)
            last = "point" if word == "point" else "scale" if word in SCALES else "tens" if word in TENS else "small"
    return out + (str(total + group) if last not in ("", "point") else "")


def numerals(text, other):
    """`text` with its spelled-out numbers written the way `other` — the same audio as Whisper heard
    it — writes them: “forty five percent” → “45%”, “Q four” → “Q4”. Only where both heard the
    same digits, so no number and no other word ever changes: only how a number is spelled."""
    bare = lambda word: word.strip(".,;:!?…\"'“”‘’()").lower()
    letters = lambda word: re.sub(r"[^a-z]", "", word.lower())
    ours, theirs = text.split(), other.split()
    keys = [bare(word) for word in ours]
    spoken = "".join("01"[key != "" and all(part in SMALL or part in TENS or part in SCALES or part in JOINTS for part in key.split("-"))] for key in keys)
    written = "".join("01"[any(char.isdigit() for char in word)] for word in theirs)
    result, done = [], 0
    for kind, a, b, c, d in difflib.SequenceMatcher(None, keys, [bare(word) for word in theirs], autojunk=False).get_opcodes():
        if kind != "replace":
            continue
        mine = []
        for found in re.finditer("1+", spoken[a:b]):  # “and” before a number, “and” or “a” after it, belong to the sentence
            first, last = found.start() + a, found.end() + a
            while first < last and (keys[first] in ("and", "point") or keys[first] in ("a", "an") and "".join(keys[first + 1:first + 2]) not in SCALES):
                first += 1
            while first < last and keys[last - 1] in JOINTS:
                last -= 1
            if first < last:
                mine.append((first, last))
        yours = [(found.start() + c, found.end() + c) for found in re.finditer("1+", written[c:d])]
        if len(mine) != len(yours):
            continue
        for index, ((first, last), (start, stop)) in enumerate(zip(mine, yours)):
            if first < done:
                continue  # already written (see `spare` below)
            parts = [part for key in keys[first:last] for part in key.split("-")]
            theirs_text = " ".join(theirs[start:stop])
            if not (any(part in COUNTS for part in parts) or any(key in COUNTS for key in keys[max(first - 1, 0):first] + keys[last:last + 1])):
                continue  # “one” on its own stays a word
            if digits(parts) != "".join(char for char in theirs_text if char.isdigit()):
                continue  # the two heard different numbers: no telling which is right
            if "point" in parts and not re.search(r"\.\d", theirs_text) or any(re.search(r"[.!?…]$", word) for word in ours[first:last - 1]):
                continue  # our decimal point is not in theirs (“one point five” / “15”), or a sentence of ours ends inside the number (“twenty. Five”)
            spots = [spot for spot, char in enumerate(theirs_text) if char.isdigit()]
            lead, head, tail = theirs_text[:spots[0]], letters(theirs_text[:spots[0]]), letters(theirs_text[spots[-1] + 1:])
            # Words that Whisper's spelling has taken in: “Q four” → “Q4”, “minus five” → “-5”, “eighteen year old” → “18-year-old”, “five percent” → “5%”.
            minus = not head and ("-" in lead or "−" in lead)  # “-5”, but not “B-12”
            while first > max(a, done):
                word = letters(keys[first - 1])
                if word and head.endswith(word):
                    head = head[:-len(word)]
                elif word in ("minus", "negative") and minus:
                    minus = False
                elif not (ours[first - 1].lower() == "point" and lead.endswith(".")):  # “point five” / “.5”
                    break
                first -= 1
            limit = mine[index + 1][0] if index + 1 < len(mine) else b
            for _ in range(2):  # the second round reads on after an ending: “20th-century”
                while last < limit:
                    word = letters(keys[last])
                    if word and tail.startswith(word):
                        tail = tail[len(word):]
                    elif SIGNS.get(keys[last], "\0") not in theirs_text:
                        break
                    last += 1
                if len(tail) > 2 and tail[:2] in ("st", "nd", "rd", "th"):
                    tail = tail[2:]
            if head or minus or tail and not (tail in ("st", "nd", "rd", "th", "s") and parts[-1].endswith(tail)):
                continue  # a minus, letters or an ending in Whisper's spelling that we did not hear: “five” / “-5”, “three” / “3pm”, “thirty” / “30s”
            spare = last
            while spare < len(keys) and keys[spare] in SCALES:
                spare += 1  # “three hundred | million dollars” / “$300 | million”: the word for Whisper's sign stands behind the scale
            spare = spare if last < spare < len(keys) and SIGNS.get(keys[spare], "\0") in theirs_text else None
            end = re.search(r"[.,;:!?…]*$", ours[last - 1]).group()
            final = theirs[stop - 1] if re.search(r"\w\.\w\.$", theirs[stop - 1]) and not end else re.sub(r"[.,;:!?…]+$", "", theirs[stop - 1]) + end
            result += ours[done:first] + theirs[start:stop - 1] + [final]
            done = last
            if spare:  # … and goes, like “dollars” in “five dollars” / “$5”; what stood after it stays
                closing = re.search(r"\W*$", ours[spare]).group()
                result += ours[last:spare - 1] + [ours[spare - 1].rstrip(",;:") + closing if closing else ours[spare - 1]]
                done = spare + 1
    return " ".join(result + ours[done:]) if done else text


class Speech:
    """Which model hears a dictation. Parakeet where it can; Whisper for the languages Parakeet
    does not know, and for a second opinion on what Parakeet is weak at: a word or two on their
    own, and the spelling of numbers."""
    FEW = 3  # words; up to here Whisper decides

    def __init__(self, config):
        self.language = config.language.strip().lower()
        fits = self.language in Parakeet.LANGUAGES
        if config.engine == "parakeet" and not fits:
            raise RuntimeError(f"Parakeet does not know the language “{self.language}” — set engine = \"auto\" or \"whisper\"")
        self.quick = self.thorough = None
        if config.engine == "parakeet" or config.engine == "auto" and fits and config.parakeet_model.exists():
            try:
                self.quick = Parakeet(config)
            except RuntimeError as problem:  # a damaged model file: in "auto" the other engine carries on alone
                if config.engine != "auto" or not config.model.exists():
                    raise
                log(f"{problem}: going on with Whisper alone")
        if self.quick is None or config.engine == "auto" and config.model.exists():
            try:
                self.thorough = Whisper(config)
            except RuntimeError as problem:
                if self.quick is None:
                    raise
                log(f"{problem}: going on with Parakeet alone")
        self.label = " + ".join(engine.label for engine in (self.quick, self.thorough) if engine)
        self.used = ""  # who wrote the latest transcript, for the log
        self.agreed = False  # … and whether both models heard the same words
        self.transcribe(bytes(4 * RATE))  # silence returns at once, but an unknown `language` is rejected now, not at the first dictation

    def transcribe(self, pcm, words=()):
        self.agreed = False
        if self.quick is None:
            self.used = "Whisper"
            return self.thorough.transcribe(pcm, words)
        try:
            text = self.quick.transcribe(pcm)
        except RuntimeError as problem:
            if self.thorough is None:
                raise
            log(f"{problem}: Whisper takes this one")
            self.used = "Whisper"
            return self.thorough.transcribe(pcm, words)
        odd = misread(text, self.language)
        unsure = odd or len(text.split()) <= self.FEW
        if self.thorough is None or not unsure and not (self.language == "en" and SPOKEN.search(text)):
            self.used = "Parakeet"
            return text
        try:
            second = self.thorough.transcribe(pcm, words)
        except RuntimeError as problem:
            if odd or not text:
                raise
            log(f"{problem}: keeping what Parakeet heard")
            self.used = "Parakeet"
            return text
        self.agreed = bool(text) and squash(text) == squash(second)
        if not unsure:
            self.used = "Parakeet, numbers as Whisper writes them"
            return numerals(text, second)
        self.used = "Parakeet, then Whisper"
        if not text and second.lower() in PHANTOMS:
            return ""  # Parakeet heard nothing, and this is what Whisper says to a hum
        return second or ("" if odd else text)

    def warm(self):
        for engine in (self.quick, self.thorough):
            if engine is not None:
                engine.warm()


# ---------------------------------------------------------------------------- shaping the text

# [BLANK_AUDIO], [clears throat], (music) — but not “items[0]”, “[1]”, a checkbox or a markdown link.
NON_SPEECH = re.compile(r"(?<!\w)\[(?=[^\]]*[^\W\d_]{2})[^\]]{0,40}\](?!\()|\((?:silence|music|applause|laughs|laughter|inaudible|blank_audio)[^)]{0,20}\)", re.IGNORECASE)
# Things whisper is known to invent for silence or noise; dropped only when the audio was quiet.
PHANTOMS = {"thank you.", "thank you", "thanks for watching!", "thanks for watching.", "you", "bye.", "."}
# Words that are safe to lower-case when a dictation continues a sentence that is already there:
# never a name. (Telling "Needs" from "Notion" takes more than a list; that is the clean-up model's job.)
CONTINUERS = frozenset("""a an and are as at because but by for from had has have he her his if in is it its my not of on or
    our she so that the their then there they this to was we were what when where which who with would you your
    about actually after again already also although always am any anyone anything been before being both cannot each
    either even ever every everyone everything here into just me might most much must never nobody none nor nothing now
    often once only other over perhaps probably rather really since some someone something sometimes still such than
    them these those though through today tomorrow too under unless until us very whether while without yet yesterday""".split())


# Parakeet now and then spells an abbreviation apart: “the T V”, “K G H M”. Two letters are joined
# unless one of them could be the word “a” or “I”; three or more always.
APART = re.compile(r"(?<![\w'’.-])[A-Z](?: [A-Z])+(?![\w'’-])")


def clean(raw, loudness):
    """What the engine wrote, minus stage directions, stuck repetitions and its inventions for silence
    (callers pass a loudness of 1 when two models agreed on the words: then nothing was invented)."""
    text = unloop(" ".join(NON_SPEECH.sub(" ", raw).split()))
    text = APART.sub(lambda found: found.group() if len(set(found.group())) == 2 or len(found.group()) == 3 and set(found.group()) & set("AI")
                     else found.group().replace(" ", ""), text)  # (“I I I think” is a stutter)
    return "" if loudness < 0.01 and text.lower() in PHANTOMS else text


def echoed(text, names, seconds):
    """Whisper now and then answers unclear audio with the vocabulary hint itself, or with more
    text than anybody can say in the time."""
    said = " ".join(squash(text).split())
    hits = [key for key in map(squash, names) if key and re.search(rf"(?<!\w){re.escape(key)}(?!\w)", said)]
    return (len(hits) >= 3 and sum(len(key.split()) for key in hits) >= 0.75 * len(said.split())
            or len(text) > 30 * max(seconds, 1.0))


def hint(names, limit=400):
    """The dictionary as whisper's prompt, ending like a sentence (whisper copies the prompt's style:
    after a bare list it leaves out the final full stop). Whisper keeps only the last 223 tokens of
    a longer prompt, which would silently drop the first entries: stop before that. The budget is
    UTF-8 bytes plus two for every run of letters, digits or symbols in a name."""
    kept, used = [], 0
    for name in names:
        used += len(name.encode()) + 2 * len(re.findall(r"[^\W\d_]+|\d+|[^\w\s]+", name))
        if used > limit:
            break
        kept.append(name)
    return (", ".join(kept) + "." if kept else ""), len(kept)


# Hesitation sounds. "mm" alone is millimetres, "um" is a word outside English, and "uh huh" is an answer.
GAP = "\ue000"  # marks where a sound was, so that only that spot is tidied afterwards
SOUND = r"(?<![\w'’\"“@/.-])(?<!mm[ -])(?P<sound>{})(?![\w'’\"”@/-]|\.\w|[ -](?:huh|oh)\b)"  # not “uh huh”, “hm.com”, “@um”
FILLERS = tuple(re.compile(r"(?P<lead>^|[.!?…]\s+)?(?:" + SOUND.format(sounds) + r"(?P<tail>[,.…]*)\s*)+", re.IGNORECASE)
                for sounds in (r"u+h+m*|h+m+|m{3,}", r"u+h+m*|u+m+|e+r+m+|h+m+|m{3,}"))


def unfill(text, language):
    """Without the hesitation sounds; the sentence around one keeps its capital and its full stop,
    and nothing else in the text is touched."""
    def gone(found):
        sound = found.group("sound")
        if len(sound) > 1 and sound.isupper():
            return found.group()  # HM, UM: an abbreviation
        if found.group("lead") is not None:
            return found.group("lead") + GAP
        return GAP + (". " if found.group("tail").strip(",") == "." else "")
    cleaned = FILLERS[language == "en"].sub(gone, text.replace(GAP, ""))
    if GAP not in cleaned:
        return text
    cleaned = re.sub(rf"((?:^|[.!?…]\s+){GAP})[!?]+\s*", r"\1", cleaned)            # "Okay. Hmm? Right." → "Okay. Right."
    cleaned = re.sub(rf"[,;:]?\s*{GAP}(?=\s*(?:[.!?…]|$))", "", cleaned)  # "It was, um." → "It was."
    cleaned = re.sub(rf"((?:^|[.!?…]\s+){GAP})([a-z])(?![a-z]*[A-Z])", lambda found: found.group(1) + found.group(2).upper(), cleaned)
    cleaned = cleaned.replace(GAP, "").strip()
    return cleaned if re.search(r"\w", cleaned) else ""  # "Hmm?" leaves nothing to say


CUE = r"(?i:(?:start a )?new[ -]?(?:line|paragraph)|next line|line break|skip a line)(?=[.!,;:…]|\s*$)[.!,;:…]*\s*"
BREAK = re.compile(r"(?:^\s*|(?P<mark>[.!?,;:…。！？，；][\"'”’)\]]*)\s*)(?P<cues>(?:" + CUE + r")+)(?P<next>[a-z](?![a-z]*[A-Z]))?")


def breaks(text):
    """Spoken "new line" and "new paragraph" (also "next line", "line break", "skip a line", "start
    a new paragraph"), said on their own between two phrases, become the breaks themselves; two in
    a row make two. "A new line of products" and "New paragraph?" are left alone."""
    def broken(found):
        mark, following = found.group("mark") or "", found.group("next") or ""
        made = "".join("\n\n" if kind.lower() == "paragraph" else "\n" for kind in re.findall(r"(?i)paragraph|line", found.group("cues")))
        if mark[:1] not in tuple(".!?…。！？"):
            following = following.upper()  # the cue interrupted a sentence: what follows starts a line
        return mark.lstrip(",;，；") + made + following
    changed = BREAK.sub(broken, text)
    return text if changed == text else changed.strip(" ")


def unloop(text):
    """A decoder that got stuck repeats itself: a sentence three times over, a short phrase four
    times, a single word five times. Those collapse to one copy; "no, no, no" and "really, really
    good" are how people talk and stay."""
    words = text.split()
    if len(words) < 6:
        return text
    keys = [squash(word) for word in words]
    kept, index = [], 0
    while index < len(words):
        for size in range(12, 0, -1):
            piece = keys[index:index + size]
            copies = 1
            while keys[index + copies * size:index + (copies + 1) * size] == piece:
                copies += 1
            if copies >= (5 if size == 1 else 4 if size <= 3 else 3) and any(piece) and not all(key.isdigit() or key in SMALL or key in TENS for key in piece):  # “one one one one one” is a ZIP code
                last = words[index + (copies - 1) * size:index + copies * size]  # the last copy carries the punctuation that follows
                if words[index][:1].isupper() and last[0][:1].islower():
                    last[0] = last[0][:1].upper() + last[0][1:]              # and the first one the capital
                kept += last
                index += copies * size
                break
        else:
            kept.append(words[index])
            index += 1
    return " ".join(kept)


_words = None


def words():
    """Every word of the system's English word list, in lower case: what tells a name from an ordinary word."""
    global _words
    if _words is None:
        try:
            _words = frozenset(Path("/usr/share/dict/words").read_text().lower().split())
        except OSError:
            _words = frozenset()
    return _words


def repair(text, names):
    """Snaps a near miss onto a dictionary entry ("Kubernetis" → "Kubernetes"). Only single words of
    five letters or more that are not ordinary English words are touched, never part of a path or a
    command; a name that is also an ordinary word needs an entry under [replacements]."""
    singles = {name.lower(): name for name in names if len(name) >= 5 and " " not in name}
    if not singles:
        return text
    plain = words()

    def fixed(found):
        word = found.group()
        low = word.lower()
        if low in plain or low.rstrip("s") in plain:
            return word  # "cursor" stays "cursor" even with Cursor in the dictionary
        if low in singles:
            return singles[low]
        close = difflib.get_close_matches(low, singles, n=1, cutoff=0.85)
        if not close or low.startswith(close[0]) or close[0] == low + "s":
            return word  # "rendered", "terraforming", "shortcut": the name with an ending, not a misspelling of it
        return singles[close[0]]
    return re.sub(r"(?<![\w/@~.\\-])[^\W\d_]{5,}(?![^\W\d_]|[/@_\\]|[.-]\w)", fixed, text)


def squash(text):
    """Lower-case words only: how a spoken cue is compared with what was heard."""
    return " ".join(re.sub(r"[^\w\s]", " ", text.lower()).split())


# A letter or digit of a script that puts spaces between its words. Chinese and Japanese do not (the ranges
# of unspaced()), so there a cue may sit inside running text. (?-i:) keeps compiling cheap under IGNORECASE.
EDGE = r"(?-i:[^\W\u3000-\u30ff\u3400-\u4dbf\u4e00-\u9fff\uff00-\uffef])"


def expand(text, table):
    """Replacements and snippets inside a sentence, in one pass (what one entry wrote is not rewritten
    by another): whole words, any case, the longest cue first, any punctuation between its words
    but never the end of a sentence. "Don" → "Dawn" leaves "don't" alone and turns "Don's" into "Dawn's"."""
    gap = r"(?:(?![.!?…](?:\s|$))[^\w\n])+"
    cues = {}
    for spoken, written in sorted(table.items(), key=lambda pair: -len(pair[0])):
        parts = squash(spoken).split()
        if parts:
            head = re.match(r"[^\w\s]*", spoken.strip()).group()  # ".net", "C++", "100%": marks at the edges belong to the cue
            tail = re.search(r"[^\w\s]*$", spoken.strip()).group()
            cues.setdefault((re.escape(head) if head else rf"(?<!{EDGE})") + gap.join(map(re.escape, parts)) + (re.escape(tail) if tail else rf"(?!{EDGE}|['’]t\b)"), str(written))
    if not cues:
        return text
    written = list(cues.values())
    return re.sub("|".join(f"({pattern})" for pattern in cues), lambda found: written[found.lastindex - 1], text, flags=re.IGNORECASE)


ABBREVIATIONS = frozenset("etc inc ltd co jr sr vs st ave mr mrs ms dr prof".split())  # their full stop is theirs


def styled(text, style, before="", names=()):
    """The casual styles are rules about the last full stop and capitals, nothing more. Casual:
    a message of up to ten sentences ends without a full stop (never without its "?" or "!").
    Very casual: at any length, and sentences start in lower case — except "I", names from the
    dictionary, words with capitals inside and what follows an abbreviation ("Dr. Smith")."""
    if style not in ("casual", "very casual") or not text:
        return text
    last = re.search(r"(\w+)\.\Z", text)  # a word or a number and one full stop: not "p.m.", "etc." or "...", nor before a line break that was asked for
    line = before.rsplit("\n", 1)[-1]     # a line that already has full stops keeps getting them
    if (last and (last.group(1).isdigit() or len(last.group(1)) > 1 and last.group(1).lower() not in ABBREVIATIONS)
            and not re.search(r"[.!?]", line) and (style == "very casual" or len(re.findall(r"[.!?…]+(?=\s|$)", text)) <= 10)):
        text = text[:-1]
    if style == "very casual":
        keep, source = {name.split()[0] for name in names}, text

        def lower(found):
            word = found.group(2)
            token = (source[:found.start(2)].split() or [""])[-1].lstrip("(\"“")  # what stands before the word
            titled = token.endswith(".") and (token[:-1].lower() in ABBREVIATIONS or "." in token.strip("."))  # "Dr. Smith", "5 p.m. Eastern": no sentence ended there
            plain = titled or word == "I" or word.startswith(("I'", "I’")) or word in keep or word[1:] != word[1:].lower()
            return found.group(1) + (word if plain else word[0].lower() + word[1:])
        text = re.sub(r"(^|[.!?…]\s+|\n)([^\W\d_][\w'’]*)", lower, text)
    return text


def finish_text(text, config, style="neutral", before=""):
    """The rule-based last steps, with or without a clean-up model: spoken line breaks, names from
    the dictionary, the style's full stop and capitals, then the user's own replacements and snippets."""
    names = dictionary(config)
    return expand(styled(repair(breaks(text), names), style, before, names), {**config.replacements, **config.snippets})


def tidy(heard, config, polisher, style="neutral", app="", before=""):
    """What was heard, at the clean-up level that is set. None: as heard. Light: without hesitation
    sounds, and through the clean-up model when there is one. Medium: reworded by the model. A
    model that fails costs nothing but its work: the text goes in the way the rules leave it."""
    if config.cleanup == "none":
        return finish_text(heard, config)
    text = unfill(heard, config.language.strip().lower())
    if text and polisher is not None:
        polisher.log_words = getattr(config, "log_transcripts", False)  # (polish.py) the reason for setting an answer aside quotes what was said: only for a log that may hold it
        try:
            if config.cleanup == "medium":
                text = polisher.command(REWORD, text, app=app).strip() or text
            else:
                text = polisher.clean(text, style="casual" if style == "very casual" else style, app=app, before=before,
                                      dictionary=dictionary(config)).strip() or text
        except Exception as problem:
            log(f"clean-up failed, inserting the plain transcript: {problem}")
    return finish_text(text, config, style, before)


def unspaced(char):
    """Chinese and Japanese are written without spaces between words."""
    return any(low <= char <= high for low, high in (("\u3000", "\u30ff"), ("\u3400", "\u4dbf"), ("\u4e00", "\u9fff"), ("\uff00", "\uffef")))


def fit(text, where, trailing_space, style="neutral", names=()):
    """Spacing, casing and the final full stop that make the text read right where it lands. `where`
    is what Accessibility said about the cursor's surroundings, or None/unknown for apps that say nothing."""
    if where is None or not where.known:
        text = text.rstrip("\n")  # in a terminal a line break at the very end is Return
        return text + " " if trailing_space and text and not unspaced(text[-1]) and not text[-1].isspace() else text
    if not text:
        return text
    before, after = where.before, where.after
    last = before.rstrip(" \t\xa0\u2009\u202f")[-1:]
    first = re.match(r"[^\W\d_]+(?=['’\s,;:]|$)", text)  # a plain word: not "A/B", "AT&T" or "A4"
    # Certainly continuing a sentence — after a letter, a digit or a comma, with a word that is nobody's name:
    # it loses its capital. Not in the casual styles, where a missing full stop before the cursor is our own doing.
    if (style not in ("casual", "very casual") and last and (last.isalnum() and not unspaced(last) or last in ",;") and first
            and text[0].isupper() and (len(first.group()) == 1 or first.group()[1:].islower()) and first.group().lower() in CONTINUERS
            and not any(text.startswith(name) for name in names)):
        text = text[0].lower() + text[1:]
    rest = after.lstrip(" \t")[:1]
    final = re.search(r"([^\W\d_]+)\.\Z", text)  # a plain word and one full stop: not "e.g.", "U.S." or "3.5."
    if rest and text[-1] in ".!?,;:" and text[-1] == rest:
        text = text[:-1]                   # that mark is already there
    elif (final and len(final.group(1)) > 1 and not final.group(1).isupper() and final.group(1).lower() not in ABBREVIATIONS
          and rest and (rest.islower() or rest in ",;:")):
        text = text[:-1]                   # the sentence goes on after the cursor
    if not text:
        return text
    end = before[-1:]
    opening = end != "" and (end in "([{“‘/-–—@#$_" or end in "\"'" and (len(before) == 1 or before[-2].isspace() or before[-2] in "([{"))
    lead = " " if before and not end.isspace() and not opening and not unspaced(end) and not unspaced(text[0]) and not text[0].isspace() else ""
    opens = after[:1] != "" and (after[0] in "([{“‘" or after[0] in "\"'" and after[1:2].isalnum())
    trail = " " if ((after[:1].isalnum() or opens) and not unspaced(after[0]) or trailing_space and not after) and not unspaced(text[-1]) and not text[-1].isspace() else ""
    return lead + text + trail


# Words that tie "press enter" into the sentence before it: "Do not press enter.", "Type it and press enter."
GLUE = re.compile(r"(?:\b(?:not|never|to|and|then|or|you|i|we|they|he|she|users?|people|someone|anyone|everyone|says?|said|saying|should|must|can|could|would|will|shall|just|always)|n['’]t)\Z", re.IGNORECASE)
# … and words that lead into the request and go with it when the sentence has nothing else: "Please press enter.", "Okay, now press enter."
ENTER = re.compile(r"(?P<gap>(?:(?<=[.!?…])\s+|^)(?:(?:okay|ok|now|please)[\s,]+)*|[\s,;:]+)press[ -]enter(?P<mark>[.!?…]?)[\s.!?…]*$", re.IGNORECASE)


def without_enter(text):
    """(the text without "press enter" at its very end, whether that was there). A sentence that
    ended with those words keeps its full stop: "Run it, press enter." → "Run it."."""
    found = ENTER.search(text)
    if not found:
        return text, False
    rest = text[:found.start()]
    if rest and not found.group("gap").strip() and GLUE.search(rest):
        return text, False  # part of the sentence, not a request
    return (rest if not rest or re.search(r"[.!?…。！？][\"'”’)\]]*\Z", rest) else rest + found.group("mark")), True


def pieces(text, limit=700, breaks=2):
    """A long text as several shorter ones, cut after a sentence where possible. An agent's command
    line folds a big paste away: Claude Code shows “[Pasted text #1]” instead of anything longer
    than 800 characters or three lines (measured), and smaller pastes in a row stay visible."""
    parts = []
    while len(text) > limit or text.count("\n") > breaks:
        window = text[:limit]
        ends = [found.end() for found in re.finditer("\n", window)]
        if len(ends) > breaks:
            cut = ends[breaks - 1]
        else:
            stops = ([found.end() for found in re.finditer(r"[.!?…][\"'”’)\]]*\s+|[。！？]+", window)]
                     or [found.end() for found in re.finditer(r"\s+", window)])
            cut = stops[-1] if stops else limit
        parts.append(text[:cut])
        text = text[cut:]
    return parts + [text] if text else parts


def style_for(config, where):
    """The tone for this dictation: the user's fixed choice, or what suits the app in front — in a
    browser, the website in front."""
    if config.style != "auto":
        return config.style
    if where is not None:
        site = getattr(where, "site", "")
        domains = [site[at:] for at in range(len(site)) if at == 0 or site[at - 1] == "."]  # "app.slack.com", "slack.com", "com"
        styles = {name.lower(): style for name, style in config.styles.items()}
        for name in (*domains, where.app.lower(), where.bundle.lower()):  # the page before a domain above it, a website before the browser
            if name in styles:
                return styles[name]
        for domain in domains:
            if domain in SITE_STYLES:
                return SITE_STYLES[domain]
        for prefix, style in APP_STYLES.items():
            if where.bundle == prefix or where.bundle.startswith(prefix + "."):
                return style
    return "neutral"


def cleanup_problem(path):
    """Why the clean-up model at this path cannot be used, or "" when it looks usable (nothing is loaded to find out)."""
    path = Path(path)
    if not path.is_dir():
        return "it is not a folder"
    if (path / "mtplx_runtime.json").is_file():          # a Qwen 4 pack: MTPLX serves it, in a process of its own
        try:
            import qwen4
        except ImportError:
            return "qwen4.py, which runs it, is not beside hark.py"
        return qwen4.problem(path)
    if not (path / "config.json").is_file() or not any(path.glob("*.safetensors")):
        return "there is no model in that folder (it needs config.json and *.safetensors)"
    for module, missing in (("polish", "polish.py, which runs it, is not beside hark.py"), ("mlx_lm", "MLX, which runs it, is not installed")):
        try:
            found = importlib.util.find_spec(module) is not None
        except (ImportError, ValueError):
            found = False
        if not found:
            return missing
    return ""


def load_polisher(config):
    """The language model for clean-up and commands, or None when it is switched off or not installed.
    Importing it pulls in MLX, so this runs on the engine thread."""
    if not config.cleanup_model or not Path(config.cleanup_model).exists():
        return None
    from polish import Polisher
    return Polisher(str(config.cleanup_model), log=log)


def await_polisher(polisher, seconds=400):
    """For the command line: a clean-up model that loads after it is created (Qwen 4, in its own process) is
    waited for; the app does not wait, it tidies by rule until the model is up."""
    if polisher is not None and not polisher.wait(0):
        print(f"[{polisher.label}; waiting for it]", file=sys.stderr)
        if not polisher.wait(seconds):
            print(f"[the clean-up model did not come up ({polisher.label}): tidied by rule]", file=sys.stderr)
    return polisher


# ---------------------------------------------------------------------------- inserting text

EVENTS = Quartz.CGEventSourceCreate(Quartz.kCGEventSourceStateCombinedSessionState)
# nspasteboard.org markers: ask clipboard managers not to record the temporary contents.
MARKERS = ("org.nspasteboard.TransientType", "org.nspasteboard.AutoGeneratedType", "org.nspasteboard.ConcealedType",
           "de.petermaurer.TransientPasteboardType")  # managers differ in which one they honour
COMMAND_V = Quartz.kCGEventFlagMaskCommand | 0x08  # with the "left ⌘" device bit that some toolkits look at
SHIFT_RETURN = Quartz.kCGEventFlagMaskShift | 0x02  # likewise, the "left ⇧" bit
OURS = "org.hark.transcript"    # a pasteboard type nobody else writes: how our own text is recognised later
QUIET, FLOOR, NOTICE = 0.3, 0.8, 3.0    # seconds: the old clipboard returns this long after the text was read,
                                        # at the earliest after FLOOR; unread for NOTICE, the paste went nowhere


def press(key_code, flags):
    for down in (True, False):
        event = Quartz.CGEventCreateKeyboardEvent(EVENTS, key_code, down)
        Quartz.CGEventSetFlags(event, flags)  # explicit, so a modifier you are still holding does not leak in
        Quartz.CGEventPost(Quartz.kCGSessionEventTap, event)


def hold_shift(down):
    """The left ⇧ key goes down, or comes up: a key press of its own, as from a keyboard."""
    event = Quartz.CGEventCreateKeyboardEvent(EVENTS, 56, down)
    Quartz.CGEventSetFlags(event, SHIFT_RETURN if down else 0)
    Quartz.CGEventPost(Quartz.kCGSessionEventTap, event)


def key_for(letter, fallback):
    """The key that gives ⌘+letter in the keyboard layout in use (Dvorak and AZERTY move V and C)."""
    for code in range(50):
        event = Quartz.CGEventCreateKeyboardEvent(EVENTS, code, True)
        Quartz.CGEventSetFlags(event, Quartz.kCGEventFlagMaskCommand)
        if Quartz.CGEventKeyboardGetUnicodeString(event, 4, None, None)[1] == letter:
            return code
    return fallback


def tap(text):
    """One key press that carries `text` in place of its key's own character: the app in front
    takes it as typed text, whatever the keyboard layout is."""
    for down in (True, False):
        event = Quartz.CGEventCreateKeyboardEvent(EVENTS, 0, down)
        Quartz.CGEventSetFlags(event, 0)  # (see press)
        if down:  # (on the way up as well, some apps take the text twice; with no key-up at all, others see a key held down)
            Quartz.CGEventKeyboardSetUnicodeString(event, len(text.encode("utf-16-le")) // 2, text)  # the length in UTF-16 units
        Quartz.CGEventPost(Quartz.kCGSessionEventTap, event)


def strokes(text, limit=None):
    """A text as what is typed for it: runs of at most `limit` UTF-16 units (what one key press
    carries) and "\n" where a line ends. A run is not cut inside a character as macOS sees it — an
    emoji with its joiners and skin tone, a flag, a letter with its accents, a conjunct: cut apart
    there, a half of two units is lost and other halves may show as two."""
    limit = limit or CARRIED

    def units(piece):
        return sum(2 if ord(char) > 0xFFFF else 1 for char in piece)
    out = []
    for number, line in enumerate(text.replace("\r\n", "\n").replace("\r", "\n").split("\n")):
        if number:
            out.append("\n")
        whole, at, run = NSString.stringWithString_(line).nsstring(), 0, ""
        while at < whole.length():
            span = whole.rangeOfComposedCharacterSequenceAtIndex_(at)
            end = max(span.location + span.length, at + 1)
            seen = str(whole.substringWithRange_((at, end - at)))  # from `at`: for a flag with a mark after it, macOS begins the next one inside the last
            at = end
            for piece in seen if span.length > limit else [seen]:  # (longer than a key press carries: cut after all, between code points)
                if run and units(run) + units(piece) > limit:
                    out.append(run)
                    run = ""
                run += piece
        if run:
            out.append(run)
    return out


# What Accessibility calls a focused thing that takes no text: key presses there are shortcuts (a mail page archives on
# "e"), while a paste does nothing and Hark can say so; and what it calls one that surely takes text.
NOT_TEXT = ("AXButton", "AXLink", "AXCheckBox", "AXRadioButton", "AXPopUpButton", "AXMenuButton", "AXImage", "AXStaticText", "AXHeading",
            "AXList", "AXOutline", "AXTable", "AXRow", "AXBrowser", "AXTabGroup", "AXSlider", "AXToolbar")
TEXT_FIELDS = ("AXTextArea", "AXTextField", "AXComboBox")
ONE_LINE = ("AXTextField", "AXComboBox")  # here Shift+Return, like Return, sends the form or opens the address
# Apps that get a paste unless [inserts] says otherwise, because typed text is known to arrive wrong: a program in a
# terminal takes a paste as text but key presses as commands, and some garble fast key presses; code editors have such
# a terminal inside (and close brackets by themselves); Zed and Word read the key, not the text it carries. Like
# TERMINALS and BROWSERS, each stands for every identifier that begins with it (a preview build, JetBrains' many).
EDITORS = ("com.microsoft.VSCode", "com.vscodium", "com.todesktop.230313mzl4w4u92", "com.exafunction.windsurf", "dev.zed.Zed", "com.jetbrains",
           "com.google.android.studio")
# A window onto another computer passes on which key was pressed, not the text it carries: typed text arrives there as
# "aaaa". A paste works where that computer shares the clipboard; where it does not, [inserts] says "keys".
REMOTE = ("com.vmware.fusion", "com.vmware.horizon", "com.parallels.", "com.utmapp.UTM", "org.virtualbox.app.VirtualBox", "com.microsoft.rdc.",
          "com.apple.ScreenSharing", "com.citrix.receiver", "com.realvnc.vncviewer", "com.teamviewer.TeamViewer", "com.amazon.workspaces",
          "com.p5sys.jump.mac.viewer")
PASTED = (*TERMINALS, *EDITORS, *REMOTE, "com.microsoft.Word")


def terminal(bundle):
    """Is this app a terminal, whichever build of it?"""
    return bundle.startswith(TERMINALS)


def asked_for(where, config):
    """What [inserts] says for this place, or None: for the page before a domain above it, for a
    website before the browser — as [styles] is read (style_for)."""
    site = getattr(where, "site", "")
    domains = [site[at:] for at in range(len(site)) if at == 0 or site[at - 1] == "."]
    chosen = {name.lower(): way for name, way in config.inserts.items()}
    return next((chosen[name] for name in (*domains, where.app.lower(), where.bundle.lower()) if name in chosen), None)


def way_in(text, where, config, enter=False):
    """How `text` goes into the app `where`: "type", "keys" or "paste". Where [inserts] says "keys"
    for that very app or website, key by key whatever has the focus: it is a screen of another
    computer, which Accessibility calls anything but a text field, and a paste does not get through
    to it. Otherwise key by key or typed (`insert`, [inserts]) where typed() allows it."""
    if where is None:
        return "paste"
    asked = asked_for(where, config)
    if asked == "keys":
        return "keys"
    if not typed(text, where, config, enter):
        return "paste"
    return "keys" if (asked or config.insert) == "keys" else "type"


def typed(text, where, config, enter=False):
    """Is `text` typed into the app `where` (frontmost, focus_kind, read_site), or does it go in with ⌘V?
    What [inserts] says for that app or website, else `insert`. Where that is not "paste", still a paste where
    typing would do harm:
    - while the focus is on something that takes no text; in a browser, where a paste always works
      and a page has shortcuts, on anything that is not known to be a text field;
    - when Return is to follow (`enter`), unless a text field is known to have the focus: typed text
      is acknowledged by nobody, and Return must not be pressed after a text that went nowhere;
    - for a tab, which as a key moves the focus;
    - for line breaks where their key means something else: in a terminal (a code editor has one
      inside) Return runs the line, in a web page or a one-line field Shift+Return can send, run or submit;
    - in the apps of PASTED, unless [inserts] says "type" for that very app."""
    if where is None:  # no app is in front: nobody to watch while typing; ⌘V it is, as it always was
        return False
    asked = asked_for(where, config)
    kind, lines, browser = getattr(where, "kind", ""), "\n" in text or "\r" in text, where.bundle.startswith(BROWSERS)
    if (asked or config.insert) == "paste" or kind in NOT_TEXT or (browser or enter) and kind not in TEXT_FIELDS:
        return False
    if any(char < " " and char not in "\r\n" for char in text) or where.bundle.startswith(PASTED) and asked != "type":
        return False
    return not lines or not (browser or where.bundle.startswith((*TERMINALS, *EDITORS)) or kind in ONE_LINE)


SOURCES = {}  # the system's functions that tell which keyboard input source is selected, once loaded


def plain_keyboard():
    """Is a keyboard layout selected, and not an input method (Pinyin, Kana, Hangul …)? An input
    method sees every key press before the app does, ours too, and what it makes of a key press that
    carries a whole text is untried: then the text is pasted. Where macOS does not tell (logged
    once), the text is typed as the setting says. Main thread."""
    if SOURCES.get("failed"):
        return True
    try:
        if not SOURCES:
            toolbox = NSBundle.bundleWithPath_("/System/Library/Frameworks/Carbon.framework/Versions/A/Frameworks/HIToolbox.framework")
            objc.loadBundleFunctions(toolbox, SOURCES, [("TISCopyCurrentKeyboardInputSource", b"@"), ("TISGetInputSourceProperty", b"@@@")])
            objc.loadBundleVariables(toolbox, SOURCES, [("kTISPropertyInputSourceType", b"@"), ("kTISTypeKeyboardLayout", b"@"),
                                                        ("kTISPropertyUnicodeKeyLayoutData", b"@")])
        selected = SOURCES["TISCopyCurrentKeyboardInputSource"]()
        return SOURCES["TISGetInputSourceProperty"](selected, SOURCES["kTISPropertyInputSourceType"]) == SOURCES["kTISTypeKeyboardLayout"]
    except Exception as problem:  # (a macOS that names these otherwise)
        log(f"could not tell the keyboard input source: {problem}")
        SOURCES["failed"] = True  # not tried, and not reported, again
        return True


LAYOUT = {}  # the system's functions that tell which character a key gives, once loaded
# Spellings for what no key gives: the marks the clean-up writes, and letters that do not come apart into a letter and its accent.
PLAINER = {"‘": "'", "’": "'", "‚": ",", "′": "'", "“": '"', "”": '"', "„": '"', "″": '"', "«": '"', "»": '"', "–": "-", "—": "-", "−": "-",
           "\t": " ", "ß": "ss", "æ": "ae", "Æ": "AE", "œ": "oe", "Œ": "OE", "ø": "o", "Ø": "O", "ł": "l", "Ł": "L", "×": "x"}


def key_map():
    """Which key gives each character in the keyboard layout in use: {character: (key code, with ⇧)},
    alone before with ⇧, and with no other modifier (on the other computer Option is Alt, and opens
    a menu). A dead key gives nothing here. Empty where macOS does not tell (logged). Main thread,
    after plain_keyboard() said yes."""
    try:
        if not LAYOUT:
            carbon = ctypes.CDLL("/System/Library/Frameworks/Carbon.framework/Carbon")
            carbon.LMGetKbdType.restype = ctypes.c_uint8
            carbon.UCKeyTranslate.restype = ctypes.c_int32
            carbon.UCKeyTranslate.argtypes = [ctypes.c_char_p, ctypes.c_uint16, ctypes.c_uint16, ctypes.c_uint32, ctypes.c_uint32, ctypes.c_uint32,
                                              ctypes.POINTER(ctypes.c_uint32), ctypes.c_ulong, ctypes.POINTER(ctypes.c_ulong), ctypes.POINTER(ctypes.c_uint16)]
            LAYOUT.update(translate=carbon.UCKeyTranslate, keyboard=carbon.LMGetKbdType)
        layout = bytes(SOURCES["TISGetInputSourceProperty"](SOURCES["TISCopyCurrentKeyboardInputSource"](), SOURCES["kTISPropertyUnicodeKeyLayoutData"]))
        keys = {}
        for shifted in (False, True):
            for code in range(51):  # the keys that print; the number pad's come after
                dead, count, text = ctypes.c_uint32(0), ctypes.c_ulong(0), (ctypes.c_uint16 * 4)()
                failed = LAYOUT["translate"](layout, code, 0, 2 if shifted else 0, LAYOUT["keyboard"](), 0, ctypes.byref(dead), 4, ctypes.byref(count), text)
                if not failed and count.value == 1 and not dead.value and chr(text[0]) >= " ":
                    keys.setdefault(chr(text[0]), (code, shifted))
        return keys
    except Exception as problem:  # (no input source read yet, a layout without this table, a macOS that names these otherwise)
        log(f"could not read the keyboard layout: {problem}")
        return {}


def key_strokes(text, keys=None):
    """`text` as presses of real keys, for type_out: (key code, flags) for a key, True and False for
    ⇧ going down and coming up around the keys that need it, as a person types — a window onto
    another computer passes on the keys, and that computer makes the characters. A line break is
    Shift+Return. A character that no key gives goes as a plainer spelling (’ as ', é as e), or is
    left out (an emoji) and counted in the log. Nothing where the layout is unknown."""
    keys = key_map() if keys is None else keys
    out, held, left_out = [], False, 0
    for char in text.replace("\r\n", "\n").replace("\r", "\n") if keys else "":
        plainer = char if char in keys else PLAINER.get(char) or "".join(part for part in unicodedata.normalize("NFKD", char) if not unicodedata.combining(part))
        found = [(36, True)] if char == "\n" else [keys[part] for part in plainer] if all(part in keys for part in plainer) else []
        left_out += not found
        for code, shifted in found:
            if shifted != held:
                out.append(shifted)
                held = shifted
            out.append((code, SHIFT_RETURN if shifted else 0))
    if left_out:
        log(f"key by key: {left_out} of {len(text)} characters have no key on this keyboard and were left out")
    return out + [False] * held


CARRIED = 16   # UTF-16 units of text in one key press: macOS passes on 20 at the most
BEAT = 0.008   # seconds from one key press of a typed text to the next: posted all at once, a busy app drops some or mixes them up
WAYS = {"type": "typed", "keys": "typed key by key", "paste": "pasted"}  # for the log
TYPING = None  # the text that is being typed right now, until a beat after its last key press (see type_out)


def type_out(text, alive, stopped, keys=None):
    """Types `text` at the cursor, a key press per beat; a line break is Shift+Return, which is a new
    line where Return alone would send the message. With `keys` (key_strokes), those presses of real
    keys in its place. Nothing touches the clipboard. `alive()` is asked before every key press: once
    it says no (another app came to the front), the rest is not typed, ⇧ is let go, and `stopped()`
    is called. Unlike a paste, typed text is not acknowledged by anybody: whether it arrived is not known."""
    global TYPING
    job = SimpleNamespace(left=deque(strokes(text) if keys is None else keys), clock=None, shift=False)

    def play(stroke):
        if isinstance(stroke, bool):
            hold_shift(stroke)
            job.shift = stroke
        elif isinstance(stroke, tuple):
            press(*stroke)
        elif stroke == "\n":
            press(36, SHIFT_RETURN)
        else:
            tap(stroke)

    def beat():
        global TYPING
        failed = None
        try:
            if job.left and alive():
                return play(job.left.popleft())
        except Exception as problem:  # it must not go on failing every beat, nor leave TYPING set: nothing would be inserted ever again
            failed = problem
        job.clock.invalidate()
        if TYPING is job:
            TYPING = None
        try:
            if job.shift:  # stopped between ⇧ down and ⇧ up: it must not stay down for what the user types next
                job.shift = False
                hold_shift(False)
        except Exception as problem:
            failed = failed or problem
        if job.left or failed:
            stopped()
        if failed:
            raise failed
    TYPING = job
    job.clock = timer(BEAT, beat, repeats=True)
    beat()


def modifiers_down():
    """Modifier keys held right now. The keyboard's own state counts too: a posted event (our ⌘V)
    overwrites the session's idea of the modifiers until the next real key event."""
    return (Quartz.CGEventSourceFlagsState(Quartz.kCGEventSourceStateCombinedSessionState)
            | Quartz.CGEventSourceFlagsState(Quartz.kCGEventSourceStateHIDSystemState))


def copy(text):
    board = NSPasteboard.generalPasteboard()
    board.prepareForNewContentsWithOptions_(NSPasteboardContentsCurrentHostOnly)  # like the paste itself: not offered to your other devices
    board.setString_forType_(text, NSPasteboardTypeString)


def snapshot(board):
    """Everything on the clipboard — or None when macOS would ask the user before letting us read
    it, or when there is too much to borrow (a copied video, hundreds of files): then the
    transcript simply stays on the clipboard."""
    if board.respondsToSelector_("accessBehavior") and board.accessBehavior() != 2:  # 2 = always allow
        return None
    saved, size, deadline = [], 0, time.monotonic() + 0.2
    for item in board.pasteboardItems() or []:
        kinds = [(kind, item.dataForType_(kind)) for kind in item.types()]
        size += sum(len(data) for _kind, data in kinds if data is not None)
        if size > 50_000_000 or time.monotonic() > deadline:
            return None
        saved.append(kinds)
    return saved


def put_back(board, saved):
    board.clearContents()
    items = []
    for kinds in saved:
        old = NSPasteboardItem.alloc().init()
        for kind, data in kinds:
            if data is not None:
                old.setData_forType_(data, kind)
        items.append(old)
    if items:
        board.writeObjects_(items)


class Loan(NSObject, protocols=[objc.protocolNamed("NSPasteboardItemDataProvider")]):
    """A transcript lent to the clipboard. macOS asks for the text only when an app really reads it:
    the one sign there is that a paste has gone in. A fixed wait instead loses that race in a busy
    app, which then pastes the old clipboard."""

    def pasteboard_item_provideDataForType_(self, _board, item, kind):
        item.setString_forType_(self.text, kind)
        self.taken = self.taken or time.monotonic()


LENT = None  # the transcript that is on the clipboard at the moment, until settle() ends the loan


def ours(lent):
    mark = lent.board.dataForType_(OURS)
    return mark is not None and bytes(mark) == lent.loan.token


COPYING = False  # a ⌘C of ours is out: no paste until its answer has been read and the clipboard put back


def landed():
    """Has the app in front taken the text that was pasted last, and is the last typed text out?"""
    if COPYING or TYPING is not None:
        return False
    if LENT is None:
        return True
    taken = LENT.loan.taken
    return bool(taken) and time.monotonic() >= max(taken + 0.15, LENT.posted + 0.25)


def settle():
    """Ends the loan now: the previous clipboard goes back, unless something else was copied meanwhile."""
    global LENT
    lent, LENT = LENT, None
    if lent is None:
        return
    lent.watch.invalidate()
    if not ours(lent):
        return
    if lent.saved is not None:
        put_back(lent.board, lent.saved)
    elif lent.whole != lent.loan.text:
        copy(lent.whole)  # one part of a longer text, and no previous clipboard to return to: the whole text stays, not this part
    elif not lent.loan.taken:
        lent.board.stringForType_(NSPasteboardTypeString)  # read by us, it becomes ordinary text that outlives Hark


def paste(text, restore, missed=None, whole=None):
    """Clipboard + ⌘V: atomic and works in every app. With `restore`, the previous clipboard comes
    back once the text has been read — when macOS lets us read it without prompting, and unless
    something else was copied in the meantime. If nothing reads the text (no text field has the
    focus, or the app is stuck), `whole` (this text, or all of what it is a part of) stays on the
    clipboard as ordinary text and `missed()` is called."""
    global LENT
    settle()
    board = NSPasteboard.generalPasteboard()
    loan = Loan.alloc().init()
    loan.text, loan.taken, loan.token = text, None, os.urandom(8)
    lent = SimpleNamespace(loan=loan, board=board, saved=snapshot(board) if restore else None, posted=0.0, watch=None, whole=whole or text)
    item = NSPasteboardItem.alloc().init()
    item.setDataProvider_forTypes_(loan, [NSPasteboardTypeString])
    item.setData_forType_(NSData.dataWithBytes_length_(loan.token, len(loan.token)), OURS)
    for marker in MARKERS:
        item.setData_forType_(NSData.data(), marker)
    board.prepareForNewContentsWithOptions_(NSPasteboardContentsCurrentHostOnly)  # not offered to your other devices
    board.writeObjects_([item])

    press(key_for("v", 9), COMMAND_V)
    lent.posted = time.monotonic()

    def watch():
        global LENT
        now, taken = time.monotonic(), loan.taken
        if not ours(lent):
            settle()                 # something else was copied: the clipboard is theirs
            if not taken and missed:
                missed(kept=False)   # … before our text was read: nothing that was to follow may go in
        elif taken and now >= max(taken + QUIET, lent.posted + FLOOR):
            settle()
        elif not taken and now - lent.posted >= NOTICE:
            lent.watch.invalidate()
            LENT = None
            copy(whole or text)
            if missed:
                missed()
    lent.watch = timer(0.1, watch, repeats=True)
    LENT = lent


def copy_selection(done, since=None):
    """The selected text of the app in front, for apps that hide it from Accessibility: press ⌘C,
    read the clipboard, put the clipboard back. `done(text)` runs on the main thread."""
    global COPYING
    since = since or time.monotonic()
    held = Quartz.CGEventSourceFlagsState(Quartz.kCGEventSourceStateHIDSystemState) & (COMMAND | OPTION | CONTROL | SHIFT)
    # a paste of ours has not been taken yet: its text must stay on the clipboard; or the ⌥ or ⌃ of our own shortcut is still down (see pump)
    if COPYING or not landed() or held and time.monotonic() - since < 0.6:
        timer(0.05, lambda: copy_selection(done, since))
        return
    settle()
    board = NSPasteboard.generalPasteboard()
    saved = snapshot(board)
    if saved is None:
        return done("")
    before, asked = board.changeCount(), time.monotonic()
    press(key_for("c", 8), COMMAND_V)
    COPYING = True

    def read():
        global COPYING
        if board.changeCount() == before and time.monotonic() - asked < 0.6:
            return               # a busy app answers late; only "nothing selected" costs the whole wait
        poll.invalidate()
        COPYING, text = False, ""
        try:
            if board.changeCount() != before:
                text = str(board.stringForType_(NSPasteboardTypeString) or "")
                put_back(board, saved)
        finally:
            done(text)
    poll = timer(0.03, read, repeats=True)


class Tally:
    """How much you have dictated. Counts only — never the words themselves."""

    def __init__(self):
        self.path = STATE / "stats.json"
        try:
            self.data = json.loads(self.path.read_text())
        except (OSError, ValueError):
            self.data = {}

    def add(self, words, seconds):
        today = time.strftime("%Y-%m-%d")
        if self.data.get("day") != today:
            self.data.update(day=today, today=0)
        for key, amount in (("today", words), ("words", words), ("seconds", seconds)):
            self.data[key] = self.data.get(key, 0) + amount
        self.path.write_text(json.dumps(self.data))

    def line(self):
        words, seconds = self.data.get("words", 0), self.data.get("seconds", 0)
        if not words or not seconds:
            return None
        today = self.data.get("today", 0) if self.data.get("day") == time.strftime("%Y-%m-%d") else 0
        return f"{today:,} words today · {words:,} in all · {words / seconds * 60:.0f} a minute"


# ---------------------------------------------------------------------------- HUD

BARS = 15
NOTE_STYLE = {NSFontAttributeName: NSFont.systemFontOfSize_weight_(12, NSFontWeightMedium),
              NSForegroundColorAttributeName: NSColor.whiteColor()}


class HUDView(NSView):
    def initWithFrame_(self, frame):
        self = objc.super(HUDView, self).initWithFrame_(frame)
        if self is not None:
            self.hud_mode, self.hud_text, self.hud_bars, self.hud_tick, self.hud_command = "recording", "", [0.0] * BARS, 0, False
        return self

    def drawRect_(self, _rect):
        bounds = self.bounds()
        width, height = bounds.size.width, bounds.size.height
        middle = height / 2
        pill = NSBezierPath.bezierPathWithRoundedRect_xRadius_yRadius_(NSInsetRect(bounds, 0.5, 0.5), middle, middle)
        NSColor.colorWithWhite_alpha_(0.08, 0.92).setFill()
        pill.fill()
        NSColor.colorWithWhite_alpha_(1.0, 0.18).setStroke()
        pill.stroke()
        if self.hud_mode == "recording":
            (NSColor.systemPurpleColor() if self.hud_command else NSColor.systemRedColor()).setFill()
            NSBezierPath.bezierPathWithOvalInRect_(NSMakeRect(14, middle - 4, 8, 8)).fill()
            NSColor.whiteColor().setFill()
            for index, value in enumerate(self.hud_bars):
                bar = max(3.0, value * (height - 12))
                rect = NSMakeRect(32 + index * 6, middle - bar / 2, 3, bar)
                NSBezierPath.bezierPathWithRoundedRect_xRadius_yRadius_(rect, 1.5, 1.5).fill()
        elif self.hud_mode == "working":
            for index in range(3):
                NSColor.colorWithWhite_alpha_(1.0, 1.0 if (self.hud_tick // 6) % 3 == index else 0.35).setFill()
                NSBezierPath.bezierPathWithOvalInRect_(NSMakeRect(width / 2 - 16 + index * 13, middle - 3, 6, 6)).fill()
        else:
            text = NSString.stringWithString_(self.hud_text)
            size = text.sizeWithAttributes_(NOTE_STYLE)
            text.drawAtPoint_withAttributes_((width / 2 - size.width / 2, middle - size.height / 2), NOTE_STYLE)


class HUD:
    """A small pill at the bottom of the screen. It never takes focus and ignores the mouse."""

    def __init__(self, level):
        self.level = level
        self.view = HUDView.alloc().initWithFrame_(NSMakeRect(0, 0, 136, 32))
        self.panel = NSPanel.alloc().initWithContentRect_styleMask_backing_defer_(
            NSMakeRect(0, 0, 136, 32), NSWindowStyleMaskBorderless | NSWindowStyleMaskNonactivatingPanel, NSBackingStoreBuffered, True)
        self.panel.setOpaque_(False)
        self.panel.setBackgroundColor_(NSColor.clearColor())
        self.panel.setHasShadow_(True)
        self.panel.setLevel_(NSStatusWindowLevel)
        self.panel.setIgnoresMouseEvents_(True)
        self.panel.setHidesOnDeactivate_(False)
        self.panel.setCollectionBehavior_(
            NSWindowCollectionBehaviorCanJoinAllSpaces | NSWindowCollectionBehaviorFullScreenAuxiliary
            | NSWindowCollectionBehaviorStationary | NSWindowCollectionBehaviorIgnoresCycle)
        self.panel.setContentView_(self.view)
        self.ticker = None

    def show(self, mode, text="", command=False):
        screen = NSScreen.mainScreen() or (NSScreen.screens() or [None])[0]
        if screen is None:
            return
        width = 136.0
        if mode == "note":
            width = max(width, NSString.stringWithString_(text).sizeWithAttributes_(NOTE_STYLE).width + 36)
        if mode == "recording" and (self.view.hud_mode != "recording" or not self.panel.isVisible()):
            self.view.hud_bars = [0.0] * BARS
        self.view.hud_mode, self.view.hud_text, self.view.hud_command = mode, text, command
        area = screen.visibleFrame()
        self.panel.setFrame_display_(NSMakeRect(area.origin.x + area.size.width / 2 - width / 2, area.origin.y + 24, width, 32), True)
        self.panel.orderFrontRegardless()
        if self.ticker is None:
            self.ticker = timer(1 / 30, self.step, repeats=True)
        self.view.setNeedsDisplay_(True)

    def hide(self):
        if self.ticker is not None:
            self.ticker.invalidate()
            self.ticker = None
        self.panel.orderOut_(None)

    def step(self):
        self.view.hud_tick += 1
        if self.view.hud_mode == "recording":
            self.view.hud_bars = self.view.hud_bars[1:] + [min(1.0, max(0.0, (self.level() + 55) / 40))]  # −55 … −15 dB
        self.view.setNeedsDisplay_(True)


# ---------------------------------------------------------------------------- menu bar

ICON = (28.0, 16.0)                # Hark's picture in the menu bar, in points: as wide as the pill it is taken from
ICON_BARS = (0.45, 1.0, 0.7, 0.3)  # its bars, each as a part of the tallest
ICONS = {}                         # the pictures made so far, by kind


def icon(kind):
    """Hark's picture in the menu bar: the pill of the HUD in small, by what Hark is doing.

    "idle"       the pill's dot and bars by themselves
    "recording"  the pill, with the dot and the bars cut out of it (the menu bar tints it: red, purple for a command)
    "working"    three dots, as in the pill
    "problem"    the dot and bars struck through: Hark cannot work as it is

    All four are equally wide, so the icons beside Hark's stay where they are when it changes. Each is a template
    image — a shape only, which macOS colours for a light or a dark menu bar — and is drawn anew at whatever
    size the screen asks for."""
    if kind in ICONS:
        return ICONS[kind]
    width, height = ICON
    middle = height / 2

    def shapes():
        path = NSBezierPath.bezierPath()
        path.appendBezierPathWithOvalInRect_(NSMakeRect(4.4, middle - 2.4, 4.8, 4.8))
        for index, part in enumerate(ICON_BARS):
            tall = max(3.2, part * 11.0)
            path.appendBezierPathWithRoundedRect_xRadius_yRadius_(NSMakeRect(11.8 + index * 3.5, middle - tall / 2, 2.0, tall), 1.0, 1.0)
        return path

    def draw(_rect):
        NSColor.blackColor().set()
        if kind == "recording":
            pill = NSBezierPath.bezierPathWithRoundedRect_xRadius_yRadius_(NSMakeRect(0, 0, width, height), middle, middle)
            pill.appendBezierPath_(shapes())
            pill.setWindingRule_(NSWindingRuleEvenOdd)  # what lies inside the pill is a hole in it
            pill.fill()
        elif kind == "working":
            for index in range(3):
                NSBezierPath.bezierPathWithOvalInRect_(NSMakeRect(width / 2 - 6.7 + index * 5, middle - 1.7, 3.4, 3.4)).fill()
        elif kind == "problem":
            (ax, ay), (bx, by) = (4.6, height - 1.3), (width - 4.6, 1.3)  # the stroke, from the top left to the bottom right
            long = ((bx - ax) ** 2 + (by - ay) ** 2) ** 0.5
            nx, ny = (ay - by) / long * 1.7, (bx - ax) / long * 1.7     # across it: half the width of the gap it is given
            NSGraphicsContext.saveGraphicsState()
            around = NSBezierPath.bezierPathWithRect_(NSMakeRect(0, 0, width, height))  # everything but a band along the stroke
            around.moveToPoint_((ax + nx, ay + ny))
            for x, y in ((bx + nx, by + ny), (bx - nx, by - ny), (ax - nx, ay - ny)):
                around.lineToPoint_((x, y))
            around.closePath()
            around.setWindingRule_(NSWindingRuleEvenOdd)
            around.addClip()
            NSColor.colorWithWhite_alpha_(0.0, 0.45).set()  # the dot and bars are dimmed, the stroke is not
            shapes().fill()
            NSGraphicsContext.restoreGraphicsState()
            NSColor.blackColor().set()
            stroke = NSBezierPath.bezierPath()
            stroke.moveToPoint_((ax, ay))
            stroke.lineToPoint_((bx, by))
            stroke.setLineWidth_(1.6)
            stroke.setLineCapStyle_(NSLineCapStyleRound)
            stroke.stroke()
        else:
            shapes().fill()
        return True

    image = NSImage.imageWithSize_flipped_drawingHandler_(ICON, False, draw)
    image.setTemplate_(True)
    image.setAccessibilityDescription_("Hark")
    ICONS[kind] = image
    return image


def status_item(name="Hark"):
    """Hark's place in the menu bar, as wide as its picture — under a name of its own. macOS remembers by an item's
    name whether it is shown, and an item without one is "Item-0" for every program that this Python runs: one of
    them hiding its item (Hark's tests used to hide theirs that way) hid Hark's as well, in every later start.
    An item is made as "Item-0" all the same, so it may begin hidden. Once it has its name, macOS applies what it
    remembers under that name; where it remembers nothing, the item is shown. (Hidden under its own name — in
    System Settings — it stays hidden.)"""
    item = NSStatusBar.systemStatusBar().statusItemWithLength_(-1)
    item.setAutosaveName_(name)
    remembered = NSUserDefaults.standardUserDefaults()
    if not item.isVisible() and all(remembered.objectForKey_(f"NSStatusItem {kind} {name}") is None for kind in ("VisibleCC", "Visible")):
        item.setVisible_(True)
    return item


# ---------------------------------------------------------------------------- app

class Bridge(NSObject):
    """The only Objective-C-visible object: forwards AppKit callbacks to the Python controller."""

    def applicationDidFinishLaunching_(self, _notification):
        guarded(self.hark.launched)()

    def menuNeedsUpdate_(self, menu):
        guarded(self.hark.fill_menu)(menu)

    def menuAction_(self, sender):
        guarded(self.hark.actions[sender.tag()])()

    def applicationShouldTerminate_(self, _sender):  # logout, restart, shutdown, or a quit Apple event
        self.hark.quit("Hark stopped (macOS asked it to quit)")

    def applicationQuit_(self, notification):
        app = notification.userInfo().get("NSWorkspaceApplicationKey")
        if HOST is not None and app is not None and app.processIdentifier() == HOST.processIdentifier():
            self.hark.quit(f"{HOST_NAME} quit — exiting with it")  # our permissions were its permissions

    def wentAway_(self, _notification):
        guarded(self.hark.went_away)()


class Hark:
    TAP = 0.2           # a press shorter than this is a tap (or fn+arrow), not a hold: no HUD, no sound
    DOUBLE_TAP = 0.4    # two taps within this start hands-free mode
    CHORD = 1.0         # another key this soon after the press means a shortcut; later it is ignored
    KEEP = 10.0         # Esc on a recording older than this stops it but keeps the text
    PATIENCE = 30.0     # Esc stays ours this long after a recording, while its text is being worked on
    TAIL = 0.2          # keep listening this long after the key comes up …
    HUSH = 0.35         # … unless the level meter heard nothing for this long before it did: then no syllable is still in flight
    WARM_AFTER = 120    # idle for longer than this, the models are run once while you start to speak
    LIMIT = 1200        # longest recording, seconds

    def __init__(self, config):
        self.config = config
        self.label, self.key_code, self.mask, self.family = HOTKEYS[config.hotkey.lower()]
        # Held together with the hotkey, this modifier turns a dictation into a command.
        self.command_key, self.command_label = (OPTION, "⌥") if self.family == CONTROL else (CONTROL, "⌃")
        self.others = (FN | COMMAND | OPTION | CONTROL | SHIFT) & ~self.family & ~self.command_key
        self.recorder = Recorder()
        self.keeper = Keeper()            # for the recordings that are kept (keep_audio); idle otherwise
        self.hud = HUD(self.hear)
        self.bridge = Bridge.alloc().init()
        self.bridge.hark = self
        self.tally = Tally()
        self.engine = None
        self.engine_status = "loading…"
        self.engine_failed = False
        self.polisher = None
        self.polisher_status = "loading…" if config.cleanup_model else "off"
        self.work = queue.SimpleQueue()   # transcriptions run in order on one background thread
        self.state = "idle"               # idle | holding | latched (hands-free)
        self.command = False              # this recording is an instruction, not text to insert
        self.armed = False                # HUD up and start sound played for this recording
        self.due = self.live = False      # the press has outlasted a tap / the microphone is confirmed open
        self.started = 0.0                # when the hotkey went down (the event's own time)
        self.lag = self.opened = 0.0      # how long the key event took to reach us / the microphone to open
        self.idle = 0.0                   # how long the models had rested when this recording began
        self.levels, self.loud = deque(), -160.0  # this recording's level readings: (when, dBFS) of the last half second, and the loudest
        self.rested = uptime()            # when the models were last used: after a pause they are warmed while you speak
        self.last_tap = 0.0
        self.chord = None                 # (⇧ or ⌥, when): the hotkey went down with that one modifier held
        self.refused = 0.0                # when a command was refused for want of the clean-up model; a key right after makes it a shortcut
        self.ignore_up = False
        self.arm_timer = None
        self.watchdog = None
        self.pending = 0                  # transcriptions in flight
        self.outbox = deque()             # insertions waiting for the one before them to be taken
        self.pumping = None
        self.asked = 0.0                  # since when the next insertion has been waiting its turn
        self.note = None                  # (text, until)
        self.warned = False               # the one-minute warning of this recording has been given
        self.skip_until = 0.0             # dictations made before this moment are not pasted (Esc while they were worked on)
        self.dropped = None               # the audio of a recording cancelled with Esc, for a minute
        self.recent = deque(maxlen=10)    # the latest transcripts, newest first; memory only
        self.monitor = None
        self.esc_tap, self.esc_held = None, False  # the tap that keeps Esc from the app in front; an Esc of ours is down
        self.esc_on = False                        # whether we last switched that tap on (see tap_esc)
        self.took = 0.0                   # when the newest dictation or command was made
        self.status = None
        self.actions = []
        self.settings = None              # the settings page's server, from the first time the menu asks for it (settings_web.py)

    # ---- lifecycle

    def launched(self):
        self.status = status_item()
        menu = NSMenu.alloc().init()
        menu.setDelegate_(self.bridge)
        self.status.setMenu_(menu)
        self.refresh()
        workspace = NSWorkspace.sharedWorkspace().notificationCenter()
        workspace.addObserver_selector_name_object_(self.bridge, "applicationQuit:", NSWorkspaceDidTerminateApplicationNotification, None)
        for name in ("NSWorkspaceWillSleepNotification", "NSWorkspaceSessionDidResignActiveNotification"):
            workspace.addObserver_selector_name_object_(self.bridge, "wentAway:", name, None)
        NSDistributedNotificationCenter.defaultCenter().addObserver_selector_name_object_(self.bridge, "wentAway:", "com.apple.screenIsLocked", None)
        log(f"Hark started (pid {os.getpid()}). Hold {self.label} to dictate. Permissions are requested as “{HOST_NAME}”.")
        timer(2, record_host, repeats=True)  # Accessibility granted or taken away, the microphone's answer: `hark doctor` reads them from the record
        threading.Thread(target=self.run_engine, daemon=True).start()
        self.request_microphone()
        self.wait_for_accessibility()
        if self.family == FN and globe_key_hint():
            log("tip: " + globe_key_hint())

    def run_engine(self):
        try:  # somebody is waiting for what this thread produces: QOS_CLASS_USER_INITIATED
            ctypes.CDLL(None).pthread_set_qos_class_self_np(0x19, 0)
        except (OSError, AttributeError):
            pass
        start = time.monotonic()
        try:
            engine = Speech(self.config)
            self.engine = engine
            on_main(self.loaded, "engine", engine.label, None, time.monotonic() - start)
        except Exception as problem:
            on_main(self.loaded, "engine", None, problem, 0.0)
        start = time.monotonic()
        try:
            self.polisher = load_polisher(self.config)
            label = getattr(self.polisher, "label", "ready") if self.polisher else ("not installed — run: ./hark setup --light" if self.config.cleanup_model else "off")
            on_main(self.loaded, "polisher", label, None, time.monotonic() - start)
        except Exception as problem:
            on_main(self.loaded, "polisher", None, problem, 0.0)
        while True:
            self.work.get()()

    def warm(self):
        """Engine thread. macOS compresses or swaps out what an idle process holds, and the GPU
        lets go of a model three minutes after its last use: the first dictation after a break
        would wait for all of it to come back (seconds, on a busy Mac). Asked for at key-down, it
        comes back while you speak."""
        start = time.monotonic()
        for model in (self.engine, self.polisher):
            if model is not None and hasattr(model, "warm"):
                try:
                    model.warm()
                except Exception as problem:
                    log(f"warm-up failed: {problem}")
        self.rested = uptime()
        log(f"models warmed after a pause ({(time.monotonic() - start) * 1000:.0f} ms)")

    def loaded(self, what, label, problem, seconds):
        name = "speech" if what == "engine" else "clean-up"
        if problem is None:
            log(f"{name}: {label}" + (f" ({seconds:.1f} s)" if seconds > 0.05 else ""))
        else:
            label = str(problem)
            log(f"{name} unavailable: {problem}")
        if what == "engine":
            self.engine_status, self.engine_failed = label, problem is not None
        else:
            self.polisher_status = label
        self.refresh()

    def request_microphone(self):
        state = microphone()
        if state == "ask":
            def answered(granted):
                on_main(lambda: (log(f"microphone access {'granted' if granted else 'denied'} for {HOST_NAME}"), self.refresh()))
            AVCaptureDevice.requestAccessForMediaType_completionHandler_("soun", answered)
        elif state == "denied":
            log(f"microphone access is denied for {HOST_NAME}: System Settings → Privacy & Security → Microphone")

    def wait_for_accessibility(self):
        """Watching keys and pasting both need Accessibility. Ask once, then wait for it."""
        if can_control():
            self.watch_keys()
            return
        log(f"waiting for Accessibility: enable “{HOST_NAME}” in System Settings → Privacy & Security → Accessibility")
        ask_to_control()

        def check():
            if can_control():
                waiting.invalidate()
                log("Accessibility granted")
                self.watch_keys()
                self.refresh()
        waiting = timer(1.5, check, repeats=True)

    def watch_keys(self):
        self.monitor = NSEvent.addGlobalMonitorForEventsMatchingMask_handler_(
            NSEventMaskFlagsChanged | NSEventMaskKeyDown, guarded(self.monitored))
        # The monitor only watches. Esc during a dictation must not also reach the app in front (where
        # it would close a dialog or stop an agent), so a tap that can withhold a key is switched on
        # for exactly as long as a dictation is in flight; at all other times no key passes through it.
        mask = Quartz.CGEventMaskBit(Quartz.kCGEventKeyDown) | Quartz.CGEventMaskBit(Quartz.kCGEventKeyUp)
        self.esc_tap = Quartz.CGEventTapCreate(Quartz.kCGSessionEventTap, Quartz.kCGHeadInsertEventTap,
                                               Quartz.kCGEventTapOptionDefault, mask, self.tapped, None)
        if self.esc_tap is None:
            return log("no event tap: Esc during a dictation will also reach the app in front")
        Quartz.CGEventTapEnable(self.esc_tap, False)
        Quartz.CFRunLoopAddSource(Quartz.CFRunLoopGetMain(), Quartz.CFMachPortCreateRunLoopSource(None, self.esc_tap, 0), Quartz.kCFRunLoopCommonModes)
        self.tap_esc()

    # ---- keys

    def monitored(self, event):
        """Every key event on the system passes through here, including the ones we post ourselves."""
        source = event.CGEvent()
        if source is not None and Quartz.CGEventGetIntegerValueField(source, Quartz.kCGEventSourceUnixProcessID) == os.getpid():
            return  # our own ⌘V, ⌘C or typed text coming back: not "another key was pressed"
        self.handle(event)

    def in_flight(self):
        """A dictation is being recorded, or was made a moment ago and is still being worked on."""
        return self.state != "idle" or self.pending > 0 and time.monotonic() - self.took < self.PATIENCE

    def tap_esc(self):
        """On while an Esc could be ours, off otherwise — and switched only when that changes: macOS answers
        every switching-off with a "tap disabled" event, so switching it off again in reply never ends
        (it once kept the main thread spinning and cost 20 MB of memory a second)."""
        wanted = bool(self.esc_held or self.in_flight())
        if self.esc_tap is not None and wanted != self.esc_on:
            self.esc_on = wanted
            Quartz.CGEventTapEnable(self.esc_tap, wanted)

    def tapped(self, _proxy, kind, event, _info):
        """The tap's callback, on the main thread: every event goes on unchanged, except an Esc that is ours."""
        try:
            if kind in (Quartz.kCGEventTapDisabledByTimeout, Quartz.kCGEventTapDisabledByUserInput):
                self.esc_held = False                         # its release may have gone by unseen
                self.esc_on = False                           # it is off now, by our hand or by macOS:
                self.tap_esc()                                # back on only if a dictation still needs it
            elif Quartz.CGEventGetIntegerValueField(event, Quartz.kCGKeyboardEventKeycode) == 53:
                down = kind == Quartz.kCGEventKeyDown
                if down and not Quartz.CGEventGetIntegerValueField(event, Quartz.kCGKeyboardEventAutorepeat):
                    self.esc_held = self.in_flight()          # a new press: the one before has ended, whether or not its release was seen
                    if self.esc_held:
                        guarded(self.escape)(time.monotonic())
                        return None                           # withheld whole, whatever became of the cancelling
                held, self.esc_held = self.esc_held, self.esc_held and down
                self.tap_esc()
                if held:
                    return None                               # the repeats and the release of the press that was withheld
        except Exception:
            log("internal error:\n" + traceback.format_exc())
        return event

    def escape(self, when):
        """Esc throws a short recording away (for a minute the menu can bring it back), stops a long
        one and keeps its text, and keeps a dictation that is still being worked on out of the app."""
        if self.state == "idle":
            if self.pending:                                  # (also past PATIENCE, when the app gets the key too: a stuck dictation can always be stopped)
                self.skip_until = time.monotonic()
                self.flash("Cancelled — the text will be under Recent")
        elif when - self.started > self.KEEP:
            self.finish(insert=False)                         # too much to throw away on one key
            self.flash("Stopped — the text is under Recent")
        else:
            self.cancel("esc")

    def handle(self, event):
        when = event.timestamp()  # when it happened, not when we got round to it (the clock of time.monotonic)
        if event.type() == NSEventTypeKeyDown:
            code = event.keyCode()
            if code == 53:                                    # Esc, where the tap did not see to it
                if not self.esc_held and not event.isARepeat():
                    self.escape(when)
            elif code != 179:                                 # (179 is the 🌐 key's own event, sent when fn is tapped)
                self.last_tap, self.chord = 0.0, None         # typing between two taps: not a double-tap, nor a chord of ours
                self.refused = 0.0                            # … and hotkey+⌃+key was the system's shortcut, not a command of ours
                early = self.CHORD if self.state == "holding" else self.TAP if self.state == "latched" else 0.0
                if when - self.started < early:
                    self.cancel("another key was pressed")    # the hotkey was a modifier for a shortcut
            return
        flags = event.modifierFlags()
        if DEBUG_KEYS:
            log(f"keys: modifier key {event.keyCode()}, flags {flags:#x}, state {self.state}, {(time.monotonic() - when) * 1000:.0f} ms old")
        if event.keyCode() == self.key_code:
            if flags & self.mask:
                self.hotkey_down(flags, when)
            else:
                self.hotkey_up(when)
            return
        self.last_tap, self.chord = 0.0, None
        if self.state == "holding":
            if flags & self.others:
                if when - self.started < self.CHORD:
                    self.cancel("another modifier was pressed")
            elif flags & self.command_key and not self.command and when - self.started < self.CHORD:
                if self.polisher is None:                     # (later than that, a brush against the key means nothing)
                    self.cancel(None)
                    self.no_commands(when)
                else:
                    self.command = True                       # hotkey first, then the command modifier
                    self.refresh()

    def hotkey_down(self, flags, when):
        if self.state == "latched":      # tap to finish hands-free mode
            self.ignore_up = True
            self.finish()
        elif self.state == "idle" and not flags & self.others:
            command = bool(flags & self.command_key)
            if command and self.polisher is None:
                return self.no_commands(when)
            # Two clean taps: the second press 15 ms (more than a key bounce) to DOUBLE_TAP after the first release.
            double_tap = self.config.hands_free and not command and 0.015 <= when - self.last_tap < self.DOUBLE_TAP
            self.last_tap = 0.0
            self.begin(latched=double_tap, command=command, when=when)
        elif self.family == FN and self.state == "idle" and flags & (self.others | self.command_key) in (SHIFT, OPTION):
            self.chord = (flags & self.others, when)  # ⇧ or ⌥ and a tap: acted on at the release, unless a key comes first (fn+⇧+→ is a shortcut)

    def no_commands(self, when):
        """Without the clean-up model a command is refused. Said a moment later, and only if no key
        has followed: 🌐⌃← and its kind are the system's shortcuts and need no word from us."""
        self.refused = when
        timer(2 * self.TAP, lambda: self.refused == when and self.state == "idle" and self.flash(f"Commands need the clean-up model ({self.polisher_status})"))

    def hotkey_up(self, when):
        chord, self.chord = self.chord, None
        if chord and self.state == "idle":
            if when - chord[1] < self.DOUBLE_TAP and can_control() and not secure_input() and not locked():
                if chord[0] == SHIFT and self.recent:
                    self.insert(self.recent[0].text.rstrip("\n"))  # (it waits for ⇧ to come up)
                elif chord[0] == OPTION and self.polisher is not None and self.config.transforms:
                    self.transform(str(next(iter(self.config.transforms.values()))))
        elif self.ignore_up:
            self.ignore_up = False
        elif self.state == "holding":
            if when - self.started < self.TAP:
                self.last_tap = 0.0 if self.command else when  # maybe the first half of a double-tap
                self.cancel(None)
            else:
                self.finish(released=True)

    # ---- recording

    def begin(self, latched, command=False, when=None):
        if locked():
            return
        if self.engine_failed:
            self.flash("Speech engine unavailable")
            return
        if microphone() != "allowed":
            self.flash(f"Allow the microphone for {HOST_NAME}")
            self.request_microphone()
            return
        self.state = "latched" if latched else "holding"
        self.tap_esc()
        self.command, self.warned, self.note, self.dropped = command, False, None, None
        self.started = when or time.monotonic()
        self.lag, self.opened, self.idle = time.monotonic() - self.started, 0.0, uptime() - self.rested
        self.levels, self.loud = deque(), -160.0
        self.ignore_up = False
        self.armed = self.live = False
        self.due = latched               # hands-free shows at once; a hold once it has outlasted a tap
        self.recorder.start(lambda problem, started=self.started: self.recording_started(problem, started))
        if uptime() - self.rested > self.WARM_AFTER:
            self.work.put(self.warm)  # on the engine thread, ahead of this dictation's own job
        if not latched:
            self.arm_timer = timer(self.TAP, lambda: self.arm(due=True))
        self.watchdog = timer(0.3, self.check_still_recording, repeats=True)

    def recording_started(self, problem, started):
        if problem is not None:
            log(f"could not start recording: {problem}")
        if started != self.started or self.state == "idle":
            return                       # that press is over already; its own stop tidies up
        if problem is not None:
            self.abandon()
            self.flash("Microphone unavailable")
        else:
            self.opened = time.monotonic() - self.started
            self.arm(live=True)

    def hear(self):
        """The loudness for the HUD's bars, which ask for it about 30 times a second while a recording
        shows. The last half second of answers is kept, and the loudest: finish() asks them whether
        the speaker had stopped a while before the key came up."""
        level, now = self.recorder.level(), time.monotonic()
        if level > -160.0:  # (−160 is also "no answer": nothing is recording, or the recorder is busy)
            self.loud = max(self.loud, level)
            self.levels.append((now, level))
            while now - self.levels[0][0] > 0.5:
                self.levels.popleft()
        return level

    def arm(self, due=False, live=False):
        """The HUD and the start sound mean "speak now": only once the microphone is really open."""
        self.due, self.live = self.due or due, self.live or live
        if self.state != "idle" and self.due and self.live and not self.armed:
            self.armed = True
            if self.config.sounds:
                play("Tink")
            if self.config.mute_while_recording:  # after the start sound has had time to play
                timer(0.25, lambda: self.armed and SPEAKERS is not None and SPEAKERS.mute())
            self.refresh()

    def check_still_recording(self):
        """Safety net: a missed key-up (secure input, a dropped event) must never leave the microphone open."""
        if self.state == "idle":
            return
        left = self.LIMIT - (time.monotonic() - self.started)
        if left <= 0:
            log(f"recording reached {self.LIMIT // 60} minutes — finishing")
            return self.finish()
        if left <= 60 and not self.warned:
            self.warned = True
            self.flash("Less than a minute left")
            if self.config.sounds:
                play("Tink")
        if self.state == "holding" and not modifiers_down() & self.family:
            self.hotkey_up(time.monotonic())

    def end_recording_state(self, unmute=True):
        for pending in (self.arm_timer, self.watchdog):
            if pending is not None:
                pending.invalidate()
        self.arm_timer = self.watchdog = None
        self.state, self.armed = "idle", False
        if unmute and SPEAKERS is not None:
            SPEAKERS.restore()

    def abandon(self, keep=False):
        self.end_recording_state()
        self.recorder.stop(0, self.set_aside if keep else lambda _samples: None)
        self.refresh()

    def cancel(self, reason):
        if self.state == "idle":
            return
        was_armed = self.armed
        # Esc by reflex: the audio waits a minute in case it was a mistake (not a command's: recovered, it would be pasted as text)
        keep = was_armed and reason == "esc" and not self.command
        self.abandon(keep)
        if reason and was_armed:
            log(f"recording cancelled: {reason}")
            self.flash("Cancelled — the menu can bring it back" if keep else "Cancelled")

    def set_aside(self, samples):
        if samples and self.state == "idle":
            self.dropped = samples
            timer(60.0, lambda: setattr(self, "dropped", None) if self.dropped is samples else None)

    def recover(self):
        """Menu → Recover Cancelled Dictation: transcribe it after all, into the app in front."""
        samples, self.dropped = self.dropped, None
        if samples:
            take = self.take(False)
            self.pending += 1
            self.locate(take)
            self.refresh()
            self.transcribe(samples, take)

    def went_away(self):
        """The screen locked, the Mac is going to sleep, or another user took over: stop listening,
        and keep the text rather than pasting it into something nobody is looking at."""
        if self.outbox:      # parts and a Return still waiting their turn would go to the lock screen
            log("locked or going to sleep — what was still to be inserted is under Recent in the menu")
        self.outbox.clear()
        if self.state != "idle":
            log("locked or going to sleep — recording ended; its text is under Recent in the menu, not inserted")
            self.finish(insert=False)

    def take(self, command, insert=True, instruction=""):
        """What is known about one dictation or command on its way from the microphone to the cursor."""
        self.took = time.monotonic()
        timer(self.PATIENCE + 0.1, self.tap_esc)              # past that the tap is switched off, not left on until the next Esc
        return SimpleNamespace(command=command, insert=insert, instruction=instruction, heard="", enter=False, made=time.monotonic(),
                               where=None, selection="", looked=threading.Event(), pressed=0.0, lag=0.0, opened=0.0, gap=0.0, idle=0.0, engine="",
                               samples=None, quiet=None, early=False, sited=threading.Event(), given=0.0)

    def finish(self, insert=True, released=False):
        """`released`: the held key came up. Only that ending may do without the tail, and only when
        the level readings say clearly that the speaker had been quiet for a while by then. A command
        keeps its tail: its ⌘C waits for the command modifier to come up, and the tail is part of that time."""
        if self.state == "idle":
            return
        take = self.take(self.command, insert)
        take.pressed, take.lag, take.opened, take.idle = self.started, self.lag, self.opened, self.idle
        try:  # (a slip in this reckoning must not leave the microphone open: then the tail, as ever)
            take.quiet = hushed(self.levels, self.loud, time.monotonic())
            take.early = released and not take.command and take.quiet is not None and take.quiet >= self.HUSH
        except Exception as problem:
            log(f"could not tell how quiet the recording was at its end: {problem}")
        self.end_recording_state(unmute=False)  # the microphone stays open for the tail
        self.pending += 1
        self.recorder.stop(0 if take.early else self.TAIL, lambda samples: self.transcribe(samples, take))  # first: nothing below can leave it running
        self.locate(take)
        self.refresh()

    def locate(self, take):
        """Main thread: which app will get the text; a helper thread then asks it about the cursor."""
        take.where = frontmost()
        if take.where is not None and (self.config.context or take.command) and can_control():
            threading.Thread(target=self.look, args=(take,), daemon=True).start()  # done well within the tail (without one: placed() and shape())
        else:
            take.looked.set()
            take.sited.set()

    def transform(self, instruction):
        """Menu → Transform Selection: a command whose instruction is stored instead of spoken."""
        if self.polisher is None:
            return self.flash("Clean-up model missing")
        take = self.take(True, instruction=instruction)
        self.pending += 1
        self.locate(take)
        self.refresh()
        self.transcribe(None, take)

    def look(self, take):
        """Background: where will the text land, and what is selected there?"""
        try:
            with objc.autorelease_pool():
                read_focus(take.where)
        except Exception as problem:
            log(f"could not read the cursor's surroundings: {problem}")
        take.looked.set()
        try:
            with objc.autorelease_pool():
                read_site(take.where)  # for the style only, which is chosen after the transcription: nothing waits for this
        except Exception as problem:   # (but shape(), for a recording that had no tail)
            log(f"could not read the page's address: {problem}")
        take.sited.set()

    # ---- transcription

    def transcribe(self, samples, take):
        """Main thread, the microphone has closed: hand the recording to the engine thread."""
        if self.state == "idle" and SPEAKERS is not None:
            SPEAKERS.restore()  # unless the next recording has begun already; its end un-mutes
        if samples and take.pressed:  # what the recording lacks of the time since the key went down, at most
            take.gap = max(0.0, self.recorder.stopped - take.pressed - len(samples) / 4 / RATE)
        self.placed(samples, take)

    def placed(self, samples, take):
        """Main thread: on, once it is known where the text will land (or that the app does not say)."""
        if take.early and not take.looked.is_set() and time.monotonic() - take.made < self.TAIL:
            # No tail went by while the cursor's surroundings were read. The read keeps the time the tail
            # gave it, with the main thread free as it was then; after that, the wait below, as ever.
            return timer(0.005, lambda: self.placed(samples, take))
        take.given = time.monotonic() - take.made  # how much of the tail's time has gone by here (shape() gives the page's address the rest)
        take.looked.wait(0.5)
        where = take.where
        take.selection = where.selection if where else ""
        if take.command and (samples or take.instruction) and not take.selection and can_control() and not locked() and (where is None or where.role != "AXSecureTextField"):
            return copy_selection(lambda text: (setattr(take, "selection", text), self.queue(samples, take)))
        self.queue(samples, take)

    def queue(self, samples, take):
        if take.instruction and not take.selection:
            self.pending -= 1
            return self.flash("Select some text first")
        start = time.monotonic()
        seconds = len(samples or b"") / 4 / RATE
        take.samples = samples  # for deliver(): the recording is kept when history and keep_audio are on

        def job():
            text, problem, loudness, heard_at = "", None, 0.0, start
            try:
                if samples:
                    loudness = loudest(samples)
                if take.instruction:
                    take.heard = take.instruction
                elif seconds >= 0.3 and loudness > 0.0005:  # quieter is an idle input; the engine's speech detector judges the rest
                    if self.engine is None:
                        raise RuntimeError("the speech engine is not available")
                    raw = self.engine.transcribe(samples, dictionary(self.config))
                    take.heard = clean(raw, 1.0 if self.engine.agreed else loudness)
                    take.engine = self.engine.used
                    heard_at = time.monotonic()
                if take.heard:
                    text = self.shape(take.heard, take)
            except Exception as error:
                problem = error
            self.rested = uptime()
            on_main(self.transcribed, text, problem, take, seconds, loudness, heard_at - start, time.monotonic() - heard_at)
        self.work.put(job)

    def shape(self, heard, take):
        """Engine thread: from what was heard to what gets inserted."""
        where = take.where
        app = where.app if where else ""
        if take.command:
            if self.polisher is None:
                raise RuntimeError("commands need the clean-up model, which is not installed")
            self.polisher.log_words = getattr(self.config, "log_transcripts", False)  # as tidy() sets it: a command does not pass there
            return self.polisher.command(heard, take.selection, app=app).strip()
        if take.early:  # no tail went by while the page's address was read (it picks the style): it gets what is left of that time, if it still needs it
            take.sited.wait(max(0.0, self.TAIL - take.given))
        replaced = False
        if self.config.press_enter:
            rest, take.enter = without_enter(heard)
            if not take.enter and self.config.replacements:  # a correction may spell the phrase: "presenter" = "press enter"
                rest, take.enter = without_enter(expand(heard, self.config.replacements))
                replaced = take.enter                        # … and then they have been applied: not a second time in tidy()
            if take.enter:
                heard = rest                                 # Return follows the text
            if not heard:
                return ""
        for cue, written in self.config.snippets.items():
            if squash(cue) == squash(heard):
                return str(written)  # the whole dictation was a snippet's cue
        config = SimpleNamespace(**{**vars(self.config), "replacements": {}}) if replaced else self.config
        return tidy(heard, config, self.polisher, style_for(self.config, where), app, where.before if where and where.known else "")

    def transcribed(self, *result):
        self.pending -= 1
        self.tap_esc()                                        # nothing is left for Esc to stop: no key waits on us while the text goes in
        try:
            self.conclude(*result)
        finally:
            self.refresh()                                    # whatever became of it: the "working" pill must not stay

    def conclude(self, text, problem, take, seconds, loudness, heard, shaped):
        if problem is not None:
            if take.heard and not take.instruction:           # what was said outlives the failure
                self.recent.appendleft(SimpleNamespace(text=take.heard, heard=""))
            log(f"{'command' if take.command else 'transcription'} failed: {problem}")
            self.flash("Speech engine unavailable" if self.engine_failed else "Clean-up model missing" if take.command and self.polisher is None
                       else "Command failed" if take.command else "Transcription failed")
        elif not text and not take.enter:
            log(f"nothing to transcribe ({seconds:.1f} s, peak level {loudness:.4f})")
            self.flash("Microphone unavailable" if not seconds else
                       "The microphone is silent — muted, or the wrong input?" if seconds > 0.5 and loudness < 1e-4 else "No speech heard")
        else:
            start = (f"; key seen after {take.lag * 1000:.0f} ms, microphone open after {take.opened * 1000:.0f} ms,"
                     f" at most {take.gap * 1000:.0f} ms missing at the start, models idle for {take.idle:.0f} s before;"
                     f" quiet {'not known' if take.quiet is None else f'{take.quiet:.2f} s'} before the end, tail {'skipped' if take.early else 'kept'}") if take.pressed else ""
            log(f"{'command' if take.command else 'dictation'}: {seconds:.1f} s of audio (peak level {loudness:.4f}), speech {heard * 1000:.0f} ms"
                f"{f' ({take.engine})' if take.engine else ''} + shaping {shaped * 1000:.0f} ms"
                f" → {len(text)} characters{start}" + (f": {text}" if self.config.log_transcripts else ""))
            if take.made <= self.skip_until:
                take.insert = False  # Esc was pressed while this was being worked on
            self.deliver(text, take, seconds)

    def deliver(self, text, take, seconds):
        if text:
            self.recent.appendleft(SimpleNamespace(text=text, heard="" if take.command else take.heard))
            try:
                if not take.command:
                    self.tally.add(len(text.split()), seconds)
                if self.config.history:
                    now = time.localtime()
                    name = time.strftime("%Y%m%d-%H%M%S-", now) + os.urandom(3).hex()  # the entry's id, and the name of its recording
                    audio = bool(take.samples) and self.config.keep_audio
                    record({"id": name, "time": time.strftime("%Y-%m-%d %H:%M:%S", now), "app": take.where.app if take.where else "",
                            "kind": "command" if take.command else "dictation", "heard": take.heard, "text": text, "audio": f"{name}.wav" if audio else ""})
                    if audio:
                        self.keeper.keep(name, take.samples, self.config.keep_audio_mb)  # written later, by a thread of its own
            except Exception as problem:  # the count and the history are extras: the text still goes in
                log(f"could not update the tally or the history: {problem}")
        if not take.insert:
            return
        if locked():
            log("the screen is locked — the text is under Recent in the menu, not inserted")
            return
        if not can_control():
            if text:
                copy(text)
                self.flash("Copied — press ⌘V")
            return
        where, enter, front = take.where, take.enter, frontmost()
        if where is not None and front is not None and front.pid != where.pid:
            if take.command and text:  # its answer belongs over a selection that is in the other app
                return self.keep(text, "The app changed — the answer is on the clipboard")
            where, enter = front, False  # another app is in front now: nothing is known about its cursor, and Return was not meant for it
        self.insert(text if take.command else fit(text, where, self.config.trailing_space, style_for(self.config, where), dictionary(self.config)), enter,
                    split=where is not None and terminal(where.bundle), stay=take.command, where=where)
        if self.config.sounds:
            play("Pop")

    def insert(self, text, enter=False, split=False, stay=False, where=None):
        """The text goes in: typed, or (the setting, and see typed()) with ⌘V, in parts where one
        big paste would be folded away. Then Return if asked — each only once what went before is
        out and taken: the clipboard must still hold a text when its ⌘V is acted upon, and Return
        must never be pressed on its own. `where` is what the dictation knew of the place it goes to."""
        now = frontmost()
        meant = now.pid if now is not None else None  # the app in front as this insertion is asked for: the only one its Return is for
        batch = SimpleNamespace(pid=meant if stay else None, sent=0)  # this insertion: its parts, its Return, and the app its first part
        # went to — which with `stay` (a command's answer: it belongs over its selection) can only be the app it was asked for

        def step(action, last=False):
            def run():
                front = frontmost()
                pid = front.pid if front is not None else None
                if locked():               # (the notification that empties the outbox may still be on its way)
                    self.outbox.clear()
                    return log("the screen is locked — what was still to be inserted is under Recent in the menu")
                if batch.pid is None:
                    batch.pid = pid
                if pid != batch.pid or last and pid != meant:  # the user has moved to another app: the rest must not follow them there
                    self.outbox = deque(entry for entry in self.outbox if entry[0] is not batch)
                    if not last:           # (only the Return was left: the text is in, and Return was not meant for this app)
                        copy(text)
                        self.flash("Stopped part-way — the whole text is on the clipboard" if batch.sent else "The app changed — the text is on the clipboard")
                    return
                batch.sent += 1
                action()
            return run
        def still():
            front = frontmost()
            return front is not None and front.pid == batch.pid and not locked()

        def pasting(part):
            return step(lambda: paste(part, self.config.restore_clipboard, lambda kept=True: self.missed(kept, batch), text))

        def text_in():
            """Typed or pasted: decided now, for the app that is in front now and what has the focus there —
            the text may have waited (a key still held, an earlier insertion), and the app may be another."""
            place = frontmost()
            if place is not None:
                known = where if where is not None and where.pid == place.pid else place
                place = SimpleNamespace(**{**vars(known), "kind": focus_kind(place.pid) or getattr(known, "kind", ""), "site": ""})
                read_site(place)  # (anew as well: the tab may be another)
            way = way_in(text, place, self.config, enter)
            if way != "paste" and not plain_keyboard():
                way = "paste"  # an input method takes every key press before the app does
            keys = key_strokes(text) if way == "keys" else None
            if way == "keys" and not keys:
                way = "paste"  # (the layout was not readable, or the text has no character with a key)
            if place is not None:  # which way, and what the place looked like: the answer to "why was this pasted?", and the name for [inserts]
                log(f"{WAYS[way]} into {place.app} ({', '.join(filter(None, (place.kind or 'focus unknown', place.site)))})")
            if way != "paste":
                return type_out(text, still, lambda: self.halted(batch, text), keys)
            first, *rest = pieces(text) if split or place is not None and terminal(place.bundle) else [text]
            self.outbox.extendleft((batch, pasting(part)) for part in reversed(rest))  # ahead of this insertion's Return and of the next insertion
            paste(first, self.config.restore_clipboard, lambda kept=True: self.missed(kept, batch), text)
        if text:
            self.outbox.append((batch, step(text_in)))
        if enter:
            self.outbox.append((batch, step(lambda: press(36, 0), last=True)))
        self.asked = time.monotonic()
        self.pump()

    def halted(self, batch, text):
        """A text was being typed when another app came to the front or the screen was locked: the
        rest of it and what was to follow (its Return) stay unsent, and the whole text is kept."""
        self.outbox = deque(entry for entry in self.outbox if entry[0] is not batch)
        if locked():
            return log("the screen is locked — the text was typed in part; all of it is under Recent in the menu")
        self.keep(text, "Stopped part-way — the whole text is on the clipboard")

    def keep(self, text, note):
        """Puts a text on the clipboard once no ⌘C or ⌘V of ours is out: before that it would be
        read as the answer to that ⌘C, or pasted in place of that ⌘V's text."""
        if not landed():
            timer(0.05, lambda: self.keep(text, note))
            return
        settle()
        copy(text)
        self.flash(note)

    def missed(self, kept=True, batch=None):
        """Nothing read what we pasted: it is on the clipboard now (or only under Recent, if something
        else took the clipboard), and everything that was waiting stays unsent."""
        later = batch is not None and any(entry[0] is not batch for entry in self.outbox)
        self.outbox.clear()
        self.pump()
        self.flash(("Not pasted — the text is under Recent" if not kept else
                    "Not pasted (secure input is on) — ⌘V pastes it" if secure_input() else "Not pasted — the text is on the clipboard")
                   + (" (what followed it: under Recent)" if later else ""))

    def pump(self):
        while self.outbox and landed():
            held = Quartz.CGEventSourceFlagsState(Quartz.kCGEventSourceStateHIDSystemState) & (COMMAND | OPTION | CONTROL | SHIFT)
            if held and time.monotonic() - self.asked < 0.6:
                break  # with ⌥, ⌃ or ⇧ still down our ⌘V would be some other shortcut: give the key a moment to come up
            batch, run = self.outbox.popleft()
            try:
                run()
            except Exception:              # what was to follow must not go in without it, least of all the Return
                log("internal error:\n" + traceback.format_exc())
                self.outbox = deque(entry for entry in self.outbox if entry[0] is not batch)
                self.flash("Not inserted — the text is under Recent")
            self.asked = time.monotonic()
        if self.outbox and self.pumping is None:
            self.pumping = timer(0.05, self.pump, repeats=True)
        elif not self.outbox and self.pumping is not None:
            self.pumping.invalidate()
            self.pumping = None

    def add_selection(self):
        """Menu → Add Selection to Dictionary."""
        def add(text):
            word = " ".join(text.split())
            if not word or len(word) > 60:
                self.flash("Select a word or a name first")
            else:
                self.flash(f"Added “{word}”" if remember(word) else f"“{word}” is in the dictionary")
        where = frontmost()
        if where is None or not can_control():
            return add("")
        read_focus(where)
        add(where.selection) if where.selection else copy_selection(add)

    # ---- UI

    def flash(self, text):
        lasts = max(1.5, len(text) / 15)  # long enough to read
        self.note = (text, time.monotonic() + lasts)
        self.refresh()
        timer(lasts + 0.05, self.refresh)

    def problem(self):
        if self.engine_failed:
            return self.engine_status
        if not can_control():
            return f"Accessibility is off for {HOST_NAME}"
        if microphone() != "allowed":
            return f"Microphone is off for {HOST_NAME}"
        return None

    def refresh(self):
        self.tap_esc()
        recording = self.state != "idle" and self.armed
        if self.note and self.note[1] > time.monotonic():
            self.hud.show("note", self.note[0])  # (a new recording clears the note, so the pill is never late)
        elif recording:
            self.hud.show("recording", command=self.command)
        elif self.pending > 0:
            self.hud.show("working")
        else:
            self.hud.hide()
        problem = None if recording or self.pending > 0 else self.problem()
        button = self.status.button()
        button.setImage_(icon("recording" if recording else "working" if self.pending > 0 else "problem" if problem else "idle"))
        button.setContentTintColor_((NSColor.systemPurpleColor() if self.command else NSColor.systemRedColor()) if recording else None)
        button.setToolTip_(f"Hark: {problem}" if problem else f"Hark: hold {self.label} to dictate")

    def quit(self, why):
        try:
            log(why)
            for audio in self.recorder.folder.glob("*.wav"):  # a recording in flight must not outlive the app
                audio.unlink(missing_ok=True)
            if self.polisher is not None:                     # Qwen 4's server ends half a minute after the last Hark has gone
                self.polisher.close()
            if self.settings is not None:                     # the settings page goes with us
                self.settings.stop()
        finally:
            leave(0)

    def set(self, key, value):
        """A setting changed from the menu or the settings page: applies now and is written to the
        config file. False when it could not be written."""
        setattr(self.config, key, value)
        try:
            save_setting(key, value)
        except Exception as problem:  # read-only, a full disk, a file that one line cannot change — or anything nobody foresaw: it is said, too
            log(f"could not save {key}: {problem}" if isinstance(problem, (OSError, ValueError)) else f"could not save {key}:\n{traceback.format_exc()}")
            self.flash("Not saved: it holds until Hark restarts (see the log)")
            return False
        return True

    def open_settings(self):
        """Menu → Settings…: the settings page in the browser. This process serves it, to this Mac only
        (settings_web.py). Its address holds a secret: it is handed to the browser, never logged or
        printed — and not given to `open` either, whose arguments every program on this Mac can list."""
        try:
            if self.settings is None:
                import settings_web  # only when asked for: Hark starts without it
                self.settings = settings_web.Server(settings_web.App(self, sys.modules[__name__]), on_main, log)
            address = self.settings.address()  # starts the server — again, if it has stopped for want of use
        except Exception as problem:
            log(f"the settings page could not be started: {problem}")
            return self.flash("The settings page could not be started (see the log)")
        if not NSWorkspace.sharedWorkspace().openURL_(NSURL.URLWithString_(address)):
            self.flash("No browser could be opened for the settings page")

    def fill_menu(self, menu):
        menu.removeAllItems()
        self.actions = []

        def add(title, action=None, checked=False, to=menu):
            item = to.addItemWithTitle_action_keyEquivalent_(title, "menuAction:" if action else None, "")
            item.setState_(1 if checked else 0)
            if action:
                item.setTarget_(self.bridge)
                item.setTag_(len(self.actions))
                self.actions.append(action)
            return item

        def submenu(title):
            inner = NSMenu.alloc().init()
            add(title).setSubmenu_(inner)
            return inner

        def settings(pane):
            return lambda: NSWorkspace.sharedWorkspace().openURL_(NSURL.URLWithString_("x-apple.systempreferences:" + pane))

        config = self.config
        if self.state != "idle":  # a way out that needs no key events: a password field withholds them from us
            add("Finish Recording", self.finish)
            add("Cancel Recording", lambda: self.cancel("from the menu"))
            menu.addItem_(NSMenuItem.separatorItem())
        add(f"Hold {self.label} to dictate" + (" · double-tap for hands-free" if config.hands_free else ""))
        if self.polisher is not None:
            add(f"Hold {self.label}+{self.command_label} to edit the selection by voice")
        if self.family == FN:
            add(f"Tap {self.label} with ⇧ held to insert the last transcript again" + (
                f", with ⌥ for “{next(iter(config.transforms))}”" if self.polisher is not None and config.transforms else ""))
        add(f"Speech: {self.engine_status}")
        add(f"Clean-up model: {self.polisher.label if self.polisher is not None else self.polisher_status}")
        if self.polisher is not None and "MTPLX" in self.polisher.label:
            add("Powered by MTPLX: github.com/youssofal/mtplx", lambda: subprocess.Popen(["/usr/bin/open", "https://github.com/youssofal/mtplx"]))
        if not can_control():
            add(f"⚠︎ Enable Accessibility for {HOST_NAME}…", settings("com.apple.preference.security?Privacy_Accessibility"))
        if microphone() != "allowed":
            add(f"⚠︎ Allow the microphone for {HOST_NAME}…", settings("com.apple.preference.security?Privacy_Microphone"))
        if self.family == FN and globe_key_hint():
            add("⚠︎ Set “Press 🌐 key to” → Do Nothing…", settings("com.apple.Keyboard-Settings.extension"))
        if secure_input():
            add(f"⚠︎ {secure_input()} has secure input on: Esc and other keys are hidden from Hark")
        menu.addItem_(NSMenuItem.separatorItem())

        levels = submenu("Clean-up")
        for level, title in LEVELS.items():
            add(title, (lambda level=level: self.set("cleanup", level)) if level != "medium" or self.polisher is not None else None,
                checked=config.cleanup == level, to=levels)
        styles = submenu("Style")
        for style in ("auto", *STYLES):
            add("By App" if style == "auto" else style.capitalize(), lambda style=style: self.set("style", style), checked=config.style == style, to=styles)
        add("Mute Sound While Recording", lambda: self.set("mute_while_recording", not config.mute_while_recording), checked=config.mute_while_recording)
        menu.addItem_(NSMenuItem.separatorItem())

        if self.polisher is not None and config.transforms:
            transforms = submenu("Transform Selection")
            for name, instruction in config.transforms.items():
                add(str(name), lambda instruction=str(instruction): self.transform(instruction), to=transforms)
        last = self.recent[0] if self.recent else None
        add("Insert Last Transcript", (lambda: timer(0.1, lambda: self.insert(last.text.rstrip("\n")))) if last and can_control() else None)
        add("Copy Last Transcript", (lambda: copy(last.text)) if last else None)
        if self.dropped:
            add("Recover Cancelled Dictation", lambda: timer(0.1, self.recover))  # (once the menu has closed)
        if last and last.heard and last.heard != last.text:
            add("Copy Last As Heard", lambda: copy(last.heard))  # before the clean-up touched it
        if self.recent:
            recent = submenu("Recent")
            for entry in self.recent:
                add(entry.text if len(entry.text) <= 60 else entry.text[:59] + "…", lambda entry=entry: copy(entry.text), to=recent)
        if self.tally.line():
            add(self.tally.line())
        menu.addItem_(NSMenuItem.separatorItem())
        add("Settings…", self.open_settings)
        add("Add Selection to Dictionary", self.add_selection if can_control() else None)
        add("Edit Dictionary…", lambda: subprocess.Popen(["/usr/bin/open", "-t", str(dictionary_file())]))
        add("Edit Config…", lambda: subprocess.Popen([str(HOME / "hark"), "config"]))
        add("Show Log", lambda: subprocess.Popen(["/usr/bin/open", str(Path.home() / "Library/Logs/Hark/hark.log")]))
        menu.addItem_(NSMenuItem.separatorItem())
        add("Quit Hark", lambda: self.quit("Hark stopped"))


def play(name):
    sound = NSSound.soundNamed_(name)
    if sound is not None:
        sound.setVolume_(0.3)
        sound.play()


# ---------------------------------------------------------------------------- commands

def run(config):
    global SPEAKERS
    STATE.mkdir(parents=True, exist_ok=True)
    lock = os.open(STATE / "hark.pid", os.O_CREAT | os.O_RDWR, 0o644)
    try:  # one instance only: an exclusive lock that the kernel releases when the process dies
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except OSError:
        print("Hark is already running", file=sys.stderr)
        return 0
    os.ftruncate(lock, 0)
    record_host()  # before the pid: whoever finds the new pid in that file finds this Hark's record beside it
    os.write(lock, f"{os.getpid()}\n".encode())

    SPEAKERS = Speakers()
    application = NSApplication.sharedApplication()
    application.setActivationPolicy_(NSApplicationActivationPolicyAccessory)  # menu bar only, no Dock icon
    hark = Hark(config)
    application.setDelegate_(hark.bridge)
    # `hark stop` sends SIGTERM: leave the way Quit does (sound un-muted, clipboard settled, no audio on disk).
    MachSignals.signal(signal.SIGTERM, lambda _signal: hark.quit("Hark stopped"))
    # `hark settings` sends SIGINFO: the settings page, as from the menu. (A Hark that does not know the signal ignores it.)
    MachSignals.signal(signal.SIGINFO, lambda _signal: hark.open_settings())
    # A menu-bar process with no window gets napped and its timers stretched; the hotkey must not wait for that.
    hark.activity = NSProcessInfo.processInfo().beginActivityWithOptions_reason_(
        NSActivityUserInitiatedAllowingIdleSystemSleep, "waiting for the dictation hotkey")
    application.run()
    return 0


def transcribe_file(config, path):
    """Speech → text for an audio file, through the same steps as a dictation."""
    with tempfile.TemporaryDirectory() as folder:
        wav = Path(folder) / "audio.wav"
        subprocess.run(["/usr/bin/afconvert", "-f", "WAVE", "-d", f"LEF32@{RATE}", "-c", "1", path, str(wav)], check=True)
        samples = read_wav(wav)
    engine = Speech(config)
    start = time.monotonic()
    raw = engine.transcribe(samples, dictionary(config))
    heard = clean(raw, 1.0 if engine.agreed else loudest(samples))
    took = time.monotonic() - start
    print(f"[{engine.label}, {len(samples) / 4 / RATE:.1f} s of audio, {took * 1000:.0f} ms]", file=sys.stderr)
    try:  # as in the app: a clean-up model that cannot be loaded costs the clean-up, not the transcript
        polisher = await_polisher(load_polisher(config)) if config.cleanup != "none" else None
    except Exception as problem:
        polisher = None
        print(f"[clean-up unavailable ({problem}): tidied by rule]", file=sys.stderr)
    start = time.monotonic()
    text = tidy(heard, config, polisher)
    if polisher is not None:
        print(f"heard:   {heard}\n[clean-up “{config.cleanup}”: {(time.monotonic() - start) * 1000:.0f} ms]", file=sys.stderr)
    print(text)
    return 0


def polish_text(config, arguments):
    """`hark polish TEXT` cleans a transcript; `hark polish --command INSTRUCTION [TEXT]` applies an instruction."""
    polisher = await_polisher(load_polisher(config))
    if polisher is None:
        print(f"The clean-up model is not installed (looked for in {config.cleanup_model})" if config.cleanup_model else 'The clean-up model is switched off (cleanup_model = "")', file=sys.stderr)
        return 1
    start = time.monotonic()
    if arguments[0] == "--command":
        print(polisher.command(arguments[1], " ".join(arguments[2:]), app=""))
    else:
        print(polisher.clean(" ".join(arguments), style="neutral", app="", before="", dictionary=dictionary(config)))
    print(f"[{(time.monotonic() - start) * 1000:.0f} ms]", file=sys.stderr)
    return 0


def history(count):
    path = STATE / "history.jsonl"
    if not path.exists():
        print("No history. It is kept only with Keep history switched on (`./hark settings`), which is  history = true  in the config.")
        return 0
    lines = [line for line in path.read_text(encoding="utf-8", errors="replace").split("\n") if line.strip()]  # (splitlines would also cut at a U+2028 inside a text)
    for line in lines[-count:] if count > 0 else []:
        try:
            entry = json.loads(line)
            print(f"{entry['time']}  {entry['app'] or '?'}\n    {entry['text']}")
        except (ValueError, KeyError, TypeError):  # a line cut short by a crash or a full disk hides only itself
            print("?  (an entry that cannot be read)")
    return 0


def setup_tier():
    """What `hark setup` was last asked to install ("full", "light" or "speech"), or "" when it has not run."""
    try:
        return (HOME / "models/.tier").read_text().strip()
    except OSError:
        return ""


def doctor(config):
    """Status checks only: nothing here opens the microphone or shows a permission prompt."""
    problems = 0

    def report(ok, title, detail, fix=""):
        nonlocal problems
        print(f"{'✓' if ok else '✗'} {title}: {detail}")
        if not ok:
            problems += 1
            if fix:
                print(f"    → {fix}")

    print(f"Hark doctor — macOS {os.popen('/usr/bin/sw_vers -productVersion').read().strip()}, Python {sys.version.split()[0]}")
    # The permissions are those of the app Hark runs under, and macOS answers each process for its own app: a doctor
    # in another app's shell (an AI coding agent's, a second terminal) would report on the wrong one. So the running
    # Hark writes down what it finds (record_host), and that record speaks here wherever this process cannot.
    pid, mine, theirs = running(), host_identity()[0], host_record()
    if pid is None or theirs.get("pid") != str(pid):
        theirs = None  # no Hark is running, or one that left no record: what is there is an earlier run's
    proper = "double-click “Start Hark.command” in Finder (that starts Hark from Terminal), or type ./hark start in your own terminal app"
    if theirs is not None and not (mine and theirs.get("app") == mine):
        name, allowed, state = theirs.get("name"), theirs.get("accessibility") == "yes", theirs.get("microphone")
        if name:
            print(f"  Hark is running under {name} ({theirs.get('app')}): the permissions are that app's, and the next two lines say what the running Hark found")
            fixes = [f"System Settings → Privacy & Security → {pane} → enable {name}" for pane in ("Accessibility", "Microphone")]
            if state != "denied":
                fixes[1] = f"click Allow in the window where macOS asks whether {name} may use the microphone (Hark asks again at the next dictation)"
        else:
            print("  Hark is running, but under no app: it was started from a shell that belongs to none (an AI coding agent's, for one). "
                  "The next two lines say what the running Hark found")
            fixes = [f"stop Hark (./hark stop), then {proper}"] * 2
        report(allowed, "Accessibility (watch the hotkey, type or paste, read the cursor's surroundings)", "enabled" if allowed else "not enabled", fixes[0])
        report(state == "allowed", "Microphone", state if state in ("allowed", "denied") else "not answered yet — macOS is asking for it", fixes[1])
    elif not mine and pid is None:
        report(False, "Permissions", "this shell belongs to no app (it is an AI coding agent's, or a background job's), so a Hark started from here "
               "has no app that can hold its microphone and Accessibility permissions", proper)
    elif not mine:
        report(False, "Permissions", f"Hark is running (pid {pid}) but left no record of its app (it was started before Hark kept one), and this shell "
               "belongs to no app: doctor cannot tell from here whether Hark has its permissions",
               "type ./hark doctor in the app Hark was started from; or ./hark restart there once, and doctor can tell from anywhere")
    else:
        print(f"  Permissions belong to the app this was started from: {HOST_NAME}" + (f" ({HOST.bundleIdentifier()})" if HOST else ""))
        if pid is not None and theirs is None:
            print(f"! Hark is running (pid {pid}) but left no record of its app (it was started before Hark kept one): the next two lines speak for "
                  f"{HOST_NAME} only. If Hark was started from another app they say nothing about it; ./hark restart in Hark's own app makes it keep the record")
        report(can_control(), "Accessibility (watch the hotkey, type or paste, read the cursor's surroundings)", "enabled" if can_control() else "not enabled",
               f"System Settings → Privacy & Security → Accessibility → enable {HOST_NAME}")
        state = microphone()
        if state == "ask" and theirs is not None:  # Hark runs under this app and asked when it started: the question is still open
            report(False, "Microphone", "not answered yet — macOS is asking for it",
                   f"click Allow in the window where macOS asks whether {HOST_NAME} may use the microphone (Hark asks again at the next dictation)")
        else:
            report(state != "denied", "Microphone", {"allowed": "allowed", "ask": "not asked yet — macOS will ask when Hark starts", "denied": "denied"}[state],
                   f"System Settings → Privacy & Security → Microphone → enable {HOST_NAME}")
    try:
        shim()  # maps the library and looks up its functions; no model is loaded
        stale = ""
    except Exception as problem:
        stale = str(problem)
    report(not stale, "Speech library", stale or "built", "run: ./hark setup")
    fits = config.language.strip().lower() in Parakeet.LANGUAGES
    if config.engine == "parakeet" and not fits:
        report(False, "Engine", f"Parakeet does not know the language “{config.language}”", 'set engine = "auto" or "whisper"')
    for name, path, needed in (("Parakeet", config.parakeet_model, config.engine == "parakeet" or config.engine == "auto" and fits),
                               ("Whisper", config.model, config.engine == "whisper" or config.engine == "auto" and not (fits and config.parakeet_model.exists()))):
        if path.exists():
            report(True, f"Speech model, {name}", f"{path} ({path.stat().st_size // 1_000_000} MB)")
        elif needed:
            report(False, f"Speech model, {name}", f"missing: {path}", "run: ./hark setup")
        elif config.engine == "auto":
            print(f"  Speech model, {name}: not installed ({'short phrases get no second opinion' if name == 'Whisper' else 'not used for this language'})")
    tier = setup_tier()      # what `hark setup` was asked to install: full, light, speech, or "" before the first setup
    if Path(config.cleanup_model or "/") not in [HOME / name for name in CLEANUP_MODELS]:
        tier = ""            # a folder of the user's own choosing: setup has no say about it
    if not config.cleanup_model:
        print("  Clean-up model: switched off (cleanup_model = \"\")")
    elif Path(config.cleanup_model).exists():
        problem = cleanup_problem(config.cleanup_model)
        qwen = (Path(config.cleanup_model) / "mtplx_runtime.json").is_file()
        if problem:
            report(False, "Clean-up model", f"{config.cleanup_model} is there but cannot be used: {problem}",
                   "run: ./hark setup --full" if qwen else "run: ./hark setup --light")
        elif tier == "full" and not qwen:
            report(False, "Clean-up model", f"Qwen 4 was chosen at setup but is not installed yet; the small model is used meanwhile ({config.cleanup_model})",
                   "run: ./hark setup --full   (it continues the download)")
        else:
            report(True, "Clean-up model (tidies dictations, runs commands)", str(config.cleanup_model))
            if (Path(config.cleanup_model) / "mtplx_runtime.json").is_file():
                import qwen4
                state = qwen4.Server(config.cleanup_model).state()
                print(f"    {qwen4.NAME}, {qwen4.CREDIT}. Its server (port {qwen4.PORT}, this Mac only) is "
                      + {"ready": "up", "loading": "loading the model", "down": "not running: Hark starts it, and it takes about a minute and a half",
                         "foreign": "NOT ours: something else answers on that port"}[state])
    elif tier in ("full", "light"):
        report(False, "Clean-up model", f"not installed yet ({config.cleanup_model}); until then dictations are tidied by rule and voice commands are off",
               f"run: ./hark setup --{tier}   (it continues where it stopped)")
    else:
        print(f"  Clean-up model: not installed — dictations are tidied by rule, voice commands are off. To add one: "
              f"./hark setup --light (4 GB download, 16 GB of memory) or ./hark setup --full (37 GB download, 48 GB of memory)")
    report(True, "Config", str(CONFIG) if CONFIG.exists() else f"defaults (no {CONFIG})")
    board = NSPasteboard.generalPasteboard()
    blind = config.restore_clipboard and board.respondsToSelector_("accessBehavior") and board.accessBehavior() != 2
    print(f"  hotkey {HOTKEYS[config.hotkey.lower()][0]} · language {config.language} · style {config.style}"
          f" · engine {config.engine} · {len(dictionary(config))} dictionary words" + (" · clipboard cannot be restored (macOS would prompt)" if blind else ""))
    if hint(dictionary(config))[1] < len(dictionary(config)):
        print(f"! Dictionary: only the first {hint(dictionary(config))[1]} of {len(dictionary(config))} entries fit into whisper's vocabulary hint; the rest still guide the clean-up")
    if HOTKEYS[config.hotkey.lower()][3] == FN and globe_key_hint():
        print(f"! 🌐 key: {globe_key_hint()}")
    if locked():
        print("! The screen is locked: Hark does not start a dictation until it is unlocked")
    elif secure_input():
        print(f"! Secure input is on right now, held by {secure_input()} (a password field, or a terminal's Secure Keyboard Entry): "
              "Esc and other keys are hidden from Hark, and pasting may be refused")
    print("All good." if problems == 0 else f"{problems} thing{'s' if problems != 1 else ''} to fix.")
    return 0 if problems == 0 else 1


def main(arguments):
    global LOG_ASIDE
    command = arguments[0] if arguments else "run"
    if arguments == ["host"]:  # the launcher asks before a start, also when the config has an error: the app a Hark started from this shell would belong to
        app, name = host_identity()
        if app:
            print(f"app={app}\nname={name}")  # the same lines as in the record (record_host); nothing when this shell belongs to no app
        return 0
    try:
        config = load_config()
    except Exception as problem:
        print(f"error in {CONFIG}: {problem}", file=sys.stderr)
        return 2
    try:
        if command == "run" and len(arguments) <= 1:
            return run(config)
        # These two print their answer and nothing else on standard output ("./hark selftest" reads it from there):
        # what a model writes to the log while it loads goes beside the timings, on standard error.
        LOG_ASIDE = command in ("transcribe", "polish")
        if command == "transcribe" and len(arguments) == 2:
            return transcribe_file(config, arguments[1])
        if command == "polish" and len(arguments) >= 2 and (arguments[1] != "--command" or len(arguments) >= 3):
            return polish_text(config, arguments[1:])
        if command == "doctor" and len(arguments) == 1:
            return doctor(config)
        if command == "add" and len(arguments) >= 2:
            for word in arguments[1:]:
                entry = " ".join(word.split())
                if not entry or entry.startswith("#"):
                    print(f"not a usable entry: {word!r}")
                else:
                    print(("added: " if remember(word) else "already there: ") + entry)
            return 0
        if command == "dictionary" and len(arguments) == 1:
            return subprocess.run(["/usr/bin/open", "-t", str(dictionary_file())]).returncode
        if command == "history" and len(arguments) <= 2 and all(count.isascii() and count.isdigit() for count in arguments[1:]):
            return history(int(arguments[1]) if len(arguments) == 2 else 20)
    except Exception as problem:
        print(f"error: {problem}", file=sys.stderr)
        return 1
    finally:
        LOG_ASIDE = False
    print("usage: hark.py [run | transcribe FILE | polish TEXT | polish --command INSTRUCTION [TEXT] | doctor | host | add WORD… | dictionary | history [N]]"
          "   (normally started through ./hark)", file=sys.stderr)
    return 2


if __name__ == "__main__":
    signal.signal(signal.SIGINT, signal.SIG_DFL)  # Ctrl-C ends any command at once; a normal exit would run ggml's static destructors
    leave(main(sys.argv[1:]))
