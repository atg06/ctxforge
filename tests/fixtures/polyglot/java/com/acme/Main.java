package com.acme;

import com.acme.model.User;
import java.util.List;
import static com.acme.model.User.name;

/**
 * Entry point.
 */
public class Main {
    public static final int LIMIT = 5;

    /** Runs. */
    @Override
    public void run(int a, String b) {
        helper(a);
        new User();
    }

    private static int helper(int a) {
        return a;
    }

    interface Inner {
        void act();
    }
}

enum Mode { ON, OFF }
