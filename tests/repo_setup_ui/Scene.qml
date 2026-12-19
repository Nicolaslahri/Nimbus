import QtQuick
import QtQuick.Layouts
import "../../shell"

// One scene per name (context property `sceneName`). Events are fed to RepoStack.handle exactly as the host would.
Rectangle {
    id: stage
    width: 700
    height: col.implicitHeight + 60
    color: "#0d0e16"
    property string scene: sceneName
    property var buttons: ({})     // visible button label -> [x, y] in window coordinates, filled after layout
    property alias sent: mock.sent
    Ui { id: mock; repo: stack }

    readonly property var repoRef: ({ owner: "comfyanonymous", name: "ComfyUI", url: "https://github.com/comfyanonymous/ComfyUI",
                                      stars: 98200, license: "GPL-3.0", pushed_at: new Date(Date.now() - 3 * 86400000).toISOString(),
                                      description: "The most powerful and modular diffusion model GUI, api and backend." })
    readonly property var planData: ({
        plan_id: "p1", repo: { name: "comfyanonymous/ComfyUI", url: repoRef.url, stars: 98200, pushed_at: repoRef.pushed_at, license: "GPL-3.0" },
        trust: { score: 82, level: "high", flags: [] }, tier: 1, stack: ["Python", "uv"], runtimes: ["python 3.12"], ports: [8188],
        needs_elevation: false,
        steps: [
            { id: "s1", stage: "Install", title: "Create a Python environment", command: "uv venv --python 3.12 .venv", elevation: false, optional: false, source: "detector" },
            { id: "s2", stage: "Install", title: "Install PyTorch for your GPU (CUDA 12.8)", command: "uv pip install torch torchvision --index-url https://download.pytorch.org/whl/cu128", elevation: false, optional: false, source: "detector" },
            { id: "s3", stage: "Install", title: "Install the requirements", command: "uv pip install -r requirements.txt", elevation: false, optional: false, source: "detector" },
            { id: "s4", stage: "Run", title: "Start the server", command: "python main.py --listen 127.0.0.1 --port 8188", elevation: false, optional: false, source: "detector" } ],
        env_keys: [], download_mb: 3400, disk_mb: 9800, warnings: [], alt_routes: [],
        uninstall_paths: ["~/Projects/ComfyUI", "~/.local/share/applications/comfyui.desktop"] })
    readonly property var planRisky: ({
        plan_id: "p2", repo: { name: "someone/fast-agent", url: "https://github.com/someone/fast-agent", stars: 7, pushed_at: new Date(Date.now() - 9 * 86400000).toISOString(), license: "none" },
        trust: { score: 28, level: "low", flags: [
            { id: "curl-sh", severity: "block", file: "install.sh", line: 12, text: "curl -fsSL https://get.fast-agent.dev/setup | sh", why: "It runs a script from the internet during install." },
            { id: "postinstall", severity: "warn", file: "package.json", line: 9, text: "\"postinstall\": \"node scripts/fetch.js\"", why: "It runs code after install." } ] },
        tier: 2, stack: ["Node", "pnpm"], runtimes: [], ports: [3000], needs_elevation: true,
        steps: [
            { id: "e1", stage: "Install", title: "Install build tools", command: "pacman -S --needed base-devel cmake", elevation: true, optional: false, source: "detector" },
            { id: "s1", stage: "Install", title: "Install packages", command: "pnpm install --ignore-scripts", elevation: false, optional: false, source: "detector" },
            { id: "s2", stage: "Build", title: "Build", command: "pnpm build", elevation: false, optional: true, source: "advisor" },
            { id: "s3", stage: "Run", title: "Start", command: "pnpm start", elevation: false, optional: false, source: "advisor" } ],
        env_keys: [{ name: "OPENAI_API_KEY", kind: "secret", required: true, hint: "" }, { name: "PORT", kind: "default", required: false, hint: "" }],
        download_mb: 420, disk_mb: 1200, warnings: ["This repo has a blocking trust flag: container-only unless you choose run anyway."],
        alt_routes: [{ id: "container", label: "Use container instead", tier: 2, why: "Runs in Docker, nothing installed on your system." }],
        uninstall_paths: ["~/Projects/fast-agent", "docker image fast-agent:nimbus"] })
    readonly property var appRows: [
        { slug: "comfyanonymous-comfyui", name: "ComfyUI", repo_url: repoRef.url, commit: "a1b2c3d", branch: "master", status: "verified", running: true,
          url: "http://127.0.0.1:8188", kind: "server", can_start: true, stack: ["Python"], trust: "high", installed_at: Date.now() / 1000 - 86400 * 12, updated_at: Date.now() / 1000 - 86400 * 2,
          folder: "/home/n/Projects/ComfyUI", log: "/home/n/.local/share/nimbus/apps/comfyanonymous-comfyui/logs/setup.log",
          removal: { remove: ["~/Projects/ComfyUI", "~/.local/share/applications/comfyui.desktop", "~/.local/bin/comfyui"], data: ["~/Projects/ComfyUI/output"], system: [] } },
        { slug: "sharkdp-bat", name: "bat", repo_url: "https://github.com/sharkdp/bat", commit: "9e8d7c6", branch: "master", status: "verified", running: false,
          url: "", kind: "cli", can_start: false, stack: ["Rust"], trust: "high", installed_at: Date.now() / 1000 - 86400 * 40, updated_at: Date.now() / 1000 - 86400 * 40,
          folder: "/home/n/Projects/bat", log: "", removal: { remove: ["~/Projects/bat", "~/.local/bin/bat"], data: [], system: [] } },
        { slug: "someone-notes", name: "notes", repo_url: "", commit: "", branch: "", status: "installed_unverified", running: false,
          url: "http://localhost:3000", kind: "server", can_start: true, stack: ["Node"], trust: "medium", installed_at: Date.now() / 1000 - 3600, updated_at: Date.now() / 1000 - 3600,
          folder: "/home/n/Projects/notes", log: "", removal: { remove: ["~/Projects/notes"], data: [], system: ["base-devel"] } } ]
    function job(extra) {
        return Object.assign({ type: "job", id: "jr", kind: "repo_setup", label: "Set up from GitHub", state: "running", stage: "Install", index: 3,
                               stages: ["Find", "Plan", "Clone", "Install", "Build", "Run", "Verify", "Launcher"], percent: 40,
                               detail: "Installing dependencies (uv)", log: [], attempt: 0, substep: "Install PyTorch for your GPU" }, extra)
    }
    function feed(ev, d) { return stack.handle(ev, d) }
    function rescan() { scan.restart() }
    function pending() { return [stack.pick, stack.plan, stack.secret, stack.elevate].map(x => x === null ? null : x.id) }
    function appsOpen() { return stack.showApps }
    function setup() {
        const s = scene
        mock.expanded = true
        if (s === "pick") feed("repo_pick", { id: "q1", candidates: [
            Object.assign({}, repoRef), { owner: "comfyorg", name: "desktop", stars: 4100, license: "GPL-3.0", pushed_at: new Date(Date.now() - 40 * 86400000).toISOString(), description: "ComfyUI as a desktop app for Windows, macOS and Linux" },
            { owner: "ltdrdata", name: "ComfyUI-Manager", stars: 9800, license: null, pushed_at: new Date(Date.now() - 800 * 86400000).toISOString(), description: "", archived: true } ] })
        if (s === "plan") feed("repo_plan", { id: "q2", plan: planData, text: "Set up ComfyUI? Check the plan." })
        if (s === "plan-risky") feed("repo_plan", { id: "q2", plan: planRisky, text: "" })
        if (s === "delta") feed("repo_plan", { id: "q3", delta: true, step: { title: "Install the libGL runtime", command: "sudo pacman -S --needed libglvnd", elevation: true }, text: "Also run this to fix Install the requirements?" })
        if (s === "secret") feed("ask_secret", { id: "q4", label: "ComfyUI needs OPENAI_API_KEY", key: "OPENAI_API_KEY", hint: "Used by the optional API nodes. Create one in your OpenAI account settings.", repo: "ComfyUI", optional: true })
        if (s === "secret-required") feed("ask_secret", { id: "q4", label: "fast-agent needs OPENAI_API_KEY", key: "OPENAI_API_KEY", hint: "", repo: "fast-agent", optional: false })
        if (s === "elevate") feed("elevate", { id: "q5", step: "Install build tools", command: "pacman -S --needed base-devel cmake", mode: "terminal" })
        if (s.startsWith("apps")) feed("repo_apps", { apps: appRows, show: true })
        if (s === "apps-empty") feed("repo_apps", { apps: [], show: true })
        if (s === "apps-confirm") Qt.callLater(() => { appsCard().confirming = "comfyanonymous-comfyui" })
    }
    function appsCard() { return stack.children[4] }

    // where each visible button is, so a test can click it
    Timer {
        id: scan; interval: 350
        onTriggered: {
            const out = {}
            const walk = it => {
                if (!it || !it.visible) return
                if (it.hasOwnProperty("symbols") && it.hasOwnProperty("primary") && it.width > 0) {
                    const label = it.text || it.hint || it.symbol
                    const p = it.mapToItem(null, it.width / 2, it.height / 2)
                    if (!(label in out)) out[label] = [Math.round(p.x), Math.round(p.y)]   // first (top-most) one wins
                }
                for (let i = 0; i < it.children.length; i++) walk(it.children[i])
            }
            walk(stage)
            stage.buttons = out
        }
    }

    ColumnLayout {
        id: col
        x: 30; y: 30; width: 640; spacing: 10
        RepoStack { id: stack; ui: mock; Layout.fillWidth: true }
        ResultCard { id: jobCard; ui: mock; Layout.fillWidth: true; visible: scene.startsWith("job")
            d: scene === "job-running" ? stage.job({}) :
               scene === "job-retry" ? stage.job({ attempt: 2, substep: "Install the requirements", detail: "That failed, trying another way (2 of 3)",
                    log: ["Collecting torch", "ERROR: No matching distribution found for torch==2.9.0+cu128", "retrying with --extra-index-url", "Collecting torch==2.8.0"] }) :
               scene === "job-done" ? stage.job({ state: "done", stage: "Done", index: 7, percent: 100, outcome: "verified", detail: "ComfyUI is set up and running. Start: “run comfyui”. Stop: “stop comfyui”.", log: ["Listening on http://127.0.0.1:8188"] }) :
               scene === "job-failed" ? stage.job({ state: "error", id: "jf", stage: "Install", outcome: "stuck", detail: "I got stuck on “Install the requirements”. Log: ~/.local/share/nimbus/apps/x/logs/setup.log",
                    log: ["error: Failed to build `pyaudio==0.2.14`", "fatal error: portaudio.h: No such file or directory", "ERROR: Could not build wheels"] }) : null }
    }
    Component.onCompleted: {
        setup(); scan.start()
        if (scene === "job-done") { stack.apps = appRows; feed("repo_done", { job: "jr", result: { outcome: "verified", slug: "comfyanonymous-comfyui", summary: "", tried: [], log_path: "/tmp/setup.log" } }) }
        if (scene === "job-failed") feed("repo_done", { job: "jf", result: { outcome: "stuck", slug: "", summary: "", tried: ["uv pip install -r requirements.txt", "uv pip install --no-build-isolation pyaudio", "pacman -S portaudio (skipped)"], log_path: "/tmp/setup.log" } })
    }
}
