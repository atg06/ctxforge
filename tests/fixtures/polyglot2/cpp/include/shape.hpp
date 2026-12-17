#pragma once
#include <vector>

namespace geo {

/// Base shape.
template <typename T>
class Shape {
public:
    Shape() {}
    virtual ~Shape() {}
    virtual double area() const = 0;
    int id() const { return id_; }
    bool operator==(const Shape& o) const { return id_ == o.id_; }

private:
    int id_ = 0;
};

struct Point { int x; int y; };

enum class Kind { A, B };

using Points = std::vector<Point>;

constexpr double PI = 3.14159;

}  // namespace geo
