#!/bin/zsh
# Double-click this file in Finder. A Terminal window opens, Hark starts in the background, and the window
# says what is still missing. Terminal is then the app that needs the Microphone and Accessibility permissions.
cd "${0:A:h}" || exit 1

if [[ ! -x .venv/bin/python ]]; then
  print "Hark is not set up on this Mac yet."
  print "Setting it up downloads between 2 and 39 GB, depending on this Mac's memory; it can be interrupted and repeated."
  if ! read -q "?Set it up now? [y/n] "; then
    print "\nNothing was done. To set it up later, double-click this file again."
    exit 0
  fi
  print
  if ! ./hark setup; then
    print "\nSetup did not finish. Do what the last line above says, then double-click this file again."
    exit 1
  fi
fi

./hark start --here   # (--here: double-clicking this file is the person's own choice of Terminal as Hark's app)
print
./hark doctor
# The app Hark runs under, from Hark's own record: Terminal after a start from here, another one if it was running already.
app="$(sed -n 's/^name=//p' "$HOME/Library/Application Support/Hark/hark.host" 2>/dev/null)"
if [[ -n "$app" ]] && ./hark status 2>/dev/null | grep -q '^Hark is running'; then
  print "\nHark keeps running after this window is closed, until $app itself quits. To stop it: ./hark stop"
fi
