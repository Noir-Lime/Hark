"""The logic of `hark setup` (install.py), against a temporary folder with stand-in files.

    python3 test_install.py          PASS / FAIL lines, then ALL PASS; a few seconds, standard library only

Nothing is downloaded from the network and nothing is installed: the "sites" are files in the temporary folder
(read with curl through file:// addresses, so resuming is the real thing) and a small git repository made there.
What is not covered here, because it needs the network and many gigabytes: pip, the two compilations and the
real downloads. `./hark setup --dry-run` checks that those sources answer.
"""
import hashlib, json, shutil, subprocess, sys, tempfile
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
install.say = lambda text="": None      # the progress lines are not what is tested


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
good = {"arch": "arm64", "macos": "15.2", "memory_gb": 48.0, "free_gb": 200.0, "python": (3, 14, 1), "tools": True}
check("a Mac that has everything: no error, no warning", install.preflight(good, "full", 40) == ([], []))
for change, tier, word in (({"arch": "x86_64"}, "light", "Apple Silicon"), ({"macos": "13.6"}, "light", "macOS 14"), ({"python": (3, 11, 9)}, "light", "python.org"),
                           ({"python": (3, 15, 0)}, "light", "python.org"), ({"tools": False}, "light", "xcode-select --install"),
                           ({"free_gb": 30.0}, "full", "./hark setup --light"), ({"free_gb": 5.0}, "light", "./hark setup --speech")):
    errors, _warnings = install.preflight({**good, **change}, tier, 40 if tier == "full" else 7)
    check(f"missing {change}: one error that says what to do ({word})", len(errors) == 1 and word in errors[0] and "./hark setup" in errors[0] or word == "Apple Silicon" and len(errors) == 1, repr(errors))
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
lines = [line for name in ("requirements.txt", "mtplx/requirements.txt") for line in (HERE / name).read_text().split("\n") if line and not line.startswith("#")]
check("every package is pinned, and none to a version that only one company's package proxy has",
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

# --- the run itself: skip what is done, do the rest, stop at the first step whose result is not there ---------
real_plan, real_machine, done, ran = install.plan, install.machine, {"a"}, []
def stand_in(title, works=True):
    return install.Step(title, "somewhere", home / title, done=lambda: title in done, run=lambda: (ran.append(title), works and done.add(title), "made")[2])
install.machine = lambda home: {"arch": "arm64", "macos": "15.0", "memory_gb": 24.0, "free_gb": 100.0, "python": (3, 13, 0), "tools": True}
install.plan = lambda home, tier, verify=False: [stand_in("a"), stand_in("b"), stand_in("c")]
check("a run does only the steps that are not done and remembers the tier it picked (full: this stand-in home holds a Qwen 4 pack)",
      install.main([], home) == 0 and ran == ["b", "c"] and (home / "models/.tier").read_text() == "full\n" and install.main([], home) == 0 and ran == ["b", "c"])
done.clear(); ran.clear()
install.plan = lambda home, tier, verify=False: [stand_in("a"), stand_in("b", works=False), stand_in("c")]
check("a step whose result is not in place stops the run there, with exit code 1", install.main(["--speech"], home) == 1 and ran == ["a", "b"]
      and (home / "models/.tier").read_text() == "speech\n")
done.clear(); ran.clear()
check("a dry run runs no step and leaves the remembered tier alone", install.main(["--dry-run", "--full"], home) == 0 and ran == [] and (home / "models/.tier").read_text() == "speech\n")
install.machine = lambda home: {"arch": "arm64", "macos": "15.0", "memory_gb": 24.0, "free_gb": 100.0, "python": (3, 13, 0), "tools": False}
check("without the Command Line Tools nothing is started", install.main([], home) == 1 and ran == [])
install.plan, install.machine = real_plan, real_machine
(home / "models/.tier").unlink()

check("unknown options print the help and change nothing", install.main(["--everything"], home) == 2 and install.main(["--help"], home) == 0 and not (home / "models/.tier").exists())

shutil.rmtree(SCRATCH, ignore_errors=True)
print("ALL PASS" if not failures else f"{len(failures)} FAILED: {failures}")
sys.exit(1 if failures else 0)
