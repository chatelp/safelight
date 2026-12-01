import AppKit
import Observation
import SafelightCore

/// The History page: what AI clients did in the catalog, read from the hub, which keeps
/// it on disk for 90 days. Works while Lightroom is closed. Refreshed with the window.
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
    private(set) var entries: [HistoryEntry] = []
    private(set) var clients: [String] = []
    private(set) var next: String?
    private(set) var keepDays = 90
    private(set) var loaded = false
    private(set) var details: [String: HistoryDetail] = [:]
    private(set) var previews: [String: NSImage] = [:]
    var expanded: Set<String> = []

    private let api = HubAPI()
    private let store = PreviewStore()
    private let sample: Bool
    private let connected: @MainActor () -> Bool
    private var generation = 0

    init(sample: Bool, connected: @escaping @MainActor () -> Bool) {
        self.sample = sample
        self.connected = connected
        if sample { fillSample() }
    }

    /// The entries whose title or client contain the search text.
    func shown(_ search: String) -> [HistoryEntry] {
        let query = search.trimmingCharacters(in: .whitespaces)
        guard !query.isEmpty else { return entries }
        return entries.filter {
            $0.title.localizedCaseInsensitiveContains(query)
                || HistoryText.client($0.client).localizedCaseInsensitiveContains(query)
        }
    }

    /// An entry with more to show when opened: values, photos, an approval, an error.
    func opens(_ entry: HistoryEntry) -> Bool {
        entry.hasValues == true || !HistoryText.notes(entry).isEmpty
    }

    // MARK: Reading

    /// Reads the newest entries again, keeping the older pages already shown.
    func refresh() async {
        guard !sample else { return }
        let asked = generation
        guard let page = try? await api.history(filter, client: client) else { return }
        guard asked == generation else { return }  // the filter changed meanwhile
        clients = page.clients
        keepDays = page.keepDays ?? keepDays
        loaded = true
        // Older pages read with Load More stay below the newest one.
        if let last = page.entries.last, let index = entries.firstIndex(where: { $0.id == last.id }),
           index + 1 < entries.count {
            entries = page.entries + entries[(index + 1)...]
        } else {
            entries = page.entries
            next = page.next
        }
    }

    func loadMore() {
        guard let next, !sample else { return }
        let asked = generation
        Task {
            guard let page = try? await api.history(filter, client: client, before: next),
                  asked == generation, self.next == next
            else { return }
            let known = Set(entries.map(\.id))
            entries += page.entries.filter { !known.contains($0.id) }
            self.next = page.next
        }
    }

    private func restart() {
        generation += 1
        entries = []
        next = nil
        loaded = false
        expanded = []
        Task { await refresh() }
    }

    // MARK: Opening an entry

    func toggle(_ entry: HistoryEntry) {
        if expanded.contains(entry.id) {
            expanded.remove(entry.id)
        } else {
            expanded.insert(entry.id)
            load(entry)
        }
    }

    func binding(_ entry: HistoryEntry) -> Bool {
        expanded.contains(entry.id)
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

    /// The first photos of an entry: the previews kept on disk, else asked from Lightroom.
    private func loadPreviews(_ detail: HistoryDetail) {
        let ids = Array((detail.photosIds ?? []).prefix(Self.stripSize))
        var missing: [String] = []
        for uuid in ids where previews[uuid] == nil {
            if let data = store.load(uuid), let image = NSImage(data: data) {
                previews[uuid] = image
            } else {
                missing.append(uuid)
            }
        }
        guard !missing.isEmpty, connected(), !sample else { return }
        Task {
            for uuid in missing {
                guard connected() else { return }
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
        entries = [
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
        expanded = ["s3"]
        let samples = ["sample-0", "sample-1", "sample-2", "sample-3", "sample-4"]
            + (0..<8).map { "sample-valid-\($0)" }
        for (index, uuid) in samples.enumerated() {
            previews[uuid] = LibraryModel.samplePreview(index)
        }
    }
}
