/* Every order of events at the end of a loan, tried on the real tvborrow.c.
 *
 * test_tvborrow.c plays the orders that somebody thought of. This plays all but the
 * known limits below: wherever tvborrow calls the system, everything that can happen
 * meanwhile happens in one run or another. When GNOME would abort, it prints the order.
 * A run ends early where an earlier one has been in the same situation.
 *
 * GNOME's part follows mutter 50.1: meta-drm-lease.c, meta-wayland-drm-lease.c and
 * meta-kms-impl-device.c. tools/vm/lease_check.py tries the same with the real one.
 * Run that, too, when GNOME changes there.
 */

#define _GNU_SOURCE
#include <errno.h>
#include <execinfo.h>
#include <fcntl.h>
#include <poll.h>
#include <setjmp.h>
#include <signal.h>
#include <stdbool.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/ioctl.h>
#include <sys/prctl.h>
#include <sys/signalfd.h>
#include <sys/wait.h>
#include <time.h>
#include <unistd.h>
#include <wayland-client.h>
#include <drm.h>
#include <drm_mode.h>

#include "drm-lease-v1.h"

static int fake_ioctl(int fd, unsigned long request, void *argument);
static int fake_poll(struct pollfd *fds, nfds_t count, int timeout);
static int fake_close(int fd);
static int fake_clock(clockid_t clock, struct timespec *at);
static pid_t fake_waitpid(pid_t pid, int *status, int options);
static int fake_dispatch_pending(struct wl_display *d);
static void fake_disconnect(struct wl_display *d);
static void fake_lease_destroy(struct wp_drm_lease_v1 *l);
static int fake_callback_listener(struct wl_callback *c, const struct wl_callback_listener *l,
                                  void *data);
static FILE *fake_fopen(const char *path, const char *mode);

#define ioctl fake_ioctl
#define poll fake_poll
#define close fake_close
#define clock_gettime fake_clock
#define waitpid fake_waitpid
#define read(fd, data, size) ((void)(fd), (void)(data), (ssize_t)-1) /* No signals. */
#define fopen fake_fopen
#define getenv(name) ((void)(name), "status")
#define wl_display_prepare_read(d) ((void)(d), 0)
#define wl_display_read_events(d) ((void)(d), 0)
#define wl_display_cancel_read(d) ((void)(d))
#define wl_display_flush(d) ((void)(d))
#define wl_display_get_fd(d) ((void)(d), 99)
#define wl_display_dispatch_pending fake_dispatch_pending
#define wl_display_disconnect fake_disconnect
#define wl_display_sync(d) ((void)(d), (struct wl_callback *)&something)
#define wl_callback_add_listener fake_callback_listener
#define wl_callback_destroy(c) ((void)(c))
#define wp_drm_lease_v1_destroy fake_lease_destroy
#define wp_drm_lease_connector_v1_add_listener(c, l, data) ((void)(c), (void)(l), (void)(data))
#define wp_drm_lease_connector_v1_destroy(c) ((void)(c))

static int something; /* What the pointers point to that nobody follows. */

#define main tvborrow_main
#include "../../native/display/tvborrow.c"
#undef main
#undef fopen

#define CHECK(what) do { \
      if (!(what)) \
         fail(#what); \
   } while (0)

/* --- One order after another ------------------------------------------------ */

#define MOST 200
#define SWITCHES 3 /* How often the player goes to a text console. */

static int choices[MOST], widths[MOST], length, at;
static const char *story[MOST];
static int told;

static void tell(const char *what)
{
   if (told < MOST)
      story[told++] = what;
}

static void fail(const char *what)
{
   fprintf(stderr, "tvborrow.c breaks the rule: %s\nIt happens in this order:\n", what);
   for (int i = 0; i < told; i++)
      fprintf(stderr, "  %2d. %s\n", i + 1, story[i]);
   fprintf(stderr, "See docs/adr/0005-games-borrow-the-tv-from-gnome.md.\n");
   exit(1);
}

static bool another_order(void)
{
   while (length && ++choices[length - 1] == widths[length - 1])
      length--;
   return length > 0;
}

/* --- GNOME, the kernel and the player ---------------------------------------- */

static int holds;      /* How often GNOME holds the card open. At 0 it aborts. */
static bool known;     /* GNOME believes that the loan runs. */
static bool listed;    /* It would end the loan when the layout changes or it leaves. */
static bool resource;  /* It has the Wayland object of the loan. */
static bool loan;      /* The loan runs in the kernel. */
static bool master;    /* GNOME has the screens, and may end and list loans. */
static bool message;   /* The kernel's message about an ended loan is on its way. */
static bool news[2 * SWITCHES]; /* That GNOME lost the screens (false) or got them back. */
static int news_first, news_last, leaves;
static bool lent;      /* The session has not changed the layout yet. */
static bool giving_back, connected, asked_to_end, asked_to_answer;
/* What GNOME has sent, and tvborrow has not read. */
static bool sent_offer, sent_finished, sent_answer;
static bool returned;
static int64_t clock_ms;
static const struct wl_callback_listener *answer_to;
static void *answer_data;
static jmp_buf over;
enum end { DONE, WAITS, BEEN_HERE, ABORTS };

/* Known limits: orders that still make GNOME abort. They are left out, and then each is
 * let in, and has to abort. When one no longer does, this test fails: delete it here.
 *
 * To do: close the file first after every game, as after a visit to a console. That
 * survives every order here. But each game would then end with the kernel's message in
 * place of GNOME's answer, and leave GNOME a hold too many (mark_revoked() gives none
 * back). So it needs a try on a real TV. */
enum limit { NONE, LEAVES_BEFORE_THE_REQUEST_IS_READ, BACK_BEFORE_A_LOOK, LIMITS };
static const char *limits[LIMITS] = {
   [LEAVES_BEFORE_THE_REQUEST_IS_READ] = "leaves before GNOME has read tvborrow's request",
   [BACK_BEFORE_A_LOOK] = "is away for less than WATCH_MS",
};
static enum limit let_in;

/* Each try to end the loan gives up one hold, even when it fails. */
static void gnome_tries(int times)
{
   if (!known)
      return;
   if (loan && master)
   {
      holds--;
      known = listed = loan = false;
      message = sent_finished = true;
   }
   else
      holds -= times;
   if (holds <= 0 && let_in)
      longjmp(over, ABORTS);
   CHECK(holds > 0 && "GNOME survives");
}

static uint64_t seen[1 << 16];
static int seen_count;

/* Return whether a run has been here before: the same facts, at the same place in
 * tvborrow.c. The clock is not among them, because only an end of a wait moves it. */
static bool been_here(void)
{
   void *place[16] = { 0 };
   backtrace(place, 16);
   int waiting = 0;
   for (int i = news_first; i < news_last; i++)
      waiting = waiting * 3 + 1 + news[i];
   int facts[] = { holds, known, listed, resource, loan, master, message, waiting, leaves, lent,
                   giving_back, connected, asked_to_end, asked_to_answer, sent_offer,
                   sent_finished, sent_answer, returned, lease != NULL, lease_fd, lease_over,
                   was_away, offered_again };
   uint64_t hash = 14695981039346656037u;
   for (size_t i = 0; i < sizeof(place); i++)
      hash = (hash ^ ((unsigned char *)place)[i]) * 1099511628211u;
   for (size_t i = 0; i < sizeof(facts); i++)
      hash = (hash ^ ((unsigned char *)facts)[i]) * 1099511628211u;
   size_t slot = hash % (1 << 16);
   for (; seen[slot]; slot = (slot + 1) % (1 << 16))
      if (seen[slot] == hash)
         return true;
   CHECK(++seen_count < 1 << 15);
   seen[slot] = hash;
   return false;
}

/* Return a number below `width`: another one in each run, until all had their turn. */
static int choose(int width)
{
   if (at == length)
   {
      if (been_here())
         longjmp(over, BEEN_HERE);
      CHECK(length < MOST);
      choices[length] = 0;
      widths[length++] = width;
   }
   CHECK(widths[at] == width);
   return choices[at++];
}

enum event { KERNEL, REQUEST, HANG_UP, SCREENS, LAYOUT, LEAVE, RETURN, EVENTS };

static bool can_happen(enum event event)
{
   switch (event)
   {
      case KERNEL: return message;
      case REQUEST: return connected && (asked_to_end || asked_to_answer);
      case HANG_UP: return !connected && resource;
      case SCREENS: return news_first < news_last;
      case LAYOUT: return giving_back && lent; /* The session does not wait forever. */
      case LEAVE:
         return master && leaves < SWITCHES
                && (let_in == LEAVES_BEFORE_THE_REQUEST_IS_READ || !(asked_to_end && known));
      case RETURN:
         return !master
                && (let_in == BACK_BEFORE_A_LOOK || was_away || lease_over || !connected);
      default: return false;
   }
}

static void happen(enum event event)
{
   switch (event)
   {
      case KERNEL:
         tell(master ? "GNOME hears from the kernel that the loan ended"
                     : "GNOME hears from the kernel, but may not list the loans");
         message = false;
         if (master && known && !loan)
         {
            known = listed = false;
            sent_finished = true;
         }
         break;
      case REQUEST: /* The request is one try, and removing the Wayland object another. */
         tell("GNOME reads tvborrow's request");
         if (asked_to_end)
         {
            gnome_tries(2);
            resource = false;
         }
         sent_answer |= asked_to_answer;
         asked_to_end = asked_to_answer = false;
         break;
      case HANG_UP: /* Requests that GNOME has not read are lost. */
         tell("GNOME notices that tvborrow is gone");
         resource = false;
         gnome_tries(1);
         break;
      case SCREENS:
         if (news[news_first++])
         {
            tell("GNOME resumes");
            sent_offer |= lent;
            break;
         }
         tell("GNOME pauses");
         if (listed)
            gnome_tries(1);
         listed = false;
         break;
      case LAYOUT:
         tell("the session changes the layout");
         lent = false;
         if (listed)
            gnome_tries(1);
         listed = false;
         break;
      case LEAVE:
         tell("the player goes to a text console");
         master = news[news_last++] = false;
         leaves++;
         break;
      case RETURN:
         tell("the player comes back");
         master = news[news_last++] = true;
         break;
      default:
         break;
   }
}

/* Let one of the possible things happen, or nothing if that is possible, too. */
static bool something_happens(bool or_nothing)
{
   enum event possible[EVENTS];
   int count = 0;
   for (enum event event = 0; event < EVENTS; event++)
      if (can_happen(event))
         possible[count++] = event;
   if (!count)
      return false;
   int chosen = choose(count + or_nothing);
   if (chosen == count)
      return false;
   happen(possible[chosen]);
   return true;
}

/* --- What tvborrow calls ------------------------------------------------------ */

static int fake_ioctl(int fd, unsigned long request, void *argument)
{
   (void)fd; (void)argument;
   while (something_happens(true))
      ;
   if (request != DRM_IOCTL_MODE_LIST_LESSEES)
      return -1; /* The dithering. Only the time that it takes matters here. */
   errno = EACCES;
   return master ? 0 : -1;
}

static int fake_poll(struct pollfd *fds, nfds_t count, int timeout)
{
   (void)count;
   bool mail = sent_offer || sent_finished || sent_answer;
   bool happened = something_happens(mail || timeout >= 0);
   fds[0].revents = POLLIN;
   if (mail || happened)
      return 1;
   if (timeout < 0)
      longjmp(over, WAITS);
   if (timeout != WATCH_MS)
      tell("a timeout of tvborrow runs out");
   clock_ms += timeout;
   return 0;
}

static int fake_dispatch_pending(struct wl_display *d)
{
   (void)d;
   if (sent_offer)
      on_connector(NULL, NULL, NULL);
   if (sent_finished)
      on_over(NULL, NULL);
   if (sent_answer)
      answer_to->done(answer_data, NULL, 0);
   sent_offer = sent_finished = sent_answer = false;
   return 0;
}

static int fake_clock(clockid_t clock, struct timespec *now)
{
   (void)clock;
   *now = (struct timespec){ .tv_sec = clock_ms / 1000, .tv_nsec = clock_ms % 1000 * 1000000 };
   return 0;
}

static pid_t fake_waitpid(pid_t pid, int *status, int options)
{
   (void)options;
   *status = 0;
   if (!choose(2))
      return 0;
   tell("the game ends");
   return pid;
}

static int fake_close(int fd)
{
   if (fd < 0)
      return 0;
   tell("tvborrow closes the file");
   message |= loan;
   loan = false;
   return 0;
}

static void fake_lease_destroy(struct wp_drm_lease_v1 *l)
{
   (void)l;
   tell("tvborrow asks GNOME to end the loan");
   asked_to_end = true;
}

static int fake_callback_listener(struct wl_callback *c, const struct wl_callback_listener *l,
                                  void *data)
{
   (void)c;
   answer_to = l;
   answer_data = data;
   asked_to_answer = true;
   return 0;
}

static void fake_disconnect(struct wl_display *d)
{
   (void)d;
   while (something_happens(true))
      ;
   tell("tvborrow hangs up");
   connected = false;
}

static FILE *fake_fopen(const char *path, const char *mode)
{
   (void)path; (void)mode;
   tell("tvborrow reports that GNOME has the TV back");
   CHECK(!known && "GNOME is done with the loan when tvborrow says so");
   returned = true;
   return fmemopen(NULL, 64, "w");
}

/* --- The runs ----------------------------------------------------------------- */

static void start(void)
{
   display = (struct wl_display *)&something;
   lease = (struct wp_drm_lease_v1 *)&something;
   lease_fd = 420;
   lease_over = was_away = offered_again = false;
   offer_count = 0;
   dithering = 1;

   holds = 2;
   known = listed = resource = loan = master = lent = connected = true;
   message = giving_back = asked_to_end = asked_to_answer = returned = false;
   sent_offer = sent_finished = sent_answer = false;
   news_first = news_last = leaves = 0;
   clock_ms = 1000;
   at = told = 0;
}

/* Return how many orders there are, or 0 when GNOME aborts in one that was let in. */
static int try_every_order(enum limit limit)
{
   static int runs, confirmed, failed_tries, waits;
   runs = confirmed = failed_tries = waits = length = seen_count = 0;
   memset(seen, 0, sizeof(seen));
   let_in = limit;
   do
   {
      start();
      switch ((enum end)setjmp(over))
      {
         case DONE:
            wait_for_game(1, -1);
            giving_back = true;
            give_back();
            /* The end of the program closes what is still open. */
            if (lease_fd >= 0)
               fake_close(lease_fd);
            if (connected)
               fake_disconnect(NULL);
            while (something_happens(false))
               ;
            confirmed += returned;
            break;
         case WAITS:
            CHECK(leaves > 0 && "tvborrow only waits for good when the player left");
            waits++;
            break;
         case ABORTS:
            return 0;
         case BEEN_HERE:
            break;
      }
      failed_tries += holds == 1 && known;
      runs++;
   } while (another_order());
   /* Otherwise the events above no longer reach the parts that matter. */
   at = told = 0;
   CHECK(confirmed && failed_tries && waits);
   return runs;
}

int main(void)
{
   printf("tvborrow: GNOME survives %d orders of events, all but the known limits\n", try_every_order(NONE));
   for (enum limit limit = NONE + 1; limit < LIMITS; limit++)
   {
      if (try_every_order(limit))
      {
         fprintf(stderr, "GNOME now survives when the player %s.\n"
                 "Good: delete that limit from %s.\n", limits[limit], __FILE__);
         return 1;
      }
      printf("known limit: GNOME aborts when the player %s (%s)\n", limits[limit], __FILE__);
   }
   return 0;
}
