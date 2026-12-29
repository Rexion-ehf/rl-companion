# RL Companion

An all-in-one, local, Easy Anti-Cheat–safe Rocket League match logger, touch kiosk scoreboard, head-to-head tracker, and automatic `.replay` analyzer. Built Linux-first for Rocket League running under Steam Proton (AppId `252950`), with zero Python third-party dependencies.

![RL Companion Live tab on the 1024x600 touch kiosk (demo data)](docs/screenshots/kiosk-live.png)

*[Changelog](CHANGELOG.md) · current version in [VERSION](VERSION)*

## What it does

- **Live match logging (EAC-safe, no BakkesMod required):** Connects to Rocket League's built-in Stats API TCP feed (`127.0.0.1:49123`) and writes every match to a per-match JSONL log, a human-readable `.summary.txt`, and `index.jsonl`.
- **Own rank & MMR tracking:** Reads your queue tier and rating directly from Rocket League's `Launch.log` (`Matchmaking: PartyLeaderTier` / `PartyLeaderMMR`), tracking rank changes and session deltas without touching game files.
- **Touch kiosk & live scoreboard (`:8095`):** Serves a live scoreboard (`/`) and a full touch-friendly kiosk UI (`/kiosk`) designed for a 7" `1024×600` display (e.g. a Raspberry Pi 4 on your desk) with **Live**, **Overview**, **Session**, **Last match**, **Replay**, **Opponents** and **Playstyle** tabs, Server-Sent Events (`/events`), optional tab auto-rotation (`?rotate=15`), and cursor hiding (`?nocursor=1`). Font sizes scale with the screen.
- **Live match timeline:** The **Live** tab shows all players of both teams in one row, and below it a timeline chart of goals, demos, shots and saves on the match clock (including overtime), with per-team average **boost columns**, an event list with legend, and a boost & touches table. A strip of your **last 15 results (W/L)** shows your trend; tap a chip to reopen that match in the Live layout.
- **Live now:** During a match, the Live tab shows ball possession (based on the last team to touch), your average boost, time at 0 and above 80 boost, and counts of air and ground touches. When vehicle telemetry is available, it also shows actual time in the air, supersonic time and average car speed. Between matches it shows the last match.
- **Head-to-head history:** Tracks your record (`W–L`, goals, meeting count) against every opponent and with every teammate across all logged matches, surfacing live chips during matches and on the **Opponents** tab.
- **Automatic `.replay` analysis:** Watches the game's `Demos` folder for newly saved `.replay` files, parses them locally with [`rrrocket`](https://github.com/nickbabcock/rrrocket) (`--network-parse`), links each replay to its logged match by `MatchGUID`, and computes positioning (thirds, halves, behind-ball %), speed & supersonic %, air time, boost stats & pad pickups, touches, demos, goal timeline with last-touch / own-goal detection, and 24×32 player & ball field heatmaps.
- **Optional opponent enrichment:** Best-effort background lookup for opponent rank and a conservative Twitch/YouTube creator flag (cached locally; can be disabled for strictly offline use).

All screenshots are 1024×600 and use the bundled [demo dataset](demo/) (fictional player names).

![All kiosk tabs](docs/screenshots/kiosk-contact-sheet.png)

<p>
  <img src="docs/screenshots/kiosk-overview.png" alt="Overview tab with MMR chart, today's record and opponents" width="49%">
  <img src="docs/screenshots/kiosk-session.png" alt="Session tab with today's matches and rating trend" width="49%">
  <img src="docs/screenshots/kiosk-last.png" alt="Last match tab with timeline chart and boost columns" width="49%">
  <img src="docs/screenshots/kiosk-replay.png" alt="Replay analysis tab with field heatmap" width="49%">
  <img src="docs/screenshots/kiosk-opps.png" alt="Opponents tab with head-to-head records" width="49%">
  <img src="docs/screenshots/kiosk-playstyle.png" alt="Playstyle tab with strengths, weaknesses and drills" width="49%">
</p>

## Demo mode

To view the kiosk without Rocket League or any logged matches, run the demo server. It serves the same `kiosk.html` with a bundled dataset of fictional players:

```bash
python3 demo/serve_demo.py            # http://127.0.0.1:8096/kiosk?nocursor=1&view=live
```

Add `&demo_live=1` to show the Live tab as if a match were in progress. The demo never connects to the game or reads your match data.

## Version

The project version is stored in [VERSION](VERSION) (Semantic Versioning). It is written to `logger.log` at startup, returned by `GET /version` and in the `version` field of `GET /state`, and shown in the bottom-right corner of the kiosk. See [CHANGELOG.md](CHANGELOG.md). The playstyle analyzer has its own algorithm version.

## Requirements

- **Python 3.9+** (standard library only — no `pip install` required)
- **Rocket League** with the built-in Stats API enabled
- **[`rrrocket`](https://github.com/nickbabcock/rrrocket)** (optional, only required for `.replay` analysis)

## Quick start (Linux / Steam Proton)

### 1. Enable Rocket League's Stats API

Close Rocket League, then edit (or create) `TAStatsAPI.ini` inside your Proton prefix:

```
~/.local/share/Steam/steamapps/compatdata/252950/pfx/drive_c/users/steamuser/Documents/My Games/Rocket League/TAGame/Config/TAStatsAPI.ini
```

Add:

```ini
[StatsAPI.StatsAPIConfig]
PacketSendRate=10
```

When Rocket League launches, it opens a local TCP stats stream on `127.0.0.1:49123`. This is an official game feature and works in Ranked with Easy Anti-Cheat enabled.

*(On Windows, the same file lives at `%USERPROFILE%\Documents\My Games\Rocket League\TAGame\Config\TAStatsAPI.ini`.)*

### 2. Install `rrrocket` (optional, for replay analysis)

Download a release binary from [nickbabcock/rrrocket](https://github.com/nickbabcock/rrrocket/releases) (or install via `cargo install rrrocket`) and place it in `~/.local/bin/rrrocket` (or anywhere on your `PATH`).

### 3. Configure your player name & ID

Copy the example config and set your in-game name(s) and platform ID:

```bash
cp config.example.json config.json
```

Edit `config.json`:

```json
{
  "player_names": ["YourName", "[CLAN] YourName"],
  "player_ids": ["Steam|76561198000000000|0"],
  "data_dir": "~/rl-stats",
  "web_port": 8095
}
```

Setting `player_names` (and optionally `player_ids`) lets the logger, head-to-head tracker, replay analyzer, and kiosk know which player is you. All settings can also be overridden with environment variables (see [Configuration](#configuration)).

### 4. Run it

```bash
python3 rl_stats_logger.py
```

Open `http://localhost:8095/kiosk` (or `http://<your-lan-ip>:8095/kiosk`) in a browser.

To run it automatically in the background on Linux, install the included `systemd --user` unit:

```bash
mkdir -p ~/.config/systemd/user
cp systemd/rl-companion.service ~/.config/systemd/user/
# Adjust WorkingDirectory / ExecStart if you cloned elsewhere
systemctl --user daemon-reload
systemctl --user enable --now rl-companion.service
```

## Raspberry Pi 4 Touch Kiosk Setup

The `/kiosk` view is laid out for a 7" `1024×600` touchscreen (and scales to `800×480` as well). On a Raspberry Pi running Chromium in kiosk mode, point it at your gaming PC's LAN IP:

```bash
chromium-browser \
  --kiosk \
  --noerrdialogs \
  --disable-infobars \
  --no-first-run \
  --check-for-update-interval=31536000 \
  "http://<gaming-pc-ip>:8095/kiosk?nocursor=1&rotate=15"
```

Query parameters supported by `/kiosk`:

- `?nocursor=1` — hides the mouse cursor
- `?rotate=15` — auto-rotates tabs every `15` seconds when no match is live (pauses on touch and automatically snaps to **Live** when a match starts)

## Raspberry Pi HDMI Audio

If a USB-powered display resets when playing loud audio, reduce the Pi's HDMI output. Use a separate power supply for the display to restore full volume. The following `~/.asoundrc` routes audio to the second HDMI port (`vc4hdmi1`; use `vc4hdmi0` for the first):

```text
pcm.!default {
    type plug
    slave.pcm {
        type softvol
        slave.pcm "hdmi:CARD=vc4hdmi1,DEV=0"
        control {
            name "RL Kiosk Volume"
            card vc4hdmi1
        }
        min_dB -51.0
        max_dB 0.0
        resolution 256
    }
}
ctl.!default {
    type hw
    card vc4hdmi1
}
```

Play a silent stream once to create the control, then set the volume before starting audio. Restore this setting on each kiosk start if ALSA does not preserve it:

```bash
head -c 96000 /dev/zero | aplay -q -D default -t raw -f S16_LE -r 48000 -c 2
amixer -c vc4hdmi1 cset name='RL Kiosk Volume' 203,203
```

This sets the output to approximately 30% (-10.4 dB). To restore full output volume later, change both the control and any kiosk startup command that sets it to 255,255.

## Configuration

Settings are loaded in order of precedence: **environment variables** → **`config.json`** (`RL_CONFIG`, `./config.json`, or `<data_dir>/config.json`) → **OS-aware defaults**.

| JSON key | Environment variable | Default |
|---|---|---|
| `player_names` | `RL_ME_NAMES` (comma-separated) | `[]` |
| `player_ids` | `RL_ME_IDS` (comma-separated) | `[]` |
| `player_steam_ids` | `RL_ME_STEAM_IDS` (auto-parsed from `Steam\|...` IDs) | `[]` |
| `stats_host` | `RL_STATS_HOST` | `127.0.0.1` |
| `stats_port` | `RL_STATS_PORT` | `49123` |
| `data_dir` | `RL_STATS_DIR` | `~/rl-stats` |
| `web_bind` | `RL_SCOREBOARD_BIND` | `0.0.0.0` |
| `web_port` | `RL_SCOREBOARD_PORT` | `8095` |
| `web_allow` | `RL_SCOREBOARD_ALLOW` (comma-separated CIDRs) | Loopback, RFC 1918 LAN, CGNAT/Tailscale (`100.64.0.0/10`) |
| `launch_log` | `RL_LAUNCH_LOG` | Steam Proton `TAGame/Logs/Launch.log` (or Windows `Documents`) |
| `demos_dir` | `RL_DEMOS_DIR` | Steam Proton `TAGame/Demos` (or Windows `Documents`) |
| `rrrocket_bin` | `RRROCKET_BIN` | `~/.local/bin/rrrocket` (falls back to `PATH`) |
| `enable_enrichment` | `RL_ENABLE_ENRICHMENT` | `true` |
| `max_initial_replays` | `RL_MAX_INITIAL_REPLAYS` | `20` |

## HTTP & SSE Endpoints

| Endpoint | Description |
|---|---|
| `/` | Simple live scoreboard & last-match summary |
| `/kiosk` | Full touch kiosk UI (Live, Overview, Session, Last match, Replay, Opponents) |
| `/version` | Project version and playstyle algorithm version (JSON) |
| `/state` | Current live state, session stats, rank, H2H summary, replay metadata, the live match `timeline` and `recent` results (JSON) |
| `/timeline` | Timestamped events (goals, demos, shots, saves, assists) of the current match on the match clock, plus per-player boost samples (about 1/s) and boost stats (average, time at 0, estimated used/collected) and touches; keeps the last match after it ends (JSON) |
| `/events` | Server-Sent Events (SSE) live push stream |
| `/h2h` | Full head-to-head table, or `/h2h?name=<player>` / `/h2h?id=<platform_id>` |
| `/replays` | Index of analyzed replays (JSON) |
| `/replay` | Detailed analysis for a replay: `/replay?id=<replay_id>` or `/replay?guid=<match_guid>` |

## Project layout

- `rl_stats_logger.py` — Main daemon: Stats API TCP client, match logger, HTTP/SSE server
- `rl_config.py` — Shared configuration loader (env vars + `config.json` + defaults)
- `rl_kiosk_data.py` — Session aggregation, rank history, and head-to-head calculations
- `rl_enrich.py` — `Launch.log` rank parser and optional background opponent enrichment
- `rl_replay_analyzer.py` — `.replay` parser built on `rrrocket` (heatmaps, boost, positioning, goal last-touch)
- `rl_replay_watcher.py` — Background watcher for the `Demos` folder
- `kiosk.html` — Standalone zero-build touch kiosk frontend
- `VERSION`, `rl_version.py` — Project version (SemVer) and its loader
- `CHANGELOG.md` — Release history
- `demo/` — Demo server and demo dataset (fictional players) for screenshots and trying the UI
- `rl_playstyle.py` — Deterministic playstyle analyzer
- `systemd/rl-companion.service` — Example `systemd --user` service file

## Related projects

Other open-source projects solve parts of this workflow: [rl-h2h](https://github.com/Florentde29/rl-h2h) (Windows head-to-head overlay), [EAC-Broadcast-Overlay](https://github.com/spoody999/EAC-Broadcast-Overlay) (Stats API broadcast overlay), [rlcoach](https://github.com/treygoff24/rlcoach) and [rl-replay-viewer](https://github.com/manucabral/rl-replay-viewer) (replay analysis). RL Companion combines live EAC-safe logging, a LAN touch kiosk, head-to-head tracking, and automatic local replay analysis in one lightweight Linux-first service.

## License

MIT — see [LICENSE](LICENSE).

## Deterministic Playstyle Analyzer

`rl_playstyle.py` computes a deterministic, rule-based playstyle report from analyzed replays (`replays/*.analysis.json`) and Stats API match logs (`*.jsonl`). No LLM, no randomness, and no wall-clock timestamps are used: the same data always produces the exact same `input_hash`, JSON, and text output.

- **Recomputed automatically** on startup, after each newly analyzed replay, and after each finished match (`playstyle.json`).
- **HTTP endpoint**: `GET /playstyle`
- **Kiosk tab**: **Playstyle** (included in the `?rotate=N` cycle), showing strengths, weaknesses, key comparison bars vs. opponents, and the top 3 training drills with Custom Training pack codes.
- **CLI**:
  ```bash
  python3 rl_playstyle.py --data ~/rl-stats
  python3 rl_playstyle.py --data ~/rl-stats --json
  ```
- **Tests**:
  ```bash
  python3 -m unittest discover -s tests -v
  ```

## Audio & Custom Demo Sounds

- **Demo announcer clips:** served from sounds/ (or a custom directory via RL_SOUNDS_DIR / sounds_dir in config.json). Drop in your own .wav files named annihilated.wav, denied.wav, dominated.wav, double_kill.wav, triple_kill.wav, rampage.wav, and humiliation.wav to override defaults. Mute with ?sound=0 or the top-bar **SFX** toggle.
- **End-of-match voice debrief:** served from GET /tts using optional user-space Piper TTS (RL_PIPER_BIN, RL_PIPER_MODEL), falling back to browser speechSynthesis. Disable with ?voice=0 or the top-bar **VOICE** toggle.

### Match Announcer

Generate original announcer clips into the sounds directory with the existing Piper and ffmpeg dependencies:

```bash
python3 scripts/generate_announcer.py ~/rl-stats/sounds
```

- **FLAWLESS VICTORY:** your team wins and the opponents scored no goals.
- **FATALITY:** 65% of your demolitions; 15% play the existing ANNIHILATED clip and 20% play **BABALITY**.
- **BABALITY:** also plays when your team wins by four or more goals, unless the victory was flawless.
- **FINISH HIM!:** once per match when your team leads with 30 seconds or less remaining in regulation.
- **TOASTY!** has a 10% chance on each of your goals.

Each new announcement displays a two-second overlay. The SFX toggle and `?sound=0` mute sound effects; `?voice=0` mutes the coaching voice and the new spoken announcer clips. Overlays remain visible when muted. Victory announcements finish before the end-of-match coaching voice starts. **SFX TEST** cycles through Annihilated and the five new announcements.
