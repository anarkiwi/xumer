ASSERT(!DEFINED(malloc) && !DEFINED(calloc) && !DEFINED(realloc) && !DEFINED(free),
       "heap allocation invalidates the static SRAM budget")
