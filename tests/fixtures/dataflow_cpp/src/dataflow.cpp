#include "dataflow.h"

int g_total;

int add(int a, int b) {
    int s = a + b;
    return s;
}

int bump(int x) {
    int local = x;
    int q = sizeof(local);
    local += 1;
    Counter c{0};
    c.value = local;
    int *p = &local;
    *p = 5;
    g_total = c.value + add(local, 2);
    return g_total;
}

void A::setX(int v) { x = v; }
int A::getX() const { return x; }

int main() {
    int v = bump(3);
    return v;
}
