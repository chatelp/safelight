import AppKit
import SafelightCore
import SwiftUI

/// The Connection page: AI clients → Safelight → Lightroom Classic, one card each. The card
/// that breaks the chain turns red and offers its fix. It replaces the Set Up menu and is
/// the first page a new user sees.
struct ConnectionView: View {
    let model: AppModel

    var body: some View {
        ScrollView {
            VStack(alignment: .leading, spacing: 16) {
                ViewThatFits(in: .horizontal) {
                    HStack(alignment: .top, spacing: 10) { cards(arrow: "arrow.right") }
                    VStack(alignment: .leading, spacing: 10) { cards(arrow: "arrow.down") }
                }
                Text("The card that breaks the chain turns red and says what to do. AI clients reach Lightroom Classic only through Safelight, which applies your settings: read-only mode, your approval for large changes, and validated photos left alone.")
                    .font(.callout)
                    .foregroundStyle(.secondary)
                    .fixedSize(horizontal: false, vertical: true)
            }
            .padding(20)
            .frame(maxWidth: .infinity, alignment: .leading)
        }
        .onAppear { model.refreshClientStates() }
    }

    @ViewBuilder private func cards(arrow: String) -> some View {
        clientsCard
        Image(systemName: arrow).foregroundStyle(.tertiary).padding(.top, 14).accessibilityHidden(true)
        hubCard
        Image(systemName: arrow).foregroundStyle(.tertiary).padding(.top, 14).accessibilityHidden(true)
        lightroomCard
    }

    // MARK: AI clients

    private var recentClients: [HubStatus.Client] {
        model.status?.clients.filter { $0.name != HubAPI.clientName } ?? []
    }

    private var clientsCard: some View {
        Card(title: "AI clients", systemImage: "sparkle", broken: false) {
            if recentClients.isEmpty {
                Text("No AI client in the last 15 minutes").foregroundStyle(.secondary)
            }
            ForEach(recentClients) { client in
                HStack {
                    Text(ActivityText.clientName(client.name) ?? client.name)
                    Text("· \(Self.ago(client.lastSeenSAgo))").foregroundStyle(.secondary)
                }
            }
            Divider().padding(.vertical, 2)
            ForEach(AIClient.allCases) { client in
                HStack {
                    Text(client.name)
                    Spacer()
                    switch model.clientStates[client] {
                    case .configured:
                        Label("Connected", systemImage: "checkmark").labelStyle(.titleAndIcon)
                            .foregroundStyle(.secondary)
                    case .outdated:
                        Button("Update") { model.configure(client) }
                    case .unavailable:
                        Text("Not installed").foregroundStyle(.tertiary)
                    case .notConfigured:
                        Button("Connect") { model.configure(client) }
                    case nil:
                        ProgressView().controlSize(.small)
                    }
                }
                .help(model.cli == nil ? "The safelight program was not found" : "")
            }
            .disabled(model.cli == nil)
            if model.cli == nil {
                Text("The safelight program was not found, so Safelight cannot register itself with AI clients.")
                    .font(.caption).foregroundStyle(Color("Error"))
            }
        }
    }

    // MARK: Safelight

    private var hubCard: some View {
        Card(title: "Safelight", dot: model.state, broken: model.status == nil) {
            if let status = model.status {
                Text(status.hub.host == "app" ? "Running, started by this app" : "Running")
                Text("Version \(status.hub.version) · for \(Self.duration(status.hub.uptimeS))")
                    .font(.callout).foregroundStyle(.secondary)
                if let settings = model.settings {
                    Text("Read-only mode is \(settings.readOnly ? "on" : "off") · asks above \(settings.confirmThreshold) photos")
                        .font(.callout).foregroundStyle(.secondary)
                }
            } else {
                Text(model.hubProblem).foregroundStyle(Color("Error"))
            }
            HStack {
                Button("Restart Hub") { model.restartHub() }
                    .buttonStyle(.bordered)
                    .tint(model.status == nil ? .accentColor : nil)
                Button("Show Hub Log") { model.showHubLog() }
            }
            .padding(.top, 4)
        }
    }

    // MARK: Lightroom Classic

    private var lightroomCard: some View {
        let plugin = model.status?.plugin
        let connected = plugin?.connected == true
        return Card(title: "Lightroom Classic", systemImage: "photo.stack", broken: model.status != nil && !connected) {
            if connected, let plugin {
                Text("Version \(plugin.lightroomVersion ?? "?") · plugin \(plugin.pluginVersion ?? "?")")
                if let catalog = plugin.catalog {
                    Text(Self.catalogLine(catalog)).font(.callout).foregroundStyle(.secondary)
                        .lineLimit(2).truncationMode(.middle).help(catalog)
                }
                if let set = model.settings?.collections.set {
                    Text("Smart collections in “\(set)”").font(.callout).foregroundStyle(.secondary)
                }
                if let catalog = plugin.catalog {
                    Button("Show Catalog in Finder") {
                        NSWorkspace.shared.activateFileViewerSelecting([URL(fileURLWithPath: catalog)])
                    }
                    .padding(.top, 4)
                }
            } else if model.status == nil {
                Text("Safelight's hub connects Lightroom Classic once it runs.").foregroundStyle(.secondary)
            } else {
                Text("Lightroom Classic is not connected.").foregroundStyle(Color("Error"))
                Text("Open it: the Safelight plugin connects on its own. If it does not, install the plugin and restart Lightroom Classic.")
                    .font(.callout).foregroundStyle(.secondary)
                    .fixedSize(horizontal: false, vertical: true)
                HStack {
                    Button("Open Lightroom Classic") { model.openLightroom() }
                        .buttonStyle(.borderedProminent)
                    Button("Install Plugin") { model.installPlugin() }
                }
                .padding(.top, 4)
            }
        }
    }

    // MARK: Words

    static func ago(_ seconds: Double) -> String {
        seconds < 60 ? "now" : "\(Int(seconds / 60)) min ago"
    }

    static func duration(_ seconds: Double) -> String {
        let minutes = Int(seconds / 60)
        if minutes < 1 { return "less than a minute" }
        if minutes < 60 { return "\(minutes) min" }
        return "\(minutes / 60) h \(minutes % 60) min"
    }

    static func catalogLine(_ path: String) -> String {
        let url = URL(fileURLWithPath: path)
        let volume = url.pathComponents.count > 2 && url.pathComponents[1] == "Volumes" ? url.pathComponents[2] : nil
        return url.lastPathComponent + (volume.map { ", on \($0)" } ?? "")
    }
}

/// A card of the chain: a title with a symbol or the status dot, its lines, its buttons.
private struct Card<Content: View>: View {
    let title: String
    var systemImage: String?
    var dot: SafelightState?
    let broken: Bool
    @ViewBuilder let content: Content

    init(title: String, systemImage: String? = nil, dot: SafelightState? = nil, broken: Bool,
         @ViewBuilder content: () -> Content) {
        self.title = title
        self.systemImage = systemImage
        self.dot = dot
        self.broken = broken
        self.content = content()
    }

    var body: some View {
        VStack(alignment: .leading, spacing: 6) {
            HStack(spacing: 6) {
                if let dot { StatusDot(state: dot) }
                if let systemImage { Image(systemName: systemImage).foregroundStyle(.secondary) }
                Text(title).font(.headline)
            }
            .padding(.bottom, 2)
            content
        }
        .padding(14)
        .frame(minWidth: 180, idealWidth: 200, maxWidth: .infinity, alignment: .topLeading)
        .background(.quaternary.opacity(0.35), in: RoundedRectangle(cornerRadius: 10))
        .overlay {
            RoundedRectangle(cornerRadius: 10)
                .strokeBorder(broken ? Color("Error") : Color.secondary.opacity(0.25), lineWidth: broken ? 1.5 : 1)
        }
        .accessibilityElement(children: .contain)
        .accessibilityLabel(broken ? "\(title): needs your attention" : dot.map { "\(title): \($0.title)" } ?? title)
    }
}
