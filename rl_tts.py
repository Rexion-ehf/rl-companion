#!/usr/bin/env python3
"""User-space Piper TTS helper + deterministic end-of-match weakness callout."""
import hashlib
import os
import subprocess
import tempfile
import time
try:
    import rl_config
except Exception:
    rl_config = None

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
PIPER_BIN = os.environ.get("RL_PIPER_BIN", os.path.join(BASE_DIR, ".tts-venv", "bin", "piper"))
PIPER_MODEL = os.environ.get("RL_PIPER_MODEL", os.path.join(BASE_DIR, "tts-models", "en_US-ryan-low.onnx"))
TTS_CACHE_DIR = os.environ.get("RL_TTS_CACHE", os.path.join(BASE_DIR, "tts_cache"))


def tts_available():
    return os.path.isfile(PIPER_BIN) and os.path.isfile(PIPER_MODEL)


def synthesize_wav(text):
    """Synthesize text to WAV bytes (cached on disk). Returns bytes or None."""
    text = (text or "").strip()[:320]
    if not text or not tts_available():
        return None
    os.makedirs(TTS_CACHE_DIR, exist_ok=True)
    key = hashlib.sha256(text.encode("utf-8")).hexdigest()[:20]
    cache_path = os.path.join(TTS_CACHE_DIR, f"{key}.wav")
    if os.path.isfile(cache_path) and os.path.getsize(cache_path) > 44:
        with open(cache_path, "rb") as f:
            return f.read()
    with tempfile.NamedTemporaryFile(suffix=".wav", delete=False) as tf:
        tmp_wav = tf.name
    try:
        subprocess.run(
            [PIPER_BIN, "--model", PIPER_MODEL, "--output_file", tmp_wav],
            input=(text + "\n").encode("utf-8"),
            check=True, timeout=15,
            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
        )
        with open(tmp_wav, "rb") as f:
            data = f.read()
        tmp_c = cache_path + ".tmp"
        with open(tmp_c, "wb") as f:
            f.write(data)
        os.replace(tmp_c, cache_path)
        return data
    except Exception:
        return None
    finally:
        if os.path.exists(tmp_wav):
            try:
                os.unlink(tmp_wav)
            except OSError:
                pass


def _live_is_team_match(live_state, me):
    """True for team matches (2v2/3v3/private with teammates), False for 1v1."""
    try:
        pl = int(live_state.get("playlist"))
    except (TypeError, ValueError):
        pl = None
    team = me.get("team")
    teammates = False
    opponents = 0
    for p in live_state.get("players") or []:
        if p is me or not isinstance(p, dict):
            continue
        pt = p.get("team")
        if team in (0, 1) and pt == team:
            teammates = True
        elif pt in (0, 1) and pt != team:
            opponents += 1
    if teammates:
        return True
    if pl in (1, 10):          # Casual Duel, Ranked Duel
        return False
    if pl in (2, 3, 4, 11, 12, 13):   # casual/ranked team playlists; teammate may have left
        return True
    return opponents > 1


def build_end_callout(replay=None, live_state=None, air_avg_10=None):
    """Deterministic end-of-match call-out: 1-2 clearest weaknesses + 1 positive."""
    weaknesses = []
    positives = []
    result = None
    score = [0, 0]
    source = "live"

    if replay and isinstance(replay, dict):
        source = "replay"
        review = None
        if replay.get("rotation") is not None:
            try:
                import rl_replay_analyzer
                review = rl_replay_analyzer.build_replay_review(replay, air_avg_10)
            except Exception:
                review = None
        score = replay.get("score") or [0, 0]
        result = replay.get("result")
        me = next((p for p in (replay.get("players") or []) if p.get("is_me")), None)
        if me:
            pos = me.get("positioning") or {}
            air = me.get("air") or {}
            spd = me.get("speed") or {}
            bst = me.get("boost") or {}
            ha = float(air.get("pct_high_air") or 0.0)
            la = float(air.get("pct_low_air") or 0.0)
            def3 = float(pos.get("pct_def_third") or 0.0)
            off3 = float(pos.get("pct_off_third") or 0.0)
            zero_b = float(bst.get("pct_zero") or 0.0)
            shots = int(me.get("shots") or 0)
            saves = int(me.get("saves") or 0)
            goals = int(me.get("goals") or 0)
            demos = int(me.get("demos") or 0)
            super_p = float(spd.get("pct_supersonic") or 0.0)

            ha_ref = float(air_avg_10) if air_avg_10 is not None else 4.5
            # Weaknesses (ordered by priority)
            if ha < max(2.5, ha_ref - 1.0):
                weaknesses.append((100 - ha, f"Low high-air time ({ha:.1f}% vs {ha_ref:.1f}% avg) — challenge earlier in the air."))
            if def3 >= 46.0:
                weaknesses.append((def3, f"Too much time in defensive third ({def3:.0f}%) — push up after clears."))
            if zero_b >= 18.0:
                weaknesses.append((zero_b * 2, f"Ran out of boost too often ({zero_b:.0f}% at zero boost) — grab small pads."))
            if shots <= 1:
                weaknesses.append((55, f"Only {shots} shot{'s' if shots != 1 else ''} on target — look for more shots on net."))
            if off3 < 18.0:
                weaknesses.append((45, f"Low offensive pressure ({off3:.0f}% in attacking third)."))
            if super_p < 5.0:
                weaknesses.append((35, f"Slow rotation speed ({super_p:.1f}% supersonic)."))

            # Positives
            if ha >= max(5.0, ha_ref + 0.8):
                positives.append(f"Strong aerial presence: {ha:.1f}% high-air time!")
            if goals >= 2:
                positives.append(f"Clinical finishing with {goals} goals.")
            if saves >= 2:
                positives.append(f"Solid defense with {saves} saves.")
            if demos >= 2:
                positives.append(f"Physical play with {demos} demolitions.")
            if def3 <= 36.0 and off3 >= 28.0:
                positives.append(f"Great forward pressure ({off3:.0f}% attacking third).")
            if not positives:
                positives.append(f"Good air work ({ha + la:.1f}% total air time)." if (ha + la) >= 20 else "Kept competing to the final whistle.")

        if isinstance(review, dict):
            weaknesses = [(100 - i, w) for i, w in enumerate(review.get("weaknesses") or [])]
            positives = list(review.get("positives") or [])

    elif live_state and isinstance(live_state, dict):
        teams = live_state.get("teams") or {}
        b_sc = int((teams.get(0) or teams.get("0") or {}).get("score") or 0)
        o_sc = int((teams.get(1) or teams.get("1") or {}).get("score") or 0)
        score = [b_sc, o_sc]
        me = next((p for p in (live_state.get("players") or []) if (p.get("name") in (rl_config.ME_NAMES if rl_config else set()))), None)
        live_air = live_state.get("live_air") or {}
        if me:
            my_team = me.get("team")
            if my_team in (0, 1):
                my_sc = b_sc if my_team == 0 else o_sc
                opp_sc = o_sc if my_team == 0 else b_sc
                result = "W" if my_sc > opp_sc else ("L" if my_sc < opp_sc else "D")
            shots = int(me.get("shots") or 0)
            saves = int(me.get("saves") or 0)
            goals = int(me.get("goals") or 0)
            demos = int(me.get("demos") or 0)
            ha = (live_air.get("air") or {}).get("pct_high_air")
            def3 = (live_air.get("positioning") or {}).get("pct_def_third")
            if ha is not None and ha < 4.0 and (live_air.get("touches") or 0) >= 5:
                weaknesses.append((90, f"Low high-air touches ({ha:.1f}%) — go up earlier for aerials."))
            # Live touch data has no teammate positions, so defensive touches are only
            # judged in 1v1. In team matches they may be deliberate last-man cover.
            if (not _live_is_team_match(live_state, me) and def3 is not None and def3 >= 48.0
                    and (live_air.get("touches") or 0) >= 5):
                weaknesses.append((70, f"Spent {def3:.0f}% of touches in defensive third — push forward faster."))
            if shots <= 1:
                weaknesses.append((60, f"Only {shots} shot{'s' if shots != 1 else ''} — take more chances on net."))
            if result == "L" and saves == 0:
                weaknesses.append((50, "Zero saves recorded — rotate back-post earlier on defense."))
            if goals >= 2:
                positives.append(f"Sharp finishing with {goals} goals.")
            elif saves >= 2:
                positives.append(f"Big defensive stops with {saves} saves.")
            elif demos >= 2:
                positives.append(f"Heavy pressure with {demos} demos.")
            elif result == "W":
                positives.append("Nice win — keep that momentum going!")
            else:
                positives.append("Good effort — check the replay to spot the next step.")

    weaknesses.sort(key=lambda x: -x[0])
    w_list = [w[1] for w in weaknesses[:2]]
    if not w_list:
        w_list = ["No major weakness flagged — push your high-air challenges even further."]
    pos_txt = positives[0] if positives else "Solid match overall."

    res_word = "Victory" if result == "W" else ("Defeat" if result == "L" else "Match over")
    speech_parts = [f"{res_word}, {score[0]} to {score[1]}."]
    speech_parts.append("Focus area: " + " ".join(w_list))
    speech_parts.append("Positive: " + pos_txt)
    speech_text = " ".join(speech_parts)

    return {
        "id": int(time.time() * 1000),
        "ts": time.strftime("%H:%M:%S"),
        "result": result,
        "score": score,
        "source": source,
        "weaknesses": w_list,
        "positive": pos_txt,
        "speech_text": speech_text,
    }
