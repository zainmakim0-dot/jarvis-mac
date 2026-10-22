import Foundation
import Security

/// Generic passwords in the login Keychain, written and read by Jarvis.app itself. Items an app creates
/// through the Security framework trust only that app (by its code signature), so Jarvis reads them without
/// a prompt and no other program can — unlike items made with the `security` command-line tool.
enum Keychain {
    static let gmailService = "Jarvis Gmail"

    static func read(service: String, account: String) -> String? {
        let q: [String: Any] = [kSecClass as String: kSecClassGenericPassword,
                                kSecAttrService as String: service,
                                kSecAttrAccount as String: account,
                                kSecReturnData as String: true,
                                kSecMatchLimit as String: kSecMatchLimitOne]
        var out: CFTypeRef?
        guard SecItemCopyMatching(q as CFDictionary, &out) == errSecSuccess, let data = out as? Data else { return nil }
        return String(data: data, encoding: .utf8)
    }

    @discardableResult
    static func save(service: String, account: String, secret: String) -> Bool {
        let data = Data(secret.utf8)
        let match: [String: Any] = [kSecClass as String: kSecClassGenericPassword,
                                    kSecAttrService as String: service,
                                    kSecAttrAccount as String: account]
        // always a fresh item: an existing one (e.g. made by another tool) could carry a looser access list,
        // and updating it would keep that list; a new item made here trusts only Jarvis.app
        SecItemDelete(match as CFDictionary)
        var add = match
        add[kSecValueData as String] = data
        add[kSecAttrLabel as String] = service
        add[kSecAttrDescription as String] = "Saved by Jarvis on this Mac"
        return SecItemAdd(add as CFDictionary, nil) == errSecSuccess
    }

    static func delete(service: String, account: String? = nil) {
        var q: [String: Any] = [kSecClass as String: kSecClassGenericPassword, kSecAttrService as String: service]
        if let account { q[kSecAttrAccount as String] = account }
        SecItemDelete(q as CFDictionary)
    }
}
