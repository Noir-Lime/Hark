// The whole thing, joined: the real server (settings_web.py, started by test_settings.py --serve with
// its files in a temporary folder, and --sample for a history to begin with) and the page as it ships, opened in the stand-in browser at the
// server's address and used the way a user uses it. After every step the page is looked at, and so
// are the files in the folder — they are what Hark reads from the next dictation on.
//
// Needs Hark's Python: HARK_PYTHON, or the one in Hark's own environment. Without one the tests are skipped.

import { afterAll, beforeAll, expect, test } from "bun:test";
import { appendFileSync, existsSync, mkdtempSync, readdirSync, readFileSync, rmSync, statSync } from "node:fs";
import { tmpdir } from "node:os";
import { join } from "node:path";
import type { Server } from "./fake";
import { all, button, buttons, choose, close, DIST, entryAt, field, has, open, panel, press, seen, status, tabs, tick, type } from "./page";

const HARK = new URL("../../", import.meta.url).pathname; // the folder with hark.py
const PYTHON = [process.env.HARK_PYTHON ?? "", join(HARK, ".venv/bin/python"), join(HARK, "../venv/bin/python")].find((path) => path && existsSync(path));
const TABS = ["Dictionary", "Replacements", "Snippets", "Settings", "History"];

let folder = "";
let hark: ReturnType<typeof Bun.spawn> | null = null;
let server: Server;

/** The folder's config file, read the way Hark reads it. */
function config(): Record<string, any> {
  const read = Bun.spawnSync([PYTHON!, "-c", "import json, sys, tomllib; print(json.dumps(tomllib.load(open(sys.argv[1], 'rb'))))", join(folder, "config.toml")]);
  return JSON.parse(read.stdout.toString());
}

/** The lines of one of the folder's files of JSON lines (history.jsonl, corrections.jsonl). */
function lines(name: string): Record<string, unknown>[] {
  return readFileSync(join(folder, name), "utf8")
    .split("\n")
    .filter(Boolean)
    .map((line) => JSON.parse(line));
}

/** The folder's dictionary: its terms, without the comment lines. */
function dictionary(): string[] {
  return readFileSync(join(folder, "dictionary.txt"), "utf8")
    .split("\n")
    .filter((line) => line && !line.startsWith("#"));
}

beforeAll(async () => {
  if (!PYTHON) return;
  folder = mkdtempSync(join(tmpdir(), "hark-settings-e2e-"));
  hark = Bun.spawn([PYTHON, join(HARK, "test_settings.py"), "--serve", folder, "--sample"], { stdin: "pipe", stdout: "pipe", stderr: "ignore" });
  let line = ""; // the first line it prints says where the page is
  const reader = (hark.stdout as ReadableStream<Uint8Array>).getReader();
  while (!line.includes("\n")) {
    const { done, value } = await reader.read();
    if (done) throw new Error("the server did not start");
    line += new TextDecoder().decode(value);
  }
  reader.releaseLock();
  server = { base: JSON.parse(line).address, fetch: (input, init) => Bun.fetch(input as string, init) };
});

afterAll(async () => {
  await close();
  if (hark) {
    const stdin = hark.stdin as { end: () => void };
    stdin.end(); // it serves until its standard input closes
    const ended = await Promise.race([hark.exited, new Promise((done) => setTimeout(() => done("late"), 3000))]);
    if (ended === "late") hark.kill();
  }
  if (folder) rmSync(folder, { recursive: true, force: true });
});

test.skipIf(!PYTHON)("the server serves the page as it was built, in kinds a browser accepts", async () => {
  expect(server.base).toMatch(/^http:\/\/127\.0\.0\.1:\d+\/[\w-]{40,}\/$/);
  const kinds: Record<string, string> = { html: "text/html; charset=utf-8", js: "text/javascript; charset=utf-8", css: "text/css; charset=utf-8" };
  for (const name of readdirSync(DIST)) {
    const answer = await server.fetch(server.base + (name === "index.html" ? "" : name));
    expect(answer.status).toBe(200);
    expect(answer.headers.get("content-type")).toBe(kinds[name.split(".").pop()!]);
    expect(answer.headers.get("content-security-policy")).toContain("script-src 'self'");
    expect(Buffer.from(await answer.arrayBuffer()).equals(readFileSync(join(DIST, name)))).toBe(true); // so the page opened below is the page served
  }
});

test.skipIf(!PYTHON)("the page opens with the folder's settings, and every tab shows its section", async () => {
  await open(server);
  expect(document.querySelector("h1")!.textContent).toBe("Hark settings");
  expect(all(".count")).toEqual(["No terms yet."]);
  for (const name of TABS) {
    await choose(name);
    expect(tabs()).toEqual(TABS.map((tab) => (tab === name ? tab + "*" : tab)));
    expect(location.hash).toBe("#" + name.toLowerCase());
    expect(status()).toBe(""); // nothing was refused
  }
  await choose("Dictionary");
});

test.skipIf(!PYTHON)("dictionary: three terms, one of them twice, one removed — on the page and in dictionary.txt", async () => {
  for (const term of ["Siobhan", "Claude Code", "<b>x</b>"]) {
    await type("Add a term", term);
    await press("Add");
    expect(status()).toBe(`Added “${term}”.`);
    expect(field("Add a term").value).toBe("");
  }
  expect(all(".term")).toEqual(["<b>x</b>", "Claude Code", "Siobhan"]); // sorted; the first one as text…
  expect(panel().querySelector("b")).toBeNull(); // …not as markup
  expect(dictionary()).toEqual(["Siobhan", "Claude Code", "<b>x</b>"]);

  await type("Add a term", "Siobhan");
  await press("Add");
  expect(status()).toBe("“Siobhan” is already in the dictionary.");
  await type("Add a term", "siobhan");
  await press("Add");
  expect(status()).toBe("“siobhan” is already in the dictionary, as “Siobhan”.");
  expect(all(".count")).toEqual(["3 terms"]);
  expect(dictionary()).toEqual(["Siobhan", "Claude Code", "<b>x</b>"]);

  await press("Remove <b>x</b>");
  expect(status()).toBe("Removed “<b>x</b>”.");
  expect(all(".term")).toEqual(["Claude Code", "Siobhan"]);
  expect(dictionary()).toEqual(["Siobhan", "Claude Code"]);
  expect(readFileSync(join(folder, "dictionary.txt"), "utf8")).toStartWith("# "); // the file's comment line is still there
});

test.skipIf(!PYTHON)("a replacement and a snippet: added, edited, removed — on the page and in config.toml", async () => {
  const before = readFileSync(join(folder, "config.toml"), "utf8");
  const others = JSON.stringify({ ...config(), replacements: 0, snippets: 0 });

  await choose("Replacements");
  await type("When Hark writes", "cloud code");
  await type("Replace with", "Claude Code");
  await press("Add");
  expect(status()).toBe("Added “cloud code” → “Claude Code”.");
  expect(all("li .term")).toEqual(["cloud code"]);
  expect(config().replacements).toEqual({ "cloud code": "Claude Code" });

  const address = '12 "Elm" Street\nC:\\Flat 2\nDublin';
  await choose("Snippets");
  await type("When you say", "my address");
  await type("Hark types", address);
  await press("Add");
  expect(status()).toBe("Added the snippet “my address”.");
  expect(panel().querySelector("li .text")!.textContent).toBe(address);
  expect(config().snippets).toEqual({ "my address": address });

  await press("Edit my address");
  expect(field("Hark types").value).toBe(address);
  await type("Hark types", address + "\nIreland");
  await press("Change");
  expect(status()).toBe("Changed the snippet “my address”.");
  expect(all(".count")).toEqual(["1 snippet"]);
  expect(config().snippets).toEqual({ "my address": address + "\nIreland" });
  expect(config().replacements).toEqual({ "cloud code": "Claude Code" });

  // The same cue in other capitals changes the snippet that is there; Edit and another phrase renames it.
  await type("When you say", "My  Address");
  expect(button("Change")).toBeDefined();
  await type("Hark types", "  1 Main Street \n");
  await press("Change");
  expect(status()).toBe("Changed the snippet “my address”.");
  expect(config().snippets).toEqual({ "my address": "1 Main Street" });
  await press("Edit my address");
  await type("When you say", "home address");
  await press("Change");
  expect(status()).toBe("Added the snippet “home address”. Removed the snippet “my address”.");
  expect(all("li .term")).toEqual(["home address"]);
  expect(config().snippets).toEqual({ "home address": "1 Main Street" });

  await press("Remove home address");
  expect(status()).toBe("Removed the snippet “home address”.");
  expect(all("li")).toEqual([]);
  await choose("Replacements");
  await press("Remove cloud code");
  expect(status()).toBe("Removed “cloud code”.");
  expect(all("li")).toEqual([]);
  expect(config().snippets).toEqual({});
  expect(config().replacements).toEqual({});
  expect(JSON.stringify({ ...config(), replacements: 0, snippets: 0 })).toBe(others); // nothing else in the file changed its meaning…
  expect(readFileSync(join(folder, "config.toml"), "utf8")).toBe(before); // …and with both gone again, not one byte
});

test.skipIf(!PYTHON)("settings: a choice and two switches — on the page and in config.toml", async () => {
  await choose("Settings");
  expect(all("legend")).toEqual(["Clean-up", "Style", "Insertion", "On or off"]);
  expect(field("Light").checked).toBe(true);
  expect(field("Sounds").checked).toBe(true);
  expect(field("End with a space").checked).toBe(true);

  await tick("Medium");
  expect(status()).toBe("Clean-up is now Medium.");
  expect(field("Medium").checked).toBe(true);
  expect(config().cleanup).toBe("medium");

  await tick("Sounds");
  expect(status()).toBe("Sounds is now off.");
  expect(field("Sounds").checked).toBe(false);
  expect(config().sounds).toBe(false);

  await tick("End with a space");
  expect(status()).toBe("End with a space is now off.");
  expect(config().trailing_space).toBe(false);
  await tick("End with a space");
  expect(status()).toBe("End with a space is now on.");
  expect(config().trailing_space).toBe(true);
  expect(config().cleanup).toBe("medium");
});

const FIELD = "What you actually said";
const WHEN = /^\d{4}-\d\d-\d\d \d\d:\d\d:\d\d$/;
// What --sample left in the folder: three entries as Hark writes them now (test_settings.py: SAMPLE), the newest with its recording.
const NOTES = { id: "20261216-093000-a1b2c3", time: "2026-12-16 09:30:00", app: "Notes", kind: "dictation", heard: "um can you send shavon the q3 numbers", text: "Can you send Shavon the Q3 numbers?" };
const ASKED = { id: "20261216-092000-d4e5f6", time: "2026-12-16 09:20:00", app: "Mail", kind: "command", heard: "make this more formal", text: "Dear all,\nthank you for coming yesterday." };
const SLACK = { id: "20261216-091500-0789ab", time: "2026-12-16 09:15:00", app: "Slack", kind: "dictation", heard: "sounds good see you tomorrow", text: "sounds good, see you tomorrow" };
const SOUND = NOTES.id + ".wav"; // the recording, in kept/
// Two lines as Hark wrote them before entries had ids, added by the first history test.
const OLD = "2026-12-16 10:40:24";
const MAIL = "2026-12-16 10:41:02";

/** One of the folder's files, as bytes. */
function bytes(name: string): Buffer {
  return readFileSync(join(folder, name));
}

/** The recordings that are kept: the names in the folder's kept/. */
function kept(): string[] {
  return existsSync(join(folder, "kept")) ? readdirSync(join(folder, "kept")).sort() : [];
}

/** Who may read one of the folder's files: "600" is its owner alone. */
function mode(name: string): string {
  return (statSync(join(folder, name)).mode & 0o777).toString(8);
}

test.skipIf(!PYTHON)("history, as --sample left it: three entries with ids and one recording, listed while history is off; the two switches; older lines", async () => {
  expect(lines("history.jsonl")).toEqual([SLACK, ASKED, NOTES].map((entry) => ({ ...entry, audio: entry === NOTES ? SOUND : "" })));
  expect(kept()).toEqual([SOUND]);
  expect(bytes("kept/" + SOUND).length).toBe(44 + 32000); // one second: 16 kHz, mono, 16 bits
  expect([mode("history.jsonl"), mode("kept"), mode("kept/" + SOUND)]).toEqual(["600", "700", "600"]);
  expect(existsSync(join(folder, "corrections.jsonl"))).toBe(false);

  await choose("History");
  expect(status()).toBe("");
  expect(all(".count")).toEqual(["3 dictations · 0 corrected · 1 s of recordings kept"]);
  expect(seen()).toContain("History is off: new dictations are not being added. What is listed here was kept before.");
  expect(all(".when")).toEqual([`${NOTES.time} · Notes · dictation`, `${ASKED.time} · Mail · command`, `${SLACK.time} · Slack · dictation`]);
  expect(all("li .text")).toEqual([NOTES.text, "Dear all, thank you for coming yesterday.", SLACK.text]);
  expect(entryAt(ASKED.time).querySelector(".text")!.textContent).toBe(ASKED.text); // line break and all
  expect(all(".heard")).toEqual([NOTES, ASKED, SLACK].map((entry) => "Heard: " + entry.heard));
  expect(buttons(entryAt(NOTES.time))).toEqual(["Play", "Wrong?", "Delete"]);
  expect(buttons(entryAt(SLACK.time))).toEqual(["Wrong?", "Delete"]); // no recording, no Play
  expect(button("Show more")).toBeUndefined();

  expect([field("Keep history").checked, field("Keep recordings").checked]).toEqual([false, false]);
  await tick("Keep history");
  expect(status()).toBe("Keep history is now on.");
  expect(config().history).toBe(true);
  expect(seen()).toContain("New dictations are added here, without their recordings.");
  await tick("Keep recordings");
  expect(status()).toBe("Keep recordings is now on.");
  expect(config().keep_audio).toBe(true);
  expect([field("Keep history").checked, field("Keep recordings").checked]).toEqual([true, true]);
  expect(seen()).toContain("New dictations are added here, each with its recording.");
  await choose("Settings"); // the same two settings as there
  expect([field("Keep history").checked, field("Keep recordings").checked]).toEqual([true, true]);
  expect(lines("history.jsonl").length).toBe(3); // the switches change what is kept from now on, not what is there
  expect(kept()).toEqual([SOUND]);

  // Two lines as an older Hark wrote them, without ids. One arrives while another tab is shown: the
  // list has it when History is chosen again. The other arrives under the list: Refresh brings it.
  const entry = (time: string, text: string, more = {}): string => JSON.stringify({ time, app: "Notes", kind: "dictation", heard: text, text, ...more }) + "\n";
  appendFileSync(join(folder, "history.jsonl"), entry(OLD, "The first one."));
  await choose("History");
  expect(all(".count")).toEqual(["4 dictations · 0 corrected · 1 s of recordings kept"]);
  expect(all("li .text")[0]).toBe("The first one.");
  appendFileSync(join(folder, "history.jsonl"), entry(MAIL, "Dear Shivawn, <i>hello</i>.", { app: "Mail", heard: "dear shivawn hello" }));
  await press("Refresh");
  expect(status()).toBe("History reloaded.");
  expect(all(".count")).toEqual(["5 dictations · 0 corrected · 1 s of recordings kept"]);
  expect(all(".when").slice(0, 2)).toEqual([`${MAIL} · Mail · dictation`, `${OLD} · Notes · dictation`]); // newest first
  expect(all("li .text").slice(0, 2)).toEqual(["Dear Shivawn, <i>hello</i>.", "The first one."]);
  expect(panel().querySelector("i")).toBeNull(); // as text, not as markup
  expect(buttons(entryAt(OLD))).toEqual(["Wrong?", "Delete"]);
  expect(has("Add a term")).toBe(false); // (still on the history tab)
});

test.skipIf(!PYTHON)("history: the recording of the entry that has one comes from the server as it is in kept/, and the player gets it", async () => {
  const file = bytes("kept/" + SOUND);
  const sound = await server.fetch(server.base + "api/audio?id=" + NOTES.id);
  expect([sound.status, sound.headers.get("content-type")]).toEqual([200, "audio/wav"]);
  expect(sound.headers.get("content-security-policy")).toContain("media-src blob:");
  const sent = Buffer.from(await sound.arrayBuffer());
  expect(sent.equals(file)).toBe(true);
  // a WAV file: PCM, one channel, 16,000 samples a second, 16 bits
  expect([sent.toString("latin1", 0, 4), sent.toString("latin1", 8, 12), sent.readUInt16LE(20), sent.readUInt16LE(22), sent.readUInt32LE(24), sent.readUInt16LE(34)]).toEqual(["RIFF", "WAVE", 1, 1, 16000, 16]);
  const none = await server.fetch(server.base + "api/audio?id=" + SLACK.id); // an entry without a recording
  expect([none.status, ((await none.json()) as { ok: boolean }).ok]).toEqual([404, false]);

  const given: Blob[] = []; // what the page makes blob addresses of
  const make = URL.createObjectURL;
  URL.createObjectURL = (blob: Blob): string => (given.push(blob), make.call(URL, blob));
  try {
    await press(`Play ${NOTES.time}`);
  } finally {
    URL.createObjectURL = make;
  }
  expect(status()).not.toStartWith("Problem");
  expect(buttons(entryAt(NOTES.time))[0]).toBe("Stop");
  expect(document.querySelector("audio")!.getAttribute("src")).toStartWith("blob:");
  expect(given.length).toBe(1);
  expect(Buffer.from(await given[0].arrayBuffer()).equals(file)).toBe(true); // the player's recording is the file, byte for byte
  await press(`Stop ${NOTES.time}`);
  expect(buttons(entryAt(NOTES.time))[0]).toBe("Play");
  expect(document.querySelector("audio")!.hasAttribute("src")).toBe(false);
  expect(kept()).toEqual([SOUND]); // playing changes nothing in the folder
});

test.skipIf(!PYTHON)("history: a correction saved, edited and taken back; its name added to the dictionary; entries deleted — on the page and in the folder's files", async () => {
  const past = bytes("history.jsonl");
  // corrections.jsonl holds the corrections that hold, one line each, and nothing that was taken back or deleted.
  const held = (): Record<string, unknown>[] => lines("corrections.jsonl");
  const words = (): string => bytes("corrections.jsonl").toString("utf8");
  const count = (): string => all(".count")[0];
  const said = (time: string): string | null => entryAt(time).querySelector(".said")?.textContent ?? null;

  // Wrong? on the entry that has a recording: the field starts with what Hark typed, and there is nothing to save yet.
  await press(`Wrong? ${NOTES.time}`);
  expect(field(FIELD).value).toBe(NOTES.text);
  expect(button(`Save ${NOTES.time}`)!.disabled).toBe(true);
  expect(existsSync(join(folder, "corrections.jsonl"))).toBe(false);

  // Saved: on the page, and one line in corrections.jsonl that can be read on its own and names the recording.
  const first = "Can you send Maeve the Q3 numbers,\nplease?";
  await type(FIELD, first);
  await press(`Save ${NOTES.time}`);
  expect(status()).toBe("Saved what you said.");
  expect(said(NOTES.time)).toBe("You said: " + first); // line break and all
  expect(buttons(entryAt(NOTES.time))).toEqual(["Play", "Edit", "Not wrong after all", "Delete"]);
  expect(count()).toBe("5 dictations · 1 corrected · 1 s of recordings kept");
  let lately = held();
  expect(lately.length).toBe(1);
  const { at, ...copy } = lately[0];
  expect(copy).toEqual({ ...NOTES, correction: first, audio: SOUND });
  expect(String(at)).toMatch(WHEN);
  expect(mode("corrections.jsonl")).toBe("600");
  expect(bytes("history.jsonl").equals(past)).toBe(true); // a correction leaves the history file alone…
  expect(kept()).toEqual([SOUND]); // …and the recording

  // The name in it is offered for the dictionary (Q3 is not: Hark typed that), and one click adds it.
  expect(buttons(document.querySelector(".offers")!)).toEqual(["Add “Maeve” to the dictionary"]);
  await press("Add “Maeve” to the dictionary");
  expect(status()).toBe("Added “Maeve”.");
  expect(dictionary()).toEqual(["Siobhan", "Claude Code", "Maeve"]);
  expect(document.querySelector(".offers")).toBeNull();
  expect(held()).toEqual(lately);
  expect(count()).toBe("5 dictations · 1 corrected · 1 s of recordings kept");

  // Edited: the field starts with the correction; the new line takes the old one's place, in the file as well.
  const second = "Can you send Maeve the Q3 numbers today?";
  await press(`Edit ${NOTES.time}`);
  expect(field(FIELD).value).toBe(first);
  await type(FIELD, second);
  await press(`Save ${NOTES.time}`);
  expect(status()).toBe("Saved what you said.");
  expect(document.querySelector(".offers")).toBeNull(); // Maeve is in the dictionary now
  expect(said(NOTES.time)).toBe("You said: " + second);
  expect(count()).toBe("5 dictations · 1 corrected · 1 s of recordings kept");
  lately = held();
  expect(lately.map((line) => [line.id, line.correction, line.audio])).toEqual([[NOTES.id, second, SOUND]]);
  expect(words()).not.toContain("please?"); // not a word of the first one is left

  // Taken back: its line is gone from the file, and its words with it. The entry and its recording stay.
  await press(`Not wrong after all ${NOTES.time}`);
  expect(status()).toBe("Took the correction back.");
  expect(said(NOTES.time)).toBeNull();
  expect(buttons(entryAt(NOTES.time))).toEqual(["Play", "Wrong?", "Delete"]);
  expect(count()).toBe("5 dictations · 0 corrected · 1 s of recordings kept");
  expect(held()).toEqual([]);
  expect(words()).toBe("");
  expect(mode("corrections.jsonl")).toBe("600");
  expect(bytes("history.jsonl").equals(past)).toBe(true);
  expect(kept()).toEqual([SOUND]);

  // A command: the field starts with the instruction that was heard, and the line carries the answer it got.
  await press(`Wrong? ${ASKED.time}`);
  expect(field(FIELD).value).toBe(ASKED.heard);
  await type(FIELD, "make this less formal");
  await press(`Save ${ASKED.time}`);
  expect(said(ASKED.time)).toBe("You said: make this less formal");
  expect(status()).toBe("Saved what you said. This entry has no recording."); // (recordings are kept, and this entry has none)
  lately = held();
  expect(lately.length).toBe(1);
  const { at: when, ...order } = lately[0];
  expect(order).toEqual({ ...ASKED, correction: "make this less formal", audio: "" });
  expect(String(when)).toMatch(WHEN);

  // A line from before entries had ids can be corrected as well: it gets an id that is made from the line.
  await press(`Wrong? ${MAIL}`);
  expect(field(FIELD).value).toBe("Dear Shivawn, <i>hello</i>.");
  await type(FIELD, "Dear Siobhan, hello.");
  await press(`Save ${MAIL}`);
  expect(status()).toBe("Saved what you said. This entry has no recording.");
  expect(document.querySelector(".offers")).toBeNull(); // Siobhan is in the dictionary
  lately = held();
  expect(lately.map((line) => [line.correction, line.time, line.app, line.heard, line.audio])).toEqual([
    ["make this less formal", ASKED.time, "Mail", ASKED.heard, ""],
    ["Dear Siobhan, hello.", MAIL, "Mail", "dear shivawn hello", ""],
  ]);
  const old = String(lately[1].id);
  expect(old).toMatch(/^[0-9a-z-]{8,40}$/); // safe as a file's name
  expect(count()).toBe("5 dictations · 2 corrected · 1 s of recordings kept");

  // A page opened afresh shows the same: it is all in the files.
  expect(await close()).toEqual([]); // (and the page wrote nothing to the console)
  await open(server, "#history");
  expect(all(".said")).toEqual(["You said: Dear Siobhan, hello.", "You said: make this less formal"]);
  expect(count()).toBe("5 dictations · 2 corrected · 1 s of recordings kept");

  // Deleted, after a second click: the entry's line leaves history.jsonl — no other line changes — and its correction leaves corrections.jsonl.
  await press(`Delete ${MAIL}`);
  expect(buttons(entryAt(MAIL))).toEqual(["Edit", "Not wrong after all", "Really delete?"]);
  expect(bytes("history.jsonl").equals(past)).toBe(true); // not yet
  await press(`Really delete? ${MAIL}`);
  expect(status()).toBe("Deleted the entry.");
  expect(all(".when").length).toBe(4);
  expect(count()).toBe("4 dictations · 1 corrected · 1 s of recordings kept");
  const without = bytes("history.jsonl").toString("utf8");
  expect(without).not.toContain(MAIL);
  expect(without).toBe(past.toString("utf8").split("\n").filter((line) => !line.includes(MAIL)).join("\n"));
  expect(mode("history.jsonl")).toBe("600");
  expect(held().map((line) => line.id)).toEqual([ASKED.id]);
  expect(words()).not.toContain(old);
  expect(words()).not.toContain("Dear Siobhan"); // what is deleted is gone from the disk
  expect(kept()).toEqual([SOUND]);

  // Deleted with a recording and a correction: both go with it.
  await press(`Wrong? ${NOTES.time}`);
  await type(FIELD, second);
  await press(`Save ${NOTES.time}`);
  expect(held().map((line) => [line.id, line.correction])).toEqual([
    [ASKED.id, "make this less formal"],
    [NOTES.id, second],
  ]);
  await press(`Delete ${NOTES.time}`);
  await press(`Really delete? ${NOTES.time}`);
  expect(status()).toBe("Deleted the entry and its recording.");
  expect(all(".when")).toEqual([`${OLD} · Notes · dictation`, `${ASKED.time} · Mail · command`, `${SLACK.time} · Slack · dictation`]);
  expect(count()).toBe("3 dictations · 1 corrected");
  expect(all(".said")).toEqual(["You said: make this less formal"]);
  expect(lines("history.jsonl").map((line) => line.time)).toEqual([SLACK.time, ASKED.time, OLD]);
  expect(kept()).toEqual([]);
  expect(held().map((line) => line.id)).toEqual([ASKED.id]);
  expect(words()).not.toContain("Maeve");
  expect(readdirSync(folder).filter((name) => name.endsWith(".new"))).toEqual([]); // nothing left beside the files
  expect((await server.fetch(server.base + "api/audio?id=" + NOTES.id)).status).toBe(404);
});

test.skipIf(!PYTHON)("history: more entries than are shown — Show more asks the server for fifty more, until all are listed", async () => {
  const more = Array.from({ length: 60 }, (_, index) => JSON.stringify({ id: `20261216-11${String(index).padStart(4, "0")}-aaaaaa`, time: `2026-12-16 11:${String(index).padStart(2, "0")}:00`, app: "Notes", kind: "dictation", heard: `number ${index}`, text: `Number ${index}.`, audio: "" }) + "\n");
  appendFileSync(join(folder, "history.jsonl"), more.join(""));
  await press("Refresh");
  expect(all(".count")).toEqual(["63 dictations · 1 corrected"]);
  expect(all(".when").length).toBe(50);
  expect(all("li .text")[0]).toBe("Number 59."); // newest first
  await press("Show more");
  expect(all(".when").length).toBe(63);
  expect(all("li .text").slice(-1)).toEqual([SLACK.text]); // down to the oldest
  expect(all(".said")).toEqual(["You said: make this less formal"]); // the correction is still with its entry
  expect(button("Show more")).toBeUndefined();
});

test.skipIf(!PYTHON)("the page wrote nothing to the console, and says so when the server has gone", async () => {
  expect(await close()).toEqual([]);
  const wire = await open(server);
  expect(all(".term")).toEqual(["Claude Code", "Maeve", "Siobhan"]); // a page opened afresh shows what the folder holds
  wire.cut = true;
  await press("Remove Siobhan");
  expect(document.querySelector('[role="alert"]')!.textContent).toContain("no longer connected");
  expect(document.querySelector('[role="alert"]')!.textContent).toContain("Choose Settings… in Hark’s menu");
  expect(dictionary()).toEqual(["Siobhan", "Claude Code", "Maeve"]);
  expect(await close()).toEqual([]);
});
