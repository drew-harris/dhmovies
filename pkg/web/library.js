"use strict";

// Library and Downloads share the same per-file controls. The Blood app owns
// the live job meter and job actions, including jobs with no personal files.
const button = "inline-flex items-center justify-center rounded-lg px-3 py-1.5 text-sm font-medium pointer-coarse:min-h-11 ";
const primary = button + "bg-ink text-paper hover:bg-white";
const secondary = button + "text-ink inset-ring inset-ring-white/15 hover:bg-white/10";
const quiet = button + "text-soft hover:bg-white/10 hover:text-ink";
const actions = "flex min-w-0 flex-wrap items-center gap-2";
const muted = "text-sm text-soft";
const wrap = "min-w-0 wrap-anywhere";
const key = r => r.id + "/" + r.file;
const short = r => r.id.slice(0, 8) + " · File " + r.file;
const basename = r => r.name.split("/").pop();
const bytes = n => n >= 2 ** 30 ? `${(n / 2 ** 30).toFixed(2)} GiB` : `${(n / 2 ** 20).toFixed(1)} MiB`;
const join = parts => parts.filter(Boolean).join(" · ");
const cardName = card => card.name + (card.year ? ` (${card.year})` : "");
const title = r => r.card?.kind === "film" ? cardName(r.card) : readable(basename(r)) || short(r);
const movieId = r => r.card?.kind === "series" ? "" : r.card?.id || r.title;

// Like web.release.readable, keep the filename intact in Source and only
// simplify the heading. Never use these words to assign a catalog ID.
function readable(file) {
  const stem = file.replace(/\.[a-z0-9]{2,4}$/i, "");
  const words = /\s/.test(stem) ? stem : stem.replace(/[._]+/g, " ");
  return words.replace(/[ ._-]+[[(]?(?:\d{3,4}[pi]|4k|uhd|bluray|web[- .]?dl|x26[45]|hevc|hdr)\b.*/i, "").trim() || stem;
}

function edition(r) {
  const q = r.quality || {};
  return join([q.resolution === "2160p" ? "4K" : q.resolution,
    {h264:"H.264", hevc:"HEVC", av1:"AV1"}[q.codec], q.hdr && "HDR", bytes(r.size)]);
}

function el(tag, classes, text) {
  const node = document.createElement(tag);
  node.className = classes;
  if (text) node.textContent = text;
  return node;
}

function link(label, href, classes = secondary) {
  const a = el("a", classes, label);
  a.href = href;
  return a;
}

function control(label, click, classes = secondary) {
  const b = el("button", classes, label);
  b.type = "button";
  b.onclick = click;
  return b;
}

function poster(id, size) {
  const tile = el("span", size + " relative flex aspect-2/3 shrink-0 items-center justify-center overflow-hidden rounded-lg bg-raised text-white/20 outline-1 -outline-offset-1 outline-white/10");
  tile.setAttribute("aria-hidden", "true");
  const film = document.createElementNS("http://www.w3.org/2000/svg", "svg");
  film.setAttribute("viewBox", "0 0 24 24");
  film.setAttribute("class", "size-7 fill-none stroke-current");
  const path = document.createElementNS(film.namespaceURI, "path");
  path.setAttribute("d", "M3 4h18v16H3z M6 4v16M18 4v16M3 8h3m12 0h3M3 12h18M3 16h3m12 0h3");
  film.append(path);
  tile.append(film);
  if (id) {
    const image = el("img", "absolute inset-0 size-full object-cover");
    image.alt = "";
    image.loading = "lazy";
    image.onerror = () => image.remove();
    image.src = "/api/title/art?kind=poster&id=" + encodeURIComponent(id);
    tile.append(image);
  }
  return tile;
}

async function api(path, body) {
  const result = await fetch("/api/" + path, body ? {
    method:"POST", headers:{"Content-Type":"application/json"}, body:JSON.stringify(body)
  } : {});
  if (result.status === 401) location.replace("/login");
  const last = JSON.parse((await result.text()).trim().split("\n").pop());
  if (!result.ok || last.error) throw Error(last.error?.message || "Request failed.");
  return last.play || last;
}

function matcher(r, page) {
  const form = el("form", "flex flex-col gap-3");
  const search = el("input", "min-w-0 flex-1 rounded-lg bg-paper px-3 py-2 text-ink inset-ring inset-ring-white/15");
  search.type = "search";
  search.required = true;
  search.setAttribute("aria-label", "Movie title");
  search.value = r.card?.name || readable(basename(r));
  const line = el("div", actions);
  line.append(search, el("button", secondary, "Search"));
  const results = el("div", "grid gap-1 sm:grid-cols-2");
  results.setAttribute("aria-live", "polite");
  form.append(el("p", muted, "This changes how the movie appears for you in Drewh Movies. Files and Jellyfin stay the same."), line, results);
  let turn = 0;
  form.onsubmit = async event => {
    event.preventDefault();
    const current = ++turn;
    results.textContent = "Searching…";
    try {
      const data = await api("titles?q=" + encodeURIComponent(search.value.trim()));
      if (turn !== current) return;
      results.replaceChildren();
      for (const card of data.titles.filter(c => c.kind === "film")) {
        const pick = control("", () => page.match(r, card.id), "flex min-w-0 items-center gap-3 rounded-lg p-2 text-left hover:bg-white/10");
        pick.append(poster(card.id, "w-9"), el("span", wrap, cardName(card)));
        results.append(pick);
      }
      if (!results.childElementCount) results.textContent = data.offline ? "Movie search is offline." : "No movies found.";
    } catch (error) { if (turn === current) results.textContent = error.message; }
  };
  return form;
}

function sourcePanel(r, page) {
  const panel = el("div", "col-span-full flex flex-col gap-3 rounded-lg bg-raised p-4 text-sm");
  panel.hidden = true;
  const list = el("dl", "grid grid-cols-[auto_minmax(0,1fr)] gap-x-4 gap-y-1.5 select-text");
  for (const [label, value] of [["Torrent", r.release], ["Video", r.name], ["File index", String(r.file)], ["Size", bytes(r.size)], ["Job ID", r.id]]) {
    if (value) list.append(el("dt", "text-pencil", label), el("dd", wrap, value));
  }
  const links = el("div", actions);
  const id = movieId(r);
  if (id) links.append(link("Browse other sources", `/title/${id}?sources=${id}`));
  if (r.card?.kind !== "series") {
    const form = matcher(r, page);
    form.hidden = true;
    const toggle = control(id ? "Change match" : "Match movie", () => {
      form.hidden = !form.hidden;
      toggle.setAttribute("aria-expanded", String(!form.hidden));
      if (!form.hidden) form.querySelector("input").focus();
    });
    toggle.setAttribute("aria-expanded", "false");
    links.append(toggle);
    if (r.matched) links.append(control("Clear match", () => page.match(r, null), quiet));
    panel.append(list, links, form);
  } else panel.append(list);
  return panel;
}

const stages = {requested:"Requested", downloading:"Downloading", verified:"Verified",
  organizing:"Organizing", hardlinked:"Linked", scanning:"Scanning in Jellyfin",
  available:"Available in Jellyfin", failed:"Import failed"};

function libraryControls(r, page, bar, panel) {
  const {id, file} = r;
  const stream = r.intent === "stream";
  const tv = link("Open in Jellyfin", "", secondary);
  tv.rel = "noreferrer";
  bar.append(tv);
  if (stream) bar.append(control("Download", () => page.act(() => api("play", {ref:id, file, intent:"library"}))));
  const retry = control("Retry", () => page.act(() => api("requests/retry", {id, file})));
  const remove = control("Remove", () => {
    if (stream || confirm(`Remove ${title(r)} from your library?\n\n${r.name}\n${short(r)}`))
      page.act(() => api("requests/cancel", {id, file}));
  }, quiet);
  bar.append(retry, remove);

  // A replacement is a source-level operation. Build its list only while
  // open, keeping the selection by file key if another copy becomes ready.
  const replace = el("div", actions);
  const select = el("select", secondary + " min-w-0 max-w-full flex-1");
  select.setAttribute("aria-label", "Replacement for " + title(r));
  replace.append(select, control("Replace", () => {
    const next = page.ready.find(other => key(other) === select.value);
    if (!next) return page.notice("Select a replacement that is ready in Jellyfin.");
    const describe = item => [title(item), item.name, edition(item), short(item)].join("\n");
    if (confirm(`Keep\n${describe(next)}\n\nRemove from your library\n${describe(r)}`))
      page.act(() => api("requests/cancel", {id, file, replacement:next.id, index:next.file}));
  }));
  panel.append(replace);
  let optionsStamp;
  panel.choices = () => {
    if (panel.hidden || replace.hidden || optionsStamp === page.optionsStamp) return;
    optionsStamp = page.optionsStamp;
    const value = select.value;
    select.replaceChildren(new Option("Select downloaded replacement", ""));
    for (const other of page.ready) {
      if (key(other) !== key(r)) select.append(new Option(join([title(other), edition(other), short(other), basename(other)]), key(other)));
    }
    select.value = value;
  };
  return item => {
    const ready = item.stage === "available";
    tv.hidden = !ready || !item.url;
    if (!tv.hidden) tv.href = item.url;
    retry.hidden = !item.error && item.stage !== "scanning";
    const label = item.verified < item.size ? "Cancel" : "Remove";
    if (remove.textContent !== label) remove.textContent = label;
    replace.hidden = !ready || page.ready.length < 2;
    panel.choices();
  };
}

function movieRow(r, page, duplicate) {
  const compact = page.localName === "movie-transfers";
  const row = el(compact ? "article" : "li", "grid grid-cols-[auto_minmax(0,1fr)] items-center gap-x-4 gap-y-3" + (compact ? "" : " py-5"));
  row.dataset.file = key(r);
  const id = movieId(r);
  const name = title(r);
  const heading = el("div", wrap + " flex flex-col gap-1");
  const href = "/title/" + id;
  const cover = poster(id, compact ? "w-12" : "w-16 sm:w-24");
  const label = (compact ? "text-base" : "text-lg") + " font-medium text-ink" + (id ? " hover:text-action" : "");
  if (id) {
    const art = link("", href, "block self-start rounded-lg sm:row-span-2");
    art.setAttribute("aria-label", name);
    art.append(cover);
    row.append(art);
    heading.append(link(name, href, label));
  } else {
    cover.classList.add("sm:row-span-2");
    row.append(cover);
    heading.append(el("span", label, name));
  }
  heading.append(el("span", muted + " tabular-nums", join([edition(r), duplicate && short(r)])));
  const status = el("span", muted + " tabular-nums");
  if (!compact) heading.append(status);
  const bar = el("div", actions + " col-span-full sm:col-start-2");
  const watch = link("Watch", `/watch/${r.id}?file=${r.file}`, compact ? secondary : primary);
  const panel = sourcePanel(r, page);
  const source = control("Source", () => {
    panel.hidden = !panel.hidden;
    panel.choices?.();
    source.setAttribute("aria-expanded", String(!panel.hidden));
  }, quiet + " aria-expanded:bg-white/10");
  source.setAttribute("aria-expanded", "false");
  bar.append(watch);
  row.append(heading, bar);
  let update;
  if (compact) {
    const save = link("Save to this device", `/${r.id}/${r.file}/${encodeURIComponent(basename(r))}`, quiet);
    save.download = basename(r);
    update = item => { save.hidden = !item.size || item.verified !== item.size; };
    bar.append(save, source);
  } else {
    update = libraryControls(r, page, bar, panel);
    bar.append(source);
  }
  row.append(panel);
  row.progress = item => {
    update(item);
    if (compact) return;
    status.className = item.error ? "text-sm text-error" : muted + " tabular-nums";
    const stage = stages[item.stage] || item.stage;
    const progress = item.verified < item.size ? bytes(item.verified) + " of " + bytes(item.size) : "";
    const text = join([stage, progress, item.error]);
    if (status.textContent !== text) status.textContent = text;
  };
  return row;
}

// The parent custom element owns one request feed for all its rows. Blood can
// keep updating transfer progress without tearing down an open Source panel.
class Movies extends HTMLElement {
  generation = 0;
  ready = [];
  connectedCallback() {
    this.refresh();
    this.timer = setInterval(() => {
      if (!document.hidden && !this.pending && !this.busy) this.refresh();
    }, 4000);
    document.addEventListener("visibilitychange", this.visible);
  }
  visible = () => { if (!document.hidden) this.refresh(); };
  disconnectedCallback() {
    this.generation++;
    clearInterval(this.timer);
    document.removeEventListener("visibilitychange", this.visible);
  }
  notice(message) { this.querySelector('[role="status"]').textContent = message; }
  async act(run) {
    if (this.busy) return;
    this.busy = true;
    this.generation++;
    this.notice("Working…");
    try { await run(); this.notice(""); }
    catch (error) { this.notice(error.message); }
    finally { this.busy = false; await this.refresh(); }
  }
  match({id, file}, title) {
    return this.act(() => api("requests/match", {id, file, title}));
  }
  async refresh() {
    if (!this.isConnected || this.busy) return;
    const current = ++this.generation;
    this.pending = true;
    try {
      const requests = await api("requests");
      if (current !== this.generation) return;
      const copies = new Map();
      const signature = r => join([title(r), edition(r)]);
      for (const r of requests) copies.set(signature(r), (copies.get(signature(r)) || 0) + 1);
      this.render(requests, r => copies.get(signature(r)) > 1);
    } catch (error) {
      if (current === this.generation) this.notice(error.message);
    } finally {
      if (current === this.generation) this.pending = false;
    }
  }
  rows(parent, items, duplicate) {
    const existing = new Map(Array.from(parent.children, row => [row.dataset.file, row]));
    for (const [index, r] of items.entries()) {
      const same = duplicate(r);
      const stamp = JSON.stringify([r.card, r.title, r.matched, r.intent, r.name, r.release, r.quality, r.size, same]);
      let row = existing.get(key(r));
      existing.delete(key(r));
      if (row?.stamp !== stamp) {
        const next = movieRow(r, this, same);
        next.stamp = stamp;
        if (row) {
          const expanded = row.querySelector("button[aria-expanded]");
          if (expanded.getAttribute("aria-expanded") === "true") {
            next.querySelector("button[aria-expanded]").click();
          }
          row.replaceWith(next);
        }
        row = next;
      }
      row.progress(r);
      if (parent.children[index] !== row) parent.insertBefore(row, parent.children[index] || null);
    }
    for (const old of existing.values()) old.remove();
  }
}

customElements.define("movie-transfers", class extends Movies {
  static observedAttributes = ["data-live", "data-count"];
  attributeChangedCallback() {
    if (!this.isConnected || this.queued) return;
    this.queued = true;
    queueMicrotask(() => { this.queued = false; this.refresh(); });
  }
  render(requests, duplicate) {
    const jobs = new Map();
    for (const r of requests) {
      if (!jobs.has(r.id)) jobs.set(r.id, []);
      jobs.get(r.id).push(r);
    }
    for (const node of this.querySelectorAll("movie-files")) this.rows(node, jobs.get(node.dataset.job) || [], duplicate);
  }
});

customElements.define("movie-library", class extends Movies {
  connectedCallback() {
    this.replaceChildren(document.getElementById("content").content.cloneNode(true));
    const params = new URLSearchParams(location.search);
    const video = params.get("video");
    const source = params.get("source");
    const ref = params.get("ref");
    const request = this.querySelector("#request");
    request.hidden = !video && !ref;
    const selection = this.querySelector("#selection");
    if (video) {
      const name = el("p", "font-medium text-ink", video);
      const details = el("div", wrap);
      const release = new URLSearchParams(location.hash.slice(1)).get("release");
      details.append(name, el("p", muted, source ? release || source : "Automatic source selection"));
      selection.append(poster(video, "w-14"), details);
      api("title?id=" + encodeURIComponent(video)).then(card => { name.textContent = cardName(card); }).catch(() => {});
    } else if (ref) selection.append(el("p", wrap + " " + muted, ref));
    const start = intent => this.act(async () => {
      const play = video ? await api("title/play", {video, intent, ...(source && {source})}) :
        await api("play", {ref, intent});
      history.replaceState(null, "", "/library");
      request.hidden = true;
      if (intent === "both") location.assign(`/watch/${play.id}?file=${play.video.index}`);
    });
    const keep = this.querySelector("#keep");
    keep.className = primary;
    keep.onclick = () => start("library");
    const both = this.querySelector("#both");
    both.className = secondary;
    both.onclick = () => start("both");
    super.connectedCallback();
  }
  render(requests, duplicate) {
    const kept = requests.filter(r => r.intent !== "stream");
    const streams = requests.filter(r => r.intent === "stream");
    this.querySelector("#usage").textContent = kept.length ?
      join([kept.length + (kept.length === 1 ? " download" : " downloads"), bytes(kept.reduce((n,r) => n+r.size, 0))]) : "No movies downloaded yet.";
    this.ready = kept.filter(r => r.stage === "available");
    this.optionsStamp = JSON.stringify(this.ready.map(r => [key(r), title(r), edition(r)]));
    this.rows(this.querySelector("#library"), kept, duplicate);
    this.querySelector("#temporary").hidden = !streams.length;
    this.rows(this.querySelector("#streams"), streams, duplicate);
  }
});
