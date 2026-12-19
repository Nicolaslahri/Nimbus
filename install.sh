#!/usr/bin/env bash
# Nimbus installer for Linux (Wayland). Safe to run again: it skips what is already done and backs up any
# config it edits (*.bak-nimbus). Usage: ./install.sh [--dry-run] [--no-voice]
set -euo pipefail

DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
VENV="${NIMBUS_VENV:-$HOME/.local/share/nimbus/venv}"
CONF="$HOME/.config/nimbus"
DRY=0; VOICE=1
for a in "$@"; do
  case "$a" in
    --dry-run) DRY=1 ;;
    --no-voice) VOICE=0 ;;
    -h|--help) sed -n 2,3p "$0"; exit 0 ;;
    *) echo "unknown option: $a"; exit 1 ;;
  esac
done

say()  { printf '\033[1;36m==>\033[0m %s\n' "$*"; }
warn() { printf '\033[1;33m!!\033[0m %s\n' "$*"; }
do_()  { if [ "$DRY" = 1 ]; then echo "   would run: $*"; else "$@"; fi; }
have() { command -v "$1" >/dev/null 2>&1; }

# ---------------------------------------------------------------- system packages
if have pacman; then
  PM=pacman
  PKGS=(python python-pillow python-packaging python-numpy grim ydotool wtype wl-clipboard libpulse dbus)
  missing=(); for p in "${PKGS[@]}"; do pacman -Qq "$p" >/dev/null 2>&1 || missing+=("$p"); done
  if [ ${#missing[@]} -gt 0 ]; then say "Installing: ${missing[*]}"; do_ sudo pacman -S --needed --noconfirm "${missing[@]}"; fi
  if ! have qs; then
    if have paru; then do_ paru -S --needed --noconfirm quickshell
    elif have yay; then do_ yay -S --needed --noconfirm quickshell
    else warn "Install Quickshell from the AUR (package: quickshell)"; fi
  fi
elif have apt-get; then
  PM=apt
  say "Installing system packages (apt)"
  do_ sudo apt-get install -y python3 python3-venv python3-pil python3-numpy python3-packaging grim ydotool wtype wl-clipboard pulseaudio-utils dbus
  have qs || warn "Quickshell is not packaged for this distro: build it from https://quickshell.org"
elif have dnf; then
  PM=dnf
  say "Installing system packages (dnf)"
  do_ sudo dnf install -y python3 python3-pillow python3-numpy python3-packaging grim ydotool wtype wl-clipboard pulseaudio-utils dbus-tools
  have qs || warn "Install Quickshell: https://quickshell.org (Fedora COPR: errornointernet/quickshell)"
else
  PM=none
  warn "Unknown package manager: install python3 (with Pillow, numpy), grim, ydotool, wl-clipboard, parec and Quickshell yourself"
fi

# ---------------------------------------------------------------- input (ydotool needs /dev/uinput)
if ! systemctl --user is-active --quiet ydotool 2>/dev/null && ! pgrep -x ydotoold >/dev/null; then
  say "Starting ydotoold (types and clicks for Nimbus)"
  if systemctl --user cat ydotool >/dev/null 2>&1; then
    do_ systemctl --user enable --now ydotool
  else
    warn "No ydotool user service found: run 'ydotoold' at login (your autostart), and make sure /dev/uinput is writable"
  fi
fi
if [ ! -w /dev/uinput ]; then
  warn "/dev/uinput is not writable: add a udev rule, e.g. as root:"
  echo '     echo KERNEL==\"uinput\", GROUP=\"input\", MODE=\"0660\" > /etc/udev/rules.d/80-uinput.rules && usermod -aG input '"$USER"
fi

# ---------------------------------------------------------------- voice (faster-whisper)
if [ "$VOICE" = 1 ]; then
  if [ ! -x "$VENV/bin/python" ]; then
    say "Creating the voice environment in $VENV"
    do_ python3 -m venv "$VENV"
  fi
  extra=()
  have nvidia-smi && extra=(nvidia-cublas-cu12 "nvidia-cudnn-cu12<10")
  if [ "$DRY" = 1 ] || ! "$VENV/bin/python" -c "import faster_whisper" 2>/dev/null; then
    say "Installing faster-whisper${extra:+ with CUDA libraries} (a few hundred MB)"
    do_ "$VENV/bin/pip" install -q --upgrade pip
    do_ "$VENV/bin/pip" install -q faster-whisper numpy "${extra[@]}"
  fi
fi

# ---------------------------------------------------------------- brain
do_ mkdir -p "$CONF"
if [ ! -f "$CONF/config.json" ]; then
  say "Writing $CONF/config.json"
  [ "$DRY" = 1 ] || cat > "$CONF/config.json" <<'JSON'
{
  "model": "claude-sonnet-5-5",
  "providers": []
}
JSON
fi
if have claude; then
  say "Claude Code found: Nimbus will use your Claude plan (run 'claude' once and log in if you have not)"
else
  warn "Claude Code is not installed. Either install it (https://claude.com/claude-code) to use your Claude plan, or add"
  echo "     an OpenAI-compatible provider to $CONF/config.json, for example a local model:"
  echo '     "providers": [{"id": "local", "name": "Local model", "url": "http://127.0.0.1:8080/v1", "model": "my-model", "vision": true}]'
fi

# ---------------------------------------------------------------- start with the desktop + keys
START="qs -p $DIR/shell -n -d"
if [ -n "${HYPRLAND_INSTANCE_SIGNATURE:-}" ] || have hyprctl; then
  # Caelestia owns hyprland.lua and keeps user additions in hypr-user.lua, so that one comes first.
  LUA=""; for f in "$HOME/.config/caelestia/hypr-user.lua" "$HOME/.config/hypr/hyprland.lua"; do [ -f "$f" ] && LUA="$f" && break; done
  CONFF="$HOME/.config/hypr/hyprland.conf"
  already=0
  for f in "$HOME/.config/caelestia/hypr-user.lua" "$HOME/.config/hypr/hyprland.lua" "$CONFF" "$HOME"/.config/hypr/*.conf; do
    [ -f "$f" ] && grep -q "nimbus" "$f" && already=1
  done
  if [ "$already" = 1 ]; then
    say "Hyprland already starts Nimbus"
  elif [ -n "$LUA" ]; then
    say "Adding Nimbus to $LUA (backup: $LUA.bak-nimbus)"
    do_ cp "$LUA" "$LUA.bak-nimbus"
    [ "$DRY" = 1 ] || cat >> "$LUA" <<LUAEOF

-- Nimbus (added by install.sh)
hl.on("hyprland.start", function() hl.exec_cmd("$START") end)
hl.bind("SUPER + ALT + Z", hl.dsp.global("nimbus:talk"))
hl.bind("SUPER + ALT + X", hl.dsp.global("nimbus:toggle"))
hl.bind("SUPER + ALT + V", hl.dsp.global("nimbus:region"))
hl.bind("SUPER + ALT + D", hl.dsp.global("nimbus:dictate"))
hl.bind("SUPER + ALT + S", hl.dsp.global("nimbus:dictate-talk"))
hl.bind("Escape", hl.dsp.global("nimbus:esc"), { non_consuming = true, ignore_mods = true })
hl.layer_rule({ match = { namespace = "^nimbus$" }, blur = true, ignore_alpha = 0.15 })
LUAEOF
  elif [ -f "$CONFF" ]; then
    say "Adding Nimbus to $CONFF (backup: $CONFF.bak-nimbus)"
    do_ cp "$CONFF" "$CONFF.bak-nimbus"
    [ "$DRY" = 1 ] || cat >> "$CONFF" <<CONFEOF

# Nimbus (added by install.sh)
exec-once = $START
bind = SUPER ALT, Z, global, nimbus:talk
bind = SUPER ALT, X, global, nimbus:toggle
bind = SUPER ALT, V, global, nimbus:region
bind = SUPER ALT, D, global, nimbus:dictate
bind = SUPER ALT, S, global, nimbus:dictate-talk
bindn = , Escape, global, nimbus:esc
layerrule = blur, ^nimbus$
CONFEOF
  else
    warn "No Hyprland config found: start Nimbus with '$START' from your autostart"
  fi
  # the key binds live in one block Nimbus manages (change them on the bar's Hotkeys page): write it now
  [ "$DRY" = 1 ] || { have python3 && python3 "$DIR/hotkeys.py" apply || true; }
else
  AUTO="$HOME/.config/autostart/nimbus.desktop"
  if [ ! -f "$AUTO" ]; then
    say "Adding $AUTO (starts Nimbus at login)"
    [ "$DRY" = 1 ] || { mkdir -p "$(dirname "$AUTO")"; printf '[Desktop Entry]\nType=Application\nName=Nimbus\nExec=%s\n' "$START" > "$AUTO"; }
  fi
  warn "Bind keys in your desktop's settings: 'qs -p $DIR/shell ipc call nimbus toggle' (open) and '... talk' (push to talk)"
fi

say "Chrome/Chromium/Brave: open chrome://extensions, turn on Developer mode, Load unpacked → $DIR/extension"
say "Done. Start it now with: $START"
