# RL Companion

An all-in-one, local, Easy Anti-Cheat–safe Rocket League match logger, touch kiosk scoreboard, head-to-head tracker, and automatic `.replay` analyzer. Built Linux-first for Rocket League running under Steam Proton (AppId `252950`), with zero Python third-party dependencies.

![RL Companion v1.3.0 — Live, 3D replay, announcer and all kiosk tabs (demo data)](docs/screenshots/kiosk-contact-sheet.png)

**Current version: v1.4.0** · [Changelog](CHANGELOG.md) · [Releases](https://github.com/Rexion-ehf/rl-companion/releases)

## What it does

- **Live match logging (EAC-safe, no BakkesMod required):** Connects to Rocket League's built-in Stats API TCP feed (`127.0.0.1:49123`) and writes every match to a per-match JSONL log, a human-readable `.summary.txt`, and `index.jsonl`.
- **Own rank & MMR tracking:** Reads your queue tier and rating directly from Rocket League's `Launch.log` (`Matchmaking: PartyLeaderTier` / `PartyLeaderMMR`), tracking rank changes and session deltas without touching game files.
- **Touch kiosk & live scoreboard (`:8095`):** Serves a live scoreboard (`/`) and a full touch-friendly kiosk UI (`/kiosk`) designed for a 7" `1024×600` display (e.g. a Raspberry Pi 4 on your desk) with **Live**, **Overview**, **Session**, **Last match**, **Replay**, **Opponents** and **Playstyle** tabs, Server-Sent Events (`/events`), optional tab auto-rotation (`?rotate=15`), and cursor hiding (`?nocursor=1`). Font sizes scale with the screen.
- **Live match timeline:** The **Live** tab shows all players of both teams in one row, with a timeline chart of goals, demos, shots and saves on the match clock (including overtime) and per-team average **boost columns**. A strip of your **last 15 results (W/L)** shows your trend; tap a chip to reopen that match in the Live layout. The **Last match** tab keeps the detailed event list and boost & touches table.
- **Real-time Air & Positioning:** While you are playing, the Stats API provides `bOnGround`, `bOnWall`, `bSupersonic` and `Speed` for your own car. Air & Positioning uses these fields to show actual time on the ground, on walls and in the air during the match, alongside thirds, halves and ball speed from your touches. If vehicle telemetry is unavailable, it falls back to touch-based values.
- **Live now:** Shows ball possession (based on the last team to touch), your boost management (average, time at 0 and above 80), counts of air and ground touches, and your car's air time, supersonic time and average speed. Between matches it shows the last match, clearly labelled.
- **Head-to-head history:** Tracks your record (`W–L`, goals, meeting count) against every opponent and with every teammate across all logged matches and saved replays, surfacing live chips during matches and on the **Opponents** tab.
- **Automatic `.replay` analysis:** Watches the game's `Demos` folder for newly saved `.replay` files, parses them locally with [rrrocket](https://github.com/nickbabcock/rrrocket) (`--network-parse`), links each replay to its logged match by `MatchGUID`, and computes positioning (thirds, halves, behind-ball %), speed & supersonic %, air time, boost stats & pad pickups, touches, demos, goal timeline with last-touch / own-goal detection, 24×32 player & ball field heatmaps, and a team-rotation review (first man / last man, last-man cover, double commits, nobody back, cutting rotation) used for the replay review.
- **3D replay viewer:** Switches the **Replay** tab between 2D analysis and a wireframe 3D arena with playback controls, heatmaps and movement trails. Open it directly with `/kiosk?view=replay3d`.
- **Deterministic playstyle:** The **Playstyle** tab lists strengths, weaknesses, key stats versus opponents and training drills, and updates automatically after matches and replays.
- **End-of-match coaching & announcer sounds:** A deterministic post-match overlay shows one or two weaknesses and one positive, read aloud with [Piper](https://github.com/rhasspy/piper) TTS. Original generated announcer clips include demolition sounds and Mortal Kombat-style call-outs such as **Flawless Victory** and **Fatality**. See [Audio & Custom Demo Sounds](#audio--custom-demo-sounds).
- **Optional opponent enrichment:** Best-effort background lookup for opponent rank and a conservative Twitch/YouTube creator flag (cached locally; can be disabled for strictly offline use).

## Screenshots

All screenshots are 1024×600 and use the bundled [demo dataset](demo/) (fictional player names).

### Live, 3D replay and announcer

<p>
  <img src="docs/screenshots/kiosk-live.png" alt="Live tab with real-time Air and Positioning and the Live now panel" width="49%">
  <img src="docs/screenshots/kiosk-replay3d.png" alt="Wireframe 3D replay viewer with movement trails and heatmap" width="49%">
  <img src="docs/screenshots/kiosk-last.png" alt="Last match tab with timeline chart and boost columns" width="49%">
  <img src="docs/screenshots/kiosk-announcer.png" alt="Flawless Victory announcer overlay" width="49%">
  <img src="docs/screenshots/kiosk-replay.png" alt="Replay analysis tab with 2D field heatmap" width="49%">
  <img src="docs/screenshots/kiosk-playstyle.png" alt="Playstyle tab with strengths, weaknesses and drills" width="49%">
  <img src="docs/screenshots/kiosk-overview.png" alt="Overview tab with MMR chart, today's record and opponents" width="49%">
  <img src="docs/screenshots/kiosk-session.png" alt="Session tab with today's matches and rating trend" width="49%">
  <img src="docs/screenshots/kiosk-opps.png" alt="Opponents tab with head-to-head records" width="49%">
</p>

## New since v1.0.0

### Live telemetry

While you play, Rocket League's Stats API `UpdateState` includes your own car's `bOnGround`, `bOnWall`, `bSupersonic` and `Speed`. The current game client omits false boolean fields, so a car with neither `bOnGround` nor `bOnWall` is counted as airborne. RL Companion accumulates these samples to measure real-time air time. The game does not send your car's full position during play, so the live thirds and halves are based on where you touched the ball. Saved replays still provide the complete positional analysis after the match.

### 3D replay viewer

The Replay tab's **3D Replay** mode renders a wireframe arena, goals, cars and ball using bundled Three.js (no internet connection needed). Select camera presets (**Free**, **Top**, **Side**, **Behind Car**), drag with a mouse, touchpad or touchscreen to rotate, and pinch or scroll to zoom. Use **Play/Pause**, the scrubber (with goal and demolition markers), and playback speeds from 0.5x to 4x. Show trails for the ball, the players or both, project a heatmap onto the pitch, and hide individual players.

## Demo mode

To view the kiosk without Rocket League or any logged matches, run the demo server. It serves the same `kiosk.html` with a bundled dataset of fictional players:

```bash
python3 demo/serve_demo.py            # http://127.0.0.1:8096/kiosk?nocursor=1&view=live
```

Add `&demo_live=1` to show the Live tab as if a match were in progress. The demo never connects to the game or reads your match data.

Add `&demo_victory=1` to see a completed flawless victory, and `&view=replay3d` to open the synthetic 3D replay. The demo serves the 3D viewer assets from `static/` and generates synthetic real-time telemetry.

To regenerate all screenshots and the hero image (requires Node.js 22+, Chromium and, for the hero image, Pillow):

```
node demo/screenshots.cjs
python3 demo/contact_sheet.py
```

The capture script starts its own demo server on a free local port and uses a separate headless browser profile.

## Version

The project version is stored in [VERSION](VERSION) (Semantic Versioning). It is written to `logger.log` at startup, returned by `GET /version` and in the `version` field of `GET /state`, and shown in the bottom-right corner of the kiosk. See [CHANGELOG.md](CHANGELOG.md). The playstyle analyzer has its own algorithm version.

## Requirements

- **Python 3.9+** (standard library only — no `pip install` required)
- **Rocket League** with the built-in Stats API enabled
- **[`rrrocket`](https://github.com/nickbabcock/rrrocket)** (optional, only required for `.replay` analysis)
- **Piper and ffmpeg** (optional, for local voice debriefs and generating announcer clips)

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
  --autoplay-policy=no-user-gesture-required \
  --noerrdialogs \
  --disable-infobars \
  --no-first-run \
  --check-for-update-interval=31536000 \
  "http://<gaming-pc-ip>:8095/kiosk?nocursor=1&rotate=15"
```

Query parameters supported by `/kiosk`:

- `?nocursor=1` — hides the mouse cursor
- `?rotate=15` — auto-rotates tabs every `15` seconds when no match is live (pauses on touch and automatically snaps to **Live** when a match starts)

- `?view=replay3d` — opens the 3D replay viewer directly (other views: `live`, `overview`, `session`, `last`, `replay`, `opps`, `playstyle`)
- `?sound=0` and `?voice=0` — disable sound effects and voice respectively

## Raspberry Pi HDMI Audio

A display that draws its power from the Raspberry Pi's USB port may reset (go black or show the startup logo) when loud audio plays. The recommended Pi setup therefore lowers the ALSA software volume to approximately **30%**. Powering the display from a separate USB power supply allows you to restore full volume. The following `~/.asoundrc` routes audio to the second HDMI port (`vc4hdmi1`; use `vc4hdmi0` for the first):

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

## Voice control (optional)

Offline push-to-talk voice commands for the Raspberry Pi kiosk. Speech recognition runs on the Pi itself (Vosk small English model with a command grammar); answers are spoken with the existing piper `/tts` voice. No wake word is enabled, so game noise cannot trigger it.

**Recommended hardware:** a USB speakerphone with both a microphone and a speaker, such as a Jabra Speak or Anker PowerConf. Plug it into the Pi. The service detects it automatically (checked every 3 seconds, no reboot) and uses it for both listening and spoken answers at normal volume. Without a speakerphone, answers play on the default HDMI output, which keeps the reduced volume from `~/.asoundrc`. Other USB audio outputs, such as a controller headset jack, are ignored.

**Setup on the Pi** (as the kiosk user):

```bash
cd rl-companion/voice
bash install-voice.sh http://<gaming-pc-ip>:8095
```

The script installs `alsa-utils` and `python3-venv` with apt if they are missing, creates `~/.local/share/rl-voice` with a Python venv (Vosk) and the model (about 40 MB download), and enables the `systemd --user` service `rl-voice`, which listens on `127.0.0.1:8097` only. The kiosk page shows a mic button in the top bar when the service is running; reload the kiosk (`pkill chromium`) after installing.

**Use:** tap the mic button, then say a command within about 4 seconds (up to 6 seconds of speech). The screen shows "Listening…", then what was heard and the answer, and the answer is read aloud. If no microphone is connected, the button says "No microphone connected".

Example commands:

- "What's the score?", "How much time is left?"
- "How am I doing?" (air time, average boost, possession, air and ground touches)
- "How did the last match go?", "What is my session record?", "What is my rank?"
- "Who is <name>?", "Have I played against <name>?"
- "What are my weaknesses?"
- "Show live", "Show overview", "Show session stats", "Show last match", "Show replay", "Show 3D replay", "Show opponents", "Show playstyle"
- "Rotate on", "Rotate off"
- "Mute sounds", "Sounds on", "Mute voice", "Voice on"
- "Volume up", "Volume down" (speakerphone only)
- "Mic test"

Testing without a microphone (on the Pi):

```bash
curl -s -X POST "http://127.0.0.1:8097/voice/file?path=$PWD/sample.wav"   # 16 kHz mono WAV
curl -s "http://127.0.0.1:8097/voice/status"
```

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
| `/kiosk` | Full touch kiosk UI (Live, Overview, Session, Last match, Replay, Opponents, Playstyle) |
| `/version` | Project version and playstyle algorithm version (JSON) |
| `/state` | Current live state, session stats, rank, H2H summary, replay metadata, the live match `timeline` and `recent` results (JSON) |
| `/timeline` | Timestamped events (goals, demos, shots, saves, assists) of the current match on the match clock, plus per-player boost samples (about 1/s) and boost stats (average, time at 0, estimated used/collected) and touches; keeps the last match after it ends (JSON) |
| `/events` | Server-Sent Events (SSE) live push stream |
| `/h2h` | Full head-to-head table, or `/h2h?name=<player>` / `/h2h?id=<platform_id>` |
| `/replays` | Index of analyzed replays (JSON) |
| `/replay` | Detailed analysis for a replay: `/replay?id=<replay_id>` or `/replay?guid=<match_guid>` |
| `/replay3d` | Downsampled ball and car positions for the 3D viewer: `/replay3d?id=<replay_id>` (JSON) |
| `/playstyle` | Deterministic playstyle analysis (JSON) |
| `/sounds/<name>.wav` | Announcer sound effect |
| `/tts` | Synthesized voice debrief |
| `/static/<file>` | Bundled Three.js viewer assets |

## Project layout

- `rl_stats_logger.py` — Main daemon: Stats API TCP client, match logger, HTTP/SSE server
- `rl_config.py` — Shared configuration loader (env vars + `config.json` + defaults)
- `rl_kiosk_data.py` — Session aggregation, rank history, and head-to-head calculations
- `rl_enrich.py` — `Launch.log` rank parser and optional background opponent enrichment
- `rl_replay_analyzer.py` — `.replay` parser built on `rrrocket` (heatmaps, boost, positioning, goal last-touch)
- `rl_replay_watcher.py` — Background watcher for the `Demos` folder
- `rl_realtime.py` — Per-tick live statistics: possession, boost, touches and car telemetry
- `rl_replay_3d.py` — Extracts ball and car positions from replays for the 3D viewer
- `rl_playstyle.py` — Deterministic playstyle analyzer
- `rl_tts.py` — End-of-match call-outs and optional Piper speech synthesis
- `scripts/generate_announcer.py` — Generates original announcer clips
- `kiosk.html` — Standalone zero-build touch kiosk frontend
- `static/` — Bundled Three.js library and 3D replay viewer
- `demo/` — Demo server, fictional dataset and screenshot generators
- `VERSION`, `rl_version.py` — Project version (SemVer) and its loader
- `CHANGELOG.md` — Release history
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
- **End-of-match voice debrief:** a deterministic overlay for 14 seconds shows one or two weaknesses and one positive. Speech is served from GET /tts using optional user-space Piper TTS (RL_PIPER_BIN, RL_PIPER_MODEL), falling back to browser speechSynthesis. Disable with ?voice=0 or the top-bar **VOICE** toggle. By default RL Companion looks for Piper at `.tts-venv/bin/piper` and the voice model at `tts-models/en_US-ryan-low.onnx` next to `rl_tts.py`; voice models and generated audio are not included in the repository.

### Match Announcer

The Mortal Kombat-style call-outs and other announcer sounds are original generated audio. No audio is taken from Rocket League, Mortal Kombat or Quake. Generate the five call-outs into the sounds directory with Piper and ffmpeg:

```bash
python3 scripts/generate_announcer.py ~/rl-stats/sounds
```

- **FLAWLESS VICTORY:** your team wins and the opponents scored no goals.
- **FATALITY:** 65% of your demolitions; 15% play the existing ANNIHILATED clip and 20% play **BABALITY**.
- **BABALITY:** also plays when your team wins by four or more goals, unless the victory was flawless.
- **FINISH HIM!:** once per match when your team leads with 30 seconds or less remaining in regulation.
- **TOASTY!** has a 10% chance on each of your goals.

Each new announcement displays a two-second overlay. The SFX toggle and `?sound=0` mute sound effects; `?voice=0` mutes the coaching voice and the new spoken announcer clips. Overlays remain visible when muted. Victory announcements finish before the end-of-match coaching voice starts. **SFX TEST** cycles through Annihilated and the five new announcements.

### Testing audio

- **SFX TEST** cycles through Annihilated, Flawless Victory, Fatality, Babality, Finish Him! and Toasty!
- **VOICE TEST** reads a sample end-of-match debrief aloud.

An on-screen status reports `playing`, `played OK`, or the playback error. The first tap or key press unlocks audio in browsers that block autoplay. To autoplay audio on a Raspberry Pi kiosk, start Chromium with `--autoplay-policy=no-user-gesture-required`.
