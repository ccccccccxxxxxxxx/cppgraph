#include "api.h"
#include <cstring>

extern "C" void OSTaskCreate(void (*entry)(void *), void *arg);

void task_entry(void *arg) { (void)arg; }

void start(void *arg) { OSTaskCreate(task_entry, arg); }

void uses_builtin(int x) { (void)__builtin_clz((unsigned)x); }

void missing_target() { (void)std::strlen("x"); }

void a() {}
void b() {}
void c() {}
void d() {}
void e() {}
void f() {}
void g() {}
void h() {}
void i() {}
void j() {}

void hub() {
    a(); b(); c(); d(); e();
    f(); g(); h(); i(); j();
}
