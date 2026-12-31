/* Shared memory layout between tubeplay/play/overlay.py, native/display/tvoverlay.c,
 * native/libretro/coreoptions.c, and native/stage/tvstage.c. */

#ifndef TVOVERLAY_H
#define TVOVERLAY_H

#include <stddef.h>
#include <stdint.h>

#define OVERLAY_MAGIC 0x54504F56u /* "TPOV" */
#define OVERLAY_W 320u
#define OVERLAY_H 240u
#define CAPTURE_W 160u
#define CAPTURE_H 120u
#define MENU_BYTES (OVERLAY_W * OVERLAY_H * 4u)
#define CAPTURE_BYTES (CAPTURE_W * CAPTURE_H * 4u)
#define OVERLAY_HEADER_BYTES 64u

#define OVERLAY_HEADER_FIELDS \
   uint32_t magic;            \
   uint32_t visible;          \
   uint32_t generation;       \
   uint32_t menu_x;           \
   uint32_t menu_y;           \
   uint32_t menu_w;           \
   uint32_t menu_h;           \
   uint32_t capture_req;      \
   uint32_t capture_gen;      \
   uint32_t capture_x;        \
   uint32_t capture_y;        \
   uint32_t capture_w;        \
   uint32_t capture_h;        \
   uint32_t core_frames;      \
   uint32_t options_gen;      \
   uint32_t disc_wanted;

struct overlay_header
{
   OVERLAY_HEADER_FIELDS
};

struct overlay_shm
{
   OVERLAY_HEADER_FIELDS
   uint8_t menu_pixels[MENU_BYTES];
   uint8_t capture_pixels[CAPTURE_BYTES];
};

_Static_assert(sizeof(struct overlay_header) == OVERLAY_HEADER_BYTES,
               "overlay_header must match OVERLAY_HEADER_BYTES");
_Static_assert(offsetof(struct overlay_shm, menu_pixels) == OVERLAY_HEADER_BYTES,
               "menu_pixels must follow the header immediately");
_Static_assert(offsetof(struct overlay_shm, capture_pixels) == OVERLAY_HEADER_BYTES + MENU_BYTES,
               "capture_pixels must follow menu_pixels immediately");

#endif
