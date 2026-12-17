package com.acme.service

import com.acme.model.User
import com.acme.model.Role as UserRole
import com.acme.util.*

const val DEFAULT_LIMIT = 10

interface UserRepo {
    fun find(name: String): User?
    fun save(user: User)
}

/**
 * In-memory service.
 */
class UserService(private val repo: UserRepo) {
    // Finds a user.
    fun find(name: String): User? {
        return repo.find(name)
    }

    private fun audit(user: User) {
        println(user.label())
    }

    class Cache {
        fun clear() {}
    }
}

object Registry {
    fun register(service: UserService) {}
}

fun String.shout(): String = this.uppercase()

fun topLevel(a: Int): Int {
    return a + DEFAULT_LIMIT
}
