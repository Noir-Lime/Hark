"""The logic of `hark setup` (install.py), against a temporary folder with stand-in files.

    python3 test_install.py          PASS / FAIL lines, then ALL PASS; a few seconds, standard library only

Nothing is downloaded from the network and nothing is installed: the "sites" are files in the temporary folder
(read with curl through file:// addresses, so resuming is the real thing) and a small git repository made there.
What is not covered here, because it needs the network and many gigabytes: pip, the two compilations and the
real downloads. `./hark setup --dry-run` checks that those sources answer. Where setup starts pip or a Python,
a small shell script stands in for it and writes down how it was asked.
"""
import hashlib, io, json, os, shutil, subprocess, sys, tempfile, types
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import install

SCRATCH = Path(tempfile.mkdtemp(prefix="hark-install-test-")).resolve()
failures = []
def check(name, ok, detail=""):
    print(("PASS  " if ok else "FAIL  ") + name + ("" if ok or not detail else f"   [{detail}]"))
    if not ok: failures.append(name)
def fails(action):
    try: action()
    except install.Fail as problem: return str(problem)
    return ""
quiet = install.say = lambda text="": None      # the progress lines are not what is tested
install.PIDFILE = SCRATCH / "hark.pid"  # never the file of a Hark that really runs on this Mac


# --- which tier ---------------------------------------------------------------------------------------------
check("memory picks the tier: 48 GB full, 16 to 36 GB light, 8 GB speech only",
      [install.default_tier(gb) for gb in (128, 64, 48, 36, 24, 16, 8)] == ["full", "full", "full", "light", "light", "light", "speech"])
home = SCRATCH / "tier"; (home / "models").mkdir(parents=True)
check("a flag wins over memory", install.choose_tier({"--light"}, 64, home, {})[0] == "light" and install.choose_tier({"--full"}, 8, home, {})[0] == "full"
      and install.choose_tier({"--speech", "--dry-run"}, 64, home, {})[0] == "speech")
check("two tiers at once are refused", "one of" in fails(lambda: install.choose_tier({"--light", "--full"}, 64, home, {})))
check("HARK_NO_CLEANUP=1 still means speech only", install.choose_tier(set(), 64, home, {"HARK_NO_CLEANUP": "1"})[0] == "speech")
(home / "models/.tier").write_text("light\n")
check("the tier chosen before is kept on the next run, and a flag changes it",
      install.choose_tier(set(), 64, home, {})[0] == "light" and install.choose_tier({"--full"}, 64, home, {})[0] == "full")
(home / "models/.tier").unlink(); (home / "models/qwen4-mtplx/pack").mkdir(parents=True)
check("an install that already holds Qwen 4 stays full", install.choose_tier(set(), 16, home, {})[0] == "full")

# --- what must hold before anything starts -------------------------------------------------------------------
good = {"arch": "arm64", "runs_as": "arm64", "macos": "15.2", "memory_gb": 48.0, "free_gb": 200.0, "python": (3, 14, 1), "tools": True}
check("a Mac that has everything: no error, no warning", install.preflight(good, "full", 40) == ([], []))
for change, tier, word in (({"arch": "x86_64", "runs_as": "x86_64"}, "light", "Apple Silicon"), ({"macos": "13.6"}, "light", "macOS 14"), ({"python": (3, 11, 9)}, "light", "python.org"),
                           ({"python": (3, 15, 0)}, "light", "python.org"), ({"tools": False}, "light", "xcode-select --install"),
                           ({"free_gb": 30.0}, "full", "./hark setup --light"), ({"free_gb": 5.0}, "light", "./hark setup --speech")):
    errors, _warnings = install.preflight({**good, **change}, tier, 40 if tier == "full" else 7)
    check(f"missing {change}: one error that says what to do ({word})", len(errors) == 1 and word in errors[0] and "./hark setup" in errors[0] or word == "Apple Silicon" and len(errors) == 1, repr(errors))
errors, _warnings = install.preflight({**good, "runs_as": "x86_64"}, "light", 7)
check("a Python that runs under Rosetta on Apple Silicon: the Mac is not called an Intel Mac, and the error says what to do",
      len(errors) == 1 and "Rosetta" in errors[0] and "python.org" in errors[0] and "./hark setup again" in errors[0] and "Intel processor" not in errors[0], repr(errors))
real_output, real_uname = install.output, os.uname
os.uname = lambda: types.SimpleNamespace(machine="x86_64")
install.output = lambda command: "1" if "hw.optional.arm64" in command else real_output(command)
found = install.machine(SCRATCH)
install.output = lambda command: "" if "hw.optional.arm64" in command else real_output(command)      # an Intel Mac does not know the question
check("the processor is asked of the machine, not of this Python: Apple Silicon under Rosetta is arm64, an Intel Mac is not",
      (found["arch"], found["runs_as"]) == ("arm64", "x86_64") and install.machine(SCRATCH)["arch"] == "x86_64", repr(found))
install.output, os.uname = real_output, real_uname
errors, warnings = install.preflight({**good, "memory_gb": 16.0}, "full", 40)
check("--full on 16 GB of memory is allowed but warned about, with the better command", not errors and len(warnings) == 1 and "--light" in warnings[0])

# --- the pins that ship with Hark ----------------------------------------------------------------------------
speech = install.speech_files(HERE)
check("the speech models' pins are read from whisper/build.sh", [(name, size) for name, _url, size, _digest in speech] ==
      [("ggml-parakeet-tdt-0.6b-v3-q8_0.bin", 668757119), ("ggml-large-v3-turbo.bin", 1624555275)]
      and all(url.startswith("https://huggingface.co/") and url.endswith(name) and len(digest) == 64 for name, url, _size, digest in speech), repr(speech))
sources = install.qwen_sources(HERE)
pack, drafter = install.hub_files(sources["pack"]), install.hub_files(sources["block_drafter"], "block_drafter/")
check("the Qwen 4 pins: a commit for MTPLX, a revision and a size and SHA-256 for every file, no Python file among them",
      len(sources["mtplx"]["commit"]) == 40 and len(pack) == 29 and len(drafter) == 5 and sum(size for _n, _u, size, _d in pack + drafter) == 36511486607
      and all(len(digest) == 64 and "/resolve/" + sources[key]["revision"] + "/" in url for key, files in (("pack", pack), ("block_drafter", drafter)) for _n, url, _s, digest in files)
      and not any(name.endswith(".py") for name, *_ in pack + drafter) and qwen_needs <= {name for name, *_ in pack + drafter}
      if (qwen_needs := {"config.json", "mtplx_runtime.json", "ngram-table.safetensors", "tokenizer-compat/tokenizer.json", "block_drafter/model.safetensors"}) else False)
small, built = install.small_model_files()
check("the small model's pins come from model_install.py", len(small) == 8 and sum(size for _n, _u, size, _d in small) > 4e9 and "model.safetensors" in built)
import re
check("every model file comes from a revision that is named by its 40 digits, none from a branch such as main",
      all(re.search(r"/resolve/[0-9a-f]{40}/", url) for _n, url, _s, _d in speech + pack + drafter + small), repr([url for _n, url, _s, _d in speech + pack + drafter + small if "/resolve/main/" in url]))
lines = [line for name in ("requirements.txt", "mtplx/requirements.txt") for line in (HERE / name).read_text().split("\n") if line and not line.startswith("#")]
check("every package is pinned, and none to a version with a local label (1.2.3+something), which the public index does not have",
      all(("==" in line or "~=" in line) and "+" not in line for line in lines), repr([line for line in lines if "+" in line or ("==" not in line and "~=" not in line)]))

# --- downloads: curl on file:// addresses --------------------------------------------------------------------
site, there = SCRATCH / "site", SCRATCH / "there"; site.mkdir(); there.mkdir()
def served(name, data):
    (site / name).parent.mkdir(parents=True, exist_ok=True); (site / name).write_bytes(data)
    return name, (site / name).as_uri(), len(data), hashlib.sha256(data).hexdigest()
big = served("big.bin", bytes(range(256)) * 4000)
check("a file is downloaded, checked and put in place; the second time it is left alone",
      install.fetch(*big, there) == "downloaded" and (there / "big.bin").read_bytes() == (site / "big.bin").read_bytes() and not (there / "big.bin.part").exists()
      and install.fetch(*big, there) == "there")
(there / "big.bin").unlink(); (there / "big.bin.part").write_bytes((site / "big.bin").read_bytes()[:300_000])
asked = []
def counting(url, part, size, name): asked.append(part.stat().st_size if part.exists() else 0); install.download(url, part, size, name)
check("a download that was cut off continues from where it stopped", install.fetch(*big, there, get=counting) == "downloaded" and asked == [300_000]
      and (there / "big.bin").read_bytes() == (site / "big.bin").read_bytes())
(there / "big.bin.part").write_bytes((site / "big.bin").read_bytes()); (there / "big.bin").unlink(); asked.clear()
check("a download that was complete but not yet checked is not fetched again", install.fetch(*big, there, get=counting) == "downloaded" and asked == [])
name, url, size, digest = big
problem = fails(lambda: install.fetch("wrong.bin", url, size, "0" * 64, there))
check("the wrong bytes are deleted and reported, with what to do", "checksum" in problem and "./hark setup" in problem and not list(there.glob("wrong.bin*")), problem)
problem = fails(lambda: install.fetch("short.bin", url, size + 5, digest, there))
check("an answer of the wrong length (a sign-in page) is deleted and reported", "expected" in problem and not list(there.glob("short.bin*")), problem)
problem = fails(lambda: install.fetch("gone.bin", (site / "gone.bin").as_uri(), 10, digest, there))
check("a source that is not there: one sentence, and run setup again", "./hark setup again" in problem, problem)
(there / "gone.bin.part").write_bytes(b"what arrived before")
problem = fails(lambda: install.fetch("gone.bin", (site / "gone.bin").as_uri(), 100, digest, there))
check("a download that curl could not finish is reported as stopped, with curl's exit code, and what had arrived is kept for the next run",
      "stopped (curl exit 37" in problem and "continues" in problem and (there / "gone.bin.part").read_bytes() == b"what arrived before", problem)
(there / "gone.bin.part").unlink()
(there / "big.bin").write_bytes(b"x" * size); install.SMALL = 1000
check("a big file of the right size is trusted on a normal run and caught by --verify",
      install.fetch(*big, there) == "there" and install.fetch(*big, there, verify=True) == "downloaded" and install.sha256(there / "big.bin") == digest)
install.SMALL = 50e6
little = served("little.json", b'{"a": 1}'); (there / "little.json").write_bytes(b'{"a": 2}')
check("a small file is always checked by content", install.fetch(*little, there) == "downloaded" and (there / "little.json").read_bytes() == b'{"a": 1}')
check("what is still to download counts whole files and the rest of partial ones",
      install.missing_bytes([big, little, ("new.bin", "", 1000, ""), ("half.bin", "", 1000, "")], there) == 1000 + 1000
      and ((there / "half.bin.part").write_bytes(b"x" * 400), install.missing_bytes([("half.bin", "", 1000, "")], there))[1] == 600)

# --- a whole run of the "full" plan on a stand-in home -------------------------------------------------------
home = SCRATCH / "home"; (home / "whisper").mkdir(parents=True); (home / "mtplx").mkdir()
parakeet, whisper = served("parakeet.bin", b"p" * 5000), served("whisper.bin", b"w" * 7000)
(home / "whisper/build.sh").write_text(
    'REPO_URL="https://example.invalid/whisper.cpp"\nPIN_TAG="v0"\nPIN_COMMIT="0123456789abcdef"\n'
    f'MODEL_NAME="whisper.bin"\nMODEL_URL="{site.as_uri()}/$MODEL_NAME"\nMODEL_SIZE={whisper[2]}\nMODEL_SHA256="{whisper[3]}"\n'
    f'PARAKEET_NAME="parakeet.bin"\nPARAKEET_URL="{site.as_uri()}/$PARAKEET_NAME"\nPARAKEET_SIZE={parakeet[2]}\nPARAKEET_SHA256="{parakeet[3]}"\n')
(home / "whisper/shim.cpp").write_text("")
(home / "requirements.txt").write_text("a==1\n"); (home / "mtplx/requirements.txt").write_text("b==2\n"); (home / "qwen4_guard.py").write_text("# the guard\n")
def repository(name, files):
    return {"repository": name, "revision": "r1", "not_fetched": ["code.py"],
            "files": {entry[0]: [entry[2], entry[3]] for entry in (served(f"{name}/resolve/r1/{file}", data) for file, data in files.items())} and
                     {file: [len(data), hashlib.sha256(data).hexdigest()] for file, data in files.items()}}
install.HUB = site.as_uri()
upstream = SCRATCH / "upstream"; upstream.mkdir()
def git(*arguments, at=upstream):
    return subprocess.run(["/usr/bin/git", "-c", "user.name=t", "-c", "user.email=t@example.invalid", "-c", "init.defaultBranch=main", "-C", str(at), *arguments],
                          capture_output=True, text=True, check=True).stdout.strip()
for name in ("mtplx/__init__.py", "native/VERSION", "docs/big.md", "README.md"):
    (upstream / name).parent.mkdir(exist_ok=True); (upstream / name).write_text(name)
git("init", "--quiet"); git("config", "uploadpack.allowFilter", "true"); git("add", "."); git("commit", "--quiet", "-m", "one"); git("tag", "-a", "v9", "-m", "v9")
pin = {"repository": upstream.as_uri(), "tag": "v9", "commit": git("rev-parse", "HEAD"), "folders": ["mtplx", "native"]}
(home / "mtplx/sources.json").write_text(json.dumps({
    "mtplx": pin,
    "pack": repository("pack", {"config.json": b"{}", "mtplx_runtime.json": b"{}", "model-1.safetensors": b"m" * 9000, "tokenizer-compat/tokenizer.json": b"[]"}),
    "block_drafter": repository("drafter", {"model.safetensors": b"d" * 3000})}))
steps = {step.title.split(" (")[0]: step for step in install.plan(home, "full")}
check("the full plan has its eight steps in order, none done on a fresh clone", list(steps) == [
    "Python environment", "Speech library", "Speech models", "MTPLX source", "MTPLX Python environment", "Offline guard for MTPLX", "MTPLX engine module",
    "Qwen 4 model pack and its draft model"] and not any(step.done() for step in steps.values()), repr(list(steps)))
check("light adds the small model instead, speech adds nothing", [len(install.plan(home, tier)) for tier in ("light", "speech")] == [4, 3]
      and install.plan(home, "light")[-1].target == home / "models/cleanup")
check("disk still needed counts every byte not yet there", abs(install.to_download(home, "full") * 1e9 - (5000 + 7000 + 2 * 550e6 + 9000 + 3000 + 6)) < 1, repr(install.to_download(home, "full")))

step = steps["Speech models"]
check("speech models: fetched into models/, then done", "2 downloaded" in step.run() and step.done() and (home / "models/whisper.bin").stat().st_size == 7000 and step.run() == "already there")

step, library = steps["Speech library"], home / "whisper/build/libhark-whisper.dylib"     # build.sh is the stand-in above: run by bash, it builds nothing
library.parent.mkdir(); library.write_bytes(b""); old = (home / "whisper/build.sh").stat().st_mtime - 100; os.utime(library, (old, old))
check("speech library: when build.sh has a newer date and finds nothing to build, the step is done after it ran (and not when there is no library)",
      not step.done() and step.run() == "built" and step.done() and (library.unlink(), step.run(), not step.done())[2])

step = steps["MTPLX source"]
check("MTPLX source: the pinned tag, only the folders Hark uses, then done",
      step.run() == "fetched v9" and step.done() and (home / "mtplx/src/mtplx/__init__.py").is_file() and (home / "mtplx/src/native/VERSION").is_file()
      and not (home / "mtplx/src/docs").exists() and step.run() == "already there")
moved = {**pin, "commit": "f" * 40}
check("... a checkout at another commit is refused, and so is a tag that moved", "remove that folder" in install.mtplx_source_state(home, moved)
      and (shutil.rmtree(home / "mtplx/src"), "refused" in fails(lambda: install.fetch_mtplx_source(home, moved)))[1] and not (home / "mtplx/src").exists()
      and not (home / "mtplx/src.tmp").exists())
(home / "mtplx/src/mtplx").mkdir(parents=True); (home / "mtplx/src/mtplx/__init__.py").write_text(""); (home / "mtplx/src/pyproject.toml").write_text('[project]\nversion = "9"\n')
check("... a source folder put there by hand counts when it is the pinned version", install.mtplx_source_state(home, pin) == ""
      and "is not MTPLX 9" in install.mtplx_source_state(home, {**pin, "tag": "v10"}).replace("MTPLX 10", "MTPLX 9"))

step = steps["Offline guard for MTPLX"]
check("guard: without the environment it says what to do", "mtplx/venv" in fails(step.run))
packages = home / "mtplx/venv/lib/python3.14/site-packages"; packages.mkdir(parents=True)
check("guard: hark.pth names the source folder and loads the guard, which is a copy of qwen4_guard.py; a changed guard is not 'done'",
      step.run() == "installed" and step.done() and (packages / "hark.pth").read_text() == f"{home / 'mtplx/src'}\nimport hark_guard\n"
      and (packages / "hark_guard.py").read_text() == "# the guard\n"
      and ((home / "qwen4_guard.py").write_text("# the guard, newer\n"), not step.done())[1] and step.run() and step.done())

step = steps["MTPLX engine module"]
(home / "mtplx/src/native/build/cpython-314-darwin").mkdir(parents=True)
check("engine: done only when the module is there", not step.done() and ((home / "mtplx/src/native/build/cpython-314-darwin/_engine.cpython-314-darwin.so").write_bytes(b""), step.done())[1])

step, final = steps["Qwen 4 model pack and its draft model"], home / "models/qwen4-mtplx/pack"
seen = []
def watching(url, part, size, name): seen.append(final.exists()); install.download(url, part, size, name)
stopping = iter([None, None, install.Fail("the download stopped")])
def cut_off(url, part, size, name):
    if next(stopping, None): raise install.Fail("the download stopped")
    install.download(url, part, size, name)
broken = {s.title: s for s in install.plan(home, "full", get=cut_off)}["Qwen 4 model pack and its draft model"]
check("pack: a run that is cut off leaves no models/qwen4-mtplx/pack, so Hark does not pick up half a model",
      "stopped" in fails(broken.run) and not final.exists() and (home / "models/qwen4-mtplx/pack.download/config.json").is_file() and not broken.done())
watched = {s.title: s for s in install.plan(home, "full", get=watching)}["Qwen 4 model pack and its draft model"]
result = watched.run()
check("pack: the next run fetches only what is missing, then the folder appears whole, with the draft model inside and a record of what it is",
      result.startswith("3 downloaded, 2 already there") and seen == [False] * 3 and watched.done() and not final.with_name("pack.download").exists()
      and (final / "block_drafter/model.safetensors").stat().st_size == 3000 and (final / "tokenizer-compat/tokenizer.json").is_file()
      and json.loads((final / "PACK.json").read_text())["revision"] == "r1" and json.loads((final / "block_drafter/PACK.json").read_text())["repository"] == "drafter"
      and not list(final.rglob("*.py")) and not list(final.rglob("*.part")), repr((result, seen)))
(final / "model-1.safetensors").unlink()
check("pack: a file that went missing later is fetched again, in place", not step.done() and step.run().startswith("1 downloaded") and step.done())
check("disk still needed is then only the two environments' room", abs(install.to_download(home, "full") * 1e9 - 550e6) < 1, repr(install.to_download(home, "full")))

# --- the Python environments: only the bookkeeping (pip itself is not run here) -------------------------------
venv = home / ".venv"; (venv / "bin").mkdir(parents=True)
(venv / "bin/python").write_text("#!/bin/sh\necho 1\n"); (venv / "bin/python").chmod(0o755)
check("environment: not done without the mark that these exact requirements were installed", not install.environment_ready(venv, home / "requirements.txt"))
(venv / ".hark-requirements").write_text(install.stamp(home / "requirements.txt") + "\n")
check("... done with it, and not done again once requirements.txt changes or the Python is gone",
      install.environment_ready(venv, home / "requirements.txt") and ((home / "requirements.txt").write_text("a==2\n"), not install.environment_ready(venv, home / "requirements.txt"))[1]
      and ((home / "requirements.txt").write_text("a==1\n"), (venv / "bin/python").unlink(), not install.environment_ready(venv, home / "requirements.txt"))[2])
base, python = SCRATCH / "base-python", venv / "bin/python"       # stand-ins for the Python that runs setup and for the environment's own
base.write_text('#!/bin/sh\n[ /dev/stdin -ef /dev/null ] && keyboard=none || keyboard=open\necho "$* keyboard=$keyboard" >> "$0.asked"\n'
                'if [ "$2" = venv ]; then rm -f "$4/bin/python.no-pip"; else echo "a (2)"; echo "Available versions: 2, 1"; fi\n')
python.write_text('#!/bin/sh\nif [ "$1" = "-c" ]; then echo 1; exit 0; fi\nif [ -e "$0.no-pip" ]; then exit 1; fi\nif [ "$3" = "--version" ]; then echo "pip 1"; exit 0; fi\n'
                  '[ /dev/stdin -ef /dev/null ] && keyboard=none || keyboard=open\necho "$* guard=$HARK_GUARD keyboard=$keyboard" >> "$0.asked"\n')
base.chmod(0o755); python.chmod(0o755); (venv / ".hark-requirements").unlink()
def asked(program):
    lines = Path(str(program) + ".asked").read_text().splitlines() if Path(str(program) + ".asked").exists() else []
    Path(str(program) + ".asked").unlink(missing_ok=True)
    return lines
real_executable, sys.executable = sys.executable, str(base)
result = install.make_environment(venv, home / "requirements.txt")
check("pip fills an environment without ever waiting for the keyboard, and with Hark's offline guard switched off for that one run",
      result == "installed" and install.environment_ready(venv, home / "requirements.txt") and asked(base) == []
      and asked(python) == [f"-m pip install --no-input --quiet --disable-pip-version-check --only-binary=:all: -r {home / 'requirements.txt'} guard=off keyboard=none"])
Path(str(python) + ".no-pip").write_text("")
result, made, filled = install.make_environment(venv, home / "requirements.txt"), asked(base), asked(python)
check("an environment that was cut off before pip was put into it is made again, then filled",
      result == "installed" and len(made) == 1 and made[0].startswith(f"-m venv --clear {venv} ") and len(filled) == 1 and " pip install " in filled[0], repr((made, filled)))
answer = install.pins_offered(home / "requirements.txt")
check("the dry run's question to pip cannot wait for the keyboard either",
      answer.startswith("all 1 pinned") and asked(base) == ["-m pip index versions a --no-input --disable-pip-version-check keyboard=none"], answer)
sys.executable = real_executable

# --- the run itself: skip what is done, do the rest, stop at the first step whose result is not there ---------
real_plan, real_machine, done, ran = install.plan, install.machine, {"a"}, []
def stand_in(title, works=True):
    return install.Step(title, "somewhere", home / title, done=lambda: title in done, run=lambda: (ran.append(title), works and done.add(title), "made")[2])
install.machine = lambda home: {"arch": "arm64", "runs_as": "arm64", "macos": "15.0", "memory_gb": 24.0, "free_gb": 100.0, "python": (3, 13, 0), "tools": True}
install.plan = lambda home, tier, verify=False: [stand_in("a"), stand_in("b"), stand_in("c")]
check("a run does only the steps that are not done and remembers the tier it picked (full: this stand-in home holds a Qwen 4 pack)",
      install.main([], home) == 0 and ran == ["b", "c"] and (home / "models/.tier").read_text() == "full\n" and install.main([], home) == 0 and ran == ["b", "c"])
done.clear(); ran.clear()
install.plan = lambda home, tier, verify=False: [stand_in("a"), stand_in("b", works=False), stand_in("c")]
check("a step whose result is not in place stops the run there, with exit code 1", install.main(["--speech"], home) == 1 and ran == ["a", "b"]
      and (home / "models/.tier").read_text() == "speech\n")
done.clear(); ran.clear()
check("a dry run runs no step and leaves the remembered tier alone", install.main(["--dry-run", "--full"], home) == 0 and ran == [] and (home / "models/.tier").read_text() == "speech\n")
install.machine = lambda home: {"arch": "arm64", "runs_as": "arm64", "macos": "15.0", "memory_gb": 24.0, "free_gb": 100.0, "python": (3, 13, 0), "tools": False}
check("without the Command Line Tools nothing is started", install.main([], home) == 1 and ran == [])

# --- the closing lines: a Hark from before that is still running has to be restarted, not started --------------
install.machine = lambda home: {"arch": "arm64", "runs_as": "arm64", "macos": "15.0", "memory_gb": 24.0, "free_gb": 100.0, "python": (3, 13, 0), "tools": True}
install.plan = lambda home, tier, verify=False: [stand_in("a")]
said = []; install.say = lambda text="": said.append(text)
def closing():
    said.clear()
    return "\n".join(said) if install.main(["--speech"], home) == 0 else "setup failed"
check("no Hark is running: the closing lines say to start it", install.running_hark() == 0 and "Hark is set up (speech)" in closing() and "./hark start " in closing())
(SCRATCH / "hark.py").write_text("import sys\nsys.stdin.read()\n")      # a stand-in that waits: to the launcher, a Hark is a live process whose command ends in "/hark.py run"
waiting = subprocess.Popen([real_executable, str(SCRATCH / "hark.py"), "run"], stdin=subprocess.PIPE)
install.PIDFILE.write_text(f"{waiting.pid}\n")
text = closing()
check("a Hark from before is still running: the closing lines name it and say to restart it in the app it was started from, and do not say ./hark start",
      install.running_hark() == waiting.pid and "Hark is set up (speech)" in text and f"pid {waiting.pid}" in text and "from before" in text
      and "./hark restart" in text and "the app it was started from" in text and "./hark start" not in text, text)
install.PIDFILE.write_text(f"{os.getpid()}\n")
check("... a process id that belongs to something else is no running Hark, nor is a file that holds no number",
      install.running_hark() == 0 and (install.PIDFILE.write_text("soon\n"), install.running_hark())[1] == 0)
install.PIDFILE.write_text(f"{waiting.pid}\n"); waiting.stdin.close(); waiting.wait()
check("... nor is a Hark that has ended and left its file behind", install.running_hark() == 0 and "./hark start " in closing())
install.PIDFILE.unlink(); install.say = quiet
install.plan, install.machine = real_plan, real_machine
(home / "models/.tier").unlink()

check("unknown options print the help and change nothing", install.main(["--everything"], home) == 2 and install.main(["--help"], home) == 0 and not (home / "models/.tier").exists())

# --- model_install.py: the small model's own download, as setup runs it for --light ----------------------------
import model_install
model_install.HUB = site.as_uri()
weights, folder = bytes(range(256)) * 4000, SCRATCH / "small"; folder.mkdir()
def pinned(name, data=weights):
    return ("Some/Model", "r2", {name: (len(data), hashlib.sha256(data).hexdigest())})
for name in ("weights.bin", "wrong.bin", "short.bin"):
    served(f"Some/Model/resolve/r2/{name}", weights)
said = []
model_install.fetch(pinned("weights.bin"), "weights.bin", folder, said.append)
check("small model: a file is downloaded, checked and put in place, and left alone the second time",
      (folder / "weights.bin").read_bytes() == weights and not (folder / "weights.bin.part").exists() and said == ["downloading weights.bin (1 MB)"]
      and (model_install.fetch(pinned("weights.bin"), "weights.bin", folder, said.append), len(said))[1] == 1, repr(said))
def stops(action):
    try: action()
    except SystemExit as problem: return str(problem)
    return ""
url = f"{site.as_uri()}/Some/Model/resolve/r2/"
for name, source, digest, word in (("wrong.bin", ("Some/Model", "r2", {"wrong.bin": (len(weights), "0" * 64)}), "0" * 64, "the checksum is wrong"),
                                   ("short.bin", pinned("short.bin", weights + b"more"), "", "bytes, expected"), ("gone.bin", pinned("gone.bin"), "", "stopped (curl exit 37")):
    size = source[2][name][0]
    problem = stops(lambda: model_install.fetch(source, name, folder, said.append))
    check(f"small model: {name} is reported in the sentence that setup has for it ({word}), and nothing of it stays",
          word in problem and problem == fails(lambda: install.fetch(name, url + name, size, digest, there)) and not list(folder.glob(name + "*")), problem)
real_stderr, sys.stderr = sys.stderr, io.StringIO()         # not a terminal, as when setup's output goes to a log file
said.clear(); code = model_install.download(url + "weights.bin", folder / "again.part", len(weights), "again.bin", said.append, every=0.001)
sys.stderr = real_stderr
check("small model: into a log file the download writes a line every so often (every half minute; here every millisecond)",
      code == 0 and (folder / "again.part").read_bytes() == weights and said and all(line.startswith("again.bin: ") and line.endswith("% of 1 MB") for line in said), repr(said[:3]))
shown = subprocess.run([real_executable, "-c", "import os, sys; sys.path.insert(0, sys.argv[1]); import model_install\n"
                        "model_install.install.__defaults__[-1]('a line'); os._exit(0)", str(HERE)], capture_output=True, text=True).stdout
check("small model: what it prints is written at once, also when the output is not a terminal", shown == "a line\n", repr(shown))

# --- model_install.py: the converted model is the tested one, also where a Mac rounds the computed values differently ---
import struct
def tensors_file(path, tensors):
    """A safetensors file made by hand: the length of the header, the header (name: type, shape, where), the bytes."""
    header, body = {"__metadata__": {"format": "mlx"}}, b""
    for name, (kind, shape, data) in tensors.items():
        header[name] = {"dtype": kind, "shape": shape, "data_offsets": [len(body), len(body) + len(data)]}
        body += data
    text = json.dumps(header).encode()
    path.write_bytes(struct.pack("<Q", len(text)) + text + body)
    return path
tested = {"a.weight": ("U32", [2, 2], b"w" * 16), "a.scales": ("BF16", [2, 1], b"ssss"), "a.biases": ("BF16", [2, 1], b"bbbb"), "model.norm.weight": ("BF16", [2], b"nnnn"),
          "model.embed_tokens.weight": ("U32", [1, 2], b"e" * 8), "model.embed_tokens.scales": ("BF16", [1, 1], b"ee"), "lm_head.weight": ("U32", [1, 2], b"h" * 8)}
def other(name, data=None, kind=None, shape=None, called=None):
    changed = {(called if key == name and called else key): value for key, value in tested.items()}
    was = changed[called or name]
    changed[called or name] = (kind or was[0], shape or was[1], was[2] if data is None else data)
    return changed
conv = SCRATCH / "converted"; conv.mkdir()
def digests(tensors):
    return model_install.parts(tensors_file(conv / "probe", tensors))
both = digests(tested)
check("small model, converted: the values a Mac computes itself (biases, embedding, output head) may differ and the two digests stay",
      len(both[0]) == len(both[1]) == 64 and all(digests(other(name, data)) == both for name, data in (("a.biases", b"BBBB"), ("model.embed_tokens.weight", b"E" * 8),
                                                                                                  ("model.embed_tokens.scales", b"EE"), ("lm_head.weight", b"H" * 8))))
check("small model, converted: one byte of a tensor that is taken over from the download changes the second digest, and only that one",
      all(digests(other(name, data))[0] == both[0] and digests(other(name, data))[1] != both[1] for name, data in (("a.weight", b"w" * 15 + b"W"), ("a.scales", b"sssS"), ("model.norm.weight", b"Nnnn"))))
check("small model, converted: another name, type or shape of any tensor changes the first digest",
      all(digests(changed)[0] != both[0] for changed in (other("a.biases", kind="F16"), other("lm_head.weight", shape=[2, 1]), other("a.scales", called="b.scales"),
                                                       {key: value for key, value in tested.items() if key != "a.biases"})))
(conv / "cut").write_bytes((conv / "probe").read_bytes()[:-3]); (conv / "text").write_text("not a model"); (conv / "empty").write_bytes(b"")
check("small model, converted: a file that is cut off, is no safetensors file or is missing has no digests at all",
      [model_install.parts(conv / name) for name in ("cut", "text", "empty", "missing")] == [("", "")] * 4 and model_install.parts(tensors_file(conv / "probe", tested)) == both)
real_parts = {name: getattr(model_install, name) for name in ("fetch", "convert", "BUILT", "LAYOUT", "TAKEN_OVER", "WEIGHTS", "TOKENIZER")}
model_install.fetch = lambda *arguments: None            # nothing to download: the stand-in for the conversion writes the files
model_install.WEIGHTS, model_install.TOKENIZER = ("Some/Weights", "r1", {}), ("Some/Tokenizer", "r1", {})
whole = tensors_file(conv / "tested", tested).read_bytes()
model_install.BUILT = {"model.safetensors": (len(whole), hashlib.sha256(whole).hexdigest()), "config.json": (2, hashlib.sha256(b"{}").hexdigest())}
model_install.LAYOUT, model_install.TAKEN_OVER = both
def installs(tensors, config=b"{}"):
    """What install() says and leaves when the conversion produces these tensors: (its complaint, is the model there, is anything left over, its lines)."""
    lines, dest = [], conv / "model"
    shutil.rmtree(dest, ignore_errors=True)
    model_install.convert = lambda source, fresh: (tensors_file(fresh / "model.safetensors", tensors), (fresh / "config.json").write_bytes(config))
    problem = stops(lambda: model_install.install(dest, say=lines.append))
    return problem, (dest / "model.safetensors").exists(), (conv / "model.new").exists(), " ".join(lines)
problem, there_now, left, lines = installs(tested)
check("small model, converted: the tested file, byte for byte, is installed and called identical", (problem, there_now, left) == ("", True, False) and "GB, identical to the tested build" in lines, lines)
problem, there_now, left, lines = installs(other("a.biases", b"BBBB"))
check("small model, converted: a file that differs only in what this Mac computes is installed, and the line says what is the same and what is not",
      (problem, there_now, left) == ("", True, False) and "rounded a little differently on this Mac" in lines and "GB, identical" not in lines, lines)
(conv / "model/config.json").write_bytes(b"{}")
check("small model, converted: on later runs such a model is in place, also when --verify reads every byte again",
      install.small_model_there(conv / "model", model_install.BUILT) and install.small_model_there(conv / "model", model_install.BUILT, verify=True))
tensors_file(conv / "model/model.safetensors", other("a.weight", b"w" * 15 + b"W"))
check("small model, converted: ... and one with another weight is not, nor is a folder without the model",
      not install.small_model_there(conv / "model", model_install.BUILT, verify=True) and not install.small_model_there(conv / "model", model_install.BUILT)
      and not install.small_model_there(conv / "nothing", model_install.BUILT))
for what, tensors, config in (("a weight that is taken over differs", other("a.weight", b"w" * 15 + b"W"), b"{}"), ("a tensor has another shape", other("lm_head.weight", shape=[2, 1]), b"{}"),
                              ("the config differs", tested, b"[]"), ("the config differs and a computed value too", other("a.biases", b"BBBB"), b"[]")):
    problem, there_now, left, lines = installs(tensors, config)
    check(f"small model, converted: {what}: refused, and nothing is installed or left over",
          "is not the file Hark was tested with" in problem and not there_now and not left and "converted in" not in lines, repr((problem, there_now, left, lines)))
for name, value in real_parts.items():
    setattr(model_install, name, value)
check("small model, converted: the two digests that setup holds are digests",
      all(len(value) == 64 and set(value) <= set("0123456789abcdef") for value in (model_install.LAYOUT, model_install.TAKEN_OVER)) and model_install.LAYOUT != model_install.TAKEN_OVER)

shutil.rmtree(SCRATCH, ignore_errors=True)
print("ALL PASS" if not failures else f"{len(failures)} FAILED: {failures}")
sys.exit(1 if failures else 0)
