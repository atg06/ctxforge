#include "shape.hpp"
#include "../include/shape.hpp"

class Circle {
public:
    double area() const;
    void grow(int by) { r_ += by; }
private:
    int r_;
};

double Circle::area() const { return 3.14 * r_ * r_; }

void Foo::bar(int a) { grow(a); }

int main(int argc, char** argv) { return 0; }
