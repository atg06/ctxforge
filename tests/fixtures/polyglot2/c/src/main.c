#include "../include/util.h"

int main(int argc, char **argv)
{
    Point p = {1, 2};
    return add(p.x, SQUARE(p.y));
}
