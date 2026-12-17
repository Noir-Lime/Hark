<script lang="ts">
  // What was dictated, newest first — and the place to say that an entry came out wrong and what was
  // really said. Hark keeps that correction beside the entry's recording, to learn the voice from later.
  import { tick } from "svelte";
  import type { Entry, History, Switch as Setting } from "./lib/api";
  import Switch from "./Switch.svelte";

  type Props = {
    history: History | null; // null until it has been loaded
    unread: boolean; // the history could not be loaded, and the status line says why
    switches: Setting[]; // Keep history and Keep recordings: shown here too, because their effect is seen here
    more: boolean; // whether older entries can be asked for
    capped: boolean; // there are older entries, but as many are shown as the page ever shows
    limit: number; // the most characters a correction may have
    sending: boolean;
    connected: boolean; // whether Hark can still be reached: a recording cannot be fetched otherwise
    set: (key: string, value: boolean) => Promise<boolean>;
    refresh: () => void;
    older: () => void;
    correct: (id: string, correction: string) => Promise<boolean>;
    uncorrect: (id: string) => Promise<boolean>;
    remove: (id: string) => Promise<boolean>;
    recording: (id: string) => Promise<Blob | null>; // null: it could not be fetched, and that has been said
    say: (problem: string) => void; // puts a problem on the status line
  };
  let { history, unread, switches, more, capped, limit, sending, connected, set, refresh, older, correct, uncorrect, remove, recording, say }: Props = $props();

  const WAIT = 4000; // how long "Really delete?" waits for its second click (milliseconds)
  const DOUBLE = 500; // a double click is one click: its second half, this soon after the first, does not answer "Really delete?"

  // The correction fields that are open: an entry's id → what is typed there. They are kept here and
  // not in the list, so that a list that is loaded again leaves them as they are.
  let drafts = $state<Record<string, string>>({});
  // The entries whose field was opened or whose recording was played, as they were then. The list is
  // the newest entries only: each new dictation pushes the oldest off its end, and one that is being
  // corrected or played must not vanish with it — it is then shown after the list.
  let held = $state.raw<Record<string, Entry>>({});
  let taken = $state<Record<string, string>>({}); // corrections that were taken back on this page: "Wrong?" starts from them again
  let asking = $state<string | null>(null); // the entry whose Delete was clicked once
  let asked = 0; // when (Date.now())
  let waiting: ReturnType<typeof setTimeout> | undefined;
  let playing = $state<string | null>(null); // the entry whose recording is being fetched or played
  let player: HTMLAudioElement;
  let address = ""; // the recording that the player holds, as a blob address

  // Each entry with its key in the list: its id — with a number after it, should an id ever come twice.
  const rows = $derived.by(() => {
    const seen = new Map<string, number>();
    const listed = history?.entries ?? [];
    const beyond = [...new Set([...Object.keys(drafts), ...(playing ? [playing] : [])])].filter((id) => held[id] && !listed.some((entry) => entry.id === id)).map((id) => held[id]);
    return [...listed, ...beyond].map((entry) => {
      const before = seen.get(entry.id) ?? 0;
      seen.set(entry.id, before + 1);
      return { entry, key: before ? `${entry.id} ${before}` : entry.id };
    });
  });

  /** "40 s", "14 min", "2 h 5 min". */
  function duration(seconds: number): string {
    if (seconds < 59.5) return `${Math.max(1, Math.round(seconds))} s`;
    const minutes = Math.round(seconds / 60);
    return minutes < 60 ? `${minutes} min` : `${Math.floor(minutes / 60)} h ${minutes % 60} min`;
  }

  const sound = $derived(history && history.audio_seconds > 0 ? `${duration(history.audio_seconds)} of recordings kept` : "");
  const summary = $derived(
    !history
      ? unread
        ? "The history could not be loaded."
        : "Loading…"
      : history.total === 0
        ? sound
          ? `No dictations listed · ${sound}`
          : "No dictations yet."
        : [history.total === 1 ? "1 dictation" : `${history.total} dictations`, `${history.corrected} corrected`, sound].filter(Boolean).join(" · "),
  );

  /** What Hark has for an entry now: its correction, or else what Hark typed — for a command, the
   *  instruction it heard. */
  function saved(entry: Entry): string {
    return entry.correction || (entry.kind === "command" ? entry.heard || entry.text : entry.text || entry.heard);
  }

  /** What a correction starts from: that — or the correction that was taken back here a while ago. */
  function start(entry: Entry): string {
    return entry.correction || taken[entry.id] || saved(entry);
  }

  /** Whether the field of this entry holds nothing to save. */
  function idle(entry: Entry): boolean {
    const typed = (drafts[entry.id] ?? "").trim();
    return typed === "" || typed === saved(entry).trim();
  }

  /** How many characters a correction has, as Hark counts them. */
  function size(text: string): number {
    return [...text.trim()].length;
  }

  /** Moves the focus to a control of an entry, once the page shows it: a button that was pressed may
   *  be gone by then, and the focus with it. */
  async function move(row: Element | null, to: string): Promise<void> {
    await tick();
    row?.querySelector<HTMLElement>(to)?.focus();
  }

  function open(entry: Entry, button: Element): void {
    held = { ...held, [entry.id]: entry };
    drafts[entry.id] = start(entry);
    void move(button.closest("li"), "textarea");
  }

  function close(entry: Entry, row: Element | null): void {
    delete drafts[entry.id];
    void move(row, ".mark");
  }

  async function save(event: SubmitEvent, entry: Entry): Promise<void> {
    event.preventDefault();
    if (sending || idle(entry)) return;
    const row = (event.currentTarget as Element).closest("li");
    const sent = drafts[entry.id];
    // (What was typed while Hark was answering stays in the field, and the field stays open.)
    if ((await correct(entry.id, sent)) && drafts[entry.id] === sent) close(entry, row);
  }

  async function unmark(entry: Entry, button: Element): Promise<void> {
    const row = button.closest("li");
    const was = entry.correction;
    if (!(await uncorrect(entry.id))) return;
    taken[entry.id] = was; // one click took it back, and Hark keeps nothing of it: here it is not lost until the page is closed
    void move(row, ".mark");
  }

  /** Delete asks once, in place: the first click turns the button into "Really delete?", the second
   *  one — if it comes in time — deletes. The second half of a double click is no second click. */
  async function erase(entry: Entry, click: MouseEvent): Promise<void> {
    if (asking === entry.id && click.detail > 1 && Date.now() - asked < DOUBLE) return;
    clearTimeout(waiting);
    if (asking !== entry.id) {
      asking = entry.id;
      asked = Date.now();
      waiting = setTimeout(() => (asking = null), WAIT);
      return;
    }
    asking = null;
    if (playing === entry.id) stop();
    if (await remove(entry.id)) delete drafts[entry.id];
  }

  /** Stops the player and lets go of its recording. */
  function stop(): void {
    playing = null;
    player.pause();
    player.removeAttribute("src");
    player.load();
    if (address) URL.revokeObjectURL(address);
    address = "";
  }

  /** Play — or, on the entry that is playing, Stop. One recording plays at a time. */
  async function play(entry: Entry): Promise<void> {
    const id = entry.id;
    const again = playing === id;
    // The player is touched here, in the click itself, and it is always the same one: some browsers
    // let a page play sound only on a player that a click has used — and the recording comes later.
    stop();
    if (again) return;
    held = { ...held, [id]: entry };
    playing = id;
    const sound = await recording(id);
    if (playing !== id || address) return; // stopped meanwhile, or asked for twice
    if (!sound) {
      playing = null;
      return;
    }
    const mine = (address = URL.createObjectURL(sound));
    player.src = mine;
    try {
      await player.play();
    } catch {
      if (address === mine) unplayed(); // (not when it was stopped before it began)
    }
  }

  function unplayed(): void {
    if (!address) return;
    stop();
    say("The browser could not play that recording.");
  }
</script>

<audio bind:this={player} onended={stop} onerror={unplayed}></audio>

<div class="line">
  <p class="count">{summary}</p>
  <button disabled={sending} onclick={refresh}>Refresh</button>
</div>
{#if history}
  {#if switches.length}
    <fieldset disabled={sending}>
      <legend>What is kept</legend>
      {#each switches as item (item.key)}
        <Switch {item} where="history" {set} />
      {/each}
    </fieldset>
  {/if}
  {#if history.total === 0 && sound}<p class="about">These recordings have no entry here. They are in Hark’s folder, under “kept”.</p>{/if}
  <p class="about">
    {#if !history.kept}
      History is off: new dictations are not being added.{history.total ? " What is listed here was kept before." : ""}
    {:else if history.audio_kept}
      New dictations are added here, each with its recording.
    {:else}
      New dictations are added here, without their recordings.
    {/if}
  </p>

  <ol class="list entries">
    {#each rows as { entry, key } (key)}
      {@const editing = drafts[entry.id] !== undefined}
      <li>
        <p class="when">{[entry.time, entry.app, entry.kind].filter(Boolean).join(" · ")}</p>
        {#if entry.text}<p class="text">{entry.text}</p>{/if}
        {#if entry.heard && entry.heard !== entry.text}<p class="heard">Heard: {entry.heard}</p>{/if}
        {#if entry.correction}<p class="said"><strong>You said:</strong> {entry.correction}</p>{/if}
        {#if editing}
          <form class="pair" onsubmit={(event) => save(event, entry)}>
            <label for={`said-${key}`}>What you actually said</label>
            <textarea id={`said-${key}`} rows="3" bind:value={drafts[entry.id]} autocomplete="off" spellcheck="false"></textarea>
            {#if size(drafts[entry.id] ?? "") > limit}
              <p class="hint">A correction can be at most {limit.toLocaleString("en-US")} characters; this has {size(drafts[entry.id] ?? "").toLocaleString("en-US")}.</p>
            {/if}
            <div class="buttons">
              <button disabled={sending || idle(entry)} aria-label={`Save ${entry.time}`}>Save</button>
              <button type="button" aria-label={`Cancel ${entry.time}`} onclick={(event) => close(entry, event.currentTarget.closest("li"))}>Cancel</button>
            </div>
          </form>
        {/if}
        <div class="buttons">
          {#if entry.has_audio}
            <button disabled={!connected && playing !== entry.id} aria-label={`${playing === entry.id ? "Stop" : "Play"} ${entry.time}`} onclick={() => play(entry)}
              >{playing === entry.id ? "Stop" : "Play"}</button
            >
          {/if}
          {#if !editing}
            <button class="mark" aria-label={`${entry.correction ? "Edit" : "Wrong?"} ${entry.time}`} onclick={(event) => open(entry, event.currentTarget)}
              >{entry.correction ? "Edit" : "Wrong?"}</button
            >
            {#if entry.correction}
              <button disabled={sending} aria-label={`Not wrong after all ${entry.time}`} onclick={(event) => unmark(entry, event.currentTarget)}>Not wrong after all</button>
            {/if}
          {/if}
          <button disabled={sending} aria-label={`${asking === entry.id ? "Really delete?" : "Delete"} ${entry.time}`} onclick={(event) => erase(entry, event)}
            >{asking === entry.id ? "Really delete?" : "Delete"}</button
          >
        </div>
      </li>
    {/each}
  </ol>
  {#if more}
    <p><button disabled={sending} onclick={older}>Show more</button></p>
  {:else if capped}
    <p class="about">The newest {history.entries.length} of {history.total} are shown. The older ones come into view as newer ones are deleted.</p>
  {/if}
{/if}
