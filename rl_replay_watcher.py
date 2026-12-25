#!/usr/bin/env python3
"""Background watcher for Rocket League .replay files.

Polls the Proton Demos folder (read-only!), waits for new .replay files to finish
writing (stable size), parses them via rl_replay_analyzer.py, saves
~/rl-stats/replays/<id>.analysis.json, and maintains ~/rl-stats/replays/index.json.
"""
import json
import os
import threading
import time

import rl_config
import rl_replay_analyzer

DEFAULT_DEMOS_DIR = os.path.expanduser(
    "~/.local/share/Steam/steamapps/compatdata/252950/pfx/drive_c/users/"
    "steamuser/Documents/My Games/Rocket League/TAGame/Demos"
)


def find_demos_dir():
    env_dir = os.environ.get("RL_DEMOS_DIR")
    if env_dir and os.path.isdir(env_dir):
        return env_dir
    if os.path.isdir(DEFAULT_DEMOS_DIR):
        return DEFAULT_DEMOS_DIR
    base = os.path.expanduser("~/.local/share/Steam/steamapps/compatdata/252950/pfx/drive_c/users")
    if os.path.isdir(base):
        for root, dirs, _ in os.walk(base):
            for d in dirs:
                if d.lower() in ("demos", "demosepic") and "backup" not in root.lower():
                    cand = os.path.join(root, d)
                    if "rocket league" in cand.lower():
                        return cand
    return DEFAULT_DEMOS_DIR


def _index_entry(a):
    me = next((p for p in (a.get("players") or []) if p.get("is_me")), None)
    opps = [p["name"] for p in (a.get("players") or []) if not p.get("is_me")]
    return {
        "id": a.get("id"),
        "file": a.get("file"),
        "date": a.get("date"),
        "date_display": a.get("date_display"),
        "analyzed_at": a.get("analyzed_at"),
        "match_guid": a.get("match_guid"),
        "map": a.get("map"),
        "arena_name": a.get("arena_name"),
        "playlist_id": a.get("playlist_id"),
        "playlist_name": a.get("playlist_name"),
        "team_size": a.get("team_size"),
        "score": a.get("score"),
        "my_name": a.get("my_name"),
        "my_team": a.get("my_team"),
        "result": a.get("result"),
        "duration_s": a.get("duration_s"),
        "overtime": a.get("overtime"),
        "opponents": opps,
        "linked_match": a.get("linked_match"),
        "me_summary": {
            "score": me["score"],
            "goals": me["goals"],
            "saves": me["saves"],
            "shots": me["shots"],
            "touches": me["touches"],
            "avg_kmh": me["speed"]["avg_kmh"],
            "avg_boost": me["boost"]["avg"],
            "behind_ball": me["positioning"]["pct_behind_ball"],
        } if me else None,
    }


class ReplayWatcher:
    def __init__(self, stats_dir, demos_dir=None, on_analyzed=None, log=print, max_initial=None, poll_sec=3.0):
        self.stats_dir = os.path.expanduser(stats_dir)
        self.replays_dir = os.path.join(self.stats_dir, "replays")
        self.index_path = os.path.join(self.replays_dir, "index.json")
        self.demos_dir = demos_dir or find_demos_dir()
        self.on_analyzed = on_analyzed
        self.log = log
        self.max_initial = rl_config.MAX_INITIAL_REPLAYS if max_initial is None else max_initial
        self.poll_sec = poll_sec
        self._stop = threading.Event()
        self._lock = threading.Lock()
        self._pending = {}   # path -> (size, first_seen_or_stable_ts)
        self._failed = {}    # path -> mtime_ns
        self._thread = None
        os.makedirs(self.replays_dir, exist_ok=True)

    def analysis_path(self, rid):
        safe = "".join(c for c in rid if c.isalnum() or c in "-_")
        return os.path.join(self.replays_dir, f"{safe}.analysis.json")

    def rebuild_index(self):
        entries = []
        try:
            for fn in os.listdir(self.replays_dir):
                if not fn.endswith(".analysis.json"):
                    continue
                p = os.path.join(self.replays_dir, fn)
                try:
                    with open(p) as f:
                        a = json.load(f)
                    entries.append(_index_entry(a))
                except Exception:
                    continue
        except OSError:
            pass
        entries.sort(key=lambda e: e.get("date") or "", reverse=True)
        payload = {"updated": time.time(), "demos_dir": self.demos_dir, "count": len(entries), "replays": entries}
        tmp = self.index_path + ".tmp"
        with open(tmp, "w") as f:
            json.dump(payload, f, ensure_ascii=False)
        os.replace(tmp, self.index_path)
        return payload

    def list_replays(self):
        if not os.path.exists(self.index_path):
            return self.rebuild_index()
        try:
            with open(self.index_path) as f:
                return json.load(f)
        except Exception:
            return self.rebuild_index()

    def get_replay(self, rid=None):
        if not rid or rid == "latest":
            idx = self.list_replays()
            recs = idx.get("replays") or []
            if not recs:
                return None
            rid = recs[0]["id"]
        p = self.analysis_path(rid)
        if not os.path.exists(p):
            return None
        with open(p) as f:
            return json.load(f)

    def find_by_guid(self, guid):
        if not guid:
            return None
        idx = self.list_replays()
        for r in idx.get("replays") or []:
            if r.get("match_guid") == guid or (r.get("linked_match") or {}).get("guid") == guid:
                return r["id"]
        return None

    def _scan_files(self):
        if not os.path.isdir(self.demos_dir):
            return []
        files = []
        try:
            with os.scandir(self.demos_dir) as it:
                for entry in it:
                    if entry.is_file() and entry.name.lower().endswith(".replay"):
                        try:
                            st = entry.stat()
                            files.append((st.st_mtime, st.st_size, st.st_mtime_ns, entry.path, entry.name))
                        except OSError:
                            pass
        except OSError:
            pass
        files.sort(key=lambda x: x[0], reverse=True)
        return files

    def _process_one(self, path, mtime_ns, notify=False):
        stem = os.path.splitext(os.path.basename(path))[0]
        ap = self.analysis_path(stem)
        if os.path.exists(ap):
            return False
        if self._failed.get(path) == mtime_ns:
            return False
        try:
            t0 = time.time()
            analysis = rl_replay_analyzer.analyze_replay(path, self.stats_dir)
            rid = analysis.get("id") or stem
            out_path = self.analysis_path(rid)
            tmp = out_path + ".tmp"
            with open(tmp, "w") as f:
                json.dump(analysis, f, ensure_ascii=False)
            os.replace(tmp, out_path)
            dt = time.time() - t0
            self.log(f"replay analyzed: {rid} ({analysis.get('arena_name')}, {analysis.get('score')}) in {dt:.2f}s")
            self.rebuild_index()
            if notify and self.on_analyzed:
                try:
                    self.on_analyzed(analysis)
                except Exception as e:
                    self.log(f"replay callback error: {e!r}")
            return True
        except Exception as e:
            self._failed[path] = mtime_ns
            self.log(f"replay parse error ({os.path.basename(path)}): {e!r}")
            return False

    def initial_scan(self):
        files = self._scan_files()[: self.max_initial]
        processed = 0
        for _, size, mtime_ns, path, _ in files:
            if self._stop.is_set():
                break
            if size < 1024:
                continue
            if self._process_one(path, mtime_ns, notify=False):
                processed += 1
        self.rebuild_index()
        return processed

    def _loop(self):
        self.log(f"replay watcher started (demos={self.demos_dir})")
        try:
            n = self.initial_scan()
            if n:
                self.log(f"replay watcher initial scan processed {n} replay(s)")
        except Exception as e:
            self.log(f"replay initial scan error: {e!r}")

        while not self._stop.wait(self.poll_sec):
            try:
                files = self._scan_files()[: self.max_initial]
                now_t = time.time()
                seen_paths = set()
                for _, size, mtime_ns, path, _ in files:
                    seen_paths.add(path)
                    stem = os.path.splitext(os.path.basename(path))[0]
                    if os.path.exists(self.analysis_path(stem)):
                        self._pending.pop(path, None)
                        continue
                    if self._failed.get(path) == mtime_ns or size < 1024:
                        continue
                    prev = self._pending.get(path)
                    if prev is None or prev[0] != size:
                        self._pending[path] = (size, now_t)
                    elif now_t - prev[1] >= 2.0:
                        self._pending.pop(path, None)
                        self._process_one(path, mtime_ns, notify=True)
                for p in list(self._pending):
                    if p not in seen_paths:
                        self._pending.pop(p, None)
            except Exception as e:
                self.log(f"replay watcher poll error: {e!r}")

    def start(self):
        if self._thread and self._thread.is_alive():
            return
        self._thread = threading.Thread(target=self._loop, daemon=True, name="rl-replay-watcher")
        self._thread.start()

    def stop(self):
        self._stop.set()


if __name__ == "__main__":
    w = ReplayWatcher("~/rl-stats")
    print("Demos dir:", w.demos_dir)
    n = w.initial_scan()
    idx = w.list_replays()
    print(f"Processed {n} new replays; total indexed: {idx['count']}")
    for r in idx["replays"][:10]:
        print(f"  {r['date_display']}  {r['id']}  {r['score']}  {r['result']}  {r['arena_name']}  vs {r['opponents']}  linked={bool(r['linked_match'])}")
