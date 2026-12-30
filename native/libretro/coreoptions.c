/* Stands between RetroArch and a core, and offers only a few of its options.
 *
 * A core has dozens of options, and RetroArch shows them all. RetroArch loads
 * this library as if it were the core. It passes every call on to the real
 * core, except those about options: RetroArch hears only of the options that
 * tubeplay offers, and answers for them. For any other option the core gets
 * tubeplay's fixed value, or its own default.
 *
 *   TUBEPLAY_CORE          the real core
 *   TUBEPLAY_CORE_OPTIONS  a file with one entry per line, its parts separated
 *                          by tabs (see tubeplay/games/core_options.py):
 *                             fixed  KEY  VALUE
 *                             offer  KEY  DEFAULT  FLAGS  LABEL  EXPLANATION
 *                             value  VALUE  LABEL
 *                             also   KEY  VALUE
 *                          "value" lines belong to the "offer" before them.
 *                          Without any, all of the core's values are offered.
 *                          A KEY that ends in * stands for every option of the
 *                          core whose key starts like it and whose name starts
 *                          with LABEL. EXPLANATION is then added to that name.
 *                          "also" sets another option while the "value" before
 *                          it is chosen. The flags are letters:
 *                             r  the core gets a new choice only at the next
 *                                start, never during a game
 *                             d  not an option of the core, but the libretro
 *                                number of the controller type for every player
 *                             c  imitates a video cable
 *   TUBEPLAY_CABLE_FILTER  a file that receives the value of the option with "c",
 *                          each time the core gets a new one
 *
 * It also changes discs. The core's own functions for its drive pass through
 * here, so this library calls them: tubeplay names a disc in the shared memory
 * of the in-game menu, and the tray opens, takes that disc, and closes a second
 * later, as it would for a player. RetroArch does not hear of it, and its own
 * record of the disc for the next time would be wrong. So tubeplay keeps that
 * record.
 *
 *   TUBEPLAY_DISC          a file that receives the number of the disc in the
 *                          drive, from 0, and how many discs the game has
 *   TUBEPLAY_DISC_START    the disc to start the game with, from 0
 *
 * And it runs the game faster while Select and R2 are held on one controller:
 * the core then runs several frames for each one that is shown. RetroArch's own
 * fast-forward asks the graphics driver for pictures without waiting for the
 * screen, which the borrowed TV does not offer (see tvlease.c). Here RetroArch
 * shows one picture per frame of the TV, as always, and the signal stays as it
 * is. The game is silent meanwhile, and does not see the two buttons.
 *
 *   TUBEPLAY_FAST_FORWARD  how many frames the core runs for one that is
 *                          shown. Fewer when the PC is too slow for that.
 *
 * And it gives the core the cheats that the player switched on in tubeplay's menu.
 *
 *   TUBEPLAY_CHEATS        a file with one cheat code per line: those that are
 *                          on. tubeplay writes it again when the player
 *                          changes one, and counts up the number that also
 *                          announces new core options.
 *   TUBEPLAY_CHEAT_LENGTH  the length of the longest code that the core's own
 *                          parser takes. Longer ones do not reach the core.
 *   TUBEPLAY_CORE_LOG      optional file for per-frame core timing and exact
 *                          av_info refresh rates
 */

#define _GNU_SOURCE
#include <dlfcn.h>
#include <fcntl.h>
#include <stdarg.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/mman.h>
#include <sys/stat.h>
#include <time.h>
#include <unistd.h>

#include "libretro.h"

#define OVERLAY_MAGIC 0x54504F56u
#define CORE_FRAMES_OFFSET 13 /* uint32_t index in struct overlay_shm. */
#define OPTIONS_GEN_OFFSET 14 /* Bumped by tubeplay when live choices change. */
#define DISC_WANTED_OFFSET 15 /* The disc to put in, plus one. tubeplay sets it. */
#define TRAY_FRAMES 60 /* A game may only notice a tray that stays open a while. */
#define FAST_PORTS 8 /* Controllers that can hold the buttons for fast-forward. */
#define OVERLAY_HEADER_BYTES 64

static uint32_t *overlay_header;
static uint32_t seen_options_gen;

static void open_overlay_header(void)
{
   const char *path = getenv("TUBEPLAY_OVERLAY");
   if (!path || !*path)
      return;
   int fd = open(path, O_RDWR | O_CLOEXEC);
   if (fd < 0)
      return;
   struct stat st;
   if (fstat(fd, &st) == 0 && st.st_size >= OVERLAY_HEADER_BYTES)
   {
      void *mapped = mmap(NULL, OVERLAY_HEADER_BYTES, PROT_READ | PROT_WRITE, MAP_SHARED, fd, 0);
      if (mapped != MAP_FAILED)
      {
         uint32_t *hdr = mapped;
         if (hdr[0] == OVERLAY_MAGIC)
            overlay_header = hdr;
         else
            munmap(mapped, OVERLAY_HEADER_BYTES);
      }
   }
   close(fd);
}

#define MAX_VALUES (RETRO_NUM_CORE_OPTION_VALUES_MAX - 1)
#define PARTS 6

/* --- The real core ---------------------------------------------------------- */

#define CORE_FUNCTIONS(X) \
   X(init) X(deinit) X(api_version) X(get_system_info) X(get_system_av_info) \
   X(set_environment) X(set_video_refresh) X(set_audio_sample) X(set_audio_sample_batch) \
   X(set_input_poll) X(set_input_state) X(set_controller_port_device) X(reset) X(run) \
   X(serialize_size) X(serialize) X(unserialize) X(cheat_reset) X(cheat_set) X(load_game) \
   X(load_game_special) X(unload_game) X(get_region) X(get_memory_data) X(get_memory_size)

static struct
{
   void *library;
#define FIELD(name) __typeof__(retro_##name) *name;
   CORE_FUNCTIONS(FIELD)
} core;

static void *find(const char *name)
{
   void *found = dlsym(core.library, name);
   if (!found)
   {
      fprintf(stderr, "tubeplay: the core has no %s\n", name);
      _exit(1);
   }
   return found;
}

/* --- What tubeplay offers and fixes ------------------------------------------ */

struct fixed { char *key, *value; };
struct offer
{
   char *key, *standard, *label, *info;
   bool restart, device, cable;
   char *held; /* The value this game started with, for an option with "r". */
   char *told; /* The value the core was last told about, for the others. */
   struct retro_core_option_value values[MAX_VALUES];
   int count;
};
/* While an offered option has one value, another option has this one. */
struct implied { int offer; const char *when; char *key, *value; };
/* An option as the core announced it. The first value is its default. */
struct option { char *key, *name, *values[MAX_VALUES]; int count; };

static struct fixed *fixed;
static struct fixed *live_choices;
static struct offer *offers;
static struct implied *implied;
static struct option *options;
static int fixed_count, live_choice_count, offer_count, implied_count, option_count;
static retro_environment_t frontend;

/* Texts are kept until the program ends: options and values point into them. */
#pragma GCC diagnostic ignored "-Wanalyzer-malloc-leak"
static char *keep(const char *text)
{
   char *copy = strdup(text);
   if (!copy)
      abort();
   return copy;
}

static void *grow(void *list, int count, size_t size)
{
   char *more = realloc(list, (count + 1) * size);
   if (!more)
      abort();
   memset(more + count * size, 0, size);
   return more;
}

static void read_entries(const char *path)
{
   FILE *file = path ? fopen(path, "r") : NULL;
   char line[1024];
   while (file && fgets(line, sizeof(line), file))
   {
      char *part[PARTS] = { 0 }, *rest = keep(line); /* Kept: the entries point into it. */
      rest[strcspn(rest, "\n")] = '\0';
      for (int i = 0; i < PARTS; i++)
         part[i] = rest ? strsep(&rest, "\t") : "";
      if (!strcmp(part[0], "fixed"))
      {
         fixed = grow(fixed, fixed_count, sizeof(*fixed));
         fixed[fixed_count++] = (struct fixed){ part[1], part[2] };
      }
      else if (!strcmp(part[0], "offer"))
      {
         offers = grow(offers, offer_count, sizeof(*offers));
         struct offer *offer = &offers[offer_count++];
         offer->key = part[1], offer->standard = part[2];
         offer->restart = strchr(part[3], 'r') != NULL;
         offer->device = strchr(part[3], 'd') != NULL;
         offer->cable = strchr(part[3], 'c') != NULL;
         offer->label = part[4], offer->info = part[5];
      }
      else if (!strcmp(part[0], "value") && offer_count)
      {
         struct offer *offer = &offers[offer_count - 1];
         if (offer->count < MAX_VALUES)
            offer->values[offer->count++] = (struct retro_core_option_value){ part[1], part[2] };
      }
      else if (!strcmp(part[0], "also") && offer_count && offers[offer_count - 1].count)
      {
         const struct offer *offer = &offers[offer_count - 1];
         implied = grow(implied, implied_count, sizeof(*implied));
         implied[implied_count++] = (struct implied){
            offer_count - 1, offer->values[offer->count - 1].value, part[1], part[2] };
      }
   }
   if (file)
      fclose(file);
}

static struct option *option_named(const char *key)
{
   for (int i = 0; i < option_count; i++)
      if (!strcmp(options[i].key, key))
         return &options[i];
   return NULL;
}

static struct offer *offer_named(const char *key)
{
   for (int i = 0; i < offer_count; i++)
      if (!strcmp(offers[i].key, key))
         return &offers[i];
   return NULL;
}

static bool has_value(const struct option *option, const char *value)
{
   for (int i = 0; i < option->count; i++)
      if (!strcmp(option->values[i], value))
         return true;
   return false;
}

static bool offer_allows(const struct offer *offer, const struct option *option, const char *value)
{
   if (offer->count)
   {
      for (int i = 0; i < offer->count; i++)
         if (!strcmp(offer->values[i].value, value))
            return offer->device || (option && has_value(option, value));
      return false;
   }
   return option && has_value(option, value);
}

static void read_live_choices(void)
{
   const char *path = getenv("TUBEPLAY_LIVE_CHOICES");
   FILE *file = path ? fopen(path, "r") : NULL;
   if (!file)
      return;
   live_choice_count = 0;
   char line[1024];
   while (fgets(line, sizeof(line), file))
   {
      line[strcspn(line, "\n")] = '\0';
      char *tab = strchr(line, '\t');
      if (!tab)
         continue;
      *tab = '\0';
      live_choices = grow(live_choices, live_choice_count, sizeof(*live_choices));
      live_choices[live_choice_count++] = (struct fixed){ keep(line), keep(tab + 1) };
   }
   fclose(file);
}

static const char *live_value(const struct offer *offer)
{
   const struct option *option = option_named(offer->key);
   for (int i = 0; i < live_choice_count; i++)
      if (!strcmp(live_choices[i].key, offer->key)
          && offer_allows(offer, option, live_choices[i].value))
         return live_choices[i].value;
   if (offer->device || (option && has_value(option, offer->standard)))
      return offer->standard;
   return option && option->count ? option->values[0] : offer->standard;
}

static void write_live_options(const struct retro_core_option_v2_definition *list, int count)
{
   const char *path = getenv("TUBEPLAY_LIVE_OPTIONS");
   if (!path || !*path)
      return;
   char *tmp = NULL;
   if (asprintf(&tmp, "%s.new", path) < 0)
      return;
   FILE *file = fopen(tmp, "w");
   if (!file)
   {
      free(tmp);
      return;
   }
   for (int i = 0; i < count; i++)
   {
      const struct retro_core_option_v2_definition *entry = &list[i];
      const struct offer *offer = offer_named(entry->key);
      int restart = offer && offer->restart ? 1 : 0;
      fprintf(file, "option\t%s\t%s\t%d\t%s\t%s\n", entry->key,
              entry->default_value ? entry->default_value : "", restart,
              entry->desc ? entry->desc : entry->key, entry->info ? entry->info : "");
      for (int v = 0; v < MAX_VALUES && entry->values[v].value; v++)
      {
         const char *val = entry->values[v].value;
         const char *lbl = entry->values[v].label ? entry->values[v].label : val;
         fprintf(file, "value\t%s\t%s\n", val, lbl);
      }
   }
   fclose(file);
   rename(tmp, path);
   free(tmp);
}

/* --- Between RetroArch and the core -------------------------------------------- */

/* Read "Label; default|second|third" for each option. Older text is never
 * freed, because the core may still hold a value from it. */
static void learn(const struct retro_variable *list)
{
   option_count = 0;
   for (; list->key; list++)
   {
      const char *start = list->value ? strstr(list->value, "; ") : NULL;
      if (!start)
         continue;
      options = grow(options, option_count, sizeof(*options));
      struct option *option = &options[option_count++];
      char *rest = keep(start + 2);
      option->key = keep(list->key);
      option->name = strndup(list->value, start - list->value);
      while (rest && option->count < MAX_VALUES)
         option->values[option->count++] = strsep(&rest, "|");
   }
}

/* Offer the options that a KEY with a * stands for, now that the core has named them. */
static void find_families(void)
{
   for (int i = 0, known = offer_count; i < known; i++)
      for (int o = 0; o < option_count; o++)
      {
         const struct option *option = &options[o];
         const char *mark = strchr(offers[i].key, '*'), *tag = strstr(option->name, "] ");
         const char *name = tag ? tag + 2 : option->name; /* FBNeo writes "[Dipswitch] Lives". */
         struct offer found = { .key = option->key, .standard = option->values[0], .info = "" };
         if (!mark || strncmp(option->key, offers[i].key, mark - offers[i].key)
             || strncasecmp(name, offers[i].label, strlen(offers[i].label))
             || offer_named(option->key)
             || asprintf(&found.label, "%s%s", name, offers[i].info) < 0)
            continue;
         found.restart = offers[i].restart;
         offers = grow(offers, offer_count, sizeof(*offers));
         offers[offer_count++] = found;
      }
}

/* Tell RetroArch about the offered options that this core really has. */
static void announce(void)
{
   find_families();
   struct retro_core_option_v2_definition *list = calloc(offer_count + 1, sizeof(*list));
   struct retro_core_options_v2 all = { NULL, list };
   struct retro_log_callback log = { NULL };
   int count = 0;
   if (!list)
      abort();
   if (!frontend(RETRO_ENVIRONMENT_GET_LOG_INTERFACE, &log))
      log.log = NULL;
   for (int i = 0; i < offer_count; i++)
   {
      const struct offer *offer = &offers[i];
      const struct option *option = option_named(offer->key);
      struct retro_core_option_v2_definition *entry = &list[count];
      int values = 0;
      if (!option && !offer->device)
      {
         if (log.log && !strchr(offer->key, '*'))
            log.log(RETRO_LOG_WARN, "tubeplay: the core has no option %s\n", offer->key);
         continue;
      }
      for (int v = 0; v < offer->count; v++)
         if (offer->device || has_value(option, offer->values[v].value))
            entry->values[values++] = offer->values[v];
         else if (log.log)
            log.log(RETRO_LOG_WARN, "tubeplay: %s cannot be %s\n", offer->key,
                    offer->values[v].value);
      for (int v = 0; option && !offer->count && v < option->count; v++)
         entry->values[values++].value = option->values[v];
      entry->key = offer->key;
      entry->desc = offer->label;
      entry->info = offer->info;
      entry->default_value = offer->device || has_value(option, offer->standard)
                                ? offer->standard : option->values[0];
      count++;
   }
   frontend(RETRO_ENVIRONMENT_SET_CORE_OPTIONS_V2, &all);
   write_live_options(list, count);
   free(list);
}

static bool is_new(const struct offer *offer, const char *value)
{
   return !offer->told || strcmp(offer->told, value);
}

/* Keep a value that the core gets now, and tell tubeplay about a cable filter. */
static char *given(const struct offer *offer, const char *value)
{
   const char *path = offer->cable ? getenv("TUBEPLAY_CABLE_FILTER") : NULL;
   FILE *file = path ? fopen(path, "w") : NULL;
   if (file)
   {
      fputs(value, file);
      fclose(file);
   }
   return keep(value);
}

/* The player's choice, or NULL. RetroArch has replaced one that is not offered. */
static const char *chosen(struct offer *offer)
{
   if (offer->held)
      return offer->held;
   const char *value = NULL;
   if (getenv("TUBEPLAY_LIVE_CHOICES"))
      value = live_value(offer);
   else
   {
      struct retro_variable asked = { offer->key, NULL };
      frontend(RETRO_ENVIRONMENT_GET_VARIABLE, &asked);
      value = asked.value;
   }
   if (offer->restart && value)
      offer->held = given(offer, value);
   else if (value && is_new(offer, value))
      offer->told = given(offer, value);
   return value;
}

/* A fixed value comes first, so that no choice can ever replace it. */
static bool answer(struct retro_variable *asked)
{
   const struct option *option = option_named(asked->key);
   struct offer *offer = offer_named(asked->key);
   asked->value = NULL;
   for (int i = 0; i < fixed_count; i++)
      if (!strcmp(fixed[i].key, asked->key))
         asked->value = fixed[i].value;
   for (int i = 0; !asked->value && i < implied_count; i++)
      if (!strcmp(implied[i].key, asked->key))
      {
         const char *value = chosen(&offers[implied[i].offer]);
         if (value && !strcmp(value, implied[i].when))
            asked->value = implied[i].value;
      }
   if (!asked->value && offer)
      asked->value = chosen(offer);
   if (!asked->value && option)
      asked->value = option->values[0];
   return asked->value != NULL;
}

/* Whether an option that works at once has a new value. For the others the core
 * hears nothing, because reading its options again can disturb a game. Asking for
 * the values also tells RetroArch that the change was seen. */
static bool news(void)
{
   bool found = false;
   bool live = getenv("TUBEPLAY_LIVE_CHOICES") != NULL;
   for (int i = 0; i < offer_count; i++)
   {
      const char *value = NULL;
      if (live)
         value = live_value(&offers[i]);
      else
      {
         struct retro_variable asked = { offers[i].key, NULL };
         frontend(RETRO_ENVIRONMENT_GET_VARIABLE, &asked);
         value = asked.value;
      }
      if (!offers[i].restart && !offers[i].device && value && is_new(&offers[i], value))
      {
         offers[i].told = given(&offers[i], value);
         found = true;
      }
   }
   return found;
}

/* --- Fast-forward ------------------------------------------------------------ */

static retro_video_refresh_t frontend_video;
static retro_audio_sample_t frontend_sample;
static retro_audio_sample_batch_t frontend_batch;
static retro_input_state_t frontend_input;
static int fast_runs;   /* Frames of the core for one that is shown. Below 2: never. */
static bool fast;       /* The core runs several frames now. Its sound is dropped. */
static bool unseen;     /* The picture of the frame that runs now is dropped too. */
static int64_t frame_ns = 1000000000 / 60;
/* What the core's last frame took, and how much of the frame that runs now went
 * to RetroArch. It waits there: for the TV's next frame when it takes a picture,
 * and for room when it takes sound. That is no work of the core. */
static int64_t run_ns, away_ns, away_video_ns, away_audio_ns;
static int video_kind; /* 0: none, 1: dupe (NULL), 2: HW buffer, 3: pixel buffer. */
static unsigned video_w, video_h;
static size_t audio_count;
static FILE *core_log;
static uint64_t core_seq;

static void open_core_log(void)
{
   if (core_log)
      return;
   const char *path = getenv("TUBEPLAY_CORE_LOG");
   if (!path || !*path)
      return;
   core_log = fopen(path, "w");
   if (core_log)
   {
      fprintf(core_log,
              "# columns: seq began_ns core_ns away_video_ns away_audio_ns "
              "video_kind width height audio_frames\n");
      fflush(core_log);
   }
}

static void log_av_info(const char *tag, const struct retro_system_av_info *av)
{
   if (!core_log || !av)
      return;
   fprintf(core_log, "# %s %ux%u max %ux%u fps %.9f sample_rate %.3f\n", tag,
           av->geometry.base_width, av->geometry.base_height, av->geometry.max_width,
           av->geometry.max_height, av->timing.fps, av->timing.sample_rate);
   fflush(core_log);
}

static int64_t now_ns(void)
{
   struct timespec at;
   clock_gettime(CLOCK_MONOTONIC, &at);
   return (int64_t)at.tv_sec * 1000000000 + at.tv_nsec;
}

/* This holds for a core that draws with the graphics card as well, and hands over
 * its picture on another way than the call that is dropped here. The one in use,
 * mupen64plus_next, then replaces the picture before RetroArch has taken it. */
static bool can_run_fast(void) { return fast_runs > 1 && frontend_input; }

static bool holds_fast(unsigned port)
{
   return frontend_input(port, RETRO_DEVICE_JOYPAD, 0, RETRO_DEVICE_ID_JOYPAD_SELECT)
          && frontend_input(port, RETRO_DEVICE_JOYPAD, 0, RETRO_DEVICE_ID_JOYPAD_R2);
}

static void on_video(const void *data, unsigned width, unsigned height, size_t pitch)
{
   int64_t began = now_ns();
   if (unseen)
      return;
   video_kind = !data ? 1 : data == RETRO_HW_FRAME_BUFFER_VALID ? 2 : 3;
   video_w = width;
   video_h = height;
   frontend_video(data, width, height, pitch);
   int64_t spent = now_ns() - began;
   away_ns += spent;
   away_video_ns += spent;
}

static void on_sample(int16_t left, int16_t right)
{
   int64_t began = now_ns();
   if (fast)
      return;
   audio_count++;
   frontend_sample(left, right);
   int64_t spent = now_ns() - began;
   away_ns += spent;
   away_audio_ns += spent;
}

static size_t on_batch(const int16_t *data, size_t frames)
{
   int64_t began = now_ns();
   if (fast)
      return frames;
   audio_count += frames;
   frames = frontend_batch(data, frames);
   int64_t spent = now_ns() - began;
   away_ns += spent;
   away_audio_ns += spent;
   return frames;
}

/* The two buttons mean fast-forward, so the game sees neither while both are held. */
static int16_t on_input(unsigned port, unsigned device, unsigned index, unsigned id)
{
   int16_t value = frontend_input(port, device, index, id);
   bool ours = id == RETRO_DEVICE_ID_JOYPAD_SELECT || id == RETRO_DEVICE_ID_JOYPAD_R2
               || id == RETRO_DEVICE_ID_JOYPAD_MASK;
   if (!value || !ours || (device & RETRO_DEVICE_MASK) != RETRO_DEVICE_JOYPAD)
      return value;
   if (!can_run_fast() || !holds_fast(port))
      return value;
   if (id != RETRO_DEVICE_ID_JOYPAD_MASK)
      return 0;
   return (int16_t)(value & ~(1 << RETRO_DEVICE_ID_JOYPAD_SELECT | 1 << RETRO_DEVICE_ID_JOYPAD_R2));
}

static void run_once(void)
{
   int64_t began = now_ns();
   away_ns = away_video_ns = away_audio_ns = 0;
   video_kind = 0;
   video_w = video_h = 0;
   audio_count = 0;
   core.run();
   run_ns = now_ns() - began - away_ns;
   if (core_log && !unseen)
   {
      fprintf(core_log, "%llu %lld %lld %lld %lld %d %u %u %zu\n",
              (unsigned long long)core_seq++, (long long)began, (long long)run_ns,
              (long long)away_video_ns, (long long)away_audio_ns, video_kind, video_w, video_h,
              audio_count);
      if (core_seq % 60 == 0)
         fflush(core_log);
   }
}

/* RetroArch's log, and what happened while the buttons were held: the pictures
 * that were shown and the frames of the core that ran for them. */
static retro_log_printf_t say;
static long held_pictures, held_frames;

static void tell(const char *format, ...)
{
   char line[160];
   va_list values;
   va_start(values, format);
   vsnprintf(line, sizeof(line), format, values);
   va_end(values);
   if (say)
      say(RETRO_LOG_INFO, "%s", line);
}

/* One line in the log when the buttons are let go. A TV shows only that a game
 * did not run faster. The log then says whether the core saw the buttons at
 * all, and how many frames fitted. */
static void count_speed(bool held, int runs)
{
   if (held)
   {
      held_pictures++;
      held_frames += runs;
   }
   else if (held_pictures)
   {
      tell("tubeplay: fast-forward: %ld frames for %ld pictures, a frame takes %.2f ms\n",
           held_frames, held_pictures, (double)run_ns / 1e6);
      held_pictures = held_frames = 0;
   }
}

static void run_core(void)
{
   int64_t began = now_ns();
   bool held = false;
   int runs = 1;
   if (can_run_fast())
      for (unsigned port = 0; port < FAST_PORTS && !held; port++)
         held = holds_fast(port);
   /* Another frame only if it fits into half the time of one: the rest belongs
    * to RetroArch, which must not miss the TV's next frame. */
   for (; held && runs < fast_runs; runs++)
   {
      if (now_ns() - began + 2 * run_ns > frame_ns / 2)
         break;
      fast = unseen = true;
      run_once();
      unseen = false;
   }
   run_once();
   fast = false;
   count_speed(held, runs);
}

static void learn_speed(void)
{
   const char *text = getenv("TUBEPLAY_FAST_FORWARD");
   struct retro_system_av_info info;
   fast_runs = text ? atoi(text) : 0;
   memset(&info, 0, sizeof(info));
   core.get_system_av_info(&info);
   open_core_log();
   log_av_info("av_info", &info);
   if (info.timing.fps >= 1)
      frame_ns = (int64_t)(1e9 / info.timing.fps);
   struct retro_log_callback log = { NULL };
   if (frontend(RETRO_ENVIRONMENT_GET_LOG_INTERFACE, &log))
      say = log.log;
   /* Also tells which build of this library the game runs with. */
   if (fast_runs > 1)
      tell("tubeplay: fast-forward: Select and R2, up to %d frames for a picture\n", fast_runs);
}

/* --- Cheats ------------------------------------------------------------------ */

/* More than tubeplay ever writes: see MAX_ON in tubeplay/games/cheats.py. */
#define MAX_CHEATS_BYTES 262144

/* Some cores copy a code into a buffer of 256 bytes on their stack without
 * looking at its length. tubeplay/games/cheats.py leaves out what a core does not
 * take, and this is the second lock: without a word from tubeplay, short
 * codes only. */
#define SHORT_CHEAT 255

static char *cheats_given; /* The file as the core last got it. */
static uint32_t seen_cheats_gen;

/* Give the core the cheats in the file, if they differ from those it has. With
 * `anyway`, also when they are the same: the core has just forgotten them. */
static void give_cheats(bool anyway)
{
   const char *path = getenv("TUBEPLAY_CHEATS");
   FILE *file = path ? fopen(path, "r") : NULL;
   char *text = calloc(1, MAX_CHEATS_BYTES);
   if (!text)
      abort();
   if (file)
   {
      size_t got = fread(text, 1, MAX_CHEATS_BYTES - 1, file);
      text[got] = '\0';
      fclose(file);
   }
   bool same = !strcmp(text, cheats_given ? cheats_given : "");
   if (same && (!anyway || !*text))
   {
      free(text);
      return;
   }
   if (!same)
      core.cheat_reset();
   free(cheats_given);
   cheats_given = keep(text);
   const char *told = getenv("TUBEPLAY_CHEAT_LENGTH");
   size_t longest = SHORT_CHEAT;
   if (told && *told)
   {
      char *end = NULL;
      long parsed = strtol(told, &end, 10);
      if (end != told && *end == '\0' && parsed >= 0)
         longest = (size_t)parsed;
   }
   unsigned index = 0;
   char *rest = text;
   for (char *line; (line = strsep(&rest, "\n")); )
      if (*line && strlen(line) <= longest)
         core.cheat_set(index++, true, line);
   free(text);
}

static void follow_cheats(void)
{
   if (!overlay_header)
      return;
   uint32_t gen = __atomic_load_n(&overlay_header[OPTIONS_GEN_OFFSET], __ATOMIC_ACQUIRE);
   if (gen == seen_cheats_gen)
      return;
   seen_cheats_gen = gen;
   give_cheats(false);
}

/* --- The disc drive ---------------------------------------------------------- */

static struct retro_disk_control_callback drive;
static int tray_frames;
static long told_disc = -1, told_discs = -1;

/* Tell tubeplay which disc is in, when that changed. The core is asked, whoever
 * changed the disc. */
static void tell_disc(void)
{
   const char *path = getenv("TUBEPLAY_DISC");
   char partial[4096];
   if (!path || !drive.get_image_index || !drive.get_num_images)
      return;
   long disc = drive.get_image_index(), discs = drive.get_num_images();
   if (disc == told_disc && discs == told_discs)
      return;
   if (snprintf(partial, sizeof(partial), "%s.part", path) >= (int)sizeof(partial))
      return;
   FILE *file = fopen(partial, "w");
   if (!file)
      return;
   bool written = fprintf(file, "%ld %ld\n", disc, discs) > 0;
   /* All of it or nothing: tubeplay may read at any moment. */
   if (fclose(file) == 0 && written && rename(partial, path) == 0)
      told_disc = disc, told_discs = discs;
}

/* Put the disc of the last time in, before the game runs its first frame. */
static void start_disc(void)
{
   const char *text = getenv("TUBEPLAY_DISC_START");
   long wanted = text ? strtol(text, NULL, 10) : 0;
   if (wanted < 1 || !drive.set_eject_state || !drive.set_image_index ||
       !drive.get_num_images || !drive.get_image_index)
      return;
   if (wanted >= (long)drive.get_num_images() || wanted == (long)drive.get_image_index())
      return;
   drive.set_eject_state(true);
   drive.set_image_index((unsigned)wanted);
   drive.set_eject_state(false);
}

static void follow_drive(void)
{
   uint32_t wanted = 0;
   if (overlay_header)
      wanted = __atomic_exchange_n(&overlay_header[DISC_WANTED_OFFSET], 0, __ATOMIC_ACQ_REL);
   if (!drive.set_eject_state || !drive.set_image_index || !drive.get_num_images)
      return;
   if (wanted && wanted - 1 < drive.get_num_images())
   {
      drive.set_eject_state(true);
      drive.set_image_index(wanted - 1);
      tray_frames = TRAY_FRAMES;
   }
   else if (tray_frames && !--tray_frames)
      drive.set_eject_state(false);
   if (!tray_frames)
      tell_disc();
}

static bool on_environment(unsigned command, void *data)
{
   switch (command)
   {
      case RETRO_ENVIRONMENT_GET_CORE_OPTIONS_VERSION:
         /* Every core can also announce its options in the oldest and simplest form. */
         *(unsigned *)data = 0;
         return true;
      case RETRO_ENVIRONMENT_SET_VARIABLES:
         if (data)
         {
            learn(data);
            announce();
         }
         return true;
      case RETRO_ENVIRONMENT_GET_VARIABLE:
         return data && answer(data);
      case RETRO_ENVIRONMENT_GET_VARIABLE_UPDATE:
      {
         bool *changed = data;
         if (overlay_header && getenv("TUBEPLAY_LIVE_CHOICES"))
         {
            uint32_t gen = __atomic_load_n(&overlay_header[OPTIONS_GEN_OFFSET], __ATOMIC_ACQUIRE);
            if (gen != seen_options_gen)
            {
               seen_options_gen = gen;
               read_live_choices();
               *changed = news();
            }
            else
               *changed = false;
            return true;
         }
         if (frontend(command, data) && *changed)
            *changed = news();
         return true;
      }
      case RETRO_ENVIRONMENT_SET_VARIABLE:
         if (data && offer_named(((struct retro_variable *)data)->key))
            return frontend(command, data);
         return !data;
      case RETRO_ENVIRONMENT_SET_CORE_OPTIONS_DISPLAY:
         /* Cores hide options until another one, unknown here, shows them. */
         return true;
      case RETRO_ENVIRONMENT_SET_CORE_OPTIONS:
      case RETRO_ENVIRONMENT_SET_CORE_OPTIONS_INTL:
      case RETRO_ENVIRONMENT_SET_CORE_OPTIONS_V2:
      case RETRO_ENVIRONMENT_SET_CORE_OPTIONS_V2_INTL:
      case RETRO_ENVIRONMENT_SET_CORE_OPTIONS_UPDATE_DISPLAY_CALLBACK:
         return false;
      case RETRO_ENVIRONMENT_SET_DISK_CONTROL_INTERFACE:
      case RETRO_ENVIRONMENT_SET_DISK_CONTROL_EXT_INTERFACE:
         /* The newer form begins with the functions of the older one. */
         if (data)
            memcpy(&drive, data, sizeof(drive));
         else
            memset(&drive, 0, sizeof(drive));
         return frontend(command, data);
      case RETRO_ENVIRONMENT_GET_LIBRETRO_PATH:
         *(const char **)data = getenv("TUBEPLAY_CORE");
         return true;
      case RETRO_ENVIRONMENT_SET_SYSTEM_AV_INFO:
         if (data)
         {
            open_core_log();
            log_av_info("set_av_info", (const struct retro_system_av_info *)data);
         }
         return frontend(command, data);
      case RETRO_ENVIRONMENT_SET_GEOMETRY:
         if (data && core_log)
         {
            const struct retro_game_geometry *geom = data;
            fprintf(core_log, "# set_geometry %ux%u max %ux%u\n", geom->base_width,
                    geom->base_height, geom->max_width, geom->max_height);
            fflush(core_log);
         }
         return frontend(command, data);
      default:
         return frontend(command, data);
   }
}

__attribute__((constructor)) static void open_core(void)
{
   const char *path = getenv("TUBEPLAY_CORE");
   core.library = path ? dlopen(path, RTLD_LAZY | RTLD_LOCAL) : NULL;
   if (!core.library)
   {
      fprintf(stderr, "tubeplay: the core does not load: %s\n", path ? dlerror() : "no path");
      _exit(1);
   }
#define FIND(name) core.name = (__typeof__(core.name))find("retro_" #name);
   CORE_FUNCTIONS(FIND)
   read_entries(getenv("TUBEPLAY_CORE_OPTIONS"));
   open_overlay_header();
   if (overlay_header)
      seen_options_gen = __atomic_load_n(&overlay_header[OPTIONS_GEN_OFFSET], __ATOMIC_ACQUIRE);
   seen_cheats_gen = seen_options_gen;
   read_live_choices();
}

__attribute__((destructor)) static void close_core(void)
{
   if (core_log)
   {
      fclose(core_log);
      core_log = NULL;
   }
   if (overlay_header)
      munmap(overlay_header, OVERLAY_HEADER_BYTES);
   if (core.library)
      dlclose(core.library);
}

void retro_set_environment(retro_environment_t callback)
{
   frontend = callback;
   core.set_environment(on_environment);
}

void retro_init(void) { core.init(); }
void retro_deinit(void) { core.deinit(); }
unsigned retro_api_version(void) { return core.api_version(); }
void retro_get_system_info(struct retro_system_info *info) { core.get_system_info(info); }
void retro_get_system_av_info(struct retro_system_av_info *info) { core.get_system_av_info(info); }
void retro_set_video_refresh(retro_video_refresh_t callback)
{
   frontend_video = callback;
   core.set_video_refresh(on_video);
}
void retro_set_audio_sample(retro_audio_sample_t callback)
{
   frontend_sample = callback;
   core.set_audio_sample(on_sample);
}
void retro_set_audio_sample_batch(retro_audio_sample_batch_t callback)
{
   frontend_batch = callback;
   core.set_audio_sample_batch(on_batch);
}
void retro_set_input_poll(retro_input_poll_t callback) { core.set_input_poll(callback); }
void retro_set_input_state(retro_input_state_t callback)
{
   frontend_input = callback;
   core.set_input_state(on_input);
}
void retro_set_controller_port_device(unsigned port, unsigned device)
{
   for (int i = 0; i < offer_count; i++)
      if (offers[i].device && device == RETRO_DEVICE_JOYPAD)
      {
         const char *type = chosen(&offers[i]);
         device = type ? strtoul(type, NULL, 10) : device;
         break;
      }
   core.set_controller_port_device(port, device);
}
void retro_reset(void) { core.reset(); }
void retro_run(void)
{
   if (overlay_header)
      __atomic_fetch_add(&overlay_header[CORE_FRAMES_OFFSET], 1, __ATOMIC_RELAXED);
   follow_drive();
   follow_cheats();
   run_core();
}
size_t retro_serialize_size(void) { return core.serialize_size(); }
bool retro_serialize(void *data, size_t size) { return core.serialize(data, size); }
bool retro_unserialize(const void *data, size_t size) { return core.unserialize(data, size); }
/* RetroArch has no cheats of its own here. When it clears the core's, for
 * whatever reason, tubeplay's go back in. */
void retro_cheat_reset(void)
{
   core.cheat_reset();
   give_cheats(true);
}
void retro_cheat_set(unsigned index, bool on, const char *code) { core.cheat_set(index, on, code); }
bool retro_load_game(const struct retro_game_info *game)
{
   bool loaded = core.load_game(game);
   if (loaded)
   {
      start_disc();
      learn_speed();
      give_cheats(false);
   }
   return loaded;
}
bool retro_load_game_special(unsigned type, const struct retro_game_info *info, size_t count)
{ return core.load_game_special(type, info, count); }
void retro_unload_game(void) { core.unload_game(); }
unsigned retro_get_region(void) { return core.get_region(); }
void *retro_get_memory_data(unsigned id) { return core.get_memory_data(id); }
size_t retro_get_memory_size(unsigned id) { return core.get_memory_size(id); }
