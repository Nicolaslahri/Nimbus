# Nimbus Hands: Chrome Web Store pack

Draft only. Nothing here has been submitted to any store. Fill the [bracketed] placeholders (support contact, project site, public policy URL, download link for the reviewer) before submitting. Build the upload zip with `extension/scripts/package.sh` (it runs the manifest lint first and strips the dev `key`). The pieces below are copied from `extension/store/` and `docs/extension-privacy-policy.md`; the permission table comes from `extension/store/permissions.json`, which `scripts/lint-manifest.mjs` checks against the manifest, so edit those files and regenerate rather than editing this one.

## 1. Item details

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

## 2. Listing text (detailed description)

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

## 3. Single purpose

Nimbus Hands lets the Nimbus desktop assistant, running on the same computer, read the web page the user is on and act on it (click, type, scroll, switch tabs, go to an address) at the user's request.

Every feature serves that one purpose: a local link to the Nimbus desktop app, a page reader that gives the app a list of the elements on the page, the actions the app can take on those elements, and the controls that keep the user in charge (per-site on/off, a visible indicator while Nimbus is acting, and a Stop button). The extension does nothing on its own: it does not browse, collect, track or send data anywhere unless the desktop app asks it to, and it only ever talks to 127.0.0.1 on this computer.

## 4. Permission justifications

Paste each into the matching field on the Privacy practices tab. Install-time permissions are listed first; optional ones are requested only when the user asks for the feature.

| Permission | Kind | Justification |
|---|---|---|
| `scripting` | required | Nimbus Hands reads and operates the page the user asked the desktop assistant to work on. It injects its own bundled page reader and action scripts (files shipped in the package, never remote code) into the tab the user is controlling. Without scripting the extension cannot list clickable elements, click, type or scroll. |
| `alarms` | required | Chrome stops an idle Manifest V3 service worker after about 30 seconds. A periodic alarm wakes the worker so the extension can reconnect to the desktop app on 127.0.0.1 and not lose the link. It does nothing else. |
| `storage` | required | Stores the user's own settings on this device only: the pairing code for the desktop app, the local port, the per-site allow and block list, and the optional form-fill profile the user typed in. Nothing in storage is synced or sent to a server. |
| `downloads` | optional | Optional, requested only when the user asks the assistant to save a file. Lets the extension start a download the user asked for and report when it finished. It does not read the user's download history. |
| `activeTab` | required | Lets the user grant access to just the current tab from the toolbar button when broader site access has been turned off. |
| `debugger` | optional | Optional, never requested at install. Requested only when the user asks the assistant to use trusted input, for pages that ignore ordinary scripted clicks and key presses (some editors and custom widgets). It is attached to the one tab being controlled for the length of a single action, then detached. It is not used for reading pages, network traffic or cookies, and it is refused on banking and password-manager sites, which are read-only. |
| host `<all_urls>` | required in the lint table, shipped as optional | The user can ask the assistant to work on any website, and the sites are not known in advance, so the extension needs to run its page reader on whichever page the user is on. Access is gated: nothing runs unless the desktop app sends a request, the user can turn Nimbus off per site in the popup, banking and password-manager sites are read-only by default, and a visible 'Nimbus is controlling this tab' banner with a Stop button is shown while the assistant acts. Page text is sent only to the desktop app on 127.0.0.1. |

Remote code: No. All JavaScript is bundled in the package. The extension does not use eval, new Function, remotely hosted scripts or WebAssembly.

externally_connectable: Not used. No web page can message this extension.

Note on host access: the manifest ships `<all_urls>` only as an optional host permission, so a fresh install has no site access until the user grants it. If review pushes back on `debugger`, remove it from `optional_permissions`, drop its row here and in `store/permissions.json`; the `trusted` input flag then simply stays unavailable.

## 5. Data usage answers (Privacy practices tab)

### What user data does the extension handle?

Tick these data types:

| Data type | Handled? | Why |
|---|---|---|
| Personally identifiable information | Yes, only on request | A page the user asks the assistant to read may show names or addresses; the optional form-fill profile holds details the user typed in. |
| Health information | No (not collected as a category) | Pages are read only on request, and nothing is stored. A page the user opens may contain it, and it is then handled like any other page text. |
| Financial and payment information | No | Banking and card sites are read-only by default, and the extension never fills card numbers, CVV or passwords. |
| Authentication information | No | The extension never reads or fills passwords or tokens. Password fields are not listed in page state. |
| Personal communications | Yes, only on request | When the user asks for help with an email or chat page, its visible text is sent to the desktop app. |
| Location | No | |
| Web history | Yes, only on request | The open tabs list (title and address) is returned when the assistant asks for it. History itself (the history API) is not used. |
| User activity | No | No keystroke, mouse or scroll logging. The extension acts, it does not watch. |
| Website content | Yes, only on request | Visible text, element names and roles of the page being controlled. |

### Certifications (all three must be ticked)

- I do not sell or transfer user data to third parties, outside of the approved use cases. TRUE: the extension transmits no user data to any server. The only destination is the Nimbus desktop app on the same computer (127.0.0.1).
- I do not use or transfer user data for purposes that are unrelated to my item's single purpose. TRUE.
- I do not use or transfer user data to determine creditworthiness or for lending purposes. TRUE.

### Limited Use disclosure

The use of information received from Chrome APIs and from web pages will adhere to the Chrome Web Store User Data Policy, including the Limited Use requirements.

- Data from pages is used only to provide the user-facing feature of the single purpose: letting the Nimbus desktop assistant read and operate the page the user asked it to.
- It is not sold, not used for advertising, not used for creditworthiness or lending, and not transferred to anyone for those uses.
- No human reads the data. The extension has no server, so the developer cannot see it.
- Page text is passed to the desktop app on this computer, which passes it to the AI model the user chose in Nimbus settings in order to answer the request. That model may run on the same computer or, if the user picked a cloud model, at that provider under that provider's terms. This is a user-directed transfer, described in the privacy policy.

### Remote code

Answer: No, I am not using remote code. All code is in the package.

### Where data goes

- To the desktop app: over a WebSocket to ws://127.0.0.1 only, authenticated with a pairing code the user pastes once. Never over the network.
- To the developer: nothing. There is no analytics, telemetry, crash reporting or account.
- Stored on the device: settings, pairing code, per-site list, optional form-fill profile, all in chrome.storage.local. Not synced.

## 6. Graphic assets and reviewer instructions

### Graphic assets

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

### Test instructions for the reviewer (Test instructions field)

The extension is the browser side of a desktop app, so a reviewer cannot exercise it without it. Suggested text:

"Nimbus Hands connects only to the Nimbus desktop app on the same computer (ws://127.0.0.1). Without the desktop app installed the popup shows 'Not connected' and the extension performs no actions. Download and pairing steps: [link and instructions]. A short screen recording of the full flow is at [link]."

### Review notes

- Broad host access (<all_urls>) is justified in permissions.json and gated by per-site controls.
- No remote code, no obfuscation, no minification.
- Do not mention third-party brands as endorsements. Names of sites in the description are examples of supported pages only.

## 7. Privacy policy draft

Host the text below at a public URL and put that URL in the listing. Source file: `docs/extension-privacy-policy.md`. The `debugger` permission, when the user grants it, is used only for trusted clicks and key presses on the one tab being controlled; it never reads cookies, network traffic or passwords.

### Nimbus Hands privacy policy

Last updated: 2026-12-19

Nimbus Hands is a browser extension for Chrome, Edge, Brave and other Chromium browsers. It is the browser half of the Nimbus desktop assistant. This policy explains what it handles and where that goes. The short version: it works only with the Nimbus app on your own computer, and it sends nothing to the developer.

#### What the extension does

When you ask Nimbus to do something in your browser, the Nimbus desktop app sends a request to the extension. The extension reads the page you are on (or does an action on it, such as a click) and gives the answer back to the desktop app.

#### Information the extension handles

Only when the desktop app asks for it, the extension reads:
- The visible text of the page, and the names, roles and states of its buttons, links, fields and headings.
- The title and address of your open tabs.
- A screenshot of a page or element, when requested.
- Text you ask it to type, and files you choose to upload.

The extension also stores these on your device, in the browser's local extension storage (not synced):
- Your settings, including the local port and the pairing code.
- Your per-site on/off and blocked-site list.
- A form-fill profile, only if you create one.

The extension never reads or fills passwords, card numbers or security codes. It does not record what you type, click or browse. It does not use your browsing history.

#### Where information goes

1. To the Nimbus desktop app, on your computer only. The extension connects to 127.0.0.1 (the loopback address), so the data never crosses a network. A pairing code you paste once stops other programs and web pages from connecting.
2. From the desktop app to the AI model you chose in the Nimbus settings, so it can answer your request. If that model runs on your computer, the text stays on your computer. If you choose a cloud model, the page text for that request is sent to that provider under its own terms and privacy policy. You make this choice in the Nimbus app, and you can change it at any time.

The extension itself has no server, no account, no analytics, no advertising and no crash reporting. The developer does not receive your data and cannot see it.

#### Page text is untrusted

Text from web pages is marked as untrusted when it is handed to the assistant, so that instructions hidden in a page are not followed as if you had written them.

#### Sharing and selling

We do not sell your data. We do not transfer it to third parties, except the model you chose in Nimbus as described above. We do not use it for advertising, for credit or lending decisions, or for anything unrelated to the single purpose of operating the page you asked Nimbus to use.

#### Chrome Web Store Limited Use

The use of information received from Chrome APIs and from web pages adheres to the Chrome Web Store User Data Policy, including the Limited Use requirements.

#### Your controls

- A banner on the page says when Nimbus is controlling the tab. The Stop button ends the action.
- Turn Nimbus off for any site from the toolbar popup. Banking and password-manager sites are read-only by default.
- Remove stored settings, the profile and the pairing code at any time from the extension options, or by removing the extension, which deletes all of its stored data.

#### Permissions

The extension asks for the minimum its single purpose needs. Each permission and the reason for it is listed in the extension's store page and in `extension/store/permissions.json` in the Nimbus source.

#### Children

The extension is not directed at children and does not knowingly collect data from anyone.

#### Changes

If this policy changes, the date above changes and the new text ships with the extension update.

#### Contact

[support contact before publishing]

