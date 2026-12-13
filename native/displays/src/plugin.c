/* SPDX-License-Identifier: GPL-3.0-or-later
 * A32XDisplays.xpl: the A32X cockpit devices. FlyByWire's instruments run out of process in
 * a32x-display-host; this plugin creates the devices, feeds the host with variables from the A32X
 * provider API, passes events both ways and draws the finished frames. Everything here runs on the
 * simulator thread.
 */
#include <OpenGL/gl.h>
#include <OpenGL/glext.h>
#include <errno.h>
#include <fcntl.h>
#include <math.h>
#include <signal.h>
#include <spawn.h>
#include <stdarg.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/mman.h>
#include <sys/stat.h>
#include <sys/wait.h>
#include <time.h>
#include <unistd.h>

#include "XPLMDataAccess.h"
#include "XPLMDisplay.h"
#include "XPLMGraphics.h"
#include "XPLMMenus.h"
#include "XPLMPlugin.h"
#include "XPLMProcessing.h"
#include "XPLMScenery.h"
#include "XPLMUtilities.h"

#include "a32x_api.h"
#include "shared.h"
#include "surface.h"

extern char **environ;

#define CHILD_FD 3
#define MAX_RESTARTS 5
#define LOG_LIMIT 600

typedef struct {
    int view, w, h;
    XPLMAvionicsID av;
    XPLMCommandRef popup_command;
    XpKitSurface surface[A32XD_SURFACES];
    int texture[A32XD_SURFACES]; /* rectangle textures bound to the surfaces, 0 until first use */
    int upload_texture;
    int upload_ready;
    uint32_t uploaded_seq, seen_seq;
    float brightness;
} Device;

static Device devices[A32XD_MAX_VIEWS];
static int device_count;
static char plugin_dir[1024], html_dir[1100], helper_path[1100], log_path[1100], storage_path[1200], xplane_dir[1024];

static int shm_fd = -1;
static size_t shm_size;
static uint64_t pixel_offsets[A32XD_MAX_VIEWS];
static A32xdShared *shared;

static pid_t helper;
static int restarts, log_lines;
static double enable_time, next_spawn, spawn_time, beat_time, values_time, slow_time, connect_time;
static uint32_t last_beat;

static A32xApi api;
static XPLMPluginID systems_id = XPLM_NO_PLUGIN_ID;

static int surface_state; /* 0 not probed yet, 1 zero copy, -1 texture upload */

static char key_copy[A32XD_MAX_VARS][A32XD_KEY_LEN];
static const char *key_unit[A32XD_MAX_VARS];
static uint32_t keys_parsed;
static double staged_values[A32XD_MAX_VARS];
static char staged_strings[A32XD_STR_VARS][A32XD_STR_LEN];

static float magvar[37 * 72];
static int magvar_done;

/* MCDU popup typing. The page delays each key by a random 150-200 ms, so presses closer together than
 * that jitter would arrive out of order: they are released one every 60 ms. */
#define TYPED 64
static char typed[TYPED][12];
static unsigned typed_head, typed_tail;
static double typed_time;

static XPLMMenuID menu;
static int menu_item = -1;

static double clock_s(void) {
    struct timespec t;
    clock_gettime(CLOCK_MONOTONIC, &t);
    return (double)t.tv_sec + t.tv_nsec * 1e-9;
}

static void plog(const char *format, ...) __attribute__((format(printf, 1, 2)));
static void plog(const char *format, ...) {
    char line[1200];
    int n = snprintf(line, sizeof line, "A32XDisplays: ");
    va_list args;
    va_start(args, format);
    vsnprintf(line + n, sizeof line - (size_t)n - 1, format, args);
    va_end(args);
    strlcat(line, "\n", sizeof line);
    XPLMDebugString(line);
}

/* ------------------------------------------------------------------ displays.json */
static const char *find_in(const char *from, const char *to, const char *key) {
    char quoted[32];
    snprintf(quoted, sizeof quoted, "\"%s\"", key);
    const char *p = strstr(from, quoted);
    if (!p || p >= to) return NULL;
    p += strlen(quoted);
    while (p < to && (*p == ' ' || *p == ':' || *p == '\t')) ++p;
    return p < to ? p : NULL;
}

static int load_devices(void) {
    static char text[1 << 16];
    char path[1200];
    snprintf(path, sizeof path, "%s/displays.json", plugin_dir);
    FILE *f = fopen(path, "r");
    if (!f) {
        plog("cannot open %s", path);
        return 0;
    }
    size_t n = fread(text, 1, sizeof text - 1, f);
    fclose(f);
    text[n] = 0;
    device_count = 0;
    const char *p = strstr(text, "\"devices\"");
    while (p && (p = strchr(p, '{')) != NULL && device_count < A32XD_MAX_VIEWS) {
        const char *end = strchr(p, '}');
        if (!end) break;
        const char *id = find_in(p, end, "id"), *w = find_in(p, end, "w"), *h = find_in(p, end, "h");
        p = end;
        if (!id || *id != '"' || !w || !h) continue;
        ++id;
        const char *quote = strchr(id, '"');
        if (!quote) continue;
        int view = -1;
        for (int i = 0; i < A32XD_VIEWS; ++i) {
            const char *d = A32XD_VIEW_DEFS[i].device;
            if (d && strlen(d) == (size_t)(quote - id) && !strncmp(d, id, strlen(d))) view = i;
        }
        Device *dev = &devices[device_count];
        memset(dev, 0, sizeof *dev);
        dev->view = view;
        dev->w = atoi(w);
        dev->h = atoi(h);
        dev->brightness = 1;
        if (view < 0 || dev->w < 16 || dev->w > 4096 || dev->h < 16 || dev->h > 4096) {
            plog("displays.json: no instrument for device '%.*s'", (int)(quote - id), id);
            continue;
        }
        ++device_count;
    }
    return device_count;
}

/* ------------------------------------------------------------------ shared memory */
static size_t page_align(size_t n) { return (n + 16383) & ~(size_t)16383; }

static int shm_setup(void) {
    size_t size = page_align(sizeof(A32xdShared));
    for (int i = 0; i < device_count; ++i) {
        pixel_offsets[devices[i].view] = size;
        size += page_align((size_t)devices[i].w * (size_t)devices[i].h * 4);
    }
    char name[32];
    int fd = -1;
    for (int attempt = 0; attempt < 8 && fd < 0; ++attempt) {
        snprintf(name, sizeof name, "/a32xd-%d-%d", (int)getpid(), attempt);
        fd = shm_open(name, O_RDWR | O_CREAT | O_EXCL, 0600);
        if (fd < 0 && errno != EEXIST) break;
    }
    if (fd < 0) return 0;
    shm_unlink(name); /* reachable only through the descriptor and mappings */
    shm_fd = fcntl(fd, F_DUPFD_CLOEXEC, 10);
    close(fd);
    if (shm_fd < 0 || ftruncate(shm_fd, (off_t)size)) return 0;
    void *m = mmap(NULL, size, PROT_READ | PROT_WRITE, MAP_SHARED, shm_fd, 0);
    if (m == MAP_FAILED) return 0;
    shared = m;
    shm_size = size;
    return 1;
}

static void publish_surfaces(void) {
    for (int i = 0; i < device_count; ++i) {
        Device *d = &devices[i];
        for (int s = 0; s < A32XD_SURFACES; ++s)
            atomic_store_explicit(&shared->surface_id[d->view][s], xpkit_surface_id(d->surface[s]), memory_order_release);
        atomic_store_explicit(&shared->surface_mode[d->view], surface_state == 1 ? 1u : 0u, memory_order_release);
    }
}

/* A fresh region for every helper start: the helper numbers the variables from zero. */
static void shared_reset(void) {
    memset(shared, 0, sizeof *shared);
    shared->magic = A32XD_MAGIC;
    shared->version = A32XD_VERSION;
    shared->total_size = shm_size;
    for (int i = 0; i < device_count; ++i) {
        Device *d = &devices[i];
        shared->view_w[d->view] = (uint32_t)d->w;
        shared->view_h[d->view] = (uint32_t)d->h;
        shared->pixel_offset[d->view] = pixel_offsets[d->view];
        atomic_store(&shared->surface_front[d->view], A32XD_SURFACES + 1u); /* nothing presented yet */
        d->seen_seq = d->uploaded_seq = 0;
    }
    keys_parsed = 0;
    memset(staged_values, 0, sizeof staged_values);
    memset(staged_strings, 0, sizeof staged_strings);
    if (magvar_done) {
        memcpy(shared->magvar, magvar, sizeof magvar);
        atomic_store(&shared->magvar_ready, 1);
    }
    publish_surfaces();
}

/* ------------------------------------------------------------------ magnetic variation */
static double wrap180(double a) {
    while (a > 180) a -= 360;
    while (a < -180) a += 360;
    return a;
}
static void build_magvar(void) {
    XPLMDataRef lat_ref = XPLMFindDataRef("sim/flightmodel/position/latitude");
    XPLMDataRef lon_ref = XPLMFindDataRef("sim/flightmodel/position/longitude");
    double sign = -1; /* X-Plane counts west variation as positive */
    if (lat_ref && lon_ref) {
        /* settle the sign where X-Plane converts headings itself: magnetic heading of true north = -east variation */
        double east = -wrap180(XPLMDegTrueToDegMagnetic(0));
        double here = XPLMGetMagneticVariation(XPLMGetDatad(lat_ref), XPLMGetDatad(lon_ref));
        if (fabs(east) > 0.7 && fabs(here) > 0.7) sign = east * here > 0 ? 1 : -1;
    }
    for (int row = 0; row < 37; ++row)
        for (int col = 0; col < 72; ++col)
            magvar[row * 72 + col] = (float)(sign * XPLMGetMagneticVariation(-90 + 5 * row, -180 + 5 * col));
    magvar_done = 1;
}

/* ------------------------------------------------------------------ helper process */
static int spawn_helper(void) {
    struct stat st;
    if (stat(helper_path, &st) || !S_ISREG(st.st_mode)) {
        plog("display host missing: %s", helper_path);
        return 0;
    }
    if (!(st.st_mode & S_IXUSR)) chmod(helper_path, (st.st_mode & 0777) | 0755);
    shared_reset();

    /* without the DYLD_ variables of the simulator's own launch environment */
    char *env[512];
    int n = 0;
    for (char **e = environ; *e && n < 511; ++e)
        if (strncmp(*e, "DYLD_", 5)) env[n++] = *e;
    env[n] = NULL;

    char fd_arg[16];
    snprintf(fd_arg, sizeof fd_arg, "fd:%d", CHILD_FD);
    char *argv[] = {helper_path, fd_arg, html_dir, xplane_dir, storage_path, NULL};
    posix_spawn_file_actions_t actions;
    posix_spawnattr_t attr;
    posix_spawn_file_actions_init(&actions);
    posix_spawnattr_init(&attr);
    posix_spawnattr_setflags(&attr, POSIX_SPAWN_CLOEXEC_DEFAULT);
    posix_spawn_file_actions_addopen(&actions, 0, "/dev/null", O_RDONLY, 0);
    posix_spawn_file_actions_addopen(&actions, 1, "/dev/null", O_WRONLY, 0);
    posix_spawn_file_actions_addopen(&actions, 2, log_path, O_WRONLY | O_CREAT | O_TRUNC, 0644);
    posix_spawn_file_actions_adddup2(&actions, shm_fd, CHILD_FD);
    int failed = posix_spawn(&helper, helper_path, &actions, &attr, argv, env);
    posix_spawn_file_actions_destroy(&actions);
    posix_spawnattr_destroy(&attr);
    if (failed) {
        plog("display host did not start: %s", strerror(failed));
        helper = 0;
        return 0;
    }
    spawn_time = beat_time = clock_s();
    last_beat = 0;
    plog("display host started (pid %d)", (int)helper);
    return 1;
}

static void kill_helper(void) {
    int status;
    if (helper > 0 && waitpid(helper, &status, WNOHANG) == 0) {
        kill(helper, SIGKILL);
        waitpid(helper, &status, 0);
    }
    helper = 0;
}

static void supervise(double now) {
    int status = 0;
    pid_t r = waitpid(helper, &status, WNOHANG);
    if (r == helper || (r < 0 && errno == ECHILD)) {
        plog("display host ended (status 0x%x)", (unsigned)status);
        helper = 0;
    } else {
        uint32_t beat = atomic_load_explicit(&shared->helper_beat, memory_order_relaxed);
        if (beat != last_beat) {
            last_beat = beat;
            beat_time = now;
        } else if (now - beat_time > 45) {
            plog("display host stopped responding");
            kill_helper();
        }
    }
    if (!helper) {
        if (now - spawn_time > 300) restarts = 0;
        ++restarts;
        next_spawn = now + 2.0 * restarts;
        if (restarts > MAX_RESTARTS) plog("display host failed %d times; the displays stay dark until a reload", restarts);
    }
}

/* ------------------------------------------------------------------ provider API */
static void h_sink(const char *name, const char *payload, void *ref) {
    (void)payload;
    (void)ref;
    if (shared && name) a32xd_push(&shared->to_page, A32XD_R_HEVENT, 0, 0, name, "", "");
}
static void commbus_sink(const char *name, const char *payload, void *ref) {
    (void)ref;
    if (shared && name) a32xd_push(&shared->to_page, A32XD_R_COMMBUS, 0, 0, name, "", payload);
}

static void connect_api(double now) {
    if (api.ready) {
        if (XPLMIsPluginEnabled(systems_id)) return;
        memset(&api, 0, sizeof api);
        plog("A32XSystems is gone; waiting for it");
        return;
    }
    if (now - connect_time < 0.5) return;
    connect_time = now;
    systems_id = XPLMFindPluginBySignature(A32X_SYSTEMS_SIGNATURE);
    if (systems_id == XPLM_NO_PLUGIN_ID || !XPLMIsPluginEnabled(systems_id)) return;
    A32xApi request;
    memset(&request, 0, sizeof request);
    request.version = A32X_API_VERSION;
    XPLMSendMessageToPlugin(systems_id, A32X_MSG_GET_API, &request);
    if (!request.ready || !request.get_var || !request.set_var) return;
    api = request;
    if (api.set_h_event_sink) api.set_h_event_sink(h_sink, NULL);
    if (api.set_commbus_sink) api.set_commbus_sink(commbus_sink, NULL);
    plog("connected to A32XSystems");
}

static void drain_to_sim(void) {
    static char buffer[1 << 18];
    A32xdRecord rec;
    const char *name, *unit, *payload;
    for (int budget = 4096; budget > 0; --budget) {
        if (!a32xd_pop(&shared->to_sim, &rec, buffer, sizeof buffer, &name, &unit, &payload)) break;
        if (rec.type == A32XD_R_SET) {
            if (api.ready) api.set_var(name, unit, rec.v0);
        } else if (rec.type == A32XD_R_KEY) {
            if (api.ready && api.key_event) api.key_event(name, rec.v0, rec.v1);
        } else if (rec.type == A32XD_R_COMMBUS) {
            if (api.ready && api.commbus_call) api.commbus_call(name, payload);
        } else if (rec.type == A32XD_R_LOG && log_lines < LOG_LIMIT) {
            ++log_lines;
            plog("%.900s", payload);
        }
    }
}

static void update_values(void) {
    uint32_t count = atomic_load_explicit(&shared->var_count, memory_order_acquire);
    if (count > A32XD_MAX_VARS) count = A32XD_MAX_VARS;
    for (; keys_parsed < count; ++keys_parsed) {
        char *key = key_copy[keys_parsed];
        memcpy(key, shared->keys[keys_parsed], A32XD_KEY_LEN);
        key[A32XD_KEY_LEN - 1] = 0;
        char *bar = strrchr(key, '|');
        if (bar) *bar = 0;
        key_unit[keys_parsed] = bar ? bar + 1 : "number";
    }
    if (!api.ready) return;
    for (uint32_t i = 0; i < count; ++i) {
        int slot = shared->string_slot[i];
        if (slot >= 0 && slot < A32XD_STR_VARS) {
            char text[256];
            text[0] = 0;
            if (api.get_string) api.get_string(key_copy[i], text, (int)sizeof text);
            text[sizeof text - 1] = 0;
            strlcpy(staged_strings[slot], text, A32XD_STR_LEN);
        } else {
            double v = api.get_var(key_copy[i], key_unit[i]);
            staged_values[i] = isfinite(v) ? v : 0;
        }
    }
    uint32_t seq = atomic_load_explicit(&shared->value_seq, memory_order_relaxed);
    atomic_store_explicit(&shared->value_seq, seq + 1, memory_order_relaxed);
    atomic_thread_fence(memory_order_release);
    memcpy(shared->values, staged_values, count * sizeof(double));
    memcpy(shared->strings, staged_strings, sizeof shared->strings);
    atomic_store_explicit(&shared->value_seq, seq + 2, memory_order_release);
}

/* ------------------------------------------------------------------ brightness */
static double read_var(const char *name, const char *unit) {
    double v = api.get_var(name, unit);
    return isfinite(v) ? v : 0;
}
static float clamp01(double v) { return (float)(v < 0 ? 0 : v > 1 ? 1 : v); }

static float device_brightness(const Device *d) {
    static const struct { const char *device; int pot; } pots[] = {
        {"a32x_pfd_l", 88}, {"a32x_nd_l", 89}, {"a32x_pfd_r", 90}, {"a32x_nd_r", 91},
        {"a32x_ewd", 92},   {"a32x_sd", 93},   {"a32x_fcu", 87},
    };
    const char *id = A32XD_VIEW_DEFS[d->view].device;
    if (!api.ready) return 1;
    for (size_t i = 0; i < sizeof pots / sizeof pots[0]; ++i)
        if (!strcmp(id, pots[i].device)) {
            char name[32];
            snprintf(name, sizeof name, "A:LIGHT POTENTIOMETER:%d", pots[i].pot);
            float v = clamp01(read_var(name, "percent over 100"));
            /* the FCU windows are backlit LCDs: readable in daylight with the knob at zero */
            return pots[i].pot == 87 && v < 0.05f ? 0.05f : v;
        }
    if (!strcmp(id, "a32x_mcdu")) return clamp01(read_var("L:A32NX_MCDU_L_BRIGHTNESS", "number") / 8.0);
    if (!strcmp(id, "a32x_dcdu")) return clamp01(read_var("L:A32NX_PANEL_DCDU_L_BRIGHTNESS", "number"));
    if (!strcmp(id, "a32x_efb")) {
        float v = clamp01(read_var("L:A32NX_EFB_BRIGHTNESS", "number") / 100.0);
        return v < 0.1f ? 0.1f : v;
    }
    return 1;
}

/* ------------------------------------------------------------------ device callbacks */
static void probe_surfaces(void) {
    int names[2] = {0, 0};
    char reason[128];
    XPLMGenerateTextureNumbers(names, 2);
    unsigned gl_names[2] = {(unsigned)names[0], (unsigned)names[1]};
    int ok = xpkit_surface_probe(getenv("A32XDISPLAYS_NO_ZERO_COPY") != NULL, gl_names, reason, sizeof reason);
    glDeleteTextures(2, gl_names);
    surface_state = ok ? 1 : -1;
    plog("display frames: %s (%s)", ok ? "zero copy (IOSurface)" : "texture upload", reason);
    if (shared) publish_surfaces();
}

static void draw_upload(Device *d, uint32_t seq) {
    if (!d->upload_texture) XPLMGenerateTextureNumbers(&d->upload_texture, 1);
    XPLMSetGraphicsState(0, 1, 0, 0, 0, 0, 0);
    XPLMBindTexture2d(d->upload_texture, 0);
    if (!d->upload_ready) {
        glTexImage2D(GL_TEXTURE_2D, 0, GL_RGBA8, d->w, d->h, 0, GL_RGBA, GL_UNSIGNED_BYTE, NULL);
        glTexParameteri(GL_TEXTURE_2D, GL_TEXTURE_MIN_FILTER, GL_LINEAR);
        glTexParameteri(GL_TEXTURE_2D, GL_TEXTURE_MAG_FILTER, GL_LINEAR);
        glTexParameteri(GL_TEXTURE_2D, GL_TEXTURE_WRAP_S, GL_CLAMP_TO_EDGE);
        glTexParameteri(GL_TEXTURE_2D, GL_TEXTURE_WRAP_T, GL_CLAMP_TO_EDGE);
        d->upload_ready = 1;
        d->uploaded_seq = 0;
    }
    if (!(seq & 1) && seq != d->uploaded_seq) {
        GLint unpack = 0;
        glGetIntegerv(GL_PIXEL_UNPACK_BUFFER_BINDING, &unpack);
        glBindBuffer(GL_PIXEL_UNPACK_BUFFER, 0);
        glPushClientAttrib(GL_CLIENT_PIXEL_STORE_BIT);
        glPixelStorei(GL_UNPACK_ALIGNMENT, 4);
        glPixelStorei(GL_UNPACK_ROW_LENGTH, 0);
        glPixelStorei(GL_UNPACK_SKIP_ROWS, 0);
        glPixelStorei(GL_UNPACK_SKIP_PIXELS, 0);
        glTexSubImage2D(GL_TEXTURE_2D, 0, 0, 0, d->w, d->h, GL_RGBA, GL_UNSIGNED_BYTE,
                        (const unsigned char *)shared + pixel_offsets[d->view]);
        glPopClientAttrib();
        glBindBuffer(GL_PIXEL_UNPACK_BUFFER, (GLuint)unpack);
        atomic_thread_fence(memory_order_acquire);
        if (atomic_load_explicit(&shared->frame_seq[d->view], memory_order_relaxed) == seq) d->uploaded_seq = seq;
    }
    glColor4f(1, 1, 1, 1);
    glBegin(GL_QUADS); /* the first row of the frame is the top of the page */
    glTexCoord2f(0, 1); glVertex2f(0, 0);
    glTexCoord2f(1, 1); glVertex2f((float)d->w, 0);
    glTexCoord2f(1, 0); glVertex2f((float)d->w, (float)d->h);
    glTexCoord2f(0, 0); glVertex2f(0, (float)d->h);
    glEnd();
}

static void device_draw(void *ref) {
    Device *d = ref;
    if (!surface_state) probe_surfaces();
    XPLMSetGraphicsState(0, 0, 0, 0, 0, 0, 0);
    glClearColor(0, 0, 0, 1);
    glClear(GL_COLOR_BUFFER_BIT);
    if (!shared) return;
    uint32_t seq = atomic_load_explicit(&shared->frame_seq[d->view], memory_order_acquire);
    uint32_t front = atomic_load_explicit(&shared->surface_front[d->view], memory_order_acquire);
    if (front < A32XD_SURFACES && d->surface[front]) {
        if (!d->texture[front]) {
            XPLMGenerateTextureNumbers(&d->texture[front], 1);
            if (!xpkit_surface_attach((unsigned)d->texture[front], d->surface[front], d->w, d->h)) {
                plog("cannot bind a display surface; using texture upload");
                surface_state = -1;
                publish_surfaces();
                return;
            }
        }
        glActiveTexture(GL_TEXTURE0);
        xpkit_surface_quad((unsigned)d->texture[front], d->w, d->h, 0, 0, (float)d->w, (float)d->h);
    } else if (front == A32XD_SURFACES) {
        draw_upload(d, seq);
    }
}

static float device_brightness_cb(float rheo, float ambient, float volts, void *ref) {
    (void)rheo;
    (void)ambient;
    (void)volts; /* the pages go dark themselves when their bus is off */
    return ((Device *)ref)->brightness;
}

static void push_mouse(const Device *d, int x, int y, const char *what) {
    char view[8];
    if (!shared) return;
    snprintf(view, sizeof view, "%d", d->view);
    a32xd_push(&shared->to_page, A32XD_R_MOUSE, x, d->h - y, view, "", what);
}

static int screen_touch(int x, int y, XPLMMouseStatus status, void *ref) {
    Device *d = ref;
    if (status == xplm_MouseDown && XPLMIsAvionicsPopupVisible(d->av)) XPLMTakeAvionicsKeyboardFocus(d->av);
    push_mouse(d, x, y, status == xplm_MouseDown ? "0" : status == xplm_MouseDrag ? "1" : "2");
    return 1;
}
static int screen_scroll(int x, int y, int wheel, int clicks, void *ref) {
    char what[16];
    if (wheel != 0) return 0;
    snprintf(what, sizeof what, "w%d", clicks);
    push_mouse(ref, x, y, what);
    return 1;
}
static XPLMCursorStatus screen_cursor(int x, int y, void *ref) {
    (void)x;
    (void)y;
    (void)ref;
    return xplm_CursorArrow;
}

/* The MCDU screen has no touch function: a click in its popup takes the keyboard. */
static int mcdu_touch(int x, int y, XPLMMouseStatus status, void *ref) {
    Device *d = ref;
    (void)x;
    (void)y;
    if (!XPLMIsAvionicsPopupVisible(d->av)) return 0;
    if (status == xplm_MouseDown) XPLMTakeAvionicsKeyboardFocus(d->av);
    return 1;
}

static int efb_keyboard(char key, XPLMKeyFlags flags, char virtual_key, void *ref, int losing_focus) {
    Device *d = ref;
    char text[2] = {key, 0}, view[8];
    const char *send = NULL;
    if (losing_focus || !shared) return 0;
    if ((unsigned char)virtual_key == XPLM_VK_ESCAPE) return 0;
    if (!(flags & xplm_DownFlag)) return 1;
    if ((unsigned char)virtual_key == XPLM_VK_BACK) send = "Backspace";
    else if ((unsigned char)virtual_key == XPLM_VK_RETURN || (unsigned char)virtual_key == XPLM_VK_ENTER) send = "Enter";
    else if (key >= 32 && key < 127) send = text;
    if (send) {
        snprintf(view, sizeof view, "%d", d->view);
        a32xd_push(&shared->to_page, A32XD_R_KEYBOARD, 0, 0, view, "", send);
    }
    return 1;
}

/* Typing into the MCDU popup presses the captain's MCDU keys. */
static int mcdu_keyboard(char key, XPLMKeyFlags flags, char virtual_key, void *ref, int losing_focus) {
    char button[12] = "";
    (void)ref;
    if (losing_focus || !shared) return 0;
    if ((unsigned char)virtual_key == XPLM_VK_ESCAPE) return 0;
    if (!(flags & xplm_DownFlag)) return 1;
    if ((unsigned char)virtual_key == XPLM_VK_BACK || (unsigned char)virtual_key == XPLM_VK_DELETE) strlcpy(button, "CLR", sizeof button);
    else if (key >= 'a' && key <= 'z') { button[0] = (char)(key - 'a' + 'A'); button[1] = 0; }
    else if ((key >= 'A' && key <= 'Z') || (key >= '0' && key <= '9')) { button[0] = key; button[1] = 0; }
    else if (key == ' ') strlcpy(button, "SP", sizeof button);
    else if (key == '/') strlcpy(button, "DIV", sizeof button);
    else if (key == '.') strlcpy(button, "DOT", sizeof button);
    else if (key == '-' || key == '+') strlcpy(button, "PLUSMINUS", sizeof button);
    if (button[0] && typed_head - typed_tail < TYPED) strlcpy(typed[typed_head++ % TYPED], button, sizeof typed[0]);
    return 1;
}

/* ------------------------------------------------------------------ popups */
static void toggle_popup(Device *d) {
    if (d->av) XPLMSetAvionicsPopupVisible(d->av, !XPLMIsAvionicsPopupVisible(d->av));
}
static int popup_command_cb(XPLMCommandRef command, XPLMCommandPhase phase, void *ref) {
    (void)command;
    if (phase == xplm_CommandBegin) toggle_popup(ref);
    return 0;
}
static void menu_cb(void *menu_ref, void *item_ref) {
    (void)menu_ref;
    if (item_ref) toggle_popup(item_ref);
    else if (helper) {
        kill_helper();
        restarts = 0;
        next_spawn = clock_s() + 0.5;
        plog("reloading the displays");
    } else {
        restarts = 0;
        next_spawn = 0;
    }
}

static void create_menu(void) {
    static const struct { const char *device, *title; } items[] = {
        {"a32x_efb", "EFB popup"},          {"a32x_mcdu", "MCDU popup (type to use it)"},
        {"a32x_pfd_l", "Captain PFD popup"}, {"a32x_nd_l", "Captain ND popup"},
        {"a32x_ewd", "Upper ECAM popup"},    {"a32x_sd", "Lower ECAM popup"},
    };
    XPLMMenuID plugins = XPLMFindPluginsMenu();
    menu_item = XPLMAppendMenuItem(plugins, "A32X Displays", NULL, 0);
    menu = XPLMCreateMenu("A32X Displays", plugins, menu_item, menu_cb, NULL);
    for (size_t i = 0; i < sizeof items / sizeof items[0]; ++i)
        for (int k = 0; k < device_count; ++k)
            if (!strcmp(A32XD_VIEW_DEFS[devices[k].view].device, items[i].device))
                XPLMAppendMenuItem(menu, items[i].title, &devices[k], 0);
    XPLMAppendMenuItem(menu, "Reload displays", NULL, 0);
}

static void create_devices(void) {
    for (int i = 0; i < device_count; ++i) {
        Device *d = &devices[i];
        const char *id = A32XD_VIEW_DEFS[d->view].device;
        for (int s = 0; s < A32XD_SURFACES; ++s) d->surface[s] = xpkit_surface_create(d->w, d->h);

        XPLMCreateAvionics_t p;
        char name[64], command[80];
        snprintf(name, sizeof name, "A32X %s", id + 5);
        memset(&p, 0, sizeof p);
        p.structSize = (int)sizeof p;
        p.screenWidth = p.bezelWidth = d->w;
        p.screenHeight = p.bezelHeight = d->h;
        p.drawOnDemand = 1;
        p.drawCallback = device_draw;
        p.brightnessCallback = device_brightness_cb;
        p.deviceID = (char *)id;
        p.deviceName = name;
        p.refcon = d;
        if (!strcmp(id, "a32x_efb")) {
            p.screenTouchCallback = screen_touch;
            p.screenScrollCallback = screen_scroll;
            p.screenCursorCallback = screen_cursor;
            p.keyboardCallback = efb_keyboard;
        } else if (!strcmp(id, "a32x_mcdu")) {
            p.screenTouchCallback = mcdu_touch;
            p.keyboardCallback = mcdu_keyboard;
        }
        d->av = XPLMCreateAvionicsEx(&p);
        if (!d->av) plog("cannot create cockpit device %s (is another plugin using the id?)", id);

        snprintf(command, sizeof command, "a32x/displays/popup_%s", id + 5);
        d->popup_command = XPLMCreateCommand(command, name);
        XPLMRegisterCommandHandler(d->popup_command, popup_command_cb, 1, d);
    }
}

/* ------------------------------------------------------------------ flight loop */
static float flight_loop(float since_last, float since_loop, int counter, void *ref) {
    (void)since_last;
    (void)since_loop;
    (void)counter;
    (void)ref;
    double now = clock_s();
    connect_api(now);
    if (!helper) {
        /* wait a while for the provider, so the pages' first writes are not lost */
        if (now >= next_spawn && restarts <= MAX_RESTARTS && (api.ready || now - enable_time > 20)) {
            if (!magvar_done) build_magvar();
            if (!spawn_helper()) {
                ++restarts;
                next_spawn = now + 5;
            }
        }
        return -1;
    }
    supervise(now);
    if (!helper) return -1;
    if (typed_head != typed_tail && now - typed_time >= 0.06) {
        char name[40];
        snprintf(name, sizeof name, "A320_Neo_CDU_1_BTN_%s", typed[typed_tail++ % TYPED]);
        a32xd_push(&shared->to_page, A32XD_R_HEVENT, 0, 0, name, "", "");
        typed_time = now;
    }
    atomic_fetch_add_explicit(&shared->plugin_beat, 1, memory_order_relaxed);
    drain_to_sim();
    if (now - values_time >= 1.0 / 32) {
        values_time = now;
        update_values();
    }
    int slow = now - slow_time >= 0.25;
    if (slow) slow_time = now;
    for (int i = 0; i < device_count; ++i) {
        Device *d = &devices[i];
        if (!d->av) continue;
        if (slow) {
            int shown = XPLMIsAvionicsBound(d->av) || XPLMIsAvionicsPopupVisible(d->av);
            atomic_store_explicit(&shared->hidden[d->view], shown ? 0u : 1u, memory_order_relaxed);
            d->brightness = device_brightness(d);
        }
        uint32_t seq = atomic_load_explicit(&shared->frame_seq[d->view], memory_order_acquire);
        if (!(seq & 1) && seq != d->seen_seq) {
            d->seen_seq = seq;
            XPLMAvionicsNeedsDrawing(d->av);
        }
    }
    return -1;
}

/* ------------------------------------------------------------------ plugin entry points */
PLUGIN_API int XPluginStart(char *name, char *signature, char *description) {
    strcpy(name, "A32X Displays");
    strcpy(signature, A32X_DISPLAYS_SIGNATURE);
    strcpy(description, "FlyByWire A32NX instruments on X-Plane cockpit devices");
    XPLMEnableFeature("XPLM_USE_NATIVE_PATHS", 1);

    char path[1024] = "";
    XPLMGetPluginInfo(XPLMGetMyID(), NULL, path, NULL, NULL);
    for (int up = 0; up < 2; ++up) { /* .../A32XDisplays/mac_x64/A32XDisplays.xpl */
        char *slash = strrchr(path, '/');
        if (slash) *slash = 0;
    }
    strlcpy(plugin_dir, path, sizeof plugin_dir);
    snprintf(html_dir, sizeof html_dir, "%s/html", plugin_dir);
    snprintf(helper_path, sizeof helper_path, "%s/mac_x64/a32x-display-host", plugin_dir);
    snprintf(log_path, sizeof log_path, "%s/display-host.log", plugin_dir);
    XPLMGetSystemPath(xplane_dir);

    char prefs[1024] = "";
    XPLMGetPrefsPath(prefs);
    char *slash = strrchr(prefs, '/');
    if (slash) *slash = 0;
    snprintf(storage_path, sizeof storage_path, "%s/A32XDisplays.json", prefs);
    return 1;
}

PLUGIN_API int XPluginEnable(void) {
    if (!load_devices()) return 0;
    if (!shm_setup()) {
        plog("cannot create shared memory");
        return 0;
    }
    surface_state = 0;
    magvar_done = 0;
    restarts = 0;
    log_lines = 0;
    next_spawn = 0;
    typed_head = typed_tail = 0;
    enable_time = clock_s();
    create_devices();
    shared_reset();
    create_menu();
    XPLMRegisterFlightLoopCallback(flight_loop, -1, NULL);
    plog("%d cockpit devices", device_count);
    return 1;
}

PLUGIN_API void XPluginDisable(void) {
    XPLMUnregisterFlightLoopCallback(flight_loop, NULL);
    if (api.ready && XPLMIsPluginEnabled(systems_id)) {
        if (api.set_h_event_sink) api.set_h_event_sink(NULL, NULL);
        if (api.set_commbus_sink) api.set_commbus_sink(NULL, NULL);
    }
    memset(&api, 0, sizeof api);
    kill_helper();
    if (menu) XPLMDestroyMenu(menu);
    if (menu_item >= 0) XPLMRemoveMenuItem(XPLMFindPluginsMenu(), menu_item);
    menu = NULL;
    menu_item = -1;
    for (int i = 0; i < device_count; ++i) {
        Device *d = &devices[i];
        if (d->popup_command) XPLMUnregisterCommandHandler(d->popup_command, popup_command_cb, 1, d);
        if (d->av) XPLMDestroyAvionics(d->av);
        for (int s = 0; s < A32XD_SURFACES; ++s) {
            if (d->texture[s]) {
                GLuint t = (GLuint)d->texture[s];
                glDeleteTextures(1, &t);
            }
            xpkit_surface_release(d->surface[s]);
        }
        if (d->upload_texture) {
            GLuint t = (GLuint)d->upload_texture;
            glDeleteTextures(1, &t);
        }
        memset(d, 0, sizeof *d);
    }
    device_count = 0;
    if (shared) munmap(shared, shm_size);
    shared = NULL;
    if (shm_fd >= 0) close(shm_fd);
    shm_fd = -1;
}

PLUGIN_API void XPluginStop(void) {}

PLUGIN_API void XPluginReceiveMessage(XPLMPluginID from, int message, void *param) {
    (void)from;
    (void)message;
    (void)param;
}
