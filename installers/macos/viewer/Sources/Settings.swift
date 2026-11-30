import Foundation

/// What the viewer remembers between starts.
enum Settings {
    private static let defaults = UserDefaults.standard

    /// The family app's address, as the person typed it (normalised).
    static var serverURL: URL? {
        get { defaults.string(forKey: "serverURL").flatMap(normalised) }
        set { defaults.set(newValue?.absoluteString, forKey: "serverURL") }
    }

    /// The helper's port on 127.0.0.1. Kept the same from start to start:
    /// the page's address is its origin, and the sign-in, the page's own
    /// offline copy and the browser cache all belong to that origin.
    static var proxyPort: UInt16 {
        get { UInt16(truncatingIfNeeded: defaults.integer(forKey: "proxyPort")) }
        set { defaults.set(Int(newValue), forKey: "proxyPort") }
    }

    /// The most the photo store may take, in gigabytes.
    static var storeLimitGB: Int {
        get { let v = defaults.integer(forKey: "storeLimitGB"); return v > 0 ? v : 20 }
        set { defaults.set(newValue, forKey: "storeLimitGB") }
    }

    /// Whether the store fills itself in the background.
    static var storeEnabled: Bool {
        get { defaults.object(forKey: "storeEnabled") as? Bool ?? true }
        set { defaults.set(newValue, forKey: "storeEnabled") }
    }

    /// "photos.local:8080", "http://100.64.1.2", "https://mac.tail1234.ts.net"
    /// all become a plain origin URL, or nil for something that is not one.
    static func normalised(_ text: String) -> URL? {
        var raw = text.trimmingCharacters(in: .whitespacesAndNewlines)
        guard !raw.isEmpty else { return nil }
        if !raw.contains("://") { raw = "http://" + raw }
        guard var parts = URLComponents(string: raw),
              let scheme = parts.scheme?.lowercased(), scheme == "http" || scheme == "https",
              let host = parts.host, !host.isEmpty else { return nil }
        parts.scheme = scheme
        parts.path = ""
        parts.query = nil
        parts.fragment = nil
        parts.user = nil
        parts.password = nil
        return parts.url
    }
}
