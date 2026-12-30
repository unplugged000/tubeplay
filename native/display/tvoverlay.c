/* Draws tubeplay's in-game menu over RetroArch and captures game screenshots.
 *
 * This is a Vulkan layer that sits above either native/display/tvlease.c (borrowed TV)
 * or the compositor's Vulkan WSI (desktop / simtv). During gameplay, it checks
 * two atomics in a shared memory file and passes vkQueuePresentKHR straight
 * through without touching the GPU.
 *
 * When tubeplay opens its in-game menu, this layer:
 *   1. Captures the clean game frame from the swapchain image into a 160x120
 *      RGBA buffer in the shared file (before drawing the menu over it).
 *   2. Clears the swapchain image and blits tubeplay's 320x240 RGBA menu into
 *      the player's picture area with nearest-neighbour scaling.
 *
 *   TUBEPLAY_OVERLAY   path to the shared memory file (struct overlay_shm)
 */

#define _GNU_SOURCE
#include <fcntl.h>
#include <stdbool.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/mman.h>
#include <sys/stat.h>
#include <unistd.h>
#include <vulkan/vk_layer.h>
#include <vulkan/vulkan.h>

#define EXPORT __attribute__((visibility("default")))

#define OVERLAY_MAGIC 0x54504F56u /* "TPOV" */
#define OVERLAY_W 320u
#define OVERLAY_H 240u
#define CAPTURE_W 160u
#define CAPTURE_H 120u
#define MENU_BYTES (OVERLAY_W * OVERLAY_H * 4u)
#define CAPTURE_BYTES (CAPTURE_W * CAPTURE_H * 4u)

#define MAX_SWAP_IMAGES 8
#define SLOT_COUNT 4
#define MAX_WAITS 8

struct overlay_shm
{
   uint32_t magic;
   uint32_t visible;
   uint32_t generation;
   uint32_t menu_x;
   uint32_t menu_y;
   uint32_t menu_w;
   uint32_t menu_h;
   uint32_t capture_req;
   uint32_t capture_gen;
   uint32_t capture_x;
   uint32_t capture_y;
   uint32_t capture_w;
   uint32_t capture_h;
   uint32_t core_frames;
   uint32_t reserved[2];
   uint8_t menu_pixels[MENU_BYTES];
   uint8_t capture_pixels[CAPTURE_BYTES];
};

static struct overlay_shm *shm;

static void open_shm(void)
{
   if (shm)
      return;
   const char *path = getenv("TUBEPLAY_OVERLAY");
   if (!path || !*path)
      return;
   int fd = open(path, O_RDWR | O_CLOEXEC);
   if (fd < 0)
      return;
   struct stat st;
   if (fstat(fd, &st) == 0 && (size_t)st.st_size >= sizeof(*shm))
   {
      void *mapped = mmap(NULL, sizeof(*shm), PROT_READ | PROT_WRITE, MAP_SHARED, fd, 0);
      if (mapped != MAP_FAILED)
      {
         struct overlay_shm *candidate = mapped;
         if (candidate->magic == OVERLAY_MAGIC)
            shm = candidate;
         else
            munmap(mapped, sizeof(*shm));
      }
   }
   close(fd);
}

/* --- Vulkan state ----------------------------------------------------------- */

static PFN_vkGetInstanceProcAddr next_instance_proc;
static PFN_vkGetDeviceProcAddr next_device_proc;
static VkInstance the_instance;
static VkPhysicalDevice the_gpu;
static VkDevice the_device;
static uint32_t the_family;

#define INSTANCE(name) ((PFN_##name)next_instance_proc(the_instance, #name))
#define DEVICE(name) ((PFN_##name)next_device_proc(the_device, #name))

static struct
{
   PFN_vkDestroyDevice destroy_device;
   PFN_vkCreateSwapchainKHR create_swapchain;
   PFN_vkDestroySwapchainKHR destroy_swapchain;
   PFN_vkGetSwapchainImagesKHR get_swapchain_images;
   PFN_vkQueuePresentKHR present;
   PFN_vkQueueSubmit queue_submit;
   PFN_vkDeviceWaitIdle device_wait_idle;
   PFN_vkCreateCommandPool create_command_pool;
   PFN_vkDestroyCommandPool destroy_command_pool;
   PFN_vkAllocateCommandBuffers allocate_command_buffers;
   PFN_vkBeginCommandBuffer begin_command_buffer;
   PFN_vkEndCommandBuffer end_command_buffer;
   PFN_vkResetCommandBuffer reset_command_buffer;
   PFN_vkCreateFence create_fence;
   PFN_vkDestroyFence destroy_fence;
   PFN_vkWaitForFences wait_fences;
   PFN_vkResetFences reset_fences;
   PFN_vkCreateSemaphore create_semaphore;
   PFN_vkDestroySemaphore destroy_semaphore;
   PFN_vkCreateImage create_image;
   PFN_vkDestroyImage destroy_image;
   PFN_vkGetImageMemoryRequirements image_mem_req;
   PFN_vkBindImageMemory bind_image_memory;
   PFN_vkCreateBuffer create_buffer;
   PFN_vkDestroyBuffer destroy_buffer;
   PFN_vkGetBufferMemoryRequirements buffer_mem_req;
   PFN_vkBindBufferMemory bind_buffer_memory;
   PFN_vkAllocateMemory allocate_memory;
   PFN_vkFreeMemory free_memory;
   PFN_vkMapMemory map_memory;
   PFN_vkUnmapMemory unmap_memory;
   PFN_vkCmdPipelineBarrier cmd_barrier;
   PFN_vkCmdClearColorImage cmd_clear;
   PFN_vkCmdBlitImage cmd_blit;
   PFN_vkCmdCopyBufferToImage cmd_copy_buf_to_img;
   PFN_vkCmdCopyImageToBuffer cmd_copy_img_to_buf;
} below;

static struct
{
   VkSwapchainKHR handle;
   VkExtent2D extent;
   VkFormat format;
   bool can_src, can_dst;
   uint32_t count;
   VkImage images[MAX_SWAP_IMAGES];
} swap;

struct slot
{
   VkCommandBuffer cmd;
   VkFence fence;
   VkSemaphore done;
};

static struct
{
   bool ready, failed;
   VkFormat image_format;
   VkCommandPool pool;
   struct slot slots[SLOT_COUNT];
   uint32_t turn;
   VkFence last_upload_fence;

   VkImage menu_image;
   VkDeviceMemory menu_image_mem;
   VkBuffer menu_staging;
   VkDeviceMemory menu_staging_mem;
   void *menu_staging_ptr;
   bool menu_initialized;
   uint32_t uploaded_gen;

   VkImage capture_image;
   VkDeviceMemory capture_image_mem;
   VkBuffer capture_staging;
   VkDeviceMemory capture_staging_mem;
   void *capture_staging_ptr;
} ov;

static bool is_srgb_format(VkFormat format)
{
   switch (format)
   {
      case VK_FORMAT_R8G8B8A8_SRGB:
      case VK_FORMAT_B8G8R8A8_SRGB:
      case VK_FORMAT_A8B8G8R8_SRGB_PACK32:
         return true;
      default:
         return false;
   }
}

static uint32_t find_memory_type(uint32_t bits, VkMemoryPropertyFlags wanted)
{
   VkPhysicalDeviceMemoryProperties props;
   INSTANCE(vkGetPhysicalDeviceMemoryProperties)(the_gpu, &props);
   for (uint32_t i = 0; i < props.memoryTypeCount; i++)
      if ((bits & (1u << i)) && (props.memoryTypes[i].propertyFlags & wanted) == wanted)
         return i;
   return UINT32_MAX;
}

static bool make_image(uint32_t w, uint32_t h, VkFormat format, VkImage *image, VkDeviceMemory *mem)
{
   VkImageCreateInfo info = {
      .sType = VK_STRUCTURE_TYPE_IMAGE_CREATE_INFO,
      .imageType = VK_IMAGE_TYPE_2D,
      .format = format,
      .extent = { w, h, 1 },
      .mipLevels = 1,
      .arrayLayers = 1,
      .samples = VK_SAMPLE_COUNT_1_BIT,
      .tiling = VK_IMAGE_TILING_OPTIMAL,
      .usage = VK_IMAGE_USAGE_TRANSFER_DST_BIT | VK_IMAGE_USAGE_TRANSFER_SRC_BIT,
      .sharingMode = VK_SHARING_MODE_EXCLUSIVE,
      .initialLayout = VK_IMAGE_LAYOUT_UNDEFINED,
   };
   if (below.create_image(the_device, &info, NULL, image) != VK_SUCCESS)
      return false;
   VkMemoryRequirements req;
   below.image_mem_req(the_device, *image, &req);
   uint32_t type = find_memory_type(req.memoryTypeBits, VK_MEMORY_PROPERTY_DEVICE_LOCAL_BIT);
   if (type == UINT32_MAX)
      type = find_memory_type(req.memoryTypeBits, 0);
   if (type == UINT32_MAX)
      return false;
   VkMemoryAllocateInfo alloc = {
      .sType = VK_STRUCTURE_TYPE_MEMORY_ALLOCATE_INFO,
      .allocationSize = req.size,
      .memoryTypeIndex = type,
   };
   if (below.allocate_memory(the_device, &alloc, NULL, mem) != VK_SUCCESS)
      return false;
   return below.bind_image_memory(the_device, *image, *mem, 0) == VK_SUCCESS;
}

static bool make_staging(VkDeviceSize size, VkBufferUsageFlags usage, VkBuffer *buf,
                         VkDeviceMemory *mem, void **mapped)
{
   VkBufferCreateInfo info = {
      .sType = VK_STRUCTURE_TYPE_BUFFER_CREATE_INFO,
      .size = size,
      .usage = usage,
      .sharingMode = VK_SHARING_MODE_EXCLUSIVE,
   };
   if (below.create_buffer(the_device, &info, NULL, buf) != VK_SUCCESS)
      return false;
   VkMemoryRequirements req;
   below.buffer_mem_req(the_device, *buf, &req);
   VkMemoryPropertyFlags flags =
      VK_MEMORY_PROPERTY_HOST_VISIBLE_BIT | VK_MEMORY_PROPERTY_HOST_COHERENT_BIT;
   uint32_t type = find_memory_type(req.memoryTypeBits, flags);
   if (type == UINT32_MAX)
      return false;
   VkMemoryAllocateInfo alloc = {
      .sType = VK_STRUCTURE_TYPE_MEMORY_ALLOCATE_INFO,
      .allocationSize = req.size,
      .memoryTypeIndex = type,
   };
   if (below.allocate_memory(the_device, &alloc, NULL, mem) != VK_SUCCESS)
      return false;
   if (below.bind_buffer_memory(the_device, *buf, *mem, 0) != VK_SUCCESS)
      return false;
   return below.map_memory(the_device, *mem, 0, size, 0, mapped) == VK_SUCCESS;
}

static void destroy_overlay_resources(void)
{
   if (!the_device)
      return;
   if (ov.ready || ov.pool || ov.menu_image || ov.capture_image || ov.menu_staging
       || ov.capture_staging)
      below.device_wait_idle(the_device);
   for (int i = 0; i < SLOT_COUNT; i++)
   {
      if (ov.slots[i].fence)
         below.destroy_fence(the_device, ov.slots[i].fence, NULL);
      if (ov.slots[i].done)
         below.destroy_semaphore(the_device, ov.slots[i].done, NULL);
   }
   if (ov.pool)
      below.destroy_command_pool(the_device, ov.pool, NULL);
   if (ov.menu_staging_ptr && ov.menu_staging_mem)
      below.unmap_memory(the_device, ov.menu_staging_mem);
   if (ov.capture_staging_ptr && ov.capture_staging_mem)
      below.unmap_memory(the_device, ov.capture_staging_mem);
   if (ov.menu_staging)
      below.destroy_buffer(the_device, ov.menu_staging, NULL);
   if (ov.menu_staging_mem)
      below.free_memory(the_device, ov.menu_staging_mem, NULL);
   if (ov.capture_staging)
      below.destroy_buffer(the_device, ov.capture_staging, NULL);
   if (ov.capture_staging_mem)
      below.free_memory(the_device, ov.capture_staging_mem, NULL);
   if (ov.menu_image)
      below.destroy_image(the_device, ov.menu_image, NULL);
   if (ov.menu_image_mem)
      below.free_memory(the_device, ov.menu_image_mem, NULL);
   if (ov.capture_image)
      below.destroy_image(the_device, ov.capture_image, NULL);
   if (ov.capture_image_mem)
      below.free_memory(the_device, ov.capture_image_mem, NULL);
   memset(&ov, 0, sizeof(ov));
}

static bool ensure_overlay_resources(VkFormat swap_format)
{
   VkFormat wanted = is_srgb_format(swap_format) ? VK_FORMAT_R8G8B8A8_SRGB
                                                 : VK_FORMAT_R8G8B8A8_UNORM;
   if (ov.failed)
      return false;
   if (ov.ready && ov.image_format == wanted)
      return true;
   if (ov.ready)
      destroy_overlay_resources();

   ov.image_format = wanted;
   VkCommandPoolCreateInfo pool_info = {
      .sType = VK_STRUCTURE_TYPE_COMMAND_POOL_CREATE_INFO,
      .flags = VK_COMMAND_POOL_CREATE_RESET_COMMAND_BUFFER_BIT,
      .queueFamilyIndex = the_family,
   };
   if (below.create_command_pool(the_device, &pool_info, NULL, &ov.pool) != VK_SUCCESS)
      goto fail;

   VkCommandBuffer cmds[SLOT_COUNT] = { 0 };
   VkCommandBufferAllocateInfo alloc_info = {
      .sType = VK_STRUCTURE_TYPE_COMMAND_BUFFER_ALLOCATE_INFO,
      .commandPool = ov.pool,
      .level = VK_COMMAND_BUFFER_LEVEL_PRIMARY,
      .commandBufferCount = SLOT_COUNT,
   };
   if (below.allocate_command_buffers(the_device, &alloc_info, cmds) != VK_SUCCESS)
      goto fail;

   VkFenceCreateInfo fence_info = {
      .sType = VK_STRUCTURE_TYPE_FENCE_CREATE_INFO,
      .flags = VK_FENCE_CREATE_SIGNALED_BIT,
   };
   VkSemaphoreCreateInfo sem_info = { .sType = VK_STRUCTURE_TYPE_SEMAPHORE_CREATE_INFO };
   for (int i = 0; i < SLOT_COUNT; i++)
   {
      ov.slots[i].cmd = cmds[i];
      if (below.create_fence(the_device, &fence_info, NULL, &ov.slots[i].fence) != VK_SUCCESS
          || below.create_semaphore(the_device, &sem_info, NULL, &ov.slots[i].done) != VK_SUCCESS)
         goto fail;
   }

   if (!make_image(OVERLAY_W, OVERLAY_H, wanted, &ov.menu_image, &ov.menu_image_mem)
       || !make_staging(MENU_BYTES, VK_BUFFER_USAGE_TRANSFER_SRC_BIT, &ov.menu_staging,
                        &ov.menu_staging_mem, &ov.menu_staging_ptr)
       || !make_image(CAPTURE_W, CAPTURE_H, wanted, &ov.capture_image, &ov.capture_image_mem)
       || !make_staging(CAPTURE_BYTES, VK_BUFFER_USAGE_TRANSFER_DST_BIT, &ov.capture_staging,
                        &ov.capture_staging_mem, &ov.capture_staging_ptr))
      goto fail;

   ov.ready = true;
   return true;

fail:
   destroy_overlay_resources();
   ov.failed = true;
   return false;
}

static void barrier_image(VkCommandBuffer cmd, VkImage image, VkImageLayout old_layout,
                          VkImageLayout new_layout, VkAccessFlags src_access,
                          VkAccessFlags dst_access, VkPipelineStageFlags src_stage,
                          VkPipelineStageFlags dst_stage)
{
   VkImageMemoryBarrier barrier = {
      .sType = VK_STRUCTURE_TYPE_IMAGE_MEMORY_BARRIER,
      .srcAccessMask = src_access,
      .dstAccessMask = dst_access,
      .oldLayout = old_layout,
      .newLayout = new_layout,
      .srcQueueFamilyIndex = VK_QUEUE_FAMILY_IGNORED,
      .dstQueueFamilyIndex = VK_QUEUE_FAMILY_IGNORED,
      .image = image,
      .subresourceRange = { VK_IMAGE_ASPECT_COLOR_BIT, 0, 1, 0, 1 },
   };
   below.cmd_barrier(cmd, src_stage, dst_stage, 0, 0, NULL, 0, NULL, 1, &barrier);
}

static void clamp_rect(uint32_t x, uint32_t y, uint32_t w, uint32_t h, VkExtent2D extent,
                       int32_t *x0, int32_t *y0, int32_t *x1, int32_t *y1)
{
   if (w == 0 || h == 0 || x >= extent.width || y >= extent.height)
   {
      *x0 = 0;
      *y0 = 0;
      *x1 = (int32_t)extent.width;
      *y1 = (int32_t)extent.height;
      return;
   }
   uint32_t max_w = extent.width - x;
   uint32_t max_h = extent.height - y;
   uint32_t clamped_w = w > max_w ? max_w : w;
   uint32_t clamped_h = h > max_h ? max_h : h;
   *x0 = (int32_t)x;
   *y0 = (int32_t)y;
   *x1 = (int32_t)(x + clamped_w);
   *y1 = (int32_t)(y + clamped_h);
}

/* --- Vulkan hooks ----------------------------------------------------------- */

static VKAPI_ATTR VkResult VKAPI_CALL CreateInstance(const VkInstanceCreateInfo *info,
      const VkAllocationCallbacks *allocator, VkInstance *instance)
{
   open_shm();
   VkLayerInstanceCreateInfo *link = (VkLayerInstanceCreateInfo *)info->pNext;
   while (link && !(link->sType == VK_STRUCTURE_TYPE_LOADER_INSTANCE_CREATE_INFO
                    && link->function == VK_LAYER_LINK_INFO))
      link = (VkLayerInstanceCreateInfo *)link->pNext;
   if (!link)
      return VK_ERROR_INITIALIZATION_FAILED;
   next_instance_proc = link->u.pLayerInfo->pfnNextGetInstanceProcAddr;
   link->u.pLayerInfo = link->u.pLayerInfo->pNext;
   PFN_vkCreateInstance create = (PFN_vkCreateInstance)next_instance_proc(NULL, "vkCreateInstance");
   VkResult result = create(info, allocator, instance);
   if (result == VK_SUCCESS)
      the_instance = *instance;
   return result;
}

static VKAPI_ATTR VkResult VKAPI_CALL CreateDevice(VkPhysicalDevice gpu,
      const VkDeviceCreateInfo *info, const VkAllocationCallbacks *allocator, VkDevice *device)
{
   VkLayerDeviceCreateInfo *link = (VkLayerDeviceCreateInfo *)info->pNext;
   while (link && !(link->sType == VK_STRUCTURE_TYPE_LOADER_DEVICE_CREATE_INFO
                    && link->function == VK_LAYER_LINK_INFO))
      link = (VkLayerDeviceCreateInfo *)link->pNext;
   if (!link)
      return VK_ERROR_INITIALIZATION_FAILED;
   PFN_vkGetInstanceProcAddr instance_proc = link->u.pLayerInfo->pfnNextGetInstanceProcAddr;
   next_device_proc = link->u.pLayerInfo->pfnNextGetDeviceProcAddr;
   link->u.pLayerInfo = link->u.pLayerInfo->pNext;

   PFN_vkCreateDevice create = (PFN_vkCreateDevice)instance_proc(the_instance, "vkCreateDevice");
   VkResult result = create(gpu, info, allocator, device);
   if (result != VK_SUCCESS)
      return result;

   the_gpu = gpu;
   the_device = *device;
   the_family = info->queueCreateInfoCount ? info->pQueueCreateInfos[0].queueFamilyIndex : 0;

   /* Prefer a graphics queue family if multiple were requested. */
   VkQueueFamilyProperties families[16];
   uint32_t fcount = 16;
   INSTANCE(vkGetPhysicalDeviceQueueFamilyProperties)(gpu, &fcount, families);
   for (uint32_t i = 0; i < info->queueCreateInfoCount; i++)
   {
      uint32_t idx = info->pQueueCreateInfos[i].queueFamilyIndex;
      if (idx < fcount && (families[idx].queueFlags & VK_QUEUE_GRAPHICS_BIT))
      {
         the_family = idx;
         break;
      }
   }

   below.destroy_device = DEVICE(vkDestroyDevice);
   below.create_swapchain = DEVICE(vkCreateSwapchainKHR);
   below.destroy_swapchain = DEVICE(vkDestroySwapchainKHR);
   below.get_swapchain_images = DEVICE(vkGetSwapchainImagesKHR);
   below.present = DEVICE(vkQueuePresentKHR);
   below.queue_submit = DEVICE(vkQueueSubmit);
   below.device_wait_idle = DEVICE(vkDeviceWaitIdle);
   below.create_command_pool = DEVICE(vkCreateCommandPool);
   below.destroy_command_pool = DEVICE(vkDestroyCommandPool);
   below.allocate_command_buffers = DEVICE(vkAllocateCommandBuffers);
   below.begin_command_buffer = DEVICE(vkBeginCommandBuffer);
   below.end_command_buffer = DEVICE(vkEndCommandBuffer);
   below.reset_command_buffer = DEVICE(vkResetCommandBuffer);
   below.create_fence = DEVICE(vkCreateFence);
   below.destroy_fence = DEVICE(vkDestroyFence);
   below.wait_fences = DEVICE(vkWaitForFences);
   below.reset_fences = DEVICE(vkResetFences);
   below.create_semaphore = DEVICE(vkCreateSemaphore);
   below.destroy_semaphore = DEVICE(vkDestroySemaphore);
   below.create_image = DEVICE(vkCreateImage);
   below.destroy_image = DEVICE(vkDestroyImage);
   below.image_mem_req = DEVICE(vkGetImageMemoryRequirements);
   below.bind_image_memory = DEVICE(vkBindImageMemory);
   below.create_buffer = DEVICE(vkCreateBuffer);
   below.destroy_buffer = DEVICE(vkDestroyBuffer);
   below.buffer_mem_req = DEVICE(vkGetBufferMemoryRequirements);
   below.bind_buffer_memory = DEVICE(vkBindBufferMemory);
   below.allocate_memory = DEVICE(vkAllocateMemory);
   below.free_memory = DEVICE(vkFreeMemory);
   below.map_memory = DEVICE(vkMapMemory);
   below.unmap_memory = DEVICE(vkUnmapMemory);
   below.cmd_barrier = DEVICE(vkCmdPipelineBarrier);
   below.cmd_clear = DEVICE(vkCmdClearColorImage);
   below.cmd_blit = DEVICE(vkCmdBlitImage);
   below.cmd_copy_buf_to_img = DEVICE(vkCmdCopyBufferToImage);
   below.cmd_copy_img_to_buf = DEVICE(vkCmdCopyImageToBuffer);
   return VK_SUCCESS;
}

static VKAPI_ATTR void VKAPI_CALL DestroyDevice(VkDevice device, const VkAllocationCallbacks *a)
{
   if (device == VK_NULL_HANDLE)
      return;
   PFN_vkDestroyDevice real = below.destroy_device;
   if (device == the_device)
   {
      destroy_overlay_resources();
      memset(&swap, 0, sizeof(swap));
      the_device = VK_NULL_HANDLE;
   }
   real(device, a);
}

static VKAPI_ATTR VkResult VKAPI_CALL CreateSwapchain(VkDevice device,
      const VkSwapchainCreateInfoKHR *info, const VkAllocationCallbacks *a, VkSwapchainKHR *handle)
{
   VkSwapchainCreateInfoKHR changed = *info;
   bool can_src = false, can_dst = false;
   if (device == the_device && shm)
   {
      VkSurfaceCapabilitiesKHR caps;
      PFN_vkGetPhysicalDeviceSurfaceCapabilitiesKHR get_caps =
         INSTANCE(vkGetPhysicalDeviceSurfaceCapabilitiesKHR);
      if (get_caps && get_caps(the_gpu, info->surface, &caps) == VK_SUCCESS)
      {
         if (caps.supportedUsageFlags & VK_IMAGE_USAGE_TRANSFER_SRC_BIT)
         {
            changed.imageUsage |= VK_IMAGE_USAGE_TRANSFER_SRC_BIT;
            can_src = true;
         }
         if (caps.supportedUsageFlags & VK_IMAGE_USAGE_TRANSFER_DST_BIT)
         {
            changed.imageUsage |= VK_IMAGE_USAGE_TRANSFER_DST_BIT;
            can_dst = true;
         }
      }
   }
   VkResult result = below.create_swapchain(device, &changed, a, handle);
   if (result == VK_SUCCESS && device == the_device && shm)
   {
      memset(&swap, 0, sizeof(swap));
      swap.handle = *handle;
      swap.extent = changed.imageExtent;
      swap.format = changed.imageFormat;
      swap.can_src = can_src;
      swap.can_dst = can_dst;
      uint32_t count = MAX_SWAP_IMAGES;
      if (below.get_swapchain_images(device, *handle, &count, swap.images) == VK_SUCCESS)
         swap.count = count;
   }
   return result;
}

static VKAPI_ATTR void VKAPI_CALL DestroySwapchain(VkDevice device, VkSwapchainKHR handle,
                                                   const VkAllocationCallbacks *a)
{
   if (device == the_device && handle == swap.handle)
   {
      if (ov.ready)
         below.device_wait_idle(device);
      memset(&swap, 0, sizeof(swap));
   }
   below.destroy_swapchain(device, handle, a);
}

static VKAPI_ATTR VkResult VKAPI_CALL QueuePresent(VkQueue queue, const VkPresentInfoKHR *info)
{
   if (!shm || info->swapchainCount != 1 || info->waitSemaphoreCount > MAX_WAITS
       || info->pSwapchains[0] != swap.handle || info->pImageIndices[0] >= swap.count)
      return below.present(queue, info);

   bool want_show = __atomic_load_n(&shm->visible, __ATOMIC_ACQUIRE) != 0;
   uint32_t want_cap = __atomic_load_n(&shm->capture_req, __ATOMIC_ACQUIRE);
   bool want_cap_now = want_cap != __atomic_load_n(&shm->capture_gen, __ATOMIC_RELAXED);

   if (!want_show && !want_cap_now)
      return below.present(queue, info);

   bool do_cap = want_cap_now && swap.can_src;
   bool do_show = want_show && swap.can_dst;
   if (!do_cap && !do_show)
   {
      if (want_cap_now)
         __atomic_store_n(&shm->capture_gen, want_cap, __ATOMIC_RELEASE);
      return below.present(queue, info);
   }

   if (!ensure_overlay_resources(swap.format))
      return below.present(queue, info);

   struct slot *slot = &ov.slots[ov.turn++ % SLOT_COUNT];
   below.wait_fences(the_device, 1, &slot->fence, VK_TRUE, UINT64_MAX);
   below.reset_fences(the_device, 1, &slot->fence);

   bool upload_menu = false;
   if (do_show)
   {
      uint32_t gen = __atomic_load_n(&shm->generation, __ATOMIC_ACQUIRE);
      if (!ov.menu_initialized || gen != ov.uploaded_gen)
      {
         if (ov.last_upload_fence && ov.last_upload_fence != slot->fence)
            below.wait_fences(the_device, 1, &ov.last_upload_fence, VK_TRUE, UINT64_MAX);
         memcpy(ov.menu_staging_ptr, shm->menu_pixels, MENU_BYTES);
         ov.uploaded_gen = gen;
         upload_menu = true;
      }
   }

   VkCommandBuffer cmd = slot->cmd;
   below.reset_command_buffer(cmd, 0);
   VkCommandBufferBeginInfo begin = {
      .sType = VK_STRUCTURE_TYPE_COMMAND_BUFFER_BEGIN_INFO,
      .flags = VK_COMMAND_BUFFER_USAGE_ONE_TIME_SUBMIT_BIT,
   };
   below.begin_command_buffer(cmd, &begin);

   VkImage swap_img = swap.images[info->pImageIndices[0]];
   VkImageLayout swap_layout = VK_IMAGE_LAYOUT_PRESENT_SRC_KHR;

   if (upload_menu)
   {
      barrier_image(cmd, ov.menu_image,
                    ov.menu_initialized ? VK_IMAGE_LAYOUT_TRANSFER_SRC_OPTIMAL
                                        : VK_IMAGE_LAYOUT_UNDEFINED,
                    VK_IMAGE_LAYOUT_TRANSFER_DST_OPTIMAL,
                    ov.menu_initialized ? VK_ACCESS_TRANSFER_READ_BIT : 0,
                    VK_ACCESS_TRANSFER_WRITE_BIT,
                    VK_PIPELINE_STAGE_TRANSFER_BIT, VK_PIPELINE_STAGE_TRANSFER_BIT);
      VkBufferImageCopy copy = {
         .imageSubresource = { VK_IMAGE_ASPECT_COLOR_BIT, 0, 0, 1 },
         .imageExtent = { OVERLAY_W, OVERLAY_H, 1 },
      };
      below.cmd_copy_buf_to_img(cmd, ov.menu_staging, ov.menu_image,
                                VK_IMAGE_LAYOUT_TRANSFER_DST_OPTIMAL, 1, &copy);
      barrier_image(cmd, ov.menu_image, VK_IMAGE_LAYOUT_TRANSFER_DST_OPTIMAL,
                    VK_IMAGE_LAYOUT_TRANSFER_SRC_OPTIMAL,
                    VK_ACCESS_TRANSFER_WRITE_BIT, VK_ACCESS_TRANSFER_READ_BIT,
                    VK_PIPELINE_STAGE_TRANSFER_BIT, VK_PIPELINE_STAGE_TRANSFER_BIT);
      ov.menu_initialized = true;
      ov.last_upload_fence = slot->fence;
   }

   if (do_cap)
   {
      barrier_image(cmd, swap_img, swap_layout, VK_IMAGE_LAYOUT_TRANSFER_SRC_OPTIMAL,
                    VK_ACCESS_MEMORY_READ_BIT, VK_ACCESS_TRANSFER_READ_BIT,
                    VK_PIPELINE_STAGE_ALL_COMMANDS_BIT, VK_PIPELINE_STAGE_TRANSFER_BIT);
      swap_layout = VK_IMAGE_LAYOUT_TRANSFER_SRC_OPTIMAL;

      barrier_image(cmd, ov.capture_image, VK_IMAGE_LAYOUT_UNDEFINED,
                    VK_IMAGE_LAYOUT_TRANSFER_DST_OPTIMAL,
                    0, VK_ACCESS_TRANSFER_WRITE_BIT,
                    VK_PIPELINE_STAGE_TRANSFER_BIT, VK_PIPELINE_STAGE_TRANSFER_BIT);

      int32_t sx0, sy0, sx1, sy1;
      uint32_t cx = __atomic_load_n(&shm->capture_x, __ATOMIC_RELAXED);
      uint32_t cy = __atomic_load_n(&shm->capture_y, __ATOMIC_RELAXED);
      uint32_t cw = __atomic_load_n(&shm->capture_w, __ATOMIC_RELAXED);
      uint32_t ch = __atomic_load_n(&shm->capture_h, __ATOMIC_RELAXED);
      if (cw == 0 || ch == 0)
      {
         cx = __atomic_load_n(&shm->menu_x, __ATOMIC_RELAXED);
         cy = __atomic_load_n(&shm->menu_y, __ATOMIC_RELAXED);
         cw = __atomic_load_n(&shm->menu_w, __ATOMIC_RELAXED);
         ch = __atomic_load_n(&shm->menu_h, __ATOMIC_RELAXED);
      }
      clamp_rect(cx, cy, cw, ch, swap.extent, &sx0, &sy0, &sx1, &sy1);

      VkImageBlit cap_blit = {
         .srcSubresource = { VK_IMAGE_ASPECT_COLOR_BIT, 0, 0, 1 },
         .srcOffsets = { { sx0, sy0, 0 }, { sx1, sy1, 1 } },
         .dstSubresource = { VK_IMAGE_ASPECT_COLOR_BIT, 0, 0, 1 },
         .dstOffsets = { { 0, 0, 0 }, { (int32_t)CAPTURE_W, (int32_t)CAPTURE_H, 1 } },
      };
      below.cmd_blit(cmd, swap_img, VK_IMAGE_LAYOUT_TRANSFER_SRC_OPTIMAL, ov.capture_image,
                     VK_IMAGE_LAYOUT_TRANSFER_DST_OPTIMAL, 1, &cap_blit, VK_FILTER_LINEAR);

      barrier_image(cmd, ov.capture_image, VK_IMAGE_LAYOUT_TRANSFER_DST_OPTIMAL,
                    VK_IMAGE_LAYOUT_TRANSFER_SRC_OPTIMAL,
                    VK_ACCESS_TRANSFER_WRITE_BIT, VK_ACCESS_TRANSFER_READ_BIT,
                    VK_PIPELINE_STAGE_TRANSFER_BIT, VK_PIPELINE_STAGE_TRANSFER_BIT);

      VkBufferImageCopy readback = {
         .imageSubresource = { VK_IMAGE_ASPECT_COLOR_BIT, 0, 0, 1 },
         .imageExtent = { CAPTURE_W, CAPTURE_H, 1 },
      };
      below.cmd_copy_img_to_buf(cmd, ov.capture_image, VK_IMAGE_LAYOUT_TRANSFER_SRC_OPTIMAL,
                                ov.capture_staging, 1, &readback);
   }

   if (do_show)
   {
      barrier_image(cmd, swap_img, swap_layout, VK_IMAGE_LAYOUT_TRANSFER_DST_OPTIMAL,
                    swap_layout == VK_IMAGE_LAYOUT_TRANSFER_SRC_OPTIMAL ? VK_ACCESS_TRANSFER_READ_BIT
                                                                        : VK_ACCESS_MEMORY_READ_BIT,
                    VK_ACCESS_TRANSFER_WRITE_BIT,
                    VK_PIPELINE_STAGE_ALL_COMMANDS_BIT, VK_PIPELINE_STAGE_TRANSFER_BIT);
      swap_layout = VK_IMAGE_LAYOUT_TRANSFER_DST_OPTIMAL;

      VkClearColorValue black = { .float32 = { 0.0f, 0.0f, 0.0f, 1.0f } };
      VkImageSubresourceRange whole = { VK_IMAGE_ASPECT_COLOR_BIT, 0, 1, 0, 1 };
      below.cmd_clear(cmd, swap_img, VK_IMAGE_LAYOUT_TRANSFER_DST_OPTIMAL, &black, 1, &whole);

      int32_t dx0, dy0, dx1, dy1;
      clamp_rect(__atomic_load_n(&shm->menu_x, __ATOMIC_RELAXED),
                 __atomic_load_n(&shm->menu_y, __ATOMIC_RELAXED),
                 __atomic_load_n(&shm->menu_w, __ATOMIC_RELAXED),
                 __atomic_load_n(&shm->menu_h, __ATOMIC_RELAXED),
                 swap.extent, &dx0, &dy0, &dx1, &dy1);

      VkImageBlit menu_blit = {
         .srcSubresource = { VK_IMAGE_ASPECT_COLOR_BIT, 0, 0, 1 },
         .srcOffsets = { { 0, 0, 0 }, { (int32_t)OVERLAY_W, (int32_t)OVERLAY_H, 1 } },
         .dstSubresource = { VK_IMAGE_ASPECT_COLOR_BIT, 0, 0, 1 },
         .dstOffsets = { { dx0, dy0, 0 }, { dx1, dy1, 1 } },
      };
      below.cmd_blit(cmd, ov.menu_image, VK_IMAGE_LAYOUT_TRANSFER_SRC_OPTIMAL, swap_img,
                     VK_IMAGE_LAYOUT_TRANSFER_DST_OPTIMAL, 1, &menu_blit, VK_FILTER_NEAREST);
   }

   barrier_image(cmd, swap_img, swap_layout, VK_IMAGE_LAYOUT_PRESENT_SRC_KHR,
                 swap_layout == VK_IMAGE_LAYOUT_TRANSFER_DST_OPTIMAL ? VK_ACCESS_TRANSFER_WRITE_BIT
                                                                     : VK_ACCESS_TRANSFER_READ_BIT,
                 0, VK_PIPELINE_STAGE_TRANSFER_BIT, VK_PIPELINE_STAGE_BOTTOM_OF_PIPE_BIT);

   below.end_command_buffer(cmd);

   VkPipelineStageFlags stages[MAX_WAITS];
   for (uint32_t i = 0; i < MAX_WAITS; i++)
      stages[i] = VK_PIPELINE_STAGE_TRANSFER_BIT;

   VkSubmitInfo submit = {
      .sType = VK_STRUCTURE_TYPE_SUBMIT_INFO,
      .waitSemaphoreCount = info->waitSemaphoreCount,
      .pWaitSemaphores = info->pWaitSemaphores,
      .pWaitDstStageMask = stages,
      .commandBufferCount = 1,
      .pCommandBuffers = &cmd,
      .signalSemaphoreCount = 1,
      .pSignalSemaphores = &slot->done,
   };
   if (below.queue_submit(queue, 1, &submit, slot->fence) != VK_SUCCESS)
   {
      ov.failed = true;
      return below.present(queue, info);
   }

   if (do_cap)
   {
      below.wait_fences(the_device, 1, &slot->fence, VK_TRUE, UINT64_MAX);
      memcpy(shm->capture_pixels, ov.capture_staging_ptr, CAPTURE_BYTES);
      __atomic_store_n(&shm->capture_gen, want_cap, __ATOMIC_RELEASE);
   }

   VkPresentInfoKHR next = *info;
   next.waitSemaphoreCount = 1;
   next.pWaitSemaphores = &slot->done;
   return below.present(queue, &next);
}

/* --- Vulkan loader entry points --------------------------------------------- */

static PFN_vkVoidFunction VKAPI_CALL instance_proc(VkInstance instance, const char *name);
static PFN_vkVoidFunction VKAPI_CALL device_proc(VkDevice device, const char *name);

#define ENTRY(name, function) { name, (PFN_vkVoidFunction)function }
static const struct entry { const char *name; PFN_vkVoidFunction function; } instance_entries[] = {
   ENTRY("vkGetInstanceProcAddr", instance_proc),
   ENTRY("vkCreateInstance", CreateInstance),
   ENTRY("vkCreateDevice", CreateDevice),
}, device_entries[] = {
   ENTRY("vkGetDeviceProcAddr", device_proc),
   ENTRY("vkDestroyDevice", DestroyDevice),
   ENTRY("vkCreateSwapchainKHR", CreateSwapchain),
   ENTRY("vkDestroySwapchainKHR", DestroySwapchain),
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
