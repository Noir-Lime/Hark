<script lang="ts">
  // The dictionary: add a term, remove a term, look one up.
  type Props = {
    terms: string[];
    vocabulary: string[]; // terms from the config file: shown, not editable here
    limit: number;
    sending: boolean;
    add: (term: string) => Promise<boolean>;
    remove: (term: string) => Promise<boolean>;
  };
  let { terms, vocabulary, limit, sending, add, remove }: Props = $props();

  const CROWD = 12; // with more terms than this, a filter field appears

  let draft = $state("");
  let filter = $state("");
  let field: HTMLInputElement;

  const needle = $derived(terms.length > CROWD ? filter.trim().toLowerCase() : "");
  const shown = $derived(needle ? terms.filter((term) => term.toLowerCase().includes(needle)) : terms);
  const count = $derived(
    terms.length === 0 ? "No terms yet." : (needle ? `${shown.length} of ` : "") + (terms.length === 1 ? "1 term" : `${terms.length} terms`),
  );

  async function submit(event: SubmitEvent): Promise<void> {
    event.preventDefault();
    if (sending) return;
    const sent = draft;
    if ((await add(sent)) && draft === sent) {
      draft = ""; // ready for the next term (but what was typed while Hark was answering stays)
      field.focus();
    }
  }
</script>

<p class="about">Names and words that Hark should spell the way you write them here.</p>

<form class="line" onsubmit={submit}>
  <label for="term">Add a term</label>
  <input id="term" type="text" bind:value={draft} bind:this={field} maxlength={limit} required autocomplete="off" spellcheck="false" />
  <button disabled={sending}>Add</button>
</form>

<div class="line">
  <p class="count">{count}</p>
  {#if terms.length > CROWD}
    <label for="filter">Filter</label>
    <input id="filter" type="search" bind:value={filter} autocomplete="off" spellcheck="false" />
  {/if}
</div>

<ul class="list">
  {#each shown as term (term)}
    <li>
      <span class="term">{term}</span>
      <button disabled={sending} aria-label={`Remove ${term}`} onclick={() => remove(term)}>Remove</button>
    </li>
  {/each}
</ul>

{#if vocabulary.length}
  <h2>From the config file</h2>
  <p class="about">These come from the vocabulary setting in Hark’s config file. They are used like the terms above, and are not editable here.</p>
  <ul class="list">
    {#each vocabulary as term (term)}
      <li><span class="term">{term}</span></li>
    {/each}
  </ul>
{/if}
