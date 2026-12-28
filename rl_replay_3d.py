#!/usr/bin/env python3
"""Compact 3D replay extractor for Rocket League .replay files using rrrocket -n.

Produces a cached <id>.3d.json containing downsampled (~12 fps) ball and car
positions + yaw, player metadata, and goal/demo events for Three.js playback.
"""
import json
import math
import os
import subprocess
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
try:
    import rl_replay_analyzer as rra
except Exception:
    rra = None

import rl_config
RRROCKET_BIN = rl_config.RRROCKET_BIN
TARGET_FPS = 12.0
MIN_DT = 1.0 / TARGET_FPS


def _quat_yaw_deg(rot):
    if not rot:
        return 0
    x = float(rot.get("x") or 0.0)
    y = float(rot.get("y") or 0.0)
    z = float(rot.get("z") or 0.0)
    w = float(rot.get("w") or 1.0)
    siny = 2.0 * (w * z + x * y)
    cosy = 1.0 - 2.0 * (y * y + z * z)
    return int(round(math.degrees(math.atan2(siny, cosy))))


def extract_3d(replay_path, out_path=None):
    """Parse a .replay file via rrrocket -n and return compact 3D playback dict."""
    proc = subprocess.run(
        [RRROCKET_BIN, "-n", replay_path],
        capture_output=True, text=True, timeout=60, check=True,
    )
    raw = json.loads(proc.stdout)
    props = raw.get("properties") or {}
    net = raw.get("network_frames") or {}
    frames = net.get("frames") or []
    objs = raw.get("objects") or []

    rid = props.get("Id") or os.path.splitext(os.path.basename(replay_path))[0]
    pstats = props.get("PlayerStats") or []
    pstats_by_name = {}
    players = []
    name_to_idx = {}

    for ps in pstats:
        nm = ps.get("Name") or "Unknown"
        oid = str(ps.get("OnlineID") or "")
        tm = int(ps.get("Team") or 0)
        is_me = rra.is_me_player(nm, oid) if rra else (nm in rl_config.ME_NAMES)
        pstats_by_name[nm] = {"team": tm, "online_id": oid}
        if nm not in name_to_idx:
            name_to_idx[nm] = len(players)
            players.append({
                "idx": len(players),
                "name": nm,
                "team": tm,
                "is_me": is_me,
                "goals": int(ps.get("Goals") or 0),
                "assists": int(ps.get("Assists") or 0),
                "saves": int(ps.get("Saves") or 0),
                "shots": int(ps.get("Shots") or 0),
                "score": int(ps.get("Score") or 0),
            })

    # Goal headers -> frame index map
    goal_frames = {}
    for g in props.get("Goals") or []:
        gf = g.get("frame")
        if gf is not None:
            goal_frames[int(gf)] = {
                "scorer": g.get("PlayerName") or "?",
                "team": int(g.get("PlayerTeam") or 0),
            }

    team_actors = {}
    pri_info = {}
    car_to_pri = {}
    car_rb = {}
    ball_aid = None
    ball_rb = None
    ball_has_been_hit = False
    in_goal_replay = False

    sampled_frames = []
    events = []
    last_sample_t = -999.0
    start_t = None
    last_t = 0.0
    demo_dedup_t = -10.0

    for idx, fr in enumerate(frames):
        t = float(fr.get("time") or 0.0)
        if start_t is None:
            start_t = t
        last_t = t

        for da in fr.get("deleted_actors") or []:
            car_to_pri.pop(da, None)
            car_rb.pop(da, None)
            if da == ball_aid:
                ball_aid = None
                ball_rb = None

        for na in fr.get("new_actors") or []:
            aid = na["actor_id"]
            oname = objs[na["object_id"]] if na["object_id"] < len(objs) else ""
            if oname == "Archetypes.Teams.Team0":
                team_actors[aid] = 0
            elif oname == "Archetypes.Teams.Team1":
                team_actors[aid] = 1
            elif oname.startswith("Archetypes.Ball."):
                ball_aid = aid
            elif oname == "TAGame.Default__PRI_TA":
                pri_info.setdefault(aid, {"name": None, "team": None})

        for ua in fr.get("updated_actors") or []:
            aid = ua["actor_id"]
            oname = objs[ua["object_id"]] if ua["object_id"] < len(objs) else ""
            attr = ua.get("attribute") or {}

            if oname == "TAGame.GameEvent_Soccar_TA:bBallHasBeenHit":
                new_hit = bool(attr.get("Boolean"))
                if new_hit and not ball_has_been_hit:
                    in_goal_replay = False
                ball_has_been_hit = new_hit
            elif oname == "TAGame.GameEvent_TA:ReplicatedRoundCountDownNumber":
                in_goal_replay = False
            elif oname == "Engine.PlayerReplicationInfo:PlayerName":
                nm = attr.get("String")
                if nm:
                    p = pri_info.setdefault(aid, {"name": nm, "team": None})
                    p["name"] = nm
                    if nm in pstats_by_name and p["team"] is None:
                        p["team"] = pstats_by_name[nm]["team"]
                    if nm not in name_to_idx:
                        tm = p["team"] if p["team"] is not None else 0
                        is_me = rra.is_me_player(nm) if rra else (nm in rl_config.ME_NAMES)
                        name_to_idx[nm] = len(players)
                        players.append({
                            "idx": len(players), "name": nm, "team": tm, "is_me": is_me,
                            "goals": 0, "assists": 0, "saves": 0, "shots": 0, "score": 0,
                        })
            elif oname == "Engine.PlayerReplicationInfo:Team":
                ta = (attr.get("ActiveActor") or {}).get("actor")
                if ta in team_actors:
                    p = pri_info.setdefault(aid, {"name": None, "team": None})
                    p["team"] = team_actors[ta]
            elif oname == "Engine.Pawn:PlayerReplicationInfo":
                aa = attr.get("ActiveActor") or {}
                if aa.get("active") and aa.get("actor") is not None:
                    car_to_pri[aid] = aa["actor"]
            elif oname == "TAGame.RBActor_TA:ReplicatedRBState":
                rb = attr.get("RigidBody") or {}
                loc = rb.get("location")
                if loc:
                    pos = (
                        int(round(float(loc["x"]) / 10.0) * 10),
                        int(round(float(loc["y"]) / 10.0) * 10),
                        int(round(float(loc["z"]) / 10.0) * 10),
                        _quat_yaw_deg(rb.get("rotation")),
                    )
                    if aid == ball_aid:
                        ball_rb = pos[:3]
                    else:
                        car_rb[aid] = pos
            elif "ReplicatedDemolish" in oname:
                dem = attr.get("Demolish") or attr.get("DemolishExtended") or attr.get("DemolishFx") or {}
                if isinstance(dem, dict) and (t - demo_dedup_t) > 0.3:
                    att_id = (dem.get("attacker") or {}).get("actor") if isinstance(dem.get("attacker"), dict) else dem.get("attacker")
                    vic_id = (dem.get("victim") or {}).get("actor") if isinstance(dem.get("victim"), dict) else dem.get("victim")
                    att_pri = car_to_pri.get(att_id) if att_id is not None else None
                    vic_pri = car_to_pri.get(vic_id) if vic_id is not None else None
                    att_name = (pri_info.get(att_pri) or {}).get("name") or "?"
                    vic_name = (pri_info.get(vic_pri) or {}).get("name") or "?"
                    att_team = (pri_info.get(att_pri) or {}).get("team")
                    demo_dedup_t = t
                    events.append({
                        "t": round(t - start_t, 2),
                        "type": "demo",
                        "team": att_team if att_team in (0, 1) else 0,
                        "attacker": att_name,
                        "victim": vic_name,
                        "label": f"{att_name} demoed {vic_name}",
                    })

        if idx in goal_frames:
            g = goal_frames[idx]
            events.append({
                "t": round(t - start_t, 2),
                "type": "goal",
                "team": g["team"],
                "scorer": g["scorer"],
                "label": f"GOAL: {g['scorer']}",
            })
            in_goal_replay = True

        # Sample frame at TARGET_FPS (skip goal replay cutscenes)
        if not in_goal_replay and (t - last_sample_t) >= MIN_DT:
            cars = []
            seen_pidx = set()
            for cid, pos in car_rb.items():
                pri_aid = car_to_pri.get(cid)
                p = pri_info.get(pri_aid) if pri_aid is not None else None
                nm = p.get("name") if p else None
                if nm and nm in name_to_idx:
                    pidx = name_to_idx[nm]
                    if pidx not in seen_pidx:
                        seen_pidx.add(pidx)
                        cars.append([pidx, pos[0], pos[1], pos[2], pos[3]])
            if ball_rb or cars:
                bx, by, bz = ball_rb if ball_rb else (0, 0, 93)
                sampled_frames.append([round(t - start_t, 2), bx, by, bz, cars])
                last_sample_t = t

    b_sc = int(props.get("Team0Score") or 0)
    o_sc = int(props.get("Team1Score") or 0)
    me_p = next((p for p in players if p["is_me"]), None)
    result = None
    if me_p is not None:
        my_sc = b_sc if me_p["team"] == 0 else o_sc
        opp_sc = o_sc if me_p["team"] == 0 else b_sc
        result = "W" if my_sc > opp_sc else ("L" if my_sc < opp_sc else "D")

    arena = rra._arena_name(props.get("MapName")) if rra else (props.get("MapName") or "")
    dt_obj = rra._parse_replay_date(props.get("Date"), os.path.getmtime(replay_path)) if rra else None
    date_display = dt_obj.strftime("%d %b %H:%M") if dt_obj else (props.get("Date") or "")

    out = {
        "id": rid,
        "arena_name": arena,
        "date_display": date_display,
        "score": [b_sc, o_sc],
        "result": result,
        "duration_s": round(max(0.0, last_t - (start_t or 0.0)), 1),
        "fps": TARGET_FPS,
        "players": players,
        "events": events,
        "frames": sampled_frames,
    }
    if out_path:
        tmp = out_path + ".tmp"
        with open(tmp, "w") as f:
            json.dump(out, f, separators=(",", ":"))
        os.replace(tmp, out_path)
    return out


if __name__ == "__main__":
    p = sys.argv[1]
    res = extract_3d(p)
    print(f"id={res['id']} players={len(res['players'])} frames={len(res['frames'])} events={len(res['events'])} dur={res['duration_s']}s size={len(json.dumps(res, separators=(',',':')))}B")
