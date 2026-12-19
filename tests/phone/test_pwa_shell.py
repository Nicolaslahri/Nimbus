"""PWA shell (phone part 4): manifest, icons, service worker precache, design tokens, safety rules, and the node
test files (crypto, socket, router, service worker, real-Chrome run). Nothing here opens a window or a real port:
the node tests bind 127.0.0.1 on random ports and Chrome runs headless."""
import json
import os
import re
import shutil
import struct
import subprocess
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.abspath(os.path.join(HERE, "..", ".."))
WEB = os.path.join(ROOT, "phone", "web")
NODE = shutil.which("node")

# files this part owns
MINE = ["index.html", "app.js", "router.js", "ws.js", "crypto.js", "tokens.css", "base.css", "manifest.webmanifest", "sw.js"]


def read(name):
    with open(os.path.join(WEB, name), encoding="utf-8") as f:
        return f.read()


def png_size(path):
    with open(path, "rb") as f:
        head = f.read(24)
    assert head[:8] == b"\x89PNG\r\n\x1a\n", path
    return struct.unpack(">II", head[16:24])


class Manifest(unittest.TestCase):
    def setUp(self):
        self.m = json.loads(read("manifest.webmanifest"))

    def test_installable_basics(self):
        m = self.m
        self.assertEqual(m["name"], "Nimbus")
        self.assertEqual(m["display"], "standalone")
        self.assertTrue(m["start_url"].startswith("./"))
        self.assertEqual(m["scope"], "./")
        self.assertEqual(m["background_color"], "#0b1020")
        self.assertEqual(m["theme_color"], "#0b1020")

    def test_icons_exist_with_the_sizes_they_claim(self):
        by_purpose = {}
        for ic in self.m["icons"]:
            path = os.path.join(WEB, ic["src"])
            self.assertTrue(os.path.isfile(path), ic["src"])
            by_purpose.setdefault(ic["purpose"], []).append(ic)
            if ic["type"] == "image/png":
                w, h = map(int, ic["sizes"].split("x"))
                self.assertEqual(png_size(path), (w, h), ic["src"])
        sizes = {ic["sizes"] for ic in by_purpose["any"]}
        self.assertTrue({"192x192", "512x512"} <= sizes, "Android needs 192 and 512")
        self.assertIn("maskable", by_purpose)
        self.assertEqual(png_size(os.path.join(WEB, "icons/apple-touch-icon.png")), (180, 180), "iOS home screen icon")

    def test_share_target_posts_multipart_to_the_service_worker(self):
        st = self.m["share_target"]
        self.assertEqual(st["method"], "POST")
        self.assertEqual(st["enctype"], "multipart/form-data")
        self.assertEqual(st["action"], "/share-target")
        self.assertTrue({"title", "text", "url", "files"} <= set(st["params"]))

    def test_shortcuts_point_at_routes(self):
        urls = [s["url"] for s in self.m["shortcuts"]]
        self.assertIn("./#/talk", urls)
        for s in self.m["shortcuts"]:
            self.assertTrue(os.path.isfile(os.path.join(WEB, s["icons"][0]["src"])))


class Shell(unittest.TestCase):
    def setUp(self):
        self.index = read("index.html")
        self.sw = read("sw.js")
        m = re.search(r"const SHELL = \[(.*?)\];", self.sw, re.S)
        self.shell = re.findall(r'"\./?([^"]*)"', m.group(1))

    def test_every_precached_file_exists(self):
        self.assertIn("index.html", self.shell)
        for f in self.shell:
            if f:
                self.assertTrue(os.path.isfile(os.path.join(WEB, f)), f)

    def test_everything_index_loads_is_precached_so_the_app_opens_offline(self):
        for src in re.findall(r'(?:src|href)="\./([^"]+)"', self.index):
            self.assertIn(src, self.shell, src)

    def test_extension_scripts_exist_because_a_missing_one_can_fail_the_worker(self):
        m = re.search(r"const EXTENSION_SCRIPTS = \[(.*?)\];", self.sw)
        for f in re.findall(r'"\./([^"]+)"', m.group(1)):
            self.assertTrue(os.path.isfile(os.path.join(WEB, f)), f)
            self.assertIn(f, self.shell)

    def test_modules_app_loads_exist_and_are_precached(self):
        m = re.search(r"export const MODULE_LIST = \[(.*?)\];", read("app.js"))
        for f in re.findall(r'"\./([^"]+)"', m.group(1)):
            self.assertTrue(os.path.isfile(os.path.join(WEB, f)), f)
            self.assertIn(f, self.shell)

    def test_network_only_paths_cover_every_private_route(self):
        for p in ("/api/", "/pair", "/ws"):
            self.assertIn(re.escape(p.strip("/")).replace("\\", ""), self.sw.replace("\\", ""))

    def test_index_is_a_proper_mobile_page(self):
        for needle in ("viewport-fit=cover", 'name="theme-color"', 'rel="manifest"', "apple-touch-icon", "apple-mobile-web-app-capable",
                       "Content-Security-Policy", "script-src 'self'", "connect-src 'self'", "object-src 'none'", 'name="referrer"'):
            self.assertIn(needle, self.index, needle)
        self.assertNotIn("unsafe-eval", self.index)
        self.assertNotRegex(self.index, r"script-src[^;]*unsafe-inline")

    def test_index_csp_is_no_looser_than_the_gateway_header(self):
        from phone import transport
        meta = re.search(r'content="(default-src[^"]+)"', self.index).group(1)
        want = {d.split()[0]: set(d.split()[1:]) for d in transport.CSP.split(";") if d.strip()}
        got = {d.split()[0]: set(d.split()[1:]) for d in meta.split(";") if d.strip()}
        for k, v in got.items():
            if k in want:
                self.assertLessEqual(v, want[k], k)


class Tokens(unittest.TestCase):
    # nimbus-design-language.md section 1: the 8 palette tokens plus the surfaces the shell uses
    EXPECT = {
        "--cyan": "#83e4fa", "--violet": "#bdaaff", "--ink": "#f5f5ff", "--dim": "#b0b4ce", "--danger": "#ff899c", "--amber": "#ffca89",
        "--glass-hi": "#1b1d30", "--inset": "#101220", "--bar-top": "#272940", "--bar-bottom": "#161725",
        "--panel-top": "#22243a", "--panel-bottom": "#171927", "--toggle-off": "#46495d", "--on-accent": "#121929",
        "--border-rest": "#43455d", "--border-focus": "#77789f", "--card-solid": "#141623", "--bg-bottom": "#0b1020",
    }

    def setUp(self):
        self.css = read("tokens.css")

    def value(self, name):
        m = re.search(re.escape(name) + r":\s*([^;]+);", self.css)
        self.assertIsNotNone(m, name)
        return m.group(1).strip().split("/*")[0].strip()

    def test_palette_matches_the_design_language(self):
        for k, v in self.EXPECT.items():
            self.assertEqual(self.value(k).lower(), v, k)

    def test_qml_alpha_colours_were_converted_to_css_order(self):
        # QML #AARRGGBB -> CSS #RRGGBBAA
        self.assertEqual(self.value("--hairline"), "#ffffff24")
        self.assertEqual(self.value("--glass"), "#1b1d30f5")
        self.assertEqual(self.value("--hover"), "#ffffff19")
        self.assertEqual(self.value("--track"), "#ffffff20")

    def test_type_scale_and_radii(self):
        for k, v in {"--fs-fine": "12px", "--fs-cap": "13px", "--fs-label": "14px", "--fs-body": "15px", "--fs-title": "19px",
                     "--r-bar": "25px", "--r-panel": "24px", "--r-card": "22px", "--r-tray": "20px", "--r-pill": "18px",
                     "--r-btn": "10px", "--r-input": "11px", "--touch": "44px"}.items():
            self.assertEqual(self.value(k), v, k)

    def test_motion_values_stay_in_the_documented_range(self):
        for k in ("--t-fade", "--t-pop", "--t-sheet"):
            ms = int(self.value(k).rstrip("ms"))
            self.assertTrue(150 <= ms <= 320, k)

    def test_safe_area_insets_are_exposed(self):
        for side in ("top", "right", "bottom", "left"):
            self.assertIn(f"env(safe-area-inset-{side}", self.css)

    def test_base_css_has_no_literal_colours_only_tokens(self):
        base = read("base.css")
        self.assertEqual(re.findall(r"#[0-9a-fA-F]{3,8}\b", base), [])
        # the only rgba() uses are the one card shadow and the sheet scrim
        self.assertLessEqual(len(re.findall(r"rgba\(", base)), 3)

    def test_touch_targets_and_input_zoom_rules(self):
        base = read("base.css")
        self.assertIn("min-height: var(--touch)", base)
        self.assertRegex(base, r"\.input \{[^}]*font-size: 16px")  # iOS zooms the page for smaller inputs
        self.assertIn("prefers-reduced-motion: reduce", base)
        self.assertIn("var(--safe-bottom)", base)

    def test_no_new_accent_hues_in_base(self):
        base = read("base.css")
        for name in set(re.findall(r"var\((--[\w-]+)\)", base)):
            self.assertTrue(name + ":" in self.css or name + ":" in base, name + " is used in base.css but not defined")


class Safety(unittest.TestCase):
    def test_no_html_injection_or_dynamic_code(self):
        for f in ("app.js", "router.js", "ws.js", "crypto.js", "sw.js"):
            src = read(f)
            for bad in ("innerHTML", "outerHTML", "insertAdjacentHTML", "document.write", "eval(", "new Function", "setTimeout(\""):
                self.assertNotIn(bad, src, f"{f}: {bad}")

    def test_no_remote_urls_or_third_party_hosts(self):
        for f in MINE:
            src = read(f)
            for url in re.findall(r"https?://[^\s\"'`)]+", src):
                self.assertIn(url, ("http://www.w3.org/2000/svg",), f"{f}: {url}")
            self.assertNotRegex(src, r"//(?:fonts|cdn|unpkg|cdnjs)\.", f)

    def test_private_key_is_never_extractable(self):
        src = read("crypto.js")
        self.assertRegex(src, r'generateKey\(\{ name: "ECDSA", namedCurve: "P-256" \}, false,')
        self.assertNotIn("exportKey(\"pkcs8\"", src)
        self.assertNotIn("exportKey(\"jwk\"", src)

    def test_secrets_stay_out_of_web_storage(self):
        for f in ("app.js", "crypto.js", "ws.js"):
            src = read(f)
            self.assertNotRegex(src, r"localStorage\.setItem\([^)]*(key|secret|token|ticket)", f)

    def test_requests_carry_no_cookies_or_referrer(self):
        src = read("crypto.js")
        self.assertGreaterEqual(src.count('credentials: "omit"'), 2)
        self.assertGreaterEqual(src.count('referrerPolicy: "no-referrer"'), 2)

    def test_pair_secret_only_ever_in_the_fragment(self):
        src = read("app.js")
        self.assertIn("location.hash.slice(1)", src)
        self.assertNotRegex(read("crypto.js"), r"searchParams\.get\(\"s\"\)")

    def test_copy_has_no_exclamation_marks_or_emoji(self):
        src = read("app.js")
        for lit in re.findall(r'"((?:[^"\\\n]|\\.)*)"', src):
            if re.search(r"[A-Za-z]{3,}", lit) and " " in lit:
                self.assertNotRegex(lit, r"[A-Za-z]!(\s|$)", lit)
                self.assertNotRegex(lit, "[\U0001F300-\U0001FAFF]", lit)

    def test_one_service_worker_scope_and_version(self):
        sw = read("sw.js")
        self.assertRegex(sw, r'const VERSION = "nimbus-pwa-v\d+"')


@unittest.skipUnless(NODE, "node is not installed")
class NodeSuites(unittest.TestCase):
    """The node test files. Each runs in its own process with loopback only."""

    def run_node(self, name, timeout=170):
        r = subprocess.run([NODE, "--test", "--test-timeout=120000", os.path.join(HERE, name)], capture_output=True, text=True,
                           timeout=timeout, cwd=ROOT, env={**os.environ, "QT_QPA_PLATFORM": "offscreen"})
        self.assertEqual(r.returncode, 0, (r.stdout[-2500:] + r.stderr[-800:]))
        return r.stdout

    def test_crypto_and_pairing(self):
        self.run_node("pwa_crypto.test.mjs")

    def test_socket(self):
        self.run_node("pwa_ws.test.mjs")

    def test_router_and_app_logic(self):
        self.run_node("pwa_router_app.test.mjs")

    def test_service_worker(self):
        self.run_node("pwa_sw.test.mjs")

    def test_real_chrome_run(self):
        out = self.run_node("pwa_browser.test.mjs")
        if "# skipped 1" in out:
            self.skipTest("no Chrome installed")


if __name__ == "__main__":
    unittest.main()
