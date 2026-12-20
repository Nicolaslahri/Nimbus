#!/usr/bin/env bash
# Nimbus one-line installer for Linux.
#   curl -fsSL https://raw.githubusercontent.com/Nicolaslahri/Nimbus/main/get.sh | bash
# Pass options to the installer after "-s --":  ... | bash -s -- --yes --no-voice
# Pick another branch or fork:  ... | bash -s -- --branch integ/final   (or NIMBUS_BRANCH / NIMBUS_REPO)
# It clones Nimbus into ~/.local/share/nimbus/app (NIMBUS_DATA/app), or updates that clone without touching local
# changes, then runs install.sh there. Everything is wrapped in main() so a half-downloaded script does nothing.
set -euo pipefail

main() {
  local repo="${NIMBUS_REPO:-https://github.com/Nicolaslahri/Nimbus.git}" branch="${NIMBUS_BRANCH:-main}"
  local data="${NIMBUS_DATA:-${XDG_DATA_HOME:-$HOME/.local/share}/nimbus}" args=()
  while [ $# -gt 0 ]; do
    case "$1" in
      --branch) [ $# -ge 2 ] || { echo "--branch needs a name"; exit 1; }; branch="$2"; shift ;;
      --branch=*) branch="${1#--branch=}" ;;
      --repo) [ $# -ge 2 ] || { echo "--repo needs a URL"; exit 1; }; repo="$2"; shift ;;
      --repo=*) repo="${1#--repo=}" ;;
      *) args+=("$1") ;;
    esac
    shift
  done
  local app="$data/app" B="" D="" G="" Y="" R="" X=""
  if [ -t 1 ] && [ -z "${NO_COLOR:-}" ] && [ "${TERM:-dumb}" != dumb ]; then
    B=$'\033[1m'; D=$'\033[2m'; G=$'\033[32m'; Y=$'\033[33m'; R=$'\033[31m'; X=$'\033[0m'
  fi
  say()  { printf '%s==>%s %s\n' "$B$G" "$X" "$*"; }
  note() { printf '%s!!%s %s\n' "$B$Y" "$X" "$*"; }
  die()  { printf '%sxx%s %s\n' "$B$R" "$X" "$*" >&2; exit 1; }
  have() { command -v "$1" >/dev/null 2>&1; }

  printf '\n  %sNimbus%s %sone-line installer%s\n\n' "$B" "$X" "$D" "$X"
  [ "$(uname -s)" = Linux ] || die "This installer is for Linux. On Windows use the Nimbus-Setup.exe from the README."

  mkdir -p "$data" || die "Cannot create $data"
  if [ -d "$app/.git" ] && have git; then
    local cur
    cur="$(git -C "$app" remote get-url origin 2>/dev/null || true)"
    if [ -n "$cur" ] && [ "${cur%.git}" != "${repo%.git}" ]; then
      note "$app is a clone of $cur, not $repo: using it as it is."
    elif [ -n "$(git -C "$app" status --porcelain 2>/dev/null)" ]; then
      note "$app has local changes: leaving it exactly as it is (no update)."
    else
      say "Updating Nimbus ($branch)"
      if git -C "$app" fetch --quiet --depth 1 origin "$branch" 2>/dev/null; then
        if [ "$(git -C "$app" rev-parse --abbrev-ref HEAD 2>/dev/null)" != "$branch" ]; then
          git -C "$app" checkout --quiet "$branch" 2>/dev/null || git -C "$app" checkout --quiet -b "$branch" FETCH_HEAD 2>/dev/null \
            || note "Could not switch to $branch: staying on the current branch."
        fi
        git -C "$app" merge --quiet --ff-only FETCH_HEAD 2>/dev/null \
          || note "Could not fast-forward (you have local commits?): using your copy as it is."
      else
        note "Could not reach $repo: using the copy you already have."
      fi
    fi
  elif [ -f "$app/install.sh" ]; then
    note "$app is not a git clone (or git is missing): using it as it is."
  else
    [ ! -e "$app" ] || [ -z "$(ls -A "$app" 2>/dev/null)" ] || die "$app exists but is not Nimbus. Move it away and run this again."
    if have git; then
      say "Downloading Nimbus ($branch) into $app"
      git clone --quiet --depth 1 --branch "$branch" "$repo" "$app" || die "git clone failed. Check your network, the branch name ($branch) and $repo"
    elif have curl && have tar; then
      local url="${repo%.git}/archive/refs/heads/$branch.tar.gz"
      say "git is not installed: downloading $url"
      mkdir -p "$app" && curl -fsSL "$url" | tar -xz --strip-components=1 -C "$app" || die "Download failed. Install git and run this again."
    else
      die "Need git (or curl and tar). Install git first, for example: sudo pacman -S git, sudo apt install git or sudo dnf install git"
    fi
  fi
  [ -f "$app/install.sh" ] || die "$app/install.sh is missing: the download is incomplete."

  say "Starting the installer"
  # When this script itself came down a pipe, stdin is the pipe: give install.sh the keyboard back for its questions.
  if [ ! -t 0 ] && [ -t 1 ] && ( : </dev/tty ) 2>/dev/null; then
    exec bash "$app/install.sh" ${args[@]+"${args[@]}"} </dev/tty
  fi
  exec bash "$app/install.sh" ${args[@]+"${args[@]}"}
}
main "$@"
