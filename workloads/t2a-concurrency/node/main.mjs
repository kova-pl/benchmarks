const MASK64 = (1n << 64n) - 1n;

class Checksum {
    count = 0;
    sum = 0n;
    xor = 0n;

    add(value) {
        this.count++;
        this.sum = (this.sum + value) & MASK64;
        this.xor ^= value;
    }

    merge(other) {
        this.count += other.count;
        this.sum = (this.sum + other.sum) & MASK64;
        this.xor ^= other.xor;
    }
}

function mix(value) {
    value = (value + 0x9E3779B97F4A7C15n) & MASK64;
    value = ((value ^ (value >> 30n)) * 0xBF58476D1CE4E5B9n) & MASK64;
    value = ((value ^ (value >> 27n)) * 0x94D049BB133111EBn) & MASK64;
    return value ^ (value >> 31n);
}

async function fanOut(tasks) {
    let release;
    const start = new Promise(resolve => { release = resolve; });
    const results = Array.from({length: tasks}, async (_, id) => {
        await start;
        let value = BigInt(id);
        for (let round = 0; round < 4; round++) {
            value = mix(value);
        }
        return value;
    });
    release();

    const total = new Checksum();
    for (const value of await Promise.all(results)) {
        total.add(value);
    }
    return total;
}

class BoundedQueue {
    #readers = [];
    #writers = [];
    #head = 0;
    #size = 0;
    #closed = false;
    #values;

    constructor(capacity) {
        this.#values = new Array(capacity);
    }

    #push(value) {
        this.#values[(this.#head + this.#size) % this.#values.length] = value;
        this.#size++;
    }

    send(value) {
        if (this.#closed) throw new Error("send on a closed queue");
        if (this.#readers.length) {
            this.#readers.shift()(value);
        } else if (this.#size < this.#values.length) {
            this.#push(value);
        } else {
            return new Promise(resolve => { this.#writers.push({value, resolve}); });
        }
    }

    recv() {
        if (this.#size) {
            const value = this.#values[this.#head];
            this.#values[this.#head] = undefined;
            this.#head = (this.#head + 1) % this.#values.length;
            this.#size--;
            if (this.#writers.length) {
                const writer = this.#writers.shift();
                this.#push(writer.value);
                writer.resolve();
            }
            return value;
        }
        if (!this.#closed) {
            return new Promise(resolve => { this.#readers.push(resolve); });
        }
    }

    close() {
        // Producers have joined, so only receivers can be waiting.
        this.#closed = true;
        for (const resolve of this.#readers.splice(0)) {
            resolve(undefined);
        }
    }
}

async function pipeline(count, producers, consumers, capacity) {
    const messages = new BoundedQueue(capacity);
    const readers = Array.from({length: consumers}, async () => {
        const local = new Checksum();
        for (let value; (value = await messages.recv()) !== undefined;) {
            local.add(value);
        }
        return local;
    });
    const writers = Array.from({length: producers}, async (_, id) => {
        for (let item = id; item < count; item += producers) {
            await messages.send(mix(BigInt(item)));
        }
    });

    await Promise.all(writers);
    messages.close();
    const total = new Checksum();
    for (const local of await Promise.all(readers)) {
        total.merge(local);
    }
    return total;
}

function number(raw, minimum) {
    const value = Number(raw);
    if (!/^\d+$/.test(raw) || !Number.isInteger(value) || value < minimum || value > 2147483647) {
        throw new Error("invalid benchmark parameter");
    }
    return value;
}

const [phase, count, ...options] = process.argv.slice(2);
const start = process.hrtime.bigint();
let total;
if (phase === "fan-out" && count !== undefined && options.length === 0) {
    total = await fanOut(number(count, 0));
} else if (phase === "pipeline" && options.length === 3) {
    total = await pipeline(number(count, 0), ...options.map(value => number(value, 1)));
} else {
    throw new Error("usage: fan-out TASKS | pipeline MESSAGES PRODUCERS CONSUMERS CAPACITY");
}
const ns = process.hrtime.bigint() - start;
process.stdout.write([total.count, total.sum, total.xor, ns].join(" ") + "\n");
if (process.env.BENCH_T2A_RSS_HANDSHAKE === "1") {
    for await (const _ of process.stdin) break;
}
