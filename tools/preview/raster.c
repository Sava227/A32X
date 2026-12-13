/* Minimal z-buffered triangle rasteriser for the offline aircraft preview. */
#include <math.h>
#include <stddef.h>
#include <stdint.h>

void raster(int count, const float *pos, const float *uv, const float *shade, const uint8_t *tex,
            int tw, int th, float focal, int width, int height, float *zbuf, uint8_t *rgb, int cull)
{
    for (int t = 0; t < count; ++t) {
        const float *p = pos + 9 * t, *st = uv + 6 * t;
        float x[3], y[3], iz[3];
        int behind = 0;
        for (int k = 0; k < 3; ++k) {
            float z = -p[3 * k + 2];
            if (z < 0.03f) { behind = 1; break; }
            iz[k] = 1.0f / z;
            x[k] = width * 0.5f + focal * p[3 * k] * iz[k];
            y[k] = height * 0.5f - focal * p[3 * k + 1] * iz[k];
        }
        if (behind) continue;
        float area = (x[1] - x[0]) * (y[2] - y[0]) - (x[2] - x[0]) * (y[1] - y[0]);
        if (area == 0.0f || (cull && area < 0.0f)) continue;   /* clockwise is front, as in X-Plane */
        int x0 = (int)floorf(fminf(x[0], fminf(x[1], x[2]))), x1 = (int)ceilf(fmaxf(x[0], fmaxf(x[1], x[2])));
        int y0 = (int)floorf(fminf(y[0], fminf(y[1], y[2]))), y1 = (int)ceilf(fmaxf(y[0], fmaxf(y[1], y[2])));
        if (x0 < 0) x0 = 0;
        if (y0 < 0) y0 = 0;
        if (x1 > width - 1) x1 = width - 1;
        if (y1 > height - 1) y1 = height - 1;
        float inv = 1.0f / area;
        for (int py = y0; py <= y1; ++py) {
            for (int px = x0; px <= x1; ++px) {
                float fx = px + 0.5f, fy = py + 0.5f;
                float w1 = ((fx - x[0]) * (y[2] - y[0]) - (x[2] - x[0]) * (fy - y[0])) * inv;
                float w2 = ((x[1] - x[0]) * (fy - y[0]) - (fx - x[0]) * (y[1] - y[0])) * inv;
                float w0 = 1.0f - w1 - w2;
                if (w0 < -1e-4f || w1 < -1e-4f || w2 < -1e-4f) continue;
                float depth = w0 * iz[0] + w1 * iz[1] + w2 * iz[2];
                float *z = zbuf + (size_t)py * width + px;
                if (depth <= *z) continue;
                float u = (w0 * st[0] * iz[0] + w1 * st[2] * iz[1] + w2 * st[4] * iz[2]) / depth;
                float v = (w0 * st[1] * iz[0] + w1 * st[3] * iz[1] + w2 * st[5] * iz[2]) / depth;
                u -= floorf(u);
                v -= floorf(v);
                int tx = (int)(u * tw), ty = (int)((1.0f - v) * th);
                if (tx >= tw) tx = tw - 1;
                if (ty >= th) ty = th - 1;
                if (ty < 0) ty = 0;
                const uint8_t *c = tex + 4 * ((size_t)ty * tw + tx);
                if (c[3] < 60) continue;
                float a = c[3] / 255.0f;
                uint8_t *out = rgb + 3 * ((size_t)py * width + px);
                for (int k = 0; k < 3; ++k) {
                    float value = c[k] * shade[t];
                    if (value > 255.0f) value = 255.0f;
                    out[k] = (uint8_t)(value * a + out[k] * (1.0f - a));
                }
                if (a > 0.5f) *z = depth;
            }
        }
    }
}
