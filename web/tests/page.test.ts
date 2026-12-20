// The page as it ships (dist), opened in a stand-in browser and used the way a user uses it:
// by its tabs, labels, buttons and the text it shows. The server is the stand-in of fake.ts.
// (The history tab has a file of its own: history.test.ts.)

import { afterEach, expect, setSystemTime, test } from "bun:test";
import { fake, LIMITS } from "./fake";
import { all, button, choose, close, elsewhere, field, focus, has, open, panel, press, seen, settle, stateOf, status, tabs, tick, type } from "./page";

afterEach(async () => {
  expect(await close()).toEqual([]); // the page writes nothing to the console
});

const TABS = ["Dictionary", "Replacements", "Snippets", "Settings", "History"];
const NOTICE = "Hark’s settings page is no longer connected.";
const problem = (status: number, error: string): Response => new Response(JSON.stringify({ ok: false, error }), { status });

test("every tab shows its section, and the address remembers the tab", async () => {
  const server = fake({ dictionary: ["Acme"] });
  await open(server);
  expect(tabs()).toEqual(["Dictionary*", "Replacements", "Snippets", "Settings", "History"]);
  expect(document.querySelector("h1")!.textContent).toBe("Hark settings");

  const labels: Record<string, string[]> = {
    Dictionary: ["Add a term"],
    Replacements: ["When Hark writes", "Replace with"],
    Snippets: ["When you say", "Hark types"],
    Settings: ["None — exactly as heard", "Hands-free"],
    History: [],
  };
  for (const name of TABS) {
    await choose(name);
    expect(tabs()).toEqual(TABS.map((tab) => (tab === name ? tab + "*" : tab)));
    expect(location.hash).toBe("#" + name.toLowerCase());
    expect(panel().getAttribute("role")).toBe("tabpanel");
    expect(panel().getAttribute("aria-labelledby")).toBe(document.querySelector('[aria-selected="true"]')!.id);
    for (const label of labels[name]) expect(has(label)).toBe(true);
  }
  expect(button("Refresh")).toBeDefined(); // (the history is the last tab)

  const foot = document.querySelector("footer")!.textContent!;
  expect(foot).toContain("Everything here stays on this Mac.");
  expect(foot).toContain("Qwen 4 clean-up is Powered by MTPLX — github.com/youssofal/mtplx"); // true whichever clean-up model is installed; MTPLX's notice asks for the words “Powered by MTPLX”
});

test("a page loaded again stays on its tab; an unknown one means the dictionary", async () => {
  const server = fake();
  await open(server, "#snippets");
  expect(tabs()).toContain("Snippets*");
  expect(has("When you say")).toBe(true);
  await close();
  await open(server, "#nonsense");
  expect(tabs()).toContain("Dictionary*");
});

test("dictionary: add two terms, the same one again, remove one", async () => {
  const server = fake({ dictionary: ["Acme"], vocabulary: ["Kubernetes"] });
  await open(server);
  expect(all(".count")).toEqual(["1 term"]);
  expect(field("Add a term").getAttribute("maxlength")).toBe(String(LIMITS.term));

  await type("Add a term", "Siobhan");
  await press("Add");
  expect(status()).toBe("Added “Siobhan”.");
  expect(field("Add a term").value).toBe(""); // ready for the next one…
  expect(document.activeElement).toBe(field("Add a term")); // …without a click

  await type("Add a term", "Maeve O’Brien"); // a term may have spaces
  await press("Add");
  expect(status()).toBe("Added “Maeve O’Brien”.");
  expect(all(".count")).toEqual(["3 terms"]);
  expect(all("li")).toEqual(["Acme Remove", "Maeve O’Brien Remove", "Siobhan Remove", "Kubernetes"]);

  await type("Add a term", "siobhan");
  await press("Add");
  expect(status()).toBe("“Siobhan” is already in the dictionary.");
  expect(all(".count")).toEqual(["3 terms"]);

  await press("Remove Siobhan");
  expect(status()).toBe("Removed “Siobhan”.");
  expect(button("Remove Siobhan")).toBeUndefined();
  expect(all(".count")).toEqual(["2 terms"]);
  expect((await stateOf(server)).dictionary).toEqual(["Acme", "Maeve O’Brien"]);

  // The terms of the config file are shown, and cannot be removed here.
  expect(seen()).toContain("Kubernetes");
  expect(seen()).toContain("not editable here");
  expect(button("Remove Kubernetes")).toBeUndefined();
});

test("dictionary: a filter appears once there are more than twelve terms", async () => {
  const twelve = ["Aoife", "Bram", "Caoimhe", "Dara", "Eabha", "Fionn", "Grainne", "Hamza", "Imogen", "Jarlath", "Kasia", "Liadh"];
  const server = fake({ dictionary: twelve });
  await open(server);
  expect(has("Filter")).toBe(false);

  await type("Add a term", "Maeve");
  await press("Add");
  expect(has("Filter")).toBe(true);
  await type("Filter", "ae");
  expect(all(".term")).toEqual(["Maeve"]);
  expect(all(".count")).toEqual(["1 of 13 terms"]);
  await type("Filter", "");
  expect(all(".term").length).toBe(13);
});

test("what Hark could not read is said on the page", async () => {
  await open(fake({ problem: "The dictionary file is not UTF-8 text: save it as UTF-8 first." }));
  expect(document.querySelector('[role="alert"]')!.textContent).toBe("The dictionary file is not UTF-8 text: save it as UTF-8 first.");
});

for (const [tab, first, second, noun] of [
  ["Replacements", "When Hark writes", "Replace with", "replacement"],
  ["Snippets", "When you say", "Hark types", "snippet"],
] as const) {
  // A quote and a backslash in both; a line break where the text may have several lines.
  const phrase = 'the "odd" \\ one';
  const text = tab === "Snippets" ? 'Dear "all",\nC:\\notes \\ done' : 'an "even" \\ one';
  const other = tab === "Snippets" ? "line one\n\nline three" : "plain";

  test(`${tab.toLowerCase()}: put, edit and remove a pair`, async () => {
    const server = fake();
    const table = async (): Promise<unknown> => (await stateOf(server))[tab === "Snippets" ? "snippets" : "replacements"];
    await open(server);
    await choose(tab);
    expect(all(".count")).toEqual([`No ${noun}s yet.`]);
    expect(field(first).getAttribute("maxlength")).toBe(String(LIMITS.phrase));
    expect(field(second).getAttribute("maxlength")).toBeNull(); // (a browser would cut a long paste to fit without a word: Hark says when a text is too long)
    expect(field(second).tagName).toBe(tab === "Snippets" ? "TEXTAREA" : "INPUT");

    await type(first, phrase);
    await type(second, text);
    await press("Add");
    expect(status()).toBe(`Added the ${noun} “${phrase}”.`);
    expect(await table()).toEqual([{ phrase, text }]);
    expect(panel().querySelector("li .term")!.textContent).toBe(phrase);
    expect(panel().querySelector("li .text")!.textContent).toBe(text); // as typed, line break and all
    expect(field(first).value).toBe("");
    expect(field(second).value).toBe("");
    expect(document.activeElement).toBe(field(first));

    await press(`Edit ${phrase}`); // puts the pair into the form
    expect(field(first).value).toBe(phrase);
    expect(field(second).value).toBe(text);
    expect(document.activeElement).toBe(field(second));
    await type(second, other);
    await press("Change");
    expect(status()).toBe(`Changed the ${noun} “${phrase}”.`);
    expect(await table()).toEqual([{ phrase, text: other }]);
    expect(all("li").length).toBe(1);
    expect(panel().querySelector("li .text")!.textContent).toBe(other);
    expect(all(".count")).toEqual([`1 ${noun}`]);

    await press(`Remove ${phrase}`);
    expect(status()).toBe(`Removed the ${noun} “${phrase}”.`);
    expect(await table()).toEqual([]);
    expect(all("li")).toEqual([]);
  });
}

test("replacements: one whose text has line breaks is edited in a text box, and keeps them", async () => {
  const server = fake({ replacements: [{ phrase: "sign off", text: "Best,\nMaeve" }] });
  await open(server, "#replacements");
  await press("Edit sign off");
  expect(field("Replace with").tagName).toBe("TEXTAREA");
  expect(field("Replace with").value).toBe("Best,\nMaeve");
  await press("Clear");
  expect(field("Replace with").tagName).toBe("INPUT");
  expect(field("When Hark writes").value).toBe("");
});

test("what is typed in one section is still there after a look at another", async () => {
  await open(fake());
  await choose("Snippets");
  await type("When you say", "my address");
  await choose("Dictionary");
  await choose("Snippets");
  expect(field("When you say").value).toBe("my address");
});

test("settings: a choice is sent at once, and is switched off while it is under way", async () => {
  const server = fake();
  const wire = await open(server, "#settings");
  expect(all("legend")).toEqual(["Clean-up", "Style", "On or off"]);
  expect(seen()).toContain("How much the clean-up model may change what was heard.");
  expect(field("Light").type).toBe("radio");
  expect(field("Light").checked).toBe(true);

  wire.hold();
  await tick("Medium");
  expect(field("Medium").checked).toBe(true);
  expect(field("Medium").closest("fieldset")!.disabled).toBe(true);
  expect(wire.asked.at(-1)).toBe("POST api/settings");
  wire.release();
  await settle();
  expect(field("Medium").closest("fieldset")!.disabled).toBe(false);
  expect(field("Medium").checked).toBe(true);
  expect(field("Light").checked).toBe(false);
  expect(status()).toBe("Saved. Clean-up: Medium.");
  expect((await stateOf(server)).choices[0].value).toBe("medium");
});

test("settings: a switch is sent at once", async () => {
  const server = fake();
  await open(server, "#settings");
  expect(field("Hands-free").type).toBe("checkbox");
  expect(field("Hands-free").checked).toBe(false);
  expect(seen()).toContain("Hands-free — double-tap the hotkey to record without holding it; tap again to finish");

  await tick("Hands-free");
  expect(status()).toBe("Saved. Hands-free: on.");
  expect(field("Hands-free").checked).toBe(true);
  expect((await stateOf(server)).switches.find((item) => item.key === "hands_free")!.value).toBe(true);

  await tick("Mute sound while recording");
  expect(status()).toBe("Saved. Mute sound while recording: off.");
  expect(field("Mute sound while recording").checked).toBe(false);
});

test("settings: when a change fails, the control shows Hark's value again", async () => {
  const server = fake();
  const wire = await open(server, "#settings");

  wire.instead = problem(500, "Hark could not do that (see its log).");
  await tick("None");
  expect(status()).toBe("Problem: Hark could not do that (see its log).");
  expect(document.querySelector('[role="status"]')!.classList.contains("error")).toBe(true);
  expect(field("None").checked).toBe(false);
  expect(field("Light").checked).toBe(true);

  wire.instead = problem(503, "Hark is busy: try again in a moment.");
  await tick("Hands-free");
  expect(status()).toBe("Problem: Hark is busy: try again in a moment.");
  expect(field("Hands-free").checked).toBe(false);

  const now = await stateOf(server);
  expect(now.choices[0].value).toBe("light");
  expect(now.switches.find((item) => item.key === "hands_free")!.value).toBe(false);

  await tick("Hands-free"); // and it still works afterwards
  expect(status()).toBe("Saved. Hands-free: on.");
  expect(field("Hands-free").checked).toBe(true);
});

test("what Hark refuses is shown as a problem, and what was typed stays", async () => {
  const server = fake();
  await open(server);
  await type("Add a term", "#tag");
  await press("Add");
  expect(status()).toBe("Problem: A term cannot begin with “#”.");
  expect(document.querySelector('[role="status"]')!.classList.contains("error")).toBe(true);
  expect(document.querySelector('[role="status"]')!.getAttribute("aria-live")).toBe("polite");
  expect(field("Add a term").value).toBe("#tag");
  expect((await stateOf(server)).dictionary).toEqual([]);

  await type("Add a term", "Tag"); // the next thing that works takes the problem away
  await press("Add");
  expect(status()).toBe("Added “Tag”.");
  expect(document.querySelector('[role="status"]')!.classList.contains("error")).toBe(false);
});

test("a page with an old token is told so, fetches the new one, and the next try works", async () => {
  const server = fake();
  await open(server);
  await elsewhere(server, "dictionary", { action: "add", term: "Maeve" }); // (the stand-in gives out a new token with every change)
  await type("Add a term", "Siobhan");
  await press("Add");
  expect(status()).toBe("Problem: This page is out of date: load it again.");
  expect(field("Add a term").value).toBe("Siobhan");
  expect(all(".term")).toEqual(["Maeve"]); // what is really there
  await press("Add");
  expect(status()).toBe("Added “Siobhan”.");
  expect(all(".term")).toEqual(["Maeve", "Siobhan"]);
});

test("when Hark cannot be reached, a notice says so above the forms, which are switched off and keep what was typed; coming back to the window tries again", async () => {
  const server = fake({ dictionary: ["Acme"], snippets: [{ phrase: "sign off", text: "Best,\nSam" }] });
  const wire = await open(server);
  await type("Add a term", "Siobhan");
  wire.cut = true;
  await press("Add");
  expect(document.querySelector('[role="alert"]')!.textContent).toContain(NOTICE);
  expect(document.querySelector('[role="alert"]')!.textContent).toContain("Choose Settings… in Hark’s menu to open it again.");
  expect(document.querySelector('[role="alert"]')!.textContent).toContain("what you typed into it is still here, to copy");
  expect(field("Add a term").value).toBe("Siobhan");
  expect(all(".term")).toEqual(["Acme"]);
  expect([button("Add")!.disabled, button("Remove Acme")!.disabled]).toEqual([true, true]);
  field("Add a term").closest("form")!.requestSubmit(); // the Return key
  await settle();
  expect(wire.asked.filter((one) => one.startsWith("POST"))).toEqual(["POST api/dictionary"]); // nothing more is sent

  // The other sections are still there to look at, switched off as well.
  expect(tabs()).toEqual(["Dictionary*", ...TABS.slice(1)]);
  await choose("Snippets");
  expect(document.body.textContent).toContain(NOTICE);
  expect([button("Add")!.disabled, button("Remove sign off")!.disabled]).toEqual([true, true]);
  await choose("Settings");
  expect([...panel().querySelectorAll("fieldset")].every((one) => one.disabled)).toBe(true);
  await choose("Dictionary");

  await focus(); // still gone
  expect(document.body.textContent).toContain(NOTICE);

  wire.cut = false;
  await press("Try again");
  expect(document.body.textContent).not.toContain(NOTICE);
  expect(tabs()).toContain("Dictionary*");
  expect(all(".term")).toEqual(["Acme"]);
  expect(field("Add a term").value).toBe("Siobhan"); // still there, and now it can be sent
  await press("Add");
  expect(status()).toBe("Added “Siobhan”.");
});

test("typing is use: after a quiet minute it asks Hark again, so that the server does not stop under a long text", async () => {
  const wire = await open(fake(), "#snippets");
  await type("When you say", "sign off");
  await type("Hark types", "Best,");
  expect(wire.asked).toEqual(["GET api/state"]); // nothing so soon after the page was loaded
  setSystemTime(new Date(Date.now() + 61_000));
  try {
    await type("Hark types", "Best,\nSam");
    await type("Hark types", "Best,\nSam, who");
    expect(wire.asked).toEqual(["GET api/state", "GET api/state"]); // once, not for every letter
    expect([field("When you say").value, field("Hark types").value]).toEqual(["sign off", "Best,\nSam, who"]);
    setSystemTime(new Date(Date.now() + 61_000));
    wire.cut = true; // and when the server has gone after all, typing finds out
    await type("Hark types", "Best,\nSam, who types on");
    expect(document.body.textContent).toContain(NOTICE);
    expect(field("Hark types").value).toBe("Best,\nSam, who types on");
  } finally {
    setSystemTime();
  }
});

test("a page that never reaches Hark shows the notice, and its button tries again", async () => {
  const wire = await open({ base: fake().base, fetch: () => Promise.reject(new TypeError("Load failed")) });
  expect(document.body.textContent).toContain(NOTICE);
  expect(tabs()).toEqual([]);
  expect(wire.asked).toEqual(["GET api/state"]);
  await press("Try again");
  expect(document.body.textContent).toContain(NOTICE);
  expect(wire.asked).toEqual(["GET api/state", "GET api/state"]);
});

test("coming back to the window shows what changed meanwhile, and leaves a half-typed field alone", async () => {
  const server = fake({ dictionary: ["Acme"] });
  const wire = await open(server);
  await type("Add a term", "Sio");
  await elsewhere(server, "dictionary", { action: "add", term: "Maeve" }); // as Hark's menu does

  await focus();
  expect(all(".term")).toEqual(["Acme", "Maeve"]);
  expect(field("Add a term").value).toBe("Sio");
  expect(document.activeElement).toBe(field("Add a term"));

  // The same when a hidden window is shown again.
  await elsewhere(server, "dictionary", { action: "remove", term: "Acme" });
  document.dispatchEvent(new Event("visibilitychange"));
  await settle();
  expect(all(".term")).toEqual(["Maeve"]);

  // The change above made the page's token an old one: the reload brought the new one along.
  await type("Add a term", "Siobhan");
  await press("Add");
  expect(status()).toBe("Added “Siobhan”.");
  expect(wire.asked.filter((one) => one === "GET api/state").length).toBe(3);
});

test("no reload while a request of the page's own is under way", async () => {
  const server = fake();
  const wire = await open(server);
  await type("Add a term", "Siobhan");
  wire.hold();
  button("Add")!.click();
  await settle();
  expect(button("Add")!.disabled).toBe(true); // (no second click while the first is under way)
  await focus();
  await focus();
  expect(wire.asked).toEqual(["GET api/state", "POST api/dictionary"]);
  wire.release();
  await settle();
  expect(status()).toBe("Added “Siobhan”.");
  expect(all(".term")).toEqual(["Siobhan"]);

  // And one reload at a time: two looks at the window while one is under way ask once.
  wire.hold();
  await focus();
  await focus();
  wire.release();
  await settle();
  expect(wire.asked).toEqual(["GET api/state", "POST api/dictionary", "GET api/state"]);
});

test("a reload that a change has overtaken does not bring the old list back", async () => {
  const server = fake({ dictionary: ["Acme"] });
  const wire = await open(server);
  // The reload's answer is on its way (it was made before the change)…
  const old = await server.fetch(server.base + "api/state");
  let arrive = (_: Response): void => {};
  const original = globalThis.fetch;
  globalThis.fetch = ((input: string, init?: RequestInit) =>
    String(input).endsWith("api/state") ? new Promise<Response>((done) => (arrive = done)) : original(input, init)) as typeof fetch;
  await focus();
  // …the change is made and answered…
  await type("Add a term", "Siobhan");
  await press("Add");
  expect(all(".term")).toEqual(["Acme", "Siobhan"]);
  // …and then the reload's answer arrives.
  arrive(old);
  await settle();
  expect(all(".term")).toEqual(["Acme", "Siobhan"]);
  // Nor does it bring the old token back: the next change is taken.
  await type("Add a term", "Maeve");
  await press("Add");
  expect(status()).toBe("Added “Maeve”.");
  expect(wire.asked).toEqual(["GET api/state", "POST api/dictionary", "POST api/dictionary"]);
});
