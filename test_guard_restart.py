"""The guard and "start over": python test_guard_restart.py — PASS / FAIL lines, then ALL PASS."""
import guard2

CASES = [  # said, answer, accepted?
    ("it should be working now right my bad start over it should be working now", "It should be working now.", True),
    ("It should be working now, right? My bad. Start over. It should be working now", "It should be working now", True),
    ("send the report to Tom on Friday, scratch that, call Lisa on Monday", "Call Lisa on Monday.", True),
    ("so the first thing is um never mind let me start again the meeting is at three", "The meeting is at three.", True),
    ("it should be working now right my bad start over it should be working now", "It is broken.", False),          # not what was said after
    ("we need to start over on the design and ship it in March", "Ship it in March.", False),                       # "on the design and" is not the new start alone... the design is dropped
    ("the build failed and we need to tell the whole team about it today", "The build failed.", False),             # no cue: a dropped half stays refused
    ("we need to start over on the design and ship it in March", "We need to start over on the design and ship it in March.", True),
]
failed = 0
for said, answer, want in CASES:
    got, why = guard2.check(said, answer)
    print(("PASS" if got == want else "FAIL"), f"{said[:50]!r} -> {answer!r}: {'accepted' if got else 'refused: ' + why}")
    failed += got != want
print("ALL PASS" if not failed else f"{failed} FAILED")
raise SystemExit(1 if failed else 0)
