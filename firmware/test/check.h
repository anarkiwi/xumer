/* A minimal test harness: CHECK records failures, main reports them. */
#ifndef XU_CHECK_H
#define XU_CHECK_H

#include <stdio.h>

extern int xu_failures;
extern int xu_checks;

#define CHECK(cond)                                                            \
  do {                                                                         \
    xu_checks++;                                                               \
    if (!(cond)) {                                                             \
      xu_failures++;                                                           \
      fprintf(stderr, "%s:%d: CHECK(%s) failed\n", __FILE__, __LINE__, #cond); \
    }                                                                          \
  } while (0)

#define CHECK_EQ(a, b) CHECK((long long)(a) == (long long)(b))

void test_descriptors(void);
void test_identify(void);
void test_control(void);
void test_command(void);
void test_engine(void);
void test_bus(void);
void test_guards(void);
void test_iec(void);
void test_fast(void);

#endif
