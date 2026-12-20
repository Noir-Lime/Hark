import { mount } from "svelte";
import App from "./App.svelte";

// (The style sheet, src/app.css, is named in index.html.)
mount(App, { target: document.getElementById("app")! });
