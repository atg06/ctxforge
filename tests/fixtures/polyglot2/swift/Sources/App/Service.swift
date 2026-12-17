import Foundation
import Models

class UserService: UserRepo {
    func find(_ name: String) -> User? {
        return nil
    }

    static func make() -> UserService {
        return UserService()
    }

    deinit {}
}

extension User {
    func shout() -> String {
        return label().uppercased()
    }
}

actor Counter {
    func inc() {}
}

func topLevel(_ a: Int) -> Int {
    return a + maxNameLength
}
