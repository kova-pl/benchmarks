"""Independent projections and expression interpreter for T1G."""
import json
from pathlib import Path
import struct
import sys
import tempfile


def checksum(values):
    h = 14695981039346656037
    for value in values:
        for byte in struct.pack("<q", value):
            h = ((h ^ byte) * 1099511628211) % (1 << 64)
    return h


def points(coords):
    if isinstance(coords[0], list):
        for group in coords:
            yield from points(group)
    else:
        yield coords


def canada(doc):
    count = total = 0
    west, south, east, north = 180, 90, -180, -90
    for f in doc["features"]:
        geom = f["geometry"]
        count += len(geom["coordinates"]) if geom["type"] == "MultiPolygon" else 1
        for x, y in points(geom["coordinates"]):
            west, south = min(west, x), min(south, y)
            east, north = max(east, x), max(north, y)
            total += 1
    return [count, total, *(int(v * 1e6 + (-.5 if v < 0 else .5))
                            for v in (west, south, east, north))]


def twitter(doc):
    posts = doc["statuses"]
    texts = [p["text"] for p in posts]
    return [len(posts), sum(p["user"]["verified"] for p in posts),
            sum(len(t.encode()) for t in texts),
            sum(t.count(c) for t in texts for c in '\n"\\')]


def citm(doc):
    shows = doc["performances"]
    prices = [p["amount"] for s in shows for p in s["prices"]]
    return [len(doc["events"]), len(shows), len(prices), sum(prices)]


def evaluate(line):
    stream = iter(line)

    def read(x):
        op = next(stream)
        if op.isdigit():
            return int(op)
        if op == "x":
            return x
        a = read(x)
        b = read(a if op == "L" else x)
        if op == "?":
            c = read(x)
            return b if a else c
        return {"L": b, "+": a+b, "-": a-b, "*": a*b, "<": int(a < b)}[op]

    result = read(0)
    if next(stream, None) is not None:
        raise ValueError(line)
    return result


def expected(root):
    from gen_corpora import FILES

    result = {}
    for name, project in zip(FILES, (canada, twitter, citm)):
        result[name] = checksum(project(json.loads((root / FILES[name]).read_bytes())))
    lines = (root / FILES["ast-eval"]).read_bytes().splitlines()
    result["ast-eval"] = checksum(evaluate(line.decode()) for line in lines)
    return result


def verify_negative_input():
    try:
        evaluate("+12x")
    except ValueError:
        return True
    return False


if __name__ == "__main__":
    if len(sys.argv) > 1:
        print(json.dumps(expected(Path(sys.argv[1]))))
    else:
        from gen_corpora import generate

        with tempfile.TemporaryDirectory() as tmp:
            generate(Path(tmp), "small")
            print(json.dumps(expected(Path(tmp))))
