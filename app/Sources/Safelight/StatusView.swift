import SafelightCore
import SwiftUI

/// The popover, kept light: state, approvals, what waits for the user, the last changes and
/// the emergency brake (Read-only mode). Everything else is in the main window (its
/// Connection page) and in Settings. Layout and wording follow docs/DESIGN.md.
struct StatusView: View {
    @Bindable var model: AppModel
    let library: LibraryModel
    @Environment(\.openWindow) private var openWindow
    @Environment(\.openSettings) private var openSettings
    @State private var recent: [HistoryEntry] = []

    var body: some View {
        VStack(alignment: .leading, spacing: 12) {
            header
            if let message = model.message {
                Text(message)
                    .font(.callout)
                    .foregroundStyle(.secondary)
                    .fixedSize(horizontal: false, vertical: true)
            }
            if !model.approvals.isEmpty {
                approvalsSection
            }
            Divider()
            countsSection
            Divider()
            recentSection
            Divider()
            readOnlyRow
            Divider()
            actions
        }
        .padding(16)
        .frame(width: 320)
        .onAppear {
            if library.sample { recent = Array(library.history.entries.filter { $0.kind != "read" }.prefix(3)) }
        }
        .task {
            // While the popover is open: the counts from Lightroom, the last changes from History.
            while !Task.isCancelled {
                await library.refreshCounts()
                if !library.sample, let page = try? await model.api.history(.changes, client: nil) {
                    recent = Array(page.entries.prefix(3))
                }
                try? await Task.sleep(for: .seconds(10))
            }
        }
    }

    // MARK: Header

    private var header: some View {
        HStack(spacing: 8) {
            StatusDot(state: model.state)
            VStack(alignment: .leading, spacing: 2) {
                Text("Safelight").font(.headline)
                Text(detail).font(.callout).foregroundStyle(.secondary).lineLimit(2)
            }
            Spacer()
            if let status = model.status, status.jobs.running > 0 {
                ProgressView().controlSize(.small)
            }
        }
    }

    private var detail: String {
        guard model.status != nil else { return model.hubProblem }
        return model.state.title
    }

    // MARK: Approvals

    private var approvalsSection: some View {
        VStack(alignment: .leading, spacing: 8) {
            ForEach(model.approvals) { approval in
                VStack(alignment: .leading, spacing: 6) {
                    Label("Waiting for your approval", systemImage: "hand.raised")
                        .font(.caption.weight(.semibold))
                        .foregroundStyle(.secondary)
                    Text(approval.title)
                        .fixedSize(horizontal: false, vertical: true)
                    Text("\(ActivityText.clientName(approval.client) ?? approval.client) · \(approval.reason)")
                        .font(.caption)
                        .foregroundStyle(.secondary)
                        .fixedSize(horizontal: false, vertical: true)
                    HStack {
                        Spacer()
                        Button("Decline") { model.answer(approval.id, approve: false) }
                        Button("Approve") { model.answer(approval.id, approve: true) }
                            .buttonStyle(.borderedProminent)
                    }
                    .controlSize(.small)
                }
                .padding(10)
                .background(.quaternary.opacity(0.5), in: RoundedRectangle(cornerRadius: 8))
            }
        }
    }

    // MARK: What waits

    private var countsSection: some View {
        HStack(spacing: 6) {
            count(.toCheck, "to check")
            Text("·").foregroundStyle(.secondary)
            count(.byHand, "by hand")
            Spacer()
        }
        .font(.callout)
    }

    private func count(_ state: PhotoState, _ words: String) -> some View {
        Button {
            open(.photos(state))
        } label: {
            HStack(spacing: 4) {
                if state == .toCheck {
                    Image(systemName: "eye").foregroundStyle(.secondary).accessibilityHidden(true)
                }
                Text(library.count(state).map { "\($0) \(words)" } ?? words.capitalized).monospacedDigit()
            }
            .contentShape(Rectangle())
        }
        .buttonStyle(.plain)
        .help("Open Safelight on \(state.title(model.settings))")
    }

    // MARK: Recent changes

    private var recentSection: some View {
        VStack(alignment: .leading, spacing: 6) {
            Label("Recent changes", systemImage: "clock")
                .font(.caption.weight(.semibold))
                .foregroundStyle(.secondary)
            if recent.isEmpty {
                Text("Nothing yet").font(.callout).foregroundStyle(.secondary)
            } else {
                ForEach(recent) { entry in
                    Button { open(.history) } label: {
                        HStack(alignment: .firstTextBaseline, spacing: 6) {
                            Image(systemName: entry.failed ? "exclamationmark.triangle" : "checkmark.circle")
                                .foregroundStyle(entry.failed ? Color("Error") : Color("Success"))
                                .frame(width: 14)
                            Text(entry.failed ? "\(entry.title): \(entry.state == "cancelled" ? "stopped" : "failed")" : entry.title)
                                .lineLimit(1)
                            Spacer(minLength: 6)
                            Text(entry.date?.formatted(date: .omitted, time: .shortened) ?? "")
                                .font(.caption.monospacedDigit())
                                .foregroundStyle(.secondary)
                        }
                        .font(.callout)
                        .contentShape(Rectangle())
                    }
                    .buttonStyle(.plain)
                }
            }
        }
    }

    // MARK: Read-only

    @ViewBuilder private var readOnlyRow: some View {
        if let settings = model.settings {
            HStack {
                Label("Read-only mode", systemImage: "pause.circle")
                Spacer()
                Toggle("Read-only mode", isOn: Binding(get: { settings.readOnly }, set: { model.setReadOnly($0) }))
                    .labelsHidden()
                    .toggleStyle(.switch)
                    .controlSize(.small)
            }
            .help("AI clients can look at photos but not change them")
        } else {
            Label("Read-only mode is available while the hub runs", systemImage: "pause.circle")
                .font(.callout).foregroundStyle(.secondary)
        }
    }

    // MARK: Actions

    private var actions: some View {
        VStack(alignment: .leading, spacing: 2) {
            if model.status == nil || model.hubGaveUp {
                MenuButton("Restart Hub", systemImage: "arrow.clockwise.circle") { model.restartHub() }
            }
            MenuButton("Open Safelight", systemImage: "macwindow", shortcut: "⌘0") {
                openWindow(id: "main")
                NSApp.activate()
            }
            MenuButton("Settings…", systemImage: "gearshape", shortcut: "⌘,") {
                openSettings()
                NSApp.activate()
            }
            MenuButton("Quit Safelight", systemImage: "power", shortcut: "⌘Q") { NSApp.terminate(nil) }
        }
    }

    private func open(_ page: LibraryModel.Page) {
        library.page = page
        openWindow(id: "main")
        NSApp.activate()
    }
}

/// Hollow dot when stopped or waiting, filled amber when connected (docs/DESIGN.md).
struct StatusDot: View {
    let state: SafelightState

    var body: some View {
        switch state {
        case .stopped:
            Circle().strokeBorder(Color("StatusStopped"), lineWidth: 1.5).frame(width: 10, height: 10)
        case .waiting:
            Circle().strokeBorder(Color("StatusWaiting"), lineWidth: 1.5).frame(width: 10, height: 10)
        case .connected, .working:
            Circle().fill(Color("StatusConnected")).frame(width: 10, height: 10)
        }
    }
}

struct ActivityRow: View {
    let event: ActivityEvent

    var body: some View {
        HStack(alignment: .firstTextBaseline, spacing: 6) {
            icon.frame(width: 14)
            VStack(alignment: .leading, spacing: 1) {
                Text(ActivityText.line(for: event))
                    .font(.callout)
                    .lineLimit(2)
                Text([ActivityText.clientName(event.client), event.date.map { $0.formatted(date: .omitted, time: .shortened) }]
                    .compactMap { $0 }
                    .joined(separator: " · "))
                    .font(.caption)
                    .foregroundStyle(.secondary)
            }
        }
        .frame(minHeight: 24, alignment: .leading)
    }

    @ViewBuilder private var icon: some View {
        switch ActivityText.outcome(for: event) {
        case .done: Image(systemName: "checkmark.circle").foregroundStyle(Color("Success"))
        case .failed: Image(systemName: "exclamationmark.triangle").foregroundStyle(Color("Error"))
        case .waiting: Image(systemName: "hand.raised").foregroundStyle(.secondary)
        case .info: Image(systemName: "gearshape").foregroundStyle(.secondary)
        }
    }
}

/// A full-width menu row button.
struct MenuButton: View {
    let title: String
    let systemImage: String
    var shortcut: String?
    let action: () -> Void

    init(_ title: String, systemImage: String, shortcut: String? = nil, action: @escaping () -> Void) {
        self.title = title
        self.systemImage = systemImage
        self.shortcut = shortcut
        self.action = action
    }

    var body: some View {
        Button(action: action) {
            HStack {
                Label(title, systemImage: systemImage)
                Spacer()
                if let shortcut {
                    Text(shortcut).foregroundStyle(.secondary).font(.callout)
                }
            }
            .frame(maxWidth: .infinity, alignment: .leading)
            .contentShape(Rectangle())
        }
        .buttonStyle(.plain)
        .padding(.vertical, 4)
    }
}
