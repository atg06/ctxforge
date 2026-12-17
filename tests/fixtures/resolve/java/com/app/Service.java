package com.app;

import com.app.util.Text;

public class Service extends Dog {
    private Client client;
    private Cache cache = new Cache();

    public Service(Client client) {
        this.client = client;
    }

    public void go() {
        this.speak();
        this.helper();
        super.run();
        this.client.get("u");
        this.cache.close();
        Text.slugify("x");
        System.out.println("x");
    }

    public static void build(Client c) {
        Dog d = new Dog();
        d.speak();
        c.get("u");
        Cache k = new Cache();
        k.get("k");
    }
}
