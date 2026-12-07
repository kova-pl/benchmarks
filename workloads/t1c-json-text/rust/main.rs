// T1-C JSON/text workload — Rust implementation.
//
// Zero crates; compile with: rustc --edition=2021 -O rust/main.rs -o t1c_rust
// Generates deterministic NDJSON, parses each record into typed structs,
// filters, projects, re-serializes canonically, and hashes the output.

use std::fmt::Write as _;
use std::io::Write as _;
use std::time::Instant;

const DEFAULT_RECORDS: usize = 10_000;
const DEFAULT_ROUNDS: usize = 5;
const FNV_OFFSET: u64 = 0xcbf2_9ce4_8422_2325;
const FNV_PRIME: u64 = 0x0000_0100_0000_01b3;
const REGIONS: [&str; 4] = ["us-east-1", "us-west-2", "eu-central-1", "ap-southeast-1"];

fn arg_value(name: &str, fallback: usize) -> usize {
    let mut args = std::env::args().skip(1);
    while let Some(arg) = args.next() {
        if arg == name {
            return args
                .next()
                .and_then(|value| value.parse::<usize>().ok())
                .unwrap_or(fallback);
        }
    }
    fallback
}

#[derive(Clone)]
struct Check {
    name: String,
    ok: bool,
}

#[derive(Clone)]
struct Record {
    id: u64,
    tenant: String,
    region: String,
    amount: u64,
    active: bool,
    tags: Vec<String>,
    checks: Vec<Check>,
    message: String,
}

fn build_record(index: usize) -> Record {
    let id = index as u64;
    let region = REGIONS[index % REGIONS.len()].to_string();
    let amount = (((index.wrapping_mul(48_271)) ^ (index << 7) ^ 0x5a5a) % 9000 + 100) as u64;
    let active = index % 5 != 0;
    let status = if active { "ok" } else { "skip" };
    let message = format!(
        "row {index}: said \"quoted\" and used \\ path C:\\tmp\\{index}\n\tstatus={status}"
    );
    Record {
        id,
        tenant: format!("tenant-{}", index % 97),
        region: region.clone(),
        amount,
        active,
        tags: vec![
            format!("tag-{}", (index * 3) % 17),
            format!("team-{}", index % 11),
            region,
        ],
        checks: vec![
            Check {
                name: "schema".to_string(),
                ok: index % 7 != 0,
            },
            Check {
                name: "policy".to_string(),
                ok: index % 13 != 0,
            },
        ],
        message,
    }
}

fn write_json_string(out: &mut String, text: &str) {
    out.push('"');
    for ch in text.chars() {
        match ch {
            '"' => out.push_str("\\\""),
            '\\' => out.push_str("\\\\"),
            '\n' => out.push_str("\\n"),
            '\t' => out.push_str("\\t"),
            '\r' => out.push_str("\\r"),
            '\u{08}' => out.push_str("\\b"),
            '\u{0c}' => out.push_str("\\f"),
            c if c <= '\u{1f}' => {
                let _ = write!(out, "\\u{:04x}", c as u32);
            }
            c => out.push(c),
        }
    }
    out.push('"');
}

fn record_to_json(record: &Record) -> String {
    let mut out = String::with_capacity(320);
    out.push_str("{\"id\":");
    let _ = write!(out, "{}", record.id);
    out.push_str(",\"tenant\":");
    write_json_string(&mut out, &record.tenant);
    out.push_str(",\"region\":");
    write_json_string(&mut out, &record.region);
    out.push_str(",\"amount\":");
    let _ = write!(out, "{}", record.amount);
    out.push_str(",\"active\":");
    out.push_str(if record.active { "true" } else { "false" });
    out.push_str(",\"tags\":[");
    for (index, tag) in record.tags.iter().enumerate() {
        if index > 0 {
            out.push(',');
        }
        write_json_string(&mut out, tag);
    }
    out.push_str("],\"checks\":[");
    for (index, check) in record.checks.iter().enumerate() {
        if index > 0 {
            out.push(',');
        }
        out.push_str("{\"name\":");
        write_json_string(&mut out, &check.name);
        out.push_str(",\"ok\":");
        out.push_str(if check.ok { "true" } else { "false" });
        out.push('}');
    }
    out.push_str("],\"message\":");
    write_json_string(&mut out, &record.message);
    out.push('}');
    out
}

fn payload(records: usize) -> (String, Vec<String>) {
    let mut lines = Vec::with_capacity(records);
    for index in 0..records {
        lines.push(record_to_json(&build_record(index)));
    }
    let mut text = lines.join("\n");
    if !lines.is_empty() {
        text.push('\n');
    }
    (text, lines)
}

struct JsonReader<'a> {
    input: &'a [u8],
    pos: usize,
}

impl<'a> JsonReader<'a> {
    fn new(input: &'a str) -> Self {
        Self {
            input: input.as_bytes(),
            pos: 0,
        }
    }

    fn skip_ws(&mut self) {
        while self.pos < self.input.len()
            && matches!(self.input[self.pos], b' ' | b'\t' | b'\n' | b'\r')
        {
            self.pos += 1;
        }
    }

    fn error<T>(&self, detail: &str) -> Result<T, String> {
        Err(format!("{detail} at byte {}", self.pos))
    }

    fn expect(&mut self, byte: u8) -> Result<(), String> {
        self.skip_ws();
        if self.pos >= self.input.len() || self.input[self.pos] != byte {
            return self.error("unexpected byte");
        }
        self.pos += 1;
        Ok(())
    }

    fn take_literal(&mut self, literal: &[u8]) -> Result<(), String> {
        self.skip_ws();
        if !self.input[self.pos..].starts_with(literal) {
            return self.error("invalid literal");
        }
        self.pos += literal.len();
        Ok(())
    }

    fn read_bool(&mut self) -> Result<bool, String> {
        self.skip_ws();
        if self.input[self.pos..].starts_with(b"true") {
            self.pos += 4;
            Ok(true)
        } else if self.input[self.pos..].starts_with(b"false") {
            self.pos += 5;
            Ok(false)
        } else {
            self.error("expected boolean")
        }
    }

    fn read_u64(&mut self) -> Result<u64, String> {
        self.skip_ws();
        let start = self.pos;
        let mut value = 0u64;
        while self.pos < self.input.len() && self.input[self.pos].is_ascii_digit() {
            value = value
                .checked_mul(10)
                .and_then(|value| value.checked_add(u64::from(self.input[self.pos] - b'0')))
                .ok_or_else(|| format!("integer overflow at byte {start}"))?;
            self.pos += 1;
        }
        if self.pos == start {
            return self.error("expected integer");
        }
        Ok(value)
    }

    fn read_string(&mut self) -> Result<String, String> {
        self.skip_ws();
        if self.pos >= self.input.len() || self.input[self.pos] != b'"' {
            return self.error("expected string");
        }
        self.pos += 1;
        let mut out = String::new();
        while self.pos < self.input.len() {
            let byte = self.input[self.pos];
            self.pos += 1;
            match byte {
                b'"' => return Ok(out),
                b'\\' => {
                    if self.pos >= self.input.len() {
                        return self.error("truncated escape");
                    }
                    let escaped = self.input[self.pos];
                    self.pos += 1;
                    match escaped {
                        b'"' => out.push('"'),
                        b'\\' => out.push('\\'),
                        b'/' => out.push('/'),
                        b'b' => out.push('\u{08}'),
                        b'f' => out.push('\u{0c}'),
                        b'n' => out.push('\n'),
                        b'r' => out.push('\r'),
                        b't' => out.push('\t'),
                        b'u' => {
                            let mut code = self.read_hex4()?;
                            if (0xd800..=0xdbff).contains(&code) {
                                if !self.input[self.pos..].starts_with(b"\\u") {
                                    return self.error("unpaired surrogate");
                                }
                                self.pos += 2;
                                let low = self.read_hex4()?;
                                if !(0xdc00..=0xdfff).contains(&low) {
                                    return self.error("invalid low surrogate");
                                }
                                code = 0x10000 + ((code - 0xd800) << 10) + (low - 0xdc00);
                            }
                            let scalar =
                                char::from_u32(code).ok_or_else(|| "invalid scalar".to_string())?;
                            out.push(scalar);
                        }
                        _ => return self.error("invalid escape"),
                    }
                }
                byte if byte < 0x20 => return self.error("control byte in string"),
                byte if byte < 0x80 => out.push(char::from(byte)),
                _ => {
                    self.pos -= 1;
                    let rest = std::str::from_utf8(&self.input[self.pos..])
                        .map_err(|_| "invalid utf-8".to_string())?;
                    let ch = rest.chars().next().ok_or_else(|| "truncated utf-8".to_string())?;
                    out.push(ch);
                    self.pos += ch.len_utf8();
                }
            }
        }
        self.error("unterminated string")
    }

    fn read_hex4(&mut self) -> Result<u32, String> {
        if self.pos + 4 > self.input.len() {
            return self.error("truncated unicode escape");
        }
        let mut value = 0u32;
        for _ in 0..4 {
            let byte = self.input[self.pos];
            self.pos += 1;
            let digit = match byte {
                b'0'..=b'9' => u32::from(byte - b'0'),
                b'a'..=b'f' => u32::from(byte - b'a') + 10,
                b'A'..=b'F' => u32::from(byte - b'A') + 10,
                _ => return self.error("invalid unicode hex digit"),
            };
            value = value * 16 + digit;
        }
        Ok(value)
    }

    fn skip_value(&mut self) -> Result<(), String> {
        self.skip_ws();
        if self.pos >= self.input.len() {
            return self.error("expected value");
        }
        match self.input[self.pos] {
            b'"' => {
                self.read_string()?;
                Ok(())
            }
            b'{' => {
                self.expect(b'{')?;
                self.skip_ws();
                if self.pos < self.input.len() && self.input[self.pos] == b'}' {
                    self.pos += 1;
                    return Ok(());
                }
                loop {
                    self.read_string()?;
                    self.expect(b':')?;
                    self.skip_value()?;
                    self.skip_ws();
                    match self.input.get(self.pos) {
                        Some(b',') => self.pos += 1,
                        Some(b'}') => {
                            self.pos += 1;
                            return Ok(());
                        }
                        _ => return self.error("expected ',' or '}'"),
                    }
                }
            }
            b'[' => {
                self.expect(b'[')?;
                self.skip_ws();
                if self.pos < self.input.len() && self.input[self.pos] == b']' {
                    self.pos += 1;
                    return Ok(());
                }
                loop {
                    self.skip_value()?;
                    self.skip_ws();
                    match self.input.get(self.pos) {
                        Some(b',') => self.pos += 1,
                        Some(b']') => {
                            self.pos += 1;
                            return Ok(());
                        }
                        _ => return self.error("expected ',' or ']'"),
                    }
                }
            }
            b't' => self.take_literal(b"true"),
            b'f' => self.take_literal(b"false"),
            b'n' => self.take_literal(b"null"),
            b'-' | b'0'..=b'9' => {
                self.pos += 1;
                while self.pos < self.input.len()
                    && matches!(self.input[self.pos], b'0'..=b'9' | b'.' | b'e' | b'E' | b'+' | b'-')
                {
                    self.pos += 1;
                }
                Ok(())
            }
            _ => self.error("unexpected value"),
        }
    }

    fn expect_eof(&mut self) -> Result<(), String> {
        self.skip_ws();
        if self.pos != self.input.len() {
            return self.error("trailing bytes");
        }
        Ok(())
    }

    fn read_check(&mut self) -> Result<Check, String> {
        self.expect(b'{')?;
        let mut name = String::new();
        let mut ok = false;
        let mut name_set = false;
        let mut ok_set = false;
        loop {
            self.skip_ws();
            if self.pos < self.input.len() && self.input[self.pos] == b'}' {
                self.pos += 1;
                break;
            }
            let key = self.read_string()?;
            self.expect(b':')?;
            match key.as_str() {
                "name" => {
                    name = self.read_string()?;
                    name_set = true;
                }
                "ok" => {
                    ok = self.read_bool()?;
                    ok_set = true;
                }
                _ => self.skip_value()?,
            }
            self.skip_ws();
            match self.input.get(self.pos) {
                Some(b',') => self.pos += 1,
                Some(b'}') => {
                    self.pos += 1;
                    break;
                }
                _ => return self.error("expected ',' or '}' in check"),
            }
        }
        if !name_set || !ok_set {
            return self.error("missing check field");
        }
        Ok(Check { name, ok })
    }

    fn read_record(&mut self) -> Result<Record, String> {
        self.expect(b'{')?;
        let mut id = None;
        let mut tenant = None;
        let mut region = None;
        let mut amount = None;
        let mut active = None;
        let mut tags: Vec<String> = Vec::new();
        let mut tags_set = false;
        let mut checks: Vec<Check> = Vec::new();
        let mut checks_set = false;
        let mut message = None;
        loop {
            self.skip_ws();
            if self.pos < self.input.len() && self.input[self.pos] == b'}' {
                self.pos += 1;
                break;
            }
            let key = self.read_string()?;
            self.expect(b':')?;
            match key.as_str() {
                "id" => id = Some(self.read_u64()?),
                "tenant" => tenant = Some(self.read_string()?),
                "region" => region = Some(self.read_string()?),
                "amount" => amount = Some(self.read_u64()?),
                "active" => active = Some(self.read_bool()?),
                "tags" => {
                    self.expect(b'[')?;
                    self.skip_ws();
                    if self.pos < self.input.len() && self.input[self.pos] == b']' {
                        self.pos += 1;
                    } else {
                        loop {
                            tags.push(self.read_string()?);
                            self.skip_ws();
                            match self.input.get(self.pos) {
                                Some(b',') => self.pos += 1,
                                Some(b']') => {
                                    self.pos += 1;
                                    break;
                                }
                                _ => return self.error("expected ',' or ']' in tags"),
                            }
                        }
                    }
                    tags_set = true;
                }
                "checks" => {
                    self.expect(b'[')?;
                    self.skip_ws();
                    if self.pos < self.input.len() && self.input[self.pos] == b']' {
                        self.pos += 1;
                    } else {
                        loop {
                            checks.push(self.read_check()?);
                            self.skip_ws();
                            match self.input.get(self.pos) {
                                Some(b',') => self.pos += 1,
                                Some(b']') => {
                                    self.pos += 1;
                                    break;
                                }
                                _ => return self.error("expected ',' or ']' in checks"),
                            }
                        }
                    }
                    checks_set = true;
                }
                "message" => message = Some(self.read_string()?),
                _ => self.skip_value()?,
            }
            self.skip_ws();
            match self.input.get(self.pos) {
                Some(b',') => self.pos += 1,
                Some(b'}') => {
                    self.pos += 1;
                    break;
                }
                _ => return self.error("expected ',' or '}' in record"),
            }
        }
        Ok(Record {
            id: id.ok_or_else(|| "missing id".to_string())?,
            tenant: tenant.ok_or_else(|| "missing tenant".to_string())?,
            region: region.ok_or_else(|| "missing region".to_string())?,
            amount: amount.ok_or_else(|| "missing amount".to_string())?,
            active: active.ok_or_else(|| "missing active".to_string())?,
            tags: if tags_set { tags } else { return self.error("missing tags") },
            checks: if checks_set { checks } else { return self.error("missing checks") },
            message: message.ok_or_else(|| "missing message".to_string())?,
        })
    }
}

fn parse_record(line: &str) -> Result<Record, String> {
    let mut reader = JsonReader::new(line);
    let record = reader.read_record()?;
    reader.expect_eof()?;
    Ok(record)
}

fn include_record(record: &Record) -> bool {
    record.active && record.amount >= 600
}

fn project_record(record: &Record) -> String {
    let checks_ok = record.checks.iter().filter(|check| check.ok).count();
    let score = (record.amount / 100) as usize + record.tags.len() * 3 + checks_ok * 7;
    let mut out = String::with_capacity(256);
    out.push_str("{\"id\":");
    let _ = write!(out, "{}", record.id);
    out.push_str(",\"tenant\":");
    write_json_string(&mut out, &record.tenant);
    out.push_str(",\"region\":");
    write_json_string(&mut out, &record.region);
    out.push_str(",\"amount\":");
    let _ = write!(out, "{}", record.amount);
    out.push_str(",\"score\":");
    let _ = write!(out, "{}", score);
    out.push_str(",\"tags\":[");
    for (index, tag) in record.tags.iter().enumerate() {
        if index > 0 {
            out.push(',');
        }
        write_json_string(&mut out, tag);
    }
    out.push_str("],\"checks_ok\":");
    let _ = write!(out, "{}", checks_ok);
    out.push_str(",\"message\":");
    write_json_string(&mut out, &record.message);
    out.push('}');
    out
}

fn fnv1a64_update(mut state: u64, text: &str) -> u64 {
    for byte in text.as_bytes() {
        state ^= u64::from(*byte);
        state = state.wrapping_mul(FNV_PRIME);
    }
    state
}

fn main() {
    let records = arg_value("--records", DEFAULT_RECORDS);
    let rounds = arg_value("--rounds", DEFAULT_ROUNDS);
    if records < 1 {
        eprintln!("--records must be >= 1");
        std::process::exit(2);
    }
    if rounds < 1 {
        eprintln!("--rounds must be >= 1");
        std::process::exit(2);
    }

    let (payload, lines) = payload(records);
    let input_bytes = payload.len();
    let mut checksum = FNV_OFFSET;
    let mut matched = 0u64;
    let mut output_bytes = 0u64;

    let started = Instant::now();
    for _ in 0..rounds {
        for line in &lines {
            let record = match parse_record(line) {
                Ok(record) => record,
                Err(error) => {
                    eprintln!("{error}");
                    std::process::exit(3);
                }
            };
            if !include_record(&record) {
                continue;
            }
            let projected = project_record(&record);
            checksum = fnv1a64_update(checksum, &projected);
            checksum = fnv1a64_update(checksum, "\n");
            output_bytes += projected.len() as u64 + 1;
            matched += 1;
        }
    }
    let wall_ns = started.elapsed().as_nanos() as u64;
    let secs = wall_ns as f64 / 1_000_000_000.0;
    let records_per_sec = matched as f64 / secs;
    let mib_per_sec = input_bytes as f64 / (1024.0 * 1024.0) / secs;

    let stdout = std::io::stdout();
    let mut lock = stdout.lock();
    let _ = writeln!(
        lock,
        "METRICS {{\"matched\":{matched},\"records\":{records},\"rounds\":{rounds},\
         \"input_bytes\":{input_bytes},\"output_bytes\":{output_bytes},\
         \"records_per_sec\":{records_per_sec},\"mi_b_per_sec\":{mib_per_sec},\
         \"wall_ns\":{wall_ns}}}"
    );
    let _ = writeln!(lock, "{checksum}");
}
