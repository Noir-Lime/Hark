"""The launcher (the zsh script `hark`) and "Start Hark.command", against temporary folders with stand-ins.

    python3 test_launcher.py         PASS / FAIL lines, then ALL PASS; a few seconds, standard library only

Every test runs a copy of the launcher in a temporary folder, with a temporary HOME. In the place of Hark's Python
(.venv/bin/python) stands a small shell script: it answers `host` from a file (the app "this shell belongs to"),
writes down how it was called, and for `run` plays a Hark that keeps the record of its app and then waits to be
stopped. No real Hark is started, nothing is spoken, opened or installed, and the real state folder is never touched.
"""
import os, shutil, signal, subprocess, sys, tempfile, time
from pathlib import Path

HERE = Path(__file__).resolve().parent
SCRATCH = Path(tempfile.mkdtemp(prefix="hark-launcher-test-")).resolve()
failures = []
def check(name, ok, detail=""):
    print(("PASS  " if ok else "FAIL  ") + name + ("" if ok or not detail else f"   [{detail}]"))
    if not ok: failures.append(name)

# Hark's Python. `host`: the lines of host.txt (none: this shell belongs to no app). `run`: a Hark that writes its
# record and its pid, then waits (twenty seconds at most, should a test forget it). Every call is written to calls.txt.
PYTHON = """#!/bin/sh
here="$(cd "$(dirname "$0")/../.." && pwd)"
shift
echo "$*" >> "$here/calls.txt"
case "$1" in
  host)
    if [ -f "$here/host-fails" ]; then echo "Killed: 9" >&2; exit 137; fi
    if [ -f "$here/host.txt" ]; then cat "$here/host.txt"; fi ;;
  run)
    state="$HOME/Library/Application Support/Hark"
    mkdir -p "$state"
    if [ ! -f "$here/keeps-no-record" ]; then
      { echo "pid=$$"; if [ -f "$here/host.txt" ]; then cat "$here/host.txt"; else echo "app="; echo "name="; fi; echo "accessibility=no"; echo "microphone=ask"; } > "$state/hark.host"
    fi
    echo $$ > "$state/hark.pid"
    count=0; while [ $count -lt 100 ]; do sleep 0.2; count=$((count + 1)); done ;;
  transcribe)
    echo "[stand-in engine, 3.0 s of audio, 5 ms]" >&2
    echo "This is a quick test of local dictation on this Mac." ;;
  doctor) echo "the doctor's lines" ;;
esac
"""
# `say`: writes down its arguments and makes the file after -o. With no-voice beside it, it knows no voice by name.
SAY = """#!/bin/sh
here="$(dirname "$0")"
echo "$*" >> "$here/say.txt"
if [ -f "$here/no-voice" ] && [ "$1" = "-v" ]; then echo "Voice \\`$2' not found." >&2; exit 1; fi
while [ $# -gt 1 ]; do if [ "$1" = "-o" ]; then echo audio > "$2"; fi; shift; done
"""
TERMINAL, EDITOR = "app=com.example.terminal\nname=Example Terminal\n", "app=com.example.editor\nname=Example Editor\n"


def script(path, text):
    path.parent.mkdir(parents=True, exist_ok=True); path.write_text(text); path.chmod(0o755)
    return path


class World:
    """A temporary Hark folder with the launcher in it, a HOME, and a folder of stand-in programs first on the PATH."""
    def __init__(self, name, folder="hark", launcher=None):
        self.root = SCRATCH / name
        self.hark, self.home, self.bin = self.root / folder, self.root / "home", self.root / "bin"
        self.home.mkdir(parents=True)
        script(self.hark / "hark", (HERE / "hark").read_text() if launcher is None else launcher)
        script(self.hark / ".venv/bin/python", PYTHON)
        script(self.bin / "say", SAY); script(self.bin / "open", "#!/bin/sh\n")
        (self.hark / "hark.py").write_text(""); (self.hark / "config.example.toml").write_text('hotkey = "fn"\n')
        self.state = self.home / "Library/Application Support/Hark"

    def belongs_to(self, lines):                     # the app this shell belongs to; "" for none
        (self.hark / "host.txt").write_text(lines) if lines else (self.hark / "host.txt").unlink(missing_ok=True)

    def run(self, *arguments, cwd=None, first=(), command=None, **environment):
        env = {"PATH": ":".join([*map(str, first), str(self.bin), "/usr/bin:/bin:/usr/sbin:/sbin"]), "HOME": str(self.home), "ZDOTDIR": str(self.home),
               "SHELL": "/bin/zsh", "LANG": "en_US.UTF-8", "TMPDIR": str(self.root), **environment}
        done = subprocess.run(command or [str(self.hark / "hark"), *arguments], cwd=str(cwd or self.hark), env=env, capture_output=True, text=True, timeout=30)
        return done.returncode, done.stdout, done.stderr

    def calls(self):                                 # how the stand-in Python was called since the last look
        path = self.hark / "calls.txt"
        lines = path.read_text().split("\n")[:-1] if path.exists() else []
        path.write_text("")
        return lines

    def pid(self, wait=0.0):                         # the stand-in Hark that is running, or None
        end = time.time() + wait
        while True:
            try:
                pid = int((self.state / "hark.pid").read_text()); os.kill(pid, 0)
                if str(self.hark) in subprocess.run(["/bin/ps", "-o", "command=", "-p", str(pid)], capture_output=True, text=True).stdout: return pid
            except (OSError, ValueError): pass
            if time.time() >= end: return None
            time.sleep(0.05)

    def record(self):
        return dict(line.split("=", 1) for line in (self.state / "hark.host").read_text().splitlines())


worlds = []
def world(*arguments, **options):
    worlds.append(World(*arguments, **options))
    return worlds[-1]


# --- the name by which the messages call the launcher ---------------------------------------------------------
w = world("names"); w.belongs_to(TERMINAL)
check("in Hark's own folder, with no hark on the PATH, a message says ./hark", w.run("status")[1] == "Hark is not running. Start it with: ./hark start\n", repr(w.run("status")))
check("in any other folder it gives the launcher's whole path", f"Start it with: {w.hark}/hark start\n" == w.run("status", cwd=w.root)[1].split(". ", 1)[1], repr(w.run("status", cwd=w.root)))
links, other = w.root / "links", w.root / "other"; links.mkdir(); (links / "hark").symlink_to(w.hark / "hark"); script(other / "hark", "#!/bin/sh\n")
check("where hark on the PATH leads to this launcher it says hark, in every folder",
      all("Start it with: hark start\n" in w.run("status", cwd=cwd, first=[links])[1] for cwd in (w.hark, w.root)), repr(w.run("status", cwd=w.root, first=[links])))
check("... and not where the first hark on the PATH is another program", f"Start it with: {w.hark}/hark start\n" in w.run("status", cwd=w.root, first=[other, links])[1])
spaced = world("spaced", folder="My Hark")
check("a path with a space in it is quoted, so that it can be pasted", f"Start it with: '{spaced.hark}/hark' start\n" in spaced.run("status", cwd=spaced.root)[1], repr(spaced.run("status", cwd=spaced.root)))
code, out, err = w.run("nonsense")
check("the usage text begins with that name, also for an unknown command", w.run("help")[1].startswith("usage: ./hark <command>\n\n  start ") and code == 2 and err.startswith("usage: ./hark <command>\n")
      and w.run("help", first=[links])[1].startswith("usage: hark <command>\n"), repr(err[:80]))
check("config, settings and autostart name it too", w.run("config")[1].endswith("Run './hark restart' after saving.\n")
      and w.run("settings") == (1, "", "Hark is not running: './hark start' first, then './hark settings'.\n")
      and w.run("autostart")[1] == "Autostart is off. Turn it on with: ./hark autostart on\n", repr((w.run("config"), w.run("settings"), w.run("autostart"))))
w.calls()

# --- start: Hark stays in the app that holds its permissions --------------------------------------------------
code, out, err = w.run("start"); first = w.pid()
check("a first start, from a shell that belongs to an app: Hark starts, and the message names that app in place of “this terminal app”",
      code == 0 and first and out == f"Hark is running (pid {first}). Hold the hotkey (fn unless you changed it) and speak.\n"
      "If macOS asks, allow the microphone and enable Accessibility for Example Terminal; './hark doctor' shows what is missing.\n" and w.calls() == ["host", "run"], repr((code, out, err)))
check("a second start says that Hark is running, and asks nothing", w.run("start") == (0, f"Hark is already running (pid {first}).\n", "") and w.calls() == [])
check("stop stops it; the record of its app stays", w.run("stop")[1] == "Hark stopped.\n" and w.pid() is None and w.record()["app"] == "com.example.terminal")
w.calls(); w.belongs_to(EDITOR)
code, out, err = w.run("start", cwd=w.root)
check("start typed in another app's shell: refused with status 1, nothing started; it says which app holds the permissions, what would happen here, and what to type where",
      code == 1 and out == "" and w.pid(0.3) is None and w.calls() == ["host"] and err == (
          "Hark last ran under Example Terminal, the app that holds its microphone and Accessibility permissions.\n"
          "Started from here it would run under Example Editor instead, which needs both permissions of its own.\n"
          f"Type \"{w.hark}/hark start\" in Example Terminal. Or double-click \"Start Hark.command\" in Finder: that starts Hark from Terminal, which then is the app that needs the permissions.\n"
          f"Nothing was stopped or started. To start it from here all the same: {w.hark}/hark start --here\n"), repr((code, out, err)))
code, out, err = w.run("start", "--here"); moved = w.pid()
check("start --here goes ahead without asking, and names the new app", code == 0 and moved and "enable Accessibility for Example Editor; " in out and w.calls() == ["run"]
      and w.record() == {"pid": str(moved), "app": "com.example.editor", "name": "Example Editor", "accessibility": "no", "microphone": "ask"}, repr((code, out, err, w.record())))

# --- restart: asked before the running Hark is stopped -------------------------------------------------------
w.belongs_to(TERMINAL)
code, out, err = w.run("restart")
check("restart typed in another app's shell: refused with status 1, and the running Hark is not stopped",
      code == 1 and out == "" and w.pid() == moved and w.calls() == ["host"] and err == (
          "Hark is running under Example Editor, the app that holds its microphone and Accessibility permissions.\n"
          "Started from here it would run under Example Terminal instead, which needs both permissions of its own.\n"
          f"Type \"{w.hark}/hark restart\" in Example Editor. Or stop Hark (\"./hark stop\" works from any shell) and double-click \"Start Hark.command\" in Finder: "
          "that starts Hark from Terminal, which then is the app that needs the permissions.\n"
          "Nothing was stopped or started. To restart it from here all the same: ./hark restart --here\n"), repr((code, out, err)))
w.belongs_to("")
code, out, err = w.run("restart")
check("restart from a shell that belongs to no app (an agent's): refused the same way", code == 1 and w.pid() == moved and w.calls() == ["host"] and err.split("\n")[1] ==
      "This shell belongs to no app (it is an AI coding agent's, or a background job's): started from here, Hark would have no app to hold them." and "Example Editor" in err, repr((code, out, err)))
w.belongs_to(EDITOR)
code, out, err = w.run("restart"); again = w.pid()
check("restart in Hark's own app works as before", code == 0 and again and again != moved and out.startswith("Hark stopped.\nHark is running (pid ") and err == "" and w.calls() == ["host", "run"], repr((code, out, err)))
w.belongs_to("")
code, out, err = w.run("restart", "--here"); here = w.pid()
check("restart --here goes ahead; a Hark that runs under no app is not called a terminal app", code == 0 and here and here != again and w.calls() == ["run"] and w.record()["app"] == ""
      and "enable Accessibility for the program that macOS names; " in out, repr((code, out, err)))
w.run("stop"); w.calls()
code, out, err = w.run("start")
check("after that, start from a shell that belongs to no app is refused: no app holds the permissions, and none would here",
      code == 1 and w.pid(0.3) is None and w.calls() == ["host"] and "Hark last ran" not in err and "no app to hold its microphone and Accessibility permissions." in err, repr((code, out, err)))
w.belongs_to(TERMINAL)
check("... and from a shell that belongs to an app it starts: Hark gets an app at last", w.run("start")[0] == 0 and w.pid() and w.record()["app"] == "com.example.terminal" and w.calls() == ["host", "run"])
w.run("stop")
w.belongs_to(TERMINAL.replace("com.example.terminal", "com.apple.Terminal")); w.run("start", "--here"); w.run("stop"); w.belongs_to(""); w.calls()
code, out, err = w.run("start")
check("where the app is Terminal, “Start Hark.command” is the same app, and the message does not warn of a move", code == 1 and
      f"Type \"{w.hark}/hark start\" in Example Terminal. Or double-click \"Start Hark.command\" in Finder: that starts Hark from Terminal.\n" in err, repr(err))

fresh = world("fresh")
code, out, err = fresh.run("start")
check("no record and no app (an agent sets Hark up and starts it from its own shell): refused, with the two ways that work",
      code == 1 and out == "" and fresh.pid(0.3) is None and fresh.calls() == ["host"] and err == (
          "This shell belongs to no app (it is an AI coding agent's, or a background job's): started from here, Hark would have no app to hold its microphone and Accessibility permissions.\n"
          f"Double-click \"Start Hark.command\" in Finder (that starts Hark from Terminal), or type \"{fresh.hark}/hark start\" in your own terminal app.\n"
          "Nothing was stopped or started. To start it from here all the same: ./hark start --here\n"), repr((code, out, err)))
shutil.copy(HERE / "Start Hark.command", fresh.hark / "Start Hark.command")
code, out, err = fresh.run(command=["/bin/zsh", str(fresh.hark / "Start Hark.command")], cwd=fresh.root)
check("“Start Hark.command” is the person's own choice of app: it starts Hark without asking, then runs the doctor",
      code == 0 and fresh.pid() and fresh.calls() == ["run", "doctor"] and out.startswith("Hark is running (pid ") and "the doctor's lines\n" in out, repr((code, out, err)))
check("... and of a Hark that runs under no app it does not say that it runs until Terminal quits", "itself quits" not in out, repr(out))
fresh.run("stop"); fresh.belongs_to(TERMINAL)
code, out, err = fresh.run(command=["/bin/zsh", str(fresh.hark / "Start Hark.command")], cwd=fresh.root)
check("its last line names the app Hark now runs under, from Hark's own record",
      code == 0 and out.endswith("\nHark keeps running after this window is closed, until Example Terminal itself quits. To stop it: ./hark stop\n"), repr((code, out, err)))
fresh.belongs_to(EDITOR)
code, out, err = fresh.run(command=["/bin/zsh", str(fresh.hark / "Start Hark.command")], cwd=fresh.root)
check("... also when Hark was running already, under another app than the one this file was opened in",
      code == 0 and out.startswith("Hark is already running (pid ") and out.endswith("until Example Terminal itself quits. To stop it: ./hark stop\n"), repr((code, out, err)))
fresh.run("stop"); fresh.calls()

# --- start --quiet, for shell start-up files: no question, no output -----------------------------------------
w.belongs_to(EDITOR); w.calls()
code, out, err = w.run("start", "--quiet"); quiet = w.pid(3)
check("start --quiet asks nothing and prints nothing, whatever app the record names", (code, out, err) == (0, "", "") and quiet and w.calls() == ["run"], repr((code, out, err)))
check("... nor when Hark is running already", w.run("start", "--quiet") == (0, "", "") and w.pid() == quiet and w.calls() == [])
w.run("stop"); w.calls()

# --- a Python that does not run, and a Hark from before the record -------------------------------------------
(w.hark / "host-fails").write_text("")
code, out, err = w.run("start")
check("a Python that cannot answer (stopped by an allowlist, say) does not turn into a refusal about apps: the start goes on and shows what happens",
      "belongs to no app" not in err and w.calls() == ["host", "run"], repr((code, out, err)))
w.run("stop"); (w.hark / "host-fails").unlink()
old = world("old"); old.belongs_to(TERMINAL); (old.hark / "keeps-no-record").write_text("")
code, out, err = old.run("start")
check("a Hark that keeps no record is still called “this terminal app”", code == 0 and old.pid() and "enable Accessibility for this terminal app; " in out, repr((code, out, err)))
old.belongs_to(""); pid = old.pid()
code, out, err = old.run("restart")
check("... and restarting it from a shell that belongs to no app is refused while it runs on", code == 1 and old.pid() == pid and
      f"Type \"{old.hark}/hark restart\" in the app Hark was started from. Or stop Hark (\"./hark stop\" works from any shell) and double-click" in err, repr(err))
old.run("stop")

# --- autostart ------------------------------------------------------------------------------------------------
a = world("autostart"); rc = a.home / ".zshrc"; a.state.mkdir(parents=True); a.belongs_to(TERMINAL)
first, last = "# >>> hark autostart >>>", "# <<< hark autostart <<<"
line = f'if [[ -o interactive && "${{__CFBundleIdentifier:-}}" == "com.example.terminal" && -x "{a.hark}/hark" ]]; then "{a.hark}/hark" start --quiet; fi'
def autostart(*arguments, app="com.example.terminal", **environment): return a.run("autostart", *arguments, __CFBundleIdentifier=app, **environment)
rc.write_text("export A=1\n")
code, out, err = autostart("on")
check("on writes the block, its middle line an “if” that also asks whether the launcher is still there",
      code == 0 and rc.read_text() == f"export A=1\n{first}\n{line}\n{last}\n" and out == "Hark now starts whenever a shell opens in this terminal app (com.example.terminal). Undo with: ./hark autostart off\n",
      repr((code, out, err, rc.read_text())))
a.calls()
def shell(app):                                      # a new interactive zsh in that app: its first status, and what it printed
    done = a.run(command=["/bin/zsh", "-d", "-i", "-c", 'print "first status $?"'], cwd=a.root, __CFBundleIdentifier=app)
    return done[1] + done[2]
check("a new shell in another app begins with status 0 and starts nothing", shell("com.example.editor") == "first status 0\n" and a.calls() == [], repr(shell("com.example.editor")))
check("a new shell in that app starts Hark, without a word", shell("com.example.terminal") == "first status 0\n" and a.pid(3) and a.calls() == ["run"], repr(a.calls()))
a.run("stop"); a.hark.rename(a.root / "moved")
check("once the folder is gone, the block is silent", shell("com.example.terminal") == "first status 0\n", repr(shell("com.example.terminal")))
(a.root / "moved").rename(a.hark)
check("off removes it", autostart("off")[0] == 0 and rc.read_text() == "export A=1\n")
mine = b"export A=1\n# caf\xe9 \xff\xfe: not UTF-8\nalias x=y\n"
rc.write_bytes(mine); autostart("on"); once = rc.read_bytes(); autostart("on"); twice = rc.read_bytes(); off = autostart("off")
check("on, on again and off leave a start-up file with bytes that are not UTF-8 exactly as it was (it used to be emptied)",
      once.startswith(mine) and once.count(first.encode()) == 1 and twice == once and off[0] == 0 and "Removed" in off[1] and rc.read_bytes() == mine, repr((off, rc.read_bytes()[:60])))
edited = f"export A=1\n{first}\n# my note\n[[ -o interactive ]] && \"/x/hark\" start --quiet\n{last}\n"
rc.write_text(edited); on = autostart("on"); off = autostart("off")
check("a block that was changed by hand is neither doubled by “on” nor reported as absent by “off”",
      on[0] == 1 and off[0] == 1 and "by hand" in on[2] and "by hand" in off[2] and "was not on" not in off[1] + off[2] and rc.read_text() == edited, repr((on, off)))
rc.write_text(f"export A=1\n{first}\nx\n{last}\n"); rc.chmod(0o444); off = autostart("off"); rc.chmod(0o644)
check("a start-up file that cannot be written is not reported as changed", off[0] == 1 and "Removed" not in off[1] and first in rc.read_text(), repr(off))
rc.write_text("export A=1\n"); a.calls()
before = f'export A=1\n{first}\n[[ -o interactive && "${{__CFBundleIdentifier:-}}" == "com.example.terminal" ]] && "{a.hark}/hark" start --quiet\n{last}\nalias x=y\n'
rc.write_text(before)
check("a block in the form that was written before is removed by off, and replaced by on", autostart("off")[0] == 0 and rc.read_text() == "export A=1\nalias x=y\n"
      and (rc.write_text(before), autostart("on"))[1][0] == 0 and rc.read_text() == f"export A=1\nalias x=y\n{first}\n{line}\n{last}\n", repr(rc.read_text()))
autostart("off"); kept = rc.read_text()
a.belongs_to(""); (a.state / "hark.host").unlink()       # as before Hark's first start: no record yet
code, out, err = autostart("on", app="com.example.desktop")
check("on in a shell that belongs to no app (an agent's, with the identifier of the app around it in its environment): refused, the file untouched",
      code == 1 and out == "" and rc.read_text() == kept and err == (
          "This shell belongs to no app (it is an AI coding agent's, or a background job's): a Hark started from here would have no app to hold its permissions.\n"
          "Type \"./hark autostart on\" in the terminal app that Hark is started from. Nothing was changed.\n".replace("./hark", f"{a.hark}/hark")), repr((code, out, err)))
(a.hark / "host-fails").write_text("")
check("... but where Hark's Python does not run, on is as it was: the block needs no Python", autostart("on")[0] == 0 and first in rc.read_text() and autostart("off")[0] == 0 and rc.read_text() == kept)
(a.hark / "host-fails").unlink(); a.belongs_to(TERMINAL)
(a.state / "hark.host").write_text("pid=1\n" + EDITOR + "accessibility=yes\nmicrophone=allowed\n")
code, out, err = autostart("on", cwd=a.root)
check("on in a shell of another app than the one Hark's record names: refused, the file untouched, and it says in which app to type it",
      code == 1 and out == "" and rc.read_text() == kept and err == (
          "Hark's permissions are with Example Editor (com.example.editor), and this shell belongs to another app (com.example.terminal): from here the block would start Hark in the wrong app, or never.\n"
          f"Type \"{a.hark}/hark autostart on\" in Example Editor. Nothing was changed.\n"), repr((code, out, err)))
check("... and in a shell of that app it is written", autostart("on", app="com.example.editor")[0] == 0 and '== "com.example.editor" && -x' in rc.read_text())
autostart("off", app="com.example.editor")
code, out, err = autostart("on", app="com.example.editor", SHELL="/opt/homebrew/bin/fish")
check("a login shell that is not zsh: the block is written, and the person is told that it is for zsh and what their own shell's start-up file needs",
      code == 0 and first in rc.read_text() and "Hark now starts" not in out and out == (
          f"The block is in {rc} and is written for zsh, but your login shell is fish, which does not read it.\n"
          f"Put a line that does the same into fish's own start-up file yourself: it has to run \"{a.hark}/hark\" start --quiet, and only in shells of this terminal app "
          "(where $__CFBundleIdentifier is com.example.editor). Undo with: ./hark autostart off\n"), repr((code, out, err)))

# --- selftest -------------------------------------------------------------------------------------------------
s = world("selftest")
code, out, err = s.run("selftest"); said = (s.bin / "say.txt").read_text().splitlines()
check("selftest speaks with a fixed English voice, and its output ends with “Transcribed: ” and the sentence, the timings before it",
      code == 0 and len(said) == 1 and said[0].startswith("-v Samantha -o ") and said[0].endswith("This is a quick test of local dictation on this Mac.")
      and out.splitlines()[-1] == "Transcribed: This is a quick test of local dictation on this Mac." and err == "[stand-in engine, 3.0 s of audio, 5 ms]\n", repr((code, out, err, said)))
(s.bin / "no-voice").write_text(""); (s.bin / "say.txt").unlink()
code, out, err = s.run("selftest"); said = (s.bin / "say.txt").read_text().splitlines()
check("... and with the system's voice on a Mac whose say does not know that voice", code == 0 and len(said) == 2 and said[1].startswith("-o ") and "not found" not in err
      and out.splitlines()[-1] == "Transcribed: This is a quick test of local dictation on this Mac.", repr((code, out, err, said)))

# --- the log is rotated with Apple's stat, whatever stat is first on the PATH --------------------------------
r = world("rotation"); r.belongs_to(TERMINAL)
log = r.home / "Library/Logs/Hark/hark.log"; log.parent.mkdir(parents=True); log.write_bytes(b"x" * 2_000_001)
gnu = script(r.root / "gnu/stat", "#!/bin/sh\necho \"stat: cannot read file system information for '%z': No such file or directory\" >&2\nexit 1\n").parent
code, out, err = r.run("start", first=[gnu])
check("with GNU's stat first on the PATH a start prints no error and still rotates a log of more than 2 MB",
      code == 0 and err == "" and log.with_name("hark.log.1").stat().st_size == 2_000_001 and log.stat().st_size < 1000, repr((code, out, err)))
r.run("stop")

# --- setup: a Mac that Hark cannot run on is told so before a Python is looked for ----------------------------
launcher, installer = (HERE / "hark").read_text(), (HERE / "install.py").read_text()
def setup(name, sysctl="echo 1", sw_vers="echo 15.2"):
    there = SCRATCH / name
    text = launcher.replace("/usr/sbin/sysctl", str(script(there / "bin/sysctl", f"#!/bin/sh\n{sysctl}\n"))).replace("/usr/bin/sw_vers", str(script(there / "bin/sw_vers", f"#!/bin/sh\n{sw_vers}\n")))
    made = world(name, launcher=text)
    reached = script(made.root / "python", '#!/bin/sh\necho "install.py was run: $*"\n')
    return made.run("setup", "--dry-run", HARK_PYTHON=str(reached))
check("the launcher asks the system by full path (the stand-ins of this test take those two places)", launcher.count("/usr/sbin/sysctl") == 1 and launcher.count("/usr/bin/sw_vers") == 1)
code, out, err = setup("intel", sysctl="exit 1")
check("an Intel Mac is told so in install.py's words, and install.py is not started", code == 1 and out == ""
      and err == "✗ This Mac has an Intel processor. Hark needs Apple Silicon (M1 or later); there is nothing to install here.\n" and f'"{err[2:-1]}"' in installer, repr((code, out, err)))
code, out, err = setup("ventura", sw_vers="echo 13.6.1")
check("a macOS older than 14 likewise", code == 1 and out == "" and err == "✗ macOS 13.6.1 is too old. Hark needs macOS 14 or later: update macOS, then run ./hark setup again.\n"
      and "f\"macOS {found['macos']}" + err.split("13.6.1", 1)[1][:-1] + '"' in installer, repr((code, out, err)))
fits = setup("fits")
check("a Mac that fits is handed to install.py as before, with the options", fits == (0, f"install.py was run: {SCRATCH}/fits/hark/install.py --dry-run\n", ""), repr(fits))
code, out, err = world("real").run("setup", "--dry-run", HARK_PYTHON=str(script(SCRATCH / "real/python", '#!/bin/sh\necho "install.py was run"\n')))
check("... and so is this Mac, by the real answers", (code, out, err) == (0, "install.py was run\n", "") or os.uname().machine != "arm64", repr((code, out, err)))

for each in worlds:                                  # no stand-in Hark outlives the tests
    pid = each.pid()
    if pid: os.kill(pid, signal.SIGTERM)
shutil.rmtree(SCRATCH, ignore_errors=True)
print("ALL PASS" if not failures else f"{len(failures)} FAILED: {failures}")
sys.exit(1 if failures else 0)
