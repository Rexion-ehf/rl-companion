"""Single source of truth for the RL Companion project version (SemVer).

The version lives in the VERSION file next to this module. The deterministic
playstyle analyzer (rl_playstyle.VERSION) has its own, separate algorithm version.
"""
import os

_FALLBACK = "0.0.0+unknown"


def get_version():
    try:
        with open(os.path.join(os.path.dirname(os.path.abspath(__file__)), "VERSION"), encoding="utf-8") as f:
            v = f.read().strip()
        return v or _FALLBACK
    except OSError:
        return _FALLBACK


__version__ = get_version()
