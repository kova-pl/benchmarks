// T2-B Rust Wasm32 reference: deterministic CRC32 + numeric transform over 1 MiB.
#![no_std]

#[panic_handler]
fn panic(_info: &core::panic::PanicInfo) -> ! {
    loop {}
}

const BUFFER_BYTES: usize = 1_048_576;
const MIX_MUL: u64 = 6364136223846793005;
const MIX_ADD: u64 = 1442695040888963407;
const FNV_MUL: u64 = 1099511628211;
const SEED: u64 = 0x13198a2e03707344;

static mut BUFFER: [u8; BUFFER_BYTES] = [0; BUFFER_BYTES];

#[no_mangle]
pub extern "C" fn buffer_ptr() -> *const u8 {
    core::ptr::addr_of!(BUFFER) as *const u8
}

#[no_mangle]
pub extern "C" fn buffer_len() -> usize {
    BUFFER_BYTES
}

#[no_mangle]
pub extern "C" fn compute(base: *const u8, length: usize, passes: usize) -> i64 {
    let bytes = unsafe { core::slice::from_raw_parts(base, length) };
    let mut table = [0u32; 256];
    for n in 0..256 {
        let mut c = n as u32;
        for _ in 0..8 {
            c = if c & 1 != 0 {
                0xedb88320 ^ (c >> 1)
            } else {
                c >> 1
            };
        }
        table[n] = c;
    }
    let mut crc = 0xffffffffu32;
    let mut state = SEED;
    let mut checksum = 0u64;
    for p in 0..passes {
        for i in 0..length {
            let byte = bytes[i];
            crc = table[((crc ^ byte as u32) & 255) as usize] ^ (crc >> 8);
            state = state
                .wrapping_mul(MIX_MUL)
                .wrapping_add(MIX_ADD)
                .wrapping_add((p * length + i) as u64);
            checksum ^= state;
            checksum = checksum
                .wrapping_mul(FNV_MUL)
                .wrapping_add((crc as u64) ^ ((byte as u64) << 32));
        }
    }
    (checksum ^ state ^ (crc as u64) ^ ((passes * length) as u64)) as i64
}
