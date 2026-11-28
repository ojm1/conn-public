import SwiftUI
import UIKit

@main
@MainActor
struct ConnApp: App {
    @StateObject private var model = AppModel()

    init() {
        ConnApp.styleBars()
    }

    var body: some Scene {
        WindowGroup {
            RootView()
                .environmentObject(model)
                #if targetEnvironment(macCatalyst)
                .background(MacWindowSize())
                #endif
        }
        .commands { ConnCommands(model: model) }
    }

    /// SPEC §8 colours for the UIKit bars SwiftUI still draws with.
    private static func styleBars() {
        let strong = UIColor(Theme.textStrong)
        let meta = UIColor(Theme.textMeta)

        let nav = UINavigationBarAppearance()
        nav.configureWithOpaqueBackground()
        nav.backgroundColor = UIColor(Theme.bg)
        nav.shadowColor = .clear
        nav.titleTextAttributes = [.foregroundColor: strong]
        nav.largeTitleTextAttributes = [.foregroundColor: strong,
                                        .font: UIFont.systemFont(ofSize: 32, weight: .bold)]
        UINavigationBar.appearance().standardAppearance = nav
        UINavigationBar.appearance().scrollEdgeAppearance = nav
        UINavigationBar.appearance().compactAppearance = nav
        UINavigationBar.appearance().tintColor = UIColor(Theme.textChip)

        let tab = UITabBarAppearance()
        tab.configureWithOpaqueBackground()
        tab.backgroundColor = UIColor(Theme.list).withAlphaComponent(0.94)
        tab.shadowColor = UIColor(Theme.divider)
        for layout in [tab.stackedLayoutAppearance, tab.inlineLayoutAppearance, tab.compactInlineLayoutAppearance] {
            layout.normal.iconColor = meta
            layout.normal.titleTextAttributes = [.foregroundColor: meta]
            layout.selected.iconColor = strong
            layout.selected.titleTextAttributes = [.foregroundColor: strong]
            layout.normal.badgeBackgroundColor = UIColor(Theme.needsYou)
            layout.normal.badgeTextAttributes = [.foregroundColor: UIColor(Theme.onNeedsYou)]
            layout.selected.badgeBackgroundColor = UIColor(Theme.needsYou)
            layout.selected.badgeTextAttributes = [.foregroundColor: UIColor(Theme.onNeedsYou)]
        }
        UITabBar.appearance().standardAppearance = tab
        UITabBar.appearance().scrollEdgeAppearance = tab
    }
}

/// The menu bar on the Mac, and the same shortcuts from an iPad keyboard.
struct ConnCommands: Commands {
    @ObservedObject var model: AppModel

    var body: some Commands {
        CommandGroup(replacing: .newItem) {
            Button("New Chat") {
                model.tab = .chats
                model.compose = ComposeRequest(kind: .chat, project: nil)
            }
            .keyboardShortcut("n")
            .disabled(model.pairing == nil)
            Button("New Note") {
                model.tab = .notes
                model.compose = ComposeRequest(kind: .note, project: model.notesProject)
            }
            .keyboardShortcut("n", modifiers: [.command, .shift])
            .disabled(model.pairing == nil)
        }
        CommandMenu("Go") {
            Button("Chats") { model.tab = .chats }.keyboardShortcut("1")
            Button("Notes") { model.tab = .notes }.keyboardShortcut("2")
            Button("Hosts") { model.tab = .hosts }.keyboardShortcut("3")
            Divider()
            Button("Refresh") { Task { await model.refresh(force: true) } }
                .keyboardShortcut("r")
        }
    }
}

#if targetEnvironment(macCatalyst)
/// A window big enough for the chat list beside the chat (ChatsView splits
/// at 1000 points wide), and never so small the layout falls apart.
private struct MacWindowSize: UIViewRepresentable {
    func makeUIView(context: Context) -> UIView { Probe() }
    func updateUIView(_ view: UIView, context: Context) {}

    final class Probe: UIView {
        override func didMoveToWindow() {
            super.didMoveToWindow()
            guard let scene = window?.windowScene,
                  let limits = scene.sizeRestrictions else { return }
            // No "Conn" in the middle of the title bar: the sidebar says
            // where you are, as in Mail.
            scene.titlebar?.titleVisibility = .hidden
            limits.minimumSize = CGSize(width: 480, height: 520)
            if scene.coordinateSpace.bounds.width < 1100 {
                scene.requestGeometryUpdate(.Mac(systemFrame: CGRect(x: 120, y: 80, width: 1280, height: 820)))
            }
        }
    }
}
#endif
