/* Zero-mock ASan/UBSan tests for native/stage/tvstage.c and native/stage/tvstage.h.
 *
 * Exercises area parsing, pixel-buffer stride hashing on unaligned and full-frame
 * sizes, overlay shared-memory state detection against tvoverlay.h, and real
 * AF_UNIX SOCK_SEQPACKET SCM_RIGHTS fd passing, truncation, and overflow cleanup.
 */

#define _GNU_SOURCE
#include <dirent.h>
#include <fcntl.h>
#include <stdbool.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/mman.h>
#include <sys/socket.h>
#include <unistd.h>

#define main tvstage_main
#include "../../native/stage/tvstage.c"
#undef main

#define CHECK(what) do { \
      if (!(what)) { \
         fprintf(stderr, "%s:%d: not true: %s\n", __FILE__, __LINE__, #what); exit(1); } \
   } while (0)

static int count_open_fds(void)
{
   DIR *dir = opendir("/proc/self/fd");
   CHECK(dir != NULL);
   int open_fds = 0;
   struct dirent *entry;
   while ((entry = readdir(dir)) != NULL)
      if (entry->d_name[0] != '.')
         open_fds++;
   closedir(dir);
   return open_fds;
}

static void test_read_area(void)
{
   struct area a = { 10, 20, 300, 200 };
   CHECK(read_area("-32,4,2624,240", &a));
   CHECK(a.x == -32 && a.y == 4 && a.w == 2624 && a.h == 240);

   /* Invalid inputs must fail without corrupting `a`. */
   CHECK(!read_area(NULL, &a));
   CHECK(!read_area("", &a));
   CHECK(!read_area("0,0,0,240", &a));
   CHECK(!read_area("0,0,2560,-1", &a));
   CHECK(!read_area("0,0,2560", &a));
   CHECK(a.x == -32 && a.y == 4 && a.w == 2624 && a.h == 240);
}

static void test_sample_hash_edges(void)
{
   /* Small and non-4-aligned lengths must never read out of bounds under ASan. */
   uint8_t tiny[7] = { 1, 2, 3, 4, 5, 6, 7 };
   uint64_t h0 = sample_hash(tiny, 0);
   uint64_t h3 = sample_hash(tiny, 3);
   uint64_t h4 = sample_hash(tiny, 4);
   uint64_t h7 = sample_hash(tiny, 7);
   CHECK(h0 == h3 && h4 == h7 && h4 != h0);

   /* Full 1280x960 RGBA frame (~4.9 MB) uses strided sampling and detects changes. */
   size_t bytes = 1280u * 960u * 4u;
   uint8_t *frame = calloc(1, bytes);
   CHECK(frame != NULL);
   uint64_t blank = sample_hash(frame, bytes);
   frame[0] = 0x7f;
   uint64_t changed = sample_hash(frame, bytes);
   CHECK(changed != blank);
   CHECK(sample_hash(frame, bytes) == changed);
   free(frame);
}

static void test_overlay_header_state_machine(void)
{
   /* Non-regular file (/dev/null) is rejected cleanly. */
   setenv("TUBEPLAY_OVERLAY", "/dev/null", 1);
   overlay = NULL;
   open_overlay();
   CHECK(overlay == NULL);

   char path[] = "/tmp/test_tvstage_shm_XXXXXX";
   int fd = mkstemp(path);
   CHECK(fd >= 0);

   /* Truncated file (< 64 bytes) is rejected cleanly. */
   setenv("TUBEPLAY_OVERLAY", path, 1);
   open_overlay();
   CHECK(overlay == NULL);

   /* Bad magic is rejected and unmapped cleanly. */
   CHECK(ftruncate(fd, OVERLAY_HEADER_BYTES) == 0);
   struct overlay_header *hdr =
      mmap(NULL, OVERLAY_HEADER_BYTES, PROT_READ | PROT_WRITE, MAP_SHARED, fd, 0);
   CHECK(hdr != MAP_FAILED);
   memset(hdr, 0, OVERLAY_HEADER_BYTES);
   hdr->magic = 0x12345678u;
   open_overlay();
   CHECK(overlay == NULL);

   /* Valid header maps cleanly; test in_menu() and menu_waits() edge triggers. */
   __atomic_store_n(&hdr->magic, OVERLAY_MAGIC, __ATOMIC_RELEASE);
   open_overlay();
   CHECK(overlay != NULL);

   paused = false;
   CHECK(!in_menu());
   CHECK(!menu_waits());

   /* Visible without pause: not in_menu(), but visibility edge triggers menu_waits() once. */
   __atomic_store_n(&hdr->visible, 1, __ATOMIC_RELEASE);
   CHECK(!in_menu());
   CHECK(menu_waits());
   CHECK(!menu_waits());

   /* Generation bump while visible triggers redraw once. */
   __atomic_store_n(&hdr->generation, 1, __ATOMIC_RELEASE);
   CHECK(menu_waits());
   CHECK(!menu_waits());

   /* Pause + visible: in_menu() stays true and menu_waits() keeps drawing. */
   paused = true;
   CHECK(in_menu());
   CHECK(menu_waits());

   /* Hide menu while paused: visibility drop triggers once; pending capture triggers while uneven. */
   __atomic_store_n(&hdr->visible, 0, __ATOMIC_RELEASE);
   CHECK(!in_menu());
   CHECK(menu_waits());
   CHECK(!menu_waits());
   __atomic_store_n(&hdr->capture_req, 1, __ATOMIC_RELEASE);
   CHECK(menu_waits());
   __atomic_store_n(&hdr->capture_gen, 1, __ATOMIC_RELEASE);
   CHECK(!menu_waits());

   munmap((void *)overlay, OVERLAY_HEADER_BYTES);
   overlay = NULL;
   munmap(hdr, OVERLAY_HEADER_BYTES);
   close(fd);
   unlink(path);
}

static void test_stage_socket_fd_passing(void)
{
   int pair[2];
   CHECK(socketpair(AF_UNIX, SOCK_SEQPACKET | SOCK_CLOEXEC, 0, pair) == 0);
   int fds_baseline = count_open_fds();

   /* Zero-fd message round-trips intact. */
   struct stage_message go = { .kind = STAGE_GO, .chain = 1, .image = 2 };
   struct stage_message got_msg;
   int got_fds[STAGE_IMAGES];
   uint32_t got_count = 99;
   CHECK(stage_send(pair[0], &go, NULL, 0) == 0);
   CHECK(stage_receive(pair[1], &got_msg, got_fds, &got_count) == 0);
   CHECK(got_msg.kind == STAGE_GO && got_msg.image == 2 && got_count == 0);

   /* More than STAGE_IMAGES fds is rejected before sending. */
   struct stage_message msg = { .kind = STAGE_CHAIN, .chain = 1, .count = STAGE_IMAGES + 1 };
   int dummy_fds[STAGE_IMAGES + 1];
   for (int i = 0; i < STAGE_IMAGES + 1; i++)
      dummy_fds[i] = pair[0];
   CHECK(stage_send(pair[0], &msg, dummy_fds, STAGE_IMAGES + 1) == -1);

   /* Exactly STAGE_IMAGES distinct fds round-trip intact over SCM_RIGHTS. */
   int pipes[STAGE_IMAGES][2];
   int send_fds[STAGE_IMAGES];
   for (int i = 0; i < STAGE_IMAGES; i++)
   {
      CHECK(pipe2(pipes[i], O_CLOEXEC) == 0);
      uint8_t tag = (uint8_t)(0x40 + i);
      CHECK(write(pipes[i][1], &tag, 1) == 1);
      send_fds[i] = pipes[i][0];
   }
   msg.count = STAGE_IMAGES;
   msg.width = 1280;
   msg.height = 960;
   CHECK(stage_send(pair[0], &msg, send_fds, STAGE_IMAGES) == 0);

   CHECK(stage_receive(pair[1], &got_msg, got_fds, &got_count) == 0);
   CHECK(got_msg.kind == STAGE_CHAIN && got_msg.width == 1280 && got_msg.height == 960);
   CHECK(got_count == STAGE_IMAGES);
   for (uint32_t i = 0; i < got_count; i++)
   {
      uint8_t tag = 0;
      CHECK(read(got_fds[i], &tag, 1) == 1 && tag == (uint8_t)(0x40 + i));
      close(got_fds[i]);
      close(pipes[i][0]);
      close(pipes[i][1]);
   }
   CHECK(count_open_fds() == fds_baseline);

   /* Truncated body carrying an SCM_RIGHTS fd must fail AND close the received fd (no leak). */
   {
      char short_body[4] = { 1, 2, 3, 4 };
      union { struct cmsghdr h; char buf[CMSG_SPACE(sizeof(int))]; } cbuf;
      memset(&cbuf, 0, sizeof(cbuf));
      struct iovec iov = { short_body, sizeof(short_body) };
      struct msghdr hdr = { .msg_iov = &iov, .msg_iovlen = 1,
                            .msg_control = cbuf.buf, .msg_controllen = sizeof(cbuf.buf) };
      struct cmsghdr *c = CMSG_FIRSTHDR(&hdr);
      c->cmsg_level = SOL_SOCKET;
      c->cmsg_type = SCM_RIGHTS;
      c->cmsg_len = CMSG_LEN(sizeof(int));
      memcpy(CMSG_DATA(c), &pair[0], sizeof(int));
      CHECK(sendmsg(pair[0], &hdr, MSG_NOSIGNAL) == (ssize_t)sizeof(short_body));
      CHECK(stage_receive(pair[1], &got_msg, got_fds, &got_count) == -1 && got_count == 0);
      CHECK(count_open_fds() == fds_baseline);
   }

   /* Peer sending > STAGE_IMAGES fds via raw sendmsg triggers overflow cleanup with zero leak. */
   {
      union { struct cmsghdr h; char buf[CMSG_SPACE((STAGE_IMAGES + 1) * sizeof(int))]; } cbuf;
      memset(&cbuf, 0, sizeof(cbuf));
      struct iovec iov = { &msg, sizeof(msg) };
      struct msghdr hdr = { .msg_iov = &iov, .msg_iovlen = 1,
                            .msg_control = cbuf.buf, .msg_controllen = sizeof(cbuf.buf) };
      struct cmsghdr *c = CMSG_FIRSTHDR(&hdr);
      c->cmsg_level = SOL_SOCKET;
      c->cmsg_type = SCM_RIGHTS;
      c->cmsg_len = CMSG_LEN((STAGE_IMAGES + 1) * sizeof(int));
      memcpy(CMSG_DATA(c), dummy_fds, (STAGE_IMAGES + 1) * sizeof(int));
      CHECK(sendmsg(pair[0], &hdr, MSG_NOSIGNAL) == (ssize_t)sizeof(msg));
      CHECK(stage_receive(pair[1], &got_msg, got_fds, &got_count) == -1 && got_count == 0);
      CHECK(count_open_fds() == fds_baseline);
   }

   /* Peer close makes stage_receive return -1 cleanly. */
   close(pair[0]);
   CHECK(stage_receive(pair[1], &got_msg, got_fds, &got_count) == -1 && got_count == 0);
   close(pair[1]);
}

int main(void)
{
   test_read_area();
   test_sample_hash_edges();
   test_overlay_header_state_machine();
   test_stage_socket_fd_passing();
   return 0;
}
