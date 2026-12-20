# Setting up Hark — for an AI coding agent

This page applies when you were told "set up Hark": then do exactly this, in order. Hark is local push-to-talk
dictation for macOS: hold `fn`, speak, release, and the text is typed at the cursor. Everything runs on this
Mac. It needs an Apple Silicon Mac with macOS 14 or later; on another Mac `./hark setup` says so and stops.

**Before anything else, if this Mac is managed by a company** (it has binary allowlisting such as Santa, or
other endpoint software): Hark has no program of its own. It runs as scripts in Python (python.org's if it is
installed, otherwise a `python3` from the PATH). Loaded into that Python are one library that is compiled here
with Apple's compiler (the speech library; with `--full` a second one, MTPLX's engine) and the ready-made
native libraries inside the Python packages that pip installs (MLX, NumPy, PyObjC, tokenizers and others),
which are not signed by a known developer. Tell the person all of this and ask them to check with their IT
that it is acceptable **before** you install. Hark does not disable or get around anything, but whether this
way of running is allowed is their company's decision, not yours.

## Rules

- No `sudo`. No Homebrew, no cmake, no Node. If a step seems to need one of them, stop and re-read this page.
- Do not edit pip's or git's configuration, and do not print it.
- Run every command from the folder that holds this file.
- `./hark setup` can be run again at any time: it skips what is done and continues downloads.
- Do not start Hark twice, and do not copy an installed Hark folder from another Mac: run setup instead.
- After moving or renaming the Hark folder, run `./hark setup` again.

## 1. Get it

Skip this step if you are reading this file inside a clone: install there, in the folder that holds this file.

    git clone https://github.com/Noir-Lime/Hark.git ~/hark
    cd ~/hark

## 2. Check what will happen (10 seconds, changes nothing)

    ./hark setup --dry-run

It prints which size of install fits this Mac's memory, every step with its source and size, and whether
each source answers. A `✗` line says what is wrong and what to do. If one says that the package index
`refused the sign-in`, the person has to sign in to their company's package proxy first, the way their
company describes: do not work around it, and run the dry run again afterwards. The three sizes:

| Option | For | Download | Disk | Free disk a first setup asks for | What you get |
| --- | --- | --- | --- | --- | --- |
| `--full` | 48 GB of memory or more | 39 GB | 40 GB | 42 GB | Qwen 4 clean-up: best quality, 0.3 to 2 s per dictation (measured on an M5 Pro); 29 GB of memory in use |
| `--light` | 16 GB or more | 6.3 GB | 6 GB (10 GB while installing) | 12 GB | small clean-up model; 7.5 GB of memory in use |
| `--speech` | 8 GB or more | 2.3 GB | 3 GB | 5 GB | speech to text, tidied by rules; no voice commands; 2.8 GB in use |

With no option, setup picks by memory and says so. Tell the person which one it picked and how big it is;
if they want a smaller one, add the option. When it picked `--full`, ask the person and wait for the answer
before step 3: 39 GB to download, and 29 GB of memory in use whenever Hark runs. The choice is remembered
for later runs.

## 3. Install

    ./hark setup

Time: about 3 minutes plus the download (`--speech` 2.3 GB, `--light` 6.3 GB, `--full` 39 GB — at 30 MB/s
that is 1.5, 4 and 22 minutes). If your command tool has a time limit, run it in the background and look at
the log; it writes a line at least every 30 seconds while downloading:

    nohup ./hark setup > setup.log 2>&1 &
    grep '^Hark is set up' setup.log; tail -n 1 setup.log

Done when the output holds a line that begins `Hark is set up (` (`grep` prints it). If the last line begins
with `✗`, do what it says and run `./hark setup` again. Steps, as they are numbered in the output:

1. Python environment (`.venv`, 0.5 GB, 1 minute)
2. Speech library (compiled from whisper.cpp, 1 minute)
3. Speech models (2.3 GB)
4. `--light`: small clean-up model (4.0 GB download, converted to 3.2 GB)
4. to 8. `--full`: MTPLX source, its Python environment (0.5 GB), its guard, its engine (10 seconds to compile),
   the Qwen 4 model (36.5 GB)

## 4. Check, then start it in the right app

    ./hark doctor

`doctor` starts nothing and makes macOS ask for nothing. It prints one line per thing Hark needs: `✓` is fine,
`✗` is not, and the `→` line under a `✗` is the exact command or setting that fixes it. macOS gives Hark's
permissions to the app that Hark is started from, and asks the person for them the moment Hark starts. So
read doctor's second line before you start anything:

- The line reads `Permissions belong to the app this was started from:` and names a terminal app (Terminal,
  iTerm2, Ghostty, …) that the person keeps open and types in themselves, and you are a command-line tool
  inside that terminal: say the text of step 5 to the person, then run `./hark start`.
- In every other case (the line names a desktop app or an editor that you run in, or it reads `✗ Permissions:
  this shell belongs to no app`): do not start Hark. Ask the person to double-click **Start Hark.command** in
  the Hark folder (say where it is), which starts Hark from Terminal, and then to do what step 5 says.

`./hark start` and `./hark restart` refuse in a shell that belongs to no app, or to another app than the one
that holds Hark's permissions: they print why, where to type the command instead and `Nothing was stopped or
started.`, and change nothing. `--here` overrides that: do not use it unless the person asks for exactly that.

    ./hark selftest

speaks a sentence into a file, with an English voice where this Mac has it, and transcribes it. Its last line
must be `Transcribed: This is a quick test of local dictation on this Mac.` This needs no permission and no
microphone, so it tells you whether the install itself works. With `--full` the first run can take a minute
or two, while the model loads.

## 5. Two things only the person can do — tell them exactly this

For APP put the app of step 4 (Terminal, with **Start Hark.command**), for FOLDER this folder's full path.

> 1. Open **System Settings → Privacy & Security → Accessibility** and switch on **APP**. If macOS asks
>    whether APP may use the **microphone**, click Allow. Both permissions are given to APP, not to Hark:
>    anything else that is run from APP can then use the microphone and watch or send keystrokes too. If
>    that is too broad for you, let Hark run under Terminal (double-click **Start Hark.command**) and use
>    Terminal for nothing else.
> 2. Open **System Settings → Keyboard**, find **"Press 🌐 key to"** and choose **Do Nothing**. Otherwise
>    releasing fn also opens the emoji picker.
>
> Then click into any text field, hold **fn**, say a sentence, and let go. An external keyboard without
> Apple's fn key needs another key (right Option, Command, Control or Shift), and another dictation app
> that uses the same key has to be quit. If you do not dictate in English, tell me your language. Hark
> runs until APP quits or the Mac restarts: to start it again, type `FOLDER/hark start` in APP (where APP
> is Terminal, a double-click on **Start Hark.command** does the same); to have it start by itself whenever
> a shell opens in APP, type `FOLDER/hark autostart on` in APP yourself.

If they choose Terminal while Hark runs under another app: `./hark stop`, then they double-click the file.
Another key or language is set in `~/.config/hark/config.toml` (`./hark config` makes it from the example and
opens it): `hotkey = "rightOption"` (or `rightCommand`, `rightControl`, `rightShift`), `language = "de"` (or
another code, or `"auto"`), without a `#` in front; then Hark is restarted as "Everyday commands" says.

Hark notices the permission by itself; no restart is needed. Run `./hark doctor` again, in any shell: it must
end with `All good.` You cannot grant these permissions for them, and you should not try.

## Everyday commands

    ./hark start          ./hark stop          ./hark restart        ./hark status
    ./hark autostart on   start Hark whenever a shell opens in this terminal app   (off: ./hark autostart off)
    ./hark settings       the settings page: dictionary, replacements, history
    ./hark log            follow the log

`start`, `restart` and `autostart on` belong in the app that holds Hark's permissions (while Hark runs, the
second line of `./hark doctor` names it): run them yourself only where the first case of step 4 holds.
Otherwise the person types them there, with the full path (`FOLDER/hark restart`); or, where that app is
Terminal, you run `./hark stop` and they double-click **Start Hark.command**.

To update: `git pull`, `./hark setup`, then restart Hark in its app. With `--full`, in place of the restart:
`./hark stop`, wait 35 seconds, then `./hark start` in its app, so that the model server starts anew as well.

With `--full`, the model server needs about a minute and a half after the first `./hark start` following a
reboot; until then dictations are tidied by rule. `./hark doctor` says whether it is up.

## When something fails

| What you see | What to do |
| --- | --- |
| `No Python 3.12, 3.13 or 3.14 found` | The person installs Python 3.14 from https://www.python.org/downloads/macos/ (it asks for the Mac's password; on a managed Mac, from the company's software catalogue). Then `./hark setup`. |
| `The Xcode Command Line Tools are missing` | Run `xcode-select --install`. A window opens: the person clicks Install and waits about ten minutes. Then `./hark setup`. |
| `Not enough free disk space` | Free space, or a smaller size: `./hark setup --light` or `./hark setup --speech`. |
| pip prints `401`, `403`, or cannot find a package | This Mac's pip goes through a company package proxy and is not signed in. Ask the person to sign in the way their company describes. Do not change the pip configuration. Then `./hark setup`. |
| `the download of NAME stopped`, or `got N bytes, expected M` | Network, or a proxy answered with a sign-in page. `./hark setup` again: a download that stopped continues. If huggingface.co or github.com is blocked on this network, say so to the person: there is no other source. |
| `the checksum is wrong` | The file was deleted. `./hark setup` again. If it repeats, stop and report it. |
| The speech library or the engine does not build | Read the compiler's message above the `✗`. If it mentions a licence: the person runs `sudo xcodebuild -license` themselves. Otherwise `./hark setup` again; then report the message. |
| `./hark start` or `./hark restart` prints `Nothing was stopped or started.` | The launcher refused, because your shell is not in the app that holds Hark's permissions (step 4). Do not add `--here`. Tell the person what it printed: they type the command in the app it names, or double-click **Start Hark.command**. |
| `./hark start` prints `Hark did not come up` or the process is `Killed` | The log lines it prints say why. `Killed: 9` on a managed Mac means the allowlisting software stopped Python or a library: stop, and tell the person to ask their IT (see the top of this page). |
| Nothing happens on fn | `./hark status`. Not running: its app has quit or the Mac restarted, so it is started again as in step 4. Running: `./hark doctor`: Accessibility for the app it names. |
| Nothing happens on fn, and `doctor` ends with `All good.` | An external keyboard without Apple's fn key does not send fn to macOS: set another `hotkey` (step 5). Or another dictation app uses the same key: the person quits it. |
| Emoji picker opens on release | "Press 🌐 key to" → Do Nothing (step 5). |
| `doctor`: clean-up model `✗` | Run the command on its `→` line (`./hark setup --full` or `--light`). |
| The Mac is short of memory after `--full` | `./hark stop`, `./hark setup --light`, `rm -rf models/qwen4-mtplx` (needed: Hark uses Qwen 4 for as long as that folder exists), then Hark is started again in its app (step 4). |

## What setup downloads, and from where

Python packages from the package index pip is configured for (pypi.org unless this Mac says otherwise), every
version pinned in `requirements.txt` and `mtplx/requirements.txt` (one package, fsspec, to its release series
with `~=2026.9.0`, not to one version); whisper.cpp v1.9.6 and, for `--full`, MTPLX v3.1.0 from github.com at
pinned commits; the model files from huggingface.co at pinned revisions, each checked against a pinned size
and SHA-256 (`whisper/build.sh`, `model_install.py`, `mtplx/sources.json`). Nothing else, and after setup
Hark connects to nothing outside this Mac.

To check the setup logic and the launcher without installing anything: `python3 test_install.py` and
`python3 test_launcher.py` (a few seconds each).
