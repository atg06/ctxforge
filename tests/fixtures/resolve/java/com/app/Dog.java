package com.app;

public class Dog extends Base {
    public String speak() { return "woof"; }
    public int run() { return super.run() + 1; }
}
