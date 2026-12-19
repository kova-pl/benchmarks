"""Offline fixtures for the JSON and expression workloads."""
import argparse
import json
from pathlib import Path
import shutil

FILES = {"canada": "canada_like.json", "twitter": "twitter_like.json",
         "citm_catalog": "citm_like.json", "ast-eval": "expressions.txt"}


def canada(n):
    features = []
    for i in range(6 * n):
        x = -140 + i % 80
        y = 46 + i % 25
        ring = [[x + j * .006321, y + (j * 17 % 31) * .000543]
                for j in range(64)]
        ring += [[x + j * .006321, y + .201234] for j in reversed(range(64))]
        ring.append(ring[0])
        features.append(dict(type="Feature", properties={"id": i},
                             geometry=dict(type="Polygon", coordinates=[ring])))
    return dict(type="FeatureCollection", features=features)


def twitter(n):
    return dict(statuses=[
        dict(id=700000000000000000 + i, lang="ja",
             text=f'雪 ☃️ "café" \\home\\{i}\n#東京 #json 🚀' + '\n' * (i % 3),
             user=dict(id=i, name=f"Zoë {i}", verified=i % 4 == 0),
             entities=dict(hashtags=[dict(text="東京", indices=[22, 25]),
                                     dict(text="json", indices=[26, 31])]))
        for i in range(90 * n)])


def citm(n):
    events, performances = {}, []
    for i in range(55 * n):
        key = 100000 + i
        events[str(key)] = dict(id=key, name=f"Concert {i}", topicIds=[i, i+1])
        performances.append(dict(
            eventId=key, id=key * 2, start=1400000000000 + i,
            prices=[dict(amount=1000 + i * 7 + j, seatCategoryId=j,
                         audienceSubCategoryId=11) for j in range(2)],
            seatCategories=[dict(seatCategoryId=1, areas=[
                dict(areaId=i, blockIds=[i, i+1, i+2])])]))
    return dict(events=events, performances=performances,
                seatCategoryNames={"1": "Balcony", "0": "Floor"})


def expressions(count):
    for i in range(count):
        a, b, c, d = str(10000 + (i * 7919) % 10000)[1:]
        yield f"L+{a}*{b}{c}?<x*{d}5+x{c}-*x{b}{a}"


def generate(out, scale="default", corpus_dir=None):
    out = Path(out)
    out.mkdir(parents=True, exist_ok=True)
    small = scale == "small"
    for make in (canada, twitter, citm):
        key = "citm_catalog" if make is citm else make.__name__
        dest = out / FILES[key]
        if corpus_dir:
            shutil.copyfile(Path(corpus_dir) / (key + ".json"), dest)
        else:
            data = make(1 if small else 64)
            dest.write_bytes(json.dumps(data, ensure_ascii=False, separators=(",", ":")).encode())
    lines = expressions(500 if small else 10000)
    (out / FILES["ast-eval"]).write_bytes("".join(s + "\n" for s in lines).encode())


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--out", type=Path, default=Path("."))
    parser.add_argument("--scale", choices=["small", "default"], default="default")
    parser.add_argument("--corpus-dir", type=Path)
    generate(**vars(parser.parse_args()))
