import CryptoKit
import Foundation
import Network

/// Every gallery thumbnail the signed-in person may see, kept on this Mac.
///
/// Filled in the background from the server's bulk reads (/api/thumbs/index
/// and /api/thumbs/pack, ninaivu/api/api_thumb_store.py), a couple of
/// hundred pictures per request, newest first: small pictures for the whole
/// library first, then the sharper ones. Kept per server and per person, so
/// nobody is shown from the store what their own sign-in would not fetch.
/// A thumbnail whose version changed (turned, re-made) is simply a new file;
/// the old one is cleared out at the next fill.
///
/// Laid out as <Caches>/org.ninaivu.viewer/<server>/p<person>/<size>/<bucket>/<id>-<version>.
final class ThumbStore {
    struct Key {
        let person: Int
        let id: Int
        let size: Int
        let version: String
        var etag: String { "\"st-\(id)-\(size)-\(version)\"" }
    }

    let root: URL
    private let upstream: URL
    private let lock = NSLock()
    private var sizes: [Int] = [256, 640]
    private var format = "webp"
    private var person: Int?
    private var cookies: [Int: String] = [:]
    private var running: Task<Void, Never>?
    private static let budget = PhotoBudget(root: cachesFolder())
    private static var limit: Int64 { limitForTests ?? Int64(Settings.storeLimitGB) << 30 }
    /// The native checks (Tests/store.swift) set a budget of a few kilobytes.
    static var limitForTests: Int64?
    private let pending = DispatchQueue(label: "org.ninaivu.viewer.browse", qos: .utility)
    private var stopped = false
    private let path = NWPathMonitor()
    private var expensive = false

    /// What the store is doing, for the menu (called on the main thread).
    static var onStatus: ((String) -> Void)?

    /// None for a server on this Mac: it already answers at disk speed.
    static func make(for upstream: URL) -> ThumbStore? {
        let host = (upstream.host ?? "").lowercased()
        if ["127.0.0.1", "localhost", "::1", "[::1]"].contains(host) || host == ProcessInfo.processInfo.hostName.lowercased() {
            say("Photo store: not needed, Ninaivu runs on this Mac")
            return nil
        }
        return ThumbStore(upstream: upstream)
    }

    static func cachesFolder() -> URL {
        // The native checks keep their store in a folder of their own, never
        // in the person's real one.
        if let folder = ProcessInfo.processInfo.environment["NINAIVU_VIEWER_CACHES"], !folder.isEmpty {
            return URL(fileURLWithPath: folder, isDirectory: true)
        }
        return FileManager.default.urls(for: .cachesDirectory, in: .userDomainMask)[0]
            .appendingPathComponent("org.ninaivu.viewer", isDirectory: true)
    }

    private init(upstream: URL) {
        self.upstream = upstream
        let digest = SHA256.hash(data: Data(upstream.absoluteString.utf8))
        let name = digest.prefix(8).map { String(format: "%02x", $0) }.joined()
        root = Self.cachesFolder().appendingPathComponent(name, isDirectory: true)
        try? FileManager.default.createDirectory(at: root, withIntermediateDirectories: true)
        if let saved = try? Data(contentsOf: root.appendingPathComponent("about.json")),
           let about = try? JSONSerialization.jsonObject(with: saved) as? [String: Any] {
            if let s = about["sizes"] as? [Int], !s.isEmpty { sizes = s.sorted() }
            if let f = about["format"] as? String { format = f }
        }
        path.pathUpdateHandler = { [weak self] update in
            guard let self else { return }
            self.lock.lock(); self.expensive = update.isExpensive || update.isConstrained; self.lock.unlock()
        }
        path.start(queue: DispatchQueue(label: "org.ninaivu.viewer.path"))
    }

    var mime: String { lock.held { format == "webp" ? "image/webp" : "image/jpeg" } }

    /// The size the server would answer for *asked* (the nearest it makes).
    func size(near asked: Int) -> Int {
        let known = lock.held { sizes }
        return known.min { abs($0 - asked) < abs($1 - asked) } ?? asked
    }

    private func folder(person: Int, size: Int, id: Int) -> URL {
        root.appendingPathComponent("p\(person)/\(size)/\(id % 1000)", isDirectory: true)
    }

    private static func safe(_ version: String) -> String {
        String(version.unicodeScalars.map { CharacterSet.alphanumerics.contains($0) || $0 == "-" || $0 == "_" ? Character($0) : "_" })
    }

    private func url(_ key: Key) -> URL {
        folder(person: key.person, size: key.size, id: key.id).appendingPathComponent("\(key.id)-\(Self.safe(key.version))")
    }

    func file(_ key: Key) -> URL? {
        let url = url(key)
        return FileManager.default.fileExists(atPath: url.path) ? url : nil
    }

    /// A thumbnail the page fetched itself, kept for next time.
    func put(_ key: Key, data: Data, mime: String) {
        guard mime.lowercased().hasPrefix(self.mime) else { return }
        pending.async { [weak self] in
            guard let self, !self.lock.held({ self.stopped }) else { return }
            do { try self.write(key, data, browsing: true) }
            catch let error as Gone { Self.say("Photo store: \(error.why)") }
            catch { Self.say("Photo store: \(error.localizedDescription)") }
        }
    }

    private func write(_ key: Key, _ data: Data, browsing: Bool = false) throws {
        do {
            guard try Self.budget.write(data, to: url(key), limit: Self.limit, browsing: browsing) else {
                throw Gone(why: "full (\(Settings.storeLimitGB) GB)")
            }
        } catch let error as Gone { throw error }
        catch { throw Gone(why: "could not store a thumbnail (\(error.localizedDescription))") }
    }

    static func enforceLimit() {
        DispatchQueue.global(qos: .utility).async {
            do { try budget.reconcile(limit: limit) }
            catch { say("Photo store: \(error.localizedDescription)") }
        }
    }

    static func emptyAll() throws { try budget.empty() }

    func stop() {
        lock.held { stopped = true; running?.cancel(); running = nil }
        path.cancel()
    }

    // MARK: - Filling

    /// Somebody is using the page with this sign-in: fill the store for them.
    func noticed(person: Int, cookie: String) {
        lock.lock()
        cookies[person] = cookie
        self.person = person
        let idle = running == nil
        lock.unlock()
        guard idle, Settings.storeEnabled else { return }
        let task = Task.detached(priority: .utility) { [weak self] in
            while !Task.isCancelled {
                guard let self else { return }
                await self.fill()
                try? await Task.sleep(nanoseconds: 30 * 60 * 1_000_000_000)
            }
        }
        lock.held { running = task }
    }

    /// Turns the background fill on or off (the menu).
    func setFilling(_ on: Bool) {
        if !on {
            lock.held { running?.cancel(); running = nil }
            Self.say("Photo store: paused")
        } else if let person = lock.held({ person }), let cookie = lock.held({ cookies[person] }) {
            noticed(person: person, cookie: cookie)
        }
    }

    private struct Gone: Error { let why: String }

    /// How one fill ended: the menu's line, and what the native checks read.
    enum Outcome: Equatable {
        case upToDate(Int)
        case stopped(String)
        case cancelled
        case waiting(String)
        case nobody
    }

    /// One fill for *person* now, awaited (the native checks; the app's own
    /// fills go through noticed()).
    func refresh(person: Int, cookie: String) async -> Outcome {
        lock.held { cookies[person] = cookie; self.person = person }
        return await fill()
    }

    @discardableResult
    private func fill() async -> Outcome {
        guard let person = lock.held({ person }), let cookie = lock.held({ cookies[person] }) else { return .nobody }
        do {
            let wanted = try await listing(cookie)
            try Task.checkCancellation()
            var used = try prune(person: person, wanted: wanted)
            let order = wanted.order
            for size in lock.held({ sizes }) {
                let missing = order.filter { id in
                    !FileManager.default.fileExists(atPath: url(Key(person: person, id: id, size: size, version: wanted.versions[id]!)).path)
                }
                var done = 0
                let total = order.count, have = total - missing.count
                for start in stride(from: 0, to: missing.count, by: 400) {
                    if Task.isCancelled { return .cancelled }
                    if lock.held({ expensive }) { throw Gone(why: "paused on a metered network") }
                    let slice = Array(missing[start..<min(start + 400, missing.count)])
                    // Four packs at a time, a hundred pictures each.
                    let added = try await withThrowingTaskGroup(of: Int64.self) { group in
                        for part in stride(from: 0, to: slice.count, by: 100) {
                            let ids = Array(slice[part..<min(part + 100, slice.count)])
                            group.addTask { try await self.pack(ids, size: size, person: person, versions: wanted.versions, cookie: cookie) }
                        }
                        return try await group.reduce(0, +)
                    }
                    used += added
                    done += slice.count
                    Self.say("Photo store: \(size) px pictures \(have + done) of \(total) · \(Self.bytes(used))")
                }
                Self.say("Photo store: \(size) px pictures \(total) of \(total) · \(Self.bytes(used))")
            }
            Self.say("Photo store: up to date, \(order.count) pictures · \(Self.bytes(used))")
            return .upToDate(order.count)
        } catch let gone as Gone {
            Self.say("Photo store: \(gone.why)")
            return .stopped(gone.why)
        } catch is CancellationError {
            return .cancelled
        } catch {
            if Task.isCancelled { return .cancelled }
            Self.say("Photo store: waiting for the server (\(error.localizedDescription))")
            return .waiting(error.localizedDescription)
        }
    }

    private struct Wanted {
        var order: [Int] = []
        var versions: [Int: String] = [:]
    }

    private func get(_ path: String, cookie: String) async throws -> Data {
        guard let url = URL(string: upstream.absoluteString.trimmingCharacters(in: CharacterSet(charactersIn: "/")) + path) else {
            throw Gone(why: "bad server address")
        }
        var request = URLRequest(url: url, timeoutInterval: 120)
        request.httpShouldHandleCookies = false
        if !cookie.isEmpty { request.setValue(cookie, forHTTPHeaderField: "Cookie") }
        // Said to be the page's own background work, so the server does not
        // count it as somebody using the family app (server/workload.py).
        request.setValue("1", forHTTPHeaderField: "X-Ninaivu-Background")
        let (data, response) = try await URLSession.shared.data(for: request)
        let status = (response as? HTTPURLResponse)?.statusCode ?? 0
        if status == 404 { throw Gone(why: "this Ninaivu is too old to fill it; update the server") }
        if status == 401 || status == 403 { throw Gone(why: "waiting for a sign-in") }
        guard status == 200 else { throw Gone(why: "the server answered \(status)") }
        return data
    }

    private func listing(_ cookie: String) async throws -> Wanted {
        var wanted = Wanted()
        var before = 0
        while true {
            let data = try await get("/api/thumbs/index?limit=5000&before=\(before)", cookie: cookie)
            guard let page = try JSONSerialization.jsonObject(with: data) as? [String: Any],
                  let items = page["items"] as? [[Any]] else { throw Gone(why: "the server's list could not be read") }
            for item in items {
                guard item.count == 2, let id = item[0] as? Int, let version = item[1] as? String else { throw Gone(why: "incomplete index") }
                wanted.order.append(id)
                wanted.versions[id] = version
            }
            if let s = page["sizes"] as? [Int], !s.isEmpty, let f = page["format"] as? String {
                lock.held { sizes = s.sorted(); format = f }
                if let about = try? JSONSerialization.data(withJSONObject: ["sizes": s.sorted(), "format": f]) {
                    try? about.write(to: root.appendingPathComponent("about.json"), options: .atomic)
                }
            }
            Self.say("Photo store: listing the library, \(wanted.order.count) so far")
            if page["next"] is NSNull { return wanted }
            guard let next = page["next"] as? Int, next > 0, before == 0 || next < before else {
                throw Gone(why: "incomplete index")
            }
            before = next
            try Task.checkCancellation()
        }
    }

    private func pack(_ ids: [Int], size: Int, person: Int, versions: [Int: String], cookie: String) async throws -> Int64 {
        let list = ids.map(String.init).joined(separator: ",")
        let data = try await get("/api/thumbs/pack?s=\(size)&ids=\(list)", cookie: cookie)
        var at = 0, added: Int64 = 0
        let bytes = [UInt8](data)
        func word(_ i: Int) -> Int { Int(bytes[i]) << 24 | Int(bytes[i + 1]) << 16 | Int(bytes[i + 2]) << 8 | Int(bytes[i + 3]) }
        while at + 8 <= bytes.count {
            let id = word(at), length = word(at + 4)
            at += 8
            guard at + length <= bytes.count else { break }
            if length > 0, let version = versions[id] {
                try Task.checkCancellation()
                try write(Key(person: person, id: id, size: size, version: version), data.subdata(in: at..<at + length))
                added += Int64(length)
            }
            at += length
        }
        return added
    }

    private func prune(person: Int, wanted: Wanted) throws -> Int64 {
        // The walk may hand back the folder by its real path (/private/var
        // for /var on macOS, or wherever a linked home folder really is):
        // a path that did not match kept every out-of-date picture for ever.
        let folder = root.appendingPathComponent("p\(person)", isDirectory: true)
        // (resolvingSymlinksInPath drops a leading /private, so it is added back.)
        let real = folder.resolvingSymlinksInPath().path
        let prefixes = Set([folder.path, real, "/private" + real]).map { $0 + "/" }
        do {
            return try Self.budget.reconcile(limit: Self.limit) { file in
                guard prefixes.contains(where: { file.path.hasPrefix($0) }) else { return true }
                let parts = file.lastPathComponent.split(separator: "-", maxSplits: 1)
                guard parts.count == 2, let id = Int(parts[0]), let version = wanted.versions[id] else {
                    return false
                }
                return Self.safe(version) == parts[1]
            }
        } catch { throw Gone(why: "could not refresh the store (\(error.localizedDescription))") }
    }

    static func bytes(_ n: Int64) -> String {
        ByteCountFormatter.string(fromByteCount: n, countStyle: .file)
    }

    static func say(_ text: String) {
        DispatchQueue.main.async { onStatus?(text) }
    }
}

extension NSLock {
    /// *body* with the lock held.
    func held<T>(_ body: () throws -> T) rethrows -> T {
        lock()
        defer { unlock() }
        return try body()
    }
}
