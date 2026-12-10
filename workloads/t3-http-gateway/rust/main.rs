#![forbid(unsafe_code)]
//! T3 HTTP/1.1 + H2-Frame Gateway with Bearer HMAC Auth, OTLP JSON Transform, and I-2 Observability Toggle — Safe Rust stdlib.

use std::env;
use std::fs;
use std::io::{BufRead, BufReader, Read, Write};
use std::net::{TcpListener, TcpStream};
use std::path::PathBuf;
use std::sync::atomic::{AtomicBool, AtomicU64, Ordering};
use std::sync::{Arc, Mutex};
use std::thread;
use std::time::{Duration, Instant};

const MASK30: i64 = (1i64 << 30) - 1;
const HMAC_SECRET: &[u8] = b"kova-gw-hmac-key-2026";
const VALID_TOKEN: &[u8] = b"kova-gw-v1-prod-token-9f8e7d6c";

struct ObsState {
    spans_recorded: AtomicU64,
    total_latency_ns: AtomicU64,
    ring: Mutex<Vec<String>>,
}

fn keyed_hmac_fnv32(secret: &[u8], message: &[u8]) -> u32 {
    let mut key_blk = [0u8; 64];
    let cap = secret.len().min(64);
    key_blk[..cap].copy_from_slice(&secret[..cap]);

    let mut ih: u32 = 0x811c_9dc5;
    for i in 0..64 {
        ih = (ih ^ ((key_blk[i] ^ 0x36) as u32)).wrapping_mul(0x0100_0193);
    }
    for &b in message {
        ih = (ih ^ (b as u32)).wrapping_mul(0x0100_0193);
    }

    let mut oh: u32 = 0x811c_9dc5;
    for i in 0..64 {
        oh = (oh ^ ((key_blk[i] ^ 0x5c) as u32)).wrapping_mul(0x0100_0193);
    }
    for b in ih.to_le_bytes() {
        oh = (oh ^ (b as u32)).wrapping_mul(0x0100_0193);
    }
    oh
}

fn extract_json_str<'a>(body: &'a str, key: &str) -> Option<&'a str> {
    let pat = format!("\"{key}\":\"");
    let start = body.find(&pat)? + pat.len();
    let end = start + body[start..].find('"')?;
    Some(&body[start..end])
}

fn extract_json_int(body: &str, key: &str) -> Option<i64> {
    let pat = format!("\"{key}\":");
    let start = body.find(&pat)? + pat.len();
    let digits: String = body[start..].chars().take_while(|c| c.is_ascii_digit()).collect();
    if digits.is_empty() {
        None
    } else {
        digits.parse::<i64>().ok()
    }
}

fn handle_otlp(body: &str) -> (u16, String) {
    let Some(svc) = extract_json_str(body, "service") else {
        return (400, "{\"error\":\"missing service\"}".to_string());
    };
    let Some(dur) = extract_json_int(body, "duration_us") else {
        return (400, "{\"error\":\"missing duration_us\"}".to_string());
    };
    let Some(attrs) = extract_json_int(body, "attrs") else {
        return (400, "{\"error\":\"missing attrs\"}".to_string());
    };
    if dur < 0 || attrs < 0 {
        return (400, "{\"error\":\"negative metric\"}".to_string());
    }
    let digest = ((dur * 40503) + (attrs * 97) + ((svc.len() as i64) * 31) + 19) & MASK30;
    let shard = digest & 15;
    (
        200,
        format!("{{\"accepted\":true,\"route\":\"otlp\",\"shard\":{shard},\"digest\":{digest}}}"),
    )
}

fn hex_nibble(b: u8) -> Option<u8> {
    match b {
        b'0'..=b'9' => Some(b - b'0'),
        b'a'..=b'f' => Some(b - b'a' + 10),
        b'A'..=b'F' => Some(b - b'A' + 10),
        _ => None,
    }
}

fn decode_hex(s: &str) -> Option<Vec<u8>> {
    let bytes = s.trim().as_bytes();
    if bytes.len() < 18 || bytes.len() % 2 != 0 {
        return None;
    }
    let mut out = Vec::with_capacity(bytes.len() / 2);
    for pair in bytes.chunks_exact(2) {
        let hi = hex_nibble(pair[0])?;
        let lo = hex_nibble(pair[1])?;
        out.push((hi << 4) | lo);
    }
    Some(out)
}

fn handle_h2_frame(body: &str) -> (u16, String) {
    let Some(raw) = decode_hex(body) else {
        return (400, "{\"error\":\"bad hex\"}".to_string());
    };
    let len24 = ((raw[0] as usize) << 16) | ((raw[1] as usize) << 8) | (raw[2] as usize);
    let ftype = raw[3] as i64;
    let stream_id = (((raw[5] & 0x7f) as i64) << 24)
        | ((raw[6] as i64) << 16)
        | ((raw[7] as i64) << 8)
        | (raw[8] as i64);
    if (ftype != 0 && ftype != 1) || stream_id <= 0 || (stream_id & 1) == 0 || 9 + len24 != raw.len() {
        return (400, "{\"error\":\"invalid h2 envelope\"}".to_string());
    }
    let mut pxor = 0i64;
    for &b in &raw[9..] {
        pxor = ((pxor * 3) ^ (b as i64)) & 0xffff;
    }
    let digest = ((stream_id * 6789) + ((len24 as i64) * 257) + (ftype * 53) + (pxor * 17)) & MASK30;
    (
        200,
        format!("{{\"accepted\":true,\"route\":\"h2\",\"stream\":{stream_id},\"digest\":{digest}}}"),
    )
}

fn write_http_response(stream: &mut TcpStream, status: u16, body: &str, keep_alive: bool) -> std::io::Result<()> {
    let reason = match status {
        200 => "OK",
        400 => "Bad Request",
        401 => "Unauthorized",
        _ => "Not Found",
    };
    let conn_hdr = if keep_alive { "keep-alive" } else { "close" };
    let resp = format!(
        "HTTP/1.1 {status} {reason}\r\nContent-Type: application/json\r\nContent-Length: {}\r\nConnection: {conn_hdr}\r\n\r\n{body}",
        body.len()
    );
    stream.write_all(resp.as_bytes())?;
    stream.flush()
}

fn serve_client(
    stream: TcpStream,
    stop: Arc<AtomicBool>,
    obs_enabled: bool,
    obs_mode: String,
    expected_mac: u32,
    obs: Arc<ObsState>,
) {
    let _ = stream.set_read_timeout(Some(Duration::from_secs(5)));
    let Ok(mut writer) = stream.try_clone() else { return };
    let mut reader = BufReader::new(stream);

    loop {
        let mut req_line = String::new();
        match reader.read_line(&mut req_line) {
            Ok(0) | Err(_) => return,
            Ok(_) => {}
        }
        let parts: Vec<&str> = req_line.trim().split_whitespace().collect();
        if parts.len() < 2 {
            return;
        }
        let method = parts[0];
        let path = parts[1];

        let mut content_len = 0usize;
        let mut auth_val = String::new();
        let mut keep_alive = true;
        loop {
            let mut hline = String::new();
            if reader.read_line(&mut hline).unwrap_or(0) == 0 {
                return;
            }
            if hline == "\r\n" || hline == "\n" {
                break;
            }
            if let Some((k, v)) = hline.split_once(':') {
                let kl = k.trim().to_ascii_lowercase();
                let vt = v.trim();
                if kl == "content-length" {
                    content_len = vt.parse().unwrap_or(0);
                } else if kl == "authorization" {
                    auth_val = vt.to_string();
                } else if kl == "connection" && vt.eq_ignore_ascii_case("close") {
                    keep_alive = false;
                }
            }
        }

        let mut body_buf = vec![0u8; content_len];
        if content_len > 0 && reader.read_exact(&mut body_buf).is_err() {
            return;
        }
        let body_str = String::from_utf8_lossy(&body_buf);

        let mut trigger_stop = false;
        let (status, resp_body) = if method == "GET" && path == "/healthz" {
            (200, format!("{{\"ok\":true,\"obs\":\"{obs_mode}\"}}"))
        } else if method == "GET" && path == "/obs/stats" {
            let sp = obs.spans_recorded.load(Ordering::Relaxed);
            (200, format!("{{\"obs\":\"{obs_mode}\",\"spans\":{sp}}}"))
        } else if method == "POST" && path == "/admin/shutdown" {
            trigger_stop = true;
            keep_alive = false;
            (200, "{\"shutdown\":true}".to_string())
        } else {
            let t0 = obs_enabled.then(Instant::now);
            let authed = auth_val
                .strip_prefix("Bearer ")
                .map(|tok| keyed_hmac_fnv32(HMAC_SECRET, tok.as_bytes()) == expected_mac)
                .unwrap_or(false);
            let out = if !authed {
                (401, "{\"error\":\"unauthorized\"}".to_string())
            } else if method == "POST" && path == "/v1/otlp/traces" {
                handle_otlp(&body_str)
            } else if method == "POST" && path == "/v1/h2-frame" {
                handle_h2_frame(&body_str)
            } else {
                (404, "{\"error\":\"not found\"}".to_string())
            };
            if let Some(started) = t0 {
                let elapsed = started.elapsed().as_nanos() as u64;
                let seq = obs.spans_recorded.fetch_add(1, Ordering::Relaxed) + 1;
                obs.total_latency_ns.fetch_add(elapsed, Ordering::Relaxed);
                let line = format!(
                    "{{\"level\":\"info\",\"msg\":\"gw_request\",\"route\":\"{path}\",\"status\":{},\"latency_ns\":{elapsed},\"seq\":{seq}}}",
                    out.0
                );
                if let Ok(mut ring) = obs.ring.lock() {
                    let slot = (seq as usize) & 1023;
                    ring[slot] = line;
                }
            }
            out
        };

        if write_http_response(&mut writer, status, &resp_body, keep_alive).is_err() {
            return;
        }
        if trigger_stop {
            stop.store(true, Ordering::SeqCst);
            return;
        }
        if !keep_alive {
            return;
        }
    }
}

fn main() {
    let mut host = "127.0.0.1".to_string();
    let mut port = 0u16;
    let mut obs_mode = env::var("BENCH_T3_OBS_MODE").unwrap_or_else(|_| "off".to_string());
    let mut port_dir: Option<PathBuf> = None;

    let argv: Vec<String> = env::args().collect();
    let mut ai = 1usize;
    while ai < argv.len() {
        match argv[ai].as_str() {
            "--host" if ai + 1 < argv.len() => {
                host = argv[ai + 1].clone();
                ai += 2;
            }
            "--port" if ai + 1 < argv.len() => {
                port = argv[ai + 1].parse().unwrap_or(0);
                ai += 2;
            }
            "--obs" if ai + 1 < argv.len() => {
                obs_mode = argv[ai + 1].clone();
                ai += 2;
            }
            "--port-dir" if ai + 1 < argv.len() => {
                port_dir = Some(PathBuf::from(&argv[ai + 1]));
                ai += 2;
            }
            _ => ai += 1,
        }
    }

    let obs_enabled = obs_mode == "prod-standard";
    let expected_mac = keyed_hmac_fnv32(HMAC_SECRET, VALID_TOKEN);

    let listener = TcpListener::bind((host.as_str(), port)).expect("bind gateway");
    listener.set_nonblocking(true).expect("nonblocking listener");
    let bound_port = listener.local_addr().expect("local addr").port();

    if let Some(dir) = port_dir {
        let _ = fs::create_dir_all(&dir);
        let _ = fs::write(dir.join("ready.port"), format!("{bound_port}\n"));
    }
    println!("READY {bound_port}");

    let stop = Arc::new(AtomicBool::new(false));
    let obs = Arc::new(ObsState {
        spans_recorded: AtomicU64::new(0),
        total_latency_ns: AtomicU64::new(0),
        ring: Mutex::new(vec![String::new(); 1024]),
    });

    let mut handles = Vec::new();
    while !stop.load(Ordering::SeqCst) {
        match listener.accept() {
            Ok((stream, _)) => {
                let _ = stream.set_nonblocking(false);
                let _ = stream.set_nodelay(true);
                let st = Arc::clone(&stop);
                let ob = Arc::clone(&obs);
                let md = obs_mode.clone();
                handles.push(thread::spawn(move || {
                    serve_client(stream, st, obs_enabled, md, expected_mac, ob);
                }));
            }
            Err(e) if e.kind() == std::io::ErrorKind::WouldBlock => {
                thread::sleep(Duration::from_millis(1));
            }
            Err(_) => break,
        }
    }
    for h in handles {
        let _ = h.join();
    }
}
