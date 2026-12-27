"""Where the papers come from.

OpenAlex covers journals and preprint servers, sorts papers into fields, and knows
where the free copies are. arXiv is also asked directly for its newest papers, because
they reach OpenAlex a few days later. Both are free and open; both ask to be used gently.
"""
import gzip
import html
import json
import os
import re
import sqlite3
import threading
import time
import xml.etree.ElementTree as ET
import zlib
from contextlib import closing
from datetime import timedelta
from http.client import HTTPException
from io import BytesIO
from urllib.error import HTTPError, URLError
from urllib.parse import urlencode, urlsplit
from urllib.request import Request, urlopen

HOUR = 3600
DAY = 24 * HOUR
MAX_BYTES = 30_000_000
NAMES = {"api.openalex.org": "OpenAlex", "export.arxiv.org": "arXiv"}
# Seconds between requests. arXiv asks for at least three, on a single connection.
PAUSES = {"api.openalex.org": 0.15, "export.arxiv.org": 3.2}

OPENALEX = "https://api.openalex.org"
ARXIV = "https://export.arxiv.org/api/query"
FIELDS = (
    "id,doi,title,publication_date,publication_date_precision,type,primary_topic,"
    "primary_location,best_oa_location,open_access,authorships,abstract_inverted_index,"
    "referenced_works_count"
)
# "Core" is a list of about 38,000 established journals and conferences kept by the
# research group CWTS. It leaves out bulk uploads, which would swamp every count.
JOURNALS = (
    "primary_location.source.type:journal|conference,primary_location.source.is_core:true,"
    "type:article|review|conference-paper|letter|data-paper|software-paper"
)
EXACT_DATE = "publication_date_precision:day"
READABLE = "has_abstract:true,language:en"
PREPRINT_SERVERS = {
    "arXiv": "S4306400194",
    "bioRxiv": "S4306402567",
    "medRxiv": "S3005729997",
    "PsyArXiv": "S4306401687",
    "SocArXiv": "S4306401238",
    "ChemRxiv": "S4393918830",
    "EarthArXiv": "S4306402614",
    "EcoEvoRxiv": "S4306402488",
    "EdArXiv": "S4306402530",
}

# Journals that publish across subjects, or that lay readers tend to enjoy. By ISSN.
BROAD_JOURNALS = {
    "general science": {
        "Nature": "0028-0836", "Science": "0036-8075", "PNAS": "0027-8424",
        "PNAS Nexus": "2752-6542", "Science Advances": "2375-2548", "Current Biology": "0960-9822",
        "Proceedings of the Royal Society B": "0962-8452", "Royal Society Open Science": "2054-5703",
    },
    "people": {
        "Nature Human Behaviour": "2397-3374", "Psychological Science": "0956-7976",
        "Communications Psychology": "2731-9121",
        "Journal of Personality and Social Psychology": "0022-3514",
        "Social Psychological and Personality Science": "1948-5506",
        "Journal of Social and Personal Relationships": "0265-4075",
        "Personal Relationships": "1350-4126", "Evolution and Human Behavior": "1090-5138",
        "Emotion": "1528-3542", "Cognition": "0010-0277", "Antiquity": "0003-598X",
    },
    "earth, sky and health": {
        "Nature Astronomy": "2397-3366", "Nature Geoscience": "1752-0894",
        "Nature Climate Change": "1758-678X", "Nature Ecology & Evolution": "2397-334X",
        "PLoS Biology": "1544-9173", "Nature Medicine": "1078-8956", "BMJ": "1756-1833",
        "JAMA": "0098-7484",
    },
}
# These also print news and opinion, which OpenAlex files as ordinary articles.
MAGAZINES = {"0028-0836", "0036-8075", "1756-1833", "0959-8138", "0098-7484", "0140-6736", "0028-4793"}

# arXiv's own categories, matched to an OpenAlex subfield (four digits) or, where none fits,
# a whole field (two digits). The first group is what gets asked for: subjects where a
# curious outsider can often follow the abstract.
ARXIV_ASKED = {
    "physics.pop-ph": "31", "physics.soc-ph": "31", "physics.hist-ph": "1207",
    "astro-ph.EP": "3103", "q-bio.NC": "2805", "q-bio.PE": "1105", "econ.GN": "20",
    "cs.CY": "17", "cs.HC": "1709", "math.HO": "26", "stat.AP": "2613",
}
ARXIV_OTHERS = {
    "physics.geo-ph": "1908", "physics.ao-ph": "1902", "physics.bio-ph": "1304",
    "physics.space-ph": "1912", "cs.AI": "1702", "cs.CL": "1702", "cs.LG": "1702",
    "cs.CV": "1707", "cs.SD": "1711", "cs.RO": "2207", "astro-ph": "3103", "cs": "17",
    "math": "26", "math-ph": "2610", "stat": "2613", "econ": "20", "q-fin": "2003",
    "q-bio": "13", "eess": "22", "cond-mat": "3104",
}


class SourceError(Exception):
    """A site could not answer. The message is fit to show."""


def open_url(url, headers):
    """Fetch one page and return its text."""
    with urlopen(Request(url, headers=headers), timeout=40) as reply:
        body = reply.read(MAX_BYTES)
        if reply.headers.get("Content-Encoding") == "gzip":
            with gzip.GzipFile(fileobj=BytesIO(body)) as packed:
                body = packed.read(MAX_BYTES)
    return body.decode("utf-8")


class Fetcher:
    """Asks each site one question at a time, with pauses, and keeps every answer.

    When a site fails, an older answer is better than none.
    """

    def __init__(self, db_path, open_url=open_url, clock=time.monotonic, sleep=time.sleep):
        self.db_path, self.open_url, self.clock, self.sleep = db_path, open_url, clock, sleep
        self.locks = {host: threading.Lock() for host in PAUSES}
        self.free_at = dict.fromkeys(PAUSES, float("-inf"))
        self.trouble = dict.fromkeys(PAUSES)  # what went wrong last time, until free_at

    def saved(self, url):
        with closing(sqlite3.connect(self.db_path, timeout=10)) as db:
            row = db.execute("SELECT body, fetched_at FROM cache WHERE url = ?", (url,)).fetchone()
        return (zlib.decompress(row[0]).decode(), row[1]) if row else None

    def save(self, url, body):
        with closing(sqlite3.connect(self.db_path, timeout=10)) as db, db:
            db.execute(
                "INSERT OR REPLACE INTO cache (url, body, fetched_at) VALUES (?, ?, ?)",
                (url, zlib.compress(body.encode()), time.time()),
            )

    def get(self, url, max_age):
        """Return the text at url, from the saved copy if it is younger than max_age seconds."""
        saved = self.saved(url)
        if saved and time.time() - saved[1] < max_age:
            return saved[0]
        host = urlsplit(url).hostname
        with self.locks[host]:
            saved = self.saved(url)  # another visitor may have just asked the same thing
            if saved and time.time() - saved[1] < max_age:
                return saved[0]
            try:
                body = self.ask(host, url)
            except SourceError:
                if saved:
                    return saved[0]
                raise
            self.save(url, body)
            return body

    def ask(self, host, url):
        """One request, after a polite pause. After a failure, leave the site alone for a while."""
        wait = self.free_at[host] - self.clock()
        if self.trouble[host] and wait > 0:
            raise SourceError(self.trouble[host])
        if wait > 0:
            self.sleep(wait)
        headers = {"User-Agent": "PaperReader/1.0", "Accept-Encoding": "gzip"}
        key = os.environ.get("OPENALEX_API_KEY", "").strip()
        if key and host == "api.openalex.org":
            headers["Authorization"] = f"Bearer {key}"
        self.trouble[host], rest = None, 60
        for last_try in (False, True):
            try:
                body = self.open_url(url, headers)
                self.free_at[host] = self.clock() + PAUSES[host]
                return body
            except HTTPError as err:
                if err.code < 500 or last_try:
                    self.trouble[host], rest = explain(NAMES[host], err)
                    break
            except (URLError, OSError, HTTPException, EOFError, zlib.error, UnicodeDecodeError):
                if last_try:
                    self.trouble[host] = f"Can't reach {NAMES[host]} right now. Try again in a few minutes."
                    break
            self.sleep(max(2, PAUSES[host]))
        self.free_at[host] = self.clock() + rest
        raise SourceError(self.trouble[host])


def explain(name, err):
    """Turn a refusal into (a message, seconds to leave the site alone)."""
    if err.code != 429:
        return f"{name} answered with an error ({err.code}). Try again in a few minutes.", 60
    try:
        rest = min(max(float(err.headers.get("Retry-After")), 60), DAY)
    except (AttributeError, TypeError, ValueError):
        rest = 60
    if b"daily_budget" in err.read(2000):
        return f"{name}'s free allowance for today is used up. It renews within a day.", rest
    return f"{name} asked us to slow down. Try again in a few minutes.", rest


# Reading what the sites send

# Only real tags: "p <0.05 and n> 3" must survive.
TAG = re.compile(
    r"</?(?:jats:|mml:)?(?:i|b|u|a|p|br|em|strong|small|sub|sup|sc|scp|span|div|title|sec|italic|bold"
    r"|inline-formula|tex-math|math|mi|mo|mn|ms|mrow|msub|msup|msubsup|mtext|mover|munder|mfrac|msqrt"
    r"|mstyle|mspace|mfenced|semantics|annotation)(?:\s[^<>]*)?/?>",
    re.IGNORECASE,
)


def clean(text):
    """Titles and abstracts arrive with bits of HTML in them."""
    text = html.unescape(TAG.sub("", html.unescape(text or "")))
    return re.sub(r"\bCO 2\b", "CO2", " ".join(text.split()))


def untex(text):
    """arXiv's titles and abstracts are written for TeX. Keep the words, drop the markup."""
    text = text.replace("\\$", "\0")
    text = re.sub(r"\\(?:text|math|em|it|bf|rm|sc)\w*\s*\{([^{}]*)\}", r"\1", text)

    def symbol(found):  # \alpha has the same name in HTML
        as_html = f"&{found.group(1)};"
        character = html.unescape(as_html)
        return character if character != as_html else ""
    text = re.sub(r"\\([A-Za-z]+)\s?", symbol, text)
    text = re.sub(r"\\([%&_#,;! ])", r"\1", text)
    text = re.sub(r"(?<=\S)~(?=\S)", " ", re.sub(r"[{}$]", "", text))
    text = text.replace("``", "“").replace("''", "”").replace(" --- ", " – ").replace(" -- ", " – ")
    return " ".join(text.replace("\0", "$").split())


def calm(title):
    """Some journals send titles in capitals."""
    letters = [c for c in title if c.isalpha()]
    if len(letters) < 12 or sum(c.isupper() for c in letters) < 0.8 * len(letters):
        return title
    small = {"a", "an", "and", "as", "at", "by", "for", "from", "in", "of", "on", "or", "the", "to", "with"}
    lowered = [w.lower() for w in title.split()]
    return " ".join(w if i and w in small else w[:1].upper() + w[1:] for i, w in enumerate(lowered))


def web_link(url):
    return url if isinstance(url, str) and re.match(r"https?://", url) else None


def rebuild_abstract(index):
    """OpenAlex stores an abstract as each word with its positions."""
    placed = sorted((spot, word) for word, spots in (index or {}).items() for spot in spots)
    text = clean(" ".join(word for _, word in placed))
    return re.sub(r"^(?i:abstract|summary|significance)(?:[:.]\s*|\s+(?=[A-Z]))", "", text)


def short_id(openalex_url):
    return openalex_url.rsplit("/", 1)[-1] if openalex_url else None


def paper_from_openalex(work):
    place, copy = work.get("primary_location") or {}, work.get("best_oa_location") or {}
    source, topic = place.get("source") or {}, work.get("primary_topic") or {}
    subfield, field = topic.get("subfield") or {}, topic.get("field") or {}
    doi = work.get("doi") or ""
    abstract = rebuild_abstract(work.get("abstract_inverted_index"))
    title = re.sub(r"(?<=[a-z])\.$", "", calm(clean(work.get("title")))) or "Untitled"
    on_arxiv = re.search(r"10\.48550/arxiv\.(.+)$", doi, re.IGNORECASE)
    if on_arxiv:
        title, abstract = untex(title), untex(abstract)
    if "10.1038/" in doi:  # Nature's reference numbers get stuck to the word before them
        abstract = re.sub(r"(?<=[a-z]{4})\d{1,2}(?:[,–-]\d{1,2})*(?=[\s.,;:)]|$)", "", abstract)

    kind = "article"
    if source.get("type") == "repository" or work.get("type") == "preprint":
        kind = "preprint"
    else:
        length = len(abstract.split())
        few_references = work.get("referenced_works_count", 0) < 10
        in_magazine = bool(MAGAZINES & set(source.get("issn") or []))
        if length < 70 or "10.1038/d41586" in doi or (in_magazine and few_references and length < 150):
            kind = "brief"

    page = web_link(place.get("landing_page_url")) or web_link(doi) or web_link(work.get("id"))
    if place.get("is_oa"):
        # "Bronze" is free on the publisher's site with no licence saying it will stay so.
        bronze = (work.get("open_access") or {}).get("oa_status") == "bronze"
        access, url, pdf = "listed" if bronze else "open", page, place.get("pdf_url") or copy.get("pdf_url")
    elif web_link(copy.get("landing_page_url")) or web_link(copy.get("pdf_url")):
        early = copy.get("version") == "submittedVersion"
        access, pdf = "early copy" if early else "copy", copy.get("pdf_url")
        url = web_link(copy.get("landing_page_url")) or pdf
    else:
        access, url, pdf = "closed", page, None

    return {
        "id": f"arxiv:{on_arxiv.group(1).lower()}" if on_arxiv else short_id(work["id"]),
        "title": title,
        "abstract": abstract,
        "kind": kind,
        "topic_id": short_id(topic.get("id")),
        "topic": topic.get("display_name"),
        "subfield_id": short_id(subfield.get("id")),
        "subfield": subfield.get("display_name"),
        "field_id": short_id(field.get("id")),
        "field": field.get("display_name"),
        "published": work["publication_date"],
        "date_precision": work.get("publication_date_precision") or "day",
        "authors": [
            clean((a.get("author") or {}).get("display_name") or a.get("raw_author_name"))
            for a in work.get("authorships") or []
        ],
        "source": re.sub(r"\s*\((OSF Preprints|Cold Spring Harbor Laboratory)\)$", "", clean(source.get("display_name"))),
        "url": url,
        "pdf_url": web_link(pdf),
        "journal_url": page if url != page else None,
        "access": access,
    }


def arxiv_place(category):
    everything = {**ARXIV_OTHERS, **ARXIV_ASKED}
    # Whatever isn't listed is one of arXiv's many corners of physics.
    return everything.get(category) or everything.get(category.split(".")[0]) or "31"


def papers_from_arxiv(feed, places):
    """places maps a subfield or field id to its (subfield, field id, field)."""
    atom, extra = "{http://www.w3.org/2005/Atom}", "{http://arxiv.org/schemas/atom}"
    try:
        entries = ET.fromstring(feed).findall(f"{atom}entry")
    except ET.ParseError:
        raise SourceError("arXiv sent something unreadable. Try again later.")
    papers = []
    for entry in entries:
        found = re.search(r"arxiv\.org/abs/(.+?)(v\d+)?$", entry.findtext(f"{atom}id") or "")
        if not found or entry.find(f"{extra}doi") is not None or entry.find(f"{extra}journal_ref") is not None:
            continue  # already out in a journal, where OpenAlex will find it
        paper_id = found.group(1)
        category = entry.find(f"{extra}primary_category")
        place = arxiv_place(category.get("term", "") if category is not None else "")
        subfield, field_id, field = places.get(place) or places.get(place[:2]) or (None, None, None)
        papers.append({
            "id": f"arxiv:{paper_id.lower()}",
            "title": calm(untex(clean(entry.findtext(f"{atom}title")))) or "Untitled",
            "abstract": untex(clean(entry.findtext(f"{atom}summary"))),
            "kind": "preprint",
            "topic_id": None,
            "topic": None,
            "subfield_id": place if subfield else None,
            "subfield": subfield,
            "field_id": field_id,
            "field": field,
            "published": (entry.findtext(f"{atom}published") or "")[:10],
            "date_precision": "day",
            "authors": [clean(name.text) for name in entry.iter(f"{atom}name")],
            "source": "arXiv",
            "url": f"https://arxiv.org/abs/{paper_id}",
            "pdf_url": f"https://arxiv.org/pdf/{paper_id}",
            "journal_url": None,
            "access": "open",
        })
    return papers


# Asking questions

def openalex(fetcher, path, max_age, **params):
    url = f"{OPENALEX}/{path}?{urlencode(params, safe=':|,')}"
    try:
        return json.loads(fetcher.get(url, max_age))
    except ValueError:
        raise SourceError("OpenAlex sent something unreadable. Try again later.")


def between(start, end):
    return f"from_publication_date:{start},to_publication_date:{end}"


def list_papers(fetcher, filters, max_age, per_page=25, page=1):
    found = openalex(
        fetcher, "works", max_age, filter=filters, sort="publication_date:desc",
        per_page=per_page, page=page, select=FIELDS,
    )
    return [paper_from_openalex(work) for work in found["results"]], found["meta"]["count"]


def newest(fetcher, today, scope, scope_id, preprints=False, free=False, page=1):
    """The newest papers in one field, subfield or topic."""
    level = {"field": "primary_topic.field.id", "subfield": "primary_topic.subfield.id", "topic": "primary_topic.id"}
    where = (
        "type:preprint,primary_location.source.id:" + "|".join(PREPRINT_SERVERS.values())
        if preprints else JOURNALS
    )
    filters = [
        f"{level[scope]}:{scope_id}", where, EXACT_DATE, READABLE,
        between(today - timedelta(days=120), today),
    ]
    if free and not preprints:
        filters.append("open_access.is_oa:true")
    return list_papers(fetcher, ",".join(filters), 6 * HOUR, page=page)


def past_month(today):
    return between(today - timedelta(days=30), today)


def followed(fetcher, today, subfield_id):
    """The newest journal papers in a subject the visitor follows."""
    filters = f"primary_topic.subfield.id:{subfield_id},{JOURNALS},{EXACT_DATE},{READABLE},{past_month(today)}"
    return list_papers(fetcher, filters, 12 * HOUR, per_page=50)[0]


def candidates(fetcher, today, follows, places, pages=1):
    """Yield functions that each ask one question and return papers.

    One page of the newest is enough each day; more pages catch up on the past month.
    """

    def broad(issns, page):
        filters = f"primary_location.source.issn:{'|'.join(issns)},type:article|review,{READABLE},{past_month(today)}"
        return lambda: list_papers(fetcher, filters, 12 * HOUR, per_page=100, page=page)[0]

    def preprints():
        servers = "|".join(i for name, i in PREPRINT_SERVERS.items() if name != "arXiv")
        filters = (
            f"primary_topic.subfield.id:{'|'.join(follows)},type:preprint,"
            f"primary_location.source.id:{servers},{EXACT_DATE},{READABLE},{past_month(today)}"
        )
        return list_papers(fetcher, filters, 12 * HOUR, per_page=100)[0]

    def arxiv():
        query = urlencode({
            "search_query": " OR ".join(f"cat:{c}" for c in ARXIV_ASKED),
            "sortBy": "submittedDate", "sortOrder": "descending", "max_results": 200,
        })
        return papers_from_arxiv(fetcher.get(f"{ARXIV}?{query}", 12 * HOUR), places)

    yield arxiv
    for journals in BROAD_JOURNALS.values():
        for page in range(1, pages + 1):
            yield broad(journals.values(), page)
    for subfield_id in follows:
        yield lambda subfield_id=subfield_id: followed(fetcher, today, subfield_id)
    if follows:
        yield preprints


def by_doi(fetcher, dois):
    return list_papers(fetcher, "doi:" + "|".join(dois), 20 * HOUR, per_page=100)[0]


# Counting

SETTLING_DAYS = 42  # recent weeks look too quiet until journals finish filing them
WEEKS = 8


def year_before(day):
    try:
        return day.replace(year=day.year - 1)
    except ValueError:  # 29 February
        return day.replace(year=day.year - 1, day=28)


def windows(today):
    """Eight whole weeks ending six weeks ago or more, and the same dates a year earlier.

    The same dates, not the same weekdays: publishers date a lot of papers to the first of a
    month, so both spans must hold the same number of those. Eight weeks evens out weekdays.
    """
    end = today - timedelta(days=SETTLING_DAYS)
    end -= timedelta(days=(end.weekday() + 1) % 7)  # back to a Sunday
    start = end - timedelta(days=7 * WEEKS - 1)
    return (start, end), (year_before(start), year_before(end))


def count_by(fetcher, group, filters, max_age=6 * DAY):
    found = openalex(fetcher, "works", max_age, filter=filters, group_by=group, per_page=200)
    return {short_id(g["key"]): (g["key_display_name"], g["count"]) for g in found["group_by"]}


def build_map(fetcher, today):
    """Count papers in every subfield, now and a year earlier, and how many are free."""
    now, then = windows(today)
    counts = {}
    for name, span, extra in (("now", now, ""), ("then", then, ""), ("free", now, ",open_access.is_oa:true")):
        counts[name] = {}
        for domain in (1, 2, 3, 4):  # one answer holds at most 200 subfields
            filters = f"primary_topic.domain.id:{domain},{JOURNALS},{EXACT_DATE},{between(*span)}{extra}"
            counts[name].update(count_by(fetcher, "primary_topic.subfield.id", filters))
    fields = {}
    for page in (1, 2):
        for row in openalex(fetcher, "subfields", 6 * DAY, per_page=200, page=page, select="id,display_name,field")["results"]:
            subfield = {"id": short_id(row["id"]), "name": row["display_name"]}
            for name, found in counts.items():
                subfield[name] = found.get(subfield["id"], (None, 0))[1]
            field = fields.setdefault(
                short_id(row["field"]["id"]),
                {"id": short_id(row["field"]["id"]), "name": row["field"]["display_name"], "now": 0, "then": 0, "free": 0, "subfields": []},
            )
            field["subfields"].append(subfield)
            for name in counts:
                field[name] += subfield[name]
    return {
        "now": [str(day) for day in now],
        "then": [str(day) for day in then],
        "weeks": WEEKS,
        "settling_weeks": SETTLING_DAYS // 7,
        "fields": sorted(fields.values(), key=lambda f: -f["now"]),
    }


def beyond_chance(now, then, times=2):
    """Is the difference bigger than the ordinary scatter of two counts?"""
    return abs(now - then) > times * (now + then) ** 0.5


def topics(fetcher, today, scope, scope_id, show=8):
    """What a field or subfield is working on: its busiest topics, and those growing fastest."""
    spans = windows(today)
    level = {"field": "primary_topic.field.id", "subfield": "primary_topic.subfield.id"}[scope]
    now, then = (
        count_by(fetcher, "primary_topic.id", f"{level}:{scope_id},{JOURNALS},{EXACT_DATE},{between(*span)}")
        for span in spans
    )
    # A topic missing from a full list of 200 had at most as many papers as the last one on it.
    floor = min((count for _, count in then.values()), default=0) if len(then) >= 200 else 0
    rows = [
        {"id": topic_id, "name": name, "now": count, "then": then.get(topic_id, (None, floor))[1]}
        for topic_id, (name, count) in now.items()
    ]
    busiest = sorted(rows, key=lambda r: -r["now"])[:show]
    # Many topics are compared at once, so ask for a clearer gap than for a single one.
    growing = [r for r in rows if r["now"] >= 5 * WEEKS and r["now"] > r["then"] and beyond_chance(r["now"], r["then"], 3)]
    growing = sorted(growing, key=lambda r: -r["now"] / max(r["then"], 1))[:show]
    about = {}
    wanted = {r["id"] for r in busiest + growing}
    if wanted:
        found = openalex(fetcher, "topics", 6 * DAY, filter=f"id:{'|'.join(sorted(wanted))}", per_page=50, select="id,description")
        about = {short_id(t["id"]): t["description"] for t in found["results"]}
    for row in busiest + growing:
        row["about"] = plain_topic(about.get(row["id"]))
    return {"busiest": busiest, "growing": growing}


def topic(fetcher, topic_id):
    found = openalex(fetcher, f"topics/{topic_id}", 30 * DAY, select="id,display_name,description,subfield,field")
    return {
        "id": topic_id,
        "name": found["display_name"],
        "about": plain_topic(found.get("description")),
        "subfield_id": short_id(found["subfield"]["id"]),
        "subfield": found["subfield"]["display_name"],
        "field_id": short_id(found["field"]["id"]),
        "field": found["field"]["display_name"],
    }


def plain_topic(description):
    """Keep the first sentence, without the "This cluster of papers" opening they all share."""
    first = re.split(r"(?<=[.!?])\s+(?=[A-Z])", clean(description))[0]
    first = re.sub(
        r"^This cluster of papers (?:primarily |mainly )?(?:focuses on|explores|covers|investigates|examines|delves into|discusses|addresses|represents|encompasses|provides)\s+",
        "", first,
    )
    return first[:1].upper() + first[1:]


def preprints_per_week(fetcher, today, scope, scope_id):
    """Recent whole weeks. Not compared with last year: a preprint that has since come out
    in a journal is counted there instead, so older weeks always look emptier."""
    end = today - timedelta(days=7)
    end -= timedelta(days=(end.weekday() + 1) % 7)
    start = end - timedelta(days=27)
    level = {"field": "primary_topic.field.id", "subfield": "primary_topic.subfield.id"}[scope]
    filters = (
        f"{level}:{scope_id},type:preprint,primary_location.source.id:{'|'.join(PREPRINT_SERVERS.values())},"
        f"{EXACT_DATE},{between(start, end)}"
    )
    found = openalex(fetcher, "works", 6 * DAY, filter=filters, per_page=1, select="id")
    return {"start": str(start), "end": str(end), "per_week": round(found["meta"]["count"] / 4)}
