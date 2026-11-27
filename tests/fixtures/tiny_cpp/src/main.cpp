#include "derived.h"
#include "helper.h"

int main() {
    Base* b = new Derived();
    int r = b->f(1);
    delete b;
    return r + helper(2);
}
