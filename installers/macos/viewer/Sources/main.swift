// Ninaivu Viewer: the family app in a Mac window, quicker than a browser tab.
//
// The window shows the very same family app the server serves (so every
// screen stays the one the browser shows), through a small helper on this
// Mac (Proxy.swift). The helper answers the gallery's thumbnails from a
// store on this Mac's disk (ThumbStore.swift), which it fills quietly in
// the background, so a scroll anywhere in the timeline shows real pictures
// at once instead of waiting a network round trip for each one.

import AppKit

let app = NSApplication.shared
let delegate = AppDelegate()
app.delegate = delegate
app.setActivationPolicy(.regular)
app.run()
