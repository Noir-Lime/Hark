// The history tab of the page as it ships, used the way a user uses it: what is listed, the two
// switches, playing a recording, saying that an entry came out wrong and what was really said,
// taking that back, deleting. The server is the stand-in of fake.ts; the browser plays no sound, so
// what is checked of Play is that the recording is fetched and what the button reads.

import { afterEach, expect, jest, test } from "bun:test";
import type { History } from "../src/lib/api";
import { fake, type Said, type Server } from "./fake";
import { all, button, buttons, choose, close, entryAt, field, focus, open, panel, press, seen, settle, stateOf, status, tick, type } from "./page";

let undo: (() => void)[] = []; // what a test has to put back when it is over

afterEach(async () => {
  jest.useRealTimers();
  for (const back of undo.splice(0)) back();
  expect(await close()).toEqual([]); // the page writes nothing to the console
});

const FIELD = "What you actually said";
const ONE = "2026-12-16 03:40:24";
const TWO = "2026-12-16 03:39:02";
const THREE = "2026-12-16 03:38:00";
const problem = (code: number, error: string): Response => new Response(JSON.stringify({ ok: false, error }), { status: code });
const entry = (time: string, text: string, more: Partial<Said> = {}): Said => ({ time, app: "Notes", kind: "dictation", heard: text, text, ...more });
const many = (count: number): Said[] =>
  Array.from({ length: count }, (_, index) => entry(`2026-12-${String(16 - Math.floor(index / 60)).padStart(2, "0")} 03:${String(59 - (index % 60)).padStart(2, "0")}:00`, `Number ${index + 1}.`));

/** Three entries: a dictation that came out wrong (with its recording), one that is fine, a command. */
const three = (): Said[] => [
  entry(ONE, "Meet Shivawn at ten.", { heard: "meet shivawn at ten", app: "Mail", seconds: 800 }),
  entry(TWO, "As heard."),
  entry(THREE, "A shorter text.", { kind: "command", heard: "make this shorter", app: "", seconds: 40 }),
];

/** What the server holds of the history now. */
async function kept(server: Server): Promise<History> {
  return (await (await server.fetch(server.base + "api/history?count=500")).json()) as History;
}

/** The player of the page. */
const player = (): HTMLAudioElement => document.querySelector("audio")!;

/** From now on, notes which blob addresses the page makes and which it lets go of. */
function addresses(): { made: string[]; released: string[] } {
  const noted = { made: [] as string[], released: [] as string[] };
  const make = URL.createObjectURL;
  const release = URL.revokeObjectURL;
  URL.createObjectURL = (sound: Blob) => {
    noted.made.push(make.call(URL, sound));
    return noted.made.at(-1)!;
  };
  URL.revokeObjectURL = (address: string) => {
    noted.released.push(address);
    release.call(URL, address);
  };
  undo.push(() => Object.assign(URL, { createObjectURL: make, revokeObjectURL: release }));
  return noted;
}

test("loaded when its tab is first shown: how much there is, the entries newest first, what was heard when it differs", async () => {
  const server = fake({ history: three() });
  const wire = await open(server);
  expect(wire.asked).toEqual(["GET api/state"]);

  await choose("History");
  expect(wire.asked).toContain("GET api/history?count=50");
  expect(all(".count")).toEqual(["3 dictations · 0 corrected · 14 min of recordings kept"]);
  expect(all(".entries li")).toEqual([
    `${ONE} · Mail · dictation Meet Shivawn at ten. Heard: meet shivawn at ten Play Wrong? Delete`,
    `${TWO} · Notes · dictation As heard. Wrong? Delete`, // no recording: no Play
    `${THREE} · command A shorter text. Heard: make this shorter Play Wrong? Delete`,
  ]);
  expect(seen()).toContain("New dictations are added here, without their recordings.");

  server.dictated(entry("2026-12-16 03:41:00", "A new one."));
  await press("Refresh");
  expect(all(".entries li")[0]).toBe("2026-12-16 03:41:00 · Notes · dictation A new one. Wrong? Delete");
  expect(all(".entries li").length).toBe(4);
  expect(all(".count")).toEqual(["4 dictations · 0 corrected · 14 min of recordings kept"]);
  expect(status()).toBe("History reloaded.");
});

test("the counts line: nothing yet, one dictation, seconds and hours of recordings", async () => {
  await open(fake(), "#history");
  expect(all(".count")).toEqual(["No dictations yet."]);
  expect(all(".entries li")).toEqual([]);
  await close();
  await open(fake({ history: [entry(ONE, "Only one.", { seconds: 12.4, correction: "The only one." })] }), "#history");
  expect(all(".count")).toEqual(["1 dictation · 1 corrected · 12 s of recordings kept"]);
  await close();
  await open(fake({ history: [entry(ONE, "A long one.", { seconds: 7500 }), entry(TWO, "Another.")] }), "#history");
  expect(all(".count")).toEqual(["2 dictations · 0 corrected · 2 h 5 min of recordings kept"]);
});

test("the two switches are here as well: Keep history and Keep recordings, the same settings as on the Settings tab", async () => {
  const server = fake({ history_kept: false, history: [entry(ONE, "From before.")] });
  const wire = await open(server, "#history");
  expect(all("legend")).toEqual(["What is kept"]);
  expect([field("Keep history").type, field("Keep history").checked, field("Keep recordings").checked]).toEqual(["checkbox", false, false]);
  expect(seen()).toContain("Keep recordings — the sound of each dictation in the history is kept beside it");
  expect(seen()).toContain("needs Keep history");
  // History is off: the page says so, and still lists what is there.
  expect(seen()).toContain("History is off: new dictations are not being added. What is listed here was kept before.");
  expect(all(".entries li")).toEqual([`${ONE} · Notes · dictation From before. Wrong? Delete`]);

  await tick("Keep history");
  expect(status()).toBe("Saved. Keep history: on.");
  expect(field("Keep history").checked).toBe(true);
  expect(seen()).not.toContain("History is off");
  expect(seen()).toContain("New dictations are added here, without their recordings.");

  await tick("Keep recordings");
  expect(status()).toBe("Saved. Keep recordings: on.");
  expect(field("Keep recordings").checked).toBe(true);
  expect(seen()).toContain("New dictations are added here, each with its recording.");
  expect(wire.asked.filter((one) => one.startsWith("POST"))).toEqual(["POST api/settings", "POST api/settings"]);
  const now = await stateOf(server);
  expect(now.switches.filter((item) => ["history", "keep_audio"].includes(item.key)).map((item) => item.value)).toEqual([true, true]);
  expect((await kept(server)).audio_kept).toBe(true);

  // The Settings tab shows the same, and a change there is seen here.
  await choose("Settings");
  expect([field("Keep history").checked, field("Keep recordings").checked]).toEqual([true, true]);
  await tick("Keep history");
  await choose("History");
  expect([field("Keep history").checked, field("Keep recordings").checked]).toEqual([false, true]);
  expect(seen()).toContain("History is off"); // (recordings are kept only while the history is)
  // The two boxes of one switch are told apart by what describes them.
  const described = [...document.querySelectorAll("input[aria-describedby]")].map((one) => one.getAttribute("aria-describedby")!);
  expect(new Set(described).size).toBe(described.length);
  for (const id of described) expect(document.querySelectorAll(`[id="${id}"]`).length).toBe(1);
});

test("a switch that fails shows Hark's value again", async () => {
  const wire = await open(fake({ history: three() }), "#history");
  wire.instead = problem(500, "Hark could not do that (see its log).");
  await tick("Keep recordings");
  expect(status()).toBe("Problem: Hark could not do that (see its log).");
  expect(field("Keep recordings").checked).toBe(false);
  await tick("Keep recordings");
  expect(status()).toBe("Saved. Keep recordings: on.");
  expect(field("Keep recordings").checked).toBe(true);
});

test("Play fetches the recording and becomes Stop; one recording at a time; its blob address is let go of when it ends or another starts", async () => {
  const wire = await open(fake({ history: three() }), "#history");
  const noted = addresses();
  expect(buttons(entryAt(TWO))).toEqual(["Wrong?", "Delete"]); // no recording, no Play

  await press(`Play ${ONE}`);
  expect(wire.asked.at(-1)).toBe("GET api/audio?id=e1");
  expect(buttons(entryAt(ONE))).toEqual(["Stop", "Wrong?", "Delete"]);
  expect(noted.made.length).toBe(1);
  expect(noted.made[0]).toStartWith("blob:");
  expect(player().getAttribute("src")).toBe(noted.made[0]);
  expect(player().paused).toBe(false);

  await press(`Play ${THREE}`); // another one: the first stops
  expect(wire.asked.at(-1)).toBe("GET api/audio?id=e3");
  expect(buttons(entryAt(ONE))[0]).toBe("Play");
  expect(buttons(entryAt(THREE))[0]).toBe("Stop");
  expect(noted.released).toEqual([noted.made[0]]);
  expect(player().getAttribute("src")).toBe(noted.made[1]);

  player().dispatchEvent(new Event("ended")); // it has played to its end
  await settle();
  expect(buttons(entryAt(THREE))[0]).toBe("Play");
  expect(noted.released).toEqual(noted.made);
  expect(player().hasAttribute("src")).toBe(false);

  await press(`Play ${ONE}`);
  await press(`Stop ${ONE}`); // the same button stops it
  expect(buttons(entryAt(ONE))[0]).toBe("Play");
  expect(player().paused).toBe(true);
  expect(noted.released).toEqual(noted.made);
  expect(wire.asked.filter((one) => one.startsWith("GET api/audio"))).toEqual(["GET api/audio?id=e1", "GET api/audio?id=e3", "GET api/audio?id=e1"]);
  expect(wire.asked.filter((one) => one.startsWith("POST"))).toEqual([]);
});

test("Play pressed again while the recording is still on its way: nothing plays when it arrives", async () => {
  const wire = await open(fake({ history: three() }), "#history");
  const noted = addresses();
  wire.hold();
  button(`Play ${ONE}`)!.click();
  await settle();
  expect(buttons(entryAt(ONE))[0]).toBe("Stop");
  button(`Stop ${ONE}`)!.click();
  wire.release();
  await settle();
  expect(buttons(entryAt(ONE))[0]).toBe("Play");
  expect(noted.made).toEqual([]);
  expect(player().paused).toBe(true);
});

test("a recording that is not there any more, and one that the browser cannot play: said as a problem, and the button reads Play again", async () => {
  const wire = await open(fake({ history: three() }), "#history");
  const noted = addresses();
  wire.instead = problem(404, "There is no recording of that entry.");
  await press(`Play ${ONE}`);
  expect(status()).toBe("Problem: There is no recording of that entry.");
  expect(buttons(entryAt(ONE))[0]).toBe("Play");
  expect(noted.made).toEqual([]);
  expect(wire.asked.at(-1)).toBe("GET api/history?count=50"); // the list is asked for again: it said there was one

  await press(`Play ${ONE}`);
  expect(buttons(entryAt(ONE))[0]).toBe("Stop");
  player().dispatchEvent(new Event("error")); // as when the file is damaged
  await settle();
  expect(status()).toBe("Problem: The browser could not play that recording.");
  expect(buttons(entryAt(ONE))[0]).toBe("Play");
  expect(noted.released).toEqual(noted.made);

  await press("Refresh");
  expect(status()).toBe("History reloaded.");
  player().play = () => Promise.reject(new Error("NotAllowedError")); // as when the browser does not let the page play
  await press(`Play ${THREE}`);
  expect(status()).toBe("Problem: The browser could not play that recording.");
  expect(buttons(entryAt(THREE))[0]).toBe("Play");
  expect(noted.released).toEqual(noted.made);
});

test("Wrong? opens a field with what Hark typed; Save keeps what was really said; Edit changes it; Not wrong after all takes it back", async () => {
  const server = fake({ history: three() });
  const wire = await open(server, "#history");
  await press(`Wrong? ${ONE}`);
  const row = entryAt(ONE);
  expect(field(FIELD, row).tagName).toBe("TEXTAREA");
  expect(field(FIELD, row).value).toBe("Meet Shivawn at ten.");
  expect(document.activeElement === field(FIELD, row)).toBe(true);
  expect(buttons(row)).toEqual(["(Save)", "Cancel", "Play", "Delete"]); // nothing to save yet
  await type(FIELD, "  Meet Shivawn at ten. ", row);
  expect(buttons(row)[0]).toBe("(Save)"); // still the same text
  await type(FIELD, "   ", row);
  expect(buttons(row)[0]).toBe("(Save)"); // and nothing is no correction
  await type(FIELD, "Meet Siobhan at ten.", row);
  expect(buttons(row)[0]).toBe("Save");
  expect(wire.asked.filter((one) => one.startsWith("POST"))).toEqual([]);

  await press(`Save ${ONE}`);
  expect(wire.asked.filter((one) => one.startsWith("POST"))).toEqual(["POST api/history"]);
  expect(status()).toBe("Saved what you said.");
  expect(all(".said")).toEqual(["You said: Meet Siobhan at ten."]);
  expect(row.querySelector(".said strong")!.textContent).toBe("You said:");
  expect(row.querySelector("textarea")).toBeNull();
  expect(buttons(row)).toEqual(["Play", "Edit", "Not wrong after all", "Delete"]);
  expect(document.activeElement === button(`Edit ${ONE}`)!).toBe(true);
  expect(all(".count")).toEqual(["3 dictations · 1 corrected · 14 min of recordings kept"]);
  expect((await kept(server)).entries.map((one) => one.correction)).toEqual(["Meet Siobhan at ten.", "", ""]);

  await press(`Edit ${ONE}`); // the field again, with the correction
  expect(field(FIELD, row).value).toBe("Meet Siobhan at ten.");
  expect(buttons(row)).toEqual(["(Save)", "Cancel", "Play", "Delete"]);
  await type(FIELD, "Meet Siobhan at ten,\nnot at nine.", row); // a correction may have several lines
  await press(`Save ${ONE}`);
  expect(row.querySelector(".said")!.textContent).toBe("You said: Meet Siobhan at ten,\nnot at nine.");
  expect((await kept(server)).entries[0].correction).toBe("Meet Siobhan at ten,\nnot at nine.");

  await press(`Edit ${ONE}`); // Cancel leaves it as it is
  await type(FIELD, "Something else.", row);
  await press(`Cancel ${ONE}`);
  expect(row.querySelector("textarea")).toBeNull();
  expect(document.activeElement === button(`Edit ${ONE}`)!).toBe(true);
  expect((await kept(server)).entries[0].correction).toBe("Meet Siobhan at ten,\nnot at nine.");
  await press(`Edit ${ONE}`);
  expect(field(FIELD, row).value).toBe("Meet Siobhan at ten,\nnot at nine."); // (and what was typed before Cancel is gone)
  await press(`Cancel ${ONE}`);

  await press(`Not wrong after all ${ONE}`);
  expect(status()).toBe("Took the correction back.");
  expect(all(".said")).toEqual([]);
  expect(buttons(row)).toEqual(["Play", "Wrong?", "Delete"]);
  expect(document.activeElement === button(`Wrong? ${ONE}`)!).toBe(true);
  expect(all(".count")).toEqual(["3 dictations · 0 corrected · 14 min of recordings kept"]);
  expect((await kept(server)).corrected).toBe(0);
  expect(wire.asked.filter((one) => one.startsWith("POST")).length).toBe(3);
});

test("for a command, the field starts with the instruction that was heard", async () => {
  const server = fake({ history: three() });
  await open(server, "#history");
  await press(`Wrong? ${THREE}`);
  expect(field(FIELD, entryAt(THREE)).value).toBe("make this shorter");
  await type(FIELD, "make this sharper", entryAt(THREE));
  await press(`Save ${THREE}`);
  expect(entryAt(THREE).querySelector(".said")!.textContent).toBe("You said: make this sharper");
  expect((await kept(server)).entries[2].correction).toBe("make this sharper");
});

test("Delete asks once, in place: the second click deletes the entry with its recording and its correction", async () => {
  const server = fake({ history: three().map((one) => (one.time === ONE ? { ...one, correction: "Meet Siobhan at ten." } : one)) });
  const wire = await open(server, "#history");
  expect(all(".count")).toEqual(["3 dictations · 1 corrected · 14 min of recordings kept"]);
  await press(`Delete ${ONE}`);
  expect(buttons(entryAt(ONE))).toEqual(["Play", "Edit", "Not wrong after all", "Really delete?"]);
  expect(buttons(entryAt(TWO))).toEqual(["Wrong?", "Delete"]); // only that one asks
  expect(wire.asked.filter((one) => one.startsWith("POST"))).toEqual([]);
  expect(all(".entries li").length).toBe(3);

  await press(`Really delete? ${ONE}`);
  expect(wire.asked.filter((one) => one.startsWith("POST"))).toEqual(["POST api/history"]);
  expect(status()).toBe("Deleted the entry and its recording.");
  expect(all(".when")).toEqual([`${TWO} · Notes · dictation`, `${THREE} · command`]);
  expect(all(".count")).toEqual(["2 dictations · 0 corrected · 40 s of recordings kept"]);
  const now = await kept(server);
  expect([now.total, now.corrected, now.audio_seconds]).toEqual([2, 0, 40]);
  expect((await server.fetch(server.base + "api/audio?id=e1")).status).toBe(404);

  // Delete on one entry, then on another: the question moves, and nothing is deleted.
  await press(`Delete ${TWO}`);
  await press(`Delete ${THREE}`);
  expect(buttons(entryAt(TWO))).toEqual(["Wrong?", "Delete"]);
  expect(buttons(entryAt(THREE)).at(-1)).toBe("Really delete?");
  expect((await kept(server)).total).toBe(2);
});

test("no delete when the second click does not come: after a few seconds the button reads Delete again", async () => {
  const server = fake({ history: three() });
  const wire = await open(server, "#history");
  jest.useFakeTimers();
  button(`Delete ${TWO}`)!.click();
  jest.advanceTimersByTime(3000);
  for (let turn = 0; turn < 10; turn += 1) await Promise.resolve(); // (the page shows what changed; no timer is needed for that)
  expect(buttons(entryAt(TWO))).toEqual(["Wrong?", "Really delete?"]); // still asking
  jest.advanceTimersByTime(1500);
  jest.useRealTimers();
  await settle();
  expect(buttons(entryAt(TWO))).toEqual(["Wrong?", "Delete"]);
  await press(`Delete ${TWO}`); // a click now is a first click again
  expect(buttons(entryAt(TWO))).toEqual(["Wrong?", "Really delete?"]);
  expect(wire.asked.filter((one) => one.startsWith("POST"))).toEqual([]);
  expect((await kept(server)).total).toBe(3);
});

test("after a correction, the terms Hark suggests are offered under the status line, and one click adds one to the dictionary", async () => {
  const server = fake({ dictionary: ["Anthropic"], history: [entry(ONE, "Meet Shivawn at ten about cube control version two.")] });
  const wire = await open(server, "#history");
  expect(all(".offers button")).toEqual([]);
  await press(`Wrong? ${ONE}`);
  await type(FIELD, "Meet Siobhan at ten about kubectl v2 at Anthropic.");
  await press(`Save ${ONE}`);
  expect(status()).toBe("Saved what you said.");
  const offers = (): string[] => [...document.querySelectorAll(".offers button")].map((one) => one.textContent!.trim());
  expect(offers()).toEqual(["Add “Siobhan” to the dictionary", "Add “v2” to the dictionary"]); // (“Anthropic” is in it already)

  await press("Add “Siobhan” to the dictionary");
  expect(wire.asked.filter((one) => one.startsWith("POST"))).toEqual(["POST api/history", "POST api/dictionary"]);
  expect(status()).toBe("Added “Siobhan”.");
  expect(offers()).toEqual(["Add “v2” to the dictionary"]); // the other one is still offered
  expect((await stateOf(server)).dictionary).toEqual(["Anthropic", "Siobhan"]);
  expect(all(".said")).toEqual(["You said: Meet Siobhan at ten about kubectl v2 at Anthropic."]); // the list is as it was

  await choose("Dictionary"); // the offer belongs to the status line: it goes when another section is chosen
  expect(offers()).toEqual([]);
  expect(all(".term")).toEqual(["Anthropic", "Siobhan"]);
  await choose("History");
  expect(offers()).toEqual([]);

  // A correction without such terms offers nothing, and takes the offers before it away.
  await press(`Edit ${ONE}`);
  await type(FIELD, "Meet Siobhan at ten about kubectl v3.");
  await press(`Save ${ONE}`);
  expect(offers()).toEqual(["Add “v3” to the dictionary"]);
  await press(`Edit ${ONE}`);
  await type(FIELD, "Meet her at ten.");
  await press(`Save ${ONE}`);
  expect(offers()).toEqual([]);
});

test("a suggestion that cannot be added: Hark's sentence, and the offer stays", async () => {
  const wire = await open(fake({ history: [entry(ONE, "Meet Shivawn.")] }), "#history");
  await press(`Wrong? ${ONE}`);
  await type(FIELD, "Meet Siobhan.");
  await press(`Save ${ONE}`);
  wire.instead = problem(500, "The dictionary file could not be changed (it is read-only).");
  await press("Add “Siobhan” to the dictionary");
  expect(status()).toBe("Problem: The dictionary file could not be changed (it is read-only).");
  expect(button("Add “Siobhan” to the dictionary")).toBeDefined();
  await press("Add “Siobhan” to the dictionary");
  expect(status()).toBe("Added “Siobhan”.");
  expect(button("Add “Siobhan” to the dictionary")).toBeUndefined();
});

test("Show more: fifty more each time, while there are more than shown", async () => {
  const server = fake({ history: many(120) });
  const wire = await open(server, "#history");
  expect(all(".count")).toEqual(["120 dictations · 0 corrected"]);
  expect(all(".entries li").length).toBe(50);
  await press("Show more");
  expect(wire.asked.at(-1)).toBe("GET api/history?count=100");
  expect(all(".entries li").length).toBe(100);

  // A change is answered with as many entries as are shown.
  const last = panel().querySelectorAll(".entries li")[99].querySelector(".when")!.textContent!.slice(0, 19);
  await press(`Wrong? ${last}`);
  await type(FIELD, "Number one hundred.");
  await press(`Save ${last}`);
  expect(all(".entries li").length).toBe(100);
  expect(all(".said")).toEqual(["You said: Number one hundred."]);

  await press("Show more");
  expect(wire.asked.at(-1)).toBe("GET api/history?count=150");
  expect(all(".entries li").length).toBe(120);
  expect(button("Show more")).toBeUndefined(); // that is all there is
  expect(all(".said")).toEqual(["You said: Number one hundred."]);
});

test("Show more: up to five hundred entries", async () => {
  const wire = await open(fake({ history: many(520) }), "#history");
  for (let shown = 100; shown <= 500; shown += 50) {
    await press("Show more");
    expect(wire.asked.at(-1)).toBe(`GET api/history?count=${shown}`);
  }
  expect(all(".entries li").length).toBe(500);
  expect(all(".count")).toEqual(["520 dictations · 0 corrected"]);
  expect(button("Show more")).toBeUndefined();
});

test("a correction that Hark refuses: its sentence is shown, and the field stays as it was", async () => {
  const server = fake({ history: three() });
  const wire = await open(server, "#history");
  await press(`Wrong? ${ONE}`);
  const long = "word ".repeat(1100) + "THE END"; // more than Hark takes
  await type(FIELD, long);
  await press(`Save ${ONE}`);
  expect(status()).toBe("Problem: A correction can be at most 5000 characters.");
  expect(document.querySelector('[role="status"]')!.classList.contains("error")).toBe(true);
  expect(field(FIELD).value).toBe(long);
  expect(all(".said")).toEqual([]);
  expect((await kept(server)).corrected).toBe(0);

  await type(FIELD, "Meet Siobhan at ten.");
  wire.instead = problem(503, "Hark is busy right now: try again in a moment.");
  await press(`Save ${ONE}`);
  expect(status()).toBe("Problem: Hark is busy right now: try again in a moment.");
  expect(field(FIELD).value).toBe("Meet Siobhan at ten.");
  expect(buttons(entryAt(ONE))).toEqual(["Save", "Cancel", "Play", "Delete"]); // and it can be tried again
  await press(`Save ${ONE}`);
  expect(status()).toBe("Saved what you said.");
  expect(all(".said")).toEqual(["You said: Meet Siobhan at ten."]);
});

test("an entry that is gone when its change arrives: Hark's sentence, and the list shows what is really there — and, after it, the entry while its field is open", async () => {
  const server = fake({ history: three() });
  await open(server, "#history");
  await press(`Wrong? ${TWO}`);
  await type(FIELD, "As I said.");
  // (deleted behind the page's back; the stand-in then gives out a new token, so the page's is an old one)
  const { token } = await stateOf(server);
  await server.fetch(server.base + "api/history", { method: "POST", headers: { "Content-Type": "application/json", "X-Hark-Token": token }, body: JSON.stringify({ action: "delete", id: "e2" }) });
  await press(`Save ${TWO}`);
  expect(status()).toBe("Problem: This page is out of date: load it again.");
  expect(all(".count")).toEqual(["2 dictations · 0 corrected · 14 min of recordings kept"]);
  // The entry is not in the list any more; it stands after it while its field is open, so that what was typed is not lost.
  expect(all(".when")).toEqual([`${ONE} · Mail · dictation`, `${THREE} · command`, `${TWO} · Notes · dictation`]);
  expect(field(FIELD).value).toBe("As I said.");
  await press(`Save ${TWO}`);
  expect(status()).toBe("Problem: The history has no such entry (any more).");
  expect(field(FIELD).value).toBe("As I said.");
  await press(`Cancel ${TWO}`);
  expect(all(".when")).toEqual([`${ONE} · Mail · dictation`, `${THREE} · command`]);
});

test("when Hark cannot be reached, what was typed as a correction is still there, and its controls are switched off", async () => {
  const wire = await open(fake({ history: three() }), "#history");
  await press(`Wrong? ${ONE}`);
  await type(FIELD, "Meet Siobhan at ten.");
  wire.cut = true;
  await press(`Save ${ONE}`);
  expect(document.querySelector('[role="alert"]')!.textContent).toContain("no longer connected");
  expect(field(FIELD).value).toBe("Meet Siobhan at ten.");
  expect(buttons(entryAt(ONE))).toEqual(["(Save)", "Cancel", "(Play)", "(Delete)"]);
  expect(button("Refresh")!.disabled).toBe(true);
  wire.cut = false;
  await press("Try again");
  await press(`Save ${ONE}`);
  expect(all(".said")).toEqual(["You said: Meet Siobhan at ten."]);
});

test("an open correction field keeps its text when the list is loaded again: coming back to the window, Refresh, another change, another tab", async () => {
  const server = fake({ history: three() });
  await open(server, "#history");
  await press(`Wrong? ${TWO}`);
  await type(FIELD, "As I really sa");
  const box = field(FIELD);

  server.dictated(entry("2026-12-16 03:41:00", "A new one.")); // in another app; then back to the browser
  await focus();
  expect(all(".entries li").length).toBe(4);
  expect(all(".when")[0]).toStartWith("2026-12-16 03:41:00");
  expect(field(FIELD, entryAt(TWO)) === box).toBe(true); // the very same box…
  expect(box.value).toBe("As I really sa"); // …with its text…
  expect(document.activeElement === box).toBe(true); // …and the cursor still in it

  await press("Refresh");
  expect([field(FIELD, entryAt(TWO)) === box, box.value]).toEqual([true, "As I really sa"]);

  await press(`Wrong? ${ONE}`); // another entry is corrected meanwhile
  await type(FIELD, "Meet Siobhan at ten.", entryAt(ONE));
  await press(`Save ${ONE}`);
  expect(all(".said")).toEqual(["You said: Meet Siobhan at ten."]);
  expect([field(FIELD, entryAt(TWO)) === box, box.value]).toEqual([true, "As I really sa"]);

  await tick("Keep recordings"); // a switch
  await press(`Delete ${THREE}`); // an entry deleted
  await press(`Really delete? ${THREE}`);
  expect(all(".entries li").length).toBe(3);
  expect([field(FIELD, entryAt(TWO)) === box, box.value]).toEqual([true, "As I really sa"]);

  await choose("Dictionary");
  await choose("History");
  expect([field(FIELD, entryAt(TWO)) === box, box.value]).toEqual([true, "As I really sa"]);

  await type(FIELD, "As I really said.", entryAt(TWO)); // and it can still be saved
  await press(`Save ${TWO}`);
  expect((await kept(server)).entries.find((one) => one.id === "e2")!.correction).toBe("As I really said.");
});

test("while a change is under way its controls are switched off; what is typed meanwhile stays in the field", async () => {
  const server = fake({ history: three().map((one) => (one.time === THREE ? { ...one, correction: "make this sharper" } : one)) });
  const wire = await open(server, "#history");
  await press(`Wrong? ${ONE}`);
  await type(FIELD, "Meet Siobhan at ten.");
  wire.hold(); // Hark takes a moment to answer
  button(`Save ${ONE}`)!.click();
  await settle();
  expect(buttons(entryAt(ONE))).toEqual(["(Save)", "Cancel", "Play", "(Delete)"]);
  expect(buttons(entryAt(THREE))).toEqual(["Play", "Edit", "(Not wrong after all)", "(Delete)"]);
  expect([button("Refresh")!.disabled, field("Keep history").closest("fieldset")!.disabled]).toEqual([true, true]);
  field(FIELD).closest("form")!.requestSubmit(); // no second one is sent
  await type(FIELD, "Meet Siobhan at ten, I said."); // the user goes on typing
  await focus(); // and no reload while it is under way
  expect(wire.asked.slice(2)).toEqual(["POST api/history"]);
  wire.release();
  await settle();
  expect(status()).toBe("Saved what you said.");
  expect(all(".said")).toEqual(["You said: Meet Siobhan at ten.", "You said: make this sharper"]);
  expect(field(FIELD).value).toBe("Meet Siobhan at ten, I said."); // the field is still open, with what was typed
  expect(buttons(entryAt(ONE))).toEqual(["Save", "Cancel", "Play", "Delete"]);
});

test("a list that was asked for before a change does not bring the old list back when it arrives after it", async () => {
  const server = fake({ history: three() });
  const wire = await open(server, "#history");
  const old = await server.fetch(server.base + "api/history?count=50"); // the answer that is on its way
  let arrive = (_: Response): void => {};
  const original = globalThis.fetch;
  let first = true;
  globalThis.fetch = ((input: string, init?: RequestInit) => {
    if (!first || !String(input).includes("api/history?")) return original(input, init);
    first = false;
    return new Promise<Response>((done) => (arrive = done));
  }) as typeof fetch;
  button("Refresh")!.click();
  await settle();
  await press(`Delete ${TWO}`);
  await press(`Really delete? ${TWO}`);
  expect(all(".entries li").length).toBe(2);
  arrive(old);
  await settle();
  expect(all(".entries li").length).toBe(2);
  expect(all(".count")).toEqual(["2 dictations · 0 corrected · 14 min of recordings kept"]);
  expect(wire.asked.filter((one) => one.startsWith("POST"))).toEqual(["POST api/history"]);
});

test("an entry that new dictations push off the end of the list keeps its open field, and one that is playing keeps its Stop button", async () => {
  const server = fake({ history: many(50).map((one, index) => (index === 48 ? { ...one, seconds: 40 } : one)) });
  await open(server, "#history");
  const [playing, last] = all(".when")
    .slice(48)
    .map((when) => when.slice(0, 19)); // the two oldest that are listed
  await press(`Wrong? ${last}`);
  await type(FIELD, "Number fifty, as I said it.");
  const box = field(FIELD);
  await press(`Play ${playing}`);

  server.dictated(entry("2026-12-16 04:10:00", "A new one.")); // two dictations elsewhere — one of them, perhaps, into this very field
  server.dictated(entry("2026-12-16 04:11:00", "And another."));
  await focus();
  expect(all(".count")).toEqual(["52 dictations · 0 corrected · 40 s of recordings kept"]);
  expect(all(".when").slice(0, 2)).toEqual(["2026-12-16 04:11:00 · Notes · dictation", "2026-12-16 04:10:00 · Notes · dictation"]);
  expect(all(".entries li").length).toBe(52); // the newest fifty — and after them the two that are in use
  expect([field(FIELD, entryAt(last)) === box, box.value]).toEqual([true, "Number fifty, as I said it."]);
  expect(buttons(entryAt(playing))[0]).toBe("Stop");
  expect(button("Show more")).toBeDefined();

  await press(`Stop ${playing}`);
  expect(all(".entries li").length).toBe(51); // nothing holds that one any more
  await press(`Save ${last}`);
  expect(status()).toBe("Saved what you said.");
  expect((await kept(server)).entries.find((one) => one.id === "e50")!.correction).toBe("Number fifty, as I said it.");
  expect(all(".entries li").length).toBe(50);
  expect(all("textarea")).toEqual([]);
});

test("when Hark cannot be reached, the status line above the list says so as well, and Play is switched off — a recording that is playing can still be stopped", async () => {
  const wire = await open(fake({ history: three() }), "#history");
  await press(`Play ${THREE}`);
  wire.cut = true;
  await press("Refresh");
  expect(status()).toBe("Problem: Hark’s settings page is no longer connected: choose Settings… in Hark’s menu to open it again. What you typed is still here, to copy.");
  expect(document.querySelector('[role="alert"]')!.textContent).toContain("no longer connected"); // the notice is there as before
  expect(buttons(entryAt(ONE))).toEqual(["(Play)", "Wrong?", "(Delete)"]);
  expect(buttons(entryAt(THREE))[0]).toBe("Stop");
  await press(`Stop ${THREE}`);
  expect(buttons(entryAt(THREE))[0]).toBe("(Play)");

  wire.cut = false;
  await press("Try again");
  expect(status()).toBe("");
  expect(buttons(entryAt(ONE))).toEqual(["Play", "Wrong?", "Delete"]);
});

test("a correction longer than Hark takes: a line under the field says so; the field is one that a browser does not keep", async () => {
  await open(fake({ history: three() }), "#history");
  await press(`Wrong? ${ONE}`);
  expect(field(FIELD).getAttribute("autocomplete")).toBe("off");
  expect(all(".entries .hint")).toEqual([]);
  await type(FIELD, "x".repeat(4999) + "😀 \n"); // 5,000 characters as Hark counts them: the spaces at the ends do not count, and 😀 is one
  expect(all(".entries .hint")).toEqual([]);
  await type(FIELD, "x".repeat(5001));
  expect(all(".entries .hint")).toEqual(["A correction can be at most 5,000 characters; this has 5,001."]);
  expect(field(FIELD).value.length).toBe(5001); // nothing is cut
});

test("Show more has an end: beyond five hundred entries a line says how many are shown", async () => {
  await open(fake({ history: many(520) }), "#history");
  expect(seen()).not.toContain("are shown");
  for (let shown = 100; shown <= 500; shown += 50) await press("Show more");
  expect(button("Show more")).toBeUndefined();
  expect(seen()).toContain("The newest 500 of 520 are shown. The older ones come into view as newer ones are deleted.");
});

test("a double click on Delete is one click: it asks, and deletes nothing", async () => {
  const server = fake({ history: three() });
  const wire = await open(server, "#history");
  const click = (count: number): boolean => button(`${count > 1 ? "Really delete?" : "Delete"} ${TWO}`)!.dispatchEvent(new MouseEvent("click", { bubbles: true, detail: count }));
  click(1);
  await settle();
  click(2); // the second half of the double click lands on “Really delete?”
  await settle();
  expect(buttons(entryAt(TWO))).toEqual(["Wrong?", "Really delete?"]);
  expect(wire.asked.filter((one) => one.startsWith("POST"))).toEqual([]);
  expect((await kept(server)).total).toBe(3);

  const now = Date.now; // … but the same click a while later is an answer
  Date.now = () => now() + 600;
  undo.push(() => (Date.now = now));
  click(2);
  await settle();
  expect(status()).toBe("Deleted the entry.");
  expect((await kept(server)).total).toBe(2);
});

test("Not wrong after all is one click, and Hark keeps nothing of the correction: Wrong? starts from it again, and it can be saved as it is", async () => {
  const server = fake({ history: three().map((one) => (one.time === ONE ? { ...one, correction: "Meet Siobhan at ten, in the long room." } : one)) });
  await open(server, "#history");
  await press(`Not wrong after all ${ONE}`);
  expect(status()).toBe("Took the correction back.");
  expect((await kept(server)).corrected).toBe(0);
  await press(`Wrong? ${ONE}`);
  expect(field(FIELD).value).toBe("Meet Siobhan at ten, in the long room.");
  await press(`Save ${ONE}`); // (not switched off: Hark does not have it)
  expect(all(".said")).toEqual(["You said: Meet Siobhan at ten, in the long room."]);
  expect((await kept(server)).corrected).toBe(1);
  await press(`Wrong? ${TWO}`); // an entry that never had one starts from what Hark typed, as before
  expect(field(FIELD).value).toBe("As heard.");
  expect(button(`Save ${TWO}`)!.disabled).toBe(true);
});

test("a history that cannot be loaded: the line beside Refresh says so instead of “Loading…”, and Refresh tries again", async () => {
  const wire = await open(fake({ history: three() }));
  wire.instead = problem(500, "The history could not be read (Permission denied).");
  await choose("History");
  expect(all(".count")).toEqual(["The history could not be loaded."]);
  expect(status()).toBe("Problem: The history could not be read (Permission denied).");
  await press("Refresh");
  expect(all(".count")).toEqual(["3 dictations · 0 corrected · 14 min of recordings kept"]);
  expect(status()).toBe("History reloaded.");
});

test("recordings without entries (the history file was removed by hand, the folder of recordings was not): the counts line does not say that there is nothing", async () => {
  const wire = await open(fake());
  wire.instead = new Response(JSON.stringify({ kept: true, audio_kept: true, total: 0, corrected: 0, audio_seconds: 840, entries: [] }), { status: 200 });
  await choose("History");
  expect(all(".count")).toEqual(["No dictations listed · 14 min of recordings kept"]);
  expect(seen()).toContain("These recordings have no entry here. They are in Hark’s folder, under “kept”.");
});
