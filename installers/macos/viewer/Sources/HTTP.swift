import Foundation

/// One request as the page sent it to the helper.
struct IncomingRequest {
    var method: String
    var target: String              // "/api/thumb/12?s=256&v=…"
    var headers: [(name: String, value: String)]
    var contentLength: Int
    var chunked: Bool

    func header(_ name: String) -> String? {
        headers.first { $0.name.caseInsensitiveCompare(name) == .orderedSame }?.value
    }

    var path: String { String(target.split(separator: "?", maxSplits: 1).first ?? "") }

    var query: [String: String] {
        guard let mark = target.firstIndex(of: "?") else { return [:] }
        var out: [String: String] = [:]
        for pair in target[target.index(after: mark)...].split(separator: "&") {
            let kv = pair.split(separator: "=", maxSplits: 1).map(String.init)
            guard let key = kv.first?.removingPercentEncoding else { continue }
            out[key] = kv.count > 1 ? (kv[1].removingPercentEncoding ?? kv[1]) : ""
        }
        return out
    }

    /// The head of a request, or nil while it has not all arrived. Throws for
    /// one that is not HTTP/1.x.
    static func parse(_ head: Data) throws -> IncomingRequest {
        guard let text = String(data: head, encoding: .isoLatin1) else { throw BadRequest() }
        var lines = text.components(separatedBy: "\r\n")
        let first = lines.removeFirst().split(separator: " ", omittingEmptySubsequences: true)
        guard first.count == 3, first[2].hasPrefix("HTTP/1.") else { throw BadRequest() }
        var headers: [(String, String)] = []
        for line in lines where !line.isEmpty {
            guard let colon = line.firstIndex(of: ":") else { throw BadRequest() }
            let name = line[..<colon].trimmingCharacters(in: .whitespaces)
            let value = line[line.index(after: colon)...].trimmingCharacters(in: .whitespaces)
            headers.append((name, value))
        }
        var request = IncomingRequest(method: String(first[0]), target: String(first[1]),
                                      headers: headers.map { (name: $0.0, value: $0.1) },
                                      contentLength: 0, chunked: false)
        if let length = request.header("Content-Length") {
            guard let n = Int(length), n >= 0 else { throw BadRequest() }
            request.contentLength = n
        }
        request.chunked = request.header("Transfer-Encoding")?.lowercased().contains("chunked") ?? false
        return request
    }

    struct BadRequest: Error {}
}

/// The head of an answer, written out for the page.
func responseHead(status: Int, headers: [(String, String)]) -> Data {
    var text = "HTTP/1.1 \(status) \(reason(status))\r\n"
    for (name, value) in headers {
        // A header value never carries a line break onwards.
        let clean = value.replacingOccurrences(of: "\r", with: "").replacingOccurrences(of: "\n", with: "")
        text += "\(name): \(clean)\r\n"
    }
    text += "Connection: close\r\n\r\n"
    return Data(text.utf8)
}

private func reason(_ status: Int) -> String {
    switch status {
    case 200: return "OK"
    case 204: return "No Content"
    case 206: return "Partial Content"
    case 301: return "Moved Permanently"
    case 302: return "Found"
    case 303: return "See Other"
    case 304: return "Not Modified"
    case 307: return "Temporary Redirect"
    case 308: return "Permanent Redirect"
    case 400: return "Bad Request"
    case 401: return "Unauthorized"
    case 403: return "Forbidden"
    case 404: return "Not Found"
    case 411: return "Length Required"
    case 421: return "Misdirected Request"
    case 431: return "Request Header Fields Too Large"
    case 500: return "Internal Server Error"
    case 502: return "Bad Gateway"
    case 503: return "Service Unavailable"
    default: return "Status"
    }
}

/// A Set-Cookie line for the page's own address: the server's name, value,
/// path, lifetime, HttpOnly and SameSite, without a Domain (the page's host
/// is this Mac) or Secure (the hop from the page to the helper never leaves
/// this Mac; the hop to the server keeps whatever protection it had).
func localSetCookie(_ cookie: HTTPCookie) -> String {
    var line = "\(cookie.name)=\(cookie.value); Path=\(cookie.path.isEmpty ? "/" : cookie.path)"
    if let expires = cookie.expiresDate {
        line += "; Max-Age=\(max(0, Int(expires.timeIntervalSinceNow.rounded())))"
    }
    if cookie.isHTTPOnly { line += "; HttpOnly" }
    if let policy = cookie.sameSitePolicy {
        line += policy == .sameSiteStrict ? "; SameSite=Strict" : "; SameSite=Lax"
    }
    return line
}
