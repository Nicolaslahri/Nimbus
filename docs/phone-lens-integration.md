# Phone lens: how dispatch.py mounts it

The phone lens lets the phone act as a one-photo camera for any camera feature ("look at this on my phone", "use my
phone camera", "phone scan this"). The code is on branch `agents/cam-phone-lens`. It depends on the phone companion on
branch `agents/f2-phone-dispatch` (`dispatch.py`, `dispatch_web/`). That branch was not touched. Merge both, then make
these edits.

## dispatch.py (three edits)

1. At the top, with the other imports:

   ```python
   try:
       from camera import phone_lens
   except Exception:  # noqa: BLE001  (the camera layer is optional)
       phone_lens = None
   ```

2. In `Handler.route()`, right after the `is_local_client` and `ip_limit` checks and before the static-file line:

   ```python
   if phone_lens and method == "POST" and path == "/camera/photo":
       return phone_lens.handle_upload(self, self.device())
   ```

   (`handle_upload` reads the raw JPEG or PNG body and the `X-Capture-Token` header, and answers with `self.send_json`.
   It refuses plain HTTP unless the service has `allow_http`, so it keeps dispatch's own HTTPS rule.)

3. In `Handler.api()`, in the `/api/state` answer, add the lens request for this phone:

   ```python
   return self.send_json(200, {"device": dev, ..., **(phone_lens.state_for_service(svc, dev["id"]) if phone_lens else {})})
   ```

   `phone_lens.state_for_service(svc, dev_id)` is `get_lens().state_for(dev_id)` after pointing the lens at
   `svc.auth.devices`. It returns `{}` when no photo was asked for, so nothing changes for the existing page.

## The phone page

- Append `camera/phone_lens_web/lens.js` to `dispatch_web/app.js` and `camera/phone_lens_web/lens.css` to
  `dispatch_web/style.css`. No new files are served, so the CSP and the `STATIC` list stay as they are.
- The page polls `/api/state` every 2 s while it is open and visible. When the PC has asked, it shows a banner "Nimbus
  asked for a photo" with a big "Take photo" button and the seconds left. The button opens
  `<input type=file accept=image/* capture=environment>`: the phone's own camera app, with its own indicator. There is
  no `getUserMedia` and no background stream. Each photo is one tap.
- `sw.js` needs no change: it already never caches `/api/`, and `/camera/photo` is a POST, which it does not handle.

## What the PC does

- Needs the user to turn on "Phone camera" in Settings, Camera (off by default), and a paired phone.
- "Look at this on my phone" emits an Island card "Waiting for a photo from your phone" with a 60 s cyan countdown bar
  and a Cancel button, and makes a random 128-bit token that is single use, lasts 60 s and is bound to the phone that was
  seen most recently. Only that phone is shown the token (in `/api/state`).
- POST `/camera/photo`: raw body, `Authorization: Bearer <phone token>`, `X-Capture-Token: <capture token>`.

| Answer | When |
| --- | --- |
| 200 | accepted |
| 400 | over 6 MB, empty, not a JPEG or PNG (checked by magic bytes), or cannot be decoded; the request stays open |
| 401 | not paired |
| 403 | wrong, expired, spent, cancelled or another phone's token; phone revoked; plain HTTP; camera off |
| 409 | the PC did not ask for a photo |
| 429 | more than 6 photos a minute from this phone |

- Unsolicited, oversize and wrong-token uploads are answered before the body is read.
- All EXIF, GPS, ICC and XMP data is dropped by building a new image from the pixels only (orientation is applied first).
  Photos are scaled to 2048 px on the long side and held only in memory.
- The photo becomes a one-shot source in the camera broker (`register_external_source`). The feature that handles it
  calls `broker.lease(...)` as usual; inside the phone lens block that lease is served by the photo, `frame()` gives it
  once and then returns nothing, and a second lease fails. Nothing is written to disk. The indicator shows level
  `local` with purpose `phone photo` while the photo is held, and turns amber if the feature's own cloud option is on.
- The kill switch ("camera off"), revoking the phone in dispatch, revoking the feature in Settings, and the 60 s timeout
  all end the request and drop the photo.

## Not using dispatch's http.server

`PhoneLens.precheck(dev_id, token, content_length)` and `PhoneLens.accept(dev_id, token, body)` are plain functions
that return `(status, dict)`. An aiohttp handler is: authenticate the phone, call `precheck`, read the body only if it
returned `(0, None)`, call `accept`, answer with the result.
