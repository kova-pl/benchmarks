#![forbid(unsafe_code)]
//! T3 C250K High-Density Idle Connection & Topic Pub/Sub Fan-Out Server — Safe Rust stdlib.

use std::env;
use std::fs;
use std::io::{BufRead, BufReader, ErrorKind, Read, Write};
use std::net::{TcpListener, TcpStream};
use std::path::PathBuf;
use std::sync::atomic::{AtomicBool, Ordering};
use std::sync::{Arc, Mutex};
use std::thread;
use std::time::Duration;

const MASK30: i64 = (1i64 << 30) - 1;

struct IdleSlot {
    stream: TcpStream,
    buf: Vec<u8>,
}

struct SharedHub {
    stop: AtomicBool,
    topics: [Mutex<Vec<TcpStream>>; 4],
    idle_conns: Mutex<Vec<IdleSlot>>,
}

fn handle_idle_poller(hub: Arc<SharedHub>) {
    let mut tmp = [0u8; 128];
    while !hub.stop.load(Ordering::Relaxed) {
        let mut did_work = false;
        if let Ok(mut list) = hub.idle_conns.lock() {
            let mut i = 0usize;
            while i < list.len() {
                let mut remove_slot = false;
                match list[i].stream.read(&mut tmp) {
                    Ok(0) => {
                        remove_slot = true;
                        did_work = true;
                    }
                    Ok(n) => {
                        did_work = true;
                        list[i].buf.extend_from_slice(&tmp[..n]);
                        while let Some(pos) = list[i].buf.iter().position(|&b| b == b'\n') {
                            let line_bytes: Vec<u8> = list[i].buf.drain(..=pos).collect();
                            let line = String::from_utf8_lossy(&line_bytes);
                            let clean = line.trim();
                            if let Some(rest) = clean.strip_prefix("PING ") {
                                let seed = rest.trim().parse::<i64>().unwrap_or(0);
                                let dg = ((seed * 257) + 13) & MASK30;
                                let resp = format!("PONG {dg}\n");
                                let _ = list[i].stream.set_nonblocking(false);
                                if list[i].stream.write_all(resp.as_bytes()).is_err() {
                                    remove_slot = true;
                                    break;
                                }
                                let _ = list[i].stream.set_nonblocking(true);
                            }
                        }
                    }
                    Err(e) if e.kind() == ErrorKind::WouldBlock => {}
                    Err(_) => {
                        remove_slot = true;
                    }
                }
                if remove_slot {
                    list.swap_remove(i);
                } else {
                    i += 1;
                }
            }
        }
        if !did_work {
            thread::sleep(Duration::from_micros(500));
        }
    }
}

fn process_pub_loop(
    mut reader: BufReader<TcpStream>,
    mut writer: TcpStream,
    bound_port: u16,
    hub: Arc<SharedHub>,
) {
    loop {
        let mut raw = String::new();
        match reader.read_line(&mut raw) {
            Ok(0) | Err(_) => return,
            Ok(_) => {}
        }
        let line = raw.trim();
        if line.is_empty() {
            continue;
        }
        if let Some(rest) = line.strip_prefix("PUB ") {
            let parts: Vec<&str> = rest.split_whitespace().collect();
            if parts.len() != 3 {
                return;
            }
            let tidx = (parts[0].parse::<i64>().unwrap_or(0) & 3) as usize;
            let seq = parts[1].parse::<i64>().unwrap_or(0);
            let seed = parts[2].parse::<i64>().unwrap_or(0);
            let dg = (((tidx as i64) * 131071) + (seq * 40503) + ((seed * 6789) & MASK30) + 29) & MASK30;
            let frame = format!("MSG {tidx} {seq} {dg}\n");
            if let Ok(mut subs) = hub.topics[tidx].lock() {
                subs.retain_mut(|s| s.write_all(frame.as_bytes()).is_ok());
            }
            let ack = format!("ACK {seq} {dg}\n");
            if writer.write_all(ack.as_bytes()).is_err() {
                return;
            }
        } else if line == "SHUTDOWN" {
            hub.stop.store(true, Ordering::SeqCst);
            let _ = writer.write_all(b"BYE\n");
            for t in &hub.topics {
                if let Ok(mut subs) = t.lock() {
                    subs.clear();
                }
            }
            if let Ok(mut idles) = hub.idle_conns.lock() {
                idles.clear();
            }
            let _ = TcpStream::connect(("127.0.0.1", bound_port));
            return;
        } else if let Some(rest) = line.strip_prefix("PING ") {
            let seed = rest.trim().parse::<i64>().unwrap_or(0);
            let dg = ((seed * 257) + 13) & MASK30;
            if writer.write_all(format!("PONG {dg}\n").as_bytes()).is_err() {
                return;
            }
        }
    }
}

fn handle_initial(stream: TcpStream, bound_port: u16, hub: Arc<SharedHub>) {
    let _ = stream.set_nodelay(true);
    let Ok(mut writer) = stream.try_clone() else { return };
    let mut reader = BufReader::new(stream);
    let mut first = String::new();
    if reader.read_line(&mut first).unwrap_or(0) == 0 {
        return;
    }
    let line = first.trim();
    if let Some(cid) = line.strip_prefix("IDLE ") {
        if writer.write_all(format!("OK IDLE {cid}\n").as_bytes()).is_err() {
            return;
        }
        let leftover = reader.buffer().to_vec();
        let inner = reader.into_inner();
        let _ = inner.set_nonblocking(true);
        if let Ok(mut list) = hub.idle_conns.lock() {
            list.push(IdleSlot {
                stream: inner,
                buf: leftover,
            });
        }
    } else if let Some(t_str) = line.strip_prefix("SUB ") {
        let tidx = (t_str.trim().parse::<i64>().unwrap_or(0) & 3) as usize;
        let inner = reader.into_inner();
        if let Ok(mut subs) = hub.topics[tidx].lock() {
            subs.push(inner);
        }
        let _ = writer.write_all(format!("OK SUB {tidx}\n").as_bytes());
    } else if let Some(rest) = line.strip_prefix("PUB ") {
        let parts: Vec<&str> = rest.split_whitespace().collect();
        if parts.len() == 3 {
            let tidx = (parts[0].parse::<i64>().unwrap_or(0) & 3) as usize;
            let seq = parts[1].parse::<i64>().unwrap_or(0);
            let seed = parts[2].parse::<i64>().unwrap_or(0);
            let dg = (((tidx as i64) * 131071) + (seq * 40503) + ((seed * 6789) & MASK30) + 29) & MASK30;
            let frame = format!("MSG {tidx} {seq} {dg}\n");
            if let Ok(mut subs) = hub.topics[tidx].lock() {
                subs.retain_mut(|s| s.write_all(frame.as_bytes()).is_ok());
            }
            if writer.write_all(format!("ACK {seq} {dg}\n").as_bytes()).is_err() {
                return;
            }
            let hub_clone = Arc::clone(&hub);
            thread::spawn(move || {
                process_pub_loop(reader, writer, bound_port, hub_clone);
            });
        }
    } else if line == "SHUTDOWN" {
        hub.stop.store(true, Ordering::SeqCst);
        let _ = writer.write_all(b"BYE\n");
        let _ = TcpStream::connect(("127.0.0.1", bound_port));
    }
}

fn main() {
    let mut host = "127.0.0.1".to_string();
    let mut port = 0u16;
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
            "--port-dir" if ai + 1 < argv.len() => {
                port_dir = Some(PathBuf::from(&argv[ai + 1]));
                ai += 2;
            }
            _ => ai += 1,
        }
    }

    let listener = TcpListener::bind((host.as_str(), port)).expect("bind c250k server");
    let bound_port = listener.local_addr().expect("local addr").port();

    if let Some(dir) = port_dir {
        let _ = fs::create_dir_all(&dir);
        let _ = fs::write(dir.join("ready.port"), format!("{bound_port}\n"));
    }
    println!("READY {bound_port}");

    let hub = Arc::new(SharedHub {
        stop: AtomicBool::new(false),
        topics: [
            Mutex::new(Vec::new()),
            Mutex::new(Vec::new()),
            Mutex::new(Vec::new()),
            Mutex::new(Vec::new()),
        ],
        idle_conns: Mutex::new(Vec::new()),
    });

    let poller_hub = Arc::clone(&hub);
    let poller = thread::spawn(move || handle_idle_poller(poller_hub));

    while !hub.stop.load(Ordering::SeqCst) {
        match listener.accept() {
            Ok((stream, _)) => {
                if hub.stop.load(Ordering::SeqCst) {
                    break;
                }
                handle_initial(stream, bound_port, Arc::clone(&hub));
            }
            Err(_) => break,
        }
    }

    let _ = poller.join();
}
