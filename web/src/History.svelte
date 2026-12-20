<script lang="ts">
  // What was dictated, newest first — and the place to say that an entry came out wrong and what was
  // really said. Hark keeps that correction beside the entry's recording, to learn the voice from later.
  import { tick } from "svelte";
  import type { Entry, History, Switch as Setting } from "./lib/api";
  import { levels, type Wave } from "./lib/wave";
  import { compare } from "./lib/words";
  import Icon from "./Icon.svelte";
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
  // An entry is long when one of its texts has more characters than LONG, or more lines than LINES. It
  // is shown folded then — the first lines of each text, and a button for the rest — so that one long
  // dictation does not push every other one off the screen.
  const LONG = 600;
  const LINES = 8;
  const FIELD = 14; // the most lines the field of a correction shows at once (a longer text scrolls in it)

  // The correction fields that are open: an entry's id → what is typed there. They are kept here and
  // not in the list, so that a list that is loaded again leaves them as they are.
  let drafts = $state<Record<string, string>>({});
  // The entries whose field was opened or whose recording was played, as they were then. The list is
  // the newest entries only: each new dictation pushes the oldest off its end, and one that is being
  // corrected or played must not vanish with it — it is then shown after the list.
  let held = $state.raw<Record<string, Entry>>({});
  let taken = $state<Record<string, string>>({}); // corrections that were taken back on this page: "Wrong?" starts from them again
  let unfolded = $state<Record<string, boolean>>({}); // the long entries that were opened to their whole length
  let asking = $state<string | null>(null); // the entry whose Delete was clicked once
  let asked = 0; // when (Date.now())
  let waiting: ReturnType<typeof setTimeout> | undefined;
  let playing = $state<string | null>(null); // the entry whose recording is being fetched or played
  let player: HTMLAudioElement;
  let address = ""; // the recording that the player holds, as a blob address
  let wave = $state.raw<Wave | null>(null); // how loud that recording is from beginning to end, once that has been read from it
  let sounding = $state(false); // it has begun to sound

  const STAMP = /^(\d{4})-(\d\d)-(\d\d) (\d\d:\d\d)(:\d\d)$/; // an entry's time, as Hark writes it
  const DAY = new Intl.DateTimeFormat("en-US", { weekday: "long", month: "long", day: "numeric" });
  const DAY_OF_YEAR = new Intl.DateTimeFormat("en-US", { weekday: "long", month: "long", day: "numeric", year: "numeric" });

  /** "Today", "Yesterday", "Monday, December 14": the heading over the entries of one day. */
  function dayName(year: number, month: number, day: number): string {
    const now = new Date();
    const then = new Date(year, month - 1, day);
    const days = Math.round((new Date(now.getFullYear(), now.getMonth(), now.getDate()).getTime() - then.getTime()) / 86_400_000);
    return days === 0 ? "Today" : days === 1 ? "Yesterday" : (year === now.getFullYear() ? DAY : DAY_OF_YEAR).format(then);
  }

  const lengthy = (text: string): boolean => text.length > LONG || text.split("\n").length > LINES;
  const count = (text: string): number => text.split(/\s+/).filter(Boolean).length; // its words

  // Each entry with its key in the list: its id — with a number after it, should an id ever come twice.
  // With it, its time in parts (the day is said once, over the first entry of that day, and the row
  // shows the hour), which words a correction changed, whether it is long, and how many words its
  // longest text has.
  const rows = $derived.by(() => {
    const seen = new Map<string, number>();
    const listed = history?.entries ?? [];
    const beyond = [...new Set([...Object.keys(drafts), ...(playing ? [playing] : [])])].filter((id) => held[id] && !listed.some((entry) => entry.id === id)).map((id) => held[id]);
    let date = "";
    return [...listed, ...beyond].map((entry) => {
      const before = seen.get(entry.id) ?? 0;
      seen.set(entry.id, before + 1);
      const stamp = STAMP.exec(entry.time);
      const on = stamp ? `${stamp[1]}-${stamp[2]}-${stamp[3]}` : "";
      const day = stamp && on !== date ? dayName(Number(stamp[1]), Number(stamp[2]), Number(stamp[3])) : undefined;
      date = on;
      const basis = entry.kind === "command" ? entry.heard || entry.text : entry.text || entry.heard; // what the correction took the place of
      const texts = [entry.text, entry.heard === entry.text ? "" : entry.heard, entry.correction]; // the ones that are shown
      return { entry, key: before ? `${entry.id} ${before}` : entry.id, stamp, day, basis, changed: entry.correction ? compare(basis, entry.correction) : null, long: texts.some(lengthy), words: Math.max(...texts.map(count)) };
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

  /** How many lines the field of a correction shows: about as many as its text takes, from 3 to FIELD. */
  function lines(text: string): number {
    const taken = text.split("\n").reduce((sum, line) => sum + Math.max(1, Math.ceil(line.length / 80)), 0);
    return Math.min(FIELD, Math.max(3, taken + 1));
  }

  /** Opens a long entry to its whole length, or folds it again. Folded, it is brought into view: the
   *  button that folds it stands where one has read to, which may be many screens below its beginning. */
  async function fold(entry: Entry, button: Element): Promise<void> {
    if (!unfolded[entry.id]) {
      unfolded[entry.id] = true;
      return;
    }
    delete unfolded[entry.id];
    const row = button.closest("li");
    await tick();
    row?.scrollIntoView({ block: "nearest" });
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
    wave = null;
    sounding = false;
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
    void levels(sound).then((found) => {
      if (address === mine) wave = found;
    });
    try {
      await player.play();
      if (address === mine) sounding = true;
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

{#snippet bars(shape: Wave, played: boolean)}
  <svg class={[played && "played"]} style:animation-duration={played ? `${shape.seconds}s` : undefined} viewBox={`0 0 ${shape.bars.length * 5 - 2} 32`} width={shape.bars.length * 5 - 2} height="32" preserveAspectRatio="none">
    {#each shape.bars as level, index (index)}
      {@const tall = Math.max(2, level * 28)}
      <rect x={index * 5} y={16 - tall / 2} width="3" height={tall} rx="1.5" />
    {/each}
  </svg>
{/snippet}

<p class="about">What you dictated, newest first. Where Hark got one wrong, say what you really said.</p>

<audio bind:this={player} onended={stop} onerror={unplayed}></audio>

<div class="line">
  <p class="count">{summary}</p>
  <button class="quiet" disabled={sending} onclick={refresh}><Icon name="refresh" />Refresh</button>
</div>
{#if history}
  {#if switches.length}
    <fieldset disabled={sending}>
      <legend>What is kept</legend>
      <div class="switches">
        {#each switches as item (item.key)}
          <Switch {item} where="history" {set} />
        {/each}
      </div>
    </fieldset>
  {/if}
  {#if history.total === 0 && sound}<p class="about">These recordings have no entry here. They are in Hark’s folder, under “kept”.</p>{/if}
  <p class={["about", "keeping", history.kept && "on"]}>
    {#if !history.kept}
      History is off: new dictations are not being added.{history.total ? " What is listed here was kept before." : ""}
    {:else if history.audio_kept}
      New dictations are added here, each with its recording.
    {:else}
      New dictations are added here, without their recordings.
    {/if}
  </p>

  <ol class="list entries">
    {#each rows as { entry, key, stamp, day, basis, changed, long, words } (key)}
      {@const editing = drafts[entry.id] !== undefined}
      {@const whole = unfolded[entry.id] === true}
      <li class={[entry.kind === "command" && "command", entry.has_audio && "sound", playing === entry.id && "playing", long && "long", long && !whole && "folded"]} data-day={day}>
        <p class="when">
          {#each [["time", entry.time], ["app", entry.app], ["kind", entry.kind]].filter(([, text]) => text) as [what, text], index (what)}{#if index}<span class="dot">{" · "}</span>{/if}{#if what === "time" && stamp}<span class="time"><span class="date">{`${stamp[1]}-${stamp[2]}-${stamp[3]} `}</span>{stamp[4]}<span class="seconds">{stamp[5]}</span></span>{:else}<span class={what}>{text}</span>{/if}{/each}
        </p>
        {#if entry.text}<p class="text">{#if changed && entry.text === basis}{#each changed.was as piece, index (index)}{#if piece.changed}<del>{piece.text}</del>{:else}{piece.text}{/if}{/each}{:else}{entry.text}{/if}</p>{/if}
        {#if entry.heard && entry.heard !== entry.text}
          <p class="heard"><span class="tag">Heard:</span> {#if changed && entry.heard === basis}{#each changed.was as piece, index (index)}{#if piece.changed}<del>{piece.text}</del>{:else}{piece.text}{/if}{/each}{:else}{entry.heard}{/if}</p>
        {/if}
        {#if entry.correction}
          <p class="said"><strong>You said:</strong> {#if changed}{#each changed.now as piece, index (index)}{#if piece.changed}<ins>{piece.text}</ins>{:else}{piece.text}{/if}{/each}{:else}{entry.correction}{/if}</p>
        {/if}
        {#if long}
          <button class="fold" aria-expanded={whole} aria-label={`${whole ? "Show less" : "Show all"} ${entry.time}`} onclick={(event) => fold(entry, event.currentTarget)}
            >{whole ? "Show less" : words > 1 ? `Show all ${words.toLocaleString("en-US")} words` : "Show all"}<Icon name={whole ? "up" : "down"} /></button
          >
        {/if}
        {#if playing === entry.id}
          <div class={["wave", sounding && "sounding"]} aria-hidden="true">
            {#if wave}
              {@render bars(wave, false)}
              {@render bars(wave, true)}
            {/if}
          </div>
        {/if}
        {#if editing}
          <form class="pair card" onsubmit={(event) => save(event, entry)}>
            <label for={`said-${key}`}>What you actually said</label>
            <textarea id={`said-${key}`} rows={lines(drafts[entry.id] ?? "")} bind:value={drafts[entry.id]} autocomplete="off" spellcheck="false"></textarea>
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
            <button class="player" disabled={!connected && playing !== entry.id} aria-label={`${playing === entry.id ? "Stop" : "Play"} ${entry.time}`} onclick={() => play(entry)}
              ><Icon name={playing === entry.id ? "stop" : "play"} /><span class="unseen">{playing === entry.id ? "Stop" : "Play"}</span></button
            >
          {/if}
          <span class="acts">
            {#if !editing}
              <button class="mark quiet" aria-label={`${entry.correction ? "Edit" : "Wrong?"} ${entry.time}`} onclick={(event) => open(entry, event.currentTarget)}
                >{entry.correction ? "Edit" : "Wrong?"}</button
              >
              {#if entry.correction}
                <button class="quiet" disabled={sending} aria-label={`Not wrong after all ${entry.time}`} onclick={(event) => unmark(entry, event.currentTarget)}>Not wrong after all</button>
              {/if}
            {/if}
            <button class={["quiet", asking === entry.id ? "sure" : "danger"]} disabled={sending} aria-label={`${asking === entry.id ? "Really delete?" : "Delete"} ${entry.time}`} onclick={(event) => erase(entry, event)}
              >{asking === entry.id ? "Really delete?" : "Delete"}</button
            >
          </span>
        </div>
      </li>
    {/each}
  </ol>
  {#if more}
    <p class="more"><button disabled={sending} onclick={older}>Show more</button></p>
  {:else if capped}
    <p class="about">The newest {history.entries.length} of {history.total} are shown. The older ones come into view as newer ones are deleted.</p>
  {/if}
{/if}
