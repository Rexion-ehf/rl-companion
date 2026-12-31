#!/usr/bin/env bash
# Install the optional offline voice control service on the Raspberry Pi kiosk.
# Run as the kiosk user (not root):  bash install-voice.sh http://<gaming-pc-ip>:8095
# Needs sudo only for apt packages (alsa-utils, python3-venv).
set -euo pipefail

SERVER="${1:-}"
if [[ -z "${SERVER}" ]]; then
  echo "Usage: ${0} http://<gaming-pc-ip>:8095" >&2
  exit 1
fi
SERVER="${SERVER%/}"
HERE="$(cd "$(dirname "$0")" && pwd)"
DEST="${HOME}/.local/share/rl-voice"
MODEL="vosk-model-small-en-us-0.15"
MODEL_URL="https://alphacephei.com/vosk/models/${MODEL}.zip"

need_pkgs=()
command -v arecord >/dev/null || need_pkgs+=(alsa-utils)
python3 -m venv --help >/dev/null 2>&1 || need_pkgs+=(python3-venv)
if ((${#need_pkgs[@]})); then
  echo "Installing packages: ${need_pkgs[*]}"
  sudo apt-get update
  sudo apt-get install -y "${need_pkgs[@]}"
fi
command -v curl >/dev/null || { echo "curl is required" >&2; exit 1; }
command -v unzip >/dev/null || { echo "unzip is required (sudo apt-get install unzip)" >&2; exit 1; }

mkdir -p "${DEST}" "${HOME}/.config/systemd/user"
install -m 644 "${HERE}/rl_voice.py" "${HERE}/rl_voice_intents.py" "${DEST}/"

if [[ ! -x "${DEST}/venv/bin/python" ]]; then
  python3 -m venv "${DEST}/venv"
fi
"${DEST}/venv/bin/pip" install --quiet --upgrade pip
"${DEST}/venv/bin/pip" install --quiet vosk

if [[ ! -d "${DEST}/${MODEL}" ]]; then
  echo "Downloading ${MODEL} (about 40 MB)..."
  curl -fL --retry 3 -o "${DEST}/${MODEL}.zip" "${MODEL_URL}"
  unzip -q -o "${DEST}/${MODEL}.zip" -d "${DEST}"
  rm -f "${DEST}/${MODEL}.zip"
fi

sed "s#Environment=RL_VOICE_SERVER=.*#Environment=RL_VOICE_SERVER=${SERVER}#" \
  "${HERE}/rl-voice.service" > "${HOME}/.config/systemd/user/rl-voice.service"
systemctl --user daemon-reload
systemctl --user enable --now rl-voice.service
sleep 3
systemctl --user --no-pager --lines=5 status rl-voice.service || true
echo
echo "Status: curl -s http://127.0.0.1:8097/voice/status"
echo "The mic button appears on the kiosk once the service answers. Reload the kiosk if needed."
echo "No wake word is used: tap the mic button, then speak."
