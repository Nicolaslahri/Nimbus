# Chrome Web Store listing draft

Draft only. Nothing has been submitted. Placeholders in [brackets] must be filled by the owner before submission.

## Item details

- Name (max 75): Nimbus Hands
- Summary (max 132): Lets the Nimbus desktop assistant read and use the page you are on. Everything stays on your computer.
- Category: Productivity (alternative: Accessibility)
- Language: English
- Single purpose: see single-purpose.md
- Homepage URL: [project site]
- Support URL / email: [support contact]
- Privacy policy URL: [public URL of docs/extension-privacy-policy.md]
- Visibility: start with Unlisted, switch to Public after review
- Pricing: Free

## Detailed description (max 16,000 characters)

Nimbus Hands is the browser half of Nimbus, a voice and text assistant that runs on your computer. It needs the Nimbus desktop app: on its own the extension does nothing.

Ask Nimbus to "open my latest invoice", "scroll down and read me the results", "fill in this form" or "pause the video", and Nimbus Hands gives it the page the way you see it: a numbered list of the buttons, links, fields and headings that are actually on screen, with their names. Nimbus then clicks, types, scrolls or switches tabs for you.

What it can do
- Read the page: visible text, links, buttons, form fields with their labels, tables as rows, and the main content of an article.
- Act on it: click, type, press keys, scroll, hover, choose from a dropdown, drag and drop, upload a file you pick.
- Work with tabs: list tabs, switch, open, close, go back and forward, and wait for a page to load.
- Understand special pages: videos, PDFs, Gmail, YouTube and similar sites.
- Fill a form from a profile you create, always after you confirm.

You stay in charge
- A banner on the page says "Nimbus is controlling this tab" with a Stop button. Stop ends the action at once.
- Turn Nimbus off for any site from the toolbar popup. Banking and password-manager sites are read-only by default.
- Nimbus never reads or fills passwords or card numbers.
- Page text is marked as untrusted before the assistant sees it, so a web page cannot give Nimbus orders.

Private by design
- The extension talks only to the Nimbus desktop app on this computer (127.0.0.1). It has no server, no account, no analytics and no tracking.
- A one-time pairing code stops other programs or web pages from connecting.
- Page text goes to the model you chose in Nimbus. If you pick a model that runs on your computer, it never leaves it.
- All code is in the package. No remote code.

Requirements
- The Nimbus desktop app (Linux and Windows) with the Hands bridge enabled.
- Chrome, Edge, Brave or another Chromium browser, version 116 or newer.

Setup
1. Install Nimbus Hands.
2. In Nimbus, open Settings and choose Browser to see your pairing code.
3. Click the Nimbus Hands toolbar icon, paste the code and press Connect.

## Graphic assets checklist

| Asset | Size | Status |
|---|---|---|
| Store icon | 128x128 PNG | done: icons/icon128.png |
| Screenshots (1 to 5) | 1280x800 or 640x400 PNG/JPEG, full bleed, square corners | to capture from a real Nimbus session; see list below |
| Small promo tile | 440x280 | to make (cloud mark, tagline "The browser half of Nimbus") |
| Marquee promo tile | 1400x560 | optional |

Screenshot ideas (use real pages, no mockups with fake UI):
1. Nimbus asked a question and the answer card beside a web page.
2. The "Nimbus is controlling this tab" banner with Stop on a real page.
3. The popup showing Connected and the per-site toggle.
4. A numbered-elements view of a page.
5. A banking site shown as read-only.

## Test instructions for the reviewer (Test instructions field)

The extension is the browser side of a desktop app, so a reviewer cannot exercise it without it. Suggested text:

"Nimbus Hands connects only to the Nimbus desktop app on the same computer (ws://127.0.0.1). Without the desktop app installed the popup shows 'Not connected' and the extension performs no actions. Download and pairing steps: [link and instructions]. A short screen recording of the full flow is at [link]."

## Review notes

- Broad host access (<all_urls>) is justified in permissions.json and gated by per-site controls.
- No remote code, no obfuscation, no minification.
- Do not mention third-party brands as endorsements. Names of sites in the description are examples of supported pages only.
