#include <arpa/inet.h>
#include <netinet/tcp.h>
#include <pthread.h>
#include <signal.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <unistd.h>

static const char *messages[] = {
    "fortune: No such file or directory",
    "A computer scientist is someone who fixes things that aren't broken.",
    "After enough decimal places, nobody gives a damn.",
    "A bad random number generator: 1, 1, 1, 1, 1, 4.33e+67, 1, 1, 1",
    "A computer program does what you tell it to do, not what you want it to "
    "do.",
    "Emacs is a nice operating system, but I prefer UNIX. — Tom Christaensen",
    "Any program that runs right is obsolete.",
    "A list is only as strong as its weakest link. — Donald Knuth",
    "Feature: A bug with seniority.",
    "Computers make very fast, very accurate mistakes.",
    "<script>alert(\"This should not be displayed in a browser alert "
    "box.\");</script>",
    "フレームワークのベンチマーク"};

typedef struct {
  int id;
  const char *text;
} Row;
static int compare(const void *a, const void *b) {
  return strcmp(((const Row *)a)->text, ((const Row *)b)->text);
}

static int fortunes(char *body, size_t cap) {
  Row rows[13];
  for (int i = 0; i < 12; i++)
    rows[i] = (Row){i + 1, messages[i]};
  rows[12] = (Row){0, "Additional fortune added at request time."};
  qsort(rows, 13, sizeof(Row), compare);
  size_t n = 0;
#define APPEND(...)                                                            \
  do {                                                                         \
    int used = snprintf(body + n, cap - n, __VA_ARGS__);                       \
    if (used < 0 || (size_t)used >= cap - n)                                   \
      return -1;                                                               \
    n += (size_t)used;                                                         \
  } while (0)
  APPEND("<!DOCTYPE "
         "html><html><head><title>Fortunes</title></"
         "head><body><table><tr><th>id</th><th>message</th></tr>");
  for (int i = 0; i < 13; i++) {
    APPEND("<tr><td>%d</td><td>", rows[i].id);
    for (const char *p = rows[i].text; *p; p++) {
      switch (*p) {
      case '&':
        APPEND("&amp;");
        break;
      case '<':
        APPEND("&lt;");
        break;
      case '>':
        APPEND("&gt;");
        break;
      case '"':
        APPEND("&quot;");
        break;
      case '\'':
        APPEND("&#x27;");
        break;
      default:
        if (n + 1 >= cap)
          return -1;
        body[n++] = *p;
      }
    }
    APPEND("</td></tr>");
  }
  APPEND("</table></body></html>");
#undef APPEND
  return (int)n;
}

static void *serve(void *arg) {
  int fd = (int)(intptr_t)arg, one = 1;
  setsockopt(fd, IPPROTO_TCP, TCP_NODELAY, &one, sizeof(one));
  FILE *in = fdopen(fd, "r");
  if (!in) {
    close(fd);
    return NULL;
  }
  char line[4096], body[4096], response[4608];
  while (fgets(line, sizeof(line), in)) {
    const char *type;
    int n;
    if (!strcmp(line, "GET /plaintext HTTP/1.1\r\n")) {
      type = "text/plain";
      n = snprintf(body, sizeof body, "Hello, World!");
    } else if (!strcmp(line, "GET /json HTTP/1.1\r\n")) {
      type = "application/json";
      // The fixed ASCII message needs no JSON escapes.
      n = snprintf(body, sizeof body, "{\"message\":\"%s\"}", "Hello, World!");
    } else if (!strcmp(line, "GET /fortunes HTTP/1.1\r\n")) {
      type = "text/html; charset=utf-8";
      n = fortunes(body, sizeof body);
    } else
      break;
    if (n < 0 || (size_t)n >= sizeof body)
      break;
    do {
      if (!fgets(line, sizeof line, in))
        goto done;
    } while (strcmp(line, "\r\n"));
    int len = snprintf(response, sizeof response,
                       "HTTP/1.1 200 OK\r\nContent-Type: %s\r\nContent-Length: "
                       "%d\r\nConnection: keep-alive\r\n\r\n%s",
                       type, n, body);
    if (len < 0 || (size_t)len >= sizeof response)
      break;
    for (int sent = 0; sent < len;) {
      ssize_t amount = write(fd, response + sent, len - sent);
      if (amount <= 0)
        goto done;
      sent += (int)amount;
    }
  }
done:
  fclose(in);
  return NULL;
}

int main(void) {
  signal(SIGPIPE, SIG_IGN);
  int listener = socket(AF_INET, SOCK_STREAM, 0);
  struct sockaddr_in addr = {.sin_family = AF_INET,
                             .sin_addr.s_addr = htonl(INADDR_LOOPBACK)};
  socklen_t size = sizeof addr;
  if (listener < 0 || bind(listener, (struct sockaddr *)&addr, size) ||
      listen(listener, SOMAXCONN) ||
      getsockname(listener, (struct sockaddr *)&addr, &size))
    return 1;
  printf("ready %u\n", (unsigned)ntohs(addr.sin_port));
  fflush(stdout);
  for (;;) {
    int fd = accept(listener, NULL, NULL);
    pthread_t worker;
    if (fd < 0)
      return 1;
    if (pthread_create(&worker, NULL, serve, (void *)(intptr_t)fd))
      close(fd);
    else
      pthread_detach(worker);
  }
}
