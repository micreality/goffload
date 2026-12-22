// SPDX-License-Identifier: MIT
// Copyright (c) 2026 micreality

import SwiftUI

struct LibraryView: View {
    @EnvironmentObject var catalog: Catalog
    @State private var search = ""

    private var hits: [Clip] {
        let q = search.lowercased()
        return catalog.clips.filter {
            $0.name.lowercased().contains(q) || $0.note.lowercased().contains(q)
                || $0.tags.contains { $0.lowercased().contains(q) } || $0.shoot.lowercased().contains(q)
        }
    }

    var body: some View {
        NavigationStack {
            Group {
                if catalog.clips.isEmpty {
                    Text("Nothing here yet. Import some footage and it shows up in folders by day.")
                        .multilineTextAlignment(.center).foregroundStyle(.secondary).padding()
                } else if !search.isEmpty {
                    ClipGrid(clips: hits)
                } else {
                    List(catalog.shoots, id: \.self) { shoot in
                        NavigationLink(value: shoot) {
                            let n = catalog.clips.filter { $0.shoot == shoot }.count
                            Label("\(shoot)", systemImage: "folder")
                            Spacer()
                            Text("\(n)").foregroundStyle(.secondary)
                        }
                    }
                }
            }
            .navigationTitle("Library")
            .navigationDestination(for: String.self) { shoot in
                ClipGrid(clips: catalog.clips.filter { $0.shoot == shoot }).navigationTitle(shoot)
            }
            .searchable(text: $search, prompt: "Name, tag, note or folder")
        }
    }
}

struct ClipGrid: View {
    @EnvironmentObject var catalog: Catalog
    let clips: [Clip]
    @State private var sortRaw = SortMode.newest.rawValue
    @State private var minRating = 0
    @State private var moving: Clip?
    @State private var newFolder = ""
    @State private var removing: Clip?

    private let columns = [GridItem(.adaptive(minimum: 110), spacing: 10)]

    private var shown: [Clip] {
        let list = clips.filter { $0.rating >= minRating }
        switch SortMode(rawValue: sortRaw) ?? .newest {
        case .newest: return list.sorted { $0.date > $1.date }
        case .oldest: return list.sorted { $0.date < $1.date }
        case .name: return list.sorted { $0.name.localizedStandardCompare($1.name) == .orderedAscending }
        case .size: return list.sorted { $0.size > $1.size }
        case .type: return list.sorted { $0.kind == .video && $1.kind != .video }
        }
    }

    var body: some View {
        ScrollView {
            LazyVGrid(columns: columns, spacing: 10) {
                ForEach(shown) { clip in
                    NavigationLink {
                        ClipView(id: clip.id)
                    } label: {
                        VStack(alignment: .leading, spacing: 2) {
                            ThumbView(key: "lib:" + clip.id) { await Thumbs.local(clip.url, kind: clip.kind) }
                                .overlay(alignment: .bottomLeading) {
                                    if clip.rating > 0 {
                                        Text(String(repeating: "★", count: clip.rating))
                                            .font(.caption2).foregroundStyle(.yellow).padding(4)
                                    }
                                }
                            Text(clip.name).font(.caption2).lineLimit(1).foregroundStyle(.primary)
                        }
                    }
                    .contextMenu {
                        Button("Move to folder…", systemImage: "folder") { moving = clip; newFolder = clip.shoot }
                        Button("Remove from iPhone…", systemImage: "trash", role: .destructive) { removing = clip }
                    }
                }
            }
            .padding(10)
        }
        .toolbar {
            ToolbarItem(placement: .topBarTrailing) {
                Menu {
                    Picker("Sort", selection: $sortRaw) {
                        ForEach(SortMode.allCases) { Text($0.rawValue).tag($0.rawValue) }
                    }
                    Picker("Rating", selection: $minRating) {
                        Text("Any rating").tag(0)
                        ForEach(1...5, id: \.self) { Text("\($0)+ stars").tag($0) }
                    }
                } label: { Image(systemName: "line.3.horizontal.decrease.circle") }
            }
        }
        .alert("Move to folder", isPresented: Binding(get: { moving != nil }, set: { if !$0 { moving = nil } })) {
            TextField("Folder name", text: $newFolder)
            Button("Move") {
                let name = newFolder.trimmingCharacters(in: .whitespaces)
                if let m = moving, !name.isEmpty { catalog.update(m.id) { $0.shoot = name } }
                moving = nil
            }
            Button("Cancel", role: .cancel) { moving = nil }
        }
        .alert("Remove from this iPhone?", isPresented: Binding(get: { removing != nil }, set: { if !$0 { removing = nil } })) {
            Button("Remove", role: .destructive) {
                if let r = removing { catalog.remove(r.id, deleteFile: true) }
                removing = nil
            }
            Button("Cancel", role: .cancel) { removing = nil }
        } message: {
            Text("This deletes the copy in the app. Make sure it's backed up.")
        }
    }
}
