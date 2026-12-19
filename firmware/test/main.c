#include "check.h"

int xu_failures;
int xu_checks;

int main(void) {
  void (*const suites[])(void) = {test_descriptors, test_identify, test_control,
                                  test_command,     test_engine,   test_bus,
                                  test_guards,      test_iec,      test_fast};
  const unsigned count = sizeof(suites) / sizeof(suites[0]);
  for (unsigned i = 0; i < count; i++) {
    suites[i]();
    fprintf(stderr, "[%u/%u] suites, %d checks, %d failures\n", i + 1, count,
            xu_checks, xu_failures);
  }
  return xu_failures ? 1 : 0;
}
