"""Independent reference calculations for the two fixed CLBG input sizes."""
import argparse
import json
import math

MASK = (1 << 64) - 1
PRIME = 1099511628211
OFFSET = 14695981039346656037
TEXT = b'The swift fox crosses the river. {"type":"event","ok":true}\n'
PLANETS = [
    [0., 0., 0., 0., 0., 0., 1.],
    [4.84143144246472090, -1.16032004402742839, -0.103622044471123109,
     0.00166007664274403694, 0.00769901118419740425, -0.0000690460016972063023, 0.000954791938424326609],
    [8.34336671824457987, 4.12479856412430479, -0.403523417114321381,
     -0.00276742510726862411, 0.00499852801234917238, 0.0000230417297573763929, 0.000285885980666130812],
    [12.8943695621391310, -15.1111514016986312, -0.223307578892655734,
     0.00296460137564761618, 0.00237847173959480950, -0.0000296589568540237556, 0.0000436624404335156298],
    [15.3796971148509165, -25.9193146099879641, 0.179258772950371181,
     0.00268067772490389322, 0.00162824170038242295, -0.0000951592254519715870, 0.0000515138902046611451],
]


def nbody(steps):
    solar = 4 * math.pi * math.pi
    bodies = [p[:3] + [v * 365.24 for v in p[3:6]] + [solar * p[6]] for p in PLANETS]
    for k in range(3, 6):
        bodies[0][k] = -sum(p[k] * p[6] for p in bodies) / solar
    pairs = [(a, b) for i, a in enumerate(bodies) for b in bodies[i+1:]]
    for _ in range(steps):
        for a, b in pairs:
            x, y, z = a[0]-b[0], a[1]-b[1], a[2]-b[2]
            r2 = x*x + y*y + z*z
            mag = 0.01 / (r2 * math.sqrt(r2))
            for k, d in enumerate((x, y, z), 3):
                a[k] -= d * b[6] * mag
                b[k] += d * a[6] * mag
        for a in bodies:
            for k in range(3):
                a[k] += 0.01 * a[k+3]
    energy = sum(0.5*p[6]*sum(v*v for v in p[3:6]) for p in bodies)
    energy -= sum(a[6]*b[6]/math.dist(a[:3], b[:3]) for a, b in pairs)
    return int(energy * 1e9)


def spectral(n):
    def ata(u):
        for transpose in (False, True):
            u = [sum(x / ((i+j)*(i+j+1)//2 + (j if transpose else i) + 1)
                     for j, x in enumerate(u)) for i in range(n)]
        return u
    u = [1.] * n
    for _ in range(10):
        v = ata(u)
        u = ata(v)
    return int(math.sqrt(sum(x*y for x, y in zip(u, v))/sum(y*y for y in v)) * 1e9)


def fannkuch(n):
    perm = list(range(n))
    count = [0] * n
    checksum = best = 0
    sign = 1
    while True:
        p = perm.copy()
        flips = 0
        while p[0]:
            end = p[0]+1
            p[:end] = p[:end][::-1]
            flips += 1
        checksum += sign * flips
        best = max(best, flips)
        sign = -sign
        for i in range(1, n):
            perm.insert(i, perm.pop(0))
            count[i] += 1
            if count[i] <= i:
                break
            count[i] = 0
        else:
            return checksum, best


def fold(values):
    h = OFFSET
    for value in values:
        h = ((h ^ value) * PRIME) & MASK
    return h


def block(size):
    # Count token, extension, literal and offset bytes independently of encoding.
    data = b''.join(i.to_bytes(4, 'little') + TEXT for i in range(size//64))
    table = {}
    length = anchor = i = 0
    while i + 12 <= size:
        word = int.from_bytes(data[i:i+4], 'little')
        key = (word * 2654435761 & 0xffffffff) >> 16
        prev = table.get(key, -65536)
        table[key] = i
        if i-prev > 65535 or data[prev:prev+4] != data[i:i+4]:
            i += 1
            continue
        m = 4
        while i+m < size-5 and data[i+m] == data[prev+m]:
            m += 1
        literals = i-anchor
        length += 3 + literals + (literals+240)//255 + (m-4+240)//255
        anchor = i = i+m
    return length + 1 + size-anchor + (size-anchor+240)//255, fold(data)


def calculate(small):
    return (fannkuch(9 if small else 11), nbody(100000 if small else 5000000),
            spectral(250 if small else 2000), block(262144 if small else 4194304))


REFERENCE = {
    "small": ((8629, 30), -169079859, 1274223866, (20548, 5064773669284149029)),
    "default": ((556355, 51), -169083133, 1274224152, (327810, 10792622181270412069)),
}


def expected(scale, recompute=False):
    depth = {"small": 12, "default": 16}[scale]
    trees = (2 << (depth+1)) - 1 + (2 << depth) - 1
    trees += sum(((2 << d)-1) << (depth-d+4) for d in range(4, depth+1, 2))
    pair, energy, norm, lz = calculate(scale == "small") if recompute else REFERENCE[scale]
    checks = dict(binary_trees=trees, fannkuch=pair[0], max_flips=pair[1],
                  nbody=energy, spectral=norm, lz4=fold(lz))
    return dict(checks, checksum=fold(checks.values()))


def verify_negative_input():
    try:
        expected("invalid-scale")
    except KeyError:
        return True
    return False


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--scale", choices=REFERENCE, default="default")
    parser.add_argument("--recompute", action="store_true")
    args = parser.parse_args()
    print(json.dumps(expected(args.scale, args.recompute)))
