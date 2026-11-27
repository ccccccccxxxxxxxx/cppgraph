#include "derived.h"

Derived::~Derived() {}

int Derived::f(int x) {
    return Base::f(x) + x;
}
