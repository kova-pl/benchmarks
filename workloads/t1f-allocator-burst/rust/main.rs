use std::env;

extern "C" {
    fn bench_now() -> i64;
    fn bench_begin();
    fn bench_sample(ns: i64);
    fn bench_phase(index: i64);
    fn bench_end();
    fn bench_report(hash: u64);
    fn bench_read(hash: u64, data: *const u8, len: i64) -> u64;
}

fn fold(h: u64, buf: &[u8]) -> u64 {
    // The meter only reads the live slice during this call.
    unsafe { bench_read(h, buf.as_ptr(), buf.len() as i64) }
}

fn consume(mut h: u64, batch: Vec<Vec<u8>>) -> u64 {
    for item in batch {
        h = fold(h, &item);
    }
    h
}

fn main() {
    let args: Vec<_> = env::args().skip(1).collect();
    let n: usize = match args.as_slice() {
        [] => 4096,
        [flag, scale] if flag == "--scale" && scale == "small" => 256,
        [flag, scale] if flag == "--scale" && scale == "default" => 4096,
        _ => std::process::exit(2),
    };
    let source: Vec<u8> = (0..8388864).map(|i| i as u8).collect();
    let copy = |i: usize, len: usize| source[i % 256..i % 256 + len].to_vec();
    let node = |i: usize| copy(i, 64 + i * 48271 % 4033);
    let produce = |base| (0..32).map(|j| node(base + j)).collect();

    let mut h = 17;
    let b = n / 32;
    unsafe { bench_begin() };
    for i in 0..4 * n + b {
        let t = unsafe { bench_now() };
        let len = if (n..n + b).contains(&i) {
            4194304 + i * 48271 % 4194305
        } else {
            8192 + i * 48271 % 24577
        };
        h = fold(h, &copy(i, len));
        unsafe { bench_sample(bench_now() - t) };
        if i + 1 == n {
            unsafe { bench_phase(0) }
        }
        if i + 1 == n + b {
            unsafe { bench_phase(1) }
        }
    }
    unsafe {
        bench_phase(2);
        bench_end();
        bench_begin();
    }

    let mut ring: Vec<_> = (0..n).map(node).collect();
    let mut state = 17u64;
    for i in n..17 * n {
        let t = unsafe { bench_now() };
        state = (state * 1103515245 + 12345) & 0x3fffffff;
        let slot = (state >> 12) as usize % n;
        ring[slot] = node(i);
        h = fold(fold(h, &ring[slot]), &ring[(slot + 1) % n]);
        unsafe { bench_sample(bench_now() - t) };
    }
    unsafe { bench_phase(3) };
    h = consume(h, ring);
    unsafe {
        bench_end();
        bench_begin();
    }

    let mut kept = Vec::with_capacity(n);
    for i in 0..n {
        let t = unsafe { bench_now() };
        kept.push(node(10 * i));
        for j in 1..10 {
            h = fold(h, &node(10 * i + j));
        }
        unsafe { bench_sample(bench_now() - t) };
    }
    unsafe { bench_phase(4) };
    h = consume(h, kept);
    unsafe {
        bench_end();
        bench_begin();
    }

    for i in 0..n {
        let t = unsafe { bench_now() };
        h = consume(h, produce(32 * i));
        unsafe { bench_sample(bench_now() - t) };
    }
    unsafe {
        bench_phase(5);
        bench_end();
        bench_report(h);
    }
}
