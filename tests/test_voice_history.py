import copy
import os
import sys
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "voice"))
import rl_voice_intents as vi


class Source:
    def get(self, path):
        assert path == "/timeline?key=A"
        return {
            "found": True,
            "own_rank": {"tier_name": "Platinum III", "playlist": "Ranked Standard"},
            "realtime": {"car": {"air_pct": 17}, "boost": {"avg": 50}},
            "my_team": "Orange",
            "teams": {"0": {"name": "Blue"}, "1": {"name": "Orange"}},
            "players": [{"name": "Opponent", "team": 0}, {"name": "Me", "team": 1}],
        }


def data():
    return {"state": {
        "in_match": False, "guid": None,
        "teams": {"0": {"name": "Blue", "score": 0}, "1": {"name": "Orange", "score": 0}},
        "players": [], "realtime": {"mode": "empty"}, "session": {"count": 0, "matches": []},
        "recent": {"matches": [
            {"result": "L", "gf": 1, "ga": 2, "start": "2026-12-30 18:00:00", "guid": "Z", "key": "Z"},
            {"result": "W", "gf": 5, "ga": 3, "start": "2026-12-30 19:57:44", "guid": "A", "key": "A",
             "playlist": "Ranked Standard", "completed": True},
        ], "wins": 1, "losses": 1},
    }}


class VoiceHistoryTest(unittest.TestCase):
    def ask(self, text, d, source=None):
        return vi.handle_text(text, source, data=d)["answer"]

    def test_idle_score_uses_saved_match(self):
        for text in ("what is the score", "time left"):
            self.assertEqual(self.ask(text, data()), "No match is running. You won the last match 5 to 3.")

    def test_active_match_keeps_live_score(self):
        d = data()
        d["state"].update(in_match=True, clock=90, realtime={"team": 1})
        self.assertEqual(self.ask("what is the score", d), "It's tied 0 to 0, with 1 minute and 30 seconds left.")

    def test_no_history(self):
        d = data()
        d["state"]["recent"] = {}
        self.assertEqual(self.ask("what is the score", d), "No match is running. I don't have a finished match yet.")
        self.assertEqual(self.ask("last match", d), "I don't have a finished match yet.")

    def test_other_intents(self):
        d = data()
        src = Source()
        self.assertEqual(self.ask("how am i doing", d, src), "Last match: air time 17 percent, average boost 50.")
        self.assertEqual(self.ask("last match", d, src), "You won the last match 5 to 3 in Ranked Standard.")
        self.assertIn("1 win and 1 loss", self.ask("session record", d, src))
        self.assertEqual(self.ask("my rank", d, src), "Your last recorded rank is Platinum III in Ranked Standard.")
        self.assertIn("Opponent", self.ask("who is", d, src))

    def test_session_fallback(self):
        d = data()
        s = d["state"]
        s["recent"] = {}
        s["session"] = {"count": 0, "last": {"result": "L", "teams": ["Blue", "Orange"],
                                            "score": [4, 2], "my_team": "Orange"}}
        self.assertEqual(self.ask("what is the score", d), "No match is running. You lost the last match 2 to 4.")
        self.assertIn("2 to 4", self.ask("last match", d))
        self.assertIn("2 to 4", self.ask("session record", d))


if __name__ == "__main__":
    unittest.main()
