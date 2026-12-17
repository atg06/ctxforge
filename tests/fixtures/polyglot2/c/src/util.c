#include <stdio.h>
#include "util.h"

struct Node {
    int v;
    struct Node *next;
};

enum Color { RED, GREEN };

typedef int myint;

static const int LIMIT = 5;

/**
 * Adds two numbers.
 */
int add(int a, int b)
{
    return a + b;
}

static void helper2(void) { printf("x"); }

void helper(void)
{
    helper2();
}
