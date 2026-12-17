// Native checks of Ninaivu Viewer's photo store (plan NIN-011): two
// servers, two profiles, a picture hidden or changed and the store refreshed
// twice, a listing cut short, a fill called off and picked up again, a
// signed-out profile, a restart, and the size limit.
//
// Run on a Mac (the store uses Apple's Network and CryptoKit):
//
//   cd installers/macos/viewer
//   swiftc -swift-version 5 Sources/PhotoBudget.swift Sources/Settings.swift \
//       Sources/ThumbStore.swift Tests/Store/main.swift -o /tmp/viewer-store-tests
//   /tmp/viewer-store-tests
//
// No network: every request goes to the stand-in servers below
// (URLProtocol), at made-up addresses ending in ".test". The store is kept in
// a folder of its own (NINAIVU_VIEWER_CACHES), never the person's real one.

import Foundation

let scratch = FileManager.default.temporaryDirectory
    .appendingPathComponent("ninaivu-viewer-store-\(UUID().uuidString)", isDirectory: true)
setenv("NINAIVU_VIEWER_CACHES", scratch.path, 1)

/// One picture's bytes on the wire: what a thumbnail weighs here.
let THUMB = 1000

/// A stand-in Ninaivu: what each person may see, by id and version.
final class Server {
    var people: [Int: [Int: String]] = [:]
    /// Index pages this long (0: all in one page).
    var pageSize = 0
    /// The index page that fails, counting from 1 (0: none).
    var failPage = 0
    /// Seconds each pack takes.
    var packDelay: TimeInterval = 0
    var packed: [Int] = []
    var indexPages = 0
}

final class Stub: URLProtocol {
    static let lock = NSLock()
    static var servers: [String: Server] = [:]
    private var calledOff = false

    override class func canInit(with request: URLRequest) -> Bool {
        request.url?.host?.hasSuffix(".test") == true
    }

    override class func canonicalRequest(for request: URLRequest) -> URLRequest { request }

    override func startLoading() {
        let (status, body, delay) = Stub.lock.held { Stub.answer(request) }
        let send = { [weak self] in
            guard let self, !Stub.lock.held({ self.calledOff }) else { return }
            let response = HTTPURLResponse(url: self.request.url!, statusCode: status,
                                           httpVersion: "HTTP/1.1", headerFields: [:])!
            self.client?.urlProtocol(self, didReceive: response, cacheStoragePolicy: .notAllowed)
            self.client?.urlProtocol(self, didLoad: body)
            self.client?.urlProtocolDidFinishLoading(self)
        }
        if delay > 0 { DispatchQueue.global().asyncAfter(deadline: .now() + delay, execute: send) }
        else { send() }
    }

    override func stopLoading() { Stub.lock.held { calledOff = true } }

    private static func answer(_ request: URLRequest) -> (Int, Data, TimeInterval) {
        guard let url = request.url, let server = servers[url.host ?? ""] else { return (404, Data(), 0) }
        let cookie = request.value(forHTTPHeaderField: "Cookie") ?? ""
        guard cookie.hasPrefix("s=p"), let person = Int(cookie.dropFirst(3)),
              let visible = server.people[person] else { return (401, Data(), 0) }
        let query = Dictionary(uniqueKeysWithValues: (URLComponents(url: url, resolvingAgainstBaseURL: false)?
            .queryItems ?? []).map { ($0.name, $0.value ?? "") })
        switch url.path {
        case "/api/thumbs/index":
            server.indexPages += 1
            if server.failPage > 0 && server.indexPages == server.failPage { return (500, Data(), 0) }
            let before = Int(query["before"] ?? "0") ?? 0
            var ids = visible.keys.sorted(by: >)
            if before > 0 { ids = ids.filter { $0 < before } }
            let page = server.pageSize > 0 ? Array(ids.prefix(server.pageSize)) : ids
            let more = page.count < ids.count
            let body: [String: Any] = [
                "items": page.map { [$0, visible[$0]!] as [Any] },
                "next": more ? (page.last! as Any) : NSNull(),
                "sizes": [256], "format": "jpeg",
            ]
            return (200, try! JSONSerialization.data(withJSONObject: body), 0)
        case "/api/thumbs/pack":
            var out = Data()
            for id in (query["ids"] ?? "").split(separator: ",").compactMap({ Int($0) }) {
                server.packed.append(id)
                let bytes = visible[id] == nil ? Data() : Data(repeating: UInt8(id % 250), count: THUMB)
                for word in [UInt32(id), UInt32(bytes.count)] {
                    withUnsafeBytes(of: word.bigEndian) { out.append(contentsOf: $0) }
                }
                out.append(bytes)
            }
            return (200, out, server.packDelay)
        default:
            return (404, Data(), 0)
        }
    }
}

URLProtocol.registerClass(Stub.self)

func check(_ ok: Bool, _ what: String, file: StaticString = #file, line: UInt = #line) {
    if !ok { fatalError("FAILED: \(what)", file: file, line: line) }
    print("ok  \(what)")
}

func has(_ store: ThumbStore, _ person: Int, _ id: Int, _ version: String) -> Bool {
    store.file(.init(person: person, id: id, size: 256, version: version)) != nil
}

/// Every byte of thumbnails kept, over every server and person.
func storeBytes() -> Int {
    var total = 0
    let walk = FileManager.default.enumerator(at: scratch, includingPropertiesForKeys: [.fileSizeKey, .isRegularFileKey])
    while let file = walk?.nextObject() as? URL {
        guard file.lastPathComponent != "about.json",
              let values = try? file.resourceValues(forKeys: [.fileSizeKey, .isRegularFileKey]),
              values.isRegularFile == true else { continue }
        total += values.fileSize ?? 0
    }
    return total
}

let a = Server(), b = Server()
Stub.servers = ["a.test": a, "b.test": b]
a.people = [1: [1: "v1", 2: "v1", 3: "v1"], 2: [3: "v1", 4: "v1"]]
b.people = [1: [1: "w1"]]
let storeA = ThumbStore.make(for: URL(string: "http://a.test:8080")!)!
let storeB = ThumbStore.make(for: URL(string: "http://b.test:8080")!)!

// 1. Two servers and two profiles: each keeps only its own.
check(await storeA.refresh(person: 1, cookie: "s=p1") == .upToDate(3), "server A, profile 1 fills")
check(await storeA.refresh(person: 2, cookie: "s=p2") == .upToDate(2), "server A, profile 2 fills")
check(await storeB.refresh(person: 1, cookie: "s=p1") == .upToDate(1), "server B, profile 1 fills")
check(storeA.root != storeB.root, "two servers keep two stores")
check([1, 2, 3].allSatisfy { has(storeA, 1, $0, "v1") }, "profile 1 has its three pictures")
check(has(storeA, 2, 3, "v1") && has(storeA, 2, 4, "v1") && !has(storeA, 2, 1, "v1"),
      "profile 2 has its own two and not profile 1's")
check(has(storeB, 1, 1, "w1") && !has(storeB, 1, 2, "v1"), "server B has only its own picture")

// 2. A picture hidden and another turned, refreshed twice (NIN-005).
a.people[1] = [1: "v2", 3: "v1"]
for round in 1...2 {
    check(await storeA.refresh(person: 1, cookie: "s=p1") == .upToDate(2), "refresh \(round) after a change")
    check(!has(storeA, 1, 2, "v1"), "the hidden picture is gone after refresh \(round)")
    check(!has(storeA, 1, 1, "v1") && has(storeA, 1, 1, "v2"), "the turned picture is its new version after refresh \(round)")
}
check(has(storeA, 2, 3, "v1") && has(storeA, 2, 4, "v1"), "profile 2's pictures are untouched")
check(has(storeB, 1, 1, "w1"), "server B's picture is untouched")

// 3. A listing cut short never clears what is kept (NIN-005).
a.people[1] = [1: "v2", 3: "v1", 5: "v1"]
a.pageSize = 1
a.indexPages = 0
a.failPage = 2
if case .stopped = await storeA.refresh(person: 1, cookie: "s=p1") {} else { check(false, "a failed listing stops the fill") }
check(has(storeA, 1, 1, "v2") && has(storeA, 1, 3, "v1"), "a partial listing clears nothing")
a.failPage = 0
check(await storeA.refresh(person: 1, cookie: "s=p1") == .upToDate(3), "the next whole listing fills")
check(a.indexPages > 3, "the listing was read in pages")
a.pageSize = 0

// 4. A fill called off part way and picked up again (cancellation,
//    interrupted refresh).
a.people[1] = Dictionary(uniqueKeysWithValues: (100..<350).map { ($0, "v1") })
a.packDelay = 1.5
let running = Task { await storeA.refresh(person: 1, cookie: "s=p1") }
try await Task.sleep(nanoseconds: 400_000_000)
running.cancel()
let calledOff = await running.value
check(calledOff == .cancelled, "a fill called off says so (\(calledOff))")
let kept = (100..<350).filter { has(storeA, 1, $0, "v1") }.count
check(kept < 250, "a fill called off stopped early (\(kept) kept)")
a.packDelay = 0
a.packed = []
check(await storeA.refresh(person: 1, cookie: "s=p1") == .upToDate(250), "the next fill finishes")
check((100..<350).allSatisfy { has(storeA, 1, $0, "v1") }, "every picture is there after the interruption")
check(a.packed.count == 250 - kept, "only the missing ones were fetched again (\(a.packed.count))")
let sizes = (100..<350).compactMap { id -> Int? in
    guard let file = storeA.file(.init(person: 1, id: id, size: 256, version: "v1")) else { return nil }
    return (try? FileManager.default.attributesOfItem(atPath: file.path)[.size] as? Int) ?? nil
}
check(sizes.allSatisfy { $0 == THUMB }, "no half-written picture under its own name")

// 5. Signed out: the store waits for a sign-in and clears nothing.
check(await storeA.refresh(person: 1, cookie: "s=signed-out") == .stopped("waiting for a sign-in"),
      "a signed-out profile waits for a sign-in")
check(has(storeA, 1, 100, "v1") && has(storeA, 2, 4, "v1"), "signing out clears nobody's pictures")

// 6. A restart: the same server's store, as it was left, before any network.
storeA.stop()
let again = ThumbStore.make(for: URL(string: "http://a.test:8080")!)!
check(again.root == storeA.root, "the same server finds the same store after a restart")
check(again.size(near: 640) == 256 && again.mime == "image/jpeg", "the server's sizes and format are remembered")
check(has(again, 1, 349, "v1") && has(again, 2, 3, "v1"), "the pictures are there after a restart")

// 7. The size limit: one budget over every server and person, and a
//    background fill stops when it is reached (NIN-006).
ThumbStore.limitForTests = Int64(5 * THUMB + THUMB / 2)
let c = Server()
c.people = [1: Dictionary(uniqueKeysWithValues: (1...10).map { ($0, "c1") })]
Stub.servers["c.test"] = c
let storeC = ThumbStore.make(for: URL(string: "http://c.test")!)!
let full = await storeC.refresh(person: 1, cookie: "s=p1")
check(full == .stopped("full (\(Settings.storeLimitGB) GB)"), "a full store stops the background fill (\(full))")
check(storeBytes() <= 5 * THUMB + THUMB / 2, "the store stays within its limit (\(storeBytes()) bytes)")

storeB.stop(); again.stop(); storeC.stop()
try? FileManager.default.removeItem(at: scratch)
print("Viewer photo store checks passed")
