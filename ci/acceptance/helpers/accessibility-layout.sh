#!/bin/bash
set -euo pipefail
export PATH=/usr/bin:/bin:/usr/sbin:/sbin

work=$(mktemp -d /private/tmp/miso-accessibility.XXXXXXXX)
document="$work/layout.txt"
trap 'rm -f "$document"; rmdir "$work"' EXIT
printf 'Offline accessibility layout %s' "${work##*/}" > "$document"

xcrun swift - "$document" <<'SWIFT'
import AppKit
import ApplicationServices

func fail(_ message: String) -> NSError {
    NSError(domain: "AccessibilityAcceptance", code: 1, userInfo: [NSLocalizedDescriptionKey: message])
}

func attribute(_ element: AXUIElement, _ name: String) -> CFTypeRef? {
    var result: CFTypeRef?
    return AXUIElementCopyAttributeValue(element, name as CFString, &result) == .success ? result : nil
}

func containsTextArea(_ element: AXUIElement, text: String, depth: Int = 5) -> Bool {
    if attribute(element, kAXRoleAttribute) as? String == kAXTextAreaRole,
       attribute(element, kAXValueAttribute) as? String == text,
       let value = attribute(element, kAXSizeAttribute), CFGetTypeID(value) == AXValueGetTypeID() {
        var size = CGSize.zero
        return AXValueGetValue(value as! AXValue, .cgSize, &size) && size.width > 0 && size.height > 0
    }
    guard depth > 0 else { return false }
    let children = attribute(element, kAXChildrenAttribute) as? [AXUIElement] ?? []
    return children.contains { containsTextArea($0, text: text, depth: depth - 1) }
}

func checkLayout(_ document: URL) async throws {
    guard AXIsProcessTrusted() else { throw fail("The guest acceptance process lacks Accessibility access") }
    let text = try String(contentsOf: document, encoding: .utf8)
    let identifier = "com.apple.TextEdit"
    let workspace = NSWorkspace.shared
    guard let url = workspace.urlForApplication(withBundleIdentifier: identifier) else { throw fail("TextEdit is unavailable") }
    let existing = NSRunningApplication.runningApplications(withBundleIdentifier: identifier).map(\.processIdentifier)
    let configuration = NSWorkspace.OpenConfiguration()
    configuration.createsNewApplicationInstance = true
    configuration.activates = false
    configuration.addsToRecentItems = false
    let app = try await workspace.open([document], withApplicationAt: url, configuration: configuration)
    guard app.bundleIdentifier == identifier, !existing.contains(app.processIdentifier) else {
        throw fail("TextEdit did not launch a dedicated instance")
    }
    defer { if !app.isTerminated { app.forceTerminate() } }
    let process = AXUIElementCreateApplication(app.processIdentifier)
    var matched = false
    for _ in 0..<40 {
        let windows = attribute(process, kAXWindowsAttribute) as? [AXUIElement] ?? []
        if windows.contains(where: { attribute($0, kAXRoleAttribute) as? String == kAXWindowRole && containsTextArea($0, text: text) }) {
            matched = true
            break
        }
        try await Task.sleep(nanoseconds: 250_000_000)
    }
    if !app.isTerminated { app.terminate() }
    for _ in 0..<20 where !app.isTerminated {
        try await Task.sleep(nanoseconds: 250_000_000)
    }
    guard app.isTerminated else { throw fail("The dedicated TextEdit instance did not exit") }
    guard matched else { throw fail("The dedicated TextEdit window did not expose a visible AX text area with the expected document contents") }
    print("ACCESSIBILITY_LAYOUT=AXWindow/AXTextArea")
}

do {
    try await checkLayout(URL(fileURLWithPath: CommandLine.arguments[1]))
} catch {
    FileHandle.standardError.write(Data("\(error.localizedDescription)\n".utf8))
    exit(1)
}
SWIFT
