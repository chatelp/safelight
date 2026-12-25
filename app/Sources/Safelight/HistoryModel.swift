import AppKit
import Observation
import SafelightCore

/// The History page: what AI clients did in the catalog, as work sessions, read from the
/// hub, which keeps it on disk for 90 days. Works while Lightroom is closed. Refreshed
/// with the window.
@MainActor
@Observable
final class HistoryModel {
    var filter: HistoryFilter = .changes {
        didSet { if filter != oldValue { restart() } }
    }
    /// The AI client shown, nil for all of them.
    var client: String? {
        didSet { if client != oldValue { restart() } }
    }
    /// The day shown ("2026-12-25"), nil for all of them.
    var day: String? {
        didSet { if day != oldValue { restart() } }
    }
    private(set) var sessions: [HistorySession] = []
    private(set) var days: [HistoryDay] = []
    private(set) var clients: [String] = []
    private(set) var next: String?
    private(set) var keepDays = 90
    private(set) var loaded = false
    /// The hub does not know work sessions: it runs an older version.
    private(set) var hubTooOld = false
    private(set) var details: [String: HistoryDetail] = [:]
    private(set) var previews: [String: NSImage] = [:]
    /// The sessions ("session-…"), steps ("step-…") and entries that are open. A session
    /// and its first step have the id of their first entry.
    var expanded: Set<String> = []

    private let api = HubAPI()
    private let store = PreviewStore()
    private let sample: Bool
    private let connected: @MainActor () -> Bool
    private var generation = 0
    private var asked: Set<String> = []  // previews being asked from Lightroom
    private var visible: Set<String> = []  // sessions on screen
    private var wasConnected = false

    init(sample: Bool, connected: @escaping @MainActor () -> Bool) {
        self.sample = sample
        self.connected = connected
        if sample { fillSample() }
    }

    func shown(_ search: String) -> [HistorySession] {
        sessions.filter { $0.matches(search) }
    }

    /// The changes among the sessions read, newest first (the popover's sample).
    var changes: [HistoryEntry] {
        sessions.flatMap(\.steps).flatMap { $0.entries ?? [] }.filter { $0.kind != "read" }
    }

    /// An entry with more to show when opened: values, photos, an approval, an error.
    func opens(_ entry: HistoryEntry) -> Bool {
        entry.hasValues == true || !HistoryText.notes(entry).isEmpty
    }

    // MARK: Reading

    /// Reads the newest sessions again, keeping the older pages already shown.
    func refresh() async {
        guard !sample else { return }
        let asked = generation
        let page: HistorySessionsPage
        do {
            page = try await api.historySessions(filter, client: client, day: day)
        } catch {
            // An older hub takes "sessions" for the id of an entry it does not have.
            if asked == generation, case HubAPIError.rejected(404, _) = error { hubTooOld = true }
            return
        }
        guard asked == generation else { return }  // the filter changed meanwhile
        hubTooOld = false
        if clients != page.clients { clients = page.clients }
        if days != page.days { days = page.days }
        keepDays = page.keepDays ?? keepDays
        loaded = true
        var fresh = page.sessions
        // Older pages read with Load More stay below the newest one.
        if let last = page.sessions.last, let index = sessions.firstIndex(where: { $0.id == last.id }),
           index + 1 < sessions.count {
            fresh += sessions[(index + 1)...]
        } else {
            next = page.next
        }
        if fresh != sessions { sessions = fresh }
        // Lightroom is back: the cards on screen can get the photos they lack.
        let isConnected = connected()
        if isConnected, !wasConnected {
            for session in sessions where visible.contains(session.id) { loadPreviews(session.photosIds) }
        }
        wasConnected = isConnected
    }

    func loadMore() {
        guard let next, !sample else { return }
        let asked = generation
        Task {
            guard let page = try? await api.historySessions(filter, client: client, day: day, before: next),
                  asked == generation, self.next == next
            else { return }
            let known = Set(sessions.map(\.id))
            sessions += page.sessions.filter { !known.contains($0.id) }
            self.next = page.next
        }
    }

    private func restart() {
        guard !sample else { return }
        generation += 1
        sessions = []
        next = nil
        loaded = false
        expanded = []
        Task { await refresh() }
    }

    // MARK: Opening an entry

    func appeared(_ session: HistorySession) {
        visible.insert(session.id)
        loadPreviews(session.photosIds)
    }

    func disappeared(_ session: HistorySession) { visible.remove(session.id) }

    func isOpen(_ id: String) -> Bool { expanded.contains(id) }

    func toggle(_ id: String) {
        if expanded.remove(id) == nil { expanded.insert(id) }
    }

    func toggle(_ entry: HistoryEntry) {
        toggle(entry.id)
        if isOpen(entry.id) { load(entry) }
    }

    private func load(_ entry: HistoryEntry) {
        guard entry.hasValues == true, details[entry.id] == nil, !sample else {
            if let detail = details[entry.id] { loadPreviews(detail) }
            return
        }
        Task {
            guard let detail = try? await api.historyEntry(entry.id) else { return }
            details[entry.id] = detail
            loadPreviews(detail)
        }
    }

    static let stripSize = 8

    private func loadPreviews(_ detail: HistoryDetail) {
        loadPreviews(detail.photosIds ?? [])
    }

    /// The first photos of a list: the previews kept on disk, else asked from Lightroom.
    func loadPreviews(_ photos: [String]) {
        var missing: [String] = []
        for uuid in photos.prefix(Self.stripSize) where previews[uuid] == nil && !asked.contains(uuid) {
            if let data = store.load(uuid), let image = NSImage(data: data) {
                previews[uuid] = image
            } else if connected() {
                asked.insert(uuid)
                missing.append(uuid)
            }
        }
        guard !missing.isEmpty, !sample else { return }
        Task {
            for uuid in missing {
                defer { asked.remove(uuid) }  // one that failed is asked again later
                guard connected() else { continue }
                if let response = try? await api.preview(uuid, size: LibraryModel.previewSize),
                   let data = response.result?.jpeg, let image = NSImage(data: data) {
                    store.save(data, for: uuid)
                    previews[uuid] = image
                }
            }
        }
    }

    // MARK: Sample data (--sample-window)

    private func fillSample() {
        let now = Date()
        func time(_ minutes: Double) -> String {
            ISO8601DateFormatter().string(from: now.addingTimeInterval(-minutes * 60))
        }
        let entries = [
            HistoryEntry(id: "s1", time: time(4), kind: "change", state: "succeeded", client: HubAPI.clientName,
                         command: "metadata.set", title: "Validated", photos: 3, hasValues: true),
            HistoryEntry(id: "s2", time: time(11), kind: "change", state: "succeeded", client: "claude-ai",
                         command: "develop.apply", title: "Straighten", photos: 6,
                         outcome: .init(requested: 6, updated: 5, failures: 1, validated: 1), hasValues: true),
            HistoryEntry(id: "s3", time: time(12), kind: "change", state: "succeeded", client: "claude-ai",
                         command: "develop.apply", title: "Set Exposure and Highlights", photos: 312,
                         approval: .init(by: "app", decision: "approved",
                                         reason: "This change affects 312 photos, more than the limit of 50.", affected: 312),
                         hasValues: true),
            HistoryEntry(id: "s4", time: time(13), kind: "read", state: "succeeded", client: "claude-ai",
                         command: "develop.get", title: "Read Develop settings", photos: 312),
            HistoryEntry(id: "s5", time: time(34), kind: "change", state: "failed", client: "claude-code",
                         command: "export.photos", title: "Exported photos", photos: 40,
                         error: .init(code: "LIGHTROOM_DISCONNECTED",
                                      message: "Lightroom disconnected while running 'export.photos'. It may or may not have completed.")),
            HistoryEntry(id: "s6", time: time(62), kind: "declined", state: "declined", client: "claude-ai",
                         command: "develop.reset", title: "Reset Develop settings", photos: 120,
                         approval: .init(by: "app", decision: "declined", reason: nil, affected: 120)),
            HistoryEntry(id: "s7", time: time(60 * 24), kind: "change", state: "succeeded", client: "claude-ai",
                         command: "keywords.add", title: "Added the keyword “Biennale 2026”", photos: 88, hasValues: true),
        ]
        clients = ["claude-ai", "claude-code", HubAPI.clientName]
        loaded = true
        func step(_ index: Int, count: Int = 1, looks: Int = 0) -> HistorySession.Step {
            let entry = entries[index]
            return .init(id: entry.id, kind: entry.kind, start: entry.time, end: entry.time, count: count,
                         looks: looks, entries: [entry])
        }
        func highlight(_ index: Int, count: Int = 1) -> HistorySession.Highlight {
            let entry = entries[index]
            return .init(kind: entry.kind, state: entry.state, title: entry.title, command: entry.command,
                         count: count, photos: entry.photos)
        }
        let looks = [
            HistoryLook(title: "Looked at a preview", command: "photos.preview", count: 312),
            HistoryLook(title: "Read Develop settings", command: "develop.get", count: 24),
            HistoryLook(title: "Searched the catalog", command: "photos.search", count: 3),
        ]
        let valid = (0..<8).map { "sample-valid-\($0)" }
        func bars(_ looks: [Int], changes: Set<Int> = [], failed: Set<Int> = []) -> [HistoryCounts] {
            looks.enumerated().map { index, count in
                HistoryCounts(looks: count, changes: changes.contains(index) ? 1 : 0, failed: failed.contains(index) ? 1 : 0)
            }
        }
        sessions = [
            HistorySession(id: "w1", client: HubAPI.clientName, start: time(4), end: time(4),
                           counts: .init(changes: 1), highlights: [highlight(0)],
                           photosIds: Array(valid.prefix(3)), bars: bars([0], changes: [0]), steps: [step(0)]),
            HistorySession(id: "s2", client: "claude-ai", start: time(62), end: time(2),
                           counts: .init(looks: 339, changes: 2, declined: 1), looked: looks,
                           highlights: [highlight(2), highlight(1), highlight(5)],
                           photosIds: valid,
                           bars: bars([2, 9, 14, 22, 18, 6, 0, 3, 12, 25, 31, 28, 24, 12, 8, 4, 9, 16, 22, 20, 14, 9, 11, 13, 7, 0, 0, 2, 4, 4],
                                      changes: [25, 26]),
                           steps: [step(1), step(2), .init(id: "look", kind: "look", start: time(58), end: time(13),
                                                           count: 339, looked: looks, photosIds: Array(valid.prefix(6))), step(5)]),
            HistorySession(id: "w3", client: "claude-code", start: time(38), end: time(34),
                           counts: .init(looks: 6, failed: 1),
                           looked: [HistoryLook(title: "Read photo details", command: "photos.get", count: 6)],
                           highlights: [highlight(4)], bars: bars([3, 2, 1, 0], failed: [3]), steps: [step(4)]),
            HistorySession(id: "w4", client: "claude-ai", start: time(60 * 24 + 9), end: time(60 * 24),
                           counts: .init(looks: 88, changes: 1),
                           looked: [HistoryLook(title: "Looked at a preview", command: "photos.preview", count: 88)],
                           highlights: [highlight(6)], photosIds: (0..<5).map { "sample-\($0)" },
                           bars: bars([12, 20, 18, 9, 11, 8, 6, 4, 0], changes: [8]), steps: [step(6)]),
        ]
        days = (0..<60).compactMap { back in
            guard back % 7 < 4, back % 5 != 2 else { return nil }
            let date = HistoryDay.gregorian.date(byAdding: .day, value: -back, to: now) ?? now
            return HistoryDay(date: HistoryDay.key(date), counts: .init(
                looks: (back * 137) % 900 + 3, changes: back % 3 == 1 ? 0 : (back * 7) % 23 + 1, failed: back % 11 == 0 ? 1 : 0))
        }
        func value(_ key: String, _ label: String, _ before: String, _ after: String) -> HistoryDetail.Value {
            .init(key: key, label: label, before: before, after: after)
        }
        details = [
            "s1": .init(id: "s1", photosIds: ["sample-valid-1", "sample-valid-2", "sample-valid-3"],
                        groups: [.init(count: 3, photos: [], values: [value("validated", "Validated", "No", "Yes")])]),
            "s2": .init(id: "s2", photosIds: (0..<5).map { "sample-\($0)" }, groups: [
                .init(count: 1, photos: ["sample-0"], values: [
                    value("PerspectiveVertical", "Vertical", "0", "+3.2"), value("PerspectiveRotate", "Rotate", "0.0", "−0.8"),
                    value("PerspectiveScale", "Scale", "100", "96"),
                ]),
                .init(count: 1, photos: ["sample-1"], values: [
                    value("PerspectiveVertical", "Vertical", "0", "+6.8"), value("PerspectiveScale", "Scale", "100", "91"),
                ]),
            ], fileNames: ["sample-0": "_DSC8379-HDR.dng", "sample-1": "_DSC8381-HDR.dng"]),
            "s3": .init(id: "s3", photosIds: (0..<8).map { "sample-valid-\($0)" }, groups: [
                .init(count: 290, photos: [], values: [
                    value("Exposure2012", "Exposure", "0.00", "+0.30"), value("Highlights2012", "Highlights", "0", "−20"),
                ]),
                .init(count: 22, photos: [], values: [
                    value("Exposure2012", "Exposure", "+0.15", "+0.45"), value("Highlights2012", "Highlights", "−10", "−30"),
                ]),
            ]),
            "s7": .init(id: "s7", photosIds: [], groups: []),
        ]
        expanded = ["session-s2", "s3"]
        let samples = ["sample-0", "sample-1", "sample-2", "sample-3", "sample-4"]
            + (0..<8).map { "sample-valid-\($0)" }
        for (index, uuid) in samples.enumerated() {
            previews[uuid] = LibraryModel.samplePreview(index)
        }
    }
}
