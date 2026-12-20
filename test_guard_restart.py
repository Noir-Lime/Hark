"""The guard: "start over", and numbers that were counted. .venv/bin/python test_guard_restart.py — PASS / FAIL lines, then ALL PASS."""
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
    # numbers that were counted are not a list: the counters would be the numbers themselves, each written twice
    ("One, two, three, four, five, six.", "1. 2\n2. 3\n3. 4\n4. 5\n5. 6", False),
    ("1, 2, 3, 4, 5, 6.", "1. 2\n2. 3\n3. 4\n4. 5\n5. 6", False),
    ("1 2 3 4 5 6", "1. 2 2. 3 3. 4 4. 5 5. 6", False),                                                              # the same on one line
    ("One, two, three.", "1. One\n2. Two\n3. Three", False),
    ("One, two, three, four, five, six.", "1, 2, 3, 4, 5, 6", True),
    ("One, two, three, four, five, six.", "One, two, three, four, five, six.", True),
    # ... and a list that was counted off stays one, also with numbers in it or as its items
    ("for the trip i need to pack three things first my passport second a charger and third a rain jacket",
     "For the trip I need to pack three things:\n1. My passport\n2. A charger\n3. A rain jacket", True),
    ("number one buy milk number two call mom", "1. Buy milk\n2. Call mom", True),
    ("first 20 second 35 third 50", "1. 20\n2. 35\n3. 50", True),
    ("step one open 3 files step two close 2 of them", "1. Open 3 files\n2. Close 2 of them", True),
    ("first call 2 people then send 3 emails", "1. Call 2 people\n2. Send 3 emails", True),
    ("I'll take option 1 then option 2", "I'll take option 1. Then option 2.", True),                               # a sentence that ends in a number
    # the other shapes of the same thing: counters with nothing behind them, and one number to a line
    ("1, 2, 3, 4, 5, 6.", "1.\n2.\n3.\n4.\n5.\n6.", False),
    ("1 2 3 4 5 6", "1\n2\n3\n4\n5\n6", False),
    ("1, 2, 3, 4, 5, 6.", "1. 2. 3. 4. 5. 6.", False),
    ("One, two, three.", "One\nTwo\nThree", False),
    ("the steps are 1 2 3", "The steps are:\n1.\n2.\n3.", False),
    ("my code is 4 8 2 9", "My code is:\n4\n8\n2\n9", False),
    ("first buy milk second", "1. Buy milk\n2.", False),
    ("1, 2, 3, 4, 5, 6.", "1, 2, 3, 4, 5, 6.", True),
    ("1 2 3 4 5 6", "1 2 3 4 5 6", True),
    ("1 2 3 4 5 6", "1, 2, 3, 4, 5, 6", True),
    ("my code is 4 8 2 9", "My code is 4 8 2 9.", True),
    # ... a line break that was dictated stays, and so does a transcript the speech engine already wrote as a list
    ("ten new line twenty new line thirty", "10\n20\n30", True),
    ("ten\ntwenty\nthirty", "10\n20\n30", True),
    ("1. 2. 3.", "1. 2. 3.", True),
    ("1. Buy milk. 2. Call mom.", "1. Buy milk\n2. Call mom", True),
    ("the winning numbers are first 7 second 12 third 40", "The winning numbers are:\n1. 7\n2. 12\n3. 40", True),
    ("hi tom thanks for the update see you at noon", "Hi Tom,\n\nThanks for the update. See you at noon.", True),
    ("we have a deal", "We have a deal.", True),
]
failed = 0
for said, answer, want in CASES:
    got, why = guard2.check(said, answer)
    print(("PASS" if got == want else "FAIL"), f"{said[:50]!r} -> {answer!r}: {'accepted' if got else 'refused: ' + why}")
    failed += got != want
print("ALL PASS" if not failed else f"{failed} FAILED")
raise SystemExit(1 if failed else 0)
