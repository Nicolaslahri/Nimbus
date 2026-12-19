# Universal installer

Say what you want ("install obs", "I need something to record my screen", "get the dark reader extension",
"add prettier to vs code", "install the roboto font", "install the python package for excel files",
"get https://github.com/foo/bar running"). Nimbus works out what and where from, installs it, checks that it works,
and tells you in one line. "undo", "uninstall obs" and "remove that" reverse it.

## Flow

text -> `intent` -> `search` -> `resolve` -> gate -> backend `install` -> `verify` -> `ledger` -> report

1. `installer/intent.py`. A regex gate (`looks_like_install`) decides whether to look at all. Rules read the kind
   (browser extension, VS Code extension, font, Python, Node, repo, Adobe, plain app), the editor or browser named,
   and the name. For vague asks a model names what to search; it never writes shell, and failure falls back to the rules.
2. `installer/search.py`. Every backend that fits this OS and kind searches in parallel; one slow or broken source
   costs only itself. Results get a trust tier from `installer/trust.py`.
3. `installer/resolve.py`. Rank: name match, tier (A over B over C), source order (native over flatpak over AppImage;
   winget over scoop over choco; official over AUR), popularity. The model only breaks a near tie and may never move
   to a worse tier.
4. Gate. The installer never decides to ask. `api.make_gate` builds an `Action(kind="install", source_trust=tier,
   root=...)` and calls `task.risk_gate`, which calls `safety.risk.classify`. Tier A and B are silent; tier C asks once and
   says why. Without `safety.risk` the same rule runs locally.
5. `backend.install` then `backend.verify`. A failed verify retries once on the next candidate. Chrome is the one
   exception: a dismissed "Add extension" bubble is not a reason to install something else.
6. `installer/ledger.py` writes `installed.json` (config dir) so undo works. Report: "Installed OBS Studio via pacman."
   plus an Undo on the bar (`install_done` has `undo: true`).

Events: `install_progress {id, name, text, frac}` while it runs, `install_done {id, ok, summary, undo}` at the end.
Long jobs run on a worker thread; stopping the task cancels it.

## Trust tiers

- A: official repo, Flathub verified, winget/Store, PyPI/npm exact name with a real history, Open VSX verified or
  popular, Chrome Web Store, Google Fonts.
- B: AUR with at least 50 votes and updated within a year, GitHub repo (exact owner/name, or 100+ stars), scoop main/extras.
- C: anything else: AUR with few votes, brand-new PyPI package, unsigned installers or AppImages, little-used npm,
  Adobe panel from an unknown site, GitHub repo with few stars.

## Elevation and passwords

Backends pass `elevate=True`. `RealCtx` wraps that in `pkexec` (polkit shows the user's own password dialog) on Linux
and `Start-Process -Verb RunAs` (UAC) on Windows. No password is read, stored or typed. Without a polkit agent the
backend returns `needs_terminal` and the reply includes the exact command to run.

## Where things go (never the system Python, never a global npm)

- Python libraries: venv at `<data>/nimbus/venv`. Apps: pipx.
- npm: `--prefix <data>/nimbus/npm`.
- Fonts: `~/.local/share/fonts/nimbus/<family>` (Linux), per-user Fonts folder plus HKCU registry (Windows).
- VS Code, Cursor, VSCodium extensions: the editor's own `--install-extension` (Open VSX search).
- Chrome extensions: the Nimbus browser bridge opens the Web Store page and presses Add. Chrome's own prompt is the
  only confirmation; Nimbus never clicks it.
- Adobe panels (Windows): `.zxp` unzipped to the per-user CEP folder (zip-slip checked; `PlayerDebugMode` set only for
  unsigned panels); `.ccx` through Adobe's Unified Plugin Installer.
- GitHub repos: handed to `repo_setup` when that branch is merged (`daemon.repo_setup.act`), else cloned under
  `<data>/nimbus/repos/<owner>/<name>` with `npm install --ignore-scripts`, a repo venv, or `cargo build`.

## Adding a source

Drop `installer/backends/<name>.py` ending in `BACKEND = Class()`. `installer.backends.discover(os)` imports it;
nothing else changes. Implement `available / search / install / verify / uninstall` from `installer/types.py`, and run
commands only through `ctx.run`.

## Tests

`installer/testing.py` has `FakeCtx` (scripted command output, canned HTTP, fake downloads) and `FakeBridge`.
Tests never run pacman, winget or pkexec. `tests/test_installer_resolver.py`, `tests/test_installer_backends_apps.py`.

## Old `install_tool`

`media_tools.install(name, job)` goes through `installer.api.install_media_tool`; downloads stay name-only and
checksummed (ffmpeg, yt-dlp, anton, whisper-small, opencv), no root.
