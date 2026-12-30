/* Minimal 32-bit XFree86-VidModeExtension shim for games running inside Xvfb.
 *
 * GameMaker 1.4's Linux runner (AM2R) calls XF86VidModeGetAllModeLines() on startup
 * without checking whether the X server supports XFree86-VidModeExtension, crashing
 * inside Xvfb when modes is NULL. Returning one mode matching TUBEPLAY_STAGE_SIZE
 * lets the runner open its window cleanly without touching real display modes.
 */

#include <stddef.h>

extern void *calloc(size_t nmemb, size_t size);
extern void free(void *ptr);
extern char *getenv(const char *name);

typedef struct {
    unsigned int dotclock;
    unsigned short hdisplay, hsyncstart, hsyncend, htotal, hskew;
    unsigned short vdisplay, vsyncstart, vsyncend, vtotal;
    unsigned int flags;
    int privsize;
    void *c_private;
} ModeInfo;

static int parse_size(const char *text, unsigned short *w, unsigned short *h)
{
    unsigned int a = 0, b = 0;
    if (!text)
        return 0;
    while (*text >= '0' && *text <= '9')
        a = a * 10 + (unsigned int)(*text++ - '0');
    if (*text++ != 'x' || a == 0 || a > 8192)
        return 0;
    while (*text >= '0' && *text <= '9')
        b = b * 10 + (unsigned int)(*text++ - '0');
    if (*text != '\0' || b == 0 || b > 8192)
        return 0;
    *w = (unsigned short)a;
    *h = (unsigned short)b;
    return 1;
}

int XF86VidModeQueryVersion(void *dpy, int *major, int *minor);
int XF86VidModeGetAllModeLines(void *dpy, int screen, int *count, ModeInfo ***modes);
int XF86VidModeSwitchToMode(void *dpy, int screen, ModeInfo *modeline);
int XF86VidModeSetViewPort(void *dpy, int screen, int x, int y);

int XF86VidModeQueryVersion(void *dpy, int *major, int *minor)
{
    (void)dpy;
    if (major)
        *major = 2;
    if (minor)
        *minor = 2;
    return 1;
}

int XF86VidModeGetAllModeLines(void *dpy, int screen, int *count, ModeInfo ***modes)
{
    (void)dpy;
    (void)screen;
    if (!modes)
        return 0;
    unsigned short w = 640, h = 480;
    parse_size(getenv("TUBEPLAY_STAGE_SIZE"), &w, &h);
    ModeInfo **list = calloc(1, sizeof(*list));
    ModeInfo *m = calloc(1, sizeof(*m));
    if (!list || !m) {
        free(list);
        free(m);
        return 0;
    }
    m->dotclock = 25175;
    m->hdisplay = m->hsyncstart = m->hsyncend = m->htotal = w;
    m->vdisplay = m->vsyncstart = m->vsyncend = m->vtotal = h;
    list[0] = m;
    if (count)
        *count = 1;
    *modes = list;
    return 1;
}

int XF86VidModeSwitchToMode(void *dpy, int screen, ModeInfo *modeline)
{
    (void)dpy;
    (void)screen;
    (void)modeline;
    return 1;
}

int XF86VidModeSetViewPort(void *dpy, int screen, int x, int y)
{
    (void)dpy;
    (void)screen;
    (void)x;
    (void)y;
    return 1;
}
