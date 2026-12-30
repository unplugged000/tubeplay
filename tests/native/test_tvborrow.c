/* The part of tvborrow.c that puts the TV's dithering back, without a TV.
 *
 * It includes the program's source, and stands in for the kernel.
 * tests/test_tvborrow.py builds and runs it.
 */

#define _GNU_SOURCE
#include <errno.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/ioctl.h>
#include <drm.h>
#include <drm_mode.h>

static int fake_ioctl(int fd, unsigned long request, void *argument);
#define ioctl fake_ioctl
#define main tvborrow_main
#include "../../native/display/tvborrow.c"
#undef main

#define CHECK(what) do { \
      if (!(what)) { \
         fprintf(stderr, "%s:%d: not true: %s\n", __FILE__, __LINE__, #what); exit(1); } \
   } while (0)

static bool can_dither;
static uint64_t mode; /* 0 is auto, 1 is off. */
static int changes;

static int fake_ioctl(int fd, unsigned long request, void *argument)
{
   (void)fd;
   if (request == DRM_IOCTL_MODE_OBJ_GETPROPERTIES)
   {
      struct drm_mode_obj_get_properties *list = argument;
      uint32_t *ids = (uint32_t *)(uintptr_t)list->props_ptr;
      uint64_t *values = (uint64_t *)(uintptr_t)list->prop_values_ptr;
      ids[0] = 2;
      values[0] = 0;
      ids[1] = 3;
      values[1] = mode;
      list->count_props = can_dither ? 2 : 1;
   }
   else if (request == DRM_IOCTL_MODE_GETPROPERTY)
   {
      struct drm_mode_get_property *property = argument;
      strcpy(property->name, property->prop_id == 3 ? "dithering mode" : "DPMS");
   }
   else if (request == DRM_IOCTL_MODE_OBJ_SETPROPERTY)
   {
      struct drm_mode_obj_set_property *set = argument;
      CHECK(set->prop_id == 3);
      mode = set->value;
      changes++;
   }
   return 0;
}

/* Borrow a TV in one mode, let the game set another, and give it back. */
static void play(uint64_t before, uint64_t during)
{
   dithering = 0;
   changes = 0;
   mode = before;
   read_dithering(&dithering_before);
   mode = during;
   restore_dithering();
}

int main(void)
{
   can_dither = true;
   play(0, 1);
   CHECK(mode == 0 && changes == 1);
   play(4, 1); /* Whatever it was, not only "auto". */
   CHECK(mode == 4 && changes == 1);
   play(1, 1); /* Nothing to put back. */
   CHECK(mode == 1 && changes == 0);
   can_dither = false; /* Other drivers. */
   play(0, 0);
   CHECK(changes == 0);
   return 0;
}
