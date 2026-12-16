import Foundation

let root = FileManager.default.temporaryDirectory.appendingPathComponent(UUID().uuidString)
defer { try? FileManager.default.removeItem(at: root) }
let budget = PhotoBudget(root: root)
let data = Data(repeating: 7, count: 10)
func file(_ id: Int) -> URL { root.appendingPathComponent("server/p1/256/1/\(id)-old") }
DispatchQueue.concurrentPerform(iterations: 40) { i in
    _ = try! budget.write(data, to: file(i), limit: 100, browsing: false)
}
let initial = try budget.reconcile(limit: 1000)
precondition(initial == 100)
let replaced = try budget.write(data, to: file(99), limit: 100, browsing: true)
precondition(replaced)
let other = root.appendingPathComponent("server/p2/256/1/99-old")
let added = try budget.write(data, to: other, limit: 110, browsing: true)
precondition(added)
let kept = try budget.reconcile(limit: 110) { !$0.path.contains("/p1/") }
precondition(kept == 10 && FileManager.default.fileExists(atPath: other.path))
let again = try budget.write(data, to: file(99), limit: 110, browsing: true)
precondition(again)
let next = try budget.reconcile(limit: 110) { !$0.path.contains("/p1/") }
precondition(next == 10 && !FileManager.default.fileExists(atPath: file(99).path))
let tooBig = try budget.write(data, to: file(7), limit: 5, browsing: true)
precondition(!tooBig)
do {
    _ = try budget.write(data, to: other.appendingPathComponent("child"), limit: 100, browsing: true)
    fatalError("a failed write must be reported")
} catch {}
let trimmed = try budget.reconcile(limit: 5)
precondition(trimmed == 0)
try budget.empty()
print("Photo store tests passed")
