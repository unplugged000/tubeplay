/* Keeps the libraries that a recomp opens apart from the game's own functions.
 *
 * GoldenEye 007 brings functions of the Nintendo 64 along, and some have the names of
 * functions in the C library, such as strncpy. Linux gives every library the first
 * function of that name, which is the game's. Vulkan's loader then writes over its
 * memory with that one, and the game crashes while it opens its window.
 *
 * With this library in LD_PRELOAD, what the game opens while it runs looks for
 * functions in its own libraries first. */

#define _GNU_SOURCE
#include <dlfcn.h>
#include <stddef.h>

void *dlopen(const char *name, int mode)
{
   static void *(*real)(const char *, int);
   if (!real)
      real = (void *(*)(const char *, int))dlsym(RTLD_NEXT, "dlopen");
   return real(name, name ? mode | RTLD_DEEPBIND : mode);
}
