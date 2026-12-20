"""Fast injury-news readers (Dec 19, 2026; Joseph: "a bot refreshing everything every few seconds, reading all those sources").
Every reader returns a list of items: {"name": normalized player name, "status": "Out"/"Questionable"/..., "source": str,
"text": str, "posted": ISO time the source says (or "")}. All free, no accounts:
  nba_pdf    the NBA's official injury report PDF (new file every 15 min on game days)
  bluesky    RotoWire NBA's Bluesky feed (posts every injury update as "Player Name: headline")
  espn_news  ESPN's NBA news headlines (big names only, e.g. "Doncic ruled out")
The ESPN injury list itself stays in eiqbot.py (injury_statuses)."""
import io, json, re, time, unicodedata, urllib.request, urllib.parse
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo
ET = ZoneInfo("America/New_York")
UA = {"User-Agent": "Mozilla/5.0 (eiq-injury-alerts)"}
SUFFIX = {"jr", "sr", "ii", "iii", "iv", "v"}

def norm(name):
    """'Butler III, Jimmy' / 'Jimmy Butler III' / 'Dončić' -> 'jimmy butler' / 'doncic'"""
    if "," in name:
        last, first = [s.strip() for s in name.split(",", 1)]; name = f"{first} {last}"
    name = unicodedata.normalize("NFKD", name).encode("ascii", "ignore").decode().lower()
    return " ".join(p for p in re.sub(r"[^a-z ]", "", name.replace("-", " ")).split() if p not in SUFFIX)

DAYS = ["monday", "tuesday", "wednesday", "thursday", "friday", "saturday", "sunday"]
def other_day(text):
    """True if the text is about a different day's game ('ruled out for Sunday' read on a Saturday)."""
    t, today = text.lower(), DAYS[datetime.now(ET).weekday()]
    named = [d for d in DAYS if re.search(r"\b" + d + r"\b", t)]
    return bool(named) and today not in named

def nick(team):
    """'LA Clippers' / 'Los Angeles Clippers' -> 'clippers'"""
    return (team or "").lower().split()[-1] if team else ""

def get(url, timeout=15):
    req = urllib.request.Request(url, headers=UA)
    with urllib.request.urlopen(req, timeout=timeout) as r: return r.read()

def status_of(text):
    """Read a status out of a headline. Out only on clear words; unclear words win (so 'questionable, could be out' is not Out)."""
    t = text.lower()
    if re.search(r"questionable|doubtful|probable|game-time|uncertain|day-to-day|expected to play|will play|cleared|available|upgraded", t):
        return "Unclear"
    if re.search(r"\bout\b|ruled out|won't play|will not play|won't suit up|sidelined|inactive|to miss|will miss|sitting out|not play", t):
        return "Out"
    return None

# ---------------------------------------------------------------- NBA official PDF
PDF_URL = "https://ak-static.cms.nba.com/referee/injury/Injury-Report_{d}_{t}.pdf"
STATUSES = ("Out", "Doubtful", "Questionable", "Probable", "Available")
ROW = re.compile(r"(?:^| )([A-Z][\w'\.\-]*(?: [A-Z][\w'\.\-]*)*, [A-Z][\w'\.\-]*(?: [A-Z][\w'\.\-]*)?) (" + "|".join(STATUSES) + r")\b")

def slot_url(t_et): return PDF_URL.format(d=t_et.strftime("%Y-%m-%d"), t=t_et.strftime("%I_%M%p"))
def slot_of(t): t = t.astimezone(ET); return t.replace(minute=t.minute - t.minute % 15, second=0, microsecond=0)

def parse_pdf(pdf_bytes):
    """{normalized name: (status, 'Last, First', team)} from one report PDF."""
    import pypdfium2
    from teams import TEAMS
    out, team, gdate = {}, None, None
    doc = pypdfium2.PdfDocument(pdf_bytes)
    for i in range(len(doc)):
        for line in doc[i].get_textpage().get_text_range().splitlines():
            d = re.match(r"\s*(\d{2}/\d{2}/\d{4})\b", line)
            if d: gdate = d.group(1)   # the report lists today's AND tomorrow's games (Dec 20 fix)
            for t in TEAMS:
                if t in line: team = t; line = line.split(t, 1)[1]
            line = re.sub(r"^.*@[A-Z]{3}", "", line)   # drop date / time / matchup
            for nm, st in ROW.findall(line.strip()):
                out.setdefault(norm(nm), (st, nm, team, gdate))   # first listing = earliest game
    return out

class NbaPdf:
    """Checks for the newest 15-minute report. Once a slot's file is read, it only waits for the next slot."""
    name = "NBA PDF"
    def __init__(self): self.done = set()
    def poll(self, now=None):
        now = now or datetime.now(ET)
        items = []
        for s in (slot_of(now), slot_of(now) - timedelta(minutes=15)):
            if s in self.done: continue
            try: b = get(slot_url(s))
            except urllib.error.HTTPError as e:
                if e.code in (403, 404): continue   # not out yet
                raise
            self.done.add(s)
            label = s.strftime("%-I:%M %p ET")
            for n, (st, nm, team, gdate) in parse_pdf(b).items():
                items.append({"name": n, "status": st, "source": f"NBA PDF {label}", "text": f"{nm} {st} ({team}, game {gdate})",
                              "posted": s.isoformat(), "team": team, "game_date": gdate})
            break
        return items

# ---------------------------------------------------------------- Bluesky
BSKY = "https://public.api.bsky.app/xrpc/app.bsky.feed.getAuthorFeed?"
class Bluesky:
    """Newest posts of RotoWire NBA (and any other accounts listed). Posts look like 'Tyler Herro: Out against Suns  <link>'."""
    name = "Bluesky"
    def __init__(self, accounts=("rotowirenba.bsky.social",)): self.accounts, self.seen = accounts, set()
    def poll(self):
        items = []
        for a in self.accounts:
            d = json.loads(get(BSKY + urllib.parse.urlencode({"actor": a, "limit": 30, "filter": "posts_no_replies"})))
            for it in d.get("feed", []):
                p = it["post"]
                if p["uri"] in self.seen: continue
                self.seen.add(p["uri"]); txt = p["record"].get("text", "")
                m = re.match(r"\s*([A-Z][^:\n]{2,40}?):\s*(.+)", txt)
                if not m: continue
                st = status_of(m.group(2))
                if st: items.append({"name": norm(m.group(1)), "status": st, "source": f"Bluesky {a.split('.')[0]}",
                                     "text": txt.split("http")[0].strip()[:200], "posted": p["record"].get("createdAt", "")})
        return items

# ---------------------------------------------------------------- ESPN news headlines
ESPN_NEWS = "https://site.api.espn.com/apis/site/v2/sports/basketball/nba/news?limit=50"
class EspnNews:
    """Headlines mention players by last name ('Doncic ruled out'); matched against today's player list by the caller."""
    name = "ESPN news"
    def __init__(self): self.seen = set()
    def poll(self, players_by_last):
        items = []
        for a in json.loads(get(ESPN_NEWS)).get("articles", []):
            if a.get("id") in self.seen: continue
            self.seen.add(a.get("id")); head = a.get("headline", "")
            for clause in re.split(r"[;,]| and ", head):
                st = status_of(clause)
                if st != "Out": continue
                for w in re.findall(r"[A-Z][\w'\-]+", clause):
                    for n in players_by_last.get(norm(w), []):
                        items.append({"name": n, "status": "Out", "source": "ESPN news", "text": head[:200], "posted": a.get("published", "")})
        return items
