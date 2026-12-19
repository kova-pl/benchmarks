"""Byte contract. Seed data from TechEmpower FrameworkBenchmarks,
toolset/databases/postgres/create-postgres.sql (Fortune).
"""
import hashlib
import html
import json

MESSAGES = (
    "fortune: No such file or directory",
    "A computer scientist is someone who fixes things that aren't broken.",
    "After enough decimal places, nobody gives a damn.",
    "A bad random number generator: 1, 1, 1, 1, 1, 4.33e+67, 1, 1, 1",
    "A computer program does what you tell it to do, not what you want it to do.",
    "Emacs is a nice operating system, but I prefer UNIX. — Tom Christaensen",
    "Any program that runs right is obsolete.",
    "A list is only as strong as its weakest link. — Donald Knuth",
    "Feature: A bug with seniority.",
    "Computers make very fast, very accurate mistakes.",
    '<script>alert("This should not be displayed in a browser alert box.");</script>',
    "フレームワークのベンチマーク",
)
EXTRA = "Additional fortune added at request time."
START = ("<!DOCTYPE html><html><head><title>Fortunes</title></head><body>"
         "<table><tr><th>id</th><th>message</th></tr>")
END = "</table></body></html>"


def fortunes():
    rows = list(enumerate(MESSAGES, 1))
    rows.append((0, EXTRA))
    rows.sort(key=lambda row: row[1])
    return (START + "".join(
        f"<tr><td>{i}</td><td>{html.escape(msg)}</td></tr>" for i, msg in rows
    ) + END).encode()


HELLO = "Hello, World!"
RESPONSES = {
    "/plaintext": ("text/plain", HELLO.encode()),
    "/json": ("application/json", json.dumps({"message": HELLO}, separators=(",", ":")).encode()),
    "/fortunes": ("text/html; charset=utf-8", fortunes()),
}
SHA256 = {p: hashlib.sha256(body).hexdigest() for p, (_, body) in RESPONSES.items()}


def matches_body(path, body):
    return hashlib.sha256(body).hexdigest() == SHA256[path]


def verify_negative_input():
    return all(matches_body(path, body) and not matches_body(path, body[:-1])
               for path, (_, body) in RESPONSES.items())


if __name__ == "__main__":
    print(json.dumps(SHA256))
