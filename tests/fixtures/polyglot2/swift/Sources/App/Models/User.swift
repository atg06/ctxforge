import Foundation

let maxNameLength = 64

/// A user of the system.
public struct User {
    var id: Int
    var name: String

    init(id: Int, name: String) {
        self.id = id
        self.name = name
    }

    /// Display label.
    func label() -> String {
        return "\(id):\(name)"
    }
}

protocol UserRepo {
    func find(_ name: String) -> User?
}

enum Role {
    case admin, guest

    func isAdmin() -> Bool { return self == .admin }
}

typealias UserList = [User]
