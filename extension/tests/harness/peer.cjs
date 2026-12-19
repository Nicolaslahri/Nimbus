const { spawn } = require("child_process");
const path = require("path");
class Peer {
  constructor() {
    this.p = spawn("python3", ["-I", path.join(__dirname, "..", "tools", "bridge_peer.py")], { stdio: ["pipe", "pipe", "inherit"] });
    this.buf = ""; this.q = [];
    this.p.stdout.on("data", (d) => { this.buf += d; let i; while ((i = this.buf.indexOf("\n")) >= 0) { const l = this.buf.slice(0, i); this.buf = this.buf.slice(i + 1); this.q.shift()(JSON.parse(l)); } });
  }
  call(cmd, args) { return new Promise((res) => { this.q.push(res); this.p.stdin.write(JSON.stringify({ cmd, ...(args || {}) }) + "\n"); }); }
  close() { try { this.p.kill(); } catch (e) { /* gone */ } }
}
module.exports = { Peer };
