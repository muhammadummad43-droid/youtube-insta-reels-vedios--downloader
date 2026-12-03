"use strict";
const $ = (id) => document.getElementById(id);
const LABELS = { 1080: "1080p", 720: "720p", 480: "480p", 360: "360p", mp3: "MP3" };
const ACTIVE = ["queued", "downloading", "processing"];
const rows = new Map();          // job id -> row element
const autoSave = new Set();      // jobs started from this page
let currentUrl = "";
let busy = false;
let polling = false;

// Storage can be blocked (private window); the app must still work.
const store = {
  get(key, fallback) {
    try { return JSON.parse(localStorage.getItem(key)) ?? fallback; } catch { return fallback; }
  },
  set(key, value) {
    try { localStorage.setItem(key, JSON.stringify(value)); } catch { /* not persisted */ }
  },
};

function el(tag, props = {}, ...children) {
  const node = Object.assign(document.createElement(tag), props);
  node.append(...children);
  return node;
}

function say(text, isError = false) {
  $("message").textContent = text;
  $("message").classList.toggle("error", isError);
}

async function api(path, { method = "GET", body } = {}) {
  const options = { method, signal: AbortSignal.timeout(90000), headers: { "X-Requested-With": "ytd" } };
  if (body) {
    options.headers["Content-Type"] = "application/json";
    options.body = JSON.stringify(body);
  }
  let response;
  try {
    response = await fetch(path, options);
  } catch (error) {
    throw new Error(error.name === "TimeoutError"
      ? "The request took too long. Please try again."
      : "Cannot reach the app. Is it still running?");
  }
  const data = response.status === 204 ? {} : await response.json().catch(() => ({}));
  if (!response.ok) throw new Error(data.error || "Something went wrong.");
  return data;
}

function clock(seconds) {
  const h = Math.floor(seconds / 3600);
  const m = Math.floor((seconds % 3600) / 60);
  const s = String(Math.floor(seconds % 60)).padStart(2, "0");
  return h ? `${h}:${String(m).padStart(2, "0")}:${s}` : `${m}:${s}`;
}

function bytes(value) {
  if (!value) return "";
  const mb = value / 1048576;
  if (mb >= 1024) return `${(mb / 1024).toFixed(1)} GB`;
  return `${mb < 10 ? mb.toFixed(1) : Math.round(mb)} MB`;
}

/* ---------- quality chips ---------- */
function drawQualities(sizes = {}) {
  const chosen = store.get("quality", "720");
  $("qualities").replaceChildren(...["1080", "720", "480", "360", "mp3"].map((value) => {
    const input = el("input", { type: "radio", name: "quality", value, checked: value === chosen });
    input.addEventListener("change", () => store.set("quality", value));
    const size = sizes[value] ? `~${bytes(sizes[value])}` : "\u2014";
    return el("label", { className: "chip" }, input,
      el("span", {}, LABELS[value], el("small", { textContent: size })));
  }));
}

const selectedQuality = () => document.querySelector("input[name=quality]:checked")?.value || "720";

/* ---------- search ---------- */
function links() {
  return [...new Set($("url").value.split(/\s+/).filter(Boolean))];
}

function grow() {
  $("url").style.height = "auto";
  $("url").style.height = `${$("url").scrollHeight}px`;
}

function resetResult() {
  $("result").hidden = true;
  say("");
  grow();
}

function setBusy(value) {
  busy = value;
  for (const id of ["find", "paste", "download", "url"]) $(id).disabled = value;
}

async function find(event) {
  event?.preventDefault();
  if (busy) return;
  const list = links();
  if (!list.length) return say("Paste a link first.", true);
  if (list.length > 20) return say("Up to 20 links at a time.", true);
  $("result").hidden = true;
  setBusy(true);
  try {
    if (list.length > 1) {
      showResult({ title: `${list.length} links ready`, channel: "All in the same quality", duration: 0 }, true);
      say("");
      return;
    }
    say("Finding the video...");
    $("skeleton").hidden = false;
    const video = await api("/api/info", { method: "POST", body: { url: list[0] } });
    currentUrl = list[0];
    showResult(video, false);
    say("");
  } catch (error) {
    say(error.message, true);
  } finally {
    $("skeleton").hidden = true;
    setBusy(false);
  }
}

function showResult(video, many) {
  $("title").textContent = video.title;
  $("meta").textContent = [video.channel, video.duration ? clock(video.duration) : ""].filter(Boolean).join(" \u00b7 ");
  $("thumb").hidden = !video.thumbnail;
  if (video.thumbnail) $("thumb").src = video.thumbnail;
  else $("thumb").removeAttribute("src");
  drawQualities(video.sizes);
  $("clipbox").hidden = many;
  $("clipbox").open = false;
  $("start").value = $("end").value = "";
  $("download").textContent = many ? "Download all" : "Download";
  $("result").hidden = false;
}

async function paste() {
  try {
    const text = (await navigator.clipboard.readText()).trim();
    if (!text) return say("The clipboard is empty.", true);
    $("url").value = text;
    resetResult();
    find();
  } catch {
    $("url").focus();
    say("Clipboard access was denied. Paste with Ctrl+V.", true);
  }
}

/* ---------- queue ---------- */
async function download() {
  if (busy) return;
  const list = links().length > 1 ? links() : [currentUrl];
  const clip = list.length === 1 && $("clipbox").open
    ? { start: $("start").value.trim(), end: $("end").value.trim() } : {};
  const quality = selectedQuality();
  const failed = [];
  let firstError = "";
  setBusy(true);
  say("Adding to the queue...");
  for (const url of list) {
    try {
      const { id } = await api("/api/downloads", { method: "POST", body: { url, quality, ...clip } });
      autoSave.add(id);
    } catch (error) {
      failed.push(url);
      firstError ||= error.message;
    }
  }
  setBusy(false);
  if (failed.length) {
    if (list.length > 1) $("url").value = failed.join("\n");
    say(list.length > 1 ? `${failed.length} link(s) could not be added: ${firstError}` : firstError, true);
    grow();
  } else {
    $("url").value = "";
    resetResult();
  }
  poll();
}

function statusText(job) {
  if (job.status === "queued") return "Waiting in queue";
  if (job.status === "processing") return `Preparing file... ${job.progress}%`;
  if (job.status === "done") return "Ready";
  if (job.status === "cancelled") return "Cancelled";
  if (job.status === "error") return job.error;
  return [`${job.progress}%`,
    job.speed ? `${bytes(job.speed)}/s` : "",
    job.eta != null ? `${clock(job.eta)} left` : ""].filter(Boolean).join(" \u00b7 ");
}

function saveFile(id) {
  el("a", { href: `/api/downloads/${id}/file`, download: "" }).click();
}

function createRow(job) {
  const title = el("strong");
  const status = el("small");
  const bar = el("progress", { max: 100 });
  bar.setAttribute("aria-label", "Download progress");
  const save = el("button", { type: "button", className: "secondary", textContent: "Save" });
  save.addEventListener("click", () => saveFile(job.id));
  const remove = el("button", { type: "button", className: "ghost" });
  remove.addEventListener("click", async () => {
    remove.disabled = true;
    autoSave.delete(job.id);
    try {
      await api(`/api/downloads/${job.id}`, { method: "DELETE" });
    } catch (error) {
      say(error.message, true);
    }
    remove.disabled = false;
    poll();
  });
  const row = el("li", {}, el("div", { className: "info" }, title, status, bar), save, remove);
  row.parts = { title, status, bar, save, remove };
  $("jobs").prepend(row);
  rows.set(job.id, row);
  return row;
}

function render(jobs) {
  const ids = new Set(jobs.map((job) => job.id));
  for (const [id, row] of rows) {
    if (!ids.has(id)) { row.remove(); rows.delete(id); }
  }
  for (const job of jobs) {
    const { title, status, bar, save, remove } = (rows.get(job.id) || createRow(job)).parts;
    const active = ACTIVE.includes(job.status);
    const clip = job.clip ? ` (clip ${clock(job.clip[0])} - ${job.clip[1] ? clock(job.clip[1]) : "end"})` : "";
    title.textContent = (job.title || job.url) + clip;
    status.textContent = `${LABELS[job.quality]} \u00b7 ${statusText(job)}`;
    status.className = job.status === "error" ? "error" : job.status === "done" ? "ok" : "";
    bar.hidden = !active;
    bar.value = job.progress;
    save.hidden = job.status !== "done";
    remove.textContent = active ? "Cancel" : "Remove";
    if (job.status === "done" && autoSave.delete(job.id)) {
      saveFile(job.id);
      remember(job);
    }
  }
  $("queue").hidden = !jobs.length;
}

async function poll() {
  if (polling) return;
  polling = true;
  let failures = 0;
  for (;;) {
    try {
      const { jobs } = await api("/api/downloads");
      failures = 0;
      render(jobs);
      if (!jobs.some((job) => ACTIVE.includes(job.status))) break;
    } catch (error) {
      if (++failures >= 5) { say(error.message, true); break; }
    }
    await new Promise((resolve) => setTimeout(resolve, 1000));
  }
  polling = false;
}

/* ---------- history ---------- */
function savedHistory() {
  const items = store.get("history", []);
  return Array.isArray(items) ? items.filter((i) => i && typeof i.url === "string") : [];
}

function remember(job) {
  const item = { url: job.url, title: job.title, quality: job.quality, at: Date.now() };
  const others = savedHistory().filter((i) => i.url !== item.url || i.quality !== item.quality);
  store.set("history", [item, ...others].slice(0, 30));
  drawHistory();
}

function drawHistory() {
  const items = savedHistory();
  $("history").replaceChildren(...items.map((item) => {
    const again = el("button", { type: "button", className: "secondary", textContent: "Again" });
    again.addEventListener("click", () => {
      if (busy) return;
      $("url").value = item.url;
      resetResult();
      window.scrollTo({ top: 0, behavior: "smooth" });
      find();
    });
    const when = new Date(item.at).toLocaleDateString("en-GB", { day: "numeric", month: "short" });
    return el("li", {}, el("div", { className: "info" },
      el("strong", { textContent: item.title || item.url }),
      el("small", { textContent: `${LABELS[item.quality] || ""} \u00b7 ${when}` })), again);
  }));
  $("empty").hidden = items.length > 0;
  $("clear").hidden = items.length === 0;
}

/* ---------- theme ---------- */
function applyTheme(theme) {
  document.documentElement.dataset.theme = theme;
  $("theme").textContent = theme === "dark" ? "Light" : "Dark";
  $("theme").setAttribute("aria-pressed", String(theme === "dark"));
}

$("theme").addEventListener("click", () => {
  const next = document.documentElement.dataset.theme === "dark" ? "light" : "dark";
  store.set("theme", next);
  applyTheme(next);
});
$("quit").addEventListener("click", async () => {
  if (!confirm("Quit the app? Running downloads will be stopped.")) return;
  try {
    await api("/api/shutdown", { method: "POST" });
    document.body.replaceChildren(el("main", {},
      el("p", { id: "message", textContent: "The app has stopped. You can close this tab now." })));
  } catch (error) {
    say(error.message, true);
  }
});
$("search").addEventListener("submit", find);
$("paste").addEventListener("click", paste);
$("download").addEventListener("click", download);
$("url").addEventListener("input", resetResult);
$("url").addEventListener("paste", () => setTimeout(find));
$("url").addEventListener("keydown", (event) => {
  if (event.key === "Enter" && !event.shiftKey) { event.preventDefault(); find(); }
});
$("clear").addEventListener("click", () => {
  if (confirm("Clear the entire history?")) { store.set("history", []); drawHistory(); }
});

applyTheme(store.get("theme", "light") === "dark" ? "dark" : "light");
drawHistory();
poll();
