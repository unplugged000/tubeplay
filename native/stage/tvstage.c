/* Runs a recomp on a private screen, and shows its pictures on the TV.
 *
 *   tvstage PROGRAM ARGUMENTS...
 *
 * A recomp is a program for a PC: it wants a window, a monitor and a desktop. The
 * stage gives it an X server of its own that nobody sees, with one 4:3 monitor, and
 * a small window manager that makes every window fill it. So every game has the
 * right shape, whatever its settings say. native/stage/tvframes.c, a Vulkan layer in the
 * game, hands the finished pictures over. The stage scales each one to the TV's
 * lines and shows it, either on the borrowed TV (native/display/tvlease.c) or in a window
 * of the desktop that fills the TV.
 *
 * The game is another process, so it can be stopped as a whole while tubeplay's
 * in-game menu is open (SIGSTOP), and the stage goes on drawing. native/display/tvoverlay.c
 * draws the menu, in the stage.
 *
 *   TUBEPLAY_STAGE         the socket to make for the game
 *   TUBEPLAY_STAGE_SIZE    the size of the private monitor, for example 2560x1920
 *   TUBEPLAY_STAGE_REFRESH the refresh rate that it tells the game, if any
 *   TUBEPLAY_STAGE_AREA    where the picture goes on the TV: left,top,dots,lines
 *   TUBEPLAY_STAGE_QUIT    how the game is asked to end: "close" its window, or "term"
 *   TUBEPLAY_STAGE_CAPTURE how pictures are taken: "vulkan" (tvframes.so, default),
 *                          "x11" (directly from Xvfb via XShm), or "auto" (X11 if
 *                          tvframes.so does not connect after a window maps)
 *   TUBEPLAY_STAGE_LAYERS  the Vulkan layers of the game, instead of the stage's own
 *   TUBEPLAY_STAGE_PRELOAD a library for the game's LD_PRELOAD. The stage's own is not
 *                          passed on
 *   TUBEPLAY_LEASE_MODE    set: the TV is borrowed. Otherwise a window is opened
 *   TUBEPLAY_OUTPUT        the TV's position among the desktop's monitors, from 0
 *   TUBEPLAY_OVERLAY       the shared memory of the in-game menu
 *   TUBEPLAY_STAGE_LOG     optional file for per-frame game and stage timings
 *
 * Commands come on standard input, one in a line:
 *
 *   start                  start the game. The TV shows black until then
 *   pause, resume          stop the game as it is, and let it go on
 *   area L,T,DOTS,LINES    move the picture
 *   key NAME               press a key on the private screen, such as Return. For a
 *                          game that has a menu of its own before the game
 *   click X,Y              click there. For a game whose menu wants a mouse
 *   shot FILE              write what the TV shows into a PPM file
 *   quit                   ask the game to end, and insist after a while
 *
 * The end of standard input means nothing. SIGTERM works as `quit` does. News go
 * to standard error, and begin with "[stage]". The exit code is the game's.
 */

#define _GNU_SOURCE
#include <errno.h>
#include <fcntl.h>
#include <linux/close_range.h>
#include <poll.h>
#include <signal.h>
#include <stdarg.h>
#include <stdbool.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/ipc.h>
#include <sys/mman.h>
#include <sys/prctl.h>
#include <sys/shm.h>
#include <sys/signalfd.h>
#include <sys/socket.h>
#include <sys/stat.h>
#include <sys/un.h>
#include <sys/wait.h>
#include <time.h>
#include <unistd.h>
#include <wayland-client.h>
#include <X11/Xatom.h>
#include <X11/Xlib.h>
#include <X11/Xutil.h>
#include <X11/extensions/XShm.h>
#include <X11/extensions/XTest.h>
#include <X11/extensions/Xrandr.h>
#define VK_USE_PLATFORM_WAYLAND_KHR
#include <vulkan/vulkan.h>

#include "../display/tvoverlay.h"
#include "tvstage.h"
#include "tvstage-shaders.h"
#include "xdg-shell.h"

#define QUIT_MS 2500 /* For the game to end by itself. tvborrow.c waits 3 seconds. */
#define SERVER_MS 5000
#define IDLE_MS 20 /* How often to look for the menu while the game draws nothing. */
#define NEWS_MS 10000
#define STUCK_MS 2000 /* Without a picture for this long, a game may be stuck. */
#define NUDGE_MS 20
#define MAX_TV_IMAGES 8

static int64_t now_ns(void)
{
   struct timespec at;
   clock_gettime(CLOCK_MONOTONIC, &at);
   return (int64_t)at.tv_sec * 1000000000 + at.tv_nsec;
}

static void news(const char *format, ...)
{
   va_list list;
   va_start(list, format);
   fputs("[stage] ", stderr);
   vfprintf(stderr, format, list);
   fputc('\n', stderr);
   va_end(list);
}

static pid_t game = -1; /* Also the number of its process group. */
static bool paused;
static FILE *stage_log;
static uint64_t stage_seq;
static int64_t last_go_ns, last_draw_ns;

static void open_stage_log(void)
{
   const char *path = getenv("TUBEPLAY_STAGE_LOG");
   if (!path || !*path)
      return;
   stage_log = fopen(path, "we");
   if (stage_log)
   {
      fprintf(stage_log, "# columns: seq kind arrived_ns game_ns stage_draw_ns hash\n");
      fflush(stage_log);
   }
}

static void log_stage_frame(int kind, int64_t arrived, int64_t game_ns, int64_t draw_ns,
                            uint64_t hash)
{
   if (!stage_log)
      return;
   fprintf(stage_log, "%llu %d %lld %lld %lld %016llx\n", (unsigned long long)stage_seq++, kind,
           (long long)arrived, (long long)game_ns, (long long)draw_ns, (unsigned long long)hash);
   if (stage_seq % 60 == 0)
      fflush(stage_log);
}

static uint64_t sample_hash(const uint8_t *pixels, size_t bytes)
{
   uint64_t h = 14695981039346656037ull;
   size_t stride = bytes > 16384 ? (bytes / 4096) & ~3ull : 4;
   if (stride < 4)
      stride = 4;
   for (size_t off = 0; off + 4 <= bytes; off += stride)
   {
      uint32_t px;
      memcpy(&px, pixels + off, sizeof(px));
      h ^= px;
      h *= 1099511628211ull;
   }
   return h;
}

static _Noreturn void give_up(const char *why)
{
   if (game > 0)
      kill(-game, SIGKILL); /* Also the programs that it started. */
   /* tubeplay reads the reason from the same file as for a borrowed TV. */
   const char *path = getenv("TUBEPLAY_LEASE_STATUS");
   struct stat known;
   bool said = path && stat(path, &known) == 0 && known.st_size > 0;
   FILE *file = path && !said ? fopen(path, "we") : NULL;
   if (file)
   {
      fprintf(file, "failed: %s\n", why);
      fclose(file);
   }
   news("failed: %s", why);
   exit(1);
}

struct area { int32_t x, y, w, h; };
static struct area area;
static uint32_t screen_w = 2560, screen_h = 1920;

static bool read_area(const char *text, struct area *into)
{
   struct area read;
   if (!text || sscanf(text, "%d,%d,%d,%d", &read.x, &read.y, &read.w, &read.h) != 4
       || read.w < 1 || read.h < 1)
      return false;
   *into = read;
   return true;
}

/* --- The TV: a window that fills it, when it is not borrowed ---------------- */

static struct
{
   struct wl_display *display;
   struct wl_compositor *compositor;
   struct xdg_wm_base *shell;
   struct wl_output *output;
   int outputs;
   struct wl_surface *surface;
   int32_t width, height;
   bool ready;
} desktop;

static void on_ping(void *d, struct xdg_wm_base *shell, uint32_t serial)
{ (void)d; xdg_wm_base_pong(shell, serial); }
static const struct xdg_wm_base_listener shell_listener = { on_ping };
static void on_surface(void *d, struct xdg_surface *surface, uint32_t serial)
{ (void)d; xdg_surface_ack_configure(surface, serial); desktop.ready = true; }
static const struct xdg_surface_listener surface_listener = { on_surface };
static void on_size(void *d, struct xdg_toplevel *t, int32_t w, int32_t h, struct wl_array *s)
{
   (void)d; (void)t; (void)s;
   if (w > 0 && h > 0)
      desktop.width = w, desktop.height = h;
}
static void on_close(void *d, struct xdg_toplevel *t) { (void)d; (void)t; raise(SIGTERM); }
static void on_bounds(void *d, struct xdg_toplevel *t, int32_t w, int32_t h)
{ (void)d; (void)t; (void)w; (void)h; }
static void on_abilities(void *d, struct xdg_toplevel *t, struct wl_array *a)
{ (void)d; (void)t; (void)a; }
static const struct xdg_toplevel_listener toplevel_listener = { on_size, on_close, on_bounds,
                                                                on_abilities };

static void on_global(void *d, struct wl_registry *registry, uint32_t name, const char *interface,
                      uint32_t version)
{
   (void)d; (void)version;
   const char *wanted = getenv("TUBEPLAY_OUTPUT");
   if (!strcmp(interface, wl_compositor_interface.name))
      desktop.compositor =
         wl_registry_bind(registry, name, &wl_compositor_interface, version < 4 ? version : 4);
   else if (!strcmp(interface, xdg_wm_base_interface.name))
      desktop.shell = wl_registry_bind(registry, name, &xdg_wm_base_interface, 1);
   else if (!strcmp(interface, wl_output_interface.name)
            && desktop.outputs++ == (wanted ? atoi(wanted) : 0))
      desktop.output = wl_registry_bind(registry, name, &wl_output_interface, 1);
}
static void on_gone(void *d, struct wl_registry *r, uint32_t n) { (void)d; (void)r; (void)n; }
static const struct wl_registry_listener registry_listener = { on_global, on_gone };

static void open_window(void)
{
   if (!(desktop.display = wl_display_connect(NULL)))
      give_up("there is no desktop to open a window on");
   wl_registry_add_listener(wl_display_get_registry(desktop.display), &registry_listener, NULL);
   wl_display_roundtrip(desktop.display);
   if (!desktop.compositor || !desktop.shell || !desktop.output)
      give_up("the desktop does not show the TV");
   xdg_wm_base_add_listener(desktop.shell, &shell_listener, NULL);
   desktop.surface = wl_compositor_create_surface(desktop.compositor);
   struct xdg_surface *surface = xdg_wm_base_get_xdg_surface(desktop.shell, desktop.surface);
   xdg_surface_add_listener(surface, &surface_listener, NULL);
   struct xdg_toplevel *toplevel = xdg_surface_get_toplevel(surface);
   xdg_toplevel_add_listener(toplevel, &toplevel_listener, NULL);
   xdg_toplevel_set_title(toplevel, "tubeplay");
   /* Before the window appears for the first time: GNOME moves it otherwise. */
   xdg_toplevel_set_fullscreen(toplevel, desktop.output);
   wl_surface_commit(desktop.surface);
   while (!desktop.ready)
      if (wl_display_dispatch(desktop.display) < 0)
         give_up("the desktop closed the window");
}

/* Take in what the desktop said, without waiting. Vulkan listens on the same
 * connection, and may have read the news that woke us. wl_display_dispatch()
 * would then wait for more, perhaps for ever. */
static void hear_desktop(void)
{
   while (wl_display_prepare_read(desktop.display))
      if (wl_display_dispatch_pending(desktop.display) < 0)
         give_up("the desktop is gone");
   wl_display_flush(desktop.display);
   struct pollfd wait = { .fd = wl_display_get_fd(desktop.display), .events = POLLIN };
   if (poll(&wait, 1, 0) > 0)
      wl_display_read_events(desktop.display);
   else
      wl_display_cancel_read(desktop.display);
   if (wl_display_dispatch_pending(desktop.display) < 0)
      give_up("the desktop is gone");
}

/* --- The TV: Vulkan --------------------------------------------------------- */

static VkInstance instance;
static VkPhysicalDevice gpu;
static VkDevice device;
static VkQueue queue;
static uint32_t family;
static VkSurfaceKHR surface;
static VkSwapchainKHR swapchain;
static VkFormat tv_format;
static VkExtent2D tv_size;
static uint32_t tv_count;
static VkImage tv_images[MAX_TV_IMAGES];
static VkImageView tv_views[MAX_TV_IMAGES];
static VkSemaphore drawn[MAX_TV_IMAGES];
static VkFence taken, done;
static VkCommandPool pool;
static VkCommandBuffer commands;
static VkDescriptorSetLayout set_layout;
static VkDescriptorPool set_pool;
static VkPipelineLayout pipeline_layout;
static VkPipeline pipeline;
static VkSampler sampler;
static uint32_t next_image = NO_IMAGE; /* The TV's picture to draw on. */
static double period_ns; /* Set when nothing else holds the stage to the TV's rate. */

static void check(VkResult result, const char *why)
{
   if (result < 0)
   {
      news("Vulkan answered %d", result);
      give_up(why);
   }
}

static void make_surface(void)
{
   if (desktop.display)
   {
      VkWaylandSurfaceCreateInfoKHR info = {
         .sType = VK_STRUCTURE_TYPE_WAYLAND_SURFACE_CREATE_INFO_KHR,
         .display = desktop.display, .surface = desktop.surface };
      check(vkCreateWaylandSurfaceKHR(instance, &info, NULL, &surface),
            "the window cannot show pictures");
      return;
   }
   /* native/display/tvlease.c answers these with the borrowed TV and its only mode. */
   VkDisplayPropertiesKHR display;
   VkDisplayModePropertiesKHR mode;
   uint32_t one = 1;
   check(vkGetPhysicalDeviceDisplayPropertiesKHR(gpu, &one, &display), "the TV was not lent");
   /* Without tvlease.c the graphics driver answers, with a monitor of the desktop. */
   if (!one || !display.displayName || strcmp(display.displayName, "TV"))
      give_up("the TV was not lent");
   one = 1;
   check(vkGetDisplayModePropertiesKHR(gpu, display.display, &one, &mode), "the TV has no mode");
   VkDisplaySurfaceCreateInfoKHR info = {
      .sType = VK_STRUCTURE_TYPE_DISPLAY_SURFACE_CREATE_INFO_KHR,
      .displayMode = mode.displayMode, .transform = VK_SURFACE_TRANSFORM_IDENTITY_BIT_KHR,
      .alphaMode = VK_DISPLAY_PLANE_ALPHA_OPAQUE_BIT_KHR,
      .imageExtent = mode.parameters.visibleRegion };
   check(vkCreateDisplayPlaneSurfaceKHR(instance, &info, NULL, &surface),
         "the TV cannot show pictures");
}

static void open_vulkan(void)
{
   const char *window[] = { VK_KHR_SURFACE_EXTENSION_NAME, desktop.display
                               ? VK_KHR_WAYLAND_SURFACE_EXTENSION_NAME
                               : VK_KHR_DISPLAY_EXTENSION_NAME };
   VkApplicationInfo application = { .sType = VK_STRUCTURE_TYPE_APPLICATION_INFO,
      .pApplicationName = "tubeplay", .apiVersion = VK_API_VERSION_1_3 };
   VkInstanceCreateInfo info = { .sType = VK_STRUCTURE_TYPE_INSTANCE_CREATE_INFO,
      .pApplicationInfo = &application, .enabledExtensionCount = 2,
      .ppEnabledExtensionNames = window };
   check(vkCreateInstance(&info, NULL, &instance), "Vulkan does not start");
   uint32_t count = 1;
   check(vkEnumeratePhysicalDevices(instance, &count, &gpu), "there is no graphics card");
   if (!count)
      give_up("there is no graphics card");
   make_surface();

   VkQueueFamilyProperties families[16];
   count = 16;
   vkGetPhysicalDeviceQueueFamilyProperties(gpu, &count, families);
   for (family = 0; family < count; family++)
   {
      VkBool32 shows = VK_FALSE;
      vkGetPhysicalDeviceSurfaceSupportKHR(gpu, family, surface, &shows);
      if (shows && (families[family].queueFlags & VK_QUEUE_GRAPHICS_BIT))
         break;
   }
   if (family == count)
      give_up("the graphics card cannot draw on the TV");
   float first = 1.0f;
   VkDeviceQueueCreateInfo one = { .sType = VK_STRUCTURE_TYPE_DEVICE_QUEUE_CREATE_INFO,
      .queueFamilyIndex = family, .queueCount = 1, .pQueuePriorities = &first };
   VkPhysicalDeviceVulkan13Features newer = {
      .sType = VK_STRUCTURE_TYPE_PHYSICAL_DEVICE_VULKAN_1_3_FEATURES,
      .dynamicRendering = VK_TRUE };
   const char *extensions[] = { VK_KHR_SWAPCHAIN_EXTENSION_NAME,
                                VK_KHR_EXTERNAL_MEMORY_FD_EXTENSION_NAME };
   VkDeviceCreateInfo made = { .sType = VK_STRUCTURE_TYPE_DEVICE_CREATE_INFO, .pNext = &newer,
      .queueCreateInfoCount = 1, .pQueueCreateInfos = &one, .enabledExtensionCount = 2,
      .ppEnabledExtensionNames = extensions };
   check(vkCreateDevice(gpu, &made, NULL, &device), "the graphics card does not start");
   vkGetDeviceQueue(device, family, 0, &queue);
}

static void open_swapchain(void)
{
   VkSurfaceCapabilitiesKHR able;
   check(vkGetPhysicalDeviceSurfaceCapabilitiesKHR(gpu, surface, &able), "the TV is gone");
   tv_size = able.currentExtent;
   if (tv_size.width == UINT32_MAX) /* A Wayland window takes the size of its pictures. */
      tv_size = (VkExtent2D){ (uint32_t)desktop.width, (uint32_t)desktop.height };
   VkSurfaceFormatKHR known[64];
   uint32_t count = 64;
   vkGetPhysicalDeviceSurfaceFormatsKHR(gpu, surface, &count, known);
   tv_format = VK_FORMAT_UNDEFINED;
   for (uint32_t i = 0; i < count && !tv_format; i++)
      if (known[i].format == VK_FORMAT_B8G8R8A8_UNORM
          || known[i].format == VK_FORMAT_R8G8B8A8_UNORM)
         tv_format = known[i].format;
   if (!tv_format)
      give_up("the TV takes no pictures that tubeplay can draw");
   VkPresentModeKHR mode = VK_PRESENT_MODE_FIFO_KHR, modes[16];
   if (getenv("TUBEPLAY_SIMULATED") && desktop.display)
   {
      /* The simulated TV has no refresh to wait for. See tools/simtv.py. */
      period_ns = 1e9 / 59.94;
      count = 16;
      vkGetPhysicalDeviceSurfacePresentModesKHR(gpu, surface, &count, modes);
      for (uint32_t i = 0; i < count; i++)
         if (modes[i] == VK_PRESENT_MODE_MAILBOX_KHR)
            mode = modes[i];
   }
   VkSwapchainCreateInfoKHR info = { .sType = VK_STRUCTURE_TYPE_SWAPCHAIN_CREATE_INFO_KHR,
      .surface = surface, .minImageCount = able.minImageCount < 2 ? 2 : able.minImageCount,
      .imageFormat = tv_format, .imageColorSpace = VK_COLOR_SPACE_SRGB_NONLINEAR_KHR,
      .imageExtent = tv_size, .imageArrayLayers = 1,
      .imageUsage = VK_IMAGE_USAGE_COLOR_ATTACHMENT_BIT | VK_IMAGE_USAGE_TRANSFER_SRC_BIT,
      .preTransform = VK_SURFACE_TRANSFORM_IDENTITY_BIT_KHR,
      .compositeAlpha = VK_COMPOSITE_ALPHA_OPAQUE_BIT_KHR, .presentMode = mode,
      .clipped = VK_TRUE };
   check(vkCreateSwapchainKHR(device, &info, NULL, &swapchain), "the TV takes no pictures");
   tv_count = MAX_TV_IMAGES;
   if (vkGetSwapchainImagesKHR(device, swapchain, &tv_count, tv_images) != VK_SUCCESS)
      give_up("the TV has no pictures, or too many"); /* Too many is no error for Vulkan. */
   VkSemaphoreCreateInfo signal = { .sType = VK_STRUCTURE_TYPE_SEMAPHORE_CREATE_INFO };
   for (uint32_t i = 0; i < tv_count; i++)
   {
      VkImageViewCreateInfo view = { .sType = VK_STRUCTURE_TYPE_IMAGE_VIEW_CREATE_INFO,
         .image = tv_images[i], .viewType = VK_IMAGE_VIEW_TYPE_2D, .format = tv_format,
         .subresourceRange = { VK_IMAGE_ASPECT_COLOR_BIT, 0, 1, 0, 1 } };
      check(vkCreateImageView(device, &view, NULL, &tv_views[i]), "no memory for the TV");
      check(vkCreateSemaphore(device, &signal, NULL, &drawn[i]), "no memory for the TV");
   }
   if (!area.w)
      area = (struct area){ 0, 0, (int32_t)tv_size.width, (int32_t)tv_size.height };
}

static VkShaderModule shader(const uint32_t *code, size_t size)
{
   VkShaderModule module;
   VkShaderModuleCreateInfo info = { .sType = VK_STRUCTURE_TYPE_SHADER_MODULE_CREATE_INFO,
      .codeSize = size, .pCode = code };
   check(vkCreateShaderModule(device, &info, NULL, &module), "the shader does not load");
   return module;
}

static void open_pipeline(void)
{
   VkSamplerCreateInfo nearest = { .sType = VK_STRUCTURE_TYPE_SAMPLER_CREATE_INFO };
   check(vkCreateSampler(device, &nearest, NULL, &sampler), "the shader does not load");
   VkDescriptorSetLayoutBinding binding = { .descriptorCount = 1,
      .descriptorType = VK_DESCRIPTOR_TYPE_COMBINED_IMAGE_SAMPLER,
      .stageFlags = VK_SHADER_STAGE_FRAGMENT_BIT };
   VkDescriptorSetLayoutCreateInfo layout = {
      .sType = VK_STRUCTURE_TYPE_DESCRIPTOR_SET_LAYOUT_CREATE_INFO, .bindingCount = 1,
      .pBindings = &binding };
   check(vkCreateDescriptorSetLayout(device, &layout, NULL, &set_layout), "no memory");
   VkPushConstantRange push = { VK_SHADER_STAGE_FRAGMENT_BIT, 0, 6 * sizeof(float) };
   VkPipelineLayoutCreateInfo whole = { .sType = VK_STRUCTURE_TYPE_PIPELINE_LAYOUT_CREATE_INFO,
      .setLayoutCount = 1, .pSetLayouts = &set_layout, .pushConstantRangeCount = 1,
      .pPushConstantRanges = &push };
   check(vkCreatePipelineLayout(device, &whole, NULL, &pipeline_layout), "no memory");

   VkPipelineShaderStageCreateInfo stages[] = {
      { .sType = VK_STRUCTURE_TYPE_PIPELINE_SHADER_STAGE_CREATE_INFO,
        .stage = VK_SHADER_STAGE_VERTEX_BIT, .pName = "main",
        .module = shader(tvstage_vert, sizeof(tvstage_vert)) },
      { .sType = VK_STRUCTURE_TYPE_PIPELINE_SHADER_STAGE_CREATE_INFO,
        .stage = VK_SHADER_STAGE_FRAGMENT_BIT, .pName = "main",
        .module = shader(tvstage_frag, sizeof(tvstage_frag)) },
   };
   VkPipelineVertexInputStateCreateInfo vertices = {
      .sType = VK_STRUCTURE_TYPE_PIPELINE_VERTEX_INPUT_STATE_CREATE_INFO };
   VkPipelineInputAssemblyStateCreateInfo triangles = {
      .sType = VK_STRUCTURE_TYPE_PIPELINE_INPUT_ASSEMBLY_STATE_CREATE_INFO,
      .topology = VK_PRIMITIVE_TOPOLOGY_TRIANGLE_LIST };
   VkViewport everything = { 0, 0, (float)tv_size.width, (float)tv_size.height, 0, 1 };
   VkRect2D uncut = { .extent = tv_size };
   VkPipelineViewportStateCreateInfo view = {
      .sType = VK_STRUCTURE_TYPE_PIPELINE_VIEWPORT_STATE_CREATE_INFO, .viewportCount = 1,
      .pViewports = &everything, .scissorCount = 1, .pScissors = &uncut };
   VkPipelineRasterizationStateCreateInfo raster = {
      .sType = VK_STRUCTURE_TYPE_PIPELINE_RASTERIZATION_STATE_CREATE_INFO, .lineWidth = 1 };
   VkPipelineMultisampleStateCreateInfo samples = {
      .sType = VK_STRUCTURE_TYPE_PIPELINE_MULTISAMPLE_STATE_CREATE_INFO,
      .rasterizationSamples = VK_SAMPLE_COUNT_1_BIT };
   VkPipelineColorBlendAttachmentState plain = { .colorWriteMask = 0xf };
   VkPipelineColorBlendStateCreateInfo blend = {
      .sType = VK_STRUCTURE_TYPE_PIPELINE_COLOR_BLEND_STATE_CREATE_INFO, .attachmentCount = 1,
      .pAttachments = &plain };
   VkPipelineRenderingCreateInfo target = {
      .sType = VK_STRUCTURE_TYPE_PIPELINE_RENDERING_CREATE_INFO, .colorAttachmentCount = 1,
      .pColorAttachmentFormats = &tv_format };
   VkGraphicsPipelineCreateInfo info = { .sType = VK_STRUCTURE_TYPE_GRAPHICS_PIPELINE_CREATE_INFO,
      .pNext = &target, .stageCount = 2, .pStages = stages, .pVertexInputState = &vertices,
      .pInputAssemblyState = &triangles, .pViewportState = &view, .pRasterizationState = &raster,
      .pMultisampleState = &samples, .pColorBlendState = &blend, .layout = pipeline_layout };
   check(vkCreateGraphicsPipelines(device, VK_NULL_HANDLE, 1, &info, NULL, &pipeline),
         "the shader does not load");
   for (int i = 0; i < 2; i++)
      vkDestroyShaderModule(device, stages[i].module, NULL);

   VkCommandPoolCreateInfo pools = { .sType = VK_STRUCTURE_TYPE_COMMAND_POOL_CREATE_INFO,
      .flags = VK_COMMAND_POOL_CREATE_RESET_COMMAND_BUFFER_BIT, .queueFamilyIndex = family };
   check(vkCreateCommandPool(device, &pools, NULL, &pool), "no memory");
   VkCommandBufferAllocateInfo one = { .sType = VK_STRUCTURE_TYPE_COMMAND_BUFFER_ALLOCATE_INFO,
      .commandPool = pool, .commandBufferCount = 1 };
   check(vkAllocateCommandBuffers(device, &one, &commands), "no memory");
   VkFenceCreateInfo fence = { .sType = VK_STRUCTURE_TYPE_FENCE_CREATE_INFO };
   check(vkCreateFence(device, &fence, NULL, &taken), "no memory");
   check(vkCreateFence(device, &fence, NULL, &done), "no memory");
}

/* --- The game's pictures ---------------------------------------------------- */

static struct
{
   uint32_t number, count, width, height;
   bool local; /* True when filled directly from Xvfb instead of tvframes.so. */
   VkImage images[STAGE_IMAGES];
   VkDeviceMemory memory[STAGE_IMAGES];
   VkImageView views[STAGE_IMAGES];
   VkDescriptorSet sets[STAGE_IMAGES];
   uint32_t shown; /* The one on the TV. It is kept, to draw it again under the menu. */
} chain = { .shown = NO_IMAGE };

static void forget_chain(void)
{
   vkDeviceWaitIdle(device);
   for (uint32_t i = 0; i < chain.count; i++)
   {
      vkDestroyImageView(device, chain.views[i], NULL);
      vkDestroyImage(device, chain.images[i], NULL);
      vkFreeMemory(device, chain.memory[i], NULL);
   }
   if (set_pool)
      vkDestroyDescriptorPool(device, set_pool, NULL);
   set_pool = VK_NULL_HANDLE;
   memset(&chain, 0, sizeof(chain));
   chain.shown = NO_IMAGE;
}

/* Open one of the game's pictures. Vulkan takes the file over when that works. */
static bool open_picture(const struct stage_message *told, uint32_t index, int file)
{
   VkExternalMemoryImageCreateInfo external = {
      .sType = VK_STRUCTURE_TYPE_EXTERNAL_MEMORY_IMAGE_CREATE_INFO,
      .handleTypes = VK_EXTERNAL_MEMORY_HANDLE_TYPE_OPAQUE_FD_BIT };
   /* The same words as in native/stage/tvframes.c, or the memory would be read wrongly. */
   VkImageCreateInfo image = { .sType = VK_STRUCTURE_TYPE_IMAGE_CREATE_INFO, .pNext = &external,
      .flags = VK_IMAGE_CREATE_MUTABLE_FORMAT_BIT, .imageType = VK_IMAGE_TYPE_2D,
      .format = (VkFormat)told->format, .extent = { told->width, told->height, 1 },
      .mipLevels = 1, .arrayLayers = 1, .samples = VK_SAMPLE_COUNT_1_BIT,
      .tiling = VK_IMAGE_TILING_OPTIMAL, .usage = told->usage };
   if (vkCreateImage(device, &image, NULL, &chain.images[index]))
      return false;
   VkMemoryRequirements needs;
   VkPhysicalDeviceMemoryProperties memory;
   vkGetImageMemoryRequirements(device, chain.images[index], &needs);
   vkGetPhysicalDeviceMemoryProperties(gpu, &memory);
   uint32_t type = 0;
   while (type < memory.memoryTypeCount
          && !((needs.memoryTypeBits >> type & 1)
               && (memory.memoryTypes[type].propertyFlags & VK_MEMORY_PROPERTY_DEVICE_LOCAL_BIT)))
      type++;
   if (type == memory.memoryTypeCount || needs.size != told->size)
      return false;
   VkMemoryDedicatedAllocateInfo dedicated = {
      .sType = VK_STRUCTURE_TYPE_MEMORY_DEDICATED_ALLOCATE_INFO, .image = chain.images[index] };
   VkImportMemoryFdInfoKHR import = { .sType = VK_STRUCTURE_TYPE_IMPORT_MEMORY_FD_INFO_KHR,
      .pNext = &dedicated, .handleType = VK_EXTERNAL_MEMORY_HANDLE_TYPE_OPAQUE_FD_BIT,
      .fd = fcntl(file, F_DUPFD_CLOEXEC, 0) };
   VkMemoryAllocateInfo allocate = { .sType = VK_STRUCTURE_TYPE_MEMORY_ALLOCATE_INFO,
      .pNext = &import, .allocationSize = needs.size, .memoryTypeIndex = type };
   if (vkAllocateMemory(device, &allocate, NULL, &chain.memory[index]))
   {
      close(import.fd);
      return false;
   }
   if (vkBindImageMemory(device, chain.images[index], chain.memory[index], 0))
      return false;
   /* The numbers as they are: the shader knows that they are a signal. */
   bool blue_first = told->format == VK_FORMAT_B8G8R8A8_SRGB
                     || told->format == VK_FORMAT_B8G8R8A8_UNORM;
   VkImageViewCreateInfo view = { .sType = VK_STRUCTURE_TYPE_IMAGE_VIEW_CREATE_INFO,
      .image = chain.images[index], .viewType = VK_IMAGE_VIEW_TYPE_2D,
      .format = blue_first ? VK_FORMAT_B8G8R8A8_UNORM : VK_FORMAT_R8G8B8A8_UNORM,
      .subresourceRange = { VK_IMAGE_ASPECT_COLOR_BIT, 0, 1, 0, 1 } };
   VkDescriptorSetAllocateInfo set = { .sType = VK_STRUCTURE_TYPE_DESCRIPTOR_SET_ALLOCATE_INFO,
      .descriptorPool = set_pool, .descriptorSetCount = 1, .pSetLayouts = &set_layout };
   if (vkCreateImageView(device, &view, NULL, &chain.views[index])
       || vkAllocateDescriptorSets(device, &set, &chain.sets[index]))
      return false;
   VkDescriptorImageInfo picture = { sampler, chain.views[index],
                                     VK_IMAGE_LAYOUT_SHADER_READ_ONLY_OPTIMAL };
   VkWriteDescriptorSet write = { .sType = VK_STRUCTURE_TYPE_WRITE_DESCRIPTOR_SET,
      .dstSet = chain.sets[index], .descriptorCount = 1,
      .descriptorType = VK_DESCRIPTOR_TYPE_COMBINED_IMAGE_SAMPLER, .pImageInfo = &picture };
   vkUpdateDescriptorSets(device, 1, &write, 0, NULL);
   return true;
}

static bool open_chain(const struct stage_message *told, const int *files, uint32_t count)
{
   forget_chain();
   /* The formats that native/stage/tvframes.c offers to a game. */
   bool known = told->format == VK_FORMAT_B8G8R8A8_UNORM || told->format == VK_FORMAT_B8G8R8A8_SRGB
                || told->format == VK_FORMAT_R8G8B8A8_UNORM
                || told->format == VK_FORMAT_R8G8B8A8_SRGB;
   if (!known || !count || count != told->count || count > STAGE_IMAGES || !told->width
       || !told->height)
      return false;
   VkDescriptorPoolSize sizes = { VK_DESCRIPTOR_TYPE_COMBINED_IMAGE_SAMPLER, count };
   VkDescriptorPoolCreateInfo pools = { .sType = VK_STRUCTURE_TYPE_DESCRIPTOR_POOL_CREATE_INFO,
      .maxSets = count, .poolSizeCount = 1, .pPoolSizes = &sizes };
   if (vkCreateDescriptorPool(device, &pools, NULL, &set_pool))
      return false;
   chain.count = count;
   chain.number = told->chain;
   chain.width = told->width;
   chain.height = told->height;
   for (uint32_t i = 0; i < count; i++)
      if (!open_picture(told, i, files[i]))
         return false;
   news("pictures of %ux%u, %u in turn, format %u", chain.width, chain.height, count,
        told->format);
   return true;
}

/* --- Drawing ---------------------------------------------------------------- */

static void turn_image(VkImage image, VkImageLayout from, VkImageLayout to, VkAccessFlags before,
                       VkAccessFlags after, VkPipelineStageFlags first, VkPipelineStageFlags then,
                       uint32_t giver, uint32_t taker)
{
   VkImageMemoryBarrier barrier = { .sType = VK_STRUCTURE_TYPE_IMAGE_MEMORY_BARRIER,
      .srcAccessMask = before, .dstAccessMask = after, .oldLayout = from, .newLayout = to,
      .srcQueueFamilyIndex = giver, .dstQueueFamilyIndex = taker, .image = image,
      .subresourceRange = { VK_IMAGE_ASPECT_COLOR_BIT, 0, 1, 0, 1 } };
   vkCmdPipelineBarrier(commands, first, then, 0, 0, NULL, 0, NULL, 1, &barrier);
}

/* Between the game's process and this one. */
#define OUTSIDE VK_QUEUE_FAMILY_EXTERNAL
#define SAME VK_QUEUE_FAMILY_IGNORED

/* Record how the TV's picture `into` is drawn from the game's picture, or black. */
static void draw(VkImage into, VkImageView view, uint32_t from, VkImageLayout after)
{
   VkImage source = from == NO_IMAGE ? VK_NULL_HANDLE : chain.images[from];
   if (source && !chain.local)
      turn_image(source, VK_IMAGE_LAYOUT_PRESENT_SRC_KHR, VK_IMAGE_LAYOUT_SHADER_READ_ONLY_OPTIMAL,
                 0, VK_ACCESS_SHADER_READ_BIT, VK_PIPELINE_STAGE_TOP_OF_PIPE_BIT,
                 VK_PIPELINE_STAGE_FRAGMENT_SHADER_BIT, OUTSIDE, family);
   turn_image(into, VK_IMAGE_LAYOUT_UNDEFINED, VK_IMAGE_LAYOUT_COLOR_ATTACHMENT_OPTIMAL, 0,
              VK_ACCESS_COLOR_ATTACHMENT_WRITE_BIT, VK_PIPELINE_STAGE_COLOR_ATTACHMENT_OUTPUT_BIT,
              VK_PIPELINE_STAGE_COLOR_ATTACHMENT_OUTPUT_BIT, SAME, SAME);
   VkRenderingAttachmentInfo target = { .sType = VK_STRUCTURE_TYPE_RENDERING_ATTACHMENT_INFO,
      .imageView = view, .imageLayout = VK_IMAGE_LAYOUT_COLOR_ATTACHMENT_OPTIMAL,
      .loadOp = VK_ATTACHMENT_LOAD_OP_CLEAR, .storeOp = VK_ATTACHMENT_STORE_OP_STORE,
      .clearValue.color.float32 = { 0, 0, 0, 1 } };
   VkRenderingInfo rendering = { .sType = VK_STRUCTURE_TYPE_RENDERING_INFO,
      .renderArea = { .extent = tv_size }, .layerCount = 1, .colorAttachmentCount = 1,
      .pColorAttachments = &target };
   vkCmdBeginRendering(commands, &rendering);
   if (source)
   {
      float push[] = { (float)area.x, (float)area.y, (float)area.w, (float)area.h,
                       (float)chain.width, (float)chain.height };
      vkCmdBindPipeline(commands, VK_PIPELINE_BIND_POINT_GRAPHICS, pipeline);
      vkCmdBindDescriptorSets(commands, VK_PIPELINE_BIND_POINT_GRAPHICS, pipeline_layout, 0, 1,
                              &chain.sets[from], 0, NULL);
      vkCmdPushConstants(commands, pipeline_layout, VK_SHADER_STAGE_FRAGMENT_BIT, 0, sizeof(push),
                         push);
      vkCmdDraw(commands, 3, 1, 0, 0);
   }
   vkCmdEndRendering(commands);
   turn_image(into, VK_IMAGE_LAYOUT_COLOR_ATTACHMENT_OPTIMAL, after,
              VK_ACCESS_COLOR_ATTACHMENT_WRITE_BIT, VK_ACCESS_TRANSFER_READ_BIT,
              VK_PIPELINE_STAGE_COLOR_ATTACHMENT_OUTPUT_BIT, VK_PIPELINE_STAGE_TRANSFER_BIT, SAME,
              SAME);
   if (source && !chain.local)
      turn_image(source, VK_IMAGE_LAYOUT_SHADER_READ_ONLY_OPTIMAL, VK_IMAGE_LAYOUT_PRESENT_SRC_KHR,
                 VK_ACCESS_SHADER_READ_BIT, 0, VK_PIPELINE_STAGE_FRAGMENT_SHADER_BIT,
                 VK_PIPELINE_STAGE_BOTTOM_OF_PIPE_BIT, family, OUTSIDE);
}

static void begin(void)
{
   VkCommandBufferBeginInfo info = { .sType = VK_STRUCTURE_TYPE_COMMAND_BUFFER_BEGIN_INFO,
      .flags = VK_COMMAND_BUFFER_USAGE_ONE_TIME_SUBMIT_BIT };
   vkResetCommandBuffer(commands, 0);
   vkBeginCommandBuffer(commands, &info);
}

/* Run what was recorded, and wait for it. */
static void finish(VkSemaphore signal)
{
   vkEndCommandBuffer(commands);
   VkSubmitInfo submit = { .sType = VK_STRUCTURE_TYPE_SUBMIT_INFO, .commandBufferCount = 1,
      .pCommandBuffers = &commands, .signalSemaphoreCount = signal ? 1 : 0,
      .pSignalSemaphores = &signal };
   check(vkQueueSubmit(queue, 1, &submit, done), "the graphics card stopped");
   check(vkWaitForFences(device, 1, &done, VK_TRUE, UINT64_MAX), "the graphics card stopped");
   vkResetFences(device, 1, &done);
}

/* Get the TV's next picture. On a borrowed TV this returns when it is time to
 * work on it: native/display/tvlease.c waits for the last one, and then a little more. */
static void take_tv_image(void)
{
   static int64_t due;
   check(vkAcquireNextImageKHR(device, swapchain, UINT64_MAX, VK_NULL_HANDLE, taken, &next_image),
         "the TV took no more pictures");
   check(vkWaitForFences(device, 1, &taken, VK_TRUE, UINT64_MAX), "the graphics card stopped");
   vkResetFences(device, 1, &taken);
   if (!period_ns)
      return;
   int64_t now = now_ns();
   due = due + (int64_t)period_ns > now ? due + (int64_t)period_ns : now;
   struct timespec until = { due / 1000000000, due % 1000000000 };
   while (clock_nanosleep(CLOCK_MONOTONIC, TIMER_ABSTIME, &until, NULL) == EINTR)
      ;
}

/* Show the game's picture `from` on the TV, or black, and get ready for the next. */
static void show(uint32_t from)
{
   uint32_t image = next_image;
   int64_t draw_began = now_ns();
   begin();
   draw(tv_images[image], tv_views[image], from, VK_IMAGE_LAYOUT_PRESENT_SRC_KHR);
   finish(drawn[image]);
   last_draw_ns = now_ns() - draw_began;
   VkPresentInfoKHR info = { .sType = VK_STRUCTURE_TYPE_PRESENT_INFO_KHR, .waitSemaphoreCount = 1,
      .pWaitSemaphores = &drawn[image], .swapchainCount = 1, .pSwapchains = &swapchain,
      .pImageIndices = &image };
   check(vkQueuePresentKHR(queue, &info), "the TV took no more pictures");
   take_tv_image();
}

/* Write what the TV shows into a file, for a check without a TV. */
/* Only for tools/recomp_check.py: a failure ends the game. */
static void write_shot(const char *path)
{
   VkImageCreateInfo image = { .sType = VK_STRUCTURE_TYPE_IMAGE_CREATE_INFO,
      .imageType = VK_IMAGE_TYPE_2D, .format = tv_format, .extent = { tv_size.width, tv_size.height, 1 },
      .mipLevels = 1, .arrayLayers = 1, .samples = VK_SAMPLE_COUNT_1_BIT,
      .usage = VK_IMAGE_USAGE_COLOR_ATTACHMENT_BIT | VK_IMAGE_USAGE_TRANSFER_SRC_BIT };
   VkBufferCreateInfo bytes = { .sType = VK_STRUCTURE_TYPE_BUFFER_CREATE_INFO,
      .size = (VkDeviceSize)tv_size.width * tv_size.height * 4,
      .usage = VK_BUFFER_USAGE_TRANSFER_DST_BIT };
   VkImage copy;
   VkBuffer buffer;
   check(vkCreateImage(device, &image, NULL, &copy), "no memory for a copy");
   check(vkCreateBuffer(device, &bytes, NULL, &buffer), "no memory for a copy");
   VkMemoryRequirements needs[2];
   VkDeviceMemory memory[2];
   VkPhysicalDeviceMemoryProperties kinds;
   vkGetImageMemoryRequirements(device, copy, &needs[0]);
   vkGetBufferMemoryRequirements(device, buffer, &needs[1]);
   vkGetPhysicalDeviceMemoryProperties(gpu, &kinds);
   const VkMemoryPropertyFlags wanted[] = { VK_MEMORY_PROPERTY_DEVICE_LOCAL_BIT,
      VK_MEMORY_PROPERTY_HOST_VISIBLE_BIT | VK_MEMORY_PROPERTY_HOST_COHERENT_BIT };
   for (int i = 0; i < 2; i++)
   {
      uint32_t type = 0;
      while (type < kinds.memoryTypeCount
             && !((needs[i].memoryTypeBits >> type & 1)
                  && (kinds.memoryTypes[type].propertyFlags & wanted[i]) == wanted[i]))
         type++;
      VkMemoryAllocateInfo allocate = { .sType = VK_STRUCTURE_TYPE_MEMORY_ALLOCATE_INFO,
         .allocationSize = needs[i].size, .memoryTypeIndex = type };
      check(vkAllocateMemory(device, &allocate, NULL, &memory[i]), "no memory for a copy");
   }
   vkBindImageMemory(device, copy, memory[0], 0);
   vkBindBufferMemory(device, buffer, memory[1], 0);
   VkImageView view;
   VkImageViewCreateInfo views = { .sType = VK_STRUCTURE_TYPE_IMAGE_VIEW_CREATE_INFO, .image = copy,
      .viewType = VK_IMAGE_VIEW_TYPE_2D, .format = tv_format,
      .subresourceRange = { VK_IMAGE_ASPECT_COLOR_BIT, 0, 1, 0, 1 } };
   check(vkCreateImageView(device, &views, NULL, &view), "no memory for a copy");
   begin();
   draw(copy, view, chain.shown, VK_IMAGE_LAYOUT_TRANSFER_SRC_OPTIMAL);
   VkBufferImageCopy all = { .imageSubresource = { VK_IMAGE_ASPECT_COLOR_BIT, 0, 0, 1 },
                             .imageExtent = { tv_size.width, tv_size.height, 1 } };
   vkCmdCopyImageToBuffer(commands, copy, VK_IMAGE_LAYOUT_TRANSFER_SRC_OPTIMAL, buffer, 1, &all);
   finish(VK_NULL_HANDLE);
   const uint8_t *pixels;
   check(vkMapMemory(device, memory[1], 0, VK_WHOLE_SIZE, 0, (void **)&pixels), "no memory");
   FILE *file = fopen(path, "wbe");
   if (file)
   {
      int red = tv_format == VK_FORMAT_B8G8R8A8_UNORM ? 2 : 0;
      fprintf(file, "P6\n%u %u\n255\n", tv_size.width, tv_size.height);
      for (size_t i = 0; i < (size_t)tv_size.width * tv_size.height; i++)
      {
         const uint8_t rgb[] = { pixels[4 * i + red], pixels[4 * i + 1], pixels[4 * i + 2 - red] };
         fwrite(rgb, 3, 1, file);
      }
      fclose(file);
   }
   news(file ? "wrote %s" : "could not write %s", path);
   vkDestroyImageView(device, view, NULL);
   vkDestroyImage(device, copy, NULL);
   vkDestroyBuffer(device, buffer, NULL);
   vkFreeMemory(device, memory[0], NULL);
   vkFreeMemory(device, memory[1], NULL);
}

/* --- The in-game menu ------------------------------------------------------- */

/* Shared header from native/display/tvoverlay.h, which draws the menu when
 * this program shows a picture. Here it only matters whether one is needed. */
static const struct overlay_header *overlay;

static void open_overlay(void)
{
   const char *path = getenv("TUBEPLAY_OVERLAY");
   int file = path ? open(path, O_RDONLY | O_CLOEXEC) : -1;
   if (file < 0)
      return;
   struct stat info;
   if (fstat(file, &info) || !S_ISREG(info.st_mode) || (size_t)info.st_size < sizeof(*overlay))
   {
      close(file);
      return;
   }
   void *shared = mmap(NULL, sizeof(*overlay), PROT_READ, MAP_SHARED, file, 0);
   close(file);
   if (shared == MAP_FAILED)
      return;
   const struct overlay_header *header = shared;
   if (__atomic_load_n(&header->magic, __ATOMIC_ACQUIRE) != OVERLAY_MAGIC)
   {
      munmap(shared, sizeof(*overlay));
      return;
   }
   overlay = header;
}

/* Return whether the menu stands over a game that is stopped. The TV is then drawn at
 * each refresh, though nothing changes. native/display/tvlease.c measures how long a picture
 * takes, and would take the time between two presses of a button for work. After the
 * menu it would then hold the game back less, which costs input lag. */
static bool in_menu(void)
{
   return paused && overlay && __atomic_load_n(&overlay->visible, __ATOMIC_ACQUIRE);
}

/* Return whether the TV has to be drawn although the game has nothing new. */
static bool menu_waits(void)
{
   static uint32_t was_visible, was_generation;
   if (!overlay)
      return false;
   uint32_t visible = __atomic_load_n(&overlay->visible, __ATOMIC_ACQUIRE);
   uint32_t generation = __atomic_load_n(&overlay->generation, __ATOMIC_ACQUIRE);
   /* tubeplay asks for a copy of the picture only for the menu. */
   bool copy = paused && __atomic_load_n(&overlay->capture_req, __ATOMIC_ACQUIRE)
                            != __atomic_load_n(&overlay->capture_gen, __ATOMIC_ACQUIRE);
   bool waits = in_menu() || copy || visible != was_visible
                || (visible && generation != was_generation);
   was_visible = visible;
   was_generation = generation;
   return waits;
}

/* --- The private screen ----------------------------------------------------- */

static pid_t server = -1;
static Display *x;
static Window root;
static Atom wm_protocols, wm_delete, net_state, net_fullscreen, net_active;
static Window game_window;
static int64_t window_since;

/* Direct Xvfb capture for games that do not present through 64-bit Vulkan
 * (SDL 1.2 / X11 software renderers, or 32-bit OpenGL games such as AM2R). */
enum capture_mode { CAPTURE_VULKAN = 0, CAPTURE_X11, CAPTURE_AUTO };
static enum capture_mode capture_mode = CAPTURE_VULKAN;
#define AUTO_CAPTURE_MS 1500

static struct
{
   bool active;
   bool failed;
   bool shm;
   XShmSegmentInfo segment;
   XImage *image;
   VkBuffer buffer;
   VkDeviceMemory memory;
   uint8_t *pixels;
   size_t bytes;
} xcap;

static void close_x11_capture(void)
{
   if (!xcap.active)
      return;
   vkDeviceWaitIdle(device);
   if (xcap.image)
   {
      if (xcap.shm && x)
         XShmDetach(x, &xcap.segment);
      XDestroyImage(xcap.image);
      if (xcap.shm && xcap.segment.shmaddr && xcap.segment.shmaddr != (char *)-1)
         shmdt(xcap.segment.shmaddr);
   }
   if (xcap.pixels)
      vkUnmapMemory(device, xcap.memory);
   if (xcap.buffer)
      vkDestroyBuffer(device, xcap.buffer, NULL);
   if (xcap.memory)
      vkFreeMemory(device, xcap.memory, NULL);
   memset(&xcap, 0, sizeof(xcap));
}

static bool open_x11_capture(void)
{
   if (xcap.active || xcap.failed || !x)
      return xcap.active;
   forget_chain();
   VkPhysicalDeviceMemoryProperties kinds;
   vkGetPhysicalDeviceMemoryProperties(gpu, &kinds);

   VkImageCreateInfo img = { .sType = VK_STRUCTURE_TYPE_IMAGE_CREATE_INFO,
      .imageType = VK_IMAGE_TYPE_2D, .format = VK_FORMAT_B8G8R8A8_UNORM,
      .extent = { screen_w, screen_h, 1 }, .mipLevels = 1, .arrayLayers = 1,
      .samples = VK_SAMPLE_COUNT_1_BIT, .tiling = VK_IMAGE_TILING_OPTIMAL,
      .usage = VK_IMAGE_USAGE_TRANSFER_DST_BIT | VK_IMAGE_USAGE_SAMPLED_BIT };
   if (vkCreateImage(device, &img, NULL, &chain.images[0]))
   {
      xcap.failed = true;
      return false;
   }
   VkMemoryRequirements img_req;
   vkGetImageMemoryRequirements(device, chain.images[0], &img_req);
   uint32_t img_type = 0;
   while (img_type < kinds.memoryTypeCount
          && !((img_req.memoryTypeBits >> img_type & 1)
               && (kinds.memoryTypes[img_type].propertyFlags & VK_MEMORY_PROPERTY_DEVICE_LOCAL_BIT)))
      img_type++;
   if (img_type == kinds.memoryTypeCount)
   {
      vkDestroyImage(device, chain.images[0], NULL);
      chain.images[0] = VK_NULL_HANDLE;
      xcap.failed = true;
      return false;
   }
   VkMemoryAllocateInfo img_alloc = { .sType = VK_STRUCTURE_TYPE_MEMORY_ALLOCATE_INFO,
      .allocationSize = img_req.size, .memoryTypeIndex = img_type };
   if (vkAllocateMemory(device, &img_alloc, NULL, &chain.memory[0])
       || vkBindImageMemory(device, chain.images[0], chain.memory[0], 0))
   {
      chain.count = 1;
      forget_chain();
      xcap.failed = true;
      return false;
   }
   VkDescriptorPoolSize pool_size = { VK_DESCRIPTOR_TYPE_COMBINED_IMAGE_SAMPLER, 1 };
   VkDescriptorPoolCreateInfo pool_info = { .sType = VK_STRUCTURE_TYPE_DESCRIPTOR_POOL_CREATE_INFO,
      .maxSets = 1, .poolSizeCount = 1, .pPoolSizes = &pool_size };
   VkImageViewCreateInfo view_info = { .sType = VK_STRUCTURE_TYPE_IMAGE_VIEW_CREATE_INFO,
      .image = chain.images[0], .viewType = VK_IMAGE_VIEW_TYPE_2D,
      .format = VK_FORMAT_B8G8R8A8_UNORM,
      .subresourceRange = { VK_IMAGE_ASPECT_COLOR_BIT, 0, 1, 0, 1 } };
   chain.count = 1;
   chain.local = true;
   chain.width = screen_w;
   chain.height = screen_h;
   if (vkCreateDescriptorPool(device, &pool_info, NULL, &set_pool)
       || vkCreateImageView(device, &view_info, NULL, &chain.views[0]))
   {
      forget_chain();
      xcap.failed = true;
      return false;
   }
   VkDescriptorSetAllocateInfo set_info = { .sType = VK_STRUCTURE_TYPE_DESCRIPTOR_SET_ALLOCATE_INFO,
      .descriptorPool = set_pool, .descriptorSetCount = 1, .pSetLayouts = &set_layout };
   if (vkAllocateDescriptorSets(device, &set_info, &chain.sets[0]))
   {
      forget_chain();
      xcap.failed = true;
      return false;
   }
   VkDescriptorImageInfo desc_img = { sampler, chain.views[0],
                                      VK_IMAGE_LAYOUT_SHADER_READ_ONLY_OPTIMAL };
   VkWriteDescriptorSet desc_write = { .sType = VK_STRUCTURE_TYPE_WRITE_DESCRIPTOR_SET,
      .dstSet = chain.sets[0], .descriptorCount = 1,
      .descriptorType = VK_DESCRIPTOR_TYPE_COMBINED_IMAGE_SAMPLER, .pImageInfo = &desc_img };
   vkUpdateDescriptorSets(device, 1, &desc_write, 0, NULL);

   xcap.bytes = (size_t)screen_w * screen_h * 4;
   VkBufferCreateInfo buf_info = { .sType = VK_STRUCTURE_TYPE_BUFFER_CREATE_INFO,
      .size = xcap.bytes, .usage = VK_BUFFER_USAGE_TRANSFER_SRC_BIT };
   if (vkCreateBuffer(device, &buf_info, NULL, &xcap.buffer))
   {
      forget_chain();
      xcap.failed = true;
      return false;
   }
   VkMemoryRequirements buf_req;
   vkGetBufferMemoryRequirements(device, xcap.buffer, &buf_req);
   VkMemoryPropertyFlags host = VK_MEMORY_PROPERTY_HOST_VISIBLE_BIT
                                | VK_MEMORY_PROPERTY_HOST_COHERENT_BIT;
   uint32_t buf_type = 0;
   while (buf_type < kinds.memoryTypeCount
          && !((buf_req.memoryTypeBits >> buf_type & 1)
               && (kinds.memoryTypes[buf_type].propertyFlags & host) == host))
      buf_type++;
   VkMemoryAllocateInfo buf_alloc = { .sType = VK_STRUCTURE_TYPE_MEMORY_ALLOCATE_INFO,
      .allocationSize = buf_req.size, .memoryTypeIndex = buf_type };
   if (buf_type == kinds.memoryTypeCount
       || vkAllocateMemory(device, &buf_alloc, NULL, &xcap.memory)
       || vkBindBufferMemory(device, xcap.buffer, xcap.memory, 0)
       || vkMapMemory(device, xcap.memory, 0, xcap.bytes, 0, (void **)&xcap.pixels))
   {
      xcap.active = true;
      close_x11_capture();
      forget_chain();
      xcap.failed = true;
      return false;
   }

   if (XShmQueryExtension(x))
   {
      XImage *shm_img = XShmCreateImage(x, DefaultVisual(x, DefaultScreen(x)), 24, ZPixmap, NULL,
                                        &xcap.segment, screen_w, screen_h);
      if (shm_img && shm_img->bits_per_pixel == 32
          && (size_t)shm_img->bytes_per_line == (size_t)screen_w * 4)
      {
         int id = shmget(IPC_PRIVATE, (size_t)shm_img->bytes_per_line * (size_t)shm_img->height,
                         IPC_CREAT | 0600);
         if (id >= 0)
         {
            void *addr = shmat(id, NULL, 0);
            shmctl(id, IPC_RMID, NULL);
            if (addr != (void *)-1)
            {
               xcap.segment.shmid = id;
               xcap.segment.shmaddr = shm_img->data = (char *)addr;
               xcap.segment.readOnly = False;
               if (XShmAttach(x, &xcap.segment))
               {
                  XSync(x, False);
                  xcap.image = shm_img;
                  xcap.shm = true;
               }
               else
               {
                  shmdt(addr);
                  XDestroyImage(shm_img);
               }
            }
            else
               XDestroyImage(shm_img);
         }
         else
            XDestroyImage(shm_img);
      }
      else if (shm_img)
         XDestroyImage(shm_img);
   }

   xcap.active = true;
   news("pictures of %ux%u from X11%s", screen_w, screen_h, xcap.shm ? " (XShm)" : "");
   return true;
}

static bool grab_x11(void)
{
   if (!xcap.active || !x)
      return false;
   int64_t arrived = now_ns();
   if (xcap.shm && xcap.image)
   {
      if (!XShmGetImage(x, root, xcap.image, 0, 0, AllPlanes))
         return false;
      memcpy(xcap.pixels, xcap.image->data, xcap.bytes);
   }
   else
   {
      XImage *img = XGetImage(x, root, 0, 0, screen_w, screen_h, AllPlanes, ZPixmap);
      if (!img)
         return false;
      if (img->bits_per_pixel == 32 && (size_t)img->bytes_per_line == (size_t)screen_w * 4)
         memcpy(xcap.pixels, img->data, xcap.bytes);
      XDestroyImage(img);
   }
   uint64_t hash = stage_log ? sample_hash(xcap.pixels, xcap.bytes) : 0;
   if (chain.shown == NO_IMAGE)
   {
      news("first picture");
      chain.shown = 0;
   }
   menu_waits();
   uint32_t image = next_image;
   int64_t draw_began = now_ns();
   begin();
   turn_image(chain.images[0], VK_IMAGE_LAYOUT_UNDEFINED, VK_IMAGE_LAYOUT_TRANSFER_DST_OPTIMAL, 0,
              VK_ACCESS_TRANSFER_WRITE_BIT, VK_PIPELINE_STAGE_TOP_OF_PIPE_BIT,
              VK_PIPELINE_STAGE_TRANSFER_BIT, SAME, SAME);
   VkBufferImageCopy region = { .imageSubresource = { VK_IMAGE_ASPECT_COLOR_BIT, 0, 0, 1 },
                                .imageExtent = { screen_w, screen_h, 1 } };
   vkCmdCopyBufferToImage(commands, xcap.buffer, chain.images[0],
                          VK_IMAGE_LAYOUT_TRANSFER_DST_OPTIMAL, 1, &region);
   turn_image(chain.images[0], VK_IMAGE_LAYOUT_TRANSFER_DST_OPTIMAL,
              VK_IMAGE_LAYOUT_SHADER_READ_ONLY_OPTIMAL, VK_ACCESS_TRANSFER_WRITE_BIT,
              VK_ACCESS_SHADER_READ_BIT, VK_PIPELINE_STAGE_TRANSFER_BIT,
              VK_PIPELINE_STAGE_FRAGMENT_SHADER_BIT, SAME, SAME);
   draw(tv_images[image], tv_views[image], 0, VK_IMAGE_LAYOUT_PRESENT_SRC_KHR);
   finish(drawn[image]);
   last_draw_ns = now_ns() - draw_began;
   log_stage_frame(2, arrived, arrived - draw_began < 0 ? draw_began - arrived : 0, last_draw_ns,
                   hash);
   VkPresentInfoKHR info = { .sType = VK_STRUCTURE_TYPE_PRESENT_INFO_KHR, .waitSemaphoreCount = 1,
      .pWaitSemaphores = &drawn[image], .swapchainCount = 1, .pSwapchains = &swapchain,
      .pImageIndices = &image };
   check(vkQueuePresentKHR(queue, &info), "the TV took no more pictures");
   take_tv_image();
   return true;
}

static int on_x_error(Display *d, XErrorEvent *event)
{
   (void)d; (void)event; /* A window can go away at any time. */
   return 0;
}

/* Xlib ends the program after this, whatever it does. */
static int on_x_gone(Display *d)
{
   (void)d;
   give_up("the private screen is gone");
}

/* The graphics driver does not close all its files when a program is started. */
static void keep_files(void)
{
   close_range(3, ~0u, CLOSE_RANGE_CLOEXEC);
}

static void start_server(void)
{
   int number[2];
   const char *secret = getenv("XAUTHORITY");
   if (!secret) /* Every user of the computer could look at the screen, and type there. */
      give_up("the private screen has no secret");
   if (pipe2(number, O_CLOEXEC))
      give_up("the private screen does not start");
   char size[32], descriptor[16];
   snprintf(size, sizeof(size), "%ux%ux24", screen_w, screen_h);
   snprintf(descriptor, sizeof(descriptor), "%d", number[1]);
   pid_t parent = getpid();
   server = fork();
   if (server < 0)
      give_up("the private screen does not start");
   if (!server)
   {
      sigset_t none;
      sigemptyset(&none);
      sigprocmask(SIG_SETMASK, &none, NULL);
      prctl(PR_SET_PDEATHSIG, SIGKILL);
      setpgid(0, 0);
      if (getppid() != parent)
         _exit(1);
      keep_files();
      fcntl(number[1], F_SETFD, 0);
      /* No network, and nobody without the secret. */
      execlp("Xvfb", "Xvfb", "-displayfd", descriptor, "-screen", "0", size, "-nolisten", "tcp",
             "-noreset", "-dpms", "-s", "0", "-auth", secret, NULL);
      _exit(127);
   }
   close(number[1]);
   char text[16] = ":";
   struct pollfd wait = { .fd = number[0], .events = POLLIN };
   ssize_t got = poll(&wait, 1, SERVER_MS) == 1 ? read(number[0], text + 1, sizeof(text) - 2) : 0;
   close(number[0]);
   if (got < 2)
      give_up("the private screen does not start. Is xvfb installed?");
   text[got] = 0; /* In place of the end of the line. */
   setenv("DISPLAY", text, 1);
}

/* Give the private monitor a refresh rate. It has none by itself, and a game that is not
 * made for 60 Hz then runs by its own clock, beside the TV's. */
static void set_rate(double rate)
{
   XRRModeInfo mode = { .width = screen_w, .height = screen_h, .hTotal = screen_w + 40,
                        .vTotal = screen_h + 22, .name = "tv", .nameLength = 2 };
   mode.hSyncStart = screen_w + 10, mode.hSyncEnd = screen_w + 20;
   mode.vSyncStart = screen_h + 3, mode.vSyncEnd = screen_h + 6;
   mode.dotClock = (unsigned long)(rate * mode.hTotal * mode.vTotal + 0.5);
   XRRScreenResources *has = XRRGetScreenResources(x, root);
   if (has && has->noutput && has->ncrtc)
   {
      RRMode made = XRRCreateMode(x, root, &mode);
      XRRAddOutputMode(x, has->outputs[0], made);
      XRRSetCrtcConfig(x, has, has->crtcs[0], CurrentTime, 0, 0, made, RR_Rotate_0,
                       has->outputs, 1);
   }
   if (has)
      XRRFreeScreenResources(has);
}

static void open_screen(void)
{
   start_server();
   if (!(x = XOpenDisplay(NULL)))
      give_up("the private screen does not answer");
   fcntl(ConnectionNumber(x), F_SETFD, FD_CLOEXEC);
   XSetErrorHandler(on_x_error);
   XSetIOErrorHandler(on_x_gone);
   root = DefaultRootWindow(x);
   const char *rate = getenv("TUBEPLAY_STAGE_REFRESH");
   if (rate && atof(rate) > 0)
      set_rate(atof(rate));
   wm_protocols = XInternAtom(x, "WM_PROTOCOLS", False);
   wm_delete = XInternAtom(x, "WM_DELETE_WINDOW", False);
   net_state = XInternAtom(x, "_NET_WM_STATE", False);
   net_fullscreen = XInternAtom(x, "_NET_WM_STATE_FULLSCREEN", False);
   net_active = XInternAtom(x, "_NET_ACTIVE_WINDOW", False);
   /* Say that there is a window manager which knows fullscreen windows. */
   Atom supported = XInternAtom(x, "_NET_SUPPORTED", False);
   Atom check_atom = XInternAtom(x, "_NET_SUPPORTING_WM_CHECK", False);
   Atom name = XInternAtom(x, "_NET_WM_NAME", False), utf8 = XInternAtom(x, "UTF8_STRING", False);
   Atom known[] = { check_atom, net_state, net_fullscreen, net_active, name };
   Window mark = XCreateSimpleWindow(x, root, -1, -1, 1, 1, 0, 0, 0);
   XChangeProperty(x, mark, check_atom, XA_WINDOW, 32, PropModeReplace, (unsigned char *)&mark, 1);
   XChangeProperty(x, mark, name, utf8, 8, PropModeReplace, (const unsigned char *)"tubeplay", 8);
   XChangeProperty(x, root, check_atom, XA_WINDOW, 32, PropModeReplace, (unsigned char *)&mark, 1);
   XChangeProperty(x, root, supported, XA_ATOM, 32, PropModeReplace, (unsigned char *)known,
                   sizeof(known) / sizeof(known[0]));
   XSelectInput(x, root, SubstructureRedirectMask | SubstructureNotifyMask);
   XSync(x, False);
}

/* Make a window fill the monitor, and tell the game that it does. */
static void fill_screen(Window window)
{
   XMoveResizeWindow(x, window, 0, 0, screen_w, screen_h);
   XChangeProperty(x, window, net_state, XA_ATOM, 32, PropModeReplace,
                   (unsigned char *)&net_fullscreen, 1);
   XConfigureEvent told = { .type = ConfigureNotify, .display = x, .event = window,
      .window = window, .width = (int)screen_w, .height = (int)screen_h };
   XSendEvent(x, window, False, StructureNotifyMask, (XEvent *)&told);
}

static void look_at_screen(void)
{
   while (x && XPending(x))
   {
      XEvent event;
      XNextEvent(x, &event);
      if (event.type == ConfigureRequest)
         fill_screen(event.xconfigurerequest.window);
      else if (event.type == ClientMessage && event.xclient.message_type == net_state)
         fill_screen(event.xclient.window);
      else if (event.type == MapRequest)
      {
         Window window = event.xmaprequest.window;
         char *title = NULL;
         XFetchName(x, window, &title);
         /* A question that nobody can see explains why a game does not go on. */
         news("window: %s", title ? title : "without a name");
         if (title)
            XFree(title);
         fill_screen(window);
         XMapRaised(x, window);
         game_window = window;
         if (!window_since)
            window_since = now_ns();
      }
      else if (event.type == MapNotify && event.xmap.window == game_window)
      {
         /* Games ignore the controller while another window has the keyboard. */
         XSetInputFocus(x, game_window, RevertToPointerRoot, CurrentTime);
         XChangeProperty(x, root, net_active, XA_WINDOW, 32, PropModeReplace,
                         (unsigned char *)&game_window, 1);
      }
      else if (event.type == DestroyNotify && event.xdestroywindow.window == game_window)
      {
         game_window = None;
         window_since = 0;
      }
   }
   if (x)
      XFlush(x);
}

/* The press lasts long enough for a game that looks once a picture. */
#define PRESS_MS 60
/* And this for one that looks less often: 007: The World Is Not Enough missed keys that
 * were held for 300 ms. The key repeats after 660. */
#define HOLD_MS 500

static void press_key(const char *name, unsigned long ms)
{
   KeyCode code = x ? XKeysymToKeycode(x, XStringToKeysym(name)) : 0;
   if (!code)
   {
      news("no such key: %s", name);
      return;
   }
   XTestFakeKeyEvent(x, code, True, CurrentTime);
   XTestFakeKeyEvent(x, code, False, ms);
   XFlush(x);
}

static void click(const char *where)
{
   int left, top;
   if (!x || sscanf(where, "%d,%d", &left, &top) != 2)
      return;
   XTestFakeMotionEvent(x, -1, left, top, CurrentTime);
   XTestFakeButtonEvent(x, 1, True, PRESS_MS);
   XTestFakeButtonEvent(x, 1, False, PRESS_MS);
   XFlush(x);
}

/* --- The game --------------------------------------------------------------- */

static int game_code;
static int64_t deadline; /* When the game is ended by force. */
static sigset_t signals_before;

static void start_game(char **command)
{
   if (game > 0 || deadline) /* It runs, or tubeplay has asked for the end already. */
      return;
   const char *layers = getenv("TUBEPLAY_STAGE_LAYERS");
   pid_t parent = getpid();
   game = fork();
   if (game < 0)
      give_up("the game cannot be started");
   if (!game)
   {
      setpgid(0, 0);
      /* For this program only: what it started lives on when the stage is killed. */
      prctl(PR_SET_PDEATHSIG, SIGKILL);
      if (getppid() != parent)
         _exit(1);
      sigprocmask(SIG_SETMASK, &signals_before, NULL);
      signal(SIGPIPE, SIG_DFL);
      int nothing = open("/dev/null", O_RDONLY);
      if (nothing < 0)
         _exit(127);
      dup2(nothing, 0);
      dup2(2, 1);
      keep_files();
      setenv("VK_INSTANCE_LAYERS", layers ? layers : "", 1);
      /* The TV and the desktop are not the game's business. */
      const char *const ours[] = { "WAYLAND_SOCKET", "LD_PRELOAD", "TUBEPLAY_OVERLAY",
         "TUBEPLAY_LEASE_FD", "TUBEPLAY_LEASE_CONNECTOR", "TUBEPLAY_LEASE_MODE",
         "TUBEPLAY_LEASE_STATUS", "TUBEPLAY_LEASE_DRY", "TUBEPLAY_PACE_LOG",
         "TUBEPLAY_CORE_LOG", "TUBEPLAY_STAGE_LOG" };
      for (size_t i = 0; i < sizeof(ours) / sizeof(ours[0]); i++)
         unsetenv(ours[i]);
      /* Without a name for the desktop, libraries try the usual one. These lead
       * nowhere, so a question or a web page cannot open on the player's desktop.
       * Some programs look only at whether there is a name, so it is empty. */
      setenv("WAYLAND_DISPLAY", "", 1);
      setenv("DBUS_SESSION_BUS_ADDRESS", "disabled:", 1);
      setenv("XDG_SESSION_TYPE", "x11", 1);
      setenv("GDK_BACKEND", "x11", 1);
      setenv("QT_QPA_PLATFORM", "xcb", 1);
      const char *preload = getenv("TUBEPLAY_STAGE_PRELOAD");
      if (preload)
         setenv("LD_PRELOAD", preload, 1);
      execvp(command[0], command);
      fprintf(stderr, "[stage] failed: %s cannot be started: %s\n", command[0], strerror(errno));
      _exit(127);
   }
   setpgid(game, game);
   if (paused) /* The menu was opened before the game began. */
      kill(-game, SIGSTOP);
   news("the game is process %d", (int)game);
}

/* What the player presses meanwhile reaches the game when it goes on. */
static void pause_game(bool wanted)
{
   if (game > 0 && paused != wanted)
      kill(-game, wanted ? SIGSTOP : SIGCONT);
   paused = wanted;
}

static void quit_game(void)
{
   if (deadline)
      return;
   deadline = now_ns() + QUIT_MS * 1000000ll;
   if (game <= 0)
      return;
   pause_game(false);
   const char *way = getenv("TUBEPLAY_STAGE_QUIT");
   if (x && game_window && way && !strcmp(way, "close"))
   {
      XEvent event = { .xclient = { .type = ClientMessage, .window = game_window,
         .message_type = wm_protocols, .format = 32,
         .data.l = { (long)wm_delete, CurrentTime } } };
      XSendEvent(x, game_window, False, NoEventMask, &event);
      XFlush(x);
   }
   else
      kill(-game, SIGTERM);
}

/* Collect programs that ended. Return whether the game is one of them. */
static bool collect(void)
{
   int status;
   pid_t which;
   bool over = false;
   while ((which = waitpid(-1, &status, WNOHANG)) > 0)
   {
      if (which == game)
      {
         game_code = WIFSIGNALED(status) ? 128 + WTERMSIG(status) : WEXITSTATUS(status);
         over = true;
      }
      else if (which == server)
      {
         news("the private screen ended");
         server = -1;
      }
   }
   return over;
}

/* --- Messages --------------------------------------------------------------- */

static int listener = -1, talk = -1;
static struct { int64_t since; unsigned frames, again; } count;
static int64_t last_sign; /* When the game last drew, was paused, or was nudged. */

static void open_listener(void)
{
   const char *path = getenv("TUBEPLAY_STAGE");
   struct sockaddr_un address = { .sun_family = AF_UNIX };
   if (!path || strlen(path) >= sizeof(address.sun_path))
      give_up("no usable place for the game's socket");
   strcpy(address.sun_path, path);
   unlink(path);
   mode_t before = umask(0077);
   listener = socket(AF_UNIX, SOCK_SEQPACKET | SOCK_CLOEXEC, 0);
   if (listener < 0 || bind(listener, (struct sockaddr *)&address, sizeof(address))
       || listen(listener, 1))
      give_up("the game's socket cannot be opened");
   umask(before);
}

static void hear_game(void)
{
   struct stage_message told, answer = { .kind = STAGE_GO, .image = NO_IMAGE };
   int files[STAGE_IMAGES];
   uint32_t got = 0;
   bool good = !stage_receive(talk, &told, files, &got);
   if (good && told.kind == STAGE_CHAIN)
   {
      close_x11_capture();
      good = open_chain(&told, files, got);
      if (!good)
      {
         news("the game's pictures cannot be opened");
         forget_chain(); /* It may have opened some of them. */
      }
   }
   else if (good && told.kind == STAGE_FRAME)
   {
      if (!chain.number || told.chain != chain.number || told.image >= chain.count)
         answer.image = told.image; /* From a set that was replaced. It is free again. */
      else
      {
         int64_t arrived = now_ns();
         int64_t game_ns = last_go_ns ? arrived - last_go_ns : 0;
         if (chain.shown == NO_IMAGE)
            news("first picture");
         /* The one before is free once this one has been drawn. */
         answer.image = told.image == chain.shown ? NO_IMAGE : chain.shown;
         chain.shown = told.image;
         menu_waits(); /* The menu goes along with this picture. */
         show(chain.shown);
         log_stage_frame(1, arrived, game_ns, last_draw_ns, 0);
         last_sign = now_ns();
         count.frames++;
      }
   }
   else if (good && told.kind == STAGE_END)
   {
      if (told.chain == chain.number)
         forget_chain();
   }
   for (uint32_t i = 0; i < got; i++)
      close(files[i]);
   if (!good || stage_send(talk, &answer, NULL, 0))
   {
      close(talk);
      talk = -1;
   }
   else if (told.kind == STAGE_FRAME)
      last_go_ns = now_ns();
}

static void obey(char *line, char **command)
{
   if (!strcmp(line, "start"))
      start_game(command);
   else if (!strcmp(line, "pause") || !strcmp(line, "resume"))
      pause_game(!strcmp(line, "pause"));
   else if (!strcmp(line, "quit"))
      quit_game();
   else if (!strncmp(line, "area ", 5) && read_area(line + 5, &area))
      show(chain.shown);
   else if (!strncmp(line, "key ", 4))
      press_key(line + 4, PRESS_MS);
   else if (!strncmp(line, "hold ", 5))
      press_key(line + 5, HOLD_MS);
   else if (!strncmp(line, "click ", 6))
      click(line + 6);
   else if (!strncmp(line, "shot ", 5))
      write_shot(line + 5);
   else
      news("unknown command: %s", line);
}

/* Read commands. Return false once nobody can send any more. */
static bool read_commands(char **command)
{
   static char text[4096];
   static size_t used;
   ssize_t got = read(0, text + used, sizeof(text) - used - 1);
   if (got <= 0)
      return got < 0 && (errno == EAGAIN || errno == EINTR);
   used += (size_t)got;
   text[used] = 0;
   char *line = text, *end;
   while ((end = strchr(line, '\n')))
   {
      *end = 0;
      obey(line, command);
      line = end + 1;
   }
   used -= (size_t)(line - text);
   memmove(text, line, used);
   if (used == sizeof(text) - 1)
      used = 0; /* No command is that long. */
   return true;
}

/* Free a game that hangs because one of its threads missed a wake-up call: its
 * picture and its sound stand still. Linux makes every sleeping thread look again
 * after a stop, but only if the stop lasts a moment. A game that is loading does not
 * notice. */
static void nudge(void)
{
   if (paused || deadline || game <= 0 || chain.shown == NO_IMAGE)
      last_sign = now_ns();
   if (now_ns() - last_sign < STUCK_MS * 1000000ll)
      return;
   news("no picture for %d seconds: stopping the game for a moment", STUCK_MS / 1000);
   kill(-game, SIGSTOP);
   poll(NULL, 0, NUDGE_MS);
   kill(-game, SIGCONT);
   last_sign = now_ns();
}

static void report_speed(void)
{
   int64_t now = now_ns();
   if (now - count.since < NEWS_MS * 1000000ll)
      return;
   double seconds = (double)(now - count.since) / 1e9;
   if (count.since && in_menu())
      news("%.2f pictures a second for the menu", count.again / seconds);
   else if (count.since && !paused && chain.count)
      news("%.2f pictures a second from the game, and %.2f shown again",
           count.frames / seconds, count.again / seconds);
   count.since = now;
   count.frames = count.again = 0;
}

int main(int argument_count, char **arguments)
{
   if (argument_count < 2)
   {
      fprintf(stderr, "usage: tvstage PROGRAM ARGUMENTS...\n");
      return 2;
   }
   setvbuf(stderr, NULL, _IOLBF, 0);
   prctl(PR_SET_PDEATHSIG, SIGTERM);
   sigset_t ours;
   sigemptyset(&ours);
   sigaddset(&ours, SIGTERM);
   sigaddset(&ours, SIGINT);
   sigaddset(&ours, SIGHUP);
   sigaddset(&ours, SIGCHLD);
   sigprocmask(SIG_BLOCK, &ours, &signals_before);
   signal(SIGPIPE, SIG_IGN);
   int asked = signalfd(-1, &ours, SFD_CLOEXEC | SFD_NONBLOCK);
   const char *size = getenv("TUBEPLAY_STAGE_SIZE");
   if (asked < 0 || (size && sscanf(size, "%ux%u", &screen_w, &screen_h) != 2))
      return 2;
   const char *cap = getenv("TUBEPLAY_STAGE_CAPTURE");
   if (cap && !strcmp(cap, "x11"))
      capture_mode = CAPTURE_X11;
   else if (cap && !strcmp(cap, "auto"))
      capture_mode = CAPTURE_AUTO;
   read_area(getenv("TUBEPLAY_STAGE_AREA"), &area);
   unsetenv("DISPLAY"); /* The player's own screen. The private one comes later. */

   if (!getenv("TUBEPLAY_LEASE_MODE"))
      open_window();
   open_vulkan();
   open_swapchain();
   open_pipeline();
   open_overlay();
   open_stage_log();
   open_listener();
   open_screen();
   take_tv_image();
   show(NO_IMAGE);
   news("ready");

   bool commanded = true, over = false, xcap_ready = true;
   while (!over)
   {
      struct pollfd wait[] = {
         { .fd = asked, .events = POLLIN },
         { .fd = talk >= 0 ? talk : listener, .events = POLLIN },
         { .fd = commanded ? 0 : -1, .events = POLLIN },
         { .fd = x ? ConnectionNumber(x) : -1, .events = POLLIN },
         { .fd = desktop.display ? wl_display_get_fd(desktop.display) : -1, .events = POLLIN },
      };
      if (desktop.display)
         wl_display_flush(desktop.display);
      bool grabbing = xcap.active && xcap_ready && !paused && game > 0 && !deadline;
      poll(wait, 5, (in_menu() || grabbing) ? 0 : IDLE_MS); /* `show` waits for the TV. */
      struct signalfd_siginfo got;
      while (read(asked, &got, sizeof(got)) == sizeof(got))
         if (got.ssi_signo == SIGCHLD)
            over |= collect();
         else
            quit_game();
      if (wait[1].revents && talk < 0)
         talk = accept4(listener, NULL, NULL, SOCK_CLOEXEC);
      else if (wait[1].revents)
         hear_game();
      if (wait[2].revents)
         commanded = read_commands(arguments + 1);
      look_at_screen();
      if (desktop.display)
         hear_desktop();
      if (!xcap.active && !xcap.failed && talk < 0 && game > 0 && game_window != None && !deadline)
      {
         if (capture_mode == CAPTURE_X11
             || (capture_mode == CAPTURE_AUTO && window_since
                 && now_ns() - window_since >= AUTO_CAPTURE_MS * 1000000ll))
            open_x11_capture();
      }
      if (xcap.active && !paused && game > 0 && !deadline)
      {
         /* X11 capture mirrors Xvfb at the TV's refresh rate rather than game presents. */
         xcap_ready = grab_x11();
         if (xcap_ready)
         {
            last_sign = now_ns();
            count.frames++;
         }
      }
      else if (menu_waits())
      {
         int64_t arrived = now_ns();
         show(chain.shown);
         log_stage_frame(3, arrived, 0, last_draw_ns, 0);
         count.again++;
      }
      if (deadline && (game <= 0 || now_ns() > deadline))
      {
         if (game <= 0)
            break;
         news("the game did not end when it was asked to");
         kill(-game, SIGKILL);
         deadline = INT64_MAX;
      }
      nudge();
      report_speed();
   }
   news("the game ended with %d", game_code);
   close_x11_capture();
   if (game > 0)
      kill(-game, SIGKILL); /* What it started and left behind. */
   if (server > 0)
      kill(server, SIGTERM);
   unlink(getenv("TUBEPLAY_STAGE"));
   vkDeviceWaitIdle(device);
   if (stage_log)
      fclose(stage_log);
   return game_code;
}
