// SPDX-License-Identifier: MIT
// Copyright (c) 2026 micreality

import SwiftUI
import AVKit

struct ImportView: View {
    @EnvironmentObject var catalog: Catalog
    @EnvironmentObject var importer: Importer
    @AppStorage(Pref.host) private var host = "10.5.5.9"
    @AppStorage(Pref.sort) private var sortRaw = SortMode.newest.rawValue
    @AppStorage(Pref.verify) private var verify = true
    @AppStorage(Pref.keepAwake) private var keepAwake = true

    @State private var items: [SourceItem] = []
    @State private var folder: URL?
    @State private var fromCamera = false
    @State private var picking = false
    @State private var loading = false
    @State private var message: String?
    @State private var selected = Set<String>()
    @State private var preview: SourceItem?
    @State private var clearing = false

    private var sortMode: SortMode { SortMode(rawValue: sortRaw) ?? .newest }
    private let columns = [GridItem(.adaptive(minimum: 110), spacing: 10)]

    var body: some View {
        NavigationStack {
            VStack(spacing: 0) {
                sourceBar
                if let message {
                    Text(message).font(.footnote).foregroundStyle(.red).padding(.horizontal).padding(.top, 6)
                }
                if importer.running || !importer.lastSummary.isEmpty { progressBar }
                if loading {
                    Spacer(); ProgressView("Looking…"); Spacer()
                } else if items.isEmpty {
                    Spacer()
                    Text("Pick your card or connect to the camera.\nNothing is copied until you tap Import.")
                        .multilineTextAlignment(.center).foregroundStyle(.secondary).padding()
                    Spacer()
                } else {
                    grid
                }
            }
            .navigationTitle("Import")
            .toolbar {
                ToolbarItem(placement: .topBarTrailing) {
                    Menu {
                        Picker("Sort", selection: $sortRaw) {
                            ForEach(SortMode.allCases) { Text($0.rawValue).tag($0.rawValue) }
                        }
                        Button("Select all new") { selectAllNew() }
                        Button("Select none") { selected = [] }
                    } label: { Image(systemName: "arrow.up.arrow.down") }
                }
            }
            .safeAreaInset(edge: .bottom) { bottomBar }
        }
        .fileImporter(isPresented: $picking, allowedContentTypes: [.folder]) { result in
            if case .success(let url) = result { openFolder(url) }
        }
        .sheet(item: $preview) { item in
            PreviewSheet(item: item, host: host)
        }
        .sheet(isPresented: $clearing) {
            ClearCardView(items: items, onDone: { rescan() })
        }
    }

    // MARK: pieces

    private var sourceBar: some View {
        HStack {
            Button { picking = true } label: { Label("Card or folder", systemImage: "sdcard") }
                .buttonStyle(.bordered)
            Button { connectCamera() } label: { Label("Camera Wi-Fi", systemImage: "camera") }
                .buttonStyle(.bordered)
            Spacer()
        }
        .padding(.horizontal).padding(.vertical, 8)
    }

    private var progressBar: some View {
        VStack(alignment: .leading, spacing: 4) {
            if importer.running {
                ProgressView(value: importer.progress)
                Text(importer.status).font(.caption).foregroundStyle(.secondary)
            } else {
                Text(importer.lastSummary).font(.footnote)
            }
            ForEach(importer.errors, id: \.self) { Text($0).font(.caption).foregroundStyle(.red) }
        }
        .padding(.horizontal).padding(.vertical, 6)
    }

    private var grid: some View {
        ScrollView {
            LazyVGrid(columns: columns, spacing: 10) {
                ForEach(sorted(items, by: sortMode)) { item in tile(item) }
            }
            .padding(10)
        }
    }

    private func tile(_ item: SourceItem) -> some View {
        let imported = catalog.clip(identity: item.identity) != nil
        let on = selected.contains(item.id)
        return VStack(alignment: .leading, spacing: 2) {
            ThumbView(key: "src:" + item.id) {
                if let u = item.url { return await Thumbs.local(u, kind: item.kind) }
                return await Thumbs.camera(item, host: host)
            }
            .overlay(alignment: .topTrailing) {
                if imported {
                    Image(systemName: "checkmark.seal.fill").foregroundStyle(.green).padding(4)
                } else if on {
                    Image(systemName: "checkmark.circle.fill").foregroundStyle(.tint).font(.title3).padding(4)
                }
            }
            .overlay(alignment: .bottomLeading) {
                if item.kind == .video {
                    Image(systemName: "video.fill").font(.caption2).padding(4).foregroundStyle(.white)
                }
            }
            .overlay(RoundedRectangle(cornerRadius: 8).stroke(on ? Color.accentColor : .clear, lineWidth: 3))
            Text(item.name).font(.caption2).lineLimit(1)
            Text(prettySize(item.size)).font(.caption2).foregroundStyle(.secondary)
        }
        .opacity(imported ? 0.55 : 1)
        .contentShape(Rectangle())
        .onTapGesture {
            if on { selected.remove(item.id) } else { selected.insert(item.id) }
        }
        .contextMenu {
            Button("Preview", systemImage: "play.circle") { preview = item }
        }
    }

    private var bottomBar: some View {
        HStack {
            Text(selected.isEmpty ? "\(items.count) files" : "\(selected.count) selected, \(prettySize(selectedBytes))")
                .font(.footnote).foregroundStyle(.secondary)
            Spacer()
            if folder != nil && !fromCamera && !items.isEmpty {
                Button("Clear card…") { clearing = true }.buttonStyle(.bordered)
            }
            Button("Import") { startImport() }
                .buttonStyle(.borderedProminent)
                .disabled(selected.isEmpty || importer.running)
        }
        .padding(.horizontal).padding(.vertical, 8)
        .background(.bar)
    }

    private var selectedBytes: Int64 {
        items.filter { selected.contains($0.id) }.reduce(0) { $0 + $1.size }
    }

    // MARK: actions

    private func selectAllNew() {
        selected = Set(items.filter { catalog.clip(identity: $0.identity) == nil }.map { $0.id })
    }

    private func openFolder(_ url: URL) {
        folder?.stopAccessingSecurityScopedResource()
        _ = url.startAccessingSecurityScopedResource()
        folder = url
        fromCamera = false
        rescan()
    }

    private func rescan() {
        guard let root = folder, !fromCamera else { return }
        loading = true
        message = nil
        selected = []
        Task {
            let found = await Task.detached { FolderSource.scan(root) }.value
            items = found
            loading = false
            if found.isEmpty { message = "No GoPro videos or photos found in that folder." }
        }
    }

    private func connectCamera() {
        fromCamera = true
        folder = nil
        loading = true
        message = nil
        selected = []
        items = []
        Task {
            do {
                items = try await CameraClient(host: host).list()
                if items.isEmpty { message = "The camera has no media." }
            } catch {
                message = "Couldn't reach the camera at \(host). Join its Wi-Fi network in iOS Settings first (Settings tab can switch it on), and allow Local Network access. \(error.localizedDescription)"
            }
            loading = false
        }
    }

    private func startImport() {
        let chosen = items.filter { selected.contains($0.id) }
        let camHost: String? = fromCamera ? host : nil
        Task {
            if keepAwake { UIApplication.shared.isIdleTimerDisabled = true }
            await importer.run(items: chosen, host: camHost, catalog: catalog, verify: verify)
            UIApplication.shared.isIdleTimerDisabled = false
            selected = []
        }
    }
}

struct PreviewSheet: View {
    let item: SourceItem
    let host: String
    @State private var player: AVPlayer?
    @Environment(\.dismiss) private var dismiss

    var body: some View {
        NavigationStack {
            Group {
                if item.kind == .video {
                    if let player { VideoPlayer(player: player) } else { ProgressView() }
                } else if let u = item.url, let img = UIImage(contentsOfFile: u.path) {
                    Image(uiImage: img).resizable().scaledToFit()
                } else if item.url == nil, let u = CameraClient(host: host).mediaURL(item) {
                    AsyncImage(url: u) { $0.resizable().scaledToFit() } placeholder: { ProgressView() }
                } else {
                    Text("No preview for this file type.").foregroundStyle(.secondary)
                }
            }
            .navigationTitle(item.name)
            .navigationBarTitleDisplayMode(.inline)
            .toolbar { ToolbarItem(placement: .topBarTrailing) { Button("Done") { dismiss() } } }
        }
        .onAppear {
            guard item.kind == .video else { return }
            if let u = item.url { player = AVPlayer(url: u) }
            else if let u = CameraClient(host: host).mediaURL(item) { player = AVPlayer(url: u) }
            player?.play()
        }
        .onDisappear { player?.pause() }
    }
}

// MARK: - Clear the card (only what's safely imported)

struct ClearCardView: View {
    @EnvironmentObject var catalog: Catalog
    @AppStorage(Pref.askAuth) private var askAuth = true
    @Environment(\.dismiss) private var dismiss

    let items: [SourceItem]
    let onDone: () -> Void

    @State private var chosen = Set<String>()
    @State private var confirming = false
    @State private var typing = false
    @State private var typed = ""
    @State private var note: String?

    private var safe: [SourceItem] {
        items.filter { item in
            guard let c = catalog.clip(identity: item.identity) else { return false }
            return c.verified && FileManager.default.fileExists(atPath: c.url.path)
        }
    }
    private var keep: Int { items.count - safe.count }
    private var chosenItems: [SourceItem] { safe.filter { chosen.contains($0.id) } }

    var body: some View {
        NavigationStack {
            List {
                Section {
                    Text("Only files that were copied to this iPhone and checked are listed. Nothing here is deleted until you confirm and unlock.")
                        .font(.footnote)
                    if keep > 0 {
                        Text("\(keep) file(s) not imported or not checked yet will stay on the card.")
                            .font(.footnote).foregroundStyle(.secondary)
                    }
                }
                Section("Safe to remove") {
                    if safe.isEmpty { Text("Nothing yet. Import first (with checking on).").foregroundStyle(.secondary) }
                    ForEach(safe) { item in
                        Button {
                            if chosen.contains(item.id) { chosen.remove(item.id) } else { chosen.insert(item.id) }
                        } label: {
                            HStack {
                                Image(systemName: chosen.contains(item.id) ? "checkmark.circle.fill" : "circle")
                                VStack(alignment: .leading) {
                                    Text(item.name)
                                    Text(prettySize(item.size)).font(.caption).foregroundStyle(.secondary)
                                }
                            }
                        }
                        .tint(.primary)
                    }
                }
                if let note { Section { Text(note).foregroundStyle(.red) } }
            }
            .navigationTitle("Clear the card")
            .navigationBarTitleDisplayMode(.inline)
            .toolbar {
                ToolbarItem(placement: .topBarLeading) { Button("Cancel") { dismiss() } }
                ToolbarItem(placement: .topBarTrailing) {
                    Button("Delete…", role: .destructive) { confirming = true }
                        .disabled(chosenItems.isEmpty)
                }
            }
            .alert("Delete \(chosenItems.count) file(s) from the card?", isPresented: $confirming) {
                Button("Delete", role: .destructive) { Task { await authorizeAndDelete() } }
                Button("Cancel", role: .cancel) {}
            } message: {
                Text("\(prettySize(chosenItems.reduce(0) { $0 + $1.size })) will be removed from the card. The copies on this iPhone stay.")
            }
            .alert("Type DELETE to continue", isPresented: $typing) {
                TextField("DELETE", text: $typed)
                Button("Delete", role: .destructive) {
                    if typed == "DELETE" { runDelete() } else { note = "That wasn't DELETE, so nothing was removed." }
                    typed = ""
                }
                Button("Cancel", role: .cancel) { typed = "" }
            }
            .onAppear { chosen = Set(safe.map { $0.id }) }
        }
    }

    private func authorizeAndDelete() async {
        guard askAuth else { typing = true; return }
        switch await Auth.confirm(reason: "Unlock to delete footage from the card") {
        case .ok: runDelete()
        case .denied: note = "Not unlocked, so nothing was removed."
        case .unavailable: typing = true   // no passcode set: fall back to typing
        }
    }

    private func runDelete() {
        let fm = FileManager.default
        var removed = 0
        for item in chosenItems {
            // Re-check right before deleting: still imported, still checked, copy still there, same size.
            guard let url = item.url, let c = catalog.clip(identity: item.identity),
                  c.verified, fm.fileExists(atPath: c.url.path), c.size == item.size else { continue }
            if (try? fm.removeItem(at: url)) != nil { removed += 1 }
            let stem = url.deletingPathExtension()
            for ext in ["lrv", "LRV", "thm", "THM"] {
                try? fm.removeItem(at: stem.appendingPathExtension(ext))
            }
        }
        note = nil
        onDone()
        dismiss()
        _ = removed
    }
}
