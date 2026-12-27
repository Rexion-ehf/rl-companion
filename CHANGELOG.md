# Changelog

All notable changes to RL Companion are documented in this file.

The format is based on [Keep a Changelog](https://keepachangelog.com/en/1.1.0/),
and this project adheres to [Semantic Versioning](https://semver.org/spec/v2.0.0.html).

The project version lives in the [`VERSION`](VERSION) file. The deterministic playstyle
analyzer keeps its own algorithm version (`rl_playstyle.VERSION`), which is independent
of the project version.

## [1.0.0] - 2026-12-27

First tagged release. RL Companion is in daily use; this release gathers everything built
between 24 and 27 December 2026.

### Added
- **Versioning:** `VERSION` file as the single source of truth (read by `rl_version.py`). The logger writes the version to `logger.log` at startup, `/state` includes a `version` field, `GET /version` returns the project and playstyle versions, and the kiosk shows the version in its bottom-right corner.
- **Demo mode for screenshots and trying the UI:** `python3 demo/serve_demo.py` serves the kiosk with a bundled demo dataset (`demo/data/`) that uses fictional player names and no real platform IDs. Add `&demo_live=1` to show the Live tab as a match in progress.
- **Live tab timeline:** match timeline chart of goals, demos, shots and saves on the match clock (with overtime), an event list with a legend, and a boost & touches table. Backed by `GET /timeline`.
- **Boost columns:** per-team average boost shown as faint columns inside the timeline chart (15-second buckets, 0–100 scale on the right), plus per-player boost stats (average, time at 0, estimated used/collected).
- **Recent W/L trend:** strip of the last 15 results with the current streak. Tap a W/L chip to open that match in the Live layout; tap LIVE (or the same chip) to go back.
- **Playstyle:** deterministic, rule-based playstyle analyzer (`rl_playstyle.py`, algorithm v1.0.0), `GET /playstyle`, and a Playstyle kiosk tab with strengths, weaknesses, key stats vs. opponents and training drills. Recomputed automatically after matches and replays.
- **Raspberry Pi touch kiosk:** `/kiosk` laid out for a 7" 1024×600 touchscreen, with setup notes for Chromium in kiosk mode on a Raspberry Pi.

### Changed
- **Live tab layout:** all player cards in a single row in the middle, with the timeline chart below.
- **All kiosk tabs redesigned** in the Live tab style: Overview (MMR chart, today's W–L, opponents you can tap for head-to-head), Session, Last match (same layout as Live, with timeline and boost), Opponents (tappable rows and paging), Replay and Playstyle. Larger tab buttons for touch.
- Kiosk font sizes scale with the screen size.

## [0.1.0] - 2026-12-25

Initial public version (untagged).

### Added
- Stats API logger: connects to Rocket League's built-in Stats API over TCP and writes per-match JSONL logs, summaries and `index.jsonl` (Easy Anti-Cheat safe, no BakkesMod).
- Own rank and MMR tracking from `Launch.log`.
- Live scoreboard (`/`) and touch kiosk (`/kiosk`) on port 8095 with Live, Overview, Session, Last match, Replay and Opponents tabs, Server-Sent Events, optional tab auto-rotation and cursor hiding.
- Head-to-head history against opponents and with teammates (`/h2h`).
- Automatic `.replay` analysis with `rrrocket`: positioning, speed, air time, boost, touches, demos, goal timeline and field heatmaps.
- Optional background opponent rank and creator lookup.
- Shared configuration via `config.json` and environment variables (`rl_config.py`).
- Example `systemd --user` service.

[1.0.0]: https://github.com/Rexion-ehf/rl-companion/releases/tag/v1.0.0
[0.1.0]: https://github.com/Rexion-ehf/rl-companion/commit/4575ba5
