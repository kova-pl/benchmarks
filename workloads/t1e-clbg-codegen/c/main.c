#define _POSIX_C_SOURCE 200809L
#include <inttypes.h>
#include <math.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <time.h>

static uint64_t now(void) {
  struct timespec t;
  if (clock_gettime(CLOCK_MONOTONIC, &t))
    abort();
  return t.tv_sec * 1000000000ULL + t.tv_nsec;
}
typedef struct Node {
  struct Node *left, *right;
} Node;
static Node *tree(Node **cursor, int depth) {
  Node *p = (*cursor)++;
  p->left = depth ? tree(cursor, depth - 1) : NULL;
  p->right = depth ? tree(cursor, depth - 1) : NULL;
  return p;
}
static int check(const Node *p) {
  return p->left ? 1 + check(p->left) + check(p->right) : 1;
}
static int trees(int depth) {
  // Each batch has fewer than 2^(depth+5) nodes.
  Node *pool = malloc(sizeof(Node) << (depth + 5)),
       *live = malloc(sizeof(Node) << (depth + 1));
  if (!pool || !live)
    abort();
  Node *cursor = pool;
  int total = check(tree(&cursor, depth + 1));
  cursor = live;
  Node *root = tree(&cursor, depth);
  for (int d = 4; d <= depth; d += 2) {
    cursor = pool;
    for (int i = 0; i < (1 << (depth - d + 4)); i++)
      total += check(tree(&cursor, d));
  }
  total += check(root);
  free(live);
  free(pool);
  return total;
}
static int fannkuch(int n, int *best) {
  int perm[11] = {0, 1, 2, 3, 4, 5, 6, 7, 8, 9, 10}, count[11] = {0}, sum = 0,
      sign = 1;
  for (;;) {
    int p[11], flips = 0;
    memcpy(p, perm, sizeof p);
    while (p[0]) {
      for (int i = 0, j = p[0]; i < j; i++, j--) {
        int tmp = p[i];
        p[i] = p[j];
        p[j] = tmp;
      }
      flips++;
    }
    if (flips > *best)
      *best = flips;
    sum += sign * flips;
    sign = -sign;
    int k = 1;
    for (; k < n; k++) {
      int first = perm[0];
      memmove(perm, perm + 1, k * sizeof(int));
      perm[k] = first;
      if (++count[k] <= k)
        break;
      count[k] = 0;
    }
    if (k == n)
      return sum;
  }
}
typedef struct {
  double x[3], v[3], mass;
} Body;
static int64_t nbody(int steps) {
  Body p[] = {
      {{0.0, 0.0, 0.0}, {0.0, 0.0, 0.0}, 39.47841760435743},
      {{4.841431442464721, -1.1603200440274284, -0.10362204447112311},
       {0.606326392995832, 2.81198684491626, -0.02521836165988763},
       0.03769367487038949},
      {{8.34336671824458, 4.124798564124305, -0.4035234171143214},
       {-1.0107743461787924, 1.8256623712304119, 0.008415761376584154},
       0.011286326131968767},
      {{12.894369562139131, -15.111151401698631, -0.22330757889265573},
       {1.0827910064415354, 0.8687130181696082, -0.010832637401363636},
       0.0017237240570597112},
      {{15.379697114850917, -25.919314609987964, 0.17925877295037118},
       {0.979090732243898, 0.5946989986476762, -0.034755955504078104},
       0.0020336868699246304},
  };
  for (int k = 0; k < 3; k++) {
    double momentum = 0;
    for (int i = 1; i < 5; i++)
      momentum += p[i].v[k] * p[i].mass;
    p[0].v[k] = -momentum / p[0].mass;
  }
  double energy = 0;
  for (int step = 0; step <= steps; step++) {
    for (int i = 0; i < 5; i++) {
      Body *a = p + i;
      for (int j = i + 1; j < 5; j++) {
        Body *b = p + j;
        double delta[3], r2 = 0;
        for (int k = 0; k < 3; k++) {
          delta[k] = a->x[k] - b->x[k];
          r2 += delta[k] * delta[k];
        }
        if (step == steps) {
          energy -= a->mass * b->mass / sqrt(r2);
          continue;
        }
        double mag = 0.01 / (r2 * sqrt(r2));
        for (int k = 0; k < 3; k++) {
          a->v[k] -= delta[k] * b->mass * mag;
          b->v[k] += delta[k] * a->mass * mag;
        }
      }
      for (int k = 0; k < 3; k++) {
        if (step == steps)
          energy += 0.5 * a->mass * a->v[k] * a->v[k];
        else
          a->x[k] += 0.01 * a->v[k];
      }
    }
  }
  return (int64_t)(energy * 1e9);
}
static void multiply(int n, const double *restrict src, double *restrict dst,
                     int transpose) {
  for (int i = 0; i < n; i++) {
    double sum = 0;
    for (int j = 0; j < n; j++) {
      int s = i + j;
      sum += src[j] / (s * (s + 1) / 2 + (transpose ? j : i) + 1);
    }
    dst[i] = sum;
  }
}
static int64_t spectral(int n) {
  double u[2000], v[2000], tmp[2000], uv = 0, vv = 0;
  for (int i = 0; i < n; i++)
    u[i] = 1;
  for (int i = 0; i < 10; i++) {
    multiply(n, u, tmp, 0);
    multiply(n, tmp, v, 1);
    multiply(n, v, tmp, 0);
    multiply(n, tmp, u, 1);
  }
  for (int i = 0; i < n; i++) {
    uv += u[i] * v[i];
    vv += v[i] * v[i];
  }
  return (int64_t)(sqrt(uv / vv) * 1e9);
}
#define OFFSET UINT64_C(14695981039346656037)
static uint64_t fold(uint64_t h, uint64_t v) {
  return (h ^ v) * 1099511628211ULL;
}
typedef unsigned char Byte;
static uint32_t word(const Byte *p) {
  return p[0] | p[1] << 8 | p[2] << 16 | (uint32_t)p[3] << 24;
}
static int cap(int n) { return n < 15 ? n : 15; }
static Byte *extension(Byte *dst, int n) {
  if (n >= 15) {
    for (n -= 15; n >= 255; n -= 255)
      *dst++ = 255;
    *dst++ = n;
  }
  return dst;
}
static int compress(const Byte *data, int size, Byte *dst) {
  int table[65536];
  for (int i = 0; i < 65536; i++)
    table[i] = -65536;
  Byte *start = dst;
  int anchor = 0, i = 0;
  for (;;) {
    int m = 4, distance = 0;
    if (i + 12 <= size) {
      uint32_t w = word(data + i), key = (w * 2654435761u) >> 16;
      int prev = table[key];
      table[key] = i;
      distance = i - prev;
      if (distance > 65535 || word(data + prev) != w) {
        i++;
        continue;
      }
      while (i + m < size - 5 && data[i + m] == data[prev + m])
        m++;
    } else
      i = size;
    int literals = i - anchor;
    *dst++ = cap(literals) * 16 + cap(m - 4);
    dst = extension(dst, literals);
    memcpy(dst, data + anchor, literals);
    dst += literals;
    if (i == size)
      return (int)(dst - start);
    *dst++ = distance;
    *dst++ = distance >> 8;
    dst = extension(dst, m - 4);
    anchor = i += m;
  }
}
static int length(const Byte **p, const Byte *end, int n) {
  if (n == 15) {
    int b;
    do {
      if (*p == end)
        abort();
      b = *(*p)++;
      n += b;
    } while (b == 255);
  }
  return n;
}
static void decompress(const Byte *src, int len, Byte *dst, int size) {
  const Byte *end = src + len;
  int pos = 0;
  while (src < end) {
    int token = *src++, lit = length(&src, end, token >> 4);
    if (lit > end - src || lit > size - pos)
      abort();
    memcpy(dst + pos, src, lit);
    src += lit;
    pos += lit;
    if (src == end)
      break;
    if (end - src < 2)
      abort();
    int distance = src[0] + 256 * src[1];
    src += 2;
    int m = 4 + length(&src, end, token & 15);
    if (!distance || distance > pos || m > size - pos)
      abort();
    for (int j = 0; j < m; j++, pos++)
      dst[pos] = dst[pos - distance];
  }
  if (pos != size)
    abort();
}
static uint64_t block(int size) {
  Byte *data = malloc(size), *packed = malloc(size + size / 255 + 16),
       *decoded = malloc(size);
  if (!data || !packed || !decoded)
    abort();
  for (int i = 0; i < size / 64; i++) {
    for (int j = 0; j < 4; j++)
      data[i * 64 + j] = i >> (8 * j);
    memcpy(
        data + i * 64 + 4,
        "The swift fox crosses the river. {\"type\":\"event\",\"ok\":true}\n",
        60);
  }
  int len = compress(data, size, packed);
  decompress(packed, len, decoded, size);
  if (memcmp(data, decoded, size))
    abort();
  uint64_t h = OFFSET;
  for (int i = 0; i < size; i++)
    h = fold(h, decoded[i]);
  free(decoded);
  free(packed);
  free(data);
  return fold(fold(OFFSET, len), h);
}
int main(int argc, char **argv) {
  if (argc != 1 && (argc != 3 || strcmp(argv[1], "--scale") ||
                    (strcmp(argv[2], "small") && strcmp(argv[2], "default"))))
    return 2;
  int small = argc == 3 && !strcmp(argv[2], "small"),
      size = small ? 262144 : 4194304, best = 0;
  uint64_t a = now();
  int t = trees(small ? 12 : 16);
  uint64_t b = now();
  int f = fannkuch(small ? 9 : 11, &best);
  uint64_t c = now();
  int64_t e = nbody(small ? 100000 : 5000000);
  uint64_t d = now();
  int64_t s = spectral(small ? 250 : 2000);
  uint64_t g = now();
  uint64_t lz = block(size);
  uint64_t end = now();
  uint64_t h = fold(fold(fold(OFFSET, t), f), best);
  printf("METRICS {\"wall_ns\":%" PRIu64 ",\"binary_trees_ns\":%" PRIu64
         ",\"fannkuch_ns\":%" PRIu64 ",\"nbody_ns\":%" PRIu64
         ",\"spectral_ns\":%" PRIu64 ",\"lz4_ns\":%" PRIu64
         ",\"lz4_mib_s\":%.3f,\"binary_trees\":%d,\"fannkuch\":%d,\"max_"
         "flips\":%d,\"nbody\":%" PRId64 ",\"spectral\":%" PRId64
         ",\"lz4\":%" PRIu64 "}\n%" PRIu64 "\n",
         end - a, b - a, c - b, d - c, g - d, end - g,
         size * 1e9 / (end - g) / 1048576, t, f, best, e, s, lz,
         fold(fold(fold(h, e), s), lz));
}
