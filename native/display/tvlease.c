/* Shows RetroArch directly on the TV, without GNOME in between.
 *
 * This is a Vulkan layer. RetroArch's "khr_display" driver asks Vulkan for a
 * display to draw on. The layer answers with the TV, which native/display/tvborrow.c has
 * borrowed from GNOME (a DRM lease), and sends each finished picture to it
 * through the kernel.
 *
 * The NVIDIA driver has a display route of its own. It ignores our EDID there
 * and offers the dongle's PC modes, which would harm a CRT TV. So nothing here
 * calls it, and every mode is checked for a TV's line rate before it is used.
 *
 *   TUBEPLAY_LEASE_FD, TUBEPLAY_LEASE_CONNECTOR
 *                           the borrowed TV: an open file, and its number there
 *   TUBEPLAY_LEASE_MODE     the mode to show, for example 2560x240@59.940
 *   TUBEPLAY_LEASE_STATUS   file that receives "shown", or "failed: " and why
 *   TUBEPLAY_LEASE_DRY      1: only keep the TV's time, and open no card. Or a card
 *                           such as /dev/dri/card0: do everything except borrow
 *                           the TV and show pictures on it
 *   TUBEPLAY_LEASE_CLOCK    0: trust the driver's reports of when a frame went up
 *   TUBEPLAY_LEASE_MARGIN   the time to spare for each frame, in ms (1)
 *   TUBEPLAY_PRESENT_LOG    optional file for the time each frame was shown, in
 *                           the format that tvwindow.c describes
 *   TUBEPLAY_PACE_LOG       optional file for per-frame pacing and work times on
 *                           any real game or recomp
 *
 * Input lag: a picture that is ready half a millisecond before the TV's next
 * refresh is still shown in time. So the layer holds RetroArch back after each
 * refresh, for as long as its recent frames allow, before it reads the
 * controller and runs the next frame.
 *
 * NVIDIA's driver reports late that a picture went up. It seems to do so only when
 * the PC's own monitor refreshes: up to one refresh of that monitor late, and by a
 * different amount each time. So the layer works out the real refresh from many
 * reports. See "The TV's clock" below.
 */

#define _GNU_SOURCE
#include <errno.h>
#include <fcntl.h>
#include <limits.h>
#include <math.h>
#include <poll.h>
#include <pthread.h>
#include <stdarg.h>
#include <stdbool.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <time.h>
#include <unistd.h>
#include <vulkan/vulkan.h>
#include <vulkan/vk_layer.h>
#include <xf86drm.h>
#include <xf86drmMode.h>

#define EXPORT __attribute__((visibility("default")))
#define XR24 0x34325258u /* The kernel's name for VK_FORMAT_B8G8R8A8_UNORM. */
#define FORMAT VK_FORMAT_B8G8R8A8_UNORM

/* What a CRT TV can take, in Hz. The administrator helper uses the same limits. */
#define LINE_RATE_MIN 15000.0
#define LINE_RATE_MAX 16500.0

#define MAX_IMAGES 4
#define MAX_MODIFIERS 32
#define MS 1000000.0

static int64_t now(void)
{
   struct timespec at;
   clock_gettime(CLOCK_MONOTONIC, &at);
   return (int64_t)at.tv_sec * 1000000000 + at.tv_nsec;
}

static void sleep_until(int64_t when)
{
   struct timespec at = { when / 1000000000, when % 1000000000 };
   while (clock_nanosleep(CLOCK_MONOTONIC, TIMER_ABSTIME, &at, NULL) == EINTR)
      ;
}

static void report(const char *format, ...)
{
   const char *path = getenv("TUBEPLAY_LEASE_STATUS");
   FILE *file = path ? fopen(path, "w") : NULL;
   va_list list;
   va_start(list, format);
   vfprintf(file ? file : stderr, format, list);
   va_end(list);
   if (file)
      fclose(file);
}

/* --- The TV ---------------------------------------------------------------- */

static struct
{
   bool tried, ready, dry, on;
   bool lost; /* The TV was taken away. The game goes on unseen until it is closed. */
   int fd;
   uint32_t connector, crtc;
   drmModeModeInfo mode;
   uint32_t width, lines;
   double refresh, period; /* Hz, and nanoseconds. */
   uint64_t modifiers[MAX_MODIFIERS];
   uint32_t modifier_count;
   /* Picture buffers: on the TV now, on its way there, and to be removed. */
   uint32_t showing, coming, retired[2 * MAX_IMAGES];
   int retired_count;
   int64_t shown, previous; /* When the last two pictures went up. */
} tv = { .fd = -1 };

static bool failed(const char *why)
{
   report("failed: %s\n", why);
   return false;
}

/* native/display/tvborrow.c started this program, and it holds the loan. */
static bool take_borrowed_tv(void)
{
   const char *fd = getenv("TUBEPLAY_LEASE_FD"), *connector = getenv("TUBEPLAY_LEASE_CONNECTOR");
   if (!fd || !connector)
      return failed("the TV was not borrowed before the game started");
   char *end = NULL;
   errno = 0;
   long parsed = strtol(fd, &end, 10);
   if (errno || end == fd || *end != '\0' || parsed <= 2 || parsed > INT_MAX)
      return failed("the borrowed TV cannot be used");
   tv.fd = (int)parsed;
   tv.connector = (uint32_t)strtoul(connector, NULL, 10);
   /* Programs that the game starts have no use for it. */
   if (fcntl(tv.fd, F_SETFD, FD_CLOEXEC))
      return failed("the borrowed TV cannot be used");
   return true;
}

static bool choose_mode(void)
{
   drmModeRes *resources = drmModeGetResources(tv.fd);
   drmModeConnector *connector = drmModeGetConnector(tv.fd, tv.connector);
   if (!resources || resources->count_crtcs < 1 || !connector)
   {
      if (connector)
         drmModeFreeConnector(connector);
      if (resources)
         drmModeFreeResources(resources);
      return failed("the borrowed TV has no display engine");
   }
   tv.crtc = resources->crtcs[0];
   double closest = 0.05; /* Hz. A large Library has modes much closer than that. */
   bool found = false;
   for (int i = 0; i < connector->count_modes; i++)
   {
      const drmModeModeInfo *mode = &connector->modes[i];
      if (!mode->htotal || !mode->vtotal)
      {
         drmModeFreeConnector(connector);
         drmModeFreeResources(resources);
         return failed("a mode that is not for a TV is on offer");
      }
      double line_rate = mode->clock * 1000.0 / mode->htotal;
      double refresh = line_rate / mode->vtotal;
      if (!(line_rate >= LINE_RATE_MIN && line_rate <= LINE_RATE_MAX))
      {
         drmModeFreeConnector(connector);
         drmModeFreeResources(resources);
         return failed("a mode that is not for a TV is on offer");
      }
      double distance = refresh > tv.refresh ? refresh - tv.refresh : tv.refresh - refresh;
      if (mode->hdisplay == tv.width && mode->vdisplay == tv.lines && distance < closest)
      {
         closest = distance;
         tv.mode = *mode;
         tv.period = 1e9 / refresh;
         found = true;
      }
   }
   drmModeFreeConnector(connector);
   drmModeFreeResources(resources);
   return found || failed("the TV does not offer the game's mode");
}

/* Find the picture layouts that the display engine can read. */
static void read_modifiers(void)
{
   drmSetClientCap(tv.fd, DRM_CLIENT_CAP_UNIVERSAL_PLANES, 1);
   drmModePlaneRes *planes = drmModeGetPlaneResources(tv.fd);
   for (uint32_t i = 0; planes && i < planes->count_planes && !tv.modifier_count; i++)
   {
      drmModeObjectProperties *list =
         drmModeObjectGetProperties(tv.fd, planes->planes[i], DRM_MODE_OBJECT_PLANE);
      uint64_t type = DRM_PLANE_TYPE_OVERLAY;
      uint32_t formats = 0;
      for (uint32_t j = 0; list && j < list->count_props; j++)
      {
         drmModePropertyRes *property = drmModeGetProperty(tv.fd, list->props[j]);
         if (property && !strcmp(property->name, "type"))
            type = list->prop_values[j];
         if (property && !strcmp(property->name, "IN_FORMATS"))
            formats = (uint32_t)list->prop_values[j];
         drmModeFreeProperty(property);
      }
      drmModeFreeObjectProperties(list);
      if (type != DRM_PLANE_TYPE_PRIMARY || !formats)
         continue;
      drmModePropertyBlobRes *blob = drmModeGetPropertyBlob(tv.fd, formats);
      drmModeFormatModifierIterator item = { 0 };
      while (blob && drmModeFormatModifierBlobIterNext(blob, &item))
         if (item.fmt == XR24 && tv.modifier_count < MAX_MODIFIERS)
            tv.modifiers[tv.modifier_count++] = item.mod;
      drmModeFreePropertyBlob(blob);
   }
   drmModeFreePlaneResources(planes);
}

static bool open_tv(void)
{
   const char *mode = getenv("TUBEPLAY_LEASE_MODE"), *dry = getenv("TUBEPLAY_LEASE_DRY");
   if (tv.tried)
      return tv.ready;
   tv.tried = true;
   if (!mode || sscanf(mode, "%ux%u@%lf", &tv.width, &tv.lines, &tv.refresh) != 3
       || !tv.width || !tv.lines || !isfinite(tv.refresh) || tv.refresh <= 0.0)
      return failed("no mode was given");
   if (dry)
   {
      tv.dry = true;
      tv.period = 1e9 / tv.refresh;
      if (dry[0] != '/')
         return tv.ready = true;
      if ((tv.fd = open(dry, O_RDWR | O_CLOEXEC)) < 0)
         return failed("the graphics card cannot be opened");
      /* Linux makes the first program that opens a card its master, and GNOME lets
       * go of its cards while the screen is off. If a dry run becomes the master
       * that way, GNOME does not get the card back, and the player's monitor stays
       * dark. Nothing here needs to be the master. */
      drmDropMaster(tv.fd);
   }
   else if (!take_borrowed_tv() || !choose_mode())
      return false;
   read_modifiers();
   if (!tv.modifier_count)
      return failed("the display engine names no picture layouts");
   return tv.ready = true;
}

static void on_flip(int fd, unsigned sequence, unsigned seconds, unsigned micros, void *data)
{
   (void)fd; (void)sequence; (void)data;
   tv.previous = tv.shown;
   tv.shown = (int64_t)seconds * 1000000000 + (int64_t)micros * 1000;
}

/* A buffer must stay until the TV has left it: removing it switches the TV off. */
static void retire(uint32_t buffer)
{
   if (tv.fd < 0)
      return;
   if (buffer == tv.showing || buffer == tv.coming)
   {
      for (int i = 0; i < tv.retired_count; i++)
         if (tv.retired[i] == buffer)
            return;
      if (tv.retired_count < 2 * MAX_IMAGES)
         tv.retired[tv.retired_count++] = buffer;
   }
   else
      drmModeRmFB(tv.fd, buffer);
}

static void remove_retired(void)
{
   if (tv.fd < 0)
   {
      tv.retired_count = 0;
      return;
   }
   int kept = 0;
   for (int i = 0; i < tv.retired_count; i++)
      if (tv.retired[i] == tv.showing || tv.retired[i] == tv.coming)
         tv.retired[kept++] = tv.retired[i];
      else
         drmModeRmFB(tv.fd, tv.retired[i]);
   tv.retired_count = kept;
}

/* --- Timing ---------------------------------------------------------------- */

#define HISTORY 128

static struct
{
   double work[HISTORY]; /* How long recent frames took, in nanoseconds. */
   unsigned next;
   double extra;
   int64_t started;
   int64_t hold_began, present_enter, gpu_done;
   int64_t coming_hold, coming_work, coming_gpu_wait, coming_sent;
   bool coming_in_time;
   int moved;
} pace;

static FILE *pace_log;
static bool pace_log_tried;
static uint64_t pace_seq;

static void open_pace_log(void)
{
   if (pace_log_tried)
      return;
   pace_log_tried = true;
   const char *path = getenv("TUBEPLAY_PACE_LOG");
   if (!path || !*path)
      return;
   pace_log = fopen(path, "w");
   if (!pace_log)
      return;
   double refresh = tv.period > 0 ? 1e9 / tv.period : 0.0;
   double h_freq = !tv.dry && tv.mode.htotal ? tv.mode.clock * 1000.0 / tv.mode.htotal : 0.0;
   fprintf(pace_log, "# mode %ux%u %.6f %.3f %u %u %u %d\n", tv.width, tv.lines, refresh, h_freq,
           tv.dry ? 0u : tv.mode.clock, tv.dry ? 0u : (unsigned)tv.mode.htotal,
           tv.dry ? 0u : (unsigned)tv.mode.vtotal, (int)tv.dry);
   fprintf(pace_log,
           "# columns: seq hold_ns work_ns gpu_wait_ns sent_ns raw_flip_ns shown_ns period_ns "
           "steady in_time misjudged lead_ns extra_ns faults moved\n");
   fflush(pace_log);
}

__attribute__((destructor)) static void close_pace_log(void)
{
   if (pace_log)
   {
      fclose(pace_log);
      pace_log = NULL;
   }
}

/* The TV's clock. Its refresh is steady, and a report can only be late, so the
 * earliest reports show where the refresh really is. */

#define REPORTS 256
#define ENOUGH_REPORTS 64
#define WIDEST_ARC (14 * MS) /* Reports all over the refresh say nothing. */
#define LAST_MOMENT (0.9 * MS) /* A picture sent this long before a refresh is in time. */
#define DRIFT 1000 /* Nanoseconds in a frame. The PC's clock and the TV's differ a little. */
#define MOST_FAULTS 24
#define CLOSE_FAULTS 60 /* A fault this many pictures after another is no accident. */
#define TOLERANCE (0.3 * MS) /* The model may be this far behind a report. */
#define LATEST 32 /* The reports that show where a refresh has moved to. */
/* The real output needed a picture this long before the refresh that the reports
 * show. Learning it in each game would cost two repeated frames. */
#define FIRST_LEAD (2 * MS)
#define MAX_LEAD (8 * MS)
#define SMALL_SHIFT (2 * MS) /* Small drift pulls the model earlier without wiping history. */

static struct
{
   bool off, steady;
   int64_t reports[REPORTS];
   unsigned next;
   int64_t refresh; /* The time of one refresh, near the last report. */
   double lead; /* How much earlier than that a picture has to be ready. */
   int faults;
   int64_t fault; /* The refresh of the last picture that was in time and still late. */
   int64_t sent, due; /* The picture on its way: when it left, and its refresh. */
   int64_t delay; /* Of the last report. */
   bool in_time, misjudged; /* It left in time, and still came a refresh later. */
} beat;

static int compare_times(const void *a, const void *b)
{
   int64_t x = *(const int64_t *)a, y = *(const int64_t *)b;
   return (x > y) - (x < y);
}

/* Find a refresh near the last report. Return 0 if the reports are too scattered. */
static int64_t find_refresh(const int64_t *reports, int count, int64_t last, int64_t period)
{
   int64_t at[2 * REPORTS], narrowest = period;
   int most = count * 92 / 100, first = 0; /* A few reports are off by any amount. */
   for (int i = 0; i < count; i++)
      at[i] = ((reports[i] - last) % period + period) % period;
   qsort(at, count, sizeof(*at), compare_times);
   for (int i = 0; i < count; i++)
      at[count + i] = at[i] + period;
   for (int i = 0; i < count; i++)
      if (at[i + most - 1] - at[i] < narrowest)
         narrowest = at[i + most - 1] - at[i], first = i;
   if (narrowest > WIDEST_ARC)
      return 0;
   /* Those just before belong to it, too. An early guess costs lag, a late one frames. */
   first += count;
   for (int64_t start = at[first]; at[first] - at[first - 1] < 0.6 * MS && start - at[first - 1] < MS;)
      first--;
   return last + at[first] % period - (at[first] % period > period / 2 ? period : 0);
}

/* The first refresh after a moment. */
static int64_t refresh_after(int64_t moment)
{
   int64_t period = (int64_t)tv.period, since = moment - beat.refresh;
   int64_t whole = since / period + (since >= 0);
   return beat.refresh + whole * period;
}

/* Learn from a report that did not follow at once on sending the picture. */
static void learn_refresh(int64_t reported)
{
   if (reported - beat.sent < MS)
      return;
   beat.reports[beat.next++ % REPORTS] = reported;
   int count = beat.next < REPORTS ? (int)beat.next : REPORTS;
   if (count < ENOUGH_REPORTS)
      return;
   int64_t period = (int64_t)tv.period;
   int64_t found = find_refresh(beat.reports, count, reported, period);
   if (!found)
      return;
   if (!beat.steady)
   {
      beat.steady = true;
      beat.refresh = found;
      beat.lead = FIRST_LEAD;
      return;
   }
   int64_t near = refresh_after(found - period / 2), change = found - near;
   /* Earlier at once, but later only as fast as two clocks can part. */
   beat.refresh = near + (change < DRIFT ? change : DRIFT);
}

/* The TV's refresh has moved: the picture went up between `beat.sent` and `reported`,
 * where the model has no refresh. This happens some seconds after a game has taken the
 * TV. Begin again with the earliest of the last reports that fits. */
static void find_moved_refresh(int64_t reported)
{
   int64_t period = (int64_t)tv.period, earliest = reported;
   unsigned known = beat.next < REPORTS ? beat.next : REPORTS;
   for (unsigned i = 1; i <= known && i <= LATEST; i++)
   {
      int64_t before = beat.reports[(beat.next - i) % REPORTS];
      int64_t at = reported - ((reported - before) % period + period) % period;
      if (at > beat.sent && at < earliest)
         earliest = at;
   }
   beat.refresh = earliest;
   beat.due = earliest;
   beat.lead = FIRST_LEAD;
   beat.faults = 0;
   beat.next = 0; /* The old reports show the old place. */
   pace.moved++;
}

/* Return when the picture really went up, from what the driver reported. */
static int64_t real_refresh(int64_t reported)
{
   bool before = beat.steady;
   if (!beat.off)
      learn_refresh(reported);
   if (!beat.steady)
      return reported;
   if (!before)
      return refresh_after(reported - (int64_t)tv.period);
   int64_t period = (int64_t)tv.period;
   int64_t expected = refresh_after(beat.sent - (int64_t)TOLERANCE);
   if (expected > reported + (int64_t)TOLERANCE)
   {
      if (expected - reported <= (int64_t)SMALL_SHIFT)
         beat.refresh = beat.due = reported;
      else
         find_moved_refresh(reported);
   }
   /* `aim` is careful. A picture that it gave up on may have been in time after all. */
   while (beat.due > reported + (int64_t)TOLERANCE
          && beat.due - period > beat.sent - (int64_t)TOLERANCE)
      beat.due -= period;
   int64_t delay = reported - beat.due;
   int64_t late = (delay + (int64_t)(MS / 2)) / period;
   /* Beside a 60 Hz monitor, the delay itself grows slowly to a whole refresh. */
   if (late > 0 && delay - beat.delay > period / 2)
   {
      int64_t aimed = beat.due;
      beat.due += late * period;
      if (beat.in_time)
      {
         /* It was ready. Once, that is an accident in the driver. If the next ones come
          * late as well, the real refresh must be earlier than we think — unless the
          * picture already left more than MAX_LEAD before that refresh. */
         beat.misjudged = true;
         if (aimed - beat.sent <= (int64_t)(MAX_LEAD + 2 * MS))
         {
            bool again = beat.fault && beat.due - beat.fault < CLOSE_FAULTS * period;
            beat.fault = beat.due;
            if (again)
            {
               beat.lead += beat.lead < MAX_LEAD ? MS : 0;
               if (++beat.faults > MOST_FAULTS)
                  beat.steady = false, beat.off = true;
            }
         }
      }
   }
   beat.delay = reported - beat.due;
   return beat.due;
}

/* Note which refresh will show the picture that is sent now. */
static void aim(void)
{
   beat.sent = now();
   beat.misjudged = false;
   if (!beat.steady)
      return;
   int64_t ready = beat.sent + (int64_t)(0.3 * MS + beat.lead);
   int64_t next = tv.shown + (int64_t)(tv.period / 2);
   beat.due = refresh_after(ready > next ? ready : next);
   beat.in_time = beat.sent + LAST_MOMENT + beat.lead < beat.due;
}

static FILE *present_log;
static long frame_number = -1, coming_number = -1;
static int64_t handed_over, coming_handed_over;

EXPORT void tubeplay_next_frame(long number)
{
   const char *path = getenv("TUBEPLAY_PRESENT_LOG");
   if (!present_log && path)
      present_log = fopen(path, "w");
   frame_number = number;
   handed_over = now();
}

static void lose_tv(void)
{
   if (!tv.lost)
      failed("the TV was taken away during the game");
   tv.lost = true;
}

static void wait_for_tv(void)
{
   if (!tv.coming)
      return;
   int64_t before = tv.shown;
   if (tv.dry || tv.lost)
   {
      int64_t refreshes = (int64_t)((now() - tv.shown) / tv.period) + 1;
      tv.previous = tv.shown;
      sleep_until(tv.shown + (int64_t)(refreshes * tv.period));
      tv.shown += (int64_t)(refreshes * tv.period);
   }
   else
   {
      drmEventContext events = { .version = 2, .page_flip_handler = on_flip };
      struct pollfd wait = { .fd = tv.fd, .events = POLLIN };
      while (tv.shown == before)
      {
         int ready = poll(&wait, 1, 200);
         if (ready < 0 && errno == EINTR)
            continue; /* A signal for RetroArch says nothing about the TV. */
         if (ready != 1 || drmHandleEvent(tv.fd, &events))
         {
            tv.previous = tv.shown;
            tv.shown = now();
            lose_tv();
         }
      }
      if (!tv.lost)
      {
         int64_t raw_flip = tv.shown;
         tv.shown = real_refresh(tv.shown);
         if (pace_log)
         {
            fprintf(pace_log,
                    "%llu %lld %lld %lld %lld %lld %lld %lld %d %d %d %lld %lld %d %d\n",
                    (unsigned long long)pace_seq++, (long long)pace.coming_hold,
                    (long long)pace.coming_work, (long long)pace.coming_gpu_wait,
                    (long long)pace.coming_sent, (long long)raw_flip, (long long)tv.shown,
                    (long long)tv.period, (int)beat.steady, (int)pace.coming_in_time,
                    (int)beat.misjudged, (long long)beat.lead, (long long)pace.extra, beat.faults,
                    pace.moved);
            if (pace_seq % 60 == 0)
               fflush(pace_log);
         }
      }
   }
   if ((tv.dry || tv.lost) && pace_log)
   {
      fprintf(pace_log, "%llu %lld %lld %lld %lld %lld %lld %lld %d %d %d %lld %lld %d %d\n",
              (unsigned long long)pace_seq++, (long long)pace.coming_hold,
              (long long)pace.coming_work, (long long)pace.coming_gpu_wait,
              (long long)pace.coming_sent, (long long)tv.shown, (long long)tv.shown,
              (long long)tv.period, (int)beat.steady, (int)pace.coming_in_time,
              (int)beat.misjudged, (long long)beat.lead, (long long)pace.extra, beat.faults,
              pace.moved);
      if (pace_seq % 60 == 0)
         fflush(pace_log);
   }
   tv.showing = tv.coming;
   tv.coming = 0;
   remove_retired();
   if (tv.shown - tv.previous > 1.5 * tv.period && !beat.misjudged)
      pace.extra = pace.extra > 5 * MS ? 6 * MS : pace.extra + MS;
   else
      pace.extra *= 0.998;
   if (present_log && coming_number >= 0)
   {
      fprintf(present_log, "%ld %lld %lld %u 8\n", coming_number, (long long)coming_handed_over,
              (long long)tv.shown, (unsigned)tv.period);
      if (coming_number % 60 == 0)
         fprintf(present_log, "# %s lead %.1f faults %d extra %.1f\n",
                 beat.steady ? "real refresh" : "driver's reports", beat.lead / MS, beat.faults,
                 pace.extra / MS);
      fflush(present_log);
   }
}

/* Hold RetroArch back until there is just enough time for the next frame. */
static void hold_back(void)
{
   static double margin;
   const char *wanted = margin ? NULL : getenv("TUBEPLAY_LEASE_MARGIN");
   margin = wanted ? atof(wanted) * MS : margin ? margin : MS;
   pace.hold_began = now();
   double longest = 0;
   for (int i = 0; i < HISTORY; i++)
      longest = pace.work[i] > longest ? pace.work[i] : longest;
   double needed = longest + margin + pace.extra + (beat.steady ? beat.lead : 0);
   if (pace.next >= HISTORY && needed < tv.period)
      sleep_until(tv.shown + (int64_t)(tv.period - needed));
   pace.started = now();
}

/* NVIDIA dithers a signal of 8 bits per colour unless told not to, which raises
 * scattered dots by one step. The pictures already have 8 bits, so switch it off.
 *
 * The driver acts on the value only while the TV is on, and only when it differs
 * from the one it has stored. An earlier game may have stored "off" already, and
 * the TV may have been set up anew since. So pass through "auto" then. */
static void stop_dithering(void)
{
   drmModeObjectProperties *list =
      drmModeObjectGetProperties(tv.fd, tv.connector, DRM_MODE_OBJECT_CONNECTOR);
   for (uint32_t i = 0; list && i < list->count_props; i++)
   {
      drmModePropertyRes *property = drmModeGetProperty(tv.fd, list->props[i]);
      if (property && !strcmp(property->name, "dithering mode"))
      {
         const struct drm_mode_property_enum *off = NULL, *automatic = NULL;
         for (int j = 0; j < property->count_enums; j++)
            if (!strcmp(property->enums[j].name, "off"))
               off = &property->enums[j];
            else if (!strcmp(property->enums[j].name, "auto"))
               automatic = &property->enums[j];
         if (off && automatic && list->prop_values[i] == off->value)
            drmModeObjectSetProperty(tv.fd, tv.connector, DRM_MODE_OBJECT_CONNECTOR,
                                     property->prop_id, automatic->value);
         if (off)
            drmModeObjectSetProperty(tv.fd, tv.connector, DRM_MODE_OBJECT_CONNECTOR,
                                     property->prop_id, off->value);
      }
      drmModeFreeProperty(property);
   }
   drmModeFreeObjectProperties(list);
}

/* GNOME's Night Light warms the picture through the display engine's gamma
 * table, and that table can stay in place after the TV is borrowed. Reset it
 * to a straight line when the TV goes on. */
static void reset_gamma(void)
{
   drmModeCrtc *crtc = drmModeGetCrtc(tv.fd, tv.crtc);
   int length = crtc ? crtc->gamma_size : 0;
   if (crtc)
      drmModeFreeCrtc(crtc);
   if (length < 2 || length > 65536)
      return;
   uint32_t size = (uint32_t)length;
   uint16_t *ramp = malloc(size * sizeof(*ramp));
   if (!ramp)
      return;
   for (uint32_t i = 0; i < size; i++)
      ramp[i] = (uint16_t)((uint64_t)i * 65535 / (size - 1));
   drmModeCrtcSetGamma(tv.fd, tv.crtc, size, ramp, ramp, ramp);
   free(ramp);
}

static void show(uint32_t buffer)
{
   wait_for_tv();
   int64_t done_at = now();
   int64_t work_ns = pace.started ? done_at - pace.started : 0;
   if (pace.started)
      pace.work[pace.next++ % HISTORY] = (double)work_ns;
   if (!tv.on)
   {
      const char *clock = getenv("TUBEPLAY_LEASE_CLOCK");
      beat.off |= clock && !strcmp(clock, "0");
      if (!tv.dry && drmModeSetCrtc(tv.fd, tv.crtc, buffer, 0, 0, &tv.connector, 1, &tv.mode))
      {
         failed("the kernel refused to switch the TV on");
         tv.lost = true;
      }
      else if (!tv.dry)
      {
         stop_dithering();
         reset_gamma();
      }
      tv.on = true;
      tv.showing = buffer;
      tv.shown = tv.previous = now();
      open_pace_log();
      if (!tv.lost)
         report("shown\n");
      return;
   }
   aim();
   if (!tv.dry && !tv.lost
       && drmModePageFlip(tv.fd, tv.crtc, buffer, DRM_MODE_PAGE_FLIP_EVENT, NULL))
      lose_tv();
   tv.coming = buffer;
   pace.coming_hold = pace.started > pace.hold_began ? pace.started - pace.hold_began : 0;
   pace.coming_work = work_ns;
   pace.coming_gpu_wait = pace.gpu_done > pace.present_enter ? pace.gpu_done - pace.present_enter : 0;
   pace.coming_sent = beat.sent;
   pace.coming_in_time = beat.in_time;
   coming_number = frame_number;
   coming_handed_over = handed_over;
   frame_number = -1;
}

/* --- Vulkan: what lies below this layer ------------------------------------ */

static PFN_vkGetInstanceProcAddr next_instance_proc;
static PFN_vkGetDeviceProcAddr next_device_proc;
static VkInstance the_instance;
static VkPhysicalDevice the_gpu;
static VkDevice the_device;
static VkQueue the_queue;
static VkFence the_fence;
/* Vulkan forbids two threads on one queue, and this layer also submits. */
static pthread_mutex_t queue_mutex = PTHREAD_MUTEX_INITIALIZER;

#define INSTANCE(name) ((PFN_##name)next_instance_proc(the_instance, #name))
#define DEVICE(name) ((PFN_##name)next_device_proc(the_device, #name))

static struct
{
   PFN_vkQueueSubmit submit;
   PFN_vkQueueSubmit2 submit2;
   PFN_vkQueueWaitIdle queue_idle;
   PFN_vkDeviceWaitIdle device_idle;
   PFN_vkWaitForFences wait;
   PFN_vkResetFences reset;
} below;

struct chain
{
   uint32_t count, turn;
   VkImage images[MAX_IMAGES];
   VkDeviceMemory memory[MAX_IMAGES];
   uint32_t handles[MAX_IMAGES], buffers[MAX_IMAGES];
};

static VKAPI_ATTR VkResult VKAPI_CALL CreateInstance(const VkInstanceCreateInfo *info,
      const VkAllocationCallbacks *allocator, VkInstance *instance)
{
   VkLayerInstanceCreateInfo *link = (VkLayerInstanceCreateInfo *)info->pNext;
   while (link && !(link->sType == VK_STRUCTURE_TYPE_LOADER_INSTANCE_CREATE_INFO
                    && link->function == VK_LAYER_LINK_INFO))
      link = (VkLayerInstanceCreateInfo *)link->pNext;
   if (!link)
      return VK_ERROR_INITIALIZATION_FAILED;
   next_instance_proc = link->u.pLayerInfo->pfnNextGetInstanceProcAddr;
   link->u.pLayerInfo = link->u.pLayerInfo->pNext;
   /* RetroArch asks for an old version. Sharing pictures needs a newer one. */
   VkApplicationInfo application = { .sType = VK_STRUCTURE_TYPE_APPLICATION_INFO };
   if (info->pApplicationInfo)
      application = *info->pApplicationInfo;
   if (application.apiVersion < VK_API_VERSION_1_3)
      application.apiVersion = VK_API_VERSION_1_3;
   VkInstanceCreateInfo changed = *info;
   changed.pApplicationInfo = &application;
   PFN_vkCreateInstance create = (PFN_vkCreateInstance)next_instance_proc(NULL, "vkCreateInstance");
   VkResult result = create(&changed, allocator, instance);
   if (result == VK_SUCCESS)
      the_instance = *instance;
   return result;
}

static VKAPI_ATTR VkResult VKAPI_CALL CreateDevice(VkPhysicalDevice gpu,
      const VkDeviceCreateInfo *info, const VkAllocationCallbacks *allocator, VkDevice *device)
{
   static const char *const needed[] = {
      VK_KHR_EXTERNAL_MEMORY_FD_EXTENSION_NAME, VK_EXT_EXTERNAL_MEMORY_DMA_BUF_EXTENSION_NAME,
      VK_EXT_IMAGE_DRM_FORMAT_MODIFIER_EXTENSION_NAME,
   };
   VkLayerDeviceCreateInfo *link = (VkLayerDeviceCreateInfo *)info->pNext;
   while (link && !(link->sType == VK_STRUCTURE_TYPE_LOADER_DEVICE_CREATE_INFO
                    && link->function == VK_LAYER_LINK_INFO))
      link = (VkLayerDeviceCreateInfo *)link->pNext;
   if (!link)
      return VK_ERROR_INITIALIZATION_FAILED;
   PFN_vkGetInstanceProcAddr instance_proc = link->u.pLayerInfo->pfnNextGetInstanceProcAddr;
   next_device_proc = link->u.pLayerInfo->pfnNextGetDeviceProcAddr;
   link->u.pLayerInfo = link->u.pLayerInfo->pNext;

   VkDeviceCreateInfo changed = *info;
   const char **names = calloc(info->enabledExtensionCount + 3, sizeof(*names));
   if (!names)
      return VK_ERROR_OUT_OF_HOST_MEMORY;
   uint32_t count = info->enabledExtensionCount;
   for (uint32_t i = 0; i < count; i++)
      names[i] = info->ppEnabledExtensionNames[i];
   for (int i = 0; i < 3; i++)
   {
      bool there = false;
      for (uint32_t j = 0; j < info->enabledExtensionCount; j++)
         there |= !strcmp(names[j], needed[i]);
      if (!there)
         names[count++] = needed[i];
   }
   changed.enabledExtensionCount = count;
   changed.ppEnabledExtensionNames = names;
   PFN_vkCreateDevice create = (PFN_vkCreateDevice)instance_proc(the_instance, "vkCreateDevice");
   VkResult result = create(gpu, &changed, allocator, device);
   free(names);
   if (result != VK_SUCCESS)
      return result;
   the_gpu = gpu;
   the_device = *device;
   the_queue = VK_NULL_HANDLE;
   below.submit = DEVICE(vkQueueSubmit);
   below.submit2 = DEVICE(vkQueueSubmit2);
   below.queue_idle = DEVICE(vkQueueWaitIdle);
   below.device_idle = DEVICE(vkDeviceWaitIdle);
   below.wait = DEVICE(vkWaitForFences);
   below.reset = DEVICE(vkResetFences);
   VkFenceCreateInfo fence = { .sType = VK_STRUCTURE_TYPE_FENCE_CREATE_INFO };
   return DEVICE(vkCreateFence)(the_device, &fence, NULL, &the_fence);
}

static VKAPI_ATTR void VKAPI_CALL DestroyDevice(VkDevice device, const VkAllocationCallbacks *a)
{
   if (device == VK_NULL_HANDLE)
      return;
   if (device == the_device)
   {
      if (pace_log)
         fflush(pace_log);
      DEVICE(vkDestroyFence)(device, the_fence, NULL);
      the_queue = VK_NULL_HANDLE;
   }
   ((PFN_vkDestroyDevice)next_device_proc(device, "vkDestroyDevice"))(device, a);
}

static VKAPI_ATTR void VKAPI_CALL GetDeviceQueue(VkDevice device, uint32_t family, uint32_t index,
                                                 VkQueue *queue)
{
   DEVICE(vkGetDeviceQueue)(device, family, index, queue);
   if (!the_queue)
      the_queue = *queue;
}

static VKAPI_ATTR void VKAPI_CALL GetDeviceQueue2(VkDevice device, const VkDeviceQueueInfo2 *info,
                                                  VkQueue *queue)
{
   DEVICE(vkGetDeviceQueue2)(device, info, queue);
   if (!the_queue)
      the_queue = *queue;
}

static VKAPI_ATTR VkResult VKAPI_CALL QueueSubmit(VkQueue queue, uint32_t count,
                                                  const VkSubmitInfo *submits, VkFence fence)
{
   pthread_mutex_lock(&queue_mutex);
   VkResult result = below.submit(queue, count, submits, fence);
   pthread_mutex_unlock(&queue_mutex);
   return result;
}

static VKAPI_ATTR VkResult VKAPI_CALL QueueSubmit2(VkQueue queue, uint32_t count,
                                                   const VkSubmitInfo2 *submits, VkFence fence)
{
   pthread_mutex_lock(&queue_mutex);
   VkResult result = below.submit2(queue, count, submits, fence);
   pthread_mutex_unlock(&queue_mutex);
   return result;
}

static VKAPI_ATTR VkResult VKAPI_CALL QueueWaitIdle(VkQueue queue)
{
   pthread_mutex_lock(&queue_mutex);
   VkResult result = below.queue_idle(queue);
   pthread_mutex_unlock(&queue_mutex);
   return result;
}

static VKAPI_ATTR VkResult VKAPI_CALL DeviceWaitIdle(VkDevice device)
{
   pthread_mutex_lock(&queue_mutex);
   VkResult result = below.device_idle(device);
   pthread_mutex_unlock(&queue_mutex);
   return result;
}

/* --- Vulkan: the TV as a display and a surface ------------------------------ */

#define THE_DISPLAY ((VkDisplayKHR)(uintptr_t)1)
#define THE_MODE ((VkDisplayModeKHR)(uintptr_t)2)
#define THE_SURFACE ((VkSurfaceKHR)(uintptr_t)3)

/* Vulkan's way to return a list: first its length, then its items. */
#define RETURN_ONE(count, items, value) do { \
      if (!(items)) { *(count) = 1; return VK_SUCCESS; } \
      if (*(count) < 1) return VK_INCOMPLETE; \
      *(count) = 1; (items)[0] = (value); return VK_SUCCESS; \
   } while (0)

static VKAPI_ATTR VkResult VKAPI_CALL GetDisplays(VkPhysicalDevice gpu, uint32_t *count,
                                                  VkDisplayPropertiesKHR *items)
{
   (void)gpu;
   if (!open_tv())
      return VK_ERROR_INITIALIZATION_FAILED;
   VkDisplayPropertiesKHR value = { .display = THE_DISPLAY, .displayName = "TV",
      .physicalDimensions = { 400, 300 }, .physicalResolution = { tv.width, tv.lines },
      .supportedTransforms = VK_SURFACE_TRANSFORM_IDENTITY_BIT_KHR };
   RETURN_ONE(count, items, value);
}

static VKAPI_ATTR VkResult VKAPI_CALL GetPlanes(VkPhysicalDevice gpu, uint32_t *count,
                                                VkDisplayPlanePropertiesKHR *items)
{
   (void)gpu;
   VkDisplayPlanePropertiesKHR value = { .currentDisplay = THE_DISPLAY };
   RETURN_ONE(count, items, value);
}

static VKAPI_ATTR VkResult VKAPI_CALL GetPlaneDisplays(VkPhysicalDevice gpu, uint32_t plane,
                                                       uint32_t *count, VkDisplayKHR *items)
{
   (void)gpu; (void)plane;
   RETURN_ONE(count, items, THE_DISPLAY);
}

static VKAPI_ATTR VkResult VKAPI_CALL GetModes(VkPhysicalDevice gpu, VkDisplayKHR display,
                                               uint32_t *count, VkDisplayModePropertiesKHR *items)
{
   (void)gpu; (void)display;
   VkDisplayModePropertiesKHR value = { .displayMode = THE_MODE,
      .parameters = { { tv.width, tv.lines }, (uint32_t)(1e12 / tv.period + 0.5) } };
   RETURN_ONE(count, items, value);
}

static VKAPI_ATTR VkResult VKAPI_CALL CreateMode(VkPhysicalDevice gpu, VkDisplayKHR display,
      const VkDisplayModeCreateInfoKHR *info, const VkAllocationCallbacks *a, VkDisplayModeKHR *mode)
{
   (void)gpu; (void)display; (void)info; (void)a; (void)mode;
   return VK_ERROR_INITIALIZATION_FAILED; /* Only the checked mode exists. */
}

static VKAPI_ATTR VkResult VKAPI_CALL GetPlaneCapabilities(VkPhysicalDevice gpu,
      VkDisplayModeKHR mode, uint32_t plane, VkDisplayPlaneCapabilitiesKHR *value)
{
   (void)gpu; (void)mode; (void)plane;
   VkExtent2D whole = { tv.width, tv.lines };
   *value = (VkDisplayPlaneCapabilitiesKHR){
      .supportedAlpha = VK_DISPLAY_PLANE_ALPHA_OPAQUE_BIT_KHR, .minSrcExtent = whole,
      .maxSrcExtent = whole, .minDstExtent = whole, .maxDstExtent = whole };
   return VK_SUCCESS;
}

static VKAPI_ATTR VkResult VKAPI_CALL CreateSurface(VkInstance instance,
      const VkDisplaySurfaceCreateInfoKHR *info, const VkAllocationCallbacks *a,
      VkSurfaceKHR *surface)
{
   (void)instance; (void)info; (void)a;
   if (!open_tv())
      return VK_ERROR_INITIALIZATION_FAILED;
   *surface = THE_SURFACE;
   return VK_SUCCESS;
}

static VKAPI_ATTR void VKAPI_CALL DestroySurface(VkInstance instance, VkSurfaceKHR surface,
                                                 const VkAllocationCallbacks *a)
{ (void)instance; (void)surface; (void)a; }

static VKAPI_ATTR VkResult VKAPI_CALL GetSurfaceSupport(VkPhysicalDevice gpu, uint32_t family,
                                                        VkSurfaceKHR surface, VkBool32 *supported)
{
   (void)surface;
   VkQueueFamilyProperties families[16];
   uint32_t count = 16;
   INSTANCE(vkGetPhysicalDeviceQueueFamilyProperties)(gpu, &count, families);
   *supported = family < count && (families[family].queueFlags & VK_QUEUE_GRAPHICS_BIT);
   return VK_SUCCESS;
}

static VKAPI_ATTR VkResult VKAPI_CALL GetSurfaceCapabilities(VkPhysicalDevice gpu,
      VkSurfaceKHR surface, VkSurfaceCapabilitiesKHR *value)
{
   (void)gpu; (void)surface;
   VkExtent2D whole = { tv.width, tv.lines };
   *value = (VkSurfaceCapabilitiesKHR){ .minImageCount = 2, .maxImageCount = MAX_IMAGES,
      .currentExtent = whole, .minImageExtent = whole, .maxImageExtent = whole,
      .maxImageArrayLayers = 1, .supportedTransforms = VK_SURFACE_TRANSFORM_IDENTITY_BIT_KHR,
      .currentTransform = VK_SURFACE_TRANSFORM_IDENTITY_BIT_KHR,
      .supportedCompositeAlpha = VK_COMPOSITE_ALPHA_OPAQUE_BIT_KHR,
      .supportedUsageFlags = VK_IMAGE_USAGE_COLOR_ATTACHMENT_BIT | VK_IMAGE_USAGE_SAMPLED_BIT
                             | VK_IMAGE_USAGE_TRANSFER_SRC_BIT | VK_IMAGE_USAGE_TRANSFER_DST_BIT };
   return VK_SUCCESS;
}

static VKAPI_ATTR VkResult VKAPI_CALL GetSurfaceFormats(VkPhysicalDevice gpu, VkSurfaceKHR surface,
                                                        uint32_t *count, VkSurfaceFormatKHR *items)
{
   (void)gpu; (void)surface;
   VkSurfaceFormatKHR value = { FORMAT, VK_COLOR_SPACE_SRGB_NONLINEAR_KHR };
   RETURN_ONE(count, items, value);
}

static VKAPI_ATTR VkResult VKAPI_CALL GetPresentModes(VkPhysicalDevice gpu, VkSurfaceKHR surface,
                                                      uint32_t *count, VkPresentModeKHR *items)
{
   (void)gpu; (void)surface;
   RETURN_ONE(count, items, VK_PRESENT_MODE_FIFO_KHR);
}

/* --- Vulkan: pictures that the display engine can read ---------------------- */

/* Return the layouts that both the GPU can draw and the display engine can read. */
static uint32_t common_modifiers(VkImageUsageFlags usage, uint64_t *common)
{
   VkDrmFormatModifierPropertiesEXT drawable[64];
   VkDrmFormatModifierPropertiesListEXT list = {
      .sType = VK_STRUCTURE_TYPE_DRM_FORMAT_MODIFIER_PROPERTIES_LIST_EXT,
      .drmFormatModifierCount = 64, .pDrmFormatModifierProperties = drawable };
   VkFormatProperties2 properties = { .sType = VK_STRUCTURE_TYPE_FORMAT_PROPERTIES_2,
                                      .pNext = &list };
   INSTANCE(vkGetPhysicalDeviceFormatProperties2)(the_gpu, FORMAT, &properties);
   uint32_t count = 0;
   bool any = tv.fd < 0; /* A dry run without a card: there is no display engine to ask. */
   for (uint32_t i = 0; i < (any ? 1 : tv.modifier_count); i++)
      for (uint32_t j = 0; j < list.drmFormatModifierCount && count < MAX_MODIFIERS; j++)
      {
         if ((!any && drawable[j].drmFormatModifier != tv.modifiers[i])
             || drawable[j].drmFormatModifierPlaneCount != 1)
            continue;
         VkPhysicalDeviceImageDrmFormatModifierInfoEXT modifier = {
            .sType = VK_STRUCTURE_TYPE_PHYSICAL_DEVICE_IMAGE_DRM_FORMAT_MODIFIER_INFO_EXT,
            .drmFormatModifier = drawable[j].drmFormatModifier,
            .sharingMode = VK_SHARING_MODE_EXCLUSIVE };
         VkPhysicalDeviceExternalImageFormatInfo external = {
            .sType = VK_STRUCTURE_TYPE_PHYSICAL_DEVICE_EXTERNAL_IMAGE_FORMAT_INFO,
            .pNext = &modifier, .handleType = VK_EXTERNAL_MEMORY_HANDLE_TYPE_DMA_BUF_BIT_EXT };
         VkPhysicalDeviceImageFormatInfo2 question = {
            .sType = VK_STRUCTURE_TYPE_PHYSICAL_DEVICE_IMAGE_FORMAT_INFO_2, .pNext = &external,
            .format = FORMAT, .type = VK_IMAGE_TYPE_2D,
            .tiling = VK_IMAGE_TILING_DRM_FORMAT_MODIFIER_EXT, .usage = usage };
         VkImageFormatProperties2 answer = { .sType = VK_STRUCTURE_TYPE_IMAGE_FORMAT_PROPERTIES_2 };
         if (INSTANCE(vkGetPhysicalDeviceImageFormatProperties2)(the_gpu, &question, &answer)
             == VK_SUCCESS)
            common[count++] = drawable[j].drmFormatModifier;
      }
   return count;
}

static bool make_picture(struct chain *chain, uint32_t index, VkImageUsageFlags usage)
{
   uint64_t modifiers[MAX_MODIFIERS];
   uint32_t count = common_modifiers(usage, modifiers);
   if (!count)
      return failed("the GPU and the display engine share no picture layout");
   VkImageDrmFormatModifierListCreateInfoEXT layouts = {
      .sType = VK_STRUCTURE_TYPE_IMAGE_DRM_FORMAT_MODIFIER_LIST_CREATE_INFO_EXT,
      .drmFormatModifierCount = count, .pDrmFormatModifiers = modifiers };
   VkExternalMemoryImageCreateInfo external = {
      .sType = VK_STRUCTURE_TYPE_EXTERNAL_MEMORY_IMAGE_CREATE_INFO, .pNext = &layouts,
      .handleTypes = VK_EXTERNAL_MEMORY_HANDLE_TYPE_DMA_BUF_BIT_EXT };
   VkImageCreateInfo info = { .sType = VK_STRUCTURE_TYPE_IMAGE_CREATE_INFO, .pNext = &external,
      .imageType = VK_IMAGE_TYPE_2D, .format = FORMAT, .extent = { tv.width, tv.lines, 1 },
      .mipLevels = 1, .arrayLayers = 1, .samples = VK_SAMPLE_COUNT_1_BIT,
      .tiling = VK_IMAGE_TILING_DRM_FORMAT_MODIFIER_EXT, .usage = usage };
   VkImage image;
   if (DEVICE(vkCreateImage)(the_device, &info, NULL, &image) != VK_SUCCESS)
      return failed("the GPU cannot make a picture for the TV");
   chain->images[index] = image;

   VkMemoryRequirements needs;
   VkPhysicalDeviceMemoryProperties memory;
   DEVICE(vkGetImageMemoryRequirements)(the_device, image, &needs);
   INSTANCE(vkGetPhysicalDeviceMemoryProperties)(the_gpu, &memory);
   uint32_t type = 0;
   while (type < memory.memoryTypeCount
          && !((needs.memoryTypeBits >> type & 1)
               && (memory.memoryTypes[type].propertyFlags & VK_MEMORY_PROPERTY_DEVICE_LOCAL_BIT)))
      type++;
   VkMemoryDedicatedAllocateInfo dedicated = {
      .sType = VK_STRUCTURE_TYPE_MEMORY_DEDICATED_ALLOCATE_INFO, .image = image };
   VkExportMemoryAllocateInfo export = { .sType = VK_STRUCTURE_TYPE_EXPORT_MEMORY_ALLOCATE_INFO,
      .pNext = &dedicated, .handleTypes = VK_EXTERNAL_MEMORY_HANDLE_TYPE_DMA_BUF_BIT_EXT };
   VkMemoryAllocateInfo allocate = { .sType = VK_STRUCTURE_TYPE_MEMORY_ALLOCATE_INFO,
      .pNext = &export, .allocationSize = needs.size, .memoryTypeIndex = type };
   if (type == memory.memoryTypeCount
       || DEVICE(vkAllocateMemory)(the_device, &allocate, NULL, &chain->memory[index]) != VK_SUCCESS
       || DEVICE(vkBindImageMemory)(the_device, image, chain->memory[index], 0) != VK_SUCCESS)
      return failed("the GPU has no memory for the TV's picture");

   int fd = -1;
   VkMemoryGetFdInfoKHR share = { .sType = VK_STRUCTURE_TYPE_MEMORY_GET_FD_INFO_KHR,
      .memory = chain->memory[index], .handleType = VK_EXTERNAL_MEMORY_HANDLE_TYPE_DMA_BUF_BIT_EXT };
   VkImageDrmFormatModifierPropertiesEXT chosen = {
      .sType = VK_STRUCTURE_TYPE_IMAGE_DRM_FORMAT_MODIFIER_PROPERTIES_EXT };
   VkImageSubresource plane = { .aspectMask = VK_IMAGE_ASPECT_MEMORY_PLANE_0_BIT_EXT };
   VkSubresourceLayout layout;
   if (DEVICE(vkGetMemoryFdKHR)(the_device, &share, &fd) != VK_SUCCESS)
      return failed("the GPU cannot share its picture");
   if (tv.fd < 0)
   {
      static uint32_t pretended;
      close(fd);
      chain->buffers[index] = ++pretended; /* Only its number matters. */
      return true;
   }
   DEVICE(vkGetImageDrmFormatModifierPropertiesEXT)(the_device, image, &chosen);
   DEVICE(vkGetImageSubresourceLayout)(the_device, image, &plane, &layout);
   int refused = drmPrimeFDToHandle(tv.fd, fd, &chain->handles[index]);
   close(fd);
   if (refused)
      return failed("the kernel cannot take the GPU's picture");
   uint32_t handles[4] = { chain->handles[index] }, pitches[4] = { (uint32_t)layout.rowPitch };
   uint32_t offsets[4] = { (uint32_t)layout.offset };
   uint64_t used[4] = { chosen.drmFormatModifier };
   if (drmModeAddFB2WithModifiers(tv.fd, tv.width, tv.lines, XR24, handles, pitches, offsets, used,
                                  &chain->buffers[index], DRM_MODE_FB_MODIFIERS))
      return failed("the display engine refused the GPU's picture");
   return true;
}

static VKAPI_ATTR void VKAPI_CALL DestroySwapchain(VkDevice device, VkSwapchainKHR handle,
                                                   const VkAllocationCallbacks *a)
{
   struct chain *chain = (struct chain *)(uintptr_t)handle;
   (void)a;
   if (!chain)
      return;
   DeviceWaitIdle(device);
   wait_for_tv();
   for (uint32_t i = 0; i < chain->count; i++)
   {
      if (chain->buffers[i])
         retire(chain->buffers[i]);
      if (chain->handles[i])
         drmCloseBufferHandle(tv.fd, chain->handles[i]);
      DEVICE(vkDestroyImage)(device, chain->images[i], NULL);
      DEVICE(vkFreeMemory)(device, chain->memory[i], NULL);
   }
   free(chain);
}

static VKAPI_ATTR VkResult VKAPI_CALL CreateSwapchain(VkDevice device,
      const VkSwapchainCreateInfoKHR *info, const VkAllocationCallbacks *a, VkSwapchainKHR *handle)
{
   struct chain *chain = calloc(1, sizeof(*chain));
   if (!chain)
      return VK_ERROR_OUT_OF_HOST_MEMORY;
   chain->count = info->minImageCount < 2 ? 2 : info->minImageCount;
   if (chain->count > MAX_IMAGES)
      chain->count = MAX_IMAGES;
   for (uint32_t i = 0; i < chain->count; i++)
      if (!make_picture(chain, i, info->imageUsage))
      {
         DestroySwapchain(device, (VkSwapchainKHR)(uintptr_t)chain, a);
         return VK_ERROR_INITIALIZATION_FAILED;
      }
   *handle = (VkSwapchainKHR)(uintptr_t)chain;
   return VK_SUCCESS;
}

static VKAPI_ATTR VkResult VKAPI_CALL GetSwapchainImages(VkDevice device, VkSwapchainKHR handle,
                                                         uint32_t *count, VkImage *images)
{
   struct chain *chain = (struct chain *)(uintptr_t)handle;
   (void)device;
   if (!images)
   {
      *count = chain->count;
      return VK_SUCCESS;
   }
   uint32_t room = *count;
   *count = room < chain->count ? room : chain->count;
   memcpy(images, chain->images, *count * sizeof(*images));
   return room < chain->count ? VK_INCOMPLETE : VK_SUCCESS;
}

static VKAPI_ATTR VkResult VKAPI_CALL AcquireNextImage(VkDevice device, VkSwapchainKHR handle,
      uint64_t timeout, VkSemaphore semaphore, VkFence fence, uint32_t *index)
{
   struct chain *chain = (struct chain *)(uintptr_t)handle;
   (void)device; (void)timeout;
   /* Never more than one picture under way: a queue is what makes games lag. */
   wait_for_tv();
   do
      chain->turn = (chain->turn + 1) % chain->count;
   while (chain->buffers[chain->turn] == tv.showing);
   *index = chain->turn;
   VkResult result = VK_SUCCESS;
   if (semaphore || fence)
   {
      VkSubmitInfo submit = { .sType = VK_STRUCTURE_TYPE_SUBMIT_INFO,
         .signalSemaphoreCount = semaphore ? 1 : 0, .pSignalSemaphores = &semaphore };
      result = QueueSubmit(the_queue, 1, &submit, fence);
   }
   if (tv.on)
      hold_back();
   return result;
}

static VKAPI_ATTR VkResult VKAPI_CALL QueuePresent(VkQueue queue, const VkPresentInfoKHR *info)
{
   struct chain *chain = (struct chain *)(uintptr_t)info->pSwapchains[0];
   VkPipelineStageFlags stages[8];
   for (int i = 0; i < 8; i++)
      stages[i] = VK_PIPELINE_STAGE_ALL_COMMANDS_BIT;
   VkSubmitInfo submit = { .sType = VK_STRUCTURE_TYPE_SUBMIT_INFO,
      .waitSemaphoreCount = info->waitSemaphoreCount < 8 ? info->waitSemaphoreCount : 8,
      .pWaitSemaphores = info->pWaitSemaphores, .pWaitDstStageMask = stages };
   /* The kernel shows a picture as it is, so it must be finished first. */
   pace.present_enter = now();
   VkResult result = QueueSubmit(queue, 1, &submit, the_fence);
   if (result == VK_SUCCESS)
   {
      below.wait(the_device, 1, &the_fence, VK_TRUE, UINT64_MAX);
      below.reset(the_device, 1, &the_fence);
      pace.gpu_done = now();
      show(chain->buffers[info->pImageIndices[0]]);
   }
   if (info->pResults)
      info->pResults[0] = result;
   return result;
}

/* --- Vulkan: how the loader finds all this ---------------------------------- */

static PFN_vkVoidFunction VKAPI_CALL instance_proc(VkInstance instance, const char *name);
static PFN_vkVoidFunction VKAPI_CALL device_proc(VkDevice device, const char *name);

#define ENTRY(name, function) { name, (PFN_vkVoidFunction)function }
static const struct entry { const char *name; PFN_vkVoidFunction function; } instance_entries[] = {
   ENTRY("vkGetInstanceProcAddr", instance_proc),
   ENTRY("vkCreateInstance", CreateInstance),
   ENTRY("vkCreateDevice", CreateDevice),
   ENTRY("vkGetPhysicalDeviceDisplayPropertiesKHR", GetDisplays),
   ENTRY("vkGetPhysicalDeviceDisplayPlanePropertiesKHR", GetPlanes),
   ENTRY("vkGetDisplayPlaneSupportedDisplaysKHR", GetPlaneDisplays),
   ENTRY("vkGetDisplayModePropertiesKHR", GetModes),
   ENTRY("vkCreateDisplayModeKHR", CreateMode),
   ENTRY("vkGetDisplayPlaneCapabilitiesKHR", GetPlaneCapabilities),
   ENTRY("vkCreateDisplayPlaneSurfaceKHR", CreateSurface),
   ENTRY("vkDestroySurfaceKHR", DestroySurface),
   ENTRY("vkGetPhysicalDeviceSurfaceSupportKHR", GetSurfaceSupport),
   ENTRY("vkGetPhysicalDeviceSurfaceCapabilitiesKHR", GetSurfaceCapabilities),
   ENTRY("vkGetPhysicalDeviceSurfaceFormatsKHR", GetSurfaceFormats),
   ENTRY("vkGetPhysicalDeviceSurfacePresentModesKHR", GetPresentModes),
}, device_entries[] = {
   ENTRY("vkGetDeviceProcAddr", device_proc),
   ENTRY("vkDestroyDevice", DestroyDevice),
   ENTRY("vkGetDeviceQueue", GetDeviceQueue),
   ENTRY("vkGetDeviceQueue2", GetDeviceQueue2),
   ENTRY("vkQueueSubmit", QueueSubmit),
   ENTRY("vkQueueSubmit2", QueueSubmit2),
   ENTRY("vkQueueSubmit2KHR", QueueSubmit2),
   ENTRY("vkQueueWaitIdle", QueueWaitIdle),
   ENTRY("vkDeviceWaitIdle", DeviceWaitIdle),
   ENTRY("vkCreateSwapchainKHR", CreateSwapchain),
   ENTRY("vkDestroySwapchainKHR", DestroySwapchain),
   ENTRY("vkGetSwapchainImagesKHR", GetSwapchainImages),
   ENTRY("vkAcquireNextImageKHR", AcquireNextImage),
   ENTRY("vkQueuePresentKHR", QueuePresent),
};

#define FIND(entries) \
   for (size_t i = 0; i < sizeof(entries) / sizeof(entries[0]); i++) \
      if (!strcmp(entries[i].name, name)) \
         return entries[i].function

static PFN_vkVoidFunction VKAPI_CALL device_proc(VkDevice device, const char *name)
{
   FIND(device_entries);
   return next_device_proc(device, name);
}

static PFN_vkVoidFunction VKAPI_CALL instance_proc(VkInstance instance, const char *name)
{
   FIND(instance_entries);
   FIND(device_entries);
   return next_instance_proc ? next_instance_proc(instance, name) : NULL;
}

EXPORT VKAPI_ATTR VkResult VKAPI_CALL vkNegotiateLoaderLayerInterfaceVersion(
      VkNegotiateLayerInterface *interface)
{
   if (interface->loaderLayerInterfaceVersion < 2)
      return VK_ERROR_INITIALIZATION_FAILED;
   interface->loaderLayerInterfaceVersion = 2;
   interface->pfnGetInstanceProcAddr = instance_proc;
   interface->pfnGetDeviceProcAddr = device_proc;
   interface->pfnGetPhysicalDeviceProcAddr = NULL;
   return VK_SUCCESS;
}
