import Foundation

/// The three lists of the main window, one per state of Safelight's fields in the catalog.
/// They follow the rules of Safelight's smart collections in Lightroom (plugin command
/// `safelight.photos`), so the window and Lightroom always show the same photos.
public enum PhotoState: String, CaseIterable, Codable, Sendable, Identifiable {
    case toCheck = "to_check"
    case byHand = "by_hand"
    case validated

    public var id: String { rawValue }

    /// The name the user gave the matching smart collection, or the default one.
    public func title(_ settings: HubSettings?) -> String {
        let names = settings?.collections ?? HubSettings.Collections()
        let name = switch self {
        case .toCheck: names.toCheck
        case .byHand: names.byHand
        case .validated: names.validated
        }
        let defaults = HubSettings.Collections()
        let fallback = switch self {
        case .toCheck: defaults.toCheck
        case .byHand: defaults.byHand
        case .validated: defaults.validated
        }
        let trimmed = name.trimmingCharacters(in: .whitespaces)
        return trimmed.isEmpty ? fallback : trimmed
    }

    /// The Lightroom color label photos in this state carry ("none": no label).
    public func label(_ settings: HubSettings?) -> String {
        let settings = settings ?? HubSettings()
        return switch self {
        case .toCheck: settings.changeLabel
        case .byHand: settings.byHandLabel
        case .validated: settings.validatedLabel
        }
    }
}

/// The kinds of change Safelight sorts its edits into (src/safelight/changes.py). The ones
/// listed in Settings (To Check) put a photo in To check; the catalog's fields name them
/// by `word`.
public enum ChangeKind: String, CaseIterable, Sendable, Identifiable {
    case geometry
    case whiteBalance = "white_balance"
    case exposure
    case profile
    case preset
    case masks
    case remove
    case tone
    case color
    case detail

    public var id: String { rawValue }

    /// The word in the catalog's To check and To edit by hand fields.
    public var word: String {
        switch self {
        case .geometry: "Geometry"
        case .whiteBalance: "White Balance"
        case .exposure: "Exposure"
        case .profile: "Profile"
        case .preset: "Preset"
        case .masks: "Masks"
        case .remove: "Remove"
        case .tone: "Tone"
        case .color: "Color"
        case .detail: "Detail"
        }
    }

    /// The name in Settings, To Check.
    public var title: String {
        switch self {
        case .profile: "Profile and black & white"
        case .remove: "Remove and healing"
        case .detail: "Detail and lens corrections"
        default: word
        }
    }

    /// What it covers, in Settings.
    public var detail: String? {
        switch self {
        case .geometry: "Upright, perspective, crop"
        case .remove: "Content Safelight took out of the photo"
        case .tone: "Contrast, highlights, shadows, whites, blacks"
        case .color: "Color mixer, color grading"
        case .detail: "Sharpening, noise reduction, lens profile"
        default: nil
        }
    }

    /// What the user does by hand for it, in the To edit by hand list.
    public var byHand: String {
        switch self {
        case .geometry: "Straighten"
        default: word
        }
    }

    public static let defaults = ["geometry", "white_balance", "exposure", "profile", "preset", "masks", "remove"]

    /// The kinds named in a catalog field ("Geometry, White Balance").
    public static func of(_ field: String?) -> [ChangeKind] {
        guard let field else { return [] }
        let named = Set(field.split(separator: ",").map { $0.trimmingCharacters(in: .whitespaces).lowercased() })
        return allCases.filter { named.contains($0.word.lowercased()) }
    }
}

/// A photo as the plugin describes it (`Photos.summaries`), with the fields the window uses.
public struct PhotoSummary: Codable, Sendable, Equatable, Identifiable {
    public var uuid: String
    public var fileName: String?
    public var label: String?
    public var geometryBy: String?
    public var validated: Bool?
    public var capturedAt: String?
    public var virtualCopy: Bool?
    public var copyName: String?
    /// Safelight's lists: the kinds of change to check, and the corrections to make by hand.
    public var toCheck: String?
    public var toEdit: String?

    public var id: String { uuid }

    public var kindsToCheck: [ChangeKind] { ChangeKind.of(toCheck) }
    public var kindsToEdit: [ChangeKind] { ChangeKind.of(toEdit) }

    /// The file name, with the copy name for a virtual copy.
    public var displayName: String {
        let file = fileName ?? uuid
        if virtualCopy == true, let copyName, !copyName.isEmpty {
            return "\(file) (\(copyName))"
        }
        return file
    }

    public init(
        uuid: String, fileName: String? = nil, label: String? = nil, geometryBy: String? = nil,
        validated: Bool? = nil, capturedAt: String? = nil, virtualCopy: Bool? = nil, copyName: String? = nil,
        toCheck: String? = nil, toEdit: String? = nil
    ) {
        self.uuid = uuid
        self.fileName = fileName
        self.label = label
        self.geometryBy = geometryBy
        self.validated = validated
        self.capturedAt = capturedAt
        self.virtualCopy = virtualCopy
        self.copyName = copyName
        self.toCheck = toCheck
        self.toEdit = toEdit
    }
}

/// What Safelight changed on a photo since the user last checked it (`GET /v1/changes/{id}`).
public struct PhotoChanges: Decodable, Sendable, Equatable {
    public var uuid: String
    public var kinds: [String]?
    public var preset: String?
    public var values: [HistoryDetail.Value]
    public var clients: [String]
    public var updated: String?
    public var canRevert: Bool
    public var cannotRevert: [String]?

    public init(uuid: String, kinds: [String]? = nil, preset: String? = nil, values: [HistoryDetail.Value] = [],
                clients: [String] = [], updated: String? = nil, canRevert: Bool = false, cannotRevert: [String]? = nil) {
        self.uuid = uuid
        self.kinds = kinds
        self.preset = preset
        self.values = values
        self.clients = clients
        self.updated = updated
        self.canRevert = canRevert
        self.cannotRevert = cannotRevert
    }
}

/// One page of a state's photos (`safelight.photos`).
public struct PhotoPage: Codable, Sendable, Equatable {
    public var total: Int
    public var offset: Int
    public var limit: Int
    public var photos: [PhotoSummary]

    public init(total: Int, offset: Int = 0, limit: Int = 500, photos: [PhotoSummary]) {
        self.total = total
        self.offset = offset
        self.limit = limit
        self.photos = photos
    }
}

/// A preview rendered by Lightroom (`photos.preview`): a base64 JPEG.
public struct PreviewImage: Decodable, Sendable {
    public var uuid: String
    public var data: String

    public var jpeg: Data? { Data(base64Encoded: data) }
}

/// What `metadata.set` reports.
public struct MetadataResult: Decodable, Sendable, Equatable {
    public struct Failure: Decodable, Sendable, Equatable {
        public var uuid: String?
        public var error: String?
    }

    public var requested: Int?
    public var updated: Int?
    public var failures: [Failure]?
    /// Revert: the photos put back, and per photo the settings the user changed since.
    public var reverted: [String]?
    public var kept: [String: [String]]?

    private enum CodingKeys: String, CodingKey { case requested, updated, failures, reverted, kept }

    public init(from decoder: Decoder) throws {
        let container = try decoder.container(keyedBy: CodingKeys.self)
        requested = try container.decodeIfPresent(Int.self, forKey: .requested)
        updated = try container.decodeIfPresent(Int.self, forKey: .updated)
        failures = try container.decodeIfPresent([Failure].self, forKey: .failures)
        reverted = try container.decodeIfPresent([String].self, forKey: .reverted)
        // The plugin's JSON writes an empty table as a list: nothing kept.
        kept = try? container.decodeIfPresent([String: [String]].self, forKey: .kept)
    }
}

/// What `photos.show` reports.
public struct ShowResult: Decodable, Sendable, Equatable {
    public var shown: Int
    public var source: String?
}

/// The hub's answer to `POST /v1/rpc`: a job, or a change waiting for approval.
public struct JobResponse<Result: Decodable & Sendable>: Decodable, Sendable {
    public struct Failure: Decodable, Sendable, Equatable {
        public var code: String
        public var message: String
    }

    /// A change above the user's limit: run it again with `token` once the user agreed.
    public struct Confirmation: Decodable, Sendable, Equatable {
        public var token: String
        public var affected: Int?
        public var summary: String?
        public var reason: String?
    }

    public var jobId: String?
    public var state: String
    public var result: Result?
    public var error: Failure?
    public var confirmation: Confirmation?

    public var succeeded: Bool { state == "succeeded" }
}

/// Parameters of the plugin commands the window runs (sent in snake_case).
public enum LibraryParams {
    public struct StatePage: Encodable, Sendable {
        public var state: PhotoState
        public var limit: Int
        public var offset: Int
    }

    public struct Preview: Encodable, Sendable {
        public var uuids: [String]
        public var size: Int
    }

    public struct Show: Encodable, Sendable {
        public var uuids: [String]
        public var state: PhotoState?
    }

    public struct Photos: Encodable, Sendable {
        public var uuids: [String]
    }

    public struct State: Encodable, Sendable {
        public var uuids: [String]
        public var action: String
    }

    public struct Validate: Encodable, Sendable {
        public struct Fields: Encodable, Sendable { public var validated: Bool }
        public var uuids: [String]
        public var fields: Fields
    }

}

private struct RPCBody<Params: Encodable & Sendable>: Encodable, Sendable {
    var command: String
    var params: Params
    var waitS: Double
    var confirm: String?
}

extension HubAPI {
    /// Runs a plugin command through the hub and waits for it (at most `waitS` seconds).
    /// A change the policy checks first waits for its dry run too (up to 30 s more).
    public func run<Params: Encodable & Sendable, Result: Decodable & Sendable>(
        _ command: String, _ params: Params, confirm: String? = nil, waitS: Double = 30,
        as _: Result.Type = Result.self
    ) async throws -> JobResponse<Result> {
        let body = try Self.encoder.encode(RPCBody(command: command, params: params, waitS: waitS, confirm: confirm))
        let data = try await request("POST", "/v1/rpc", body: body, timeout: waitS + 45)
        return try Self.decoder.decode(JobResponse<Result>.self, from: data)
    }

    /// A job still running: waits for it (at most `waitS` seconds) and returns its state.
    public func job<Result: Decodable & Sendable>(
        _ id: String, waitS: Double, as _: Result.Type = Result.self
    ) async throws -> JobResponse<Result> {
        let path = "/v1/jobs/" + (id.addingPercentEncoding(withAllowedCharacters: .urlPathAllowed) ?? id) + "?wait_s=\(Int(waitS))"
        let data = try await request("GET", path, timeout: waitS + 15)
        return try Self.decoder.decode(JobResponse<Result>.self, from: data)
    }

    public func photos(in state: PhotoState, limit: Int, offset: Int = 0) async throws -> JobResponse<PhotoPage> {
        try await run("safelight.photos", LibraryParams.StatePage(state: state, limit: limit, offset: offset))
    }

    public func preview(_ uuid: String, size: Int) async throws -> JobResponse<PreviewImage> {
        try await run("photos.preview", LibraryParams.Preview(uuids: [uuid], size: size), waitS: 60)
    }

    public func show(_ uuids: [String], in state: PhotoState?) async throws -> JobResponse<ShowResult> {
        try await run("photos.show", LibraryParams.Show(uuids: uuids, state: state))
    }

    /// Sets Validated on the photos. Above the user's limit the hub asks for approval first:
    /// the answer is then `confirmation_required`, to run again with the token.
    public func validate(_ uuids: [String], confirm: String? = nil) async throws -> JobResponse<MetadataResult> {
        try await run(
            "metadata.set", LibraryParams.Validate(uuids: uuids, fields: .init(validated: true)),
            confirm: confirm, waitS: 120
        )
    }

    /// Revert: puts back what Safelight changed on the photos, as it was before (the hub
    /// sends the values it kept); they go to To edit by hand. Asks first above the limit.
    public func revert(_ uuids: [String], confirm: String? = nil) async throws -> JobResponse<MetadataResult> {
        try await run("safelight.revert", LibraryParams.Photos(uuids: uuids), confirm: confirm, waitS: 120)
    }

    /// Mark as Done: the user made these corrections; the photos leave To edit by hand.
    public func markDone(_ uuids: [String], confirm: String? = nil) async throws -> JobResponse<MetadataResult> {
        try await run("safelight.state", LibraryParams.State(uuids: uuids, action: "done"), confirm: confirm, waitS: 120)
    }

    public func changes(_ uuid: String) async throws -> PhotoChanges {
        let path = "/v1/changes/" + (uuid.addingPercentEncoding(withAllowedCharacters: .urlPathAllowed) ?? uuid)
        return try Self.decoder.decode(PhotoChanges.self, from: try await request("GET", path))
    }

    /// Every photo on the hub's list of photos to check, with why (at most 200).
    public func reviewList() async throws -> [HubStatus.ReviewItem] {
        struct Page: Decodable { var review: [HubStatus.ReviewItem] }
        return try Self.decoder.decode(Page.self, from: try await request("GET", "/v1/review")).review
    }
}

/// Previews kept on disk, so the window shows photos even while Lightroom is closed.
public struct PreviewStore: Sendable {
    public let folder: URL

    public init(folder: URL = PreviewStore.defaultFolder) {
        self.folder = folder
    }

    public static var defaultFolder: URL {
        FileManager.default.urls(for: .cachesDirectory, in: .userDomainMask)[0]
            .appendingPathComponent("io.github.chatelp.safelight/previews", isDirectory: true)
    }

    func file(_ uuid: String) -> URL {
        let safe = uuid.filter { $0.isLetter || $0.isNumber || $0 == "-" }
        return folder.appendingPathComponent(safe.isEmpty ? "photo" : safe).appendingPathExtension("jpg")
    }

    public func load(_ uuid: String) -> Data? {
        try? Data(contentsOf: file(uuid))
    }

    public func save(_ data: Data, for uuid: String) {
        try? FileManager.default.createDirectory(at: folder, withIntermediateDirectories: true)
        try? data.write(to: file(uuid), options: .atomic)
    }

    /// The lists as last seen, for when Lightroom is closed.
    public func loadLists() -> [PhotoState: PhotoPage] {
        guard let data = try? Data(contentsOf: folder.appendingPathComponent("lists.json")),
              let lists = try? JSONDecoder().decode([String: PhotoPage].self, from: data)
        else { return [:] }
        var out: [PhotoState: PhotoPage] = [:]
        for (key, page) in lists {
            if let state = PhotoState(rawValue: key) { out[state] = page }
        }
        return out
    }

    public func saveLists(_ lists: [PhotoState: PhotoPage]) {
        let keyed = Dictionary(uniqueKeysWithValues: lists.map { ($0.key.rawValue, $0.value) })
        guard let data = try? JSONEncoder().encode(keyed) else { return }
        try? FileManager.default.createDirectory(at: folder, withIntermediateDirectories: true)
        try? data.write(to: folder.appendingPathComponent("lists.json"), options: .atomic)
    }
}
