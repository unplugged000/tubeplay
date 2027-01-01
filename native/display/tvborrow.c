/* Borrows the TV from GNOME for one game, and gives it back in a safe order.
 *
 *   tvborrow PROGRAM ARGUMENTS...
 *
 * GNOME can crash, and take every open program with it, when a borrowed TV comes
 * back in the wrong order (docs/adr/0005). The loan (a DRM lease) ends as soon
 * as nobody holds its file open, and GNOME must hear of it before that. A game
 * cannot promise this, because it can crash. So this program borrows the TV,
 * runs the game as its child, and holds the file open until the game has ended
 * in any way and GNOME has confirmed that it took the TV back.
 *
 * The order is the opposite when GNOME left the screen during the loan, because
 * the player went to a text console or switched users. See give_back().
 *
 * The game finds the open file and the TV's number in TUBEPLAY_LEASE_FD and
 * TUBEPLAY_LEASE_CONNECTOR. native/display/tvlease.c reads them.
 *
 *   TUBEPLAY_LEASE_STATUS   file that receives "failed: " and why, or "returned"
 *                           once GNOME has the TV back
 *   TUBEPLAY_LEASE_DRY      do not borrow anything, only run the game
 *
 * SIGTERM, SIGINT and SIGHUP go on to the game. If it does not end soon after
 * that, it is killed. Never kill this program: that ends the loan in the wrong
 * order. It stays for as long as GNOME is off the screen or does not answer. The
 * exit code is the game's, or 128 and the signal's number.
 *
 * tests/native/test_tvborrow_orders.c tries every order of events on this file, and
 * lists the ones that still crash GNOME.
 */

#define _GNU_SOURCE
#include <errno.h>
#include <fcntl.h>
#include <poll.h>
#include <signal.h>
#include <stdbool.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/ioctl.h>
#include <sys/prctl.h>
#include <sys/signalfd.h>
#include <sys/wait.h>
#include <time.h>
#include <unistd.h>
#include <wayland-client.h>
#include <drm.h>
#include <drm_mode.h>

#include "drm-lease-v1.h"

/* tubeplay waits longer than this. See RetroArch.stop(). */
#define QUIT_MS 3000   /* For the game to end after a signal. */
#define RETURN_MS 2000 /* For GNOME to settle after it was off the screen. */
#define WATCH_MS 100   /* How often to look whether GNOME is on the screen. A longer
                          time makes a crash of GNOME likelier. */
#define MAX_OFFERS 8

static int64_t now_ms(void)
{
   struct timespec at;
   clock_gettime(CLOCK_MONOTONIC, &at);
   return (int64_t)at.tv_sec * 1000 + at.tv_nsec / 1000000;
}

static void report(const char *prefix, const char *text)
{
   const char *path = getenv("TUBEPLAY_LEASE_STATUS");
   FILE *file = path ? fopen(path, "we") : NULL;
   fprintf(file ? file : stderr, "%s%s\n", prefix, text);
   if (file)
      fclose(file);
}

static bool failed(const char *why)
{
   report("failed: ", why);
   return false;
}

/* --- GNOME ----------------------------------------------------------------- */

static struct wl_display *display;
static struct wp_drm_lease_v1 *lease;
static int lease_fd = -1;
static bool lease_over; /* GNOME took the TV back by itself, or refused to lend it. */
static bool was_away; /* GNOME was off the screen during the loan. */
static bool offered_again; /* It is back, and forgot about the loan. */
static uint32_t connector_id;

static struct offer
{
   struct wp_drm_lease_device_v1 *device;
   struct wp_drm_lease_connector_v1 *connector;
   uint32_t id;
   bool withdrawn;
} offers[MAX_OFFERS];
static int offer_count;

static void on_text(void *d, struct wp_drm_lease_connector_v1 *c, const char *t)
{ (void)d; (void)c; (void)t; }
static void on_id(void *data, struct wp_drm_lease_connector_v1 *c, uint32_t id)
{ (void)c; ((struct offer *)data)->id = id; }
static void on_done(void *d, struct wp_drm_lease_connector_v1 *c) { (void)d; (void)c; }
static void on_withdrawn(void *data, struct wp_drm_lease_connector_v1 *c)
{ (void)c; ((struct offer *)data)->withdrawn = true; }
static const struct wp_drm_lease_connector_v1_listener connector_listener = {
   on_text, on_text, on_id, on_done, on_withdrawn
};
static void on_device_fd(void *d, struct wp_drm_lease_device_v1 *p, int fd)
{ (void)d; (void)p; close(fd); }
static void on_connector(void *data, struct wp_drm_lease_device_v1 *device,
                         struct wp_drm_lease_connector_v1 *connector)
{
   (void)data;
   offered_again = lease != NULL;
   if (offer_count == MAX_OFFERS)
   {
      wp_drm_lease_connector_v1_destroy(connector);
      return;
   }
   struct offer *offer = &offers[offer_count++];
   offer->device = device;
   offer->connector = connector;
   offer->id = 0;
   offer->withdrawn = false;
   wp_drm_lease_connector_v1_add_listener(connector, &connector_listener, offer);
}
static void on_device_event(void *d, struct wp_drm_lease_device_v1 *p) { (void)d; (void)p; }
static const struct wp_drm_lease_device_v1_listener device_listener = {
   on_device_fd, on_connector, on_device_event, on_device_event
};
static void on_lease(void *d, struct wp_drm_lease_v1 *l, int fd) { (void)d; (void)l; lease_fd = fd; }
static void on_over(void *d, struct wp_drm_lease_v1 *l) { (void)d; (void)l; lease_over = true; }
static const struct wp_drm_lease_v1_listener lease_listener = { on_lease, on_over };
static void on_global(void *d, struct wl_registry *registry, uint32_t name, const char *interface,
                      uint32_t version)
{
   (void)d; (void)version;
   if (strcmp(interface, wp_drm_lease_device_v1_interface.name))
      return;
   struct wp_drm_lease_device_v1 *device =
      wl_registry_bind(registry, name, &wp_drm_lease_device_v1_interface, 1);
   wp_drm_lease_device_v1_add_listener(device, &device_listener, NULL);
}
static void on_gone(void *d, struct wl_registry *r, uint32_t n) { (void)d; (void)r; (void)n; }
static const struct wl_registry_listener registry_listener = { on_global, on_gone };

static bool borrow_tv(void)
{
   if (!(display = wl_display_connect(NULL)))
      return failed("there is no Wayland desktop to borrow the TV from");
   wl_registry_add_listener(wl_display_get_registry(display), &registry_listener, NULL);
   for (int i = 0; i < 3; i++)
      wl_display_roundtrip(display);
   for (int i = 0; i < offer_count; i++)
   {
      if (!offers[i].connector || offers[i].withdrawn)
         continue;
      struct wp_drm_lease_request_v1 *request =
         wp_drm_lease_device_v1_create_lease_request(offers[i].device);
      wp_drm_lease_request_v1_request_connector(request, offers[i].connector);
      lease = wp_drm_lease_request_v1_submit(request);
      wp_drm_lease_v1_add_listener(lease, &lease_listener, NULL);
      while (lease_fd < 0 && !lease_over && wl_display_dispatch(display) >= 0)
         ;
      if (lease_fd < 0)
         return failed("GNOME refused to lend the TV");
      connector_id = offers[i].id;
      return true;
   }
   return failed("GNOME does not offer the TV");
}

/* Read what GNOME sent, waiting for it or for `other_fd`. Return false if it is gone. */
static bool hear(int other_fd, int timeout)
{
   if (!display)
   {
      struct pollfd wait = { .fd = other_fd, .events = POLLIN };
      poll(&wait, 1, timeout);
      return true;
   }
   while (wl_display_prepare_read(display))
      if (wl_display_dispatch_pending(display) < 0)
         return false;
   wl_display_flush(display);
   struct pollfd wait[] = {
      { .fd = wl_display_get_fd(display), .events = POLLIN },
      { .fd = other_fd, .events = POLLIN },
   };
   if (poll(wait, 2, timeout) > 0 && wait[0].revents)
   {
      if (wl_display_read_events(display))
         return false;
   }
   else
      wl_display_cancel_read(display);
   return wl_display_dispatch_pending(display) >= 0;
}

static void on_answer(void *data, struct wl_callback *callback, uint32_t serial)
{
   (void)serial;
   wl_callback_destroy(callback);
   *(bool *)data = true;
}
static const struct wl_callback_listener answer_listener = { on_answer };

/* Wait until GNOME has handled everything that we sent. Return false if it is gone. */
static bool settle(void)
{
   static bool answered;
   answered = false;
   wl_callback_add_listener(wl_display_sync(display), &answer_listener, &answered);
   while (!answered && hear(-1, -1))
      ;
   return answered;
}

/* Return whether another program than GNOME has the screens now. */
static bool gnome_is_away(void)
{
   struct drm_mode_list_lessees question = { 0 };
   if (!lease || lease_over)
      return false;
   bool away = ioctl(lease_fd, DRM_IOCTL_MODE_LIST_LESSEES, &question) && errno == EACCES;
   was_away |= away;
   return away;
}

/* --- Dithering ------------------------------------------------------------- */

/* native/display/tvlease.c switches the driver's dithering off for the game. This notes
 * how the TV was, and puts it back while the TV is still borrowed. The driver
 * acts on a change only while the TV is on, which it is until the game's
 * pictures are removed. */
#define MAX_PROPERTIES 64

static uint32_t dithering; /* The TV's "dithering mode", or 0 if it has none. */
static uint64_t dithering_before;

/* Find the property and its value now. */
static bool read_dithering(uint64_t *value)
{
   uint32_t ids[MAX_PROPERTIES];
   uint64_t values[MAX_PROPERTIES];
   struct drm_mode_obj_get_properties list = {
      .props_ptr = (uintptr_t)ids, .prop_values_ptr = (uintptr_t)values,
      .count_props = MAX_PROPERTIES, .obj_id = connector_id, .obj_type = DRM_MODE_OBJECT_CONNECTOR
   };
   if (ioctl(lease_fd, DRM_IOCTL_MODE_OBJ_GETPROPERTIES, &list))
      return false;
   for (uint32_t i = 0; i < list.count_props && i < MAX_PROPERTIES; i++)
   {
      struct drm_mode_get_property property = { .prop_id = ids[i] };
      if (!ioctl(lease_fd, DRM_IOCTL_MODE_GETPROPERTY, &property)
          && !strcmp(property.name, "dithering mode"))
      {
         dithering = ids[i];
         *value = values[i];
         return true;
      }
   }
   return false;
}

static void restore_dithering(void)
{
   uint64_t value;
   if (!dithering || !read_dithering(&value) || value == dithering_before)
      return;
   struct drm_mode_obj_set_property set = {
      .value = dithering_before, .prop_id = dithering,
      .obj_id = connector_id, .obj_type = DRM_MODE_OBJECT_CONNECTOR
   };
   ioctl(lease_fd, DRM_IOCTL_MODE_OBJ_SETPROPERTY, &set);
}

/* --- The end of the loan --------------------------------------------------- */

/* End the loan, and report that once GNOME has confirmed it.
 *
 * Normally GNOME is asked to end it while the file is still open. If GNOME was
 * off the screen, it has already tried that and failed, and another try would
 * crash it. So wait until it is back, close the file, and let it notice.
 *
 * Leaving is a try, too: GNOME ends the loans of a program that disconnects. So
 * nothing here gives up on GNOME while it runs. */
static void give_back(void)
{
   if (!display)
      return;
   do
   {
      while (gnome_is_away())
         if (!hear(-1, WATCH_MS))
            return;
      int64_t deadline = now_ms() + RETURN_MS, left;
      while (was_away && !offered_again && !lease_over && (left = deadline - now_ms()) > 0
             && hear(-1, (int)left))
         ;
      if (!lease_over)
         restore_dithering();
   } while (gnome_is_away()); /* All this took time, and the player can leave again. */
   if (!lease_over && (was_away || offered_again))
   {
      close(lease_fd);
      lease_fd = -1;
      while (!lease_over && hear(-1, -1))
         ;
   }
   if (lease)
      wp_drm_lease_v1_destroy(lease);
   lease = NULL;
   bool confirmed = settle();
   /* This also removes the game's pictures from the graphics card. */
   if (lease_fd >= 0)
      close(lease_fd);
   wl_display_disconnect(display);
   if (confirmed)
      report("returned", "");
}

/* --- The game --------------------------------------------------------------- */

static pid_t start_game(char **command, const sigset_t *mask)
{
   pid_t parent = getpid(), child = fork();
   if (child)
      return child;
   /* If this program is killed, the game still quits properly and saves. */
   prctl(PR_SET_PDEATHSIG, SIGTERM);
   if (getppid() != parent)
      _exit(1);
   signal(SIGPIPE, SIG_DFL);
   sigprocmask(SIG_SETMASK, mask, NULL);
   if (lease_fd >= 0)
   {
      char text[16];
      fcntl(lease_fd, F_SETFD, 0); /* Keep it open in the game. */
      snprintf(text, sizeof(text), "%d", lease_fd);
      setenv("TUBEPLAY_LEASE_FD", text, 1);
      snprintf(text, sizeof(text), "%u", connector_id);
      setenv("TUBEPLAY_LEASE_CONNECTOR", text, 1);
   }
   execvp(command[0], command);
   failed("the game's program cannot be started");
   _exit(127);
}

/* Pass signals on until the game has ended. Return its exit code. */
static int wait_for_game(pid_t game, int signals)
{
   int64_t deadline = 0;
   for (;;)
   {
      int status, timeout = lease ? WATCH_MS : -1;
      if (waitpid(game, &status, WNOHANG) == game)
         return WIFSIGNALED(status) ? 128 + WTERMSIG(status) : WEXITSTATUS(status);
      if (deadline && now_ms() >= deadline)
         kill(game, SIGKILL);
      else if (deadline)
         timeout = WATCH_MS;
      gnome_is_away();
      if (!hear(signals, timeout))
      {
         /* GNOME has gone. The game goes on until tubeplay ends it. */
         wl_display_disconnect(display);
         display = NULL;
         lease = NULL;
      }
      if (lease && lease_over)
      {
         wp_drm_lease_v1_destroy(lease);
         lease = NULL;
      }
      struct signalfd_siginfo got;
      while (read(signals, &got, sizeof(got)) == sizeof(got))
         if (got.ssi_signo != SIGCHLD)
         {
            kill(game, (int)got.ssi_signo);
            deadline = deadline ? deadline : now_ms() + QUIT_MS;
         }
   }
}

int main(int count, char **arguments)
{
   if (count < 2)
   {
      fprintf(stderr, "usage: tvborrow PROGRAM ARGUMENTS...\n");
      return 2;
   }
   /* The session has gone: end the game as if it had asked for that. */
   prctl(PR_SET_PDEATHSIG, SIGTERM);
   sigset_t ours, before;
   sigemptyset(&ours);
   sigaddset(&ours, SIGTERM);
   sigaddset(&ours, SIGINT);
   sigaddset(&ours, SIGHUP);
   sigaddset(&ours, SIGCHLD);
   sigprocmask(SIG_BLOCK, &ours, &before);
   signal(SIGPIPE, SIG_IGN); /* GNOME can go away while we write to it. */
   int signals = signalfd(-1, &ours, SFD_CLOEXEC | SFD_NONBLOCK);
   if (signals < 0)
      return 1;
   if (!getenv("TUBEPLAY_LEASE_DRY") && !borrow_tv())
      return 1;
   if (lease_fd >= 0)
      read_dithering(&dithering_before);
   pid_t game = start_game(arguments + 1, &before);
   int code = game < 0 ? 1 : wait_for_game(game, signals);
   give_back();
   return code;
}
