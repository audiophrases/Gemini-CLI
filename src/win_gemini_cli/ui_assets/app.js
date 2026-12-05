"use strict";

const $ = id => document.getElementById(id);
const svgNS = "http://www.w3.org/2000/svg";
const state = { repo: null, view: "tree", selected: null, busy: false, pendingFiles: [], push: null };
let diffRequest = 0, refreshRequest = 0;
let diffLayout = "unified", currentPatch = "";

function node(tag, className = "", text = "") {
  const element = document.createElement(tag);
  element.className = className;
  element.textContent = text;
  return element;
}

function icon(name) {
  const svg = document.createElementNS(svgNS, "svg");
  svg.setAttribute("class", "icon");
  svg.setAttribute("aria-hidden", "true");
  const use = document.createElementNS(svgNS, "use");
  use.setAttribute("href", "/icons.svg#" + name);
  svg.append(use);
  return svg;
}

function notice(message = "", error = false) {
  $("notice").textContent = message;
  $("notice").hidden = !message;
  $("notice").classList.toggle("error", error);
}

async function request(path, options) {
  const response = await fetch(path, options);
  const data = await response.json();
  if (!response.ok) throw Error(data.error || "Workspace request failed.");
  return data;
}

function postAction(action, data = {}) {
  return request("/api/action", {method: "POST",
    headers: {"Content-Type": "application/json", "X-Workspace-Request": "1"},
    body: JSON.stringify({action, ...data})});
}

const statusNames = {M:"Modified", A:"Added", D:"Deleted", T:"Type changed", U:"Conflict", "?":"Untracked"};
const scopeNames = {working:"Working tree", staged:"Staged changes", history:"Commit"};
const same = (a, b) => a && b && a.scope === b.scope && a.path === b.path;

function entries() {
  const repo = state.repo;
  if (state.view === "history") {
    return repo.history.map(c => ({scope:"history", path:c.id, title:c.subject, detail:c.short + " · " + c.author, commit:c}));
  }
  const result = [];
  for (const [scope, field] of [["working", "work"], ["staged", "index"]]) {
    for (const f of repo.files) {
      if (f[field] === ".") continue;
      const pieces = f.path.split("/");
      result.push({scope, path:f.path, title:pieces.pop(), detail:pieces.join("/"), status:f[field]});
    }
  }
  return result;
}

function controls() {
  const repo = state.repo;
  const conflicts = repo?.files.some(f => f.work === "U");
  $("commit").disabled = !repo || state.busy || conflicts || !repo.files.some(f => f.index !== ".") || !$("message").value.trim();
  $("commit").title = conflicts ? "Resolve conflicts and stage the resolved files first." : "Commit the staged files";
  $("message").readOnly = state.busy;
  $("push-open").disabled = !repo?.target || repo.head === "(initial)" || state.busy || (!!repo.upstream && repo.ahead === 0);
  $("push-open").title = repo?.target ? "Review push to " + repo.target.remote + "/" + repo.target.branch : "No push destination for this branch";
  $("refresh").disabled = state.busy;
  $("upload-open").disabled = !repo || state.busy;
  $("upload-submit").disabled = !state.pendingFiles.length || state.busy;
  $("picker").disabled = state.busy;
  $("push-submit").disabled = state.busy;
  for (const btn of document.querySelectorAll(".stage-btn")) btn.disabled = state.busy;
}

function renderRow(entry) {
  const row = node("div", "file-row");
  row.classList.toggle("selected", Boolean(same(entry, state.selected)));
  const item = node("button", "item");
  item.title = entry.scope === "history" ? entry.commit.subject : entry.path;
  item.setAttribute("aria-pressed", String(Boolean(same(entry, state.selected))));
  const label = node("span", "item-text");
  label.append(node("strong", "", entry.title));
  if (entry.detail) label.append(node("small", "", entry.detail));
  item.append(icon(entry.commit ? "commit" : "file"), label);
  if (!entry.commit) {
    const code = node("span", "status-code status-" + (entry.status === "?" ? "new" : entry.status), entry.status);
    code.title = statusNames[entry.status] || entry.status;
    item.append(code);
  }
  item.onclick = () => { state.selected = entry; renderList(); loadDiff(); };
  row.append(item);
  if (!entry.commit) {
    const stage = entry.scope === "working";
    const button = node("button", "stage-btn");
    button.append(icon(stage ? "plus" : "minus"));
    button.title = (stage ? "Stage " : "Unstage ") + entry.path;
    button.setAttribute("aria-label", button.title);
    button.disabled = state.busy;
    button.onclick = () => mutate(() => postAction(stage ? "stage" : "unstage", {path:entry.path}));
    row.append(button);
  }
  return row;
}

function renderList() {
  const all = entries(), needle = $("filter").value.trim().toLowerCase();
  const matches = all.filter(e => (e.path + " " + e.title + " " + e.detail).toLowerCase().includes(needle));
  const content = document.createDocumentFragment();
  function group(label, rows, empty) {
    const heading = node("div", "group-name", label);
    heading.append(node("span", "count", String(rows.length)));
    content.append(heading);
    if (rows.length) content.append(...rows.map(renderRow));
    else content.append(node("p", "empty-list", needle ? "No matches." : empty));
  }
  if (state.view === "history") group("Recent commits", matches, "No commits yet.");
  else {
    group("Unstaged", matches.filter(e => e.scope === "working"), "No unstaged changes.");
    group("Staged", matches.filter(e => e.scope === "staged"), "No staged files.");
  }
  $("list").replaceChildren(content);
}

function render() {
  const r = state.repo, history = state.view === "history";
  $("repo-name").textContent = r.name; $("repo-name").title = r.root;
  $("branch").textContent = r.branch; $("tracking").textContent = r.upstream ? "Tracking " + r.upstream : "No upstream";
  $("working-count").textContent = r.files.filter(f => f.work !== ".").length;
  $("staged-count").textContent = r.files.filter(f => f.index !== ".").length;
  $("ahead-count").textContent = r.upstream ? r.ahead : "—";
  $("ahead-count").title = r.upstream ? r.behind + " commits behind upstream (last fetched)" : "No tracking branch";
  $("nav-count").textContent = r.files.length;
  $("page-title").textContent = history ? "Commit history" : "Source control";
  $("list-title").textContent = history ? "History" : "Changes";
  $("list-icon").replaceChildren(icon(history ? "history" : "layers"));
  $("commit-form").hidden = history;
  $("filter").placeholder = history ? "Filter commits…" : "Filter files…";
  for (const [id, active] of [["nav-tree", !history], ["nav-history", history]]) {
    $(id).classList.toggle("active", active);
    $(id).setAttribute("aria-current", active ? "page" : "false");
  }
  const all = entries();
  state.selected = all.find(e => same(e, state.selected)) || all.find(e => e.path === state.selected?.path) || all[0] || null;
  renderList(); controls(); loadDiff();
}

function emptyDiff(title, description = "") {
  const view = node("div", "empty-diff");
  view.append(icon("diff"), node("strong", "", title));
  if (description) view.append(node("p", "", description));
  $("diff").replaceChildren(view);
}

function renderDiff(text) {
  currentPatch = text;
  const split = diffLayout === "split";
  const grid = node("div", split ? "diff-lines split" : "diff-lines");
  let old = 0, fresh = 0, hunk = false, additions = 0, deletions = 0;
  let removed = [], added = [];
  function sideCell(number, content, kind) {
    const cell = node("div", "side-cell " + kind);
    cell.append(node("span", "num", number), node("code", "", content));
    return cell;
  }
  function pair(left, right) {
    const row = node("div", "side-row");
    row.append(left || sideCell("", "", "gap"), right || sideCell("", "", "gap"));
    grid.append(row);
  }
  function flush() {
    for (let i = 0; i < Math.max(removed.length, added.length); i++) pair(removed[i], added[i]);
    removed = []; added = [];
  }
  for (const line of text.split("\n")) {
    const header = /^@@ -(\d+)(?:,\d+)? \+(\d+)(?:,\d+)? @@/.exec(line);
    if (header) {
      flush();
      old = Number(header[1]); fresh = Number(header[2]); hunk = true;
      grid.append(node("div", "diff-line hunk", line)); continue;
    }
    if (line.startsWith("diff --git ")) hunk = false;
    const mark = line[0];
    if (!hunk || !["+", "-", " "].includes(mark)) {
      flush();
      if (!hunk && /^(index |--- |\+\+\+ )/.test(line)) continue;
      if (line.startsWith("diff --git ") && state.selected?.scope !== "history") continue;
      grid.append(node("div", "diff-line meta", line)); continue;
    }
    const add = mark === "+", del = mark === "-";
    if (add) additions++;
    if (del) deletions++;
    if (split) {
      const content = line.slice(1);
      if (del) removed.push(sideCell(String(old++), content, "del"));
      else if (add) added.push(sideCell(String(fresh++), content, "add"));
      else { flush(); pair(sideCell(String(old++), content, ""), sideCell(String(fresh++), content, "")); }
      continue;
    }
    const row = node("div", "diff-line" + (add ? " add" : del ? " del" : ""));
    row.append(node("span","num", add ? "" : String(old++)), node("span","num", del ? "" : String(fresh++)),
               node("span","mark", mark), node("code","",line.slice(1)));
    grid.append(row);
  }
  flush();
  $("diff").replaceChildren(grid);
  $("line-count").replaceChildren(node("span","add-count","+" + additions), node("span","del-count","−" + deletions));
}

async function loadDiff() {
  const token = ++diffRequest, selected = state.selected;
  currentPatch = "";
  $("line-count").replaceChildren(); $("preview-limit").textContent = "";
  $("diff-title").textContent = selected ? (selected.commit ? selected.commit.subject : selected.path) : "No selection";
  $("scope-label").textContent = selected ? scopeNames[selected.scope] : "No changes selected";
  if (!selected) {
    if (state.view === "history") emptyDiff("No commits yet", "Stage a file and create the first commit.");
    else emptyDiff("Working tree is clean", "Open commit history to review earlier changes.");
    return;
  }
  $("diff").textContent = "Loading diff…";
  try {
    const data = await request("/api/diff?" + new URLSearchParams({scope:selected.scope, path:selected.path}));
    if (token !== diffRequest) return;
    if (data.text) renderDiff(data.text);
    else emptyDiff("No text changes", "This change may affect file metadata only.");
    $("preview-limit").textContent = data.truncated ? "Preview truncated" : "";
  } catch (e) { if (token === diffRequest) emptyDiff("Diff unavailable", e.message); }
}

async function refresh() {
  const token = ++refreshRequest;
  try {
    const result = await request("/api/state");
    if (token === refreshRequest) { state.repo = result; render(); }
  } catch (e) {
    if (token === refreshRequest) { notice(e.message, true); controls(); }
  }
}

async function mutate(fn, onSuccess) {
  if (state.busy) return;
  state.busy = true; controls(); notice();
  try {
    const result = await fn();
    if (onSuccess) onSuccess();
    notice(result.message);
  } catch (e) {
    if ($("dialog").open) { $("dialog-error").textContent = e.message; $("dialog-error").hidden = false; }
    else notice(e.message, true);
  } finally { await refresh(); state.busy = false; controls(); }
}

function switchView(view) {
  if (!state.repo || state.view === view) return;
  state.view = view; state.selected = null; $("filter").value = ""; render();
}
function showPanel(name) {
  for (const id of ["upload", "push", "help"]) $(id + "-panel").hidden = id !== name;
  $("dialog-error").hidden = true;
  if (!$("dialog").open) $("dialog").showModal();
}
function updateUploadList() {
  $("upload-list").replaceChildren(...state.pendingFiles.map(f => node("li", "", f.name + " · " + Math.ceil(f.size / 1024) + " KiB")));
  controls();
}
function setUploads(files) { state.pendingFiles = Array.from(files); updateUploadList(); }
function openUpload(files = []) {
  $("picker").value = ""; setUploads(files); showPanel("upload");
}

$("nav-tree").onclick = () => switchView("tree");
$("nav-history").onclick = () => switchView("history");
$("refresh").onclick = () => { notice(); refresh(); };
$("filter").oninput = () => { if (state.repo) renderList(); };
$("message").oninput = controls;
$("commit-form").onsubmit = e => {
  e.preventDefault();
  if (!$("commit").disabled) mutate(() => postAction("commit", {message:$("message").value, indexVersion:state.repo.indexVersion}), () => { $("message").value = ""; });
};
$("push-open").onclick = () => {
  const r = state.repo;
  if (!r.target) return;
  state.push = {target:r.target, head:r.head, branch:r.branch};
  $("push-detail").textContent = "Push " + r.branch + " (" + r.head.slice(0,8) + ") to " + r.target.remote + "/" + r.target.branch + "?";
  showPanel("push");
};
$("push-submit").onclick = () => mutate(() => postAction("push", state.push), () => $("dialog").close());
$("upload-open").onclick = () => openUpload();
$("picker").onchange = e => setUploads(e.target.files);
$("upload-submit").onclick = () => mutate(async () => {
  let uploaded = 0;
  while (state.pendingFiles.length) {
    const file = state.pendingFiles[0];
    if (file.size > 16 * 1024 * 1024) throw Error(file.name + " exceeds the 16 MiB limit.");
    await request("/api/upload?" + new URLSearchParams({name:file.name}), {
      method:"POST", headers:{"X-Workspace-Request":"1", "Content-Type":"application/octet-stream"}, body:file});
    state.pendingFiles.shift(); uploaded++; updateUploadList();
  }
  return {message:uploaded + (uploaded === 1 ? " file added" : " files added") + " to the working tree."};
}, () => { $("dialog").close(); switchView("tree"); });
window.addEventListener("dragover", e => {
  if (e.dataTransfer.types.includes("Files")) { e.preventDefault(); $("dropzone").classList.add("dragging"); }
});
window.addEventListener("dragleave", () => $("dropzone").classList.remove("dragging"));
window.addEventListener("drop", e => {
  if (!e.dataTransfer.types.includes("Files")) return;
  e.preventDefault(); $("dropzone").classList.remove("dragging");
  if (state.repo && !state.busy) openUpload(e.dataTransfer.files);
});
$("wrap").onclick = () => $("wrap").setAttribute("aria-pressed", String($("diff").classList.toggle("wrap-lines")));
for (const layout of ["unified", "split"]) {
  $(layout).onclick = () => {
    diffLayout = layout;
    for (const id of ["unified", "split"]) $(id).setAttribute("aria-pressed", String(id === layout));
    if (currentPatch) renderDiff(currentPatch);
  };
}
$("shortcuts").onclick = () => showPanel("help");
window.addEventListener("keydown", e => {
  if ($("dialog").open) return;
  if ((e.ctrlKey || e.metaKey) && e.key === "Enter" && e.target === $("message")) { e.preventDefault(); $("commit-form").requestSubmit(); return; }
  if (e.ctrlKey || e.metaKey || e.altKey || /^(INPUT|TEXTAREA)$/.test(e.target.tagName)) return;
  if (e.key === "/") { e.preventDefault(); $("filter").focus(); }
  if (e.key.toLowerCase() === "r" && !state.busy) refresh();
});
window.addEventListener("focus", () => { if (!state.busy && !$("dialog").open) refresh(); });
controls(); refresh();
