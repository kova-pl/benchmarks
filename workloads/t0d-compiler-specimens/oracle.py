"""Reference computation for positive, signed 64-bit specimen checksums."""

import argparse

SIZES = {
    "empty-hello": (1, 1),
    "many-funcs": (200, 2000),
    "serde-dtos": (20, 150),
    "generics-matrix": (16, 80),
    "huge-match-fsm": (128, 512),
}
SCALES = ("small", "default")
MUTATIONS = ("none", "body", "sig")
MOD = 10**15 + 37


def size(specimen, scale):
    return SIZES[specimen][SCALES.index(scale)]


def checksum(specimen, scale="default", mutation="none"):
    n = size(specimen, scale)
    x = {"none": 20, "body": 21, "sig": 25}[mutation]
    if specimen == "empty-hello":
        return x
    if specimen == "huge-match-fsm":
        for _ in range(3 * n):
            arm = x % n
            x = (x * (31 + arm % 13) + arm * arm + 7) % MOD
        return x
    for i in range(n):
        if specimen == "serde-dtos":
            a, b = (x + i) % 10, (x // 10 + i) % 10
            value = 10 * a + b
        elif specimen == "generics-matrix":
            value = (x % 97 + i) * 3 + 1
        else:
            value = i + 1
        x = (131 * x + value) % MOD
    return x


def verify_negative_input():
    try:
        checksum("unknown-specimen")
    except KeyError:
        return True
    return False


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("specimen", choices=SIZES, nargs="?", default="many-funcs")
    parser.add_argument("--scale", choices=SCALES, default="default")
    parser.add_argument("--mutate", choices=MUTATIONS, default="none")
    args = parser.parse_args()
    print(checksum(args.specimen, args.scale, args.mutate))
