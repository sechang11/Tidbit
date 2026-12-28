const $ = (id) => document.getElementById(id);

let settings = null; // follows, words, Tidbit's address
let fieldMap = null; // counts for every field and subfield
let picksWanted = 12;
let picksDrawn = ""; // what the list shows, so it isn't redrawn under someone reading
let picksDay = "";
let scope = null; // the field, subfield or topic on show: { kind, id }
let newestPage = 1;
let visits = 0; // so a slow answer for a page you left is dropped
const topicNames = {}; // from links already on screen, to fill a heading at once
let undoAction = null;
let toastTimer;
let pollTimer;

const LABELS = {
  open: ["Free to read", "The publisher or preprint server lets anyone read it."],
  listed: ["Listed as free", "The publisher shows it for free but gives no licence, so that can change."],
  copy: ["Free copy", "The journal charges, but a full copy is free elsewhere. The title links to it."],
  "early copy": ["Free: authors’ earlier version", "The journal charges, but the authors posted a version from before the final checks and edits. Details may differ."],
  closed: ["Paywalled", "No free copy was found. The summary is free; the full paper costs money or needs a library."],
};
const PREPRINT = ["Preprint: not peer reviewed yet", "Posted by its authors before other scientists have checked it. Some never pass that check."];
const BRIEF = ["News or short note", "Journals also print news, comments and letters. These aren’t studies, and never appear in your picks."];

async function api(method, path, data) {
  let res;
  try {
    res = await fetch("/api" + path, {
      method,
      headers: method === "GET" ? {} : { "Content-Type": "application/json" },
      body: method === "GET" ? undefined : JSON.stringify(data ?? {}),
    });
  } catch {
    throw new Error("Can’t reach Papers. Check your connection, then try again.");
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

function link(url, label, props = {}) {
  // Addresses come from other sites, so only real web links become clickable.
  if (!/^https?:\/\//i.test(url || "")) return el("span", {}, label);
  return el("a", { href: url, target: "_blank", rel: "noopener noreferrer", ...props }, label);
}

const number = (n) => Math.round(n).toLocaleString();
const percent = (part, whole) => `${Math.round((100 * part) / (whole || 1))}%`;

function change(row) {
  if (!row.then) return "new";
  const change = Math.round(100 * (row.now / row.then - 1));
  return change === 0 ? "0%" : `${change > 0 ? "+" : "−"}${Math.abs(change)}%`;
}

const moreOrFewer = (row) => `${change(row).replace(/^[+−]/, "")} ${row.now >= row.then ? "more" : "fewer"}`;

function day(iso, style = { day: "numeric", month: "long", year: "numeric" }) {
  return new Date(`${iso}T00:00`).toLocaleDateString(undefined, style);
}

function dates(start, end) {
  return `${day(start, { day: "numeric", month: "long" })} to ${day(end)}`;
}

// Papers

function by(paper) {
  const [first, second, ...rest] = paper.authors;
  if (!first) return "";
  if (!second) return first;
  if (!rest.length) return `${first} and ${second}`;
  return `${first}, ${second} and ${rest.length} other${rest.length > 1 ? "s" : ""}`;
}

function when(paper) {
  if (paper.date_precision === "year") return paper.published.slice(0, 4);
  return day(paper.published, paper.date_precision === "month" ? { month: "long", year: "numeric" } : undefined);
}

function label(kind, [name, meaning]) {
  return el("span", { className: `label ${kind}`, title: meaning }, name);
}

function renderPaper(paper, onRate = () => {}) {
  const li = el("li");
  if (paper.field_id) {
    const where = el("p", { className: "parents" }, el("a", { href: `#field/${paper.field_id}` }, paper.field));
    if (paper.subfield_id) where.append(" / ", el("a", { href: `#subfield/${paper.subfield_id}` }, paper.subfield));
    li.append(where);
  }
  li.append(el("h3", {}, link(paper.url, paper.title)));

  const labels = el("p", { className: "labels" }, label(paper.access === "closed" ? "closed" : "free", LABELS[paper.access]));
  if (paper.kind === "preprint") labels.append(label("warn", PREPRINT));
  if (paper.kind === "brief") labels.append(label("", BRIEF));
  li.append(labels);
  li.append(el("p", { className: "byline" }, [by(paper), paper.source, when(paper)].filter(Boolean).join(" · ")));

  li.append(el("p", { className: "text" }, paper.summary));
  if (paper.digest) li.append(el("p", { className: "why" }, "Written by AI from the authors’ summary, not from the full paper."));
  if (paper.abstract && paper.abstract !== paper.summary) {
    li.append(el("details", {}, el("summary", {}, paper.digest ? "The authors’ own summary" : "Full abstract"), el("p", { className: "text" }, paper.abstract)));
  }
  if (paper.why?.length) li.append(el("p", { className: "why" }, `Why this one: ${paper.why.join("; ")}.`));

  const meta = el("div", { className: "meta" });
  if (paper.pdf_url) meta.append(link(paper.pdf_url, "PDF"));
  if (paper.journal_url) meta.append(link(paper.journal_url, "Journal page"));
  if (settings?.tidbit) {
    const target = `${settings.tidbit}/#add?source=${encodeURIComponent(paper.url)}&title=${encodeURIComponent(paper.title)}&category=Studies`;
    meta.append(link(target, "Save to Tidbit"));
  }
  const like = el("button", { type: "button", onclick: () => rate(paper, paper.verdict > 0 ? 0 : 1, changed) });
  const dislike = el("button", { type: "button", onclick: () => rate(paper, paper.verdict < 0 ? 0 : -1, changed) });
  const showVerdict = () => {
    like.textContent = paper.verdict > 0 ? "Liked ✓" : "More like this";
    like.className = paper.verdict > 0 ? "quiet on" : "quiet";
    dislike.textContent = paper.verdict < 0 ? "Not for me ✓" : "Not for me";
    dislike.className = paper.verdict < 0 ? "quiet on" : "quiet";
  };
  const changed = () => { showVerdict(); onRate(li); };
  showVerdict();
  meta.append(el("span", { className: "actions" }, like, dislike));
  li.append(meta);
  return li;
}

async function rate(paper, verdict, onRate) {
  const before = paper.verdict;
  const save = async (value) => {
    await api("POST", "/rate", { id: paper.id, verdict: value });
    paper.verdict = value;
    onRate();
  };
  try {
    await save(verdict);
  } catch (err) {
    return toast(err.message);
  }
  const undo = () => save(before).catch((err) => toast(err.message));
  if (verdict > 0) toast("Noted. The next picks will lean this way.", undo);
  else if (verdict < 0) toast("Noted. Fewer like this.", undo);
}

// Picks

async function showPicks(asked = false) {
  const visit = ++visits;
  clearTimeout(pollTimer);
  if (!picksDrawn) $("picks-note").textContent = "Loading…";
  let found;
  try {
    found = await api("GET", `/today?count=${picksWanted}`);
  } catch (err) {
    if (visit === visits) $("picks-note").textContent = err.message;
    return;
  }
  if (visit !== visits) return;
  const lookAgain = () => (pollTimer = setTimeout(() => currentPage() === "picks" && showPicks(), 5000));
  // Don't swap yesterday's list for today's while someone is reading further down.
  if (picksDrawn && found.day !== picksDay && scrollY > 300 && !asked) return lookAgain();
  picksDay = found.day;
  $("picks-heading").textContent = `Picks for ${day(found.day, { weekday: "long", day: "numeric", month: "long" })}`;
  const first = !found.checked_at;
  const note = first
    ? ["Eight papers from eight fields, to learn what you like."]
    : [`Chosen from ${number(found.pool)} recent papers. Rate a few, and the next ones follow your taste.`];
  if (found.waiting) note.push(first ? "New ones are being fetched now, which takes about a minute the first time." : "Looking for newer papers now.");
  $("picks-note").textContent = [...note, ...found.problems].join(" ");
  $("more-picks").hidden = first || !found.more;
  const drawn = JSON.stringify([found.picks, settings?.tidbit]);
  if (drawn !== picksDrawn) {
    picksDrawn = drawn;
    $("picks").replaceChildren(...found.picks.map((p) => renderPaper(p, (li) => (li.hidden = p.verdict < 0))));
  }
  if (found.waiting) lookAgain();
}

$("more-picks").onclick = async () => {
  picksWanted += 12;
  $("more-picks").disabled = true;
  await showPicks(true);
  $("more-picks").disabled = false;
};

// Liked

async function showLiked() {
  const visit = ++visits;
  let rated;
  try {
    rated = await api("GET", "/rated");
  } catch (err) {
    if (visit === visits) $("liked-note").textContent = err.message;
    return;
  }
  if (visit !== visits) return;
  $("liked-note").textContent = rated.liked.length ? "" : "Nothing yet. Press “More like this” on a paper and it is kept here.";
  $("liked").replaceChildren(...rated.liked.map((p) => renderPaper(p, showLiked)));
  $("disliked-section").hidden = !rated.disliked.length;
  $("disliked-count").textContent = rated.disliked.length;
  $("disliked").replaceChildren(...rated.disliked.map((p) => renderPaper(p, showLiked)));
}

// Field map

async function loadMap() {
  fieldMap ??= await api("GET", "/map");
  const names = [...fieldMap.fields].sort((a, b) => a.name.localeCompare(b.name));
  $("nav-fields").replaceChildren(...names.map((f) => el("a", { href: `#field/${f.id}` }, f.name)));
  markCurrent();
  return fieldMap;
}

function countRow(row, href, most, weeks) {
  const bar = el("i");
  bar.style.width = `calc((100% - 62px) * ${row.now / most})`;
  const name = el("span", {}, el("a", { href }, row.name));
  name.setAttribute("role", "rowheader");
  if (row.about) name.append(el("small", {}, row.about));
  const cells = [
    el("span", { className: "bar" }, bar, number(row.now / weeks)),
    el("span", { className: row.clear ? "" : "unclear" }, change(row)),
    el("span", {}, percent(row.free, row.now)),
  ];
  cells.forEach((cell) => cell.setAttribute("role", "cell"));
  const line = el("div", { className: "line" }, name, ...cells);
  line.setAttribute("role", "row");
  tipFor(line, `${number(row.now)} papers in ${weeks} weeks, ${number(row.then)} a year earlier. ${number(row.free)} are free to read.${row.clear ? "" : " A change this small could be chance."}`);
  return line;
}

function countHead(first) {
  const head = el("div", { className: "line head" }, ...[first, "Papers a week", "In a year", "Free"].map((name) => {
    const cell = el("span", {}, name);
    cell.setAttribute("role", "columnheader");
    return cell;
  }));
  head.setAttribute("role", "row");
  return head;
}

async function showFields() {
  const visit = ++visits;
  if (!fieldMap) $("fields-note").textContent = "Counting papers. The first time takes about ten seconds.";
  try {
    await loadMap();
  } catch (err) {
    if (visit === visits) $("fields-note").textContent = err.message;
    return;
  }
  if (visit !== visits) return;
  const { fields, now, then, weeks, settling_weeks } = fieldMap;
  const total = (key) => fields.reduce((sum, f) => sum + f[key], 0);
  $("fields-note").textContent =
    `Established journals and conferences published about ${number(Math.round(total("now") / weeks / 100) * 100)} papers a week from ${dates(...now)}. ` +
    `That is ${moreOrFewer({ now: total("now"), then: total("then") })} than on the same dates in ${then[0].slice(0, 4)}. ${percent(total("free"), total("now"))} are free to read.`;
  $("fields-small-print").textContent =
    `The latest ${settling_weeks} weeks are left out, because journals are still filing them and they would look too quiet. ` +
    "A change in grey is too small to tell from chance. Preprints are not counted here.";
  const order = {
    now: (a, b) => b.now - a.now,
    growth: (a, b) => b.now / b.then - a.now / a.then,
    free: (a, b) => b.free / b.now - a.free / a.now,
    name: (a, b) => a.name.localeCompare(b.name),
  }[$("sort").value];
  const most = Math.max(...fields.map((f) => f.now));
  $("field-table").replaceChildren(
    countHead("Field"),
    ...[...fields].sort(order).map((f) => countRow(f, `#field/${f.id}`, most, weeks)),
  );
}

$("sort").onchange = showFields;

// One field, subfield or topic

function findCounts(kind, id) {
  for (const field of fieldMap?.fields ?? []) {
    if (kind === "field" && field.id === id) return { row: field };
    const row = kind === "subfield" && field.subfields.find((s) => s.id === id);
    if (row) return { row, field };
  }
  return {};
}

async function showScope(kind, id) {
  const visit = ++visits;
  scope = { kind, id };
  $("scope-heading").textContent = topicNames[id] ?? "";
  $("scope-about").textContent = "";
  $("scope-parents").replaceChildren();
  $("scope-figures").replaceChildren();
  $("scope-side").replaceChildren();
  $("scope-side").hidden = kind === "topic";
  $("follow").hidden = true;
  const asked = kind === "topic" ? api("GET", `/topics?topic=${id}`) : loadMap();
  asked.catch(() => {}); // reported below
  showNewest(true);
  try {
    if (kind === "topic") {
      const topic = await asked;
      if (visit !== visits) return;
      $("scope-heading").textContent = topic.name;
      $("scope-about").textContent = topic.about;
      $("scope-parents").replaceChildren(
        el("a", { href: `#field/${topic.field_id}` }, topic.field), " / ",
        el("a", { href: `#subfield/${topic.subfield_id}` }, topic.subfield),
      );
      return;
    }
    await asked;
    if (visit !== visits) return;
    const { row, field } = findCounts(kind, id);
    if (!row) throw new Error("There is no such field.");
    $("scope-heading").textContent = row.name;
    $("scope-about").textContent = row.about ?? "";
    if (field) $("scope-parents").replaceChildren(el("a", { href: `#field/${field.id}` }, field.name));
    renderFigures(row, null);
    renderFollow();
    if (kind === "field") $("scope-side").replaceChildren(renderSubfields(row));
    const topics = await api("GET", `/topics?${kind}=${id}`);
    if (visit !== visits) return;
    renderFigures(row, topics.preprints);
    $("scope-side").prepend(...renderTopics(topics));
  } catch (err) {
    if (visit === visits) $("scope-about").textContent = err.message;
  }
}

function renderFigures(row, preprints) {
  const { now, then, weeks } = fieldMap;
  const compared = !row.then ? "none a year earlier"
    : !row.clear ? "about the same as a year earlier"
    : `${moreOrFewer(row)} than a year earlier`;
  const parts = [
    el("b", {}, `${number(row.now / weeks)} papers a week`), ` in established journals, ${compared}. `,
    el("b", {}, `${percent(row.free, row.now)} free`), " to read. ",
  ];
  if (preprints) parts.push("Another ", el("b", {}, `${number(preprints.per_week)} a week`), " are posted as preprints. ");
  let small = `Journals: ${dates(...now)}, against the same dates in ${then[0].slice(0, 4)}.`;
  if (preprints) small += ` Preprints: ${dates(preprints.start, preprints.end)}.`;
  $("scope-figures").replaceChildren(...parts, el("small", {}, small));
}

function sideSection(heading, ...content) {
  // Folded on small screens, where the papers would otherwise be far down the page.
  return el("details", { open: innerWidth > 1100 }, el("summary", {}, el("h3", {}, heading)), ...content);
}

function renderTopics({ busiest, growing }) {
  const { weeks } = fieldMap;
  const list = (heading, rows, figure) => sideSection(heading, el("ul", { className: "topics" }, ...rows.map((t) => {
    topicNames[t.id] = t.name;
    const li = el("li", {}, el("a", { href: `#topic/${t.id}` }, t.name), el("span", { className: "count" }, figure(t)));
    if (t.about) tipFor(li, t.about);
    return li;
  })));
  const sections = [list("Busiest topics", busiest, (t) => `${number(t.now / weeks)} a week`)];
  if (growing.length) sections.push(list("Growing fastest", growing, (t) => (t.then ? `${change(t)}, ${number(t.now / weeks)} a week` : `new, ${number(t.now / weeks)} a week`)));
  return sections;
}

function renderSubfields(field) {
  const { weeks, follows } = fieldMap;
  const rows = [...field.subfields].filter((s) => s.now).sort((a, b) => b.now - a.now);
  const list = el("ul", { className: "topics" }, ...rows.map((s) => {
    const figure = el("span", { className: "count" }, `${number(s.now / weeks)} a week, `, el("span", { className: s.clear ? "clear" : "" }, change(s)));
    const li = el("li", {}, el("a", { href: `#subfield/${s.id}` }, s.name), figure);
    if (follows.includes(s.id)) li.append(el("span", { className: "count" }, "Following"));
    return li;
  }));
  const section = sideSection("Subjects", list);
  if (rows.length > 12) {
    list.classList.add("short");
    const all = el("button", { type: "button", className: "quiet" }, `Show all ${rows.length}`);
    all.onclick = () => { list.classList.remove("short"); all.remove(); };
    section.append(all);
  }
  return section;
}

function renderFollow() {
  const following = scope.kind === "subfield" && fieldMap.follows.includes(scope.id);
  $("follow").hidden = scope.kind !== "subfield";
  $("follow").textContent = following ? "Following ✓" : "Follow";
  $("follow").className = following ? "" : "primary";
}

async function setFollow(id, on) {
  const { follows } = await api("PUT", "/follow", { id, on });
  if (settings) settings.follows = follows;
  if (fieldMap) fieldMap.follows = Object.keys(follows);
}

$("follow").onclick = async () => {
  const { id } = scope;
  const on = !fieldMap.follows.includes(id);
  try {
    await setFollow(id, on);
    if (scope.id === id) renderFollow();
    toast(on ? "Following. Picks will lean towards this subject." : "No longer following.");
  } catch (err) {
    toast(err.message);
  }
};

async function showNewest(fromStart) {
  const { kind, id } = scope;
  newestPage = fromStart ? 1 : newestPage + 1;
  const preprints = document.querySelector("input[name=kind]:checked").value;
  $("free-only-label").hidden = Boolean(preprints); // preprints are always free
  const query = new URLSearchParams({ [kind]: id, page: newestPage });
  if (preprints) query.set("preprints", 1);
  else if ($("free-only").checked) query.set("free", 1);
  const asked = (showNewest.asked = query.toString());
  if (fromStart) $("newest").replaceChildren();
  $("more-newest").hidden = true;
  $("newest-note").hidden = false;
  $("newest-note").textContent = "Loading…";
  try {
    const found = await api("GET", `/newest?${query}`);
    if (showNewest.asked !== asked) return;
    $("newest").append(...found.papers.map((p) => renderPaper(p)));
    $("more-newest").hidden = !found.more;
    $("newest-note").hidden = $("newest").children.length > 0;
    $("newest-note").textContent = "Nothing from the last four months.";
  } catch (err) {
    if (showNewest.asked === asked) $("newest-note").textContent = err.message;
  }
}

$("more-newest").onclick = () => showNewest(false);
$("free-only").onchange = () => showNewest(true);
for (const choice of document.getElementsByName("kind")) choice.onchange = () => showNewest(true);

// How it works

async function showAbout() {
  const visit = ++visits;
  $("labels").replaceChildren(...[...Object.values(LABELS), PREPRINT, BRIEF].flatMap(([name, meaning]) => [el("dt", {}, name), el("dd", {}, meaning)]));
  try {
    await loadMap();
  } catch (err) {
    if (visit === visits) $("counting").textContent = err.message;
    return;
  }
  if (visit !== visits) return;
  const { fields, now, then, weeks, settling_weeks } = fieldMap;
  const total = (key) => fields.reduce((sum, f) => sum + f[key], 0);
  $("free-share").textContent =
    `No. Of the ${number(total("now"))} papers that established journals and conferences published from ${dates(...now)}, ` +
    `${percent(total("free"), total("now"))} are free to read somewhere, legally. Preprints are nearly all free. The rest is behind a paywall.`;
  $("counting").textContent =
    `Counts cover about 38,000 established journals and conferences, for the ${weeks} weeks from ${dates(...now)}, against the same dates in ${then[0].slice(0, 4)}. ` +
    `They are recounted every week. The latest ${settling_weeks} weeks are left out: papers keep arriving in the catalogue for weeks after they are published, so the newest weeks always look too quiet. ` +
    "Preprints are shown separately and not compared with last year, because a preprint that has since come out in a journal is counted there. " +
    "Part of any growth is the catalogue itself getting more complete, so treat small changes with care.";
}

// Settings

async function showSettings() {
  const visit = ++visits;
  try {
    settings = await api("GET", "/settings");
  } catch (err) {
    return toast(err.message);
  }
  if (visit !== visits) return;
  renderFollows();
  $("words").value = settings.words.join(", ");
  $("tidbit").value = settings.tidbit;
  $("new-token").hidden = true;
  renderToken();
  const checked = settings.checked_at && new Date(settings.checked_at * 1000).toLocaleString(undefined, { dateStyle: "medium", timeStyle: "short" });
  $("check-note").textContent = [
    settings.checking ? "Looking for new papers now." : checked ? `Last checked ${checked}. It looks again every day.` : "Not checked yet.",
    ...settings.problems,
  ].join(" ");
  $("key-note").textContent = settings.has_openalex_key
    ? "Using your own OpenAlex key, which has a larger daily allowance."
    : settings.hosted
      ? "No OpenAlex key is set. Without one, this server shares a small daily allowance with others at the same address, and it can run out. A free key fixes that: see the README."
      : "No OpenAlex key is set. That is fine on your own computer.";
  $("retold-note").textContent = settings.retold_by
    ? `On. Each day’s first twelve picks are retold in plain words by Claude (${settings.retold_by}), from the authors’ summary. Only the title and that summary are sent.`
    : "Off: you see sentences from the authors’ own summary. Claude can retell each day’s picks in plain words instead. That needs an Anthropic API key, which costs money: see the README.";
}

function renderFollows() {
  const rows = Object.entries(settings.follows).sort((a, b) => a[1].localeCompare(b[1]));
  $("follows").replaceChildren(...rows.map(([id, name]) => {
    const remove = el("button", { type: "button", className: "quiet", title: `Stop following ${name}` }, "Unfollow");
    remove.setAttribute("aria-label", `Stop following ${name}`);
    remove.onclick = async () => {
      try {
        await setFollow(id, false);
        renderFollows();
        toast(`No longer following ${name}.`, async () => {
          await setFollow(id, true).catch((err) => toast(err.message));
          renderFollows();
        });
      } catch (err) {
        toast(err.message);
      }
    };
    return el("li", {}, el("a", { href: `#subfield/${id}` }, name), remove);
  }));
  if (!rows.length) $("follows").append(el("li", {}, "None. Picks go by your ratings and by how readable a paper is."));
}

function renderToken() {
  $("token-note").textContent = settings.has_token
    ? "A token is set. Tidbit’s server uses it to ask for your picks. Making a new one stops the old one working."
    : "Tidbit’s server needs a token to ask this reader for your picks. The token opens your picks and nothing else.";
  $("make-token").textContent = settings.has_token ? "Make a new token" : "Make a token";
  $("drop-token").hidden = !settings.has_token;
}

function onSave(form, error, save) {
  $(form).onsubmit = async (event) => {
    event.preventDefault();
    $(error).hidden = true;
    try {
      await save();
      toast("Saved");
    } catch (err) {
      $(error).textContent = err.message;
      $(error).hidden = false;
    }
  };
}

onSave("words-form", "words-error", async () => {
  settings.words = (await api("PUT", "/words", { words: $("words").value })).words;
  $("words").value = settings.words.join(", ");
});

onSave("tidbit-form", "tidbit-error", async () => {
  settings.tidbit = (await api("PUT", "/tidbit", { address: $("tidbit").value })).tidbit;
  $("tidbit").value = settings.tidbit;
});

$("make-token").onclick = async () => {
  try {
    $("token").value = (await api("POST", "/token")).token;
    $("new-token").hidden = false;
    settings.has_token = true;
    renderToken();
    $("token").select();
  } catch (err) {
    toast(err.message);
  }
};

$("copy-token").onclick = async () => {
  try {
    await navigator.clipboard.writeText($("token").value);
    toast("Copied");
  } catch {
    $("token").select();
    toast("Press Ctrl+C to copy.");
  }
};

$("drop-token").onclick = async () => {
  try {
    await api("DELETE", "/token");
    settings.has_token = false;
    $("new-token").hidden = true;
    renderToken();
    toast("Token removed. Tidbit can no longer ask for your picks.");
  } catch (err) {
    toast(err.message);
  }
};

$("logout").onclick = async () => {
  await api("POST", "/logout").catch(() => {});
  location.reload();
};

// Hints that follow the pointer, or sit under what has the keyboard's focus

function tipFor(node, words) {
  const show = (x, y) => {
    $("tip").textContent = words;
    $("tip").hidden = false;
    const box = $("tip").getBoundingClientRect();
    $("tip").style.left = `${Math.max(8, Math.min(x, innerWidth - box.width - 8))}px`;
    $("tip").style.top = `${y + box.height + 8 > innerHeight ? y - box.height - 28 : y}px`;
  };
  node.onpointermove = (e) => e.pointerType === "mouse" && show(e.clientX + 12, e.clientY + 18);
  node.onpointerleave = hideTip;
  node.addEventListener("focusin", (e) => {
    if (!e.target.matches(":focus-visible")) return;
    const box = e.target.getBoundingClientRect();
    show(box.left, box.bottom + 8);
  });
  node.addEventListener("focusout", hideTip);
}

const hideTip = () => ($("tip").hidden = true);

function toast(message, undo = null) {
  clearTimeout(toastTimer);
  undoAction = undo;
  $("toast-text").textContent = message;
  $("undo").hidden = !undo;
  $("toast").hidden = false;
  toastTimer = setTimeout(() => ($("toast").hidden = true), undo ? 8000 : 4000);
}

$("undo").onclick = () => {
  $("toast").hidden = true;
  undoAction?.();
};

// Getting around

const PAGES = { picks: showPicks, liked: showLiked, fields: showFields, about: showAbout, settings: showSettings };

function currentPage() {
  const [name] = location.hash.slice(1).split("/");
  return name in PAGES || ["field", "subfield", "topic"].includes(name) ? name : "picks";
}

function markCurrent() {
  const current = location.hash || "#picks";
  for (const a of document.querySelectorAll("#sidebar a")) {
    if (a.hash === current) a.setAttribute("aria-current", "page");
    else a.removeAttribute("aria-current");
  }
}

function showPage() {
  const name = currentPage();
  const [, id = ""] = location.hash.slice(1).split("/");
  for (const page of document.querySelectorAll("main")) {
    page.hidden = page.id !== `page-${name in PAGES ? name : "scope"}`;
  }
  hideTip();
  markCurrent();
  scrollTo(0, 0);
  if (name in PAGES) PAGES[name]();
  else showScope(name, id);
}

window.onhashchange = showPage;

// Left open overnight, the page catches up with the new day when you come back to it.
document.addEventListener("visibilitychange", () => {
  if (!document.hidden && currentPage() === "picks") showPicks();
});

(async () => {
  try {
    settings = await api("GET", "/settings");
    $("logout").hidden = !settings.hosted;
  } catch {} // the page itself will say what is wrong
  showPage();
  loadMap().catch(() => {});
})();
