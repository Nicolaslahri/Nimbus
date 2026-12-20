#!/usr/bin/env bash
# Nimbus installer for Linux (Wayland). Safe to run again: it skips what is already done and backs up any
# config it edits (*.bak-nimbus). Usage: ./install.sh [--dry-run] [--no-voice]
# The last thing it writes is first-run.json in the config folder: the shell sees it and opens the setup wizard.
set -euo pipefail

DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
# NIMBUS_DATA / NIMBUS_CONFIG keep a second install apart from the real one (docs/WINDOWS.md)
VENV="${NIMBUS_VENV:-${NIMBUS_DATA:+$NIMBUS_DATA/venv}}"
VENV="${VENV:-$HOME/.local/share/nimbus/venv}"
CONF="${NIMBUS_CONFIG:-${NIMBUS_DATA:+$NIMBUS_DATA/config}}"
CONF="${CONF:-${XDG_CONFIG_HOME:-$HOME/.config}/nimbus}"
UINPUT="${NIMBUS_UINPUT:-/dev/uinput}"
LOG="${XDG_DATA_HOME:-$HOME/.local/share}/nimbus/install.log"
DRY=0; VOICE=1
for a in "$@"; do
  case "$a" in
    --dry-run) DRY=1 ;;
    --no-voice) VOICE=0 ;;
    -h|--help) sed -n 2,3p "$0"; exit 0 ;;
    *) echo "unknown option: $a"; exit 1 ;;
  esac
done

if [ "$DRY" = 0 ]; then  # keep a copy of everything this run prints; the wizard can point at it
  mkdir -p "$(dirname "$LOG")" && exec > >(tee -a "$LOG") 2>&1
fi
say()  { printf '\033[1;36m==>\033[0m %s\n' "$*"; }
warn() { printf '\033[1;33m!!\033[0m %s\n' "$*"; }
do_()  { if [ "$DRY" = 1 ]; then echo "   would run: $*"; else "$@"; fi; }
have() { command -v "$1" >/dev/null 2>&1; }
have_qs() { have qs || have quickshell; }
QS_FIX=""

# ---------------------------------------------------------------- system packages
# One package that a distro does not carry must not abort the whole install: try the lot, then one by one.
pm_each() {  # usage: pm_each <install command words...> -- <packages...>
  local cmd=() pk=()
  while [ "$1" != "--" ]; do cmd+=("$1"); shift; done; shift; pk=("$@")
  do_ "${cmd[@]}" "${pk[@]}" && return 0
  warn "One of those packages did not install; trying them one at a time"
  for p in "${pk[@]}"; do do_ "${cmd[@]}" "$p" || warn "Could not install $p (some features may be missing)"; done
}
# Needed by the daemon (system python3), the screen/clipboard/audio tools it calls, the phone bridge (cryptography,
# openssl, qrencode), the scheduler (dateutil, tzlocal), the wallet (argon2, pynacl, keyring) and video editing (ffmpeg).
if have pacman; then
  PM=pacman
  PKGS=(python python-pip python-pillow python-packaging python-numpy python-cryptography python-dateutil python-tzlocal python-yaml python-pypdf python-psutil python-evdev
        grim slurp ydotool wtype wl-clipboard libpulse libnotify xdg-utils dbus ffmpeg git openssl qrencode tesseract tesseract-data-eng
        python-argon2-cffi python-pynacl python-keyring)
  missing=(); for p in "${PKGS[@]}"; do pacman -Qq "$p" >/dev/null 2>&1 || missing+=("$p"); done
  if [ ${#missing[@]} -gt 0 ]; then say "Installing: ${missing[*]}"; pm_each sudo pacman -S --needed --noconfirm -- "${missing[@]}"; fi
  if ! have_qs; then
    QS_FIX="install the AUR package quickshell (for example: paru -S quickshell)"
    if have paru; then do_ paru -S --needed --noconfirm quickshell
    elif have yay; then do_ yay -S --needed --noconfirm quickshell; fi
  fi
elif have apt-get; then
  PM=apt
  say "Installing system packages (apt)"
  pm_each sudo apt-get install -y -- python3 python3-pip python3-venv python3-pil python3-numpy python3-packaging python3-cryptography python3-dateutil python3-tzlocal python3-yaml python3-pypdf python3-psutil python3-evdev \
    grim slurp ydotool wtype wl-clipboard pulseaudio-utils libnotify-bin xdg-utils dbus ffmpeg git openssl qrencode tesseract-ocr \
    python3-argon2 python3-nacl python3-keyring
  have_qs || QS_FIX="build it from https://quickshell.org (it is not packaged for this distro)"
elif have dnf; then
  PM=dnf
  say "Installing system packages (dnf)"
  pm_each sudo dnf install -y -- python3 python3-pip python3-pillow python3-numpy python3-packaging python3-cryptography python3-dateutil python3-tzlocal python3-pyyaml python3-pypdf python3-psutil python3-evdev \
    grim slurp ydotool wtype wl-clipboard pulseaudio-utils libnotify xdg-utils dbus-tools ffmpeg-free git openssl qrencode tesseract \
    python3-argon2-cffi python3-pynacl python3-keyring
  have_qs || QS_FIX="install it from the Fedora COPR errornointernet/quickshell, or https://quickshell.org"
else
  PM=none
  warn "Unknown package manager: install python3 (with Pillow, numpy, cryptography, dateutil, tzlocal, argon2-cffi, pynacl, keyring), grim, slurp, ydotool, wl-clipboard, ffmpeg, git and parec yourself"
  have_qs || QS_FIX="build it from https://quickshell.org"
fi

# Python modules the daemon (system python3) needs that the distro did not give us: pip into the user site as a fallback.
# pyrage (encrypted wallet backups) is not packaged by distros, so it always comes from pip. Safe to repeat.
if have python3; then
  pipmiss=()
  for pair in cryptography:cryptography dateutil:python-dateutil tzlocal:tzlocal yaml:pyyaml argon2:argon2-cffi nacl:pynacl keyring:keyring \
              pypdf:pypdf psutil:psutil PIL:pillow numpy:numpy packaging:packaging pyrage:pyrage; do
    python3 -c "import ${pair%%:*}" 2>/dev/null || pipmiss+=("${pair##*:}")
  done
  if [ ${#pipmiss[@]} -gt 0 ]; then
    if python3 -m pip --version >/dev/null 2>&1; then
      say "Installing Python packages with pip (user): ${pipmiss[*]}"
      for p in "${pipmiss[@]}"; do
        do_ python3 -m pip install -q --user --break-system-packages "$p" 2>/dev/null \
          || do_ python3 -m pip install -q --user "$p" || warn "Could not pip install $p (some features may be missing)"
      done
    else
      warn "These Python packages are missing and pip is not available: ${pipmiss[*]}"
    fi
  fi
fi

# ---------------------------------------------------------------- input (ydotool needs /dev/uinput)
if ! systemctl --user is-active --quiet ydotool 2>/dev/null && ! pgrep -x ydotoold >/dev/null; then
  say "Starting ydotoold (types and clicks for Nimbus)"
  if systemctl --user cat ydotool >/dev/null 2>&1; then
    do_ systemctl --user enable --now ydotool
  else
    warn "No ydotool user service found: run 'ydotoold' at login"
  fi
fi
if [ ! -w "$UINPUT" ]; then
  if [ -e "$UINPUT" ]; then
    warn "Clicking and typing need $UINPUT: run  echo 'KERNEL==\"uinput\", GROUP=\"input\", MODE=\"0660\"' | sudo tee /etc/udev/rules.d/80-uinput.rules && sudo usermod -aG input ${USER:-$(id -un)}  then log in again."
  else
    warn "Clicking and typing need /dev/uinput: run  echo uinput | sudo tee /etc/modules-load.d/uinput.conf && sudo modprobe uinput  then log in again."
  fi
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
  # The speech model itself (not a package): fetch it now, so voice works the moment Nimbus starts.
  if have nvidia-smi; then wm="${NIMBUS_WHISPER:-large-v3-turbo}"; size="1.6"; else wm="${NIMBUS_WHISPER:-small}"; size="0.5"; fi
  [ "$wm" = "small" ] && size="0.5"
  say "Downloading the speech model ($wm, about $size GB, once)"
  if [ "$DRY" = 1 ]; then
    echo "   would run: $VENV/bin/python -c download_model('$wm')"
  elif ! "$VENV/bin/python" -c "from faster_whisper import download_model; download_model('$wm')"; then
    warn "The speech model did not download; Nimbus fetches it the first time you talk to it."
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
  say "Claude Code found: the setup lets you sign in with your Claude plan"
else
  warn "Claude Code is not installed; the setup lets you pick another brain (an API key or a local model)."
fi

# ---------------------------------------------------------------- start with the desktop + keys
QSBIN=qs; have qs || ! have quickshell || QSBIN=quickshell
START="$QSBIN -p $DIR/shell -n -d"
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
hl.bind("SUPER + ALT + M", hl.dsp.global("nimbus:actions"))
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
bind = SUPER ALT, M, global, nimbus:actions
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
fi

# ---------------------------------------------------------------- browser extension (wallet native host)
# The Chrome id comes from the "key" in extension/manifest.json, so it is the same on every machine. Browsers whose
# profile folder does not exist yet are skipped; run this installer again after installing one.
if have python3 && [ -f "$DIR/extension/manifest.json" ]; then
  EXTID="$(python3 -c '
import base64, hashlib, json, sys
k = json.load(open(sys.argv[1], encoding="utf-8")).get("key")
if k:
    h = hashlib.sha256(base64.b64decode(k)).hexdigest()[:32]
    print("".join(chr(ord("a") + int(c, 16)) for c in h))
' "$DIR/extension/manifest.json" 2>/dev/null || true)"
  if [ -n "$EXTID" ]; then
    say "Registering the Nimbus browser extension host (Chrome, Chromium, Brave, Edge)"
    do_ bash -c 'cd "$1" && python3 -m wallet.host.install install --chrome-extension-id "$2" >/dev/null' _ "$DIR" "$EXTID" \
      || warn "No browser registered yet (none found, or it failed): install Chrome/Chromium/Brave/Edge, then run this installer again"
    say "Load the extension once: open chrome://extensions, turn on Developer mode, Load unpacked, pick $DIR/extension"
  fi
fi

# ---------------------------------------------------------------- first-run hand-off
# Same marker the Windows installer writes. The shell opens the setup wizard when it finds it.
json_str() { printf '%s' "$1" | sed -e 's/\\/\\\\/g' -e 's/"/\\"/g'; }
if [ "$DRY" = 0 ]; then
  [ "$VOICE" = 1 ] && voice=true || voice=false
  printf '{\n  "fromInstaller": true,\n  "os": "linux",\n  "claudeNew": false,\n  "voice": %s,\n  "logPath": "%s"\n}\n' \
    "$voice" "$(json_str "$LOG")" > "$CONF/first-run.json"
fi

# ---------------------------------------------------------------- the one closing line
if [ "$DRY" = 1 ]; then
  say "Dry run finished: nothing was changed."
elif ! have_qs; then
  warn "Nimbus is installed but cannot start: Quickshell is missing. ${QS_FIX:-Install it from https://quickshell.org}, then run  $START"
elif [ -n "${HYPRLAND_INSTANCE_SIGNATURE:-}" ] || have hyprctl; then
  say "Nimbus is ready: log in again or run  $START  then press Super+Alt+Z to talk to it."
else
  say "Nimbus is ready: run  $START  and its setup will help you pick a shortcut."
fi
