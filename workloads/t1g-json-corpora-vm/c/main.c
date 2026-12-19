#define _POSIX_C_SOURCE 200809L
#include <ctype.h>
#include <inttypes.h>
#include <math.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <time.h>

static uint64_t now(void) {
  struct timespec t;
  clock_gettime(CLOCK_MONOTONIC, &t);
  return (uint64_t)t.tv_sec * 1000000000 + t.tv_nsec;
}
static const uint64_t offset = UINT64_C(14695981039346656037);
static uint64_t fold(uint64_t h, int64_t n) {
  uint64_t bits = (uint64_t)n;
  for (int i = 0; i < 8; i++, bits >>= 8)
    h = (h ^ (bits & 255)) * UINT64_C(1099511628211);
  return h;
}

// A streaming reader for valid benchmark fixtures. Keys and strings share
// scratch space.
typedef struct {
  const char *p;
  char *buf;
  int64_t v[6];
} Reader;
static void require(int ok) {
  if (!ok) {
    fputs("unexpected input\n", stderr);
    exit(1);
  }
}
static char peek(Reader *r) {
  while (isspace((unsigned char)*r->p))
    r->p++;
  return *r->p;
}
static int eat(Reader *r, char c) {
  if (peek(r) != c)
    return 0;
  r->p++;
  return 1;
}
static unsigned hex4(Reader *r) {
  unsigned v = 0;
  for (int i = 0; i < 4; i++) {
    int c = tolower((unsigned char)*r->p++);
    require(isxdigit(c));
    v = v * 16 + (isdigit(c) ? c - '0' : c - 'a' + 10);
  }
  return v;
}
static size_t string(Reader *r) {
  require(eat(r, '"'));
  char *s = r->buf;
  while (*r->p != '"') {
    char c = *r->p++;
    require(c != 0);
    if (c != '\\') {
      *s++ = c;
      continue;
    }
    c = *r->p++;
    if (c == 'u') {
      unsigned u = hex4(r);
      if (u >= 0xd800 && u < 0xdc00) {
        require(r->p[0] == '\\' && r->p[1] == 'u');
        r->p += 2;
        unsigned low = hex4(r);
        require(low >= 0xdc00 && low <= 0xdfff);
        u = 65536 + (u - 0xd800) * 1024 + low - 0xdc00;
      }
      if (u < 128) {
        *s++ = (char)u;
        continue;
      }
      if (u >= 65536) {
        *s++ = 0xf0 | (u >> 18);
        *s++ = 0x80 | ((u >> 12) & 63);
      } else if (u >= 2048)
        *s++ = 0xe0 | (u >> 12);
      if (u >= 2048)
        *s++ = 0x80 | ((u >> 6) & 63);
      else
        *s++ = 0xc0 | (u >> 6);
      *s++ = 0x80 | (u & 63);
    } else {
      const char *codes = "\"\\/bfnrt";
      const char *at = strchr(codes, c);
      require(c && at);
      *s++ = "\"\\/\b\f\n\r\t"[at - codes];
    }
  }
  r->p++;
  *s = 0;
  return (size_t)(s - r->buf);
}
static double number(Reader *r) {
  char *end;
  double x = strtod(r->p, &end);
  require(end != r->p);
  r->p = end;
  return x;
}
static int coords(Reader *r) {
  require(eat(r, '['));
  int depth = 0;
  if (peek(r) == '[') {
    do {
      depth = coords(r);
    } while (eat(r, ','));
    if (depth == 2)
      r->v[0]++;
  } else {
    r->v[1]++;
    for (int i = 0; i < 2; i++) {
      if (i)
        require(eat(r, ','));
      int64_t u = llround(number(r) * 1e6);
      if (u < r->v[i + 2])
        r->v[i + 2] = u;
      if (u > r->v[i + 4])
        r->v[i + 4] = u;
    }
  }
  require(eat(r, ']'));
  return depth + 1;
}
enum Path {
  Skip,
  Canada,
  Feature,
  Geometry,
  Coordinates,
  Twitter,
  Status,
  User,
  Verified,
  Text,
  Catalog,
  Events,
  Show,
  Price,
  Amount
};
static enum Path child(enum Path path, const char *k) {
  if (path == Canada && !strcmp(k, "features"))
    return Feature;
  if (path == Feature && !strcmp(k, "geometry"))
    return Geometry;
  if (path == Geometry && !strcmp(k, "coordinates"))
    return Coordinates;
  if (path == Twitter && !strcmp(k, "statuses"))
    return Status;
  if (path == Status && !strcmp(k, "user"))
    return User;
  if (path == User && !strcmp(k, "verified"))
    return Verified;
  if (path == Status && !strcmp(k, "text"))
    return Text;
  if (path == Catalog && !strcmp(k, "events"))
    return Events;
  if (path == Catalog && !strcmp(k, "performances"))
    return Show;
  if (path == Show && !strcmp(k, "prices"))
    return Price;
  if (path == Price && !strcmp(k, "amount"))
    return Amount;
  return Skip;
}
static void value(Reader *r, enum Path path) {
  if (path == Coordinates) {
    coords(r);
    return;
  }
  if (eat(r, '{')) {
    if (path == Status)
      r->v[0]++;
    if (path == Show)
      r->v[1]++;
    if (eat(r, '}'))
      return;
    do {
      string(r);
      require(eat(r, ':'));
      if (path == Events)
        r->v[0]++;
      value(r, child(path, r->buf));
    } while (eat(r, ','));
    require(eat(r, '}'));
  } else if (eat(r, '[')) {
    if (eat(r, ']'))
      return;
    do {
      value(r, path);
    } while (eat(r, ','));
    require(eat(r, ']'));
  } else if (peek(r) == '"') {
    size_t len = string(r);
    if (path == Text) {
      r->v[2] += len;
      for (size_t i = 0; i < len; i++) {
        char c = r->buf[i];
        r->v[3] += (c == 10 || c == 34 || c == 92);
      }
    }
  } else if (!strncmp(r->p, "true", 4)) {
    if (path == Verified)
      r->v[1]++;
    r->p += 4;
  } else if (!strncmp(r->p, "false", 5))
    r->p += 5;
  else if (!strncmp(r->p, "null", 4))
    r->p += 4;
  else {
    char *end;
    int64_t n = strtoll(r->p, &end, 10);
    require(end != r->p);
    if (*end == '.' || *end == 'e' || *end == 'E') {
      number(r);
      return;
    }
    r->p = end;
    if (path == Amount) {
      r->v[2]++;
      r->v[3] += n;
    }
  }
}
static uint64_t project(enum Path path, const char *input, size_t len) {
  Reader r = {input, malloc(len + 1), {0}};
  require(r.buf != NULL);
  if (path == Canada) {
    r.v[2] = 180000000;
    r.v[3] = 90000000;
    r.v[4] = -180000000;
    r.v[5] = -90000000;
  }
  value(&r, path);
  require(!peek(&r));
  free(r.buf);
  uint64_t h = offset;
  for (int i = 0; i < (path == Canada ? 6 : 4); i++)
    h = fold(h, r.v[i]);
  return h;
}

typedef struct Node {
  char op;
  struct Node *a, *b, *c;
} Node;
static Node *parse(const char **p, Node **next) {
  require(**p != 0 && **p != 10);
  Node *n = (*next)++;
  n->op = *(*p)++;
  if (n->op != 'x' && !isdigit((unsigned char)n->op)) {
    n->a = parse(p, next);
    n->b = parse(p, next);
    if (n->op == '?')
      n->c = parse(p, next);
  }
  return n;
}
static int64_t eval(const Node *n, int64_t x) {
  switch (n->op) {
  case 'x':
    return x;
  case 'L':
    return eval(n->b, eval(n->a, x));
  case '?':
    return eval(n->a, x) ? eval(n->b, x) : eval(n->c, x);
  case '+':
    return eval(n->a, x) + eval(n->b, x);
  case '-':
    return eval(n->a, x) - eval(n->b, x);
  case '*':
    return eval(n->a, x) * eval(n->b, x);
  case '<':
    return eval(n->a, x) < eval(n->b, x);
  default:
    return n->op - '0';
  }
}
static uint64_t ast(const char *p, size_t len) {
  Node *pool = malloc(len * sizeof(Node)), *next = pool;
  require(pool != NULL);
  uint64_t h = offset;
  while (*p) {
    Node *root = parse(&p, &next);
    h = fold(h, eval(root, 0));
    require(*p++ == '\n');
  }
  free(pool);
  return h;
}
static void run(const char *name, const char *file, enum Path path) {
  FILE *f = fopen(file, "rb");
  require(f != NULL);
  require(!fseek(f, 0, SEEK_END));
  long len = ftell(f);
  require(len > 0);
  rewind(f);
  char *data = malloc(len + 1);
  require(data != NULL);
  require(fread(data, 1, len, f) == (size_t)len);
  data[len] = 0;
  fclose(f);
  uint64_t start = now();
  uint64_t h = path == Skip ? ast(data, len) : project(path, data, len);
  uint64_t elapsed = now() - start;
  printf("%s %" PRIu64 " %" PRIu64 "\n", name, h, elapsed);
  free(data);
}
int main(void) {
  run("canada", "canada_like.json", Canada);
  run("twitter", "twitter_like.json", Twitter);
  run("citm_catalog", "citm_like.json", Catalog);
  run("ast-eval", "expressions.txt", Skip);
}
