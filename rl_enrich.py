"""Rank and creator enrichment for the Rocket League stats logger.

- Own rank: parsed from the game's Launch.log (read-only). Each queue writes
  "Matchmaking: Post-divide PartyLeaderMMR: <mu>" and "PartyLeaderTier=(<n>)", followed by
  "Matchmaking: StartMatchmaking at <local time> ... for playlists <id>".
- Opponent rank: best-effort lookup on Rocket League Tracker (cached, background thread).
- Creator flag: conservative check whether an opponent's exact name belongs to a known
  Rocket League YouTube/Twitch creator (curated list + public channel lookups, cached).

All network work runs on one background worker thread; the Stats API loop only enqueues.
"""
import json, os, re, time, threading, queue, urllib.request, urllib.parse, urllib.error
import datetime
import rl_config

UA = "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0 Safari/537.36"
HTTP_TIMEOUT = 8

LAUNCH_LOG = rl_config.LAUNCH_LOG

ROMAN = {1: "I", 2: "II", 3: "III"}
PLAYLISTS = {1: "Casual Duel", 2: "Casual Doubles", 3: "Casual Standard", 4: "Chaos",
             10: "Ranked Duel", 11: "Ranked Doubles", 13: "Ranked Standard", 27: "Hoops",
             28: "Rumble", 29: "Dropshot", 30: "Snow Day", 34: "Tournament"}

def tier_name(tier):
    if tier is None:
        return "unknown"
    try:
        tier = int(tier)
    except (TypeError, ValueError):
        return "unknown"
    if tier <= 0:
        return "Unranked"
    if tier >= 22:
        return "Supersonic Legend"
    names = ["Bronze", "Silver", "Gold", "Platinum", "Diamond", "Champion", "Grand Champion"]
    return f"{names[(tier - 1) // 3]} {ROMAN[(tier - 1) % 3 + 1]}"

def playlist_name(pid):
    try:
        pid = int(pid)
    except (TypeError, ValueError):
        return None
    return PLAYLISTS.get(pid, f"Playlist {pid}")

# ------------------------------------------------------------------ own rank from Launch.log
_TS = r"^\[(\d+(?:\.\d+)?)\] "
_RE_TIER = re.compile(_TS + r"Matchmaking: PartyLeaderTier=\((\d+)\)")
_RE_MMR = re.compile(_TS + r"Matchmaking: Post-divide PartyLeaderMMR: ([\d.]+)")
_RE_START = re.compile(_TS + r"Matchmaking: StartMatchmaking at (\d{4}-\d\d-\d\d \d\d:\d\d:\d\d) .*?for playlists ([\d, ]+)")

def parse_launch_log(path=LAUNCH_LOG):
    """Return queue entries [{time, tier, tier_name, mmr, playlists, playlist}], oldest first."""
    try:
        with open(path, "r", errors="replace") as f:
            lines = f.readlines()
    except OSError:
        return []
    out, tier, mmr = [], None, None
    for ln in lines:
        if "Matchmaking:" not in ln:
            continue
        m = _RE_MMR.match(ln)
        if m:
            mmr = float(m.group(2)); continue
        m = _RE_TIER.match(ln)
        if m:
            tier = int(m.group(2)); continue
        m = _RE_START.match(ln)
        if m:
            try:
                t = datetime.datetime.strptime(m.group(2), "%Y-%m-%d %H:%M:%S").astimezone()
            except ValueError:
                continue
            pls = [int(x) for x in re.findall(r"\d+", m.group(3))]
            out.append({"time": t, "tier": tier, "tier_name": tier_name(tier), "mmr": mmr,
                        "playlists": pls, "playlist": playlist_name(pls[0]) if pls else None})
            tier, mmr = None, None
    return out

def own_rank_at(when, entries=None, max_age_min=45):
    """Queue entry for the match that started at 'when' (aware datetime): the latest queue
    that started before it (within max_age_min). Adds 'change' vs the previous queue in the same playlist."""
    entries = parse_launch_log() if entries is None else entries
    cand = [e for e in entries if e["time"] <= when + datetime.timedelta(seconds=90)
            and when - e["time"] <= datetime.timedelta(minutes=max_age_min)]
    if not cand:
        return None
    cur = dict(cand[-1])
    prev = [e for e in entries if e["time"] < cur["time"] and e["playlists"] == cur["playlists"]]
    cur["change"] = None
    if prev:
        p = prev[-1]
        ch = {}
        if p["tier"] is not None and cur["tier"] is not None and p["tier"] != cur["tier"]:
            ch["tier"] = f"{p['tier_name']} -> {cur['tier_name']}"
            ch["promoted"] = cur["tier"] > p["tier"]
        if p["mmr"] is not None and cur["mmr"] is not None:
            ch["mmr_delta"] = round(cur["mmr"] - p["mmr"], 4)
        cur["change"] = ch or None
        cur["prev"] = {"tier": p["tier"], "tier_name": p["tier_name"], "mmr": p["mmr"]}
    cur["time"] = cur["time"].isoformat(timespec="seconds")
    return cur

# ------------------------------------------------------------------ small JSON cache
class Cache:
    def __init__(self, path):
        self.path = path
        self.lock = threading.Lock()
        try:
            with open(path) as f:
                self.data = json.load(f)
        except (OSError, ValueError):
            self.data = {}
    def get(self, key, max_age=None):
        with self.lock:
            v = self.data.get(key)
        if v is None:
            return None
        if max_age is not None and time.time() - v.get("_ts", 0) > max_age:
            return None
        return v
    def put(self, key, value):
        value = dict(value); value["_ts"] = time.time()
        with self.lock:
            self.data[key] = value
            tmp = self.path + ".tmp"
            try:
                with open(tmp, "w") as f:
                    json.dump(self.data, f, ensure_ascii=False, indent=1)
                os.replace(tmp, self.path)
            except OSError:
                pass

def http(url, data=None, headers=None, timeout=HTTP_TIMEOUT):
    h = {"User-Agent": UA, "Accept-Language": "en"}
    h.update(headers or {})
    req = urllib.request.Request(url, data=data, headers=h)
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            return r.status, r.read(3_000_000).decode("utf-8", "replace")
    except urllib.error.HTTPError as e:
        try:
            body = e.read(200_000).decode("utf-8", "replace")
        except Exception:
            body = ""
        return e.code, body
    except Exception as e:
        return None, repr(e)

# ------------------------------------------------------------------ opponent rank (tracker)
TRACKER_PLATFORM = {"Steam": "steam", "Epic": "epic", "PS4": "psn", "PS5": "psn", "XboxOne": "xbl",
                    "Xbox": "xbl", "Switch": "switch", "Switch2": "switch"}
PLAYLIST_SEGMENT = {10: "Ranked Duel 1v1", 11: "Ranked Doubles 2v2", 13: "Ranked Standard 3v3"}

def split_id(primary_id):
    if not primary_id:
        return None, None
    parts = primary_id.split("|")
    return (parts[0], parts[1]) if len(parts) >= 2 else (None, None)

def tracker_profile_url(primary_id, name=None):
    plat, pid = split_id(primary_id)
    tp = TRACKER_PLATFORM.get(plat)
    if not tp:
        return None
    ident = pid if tp == "steam" else (name or pid)
    return f"https://rocketleague.tracker.network/rocket-league/profile/{tp}/{urllib.parse.quote(ident)}/overview"

def lookup_opponent_rank(name, primary_id, playlist=10, cache=None):
    """Best effort. Returns dict(status, rank, mmr, source, note, url). Never raises."""
    key = f"{primary_id or ''}|{name}"
    if cache is not None:
        c = cache.get(key, max_age=6 * 3600)
        if c:
            return c
    plat, pid = split_id(primary_id)
    tp = TRACKER_PLATFORM.get(plat)
    res = {"status": "unknown", "rank": None, "mmr": None, "source": "rocketleague.tracker.network",
           "url": tracker_profile_url(primary_id, name), "note": None}
    if not tp:
        res["note"] = "no platform id"
    else:
        ident = pid if tp == "steam" else name
        api = f"https://api.tracker.gg/api/v2/rocket-league/standard/profile/{tp}/{urllib.parse.quote(ident)}"
        code, body = http(api, timeout=6)
        if code == 200:
            try:
                segs = json.loads(body)["data"]["segments"]
                want = PLAYLIST_SEGMENT.get(playlist)
                for s in segs:
                    if s.get("type") == "playlist" and (want is None or s.get("metadata", {}).get("name") == want):
                        st = s.get("stats", {})
                        res.update(status="ok", rank=(st.get("tier") or {}).get("metadata", {}).get("name"),
                                   mmr=(st.get("rating") or {}).get("value"),
                                   division=(st.get("division") or {}).get("metadata", {}).get("name"))
                        break
                if res["status"] != "ok":
                    res["note"] = "playlist not found in profile"
            except Exception as e:
                res["note"] = f"parse error {e!r}"
        elif code in (401, 403):
            res["note"] = f"tracker API blocked (HTTP {code}, Cloudflare); no public no-login source"
        elif code == 404:
            res["note"] = "profile not found on tracker"
        else:
            res["note"] = f"tracker API unavailable ({code or body[:80]})"
    if cache is not None:
        cache.put(key, res)
    return res

# ------------------------------------------------------------------ creator flag
# Well-known Rocket League creators / pros (distinctive names only). key = normalized name.
CURATED = {
    "squishymuffinz": ("SquishyMuffinz", "pro/YouTuber"), "jstn": ("JSTN", "pro"), "garrettg": ("GarrettG", "pro"),
    "lethamyr": ("Lethamyr", "YouTuber"), "amustycow": ("Amustycow", "YouTuber"), "musty": ("Musty", "YouTuber"),
    "rizzofuos": ("Rizzo", "creator"), "apparentlyjack": ("ApparentlyJack", "pro/creator"),
    "sunlesskhan": ("SunlessKhan", "YouTuber"), "fluump": ("Fluump", "YouTuber"), "waytonpilkin": ("Wayton Pilkin", "YouTuber"),
    "sizz": ("Sizz", "creator"), "kronovi": ("Kronovi", "pro/creator"), "scrubkilla": ("Scrub Killa", "pro/creator"),
    "fairypeak": ("Fairy Peak!", "pro"), "mawkzy": ("Mawkzy", "pro/creator"), "evample": ("Evample", "YouTuber"),
    "thanovic": ("Thanovic", "YouTuber"), "spookyluke": ("Spookyluke", "YouTuber"),
    "cjfj": ("CJFJ", "YouTuber"), "virge": ("Virge", "YouTuber"), "jonsandman": ("Jon Sandman", "YouTuber"),
    "forky": ("Forky", "YouTuber"), "turbopolsa": ("Turbopolsa", "pro"), "firstkiller": ("Firstkiller", "pro"),
    "monkeymoon": ("Monkey Moon", "pro"), "vatira": ("Vatira", "pro"), "sypical": ("Sypical", "pro"),
    "retals": ("Retals", "pro"),
}
MIN_AUDIENCE = 1000  # followers/subscribers needed for an exact-name channel to count as a creator
RL_WORDS = re.compile(r"rocket\s*league|\brlcs\b", re.I)

def norm_name(s):
    return re.sub(r"[^a-z0-9]", "", (s or "").lower())

def _count(text):
    """'1.43M subscribers' / '27.8K followers' / '2 subscribers' -> int or None"""
    if not text:
        return None
    m = re.search(r"(\d+(?:[.,]\d+)?)\s*([KMB]?)", text.replace(",", ""))
    if not m:
        return None
    try:
        v = float(m.group(1).replace(",", "."))
    except ValueError:
        return None
    return int(v * {"K": 1e3, "M": 1e6, "B": 1e9, "": 1}[m.group(2).upper()])

def twitch_lookup(name):
    login = name.lower()
    if not re.fullmatch(r"[a-z0-9_]{3,25}", login):
        return {"checked": False, "note": "name is not a valid Twitch login"}
    q = ('{ user(login: "%s") { login displayName description followers { totalCount } '
         'lastBroadcast { game { name } } } }' % login)
    code, body = http("https://gql.twitch.tv/gql", data=json.dumps({"query": q}).encode(),
                      headers={"Client-Id": "kimne78kx3ncx6brgo4mv6wki5h1ko", "Content-Type": "application/json"})
    if code != 200:
        return {"checked": False, "note": f"twitch lookup failed ({code})"}
    try:
        u = json.loads(body)["data"]["user"]
    except Exception:
        return {"checked": False, "note": "twitch parse error"}
    if not u:
        return {"checked": True, "exists": False}
    game = ((u.get("lastBroadcast") or {}).get("game") or {}).get("name")
    desc = u.get("description") or ""
    return {"checked": True, "exists": True, "url": f"https://www.twitch.tv/{u['login']}",
            "display": u.get("displayName"), "followers": (u.get("followers") or {}).get("totalCount"),
            "last_game": game, "rl": bool(game == "Rocket League" or RL_WORDS.search(desc))}

def youtube_lookup(name):
    url = ("https://www.youtube.com/results?search_query=" + urllib.parse.quote(name) + "&sp=EgIQAg%253D%253D")
    code, body = http(url)
    if code != 200:
        return {"checked": False, "note": f"youtube search failed ({code})"}
    m = re.search(r"ytInitialData\s*=\s*", body)
    if not m:
        return {"checked": False, "note": "youtube parse error"}
    try:
        data = json.JSONDecoder().raw_decode(body[m.end():])[0]
    except ValueError:
        return {"checked": False, "note": "youtube parse error"}
    found = []
    target = norm_name(name)
    def txt(c, k):
        v = c.get(k) or {}
        return v.get("simpleText") or "".join(x.get("text", "") for x in v.get("runs", []))
    def walk(o):
        if isinstance(o, dict):
            c = o.get("channelRenderer")
            if c:
                title = txt(c, "title"); handle = txt(c, "subscriberCountText")
                base = c.get("navigationEndpoint", {}).get("browseEndpoint", {}).get("canonicalBaseUrl") or ""
                h = handle if handle.startswith("@") else base.lstrip("/")
                if norm_name(title) == target or norm_name(h.lstrip("@")) == target:
                    found.append({"title": title, "handle": h, "subscribers": _count(txt(c, "videoCountText")),
                                  "subscribers_text": txt(c, "videoCountText"),
                                  "description": txt(c, "descriptionSnippet"),
                                  "url": "https://www.youtube.com" + (base or "/channel/" + c.get("channelId", ""))})
            for v in o.values():
                walk(v)
        elif isinstance(o, list):
            for v in o:
                walk(v)
    walk(data)
    return {"checked": True, "exact_matches": found}

def lookup_creator(name, cache=None):
    """Conservative: flag only curated names or an exact-name channel with >= MIN_AUDIENCE and Rocket League evidence."""
    if cache is not None:
        c = cache.get(name, max_age=30 * 86400)
        if c:
            return c
    res = {"name": name, "flag": False, "evidence": [], "notes": []}
    cur = CURATED.get(norm_name(name))
    if cur:
        res["flag"] = True
        res["evidence"].append(f"curated list: {cur[0]} ({cur[1]})")
    if len(norm_name(name)) >= 4:
        tw = twitch_lookup(name)
        if tw.get("exists"):
            res["twitch"] = tw
            if (tw.get("followers") or 0) >= MIN_AUDIENCE and tw.get("rl"):
                res["flag"] = True
                res["evidence"].append(f"Twitch {tw['url']} ({tw.get('followers')} followers, "
                                       f"last game {tw.get('last_game') or 'n/a'})")
        elif not tw.get("checked"):
            res["notes"].append(tw.get("note"))
        yt = youtube_lookup(name)
        if yt.get("checked"):
            res["youtube_exact"] = yt["exact_matches"]
            for ch in yt["exact_matches"]:
                if (ch.get("subscribers") or 0) >= MIN_AUDIENCE and RL_WORDS.search(ch.get("description") or ""):
                    res["flag"] = True
                    res["evidence"].append(f"YouTube {ch['url']} ({ch.get('subscribers_text')}, Rocket League in description)")
        else:
            res["notes"].append(yt.get("note"))
    else:
        res["notes"].append("name too short for channel lookup")
    if cache is not None and not any(("failed" in (n or "")) or ("error" in (n or "")) for n in res["notes"]):
        cache.put(name, res)
    return res

# ------------------------------------------------------------------ background worker
class Enricher:
    """Single daemon worker; submit() never blocks."""
    def __init__(self, out_dir, on_result=None, log=None):
        self.rank_cache = Cache(os.path.join(out_dir, "opponent_rank_cache.json"))
        self.creator_cache = Cache(os.path.join(out_dir, "creator_cache.json"))
        self.q = queue.Queue()
        self.on_result = on_result
        self.log = log or (lambda m: None)
        self.seen = set()
        threading.Thread(target=self._run, daemon=True, name="rl-enrich").start()

    def submit(self, match_key, name, primary_id, playlist=None):
        k = (match_key, name)
        if k in self.seen:
            return
        self.seen.add(k)
        self.q.put((match_key, name, primary_id, playlist))

    def _run(self):
        while True:
            match_key, name, primary_id, playlist = self.q.get()
            result = {"name": name, "primary_id": primary_id}
            try:
                result["rank"] = lookup_opponent_rank(name, primary_id, playlist or 10, self.rank_cache)
            except Exception as e:
                result["rank"] = {"status": "unknown", "note": repr(e)}
            try:
                result["creator"] = lookup_creator(name, self.creator_cache)
            except Exception as e:
                result["creator"] = {"flag": False, "evidence": [], "notes": [repr(e)]}
            try:
                if self.on_result:
                    self.on_result(match_key, name, result)
            except Exception as e:
                self.log(f"enrich callback error: {e!r}")
            finally:
                self.q.task_done()
