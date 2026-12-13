/* SPDX-License-Identifier: GPL-3.0-or-later
 * Memory shared by the A32XDisplays plugin and its WebKit helper (anonymous shared memory object,
 * inherited by the helper as a file descriptor). Each ring and each seqlock has one writer.
 */
#pragma once
#include <stdatomic.h>
#include <stdint.h>
#include <string.h>

#define A32XD_MAGIC 0x41333244u
#define A32XD_VERSION 1u
#define A32XD_SURFACES 3
#define A32XD_MAX_VARS 8192
#define A32XD_KEY_LEN 112
#define A32XD_STR_VARS 192
#define A32XD_STR_LEN 64
#define A32XD_RING_CAP (1u << 20)

typedef struct {
    const char *device; /* displays.json id, NULL for a headless host page */
    const char *page;   /* below Pages/VCockpit/Instruments/ */
    int index;          /* ?Index= */
    int css_w, css_h;   /* panel.cfg pixel_size: the page's layout size */
    int def_w, def_h;   /* texture size when displays.json does not say otherwise */
    float hz;           /* tick (and capture) rate */
} A32xdViewDef;

static const A32xdViewDef A32XD_VIEW_DEFS[] = {
    {0, "A32NX/SystemsHost/systems-host.html", 1, 16, 16, 0, 0, 30},
    {0, "A32NX/ExtrasHost/extras-host.html", 1, 16, 16, 0, 0, 15},
    {"a32x_pfd_l", "A32NX/PFD/pfd.html", 1, 768, 768, 768, 768, 30},
    {"a32x_nd_l", "A32NX/ND/nd.html", 1, 768, 768, 768, 768, 25},
    {"a32x_ewd", "A32NX/EWD/ewd.html", 1, 768, 768, 768, 768, 20},
    {"a32x_sd", "A32NX/SD/sd.html", 1, 768, 768, 768, 768, 15},
    {"a32x_pfd_r", "A32NX/PFD/pfd.html", 2, 768, 768, 768, 768, 20},
    {"a32x_nd_r", "A32NX/ND/nd.html", 2, 768, 768, 768, 768, 15},
    {"a32x_isis", "A32NX/ISIS/isis.html", 1, 512, 512, 512, 512, 20},
    {"a32x_clock", "A32NX/Clock/clock.html", 1, 256, 256, 256, 256, 4},
    {"a32x_dcdu", "A32NX/DCDU/dcdu.html", 1, 4096, 3072, 1024, 768, 5},
    {"a32x_mcdu", "A32NX/MCDU/mcdu.html", 1, 1024, 1024, 1024, 1024, 10},
    {"a32x_fcu", "A32NX/FCU/fcu.html", 1, 1280, 640, 1280, 640, 15},
    {"a32x_rmp", "A32NX/RMP/rmp.html", 1, 432, 512, 432, 512, 8},
    {"a32x_xpdr", "A32NX/ATC/atc.html", 1, 316, 128, 316, 128, 8},
    {"a32x_rtpi", "A32NX/RTPI/rtpi.html", 1, 338, 128, 338, 128, 5},
    {"a32x_bat", "A32NX/BAT/bat.html", 1, 256, 128, 256, 128, 5},
    {"a32x_efb", "A32NX/EFB/efb.html", 1, 1430, 1000, 1430, 1000, 15},
};
#define A32XD_VIEWS ((int)(sizeof(A32XD_VIEW_DEFS) / sizeof(A32XD_VIEW_DEFS[0])))
#define A32XD_MAX_VIEWS 24

/* ---- byte rings: single producer, single consumer ---- */
enum {
    A32XD_R_SET = 1,  /* page -> sim: name, unit, v0 */
    A32XD_R_KEY,      /* page -> sim: key event name, v0, v1 */
    A32XD_R_COMMBUS,  /* either way: name, payload */
    A32XD_R_LOG,      /* helper -> sim: payload for Log.txt */
    A32XD_R_HEVENT,   /* sim -> page: name */
    A32XD_R_MOUSE,    /* sim -> page: v0 = x, v1 = y, name = view index, payload = "0|1|2" or "w<clicks>" */
    A32XD_R_KEYBOARD  /* sim -> page: name = view index, payload = key */
};

typedef struct {
    _Atomic uint32_t head, tail;
    uint8_t data[A32XD_RING_CAP];
} A32xdRing;

typedef struct {
    uint32_t length, type;
    double v0, v1;
} A32xdRecord;

static inline void a32xd_ring_copy_in(A32xdRing *r, uint32_t at, const void *src, uint32_t n) {
    uint32_t o = at % A32XD_RING_CAP, first = n < A32XD_RING_CAP - o ? n : A32XD_RING_CAP - o;
    memcpy(r->data + o, src, first);
    if (n > first) memcpy(r->data, (const uint8_t *)src + first, n - first);
}
static inline void a32xd_ring_copy_out(const A32xdRing *r, uint32_t at, void *dst, uint32_t n) {
    uint32_t o = at % A32XD_RING_CAP, first = n < A32XD_RING_CAP - o ? n : A32XD_RING_CAP - o;
    memcpy(dst, r->data + o, first);
    if (n > first) memcpy((uint8_t *)dst + first, r->data, n - first);
}
/* 0 when the record does not fit (the consumer is stalled). */
static inline int a32xd_push(A32xdRing *r, uint32_t type, double v0, double v1, const char *name,
                             const char *unit, const char *payload) {
    name = name ? name : "";
    unit = unit ? unit : "";
    payload = payload ? payload : "";
    size_t a = strlen(name) + 1, b = strlen(unit) + 1, c = strlen(payload) + 1;
    size_t total = (sizeof(A32xdRecord) + a + b + c + 7) & ~(size_t)7;
    if (total > A32XD_RING_CAP / 2) return 0;
    uint32_t head = atomic_load_explicit(&r->head, memory_order_relaxed);
    uint32_t tail = atomic_load_explicit(&r->tail, memory_order_acquire);
    if (A32XD_RING_CAP - (head - tail) < total) return 0;
    A32xdRecord rec = {(uint32_t)total, type, v0, v1};
    uint32_t at = head;
    a32xd_ring_copy_in(r, at, &rec, sizeof rec);
    at += sizeof rec;
    a32xd_ring_copy_in(r, at, name, (uint32_t)a);
    at += (uint32_t)a;
    a32xd_ring_copy_in(r, at, unit, (uint32_t)b);
    at += (uint32_t)b;
    a32xd_ring_copy_in(r, at, payload, (uint32_t)c);
    atomic_store_explicit(&r->head, head + (uint32_t)total, memory_order_release);
    return 1;
}
/* Copies the next record into buf (cap bytes); returns 0 when the ring is empty. */
static inline int a32xd_pop(A32xdRing *r, A32xdRecord *rec, char *buf, size_t cap, const char **name,
                            const char **unit, const char **payload) {
    for (;;) {
        uint32_t tail = atomic_load_explicit(&r->tail, memory_order_relaxed);
        uint32_t head = atomic_load_explicit(&r->head, memory_order_acquire);
        if (head == tail) return 0;
        a32xd_ring_copy_out(r, tail, rec, sizeof *rec);
        if (rec->length < sizeof *rec + 3 || rec->length > head - tail) { /* corrupt: drop all */
            atomic_store_explicit(&r->tail, head, memory_order_release);
            return 0;
        }
        size_t body = rec->length - sizeof *rec;
        if (body >= cap) {
            atomic_store_explicit(&r->tail, tail + rec->length, memory_order_release);
            continue;
        }
        a32xd_ring_copy_out(r, tail + sizeof *rec, buf, (uint32_t)body);
        buf[body] = 0;
        *name = buf;
        *unit = *name + strlen(*name) + 1;
        *payload = *unit + strlen(*unit) + 1;
        atomic_store_explicit(&r->tail, tail + rec->length, memory_order_release);
        return 1;
    }
}

typedef struct {
    uint32_t magic, version;
    uint64_t total_size;
    _Atomic uint32_t plugin_beat;  /* one per simulator frame */
    _Atomic uint32_t helper_beat;  /* helper main loop */
    _Atomic uint32_t plugin_paused_render; /* nonzero: no display is visible, stop capturing */

    /* variables: the helper appends keys ("P:NAME|unit"), the plugin fills values */
    _Atomic uint32_t var_count;
    char keys[A32XD_MAX_VARS][A32XD_KEY_LEN];
    _Atomic uint32_t value_seq; /* seqlock over values, strings */
    double values[A32XD_MAX_VARS];
    int16_t string_slot[A32XD_MAX_VARS]; /* helper: -1, or the slot in strings[] */
    char strings[A32XD_STR_VARS][A32XD_STR_LEN];

    A32xdRing to_sim, to_page;

    /* frames */
    uint32_t view_w[A32XD_MAX_VIEWS], view_h[A32XD_MAX_VIEWS];
    uint64_t pixel_offset[A32XD_MAX_VIEWS];              /* RGBA frame for the upload fallback */
    _Atomic uint32_t ready[A32XD_MAX_VIEWS];
    _Atomic uint32_t frame_seq[A32XD_MAX_VIEWS];         /* seqlock over the presented frame */
    _Atomic uint32_t surface_id[A32XD_MAX_VIEWS][A32XD_SURFACES];
    _Atomic uint32_t surface_mode[A32XD_MAX_VIEWS];      /* 1: IOSurface zero copy */
    _Atomic uint32_t surface_front[A32XD_MAX_VIEWS];
    _Atomic uint32_t hidden[A32XD_MAX_VIEWS];            /* plugin: device not drawn lately */

    /* magnetic variation, degrees east positive, at lat -90..90 and lon -180..175 every 5 degrees */
    float magvar[37 * 72];
    _Atomic uint32_t magvar_ready;
} A32xdShared;
