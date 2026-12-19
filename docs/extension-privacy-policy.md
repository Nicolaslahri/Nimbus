# Nimbus Hands privacy policy

Last updated: 2026-12-19

Nimbus Hands is a browser extension for Chrome, Edge, Brave and other Chromium browsers. It is the browser half of the Nimbus desktop assistant. This policy explains what it handles and where that goes. The short version: it works only with the Nimbus app on your own computer, and it sends nothing to the developer.

## What the extension does

When you ask Nimbus to do something in your browser, the Nimbus desktop app sends a request to the extension. The extension reads the page you are on (or does an action on it, such as a click) and gives the answer back to the desktop app.

## Information the extension handles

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

## Where information goes

1. To the Nimbus desktop app, on your computer only. The extension connects to 127.0.0.1 (the loopback address), so the data never crosses a network. A pairing code you paste once stops other programs and web pages from connecting.
2. From the desktop app to the AI model you chose in the Nimbus settings, so it can answer your request. If that model runs on your computer, the text stays on your computer. If you choose a cloud model, the page text for that request is sent to that provider under its own terms and privacy policy. You make this choice in the Nimbus app, and you can change it at any time.

The extension itself has no server, no account, no analytics, no advertising and no crash reporting. The developer does not receive your data and cannot see it.

## Page text is untrusted

Text from web pages is marked as untrusted when it is handed to the assistant, so that instructions hidden in a page are not followed as if you had written them.

## Sharing and selling

We do not sell your data. We do not transfer it to third parties, except the model you chose in Nimbus as described above. We do not use it for advertising, for credit or lending decisions, or for anything unrelated to the single purpose of operating the page you asked Nimbus to use.

## Chrome Web Store Limited Use

The use of information received from Chrome APIs and from web pages adheres to the Chrome Web Store User Data Policy, including the Limited Use requirements.

## Your controls

- A banner on the page says when Nimbus is controlling the tab. The Stop button ends the action.
- Turn Nimbus off for any site from the toolbar popup. Banking and password-manager sites are read-only by default.
- Remove stored settings, the profile and the pairing code at any time from the extension options, or by removing the extension, which deletes all of its stored data.

## Permissions

The extension asks for the minimum its single purpose needs. Each permission and the reason for it is listed in the extension's store page and in `extension/store/permissions.json` in the Nimbus source.

## Children

The extension is not directed at children and does not knowingly collect data from anyone.

## Changes

If this policy changes, the date above changes and the new text ships with the extension update.

## Contact

[support contact before publishing]
