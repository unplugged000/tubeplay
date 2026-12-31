/* ASan/UBSan tests for native/display/tvwindow.c.
 *
 * Covers read_arguments() variadic parsing and MAX_ARGUMENTS bounds,
 * TV-output selection across registries, fullscreen injection and suppression
 * of RetroArch's fullscreen overrides (and pass-through when unset), disconnect
 * state reset, dlsym dispatch, and 64-bit presentation timestamp logging.
 */

#define _GNU_SOURCE
#include <dlfcn.h>
#include <stdbool.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <unistd.h>
#include <wayland-client.h>

#include "presentation-time.h"

static void *fake_dlvsym(void *handle, const char *name, const char *version);
static const char *fake_proxy_get_class(struct wl_proxy *proxy);
static uint32_t fake_proxy_get_version(struct wl_proxy *proxy);
static void fake_feedback_destroy(struct wp_presentation_feedback *f);
void *tvwindow_dlsym(void *restrict handle, const char *restrict name);

#define dlsym tvwindow_dlsym
#define dlvsym fake_dlvsym
#define wl_display_connect tvwindow_wl_display_connect
#define wl_display_disconnect tvwindow_wl_display_disconnect
#define wl_proxy_marshal_flags tvwindow_wl_proxy_marshal_flags
#define wl_proxy_get_class fake_proxy_get_class
#define wl_proxy_get_version fake_proxy_get_version
#define wp_presentation_feedback_destroy fake_feedback_destroy

#include "../../native/display/tvwindow.c"

#undef wp_presentation_feedback_destroy
#undef wl_proxy_get_version
#undef wl_proxy_get_class
#undef wl_proxy_marshal_flags
#undef wl_display_disconnect
#undef wl_display_connect
#undef dlvsym
#undef dlsym

#define CHECK(what) do { \
      if (!(what)) { \
         fprintf(stderr, "%s:%d: not true: %s\n", __FILE__, __LINE__, #what); exit(1); } \
   } while (0)

/* --- Minimal fake Wayland proxy and marshal recorder ------------------------ */

struct fake_proxy
{
   const struct wl_interface *interface;
   uint32_t version;
};

static const struct wl_message registry_methods[] = {
   { "bind", "usun", NULL },
};
static const struct wl_interface fake_registry_iface = {
   .name = "wl_registry", .version = 1, .method_count = 1, .methods = registry_methods
};

static const struct wl_message wm_base_methods[] = {
   { "get_xdg_surface", "no", NULL },
};
static const struct wl_interface fake_wm_base_iface = {
   .name = "xdg_wm_base", .version = 1, .method_count = 1, .methods = wm_base_methods
};

static const struct wl_message xdg_surface_methods[] = {
   { "destroy", "", NULL },
   { "get_toplevel", "n", NULL },
};
static const struct wl_interface fake_xdg_surface_iface = {
   .name = "xdg_surface", .version = 1, .method_count = 2, .methods = xdg_surface_methods
};

static struct wl_message xdg_toplevel_methods[13] = {
   [XDG_TOPLEVEL_SET_FULLSCREEN] = { "set_fullscreen", "?o", NULL },
   [XDG_TOPLEVEL_UNSET_FULLSCREEN] = { "unset_fullscreen", "", NULL },
};
static const struct wl_interface fake_xdg_toplevel_iface = {
   .name = "xdg_toplevel", .version = 3, .method_count = 13, .methods = xdg_toplevel_methods
};

static const struct wl_interface fake_output_iface = { .name = "wl_output", .version = 3 };
static const struct wl_interface fake_surface_iface = { .name = "wl_surface", .version = 4 };

struct call_rec
{
   struct wl_proxy *proxy;
   uint32_t opcode;
   struct wl_object *arg0_obj;
};

static struct call_rec calls[32];
static int call_count;
static struct fake_proxy next_returned[32];
static int next_returned_idx;
static int fake_disp_obj, fake_disp_obj2;
static int disconnects, feedbacks_destroyed;

static const char *fake_proxy_get_class(struct wl_proxy *proxy)
{
   return ((const struct fake_proxy *)proxy)->interface->name;
}

static uint32_t fake_proxy_get_version(struct wl_proxy *proxy)
{
   return ((const struct fake_proxy *)proxy)->version;
}

static void fake_feedback_destroy(struct wp_presentation_feedback *f)
{
   (void)f;
   feedbacks_destroyed++;
}

static struct wl_proxy *fake_marshal(struct wl_proxy *proxy, uint32_t opcode,
                                     const struct wl_interface *interface, uint32_t version,
                                     uint32_t flags, union wl_argument *args)
{
   (void)version; (void)flags;
   if (call_count < (int)(sizeof(calls) / sizeof(calls[0])))
   {
      calls[call_count].proxy = proxy;
      calls[call_count].opcode = opcode;
      calls[call_count].arg0_obj = args ? args[0].o : NULL;
      call_count++;
   }
   if (!interface)
      return NULL;
   CHECK(next_returned_idx < (int)(sizeof(next_returned) / sizeof(next_returned[0])));
   struct fake_proxy *out = &next_returned[next_returned_idx++];
   out->interface = interface;
   out->version = 3;
   return (struct wl_proxy *)out;
}

static struct wl_display *fake_real_connect(const char *name)
{
   (void)name;
   return (struct wl_display *)&fake_disp_obj;
}

static void fake_real_disconnect(struct wl_display *d)
{
   (void)d;
   disconnects++;
}

static void *fake_real_dlsym(void *handle, const char *name)
{
   (void)handle;
   if (!strcmp(name, "wl_proxy_marshal_array_flags"))
      return (void *)fake_marshal;
   if (!strcmp(name, "wl_display_connect"))
      return (void *)fake_real_connect;
   if (!strcmp(name, "wl_display_disconnect"))
      return (void *)fake_real_disconnect;
   return NULL;
}

static void *fake_dlvsym(void *handle, const char *name, const char *version)
{
   (void)handle; (void)name; (void)version;
   return (void *)fake_real_dlsym;
}

/* Helper to exercise read_arguments() with real varargs. */
static void parse_varargs(const char *sig, union wl_argument *out, ...)
{
   va_list ap;
   va_start(ap, out);
   read_arguments(sig, out, ap);
   va_end(ap);
}

/* --- Tests ------------------------------------------------------------------ */

static void test_read_arguments_types_and_cap(void)
{
   union wl_argument out[MAX_ARGUMENTS];
   memset(out, 0, sizeof(out));
   struct wl_array arr = { .size = 8 };
   int dummy_obj = 1, dummy_new = 2;

   /* Empty and metadata-only signatures leave out untouched. */
   out[0].i = 99;
   parse_varargs("", out);
   parse_varargs("3?", out);
   CHECK(out[0].i == 99);

   /* Version digits and '?' nullable markers must be skipped without consuming slots. */
   parse_varargs("2?iufso?nah", out, -7, 42u, (wl_fixed_t)256, "tv",
                 (struct wl_object *)&dummy_obj, (struct wl_object *)&dummy_new, &arr, 9);
   CHECK(out[0].i == -7);
   CHECK(out[1].u == 42u);
   CHECK(out[2].f == (wl_fixed_t)256);
   CHECK(!strcmp(out[3].s, "tv"));
   CHECK(out[4].o == (struct wl_object *)&dummy_obj);
   CHECK(out[5].o == (struct wl_object *)&dummy_new);
   CHECK(out[6].a == &arr);
   CHECK(out[7].h == 9);

   /* More than MAX_ARGUMENTS specifiers must stop at MAX_ARGUMENTS without OOB write. */
   memset(out, 0, sizeof(out));
   parse_varargs("iiiiiiiiiiiiiiiiiiiiiiii", out,
                 1, 2, 3, 4, 5, 6, 7, 8, 9, 10, 11, 12, 13, 14, 15, 16, 17, 18, 19, 20, 21, 22,
                 23, 24);
   CHECK(out[0].i == 1 && out[MAX_ARGUMENTS - 1].i == 20);
}

static void test_window_placement_and_disconnect_reset(void)
{
   setenv("TUBEPLAY_OUTPUT", "1", 1);
   unsetenv("TUBEPLAY_PRESENT_LOG");
   call_count = next_returned_idx = disconnects = 0;

   struct wl_display *d = tvwindow_wl_display_connect(NULL);
   CHECK(d == (struct wl_display *)&fake_disp_obj && display == d);

   struct fake_proxy reg1 = { &fake_registry_iface, 1 };
   struct fake_proxy reg2 = { &fake_registry_iface, 1 };
   struct fake_proxy wm = { &fake_wm_base_iface, 1 };
   struct fake_proxy surf1 = { &fake_surface_iface, 4 };
   struct fake_proxy surf2 = { &fake_surface_iface, 4 };

   /* Output 0 on first registry: not TUBEPLAY_OUTPUT=1. */
   struct wl_proxy *out0 = tvwindow_wl_proxy_marshal_flags(
      (struct wl_proxy *)&reg1, 0, &fake_output_iface, 3, 0, 1u, "wl_output", 3u, NULL);
   CHECK(out0 != NULL && tv_output == NULL);

   /* Second registry binds an output: ignored so it cannot shift output numbering. */
   tvwindow_wl_proxy_marshal_flags(
      (struct wl_proxy *)&reg2, 0, &fake_output_iface, 3, 0, 2u, "wl_output", 3u, NULL);
   CHECK(tv_output == NULL && outputs_seen == 1);

   /* Output 1 on first registry matches TUBEPLAY_OUTPUT=1. */
   struct wl_proxy *out1 = tvwindow_wl_proxy_marshal_flags(
      (struct wl_proxy *)&reg1, 0, &fake_output_iface, 3, 0, 2u, "wl_output", 3u, NULL);
   CHECK(tv_output == out1);

   /* xdg_wm_base.get_xdg_surface records first tv_surface and ignores later surfaces. */
   struct wl_proxy *xdg_surf = tvwindow_wl_proxy_marshal_flags(
      (struct wl_proxy *)&wm, 0, &fake_xdg_surface_iface, 1, 0, NULL, (struct wl_object *)&surf1);
   tvwindow_wl_proxy_marshal_flags(
      (struct wl_proxy *)&wm, 0, &fake_xdg_surface_iface, 1, 0, NULL, (struct wl_object *)&surf2);
   CHECK(tv_surface == (struct wl_surface *)&surf1);

   /* xdg_surface.get_toplevel must immediately inject SET_FULLSCREEN on tv_output. */
   call_count = 0;
   struct wl_proxy *toplevel = tvwindow_wl_proxy_marshal_flags(
      xdg_surf, XDG_SURFACE_GET_TOPLEVEL, &fake_xdg_toplevel_iface, 3, 0, NULL);
   CHECK(toplevel != NULL);
   CHECK(call_count == 2);
   CHECK(calls[0].proxy == xdg_surf && calls[0].opcode == XDG_SURFACE_GET_TOPLEVEL);
   CHECK(calls[1].proxy == toplevel && calls[1].opcode == XDG_TOPLEVEL_SET_FULLSCREEN);
   CHECK(calls[1].arg0_obj == (struct wl_object *)out1);

   /* RetroArch/SDL later trying SET_FULLSCREEN or UNSET_FULLSCREEN must be swallowed. */
   call_count = 0;
   CHECK(tvwindow_wl_proxy_marshal_flags(toplevel, XDG_TOPLEVEL_SET_FULLSCREEN, NULL, 3, 0, NULL)
         == NULL);
   CHECK(tvwindow_wl_proxy_marshal_flags(toplevel, XDG_TOPLEVEL_UNSET_FULLSCREEN, NULL, 3, 0)
         == NULL);
   CHECK(call_count == 0);

   /* Disconnecting another display leaves our state intact; disconnecting ours resets all. */
   tvwindow_wl_display_disconnect((struct wl_display *)&fake_disp_obj2);
   CHECK(display == d && tv_output == out1 && outputs_seen == 2);
   tvwindow_wl_display_disconnect(d);
   CHECK(display == NULL && first_registry == NULL && tv_output == NULL && tv_surface == NULL);
   CHECK(outputs_seen == 0 && disconnects == 2);

   /* Without TUBEPLAY_OUTPUT, fullscreen is neither injected nor swallowed. */
   unsetenv("TUBEPLAY_OUTPUT");
   call_count = 0;
   d = tvwindow_wl_display_connect(NULL);
   tvwindow_wl_proxy_marshal_flags(
      (struct wl_proxy *)&reg1, 0, &fake_output_iface, 3, 0, 1u, "wl_output", 3u, NULL);
   CHECK(tv_output == NULL);
   call_count = 0;
   toplevel = tvwindow_wl_proxy_marshal_flags(
      xdg_surf, XDG_SURFACE_GET_TOPLEVEL, &fake_xdg_toplevel_iface, 3, 0, NULL);
   CHECK(call_count == 1 && calls[0].opcode == XDG_SURFACE_GET_TOPLEVEL);
   tvwindow_wl_proxy_marshal_flags(toplevel, XDG_TOPLEVEL_SET_FULLSCREEN, NULL, 3, 0, NULL);
   CHECK(call_count == 2 && calls[1].opcode == XDG_TOPLEVEL_SET_FULLSCREEN);
   tvwindow_wl_display_disconnect(d);
}

static void test_dlsym_interception(void)
{
   CHECK(tvwindow_dlsym(NULL, "wl_proxy_marshal_flags") == (void *)tvwindow_wl_proxy_marshal_flags);
   CHECK(tvwindow_dlsym(NULL, "wl_display_connect") == (void *)tvwindow_wl_display_connect);
   CHECK(tvwindow_dlsym(NULL, "wl_display_disconnect") == (void *)tvwindow_wl_display_disconnect);
   /* Non-intercepted symbols and RTLD_NEXT both resolve through the underlying dlsym. */
   CHECK(tvwindow_dlsym(NULL, "wl_proxy_marshal_array_flags") == (void *)fake_marshal);
   CHECK(tvwindow_dlsym(RTLD_NEXT, "wl_display_connect") == (void *)fake_real_connect);
}

static void test_presentation_log_callbacks(void)
{
   char path[] = "/tmp/test_tvwindow_log_XXXXXX";
   int fd = mkstemp(path);
   CHECK(fd >= 0);
   present_log = fdopen(fd, "w+");
   CHECK(present_log != NULL);
   feedbacks_destroyed = 0;

   struct frame *f1 = malloc(sizeof(*f1));
   struct frame *f2 = malloc(sizeof(*f2));
   CHECK(f1 != NULL && f2 != NULL);
   f1->number = 7; f1->handed_over = 123456789ll;
   f2->number = 8; f2->handed_over = 234567890ll;

   /* Non-zero upper 32-bit seconds word (tv_sec_hi = 1, tv_sec_lo = 2) exercises 64-bit shift. */
   on_presented(f1, (struct wp_presentation_feedback *)&fake_disp_obj, 1u, 2u, 500u, 16683350u, 0,
                0, 8u);
   on_discarded(f2, (struct wp_presentation_feedback *)&fake_disp_obj);
   fflush(present_log);
   rewind(present_log);

   char out[256] = {0};
   size_t got = fread(out, 1, sizeof(out) - 1, present_log);
   out[got] = '\0';
   fclose(present_log);
   present_log = NULL;
   unlink(path);

   CHECK(!strcmp(out, "7 123456789 4294967298000000500 16683350 8\n8 234567890 0 0 0\n"));
   CHECK(feedbacks_destroyed == 2);
}

int main(void)
{
   test_read_arguments_types_and_cap();
   test_window_placement_and_disconnect_reset();
   test_dlsym_interception();
   test_presentation_log_callbacks();
   return 0;
}
