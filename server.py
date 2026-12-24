"""Tidbit: a small personal web app. Standard library only.

Run:  python server.py [--open] [--port 5178] [--phone-port 5179] [--db ideas.db]

Two doors into the same data:
  --port        this computer only, no login
  --phone-port  the home network, always asks for the password; closed until
                a password is set from this computer

Hosted (Railway): when TIDBIT_PASSWORD or RAILWAY_ENVIRONMENT_NAME is set there
is one door, on $PORT, that always asks for the password. See README.md.
"""
import argparse
import hashlib
import hmac
import json
import os
import re
import secrets
import signal
import socket
import sqlite3
import sys
import tempfile
import threading
import time
import webbrowser
from contextlib import closing
from datetime import datetime, timezone
from http.cookies import CookieError, SimpleCookie
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

ROOT = Path(__file__).resolve().parent
STATIC = {
    "/": ("index.html", "text/html; charset=utf-8"),
    "/app.js": ("app.js", "text/javascript; charset=utf-8"),
    "/facts.json": ("facts.json", "application/json"),
}
PUBLIC = {
    "/login.js": ("login.js", "text/javascript; charset=utf-8"),
    "/style.css": ("style.css", "text/css; charset=utf-8"),
}
MAX_BODY = 1_000_000
MIN_PASSWORD = 8
MIN_HOSTED_PASSWORD = 12
SESSION_SECONDS = 365 * 24 * 3600
MAX_FAILURES = 5
LOCKOUT_SECONDS = 60

SCHEMA = """
CREATE TABLE IF NOT EXISTS categories (
    id   INTEGER PRIMARY KEY,
    name TEXT NOT NULL UNIQUE COLLATE NOCASE
);
CREATE TABLE IF NOT EXISTS entries (
    id          INTEGER PRIMARY KEY,
    category_id INTEGER NOT NULL REFERENCES categories(id),
    title       TEXT NOT NULL DEFAULT '',
    body        TEXT NOT NULL DEFAULT '',
    source      TEXT NOT NULL DEFAULT '',
    created_at  TEXT NOT NULL,
    updated_at  TEXT NOT NULL,
    deleted_at  TEXT,
    on_home     INTEGER NOT NULL DEFAULT 0
);
CREATE TABLE IF NOT EXISTS settings (
    key   TEXT PRIMARY KEY,
    value TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS sessions (
    token_hash TEXT PRIMARY KEY,
    expires_at REAL NOT NULL
);
"""


class ApiError(Exception):
    def __init__(self, status, message):
        super().__init__(message)
        self.status = status


def now():
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def connect(path):
    db = sqlite3.connect(path, timeout=10)
    db.row_factory = sqlite3.Row
    db.execute("PRAGMA foreign_keys = ON")
    return db


def init_db(path):
    with closing(connect(path)) as db, db:
        is_new = not db.execute(
            "SELECT 1 FROM sqlite_master WHERE name = 'categories'"
        ).fetchone()
        db.executescript(SCHEMA)
        columns = [row["name"] for row in db.execute("PRAGMA table_info(entries)")]
        if "on_home" not in columns:
            db.execute("ALTER TABLE entries ADD COLUMN on_home INTEGER NOT NULL DEFAULT 0")
        if is_new:
            db.executemany(
                "INSERT INTO categories (name) VALUES (?)",
                [("Pick-up lines",), ("Studies",), ("Ideas",)],
            )


def text(data, key):
    value = data.get(key, "")
    if not isinstance(value, str):
        raise ApiError(400, f"{key} must be text.")
    return value.strip()


def clean_source(raw):
    """Pull the link out of pasted share text; keep non-links as written."""
    found = re.search(r"https?://[^\s<>\"']+", raw, re.IGNORECASE)
    if found:
        return found.group(0).rstrip(".,;!，。；！")
    if re.fullmatch(r"(?:[\w-]+\.)+[a-z]{2,}(?:[/?#]\S*)?", raw, re.IGNORECASE):
        return "https://" + raw
    return raw


def entry_fields(db, data):
    fields = {
        "title": text(data, "title"),
        "body": text(data, "body"),
        "source": clean_source(text(data, "source")),
    }
    if not any(fields.values()):
        raise ApiError(400, "Write something or paste a link first.")
    category = data.get("category_id")
    if type(category) is not int or not db.execute(
        "SELECT 1 FROM categories WHERE id = ?", (category,)
    ).fetchone():
        raise ApiError(400, "Pick a category.")
    fields["category_id"] = category
    fields["on_home"] = int(data.get("on_home") is True)
    return fields


def get_entry(db, entry_id):
    row = db.execute("SELECT * FROM entries WHERE id = ?", (entry_id,)).fetchone()
    if not row:
        raise ApiError(404, "That entry no longer exists.")
    return dict(row)


def topics_off(db):
    row = db.execute("SELECT value FROM settings WHERE key = 'topics_off'").fetchone()
    return json.loads(row["value"]) if row else []


def set_topics_off(db, _id, data):
    """Remember which built-in knowledge topics to keep off the home page."""
    off = data.get("off")
    if (
        not isinstance(off, list)
        or len(off) > 200
        or any(not isinstance(topic, str) or len(topic) > 60 for topic in off)
    ):
        raise ApiError(400, "Bad request.")
    db.execute("INSERT OR REPLACE INTO settings VALUES ('topics_off', ?)", (json.dumps(off),))
    return {"ok": True}


def list_all(db, _id, _data):
    return {
        "topics_off": topics_off(db),
        "categories": [dict(r) for r in db.execute("SELECT * FROM categories ORDER BY id")],
        "entries": [
            dict(r)
            for r in db.execute(
                "SELECT * FROM entries WHERE deleted_at IS NULL ORDER BY id DESC"
            )
        ],
    }


def create_entry(db, _id, data):
    fields = entry_fields(db, data)
    stamp = now()
    cur = db.execute(
        "INSERT INTO entries (title, body, source, category_id, on_home, created_at, updated_at)"
        " VALUES (:title, :body, :source, :category_id, :on_home, :stamp, :stamp)",
        {**fields, "stamp": stamp},
    )
    return get_entry(db, cur.lastrowid)


def update_entry(db, entry_id, data):
    get_entry(db, entry_id)
    db.execute(
        "UPDATE entries SET title = :title, body = :body, source = :source,"
        " category_id = :category_id, on_home = :on_home, updated_at = :stamp WHERE id = :id",
        {**entry_fields(db, data), "stamp": now(), "id": entry_id},
    )
    return get_entry(db, entry_id)


def delete_entry(db, entry_id, _data):
    get_entry(db, entry_id)
    db.execute("UPDATE entries SET deleted_at = ? WHERE id = ?", (now(), entry_id))
    return {"ok": True}


def restore_entry(db, entry_id, _data):
    get_entry(db, entry_id)
    db.execute("UPDATE entries SET deleted_at = NULL WHERE id = ?", (entry_id,))
    return get_entry(db, entry_id)


def set_on_home(db, _id, data):
    ids, on_home = data.get("ids"), data.get("on_home")
    if not isinstance(ids, list) or any(type(i) is not int for i in ids) or type(on_home) is not bool:
        raise ApiError(400, "Bad request.")
    db.executemany("UPDATE entries SET on_home = ? WHERE id = ?", [(int(on_home), i) for i in ids])
    return {"ok": True}


def category_name(data):
    name = text(data, "name")
    if not name:
        raise ApiError(400, "Give the category a name.")
    return name


def create_category(db, _id, data):
    name = category_name(data)
    try:
        cur = db.execute("INSERT INTO categories (name) VALUES (?)", (name,))
    except sqlite3.IntegrityError:
        raise ApiError(409, f"You already have a category called {name}.")
    return {"id": cur.lastrowid, "name": name}


def rename_category(db, category_id, data):
    name = category_name(data)
    try:
        cur = db.execute("UPDATE categories SET name = ? WHERE id = ?", (name, category_id))
    except sqlite3.IntegrityError:
        raise ApiError(409, f"You already have a category called {name}.")
    if not cur.rowcount:
        raise ApiError(404, "That category no longer exists.")
    return {"id": category_id, "name": name}


ROUTES = [
    ("GET", r"/api/all", list_all),
    ("POST", r"/api/entries", create_entry),
    ("PUT", r"/api/entries/(\d+)", update_entry),
    ("DELETE", r"/api/entries/(\d+)", delete_entry),
    ("POST", r"/api/entries/(\d+)/restore", restore_entry),
    ("PUT", r"/api/home", set_on_home),
    ("PUT", r"/api/topics", set_topics_off),
    ("POST", r"/api/categories", create_category),
    ("PUT", r"/api/categories/(\d+)", rename_category),
]


def backup_bytes(path):
    """A copy of the database without the password or login sessions."""
    with tempfile.TemporaryDirectory() as folder:
        copy_path = Path(folder) / "tidbit.db"
        with closing(connect(path)) as source, closing(sqlite3.connect(copy_path)) as copy:
            source.backup(copy)
            copy.execute("DELETE FROM settings WHERE key = 'password'")
            copy.execute("DELETE FROM sessions")
            copy.commit()
            copy.execute("VACUUM")
        return copy_path.read_bytes()


def hash_password(password, salt):
    return hashlib.scrypt(password.encode(), salt=salt, n=2**14, r=8, p=1).hex()


def hash_token(token):
    return hashlib.sha256(token.encode()).hexdigest()


def network_address():
    """This computer's address on the home network. No data is sent."""
    with closing(socket.socket(socket.AF_INET, socket.SOCK_DGRAM)) as probe:
        try:
            probe.connect(("192.0.2.1", 80))
            return probe.getsockname()[0]
        except OSError:
            return None


class Door:
    """The password check, plus the home-network listener that uses it."""

    def __init__(self, db_path, host, port):
        self.db_path, self.host, self.port = db_path, host, port
        self.server = None
        self.lock = threading.Lock()
        self.login_lock = threading.Lock()
        self.failures = {}  # visitor address -> (wrong tries, locked until)

    def saved_password(self, db):
        row = db.execute("SELECT value FROM settings WHERE key = 'password'").fetchone()
        return row["value"] if row else None

    def status(self):
        address = network_address()
        return {
            "on": self.server is not None,
            "address": f"http://{address}:{self.port}" if address else None,
        }

    def open(self):
        if self.server:
            return
        server = ThreadingHTTPServer((self.host, self.port), Handler)
        server.db_path, server.door = self.db_path, self
        server.needs_login, server.hosted = True, False
        threading.Thread(target=server.serve_forever, daemon=True).start()
        self.server = server

    def open_if_configured(self):
        with closing(connect(self.db_path)) as db:
            configured = self.saved_password(db)
        if configured:
            try:
                self.open()
            except OSError as err:
                print(f"Phone access could not start on port {self.port}: {err}", flush=True)

    def matches(self, db, password):
        salt, _, expected = (self.saved_password(db) or ":").partition(":")
        return (
            bool(expected)
            and isinstance(password, str)
            and hmac.compare_digest(hash_password(password, bytes.fromhex(salt)), expected)
        )

    def save_password(self, db, password):
        """Signs every device out."""
        salt = secrets.token_bytes(16)
        db.execute(
            "INSERT OR REPLACE INTO settings VALUES ('password', ?)",
            (f"{salt.hex()}:{hash_password(password, salt)}",),
        )
        db.execute("DELETE FROM sessions")

    def use_password(self, password):
        """Adopt the hosted password, keeping devices signed in if it hasn't changed."""
        with closing(connect(self.db_path)) as db, db:
            if not self.matches(db, password):
                self.save_password(db, password)

    def turn_on(self, password):
        if not isinstance(password, str) or len(password) < MIN_PASSWORD:
            raise ApiError(400, f"Use at least {MIN_PASSWORD} characters.")
        with self.lock:
            with closing(connect(self.db_path)) as db, db:
                self.save_password(db, password)
                try:
                    self.open()
                except OSError:
                    raise ApiError(500, f"Port {self.port} is being used by another program.")
        return self.status()

    def turn_off(self):
        with self.lock:
            with closing(connect(self.db_path)) as db, db:
                db.execute("DELETE FROM settings WHERE key = 'password'")
                db.execute("DELETE FROM sessions")
            if self.server:
                self.server.shutdown()
                self.server.server_close()
                self.server = None
        return self.status()

    def log_in(self, password, visitor):
        """Return a new session token, or raise. One attempt at a time."""
        with self.login_lock:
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
                db.execute(
                    "INSERT INTO sessions VALUES (?, ?)",
                    (hash_token(token), time.time() + SESSION_SECONDS),
                )
                return token

    def is_signed_in(self, token):
        with closing(connect(self.db_path)) as db:
            return db.execute(
                "SELECT 1 FROM sessions WHERE token_hash = ? AND expires_at > ?",
                (hash_token(token), time.time()),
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
        if self.server.hosted:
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
            raise ApiError(413, "That entry is too long.")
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
            self.route(self.path.split("?", 1)[0])
        except ApiError as err:
            self.send_json(err.status, {"error": str(err)})

    def session_token(self):
        try:
            cookie = SimpleCookie(self.headers.get("Cookie") or "").get("session")
        except CookieError:
            return ""
        return cookie.value if cookie else ""

    def session_cookie(self, token, max_age):
        secure = "; Secure" if self.server.hosted else ""
        value = f"session={token}; Max-Age={max_age}; Path=/; HttpOnly; SameSite=Strict{secure}"
        return [("Set-Cookie", value)]

    def visitor(self):
        # Railway's proxy passes the real address along; at home, nothing sits in between.
        proxied = self.headers.get("X-Real-IP") if self.server.hosted else None
        return proxied or self.client_address[0]

    def route(self, path):
        get = self.command == "GET"
        if get and path in PUBLIC:
            return self.send_file(*PUBLIC[path])
        if self.server.needs_login:
            if self.command == "POST" and path == "/api/login":
                token = self.server.door.log_in(self.read_json().get("password"), self.visitor())
                return self.send_json(200, {"ok": True}, self.session_cookie(token, SESSION_SECONDS))
            if not self.server.door.is_signed_in(self.session_token()):
                if get and path == "/":
                    return self.send_file("login.html", "text/html; charset=utf-8")
                raise ApiError(401, "Log in first.")
            if self.command == "POST" and path == "/api/logout":
                self.server.door.log_out(self.session_token())
                return self.send_json(200, {"ok": True}, self.session_cookie("", 0))
        else:
            # Only answer to local names, so a remote site can't rebind DNS to us.
            host = (self.headers.get("Host") or "").rsplit(":", 1)[0]
            if host not in ("localhost", "127.0.0.1"):
                raise ApiError(403, "Local access only.")
            if path == "/api/phone":
                return self.send_json(200, self.phone_settings())
        if get and path in STATIC:
            return self.send_file(*STATIC[path])
        if get and path == "/api/backup":
            name = f"tidbit-backup-{datetime.now():%Y-%m-%d}.db"
            return self.send(
                200,
                backup_bytes(self.server.db_path),
                "application/octet-stream",
                [("Content-Disposition", f'attachment; filename="{name}"')],
            )
        for method, pattern, action in ROUTES:
            match = re.fullmatch(pattern, path)
            if match and method == self.command:
                data = {} if get else self.read_json()
                item_id = int(match.group(1)) if match.groups() else None
                with closing(connect(self.server.db_path)) as db, db:
                    result = action(db, item_id, data)
                return self.send_json(200, result)
        raise ApiError(404, "Not found.")

    def phone_settings(self):
        phone = self.server.door
        if self.command == "GET":
            return phone.status()
        data = self.read_json()
        if self.command == "PUT":
            return phone.turn_on(data.get("password"))
        if self.command == "DELETE":
            return phone.turn_off()
        raise ApiError(404, "Not found.")

    do_GET = do_POST = do_PUT = do_DELETE = handle_request

    def log_message(self, *args):
        pass


def run_hosted():
    """One public door that always asks for the password."""
    password = os.environ.get("TIDBIT_PASSWORD", "")
    if len(password) < MIN_HOSTED_PASSWORD:
        sys.exit(f"Set the TIDBIT_PASSWORD variable to at least {MIN_HOSTED_PASSWORD} characters.")
    folder = os.environ.get("RAILWAY_VOLUME_MOUNT_PATH")
    if not folder:
        sys.exit("Attach a volume to this service first. Without one, every deploy would erase your entries.")
    db_path = str(Path(folder) / "ideas.db")
    init_db(db_path)
    port = int(os.environ.get("PORT", 8080))
    server = ThreadingHTTPServer(("0.0.0.0", port), Handler)
    server.db_path = db_path
    server.door = Door(db_path, None, None)
    server.door.use_password(password)
    server.needs_login = server.hosted = True
    signal.signal(signal.SIGTERM, lambda *_: sys.exit(0))
    print(f"Tidbit is listening on port {port}", flush=True)
    server.serve_forever()


def main():
    if "TIDBIT_PASSWORD" in os.environ or "RAILWAY_ENVIRONMENT_NAME" in os.environ:
        return run_hosted()

    parser = argparse.ArgumentParser()
    parser.add_argument("--port", type=int, default=5178)
    parser.add_argument("--phone-port", type=int, default=5179)
    parser.add_argument("--phone-host", default="0.0.0.0", help="address phone access listens on")
    parser.add_argument("--db", default=str(ROOT / "ideas.db"))
    parser.add_argument("--open", action="store_true", help="open the browser")
    args = parser.parse_args()

    init_db(args.db)
    url = f"http://localhost:{args.port}"
    # Windows lets two servers share a port when reuse is on; fail loudly instead.
    ThreadingHTTPServer.allow_reuse_address = False
    try:
        server = ThreadingHTTPServer(("127.0.0.1", args.port), Handler)
    except OSError:
        print(f"Port {args.port} is in use. Tidbit may already be running at {url}")
        if args.open:
            webbrowser.open(url)
        return
    server.db_path = args.db
    server.door = Door(args.db, args.phone_host, args.phone_port)
    server.needs_login = server.hosted = False
    server.door.open_if_configured()
    print(f"Tidbit is running at {url}  (Ctrl+C to stop)", flush=True)
    if args.open:
        webbrowser.open(url)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass


if __name__ == "__main__":
    main()
