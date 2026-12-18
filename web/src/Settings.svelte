<script lang="ts">
  // The settings with one of several values (radio buttons) and those that are on or off (check boxes:
  // Switch.svelte). A change is sent at once. Until Hark has answered, the control shows what was chosen
  // and cannot be changed; after that it shows what Hark says — the old value again, if the change failed.
  import { tick } from "svelte";
  import type { Choice, Switch as Setting } from "./lib/api";
  import Icon from "./Icon.svelte";
  import Switch from "./Switch.svelte";

  type Props = {
    choices: Choice[];
    switches: Setting[];
    sending: boolean;
    set: (key: string, value: string | boolean) => Promise<boolean>;
  };
  let { choices, switches, sending, set }: Props = $props();

  let chosen = $state<{ key: string; value: string } | null>(null); // the choice that is under way

  function shown(key: string, value: string): string {
    return chosen?.key === key ? chosen.value : value;
  }

  async function change(event: Event, key: string, value: string): Promise<void> {
    const control = event.currentTarget as HTMLInputElement;
    chosen = { key, value };
    await set(key, value);
    chosen = null;
    await tick();
    control.focus(); // (a control that is switched off for a moment loses the focus)
  }

  const DASH = " — ";

  /** An option's title is its name, a dash, and what it does: "Light — fillers, corrections, grammar, lists". */
  function named(title: string): [string, string] {
    const at = title.indexOf(DASH);
    return at < 0 ? [title, ""] : [title.slice(0, at), title.slice(at + DASH.length)];
  }
</script>

<p class="about">A change here applies at once, from the next dictation on.</p>

{#each choices as choice (choice.key)}
  <fieldset disabled={sending}>
    <legend>{choice.title}</legend>
    {#if choice.note}<p class="hint aside"><Icon name="info" />{choice.note}</p>{/if}
    <div class="options">
      {#each choice.options as option (option.value)}
        {@const [name, does] = named(option.title)}
        <label class="pick option">
          <input
            type="radio"
            name={choice.key}
            value={option.value}
            checked={shown(choice.key, choice.value) === option.value}
            onchange={(event) => change(event, choice.key, option.value)}
          />
          <span><span class="name">{name}</span>{#if does}<span class="dash">{DASH}</span><span class="does">{does}</span>{/if}</span>
        </label>
      {/each}
    </div>
  </fieldset>
{/each}

{#if switches.length}
  <fieldset disabled={sending}>
    <legend>On or off</legend>
    <div class="switches">
      {#each switches as item (item.key)}
        <Switch {item} where="settings" {set} />
      {/each}
    </div>
  </fieldset>
{/if}
