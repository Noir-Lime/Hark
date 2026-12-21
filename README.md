# Hark

    git clone https://github.com/Noir-Lime/Hark.git ~/hark && cd ~/hark
    ./hark setup
    ./hark start

Then two switches in System Settings ([Setup](#setup), steps 3 and 4). Having an AI agent do it? Tell it
"set up Hark" in this folder: [AGENTS.md](AGENTS.md) is written for it.

**On a Mac managed by a company** (binary allowlisting such as Santa, or other endpoint software): Hark has
no program of its own. It runs as scripts in Python (python.org's if it is installed, otherwise a `python3`
from the PATH). Loaded into that Python are the speech library, which is compiled on your Mac with Apple's
compiler; with `--full` a second library compiled the same way, MTPLX's engine; and the ready-made native
libraries inside the Python packages that pip installs (MLX, NumPy, PyObjC, tokenizers and others), which
are not signed by a known developer. Check with your IT that this is acceptable before you use it; see
[Why it is built this way](#why-it-is-built-this-way).

Local push-to-talk dictation for macOS, in the spirit of Wispr Flow. Hold **fn**, speak, release — the
text appears at your cursor, in any app, already tidied: fillers gone, corrections applied, punctuation
fixed. Nothing leaves the Mac: speech recognition and the language model both run on its GPU.

| Do this | And |
| --- | --- |
| Hold `fn`, speak, release | what you said is typed where the cursor is, cleaned up |
| Double-tap `fn` | hands-free: keeps recording until you tap `fn` again |
| Hold `fn`+`Control` with text selected, speak an instruction | the selection is rewritten ("make this shorter", "translate to Spanish") |
| Hold `fn`+`Control` with nothing selected | your request is answered at the cursor |
| Tap `fn` with `⇧` held | inserts the last transcript again (fn hotkey only; with another hotkey: Insert Last Transcript in the menu) |
| Tap `fn` with `⌥` held | applies the first transform ("Polish") to the selection (fn hotkey only; otherwise Transform Selection in the menu) |
| `Esc` while recording | cancels (a long recording is stopped and kept under Recent in the menu) |

A small pill at the bottom of the screen shows that it is listening. Hark's icon in the menu bar is that
pill in small — its dot and bars; the whole pill, in red, while it records — and its menu holds the clean-up
level, the style, recent transcripts and the transforms.

## What happens to a dictation

1. **Speech to text** — Parakeet TDT v3 for the 25 European languages it knows (about 0.1 s for a
   sentence on an M5 Pro), Whisper large-v3-turbo for every other language, for `language = "auto"`, and as a
   second opinion on phrases of three words or fewer. Both run through [whisper.cpp](https://github.com/ggml-org/whisper.cpp).
2. **Rules** — hesitation sounds removed, your dictionary and replacements applied, numbers written as
   digits where both engines agree, spoken "new line" / "new paragraph" honoured, snippets expanded.
3. **Clean-up model** — Qwen 4 (35B-A3B) when it is installed, otherwise the small Nanbeige4.3-3B. It
   removes false starts and repeats, applies self-corrections ("at four, no wait, five"), fixes grammar and
   punctuation, and formats spoken lists. A guard then compares the result with what you said: a reply, a remark, markup you did not
   dictate, words you never said, a number or a "not" that changed are thrown away and the rule-tidied
   text is used instead, so the model can improve a dictation but not replace it. A single word skips
   the model, and so does a short plain sentence (below).
4. **Style** — capitals, the final full stop and spacing are fitted to the app in front (chat apps casual,
   mail formal, terminals and editors literal) and to the text around the cursor.

Clean-up levels (menu, or `cleanup` in the config): **None** (no model: the words as heard, hesitations
included; spoken "new line", your dictionary, replacements and snippets still apply), **Light** (the above),
**Medium** (in the place of step 3 the model rewrites the dictation for clarity and conciseness: the guard
does not check that answer, so what the model returns is typed, and Hark waits for it for ten seconds,
longer for a long dictation).

## Commands

    ./hark start       start in the background      ./hark doctor      what is missing, if anything
    ./hark stop        stop                         ./hark selftest    transcribe a spoken test sentence
    ./hark restart     after editing the config     ./hark config      edit the settings
    ./hark status      running? + recent log        ./hark log         follow the log
    ./hark settings    the settings page, in your browser (also in the menu: Settings…)
    ./hark add WORD…   teach it a spelling          ./hark dictionary  open the list of spellings
    ./hark polish "um so I think, no wait, I know"  try the clean-up step on text
    ./hark polish --command "make this formal" "hey can u send it"
    ./hark transcribe FILE.wav                      ./hark history 50  (only with history = true)
    ./hark autostart on|off                         start Hark whenever this terminal app opens a shell

They are typed like this in the Hark folder. For the bare name `hark` in any folder, link the launcher into
a folder that is on your PATH, for example `ln -s ~/hark/hark ~/.local/bin/hark`.

Start it from the terminal app that holds the permissions (see below). Hark quits when that app quits.
`start` and `restart` keep it there: typed in another app's shell, or in one that belongs to no app (an AI
coding agent's), they say where to type them and change nothing, unless `--here` is added.

## Setup

Needs an Apple Silicon Mac with macOS 14 or later. No sudo, no Homebrew.

1. Have Python 3.12 to 3.14 (from [python.org](https://www.python.org/downloads/macos/)) and the Xcode
   Command Line Tools (`xcode-select --install`). Setup tells you if one is missing.
2. `./hark setup` — one command, safe to run again: it skips what is in place, continues a download that
   was cut off, and checks every model file against a pinned size and SHA-256. It picks one of three sizes
   from this Mac's memory and says which; an option overrides it:

   | | For | Download | Disk | Free disk to start | Memory in use | Clean-up |
   | --- | --- | --- | --- | --- | --- | --- |
   | `./hark setup --full` | 48 GB of memory or more | 39 GB | 40 GB | 42 GB | 29 GB | Qwen 4 (35B-A3B) |
   | `./hark setup --light` | 16 GB or more | 6.3 GB | 6 GB (10 GB while installing) | 12 GB | 7.5 GB | Nanbeige4.3-3B |
   | `./hark setup --speech` | 8 GB or more | 2.3 GB | 3 GB | 5 GB | 2.8 GB | by rule only, no voice commands |

   Disk is what the size takes once it is installed. Before it starts, setup asks for 2 GB more free disk
   than it still has to fill, which on a fresh clone is the figure under Free disk to start; with less it
   stops and says how much is needed. Memory in use is all of Hark, the speech models included.

   `./hark setup --dry-run` changes nothing: it lists every step with its source, size and target and checks
   that each source answers. What the steps are: a Python environment (`.venv`: PyObjC, MLX), whisper.cpp
   compiled into a library (about a minute), the speech models (2.3 GB), and then either the small clean-up
   model (4.0 GB, converted on the spot to a 3.2 GB MLX folder) or everything for Qwen 4: MTPLX 3.1.0's
   source, its own Python environment, its native engine compiled as a Python extension module, and the
   36.5 GB model. Each source and its pin: `requirements.txt`, `mtplx/requirements.txt`, `whisper/build.sh`,
   `model_install.py`, `mtplx/sources.json`.
3. `./hark start` (or double-click **Start Hark.command**), then allow the **Microphone** prompt and enable
   your terminal app under **System Settings → Privacy & Security → Accessibility**.
4. **System Settings → Keyboard → "Press 🌐 key to" → Do Nothing**, otherwise releasing fn also opens
   the emoji picker or switches input source.

`./hark doctor` tells you which of these is still missing, with the command or setting that fixes it.
To go to a smaller size later: `./hark stop`, `./hark setup --light`, and remove the bigger model's folder
(`models/qwen4-mtplx`; Hark uses the best model it finds).

## Limits

- Apple Silicon and macOS 14 or later only. Tested on one machine: an M5 Pro with 48 GB, macOS 27, Python
  3.14. The `--light` and `--speech` sizes and Python 3.12 and 3.13 are expected to work and are less tried.
  Every speed on this page was measured on that machine. An older chip is slower, and a clean-up that
  does not finish in its time is left out: the text goes in as the rules tidy it.
- The full size keeps about 29 GB of memory in use all the time Hark runs, and needs 40 GB of disk.
- Hark has no identity of its own: its permissions belong to the terminal app it was started from, it stops
  when that app quits, and it has to be started again after a login (`./hark autostart on` does that for
  one terminal app).
- What is done by rule knows English only: spoken "new line", "new paragraph" and "press enter" are English
  words, the hesitation sounds that are removed are the English ones (um, uh, hm), and numbers become
  digits only with `language = "en"`. For any other language set `language` (`./hark config`): it is "en"
  until you do, and Whisper then takes what it hears for English.
- The fn key is Apple's. An external keyboard without it (most keyboards of other makers keep their Fn to
  themselves) needs another hotkey: `hotkey = "rightOption"`, or one of the others under
  [Settings](#settings).
- Hark watches the hotkey and never keeps it from other apps. Another dictation app on the same key (Wispr
  Flow, superwhisper, macOS's own Dictation when its shortcut is the 🌐 key) runs alongside Hark: both
  record and both insert their text. Quit it, or give one of the two another key.
- The microphone opens the moment the hotkey goes down, and closes again within a moment if the press was
  only a tap or part of a shortcut (fn with an arrow key): macOS may show its orange microphone dot for
  that moment.
- Setup needs github.com, huggingface.co and a Python package index to be reachable. There is no offline
  installer. Models are fetched one file after the other; the full size takes as long as 39 GB take on
  your line.
- The speech library is tuned to the processor it was compiled on: run `./hark setup` on each Mac instead
  of copying the folder. After moving or renaming the folder on the same Mac, run `./hark setup` again as
  well (the full size's model server is tied to the folder's path), and `./hark autostart on` again if it
  was on.
- The clean-up model can still get a sentence wrong. The guard throws away answers that add or change
  content, but not every bad edit is caught, and at the Medium level it is not asked at all;
  `cleanup = "none"` keeps the model out and types the words as heard.
- Nothing is signed or notarised, there is no app bundle and no updater: updating is `git pull`,
  `./hark setup`, and then `./hark restart` in the app that holds Hark's permissions. Until that restart
  the Hark that is running is the one from before; setup's last lines say so. With the full size, in the
  place of the restart: `./hark stop`, wait 35 seconds, `./hark start`, so that the model server, which
  outlives a restart, starts anew.

## Why it is built this way

Hark is written so that it also fits a Mac with binary allowlisting (software such as Santa, which lets only
programs on a list start): there, a program compiled on the machine is stopped the moment it starts, and so
is a downloaded program that is not on the list. Hark therefore contains **no executable of its own**, on
every Mac:

- `hark.py` and the other Python files are scripts run by Python: python.org's if it is installed, which
  such allowlists commonly include, otherwise the first `python3` of version 3.12 to 3.14 on the PATH,
  wherever that one came from.
- whisper.cpp is compiled into a *library* (`whisper/build/libhark-whisper.dylib`) that the script loads.
  Allowlisting of this kind checks programs when they start, not libraries, and the build script never runs
  anything it builds (which is also why it does not use cmake).
- The clean-up model runs through [MLX](https://github.com/ml-explore/mlx), installed as Python wheels;
  its GPU kernels are compiled by Metal at run time. Qwen 4 runs in [MTPLX](https://github.com/youssofal/mtplx)'s
  server, which is Python too; its native engine is built from source as an extension module that the same
  Python loads (`mtplx/build_engine.sh`: clang++ only, no cmake, no program built or run).
- The Python packages that pip installs (MLX, NumPy, PyObjC, tokenizers and others, listed in
  `requirements.txt`; with `--full` a second set, in `mtplx/requirements.txt`) bring native libraries
  ready-made, and Python loads those too. They are downloaded from the package index, not compiled here,
  and carry an ad hoc signature, not a known developer's; the libraries compiled here are signed the
  same way.
- `hark` is a shell script; setup uses only Python, the shell, and Apple's own compiler, git and curl.

Nothing here disables, bypasses or reconfigures security software. But code that is
compiled locally or downloaded as a library, and loaded into an allowed interpreter, is exactly the kind
of thing a company's policy may have a view on, whatever the tooling lets through. **If your Mac is
managed, ask your IT whether running Hark this way is acceptable before you use it**, and show them this
section.

## Permissions — read this once

A script has no identity of its own, so macOS attributes Hark's permissions to the app that launched it:
your terminal. Hark needs

- **Microphone**, to hear you, and
- **Accessibility**, to notice the fn key while another app is in front; to type the text; to press ⌘V, ⌘C for a voice
  command or the menu's Add Selection to Dictionary (where the app does not say what is selected) and
  Return for "press enter"; to hold back an Esc that cancels a dictation, so that it does not reach the
  app in front as well; and to read the text around the cursor, the selection and, in a browser, the host
  name of the page (for the style).

The consequence: anything else you run from that terminal app can use the microphone and watch or send
keystrokes too. If that is too broad for you, give the permissions to a terminal app you use only for Hark.

Hark looks at key events only to see the hotkey, Esc, and "some other key was pressed"; it never stores or
logs what you type. While a password field (or anything else that switches on secure input) has the
keyboard, macOS hides keys from every app and Hark does nothing.

## Privacy

- Audio is written to `~/Library/Application Support/Hark/recording/` (readable only by you) while you
  speak and deleted as soon as it has been transcribed — unless you ask for recordings to be kept, below.
- The log (`~/Library/Logs/Hark/hark.log`) records timings, lengths and errors, and for each text the app
  it went into (in a browser, the website's name) and how — not your words, unless you set
  `log_transcripts = true`. An answer of the clean-up model that was set aside is logged with the kind
  of reason only ("number"); with `log_transcripts = true` with the whole reason, which names the words or
  the number. An error that Hark did not foresee is logged with the message Python gives it. Dictations are
  kept only with `history = true`.
- What is kept when you ask for it — both switches are off by default, and all of it stays on this Mac, in
  `~/Library/Application Support/Hark/`:
  - **Keep history** (`history = true`): one line per dictation or command in `history.jsonl` — the time,
    the app, what was heard and what was typed. Only you can read the file (mode 600).
  - **Keep recordings** (`keep_audio = true`; it does nothing without Keep history): the sound of each
    dictation or spoken command that gave a history entry, as `kept/<id>.wav` (16 kHz, mono, 16 bits:
    about 2 MB a minute), written a moment after the text has gone in. Only you can open the folder (700)
    and read the files (600). Recordings without a correction are held to `keep_audio_mb` megabytes
    (1000 by default, about eight and a half hours): beyond that the oldest are deleted. A recording with
    a correction is never deleted for you.
  - What you say you really said (the History tab of the settings page): `corrections.jsonl` (mode 600)
    holds the corrections that hold and nothing else — one line for each corrected entry, with a copy of
    the entry it belongs to. A correction that you change, take back, or whose entry you delete is gone
    from the file: it is written anew each time. (Until this was so, the file only grew. The first time
    the History tab is opened after Settings… such an older file is put right: every line that no
    longer holds is taken out.)
  - To delete one entry with its recording and its correction, use **Delete** on the History tab; lines
    of the history file that cannot be read (cut short by a crash) go with the first Delete as well. To
    delete all of it, switch the two off and run
    `cd ~/Library/Application\ Support/Hark && rm -rf history.jsonl history.jsonl.new corrections.jsonl corrections.jsonl.new kept`
    (Hark may be running).
  - Not covered: a backup tool that copies `~/Library` copies these files too, and Delete does not reach
    copies that were made before. And a hands-free dictation that you finish while the cursor is in a
    password field is kept like any other (the hotkey itself does nothing there).
- The only network access is during `./hark setup`: Python wheels, the whisper.cpp source (and MTPLX's, for
  Qwen 4) from github.com, and the model files from huggingface.co. The models are loaded offline.
- Qwen 4's server listens on this Mac only (127.0.0.1, port 47631) and asks for a key that is kept in
  `~/Library/Application Support/Hark/qwen4/key`, readable only by you. A guard loaded into every Python
  process of its environment (`qwen4_guard.py`) catches network use and program starts that are made from
  Python code: a connection or name lookup that is not local is refused, and so is the start of a program
  that is neither Apple's nor this Python. It is not a sandbox. Apple's own tools can be started, a shell
  and curl among them; native code is not covered; and a Python that is started with `HARK_GUARD=off` runs
  without it (setup does that, for the pip run that installs the packages). The server keeps nothing on
  disk about what you dictate: its log (`~/Library/Logs/Hark/qwen4-server.log`, readable only by you) has
  token counts, timings and hashes, not text, and one line with the server's key: take that line out
  before you show the log to anyone. It ends by itself half a minute after the last Hark process has gone.

## Settings

`./hark config` opens `~/.config/hark/config.toml` (created from `config.example.toml`, where every setting
is explained); run `./hark restart` afterwards, in the app Hark was started from. The useful ones:

    hotkey = "fn"              # or rightOption, rightCommand, rightControl, rightShift
    language = "en"            # "auto": Whisper alone listens and finds the language, about 0.5 s slower
    cleanup = "light"          # none | light | medium
    style = "auto"             # or neutral, casual, very casual, formal, code
    insert = "type"            # or "paste": through the clipboard and ⌘V; or "keys" (see "How the text goes in")
    press_enter = false        # end a dictation with "press enter" to send it
    mute_while_recording = false

    [styles]                   # tone per app or, in a browser, per website
    "app.slack.com" = "formal"
    [inserts]                  # type or paste, per app
    "Slack" = "paste"
    [snippets]                 # say the cue, get the text
    "my calendar link" = "https://example.com/book-a-time"
    [replacements]             # "what it writes" = "what you want"
    "cloud code" = "Claude Code"
    [transforms]               # menu → Transform Selection
    "Polish" = "Rewrite this so it is clearer and more concise. Keep my meaning and my tone."

With `hotkey = "rightControl"` the key that is held with it for a command is Option, not Control.

`./hark add Siobhan kubectl "Claude Code"` teaches spellings without editing the file.

### How the text goes in

Hark types the text: key presses that carry the text itself, so the keyboard layout does not matter and the
clipboard is not touched. A line break is typed as Shift+Return, which is a new line also where Return
alone would send the message. `insert = "paste"` goes back to the clipboard and ⌘V for everything.

Where typing would do harm, Hark pastes even with `insert = "type"`:

- a text with line breaks in a terminal or a code editor (which has a terminal inside), where Return would
  run the line, and in a web page or a one-line field, where Shift+Return can send, run or submit;
- a text with a tab in it, and any text while the focus is on a button or a link — in a browser, on
  anything but a text field: key presses there are shortcuts, a paste does nothing and Hark says so;
- a dictation that ends with "press enter", unless the app says that a text field has the focus: Return
  is only pressed after a text that has surely arrived, and only a paste tells Hark that it has;
- while an input method (Pinyin, Kana, Hangul …) is the selected keyboard input source;
- in terminals, code editors (VS Code, Cursor, Windsurf, Zed, JetBrains, Android Studio) and Word: a
  program in a terminal takes a paste as text but key presses as commands, and these apps are known to
  garble typed text.

`[inserts]` decides for one app, by its name or bundle identifier, or for one website, by its name
(`"example.com"` also stands for `app.example.com`). `"Slack" = "paste"` pastes everything there.
`"iTerm2" = "type"` lifts the last of the five rules for that app; the first four hold everywhere.

**A virtual machine or a remote desktop**, in a window of its own or in a browser tab, is a screen of
another computer. It is told which key was pressed, not the text the key press carries, so typed text
arrives as a row of the letter a or not at all; and a paste only gets through where that computer shares
the clipboard. For those there is a third way, `"keys"`: Hark presses the real key of every character, with
Shift as a key of its own, the way your hands would.

    [inserts]
    "vm.example.com" = "keys"      # the website that shows the other computer
    "Windows App" = "keys"         # or the app that does

Where `[inserts]` says `"keys"`, that is how every text goes in there, whatever has the focus: none of the
rules above is applied, because the other computer's screen is no text field to macOS. So name the website
or the app that shows the other computer, and nothing wider. What to know about it:

- It can only press keys that your keyboard layout has, alone or with Shift. Curly quotes, dashes and
  accented letters go as their plain spelling (`’` as `'`, `é` as `e`); an emoji or another script is left
  out, and the log says how many characters were.
- The other computer makes the characters from the keys, so its keyboard layout has to be the same as
  this Mac's.
- It is slower: a key every 8 ms, about 120 characters a second.
- `insert = "keys"` uses it everywhere that Hark would otherwise type. The apps Hark knows to be windows
  onto another computer (VMware, Parallels, UTM, VirtualBox, Windows App, Screen Sharing, Citrix, RealVNC,
  TeamViewer, Amazon WorkSpaces, Jump Desktop) get a paste until `[inserts]` says `"keys"` for them.

Which name to write: after a dictation, `./hark log` ends with a line such as `pasted into Google Chrome
(AXGroup, vm.example.com)`: the app, what had the focus, and the website.

Typed text is not acknowledged by anybody, so Hark cannot tell whether it arrived; it is under Recent in the
menu either way.

A paste goes through the clipboard: your previous clipboard is put back a moment later, and the transcript
is marked so that clipboard managers do not record it. A text that Hark leaves on the clipboard because it
could not be inserted (nothing took the paste, or another app came to the front) is ordinary clipboard
content and is not marked.

## Settings page

**Settings…** in the menu-bar menu, or `./hark settings` in a terminal, opens a page in your browser where you add and remove dictionary
terms, replacements and snippets, pick the clean-up level, the style and how the text goes in, flip the on/off settings, and
look at the history and correct it. A change applies from the next dictation on, without a restart,
and is written to the same files as before (`dictionary.txt`, `config.toml`): the rest of the config file,
comments included, stays as it is. The other settings (hotkey, language, models) are still changed with
`./hark config` and need `./hark restart`.

A phrase that Hark would hear as one already in the list (the same words in other capitals or spacing)
changes that entry instead of adding a second one, which would never be used. **Edit** puts an entry into
the form: send it back with another text to change the text, with another phrase to rename it. White
space at the two ends of a text is left out. A config file with a mistake in it is not written to: the
page says so, and **Edit Config…** is where to put it right. If the page loses Hark (Hark has quit, or
the page was left alone for the 15 minutes below), it says so and keeps what you typed, so that you can
copy it over.

The **History** tab lists what you dictated, newest first — whatever is in the history file, also while
**Keep history** is off and nothing new is added. When Hark got an entry wrong, **Wrong?** opens a field
with the text it typed: change it to what you actually said and save. The entry then shows "You said: …";
**Edit** changes it, **Not wrong after all** takes it back. With **Keep recordings** on as well, each new
dictation's sound is kept and **Play** plays it, so that you can hear what you said before you correct
it. **Delete** removes an entry together with its recording and its correction. A long entry — more than
600 characters, or more than eight lines — is shown folded, its first lines only: **Show all** opens it,
and **Show less**, which stays at the foot of the window while you read on, folds it again. After a correction the
page offers its names and jargon — words with a capital inside a sentence or inside the word, or with a
digit — for the dictionary, one click each. (At the start of a sentence a capital counts only for a word
that Hark did not type and that is no ordinary word: “Siobhan said so”, not “Thanks for coming”. Ordinary
is what the system's word list, `/usr/share/dict/words`, has in lower case.) A correction can be up to
5,000 characters. The list shows the newest entries, up to 500; an entry whose field is open or whose
recording is playing stays in view when newer dictations push it off the end. The corrections and the
recordings they belong to are kept so that a speech model can later be taught your voice: nothing is
trained yet, and nothing leaves this Mac. The Privacy section above says exactly what is kept, where, and
how to delete it.

For a script that reads these files later: a line ends at a line feed and nowhere else (do not use
`splitlines()`, a dictation may hold other line separators). Whether `kept/<id>.wav` exists says whether
an entry has a recording, not the `audio` field, which is written before the file is. In
`corrections.jsonl` take the last line for an id and skip lines with `"removed"`, which costs nothing
and also reads a file from before it was kept tidy. For an entry without a correction, `heard` is what
the speech model made of the sound; `text` is what was typed after clean-up, style, replacements and
snippets, and may leave out words that were spoken (“press enter”, fillers) or hold words that were not
(a snippet's text). A correction starts from the typed text, so compare it with `heard` before trusting
it word for word. The order of the lines in `history.jsonl` is the order of the dictations; ids and
times are local time and can repeat or run backwards when the clock is changed.

The running Hark serves the page itself, and only to this Mac: it listens on 127.0.0.1, on a port the
system picks, and every address begins with a long random part that only your browser is told — it is
never logged. A request that names another host or comes from another website's page is refused, and a
change also needs a second secret that the page was given. A connection that does not ask for the page
within a few seconds is hung up on, so another website's page cannot keep the settings page out by
holding connections open. Nothing is served until you choose Settings…; the server stops when Hark
quits and by itself after 15 minutes without use (choose Settings… again; typing on the page counts
as use). What you type on the page never goes into the log.

The page is written in Svelte and TypeScript (`web/`) and built with [Bun](https://bun.sh) into
`web/dist`, which ships with Hark: at run time Hark is Python only. Bun is needed only to rebuild the page
after changing it:

    cd web && bun install && bun run build

Its tests: `.venv/bin/python test_settings.py` for the server and the history's files, `.venv/bin/python test_settings_data.py`,
which tries to make the page lose or damage the config, the dictionary or the history,
`.venv/bin/python test_settings_security.py` for who may reach the server, and in `web/`, `bun run check` and
`bun test` for the page — the last also starts the real server on a temporary folder and uses the built page against it.
`web/tests/webcheck.swift` runs steps against the page in an off-screen WebKit view — a real browser engine,
with nothing shown — which is how the content policy is checked.

## The clean-up model

`cleanup_model = "auto"` (the default) uses Qwen 4 when its pack and runtime are installed, else the small
model; a path picks one, `""` turns the model off.

**Qwen 4 (35B-A3B)** — Powered by MTPLX (MTPLX by Youssof Altoukhi), https://github.com/youssofal/mtplx

- **How it runs:** the pack `Qwen4-35B-A3B-MTPLX-Bare-Speed` in MTPLX 3.1.0's server (`qwen4_server.py`
  starts it, `qwen4.py` talks to it and keeps it alive). The server is started with Hark, takes about 35 s
  to load on an M5 Pro (a minute and a half the first time after a reboot) and until then dictations are
  tidied by rule.
  Its n-gram table (12.8 GB) is read from the SSD, not held in memory.
- **Speed, measured on an M5 Pro with 48 GB:** a dictation of up to 30 words is cleaned in about 0.3 s,
  60 words in about 0.6 s, 120 words in about 0.8 s, longer ones in 1 to 2 s; commands on a selection take
  0.3 to 0.6 s. The fixed part of the prompt (about 1,700 tokens) is evaluated once and reused; when the
  server has let go of it (after its restart, or when memory is short) one request takes about half a
  second longer and Hark has it evaluated again right after.
- **Quality:** with the same prompt and guard as below, 76 of 87 held-out dictations came out fully correct and 86 of 87 without a harmful change (development set: 80 of 87, all 87 harmless); 29 of 30 held-out commands were carried out correctly, none harmfully.
- **Limits:** at the Light level dictations of more than about 400 words are left as the rules tidy them,
  and the model gets four seconds at most for one (less for a short one); then the text goes in as the
  rules tidy it. Medium has neither limit: it is a command (below), and Hark waits for it for ten seconds,
  longer for a long dictation.
- **Installed by** `./hark setup --full`: MTPLX's source at its pinned commit, unchanged; its own Python
  environment (`mtplx/venv`); the engine module; the pack and its draft model, at pinned revisions, into
  `models/qwen4-mtplx/pack`; and two lines in `mtplx/venv/lib/python3.*/site-packages/hark.pth` (the path of
  `mtplx/src`, and `import hark_guard`) beside a copy of `qwen4_guard.py` named `hark_guard.py`. Four Python
  files of the pack's repository are not fetched: nothing from a model repository is run.
- **Not done yet:** Commands have no guard, and the Medium level is a command: in a check with ten
  selections that contained an instruction of their own Qwen 4 followed none, but nothing enforces that.
- **Keep to one Hark:** the server keeps the evaluated prompt per job in a 3.4 GB store. Requests from
  other tools with other prompts or session names fill it, and every clean-up then takes about 0.35 s
  longer until the server is restarted (`./hark stop`, wait 35 seconds, `./hark start`).

**Nanbeige4.3-3B** (used when Qwen 4 is not installed; Hark then has 7.5 GB of memory in use in all, as in
the table under [Setup](#setup))

- **Model:** [Nanbeige4.3-3B](https://huggingface.co/Nanbeige/Nanbeige4.3-3B) (apache-2.0), from the
  authors' quantisation-aware-trained 4-bit release `Nanbeige4.3-3B-INT4`. `model_install.py` rewrites
  those weights into MLX's layout without re-quantising them; `nanbeige.py` is the model definition
  (a "looped" transformer: 22 layers applied twice), written against mlx-lm's building blocks because the
  mlx-lm version available here does not ship the model type yet.
- **Decoding:** the answer is mostly a copy of the transcript, so instead of one model call per word the
  words that would follow if the model simply went on copying are checked several at a time in one call.
- **Quality:** 75 of 87 development dictations and 68 of 87 held-out ones fully correct. What the small
  model still gets wrong is mostly spelling of dictionary terms it has to guess.
- **Limits:** dictations of more than about 120 words are left as the rules tidy them.

**The guard** (`guard.py`, then the stricter `guard2.py`) is the same for both: an answer that it rejects is
logged with the kind of reason ("clean-up model: answer set aside (number)") but not with your words; with
`log_transcripts = true` the whole reason is logged, which names them. It checks the Light level only.

**Sentences that skip the model** (`plain` in `polish.py`, both models). "See you tomorrow." comes back from
the model exactly as it went in, about 0.3 s later on an M5 Pro, so it is not sent. That holds for a dictation of at most
eight words that the speech engine wrote as one plain sentence — a capital at the start, one `.`, `?` or `!`
at the end, between them only words, commas and apostrophes — and that gives the model nothing to do:

- no hesitation or filler (um, uh, like, you know, I mean, sort of, kind of, well …), no word or phrase said
  twice in a row;
- no correction cue (no, wait, sorry, actually, rather, instead, scratch that, my bad …);
- no spoken punctuation or layout (comma, period, full stop, question mark, colon, dash, slash, new line,
  quote, bracket, at, dot …), no counting off (first, second, number, or two of one / two / three);
- no digit, nothing that looks like code, an address or a file name (`notes.txt`, `a_b`, `GitHub`, `git …`);
- no word that looks or sounds like an entry of your dictionary, alone or run together with the next word
  ("Shivon" for Siobhan, "post gress" for PostgreSQL);
- the style is neutral, formal (without a comma, a greeting or a sign-off: the model lays those out) or
  casual; in a code editor every sentence goes to the model.

"like" and "at" are innocent most of the time, but telling when takes the model, so they keep it. In the
casual styles the sentence comes back without its full stop, which is what the model does there. Anything
else — nine words, no final mark, a lower-case start, two sentences, letters beyond a to z — goes to the
model as before, and so does everything when `PLAIN = 0` is set in `polish.py`. `test_polish_skip.py` holds
the table of sentences for both ways, and checks that what is typed in the end is the same as with the model.
What the rule cannot see is a plain-looking sentence that the model would still have improved: a comma the
speech engine left out, a false start without a repeated word, a dictionary term misheard as something that
neither looks nor sounds like it, and corrections in a language other than English written with a to z only.

## Compared with Wispr Flow

Matched locally: push-to-talk and hands-free dictation, automatic clean-up at three levels, command mode
on a selection, a personal dictionary, snippets, per-app and per-website styles, history, muting other
audio while recording, "press enter", transforms. Not matched: syncing between devices, a phone app,
team dictionaries, whispering mode, and the cloud models' quality on long or tangled dictations.

## When something is off

| Symptom | Fix |
| --- | --- |
| Nothing happens on fn | `./hark status` — is it running? `./hark doctor` — is Accessibility on for the app it names, the one Hark was started from? |
| Nothing happens on fn, on an external keyboard | a keyboard without Apple's fn key does not send fn to macOS: `./hark config`, set `hotkey = "rightOption"` (or rightCommand, rightControl, rightShift), then `./hark restart` in the app Hark was started from |
| `./hark start` or `./hark restart` answers "Hark is running under …", "Hark last ran under …" or "This shell belongs to no app", and nothing was started | the launcher keeps Hark in the app that holds its permissions: type the command in that app, as the message says, or double-click **Start Hark.command** (Terminal is then Hark's app and needs the permissions). With `--here` Hark starts from the shell you are in all the same, and that shell's app then needs both permissions of its own |
| No Hark icon in the menu bar | the bar is full (behind the notch) or another tool hides the icon: quit or ⌘-drag other icons away. `./hark settings` opens the settings page and `./hark stop` quits without it |
| Emoji picker / input switch on release | "Press 🌐 key to" → Do Nothing (setup step 4) |
| "No speech heard" | wrong input device or muted microphone: System Settings → Sound → Input |
| In one app the text arrives garbled, doubled, incomplete or as a row of the letter a | that app does not take typed text well: under `[inserts]` set `"its name" = "paste"` (`./hark config`), then restart Hark in its app — and tell me which app. A virtual machine or a remote desktop, also one in a browser tab: `"keys"` in place of `"paste"` ("How the text goes in") |
| Text is copied but not pasted | Accessibility is off — Hark's icon in the menu bar is struck through (point at it: it says what is wrong) |
| A password field ignores fn | macOS hides keys from every app while a password field is focused; that is intended |
| A name is always misspelled | `./hark add NAME`, or map it under `[replacements]` |
| The clean-up changed something it should not have | set `cleanup = "none"` (or pick None in the menu) and tell me which sentence |
| Commands say the model is missing | `./hark doctor` names the command: `./hark setup --light` or `--full` |
| Setup stops | it says what to do in its last line; `./hark setup` again continues where it stopped |

## Files

    hark               launcher (zsh)
    Start Hark.command double-click in Finder: starts Hark from Terminal and shows what is missing
    install.py         what `./hark setup` runs: the steps, the three sizes, downloads with checksums
    requirements.txt   the Python packages of Hark's environment (.venv), with their versions
    config.example.toml  every setting with its explanation; `./hark config` copies it to ~/.config/hark/config.toml
    AGENTS.md          the setup instructions for an AI coding agent (CLAUDE.md points to it)
    hark.py            the app: hotkey, recording, HUD, menu, rules, typing and paste
    settings_web.py    the settings page's server: who may reach it, and the JSON it speaks with the page
    settings_data.py   what the settings page reads and writes: dictionary, config tables, history, corrections, kept recordings
    web/               the settings page itself (Svelte, TypeScript); web/dist is the built page that is served
    polish.py          clean-up and commands: what the model is asked, and what is done with its answer
    qwen4.py           Qwen 4: the client of MTPLX's server, and what keeps that server running
    qwen4_server.py    starts MTPLX's server (local only, offline, nothing kept on disk)
    qwen4_guard.py     loaded into every Python of MTPLX's environment: no outside connections
    mtplx/             MTPLX's source, its Python environment and the engine build script
    mtplx/sources.json the pins for Qwen 4: MTPLX's commit, and every model file's size and SHA-256
    cleanlm.py         the small model's engine (prompt cache, copy-ahead decoding, deadline)
    labrunner.py       loads one MLX model and runs it on a cached prompt; cleanlm.py builds on it
    guard.py, guard2.py  the check between the model and the cursor
    nanbeige.py        the small model's definition for MLX
    model_install.py   downloads, verifies and converts the small clean-up model
    prompts/           the prompts for clean-up and commands
    whisper/shim.cpp   the C interface to whisper.cpp
    whisper/build.sh   builds the library without cmake; holds the speech models' pins
    models/            the models (not in git)
    test_hark.py       the tests
    test_audio/        the recordings test_hark.py transcribes, each with its text
    test_install.py    the tests of setup's logic, on stand-in files (a few seconds, nothing downloaded)
    test_launcher.py   the tests of the launcher and Start Hark.command, on copies with stand-ins (a few seconds)
    test_polish_skip.py   the tests of which sentences skip the clean-up model (about a second, no model)
    test_qwen4.py      the tests of the Qwen 4 client, against a stand-in for MTPLX's server (about 15 seconds)
    test_guard_restart.py  the tests of the guard and "start over"
    test_icon.py       the tests of the icon in the menu bar (about a second, nothing on screen)
    test_settings.py   the tests of the settings page; with --serve FOLDER, its server alone
    test_settings_data.py       … that it does not lose or damage the files it writes
    test_settings_security.py   … who may reach its server
    benchmark/script.md  sentences to read aloud, to compare what Hark types with what was said
    THIRD-PARTY-NOTICES.md  the MIT notices of the code of others that is in this repository

## Credits

**Powered by MTPLX** (MTPLX by Youssof Altoukhi), https://github.com/youssofal/mtplx (Apache-2.0; its LICENSE and NOTICE are in
`mtplx/LICENSE-MTPLX` and `mtplx/NOTICE-MTPLX`, its source in `mtplx/src`, unchanged). Qwen 4 (35B-A3B) is
Alibaba Cloud's model, here in the pack `Youssofal/Qwen4-35B-A3B-MTPLX-Bare-Speed` with the draft model
`RadixArk/Qwen4-35B-A3B-Dflash2`; the model, the pack and the draft model are under Apache-2.0, and their
licence files are in the pack folder.

whisper.cpp and ggml (MIT), Silero VAD (MIT; its model comes with whisper.cpp and is built into the speech
library), NVIDIA Parakeet TDT v3 (CC-BY-4.0), OpenAI Whisper (MIT), Nanbeige4.3-3B (apache-2.0), MLX and
mlx-lm (MIT; `nanbeige.py` follows mlx-lm's `llama.py`), PyObjC (MIT), and for the settings page Svelte
(MIT). The notices of what is in this repository itself (Svelte's runtime and clsx in `web/dist`, the part
of `nanbeige.py` that is mlx-lm's) are in [THIRD-PARTY-NOTICES.md](THIRD-PARTY-NOTICES.md). The way the
small model is decoded draws on ideas studied in MTPLX, [Splash](https://github.com/incoai/splash) and
[uzu](https://github.com/trymirai/uzu): pricing the number of tokens checked per call against the measured
cost of the GPU kernels, and keeping a row's arithmetic independent of how many rows share the call.

## Uninstall

In the Hark folder (here `~/hark`), first the two commands that need it, then the removal:

    ./hark autostart off
    ./hark stop
    cd ~ && rm -rf ~/hark ~/.config/hark ~/Library/Logs/Hark "$HOME/Library/Application Support/Hark"

If you made the link `~/.local/bin/hark`, remove it too. Two things outside Hark's own folders stay: pip keeps
the packages it downloaded in its cache (`python3 -m pip cache purge` empties it, for every project), and macOS
keeps the state of the menu-bar icon in Python's preferences, under a key that begins with `NSStatusItem` and
ends with `Hark`. Then remove the terminal app's Microphone and
Accessibility permissions if you no longer want them, and set **"Press 🌐 key to"** (System Settings →
Keyboard) back to what it was.
