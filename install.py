"""hark setup: takes a fresh clone to a working Hark. Run it through the launcher:

    ./hark setup                 picks what fits this Mac's memory, and says so
    ./hark setup --full          speech + Qwen 4 clean-up     (48 GB of memory; 40 GB of disk; 39 GB to download)
    ./hark setup --light         speech + the small clean-up  (16 GB of memory; 6 GB of disk, 10 GB while installing; 6.3 GB to download)
    ./hark setup --speech        speech only, tidied by rule  (8 GB of memory; 3 GB of disk; 2.3 GB to download)
    ./hark setup --dry-run       change nothing: list every step with its source, size and target, and check
                                 that each source answers
    ./hark setup --verify        also re-read every model file that is already there against its checksum

Safe to run again at any time: what is in place is skipped, a download that was cut off continues, and every
model file is checked against a pinned size and SHA-256. The choice of --full / --light / --speech is remembered
(models/.tier). Nothing here needs sudo or Homebrew, and nothing that is built is ever run as a program.

Only the standard library is used: this runs before any package is installed.
"""
import concurrent.futures
import hashlib
import json
import os
import re
import shutil
import subprocess
import sys
import time
from pathlib import Path

HOME = Path(os.environ.get("HARK_HOME") or Path(__file__).resolve().parent)
HUB = "https://huggingface.co"
TIERS = {
    "full": "speech + Qwen 4 clean-up (about 29 GB of memory in use)",
    "light": "speech + the small clean-up model (about 7.5 GB of memory in use)",
    "speech": "speech only, dictations tidied by rule, no voice commands (about 2.8 GB of memory in use)",
}
FULL_MEMORY, LIGHT_MEMORY = 48, 16      # GB of memory from which --full / --light is the default
GB = 1e9
SMALL = 50e6       # files below this are checked by content on every run; bigger ones by size, and by content with --verify
PIDFILE = Path.home() / "Library/Application Support/Hark/hark.pid"     # where the launcher keeps the running Hark's process id


class Fail(Exception):
    """A step could not be done; the text says what to do about it."""


def say(text=""):
    print(text, flush=True)


def size_text(size):
    return f"{size / GB:.1f} GB" if size >= GB else f"{size / 1e6:.0f} MB" if size >= 1e6 else f"{max(1, round(size / 1e3))} kB"


def sha256(path):
    digest = hashlib.sha256()
    with open(path, "rb") as file:
        while chunk := file.read(1 << 22):
            digest.update(chunk)
    return digest.hexdigest()


def run(command, problem, **options):
    """Runs a command with its output shown; a failure becomes one plain sentence."""
    if subprocess.run([str(part) for part in command], **options).returncode:
        raise Fail(problem)


def output(command):
    """A command's output, or "" when it fails or is not there."""
    try:
        done = subprocess.run([str(part) for part in command], capture_output=True, text=True, timeout=120)
    except (OSError, subprocess.TimeoutExpired):
        return ""
    return done.stdout.strip() if done.returncode == 0 else ""


# ---------------------------------------------------------------------------------------------------------
# The machine, the tier, and what must hold before anything is started
# ---------------------------------------------------------------------------------------------------------

def machine(home=HOME):
    folder = home
    while not folder.exists():
        folder = folder.parent
    tools = output(["/usr/bin/xcode-select", "-p"])
    return {
        "arch": "arm64" if output(["/usr/sbin/sysctl", "-n", "hw.optional.arm64"]) == "1" else os.uname().machine,   # the Mac's processor, asked of the machine
        "runs_as": os.uname().machine,          # this Python: x86_64 under Rosetta, on Apple Silicon too
        "macos": output(["/usr/bin/sw_vers", "-productVersion"]) or "0",
        "memory_gb": int(output(["/usr/sbin/sysctl", "-n", "hw.memsize"]) or 0) / 2**30,
        "free_gb": shutil.disk_usage(folder).free / GB,
        "python": sys.version_info[:3],
        "tools": bool(tools) and Path(tools).is_dir(),
    }


def running_hark():
    """The process id of a Hark that is running, found the way the launcher finds it (running_pid in ./hark), or 0."""
    try:
        pid = PIDFILE.read_text().strip()
    except (OSError, ValueError):
        return 0
    if not re.fullmatch("[0-9]+", pid):
        return 0
    return int(pid) if output(["/bin/ps", "-o", "command=", "-p", pid]).endswith("/hark.py run") else 0


def default_tier(memory_gb):
    return "full" if memory_gb >= FULL_MEMORY - 0.5 else "light" if memory_gb >= LIGHT_MEMORY - 0.5 else "speech"


def choose_tier(flags, memory_gb, home=HOME, environment=os.environ):
    """(tier, why). A flag wins, then what an earlier run chose, then what an earlier install holds, then memory."""
    asked = [name for name in TIERS if "--" + name in flags]
    if len(asked) > 1:
        raise Fail("give one of --full, --light, --speech")
    if asked:
        return asked[0], "as asked"
    if environment.get("HARK_NO_CLEANUP"):
        return "speech", "HARK_NO_CLEANUP is set"
    remembered = home / "models/.tier"
    if remembered.is_file() and remembered.read_text().strip() in TIERS:
        return remembered.read_text().strip(), "as chosen before; --full, --light or --speech changes it"
    if (home / "models/qwen4-mtplx/pack").is_dir():
        return "full", "Qwen 4 is already installed here"
    tier = default_tier(memory_gb)
    return tier, f"this Mac has {memory_gb:.0f} GB of memory; --full, --light or --speech overrides"


def preflight(found, tier, need_gb):
    """(errors, warnings): one plain line each, saying what to do."""
    errors, warnings = [], []
    if found["arch"] != "arm64":
        errors.append("This Mac has an Intel processor. Hark needs Apple Silicon (M1 or later); there is nothing to install here.")
    elif found["runs_as"] != "arm64":
        errors.append(f"This Mac has Apple Silicon, but this Python ({sys.executable}) is running as an Intel program, under Rosetta. Hark needs "
                      "a native one. If the terminal app is set to “Open using Rosetta” (Finder → Get Info on the app), switch that off; "
                      "otherwise this Python is an Intel build: install 3.14 from https://www.python.org/downloads/macos/. "
                      "Then run ./hark setup again.")
    if int(found["macos"].split(".")[0]) < 14:
        errors.append(f"macOS {found['macos']} is too old. Hark needs macOS 14 or later: update macOS, then run ./hark setup again.")
    if not (3, 12) <= found["python"][:2] <= (3, 14):
        errors.append("Python 3.12, 3.13 or 3.14 is needed (this is " + ".".join(map(str, found["python"])) + "). "
                      "Install 3.14 from https://www.python.org/downloads/macos/, then run ./hark setup again.")
    if not found["tools"]:
        errors.append("The Xcode Command Line Tools are missing. Run: xcode-select --install   — a window opens; "
                      "a person has to click Install and wait about ten minutes. Then run ./hark setup again.")
    if found["free_gb"] < need_gb + 2:
        smaller = {"full": " or choose a smaller install with ./hark setup --light", "light": " or choose ./hark setup --speech"}.get(tier, "")
        errors.append(f"Not enough free disk space: {need_gb + 2:.0f} GB are needed here, {found['free_gb']:.0f} GB are free. "
                      f"Free some space{smaller}, then run ./hark setup again.")
    wanted = {"full": FULL_MEMORY, "light": LIGHT_MEMORY, "speech": 8}[tier]
    if found["memory_gb"] < wanted - 0.5:
        warnings.append(f"This Mac has {found['memory_gb']:.0f} GB of memory; --{tier} is meant for {wanted} GB or more and will be slow or "
                        f"crowd out other apps. ./hark setup --{'light' if tier == 'full' else 'speech'} is the better fit.")
    return errors, warnings


# ---------------------------------------------------------------------------------------------------------
# Pins. The speech models and the small clean-up model keep theirs where they always were.
# ---------------------------------------------------------------------------------------------------------

def whisper_pins(home=HOME):
    """The pins written at the top of whisper/build.sh: {NAME: value}."""
    pins = {}
    for line in (home / "whisper/build.sh").read_text().splitlines():
        found = re.match(r'^([A-Z_0-9]+)="?([^"]*)"?$', line)
        if found:
            pins[found.group(1)] = re.sub(r"\$(\w+)", lambda name: pins.get(name.group(1), name.group(0)), found.group(2))
    return pins


def speech_files(home=HOME):
    pins = whisper_pins(home)
    return [(pins[key + "_NAME"], pins[key + "_URL"], int(pins[key + "_SIZE"]), pins[key + "_SHA256"]) for key in ("PARAKEET", "MODEL")]


def qwen_sources(home=HOME):
    return json.loads((home / "mtplx/sources.json").read_text())


def hub_files(source, prefix=""):
    """[(name, url, size, sha256)] for one pinned Hugging Face repository."""
    return [(prefix + name, f"{HUB}/{source['repository']}/resolve/{source['revision']}/{name}", size, digest)
            for name, (size, digest) in source["files"].items()]


def small_model_files():
    sys.path.insert(0, str(Path(__file__).resolve().parent))
    import model_install
    return [(name, f"{HUB}/{source[0]}/resolve/{source[1]}/{name}", size, digest)
            for source in (model_install.TOKENIZER, model_install.WEIGHTS) for name, (size, digest) in source[2].items()], model_install.BUILT


def small_model_there(folder, built, verify=False):
    """Is the converted small model in this folder? Its files as pinned; and for the weights also a file that differs from
    the pinned one only in the values that a Mac computes itself, which model_install.py accepts (see LAYOUT there)."""
    import model_install
    def there(name, size, digest):
        path = folder / name
        return in_place(path, size, digest, verify) or (name == "model.safetensors" and path.is_file() and path.stat().st_size == size
                                                        and model_install.parts(path) == (model_install.LAYOUT, model_install.TAKEN_OVER))
    return all(there(name, size, digest) for name, (size, digest) in built.items())


# ---------------------------------------------------------------------------------------------------------
# Downloads
# ---------------------------------------------------------------------------------------------------------

def in_place(path, size, digest, verify=False):
    """Is this the pinned file? Size always; the checksum when asked, and for small files, where it costs nothing."""
    if not path.is_file() or path.stat().st_size != size:
        return False
    return sha256(path) == digest if verify or size < SMALL else True


def download(url, part, size, name):
    """curl into `part`, continuing what is there. On a terminal curl draws its bar; otherwise a line every half minute."""
    # Without --retry: with it, the curl of macOS 27 ends with exit code 0 after a failure that it does not try again, and a
    # download that was cut off was then taken for an answer of the wrong length and deleted, instead of continued by the next run.
    command = ["/usr/bin/curl", "--fail", "--location", "--continue-at", "-", "--connect-timeout", "30", "--output", str(part), url]
    if sys.stderr.isatty():
        code = subprocess.run(command + ["--progress-bar"]).returncode
    else:
        process = subprocess.Popen(command + ["--silent", "--show-error"])
        while True:
            try:
                code = process.wait(timeout=30)
                break
            except subprocess.TimeoutExpired:
                have = part.stat().st_size if part.exists() else 0
                say(f"      {name}: {100 * have // size}% of {size_text(size)}")
    if code:
        raise Fail(f"the download of {name} stopped (curl exit {code}: no network, or the site is not reachable from here). "
                   "Run ./hark setup again: it continues where it stopped.")


def fetch(name, url, size, digest, folder, verify=False, get=download):
    """One pinned file into folder. Returns "there" or "downloaded"; anything but the pinned bytes is deleted and reported."""
    done, part = folder / name, folder / (name + ".part")
    if in_place(done, size, digest, verify):
        return "there"
    if done.exists():
        say(f"      {name}: not the pinned file, downloading it again")
        done.unlink()
    done.parent.mkdir(parents=True, exist_ok=True)
    if part.exists() and part.stat().st_size > size:
        part.unlink()
    if not part.exists() or part.stat().st_size < size:
        have = part.stat().st_size if part.exists() else 0
        if size >= SMALL:
            say(f"      {name}: downloading {size_text(size)}" + (f", continuing at {100 * have // size}%" if have else ""))
        get(url, part, size, name)
    got = part.stat().st_size if part.exists() else 0
    if got != size:
        part.unlink(missing_ok=True)
        raise Fail(f"{name}: got {got} bytes, expected {size} (a proxy or sign-in page answering instead of the file?). Run ./hark setup again.")
    if sha256(part) != digest:
        part.unlink()
        raise Fail(f"{name}: the checksum is wrong, so the download was deleted. Run ./hark setup again.")
    part.rename(done)
    return "downloaded"


def fetch_all(files, folder, verify=False, get=download):
    fresh = [name for name, url, size, digest in files if fetch(name, url, size, digest, folder, verify, get) == "downloaded"]
    return f"{len(fresh)} downloaded, {len(files) - len(fresh)} already there" if fresh else "already there"


def missing_bytes(files, folder):
    """How much of these files is still to download."""
    total = 0
    for name, _url, size, _digest in files:
        if not ((folder / name).is_file() and (folder / name).stat().st_size == size):
            part = folder / (name + ".part")
            total += size - min(size, part.stat().st_size if part.exists() else 0)
    return total


def answers(url, size):
    """Dry run: does the source answer, with a file of the pinned size? "" or what is wrong."""
    try:
        head = subprocess.run(["/usr/bin/curl", "--silent", "--head", "--location", "--max-time", "30", url], capture_output=True, text=True).stdout
    except OSError as problem:
        return str(problem)
    status = re.findall(r"^HTTP/\S+ (\d+)", head, re.MULTILINE)
    if not status:
        return "no answer"
    if status[-1] != "200":
        return f"HTTP {status[-1]}"
    lengths = re.findall(r"^content-length: (\d+)", head.split("HTTP/")[-1], re.MULTILINE | re.IGNORECASE)
    if lengths and int(lengths[-1]) != size:
        return f"{lengths[-1]} bytes offered, {size} pinned"
    return ""


def all_answer(files):
    with concurrent.futures.ThreadPoolExecutor(8) as pool:
        problems = list(pool.map(lambda entry: answers(entry[1], entry[2]), files))
    bad = [f"{entry[0]}: {problem}" for entry, problem in zip(files, problems) if problem]
    return "; ".join(bad) if bad else f"reachable, {len(files)} file{'s' if len(files) != 1 else ''} of the pinned size"


def tag_answers(repository, tag, commit):
    listed = output(["/usr/bin/git", "ls-remote", repository, f"refs/tags/{tag}", f"refs/tags/{tag}^{{}}"])
    if not listed:
        return "no answer from " + repository
    return f"reachable, {tag} is {commit[:10]}" if commit in listed else f"{tag} is no longer commit {commit[:10]}"


# ---------------------------------------------------------------------------------------------------------
# Python environments
# ---------------------------------------------------------------------------------------------------------

def stamp(requirements):
    return hashlib.sha256(requirements.read_bytes()).hexdigest()


def environment_ready(venv, requirements):
    mark = venv / ".hark-requirements"
    return mark.is_file() and mark.read_text().strip() == stamp(requirements) and bool(output([venv / "bin/python", "-c", "print(1)"]))


def make_environment(venv, requirements):
    python = venv / "bin/python"
    if not output([python, "-m", "pip", "--version"]):  # missing, its Python went away, or it was cut off before pip was put in
        run([sys.executable, "-m", "venv", "--clear", venv], f"could not create {venv} with {sys.executable}")
    # pip must never wait for the keyboard: a package proxy that wants a sign-in gets an error line, not a question.
    # HARK_GUARD=off: MTPLX's environment loads Hark's offline guard into every Python, and this is the one run that may fetch.
    run([python, "-m", "pip", "install", "--no-input", "--quiet", "--disable-pip-version-check", "--only-binary=:all:", "-r", requirements],
        "pip could not install the packages (its own message is above). pip needs to reach pypi.org or, where it is configured for a "
        "company package proxy, to be signed in to that (a 401 or 403 above means: sign in first). Then run ./hark setup again.",
        stdin=subprocess.DEVNULL, env={**os.environ, "HARK_GUARD": "off"})
    (venv / ".hark-requirements").write_text(stamp(requirements) + "\n")
    return "installed"


def pins_offered(requirements):
    """Dry run: does the package index that pip is configured for offer each pinned version for this Python?
    Only names and versions are looked at and reported; pip's own output, which can name the index, is not shown."""
    def wanted(line):
        name, operator, version = re.match(r"([A-Za-z0-9_.-]+)(==|~=)(\S+)", line).groups()
        asked = subprocess.run([sys.executable, "-m", "pip", "index", "versions", name, "--no-input", "--disable-pip-version-check"],
                               stdin=subprocess.DEVNULL, capture_output=True, text=True)
        offered = re.search(r"Available versions: (.*)", asked.stdout)
        if not offered:
            return "refused" if re.search(r"\b40[13]\b", asked.stderr) else "silent"
        versions = offered.group(1).split(", ")
        prefix = version.rsplit(".", 1)[0] + "."
        return "" if any(v == version if operator == "==" else v.startswith(prefix) for v in versions) else f"{name} {operator}{version}"
    lines = [line.strip() for line in requirements.read_text().splitlines() if line.strip() and not line.startswith("#")]
    with concurrent.futures.ThreadPoolExecutor(8) as pool:
        absent = [problem for problem in pool.map(wanted, lines) if problem]
    if "refused" in absent:
        return ("the package index that pip is configured for refused the sign-in (HTTP 401 or 403). This Mac's pip goes through a package proxy: "
                "sign in to it the way your company describes, then run this again. Do not change pip's configuration.")
    if "silent" in absent:
        return "pip got no answer from its package index (no network, or pypi.org is not reachable from here)"
    return ("NOT offered by pip's package index for this Python: " + ", ".join(absent)) if absent else \
        f"all {len(lines)} pinned versions are offered by the package index pip uses, for Python {sys.version_info[0]}.{sys.version_info[1]}"


# ---------------------------------------------------------------------------------------------------------
# Qwen 4: MTPLX's source, its environment, the guard, the engine module
# ---------------------------------------------------------------------------------------------------------

def mtplx_source_state(home, pin):
    """"" when mtplx/src is the pinned source, else why not ("missing" when there is nothing)."""
    source = home / "mtplx/src"
    if not (source / "mtplx/__init__.py").is_file():
        return "missing"
    if (source / ".git").exists():
        head = output(["/usr/bin/git", "-C", source, "rev-parse", "HEAD"])
        return "" if head == pin["commit"] else f"{source} is at commit {head[:10]}, not the pinned {pin['commit'][:10]}: remove that folder and run ./hark setup again"
    version = re.search(r'^version = "([^"]+)"', (source / "pyproject.toml").read_text(), re.MULTILINE) if (source / "pyproject.toml").is_file() else None
    wanted = pin["tag"].lstrip("v")
    return "" if version and version.group(1) == wanted else f"{source} is not MTPLX {wanted}: remove that folder and run ./hark setup again"


def fetch_mtplx_source(home, pin):
    """A shallow checkout of the pinned tag holding only the folders Hark uses; anything but the pinned commit is refused."""
    state = mtplx_source_state(home, pin)
    if not state:
        return "already there"
    if state != "missing":
        raise Fail(state)
    source = home / "mtplx/src"
    fresh = source.with_name("src.tmp")
    shutil.rmtree(fresh, ignore_errors=True)
    git = ["/usr/bin/git", "-c", "advice.detachedHead=false"]
    cloned = subprocess.run(git + ["clone", "--quiet", "--depth", "1", "--filter=blob:none", "--sparse", "--branch", pin["tag"], pin["repository"], str(fresh)],
                            stderr=subprocess.PIPE, text=True)      # on success git only remarks that the tag "is not a commit": not shown
    if cloned.returncode:
        say(cloned.stderr.strip())
        raise Fail(f"git could not fetch {pin['repository']} (no network, or github.com is not reachable from here). Run ./hark setup again.")
    run(git + ["-C", fresh, "sparse-checkout", "set", *pin["folders"]], "git could not check out MTPLX's folders. Run ./hark setup again.")
    head = output(["/usr/bin/git", "-C", fresh, "rev-parse", "HEAD"])
    if head != pin["commit"]:
        shutil.rmtree(fresh, ignore_errors=True)
        raise Fail(f"{pin['repository']} {pin['tag']} is commit {head[:10]}, not the pinned {pin['commit'][:10]}: refused. Report this at github.com/Noir-Lime/Hark.")
    if source.exists():
        shutil.rmtree(source)
    fresh.rename(source)
    return f"fetched {pin['tag']}"


def guard_files(home):
    """[(path, content)] of what makes every Python process of MTPLX's environment load Hark's offline guard."""
    found = sorted((home / "mtplx/venv/lib").glob("python*/site-packages"))
    if not found:
        return []
    return [(found[0] / "hark.pth", f"{home / 'mtplx/src'}\nimport hark_guard\n".encode()),
            (found[0] / "hark_guard.py", (home / "qwen4_guard.py").read_bytes())]


def guard_ready(home):
    files = guard_files(home)
    return bool(files) and all(path.is_file() and path.read_bytes() == content for path, content in files)


def install_guard(home):
    files = guard_files(home)
    if not files:
        raise Fail("MTPLX's Python environment has no site-packages folder. Remove mtplx/venv and run ./hark setup again.")
    for path, content in files:
        path.write_bytes(content)
    return "installed"


def build_speech_library(home, library):
    run(["/bin/bash", home / "whisper/build.sh", "lib"], "the speech library did not build (the compiler's message is above). "
        "If it names a licence, run: xcodebuild -license   — otherwise run ./hark setup again.")
    # build.sh decides by content: when only its date is new it rightly builds nothing and leaves the library's date as it was.
    # The library is then what this build.sh makes, and gets the date that this step's test of "done" looks at.
    if library.is_file():
        os.utime(library)
    return "built"


def engine_built(home):
    return any((home / "mtplx/src/native/build").glob("*/_engine*.so"))


# ---------------------------------------------------------------------------------------------------------
# The steps
# ---------------------------------------------------------------------------------------------------------

class Step:
    def __init__(self, title, source, target, size=0, done=lambda: False, run=None, check=None, note=""):
        self.title, self.source, self.target, self.size, self.done, self.run, self.check, self.note = title, source, target, size, done, run, check, note


def write_pack_record(folder, source):
    record = {"repository": source["repository"], "revision": source["revision"], "fetched": time.strftime("%Y-%m-%d %H:%M:%S"),
              "not_fetched": source["not_fetched"], "files": {name: {"size": size, "sha256": digest} for name, (size, digest) in source["files"].items()}}
    (folder / "PACK.json").write_text(json.dumps(record, indent=1) + "\n")


def plan(home, tier, verify=False, get=download):
    """The steps of this tier, in order."""
    models = home / "models"
    speech = speech_files(home)
    pins = whisper_pins(home)
    library = home / "whisper/build/libhark-whisper.dylib"
    steps = [
        Step("Python environment", f"pip: {home / 'requirements.txt'} (PyObjC, MLX; every version pinned, wheels only)", home / ".venv", 520e6,
             done=lambda: environment_ready(home / ".venv", home / "requirements.txt"),
             run=lambda: make_environment(home / ".venv", home / "requirements.txt"),
             check=lambda: pins_offered(home / "requirements.txt"), note="about 1 minute"),
        Step("Speech library", f"{pins['REPO_URL']} {pins['PIN_TAG']} (commit {pins['PIN_COMMIT'][:10]}), compiled with Apple's clang", library, 60e6,
             done=lambda: library.is_file() and library.stat().st_mtime >= max((home / "whisper" / name).stat().st_mtime for name in ("build.sh", "shim.cpp")),
             run=lambda: build_speech_library(home, library),
             check=lambda: tag_answers(pins["REPO_URL"], pins["PIN_TAG"], pins["PIN_COMMIT"]), note="about 1 minute"),
        Step("Speech models (Parakeet TDT v3, Whisper large-v3-turbo)", "; ".join(url for _name, url, _size, _digest in speech), models,
             sum(size for _name, _url, size, _digest in speech),
             done=lambda: all(in_place(models / name, size, digest, verify) for name, _url, size, digest in speech),
             run=lambda: fetch_all(speech, models, verify, get), check=lambda: all_answer(speech)),
    ]
    if tier == "light":
        files, built = small_model_files()
        steps.append(Step(
            "Small clean-up model (Nanbeige4.3-3B)", f"{HUB}/Nanbeige/Nanbeige4.3-3B-INT4 and {HUB}/Nanbeige/Nanbeige4.3-3B, pinned revisions; converted on this Mac",
            models / "cleanup", sum(size for _name, _url, size, _digest in files),
            done=lambda: small_model_there(models / "cleanup", built, verify),
            run=lambda: run([home / ".venv/bin/python", home / "model_install.py", models / "cleanup"],
                            "the small clean-up model was not installed (the reason is above). Run ./hark setup again; Hark also works without it.") or "installed",
            check=lambda: all_answer(files), note="converted to 3.2 GB, the download is then deleted"))
    if tier == "full":
        sources = qwen_sources(home)
        mtplx, pack, drafter = sources["mtplx"], sources["pack"], sources["block_drafter"]
        final = models / "qwen4-mtplx/pack"
        files = hub_files(pack) + hub_files(drafter, "block_drafter/")

        def folder():       # downloaded beside its final place, so that Hark never sees half a model
            return final if final.is_dir() else final.with_name("pack.download")

        def fetch_pack():
            stage = folder()
            result = fetch_all(files, stage, verify, get)
            write_pack_record(stage, pack)
            write_pack_record(stage / "block_drafter", drafter)
            if stage != final:
                stage.rename(final)
            return result

        steps += [
            Step("MTPLX source", f"{mtplx['repository']} {mtplx['tag']} (commit {mtplx['commit'][:10]}), folders {', '.join(mtplx['folders'])}",
                 home / "mtplx/src", 35e6, done=lambda: not mtplx_source_state(home, mtplx), run=lambda: fetch_mtplx_source(home, mtplx),
                 check=lambda: tag_answers(mtplx["repository"], mtplx["tag"], mtplx["commit"])),
            Step("MTPLX Python environment", f"pip: {home / 'mtplx/requirements.txt'} (every version pinned, wheels only)", home / "mtplx/venv", 480e6,
                 done=lambda: environment_ready(home / "mtplx/venv", home / "mtplx/requirements.txt"),
                 run=lambda: make_environment(home / "mtplx/venv", home / "mtplx/requirements.txt"),
                 check=lambda: pins_offered(home / "mtplx/requirements.txt"), note="about 1 minute"),
            Step("Offline guard for MTPLX", home / "qwen4_guard.py", home / "mtplx/venv/lib/python*/site-packages/hark_guard.py + hark.pth",
                 done=lambda: guard_ready(home), run=lambda: install_guard(home)),
            Step("MTPLX engine module", "mtplx/build_engine.sh: Apple's clang++ on mtplx/src/native", home / "mtplx/src/native/build", 2e6,
                 done=lambda: engine_built(home),
                 run=lambda: run(["/bin/bash", home / "mtplx/build_engine.sh"], "MTPLX's engine did not build (the reason is above, logs in mtplx/build/obj). "
                                 "Run ./hark setup again.") or ("built" if engine_built(home) else "not built"), note="about 10 seconds"),
            Step("Qwen 4 model pack and its draft model", f"{HUB}/{pack['repository']} at {pack['revision'][:10]} ({len(pack['files'])} files; "
                 f"{len(pack['not_fetched'])} Python files of the repository are left out) and {HUB}/{drafter['repository']} at {drafter['revision'][:10]} "
                 f"({len(drafter['files'])} files)", final, sum(size for _name, _url, size, _digest in files),
                 done=lambda: final.is_dir() and all(in_place(final / name, size, digest, verify) for name, _url, size, digest in files),
                 run=fetch_pack, check=lambda: all_answer(files), note="the long one: about 10 minutes at 60 MB/s, 1.5 hours at 7 MB/s"),
        ]
    return steps


def to_download(home, tier):
    """GB of disk this tier still needs here: downloads not made yet, plus room for the environments and the conversion."""
    models = home / "models"
    need = missing_bytes(speech_files(home), models)
    for venv in [home / ".venv"] + ([home / "mtplx/venv"] if tier == "full" else []):
        need += 0 if venv.is_dir() else 550e6
    if tier == "light" and not (models / "cleanup").is_dir():
        need += 7.3e9           # 4.0 GB downloaded and 3.2 GB converted side by side for a moment
    if tier == "full":
        sources = qwen_sources(home)
        final = models / "qwen4-mtplx/pack"
        need += missing_bytes(hub_files(sources["pack"]) + hub_files(sources["block_drafter"], "block_drafter/"),
                              final if final.is_dir() else final.with_name("pack.download"))
    return need / GB


def main(arguments, home=HOME):
    flags = set(arguments)
    unknown = flags - {"--" + name for name in TIERS} - {"--dry-run", "--verify"}
    if unknown or "-h" in flags or "--help" in flags:
        say(__doc__.strip())
        return 0 if not unknown - {"-h", "--help"} else 2
    dry = "--dry-run" in flags
    try:
        found = machine(home)
        tier, why = choose_tier(flags, found["memory_gb"], home)
        need = to_download(home, tier)
        say(f"Hark setup — {tier}: {TIERS[tier]}")
        say(f"  chosen because: {why}")
        say(f"  this Mac: {found['arch']}, macOS {found['macos']}, {found['memory_gb']:.0f} GB of memory, {found['free_gb']:.0f} GB of disk free, "
            f"Python {'.'.join(map(str, found['python']))}; still needed on disk: {need:.1f} GB")
        errors, warnings = preflight(found, tier, need)
        for bigger, folder in (("full", "models/qwen4-mtplx"), ("light", "models/cleanup")):   # Hark uses the best model it finds
            if list(TIERS).index(tier) > list(TIERS).index(bigger) and (home / folder).is_dir():
                warnings.append(f"{folder} is still here from a bigger install, and Hark keeps using it. For --{tier}, stop Hark and remove it: rm -rf {folder}")
        for line in warnings:
            say(f"! {line}")
        for line in errors:
            say(f"✗ {line}")
        if errors and not dry:
            return 1
        steps = plan(home, tier, verify="--verify" in flags)
        if dry:
            say("Dry run: nothing is changed. Each step, where it comes from, how big it is, where it goes:")
        else:
            (home / "models").mkdir(exist_ok=True)
            (home / "models/.tier").write_text(tier + "\n")
        failed = bool(errors)
        for number, step in enumerate(steps, 1):
            head = f"[{number}/{len(steps)}] {step.title}"
            if dry:
                state = "in place" if step.done() else "to do"
                say(f"{head}: {state}")
                say(f"      from: {step.source}")
                say(f"      to:   {step.target}" + (f"   ({size_text(step.size)}{', ' + step.note if step.note else ''})" if step.size else ""))
                if step.check:
                    answer = step.check()
                    bad = not answer.startswith(("reachable", "all "))
                    failed = failed or bad
                    say(f"      {'✗' if bad else '✓'} source: {answer}")
                continue
            if step.done():
                say(f"{head}: ok (already there)")
                continue
            say(f"{head}: working" + (f" — {size_text(step.size)}" if step.size else "") + (f", {step.note}" if step.note else ""))
            started = time.monotonic()
            result = step.run()
            if not step.done():
                raise Fail(f"{step.title}: the step ran but its result is not in place ({step.target}).")
            say(f"{head}: ok ({result}, {time.monotonic() - started:.0f} s)")
    except Fail as problem:
        say(f"✗ {problem}")
        return 1
    except KeyboardInterrupt:
        say("\nStopped. Run ./hark setup again: it continues where it stopped.")
        return 130
    if dry:
        say("Dry run finished: " + ("something above needs attention (✗)." if failed else "every source answers. Run ./hark setup to install."))
        return 1 if failed else 0
    pid = running_hark()
    if pid:     # "./hark start" would answer "already running" and leave the old code in memory
        say(f"Hark is set up ({tier}). The Hark that is running (pid {pid}) is still the version from before: restart it to use this one.")
        say("  Do that in the app it was started from, because macOS ties Hark's permissions to that app:   ./hark restart     then     ./hark doctor")
        say("  If this is not that app, do not restart it from here: a person has to run that in the app Hark was started from.")
    else:
        say(f"Hark is set up ({tier}). Next:")
        say("  ./hark doctor     its second line names the app that would hold Hark's permissions: a terminal app that stays open is the right one")
        say("  ./hark start      typed in that terminal app; or double-click “Start Hark.command” in Finder, which starts Hark from Terminal")
    say("  A person has to do two things once, in System Settings:")
    say("    1. Privacy & Security → Accessibility: switch on the terminal app Hark was started from (and allow the Microphone prompt).")
    say("    2. Keyboard → “Press 🌐 key to” → Do Nothing.")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
