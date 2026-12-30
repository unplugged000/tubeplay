/* Stands in for RetroArch in the test machine, which has no GPU for games.
 *
 * It is called like RetroArch, shows moving pictures on the borrowed TV, writes
 * the line of RetroArch's log that tubeplay reads, and ends on QUIT or SIGTERM.
 * It uses the TV as native/display/tvlease.c does: the open file comes from tvborrow.
 * First it lets the real library take that file and check the TV's modes.
 *
 *   STANDIN_BORROWS=1   borrow the TV itself, as tubeplay did before tvborrow
 *   STANDIN_STUBBORN=1  ignore QUIT and SIGTERM
 *   STANDIN_REBUILDS=5  so many times, take everything on the TV down and set it up
 *                       again, as RetroArch does when a core wants larger frames
 */

#define _GNU_SOURCE
#include <dlfcn.h>
#include <fcntl.h>
#include <poll.h>
#include <signal.h>
#include <stdbool.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/mman.h>
#include <unistd.h>
#include <vulkan/vulkan.h>
#include <vulkan/vk_layer.h>
#include <wayland-client.h>
#include <xf86drm.h>
#include <xf86drmMode.h>

#include "drm-lease-v1.h"

static volatile sig_atomic_t ending;
static void on_signal(int number) { (void)number; ending = 1; }

static int lease_fd = -1;
static uint32_t connector_id;
static struct wp_drm_lease_device_v1 *device;
static struct wp_drm_lease_connector_v1 *offered;

static void ignore_text(void *d, struct wp_drm_lease_connector_v1 *c, const char *t)
{ (void)d; (void)c; (void)t; }
static void on_id(void *d, struct wp_drm_lease_connector_v1 *c, uint32_t id)
{ (void)d; (void)c; connector_id = id; }
static void ignore_event(void *d, struct wp_drm_lease_connector_v1 *c) { (void)d; (void)c; }
static const struct wp_drm_lease_connector_v1_listener connector_listener = {
   ignore_text, ignore_text, on_id, ignore_event, ignore_event
};
static void on_device_fd(void *d, struct wp_drm_lease_device_v1 *p, int fd)
{ (void)d; (void)p; close(fd); }
static void on_connector(void *d, struct wp_drm_lease_device_v1 *p,
                         struct wp_drm_lease_connector_v1 *connector)
{
   (void)p;
   offered = connector;
   wp_drm_lease_connector_v1_add_listener(connector, &connector_listener, d);
}
static void ignore_device(void *d, struct wp_drm_lease_device_v1 *p) { (void)d; (void)p; }
static const struct wp_drm_lease_device_v1_listener device_listener = {
   on_device_fd, on_connector, ignore_device, ignore_device
};
static void on_lease(void *d, struct wp_drm_lease_v1 *l, int fd) { (void)d; (void)l; lease_fd = fd; }
static void on_over(void *d, struct wp_drm_lease_v1 *l) { (void)d; (void)l; }
static const struct wp_drm_lease_v1_listener lease_listener = { on_lease, on_over };
static void on_global(void *d, struct wl_registry *registry, uint32_t name, const char *interface,
                      uint32_t version)
{
   (void)d; (void)version;
   if (strcmp(interface, wp_drm_lease_device_v1_interface.name) || device)
      return;
   device = wl_registry_bind(registry, name, &wp_drm_lease_device_v1_interface, 1);
   wp_drm_lease_device_v1_add_listener(device, &device_listener, NULL);
}
static void on_gone(void *d, struct wl_registry *r, uint32_t n) { (void)d; (void)r; (void)n; }
static const struct wl_registry_listener registry_listener = { on_global, on_gone };

/* As the first version of native/display/tvlease.c did it, up to simply exiting. */
static void borrow(void)
{
   struct wl_display *display = wl_display_connect(NULL);
   if (!display)
      return;
   wl_registry_add_listener(wl_display_get_registry(display), &registry_listener, NULL);
   for (int i = 0; i < 3; i++)
      wl_display_roundtrip(display);
   if (!offered)
      return;
   struct wp_drm_lease_request_v1 *request = wp_drm_lease_device_v1_create_lease_request(device);
   wp_drm_lease_request_v1_request_connector(request, offered);
   wp_drm_lease_v1_add_listener(wp_drm_lease_request_v1_submit(request), &lease_listener, NULL);
   for (int i = 0; i < 2 && lease_fd < 0; i++)
      wl_display_roundtrip(display);
}

static void report(const char *text)
{
   const char *path = getenv("TUBEPLAY_LEASE_STATUS");
   FILE *file = path ? fopen(path, "w") : NULL;
   if (!file)
      return;
   fprintf(file, "%s\n", text);
   fclose(file);
}

static int failed(const char *why)
{
   char text[200];
   snprintf(text, sizeof(text), "failed: %s", why);
   report(text);
   return 1;
}

/* Ask native/display/tvlease.c, which is preloaded, for its display. That opens the TV and
 * checks every mode. The machine's card names no picture layouts, so the library
 * must get exactly as far as asking for them. */
static bool library_accepts_tv(void *library)
{
   PFN_vkNegotiateLoaderLayerInterfaceVersion negotiate =
      (PFN_vkNegotiateLoaderLayerInterfaceVersion)dlsym(
         library, "vkNegotiateLoaderLayerInterfaceVersion");
   VkNegotiateLayerInterface layer = { .loaderLayerInterfaceVersion = 2 };
   const char *path = getenv("TUBEPLAY_LEASE_STATUS");
   if (!negotiate || negotiate(&layer) != VK_SUCCESS || !path)
      return false;
   PFN_vkGetPhysicalDeviceDisplayPropertiesKHR displays =
      (PFN_vkGetPhysicalDeviceDisplayPropertiesKHR)layer.pfnGetInstanceProcAddr(
         NULL, "vkGetPhysicalDeviceDisplayPropertiesKHR");
   uint32_t found = 0;
   if (displays(NULL, &found, NULL) == VK_SUCCESS)
      return true;
   char text[200] = "";
   FILE *file = fopen(path, "r");
   if (file && !fgets(text, sizeof(text), file))
      text[0] = 0;
   if (file)
      fclose(file);
   return strstr(text, "names no picture layouts");
}

static bool flipped;
static void on_flip(int fd, unsigned s, unsigned a, unsigned b, void *d)
{ (void)fd; (void)s; (void)a; (void)b; (void)d; flipped = true; }

/* Load a second copy of the library, which knows nothing of the first, and let it
 * take the same open file. The status file stays as it was. */
static bool library_starts_again(void)
{
   const char *path = getenv("LD_PRELOAD"), *status = getenv("TUBEPLAY_LEASE_STATUS");
   void *copy = path ? dlmopen(LM_ID_NEWLM, path, RTLD_NOW) : NULL;
   if (!copy || !status)
      return false;
   bool accepted = library_accepts_tv(copy);
   dlclose(copy);
   return accepted;
}

static drmModeModeInfo mode;
static uint32_t crtc, buffers[2], handles[2];

/* Make two pictures, and switch the TV on with the first. Return what went wrong. */
static const char *set_up(void)
{
   drmModeRes *resources = drmModeGetResources(lease_fd);
   drmModeConnector *connector = drmModeGetConnector(lease_fd, connector_id);
   if (!resources || resources->count_crtcs < 1 || !connector || !connector->count_modes)
      return "the stand-in's TV has no modes";
   crtc = resources->crtcs[0];
   mode = connector->modes[0];
   drmModeFreeConnector(connector);
   drmModeFreeResources(resources);
   for (int i = 0; i < 2; i++)
   {
      uint32_t pitch;
      uint64_t size, offset;
      if (drmModeCreateDumbBuffer(lease_fd, mode.hdisplay, mode.vdisplay, 32, 0, &handles[i],
                                  &pitch, &size)
          || drmModeAddFB(lease_fd, mode.hdisplay, mode.vdisplay, 24, 32, pitch, handles[i],
                          &buffers[i])
          || drmModeMapDumbBuffer(lease_fd, handles[i], &offset))
         return "the stand-in cannot make a picture";
      void *pixels = mmap(NULL, size, PROT_WRITE, MAP_SHARED, lease_fd, (off_t)offset);
      if (pixels == MAP_FAILED)
         return "the stand-in cannot draw";
      memset(pixels, i ? 0x40 : 0xC0, size);
      munmap(pixels, size);
   }
   if (drmModeSetCrtc(lease_fd, crtc, buffers[0], 0, 0, &connector_id, 1, &mode))
      return "the stand-in cannot switch the TV on";
   return NULL;
}

/* Removing the picture that is shown also switches the TV off. */
static void take_down(void)
{
   for (int i = 0; i < 2; i++)
   {
      drmModeRmFB(lease_fd, buffers[i]);
      drmModeDestroyDumbBuffer(lease_fd, handles[i]);
   }
}

int main(int count, char **arguments)
{
   const char *log_path = NULL;
   for (int i = 1; i + 1 < count; i++)
      if (!strcmp(arguments[i], "--log-file"))
      {
         log_path = arguments[i + 1];
         FILE *log = fopen(log_path, "w");
         if (log)
         {
            fprintf(log, "[INFO] [Core] Geometry: 256x240, Aspect: 1.3, FPS: 59.94\n");
            fclose(log);
         }
      }
   bool stubborn = getenv("STANDIN_STUBBORN");
   signal(SIGTERM, stubborn ? SIG_IGN : on_signal);
   const char *fd = getenv("TUBEPLAY_LEASE_FD"), *id = getenv("TUBEPLAY_LEASE_CONNECTOR");
   if (getenv("STANDIN_BORROWS"))
      borrow();
   else if (fd && id)
   {
      if (!library_accepts_tv(RTLD_DEFAULT))
         return 1; /* It has reported why. */
      unlink(getenv("TUBEPLAY_LEASE_STATUS"));
      lease_fd = atoi(fd);
      connector_id = (uint32_t)strtoul(id, NULL, 10);
   }
   if (lease_fd < 0)
      return failed("the stand-in has no TV");

   const char *problem = set_up();
   if (problem)
      return failed(problem);
   report("shown");

   const char *wanted = getenv("STANDIN_REBUILDS");
   unsigned rebuilds = wanted ? (unsigned)atoi(wanted) : 0, rebuilt = 0;
   bool lost = false;
   for (unsigned frame = 1; !ending; frame++)
   {
      drmEventContext events = { .version = 2, .page_flip_handler = on_flip };
      flipped = false;
      if (!lost && drmModePageFlip(lease_fd, crtc, buffers[frame % 2], DRM_MODE_PAGE_FLIP_EVENT, NULL))
      {
         lost = true;
         failed("the TV was taken away during the game");
      }
      struct pollfd wait[] = { { .fd = lost ? -1 : lease_fd, .events = POLLIN },
                               { .fd = stubborn ? -1 : 0, .events = POLLIN } };
      poll(wait, 2, 100);
      if (wait[0].revents)
         drmHandleEvent(lease_fd, &events);
      if (rebuilt < rebuilds && flipped && frame % 30 == 0)
      {
         take_down();
         if (!library_starts_again())
            return failed("the library does not take the TV a second time");
         if ((problem = set_up()))
            return failed(problem);
         report("shown");
         FILE *log = log_path ? fopen(log_path, "a") : NULL;
         if (log)
         {
            fprintf(log, "[INFO] rebuilt %u\n", ++rebuilt);
            fclose(log);
         }
      }
      char text[64];
      if (wait[1].revents && (read(0, text, sizeof(text)) <= 0 || !strncmp(text, "QUIT", 4)))
         ending = 1;
   }
   return 0; /* Without tidying up, like RetroArch. */
}
