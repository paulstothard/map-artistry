#include <algorithm>
#include <cmath>
#include <cstdint>
#include <vector>
using namespace std;
static float rnd(uint32_t x) {
  x ^= x >> 16;
  x *= 0x7feb352du;
  x ^= x >> 15;
  x *= 0x846ca68bu;
  x ^= x >> 16;
  return (x >> 8) * (1.f / 16777216.f);
}
struct V {
  float x, y, z, u, v;
};
struct RGB {
  float r, g, b;
};
struct Style {
  float id;
  float h, snow, amb, office;
};
static void tri(V a, V b, V c, int W, int H, RGB *img, float *depth, Style st, bool roof,
                float side) {
  float det = (b.x - a.x) * (c.y - a.y) - (b.y - a.y) * (c.x - a.x);
  if (fabs(det) < 0.001f)
    return;
  int xl = max(0, int(floor(min({a.x, b.x, c.x})))),
      xr = min(W - 1, int(ceil(max({a.x, b.x, c.x}))));
  int yt = max(0, int(floor(min({a.y, b.y, c.y})))),
      yb = min(H - 1, int(ceil(max({a.y, b.y, c.y}))));
  if (xl > xr || yt > yb)
    return;
  unsigned key = st.id;
  float temp = rnd(key + 85), pattern = rnd(key + 57), strip = rnd(key + 505);
  float level = st.h > 24 ? 3.55f : 3.15f;
  int floors = max(1, int(round(st.h / level)));
  float panels = 1.8 + 1.8 * pattern;
  float lit = (st.office ? 0.32 : 0.23) * (0.35 + 1.34 * rnd(key + 20));
  float ambient = st.amb;
  float base = (roof ? 1.2f : 0.8f + 0.8f * side) * (6 + ambient * 0.12f + 7 * rnd(key));
  for (int y = yt; y <= yb; y++)
    for (int x = xl; x <= xr; x++) {
      float dx = x + 0.5 - a.x, dy = y + 0.5 - a.y;
      float lb = (dx * (c.y - a.y) - dy * (c.x - a.x)) / det;
      float lc = (dy * (b.x - a.x) - dx * (b.y - a.y)) / det;
      float la = 1 - lb - lc;
      if (min({la, lb, lc}) < -0.00001f)
        continue;
      la /= a.z;
      lb /= b.z;
      lc /= c.z;
      float z = 1 / (la + lb + lc);
      int i = y * W + x;
      if (z >= depth[i])
        continue;
      depth[i] = z;
      float u = (la * a.u + lb * b.u + lc * c.u) * z;
      float v = (la * a.v + lb * b.v + lc * c.v) * z;
      RGB col = {base * 0.90f, base * 0.99f, base * 1.12f};
      if (!roof) {
        float pu = u / panels, pv = v * floors;
        int m = floor(pu), n = floor(pv);
        float fu = pu - m, fv = pv - n;
        unsigned rowkey = key + 56423u * n;
        float freq = rnd(rowkey + 11);
        float on = rnd(rowkey + 8123u * (m / (st.office ? 5 : 2)) + uint32_t(729. * side));
        float reflect = (st.h > 25 ? 1 : .44) * (0.18 + 0.8 * powf(rnd(key + uint32_t(m * 31)), 2));
        float spill = expf(-max(0.f, v * st.h) * .09f) * min(35.f, 8 + .3f * ambient);
        col.r += spill + reflect * 10;
        col.g += spill * .66 + reflect * 15;
        col.b += spill * .3 + reflect * 22;
        float p = lit * (0.3f + freq * 1.25f) + (freq > 0.92f && st.office ? 0.42f : 0);
        if (v > 0 && on < p && fu > 0.11 && fu < 0.91 && fv > 0.23 && fv < 0.83) {
          float light = (72 + 332 * rnd(rowkey + 4891u * m)) * (0.73 + side * 0.49) *
                        (1 - 0.48f * (st.h < 10));
          float mix = clamp(
              0.72f * temp + 0.41f * rnd(rowkey + m * 9) - (st.office ? 0.03f : 0.17f), 0.f, 1.f);
          col = {light * (1.26f - 0.73f * mix), light * (0.66f + 0.37f * mix),
                 light * (0.27f + 0.98f * mix)};
        }
        if (st.h > 65 && v > 0.966 && v < 0.985 && strip > 0.41) {
          col = strip > 0.89   ? RGB{216, 58, 41}
                : strip > 0.66 ? RGB{56, 156, 229}
                               : RGB{228, 158, 88};
        }
        if (st.h > 90 && v > 0.978 && u < 1.5 && rnd(key + int(side * 32)) < .48)
          col = {650, 21, 10};
      }
      img[i] = col;
    }
}
extern "C" void draw(int W, int H, RGB *img, float *depth, int count, int *sizes, V *points,
                     Style *styles) {
  for (int k = 0; k < count; k++) {
    int n = sizes[k];
    auto st = styles[k];
    V *bot = points, *top = points + n;
    points += 2 * n;
    for (int j = 0; j < n - 1; j++) {
      V a = bot[j], b = bot[j + 1], c = top[j + 1], d = top[j];
      float side =
          0.28f + 0.7f * fabs(b.x - a.x) / (fabs(b.x - a.x) + fabs(b.z - a.z) * 1.6f + .001f);
      b.u = c.u = b.u - a.u;
      a.u = d.u = 0;
      tri(a, b, c, W, H, img, depth, st, false, side);
      tri(a, c, d, W, H, img, depth, st, false, side);
    }
    // Scanline fill for concave roofs, interpolating reciprocal depth.
    float lo = H, hi = 0;
    for (int j = 0; j < n; j++) {
      lo = min(lo, top[j].y);
      hi = max(hi, top[j].y);
    }
    vector<pair<float, float>> hits;
    for (int y = max(0, int(lo)); y < min(H, int(hi) + 1); y++) {
      float py = y + 0.5f;
      hits.clear();
      for (int j = 0; j < n - 1; j++) {
        V a = top[j], b = top[j + 1];
        if ((a.y > py) == (b.y > py))
          continue;
        float t = (py - a.y) / (b.y - a.y);
        hits.push_back({a.x + t * (b.x - a.x), (1 - t) / a.z + t / b.z});
      }
      sort(hits.begin(), hits.end());
      for (int j = 0; j + 1 < (int)hits.size(); j += 2) {
        auto [l, zl] = hits[j];
        auto [r, zr] = hits[j + 1];
        for (int x = max(0, (int)ceil(l - .5f)); x < min(W, (int)ceil(r - .5f)); x++) {
          if (r <= l)
            continue;
          int i = y * W + x;
          float z = 1 / (zl + (zr - zl) * (x + .5f - l) / (r - l));
          if (z > depth[i] + 0.01f)
            continue;
          float base = 6 + 8 * rnd(st.id + 16) + st.amb * 0.12f;
          float t = (x + .5f - l) / (r - l);
          float unit = rnd(unsigned(st.id) + int(t * 6) * 37 + int(y / 7) * 613);
          float roof = (base + st.snow * (21 + .22f * st.amb)) * (.88f + unit * .25f);
          if (st.h > 22) {
            if (t < .027 || t > .975)
              roof += 11;
            if (t > .3 && t < .74 && unit > .58)
              roof += 6 + unit * 7;
          }
          img[i] = {roof * .87f, roof, roof * 1.14f};
          depth[i] = z;
        }
      }
    }
  }
}
// Perspective-correct rendering of a gridded surface, including occlusion
// by near slopes. Vertices carry screen x,y, camera depth and map texels.
static void patch(V a, V b, V c, int W, int H, RGB *img, float *depth, RGB *tex, int tw, int th) {
  float det = (b.x - a.x) * (c.y - a.y) - (b.y - a.y) * (c.x - a.x);
  if (fabs(det) < 0.00001f || min({a.z, b.z, c.z}) < 1)
    return;
  int xl = max(0, int(floor(min({a.x, b.x, c.x})))),
      xr = min(W - 1, int(ceil(max({a.x, b.x, c.x}))));
  int yt = max(0, int(floor(min({a.y, b.y, c.y})))),
      yb = min(H - 1, int(ceil(max({a.y, b.y, c.y}))));
  if (xl > xr || yt > yb)
    return;
  for (int y = yt; y <= yb; y++)
    for (int x = xl; x <= xr; x++) {
      float dx = x + 0.5 - a.x, dy = y + 0.5 - a.y;
      float lb = (dx * (c.y - a.y) - dy * (c.x - a.x)) / det;
      float lc = (dy * (b.x - a.x) - dx * (b.y - a.y)) / det;
      float la = 1 - lb - lc;
      if (min({la, lb, lc}) < -0.00005f)
        continue;
      la /= a.z;
      lb /= b.z;
      lc /= c.z;
      float z = 1 / (la + lb + lc);
      int i = y * W + x;
      if (z >= depth[i])
        continue;
      float u = (la * a.u + lb * b.u + lc * c.u) * z;
      float v = (la * a.v + lb * b.v + lc * c.v) * z;
      if (u < 0 || v < 0 || u >= tw - 1 || v >= th - 1)
        continue;
      int j = int(v) * tw + int(u);
      float fx = u - int(u), fy = v - int(v);
      float *out = (float *)(img + i);
      for (int k = 0; k < 3; k++) {
        float *t = (float *)(tex + j) + k;
        out[k] = (t[0] * (1 - fx) + t[3] * fx) * (1 - fy) +
                 (t[tw * 3] * (1 - fx) + t[tw * 3 + 3] * fx) * fy;
      }
      depth[i] = z;
    }
}
extern "C" void surface(int w, int h, RGB *out, float *dep, int cols, int rows, V *pts, RGB *tex,
                        int tw, int th) {
  for (int j = 0; j < rows - 1; j++)
    for (int i = 0; i < cols - 1; i++) {
      V *a = pts + j * cols + i;
      patch(a[0], a[1], a[cols], w, h, out, dep, tex, tw, th);
      patch(a[1], a[cols + 1], a[cols], w, h, out, dep, tex, tw, th);
    }
}
