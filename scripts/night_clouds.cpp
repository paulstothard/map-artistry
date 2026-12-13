// Front-to-back single scattering in world coordinates, with a local
// elevation raster and three scales of upward city radiance.
#include <algorithm>
#include <cmath>
#include <thread>
#include <vector>
using namespace std;
static float sat(float x) { return clamp(x, 0.f, 1.f); }
static float smooth(float x) {
  x = sat(x);
  return x * x * (3 - 2 * x);
}
static float mix(float a, float b, float t) { return a + t * (b - a); }
static float noise(float x, float y, float z, const float *tex) {
  int i = floor(x), j = floor(y), k = floor(z);
  float u = smooth(x - i), v = smooth(y - j), w = smooth(z - k);
  int i1 = (i + 1) & 127, j1 = ((j + 1) & 127) << 7, k1 = ((k + 1) & 127) << 14;
  i &= 127;
  j = (j & 127) << 7;
  k = (k & 127) << 14;
  auto row = [&](int q) { return mix(tex[q + i], tex[q + i1], u); };
  return mix(mix(row(k + j), row(k + j1), v), mix(row(k1 + j), row(k1 + j1), v), w);
}
static float fbm(float x, float y, float z, const float *tex, int octaves) {
  float val = 0, amp = .61;
  for (int i = 0; i < octaves; i++) {
    val += amp * noise(x, y, z, tex);
    float xx = x * 1.72f + y * 1.13f;
    y = y * 1.72f - x * 1.13f;
    x = xx;
    z = z * 2.03f + 8.8f;
    amp *= .655f;
  }
  return val;
}
extern "C" void integrate(int W, int H, float *dep, float *args, int nx, int ny, float *fields,
                          float *noisegrid, float *result) {
  const auto worker = [&](int nth) {
    const float cx = args[0], cy = args[1], cz = args[2], s = args[3], c = args[4], si = args[5],
                co = args[6], f = args[7], span = args[8];
    const float mist = args[9], cloud = args[10], cut = args[11], alt = args[12], size = args[13],
                thick = args[14], dusk = args[15];
    // Orthographic mode uses vertical rays from distinct ground coordinates.
    const bool vertical = f == 0;
    // A close view can be narrower than one weather system. Blend in
    // the larger structures as the footprint at cloud altitude widens.
    const float footprint = vertical ? span : (cz - alt) * W / (si * f);
    const float regional = smooth(footprint / (12 * size));
    for (int j = nth; j < H; j += 6) {
      float v = vertical ? 0 : (.5f * H - j - .5f) / f;
      float dz = si - v * co, fw = co + v * si;
      for (int i = 0; i < W; i++) {
        float u = vertical ? 0 : (i + .5f - .5f * W) / f;
        float dx = fw * s + u * c, dy = fw * c - u * s;
        float ray = sqrt(1 + u * u + v * v);
        int q = j * W + i;
        float bottom = vertical ? alt - thick * 1.28f : cz - dep[q] * dz;
        // A clear but increasingly long sight line above the moist layer.
        float k = ray / dz;
        float top = min(cz, max(bottom, alt + thick * 1.28f));
        float tau =
            mist * k * ((cz - top) * .000009f + .24f * (expf(-top / 1700.f) - expf(-cz / 1700.f)));
        float tr = expf(-tau);
        float sky[] = {mix(21, 10, dusk), mix(38, 50, dusk), mix(64, 145, dusk)};
        float accum[3] = {sky[0] * (1 - tr), sky[1] * (1 - tr), sky[2] * (1 - tr)};
        int steps = clamp(int(ceil((top - bottom) / max(.2f, thick * .042f))), 1, 192);
        float step = (top - bottom) / steps;
        unsigned a = q * 2891336453u + 1181u;
        a ^= a >> 15;
        a *= 0x846ca68bu;
        float start = top - step * ((a & 65535) / 65536.f);
        // An overhead ray stays in the same weather column at every height.
        float X = 0, Y = 0, moisture = 0;
        bool sampled = false;
        for (int n = 0; n < steps; n++) {
          float z = start - n * step, t = (cz - z) / dz;
          float x = vertical ? (i + .5f - W * .5f) * span / W : cx + dx * t;
          float y = vertical ? (H * .5f - j - .5f) * span / W : cy + dy * t;
          float U = clamp(nx * (x / span + .5f) - .5f, 0.f, nx - 1.01f);
          float V = clamp(.5f * ny - nx * y / span - .5f, 0.f, ny - 1.01f);
          const float *b = fields + ((int)V * nx + (int)U) * 10;
          float ur = U - int(U), vr = V - int(V);
          auto val = [&](int m) {
            return mix(mix(b[m], b[m + 10], ur), mix(b[m + nx * 10], b[m + nx * 10 + 10], ur), vr);
          };
          float terrain = val(0), agl = max(0.f, z - terrain);
          float hs = (z - alt) / thick;
          float alpha = 0, edge = 0;
          if (abs(hs) < 1.28f && cloud > 0) {
            if (!vertical || !sampled) {
              // Bend the prevailing wind and group clouds into banks with clear gaps.
              X = (x * .87f + y * .48f) / size;
              Y = (y * .87f - x * .48f) / size;
              float bend = noise(.18f * X, .045f * Y, 51.f, noisegrid);
              Y += regional * (1.48f * bend + .22f * noise(.52f * X, .26f * Y, 68.f, noisegrid));
              X += regional * 1.04f * noise(.06f * X, .22f * Y, 73.f, noisegrid);
              moisture = fbm(.18f * X, .33f * Y, 39.f, noisegrid, 3);
              sampled = true;
            }
            auto density = [&](float X, float Y, float level) {
              if (abs(level) >= 1.28f)
                return 0.f;
              float warp = fbm(X * 2.1f, Y * 2.67f, 1.25f + level * .79f, noisegrid, 4);
              float h = level - .24f * warp;
              float cells =
                  fbm(X * .83f + .12f * warp, Y * 1.65f + .17f * warp, level * .72f, noisegrid, 5);
              float bank = fbm(.33f * X, .65f * Y + .1f * warp, 22.f + level * .44f, noisegrid, 4);
              float field = mix(cells, .64f * cells + .50f * bank + .72f * moisture, regional)
                            - cut - 1.22f * h * h;
              if (field <= -.40f)
                return 0.f;
              // Break up long, solid banks with smaller eddies. Keep the
              // optical depth varying even through the centre of a cloud.
              float rim = smooth((field + .40f) * 4);
              float detail = fbm(X * 6.7f, Y * 8.3f, level * 2.8f, noisegrid, 4);
              float fringe = fbm(X * 39, Y * 32, level * 13, noisegrid, 3);
              float gaps = fbm(X * 4.0f, Y * 5.f, .8f + .45f * level, noisegrid, 3);
              field += .25f * detail + .12f * fringe;
              field *= smooth(.64f + .8f * gaps + .65f * sat(-cut));
              return rim * smooth(field * 2.35f) * smooth((1.28f - abs(level)) * 3);
            };
            alpha = cloud * density(X, Y, hs) * smooth(agl / 40) * 1.26f / thick;
            if (alpha > 0) {
              // Sample the cloud toward a grazing cool light, so exposed folds
              // and the darker interior read as separate volumes above the city.
              float ratio = thick / size;
              float shade = .35f * density(X - .102f * ratio, Y + .045f * ratio, hs + .039f) +
                            .65f * density(X - .29f * ratio, Y + .13f * ratio, hs + .11f) +
                            .92f * density(X - .68f * ratio, Y + .30f * ratio, hs + .26f);
              edge = expf(-1.96f * shade);
            }
          }
          float haze = mist * (.000009f + .000145f * expf(-z / 1650));
          float sum = alpha + haze;
          float delta = step * k * sum, weight = tr * (1 - expf(-delta));
          float nearMix = sat(1 - agl / 165), farMix = sat((agl - 105) / 460);
          float dense = sum > 0 ? alpha / sum : 0.f;
          for (int ch = 0; ch < 3; ch++) {
            float radiance = mix(mix(val(4 + ch), val(1 + ch), nearMix), val(7 + ch), farMix);
            float scatter = radiance * (.68f + .5f * expf(-agl / 270)) * (1 - .44f * dense * edge);
            float natural = sky[ch] * (.67f + .33f * sat(z / 650));
            float luminance = mix(natural + scatter * .34f,
                                  (9 + 6 * ch) + (109 + 21 * ch) * edge + scatter * .43f, dense);
            accum[ch] += weight * luminance;
          }
          tr -= weight;
          if (tr < .005f)
            break;
        }
        result[q * 4] = tr;
        for (int ch = 0; ch < 3; ch++)
          result[q * 4 + ch + 1] = accum[ch];
      }
    }
  };
  vector<thread> pool;
  for (int n = 0; n < 6; n++)
    pool.emplace_back(worker, n);
  for (auto &t : pool)
    t.join();
}
