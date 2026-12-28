"""Shared configuration loader for rl-companion.

Precedence (highest to lowest):
  1. Environment variables (RL_STATS_HOST, RL_ME_NAMES, etc.)
  2. JSON config file (RL_CONFIG env var, ./config.json, or <data_dir>/config.json)
  3. Sensible OS-aware defaults (Linux/Proton Steam AppId 252950, or Windows Documents)
"""
import json
import os
import shutil

BASE_DIR = os.path.dirname(os.path.abspath(__file__))

if os.name == "nt":
    _DEFAULT_TAGAME = os.path.expanduser("~/Documents/My Games/Rocket League/TAGame")
else:
    _DEFAULT_TAGAME = os.path.expanduser(
        "~/.local/share/Steam/steamapps/compatdata/252950/pfx/drive_c/"
        "users/steamuser/Documents/My Games/Rocket League/TAGame"
    )

DEFAULTS = {
    "stats_host": "127.0.0.1",
    "stats_port": 49123,
    "data_dir": "~/rl-stats",
    "web_bind": "0.0.0.0",
    "web_port": 8095,
    "web_allow": [
        "127.0.0.0/8",
        "10.0.0.0/8",
        "172.16.0.0/12",
        "192.168.0.0/16",
        "100.64.0.0/10",
    ],
    "player_names": [],
    "player_ids": [],
    "player_steam_ids": [],
    "launch_log": os.path.join(_DEFAULT_TAGAME, "Logs", "Launch.log"),
    "demos_dir": os.path.join(_DEFAULT_TAGAME, "Demos"),
    "rrrocket_bin": "~/.local/bin/rrrocket",
    "sounds_dir": "",
    "enable_enrichment": True,
    "max_initial_replays": 20,
}


def _load_json_config():
    candidates = []
    if os.environ.get("RL_CONFIG"):
        candidates.append(os.path.expanduser(os.environ["RL_CONFIG"]))
    candidates.append(os.path.join(BASE_DIR, "config.json"))
    data_dir = os.path.expanduser(os.environ.get("RL_STATS_DIR", DEFAULTS["data_dir"]))
    candidates.append(os.path.join(data_dir, "config.json"))
    for path in candidates:
        if os.path.isfile(path):
            try:
                with open(path, "r", encoding="utf-8") as f:
                    data = json.load(f)
                if isinstance(data, dict):
                    return data
            except (OSError, ValueError):
                pass
    return {}


def _csv_env(name, fallback):
    raw = os.environ.get(name)
    if raw is not None:
        return [x.strip() for x in raw.split(",") if x.strip()]
    if isinstance(fallback, str):
        return [x.strip() for x in fallback.split(",") if x.strip()]
    return [str(x).strip() for x in (fallback or []) if str(x).strip()]


def _bool_env(name, fallback):
    raw = os.environ.get(name)
    if raw is None:
        return bool(fallback)
    return raw.strip().lower() not in ("0", "false", "no", "off", "")


_CFG = dict(DEFAULTS)
_CFG.update(_load_json_config())

STATS_HOST = os.environ.get("RL_STATS_HOST", str(_CFG["stats_host"]))
STATS_PORT = int(os.environ.get("RL_STATS_PORT", str(_CFG["stats_port"])))
DATA_DIR = os.path.expanduser(os.environ.get("RL_STATS_DIR", str(_CFG["data_dir"])))

WEB_BIND = os.environ.get("RL_SCOREBOARD_BIND", str(_CFG["web_bind"]))
WEB_PORT = int(os.environ.get("RL_SCOREBOARD_PORT", str(_CFG["web_port"])))
WEB_ALLOW = _csv_env("RL_SCOREBOARD_ALLOW", _CFG["web_allow"])

ME_NAMES_LIST = _csv_env("RL_ME_NAMES", _CFG["player_names"])
ME_NAMES = set(ME_NAMES_LIST)
ME_IDS = set(_csv_env("RL_ME_IDS", _CFG["player_ids"]))
ME_STEAM_IDS = set(_csv_env("RL_ME_STEAM_IDS", _CFG["player_steam_ids"]))
for _pid in ME_IDS:
    _parts = _pid.split("|")
    if len(_parts) >= 2 and _parts[0].lower() == "steam" and _parts[1]:
        ME_STEAM_IDS.add(_parts[1])

ME_DISPLAY = ME_NAMES_LIST[0] if ME_NAMES_LIST else "You"

LAUNCH_LOG = os.path.expanduser(os.environ.get("RL_LAUNCH_LOG", str(_CFG["launch_log"])))
DEMOS_DIR = os.path.expanduser(os.environ.get("RL_DEMOS_DIR", str(_CFG["demos_dir"])))

_rr_cfg = os.path.expanduser(os.environ.get("RRROCKET_BIN", str(_CFG["rrrocket_bin"])))
RRROCKET_BIN = _rr_cfg if os.path.isfile(_rr_cfg) else (shutil.which("rrrocket") or _rr_cfg)

ENABLE_ENRICHMENT = _bool_env("RL_ENABLE_ENRICHMENT", _CFG["enable_enrichment"])
MAX_INITIAL_REPLAYS = int(os.environ.get("RL_MAX_INITIAL_REPLAYS", str(_CFG["max_initial_replays"])))

SOUNDS_DIR = os.path.expanduser(os.environ.get("RL_SOUNDS_DIR", str(_CFG.get("sounds_dir") or os.path.join(BASE_DIR, "sounds"))))
