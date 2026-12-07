use std::env;
use std::process;
use std::time::Instant;

const MASK64: u64 = u64::MAX;
const SEED: u64 = 0x9E37_79B9_7F4A_7C15;

const SHA256_IV: [u32; 8] = [
    0x6A09_E667, 0xBB67_AE85, 0x3C6E_F372, 0xA54F_F53A,
    0x510E_527F, 0x9B05_688C, 0x1F83_D9AB, 0x5BE0_CD19,
];

const SHA256_K: [u32; 64] = [
    0x428A_2F98, 0x7137_4491, 0xB5C0_FBCF, 0xE9B5_DBA5,
    0x3956_C25B, 0x59F1_11F1, 0x923F_82A4, 0xAB1C_5ED5,
    0xD807_AA98, 0x1283_5B01, 0x2431_85BE, 0x550C_7DC3,
    0x72BE_5D74, 0x80DE_B1FE, 0x9BDC_06A7, 0xC19B_F174,
    0xE49B_69C1, 0xEFBE_4786, 0x0FC1_9DC6, 0x240C_A1CC,
    0x2DE9_2C6F, 0x4A74_84AA, 0x5CB0_A9DC, 0x76F9_88DA,
    0x983E_5152, 0xA831_C66D, 0xB003_27C8, 0xBF59_7FC7,
    0xC6E0_0BF3, 0xD5A7_9147, 0x06CA_6351, 0x1429_2967,
    0x27B7_0A85, 0x2E1B_2138, 0x4D2C_6DFC, 0x5338_0D13,
    0x650A_7354, 0x766A_0ABB, 0x81C2_C92E, 0x9272_2C85,
    0xA2BF_E8A1, 0xA81A_664B, 0xC24B_8B70, 0xC76C_51A3,
    0xD192_E819, 0xD699_0624, 0xF40E_3585, 0x106A_A070,
    0x19A4_C116, 0x1E37_6C08, 0x2748_774C, 0x34B0_BCB5,
    0x391C_0CB3, 0x4ED8_AA4A, 0x5B9C_CA4F, 0x682E_6FF3,
    0x748F_82EE, 0x78A5_636F, 0x84C8_7814, 0x8CC7_0208,
    0x90BE_FFFA, 0xA450_6CEB, 0xBEF9_A3F7, 0xC671_78F2,
];

const BLAKE_PERMUTATION: [usize; 16] = [2, 6, 3, 10, 7, 0, 4, 13, 1, 11, 12, 5, 9, 14, 15, 8];

#[derive(Clone, Copy)]
struct Params {
    numeric_rounds: usize,
    sort_keys: usize,
    hash_bytes: usize,
    vm_ops: usize,
}

fn scale_params(name: &str) -> Option<Params> {
    match name {
        "small" => Some(Params {
            numeric_rounds: 20_000,
            sort_keys: 20_000,
            hash_bytes: 1 << 20,
            vm_ops: 100_000,
        }),
        "default" => Some(Params {
            numeric_rounds: 1_000_000,
            sort_keys: 200_000,
            hash_bytes: 8 << 20,
            vm_ops: 1_000_000,
        }),
        _ => None,
    }
}

#[inline(always)]
fn mix64(mut value: u64) -> u64 {
    value ^= value >> 30;
    value = value.wrapping_mul(0xBF58_476D_1CE4_E5B9);
    value ^= value >> 27;
    value = value.wrapping_mul(0x94D0_49BB_1331_11EB);
    value ^ (value >> 31)
}

#[inline(always)]
fn xorshift64star(mut value: u64) -> u64 {
    value ^= value << 13;
    value ^= value >> 7;
    value ^= value << 17;
    value.wrapping_mul(0x2545_F491_4F6C_DD1D)
}

fn numeric_checksum(rounds: usize) -> u64 {
    let mut matrix_a = [0u64; 64];
    let mut matrix_b = [0u64; 64];
    for i in 0..64 {
        matrix_a[i] = mix64(SEED ^ (i as u64).wrapping_mul(0xA24B_AED4_963E_E407));
        matrix_b[i] = mix64(SEED ^ 0x9FB2_1C65_1E98_DF25 ^ (i as u64).wrapping_mul(0xC2B2_AE3D_27D4_EB4F));
    }

    let mut state = SEED ^ 0x243F_6A88_85A3_08D3;
    let mut fnv = 0xCBF2_9CE4_8422_2325;
    let mut sip = 0x736F_6D65_7073_6575;
    let mut dot_acc = 0u64;

    for _ in 0..rounds {
        state = xorshift64star(state);
        fnv = (fnv ^ state).wrapping_mul(0x0000_0100_0000_01B3);
        sip = (sip ^ state ^ state.rotate_left(17)).rotate_left(13);
        sip = sip.wrapping_mul(0x9E37_79B9_7F4A_7C15);

        let row = ((state >> 32) & 7) as usize;
        let col = ((state >> 40) & 7) as usize;
        let mut dot = 0u64;
        for k in 0..8 {
            dot = dot.wrapping_add(matrix_a[row * 8 + k].wrapping_mul(matrix_b[k * 8 + col]));
        }

        matrix_a[((state >> 48) & 63) as usize] ^= dot ^ fnv;
        matrix_b[((state >> 56) & 63) as usize] ^= dot.rotate_left(29) ^ sip;
        dot_acc = dot_acc.wrapping_add(dot);
    }

    let mut acc = mix64(state ^ fnv ^ sip ^ dot_acc);
    for i in 0..64 {
        acc = mix64(acc ^ matrix_a[i] ^ matrix_b[i].rotate_left(7));
    }
    acc
}

fn quicksort(values: &mut [i64]) {
    let mut stack = vec![(0isize, values.len() as isize - 1)];
    while let Some((mut lo, mut hi)) = stack.pop() {
        while lo < hi {
            let pivot = values[(lo + (hi - lo) / 2) as usize];
            let mut store = lo;
            for scan in lo..hi {
                if values[scan as usize] < pivot {
                    values.swap(store as usize, scan as usize);
                    store += 1;
                }
            }
            values.swap(store as usize, hi as usize);

            if store - lo > hi - store {
                if store > lo {
                    stack.push((lo, store - 1));
                }
                lo = store + 1;
            } else {
                if store < hi {
                    stack.push((store + 1, hi));
                }
                hi = store - 1;
            }
        }
    }
}

fn sift_down(values: &mut [i64], root: usize, end: usize) {
    let mut root = root;
    while root * 2 + 1 <= end {
        let mut child = root * 2 + 1;
        if child + 1 <= end && values[child] < values[child + 1] {
            child += 1;
        }
        if values[root] < values[child] {
            values.swap(root, child);
            root = child;
        } else {
            return;
        }
    }
}

fn heapsort(values: &mut [i64]) {
    let count = values.len();
    if count < 2 {
        return;
    }
    let mut start = (count - 2) / 2;
    loop {
        sift_down(values, start, count - 1);
        if start == 0 {
            break;
        }
        start -= 1;
    }
    let mut end = count - 1;
    while end > 0 {
        values.swap(0, end);
        sift_down(values, 0, end - 1);
        end -= 1;
    }
}

fn fold_sorted(seed: u64, values: &[i64]) -> u64 {
    let mut acc = mix64(seed ^ 0xA076_1D64_78BD_642F);
    for &value in values {
        acc = mix64(acc ^ mix64(value as u64));
    }
    mix64(acc ^ values.len() as u64)
}

fn sort_checksum(keys: usize) -> u64 {
    let mut state = SEED ^ 0xE703_7ED1_A0B4_28DB;
    let mut quick_values = vec![0i64; keys];
    let mut heap_values = vec![0i64; keys];
    for i in 0..keys {
        state = xorshift64star(state);
        quick_values[i] = state as i64;
        heap_values[i] = state as i64;
    }
    quicksort(&mut quick_values);
    heapsort(&mut heap_values);
    let equal = quick_values == heap_values;
    let quick_fold = fold_sorted(SEED ^ 0x8EBC_6AF0_9C88_C6E3, &quick_values);
    let heap_fold = fold_sorted(SEED ^ 0x5899_65CC_7537_4CC3, &heap_values);
    mix64(quick_fold ^ heap_fold.rotate_left(29) ^ u64::from(equal))
}

#[inline(always)]
fn rotr32(value: u32, bits: u32) -> u32 {
    value.rotate_right(bits)
}

fn sha256_block(state: &mut [u32; 8], block: &[u8]) {
    let mut schedule = [0u32; 64];
    for i in 0..16 {
        let p = i * 4;
        schedule[i] = u32::from_be_bytes([block[p], block[p + 1], block[p + 2], block[p + 3]]);
    }
    for i in 16..64 {
        let x = schedule[i - 15];
        let y = schedule[i - 2];
        let s0 = rotr32(x, 7) ^ rotr32(x, 18) ^ (x >> 3);
        let s1 = rotr32(y, 17) ^ rotr32(y, 19) ^ (y >> 10);
        schedule[i] = schedule[i - 16]
            .wrapping_add(s0)
            .wrapping_add(schedule[i - 7])
            .wrapping_add(s1);
    }

    let mut a = state[0];
    let mut b = state[1];
    let mut c = state[2];
    let mut d = state[3];
    let mut e = state[4];
    let mut f = state[5];
    let mut g = state[6];
    let mut h = state[7];
    for i in 0..64 {
        let s1 = rotr32(e, 6) ^ rotr32(e, 11) ^ rotr32(e, 25);
        let choose = (e & f) ^ (!e & g);
        let t1 = h
            .wrapping_add(s1)
            .wrapping_add(choose)
            .wrapping_add(SHA256_K[i])
            .wrapping_add(schedule[i]);
        let s0 = rotr32(a, 2) ^ rotr32(a, 13) ^ rotr32(a, 22);
        let majority = (a & b) ^ (a & c) ^ (b & c);
        let t2 = s0.wrapping_add(majority);
        h = g;
        g = f;
        f = e;
        e = d.wrapping_add(t1);
        d = c;
        c = b;
        b = a;
        a = t1.wrapping_add(t2);
    }
    state[0] = state[0].wrapping_add(a);
    state[1] = state[1].wrapping_add(b);
    state[2] = state[2].wrapping_add(c);
    state[3] = state[3].wrapping_add(d);
    state[4] = state[4].wrapping_add(e);
    state[5] = state[5].wrapping_add(f);
    state[6] = state[6].wrapping_add(g);
    state[7] = state[7].wrapping_add(h);
}

fn sha256_digest(data: &[u8]) -> [u32; 8] {
    let mut state = SHA256_IV;
    let full_blocks = data.len() / 64;
    for block_index in 0..full_blocks {
        sha256_block(&mut state, &data[block_index * 64..(block_index + 1) * 64]);
    }
    let mut tail = Vec::with_capacity(128);
    tail.extend_from_slice(&data[full_blocks * 64..]);
    tail.push(0x80);
    if tail.len() > 56 {
        tail.resize(64, 0);
        sha256_block(&mut state, &tail);
        tail.clear();
    }
    tail.resize(56, 0);
    tail.extend_from_slice(&((data.len() as u64) * 8).to_be_bytes());
    sha256_block(&mut state, &tail);
    state
}

#[inline(always)]
fn blake3_g(v: &mut [u32; 16], a: usize, b: usize, c: usize, d: usize, x: u32, y: u32) {
    v[a] = v[a].wrapping_add(v[b]).wrapping_add(x);
    v[d] = rotr32(v[d] ^ v[a], 16);
    v[c] = v[c].wrapping_add(v[d]);
    v[b] = rotr32(v[b] ^ v[c], 12);
    v[a] = v[a].wrapping_add(v[b]).wrapping_add(y);
    v[d] = rotr32(v[d] ^ v[a], 8);
    v[c] = v[c].wrapping_add(v[d]);
    v[b] = rotr32(v[b] ^ v[c], 7);
}

fn blake3_compress(chaining: &[u32; 8], block: &[u8], counter: u64) -> [u32; 8] {
    let mut message = [0u32; 16];
    for i in 0..16 {
        let p = i * 4;
        message[i] = (block[p] as u32)
            | ((block[p + 1] as u32) << 8)
            | ((block[p + 2] as u32) << 16)
            | ((block[p + 3] as u32) << 24);
    }
    let mut v = [
        chaining[0], chaining[1], chaining[2], chaining[3],
        chaining[4], chaining[5], chaining[6], chaining[7],
        SHA256_IV[0], SHA256_IV[1], SHA256_IV[2], SHA256_IV[3],
        counter as u32, (counter >> 32) as u32, 64, 0,
    ];
    for round_index in 0..7 {
        blake3_g(&mut v, 0, 4, 8, 12, message[0], message[1]);
        blake3_g(&mut v, 1, 5, 9, 13, message[2], message[3]);
        blake3_g(&mut v, 2, 6, 10, 14, message[4], message[5]);
        blake3_g(&mut v, 3, 7, 11, 15, message[6], message[7]);
        blake3_g(&mut v, 0, 5, 10, 15, message[8], message[9]);
        blake3_g(&mut v, 1, 6, 11, 12, message[10], message[11]);
        blake3_g(&mut v, 2, 7, 8, 13, message[12], message[13]);
        blake3_g(&mut v, 3, 4, 9, 14, message[14], message[15]);
        if round_index != 6 {
            let previous = message;
            for i in 0..16 {
                message[i] = previous[BLAKE_PERMUTATION[i]];
            }
        }
    }
    let mut output = [0u32; 8];
    for i in 0..8 {
        output[i] = v[i] ^ v[i + 8];
    }
    output
}

fn blake3_style_digest(data: &[u8]) -> [u32; 8] {
    let mut chaining = SHA256_IV;
    for block_index in 0..(data.len() / 64) {
        let offset = block_index * 64;
        chaining = blake3_compress(&chaining, &data[offset..offset + 64], block_index as u64);
    }
    chaining
}

fn deterministic_bytes(size: usize) -> Vec<u8> {
    let mut data = vec![0u8; size];
    for (i, value) in data.iter_mut().enumerate() {
        *value = ((i ^ (i >> 7) ^ (i * 13)) & 255) as u8;
    }
    data
}

fn hash_checksum(size: usize) -> u64 {
    let data = deterministic_bytes(size);
    let sha = sha256_digest(&data);
    let blake = blake3_style_digest(&data);
    let mut acc = SEED ^ 0x3C79_AC49_2BA7_B653;
    for word in sha {
        acc = mix64(acc ^ (word as u64));
    }
    for word in blake {
        acc = mix64(acc ^ (word as u64) ^ 0x94D0_49BB_1331_11EB);
    }
    mix64(acc ^ size as u64)
}

fn vm_checksum(ops: usize) -> u64 {
    let mut state = SEED ^ 0xDB4F_0B91_75AE_2165;
    let mut code = [0u64; 1024];
    for word in code.iter_mut() {
        state = xorshift64star(state);
        *word = state;
    }
    let mut regs = [0u64; 16];
    let mut memory = [0u64; 256];
    let mut pc = 0usize;

    for _ in 0..ops {
        let inst = code[pc];
        pc = (pc + 1) & 1023;
        let op = (inst & 15) as usize;
        let a = ((inst >> 4) & 15) as usize;
        let b = ((inst >> 8) & 15) as usize;
        let shift = ((inst >> 12) & 63) as u32;
        let imm = (inst >> 16) & 0xFFFF;
        match op {
            0 => regs[a] = regs[a].wrapping_add(regs[b]),
            1 => regs[a] = regs[a].wrapping_sub(regs[b]),
            2 => regs[a] ^= regs[b],
            3 => regs[a] &= regs[b],
            4 => regs[a] |= regs[b],
            5 => regs[a] = regs[a].wrapping_mul(regs[b]),
            6 => regs[a] = regs[a].rotate_left(shift),
            7 => regs[a] = regs[a].wrapping_shl(shift),
            8 => regs[a] >>= shift,
            9 => regs[a] = mix64(regs[a] ^ regs[b] ^ imm),
            10 => regs[a] = memory[(b as u64 + imm) as usize & 255],
            11 => memory[(b as u64 + imm) as usize & 255] = regs[a] & 255,
            12 => {
                let temp = regs[a];
                regs[a] = regs[b];
                regs[b] = temp;
            }
            13 => regs[a] ^= MASK64,
            14 => {
                if regs[b] != 0 {
                    pc = (pc + (regs[a] & 31) as usize + (imm & 31) as usize) & 1023;
                }
            }
            _ => regs[a] = regs[a].wrapping_add(imm),
        }
    }

    let mut acc = SEED ^ 0xD6E8_FEB8_6659_FD93;
    for value in regs {
        acc = mix64(acc ^ value);
    }
    for value in memory {
        acc = mix64(acc ^ value);
    }
    mix64(acc ^ ops as u64 ^ pc as u64)
}

#[inline(always)]
fn combine(numeric: u64, sort: u64, hashing: u64, vm: u64) -> u64 {
    mix64(mix64(numeric ^ sort.rotate_left(17)) ^ mix64(hashing ^ vm.rotate_left(33)))
}

fn signed_hex(value: u64) -> String {
    format!("0x{value:016x}")
}

fn main() {
    let args: Vec<String> = env::args().collect();
    let scale_name = args
        .iter()
        .position(|arg| arg == "--scale")
        .and_then(|index| args.get(index + 1))
        .map(String::as_str)
        .unwrap_or("default");
    let Some(params) = scale_params(scale_name) else {
        eprintln!("invalid scale: {scale_name}");
        process::exit(2);
    };
    let phase = args
        .iter()
        .position(|arg| arg == "--phase")
        .and_then(|index| args.get(index + 1))
        .map(String::as_str)
        .unwrap_or("all");

    if phase == "numeric" {
        let started = Instant::now();
        let checksum = numeric_checksum(params.numeric_rounds);
        println!("{} {}", signed_hex(checksum), started.elapsed().as_nanos());
    } else if phase == "sort" {
        let started = Instant::now();
        let checksum = sort_checksum(params.sort_keys);
        println!("{} {}", signed_hex(checksum), started.elapsed().as_nanos());
    } else if phase == "hash" {
        let started = Instant::now();
        let checksum = hash_checksum(params.hash_bytes);
        println!("{} {}", signed_hex(checksum), started.elapsed().as_nanos());
    } else if phase == "vm" {
        let started = Instant::now();
        let checksum = vm_checksum(params.vm_ops);
        println!("{} {}", signed_hex(checksum), started.elapsed().as_nanos());
    } else {
        let total_started = Instant::now();
        let numeric_started = Instant::now();
        let numeric = numeric_checksum(params.numeric_rounds);
        let numeric_ns = numeric_started.elapsed().as_nanos() as u64;
        let sort_started = Instant::now();
        let sort = sort_checksum(params.sort_keys);
        let sort_ns = sort_started.elapsed().as_nanos() as u64;
        let hash_started = Instant::now();
        let hashing = hash_checksum(params.hash_bytes);
        let hash_ns = hash_started.elapsed().as_nanos() as u64;
        let vm_started = Instant::now();
        let vm = vm_checksum(params.vm_ops);
        let vm_ns = vm_started.elapsed().as_nanos() as u64;
        let total_ns = total_started.elapsed().as_nanos() as u64;
        println!(
            "{{\"checksum\":\"{}\",\"checksum_hex\":\"{}\",\"elapsed_ns\":{},\"phases\":{{\"hash\":\"{}\",\"numeric\":\"{}\",\"sort\":\"{}\",\"vm\":\"{}\"}},\"phase_ns\":{{\"hash\":{},\"numeric\":{},\"sort\":{},\"vm\":{}}}}}",
            combine(numeric, sort, hashing, vm) as i64,
            signed_hex(combine(numeric, sort, hashing, vm)),
            total_ns,
            signed_hex(hashing),
            signed_hex(numeric),
            signed_hex(sort),
            signed_hex(vm),
            hash_ns,
            numeric_ns,
            sort_ns,
            vm_ns,
        );
    }
}
