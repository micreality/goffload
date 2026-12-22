// SPDX-License-Identifier: MIT
// Copyright (c) 2026 micreality

import Foundation

/// Downloads a file from the camera, reporting bytes as they arrive.
final class CameraDownload: NSObject, URLSessionDownloadDelegate {
    private let dest: URL
    private let progress: (Int64) -> Void
    private var cont: CheckedContinuation<Void, Error>?
    private var moveError: Error?

    init(dest: URL, progress: @escaping (Int64) -> Void) {
        self.dest = dest
        self.progress = progress
    }

    func run(_ url: URL) async throws {
        let cfg = URLSessionConfiguration.default
        cfg.timeoutIntervalForRequest = 30
        cfg.timeoutIntervalForResource = 60 * 60 * 6
        let session = URLSession(configuration: cfg, delegate: self, delegateQueue: nil)
        defer { session.finishTasksAndInvalidate() }
        let task = session.downloadTask(with: url)
        try await withCheckedThrowingContinuation { (c: CheckedContinuation<Void, Error>) in
            self.cont = c
            task.resume()
        }
    }

    func urlSession(_ session: URLSession, downloadTask: URLSessionDownloadTask, didWriteData bytesWritten: Int64,
                    totalBytesWritten: Int64, totalBytesExpectedToWrite: Int64) {
        progress(bytesWritten)
    }

    func urlSession(_ session: URLSession, downloadTask: URLSessionDownloadTask, didFinishDownloadingTo location: URL) {
        do {
            let fm = FileManager.default
            try? fm.removeItem(at: dest)
            try fm.createDirectory(at: dest.deletingLastPathComponent(), withIntermediateDirectories: true)
            try fm.moveItem(at: location, to: dest)
        } catch {
            moveError = error
        }
    }

    func urlSession(_ session: URLSession, task: URLSessionTask, didCompleteWithError error: Error?) {
        var failure = error ?? moveError
        if failure == nil, let http = task.response as? HTTPURLResponse, http.statusCode >= 400 {
            failure = NSError(domain: "camera", code: http.statusCode,
                              userInfo: [NSLocalizedDescriptionKey: "Camera answered with error \(http.statusCode)."])
        }
        if let f = failure { cont?.resume(throwing: f) } else { cont?.resume() }
        cont = nil
    }
}

@MainActor
final class Importer: ObservableObject {
    @Published var running = false
    @Published var progress: Double = 0
    @Published var status = ""
    @Published var errors: [String] = []
    @Published var lastSummary = ""

    private var total: Int64 = 1
    private var copied: Int64 = 0

    private func bump(_ n: Int64) {
        copied += n
        progress = min(1, Double(copied) / Double(total))
    }

    private func freshPath(_ item: SourceItem) -> String {
        let fm = FileManager.default
        let day = dayString(item.date)
        var rel = "GoPro Footage/\(day)/\(item.name)"
        var n = 1
        while fm.fileExists(atPath: Paths.documents.appendingPathComponent(rel).path) {
            let stem = (item.name as NSString).deletingPathExtension
            let ext = (item.name as NSString).pathExtension
            rel = "GoPro Footage/\(day)/\(stem)_\(n).\(ext)"
            n += 1
        }
        return rel
    }

    nonisolated static func transfer(item: SourceItem, host: String?, dst: URL, verify: Bool,
                                     progress: @escaping (Int64) -> Void) async throws -> (String, Bool) {
        if let url = item.url {
            let sha = try Files.copy(from: url, to: dst, progress: progress)
            var ok = false
            if verify { ok = (try Files.sha256(of: dst)) == sha }
            return (sha, ok)
        }
        guard let host = host, let remote = CameraClient(host: host).mediaURL(item) else {
            throw NSError(domain: "import", code: 1, userInfo: [NSLocalizedDescriptionKey: "No source for \(item.name)"])
        }
        let part = dst.appendingPathExtension("part")
        try await CameraDownload(dest: part, progress: progress).run(remote)
        let attrs = try FileManager.default.attributesOfItem(atPath: part.path)
        let got = (attrs[.size] as? NSNumber)?.int64Value ?? 0
        if item.size > 0 && got != item.size {
            try? FileManager.default.removeItem(at: part)
            throw NSError(domain: "import", code: 2,
                          userInfo: [NSLocalizedDescriptionKey: "\(item.name) came down short (\(got) of \(item.size) bytes)."])
        }
        let sha = try Files.sha256(of: part)
        try FileManager.default.moveItem(at: part, to: dst)
        return (sha, true)
    }

    /// Copies the chosen items into the app's library. Nothing is deleted anywhere.
    func run(items: [SourceItem], host: String?, catalog: Catalog, verify: Bool) async {
        guard !running else { return }
        running = true
        errors = []
        progress = 0
        copied = 0
        total = max(items.reduce(0) { $0 + $1.size }, 1)
        defer { running = false }

        if let free = try? Paths.documents.resourceValues(forKeys: [.volumeAvailableCapacityForImportantUsageKey])
            .volumeAvailableCapacityForImportantUsage, free < total + 300_000_000 {
            errors.append("Not enough space on the iPhone: need \(prettySize(total)), have \(prettySize(free)).")
            status = "Stopped"
            return
        }

        var done = 0, skipped = 0
        for item in items {
            if catalog.clip(identity: item.identity) != nil {
                skipped += 1
                copied += item.size
                continue
            }
            status = "Copying \(item.name)"
            let rel = freshPath(item)
            let dst = Paths.documents.appendingPathComponent(rel)
            do {
                let (sha, verified) = try await Self.transfer(item: item, host: host, dst: dst, verify: verify) { [weak self] n in
                    Task { @MainActor in self?.bump(n) }
                }
                let marks = item.kind == .video ? HiLight.read(dst) : []
                catalog.add(Clip(name: item.name, path: rel, size: item.size, date: item.date, kind: item.kind,
                                 shoot: dayString(item.date), identity: item.identity, sha: sha,
                                 verified: verified, importedAt: Date(), hilights: marks))
                done += 1
            } catch {
                try? FileManager.default.removeItem(at: dst)
                try? FileManager.default.removeItem(at: dst.appendingPathExtension("part"))
                errors.append("\(item.name): \(error.localizedDescription)")
            }
        }
        progress = 1
        lastSummary = "Copied \(done)" + (skipped > 0 ? ", skipped \(skipped) already imported" : "")
            + (errors.isEmpty ? "." : ", \(errors.count) failed.")
        status = "Done"
    }
}
