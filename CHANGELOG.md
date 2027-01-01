# Changelog

All notable changes to RL Companion are documented in this file.

The format is based on [Keep a Changelog](https://keepachangelog.com/en/1.1.0/),
and this project adheres to [Semantic Versioning](https://semver.org/spec/v2.0.0.html).

The project version lives in the [`VERSION`](VERSION) file. The deterministic playstyle
analyzer keeps its own algorithm version (`rl_playstyle.VERSION`), which is independent
of the project version.

## [1.4.1] - 2027-01-01

### Changed
- The live end-of-match call-out no longer reports defensive-third touches as a weakness in team matches (2v2/3v3), because live data does not include teammate positions. The warning is kept for 1v1.

## [1.4.0] - 2027-01-01

### Changed
- Replay review is now rotation-aware in 2v2 and 3v3. Per-frame car positions of the whole team decide who is first man and who is last man. Time spent in the defensive third as last man while a teammate is forward, or while the ball is in the defensive third, counts as good rotation or defending and is no longer reported as "too much time in defensive third". Low offensive presence is only flagged when the player was not holding the last-man role.
- Team-mode reviews flag real rotation errors instead: the whole team caught up-field with nobody back, double commits, cutting into a teammate's play, chasing the ball while a teammate is already on it, and staying back while a teammate is already back.
- 1v1 replays keep the previous individual rules.
- The Playstyle "sits too deep" rule ignores justified last-man defensive time in team modes.
- The Replay tab shows the replay review (weaknesses, positive, rotation summary).
- Replay analysis only happens for `.replay` files in the Demos folder, i.e. replays saved in the game. With the in-game auto-save option off, that means only replays you save yourself.

## [1.3.1] - 2026-12-31

### Fixed
- Voice commands for the score and remaining time now read the last saved match when no match is active, including after a logger restart.
- Other voice answers fall back to saved matches when live data is missing.
- Replaced the microphone button's emoji with an inline SVG icon so it renders on the Raspberry Pi without an emoji font.

## [1.3.0] - 2026-12-31

### Added
- Optional offline push-to-talk voice control for the Raspberry Pi kiosk (`voice/`): Pi-side service with Vosk speech recognition, USB microphone auto-detection, mic button and answer overlay on the kiosk, spoken answers through piper. See "Voice control (optional)" in the README.

## [1.2.1] - 2026-12-29

### Added
- Live now panel on the Live tab: ball possession, boost management, air and ground touch counts, and actual car air time, supersonic time and average speed.
- Persistent last-match real-time statistics and one FieldProbe log line per match describing available telemetry fields.
- Real-time car air time in Air & Positioning when the game provides vehicle telemetry.

### Fixed
- Live Air & Positioning now updates its touch-based positioning and ball-speed values during a match.

### Changed
- Updated README, all kiosk screenshots and hero image, with reproducible screenshot scripts. Demo mode now includes real-time telemetry and 3D replays.

## [1.2.0] - 2026-12-29

### Added
- Original generated announcer clips with red and gold overlays: Flawless Victory, Fatality, Babality, Finish Him! and Toasty!
- SFX TEST cycles through all announcer clips.
- Sound effects and end-of-match coaching are queued so they do not overlap; victory announcements play before the coaching voice.

### Fixed
- Documented reduced HDMI output for USB-powered Raspberry Pi displays that reset when playing loud audio.

## [1.1.3] - 2026-12-29

### Changed
- **Live tab:** all text in Air & Positioning now uses normal font weight at the same font sizes.
- Made the player strip one line taller, with slightly larger player names, scores and stats. Moved previous-match information to its own line and added boost and touches for your player when available.

## [1.1.2] - 2026-12-29

### Changed
- **Live tab:** removed the Events panel and expanded Air & Positioning to use its space, with wider, taller bars and larger high-contrast labels and values.
- At the start of a match, Air & Positioning shows a clear waiting-for-first-touch status and labels any values from the previous replay until live touches arrive.

## [1.1.1] - 2026-12-28

### Fixed
- **Demo sounds never fired:** the demolition handler never called the demo-sound trigger, so no demo announcer clip was ever requested. It is now called for every demolition, so clips play when you demo someone or get demoed.

### Added
- **SFX TEST and VOICE TEST buttons** next to the SFX and VOICE toggles. SFX TEST plays annihilated.wav and VOICE TEST speaks a sample debrief through /tts. An on-screen status shows "playing", "played OK", or the exact play() rejection or media error.
- **Audio unlock on first tap:** the first pointer, touch, mouse or key interaction resumes the audio context, which helps desktop browsers that block autoplay.
- Playback errors are no longer swallowed; a failed demo clip or voice debrief shows its error on screen.

## [1.1.0] - 2026-12-28

### Added
- **3D Replay viewer:** new 3D Replay mode inside the Replay tab (and ?view=replay3d), backed by GET /replay3d (rl_replay_3d.py, cached *.3d.json at 12 fps) and locally vendored Three.js + OrbitControls (/static/). Includes wireframe pitch, goals, car/ball meshes, Play/Pause, scrubber with goal & demo markers, 0.5x/1x/2x/4x speed, mouse/touchpad/touchscreen orbit & pinch-zoom, camera presets (Free, Top, Side, Behind Car), trails (Off/Ball/Players/Both, 2s/5s/15s/Full), floor-projected heatmaps (Ball/You/All/Blue/Orange), and per-player visibility toggles.
- **Live tab Air & Positioning panel:** replaces Boost & Touches on the Live tab with compact Replay-style horizontal bars for the local player (Air with highlighted High Air %, Thirds, Halves, and Ball Speed/Speed), auto-updating from live BallHit contact positions during a match (falling back to the latest analyzed replay between matches) plus a 10-match High Air trend marker.
- **Expanded have-played-before history:** rl_kiosk_data.head_to_head() now scans all local .replay headers in the Demos folder (cached in replay_players_cache.json) in addition to logged matches, deduplicated and tagged by source (replays vs logs), shown on Live player cards.
- **End-of-match weakness call-out & voice debrief:** deterministic post-match full-screen overlay (1-2 weaknesses + 1 positive) with optional server-side Piper TTS (GET /tts, rl_tts.py, toggleable via ?voice=0 or the top-bar VOICE button).
- **Demo announcer sound effects:** plays Quake-style announcer clips from /sounds/ (annihilated, denied, dominated, double_kill, triple_kill, rampage, humiliation) on demolitions, with a user-overridable folder (RL_SOUNDS_DIR / sounds_dir) and ?sound=0 / SFX toggle.

### Fixed
- **Last match timeline chart:** fixed missing flex height CSS on #lm-tl-svg so the timeline chart fills the full panel height at 1024x600 and larger screens.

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

[1.2.1]: https://github.com/Rexion-ehf/rl-companion/releases/tag/v1.2.1
[1.0.0]: https://github.com/Rexion-ehf/rl-companion/releases/tag/v1.0.0
[0.1.0]: https://github.com/Rexion-ehf/rl-companion/commit/4575ba5
