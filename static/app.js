const $ = (id) => document.getElementById(id);
const NEW_CATEGORY = "new";

let categories = [];
let entries = [];
let filter = null; // category id, or null for all
let editingId = null;
let returnTo = "#all"; // where to go after an edit
let draft = null; // unsaved new entry, set aside while editing another
let lastCategory = null;
let undoAction = null;
let toastTimer;
let onName = null;
let facts = [];
let fact = null;
let cardIds = []; // entries showing on the home page
const flipped = new Set();

async function api(method, path, data) {
  let res;
  try {
    res = await fetch("/api" + path, {
      method,
      headers: method === "GET" ? {} : { "Content-Type": "application/json" },
      body: method === "GET" ? undefined : JSON.stringify(data ?? {}),
    });
  } catch {
    throw new Error("Can't reach Tidbit. Check your connection, then try again.");
  }
  if (res.status === 401) location.reload(); // signed out: the server shows the login page
  const result = await res.json().catch(() => ({}));
  if (!res.ok) throw new Error(result.error || "Something went wrong. Try again.");
  return result;
}

function el(tag, props = {}, ...children) {
  const node = Object.assign(document.createElement(tag), props);
  node.append(...children);
  return node;
}

function showError(id, message) {
  $(id).textContent = message || "";
  $(id).hidden = !message;
}

// Rendering

function render() {
  renderNav();
  renderCategoryOptions();
  if (!$("page-list").hidden) renderList();
  if (!$("page-home").hidden) renderHome();
}

function renderNav() {
  $("count-all").textContent = entries.length;
  $("nav-categories").replaceChildren(...categories.map((c) => {
    const count = entries.filter((e) => e.category_id === c.id).length;
    return el("a", { href: `#category/${c.id}` }, c.name, " ", el("span", { className: "count" }, String(count)));
  }));
  for (const link of document.querySelectorAll("#sidebar nav a")) {
    if (link.hash === currentHash()) link.setAttribute("aria-current", "page");
    else link.removeAttribute("aria-current");
  }
}

function renderCategoryOptions() {
  $("category").replaceChildren(
    ...categories.map((c) => new Option(c.name, c.id)),
    new Option("New category…", NEW_CATEGORY),
  );
  $("category").value = lastCategory;
}

function renderList() {
  const inCategory = entries.filter((e) => e.category_id === filter);
  $("list-heading").textContent = categories.find((c) => c.id === filter)?.name ?? "All entries";
  $("category-actions").hidden = filter === null;
  $("all-home").hidden = inCategory.length === 0;
  $("all-home").textContent = inCategory.every((e) => e.on_home) ? "Take all off home" : "Put all on home";
  renderEntries();
}

function renderEntries() {
  const words = $("search").value.toLowerCase().split(/\s+/).filter(Boolean);
  const shown = entries.filter((e) => {
    if (filter !== null && e.category_id !== filter) return false;
    const haystack = `${e.title}\n${e.body}\n${e.source}`.toLowerCase();
    return words.every((w) => haystack.includes(w));
  });
  $("entries").replaceChildren(...shown.map(renderEntry));
  $("empty").hidden = shown.length > 0;
  $("empty").replaceChildren(
    ...(words.length ? ["No entries match your search."] : ["Nothing here yet. ", el("a", { href: "#add" }, "Add an entry")]),
  );
}

function renderEntry(entry) {
  const li = el("li");
  if (entry.title) li.append(el("h3", {}, entry.title));
  if (entry.body) li.append(el("p", { className: entry.title ? "text" : "text lead" }, entry.body));

  const meta = el("div", { className: "meta" });
  if (entry.source) meta.append(renderSource(entry.source));
  if (filter === null) meta.append(el("span", {}, categories.find((c) => c.id === entry.category_id)?.name ?? ""));
  meta.append(el("time", { dateTime: entry.created_at }, new Date(entry.created_at).toLocaleDateString(undefined, { dateStyle: "medium" })));

  const box = el("input", { type: "checkbox", checked: Boolean(entry.on_home) });
  box.onchange = () => setOnHome([entry], box.checked);
  meta.append(el("label", { className: "check" }, box, "On home"));

  const actions = el("span", { className: "actions" });
  const action = (label, onclick) => actions.append(el("button", { type: "button", className: "quiet", onclick }, label));
  if (entry.body) action("Copy", (e) => copy(entry.body, e.currentTarget));
  action("Edit", () => (location.hash = `#edit/${entry.id}`));
  action("Delete", () => remove(entry));
  meta.append(actions);
  li.append(meta);
  return li;
}

function renderSource(source) {
  // Only real web links become clickable; anything else stays plain text.
  if (!/^https?:\/\//i.test(source)) return el("span", {}, source);
  let label = source;
  try { label = new URL(source).hostname.replace(/^www\./, ""); } catch {}
  return el("a", { href: source, target: "_blank", rel: "noopener noreferrer", title: source }, label);
}

// Entries

function readForm() {
  return { body: $("body").value, source: $("source").value, title: $("title").value, category_id: lastCategory, on_home: $("on-home").checked };
}

function fillForm(values) {
  $("body").value = values?.body ?? "";
  $("source").value = values?.source ?? "";
  $("title").value = values?.title ?? "";
  $("on-home").checked = Boolean(values?.on_home);
  if (values) lastCategory = values.category_id;
  $("category").value = lastCategory;
  showError("form-error");
}

function setEditing(id) {
  editingId = id;
  $("composer-heading").textContent = id === null ? "New entry" : "Edit entry";
  $("save").textContent = id === null ? "Save" : "Save changes";
  $("cancel").hidden = id === null;
}

function startEdit(entry) {
  if (editingId === null) draft = readForm();
  setEditing(entry.id);
  fillForm(entry);
}

function stopEdit() {
  setEditing(null);
  fillForm(draft);
  draft = null;
}

$("cancel").onclick = () => {
  stopEdit();
  location.hash = returnTo;
};

$("composer").onsubmit = async (event) => {
  event.preventDefault();
  if ($("save").disabled) return;
  $("save").disabled = true;
  showError("form-error");
  try {
    if (editingId === null) {
      const saved = await api("POST", "/entries", readForm());
      entries.unshift(saved);
      fillForm(null);
      location.hash = `#category/${saved.category_id}`;
      toast("Saved");
    } else {
      const saved = await api("PUT", `/entries/${editingId}`, readForm());
      entries = entries.map((e) => (e.id === saved.id ? saved : e));
      stopEdit();
      location.hash = returnTo;
      toast("Changes saved");
    }
  } catch (err) {
    showError("form-error", err.message);
  } finally {
    $("save").disabled = false;
  }
};

$("composer").onkeydown = (event) => {
  if (event.key === "Enter" && (event.ctrlKey || event.metaKey)) {
    event.preventDefault();
    $("composer").requestSubmit();
  }
};

async function remove(entry) {
  try {
    await api("DELETE", `/entries/${entry.id}`);
    if (editingId === entry.id) stopEdit();
    entries = entries.filter((e) => e.id !== entry.id);
    render();
    toast("Entry deleted", async () => {
      entries.push(await api("POST", `/entries/${entry.id}/restore`));
      entries.sort((a, b) => b.id - a.id);
      render();
    });
  } catch (err) {
    toast(err.message);
  }
}

async function writeClipboard(value) {
  // Browsers only offer the clipboard API on secure pages, which the phone address isn't.
  if (navigator.clipboard) return navigator.clipboard.writeText(value);
  const area = el("textarea", { value, readOnly: true, className: "offscreen" });
  document.body.append(area);
  area.select();
  const copied = document.execCommand("copy");
  area.remove();
  if (!copied) throw new Error("copy failed");
}

async function copy(value, button) {
  try {
    await writeClipboard(value);
    button.textContent = "Copied";
    setTimeout(() => (button.textContent = "Copy"), 1500);
  } catch {
    toast("Couldn't copy. Select the text and copy it by hand.");
  }
}

// Categories

function askName(label, value, action) {
  $("name-label").textContent = label;
  $("name-input").value = value;
  showError("name-error");
  onName = action;
  $("name-dialog").showModal();
  $("name-input").select();
}

$("name-form").onsubmit = async (event) => {
  event.preventDefault();
  try {
    await onName($("name-input").value);
    $("name-dialog").close();
    render();
  } catch (err) {
    showError("name-error", err.message);
  }
};
$("name-cancel").onclick = () => $("name-dialog").close();

$("category").onchange = () => {
  if ($("category").value !== NEW_CATEGORY) {
    lastCategory = Number($("category").value);
    return;
  }
  $("category").value = lastCategory; // stays put if the dialog is cancelled
  askName("New category name", "", async (name) => {
    const created = await api("POST", "/categories", { name });
    categories.push(created);
    lastCategory = created.id;
  });
};

$("new-category").onclick = () => {
  askName("New category name", "", async (name) => {
    const created = await api("POST", "/categories", { name });
    categories.push(created);
    location.hash = `#category/${created.id}`;
  });
};

$("rename").onclick = () => {
  const category = categories.find((c) => c.id === filter);
  askName("Category name", category.name, async (name) => {
    category.name = (await api("PUT", `/categories/${category.id}`, { name })).name;
  });
};

$("all-home").onclick = () => {
  const inCategory = entries.filter((e) => e.category_id === filter);
  setOnHome(inCategory, !inCategory.every((e) => e.on_home));
};

async function setOnHome(changed, onHome) {
  try {
    await api("PUT", "/home", { ids: changed.map((e) => e.id), on_home: onHome });
    for (const e of changed) e.on_home = Number(onHome);
    if (changed.some((e) => e.id === editingId)) $("on-home").checked = onHome;
  } catch (err) {
    toast(err.message);
  }
  renderList();
}

// Home

function stored(key, fallback) {
  try { return JSON.parse(localStorage.getItem(key)) ?? fallback; } catch { return fallback; }
}

function store(key, value) {
  try { localStorage.setItem(key, JSON.stringify(value)); } catch {}
}

// Picks at random, going through everything once before anything repeats.
function draw(deck, keys, count) {
  const shuffle = (list) => {
    for (let i = list.length - 1; i > 0; i--) {
      const j = Math.floor(Math.random() * (i + 1));
      [list[i], list[j]] = [list[j], list[i]];
    }
    return list;
  };
  let seen = new Set(stored(deck, []));
  let picks = shuffle(keys.filter((k) => !seen.has(k))).slice(0, count);
  if (picks.length < count) {
    const rest = shuffle(keys.filter((k) => !picks.includes(k)));
    picks = picks.concat(rest.slice(0, count - picks.length));
    seen = new Set();
  }
  store(deck, [...seen, ...picks]);
  return picks;
}

const cardCount = () => Number($("card-count").value);
const homeEntries = () => entries.filter((e) => e.on_home);

function shuffleCards() {
  flipped.clear();
  cardIds = draw("seen-cards", homeEntries().map((e) => e.id), cardCount());
  renderHome();
}

function renderHome() {
  const available = homeEntries().map((e) => e.id);
  // Keep the cards already showing; only fill gaps.
  cardIds = cardIds.filter((id) => available.includes(id)).slice(0, cardCount());
  const missing = Math.min(cardCount(), available.length) - cardIds.length;
  if (missing > 0) cardIds.push(...draw("seen-cards", available.filter((id) => !cardIds.includes(id)), missing));

  $("cards").replaceChildren(...cardIds.map((id) => renderCard(entries.find((e) => e.id === id))));
  $("cards-empty").hidden = available.length > 0;
  $("shuffle").hidden = available.length <= cardIds.length;
  renderFact();
}

function renderCard(entry) {
  const li = el("li");
  li.append(el("p", { className: "card-category" }, categories.find((c) => c.id === entry.category_id)?.name ?? ""));
  if (entry.title) li.append(el("h3", {}, entry.title));
  if (entry.title && entry.body && !flipped.has(entry.id)) {
    const show = el("button", { type: "button" }, "Reveal");
    show.setAttribute("aria-label", `Reveal: ${entry.title}`);
    show.onclick = () => { flipped.add(entry.id); renderHome(); };
    li.append(show);
    return li;
  }
  if (entry.body) li.append(el("p", { className: entry.title ? "text" : "text lead" }, entry.body));
  if (entry.source) li.append(el("p", { className: "meta" }, renderSource(entry.source)));
  return li;
}

function nextFact() {
  if (!facts.length) return;
  const [text] = draw("seen-facts", facts.map((f) => f.text), 1);
  fact = facts.find((f) => f.text === text);
  renderFact();
}

function renderFact() {
  $("fact").hidden = !fact;
  if (!fact) return;
  const kept = entries.some((e) => e.body === fact.text);
  $("fact-topic").textContent = fact.topic;
  $("fact-text").textContent = fact.text;
  $("fact-source").href = fact.source;
  $("keep-fact").disabled = kept;
  $("keep-fact").textContent = kept ? "Kept" : "Keep as flash card";
}

$("next-fact").onclick = nextFact;
$("shuffle").onclick = shuffleCards;
$("card-count").onchange = () => {
  store("card-count", cardCount());
  renderHome();
};

$("keep-fact").onclick = async () => {
  $("keep-fact").disabled = true;
  try {
    let category = categories.find((c) => c.name.toLowerCase() === "fun facts");
    if (!category) {
      category = await api("POST", "/categories", { name: "Fun facts" });
      categories.push(category);
    }
    entries.unshift(await api("POST", "/entries", {
      body: fact.text, source: fact.source, title: "", category_id: category.id, on_home: true,
    }));
    render();
    toast("Saved to Fun facts");
  } catch (err) {
    renderFact();
    toast(err.message);
  }
};

// Pages

// Addresses: #home, #add, #all, #category/ID, #edit/ID
function currentHash() {
  const [, page, id] = location.hash.match(/^#(home|add|all|category|edit)(?:\/(\d+))?$/) ?? [];
  if (page === "category") return categories.some((c) => c.id === Number(id)) ? `#category/${id}` : "#all";
  if (page === "edit") return entries.some((e) => e.id === Number(id)) ? `#edit/${id}` : "#all";
  return page ? `#${page}` : "#home";
}

function showPage() {
  const [page, id] = currentHash().slice(1).split("/");
  const isForm = page === "add" || page === "edit";
  $("page-home").hidden = page !== "home";
  $("page-form").hidden = !isForm;
  $("page-list").hidden = isForm || page === "home";

  if (page === "add" && editingId !== null) stopEdit();
  // Coming back to an edit in progress keeps what was typed.
  if (page === "edit" && editingId !== Number(id)) startEdit(entries.find((e) => e.id === Number(id)));
  if (page === "all" || page === "category") {
    filter = page === "category" ? Number(id) : null;
    returnTo = currentHash();
    $("search").value = "";
    // Start the next new entry in this category, unless one is already being written.
    const writing = $("body").value || $("source").value || $("title").value;
    if (filter !== null && editingId === null && !writing) lastCategory = filter;
  }

  render();
  document.querySelector("#sidebar [aria-current]")?.scrollIntoView({ block: "nearest", inline: "nearest" });
  scrollTo(0, 0);
  if (isForm) $("body").focus();
}
addEventListener("hashchange", showPage);

// Phone access (only offered on this computer)

function renderPhone({ on, address }) {
  $("phone-on").hidden = !on;
  $("phone-off").hidden = on;
  $("phone-address").textContent = address ?? "No network connection found.";
  $("phone-password-label").textContent = on ? "New password (logs every device out)" : "Password";
  $("phone-save").textContent = on ? "Change password" : "Turn on";
  $("phone-stop").hidden = !on;
  $("phone-password").value = "";
  showError("phone-error");
}

async function phoneRequest(method, data) {
  try {
    renderPhone(await api(method, "/phone", data));
    return true;
  } catch (err) {
    showError("phone-error", err.message);
    return false;
  }
}

$("phone").onclick = async () => {
  $("phone-dialog").showModal();
  await phoneRequest("GET");
};
$("phone-form").onsubmit = async (event) => {
  event.preventDefault();
  if (await phoneRequest("PUT", { password: $("phone-password").value })) toast("Phone access is on");
};
$("phone-stop").onclick = async () => {
  if (await phoneRequest("DELETE")) toast("Phone access is off");
};
$("phone-close").onclick = () => $("phone-dialog").close();

// Everything else

function toast(message, undo = null) {
  clearTimeout(toastTimer);
  undoAction = undo;
  $("toast-text").textContent = message;
  $("undo").hidden = !undo;
  $("toast").hidden = false;
  toastTimer = setTimeout(() => ($("toast").hidden = true), undo ? 8000 : 2500);
}

$("undo").onclick = async () => {
  const action = undoAction;
  $("toast").hidden = true;
  try {
    await action();
  } catch (err) {
    toast(err.message);
  }
};

$("search").oninput = renderEntries;

$("logout").onclick = async () => {
  try {
    await api("POST", "/logout");
    location.reload();
  } catch (err) {
    toast(err.message);
  }
};

async function load() {
  ({ categories, entries } = await api("GET", "/all"));
  lastCategory ??= categories[0]?.id ?? null;
}

// Pick up entries added from another device when this page comes back into view.
document.addEventListener("visibilitychange", async () => {
  if (document.hidden) return;
  try {
    await load();
    render();
  } catch {}
});

async function start() {
  const local = ["localhost", "127.0.0.1"].includes(location.hostname);
  $("phone").hidden = !local;
  $("logout").hidden = local;
  $("card-count").value = stored("card-count", 3);
  if (!$("card-count").value) $("card-count").value = 3;
  try {
    await load();
  } catch (err) {
    showPage();
    $("cards-empty").textContent = $("empty").textContent = err.message;
    return;
  }
  showPage();
  facts = await fetch("/facts.json").then((res) => res.json()).catch(() => []);
  nextFact();
}
start();
