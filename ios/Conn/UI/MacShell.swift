import SwiftUI

/// What the chat list is showing: everything, or one slice of it. The Mac
/// sidebar picks one; on the phone it is always `.all` and the chips do the
/// narrowing.
enum ChatScope: Hashable {
    case all, needsYou, starred, project(String)
}

#if targetEnvironment(macCatalyst)
/// The Mac: a sidebar in place of the tab bar, the way Mac mail and chat
/// apps are laid out -- Chats, Needs you, Starred, Notes and Servers, then
/// every project with its chat count -- and the chosen thing beside it.
@MainActor
struct MacShell: View {
    @EnvironmentObject private var model: AppModel
    @State private var item: SidebarItem? = .chats(.all)

    enum SidebarItem: Hashable {
        case chats(ChatScope), notes, hosts
    }

    var body: some View {
        NavigationSplitView {
            sidebar
                .navigationSplitViewColumnWidth(min: 190, ideal: 220, max: 300)
        } detail: {
            detail
        }
        .onChange(of: model.tab) { _, tab in follow(tab) }
        .onChange(of: item) { _, now in
            switch now {
            case .notes: model.tab = .notes
            case .hosts: model.tab = .hosts
            default: model.tab = .chats
            }
        }
        .sheet(item: $model.compose) { request in
            NewSheet(request: request)
                .presentationBackground(Theme.surface2)
        }
    }

    private var sidebar: some View {
        List(selection: $item) {
            Section {
                entry("Chats", "bubble.left.and.bubble.right", count: model.chats.count)
                    .tag(SidebarItem.chats(.all))
                entry("Needs you", "exclamationmark.bubble", count: model.needsYouCount,
                      tint: model.needsYouCount > 0 ? Theme.needsYou : nil)
                    .tag(SidebarItem.chats(.needsYou))
                entry("Starred", "star", count: model.chats.filter(\.starred).count)
                    .tag(SidebarItem.chats(.starred))
                entry("Notes", "doc.text", count: model.notes.filter(\.isOpen).count)
                    .tag(SidebarItem.notes)
                entry("Servers", "server.rack", count: model.hosts.count,
                      tint: model.hostsDark > 0 ? Theme.hostDarkText : nil)
                    .tag(SidebarItem.hosts)
            }
            Section("Projects") {
                ForEach(model.recentProjects) { project in
                    HStack(spacing: 8) {
                        ProjectTile(project: project, size: 20)
                        Text(project.name)
                            .font(Theme.ui(16))
                            .foregroundStyle(Theme.text)
                            .lineLimit(1)
                        Spacer(minLength: 4)
                        count(model.chats.filter { $0.project == project.id }.count, tint: nil)
                    }
                    .tag(SidebarItem.chats(.project(project.id)))
                }
            }
        }
        .listStyle(.sidebar)
        .safeAreaInset(edge: .bottom, spacing: 0) {
            LinkLine()
                .padding(.horizontal, 12)
        }
    }

    private func entry(_ title: String, _ icon: String, count n: Int, tint: Color? = nil) -> some View {
        HStack(spacing: 8) {
            Image(systemName: icon)
                .font(.system(size: 13))
                .foregroundStyle(Theme.textSecondary)
                .frame(width: 20)
            Text(title)
                .font(Theme.ui(16))
                .foregroundStyle(Theme.text)
            Spacer(minLength: 4)
            count(n, tint: tint)
        }
    }

    @ViewBuilder
    private func count(_ n: Int, tint: Color?) -> some View {
        if n > 0 {
            Text(String(n))
                .font(Theme.mono(13))
                .foregroundStyle(tint ?? Theme.textMeta)
                .padding(.horizontal, 6)
                .padding(.vertical, 1)
                .background((tint ?? Theme.textMeta).opacity(0.12), in: Capsule())
        }
    }

    @ViewBuilder
    private var detail: some View {
        switch item ?? .chats(.all) {
        case .chats(let scope):
            ChatsTab(scope: scope).id(scope)
        case .notes:
            NotesTab()
        case .hosts:
            HostsTab()
        }
    }

    /// ⌘1-3 and anything else that sets the tab moves the sidebar too.
    private func follow(_ tab: AppTab) {
        switch tab {
        case .notes: if item != .notes { item = .notes }
        case .hosts: if item != .hosts { item = .hosts }
        case .chats:
            if case .chats = item {} else { item = .chats(.all) }
        }
    }
}
#endif
