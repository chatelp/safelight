import Foundation

/// One entry of Safelight's History (`GET /v1/history`): a command an AI client or the
/// user ran, a change the user declined, or one Safelight made on its own.
public struct HistoryEntry: Decodable, Sendable, Equatable, Identifiable {
    public struct Failure: Decodable, Sendable, Equatable {
        public var code: String?
        public var message: String?

        public init(code: String?, message: String?) {
            self.code = code
            self.message = message
        }
    }

    /// How the user answered a change above their limit.
    public struct Approval: Decodable, Sendable, Equatable {
        public var by: String?  // "app" (in Safelight) or "client" (in the AI client)
        public var decision: String?  // approved or declined
        public var reason: String?
        public var affected: Int?

        public init(by: String?, decision: String?, reason: String?, affected: Int?) {
            self.by = by
            self.decision = decision
            self.reason = reason
            self.affected = affected
        }
    }

    public struct Outcome: Decodable, Sendable, Equatable {
        public var requested: Int?
        public var updated: Int?
        public var failures: Int?
        public var missing: Int?
        public var validated: Int?

        public init(requested: Int? = nil, updated: Int? = nil, failures: Int? = nil,
                    missing: Int? = nil, validated: Int? = nil) {
            self.requested = requested
            self.updated = updated
            self.failures = failures
            self.missing = missing
            self.validated = validated
        }
    }

    public var id: String
    public var time: String
    public var kind: String  // change, read, declined, safelight
    public var state: String  // succeeded, failed, cancelled, declined
    public var client: String?
    public var command: String?
    public var title: String
    public var photos: Int?
    public var error: Failure?
    public var approval: Approval?
    public var outcome: Outcome?
    public var hasValues: Bool?
    /// Photos whose values were not kept (past the plugin's limit of 1,000 photos).
    public var valuesMissing: Int?

    public var date: Date? { Self.parse(time) }

    public var failed: Bool { state == "failed" || state == "cancelled" }

    static func parse(_ text: String) -> Date? {
        let formatter = ISO8601DateFormatter()
        formatter.formatOptions = [.withInternetDateTime]
        return formatter.date(from: text)
    }

    public init(
        id: String, time: String, kind: String, state: String, client: String? = nil,
        command: String? = nil, title: String, photos: Int? = nil, error: Failure? = nil,
        approval: Approval? = nil, outcome: Outcome? = nil, hasValues: Bool? = nil
    ) {
        self.id = id
        self.time = time
        self.kind = kind
        self.state = state
        self.client = client
        self.command = command
        self.title = title
        self.photos = photos
        self.error = error
        self.approval = approval
        self.outcome = outcome
        self.hasValues = hasValues
    }
}

public struct HistoryPage: Decodable, Sendable, Equatable {
    public var entries: [HistoryEntry]
    public var next: String?
    public var clients: [String]
    public var keepDays: Int?
}

/// An entry opened: its photos and the values before and after, grouped.
public struct HistoryDetail: Decodable, Sendable, Equatable {
    public struct Value: Decodable, Sendable, Equatable, Hashable {
        public var key: String
        public var label: String
        public var before: String
        public var after: String

        public init(key: String, label: String, before: String, after: String) {
            self.key = key
            self.label = label
            self.before = before
            self.after = after
        }
    }

    /// Photos whose values changed the same way.
    public struct Group: Decodable, Sendable, Equatable {
        public var count: Int
        public var photos: [String]
        public var values: [Value]

        public init(count: Int, photos: [String], values: [Value]) {
            self.count = count
            self.photos = photos
            self.values = values
        }
    }

    public var id: String
    public var photosIds: [String]?
    public var groups: [Group]?
    public var fileNames: [String: String]?

    public init(id: String, photosIds: [String]? = nil, groups: [Group]? = nil, fileNames: [String: String]? = nil) {
        self.id = id
        self.photosIds = photosIds
        self.groups = groups
        self.fileNames = fileNames
    }
}

/// What the History page shows: changes only, everything (reads too), or failures.
public enum HistoryFilter: String, CaseIterable, Sendable, Identifiable {
    case changes
    case all
    case failed

    public var id: String { rawValue }

    public var title: String {
        switch self {
        case .changes: "Changes"
        case .all: "Everything"
        case .failed: "Failed"
        }
    }
}

extension HubAPI {
    public func history(_ filter: HistoryFilter, client: String?, before: String? = nil) async throws -> HistoryPage {
        var items = [URLQueryItem(name: "show", value: filter.rawValue)]
        if let client { items.append(URLQueryItem(name: "client", value: client)) }
        if let before { items.append(URLQueryItem(name: "before", value: before)) }
        var components = URLComponents()
        components.path = "/v1/history"
        components.queryItems = items
        return try Self.decoder.decode(HistoryPage.self, from: try await request("GET", components.string ?? "/v1/history"))
    }

    public func historyEntry(_ id: String) async throws -> HistoryDetail {
        let path = "/v1/history/" + (id.addingPercentEncoding(withAllowedCharacters: .urlPathAllowed) ?? id)
        return try Self.decoder.decode(HistoryDetail.self, from: try await request("GET", path))
    }
}

/// Plain words for History, following docs/DESIGN.md.
public enum HistoryText {
    /// "You" for what the user did in Safelight, the product name for an AI client.
    public static func client(_ raw: String?) -> String {
        if raw == HubAPI.clientName { return "You" }
        return ActivityText.clientName(raw) ?? "Unknown"
    }

    public static func photos(_ count: Int?) -> String {
        guard let count else { return "" }
        return count == 1 ? "1 photo" : "\(count) photos"
    }

    /// "Today", "Yesterday", or the date.
    public static func day(_ date: Date?, now: Date = Date(), calendar: Calendar = .current) -> String {
        guard let date else { return "Earlier" }
        if calendar.isDate(date, inSameDayAs: now) { return "Today" }
        if let yesterday = calendar.date(byAdding: .day, value: -1, to: now),
           calendar.isDate(date, inSameDayAs: yesterday) { return "Yesterday" }
        return date.formatted(.dateTime.weekday(.wide).day().month(.wide))
    }

    /// The sentences shown when an entry is opened, before its values.
    public static func notes(_ entry: HistoryEntry) -> [String] {
        var out: [String] = []
        if let approval = entry.approval {
            let reason = approval.reason.map { " " + $0 } ?? ""
            if approval.decision == "declined" {
                out.append("You declined it in Safelight. Nothing was changed.")
            } else if approval.by == "app" {
                out.append("You approved it in Safelight.\(reason)")
            } else {
                out.append("You approved it in \(client(entry.client)).\(reason)")
            }
        }
        if entry.kind == "safelight" {
            out.append("Safelight did this on its own, after you validated these photos.")
        }
        if let error = entry.error {
            let message = error.message ?? error.code.map(ActivityText.readableError) ?? "It failed."
            out.append(entry.state == "cancelled" ? "Stopped: \(message)" : message)
        }
        if let outcome = entry.outcome {
            var parts: [String] = []
            if let updated = outcome.updated, let requested = outcome.requested, updated != requested {
                parts.append("\(updated) of \(requested) photos changed")
            }
            if let validated = outcome.validated {
                parts.append("\(photos(validated)) left alone: you validated \(validated == 1 ? "it" : "them")")
            }
            if let missing = outcome.missing { parts.append("\(photos(missing)) not found") }
            if let failures = outcome.failures, failures > (outcome.validated ?? 0) {
                parts.append("\(photos(failures - (outcome.validated ?? 0))) failed")
            }
            if !parts.isEmpty { out.append(parts.joined(separator: " · ")) }
        }
        if let missing = entry.valuesMissing, missing > 0 {
            out.append("Values before and after are kept for the first 1,000 photos, not for the other \(missing).")
        }
        return out
    }
}
