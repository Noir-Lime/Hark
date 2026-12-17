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

./hark start
print
./hark doctor
print "\nHark keeps running after this window is closed, until Terminal itself quits. To stop it: ./hark stop"
