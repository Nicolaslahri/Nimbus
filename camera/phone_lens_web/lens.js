// Phone lens: append this to dispatch_web/app.js. It needs api(), el(), $ and token from that file.
// Pull only: the page does nothing with the camera until the PC asks and you tap "Take photo". The tap opens your phone's
// own camera app (with its own indicator). There is no getUserMedia and no video stream here.
(function phoneLens() {
  const POLL_MS = 2000;
  let box = null, ticker = 0, shown = "";

  function build() {
    box = el("section", "lens");
    box.id = "lens"; box.hidden = true;
    const title = el("b", "", "Nimbus asked for a photo");
    const note = el("p", "", "Tap the button to open your camera. The photo goes to your PC only, is not saved there, and works once.");
    const left = el("p", "lens-left", "");
    const input = document.createElement("input");
    input.type = "file"; input.accept = "image/*"; input.setAttribute("capture", "environment"); input.hidden = true; input.id = "lensFile";
    const go = el("button", "lens-go", "Take photo");
    go.type = "button";
    go.addEventListener("click", () => input.click());
    const msg = el("p", "msg", ""); msg.setAttribute("role", "status");
    box.append(title, note, left, go, input, msg);
    $("main").prepend(box);
    input.addEventListener("change", async () => {
      const f = input.files && input.files[0];
      input.value = "";
      if (!f || !shown) return;
      if (f.size > 6 * 1024 * 1024) { msg.textContent = "That photo is over 6 MB. Try a smaller one."; msg.classList.add("err"); return; }
      go.disabled = true; msg.classList.remove("err"); msg.textContent = "Sending...";
      try {
        const r = await fetch("/camera/photo", { method: "POST", body: f,
          headers: { "Authorization": "Bearer " + token, "X-Capture-Token": shown, "Content-Type": f.type || "image/jpeg" } });
        let d = {}; try { d = await r.json(); } catch (e) { /* not JSON */ }
        if (r.ok) { msg.textContent = "Sent. Check your PC."; shown = ""; hide(1500); }
        else { msg.textContent = d.error || ("Error " + r.status); msg.classList.add("err"); }
      } catch (e) { msg.textContent = "Could not reach your PC."; msg.classList.add("err"); }
      go.disabled = false;
    });
  }

  function hide(after) { setTimeout(() => { if (!shown && box) box.hidden = true; }, after || 0); }

  async function poll() {
    if (!token || document.hidden) return;
    try {
      const d = await api("/api/state");
      const l = d.lens;
      if (!box) build();
      if (l && l.ask && l.token) {
        shown = l.token; box.hidden = false;
        let s = l.expires_in; box.querySelector(".lens-left").textContent = s + " s left";
        clearInterval(ticker);
        ticker = setInterval(() => { s = Math.max(0, s - 1); box.querySelector(".lens-left").textContent = s + " s left"; if (!s) { shown = ""; box.hidden = true; clearInterval(ticker); } }, 1000);
      } else if (shown) { shown = ""; clearInterval(ticker); box.hidden = true; }
    } catch (e) { /* offline or signed out: try again */ }
  }
  setInterval(poll, POLL_MS);
  document.addEventListener("visibilitychange", poll);
  poll();
})();
