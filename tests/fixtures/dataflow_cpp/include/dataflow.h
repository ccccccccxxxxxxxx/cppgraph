#pragma once
int add(int a, int b);
int bump(int x);
struct Counter { int value; };
struct A {
    int x;
    void setX(int v);
    int getX() const;
};
extern int g_total;
