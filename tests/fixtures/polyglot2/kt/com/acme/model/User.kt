package com.acme.model

/**
 * A user of the system.
 */
data class User(val id: Int, val name: String) {
    fun label(): String = "$id:$name"

    companion object {
        const val MAX_NAME = 64

        fun anonymous(): User = User(0, "anon")
    }
}

enum class Role { ADMIN, GUEST }

typealias UserList = List<User>
