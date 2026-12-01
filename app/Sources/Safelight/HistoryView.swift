import SafelightCore
import SwiftUI

/// The History page: one row per thing that happened, grouped by day, newest first.
/// A row opens to show the values before and after, the photos and the approval.
struct HistoryView: View {
    let history: HistoryModel
    let library: LibraryModel

    var body: some View {
        let entries = history.shown(library.search)
        if entries.isEmpty {
            empty
        } else {
            List {
                ForEach(days(entries), id: \.title) { day in
                    Section(day.title) {
                        ForEach(day.entries) { entry in
                            HistoryRow(entry: entry, history: history, library: library)
                        }
                    }
                }
                Section {
                    if history.next != nil {
                        Button("Load More") { history.loadMore() }
                            .frame(maxWidth: .infinity)
                    }
                    Text(footer)
                        .font(.caption)
                        .foregroundStyle(.secondary)
                }
            }
            .listStyle(.inset)
        }
    }

    private var footer: String {
        let kept = "Kept \(history.keepDays) days."
        return history.filter == .all ? kept : "\(kept) Reading photos only shows with Everything."
    }

    @ViewBuilder private var empty: some View {
        if !history.loaded && library.app.status != nil {
            ProgressView("Reading History…").frame(maxWidth: .infinity, maxHeight: .infinity)
        } else if !library.search.trimmingCharacters(in: .whitespaces).isEmpty {
            ContentUnavailableView.search(text: library.search)
        } else {
            ContentUnavailableView {
                Label(emptyTitle, systemImage: "clock")
            } description: {
                Text("What AI clients do in your catalog shows here, and stays \(history.keepDays) days.")
            }
        }
    }

    private var emptyTitle: String {
        switch history.filter {
        case .failed: "Nothing failed"
        case .changes: "No changes yet"
        case .all: "Nothing yet"
        }
    }

    private struct Day {
        var title: String
        var entries: [HistoryEntry]
    }

    private func days(_ entries: [HistoryEntry]) -> [Day] {
        var out: [Day] = []
        for entry in entries {
            let title = HistoryText.day(entry.date)
            if out.last?.title == title {
                out[out.count - 1].entries.append(entry)
            } else {
                out.append(Day(title: title, entries: [entry]))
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

private struct HistoryRow: View {
    let entry: HistoryEntry
    let history: HistoryModel
    let library: LibraryModel

    var body: some View {
        if history.opens(entry) {
            DisclosureGroup(isExpanded: Binding(
                get: { history.binding(entry) },
                set: { if $0 != history.binding(entry) { history.toggle(entry) } }
            )) {
                HistoryDetailView(entry: entry, history: history, library: library)
                    .padding(.vertical, 4)
            } label: {
                line
            }
        } else {
            line.padding(.leading, 18)  // lines up with the rows that open
        }
    }

    private var line: some View {
        HStack(spacing: 8) {
            icon.frame(width: 16)
            Text(entry.date?.formatted(date: .omitted, time: .shortened) ?? "")
                .monospacedDigit()
                .foregroundStyle(.secondary)
                .frame(minWidth: 44, alignment: .leading)
            Text(title)
                .foregroundStyle(entry.kind == "read" ? .secondary : .primary)
                .lineLimit(1)
                .truncationMode(.tail)
            Spacer(minLength: 12)
            Text(HistoryText.client(entry.client)).foregroundStyle(.secondary).lineLimit(1)
            Text(HistoryText.photos(entry.photos))
                .foregroundStyle(.secondary)
                .monospacedDigit()
                .frame(minWidth: 72, alignment: .trailing)
        }
        .frame(minHeight: 24)
        .contentShape(Rectangle())
        .accessibilityElement(children: .combine)
    }

    private var title: String {
        switch entry.kind {
        case "declined": "You declined: \(entry.title)"
        default: entry.failed ? "\(entry.title): \(entry.state == "cancelled" ? "stopped" : "failed")" : entry.title
        }
    }

    @ViewBuilder private var icon: some View {
        if entry.failed {
            Image(systemName: "exclamationmark.triangle").foregroundStyle(Color("Error"))
                .accessibilityLabel("Failed")
        } else if entry.kind == "declined" {
            Image(systemName: "hand.raised").foregroundStyle(.secondary).accessibilityLabel("Declined")
        } else if entry.kind == "read" {
            Image(systemName: "eye").foregroundStyle(.secondary).accessibilityLabel("Read")
        } else {
            Image(systemName: "checkmark.circle").foregroundStyle(Color("Success")).accessibilityLabel("Done")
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
