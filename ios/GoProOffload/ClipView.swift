// SPDX-License-Identifier: MIT
// Copyright (c) 2026 micreality

import SwiftUI
import AVKit

@MainActor
final class PlayerModel: ObservableObject {
    let player = AVPlayer()
    @Published var time: Double = 0
    @Published var duration: Double = 0
    private var token: Any?

    func load(_ url: URL) {
        let item = AVPlayerItem(url: url)
        player.replaceCurrentItem(with: item)
        token = player.addPeriodicTimeObserver(forInterval: CMTime(seconds: 0.25, preferredTimescale: 600), queue: .main) { [weak self] t in
            guard let self else { return }
            self.time = t.seconds
            if let d = self.player.currentItem?.duration.seconds, d.isFinite { self.duration = d }
        }
    }

    func seek(_ t: Double) {
        player.seek(to: CMTime(seconds: t, preferredTimescale: 600), toleranceBefore: .zero, toleranceAfter: .zero)
    }

    func stop() {
        player.pause()
        if let token { player.removeTimeObserver(token) }
        token = nil
    }
}

struct ShareSheet: UIViewControllerRepresentable {
    let url: URL
    func makeUIViewController(context: Context) -> UIActivityViewController {
        UIActivityViewController(activityItems: [url], applicationActivities: nil)
    }
    func updateUIViewController(_ vc: UIActivityViewController, context: Context) {}
}

struct ClipView: View {
    @EnvironmentObject var catalog: Catalog
    let id: String
    @StateObject private var pm = PlayerModel()
    @State private var inT: Double?
    @State private var outT: Double?
    @State private var tagText = ""
    @State private var exporting = false
    @State private var exported: URL?
    @State private var problem: String?

    private var clip: Clip? { catalog.clip(id: id) }

    var body: some View {
        if let clip {
            List {
                Section { media(clip).listRowInsets(EdgeInsets()) }
                if clip.kind == .video { videoControls(clip) }
                Section("Rating and tags") {
                    HStack {
                        ForEach(1...5, id: \.self) { n in
                            Image(systemName: n <= clip.rating ? "star.fill" : "star")
                                .foregroundStyle(.yellow)
                                .onTapGesture { catalog.update(id) { $0.rating = ($0.rating == n ? 0 : n) } }
                        }
                    }
                    TextField("Tags, separated by commas", text: $tagText)
                        .onSubmit { saveTags() }
                    TextField("Notes", text: Binding(get: { clip.note }, set: { v in catalog.update(id) { $0.note = v } }),
                              axis: .vertical)
                }
                Section("Details") {
                    LabeledContent("Folder", value: clip.shoot)
                    LabeledContent("Size", value: prettySize(clip.size))
                    LabeledContent("Checked copy", value: clip.verified ? "Yes" : "No")
                    LabeledContent("Backed up", value: clip.backedUp == nil ? "Not yet" : "Yes")
                }
                if let problem { Section { Text(problem).foregroundStyle(.red) } }
            }
            .navigationTitle(clip.name)
            .navigationBarTitleDisplayMode(.inline)
            .onAppear {
                tagText = clip.tags.joined(separator: ", ")
                if clip.kind == .video { pm.load(clip.url) }
            }
            .onDisappear { saveTags(); pm.stop() }
            .sheet(item: Binding(get: { exported.map { ExportedFile(url: $0) } }, set: { if $0 == nil { exported = nil } })) { f in
                ShareSheet(url: f.url)
            }
        } else {
            Text("This clip is gone.")
        }
    }

    @ViewBuilder
    private func media(_ clip: Clip) -> some View {
        if clip.kind == .video {
            VideoPlayer(player: pm.player).frame(height: 240)
        } else if let img = UIImage(contentsOfFile: clip.url.path) {
            Image(uiImage: img).resizable().scaledToFit()
        } else {
            Text("No preview for this photo format.").foregroundStyle(.secondary).padding()
        }
    }

    @ViewBuilder
    private func videoControls(_ clip: Clip) -> some View {
        Section("Marks") {
            HStack {
                Button("Bookmark") {
                    let n = clip.marks.filter { $0.end == nil }.count + 1
                    catalog.update(id) { $0.marks.append(Mark(t: pm.time, label: "Bookmark \(n)")) }
                }
                Button("In") { inT = pm.time }
                Button("Out") { outT = pm.time }
                Spacer()
                Text(clock(pm.time)).monospacedDigit().foregroundStyle(.secondary)
            }
            .buttonStyle(.bordered)

            if inT != nil || outT != nil {
                HStack {
                    Text("Range \(inT.map(clock) ?? "start") to \(outT.map(clock) ?? "end")").font(.footnote)
                    Spacer()
                    Button("Save range") {
                        let s = inT ?? 0, e = outT ?? pm.duration
                        catalog.update(id) { $0.marks.append(Mark(t: s, label: "Range", end: e)) }
                    }.buttonStyle(.bordered)
                    Button(exporting ? "Exporting…" : "Export") { export(clip) }
                        .buttonStyle(.borderedProminent).disabled(exporting)
                }
            }

            ForEach(marksList(clip)) { m in
                Button {
                    pm.seek(m.t); pm.player.play()
                } label: {
                    HStack {
                        Image(systemName: m.label == "HiLight" ? "tag.fill" : (m.end == nil ? "bookmark.fill" : "scissors"))
                            .foregroundStyle(m.label == "HiLight" ? Color.orange : Color.accentColor)
                        Text(m.label)
                        Spacer()
                        Text(m.end == nil ? clock(m.t) : "\(clock(m.t)) to \(clock(m.end ?? m.t))")
                            .foregroundStyle(.secondary).monospacedDigit()
                    }
                }
                .tint(.primary)
                .swipeActions {
                    if m.label != "HiLight" {
                        Button("Delete", role: .destructive) { catalog.update(id) { c in c.marks.removeAll { $0.id == m.id } } }
                    }
                }
            }
        }
    }

    private func marksList(_ clip: Clip) -> [Mark] {
        let hi = clip.hilights.map { Mark(id: UUID(), t: $0, label: "HiLight") }
        return (hi + clip.marks).sorted { $0.t < $1.t }
    }

    private func saveTags() {
        let tags = tagText.split(separator: ",").map { $0.trimmingCharacters(in: .whitespaces) }.filter { !$0.isEmpty }
        catalog.update(id) { $0.tags = tags }
    }

    /// Cuts the range without re-encoding.
    private func export(_ clip: Clip) {
        exporting = true
        problem = nil
        let asset = AVURLAsset(url: clip.url)
        let start = CMTime(seconds: inT ?? 0, preferredTimescale: 600)
        let end = CMTime(seconds: outT ?? (pm.duration > 0 ? pm.duration : 0), preferredTimescale: 600)
        guard let session = AVAssetExportSession(asset: asset, presetName: AVAssetExportPresetPassthrough) else {
            problem = "This video can't be cut here."
            exporting = false
            return
        }
        let base = (clip.name as NSString).deletingPathExtension
        let out = FileManager.default.temporaryDirectory.appendingPathComponent("\(base)_cut.mov")
        try? FileManager.default.removeItem(at: out)
        session.outputURL = out
        session.outputFileType = .mov
        session.timeRange = CMTimeRange(start: start, end: end)
        session.exportAsynchronously {
            DispatchQueue.main.async {
                exporting = false
                if session.status == .completed {
                    exported = out
                } else {
                    problem = "Export failed: \(session.error?.localizedDescription ?? "unknown error")"
                }
            }
        }
    }
}

struct ExportedFile: Identifiable {
    let url: URL
    var id: String { url.path }
}
