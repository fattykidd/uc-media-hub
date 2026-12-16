// Test page for uc-media-hub: shows what the hub serves, the way the Remote will ask for it.
"use strict";

const PAGE = 60;
const state = { library: null, sort: "name", loaded: 0, total: 0 };
const $ = (id) => document.getElementById(id);

async function api(path) {
  const response = await fetch(`/api/v1${path}`);
  const body = await response.json();
  if (!response.ok) throw new Error(body.error || `${response.status} ${response.statusText}`);
  return body;
}

function showError(error) {
  $("status").textContent = error.message;
  $("status").className = "status bad";
}

function el(tag, props = {}, ...children) {
  const node = Object.assign(document.createElement(tag), props);
  node.append(...children.filter((child) => child !== null && child !== undefined));
  return node;
}

function subtitleFor(item) {
  if (item.subtitle) return item.subtitle;
  if (item.kind === "series" && item.unplayed) return `${item.unplayed} unwatched`;
  return item.year ? String(item.year) : "";
}

function picture(src, label) {
  const fallback = () => el("div", { className: "placeholder", textContent: label });
  if (!src) return fallback();
  const img = el("img", { src, alt: "", loading: "lazy" });
  img.addEventListener("error", () => img.replaceWith(fallback()));
  return img;
}

function card(item, wide = false) {
  const src = wide ? item.still || item.backdrop : item.poster;
  const art = el("div", { className: "art" },
    picture(src, item.name),
    item.progress ? el("div", { className: "progress", style: `width:${item.progress}%` }) : null,
    item.unplayed ? el("div", { className: "badge", textContent: item.unplayed }) : null,
  );
  const button = el("button", { className: wide ? "card wide" : "card", title: item.name },
    art,
    el("div", { className: "name", textContent: item.name }),
    el("div", { className: "sub", textContent: subtitleFor(item) }),
  );
  button.addEventListener("click", () => showDetail(item.id).catch(showError));
  return button;
}

async function loadStatus() {
  const status = $("status");
  try {
    const { hub, jellyfin } = await api("/status");
    if (jellyfin.signed_in) {
      status.textContent = `Hub ${hub.version} · ${jellyfin.name} (Jellyfin ${jellyfin.version})`;
      status.className = "status ok";
      return true;
    }
    status.textContent = jellyfin.error || "Jellyfin is not answering";
  } catch (error) {
    status.textContent = error.message;
  }
  status.className = "status bad";
  return false;
}

async function loadLibraries() {
  const { libraries } = await api("/libraries");
  const nav = $("libraries");
  nav.replaceChildren(...libraries.map((library) => {
    const button = el("button", { textContent: library.name });
    button.addEventListener("click", () => openLibrary(library, button).catch(showError));
    return button;
  }));
  const first = libraries.findIndex((library) => ["movies", "shows"].includes(library.kind));
  if (first >= 0) await openLibrary(libraries[first], nav.children[first]);
}

async function loadContinue() {
  const { items } = await api("/continue?limit=20");
  $("continue").replaceChildren(...items.map((item) => card(item, true)));
  $("continue-section").hidden = items.length === 0;
}

async function openLibrary(library, button) {
  for (const other of $("libraries").children) other.classList.toggle("current", other === button);
  state.library = library;
  state.loaded = 0;
  $("wall-title").textContent = library.name;
  $("wall").replaceChildren();
  $("wall-section").hidden = false;

  const latest = await api(`/libraries/${library.id}/latest?limit=20`);
  $("latest").replaceChildren(...latest.items.map((item) => card(item)));
  $("latest-section").hidden = latest.items.length === 0;
  await loadMore();
}

async function loadMore() {
  const { id } = state.library;
  const page = await api(`/libraries/${id}/items?start=${state.loaded}&limit=${PAGE}&sort=${state.sort}`);
  if (state.library.id !== id) return; // switched library while loading
  $("wall").append(...page.items.map((item) => card(item)));
  state.loaded += page.items.length;
  state.total = page.total;
  $("wall-count").textContent = `${state.total} items`;
  $("more").hidden = state.loaded >= state.total;
}

async function showDetail(itemId) {
  const item = await api(`/items/${itemId}`);
  const facts = [item.year, item.runtime && `${item.runtime} min`, item.rating, item.score && `★ ${item.score}`].filter(Boolean);
  const media = [["Video", item.video], ["Audio", item.audio], ["Versions", item.versions > 1 ? item.versions : null], ["Genres", item.genres.join(", ")]]
    .filter(([, value]) => value);
  const body = $("detail-body");
  body.replaceChildren(
    el("div", { className: "detail-hero", style: item.backdrop || item.still ? `background-image:url('${item.backdrop || item.still}')` : "" }),
    el("div", { className: "detail-text" },
      el("h3", { textContent: item.name }),
      item.subtitle ? el("div", { className: "facts", textContent: item.subtitle }) : null,
      el("div", { className: "facts", textContent: facts.join(" · ") }),
      item.tagline ? el("p", { className: "tagline", textContent: item.tagline }) : null,
      item.overview ? el("p", { textContent: item.overview }) : null,
      media.length ? el("dl", {}, ...media.flatMap(([label, value]) => [el("dt", { textContent: label }), el("dd", { textContent: value })])) : null,
    ),
  );
  if (["series", "season", "collection"].includes(item.kind)) {
    const { items } = await api(`/items/${itemId}/children`);
    body.querySelector(".detail-text").append(el("h2", { textContent: "Inside" }), el("div", { className: "row" }, ...items.map((child) => card(child, item.kind === "season"))));
  }
  if (!$("detail").open) $("detail").showModal();
}

// ---------------------------------------------------------------------------
// Live connection: the same pattern the Remote will follow. Reconnect at once,
// then after 1, 2, 4 and up to 10 seconds; each new connection resubscribes.
// ---------------------------------------------------------------------------

const live = { socket: null, retry: 0, nextId: 1, log: [] };

function logLive(direction, message) {
  live.log.unshift(`${new Date().toLocaleTimeString()} ${direction} ${JSON.stringify(message)}`);
  live.log.length = Math.min(live.log.length, 50);
  $("live-log").textContent = live.log.join("\n");
  $("live-count").textContent = `(${live.log.length})`;
}

function setLive(text, state) {
  $("live").textContent = `Live: ${text}`;
  $("live").className = `live ${state}`;
}

function sendLive(msg, data) {
  const message = { kind: "req", id: live.nextId++, msg, data };
  logLive("→", message);
  live.socket.send(JSON.stringify(message));
}

function playingCard(source) {
  const art = el("div", { className: "art" },
    picture(source.art, source.title || source.name),
  );
  const state = source.state === "paused" ? "Paused · " : "";
  const button = el("button", { className: "card wide", title: `${source.title} on ${source.name}` },
    art,
    el("div", { className: "name", textContent: source.title || source.name }),
    el("div", { className: "sub", textContent: `${state}${source.name}${source.subtitle ? " · " + source.subtitle : ""}` }),
  );
  if (source.item_id) button.addEventListener("click", () => showDetail(source.item_id).catch(showError));
  return button;
}

// ---------------------------------------------------------------------------
// Activities: what the hub would do. Every run is a dry run for now.
// ---------------------------------------------------------------------------

const automation = { activities: [], problems: [], runs: [] };
const RESULT_CLASS = { "would do": "do", done: "do", skipped: "skip", problem: "bad" };

function activityCard(activity) {
  const action = (name, label) => {
    const button = el("button", { textContent: label, title: `${label} ${activity.name} (dry run)` });
    button.addEventListener("click", () => sendLive("run_activity", { id: activity.id, action: name }));
    return button;
  };
  return el("div", { className: "activity-card" },
    el("div", { className: "name", textContent: activity.name }),
    el("div", { className: "sub" },
      `Remote: ${activity.remote_activity}`,
      activity.on_remote === false ? el("span", { className: "missing", textContent: " (not on the Remote)" }) : "",
      ` · ${activity.mode.replace("_", " ")}`,
    ),
    el("div", { className: "actions" }, action("start", "Start"), action("off", "Off")),
  );
}

function runCard(run, open) {
  const time = new Date(run.started_at).toLocaleTimeString();
  const verb = run.action === "start" ? "Start" : "Off";
  const steps = run.steps.map((step) =>
    el("li", { className: RESULT_CLASS[step.result] || "" },
      el("span", { className: "result", textContent: step.result }),
      el("span", { textContent: step.step }),
      step.note ? el("span", { className: "note", textContent: step.note }) : "",
    ),
  );
  return el("details", { className: run.state === "problems" ? "run failed" : "run", open },
    el("summary", {},
      el("span", { textContent: `${verb} ${run.name}` }),
      el("span", { className: "muted", textContent: ` · ${time} · ${run.trigger} · ${run.mode.replace("_", " ")}` }),
      run.state === "problems" ? el("span", { className: "flag", textContent: " · problems" }) : "",
    ),
    el("ol", {}, ...steps),
  );
}

function showAutomation() {
  const { activities, problems, runs } = automation;
  $("activity-list").replaceChildren(...activities.map(activityCard));
  $("activity-problems").replaceChildren(...problems.map((problem) => el("li", { textContent: problem })));
  $("activity-problems").hidden = problems.length === 0;
  $("activity-empty").hidden = activities.length > 0 || problems.length > 0;
  $("runs").replaceChildren(...runs.map((run, index) => runCard(run, index === 0)));
  $("runs-title").hidden = runs.length === 0;
  $("activities-section").hidden = false;
}

function onLiveEvent(topic, data) {
  if (topic === "hub") {
    const jellyfin = data.jellyfin;
    if (jellyfin.live) setLive("on", "on");
    else setLive(jellyfin.error || "Jellyfin live updates are off", "off");
  } else if (topic === "now_playing") {
    $("playing").replaceChildren(...data.sources.map(playingCard));
    $("playing-section").hidden = data.sources.length === 0;
  } else if (topic === "activity") {
    const names = data.current.map((activity) => activity.name).join(", ");
    const stale = data.remote.configured && !data.remote.connected ? " (Remote asleep)" : "";
    $("activity").textContent = data.remote.configured ? `Activity: ${names || "none"}${stale}` : "";
  } else if (topic === "automation") {
    if (data.run) {
      automation.runs = [data.run, ...automation.runs].slice(0, 20);
    } else {
      Object.assign(automation, { activities: data.activities, problems: data.problems, runs: data.runs });
    }
    showAutomation();
  } else if (topic === "library" && !data.snapshot) {
    // Something was watched, resumed or added: refresh the rows that show it.
    loadContinue().catch(showError);
    if (state.library) {
      api(`/libraries/${state.library.id}/latest?limit=20`)
        .then(({ items }) => $("latest").replaceChildren(...items.map((item) => card(item))))
        .catch(showError);
    }
  }
}

function connectLive() {
  const scheme = location.protocol === "https:" ? "wss" : "ws";
  const socket = new WebSocket(`${scheme}://${location.host}/api/v1/ws`);
  live.socket = socket;
  socket.addEventListener("open", () => {
    live.retry = 0;
    sendLive("subscribe", { topics: ["hub", "library", "now_playing", "activity", "automation"] });
  });
  socket.addEventListener("message", (event) => {
    const message = JSON.parse(event.data);
    logLive("←", message);
    if (message.kind === "event") onLiveEvent(message.topic, message.data);
  });
  socket.addEventListener("close", () => {
    const wait = live.retry === 0 ? 0 : Math.min(10, 2 ** (live.retry - 1));
    live.retry += 1;
    setLive(wait ? `reconnecting in ${wait} s` : "reconnecting", "off");
    setTimeout(connectLive, wait * 1000);
  });
}

$("more").addEventListener("click", () => loadMore().catch(showError));
$("sort").addEventListener("change", (event) => {
  state.sort = event.target.value;
  if (state.library) openLibrary(state.library, document.querySelector(".libraries .current")).catch(showError);
});

connectLive();

(async () => {
  if (await loadStatus()) {
    await Promise.all([loadLibraries(), loadContinue()]).catch(showError);
  }
})();
