import SwiftUI
import UIKit

/// SPEC §8 design tokens, each with a light twin: the app follows the
/// system appearance.
///
/// The mockups name Geist for UI and JetBrains Mono for hosts, paths, times
/// and code. Neither is bundled yet, so UI text is the system font and
/// `Theme.mono` is SF Mono; swapping in the real faces is one change here.
enum Theme {
    static let bg = Color(light: 0xFFFFFF, dark: 0x0C0D10)
    static let list = Color(light: 0xF6F6F7, dark: 0x101216)
    static let surface = Color(light: 0xF6F6F8, dark: 0x121418)
    static let surface2 = Color(light: 0xF0F0F2, dark: 0x15181D)
    static let raised = Color(light: 0xFFFFFF, dark: 0x1A1D24)
    static let header = Color(light: 0xFAFAFB, dark: 0x0E1013)
    static let selected = Color(light: 0xE9EAEE, dark: 0x1E222A)
    static let selectedRing = Color(light: 0xD4D6DC, dark: 0x2E343E)
    static let divider = Color(light: 0xE6E7EA, dark: 0x1E2229)
    static let border = Color(light: 0xD9DBE0, dark: 0x2A2F38)
    static let codeBorder = Color(light: 0xE1E3E8, dark: 0x232831)
    static let chipOn = Color(light: 0xE8E9ED, dark: 0x262B34)
    static let chipOnBorder = Color(light: 0xC8CBD2, dark: 0x3A404B)
    static let bubble = Color(light: 0xF1F2F5, dark: 0x1C2029)
    static let secondaryButton = Color(light: 0xECEDF0, dark: 0x1C1F26)

    static let textStrong = Color(light: 0x1C1D20, dark: 0xF3F5F8)
    static let text = Color(light: 0x25262A, dark: 0xECEEF2)
    static let textSecondary = Color(light: 0x5D636E, dark: 0xA3ABB8)
    static let textMeta = Color(light: 0x777D89, dark: 0x8C95A4)
    static let textChip = Color(light: 0x464B55, dark: 0xC7CDD7)
    static let textReply = Color(light: 0x2E3137, dark: 0xD7DBE2)
    static let textDim = Color(light: 0x51555D, dark: 0xC9CED8)
    static let dot = Color(light: 0xB4B8C0, dark: 0x4A515E)

    static let needsYou = Color(light: 0xE39200, dark: 0xFFB04A)
    static let onNeedsYou = Color(light: 0x1A1206, dark: 0x1A1206)
    static let working = Color(light: 0x2F6FEB, dark: 0x6F9CFF)
    static let workingText = Color(light: 0x2A63D6, dark: 0x8FB2FF)
    static let hostUp = Color(light: 0x2E9E5B, dark: 0x4FBF7E)
    static let hostDarkRing = Color(light: 0xD4503A, dark: 0xE2725F)
    static let hostDarkText = Color(light: 0xC2412D, dark: 0xF0806C)
    static let mode = Color(light: 0x8A4FD8, dark: 0xC79BFF)
    static let claude = Color(light: 0xC9643A, dark: 0xE8956B)
    static let claudeTile = Color(light: 0xF8E7DD, dark: 0x2A2018)

    /// Text that was a fixed near-white on cards and bubbles.
    static let textBright = Color(light: 0x1F2024, dark: 0xE3E7ED)
    static let textSoft = Color(light: 0x3E424A, dark: 0xD0D5DE)
    static let swipeGrey = Color(light: 0x8E939C, dark: 0x3A404B)
    static let swipeGreen = Color(light: 0x2E9E5B, dark: 0x2E6B4A)
    static let fieldPrompt = Color(light: 0x9A9FA8, dark: 0x5A6170)
    static let fieldBorder = Color(light: 0xDADCE1, dark: 0x262B34)
    static let well = Color(light: 0xF4F5F7, dark: 0x0F1114)

    static let primary = Color(light: 0x1C1D20, dark: 0xECEEF2)
    static let onPrimary = Color(light: 0xFFFFFF, dark: 0x0C0D10)

    /// The sizes are iPhone sizes. A Mac app built "Optimize for Mac" draws
    /// points one to one, where Mac text is 13 to the iPhone's 17, so on
    /// the Mac every size comes down to match.
    #if targetEnvironment(macCatalyst)
    static let scale: CGFloat = 0.8
    #else
    static let scale: CGFloat = 1
    #endif

    /// A fixed size (a control's height, an icon) at the same scale.
    static func px(_ size: CGFloat) -> CGFloat { (size * scale).rounded() }

    static func mono(_ size: CGFloat, weight: Font.Weight = .regular) -> Font {
        .system(size: (size * scale).rounded(), weight: weight, design: .monospaced)
    }

    static func ui(_ size: CGFloat, weight: Font.Weight = .regular) -> Font {
        .system(size: (size * scale).rounded(), weight: weight)
    }

    // MARK: Project tiles

    /// SPEC §8 defaults by project name, folded to letters.
    private static let tileDefaults: [String: (UInt32, UInt32)] = [
        "atlas": (0x1F3A37, 0x8FE0D2),
        "acme": (0x2E2A4A, 0xBFB0FF),
        "widgets": (0x43263A, 0xF5AECF),
        "orbit": (0x2C3A22, 0xB7DE8F),
        "northwind": (0x233240, 0x8EC5F0),
        "summit": (0x3A2E26, 0xE9BC9A),
        "personal": (0x2A2F38, 0xD0D5DE),
    ]

    /// (background, letter colour) for a project: the agent's `bg`/`color`,
    /// else the SPEC default for its name, else a muted background derived
    /// from its colour, else Personal's grey.
    static func tile(for project: Project?) -> (Color, Color) {
        let (darkBg, darkFg) = darkTile(for: project)
        let bg = UIColor(darkBg), fg = UIColor(darkFg)
        return (Color(light: lightTile(bg: bg, fg: fg).0, dark: bg),
                Color(light: lightTile(bg: bg, fg: fg).1, dark: fg))
    }

    /// The light twin of a dark tile: its letter colour washed over white
    /// for the background, and darkened for the letter.
    private static func lightTile(bg: UIColor, fg: UIColor) -> (UIColor, UIColor) {
        var r: CGFloat = 0, g: CGFloat = 0, b: CGFloat = 0, a: CGFloat = 0
        fg.getRed(&r, green: &g, blue: &b, alpha: &a)
        let wash = UIColor(red: 1 - (1 - r) * 0.28, green: 1 - (1 - g) * 0.28,
                           blue: 1 - (1 - b) * 0.28, alpha: 1)
        let ink = UIColor(red: r * 0.55, green: g * 0.55, blue: b * 0.55, alpha: 1)
        return (wash, ink)
    }

    private static func darkTile(for project: Project?) -> (Color, Color) {
        guard let project = project else {
            return (Color(hex: 0x2A2F38), Color(hex: 0xD0D5DE))
        }
        let fg = Color(hexString: project.color)
        if let bg = Color(hexString: project.bg), let fg = fg {
            return (bg, fg)
        }
        let folded = project.name.lowercased().filter { $0.isLetter || $0.isNumber }
        let key = project.id.lowercased().filter { $0.isLetter || $0.isNumber }
        if fg == nil, let pair = tileDefaults[key] ?? tileDefaults[folded] {
            return (Color(hex: pair.0), Color(hex: pair.1))
        }
        if let raw = Color.rgb(hexString: project.color) {
            // 22% of the colour over the page background.
            let base: (Double, Double, Double) = (12.0 / 255, 13.0 / 255, 16.0 / 255)
            let mix = 0.22
            let bg = Color(.sRGB,
                           red: base.0 + (raw.0 - base.0) * mix,
                           green: base.1 + (raw.1 - base.1) * mix,
                           blue: base.2 + (raw.2 - base.2) * mix,
                           opacity: 1)
            return (bg, Color(.sRGB, red: raw.0, green: raw.1, blue: raw.2, opacity: 1))
        }
        return (Color(hex: 0x2A2F38), Color(hex: 0xD0D5DE))
    }
}

extension Color {
    /// One colour for light appearance and one for dark, chosen by the
    /// system as it changes.
    init(light: UInt32, dark: UInt32) {
        self.init(light: UIColor(Color(hex: light)), dark: UIColor(Color(hex: dark)))
    }

    init(light: UIColor, dark: UIColor) {
        self.init(uiColor: UIColor { traits in
            traits.userInterfaceStyle == .dark ? dark : light
        })
    }

    init(hex: UInt32) {
        self.init(.sRGB,
                  red: Double((hex >> 16) & 0xFF) / 255,
                  green: Double((hex >> 8) & 0xFF) / 255,
                  blue: Double(hex & 0xFF) / 255,
                  opacity: 1)
    }

    /// "#BFB0FF" or "BFB0FF"; nil for anything else.
    init?(hexString: String) {
        guard let rgb = Color.rgb(hexString: hexString) else { return nil }
        self.init(.sRGB, red: rgb.0, green: rgb.1, blue: rgb.2, opacity: 1)
    }

    static func rgb(hexString: String) -> (Double, Double, Double)? {
        var text = hexString.trimmingCharacters(in: .whitespaces)
        if text.hasPrefix("#") { text.removeFirst() }
        guard text.count == 6, let value = UInt32(text, radix: 16) else { return nil }
        return (Double((value >> 16) & 0xFF) / 255,
                Double((value >> 8) & 0xFF) / 255,
                Double(value & 0xFF) / 255)
    }
}
