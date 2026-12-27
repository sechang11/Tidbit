"""Choosing papers. Every point a paper earns comes with a reason that can be shown."""
import math
import re
from collections import Counter
from datetime import date

from sources import BROAD_JOURNALS

FRESH_DAYS = 30
FAVOURED = {name.lower() for group in BROAD_JOURNALS.values() for name in group}

# Broad subjects that are easy to retell. Only a starting point: change them in Settings.
DEFAULT_FOLLOWS = {
    "3207": "Social Psychology", "3205": "Experimental and Cognitive Psychology",
    "2805": "Cognitive Neuroscience", "3314": "Anthropology",
    "1105": "Ecology, Evolution, Behavior and Systematics", "3103": "Astronomy and Astrophysics",
    "1911": "Paleontology", "1210": "Music", "1202": "History",
}

# Words that never say what a paper is about.
STOP = set("""
a about above across after again against all almost along already also although always am among an and
another any are around as at away be became because become been before being below best better between
beyond both but by can cannot could did do does doing done down due during each early either else enough
even ever every far few first for found from full further get give given gives go had has have having he
her here him his how however i if in instead into is it its itself just keep kept know known large larger
last late later least less let like likely long made make makes making many may me might more most much
must my near need never new next no non nor not now of off often old on once one only onto or other others
our out over own part per perhaps put rather really same say second see seem seen set several she should
show showed shown shows since small smaller so some still such take taken than that the their them then
there these they thing things third this those though three through thus to together too toward towards
two under until up upon us use used uses using usually very via want was way we well went were what when
where whether which while who whole whom whose why will with within without would yet you your
abstract aim aims analyses analysis analyze analyzed approach approaches article assess assessed associated
association associations based characteristics compared comparison conclusion conclusions conducted consistent
current data demonstrate demonstrated dependent design determine different difference differences effect
effects evaluate evaluated evidence examine examined experiment experiments factor factors finding findings
framework future group groups high higher identified identify impact important improve include included
including increase increased increases indicate indicated influence information investigate investigated key
level levels literature low lower mean measure measured measures mechanism mechanisms method methods model
models multiple number objective observed outcome outcomes overall paper papers participant participants
patterns performance potential predicted present presented previous primary process processes propose proposed
provide provided provides purpose question questions range rate rates recent relationship relationships
report reported research researchers respectively response responses result results reveal revealed review
role sample samples score scores significant significantly specific studies study suggest suggested suggests
support system systems task tasks term terms test tested theoretical theory time total trial trials type
types understanding understood values variables various work years year
""".split())

# Things from daily life. A paper about them is usually easier to follow, and to retell.
EVERYDAY = set("""
adolescent ancestor ancient animal ant ape argue art artist baby bat beauty bed bee beer beetle bird birth
bite blind boat bone book brain bread breath brother burial butterfly buy car cat cave
cheat chicken child children chimpanzee chocolate choir church city clothes coffee color colour comet
conversation cook cooking cousin crocodile crow cry dance dating daughter dead death deer dinosaur
divorce dog dolphin dream drink drinking driving drummer drunk ear earth earthquake eat eating
eclipse egg elephant emotion empathy eye fake family farmer father fear feather feeling film
finger fire fish flood flower food football forest fossil frog friend friendship fruit funny galaxy game
garden gift girl god gossip grandmother grief guilt hair happiness happy hearing heart home
honest honey horse house human humour humor hunger hunt hunter husband ice infant insect island
jealousy joke kill kindness king kiss lake language laugh laughter lion listen
listening loneliness lonely love loving magic man marriage married mars mask meat memory men
milk mind money monkey moon mother mountain mouse mouth movie mummy murder museum music musician myth name
neanderthal nest night noise nose ocean octopus opera orchestra pain painting parent
parrot party penguin people personality pet pig pigeon plague planet poem poetry
politician pottery prayer pregnancy pregnant prehistoric primate prison queen rain regret
religion river robot roman romantic ritual rumor rumour sad sea sex shame shark ship
shipwreck shop singer singing sister skeleton sky sleep smell smile snake snow song sound spider
sport star stone storm story stranger sun swim talk taste teenager telescope temple tomb
tongue tooth teeth toy travel tree trust universe village violence virus voice volcano walk walking war
wasp water weather wedding whale wife wind wine wolf woman women wood word worry zoo
""".split())

ABBREVIATIONS = re.compile(r"\b(?:e\.g|i\.e|vs|et al|Fig|Figs|cf|approx|ca|no|Dr|Mr|Mrs|Ms|St|sp|spp|U\.S|[A-Z])\.$")
HEADING = re.compile(
    r"^(?:background|introduction|objectives?|aims?|purpose|methods?|design/methodology/approach|design|setting|participants|results"
    r"|findings|main outcome measures?|main results|conclusions?|interpretation|significance|importance"
    r"|statement of relevance|public significance statement|exposures?|interventions?"
    r"|background and objectives?|rationale|summary|discussion|context|lay summary|originality/value"
    r"|research limitations/implications|(?:practical|social|theoretical|managerial) implications)\s*(?::|\.|(?=\s[A-Z]))\s*",
    re.IGNORECASE,
)
SAYS_WHAT_WAS_FOUND = re.compile(
    r"\b(?:here,? we|we (?:show|find|found|report|demonstrate|discover|discovered|reveal|observed|estimate|conclude)"
    r"|(?:results|findings|data|analyses|analysis|evidence|experiments|observations|study|studies) (?:show|shows|showed|suggest|suggests"
    r"|suggested|reveal|reveals|revealed|indicate|indicates|indicated|demonstrate|demonstrates|highlight|support|provide)"
    r"|our (?:results|findings|data|study|work|analysis)|these (?:results|findings|data)|this (?:study|work) (?:shows|suggests|demonstrates)"
    r"|turns? out|in conclusion|overall|together|taken together)\b",
    re.IGNORECASE,
)
SAYS_WHAT_WAS_DONE = re.compile(
    r"\bwe (?:analy[sz]ed?|use|used|conducted|performed|recruited|measured|collected|examined?|investigated?|compared?"
    r"|combined?|tested?|developed?|applied|generated|presented|aimed|asked|surveyed|interviewed)\b"
    r"|\bthis (?:study|paper|article|research|work) (?:examine|investigate|explore|aim|analy[sz]e|test)s?\b"
    r"|\bwere (?:recruited|randomi[sz]ed|randomly|asked|assessed|collected|measured|included|analy[sz]ed)\b",
    re.IGNORECASE,
)


# Reading a paper's text

def root(word):
    """Join singular and plural, so "friends" and "friend" count as the same word."""
    if len(word) > 4 and word.endswith("ies"):
        return word[:-3] + "y"
    if len(word) > 3 and word.endswith("s") and not word.endswith(("ss", "us", "is")):
        return word[:-1]
    return word


def words(text):
    rooted = (root(w) for w in re.findall(r"[a-z]{3,}", text.lower()) if w not in STOP)
    return [w for w in rooted if w not in STOP]


def plain_title(title):
    """The same paper's title can differ by commas and capitals from site to site."""
    return re.sub(r"\W+", "", title.lower())


def sentences(text):
    parts = []
    for piece in re.split(r"(?<=[.!?])[\"”')\]]*\s+(?=[\"“'(\[]?[A-Z0-9])", text):
        if parts and ABBREVIATIONS.search(parts[-1]):
            parts[-1] += " " + piece
        else:
            parts.append(piece)
    return parts


def key_sentences(title, abstract, limit=80):
    """Two or three sentences, word for word: how it opens, then what was found.

    " … " marks a gap where sentences were left out.
    """
    every = [HEADING.sub("", s).strip() for s in sentences(abstract)]
    every = [s[:1].upper() + s[1:] for s in every if len(s.split()) > 3]
    if len(every) > 1 and not re.search(r"[.!?][\"”’)\]]*$", every[-1]):
        every.pop()  # some abstracts arrive cut off in the middle of a word
    if not every:
        return abstract
    length = [len(s.split()) for s in every]
    if sum(length) <= limit:
        return " ".join(every)
    about = set(words(title))

    def value(i):
        return (
            min(2, 0.5 * len(about & set(words(every[i]))))
            + (2 if SAYS_WHAT_WAS_FOUND.search(every[i]) else 0)
            - (2 if SAYS_WHAT_WAS_DONE.search(every[i]) else 0)
            + 1.5 * i / len(every)  # conclusions come late
            - 0.7 * len(re.findall(r"[=<>%±]|\d\.\d", every[i]))
            - 0.04 * max(length[i] - 25, 0)
        )

    chosen = [0] if length[0] <= limit / 2 else []
    for i in sorted(range(len(every)), key=value, reverse=True):
        if i not in chosen and (not chosen or sum(length[c] for c in chosen) + length[i] <= limit):
            chosen.append(i)
        if len(chosen) == 3:
            break
    text, last = "", None
    for i in sorted(chosen):
        gap = "" if last is None else " " if i == last + 1 else " … "
        text, last = text + gap + every[i], i
    return text


def plainness(paper):
    """Two signs that an outsider can follow it, each from -1 to 1: short words in the title,
    and few abbreviations.

    Checked against 220 papers labelled by hand, these were the best signs. Sentence length,
    numbers, and how common the words are were no help.
    """
    title = re.findall(r"[^\W\d_]+", paper["title"])
    per_word = sum(map(len, title)) / max(len(title), 1)
    capitals = len(re.findall(r"\b\w*[A-Z]\w*[A-Z]\w*\b", paper["abstract"]))
    share = capitals / max(len(paper["abstract"].split()), 1)

    def clamp(x):
        return max(-1.0, min(1.0, x))
    return clamp((6.8 - per_word) / 1.5), clamp((0.02 - share) / 0.02)


# Taste

class Taste:
    """What the visitor follows, and what their ratings add up to."""

    def __init__(self, pool, follows=(), wanted_words=(), rated=()):
        """rated is a list of (paper, +1 or -1)."""
        self.follows = set(follows)
        self.wanted = [w.strip() for w in wanted_words if w.strip()]
        self.places = Counter()  # topic, subfield or field id -> likes minus dislikes
        for paper, verdict in rated:
            for key in ("topic_id", "subfield_id", "field_id"):
                if paper[key]:
                    self.places[paper[key]] += verdict
        # How telling each word is: rare across the pool counts for more.
        self.papers = max(len(pool), 1)
        self.texts = {}
        self.seen_in = Counter(w for paper in pool for part in [self.read(paper)] for w in {*part[0], *part[1]})
        self.profile = Counter()
        for verdict, share in ((1, 1.0), (-1, -0.5)):
            group = [paper for paper, given in rated if given == verdict]
            for paper in group:
                for word, weight in self.weigh(paper).items():
                    self.profile[word] += share * weight / len(group)

    def read(self, paper):
        """The words in a paper's title and in its abstract, worked out once."""
        if paper["id"] not in self.texts:
            self.texts[paper["id"]] = words(paper["title"]), words(paper["abstract"])
        return self.texts[paper["id"]]

    def weigh(self, paper):
        """Each telling word in a paper, scaled so long abstracts don't win."""
        title, abstract = self.read(paper)
        counts = Counter(title * 2 + abstract)
        weights = {
            word: (1 + math.log(n)) * math.log((self.papers + 1) / (self.seen_in[word] + 1))
            for word, n in counts.items()
        }
        size = math.sqrt(sum(w * w for w in weights.values())) or 1
        return {word: weight / size for word, weight in weights.items()}


def quoted(items):
    items = [f"“{item}”" for item in items]
    return items[0] if len(items) == 1 else ", ".join(items[:-1]) + " and " + items[-1]


def judge(paper, taste, today):
    """Return (points, [(points, reason)]), biggest reason first."""
    reasons = []

    def add(points, reason):
        if abs(points) >= 0.05:
            reasons.append((round(points, 2), reason))

    if paper["subfield_id"] in taste.follows:
        add(2, f"you follow {paper['subfield']}")
    for key, name, each, most in (("topic_id", "topic", 1.5, 3), ("subfield_id", "subfield", 0.75, 2), ("field_id", "field", 0.4, 1.2)):
        net = taste.places[paper[key]] if paper[key] else 0
        if net:
            verdict = "liked" if net > 0 else "said no to"
            add(max(-most, min(most, each * net)), f"you {verdict} papers on {paper[name]}")

    title, everything = paper["title"].lower(), f"{paper['title']} {paper['abstract']}".lower()
    for wanted in taste.wanted:
        pattern = r"\b" + re.escape(wanted.lower())
        if re.search(pattern, everything):
            add(3 if re.search(pattern, title) else 1.5, f"it mentions “{wanted}”")

    if taste.profile:
        shared = {w: weight * taste.profile[w] for w, weight in taste.weigh(paper).items() if w in taste.profile}
        match = sum(shared.values())
        if match > 0.02:
            telling = [w for w in sorted(shared, key=shared.get, reverse=True)[:3] if shared[w] > 0]
            add(min(4, 25 * match), f"it shares the words {quoted(telling)} with papers you liked")
        elif match < -0.02:
            add(max(-3, 25 * match), "it resembles papers you said no to")

    short_words, few_abbreviations = plainness(paper)
    add(1.25 * short_words, "its title uses short words" if short_words > 0 else "its title uses long words")
    add(1.25 * few_abbreviations, "it has few abbreviations" if few_abbreviations > 0 else "it is full of abbreviations")
    in_title, in_abstract = (EVERYDAY.intersection(part) for part in taste.read(paper))
    add(
        min(2, len(in_title)) + min(1.5, 0.25 * len(in_abstract)),
        f"it is about everyday things: {', '.join(sorted(in_title))}" if in_title else "it touches on everyday things",
    )
    if paper["source"].lower() in FAVOURED:
        add(1, f"it is in {paper['source']}, a journal this reader favours")
    if paper["access"] != "closed":
        add(1, "it is free to read")
    age = max((today - date.fromisoformat(paper["published"])).days, 0)
    if age < FRESH_DAYS:
        when = "today" if age == 0 else "yesterday" if age == 1 else f"{age} days ago"
        add(1 - age / FRESH_DAYS, f"it came out {when}" if paper["date_precision"] == "day" else "it is new")

    reasons.sort(key=lambda r: -r[0])
    return sum(points for points, _ in reasons), reasons


def spell_out(reasons, most=3):
    """The strongest reasons in a paper's favour, as short phrases."""
    return [reason for points, reason in reasons if points >= 0.5][:most]


def choose(pool, taste, count, today, already=()):
    """The best papers, spread out: each one makes the next from its subject less likely."""
    subjects, fields, journals = Counter(), Counter(), Counter()

    def place(paper):
        subjects[paper["subfield_id"]] += 1
        fields[paper["field_id"]] += 1
        journals[paper["source"]] += 1

    for paper in already:
        place(paper)
    judged = [(paper, *judge(paper, taste, today)) for paper in pool]
    chosen = []
    while judged and len(chosen) < count:
        def value(item):
            paper, points, _ = item
            return (
                points - 2 * subjects[paper["subfield_id"]] - 0.8 * fields[paper["field_id"]]
                - 0.7 * journals[paper["source"]]
            )
        best = max(judged, key=value)
        judged.remove(best)
        place(best[0])
        chosen.append(best)
    return chosen
