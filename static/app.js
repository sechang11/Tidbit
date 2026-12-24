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
let groups = []; // built-in knowledge: groups of topics, each with facts
let facts = []; // every fact, flattened
let topicsOff = new Set(); // topic ids kept off the home page
let savingTopics = Promise.resolve();
let fact = null;
let cardIds = []; // entries showing on the home page
let cardFacts = []; // facts filling the cards that entries don't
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
  if (!$("page-knowledge").hidden) renderKnowledge();
  if (!$("page-topic").hidden) renderTopic();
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

// Knowledge: stories with a title, or short quotes with an author

function toFact(f, topic) {
  if (!f.quote) return { ...f, topic };
  return { topic, title: "", text: `“${f.quote}”\n${f.by}`, quote: f.quote, by: f.by, source: f.source };
}

function renderQuote(f) {
  return el("figure", {}, el("blockquote", {}, `“${f.quote}”`), el("figcaption", {}, f.by));
}

const findTopic = (id) => groups.flatMap((g) => g.topics).find((t) => t.id === id);
const homeFacts = () => facts.filter((f) => !topicsOff.has(f.topic.id));

function renderTopicNav() {
  $("count-knowledge").textContent = facts.length;
  $("nav-topics").replaceChildren(...groups.map((g) => el("details", {},
    el("summary", {}, g.name),
    ...g.topics.map((t) => el("a", { href: `#topic/${t.id}` }, t.name, " ", el("span", { className: "count" }, String(t.facts.length)))),
  )));
}

function renderKnowledge() {
  $("topic-groups").replaceChildren(...groups.map((g) => {
    const allOn = g.topics.every((t) => !topicsOff.has(t.id));
    const toggle = el("button", { type: "button", className: "quiet" }, allOn ? "Untick all" : "Tick all");
    toggle.setAttribute("aria-label", `${toggle.textContent}: ${g.name}`);
    toggle.onclick = () => showTopics(g.topics, !allOn);
    return el("section", {},
      el("div", { className: "row" }, el("h3", {}, g.name), toggle),
      el("ul", { className: "topics" }, ...g.topics.map((t) => {
        const box = el("input", { type: "checkbox", id: `topic-${t.id}`, checked: !topicsOff.has(t.id) });
        box.setAttribute("aria-label", `Show ${t.name} on home`);
        box.onchange = () => showTopics([t], box.checked);
        return el("li", {}, box, el("a", { href: `#topic/${t.id}` }, t.name), el("span", { className: "count" }, String(t.facts.length)));
      })),
    );
  }));
}

function renderTopic() {
  const topic = findTopic(currentHash().split("/")[1]);
  $("topic-heading").textContent = topic.name;
  $("topic-home").checked = !topicsOff.has(topic.id);
  $("topic-home").onchange = () => showTopics([topic], $("topic-home").checked);
  $("topic-facts").replaceChildren(...facts.filter((f) => f.topic === topic).map((f) =>
    el("li", {}, ...(f.quote ? [renderQuote(f)] : [el("h3", {}, f.title), el("p", { className: "text" }, f.text)]), factMeta(f))));
}

function factMeta(f) {
  const button = el("button", { type: "button", className: "quiet" });
  labelKeep(button, f);
  button.onclick = () => keepFact(f, button);
  return el("div", { className: "meta" }, renderSource(f.source), button);
}

function showTopics(topics, on) {
  for (const t of topics) on ? topicsOff.delete(t.id) : topicsOff.add(t.id);
  const focused = document.activeElement?.id;
  render();
  if (focused) $(focused)?.focus();
  // One at a time, so quick clicks are saved in order.
  const off = [...topicsOff];
  savingTopics = savingTopics.then(() => api("PUT", "/topics", { off })).catch((err) => toast(err.message));
}

function labelKeep(button, f) {
  const kept = entries.some((e) => e.body === f.text);
  button.disabled = kept;
  button.textContent = kept ? "Kept" : "Keep as flash card";
}

async function keepFact(f, button) {
  button.disabled = true;
  try {
    let category = categories.find((c) => c.name.toLowerCase() === "fun facts");
    if (!category) {
      category = await api("POST", "/categories", { name: "Fun facts" });
      categories.push(category);
    }
    entries.unshift(await api("POST", "/entries", {
      body: f.text, source: f.source, title: f.title, category_id: category.id, on_home: true,
    }));
    render();
    toast("Saved to Fun facts");
  } catch (err) {
    labelKeep(button, f);
    toast(err.message);
  }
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
  cardFacts = [];
  renderHome();
}

function renderHome() {
  const available = homeEntries().map((e) => e.id);
  // Keep the cards already showing; only fill gaps.
  cardIds = cardIds.filter((id) => available.includes(id)).slice(0, cardCount());
  const missing = Math.min(cardCount(), available.length) - cardIds.length;
  if (missing > 0) cardIds.push(...draw("seen-cards", available.filter((id) => !cardIds.includes(id)), missing));

  // Facts from the chosen topics fill the big spot and any cards left over.
  const usable = homeFacts().filter((f) => f === fact || !entries.some((e) => e.on_home && e.body === f.text));
  if (!usable.includes(fact)) fact = drawFacts(usable, 1)[0] ?? null;
  const spare = usable.filter((f) => f !== fact);
  const room = cardCount() - cardIds.length;
  cardFacts = cardFacts.filter((f) => spare.includes(f)).slice(0, room);
  cardFacts.push(...drawFacts(spare.filter((f) => !cardFacts.includes(f)), room - cardFacts.length));

  $("cards").replaceChildren(
    ...cardIds.map((id) => renderCard(entries.find((e) => e.id === id))),
    ...cardFacts.map(renderFactCard),
  );
  const shown = cardIds.length + cardFacts.length;
  $("cards-empty").hidden = shown > 0;
  $("shuffle").hidden = available.length + spare.length <= shown;
  renderFact();
}

function drawFacts(from, count) {
  if (count <= 0 || !from.length) return [];
  return draw("seen-facts", from.map((f) => f.text), count).map((text) => from.find((f) => f.text === text));
}

function renderFactCard(f) {
  const li = el("li", {}, el("p", { className: "card-category" }, f.topic.name));
  if (f.quote) {
    li.append(renderQuote(f), factMeta(f));
    return li;
  }
  li.append(el("h3", {}, f.title));
  if (flipped.has(f.text)) {
    li.append(el("p", { className: "text" }, f.text), factMeta(f));
  } else {
    const read = el("button", { type: "button" }, "Read");
    read.setAttribute("aria-label", `Read: ${f.title}`);
    read.onclick = () => { flipped.add(f.text); renderHome(); };
    li.append(read);
  }
  return li;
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
  const others = homeFacts().filter((f) => f !== fact && !cardFacts.includes(f));
  fact = drawFacts(others, 1)[0] ?? fact;
  renderFact();
}

function renderFact() {
  $("fact").hidden = !fact;
  if (!fact) return;
  $("fact-topic").replaceChildren(el("a", { href: `#topic/${fact.topic.id}` }, fact.topic.name));
  $("fact-title").textContent = fact.quote ? `“${fact.quote}”` : fact.title;
  $("fact-text").textContent = fact.quote ? fact.by : fact.text;
  $("fact-source").href = fact.source;
  labelKeep($("keep-fact"), fact);
}

$("next-fact").onclick = nextFact;
$("shuffle").onclick = shuffleCards;
$("card-count").onchange = () => {
  store("card-count", cardCount());
  renderHome();
};

$("keep-fact").onclick = () => keepFact(fact, $("keep-fact"));

// Pages

// Addresses: #home, #add, #all, #category/ID, #edit/ID, #knowledge, #topic/NAME
function currentHash() {
  const [, page, id] = location.hash.match(/^#(home|add|all|category|edit|knowledge|topic)(?:\/([a-z0-9-]+))?$/) ?? [];
  if (page === "category") return categories.some((c) => c.id === Number(id)) ? `#category/${id}` : "#all";
  if (page === "edit") return entries.some((e) => e.id === Number(id)) ? `#edit/${id}` : "#all";
  if (page === "topic") return findTopic(id) ? `#topic/${id}` : "#knowledge";
  return page ? `#${page}` : "#home";
}

function showPage() {
  const [page, id] = currentHash().slice(1).split("/");
  const isForm = page === "add" || page === "edit";
  $("page-home").hidden = page !== "home";
  $("page-form").hidden = !isForm;
  $("page-list").hidden = page !== "all" && page !== "category";
  $("page-knowledge").hidden = page !== "knowledge";
  $("page-topic").hidden = page !== "topic";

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
  const current = document.querySelector("#sidebar [aria-current]");
  const group = current?.closest("details");
  if (group) group.open = true;
  current?.scrollIntoView({ block: "nearest", inline: "nearest" });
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
  const data = await api("GET", "/all");
  ({ categories, entries } = data);
  topicsOff = new Set(data.topics_off);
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
  groups = await fetch("/facts.json").then((res) => res.json()).catch(() => []);
  facts = groups.flatMap((g) => g.topics.flatMap((topic) => topic.facts.map((f) => toFact(f, topic))));
  renderTopicNav();
  try {
    await load();
  } catch (err) {
    showPage();
    $("cards-empty").textContent = $("empty").textContent = err.message;
    return;
  }
  showPage();
}
start();
