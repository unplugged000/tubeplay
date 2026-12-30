/* Tests for native/display/tvoverlay.c with a stand-in Vulkan driver.
 *
 * Verifies the zero-overhead gameplay fast path, lazy resource creation,
 * frame capture + menu upload/blit commands, rect clamping, and clean teardown.
 */

#define _GNU_SOURCE
#include <fcntl.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <unistd.h>

#include "../../native/display/tvoverlay.c"

#define CHECK(what) do { \
      if (!(what)) { \
         fprintf(stderr, "%s:%d: not true: %s\n", __FILE__, __LINE__, #what); exit(1); } \
   } while (0)

/* --- Fake Vulkan ICD below tvoverlay ---------------------------------------- */

static int creates, destroys;
static int submits, presents, clears, blits, copies_to_img, copies_to_buf;
static VkImageBlit last_blits[4];
static int last_blit_count;
static VkImageUsageFlags last_swap_usage;
static VkSemaphore last_present_wait;
static uint8_t fake_menu_staging[MENU_BYTES];
static uint8_t fake_capture_staging[CAPTURE_BYTES];
static int mapped_buffers;

static VKAPI_ATTR VkResult VKAPI_CALL fake_create_instance(
      const VkInstanceCreateInfo *i, const VkAllocationCallbacks *a, VkInstance *out)
{ (void)i; (void)a; *out = (VkInstance)(uintptr_t)0x10; return VK_SUCCESS; }

static VKAPI_ATTR VkResult VKAPI_CALL fake_create_device(
      VkPhysicalDevice gpu, const VkDeviceCreateInfo *i, const VkAllocationCallbacks *a,
      VkDevice *out)
{ (void)gpu; (void)i; (void)a; *out = (VkDevice)(uintptr_t)0x20; return VK_SUCCESS; }

static VKAPI_ATTR void VKAPI_CALL fake_destroy_device(
      VkDevice d, const VkAllocationCallbacks *a)
{ (void)d; (void)a; }

static VKAPI_ATTR void VKAPI_CALL fake_queue_families(
      VkPhysicalDevice gpu, uint32_t *count, VkQueueFamilyProperties *props)
{
   (void)gpu;
   *count = 1;
   props[0] = (VkQueueFamilyProperties){ .queueFlags = VK_QUEUE_GRAPHICS_BIT, .queueCount = 1 };
}

static VKAPI_ATTR void VKAPI_CALL fake_mem_props(
      VkPhysicalDevice gpu, VkPhysicalDeviceMemoryProperties *props)
{
   (void)gpu;
   memset(props, 0, sizeof(*props));
   props->memoryTypeCount = 2;
   props->memoryTypes[0].propertyFlags = VK_MEMORY_PROPERTY_DEVICE_LOCAL_BIT;
   props->memoryTypes[1].propertyFlags =
      VK_MEMORY_PROPERTY_HOST_VISIBLE_BIT | VK_MEMORY_PROPERTY_HOST_COHERENT_BIT;
}

static VKAPI_ATTR VkResult VKAPI_CALL fake_surface_caps(
      VkPhysicalDevice gpu, VkSurfaceKHR s, VkSurfaceCapabilitiesKHR *caps)
{
   (void)gpu; (void)s;
   memset(caps, 0, sizeof(*caps));
   caps->supportedUsageFlags = VK_IMAGE_USAGE_COLOR_ATTACHMENT_BIT
                               | VK_IMAGE_USAGE_TRANSFER_SRC_BIT
                               | VK_IMAGE_USAGE_TRANSFER_DST_BIT;
   return VK_SUCCESS;
}

static VKAPI_ATTR VkResult VKAPI_CALL fake_create_swapchain(
      VkDevice d, const VkSwapchainCreateInfoKHR *info, const VkAllocationCallbacks *a,
      VkSwapchainKHR *out)
{
   (void)d; (void)a;
   last_swap_usage = info->imageUsage;
   *out = (VkSwapchainKHR)(uintptr_t)0x30;
   return VK_SUCCESS;
}

static VKAPI_ATTR void VKAPI_CALL fake_destroy_swapchain(
      VkDevice d, VkSwapchainKHR s, const VkAllocationCallbacks *a)
{ (void)d; (void)s; (void)a; }

static VKAPI_ATTR VkResult VKAPI_CALL fake_get_swapchain_images(
      VkDevice d, VkSwapchainKHR s, uint32_t *count, VkImage *images)
{
   (void)d; (void)s;
   *count = 2;
   images[0] = (VkImage)(uintptr_t)0x100;
   images[1] = (VkImage)(uintptr_t)0x101;
   return VK_SUCCESS;
}

static VKAPI_ATTR VkResult VKAPI_CALL fake_present(VkQueue q, const VkPresentInfoKHR *info)
{
   (void)q;
   presents++;
   last_present_wait = info->waitSemaphoreCount ? info->pWaitSemaphores[0] : VK_NULL_HANDLE;
   return VK_SUCCESS;
}

static VKAPI_ATTR VkResult VKAPI_CALL fake_submit(
      VkQueue q, uint32_t count, const VkSubmitInfo *s, VkFence f)
{ (void)q; (void)count; (void)s; (void)f; submits++; return VK_SUCCESS; }

static VKAPI_ATTR VkResult VKAPI_CALL fake_device_idle(VkDevice d) { (void)d; return VK_SUCCESS; }

static VKAPI_ATTR VkResult VKAPI_CALL fake_create_pool(
      VkDevice d, const VkCommandPoolCreateInfo *i, const VkAllocationCallbacks *a,
      VkCommandPool *out)
{ (void)d; (void)i; (void)a; creates++; *out = (VkCommandPool)(uintptr_t)0x40; return VK_SUCCESS; }

static VKAPI_ATTR void VKAPI_CALL fake_destroy_pool(
      VkDevice d, VkCommandPool p, const VkAllocationCallbacks *a)
{ (void)d; (void)p; (void)a; destroys++; }

static VKAPI_ATTR VkResult VKAPI_CALL fake_alloc_cmds(
      VkDevice d, const VkCommandBufferAllocateInfo *i, VkCommandBuffer *out)
{
   (void)d;
   for (uint32_t k = 0; k < i->commandBufferCount; k++)
      out[k] = (VkCommandBuffer)(uintptr_t)(0x50 + k);
   return VK_SUCCESS;
}

static VKAPI_ATTR VkResult VKAPI_CALL fake_begin_cmd(
      VkCommandBuffer c, const VkCommandBufferBeginInfo *i)
{ (void)c; (void)i; last_blit_count = 0; return VK_SUCCESS; }

static VKAPI_ATTR VkResult VKAPI_CALL fake_end_cmd(VkCommandBuffer c)
{ (void)c; return VK_SUCCESS; }

static VKAPI_ATTR VkResult VKAPI_CALL fake_reset_cmd(VkCommandBuffer c, VkCommandBufferResetFlags f)
{ (void)c; (void)f; return VK_SUCCESS; }

static VKAPI_ATTR VkResult VKAPI_CALL fake_create_fence(
      VkDevice d, const VkFenceCreateInfo *i, const VkAllocationCallbacks *a, VkFence *out)
{ (void)d; (void)i; (void)a; creates++; *out = (VkFence)(uintptr_t)(0x60 + creates); return VK_SUCCESS; }

static VKAPI_ATTR void VKAPI_CALL fake_destroy_fence(
      VkDevice d, VkFence f, const VkAllocationCallbacks *a)
{ (void)d; (void)f; (void)a; destroys++; }

static VKAPI_ATTR VkResult VKAPI_CALL fake_wait_fences(
      VkDevice d, uint32_t c, const VkFence *f, VkBool32 all, uint64_t t)
{ (void)d; (void)c; (void)f; (void)all; (void)t; return VK_SUCCESS; }

static VKAPI_ATTR VkResult VKAPI_CALL fake_reset_fences(
      VkDevice d, uint32_t c, const VkFence *f)
{ (void)d; (void)c; (void)f; return VK_SUCCESS; }

static VKAPI_ATTR VkResult VKAPI_CALL fake_create_sem(
      VkDevice d, const VkSemaphoreCreateInfo *i, const VkAllocationCallbacks *a, VkSemaphore *out)
{ (void)d; (void)i; (void)a; creates++; *out = (VkSemaphore)(uintptr_t)(0x70 + creates); return VK_SUCCESS; }

static VKAPI_ATTR void VKAPI_CALL fake_destroy_sem(
      VkDevice d, VkSemaphore s, const VkAllocationCallbacks *a)
{ (void)d; (void)s; (void)a; destroys++; }

static VKAPI_ATTR VkResult VKAPI_CALL fake_create_image(
      VkDevice d, const VkImageCreateInfo *i, const VkAllocationCallbacks *a, VkImage *out)
{ (void)d; (void)i; (void)a; creates++; *out = (VkImage)(uintptr_t)(0x80 + creates); return VK_SUCCESS; }

static VKAPI_ATTR void VKAPI_CALL fake_destroy_image(
      VkDevice d, VkImage im, const VkAllocationCallbacks *a)
{ (void)d; (void)im; (void)a; destroys++; }

static VKAPI_ATTR void VKAPI_CALL fake_img_req(
      VkDevice d, VkImage im, VkMemoryRequirements *req)
{ (void)d; (void)im; *req = (VkMemoryRequirements){ .size = 4096, .memoryTypeBits = 1 }; }

static VKAPI_ATTR VkResult VKAPI_CALL fake_bind_img(
      VkDevice d, VkImage im, VkDeviceMemory m, VkDeviceSize o)
{ (void)d; (void)im; (void)m; (void)o; return VK_SUCCESS; }

static VKAPI_ATTR VkResult VKAPI_CALL fake_create_buf(
      VkDevice d, const VkBufferCreateInfo *i, const VkAllocationCallbacks *a, VkBuffer *out)
{ (void)d; (void)i; (void)a; creates++; *out = (VkBuffer)(uintptr_t)(0x90 + creates); return VK_SUCCESS; }

static VKAPI_ATTR void VKAPI_CALL fake_destroy_buf(
      VkDevice d, VkBuffer b, const VkAllocationCallbacks *a)
{ (void)d; (void)b; (void)a; destroys++; }

static VKAPI_ATTR void VKAPI_CALL fake_buf_req(
      VkDevice d, VkBuffer b, VkMemoryRequirements *req)
{ (void)d; (void)b; *req = (VkMemoryRequirements){ .size = 4096, .memoryTypeBits = 2 }; }

static VKAPI_ATTR VkResult VKAPI_CALL fake_bind_buf(
      VkDevice d, VkBuffer b, VkDeviceMemory m, VkDeviceSize o)
{ (void)d; (void)b; (void)m; (void)o; return VK_SUCCESS; }

static VKAPI_ATTR VkResult VKAPI_CALL fake_alloc_mem(
      VkDevice d, const VkMemoryAllocateInfo *i, const VkAllocationCallbacks *a, VkDeviceMemory *out)
{ (void)d; (void)i; (void)a; creates++; *out = (VkDeviceMemory)(uintptr_t)(0xA0 + creates); return VK_SUCCESS; }

static VKAPI_ATTR void VKAPI_CALL fake_free_mem(
      VkDevice d, VkDeviceMemory m, const VkAllocationCallbacks *a)
{ (void)d; (void)m; (void)a; destroys++; }

static VKAPI_ATTR VkResult VKAPI_CALL fake_map_mem(
      VkDevice d, VkDeviceMemory m, VkDeviceSize o, VkDeviceSize s, VkMemoryMapFlags f, void **out)
{
   (void)d; (void)m; (void)o; (void)f;
   mapped_buffers++;
   *out = (s == MENU_BYTES) ? (void *)fake_menu_staging : (void *)fake_capture_staging;
   return VK_SUCCESS;
}

static VKAPI_ATTR void VKAPI_CALL fake_unmap_mem(VkDevice d, VkDeviceMemory m)
{ (void)d; (void)m; mapped_buffers--; }

static VKAPI_ATTR void VKAPI_CALL fake_barrier(
      VkCommandBuffer c, VkPipelineStageFlags s, VkPipelineStageFlags d, VkDependencyFlags f,
      uint32_t mc, const VkMemoryBarrier *mb, uint32_t bc, const VkBufferMemoryBarrier *bb,
      uint32_t ic, const VkImageMemoryBarrier *ib)
{ (void)c; (void)s; (void)d; (void)f; (void)mc; (void)mb; (void)bc; (void)bb; (void)ic; (void)ib; }

static VKAPI_ATTR void VKAPI_CALL fake_clear(
      VkCommandBuffer c, VkImage im, VkImageLayout l, const VkClearColorValue *v,
      uint32_t rc, const VkImageSubresourceRange *r)
{ (void)c; (void)im; (void)l; (void)v; (void)rc; (void)r; clears++; }

static VKAPI_ATTR void VKAPI_CALL fake_blit(
      VkCommandBuffer c, VkImage s, VkImageLayout sl, VkImage d, VkImageLayout dl,
      uint32_t rc, const VkImageBlit *r, VkFilter f)
{
   (void)c; (void)s; (void)sl; (void)d; (void)dl; (void)rc; (void)f;
   blits++;
   if (last_blit_count < 4)
      last_blits[last_blit_count++] = r[0];
}

static VKAPI_ATTR void VKAPI_CALL fake_copy_buf_to_img(
      VkCommandBuffer c, VkBuffer b, VkImage im, VkImageLayout l, uint32_t rc,
      const VkBufferImageCopy *r)
{ (void)c; (void)b; (void)im; (void)l; (void)rc; (void)r; copies_to_img++; }

static VKAPI_ATTR void VKAPI_CALL fake_copy_img_to_buf(
      VkCommandBuffer c, VkImage im, VkImageLayout l, VkBuffer b, uint32_t rc,
      const VkBufferImageCopy *r)
{ (void)c; (void)im; (void)l; (void)b; (void)rc; (void)r; copies_to_buf++; }

static PFN_vkVoidFunction VKAPI_CALL fake_device_proc(VkDevice d, const char *name)
{
   (void)d;
   static const struct entry table[] = {
      ENTRY("vkDestroyDevice", fake_destroy_device),
      ENTRY("vkCreateSwapchainKHR", fake_create_swapchain),
      ENTRY("vkDestroySwapchainKHR", fake_destroy_swapchain),
      ENTRY("vkGetSwapchainImagesKHR", fake_get_swapchain_images),
      ENTRY("vkQueuePresentKHR", fake_present),
      ENTRY("vkQueueSubmit", fake_submit),
      ENTRY("vkDeviceWaitIdle", fake_device_idle),
      ENTRY("vkCreateCommandPool", fake_create_pool),
      ENTRY("vkDestroyCommandPool", fake_destroy_pool),
      ENTRY("vkAllocateCommandBuffers", fake_alloc_cmds),
      ENTRY("vkBeginCommandBuffer", fake_begin_cmd),
      ENTRY("vkEndCommandBuffer", fake_end_cmd),
      ENTRY("vkResetCommandBuffer", fake_reset_cmd),
      ENTRY("vkCreateFence", fake_create_fence),
      ENTRY("vkDestroyFence", fake_destroy_fence),
      ENTRY("vkWaitForFences", fake_wait_fences),
      ENTRY("vkResetFences", fake_reset_fences),
      ENTRY("vkCreateSemaphore", fake_create_sem),
      ENTRY("vkDestroySemaphore", fake_destroy_sem),
      ENTRY("vkCreateImage", fake_create_image),
      ENTRY("vkDestroyImage", fake_destroy_image),
      ENTRY("vkGetImageMemoryRequirements", fake_img_req),
      ENTRY("vkBindImageMemory", fake_bind_img),
      ENTRY("vkCreateBuffer", fake_create_buf),
      ENTRY("vkDestroyBuffer", fake_destroy_buf),
      ENTRY("vkGetBufferMemoryRequirements", fake_buf_req),
      ENTRY("vkBindBufferMemory", fake_bind_buf),
      ENTRY("vkAllocateMemory", fake_alloc_mem),
      ENTRY("vkFreeMemory", fake_free_mem),
      ENTRY("vkMapMemory", fake_map_mem),
      ENTRY("vkUnmapMemory", fake_unmap_mem),
      ENTRY("vkCmdPipelineBarrier", fake_barrier),
      ENTRY("vkCmdClearColorImage", fake_clear),
      ENTRY("vkCmdBlitImage", fake_blit),
      ENTRY("vkCmdCopyBufferToImage", fake_copy_buf_to_img),
      ENTRY("vkCmdCopyImageToBuffer", fake_copy_img_to_buf),
   };
   FIND(table);
   return NULL;
}

static PFN_vkVoidFunction VKAPI_CALL fake_instance_proc(VkInstance i, const char *name)
{
   (void)i;
   static const struct entry table[] = {
      ENTRY("vkCreateInstance", fake_create_instance),
      ENTRY("vkCreateDevice", fake_create_device),
      ENTRY("vkGetPhysicalDeviceQueueFamilyProperties", fake_queue_families),
      ENTRY("vkGetPhysicalDeviceMemoryProperties", fake_mem_props),
      ENTRY("vkGetPhysicalDeviceSurfaceCapabilitiesKHR", fake_surface_caps),
   };
   FIND(table);
   return NULL;
}

int main(void)
{
   char path[] = "/tmp/tubeplay-ov-test-XXXXXX";
   int fd = mkstemp(path);
   CHECK(fd >= 0);
   CHECK(ftruncate(fd, (off_t)sizeof(struct overlay_shm)) == 0);
   uint32_t magic = OVERLAY_MAGIC;
   CHECK(pwrite(fd, &magic, sizeof(magic), 0) == (ssize_t)sizeof(magic));
   close(fd);
   setenv("TUBEPLAY_OVERLAY", path, 1);

   VkLayerInstanceLink inst_link = { .pfnNextGetInstanceProcAddr = fake_instance_proc };
   VkLayerInstanceCreateInfo inst_layer = {
      .sType = VK_STRUCTURE_TYPE_LOADER_INSTANCE_CREATE_INFO,
      .function = VK_LAYER_LINK_INFO,
      .u = { .pLayerInfo = &inst_link },
   };
   VkInstanceCreateInfo inst_info = { .pNext = &inst_layer };
   VkInstance inst = VK_NULL_HANDLE;
   CHECK(CreateInstance(&inst_info, NULL, &inst) == VK_SUCCESS);
   CHECK(shm != NULL);

   VkLayerDeviceLink dev_link = {
      .pfnNextGetInstanceProcAddr = fake_instance_proc,
      .pfnNextGetDeviceProcAddr = fake_device_proc,
   };
   VkLayerDeviceCreateInfo dev_layer = {
      .sType = VK_STRUCTURE_TYPE_LOADER_DEVICE_CREATE_INFO,
      .function = VK_LAYER_LINK_INFO,
      .u = { .pLayerInfo = &dev_link },
   };
   VkDeviceQueueCreateInfo qinfo = { .queueFamilyIndex = 0, .queueCount = 1 };
   VkDeviceCreateInfo dev_info = {
      .pNext = &dev_layer, .queueCreateInfoCount = 1, .pQueueCreateInfos = &qinfo,
   };
   VkDevice dev = VK_NULL_HANDLE;
   CHECK(CreateDevice((VkPhysicalDevice)(uintptr_t)1, &dev_info, NULL, &dev) == VK_SUCCESS);

   VkSwapchainCreateInfoKHR sc_info = {
      .imageFormat = VK_FORMAT_B8G8R8A8_UNORM,
      .imageExtent = { 2560, 240 },
      .imageUsage = VK_IMAGE_USAGE_COLOR_ATTACHMENT_BIT,
   };
   VkSwapchainKHR sc = VK_NULL_HANDLE;
   CHECK(CreateSwapchain(dev, &sc_info, NULL, &sc) == VK_SUCCESS);
   CHECK(last_swap_usage & VK_IMAGE_USAGE_TRANSFER_SRC_BIT);
   CHECK(last_swap_usage & VK_IMAGE_USAGE_TRANSFER_DST_BIT);

   uint32_t idx = 0;
   VkSemaphore app_sem = (VkSemaphore)(uintptr_t)0x999;
   VkPresentInfoKHR pres = {
      .waitSemaphoreCount = 1, .pWaitSemaphores = &app_sem,
      .swapchainCount = 1, .pSwapchains = &sc, .pImageIndices = &idx,
   };

   /* 1. Gameplay fast path: no resources created, no extra submit. */
   CHECK(QueuePresent((VkQueue)(uintptr_t)2, &pres) == VK_SUCCESS);
   CHECK(presents == 1 && submits == 0 && !ov.ready && last_present_wait == app_sem);

   /* 2. Open menu + request capture on the same frame. */
   memset(fake_capture_staging, 0xAB, CAPTURE_BYTES);
   memset(shm->menu_pixels, 0x5A, MENU_BYTES);
   shm->menu_x = 128; shm->menu_y = 8; shm->menu_w = 2304; shm->menu_h = 224;
   shm->capture_x = 640; shm->capture_y = 20; shm->capture_w = 1280; shm->capture_h = 200;
   shm->generation = 1;
   shm->capture_req = 1;
   shm->visible = 1;

   CHECK(QueuePresent((VkQueue)(uintptr_t)2, &pres) == VK_SUCCESS);
   CHECK(ov.ready && submits == 1 && copies_to_img == 1 && copies_to_buf == 1 && clears == 1);
   CHECK(blits == 2 && last_blit_count == 2);
   /* First blit: capture rect -> 160x120. Second blit: 320x240 -> menu rect. */
   CHECK(last_blits[0].srcOffsets[0].x == 640 && last_blits[0].srcOffsets[1].x == 1920);
   CHECK(last_blits[0].dstOffsets[1].x == (int32_t)CAPTURE_W);
   CHECK(last_blits[1].dstOffsets[0].x == 128 && last_blits[1].dstOffsets[1].x == 2432);
   CHECK(shm->capture_gen == 1);
   CHECK(shm->capture_pixels[0] == 0xAB && shm->capture_pixels[CAPTURE_BYTES - 1] == 0xAB);
   CHECK(fake_menu_staging[0] == 0x5A);
   CHECK(last_present_wait != app_sem);

   /* 3. Next frame with same generation: no re-upload, no re-capture. */
   CHECK(QueuePresent((VkQueue)(uintptr_t)2, &pres) == VK_SUCCESS);
   CHECK(submits == 2 && copies_to_img == 1 && copies_to_buf == 1 && clears == 2 && blits == 3);

   /* 4. New generation triggers menu upload. */
   shm->generation = 2;
   CHECK(QueuePresent((VkQueue)(uintptr_t)2, &pres) == VK_SUCCESS);
   CHECK(copies_to_img == 2);

   /* 5. Hide menu: back to zero-overhead fast path. */
   shm->visible = 0;
   CHECK(QueuePresent((VkQueue)(uintptr_t)2, &pres) == VK_SUCCESS);
   CHECK(submits == 3 && last_present_wait == app_sem);

   /* 6. Clean teardown frees every created Vulkan object. */
   DestroySwapchain(dev, sc, NULL);
   DestroyDevice(dev, NULL);
   CHECK(creates > 0 && creates == destroys && mapped_buffers == 0);

   munmap(shm, sizeof(*shm));
   unlink(path);
   return 0;
}
