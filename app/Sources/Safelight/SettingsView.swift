import SafelightCore
import SwiftUI

/// The Settings window (⌘,): the user's stable choices, which every AI client follows
/// without being told (they live in the hub's settings.json), and where Safelight shows.
/// Tabs and wording follow the main window mockup and docs/DESIGN.md.
struct SettingsView: View {
    @Bindable var model: AppModel
    @State private var tab: Tab = .general

    enum Tab: String, CaseIterable, Identifiable {
        case general, access, toCheck, colors, collections, lenses

        var id: String { rawValue }

        var title: String {
            switch self {
            case .general: "General"
            case .access: "AI Access"
            case .toCheck: "To Check"
            case .colors: "Colors"
            case .collections: "Collections"
            case .lenses: "Lenses"
            }
        }

        var symbol: String {
            switch self {
            case .general: "gearshape"
            case .access: "sparkle"
            case .toCheck: "eye"
            case .colors: "paintpalette"
            case .collections: "rectangle.stack"
            case .lenses: "camera.aperture"
            }
        }

        /// Needs the hub's settings (General is the app's own, besides login).
        var needsHub: Bool { self != .general }
    }

    var body: some View {
        TabView(selection: $tab) {
            ForEach(Tab.allCases) { tab in
                page(tab)
                    .tabItem { Label(tab.title, systemImage: tab.symbol) }
                    .tag(tab)
            }
        }
        .frame(width: 540)
        .frame(minHeight: 420)
        .onAppear { model.settingsWindowOpen = true }
        .onDisappear { model.settingsWindowOpen = false }
    }

    @ViewBuilder private func page(_ tab: Tab) -> some View {
        if !tab.needsHub {
            GeneralSettings(model: model)
        } else if let settings = model.settings, settings.hasPreferences {
            switch tab {
            case .access: AccessSettings(model: model, settings: settings)
            case .toCheck: ToCheckSettings(model: model, settings: settings)
            case .colors: ColorSettings(model: model, settings: settings)
            case .collections: CollectionSettings(model: model, settings: settings)
            case .lenses: LensSettings(model: model, settings: settings)
            case .general: EmptyView()
            }
        } else {
            ContentUnavailableView {
                Label("Safelight's hub is not running", systemImage: "bolt.horizontal.circle")
            } description: {
                Text(model.settings == nil ? model.hubProblem : "This hub is too old for these settings. Restart it on the Connection page.")
            }
        }
    }
}

// MARK: General

private struct GeneralSettings: View {
    @Bindable var model: AppModel

    var body: some View {
        Form {
            Section {
                Toggle("Open Safelight at login", isOn: Binding(
                    get: { model.launchesAtLogin },
                    set: { model.setLaunchAtLogin($0) }
                ))
                Picker(selection: $model.presence) {
                    ForEach(Presence.allCases) { Text($0.title).tag($0) }
                } label: {
                    Text("Show Safelight in")
                    Text(model.presence.detail)
                }
            } footer: {
                Text(Presence.others(than: model.presence))
                    .font(.caption).foregroundStyle(.secondary)
                    .multilineTextAlignment(.leading)
                    .frame(maxWidth: .infinity, alignment: .leading)
            }
        }
        .formStyle(.grouped)
    }
}

// MARK: AI Access

private struct AccessSettings: View {
    let model: AppModel
    let settings: HubSettings

    var body: some View {
        Form {
            Section {
                Toggle(isOn: Binding(get: { settings.readOnly }, set: { model.setReadOnly($0) })) {
                    Text("Read-only mode")
                    Text("AI clients can look at photos but not change them.")
                }
                if let opens = settings.openLightroom {
                    Toggle(isOn: Binding(get: { opens }, set: { model.setOpenLightroom($0) })) {
                        Text("Open Lightroom Classic when an AI client needs it")
                        Text("When off, AI clients ask you to open it.")
                    }
                }
                LabeledContent {
                    Stepper(
                        value: Binding(get: { settings.confirmThreshold }, set: { model.setThreshold($0) }),
                        in: 0...10_000, step: 10
                    ) {
                        Text("\(settings.confirmThreshold) photos").monospacedDigit()
                    }
                } label: {
                    Text("Ask before changing more than")
                    Text("Deleting is always confirmed.")
                }
                Toggle(isOn: Binding(get: { settings.snapshots }, set: { model.setSnapshots($0) })) {
                    Text("Snapshot before changing a photo's geometry")
                    Text("Lightroom's History keeps the earlier settings even without a snapshot.")
                }
            }
        }
        .formStyle(.grouped)
    }
}

// MARK: To Check

private struct ToCheckSettings: View {
    let model: AppModel
    let settings: HubSettings

    var body: some View {
        if !settings.hasToCheck {
            ContentUnavailableView("This hub is too old for the To Check list", systemImage: "eye",
                                   description: Text("Restart it on the Connection page."))
        } else {
            Form {
                Section {
                    ForEach(ChangeKind.allCases) { kind in
                        Toggle(isOn: Binding(
                            get: { settings.toCheck.contains(kind.rawValue) },
                            set: { model.setToCheck(kind, $0) }
                        )) {
                            Text(kind.title)
                            if let detail = kind == .exposure
                                ? "A change of \(Self.ev(settings.toCheckExposure)) or more" : kind.detail {
                                Text(detail)
                            }
                        }
                        if kind == .exposure {
                            LabeledContent("Exposure counts from") {
                                Stepper(value: Binding(
                                    get: { settings.toCheckExposure },
                                    set: { model.setToCheckExposure($0) }
                                ), in: 0.1...5, step: 0.1) {
                                    Text(Self.ev(settings.toCheckExposure)).monospacedDigit()
                                }
                            }
                            .disabled(!settings.toCheck.contains(kind.rawValue))
                        }
                    }
                } header: {
                    Text("A photo goes to To check when Safelight makes one of these changes. Other changes are in History only.")
                        .font(.callout).foregroundStyle(.secondary).textCase(nil)
                    .multilineTextAlignment(.leading)
                } footer: {
                    Text("A photo already in To check stays there until you validate or revert it.")
                        .font(.caption).foregroundStyle(.secondary)
                        .multilineTextAlignment(.leading)
                    .frame(maxWidth: .infinity, alignment: .leading)
                }
            }
            .formStyle(.grouped)
        }
    }

    static func ev(_ value: Double) -> String {
        value.formatted(.number.precision(.fractionLength(1))) + " EV"
    }
}

// MARK: Colors

private struct ColorSettings: View {
    let model: AppModel
    let settings: HubSettings

    var body: some View {
        Form {
            Section {
                row("Changed by Safelight, to check", settings.changeLabel) { model.setChangeLabel($0) }
                if settings.hasStates {
                    row("To edit by hand", settings.byHandLabel) { model.setByHandLabel($0) }
                    row("When you validate a photo", settings.validatedLabel, none: "Remove the color") {
                        model.setValidatedLabel($0)
                    }
                }
            } header: {
                Text("Safelight only changes the colors it gave itself: a photo with a color of yours keeps it.")
                    .font(.callout).foregroundStyle(.secondary).textCase(nil)
                    .multilineTextAlignment(.leading)
            } footer: {
                VStack(alignment: .leading, spacing: 6) {
                    Text("Change a color here and Safelight recolors the photos in its lists that have its color.")
                    Text("In Lightroom, removing Safelight's \(name(settings.changeLabel)) validates the photo, setting its \(name(settings.byHandLabel)) sends it to To edit by hand, and removing the \(name(settings.byHandLabel)) marks it as done. Pick colors you don't use for your own sorting.")
                }
                .font(.caption).foregroundStyle(.secondary)
                .multilineTextAlignment(.leading)
                    .frame(maxWidth: .infinity, alignment: .leading)
            }
        }
        .formStyle(.grouped)
    }

    private func name(_ label: String) -> String { label == "none" ? "color" : label }

    private func row(_ title: String, _ value: String, none: String = "None", set: @escaping (String) -> Void) -> some View {
        Picker(title, selection: Binding(get: { value }, set: set)) {
            ForEach(HubSettings.labels, id: \.self) { label in
                Label {
                    Text(label == "none" ? none : label.capitalized)
                } icon: {
                    Image(systemName: label == "none" ? "circle.slash" : "circle.fill")
                        .foregroundStyle(LabelColor(label)?.color ?? .secondary)
                }
                .tag(label)
            }
        }
    }
}

// MARK: Collections

private struct CollectionSettings: View {
    let model: AppModel
    let settings: HubSettings
    @State private var names: HubSettings.Collections?

    var body: some View {
        let draft = Binding<HubSettings.Collections>(get: { names ?? settings.collections }, set: { names = $0 })
        Form {
            Section {
                field("Collection set", text: draft.set, prompt: "Safelight")
                field("To check", text: draft.toCheck)
                field("To edit by hand", text: draft.byHand)
                field("Validated", text: draft.validated)
            } header: {
                Text("Smart collections Safelight keeps in Lightroom's Collections panel. Leave a name empty and Safelight doesn't create that collection. Rename one in Lightroom and the name changes here too; delete one there and its name here empties.")
                    .font(.callout).foregroundStyle(.secondary).textCase(nil)
                    .multilineTextAlignment(.leading)
            } footer: {
                HStack {
                    Spacer()
                    Button("Save Names") {
                        model.setCollections(draft.wrappedValue)
                        names = nil
                    }
                    .disabled(names == nil || names == settings.collections || !Self.valid(draft.wrappedValue))
                }
            }
        }
        .formStyle(.grouped)
    }

    /// What the hub accepts: a set name, names of at most 60 characters, no two the same.
    static func valid(_ names: HubSettings.Collections) -> Bool {
        let trim = { (name: String) in name.trimmingCharacters(in: .whitespaces) }
        let all = [names.set, names.toCheck, names.byHand, names.validated].map(trim)
        let collections = all.dropFirst().filter { !$0.isEmpty }
        return !all[0].isEmpty && all.allSatisfy { $0.count <= 60 }
            && Set(collections).count == collections.count
    }

    private func field(_ title: String, text: Binding<String>, prompt: String = "Not created") -> some View {
        TextField(title, text: text, prompt: Text(prompt))
    }
}

// MARK: Lenses

private struct LensSettings: View {
    let model: AppModel
    let settings: HubSettings
    @State private var lightroom = ""
    @State private var real = ""

    var body: some View {
        Form {
            Section {
                ForEach(settings.lensNames, id: \.self) { lens in
                    LabeledContent {
                        Button("Remove", systemImage: "minus.circle") { model.removeLensName(lens) }
                            .labelStyle(.iconOnly)
                            .buttonStyle(.borderless)
                            .help("Remove this lens name")
                    } label: {
                        Text(lens.real)
                        Text("In Lightroom: \(lens.lightroom)")
                    }
                }
                HStack {
                    TextField("Name in Lightroom", text: $lightroom, prompt: Text("Name in Lightroom"))
                    TextField("Real name", text: $real, prompt: Text("Real name"))
                    Button("Add") {
                        model.addLensName(lightroom: lightroom, real: real)
                        lightroom = ""
                        real = ""
                    }
                    .disabled(lightroom.trimmingCharacters(in: .whitespaces).isEmpty
                        || real.trimmingCharacters(in: .whitespaces).isEmpty)
                }
                .labelsHidden()
            } header: {
                Text("For lenses Lightroom names wrongly (adapted or manual lenses). Safelight shows the real name and finds the photos by either name. Copy the Lightroom name from its Metadata panel.")
                    .font(.callout).foregroundStyle(.secondary).textCase(nil)
                    .multilineTextAlignment(.leading)
            }
        }
        .formStyle(.grouped)
    }
}
