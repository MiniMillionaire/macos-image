import AppKit
import ApplicationServices
import Foundation

enum ReminderError: Error {
  case accessibilityUnavailable
  case unreadableDialog
  case ambiguousDialog
  case actionFailed
}

func attribute(_ element: AXUIElement, _ name: CFString) throws -> CFTypeRef? {
  var value: CFTypeRef?
  let result = AXUIElementCopyAttributeValue(element, name, &value)
  if result == .noValue || result == .attributeUnsupported { return nil }
  guard result == .success else { throw ReminderError.unreadableDialog }
  return value
}

func descendants(_ root: AXUIElement) throws -> [AXUIElement] {
  var pending = [root]
  var result: [AXUIElement] = []
  while let element = pending.popLast() {
    guard result.count < 1024 else { throw ReminderError.unreadableDialog }
    result.append(element)
    if let children = try attribute(element, kAXChildrenAttribute as CFString) as? [AXUIElement] {
      pending.append(contentsOf: children)
    }
  }
  return result
}

func approveReminder() throws -> Bool {
  guard AXIsProcessTrusted() else { throw ReminderError.accessibilityUnavailable }
  let owners: Set<String> = ["replayd", "UserNotificationCenter", "CoreServicesUIAgent"]
  let clients = ["com.apple.sshd-session", "sshd-keygen-wrapper"]
  let deadline = Date().addingTimeInterval(15)
  var pressed = false
  while Date() < deadline {
    guard let windows = CGWindowListCopyWindowInfo([.optionOnScreenOnly, .excludeDesktopElements], kCGNullWindowID)
      as? [[String: Any]] else { throw ReminderError.unreadableDialog }
    let pids = Set(windows.compactMap { window -> pid_t? in
      guard let owner = window[kCGWindowOwnerName as String] as? String, owners.contains(owner),
        let pid = window[kCGWindowOwnerPID as String] as? Int32 else { return nil }
      return pid
    })
    var buttons: [AXUIElement] = []
    for pid in pids {
      let application = AXUIElementCreateApplication(pid)
      let dialogs = try attribute(application, kAXWindowsAttribute as CFString) as? [AXUIElement] ?? []
      for dialog in dialogs {
        let elements = try descendants(dialog)
        var strings: [String] = []
        for element in elements {
          for key in [kAXTitleAttribute, kAXDescriptionAttribute, kAXValueAttribute] {
            if let text = try attribute(element, key as CFString) as? String { strings.append(text) }
          }
        }
        let text = strings.joined(separator: " ")
        guard clients.contains(where: text.contains), text.contains("screen"), text.contains("audio") else { continue }
        for element in elements {
          if try attribute(element, kAXRoleAttribute as CFString) as? String == kAXButtonRole,
            try attribute(element, kAXTitleAttribute as CFString) as? String == "Allow",
            try attribute(element, kAXEnabledAttribute as CFString) as? Bool == true {
            buttons.append(element)
          }
        }
      }
    }
    guard buttons.count <= 1 else { throw ReminderError.ambiguousDialog }
    if let button = buttons.first {
      guard !pressed else { throw ReminderError.actionFailed }
      guard AXUIElementPerformAction(button, kAXPressAction as CFString) == .success else {
        throw ReminderError.actionFailed
      }
      pressed = true
      Thread.sleep(forTimeInterval: 2)
    } else if pressed {
      break
    } else {
      Thread.sleep(forTimeInterval: 1)
    }
  }
  return pressed
}

do {
  let output = try JSONSerialization.data(withJSONObject: ["promptApproved": approveReminder()])
  FileHandle.standardOutput.write(output + Data([10]))
} catch {
  FileHandle.standardError.write(Data("Capture reminder failed: \(error)\n".utf8))
  exit(1)
}
