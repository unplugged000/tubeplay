/* Tests for the parts of tvlease.c that decide something, without a TV.
 *
 * It includes the library's source, and stands in for the kernel and the
 * clock. `make check` builds it with the address and undefined behaviour
 * sanitizers.
 */

#define _GNU_SOURCE
#include <errno.h>
#include <math.h>
#include <poll.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <time.h>

static int fake_poll(struct pollfd *wait, nfds_t count, int timeout);
static int fake_clock(clockid_t clock, struct timespec *at);
static int fake_sleep(clockid_t clock, int flags, const struct timespec *until,
                      struct timespec *left);
#define poll fake_poll
#define clock_gettime fake_clock
#define clock_nanosleep fake_sleep
#include "../../native/display/tvlease.c"

#define CHECK(what) do { \
      if (!(what)) { \
         fprintf(stderr, "%s:%d: not true: %s\n", __FILE__, __LINE__, #what); exit(1); } \
   } while (0)

#define PERIOD 16683350 /* Nanoseconds of a refresh at 59.94 Hz. */

/* --- The clock and the kernel ----------------------------------------------- */

static int64_t clock_now;
static drmModeModeInfo modes[8];
static drmModeConnector connector = { .modes = modes };
static uint32_t crtcs[1] = { 7 };
static drmModeRes resources = { .count_crtcs = 1, .crtcs = crtcs };
static bool flips = true; /* The TV answers. */
static int interruptions;
static uint32_t on_tv;      /* What the kernel shows. */
static uint32_t flipping;   /* What it shows from the next refresh on. */
static int64_t flip_sent, went_up; /* When a picture was sent, and really went up. */
static double monitor_phase; /* In ns. */
static int64_t deadline; /* How long before a refresh a picture has to be there. */
static double monitor; /* The refresh of the PC's own monitor, which delays the reports. */
static int64_t raster; /* Where the TV's refresh is, in ns. A new mode elsewhere can move it. */
static bool slips; /* The kernel shows the next picture a refresh late, for no reason. */
static int64_t tv_period = PERIOD; /* Active refresh period for fake drmHandleEvent. */
static uint32_t removed[64];
static int removed_count;
static bool can_dither = true; /* The driver has a "dithering mode". */
static uint64_t dithering_stored, dithering_applied; /* 0 is auto, 1 is off. */
static int gamma_size = 256;
static int gamma_sets;
static uint16_t gamma_red[256], gamma_green[256], gamma_blue[256];

static int fake_clock(clockid_t clock, struct timespec *at)
{
   (void)clock;
   at->tv_sec = clock_now / 1000000000;
   at->tv_nsec = clock_now % 1000000000;
   return 0;
}

static int fake_sleep(clockid_t clock, int flags, const struct timespec *until,
                      struct timespec *left)
{
   int64_t when = (int64_t)until->tv_sec * 1000000000 + until->tv_nsec;
   (void)clock; (void)flags; (void)left;
   clock_now = when > clock_now ? when : clock_now;
   return 0;
}

static int fake_poll(struct pollfd *wait, nfds_t count, int timeout)
{
   (void)wait; (void)count;
   if (interruptions > 0)
   {
      interruptions--;
      errno = EINTR;
      return -1;
   }
   if (flips)
      return 1;
   clock_now += timeout * MS;
   return 0;
}

int drmHandleEvent(int fd, drmEventContextPtr events)
{
   went_up = ((flip_sent + deadline - raster) / tv_period + 1 + slips) * tv_period + raster;
   slips = false;
   int64_t reported = went_up;
   if (monitor > 0)
      reported = (int64_t)(ceil((went_up + 0.1 * MS - monitor_phase) * monitor / 1e9)
                           * 1e9 / monitor + monitor_phase);
   clock_now = reported > clock_now ? reported : clock_now;
   on_tv = flipping;
   events->page_flip_handler(fd, 0, (unsigned)(clock_now / 1000000000),
                             (unsigned)(clock_now % 1000000000 / 1000), NULL);
   return 0;
}

int drmModeSetCrtc(int fd, uint32_t crtc, uint32_t buffer, uint32_t x, uint32_t y,
                   uint32_t *connectors, int count, drmModeModeInfoPtr mode)
{
   (void)fd; (void)crtc; (void)x; (void)y; (void)connectors; (void)count; (void)mode;
   on_tv = buffer;
   return 0;
}

int drmModePageFlip(int fd, uint32_t crtc, uint32_t buffer, uint32_t flags, void *data)
{
   (void)fd; (void)crtc; (void)flags; (void)data;
   flipping = buffer;
   flip_sent = clock_now;
   return 0;
}

int drmModeRmFB(int fd, uint32_t buffer)
{
   (void)fd;
   CHECK(buffer != on_tv && buffer != flipping); /* Removing active or pending FB cuts TV off. */
   removed[removed_count++ % 64] = buffer;
   return 0;
}

drmModeResPtr drmModeGetResources(int fd) { (void)fd; return &resources; }
drmModeConnectorPtr drmModeGetConnector(int fd, uint32_t id) { (void)fd; (void)id; return &connector; }
void drmModeFreeResources(drmModeResPtr p) { (void)p; }
void drmModeFreeConnector(drmModeConnectorPtr p) { (void)p; }

drmModeObjectPropertiesPtr drmModeObjectGetProperties(int fd, uint32_t id, uint32_t type)
{
   static uint32_t ids[1] = { 3 };
   static uint64_t values[1];
   static drmModeObjectProperties list = { .props = ids, .prop_values = values };
   (void)fd; (void)id; (void)type;
   list.count_props = can_dither;
   values[0] = dithering_stored;
   return &list;
}

drmModePropertyPtr drmModeGetProperty(int fd, uint32_t id)
{
   static struct drm_mode_property_enum enums[] = { { 0, "auto" }, { 1, "off" } };
   static drmModePropertyRes property = { .name = "dithering mode", .count_enums = 2 };
   (void)fd;
   property.prop_id = id;
   property.enums = enums;
   return &property;
}

/* As NVIDIA's driver: it acts only on a new value, and only while the TV is on. */
int drmModeObjectSetProperty(int fd, uint32_t id, uint32_t type, uint32_t property, uint64_t value)
{
   (void)fd; (void)id; (void)type; (void)property;
   if (on_tv && value != dithering_stored)
      dithering_applied = value;
   dithering_stored = value;
   return 0;
}

void drmModeFreeObjectProperties(drmModeObjectPropertiesPtr p) { (void)p; }
void drmModeFreeProperty(drmModePropertyPtr p) { (void)p; }

drmModeCrtcPtr drmModeGetCrtc(int fd, uint32_t id)
{
   static drmModeCrtc crtc;
   (void)fd;
   crtc.crtc_id = id;
   crtc.gamma_size = gamma_size;
   return &crtc;
}

void drmModeFreeCrtc(drmModeCrtcPtr p) { (void)p; }

int drmModeCrtcSetGamma(int fd, uint32_t id, uint32_t size, const uint16_t *red,
                        const uint16_t *green, const uint16_t *blue)
{
   (void)fd; (void)id;
   CHECK(size <= 256);
   memcpy(gamma_red, red, size * sizeof(*red));
   memcpy(gamma_green, green, size * sizeof(*green));
   memcpy(gamma_blue, blue, size * sizeof(*blue));
   gamma_sets++;
   return 0;
}

static void start(void)
{
   memset(&tv, 0, sizeof(tv));
   memset(&pace, 0, sizeof(pace));
   memset(&beat, 0, sizeof(beat));
   monitor = 0;
   raster = 0;
   slips = false;
   tv_period = PERIOD;
   tv.period = PERIOD;
   clock_now = 1000 * (int64_t)PERIOD;
   flips = true;
   interruptions = removed_count = 0;
   on_tv = flipping = 0;
   can_dither = true;
   dithering_stored = dithering_applied = 0;
   gamma_size = 256;
   gamma_sets = 0;
   memset(gamma_red, 0, sizeof(gamma_red));
   memset(gamma_green, 0, sizeof(gamma_green));
   memset(gamma_blue, 0, sizeof(gamma_blue));
}

/* --- The mode ---------------------------------------------------------------- */

static drmModeModeInfo tv_mode(double refresh)
{
   drmModeModeInfo mode = { .hdisplay = 2560, .vdisplay = 240, .htotal = 3200, .vtotal = 262 };
   mode.clock = (uint32_t)(refresh * mode.htotal * mode.vtotal / 1000 + 0.5);
   return mode;
}

static double chosen_refresh(void)
{
   return tv.mode.clock * 1000.0 / tv.mode.htotal / tv.mode.vtotal;
}

static void test_the_closest_mode_wins_in_any_order(void)
{
   const double rates[] = { 59.92, 59.94, 59.97, 59.90 };
   for (int first = 0; first < 4; first++)
   {
      start();
      for (int i = 0; i < 4; i++)
         modes[i] = tv_mode(rates[(first + i) % 4]);
      connector.count_modes = 4;
      tv.width = 2560;
      tv.lines = 240;
      tv.refresh = 59.94;
      CHECK(choose_mode());
      CHECK(chosen_refresh() > 59.935 && chosen_refresh() < 59.945);
      CHECK(tv.crtc == 7);
   }
}

static void test_no_other_mode_will_do(void)
{
   start();
   modes[0] = tv_mode(59.94);
   connector.count_modes = 1;
   tv.width = 2560;
   tv.lines = 240;
   tv.refresh = 55;
   CHECK(!choose_mode());
   tv.refresh = 59.94;
   tv.lines = 288;
   CHECK(!choose_mode());
}

static void test_one_pc_mode_among_ours_is_refused(void)
{
   const drmModeModeInfo pc[] = {
      { .hdisplay = 1920, .vdisplay = 1080, .htotal = 2200, .vtotal = 1125, .clock = 148500 },
      { .hdisplay = 640, .vdisplay = 480, .htotal = 800, .vtotal = 525, .clock = 25175 },
      { .hdisplay = 640, .vdisplay = 480, .clock = 25175 }, /* Nonsense from a driver. */
   };
   for (int i = 0; i < 3; i++)
   {
      start();
      modes[0] = tv_mode(59.94);
      modes[1] = pc[i];
      connector.count_modes = 2;
      tv.width = 2560;
      tv.lines = 240;
      tv.refresh = 59.94;
      CHECK(!choose_mode());
   }
}

/* --- Pictures ---------------------------------------------------------------- */

static void test_a_picture_stays_until_the_tv_has_left_it(void)
{
   start();
   show(1);
   show(2);
   retire(1);
   retire(2);
   CHECK(removed_count == 0);
   show(3);
   CHECK(removed_count == 1 && removed[0] == 1);
   show(4);
   CHECK(removed_count == 2 && removed[1] == 2);
   retire(9);
   CHECK(removed_count == 3 && tv.retired_count == 0);
}

static void test_many_picture_sizes_in_a_row(void)
{
   start();
   for (uint32_t size = 0; size < 200; size++)
   {
      for (uint32_t i = 0; i < MAX_IMAGES; i++)
         show(1 + size * MAX_IMAGES + i);
      for (uint32_t i = 0; i < MAX_IMAGES; i++)
         retire(1 + size * MAX_IMAGES + i);
      CHECK(tv.retired_count <= 2);
   }
   show(100000);
   show(100001);
   show(100002);
   CHECK(tv.retired_count == 0 && removed_count == 200 * MAX_IMAGES);
}

static void test_the_picture_is_not_dithered(void)
{
   start();
   show(1);
   CHECK(dithering_applied == 1);
   /* A later game finds "off" stored, on a TV that dithers again. */
   start();
   dithering_stored = 1;
   show(1);
   CHECK(dithering_applied == 1);
   /* Other drivers have no such setting. */
   start();
   can_dither = false;
   show(1);
   CHECK(dithering_stored == 0 && !tv.lost);
}

static void test_the_gamma_table_is_reset(void)
{
   start();
   show(1);
   CHECK(gamma_sets == 1);
   CHECK(gamma_red[0] == 0 && gamma_green[0] == 0 && gamma_blue[0] == 0);
   CHECK(gamma_red[255] == 65535 && gamma_green[255] == 65535 && gamma_blue[255] == 65535);
   CHECK(gamma_red[128] == gamma_green[128] && gamma_green[128] == gamma_blue[128]);
   CHECK(gamma_red[128] == 128 * 65535 / 255);
   /* Later frames do not touch it again. */
   show(2);
   CHECK(gamma_sets == 1);
   /* Drivers with no gamma table are skipped. */
   start();
   gamma_size = 0;
   show(1);
   CHECK(gamma_sets == 0 && !tv.lost);
}

/* --- Timing ------------------------------------------------------------------ */

static void test_a_signal_does_not_lose_the_tv(void)
{
   start();
   show(1);
   show(2);
   interruptions = 3; /* poll() ends early when the program receives a signal. */
   show(3);
   CHECK(!tv.lost);
   CHECK(tv.showing == 2 && tv.coming == 3);
}

static void test_a_tv_that_went_away_does_not_stop_the_game(void)
{
   start();
   show(1);
   show(2);
   flips = false;
   show(3);
   CHECK(tv.lost);
   int64_t before = clock_now;
   for (uint32_t i = 4; i < 64; i++)
      show(i);
   CHECK(clock_now - before > 58 * (int64_t)PERIOD && clock_now - before < 62 * (int64_t)PERIOD);
}

static void test_the_game_waits_but_is_never_late(void)
{
   start();
   for (uint32_t frame = 1; frame < 1000; frame++)
   {
      int64_t before = clock_now;
      if (tv.on)
      {
         wait_for_tv();
         int64_t shown = tv.shown;
         hold_back();
         CHECK(clock_now < shown + PERIOD);
         if (frame > HISTORY + 2) /* It holds back once it knows the game. */
            CHECK(clock_now > shown + PERIOD / 2);
      }
      clock_now += (frame % 10 ? 2 : 4) * MS;
      show(1 + frame % 3);
      CHECK(frame < 3 || clock_now - before <= 2 * (int64_t)PERIOD);
      CHECK(frame < 3 || tv.shown - tv.previous < 1.5 * PERIOD);
   }
}

static void test_a_slow_game_is_not_held_back(void)
{
   start();
   for (uint32_t frame = 1; frame < 400; frame++)
   {
      if (tv.on)
      {
         wait_for_tv();
         int64_t before = clock_now;
         hold_back();
         CHECK(clock_now == before);
      }
      clock_now += 16 * MS;
      show(1 + frame % 3);
   }
}

/* Play a game, and return the time from reading the controller to the TV, on
 * average, in ms. Count the frames that came a refresh late. */
static double play(double monitor_refresh, bool off, int *late)
{
   int64_t last = 0;
   double lag = 0;
   int counted = 0;
   start();
   monitor = monitor_refresh;
   beat.off = off;
   *late = 0;
   for (uint32_t frame = 1; frame < 6000; frame++)
   {
      wait_for_tv();
      if (frame > 2000)
      {
         *late += went_up - last > 1.5 * PERIOD;
         lag += (double)(went_up - pace.started) / MS;
         counted++;
      }
      last = went_up;
      if (tv.on)
         hold_back();
      clock_now += (frame % 50 ? 1 : 2) * MS;
      show(1 + frame % 3);
   }
   return lag / counted;
}

static void test_late_reports_cost_no_lag(void)
{
   int late;
   /* No other monitor, and common ones. */
   const double monitors[] = { 0, 165.0, 144.0, 240.0, 75.0 };
   for (int i = 0; i < 5; i++)
   {
      double lag = play(monitors[i], false, &late);
      printf("monitor %6.2f Hz: %4.1f ms, %d late", monitors[i], lag, late);
      int old_late;
      double old = play(monitors[i], true, &old_late);
      printf("   the driver's reports: %4.1f ms, %d late\n", old, old_late);
      /* The reports beside a 75 Hz monitor can take 13 ms, which leaves little room. */
      CHECK(lag < 6 && late <= (monitors[i] > 70 && monitors[i] < 80 ? 20 : 0));
   }
}

static void test_a_tight_deadline_needs_no_corrections(void)
{
   int late;
   deadline = (int64_t)(2.5 * MS);
   double lag = play(165.0, false, &late);
   printf("a deadline 2.5 ms earlier: %4.1f ms, %d late, %d corrections\n", lag, late, beat.faults);
   CHECK(beat.faults == 0 && late == 0);
   /* A TV that needs even more teaches it. */
   deadline = (int64_t)(5 * MS);
   lag = play(165.0, false, &late);
   printf("a deadline 5 ms earlier: %4.1f ms, %d late, %d corrections\n", lag, late, beat.faults);
   CHECK(beat.faults > 0 && beat.faults < 6 && late == 0);
   deadline = 0;
}

static void test_a_monitor_in_step_with_the_tv_does_not_fool_it(void)
{
   int late;
   /* Exactly twice the TV's rate: every report is late by the same time. */
   double lag;
   for (monitor_phase = 0; monitor_phase < 8 * MS; monitor_phase += MS)
   {
      lag = play(2e9 / PERIOD, false, &late);
      printf("in step, %.0f ms late: %4.1f ms, %d late\n", monitor_phase / MS, lag, late);
      CHECK(late < 5 && lag < 12);
   }
   monitor_phase = 0;
   /* Almost the TV's rate: now and then a report takes a whole refresh, and the next
    * picture cannot leave before it. Nothing helps, but it must not get worse. */
   lag = play(60.0, false, &late);
   int old_late;
   double old = play(60.0, true, &old_late);
   printf("almost in step: %4.1f ms, %d late", lag, late);
   printf("   the driver's reports: %4.1f ms, %d late\n", old, old_late);
   CHECK(late < old_late * 1.15);
}

/* A recomp's pictures take from 1 to 6 ms, and now and then one takes 12. Return how many
 * refreshes went by without a new picture that the game was not to blame for. */
static int play_unevenly(int64_t moves_by, int slip_every, double *lag)
{
   int64_t last = 0;
   int lost = 0, counted = 0;
   start();
   *lag = 0;
   for (uint32_t frame = 1; frame < 12000; frame++)
   {
      wait_for_tv();
      if (frame > 1500)
      {
         lost += went_up - last > 1.5 * PERIOD;
         *lag += (double)(went_up - pace.started) / MS;
         counted++;
      }
      last = went_up;
      if (tv.on)
         hold_back();
      if (frame == 300)
         raster = moves_by;
      slips = slip_every && frame % (uint32_t)slip_every == 0;
      clock_now += (int64_t)((frame % 97 == 0 ? 12 : 1 + frame * 7 % 11 * 0.5) * MS);
      show(1 + frame % 3);
   }
   *lag /= counted;
   return lost;
}

/* The real TV's refresh can move: it was seen to move by 7.4 ms, some four seconds
 * after a game had taken it. A model that stays where it was then takes pictures that
 * are in time for late ones, and loses a refresh for each. */
static void test_a_refresh_that_moves_is_found_again(void)
{
   double lag, still;
   int before = play_unevenly(0, 0, &still);
   for (int64_t by = -14 * (int64_t)MS; by <= 14 * (int64_t)MS; by += 7 * (int64_t)MS)
   {
      int lost = play_unevenly(by, 0, &lag);
      printf("the refresh moves by %3.0f ms: %4.1f ms, %d lost\n", by / MS, lag, lost);
      CHECK(lost <= before + 2 && lag < still + 0.5);
   }
}

/* The kernel sometimes shows a picture late that it had in time. That is one lost
 * refresh, and no reason to change anything. */
static void test_a_slip_costs_one_refresh_only(void)
{
   double lag, still;
   int before = play_unevenly(7 * (int64_t)MS, 0, &still);
   int lost = play_unevenly(7 * (int64_t)MS, 300, &lag);
   printf("a slip every 300 pictures: %4.1f ms, %d lost, %d of them slips\n", lag, lost,
          10500 / 300);
   CHECK(lost <= before + 10500 / 300 + 3 && lag < still + 0.5);
   CHECK(beat.steady);
}

/* When a refresh moves earlier, beat.due must move with it instead of stepping back
 * into the previous refresh (shown_gap = 0, then a fake 2-refresh gap). */
static void test_a_moved_refresh_never_steps_back_before_sent(void)
{
   start();
   for (uint32_t frame = 1; frame < 400; frame++)
   {
      wait_for_tv();
      if (frame > 80)
      {
         CHECK(tv.shown >= beat.sent - (int64_t)TOLERANCE);
         CHECK(tv.shown - tv.previous > PERIOD / 2);
      }
      if (tv.on)
         hold_back();
      if (frame == 200)
         raster = -(int64_t)(6 * MS); /* Real shift (> SMALL_SHIFT). */
      if (frame == 260)
         raster = -(int64_t)(6.5 * MS); /* Small earlier nudge (<= SMALL_SHIFT). */
      clock_now += (int64_t)(3 * MS);
      show(1 + frame % 3);
   }
   CHECK(beat.steady);
   CHECK(pace.moved <= 2);
}

/* Kernel slips on pictures sent more than 10 ms before the refresh cannot be helped
 * by raising beat.lead (capped at 8 ms) and must not ruin latency. */
static void test_early_kernel_slips_do_not_escalate_lead(void)
{
   start();
   for (uint32_t frame = 1; frame < 600; frame++)
   {
      wait_for_tv();
      if (tv.on)
         hold_back();
      /* Slip every 30 frames (< CLOSE_FAULTS) on frames sent ~12 ms early. */
      slips = frame > 150 && frame % 30 == 0;
      pace.work[0] = 15 * MS; /* Prevent hold_back so sent is ~12-13 ms before refresh. */
      clock_now += (int64_t)(3 * MS);
      show(1 + frame % 3);
   }
   CHECK(beat.steady);
   CHECK(beat.lead == FIRST_LEAD);
   CHECK(beat.faults == 0);
}

/* --- Property-based randomized trace tests ---------------------------------- */

static uint64_t rng_next(uint64_t *state)
{
   uint64_t x = *state;
   x ^= x << 13;
   x ^= x >> 7;
   x ^= x << 17;
   *state = x;
   return x;
}

static double rng_unit(uint64_t *state)
{
   return (double)(rng_next(state) >> 11) * (1.0 / 9007199254740992.0);
}

/* Run 80 diverse randomized multi-hundred-frame traces: 20 steady-state traces checking
 * low-lag and near-zero late frames across 50-60.58 Hz modes and common monitors, plus
 * 60 stress traces with raster shifts, small drifts, isolated slips, 75 Hz / 2x-in-step
 * monitors, tighter deadlines, and EINTR. Every frame enforces clock-model monotonicity,
 * bounded lead/extra, and hold_back safety. */
static void test_clock_invariants_across_random_traces(void)
{
   int steady_checked = 0, storms_at_75 = 0;

   for (uint64_t run = 0; run <= 80; run++)
   {
      uint64_t trial = run < 80 ? run : 256; /* That one has the known limit below. */
      uint64_t rng = 0x9e3779b97f4a7c15ULL ^ ((trial + 1) * 0xbf58476d1ce4e5b9ULL);
      start();
      bool steady_trial = trial < 20;
      double tv_hz = 50.0 + rng_unit(&rng) * 10.58;
      int64_t period = (int64_t)(1e9 / tv_hz);
      tv_period = period;
      tv.period = (double)period;
      clock_now = 1000 * period;

      const double steady_monitors[] = { 0.0, 120.0, 144.0, 165.0, 240.0 };
      const double stress_monitors[] = { 0.0, 75.0, 120.0, 144.0, 165.0, 240.0, 2e9 / (double)period };
      monitor = steady_trial
         ? steady_monitors[rng_next(&rng) % (sizeof(steady_monitors) / sizeof(steady_monitors[0]))]
         : stress_monitors[rng_next(&rng) % (sizeof(stress_monitors) / sizeof(stress_monitors[0]))];
      /* Avoid low-order monitor harmonics (p/1, p/2, p/3) on steady trials; resonant
       * monitors are tested separately. */
      if (steady_trial && monitor > 0.0)
      {
         double ratio = monitor / tv_hz;
         if (fabs(ratio - round(ratio)) < 0.05
             || fabs(2 * ratio - round(2 * ratio)) < 0.04
             || fabs(3 * ratio - round(3 * ratio)) < 0.04)
         {
            double base = floor(ratio);
            const double offsets[] = { 0.17, 0.83, 1.17 };
            for (int i = 0; i < 3; i++)
            {
               double candidate = monitor / (base + offsets[i]);
               if (candidate >= 50.0 && candidate <= 60.58)
               {
                  tv_hz = candidate;
                  break;
               }
            }
            period = (int64_t)(1e9 / tv_hz);
            tv_period = period;
            tv.period = (double)period;
            clock_now = 1000 * period;
         }
         CHECK(fabs(monitor / tv_hz - round(monitor / tv_hz)) >= 0.05);
      }
      monitor_phase = rng_unit(&rng) * (monitor > 0.0 ? 1e9 / monitor : 0.0);
      deadline = (int64_t)(rng_unit(&rng) * (steady_trial ? 2.5 : 4.5) * MS);
      double monitor_delay = monitor > 0.0 ? 1000.0 / monitor : 0.0;
      double max_steady_peak = (double)period / MS - monitor_delay - (double)deadline / MS - 1.5;
      double steady_span = max_steady_peak > 3.0 ? max_steady_peak - 2.5 : 0.5;
      double base_work = steady_trial
         ? 0.5 + rng_unit(&rng) * (steady_span > 4.0 ? 4.0 : steady_span)
         : 1.0 + rng_unit(&rng) * 5.0;
      uint32_t shift_frame = (!steady_trial && rng_next(&rng) % 2 == 0)
         ? 180 + (uint32_t)(rng_next(&rng) % 220)
         : 0;
      int64_t shift_amount = (int64_t)((rng_unit(&rng) * 28.0 - 14.0) * MS);
      uint32_t drift_frame = (!steady_trial && rng_next(&rng) % 2 == 0)
         ? 350 + (uint32_t)(rng_next(&rng) % 200)
         : 0;
      int64_t drift_amount = (int64_t)((rng_unit(&rng) * 3.0 - 1.5) * MS); /* within SMALL_SHIFT */
      bool allow_slips = !steady_trial && (rng_next(&rng) % 3 == 0);
      bool had_steady = false;
      int64_t last_went_up = 0;
      int settled_late = 0, settled_frames = 0;
      double settled_lag = 0.0;

      for (uint32_t frame = 1; frame < 700; frame++)
      {
         int moved_before = pace.moved;
         wait_for_tv();
         if (frame >= 250 && last_went_up > 0)
         {
            settled_late += went_up - last_went_up > (int64_t)(1.5 * (double)period);
            settled_lag += (double)(went_up - pace.started) / MS;
            settled_frames++;
         }
         last_went_up = went_up;
         if (had_steady && beat.steady && tv.previous > 0)
         {
            int64_t min_step = (shift_frame == 0 && pace.moved == moved_before) ? period / 2 : 1;
            if (tv.shown < beat.sent - (int64_t)TOLERANCE
                || tv.shown - tv.previous < min_step)
            {
               fprintf(stderr,
                       "clock invariant failed (trial=%llu frame=%u hz=%.2f monitor=%.2f "
                       "deadline=%.2fms shift=%u:%.2fms drift=%u:%.2fms moved=%d->%d): "
                       "sent=%lld prev=%lld shown=%lld now=%lld min_step=%lld\n",
                       (unsigned long long)trial, frame, tv_hz, monitor, (double)deadline / MS,
                       shift_frame, (double)shift_amount / MS, drift_frame,
                       (double)drift_amount / MS, moved_before, pace.moved, (long long)beat.sent,
                       (long long)tv.previous, (long long)tv.shown, (long long)clock_now,
                       (long long)min_step);
               exit(1);
            }
         }
         CHECK(isfinite(beat.lead) && beat.lead >= 0.0 && beat.lead <= MAX_LEAD);
         CHECK(isfinite(pace.extra) && pace.extra >= 0.0 && pace.extra <= 6 * MS);
         if (beat.steady)
            had_steady = true;

         if (tv.on)
         {
            int64_t shown_before = tv.shown;
            int64_t before_hold = clock_now;
            hold_back();
            if (clock_now > before_hold && clock_now >= shown_before + period)
            {
               fprintf(stderr,
                       "hold_back overslept (trial=%llu frame=%u): before=%lld after=%lld "
                       "shown=%lld period=%lld\n",
                       (unsigned long long)trial, frame, (long long)before_hold,
                       (long long)clock_now, (long long)shown_before, (long long)period);
               exit(1);
            }
         }
         if (frame == shift_frame)
            raster += shift_amount;
         if (frame == drift_frame)
            raster += drift_amount;
         slips = allow_slips && frame > 140 && (rng_next(&rng) % 250 == 0);
         interruptions = (rng_next(&rng) % 120 == 0) ? 1 : 0;

         double work = steady_trial
            ? (frame % 64 == 0 ? base_work + 2.0 : base_work + rng_unit(&rng))
            : base_work + rng_unit(&rng) * 2.5 + (rng_next(&rng) % 90 == 0 ? 4.0 : 0.0);
         clock_now += (int64_t)(work * MS);
         show(1 + frame % 3);
      }

      /* Without a large shift of the raster, a small drift must not move the clock
       * again and again. Known limit: beside a 75 Hz monitor it can. */
      if (shift_frame == 0 && monitor == 75.0)
         storms_at_75 += pace.moved > 2;
      else if (shift_frame == 0)
      {
         if (pace.moved > 2)
         {
            fprintf(stderr,
                    "move storm without large shift (trial=%llu monitor=%.2f drift=%.2fms "
                    "moved=%d)\n",
                    (unsigned long long)trial, monitor, (double)drift_amount / MS, pace.moved);
            exit(1);
         }
      }

      /* Steady traces with headroom and no injected faults must stay locked, smooth, and low-lag. */
      if (steady_trial)
      {
         steady_checked++;
         CHECK(settled_frames > 0);
         CHECK(beat.steady);
         CHECK(pace.moved == 0);
         CHECK(beat.lead == FIRST_LEAD);
         double avg_lag = settled_lag / settled_frames;
         if (settled_late > 0 || avg_lag >= (double)period / MS)
         {
            fprintf(stderr,
                    "pacing regression (trial=%llu hz=%.2f monitor=%.2f deadline=%.2fms "
                    "base_work=%.2fms): late=%d avg_lag=%.2fms period=%.2fms\n",
                    (unsigned long long)trial, tv_hz, monitor, (double)deadline / MS, base_work,
                    settled_late, avg_lag, (double)period / MS);
            exit(1);
         }
      }
   }
   CHECK(steady_checked == 20);
   /* Reports come up to 13.3 ms late there, just under WIDEST_ARC, so find_refresh() can
    * settle a little late, and find_moved_refresh() then corrects it each time that a
    * report comes in time.
    *
    * To do: ask for a tighter arc before the clock counts as steady, or tell a first
    * correction from a move. Then try it on a real TV beside a 75 Hz monitor. */
   if (!storms_at_75)
   {
      fprintf(stderr, "Trace 256 no longer shows that a 75 Hz monitor moves the clock.\n"
                      "Play some thousand traces. If none does, delete that limit from %s.\n"
                      "Otherwise play one that does.\n", __FILE__);
      exit(1);
   }
   printf("known limit: beside a 75 Hz monitor the clock can move again and again (%s)\n",
          __FILE__);
   deadline = 0;
   monitor_phase = 0;
}

/* Randomized swapchain retirement sequences must never call drmModeRmFB on the active
 * scanout buffer (checked in fake drmModeRmFB), never overflow retired[], and drain all
 * retired buffers once superseded by two flips. */
static void test_random_buffer_retirements_never_remove_active_fb(void)
{
   for (uint64_t trial = 0; trial < 30; trial++)
   {
      uint64_t rng = 0x517cc1b727220a95ULL ^ ((trial + 1) * 0x2545f4914f6cdd1dULL);
      start();
      uint32_t next_id = 1;
      uint32_t live[MAX_IMAGES];
      for (int i = 0; i < MAX_IMAGES; i++)
         live[i] = next_id++;
      uint32_t retired_total = 0;

      for (int step = 0; step < 300; step++)
      {
         if (rng_next(&rng) % 5 == 0)
         {
            /* Recreate swapchain: retire current images and allocate fresh IDs. */
            for (int i = 0; i < MAX_IMAGES; i++)
            {
               retire(live[i]);
               retired_total++;
               live[i] = next_id++;
            }
            CHECK(tv.retired_count <= 2);
         }
         show(live[rng_next(&rng) % MAX_IMAGES]);
         CHECK(tv.retired_count <= 2);
      }
      /* Two flips onto fresh buffers guarantee every previously retired buffer drains. */
      show(next_id++);
      show(next_id++);
      CHECK(tv.retired_count == 0);
      CHECK((uint32_t)removed_count == retired_total);
   }
}

int main(void)
{
   setenv("TUBEPLAY_LEASE_STATUS", "/dev/null", 1);
   test_the_closest_mode_wins_in_any_order();
   test_no_other_mode_will_do();
   test_one_pc_mode_among_ours_is_refused();
   test_a_picture_stays_until_the_tv_has_left_it();
   test_many_picture_sizes_in_a_row();
   test_the_picture_is_not_dithered();
   test_the_gamma_table_is_reset();
   test_a_signal_does_not_lose_the_tv();
   test_a_tv_that_went_away_does_not_stop_the_game();
   test_the_game_waits_but_is_never_late();
   test_a_slow_game_is_not_held_back();
   test_late_reports_cost_no_lag();
   test_a_tight_deadline_needs_no_corrections();
   test_a_monitor_in_step_with_the_tv_does_not_fool_it();
   test_a_refresh_that_moves_is_found_again();
   test_a_slip_costs_one_refresh_only();
   test_a_moved_refresh_never_steps_back_before_sent();
   test_early_kernel_slips_do_not_escalate_lead();
   test_clock_invariants_across_random_traces();
   test_random_buffer_retirements_never_remove_active_fb();
   return 0;
}
