/* Opens a program's windows on the TV, and measures when its frames appear.
 *
 * RetroArch and SDL, which draws the TV browser, create their window first and
 * ask for fullscreen later. GNOME then moves the window to the main monitor.
 * This library, loaded with LD_PRELOAD, asks for fullscreen on the TV before a
 * window appears for the first time.
 *
 *   TUBEPLAY_OUTPUT        position of the TV in the compositor's list, from 0
 *   TUBEPLAY_PRESENT_LOG   optional file for the time each frame was shown
 *
 * The log is for the test core, which calls tubeplay_next_frame() right before
 * it hands over a frame. Each line is: the frame's number, the CLOCK_MONOTONIC
 * time of that call, the time the frame was shown, the refresh period, and the
 * presentation flags (8 means shown without a copy). Times are nanoseconds. A
 * frame that was never shown has zeros.
 */

#define _GNU_SOURCE
#include <dlfcn.h>
#include <poll.h>
#include <pthread.h>
#include <stdarg.h>
#include <stdbool.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/eventfd.h>
#include <time.h>
#include <unistd.h>
#include <wayland-client.h>

#include "presentation-time.h"

#define MAX_ARGUMENTS 20
#define XDG_SURFACE_GET_TOPLEVEL 1
#define XDG_TOPLEVEL_SET_FULLSCREEN 11
#define XDG_TOPLEVEL_UNSET_FULLSCREEN 12

typedef struct wl_proxy *(*marshal_fn)(struct wl_proxy *, uint32_t, const struct wl_interface *,
                                       uint32_t, uint32_t, union wl_argument *);

static marshal_fn marshal;
static struct wl_registry *first_registry;
static struct wl_proxy *tv_output;
static struct wl_surface *tv_surface;
static int outputs_seen;

static struct wl_display *display;
static struct wl_event_queue *probe_queue;
static struct wl_registry *probe_registry;
static struct wp_presentation *presentation;
static FILE *present_log;
static pthread_t probe_thread;
static bool probe_running;
static int probe_stop_fd = -1;

static int wanted_output(void)
{
   const char *value = getenv("TUBEPLAY_OUTPUT");
   return value ? atoi(value) : -1;
}

static const char *interface_name(struct wl_proxy *proxy)
{
   return wl_proxy_get_class(proxy);
}

static const char *signature_of(struct wl_proxy *proxy, uint32_t opcode)
{
   /* A proxy starts with a pointer to its interface. */
   const struct wl_interface *interface = *(const struct wl_interface **)proxy;
   return interface->methods[opcode].signature;
}

static void read_arguments(const char *signature, union wl_argument *out, va_list list)
{
   int count = 0;
   for (; *signature && count < MAX_ARGUMENTS; signature++)
      switch (*signature)
      {
         case 'i': out[count++].i = va_arg(list, int32_t); break;
         case 'u': out[count++].u = va_arg(list, uint32_t); break;
         case 'f': out[count++].f = va_arg(list, wl_fixed_t); break;
         case 's': out[count++].s = va_arg(list, const char *); break;
         case 'o': out[count++].o = va_arg(list, struct wl_object *); break;
         case 'n': out[count++].o = va_arg(list, struct wl_object *); break;
         case 'a': out[count++].a = va_arg(list, struct wl_array *); break;
         case 'h': out[count++].h = va_arg(list, int32_t); break;
         default: break; /* A version number or the "may be null" mark. */
      }
}

static int64_t now(void)
{
   struct timespec at;
   clock_gettime(CLOCK_MONOTONIC, &at);
   return (int64_t)at.tv_sec * 1000000000 + at.tv_nsec;
}

struct frame { long number; int64_t handed_over; };

static void on_sync(void *data, struct wp_presentation_feedback *feedback, struct wl_output *output)
{
   (void)data; (void)feedback; (void)output;
}

static void on_presented(void *data, struct wp_presentation_feedback *feedback, uint32_t high,
                         uint32_t low, uint32_t nanoseconds, uint32_t refresh, uint32_t seq_high,
                         uint32_t seq_low, uint32_t flags)
{
   struct frame *frame = data;
   int64_t shown = (((int64_t)high << 32) | low) * 1000000000 + nanoseconds;
   (void)seq_high; (void)seq_low;
   fprintf(present_log, "%ld %lld %lld %u %u\n", frame->number, (long long)frame->handed_over,
           (long long)shown, refresh, flags);
   free(frame);
   wp_presentation_feedback_destroy(feedback);
}

static void on_discarded(void *data, struct wp_presentation_feedback *feedback)
{
   struct frame *frame = data;
   fprintf(present_log, "%ld %lld 0 0 0\n", frame->number, (long long)frame->handed_over);
   free(frame);
   wp_presentation_feedback_destroy(feedback);
}

static const struct wp_presentation_feedback_listener feedback_listener = {
   on_sync, on_presented, on_discarded
};

static void on_global(void *data, struct wl_registry *registry, uint32_t name,
                      const char *interface, uint32_t version)
{
   (void)data; (void)version;
   if (!strcmp(interface, wp_presentation_interface.name))
      presentation = wl_registry_bind(registry, name, &wp_presentation_interface, 1);
}

static void on_global_remove(void *data, struct wl_registry *registry, uint32_t name)
{
   (void)data; (void)registry; (void)name;
}

static const struct wl_registry_listener registry_listener = { on_global, on_global_remove };

static void *read_events(void *unused)
{
   (void)unused;
   struct wl_display *conn = display;
   while (conn)
   {
      while (wl_display_prepare_read_queue(conn, probe_queue))
         if (wl_display_dispatch_queue_pending(conn, probe_queue) < 0)
            return NULL;
      wl_display_flush(conn);
      struct pollfd wait[] = {
         { .fd = wl_display_get_fd(conn), .events = POLLIN },
         { .fd = probe_stop_fd, .events = POLLIN },
      };
      int ready = poll(wait, 2, -1);
      if (ready > 0 && (wait[0].revents & POLLIN) && !(wait[1].revents & POLLIN))
      {
         if (wl_display_read_events(conn) < 0)
            return NULL;
         if (wl_display_dispatch_queue_pending(conn, probe_queue) < 0)
            return NULL;
         fflush(present_log);
      }
      else
      {
         wl_display_cancel_read(conn);
         if (ready < 0 || (wait[1].revents & POLLIN) || (wait[0].revents & (POLLERR | POLLHUP)))
            return NULL;
      }
   }
   return NULL;
}

static void stop_probe(void)
{
   if (probe_running)
   {
      if (probe_stop_fd >= 0)
         (void)eventfd_write(probe_stop_fd, 1);
      pthread_join(probe_thread, NULL);
      probe_running = false;
   }
   if (probe_stop_fd >= 0)
   {
      close(probe_stop_fd);
      probe_stop_fd = -1;
   }
   if (presentation)
   {
      wp_presentation_destroy(presentation);
      presentation = NULL;
   }
   if (probe_registry)
   {
      wl_registry_destroy(probe_registry);
      probe_registry = NULL;
   }
   if (probe_queue)
   {
      wl_event_queue_destroy(probe_queue);
      probe_queue = NULL;
   }
   if (present_log)
   {
      fclose(present_log);
      present_log = NULL;
   }
}

/* Bind the presentation clock on a queue of our own, away from RetroArch. */
static void start_probe(void)
{
   const char *path = getenv("TUBEPLAY_PRESENT_LOG");
   struct wl_display *wrapper;
   if (!path || !display || present_log || !(present_log = fopen(path, "we")))
      return;
   probe_queue = wl_display_create_queue(display);
   wrapper = wl_proxy_create_wrapper(display);
   wl_proxy_set_queue((struct wl_proxy *)wrapper, probe_queue);
   probe_registry = wl_display_get_registry(wrapper);
   wl_proxy_wrapper_destroy(wrapper);
   wl_registry_add_listener(probe_registry, &registry_listener, NULL);
   wl_display_roundtrip_queue(display, probe_queue);
   if (presentation)
   {
      probe_stop_fd = eventfd(0, EFD_CLOEXEC);
      if (probe_stop_fd >= 0 && !pthread_create(&probe_thread, NULL, read_events, NULL))
         probe_running = true;
      else
         stop_probe();
   }
}

/* Ask when the next frame of the window is shown. */
void tubeplay_next_frame(long number)
{
   struct frame *frame;
   struct wp_presentation *wrapper;
   struct wp_presentation_feedback *feedback;
   if (!presentation || !tv_surface || !(frame = malloc(sizeof(*frame))))
      return;
   wrapper = wl_proxy_create_wrapper(presentation);
   frame->number = number;
   frame->handed_over = now();
   wl_proxy_set_queue((struct wl_proxy *)wrapper, probe_queue);
   feedback = wp_presentation_feedback(wrapper, tv_surface);
   wl_proxy_wrapper_destroy(wrapper);
   wp_presentation_feedback_add_listener(feedback, &feedback_listener, frame);
}

struct wl_display *wl_display_connect(const char *name)
{
   static struct wl_display *(*real)(const char *);
   struct wl_display *connected;
   if (!real)
      real = (struct wl_display * (*)(const char *))dlsym(RTLD_NEXT, "wl_display_connect");
   connected = real(name);
   if (!display)
      display = connected;
   return connected;
}

/* The TV browser closes its connection for each game and opens a new one, which
 * names the monitors again. */
void wl_display_disconnect(struct wl_display *closing)
{
   static void (*real)(struct wl_display *);
   if (!real)
      real = (void (*)(struct wl_display *))dlsym(RTLD_NEXT, "wl_display_disconnect");
   if (closing == display)
   {
      stop_probe();
      display = NULL;
      first_registry = NULL;
      tv_output = NULL;
      tv_surface = NULL;
      outputs_seen = 0;
   }
   real(closing);
}

struct wl_proxy *wl_proxy_marshal_flags(struct wl_proxy *proxy, uint32_t opcode,
                                        const struct wl_interface *interface, uint32_t version,
                                        uint32_t flags, ...)
{
   union wl_argument arguments[MAX_ARGUMENTS] = {0};
   struct wl_proxy *made;
   const char *kind = interface_name(proxy);
   va_list list;

   if (!marshal)
      marshal = (marshal_fn)dlsym(RTLD_NEXT, "wl_proxy_marshal_array_flags");
   if (!marshal)
      return NULL;
   va_start(list, flags);
   read_arguments(signature_of(proxy, opcode), arguments, list);
   va_end(list);

   /* The window stays on the TV, whatever RetroArch asks for later. */
   if (tv_output && !strcmp(kind, "xdg_toplevel")
       && (opcode == XDG_TOPLEVEL_SET_FULLSCREEN || opcode == XDG_TOPLEVEL_UNSET_FULLSCREEN))
      return NULL;

   made = marshal(proxy, opcode, interface, version, flags, arguments);

   if (interface && !strcmp(interface->name, "wl_output") && !strcmp(kind, "wl_registry"))
   {
      if (!first_registry)
         first_registry = (struct wl_registry *)proxy;
      if ((struct wl_registry *)proxy == first_registry && outputs_seen++ == wanted_output())
         tv_output = made;
   }
   else if (!strcmp(kind, "xdg_wm_base") && interface && !strcmp(interface->name, "xdg_surface"))
   {
      if (!tv_surface)
         tv_surface = (struct wl_surface *)arguments[1].o;
   }
   else if (!strcmp(kind, "xdg_surface") && opcode == XDG_SURFACE_GET_TOPLEVEL)
   {
      union wl_argument target[1] = {{ .o = (struct wl_object *)tv_output }};
      if (tv_output && made)
         marshal(made, XDG_TOPLEVEL_SET_FULLSCREEN, NULL, wl_proxy_get_version(made), 0, target);
      start_probe();
   }
   return made;
}

/* SDL looks its Wayland functions up by name in the library itself, which
 * passes a preloaded library by. Give it ours for the ones that matter. */
void *dlsym(void *restrict handle, const char *restrict name)
{
   static void *(*real)(void *, const char *);
   if (!real)
   {
      real = (void *(*)(void *, const char *))dlvsym(RTLD_NEXT, "dlsym", "GLIBC_2.34");
      if (!real)
         real = (void *(*)(void *, const char *))dlvsym(RTLD_NEXT, "dlsym", "GLIBC_2.2.5");
   }
   if (handle != RTLD_NEXT)
   {
      if (!strcmp(name, "wl_proxy_marshal_flags"))
         return (void *)wl_proxy_marshal_flags;
      if (!strcmp(name, "wl_display_connect"))
         return (void *)wl_display_connect;
      if (!strcmp(name, "wl_display_disconnect"))
         return (void *)wl_display_disconnect;
   }
   return real ? real(handle, name) : NULL;
}
