// The client (src/lib/api.ts) against a stand-in fetch: what it asks for, what it sends along,
// and what it makes of the answers.

import { afterAll, beforeAll, beforeEach, expect, test } from "bun:test";
import { GlobalRegistrator } from "@happy-dom/global-registrator";
import { loadHistory, loadRecording, loadState, NotConnected, Refused, send, sendHistory, type Entry, type History, type State } from "../src/lib/api";

const BASE = "http://127.0.0.1:5123/Zq3v-secret/";
const NativeResponse = Response;

type Asked = { address: string; init: RequestInit };
let asked: Asked[] = [];
let answers: (Response | Error)[] = [];

const json = (body: unknown, status = 200): Response => new NativeResponse(JSON.stringify(body), { status, headers: { "Content-Type": "application/json; charset=utf-8" } });
const state = (token: string, dictionary: string[] = []): State => ({
  token,
  dictionary,
  vocabulary: [],
  replacements: [],
  snippets: [],
  choices: [],
  switches: [],
  history_kept: true,
  limits: { term: 100, phrase: 200, text: 5000 },
  problem: "",
});
const done = (token: string, said = "Done."): unknown => ({ ok: true, changed: true, said, state: state(token) });
const headers = (request: Asked): Record<string, string> => request.init.headers as Record<string, string>;
const entry: Entry = { id: "k3f9", time: "2026-12-16 03:40:24", app: "Notes", kind: "dictation", heard: "hello", text: "Hello.", has_audio: true, correction: "" };
const history = (entries: Entry[], more: Partial<History> = {}): History => ({ kept: true, audio_kept: false, total: entries.length, corrected: 0, audio_seconds: 0, entries, ...more });

beforeAll(() => {
  GlobalRegistrator.register({ url: BASE + "#history" }); // (the tab in the address is no part of an address asked for)
  globalThis.fetch = (async (input: string, init: RequestInit = {}) => {
    asked.push({ address: String(input), init });
    const answer = answers.shift();
    if (answer === undefined) throw new Error("the test has no answer ready");
    if (answer instanceof Error) throw answer;
    return answer;
  }) as typeof fetch;
});
afterAll(() => GlobalRegistrator.unregister());
beforeEach(() => {
  asked = [];
  answers = [];
});

/** What a call ends in when it fails. */
async function failure(call: Promise<unknown>): Promise<unknown> {
  return call.then(
    () => "nothing failed",
    (error: unknown) => error,
  );
}

test("the state is asked for beside the page, and never from a cache", async () => {
  answers = [json(state("one", ["Siobhan"]))];
  const got = await loadState();
  expect(got.dictionary).toEqual(["Siobhan"]);
  expect(asked.length).toBe(1);
  expect(asked[0].address).toBe(BASE + "api/state");
  expect(asked[0].init.cache).toBe("no-store");
  expect(asked[0].init.method).toBeUndefined(); // a GET
  expect(asked[0].init.body).toBeUndefined();
});

test("the history is asked for with or without a count", async () => {
  const full = history([entry], { audio_kept: true, total: 128, corrected: 9, audio_seconds: 840.5 });
  answers = [json(full), json(history([], { kept: false }))];
  expect(await loadHistory()).toEqual(full);
  expect(await loadHistory(200)).toEqual(history([], { kept: false }));
  expect(asked.map((one) => one.address)).toEqual([BASE + "api/history", BASE + "api/history?count=200"]);
  expect(asked.map((one) => one.init.cache)).toEqual(["no-store", "no-store"]);
  expect(asked.map((one) => one.init.method)).toEqual([undefined, undefined]);
});

test("a field that is missing from the history comes as empty, off or nothing counted", async () => {
  answers = [json({ kept: true, entries: [{ time: "2026-12-16 03:40:24", text: "Hello.", has_audio: "yes" }, "not an entry"] })];
  expect(await loadHistory()).toEqual({
    kept: true,
    audio_kept: false,
    total: 1,
    corrected: 0,
    audio_seconds: 0,
    entries: [{ id: "", time: "2026-12-16 03:40:24", app: "", kind: "", heard: "", text: "Hello.", has_audio: false, correction: "" }],
  });
});

test("a change to the history is posted like every change, and brings the new list and the suggestions", async () => {
  const corrected = history([{ ...entry, correction: "Hello, Siobhan." }], { corrected: 1 });
  answers = [
    json(state("one")),
    json({ ...(done("two", "Saved what you said.") as object), history: corrected, suggestions: ["Siobhan", 7, ""] }),
    json({ ...(done("three", "Took the correction back.") as object), history: history([entry]), suggestions: [] }),
    json({ ...(done("four", "Deleted the entry.") as object), history: history([]) }),
  ];
  await loadState();
  expect(await sendHistory({ action: "correct", id: "k3f9", correction: "Hello,\nSiobhan.", count: 100 })).toEqual({
    ok: true,
    changed: true,
    said: "Saved what you said.",
    state: state("two"),
    history: corrected,
    suggestions: ["Siobhan"], // only what is a term
  });
  expect((await sendHistory({ action: "uncorrect", id: "k3f9" })).history).toEqual(history([entry]));
  const gone = await sendHistory({ action: "delete", id: "k3f9", count: 50 });
  expect([gone.said, gone.history.entries, gone.suggestions]).toEqual(["Deleted the entry.", [], []]);

  const posts = asked.slice(1);
  expect(posts.map((one) => [one.address, one.init.method, one.init.cache])).toEqual(Array(3).fill([BASE + "api/history", "POST", "no-store"]));
  expect(posts.map((one) => headers(one)["X-Hark-Token"])).toEqual(["one", "two", "three"]); // each with the newest token
  for (const post of posts) expect(headers(post)["Content-Type"]).toBe("application/json");
  expect(posts.map((one) => JSON.parse(one.init.body as string))).toEqual([
    { action: "correct", id: "k3f9", correction: "Hello,\nSiobhan.", count: 100 },
    { action: "uncorrect", id: "k3f9" },
    { action: "delete", id: "k3f9", count: 50 },
  ]);
});

test("a change to the history whose answer has no list is a problem — and its token is kept all the same", async () => {
  answers = [json(state("one")), json(done("two")), json(done("three"))];
  await loadState();
  const refused = await failure(sendHistory({ action: "delete", id: "k3f9" }));
  expect(refused).toBeInstanceOf(Refused);
  expect((refused as Refused).message).toBe("Hark’s answer could not be read.");
  await send({ to: "dictionary", action: "add", term: "Siobhan" });
  expect(headers(asked.at(-1)!)["X-Hark-Token"]).toBe("two");
});

test("a recording is fetched whole, beside the page and never from a cache", async () => {
  const sound = new Uint8Array([82, 73, 70, 70, 1, 2, 3, 4]);
  answers = [new NativeResponse(sound, { headers: { "Content-Type": "audio/wav" } })];
  const got = await loadRecording("k3f9 &?#/é");
  expect(got.type).toBe("audio/wav");
  expect(new Uint8Array(await got.arrayBuffer())).toEqual(sound);
  expect(asked.length).toBe(1);
  expect(asked[0].address).toBe(BASE + "api/audio?id=k3f9%20%26%3F%23%2F%C3%A9"); // an id cannot break out of its place in the address
  expect(asked[0].init.cache).toBe("no-store");
  expect(asked[0].init.method).toBeUndefined(); // a GET
});

test("a recording that is not there becomes Hark's sentence; no answer at all is “not connected”", async () => {
  answers = [json({ ok: false, error: "There is no recording of that entry." }, 404), new NativeResponse("", { status: 503 }), new TypeError("Load failed")];
  const none = await failure(loadRecording("k3f9"));
  expect(none).toBeInstanceOf(Refused);
  expect([(none as Refused).status, (none as Refused).message]).toEqual([404, "There is no recording of that entry."]);
  expect(((await failure(loadRecording("k3f9"))) as Refused).message).toBe("Hark answered with an error (503).");
  expect(await failure(loadRecording("k3f9"))).toBeInstanceOf(NotConnected);
});

test("a change is posted as JSON with the token of the newest state", async () => {
  answers = [json(state("one")), json(done("two", "Added “Siobhan”.")), json(done("three")), json(state("four")), json(done("five")), json(done("six"))];
  await loadState();
  const answer = await send({ to: "dictionary", action: "add", term: "Siobhan" });
  expect(answer).toEqual({ ok: true, changed: true, said: "Added “Siobhan”.", state: state("two") });
  await send({ to: "snippets", action: "put", phrase: 'my "cue"', text: "line one\nC:\\two" });
  await loadState();
  await send({ to: "replacements", action: "remove", phrase: "cloud code", text: "" });
  await send({ to: "settings", key: "hands_free", value: true });

  const posts = asked.filter((one) => one.init.method === "POST");
  expect(posts.map((one) => one.address)).toEqual([BASE + "api/dictionary", BASE + "api/snippets", BASE + "api/replacements", BASE + "api/settings"]);
  expect(posts.map((one) => headers(one)["X-Hark-Token"])).toEqual(["one", "two", "four", "five"]);
  for (const post of posts) {
    expect(headers(post)["Content-Type"]).toBe("application/json");
    expect(post.init.cache).toBe("no-store");
  }
  expect(posts.map((one) => JSON.parse(one.init.body as string))).toEqual([
    { action: "add", term: "Siobhan" },
    { action: "put", phrase: 'my "cue"', text: "line one\nC:\\two" },
    { action: "remove", phrase: "cloud code", text: "" },
    { key: "hands_free", value: true },
  ]);
});

test("an answer that arrives late does not bring an old token back", async () => {
  let arrive = (_: Response): void => {};
  answers = [json(state("old")), json(done("new")), json(done("newer"))];
  await loadState();
  const original = globalThis.fetch;
  globalThis.fetch = (() => new Promise<Response>((sent) => (arrive = sent))) as unknown as typeof fetch;
  const late = loadState(); // sent first…
  globalThis.fetch = original;
  await send({ to: "dictionary", action: "add", term: "Siobhan" }); // …answered second
  arrive(json(state("old")));
  await late;
  await send({ to: "dictionary", action: "add", term: "Maeve" });
  expect(headers(asked.at(-1)!)["X-Hark-Token"]).toBe("new");
});

test("what Hark refuses becomes its sentence", async () => {
  answers = [json({ ok: false, error: "A term is one line." }, 400), json({ ok: false, error: "This page is out of date: load it again." }, 403)];
  const refused = await failure(send({ to: "dictionary", action: "add", term: "a\nb" }));
  expect(refused).toBeInstanceOf(Refused);
  expect((refused as Refused).message).toBe("A term is one line.");
  expect((refused as Refused).status).toBe(400);
  const stale = await failure(loadState());
  expect((stale as Refused).message).toBe("This page is out of date: load it again.");
  expect((stale as Refused).status).toBe(403);
});

test("a refusal without a sentence becomes one with the status code", async () => {
  answers = [new NativeResponse("", { status: 404 }), new NativeResponse("<h1>Oops</h1>", { status: 500 }), json({ detail: "?" }, 503)];
  for (const status of [404, 500, 503]) {
    const refused = await failure(loadHistory());
    expect(refused).toBeInstanceOf(Refused);
    expect((refused as Refused).message).toBe(`Hark answered with an error (${status}).`);
  }
});

test("an answer that is not what was asked for is a problem, not a state", async () => {
  answers = [new NativeResponse("<html>some other program</html>"), json({ hello: "there" }), json(["a"]), json({ ok: true, changed: true, said: "?" })];
  for (const call of [loadState, loadState, loadHistory, () => send({ to: "settings", key: "style", value: "casual" })]) {
    const refused = await failure(call());
    expect(refused).toBeInstanceOf(Refused);
    expect((refused as Refused).message).toBe("Hark’s answer could not be read.");
  }
});

test("no answer at all is “not connected”, and the token stays", async () => {
  answers = [json(state("kept")), new TypeError("Load failed"), new TypeError("Load failed"), new TypeError("Load failed"), json(done("next"))];
  await loadState();
  expect(await failure(loadState())).toBeInstanceOf(NotConnected);
  expect(await failure(loadHistory())).toBeInstanceOf(NotConnected);
  expect(await failure(send({ to: "dictionary", action: "remove", term: "Siobhan" }))).toBeInstanceOf(NotConnected);
  await send({ to: "dictionary", action: "remove", term: "Siobhan" });
  expect(headers(asked.at(-1)!)["X-Hark-Token"]).toBe("kept");
});
