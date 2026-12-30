/* Tests for native/stage/tvframes.c with a stand-in Vulkan driver and a stand-in stage.
 *
 * The stage answers from a thread, over a real socket, as native/stage/tvstage.c does: it
 * keeps the last picture and gives back the one before.
 */

#include "../../native/stage/tvframes.c"

#include <fcntl.h>
#include <sys/stat.h>

#define CHECK(what) do { \
      if (!(what)) { \
         fprintf(stderr, "%s:%d: not true: %s\n", __FILE__, __LINE__, #what); exit(1); } \
   } while (0)

/* --- The driver below the layer -------------------------------------------- */

/* Handles that belong together start with the same pointer. */
static int instance_table, device_table;
static struct { void *table; } the_instance = { &instance_table }, the_gpu = { &instance_table },
                               the_device = { &device_table }, the_queue = { &device_table };

static int made_objects, gone_objects, submits, signalled;
static uint32_t asked_version, asked_count;
static char asked_names[8][VK_MAX_EXTENSION_NAME_SIZE];
static uint64_t next_handle = 0x100;
static bool no_memory;

static VkResult make(void *handle)
{
   if (no_memory)
      return VK_ERROR_OUT_OF_DEVICE_MEMORY;
   made_objects++;
   memcpy(handle, &next_handle, sizeof(next_handle));
   next_handle++;
   return VK_SUCCESS;
}

static VkResult VKAPI_CALL fake_create_instance(const VkInstanceCreateInfo *info,
      const VkAllocationCallbacks *a, VkInstance *made)
{
   (void)a;
   asked_version = info->pApplicationInfo->apiVersion;
   *made = (VkInstance)&the_instance;
   return VK_SUCCESS;
}

static VkResult VKAPI_CALL fake_create_device(VkPhysicalDevice gpu,
      const VkDeviceCreateInfo *info, const VkAllocationCallbacks *a, VkDevice *made)
{
   (void)gpu; (void)a;
   asked_count = info->enabledExtensionCount;
   for (uint32_t i = 0; i < asked_count && i < 8; i++)
      snprintf(asked_names[i], sizeof(asked_names[i]), "%s", info->ppEnabledExtensionNames[i]);
   *made = (VkDevice)&the_device;
   return VK_SUCCESS;
}

static void VKAPI_CALL fake_destroy_instance(VkInstance i, const VkAllocationCallbacks *a)
{ (void)i; (void)a; }
static void VKAPI_CALL fake_destroy_device(VkDevice d, const VkAllocationCallbacks *a)
{ (void)d; (void)a; }

static VkResult VKAPI_CALL fake_extensions(VkPhysicalDevice gpu, const char *layer,
      uint32_t *count, VkExtensionProperties *items)
{
   static const char *const names[] = { "VK_KHR_swapchain", "VK_KHR_present_wait", "VK_KHR_other" };
   (void)gpu; (void)layer;
   for (uint32_t i = 0; items && i < 3; i++)
      snprintf(items[i].extensionName, sizeof(items[i].extensionName), "%s", names[i]);
   *count = 3;
   return VK_SUCCESS;
}

static void VKAPI_CALL fake_memory_kinds(VkPhysicalDevice gpu,
                                         VkPhysicalDeviceMemoryProperties *kinds)
{
   (void)gpu;
   *kinds = (VkPhysicalDeviceMemoryProperties){ .memoryTypeCount = 2,
      .memoryTypes = { { 0 }, { VK_MEMORY_PROPERTY_DEVICE_LOCAL_BIT, 0 } } };
}

static VkResult VKAPI_CALL fake_image(VkDevice d, const VkImageCreateInfo *info,
      const VkAllocationCallbacks *a, VkImage *made)
{ (void)d; (void)info; (void)a; return make(made); }
static void VKAPI_CALL fake_image_needs(VkDevice d, VkImage image, VkMemoryRequirements *needs)
{ (void)d; (void)image; *needs = (VkMemoryRequirements){ 4096, 1, 3 }; }
static VkResult VKAPI_CALL fake_allocate(VkDevice d, const VkMemoryAllocateInfo *info,
      const VkAllocationCallbacks *a, VkDeviceMemory *made)
{
   (void)d; (void)a;
   CHECK(info->memoryTypeIndex == 1 && info->allocationSize == 4096);
   return make(made);
}
static VkResult VKAPI_CALL fake_bind(VkDevice d, VkImage i, VkDeviceMemory m, VkDeviceSize at)
{ (void)d; (void)i; (void)m; (void)at; return VK_SUCCESS; }
static VkResult VKAPI_CALL fake_memory_file(VkDevice d, const VkMemoryGetFdInfoKHR *info, int *file)
{
   (void)d; (void)info;
   *file = open("/dev/null", O_RDONLY | O_CLOEXEC);
   return VK_SUCCESS;
}
static VkResult VKAPI_CALL fake_fence(VkDevice d, const VkFenceCreateInfo *info,
      const VkAllocationCallbacks *a, VkFence *made)
{ (void)d; (void)info; (void)a; return make(made); }

/* Vulkan takes "nothing" here, and does nothing. */
#define DESTROY(name, type) \
   static void VKAPI_CALL name(VkDevice d, type thing, const VkAllocationCallbacks *a) \
   { (void)d; (void)a; gone_objects += thing != VK_NULL_HANDLE; }
DESTROY(fake_destroy_image, VkImage)
DESTROY(fake_free, VkDeviceMemory)
DESTROY(fake_destroy_fence, VkFence)

static VkResult VKAPI_CALL fake_submit(VkQueue q, uint32_t n, const VkSubmitInfo *s, VkFence f)
{ (void)q; (void)n; (void)s; (void)f; submits++; return VK_SUCCESS; }
static VkResult VKAPI_CALL fake_wait(VkDevice d, uint32_t n, const VkFence *f, VkBool32 all,
                                     uint64_t time)
{ (void)d; (void)n; (void)f; (void)all; (void)time; return VK_SUCCESS; }
static VkResult VKAPI_CALL fake_reset(VkDevice d, uint32_t n, const VkFence *f)
{ (void)d; (void)n; (void)f; return VK_SUCCESS; }
static VkResult VKAPI_CALL fake_signal(VkDevice d, const VkImportSemaphoreFdInfoKHR *info)
{ (void)d; CHECK(info->fd == -1); signalled++; return VK_SUCCESS; }
static VkResult VKAPI_CALL fake_signal_fence(VkDevice d, const VkImportFenceFdInfoKHR *info)
{ (void)d; CHECK(info->fd == -1); signalled++; return VK_SUCCESS; }

static PFN_vkVoidFunction fake_proc(const char *name)
{
   static const struct { const char *name; PFN_vkVoidFunction function; } all[] = {
      ENTRY("vkCreateInstance", fake_create_instance),
      ENTRY("vkDestroyInstance", fake_destroy_instance),
      ENTRY("vkCreateDevice", fake_create_device),
      ENTRY("vkDestroyDevice", fake_destroy_device),
      ENTRY("vkEnumerateDeviceExtensionProperties", fake_extensions),
      ENTRY("vkGetPhysicalDeviceMemoryProperties", fake_memory_kinds),
      ENTRY("vkCreateImage", fake_image),
      ENTRY("vkGetImageMemoryRequirements", fake_image_needs),
      ENTRY("vkAllocateMemory", fake_allocate),
      ENTRY("vkBindImageMemory", fake_bind),
      ENTRY("vkGetMemoryFdKHR", fake_memory_file),
      ENTRY("vkCreateFence", fake_fence),
      ENTRY("vkDestroyImage", fake_destroy_image),
      ENTRY("vkFreeMemory", fake_free),
      ENTRY("vkDestroyFence", fake_destroy_fence),
      ENTRY("vkQueueSubmit", fake_submit),
      ENTRY("vkWaitForFences", fake_wait),
      ENTRY("vkResetFences", fake_reset),
      ENTRY("vkImportSemaphoreFdKHR", fake_signal),
      ENTRY("vkImportFenceFdKHR", fake_signal_fence),
   };
   FIND(all);
   return NULL;
}

static PFN_vkVoidFunction VKAPI_CALL fake_instance_proc(VkInstance i, const char *name)
{ (void)i; return fake_proc(name); }
static PFN_vkVoidFunction VKAPI_CALL fake_device_proc(VkDevice d, const char *name)
{ (void)d; return fake_proc(name); }

/* --- The stage -------------------------------------------------------------- */

static struct
{
   pthread_mutex_t lock;
   int listener;
   int conversations, chains, frames, ends;
   struct stage_message chain; /* The last one. */
   uint32_t files, shown;
   bool hang_up;      /* At the next picture. */
   long wait_ms;      /* How long the TV takes for each picture. */
} tv = { .lock = PTHREAD_MUTEX_INITIALIZER, .shown = NO_IMAGE };

#define LOCKED(what) do { \
      pthread_mutex_lock(&tv.lock); what; pthread_mutex_unlock(&tv.lock); \
   } while (0)

static void *run_stage(void *nothing)
{
   (void)nothing;
   int talk;
   while ((talk = accept(tv.listener, NULL, NULL)) >= 0)
   {
      LOCKED(tv.conversations++);
      struct stage_message told;
      int files[STAGE_IMAGES];
      uint32_t got;
      while (!stage_receive(talk, &told, files, &got))
      {
         struct stage_message answer = { .kind = STAGE_GO, .image = NO_IMAGE };
         struct stat known;
         for (uint32_t i = 0; i < got; i++)
         {
            CHECK(!fstat(files[i], &known));
            close(files[i]);
         }
         bool hang_up = false;
         long wait_ms = 0;
         pthread_mutex_lock(&tv.lock);
         if (told.kind == STAGE_CHAIN)
         {
            tv.chains++;
            tv.chain = told;
            tv.files = got;
            tv.shown = NO_IMAGE;
         }
         else if (told.kind == STAGE_FRAME)
         {
            hang_up = tv.hang_up;
            wait_ms = tv.wait_ms;
            answer.image = tv.shown;
            tv.shown = told.image;
         }
         else
            tv.ends++;
         pthread_mutex_unlock(&tv.lock);
         if (hang_up)
            break;
         usleep((useconds_t)wait_ms * 1000);
         if (told.kind == STAGE_FRAME)
            LOCKED(tv.frames++);
         CHECK(!stage_send(talk, &answer, NULL, 0));
      }
      close(talk);
   }
   return NULL;
}

/* --- The game --------------------------------------------------------------- */

static VkDevice device;

static VkResult make_chain(uint32_t images, VkSwapchainKHR old, VkSwapchainKHR *made)
{
   VkSwapchainCreateInfoKHR info = { .sType = VK_STRUCTURE_TYPE_SWAPCHAIN_CREATE_INFO_KHR,
      .surface = THE_SURFACE, .minImageCount = images, .imageFormat = VK_FORMAT_B8G8R8A8_UNORM,
      .imageExtent = { 640, 480 }, .imageUsage = VK_IMAGE_USAGE_COLOR_ATTACHMENT_BIT,
      .oldSwapchain = old };
   return CreateSwapchain(device, &info, NULL, made);
}

static VkResult take(VkSwapchainKHR from, uint64_t wait, uint32_t *image)
{
   return AcquireNextImage(device, from, wait, (VkSemaphore)(uintptr_t)5, VK_NULL_HANDLE, image);
}

static VkResult give(VkSwapchainKHR to, uint32_t image)
{
   VkPresentInfoKHR info = { .sType = VK_STRUCTURE_TYPE_PRESENT_INFO_KHR, .swapchainCount = 1,
                             .pSwapchains = &to, .pImageIndices = &image };
   return QueuePresent((VkQueue)&the_queue, &info);
}

static VkInstance open_instance(void)
{
   VkLayerInstanceLink next = { .pfnNextGetInstanceProcAddr = fake_instance_proc };
   VkLayerInstanceCreateInfo link = { .sType = VK_STRUCTURE_TYPE_LOADER_INSTANCE_CREATE_INFO,
      .function = VK_LAYER_LINK_INFO, .u.pLayerInfo = &next };
   VkApplicationInfo old = { .sType = VK_STRUCTURE_TYPE_APPLICATION_INFO,
                             .apiVersion = VK_API_VERSION_1_0 };
   VkInstanceCreateInfo info = { .sType = VK_STRUCTURE_TYPE_INSTANCE_CREATE_INFO, .pNext = &link,
                                 .pApplicationInfo = &old };
   VkInstance made;
   CHECK(CreateInstance(&info, NULL, &made) == VK_SUCCESS);
   CHECK(asked_version == VK_API_VERSION_1_1);
   return made;
}

static void open_device(void)
{
   VkLayerDeviceLink next = { .pfnNextGetInstanceProcAddr = fake_instance_proc,
                              .pfnNextGetDeviceProcAddr = fake_device_proc };
   VkLayerDeviceCreateInfo link = { .sType = VK_STRUCTURE_TYPE_LOADER_DEVICE_CREATE_INFO,
      .function = VK_LAYER_LINK_INFO, .u.pLayerInfo = &next };
   const char *names[] = { "VK_KHR_swapchain", VK_KHR_EXTERNAL_FENCE_FD_EXTENSION_NAME };
   VkDeviceCreateInfo info = { .sType = VK_STRUCTURE_TYPE_DEVICE_CREATE_INFO, .pNext = &link,
      .enabledExtensionCount = 2, .ppEnabledExtensionNames = names };
   CHECK(CreateDevice((VkPhysicalDevice)&the_gpu, &info, NULL, &device) == VK_SUCCESS);
   /* What the layer needs is added, and nothing twice. */
   CHECK(asked_count == 4);
   for (uint32_t i = 0; i < asked_count; i++)
      for (uint32_t j = 0; j < i; j++)
         CHECK(strcmp(asked_names[i], asked_names[j]));
}

static void the_monitor(void)
{
   VkSurfaceCapabilitiesKHR able;
   CHECK(GetSurfaceCapabilities((VkPhysicalDevice)&the_gpu, THE_SURFACE, &able) == VK_SUCCESS);
   CHECK(able.currentExtent.width == 1280 && able.currentExtent.height == 960);
   CHECK(able.minImageCount == 3 && able.maxImageCount == STAGE_IMAGES);
   uint32_t count = 0;
   VkExtensionProperties items[3];
   VkPhysicalDevice gpu = (VkPhysicalDevice)&the_gpu;
   CHECK(EnumerateDeviceExtensions(gpu, NULL, &count, NULL) == VK_SUCCESS && count == 2);
   CHECK(EnumerateDeviceExtensions(gpu, NULL, &count, items) == VK_SUCCESS && count == 2);
   CHECK(!strcmp(items[0].extensionName, "VK_KHR_swapchain"));
   CHECK(!strcmp(items[1].extensionName, "VK_KHR_other"));
   count = 1;
   CHECK(EnumerateDeviceExtensions(gpu, NULL, &count, items) == VK_INCOMPLETE && count == 1);
}

static void pictures_go_round(void)
{
   VkSwapchainKHR chain;
   uint32_t image, second, third, none;
   CHECK(make_chain(2, VK_NULL_HANDLE, &chain) == VK_SUCCESS);
   LOCKED({
      CHECK(tv.chains == 1 && tv.files == 3 && tv.chain.count == 3);
      CHECK(tv.chain.width == 640 && tv.chain.height == 480 && tv.chain.size == 4096);
      CHECK(tv.chain.format == VK_FORMAT_B8G8R8A8_UNORM);
      CHECK(tv.chain.usage & VK_IMAGE_USAGE_SAMPLED_BIT);
      tv.wait_ms = 30;
   });
   CHECK(take(chain, UINT64_MAX, &image) == VK_SUCCESS && image == 0 && signalled == 1);

   /* The game waits in here until the TV is ready for the next picture. */
   CHECK(give(chain, image) == VK_SUCCESS && submits == 1);
   LOCKED(CHECK(tv.frames == 1 && tv.shown == 0); tv.wait_ms = 0);

   /* The TV still shows the first, so only two are free. */
   CHECK(take(chain, 0, &second) == VK_SUCCESS && second == 1);
   CHECK(take(chain, 0, &third) == VK_SUCCESS && third == 2);
   CHECK(take(chain, 0, &none) == VK_NOT_READY);
   CHECK(take(chain, 1000000, &none) == VK_TIMEOUT);

   /* The second takes the place of the first, which is free again. */
   CHECK(give(chain, second) == VK_SUCCESS);
   CHECK(take(chain, 0, &image) == VK_SUCCESS && image == 0);
   for (int i = 0; i < 20; i++)
   {
      CHECK(give(chain, image) == VK_SUCCESS);
      CHECK(take(chain, 0, &image) == VK_SUCCESS);
   }
   DestroySwapchain(device, chain, NULL);
   LOCKED(CHECK(tv.ends == 1 && tv.conversations == 1));
   CHECK(made_objects && made_objects == gone_objects);
}

static void a_lost_stage_can_come_back(void)
{
   VkSwapchainKHR first, second;
   uint32_t image;
   CHECK(make_chain(3, VK_NULL_HANDLE, &first) == VK_SUCCESS);
   CHECK(take(first, 0, &image) == VK_SUCCESS);
   LOCKED(tv.hang_up = true);
   CHECK(give(first, image) == VK_ERROR_SURFACE_LOST_KHR);
   LOCKED(tv.hang_up = false);
   /* The game makes a new set of pictures then. */
   CHECK(make_chain(3, first, &second) == VK_SUCCESS);
   DestroySwapchain(device, first, NULL);
   CHECK(take(second, 0, &image) == VK_SUCCESS);
   CHECK(give(second, image) == VK_SUCCESS);
   LOCKED(CHECK(tv.conversations == 2));
   DestroySwapchain(device, second, NULL);
   CHECK(made_objects == gone_objects);
}

static void without_memory(void)
{
   VkSwapchainKHR chain;
   no_memory = true;
   CHECK(make_chain(3, VK_NULL_HANDLE, &chain) == VK_ERROR_INITIALIZATION_FAILED);
   no_memory = false;
   CHECK(made_objects == gone_objects);
}

int main(void)
{
   char folder[] = "/tmp/tubeplay-frames-XXXXXX", path[64];
   CHECK(mkdtemp(folder));
   snprintf(path, sizeof(path), "%s/stage", folder);
   setenv("TUBEPLAY_STAGE", path, 1);
   setenv("TUBEPLAY_STAGE_SIZE", "1280x960", 1);

   VkInstance instance = open_instance();
   open_device();
   the_monitor();
   VkSwapchainKHR chain;
   CHECK(make_chain(3, VK_NULL_HANDLE, &chain) == VK_ERROR_INITIALIZATION_FAILED);

   struct sockaddr_un address = { .sun_family = AF_UNIX };
   snprintf(address.sun_path, sizeof(address.sun_path), "%s", path);
   tv.listener = socket(AF_UNIX, SOCK_SEQPACKET | SOCK_CLOEXEC, 0);
   CHECK(!bind(tv.listener, (struct sockaddr *)&address, sizeof(address)));
   CHECK(!listen(tv.listener, 1));
   pthread_t thread;
   CHECK(!pthread_create(&thread, NULL, run_stage, NULL));

   pictures_go_round();
   a_lost_stage_can_come_back();
   without_memory();

   shutdown(tv.listener, SHUT_RDWR);
   close(stage);
   pthread_join(thread, NULL);
   close(tv.listener);
   DestroyDevice(device, NULL);
   DestroyInstance(instance, NULL);
   CHECK(!device_of(&the_device) && !instance_of(&the_instance));
   unlink(path);
   rmdir(folder);
   return 0;
}
