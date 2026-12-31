"""Deterministic intent parsing and answers for the RL kiosk voice control.

Pure standard library. The Pi voice service feeds it a transcript (from Vosk)
and a snapshot of the data server and gets back an intent, a short answer to
show and speak, and an optional UI action for the kiosk.
"""
import difflib
import json
import re
import urllib.parse
import urllib.request


def hint():
    return ("Sorry, try: what's the score, how am I doing, last match, session record, "
            "my rank, who is <name>, my weaknesses, show live, rotate on, mute sounds, "
            "volume up, or test.")


# ---------------------------------------------------------------- text helpers
def normalize(text):
    t = (text or "").lower().replace("[unk]", " ")
    t = t.replace("\u2019", "'")
    t = re.sub(r"[^a-z0-9' ]+", " ", t)
    t = t.replace("'", "")
    return re.sub(r"\s+", " ", t).strip()


def _has(t, *phrases):
    return any(re.search(r"(^| )" + re.escape(p) + r"( |$)", t) for p in phrases)


def _fmt_num(x):
    try:
        return str(int(round(float(x))))
    except (TypeError, ValueError):
        return "?"


def _clock_words(sec):
    sec = max(0, int(round(float(sec or 0))))
    m, s = divmod(sec, 60)
    parts = []
    if m:
        parts.append(f"{m} minute{'s' if m != 1 else ''}")
    if s or not m:
        parts.append(f"{s} second{'s' if s != 1 else ''}")
    return " and ".join(parts)


def _plural(n, word):
    if n == 1:
        return f"{n} {word}"
    if word.endswith(("ch", "sh", "s", "x")):
        return f"{n} {word}es"
    return f"{n} {word}s"


# ---------------------------------------------------------------- data access
class DataSource:
    """Fetches JSON from the rl-companion data server."""

    def __init__(self, base_url, timeout=4.0):
        self.base = base_url.rstrip("/")
        self.timeout = timeout

    def get(self, path):
        req = urllib.request.Request(self.base + path, headers={"User-Agent": "rl-voice"})
        with urllib.request.urlopen(req, timeout=self.timeout) as r:
            return json.loads(r.read().decode("utf-8"))

    def snapshot(self):
        d = {}
        for key, path in (("state", "/state"), ("timeline", "/timeline"), ("playstyle", "/playstyle")):
            try:
                d[key] = self.get(path)
            except Exception as e:  # server down or endpoint missing
                d[key] = None
                d.setdefault("errors", []).append(f"{path}: {e}")
        return d


def _my_team(state):
    rt = (state or {}).get("realtime") or {}
    if rt.get("team") in (0, 1):
        return rt.get("team")
    players = (state or {}).get("players") or []
    names = {str(n).lower() for n in ((state or {}).get("me") or {}).get("names") or []}
    for p in players:
        if str(p.get("name", "")).lower() in names:
            return p.get("team")
    # Fallback: after a match ends the logger lists only me.
    if len(players) == 1:
        return players[0].get("team")
    return None


def _team_scores(state):
    teams = (state or {}).get("teams") or {}

    def sc(k):
        v = teams.get(str(k)) or {}
        return int(v.get("score") or 0)

    my = _my_team(state)
    if my is None:
        return None, sc(0), sc(1)
    return int(my), sc(my), sc(1 - int(my))


# ---------------------------------------------------------------- intent parsing
VIEW_WORDS = [
    ("replay3d", ["3d replay", "three d replay", "3 d replay", "replay 3d", "3d", "three d", "3 d"]),
    ("last", ["last match", "last game", "previous match", "previous game"]),
    ("live", ["live", "live view", "live tab"]),
    ("overview", ["overview"]),
    ("session", ["session stats", "session"]),
    ("replay", ["replay analysis", "replay"]),
    ("opps", ["opponents", "opponent list", "head to head"]),
    ("playstyle", ["playstyle", "play style"]),
]
SHOW_VERBS = ["show", "open", "go to", "switch to", "display", "view", "goto", "take me to", "bring up"]


def parse_intent(text, free_text=None):
    """Return (intent, slots). text is the grammar transcript, free_text the
    open-vocabulary transcript (used for player names)."""
    t = normalize(text)
    f = normalize(free_text) if free_text else t
    if not t and not f:
        return "unknown", {}
    if not t:
        t = f

    # UI actions first (they contain view words like "last match").
    if _has(t, "rotate", "rotation", "auto rotate", "slideshow"):
        if _has(t, "off", "stop", "disable", "pause"):
            return "rotate", {"on": False}
        if _has(t, "on", "start", "enable", "resume"):
            return "rotate", {"on": True}
        return "rotate", {"on": None}
    if _has(t, "volume", "louder", "quieter", "softer"):
        if _has(t, "up", "louder", "increase", "higher", "raise"):
            return "volume", {"dir": 1}
        if _has(t, "down", "quieter", "softer", "decrease", "lower", "reduce"):
            return "volume", {"dir": -1}
    raw = (text or "").lower()
    fr = (free_text or "").lower()
    # "unmute" is not in the small model's vocabulary. The grammar then hears
    # "[unk] mute ..." or, for "unmute voice", just "mute voice"; the free pass
    # tends to hear "new voice"/"you'd" for the missing "un".
    unmute_hint = bool(re.search(r"\[unk\]\s+mute", raw)) or (
        "mute voice" in raw and re.search(r"\b(new|knew|un|on mute|unmute)\b", fr) is not None
        and "mute voice" not in fr)
    if unmute_hint and "mute" in raw:
        target = "voice" if _has(t, "voice") else "sfx" if _has(t, "sound", "sounds") else "both"
        return "mute", {"target": target, "on": True}
    mute_words = ["mute", "unmute", "silence", "turn off", "turn on", "disable", "enable",
                  "sounds off", "sound off", "sounds on", "sound on", "voice off", "voice on"]
    if _has(t, *mute_words):
        on = _has(t, "unmute", "turn on", "enable", "sounds on", "sound on", "voice on")
        target = "both"
        if _has(t, "voice", "speech", "talking", "callouts", "callout", "call out"):
            target = "voice"
        elif _has(t, "sound", "sounds", "sfx", "effects", "effect"):
            target = "sfx"
        return "mute", {"target": target, "on": on}
    if any(_has(t, v) for v in SHOW_VERBS) or _has(t, "tab"):
        for view, words in VIEW_WORDS:
            if _has(t, *words):
                return "switch_view", {"view": view}
    if _has(t, "test", "testing", "mic test", "microphone test", "mic check", "can you hear me", "check the mic"):
        return "test", {}

    # Free pass sometimes hears "who is Kaiski" as "though his casey".
    if not normalize(text):
        m = re.match(r"^(?:though|who|do|to) (?:his|is|s) (.+)$", f)
        if m and len(m.group(1).split()) <= 3:
            return "who_is", {"name": "", "tail": m.group(1).strip()}

    who_re = (r"(?:who is|who s|whos|have i played|did i play|do i know|have we played)"
              r"(?: with| against)?(?: the)?\s+(.+)$")
    name = ""
    asked = False
    for cand in (f, t):
        m = re.search(who_re, cand)
        if m:
            asked = True
            n = re.sub(r"\b(before|yet|again|the player|player)\b", " ", m.group(1)).strip()
            if n and n not in ("winning", "leading", "that", "this", "it", "with", "against"):
                name = n
                break
    if name:
        return "who_is", {"name": name}
    if asked or _has(t, "who is", "have i played", "who s", "whos"):
        # Name not recognised: keep the tail of the free transcript for fuzzy matching.
        tail = ""
        m = re.search(r"(?:played|play|who is|who s|whos|know)(?: with| against)?\s+(.+)$", f)
        if m:
            tail = m.group(1).strip()
        return "who_is", {"name": "", "tail": tail}

    if _has(t, "weakness", "weaknesses", "weak", "improve", "callout", "call out", "focus area",
            "what should i work on", "debrief"):
        return "weaknesses", {}
    if _has(t, "rank", "mmr", "rating", "division"):
        return "rank", {}
    if _has(t, "session", "record", "streak", "win loss", "wins and losses", "how many wins", "how many games"):
        return "session", {}
    if _has(t, "last match", "last game", "previous match", "previous game", "did i win", "did we win",
            "how did the last"):
        return "last_match", {}
    if _has(t, "how am i doing", "how am i playing", "how are we doing", "my stats", "air time",
            "how much air", "possession", "boost"):
        return "how_doing", {}
    if _has(t, "score", "time left", "time remaining", "how much time", "clock", "who is winning",
            "whos winning", "winning", "who s winning"):
        return "score", {}
    if _has(t, "help", "what can i say", "commands"):
        return "help", {}
    for view, words in VIEW_WORDS:
        if t in words:
            return "switch_view", {"view": view}
    return "unknown", {}


# ---------------------------------------------------------------- answers
def _recent(d):
    s = d.get("state") or {}
    tl = d.get("timeline") or {}
    return s.get("recent") or tl.get("recent") or {}


def _saved_match(d):
    """Latest saved match with a result, from the local player's point of view."""
    s = d.get("state") or {}
    ms = [m for m in _recent(d).get("matches") or [] if m.get("result") in ("W", "L", "D")]
    if ms:
        return ms[-1]
    sess = s.get("session") or {}
    candidates = list(sess.get("matches") or [])
    if sess.get("last"):
        candidates.append(sess["last"])
    for m in reversed(candidates):
        if m.get("result") not in ("W", "L", "D"):
            continue
        teams, score = m.get("teams") or [], m.get("score") or []
        my = m.get("my_team")
        if my in teams and len(teams) == 2 and len(score) == 2:
            i = teams.index(my)
            return dict(m, gf=score[i], ga=score[1 - i])
    return None


def _history_details(d, source):
    m = _saved_match(d)
    if not m or not source:
        return {}
    key = m.get("key") or m.get("guid")
    if not key:
        key = "start:" + m["start"] if m.get("start") else None
    if not key:
        return {}
    try:
        h = source.get("/timeline?key=" + urllib.parse.quote(str(key), safe=""))
    except Exception:
        return {}
    return h if isinstance(h, dict) and h.get("found", True) else {}


def _saved_score(m):
    gf, ga = m.get("gf"), m.get("ga")
    if gf is not None and ga is not None:
        return f"{gf} to {ga}"
    return str(m.get("score", "")).replace("\u2013", " to ").replace("–", " to ")


def _result_word(result):
    return {"W": "won", "L": "lost", "D": "drew"}.get(result, "drew")


def _live_result_available(d):
    """A finished match can still be in live state without being in saved history."""
    s = d.get("state") or {}
    if not s.get("players"):
        return False
    tl = s.get("timeline") or d.get("timeline") or {}
    ended = bool(s.get("winner")) or bool(tl.get("ended") and (not s.get("guid") or tl.get("guid") == s.get("guid")))
    if not ended:
        return False
    _, a, b = _team_scores(s)
    return bool(a or b or s.get("winner"))


def _answer_score(d):
    s = d.get("state") or {}
    if not s:
        return "I can't reach the stats server right now."
    my, ms, os_ = _team_scores(s)
    if not s.get("in_match"):
        saved = _saved_match(d)
        live = _live_result_available(d)
        # Keep a just-finished match that is not (yet) in history, such as an
        # offline match, only when its timeline shows it started later.
        if saved and live and s.get("guid") and s.get("guid") != saved.get("guid"):
            tl = s.get("timeline") or d.get("timeline") or {}
            started = str(tl.get("started") or "")[:19].replace("T", " ")
            if tl.get("guid") == s.get("guid") and started and saved.get("start") and started > saved["start"]:
                saved = None
        if saved:
            extra = "" if saved.get("completed", True) is not False else " The match was not completed."
            return f"No match is running. You {_result_word(saved['result'])} the last match {_saved_score(saved)}.{extra}"
        if not live:
            return "No match is running. I don't have a finished match yet."
        if my is None:
            return f"No match is running. The last match ended {ms} to {os_}."
        if ms == os_ and s.get("winner"):
            teams = s.get("teams") or {}
            name = (teams.get(str(my)) or teams.get(my) or {}).get("name")
            if name:
                res = "won" if s["winner"] == name else "lost"
            else:
                res = "drew"
        else:
            res = "won" if ms > os_ else "lost" if ms < os_ else "drew"
        return f"No match is running. You {res} the last match {ms} to {os_}."
    if ms == os_:
        lead = f"It's tied {ms} to {os_}"
    elif ms > os_:
        lead = f"You lead {ms} to {os_}"
    else:
        lead = f"You trail {ms} to {os_}"
    if s.get("overtime"):
        return f"{lead}, in overtime."
    return f"{lead}, with {_clock_words(s.get('clock'))} left."


def _answer_how(d, source=None):
    s = d.get("state") or {}
    rt = s.get("realtime") or {}
    parts = []
    car = rt.get("car") or {}
    if car.get("air_pct") is not None:
        parts.append(f"air time {_fmt_num(car.get('air_pct'))} percent")
    b = rt.get("boost") or {}
    if b.get("avg") is not None:
        parts.append(f"average boost {_fmt_num(b.get('avg'))}")
    pos = rt.get("possession") or {}
    if pos.get("own_pct") is not None:
        parts.append(f"possession {_fmt_num(pos.get('own_pct'))} percent")
    t = rt.get("touches") or {}
    if t.get("total"):
        parts.append(f"{_plural(int(t.get('air') or 0), 'air touch')} and {int(t.get('ground') or 0)} on the ground")
    live = rt.get("mode") == "live" or s.get("in_match")
    head = "Right now" if live else "Last match"
    if not parts and not live:
        if s:
            saved = _saved_match(d)
            if saved:
                h = _history_details(d, source)
                hrt = h.get("realtime") or {}
                if hrt:
                    alt = _answer_how({"state": {"in_match": False, "realtime": dict(hrt, mode="history")}})
                    if alt != "Last match: no stats yet." and alt != "I don't have real-time data yet.":
                        return alt
                air = s.get("live_air") or {}
                if air.get("mode") == "latest_replay":
                    meta = s.get("replays_meta") or {}
                    if saved.get("guid") and meta.get("latest_guid") == saved.get("guid"):
                        a = air.get("air") or {}
                        low, high = a.get("pct_low_air"), a.get("pct_high_air")
                        if low is not None and high is not None:
                            return (f"You {_result_word(saved['result'])} the last match {_saved_score(saved)}. "
                                    f"In its replay, {_fmt_num(float(low) + float(high))} percent of your touches were in the air.")
                return f"You {_result_word(saved['result'])} the last match {_saved_score(saved)}. I don't have detailed stats for it."
        if not rt or rt.get("mode") == "empty":
            return "I don't have real-time data yet."
    if not parts:
        return head + ": no stats yet."
    return head + ": " + ", ".join(parts) + "."


def _answer_last(d):
    m = _saved_match(d)
    if not m:
        s = d.get("state") or {}
        if s.get("in_match"):
            return "I don't have a finished match yet. " + _answer_score(d)
        if _live_result_available(d):
            return _answer_score(d).replace("No match is running. ", "", 1)
        return "I don't have a finished match yet."
    res = _result_word(m["result"])
    score = _saved_score(m)
    pl = m.get("playlist") or ""
    extra = "" if m.get("completed", True) is not False else " The match was not completed."
    return f"You {res} the last match {score}{' in ' + pl if pl else ''}.{extra}"


def _session_streak(matches):
    res, n = None, 0
    for m in reversed(matches):
        if m.get("result") not in ("W", "L"):
            continue
        if res is None:
            res = m["result"]
        if m["result"] != res:
            break
        n += 1
    return res, n


def _streak_words(res, n):
    return f" Current streak: {_plural(n, 'win' if res == 'W' else 'loss')}."


def _answer_session(d):
    s = d.get("state") or {}
    sess = s.get("session") or {}
    if sess.get("count"):
        ms = sess.get("matches") or []
        w, l = int(sess.get("wins") or 0), int(sess.get("losses") or 0)
        txt = f"Today: {_plural(w, 'win')} and {_plural(l, 'loss')} in {_plural(w + l, 'match')}."
        res, n = _session_streak(ms)
        if res and n:
            txt += _streak_words(res, n)
        return txt
    rec = _recent(d)
    ms = rec.get("matches") or []
    if not ms:
        saved = _saved_match(d)
        if saved:
            return "No matches yet today. You " + f"{_result_word(saved['result'])} the last match {_saved_score(saved)}."
        return "No matches recorded yet."
    w, l = int(rec.get("wins") or 0), int(rec.get("losses") or 0)
    st = rec.get("streak") or {}
    txt = f"No matches yet today. Your last {_plural(len(ms), 'match')}: {_plural(w, 'win')} and {_plural(l, 'loss')}."
    if st.get("result") and st.get("count"):
        txt += _streak_words(st["result"], int(st["count"]))
    return txt


def _answer_rank(d, source=None):
    s = d.get("state") or {}
    r = s.get("own_rank") or {}
    saved_rank = False
    if not r or not r.get("tier_name"):
        saved = _saved_match(d)
        r = (saved or {}).get("own_rank") or _history_details(d, source).get("own_rank") or {}
        if not r:
            ranks = (s.get("session") or {}).get("ranks") or {}
            if ranks:
                r = max(ranks.values(), key=lambda x: str(x.get("time") or ""))
        saved_rank = True
    if not r or not r.get("tier_name"):
        return "I don't know your rank yet."
    txt = f"Your last recorded rank is {r['tier_name']}" if saved_rank else f"You are {r['tier_name']}"
    if r.get("playlist"):
        txt += f" in {r['playlist']}"
    txt += "."
    ch = r.get("change")
    if isinstance(ch, (int, float)):
        if ch > 0.005:
            txt += f" Up {ch:.2f} MMR."
        elif ch < -0.005:
            txt += f" Down {abs(ch):.2f} MMR."
        else:
            txt += " MMR unchanged."
    return txt


def _skeleton(n):
    n = re.sub(r"[^a-z]", "", str(n or "").lower())
    n = n.replace("ck", "k").replace("c", "k").replace("q", "k").replace("z", "s")
    n = re.sub(r"[aeiouyhw]", "", n)
    return re.sub(r"(.)\1+", r"\1", n)


def _norm_name(n):
    return re.sub(r"[^a-z0-9]", "", str(n or "").lower())


def _answer_who(d, slots, source):
    s = d.get("state") or {}
    name = (slots.get("name") or "").strip()
    tail = (slots.get("tail") or "").strip()
    opps = s.get("opponents") or {}
    current = [p.get("name") for p in s.get("players") or []]
    if not name and tail and _norm_name(tail):
        name = tail
        fuzzy_only = True
    else:
        fuzzy_only = False
    if not name:
        others = list(opps.keys())
        if others:
            return "The opponents are " + ", ".join(others) + ". Say: who is, and a name."
        if not s.get("in_match"):
            h = _history_details(d, source)
            my = h.get("my_team")
            for k, t in (h.get("teams") or {}).items():
                if t.get("name") == my:
                    my = k
                    break
            others = [p["name"] for p in h.get("players") or []
                      if p.get("name") and my in (0, 1, "0", "1") and str(p.get("team")) != str(my)]
            if others:
                return "Your opponents in the last match were " + ", ".join(others) + ". Say: who is, and a name."
        return "Which player? Say: who is, and the name."
    h2h = None
    try:
        h2h = source.get("/h2h") if source else None
    except Exception:
        h2h = None
    by_name = (h2h or {}).get("by_name") or (s.get("h2h") or {}).get("by_name") or {}
    cands = {}
    for n in list(opps.keys()) + current + list(by_name.keys()):
        if n:
            cands.setdefault(_norm_name(n), n)
    want = _norm_name(name)
    best = None if fuzzy_only else cands.get(want)
    if not best and want:
        current_keys = {_norm_name(n) for n in list(opps.keys()) + current if n}
        scored = []
        sw = _skeleton(want)
        for k, n in cands.items():
            kk = re.sub(r"\d+$", "", k)  # ignore trailing digits like 222
            if len(kk) < 3:
                continue
            r = max(difflib.SequenceMatcher(None, want, k).ratio(),
                    difflib.SequenceMatcher(None, want, kk).ratio())
            if len(want) >= 4 and (want in kk or kk in want):
                r = max(r, 0.8)
            sk = _skeleton(kk)
            if len(sw) >= 2 and len(sk) >= 2:
                sr = difflib.SequenceMatcher(None, sw, sk).ratio()
                if sr >= 0.99:
                    r = max(r, 0.78)
                elif sr >= 0.75:
                    r = max(r, 0.66)
            # Players from the current/last match are the likely subject: boost them
            # and accept a looser match; everyone else needs a close match.
            need = 0.74
            if k in current_keys:
                r += 0.06
                need = 0.64
            scored.append((r - need, r, n))
        scored.sort(reverse=True)
        if scored and scored[0][0] >= 0:
            best = scored[0][2]
    if not best:
        return f"I couldn't find a player called {name}."
    rec = None
    try:
        if source:
            rec = source.get("/h2h?name=" + urllib.parse.quote(best))
    except Exception:
        rec = None
    if rec is None:
        rec = by_name.get(best) or by_name.get(best.lower())
    if rec and rec.get("found", True):
        vs = rec.get("vs") or {}
        wi = rec.get("with") or {}
        bits = []
        if vs.get("games"):
            bits.append(f"played against {best} {_plural(int(vs['games']), 'time')}, "
                        f"{_plural(int(vs.get('wins') or 0), 'win')} and {_plural(int(vs.get('losses') or 0), 'loss')}")
        if wi.get("games"):
            bits.append(f"played with {best} {_plural(int(wi['games']), 'time')} "
                        f"({_plural(int(wi.get('wins') or 0), 'win')} and {_plural(int(wi.get('losses') or 0), 'loss')})")
        if bits:
            txt = "You have " + ", and ".join(bits) + "."
            last = vs.get("last") or wi.get("last") or {}
            if last.get("when"):
                txt += f" Last time {last['when']}."
        else:
            txt = f"You haven't played with or against {best} before."
    else:
        txt = f"I have no history with {best}."
    o = opps.get(best)
    if o:
        prefix = f"{best} is in your current match"
        if o.get("rank") and o.get("rank") != "unknown":
            prefix += f", ranked {o['rank']}"
        elif o.get("rank") == "unknown":
            prefix += ", rank unknown"
        return prefix + ". " + txt
    return txt


def _answer_weaknesses(d):
    s = d.get("state") or {}
    co = s.get("end_callout") or {}
    weak = list(co.get("weaknesses") or [])
    pos = co.get("positive")
    if not weak:
        ps = d.get("playstyle") or {}
        weak = [w.get("title") for w in ps.get("weaknesses") or [] if w.get("title")]
        if not pos and ps.get("strengths"):
            pos = ps["strengths"][0].get("title")
    if not weak and not pos:
        return "I don't have a call-out yet."
    txt = ""
    if weak:
        txt = "Focus area: " + " ".join(w.rstrip(".") + "." for w in weak[:2])
    if pos:
        txt += (" " if txt else "") + "Positive: " + pos.rstrip(".") + "."
    return txt


VIEW_LABEL = {"live": "Live", "overview": "Overview", "session": "Session", "last": "Last match",
              "replay": "Replay", "replay3d": "3D replay", "opps": "Opponents", "playstyle": "Playstyle"}


def answer(intent, slots, data, source=None, transcript="", context=None):
    """Build {intent, answer, speak, action}."""
    context = context or {}
    action = None
    speak = True
    if intent == "score":
        a = _answer_score(data)
    elif intent == "how_doing":
        a = _answer_how(data, source)
    elif intent == "last_match":
        a = _answer_last(data)
    elif intent == "session":
        a = _answer_session(data)
    elif intent == "rank":
        a = _answer_rank(data, source)
    elif intent == "who_is":
        a = _answer_who(data, slots, source)
    elif intent == "weaknesses":
        a = _answer_weaknesses(data)
    elif intent == "switch_view":
        v = slots["view"]
        a = f"Showing {VIEW_LABEL[v]}."
        action = {"type": "view", "view": v}
        speak = False
    elif intent == "rotate":
        on = slots.get("on")
        if on is None:
            on = not bool(context.get("rotate_on"))
        a = "Rotation on." if on else "Rotation off."
        action = {"type": "rotate", "on": bool(on)}
        speak = False
    elif intent == "mute":
        tgt = slots.get("target", "both")
        on = bool(slots.get("on"))
        label = {"sfx": "Sounds", "voice": "Voice", "both": "Sounds and voice"}[tgt]
        a = f"{label} {'on' if on else 'muted'}."
        action = {"type": "audio", "target": tgt, "on": on}
        speak = False
    elif intent == "volume":
        a = ""  # filled in by the service, which owns the mixer
    elif intent == "test":
        mic = context.get("mic_name")
        if transcript:
            a = f"Microphone test OK. I heard: {transcript}."
        else:
            a = "Microphone test: I didn't hear anything."
        if mic:
            a += f" Input: {mic}."
    elif intent == "help":
        a = hint().replace("Sorry, try:", "You can say:")
    else:
        a = hint()
        if transcript:
            a = f'I heard "{transcript}". ' + hint()
    return {"intent": intent, "answer": a, "speak": speak, "action": action}


DATA_INTENTS = ("score", "how_doing", "last_match", "session", "rank", "who_is", "weaknesses")


def handle_text(text, source, free_text=None, context=None, data=None):
    intent, slots = parse_intent(text, free_text)
    if data is None:
        data = source.snapshot() if source and intent in DATA_INTENTS else {}
    shown = normalize(free_text or text)
    gshown = normalize(text)
    # Show the constrained-grammar transcript when it recognised a command: the
    # free pass is often garbled ("shell why" for "show live").
    if intent not in ("unknown", "who_is") and gshown:
        shown = gshown
    res = answer(intent, slots, data, source, transcript=shown, context=context)
    res["transcript"] = shown
    res["grammar_transcript"] = normalize(text)
    res["slots"] = slots
    return res
