/* Tests for native/display/tvborrow.c: dithering restore, DRM lease acquisition,
 * and mutter #5299 teardown ordering (normal, revoked, and GNOME gone). For the text
 * console and every other order, see test_tvborrow_orders.c.
 *
 * Includes the program's source with small stand-ins for DRM ioctl, Wayland
 * lease calls, poll, close, and the monotonic clock. Built with ASan + UBSan
 * by `make check`.
 */

#define _GNU_SOURCE
#include <errno.h>
#include <fcntl.h>
#include <poll.h>
#include <stdbool.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/ioctl.h>
#include <time.h>
#include <unistd.h>
#include <wayland-client.h>
#include <drm.h>
#include <drm_mode.h>

#include "drm-lease-v1.h"

/* --- Stand-in hooks --------------------------------------------------------- */

static int fake_ioctl(int fd, unsigned long request, void *argument);
static int fake_close(int fd);
static int fake_poll(struct pollfd *fds, nfds_t nfds, int timeout);
static int fake_clock(clockid_t clock, struct timespec *at);
static struct wl_display *fake_connect(const char *name);
static void fake_disconnect(struct wl_display *d);
static struct wl_registry *fake_get_registry(struct wl_display *d);
static int fake_registry_add_listener(struct wl_registry *r,
                                      const struct wl_registry_listener *l, void *data);
static void *fake_registry_bind(struct wl_registry *r, uint32_t name,
                                const struct wl_interface *iface, uint32_t version);
static int fake_roundtrip(struct wl_display *d);
static int fake_dispatch(struct wl_display *d);
static int fake_prepare_read(struct wl_display *d);
static int fake_dispatch_pending(struct wl_display *d);
static int fake_flush(struct wl_display *d);
static int fake_get_fd(struct wl_display *d);
static int fake_read_events(struct wl_display *d);
static void fake_cancel_read(struct wl_display *d);
static struct wl_callback *fake_sync(struct wl_display *d);
static int fake_callback_add_listener(struct wl_callback *c,
                                      const struct wl_callback_listener *l, void *data);
static void fake_callback_destroy(struct wl_callback *c);
static int fake_device_add_listener(struct wp_drm_lease_device_v1 *d,
                                    const struct wp_drm_lease_device_v1_listener *l, void *data);
static struct wp_drm_lease_request_v1 *fake_create_request(struct wp_drm_lease_device_v1 *d);
static void fake_request_connector(struct wp_drm_lease_request_v1 *r,
                                   struct wp_drm_lease_connector_v1 *c);
static struct wp_drm_lease_v1 *fake_submit(struct wp_drm_lease_request_v1 *r);
static int fake_lease_add_listener(struct wp_drm_lease_v1 *l,
                                   const struct wp_drm_lease_v1_listener *ls, void *data);
static void fake_lease_destroy(struct wp_drm_lease_v1 *l);
static int fake_connector_add_listener(struct wp_drm_lease_connector_v1 *c,
                                       const struct wp_drm_lease_connector_v1_listener *l,
                                       void *data);
static void fake_connector_destroy(struct wp_drm_lease_connector_v1 *c);

#define ioctl fake_ioctl
#define close fake_close
#define poll fake_poll
#define clock_gettime fake_clock
#define wl_display_connect fake_connect
#define wl_display_disconnect fake_disconnect
#define wl_display_get_registry fake_get_registry
#define wl_registry_add_listener fake_registry_add_listener
#define wl_registry_bind fake_registry_bind
#define wl_display_roundtrip fake_roundtrip
#define wl_display_dispatch fake_dispatch
#define wl_display_prepare_read fake_prepare_read
#define wl_display_dispatch_pending fake_dispatch_pending
#define wl_display_flush fake_flush
#define wl_display_get_fd fake_get_fd
#define wl_display_read_events fake_read_events
#define wl_display_cancel_read fake_cancel_read
#define wl_display_sync fake_sync
#define wl_callback_add_listener fake_callback_add_listener
#define wl_callback_destroy fake_callback_destroy
#define wp_drm_lease_device_v1_add_listener fake_device_add_listener
#define wp_drm_lease_device_v1_create_lease_request fake_create_request
#define wp_drm_lease_request_v1_request_connector fake_request_connector
#define wp_drm_lease_request_v1_submit fake_submit
#define wp_drm_lease_v1_add_listener fake_lease_add_listener
#define wp_drm_lease_v1_destroy fake_lease_destroy
#define wp_drm_lease_connector_v1_add_listener fake_connector_add_listener
#define wp_drm_lease_connector_v1_destroy fake_connector_destroy

#define main tvborrow_main
#include "../../native/display/tvborrow.c"
#undef main
#undef close

#define CHECK(what) do { \
      if (!(what)) { \
         fprintf(stderr, "%s:%d: not true: %s\n", __FILE__, __LINE__, #what); exit(1); } \
   } while (0)

/* --- Recorded teardown events and fake state -------------------------------- */

#define FAKE_LEASE_FD 420

static char trace[128]; /* What tvborrow did, in order. */

static void record(const char *what)
{
   CHECK(strlen(trace) + strlen(what) < sizeof(trace));
   strcat(trace, what);
}

static int64_t fake_now_ms;
static bool can_dither;
static uint64_t dither_mode; /* 0 is auto, 1 is off. */
static int dither_changes;

/* Control flags for simulated GNOME / DRM lease behavior. */
static bool connect_ok;
static bool settle_ok;             /* Whether GNOME answers wl_display_sync. */
static bool hear_fails;            /* Simulate Wayland disconnect during hear(). */
static int roundtrip_step;
static int destroyed_connectors;
static struct wp_drm_lease_connector_v1 *requested_connector;

static int fake_display_obj, fake_registry_obj, fake_device_obj;
static int fake_request_obj, fake_lease_obj, fake_callback_obj;
static int fake_conn_objs[MAX_OFFERS + 4];

static const struct wl_callback_listener *pending_cb_listener;
static void *pending_cb_data;

/* Offer script for borrow_tv() tests. */
static int script_offers;
static uint32_t script_ids[MAX_OFFERS + 4];
static bool script_withdrawn[MAX_OFFERS + 4];
static int script_lease_fd; /* >= 0 grants lease, < 0 refuses (finished). */
static const struct wl_registry_listener *reg_listener;
static const struct wp_drm_lease_device_v1_listener *dev_listener;
static const struct wp_drm_lease_v1_listener *ls_listener;

static char status_path[256];

static void reset_state(void)
{
   display = NULL;
   lease = NULL;
   lease_fd = -1;
   lease_over = false;
   offer_due = false;
   connector_id = 0;
   offer_count = 0;
   memset(offers, 0, sizeof(offers));
   dithering = 0;
   dithering_before = 0;

   trace[0] = '\0';
   fake_now_ms = 1000;
   can_dither = true;
   dither_mode = 0;
   dither_changes = 0;
   connect_ok = true;
   settle_ok = true;
   hear_fails = false;
   roundtrip_step = 0;
   destroyed_connectors = 0;
   requested_connector = NULL;
   pending_cb_listener = NULL;
   pending_cb_data = NULL;
   script_offers = 0;
   script_lease_fd = FAKE_LEASE_FD;
   reg_listener = NULL;
   dev_listener = NULL;
   ls_listener = NULL;
   FILE *f = fopen(status_path, "w");
   CHECK(f != NULL);
   fclose(f);
}

static void borrow_default_tv(void)
{
   script_offers = 1;
   script_ids[0] = 44;
   script_withdrawn[0] = false;
   script_lease_fd = FAKE_LEASE_FD;
   CHECK(borrow_tv());
   CHECK(read_dithering(&dithering_before));
   dither_mode = 1; /* tvlease switched dithering off during the game. */
}

static void read_status_file(char *buf, size_t size)
{
   memset(buf, 0, size);
   FILE *f = fopen(status_path, "r");
   if (!f)
      return;
   size_t n = fread(buf, 1, size - 1, f);
   buf[n] = '\0';
   fclose(f);
}

/* --- Fake implementations --------------------------------------------------- */

static int fake_clock(clockid_t clock, struct timespec *at)
{
   (void)clock;
   at->tv_sec = fake_now_ms / 1000;
   at->tv_nsec = (fake_now_ms % 1000) * 1000000;
   return 0;
}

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
      values[1] = dither_mode;
      list->count_props = can_dither ? 2 : 1;
      return 0;
   }
   if (request == DRM_IOCTL_MODE_GETPROPERTY)
   {
      struct drm_mode_get_property *property = argument;
      strcpy(property->name, property->prop_id == 3 ? "dithering mode" : "DPMS");
      return 0;
   }
   if (request == DRM_IOCTL_MODE_OBJ_SETPROPERTY)
   {
      struct drm_mode_obj_set_property *set = argument;
      CHECK(set->prop_id == 3);
      dither_mode = set->value;
      dither_changes++;
      record("dither ");
      return 0;
   }
   return 0;
}

static int fake_close(int fd)
{
   if (fd == FAKE_LEASE_FD)
   {
      record("close ");
      return 0;
   }
   return close(fd);
}

static int fake_poll(struct pollfd *fds, nfds_t nfds, int timeout)
{
   if (timeout > 0)
      fake_now_ms += timeout < 50 ? timeout : 50;
   if (fds && nfds > 0)
      fds[0].revents = POLLIN;
   return 1;
}

static struct wl_display *fake_connect(const char *name)
{
   (void)name;
   return connect_ok ? (struct wl_display *)&fake_display_obj : NULL;
}

static void fake_disconnect(struct wl_display *d)
{
   (void)d;
   record("disconnect ");
}

static struct wl_registry *fake_get_registry(struct wl_display *d)
{
   (void)d;
   return (struct wl_registry *)&fake_registry_obj;
}

static int fake_registry_add_listener(struct wl_registry *r,
                                      const struct wl_registry_listener *l, void *data)
{
   (void)r; (void)data;
   reg_listener = l;
   return 0;
}

static void *fake_registry_bind(struct wl_registry *r, uint32_t name,
                                const struct wl_interface *iface, uint32_t version)
{
   (void)r; (void)name; (void)iface; (void)version;
   return &fake_device_obj;
}

static int fake_roundtrip(struct wl_display *d)
{
   (void)d;
   if (!reg_listener)
      return 0;
   if (!dev_listener)
   {
      roundtrip_step = 0;
      reg_listener->global(NULL, (struct wl_registry *)&fake_registry_obj, 1,
                           wp_drm_lease_device_v1_interface.name, 1);
      return 0;
   }
   if (roundtrip_step == 0)
   {
      roundtrip_step = 1;
      for (int i = 0; i < script_offers; i++)
      {
         struct wp_drm_lease_connector_v1 *conn =
            (struct wp_drm_lease_connector_v1 *)&fake_conn_objs[i];
         dev_listener->connector(NULL, (struct wp_drm_lease_device_v1 *)&fake_device_obj, conn);
      }
   }
   return 0;
}

static int fake_dispatch(struct wl_display *d)
{
   (void)d;
   if (!ls_listener)
      return -1;
   if (script_lease_fd >= 0)
      ls_listener->lease_fd(NULL, (struct wp_drm_lease_v1 *)&fake_lease_obj, script_lease_fd);
   else
      ls_listener->finished(NULL, (struct wp_drm_lease_v1 *)&fake_lease_obj);
   return 0;
}

static int fake_prepare_read(struct wl_display *d) { (void)d; return 0; }
static int fake_flush(struct wl_display *d) { (void)d; return 0; }
static int fake_get_fd(struct wl_display *d) { (void)d; return 99; }
static void fake_cancel_read(struct wl_display *d) { (void)d; }

static int fake_read_events(struct wl_display *d)
{
   (void)d;
   return hear_fails ? -1 : 0;
}

static int fake_dispatch_pending(struct wl_display *d)
{
   (void)d;
   if (hear_fails)
      return -1;
   if (strstr(trace, "close") && !lease_over) /* The kernel tells GNOME, and that us. */
      ls_listener->finished(NULL, (struct wp_drm_lease_v1 *)&fake_lease_obj);
   if (pending_cb_listener && settle_ok)
   {
      const struct wl_callback_listener *cb = pending_cb_listener;
      void *data = pending_cb_data;
      pending_cb_listener = NULL;
      pending_cb_data = NULL;
      cb->done(data, (struct wl_callback *)&fake_callback_obj, 1);
   }
   return 0;
}

static struct wl_callback *fake_sync(struct wl_display *d)
{
   (void)d;
   record("settle ");
   return (struct wl_callback *)&fake_callback_obj;
}

static int fake_callback_add_listener(struct wl_callback *c,
                                      const struct wl_callback_listener *l, void *data)
{
   (void)c;
   pending_cb_listener = l;
   pending_cb_data = data;
   return 0;
}

static void fake_callback_destroy(struct wl_callback *c) { (void)c; }

static int fake_device_add_listener(struct wp_drm_lease_device_v1 *d,
                                    const struct wp_drm_lease_device_v1_listener *l, void *data)
{
   (void)d; (void)data;
   dev_listener = l;
   return 0;
}

static struct wp_drm_lease_request_v1 *fake_create_request(struct wp_drm_lease_device_v1 *d)
{
   (void)d;
   return (struct wp_drm_lease_request_v1 *)&fake_request_obj;
}

static void fake_request_connector(struct wp_drm_lease_request_v1 *r,
                                   struct wp_drm_lease_connector_v1 *c)
{
   (void)r;
   requested_connector = c;
}

static struct wp_drm_lease_v1 *fake_submit(struct wp_drm_lease_request_v1 *r)
{
   (void)r;
   return (struct wp_drm_lease_v1 *)&fake_lease_obj;
}

static int fake_lease_add_listener(struct wp_drm_lease_v1 *l,
                                   const struct wp_drm_lease_v1_listener *ls, void *data)
{
   (void)l; (void)data;
   ls_listener = ls;
   return 0;
}

static void fake_lease_destroy(struct wp_drm_lease_v1 *l)
{
   (void)l;
   record("destroy ");
}

static int fake_connector_add_listener(struct wp_drm_lease_connector_v1 *c,
                                       const struct wp_drm_lease_connector_v1_listener *l,
                                       void *data)
{
   for (int i = 0; i < script_offers; i++)
      if (c == (struct wp_drm_lease_connector_v1 *)&fake_conn_objs[i])
      {
         l->connector_id(data, c, script_ids[i]);
         if (script_withdrawn[i])
            l->withdrawn(data, c);
         l->done(data, c);
         break;
      }
   return 0;
}

static void fake_connector_destroy(struct wp_drm_lease_connector_v1 *c)
{
   (void)c;
   destroyed_connectors++;
}

/* --- Tests ------------------------------------------------------------------ */

static void play_dither(uint64_t before, uint64_t during)
{
   dithering = 0;
   dither_changes = 0;
   dither_mode = before;
   read_dithering(&dithering_before);
   dither_mode = during;
   restore_dithering();
}

static void test_dithering_restore(void)
{
   reset_state();
   can_dither = true;
   play_dither(0, 1);
   CHECK(dither_mode == 0 && dither_changes == 1);
   play_dither(4, 1); /* Whatever it was, not only "auto". */
   CHECK(dither_mode == 4 && dither_changes == 1);
   play_dither(1, 1); /* Nothing to put back. */
   CHECK(dither_mode == 1 && dither_changes == 0);
   can_dither = false; /* Other drivers. */
   play_dither(0, 0);
   CHECK(dither_changes == 0);
}

/* Give the TV back, and compare what tvborrow did, in order, and what it reported.
 * test_tvborrow_orders.c has the orders in which GNOME and the player act. */
static void check_give_back(const char *wanted, const char *reported)
{
   give_back();
   CHECK(!strcmp(trace, wanted));
   char out[64];
   read_status_file(out, sizeof(out));
   CHECK(!strcmp(out, reported));
}

static void test_give_back(void)
{
   reset_state();
   borrow_default_tv();
   check_give_back("dither close destroy settle disconnect ", "returned\n");
   CHECK(dither_mode == 0);

   /* GNOME has ended the loan during the game: nobody may touch the TV any more. */
   reset_state();
   borrow_default_tv();
   ls_listener->finished(NULL, (struct wp_drm_lease_v1 *)&fake_lease_obj);
   check_give_back("close destroy settle disconnect ", "returned\n");

   /* GNOME goes away before it answers. */
   reset_state();
   borrow_default_tv();
   settle_ok = false;
   hear_fails = true;
   check_give_back("dither close destroy settle disconnect ", "");
}

/* borrow_tv skips withdrawn offers, handles refusal/missing desktop/no offers, and bounds MAX_OFFERS. */
static void test_borrow_tv_offer_selection_and_limits(void)
{
   char out[128];

   /* No Wayland display available. */
   reset_state();
   connect_ok = false;
   CHECK(!borrow_tv());
   read_status_file(out, sizeof(out));
   CHECK(strstr(out, "no Wayland desktop") != NULL);

   /* All offers withdrawn -> GNOME does not offer the TV. */
   reset_state();
   script_offers = 1;
   script_ids[0] = 10; script_withdrawn[0] = true;
   CHECK(!borrow_tv());
   read_status_file(out, sizeof(out));
   CHECK(strstr(out, "GNOME does not offer the TV") != NULL);

   /* Skip withdrawn offer 0 and take offer 1. */
   reset_state();
   script_offers = 2;
   script_ids[0] = 10; script_withdrawn[0] = true;
   script_ids[1] = 20; script_withdrawn[1] = false;
   script_lease_fd = FAKE_LEASE_FD;
   CHECK(borrow_tv());
   CHECK(connector_id == 20 && lease_fd == FAKE_LEASE_FD);
   CHECK(requested_connector == (struct wp_drm_lease_connector_v1 *)&fake_conn_objs[1]);

   /* GNOME refuses the lease request (finished without lease_fd). */
   reset_state();
   script_offers = 1;
   script_ids[0] = 30; script_withdrawn[0] = false;
   script_lease_fd = -1;
   CHECK(!borrow_tv());
   read_status_file(out, sizeof(out));
   CHECK(strstr(out, "GNOME refused to lend the TV") != NULL);

   /* Excess connectors beyond MAX_OFFERS are destroyed without overflowing offers[]. */
   reset_state();
   script_offers = MAX_OFFERS + 3;
   for (int i = 0; i < script_offers; i++)
   {
      script_ids[i] = (uint32_t)(100 + i);
      script_withdrawn[i] = false;
   }
   script_lease_fd = FAKE_LEASE_FD;
   CHECK(borrow_tv());
   CHECK(offer_count == MAX_OFFERS);
   CHECK(destroyed_connectors == 3);
   CHECK(connector_id == 100);
}

int main(void)
{
   strcpy(status_path, "/tmp/test_tvborrow_XXXXXX");
   int fd = mkstemp(status_path);
   CHECK(fd >= 0);
   close(fd);
   setenv("TUBEPLAY_LEASE_STATUS", status_path, 1);

   test_dithering_restore();
   test_give_back();
   test_borrow_tv_offer_selection_and_limits();

   unlink(status_path);
   return 0;
}
