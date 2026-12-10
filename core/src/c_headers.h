#ifndef NEXALOID_C_HEADERS_H
#define NEXALOID_C_HEADERS_H

// The C surface the Zig core needs. Zig 0.17 removed `@cImport`, so the include set is
// translated by the build system and imported as the `c` module.
#ifdef _WIN32
#include <stdio.h>
#include <string.h>
#include <windows.h>
#else
#include <stdio.h>
#include <string.h>
#include <fcntl.h>
#include <unistd.h>
#include <sys/mman.h>
#include <sys/stat.h>
#endif

#endif
