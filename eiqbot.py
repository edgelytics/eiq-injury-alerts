"""EIQ phone alert bot (Dec 14, 2026; Joseph: "a bot that sends the alerts and opens up the exact bet on phone").
Alerts only. It never places a bet.

Phone push: ntfy (free app for iPhone/Android, no account). Each alert has a "Open BetMGM slip" button.
BetMGM links come from OddsPapi's `betslip` field (exact outcome, pre-loaded on the slip). Fliff links only open the game page.

Setup (environment variables or a config.json next to this file):
  NTFY_TOPIC        your private topic name (long and random; anyone who knows it can read your alerts)
  ODDSPAPI_API_KEY  only needed for the injury watcher's BetMGM line lookups
  BETMGM_STATE      two-letter state for BetMGM links (default "mo")

Commands (Dec 19: the watcher now reads ESPN injuries, the NBA PDF, RotoWire on Bluesky and ESPN headlines every 5 s; see news.py):
  python3 eiqbot.py test            send a test alert with a real BetMGM slip link (no API requests used)
  python3 eiqbot.py watch           injury watcher: polls ESPN's free injury feed every 20 s and pushes an alert when a
                                    player averaging 20+ minutes (3+ of his team's last 5 games) on a team playing today flips to OUT.
                                    Stake $25 if he is a STAR (top-2 scorer, 18+ ppg over the last 10), else $10 (rule widened Dec 16).
                                    OddsPapi use: 1 request a day (BetMGM morning lines = the "old number") + 1 per STAR alert.
Rule (results/injury_news/README.md, widened Dec 16): bet the OTHER team's spread at BetMGM within ~1 minute, only if BetMGM
still shows the old number. Caveat: ESPN's feed is not the fastest news source, so many alerts may arrive after BetMGM moved.
The watcher logs every alert with both BetMGM lines so we can measure that."""
import json, os, sys, time, csv, re, urllib.request, urllib.parse
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import news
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

def team_players(team_id):
    """Players to watch (Dec 16 wider rule): played 3+ of the team's last 5 games averaging 20+ minutes in them.
    STAR = top-2 scorer over the last 10 games with 18+ ppg. {athlete id: (name, ppg, is_star)}"""
    ev = get_json(f"{ESPN}/teams/{team_id}/schedule")["events"]
    done = [e["id"] for e in ev if e["competitions"][0]["status"]["type"]["completed"]][-10:]
    games = []   # per game: {pid: (name, min, pts)}
    for gid in done:
        g = {}
        try: s = get_json(f"{ESPN}/summary?event={gid}")
        except Exception: games.append(g); continue
        for t in s.get("boxscore", {}).get("players", []):
            if t["team"]["id"] != str(team_id): continue
            for a in t["statistics"][0]["athletes"]:
                st = a.get("stats") or []
                try: mn, p = int(st[0]), int(st[1])
                except Exception: continue
                if mn > 0: g[a["athlete"]["id"]] = (a["athlete"]["displayName"], mn, p)
        games.append(g); time.sleep(0.3)
    ppg = {}
    for g in games:
        for pid, (nm, mn, p) in g.items(): ppg.setdefault(pid, [nm, []])[1].append(p)
    ppg = {pid: (nm, sum(v) / len(v)) for pid, (nm, v) in ppg.items()}
    top2 = sorted(ppg, key=lambda p: -ppg[p][1])[:2]
    try: roster = {a["id"] for a in get_json(f"{ESPN}/teams/{team_id}/roster")["athletes"]}   # drop traded players (Dec 20 fix)
    except Exception: roster = None
    out = {}
    for pid, (nm, avg) in ppg.items():
        if roster is not None and pid not in roster: continue
        last5 = [g[pid][1] for g in games[-5:] if pid in g]
        star = pid in top2 and avg >= 18
        if star or (len(last5) >= 3 and sum(last5) / len(last5) >= 20):
            out[pid] = (nm, round(avg, 1), star)
    return out

def injury_statuses():
    """{athlete id: (status, team id, name, short comment)} from ESPN's league-wide injury feed."""
    out = {}
    for t in get_json(f"{ESPN}/injuries")["injuries"]:
        for i in t["injuries"]:
            a = i["athlete"]; tid = a.get("team", {}).get("id") or t.get("id")
            aid = re.search(r"/id/(\d+)", json.dumps(a.get("links", [])))
            aid = aid.group(1) if aid else str(i.get("id"))
            why = (i.get("details") or {}).get("type") or "?"   # e.g. Knee, Illness, Rest, Personal (rest OUTs alert too, Dec 16)
            out[aid] = (i["status"], str(tid), a["displayName"], f"[{why}] " + i.get("shortComment", ""))
    return out

# ---------------------------------------------------------------- the watcher
LOG = os.path.join(HERE, "injury_alerts_log.csv")
NEWS_LOG = os.path.join(HERE, "news_sources_log.csv")
def log(row, path=None):
    """Append a row; if the file has an older header (fewer columns), rewrite it with the new columns."""
    path = path or LOG
    old_rows, keys = [], list(row)
    if os.path.exists(path):
        with open(path, newline="") as f:
            rd = csv.DictReader(f); hdr = rd.fieldnames or []
            if any(k not in hdr for k in row): old_rows = list(rd)
            keys = hdr + [k for k in row if k not in hdr]
    if old_rows:
        with open(path, "w", newline="") as f:
            w = csv.DictWriter(f, fieldnames=keys); w.writeheader(); w.writerows(old_rows)
    new = not os.path.exists(path)
    with open(path, "a", newline="") as f:
        w = csv.DictWriter(f, fieldnames=keys, extrasaction="ignore"); new and w.writeheader(); w.writerow(row)

def latest_pdf_outs(hours=14):
    """Names listed OUT in the newest NBA PDF of the last `hours` (the day's starting point; already-known OUTs never alert)."""
    t = news.slot_of(datetime.now(timezone.utc))
    for k in range(hours * 4):
        s = t - timedelta(minutes=15 * k)
        try: b = news.get(news.slot_url(s))
        except Exception: continue
        return {n for n, v in news.parse_pdf(b).items() if v[0] == "Out"}, s
    return set(), None

def setup_day(day):
    """Today's games, each team's 20+ minute players, BetMGM's opening lines (1 OddsPapi request), and who is already OUT."""
    games = [g for g in todays_games() if g["state"] == "pre"]
    stars = {}
    print(f"{len(games)} games left today. Finding each team's 20+ minute players (takes a minute)...")
    for g in games:
        for side in ("home", "away"):
            tid, name = g[side]
            for pid, (nm, ppg, star) in team_players(tid).items(): stars[pid] = (nm, ppg, tid, name, star)
    try:
        if not games: raise RuntimeError("no games left today, skipped")
        board0 = betmgm_board(); print(f"BetMGM opening snapshot for {len(board0)} games (1 OddsPapi request).")
        board0 = {"|".join(k): v for k, v in board0.items()}
    except Exception as e:
        board0 = {}; print(f"Could not read BetMGM lines ({e}); alerts will fire without the old-number check.")
    base = set()
    try: base |= {news.norm(v[2]) for v in injury_statuses().values() if v[0] == "Out"}
    except Exception as e: print(f"ESPN injuries unavailable at setup: {e}")
    try:
        p, slot = latest_pdf_outs(); base |= p; print(f"NBA PDF baseline: {len(p)} OUT in the {slot} report.")
    except Exception as e: print(f"NBA PDF unavailable at setup: {e}")
    print(f"Watching {len(stars)} players; stars: " + ", ".join(f"{v[0]} ({v[1]} ppg)" for v in stars.values() if v[4]))
    return {"day": day, "games": games, "players": stars, "board0": board0, "baseline_out": sorted(base),
            "since": datetime.now(timezone.utc).isoformat(), "alerted": {}}

def watch(poll=5, max_hours=None, state_dir=None, start_hour=9):
    """Runs until max_hours (or forever). Active from start_hour MT until the last tip; sleeps otherwise.
    Every `poll` seconds it reads all sources (ESPN injury list, NBA PDF, RotoWire on Bluesky, ESPN headlines).
    The FIRST source to say a watched player is OUT fires the alert; later sources are logged as confirmations.
    With state_dir, the day setup survives restarts (GitHub runs restart every ~6 h)."""
    global LOG, NEWS_LOG
    deadline = time.time() + max_hours * 3600 if max_hours else None
    if state_dir:
        os.makedirs(state_dir, exist_ok=True)
        LOG = os.path.join(state_dir, "injury_alerts_log.csv"); NEWS_LOG = os.path.join(state_dir, "news_sources_log.csv")
    def load(name):
        try: return json.load(open(os.path.join(state_dir, name))) if state_dir else None
        except Exception: return None
    def save(name, obj):
        if state_dir: json.dump(obj, open(os.path.join(state_dir, name), "w"))
    pdf, sky, espn_news = news.NbaPdf(), news.Bluesky(), news.EspnNews()
    day_state, last_espn, errors = None, 0, {}
    while not deadline or time.time() < deadline:
        loop_start = time.time()
        now_mt = datetime.now(MT); day = now_mt.strftime("%Y-%m-%d")
        if now_mt.hour < start_hour:
            time.sleep(300); continue
        if not day_state or day_state["day"] != day:
            cached = load(f"day_{day}.json")
            if cached and "baseline_out" not in cached: cached = None   # file from the ESPN-only version
            day_state = cached or setup_day(day); save(f"day_{day}.json", day_state)
            if not cached:
                push("EIQ injury watcher running", f"Watching {len(day_state['players'])} players ({sum(1 for v in day_state['players'].values() if v[4])} stars) in {len(day_state['games'])} games. Sources: ESPN injuries, NBA PDF, RotoWire (Bluesky), ESPN news, every {poll} s.", priority="min", tags="eyes")
        games = day_state["games"]
        last_tip = max((datetime.fromisoformat(g["start"].replace("Z", "+00:00")) for g in games), default=None)
        if not last_tip or datetime.now(timezone.utc) >= last_tip:
            time.sleep(300); continue
        players = day_state["players"]
        by_name = {news.norm(v[0]): pid for pid, v in players.items()}
        lasts = {}
        for n in by_name: lasts.setdefault(n.split()[-1], []).append(n)
        by_last = {k: v for k, v in lasts.items() if len(v) == 1}   # skip last names shared by two watched players
        items = []
        def run(label, fn):
            try: items.extend(fn()); errors.pop(label, None)
            except Exception as e:
                errors[label] = errors.get(label, 0) + 1
                if errors[label] in (1, 20, 200): print(f"{label} error x{errors[label]}: {e}")
        if time.time() - last_espn >= 10:   # ESPN's lists change slowly; every 10 s is plenty
            last_espn = time.time()
            run("ESPN injuries", lambda: [{"name": news.norm(nm), "status": st, "source": "ESPN injuries", "text": note, "posted": "", "team_id": tid}
                                          for st, tid, nm, note in injury_statuses().values()])
            run("ESPN news", lambda: espn_news.poll(by_last))
        run("NBA PDF", pdf.poll)
        run("Bluesky", sky.poll)
        base, alerted, since = set(day_state["baseline_out"]), day_state["alerted"], day_state["since"]
        changed = False
        for it in items:
            n = it["name"]
            if it["status"] != "Out" or n not in by_name or n in base: continue
            if it["posted"] and it["source"] != "ESPN injuries" and not it["source"].startswith("NBA PDF"):
                try:   # a post from before today's start is old news (already priced in)
                    if datetime.fromisoformat(it["posted"].replace("Z", "+00:00")) < datetime.fromisoformat(since): continue
                except ValueError: pass
            pid = by_name[n]; seen_now = datetime.now(MT).strftime("%Y-%m-%d %H:%M:%S")
            # Dec 20 fixes: the news must be about this player's team and today's game
            if it.get("team_id") and str(it["team_id"]) != str(players[pid][2]): continue
            if it.get("team") and news.nick(it["team"]) != news.nick(players[pid][3]): continue
            if it.get("game_date") and it["game_date"] != datetime.now(news.ET).strftime("%m/%d/%Y"): continue
            if news.other_day(it["text"]): continue
            srcs = alerted.setdefault(n, {})
            src_key = "NBA PDF" if it["source"].startswith("NBA PDF") else it["source"]
            if src_key in srcs: continue
            srcs[src_key] = seen_now; changed = True
            first = len(srcs) == 1
            log({"seen_mt": seen_now, "player": players[pid][0], "source": it["source"], "posted": it["posted"], "first": first,
                 "text": it["text"][:200]}, NEWS_LOG)
            print(f"{seen_now} {'NEW' if first else 'confirm'}: {players[pid][0]} OUT via {it['source']}")
            if not first: continue
            g = next((g for g in games if players[pid][2] in (g["home"][0], g["away"][0])), None)
            if not g or datetime.fromisoformat(g["start"].replace("Z", "+00:00")) <= datetime.now(timezone.utc): continue
            star_home = g["home"][0] == players[pid][2]
            bet_team = g["away"][1] if star_home else g["home"][1]
            alert_star_out(players[pid][0], players[pid][1], players[pid][3], bet_team, star_home, g,
                           {tuple(k.split("|")): v for k, v in day_state["board0"].items()}, it["text"], is_star=players[pid][4],
                           source=it["source"], posted=it["posted"])
        if changed: save(f"day_{day}.json", day_state)
        time.sleep(max(0, poll - (time.time() - loop_start)))
    print("Time limit reached; stopping so the next run can take over.")

def alert_star_out(star, ppg, star_team, bet_team, star_home, g, board0, note, is_star=True, source="ESPN injuries", posted=""):
    """Push one alert. Stars ($25) get a fresh BetMGM lookup (1 OddsPapi request) to say BET or SKIP.
    Other 20+ minute players ($10) use the morning line only (0 requests): the slip link is that morning line, so if the
    price on the slip is worse than the morning price, BetMGM has already moved and you skip."""
    key = (nick(g["home"][1]), nick(g["away"][1]))
    t_news = datetime.now(MT)
    old = main_line(betmgm_spreads(board0[key])) if key in board0 else None
    fx, now = {}, None
    if is_star:
        try: fx = betmgm_board().get(key, {}); now = main_line(betmgm_spreads(fx))
        except Exception as e: print(f"BetMGM lookup failed: {e}")
    fid = fx.get("fixtureId") or (board0.get(key) or {}).get("fixtureId", "")
    side = 2 if star_home else 1           # we bet the OTHER team: away (index 2) if the player is home
    def fmt(s):
        if not s: return None
        line = -s[0] if side == 2 else s[0]
        return f"{bet_team.split()[-1]} {line:+g} {american(s[side])}"
    stake = 25 if is_star else 10
    use = now or old
    link = betmgm_link(use[side + 2]) if use else None
    tip = datetime.fromisoformat(g["start"].replace("Z", "+00:00")).astimezone(MT).strftime("%-I:%M %p MT")
    moved = bool(old and now and old[0] != now[0])
    unclear = re.search(r"questionable|probable|doubtful|game-time|uncertain", note, re.I)
    if unclear:
        verdict = f"UNCLEAR: {source} says OUT but its note says otherwise. Check news before betting. BetMGM {fmt(use)}."
    elif moved:
        verdict = f"SKIP: BetMGM already moved ({fmt(old)} this morning, now {fmt(now)})."
    elif now:
        verdict = f"BET ${stake} now if the slip still shows {fmt(now)}" + (" (same as this morning)." if old else ".")
    elif old:
        verdict = f"BET ${stake} now if the slip shows {fmt(old)} (this morning's price) or better. Worse price = BetMGM moved, skip."
    else:
        verdict = "Could not read BetMGM's line. Check the app: bet only if the line has not moved."
    who = "STAR OUT" if is_star else "OUT"
    push(f"{who}: {star} ({star_team})", f"{star} ({ppg} ppg) ruled OUT (first seen: {source}). Bet {bet_team} spread at BetMGM. {verdict} Tip {tip}. {note}"[:900],
         url=link or "https://sports.mo.betmgm.com/en/sports/basketball-7/betting/usa-9/nba-6004",
         url_label="Open BetMGM slip" if link else "Open BetMGM NBA", priority="urgent" if is_star else "high", tags="rotating_light")
    kind = "UNCLEAR" if unclear else "SKIP" if moved else "BET" if use else "NO_LINE"
    log({"alert_mt": t_news.strftime("%Y-%m-%d %H:%M:%S"), "star": star, "ppg": ppg, "star_team": star_team, "bet_team": bet_team,
         "betmgm_morning": fmt(old), "betmgm_at_alert": fmt(now), "moved": moved, "tip_utc": g["start"], "espn_note": note,
         "verdict": kind, "fixture_id": fid, "home": g["home"][1], "away": g["away"][1], "bet_side": "away" if side == 2 else "home",
         "bet_line": (-use[0] if side == 2 else use[0]) if use else "", "bet_price": use[side] if use else "",
         "morning_line": (-old[0] if side == 2 else old[0]) if old else "", "morning_price": old[side] if old else "",
         "tier": "STAR" if is_star else "20+ MIN", "stake": stake, "source": source, "source_posted": posted})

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
        ap.add_argument("--state-dir"); ap.add_argument("--poll", type=int, default=5); ap.add_argument("--start-hour", type=int, default=9)
        a = ap.parse_args(); watch(poll=a.poll, max_hours=a.max_hours, state_dir=a.state_dir, start_hour=a.start_hour)
    else: print(__doc__)
