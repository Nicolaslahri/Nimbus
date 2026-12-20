#!/usr/bin/env bash
# Nimbus installer for Linux (Wayland). Safe to run again: it skips what is already done and backs up any
# config it edits (*.bak-nimbus). Usage: ./install.sh [--yes] [--dry-run] [--no-voice] [--model NAME] [--no-cuda]
#   [--no-camera] [--no-extension] [--no-autostart] [--claude|--no-claude] [--no-color]. On a terminal it asks first, then shows each
#   step live; --yes (or no terminal) keeps the plain, question-free run. Env: NIMBUS_DATA NIMBUS_CONFIG NIMBUS_VENV NIMBUS_WHISPER NO_COLOR.
#   Optional parts, each on by default: [--no-natural-voice] [--no-wake-word] [--no-translate] [--no-ocr] [--no-extras] (Settings, System can add them later).
# The last thing it writes is first-run.json in the config folder: the shell sees it and opens the setup wizard.
set -euo pipefail

DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
# NIMBUS_DATA / NIMBUS_CONFIG keep a second install apart from the real one (docs/WINDOWS.md)
VENV="${NIMBUS_VENV:-${NIMBUS_DATA:+$NIMBUS_DATA/venv}}"
VENV="${VENV:-$HOME/.local/share/nimbus/venv}"
CONF="${NIMBUS_CONFIG:-${NIMBUS_DATA:+$NIMBUS_DATA/config}}"
CONF="${CONF:-${XDG_CONFIG_HOME:-$HOME/.config}/nimbus}"
UINPUT="${NIMBUS_UINPUT:-/dev/uinput}"
# Optional parts, each on by default and skipped with --no-<name>: natural talk-back voice, wake word, offline translation,
# screen text reading, extra integrations. They need no root: pip into the right Python (see pip_daemon / pip_voice below).
NATURAL=1; WAKE=1; TRANSLATE=1; OCR=1; EXTRAS=1; SET_PARTS=0
LOG="${NIMBUS_DATA:-${XDG_DATA_HOME:-$HOME/.local/share}/nimbus}/install.log"
DRY=0; CAMERA=1; VOICE=1; ASSUME_YES=0; CUDA=auto; EXT=1; AUTOSTART=1; CLAUDE=auto; WM_OPT=""
SET_CAMERA=0; SET_VOICE=0; SET_CUDA=0; SET_EXT=0; SET_AUTOSTART=0; SET_CLAUDE=0; SET_MODEL=0
while [ $# -gt 0 ]; do
  case "$1" in
    --dry-run) DRY=1 ;;
    --no-voice) VOICE=0; SET_VOICE=1 ;;
    -y|--yes|--non-interactive) ASSUME_YES=1 ;;
    --no-cuda) CUDA=0; SET_CUDA=1 ;;
    --no-camera) CAMERA=0; SET_CAMERA=1 ;;
    --camera) CAMERA=1; SET_CAMERA=1 ;;
    --no-extension) EXT=0; SET_EXT=1 ;;
    --no-autostart) AUTOSTART=0; SET_AUTOSTART=1 ;;
    --no-natural-voice) NATURAL=0; SET_PARTS=1 ;;
    --no-wake-word) WAKE=0; SET_PARTS=1 ;;
    --no-translate) TRANSLATE=0; SET_PARTS=1 ;;
    --no-ocr) OCR=0; SET_PARTS=1 ;;
    --no-extras) EXTRAS=0; SET_PARTS=1 ;;
    --claude) CLAUDE=1; SET_CLAUDE=1 ;;
    --no-claude) CLAUDE=0; SET_CLAUDE=1 ;;
    --model) [ $# -ge 2 ] || { echo "--model needs a name (tiny, base, small, medium, large-v3-turbo)"; exit 1; }
             WM_OPT="$2"; SET_MODEL=1; shift ;;
    --model=*) WM_OPT="${1#--model=}"; SET_MODEL=1 ;;
    --no-color) NO_COLOR=1 ;;
    -h|--help) sed -n 2,6p "$0"; exit 0 ;;
    *) echo "unknown option: $1"; exit 1 ;;
  esac
  shift
done

# Interactive (the wizard) only with a real terminal on both ends; --yes or no terminal keeps the plain run.
UI=0
if [ "$ASSUME_YES" = 0 ] && [ "${NIMBUS_NONINTERACTIVE:-0}" != 1 ] && [ -t 1 ] && { [ -t 0 ] || ( : </dev/tty ) 2>/dev/null; }; then UI=1; fi

if [ "$UI" = 0 ] && [ "$DRY" = 0 ]; then  # keep a copy of everything this run prints; the wizard can point at it
  mkdir -p "$(dirname "$LOG")" && exec > >(tee -a "$LOG") 2>&1
fi
say()  { printf '\033[1;36m==>\033[0m %s\n' "$*"; }
warn() { printf '\033[1;33m!!\033[0m %s\n' "$*"; WARNS+=("$*"); }
do_()  { if [ "$DRY" = 1 ]; then echo "   would run: $*"; else "$@"; fi; }
have() { command -v "$1" >/dev/null 2>&1; }
have_qs() { have qs || have quickshell; }
WARNS=(); TODO_TXT=(); TODO_CMD=()
todo() { TODO_TXT+=("$1"); TODO_CMD+=("${2:-}"); }  # things only the user can finish: shown in the final summary
QS_FIX=""; PM=none; VOICE_OK=1; CLAUDE_NEW=0; STEP_NOTE=""; PIPQ=(-q)

# ---------------------------------------------------------------- what we know about this machine
wm_size() { case "$1" in tiny) echo 0.08;; base) echo 0.15;; small) echo 0.5;; medium) echo 1.5;; large-v3-turbo) echo 1.6;; large-v3) echo 3.1;; *) echo "";; esac; }
detect_system() {
  SYS_DISTRO="Linux"
  if [ -r /etc/os-release ]; then SYS_DISTRO="$(. /etc/os-release 2>/dev/null; echo "${PRETTY_NAME:-${NAME:-Linux}}")"; fi
  if have pacman; then DETECT_PM=pacman; elif have apt-get; then DETECT_PM=apt; elif have dnf; then DETECT_PM=dnf; else DETECT_PM=none; fi
  SYS_GPU="none found"; HAS_NV=0
  if have nvidia-smi; then
    HAS_NV=1; SYS_GPU="$(nvidia-smi --query-gpu=name --format=csv,noheader 2>/dev/null | head -n1 || true)"; SYS_GPU="${SYS_GPU:-NVIDIA GPU}"
  elif have lspci; then
    SYS_GPU="$(lspci 2>/dev/null | grep -iE 'vga|3d|display' | head -n1 | sed 's/^[^:]*:[^:]*: *//' || true)"; SYS_GPU="${SYS_GPU:-none found}"
  fi
  SYS_SESSION="${XDG_SESSION_TYPE:-}"; [ -z "$SYS_SESSION" ] && [ -n "${WAYLAND_DISPLAY:-}" ] && SYS_SESSION=wayland
  SYS_DESKTOP="${XDG_CURRENT_DESKTOP:-}"
  if [ -n "${HYPRLAND_INSTANCE_SIGNATURE:-}" ] || have hyprctl; then SYS_DESKTOP="Hyprland"; fi
  SYS_BROWSERS=""
  local pair
  for pair in google-chrome:Chrome google-chrome-stable:Chrome chromium:Chromium chromium-browser:Chromium brave:Brave brave-browser:Brave \
              microsoft-edge:Edge microsoft-edge-stable:Edge firefox:Firefox; do
    if have "${pair%%:*}" && [[ ",$SYS_BROWSERS," != *",${pair##*:},"* ]]; then SYS_BROWSERS="${SYS_BROWSERS:+$SYS_BROWSERS,}${pair##*:}"; fi
  done
  USE_CUDA=0; if [ "$HAS_NV" = 1 ] && [ "$CUDA" != 0 ]; then USE_CUDA=1; fi
}
pick_model() {  # the speech model: --model, then NIMBUS_WHISPER, then a size that suits the hardware
  if [ -n "$WM_OPT" ]; then wm="$WM_OPT"
  elif [ -n "${NIMBUS_WHISPER:-}" ]; then wm="$NIMBUS_WHISPER"
  elif [ "$USE_CUDA" = 1 ]; then wm="large-v3-turbo"
  else wm="small"; fi
}
detect_system; pick_model

# ---------------------------------------------------------------- the terminal side (only used when UI=1)
B=""; D=""; R=""; G=""; Y=""; C=""; X=""; MOVE=0; TAILN=3; COLS=80
OKS="OK"; BADS="x"; DASHS="-"; WARNS_="!"; BAR="|"; HR="-"; TL="+"; BL="+"; FRAMES=('|' '/' '-' '\')
if [ "$UI" = 1 ]; then
  exec 3>&1
  if [ "${TERM:-dumb}" != dumb ]; then MOVE=1; fi
  if [ "$MOVE" = 1 ] && [ -z "${NO_COLOR:-}" ]; then
    B=$'\033[1m'; D=$'\033[2m'; R=$'\033[31m'; G=$'\033[32m'; Y=$'\033[33m'; C=$'\033[36m'; X=$'\033[0m'
  fi
  case "${LC_ALL:-${LC_CTYPE:-${LANG:-}}}" in
    *[Uu][Tt][Ff]-8*|*[Uu][Tt][Ff]8*) OKS="✓"; BADS="✗"; DASHS="–"; WARNS_="!"; BAR="│"; HR="─"; TL="╭"; BL="╰"
                                      FRAMES=(⠋ ⠙ ⠹ ⠸ ⠼ ⠴ ⠦ ⠧ ⠇ ⠏) ;;
  esac
  COLS="${COLUMNS:-}"
  if [ -z "$COLS" ]; then COLS="$(stty size </dev/tty 2>/dev/null | cut -d' ' -f2 || true)"; fi
  case "$COLS" in ''|*[!0-9]*) COLS=80 ;; esac
  [ "$COLS" -lt 50 ] && COLS=50; [ "$COLS" -gt 110 ] && COLS=110
  WORK="$(mktemp -d "${TMPDIR:-/tmp}/nimbus-install.XXXXXX" 2>/dev/null || { mkdir -p "$HOME/.cache/nimbus-install" && echo "$HOME/.cache/nimbus-install"; })"
  if [ "$DRY" = 0 ]; then
    mkdir -p "$(dirname "$LOG")"; printf '\n==== install.sh %s ====\n' "$(date '+%F %T')" >> "$LOG"
  fi
fi
ui()   { printf "$@" >&3; }
rule() { local n=$1 s="" i; for ((i=0;i<n;i++)); do s+="$HR"; done; printf '%s' "$s"; }
cleanup() {
  if [ -n "${SPIN_PID:-}" ]; then kill "$SPIN_PID" 2>/dev/null || true; fi
  if [ -n "${SUDO_PID:-}" ]; then kill "$SUDO_PID" 2>/dev/null || true; fi
  if [ "$UI" = 1 ]; then
    if [ "$MOVE" = 1 ]; then printf '\033[?25h' >&3 2>/dev/null || true; fi
    if [ -n "${WORK:-}" ]; then rm -rf "$WORK" 2>/dev/null || true; fi
  fi
}
if [ "$UI" = 1 ]; then
  trap cleanup EXIT
  trap 'cleanup; ui "\n  Cancelled. Nothing more was changed; run the installer again any time.\n"; exit 130' INT TERM
fi

# In the wizard a step has no keyboard: if sudo needs a password it must fail, not wait on a hidden prompt.
# (get_sudo has already asked once, up front, and keeps the ticket warm.)
if [ "$UI" = 1 ]; then sudo() { command sudo -n "$@"; }; fi

ask_yn() {  # ask_yn "question" default(1|0): returns 0 for yes
  local q="$1" d="$2" hint ans
  if [ "$d" = 1 ]; then hint="Y/n"; else hint="y/N"; fi
  while :; do
    ui '  %s?%s %s %s[%s]%s ' "$C" "$X" "$q" "$D" "$hint" "$X"
    ans=""; IFS= read -r ans </dev/tty || ans=""
    case "$(printf '%s' "$ans" | tr '[:upper:]' '[:lower:]')" in
      "") return $((1 - d)) ;; y|yes) return 0 ;; n|no) return 1 ;;
    esac
    ui '    Please answer y or n.\n'
  done
}
ask_model() {
  local names=(tiny base small medium large-v3-turbo) notes=("fastest, least accurate" "fast, basic accuracy" "good balance, fine on CPU" "accurate, slow without a GPU" "best accuracy, wants an NVIDIA GPU")
  local i def=3 ans
  for i in 0 1 2 3 4; do [ "${names[i]}" = "$wm" ] && def=$((i+1)); done
  ui '  %s?%s Speech model size\n' "$C" "$X"
  for i in 0 1 2 3 4; do
    ui '      %s) %-16s %s~%s GB  %s%s%s\n' "$((i+1))" "${names[i]}" "$D" "$(wm_size "${names[i]}")" "" "${notes[i]}" "$X"
  done
  while :; do
    ui '    Choose 1-5 %s[Enter = %s, %s]%s ' "$D" "$def" "${names[def-1]}" "$X"
    ans=""; IFS= read -r ans </dev/tty || ans=""
    case "$ans" in
      "") wm="${names[def-1]}"; return 0 ;;
      [1-5]) wm="${names[ans-1]}"; return 0 ;;
    esac
    for i in 0 1 2 3 4; do [ "$ans" = "${names[i]}" ] && { wm="$ans"; return 0; }; done
    ui '    Type a number from 1 to 5.\n'
  done
}

banner() {
  ui '\n'
  ui '  %s%s Nimbus%s  %sinstaller%s\n' "$B$C" "☁" "$X" "$D" "$X"
  ui '  %sVoice and desktop control with an AI brain, for your Linux desktop.%s\n' "$D" "$X"
  ui '  %s%s%s\n\n' "$D" "$(rule 62)" "$X"
}
show_system() {
  local qs="not found" cl="not installed" br="${SYS_BROWSERS:-none found}" disp
  have_qs && qs="found"; have claude && cl="installed"
  br="${br//,/, }"
  disp="${SYS_SESSION:-unknown session}${SYS_DESKTOP:+, $SYS_DESKTOP}"
  ui '  %sYour system%s\n' "$B" "$X"
  ui '    %-15s %s\n' "Distro" "$SYS_DISTRO ($DETECT_PM)"
  ui '    %-15s %s\n' "Display" "$disp"
  ui '    %-15s %s\n' "GPU" "$SYS_GPU$([ "$HAS_NV" = 1 ] && echo '  (CUDA possible)')"
  ui '    %-15s %s\n' "Quickshell" "$qs"
  ui '    %-15s %s\n' "Browsers" "$br"
  ui '    %-15s %s\n' "Claude Code" "$cl"
  ui '    %-15s %s\n\n' "Nimbus folder" "$DIR"
  if [ "$SYS_SESSION" != wayland ] && [ -n "$SYS_SESSION" ]; then ui '  %s!%s Nimbus is built for Wayland; this looks like %s. Continue at your own risk.\n\n' "$Y" "$X" "$SYS_SESSION"; fi
  if [ "$DETECT_PM" = none ]; then ui '  %s!%s Unknown package manager: system packages will not be installed for you.\n\n' "$Y" "$X"; fi
}
choose_options() {
  ui '  %sOptions%s  %s(Enter accepts the default)%s\n' "$B" "$X" "$D" "$X"
  if [ "$SET_VOICE" = 0 ]; then if ask_yn "Voice control: talk to Nimbus (speech-to-text on this PC)?" 1; then VOICE=1; else VOICE=0; fi; fi
  if [ "$VOICE" = 1 ]; then
    if [ "$HAS_NV" = 1 ] && [ "$SET_CUDA" = 0 ]; then
      if ask_yn "Use your NVIDIA GPU for speech (adds CUDA libraries, a few hundred MB)?" 1; then CUDA=auto; else CUDA=0; fi
      USE_CUDA=0; if [ "$CUDA" != 0 ]; then USE_CUDA=1; fi
      if [ "$SET_MODEL" = 0 ] && [ -z "${NIMBUS_WHISPER:-}" ]; then pick_model; fi
    fi
    if [ "$SET_MODEL" = 0 ]; then ask_model; fi
  fi
  if [ "$SET_CAMERA" = 0 ]; then if ask_yn "Camera features (OpenCV and MediaPipe, for gestures and posture; the camera stays off until you turn a feature on in Settings)?" 1; then CAMERA=1; else CAMERA=0; fi; fi
  if [ "$SET_EXT" = 0 ]; then if ask_yn "Register the browser extension host (Chrome, Chromium, Brave, Edge)?" 1; then EXT=1; else EXT=0; fi; fi
  if [ "$SET_PARTS" = 0 ]; then
    if ask_yn "Natural voice: Kokoro and Pocket TTS talk-back voices (adds PyTorch, a few hundred MB)?" 1; then NATURAL=1; else NATURAL=0; fi
    if [ "$VOICE" = 1 ]; then if ask_yn "Wake word: say the wake word instead of pressing a key?" 1; then WAKE=1; else WAKE=0; fi; else WAKE=0; fi
    if ask_yn "Offline translation (the language pair is downloaded the first time you translate)?" 1; then TRANSLATE=1; else TRANSLATE=0; fi
    if ask_yn "Screen text reading (Tesseract; with an NVIDIA card also a GPU reader, about 2 GB)?" 1; then OCR=1; else OCR=0; fi
    if ask_yn "Extra integrations: YouTube Music, your Telegram account, meeting search?" 1; then EXTRAS=1; else EXTRAS=0; fi
  fi
  if [ "$SET_AUTOSTART" = 0 ]; then if ask_yn "Start Nimbus with your computer (edits your Hyprland config, with a backup)?" 1; then AUTOSTART=1; else AUTOSTART=0; fi; fi
  if [ "$SET_CLAUDE" = 0 ]; then
    if have claude; then CLAUDE=0
    elif ask_yn "Install Claude Code, Nimbus's default AI brain (official installer from claude.ai)?" 1; then CLAUDE=1; else CLAUDE=0; fi
  fi
  if [ "$CLAUDE" = auto ]; then CLAUDE=0; fi
  ui '\n'
}
confirm_screen() {
  ui '  %sReady to install%s\n' "$B" "$X"
  ui '    %-18s %s\n' "System packages" "$([ "$DETECT_PM" = none ] && echo 'skipped (unknown package manager)' || echo "via $DETECT_PM, asks for your password once")"
  if [ "$VOICE" = 1 ]; then
    ui '    %-18s %s\n' "Voice" "faster-whisper, model $wm (~$(wm_size "$wm") GB)$([ "$USE_CUDA" = 1 ] && echo ', with CUDA')"
  else ui '    %-18s %s\n' "Voice" "off"; fi
  ui '    %-18s %s\n' "Camera features" "$([ "$CAMERA" = 1 ] && echo 'OpenCV + MediaPipe (camera stays off by default)' || echo off)"
  ui '    %-18s %s\n' "Browser extension" "$([ "$EXT" = 1 ] && echo 'register the native host' || echo off)"
  ui '    %-18s %s\n' "Start at login" "$([ "$AUTOSTART" = 1 ] && echo yes || echo no)"
  ui '    %-18s %s\n' "Natural voice" "$([ "$NATURAL" = 1 ] && echo 'Kokoro, Pocket TTS, Edge voices' || echo off)"
  ui '    %-18s %s\n' "Wake word" "$([ "$WAKE" = 1 ] && [ "$VOICE" = 1 ] && echo 'openwakeword' || echo off)"
  ui '    %-18s %s\n' "Offline translation" "$([ "$TRANSLATE" = 1 ] && echo 'argostranslate (language pair downloaded on first use)' || echo off)"
  ui '    %-18s %s\n' "Screen text reading" "$([ "$OCR" = 1 ] && echo 'pytesseract, GPU reading with an NVIDIA card' || echo off)"
  ui '    %-18s %s\n' "Extra integrations" "$([ "$EXTRAS" = 1 ] && echo 'ytmusicapi, telethon, fastembed' || echo off)"
  ui '    %-18s %s\n' "Claude Code" "$(if have claude; then echo 'already installed'; elif [ "$CLAUDE" = 1 ]; then echo 'install'; else echo 'skip'; fi)"
  [ "$DRY" = 1 ] && ui '    %-18s %s\n' "Dry run" "nothing will be changed"
  ui '    %-18s %s\n\n' "Log" "$LOG"
  if ! ask_yn "Start the install?" 1; then ui '\n  Nothing was changed.\n'; exit 0; fi
  ui '\n'
}
get_sudo() {
  [ "$DRY" = 0 ] && [ "$DETECT_PM" != none ] && have sudo || return 0
  if [ "$(id -u)" = 0 ]; then return 0; fi
  ui '  %sNimbus needs your password once, to install system packages.%s\n' "$D" "$X"
  if command sudo -v </dev/tty; then
    ( while kill -0 "$$" 2>/dev/null; do command sudo -n true 2>/dev/null || exit 0; sleep 45; done ) >/dev/null 2>&1 &
    SUDO_PID=$!
  else
    warn "sudo did not authenticate: the system package step will fail. Fix: run this installer again from a terminal where sudo works."
  fi
  ui '\n'
}

# ---------------------------------------------------------------- running steps, each with its own live view
STEP_N=0; STEP_TOTAL=15; S_TITLE=(); S_ST=(); S_SEC=(); S_NOTE=(); LAST_RC=0; SPIN_PID=""
step_line() {  # step_line <n> <title> <status> <seconds> <note>
  local sym col t=""
  case "$3" in ok) sym=$OKS; col=$G ;; warn) sym=$WARNS_; col=$Y ;; fail) sym=$BADS; col=$R ;; *) sym=$DASHS; col=$D ;; esac
  if [ "$3" != skip ]; then t="$(printf '%3ss' "$4")"; fi
  ui '  %s%s%s [%2s/%s] %-40s %s%s%s %s%s%s\n' "$col" "$sym" "$X" "$1" "$STEP_TOTAL" "$2" "$D" "$t" "$X" "$D" "$5" "$X"
}
clean_tail() {  # the last few readable lines of a step's output
  { tail -n 60 "$1" | tr '\r' '\n' | sed -e 's/\x1b\[[0-9;?]*[A-Za-z]//g' | tr -d '\000-\010\013-\037' | grep -v '^[[:space:]]*$' | tail -n "$2"; } 2>/dev/null || true
}
spin() {  # background: draws the spinner line and the dimmed tail of the step's output
  set +e; trap - EXIT INT TERM
  local label="$1" f="$2" t0="$3" i=0 n=${#FRAMES[@]} k line txt out w=$((COLS - 10)) tl=()
  while :; do
    if [ $((i % 3)) = 0 ]; then
      tl=(); while IFS= read -r line; do tl+=("$line"); done < <(clean_tail "$f" "$TAILN")
    fi
    out=$'\033['"$((TAILN + 1))"$'A\r\033[2K'"  ${C}${FRAMES[i % n]}${X} ${label}  ${D}$((SECONDS - t0))s${X}"$'\n'
    for ((k=0; k<TAILN; k++)); do
      txt="${tl[k]:-}"; txt="${txt#"${txt%%[![:space:]]*}"}"; txt="${txt:0:w}"
      out+=$'\033[2K'"      ${D}${txt}${X}"$'\n'
    done
    printf '%s' "$out" >&3
    i=$((i + 1)); sleep 0.1
  done
}
run_step() {  # run_step <title> <function> [enabled 1|0] [why skipped]
  local title="$1" fn="$2" on="${3:-1}" why="${4:-you chose not to}" start rc=0 before st note="" f
  STEP_N=$((STEP_N + 1)); STEP_NOTE=""; LAST_RC=0
  if [ "$UI" = 0 ]; then  # plain run: exactly the old behaviour, a failure stops the install
    if [ "$on" = 1 ]; then "$fn"; fi
    return 0
  fi
  if [ "$on" != 1 ]; then
    S_TITLE+=("$title"); S_ST+=(skip); S_SEC+=(0); S_NOTE+=("$why"); step_line "$STEP_N" "$title" skip 0 "$why"; return 0
  fi
  f="$WORK/step$STEP_N.log"; : > "$f"; before=${#WARNS[@]}; start=$SECONDS
  if [ "$MOVE" = 1 ]; then
    printf '\033[?25l' >&3
    local i; for ((i=0; i<=TAILN; i++)); do printf '\n' >&3; done
    spin "[$STEP_N/$STEP_TOTAL] $title" "$f" "$start" &
    SPIN_PID=$!
  else
    ui '  [%s/%s] %s ... ' "$STEP_N" "$STEP_TOTAL" "$title"
  fi
  if "$fn" >>"$f" 2>&1 </dev/null; then rc=0; else rc=$?; fi
  if [ -n "$SPIN_PID" ]; then { kill "$SPIN_PID"; wait "$SPIN_PID"; } 2>/dev/null || true; SPIN_PID=""; fi
  if [ "$MOVE" = 1 ]; then printf '\033[%sA\r\033[J\033[?25h' "$((TAILN + 1))" >&3; fi
  st=ok; if [ "${#WARNS[@]}" -gt "$before" ]; then st=warn; fi; if [ "$rc" != 0 ]; then st=fail; fi
  note="$STEP_NOTE"
  if [ "$DRY" = 0 ]; then { printf '\n-- [%s/%s] %s (%s)\n' "$STEP_N" "$STEP_TOTAL" "$title" "$st"; cat "$f"; } >> "$LOG" 2>/dev/null || true; fi
  if [ "$MOVE" = 0 ]; then ui '%s (%ss)\n' "$st" "$((SECONDS - start))"; else step_line "$STEP_N" "$title" "$st" "$((SECONDS - start))" "$note"; fi
  if [ "$st" = fail ]; then
    clean_tail "$f" 6 | while IFS= read -r line; do ui '        %s%s%s\n' "$R" "${line:0:$((COLS - 12))}" "$X"; done
  fi
  S_TITLE+=("$title"); S_ST+=("$st"); S_SEC+=("$((SECONDS - start))"); S_NOTE+=("$note"); LAST_RC=$rc
  return 0
}

# ================================================================ the steps
# ---------------------------------------------------------------- system packages
# One package that a distro does not carry must not abort the whole install: try the lot, then one by one.
pm_each() {  # usage: pm_each <install command words...> -- <packages...>
  local cmd=() pk=() failed=() p
  while [ "$1" != "--" ]; do cmd+=("$1"); shift; done; shift; pk=("$@")
  do_ "${cmd[@]}" "${pk[@]}" && return 0
  warn "One of those packages did not install; trying them one at a time"
  for p in "${pk[@]}"; do do_ "${cmd[@]}" "$p" || { warn "Could not install $p (some features may be missing)"; failed+=("$p"); }; done
  if [ ${#failed[@]} -gt 0 ]; then todo "Some system packages did not install" "${cmd[*]} ${failed[*]}"; fi
  return 0
}
step_packages() {
# Needed by the daemon (system python3), the screen/clipboard/audio tools it calls, the phone bridge (cryptography,
# openssl, qrencode), the scheduler (dateutil, tzlocal), the wallet (argon2, pynacl, keyring) and video editing (ffmpeg).
if have pacman; then
  PM=pacman
  local PKGS=(python python-pip python-pillow python-packaging python-numpy python-cryptography python-dateutil python-tzlocal python-yaml python-pypdf python-psutil python-evdev
        grim slurp ydotool wtype wl-clipboard libpulse libnotify xdg-utils dbus ffmpeg git openssl qrencode tesseract tesseract-data-eng
        python-argon2-cffi python-pynacl python-keyring)
  PKGS+=(python-gobject at-spi2-core python-dateparser espeak-ng)   # screen reading by name (PyGObject + AT-SPI), date phrases, the phonemiser Kokoro uses
  local missing=() p; for p in "${PKGS[@]}"; do pacman -Qq "$p" >/dev/null 2>&1 || missing+=("$p"); done
  if [ ${#missing[@]} -gt 0 ]; then say "Installing: ${missing[*]}"; pm_each sudo pacman -S --needed --noconfirm -- "${missing[@]}"; else STEP_NOTE="already installed"; fi
  if ! have_qs; then
    QS_FIX="install the AUR package quickshell (for example: paru -S quickshell)"
    if have paru; then do_ paru -S --needed --noconfirm quickshell || warn "Quickshell did not install from the AUR"
    elif have yay; then do_ yay -S --needed --noconfirm quickshell || warn "Quickshell did not install from the AUR"; fi
  fi
elif have apt-get; then
  PM=apt
  say "Installing system packages (apt)"
  pm_each sudo apt-get install -y -- python3 python3-pip python3-venv python3-pil python3-numpy python3-packaging python3-cryptography python3-dateutil python3-tzlocal python3-yaml python3-pypdf python3-psutil python3-evdev \
    grim slurp ydotool wtype wl-clipboard pulseaudio-utils libnotify-bin xdg-utils dbus ffmpeg git openssl qrencode tesseract-ocr \
    python3-argon2 python3-nacl python3-keyring
  pm_each sudo apt-get install -y -- python3-gi gir1.2-atspi-2.0 python3-dateparser espeak-ng
  have_qs || QS_FIX="build it from https://quickshell.org (it is not packaged for this distro)"
elif have dnf; then
  PM=dnf
  say "Installing system packages (dnf)"
  pm_each sudo dnf install -y -- python3 python3-pip python3-pillow python3-numpy python3-packaging python3-cryptography python3-dateutil python3-tzlocal python3-pyyaml python3-pypdf python3-psutil python3-evdev \
    grim slurp ydotool wtype wl-clipboard pulseaudio-utils libnotify xdg-utils dbus-tools ffmpeg-free git openssl qrencode tesseract \
    python3-argon2-cffi python3-pynacl python3-keyring
  pm_each sudo dnf install -y -- python3-gobject at-spi2-core python3-dateparser espeak-ng
  have_qs || QS_FIX="install it from the Fedora COPR errornointernet/quickshell, or https://quickshell.org"
else
  PM=none
  warn "Unknown package manager: install python3 (with Pillow, numpy, cryptography, dateutil, tzlocal, argon2-cffi, pynacl, keyring), grim, slurp, ydotool, wl-clipboard, ffmpeg, git and parec yourself"
  have_qs || QS_FIX="build it from https://quickshell.org"
fi
return 0
}

# Python modules the daemon (system python3) needs that the distro did not give us: pip into the user site as a fallback.
# pyrage (encrypted wallet backups) is not packaged by distros, so it always comes from pip. Safe to repeat.
step_pip() {
if have python3; then
  local pipmiss=() pipfail=() pair p
  for pair in cryptography:cryptography dateutil:python-dateutil tzlocal:tzlocal yaml:pyyaml argon2:argon2-cffi nacl:pynacl keyring:keyring \
              pypdf:pypdf psutil:psutil PIL:pillow numpy:numpy packaging:packaging pyrage:pyrage dateparser:dateparser; do
    python3 -c "import ${pair%%:*}" 2>/dev/null || pipmiss+=("${pair##*:}")
  done
  if [ "$CAMERA" = 1 ]; then  # camera features: OpenCV reads the camera, MediaPipe recognises hands and faces. Nothing opens a camera until a feature is switched on.
    # mediapipe brings its own opencv-contrib (cv2); a second OpenCV build next to it would overwrite files, so cv2 is only added alone.
    if ! python3 -c "import mediapipe" 2>/dev/null; then pipmiss+=("mediapipe")
    elif ! python3 -c "import cv2" 2>/dev/null; then pipmiss+=("opencv-python-headless"); fi
  fi
  if [ ${#pipmiss[@]} -gt 0 ]; then
    if python3 -m pip --version >/dev/null 2>&1; then
      say "Installing Python packages with pip (user): ${pipmiss[*]}"
      for p in "${pipmiss[@]}"; do
        do_ python3 -m pip install -q --user --break-system-packages "$p" 2>/dev/null \
          || do_ python3 -m pip install -q --user "$p" || { warn "Could not pip install $p (some features may be missing)"; pipfail+=("$p"); }
      done
      if [ ${#pipfail[@]} -gt 0 ]; then todo "Some Python packages did not install" "python3 -m pip install --user ${pipfail[*]}"; fi
    else
      warn "These Python packages are missing and pip is not available: ${pipmiss[*]}"
      todo "Install pip, then the missing Python packages" "python3 -m pip install --user ${pipmiss[*]}"
    fi
  else STEP_NOTE="all present"; fi
  if [ "$CAMERA" = 1 ] && python3 -c "import mediapipe" 2>/dev/null; then   # the MediaPipe model files (gestures, hands, face, pose; ~26 MB): official Google storage, size and SHA-256 checked
    (cd "$DIR" && do_ python3 -m camera.models) || warn "The camera models did not download; Settings, Camera, Download model can retry."
  fi
elif [ "$UI" = 1 ]; then
  warn "python3 was not found: Nimbus cannot run without it."
  todo "Install Python 3, then run this installer again" "$DIR/install.sh"
  return 1
fi
return 0
}

# ---------------------------------------------------------------- input (ydotool needs /dev/uinput)
step_input() {
if ! systemctl --user is-active --quiet ydotool 2>/dev/null && ! pgrep -x ydotoold >/dev/null; then
  say "Starting ydotoold (types and clicks for Nimbus)"
  if systemctl --user cat ydotool >/dev/null 2>&1; then
    do_ systemctl --user enable --now ydotool || { todo "The ydotool service did not start (typing and clicking need it)" "systemctl --user enable --now ydotool"; return 1; }
  else
    warn "No ydotool user service found: run 'ydotoold' at login"
    todo "Start ydotoold at login (typing and clicking need it)" "ydotoold"
  fi
else STEP_NOTE="already running"; fi
if [ ! -w "$UINPUT" ]; then
  if [ -e "$UINPUT" ]; then
    warn "Clicking and typing need $UINPUT: run  echo 'KERNEL==\"uinput\", GROUP=\"input\", MODE=\"0660\"' | sudo tee /etc/udev/rules.d/80-uinput.rules && sudo usermod -aG input ${USER:-$(id -un)}  then log in again."
    todo "Let Nimbus click and type (then log in again)" "echo 'KERNEL==\"uinput\", GROUP=\"input\", MODE=\"0660\"' | sudo tee /etc/udev/rules.d/80-uinput.rules && sudo usermod -aG input ${USER:-$(id -un)}"
  else
    warn "Clicking and typing need /dev/uinput: run  echo uinput | sudo tee /etc/modules-load.d/uinput.conf && sudo modprobe uinput  then log in again."
    todo "Let Nimbus click and type (then log in again)" "echo uinput | sudo tee /etc/modules-load.d/uinput.conf && sudo modprobe uinput"
  fi
fi
return 0
}

# ---------------------------------------------------------------- voice (faster-whisper)
step_voice_env() {
  if [ ! -x "$VENV/bin/python" ]; then
    say "Creating the voice environment in $VENV"
    do_ python3 -m venv "$VENV" || { todo "The voice environment could not be created" "python3 -m venv $VENV   (Debian/Ubuntu: sudo apt install python3-venv first)"; return 1; }
  fi
  local extra=()
  if [ "$USE_CUDA" = 1 ]; then extra=(nvidia-cublas-cu12 "nvidia-cudnn-cu12<10"); fi
  if [ "$DRY" = 1 ] || ! "$VENV/bin/python" -c "import faster_whisper" 2>/dev/null; then
    say "Installing faster-whisper${extra:+ with CUDA libraries} (a few hundred MB)"
    do_ "$VENV/bin/pip" install "${PIPQ[@]}" --upgrade pip || { todo "pip could not be updated in the voice environment" "$VENV/bin/pip install --upgrade pip"; return 1; }
    do_ "$VENV/bin/pip" install "${PIPQ[@]}" faster-whisper numpy "${extra[@]}" \
      || { todo "faster-whisper did not install (voice will not work)" "$VENV/bin/pip install faster-whisper numpy${extra[*]:+ ${extra[*]}}"; return 1; }
  else STEP_NOTE="already installed"; fi
  return 0
}
step_model() {
  # The speech model itself (not a package): fetch it now, so voice works the moment Nimbus starts.
  local size; size="$(wm_size "$wm")"
  say "Downloading the speech model ($wm, about ${size:-?} GB, once)"
  if [ "$DRY" = 1 ]; then
    echo "   would run: $VENV/bin/python -c download_model('$wm')"
  elif ! "$VENV/bin/python" -c "from faster_whisper import download_model; download_model('$wm')"; then
    warn "The speech model did not download; Nimbus fetches it the first time you talk to it."
    todo "The speech model did not download (Nimbus retries on first use)" "$VENV/bin/python -c \"from faster_whisper import download_model; download_model('$wm')\""
  fi
  return 0
}

# ---------------------------------------------------------------- optional parts (natural voice, wake word, translation, OCR, extras)
# Two Pythons are involved. nimbusd.py runs on the system python3, so what the daemon imports goes there (pip --user).
# voice/listen.py (wake word, echo cancelling) and the talk-back worker (Kokoro) run on the voice venv, so those go there.
# None of these steps may stop the install: a failure becomes a warning and a line in "Still to do". Settings, System
# ("Install missing parts") can install any of them later.
py_minor() { "$1" -c 'import sys; print(sys.version_info[0] * 100 + sys.version_info[1])' 2>/dev/null || echo 0; }
torch_args() {  # CPU PyTorch unless an NVIDIA card is used: the default Linux wheel carries gigabytes of CUDA libraries
  if [ "$USE_CUDA" = 1 ]; then return 0; fi
  printf '%s\n' --index-url https://download.pytorch.org/whl/cpu --extra-index-url https://pypi.org/simple
}
ensure_voice_env() {
  if [ -x "$VENV/bin/python" ] || [ "$DRY" = 1 ]; then return 0; fi
  say "Creating the Python environment in $VENV"
  do_ python3 -m venv "$VENV" || { todo "The Python environment could not be created" "python3 -m venv $VENV   (Debian/Ubuntu: sudo apt install python3-venv first)"; return 1; }
}
pip_daemon() {  # pip install into the system python3 (user site). usage: pip_daemon <what it is for> <pip args...>
  local what="$1"; shift
  if ! have python3 || ! python3 -m pip --version >/dev/null 2>&1; then
    warn "pip for python3 is missing, so $what was not installed"; todo "Install pip, then $what" "python3 -m pip install --user $*"; return 1
  fi
  do_ python3 -m pip install "${PIPQ[@]}" --user --break-system-packages "$@" 2>/dev/null \
    || do_ python3 -m pip install "${PIPQ[@]}" --user "$@" \
    || { warn "Could not install $what (the feature stays off)"; todo "$what did not install (Settings, System can retry)" "python3 -m pip install --user $*"; return 1; }
}
daemon_missing() {  # daemon_missing pip-name:module ... -> MISS = the pip names whose module the system python3 cannot import
  MISS=(); local pair
  for pair in "$@"; do python3 -c "import ${pair#*:}" 2>/dev/null || MISS+=("${pair%%:*}"); done
}
step_natural() {
  local targs=() tv="$VENV" done_one=0
  mapfile -t targs < <(torch_args)
  ensure_voice_env || return 0
  # Kokoro supports Python 3.12 and older. A newer venv gets a sibling venv (<venv>-tts) that the talk-back finder also searches.
  if [ "$DRY" = 0 ] && [ "$(py_minor "$VENV/bin/python")" -gt 312 ]; then
    tv="$VENV-tts"
    if [ ! -x "$tv/bin/python" ]; then
      if have uv; then do_ uv venv --python 3.12 --seed "$tv" >/dev/null 2>&1 || true
      else local alt; for alt in python3.12 python3.11 python3.10; do if have "$alt"; then do_ "$alt" -m venv "$tv" && break; fi; done; fi
    fi
    if [ ! -x "$tv/bin/python" ]; then
      warn "Kokoro needs Python 3.12 or older and only a newer one was found: the Kokoro voice was skipped"
      todo "Natural voice (Kokoro): install uv or python3.12, then run this installer again" "uv venv --python 3.12 --seed $tv && $tv/bin/pip install ${targs[*]} torch kokoro"
      tv=""
    fi
  fi
  if [ -n "$tv" ]; then
    if [ "$DRY" = 1 ] || ! "$tv/bin/python" -c "import torch, kokoro" 2>/dev/null; then
      say "Installing Kokoro with CPU PyTorch (several hundred MB)"
      do_ "$tv/bin/pip" install "${PIPQ[@]}" "${targs[@]}" torch "kokoro>=0.9.4" \
        || { warn "Kokoro did not install (the Edge and Pocket voices may still work)"; todo "Kokoro did not install (Settings, System can retry)" "$tv/bin/pip install ${targs[*]} torch kokoro"; }
    else done_one=1; fi
  fi
  daemon_missing edge-tts:edge_tts pocket-tts:pocket_tts
  if [ "$DRY" = 1 ] || [ ${#MISS[@]} -gt 0 ]; then
    local want=("${MISS[@]}"); [ "${#want[@]}" -gt 0 ] || want=(edge-tts pocket-tts)
    say "Installing the Edge and Pocket voices (python3, user): ${want[*]}"
    pip_daemon "the Edge and Pocket voices" "${targs[@]}" "${want[@]}" || true
  elif [ "$done_one" = 1 ]; then STEP_NOTE="already installed"; fi
  return 0
}
step_wake() {
  ensure_voice_env || return 0
  # openwakeword pins tflite-runtime on Linux, which has no wheel for Python 3.12 and newer; Nimbus runs it on onnx, so it is
  # installed alone, after the packages it really needs.
  if [ "$DRY" = 1 ] || ! "$VENV/bin/python" -c "import openwakeword" 2>/dev/null; then
    say "Installing openwakeword (wake word)"
    do_ "$VENV/bin/pip" install "${PIPQ[@]}" onnxruntime scipy scikit-learn tqdm requests \
      && do_ "$VENV/bin/pip" install "${PIPQ[@]}" --no-deps "openwakeword>=0.6" \
      || { warn "openwakeword did not install (the wake word stays off)"; todo "openwakeword did not install (Settings, System can retry)" "$VENV/bin/pip install onnxruntime scipy scikit-learn tqdm requests && $VENV/bin/pip install --no-deps openwakeword"; return 0; }
  else STEP_NOTE="already installed"; fi
  # Echo cancelling: the speexdsp Python module is built from source (swig, a C compiler and the speexdsp headers). Best effort;
  # without it Nimbus uses PipeWire's echo cancel or its own software canceller.
  if [ "$DRY" = 0 ] && ! "$VENV/bin/python" -c "import speexdsp" 2>/dev/null; then
    if have swig && have gcc && have pkg-config && pkg-config --exists speexdsp 2>/dev/null; then
      "$VENV/bin/pip" install "${PIPQ[@]}" speexdsp || STEP_NOTE="echo cancelling module did not build (built-in canceller is used)"
    else STEP_NOTE="${STEP_NOTE:+$STEP_NOTE; }echo cancelling module skipped (needs swig, gcc, speexdsp headers)"; fi
  fi
  return 0
}
step_translate() {
  local targs=(); mapfile -t targs < <(torch_args)
  daemon_missing argostranslate:argostranslate
  if [ "$DRY" = 1 ] || [ ${#MISS[@]} -gt 0 ]; then
    say "Installing argostranslate (offline translation, CPU PyTorch inside)"
    pip_daemon "offline translation" "${targs[@]}" argostranslate || true
  else STEP_NOTE="already installed"; fi
  STEP_NOTE="${STEP_NOTE:+$STEP_NOTE; }the language pair downloads the first time you translate"
  return 0
}
step_ocr() {
  daemon_missing pytesseract:pytesseract
  if [ "$DRY" = 1 ] || [ ${#MISS[@]} -gt 0 ]; then
    say "Installing pytesseract (screen text reading)"
    pip_daemon "screen text reading" pytesseract || true
  else STEP_NOTE="already installed"; fi
  if ! have tesseract && [ "$DRY" = 0 ]; then
    warn "The tesseract program is missing, so screen text reading cannot work yet"
    todo "Install the Tesseract program (screen text reading needs it)" "sudo pacman -S tesseract tesseract-data-eng   (Debian/Ubuntu: sudo apt install tesseract-ocr)"
  fi
  step_gpu_ocr
  return 0
}
# GPU screen reading: RapidOCR on onnxruntime-gpu in its own venv (never the voice venv: onnxruntime-gpu must not
# replace the CPU onnxruntime other parts use). drawing/gpu_ocr.py starts the warm worker from it; tesseract stays the
# fallback, so every failure here is only a note.
step_gpu_ocr() {
  local ov="${NIMBUS_OCR_VENV:-$HOME/.local/share/nimbus/ocr-venv}" nv
  if [ "$USE_CUDA" != 1 ] && ! have nvidia-smi; then STEP_NOTE="${STEP_NOTE:+$STEP_NOTE; }no NVIDIA card: tesseract reads the screen"; return 0; fi
  if [ -x "$ov/bin/python" ] && [ "$DRY" = 0 ] && "$ov/bin/python" -c 'import onnxruntime as o,rapidocr_onnxruntime;assert "CUDAExecutionProvider" in o.get_available_providers()' 2>/dev/null; then
    STEP_NOTE="${STEP_NOTE:+$STEP_NOTE; }GPU reader already installed"; return 0
  fi
  say "Installing the GPU screen reader (RapidOCR + onnxruntime-gpu) in $ov"
  if have uv; then do_ uv venv --python 3.12 "$ov" >/dev/null 2>&1 || do_ uv venv "$ov" >/dev/null 2>&1 || true
  else do_ python3 -m venv "$ov" || true; fi
  if [ "$DRY" = 0 ] && [ ! -x "$ov/bin/python" ]; then warn "GPU screen reader: no environment, tesseract stays"; return 0; fi
  local pi=("$ov/bin/python" -m pip install "${PIPQ[@]}")
  if have uv; then pi=(uv pip install -p "$ov/bin/python"); fi
  if [ "$DRY" = 1 ]; then say "(dry run) would install onnxruntime-gpu nvidia cuda 12 wheels, rapidocr-onnxruntime into $ov"; return 0; fi
  "${pi[@]}" onnxruntime-gpu nvidia-cudnn-cu12 nvidia-cublas-cu12 nvidia-cuda-runtime-cu12 nvidia-cufft-cu12 \
      nvidia-curand-cu12 nvidia-cuda-nvrtc-cu12 opencv-python-headless pyclipper Shapely six PyYAML Pillow numpy \
    && "${pi[@]}" --no-deps rapidocr-onnxruntime \
    || { warn "The GPU screen reader did not install (tesseract stays)"; todo "GPU screen reading did not install (optional)" "see install.sh step_gpu_ocr"; return 0; }
  STEP_NOTE="${STEP_NOTE:+$STEP_NOTE; }GPU reader installed"
}
step_extras() {
  local pair
  for pair in ytmusicapi:ytmusicapi telethon:telethon fastembed:fastembed; do
    daemon_missing "$pair"
    if [ "$DRY" = 1 ] || [ ${#MISS[@]} -gt 0 ]; then say "Installing ${pair%%:*}"; pip_daemon "${pair%%:*}" "${pair%%:*}" || true; fi
  done
  return 0
}

# ---------------------------------------------------------------- Claude Code (the default brain)
step_claude() {
  if have claude; then say "Claude Code is already installed"; STEP_NOTE="already installed"; return 0; fi
  say "Installing Claude Code with the official installer from claude.ai"
  if [ "$DRY" = 1 ]; then echo "   would run: curl -fsSL https://claude.ai/install.sh | bash"; return 0; fi
  if ! have curl; then warn "curl is missing, so Claude Code cannot be installed"; todo "Install Claude Code (needs curl)" "curl -fsSL https://claude.ai/install.sh | bash"; return 1; fi
  if ! curl -fsSL https://claude.ai/install.sh | bash; then
    warn "Claude Code did not install; the setup lets you pick another brain."
    todo "Install Claude Code yourself" "curl -fsSL https://claude.ai/install.sh | bash"
    return 1
  fi
  PATH="$HOME/.local/bin:$PATH"
  if have claude; then CLAUDE_NEW=1; else todo "Claude Code installed but is not on your PATH yet" "export PATH=\"\$HOME/.local/bin:\$PATH\""; fi
  return 0
}

# ---------------------------------------------------------------- brain
step_config() {
do_ mkdir -p "$CONF" || return 1
if [ ! -f "$CONF/config.json" ]; then
  say "Writing $CONF/config.json"
  [ "$DRY" = 1 ] || cat > "$CONF/config.json" <<'JSON' || return 1
{
  "model": "claude-sonnet-5-5",
  "providers": []
}
JSON
else STEP_NOTE="config kept"; fi
# The install's starting defaults (nimbus_defaults.py: camera cloud vision on, features stay on, no extra confirms).
[ "$DRY" = 1 ] || python3 "$DIR/nimbus_defaults.py" install "$CONF" >/dev/null 2>&1 || warn "Could not record the default settings (Nimbus still uses them)"
if have claude; then
  say "Claude Code found: the setup lets you sign in with your Claude plan"
elif [ "$UI" = 1 ]; then
  say "Claude Code is not installed; the setup lets you pick another brain (an API key or a local model)."
else
  warn "Claude Code is not installed; the setup lets you pick another brain (an API key or a local model)."
fi
return 0
}

# ---------------------------------------------------------------- start with the desktop + keys
step_autostart() {
QSBIN=qs; have qs || ! have quickshell || QSBIN=quickshell
START="$QSBIN -p $DIR/shell -n -d"
if [ -n "${HYPRLAND_INSTANCE_SIGNATURE:-}" ] || have hyprctl; then
  # Caelestia owns hyprland.lua and keeps user additions in hypr-user.lua, so that one comes first.
  local LUA="" f CONFF already=0
  for f in "$HOME/.config/caelestia/hypr-user.lua" "$HOME/.config/hypr/hyprland.lua"; do [ -f "$f" ] && LUA="$f" && break; done
  CONFF="$HOME/.config/hypr/hyprland.conf"
  for f in "$HOME/.config/caelestia/hypr-user.lua" "$HOME/.config/hypr/hyprland.lua" "$CONFF" "$HOME"/.config/hypr/*.conf; do
    [ -f "$f" ] && grep -q "nimbus" "$f" && already=1
  done
  if [ "$already" = 1 ]; then
    say "Hyprland already starts Nimbus"; STEP_NOTE="already set up"
  elif [ -n "$LUA" ]; then
    say "Adding Nimbus to $LUA (backup: $LUA.bak-nimbus)"
    do_ cp "$LUA" "$LUA.bak-nimbus" || return 1
    [ "$DRY" = 1 ] || cat >> "$LUA" <<LUAEOF || return 1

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
    do_ cp "$CONFF" "$CONFF.bak-nimbus" || return 1
    [ "$DRY" = 1 ] || cat >> "$CONFF" <<CONFEOF || return 1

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
    todo "Start Nimbus from your autostart" "$START"
  fi
  # the key binds live in one block Nimbus manages (change them on the bar's Hotkeys page): write it now
  [ "$DRY" = 1 ] || { have python3 && python3 "$DIR/hotkeys.py" apply || true; }
else
  local AUTO="$HOME/.config/autostart/nimbus.desktop"
  if [ ! -f "$AUTO" ]; then
    say "Adding $AUTO (starts Nimbus at login)"
    [ "$DRY" = 1 ] || { mkdir -p "$(dirname "$AUTO")"; printf '[Desktop Entry]\nType=Application\nName=Nimbus\nExec=%s\n' "$START" > "$AUTO"; } || return 1
  else STEP_NOTE="already set up"; fi
  todo "Bind two keys in your desktop settings (talk, and toggle the bar)" "$QSBIN -p $DIR/shell ipc call nimbus talk     and     $QSBIN -p $DIR/shell ipc call nimbus toggle"
fi
return 0
}

# ---------------------------------------------------------------- browser extension (wallet native host)
# The Chrome id comes from the "key" in extension/manifest.json, so it is the same on every machine. Browsers whose
# profile folder does not exist yet are skipped; run this installer again after installing one.
step_extension() {
# An earlier daemon wrote its build id into the tracked extension/src/build.js, which breaks checkouts and pulls: put it back.
if have git && [ -d "$DIR/.git" ] && git -C "$DIR" status --porcelain -- extension/src/build.js 2>/dev/null | grep -q .; then
  git -C "$DIR" checkout -- extension/src/build.js 2>/dev/null || true
fi
if have python3 && [ -f "$DIR/extension/manifest.json" ]; then
  local EXTID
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
      || { warn "No browser registered yet (none found, or it failed): install Chrome/Chromium/Brave/Edge, then run this installer again"
           todo "Register the extension host (install a Chromium-based browser first)" "cd $DIR && python3 -m wallet.host.install install --chrome-extension-id $EXTID"; }
    say "Load the extension once: open chrome://extensions, turn on Developer mode, Load unpacked, pick $DIR/extension"
    todo "Load the browser extension once: open chrome://extensions, turn on Developer mode, click Load unpacked and pick this folder" "$DIR/extension"
  fi
elif [ "$UI" = 1 ]; then
  warn "The browser extension host was skipped (python3 or extension/manifest.json is missing)."
fi
return 0
}

# ---------------------------------------------------------------- first-run hand-off
# Same marker the Windows installer writes. The shell opens the setup wizard when it finds it.
json_str() { printf '%s' "$1" | sed -e 's/\\/\\\\/g' -e 's/"/\\"/g'; }
step_finish() {
if [ "$DRY" = 0 ]; then
  local voice=false claudenew=false
  if [ "$VOICE" = 1 ] && [ "$VOICE_OK" = 1 ]; then voice=true; fi
  if [ "$CLAUDE_NEW" = 1 ]; then claudenew=true; fi
  printf '{\n  "fromInstaller": true,\n  "os": "linux",\n  "claudeNew": %s,\n  "voice": %s,\n  "logPath": "%s"\n}\n' \
    "$claudenew" "$voice" "$(json_str "$LOG")" > "$CONF/first-run.json" || return 1
fi
return 0
}

# ---------------------------------------------------------------- the one closing line
compute_close() {
  QSBIN=qs; have qs || ! have quickshell || QSBIN=quickshell
  START="$QSBIN -p $DIR/shell -n -d"
  if [ "$DRY" = 1 ]; then CLOSE_KIND=say; CLOSE_MSG="Dry run finished: nothing was changed."
  elif ! have_qs; then CLOSE_KIND=warn; CLOSE_MSG="Nimbus is installed but cannot start: Quickshell is missing. ${QS_FIX:-Install it from https://quickshell.org}, then run  $START"
  elif [ -n "${HYPRLAND_INSTANCE_SIGNATURE:-}" ] || have hyprctl; then
    CLOSE_KIND=say; CLOSE_MSG="Nimbus is ready: log in again or run  $START  then press Super+Alt+Z to talk to it."
  else CLOSE_KIND=say; CLOSE_MSG="Nimbus is ready: run  $START  and its setup will help you pick a shortcut."; fi
}
summary_box() {
  local i n_fail=0 n_warn=0 head col t sym line
  for i in "${!S_ST[@]}"; do case "${S_ST[i]}" in fail) n_fail=$((n_fail+1)) ;; warn) n_warn=$((n_warn+1)) ;; esac; done
  if [ "$DRY" = 1 ]; then head="Dry run finished"; col=$C
  elif [ "$n_fail" -gt 0 ]; then head="Installed, but $n_fail step(s) failed"; col=$R
  elif [ "$n_warn" -gt 0 ] || [ "${#TODO_TXT[@]}" -gt 0 ]; then head="Installed, a few things are left for you"; col=$Y
  else head="Everything installed"; col=$G; fi
  ui '\n  %s%s%s %s%s%s %s%s\n' "$D" "$TL" "$HR" "$col$B" "$head" "$X" "$D" "$(rule $((COLS - 8 - ${#head})))$X"
  for i in "${!S_ST[@]}"; do
    case "${S_ST[i]}" in ok) sym=$OKS; col=$G ;; warn) sym=$WARNS_; col=$Y ;; fail) sym=$BADS; col=$R ;; *) sym=$DASHS; col=$D ;; esac
    t=""; [ "${S_ST[i]}" != skip ] && t="${S_SEC[i]}s"
    ui '  %s%s%s %s%s%s %-40s %s%5s %s%s\n' "$D" "$BAR" "$X" "$col" "$sym" "$X" "${S_TITLE[i]}" "$D" "$t" "${S_NOTE[i]}" "$X"
  done
  if [ "${#TODO_TXT[@]}" -gt 0 ]; then
    ui '  %s%s%s\n  %s%s%s %sStill to do (only you can do these)%s\n' "$D" "$BAR" "$X" "$D" "$BAR" "$X" "$B" "$X"
    for i in "${!TODO_TXT[@]}"; do
      ui '  %s%s%s  %s%s.%s %s\n' "$D" "$BAR" "$X" "$Y" "$((i+1))" "$X" "${TODO_TXT[i]}"
      if [ -n "${TODO_CMD[i]}" ]; then ui '  %s%s%s       %s%s%s\n' "$D" "$BAR" "$X" "$C" "${TODO_CMD[i]}" "$X"; fi
    done
  fi
  if [ "$n_fail" -gt 0 ]; then
    ui '  %s%s%s\n  %s%s%s %sFailed steps are safe to retry; it skips what is already done:%s\n  %s%s%s       %s%s/install.sh%s\n' "$D" "$BAR" "$X" "$D" "$BAR" "$X" "$B" "$X" "$D" "$BAR" "$X" "$C" "$DIR" "$X"
  fi
  if [ "$CLOSE_KIND" = warn ]; then col=$Y; else col=$G; fi
  ui '  %s%s%s\n  %s%s%s %s%s%s\n' "$D" "$BAR" "$X" "$D" "$BAR" "$X" "$col" "$CLOSE_MSG" "$X"
  if [ "$DRY" = 0 ]; then ui '  %s%s%s %sFull log: %s%s\n' "$D" "$BAR" "$X" "$D" "$LOG" "$X"; fi
  ui '  %s%s%s\n\n' "$D" "$BL$(rule $((COLS - 6)))" "$X"
}

# ================================================================ main
if [ "$UI" = 1 ]; then
  banner
  show_system
  choose_options
  confirm_screen
  get_sudo
fi

run_step "Installing system packages"    step_packages
run_step "Installing Python packages"    step_pip
run_step "Setting up typing and clicking" step_input
run_step "Creating the voice environment" step_voice_env "$VOICE"
if [ "$LAST_RC" != 0 ] && [ "$VOICE" = 1 ]; then VOICE_OK=0; fi
run_step "Downloading the speech model"  step_model "$([ "$VOICE" = 1 ] && [ "$VOICE_OK" = 1 ] && echo 1 || echo 0)" "$([ "$VOICE" = 1 ] && echo 'the voice environment failed' || echo 'voice is off')"
run_step "Installing natural voice"      step_natural "$NATURAL"
run_step "Installing wake word"          step_wake "$([ "$WAKE" = 1 ] && [ "$VOICE" = 1 ] && echo 1 || echo 0)" "$([ "$VOICE" = 1 ] && echo 'you chose not to' || echo 'voice is off')"
run_step "Installing offline translation" step_translate "$TRANSLATE"
run_step "Installing screen text reading" step_ocr "$OCR"
run_step "Installing extra integrations" step_extras "$EXTRAS"
run_step "Installing Claude Code"        step_claude "$([ "$CLAUDE" = 1 ] && echo 1 || echo 0)" "$(have claude && echo 'already installed' || echo 'you chose not to')"
run_step "Saving Nimbus settings"        step_config
run_step "Starting Nimbus with your desktop" step_autostart "$AUTOSTART"
run_step "Registering the browser extension" step_extension "$EXT"
run_step "Finishing up"                  step_finish

compute_close
if [ "$UI" = 1 ]; then
  if [ "$AUTOSTART" != 1 ]; then todo "Start Nimbus yourself, or add this to your autostart" "$START"; fi
  if ! have_qs && [ "$DRY" = 0 ]; then todo "Install Quickshell (Nimbus cannot start without it)" "${QS_FIX:-Install it from https://quickshell.org}"; fi
  summary_box
elif [ "$CLOSE_KIND" = warn ]; then warn "$CLOSE_MSG"
else say "$CLOSE_MSG"; fi
