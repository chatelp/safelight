import Foundation

/// How much happened: things looked at, changes, failures, changes the user declined.
public struct HistoryCounts: Decodable, Sendable, Equatable {
    public var looks: Int
    public var changes: Int
    public var failed: Int
    public var declined: Int

    public init(looks: Int = 0, changes: Int = 0, failed: Int = 0, declined: Int = 0) {
        self.looks = looks
        self.changes = changes
        self.failed = failed
        self.declined = declined
    }

    public var total: Int { looks + changes + failed + declined }
}

/// Reads of one kind, counted: "Looked at a preview", 312 times.
public struct HistoryLook: Decodable, Sendable, Equatable {
    public var title: String
    public var command: String?
    public var count: Int

    public init(title: String, command: String?, count: Int) {
        self.title = title
        self.command = command
        self.count = count
    }
}

/// What one AI client (or the user) did in one sitting (`GET /v1/history/sessions`).
public struct HistorySession: Decodable, Sendable, Equatable, Identifiable {
    /// A change of the session, once however often it was made.
    public struct Highlight: Decodable, Sendable, Equatable {
        public var kind: String
        public var state: String
        public var title: String
        public var command: String?
        public var count: Int
        public var photos: Int?

        public init(kind: String = "change", state: String = "succeeded", title: String,
                    command: String?, count: Int = 1, photos: Int? = nil) {
            self.kind = kind
            self.state = state
            self.title = title
            self.command = command
            self.count = count
            self.photos = photos
        }

        public var failed: Bool { state == "failed" || state == "cancelled" }
    }

    /// Looks in a row, or the same change made one or more times.
    public struct Step: Decodable, Sendable, Equatable, Identifiable {
        public var id: String
        public var kind: String  // look, or the kind of its entries
        public var start: String
        public var end: String
        public var count: Int
        public var looked: [HistoryLook]?
        public var photosIds: [String]?
        /// Looks taken between the changes of this step.
        public var looks: Int?
        /// The changes, newest first (at most 50).
        public var entries: [HistoryEntry]?

        public init(id: String, kind: String, start: String, end: String, count: Int,
                    looked: [HistoryLook]? = nil, photosIds: [String]? = nil, looks: Int? = nil,
                    entries: [HistoryEntry]? = nil) {
            self.id = id
            self.kind = kind
            self.start = start
            self.end = end
            self.count = count
            self.looked = looked
            self.photosIds = photosIds
            self.looks = looks
            self.entries = entries
        }

        public var date: Date? { HistoryEntry.parse(start) }
    }

    public var id: String
    public var client: String?
    public var start: String
    public var end: String
    public var looks: Int
    public var changes: Int
    public var failed: Int
    public var declined: Int
    public var looked: [HistoryLook]
    public var highlights: [Highlight]
    public var highlightsMore: Int
    public var photosIds: [String]
    public var bars: [HistoryCounts]
    /// Newest first.
    public var steps: [Step]
    public var stepsMore: Int

    public init(id: String, client: String?, start: String, end: String, counts: HistoryCounts,
                looked: [HistoryLook] = [], highlights: [Highlight] = [], highlightsMore: Int = 0,
                photosIds: [String] = [], bars: [HistoryCounts] = [], steps: [Step] = [], stepsMore: Int = 0) {
        self.id = id
        self.client = client
        self.start = start
        self.end = end
        looks = counts.looks
        changes = counts.changes
        failed = counts.failed
        declined = counts.declined
        self.looked = looked
        self.highlights = highlights
        self.highlightsMore = highlightsMore
        self.photosIds = photosIds
        self.bars = bars
        self.steps = steps
        self.stepsMore = stepsMore
    }

    public var startDate: Date? { HistoryEntry.parse(start) }
    public var endDate: Date? { HistoryEntry.parse(end) }

    public func matches(_ search: String) -> Bool {
        let query = search.trimmingCharacters(in: .whitespaces)
        guard !query.isEmpty else { return true }
        let words = [HistoryText.client(client)] + looked.map(\.title) + highlights.map(\.title)
            + steps.flatMap { ($0.entries ?? []).map(\.title) }
        return words.contains { $0.localizedCaseInsensitiveContains(query) }
    }
}

/// How much happened on a day ("2026-12-25").
public struct HistoryDay: Decodable, Sendable, Equatable, Identifiable {
    public var date: String
    public var looks: Int
    public var changes: Int
    public var failed: Int
    public var declined: Int

    public var id: String { date }
    public var counts: HistoryCounts {
        HistoryCounts(looks: looks, changes: changes, failed: failed, declined: declined)
    }

    public init(date: String, counts: HistoryCounts) {
        self.date = date
        looks = counts.looks
        changes = counts.changes
        failed = counts.failed
        declined = counts.declined
    }

    /// The hub's days are Gregorian, whatever calendar the Mac shows.
    public static var gregorian: Calendar {
        var calendar = Calendar(identifier: .gregorian)
        calendar.timeZone = .current
        return calendar
    }

    /// Every day of the last `count`, oldest first, empty ones included.
    public static func calendar(
        _ days: [HistoryDay], last count: Int, now: Date = Date(), calendar: Calendar = gregorian
    ) -> [HistoryDay] {
        let known = Dictionary(days.map { ($0.date, $0) }, uniquingKeysWith: { first, _ in first })
        return (0..<max(count, 1)).reversed().compactMap { back in
            guard let date = calendar.date(byAdding: .day, value: -back, to: now) else { return nil }
            let key = key(date, calendar: calendar)
            return known[key] ?? HistoryDay(date: key, counts: HistoryCounts())
        }
    }

    public static func key(_ date: Date, calendar: Calendar = gregorian) -> String {
        let parts = calendar.dateComponents([.year, .month, .day], from: date)
        return String(format: "%04d-%02d-%02d", parts.year ?? 0, parts.month ?? 0, parts.day ?? 0)
    }

    public func day(calendar: Calendar = gregorian) -> Date? {
        let parts = date.split(separator: "-").compactMap { Int($0) }
        guard parts.count == 3 else { return nil }
        return calendar.date(from: DateComponents(year: parts[0], month: parts[1], day: parts[2]))
    }
}

public struct HistorySessionsPage: Decodable, Sendable, Equatable {
    public var sessions: [HistorySession]
    public var next: String?
    public var days: [HistoryDay]
    public var clients: [String]
    public var keepDays: Int?
}

extension HubAPI {
    public func historySessions(
        _ filter: HistoryFilter, client: String?, day: String?, before: String? = nil
    ) async throws -> HistorySessionsPage {
        var components = URLComponents()
        components.path = "/v1/history/sessions"
        components.queryItems = [URLQueryItem(name: "show", value: filter.rawValue)]
            + [("client", client), ("day", day), ("before", before)].compactMap { name, value in
                value.map { URLQueryItem(name: name, value: $0) }
            }
        return try Self.decoder.decode(
            HistorySessionsPage.self, from: try await request("GET", components.string ?? components.path)
        )
    }
}

extension HistoryText {
    /// "Looked at 312 previews, searched the catalog 12 times and read photo details".
    public static func looked(_ looks: [HistoryLook], most: Int = 3) -> String {
        var parts = looks.prefix(looks.count > most ? most - 1 : most).map { look in
            if look.command == "photos.preview" {
                return look.count == 1 ? "looked at 1 preview" : "looked at \(number(look.count)) previews"
            }
            let title = look.title.prefix(1).lowercased() + look.title.dropFirst()
            return look.count == 1 ? title : "\(title) \(number(look.count)) times"
        }
        let rest = looks.dropFirst(parts.count).reduce(0) { $0 + $1.count }
        if rest > 0 { parts.append("\(number(rest)) more \(rest == 1 ? "read" : "reads")") }
        guard let last = parts.last else { return "" }
        let sentence = parts.count == 1 ? last : parts.dropLast().joined(separator: ", ") + " and " + last
        return sentence.prefix(1).uppercased() + sentence.dropFirst()
    }

    /// "312 photos", or "8 times" for a change made again and again.
    public static func amount(photos: Int?, count: Int) -> String {
        count > 1 ? "\(number(count)) times" : photos.map { $0 == 1 ? "1 photo" : "\(number($0)) photos" } ?? ""
    }

    public static func number(_ value: Int) -> String {
        value.formatted(.number.locale(Locale(identifier: "en_US")))
    }

    /// "4 changes, 1,947 looks, 1 failed" for tooltips and VoiceOver.
    public static func counts(_ counts: HistoryCounts) -> String {
        var out: [String] = []
        if counts.changes > 0 { out.append(counts.changes == 1 ? "1 change" : "\(number(counts.changes)) changes") }
        if counts.looks > 0 { out.append(counts.looks == 1 ? "1 look" : "\(number(counts.looks)) looks") }
        if counts.failed > 0 { out.append("\(number(counts.failed)) failed") }
        if counts.declined > 0 { out.append("\(number(counts.declined)) declined") }
        return out.isEmpty ? "Nothing" : out.joined(separator: ", ")
    }

    /// "14 min", "2 h 5 min", or nothing under a minute.
    public static func duration(_ start: Date?, _ end: Date?) -> String {
        guard let start, let end else { return "" }
        let minutes = Int(end.timeIntervalSince(start) / 60)
        if minutes < 1 { return "" }
        if minutes < 60 { return "\(minutes) min" }
        return minutes % 60 == 0 ? "\(minutes / 60) h" : "\(minutes / 60) h \(minutes % 60) min"
    }

    /// The SF Symbol for a command, by what it touches.
    public static func symbol(_ command: String?) -> String {
        guard let command else { return "circle" }
        switch command {
        case "photos.preview", "photos.show": return "eye"
        case "photos.search": return "magnifyingglass"
        case "photos.rotate": return "rotate.right"
        case "photos.create_virtual_copies": return "plus.square.on.square"
        case "develop.auto_tone", "develop.auto_white_balance": return "wand.and.stars"
        case "develop.reset", "safelight.revert": return "arrow.uturn.backward"
        case "develop.copy": return "doc.on.doc"
        case "develop.apply_preset": return "camera.filters"
        default: break
        }
        switch command.split(separator: ".").first {
        case "develop": return "slider.horizontal.3"
        case "metadata": return "tag"
        case "keywords": return "number"
        case "collections": return "rectangle.stack"
        case "snapshots": return "camera"
        case "masks": return "circle.dashed"
        case "export": return "square.and.arrow.up"
        case "safelight": return "checklist"
        case "photos": return "photo"
        default: return "circle"
        }
    }
}
