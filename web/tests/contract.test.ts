// The contract between the page and the server, asked of the stand-in (fake.ts) — to show that the
// page tests run against something that keeps to it. Every check goes through a Server's address
// and fetch only and changes one thing at a time, so the same checks can be put to the real server.

import { expect, test } from "bun:test";
import type { History, State } from "../src/lib/api";
import { fake, type Said, type Server } from "./fake";

const JSON_KIND = "application/json; charset=utf-8";
const HEADERS: Record<string, string> = {
  "cache-control": "no-store",
  "referrer-policy": "no-referrer",
  "x-content-type-options": "nosniff",
  "x-frame-options": "DENY",
  "cross-origin-resource-policy": "same-origin",
  "cross-origin-opener-policy": "same-origin",
  "content-security-policy":
    "default-src 'none'; script-src 'self'; style-src 'self'; img-src 'self' data:; connect-src 'self'; media-src blob:; form-action 'none'; base-uri 'none'; frame-ancestors 'none'",
};

async function token(server: Server): Promise<string> {
  return ((await (await server.fetch(server.base + "api/state")).json()) as State).token;
}

/** A change, sent the way the page sends it — except for what a test changes. */
async function post(server: Server, to: string, body: unknown, change: { headers?: Record<string, string>; raw?: string } = {}): Promise<Response> {
  const headers = { "Content-Type": "application/json", "X-Hark-Token": await token(server), ...change.headers };
  return server.fetch(server.base + "api/" + to, { method: "POST", headers, body: change.raw ?? JSON.stringify(body) });
}

/** A refusal: its status code, and its sentence (which must be there). */
async function refusal(answer: Response): Promise<number> {
  expect(answer.headers.get("content-type")).toBe(JSON_KIND);
  const body = (await answer.json()) as { ok: boolean; error: string };
  expect(body.ok).toBe(false);
  expect(body.error).toMatch(/^\S.*[.!?]$/); // one sentence
  return answer.status;
}

test("the page and its files are served, with the headers of the policy on everything", async () => {
  const server = fake();
  const page = await server.fetch(server.base);
  expect(page.status).toBe(200);
  expect(page.headers.get("content-type")).toStartWith("text/html");
  const html = await page.text();
  const names = [...html.matchAll(/(?:src|href)="\.\/([^"]+)"/g)].map((found) => found[1]);
  expect(names.length).toBe(2);
  const answers = [page, await server.fetch(server.base + "api/state"), await server.fetch(server.base + "api/nothing"), await server.fetch(server.base + "nothing.js")];
  for (const name of names) {
    const file = await server.fetch(server.base + name);
    expect(file.status).toBe(200);
    expect(file.headers.get("content-type")).toStartWith(name.endsWith(".js") ? "text/javascript" : "text/css");
    answers.push(file);
  }
  expect(answers.map((answer) => answer.status)).toEqual([200, 200, 404, 404, 200, 200]);
  for (const answer of answers) {
    for (const [name, value] of Object.entries(HEADERS)) expect(answer.headers.get(name)).toBe(value);
    expect([...answer.headers.keys()].filter((name) => name.startsWith("access-control-"))).toEqual([]);
  }
});

test("outside the secret address there is an empty 404 and nothing else", async () => {
  const server = fake();
  const origin = new URL(server.base).origin;
  for (const address of [origin + "/", origin + "/api/state", origin + "/wrong-secret/", origin + "/wrong-secret/api/state"]) {
    const answer = await server.fetch(address);
    expect(answer.status).toBe(404);
    expect(await answer.text()).toBe("");
  }
});

test("the state has everything the page shows", async () => {
  const server = fake({ dictionary: ["siobhan", "Anthropic", "maeve"], vocabulary: ["Kubernetes"], snippets: [{ phrase: "my cue", text: "two\nlines" }] });
  const answer = await server.fetch(server.base + "api/state");
  expect(answer.status).toBe(200);
  expect(answer.headers.get("content-type")).toBe(JSON_KIND);
  const state = (await answer.json()) as State;
  expect(Object.keys(state).sort()).toEqual(["choices", "dictionary", "history_kept", "limits", "problem", "replacements", "snippets", "switches", "token", "vocabulary"]);
  expect(state.dictionary).toEqual(["Anthropic", "maeve", "siobhan"]); // sorted without regard to case
  expect(state.vocabulary).toEqual(["Kubernetes"]);
  expect(state.snippets).toEqual([{ phrase: "my cue", text: "two\nlines" }]);
  expect(Object.keys(state.limits).sort()).toEqual(["phrase", "term", "text"]);
  for (const choice of state.choices) expect(choice.options.map((option) => option.value)).toContain(choice.value);
  for (const item of state.switches) expect(typeof item.value).toBe("boolean");
  const recordings = state.switches.find((item) => item.key === "keep_audio")!;
  expect([recordings.title, recordings.value]).toEqual(["Keep recordings", false]);
  expect(recordings.hint).toContain("Keep history"); // it says that it needs it
  expect(state.token.length).toBeGreaterThan(0);
});

/** Three entries, newest first: the first with a recording of 12.5 seconds, the last with one of 30. */
const SAID: Said[] = [1, 2, 3].map((n) => ({ time: `2026-12-16 03:40:0${3 - n}`, app: "Notes", kind: "dictation", heard: `heard ${n}`, text: `Text ${n}.`, ...(n === 2 ? {} : { seconds: n === 1 ? 12.5 : 30 }) }));
const LISTED = SAID.map(({ seconds, ...said }, index) => ({ ...said, id: `e${index + 1}`, has_audio: seconds !== undefined, correction: "" }));

test("the history: newest first, as many as asked for, with what there is in all — also when it is not kept", async () => {
  const server = fake({ history: SAID });
  const all = { kept: true, audio_kept: false, total: 3, corrected: 0, audio_seconds: 42.5, entries: LISTED };
  expect(await (await server.fetch(server.base + "api/history")).json()).toEqual(all);
  expect(await (await server.fetch(server.base + "api/history?count=2")).json()).toEqual({ ...all, entries: LISTED.slice(0, 2) });
  for (const count of ["0", "501", "many", "-1", "1.5"]) expect(await refusal(await server.fetch(server.base + "api/history?count=" + count))).toBe(400);
  const off = fake({ history: SAID, history_kept: false, keep_audio: true });
  expect(await (await off.fetch(off.base + "api/history")).json()).toEqual({ ...all, kept: false }); // (no recordings are kept while the history is not)
  const both = fake({ history: SAID, keep_audio: true });
  expect(((await (await both.fetch(both.base + "api/history")).json()) as History).audio_kept).toBe(true);
});

test("a recording is sent as audio/wav; where there is none, a 404 with a sentence", async () => {
  const server = fake({ history: SAID });
  const answer = await server.fetch(server.base + "api/audio?id=e1");
  expect(answer.status).toBe(200);
  expect(answer.headers.get("content-type")).toBe("audio/wav");
  for (const [name, value] of Object.entries(HEADERS)) expect(answer.headers.get(name)).toBe(value);
  const sound = new Uint8Array(await answer.arrayBuffer());
  const view = new DataView(sound.buffer);
  expect(new TextDecoder().decode(sound.slice(0, 4)) + new TextDecoder().decode(sound.slice(8, 16))).toBe("RIFFWAVEfmt ");
  expect([view.getUint16(20, true), view.getUint16(22, true), view.getUint32(24, true), view.getUint16(34, true)]).toEqual([1, 1, 16000, 16]); // PCM, mono, 16 kHz, 16 bits
  expect(view.getUint32(40, true)).toBe(sound.length - 44);
  for (const id of ["e2", "nothing", "", "../e1"]) expect(await refusal(await server.fetch(server.base + "api/audio?id=" + encodeURIComponent(id)))).toBe(404);
  expect(await refusal(await server.fetch(server.base + "api/audio"))).toBe(404);
  expect(await refusal(await server.fetch(server.base + "api/audio?id=e1", { headers: { Origin: "http://example.com" } }))).toBe(403);
  expect(await refusal(await post(server, "audio", { id: "e1" }))).toBe(405);
});

test("the history is changed one entry at a time: a correction, that taken back, the entry deleted", async () => {
  type Amended = { ok: boolean; changed: boolean; said: string; state: State; history: History; suggestions: string[] };
  const server = fake({ dictionary: ["Anthropic"], history: SAID });
  const first = await post(server, "history", { action: "correct", id: "e1", correction: "  Ask Siobhan about\r\nGPT-5 at Anthropic. " });
  expect(first.status).toBe(200);
  expect(first.headers.get("content-type")).toBe(JSON_KIND);
  const done = (await first.json()) as Amended;
  expect(Object.keys(done).sort()).toEqual(["changed", "history", "ok", "said", "state", "suggestions"]);
  expect([done.ok, done.changed]).toEqual([true, true]);
  expect(done.said).toMatch(/^\S.*[.!?]$/);
  expect(done.state.token.length).toBeGreaterThan(0);
  expect(done.history).toEqual({ kept: true, audio_kept: false, total: 3, corrected: 1, audio_seconds: 42.5, entries: [{ ...LISTED[0], correction: "Ask Siobhan about\nGPT-5 at Anthropic." }, ...LISTED.slice(1)] });
  expect(done.suggestions).toEqual(["Siobhan", "GPT-5"]); // names and jargon that are not in the dictionary yet

  const again = (await (await post(server, "history", { action: "correct", id: "e1", correction: "Ask Siobhan about\nGPT-5 at Anthropic." })).json()) as Amended;
  expect([again.ok, again.changed, again.suggestions]).toEqual([true, false, []]);
  const two = (await (await post(server, "history", { action: "correct", id: "e3", correction: "I’m at KubeCon with Maeve, Aoife, Dara and Fionn.", count: 1 })).json()) as Amended;
  expect(two.history.entries).toEqual([{ ...LISTED[0], correction: "Ask Siobhan about\nGPT-5 at Anthropic." }]); // as many as asked for
  expect([two.history.total, two.history.corrected]).toEqual([3, 2]);
  expect(two.suggestions).toEqual(["KubeCon", "Maeve", "Aoife"]); // at most three

  const back = (await (await post(server, "history", { action: "uncorrect", id: "e1" })).json()) as Amended;
  expect([back.changed, back.history.corrected, back.history.entries[0].correction, back.suggestions]).toEqual([true, 1, "", []]);
  const twice = (await (await post(server, "history", { action: "uncorrect", id: "e1" })).json()) as Amended;
  expect([twice.ok, twice.changed]).toEqual([true, false]);

  const gone = (await (await post(server, "history", { action: "delete", id: "e3" })).json()) as Amended;
  expect([gone.changed, gone.suggestions]).toEqual([true, []]);
  expect(gone.history).toEqual({ kept: true, audio_kept: false, total: 2, corrected: 0, audio_seconds: 12.5, entries: LISTED.slice(0, 2) }); // its recording and its correction went with it
  expect((await server.fetch(server.base + "api/audio?id=e3")).status).toBe(404);
});

test("what cannot be done to the history is refused with 400 and a sentence", async () => {
  const server = fake({ history: SAID });
  const cases: unknown[] = [
    { action: "correct", id: "nothing", correction: "x" }, // an unknown id
    { action: "delete", id: "e3-gone" },
    { action: "correct", id: "e1", correction: "" },
    { action: "correct", id: "e1", correction: " \n " },
    { action: "correct", id: "e1" },
    { action: "correct", id: "e1", correction: 7 },
    { action: "correct", id: "e1", correction: "x".repeat(5001) },
    { action: "correct", id: "e1", correction: "a bell \u0007" }, // a control character that is no line break
    { action: "shout", id: "e1" },
    { id: "e1" },
    { action: "delete" },
    { action: "delete", id: "e1", all: true }, // an unknown field
    { action: "delete", id: "e1", count: 0 },
    { action: "delete", id: "e1", count: 501 },
    { action: "delete", id: "e1", count: "many" },
  ];
  for (const body of cases) expect(await refusal(await post(server, "history", body))).toBe(400);
  expect(await refusal(await post(server, "history", { action: "delete", id: "e1" }, { headers: { "X-Hark-Token": "wrong" } }))).toBe(403);
  expect(await refusal(await post(server, "history", { action: "delete", id: "e1" }, { headers: { "Content-Type": "text/plain" } }))).toBe(415);
  expect(await (await server.fetch(server.base + "api/history")).json()).toEqual({ kept: true, audio_kept: false, total: 3, corrected: 0, audio_seconds: 42.5, entries: LISTED }); // nothing of it was done
  const longest = await post(server, "history", { action: "correct", id: "e1", correction: "x".repeat(5000) });
  expect(longest.status).toBe(200);
});

test("a change answers with what was done and the whole new state", async () => {
  const server = fake();
  const first = await post(server, "dictionary", { action: "add", term: "Siobhan" });
  expect(first.status).toBe(200);
  expect(first.headers.get("content-type")).toBe(JSON_KIND);
  const done = (await first.json()) as { ok: boolean; changed: boolean; said: string; state: State };
  expect([done.ok, done.changed, done.said]).toEqual([true, true, "Added “Siobhan”."]);
  expect(done.state.dictionary).toEqual(["Siobhan"]);
  expect(done.state.token.length).toBeGreaterThan(0);

  const again = (await (await post(server, "dictionary", { action: "add", term: "siobhan" })).json()) as typeof done;
  expect([again.ok, again.changed, again.said]).toEqual([true, false, "“Siobhan” is already in the dictionary."]);

  const pair = { phrase: 'the "odd" \\ one', text: "line one\nline two" };
  expect(((await (await post(server, "snippets", { action: "put", ...pair })).json()) as typeof done).state.snippets).toEqual([pair]);
  const changed = (await (await post(server, "snippets", { action: "put", ...pair, text: "other" })).json()) as typeof done;
  expect(changed.state.snippets).toEqual([{ ...pair, text: "other" }]); // put on a phrase that is there changes its text
  // The same phrase in other capitals or spacing is the same cue to Hark: put changes the pair that is there.
  const same = (await (await post(server, "snippets", { action: "put", phrase: '  The   "ODD" \\ one', text: "third" })).json()) as typeof done;
  expect([same.changed, same.state.snippets]).toEqual([true, [{ ...pair, text: "third" }]]);
  const gone = (await (await post(server, "snippets", { action: "remove", phrase: pair.phrase, text: "" })).json()) as typeof done;
  expect([gone.changed, gone.state.snippets]).toEqual([true, []]);
  const twice = (await (await post(server, "snippets", { action: "remove", phrase: pair.phrase })).json()) as typeof done;
  expect([twice.ok, twice.changed]).toEqual([true, false]);

  const set = (await (await post(server, "settings", { key: "history", value: false })).json()) as typeof done;
  expect([set.changed, set.state.history_kept]).toEqual([true, false]);
});

test("what cannot be understood or is not allowed is refused, each with its status code and a sentence", async () => {
  const server = fake();
  const add = { action: "add", term: "Siobhan" };
  const cases: [number, () => Promise<Response>][] = [
    [400, () => post(server, "dictionary", add, { raw: "not json" })],
    [400, () => post(server, "dictionary", ["add", "Siobhan"])],
    [400, () => post(server, "dictionary", { action: "add" })],
    [400, () => post(server, "dictionary", { action: "add", term: 7 })],
    [400, () => post(server, "dictionary", { action: "shout", term: "Siobhan" })],
    [400, () => post(server, "dictionary", { action: "add", term: "two\nlines" })],
    [400, () => post(server, "dictionary", { action: "add", term: "x".repeat(101) })],
    [400, () => post(server, "dictionary", { action: "add", term: "   " })],
    [400, () => post(server, "replacements", { action: "put", phrase: "no text" })],
    [400, () => post(server, "snippets", { action: "put", phrase: "two\nlines", text: "x" })],
    [400, () => post(server, "settings", { key: "no_such_setting", value: true })],
    [400, () => post(server, "settings", { key: "cleanup", value: "extreme" })],
    [400, () => post(server, "settings", { key: "hands_free", value: "yes" })],
    [403, () => post(server, "dictionary", add, { headers: { "X-Hark-Token": "wrong" } })],
    [403, () => post(server, "dictionary", add, { headers: { "X-Hark-Token": "" } })],
    [403, () => post(server, "dictionary", add, { headers: { Origin: "http://example.com" } })],
    [403, () => post(server, "dictionary", add, { headers: { "Sec-Fetch-Site": "cross-site" } })],
    [403, () => server.fetch(server.base + "api/state", { headers: { Origin: "http://example.com" } })], // reading is for the page alone, too
    [403, () => server.fetch(server.base + "api/history", { headers: { Origin: "http://example.com" } })],
    [403, () => server.fetch(server.base + "api/history", { headers: { "Sec-Fetch-Site": "cross-site" } })],
    [404, () => server.fetch(server.base + "api/nothing")],
    [404, () => post(server, "nothing", add)],
    [405, () => server.fetch(server.base + "api/dictionary")],
    [405, () => post(server, "state", add)],
    [413, () => post(server, "dictionary", { action: "add", term: "x".repeat(64 * 1024) })],
    [415, () => post(server, "dictionary", add, { headers: { "Content-Type": "text/plain" } })],
    [415, () => post(server, "dictionary", add, { headers: { "Content-Type": "application/x-www-form-urlencoded" } })],
  ];
  for (const [status, ask] of cases) expect(await refusal(await ask())).toBe(status);
  expect(((await (await server.fetch(server.base + "api/state")).json()) as State).dictionary).toEqual([]); // nothing of it was done

  // And with the browser's own headers for a request from the page itself, a change is taken.
  const own = await post(server, "dictionary", add, { headers: { Origin: new URL(server.base).origin, "Sec-Fetch-Site": "same-origin", "Content-Type": "application/json; charset=utf-8" } });
  expect(own.status).toBe(200);
});
