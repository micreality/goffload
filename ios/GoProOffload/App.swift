// SPDX-License-Identifier: MIT
// Copyright (c) 2026 micreality

import SwiftUI

@main
struct GoProOffloadApp: App {
    @StateObject private var catalog = Catalog()
    @StateObject private var importer = Importer()

    var body: some Scene {
        WindowGroup {
            RootView()
                .environmentObject(catalog)
                .environmentObject(importer)
        }
    }
}

struct RootView: View {
    var body: some View {
        TabView {
            ImportView()
                .tabItem { Label("Import", systemImage: "square.and.arrow.down") }
            LibraryView()
                .tabItem { Label("Library", systemImage: "film.stack") }
            BackupView()
                .tabItem { Label("Backup", systemImage: "externaldrive") }
            SettingsView()
                .tabItem { Label("Settings", systemImage: "gearshape") }
        }
    }
}

/// A thumbnail that loads itself.
struct ThumbView: View {
    let key: String
    let load: () async -> UIImage?
    @State private var image: UIImage?

    var body: some View {
        Color.gray.opacity(0.2)
            .aspectRatio(4.0 / 3.0, contentMode: .fit)
            .overlay {
                if let image {
                    Image(uiImage: image).resizable().scaledToFill()
                } else {
                    Image(systemName: "film").foregroundStyle(.secondary)
                }
            }
            .clipShape(RoundedRectangle(cornerRadius: 8))
            .task(id: key) {
                if let hit = Thumbs.cache.object(forKey: key as NSString) {
                    image = hit
                } else if let img = await load() {
                    Thumbs.cache.setObject(img, forKey: key as NSString)
                    image = img
                }
            }
    }
}
