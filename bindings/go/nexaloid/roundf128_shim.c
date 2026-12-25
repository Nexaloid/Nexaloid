//go:build windows && nexaloid_zig_reference

// Windows-only compatibility shim.
//
// Zig 0.17's compiler-rt (linked into the static archive) calls `roundf128`, a
// compiler-rt-internal name for `_Float128 round(_Float128)`. MinGW's libquadmath exports the
// C23 spelling `roundq`, not `roundf128`, so a static link fails with "undefined reference to
// roundf128". Providing the alias keeps every platform on the same static-linking contract: a
// consumer needs no DLL and no PATH change.
#ifdef _WIN32
#include <quadmath.h>

__float128 roundf128(__float128 value) {
    return roundq(value);
}
#endif
