/* SPDX-License-Identifier: GPL-3.0-or-later
 * a32x-display-host: runs FlyByWire's compiled A32NX instruments in off-screen WKWebViews, outside
 * X-Plane, and publishes their frames. The capture and page-activity code follows the A380X xp-kit host.
 *
 *   a32x-display-host fd:N html-dir X-Plane-dir storage.json        (started by A32XDisplays.xpl)
 *   a32x-display-host --test html-dir out-dir [--vars f] [--events f] [--seconds n] [--only a,b]
 *                     [--xplane dir] [--js dir] [--storage f]       (renders PNGs without the simulator)
 */
#import <Cocoa/Cocoa.h>
#import <WebKit/WebKit.h>
#import <Accelerate/Accelerate.h>
#import <IOSurface/IOSurface.h>
#import <objc/message.h>
#include <sys/mman.h>
#include <sys/stat.h>
#include <fcntl.h>
#include <math.h>
#include <time.h>
#include <unistd.h>
#include "shared.h"

static A32xdShared *shared; /* NULL in test mode */
static NSString *htmlRoot, *jsRoot, *xplaneRoot, *storagePath, *outRoot;
static NSMutableDictionary<NSString *, NSString *> *storage;
static BOOL storageDirty;
static NSMutableDictionary<NSString *, NSNumber *> *keyIds;
static NSMutableArray<NSString *> *keyNames;
static double values[A32XD_MAX_VARS];
static NSMutableArray<NSString *> *strings; /* per gid, "" unless a string var */
static NSDictionary *testVars;
static NSMutableDictionary *testWrites;
static id activity;
static NSMutableArray *views;

static double now_s(void) {
    struct timespec t;
    clock_gettime(CLOCK_MONOTONIC, &t);
    return (double)t.tv_sec + t.tv_nsec * 1e-9;
}
static void host_log(NSString *text) {
    fprintf(stderr, "a32x-display-host: %s\n", text.UTF8String ?: "?");
    if (shared) a32xd_push(&shared->to_sim, A32XD_R_LOG, 0, 0, "", "", text.UTF8String);
}
static NSString *json_string(id object) {
    NSData *d = [NSJSONSerialization dataWithJSONObject:@[ object ?: [NSNull null] ] options:0 error:nil];
    if (!d) return @"null";
    NSString *s = [[NSString alloc] initWithData:d encoding:NSUTF8StringEncoding];
    return [s substringWithRange:NSMakeRange(1, s.length - 2)];
}

/* ------------------------------------------------------------------ WebKit activity (A380X issue #21) */
static void set_webkit_bool(id object, NSString *name, BOOL value) {
    SEL setter = NSSelectorFromString(name);
    if ([object respondsToSelector:setter]) ((void (*)(id, SEL, BOOL))objc_msgSend)(object, setter, value);
}
static void keep_pages_active(WKWebViewConfiguration *configuration) {
    WKPreferences *preferences = configuration.preferences;
    set_webkit_bool(preferences, @"_setHiddenPageDOMTimerThrottlingEnabled:", NO);
    set_webkit_bool(preferences, @"_setHiddenPageDOMTimerThrottlingAutoIncreases:", NO);
    set_webkit_bool(preferences, @"_setPageVisibilityBasedProcessSuppressionEnabled:", NO);
    if (@available(macOS 14.0, *)) preferences.inactiveSchedulingPolicy = WKInactiveSchedulingPolicyNone;
}

/* ------------------------------------------------------------------ frame copy */
static BOOL copy_exact(CGImageRef cg, unsigned char *dst, size_t dst_row, int width, int height, BOOL bgra) {
    if (!cg || CGImageGetWidth(cg) != (size_t)width || CGImageGetHeight(cg) != (size_t)height ||
        CGImageGetBitsPerPixel(cg) != 32 || CGImageGetBitsPerComponent(cg) != 8) return NO;
    CGImageAlphaInfo alpha = CGImageGetAlphaInfo(cg);
    uint32_t order = CGImageGetBitmapInfo(cg) & kCGBitmapByteOrderMask;
    BOOL source_bgra;
    if (order == kCGBitmapByteOrder32Little && (alpha == kCGImageAlphaPremultipliedFirst ||
        alpha == kCGImageAlphaNoneSkipFirst || alpha == kCGImageAlphaFirst)) source_bgra = YES;
    else if ((order == kCGBitmapByteOrder32Big || order == kCGBitmapByteOrderDefault) &&
             (alpha == kCGImageAlphaPremultipliedLast || alpha == kCGImageAlphaNoneSkipLast ||
              alpha == kCGImageAlphaLast)) source_bgra = NO;
    else return NO;
    CFDataRef data = CGDataProviderCopyData(CGImageGetDataProvider(cg));
    if (!data) return NO;
    size_t source_row = CGImageGetBytesPerRow(cg);
    BOOL ok = (size_t)CFDataGetLength(data) >= source_row * (size_t)height;
    if (ok && source_bgra == bgra) {
        const unsigned char *from = CFDataGetBytePtr(data);
        for (int y = 0; y < height; ++y) memcpy(dst + (size_t)y * dst_row, from + (size_t)y * source_row, (size_t)width * 4);
    } else if (ok) {
        static const uint8_t swap[4] = {2, 1, 0, 3};
        vImage_Buffer source = {(void *)CFDataGetBytePtr(data), (vImagePixelCount)height, (vImagePixelCount)width, source_row};
        vImage_Buffer target = {dst, (vImagePixelCount)height, (vImagePixelCount)width, dst_row};
        ok = vImagePermuteChannels_ARGB8888(&source, &target, swap, kvImageNoFlags) == kvImageNoError;
    }
    CFRelease(data);
    return ok;
}
static void draw_into(CGImageRef cg, unsigned char *dst, size_t row, int width, int height, uint32_t info) {
    CGColorSpaceRef color = CGColorSpaceCreateWithName(kCGColorSpaceSRGB);
    CGContextRef context = CGBitmapContextCreate(dst, width, height, 8, row, color, info);
    CGColorSpaceRelease(color);
    if (!context) return;
    CGContextSetBlendMode(context, kCGBlendModeCopy);
    CGContextSetInterpolationQuality(context, kCGInterpolationHigh);
    CGContextDrawImage(context, CGRectMake(0, 0, width, height), cg);
    CGContextRelease(context);
}
#pragma clang diagnostic push
#pragma clang diagnostic ignored "-Wdeprecated-declarations"
static IOSurfaceRef lookup_surface(uint32_t identifier) { return identifier ? IOSurfaceLookup(identifier) : NULL; }
#pragma clang diagnostic pop

/* ------------------------------------------------------------------ files behind a32x:// and coui:// */
@interface A32xFiles : NSObject <WKURLSchemeHandler>
@end
@implementation A32xFiles
- (void)webView:(WKWebView *)webView startURLSchemeTask:(id<WKURLSchemeTask>)task {
    (void)webView;
    NSURL *url = task.request.URL;
    NSString *path = url.path ?: @"/";
    NSString *file = [path hasPrefix:@"/a32x/"]
        ? [jsRoot stringByAppendingPathComponent:[path substringFromIndex:6]]
        : [htmlRoot stringByAppendingPathComponent:path];
    NSData *data = [path containsString:@".."] ? nil : [NSData dataWithContentsOfFile:file];
    if (!data && getenv("A32X_DISPLAY_DEBUG")) host_log([@"404 " stringByAppendingString:path]);
    static NSDictionary *types;
    if (!types) types = @{ @"html" : @"text/html", @"js" : @"text/javascript", @"css" : @"text/css", @"json" : @"application/json",
                           @"json5" : @"text/plain", @"xml" : @"text/xml", @"svg" : @"image/svg+xml", @"png" : @"image/png",
                           @"jpg" : @"image/jpeg", @"jpeg" : @"image/jpeg", @"webp" : @"image/webp", @"gif" : @"image/gif",
                           @"ttf" : @"font/ttf", @"otf" : @"font/otf", @"woff" : @"font/woff", @"woff2" : @"font/woff2" };
    NSString *type = types[path.pathExtension.lowercaseString] ?: @"application/octet-stream";
    if ([type hasPrefix:@"text/"] || [type isEqual:@"application/json"]) type = [type stringByAppendingString:@"; charset=utf-8"];
    NSHTTPURLResponse *response = [[NSHTTPURLResponse alloc]
        initWithURL:url statusCode:data ? 200 : 404 HTTPVersion:@"HTTP/1.1"
       headerFields:@{ @"Content-Type" : type, @"Access-Control-Allow-Origin" : @"*",
                       @"Content-Length" : [NSString stringWithFormat:@"%lu", (unsigned long)data.length] }];
    [task didReceiveResponse:response];
    [task didReceiveData:data ?: [NSData data]];
    [task didFinish];
}
- (void)webView:(WKWebView *)webView stopURLSchemeTask:(id<WKURLSchemeTask>)task { (void)webView; (void)task; }
@end

/* ------------------------------------------------------------------ navigation data worker */
@class A32xView;
@interface A32xNav : NSObject
- (void)request:(NSDictionary *)message view:(NSInteger)view;
@end

/* AIRAC validity of X-Plane's navigation data in MSFS's "NOV26DEC23/26" form, and the magnetic grid. */
static NSString *boot_config(void) {
    NSMutableString *config = [NSMutableString stringWithString:@"{"];
    for (NSString *folder in @[ @"Custom Data", @"Resources/default data" ]) {
        NSString *path = [[xplaneRoot stringByAppendingPathComponent:folder] stringByAppendingPathComponent:@"cycle_info.txt"];
        NSString *text = xplaneRoot ? [NSString stringWithContentsOfFile:path encoding:NSUTF8StringEncoding error:nil] : nil;
        if (!text) continue;
        NSRegularExpression *re = [NSRegularExpression
            regularExpressionWithPattern:@"(\\d\\d)/([A-Z]{3})/\\d{4}\\s*-\\s*(\\d\\d)/([A-Z]{3})/\\d\\d(\\d\\d)" options:0 error:nil];
        NSTextCheckingResult *m = [re firstMatchInString:text options:0 range:NSMakeRange(0, text.length)];
        if (!m) continue;
        [config appendFormat:@"navRange:\"%@%@%@%@/%@\",", [text substringWithRange:[m rangeAtIndex:2]],
                             [text substringWithRange:[m rangeAtIndex:1]], [text substringWithRange:[m rangeAtIndex:4]],
                             [text substringWithRange:[m rangeAtIndex:3]], [text substringWithRange:[m rangeAtIndex:5]]];
        break;
    }
    if (shared && atomic_load_explicit(&shared->magvar_ready, memory_order_acquire)) {
        [config appendString:@"magvar:["];
        for (int i = 0; i < 37 * 72; ++i) [config appendFormat:@"%s%.2f", i ? "," : "", shared->magvar[i]];
        [config appendString:@"],"];
    }
    [config appendString:@"}"];
    return config;
}

/* ------------------------------------------------------------------ one instrument */
@interface A32xView : NSObject <WKScriptMessageHandler, WKNavigationDelegate>
@property(nonatomic) NSInteger index;
@property(nonatomic) NSString *name;
@property(nonatomic) WKWebView *view;
@property(nonatomic) NSWindow *window;
@property(nonatomic) BOOL loaded, busy, captures, exactScale;
@property(nonatomic) int width, height;
@property(nonatomic) double zoom, lastTick, lastCapture, busySince;
@property(nonatomic) NSTimer *timer;
@property(nonatomic) uint64_t lastHash;
@property(nonatomic) id lastImage;
@property(nonatomic) NSInteger ticks, frames;
@property(nonatomic) uint32_t surfaceMode;
- (void)eval:(NSString *)script;
- (void)addScripts;
- (void)load;
@end

static A32xNav *nav;
static void send_to_views(NSString *script, A32xView *except) {
    for (A32xView *v in views) if (v != except && v.loaded) [v eval:script];
}

static int key_id(NSString *key) {
    NSNumber *n = keyIds[key];
    if (n) return n.intValue;
    if (keyNames.count >= A32XD_MAX_VARS || strlen(key.UTF8String) >= A32XD_KEY_LEN) {
        host_log([@"variable table full or key too long: " stringByAppendingString:key]);
        return -1;
    }
    int gid = (int)keyNames.count;
    keyIds[key] = @(gid);
    [keyNames addObject:key];
    [strings addObject:@""];
    NSRange bar = [key rangeOfString:@"|" options:NSBackwardsSearch];
    NSString *name = [key substringToIndex:bar.location];
    BOOL isString = [[key substringFromIndex:bar.location + 1] isEqual:@"string"];
    if (shared) {
        static int stringCount;
        strlcpy(shared->keys[gid], key.UTF8String, A32XD_KEY_LEN);
        shared->string_slot[gid] = isString && stringCount < A32XD_STR_VARS ? (int16_t)stringCount++ : -1;
        atomic_store_explicit(&shared->var_count, (uint32_t)gid + 1, memory_order_release);
    } else {
        id v = testVars[key] ?: testWrites[name] ?: testVars[name];
        if (isString) strings[gid] = [v isKindOfClass:[NSString class]] ? v : (v ? [v description] : @"");
        else values[gid] = [v respondsToSelector:@selector(doubleValue)] ? [v doubleValue] : 0;
    }
    return gid;
}
static void refresh_values(void) {
    static uint32_t seen = 1;
    if (!shared) { /* test mode: the clocks run */
        static double start;
        if (!start) start = now_s();
        double t = now_s() - start;
        for (NSUInteger i = 0; i < keyNames.count; ++i) {
            if ([keyNames[i] hasPrefix:@"E:SIMULATION TIME|"]) values[i] = t;
            else if ([keyNames[i] hasPrefix:@"E:ABSOLUTE TIME|"]) values[i] = 63933000000.0 + t;
        }
        return;
    }
    for (int attempt = 0; attempt < 4; ++attempt) {
        uint32_t seq = atomic_load_explicit(&shared->value_seq, memory_order_acquire);
        if (seq == seen || (seq & 1)) return;
        NSUInteger count = keyNames.count;
        memcpy(values, shared->values, count * sizeof(double));
        for (NSUInteger i = 0; i < count; ++i) {
            int slot = shared->string_slot[i];
            if (slot < 0) continue;
            char text[A32XD_STR_LEN];
            memcpy(text, shared->strings[slot], sizeof text);
            text[sizeof text - 1] = 0;
            strings[i] = [NSString stringWithUTF8String:text] ?: @"";
        }
        atomic_thread_fence(memory_order_acquire);
        if (atomic_load_explicit(&shared->value_seq, memory_order_acquire) == seq) {
            seen = seq;
            return;
        }
    }
}
static void test_write(NSString *name, double value) {
    testWrites[name] = @(value);
    NSString *prefix = [name stringByAppendingString:@"|"];
    for (NSUInteger i = 0; i < keyNames.count; ++i)
        if ([keyNames[i] hasPrefix:prefix]) values[i] = value;
}

@implementation A32xView {
    int32_t _gids[A32XD_MAX_VARS];
    double _sent[A32XD_MAX_VARS];
    NSMutableDictionary<NSNumber *, NSString *> *_sentStrings;
    int _count;
    IOSurfaceRef _surface[A32XD_SURFACES];
    uint32_t _surfaceId[A32XD_SURFACES];
}
- (void)dealloc {
    for (int i = 0; i < A32XD_SURFACES; ++i) if (_surface[i]) CFRelease(_surface[i]);
}
- (void)eval:(NSString *)script {
    [self.view evaluateJavaScript:script completionHandler:^(id r, NSError *e) {
        (void)r;
        if (e) host_log([NSString stringWithFormat:@"[%@] %@", self.name, e.userInfo[@"WKJavaScriptExceptionMessage"] ?: e.localizedDescription]);
    }];
}
- (void)addScripts {
    WKUserContentController *controller = self.view.configuration.userContentController;
    [controller removeAllUserScripts];
    NSString *boot = [NSString stringWithFormat:@"window.__a32xBoot={storage:%@,config:%@};", json_string(storage), boot_config()];
    [controller addUserScript:[[WKUserScript alloc] initWithSource:boot injectionTime:WKUserScriptInjectionTimeAtDocumentStart
                                                  forMainFrameOnly:YES]];
}
- (void)load {
    const A32xdViewDef *def = &A32XD_VIEW_DEFS[self.index];
    self.loaded = NO;
    self.busy = NO;
    _count = 0;
    _sentStrings = [NSMutableDictionary new];
    [self addScripts];
    NSString *url = [NSString stringWithFormat:@"a32x://sim/a32x/host.html?page=A32NX%@&index=%d",
                                               [[NSString stringWithUTF8String:def->page] substringFromIndex:5], def->index];
    [self.view loadRequest:[NSURLRequest requestWithURL:[NSURL URLWithString:url]]];
}
- (void)userContentController:(WKUserContentController *)controller didReceiveScriptMessage:(WKScriptMessage *)message {
    (void)controller;
    NSDictionary *m = message.body;
    if (![m isKindOfClass:[NSDictionary class]]) return;
    NSString *t = m[@"t"];
    if ([t isEqual:@"reg"]) {
        NSMutableString *map = [NSMutableString stringWithString:@"window.__a32x.map(["];
        BOOL any = NO;
        for (NSString *key in m[@"keys"]) {
            if (![key isKindOfClass:[NSString class]] || [key rangeOfString:@"|"].location == NSNotFound) continue;
            int gid = key_id(key);
            if (gid < 0 || _count >= A32XD_MAX_VARS) continue;
            _gids[_count] = gid;
            _sent[_count] = 0;
            ++_count;
            [map appendFormat:@"%@%@,%d", any ? @"," : @"", json_string(key), gid];
            any = YES;
        }
        [map appendString:@"])"];
        if (any) [self eval:map];
    } else if ([t isEqual:@"set"]) {
        NSString *name = [m[@"name"] description], *unit = [m[@"unit"] description];
        double value = [m[@"value"] doubleValue];
        if (shared) a32xd_push(&shared->to_sim, A32XD_R_SET, value, 0, name.UTF8String, unit.UTF8String, "");
        else test_write(name, value);
    } else if ([t isEqual:@"key"]) {
        if (shared) a32xd_push(&shared->to_sim, A32XD_R_KEY, [m[@"v0"] doubleValue], [m[@"v1"] doubleValue], [m[@"name"] description].UTF8String, "", "");
        else if (getenv("A32X_DISPLAY_DEBUG")) host_log([NSString stringWithFormat:@"[%@] key %@ %@", self.name, m[@"name"], m[@"v0"]]);
    } else if ([t isEqual:@"commbus"]) {
        if (shared) a32xd_push(&shared->to_sim, A32XD_R_COMMBUS, 0, 0, [m[@"name"] description].UTF8String, "", [m[@"payload"] description].UTF8String);
    } else if ([t isEqual:@"bus"]) {
        NSData *d = [NSJSONSerialization isValidJSONObject:m[@"m"]] ? [NSJSONSerialization dataWithJSONObject:m[@"m"] options:0 error:nil] : nil;
        if (d) send_to_views([NSString stringWithFormat:@"window.__a32x.bus(%@)", [[NSString alloc] initWithData:d encoding:NSUTF8StringEncoding]], nil);
    } else if ([t isEqual:@"store"]) {
        NSString *key = [m[@"key"] description];
        id value = m[@"value"];
        if ([value isKindOfClass:[NSString class]]) storage[key] = value;
        else [storage removeObjectForKey:key];
        storageDirty = YES;
        send_to_views([NSString stringWithFormat:@"window.__a32x.stored(%@,%@)", json_string(key), json_string(value)], self);
    } else if ([t isEqual:@"log"]) {
        host_log([NSString stringWithFormat:@"[%@] %@", self.name, m[@"text"]]);
    } else if ([t isEqual:@"boot"]) {
        [self eval:@"window.__a32x.go()"];
    } else if ([t isEqual:@"loaded"]) {
        self.loaded = YES;
        if (shared) atomic_store_explicit(&shared->ready[self.index], 1, memory_order_release);
    } else if ([t isEqual:@"nav"]) {
        [nav request:m view:self.index];
    }
}
- (void)webViewWebContentProcessDidTerminate:(WKWebView *)webView {
    (void)webView;
    host_log([NSString stringWithFormat:@"[%@] WebKit content process terminated; reloading", self.name]);
    if (shared) atomic_store_explicit(&shared->ready[self.index], 0, memory_order_release);
    [self load];
}
- (BOOL)surfacesReady {
    for (int i = 0; i < A32XD_SURFACES; ++i) {
        uint32_t identifier = atomic_load_explicit(&shared->surface_id[self.index][i], memory_order_acquire);
        if (identifier != _surfaceId[i] || (identifier && !_surface[i])) {
            if (_surface[i]) CFRelease(_surface[i]);
            _surface[i] = lookup_surface(identifier);
            _surfaceId[i] = identifier;
        }
        IOSurfaceRef s = _surface[i];
        if (!s || IOSurfaceGetWidth(s) != (size_t)self.width || IOSurfaceGetHeight(s) != (size_t)self.height ||
            IOSurfaceGetBytesPerElement(s) != 4) return NO;
    }
    return YES;
}
- (void)publish:(CGImageRef)cg {
    NSInteger v = self.index;
    int width = self.width, height = self.height;
    BOOL surface = atomic_load_explicit(&shared->surface_mode[v], memory_order_acquire) == 1 && [self surfacesReady];
    uint32_t sequence = atomic_load_explicit(&shared->frame_seq[v], memory_order_relaxed);
    if (sequence & 1) ++sequence;
    if (surface) {
        uint32_t front = atomic_load_explicit(&shared->surface_front[v], memory_order_acquire);
        uint32_t back = front < A32XD_SURFACES ? (front + 1) % A32XD_SURFACES : 0;
        IOSurfaceRef s = _surface[back];
        uint32_t seed = 0;
        if (IOSurfaceLock(s, 0, &seed) != kIOReturnSuccess) return;
        unsigned char *base = IOSurfaceGetBaseAddress(s);
        size_t row = IOSurfaceGetBytesPerRow(s);
        if (!copy_exact(cg, base, row, width, height, YES))
            draw_into(cg, base, row, width, height, kCGImageAlphaPremultipliedFirst | kCGBitmapByteOrder32Little);
        IOSurfaceUnlock(s, 0, &seed);
        atomic_store_explicit(&shared->frame_seq[v], sequence + 1, memory_order_release);
        atomic_store_explicit(&shared->surface_front[v], back, memory_order_release);
    } else {
        unsigned char *pixels = (unsigned char *)shared + shared->pixel_offset[v];
        atomic_store_explicit(&shared->frame_seq[v], sequence + 1, memory_order_release);
        if (!copy_exact(cg, pixels, (size_t)width * 4, width, height, NO))
            draw_into(cg, pixels, (size_t)width * 4, width, height, kCGImageAlphaPremultipliedLast | kCGBitmapByteOrder32Big);
        atomic_store_explicit(&shared->surface_front[v], A32XD_SURFACES, memory_order_release);
    }
    atomic_store_explicit(&shared->frame_seq[v], sequence + 2, memory_order_release);
}
- (void)capture {
    WKSnapshotConfiguration *config = [WKSnapshotConfiguration new];
    config.rect = CGRectMake(0, 0, self.width, self.height);
    config.snapshotWidth = @(self.exactScale ? self.width : self.width / MAX(1.0, self.window.backingScaleFactor));
    config.afterScreenUpdates = YES;
    [self.view takeSnapshotWithConfiguration:config completionHandler:^(NSImage *image, NSError *error) {
        CGImageRef cg = [image CGImageForProposedRect:NULL context:nil hints:nil];
        if (error || !cg) host_log([NSString stringWithFormat:@"[%@] snapshot failed: %@", self.name, error.localizedDescription]);
        else {
            ++self.frames;
            self.lastImage = (__bridge id)cg;
            if (shared) [self publish:cg];
        }
        self.busy = NO;
    }];
}
- (void)tick {
    if (!self.loaded) return;
    double now = now_s();
    if (self.busy) {
        if (now - self.busySince < 3) return;
        self.busy = NO; /* a lost completion must not freeze the display */
    }
    if (shared) {
        static uint32_t beat;
        static double beatTime;
        uint32_t b = atomic_load_explicit(&shared->plugin_beat, memory_order_relaxed);
        if (b != beat) { beat = b; beatTime = now; }
        else if (now - beatTime > 1.0 && now - self.lastTick < 0.5) return; /* simulator paused or loading */
    }
    self.lastTick = now;
    refresh_values();
    NSMutableString *script = [NSMutableString stringWithString:@"window.__a32x.tick(["];
    BOOL any = NO;
    for (int i = 0; i < _count; ++i) {
        int gid = _gids[i];
        if ([keyNames[gid] hasSuffix:@"|string"]) {
            NSString *text = strings[gid], *old = _sentStrings[@(gid)] ?: @"";
            if ([text isEqual:old]) continue;
            _sentStrings[@(gid)] = text;
            [script appendFormat:@"%@%d,%@", any ? @"," : @"", gid, json_string(text)];
        } else {
            double v = values[gid];
            if (!isfinite(v)) v = 0;
            if (v == _sent[i]) continue;
            _sent[i] = v;
            [script appendFormat:@"%@%d,%.17g", any ? @"," : @"", gid, v];
        }
        any = YES;
    }
    [script appendString:@"])"];
    self.busy = YES;
    self.busySince = now;
    ++self.ticks;
    [self.view evaluateJavaScript:script completionHandler:^(id result, NSError *error) {
        (void)result;
        if (error) host_log([NSString stringWithFormat:@"[%@] tick: %@", self.name, error.userInfo[@"WKJavaScriptExceptionMessage"] ?: error.localizedDescription]);
        BOOL hidden = shared && atomic_load_explicit(&shared->hidden[self.index], memory_order_relaxed) &&
                      atomic_load_explicit(&shared->frame_seq[self.index], memory_order_relaxed);
        if (!self.captures || hidden) self.busy = NO;
        else [self capture];
    }];
}
@end

@implementation A32xNav {
    NSTask *_task;
    NSFileHandle *_input;
    NSMutableData *_buffer;
    BOOL _failed;
}
- (BOOL)start {
    if (_task.running) return YES;
    if (_failed || !xplaneRoot) return NO;
    NSTask *task = [NSTask new];
    task.executableURL = [NSURL fileURLWithPath:@"/usr/bin/python3"];
    task.arguments = @[ @"-I", [jsRoot stringByAppendingPathComponent:@"navdata.py"], xplaneRoot ];
    NSPipe *in = [NSPipe pipe], *out = [NSPipe pipe];
    task.standardInput = in;
    task.standardOutput = out;
    NSError *error = nil;
    if (![task launchAndReturnError:&error]) {
        _failed = YES;
        host_log([@"navigation data worker did not start: " stringByAppendingString:error.localizedDescription]);
        return NO;
    }
    _task = task;
    _input = in.fileHandleForWriting;
    _buffer = [NSMutableData new];
    __weak A32xNav *weak = self;
    out.fileHandleForReading.readabilityHandler = ^(NSFileHandle *h) {
        NSData *data = h.availableData;
        if (!data.length) { h.readabilityHandler = nil; return; }
        dispatch_async(dispatch_get_main_queue(), ^{ [weak consume:data]; });
    };
    return YES;
}
- (void)consume:(NSData *)data {
    [_buffer appendData:data];
    for (;;) {
        const char *bytes = _buffer.bytes;
        const char *end = memchr(bytes, '\n', _buffer.length);
        if (!end) return;
        NSData *line = [_buffer subdataWithRange:NSMakeRange(0, end - bytes)];
        [_buffer replaceBytesInRange:NSMakeRange(0, end - bytes + 1) withBytes:NULL length:0];
        NSString *text = [[NSString alloc] initWithData:line encoding:NSUTF8StringEncoding];
        NSRange a = [text rangeOfString:@" "];
        if (a.location == NSNotFound) continue;
        NSRange rest = NSMakeRange(a.location + 1, text.length - a.location - 1);
        NSRange b = [text rangeOfString:@" " options:0 range:rest];
        if (b.location == NSNotFound) continue;
        NSInteger view = [text substringToIndex:a.location].integerValue;
        NSInteger ident = [text substringWithRange:NSMakeRange(rest.location, b.location - rest.location)].integerValue;
        NSString *result = [text substringFromIndex:b.location + 1];
        for (A32xView *v in views)
            if (v.index == view) [v eval:[NSString stringWithFormat:@"window.__a32x.navResult(%ld,%@)", (long)ident, result]];
    }
}
- (void)request:(NSDictionary *)message view:(NSInteger)view {
    NSDictionary *request = @{ @"view" : @(view), @"id" : message[@"id"] ?: @0, @"op" : message[@"op"] ?: @"", @"args" : message[@"args"] ?: @{} };
    NSData *json = [NSJSONSerialization isValidJSONObject:request] ? [NSJSONSerialization dataWithJSONObject:request options:0 error:nil] : nil;
    if (!json || ![self start]) {
        for (A32xView *v in views)
            if (v.index == view) [v eval:[NSString stringWithFormat:@"window.__a32x.navResult(%@,null)", message[@"id"] ?: @0]];
        return;
    }
    NSMutableData *line = [json mutableCopy];
    [line appendBytes:"\n" length:1];
    @try { [_input writeData:line]; }
    @catch (NSException *e) { host_log(@"navigation data worker stopped"); }
}
@end

/* ------------------------------------------------------------------ events from the simulator */
static A32xView *view_at(NSInteger index) {
    for (A32xView *v in views) if (v.index == index) return v;
    return nil;
}
static void send_mouse(A32xView *v, int type, double x, double y) {
    [v eval:[NSString stringWithFormat:@"window.__a32x.mouse(%d,%.2f,%.2f)", type, x / v.zoom, y / v.zoom]];
}
static void drain_sim(void) {
    static char buffer[1 << 18];
    A32xdRecord rec;
    const char *name, *unit, *payload;
    atomic_fetch_add_explicit(&shared->helper_beat, 1, memory_order_relaxed);
    while (a32xd_pop(&shared->to_page, &rec, buffer, sizeof buffer, &name, &unit, &payload)) {
        NSString *n = [NSString stringWithUTF8String:name] ?: @"", *p = [NSString stringWithUTF8String:payload] ?: @"";
        if (rec.type == A32XD_R_HEVENT) {
            send_to_views([NSString stringWithFormat:@"window.__a32x.hevent(%@)", json_string(n)], nil);
        } else if (rec.type == A32XD_R_COMMBUS) {
            send_to_views([NSString stringWithFormat:@"window.__a32x.commbus(%@,%@)", json_string(n), json_string(p)], nil);
        } else if (rec.type == A32XD_R_MOUSE) {
            A32xView *v = view_at(n.integerValue);
            if (!v.loaded) continue;
            if ([p hasPrefix:@"w"])
                [v eval:[NSString stringWithFormat:@"window.__a32x.wheel(%.2f,%.2f,%d)", rec.v0 / v.zoom, rec.v1 / v.zoom, [p substringFromIndex:1].intValue]];
            else send_mouse(v, p.intValue, rec.v0, rec.v1);
        } else if (rec.type == A32XD_R_KEYBOARD) {
            A32xView *v = view_at(n.integerValue);
            if (v.loaded) [v eval:[NSString stringWithFormat:@"window.__a32x.key(%@)", json_string(p)]];
        }
    }
}
static void save_storage(void) {
    if (!storageDirty || !storagePath) return;
    storageDirty = NO;
    NSData *d = [NSJSONSerialization dataWithJSONObject:storage options:NSJSONWritingPrettyPrinted | NSJSONWritingSortedKeys error:nil];
    [d writeToFile:storagePath atomically:YES];
}

/* ------------------------------------------------------------------ test mode */
static void run_event(NSDictionary *event) {
    NSString *type = event[@"type"];
    A32xView *target = nil;
    for (A32xView *v in views) if ([v.name isEqual:event[@"view"]]) target = v;
    if ([type isEqual:@"h"]) {
        send_to_views([NSString stringWithFormat:@"window.__a32x.hevent(%@)", json_string(event[@"name"])], nil);
    } else if ([type isEqual:@"mouse"] && target) {
        for (int i = 0; i < 3; i += 2) send_mouse(target, i, [event[@"x"] doubleValue], [event[@"y"] doubleValue]);
    } else if ([type isEqual:@"set"]) {
        test_write(event[@"name"], [event[@"value"] doubleValue]);
    } else if ([type isEqual:@"js"] && target) {
        [target.view evaluateJavaScript:event[@"code"] completionHandler:^(id value, NSError *error) {
            host_log([NSString stringWithFormat:@"[%@] js: %@", target.name, error ? error.userInfo[@"WKJavaScriptExceptionMessage"] : value]);
        }];
    }
}
static void finish_test(void) {
    for (A32xView *v in views) {
        if (v.lastImage) {
            NSBitmapImageRep *rep = [[NSBitmapImageRep alloc] initWithCGImage:(__bridge CGImageRef)v.lastImage];
            NSData *png = [rep representationUsingType:NSBitmapImageFileTypePNG properties:@{}];
            [png writeToFile:[outRoot stringByAppendingPathComponent:[v.name stringByAppendingString:@".png"]] atomically:YES];
        }
        fprintf(stderr, "view %-8s loaded=%d ticks=%ld frames=%ld\n", v.name.UTF8String, v.loaded, (long)v.ticks, (long)v.frames);
    }
    NSMutableArray *lines = [NSMutableArray new];
    for (NSUInteger i = 0; i < keyNames.count; ++i)
        [lines addObject:[NSString stringWithFormat:@"%@ = %@", keyNames[i], [keyNames[i] hasSuffix:@"|string"] ? strings[i] : @(values[i]).stringValue]];
    [lines sortUsingSelector:@selector(compare:)];
    [[lines componentsJoinedByString:@"\n"] writeToFile:[outRoot stringByAppendingPathComponent:@"vars.txt"] atomically:YES
                                             encoding:NSUTF8StringEncoding error:nil];
    save_storage();
    exit(0);
}

/* ------------------------------------------------------------------ main */
static NSString *short_name(const A32xdViewDef *def, NSInteger i) {
    if (def->device) return [[NSString stringWithUTF8String:def->device] substringFromIndex:5];
    return i == 0 ? @"systems" : @"extras";
}
static id read_json(NSString *path) {
    NSData *d = path ? [NSData dataWithContentsOfFile:path] : nil;
    return d ? [NSJSONSerialization JSONObjectWithData:d options:NSJSONReadingMutableContainers error:nil] : nil;
}

int main(int argc, const char **argv) {
    @autoreleasepool {
        BOOL test = argc >= 4 && !strcmp(argv[1], "--test");
        if (!test && argc != 5) {
            fprintf(stderr, "usage: a32x-display-host fd:N html-dir X-Plane-dir storage.json\n"
                            "       a32x-display-host --test html-dir out-dir [--vars f] [--events f] [--seconds n] [--only a,b]\n");
            return 2;
        }
        NSString *only = nil;
        NSArray *events = @[];
        double seconds = 8;
        keyIds = [NSMutableDictionary new];
        keyNames = [NSMutableArray new];
        strings = [NSMutableArray new];
        testWrites = [NSMutableDictionary new];
        views = [NSMutableArray new];
        if (test) {
            htmlRoot = [NSString stringWithUTF8String:argv[2]];
            outRoot = [NSString stringWithUTF8String:argv[3]];
            for (int i = 4; i + 1 < argc; i += 2) {
                NSString *option = [NSString stringWithUTF8String:argv[i]], *value = [NSString stringWithUTF8String:argv[i + 1]];
                if ([option isEqual:@"--vars"]) {
                    testVars = read_json(value);
                    if (!testVars) { fprintf(stderr, "cannot read %s\n", argv[i + 1]); return 2; }
                } else if ([option isEqual:@"--events"]) events = read_json(value) ?: @[];
                else if ([option isEqual:@"--seconds"]) seconds = value.doubleValue;
                else if ([option isEqual:@"--only"]) only = value;
                else if ([option isEqual:@"--xplane"]) xplaneRoot = value;
                else if ([option isEqual:@"--js"]) jsRoot = value;
                else if ([option isEqual:@"--storage"]) storagePath = value;
            }
            [[NSFileManager defaultManager] createDirectoryAtPath:outRoot withIntermediateDirectories:YES attributes:nil error:nil];
        } else {
            int fd = -1;
            struct stat st;
            if (!strncmp(argv[1], "fd:", 3)) fd = atoi(argv[1] + 3);
            if (fd < 3 || fstat(fd, &st) || st.st_size < (off_t)sizeof(A32xdShared)) return 3;
            fcntl(fd, F_SETFD, FD_CLOEXEC);
            shared = mmap(NULL, (size_t)st.st_size, PROT_READ | PROT_WRITE, MAP_SHARED, fd, 0);
            close(fd);
            if (shared == MAP_FAILED || shared->magic != A32XD_MAGIC || shared->version != A32XD_VERSION ||
                shared->total_size > (uint64_t)st.st_size) return 4;
            htmlRoot = [NSString stringWithUTF8String:argv[2]];
            xplaneRoot = [NSString stringWithUTF8String:argv[3]];
            storagePath = [NSString stringWithUTF8String:argv[4]];
        }
        if (!jsRoot) jsRoot = [htmlRoot stringByAppendingPathComponent:@"a32x"];
        storage = [read_json(storagePath) mutableCopy] ?: [NSMutableDictionary new];
        nav = [A32xNav new];
        [NSApplication sharedApplication];
        [NSApp setActivationPolicy:NSApplicationActivationPolicyProhibited];
        signal(SIGPIPE, SIG_IGN);
        activity = [[NSProcessInfo processInfo] beginActivityWithOptions:NSActivityUserInitiatedAllowingIdleSystemSleep
                                                                  reason:@"Render A32X cockpit displays"];
        A32xFiles *files = [A32xFiles new];
        NSSet *wanted = only ? [NSSet setWithArray:[only componentsSeparatedByString:@","]] : nil;
        for (NSInteger i = 0; i < A32XD_VIEWS; ++i) {
            const A32xdViewDef *def = &A32XD_VIEW_DEFS[i];
            NSString *name = short_name(def, i);
            if (wanted && ![wanted containsObject:name]) continue;
            A32xView *owner = [A32xView new];
            owner.index = i;
            owner.name = name;
            owner.captures = def->device != NULL;
            owner.width = def->device ? def->def_w : def->css_w;
            owner.height = def->device ? def->def_h : def->css_h;
            if (shared && def->device) {
                if (!shared->view_w[i]) continue; /* not in displays.json */
                owner.width = (int)shared->view_w[i];
                owner.height = (int)shared->view_h[i];
            }
            owner.zoom = (double)owner.width / def->css_w;
            WKWebViewConfiguration *configuration = [WKWebViewConfiguration new];
            configuration.websiteDataStore = [WKWebsiteDataStore nonPersistentDataStore];
            [configuration setURLSchemeHandler:files forURLScheme:@"a32x"];
            [configuration setURLSchemeHandler:files forURLScheme:@"coui"];
            [configuration.userContentController addScriptMessageHandler:owner name:@"a32x"];
            keep_pages_active(configuration);
            owner.view = [[WKWebView alloc] initWithFrame:NSMakeRect(0, 0, owner.width, owner.height) configuration:configuration];
            owner.view.navigationDelegate = owner;
            owner.view.pageZoom = owner.zoom;
            set_webkit_bool(owner.view, @"_setWindowOcclusionDetectionEnabled:", NO);
            SEL scale = NSSelectorFromString(@"_setOverrideDeviceScaleFactor:");
            if ([owner.view respondsToSelector:scale]) {
                ((void (*)(id, SEL, CGFloat))objc_msgSend)(owner.view, scale, 1.0);
                owner.exactScale = YES;
            }
            owner.window = [[NSWindow alloc] initWithContentRect:NSMakeRect(-20000 - i * 2000, -20000, owner.width, owner.height)
                                                       styleMask:NSWindowStyleMaskBorderless
                                                         backing:NSBackingStoreBuffered defer:NO];
            owner.window.releasedWhenClosed = NO;
            owner.window.ignoresMouseEvents = YES;
            owner.window.contentView = owner.view;
            [owner.window orderBack:nil];
            [views addObject:owner];
            [owner load];
            owner.timer = [NSTimer scheduledTimerWithTimeInterval:1.0 / def->hz target:owner selector:@selector(tick)
                                                         userInfo:nil repeats:YES];
            owner.timer.tolerance = 0.2 / def->hz;
        }
        [NSTimer scheduledTimerWithTimeInterval:1.0 repeats:YES block:^(NSTimer *t) {
            (void)t;
            save_storage();
            if (!test && getppid() == 1) exit(0);
        }];
        if (shared) {
            [NSTimer scheduledTimerWithTimeInterval:1.0 / 60 repeats:YES block:^(NSTimer *t) { (void)t; drain_sim(); }];
        } else {
            for (NSDictionary *event in events) {
                [NSTimer scheduledTimerWithTimeInterval:[event[@"at"] doubleValue] repeats:NO
                                                  block:^(NSTimer *t) { (void)t; run_event(event); }];
            }
            [NSTimer scheduledTimerWithTimeInterval:seconds repeats:NO block:^(NSTimer *t) { (void)t; finish_test(); }];
        }
        [NSApp run];
    }
    return 0;
}
