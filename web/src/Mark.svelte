<script lang="ts">
  // Hark's own sign: the pill that shows at the bottom of the screen while it listens — a dark capsule,
  // the red dot, fifteen level bars (hark.py: HUDView), in the same measures. The bars stir when the
  // page opens and while a recording plays; without Hark behind the page the dot goes out.
  const LEVELS = [0.3, 0.55, 0.85, 0.6, 1, 0.75, 0.4, 0.9, 0.65, 0.3, 0.7, 0.45, 0.2, 0.4, 0.15]; // one spoken phrase
  const TALLEST = 20; // of the pill's 32

  type Props = { live: boolean }; // whether Hark answers
  let { live }: Props = $props();
</script>

<svg class={["sign", !live && "out"]} viewBox="0 0 136 32" width="102" height="24" aria-hidden="true">
  <rect class="pill" x="0.5" y="0.5" width="135" height="31" rx="15.5" />
  <circle class="dot" cx="18" cy="16" r="4" />
  {#each LEVELS as level, index (index)}
    {@const tall = Math.max(3, level * TALLEST)}
    <rect class="bar" x={32 + index * 6} y={16 - tall / 2} width="3" height={tall} rx="1.5" />
  {/each}
</svg>
