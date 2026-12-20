<script lang="ts">
  // Hark's settings page: five sections chosen by tabs. This part talks to Hark and holds what it
  // said; the sections only show it and ask for changes.
  import { loadHistory, loadRecording, loadState, NotConnected, send, sendHistory, type Change, type Done, type History, type HistoryChange, type State } from "./lib/api";
  import Dictionary from "./Dictionary.svelte";
  import HistoryList from "./History.svelte";
  import Icon from "./Icon.svelte";
  import Mark from "./Mark.svelte";
  import Pairs from "./Pairs.svelte";
  import Settings from "./Settings.svelte";

  const TABS = [
    ["dictionary", "Dictionary"],
    ["replacements", "Replacements"],
    ["snippets", "Snippets"],
    ["settings", "Settings"],
    ["history", "History"],
  ] as const;
  type Tab = (typeof TABS)[number][0];
  type Table = "replacements" | "snippets";
  const STEP = 50; // history entries asked for, and how many more "Show more" asks for…
  const MOST = 500; // …up to this many
  const KEPT = ["history", "keep_audio"]; // the switches that the history tab shows as well: what is kept
  const QUIET = { text: "", error: false }; // a status line that says nothing
  const MINUTE = 60_000;

  /** The tab named in the address ("#snippets"), so that a reload stays on it. */
  function named(): Tab {
    const name = location.hash.slice(1);
    return TABS.find(([id]) => id === name)?.[0] ?? "dictionary";
  }

  let hark = $state.raw<State | null>(null); // what Hark last said; replaced whole with every answer
  let history = $state.raw<History | null>(null);
  let unread = $state(false); // the history was asked for and could not be loaded
  let connected = $state(true);
  let sending = $state(false); // a change is under way: nothing else can be changed meanwhile
  let said = $state.raw(QUIET); // the status line
  let trouble = $state.raw<typeof QUIET | null>(null); // what a load that failed put on the status line
  let tab = $state(named());
  let count = $state(STEP);
  let offers = $state.raw<string[]>([]); // terms of a correction that Hark suggests for the dictionary: buttons beside the status line
  let loading = false; // a reload is under way
  let changes = 0; // how many changes were sent: tells a reload that a change has overtaken it
  let looks = 0; // how often the history was asked for: tells an answer that a later one is on its way
  let asked = 0; // when Hark was last asked for anything that counts as use (Date.now())
  const off = $derived(sending || !connected); // nothing can be changed just now
  // The status line stays in view above a long list, the notice further down does not: so it says this too.
  const line = $derived(
    connected ? said : { text: `Hark’s settings page is no longer connected: choose Settings… in Hark’s menu to open it again.${hark ? " What you typed is still here, to copy." : ""}`, error: true },
  );

  function failed(error: unknown): void {
    if (error instanceof NotConnected) connected = false;
    else said = { text: error instanceof Error ? error.message : String(error), error: true };
  }

  /** Asks Hark again for everything that is shown. Called at the start, and whenever the window is
   *  looked at again (the menu may have changed the dictionary meanwhile) — but not while a request
   *  of the page's own is under way, whose answer is newer anyway. Fields being typed in are the
   *  sections' own and are not touched. */
  async function reload(): Promise<void> {
    if (loading || sending) return;
    loading = true;
    asked = Date.now();
    const before = changes;
    try {
      const state = await loadState();
      forget();
      connected = true;
      if (before === changes) hark = state; // (otherwise a change was sent meanwhile: its answer counts)
      if (tab === "history") await entries();
    } catch (error) {
      forget();
      failed(error);
      if (!(error instanceof NotConnected)) trouble = said;
    }
    loading = false;
  }

  /** Takes the problem of the load before off the status line: it is over, or about to be said anew. */
  function forget(): void {
    if (said === trouble) said = QUIET;
    trouble = null;
  }

  /** Typing is use as well: Hark's server stops after 15 minutes without a request, and a long text
   *  would otherwise be written into a page that has lost it. So, at most once a minute, typing asks. */
  function typing(): void {
    if (connected && Date.now() - asked > MINUTE) void reload();
  }

  /** Sends one change and shows what Hark said about it. Null when it was not done. */
  async function sent<Answer extends Done>(call: () => Promise<Answer>): Promise<Answer | null> {
    if (sending) return null;
    sending = true;
    changes += 1;
    asked = Date.now();
    let answer: Answer | null = null;
    try {
      answer = await call();
      hark = answer.state;
      said = { text: answer.said, error: false };
      offers = [];
    } catch (error) {
      failed(error);
    }
    sending = false;
    if (!answer && connected) void reload(); // show what is really there (this also fetches a fresh token)
    return answer;
  }

  /** One change to the dictionary, a table or a setting. True when it was done. */
  async function change(what: Change): Promise<boolean> {
    const done = (await sent(() => send(what))) !== null;
    if (done && tab === "history") void entries(); // (a switch there changes what the list says)
    return done;
  }

  /** One change to an entry of the history. The answer brings the list as it is afterwards. */
  async function amend(what: HistoryChange): Promise<boolean> {
    const answer = await sent(() => sendHistory({ ...what, count }));
    if (!answer) return false;
    history = answer.history;
    unread = false;
    offers = answer.suggestions;
    return true;
  }

  /** Adds a term that Hark suggested to the dictionary; the other suggestions stay. */
  async function accept(term: string): Promise<void> {
    const others = offers.filter((other) => other !== term);
    if (await change({ to: "dictionary", action: "add", term })) offers = others;
  }

  /** Puts a replacement or a snippet. `from` is the phrase of the pair that Edit opened, when the
   *  form came back with another phrase: then the old pair is removed after the new one is put — but
   *  only if the put did add a pair. (Hark may take the new phrase for one that is there already,
   *  the old one included, and change that one.) */
  async function put(to: Table, phrase: string, text: string, from?: string): Promise<boolean> {
    const before = hark?.[to].length ?? 0;
    if (!(await change({ to, action: "put", phrase, text }))) return false;
    const pairs = hark?.[to] ?? [];
    if (from !== undefined && pairs.length > before && pairs.some((pair) => pair.phrase === from)) {
      const first = said.text;
      if (await change({ to, action: "remove", phrase: from, text: "" })) said = { text: `${first} ${said.text}`, error: false };
    }
    return true;
  }

  /** Asks for the history. An answer that a change or a later question has overtaken is dropped:
   *  theirs is the newer list. */
  async function entries(): Promise<boolean> {
    const look = (looks += 1);
    const before = changes;
    try {
      const answer = await loadHistory(count);
      if (look === looks && before === changes) history = answer;
      unread = false;
      return true;
    } catch (error) {
      failed(error);
      unread = true;
      return false;
    }
  }

  async function refresh(): Promise<void> {
    if (await entries()) {
      said = { text: "History reloaded.", error: false };
      offers = [];
    }
  }

  function older(): void {
    count = Math.min(count + STEP, MOST);
    void entries();
  }

  /** The recording of one entry, to be played — or null, when what went wrong is on the status line. */
  async function recording(id: string): Promise<Blob | null> {
    asked = Date.now();
    try {
      return await loadRecording(id);
    } catch (error) {
      failed(error);
      if (connected) void entries(); // (the list may say that there is a recording where there is none any more)
      return null;
    }
  }

  function show(next: Tab): void {
    if (next === tab) return;
    tab = next;
    said = QUIET;
    offers = [];
    scrollTo(0, 0); // a section begins at its title
    if (tab === "history" && hark) void entries(); // every time it is chosen: there may have been a dictation since
  }

  // In a narrow window the tabs are one row that scrolls sideways: the chosen one is brought to its middle.
  $effect(() => {
    const chosen = hark && document.getElementById(`tab-${tab}`);
    const row = chosen && chosen.parentElement;
    if (!row) return;
    const [inner, outer] = [chosen.getBoundingClientRect(), row.getBoundingClientRect()];
    row.scrollLeft += inner.left + inner.width / 2 - (outer.left + outer.width / 2);
  });

  void reload();
</script>

<svelte:window onfocus={() => reload()} onhashchange={() => show(named())} />
<svelte:document
  oninput={typing}
  onvisibilitychange={() => {
    if (document.visibilityState === "visible") void reload();
  }}
/>

<header>
  <div class="brand">
    <Mark live={connected} />
    <h1>Hark <span>settings</span></h1>
  </div>
  {#if hark}
    <div class="tabs" role="tablist" aria-label="Sections">
      {#each TABS as [id, title] (id)}
        <button
          role="tab"
          id={`tab-${id}`}
          aria-selected={tab === id}
          aria-controls={`panel-${id}`}
          onclick={() => {
            location.hash = id;
            show(id);
          }}><Icon name={id} />{title}</button
        >
      {/each}
    </div>
  {/if}
  <!-- What Hark says about a change shows the way Hark's own notes do: in its pill, at the bottom. -->
  <div class="hud">
    <p class={["status", line.error && "error"]} role="status" aria-live="polite">
      {#key line}{#if line.text}<span class="flash">{line.error ? "Problem: " : ""}{line.text}</span>{/if}{/key}
    </p>
    {#if offers.length}
      <p class="offers">
        {#each offers as term (term)}
          <button disabled={off} onclick={() => accept(term)}><Icon name="plus" />Add “{term}” to the dictionary</button>
        {/each}
      </p>
    {/if}
  </div>
</header>

<main>
  {#if !connected}
    <div class="notice" role="alert">
      <Icon name="off" />
      <p><strong>Hark’s settings page is no longer connected.</strong></p>
      <p>
        Choose Settings… in Hark’s menu to open it again.
        {#if hark}Nothing can be changed from this page until then; what you typed into it is still here, to copy.{/if}
      </p>
      <p><button onclick={() => reload()}>Try again</button></p>
    </div>
  {/if}
  {#if !hark}
    {#if trouble}
      <p><button onclick={() => reload()}>Try again</button></p>
    {:else if connected}
      <p class="about">Loading…</p>
    {/if}
  {:else}
    {#if hark.problem}<p class="problem" role="alert">{hark.problem}</p>{/if}

    <div role="tabpanel" id="panel-dictionary" aria-labelledby="tab-dictionary" hidden={tab !== "dictionary"}>
      <h2 class="title">Dictionary</h2>
      <Dictionary
        terms={hark.dictionary}
        vocabulary={hark.vocabulary}
        limit={hark.limits.term}
        sending={off}
        add={(term) => change({ to: "dictionary", action: "add", term })}
        remove={(term) => change({ to: "dictionary", action: "remove", term })}
      />
    </div>

    <div role="tabpanel" id="panel-replacements" aria-labelledby="tab-replacements" hidden={tab !== "replacements"}>
      <h2 class="title">Replacements</h2>
      <Pairs
        name="replacement"
        about="Fix-ups applied to every dictation: when Hark writes the one, you get the other."
        first="When Hark writes"
        second="Replace with"
        lines={false}
        pairs={hark.replacements}
        limits={hark.limits}
        sending={off}
        put={(phrase, text, from) => put("replacements", phrase, text, from)}
        remove={(phrase) => change({ to: "replacements", action: "remove", phrase, text: "" })}
      />
    </div>

    <div role="tabpanel" id="panel-snippets" aria-labelledby="tab-snippets" hidden={tab !== "snippets"}>
      <h2 class="title">Snippets</h2>
      <Pairs
        name="snippet"
        about="Say the cue, get the text: alone as a whole dictation, or inside a sentence."
        first="When you say"
        second="Hark types"
        lines={true}
        pairs={hark.snippets}
        limits={hark.limits}
        sending={off}
        put={(phrase, text, from) => put("snippets", phrase, text, from)}
        remove={(phrase) => change({ to: "snippets", action: "remove", phrase, text: "" })}
      />
    </div>

    <div role="tabpanel" id="panel-settings" aria-labelledby="tab-settings" hidden={tab !== "settings"}>
      <h2 class="title">Settings</h2>
      <Settings choices={hark.choices} switches={hark.switches} sending={off} set={(key, value) => change({ to: "settings", key, value })} />
    </div>

    <div role="tabpanel" id="panel-history" aria-labelledby="tab-history" hidden={tab !== "history"}>
      <h2 class="title">History</h2>
      <HistoryList
        {history}
        {unread}
        limit={hark.limits.text}
        {connected}
        switches={hark.switches.filter((item) => KEPT.includes(item.key))}
        more={history !== null && history.entries.length >= count && history.total > history.entries.length && count < MOST}
        capped={history !== null && history.entries.length >= MOST && history.total > history.entries.length}
        sending={off}
        set={(key, value) => change({ to: "settings", key, value })}
        {refresh}
        {older}
        correct={(id, correction) => amend({ action: "correct", id, correction })}
        uncorrect={(id) => amend({ action: "uncorrect", id })}
        remove={(id) => amend({ action: "delete", id })}
        {recording}
        say={(text) => (said = { text, error: true })}
      />
    </div>
  {/if}
</main>

<footer>
  <p><Icon name="lock" />Everything here stays on this Mac.</p>
  <p class="credit">Qwen 4 clean-up is Powered by MTPLX<span class="dash">{" — "}</span><span class="where">github.com/youssofal/mtplx</span></p>
</footer>
