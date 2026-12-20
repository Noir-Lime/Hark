<script lang="ts">
  // One setting that is on or off, as a check box. A change is sent at once. Until Hark has answered,
  // the box shows what was chosen; after that it shows what Hark says — the old value again, if the
  // change failed.
  import { tick } from "svelte";
  import type { Switch } from "./lib/api";

  type Props = {
    item: Switch;
    where: string; // the section it is shown in: a switch can be on the page twice, an id cannot
    set: (key: string, value: boolean) => Promise<boolean>;
  };
  let { item, where, set }: Props = $props();

  let chosen = $state<boolean | null>(null); // the change that is under way

  async function change(event: Event & { currentTarget: HTMLInputElement }): Promise<void> {
    const control = event.currentTarget;
    chosen = control.checked;
    await set(item.key, control.checked);
    chosen = null;
    await tick();
    control.focus(); // (a control that is switched off for a moment loses the focus)
  }
</script>

<label class="pick switch">
  <input type="checkbox" checked={chosen ?? item.value} aria-describedby={item.hint ? `hint-${where}-${item.key}` : undefined} onchange={change} />
  <span><span class="name">{item.title}</span>{#if item.hint}<span class="hint" id={`hint-${where}-${item.key}`}><span class="dash">{" — "}</span>{item.hint}</span>{/if}</span>
</label>
