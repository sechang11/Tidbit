"""Papers: read new science in one place. Standard library only.

Run:  python server.py [--open] [--port 5180] [--db papers.db]

On your own computer it needs no login and answers only to that computer.
Hosted (Railway), when PAPERS_PASSWORD or RAILWAY_ENVIRONMENT_NAME is set, it always
asks for the password. Either way, /api/picks needs its own token. See README.md.
"""
import argparse
import hashlib
import hmac
import json
import os
import re
import secrets
import signal
import sqlite3
import sys
import threading
import time
import traceback
import webbrowser
from contextlib import closing
from datetime import date, timedelta
from http.cookies import CookieError, SimpleCookie
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qsl, urlsplit

import explain
import picks
import sources
from sources import DAY, HOUR, SourceError

ROOT = Path(__file__).resolve().parent
STATIC = {
    "/": ("index.html", "text/html; charset=utf-8"),
    "/app.js": ("app.js", "text/javascript; charset=utf-8"),
}
PUBLIC = {
    "/login.js": ("login.js", "text/javascript; charset=utf-8"),
    "/style.css": ("style.css", "text/css; charset=utf-8"),
}
MAX_BODY = 100_000
MIN_PASSWORD = 12
SESSION_SECONDS = 365 * DAY
MAX_FAILURES = 5
LOCKOUT_SECONDS = 60
PICKS_A_DAY = 12
MAX_PICKS_A_DAY = 60
POOL_DAYS = 45  # how far back picks may reach
KEEP_DAYS = 90
# What can be picked: recent studies with an abstract. Not news, and not papers without a field.
ELIGIBLE = "kind != 'brief' AND abstract != '' AND field_id IS NOT NULL AND published BETWEEN ? AND ?"
FIELDS = json.loads((ROOT / "fields.json").read_text(encoding="utf-8"))

SCHEMA = """
CREATE TABLE IF NOT EXISTS settings (
    key   TEXT PRIMARY KEY,
    value TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS sessions (
    token_hash TEXT PRIMARY KEY,
    expires_at REAL NOT NULL
);
CREATE TABLE IF NOT EXISTS cache (
    url        TEXT PRIMARY KEY,
    body       BLOB NOT NULL,
    fetched_at REAL NOT NULL
);
CREATE TABLE IF NOT EXISTS papers (
    id             TEXT PRIMARY KEY,
    title          TEXT NOT NULL,
    abstract       TEXT NOT NULL,
    kind           TEXT NOT NULL,
    topic_id       TEXT,
    topic          TEXT,
    subfield_id    TEXT,
    subfield       TEXT,
    field_id       TEXT,
    field          TEXT,
    published      TEXT NOT NULL,
    date_precision TEXT NOT NULL,
    authors        TEXT NOT NULL,
    source         TEXT NOT NULL,
    url            TEXT NOT NULL,
    pdf_url        TEXT,
    journal_url    TEXT,
    access         TEXT NOT NULL,
    digest         TEXT,
    verdict        INTEGER NOT NULL DEFAULT 0,
    rated_at       REAL
);
CREATE TABLE IF NOT EXISTS picks (
    day      TEXT NOT NULL,
    position INTEGER NOT NULL,
    paper_id TEXT NOT NULL UNIQUE REFERENCES papers(id),
    why      TEXT NOT NULL,
    PRIMARY KEY (day, position)
);
"""
COLUMNS = (
    "id", "title", "abstract", "kind", "topic_id", "topic", "subfield_id", "subfield", "field_id",
    "field", "published", "date_precision", "authors", "source", "url", "pdf_url", "journal_url", "access",
)


class ApiError(Exception):
    def __init__(self, status, message):
        super().__init__(message)
        self.status = status


# Database

def connect(path):
    db = sqlite3.connect(path, timeout=10)
    db.row_factory = sqlite3.Row
    db.execute("PRAGMA foreign_keys = ON")
    return db


def init_db(path):
    with closing(connect(path)) as db, db:
        db.executescript(SCHEMA)


def setting(db, key, default=None):
    row = db.execute("SELECT value FROM settings WHERE key = ?", (key,)).fetchone()
    return json.loads(row["value"]) if row else default


def set_setting(db, key, value):
    db.execute("INSERT OR REPLACE INTO settings VALUES (?, ?)", (key, json.dumps(value, ensure_ascii=False)))


def save_papers(db, papers):
    """Add new papers and refresh known ones, leaving ratings and summaries alone."""
    updates = ", ".join(f"{c} = excluded.{c}" for c in COLUMNS if c != "id")
    db.executemany(
        f"INSERT INTO papers ({', '.join(COLUMNS)}) VALUES ({', '.join(':' + c for c in COLUMNS)})"
        f" ON CONFLICT (id) DO UPDATE SET {updates}",
        [{**p, "authors": json.dumps(p["authors"], ensure_ascii=False)} for p in papers if p["url"]],
    )


def from_row(row):
    return {**dict(row), "authors": json.loads(row["authors"])}


def pool_dates(today):
    return str(today - timedelta(days=POOL_DAYS)), str(today)


def summary(paper):
    return paper["digest"] or picks.key_sentences(paper["title"], paper["abstract"])


# What the reader follows

def follows(db):
    """Followed subfields, as {id: name}."""
    return setting(db, "follows", picks.DEFAULT_FOLLOWS)


def places(db):
    """Look up a subfield or field id: (subfield, field id, field)."""
    known = {i: (None, i, f["name"]) for i, f in FIELDS.items()}
    for field in (setting(db, "map") or {"fields": []})["fields"]:
        for subfield in field["subfields"]:
            known[subfield["id"]] = (subfield["name"], field["id"], field["name"])
    return known


# Picks

class Reader:
    """One running reader: its database, its sources, and its daily look for new papers."""

    def __init__(self, db_path, password=None, fetcher=None):
        self.db_path = db_path
        self.fetcher = fetcher or sources.Fetcher(db_path)
        self.picking, self.mapping, self.checking = threading.Lock(), threading.Lock(), threading.Lock()
        init_db(db_path)
        self.door = Door(db_path, password) if password else None

    def waiting(self, db):
        """Whether today's look for new papers is still to come, or going on."""
        check = setting(db, "check")
        return not check or check["day"] < str(date.today())

    def day(self, db):
        """The day whose list to show. Until today's check is done, that is the last one there is:
        a list made now would miss the newest papers, and then stay all day."""
        last = db.execute("SELECT max(day) FROM picks").fetchone()[0]
        return date.fromisoformat(last) if last and self.waiting(db) else date.today()

    def picks(self, count, today=None):
        """The day's picks, topped up to count. A paper on the list keeps its place all day."""
        with self.picking, closing(connect(self.db_path)) as db, db:
            today = today or self.day(db)
            if not db.execute("SELECT 1 FROM picks").fetchone():
                self.start_with_starters(db, today)
            chosen = self.chosen_on(db, today)
            if len(chosen) < count:
                self.top_up(db, today, chosen, count - len(chosen))
                chosen = self.chosen_on(db, today)
            if not chosen:  # nothing new at all: the last good day beats an empty page
                last = db.execute("SELECT max(day) FROM picks").fetchone()[0]
                chosen = self.chosen_on(db, last)
        return chosen[:count]

    def chosen_on(self, db, day):
        rows = db.execute(
            "SELECT papers.*, picks.why FROM picks JOIN papers ON papers.id = picks.paper_id"
            " WHERE day = ? AND verdict >= 0 ORDER BY position", (str(day),),
        )
        return [{**from_row(row), "why": json.loads(row["why"])} for row in rows]

    def add_to_day(self, db, day, chosen):
        """chosen is a list of (paper id, reasons)."""
        start = db.execute("SELECT coalesce(max(position), 0) FROM picks WHERE day = ?", (str(day),)).fetchone()[0]
        db.executemany(
            "INSERT INTO picks (day, position, paper_id, why) VALUES (?, ?, ?, ?)",
            [(str(day), start + n, i, json.dumps(why, ensure_ascii=False)) for n, (i, why) in enumerate(chosen, 1)],
        )

    def start_with_starters(self, db, today):
        """The first list ever opens with eight papers from different fields, to learn from."""
        starters = json.loads((ROOT / "starters.json").read_text(encoding="utf-8"))
        db.executemany(
            f"INSERT OR IGNORE INTO papers ({', '.join(COLUMNS)}) VALUES ({', '.join(':' + c for c in COLUMNS)})",
            [{"abstract": "", **s, "authors": json.dumps(s["authors"], ensure_ascii=False)} for s in starters],
        )
        db.executemany("UPDATE papers SET digest = :digest WHERE id = :id", starters)
        why = ["it is one of eight starters from different fields, to learn what you like"]
        self.add_to_day(db, today, [(s["id"], why) for s in starters])

    def top_up(self, db, today, already, count):
        room = MAX_PICKS_A_DAY - db.execute("SELECT count(*) FROM picks WHERE day = ?", (str(today),)).fetchone()[0]
        pool = [from_row(r) for r in db.execute(
            f"SELECT * FROM papers WHERE verdict = 0 AND {ELIGIBLE}", pool_dates(today),
        )]
        # Leave out what has been shown, going by title: the same paper can arrive twice, once
        # from a preprint server and once from its journal.
        seen = {picks.plain_title(r["title"]) for r in db.execute(
            "SELECT title FROM papers WHERE verdict != 0 OR id IN (SELECT paper_id FROM picks)"
        )}
        fresh = {}
        for paper in pool:
            name = picks.plain_title(paper["title"])
            if name not in seen:
                fresh.setdefault(name, paper)
        pool = list(fresh.values())
        chosen = picks.choose(pool, self.taste(db, pool), min(count, max(room, 0)), today, already)
        self.add_to_day(db, today, [(paper["id"], picks.spell_out(why)) for paper, _, why in chosen])

    def taste(self, db, pool):
        rated = [(from_row(r), r["verdict"]) for r in db.execute("SELECT * FROM papers WHERE verdict != 0")]
        return picks.Taste(pool, follows(db), setting(db, "words", []), rated)

    # Looking for new papers

    def start(self):
        threading.Thread(target=self.keep_checking, daemon=True).start()

    def keep_checking(self):
        while True:
            try:
                if self.is_due():
                    self.check()
            except Exception:  # a surprise today must not stop tomorrow's check
                traceback.print_exc()
            time.sleep(15 * 60)

    def is_due(self, now=None):
        """Once a day, soon after midnight. After problems, every hour."""
        now = now or time.time()
        with closing(connect(self.db_path)) as db:
            last = setting(db, "check")
        if not last or last["problems"] and now - last["at"] > HOUR:
            return True
        return last["day"] < str(date.fromtimestamp(now))

    def check(self, today=None):
        """Fetch the newest papers and prepare the day's picks. Recount the fields when a new week is ready."""
        today = today or date.today()
        problems = set()

        def attempt(job):
            """Do one part of the check. Whatever goes wrong there, the rest still runs."""
            try:
                job()
            except SourceError as err:
                problems.add(str(err))
            except Exception:
                traceback.print_exc()
                problems.add("Part of the last check went wrong. It will be tried again.")

        with self.checking:
            with closing(connect(self.db_path)) as db:
                stored, last_deep = setting(db, "map"), setting(db, "deep_check", 0)
                followed = list(follows(db))
                known = places(db)
                bare = [s["doi"] for s in json.loads((ROOT / "starters.json").read_text(encoding="utf-8"))
                        if db.execute("SELECT 1 FROM papers WHERE id = ? AND abstract = ''", (s["id"],)).fetchone()]
            if not stored or stored["now"][1] != str(sources.windows(today)[0][1]):
                attempt(lambda: self.count_fields(today))
                with closing(connect(self.db_path)) as db:
                    known = places(db)
            deep = time.time() - last_deep > 7 * DAY  # now and then, look further back
            questions = list(sources.candidates(self.fetcher, today, followed, known, pages=5 if deep else 1))
            if bare:
                questions.append(lambda: sources.by_doi(self.fetcher, bare))
            for ask in questions:
                attempt(lambda: self.keep(ask()))
            attempt(lambda: self.prepare(today))

            with closing(connect(self.db_path)) as db, db:
                set_setting(db, "check", {"day": str(today), "at": time.time(), "problems": sorted(problems)})
                if deep and not problems:
                    set_setting(db, "deep_check", time.time())
                old = str(today - timedelta(days=KEEP_DAYS))
                db.execute("DELETE FROM picks WHERE day < ?", (old,))
                db.execute(
                    "DELETE FROM papers WHERE verdict = 0 AND published < ?"
                    " AND id NOT IN (SELECT paper_id FROM picks)", (old,),
                )
                db.execute("DELETE FROM cache WHERE fetched_at < ?", (time.time() - 10 * DAY,))

    def keep(self, found):
        with closing(connect(self.db_path)) as db, db:
            save_papers(db, found)

    def prepare(self, today):
        """Have the day's list ready before anyone asks for it, and retold if Claude may help."""
        for paper in self.picks(PICKS_A_DAY, today):
            if explain.key() and paper["digest"] is None:
                digest = explain.retell(paper["title"], paper["abstract"])
                with closing(connect(self.db_path)) as db, db:  # "" means asked, but no summary
                    db.execute("UPDATE papers SET digest = ? WHERE id = ?", (digest, paper["id"]))

    def look_up(self, subfield_id):
        """Fetch a newly followed subject now rather than tomorrow."""
        try:
            self.keep(sources.followed(self.fetcher, date.today(), subfield_id))
        except SourceError:
            pass  # tomorrow's check will ask again

    def count_fields(self, today):
        with self.mapping:
            counted = sources.build_map(self.fetcher, today)
            with closing(connect(self.db_path)) as db, db:
                set_setting(db, "map", counted)

    def field_map(self):
        for ready in (False, True):
            with closing(connect(self.db_path)) as db:
                stored = setting(db, "map")
            if stored or ready:
                return stored
            self.count_fields(date.today())


# Actions. Each takes the reader, the database and the request's data. Anything that asks a
# source does so before it writes, so a slow site never holds the database.

def text(data, key, longest=2000):
    value = data.get(key, "")
    if not isinstance(value, str) or len(value) > longest:
        raise ApiError(400, f"{key} must be text.")
    return value.strip()


def whole_number(data, key, default, most):
    raw = str(data.get(key, default))
    if not re.fullmatch(r"\d{1,4}", raw) or not 1 <= int(raw) <= most:
        raise ApiError(400, f"{key} must be a whole number from 1 to {most}.")
    return int(raw)


def for_page(paper):
    return {**paper, "summary": summary(paper)}


def show_today(reader, db, data):
    count = whole_number(data, "count", PICKS_A_DAY, MAX_PICKS_A_DAY)
    day = reader.day(db)
    chosen = reader.picks(count, day)
    check = setting(db, "check")
    return {
        "day": str(day),
        "picks": [for_page(p) for p in chosen],
        "more": len(chosen) == count and count < MAX_PICKS_A_DAY,
        "pool": db.execute(f"SELECT count(*) FROM papers WHERE {ELIGIBLE}", pool_dates(date.today())).fetchone()[0],
        "checked_at": check and check["at"],
        "problems": check["problems"] if check else [],
        "waiting": reader.waiting(db),
    }


def rate(reader, db, data):
    verdict = data.get("verdict")
    if verdict not in (-1, 0, 1) or isinstance(verdict, bool):
        raise ApiError(400, "Bad request.")
    changed = db.execute(
        "UPDATE papers SET verdict = ?, rated_at = ? WHERE id = ?", (verdict, time.time(), text(data, "id")),
    )
    if not changed.rowcount:
        raise ApiError(404, "That paper is no longer here.")
    return {"ok": True}


def show_rated(reader, db, data):
    rows = db.execute("SELECT * FROM papers WHERE verdict != 0 ORDER BY rated_at DESC").fetchall()
    return {
        "liked": [for_page(from_row(r)) for r in rows if r["verdict"] > 0],
        "disliked": [for_page(from_row(r)) for r in rows if r["verdict"] < 0],
    }


def show_map(reader, db, data):
    counted = reader.field_map()
    for field in counted["fields"]:
        field["about"] = FIELDS.get(field["id"], {}).get("about", "")
        for row in (field, *field["subfields"]):
            row["clear"] = sources.beyond_chance(row["now"], row["then"])
    return {**counted, "follows": list(follows(db))}


def scope_of(data):
    """Which field, subfield or topic a page is about."""
    for scope, pattern in (("field", r"\d{2}"), ("subfield", r"\d{4}"), ("topic", r"T\d{1,8}")):
        if scope in data:
            if not re.fullmatch(pattern, str(data[scope])):
                raise ApiError(400, "Bad request.")
            return scope, data[scope]
    raise ApiError(400, "Bad request.")


def show_topics(reader, db, data):
    """What a field is studying, and how much of it is still in preprints."""
    scope, scope_id = scope_of(data)
    today = date.today()
    if scope == "topic":
        return sources.topic(reader.fetcher, scope_id)
    return {
        **sources.topics(reader.fetcher, today, scope, scope_id),
        "preprints": sources.preprints_per_week(reader.fetcher, today, scope, scope_id),
    }


def show_newest(reader, db, data):
    scope, scope_id = scope_of(data)
    page = whole_number(data, "page", 1, 40)
    found, total = sources.newest(
        reader.fetcher, date.today(), scope, scope_id,
        preprints=data.get("preprints") == "1", free=data.get("free") == "1", page=page,
    )
    save_papers(db, found)  # so they can be rated
    kept = {r["id"]: from_row(r) for r in db.execute(
        f"SELECT * FROM papers WHERE id IN ({', '.join('?' * len(found))})", [p["id"] for p in found],
    )}
    return {"papers": [for_page(kept[p["id"]]) for p in found if p["id"] in kept], "more": total > 25 * page}


def show_settings(reader, db, data):
    check = setting(db, "check")
    return {
        "follows": follows(db),
        "words": setting(db, "words", []),
        "tidbit": setting(db, "tidbit", "" if reader.door else "http://localhost:5178"),
        "has_token": setting(db, "token") is not None,
        "has_openalex_key": bool(os.environ.get("OPENALEX_API_KEY", "").strip()),
        "retold_by": explain.model() if explain.key() else None,
        "hosted": reader.door is not None,
        "checked_at": check and check["at"],
        "problems": check["problems"] if check else [],
        "checking": reader.checking.locked(),
    }


def follow(reader, db, data):
    subfield_id, wanted = text(data, "id"), data.get("on") is True
    name = places(db).get(subfield_id, (None,))[0]
    now = dict(follows(db))
    if wanted:
        if not name:
            raise ApiError(404, "That subject no longer exists.")
        if len(now) >= 30 and subfield_id not in now:
            raise ApiError(400, "Thirty subjects is the most you can follow. Unfollow one first.")
        now[subfield_id] = name
    else:
        now.pop(subfield_id, None)
    set_setting(db, "follows", now)
    if wanted:
        threading.Thread(target=reader.look_up, args=(subfield_id,), daemon=True).start()
    return {"follows": now}


def set_words(reader, db, data):
    wanted = list(dict.fromkeys(w.strip() for w in re.split(r"[,\n]", text(data, "words")) if w.strip()))
    if len(wanted) > 50 or any(len(w) > 40 for w in wanted):
        raise ApiError(400, "Use at most 50 words or short phrases, separated by commas.")
    set_setting(db, "words", wanted)
    return {"words": wanted}


def set_tidbit(reader, db, data):
    address = text(data, "address", 200)
    if address and "://" not in address:
        address = "https://" + address
    if address:
        try:
            parts = urlsplit(address)
            good = parts.scheme in ("http", "https") and parts.hostname and not parts.username
            port = f":{parts.port}" if parts.port else ""
        except ValueError:
            good = False
        if not good or not re.fullmatch(r"[A-Za-z0-9.-]+", parts.hostname):
            raise ApiError(400, "That doesn't look like a web address.")
        address = f"{parts.scheme}://{parts.hostname}{port}"
    set_setting(db, "tidbit", address)
    return {"tidbit": address}


def make_token(reader, db, data):
    """A new token replaces the old one. Only its fingerprint is kept."""
    token = secrets.token_urlsafe(32)
    set_setting(db, "token", hash_token(token))
    return {"token": token}


def drop_token(reader, db, data):
    db.execute("DELETE FROM settings WHERE key = 'token'")
    return {"ok": True}


ROUTES = {
    ("GET", "/api/today"): show_today,
    ("GET", "/api/map"): show_map,
    ("GET", "/api/topics"): show_topics,
    ("GET", "/api/newest"): show_newest,
    ("GET", "/api/rated"): show_rated,
    ("POST", "/api/rate"): rate,
    ("GET", "/api/settings"): show_settings,
    ("PUT", "/api/follow"): follow,
    ("PUT", "/api/words"): set_words,
    ("PUT", "/api/tidbit"): set_tidbit,
    ("POST", "/api/token"): make_token,
    ("DELETE", "/api/token"): drop_token,
}


def for_tidbit(paper):
    """The shape Tidbit's server expects. Changing it breaks that page."""
    return {
        "id": paper["id"],
        "title": paper["title"],
        "summary": summary(paper),
        "field": paper["field"],
        "published": paper["published"],
        "authors": paper["authors"],
        "url": paper["url"],
        "pdf_url": paper["pdf_url"],
        "source": paper["source"],
        "free": paper["access"] != "closed",
        "peer_reviewed": paper["kind"] == "article",
    }


# Logging in

def hash_password(password, salt):
    return hashlib.scrypt(password.encode(), salt=salt, n=2**14, r=8, p=1).hex()


def hash_token(token):
    return hashlib.sha256(token.encode()).hexdigest()


class Door:
    """The password check for the hosted reader."""

    def __init__(self, db_path, password):
        """Keeps devices signed in unless the password has changed."""
        self.db_path = db_path
        self.lock = threading.Lock()
        self.failures = {}  # visitor address -> (wrong tries, locked until)
        with closing(connect(db_path)) as db, db:
            if not self.matches(db, password):
                salt = secrets.token_bytes(16)
                set_setting(db, "password", f"{salt.hex()}:{hash_password(password, salt)}")
                db.execute("DELETE FROM sessions")

    def matches(self, db, password):
        salt, _, expected = setting(db, "password", ":").partition(":")
        return (
            bool(expected)
            and isinstance(password, str)
            and hmac.compare_digest(hash_password(password, bytes.fromhex(salt)), expected)
        )

    def log_in(self, password, visitor):
        """Return a new session token, or raise. One attempt at a time."""
        with self.lock:
            tries, locked_until = self.failures.get(visitor, (0, 0.0))
            if time.monotonic() < locked_until:
                raise ApiError(429, "Too many wrong tries. Wait a minute, then try again.")
            with closing(connect(self.db_path)) as db, db:
                if not self.matches(db, password):
                    if len(self.failures) > 10_000:
                        self.failures.clear()
                    if tries + 1 >= MAX_FAILURES:
                        self.failures[visitor] = (0, time.monotonic() + LOCKOUT_SECONDS)
                    else:
                        self.failures[visitor] = (tries + 1, 0.0)
                    raise ApiError(403, "That password isn't right.")
                self.failures.pop(visitor, None)
                token = secrets.token_urlsafe(32)
                db.execute("DELETE FROM sessions WHERE expires_at < ?", (time.time(),))
                db.execute("INSERT INTO sessions VALUES (?, ?)", (hash_token(token), time.time() + SESSION_SECONDS))
                return token

    def is_signed_in(self, token):
        with closing(connect(self.db_path)) as db:
            return db.execute(
                "SELECT 1 FROM sessions WHERE token_hash = ? AND expires_at > ?", (hash_token(token), time.time()),
            ).fetchone() is not None

    def log_out(self, token):
        with closing(connect(self.db_path)) as db, db:
            db.execute("DELETE FROM sessions WHERE token_hash = ?", (hash_token(token),))


class Handler(BaseHTTPRequestHandler):
    timeout = 30
    protocol_version = "HTTP/1.1"

    def send(self, status, content, content_type, headers=()):
        self.send_response(status)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(content)))
        self.send_header("Connection", "close")
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("X-Frame-Options", "DENY")
        self.send_header("Referrer-Policy", "no-referrer")
        # Papers' text comes from other sites, so let nothing but our own files run.
        self.send_header(
            "Content-Security-Policy",
            "default-src 'none'; script-src 'self'; style-src 'self'; connect-src 'self';"
            " img-src 'self' data:; base-uri 'none'; form-action 'self'; frame-ancestors 'none'",
        )
        if self.server.reader.door:
            self.send_header("Strict-Transport-Security", "max-age=31536000")
        for name, value in headers:
            self.send_header(name, value)
        self.end_headers()
        self.wfile.write(content)

    def send_json(self, status, value, headers=()):
        self.send(status, json.dumps(value).encode(), "application/json", headers)

    def send_file(self, name, content_type):
        self.send(200, (ROOT / "static" / name).read_bytes(), content_type)

    def read_body(self):
        try:
            length = int(self.headers.get("Content-Length", 0))
        except ValueError:
            raise ApiError(400, "Bad request.")
        if not 0 <= length <= MAX_BODY:
            raise ApiError(413, "That is too long.")
        return self.rfile.read(length)

    def read_json(self):
        # Requiring JSON stops other websites from posting here with a plain form.
        if self.headers.get_content_type() != "application/json":
            raise ApiError(415, "Expected JSON.")
        try:
            data = json.loads(self.body or b"{}")
        except ValueError:
            raise ApiError(400, "Bad request.")
        if not isinstance(data, dict):
            raise ApiError(400, "Bad request.")
        return data

    def handle_request(self):
        try:
            # Read it even if the request is refused, so the reply gets through.
            self.body = self.read_body()
            path, _, query = self.path.partition("?")
            self.route(path, dict(parse_qsl(query)))
        except ApiError as err:
            headers = [("WWW-Authenticate", "Bearer")] if err.status == 401 else []
            self.send_json(err.status, {"error": str(err)}, headers)
        except SourceError as err:
            self.send_json(503, {"error": str(err)})
        except ConnectionError:
            pass  # the visitor left before the answer was ready
        except Exception:
            traceback.print_exc()
            self.send_json(500, {"error": "Something went wrong here. Try again."})

    def session_token(self):
        try:
            cookie = SimpleCookie(self.headers.get("Cookie") or "").get("papers_session")
        except CookieError:
            return ""
        return cookie.value if cookie else ""

    def session_cookie(self, token, max_age):
        value = f"papers_session={token}; Max-Age={max_age}; Path=/; HttpOnly; SameSite=Strict; Secure"
        return [("Set-Cookie", value)]

    def route(self, path, query):
        reader, get = self.server.reader, self.command == "GET"
        if not reader.door:
            # Only answer to local names, so a remote site can't rebind DNS to us.
            host = (self.headers.get("Host") or "").rsplit(":", 1)[0]
            if host not in ("localhost", "127.0.0.1"):
                raise ApiError(403, "Local access only.")
        if get and path == "/api/picks":
            return self.send_picks(query)
        if get and path in PUBLIC:
            return self.send_file(*PUBLIC[path])
        if reader.door:
            if self.command == "POST" and path == "/api/login":
                # Railway's proxy passes the visitor's real address along.
                visitor = self.headers.get("X-Real-IP") or self.client_address[0]
                token = reader.door.log_in(self.read_json().get("password"), visitor)
                return self.send_json(200, {"ok": True}, self.session_cookie(token, SESSION_SECONDS))
            if not reader.door.is_signed_in(self.session_token()):
                if get and path == "/":
                    return self.send_file("login.html", "text/html; charset=utf-8")
                raise ApiError(401, "Log in first.")
            if self.command == "POST" and path == "/api/logout":
                self.read_json()
                reader.door.log_out(self.session_token())
                return self.send_json(200, {"ok": True}, self.session_cookie("", 0))
        if get and path in STATIC:
            return self.send_file(*STATIC[path])
        action = ROUTES.get((self.command, path))
        if not action:
            raise ApiError(404, "Not found.")
        data = query if get else self.read_json()
        with closing(connect(reader.db_path)) as db, db:
            result = action(reader, db, data)
        self.send_json(200, result)

    def send_picks(self, query):
        """For Tidbit's server. The token opens this one page and nothing else."""
        reader = self.server.reader
        kind, _, token = (self.headers.get("Authorization") or "").partition(" ")
        with closing(connect(reader.db_path)) as db:
            expected = setting(db, "token")
        given = hash_token(token.strip()) if kind.lower() == "bearer" else ""
        if not expected or not hmac.compare_digest(given, expected):
            raise ApiError(401, "Send this reader's API token as: Authorization: Bearer <token>")
        limit = whole_number(query, "limit", 3, 20)
        self.send_json(200, [for_tidbit(p) for p in reader.picks(max(limit, PICKS_A_DAY))[:limit]])

    do_GET = do_POST = do_PUT = do_DELETE = handle_request

    def log_message(self, *args):
        pass


def make_server(reader, host, port):
    server = ThreadingHTTPServer((host, port), Handler)
    server.reader = reader
    return server


def run_hosted():
    """Open to the internet, so always behind the password."""
    password = os.environ.get("PAPERS_PASSWORD", "")
    if len(password) < MIN_PASSWORD:
        sys.exit(f"Set the PAPERS_PASSWORD variable to at least {MIN_PASSWORD} characters.")
    folder = os.environ.get("RAILWAY_VOLUME_MOUNT_PATH")
    if not folder:
        sys.exit("Attach a volume to this service first. Without one, every deploy would forget your ratings.")
    port = int(os.environ.get("PORT", 8080))
    reader = Reader(str(Path(folder) / "papers.db"), password)
    server = make_server(reader, "0.0.0.0", port)
    signal.signal(signal.SIGTERM, lambda *_: sys.exit(0))
    reader.start()
    print(f"Papers is listening on port {port}", flush=True)
    server.serve_forever()


def main():
    if "PAPERS_PASSWORD" in os.environ or "RAILWAY_ENVIRONMENT_NAME" in os.environ:
        return run_hosted()

    parser = argparse.ArgumentParser()
    parser.add_argument("--port", type=int, default=5180)
    parser.add_argument("--db", default=str(ROOT / "papers.db"))
    parser.add_argument("--open", action="store_true", help="open the browser")
    args = parser.parse_args()

    url = f"http://localhost:{args.port}"
    # Windows lets two servers share a port when reuse is on; fail loudly instead.
    ThreadingHTTPServer.allow_reuse_address = False
    reader = Reader(args.db)
    try:
        server = make_server(reader, "127.0.0.1", args.port)
    except OSError:
        print(f"Port {args.port} is in use. Papers may already be running at {url}")
        if args.open:
            webbrowser.open(url)
        return
    reader.start()
    print(f"Papers is running at {url}  (Ctrl+C to stop)", flush=True)
    if args.open:
        webbrowser.open(url)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass


if __name__ == "__main__":
    main()
