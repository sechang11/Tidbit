"""Tests for the reader. They use made-up papers and never touch the internet.

Run:  python -m unittest test_papers      (from inside papers/)
"""
import http.client
import io
import json
import sqlite3
import tempfile
import threading
import unittest
from contextlib import closing
from datetime import date, datetime, timedelta
from pathlib import Path
from unittest import mock
from urllib.error import HTTPError, URLError
from urllib.parse import parse_qs, urlsplit

import explain
import picks
import server
import sources

TODAY = date(2026, 12, 27)
LONG = "We asked people about friendship and trust, and what they said was plain enough for anyone. " * 8
API_KEYS = ["id", "title", "summary", "field", "published", "authors", "url", "pdf_url", "source", "free", "peer_reviewed"]


def today_is(day):
    return mock.patch.object(server, "date", wraps=date, **{"today.return_value": day})


def index(text):
    """An abstract the way OpenAlex sends it."""
    found = {}
    for spot, word in enumerate(text.split()):
        found.setdefault(word, []).append(spot)
    return found


def work(number=1, title="Do friends trust each other", abstract=LONG, subfield="3207", journal="Cognition", **changes):
    field = subfield[:2]
    made = {
        "id": f"https://openalex.org/W{number}",
        "doi": f"https://doi.org/10.1000/{number}",
        "title": title,
        "publication_date": "2026-12-20",
        "publication_date_precision": "day",
        "type": "article",
        "primary_topic": {
            "id": f"https://openalex.org/T{subfield}", "display_name": f"Topic {subfield}",
            "subfield": {"id": f"https://openalex.org/subfields/{subfield}", "display_name": f"Subfield {subfield}"},
            "field": {"id": f"https://openalex.org/fields/{field}", "display_name": server.FIELDS[field]["name"]},
        },
        "primary_location": {
            "landing_page_url": f"https://doi.org/10.1000/{number}", "pdf_url": None, "is_oa": False,
            "source": {"display_name": journal, "type": "journal", "issn": ["1111-1111"]},
        },
        "best_oa_location": None,
        "open_access": {"oa_status": "closed"},
        "authorships": [{"author": {"display_name": "Ada Lee"}}, {"author": {"display_name": "Bo Ray"}}],
        "abstract_inverted_index": index(abstract),
        "referenced_works_count": 40,
    }
    for key, value in changes.items():
        if isinstance(value, dict) and isinstance(made.get(key), dict):
            made[key] = {**made[key], **value}
        else:
            made[key] = value
    return made


ARXIV_FEED = """<?xml version="1.0" encoding="UTF-8"?>
<feed xmlns="http://www.w3.org/2005/Atom" xmlns:arxiv="http://arxiv.org/schemas/atom">
  <entry>
    <id>http://arxiv.org/abs/2612.00001v2</id>
    <title>Why the $\\textit{Moon}$ looks
      larger at night</title>
    <summary>People see a big moon. %s</summary>
    <published>2026-12-23T10:00:00Z</published>
    <author><name>Cy Dee</name></author>
    <arxiv:primary_category term="physics.pop-ph"/>
  </entry>
  <entry>
    <id>http://arxiv.org/abs/2612.00002v1</id>
    <title>Already in a journal</title>
    <summary>Text</summary>
    <published>2026-12-23T10:00:00Z</published>
    <author><name>Cy Dee</name></author>
    <arxiv:doi>10.1000/9</arxiv:doi>
    <arxiv:primary_category term="cs.AI"/>
  </entry>
</feed>""" % LONG


class FakeSites:
    """Stands in for OpenAlex and arXiv, and remembers what was asked."""

    def __init__(self):
        self.asked = []
        self.broken = None  # an exception to raise instead of answering
        subjects = ["3207", "3205", "2805", "3314", "1105", "3103", "1911", "1210", "1202", "2705", "1702", "2305"]
        self.works = [
            work(n, f"{subject} story {n} about dogs", subfield=subject, journal=f"Journal {n % 7}")
            for n, subject in enumerate(subjects * 5, 100)
        ]

    def __call__(self, url, headers):
        self.asked.append((url, headers))
        if self.broken:
            raise self.broken
        parts = urlsplit(url)
        params = {k: v[0] for k, v in parse_qs(parts.query).items()}
        if parts.hostname == "export.arxiv.org":
            return ARXIV_FEED
        return json.dumps(self.answer(parts.path, params))

    def answer(self, path, params):
        filters = params.get("filter", "")
        if path == "/subfields":
            rows = [{"id": f"x/{i}", "display_name": f"Subfield {i}", "field": {"id": f"x/{i[:2]}", "display_name": server.FIELDS[i[:2]]["name"]}}
                    for i in ("3207", "3205", "2705", "1702")]
            return {"results": rows if params["page"] == "1" else []}
        if path == "/topics":
            return {"results": [{"id": f"x/{i}", "description": "This cluster of papers explores the way friends talk. More."}
                                for i in filters.removeprefix("id:").split("|")]}
        if path.startswith("/topics/"):
            place = {"id": "x/3207", "display_name": "Social Psychology"}
            return {"id": "x/T1", "display_name": "Friends", "description": "Friends.", "subfield": place, "field": {"id": "x/32", "display_name": "Psychology"}}
        if params.get("group_by") == "primary_topic.subfield.id":
            if "domain.id:2" not in filters:
                return {"group_by": []}
            count = 960 if "2025-" in filters else 600 if "is_oa:true" in filters else 1200
            return {"group_by": [{"key": "x/3207", "key_display_name": "Social Psychology", "count": count}]}
        if params.get("group_by") == "primary_topic.id":
            now = [("T1", 200), ("T2", 100), ("T3", 60), ("T4", 9)]
            then = [("T1", 195), ("T2", 40), ("T3", 55), ("T4", 1)]
            return {"group_by": [{"key": f"x/{i}", "key_display_name": f"Name {i}", "count": n} for i, n in (then if "2025-" in filters else now)]}
        if filters.startswith("doi:"):
            return {"results": [], "meta": {"count": 0}}
        found = self.works if params.get("page", "1") == "1" else []
        return {"results": found, "meta": {"count": 26}}


class Folder(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.db_path = str(Path(folder.name) / "test.db")
        self.sites = FakeSites()

    def make_reader(self, password=None):
        server.init_db(self.db_path)
        fetcher = sources.Fetcher(self.db_path, self.sites, clock=lambda: 0.0, sleep=lambda s: None)
        return server.Reader(self.db_path, password, fetcher)

    def rows(self, sql, *values):
        with closing(sqlite3.connect(self.db_path)) as db:
            return db.execute(sql, values).fetchall()


class ReadingPapers(unittest.TestCase):
    def read(self, **changes):
        return sources.paper_from_openalex(work(**changes))

    def test_paywalled(self):
        paper = self.read()
        self.assertEqual((paper["access"], paper["kind"], paper["pdf_url"]), ("closed", "article", None))
        self.assertEqual(paper["url"], "https://doi.org/10.1000/1")
        self.assertEqual(paper["abstract"], LONG.strip())

    def test_free_at_the_journal(self):
        paper = self.read(primary_location={"is_oa": True, "pdf_url": "https://j.org/1.pdf"}, open_access={"oa_status": "gold"})
        self.assertEqual((paper["access"], paper["pdf_url"], paper["journal_url"]), ("open", "https://j.org/1.pdf", None))
        paper = self.read(primary_location={"is_oa": True}, open_access={"oa_status": "bronze"})
        self.assertEqual(paper["access"], "listed")

    def test_free_copy_elsewhere_is_where_the_title_leads(self):
        for version, access in (("submittedVersion", "early copy"), ("acceptedVersion", "copy"), ("publishedVersion", "copy")):
            paper = self.read(best_oa_location={"landing_page_url": "https://osf.io/x", "pdf_url": None, "version": version})
            self.assertEqual((paper["access"], paper["url"]), (access, "https://osf.io/x"))
            self.assertEqual(paper["journal_url"], "https://doi.org/10.1000/1")

    def test_preprints(self):
        paper = self.read(type="preprint", doi="https://doi.org/10.48550/arXiv.2612.00001", title="A $\\alpha$ paper",
                          primary_location={"is_oa": True, "source": {"display_name": "arXiv (Cornell)", "type": "repository"}})
        self.assertEqual((paper["id"], paper["kind"], paper["title"]), ("arxiv:2612.00001", "preprint", "A α paper"))

    def test_news_is_not_research(self):
        nature = {"source": {"display_name": "Nature", "type": "journal", "issn": ["0028-0836"]}}
        self.assertEqual(self.read(abstract="Short words about a finding.")["kind"], "brief")
        self.assertEqual(self.read(doi="https://doi.org/10.1038/d41586-026-1")["kind"], "brief")
        self.assertEqual(self.read(abstract="Word " * 100, primary_location=nature, referenced_works_count=2)["kind"], "brief")
        self.assertEqual(self.read(abstract="Word " * 100, primary_location=nature, referenced_works_count=50)["kind"], "article")
        # A real BMJ study whose references had not been filed yet.
        self.assertEqual(self.read(abstract="Word " * 300, primary_location=nature, referenced_works_count=0)["kind"], "article")
        # Psychology journals often file no references at all.
        self.assertEqual(self.read(referenced_works_count=0)["kind"], "article")

    def test_only_web_links_survive(self):
        paper = self.read(best_oa_location={"landing_page_url": "javascript:alert(1)", "pdf_url": "javascript:alert(2)"})
        self.assertEqual((paper["access"], paper["pdf_url"]), ("closed", None))
        self.assertTrue(paper["url"].startswith("https://"))

    def test_missing_pieces(self):
        paper = self.read(title=None, primary_topic=None, primary_location=None, doi=None, authorships=[], abstract_inverted_index=None)
        self.assertEqual((paper["title"], paper["field"], paper["authors"], paper["abstract"]), ("Untitled", None, [], ""))
        self.assertEqual(paper["url"], "https://openalex.org/W1")

    def test_tidying_text(self):
        self.assertEqual(sources.clean("CO<sub>2</sub> &amp; <i>E. coli</i>, p <0.05 and n> 3"), "CO2 & E. coli, p <0.05 and n> 3")
        self.assertEqual(sources.untex(r"$\sim 100$ \textbf{big} \$5 stars -- ``so''"), "∼100 big $5 stars – “so”")
        self.assertEqual(sources.calm("THE RAIN RITUAL OF THE HILLS"), "The Rain Ritual of the Hills")
        self.assertEqual(sources.calm("DNA in mice and men"), "DNA in mice and men")
        self.assertEqual(self.read(title="Who likes me?")["title"], "Who likes me?")
        self.assertEqual(self.read(title="Who likes whom.")["title"], "Who likes whom")
        nature = self.read(doi="https://doi.org/10.1038/s1", abstract="It shapes long-term health1,2. " + LONG)
        self.assertTrue(nature["abstract"].startswith("It shapes long-term health. "))

    def test_arxiv(self):
        found = sources.papers_from_arxiv(ARXIV_FEED, {"31": (None, "31", "Physics and Astronomy")})
        self.assertEqual(len(found), 1, "one that is already in a journal is left to OpenAlex")
        paper = found[0]
        self.assertEqual((paper["id"], paper["title"]), ("arxiv:2612.00001", "Why the Moon looks larger at night"))
        self.assertEqual((paper["field"], paper["published"], paper["access"]), ("Physics and Astronomy", "2026-12-23", "open"))
        self.assertEqual(paper["url"], "https://arxiv.org/abs/2612.00001")
        with self.assertRaises(sources.SourceError):
            sources.papers_from_arxiv("<html>busy", {})


class Fetching(Folder):
    def setUp(self):
        super().setUp()
        server.init_db(self.db_path)
        self.now = 0.0
        self.slept = []

        def sleep(seconds):
            self.slept.append(seconds)
            self.now += seconds
        self.fetcher = sources.Fetcher(self.db_path, self.sites, clock=lambda: self.now, sleep=sleep)

    def test_keeps_answers(self):
        for _ in range(3):
            self.fetcher.get("https://export.arxiv.org/api/query?a=1", 3600)
        self.assertEqual(len(self.sites.asked), 1)

    def test_arxiv_gets_three_seconds_between_requests(self):
        for n in range(3):
            self.fetcher.get(f"https://export.arxiv.org/api/query?a={n}", 3600)
        self.assertEqual(len(self.slept), 2)
        self.assertTrue(all(s >= 3 for s in self.slept))

    def test_an_old_answer_beats_none(self):
        url = "https://export.arxiv.org/api/query?a=1"
        self.fetcher.get(url, 3600)
        self.sites.broken = URLError("down")
        self.assertEqual(self.fetcher.get(url, 0), ARXIV_FEED)
        with self.assertRaisesRegex(sources.SourceError, "Can't reach arXiv"):
            self.fetcher.get(url + "2", 0)

    def test_retries_once_then_leaves_the_site_alone(self):
        self.sites.broken = HTTPError("u", 500, "oops", {}, io.BytesIO(b""))
        for n in range(4):
            with self.assertRaisesRegex(sources.SourceError, "500"):
                self.fetcher.get(f"https://api.openalex.org/works?{n}", 0)
        self.assertEqual(len(self.sites.asked), 2)
        self.sites.broken, self.now = None, self.now + 61
        self.fetcher.get("https://api.openalex.org/works?9", 0)

    def test_stops_when_the_daily_allowance_is_gone(self):
        self.sites.broken = HTTPError("u", 429, "no", {"Retry-After": "7200"}, io.BytesIO(b'{"reason": "daily_budget"}'))
        for minutes in (0, 1, 119):
            self.now = minutes * 60.0
            with self.assertRaisesRegex(sources.SourceError, "allowance"):
                self.fetcher.get(f"https://api.openalex.org/works?{minutes}", 0)
        self.assertEqual(len(self.sites.asked), 1)

    def test_the_key_goes_only_to_openalex_and_never_into_an_address(self):
        with mock.patch.dict("os.environ", {"OPENALEX_API_KEY": "made-up"}):
            self.fetcher.get("https://api.openalex.org/works?1", 0)
            self.fetcher.get("https://export.arxiv.org/api/query?1", 0)
        (one, first), (two, second) = self.sites.asked
        self.assertEqual(first["Authorization"], "Bearer made-up")
        self.assertNotIn("Authorization", second)
        self.assertNotIn("made-up", one + two)


class Counting(Folder):
    def test_the_two_spans_match(self):
        self.assertEqual(
            sources.windows(TODAY),
            ((date(2026, 9, 21), date(2026, 11, 15)), (date(2025, 9, 21), date(2025, 11, 15))),
        )
        for n in range(0, 1500, 7):
            today = date(2025, 1, 1) + timedelta(days=n)
            (start, end), (start_then, end_then) = sources.windows(today)
            self.assertEqual(((end - start).days, end.weekday()), (55, 6))
            self.assertTrue(42 <= (today - end).days <= 48)
            self.assertLessEqual(abs((end_then - start_then).days - 55), 1)
            firsts = [sum((a + timedelta(days=i)).day == 1 for i in range((b - a).days + 1)) for a, b in ((start, end), (start_then, end_then))]
            self.assertEqual(firsts[0], firsts[1])
        self.assertEqual(sources.year_before(date(2028, 2, 29)), date(2027, 2, 28))

    def test_map(self):
        counted = sources.build_map(self.make_reader().fetcher, TODAY)
        psychology = next(f for f in counted["fields"] if f["id"] == "32")
        self.assertEqual((psychology["now"], psychology["then"], psychology["free"]), (1200, 960, 600))
        self.assertEqual({s["id"]: s["now"] for s in psychology["subfields"]}, {"3207": 1200, "3205": 0})
        for url, _ in self.sites.asked:
            if "/works" in url:
                self.assertIn("is_core:true", url)
                self.assertIn("publication_date_precision:day", url)

    def test_topics(self):
        found = sources.topics(self.make_reader().fetcher, TODAY, "field", "32")
        self.assertEqual([t["id"] for t in found["busiest"]], ["T1", "T2", "T3", "T4"])
        self.assertEqual([t["id"] for t in found["growing"]], ["T2"], "small or chance changes are not growth")
        self.assertEqual(found["busiest"][0]["about"], "The way friends talk.")

    def test_chance(self):
        self.assertFalse(sources.beyond_chance(105, 100))
        self.assertTrue(sources.beyond_chance(10500, 10000))


class Choosing(unittest.TestCase):
    def paper(self, number=1, **changes):
        return sources.paper_from_openalex(work(number, **changes))

    def points(self, paper, **tastes):
        return picks.judge(paper, picks.Taste([paper], **tastes), TODAY)

    def test_every_point_has_a_reason(self):
        paper = self.paper(title="Why dogs love music")
        total, why = self.points(paper, follows=["3207"], wanted_words=["music"])
        self.assertAlmostEqual(total, sum(points for points, _ in why))
        reasons = " ".join(picks.spell_out(why, 9))
        for expected in ("you follow Subfield 3207", "mentions “music”", "everyday things: dog, love, music", "title uses short words", "few abbreviations", "came out 7 days ago"):
            self.assertIn(expected, reasons)

    def test_ratings_teach(self):
        pool = [self.paper(n, title=t, abstract=a, subfield=s) for n, t, a, s in (
            (1, "Whales sing", "Whales sing long songs under water and other whales answer. " * 8, "1105"),
            (2, "Bank rules", "Banks follow rules about capital and lending to firms. " * 8, "2003"),
            (3, "Tall bridges", "Bridges carry trucks and trains over rivers. " * 8, "2205"),
        )]
        whale = self.paper(9, title="Humpback song", abstract="Whales sing and the song spreads under water. " * 9, subfield="1105")
        bank = self.paper(8, title="Lending", abstract="Banks lend to firms under capital rules. " * 9, subfield="2003")

        def best(rated):
            return picks.choose(pool, picks.Taste(pool, rated=rated), 3, TODAY)
        liked = best([(whale, 1), (bank, -1)])
        self.assertEqual(liked[0][0]["title"], "Whales sing")
        self.assertEqual(liked[-1][0]["title"], "Bank rules")
        self.assertIn("“whale”", " ".join(picks.spell_out(liked[0][2], 9)))
        self.assertEqual(best([(whale, -1), (bank, 1)])[-1][0]["title"], "Whales sing")

    def test_liking_a_subject_counts_even_when_no_words_match(self):
        rated = self.paper(9, title="Quartz", abstract="Quartz " * 90, subfield="1105")
        same, other = (self.paper(n, title="Yarn", abstract="Yarn " * 90, subfield=s) for n, s in ((1, "1105"), (2, "2205")))

        def points(paper, verdict, times=1):
            return picks.judge(paper, picks.Taste([same, other], rated=[(rated, verdict)] * times), TODAY)
        self.assertGreater(points(same, 1)[0], points(other, 1)[0] + 2)
        self.assertLess(points(same, -1)[0], points(other, -1)[0] - 2)
        self.assertIn("you liked papers on Subfield 1105", picks.spell_out(points(same, 1)[1], 9))
        self.assertLess(points(same, 1, 50)[0], points(other, 1, 50)[0] + 6.21, "one subject can't grow without limit")

    def test_one_subject_cannot_fill_the_list(self):
        pool = [self.paper(n, title=f"Dogs and love {n}", subfield="3207", journal=f"J{n}") for n in range(10)]
        pool += [self.paper(20 + n, title="Institutional characteristics", subfield=s) for n, s in enumerate(("2705", "1702", "2305"))]
        chosen = picks.choose(pool, picks.Taste(pool), 6, TODAY)
        self.assertGreaterEqual(len({p["field"] for p, _, _ in chosen}), 3)

    def test_summary_is_word_for_word(self):
        abstract = (
            "BACKGROUND: Friends matter to health. We recruited 40 people from two towns, e.g. students and nurses. "
            + "The interviews took place in a quiet room over three weeks and followed a fixed list of topics. " * 3
            + "We found that friends who eat together trust each other more. "
            + "These findings suggest that shared meals build trust. The next step is to stud"
        )
        text = picks.key_sentences("Eating together builds trust among friends", abstract, limit=40)
        self.assertEqual(text, "Friends matter to health. … We found that friends who eat together trust each other more. These findings suggest that shared meals build trust.")
        self.assertEqual(picks.key_sentences("T", "Too short"), "Too short")
        self.assertEqual(picks.key_sentences("T", "Originality/value This study is the first of its kind."), "This study is the first of its kind.")


class Web(Folder):
    """Through the front door, over HTTP."""

    def start(self, password=None):
        self.reader = self.make_reader(password)
        self.web = server.make_server(self.reader, "127.0.0.1", 0)
        threading.Thread(target=self.web.serve_forever, args=(0.01,), daemon=True).start()
        self.addCleanup(self.web.server_close)
        self.addCleanup(self.web.shutdown)

    def ask(self, method, path, data=None, headers=None):
        with closing(http.client.HTTPConnection("127.0.0.1", self.web.server_port, timeout=20)) as line:
            body = None if data is None else json.dumps(data)
            line.request(method, path, body, {"Host": "localhost", **({"Content-Type": "application/json"} if body else {}), **(headers or {})})
            reply = line.getresponse()
            self.headers = reply.headers
            content = reply.read()
            return reply.status, json.loads(content) if reply.headers.get_content_type() == "application/json" else content.decode()

    def token(self):
        return {"Authorization": "Bearer " + self.ask("POST", "/api/token", {})[1]["token"]}


class LocalReader(Web):
    def setUp(self):
        super().setUp()
        self.start()

    def test_pages(self):
        for path, expected in (("/", "<h1>Papers</h1>"), ("/app.js", "function"), ("/style.css", "--accent")):
            status, content = self.ask("GET", path)
            self.assertEqual(status, 200)
            self.assertIn(expected, content)
            self.assertIn("default-src 'none'", self.headers["Content-Security-Policy"])
        for path in ("/server.py", "/papers.db", "/../server.py", "/starters.json", "/login.html"):
            self.assertEqual(self.ask("GET", path)[0], 404)

    def test_answers_only_to_this_computer(self):
        self.assertEqual(self.ask("GET", "/api/today", headers={"Host": "evil.example"})[0], 403)
        self.assertEqual(self.ask("GET", "/api/picks", headers={"Host": "evil.example", **self.token()})[0], 403)

    def test_other_websites_cannot_post(self):
        with closing(http.client.HTTPConnection("127.0.0.1", self.web.server_port)) as line:
            line.request("POST", "/api/token", "{}", {"Host": "localhost", "Content-Type": "text/plain"})
            self.assertEqual(line.getresponse().status, 415)

    def test_starts_with_starters_then_adds_picks(self):
        day = self.ask("GET", "/api/today")[1]
        self.assertEqual(len(day["picks"]), 8)
        self.assertIsNone(day["checked_at"])
        self.assertTrue(all(p["digest"] and p["why"] for p in day["picks"]))
        self.reader.check(TODAY)
        with today_is(TODAY):
            day = self.ask("GET", "/api/today")[1]
            self.assertEqual(len(day["picks"]), 12)
            self.assertEqual(day["problems"], [])
            self.assertEqual(len(self.ask("GET", "/api/today?count=24")[1]["picks"]), 24)
            self.assertTrue(self.ask("GET", "/api/today?count=36")[1]["more"])
            day = self.ask("GET", "/api/today?count=60")[1]
            self.assertEqual((len(day["picks"]), day["more"]), (60, False))
            self.assertEqual(self.ask("GET", "/api/today?count=72")[0], 400)

    def test_a_day_is_steady_and_the_next_is_new(self):
        self.reader.check(TODAY)
        first = [p["id"] for p in self.reader.picks(12, TODAY)]
        self.assertEqual([p["id"] for p in self.reader.picks(12, TODAY)], first)
        second = [p["id"] for p in self.reader.picks(12, TODAY + timedelta(days=1))]
        self.assertEqual(len(second), 12)
        self.assertFalse(set(first) & set(second))
        # When nothing is left, the last good day is better than an empty page.
        for n in range(2, 12):
            last = self.reader.picks(12, TODAY + timedelta(days=n))
        self.assertTrue(last)

    def test_a_new_list_waits_for_the_newest_papers(self):
        self.reader.check(TODAY)
        first = [p["id"] for p in self.reader.picks(12, TODAY)]
        token, tomorrow = self.token(), TODAY + timedelta(days=1)
        self.sites.works = [work(7, "Fresh news about dogs", publication_date="2026-12-28")]
        with today_is(tomorrow):
            day = self.ask("GET", "/api/today")[1]
            self.assertEqual((day["day"], day["waiting"], [p["id"] for p in day["picks"]]), (str(TODAY), True, first))
            self.assertEqual(self.ask("GET", "/api/picks", headers=token)[1][0]["id"], first[0])
            self.reader.check(tomorrow)
            day = self.ask("GET", "/api/today")[1]
            self.assertEqual((day["day"], day["waiting"]), (str(tomorrow), False))
            self.assertIn("W7", [p["id"] for p in day["picks"]])
            self.assertNotIn(first[0], [p["id"] for p in day["picks"]])

    def test_looks_for_papers_once_a_day(self):
        self.assertTrue(self.reader.is_due())
        self.reader.check(TODAY)
        noon = datetime(2026, 12, 27, 12).timestamp()
        with closing(server.connect(self.db_path)) as db, db:
            server.set_setting(db, "check", {"day": str(TODAY), "at": noon, "problems": []})
        self.assertFalse(self.reader.is_due(noon + 11 * 3600))
        self.assertTrue(self.reader.is_due(noon + 13 * 3600))

    def test_rating(self):
        self.reader.check(TODAY)
        chosen = [p["id"] for p in self.reader.picks(12, TODAY)]
        self.assertEqual(self.ask("POST", "/api/rate", {"id": chosen[2], "verdict": -1})[0], 200)
        after = [p["id"] for p in self.reader.picks(12, TODAY)]
        self.assertNotIn(chosen[2], after)
        self.assertEqual(after[:11], chosen[:2] + chosen[3:], "the rest keep their places")
        self.assertEqual(len(after), 12)
        self.ask("POST", "/api/rate", {"id": chosen[2], "verdict": 0})
        self.assertIn(chosen[2], [p["id"] for p in self.reader.picks(12, TODAY)])
        self.ask("POST", "/api/rate", {"id": chosen[0], "verdict": 1})
        rated = self.ask("GET", "/api/rated")[1]
        self.assertEqual(([p["id"] for p in rated["liked"]], rated["disliked"]), ([chosen[0]], []))
        for bad in ({"id": chosen[0], "verdict": 5}, {"id": chosen[0], "verdict": True}, {"id": 7, "verdict": 1}):
            self.assertEqual(self.ask("POST", "/api/rate", bad)[0], 400)
        self.assertEqual(self.ask("POST", "/api/rate", {"id": "W0", "verdict": 1})[0], 404)

    def test_a_check_keeps_ratings_and_summaries(self):
        first = self.reader.picks(12, TODAY)[0]
        self.ask("POST", "/api/rate", {"id": first["id"], "verdict": 1})
        self.sites.works.append(work(int(first["id"][1:]), "A better title"))
        self.reader.check(TODAY)
        [[title, verdict, digest]] = self.rows("SELECT title, verdict, digest FROM papers WHERE id = ?", first["id"])
        self.assertEqual((title, verdict, digest), ("A better title", 1, first["digest"]))

    def test_the_same_paper_twice_is_shown_once(self):
        self.sites.works = [work(1, "Dogs, and love!", type="preprint"), work(2, "Dogs and Love")]
        self.reader.check(TODAY)
        titles = [picks.plain_title(p["title"]) for p in self.reader.picks(12, TODAY)]
        self.assertEqual(titles.count("dogsandlove"), 1)

    def test_api_refuses_without_the_token(self):
        for headers in ({}, {"Authorization": "Bearer "}, {"Authorization": "Bearer None"}, {"Authorization": "Bearer guess"}):
            status, reply = self.ask("GET", "/api/picks", headers=headers)
            self.assertEqual((status, list(reply)), (401, ["error"]), "no token has been made yet")
        good = self.token()
        for headers in ({}, {"Authorization": "Bearer guess"}, {"Authorization": good["Authorization"][7:]}, {"Authorization": good["Authorization"] + "x"}):
            self.assertEqual(self.ask("GET", "/api/picks", headers=headers)[0], 401)
        self.assertEqual(self.ask("GET", "/api/picks", headers=good)[0], 200)
        newer = self.token()
        self.assertEqual(self.ask("GET", "/api/picks", headers=good)[0], 401, "a new token replaces the old one")
        self.ask("DELETE", "/api/token", {})
        self.assertEqual(self.ask("GET", "/api/picks", headers=newer)[0], 401)
        kept = " ".join(str(row) for row in self.rows("SELECT * FROM settings"))
        self.assertNotIn(newer["Authorization"][7:], kept, "only a fingerprint is stored")

    def test_api_shape(self):
        token = self.token()
        status, found = self.ask("GET", "/api/picks?limit=5", headers=token)
        self.assertEqual((status, len(found)), (200, 5))
        self.assertEqual(self.headers.get_content_type(), "application/json")
        for item in found:
            self.assertEqual(list(item), API_KEYS)
            date.fromisoformat(item["published"])
            self.assertIsInstance(item["authors"], list)
            self.assertIsInstance(item["free"], bool)
            self.assertIsInstance(item["peer_reviewed"], bool)
            self.assertTrue(item["url"].startswith("https://"))
            self.assertTrue(item["pdf_url"] is None or item["pdf_url"].startswith("https://"))
            self.assertTrue(item["title"] and item["summary"] and item["field"] and item["source"])
        everything = self.ask("GET", "/api/picks?limit=20", headers=token)[1]
        for word, free, peer_reviewed in (("satellites", True, False), ("Toba", False, True), ("elephant", True, True)):
            item = next(item for item in everything if word in item["title"])
            self.assertEqual((item["free"], item["peer_reviewed"]), (free, peer_reviewed), word)
        self.assertEqual(len(self.ask("GET", "/api/picks", headers=token)[1]), 3)
        for bad in ("0", "21", "x", "-1", "1.5"):
            self.assertEqual(self.ask("GET", f"/api/picks?limit={bad}", headers=token)[0], 400)

    def test_api_never_waits_for_other_sites(self):
        token = self.token()
        self.sites.asked.clear()
        self.assertEqual(self.ask("GET", "/api/picks", headers=token)[0], 200)
        self.assertEqual(self.sites.asked, [])

    def test_fields(self):
        with today_is(TODAY):
            status, counted = self.ask("GET", "/api/map")
            self.assertEqual(status, 200)
            psychology = next(f for f in counted["fields"] if f["id"] == "32")
            self.assertEqual((psychology["now"], psychology["clear"]), (1200, True))
            self.assertTrue(psychology["about"])
            self.assertEqual(self.ask("GET", "/api/topics?field=32")[1]["preprints"]["per_week"], 6)
            self.assertEqual(self.ask("GET", "/api/topics?topic=T1")[1]["field"], "Psychology")

    def test_newest(self):
        status, found = self.ask("GET", "/api/newest?subfield=3207&free=1")
        self.assertEqual((status, found["more"]), (200, True))
        asked = parse_qs(urlsplit(self.sites.asked[-1][0]).query)["filter"][0]
        for part in ("primary_topic.subfield.id:3207", "is_core:true", "open_access.is_oa:true"):
            self.assertIn(part, asked)
        self.ask("GET", "/api/newest?topic=T1&preprints=1")
        asked = parse_qs(urlsplit(self.sites.asked[-1][0]).query)["filter"][0]
        self.assertIn(sources.PREPRINT_SERVERS["arXiv"], asked)
        self.assertNotIn("is_core", asked)
        self.assertEqual(self.ask("POST", "/api/rate", {"id": found["papers"][0]["id"], "verdict": 1})[0], 200)
        self.assertEqual(self.ask("GET", "/api/newest?subfield=3207&free=1")[1]["papers"][0]["verdict"], 1)
        for bad in ("", "field=32,x:1", "field=3207", "topic=32", "subfield=3207&page=999"):
            self.assertEqual(self.ask("GET", f"/api/newest?{bad}")[0], 400)

    def test_when_the_sites_are_down(self):
        self.sites.broken = URLError("down")
        status, reply = self.ask("GET", "/api/map")
        self.assertEqual(status, 503)
        self.assertIn("Can't reach OpenAlex", reply["error"])
        self.reader.check()
        day = self.ask("GET", "/api/today")[1]
        self.assertEqual(len(day["picks"]), 8, "the starters need no internet")
        self.assertEqual(len(day["problems"]), 2)
        checked = day["checked_at"]
        self.assertFalse(self.reader.is_due(checked + 60), "wait a while before trying again")
        self.assertTrue(self.reader.is_due(checked + 3700))

    def test_a_newly_followed_subject_is_fetched_at_once(self):
        self.reader.look_up("2705")
        self.assertIn("primary_topic.subfield.id:2705", self.sites.asked[-1][0])
        self.assertEqual(self.rows("SELECT count(*) FROM papers"), [(60,)])

    def test_news_is_never_picked(self):
        self.sites.works = [work(1, "Dogs, love and music", abstract="Dogs love music, says a new study."), work(2, "Dogs and music")]
        self.reader.check(TODAY)
        titles = [p["title"] for p in self.reader.picks(60, TODAY)]
        self.assertIn("Dogs and music", titles)
        self.assertNotIn("Dogs, love and music", titles)

    def test_a_surprise_does_not_end_the_check(self):
        self.sites.works = [{"id": "https://openalex.org/W1"}]  # no date, no title, nothing
        with mock.patch("traceback.print_exc") as noted:
            self.reader.check(TODAY)
        self.assertTrue(noted.called)
        self.assertIn("went wrong", self.ask("GET", "/api/today")[1]["problems"][0])
        self.assertEqual(self.rows("SELECT count(*) FROM papers WHERE id = 'arxiv:2612.00001'"), [(1,)])

        checks = mock.Mock(side_effect=[RuntimeError, None])
        with mock.patch.object(self.reader, "check", checks), mock.patch("traceback.print_exc"), \
                mock.patch("time.sleep", side_effect=[None, SystemExit]), mock.patch.object(self.reader, "is_due", return_value=True):
            self.assertRaises(SystemExit, self.reader.keep_checking)
        self.assertEqual(checks.call_count, 2)

    def test_a_fault_gets_a_plain_answer(self):
        with mock.patch.dict(server.ROUTES, {("GET", "/api/rated"): lambda *_: 1 / 0}), mock.patch("traceback.print_exc"):
            status, reply = self.ask("GET", "/api/rated")
        self.assertEqual((status, list(reply)), (500, ["error"]))

    def test_settings(self):
        self.reader.check(TODAY)
        self.assertIn("3207", self.ask("GET", "/api/settings")[1]["follows"])
        self.assertNotIn("3207", self.ask("PUT", "/api/follow", {"id": "3207", "on": False})[1]["follows"])
        with mock.patch.object(self.reader, "look_up"):  # it runs on its own, so it is tested below
            self.assertEqual(self.ask("PUT", "/api/follow", {"id": "2705", "on": True})[1]["follows"]["2705"], "Subfield 2705")
        self.assertEqual(self.ask("PUT", "/api/follow", {"id": "9999", "on": True})[0], 404)
        self.assertEqual(self.ask("PUT", "/api/words", {"words": " sleep, old music,,sleep "})[1]["words"], ["sleep", "old music"])
        self.assertEqual(self.ask("PUT", "/api/words", {"words": "x" * 41})[0], 400)
        for given, kept in (("tidbit.example", "https://tidbit.example"), ("http://localhost:5178/", "http://localhost:5178"),
                            ("https://a.example/#add?x", "https://a.example"), ("", "")):
            self.assertEqual(self.ask("PUT", "/api/tidbit", {"address": given})[1]["tidbit"], kept)
        for bad in ("javascript://x", "https://u:p@a.example", "https://a b", "https://a.example:port", "https://"):
            self.assertEqual(self.ask("PUT", "/api/tidbit", {"address": bad})[0], 400, bad)


class Retelling(Web):
    """The optional summaries, with a stand-in for Claude."""

    def setUp(self):
        super().setUp()
        self.start()
        self.asked = []
        self.reply = {"stop_reason": "end_turn", "content": [
            {"type": "thinking", "thinking": ""}, {"type": "text", "text": "Dogs like\nmusic, "}, {"type": "text", "text": "it seems."},
        ]}

        def answer(request, timeout):
            self.asked.append(request)
            if isinstance(self.reply, Exception):
                raise self.reply
            return io.BytesIO(json.dumps(self.reply).encode())
        self.enterContext(mock.patch.object(explain, "urlopen", answer))

    def switch_on(self):
        self.enterContext(mock.patch.dict("os.environ", {"PAPERS_ANTHROPIC_API_KEY": "made-up"}))

    def enterContext(self, context):  # built in from Python 3.11
        self.addCleanup(context.__exit__, None, None, None)
        return context.__enter__()

    def test_off_without_a_key(self):
        with mock.patch.dict("os.environ", {"ANTHROPIC_API_KEY": "meant for something else"}):
            self.reader.check(TODAY)
            self.assertIsNone(self.ask("GET", "/api/settings")[1]["retold_by"])
        self.assertEqual(self.asked, [])

    def test_retells_each_days_picks_once(self):
        self.switch_on()
        self.ask("PUT", "/api/words", {"words": "private wish"})
        self.reader.check(TODAY)
        self.reader.check(TODAY)
        chosen = self.reader.picks(12, TODAY)
        self.assertEqual(len(self.asked), 4, "the eight starters have a summary already")
        self.assertEqual([p["digest"] for p in chosen[8:]], ["Dogs like music, it seems."] * 4)
        self.assertEqual(server.for_tidbit(chosen[8])["summary"], "Dogs like music, it seems.")
        self.reader.check(TODAY + timedelta(days=1))
        self.assertEqual(len(self.asked), 16)

        request = self.asked[0]
        body = json.loads(request.data)
        self.assertEqual((request.full_url, request.get_header("X-api-key")), ("https://api.anthropic.com/v1/messages", "made-up"))
        self.assertEqual(body["model"], self.ask("GET", "/api/settings")[1]["retold_by"])
        self.assertEqual(body["messages"], [{"role": "user", "content": f"<title>{chosen[8]['title']}</title>\n<abstract>{LONG.strip()}</abstract>"}])
        self.assertNotIn("private wish", request.data.decode())

    def test_a_declined_paper_keeps_the_authors_own_words(self):
        self.switch_on()
        self.reply = {"stop_reason": "refusal", "content": [{"type": "text", "text": "Half an ans"}]}
        self.reader.check(TODAY)
        self.reader.check(TODAY)
        self.assertEqual(len(self.asked), 4, "asked once each")
        paper = self.reader.picks(12, TODAY)[8]
        self.assertEqual(server.for_page(paper)["summary"], picks.key_sentences(paper["title"], LONG.strip()))
        self.assertEqual(self.ask("GET", "/api/today")[1]["problems"], [])

    def test_trouble_is_reported_and_tried_again(self):
        self.switch_on()
        low = b'{"type": "error", "error": {"type": "billing_error", "message": "Your credit balance is too low."}}'
        for trouble, expected in (
            (HTTPError("u", 402, "no", {}, io.BytesIO(low)), "summaries: Your credit balance is too low."),
            (HTTPError("u", 529, "busy", {}, io.BytesIO(b"<html>")), "summaries: error 529."),
            (URLError("down"), "Can't reach Claude"),
        ):
            self.asked.clear()
            self.reply = trouble
            self.reader.check(TODAY)
            [problem] = self.ask("GET", "/api/settings")[1]["problems"]
            self.assertIn(expected, problem)
            self.assertEqual(len(self.asked), 1, "stops at the first failure")
        self.assertEqual(len(self.reader.picks(12, TODAY)), 12)
        self.reply = {"stop_reason": "end_turn", "content": [{"type": "text", "text": "Better."}]}
        self.reader.check(TODAY)
        self.assertEqual(self.reader.picks(12, TODAY)[11]["digest"], "Better.")


class HostedReader(Web):
    def setUp(self):
        super().setUp()
        self.password = "a long made-up password"
        self.start(self.password)

    def log_in(self, password=None):
        status, _ = self.ask("POST", "/api/login", {"password": password or self.password})
        cookie = self.headers["Set-Cookie"] or ""
        return status, cookie

    def test_nothing_without_logging_in(self):
        status, page = self.ask("GET", "/")
        self.assertEqual(status, 200)
        self.assertIn('id="login"', page)
        for method, path in server.ROUTES:
            self.assertEqual(self.ask(method, path, None if method == "GET" else {})[0], 401, path)
        self.assertEqual(self.ask("GET", "/app.js")[0], 401)

    def test_logging_in_and_out(self):
        status, cookie = self.log_in()
        self.assertEqual(status, 200)
        for part in ("HttpOnly", "Secure", "SameSite=Strict"):
            self.assertIn(part, cookie)
        signed_in = {"Cookie": cookie.split(";")[0]}
        self.assertIn('id="page-picks"', self.ask("GET", "/", headers=signed_in)[1])
        self.assertEqual(self.ask("GET", "/api/today", headers=signed_in)[0], 200)
        self.assertEqual(self.ask("POST", "/api/logout", {}, signed_in)[0], 200)
        self.assertEqual(self.ask("GET", "/api/today", headers=signed_in)[0], 401)

    def test_guessing_is_slowed(self):
        self.assertEqual([self.log_in("wrong")[0] for _ in range(6)], [403] * 5 + [429])
        self.assertEqual(self.log_in()[0], 429)

    def test_the_token_opens_picks_and_nothing_else(self):
        signed_in = {"Cookie": self.log_in()[1].split(";")[0]}
        self.assertEqual(self.ask("GET", "/api/picks", headers=signed_in)[0], 401, "being logged in is not enough")
        token = {"Authorization": "Bearer " + self.ask("POST", "/api/token", {}, signed_in)[1]["token"]}
        self.assertEqual(self.ask("GET", "/api/picks", headers=token)[0], 200)
        self.assertEqual(self.ask("GET", "/api/rated", headers=token)[0], 401)
        self.assertEqual(self.ask("POST", "/api/token", {}, token)[0], 401)

    def test_a_new_password_logs_devices_out(self):
        signed_in = {"Cookie": self.log_in()[1].split(";")[0]}
        server.Door(self.db_path, self.password)
        self.assertEqual(self.ask("GET", "/api/today", headers=signed_in)[0], 200)
        server.Door(self.db_path, "another made-up password")
        self.assertEqual(self.ask("GET", "/api/today", headers=signed_in)[0], 401)


if __name__ == "__main__":
    unittest.main()
