use std::time::Instant;

type Node = Option<(usize, usize)>;
fn tree(pool: &mut Vec<Node>, d: usize) -> usize {
    let children = if d == 0 {
        None
    } else {
        Some((tree(pool, d - 1), tree(pool, d - 1)))
    };
    pool.push(children);
    pool.len() - 1
}
fn check(pool: &[Node], root: usize) -> usize {
    match pool[root] {
        None => 1,
        Some((l, r)) => 1 + check(pool, l) + check(pool, r),
    }
}
fn trees(depth: usize) -> usize {
    let mut batch = Vec::with_capacity(1 << (depth + 5));
    let stretch = tree(&mut batch, depth + 1);
    let mut total = check(&batch, stretch);
    batch.clear();
    let mut live = Vec::with_capacity(1 << (depth + 1));
    let root = tree(&mut live, depth);
    for d in (4..=depth).step_by(2) {
        for _ in 0..1 << (depth - d + 4) {
            let item = tree(&mut batch, d);
            total += check(&batch, item);
        }
        batch.clear();
    }
    total + check(&live, root)
}
fn fannkuch(n: usize) -> (i64, i64) {
    let mut perm = [0, 1, 2, 3, 4, 5, 6, 7, 8, 9, 10];
    let mut count = [0; 11];
    let (mut sum, mut best, mut sign) = (0, 0, 1);
    loop {
        let mut p = perm;
        let mut flips = 0;
        while p[0] != 0 {
            let end = p[0];
            p[..=end].reverse();
            flips += 1;
        }
        sum += sign * flips;
        sign = -sign;
        best = best.max(flips);
        let mut k = 1;
        while k < n {
            perm[..=k].rotate_left(1);
            count[k] += 1;
            if count[k] <= k {
                break;
            }
            count[k] = 0;
            k += 1;
        }
        if k == n {
            return (sum, best);
        }
    }
}

struct Body {
    x: [f64; 3],
    v: [f64; 3],
    mass: f64,
}
fn nbody(steps: usize) -> i64 {
    let mut p = [
        Body {
            x: [0.0, 0.0, 0.0],
            v: [0.0, 0.0, 0.0],
            mass: 39.47841760435743,
        },
        Body {
            x: [4.841431442464721, -1.1603200440274284, -0.10362204447112311],
            v: [0.606326392995832, 2.81198684491626, -0.02521836165988763],
            mass: 0.03769367487038949,
        },
        Body {
            x: [8.34336671824458, 4.124798564124305, -0.4035234171143214],
            v: [
                -1.0107743461787924,
                1.8256623712304119,
                0.008415761376584154,
            ],
            mass: 0.011286326131968767,
        },
        Body {
            x: [
                12.894369562139131,
                -15.111151401698631,
                -0.22330757889265573,
            ],
            v: [
                1.0827910064415354,
                0.8687130181696082,
                -0.010832637401363636,
            ],
            mass: 0.0017237240570597112,
        },
        Body {
            x: [15.379697114850917, -25.919314609987964, 0.17925877295037118],
            v: [0.979090732243898, 0.5946989986476762, -0.034755955504078104],
            mass: 0.0020336868699246304,
        },
    ];
    for k in 0..3 {
        let momentum: f64 = p[1..].iter().map(|b| b.v[k] * b.mass).sum();
        p[0].v[k] = -momentum / p[0].mass;
    }
    let mut energy = 0.0;
    for step in 0..=steps {
        for i in 0..5 {
            let (a, rest) = p[i..].split_first_mut().unwrap();
            for b in rest {
                let delta: [f64; 3] = std::array::from_fn(|k| a.x[k] - b.x[k]);
                let r2: f64 = delta.iter().map(|x| x * x).sum();
                if step == steps {
                    energy -= a.mass * b.mass / r2.sqrt();
                    continue;
                }
                let mag = 0.01 / (r2 * r2.sqrt());
                for (k, x) in delta.iter().enumerate() {
                    a.v[k] -= x * b.mass * mag;
                    b.v[k] += x * a.mass * mag;
                }
            }
            for (x, v) in a.x.iter_mut().zip(a.v) {
                if step == steps {
                    energy += 0.5 * a.mass * v * v;
                } else {
                    *x += 0.01 * v;
                }
            }
        }
    }
    (energy * 1e9) as i64
}
fn multiply(src: &[f64], dst: &mut [f64], transpose: bool) {
    for (i, out) in dst.iter_mut().enumerate() {
        let mut sum = 0.0;
        for (j, x) in src.iter().enumerate() {
            let s = i + j;
            let row = if transpose { j } else { i };
            sum += x / (s * (s + 1) / 2 + row + 1) as f64;
        }
        *out = sum;
    }
}
fn spectral(n: usize) -> i64 {
    let mut u = vec![1.0; n];
    let mut v = vec![0.0; n];
    let mut tmp = vec![0.0; n];
    for _ in 0..10 {
        multiply(&u, &mut tmp, false);
        multiply(&tmp, &mut v, true);
        multiply(&v, &mut tmp, false);
        multiply(&tmp, &mut u, true);
    }
    let uv: f64 = u.iter().zip(&v).map(|(x, y)| x * y).sum();
    let vv: f64 = v.iter().map(|y| y * y).sum();
    ((uv / vv).sqrt() * 1e9) as i64
}
const OFFSET: u64 = 14695981039346656037;
fn fold(h: u64, v: u64) -> u64 {
    (h ^ v).wrapping_mul(1099511628211)
}
fn extension(dst: &mut Vec<u8>, mut n: usize) {
    if n >= 15 {
        n -= 15;
        while n >= 255 {
            dst.push(255);
            n -= 255;
        }
        dst.push(n as u8);
    }
}
fn compress(data: &[u8]) -> Vec<u8> {
    let mut table = vec![usize::MAX; 65536];
    let mut dst = Vec::with_capacity(data.len());
    let (mut i, mut anchor) = (0, 0);
    loop {
        let (mut m, mut distance) = (4, 0);
        if i + 12 <= data.len() {
            let w = u32::from_le_bytes(data[i..i + 4].try_into().unwrap());
            let key = (w.wrapping_mul(2654435761) >> 16) as usize;
            let prev = std::mem::replace(&mut table[key], i);
            if prev == usize::MAX || i - prev > 65535 || data[prev..prev + 4] != data[i..i + 4] {
                i += 1;
                continue;
            }
            distance = i - prev;
            while i + m < data.len() - 5 && data[i + m] == data[prev + m] {
                m += 1;
            }
        } else {
            i = data.len();
        }
        let lit = i - anchor;
        dst.push((lit.min(15) * 16 + (m - 4).min(15)) as u8);
        extension(&mut dst, lit);
        dst.extend_from_slice(&data[anchor..i]);
        if i == data.len() {
            return dst;
        }
        dst.extend_from_slice(&(distance as u16).to_le_bytes());
        extension(&mut dst, m - 4);
        i += m;
        anchor = i;
    }
}
fn length(src: &mut &[u8], mut n: usize) -> usize {
    if n == 15 {
        loop {
            let b = src[0];
            *src = &src[1..];
            n += b as usize;
            if b != 255 {
                break;
            }
        }
    }
    n
}
fn decompress(mut src: &[u8], size: usize) -> Vec<u8> {
    let mut dst = Vec::with_capacity(size);
    while !src.is_empty() {
        let token = src[0] as usize;
        src = &src[1..];
        let lit = length(&mut src, token >> 4);
        dst.extend_from_slice(&src[..lit]);
        src = &src[lit..];
        if src.is_empty() {
            break;
        }
        let distance = u16::from_le_bytes([src[0], src[1]]) as usize;
        src = &src[2..];
        for _ in 0..4 + length(&mut src, token & 15) {
            dst.push(dst[dst.len() - distance]);
        }
    }
    dst
}
fn block(size: usize) -> u64 {
    let mut data = Vec::with_capacity(size);
    for i in 0..(size / 64) as u32 {
        data.extend_from_slice(&i.to_le_bytes());
        data.extend_from_slice(
            b"The swift fox crosses the river. {\"type\":\"event\",\"ok\":true}\n",
        );
    }
    let packed = compress(&data);
    let decoded = decompress(&packed, size);
    assert!(data == decoded);
    let h = decoded.into_iter().map(u64::from).fold(OFFSET, fold);
    fold(fold(OFFSET, packed.len() as u64), h)
}
fn main() {
    let args: Vec<_> = std::env::args().skip(1).collect();
    let (depth, n, steps, dim, size) = if args == ["--scale", "small"] {
        (12, 9, 100000, 250, 262144)
    } else if args.is_empty() || args == ["--scale", "default"] {
        (16, 11, 5000000, 2000, 4194304)
    } else {
        std::process::exit(2)
    };
    let start = Instant::now();
    let t = trees(depth);
    let b = start.elapsed().as_nanos();
    let (f, best) = fannkuch(n);
    let c = start.elapsed().as_nanos();
    let e = nbody(steps);
    let d = start.elapsed().as_nanos();
    let s = spectral(dim);
    let g = start.elapsed().as_nanos();
    let lz = block(size);
    let end = start.elapsed().as_nanos();
    let checksum = [t as u64, f as u64, best as u64, e as u64, s as u64, lz]
        .into_iter()
        .fold(OFFSET, fold);
    println!(
        r#"METRICS {{"wall_ns":{end},"binary_trees_ns":{b},"fannkuch_ns":{},"nbody_ns":{},"spectral_ns":{},"lz4_ns":{},"lz4_mib_s":{:.3},"binary_trees":{t},"fannkuch":{f},"max_flips":{best},"nbody":{e},"spectral":{s},"lz4":{lz}}}"#,
        c - b,
        d - c,
        g - d,
        end - g,
        size as f64 * 1e9 / (end - g) as f64 / 1048576.0
    );
    println!("{checksum}");
}
