<script lang="ts">
  // Replacements and snippets: both are a list of pairs — a phrase and the text it stands for —
  // with one form that adds a pair or changes one that is there: its text, or (after Edit) its phrase.
  import { tick } from "svelte";
  import type { Pair } from "./lib/api";
  import Icon from "./Icon.svelte";

  type Props = {
    name: string; // "replacement" or "snippet": for ids and the empty list
    about: string;
    first: string; // what the phrase is called
    second: string; // what the text is called
    lines: boolean; // whether the text may have several lines
    pairs: Pair[];
    limits: { phrase: number };
    sending: boolean;
    put: (phrase: string, text: string, from?: string) => Promise<boolean>; // from: the phrase that this pair had until now
    remove: (phrase: string) => Promise<boolean>;
  };
  let { name, about, first, second, lines, pairs, limits, sending, put, remove }: Props = $props();

  let phrase = $state("");
  let text = $state("");
  let phraseField: HTMLInputElement;
  let textField = $state<HTMLInputElement | HTMLTextAreaElement>();

  let editing = $state<string | null>(null); // the phrase of the pair that Edit put into the form

  /** A phrase as Hark listens for it: neither its spacing nor its capitals make a difference. */
  const cue = (typed: string): string => typed.trim().split(/\s+/).join(" ").toLowerCase();
  // A phrase that is in the list already: sending it changes that pair's text.
  const known = $derived(pairs.some((pair) => cue(pair.phrase) === cue(phrase)));
  // The pair that Edit opened, when the form now holds a phrase that is in no pair: sending it gives
  // that pair the new phrase.
  const renamed = $derived(!known && editing !== null && phrase.trim() !== "" && pairs.some((pair) => pair.phrase === editing) ? editing : null);
  // A text box instead of a one-line field: for snippets always; for a replacement only while one is
  // edited whose text has line breaks (the config file may hold one), which a one-line field would drop.
  let box = $state(false);

  async function submit(event: SubmitEvent): Promise<void> {
    event.preventDefault();
    if (sending) return;
    const sent = { phrase, text };
    if ((await put(phrase, text, renamed ?? undefined)) && phrase === sent.phrase && text === sent.text) {
      clear(); // (but not what was typed, or opened with Edit, while Hark was answering)
      phraseField.focus();
    }
  }

  function clear(): void {
    phrase = "";
    text = "";
    box = false;
    editing = null;
  }

  async function edit(pair: Pair): Promise<void> {
    editing = pair.phrase;
    phrase = pair.phrase;
    text = pair.text;
    box = pair.text.includes("\n");
    await tick(); // (the text field may have just become a text box)
    textField?.focus();
  }
</script>

<p class="about">{about}</p>

<form class={["pair", "card", "two"]} onsubmit={submit}>
  <label for={`${name}-phrase`}>{first}</label>
  <input id={`${name}-phrase`} type="text" bind:value={phrase} bind:this={phraseField} maxlength={limits.phrase} required autocomplete="off" spellcheck="false" />
  <label for={`${name}-text`}>{second}</label>
  <!-- No maxlength on the text: a browser cuts what is pasted to fit, without a word. Hark says when it is too long. -->
  {#if lines || box}
    <textarea id={`${name}-text`} rows="4" bind:value={text} bind:this={textField} required spellcheck="false"></textarea>
  {:else}
    <input id={`${name}-text`} type="text" bind:value={text} bind:this={textField} required autocomplete="off" spellcheck="false" />
  {/if}
  <div class="buttons">
    <button disabled={sending}>{known || renamed !== null ? "Change" : "Add"}</button>
    {#if phrase || text}<button type="button" onclick={clear}>Clear</button>{/if}
    {#if renamed !== null}<span class="hint">This takes the place of “{renamed}”. For a new {name} beside it, press Clear first.</span>{/if}
  </div>
</form>

<p class="count">{pairs.length === 0 ? `No ${name}s yet.` : pairs.length === 1 ? `1 ${name}` : `${pairs.length} ${name}s`}</p>

<ul class={["list", "rows", !pairs.length && "none"]}>
  {#each pairs as pair (pair.phrase)}
    <li class={[editing === pair.phrase && "open"]}>
      <div class="both">
        <span class="term">{pair.phrase}</span>
        <span class="text">{pair.text}</span>
      </div>
      <button class="round" aria-label={`Edit ${pair.phrase}`} onclick={() => edit(pair)}><Icon name="pencil" /><span class="unseen">Edit</span></button>
      <button class="round" disabled={sending} aria-label={`Remove ${pair.phrase}`} onclick={() => remove(pair.phrase)}><Icon name="trash" /><span class="unseen">Remove</span></button>
    </li>
  {/each}
</ul>
