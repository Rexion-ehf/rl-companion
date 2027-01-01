#!/usr/bin/env python3
"""Deterministic, rule-based Rocket League playstyle analyzer.

Pure function over analyzed replays (replays/*.analysis.json) and Stats API
match logs (*.jsonl). No randomness, no LLM calls, no wall-clock timestamps
in output: identical input files always produce byte-identical JSON and text.

CLI usage:
    python3 rl_playstyle.py --data ~/rl-stats
    python3 rl_playstyle.py --data ~/rl-stats --json
"""
import argparse
import collections
import glob
import hashlib
import json
import os
import sys

VERSION = "1.0.0"

# Named, fixed thresholds used by all rules.
THRESHOLDS = {
    "min_active_opp_ratio": 0.6,
    "min_active_mate_ratio": 0.5,
    "confidence_low_below": 5,
    "confidence_medium_below": 10,
    "sample_bias_win_rate_pct": 80.0,
    "shot_conversion_strength_pct": 45.0,
    "shot_conversion_min_shots": 10,
    "shot_conversion_weakness_pct": 30.0,
    "saves_strength_min": 1.5,
    "saves_strength_delta": 0.5,
    "supersonic_strength_delta_pp": 3.0,
    "air_strength_delta_pp": 3.0,
    "zero_boost_strength_max_pct": 10.0,
    "zero_boost_strength_delta_pp": 4.0,
    "zero_boost_weakness_min_pct": 18.0,
    "comeback_min_deficit": 2,
    "comeback_strength_min_count": 2,
    "blown_lead_min_margin": 2,
    "own_goal_weakness_pct": 10.0,
    "own_goal_weakness_min_count": 2,
    "touch_share_1v1_weakness_max_pct": 47.0,
    "touch_share_1v1_strength_min_pct": 52.0,
    "touch_share_1v1_min_matches": 3,
    "boost_waste_weakness_min_pct": 20.0,
    "boost_waste_weakness_delta_pp": 3.0,
    "deep_pos_def_third_min_pct": 47.0,
    "deep_pos_def_delta_pp": 3.0,
    "deep_pos_mid_deficit_pp": 2.0,
}

# Static training drill catalog mapped to rule IDs.
DRILL_CATALOG = {
    "blown_leads": {
        "id": "hold_leads_shadow_defense",
        "title": "Hold 1v1 Leads & Shadow Defense",
        "summary": "When up by 2+, keep possession instead of forcing low-percentage shots; shadow-defend rather than diving.",
        "target": "0 blown leads of 2+ goals",
        "codes": [
            {"name": "Shadow Saves (Wayprotein)", "code": "6A8C-7B90-2AAA-B6B5"},
            {"name": "[Why You Suck] Shadow Defense", "code": "5CCE-FB29-7B05-A0B1"},
        ],
    },
    "own_goals_conceded": {
        "id": "clean_defensive_clears",
        "title": "Clean Defensive Clears (Cut Own Goals)",
        "summary": "Clear to the sidewall or corner, never across your own net; meet incoming shots off the goal line earlier.",
        "target": "Own goals under 5% of conceded",
        "codes": [
            {"name": "Corner Saves/Clears", "code": "0294-8235-56F7-EAFE"},
            {"name": "Uncomfortable Saves", "code": "5CB2-6D82-1B54-47B7"},
        ],
    },
    "low_1v1_touch_share": {
        "id": "challenge_earlier_1v1",
        "title": "Challenge Earlier & Own 1v1 Possession",
        "summary": "Step up when opponents are awkward instead of waiting in net; aim to win at least half of all touches.",
        "target": "1v1 touch share >= 50%",
        "codes": [],
    },
    "boost_waste": {
        "id": "small_pad_boost_paths",
        "title": "Small-Pad Boost Pathing",
        "summary": "Follow small-pad lanes through midfield and skip 100-boost orbs when already above 80 boost.",
        "target": "Boost waste under 18%",
        "codes": [],
    },
    "deep_positioning": {
        "id": "midfield_pressure",
        "title": "Press Higher into Midfield",
        "summary": "Hold midfield when ahead instead of retreating to the goal line, cutting opponent build-up time.",
        "target": "Def third < 45%, mid third > 30%",
        "codes": [],
    },
    "low_shot_conversion": {
        "id": "shooting_accuracy",
        "title": "Shooting Accuracy & Placement",
        "summary": "Focus on clean power shots on target with placement away from the defender.",
        "target": "Shot conversion >= 40%",
        "codes": [
            {"name": "Kevpert 1s Shots", "code": "FC42-A3E1-A202-884A"},
            {"name": "Powershots (Yeeza)", "code": "7028-5E10-88EF-E83E"},
        ],
    },
    "high_zero_boost": {
        "id": "boost_starvation_recovery",
        "title": "Boost Conservation & Small-Pad Routes",
        "summary": "Flip for supersonic instead of burning boost and route over small pads while rotating back.",
        "target": "0-boost time under 10%",
        "codes": [],
    },
    "maintain_strengths": {
        "id": "maintain_strengths",
        "title": "Maintain Shooting & Aerial Edge",
        "summary": "Keep your sharp finishing and aerial speed tuned with short warm-up reps.",
        "target": "10 min warm-up before ranked",
        "codes": [
            {"name": "Kevpert 1s Shots", "code": "FC42-A3E1-A202-884A"},
            {"name": "Powershots (Yeeza)", "code": "7028-5E10-88EF-E83E"},
            {"name": "Aerial Car Control (Kevpert)", "code": "A3E1-92C2-8757-4195"},
        ],
    },
}


def r1(v):
    return None if v is None else round(float(v), 1)


def r2(v):
    return None if v is None else round(float(v), 2)


def mean_r1(vals):
    clean = [float(x) for x in vals if x is not None]
    return r1(sum(clean) / len(clean)) if clean else None


def confidence_for(n):
    if n < THRESHOLDS["confidence_low_below"]:
        return "low"
    if n < THRESHOLDS["confidence_medium_below"]:
        return "medium"
    return "high"


def canonical_mode(playlist_name, team_size=None):
    pl = (playlist_name or "").lower()
    if "duel" in pl or "1v1" in pl or team_size == 1:
        return "1v1"
    if "doubles" in pl or "2v2" in pl or team_size == 2:
        return "2v2"
    if "standard" in pl or "3v3" in pl or team_size == 3:
        return "3v3"
    return "other"


def _resolve_player_identity(replays, player_names=None, player_ids=None, player_display=None):
    names = set(player_names or [])
    ids = set(player_ids or [])
    display = player_display

    if not names and not ids:
        try:
            import rl_config
            cfg_names = set(getattr(rl_config, "ME_NAMES", ()) or ())
            cfg_ids = set(getattr(rl_config, "ME_IDS", ()) or ())
            if cfg_names or cfg_ids:
                names = cfg_names
                ids = cfg_ids
                if not display:
                    display = getattr(rl_config, "ME_DISPLAY", None)
        except ImportError:
            pass

    if not names and os.environ.get("RL_PLAYER_NAME"):
        names.add(os.environ["RL_PLAYER_NAME"])
        if not display:
            display = os.environ["RL_PLAYER_NAME"]

    # Auto-detect from replay analyses if still empty.
    if not names and not ids and replays:
        name_counts = collections.Counter()
        for d in replays:
            for p in d.get("players") or []:
                if p.get("is_me"):
                    if p.get("name"):
                        name_counts[p["name"]] += 1
                    if p.get("online_id"):
                        ids.add(str(p["online_id"]))
            if d.get("my_name"):
                name_counts[d["my_name"]] += 1
        if name_counts:
            # Stable tie-break: highest count, then lexicographically first.
            best = sorted(name_counts.items(), key=lambda kv: (-kv[1], kv[0]))[0][0]
            names.update(name_counts.keys())
            if not display:
                display = best

    if not display:
        display = sorted(names)[0] if names else "Player"

    return sorted(names), sorted(ids), display


def _is_me_name(name, pid, me_names, me_ids):
    if name and name in me_names:
        return True
    if pid and str(pid) in me_ids:
        return True
    return False


def _extract_player_metrics(p):
    q = p.get("positioning") or {}
    s = p.get("speed") or {}
    a = p.get("air") or {}
    b = p.get("boost") or {}
    used = float(b.get("used") or 0)
    wasted = float(b.get("wasted") or 0)
    has_boost = used > 0
    return {
        "def_third": r1(q.get("pct_def_third", 0.0)),
        "mid_third": r1(q.get("pct_mid_third", 0.0)),
        "off_third": r1(q.get("pct_off_third", 0.0)),
        "own_half": r1(q.get("pct_own_half", 0.0)),
        "behind_ball": r1(q.get("pct_behind_ball", 0.0)),
        "avg_kmh": r1(s.get("avg_kmh", 0.0)),
        "pct_supersonic": r1(s.get("pct_supersonic", 0.0)),
        "pct_boost_speed": r1(s.get("pct_boost_speed", 0.0)),
        "pct_slow": r1(s.get("pct_slow", 0.0)),
        "pct_air": r1((a.get("pct_low_air") or 0.0) + (a.get("pct_high_air") or 0.0)),
        "pct_high_air": r1(a.get("pct_high_air", 0.0)),
        "boost_avg": r1(b.get("avg")) if has_boost else None,
        "boost_per_min": r1(b.get("per_min")) if has_boost else None,
        "boost_pct_zero": r1(b.get("pct_zero")) if has_boost else None,
        "boost_pct_full": r1(b.get("pct_full")) if has_boost else None,
        "boost_waste_pct": r1(100.0 * wasted / used) if has_boost else None,
        "boost_used": r1(used) if has_boost else None,
        "boost_wasted": r1(wasted) if has_boost else None,
        "boost_big_pads": int(b.get("big_pads") or 0) if has_boost else None,
        "boost_small_pads": int(b.get("small_pads") or 0) if has_boost else None,
        "goals": int(p.get("goals") or 0),
        "assists": int(p.get("assists") or 0),
        "saves": int(p.get("saves") or 0),
        "shots": int(p.get("shots") or 0),
        "demos": int(p.get("demos") or 0),
        "score": int(p.get("score") or 0),
    }


def _active_opponents(d):
    my_team = d.get("my_team")
    ops = [p for p in (d.get("players") or []) if p.get("team") != my_team]
    if not ops:
        return []
    mx = max(float(p.get("active_s") or 0.0) for p in ops)
    if mx <= 0:
        return ops
    return [p for p in ops if float(p.get("active_s") or 0.0) >= THRESHOLDS["min_active_opp_ratio"] * mx]


def _active_teammates(d, me_player):
    my_team = d.get("my_team")
    me_act = float(me_player.get("active_s") or 0.0)
    return [
        p for p in (d.get("players") or [])
        if p.get("team") == my_team
        and not p.get("is_me")
        and float(p.get("active_s") or 0.0) >= THRESHOLDS["min_active_mate_ratio"] * me_act
    ]


def _analyze_goal_timeline(goals, my_team):
    """Track max lead, max deficit, blown leads, and comebacks from ordered goals."""
    diff = 0
    max_lead = 0
    max_lead_clock = None
    max_lead_score = None
    max_deficit = 0
    max_deficit_score = None
    us = 0
    them = 0
    for g in goals:
        if g["scorer_team"] == my_team:
            us += 1
            diff += 1
        else:
            them += 1
            diff -= 1
        if diff > max_lead:
            max_lead = diff
            max_lead_clock = g.get("clock_s")
            max_lead_score = f"{us}-{them}"
        if diff < max_deficit:
            max_deficit = diff
            max_deficit_score = f"{us}-{them}"
    return {
        "us": us,
        "them": them,
        "final_diff": diff,
        "max_lead": max_lead,
        "max_lead_clock_s": max_lead_clock,
        "max_lead_score": max_lead_score,
        "max_deficit": abs(max_deficit),
        "max_deficit_score": max_deficit_score,
    }


def _load_replays(data_dir):
    rep_dir = os.path.join(data_dir, "replays")
    paths = sorted(glob.glob(os.path.join(rep_dir, "*.analysis.json")))
    replays = []
    for p in paths:
        try:
            with open(p, "r", encoding="utf-8") as f:
                d = json.load(f)
            if isinstance(d, dict) and d.get("players"):
                d["_src"] = os.path.basename(p)
                replays.append(d)
        except (OSError, json.JSONDecodeError):
            continue
    replays.sort(key=lambda d: (str(d.get("date") or ""), str(d.get("id") or ""), d.get("_src", "")))
    return replays


def _find_jsonl_files(data_dir):
    """Find per-match JSONL files in data_dir or data_dir/jsonl (excluding index.jsonl)."""
    candidates = []
    for pat in (os.path.join(data_dir, "*.jsonl"), os.path.join(data_dir, "jsonl", "*.jsonl")):
        for p in glob.glob(pat):
            bn = os.path.basename(p)
            if bn == "index.jsonl" or bn.startswith("."):
                continue
            candidates.append(p)
    # Deduplicate by basename if both exist, preferring root data_dir, sorted stably.
    seen = {}
    for p in sorted(candidates):
        bn = os.path.basename(p)
        if bn not in seen:
            seen[bn] = p
    return [seen[k] for k in sorted(seen.keys())]


def _parse_logged_matches(jsonl_paths, me_names, me_ids):
    matches = []
    for p in jsonl_paths:
        bn = os.path.basename(p)
        teams = {}
        pids = {}
        hits = collections.Counter()
        shots = collections.Counter()
        saves = collections.Counter()
        goals = []
        clock_s = None
        overtime = False
        ended = False
        winner = None
        snaps = 0
        guid = None
        first_ts = None
        playlist_id = None

        try:
            with open(p, "r", encoding="utf-8") as f:
                for line in f:
                    line = line.strip()
                    if not line:
                        continue
                    try:
                        rec = json.loads(line)
                    except json.JSONDecodeError:
                        continue
                    if first_ts is None and rec.get("ts"):
                        first_ts = rec["ts"]
                    ev = rec.get("Event")
                    D = rec.get("Data") or {}
                    if not guid and D.get("MatchGuid"):
                        guid = D["MatchGuid"]
                    if ev == "UpdateStateSnapshot":
                        snaps += 1
                        for pl in D.get("players") or []:
                            nm = pl.get("name")
                            if nm:
                                teams[nm] = pl.get("team")
                                if pl.get("id"):
                                    pids[nm] = str(pl["id"])
                    elif ev == "ClockUpdatedSeconds":
                        clock_s = D.get("TimeSeconds")
                        overtime = bool(D.get("bOvertime"))
                    elif ev == "BallHit":
                        for pl in D.get("Players") or []:
                            nm = pl.get("Name")
                            if nm:
                                hits[nm] += 1
                    elif ev == "StatfeedEvent":
                        en = (D.get("EventName") or "").lower()
                        mt = (D.get("MainTarget") or {}).get("Name")
                        if mt:
                            if "shot" in en:
                                shots[mt] += 1
                            elif "save" in en:
                                saves[mt] += 1
                    elif ev == "GoalScored":
                        if (D.get("GoalSpeed") or 0) <= 0:
                            continue
                        sc = D.get("Scorer") or {}
                        lt = (D.get("BallLastTouch") or {}).get("Player") or {}
                        if sc.get("Name") and sc.get("TeamNum") is not None:
                            teams.setdefault(sc["Name"], sc["TeamNum"])
                        goals.append({
                            "scorer": sc.get("Name"),
                            "scorer_team": sc.get("TeamNum"),
                            "last_touch": lt.get("Name"),
                            "last_touch_team": lt.get("TeamNum"),
                            "clock_s": clock_s,
                            "overtime": overtime,
                        })
                    elif ev == "MatchEnded":
                        ended = True
                        winner = D.get("WinnerTeamNum")
                    elif ev == "MatchInitialized":
                        if D.get("PlaylistId") is not None:
                            playlist_id = D.get("PlaylistId")
        except OSError:
            continue

        # Skip empty/trivial files (no snapshots and no goals).
        if snaps == 0 and not goals:
            continue

        me_found = None
        for nm in sorted(teams.keys()):
            if _is_me_name(nm, pids.get(nm), me_names, me_ids):
                me_found = nm
                break
        if me_found is None:
            continue

        my_team = teams.get(me_found)
        if my_team is None:
            continue

        n_players = len(teams)
        if n_players == 2:
            mode = "1v1"
        elif n_players in (3, 4):
            mode = "2v2"
        elif n_players in (5, 6):
            mode = "3v3"
        else:
            mode = "other"

        opps = sorted(nm for nm, tm in teams.items() if tm != my_team)
        my_hits = int(hits.get(me_found, 0))
        opp_hits = sum(int(hits.get(nm, 0)) for nm in opps)
        my_shots = int(shots.get(me_found, 0))
        opp_shots = sum(int(shots.get(nm, 0)) for nm in opps)
        my_saves = int(saves.get(me_found, 0))
        opp_saves = sum(int(saves.get(nm, 0)) for nm in opps)

        tl = _analyze_goal_timeline(goals, my_team)
        my_real_goals = sum(
            1 for g in goals
            if g["scorer"] == me_found and not (g["last_touch_team"] is not None and g["last_touch_team"] != my_team)
        )
        our_own_goals = sum(
            1 for g in goals
            if g["scorer_team"] != my_team and g["last_touch_team"] == my_team
        )
        opp_own_goals = sum(
            1 for g in goals
            if g["scorer_team"] == my_team and g["last_touch_team"] is not None and g["last_touch_team"] != my_team
        )

        completed = bool(ended and winner is not None)
        result = ("W" if winner == my_team else "L") if completed else "INC"

        matches.append({
            "file": bn,
            "guid": guid,
            "started_at": first_ts,
            "mode": mode,
            "completed": completed,
            "result": result,
            "opponents": opps,
            "score": f"{tl['us']}-{tl['them']}",
            "goals_for": tl["us"],
            "goals_against": tl["them"],
            "my_real_goals": my_real_goals,
            "our_own_goals": our_own_goals,
            "opp_own_goals": opp_own_goals,
            "my_hits": my_hits,
            "opp_hits": opp_hits,
            "my_shots": my_shots,
            "opp_shots": opp_shots,
            "my_saves": my_saves,
            "opp_saves": opp_saves,
            "max_lead": tl["max_lead"],
            "max_lead_clock_s": tl["max_lead_clock_s"],
            "max_lead_score": tl["max_lead_score"],
            "max_deficit": tl["max_deficit"],
            "max_deficit_score": tl["max_deficit_score"],
        })

    return matches


def _summarize_replay_group(rows):
    n = len(rows)
    if n == 0:
        return {"n": 0, "wins": 0, "losses": 0, "win_rate_pct": None, "me": {}, "opp": {}}

    wins = sum(1 for r in rows if r["result"] == "W")
    losses = sum(1 for r in rows if r["result"] == "L")

    metric_keys = [
        "def_third", "mid_third", "off_third", "own_half", "behind_ball",
        "avg_kmh", "pct_supersonic", "pct_boost_speed", "pct_slow",
        "pct_air", "pct_high_air",
        "boost_avg", "boost_per_min", "boost_pct_zero", "boost_pct_full",
        "boost_big_pads", "boost_small_pads",
        "goals", "assists", "saves", "shots", "demos", "score",
    ]

    me_agg = {}
    opp_agg = {}
    for k in metric_keys:
        me_agg[k] = mean_r1([r["me"][k] for r in rows])
        opp_per_match = [mean_r1([o[k] for o in r["opps"]]) for r in rows if r["opps"]]
        opp_agg[k] = mean_r1(opp_per_match)

    # Boost waste: pooled sum(wasted) / sum(used) across replays with boost data.
    boost_rows = [r for r in rows if r["me"]["boost_used"] is not None]
    me_w = sum(r["me"]["boost_wasted"] for r in boost_rows)
    me_u = sum(r["me"]["boost_used"] for r in boost_rows)
    me_agg["boost_waste_pct"] = r1(100.0 * me_w / me_u) if me_u > 0 else None
    me_agg["boost_n"] = len(boost_rows)

    op_w = sum(o["boost_wasted"] for r in boost_rows for o in r["opps"] if o["boost_used"] is not None)
    op_u = sum(o["boost_used"] for r in boost_rows for o in r["opps"] if o["boost_used"] is not None)
    opp_agg["boost_waste_pct"] = r1(100.0 * op_w / op_u) if op_u > 0 else None

    # Shot conversion (excluding opponent own goals credited to player).
    real_goals = sum(r["my_real_goals"] for r in rows)
    total_shots = sum(r["me"]["shots"] for r in rows)
    me_agg["real_goals_total"] = real_goals
    me_agg["shots_total"] = total_shots
    me_agg["shot_conversion_pct"] = r1(100.0 * real_goals / total_shots) if total_shots > 0 else None

    # Conceded & own goals.
    conceded = sum(r["goals_against"] for r in rows)
    our_og = sum(r["our_own_goals"] for r in rows)
    opp_og = sum(r["opp_own_goals"] for r in rows)

    # Per-match win counts vs opponents for key comparison metrics.
    cmp_rows = [r for r in rows if r["opps"]]
    me_higher = {}
    for k in ("def_third", "off_third", "behind_ball", "avg_kmh", "pct_supersonic", "pct_air"):
        c = sum(
            1 for r in cmp_rows
            if r["me"][k] is not None and mean_r1([o[k] for o in r["opps"]]) is not None
            and r["me"][k] > mean_r1([o[k] for o in r["opps"]])
        )
        me_higher[k] = {"higher": c, "of": len(cmp_rows)}

    return {
        "n": n,
        "compared_n": len(cmp_rows),
        "wins": wins,
        "losses": losses,
        "win_rate_pct": r1(100.0 * wins / n),
        "conceded_total": conceded,
        "our_own_goals": our_og,
        "our_own_goal_pct": r1(100.0 * our_og / conceded) if conceded > 0 else None,
        "opp_own_goals": opp_og,
        "me": me_agg,
        "opp": opp_agg,
        "me_higher_vs_opp": me_higher,
    }


def _compute_input_hash(replay_rows, logged_matches, me_names):
    """Canonical SHA-256 over normalized, stably sorted input records + VERSION."""
    payload = {
        "version": VERSION,
        "player_names": list(me_names),
        "replays": [
            {
                "id": r["id"],
                "date": r["date"],
                "mode": r["mode"],
                "result": r["result"],
                "score": r["score"],
                "me": r["me"],
                "opps": r["opps"],
                "my_real_goals": r["my_real_goals"],
                "our_own_goals": r["our_own_goals"],
                "goals_against": r["goals_against"],
                "max_lead": r["max_lead"],
                "max_deficit": r["max_deficit"],
            }
            for r in replay_rows
        ],
        "logged_matches": logged_matches,
    }
    raw = json.dumps(payload, sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode("utf-8")
    return hashlib.sha256(raw).hexdigest()


def analyze_playstyle(data_dir, player_names=None, player_ids=None, player_display=None):
    """Pure deterministic analysis from data_dir -> structured dict."""
    data_dir = os.path.expanduser(data_dir)
    raw_replays = _load_replays(data_dir)
    me_names, me_ids, display_name = _resolve_player_identity(
        raw_replays, player_names=player_names, player_ids=player_ids, player_display=player_display
    )

    replay_rows = []
    excluded_opp = []
    replay_blown_leads = []
    replay_comebacks = []

    for d in raw_replays:
        me_list = [p for p in (d.get("players") or []) if p.get("is_me")]
        if not me_list:
            me_list = [
                p for p in (d.get("players") or [])
                if _is_me_name(p.get("name"), p.get("online_id"), me_names, me_ids)
            ]
        if not me_list:
            continue
        me_p = me_list[0]
        my_team = d.get("my_team")
        if my_team is None:
            my_team = me_p.get("team", 0)

        opps = _active_opponents(d)
        if not opps:
            excluded_opp.append({
                "id": d.get("id"),
                "date_display": d.get("date_display"),
                "reason": "no_opposing_team_players",
            })

        goals = d.get("goals") or []
        tl = _analyze_goal_timeline(goals, my_team)
        score_arr = d.get("score")
        if isinstance(score_arr, list) and len(score_arr) == 2:
            goals_for = int(score_arr[my_team])
            goals_against = int(score_arr[1 - my_team])
        else:
            goals_for = tl["us"]
            goals_against = tl["them"]

        my_real_goals = sum(1 for g in goals if g.get("is_me") and not g.get("own_goal"))
        our_og = sum(1 for g in goals if g.get("scorer_team") != my_team and g.get("own_goal"))
        opp_og = sum(1 for g in goals if g.get("scorer_team") == my_team and g.get("own_goal"))

        mode = canonical_mode(d.get("playlist_name"), d.get("team_size"))
        result = d.get("result") or ("W" if goals_for > goals_against else "L")

        row = {
            "id": d.get("id"),
            "date": d.get("date") or "",
            "date_display": d.get("date_display") or "",
            "mode": mode,
            "result": result,
            "score": f"{goals_for}-{goals_against}",
            "overtime": bool(d.get("overtime")),
            "goals_for": goals_for,
            "goals_against": goals_against,
            "my_real_goals": my_real_goals,
            "our_own_goals": our_og,
            "opp_own_goals": opp_og,
            "max_lead": tl["max_lead"],
            "max_lead_clock_s": tl["max_lead_clock_s"],
            "max_lead_score": tl["max_lead_score"],
            "max_deficit": tl["max_deficit"],
            "max_deficit_score": tl["max_deficit_score"],
            "me": _extract_player_metrics(me_p),
            "opps": [_extract_player_metrics(o) for o in opps],
            "rotation": d.get("rotation") if isinstance(d.get("rotation"), dict) else None,
        }
        replay_rows.append(row)

        if result == "L" and tl["max_lead"] >= THRESHOLDS["blown_lead_min_margin"]:
            replay_blown_leads.append({
                "source": "replay",
                "id": row["id"],
                "date": row["date_display"],
                "mode": mode,
                "max_lead": tl["max_lead"],
                "peak_score": tl["max_lead_score"],
                "peak_clock_s": tl["max_lead_clock_s"],
                "final_score": row["score"],
            })
        if result == "W" and tl["max_deficit"] >= THRESHOLDS["comeback_min_deficit"]:
            replay_comebacks.append({
                "source": "replay",
                "id": row["id"],
                "date": row["date_display"],
                "mode": mode,
                "max_deficit": tl["max_deficit"],
                "low_score": tl["max_deficit_score"],
                "final_score": row["score"],
            })

    # Parse logged JSONL matches.
    jsonl_paths = _find_jsonl_files(data_dir)
    logged_matches = _parse_logged_matches(jsonl_paths, me_names, me_ids)
    completed_logged = [m for m in logged_matches if m["completed"]]
    duel_logged = [m for m in completed_logged if m["mode"] == "1v1"]
    duel_wins = [m for m in duel_logged if m["result"] == "W"]
    duel_losses = [m for m in duel_logged if m["result"] == "L"]

    def _touch_share(ms):
        mh = sum(m["my_hits"] for m in ms)
        oh = sum(m["opp_hits"] for m in ms)
        return r1(100.0 * mh / (mh + oh)) if (mh + oh) > 0 else None

    logged_blown_leads = []
    logged_comebacks = []
    for m in completed_logged:
        if m["result"] == "L" and m["max_lead"] >= THRESHOLDS["blown_lead_min_margin"]:
            logged_blown_leads.append({
                "source": "match_log",
                "file": m["file"],
                "date": (m["started_at"] or "")[:16].replace("T", " "),
                "mode": m["mode"],
                "opponent": ", ".join(m["opponents"]),
                "max_lead": m["max_lead"],
                "peak_score": m["max_lead_score"],
                "peak_clock_s": m["max_lead_clock_s"],
                "final_score": m["score"],
            })
        if m["result"] == "W" and m["max_deficit"] >= THRESHOLDS["comeback_min_deficit"]:
            logged_comebacks.append({
                "source": "match_log",
                "file": m["file"],
                "date": (m["started_at"] or "")[:16].replace("T", " "),
                "mode": m["mode"],
                "opponent": ", ".join(m["opponents"]),
                "max_deficit": m["max_deficit"],
                "low_score": m["max_deficit_score"],
                "final_score": m["score"],
            })

    all_blown_leads = sorted(
        replay_blown_leads + logged_blown_leads,
        key=lambda x: (-x["max_lead"], x.get("date") or "", x.get("file") or x.get("id") or ""),
    )
    all_comebacks = sorted(
        replay_comebacks + logged_comebacks,
        key=lambda x: (-x["max_deficit"], x.get("date") or "", x.get("file") or x.get("id") or ""),
    )

    duel_my_goals = sum(m["my_real_goals"] for m in duel_logged)
    duel_my_shots = sum(m["my_shots"] for m in duel_logged)
    logged_summary = {
        "total": len(logged_matches),
        "completed": len(completed_logged),
        "incomplete": len(logged_matches) - len(completed_logged),
        "duel_completed": len(duel_logged),
        "duel_wins": len(duel_wins),
        "duel_losses": len(duel_losses),
        "duel_touch_share_pct": _touch_share(duel_logged),
        "duel_touch_share_wins_pct": _touch_share(duel_wins),
        "duel_touch_share_losses_pct": _touch_share(duel_losses),
        "duel_saves_per_game": mean_r1([m["my_saves"] for m in duel_logged]),
        "duel_shots_per_game_me": mean_r1([m["my_shots"] for m in duel_logged]),
        "duel_shots_per_game_opp": mean_r1([m["opp_shots"] for m in duel_logged]),
        "duel_shot_conversion_pct": r1(100.0 * duel_my_goals / duel_my_shots) if duel_my_shots > 0 else None,
        "duel_real_goals": duel_my_goals,
        "duel_shots": duel_my_shots,
        "completed_own_goals": sum(m["our_own_goals"] for m in completed_logged),
    }

    # Aggregate replay metrics.
    overall = _summarize_replay_group(replay_rows)
    by_mode = {
        mode: _summarize_replay_group([r for r in replay_rows if r["mode"] == mode])
        for mode in ("1v1", "2v2", "3v3")
    }
    by_result = {
        "wins": _summarize_replay_group([r for r in replay_rows if r["result"] == "W"]),
        "losses": _summarize_replay_group([r for r in replay_rows if r["result"] == "L"]),
    }

    # Data date range (purely from input data, no wall clock).
    all_dates = [r["date_display"] for r in replay_rows if r["date_display"]] + [
        (m["started_at"] or "")[:16].replace("T", " ") for m in logged_matches if m.get("started_at")
    ]
    all_dates = sorted(set(d for d in all_dates if d))
    date_range = {"earliest": all_dates[0], "latest": all_dates[-1]} if all_dates else {"earliest": None, "latest": None}

    # ---------------- Evaluate deterministic rules ----------------
    strengths = []
    weaknesses = []
    me = overall.get("me") or {}
    opp = overall.get("opp") or {}
    n_rep = overall["n"]
    n_cmp = overall.get("compared_n", 0)
    n_boost = me.get("boost_n", 0)

    # 1. Shot conversion
    sc = me.get("shot_conversion_pct")
    if sc is not None and (me.get("shots_total") or 0) >= THRESHOLDS["shot_conversion_min_shots"]:
        if sc >= THRESHOLDS["shot_conversion_strength_pct"]:
            ev = f"{me['real_goals_total']}/{me['shots_total']} ({sc}%) in replays"
            if logged_summary["duel_shot_conversion_pct"] is not None:
                ev += f"; {logged_summary['duel_real_goals']}/{logged_summary['duel_shots']} ({logged_summary['duel_shot_conversion_pct']}%) in logged 1v1"
            strengths.append({
                "id": "shot_conversion",
                "title": "Clinical Finishing",
                "metric": "shot_conversion_pct",
                "value": sc,
                "baseline": THRESHOLDS["shot_conversion_strength_pct"],
                "delta": r1(sc - THRESHOLDS["shot_conversion_strength_pct"]),
                "threshold": f">= {THRESHOLDS['shot_conversion_strength_pct']}%",
                "sample_size": n_rep,
                "confidence": confidence_for(n_rep),
                "evidence": ev,
            })
        elif sc < THRESHOLDS["shot_conversion_weakness_pct"]:
            weaknesses.append({
                "id": "low_shot_conversion",
                "title": "Low Shot Conversion",
                "severity": min(80, 50 + int((THRESHOLDS["shot_conversion_weakness_pct"] - sc) * 2)),
                "metric": "shot_conversion_pct",
                "value": sc,
                "baseline": THRESHOLDS["shot_conversion_weakness_pct"],
                "delta": r1(sc - THRESHOLDS["shot_conversion_weakness_pct"]),
                "threshold": f"< {THRESHOLDS['shot_conversion_weakness_pct']}%",
                "sample_size": n_rep,
                "confidence": confidence_for(n_rep),
                "evidence": f"{me['real_goals_total']}/{me['shots_total']} ({sc}%) in {n_rep} replays",
            })

    # 2. Saves per game
    sv_me, sv_op = me.get("saves"), opp.get("saves")
    if sv_me is not None and sv_op is not None:
        sv_delta = r1(sv_me - sv_op)
        if sv_me >= THRESHOLDS["saves_strength_min"] and sv_delta >= THRESHOLDS["saves_strength_delta"]:
            ev = f"{sv_me}/game vs {sv_op} opp in {n_cmp} replays"
            if logged_summary["duel_saves_per_game"] is not None:
                ev += f"; {logged_summary['duel_saves_per_game']}/game in logged 1v1"
            strengths.append({
                "id": "saves_per_game",
                "title": "Strong Goal-Line Saves",
                "metric": "saves",
                "value": sv_me,
                "baseline": sv_op,
                "delta": sv_delta,
                "threshold": f">= {THRESHOLDS['saves_strength_min']}/g and +{THRESHOLDS['saves_strength_delta']} vs opp",
                "sample_size": n_cmp,
                "confidence": confidence_for(n_cmp),
                "evidence": ev,
            })

    # 3. Supersonic speed
    ss_me, ss_op = me.get("pct_supersonic"), opp.get("pct_supersonic")
    if ss_me is not None and ss_op is not None:
        ss_delta = r1(ss_me - ss_op)
        if ss_delta >= THRESHOLDS["supersonic_strength_delta_pp"]:
            hi = overall["me_higher_vs_opp"]["pct_supersonic"]
            strengths.append({
                "id": "supersonic_speed",
                "title": "Superior Pace (Supersonic)",
                "metric": "pct_supersonic",
                "value": ss_me,
                "baseline": ss_op,
                "delta": ss_delta,
                "threshold": f">= +{THRESHOLDS['supersonic_strength_delta_pp']} pp vs opp",
                "sample_size": n_cmp,
                "confidence": confidence_for(n_cmp),
                "evidence": f"{ss_me}% vs {ss_op}% opp (higher in {hi['higher']}/{hi['of']} replays)",
            })

    # 4. Aerial presence
    air_me, air_op = me.get("pct_air"), opp.get("pct_air")
    if air_me is not None and air_op is not None:
        air_delta = r1(air_me - air_op)
        if air_delta >= THRESHOLDS["air_strength_delta_pp"]:
            hi = overall["me_higher_vs_opp"]["pct_air"]
            strengths.append({
                "id": "aerial_presence",
                "title": "Active Aerial Game",
                "metric": "pct_air",
                "value": air_me,
                "baseline": air_op,
                "delta": air_delta,
                "threshold": f">= +{THRESHOLDS['air_strength_delta_pp']} pp vs opp",
                "sample_size": n_cmp,
                "confidence": confidence_for(n_cmp),
                "evidence": f"{air_me}% vs {air_op}% opp (higher in {hi['higher']}/{hi['of']} replays)",
            })

    # 5. Boost discipline (0-boost time)
    bz_me, bz_op = me.get("boost_pct_zero"), opp.get("boost_pct_zero")
    if bz_me is not None and bz_op is not None and n_boost > 0:
        bz_delta = r1(bz_op - bz_me)
        if bz_me <= THRESHOLDS["zero_boost_strength_max_pct"] and bz_delta >= THRESHOLDS["zero_boost_strength_delta_pp"]:
            strengths.append({
                "id": "low_zero_boost",
                "title": "Rarely Boost-Starved",
                "metric": "boost_pct_zero",
                "value": bz_me,
                "baseline": bz_op,
                "delta": r1(bz_me - bz_op),
                "threshold": f"<= {THRESHOLDS['zero_boost_strength_max_pct']}% and -{THRESHOLDS['zero_boost_strength_delta_pp']} pp vs opp",
                "sample_size": n_boost,
                "confidence": confidence_for(n_boost),
                "evidence": f"{bz_me}% at 0 boost vs {bz_op}% opp ({n_boost} replays with boost)",
            })
        elif bz_me >= THRESHOLDS["zero_boost_weakness_min_pct"]:
            weaknesses.append({
                "id": "high_zero_boost",
                "title": "Frequently Boost-Starved",
                "severity": min(75, 45 + int((bz_me - THRESHOLDS["zero_boost_weakness_min_pct"]) * 2)),
                "metric": "boost_pct_zero",
                "value": bz_me,
                "baseline": bz_op,
                "delta": r1(bz_me - bz_op),
                "threshold": f">= {THRESHOLDS['zero_boost_weakness_min_pct']}%",
                "sample_size": n_boost,
                "confidence": confidence_for(n_boost),
                "evidence": f"{bz_me}% at 0 boost vs {bz_op}% opp ({n_boost} replays)",
            })

    # 6. Comeback resilience
    if len(all_comebacks) >= THRESHOLDS["comeback_strength_min_count"]:
        top_cb = all_comebacks[0]
        total_games = n_rep + logged_summary["completed"]
        strengths.append({
            "id": "comeback_resilience",
            "title": "Strong Comeback Mentality",
            "metric": "comebacks",
            "value": len(all_comebacks),
            "baseline": THRESHOLDS["comeback_strength_min_count"],
            "delta": len(all_comebacks) - THRESHOLDS["comeback_strength_min_count"],
            "threshold": f">= {THRESHOLDS['comeback_strength_min_count']} wins from {THRESHOLDS['comeback_min_deficit']}+ goal deficit",
            "sample_size": total_games,
            "confidence": confidence_for(total_games),
            "evidence": f"{len(all_comebacks)} comebacks from 2+ down (best: {top_cb['low_score']} -> {top_cb['final_score']})",
        })

    # 7. Blown leads (weakness)
    if len(all_blown_leads) >= 1:
        worst = all_blown_leads[0]
        total_games = n_rep + logged_summary["completed"]
        sev = min(95, 70 + 10 * len(all_blown_leads) + 5 * worst["max_lead"])
        clk = f" ({worst['peak_clock_s']}s left)" if worst.get("peak_clock_s") is not None else ""
        weaknesses.append({
            "id": "blown_leads",
            "title": "Blown Multi-Goal Leads",
            "severity": sev,
            "metric": "blown_leads",
            "value": len(all_blown_leads),
            "baseline": 0,
            "delta": len(all_blown_leads),
            "threshold": f">= 1 loss after leading by {THRESHOLDS['blown_lead_min_margin']}+",
            "sample_size": total_games,
            "confidence": confidence_for(total_games),
            "evidence": f"{len(all_blown_leads)} blown leads (worst: led {worst['peak_score']}{clk}, lost {worst['final_score']})",
        })

    # 8. Own goals conceded (weakness)
    og_pct = overall.get("our_own_goal_pct")
    our_og = overall.get("our_own_goals", 0)
    if og_pct is not None and og_pct >= THRESHOLDS["own_goal_weakness_pct"] and our_og >= THRESHOLDS["own_goal_weakness_min_count"]:
        sev = min(90, 60 + int(og_pct * 1.5))
        ev = f"{our_og}/{overall['conceded_total']} conceded ({og_pct}%) in replays"
        if logged_summary["completed_own_goals"] > 0:
            ev += f" + {logged_summary['completed_own_goals']} in logged matches"
        weaknesses.append({
            "id": "own_goals_conceded",
            "title": "High Own-Goal Rate",
            "severity": sev,
            "metric": "our_own_goal_pct",
            "value": og_pct,
            "baseline": THRESHOLDS["own_goal_weakness_pct"],
            "delta": r1(og_pct - THRESHOLDS["own_goal_weakness_pct"]),
            "threshold": f">= {THRESHOLDS['own_goal_weakness_pct']}% of conceded",
            "sample_size": n_rep,
            "confidence": confidence_for(n_rep),
            "evidence": ev,
        })

    # 9. 1v1 touch share (weakness or strength)
    ts_1v1 = logged_summary["duel_touch_share_pct"]
    n_1v1 = logged_summary["duel_completed"]
    if ts_1v1 is not None and n_1v1 >= THRESHOLDS["touch_share_1v1_min_matches"]:
        if ts_1v1 <= THRESHOLDS["touch_share_1v1_weakness_max_pct"]:
            sev = min(85, 55 + int((50.0 - ts_1v1) * 3))
            ev = f"{ts_1v1}% across {n_1v1} logged 1v1s"
            if logged_summary["duel_touch_share_losses_pct"] is not None and logged_summary["duel_touch_share_wins_pct"] is not None:
                ev += f" ({logged_summary['duel_touch_share_losses_pct']}% in losses vs {logged_summary['duel_touch_share_wins_pct']}% in wins)"
            weaknesses.append({
                "id": "low_1v1_touch_share",
                "title": "Low 1v1 Ball Share",
                "severity": sev,
                "metric": "duel_touch_share_pct",
                "value": ts_1v1,
                "baseline": 50.0,
                "delta": r1(ts_1v1 - 50.0),
                "threshold": f"<= {THRESHOLDS['touch_share_1v1_weakness_max_pct']}%",
                "sample_size": n_1v1,
                "confidence": confidence_for(n_1v1),
                "evidence": ev,
            })
        elif ts_1v1 >= THRESHOLDS["touch_share_1v1_strength_min_pct"]:
            strengths.append({
                "id": "touch_control_1v1",
                "title": "Dominant 1v1 Ball Control",
                "metric": "duel_touch_share_pct",
                "value": ts_1v1,
                "baseline": 50.0,
                "delta": r1(ts_1v1 - 50.0),
                "threshold": f">= {THRESHOLDS['touch_share_1v1_strength_min_pct']}%",
                "sample_size": n_1v1,
                "confidence": confidence_for(n_1v1),
                "evidence": f"{ts_1v1}% touch share across {n_1v1} logged 1v1s",
            })

    # 10. Boost waste (weakness)
    bw_me, bw_op = me.get("boost_waste_pct"), opp.get("boost_waste_pct")
    if bw_me is not None and bw_op is not None and n_boost > 0:
        bw_delta = r1(bw_me - bw_op)
        if bw_me >= THRESHOLDS["boost_waste_weakness_min_pct"] and bw_delta >= THRESHOLDS["boost_waste_weakness_delta_pp"]:
            sev = min(80, 50 + int((bw_me - 15.0) * 2.5))
            weaknesses.append({
                "id": "boost_waste",
                "title": "High Boost Waste",
                "severity": sev,
                "metric": "boost_waste_pct",
                "value": bw_me,
                "baseline": bw_op,
                "delta": bw_delta,
                "threshold": f">= {THRESHOLDS['boost_waste_weakness_min_pct']}% and +{THRESHOLDS['boost_waste_weakness_delta_pp']} pp vs opp",
                "sample_size": n_boost,
                "confidence": confidence_for(n_boost),
                "evidence": f"{bw_me}% wasted vs {bw_op}% opp ({n_boost} replays with boost)",
            })

    # 11. Deep positioning (weakness) - rotation-aware (v1.4.0):
    # in team modes, defensive-third time spent as last man while a teammate is forward, or while
    # the ball is in our defensive third, is good rotation and is excluded. Only the remaining
    # ("unjustified") defensive-third time counts. 1v1 replays keep the original metric.
    rot_rows = [r for r in replay_rows if (r.get("rotation") or {}).get("applicable")]
    team_rows = [r for r in replay_rows if r.get("mode") != "1v1"]
    rotation_adjusted = bool(team_rows) and len(rot_rows) >= max(1, int(0.5 * len(team_rows)))
    unjust_share = None
    if rotation_adjusted:
        num = den = 0.0
        for r in team_rows:
            rot = r.get("rotation") or {}
            d3 = float((r.get("me") or {}).get("def_third") or 0.0)
            if rot.get("applicable"):
                just = float(rot.get("pct_justified_of_def_third") or 0.0) / 100.0
                num += d3 * (1.0 - just)
            else:
                num += d3
            den += 1.0
        unjust_share = r1(num / den) if den else None
    def_me, def_op = me.get("def_third"), opp.get("def_third")
    if rotation_adjusted and unjust_share is not None and def_me is not None:
        # scale: judge deep positioning on the unjustified part only
        if unjust_share < THRESHOLDS["deep_pos_def_third_min_pct"] * 0.5:
            def_me = min(def_me, unjust_share)
    mid_me, mid_op = me.get("mid_third"), opp.get("mid_third")
    if None not in (def_me, def_op, mid_me, mid_op):
        def_delta = r1(def_me - def_op)
        mid_deficit = r1(mid_op - mid_me)
        if (
            def_me >= THRESHOLDS["deep_pos_def_third_min_pct"]
            and def_delta >= THRESHOLDS["deep_pos_def_delta_pp"]
            and mid_deficit >= THRESHOLDS["deep_pos_mid_deficit_pp"]
        ):
            sev = min(75, 45 + int((def_me - 43.0) * 3))
            weaknesses.append({
                "id": "deep_positioning",
                "title": "Sits Too Deep in Defense",
                "severity": sev,
                "metric": "def_third",
                "value": def_me,
                "baseline": def_op,
                "delta": def_delta,
                "threshold": f"def >= {THRESHOLDS['deep_pos_def_third_min_pct']}%, +{THRESHOLDS['deep_pos_def_delta_pp']} pp vs opp",
                "sample_size": n_cmp,
                "confidence": confidence_for(n_cmp),
                "evidence": f"{def_me}% def third (opp {def_op}%), {mid_me}% mid third (opp {mid_op}%)",
            })

    # Sort weaknesses by descending severity, then id; strengths by fixed rule order.
    weaknesses.sort(key=lambda w: (-w["severity"], w["id"]))

    # Build prioritized training plan from triggered weaknesses + maintenance drill.
    drills = []
    for idx, w in enumerate(weaknesses, start=1):
        spec = DRILL_CATALOG.get(w["id"])
        if spec:
            drills.append({
                "priority": idx,
                "id": spec["id"],
                "weakness_id": w["id"],
                "title": spec["title"],
                "summary": spec["summary"],
                "target": spec["target"],
                "codes": list(spec["codes"]),
                "evidence": w["evidence"],
                "confidence": w["confidence"],
            })
    if strengths:
        spec = DRILL_CATALOG["maintain_strengths"]
        drills.append({
            "priority": len(drills) + 1,
            "id": spec["id"],
            "weakness_id": None,
            "title": spec["title"],
            "summary": spec["summary"],
            "target": spec["target"],
            "codes": list(spec["codes"]),
            "evidence": f"{len(strengths)} active strengths to keep sharp",
            "confidence": confidence_for(n_rep),
        })

    # Key comparison bars for kiosk display.
    bars_vs_opp = []
    for label, key, unit, better in (
        ("Def Third", "def_third", "%", "neutral"),
        ("Behind Ball", "behind_ball", "%", "neutral"),
        ("Supersonic", "pct_supersonic", "%", "higher"),
        ("In Air", "pct_air", "%", "higher"),
        ("0 Boost", "boost_pct_zero", "%", "lower"),
        ("Boost Waste", "boost_waste_pct", "%", "lower"),
        ("Saves / G", "saves", "", "higher"),
    ):
        mv = me.get(key)
        ov = opp.get(key)
        if mv is not None and ov is not None:
            bars_vs_opp.append({
                "label": label,
                "key": key,
                "me": mv,
                "opp": ov,
                "unit": unit,
                "better": better,
            })

    # Data quality notes.
    notes = []
    if n_rep > 0 and overall["win_rate_pct"] is not None and overall["win_rate_pct"] >= THRESHOLDS["sample_bias_win_rate_pct"]:
        notes.append(
            f"Saved replays skew toward wins ({overall['wins']}/{n_rep} = {overall['win_rate_pct']}%), so replay averages reflect stronger games."
        )
    if excluded_opp:
        notes.append(
            f"{len(excluded_opp)} replay(s) excluded from opponent comparisons due to missing opposing-team players."
        )
    if 0 < n_boost < n_rep:
        notes.append(f"Boost metrics available in {n_boost} of {n_rep} replays.")

    input_hash = _compute_input_hash(replay_rows, logged_matches, me_names)

    return {
        "version": VERSION,
        "input_hash": input_hash,
        "player": display_name,
        "date_range": date_range,
        "sample": {
            "replays": n_rep,
            "replays_compared": n_cmp,
            "replays_with_boost": n_boost,
            "replay_wins": overall["wins"],
            "replay_losses": overall["losses"],
            "logged_matches_total": logged_summary["total"],
            "logged_matches_completed": logged_summary["completed"],
            "logged_1v1_completed": logged_summary["duel_completed"],
        },
        "overall": overall,
        "by_mode": by_mode,
        "by_result": by_result,
        "logged_matches": logged_summary,
        "blown_leads": all_blown_leads,
        "comebacks": all_comebacks,
        "bars_vs_opp": bars_vs_opp,
        "strengths": strengths,
        "weaknesses": weaknesses,
        "drills": drills,
        "data_quality": {
            "excluded_from_opponent_comparison": excluded_opp,
            "notes": notes,
        },
        "thresholds": THRESHOLDS,
    }


def write_playstyle_json(data_dir, out_path=None, **kwargs):
    """Compute playstyle analysis and atomically write playstyle.json."""
    data_dir = os.path.expanduser(data_dir)
    out_path = out_path or os.path.join(data_dir, "playstyle.json")
    result = analyze_playstyle(data_dir, **kwargs)
    tmp = out_path + ".tmp"
    os.makedirs(os.path.dirname(os.path.abspath(out_path)), exist_ok=True)
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(result, f, ensure_ascii=False, indent=2)
        f.write("\n")
    os.replace(tmp, out_path)
    return result


def format_report_text(res):
    """Render a deterministic plain-text report from analyze_playstyle() output."""
    lines = []
    s = res["sample"]
    dr = res["date_range"]
    lines.append(f"Rocket League Playstyle Report — {res['player']} (v{res['version']})")
    lines.append(f"Hash: {res['input_hash'][:16]}  |  Range: {dr['earliest'] or '?'} .. {dr['latest'] or '?'}")
    lines.append(
        f"Sample: {s['replays']} replays ({s['replay_wins']}W-{s['replay_losses']}L, "
        f"{s['replays_compared']} vs opp, {s['replays_with_boost']} boost) | "
        f"{s['logged_matches_completed']}/{s['logged_matches_total']} completed match logs ({s['logged_1v1_completed']} 1v1)"
    )
    lines.append("")

    lines.append("KEY METRICS VS OPPONENTS")
    for b in res["bars_vs_opp"]:
        u = b["unit"]
        lines.append(f"  {b['label']:<13} {res['player']}: {b['me']}{u}   Opp: {b['opp']}{u}")
    lines.append("")

    lines.append(f"STRENGTHS ({len(res['strengths'])})")
    if not res["strengths"]:
        lines.append("  (none triggered)")
    for st in res["strengths"]:
        lines.append(f"  + [{st['confidence']}] {st['title']}: {st['evidence']}  (rule: {st['threshold']}, n={st['sample_size']})")
    lines.append("")

    lines.append(f"WEAKNESSES ({len(res['weaknesses'])})")
    if not res["weaknesses"]:
        lines.append("  (none triggered)")
    for wk in res["weaknesses"]:
        lines.append(
            f"  - [{wk['confidence']}, sev={wk['severity']}] {wk['title']}: {wk['evidence']}  "
            f"(rule: {wk['threshold']}, n={wk['sample_size']})"
        )
    lines.append("")

    lines.append("PRIORITIZED TRAINING PLAN")
    for drl in res["drills"]:
        codes = ", ".join(f"{c['name']} [{c['code']}]" for c in drl["codes"]) if drl["codes"] else "Free Play / Match Focus"
        lines.append(f"  {drl['priority']}. {drl['title']} — target: {drl['target']}")
        lines.append(f"     {drl['summary']}")
        lines.append(f"     Drills: {codes}")
    lines.append("")

    if res["data_quality"]["notes"]:
        lines.append("DATA NOTES")
        for note in res["data_quality"]["notes"]:
            lines.append(f"  * {note}")
    return "\n".join(lines) + "\n"


def main(argv=None):
    ap = argparse.ArgumentParser(description="Deterministic Rocket League playstyle analyzer")
    ap.add_argument("--data", default=os.environ.get("RL_STATS_DIR", "~/rl-stats"), help="Stats data directory")
    ap.add_argument("--player", action="append", default=None, help="Player name(s) to analyze (repeatable)")
    ap.add_argument("--json", action="store_true", help="Output JSON instead of text report")
    ap.add_argument("--write", default=None, help="Also write JSON to this path")
    args = ap.parse_args(argv)

    res = analyze_playstyle(args.data, player_names=args.player)
    if args.write:
        tmp = args.write + ".tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(res, f, ensure_ascii=False, indent=2)
            f.write("\n")
        os.replace(tmp, args.write)

    if args.json:
        sys.stdout.write(json.dumps(res, ensure_ascii=False, indent=2) + "\n")
    else:
        sys.stdout.write(format_report_text(res))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
