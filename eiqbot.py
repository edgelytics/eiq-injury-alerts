"""EIQ phone alert bot (Dec 14, 2026; Joseph: "a bot that sends the alerts and opens up the exact bet on phone").
Alerts only. It never places a bet.

Phone push: ntfy (free app for iPhone/Android, no account). Each alert has a "Open BetMGM slip" button.
BetMGM links come from OddsPapi's `betslip` field (exact outcome, pre-loaded on the slip). Fliff links only open the game page.

Setup (environment variables or a config.json next to this file):
  NTFY_TOPIC        your private topic name (long and random; anyone who knows it can read your alerts)
  ODDSPAPI_API_KEY  only needed for the injury watcher's BetMGM line lookups
  BETMGM_STATE      two-letter state for BetMGM links (default "mo")

Commands:
  python3 eiqbot.py test            send a test alert with a real BetMGM slip link (no API requests used)
  python3 eiqbot.py watch           injury watcher: polls ESPN's free injury feed every 20 s and pushes an alert when a
                                    top-2 scorer (18+ ppg over his team's last 10 games) on a team playing today flips to OUT.
                                    OddsPapi use: 1 request at start (BetMGM lines = the "old number") + 1 per alert.
Rule (results/injury_news/README.md): bet the OTHER team's spread at BetMGM within ~1 minute, $10-25, only if BetMGM
still shows the old number. Caveat: ESPN's feed is not the fastest news source, so many alerts may arrive after BetMGM moved.
The watcher logs every alert with both BetMGM lines so we can measure that."""
import json, os, sys, time, csv, re, urllib.request, urllib.parse
from datetime import datetime, timezone, timedelta
from zoneinfo import ZoneInfo

HERE = os.path.dirname(os.path.abspath(__file__))
MT = ZoneInfo("America/Denver")
CFG = {}
if os.path.exists(os.path.join(HERE, "config.json")):
    CFG = json.load(open(os.path.join(HERE, "config.json")))
def cfg(k, default=None): return os.environ.get(k) or CFG.get(k) or default
ESPN = "https://site.api.espn.com/apis/site/v2/sports/basketball/nba"
ODDS = "https://api.oddspapi.io/v4"

# ---------------------------------------------------------------- phone push
def push(title, message, url=None, url_label="Open bet slip", priority="high", tags="moneybag"):
    """Send one phone notification through ntfy. Tapping it (or the button) opens url. Returns True if sent."""
    topic = cfg("NTFY_TOPIC")
    print(f"[ALERT] {title}\n  {message}" + (f"\n  {url}" if url else ""))
    if not topic:
        print("  (NTFY_TOPIC not set, so nothing was sent to the phone)"); return False
    h = {"Title": title.encode("utf-8"), "Priority": priority, "Tags": tags}
    if url:
        h["Click"] = url
        h["Actions"] = f"view, {url_label}, {url}, clear=true"
    req = urllib.request.Request(f"https://ntfy.sh/{topic}", data=message.encode("utf-8"), headers=h, method="POST")
    try:
        urllib.request.urlopen(req, timeout=15).read(); return True
    except Exception as e:
        print(f"  push failed: {e}"); return False

def betmgm_link(url):
    """OddsPapi gives New Jersey links; switch to your state so the slip opens on your account."""
    if not url: return url
    url = re.sub(r"sports\.[a-z]{2}\.betmgm\.com", f"sports.{cfg('BETMGM_STATE', 'mo').lower()}.betmgm.com", url)
    return url.replace("/en-us/", "/en/")   # Dec 14 phone test: /en-us/ gave "Internal Server Error", /en/ loaded the exact slip

def book_link(book, url):
    return betmgm_link(url) if book == "betmgm" else url

def american(d):
    return f"+{round((d - 1) * 100)}" if d >= 2 else f"{round(-100 / (d - 1))}"

# ---------------------------------------------------------------- web helpers
def get_json(url, timeout=20):
    req = urllib.request.Request(url, headers={"User-Agent": "eiq-alerts/1.0"})
    with urllib.request.urlopen(req, timeout=timeout) as r: return json.load(r)

def odds_api(path, **p):
    key = cfg("ODDSPAPI_API_KEY")
    if not key: raise RuntimeError("ODDSPAPI_API_KEY not set")
    p["apiKey"] = key
    return get_json(f"{ODDS}/{path}?{urllib.parse.urlencode(p)}", timeout=120)

def nick(name):   # "LA Clippers" and "Los Angeles Clippers" -> "clippers"
    return name.lower().split()[-1]

# ---------------------------------------------------------------- BetMGM spreads
MARKETS = {}
def spread_markets():
    if not MARKETS:
        for m in json.load(open(os.path.join(HERE, "markets_basketball.json"))):
            if m["marketType"] == "spreads" and m["period"] == "result" and len(m["outcomes"]) == 2:
                MARKETS[str(m["marketId"])] = m
    return MARKETS

def betmgm_spreads(fx):
    """[(home_handicap, home_price, away_price, home_link, away_link)] for one OddsPapi fixture."""
    out = []
    mk = fx.get("bookmakerOdds", {}).get("betmgm", {}).get("markets", {})
    for mid, md in mk.items():
        m = spread_markets().get(str(mid))
        if not m: continue
        ps = [md.get("outcomes", {}).get(str(o["outcomeId"]), {}).get("players", {}).get("0") for o in m["outcomes"]]
        if all(p and p.get("active") and p.get("price") for p in ps):
            out.append((m["handicap"], ps[0]["price"], ps[1]["price"], ps[0].get("betslip"), ps[1].get("betslip")))
    return out

def main_line(spreads):
    """BetMGM's main line = the line whose two prices are closest to even."""
    return min(spreads, key=lambda s: abs(1 / s[1] - 1 / s[2])) if spreads else None

def betmgm_board():
    """One OddsPapi request: BetMGM NBA odds now, keyed by (home nickname, away nickname)."""
    ids = json.load(open(os.path.join(HERE, "nba_team_ids.json")))
    board = {}
    for fx in odds_api("odds-by-tournaments", bookmaker="betmgm", tournamentIds=132):
        h, a = ids.get(str(fx["participant1Id"])), ids.get(str(fx["participant2Id"]))
        if h and a: board[(nick(h), nick(a))] = fx
    return board

# ---------------------------------------------------------------- ESPN: games, stars, injuries
def todays_games():
    day = datetime.now(MT).strftime("%Y%m%d")
    games = []
    for e in get_json(f"{ESPN}/scoreboard?dates={day}")["events"]:
        c = e["competitions"][0]["competitors"]
        home = next(x for x in c if x["homeAway"] == "home"); away = next(x for x in c if x["homeAway"] == "away")
        games.append({"start": e["date"], "state": e["status"]["type"]["state"],
                      "home": (home["team"]["id"], home["team"]["displayName"]), "away": (away["team"]["id"], away["team"]["displayName"])})
    return games

def team_stars(team_id):
    """Top-2 scorers over the team's last 10 finished games, kept only if 18+ ppg. {athlete id: (name, ppg)}"""
    ev = get_json(f"{ESPN}/teams/{team_id}/schedule")["events"]
    done = [e["id"] for e in ev if e["competitions"][0]["status"]["type"]["completed"]][-10:]
    pts = {}
    for gid in done:
        try: s = get_json(f"{ESPN}/summary?event={gid}")
        except Exception: continue
        for t in s.get("boxscore", {}).get("players", []):
            if t["team"]["id"] != str(team_id): continue
            for a in t["statistics"][0]["athletes"]:
                st = a.get("stats") or []
                try: mn, p = int(st[0]), int(st[1])
                except Exception: continue
                if mn > 0: pts.setdefault(a["athlete"]["id"], [a["athlete"]["displayName"], []])[1].append(p)
        time.sleep(0.3)
    avg = {pid: (nm, sum(v) / len(v)) for pid, (nm, v) in pts.items()}
    top2 = sorted(avg, key=lambda p: -avg[p][1])[:2]
    return {pid: (avg[pid][0], round(avg[pid][1], 1)) for pid in top2 if avg[pid][1] >= 18}

def injury_statuses():
    """{athlete id: (status, team id, name, short comment)} from ESPN's league-wide injury feed."""
    out = {}
    for t in get_json(f"{ESPN}/injuries")["injuries"]:
        for i in t["injuries"]:
            a = i["athlete"]; tid = a.get("team", {}).get("id") or t.get("id")
            aid = re.search(r"/id/(\d+)", json.dumps(a.get("links", [])))
            aid = aid.group(1) if aid else str(i.get("id"))
            out[aid] = (i["status"], str(tid), a["displayName"], i.get("shortComment", ""))
    return out

# ---------------------------------------------------------------- the watcher
LOG = os.path.join(HERE, "injury_alerts_log.csv")
def log(row):
    new = not os.path.exists(LOG)
    with open(LOG, "a", newline="") as f:
        w = csv.DictWriter(f, fieldnames=list(row)); new and w.writeheader(); w.writerow(row)

def setup_day(day):
    """Today's games, each team's stars, and BetMGM's opening lines (1 OddsPapi request), cached per day."""
    games = [g for g in todays_games() if g["state"] == "pre"]
    stars = {}
    print(f"{len(games)} games left today. Finding each team's stars (takes a minute)...")
    for g in games:
        for side in ("home", "away"):
            tid, name = g[side]
            for pid, (nm, ppg) in team_stars(tid).items(): stars[pid] = (nm, ppg, tid, name)
    try:
        if not games: raise RuntimeError("no games left today, skipped")
        board0 = betmgm_board(); print(f"BetMGM opening snapshot for {len(board0)} games (1 OddsPapi request).")
        board0 = {"|".join(k): v for k, v in board0.items()}
    except Exception as e:
        board0 = {}; print(f"Could not read BetMGM lines ({e}); alerts will fire without the old-number check.")
    print("Stars watched: " + ", ".join(f"{v[0]} ({v[1]} ppg)" for v in stars.values()))
    return {"day": day, "games": games, "stars": stars, "board0": board0}

def watch(poll=20, max_hours=None, state_dir=None, start_hour=9):
    """Runs until max_hours (or forever). Active from start_hour MT until the last tip; sleeps otherwise.
    With state_dir, the day setup and the last injury list survive restarts (GitHub runs restart every ~6 h)."""
    global LOG
    deadline = time.time() + max_hours * 3600 if max_hours else None
    if state_dir:
        os.makedirs(state_dir, exist_ok=True); LOG = os.path.join(state_dir, "injury_alerts_log.csv")
    def load(name):
        try: return json.load(open(os.path.join(state_dir, name))) if state_dir else None
        except Exception: return None
    def save(name, obj):
        if state_dir: json.dump(obj, open(os.path.join(state_dir, name), "w"))
    day_state, seen = None, load("seen.json")
    while not deadline or time.time() < deadline:
        now_mt = datetime.now(MT); day = now_mt.strftime("%Y-%m-%d")
        if now_mt.hour < start_hour:
            time.sleep(300); continue
        if not day_state or day_state["day"] != day:
            cached = load(f"day_{day}.json")
            day_state = cached or setup_day(day); save(f"day_{day}.json", day_state)
            if not cached:
                push("EIQ injury watcher running", f"Watching {len(day_state['stars'])} stars in {len(day_state['games'])} games.", priority="min", tags="eyes")
                announced = True
        games = day_state["games"]
        last_tip = max((datetime.fromisoformat(g["start"].replace("Z", "+00:00")) for g in games), default=None)
        if not last_tip or datetime.now(timezone.utc) >= last_tip:
            time.sleep(300); continue
        try: now = injury_statuses()
        except Exception as e: print(f"feed error: {e}"); time.sleep(poll); continue
        if seen is None: seen = now   # first look: already-known OUT stars are priced in, ignore them
        game_of = {}
        for g in games: game_of[g["home"][0]] = g; game_of[g["away"][0]] = g
        stars = day_state["stars"]
        board0 = {tuple(k.split("|")): v for k, v in day_state["board0"].items()}
        for pid, (status, tid, nm, note) in now.items():
            old = seen.get(pid, ["(not listed)"])[0]
            if status != "Out" or old == "Out" or pid not in stars: continue
            g = game_of.get(stars[pid][2])
            if not g or datetime.fromisoformat(g["start"].replace("Z", "+00:00")) <= datetime.now(timezone.utc): continue
            star_home = g["home"][0] == stars[pid][2]
            bet_team = g["away"][1] if star_home else g["home"][1]
            alert_star_out(nm, stars[pid][1], stars[pid][3], bet_team, star_home, g, board0, note)
        seen = {k: list(v) for k, v in now.items()}; save("seen.json", seen)
        time.sleep(poll)
    print("Time limit reached; stopping so the next run can take over.")

def alert_star_out(star, ppg, star_team, bet_team, star_home, g, board0, note):
    key = (nick(g["home"][1]), nick(g["away"][1]))
    t_news = datetime.now(MT)
    old = main_line(betmgm_spreads(board0[key])) if key in board0 else None
    fx = {}
    try: fx = betmgm_board().get(key, {}); now = main_line(betmgm_spreads(fx))
    except Exception as e: now = None; print(f"BetMGM lookup failed: {e}")
    fid = fx.get("fixtureId") or (board0.get(key) or {}).get("fixtureId", "")
    side = 2 if star_home else 1           # we bet the OTHER team: away (index 2) if the star is home
    def fmt(s):
        if not s: return None
        line = -s[0] if side == 2 else s[0]
        return f"{bet_team.split()[-1]} {line:+g} {american(s[side])}"
    link = betmgm_link(now[side + 2]) if now else None
    tip = datetime.fromisoformat(g["start"].replace("Z", "+00:00")).astimezone(MT).strftime("%-I:%M %p MT")
    moved = old and now and old[0] != now[0]
    unclear = re.search(r"questionable|probable|doubtful|game-time|uncertain", note, re.I)
    if unclear:
        verdict = f"UNCLEAR: ESPN says OUT but its note says otherwise. Check news before betting. BetMGM now {fmt(now)}."
    elif moved:
        verdict = f"SKIP: BetMGM already moved ({fmt(old)} this morning, now {fmt(now)})."
    elif now:
        verdict = f"BET $10-25 now if the slip still shows {fmt(now)}" + (" (same as this morning)." if old else ".")
    else:
        verdict = "Could not read BetMGM's line. Check the app: bet only if the line has not moved."
    push(f"STAR OUT: {star} ({star_team})", f"{star} ({ppg} ppg) ruled OUT. Bet {bet_team} spread at BetMGM. {verdict} Tip {tip}. {note}"[:900],
         url=link or "https://sports.mo.betmgm.com/en/sports/basketball-7/betting/usa-9/nba-6004",
         url_label="Open BetMGM slip" if link else "Open BetMGM NBA", priority="urgent", tags="rotating_light")
    kind = "UNCLEAR" if unclear else "SKIP" if moved else "BET" if now else "NO_LINE"
    log({"alert_mt": t_news.strftime("%Y-%m-%d %H:%M:%S"), "star": star, "ppg": ppg, "star_team": star_team, "bet_team": bet_team,
         "betmgm_morning": fmt(old), "betmgm_at_alert": fmt(now), "moved": bool(moved), "tip_utc": g["start"], "espn_note": note,
         "verdict": kind, "fixture_id": fid, "home": g["home"][1], "away": g["away"][1], "bet_side": "away" if side == 2 else "home",
         "bet_line": (-now[0] if side == 2 else now[0]) if now else "", "bet_price": now[side] if now else "",
         "morning_line": (-old[0] if side == 2 else old[0]) if old else "", "morning_price": old[side] if old else ""})

# ---------------------------------------------------------------- test
def test():
    s = json.load(open(os.path.join(HERE, "samples", "betmgm_test_link.json")))
    push("EIQ test alert", f"Test only, do not bet. Tap to check that BetMGM opens with {s['what']} on the slip.",
         url=betmgm_link(s["betslip"]), url_label="Open BetMGM slip", priority="default", tags="test_tube")

if __name__ == "__main__":
    cmd = sys.argv[1] if len(sys.argv) > 1 else "test"
    if cmd == "test": test()
    elif cmd == "watch":
        import argparse
        ap = argparse.ArgumentParser(); ap.add_argument("cmd"); ap.add_argument("--max-hours", type=float)
        ap.add_argument("--state-dir"); ap.add_argument("--poll", type=int, default=20); ap.add_argument("--start-hour", type=int, default=9)
        a = ap.parse_args(); watch(poll=a.poll, max_hours=a.max_hours, state_dir=a.state_dir, start_hour=a.start_hour)
    else: print(__doc__)
