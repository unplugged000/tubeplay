/* ASan/UBSan tests for native/libretro/coreoptions.c with an in-process fake core.
 *
 * Covers fixed/offered/also/restart/device option precedence, wildcard (*) family
 * expansion, live overlay-shm option/cheat reloads, cheat-length safety limits and
 * retro_cheat_reset recovery, 60-frame disc tray swaps (including mid-tray change),
 * core timing log, and fast-forward button masking + away-time subtraction + budget.
 */

#define _GNU_SOURCE
#include <dlfcn.h>
#include <fcntl.h>
#include <stdbool.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/mman.h>
#include <sys/stat.h>
#include <time.h>
#include <unistd.h>

#include "../../native/display/tvoverlay.h"
#include "../../native/libretro/libretro.h"

/* coreoptions.c keeps option strings alive for the process because libretro cores
 * may cache const char * pointers from GET_VARIABLE across frames (coreoptions.c:165,332).
 * Suppress only keep() so LeakSanitizer stays active for all other allocations and files. */
const char *__lsan_default_suppressions(void) { return "leak:keep\n"; }

static void *fake_dlopen(const char *path, int flags);
static void *fake_dlsym(void *handle, const char *name);
static int fake_dlclose(void *handle);
static int fake_clock(clockid_t clock, struct timespec *at);

#define dlopen fake_dlopen
#define dlsym fake_dlsym
#define dlclose fake_dlclose
#define clock_gettime fake_clock
#include "../../native/libretro/coreoptions.c"
#undef clock_gettime
#undef dlclose
#undef dlsym
#undef dlopen

#define CHECK(what) do { \
      if (!(what)) { \
         fprintf(stderr, "%s:%d: not true: %s\n", __FILE__, __LINE__, #what); exit(1); } \
   } while (0)

/* --- Fake clock, frontend, and in-process libretro core --------------------- */

static int64_t fake_now_ns = 1000000000ll;
static int64_t core_run_cost_ns = 1000000ll; /* 1 ms default core frame cost. */
static int64_t fe_video_wait_ns;             /* Simulated vsync wait inside RetroArch. */
static int64_t fe_audio_wait_ns;             /* Simulated audio wait inside RetroArch. */

static int fake_clock(clockid_t clock, struct timespec *at)
{
   (void)clock;
   at->tv_sec = fake_now_ns / 1000000000ll;
   at->tv_nsec = fake_now_ns % 1000000000ll;
   return 0;
}

static retro_environment_t core_env;
static retro_video_refresh_t core_video;
static retro_audio_sample_t core_sample;
static retro_audio_sample_batch_t core_batch;
static retro_input_state_t core_input;

static int core_runs, fe_videos, fe_samples;
static size_t fe_batch_frames;
static int16_t seen_select, seen_r2, seen_a, seen_mask;
static bool hold_select, hold_r2, hold_a;
static unsigned last_port_device;

static int cheat_resets, cheat_count;
static char cheat_codes[16][600];

static bool tray_open;
static unsigned cur_disc, total_discs = 4;
static int eject_calls;

static bool dc_set_eject(bool ejected)
{
   tray_open = ejected;
   eject_calls++;
   return true;
}
static bool dc_get_eject(void) { return tray_open; }
static unsigned dc_get_index(void) { return cur_disc; }
static bool dc_set_index(unsigned index) { cur_disc = index; return true; }
static unsigned dc_get_num(void) { return total_discs; }

static void fake_core_init(void) {}
static void fake_core_deinit(void) {}
static unsigned fake_core_api_version(void) { return 1; }
static void fake_core_get_system_info(struct retro_system_info *i) { memset(i, 0, sizeof(*i)); }
static void fake_core_get_system_av_info(struct retro_system_av_info *av)
{
   memset(av, 0, sizeof(*av));
   av->timing.fps = 60.0;
   av->timing.sample_rate = 48000.0;
   av->geometry.base_width = 256;
   av->geometry.base_height = 224;
}
static void fake_core_set_environment(retro_environment_t cb) { core_env = cb; }
static void fake_core_set_video_refresh(retro_video_refresh_t cb) { core_video = cb; }
static void fake_core_set_audio_sample(retro_audio_sample_t cb) { core_sample = cb; }
static void fake_core_set_audio_sample_batch(retro_audio_sample_batch_t cb) { core_batch = cb; }
static void fake_core_set_input_poll(retro_input_poll_t cb) { (void)cb; }
static void fake_core_set_input_state(retro_input_state_t cb) { core_input = cb; }
static void fake_core_set_controller_port_device(unsigned p, unsigned d)
{ (void)p; last_port_device = d; }
static void fake_core_reset(void) {}
static size_t fake_core_serialize_size(void) { return 0; }
static bool fake_core_serialize(void *d, size_t s) { (void)d; (void)s; return false; }
static bool fake_core_unserialize(const void *d, size_t s) { (void)d; (void)s; return false; }
static bool fake_core_load_game(const struct retro_game_info *g) { (void)g; return true; }
static bool fake_core_load_game_special(unsigned t, const struct retro_game_info *i, size_t c)
{ (void)t; (void)i; (void)c; return false; }
static void fake_core_unload_game(void) {}
static unsigned fake_core_get_region(void) { return 0; }
static void *fake_core_get_memory_data(unsigned id) { (void)id; return NULL; }
static size_t fake_core_get_memory_size(unsigned id) { (void)id; return 0; }

static void fake_core_cheat_reset(void)
{
   cheat_resets++;
   cheat_count = 0;
}

static void fake_core_cheat_set(unsigned index, bool enabled, const char *code)
{
   (void)index;
   if (enabled && cheat_count < 16)
   {
      snprintf(cheat_codes[cheat_count], sizeof(cheat_codes[0]), "%s", code);
      cheat_count++;
   }
}

static void fake_core_run(void)
{
   core_runs++;
   fake_now_ns += core_run_cost_ns;
   if (core_input)
   {
      seen_select = core_input(0, RETRO_DEVICE_JOYPAD, 0, RETRO_DEVICE_ID_JOYPAD_SELECT);
      seen_r2 = core_input(0, RETRO_DEVICE_JOYPAD, 0, RETRO_DEVICE_ID_JOYPAD_R2);
      seen_a = core_input(0, RETRO_DEVICE_JOYPAD, 0, RETRO_DEVICE_ID_JOYPAD_A);
      seen_mask = core_input(0, RETRO_DEVICE_JOYPAD, 0, RETRO_DEVICE_ID_JOYPAD_MASK);
   }
   static const uint32_t pixel = 0;
   if (core_video)
      core_video(&pixel, 256, 224, 1024);
   static const int16_t pcm[4] = { 1, 2, 3, 4 };
   if (core_sample)
      core_sample(1, 2);
   if (core_batch)
      core_batch(pcm, 2);
}

static int fake_handle;
static void *fake_dlopen(const char *path, int flags)
{ (void)path; (void)flags; return &fake_handle; }
static int fake_dlclose(void *handle) { (void)handle; return 0; }

static void *fake_dlsym(void *handle, const char *name)
{
   (void)handle;
#define MATCH(fn) if (!strcmp(name, "retro_" #fn)) return (void *)fake_core_##fn;
   CORE_FUNCTIONS(MATCH)
#undef MATCH
   return NULL;
}

static int announced_count;
static bool fe_env(unsigned cmd, void *data)
{
   if (cmd == RETRO_ENVIRONMENT_SET_CORE_OPTIONS_V2 && data)
   {
      const struct retro_core_options_v2 *v2 = data;
      announced_count = 0;
      for (int i = 0; v2->definitions[i].key; i++)
         announced_count++;
      return true;
   }
   return false;
}
static void fe_video(const void *d, unsigned w, unsigned h, size_t p)
{
   (void)d; (void)w; (void)h; (void)p;
   fe_videos++;
   fake_now_ns += fe_video_wait_ns;
}
static void fe_sample(int16_t l, int16_t r) { (void)l; (void)r; fe_samples++; }
static size_t fe_batch(const int16_t *d, size_t n)
{
   (void)d;
   fe_batch_frames += n;
   fake_now_ns += fe_audio_wait_ns;
   return n;
}
static int16_t fe_input(unsigned port, unsigned dev, unsigned idx, unsigned id)
{
   (void)idx;
   if (port != 0 || (dev & RETRO_DEVICE_MASK) != RETRO_DEVICE_JOYPAD)
      return 0;
   if (id == RETRO_DEVICE_ID_JOYPAD_SELECT)
      return hold_select ? 1 : 0;
   if (id == RETRO_DEVICE_ID_JOYPAD_R2)
      return hold_r2 ? 1 : 0;
   if (id == RETRO_DEVICE_ID_JOYPAD_A)
      return hold_a ? 1 : 0;
   if (id == RETRO_DEVICE_ID_JOYPAD_MASK)
      return (int16_t)((hold_select ? 1 << RETRO_DEVICE_ID_JOYPAD_SELECT : 0)
                       | (hold_r2 ? 1 << RETRO_DEVICE_ID_JOYPAD_R2 : 0)
                       | (hold_a ? 1 << RETRO_DEVICE_ID_JOYPAD_A : 0));
   return 0;
}

static void write_text(const char *path, const char *text)
{
   FILE *f = fopen(path, "w");
   CHECK(f != NULL);
   fputs(text, f);
   fclose(f);
}

static void read_text(const char *path, char *buf, size_t size)
{
   memset(buf, 0, size);
   FILE *f = fopen(path, "r");
   if (!f)
      return;
   size_t n = fread(buf, 1, size - 1, f);
   buf[n] = '\0';
   fclose(f);
}

static const char *query_var(const char *key)
{
   struct retro_variable v = { key, NULL };
   return core_env(RETRO_ENVIRONMENT_GET_VARIABLE, &v) ? v.value : NULL;
}

int main(void)
{
   char dir[] = "/tmp/test_coreoptions_XXXXXX";
   CHECK(mkdtemp(dir) != NULL);

   char opts_path[256], live_opts[256], live_choices[256], cable_path[256];
   char cheats_path[256], disc_path[256], shm_path[256], log_path[256];
   snprintf(opts_path, sizeof(opts_path), "%s/opts.txt", dir);
   snprintf(live_opts, sizeof(live_opts), "%s/live-opts.txt", dir);
   snprintf(live_choices, sizeof(live_choices), "%s/live-choices.txt", dir);
   snprintf(cable_path, sizeof(cable_path), "%s/cable.txt", dir);
   snprintf(cheats_path, sizeof(cheats_path), "%s/cheats.txt", dir);
   snprintf(disc_path, sizeof(disc_path), "%s/disc.txt", dir);
   snprintf(shm_path, sizeof(shm_path), "%s/overlay.shm", dir);
   snprintf(log_path, sizeof(log_path), "%s/core.log", dir);

   /* Prepare shared overlay header using tvoverlay.h; first verify invalid files are rejected. */
   int shm_fd = open(shm_path, O_RDWR | O_CREAT | O_TRUNC, 0600);
   CHECK(shm_fd >= 0);
   setenv("TUBEPLAY_OVERLAY", shm_path, 1);
   open_overlay_header();
   CHECK(overlay_header == NULL); /* Truncated (< OVERLAY_HEADER_BYTES). */

   CHECK(ftruncate(shm_fd, OVERLAY_HEADER_BYTES) == 0);
   struct overlay_header *hdr =
      mmap(NULL, OVERLAY_HEADER_BYTES, PROT_READ | PROT_WRITE, MAP_SHARED, shm_fd, 0);
   CHECK(hdr != MAP_FAILED);
   memset(hdr, 0, OVERLAY_HEADER_BYTES);
   hdr->magic = 0x12345678u;
   open_overlay_header();
   CHECK(overlay_header == NULL); /* Bad magic. */
   hdr->magic = OVERLAY_MAGIC;

   write_text(opts_path,
              "fixed\tx_fixed\tlocked\n"
              "offer\tx_cable\toff\tc\tVideo Filter\tCable blur.\n"
              "value\toff\tOff\n"
              "value\tcomp\tComposite\n"
              "also\tx_side\tfrom_comp\n"
              "offer\tx_region\tauto\tr\tRegion (Relaunch)\tRegion.\n"
              "value\tauto\tAuto\n"
              "value\tntsc\tNTSC\n"
              "offer\tx_pad\t517\td\tController\tPad.\n"
              "value\t1\tStandard\n"
              "value\t517\tDualShock\n"
              "offer\tfbneo-dip-*\t\t\tLives\t\n"
              "malformed_line_without_tabs\n");
   write_text(live_choices, "x_cable\toff\nx_region\tauto\n");

   /* Cheat file with one valid code (5 chars), one at limit (255), and one oversized (300). */
   char long_valid[256], too_long[301], cheats_buf[700];
   memset(long_valid, 'A', 255); long_valid[255] = '\0';
   memset(too_long, 'B', 300); too_long[300] = '\0';
   snprintf(cheats_buf, sizeof(cheats_buf), "12345\n%s\n%s\n", long_valid, too_long);
   write_text(cheats_path, cheats_buf);

   setenv("TUBEPLAY_CORE", "/fake/core.so", 1);
   setenv("TUBEPLAY_CORE_OPTIONS", opts_path, 1);
   setenv("TUBEPLAY_LIVE_OPTIONS", live_opts, 1);
   setenv("TUBEPLAY_LIVE_CHOICES", live_choices, 1);
   setenv("TUBEPLAY_CABLE_FILTER", cable_path, 1);
   setenv("TUBEPLAY_CHEATS", cheats_path, 1);
   setenv("TUBEPLAY_CHEAT_LENGTH", "255", 1);
   setenv("TUBEPLAY_DISC", disc_path, 1);
   setenv("TUBEPLAY_DISC_START", "2", 1);
   setenv("TUBEPLAY_FAST_FORWARD", "4", 1);
   setenv("TUBEPLAY_OVERLAY", shm_path, 1);
   setenv("TUBEPLAY_CORE_LOG", log_path, 1);

   open_core();
   retro_set_environment(fe_env);
   retro_set_video_refresh(fe_video);
   retro_set_audio_sample(fe_sample);
   retro_set_audio_sample_batch(fe_batch);
   retro_set_input_state(fe_input);

   /* Core declares options including a fixed key, cable/restart keys, and a dipswitch family. */
   struct retro_variable vars[] = {
      { "x_fixed", "Fixed; default|locked" },
      { "x_cable", "Cable; off|comp|bad" },
      { "x_side", "Side; normal|from_comp" },
      { "x_region", "Region; auto|ntsc" },
      { "fbneo-dip-lives", "[Dipswitch] Lives; 3|5" },
      { "fbneo-dip-other", "[Dipswitch] Bonus; 10k|20k" },
      { NULL, NULL },
   };
   CHECK(core_env(RETRO_ENVIRONMENT_SET_VARIABLES, vars));
   CHECK(announced_count == 4); /* x_cable, x_region, x_pad, fbneo-dip-lives. */

   /* Controller device option ("d" flag) rewrites JOYPAD to chosen type, leaves NONE alone. */
   retro_set_controller_port_device(0, RETRO_DEVICE_JOYPAD);
   CHECK(last_port_device == 517);
   retro_set_controller_port_device(0, RETRO_DEVICE_NONE);
   CHECK(last_port_device == RETRO_DEVICE_NONE);

   char buf[2048];
   read_text(live_opts, buf, sizeof(buf));
   CHECK(strstr(buf, "option\tx_cable\toff\t0\tVideo Filter\tCable blur.\n"
                     "value\toff\tOff\nvalue\tcomp\tComposite\n") != NULL);
   CHECK(strstr(buf, "option\tx_region\tauto\t1\tRegion (Relaunch)\tRegion.\n") != NULL);
   CHECK(strstr(buf, "option\tx_pad\t517\t0\tController\tPad.\n") != NULL);
   CHECK(strstr(buf, "option\tfbneo-dip-lives\t3\t0\tLives\t\n"
                     "value\t3\t3\nvalue\t5\t5\n") != NULL);
   CHECK(strstr(buf, "bad") == NULL);
   CHECK(strstr(buf, "x_fixed") == NULL);
   CHECK(strstr(buf, "x_side") == NULL);
   CHECK(strstr(buf, "fbneo-dip-other") == NULL);
   CHECK(strstr(buf, "fbneo-dip-*") == NULL);

   /* Register disc drive before load_game so TUBEPLAY_DISC_START=2 takes effect. */
   struct retro_disk_control_callback dc = {
      .set_eject_state = dc_set_eject,
      .get_eject_state = dc_get_eject,
      .get_image_index = dc_get_index,
      .set_image_index = dc_set_index,
      .get_num_images = dc_get_num,
   };
   core_env(RETRO_ENVIRONMENT_SET_DISK_CONTROL_INTERFACE, &dc);
   CHECK(retro_load_game(NULL));
   CHECK(cur_disc == 2 && !tray_open);

   /* Fixed wins, offered starts at live choice, unoffered falls back to core default. */
   CHECK(!strcmp(query_var("x_fixed"), "locked"));
   CHECK(!strcmp(query_var("x_cable"), "off"));
   CHECK(!strcmp(query_var("x_side"), "normal"));
   CHECK(!strcmp(query_var("x_region"), "auto"));
   CHECK(!strcmp(query_var("fbneo-dip-lives"), "3"));
   read_text(cable_path, buf, sizeof(buf));
   CHECK(!strcmp(buf, "off"));

   /* Cheats loaded: 5-char and 255-char codes pass; 300-char code dropped for C core safety. */
   CHECK(cheat_resets == 1 && cheat_count == 2);
   CHECK(!strcmp(cheat_codes[0], "12345"));
   CHECK(strlen(cheat_codes[1]) == 255);

   /* When RetroArch clears cheats, coreoptions pushes tubeplay's active cheats back in. */
   retro_cheat_reset();
   CHECK(cheat_resets == 2 && cheat_count == 2 && !strcmp(cheat_codes[0], "12345"));

   /* Cheat-only reload with a wildcard offer (fbneo-dip-*) must NOT report a spurious
    * GET_VARIABLE_UPDATE == true when no core option changed. Also check that malformed
    * TUBEPLAY_CHEAT_LENGTH falls back to SHORT_CHEAT (255). */
   setenv("TUBEPLAY_CHEAT_LENGTH", "not-a-number", 1);
   char over_by_one[257];
   memset(over_by_one, 'C', 256); over_by_one[256] = '\0';
   snprintf(cheats_buf, sizeof(cheats_buf), "DEAD+BEEF\n%s\n", over_by_one);
   write_text(cheats_path, cheats_buf);
   __atomic_store_n(&hdr->options_gen, 1, __ATOMIC_RELEASE);

   bool updated = true;
   CHECK(core_env(RETRO_ENVIRONMENT_GET_VARIABLE_UPDATE, &updated) && !updated);
   retro_run();
   CHECK(cheat_resets == 3 && cheat_count == 1 && !strcmp(cheat_codes[0], "DEAD+BEEF"));

   /* Live option reload via overlay_header->options_gen: x_cable updates + triggers `also`,
    * x_region (`restart=true`) stays held at "auto", invalid value is rejected. */
   write_text(live_choices, "x_cable\tcomp\nx_region\tntsc\nfbneo-dip-lives\tbogus\n");
   __atomic_store_n(&hdr->options_gen, 2, __ATOMIC_RELEASE);

   updated = false;
   CHECK(core_env(RETRO_ENVIRONMENT_GET_VARIABLE_UPDATE, &updated) && updated);
   CHECK(!strcmp(query_var("x_cable"), "comp"));
   CHECK(!strcmp(query_var("x_side"), "from_comp"));
   CHECK(!strcmp(query_var("x_region"), "auto")); /* Held until Relaunch. */
   CHECK(!strcmp(query_var("fbneo-dip-lives"), "3")); /* Bogus rejected -> default. */
   read_text(cable_path, buf, sizeof(buf));
   CHECK(!strcmp(buf, "comp"));

   /* A second GET_VARIABLE_UPDATE with no new generation reports false. */
   CHECK(core_env(RETRO_ENVIRONMENT_GET_VARIABLE_UPDATE, &updated) && !updated);

   /* Disc swap via overlay_header->disc_wanted: mid-tray change switches disc in the open
    * tray and resets the 60-frame tray close timer. */
   __atomic_store_n(&hdr->disc_wanted, 4, __ATOMIC_RELEASE); /* disc index 3 + 1 */
   retro_run();
   CHECK(tray_open && cur_disc == 3);
   for (int i = 0; i < 10; i++)
   {
      retro_run();
      CHECK(tray_open);
   }
   __atomic_store_n(&hdr->disc_wanted, 2, __ATOMIC_RELEASE); /* switch to disc 1 while open */
   retro_run();
   CHECK(tray_open && cur_disc == 1);
   for (int i = 0; i < TRAY_FRAMES - 1; i++)
   {
      retro_run();
      CHECK(tray_open);
   }
   retro_run();
   CHECK(!tray_open);
   read_text(disc_path, buf, sizeof(buf));
   CHECK(!strcmp(buf, "1 4\n"));
   CHECK(__atomic_load_n(&hdr->core_frames, __ATOMIC_RELAXED) == (uint32_t)(13 + TRAY_FRAMES));

   /* Out-of-range disc_wanted is ignored cleanly. */
   int ejects_before = eject_calls;
   __atomic_store_n(&hdr->disc_wanted, 99, __ATOMIC_RELEASE);
   retro_run();
   CHECK(!tray_open && cur_disc == 1 && eject_calls == ejects_before);

   /* Vsync and audio waits inside RetroArch (14 ms + 2 ms) must be subtracted from run_ns so
    * fast-forward still runs 4 core frames for a 1 ms core. */
   fe_video_wait_ns = 14000000ll;
   fe_audio_wait_ns = 2000000ll;
   core_run_cost_ns = 1000000ll;
   retro_run(); /* Measure run_ns with 14 ms video + 2 ms audio wait. */
   CHECK(run_ns == core_run_cost_ns);

   /* Fast-forward: Select+R2 runs 4 core frames, masks Select & R2 (keeping A), drops audio
    * and unseen video frames. */
   core_runs = fe_videos = fe_samples = 0;
   fe_batch_frames = 0;
   fe_video_wait_ns = fe_audio_wait_ns = 0;
   hold_select = hold_r2 = hold_a = true;
   retro_run();
   CHECK(core_runs == 4);
   CHECK(fe_videos == 1);
   CHECK(fe_samples == 0 && fe_batch_frames == 0);
   CHECK(seen_select == 0 && seen_r2 == 0 && seen_a == 1);
   CHECK(seen_mask == (1 << RETRO_DEVICE_ID_JOYPAD_A));

   /* Slow core (5 ms/frame): time budget caps fast-forward below 4 frames so TV never misses. */
   core_runs = fe_videos = 0;
   core_run_cost_ns = 5000000ll;
   retro_run();
   CHECK(core_runs < 4 && core_runs >= 1);
   CHECK(fe_videos == 1);

   /* Releasing fast-forward restores Select, audio, and 1:1 frame execution. */
   core_runs = fe_videos = fe_samples = 0;
   fe_batch_frames = 0;
   hold_r2 = false;
   retro_run();
   CHECK(core_runs == 1 && fe_videos == 1 && fe_samples == 1 && fe_batch_frames == 2);
   CHECK(seen_select == 1 && seen_a == 1);

   /* Core log recorded av_info, geometry updates, away-time frame row, and only visible frames. */
   struct retro_game_geometry geom = { 320, 240, 640, 480, 4.0f / 3.0f };
   core_env(RETRO_ENVIRONMENT_SET_GEOMETRY, &geom);
   close_core();
   char log_buf[16384];
   read_text(log_path, log_buf, sizeof(log_buf));
   CHECK(strstr(log_buf, "# columns: seq began_ns core_ns away_video_ns away_audio_ns "
                         "video_kind width height audio_frames\n") != NULL);
   CHECK(strstr(log_buf, "# av_info 256x224") != NULL);
   CHECK(strstr(log_buf, " 1000000 14000000 2000000 3 256 224 3\n") != NULL);
   CHECK(strstr(log_buf, "# set_geometry 320x240") != NULL);
   /* Every retro_run() logs exactly one visible row (unseen fast-forward frames are omitted). */
   uint32_t visible_rows = 0;
   for (char *p = log_buf; *p; )
   {
      if (*p != '#')
         visible_rows++;
      char *nl = strchr(p, '\n');
      p = nl ? nl + 1 : p + strlen(p);
   }
   CHECK(visible_rows == __atomic_load_n(&hdr->core_frames, __ATOMIC_RELAXED));

   munmap(hdr, OVERLAY_HEADER_BYTES);
   close(shm_fd);
   unlink(opts_path); unlink(live_opts); unlink(live_choices); unlink(cable_path);
   unlink(cheats_path); unlink(disc_path); unlink(shm_path); unlink(log_path);
   rmdir(dir);
   return 0;
}
