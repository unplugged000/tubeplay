/* What native/stage/tvframes.c, inside a recomp, and native/stage/tvstage.c say to each other.
 *
 * They talk over a local socket that keeps messages apart. The game sends its
 * pictures once, as files that share graphics memory, and then only their
 * numbers. Both sides come from the same build, so there is no version. */

#ifndef TVSTAGE_H
#define TVSTAGE_H

#include <errno.h>
#include <stdint.h>
#include <string.h>
#include <sys/socket.h>
#include <sys/uio.h>
#include <unistd.h>

#define STAGE_IMAGES 8 /* The most pictures that a game may use in turn. */
#define NO_IMAGE UINT32_MAX

enum stage_kind
{
   STAGE_CHAIN = 1, /* The game's pictures, with one file for each. */
   STAGE_FRAME,     /* A picture is finished. The game waits for STAGE_GO. */
   STAGE_END,       /* The game takes its pictures away. It waits for STAGE_GO. */
   STAGE_GO,        /* The TV has the picture. It is time for the next one. */
};

struct stage_message
{
   uint32_t kind;
   uint32_t chain;  /* Which set of pictures, counted from 1. */
   uint32_t image;  /* FRAME: the finished one. GO: one that the game may draw on again. */
   uint32_t count, width, height, format, usage; /* CHAIN */
   uint64_t size;   /* CHAIN: the memory of each picture. */
};

/* Send a message, and files with it. Return 0, or -1 if the other side is gone. */
static inline int stage_send(int socket, const struct stage_message *message, const int *files,
                             uint32_t count)
{
   if (count > STAGE_IMAGES)
      return -1;
   union
   {
      struct cmsghdr header;
      char space[CMSG_SPACE(STAGE_IMAGES * sizeof(int))];
   } extra;
   struct iovec part = { (void *)message, sizeof(*message) };
   struct msghdr packet = { .msg_iov = &part, .msg_iovlen = 1 };
   if (count)
   {
      memset(&extra, 0, sizeof(extra));
      packet.msg_control = extra.space;
      packet.msg_controllen = CMSG_SPACE(count * sizeof(int));
      struct cmsghdr *header = CMSG_FIRSTHDR(&packet);
      header->cmsg_level = SOL_SOCKET;
      header->cmsg_type = SCM_RIGHTS;
      header->cmsg_len = CMSG_LEN(count * sizeof(int));
      memcpy(CMSG_DATA(header), files, count * sizeof(int));
   }
   ssize_t sent;
   do
      sent = sendmsg(socket, &packet, MSG_NOSIGNAL);
   while (sent < 0 && errno == EINTR);
   return sent == (ssize_t)sizeof(*message) ? 0 : -1;
}

/* Wait for a message. `files` has room for STAGE_IMAGES, and `count` says how many
 * came. Return 0, or -1 if the other side is gone. */
static inline int stage_receive(int socket, struct stage_message *message, int *files,
                                uint32_t *count)
{
   union
   {
      struct cmsghdr header;
      char space[CMSG_SPACE(STAGE_IMAGES * sizeof(int))];
   } extra;
   struct iovec part = { message, sizeof(*message) };
   struct msghdr packet = { .msg_iov = &part, .msg_iovlen = 1, .msg_control = extra.space,
                            .msg_controllen = sizeof(extra.space) };
   *count = 0;
   ssize_t got;
   do
      got = recvmsg(socket, &packet, MSG_CMSG_CLOEXEC);
   while (got < 0 && errno == EINTR);
   int overflow = (packet.msg_flags & MSG_CTRUNC) != 0;
   for (struct cmsghdr *header = got >= 0 ? CMSG_FIRSTHDR(&packet) : NULL; header;
        header = CMSG_NXTHDR(&packet, header))
      if (header->cmsg_level == SOL_SOCKET && header->cmsg_type == SCM_RIGHTS
          && header->cmsg_len >= CMSG_LEN(0))
      {
         size_t incoming = (header->cmsg_len - CMSG_LEN(0)) / sizeof(int);
         for (size_t i = 0; i < incoming; i++)
         {
            int fd;
            memcpy(&fd, CMSG_DATA(header) + i * sizeof(int), sizeof(int));
            if (*count < STAGE_IMAGES && !overflow)
               files[(*count)++] = fd;
            else
            {
               close(fd);
               overflow = 1;
            }
         }
      }
   if (got == (ssize_t)sizeof(*message) && !overflow)
      return 0;
   for (uint32_t i = 0; i < *count; i++)
      close(files[i]);
   *count = 0;
   return -1;
}

#endif
