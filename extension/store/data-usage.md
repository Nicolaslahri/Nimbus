# Data usage answers (Chrome Web Store "Privacy practices" tab)

Draft answers. Re-check against the final manifest and code before submitting. Nothing here has been submitted.

## What user data does the extension handle?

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

## Certifications (all three must be ticked)

- I do not sell or transfer user data to third parties, outside of the approved use cases. TRUE: the extension transmits no user data to any server. The only destination is the Nimbus desktop app on the same computer (127.0.0.1).
- I do not use or transfer user data for purposes that are unrelated to my item's single purpose. TRUE.
- I do not use or transfer user data to determine creditworthiness or for lending purposes. TRUE.

## Limited Use disclosure

The use of information received from Chrome APIs and from web pages will adhere to the Chrome Web Store User Data Policy, including the Limited Use requirements.

- Data from pages is used only to provide the user-facing feature of the single purpose: letting the Nimbus desktop assistant read and operate the page the user asked it to.
- It is not sold, not used for advertising, not used for creditworthiness or lending, and not transferred to anyone for those uses.
- No human reads the data. The extension has no server, so the developer cannot see it.
- Page text is passed to the desktop app on this computer, which passes it to the AI model the user chose in Nimbus settings in order to answer the request. That model may run on the same computer or, if the user picked a cloud model, at that provider under that provider's terms. This is a user-directed transfer, described in the privacy policy.

## Remote code

Answer: No, I am not using remote code. All code is in the package.

## Where data goes

- To the desktop app: over a WebSocket to ws://127.0.0.1 only, authenticated with a pairing code the user pastes once. Never over the network. With the optional wallet on (an opt-in permission), also to the Nimbus wallet app on the same computer through Chrome native messaging, to fetch one value at a time to fill a page; the extension does not store it.
- To the developer: nothing. There is no analytics, telemetry, crash reporting or account.
- Stored on the device: settings, pairing code, per-site list, optional form-fill profile, all in chrome.storage.local. Not synced.
