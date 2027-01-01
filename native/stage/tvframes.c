/* Takes the finished pictures of a recomp and hands them to native/stage/tvstage.c.
 *
 * This is a Vulkan layer inside the game. The game believes that it draws in a
 * window on a 4:3 monitor. The layer answers every question about that window
 * itself, makes the window's pictures in memory that the stage can read too, and
 * tells the stage when one is finished. Nothing ever appears on a desktop.
 *
 *   TUBEPLAY_STAGE        the stage's socket
 *   TUBEPLAY_STAGE_SIZE   the size of the monitor, for example 2560x1920
 *
 * Input lag: the game waits inside vkQueuePresentKHR until its picture is on the
 * way to the TV and the time for the next one has come. Most games read the
 * controller right after that, so nothing old waits in a queue.
 * (Not measured on the TV yet.)
 *
 * A game that uses OpenGL gets here through Mesa's Zink, which draws with Vulkan.
 */

#define _GNU_SOURCE
#include <errno.h>
#include <pthread.h>
#include <stdbool.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/socket.h>
#include <sys/un.h>
#include <time.h>
#include <unistd.h>
#include <vulkan/vk_layer.h>
#include <vulkan/vulkan.h>

#include "tvstage.h"

#define EXPORT __attribute__((visibility("default")))
#define MAX_INSTANCES 8
#define MAX_DEVICES 8
#define THE_SURFACE ((VkSurfaceKHR)(uintptr_t)0x5447)

static void say(const char *what)
{
   fprintf(stderr, "[frames] %s\n", what);
}

/* --- What lies below this layer -------------------------------------------- */

/* A program can have several instances and devices at once. Handles that belong
 * together start with the same pointer, the loader's table. */
#define KEY(handle) (*(void **)(handle))

struct instance
{
   void *key;
   VkInstance handle;
   PFN_vkGetInstanceProcAddr proc;
};

struct device
{
   void *key;
   VkDevice handle;
   VkPhysicalDevice gpu;
   PFN_vkGetInstanceProcAddr instance_proc;
   VkInstance instance;
   PFN_vkGetDeviceProcAddr proc;
   PFN_vkQueueSubmit submit;
   PFN_vkWaitForFences wait;
   PFN_vkResetFences reset;
   PFN_vkImportSemaphoreFdKHR import_semaphore;
   PFN_vkImportFenceFdKHR import_fence;
};

static struct instance instances[MAX_INSTANCES];
static struct device devices[MAX_DEVICES];
static pthread_mutex_t tables = PTHREAD_MUTEX_INITIALIZER;

static struct instance *instance_of(const void *handle)
{
   struct instance *found = NULL;
   pthread_mutex_lock(&tables);
   for (int i = 0; i < MAX_INSTANCES && !found; i++)
      if (instances[i].handle && instances[i].key == KEY(handle))
         found = &instances[i];
   pthread_mutex_unlock(&tables);
   return found;
}

static struct device *device_of(const void *handle)
{
   struct device *found = NULL;
   pthread_mutex_lock(&tables);
   for (int i = 0; i < MAX_DEVICES && !found; i++)
      if (devices[i].handle && devices[i].key == KEY(handle))
         found = &devices[i];
   pthread_mutex_unlock(&tables);
   return found;
}

static PFN_vkVoidFunction below(VkPhysicalDevice gpu, const char *name)
{
   struct instance *owner = instance_of(gpu);
   if (!owner)
      abort(); /* CreateInstance() lets no instance through that is not in the table. */
   return owner->proc(owner->handle, name);
}

#define BELOW(gpu, name) ((PFN_##name)below(gpu, #name))
#define DEVICE(device, name) ((PFN_##name)(device)->proc((device)->handle, #name))
#define INSTANCE(device, name) \
   ((PFN_##name)(device)->instance_proc((device)->instance, #name))

/* --- The monitor ----------------------------------------------------------- */

static VkExtent2D monitor(void)
{
   VkExtent2D size = { 0, 0 };
   const char *text = getenv("TUBEPLAY_STAGE_SIZE");
   if (!text || sscanf(text, "%ux%u", &size.width, &size.height) != 2 || !size.width
       || !size.height)
      size = (VkExtent2D){ 640, 480 };
   return size;
}

static const VkSurfaceFormatKHR formats[] = {
   { VK_FORMAT_B8G8R8A8_UNORM, VK_COLOR_SPACE_SRGB_NONLINEAR_KHR },
   { VK_FORMAT_B8G8R8A8_SRGB, VK_COLOR_SPACE_SRGB_NONLINEAR_KHR },
   { VK_FORMAT_R8G8B8A8_UNORM, VK_COLOR_SPACE_SRGB_NONLINEAR_KHR },
   { VK_FORMAT_R8G8B8A8_SRGB, VK_COLOR_SPACE_SRGB_NONLINEAR_KHR },
};
#define FORMATS (sizeof(formats) / sizeof(formats[0]))

/* The game always waits for the TV. Naming the other modes keeps games going that
 * insist on one. */
static const VkPresentModeKHR modes[] = { VK_PRESENT_MODE_FIFO_KHR, VK_PRESENT_MODE_MAILBOX_KHR,
                                          VK_PRESENT_MODE_IMMEDIATE_KHR };
#define MODES (sizeof(modes) / sizeof(modes[0]))

static VKAPI_ATTR VkResult VKAPI_CALL CreateSurface(VkInstance instance, const void *info,
      const VkAllocationCallbacks *a, VkSurfaceKHR *surface)
{
   (void)instance; (void)info; (void)a;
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
   BELOW(gpu, vkGetPhysicalDeviceQueueFamilyProperties)(gpu, &count, families);
   *supported = family < count && (families[family].queueFlags & VK_QUEUE_GRAPHICS_BIT);
   return VK_SUCCESS;
}

static VKAPI_ATTR VkResult VKAPI_CALL GetSurfaceCapabilities(VkPhysicalDevice gpu,
      VkSurfaceKHR surface, VkSurfaceCapabilitiesKHR *value)
{
   (void)gpu; (void)surface;
   VkExtent2D whole = monitor();
   /* Three, because the stage keeps one and Zink can need two: it waits for ever when
    * a game copies from the picture that it has just shown, as Perfect Dark does. A
    * third one costs no time, because a game waits for the TV after each. */
   *value = (VkSurfaceCapabilitiesKHR){ .minImageCount = 3, .maxImageCount = STAGE_IMAGES,
      .currentExtent = whole, .minImageExtent = whole, .maxImageExtent = whole,
      .maxImageArrayLayers = 1, .supportedTransforms = VK_SURFACE_TRANSFORM_IDENTITY_BIT_KHR,
      .currentTransform = VK_SURFACE_TRANSFORM_IDENTITY_BIT_KHR,
      .supportedCompositeAlpha = VK_COMPOSITE_ALPHA_OPAQUE_BIT_KHR
                                 | VK_COMPOSITE_ALPHA_INHERIT_BIT_KHR,
      .supportedUsageFlags = VK_IMAGE_USAGE_COLOR_ATTACHMENT_BIT | VK_IMAGE_USAGE_SAMPLED_BIT
                             | VK_IMAGE_USAGE_TRANSFER_SRC_BIT | VK_IMAGE_USAGE_TRANSFER_DST_BIT
                             | VK_IMAGE_USAGE_INPUT_ATTACHMENT_BIT };
   return VK_SUCCESS;
}

static VKAPI_ATTR VkResult VKAPI_CALL GetSurfaceCapabilities2(VkPhysicalDevice gpu,
      const VkPhysicalDeviceSurfaceInfo2KHR *info, VkSurfaceCapabilities2KHR *value)
{
   return GetSurfaceCapabilities(gpu, info->surface, &value->surfaceCapabilities);
}

/* Vulkan's way to return a list: first its length, then as many items as fit. */
#define RETURN_LIST(total, count, items, assign) do { \
      if (!(items)) { *(count) = (total); return VK_SUCCESS; } \
      uint32_t room = *(count); \
      *(count) = room < (total) ? room : (total); \
      for (uint32_t i = 0; i < *(count); i++) \
         assign; \
      return room < (total) ? VK_INCOMPLETE : VK_SUCCESS; \
   } while (0)

static VKAPI_ATTR VkResult VKAPI_CALL GetSurfaceFormats(VkPhysicalDevice gpu, VkSurfaceKHR surface,
                                                        uint32_t *count, VkSurfaceFormatKHR *items)
{
   (void)gpu; (void)surface;
   RETURN_LIST(FORMATS, count, items, items[i] = formats[i]);
}

static VKAPI_ATTR VkResult VKAPI_CALL GetSurfaceFormats2(VkPhysicalDevice gpu,
      const VkPhysicalDeviceSurfaceInfo2KHR *info, uint32_t *count, VkSurfaceFormat2KHR *items)
{
   (void)gpu; (void)info;
   RETURN_LIST(FORMATS, count, items, items[i].surfaceFormat = formats[i]);
}

static VKAPI_ATTR VkResult VKAPI_CALL GetPresentModes(VkPhysicalDevice gpu, VkSurfaceKHR surface,
                                                      uint32_t *count, VkPresentModeKHR *items)
{
   (void)gpu; (void)surface;
   RETURN_LIST(MODES, count, items, items[i] = modes[i]);
}

static VKAPI_ATTR VkResult VKAPI_CALL GetPresentRectangles(VkPhysicalDevice gpu,
      VkSurfaceKHR surface, uint32_t *count, VkRect2D *items)
{
   (void)gpu; (void)surface;
   VkRect2D whole = { .extent = monitor() };
   RETURN_LIST(1u, count, items, items[i] = whole);
}

/* Extensions that would ask the real driver about pictures that it does not know. */
static const char *const hidden[] = {
   "VK_KHR_present_id", "VK_KHR_present_id2", "VK_KHR_present_wait", "VK_KHR_present_wait2",
   "VK_KHR_swapchain_mutable_format", "VK_KHR_shared_presentable_image",
   "VK_KHR_incremental_present", "VK_KHR_swapchain_maintenance1", "VK_EXT_swapchain_maintenance1",
   "VK_GOOGLE_display_timing", "VK_EXT_present_timing", "VK_EXT_hdr_metadata",
   "VK_EXT_full_screen_exclusive", "VK_NV_low_latency2", "VK_NV_present_barrier",
   "VK_AMD_display_native_hdr", "VK_EXT_display_control", "VK_NV_present_metering",
};

static bool is_hidden(const char *name)
{
   for (size_t i = 0; i < sizeof(hidden) / sizeof(hidden[0]); i++)
      if (!strcmp(hidden[i], name))
         return true;
   return false;
}

static VKAPI_ATTR VkResult VKAPI_CALL EnumerateDeviceExtensions(VkPhysicalDevice gpu,
      const char *layer, uint32_t *count, VkExtensionProperties *items)
{
   PFN_vkEnumerateDeviceExtensionProperties list =
      BELOW(gpu, vkEnumerateDeviceExtensionProperties);
   uint32_t all = 0;
   VkResult result = list(gpu, layer, &all, NULL);
   VkExtensionProperties *found = result == VK_SUCCESS ? calloc(all + 1, sizeof(*found)) : NULL;
   if (!found)
      return result == VK_SUCCESS ? VK_ERROR_OUT_OF_HOST_MEMORY : result;
   result = list(gpu, layer, &all, found);
   uint32_t kept = 0;
   for (uint32_t i = 0; i < all; i++)
      if (!is_hidden(found[i].extensionName))
         found[kept++] = found[i];
   if (result >= 0)
   {
      uint32_t room = *count;
      *count = items && room < kept ? room : kept;
      if (items)
         memcpy(items, found, *count * sizeof(*items));
      result = items && room < kept ? VK_INCOMPLETE : VK_SUCCESS;
   }
   free(found);
   return result;
}

/* Some games ask for features without looking at the list of extensions. */
static VKAPI_ATTR void VKAPI_CALL GetFeatures(VkPhysicalDevice gpu,
                                              VkPhysicalDeviceFeatures2 *features)
{
   BELOW(gpu, vkGetPhysicalDeviceFeatures2)(gpu, features);
   for (VkBaseOutStructure *next = features->pNext; next; next = next->pNext)
      if (next->sType == VK_STRUCTURE_TYPE_PHYSICAL_DEVICE_PRESENT_ID_FEATURES_KHR)
         ((VkPhysicalDevicePresentIdFeaturesKHR *)next)->presentId = VK_FALSE;
      else if (next->sType == VK_STRUCTURE_TYPE_PHYSICAL_DEVICE_PRESENT_WAIT_FEATURES_KHR)
         ((VkPhysicalDevicePresentWaitFeaturesKHR *)next)->presentWait = VK_FALSE;
      else if (next->sType == VK_STRUCTURE_TYPE_PHYSICAL_DEVICE_SWAPCHAIN_MAINTENANCE_1_FEATURES_EXT)
         ((VkPhysicalDeviceSwapchainMaintenance1FeaturesEXT *)next)->swapchainMaintenance1 =
            VK_FALSE;
}

/* --- Instances and devices ------------------------------------------------- */

static VKAPI_ATTR VkResult VKAPI_CALL CreateInstance(const VkInstanceCreateInfo *info,
      const VkAllocationCallbacks *a, VkInstance *instance)
{
   VkLayerInstanceCreateInfo *link = (VkLayerInstanceCreateInfo *)info->pNext;
   while (link && !(link->sType == VK_STRUCTURE_TYPE_LOADER_INSTANCE_CREATE_INFO
                    && link->function == VK_LAYER_LINK_INFO))
      link = (VkLayerInstanceCreateInfo *)link->pNext;
   if (!link)
      return VK_ERROR_INITIALIZATION_FAILED;
   PFN_vkGetInstanceProcAddr next = link->u.pLayerInfo->pfnNextGetInstanceProcAddr;
   link->u.pLayerInfo = link->u.pLayerInfo->pNext;
   /* Sharing pictures needs Vulkan 1.1. */
   VkApplicationInfo application = { .sType = VK_STRUCTURE_TYPE_APPLICATION_INFO };
   if (info->pApplicationInfo)
      application = *info->pApplicationInfo;
   if (application.apiVersion < VK_API_VERSION_1_1)
      application.apiVersion = VK_API_VERSION_1_1;
   VkInstanceCreateInfo changed = *info;
   changed.pApplicationInfo = &application;
   VkResult result =
      ((PFN_vkCreateInstance)next(NULL, "vkCreateInstance"))(&changed, a, instance);
   if (result != VK_SUCCESS)
      return result;
   pthread_mutex_lock(&tables);
   struct instance *free_place = NULL;
   for (int i = 0; i < MAX_INSTANCES && !free_place; i++)
      if (!instances[i].handle)
         free_place = &instances[i];
   if (free_place)
      *free_place = (struct instance){ KEY(*instance), *instance, next };
   pthread_mutex_unlock(&tables);
   if (free_place)
      return VK_SUCCESS;
   ((PFN_vkDestroyInstance)next(*instance, "vkDestroyInstance"))(*instance, a);
   return VK_ERROR_OUT_OF_HOST_MEMORY;
}

static VKAPI_ATTR void VKAPI_CALL DestroyInstance(VkInstance instance,
                                                  const VkAllocationCallbacks *a)
{
   struct instance *known = instance ? instance_of(instance) : NULL;
   if (!known)
      return;
   PFN_vkDestroyInstance destroy =
      (PFN_vkDestroyInstance)known->proc(instance, "vkDestroyInstance");
   pthread_mutex_lock(&tables);
   *known = (struct instance){ 0 };
   pthread_mutex_unlock(&tables);
   destroy(instance, a);
}

static VKAPI_ATTR VkResult VKAPI_CALL CreateDevice(VkPhysicalDevice gpu,
      const VkDeviceCreateInfo *info, const VkAllocationCallbacks *a, VkDevice *device)
{
   static const char *const needed[] = {
      VK_KHR_EXTERNAL_MEMORY_FD_EXTENSION_NAME, VK_KHR_EXTERNAL_SEMAPHORE_FD_EXTENSION_NAME,
      VK_KHR_EXTERNAL_FENCE_FD_EXTENSION_NAME,
   };
   enum { NEEDED = sizeof(needed) / sizeof(needed[0]) };
   VkLayerDeviceCreateInfo *link = (VkLayerDeviceCreateInfo *)info->pNext;
   while (link && !(link->sType == VK_STRUCTURE_TYPE_LOADER_DEVICE_CREATE_INFO
                    && link->function == VK_LAYER_LINK_INFO))
      link = (VkLayerDeviceCreateInfo *)link->pNext;
   struct instance *owner = instance_of(gpu);
   if (!link || !owner)
      return VK_ERROR_INITIALIZATION_FAILED;
   PFN_vkGetInstanceProcAddr instance_proc = link->u.pLayerInfo->pfnNextGetInstanceProcAddr;
   PFN_vkGetDeviceProcAddr proc = link->u.pLayerInfo->pfnNextGetDeviceProcAddr;
   link->u.pLayerInfo = link->u.pLayerInfo->pNext;

   const char **names = calloc(info->enabledExtensionCount + NEEDED, sizeof(*names));
   if (!names)
      return VK_ERROR_OUT_OF_HOST_MEMORY;
   uint32_t count = 0;
   for (uint32_t i = 0; i < info->enabledExtensionCount; i++)
      names[count++] = info->ppEnabledExtensionNames[i];
   for (int i = 0; i < NEEDED; i++)
   {
      bool there = false;
      for (uint32_t j = 0; j < info->enabledExtensionCount; j++)
         there |= !strcmp(names[j], needed[i]);
      if (!there)
         names[count++] = needed[i];
   }
   VkDeviceCreateInfo changed = *info;
   changed.enabledExtensionCount = count;
   changed.ppEnabledExtensionNames = names;
   VkResult result = ((PFN_vkCreateDevice)instance_proc(owner->handle, "vkCreateDevice"))(
      gpu, &changed, a, device);
   free(names);
   if (result != VK_SUCCESS)
      return result;

   struct device made = { .key = KEY(*device), .handle = *device, .gpu = gpu,
      .instance_proc = instance_proc, .instance = owner->handle, .proc = proc };
   made.submit = DEVICE(&made, vkQueueSubmit);
   made.wait = DEVICE(&made, vkWaitForFences);
   made.reset = DEVICE(&made, vkResetFences);
   made.import_semaphore = DEVICE(&made, vkImportSemaphoreFdKHR);
   made.import_fence = DEVICE(&made, vkImportFenceFdKHR);
   pthread_mutex_lock(&tables);
   struct device *free_place = NULL;
   for (int i = 0; i < MAX_DEVICES && !free_place; i++)
      if (!devices[i].handle)
         free_place = &devices[i];
   if (free_place)
      *free_place = made;
   pthread_mutex_unlock(&tables);
   if (free_place)
      return VK_SUCCESS;
   DEVICE(&made, vkDestroyDevice)(*device, a);
   return VK_ERROR_TOO_MANY_OBJECTS;
}

static VKAPI_ATTR void VKAPI_CALL DestroyDevice(VkDevice device, const VkAllocationCallbacks *a)
{
   struct device *known = device ? device_of(device) : NULL;
   if (!known)
      return;
   PFN_vkDestroyDevice destroy = DEVICE(known, vkDestroyDevice);
   pthread_mutex_lock(&tables);
   *known = (struct device){ 0 };
   pthread_mutex_unlock(&tables);
   destroy(device, a);
}

/* --- The stage ------------------------------------------------------------- */

/* One picture at a time is under way, so one lock covers the conversation. */
static pthread_mutex_t talking = PTHREAD_MUTEX_INITIALIZER;
static int stage = -1;
static uint32_t chains_made;

static bool find_stage(void)
{
   const char *path = getenv("TUBEPLAY_STAGE");
   struct sockaddr_un address = { .sun_family = AF_UNIX };
   if (stage >= 0)
      return true;
   if (!path || strlen(path) >= sizeof(address.sun_path))
      return false;
   strcpy(address.sun_path, path);
   int made = socket(AF_UNIX, SOCK_SEQPACKET | SOCK_CLOEXEC, 0);
   if (made < 0 || connect(made, (struct sockaddr *)&address, sizeof(address)))
   {
      if (made >= 0)
         close(made);
      say("the stage does not answer");
      return false;
   }
   stage = made;
   return true;
}

struct chain
{
   uint32_t number, count;
   VkImage images[STAGE_IMAGES];
   VkDeviceMemory memory[STAGE_IMAGES];
   VkFence finished;
   pthread_mutex_t lock;
   pthread_cond_t freed;
   bool busy[STAGE_IMAGES]; /* The game draws on it, or the stage still shows it. */
   uint32_t turn;
   bool lost;
};

/* Send a message and wait for the stage's answer. Return the picture that is free
 * again, or NO_IMAGE. `lost` says whether the stage is gone. */
static uint32_t ask_stage(const struct stage_message *message, const int *files, uint32_t count,
                          bool *lost)
{
   struct stage_message answer = { .image = NO_IMAGE };
   int none[STAGE_IMAGES];
   uint32_t got = 0;
   pthread_mutex_lock(&talking);
   *lost = stage < 0 || stage_send(stage, message, files, count)
           || stage_receive(stage, &answer, none, &got);
   if (*lost && stage >= 0)
   {
      close(stage); /* The game's next set of pictures begins a new conversation. */
      stage = -1;
   }
   pthread_mutex_unlock(&talking);
   return *lost ? NO_IMAGE : answer.image;
}

/* Make a picture that the stage can open, too. Return its file, or -1. */
static int make_picture(struct device *device, struct chain *chain, uint32_t index,
                        const VkSwapchainCreateInfoKHR *info, struct stage_message *message)
{
   VkExternalMemoryImageCreateInfo external = {
      .sType = VK_STRUCTURE_TYPE_EXTERNAL_MEMORY_IMAGE_CREATE_INFO,
      .handleTypes = VK_EXTERNAL_MEMORY_HANDLE_TYPE_OPAQUE_FD_BIT };
   /* native/stage/tvstage.c describes the picture in the same words. */
   VkImageCreateInfo image = { .sType = VK_STRUCTURE_TYPE_IMAGE_CREATE_INFO, .pNext = &external,
      .flags = VK_IMAGE_CREATE_MUTABLE_FORMAT_BIT, .imageType = VK_IMAGE_TYPE_2D,
      .format = info->imageFormat, .extent = { info->imageExtent.width, info->imageExtent.height, 1 },
      .mipLevels = 1, .arrayLayers = 1, .samples = VK_SAMPLE_COUNT_1_BIT,
      .tiling = VK_IMAGE_TILING_OPTIMAL, .usage = message->usage };
   if (DEVICE(device, vkCreateImage)(device->handle, &image, NULL, &chain->images[index]))
      return -1;
   VkMemoryRequirements needs;
   VkPhysicalDeviceMemoryProperties memory;
   DEVICE(device, vkGetImageMemoryRequirements)(device->handle, chain->images[index], &needs);
   INSTANCE(device, vkGetPhysicalDeviceMemoryProperties)(device->gpu, &memory);
   uint32_t type = 0;
   while (type < memory.memoryTypeCount
          && !((needs.memoryTypeBits >> type & 1)
               && (memory.memoryTypes[type].propertyFlags & VK_MEMORY_PROPERTY_DEVICE_LOCAL_BIT)))
      type++;
   VkMemoryDedicatedAllocateInfo dedicated = {
      .sType = VK_STRUCTURE_TYPE_MEMORY_DEDICATED_ALLOCATE_INFO, .image = chain->images[index] };
   VkExportMemoryAllocateInfo export = { .sType = VK_STRUCTURE_TYPE_EXPORT_MEMORY_ALLOCATE_INFO,
      .pNext = &dedicated, .handleTypes = VK_EXTERNAL_MEMORY_HANDLE_TYPE_OPAQUE_FD_BIT };
   VkMemoryAllocateInfo allocate = { .sType = VK_STRUCTURE_TYPE_MEMORY_ALLOCATE_INFO,
      .pNext = &export, .allocationSize = needs.size, .memoryTypeIndex = type };
   message->size = needs.size;
   if (type == memory.memoryTypeCount
       || DEVICE(device, vkAllocateMemory)(device->handle, &allocate, NULL, &chain->memory[index])
       || DEVICE(device, vkBindImageMemory)(device->handle, chain->images[index],
                                            chain->memory[index], 0))
      return -1;
   int file = -1;
   VkMemoryGetFdInfoKHR share = { .sType = VK_STRUCTURE_TYPE_MEMORY_GET_FD_INFO_KHR,
      .memory = chain->memory[index],
      .handleType = VK_EXTERNAL_MEMORY_HANDLE_TYPE_OPAQUE_FD_BIT };
   return DEVICE(device, vkGetMemoryFdKHR)(device->handle, &share, &file) ? -1 : file;
}

static void free_chain(struct device *device, struct chain *chain)
{
   for (uint32_t i = 0; i < chain->count; i++)
   {
      DEVICE(device, vkDestroyImage)(device->handle, chain->images[i], NULL);
      DEVICE(device, vkFreeMemory)(device->handle, chain->memory[i], NULL);
   }
   DEVICE(device, vkDestroyFence)(device->handle, chain->finished, NULL);
   pthread_cond_destroy(&chain->freed);
   pthread_mutex_destroy(&chain->lock);
   free(chain);
}

static VKAPI_ATTR void VKAPI_CALL DestroySwapchain(VkDevice handle, VkSwapchainKHR swapchain,
                                                   const VkAllocationCallbacks *a)
{
   struct chain *chain = (struct chain *)(uintptr_t)swapchain;
   struct device *device = device_of(handle);
   (void)a;
   if (!chain || !device)
      return;
   struct stage_message message = { .kind = STAGE_END, .chain = chain->number };
   bool lost;
   ask_stage(&message, NULL, 0, &lost);
   free_chain(device, chain);
}

static VKAPI_ATTR VkResult VKAPI_CALL CreateSwapchain(VkDevice handle,
      const VkSwapchainCreateInfoKHR *info, const VkAllocationCallbacks *a,
      VkSwapchainKHR *swapchain)
{
   struct device *device = device_of(handle);
   (void)a;
   pthread_mutex_lock(&talking);
   bool found = device && find_stage();
   uint32_t number = ++chains_made;
   pthread_mutex_unlock(&talking);
   struct chain *chain = found ? calloc(1, sizeof(*chain)) : NULL;
   if (!chain)
      return VK_ERROR_INITIALIZATION_FAILED;
   pthread_mutex_init(&chain->lock, NULL);
   pthread_cond_init(&chain->freed, NULL);
   chain->number = number;
   chain->count = info->minImageCount < 3 ? 3 : info->minImageCount;
   if (chain->count > STAGE_IMAGES)
      chain->count = STAGE_IMAGES;
   struct stage_message message = { .kind = STAGE_CHAIN, .chain = number, .count = chain->count,
      .width = info->imageExtent.width, .height = info->imageExtent.height,
      .format = (uint32_t)info->imageFormat,
      .usage = info->imageUsage | VK_IMAGE_USAGE_SAMPLED_BIT | VK_IMAGE_USAGE_TRANSFER_SRC_BIT };
   VkFenceCreateInfo fence = { .sType = VK_STRUCTURE_TYPE_FENCE_CREATE_INFO };
   bool good = !DEVICE(device, vkCreateFence)(handle, &fence, NULL, &chain->finished);
   int files[STAGE_IMAGES];
   uint32_t made = 0;
   while (good && made < chain->count)
   {
      files[made] = make_picture(device, chain, made, info, &message);
      good = files[made] >= 0;
      made += good;
   }
   bool lost = !good;
   if (good)
      ask_stage(&message, files, made, &lost);
   for (uint32_t i = 0; i < made; i++)
      close(files[i]);
   if (lost)
   {
      say(good ? "the stage is gone" : "the graphics card cannot share its pictures");
      free_chain(device, chain);
      return VK_ERROR_INITIALIZATION_FAILED;
   }
   *swapchain = (VkSwapchainKHR)(uintptr_t)chain;
   return VK_SUCCESS;
}

static VKAPI_ATTR VkResult VKAPI_CALL GetSwapchainImages(VkDevice device, VkSwapchainKHR swapchain,
                                                         uint32_t *count, VkImage *items)
{
   struct chain *chain = (struct chain *)(uintptr_t)swapchain;
   (void)device;
   RETURN_LIST(chain->count, count, items, items[i] = chain->images[i]);
}

/* Find a picture to draw on. There is always one, unless the game takes several. */
static VkResult take_picture(struct chain *chain, uint64_t timeout, uint32_t *index)
{
   struct timespec until;
   clock_gettime(CLOCK_REALTIME, &until);
   uint64_t most = timeout < 1000000000ull * 3600 ? timeout : 1000000000ull * 3600;
   until.tv_sec += (time_t)((uint64_t)until.tv_nsec + most) / 1000000000;
   until.tv_nsec = (long)(((uint64_t)until.tv_nsec + most) % 1000000000);
   VkResult result = VK_SUCCESS;
   pthread_mutex_lock(&chain->lock);
   for (;;)
   {
      uint32_t at = chain->turn, tried = 0;
      while (tried < chain->count && chain->busy[at])
         at = (at + 1) % chain->count, tried++;
      if (tried < chain->count)
      {
         chain->busy[at] = true;
         chain->turn = (at + 1) % chain->count;
         *index = at;
         break;
      }
      if (chain->lost)
         result = VK_ERROR_SURFACE_LOST_KHR;
      else if (!timeout)
         result = VK_NOT_READY;
      else if (pthread_cond_timedwait(&chain->freed, &chain->lock, &until) == ETIMEDOUT)
         result = VK_TIMEOUT;
      if (result != VK_SUCCESS)
         break;
   }
   pthread_mutex_unlock(&chain->lock);
   return result;
}

/* The picture is free at once, so what the game waits for has already happened.
 * Vulkan has a file for that, with the number -1, and needs no queue for it. */
static VkResult acquire(struct device *device, struct chain *chain, uint64_t timeout,
                        VkSemaphore semaphore, VkFence fence, uint32_t *index)
{
   VkResult result = take_picture(chain, timeout, index);
   if (result != VK_SUCCESS)
      return result;
   if (semaphore)
   {
      VkImportSemaphoreFdInfoKHR done = {
         .sType = VK_STRUCTURE_TYPE_IMPORT_SEMAPHORE_FD_INFO_KHR, .semaphore = semaphore,
         .flags = VK_SEMAPHORE_IMPORT_TEMPORARY_BIT,
         .handleType = VK_EXTERNAL_SEMAPHORE_HANDLE_TYPE_SYNC_FD_BIT, .fd = -1 };
      result = device->import_semaphore(device->handle, &done);
   }
   if (fence && result == VK_SUCCESS)
   {
      VkImportFenceFdInfoKHR done = { .sType = VK_STRUCTURE_TYPE_IMPORT_FENCE_FD_INFO_KHR,
         .fence = fence, .flags = VK_FENCE_IMPORT_TEMPORARY_BIT,
         .handleType = VK_EXTERNAL_FENCE_HANDLE_TYPE_SYNC_FD_BIT, .fd = -1 };
      result = device->import_fence(device->handle, &done);
   }
   if (result != VK_SUCCESS)
      say("the graphics card cannot signal a finished wait");
   return result;
}

static VKAPI_ATTR VkResult VKAPI_CALL AcquireNextImage(VkDevice device, VkSwapchainKHR swapchain,
      uint64_t timeout, VkSemaphore semaphore, VkFence fence, uint32_t *index)
{
   struct device *known = device_of(device);
   return known ? acquire(known, (struct chain *)(uintptr_t)swapchain, timeout, semaphore, fence,
                          index)
                : VK_ERROR_DEVICE_LOST;
}

static VKAPI_ATTR VkResult VKAPI_CALL AcquireNextImage2(VkDevice device,
      const VkAcquireNextImageInfoKHR *info, uint32_t *index)
{
   return AcquireNextImage(device, info->swapchain, info->timeout, info->semaphore, info->fence,
                           index);
}

static VkResult present(struct device *device, VkQueue queue, struct chain *chain, uint32_t index,
                        uint32_t wait_count, const VkSemaphore *waits)
{
   enum { MAX_WAITS = 16 };
   VkPipelineStageFlags stages[MAX_WAITS];
   for (int i = 0; i < MAX_WAITS; i++)
      stages[i] = VK_PIPELINE_STAGE_ALL_COMMANDS_BIT;
   VkSubmitInfo submit = { .sType = VK_STRUCTURE_TYPE_SUBMIT_INFO,
      .waitSemaphoreCount = wait_count < MAX_WAITS ? wait_count : MAX_WAITS,
      .pWaitSemaphores = waits, .pWaitDstStageMask = stages };
   VkResult result = device->submit(queue, 1, &submit, chain->finished);
   if (result != VK_SUCCESS)
      return result;
   /* The stage reads the picture as it is, so it must be finished first. */
   device->wait(device->handle, 1, &chain->finished, VK_TRUE, UINT64_MAX);
   device->reset(device->handle, 1, &chain->finished);
   struct stage_message message = { .kind = STAGE_FRAME, .chain = chain->number, .image = index };
   bool lost;
   uint32_t back = ask_stage(&message, NULL, 0, &lost);
   pthread_mutex_lock(&chain->lock);
   chain->lost |= lost;
   if (back < chain->count)
      chain->busy[back] = false;
   pthread_cond_broadcast(&chain->freed);
   pthread_mutex_unlock(&chain->lock);
   return lost ? VK_ERROR_SURFACE_LOST_KHR : VK_SUCCESS;
}

static VKAPI_ATTR VkResult VKAPI_CALL QueuePresent(VkQueue queue, const VkPresentInfoKHR *info)
{
   struct device *device = device_of(queue);
   VkResult worst = VK_SUCCESS;
   if (!device)
      return VK_ERROR_DEVICE_LOST;
   for (uint32_t i = 0; i < info->swapchainCount; i++)
   {
      VkResult result = present(device, queue, (struct chain *)(uintptr_t)info->pSwapchains[i],
                                info->pImageIndices[i], i ? 0 : info->waitSemaphoreCount,
                                info->pWaitSemaphores);
      if (info->pResults)
         info->pResults[i] = result;
      worst = result != VK_SUCCESS ? result : worst;
   }
   return worst;
}

static VKAPI_ATTR VkResult VKAPI_CALL GetGroupPresentModes(VkDevice device, VkSurfaceKHR surface,
                                                           VkDeviceGroupPresentModeFlagsKHR *flags)
{
   (void)device; (void)surface;
   *flags = VK_DEVICE_GROUP_PRESENT_MODE_LOCAL_BIT_KHR;
   return VK_SUCCESS;
}

/* --- How the loader finds all this ----------------------------------------- */

static PFN_vkVoidFunction VKAPI_CALL instance_proc(VkInstance instance, const char *name);
static PFN_vkVoidFunction VKAPI_CALL device_proc(VkDevice device, const char *name);

#define ENTRY(name, function) { name, (PFN_vkVoidFunction)function }
static const struct entry { const char *name; PFN_vkVoidFunction function; } instance_entries[] = {
   ENTRY("vkGetInstanceProcAddr", instance_proc),
   ENTRY("vkCreateInstance", CreateInstance),
   ENTRY("vkDestroyInstance", DestroyInstance),
   ENTRY("vkCreateDevice", CreateDevice),
   ENTRY("vkEnumerateDeviceExtensionProperties", EnumerateDeviceExtensions),
   ENTRY("vkGetPhysicalDeviceFeatures2", GetFeatures),
   ENTRY("vkGetPhysicalDeviceFeatures2KHR", GetFeatures),
   ENTRY("vkCreateXcbSurfaceKHR", CreateSurface),
   ENTRY("vkCreateXlibSurfaceKHR", CreateSurface),
   ENTRY("vkCreateWaylandSurfaceKHR", CreateSurface),
   ENTRY("vkCreateHeadlessSurfaceEXT", CreateSurface),
   ENTRY("vkDestroySurfaceKHR", DestroySurface),
   ENTRY("vkGetPhysicalDeviceSurfaceSupportKHR", GetSurfaceSupport),
   ENTRY("vkGetPhysicalDeviceSurfaceCapabilitiesKHR", GetSurfaceCapabilities),
   ENTRY("vkGetPhysicalDeviceSurfaceCapabilities2KHR", GetSurfaceCapabilities2),
   ENTRY("vkGetPhysicalDeviceSurfaceFormatsKHR", GetSurfaceFormats),
   ENTRY("vkGetPhysicalDeviceSurfaceFormats2KHR", GetSurfaceFormats2),
   ENTRY("vkGetPhysicalDeviceSurfacePresentModesKHR", GetPresentModes),
   ENTRY("vkGetPhysicalDevicePresentRectanglesKHR", GetPresentRectangles),
}, device_entries[] = {
   ENTRY("vkGetDeviceProcAddr", device_proc),
   ENTRY("vkDestroyDevice", DestroyDevice),
   ENTRY("vkCreateSwapchainKHR", CreateSwapchain),
   ENTRY("vkDestroySwapchainKHR", DestroySwapchain),
   ENTRY("vkGetSwapchainImagesKHR", GetSwapchainImages),
   ENTRY("vkAcquireNextImageKHR", AcquireNextImage),
   ENTRY("vkAcquireNextImage2KHR", AcquireNextImage2),
   ENTRY("vkQueuePresentKHR", QueuePresent),
   ENTRY("vkGetDeviceGroupSurfacePresentModesKHR", GetGroupPresentModes),
};

#define FIND(entries) \
   for (size_t i = 0; i < sizeof(entries) / sizeof(entries[0]); i++) \
      if (!strcmp(entries[i].name, name)) \
         return entries[i].function

static PFN_vkVoidFunction VKAPI_CALL device_proc(VkDevice device, const char *name)
{
   FIND(device_entries);
   struct device *known = device_of(device);
   return known ? known->proc(device, name) : NULL;
}

static PFN_vkVoidFunction VKAPI_CALL instance_proc(VkInstance instance, const char *name)
{
   FIND(instance_entries);
   FIND(device_entries);
   struct instance *known = instance ? instance_of(instance) : NULL;
   return known ? known->proc(instance, name) : NULL;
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
