# Ninaivu Viewer for the Mac

Ninaivu Viewer is the family app in a Mac window of its own. It shows the
very same screens as the browser, but keeps a copy of every small picture you
may see on the Mac's own disk, so the timeline and albums show real
photographs at once wherever you scroll, even when the Mac reaches Ninaivu
over Tailscale from far away.

It is worth having on a Mac that is **not** the Ninaivu server, such as a
laptop. On the server itself the browser already reads the pictures at disk
speed, so the Viewer only gives you a window of its own there and keeps no
store.

## Getting it

From a release, download `Ninaivu-Viewer-<version>-macos-arm64.zip`, open it
and drag **Ninaivu Viewer** into Applications. It needs macOS 13 or later on
Apple silicon. To build it yourself on a Mac with the Xcode command line tools:

```sh
bash installers/macos/viewer/build.sh
```

## First start

It asks for the family app's address, the one you would type in a browser,
for example `http://192.168.1.20`, `http://studio.local:8080` or
`https://studio.tail1234.ts.net`. Typed without `http://` or `https://`, it tries
plain HTTP first and HTTPS when only that answers (a server with HTTPS on).
For a server on HTTPS with Ninaivu's own certificate, the Mac must trust
Ninaivu's certificate authority first, as a browser on it must: open
`/ninaivu-ca.crt` on the server's address in Safari, add it to the login
keychain and set it to **Always Trust**.
Until then the Viewer says the server could not be reached.
Sign in as usual. **Change Server…** in the
Viewer menu (⌘,) points it somewhere else, and signs you out.

## The photo store

The size limit applies to thumbnail bytes across all profiles and servers on this Mac.
Background downloads pause at the limit. Browsing can replace older cached
thumbnails. A smaller limit removes the oldest files first. An incomplete
server listing leaves existing thumbnails in place.

Once you have signed in, the Viewer asks Ninaivu for the list of everything
your sign-in may see and fetches the thumbnails in packs of a hundred,
newest first: the small ones for the whole library first, then the sharper
ones. The Viewer menu shows how far it has got. The store:

- is kept per server and per person, so somebody else signing in on the same
  Mac is never shown from it what their own sign-in would not fetch;
- follows the library: a photograph turned, hidden or deleted since is
  cleared out at the next fill, which runs every 30 minutes while the Viewer
  is open;
- pauses on a metered connection (a phone's hotspot) and when it reaches its
  size limit, 20 GB unless you change it (**Photo Store Size Limit…**). Small
  pictures for 200,000 photographs take about 2 to 3 GB, the sharper ones about
  10 GB more;
- lives in `~/Library/Caches/org.ninaivu.viewer`. **Empty Photo Store** removes
  it; nothing on the server changes.

Ninaivu counts the fill as background work, so it does not hold back the
server's own jobs the way a person browsing does.

## How it works

The window's page is served by a small helper inside the Viewer at
`http://127.0.0.1:47610` (the next free port if that one is taken). The
helper passes every request to your Ninaivu as it came and every answer back
as it came, sign-in cookies included, with two exceptions: a gallery
thumbnail already in the store is answered from the disk, and a thumbnail
fetched from the server is kept for next time. It answers only to its own
address, so a web page elsewhere cannot reach it. Links you copy to send
(sharing, "Who is this?") name your server, not the helper.

The server side is two reads, `GET /api/thumbs/index` and
`GET /api/thumbs/pack` (`ninaivu/api/api_thumb_store.py`), which decide what
may be given out exactly as `/api/thumb/<id>` does.

## Checking it

On a Mac with the Xcode command line tools, `bash installers/macos/viewer/test.sh`
runs the photo store's native checks against stand-in servers, with no
network and nothing written to your own store: its size limit over every
server and person, two servers and two profiles kept apart, a hidden or
turned photograph gone after a refresh (and after a second), a listing cut
short that clears nothing, a fill called off and picked up again, a
signed-out profile, and a restart. Tests & Linting runs them on Apple
silicon, and the release runs them before the Viewer is packaged.
