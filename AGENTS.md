# Setting up Hark — for an AI coding agent

You were told "set up Hark". Do exactly this, in order. Hark is local push-to-talk dictation for macOS: hold
`fn`, speak, release, and the text is typed at the cursor. Everything runs on this Mac.

**Before anything else, if this Mac is managed by a company** (it has binary allowlisting such as Santa, or
other endpoint software): Hark has no program of its own. It runs as scripts in Python, plus two libraries
that are compiled here with Apple's compiler and loaded into that Python. Tell the person this and ask them
to check with their IT that it is acceptable **before** you install. Hark does not disable or get around
anything, but whether this way of running is allowed is their company's decision, not yours.

## Rules

- No `sudo`. No Homebrew, no cmake, no Node. If a step seems to need one of them, stop and re-read this page.
- Do not edit pip's or git's configuration, and do not print it.
- Run every command from the folder that holds this file.
- `./hark setup` can be run again at any time: it skips what is done and continues downloads.
- Do not start Hark twice, and do not copy an installed Hark folder from another Mac: run setup instead.

## 1. Get it

    git clone https://github.com/Noir-Lime/Hark.git ~/hark
    cd ~/hark

## 2. Check what will happen (10 seconds, changes nothing)

    ./hark setup --dry-run

It prints which size of install fits this Mac's memory, every step with its source and size, and whether
each source answers. A `✗` line says what is wrong and what to do. The three sizes:

| Option | For | Download | Disk | What you get |
| --- | --- | --- | --- | --- |
| `--full` | 48 GB of memory or more | 39 GB | 40 GB | Qwen 4 clean-up: best quality, 0.3 to 2 s per dictation; 29 GB of memory in use |
| `--light` | 16 GB or more | 6.3 GB | 6 GB (10 GB while installing) | small clean-up model; 6.6 GB of memory in use |
| `--speech` | 8 GB or more | 2.3 GB | 3 GB | speech to text, tidied by rules; no voice commands; 2.8 GB in use |

With no option, setup picks by memory and says so. Tell the person which one it picked and how big it is;
if they want a smaller one, add the option. The choice is remembered for later runs.

## 3. Install

    ./hark setup

Time: about 3 minutes plus the download (`--speech` 2.3 GB, `--light` 6.3 GB, `--full` 39 GB — at 30 MB/s
that is 1.5, 4 and 22 minutes). If your command tool has a time limit, run it in the background and look at
the log; it writes a line at least every 30 seconds while downloading:

    nohup ./hark setup > setup.log 2>&1 &
    tail -n 3 setup.log

Done when the output ends with `Hark is set up (…)`. If it ends with a `✗` line, do what the line says and run
`./hark setup` again. Steps, as they are numbered in the output:

1. Python environment (`.venv`, 0.5 GB, 1 minute)
2. Speech library (compiled from whisper.cpp, 1 minute)
3. Speech models (2.3 GB)
4. `--light`: small clean-up model (4.0 GB download, converted to 3.2 GB)
4. to 8. `--full`: MTPLX source, its Python environment (0.5 GB), its guard, its engine (10 seconds to compile),
   the Qwen 4 model (36.5 GB)

## 4. Start it and check

    ./hark start
    ./hark doctor

`doctor` prints one line per thing Hark needs: `✓` is fine, `✗` is not, and the `→` line under a `✗` is the
exact command or setting that fixes it. Its second line names the app the permissions belong to: the app you
are running in. If that is not an app the person keeps open (Hark stops when that app quits), stop Hark
(`./hark stop`) and ask the person to double-click **Start Hark.command** in the Hark folder instead; then
Terminal is the app.

    ./hark selftest

speaks a sentence into a file with the system voice and transcribes it. It must print `Transcribed:` followed
by that sentence ("This is a quick test of local dictation on this Mac."). This needs no permission and no
microphone, so it tells you whether the install itself works. With `--full` the first run can take a minute
or two, while the model loads.

## 5. Two things only the person can do — tell them exactly this

> 1. Open **System Settings → Privacy & Security → Accessibility** and switch on **(the app `./hark doctor`
>    named)**. If macOS asks whether that app may use the **microphone**, click Allow.
> 2. Open **System Settings → Keyboard**, find **"Press 🌐 key to"** and choose **Do Nothing**. Otherwise
>    releasing fn also opens the emoji picker.
>
> Then click into any text field, hold **fn**, say a sentence, and let go.

Hark notices the permission by itself; no restart is needed. Run `./hark doctor` again: it must end with
`All good.` You cannot grant these permissions for them, and you should not try.

## Everyday commands

    ./hark start          ./hark stop          ./hark restart        ./hark status
    ./hark autostart on   start Hark whenever a shell opens in this terminal app   (off: ./hark autostart off)
    ./hark settings       the settings page: dictionary, replacements, history
    ./hark log            follow the log

With `--full`, the model server needs about a minute and a half after the first `./hark start` following a
reboot; until then dictations are tidied by rule. `./hark doctor` says whether it is up.

## When something fails

| What you see | What to do |
| --- | --- |
| `No Python 3.12, 3.13 or 3.14 found` | The person installs Python 3.14 from https://www.python.org/downloads/macos/ (it asks for the Mac's password; on a managed Mac, from the company's software catalogue). Then `./hark setup`. |
| `The Xcode Command Line Tools are missing` | Run `xcode-select --install`. A window opens: the person clicks Install and waits about ten minutes. Then `./hark setup`. |
| `Not enough free disk space` | Free space, or a smaller size: `./hark setup --light` or `./hark setup --speech`. |
| pip prints `401`, `403`, or cannot find a package | This Mac's pip goes through a company package proxy and is not signed in. Ask the person to sign in the way their company describes. Do not change the pip configuration. Then `./hark setup`. |
| A download stops, or `got N bytes, expected M` | Network, or a proxy answered with a sign-in page. `./hark setup` again continues it. If huggingface.co or github.com is blocked on this network, say so to the person: there is no other source. |
| `the checksum is wrong` | The file was deleted. `./hark setup` again. If it repeats, stop and report it. |
| The speech library or the engine does not build | Read the compiler's message above the `✗`. If it mentions a licence: the person runs `sudo xcodebuild -license` themselves. Otherwise `./hark setup` again; then report the message. |
| `./hark start` prints `Hark did not come up` or the process is `Killed` | The log lines it prints say why. `Killed: 9` on a managed Mac means the allowlisting software stopped Python or a library: stop, and tell the person to ask their IT (see the top of this page). |
| Nothing happens on fn | `./hark status`, then `./hark doctor`: Accessibility for the app it names. |
| Emoji picker opens on release | "Press 🌐 key to" → Do Nothing (step 5). |
| `doctor`: clean-up model `✗` | Run the command on its `→` line (`./hark setup --full` or `--light`). |
| The Mac is short of memory after `--full` | `./hark stop`, `./hark setup --light`, `rm -rf models/qwen4-mtplx` (needed: Hark uses Qwen 4 for as long as that folder exists), `./hark start`. |

## What setup downloads, and from where

Python packages from the package index pip is configured for (pypi.org unless this Mac says otherwise), every
version pinned in `requirements.txt` and `mtplx/requirements.txt`; whisper.cpp v1.9.6 and, for `--full`,
MTPLX v3.1.0 from github.com at pinned commits; the model files from huggingface.co at pinned revisions, each
checked against a pinned size and SHA-256 (`whisper/build.sh`, `model_install.py`, `mtplx/sources.json`).
Nothing else, and after setup Hark uses no network at all.

To check the setup logic without installing anything: `python3 test_install.py` (a few seconds).
