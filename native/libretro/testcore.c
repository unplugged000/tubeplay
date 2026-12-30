/* A libretro core for testing tubeplay without a game.
 *
 * TUBEPLAY_TEST selects what it shows, for example "640x480@59.94:rows".
 *   rows   every line has its own grey level, to check vertical scaling
 *   dots   every column has its own grey level, to check the width
 *   colors every column has its own color, to check the analog filters
 *   bars   alternating black and white lines
 *   mark   black, with a small dim square while a button is held
 *   clock  shared CLOCK_MONOTONIC stopwatch, 0-9 frame grid and button flash
 *   swap   changes between 240 and 480 lines every second
 *   grow   raises its largest frame size every second, so that RetroArch starts
 *          its video driver again, as some cores do when a filter is chosen
 * TUBEPLAY_TEST_LOG names a file that receives one line per change of the
 * button: the frame number, the state, and CLOCK_MONOTONIC in nanoseconds.
 * TUBEPLAY_TEST_TURNS asks RetroArch to turn the picture by 1, 2 or 3 quarters,
 * anticlockwise, as the core of a vertical arcade game does.
 * TUBEPLAY_TEST_DISCS gives the core a disc drive with that many discs. What
 * happens to the drive is written down in tubeplay_test_drive.
 * TUBEPLAY_TEST_SLEEP makes every frame take that many milliseconds longer.
 *
 * tubeplay_test_frames() returns how many frames it ran, and
 * tubeplay_test_seen() which buttons of the first two controllers it saw in
 * the last one: a bit for each, the second controller 16 bits higher.
 * tubeplay_test_ask() asks for a button as the core itself does.
 * tubeplay_test_cheats holds what was done to the cheats: "reset", or the
 * number of a cheat, "+" or "-" and its code, each with a space after it.
 * tubeplay_test_cheats_set and tubeplay_test_cheats_bytes count the cheats and
 * the characters of their codes since the last reset.
 */

#define _GNU_SOURCE
#include <dlfcn.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <time.h>

#include "libretro.h"

/* A Nintendo 64 game at 8x. */
#define MAX_WIDTH 5120
#define MAX_HEIGHT 1920

static uint32_t pixels[MAX_WIDTH * MAX_HEIGHT];
static unsigned width = 320, height = 240;
static double rate = 60.0;
static char pattern[16] = "rows";
static unsigned long frame;
static unsigned long press_count;
static int held;
static unsigned seen;
static long sleep_ms;
static unsigned largest = MAX_HEIGHT;
static int64_t clock_epoch;
static int64_t frame_now_ns;
static char clock_label[8] = "CRT";
static FILE *trace;
static void (*next_frame)(long);

/* The drive: "o" and "c" for the tray, a digit for a disc that was put in, and
 * "!" for one that was pushed against the closed tray. Each with its frame. */
char tubeplay_test_drive[512];
static unsigned discs, disc;
static bool tray_open;

static void note_drive(char what)
{
   size_t used = strlen(tubeplay_test_drive);
   snprintf(tubeplay_test_drive + used, sizeof(tubeplay_test_drive) - used, "%c%lu ", what,
            frame);
}

static bool set_tray(bool open)
{
   tray_open = open;
   note_drive(open ? 'o' : 'c');
   return true;
}

static bool get_tray(void) { return tray_open; }
static unsigned get_disc(void) { return disc; }
static unsigned get_discs(void) { return discs; }

static bool set_disc(unsigned index)
{
   if (!tray_open || index >= discs)
   {
      note_drive('!');
      return false;
   }
   disc = index;
   note_drive((char)('0' + index));
   return true;
}

static bool no_new_disc(unsigned index, const struct retro_game_info *info)
{ (void)index; (void)info; return false; }
static bool no_more_discs(void) { return false; }

static retro_environment_t environment;
static retro_video_refresh_t video;
static retro_audio_sample_batch_t audio;
static retro_input_poll_t poll_input;
static retro_input_state_t input;

static void setup(void)
{
   const char *spec = getenv("TUBEPLAY_TEST");
   const char *path = getenv("TUBEPLAY_TEST_LOG");
   const char *epoch = getenv("TUBEPLAY_CLOCK_EPOCH");
   const char *label = getenv("TUBEPLAY_CLOCK_LABEL");
   if (spec)
      sscanf(spec, "%ux%u@%lf:%15s", &width, &height, &rate, pattern);
   if (width < 1 || width > MAX_WIDTH || height < 1 || height > MAX_HEIGHT)
      width = 320, height = 240;
   if (!strcmp(pattern, "grow"))
      largest = 512;
   if (epoch)
      clock_epoch = strtoll(epoch, NULL, 10);
   if (label && label[0])
      snprintf(clock_label, sizeof(clock_label), "%.7s", label);
   if (path && !trace)
      trace = fopen(path, "w");
   next_frame = (void (*)(long))dlsym(RTLD_DEFAULT, "tubeplay_next_frame");
}

static void fill_rect(unsigned lines, unsigned x, unsigned y, unsigned w, unsigned h,
                      uint32_t color)
{
   for (unsigned dy = 0; dy < h && y + dy < lines; dy++)
      for (unsigned dx = 0; dx < w && x + dx < width; dx++)
         pixels[(y + dy) * width + (x + dx)] = color;
}

static void draw_outline(unsigned lines, unsigned x, unsigned y, unsigned w, unsigned h,
                         unsigned thick, uint32_t color)
{
   fill_rect(lines, x, y, w, thick, color);
   if (h > thick)
      fill_rect(lines, x, y + h - thick, w, thick, color);
   fill_rect(lines, x, y, thick, h, color);
   if (w > thick)
      fill_rect(lines, x + w - thick, y, thick, h, color);
}

static const uint8_t *clock_glyph(char ch)
{
   static const struct { char ch; uint8_t rows[7]; } font[] = {
      { '0', { 0x0E, 0x11, 0x13, 0x15, 0x19, 0x11, 0x0E } },
      { '1', { 0x04, 0x0C, 0x04, 0x04, 0x04, 0x04, 0x0E } },
      { '2', { 0x0E, 0x11, 0x01, 0x06, 0x08, 0x10, 0x1F } },
      { '3', { 0x1F, 0x02, 0x04, 0x06, 0x01, 0x11, 0x0E } },
      { '4', { 0x02, 0x06, 0x0A, 0x12, 0x1F, 0x02, 0x02 } },
      { '5', { 0x1F, 0x10, 0x1E, 0x01, 0x01, 0x11, 0x0E } },
      { '6', { 0x06, 0x08, 0x10, 0x1E, 0x11, 0x11, 0x0E } },
      { '7', { 0x1F, 0x01, 0x02, 0x04, 0x08, 0x08, 0x08 } },
      { '8', { 0x0E, 0x11, 0x11, 0x0E, 0x11, 0x11, 0x0E } },
      { '9', { 0x0E, 0x11, 0x11, 0x0F, 0x01, 0x02, 0x0C } },
      { '.', { 0x00, 0x00, 0x00, 0x00, 0x00, 0x0C, 0x0C } },
      { ':', { 0x00, 0x0C, 0x0C, 0x00, 0x0C, 0x0C, 0x00 } },
      { 'A', { 0x0E, 0x11, 0x11, 0x1F, 0x11, 0x11, 0x11 } },
      { 'C', { 0x0E, 0x11, 0x10, 0x10, 0x10, 0x11, 0x0E } },
      { 'F', { 0x1F, 0x10, 0x10, 0x1E, 0x10, 0x10, 0x10 } },
      { 'H', { 0x11, 0x11, 0x11, 0x1F, 0x11, 0x11, 0x11 } },
      { 'I', { 0x0E, 0x04, 0x04, 0x04, 0x04, 0x04, 0x0E } },
      { 'M', { 0x11, 0x1B, 0x15, 0x15, 0x11, 0x11, 0x11 } },
      { 'N', { 0x11, 0x19, 0x15, 0x13, 0x11, 0x11, 0x11 } },
      { 'O', { 0x0E, 0x11, 0x11, 0x11, 0x11, 0x11, 0x0E } },
      { 'P', { 0x1E, 0x11, 0x11, 0x1E, 0x10, 0x10, 0x10 } },
      { 'R', { 0x1E, 0x11, 0x11, 0x1E, 0x14, 0x12, 0x11 } },
      { 'T', { 0x1F, 0x04, 0x04, 0x04, 0x04, 0x04, 0x04 } },
      { 'W', { 0x11, 0x11, 0x11, 0x15, 0x15, 0x1B, 0x11 } },
      { 'Z', { 0x1F, 0x01, 0x02, 0x04, 0x08, 0x10, 0x1F } },
   };
   for (size_t i = 0; i < sizeof(font) / sizeof(font[0]); i++)
      if (font[i].ch == ch)
         return font[i].rows;
   return NULL;
}

static void draw_text(unsigned lines, unsigned x, unsigned y, unsigned scale, uint32_t color,
                      const char *text)
{
   for (size_t i = 0; text[i]; i++)
   {
      const uint8_t *rows = clock_glyph(text[i]);
      if (rows)
         for (unsigned r = 0; r < 7; r++)
            for (unsigned c = 0; c < 5; c++)
               if (rows[r] & (1u << (4 - c)))
                  fill_rect(lines, x + (unsigned)i * 6 * scale + c * scale, y + r * scale,
                            scale, scale, color);
   }
}

static void draw_clock(unsigned lines)
{
   int64_t elapsed_ms = frame_now_ns > clock_epoch ? (frame_now_ns - clock_epoch) / 1000000 : 0;
   unsigned sec = (unsigned)((elapsed_ms / 1000) % 100);
   unsigned ms = (unsigned)(elapsed_ms % 1000);
   char text[32];

   memset(pixels, 0, (size_t)width * lines * sizeof(*pixels));

   /* Top and bottom parity bars make the CRT's rolling scan visible at 240 fps. */
   unsigned bar_x = (frame & 1) ? 160 : 16;
   fill_rect(lines, bar_x, 18, 144, 2, 0xFFFF00);
   fill_rect(lines, bar_x, 220, 144, 2, 0xFFFF00);

   snprintf(text, sizeof(text), "%02u.%03u", sec, ms);
   draw_text(lines, 55, 24, 6, 0xFFFFFF, text);

   unsigned active = (unsigned)(frame % 10);
   for (unsigned i = 0; i < 10; i++)
   {
      unsigned bx = 22 + i * 28;
      char digit[2] = { (char)('0' + i), '\0' };
      if (i == active)
      {
         fill_rect(lines, bx, 74, 24, 30, 0x00FFFF);
         draw_text(lines, bx + 5, 79, 3, 0x000000, digit);
      }
      else
      {
         draw_outline(lines, bx, 74, 24, 30, 1, 0x484848);
         draw_text(lines, bx + 5, 79, 3, 0x707070, digit);
      }
   }

   snprintf(text, sizeof(text), "%-3.3s F:%04lu P:%02lu", clock_label, frame % 10000UL,
            press_count % 100UL);
   draw_text(lines, 71, 112, 2, 0xCCCCCC, text);

   if (held)
   {
      fill_rect(lines, 22, 134, 276, 80, 0xFFFFFF);
      snprintf(text, sizeof(text), "HIT %02lu", press_count % 100UL);
      draw_text(lines, 72, 156, 5, 0x000000, text);
   }
   else
   {
      draw_outline(lines, 22, 134, 276, 80, 2, 0x484848);
      snprintf(text, sizeof(text), "WAIT %02lu", press_count % 100UL);
      draw_text(lines, 78, 160, 4, 0x606060, text);
   }
}

static void draw(unsigned lines)
{
   static unsigned drawn;
   if (!strcmp(pattern, "clock"))
   {
      drawn = 0;
      draw_clock(lines);
      return;
   }
   int dots = !strcmp(pattern, "dots"), mark = !strcmp(pattern, "mark");
   if (lines == drawn && !mark)
      return;
   drawn = lines;
   for (unsigned y = 0; y < lines; y++)
   {
      uint32_t grey;
      if (mark)
         grey = 0;
      else if (!strcmp(pattern, "bars"))
         grey = y % 2 ? 255 : 0;
      else
         grey = (y * 53) % 256;
      for (unsigned x = 0; x < width; x++)
      {
         if (dots)
            grey = (x * 53) % 256;
         if (mark)
            grey = held && x / 16 == width / 32 && y / 16 == lines / 32 ? 80 : 0;
         pixels[y * width + x] = grey << 16 | grey << 8 | grey;
         if (!strcmp(pattern, "colors"))
            pixels[y * width + x] = (x * 53) % 256 << 16 | (x * 97 + 31) % 256 << 8
                                    | (x * 151 + 77) % 256;
      }
   }
}

void retro_run(void)
{
   static const int16_t silence[2 * 2048];
   static double owed;
   unsigned lines = height;
   int now = 0;

   poll_input();
   for (unsigned id = 0; id < 12; id++)
      now |= input(0, RETRO_DEVICE_JOYPAD, 0, id) != 0;
   seen = 0;
   for (unsigned port = 0; port < 2; port++)
      for (unsigned id = 0; id < 16; id++)
         if (input(port, RETRO_DEVICE_JOYPAD, 0, id))
            seen |= 1u << (port * 16 + id);
   if (sleep_ms > 0)
      nanosleep(&(struct timespec){ sleep_ms / 1000, sleep_ms % 1000 * 1000000 }, NULL);
   struct timespec at;
   clock_gettime(CLOCK_MONOTONIC, &at);
   frame_now_ns = (int64_t)at.tv_sec * 1000000000LL + at.tv_nsec;
   if (now != held)
   {
      if (now)
         press_count++;
      held = now;
      if (trace)
      {
         fprintf(trace, "%lu %d %lld\n", frame, held, (long long)frame_now_ns);
         fflush(trace);
      }
   }
   if (!strcmp(pattern, "swap") && (frame / 60) % 2)
      lines = height / 2;
   if (!strcmp(pattern, "grow") && frame % 60 == 59 && largest < MAX_HEIGHT)
   {
      struct retro_system_av_info info;
      largest += 64;
      retro_get_system_av_info(&info);
      environment(RETRO_ENVIRONMENT_SET_SYSTEM_AV_INFO, &info);
   }
   draw(lines);
   if (next_frame)
      next_frame((long)frame); /* See tvwindow.c. */
   video(pixels, width, lines, width * sizeof(*pixels));
   for (owed += 48000.0 / rate; owed >= 1; )
   {
      size_t count = owed > 2048 ? 2048 : (size_t)owed;
      audio(silence, count);
      owed -= count;
   }
   frame++;
}

unsigned long tubeplay_test_frames(void) { return frame; }
unsigned tubeplay_test_seen(void) { return seen; }
int16_t tubeplay_test_ask(unsigned port, unsigned device, unsigned index, unsigned id)
{ return input(port, device, index, id); }

void retro_get_system_info(struct retro_system_info *info)
{
   memset(info, 0, sizeof(*info));
   info->library_name = "tubeplay test";
   info->library_version = "1";
   info->valid_extensions = "";
}

void retro_get_system_av_info(struct retro_system_av_info *info)
{
   memset(info, 0, sizeof(*info));
   info->geometry.base_width = width;
   info->geometry.base_height = height;
   info->geometry.max_width = MAX_WIDTH;
   info->geometry.max_height = largest;
   info->geometry.aspect_ratio = 4.0f / 3.0f;
   info->timing.fps = rate;
   info->timing.sample_rate = 48000.0;
}

void retro_set_environment(retro_environment_t callback)
{
   static const struct retro_variable options[] = {
      { "test_speed", "Speed; slow|fast" },
      { "test_border", "Border; off|on" },
      { "test_hidden", "Hidden; a|b" },
      { NULL, NULL },
   };
   bool yes = true;
   environment = callback;
   environment(RETRO_ENVIRONMENT_SET_VARIABLES, (void *)options);
   environment(RETRO_ENVIRONMENT_SET_CORE_OPTIONS_DISPLAY,
               &(struct retro_core_option_display){ "test_speed", false });
   environment(RETRO_ENVIRONMENT_SET_SUPPORT_NO_GAME, &yes);
   if (getenv("TUBEPLAY_TEST_DISCS"))
   {
      static const struct retro_disk_control_callback drive = {
         set_tray, get_tray, get_disc, set_disc, get_discs, no_new_disc, no_more_discs,
      };
      discs = (unsigned)atoi(getenv("TUBEPLAY_TEST_DISCS"));
      environment(RETRO_ENVIRONMENT_SET_DISK_CONTROL_INTERFACE, (void *)&drive);
   }
}

bool retro_load_game(const struct retro_game_info *game)
{
   enum retro_pixel_format format = RETRO_PIXEL_FORMAT_XRGB8888;
   const char *turns = getenv("TUBEPLAY_TEST_TURNS");
   const char *slow = getenv("TUBEPLAY_TEST_SLEEP");
   unsigned quarters = turns ? (unsigned)atoi(turns) % 4 : 0;
   (void)game;
   sleep_ms = slow ? atol(slow) : 0;
   if (quarters)
      environment(RETRO_ENVIRONMENT_SET_ROTATION, &quarters);
   return environment(RETRO_ENVIRONMENT_SET_PIXEL_FORMAT, &format);
}

void retro_init(void) { setup(); }
void retro_deinit(void) { if (trace) fclose(trace); trace = NULL; }
unsigned retro_api_version(void) { return RETRO_API_VERSION; }
void retro_set_video_refresh(retro_video_refresh_t callback) { video = callback; }
void retro_set_audio_sample(retro_audio_sample_t callback) { (void)callback; }
void retro_set_audio_sample_batch(retro_audio_sample_batch_t callback) { audio = callback; }
void retro_set_input_poll(retro_input_poll_t callback) { poll_input = callback; }
void retro_set_input_state(retro_input_state_t callback) { input = callback; }

/* For tests/test_core_options.py: what reached the core. */
unsigned tubeplay_test_device;
void retro_set_controller_port_device(unsigned port, unsigned device)
{ (void)port; tubeplay_test_device = device; }
bool tubeplay_test_update(void)
{
   bool changed = false;
   return environment(RETRO_ENVIRONMENT_GET_VARIABLE_UPDATE, &changed) && changed;
}
const char *tubeplay_test_value(const char *key)
{
   struct retro_variable asked = { key, NULL };
   return environment(RETRO_ENVIRONMENT_GET_VARIABLE, &asked) ? asked.value : NULL;
}

void retro_reset(void) { frame = 0; press_count = 0; }
size_t retro_serialize_size(void) { return sizeof(frame) + sizeof(press_count) + sizeof(held); }

bool retro_serialize(void *data, size_t size)
{
   if (size < retro_serialize_size())
      return false;
   memcpy(data, &frame, sizeof(frame));
   memcpy((char *)data + sizeof(frame), &press_count, sizeof(press_count));
   memcpy((char *)data + sizeof(frame) + sizeof(press_count), &held, sizeof(held));
   return true;
}

bool retro_unserialize(const void *data, size_t size)
{
   if (size < retro_serialize_size())
      return false;
   memcpy(&frame, data, sizeof(frame));
   memcpy(&press_count, (const char *)data + sizeof(frame), sizeof(press_count));
   memcpy(&held, (const char *)data + sizeof(frame) + sizeof(press_count), sizeof(held));
   return true;
}

char tubeplay_test_cheats[2048];
unsigned tubeplay_test_cheats_set;
unsigned tubeplay_test_cheats_bytes;

void retro_cheat_reset(void)
{
   size_t used = strlen(tubeplay_test_cheats);
   snprintf(tubeplay_test_cheats + used, sizeof(tubeplay_test_cheats) - used, "reset ");
   tubeplay_test_cheats_set = tubeplay_test_cheats_bytes = 0;
}

void retro_cheat_set(unsigned index, bool on, const char *code)
{
   size_t used = strlen(tubeplay_test_cheats);
   snprintf(tubeplay_test_cheats + used, sizeof(tubeplay_test_cheats) - used, "%u%c%s ", index,
            on ? '+' : '-', code);
   tubeplay_test_cheats_set++;
   tubeplay_test_cheats_bytes += (unsigned)strlen(code);
}
void retro_unload_game(void) {}
unsigned retro_get_region(void) { return RETRO_REGION_NTSC; }
void *retro_get_memory_data(unsigned id) { (void)id; return NULL; }
size_t retro_get_memory_size(unsigned id) { (void)id; return 0; }

bool retro_load_game_special(unsigned type, const struct retro_game_info *info, size_t count)
{
   (void)type; (void)info; (void)count;
   return false;
}
