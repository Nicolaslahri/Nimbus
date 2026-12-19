// Popup: type the 6-digit pairing code shown by Nimbus. The code goes to the service worker only.
const $ = (id) => document.getElementById(id);
async function refresh() {
  const s = await chrome.runtime.sendMessage({ type: "nimbus_status" });
  $("state").textContent = s.connected ? "Connected to Nimbus" + (s.wallet ? " (wallet on)" : "") : s.paired ? "Paired, waiting for Nimbus" : "Not paired";
  $("pairbox").hidden = !!s.paired; $("unpair").hidden = !s.paired;
}
$("pair").addEventListener("click", async () => {
  const code = $("code").value.trim();
  if (!/^\d{6}$/.test(code)) { $("state").textContent = "Enter the 6 digits"; return; }
  await chrome.runtime.sendMessage({ type: "nimbus_pair", code });
  $("code").value = "";
  setTimeout(refresh, 1500);
});
$("unpair").addEventListener("click", async () => { await chrome.runtime.sendMessage({ type: "nimbus_unpair" }); refresh(); });
refresh();
