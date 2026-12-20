// What the history shows beyond its words: the day over the first entry of each day, the words that
// a correction changed, the picture of a recording while it plays, and a long entry folded to its
// first lines. First the two readers by themselves (which words changed; how loud a recording is),
// then the page as it ships.

import { afterEach, expect, test } from "bun:test";
import { readdirSync, readFileSync } from "node:fs";
import { levels } from "../src/lib/wave";
import { compare } from "../src/lib/words";
import { fake, wav, type Said } from "./fake";
import { all, button, close, DIST, entryAt, field, open, press, settle, type } from "./page";

afterEach(async () => {
  expect(await close()).toEqual([]); // the page writes nothing to the console
});

const entry = (time: string, text: string, more: Partial<Said> = {}): Said => ({ time, app: "Notes", kind: "dictation", heard: text, text, ...more });
const changed = (pieces: { text: string; changed: boolean }[]): string[] => pieces.filter((piece) => piece.changed).map((piece) => piece.text);
const whole = (pieces: { text: string }[]): string => pieces.map((piece) => piece.text).join("");

/** A recording as Hark keeps them, whose sound grows from silence to full over its length. */
function swelling(seconds: number): Blob {
  const bytes = wav(seconds);
  const view = new DataView(bytes.buffer);
  const samples = (bytes.length - 44) / 2;
  for (let at = 0; at < samples; at += 1) view.setInt16(44 + at * 2, Math.round((at % 2 ? -30000 : 30000) * (at / samples)), true);
  return new Blob([bytes]);
}

test("which words a correction changed: the word that was replaced, in both texts, and nothing else", () => {
  const found = compare("Can you send Shavon the Q3 numbers?", "Can you send Siobhan the Q3 numbers?")!;
  expect(found.was).toEqual([
    { text: "Can you send ", changed: false },
    { text: "Shavon", changed: true },
    { text: " the Q3 numbers?", changed: false },
  ]);
  expect(found.now).toEqual([
    { text: "Can you send ", changed: false },
    { text: "Siobhan", changed: true },
    { text: " the Q3 numbers?", changed: false },
  ]);
});

test("words that were added are one piece with the spaces between them; the comma after them is not a changed word", () => {
  const found = compare("I have two small notes, both on page three.", "I have two small notes for Zbigniew, both on page three.")!;
  expect(changed(found.was)).toEqual([]);
  expect(found.now).toEqual([
    { text: "I have two small notes ", changed: false },
    { text: "for Zbigniew", changed: true },
    { text: ", both on page three.", changed: false },
  ]);
  expect(changed(compare("the the cat", "the cat")!.was)).toEqual(["the"]); // a word that was dropped
  expect(changed(compare("Meet at ten.", "Meet at ten!")!.now)).toEqual(["!"]); // a mark that was changed is shown
});

test("the pieces are the text, to the character: line breaks, several spaces, the ends", () => {
  const pairs = [
    ["Hi Kowalchick,\n\nThanks for the draft.  Two notes.", "Hi Kowalczyk,\n\nThanks for the draft.  Two small notes. "],
    ["  one two  three ", "one two four"],
    ["e.g. 3.5 percent…", "e.g. 4.5 percent …"],
    ["its up", "it's up."],
  ];
  for (const [was, now] of pairs) {
    const found = compare(was, now)!;
    expect(whole(found.was)).toBe(was);
    expect(whole(found.now)).toBe(now);
  }
});

test("nothing is marked where marking would say nothing: the same text, another sentence altogether, no text, a very long one", () => {
  expect(compare("As heard.", "As heard.")).toBeNull();
  expect(compare("Meet Shivawn at ten.", "Something else entirely, said some other way.")).toBeNull();
  expect(compare("Hello, world.", "Goodbye, moon.")).toBeNull(); // the comma and the full stop are no common ground
  expect(compare("", "A text.")).toBeNull();
  expect(compare("A text.", "   ")).toBeNull();
  const long = Array.from({ length: 401 }, (_, index) => `word${index}`).join(" ");
  expect(compare(long, long + " more")).toBeNull();
  expect(compare(long.slice(0, 2000), long.slice(0, 2000) + " more")).not.toBeNull();
});

test("how loud a recording is: bars from silence to the loudest moment, nine a second, between 18 and 110 of them", async () => {
  const silent = (await levels(new Blob([wav(0.25)])))!;
  expect(silent.seconds).toBe(0.25);
  expect(silent.bars.length).toBe(18);
  expect(silent.bars.every((bar) => bar === 0)).toBe(true);

  const grows = (await levels(swelling(4)))!;
  expect(grows.seconds).toBe(4);
  expect(grows.bars.length).toBe(36);
  expect(Math.max(...grows.bars)).toBe(1);
  expect(grows.bars.every((bar) => bar >= 0 && bar <= 1)).toBe(true);
  expect(grows.bars).toEqual([...grows.bars].sort((one, other) => one - other)); // louder and louder
  expect(grows.bars[0]).toBeLessThan(0.2);

  expect((await levels(swelling(60)))!.bars.length).toBe(110);
});

test("what is not such a recording has no picture: other bytes, a cut-off file, other kinds of samples, no samples", async () => {
  expect(await levels(new Blob(["not a recording at all, though longer than the head of one"]))).toBeNull();
  expect(await levels(new Blob([wav(1).slice(0, 30)]))).toBeNull();
  expect(await levels(new Blob([wav(0)]))).toBeNull();
  const bytes = wav(1);
  new DataView(bytes.buffer).setUint16(34, 8, true); // 8 bits a sample
  expect(await levels(new Blob([bytes]))).toBeNull();
  const float = wav(1);
  new DataView(float.buffer).setUint16(20, 3, true); // not plain samples
  expect(await levels(new Blob([float]))).toBeNull();
});

test("the day is said once, over the first entry of each day: Today, Yesterday, then the date", async () => {
  const stamp = (back: number, clock: string): string => {
    const day = new Date();
    day.setDate(day.getDate() - back);
    return `${day.getFullYear()}-${String(day.getMonth() + 1).padStart(2, "0")}-${String(day.getDate()).padStart(2, "0")} ${clock}`;
  };
  const times = [stamp(0, "09:30:00"), stamp(0, "09:10:00"), stamp(1, "17:45:10"), "2020-03-05 08:00:00", "2020-03-05 07:59:59", "some other time"];
  await open(fake({ history: times.map((time, index) => entry(time, `Number ${index + 1}.`)) }), "#history");
  const days = [...document.querySelectorAll(".entries li")].map((row) => row.getAttribute("data-day"));
  expect(days).toEqual(["Today", null, "Yesterday", "Thursday, March 5, 2020", null, null]);
  // The entry reads as before: its whole time is there (the page shows the hour; the day stands above).
  expect(all(".entries li")[2]).toBe(`${times[2]} · Notes · dictation Number 3. Wrong? Delete`);
  expect(all(".entries li")[5]).toBe("some other time · Notes · dictation Number 6. Wrong? Delete");
  expect(entryAt(times[3]).querySelector(".when .date")!.textContent).toBe("2020-03-05 ");
});

test("a corrected entry marks the words that the correction changed, where they were typed and where they were said", async () => {
  const ONE = "2026-12-16 03:40:24";
  const TWO = "2026-12-16 03:39:02";
  const THREE = "2026-12-16 03:38:00";
  await open(
    fake({
      history: [
        entry(ONE, "Meet Shivawn at ten.", { heard: "meet shivawn at ten", correction: "Meet Siobhan at ten." }),
        entry(TWO, "A shorter text.", { kind: "command", heard: "make this shorter", correction: "make this a lot shorter" }),
        entry(THREE, "Meet Shivawn at ten.", { correction: "Call the bakery about the order for Friday." }),
      ],
    }),
    "#history",
  );
  const marked = (time: string, selector: string): string[] => [...entryAt(time).querySelectorAll(selector)].map((one) => one.textContent ?? "");
  expect(marked(ONE, ".text del")).toEqual(["Shivawn"]);
  expect(marked(ONE, ".heard del")).toEqual([]); // what was heard is left as it is: the correction is of what was typed
  expect(marked(ONE, ".said ins")).toEqual(["Siobhan"]);
  expect(entryAt(ONE).querySelector(".text")!.textContent).toBe("Meet Shivawn at ten.");
  expect(entryAt(ONE).querySelector(".said")!.textContent).toBe("You said: Meet Siobhan at ten.");

  expect(marked(TWO, ".text del")).toEqual([]); // of a command, the instruction is what was said
  expect(marked(TWO, ".said ins")).toEqual(["a lot"]);
  expect(entryAt(TWO).querySelector(".heard")!.textContent).toBe("Heard: make this shorter");

  expect(marked(THREE, "del, ins")).toEqual([]); // another sentence altogether: shown plain
  expect(entryAt(THREE).querySelector(".said")!.textContent).toBe("You said: Call the bakery about the order for Friday.");
});

test("while a recording plays, its picture stands under the entry — twice, one over the other, for the part that has played — and goes when it stops", async () => {
  const ONE = "2026-12-16 03:40:24";
  const TWO = "2026-12-16 03:39:02";
  await open(fake({ history: [entry(ONE, "Meet Shivawn at ten.", { seconds: 800 }), entry(TWO, "As heard.", { seconds: 3 })] }), "#history");
  expect(document.querySelector(".wave")).toBeNull();

  await press(`Play ${ONE}`);
  await settle();
  const wave = entryAt(ONE).querySelector(".wave")!;
  expect(wave.getAttribute("aria-hidden")).toBe("true"); // a picture of what the player says by itself
  expect(wave.classList.contains("sounding")).toBe(true);
  expect(wave.querySelectorAll("svg").length).toBe(2);
  expect(wave.querySelectorAll("svg.played").length).toBe(1);
  expect(wave.querySelectorAll("svg.played rect").length).toBe(18); // the stand-in's recording: a quarter of a second
  expect(entryAt(ONE).classList.contains("playing")).toBe(true);
  expect(all(".entries li")[0]).toBe(`${ONE} · Notes · dictation Meet Shivawn at ten. Stop Wrong? Delete`); // and no words of its own

  await press(`Play ${TWO}`); // one picture at a time
  await settle();
  expect(document.querySelectorAll(".wave").length).toBe(1);
  expect(entryAt(TWO).querySelector(".wave")).not.toBeNull();

  await press(`Stop ${TWO}`);
  expect(document.querySelector(".wave")).toBeNull();
  expect(document.querySelector(".entries li.playing")).toBeNull();
});

/** So many words, of five letters each: one fewer than six characters a word. */
const words = (count: number): string => Array.from({ length: count }, (_, index) => `word${index % 10}`).join(" ");

test("a long entry is folded: all its text is there, marked to be cut after its first lines, with a button that shows all of it and then folds it again", async () => {
  const at = (minute: number): string => `2026-12-16 03:${minute}:00`;
  const [RAMBLE, FULL, OVER, NINE, EIGHT, HEARD, SAID, SHORT] = [50, 49, 48, 47, 46, 45, 44, 43].map(at);
  await open(
    fake({
      history: [
        entry(RAMBLE, words(1200)),
        entry(FULL, "x".repeat(600)), // as long as an entry can be and still be shown whole
        entry(OVER, "x".repeat(601)),
        entry(NINE, "1\n2\n3\n4\n5\n6\n7\n8\n9"), // nine lines
        entry(EIGHT, "1\n2\n3\n4\n5\n6\n7\n8"),
        entry(HEARD, "Start over.", { heard: words(150) }), // what was heard is shown too, and is long
        entry(SAID, "Start over.", { correction: words(120) }),
        entry(SHORT, words(100)), // 599 characters
      ],
    }),
    "#history",
  );
  const look = (time: string): string => [...entryAt(time).classList].filter((name) => name === "long" || name === "folded").join(" ");
  const fold = (time: string): string | undefined => entryAt(time).querySelector(".fold")?.textContent?.trim();
  const expanded = (time: string): string | null | undefined => entryAt(time).querySelector(".fold")?.getAttribute("aria-expanded"); // what a screen reader is told: shown whole, or not
  expect([RAMBLE, FULL, OVER, NINE, EIGHT, HEARD, SAID, SHORT].map(look)).toEqual(["long folded", "", "long folded", "long folded", "", "long folded", "long folded", ""]);
  expect([RAMBLE, FULL, OVER, NINE, EIGHT, HEARD, SAID, SHORT].map(fold)).toEqual(["Show all 1,200 words", undefined, "Show all", "Show all 9 words", undefined, "Show all 150 words", "Show all 120 words", undefined]);
  expect([RAMBLE, FULL, OVER, NINE, EIGHT, HEARD, SAID, SHORT].map(expanded)).toEqual(["false", undefined, "false", "false", undefined, "false", "false", undefined]);
  // Folding is a matter of looks: the whole text is in the page, and the entry reads as ever, with one more button.
  expect(entryAt(RAMBLE).querySelector(".text")!.textContent).toBe(words(1200));
  expect(all(".entries li")[0]).toBe(`${RAMBLE} · Notes · dictation ${words(1200)} Show all 1,200 words Wrong? Delete`);
  expect(all(".entries li")[7]).toBe(`${SHORT} · Notes · dictation ${words(100)} Wrong? Delete`);
  const styles = readFileSync(DIST + readdirSync(DIST).find((name) => name.endsWith(".css"))!, "utf8");
  expect(styles).toMatch(/\.folded \.text[^{]*\{[^}]*-webkit-line-clamp:\s*4/); // the first four lines

  await press(`Show all ${RAMBLE}`);
  expect(look(RAMBLE)).toBe("long");
  expect(fold(RAMBLE)).toBe("Show less");
  expect(expanded(RAMBLE)).toBe("true");
  expect(button(`Show all ${RAMBLE}`)).toBeUndefined();
  expect(document.activeElement).toBe(button(`Show less ${RAMBLE}`)!); // the same button: the keyboard stays on it
  expect([OVER, NINE, HEARD, SAID].map(look)).toEqual(["long folded", "long folded", "long folded", "long folded"]); // each by itself
  expect([OVER, NINE, HEARD, SAID].map(expanded)).toEqual(["false", "false", "false", "false"]);
  expect(all(".entries li")[0]).toBe(`${RAMBLE} · Notes · dictation ${words(1200)} Show less Wrong? Delete`);

  await press("Refresh"); // a list that is loaded again leaves it open
  expect(look(RAMBLE)).toBe("long");

  await press(`Show less ${RAMBLE}`);
  expect(look(RAMBLE)).toBe("long folded");
  expect(fold(RAMBLE)).toBe("Show all 1,200 words");
  expect(expanded(RAMBLE)).toBe("false");
  expect(document.activeElement).toBe(button(`Show all ${RAMBLE}`)!);
});

test("the field of a correction is as tall as its text: three lines at least, fourteen at most", async () => {
  const at = (minute: number): string => `2026-12-16 03:${minute}:00`;
  const [RAMBLE, LETTER, LIST, SHORT] = [50, 49, 48, 47].map(at);
  await open(fake({ history: [entry(RAMBLE, words(1200)), entry(LETTER, "x".repeat(200)), entry(LIST, "one\ntwo\nthree\nfour\nfive"), entry(SHORT, "Meet at ten.")] }), "#history");
  const rows = (time: string): string | null => field("What you actually said", entryAt(time)).getAttribute("rows");
  for (const time of [RAMBLE, LETTER, LIST, SHORT]) await press(`Wrong? ${time}`);
  expect([RAMBLE, LETTER, LIST, SHORT].map(rows)).toEqual(["14", "4", "6", "3"]); // (a line of the field holds about 80 characters; one line more than the text takes)
  expect(look(RAMBLE)).toBe("long folded"); // the entry stays folded over its field
  await type("What you actually said", "Meet at ten.\n\nBring the draft.\n\nAnd the numbers.", entryAt(SHORT));
  expect(rows(SHORT)).toBe("6"); // it grows with what is typed
  await type("What you actually said", "Meet.", entryAt(RAMBLE));
  expect(rows(RAMBLE)).toBe("3");

  function look(time: string): string {
    return [...entryAt(time).classList].filter((name) => name === "long" || name === "folded").join(" ");
  }
});
