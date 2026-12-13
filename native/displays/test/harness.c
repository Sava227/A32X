/* SPDX-License-Identifier: GPL-3.0-or-later
 * Offline harness: links the plugin against a stand-in for X-Plane and for A32XSystems, runs it with
 * the real display host, and writes what each cockpit device would show as a PNG.
 *
 *   harness <plugin-dir> <X-Plane-dir> <out-dir> <vars.tsv> [seconds] [kill-host-at-seconds]
 *
 * vars.tsv: "name<TAB>value" per line, a value starting with " is a string.
 */
#include <CoreGraphics/CoreGraphics.h>
#include <ImageIO/ImageIO.h>
#include <OpenGL/OpenGL.h>
#include <OpenGL/gl.h>
#include <OpenGL/glext.h>
#include <libproc.h>
#include <signal.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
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

int XPluginStart(char *, char *, char *);
int XPluginEnable(void);
void XPluginDisable(void);

static const char *plugin_dir, *xplane_dir, *out_dir;
static double started;

static double now_s(void) {
    struct timespec t;
    clock_gettime(CLOCK_MONOTONIC, &t);
    return (double)t.tv_sec + t.tv_nsec * 1e-9;
}

/* ------------------------------------------------------------------ fake provider */
#define SLOTS 65536
static struct {
    char *name, *text;
    double value;
} table[SLOTS];
static long sets, keys, commbus_calls;
static A32xEventSink h_sink;
static void *h_ref;

static int slot_of(const char *name) {
    unsigned h = 2166136261u;
    for (const char *p = name; *p; ++p) h = (h ^ (unsigned char)*p) * 16777619u;
    for (unsigned i = h % SLOTS;; i = (i + 1) % SLOTS) {
        if (!table[i].name) {
            table[i].name = strdup(name);
            return (int)i;
        }
        if (!strcmp(table[i].name, name)) return (int)i;
    }
}
static double get_var(const char *name, const char *unit) {
    if (!strcmp(name, "E:SIMULATION TIME")) return now_s() - started;
    if (!strcmp(name, "E:ABSOLUTE TIME")) return 63933000000.0 + now_s() - started;
    return table[slot_of(name)].value;
}
static void set_var(const char *name, const char *unit, double value) {
    ++sets;
    table[slot_of(name)].value = value;
}
static int get_string(const char *name, char *out, int cap) {
    const char *t = table[slot_of(name)].text;
    snprintf(out, (size_t)cap, "%s", t ? t : "");
    return (int)strlen(out);
}
static void key_event(const char *name, double v0, double v1) { ++keys; }
static void commbus_call(const char *event, const char *payload) { ++commbus_calls; }
static void set_h(A32xEventSink sink, void *ref) {
    h_sink = sink;
    h_ref = ref;
}
static void set_commbus(A32xEventSink sink, void *ref) {}

static void load_vars(const char *path) {
    FILE *f = fopen(path, "r");
    if (!f) {
        perror(path);
        exit(2);
    }
    char line[512];
    while (fgets(line, sizeof line, f)) {
        line[strcspn(line, "\r\n")] = 0;
        char *tab = strchr(line, '\t');
        if (!tab) continue;
        *tab = 0;
        int i = slot_of(line);
        if (tab[1] == '"') table[i].text = strdup(tab + 2);
        else table[i].value = atof(tab + 1);
    }
    fclose(f);
}

/* ------------------------------------------------------------------ fake simulator */
typedef struct {
    XPLMCreateAvionics_t p;
    char id[64];
    GLuint fbo, color;
    int dirty, draws, popup;
} Fake;
static Fake fakes[32];
static int fake_count;
static XPLMFlightLoop_f loop_cb;

void XPLMDebugString(const char *text) { printf("[%6.2f] %s", started ? now_s() - started : 0, text); }
void XPLMEnableFeature(const char *feature, int enable) {}
XPLMPluginID XPLMGetMyID(void) { return 7; }
void XPLMGetPluginInfo(XPLMPluginID id, char *name, char *path, char *signature, char *description) {
    if (path) sprintf(path, "%s/mac_x64/A32XDisplays.xpl", plugin_dir);
}
XPLMPluginID XPLMFindPluginBySignature(const char *signature) { return 8; }
int XPLMIsPluginEnabled(XPLMPluginID id) { return 1; }
void XPLMSendMessageToPlugin(XPLMPluginID id, int message, void *param) {
    if (message != A32X_MSG_GET_API) return;
    A32xApi *a = param;
    if (a->version != A32X_API_VERSION) return;
    a->get_var = get_var;
    a->set_var = set_var;
    a->get_string = get_string;
    a->key_event = key_event;
    a->commbus_call = commbus_call;
    a->set_h_event_sink = set_h;
    a->set_commbus_sink = set_commbus;
    a->ready = 1;
}
void XPLMGetSystemPath(char *out) { sprintf(out, "%s/", xplane_dir); }
void XPLMGetPrefsPath(char *out) { sprintf(out, "%s/Set X-Plane.prf", out_dir); }
void XPLMRegisterFlightLoopCallback(XPLMFlightLoop_f cb, float interval, void *ref) { loop_cb = cb; }
void XPLMUnregisterFlightLoopCallback(XPLMFlightLoop_f cb, void *ref) { loop_cb = NULL; }
XPLMDataRef XPLMFindDataRef(const char *name) { return strstr(name, "latitude") ? (void *)1 : (void *)2; }
double XPLMGetDatad(XPLMDataRef ref) { return ref == (void *)1 ? 47.46 : 8.55; }
float XPLMGetMagneticVariation(double lat, double lon) { return -3.0f; } /* 3 degrees east, west positive */
float XPLMDegTrueToDegMagnetic(float heading) { return heading - 3.0f < 0 ? heading + 357.0f : heading - 3.0f; }

XPLMAvionicsID XPLMCreateAvionicsEx(XPLMCreateAvionics_t *p) {
    Fake *f = &fakes[fake_count++];
    f->p = *p;
    snprintf(f->id, sizeof f->id, "%s", p->deviceID);
    glGenTextures(1, &f->color);
    glBindTexture(GL_TEXTURE_2D, f->color);
    glTexImage2D(GL_TEXTURE_2D, 0, GL_RGBA8, p->screenWidth, p->screenHeight, 0, GL_RGBA, GL_UNSIGNED_BYTE, NULL);
    glGenFramebuffersEXT(1, &f->fbo);
    glBindFramebufferEXT(GL_FRAMEBUFFER_EXT, f->fbo);
    glFramebufferTexture2DEXT(GL_FRAMEBUFFER_EXT, GL_COLOR_ATTACHMENT0_EXT, GL_TEXTURE_2D, f->color, 0);
    glBindTexture(GL_TEXTURE_2D, 0);
    return f;
}
void XPLMDestroyAvionics(XPLMAvionicsID id) {}
void XPLMAvionicsNeedsDrawing(XPLMAvionicsID id) { ((Fake *)id)->dirty = 1; }
int XPLMIsAvionicsBound(XPLMAvionicsID id) { return 1; }
int XPLMIsAvionicsPopupVisible(XPLMAvionicsID id) { return ((Fake *)id)->popup; }
void XPLMSetAvionicsPopupVisible(XPLMAvionicsID id, int visible) { ((Fake *)id)->popup = visible; }
void XPLMTakeAvionicsKeyboardFocus(XPLMAvionicsID id) {}
void XPLMSetGraphicsState(int fog, int units, int lighting, int alpha_test, int blend, int depth_test, int depth_write) {
    glActiveTexture(GL_TEXTURE0);
    if (units) glEnable(GL_TEXTURE_2D);
    else glDisable(GL_TEXTURE_2D);
    if (blend) glEnable(GL_BLEND);
    else glDisable(GL_BLEND);
}
void XPLMBindTexture2d(int texture, int unit) { glBindTexture(GL_TEXTURE_2D, (GLuint)texture); }
void XPLMGenerateTextureNumbers(int *out, int count) { glGenTextures(count, (GLuint *)out); }
XPLMMenuID XPLMFindPluginsMenu(void) { return (void *)3; }
int XPLMAppendMenuItem(XPLMMenuID menu, const char *name, void *ref, int ignored) { return 0; }
XPLMMenuID XPLMCreateMenu(const char *name, XPLMMenuID parent, int item, XPLMMenuHandler_f cb, void *ref) { return (void *)4; }
void XPLMDestroyMenu(XPLMMenuID menu) {}
void XPLMRemoveMenuItem(XPLMMenuID menu, int index) {}
XPLMCommandRef XPLMCreateCommand(const char *name, const char *description) { return (void *)5; }
void XPLMRegisterCommandHandler(XPLMCommandRef c, XPLMCommandCallback_f cb, int before, void *ref) {}
void XPLMUnregisterCommandHandler(XPLMCommandRef c, XPLMCommandCallback_f cb, int before, void *ref) {}

/* ------------------------------------------------------------------ drawing */
static Fake *device(const char *id) {
    for (int i = 0; i < fake_count; ++i)
        if (!strcmp(fakes[i].id, id)) return &fakes[i];
    return NULL;
}
static void draw(Fake *f) {
    glBindFramebufferEXT(GL_FRAMEBUFFER_EXT, f->fbo);
    glViewport(0, 0, f->p.screenWidth, f->p.screenHeight);
    glMatrixMode(GL_PROJECTION);
    glLoadIdentity();
    glOrtho(0, f->p.screenWidth, 0, f->p.screenHeight, -1, 1);
    glMatrixMode(GL_MODELVIEW);
    glLoadIdentity();
    f->p.drawCallback(f->p.refcon);
    ++f->draws;
    f->dirty = 0;
}
static void write_png(Fake *f) {
    int w = f->p.screenWidth, h = f->p.screenHeight;
    unsigned char *gl = malloc((size_t)w * h * 4), *top = malloc((size_t)w * h * 4);
    glBindFramebufferEXT(GL_FRAMEBUFFER_EXT, f->fbo);
    glPixelStorei(GL_PACK_ALIGNMENT, 1);
    glReadPixels(0, 0, w, h, GL_RGBA, GL_UNSIGNED_BYTE, gl);
    long lit = 0;
    for (int y = 0; y < h; ++y) memcpy(top + (size_t)y * w * 4, gl + (size_t)(h - 1 - y) * w * 4, (size_t)w * 4);
    for (long i = 0; i < (long)w * h; ++i) {
        if (top[i * 4] > 40 || top[i * 4 + 1] > 40 || top[i * 4 + 2] > 40) ++lit;
        top[i * 4 + 3] = 255;
    }
    CGColorSpaceRef space = CGColorSpaceCreateWithName(kCGColorSpaceSRGB);
    CGContextRef ctx = CGBitmapContextCreate(top, w, h, 8, (size_t)w * 4, space, kCGImageAlphaPremultipliedLast);
    CGImageRef image = CGBitmapContextCreateImage(ctx);
    char path[1200];
    snprintf(path, sizeof path, "%s/%s.png", out_dir, f->id + 5);
    CFURLRef url = CFURLCreateFromFileSystemRepresentation(NULL, (const UInt8 *)path, (CFIndex)strlen(path), 0);
    CGImageDestinationRef dest = CGImageDestinationCreateWithURL(url, CFSTR("public.png"), 1, NULL);
    CGImageDestinationAddImage(dest, image, NULL);
    CGImageDestinationFinalize(dest);
    printf("device %-12s draws=%-5d lit=%5.1f%% brightness=%.2f\n", f->id, f->draws, 100.0 * lit / ((double)w * h),
           f->p.brightnessCallback(1, 1, -1, f->p.refcon));
    CFRelease(dest);
    CFRelease(url);
    CGImageRelease(image);
    CGContextRelease(ctx);
    CGColorSpaceRelease(space);
    free(gl);
    free(top);
}

static void kill_host(void) {
    pid_t children[16];
    int n = proc_listchildpids(getpid(), children, sizeof children); /* only our own child */
    for (int i = 0; i < n && i < 16; ++i)
        if (children[i] > 0) {
            printf("harness: killing the display host %d\n", children[i]);
            kill(children[i], SIGKILL);
        }
}

int main(int argc, char **argv) {
    if (argc < 5) {
        fprintf(stderr, "usage: harness plugin-dir xplane-dir out-dir vars.tsv [seconds] [kill-at]\n");
        return 2;
    }
    setvbuf(stdout, NULL, _IOLBF, 0);
    plugin_dir = argv[1];
    xplane_dir = argv[2];
    out_dir = argv[3];
    load_vars(argv[4]);
    double seconds = argc > 5 ? atof(argv[5]) : 15, kill_at = argc > 6 ? atof(argv[6]) : 0;

    CGLPixelFormatAttribute attributes[] = {kCGLPFAColorSize, 24, kCGLPFAAccelerated, 0};
    CGLPixelFormatObj format;
    GLint count;
    CGLContextObj context;
    if (CGLChoosePixelFormat(attributes, &format, &count) || !format || CGLCreateContext(format, NULL, &context)) return 3;
    CGLSetCurrentContext(context);

    char name[256], signature[256], description[256];
    started = now_s();
    if (!XPluginStart(name, signature, description) || !XPluginEnable()) return 4;

    int step = 0, counter = 0;
    while (now_s() - started < seconds) {
        double t = now_s() - started;
        loop_cb(0.016f, 0.016f, ++counter, NULL);
        for (int i = 0; i < fake_count; ++i)
            if (fakes[i].dirty) draw(&fakes[i]);
        glFlush();
        Fake *efb = device("a32x_efb"), *mcdu = device("a32x_mcdu");
        if (step == 0 && t > 5 && efb) { /* switch the flyPad on by touching it */
            efb->p.screenTouchCallback(efb->p.screenWidth / 2, efb->p.screenHeight / 2, xplm_MouseDown, efb->p.refcon);
            efb->p.screenTouchCallback(efb->p.screenWidth / 2, efb->p.screenHeight / 2, xplm_MouseUp, efb->p.refcon);
            ++step;
        } else if (step == 1 && t > 6 && h_sink) { /* a cockpit key through the provider's H events */
            h_sink("A320_Neo_CDU_1_BTN_INIT", "", h_ref);
            ++step;
        } else if (step == 2 && t > 7 && mcdu) { /* typing into the MCDU popup */
            mcdu->popup = 1;
            for (const char *k = "LSZH/EGLL"; *k; ++k)
                mcdu->p.keyboardCallback(*k, xplm_DownFlag, 0, mcdu->p.refcon, 0);
            ++step;
        } else if (step == 3 && t > 8.5 && h_sink) {
            h_sink("A320_Neo_CDU_1_BTN_R1", "", h_ref);
            ++step;
        }
        if (kill_at && t > kill_at) {
            kill_host();
            kill_at = 0;
        }
        usleep(16000);
    }
    for (int i = 0; i < fake_count; ++i) write_png(&fakes[i]);
    printf("provider: %ld sets, %ld key events, %ld comm bus calls\n", sets, keys, commbus_calls);
    XPluginDisable();
    return 0;
}
