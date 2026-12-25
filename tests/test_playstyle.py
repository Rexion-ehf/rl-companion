#!/usr/bin/env python3
"""Deterministic unit tests for rl_playstyle.py."""
import json
import os
import shutil
import tempfile
import unittest

import rl_playstyle


def _make_replay(rid, date_str, my_team=0, score=(4, 2), result="W", include_opp=True, boost=True, our_og=0):
    players = [
        {
            "name": "TestPlayer",
            "team": my_team,
            "is_me": True,
            "online_id": "10001",
            "score": 600,
            "goals": score[my_team],
            "assists": 0,
            "saves": 3,
            "shots": 5,
            "demos": 0,
            "touches": 40,
            "active_s": 300.0,
            "speed": {"avg_kmh": 51.0, "pct_supersonic": 15.0, "pct_boost_speed": 38.0, "pct_slow": 47.0},
            "air": {"pct_ground": 72.0, "pct_low_air": 23.0, "pct_high_air": 5.0},
            "positioning": {"pct_def_third": 50.0, "pct_mid_third": 26.0, "pct_off_third": 24.0, "pct_own_half": 63.0, "pct_behind_ball": 74.0},
            "boost": {
                "avg": 54.0, "per_min": 320.0, "used": 1000.0, "wasted": 250.0,
                "pct_zero": 5.0, "pct_full": 10.0, "big_pads": 15, "small_pads": 45,
            } if boost else {"avg": 0, "per_min": 0, "used": 0, "wasted": 0, "pct_zero": 0, "pct_full": 0, "big_pads": 0, "small_pads": 0},
        }
    ]
    if include_opp:
        players.append({
            "name": "OppOne",
            "team": 1 - my_team,
            "is_me": False,
            "online_id": "20001",
            "score": 320,
            "goals": score[1 - my_team],
            "assists": 0,
            "saves": 1,
            "shots": 3,
            "demos": 0,
            "touches": 35,
            "active_s": 300.0,
            "speed": {"avg_kmh": 46.0, "pct_supersonic": 8.0, "pct_boost_speed": 35.0, "pct_slow": 57.0},
            "air": {"pct_ground": 80.0, "pct_low_air": 17.0, "pct_high_air": 3.0},
            "positioning": {"pct_def_third": 42.0, "pct_mid_third": 33.0, "pct_off_third": 25.0, "pct_own_half": 58.0, "pct_behind_ball": 70.0},
            "boost": {
                "avg": 50.0, "per_min": 310.0, "used": 1000.0, "wasted": 160.0,
                "pct_zero": 15.0, "pct_full": 16.0, "big_pads": 16, "small_pads": 35,
            } if boost else {"avg": 0, "per_min": 0, "used": 0, "wasted": 0, "pct_zero": 0, "pct_full": 0, "big_pads": 0, "small_pads": 0},
        })
    else:
        # Team-assignment quirk: opponent erroneously on my_team.
        players.append({
            "name": "QuirkOpp",
            "team": my_team,
            "is_me": False,
            "online_id": "20002",
            "score": 300,
            "goals": 2,
            "assists": 0,
            "saves": 1,
            "shots": 3,
            "demos": 0,
            "touches": 30,
            "active_s": 300.0,
            "speed": {"avg_kmh": 45.0, "pct_supersonic": 7.0, "pct_boost_speed": 35.0, "pct_slow": 58.0},
            "air": {"pct_ground": 80.0, "pct_low_air": 18.0, "pct_high_air": 2.0},
            "positioning": {"pct_def_third": 40.0, "pct_mid_third": 35.0, "pct_off_third": 25.0, "pct_own_half": 55.0, "pct_behind_ball": 68.0},
            "boost": {"avg": 0, "per_min": 0, "used": 0, "wasted": 0, "pct_zero": 0, "pct_full": 0, "big_pads": 0, "small_pads": 0},
        })

    goals = []
    for i in range(score[my_team]):
        goals.append({
            "frame": 100 + i * 50, "time_s": 30.0 + i * 20, "clock_s": 270 - i * 20,
            "overtime": False, "scorer": "TestPlayer", "scorer_team": my_team,
            "is_me": True, "own_goal": False,
        })
    for i in range(score[1 - my_team]):
        goals.append({
            "frame": 400 + i * 50, "time_s": 150.0 + i * 20, "clock_s": 150 - i * 20,
            "overtime": False, "scorer": "OppOne", "scorer_team": 1 - my_team,
            "is_me": False, "own_goal": i < our_og,
        })
    return {
        "version": 1, "id": rid, "date": date_str, "date_display": date_str[:16],
        "playlist_name": "Ranked Doubles", "team_size": 2,
        "score": list(score), "my_name": "TestPlayer", "my_team": my_team,
        "result": result, "duration_s": 300.0, "overtime": False,
        "players": players, "goals": goals,
    }


def _write_match_jsonl(path, ts, goals_seq, my_hits, opp_hits, winner_team):
    events = [
        {"ts": ts, "Event": "UpdateStateSnapshot", "Data": {
            "MatchGuid": "G1",
            "players": [{"name": "TestPlayer", "team": 0}, {"name": "Rival", "team": 1}],
        }},
    ]
    for _ in range(my_hits):
        events.append({"ts": ts, "Event": "BallHit", "Data": {"Players": [{"Name": "TestPlayer"}]}})
    for _ in range(opp_hits):
        events.append({"ts": ts, "Event": "BallHit", "Data": {"Players": [{"Name": "Rival"}]}})
    for idx, (team, clk) in enumerate(goals_seq):
        events.append({"ts": ts, "Event": "ClockUpdatedSeconds", "Data": {"TimeSeconds": clk, "bOvertime": False}})
        scorer = "TestPlayer" if team == 0 else "Rival"
        events.append({"ts": ts, "Event": "GoalScored", "Data": {
            "GoalSpeed": 80.0,
            "Scorer": {"Name": scorer, "TeamNum": team},
            "BallLastTouch": {"Player": {"Name": scorer, "TeamNum": team}},
        }})
    events.append({"ts": ts, "Event": "MatchEnded", "Data": {"WinnerTeamNum": winner_team}})
    with open(path, "w", encoding="utf-8") as f:
        for ev in events:
            f.write(json.dumps(ev) + "\n")


class PlaystyleDeterminismTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="rl_ps_test_")
        os.makedirs(os.path.join(self.tmp, "replays"))
        # 2 normal replays with boost + 1 quirk replay without opposing team
        r1 = _make_replay("REP1", "2026-12-20 12:00:00", score=(4, 2), result="W", include_opp=True, boost=True, our_og=1)
        r2 = _make_replay("REP2", "2026-12-21 12:00:00", score=(3, 2), result="W", include_opp=True, boost=True, our_og=1)
        r3 = _make_replay("REP3", "2026-12-22 12:00:00", score=(4, 2), result="W", include_opp=False, boost=False, our_og=0)
        for r in (r1, r2, r3):
            with open(os.path.join(self.tmp, "replays", f"{r['id']}.analysis.json"), "w", encoding="utf-8") as f:
                json.dump(r, f)
        # 3 logged 1v1 matches: 1 blown 3-0 lead, 1 comeback from 0-2, 1 clean win; low touch share overall (~40%)
        _write_match_jsonl(
            os.path.join(self.tmp, "20261225-100000_M1.jsonl"),
            "2026-12-25T10:00:00+00:00",
            [(0, 250), (0, 200), (0, 150), (1, 100), (1, 80), (1, 60), (1, 20)],
            my_hits=30, opp_hits=60, winner_team=1,
        )
        _write_match_jsonl(
            os.path.join(self.tmp, "20261225-101000_M2.jsonl"),
            "2026-12-25T10:10:00+00:00",
            [(1, 260), (1, 220), (0, 160), (0, 100), (0, 30)],
            my_hits=45, opp_hits=55, winner_team=0,
        )
        _write_match_jsonl(
            os.path.join(self.tmp, "20261225-102000_M3.jsonl"),
            "2026-12-25T10:20:00+00:00",
            [(0, 240), (0, 120)],
            my_hits=45, opp_hits=65, winner_team=0,
        )

    def tearDown(self):
        shutil.rmtree(self.tmp, ignore_errors=True)

    def test_byte_identical_determinism(self):
        res1 = rl_playstyle.analyze_playstyle(self.tmp, player_names=["TestPlayer"], player_display="TestPlayer")
        res2 = rl_playstyle.analyze_playstyle(self.tmp, player_names=["TestPlayer"], player_display="TestPlayer")
        self.assertEqual(res1["input_hash"], res2["input_hash"])
        self.assertEqual(json.dumps(res1, ensure_ascii=False, indent=2), json.dumps(res2, ensure_ascii=False, indent=2))
        self.assertEqual(rl_playstyle.format_report_text(res1), rl_playstyle.format_report_text(res2))

    def test_expected_rules_and_quirk_exclusion(self):
        res = rl_playstyle.analyze_playstyle(self.tmp, player_names=["TestPlayer"], player_display="TestPlayer")
        self.assertEqual(res["version"], rl_playstyle.VERSION)
        self.assertEqual(res["sample"]["replays"], 3)
        self.assertEqual(res["sample"]["replays_compared"], 2)
        self.assertEqual(res["sample"]["replays_with_boost"], 2)
        self.assertEqual(len(res["data_quality"]["excluded_from_opponent_comparison"]), 1)
        self.assertEqual(res["data_quality"]["excluded_from_opponent_comparison"][0]["id"], "REP3")

        # Blown lead detected
        self.assertEqual(len(res["blown_leads"]), 1)
        self.assertEqual(res["blown_leads"][0]["max_lead"], 3)
        self.assertEqual(res["blown_leads"][0]["final_score"], "3-4")

        # Comeback detected
        self.assertEqual(len(res["comebacks"]), 1)
        self.assertEqual(res["comebacks"][0]["max_deficit"], 2)

        # Low confidence flagged for small sample (n=3 < 5)
        str_ids = {s["id"]: s for s in res["strengths"]}
        wk_ids = {w["id"]: w for w in res["weaknesses"]}
        self.assertIn("shot_conversion", str_ids)
        self.assertEqual(str_ids["shot_conversion"]["confidence"], "low")
        self.assertIn("supersonic_speed", str_ids)
        self.assertIn("low_zero_boost", str_ids)

        self.assertIn("blown_leads", wk_ids)
        self.assertIn("own_goals_conceded", wk_ids)
        self.assertIn("low_1v1_touch_share", wk_ids)
        self.assertIn("boost_waste", wk_ids)
        self.assertIn("deep_positioning", wk_ids)

        # Highest-severity weakness drives drill #1
        self.assertEqual(res["drills"][0]["weakness_id"], "blown_leads")

    def test_hash_changes_on_input_change(self):
        h1 = rl_playstyle.analyze_playstyle(self.tmp, player_names=["TestPlayer"])["input_hash"]
        _write_match_jsonl(
            os.path.join(self.tmp, "20261225-103000_M4.jsonl"),
            "2026-12-25T10:30:00+00:00",
            [(0, 200)],
            my_hits=50, opp_hits=50, winner_team=0,
        )
        h2 = rl_playstyle.analyze_playstyle(self.tmp, player_names=["TestPlayer"])["input_hash"]
        self.assertNotEqual(h1, h2)


if __name__ == "__main__":
    unittest.main()
