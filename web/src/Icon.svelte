<script lang="ts">
  // The page's small pictures, drawn here: the content policy lets it load none. Each is a path on a
  // grid of 16, stroked in the colour of the text around it; the two of the player are filled.
  const PATHS = {
    dictionary: "M2.5 3.6c1.8-.8 3.7-.7 5.5.3 1.8-1 3.7-1.1 5.5-.3v8.9c-1.8-.8-3.7-.7-5.5.3-1.8-1-3.7-1.1-5.5-.3V3.6ZM8 3.9v8.9",
    replacements: "M2.5 5.5h10.5M10.5 3 13 5.5 10.5 8M13.5 10.5H3M5.5 8 3 10.5 5.5 13",
    snippets: "M9 1.8 3.5 9H8l-1 5.2L12.5 7H8l1-5.2Z",
    settings: "M2.5 4.5h5.5M12 4.5h1.5M2.5 11.5H4M8 11.5h5.5M8 4.5a2 2 0 1 0 4 0 2 2 0 0 0-4 0ZM4 11.5a2 2 0 1 0 4 0 2 2 0 0 0-4 0Z",
    history: "M2.5 8a5.5 5.5 0 1 0 11 0 5.5 5.5 0 0 0-11 0ZM8 5v3l2 1.5",
    plus: "M8 3.5v9M3.5 8h9",
    x: "m4.5 4.5 7 7M11.5 4.5l-7 7",
    search: "M3 7a4 4 0 1 0 8 0 4 4 0 0 0-8 0ZM10 10l3.2 3.2",
    pencil: "m3 13 .6-2.9 7.3-7.3a1.2 1.2 0 0 1 1.7 0l.6.6a1.2 1.2 0 0 1 0 1.7l-7.3 7.3L3 13ZM9.8 3.9l2.3 2.3",
    trash: "M3 4.5h10M6.5 4.5V3h3v1.5M4.4 4.5l.6 8.5h6l.6-8.5M7 7v3.5M9 7v3.5",
    play: "M5.5 3.4v9.2l7.2-4.6-7.2-4.6Z",
    stop: "M4.6 4.6h6.8v6.8H4.6Z",
    refresh: "M13 8a5 5 0 1 1-1.5-3.6M13 2.8v2.7h-2.7",
    lock: "M4.5 7.5h7V13h-7ZM6 7.5v-2a2 2 0 0 1 4 0v2",
    undo: "M4 6.5h5.5a3 3 0 0 1 0 6H6.5M6.5 4 4 6.5 6.5 9",
    info: "M2.5 8a5.5 5.5 0 1 0 11 0 5.5 5.5 0 0 0-11 0ZM8 7.3v3.4M8 5.2v.1",
    down: "m4.5 6.5 3.5 3.5 3.5-3.5",
    up: "m4.5 9.5 3.5-3.5 3.5 3.5",
    off: "M3 3l10 10M5.2 5.3A5.5 5.5 0 0 0 2.5 8M8 2.5A5.5 5.5 0 0 1 13.5 8M10.8 10.7A5.5 5.5 0 0 1 8 13.5",
  } as const;
  const SOLID = ["play", "stop"];

  type Props = { name: keyof typeof PATHS };
  let { name }: Props = $props();
</script>

<svg class={["icon", SOLID.includes(name) && "solid"]} viewBox="0 0 16 16" width="16" height="16" aria-hidden="true"><path d={PATHS[name]} /></svg>
