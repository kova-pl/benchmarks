use std::collections::VecDeque;
use std::io::{self, Read, Write};
use std::sync::{mpsc, Condvar, Mutex};
use std::{env, thread, time::Instant};

#[derive(Default)]
struct Checksum {
    count: u64,
    sum: u64,
    xor: u64,
}

impl Checksum {
    fn add(&mut self, value: u64) {
        self.count += 1;
        self.sum = self.sum.wrapping_add(value);
        self.xor ^= value;
    }

    fn merge(&mut self, other: Self) {
        self.count += other.count;
        self.sum = self.sum.wrapping_add(other.sum);
        self.xor ^= other.xor;
    }
}

fn mix(mut value: u64) -> u64 {
    value = value.wrapping_add(0x9E3779B97F4A7C15);
    value = (value ^ (value >> 30)).wrapping_mul(0xBF58476D1CE4E5B9);
    value = (value ^ (value >> 27)).wrapping_mul(0x94D049BB133111EB);
    value ^ (value >> 31)
}

fn fan_out(tasks: u64) -> Checksum {
    // Submit the whole wave, then use four scoped OS threads to execute it.
    let jobs = Mutex::new(
        (0..tasks)
            .map(|id| move || (0..4).fold(id, |value, _| mix(value)))
            .collect::<VecDeque<_>>(),
    );
    let (send, receive) = mpsc::sync_channel(tasks as usize);
    thread::scope(|scope| {
        for _ in 0..4 {
            scope.spawn(|| loop {
                let job = jobs.lock().unwrap().pop_front();
                let Some(job) = job else { break };
                send.send(job()).unwrap();
            });
        }
    });
    drop(send);

    let mut total = Checksum::default();
    for value in receive {
        total.add(value);
    }
    total
}

struct QueueState {
    values: VecDeque<u64>,
    closed: bool,
}

struct BoundedQueue {
    state: Mutex<QueueState>,
    readable: Condvar,
    writable: Condvar,
    capacity: usize,
}

impl BoundedQueue {
    fn new(capacity: usize) -> Self {
        Self {
            state: Mutex::new(QueueState {
                values: VecDeque::with_capacity(capacity),
                closed: false,
            }),
            readable: Condvar::new(),
            writable: Condvar::new(),
            capacity,
        }
    }

    fn send(&self, value: u64) {
        let mut state = self
            .writable
            .wait_while(self.state.lock().unwrap(), |state| {
                state.values.len() == self.capacity
            })
            .unwrap();
        state.values.push_back(value);
        self.readable.notify_one();
    }

    fn recv(&self) -> Option<u64> {
        let mut state = self
            .readable
            .wait_while(self.state.lock().unwrap(), |state| {
                state.values.is_empty() && !state.closed
            })
            .unwrap();
        let value = state.values.pop_front()?;
        self.writable.notify_one();
        Some(value)
    }

    fn close(&self) {
        // The last producer has joined. Readers can drain the channel and exit.
        let mut state = self.state.lock().unwrap();
        state.closed = true;
        self.readable.notify_all();
    }
}

fn pipeline(count: u64, producers: u64, consumers: u64, capacity: usize) -> Checksum {
    let messages = BoundedQueue::new(capacity);
    thread::scope(|scope| {
        let readers: Vec<_> = (0..consumers)
            .map(|_| {
                scope.spawn(|| {
                    let mut local = Checksum::default();
                    while let Some(value) = messages.recv() {
                        local.add(value);
                    }
                    local
                })
            })
            .collect();
        let writers: Vec<_> = (0..producers)
            .map(|id| {
                let messages = &messages;
                scope.spawn(move || {
                    let mut item = id;
                    while item < count {
                        messages.send(mix(item));
                        item += producers;
                    }
                })
            })
            .collect();

        for writer in writers {
            writer.join().unwrap();
        }
        messages.close();
        let mut total = Checksum::default();
        for reader in readers {
            total.merge(reader.join().unwrap());
        }
        total
    })
}

fn number(raw: &str, minimum: u64) -> u64 {
    match raw.parse() {
        Ok(value) if (minimum..=i32::MAX as u64).contains(&value) => value,
        _ => {
            eprintln!("invalid benchmark parameter: {raw}");
            std::process::exit(2);
        }
    }
}

fn main() {
    let args: Vec<_> = env::args().skip(1).collect();
    let start = Instant::now();
    let total = match args.as_slice() {
        [phase, tasks] if phase == "fan-out" => fan_out(number(tasks, 0)),
        [phase, count, producers, consumers, capacity] if phase == "pipeline" => pipeline(
            number(count, 0),
            number(producers, 1),
            number(consumers, 1),
            number(capacity, 1) as usize,
        ),
        _ => {
            eprintln!("usage: fan-out TASKS | pipeline MESSAGES PRODUCERS CONSUMERS CAPACITY");
            std::process::exit(2);
        }
    };
    let ns = start.elapsed().as_nanos();
    println!("{} {} {} {}", total.count, total.sum, total.xor, ns);
    if env::var("BENCH_T2A_RSS_HANDSHAKE").as_deref() == Ok("1") {
        io::stdout().flush().unwrap();
        io::stdin().read(&mut [0]).unwrap();
    }
}
