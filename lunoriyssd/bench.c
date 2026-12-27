/* bench <folder>: measures a drive through a nameless file that disappears by itself, even after a crash.
   Prints "live <test> <bytes/s>" while it runs and "done <test> <bytes/s>" after each test. Writes at most about 7 GiB. */
#define _GNU_SOURCE
#include <errno.h>
#include <fcntl.h>
#include <linux/aio_abi.h>
#include <pthread.h>
#include <stdatomic.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/statvfs.h>
#include <sys/syscall.h>
#include <sys/random.h>
#include <time.h>
#include <unistd.h>

#define SIZE (1ULL << 30)
#define BIG (1u << 20)
#define MAXQ 32

static int fd;
static atomic_ullong bytes, claimed;
static atomic_int failed, running;
static double deadline;

typedef struct { int write, random, queue, threads; size_t block; double secs; uint64_t limit; const char *name; } Test;
typedef struct { const Test *t; uint64_t seed; } Job;

static double now(void) { struct timespec t; clock_gettime(CLOCK_MONOTONIC, &t); return t.tv_sec + t.tv_nsec / 1e9; }
static uint64_t next(uint64_t *s) { *s ^= *s << 13; *s ^= *s >> 7; *s ^= *s << 17; return *s; }

/* Hands out the next request; 0 when time or the amount to write is used up. */
static int prepare(Job *j, struct iocb *cb, void *buf) {
    const Test *t = j->t;
    uint64_t n = atomic_fetch_add(&claimed, t->block);
    if (n >= t->limit || now() > deadline || atomic_load(&failed)) return 0;
    memset(cb, 0, sizeof *cb);
    cb->aio_fildes = fd;
    cb->aio_lio_opcode = t->write ? IOCB_CMD_PWRITE : IOCB_CMD_PREAD;
    cb->aio_buf = (uintptr_t)buf;
    cb->aio_nbytes = t->block;
    cb->aio_offset = t->random ? next(&j->seed) % (SIZE / t->block) * t->block : n % SIZE;
    return 1;
}

static void fail(int e) { int none = 0; atomic_compare_exchange_strong(&failed, &none, e ? e : EIO); }

static void *work(void *arg) {
    Job *j = arg;
    const Test *t = j->t;
    aio_context_t ctx = 0;
    struct iocb cbs[MAXQ], *list[MAXQ];
    struct io_event ev[MAXQ];
    void *mem = NULL;
    int busy = 0;
    if (posix_memalign(&mem, 4096, t->block * t->queue)) { fail(ENOMEM); goto out; }
    for (size_t at = 0; at < t->block * t->queue; at += 256)   /* random data: some drives compress */
        if (getrandom((char *)mem + at, 256, 0) != 256) { fail(errno); goto out; }
    if (syscall(SYS_io_setup, t->queue, &ctx) < 0) { fail(errno); goto out; }
    int n = 0;
    for (int i = 0; i < t->queue; i++)
        if (prepare(j, &cbs[i], (char *)mem + i * t->block)) list[n++] = &cbs[i];
    while (n || busy) {
        for (int sent = 0; sent < n;) {
            long r = syscall(SYS_io_submit, ctx, n - sent, list + sent);
            if (r < 0) { if (errno == EAGAIN || errno == EINTR) continue; fail(errno); break; }
            sent += r; busy += r;
        }
        n = 0;
        if (!busy) break;
        long got = syscall(SYS_io_getevents, ctx, 1, t->queue, ev, NULL);
        if (got < 0) { if (errno == EINTR) continue; fail(errno); break; }
        for (long i = 0; i < got; i++) {
            struct iocb *cb = (struct iocb *)(uintptr_t)ev[i].obj;
            busy--;
            if (ev[i].res != (int64_t)t->block) { fail(ev[i].res < 0 ? -ev[i].res : EIO); continue; }
            atomic_fetch_add(&bytes, t->block);
            if (prepare(j, cb, (void *)(uintptr_t)cb->aio_buf)) list[n++] = cb;
        }
    }
out:
    if (ctx) syscall(SYS_io_destroy, ctx);   /* waits for what is still under way */
    free(mem);
    atomic_fetch_sub(&running, 1);
    return NULL;
}

static int run(const Test *t, int quiet) {
    pthread_t th[16];
    Job jobs[16];
    atomic_store(&bytes, 0); atomic_store(&claimed, 0); atomic_store(&running, t->threads);
    double begin = now(), shown = begin;
    uint64_t before = 0;
    deadline = begin + t->secs;
    for (int i = 0; i < t->threads; i++) {
        jobs[i] = (Job){t, 0};
        if (getrandom(&jobs[i].seed, 8, 0) != 8 || !jobs[i].seed) jobs[i].seed = 88172645463325252ULL + i;
        if ((errno = pthread_create(&th[i], NULL, work, &jobs[i]))) { perror("bench: thread"); exit(1); }
    }
    while (atomic_load(&running)) {
        usleep(2000);
        double n = now();
        if (!quiet && n - shown >= .1) {
            uint64_t b = atomic_load(&bytes);
            printf("live %s %.0f\n", t->name, (b - before) / (n - shown));
            shown = n; before = b;
        }
    }
    for (int i = 0; i < t->threads; i++) pthread_join(th[i], NULL);
    double took = now() - begin;
    if (atomic_load(&failed)) { fprintf(stderr, "%s\n", strerror(atomic_load(&failed))); return 1; }
    if (!quiet) printf("done %s %.0f\n", t->name, atomic_load(&bytes) / took);
    return 0;
}

int main(int argc, char **argv) {
    if (argc != 2) { fprintf(stderr, "usage: bench <folder>\n"); return 2; }
    setvbuf(stdout, NULL, _IOLBF, 0);
    struct statvfs v;
    if (statvfs(argv[1], &v)) { perror("bench"); return 1; }
    if ((uint64_t)v.f_bavail * v.f_frsize < 3 * SIZE) { fprintf(stderr, "At least 3 GB of free space are needed\n"); return 1; }
    fd = open(argv[1], O_TMPFILE | O_RDWR | O_DIRECT, 0600);
    if (fd < 0) { perror("bench"); return 1; }
    if ((errno = posix_fallocate(fd, 0, SIZE))) { perror("bench"); return 1; }
    const uint64_t G = 1ULL << 30;
    const Test fill = {1, 0, 8, 1, BIG, 120, G, "fill"};
    const Test tests[] = {
        {0, 0, 8, 1, BIG, 4, UINT64_MAX / 2, "seq-read"},
        {1, 0, 8, 1, BIG, 4, 4 * G, "seq-write"},
        {0, 1, 32, 8, 4096, 4, UINT64_MAX / 2, "rand-read"},
        {1, 1, 32, 8, 4096, 4, 2 * G, "rand-write"},
    };
    if (run(&fill, 1)) return 1;
    fsync(fd);
    for (size_t i = 0; i < sizeof tests / sizeof *tests; i++) if (run(&tests[i], 0)) return 1;
    return 0;
}
