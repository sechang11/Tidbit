# Papers

New science papers in one place: a few picks a day chosen for you, a map of what each
field is publishing and how fast, and an honest label on everything (free or paywalled,
peer reviewed or not yet).

A separate product from Tidbit. The two meet in two places only: "Save to Tidbit" links,
and the API below, which lets Tidbit's home page show your picks.

Python standard library only. Nothing to install, no build step.

## Run it on your own computer

```
python server.py --open
```

It opens at http://localhost:5180 without a login, and answers only to that computer. On
Windows, `start.bat` does the same. You start with eight papers from different fields. The
first look for new ones takes about a minute, and after that it looks once a day while it
is running.

Ratings, settings and papers are kept in `papers.db`, next to `server.py`.

## Host it on Railway

It can live in the same project as Tidbit, as a second service.

1. Add an empty service to the project. In its Settings, set Root Directory to `/papers`,
   then connect this GitHub repo. The first deploy stops with a message until the next two
   steps are done. That is expected.
2. Right-click the project canvas, create a volume, attach it to this service, and use
   `/data` as the mount path. Your ratings live there.
3. In the service's variables, add `PAPERS_PASSWORD` with a long password (12 characters
   or more), and deploy. Changing it later logs every device out.
4. In Settings, under Networking, generate a domain. Open it and log in.
5. In the reader's own Settings, enter Tidbit's address and make a token for Tidbit.

More variables, all optional:

| Variable | What it does |
| --- | --- |
| `OPENALEX_API_KEY` | Recommended when hosted. Without one, the server shares a small daily allowance with everyone at the same address. A key is free: sign in at [openalex.org](https://openalex.org/settings/api) and copy it. |
| `TZ` | Your time zone, such as `America/New_York`, so that the day's picks change at your midnight. Without it, that is midnight in London (winter time). |
| `PAPERS_ANTHROPIC_API_KEY` | Turns on plain-language summaries. See below. |

Railway redeploys a service whenever anything in the repo changes. To have changes to
Tidbit leave this one alone, set the service's Watch Paths to `/papers/**`. If changes
here then stop deploying, clear it again.

## The API

```
GET /api/picks?limit=3
Authorization: Bearer <token>
```

It returns today's best picks as a JSON array, best first. `limit` goes from 1 to 20.

```json
[
  {
    "id": "W1234567890",
    "title": "An elephant dinner, 2.6 million years ago",
    "summary": "Two or three sentences.",
    "field": "Social Sciences",
    "published": "2026-12-09",
    "authors": ["Ada Lee", "Bo Ray"],
    "url": "https://doi.org/10.1000/example",
    "pdf_url": null,
    "source": "Nature",
    "free": true,
    "peer_reviewed": true
  }
]
```

- Make the token in Settings. It opens this list and nothing else. A new one replaces the
  old one. Without a valid token the answer is 401.
- Call it from a server. A web page would show the token to its visitors.
- A new list appears each day, soon after midnight. It then stays the same all day, apart
  from papers marked "Not for me". It is made ahead of time, so the answer never waits for
  another site.
- `url` leads to a free copy when there is one. `free: false` means there is a paywall and
  no known free copy. `peer_reviewed: false` means a preprint.
- `published` is the first of the month when a journal gives only the month.
- `summary` is taken word for word from the authors' own summary, with "…" where sentences
  were left out. The eight starters, and all picks when plain-language summaries are on,
  have one written by AI instead.

"Save to Tidbit" opens `<Tidbit's address>/#add?source=<link>&title=<title>&category=Studies`,
with the link and title URL-encoded.

## Plain-language summaries

Optional, and the only part that costs money. Claude retells each day's first twelve picks
in plain words, and the reader says so under each one. Only the title and the authors'
summary are sent.

1. Create an API key in the [Claude Console](https://platform.claude.com/keys/api-keys).
   For its scope, choose one workspace rather than the whole organization.
2. Set it as `PAPERS_ANTHROPIC_API_KEY` and restart. The name is this reader's own, so a
   key meant for something else is never spent here.

It starts with the next day's picks. The default model is `claude-opus-5-6`, which needs
an account that lets Anthropic keep requests for 30 days. Going by its price list, expect
about a cent a paper, or $3 to $6 a month. `PAPERS_MODEL` picks another model:
`claude-haiku-5-5` costs about a fortieth of that. If Claude declines a paper, another
Claude model is asked, and if that fails too, the authors' own sentences stay.

## Where papers come from

- [OpenAlex](https://openalex.org), an open catalogue, supplies journals, preprint servers,
  fields, counts and links to free copies.
- [arXiv](https://arxiv.org) is asked directly for its newest preprints, never more than
  one request every three seconds. Thank you to arXiv for use of its open access
  interoperability.

It only links to copies that publishers, universities and authors have put online
themselves. "How it works" in the reader explains the labels, how picks are chosen, and
what the counts cover.

## The code

| File | What it does |
| --- | --- |
| `server.py` | Pages, API, login, settings and the daily check |
| `sources.py` | Asks OpenAlex and arXiv, tidies what they send, counts papers |
| `picks.py` | Scores papers, gives the reasons, finds the sentences to show |
| `explain.py` | The optional summaries |
| `fields.json`, `starters.json` | A line on each field, and the eight starters |

The tests use made-up papers and never touch the internet. From this folder:

```
python -m unittest test_papers
```
