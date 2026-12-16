import Foundation

/// One serialized budget for all servers, profiles and both download paths.
/// Count thumbnail payloads, excluding directory and configuration overhead.
final class PhotoBudget {
    private let root: URL
    private let queue = DispatchQueue(label: "org.ninaivu.viewer.storage", qos: .utility)
    private var used: Int64?
    private let files = FileManager.default
    init(root: URL) { self.root = root }

    private func scan(_ visit: (URL, Int64, Date) throws -> Void) throws {
        try files.createDirectory(at: root, withIntermediateDirectories: true)
        var failure: Error?
        let keys: Set<URLResourceKey> = [.fileSizeKey, .isRegularFileKey, .contentModificationDateKey]
        guard let walk = files.enumerator(at: root, includingPropertiesForKeys: Array(keys),
            errorHandler: { _, error in failure = error; return false }) else {
            throw CocoaError(.fileReadUnknown)
        }
        for case let file as URL in walk where file.lastPathComponent != "about.json" {
            let values = try file.resourceValues(forKeys: keys)
            guard values.isRegularFile == true, let size = values.fileSize else { continue }
            try visit(file, Int64(size), values.contentModificationDate ?? .distantPast)
        }
        if let failure { throw failure }
    }

    /// Only a complete index can retire files. Other profiles retain their own contents.
    @discardableResult
    func reconcile(limit: Int64, keep: (URL) -> Bool = { _ in true }) throws -> Int64 {
        try queue.sync {
            used = nil
            var total: Int64 = 0
            try scan { file, size, _ in
                if keep(file) { total += size } else { try files.removeItem(at: file) }
            }
            used = total
            if total > limit { try trim(to: limit) }
            return used ?? 0
        }
    }

    private func trim(to target: Int64) throws {
        var entries: [(URL, Int64, Date)] = []
        var total: Int64 = 0
        used = nil
        try scan { file, size, date in
            entries.append((file, size, date))
            total += size
        }
        for (file, size, _) in entries.sorted(by: { $0.2 < $1.2 }) {
            if total <= target { break }
            try files.removeItem(at: file)
            total -= size
        }
        used = total
    }

    /// Background fill stops when full. Browsing may replace old files in batches.
    func write(_ data: Data, to file: URL, limit: Int64, browsing: Bool) throws -> Bool {
        try queue.sync {
            if used == nil {
                var total: Int64 = 0
                try scan { _, size, _ in total += size }
                used = total
            }
            guard !files.fileExists(atPath: file.path) else { return true }
            let bytes = Int64(data.count)
            guard bytes <= limit else { return false }
            if (used ?? 0) > limit - bytes {
                guard browsing else { return false }
                try trim(to: max(0, limit - max(bytes, limit / 100)))
            }
            try files.createDirectory(at: file.deletingLastPathComponent(), withIntermediateDirectories: true)
            try data.write(to: file, options: .atomic)
            used = (used ?? 0) + bytes
            return true
        }
    }

    func empty() throws {
        try queue.sync {
            used = nil
            if files.fileExists(atPath: root.path) { try files.removeItem(at: root) }
        }
    }
}
