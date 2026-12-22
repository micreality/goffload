// SPDX-License-Identifier: MIT
// Copyright (c) 2026 micreality

import SwiftUI

/// Copy-only backup to any folder the Files app can reach (iCloud Drive, a NAS share, Google Drive...).
/// It only ever adds files. It never deletes or overwrites anything at the destination.
struct BackupView: View {
    @EnvironmentObject var catalog: Catalog
    @AppStorage(Pref.backupBookmark) private var bookmark = Data()
    @State private var picking = false
    @State private var running = false
    @State private var log: [String] = []
    @State private var progress = 0.0

    private var destName: String {
        resolve()?.lastPathComponent ?? "None chosen"
    }
    private var pending: [Clip] { catalog.clips.filter { $0.backedUp == nil } }

    var body: some View {
        NavigationStack {
            List {
                Section("Destination") {
                    LabeledContent("Folder", value: destName)
                    Button("Choose folder…") { picking = true }
                    Text("Pick a folder in iCloud Drive, a network share or another Files location. Backups only add files and never delete anything there.")
                        .font(.footnote).foregroundStyle(.secondary)
                }
                Section("Waiting to be backed up") {
                    Text("\(pending.count) file(s), \(prettySize(pending.reduce(0) { $0 + $1.size }))")
                    if running { ProgressView(value: progress) }
                    Button(running ? "Backing up…" : "Back up now") { Task { await backup() } }
                        .disabled(running || pending.isEmpty || resolve() == nil)
                }
                if !log.isEmpty {
                    Section("Log") { ForEach(log, id: \.self) { Text($0).font(.caption) } }
                }
            }
            .navigationTitle("Backup")
        }
        .fileImporter(isPresented: $picking, allowedContentTypes: [.folder]) { result in
            if case .success(let url) = result {
                _ = url.startAccessingSecurityScopedResource()
                defer { url.stopAccessingSecurityScopedResource() }
                if let data = try? url.bookmarkData() { bookmark = data }
            }
        }
    }

    private func resolve() -> URL? {
        guard !bookmark.isEmpty else { return nil }
        var stale = false
        return try? URL(resolvingBookmarkData: bookmark, bookmarkDataIsStale: &stale)
    }

    private func backup() async {
        guard let root = resolve() else { return }
        running = true
        log = []
        progress = 0
        defer { running = false }

        let ok = root.startAccessingSecurityScopedResource()
        defer { if ok { root.stopAccessingSecurityScopedResource() } }

        // If the folder can't be reached (NAS asleep, drive gone) stop. Never write anywhere else.
        var isDir: ObjCBool = false
        guard (try? root.checkResourceIsReachable()) == true,
              FileManager.default.fileExists(atPath: root.path, isDirectory: &isDir), isDir.boolValue else {
            log.append("Can't reach \(root.lastPathComponent). Nothing was copied.")
            return
        }

        let todo = pending
        let total = max(todo.reduce(0) { $0 + $1.size }, 1)
        var copied: Int64 = 0
        let fm = FileManager.default
        for clip in todo {
            let dir = root.appendingPathComponent("GoPro Footage").appendingPathComponent(clip.shoot)
            var dst = dir.appendingPathComponent(clip.name)
            if fm.fileExists(atPath: dst.path) {
                let existing = (try? fm.attributesOfItem(atPath: dst.path)[.size] as? NSNumber)?.int64Value ?? -1
                if existing == clip.size {
                    catalog.update(clip.id) { $0.backedUp = Date() }
                    copied += clip.size
                    continue
                }
                // A different file is already there: keep both.
                let stem = (clip.name as NSString).deletingPathExtension
                let ext = (clip.name as NSString).pathExtension
                dst = dir.appendingPathComponent("\(stem)_\(clip.id.prefix(6)).\(ext)")
            }
            let src = clip.url
            let target = dst
            do {
                let sha = try await Task.detached { try Files.copy(from: src, to: target, progress: { _ in }) }.value
                if sha != clip.sha { throw NSError(domain: "backup", code: 1, userInfo: [NSLocalizedDescriptionKey: "copy didn't match"]) }
                catalog.update(clip.id) { $0.backedUp = Date() }
            } catch {
                try? fm.removeItem(at: target)
                log.append("\(clip.name): \(error.localizedDescription)")
            }
            copied += clip.size
            progress = Double(copied) / Double(total)
        }
        log.append("Finished.")
    }
}
