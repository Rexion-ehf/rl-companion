import os
import sys
import tempfile
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from rl_realtime import Realtime


class RealtimeTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.logs = []
        self.identity = lambda: ({"Me"}, set())
        self.rt = Realtime(self.tmp.name, self.identity, self.logs.append)
        self.rt.handle("MatchCreated", {"MatchGuid": ""})
        self.rt.handle("MatchInitialized", {"MatchGuid": "A"})

    def tearDown(self):
        self.tmp.cleanup()

    def tick(self, ball=0, replay=False, me=None, guid="A"):
        player = {"Name": "Me", "TeamNum": 1, "bHasCar": True, "Speed": 40}
        player.update(me or {})
        self.rt.handle("UpdateState", {
            "MatchGuid": guid,
            "Players": [player, {"Name": "Other", "TeamNum": 0}],
            "Game": {"Ball": {"TeamNum": ball}, "bReplay": replay},
        })

    def hit(self, z, name="Me"):
        self.rt.handle("BallHit", {"MatchGuid": "A", "Players": [{"Name": name, "TeamNum": 1}],
                                  "Ball": {"Location": {"Y": -100, "Z": z}, "PostHitSpeed": 60}})

    def test_realtime_values_and_replays(self):
        self.tick(255, me={"bOnGround": True, "Boost": 90})
        self.tick(1, me={"bOnGround": True, "bOnWall": True, "Boost": 30})
        self.tick(0, me={"Speed": 82, "bSupersonic": True})
        self.tick(0, replay=True, me={"Boost": 100})
        self.tick(255, me={"bDemolished": True, "bHasCar": False})
        for z in (93, 139.9, 140, 642):
            self.hit(z)
        self.hit(700, name="Other")
        s = self.rt.snapshot()
        self.assertEqual(s["mode"], "live")
        self.assertEqual(s["possession"]["own_pct"], 50.0)
        self.assertEqual(s["possession"]["opp_pct"], 50.0)
        self.assertEqual(s["boost"]["avg"], 40.0)
        self.assertEqual(s["boost"]["zero_pct"], 33.3)
        self.assertEqual(s["boost"]["high_pct"], 33.3)
        self.assertEqual(s["touches"], {"total": 4, "ground": 2, "air": 2, "low_air": 1, "high_air": 1})
        self.assertEqual(s["car"]["air_pct"], 33.3)
        self.assertEqual(s["car"]["wall_pct"], 33.3)
        self.assertEqual(s["car"]["ground_pct"], 33.3)
        self.assertEqual(s["car"]["supersonic_pct"], 33.3)
        self.assertEqual(s["car"]["avg_speed_kmh"], 54.0)

    def test_persistence_probe_and_new_match(self):
        self.tick(1, me={"bOnGround": True, "Boost": 80})
        self.rt.handle("BoostPickup", {"MatchGuid": "A", "Player": {"Name": "Me", "TeamNum": 1}})
        self.rt.handle("MatchEnded", {"MatchGuid": "A"})
        self.rt.handle("MatchDestroyed", {"MatchGuid": "A"})
        self.rt.handle("UpdateState", {"MatchGuid": "A", "Players": [{"Name": "Me", "TeamNum": 1}],
                                      "Game": {"bHasWinner": True}})
        self.assertEqual(self.rt.snapshot()["mode"], "last")
        self.assertEqual(len([x for x in self.logs if x.startswith("FieldProbe ")]), 1)
        self.assertEqual(self.rt.probe_snapshot()["BoostPickup"]["BMG"], 1)
        restored = Realtime(self.tmp.name, self.identity, self.logs.append)
        self.assertEqual(restored.snapshot(), self.rt.snapshot())
        self.assertIsNotNone(restored.get_history("A"))
        self.rt.handle("MatchCreated", {"MatchGuid": "B"})
        self.assertEqual(self.rt.snapshot()["ticks"], 0)

    def test_missing_vehicle_telemetry(self):
        self.rt.handle("UpdateState", {"MatchGuid": "A",
                                      "Players": [{"Name": "Me", "TeamNum": 1, "Boost": 50}],
                                      "Game": {"Ball": {"TeamNum": 1}}})
        s = self.rt.snapshot()
        self.assertIsNone(s["car"])
        self.assertEqual(s["boost"]["avg"], 50.0)


if __name__ == "__main__":
    unittest.main()
