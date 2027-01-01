/* A game controller for the sandbox: answers what programs ask an event device.
 *
 * The device itself is a pseudo terminal that inside.py writes the events into. The
 * dynamic loader loads this through LD_AUDIT, and sends each call of ioctl() here. */
#define _GNU_SOURCE
#include <link.h>
#include <linux/input.h>
#include <string.h>

static const int keys[] = { 0x130, 0x131, 0x133, 0x134, 0x136, 0x137,
                            0x13A, 0x13B, 0x13C, 0x13D, 0x13E };
static const struct { int code, low, high; } axes[] = {
   { 0, -32768, 32767 }, { 1, -32768, 32767 }, { 2, 0, 255 }, { 3, -32768, 32767 },
   { 4, -32768, 32767 }, { 5, 0, 255 }, { 16, -1, 1 }, { 17, -1, 1 },
};
#define EACH(i, list) for (size_t i = 0; i < sizeof(list) / sizeof(*list); i++)

static int (*real)(int, unsigned long, void *);

static int answer(int fd, unsigned long request, unsigned char *out)
{
   if (_IOC_TYPE(request) != 'E')
      return real(fd, request, out);
   int number = _IOC_NR(request), size = _IOC_SIZE(request);
   if (_IOC_DIR(request) != _IOC_READ)
      return 0;
   memset(out, 0, size);
   if (number == 0x02)
      memcpy(out, &(struct input_id){ 3, 0x045E, 0x028E, 0x0110 }, sizeof(struct input_id));
   else if (number == 0x06)
   {
      strncpy((char *)out, "Microsoft X-Box 360 pad", size - 1);
      return strlen((char *)out) + 1; /* As the kernel does. */
   }
   else if (number == 0x20)
      out[0] = 1 << EV_KEY | 1 << EV_ABS, out[2] = 1 << (EV_FF - 16);
   else if (number == 0x20 + EV_KEY)
      EACH(i, keys) out[keys[i] / 8] |= 1 << keys[i] % 8;
   else if (number == 0x20 + EV_ABS)
      EACH(i, axes) out[axes[i].code / 8] |= 1 << axes[i].code % 8;
   else if (number >= 0x40 && number < 0x80)
      EACH(i, axes) if (axes[i].code == number - 0x40)
         memcpy(out, &(struct input_absinfo){ .minimum = axes[i].low, .maximum = axes[i].high },
                sizeof(struct input_absinfo));
   return size;
}

unsigned la_version(unsigned version) { return version; }

unsigned la_objopen(struct link_map *map, Lmid_t id, uintptr_t *cookie)
{
   (void)map; (void)id; (void)cookie;
   return LA_FLG_BINDTO | LA_FLG_BINDFROM;
}

uintptr_t la_symbind64(Elf64_Sym *symbol, unsigned index, uintptr_t *from, uintptr_t *to,
                       unsigned *flags, const char *name)
{
   (void)index; (void)from; (void)to; (void)flags;
   if (strcmp(name, "ioctl"))
      return symbol->st_value;
   real = (int (*)(int, unsigned long, void *))symbol->st_value;
   return (uintptr_t)answer;
}
