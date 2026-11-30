#include "dataflow.h"

int useA(A* a, int value) {
    a->setX(value);
    return a->getX();
}
