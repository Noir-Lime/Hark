"""Hark's picture in the menu bar: what each kind looks like, and which one is shown when.

    .venv/bin/python test_icon.py        PASS / FAIL lines, then ALL PASS; about a second

Nothing here shows anything on the screen, loads a model or starts Hark: the pictures are drawn into
memory, and the Hark that picks one is a stand-in with the handful of fields that the choice reads.
"""
import re, sys
from pathlib import Path
from types import SimpleNamespace

sys.path.insert(0, str(Path(__file__).resolve().parent))
import hark
from AppKit import NSBitmapImageRep, NSColor, NSCompositingOperationSourceOver, NSDeviceRGBColorSpace, NSGraphicsContext, NSMakeRect, NSZeroRect

failures = []
def check(name, condition, detail=""):
    print(("PASS " if condition else "FAIL ") + name + (f" — {detail}" if detail and not condition else ""))
    if not condition: failures.append(name)


KINDS = ("idle", "recording", "working", "problem")
SCALE = 4  # pixels to the point
WIDE, HIGH = int(hark.ICON[0] * SCALE), int(hark.ICON[1] * SCALE)

def drawn(kind):
    """How opaque the picture is at every pixel: rows from the top, each from the left, 0 … 1."""
    rep = NSBitmapImageRep.alloc().initWithBitmapDataPlanes_pixelsWide_pixelsHigh_bitsPerSample_samplesPerPixel_hasAlpha_isPlanar_colorSpaceName_bytesPerRow_bitsPerPixel_(
        None, WIDE, HIGH, 8, 4, True, False, NSDeviceRGBColorSpace, 0, 0)
    NSGraphicsContext.setCurrentContext_(NSGraphicsContext.graphicsContextWithBitmapImageRep_(rep))
    hark.icon(kind).drawInRect_fromRect_operation_fraction_(NSMakeRect(0, 0, WIDE, HIGH), NSZeroRect, NSCompositingOperationSourceOver, 1.0)
    NSGraphicsContext.setCurrentContext_(None)
    return [[rep.colorAtX_y_(x, y).alphaComponent() for x in range(WIDE)] for y in range(HIGH)]

def runs(row):
    """How many separate opaque stretches a row of pixels has."""
    return sum(1 for at, value in enumerate(row) if value > 0.9 and (at == 0 or row[at - 1] <= 0.9))

def covered(pixels):
    return sum(map(sum, pixels)) / (WIDE * HIGH)

at = lambda pixels, x, y: pixels[int((hark.ICON[1] - y) * SCALE)][int(x * SCALE)]  # at a point, counted from the bottom left as it is drawn


# ---------------------------------------------------------------------------------------------- the pictures

images = {kind: hark.icon(kind) for kind in KINDS}
check("each kind is a template image (a shape that macOS colours for a light or a dark menu bar), named Hark for VoiceOver",
      all(image.isTemplate() and image.accessibilityDescription() == "Hark" for image in images.values()))
check("all four are equally large, so the icons beside Hark's do not move when it changes",
      all(tuple(image.size()) == hark.ICON for image in images.values()), str([tuple(image.size()) for image in images.values()]))
check("a picture is made once", all(hark.icon(kind) is images[kind] for kind in KINDS))

pixels = {kind: drawn(kind) for kind in KINDS}
middle = {kind: pixels[kind][HIGH // 2] for kind in KINDS}
check("no two kinds look the same", all(pixels[one] != pixels[other] for one in KINDS for other in KINDS if one < other))
check("idle: a dot and four bars, side by side", runs(middle["idle"]) == 5, str(runs(middle["idle"])))
check("idle: the second bar is the tallest, the last the shortest",
      [runs([row[int(x * SCALE)] for row in pixels["idle"]]) for x in (12.8, 16.3, 19.8, 23.3)] == [1, 1, 1, 1]
      and (lambda tall: tall[1] > tall[2] > tall[0] > tall[3])([sum(row[int(x * SCALE)] for row in pixels["idle"]) for x in (12.8, 16.3, 19.8, 23.3)]))
check("recording: the pill, from edge to edge, with round ends",
      at(pixels["recording"], 1.0, 8.0) > 0.99 and at(pixels["recording"], 27.0, 8.0) > 0.99 and at(pixels["recording"], 14.0, 15.5) > 0.99
      and at(pixels["recording"], 0.3, 15.7) < 0.01 and at(pixels["recording"], 27.7, 0.3) < 0.01)
check("recording: the dot and the bars are holes in it — exactly where idle has them",
      all(abs(solid + hole - 1.0) < 0.02 or (solid < 0.02 and hole < 0.02) for filled, holes in zip(pixels["recording"], pixels["idle"])
          for solid, hole in zip(filled, holes) if hole > 0.02)
      and at(pixels["recording"], 6.8, 8.0) < 0.01 and at(pixels["idle"], 6.8, 8.0) > 0.99)
check("recording is by far the heaviest of them", covered(pixels["recording"]) > 0.6 > 0.3 > covered(pixels["idle"]) > covered(pixels["working"]) > 0.03,
      str({kind: round(covered(pixels[kind]), 3) for kind in KINDS}))
check("working: three dots", runs(middle["working"]) == 3 and runs(pixels["working"][2]) == 0, str(runs(middle["working"])))
dim = sum(1 for row in pixels["problem"] for value in row if 0.35 < value < 0.55)
full = sum(1 for row in pixels["problem"] for value in row if value > 0.99)
check("problem: the dot and bars dimmed, and a stroke across them that is not", dim > 200 and full > 200, f"{dim} dimmed, {full} full")
on = [at(pixels["problem"], x, y) for x, y in ((5.5, 14.06), (14.0, 8.0), (22.5, 1.94))]      # along the stroke
beside = [at(pixels["problem"], x, y) for x, y in ((16.3, 7.9), (16.3, 4.9))]                # in the tallest bar, just above and below it
beyond = [at(pixels["problem"], x, y) for x, y in ((16.3, 11.5), (20.0, 9.5))]               # in a bar, away from it
check("problem: the stroke runs from the top left to the bottom right, with a gap on both sides of it",
      min(on) > 0.99 and max(beside) < 0.01 and all(0.35 < value < 0.55 for value in beyond), f"on it {on}, beside it {beside}, away from it {beyond}")
try:
    hark.icon("something else")
    check("a kind that there is none of is drawn as idle", drawn("something else") == pixels["idle"])
except Exception as error:
    check("a kind that there is none of is drawn as idle", False, repr(error))


# ---------------------------------------------------------------------------------------------- which one, when

class Button:
    def setImage_(self, image): self.image = image
    def setContentTintColor_(self, colour): self.tint = colour
    def setToolTip_(self, text): self.tip = text

def shown(**now):
    """The menu bar's button after a Hark in this state has refreshed it, and what its pill was told."""
    button, pill, asked = Button(), [], []
    def problem():
        asked.append(True)
        return now.get("problem")
    stand_in = SimpleNamespace(
        tap_esc=lambda: None, state=now.get("state", "idle"), armed=now.get("armed", True), note=None, command=now.get("command", False),
        pending=now.get("pending", 0), label="fn", problem=problem, status=SimpleNamespace(button=lambda: button),
        hud=SimpleNamespace(show=lambda mode, *more, **named: pill.append(mode), hide=lambda: pill.append("hidden")))
    hark.Hark.refresh(stand_in)
    button.pill, button.asked = pill, len(asked)
    return button

button = shown()
check("at rest: the dot and bars, in the menu bar's own colour, and the pointer is told how to dictate",
      button.image is images["idle"] and button.tint is None and button.tip == "Hark: hold fn to dictate" and button.pill == ["hidden"], f"{button.tip!r} {button.pill}")
button = shown(problem="Accessibility is off for iTerm2")
check("something is in the way: struck through, and the pointer is told what",
      button.image is images["problem"] and button.tint is None and button.tip == "Hark: Accessibility is off for iTerm2", repr(button.tip))
button = shown(state="recording")
check("recording a dictation: the pill, in red", button.image is images["recording"] and button.tint.isEqual_(NSColor.systemRedColor()) and button.pill == ["recording"])
button = shown(state="recording", command=True)
check("recording a command: the pill, in purple", button.image is images["recording"] and button.tint.isEqual_(NSColor.systemPurpleColor()))
button = shown(state="recording", problem="Microphone is off for iTerm2")
check("while recording, nothing is asked about what may be in the way", button.image is images["recording"] and button.asked == 0, str(button.asked))
button = shown(state="recording", armed=False)
check("a key that is down but has not become a recording yet (a tap, a shortcut) changes nothing", button.image is images["idle"] and button.tint is None)
button = shown(pending=1)
check("a dictation is being made into text: three dots, in the menu bar's own colour",
      button.image is images["working"] and button.tint is None and button.pill == ["working"] and button.asked == 0)
button = shown(state="recording", pending=1)
check("the next recording while the last is still being made into text: the pill", button.image is images["recording"])



# ---------------------------------------------------------------------------------------------- the place in the menu bar

import inspect
from AppKit import NSStatusBar
from Foundation import NSUserDefaults

memory = NSUserDefaults.standardUserDefaults()
def remembered(name):
    """What macOS keeps of whether the item of that name is shown: None, or True, or False."""
    return [memory.objectForKey_(f"NSStatusItem {kind} {name}") for kind in ("VisibleCC", "Visible")]
def forget(name):
    for kind in ("VisibleCC", "Visible"): memory.removeObjectForKey_(f"NSStatusItem {kind} {name}")

TEST = "Hark test"  # the name of this test's item: nothing it does there reaches the real Hark's
before = remembered("Hark")
forget(TEST)
first = hark.status_item(TEST)
try:
    check("Hark's item has a name of its own in the menu bar: no other program run by this Python can hide it",
          inspect.signature(hark.status_item).parameters["name"].default == "Hark" and first.autosaveName() == TEST, str(first.autosaveName()))
    check("it is as wide as its picture", first.length() == -1, str(first.length()))
    check("an item of which nothing is remembered is shown — also where an unnamed one is remembered as hidden (as old runs of the tests left it)", first.isVisible())
    first.setVisible_(False)  # as the user does in System Settings (nothing was drawn meanwhile: the item is empty, and no time has passed)
finally:
    NSStatusBar.systemStatusBar().removeStatusItem_(first)
item = hark.status_item(TEST)
try:
    check("an item that was hidden under its own name stays hidden",  # (macOS 26 and later remember it as "VisibleCC", macOS 14 and 15 as "Visible")
          not item.isVisible() and any(value is not None and not value for value in remembered(TEST)), str(remembered(TEST)))
    real = item.button()
    stand_in = SimpleNamespace(tap_esc=lambda: None, state="recording", armed=True, note=None, command=True, pending=0, label="fn", problem=lambda: None,
                               status=item, hud=SimpleNamespace(show=lambda *some, **named: None, hide=lambda: None))
    hark.Hark.refresh(stand_in)
    check("the menu bar's button takes the picture and its colour", real.image() is images["recording"] and real.contentTintColor().isEqual_(NSColor.systemPurpleColor()))
    stand_in.state, stand_in.command = "idle", False
    hark.Hark.refresh(stand_in)
    check("and gives the colour back when the recording is over",
          real.image() is images["idle"] and real.contentTintColor() is None and real.toolTip() == "Hark: hold fn to dictate", repr(real.toolTip()))
finally:
    NSStatusBar.systemStatusBar().removeStatusItem_(item)
    forget(TEST)
    memory.synchronize()
check("none of that has changed what macOS remembers of Hark's own item, and the test's is forgotten again",
      remembered("Hark") == before and remembered(TEST) == [None, None], f"{before} → {remembered('Hark')}; {remembered(TEST)}")

# The names of the menu bar's part of hark.py must not take the place of others in that file (a second SIGNS once did:
# the signs of numbers — “%”, “$” — were gone, and “forty five percent” came out as “45% percent”).
source = Path(hark.__file__).read_text()
twice = ([name for name in ("ICON", "ICON_BARS", "ICONS") if len(re.findall(rf"^{name} = ", source, re.M)) != 1]
         + [name for name in ("icon", "status_item") if len(re.findall(rf"^def {name}\(", source, re.M)) != 1])
check("each name of the menu bar's part of hark.py is given once in that file", not twice, str(twice))
check("and the signs of numbers are still the signs of numbers", hark.numerals("It is up forty five percent this year.", "It's up 45% this year.") == "It is up 45% this year.")

print("ALL PASS" if not failures else f"{len(failures)} FAILED: " + "; ".join(failures))
raise SystemExit(1 if failures else 0)
