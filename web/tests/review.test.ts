// From the review of the first working version: the page used the way its one user will use it.
//
// Every case here was first seen in a real browser engine (tests/webcheck.swift) against the real
// server; here it is repeated with the stand-ins, so that it stays checked.
//
// The tests under "found wrong, and put right" each failed when they were written; what the page did
// then is in their comments. The others describe what was tried and found right.

import { afterEach, expect, test } from "bun:test";
import { fake, type Said } from "./fake";
import { all, button, choose, close, field, focus, open, press, settle, stateOf, status, type } from "./page";

afterEach(async () => {
  await close();
});

const NOTICE = "Hark’s settings page is no longer connected.";
const BUSY = "Hark is busy right now: try again in a moment.";
const problem = (code: number, error: string): Response => new Response(JSON.stringify({ ok: false, error }), { status: code });
const entry = (time: string, text: string): Said => ({ time, app: "Notes", kind: "dictation", heard: text, text });

// ---------------------------------------------------------------- found wrong, and put right

test("dictionary: the next term, typed while the one before is still being added, stays in the field", async () => {
  const wire = await open(fake());
  await type("Add a term", "Siobhan");
  wire.hold(); // Hark takes a moment to answer
  button("Add")!.click();
  await settle();
  await type("Add a term", "Maeve"); // the user is already typing the next one
  wire.release();
  await settle();
  expect(status()).toBe("Added “Siobhan”.");
  expect(field("Add a term").value).toBe("Maeve"); // (it was: the field is emptied, and “Maeve” is gone)
});

test("snippets: what is typed while a snippet is being saved stays in the form", async () => {
  const wire = await open(fake(), "#snippets");
  await type("When you say", "sign off");
  await type("Hark types", "Best,\nSam");
  wire.hold();
  button("Add")!.click();
  await settle();
  await type("When you say", "next cue");
  await type("Hark types", "the next text");
  wire.release();
  await settle();
  expect(all(".term")).toEqual(["sign off"]);
  expect([field("When you say").value, field("Hark types").value]).toEqual(["next cue", "the next text"]);
});

test("snippets: a pair opened with Edit while another is being saved stays in the form", async () => {
  const wire = await open(fake({ snippets: [{ phrase: "my address", text: "1 Main Street" }] }), "#snippets");
  await type("When you say", "sign off");
  await type("Hark types", "Best,\nSam");
  wire.hold();
  button("Add")!.click();
  await settle();
  button("Edit my address")!.click(); // (Edit is not switched off while a change is under way)
  await settle();
  expect(field("Hark types").value).toBe("1 Main Street");
  wire.release();
  await settle();
  expect([field("When you say").value, field("Hark types").value]).toEqual(["my address", "1 Main Street"]);
});

test("when Hark cannot be reached, a half-written snippet is not thrown away", async () => {
  // The server stops after 15 quiet minutes, and typing asks it nothing: a long snippet left half
  // written is exactly what is in the form when the page finds out. (It was: the notice took the
  // place of the forms, and the text was gone.)
  const wire = await open(fake(), "#snippets");
  await type("When you say", "sign off");
  await type("Hark types", "A long text\nthat took a while to write.");
  wire.cut = true;
  await focus(); // the user comes back to the window
  expect(document.body.textContent).toContain(NOTICE);
  const fields = [...document.querySelectorAll<HTMLInputElement | HTMLTextAreaElement>("input, textarea")].map((one) => one.value);
  const there = fields.includes("A long text\nthat took a while to write.") || (document.body.textContent ?? "").includes("that took a while to write.");
  expect(there).toBe(true);
});

test("history: a dictation made while another tab was shown is there when History is chosen again", async () => {
  const server = fake({ history: [entry("2026-12-16 03:40:24", "The first one.")] });
  await open(server, "#history");
  expect(all("li").length).toBe(1);
  await choose("Dictionary");
  server.dictated(entry("2026-12-16 03:41:00", "A new one.")); // in another app
  await focus(); // back in the browser
  await choose("History");
  expect(all(".count")).toEqual(["2 dictations · 0 corrected"]); // (it was: still the one dictation, until Refresh)
  expect(all("li")[0]).toContain("A new one.");
});

test("replacements: Edit, then another phrase, leaves one pair — the old phrase does not stay behind", async () => {
  // What a user expects of "Edit". (It was: the pair is added a second time under the new phrase,
  // the old one stays and goes on being applied.) The form says what will happen before the button
  // is pressed, and Clear is the way to a new pair beside the old one.
  const server = fake({ replacements: [{ phrase: "jason", text: "JSON" }] });
  const wire = await open(server, "#replacements");
  await press("Edit jason");
  expect(all(".hint")).toEqual([]);
  await type("When Hark writes", "jay son");
  expect(all(".hint")).toEqual(["This takes the place of “jason”. For a new replacement beside it, press Clear first."]);
  await press("Change");
  expect(all(".term")).toEqual(["jay son"]);
  expect(status()).toBe("Added the replacement “jay son”. Removed the replacement “jason”.");
  expect((await stateOf(server)).replacements).toEqual([{ phrase: "jay son", text: "JSON" }]);
  expect(wire.asked.slice(1)).toEqual(["POST api/replacements", "POST api/replacements"]); // the new one is put first, then the old one removed
  expect([field("When Hark writes").value, field("Replace with").value, all(".hint")]).toEqual(["", "", []]);

  // After Clear the same typing makes a new pair, and the one that was looked at stays.
  await press("Edit jay son");
  await press("Clear");
  await type("When Hark writes", "jason");
  await type("Replace with", "Jason");
  expect(all(".hint")).toEqual([]);
  await press("Add");
  expect(all(".term")).toEqual(["jay son", "jason"]);
});

test("replacements: a phrase that Hark hears as one that is there (other capitals or spacing) changes that one, and the button says so", async () => {
  // (It was: the button read Add, a second pair was added beside the first, and Hark never used it.)
  const server = fake({ replacements: [{ phrase: "jason", text: "JSON" }, { phrase: "cube control", text: "kubectl" }] });
  await open(server, "#replacements");
  await type("When Hark writes", "  Cube   Control ");
  expect(button("Change")).toBeDefined();
  await type("Replace with", "kubectl ");
  await press("Change");
  expect(status()).toBe("The replacement “cube control” is like that already.");

  // The same after Edit: a phrase that is still the old cue is no new phrase, so nothing is removed.
  await press("Edit jason");
  await type("When Hark writes", "Jason");
  await type("Replace with", "J-SON");
  expect(all(".hint")).toEqual([]);
  await press("Change");
  expect(status()).toBe("Changed the replacement “jason”.");
  // And a phrase that is another pair's: that pair is changed, and the one that was opened stays.
  await press("Edit jason");
  await type("When Hark writes", "cube control");
  expect(all(".hint")).toEqual([]);
  await press("Change");
  expect((await stateOf(server)).replacements).toEqual([{ phrase: "jason", text: "J-SON" }, { phrase: "cube control", text: "J-SON" }]);
});

test("snippets: a text longer than Hark takes is not cut to fit: Hark says so, and all of it stays in the box", async () => {
  // (It was: the box had a maxlength, and a browser then takes 5,000 characters of a longer paste and
  // drops the rest without a word. The stand-in browser does not cut, so that the attribute is gone
  // is checked in page.test.ts; here, what happens instead.)
  const server = fake();
  await open(server, "#snippets");
  const long = "word ".repeat(1200) + "THE END";
  await type("When you say", "pasted long");
  await type("Hark types", long);
  await press("Add");
  expect(status()).toBe("Problem: The text can be at most 5000 characters.");
  expect(field("Hark types").value).toBe(long);
  expect((await stateOf(server)).snippets).toEqual([]);
});

/** A server whose first answer to api/state is “busy” (503), as when Hark's main thread is held up. */
function busyAtFirst(): ReturnType<typeof fake> {
  const server = fake({ dictionary: ["Anthropic"] });
  let first = true;
  return {
    ...server,
    fetch: (input, init) => {
      if (first && String(input).endsWith("api/state")) {
        first = false;
        return Promise.resolve(problem(503, BUSY));
      }
      return server.fetch(input, init);
    },
  };
}

test("a first load that is answered with “busy” leaves a way to try again on the page", async () => {
  await open(busyAtFirst());
  expect(status()).toBe("Problem: " + BUSY);
  expect(button("Try again")).toBeDefined(); // (it was: “Loading…” for good, and nothing to press)
  await press("Try again");
  expect(all(".term")).toEqual(["Anthropic"]);
  expect(status()).toBe("");
  expect(button("Try again")).toBeUndefined();
});

test("after a load that worked, the problem of the load before is not on the status line any more", async () => {
  await open(busyAtFirst());
  expect(status()).toBe("Problem: " + BUSY);
  await focus(); // the user comes back to the window: this load works
  expect(all(".term")).toEqual(["Anthropic"]);
  expect(status()).toBe(""); // (it was: still “Problem: Hark is busy right now…”, above a page that is fine)
});

// ---------------------------------------------------------------- tried and found right

for (const code of [500, 503]) {
  test(`a change answered with ${code}: said as a problem, what was typed stays, the list is as it was, the next try works`, async () => {
    const said = code === 503 ? BUSY : "The dictionary file could not be changed (it is read-only).";
    const server = fake({ dictionary: ["Anthropic"] });
    const wire = await open(server);
    await type("Add a term", "Siobhan");
    wire.instead = problem(code, said);
    await press("Add");
    expect(status()).toBe("Problem: " + said);
    expect(field("Add a term").value).toBe("Siobhan");
    expect(all(".term")).toEqual(["Anthropic"]);
    expect(button("Add")!.disabled).toBe(false);
    await press("Add");
    expect(status()).toBe("Added “Siobhan”.");
    expect(all(".term")).toEqual(["Anthropic", "Siobhan"]);

    await choose("Snippets");
    await type("When you say", "sign off");
    await type("Hark types", "Best,\nSam");
    wire.instead = problem(code, said);
    await press("Add");
    expect(status()).toBe("Problem: " + said);
    expect([field("When you say").value, field("Hark types").value]).toEqual(["sign off", "Best,\nSam"]);
    expect(all(".term")).toEqual([]);
  });
}

test("Add and Remove clicked twice in quick succession are sent once", async () => {
  const server = fake({ dictionary: ["Anthropic", "Siobhan"] });
  const wire = await open(server);
  await type("Add a term", "Maeve");
  const add = button("Add")!;
  add.click();
  add.click();
  await settle();
  const remove = button("Remove Siobhan")!;
  remove.click();
  remove.click();
  await settle();
  expect(wire.asked).toEqual(["GET api/state", "POST api/dictionary", "POST api/dictionary"]);
  expect(all(".term")).toEqual(["Anthropic", "Maeve"]);
  expect((await stateOf(server)).dictionary).toEqual(["Anthropic", "Maeve"]);
});

test("a thousand terms: the filter narrows the list, and every Remove takes its own term", async () => {
  const thousand = Array.from({ length: 1000 }, (_, index) => `Term${String(index).padStart(4, "0")}`);
  const server = fake({ dictionary: thousand });
  await open(server);
  expect(all(".count")).toEqual(["1000 terms"]);
  expect(all(".term").length).toBe(1000);

  await type("Filter", "term012");
  expect(all(".count")).toEqual(["10 of 1000 terms"]);
  expect(all(".term")).toEqual(thousand.slice(120, 130));
  await press("Remove Term0122"); // the third one shown
  expect(status()).toBe("Removed “Term0122”.");
  expect(all(".count")).toEqual(["9 of 999 terms"]);
  expect(all(".term")).not.toContain("Term0122");
  expect(field("Filter").value).toBe("term012"); // the filter stays

  const left = (await stateOf(server)).dictionary;
  expect(left.length).toBe(999);
  expect(left).not.toContain("Term0122");
  expect(left).toContain("Term0121");
  expect(left).toContain("Term0123");

  await type("Filter", "no such term");
  expect(all(".count")).toEqual(["0 of 999 terms"]);
  expect(all(".term")).toEqual([]);
});

test("Edit, then Remove of the same pair: the form still holds it, and its button adds it back", async () => {
  const server = fake({ replacements: [{ phrase: "cube control", text: "kubectl" }] });
  await open(server, "#replacements");
  await press("Edit cube control");
  expect(button("Change")).toBeDefined();
  await press("Remove cube control");
  expect(all(".term")).toEqual([]);
  expect([field("When Hark writes").value, field("Replace with").value]).toEqual(["cube control", "kubectl"]);
  expect(button("Change")).toBeUndefined(); // it would be a new pair now, and the button says so
  await press("Add");
  expect((await stateOf(server)).replacements).toEqual([{ phrase: "cube control", text: "kubectl" }]);
});
