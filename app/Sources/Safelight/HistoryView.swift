import SafelightCore
import SwiftUI

/// The History page: the last 90 days at a glance, then one card per work session (what
/// one AI client did in one sitting), newest first. A card opens on its steps, and a step
/// on the values before and after, the photos and the approval.
/// Amber means something changed, grey that photos were only looked at, red that it failed.
struct HistoryView: View {
    let history: HistoryModel
    let library: LibraryModel

    var body: some View {
        if history.hubTooOld {
            ContentUnavailableView("This hub is too old for History", systemImage: "clock",
                                   description: Text("Restart it on the Connection page."))
        } else {
            VStack(spacing: 0) {
                if !history.days.isEmpty {
                    DayStrip(history: history)
                        .padding(.horizontal, 20)
                        .padding(.vertical, 12)
                    Divider()
                }
                sessions
            }
        }
    }

    @ViewBuilder private var sessions: some View {
        let shown = history.shown(library.search)
        if shown.isEmpty {
            empty.frame(maxWidth: .infinity, maxHeight: .infinity)
        } else {
            ScrollView {
                LazyVStack(alignment: .leading, spacing: 0) {
                    ForEach(byDay(shown), id: \.title) { day in
                        Text(day.title)
                            .font(.headline)
                            .padding(.top, 16)
                            .padding(.bottom, 8)
                            .accessibilityAddTraits(.isHeader)
                        ForEach(day.sessions) { session in
                            SessionRow(session: session, history: history, library: library,
                                       last: session.id == day.sessions.last?.id)
                        }
                    }
                    if history.next != nil {
                        Button("Load More") { history.loadMore() }
                            .frame(maxWidth: .infinity)
                            .padding(.top, 8)
                    }
                    Text(footer)
                        .font(.caption)
                        .foregroundStyle(.secondary)
                        .padding(.vertical, 16)
                }
                .padding(.horizontal, 20)
                .frame(maxWidth: 900)
                .frame(maxWidth: .infinity)
            }
        }
    }

    private var footer: String {
        let kept = "Kept \(history.keepDays) days."
        return history.filter == .all ? kept : "\(kept) Sessions that only looked at photos show with Everything."
    }

    @ViewBuilder private var empty: some View {
        if !history.loaded && library.app.status != nil {
            ProgressView("Reading History…")
        } else if !library.search.trimmingCharacters(in: .whitespaces).isEmpty {
            ContentUnavailableView.search(text: library.search)
        } else {
            ContentUnavailableView {
                Label(emptyTitle, systemImage: "clock")
            } description: {
                Text("What AI clients do in your catalog shows here, and stays \(history.keepDays) days.")
            } actions: {
                if history.day != nil {
                    Button("Show All Days") { history.day = nil }
                }
            }
        }
    }

    private var emptyTitle: String {
        switch history.filter {
        case .failed: "Nothing failed"
        case .changes: history.day == nil ? "No changes yet" : "No changes that day"
        case .all: "Nothing yet"
        }
    }

    private struct Day {
        var title: String
        var sessions: [HistorySession]
    }

    private func byDay(_ sessions: [HistorySession]) -> [Day] {
        var out: [Day] = []
        for session in sessions {
            let title = HistoryText.day(session.startDate)
            if out.last?.title == title {
                out[out.count - 1].sessions.append(session)
            } else {
                out.append(Day(title: title, sessions: [session]))
            }
        }
        return out
    }
}

/// Changes, Everything or Failed, and which AI client.
struct HistoryToolbar: View {
    @Bindable var history: HistoryModel

    var body: some View {
        Picker("Show", selection: $history.filter) {
            ForEach(HistoryFilter.allCases) { filter in
                Text(filter.title).tag(filter)
            }
        }
        .pickerStyle(.segmented)
        .fixedSize()
        Menu(history.client.map { HistoryText.client($0) } ?? "All AI Clients") {
            Button("All AI Clients") { history.client = nil }
            if !history.clients.isEmpty { Divider() }
            ForEach(history.clients, id: \.self) { client in
                Button(HistoryText.client(client)) { history.client = client }
            }
        }
        .fixedSize()
        .help("Show what one AI client did")
    }
}

// MARK: Activity bars

/// A bar for how much happened: amber when something changed, grey when photos were only
/// looked at, with a red foot when something failed.
private struct ActivityBar: View {
    let counts: HistoryCounts
    let height: CGFloat
    let most: Int

    var body: some View {
        VStack(spacing: 1) {
            Spacer(minLength: 0)
            RoundedRectangle(cornerRadius: 1.5)
                .fill(color)
                .frame(height: length)
            if counts.failed > 0 {
                RoundedRectangle(cornerRadius: 1.5).fill(Color("Error")).frame(height: 3)
            }
        }
        .frame(height: height)
    }

    private var color: AnyShapeStyle {
        if counts.changes > 0 { return AnyShapeStyle(Color("StatusConnected")) }
        return counts.failed > 0 && counts.looks == 0 ? AnyShapeStyle(Color("Error")) : AnyShapeStyle(.tertiary)
    }

    /// Cube root: a day with 2,000 looks must not flatten a day with 3 changes.
    private var length: CGFloat {
        guard counts.total > 0 else { return 1 }
        let share = cbrt(Double(counts.total) / Double(max(most, counts.total)))
        return max(4, (height - 4) * share)
    }
}

/// The last 90 days, one bar per day. A click shows that day only.
private struct DayStrip: View {
    @Bindable var history: HistoryModel
    @State private var hovered: String?

    var body: some View {
        let days = HistoryDay.calendar(history.days, last: history.keepDays)
        let most = days.map(\.counts.total).max() ?? 1
        VStack(alignment: .leading, spacing: 6) {
            HStack(alignment: .bottom, spacing: 2) {
                ForEach(days) { day in
                    Button {
                        history.day = history.day == day.date ? nil : day.date
                    } label: {
                        ActivityBar(counts: day.counts, height: 44, most: most)
                            .opacity(history.day == nil || history.day == day.date ? 1 : 0.35)
                            .frame(maxWidth: .infinity)
                            .background(hovered == day.date ? AnyShapeStyle(.quaternary) : AnyShapeStyle(.clear),
                                        in: RoundedRectangle(cornerRadius: 2))
                            .contentShape(Rectangle())
                    }
                    .buttonStyle(.plain)
                    .disabled(day.counts.total == 0)
                    .onHover { inside in
                        if inside { hovered = day.date } else if hovered == day.date { hovered = nil }
                    }
                    .accessibilityLabel(HistoryText.day(day.day()))
                    .accessibilityValue(HistoryText.counts(day.counts))
                    .accessibilityAddTraits(history.day == day.date ? .isSelected : [])
                    .accessibilityHidden(day.counts.total == 0)
                }
            }
            HStack(spacing: 12) {
                Text(caption(days)).monospacedDigit()
                if history.day != nil {
                    Button("Show All Days") { history.day = nil }.buttonStyle(.link)
                }
                Spacer()
                legend("Changed", AnyShapeStyle(Color("StatusConnected")))
                legend("Only looked", AnyShapeStyle(.tertiary))
                legend("Failed", AnyShapeStyle(Color("Error")))
            }
            .font(.caption)
            .foregroundStyle(.secondary)
        }
    }

    /// The day under the pointer, else the day chosen, else the whole strip.
    private func caption(_ days: [HistoryDay]) -> String {
        if let date = hovered ?? history.day, let day = days.first(where: { $0.date == date }) {
            return "\(HistoryText.day(day.day())): \(HistoryText.counts(day.counts).lowercased())"
        }
        return "Last \(history.keepDays) days"
    }

    private func legend(_ title: String, _ style: AnyShapeStyle) -> some View {
        HStack(spacing: 4) {
            RoundedRectangle(cornerRadius: 1.5).fill(style).frame(width: 8, height: 8)
            Text(title)
        }
        .accessibilityHidden(true)
    }
}

// MARK: Sessions

/// A session on the time rail: when, then its card.
private struct SessionRow: View {
    let session: HistorySession
    let history: HistoryModel
    let library: LibraryModel
    let last: Bool

    var body: some View {
        HStack(alignment: .top, spacing: 12) {
            VStack(alignment: .trailing, spacing: 2) {
                Text(session.startDate?.formatted(date: .omitted, time: .shortened) ?? "").monospacedDigit()
                Text(HistoryText.duration(session.startDate, session.endDate))
                    .font(.caption).foregroundStyle(.secondary)
            }
            .frame(width: 64, alignment: .trailing)
            .padding(.top, 10)
            Circle()
                .fill(session.changes > 0 ? AnyShapeStyle(Color("StatusConnected")) : AnyShapeStyle(.tertiary))
                .frame(width: 9, height: 9)
                .padding(.top, 14)
                .frame(maxHeight: .infinity, alignment: .top)
                .background(alignment: .top) {
                    if !last {
                        Rectangle().fill(.quaternary).frame(width: 1).padding(.top, 28)
                    }
                }
                .accessibilityHidden(true)
            SessionCard(session: session, history: history, library: library)
                .padding(.bottom, 12)
        }
    }
}

private struct SessionCard: View {
    let session: HistorySession
    let history: HistoryModel
    let library: LibraryModel

    private var key: String { "session-" + session.id }
    private var open: Bool { history.isOpen(key) }
    private var counts: String {
        HistoryText.counts(.init(looks: session.looks, changes: session.changes,
                                 failed: session.failed, declined: session.declined))
    }

    var body: some View {
        VStack(alignment: .leading, spacing: 0) {
            Button { history.toggle(key) } label: {
                summary.padding(12).contentShape(Rectangle())
            }
            .buttonStyle(.plain)
            .accessibilityValue(counts)
            .accessibilityHint(open ? "Hides the steps" : "Shows the steps")
            if open {
                Divider()
                steps.padding(12)
            }
        }
        .frame(maxWidth: .infinity, alignment: .leading)
        .background(.quaternary.opacity(0.35), in: RoundedRectangle(cornerRadius: 8))
        .onAppear { history.appeared(session) }
        .onDisappear { history.disappeared(session) }
        .onChange(of: session.photosIds) { history.loadPreviews(session.photosIds) }
    }

    private var summary: some View {
        VStack(alignment: .leading, spacing: 8) {
            HStack(spacing: 8) {
                Text(HistoryText.client(session.client)).font(.headline)
                Spacer(minLength: 12)
                if session.bars.count > 2 {
                    bars
                }
                Image(systemName: "chevron.right")
                    .font(.caption.weight(.semibold))
                    .foregroundStyle(.secondary)
                    .rotationEffect(.degrees(open ? 90 : 0))
                    .accessibilityHidden(true)
            }
            ForEach(Array(session.highlights.enumerated()), id: \.offset) { _, item in
                HighlightLine(item: item)
            }
            if session.highlightsMore > 0 {
                Text("and \(session.highlightsMore) more").foregroundStyle(.secondary).padding(.leading, 24)
            }
            if !session.looked.isEmpty {
                HStack(spacing: 8) {
                    Image(systemName: "eye").frame(width: 16).accessibilityHidden(true)
                    Text(HistoryText.looked(session.looked)).lineLimit(2)
                }
                .foregroundStyle(.secondary)
            }
            if session.photosIds.contains(where: { history.previews[$0] != nil }) {
                PhotoStrip(photos: session.photosIds, history: history)
            }
        }
    }

    private var bars: some View {
        let most = session.bars.map(\.total).max() ?? 1
        return HStack(alignment: .bottom, spacing: 1) {
            ForEach(Array(session.bars.enumerated()), id: \.offset) { _, bar in
                ActivityBar(counts: bar, height: 18, most: most).frame(width: 3)
            }
        }
        .help(counts)
        .accessibilityHidden(true)
    }

    private var steps: some View {
        VStack(alignment: .leading, spacing: 4) {
            ForEach(session.steps) { step in
                StepView(step: step, history: history, library: library)
            }
            if session.stepsMore > 0 {
                Text("and \(session.stepsMore) earlier steps").font(.callout).foregroundStyle(.secondary)
            }
        }
    }
}

private struct HighlightLine: View {
    let item: HistorySession.Highlight

    var body: some View {
        HStack(alignment: .firstTextBaseline, spacing: 8) {
            StepIcon(kind: item.kind, failed: item.failed, command: item.command)
            Text(HistoryRow.title(item.title, kind: item.kind, state: item.state)).lineLimit(1)
            Text(HistoryText.amount(photos: item.photos, count: item.count))
                .foregroundStyle(.secondary).monospacedDigit()
        }
        .accessibilityElement(children: .combine)
    }
}

/// What a change touched; a triangle when it failed, a hand when the user declined it.
private struct StepIcon: View {
    let kind: String
    let failed: Bool
    let command: String?

    var body: some View {
        Group {
            if failed {
                Image(systemName: "exclamationmark.triangle").foregroundStyle(Color("Error"))
            } else if kind == "declined" {
                Image(systemName: "hand.raised").foregroundStyle(.secondary)
            } else {
                Image(systemName: HistoryText.symbol(command))
            }
        }
        .frame(width: 16)
        .accessibilityHidden(true)
    }
}

private struct PhotoStrip: View {
    let photos: [String]
    let history: HistoryModel

    var body: some View {
        HStack(spacing: 6) {
            ForEach(photos.prefix(HistoryModel.stripSize), id: \.self) { uuid in
                Thumbnail(image: history.previews[uuid], label: nil).frame(maxWidth: 84)
            }
        }
        .accessibilityHidden(true)
    }
}

// MARK: Steps

private struct StepView: View {
    let step: HistorySession.Step
    let history: HistoryModel
    let library: LibraryModel

    var body: some View {
        if step.kind == "look" {
            VStack(alignment: .leading, spacing: 6) {
                HStack(spacing: 8) {
                    StepTime(date: step.date)
                    Image(systemName: "eye").frame(width: 16).accessibilityHidden(true)
                    Text(HistoryText.looked(step.looked ?? [], most: 5))
                }
                .foregroundStyle(.secondary)
                .frame(minHeight: 24)
                if let photos = step.photosIds, photos.contains(where: { history.previews[$0] != nil }) {
                    PhotoStrip(photos: photos, history: history).padding(.leading, 88)
                }
            }
            .onAppear { history.loadPreviews(step.photosIds ?? []) }
        } else if step.count == 1, let entry = step.entries?.first {
            HistoryRow(entry: entry, history: history, library: library)
        } else if let entries = step.entries, let first = entries.first {
            repeated(entries, first)
        }
    }

    /// The same change made several times: one line, which opens on each of them.
    private func repeated(_ entries: [HistoryEntry], _ first: HistoryEntry) -> some View {
        VStack(alignment: .leading, spacing: 4) {
            Button { history.toggle("step-" + step.id) } label: {
                HStack(spacing: 8) {
                    StepTime(date: step.date)
                    StepIcon(kind: first.kind, failed: first.failed, command: first.command)
                    Text(HistoryRow.title(first.title, kind: first.kind, state: first.state)).lineLimit(1)
                    Text(amount).foregroundStyle(.secondary).monospacedDigit()
                    Spacer(minLength: 0)
                    OpenMark(open: history.isOpen("step-" + step.id))
                }
                .frame(minHeight: 24)
                .contentShape(Rectangle())
            }
            .buttonStyle(.plain)
            if history.isOpen("step-" + step.id) {
                VStack(alignment: .leading, spacing: 4) {
                    ForEach(entries) { HistoryRow(entry: $0, history: history, library: library) }
                    if step.count > entries.count {
                        Text("and \(step.count - entries.count) earlier").font(.callout).foregroundStyle(.secondary)
                    }
                }
                .padding(.leading, 24)
            }
        }
    }

    private var amount: String {
        let times = HistoryText.amount(photos: nil, count: step.count)
        guard let looks = step.looks, looks > 0 else { return times }
        return "\(times), looking \(looks == 1 ? "once" : "\(HistoryText.number(looks)) times") in between"
    }
}

private struct StepTime: View {
    let date: Date?

    var body: some View {
        Text(date?.formatted(date: .omitted, time: .shortened) ?? "")
            .monospacedDigit()
            .foregroundStyle(.secondary)
            .frame(width: 56, alignment: .leading)
    }
}

private struct OpenMark: View {
    let open: Bool

    var body: some View {
        Image(systemName: "chevron.right")
            .font(.caption2.weight(.semibold))
            .foregroundStyle(.tertiary)
            .rotationEffect(.degrees(open ? 90 : 0))
            .accessibilityHidden(true)
    }
}

/// One change; it opens on its values, photos and approval.
private struct HistoryRow: View {
    let entry: HistoryEntry
    let history: HistoryModel
    let library: LibraryModel

    var body: some View {
        VStack(alignment: .leading, spacing: 4) {
            if history.opens(entry) {
                Button { history.toggle(entry) } label: { line }.buttonStyle(.plain)
            } else {
                line
            }
            if history.isOpen(entry.id) {
                HistoryDetailView(entry: entry, history: history, library: library)
                    .padding(.leading, 88)
                    .padding(.bottom, 8)
            }
        }
    }

    private var line: some View {
        HStack(spacing: 8) {
            StepTime(date: entry.date)
            StepIcon(kind: entry.kind, failed: entry.failed, command: entry.command)
            Text(Self.title(entry.title, kind: entry.kind, state: entry.state)).lineLimit(1)
            Text(HistoryText.amount(photos: entry.photos, count: 1)).foregroundStyle(.secondary).monospacedDigit()
            Spacer(minLength: 0)
            if history.opens(entry) { OpenMark(open: history.isOpen(entry.id)) }
        }
        .frame(minHeight: 24)
        .contentShape(Rectangle())
        .accessibilityElement(children: .combine)
    }

    static func title(_ title: String, kind: String, state: String) -> String {
        if kind == "declined" { return "You declined: \(title)" }
        switch state {
        case "failed": return "\(title): failed"
        case "cancelled": return "\(title): stopped"
        default: return title
        }
    }
}

private struct HistoryDetailView: View {
    let entry: HistoryEntry
    let history: HistoryModel
    let library: LibraryModel

    private var detail: HistoryDetail? { history.details[entry.id] }
    private var ids: [String] { detail?.photosIds ?? [] }

    var body: some View {
        VStack(alignment: .leading, spacing: 10) {
            ForEach(HistoryText.notes(entry), id: \.self) { note in
                Text(note).fixedSize(horizontal: false, vertical: true)
            }
            if entry.hasValues == true, detail == nil {
                ProgressView().controlSize(.small)
            }
            if let groups = detail?.groups, !groups.isEmpty {
                ValuesTable(groups: groups, fileNames: detail?.fileNames ?? [:])
            }
            if !ids.isEmpty {
                strip
            }
        }
        .font(.callout)
    }

    private var strip: some View {
        VStack(alignment: .leading, spacing: 6) {
            HStack(spacing: 6) {
                ForEach(ids.prefix(HistoryModel.stripSize), id: \.self) { uuid in
                    Thumbnail(image: history.previews[uuid], label: nil).frame(width: 72, height: 48)
                }
            }
            HStack(spacing: 12) {
                Button("Show in Lightroom") { library.showInLightroom(ids) }
                    .disabled(!library.connected)
                if more > 0 {
                    Text("and \(more) more").foregroundStyle(.secondary)
                }
            }
        }
    }

    private var more: Int {
        max(0, (entry.photos ?? ids.count) - min(ids.count, HistoryModel.stripSize))
    }
}

/// The values before and after, one row per group of photos that changed the same way.
private struct ValuesTable: View {
    let groups: [HistoryDetail.Group]
    let fileNames: [String: String]

    static let rowsShown = 6
    static let columnsShown = 5

    private var labels: [String] {
        var seen: [String] = []
        for group in groups {
            for value in group.values where !seen.contains(value.label) {
                seen.append(value.label)
            }
        }
        return seen
    }

    var body: some View {
        let columns = Array(labels.prefix(Self.columnsShown))
        Grid(alignment: .leading, horizontalSpacing: 16, verticalSpacing: 4) {
            GridRow {
                Text(groups.count == 1 && groups[0].count == 1 ? "Photo" : "Photos")
                ForEach(columns, id: \.self) { Text($0) }
            }
            .font(.caption.weight(.semibold))
            .foregroundStyle(.secondary)
            Divider().gridCellUnsizedAxes(.horizontal)
            ForEach(Array(groups.prefix(Self.rowsShown).enumerated()), id: \.offset) { _, group in
                GridRow {
                    Text(name(group)).lineLimit(1).truncationMode(.middle)
                    ForEach(columns, id: \.self) { label in
                        if let value = group.values.first(where: { $0.label == label }) {
                            Text("\(value.before) → \(value.after)").monospacedDigit()
                        } else {
                            Text("—").foregroundStyle(.tertiary)
                        }
                    }
                }
            }
            if groups.count > Self.rowsShown {
                let rest = groups.dropFirst(Self.rowsShown).reduce(0) { $0 + $1.count }
                Text("and \(rest) more photos, changed in other ways").foregroundStyle(.secondary)
            }
            if labels.count > Self.columnsShown {
                Text("and \(labels.count - Self.columnsShown) more settings").foregroundStyle(.secondary)
            }
        }
        .padding(10)
        .background(.quaternary.opacity(0.4), in: RoundedRectangle(cornerRadius: 6))
    }

    private func name(_ group: HistoryDetail.Group) -> String {
        if group.count == 1, let uuid = group.photos.first {
            return fileNames[uuid] ?? "1 photo"
        }
        return HistoryText.photos(group.count)
    }
}
