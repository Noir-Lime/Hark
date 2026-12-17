// A stand-in for the running Hark: everything the settings page may ask of it, kept in memory.
//
// A test gets a Server from here — the page's address and a fetch that reaches it — and needs
// nothing else of it. To run the same tests against the real server, write one more function that
// returns the same two things (the address that Hark hands to the browser, and Bun's own fetch)
// and use it in place of fake(). Only `dictated` is extra: it stands for a dictation that happens
// while the page is open; with the real server, add a line to its history file instead.
// (And the history a test starts with: with the real server, lines in that file, recordings in the
// folder "kept" and corrections in corrections.jsonl.)
//
// It follows the contract — and the real server where the contract leaves room: a phrase put in
// other capitals or spacing than one that is there changes that one, and a text that differs from
// the one there only in the white space at its ends is left as it is. It is stricter in one place,
// on purpose: every change gives out a new token and the one before stops working, so a page that
// forgets to keep the newest token fails.
// What it says after a change of the history, and which terms it suggests, are its own: the page
// shows what it is given.
// It cannot tell a request without a Content-Length (411): a fetch always sends one.

import { existsSync, readFileSync } from "node:fs";
import type { Choice, Entry, History, Pair, State, Switch } from "../src/lib/api";

export type Fetch = (input: string | URL | Request, init?: RequestInit) => Promise<Response>;
export type Server = { base: string; fetch: Fetch };
// One entry of the history as a test gives it: what Hark wrote down, and — with `seconds` — that a
// recording of that length is kept with it. Without an id it gets one ("e1" for the first given, "e2"…).
export type Said = Pick<Entry, "time" | "app" | "kind" | "heard" | "text"> & { id?: string; correction?: string; seconds?: number };
export type Seed = Partial<Pick<State, "dictionary" | "vocabulary" | "replacements" | "snippets" | "history_kept" | "problem">> & {
  history?: Said[]; // newest first
  keep_audio?: boolean;
};

// Bun's own, kept before any test puts a browser's stand-ins in their place.
const Answer = Response;
const Sent = Headers;

const HOST = "127.0.0.1:5123";
const SECRET = "Zq3v-secret_part-of-the-address";
const BODY_LIMIT = 64 * 1024;
export const LIMITS = { term: 100, phrase: 200, text: 5000 };
const CORRECTION = 5000; // the most characters a correction may have
const DIST = new URL("../dist/", import.meta.url).pathname;
const KINDS: Record<string, string> = { html: "text/html; charset=utf-8", js: "text/javascript; charset=utf-8", css: "text/css; charset=utf-8" };

const HEADERS = {
  "Cache-Control": "no-store",
  "Referrer-Policy": "no-referrer",
  "X-Content-Type-Options": "nosniff",
  "X-Frame-Options": "DENY",
  "Cross-Origin-Resource-Policy": "same-origin",
  "Cross-Origin-Opener-Policy": "same-origin",
  "Content-Security-Policy":
    "default-src 'none'; script-src 'self'; style-src 'self'; img-src 'self' data:; connect-src 'self'; media-src blob:; form-action 'none'; base-uri 'none'; frame-ancestors 'none'",
};

/** A request that is refused: the status code and one sentence for the user. */
class No extends Error {
  status: number;
  constructor(status: number, sentence: string) {
    super(sentence);
    this.status = status;
  }
}

const quoted = (text: string): string => `“${text}”`;
const cue = (typed: string): string => typed.trim().split(/\s+/).join(" ").toLowerCase(); // a phrase as Hark listens for it
const controls = (text: string, allowed = ""): boolean => [...text].some((char) => /\p{Cc}/u.test(char) && !allowed.includes(char));
const text = (value: unknown, name: string): string => {
  if (typeof value !== "string") throw new No(400, `The request has no ${name}.`);
  return value;
};

/** A dictionary term as typed → as it is kept: one line, single spaces. */
function term(typed: string): string {
  if (typed.trim().split(/\r\n|\r|\n/).length > 1) throw new No(400, "A term is one line.");
  const clean = typed.trim().split(/\s+/).join(" ");
  if (!clean) throw new No(400, "Type a term first.");
  if (controls(clean)) throw new No(400, "A term cannot contain control characters.");
  if (clean.startsWith("#")) throw new No(400, "A term cannot begin with “#”.");
  if (clean.length > LIMITS.term) throw new No(400, `A term can be at most ${LIMITS.term} characters.`);
  return clean;
}

/** The phrase of a replacement or a snippet as typed → as it is kept. */
function phrase(typed: string): string {
  if (typed.trim().split(/\r\n|\r|\n/).length > 1) throw new No(400, "The phrase is one line.");
  const clean = typed.trim().split(/\s+/).join(" ");
  if (!clean) throw new No(400, "Type the phrase first.");
  if (controls(clean)) throw new No(400, "The phrase cannot contain control characters.");
  if (clean.length > LIMITS.phrase) throw new No(400, `The phrase can be at most ${LIMITS.phrase} characters.`);
  return clean;
}

/** The text a phrase stands for: it may have several lines. */
function body(typed: string): string {
  const clean = typed.replace(/\r\n|\r/g, "\n").trim();
  if (!clean) throw new No(400, "Type the text first.");
  if (controls(clean, "\n\t")) throw new No(400, "The text cannot contain control characters.");
  if (clean.length > LIMITS.text) throw new No(400, `The text can be at most ${LIMITS.text} characters.`);
  return clean;
}

/** A recording as Hark keeps them — 16 kHz, mono, 16 bits — of silence. */
export function wav(seconds = 0.25): Uint8Array<ArrayBuffer> {
  const samples = Math.round(seconds * 16000);
  const bytes = new Uint8Array(new ArrayBuffer(44 + samples * 2));
  const view = new DataView(bytes.buffer);
  const word = (at: number, letters: string): void => [...letters].forEach((letter, index) => view.setUint8(at + index, letter.charCodeAt(0)));
  word(0, "RIFF");
  view.setUint32(4, 36 + samples * 2, true);
  word(8, "WAVEfmt ");
  view.setUint32(16, 16, true); // the length of what follows, up to "data"
  view.setUint16(20, 1, true); // PCM
  view.setUint16(22, 1, true); // one channel
  view.setUint32(24, 16000, true); // samples a second
  view.setUint32(28, 32000, true); // bytes a second
  view.setUint16(32, 2, true); // bytes a sample
  view.setUint16(34, 16, true); // bits a sample
  word(36, "data");
  view.setUint32(40, samples * 2, true);
  return bytes;
}

/** Up to three terms of a correction that look like names or jargon — a capital letter inside a
 *  sentence or inside a word, or a digit — and are neither in the typed text nor in the dictionary. */
function suggested(correction: string, typed: string, dictionary: string[]): string[] {
  const bare = (word: string): string => word.replace(/^[^\p{L}\p{N}]+|[^\p{L}\p{N}]+$/gu, "");
  const there = new Set(typed.split(/\s+/).map(bare));
  const known = new Set(dictionary.map((one) => one.toLowerCase()));
  const found: string[] = [];
  let first = true; // the next word begins a sentence
  for (const raw of correction.split(/\s+/)) {
    const word = bare(raw);
    const begins = first;
    first = /[.!?…:]["”’)]*$/.test(raw);
    if (!word || /^I(['’]\p{L}+)?$/u.test(word)) continue; // (“I”, “I’m”)
    const special = /\d/.test(word) || /^.+\p{Lu}/u.test(word) || (!begins && /^\p{Lu}/u.test(word));
    if (!special || there.has(word) || known.has(word.toLowerCase()) || found.includes(word)) continue;
    found.push(word);
    if (found.length === 3) break;
  }
  return found;
}

export function fake(seed: Seed = {}): Server & { dictated: (entry: Said) => void } {
  const dictionary = [...(seed.dictionary ?? [])];
  const tables: Record<string, Pair[]> = { replacements: [...(seed.replacements ?? [])], snippets: [...(seed.snippets ?? [])] };
  let entered = 0;
  const line = (said: Said): Required<Said> => ({ correction: "", seconds: 0, ...said, id: said.id ?? `e${(entered += 1)}` });
  const history = (seed.history ?? []).map(line); // newest first
  const choices: Choice[] = [
    {
      key: "cleanup",
      title: "Clean-up",
      value: "light",
      note: "How much the clean-up model may change what was heard.",
      options: [
        { value: "none", title: "None — exactly as heard" },
        { value: "light", title: "Light — fillers, corrections, grammar, lists" },
        { value: "medium", title: "Medium — also reworded for clarity" },
      ],
    },
    {
      key: "style",
      title: "Style",
      value: "auto",
      note: "",
      options: [
        { value: "auto", title: "By app — chat apps casual, mail formal, terminals and editors literal" },
        { value: "neutral", title: "Neutral — capitals and punctuation as spoken" },
        { value: "casual", title: "Casual — a short message ends without a full stop" },
      ],
    },
  ];
  const switches: Switch[] = [
    { key: "mute_while_recording", title: "Mute sound while recording", hint: "music or a call is not transcribed", value: true },
    { key: "hands_free", title: "Hands-free", hint: "double-tap the hotkey to record without holding it; tap again to finish", value: false },
    { key: "history", title: "Keep history", hint: "what you dictate is kept in a file only you can read, and listed under History", value: seed.history_kept ?? true },
    {
      key: "keep_audio",
      title: "Keep recordings",
      hint: "the sound of each dictation in the history is kept beside it, in Hark’s folder on this Mac, to be played and corrected; needs Keep history",
      value: seed.keep_audio ?? false,
    },
    { key: "log_transcripts", title: "Log transcripts", hint: "", value: false },
  ];
  let issued = 1;
  let token = "token-1";

  const kept = (): boolean => switches.find((item) => item.key === "history")!.value;

  function state(): State {
    return {
      token,
      dictionary: [...dictionary].sort((a, b) => a.toLowerCase().localeCompare(b.toLowerCase())),
      vocabulary: [...(seed.vocabulary ?? [])],
      replacements: tables.replacements.map((pair) => ({ ...pair })),
      snippets: tables.snippets.map((pair) => ({ ...pair })),
      choices: choices.map((choice) => ({ ...choice })),
      switches: switches.map((item) => ({ ...item })),
      history_kept: kept(),
      limits: { ...LIMITS },
      problem: seed.problem ?? "",
    };
  }

  /** The history as the page is given it: the newest `count` entries, and what there is in all. */
  function listed(count: number): History {
    return {
      kept: kept(),
      audio_kept: kept() && switches.find((item) => item.key === "keep_audio")!.value,
      total: history.length,
      corrected: history.filter((one) => one.correction).length,
      audio_seconds: history.reduce((sum, one) => sum + one.seconds, 0),
      entries: history.slice(0, count).map(({ seconds, ...entry }) => ({ ...entry, has_audio: seconds > 0 })),
    };
  }

  /** How many entries are asked for: 50 when nothing is said. */
  function counted(value: unknown): number {
    if (value === undefined || value === null) return 50;
    const count = typeof value === "string" && /^\d{1,3}$/.test(value) ? Number(value) : value;
    if (typeof count !== "number" || !Number.isInteger(count) || count < 1 || count > 500) throw new No(400, "The count is a number from 1 to 500.");
    return count;
  }

  /** One change to an entry of the history → whether anything changed, what to tell the user, and the terms to suggest. */
  function amend(asked: Record<string, unknown>): [boolean, string, string[]] {
    if (Object.keys(asked).some((field) => !["action", "id", "correction", "count"].includes(field))) throw new No(400, "The request has a field that Hark does not know.");
    const id = text(asked.id, "id");
    const at = history.findIndex((one) => one.id === id);
    if (at < 0) throw new No(400, "The history has no such entry (any more).");
    const entry = history[at];
    if (asked.action === "correct") {
      const correction = text(asked.correction, "correction").replace(/\r\n|\r/g, "\n").trim();
      if (!correction) throw new No(400, "Type what you said first.");
      if (controls(correction, "\n")) throw new No(400, "A correction cannot contain control characters.");
      if (correction.length > CORRECTION) throw new No(400, `A correction can be at most ${CORRECTION} characters.`);
      if (entry.correction === correction) return [false, "That correction is saved already.", []];
      entry.correction = correction;
      return [true, "Saved what you said.", suggested(correction, entry.text, dictionary)];
    }
    if (asked.action === "uncorrect") {
      if (!entry.correction) return [false, "That entry has no correction.", []];
      entry.correction = "";
      return [true, "Took the correction back.", []];
    }
    if (asked.action === "delete") {
      history.splice(at, 1);
      return [true, entry.seconds > 0 ? "Deleted the entry and its recording." : "Deleted the entry.", []];
    }
    throw new No(400, "The request has no action that Hark knows.");
  }

  /** One change → whether anything changed, and what to tell the user. */
  function change(to: string, asked: Record<string, unknown>): [boolean, string] {
    if (to === "dictionary") {
      const word = term(text(asked.term, "term"));
      const at = dictionary.findIndex((known) => known.toLowerCase() === word.toLowerCase());
      if (asked.action === "add") {
        if (at >= 0) return [false, `${quoted(dictionary[at])} is already in the dictionary.`];
        dictionary.push(word);
        return [true, `Added ${quoted(word)}.`];
      }
      if (asked.action === "remove") {
        if (at < 0) return [false, `${quoted(word)} is not in the dictionary.`];
        dictionary.splice(at, 1);
        return [true, `Removed ${quoted(word)}.`];
      }
      throw new No(400, "The request has no action that Hark knows.");
    }
    if (to === "replacements" || to === "snippets") {
      const noun = to.slice(0, -1);
      const table = tables[to];
      const key = phrase(text(asked.phrase, "phrase"));
      let at = table.findIndex((pair) => pair.phrase === key);
      if (asked.action === "put") {
        const value = body(text(asked.text, "text"));
        if (at < 0) at = table.findIndex((pair) => cue(pair.phrase) === cue(key)); // the same cue in other capitals or spacing
        if (at < 0) {
          table.push({ phrase: key, text: value });
          return [true, `Added the ${noun} ${quoted(key)}.`];
        }
        if (table[at].text.trim() === value) return [false, `The ${noun} ${quoted(table[at].phrase)} is like that already.`];
        table[at].text = value;
        return [true, `Changed the ${noun} ${quoted(table[at].phrase)}.`];
      }
      if (asked.action === "remove") {
        if (at < 0) return [false, `There is no ${noun} ${quoted(key)}.`];
        table.splice(at, 1);
        return [true, `Removed the ${noun} ${quoted(key)}.`];
      }
      throw new No(400, "The request has no action that Hark knows.");
    }
    const key = text(asked.key, "key");
    const choice = choices.find((one) => one.key === key);
    const item = switches.find((one) => one.key === key);
    if (choice) {
      const option = choice.options.find((one) => one.value === asked.value);
      if (!option) throw new No(400, `${choice.title} cannot be set to that.`);
      if (choice.value === option.value) return [false, `${choice.title} is that already.`];
      choice.value = option.value;
      return [true, `Saved. ${choice.title}: ${option.title.split(" — ")[0]}.`];
    }
    if (item) {
      if (typeof asked.value !== "boolean") throw new No(400, `${item.title} is on or off.`);
      if (item.value === asked.value) return [false, `${item.title} is ${item.value ? "on" : "off"} already.`];
      item.value = asked.value;
      return [true, `Saved. ${item.title}: ${item.value ? "on" : "off"}.`];
    }
    throw new No(400, "Hark has no such setting.");
  }

  function answer(status: number, content: unknown, kind = "application/json; charset=utf-8"): Response {
    const sent = content === null ? "" : typeof content === "string" ? content : content instanceof Uint8Array ? (content as Uint8Array<ArrayBuffer>) : JSON.stringify(content);
    return new Answer(sent, { status, headers: content === null ? HEADERS : { ...HEADERS, "Content-Type": kind } });
  }

  /** A file of the built page. */
  function file(name: string, method: string): Response {
    if (method !== "GET") return answer(405, null);
    if (!existsSync(DIST + "index.html")) return answer(503, "The settings page has not been built.\n", "text/plain; charset=utf-8");
    if (!/^[\w-]+\.(html|js|css)$/.test(name) || !existsSync(DIST + name)) return answer(404, null);
    return answer(200, readFileSync(DIST + name, "utf8"), KINDS[name.slice(name.lastIndexOf(".") + 1)]);
  }

  /** An address under api/ → what is sent back. Whatever is refused is thrown as a No. */
  function api(name: string, url: URL, method: string, headers: Headers, sent: string): Response {
    const origin = headers.get("Origin");
    const site = headers.get("Sec-Fetch-Site");
    const foreign = (origin !== null && origin !== `http://${HOST}`) || (site !== null && site !== "same-origin"); // another site's page
    const read = ["state", "history", "audio"].includes(name);
    const changed = ["dictionary", "replacements", "snippets", "settings", "history"].includes(name);
    if (!read && !changed) throw new No(404, "Hark’s settings page has no such address.");
    if (method === "GET" && read) {
      if (foreign) throw new No(403, "Only Hark’s own settings page may read this.");
      if (name === "state") return answer(200, state());
      if (name === "history") return answer(200, listed(counted(url.searchParams.get("count"))));
      const entry = history.find((one) => one.id === url.searchParams.get("id"));
      if (!entry || entry.seconds <= 0) throw new No(404, "There is no recording of that entry.");
      return answer(200, wav(), "audio/wav");
    }
    if (method !== "POST" || !changed) throw new No(405, changed ? "That address only takes changes." : "That address is only read.");
    if (foreign) throw new No(403, "Only Hark’s own settings page may change things.");
    if ((headers.get("Content-Type") ?? "").split(";")[0].trim().toLowerCase() !== "application/json") throw new No(415, "A change is sent as JSON.");
    if (new TextEncoder().encode(sent).length > BODY_LIMIT) throw new No(413, "That is more than Hark’s settings page takes at once.");
    if (headers.get("X-Hark-Token") !== token) throw new No(403, "This page is out of date: load it again.");
    let asked: unknown;
    try {
      asked = JSON.parse(sent);
    } catch {
      throw new No(400, "The request is not JSON.");
    }
    if (typeof asked !== "object" || asked === null || Array.isArray(asked)) throw new No(400, "The request is not a JSON object.");
    const fields = asked as Record<string, unknown>;
    if (name === "history") {
      const count = counted(fields.count);
      const [done, said, suggestions] = amend(fields);
      token = `token-${(issued += 1)}`;
      return answer(200, { ok: true, changed: done, said, state: state(), history: listed(count), suggestions });
    }
    const [done, said] = change(name, fields);
    token = `token-${(issued += 1)}`;
    return answer(200, { ok: true, changed: done, said, state: state() });
  }

  async function reach(input: string | URL | Request, init: RequestInit = {}): Promise<Response> {
    const url = new URL(typeof input === "object" && "url" in input ? input.url : String(input));
    const method = (init.method ?? "GET").toUpperCase();
    if (!url.pathname.startsWith(`/${SECRET}/`)) return answer(404, null); // outside the secret address: nothing is told
    const name = url.pathname.slice(SECRET.length + 2);
    if (!name.startsWith("api/")) return url.host === HOST ? file(name || "index.html", method) : answer(403, null);
    try {
      if (url.host !== HOST) throw new No(403, "Hark’s settings page is only reached at its own address.");
      return api(name.slice(4), url, method, new Sent(init.headers), typeof init.body === "string" ? init.body : "");
    } catch (error) {
      if (error instanceof No) return answer(error.status, { ok: false, error: error.message });
      return answer(500, { ok: false, error: "Hark could not do that (see its log)." });
    }
  }

  return { base: `http://${HOST}/${SECRET}/`, fetch: reach, dictated: (entry) => void history.unshift(line(entry)) };
}
