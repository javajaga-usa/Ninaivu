import Foundation
import Network

/// The helper on 127.0.0.1 that the window's page talks to.
///
/// Everything is passed on to the Ninaivu server as it came, with two
/// differences: a gallery thumbnail the photo store already holds is answered
/// from this Mac's disk, and a thumbnail fetched from the server is kept
/// there for next time. The page, its sign-in and its offline copy all
/// belong to the helper's address, which stays the same from start to start.
///
/// Every piece of state here is touched on `queue` only: the listener, each
/// page connection and the URLSession delegate all run on it.
final class Proxy: NSObject, URLSessionDataDelegate {
    private(set) var upstream: URL
    private(set) var store: ThumbStore?
    private(set) var port: UInt16 = 0

    private let queue = DispatchQueue(label: "org.ninaivu.viewer.proxy")
    private var listener: NWListener?
    private var exchanges: [Int: Exchange] = [:]
    private lazy var session: URLSession = {
        let config = URLSessionConfiguration.ephemeral
        config.httpCookieStorage = nil
        config.httpShouldSetCookies = false
        config.httpCookieAcceptPolicy = .never
        config.urlCache = nil
        config.requestCachePolicy = .reloadIgnoringLocalCacheData
        config.httpMaximumConnectionsPerHost = 12
        // Long enough for the server's event stream between its messages.
        config.timeoutIntervalForRequest = 3600
        config.timeoutIntervalForResource = 7 * 24 * 3600
        let delegates = OperationQueue()
        delegates.maxConcurrentOperationCount = 1
        delegates.underlyingQueue = queue
        return URLSession(configuration: config, delegate: self, delegateQueue: delegates)
    }()

    /// Who each Cookie header the page sends belongs to (the server's user
    /// id), so the store answers only with what that person's own fill
    /// fetched. Unknown until /api/me has been asked once with it.
    private var people: [String: Int] = [:]
    private var askingAbout: Set<String> = []

    /// Bodies over this go through a file instead of memory (an upload).
    private let bodyInMemory = 32 << 20
    /// A page reading more slowly than the server sends (a video) pauses the
    /// download above the first figure and picks it up below the second.
    private let pauseAbove = 8 << 20, resumeBelow = 2 << 20

    init(upstream: URL) {
        self.upstream = upstream
        super.init()
        self.store = ThumbStore.make(for: upstream)
    }

    var localOrigin: String { "http://127.0.0.1:\(port)" }
    private var upstreamOrigin: String { upstream.absoluteString.trimmingCharacters(in: CharacterSet(charactersIn: "/")) }

    // MARK: - Starting

    /// Listens on *preferred* if it is free, else on the next free port up.
    func start(preferred: UInt16, then done: @escaping (Bool) -> Void) {
        queue.async { self.attempt(preferred, triesLeft: 40, done) }
    }

    private func attempt(_ candidate: UInt16, triesLeft: Int, _ done: @escaping (Bool) -> Void) {
        guard triesLeft > 0, let wanted = NWEndpoint.Port(rawValue: candidate) else {
            DispatchQueue.main.async { done(false) }
            return
        }
        let params = NWParameters.tcp
        params.requiredLocalEndpoint = .hostPort(host: .ipv4(.loopback), port: wanted)
        params.allowLocalEndpointReuse = true
        guard let listener = try? NWListener(using: params) else {
            attempt(candidate &+ 1, triesLeft: triesLeft - 1, done)
            return
        }
        listener.newConnectionHandler = { [weak self] connection in self?.accept(connection) }
        listener.stateUpdateHandler = { [weak self] state in
            guard let self else { return }
            switch state {
            case .ready:
                self.listener = listener
                self.port = candidate
                DispatchQueue.main.async { done(true) }
            case .failed:
                listener.cancel()
                if self.listener !== listener {
                    self.attempt(candidate &+ 1, triesLeft: triesLeft - 1, done)
                }
            default:
                break
            }
        }
        listener.start(queue: queue)
    }

    /// Points the helper at another server (Change server…).
    func retarget(_ url: URL) {
        queue.sync {
            for exchange in exchanges.values { exchange.task?.cancel() }
            exchanges.removeAll()
            people.removeAll()
            store?.stop()
            upstream = url
            store = ThumbStore.make(for: url)
        }
    }

    // MARK: - Page connections

    private final class Client {
        let connection: NWConnection
        var head = Data()
        var request: IncomingRequest?
        var body = Data()
        var bodyFile: FileHandle?
        var bodyURL: URL?
        var bodyRead = 0
        var queued = 0
        var task: URLSessionDataTask?
        var handled = false
        var done = false
        init(_ connection: NWConnection) { self.connection = connection }
    }

    private final class Exchange {
        let client: Client
        var task: URLSessionDataTask?
        var answered = false
        /// Where a thumbnail goes in the store once all of it has come.
        var keep: ThumbStore.Key?
        var kept = Data()
        init(client: Client) { self.client = client }
    }

    private func accept(_ connection: NWConnection) {
        let client = Client(connection)
        connection.stateUpdateHandler = { [weak self] state in
            switch state {
            case .failed, .cancelled: self?.gone(client)
            default: break
            }
        }
        connection.start(queue: queue)
        read(client)
    }

    private func read(_ client: Client) {
        client.connection.receive(minimumIncompleteLength: 1, maximumLength: 256 << 10) { [weak self] data, _, complete, error in
            guard let self else { return }
            if let data, !data.isEmpty { self.took(data, from: client) }
            if complete || error != nil {
                self.gone(client)
            } else if !client.done {
                self.read(client)
            }
        }
    }

    private func took(_ data: Data, from client: Client) {
        if client.handled { return }          // anything after the request is not ours to read
        if client.request == nil {
            client.head.append(data)
            guard let end = client.head.range(of: Data("\r\n\r\n".utf8)) else {
                if client.head.count > 64 << 10 { answer(client, status: 431, text: "Request head too large") }
                return
            }
            let rest = client.head.subdata(in: end.upperBound..<client.head.count)
            do {
                let request = try IncomingRequest.parse(client.head.subdata(in: 0..<end.lowerBound))
                client.request = request
                if request.chunked {
                    answer(client, status: 411, text: "Send a length")
                    return
                }
                if request.contentLength > bodyInMemory {
                    let url = FileManager.default.temporaryDirectory
                        .appendingPathComponent("ninaivu-viewer-\(UUID().uuidString)")
                    FileManager.default.createFile(atPath: url.path, contents: nil)
                    client.bodyURL = url
                    client.bodyFile = try FileHandle(forWritingTo: url)
                }
                client.head = Data()
                if !rest.isEmpty { took(rest, from: client) } else { bodyArrived(client) }
            } catch {
                answer(client, status: 400, text: "Bad request")
            }
            return
        }
        guard let request = client.request else { return }
        let wanted = request.contentLength - client.bodyRead
        let piece = data.count > wanted ? data.prefix(wanted) : data
        client.bodyRead += piece.count
        if let file = client.bodyFile { file.write(piece) } else { client.body.append(piece) }
        bodyArrived(client)
    }

    private func bodyArrived(_ client: Client) {
        guard let request = client.request, !client.handled, !client.done,
              client.bodyRead >= request.contentLength else { return }
        client.handled = true
        try? client.bodyFile?.close()
        client.bodyFile = nil
        handle(request, for: client)
    }

    private func gone(_ client: Client) {
        guard !client.done else { return }
        client.done = true
        client.task?.cancel()
        if let url = client.bodyURL { try? FileManager.default.removeItem(at: url) }
        client.connection.cancel()
    }

    // MARK: - Answering

    private func handle(_ request: IncomingRequest, for client: Client) {
        // Only the page's own address: a web page elsewhere that pointed a
        // name of its own at 127.0.0.1 (DNS rebinding) is turned away.
        let host = (request.header("Host") ?? "").lowercased()
        guard host == "127.0.0.1:\(port)" || host == "localhost:\(port)" else {
            answer(client, status: 421, text: "Not this helper's name")
            return
        }
        guard request.target.hasPrefix("/") else {
            answer(client, status: 400, text: "Bad request")
            return
        }
        var keep: ThumbStore.Key?
        if request.method == "GET", let store, let key = thumbKey(request) {
            let cookie = request.header("Cookie") ?? ""
            if let person = people[cookie] {
                let located = ThumbStore.Key(person: person, id: key.id, size: store.size(near: key.size), version: key.version)
                if let file = store.file(located), serveStored(file, etag: located.etag, request: request, client: client) {
                    return
                }
                keep = located
            } else {
                whoIs(cookie)
            }
        }
        forward(request, client: client, keep: keep)
    }

    /// /api/thumb/<id>?s=<size>&v=<version>, the gallery's own address for a
    /// thumbnail. One without a version is not kept: nothing says when it changes.
    private func thumbKey(_ request: IncomingRequest) -> (id: Int, size: Int, version: String)? {
        let path = request.path
        guard path.hasPrefix("/api/thumb/"), let id = Int(path.dropFirst("/api/thumb/".count)) else { return nil }
        let query = request.query
        guard let version = query["v"], !version.isEmpty, let size = Int(query["s"] ?? "") else { return nil }
        return (id, size, version)
    }

    private func serveStored(_ file: URL, etag: String, request: IncomingRequest, client: Client) -> Bool {
        guard let store else { return false }
        if request.header("If-None-Match") == etag {
            write(client, responseHead(status: 304, headers: [("ETag", etag)]))
            finish(client)
            return true
        }
        guard let data = try? Data(contentsOf: file) else { return false }
        write(client, responseHead(status: 200, headers: [
            ("Content-Type", store.mime),
            ("Content-Length", String(data.count)),
            ("Cache-Control", "private, max-age=31536000, immutable"),
            ("ETag", etag),
            ("X-Content-Type-Options", "nosniff"),
        ]) + data)
        finish(client)
        return true
    }

    private static let notPassedOn: Set<String> = [
        "host", "connection", "keep-alive", "proxy-connection", "te", "trailer",
        "transfer-encoding", "upgrade", "content-length", "accept-encoding",
    ]

    private func forward(_ request: IncomingRequest, client: Client, keep: ThumbStore.Key?) {
        guard let url = URL(string: upstreamOrigin + request.target) else {
            answer(client, status: 400, text: "Bad address")
            return
        }
        var out = URLRequest(url: url)
        out.httpMethod = request.method
        out.httpShouldHandleCookies = false
        for (name, value) in request.headers where !Self.notPassedOn.contains(name.lowercased()) {
            out.addValue(rewritten(name, value), forHTTPHeaderField: name)
        }
        if let file = client.bodyURL, let stream = InputStream(url: file) {
            out.httpBodyStream = stream
            out.setValue(String(request.contentLength), forHTTPHeaderField: "Content-Length")
        } else if request.contentLength > 0 {
            out.httpBody = client.body
        }
        let task = session.dataTask(with: out)
        let exchange = Exchange(client: client)
        exchange.task = task
        exchange.keep = keep
        client.task = task
        exchanges[task.taskIdentifier] = exchange
        task.resume()
    }

    /// The page's own address in Origin and Referer becomes the server's, so
    /// the server sees its own page asking (its cross-origin guard).
    private func rewritten(_ name: String, _ value: String) -> String {
        switch name.lowercased() {
        case "origin", "referer":
            for local in [localOrigin, "http://localhost:\(port)"] where value.hasPrefix(local) {
                return upstreamOrigin + value.dropFirst(local.count)
            }
            return value
        default:
            return value
        }
    }

    private func answer(_ client: Client, status: Int, text: String) {
        let body = Data(text.utf8)
        write(client, responseHead(status: status, headers: [
            ("Content-Type", "text/plain; charset=utf-8"),
            ("Content-Length", String(body.count)),
            ("Cache-Control", "no-store"),
        ]) + body)
        finish(client)
    }

    private func write(_ client: Client, _ data: Data) {
        guard !client.done else { return }
        client.queued += data.count
        client.connection.send(content: data, completion: .contentProcessed { [weak self] error in
            client.queued -= data.count
            if error != nil {
                self?.gone(client)
            } else if client.queued < self?.resumeBelow ?? 0, let task = client.task, task.state == .suspended {
                task.resume()
            }
        })
        if client.queued > pauseAbove, let task = client.task, task.state == .running {
            task.suspend()
        }
    }

    private func finish(_ client: Client) {
        guard !client.done else { return }
        client.connection.send(content: nil, contentContext: .finalMessage, isComplete: true,
                               completion: .contentProcessed { [weak self] _ in
            self?.gone(client)
        })
    }

    // MARK: - Who is asking

    private func whoIs(_ cookie: String) {
        guard !askingAbout.contains(cookie), let url = URL(string: upstreamOrigin + "/api/me") else { return }
        askingAbout.insert(cookie)
        var request = URLRequest(url: url, timeoutInterval: 15)
        request.httpShouldHandleCookies = false
        if !cookie.isEmpty { request.setValue(cookie, forHTTPHeaderField: "Cookie") }
        request.setValue("1", forHTTPHeaderField: "X-Ninaivu-Background")
        let asked = upstream
        URLSession.shared.dataTask(with: request) { [weak self] data, response, _ in
            let id = (response as? HTTPURLResponse)?.statusCode == 200
                ? (data.flatMap { try? JSONSerialization.jsonObject(with: $0) } as? [String: Any])?["id"] as? Int
                : nil
            self?.queue.async {
                guard let self, self.upstream == asked else { return }
                self.askingAbout.remove(cookie)
                guard let id else { return }
                if self.people.count > 64 { self.people.removeAll() }
                self.people[cookie] = id
                self.store?.noticed(person: id, cookie: cookie)
            }
        }.resume()
    }

    // MARK: - URLSessionDataDelegate (on `queue`)

    func urlSession(_ session: URLSession, task: URLSessionTask, willPerformHTTPRedirection response: HTTPURLResponse,
                    newRequest request: URLRequest, completionHandler: @escaping (URLRequest?) -> Void) {
        completionHandler(nil)                // the page follows its own redirects
    }

    func urlSession(_ session: URLSession, dataTask: URLSessionDataTask, didReceive response: URLResponse,
                    completionHandler: @escaping (URLSession.ResponseDisposition) -> Void) {
        guard let exchange = exchanges[dataTask.taskIdentifier], let http = response as? HTTPURLResponse else {
            completionHandler(.cancel)
            return
        }
        exchange.answered = true
        if http.statusCode != 200 { exchange.keep = nil }
        write(exchange.client, responseHead(status: http.statusCode, headers: headers(of: http)))
        completionHandler(.allow)
    }

    private static let notPassedBack: Set<String> = [
        "connection", "keep-alive", "transfer-encoding", "strict-transport-security", "alt-svc", "set-cookie",
        "content-encoding",
    ]

    private func headers(of response: HTTPURLResponse) -> [(String, String)] {
        var out: [(String, String)] = []
        // URLSession has already undone any compression, so the length the
        // server gave for the compressed body no longer holds.
        let decoded = response.value(forHTTPHeaderField: "Content-Encoding").map { !$0.isEmpty && $0 != "identity" } ?? false
        for (key, value) in response.allHeaderFields {
            guard let name = key as? String, let value = value as? String else { continue }
            let lower = name.lowercased()
            if Self.notPassedBack.contains(lower) || (decoded && lower == "content-length") { continue }
            if lower == "location", value.hasPrefix(upstreamOrigin) {
                let rest = String(value.dropFirst(upstreamOrigin.count))
                out.append((name, rest.isEmpty ? "/" : rest))
                continue
            }
            out.append((name, value))
        }
        if let raw = response.value(forHTTPHeaderField: "Set-Cookie"), let url = response.url {
            for cookie in HTTPCookie.cookies(withResponseHeaderFields: ["Set-Cookie": raw], for: url) {
                out.append(("Set-Cookie", localSetCookie(cookie)))
            }
        }
        return out
    }

    func urlSession(_ session: URLSession, dataTask: URLSessionDataTask, didReceive data: Data) {
        guard let exchange = exchanges[dataTask.taskIdentifier] else { return }
        if exchange.keep != nil {
            exchange.kept.append(data)
            if exchange.kept.count > 8 << 20 { exchange.keep = nil; exchange.kept = Data() }
        }
        write(exchange.client, data)
    }

    func urlSession(_ session: URLSession, task: URLSessionTask, didCompleteWithError error: Error?) {
        guard let exchange = exchanges.removeValue(forKey: task.taskIdentifier) else { return }
        let client = exchange.client
        client.task = nil
        if let error, !exchange.answered {
            let cancelled = (error as NSError).code == NSURLErrorCancelled
            if !cancelled {
                answer(client, status: 502, text: "Ninaivu at \(upstreamOrigin) could not be reached: \(error.localizedDescription)")
            }
            return
        }
        if error == nil, let key = exchange.keep, !exchange.kept.isEmpty,
           let mime = (task.response as? HTTPURLResponse)?.value(forHTTPHeaderField: "Content-Type") {
            store?.put(key, data: exchange.kept, mime: mime)
        }
        if error != nil { gone(client) } else { finish(client) }
    }
}
