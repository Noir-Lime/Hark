// What the settings page and the running Hark say to each other, and the calls that say it.
// The page lives at a secret address and everything else is beside it, so every address here is
// relative ("api/state") and is resolved against the page's own.

export type Pair = { phrase: string; text: string };
export type Option = { value: string; title: string };
export type Choice = { key: string; title: string; value: string; note: string; options: Option[] };
export type Switch = { key: string; title: string; hint: string; value: boolean };
export type Limits = { term: number; phrase: number; text: number }; // the most characters each may have

export type State = {
  token: string; // sent back with every change
  dictionary: string[];
  vocabulary: string[]; // further terms from the config file: shown, not editable here
  replacements: Pair[];
  snippets: Pair[];
  choices: Choice[];
  switches: Switch[];
  history_kept: boolean;
  limits: Limits;
  problem: string; // "" or one sentence when something could not be read
};

// One dictation or command in the history. `correction` is what the user says was really said ("" when
// there is none); `has_audio` says that its recording is kept and can be played.
export type Entry = { id: string; time: string; app: string; kind: string; heard: string; text: string; has_audio: boolean; correction: string };
export type History = {
  kept: boolean; // new dictations are being added
  audio_kept: boolean; // and their recordings are kept as well
  total: number; // entries in Hark's history file
  corrected: number; // how many of them have a correction
  audio_seconds: number; // how much recorded sound is kept
  entries: Entry[]; // newest first, at most as many as were asked for
};

export type Done = { ok: true; changed: boolean; said: string; state: State };
export type Problem = { ok: false; error: string };
// The answer to a change of the history: also the list after it, and — after a correction — terms
// of it that look like names or jargon and are not in the dictionary yet.
export type HistoryDone = Done & { history: History; suggestions: string[] };

// A change the page can ask for: where it goes, and what is sent there.
export type Change =
  | { to: "dictionary"; action: "add" | "remove"; term: string }
  | { to: "replacements" | "snippets"; action: "put" | "remove"; phrase: string; text: string }
  | { to: "settings"; key: string; value: string | boolean };

// A change to one entry of the history: what was really said, that correction taken back, or the
// entry deleted with its recording and its correction. `count` is how many entries the answer lists.
export type HistoryChange = { id: string; count?: number } & ({ action: "correct"; correction: string } | { action: "uncorrect" | "delete" });

/** Hark answered, and the answer was no. The message is one sentence for the user. */
export class Refused extends Error {
  status: number;
  constructor(status: number, sentence: string) {
    super(sentence);
    this.status = status;
  }
}

/** No answer at all: Hark has quit, or its settings server has stopped after a quiet while. */
export class NotConnected extends Error {
  constructor() {
    super("Hark’s settings page is no longer connected.");
  }
}

let token = ""; // from the newest State
let asked = 0; // counts the requests that bring a State
let newest = 0; // the request that brought the token

function isObject(value: unknown): value is Record<string, unknown> {
  return typeof value === "object" && value !== null && !Array.isArray(value);
}

function isState(value: unknown): value is State {
  return isObject(value) && typeof value.token === "string" && Array.isArray(value.dictionary);
}

const UNREADABLE = "Hark’s answer could not be read.";

/** One request. With a body it is a change (POST), without one a question (GET). */
async function reach(path: string, body?: object): Promise<Response> {
  const address = new URL(path, document.baseURI).href;
  try {
    return await (body === undefined
      ? fetch(address, { cache: "no-store" })
      : fetch(address, {
          method: "POST",
          cache: "no-store",
          headers: { "Content-Type": "application/json", "X-Hark-Token": token },
          body: JSON.stringify(body),
        }));
  } catch {
    throw new NotConnected();
  }
}

/** What Hark refused a request with: its sentence, or one that names the status code. */
async function refusal(response: Response): Promise<Refused> {
  let answer: unknown = null;
  try {
    answer = await response.json();
  } catch {
    // not JSON: said below
  }
  const sentence = isObject(answer) && typeof answer.error === "string" && answer.error ? answer.error : `Hark answered with an error (${response.status}).`;
  return new Refused(response.status, sentence);
}

/** A request whose answer is a JSON object. */
async function ask(path: string, body?: object): Promise<Record<string, unknown>> {
  const response = await reach(path, body);
  if (!response.ok) throw await refusal(response);
  let answer: unknown = null;
  try {
    answer = await response.json();
  } catch {
    // not JSON: said below
  }
  if (!isObject(answer)) throw new Refused(response.status, UNREADABLE);
  return answer;
}

/** Takes the State out of an answer and keeps its token — unless a request that was sent later has
 *  been answered already (answers can arrive out of order), whose token is the newer one. */
function kept(state: unknown, request: number): State {
  if (!isState(state)) throw new Refused(200, UNREADABLE);
  if (request > newest) {
    newest = request;
    token = state.token;
  }
  return state;
}

/** Takes the History out of an answer. A field that is missing comes as "", false or nothing counted. */
function listed(history: unknown): History {
  if (!isObject(history) || !Array.isArray(history.entries)) throw new Refused(200, UNREADABLE);
  const text = (value: unknown): string => (typeof value === "string" ? value : "");
  const number = (value: unknown, otherwise = 0): number => (typeof value === "number" && value >= 0 ? value : otherwise);
  const entries = history.entries.filter(isObject).map((entry) => ({
    id: text(entry.id),
    time: text(entry.time),
    app: text(entry.app),
    kind: text(entry.kind),
    heard: text(entry.heard),
    text: text(entry.text),
    has_audio: entry.has_audio === true,
    correction: text(entry.correction),
  }));
  return {
    kept: history.kept === true,
    audio_kept: history.audio_kept === true,
    total: number(history.total, entries.length),
    corrected: number(history.corrected),
    audio_seconds: number(history.audio_seconds),
    entries,
  };
}

/** What every change is answered with. */
function done(answer: Record<string, unknown>, request: number): Done {
  return { ok: true, changed: answer.changed === true, said: typeof answer.said === "string" ? answer.said : "", state: kept(answer.state, request) };
}

/** Everything the page shows, except the history. */
export async function loadState(): Promise<State> {
  const request = (asked += 1);
  return kept(await ask("api/state"), request);
}

/** The newest dictations (50 unless a count from 1 to 500 is given). */
export async function loadHistory(count?: number): Promise<History> {
  return listed(await ask(count === undefined ? "api/history" : `api/history?count=${count}`));
}

/** The recording of one entry of the history, as the page plays it: fetched whole, like everything else. */
export async function loadRecording(id: string): Promise<Blob> {
  const response = await reach(`api/audio?id=${encodeURIComponent(id)}`);
  if (!response.ok) throw await refusal(response);
  try {
    return await response.blob();
  } catch {
    throw new Refused(response.status, UNREADABLE);
  }
}

/** Sends one change. The answer carries what to tell the user and the whole new state. */
export async function send(change: Change): Promise<Done> {
  const { to, ...body } = change;
  const request = (asked += 1);
  return done(await ask(`api/${to}`, body), request);
}

/** Sends one change to the history. The answer also carries the list as it is afterwards. */
export async function sendHistory(change: HistoryChange): Promise<HistoryDone> {
  const request = (asked += 1);
  const answer = await ask("api/history", change);
  const suggestions = Array.isArray(answer.suggestions) ? answer.suggestions.filter((term): term is string => typeof term === "string" && term !== "") : [];
  return { ...done(answer, request), history: listed(answer.history), suggestions };
}
