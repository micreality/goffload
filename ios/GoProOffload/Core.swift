// SPDX-License-Identifier: MIT
// Copyright (c) 2026 micreality

import Foundation
import CryptoKit
import UIKit
import LocalAuthentication

// MARK: - Basic types

enum Kind: String, Codable {
    case video, photo, other
}

enum Pref {
    static let sort = "sort"
    static let verify = "verify"
    static let askAuth = "askAuth"
    static let host = "cameraHost"
    static let keepAwake = "keepAwake"
    static let backupBookmark = "backupBookmark"
}

enum SortMode: String, CaseIterable, Identifiable {
    case newest = "Newest first"
    case oldest = "Oldest first"
    case name = "Name"
    case size = "Biggest first"
    case type = "Videos first"
    var id: String { rawValue }
}

enum Paths {
    static let documents = FileManager.default.urls(for: .documentDirectory, in: .userDomainMask)[0]
    static var catalogFile: URL {
        let dir = FileManager.default.urls(for: .applicationSupportDirectory, in: .userDomainMask)[0]
        try? FileManager.default.createDirectory(at: dir, withIntermediateDirectories: true)
        return dir.appendingPathComponent("catalog.json")
    }
}

func prettySize(_ bytes: Int64) -> String {
    ByteCountFormatter.string(fromByteCount: bytes, countStyle: .file)
}

func dayString(_ d: Date) -> String {
    let f = DateFormatter()
    f.locale = Locale(identifier: "en_US_POSIX")
    f.dateFormat = "yyyy-MM-dd"
    return f.string(from: d)
}

func clock(_ t: Double) -> String {
    let s = Int(max(0, t))
    let h = s / 3600, m = (s % 3600) / 60, sec = s % 60
    return h > 0 ? String(format: "%d:%02d:%02d", h, m, sec) : String(format: "%d:%02d", m, sec)
}

// MARK: - GoPro file names

enum GoProNames {
    static let video: Set<String> = ["mp4", "360", "mov"]
    static let photo: Set<String> = ["jpg", "jpeg", "gpr", "heic", "dng"]

    static func kind(_ name: String) -> Kind {
        let ext = (name as NSString).pathExtension.lowercased()
        if video.contains(ext) { return .video }
        if photo.contains(ext) { return .photo }
        return .other
    }

    /// GX010001 and GX020001 are chapters of one recording (key GX0001).
    static func recordingKey(_ name: String) -> String {
        let stem = ((name as NSString).deletingPathExtension).uppercased()
        let chars = Array(stem)
        if chars.count == 8, chars[0] == "G", "HXOPL".contains(chars[1]),
           chars[2...7].allSatisfy({ $0.isNumber }) {
            return String(chars[0...1]) + String(chars[4...7])
        }
        return stem
    }
}

// MARK: - Items found on a card or camera

struct SourceItem: Identifiable, Hashable {
    let id: String
    let name: String
    let size: Int64
    let date: Date
    let kind: Kind
    let url: URL?            // file on a card / folder
    let cameraPath: String?  // like 100GOPRO/GX010001.MP4

    var identity: String { "\(name)|\(size)" }
    var key: String { GoProNames.recordingKey(name) }
}

func sorted(_ items: [SourceItem], by mode: SortMode) -> [SourceItem] {
    switch mode {
    case .newest: return items.sorted { $0.date > $1.date }
    case .oldest: return items.sorted { $0.date < $1.date }
    case .name: return items.sorted { $0.name.localizedStandardCompare($1.name) == .orderedAscending }
    case .size: return items.sorted { $0.size > $1.size }
    case .type:
        return items.sorted {
            if $0.kind != $1.kind { return $0.kind == .video }
            return $0.date > $1.date
        }
    }
}

// MARK: - Library records

struct Mark: Codable, Identifiable, Hashable {
    var id = UUID()
    var t: Double
    var label: String
    var end: Double? = nil
}

struct Clip: Codable, Identifiable, Hashable {
    var id = UUID().uuidString
    var name: String
    var path: String            // relative to the Documents folder
    var size: Int64
    var date: Date
    var kind: Kind
    var shoot: String
    var identity: String
    var sha: String
    var verified: Bool
    var importedAt: Date
    var rating: Int = 0
    var tags: [String] = []
    var note: String = ""
    var marks: [Mark] = []
    var hilights: [Double] = []
    var backedUp: Date? = nil

    var url: URL { Paths.documents.appendingPathComponent(path) }
}

@MainActor
final class Catalog: ObservableObject {
    @Published var clips: [Clip] = []

    init() { load() }

    private func load() {
        guard let data = try? Data(contentsOf: Paths.catalogFile) else { return }
        let dec = JSONDecoder()
        if let c = try? dec.decode([Clip].self, from: data) { clips = c }
    }

    func save() {
        if let data = try? JSONEncoder().encode(clips) {
            try? data.write(to: Paths.catalogFile, options: .atomic)
        }
    }

    func add(_ c: Clip) {
        clips.append(c)
        save()
    }

    func clip(identity: String) -> Clip? {
        clips.first { $0.identity == identity }
    }

    func clip(id: String) -> Clip? {
        clips.first { $0.id == id }
    }

    func update(_ id: String, _ change: (inout Clip) -> Void) {
        guard let i = clips.firstIndex(where: { $0.id == id }) else { return }
        change(&clips[i])
        save()
    }

    func remove(_ id: String, deleteFile: Bool) {
        if deleteFile, let c = clip(id: id) { try? FileManager.default.removeItem(at: c.url) }
        clips.removeAll { $0.id == id }
        save()
    }

    var shoots: [String] {
        Array(Set(clips.map { $0.shoot })).sorted(by: >)
    }
}

// MARK: - HiLight tags (the camera's own time marks)

enum HiLight {
    private static func be32(_ a: [UInt8], _ o: Int) -> Int {
        Int(a[o]) << 24 | Int(a[o + 1]) << 16 | Int(a[o + 2]) << 8 | Int(a[o + 3])
    }

    /// Boxes inside a byte block: (type, payloadStart, payloadEnd)
    private static func boxes(_ b: [UInt8], _ start: Int, _ end: Int) -> [(String, Int, Int)] {
        var out: [(String, Int, Int)] = []
        var p = start
        while p + 8 <= end {
            var size = be32(b, p)
            let type = String(decoding: b[(p + 4)..<(p + 8)], as: UTF8.self)
            var header = 8
            if size == 1 {
                guard p + 16 <= end else { break }
                size = be32(b, p + 12)   // low 32 bits is plenty here
                header = 16
            } else if size == 0 {
                size = end - p
            }
            if size < header || p + size > end { break }
            out.append((type, p + header, p + size))
            p += size
        }
        return out
    }

    /// Seconds into the video for each HiLight tag. Any problem gives an empty list.
    static func read(_ url: URL) -> [Double] {
        guard let fh = try? FileHandle(forReadingFrom: url) else { return [] }
        defer { try? fh.close() }
        guard let endOff = try? fh.seekToEnd() else { return [] }
        let end = Int(endOff)
        var pos = 0
        while pos + 8 <= end {
            guard (try? fh.seek(toOffset: UInt64(pos))) != nil,
                  let head = try? fh.read(upToCount: 16), head.count >= 8 else { return [] }
            let h = [UInt8](head)
            var size = be32(h, 0)
            let type = String(decoding: h[4..<8], as: UTF8.self)
            var header = 8
            if size == 1 {
                guard h.count >= 16 else { return [] }
                let hi = be32(h, 8), lo = be32(h, 12)
                size = hi << 32 | lo
                header = 16
            } else if size == 0 {
                size = end - pos
            }
            if size < header { return [] }
            if type == "moov" {
                let payload = size - header
                if payload > 64 * 1024 * 1024 { return [] }
                guard (try? fh.seek(toOffset: UInt64(pos + header))) != nil,
                      let data = try? fh.read(upToCount: payload) else { return [] }
                return parse([UInt8](data))
            }
            pos += size
        }
        return []
    }

    static func parse(_ moov: [UInt8]) -> [Double] {
        for (t1, s1, e1) in boxes(moov, 0, moov.count) where t1 == "udta" {
            for (t2, s2, e2) in boxes(moov, s1, e1) where t2 == "HMMT" {
                guard e2 - s2 >= 4 else { return [] }
                let count = be32(moov, s2)
                let n = min(count, (e2 - s2 - 4) / 4)
                return (0..<n).map { Double(be32(moov, s2 + 4 + 4 * $0)) / 1000.0 }
            }
        }
        return []
    }
}

// MARK: - Hashing and copying

enum Files {
    static func sha256(of url: URL) throws -> String {
        let fh = try FileHandle(forReadingFrom: url)
        defer { try? fh.close() }
        var hasher = SHA256()
        while true {
            let chunk = try autoreleasepool { try fh.read(upToCount: 4 << 20) }
            guard let d = chunk, !d.isEmpty else { break }
            hasher.update(data: d)
        }
        return hex(hasher.finalize())
    }

    static func hex(_ digest: SHA256.Digest) -> String {
        digest.map { String(format: "%02x", $0) }.joined()
    }

    /// Copies through a .part file, hashing as it goes, then renames. Returns the SHA-256.
    static func copy(from src: URL, to dst: URL, progress: @escaping (Int64) -> Void) throws -> String {
        let fm = FileManager.default
        try fm.createDirectory(at: dst.deletingLastPathComponent(), withIntermediateDirectories: true)
        let part = dst.appendingPathExtension("part")
        try? fm.removeItem(at: part)
        fm.createFile(atPath: part.path, contents: nil)

        let digest: String = try { () throws -> String in
            let inH = try FileHandle(forReadingFrom: src)
            let outH = try FileHandle(forWritingTo: part)
            defer { try? inH.close(); try? outH.close() }
            var hasher = SHA256()
            while true {
                let chunk = try autoreleasepool { try inH.read(upToCount: 4 << 20) }
                guard let d = chunk, !d.isEmpty else { break }
                hasher.update(data: d)
                try outH.write(contentsOf: d)
                progress(Int64(d.count))
            }
            try outH.synchronize()
            return hex(hasher.finalize())
        }()
        try fm.moveItem(at: part, to: dst)
        return digest
    }
}

// MARK: - Face ID / passcode

enum AuthResult { case ok, denied, unavailable }

enum Auth {
    static func confirm(reason: String) async -> AuthResult {
        let ctx = LAContext()
        var err: NSError?
        guard ctx.canEvaluatePolicy(.deviceOwnerAuthentication, error: &err) else { return .unavailable }
        do {
            let ok = try await ctx.evaluatePolicy(.deviceOwnerAuthentication, localizedReason: reason)
            return ok ? .ok : .denied
        } catch {
            return .denied
        }
    }
}
