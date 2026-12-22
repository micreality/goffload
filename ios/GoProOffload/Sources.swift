// SPDX-License-Identifier: MIT
// Copyright (c) 2026 micreality

import Foundation
import UIKit
import AVFoundation
import ImageIO

// MARK: - A card or folder picked in the Files app

enum FolderSource {
    static func scan(_ root: URL) -> [SourceItem] {
        let fm = FileManager.default
        let keys: [URLResourceKey] = [.fileSizeKey, .creationDateKey, .contentModificationDateKey, .isRegularFileKey]
        guard let en = fm.enumerator(at: root, includingPropertiesForKeys: keys,
                                     options: [.skipsHiddenFiles, .skipsPackageDescendants]) else { return [] }
        var out: [SourceItem] = []
        while let obj = en.nextObject() {
            guard let u = obj as? URL else { continue }
            let kind = GoProNames.kind(u.lastPathComponent)
            if kind == .other { continue }
            guard let v = try? u.resourceValues(forKeys: Set(keys)), v.isRegularFile == true else { continue }
            let date = v.creationDate ?? v.contentModificationDate ?? Date()
            out.append(SourceItem(id: u.path, name: u.lastPathComponent, size: Int64(v.fileSize ?? 0),
                                  date: date, kind: kind, url: u, cameraPath: nil))
        }
        return out
    }
}

// MARK: - The camera over its own Wi-Fi (Open GoPro HTTP API)

struct CameraClient {
    var host: String

    var base: String { "http://\(host):8080" }

    func mediaURL(_ item: SourceItem) -> URL? {
        guard let p = item.cameraPath else { return nil }
        return URL(string: "\(base)/videos/DCIM/\(p)")
    }

    func thumbURL(_ item: SourceItem) -> URL? {
        guard let p = item.cameraPath else { return nil }
        return URL(string: "\(base)/gopro/media/thumbnail?path=\(p)")
    }

    private struct Flex: Decodable {
        let value: Double?
        init(from decoder: Decoder) throws {
            let c = try decoder.singleValueContainer()
            if let d = try? c.decode(Double.self) { value = d }
            else if let s = try? c.decode(String.self) { value = Double(s) }
            else { value = nil }
        }
    }
    private struct FileEntry: Decodable { let n: String; let cre: Flex?; let mod: Flex?; let s: Flex? }
    private struct Folder: Decodable { let d: String; let fs: [FileEntry] }
    private struct MediaList: Decodable { let media: [Folder] }

    func list() async throws -> [SourceItem] {
        guard let url = URL(string: "\(base)/gopro/media/list") else { return [] }
        var req = URLRequest(url: url)
        req.timeoutInterval = 8
        let (data, resp) = try await URLSession.shared.data(for: req)
        if let http = resp as? HTTPURLResponse, http.statusCode >= 400 {
            throw NSError(domain: "camera", code: http.statusCode,
                          userInfo: [NSLocalizedDescriptionKey: "Camera answered with error \(http.statusCode)."])
        }
        let list = try JSONDecoder().decode(MediaList.self, from: data)
        var out: [SourceItem] = []
        for folder in list.media {
            for f in folder.fs {
                let kind = GoProNames.kind(f.n)
                if kind == .other { continue }
                let t = f.cre?.value ?? f.mod?.value ?? 0
                out.append(SourceItem(id: "\(folder.d)/\(f.n)", name: f.n,
                                      size: Int64(f.s?.value ?? 0),
                                      date: Date(timeIntervalSince1970: t),
                                      kind: kind, url: nil, cameraPath: "\(folder.d)/\(f.n)"))
            }
        }
        return out
    }
}

// MARK: - Thumbnails

enum Thumbs {
    static let cache = NSCache<NSString, UIImage>()

    static func local(_ url: URL, kind: Kind) async -> UIImage? {
        if kind == .photo {
            return await Task.detached { () -> UIImage? in
                guard let src = CGImageSourceCreateWithURL(url as CFURL, nil) else { return nil }
                let opts: [CFString: Any] = [
                    kCGImageSourceCreateThumbnailFromImageAlways: true,
                    kCGImageSourceThumbnailMaxPixelSize: 400,
                    kCGImageSourceCreateThumbnailWithTransform: true,
                ]
                guard let cg = CGImageSourceCreateThumbnailAtIndex(src, 0, opts as CFDictionary) else { return nil }
                return UIImage(cgImage: cg)
            }.value
        }
        let asset = AVURLAsset(url: url)
        let gen = AVAssetImageGenerator(asset: asset)
        gen.appliesPreferredTrackTransform = true
        gen.maximumSize = CGSize(width: 400, height: 400)
        for secs in [1.0, 0.0] {
            if let r = try? await gen.image(at: CMTime(seconds: secs, preferredTimescale: 600)) {
                return UIImage(cgImage: r.image)
            }
        }
        return nil
    }

    static func camera(_ item: SourceItem, host: String) async -> UIImage? {
        guard let url = CameraClient(host: host).thumbURL(item) else { return nil }
        var req = URLRequest(url: url)
        req.timeoutInterval = 10
        guard let (data, _) = try? await URLSession.shared.data(for: req) else { return nil }
        return UIImage(data: data)
    }
}
