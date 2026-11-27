#pragma once

#include "base.h"

struct Derived : Base {
    ~Derived() override;
    int f(int x) override;
};
