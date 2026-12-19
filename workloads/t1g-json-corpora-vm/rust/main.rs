use std::{collections::HashMap, fs, time::Instant};

enum Json {
    Object(HashMap<String, Json>),
    Array(Vec<Json>),
    Text(String),
    Integer(i64),
    Float(f64),
    Bool(bool),
    Null,
}
impl Json {
    fn field(&self, k: &str) -> &Json {
        if let Self::Object(o) = self {
            &o[k]
        } else {
            panic!("object expected")
        }
    }
    fn array(&self) -> &[Json] {
        if let Self::Array(v) = self {
            v
        } else {
            panic!("array expected")
        }
    }
    fn number(&self) -> f64 {
        match self {
            Self::Integer(i) => *i as f64,
            Self::Float(f) => *f,
            _ => panic!("number expected"),
        }
    }
}

// Recursive descent over the trusted UTF-8 fixtures.
struct Reader<'a>(&'a str);
impl Reader<'_> {
    fn eat(&mut self, t: &str) -> bool {
        self.0 = self.0.trim_start();
        if let Some(s) = self.0.strip_prefix(t) {
            self.0 = s;
            true
        } else {
            false
        }
    }
    fn hex(&mut self) -> u32 {
        let n = u32::from_str_radix(&self.0[..4], 16).unwrap();
        self.0 = &self.0[4..];
        n
    }
    fn string(&mut self) -> String {
        assert!(self.eat("\""));
        let mut out = String::new();
        loop {
            let pos = self.0.find(['"', '\\']).unwrap();
            out.push_str(&self.0[..pos]);
            self.0 = &self.0[pos..];
            if self.eat("\"") {
                return out;
            }
            let esc = self.0.as_bytes()[1];
            self.0 = &self.0[2..];
            out.push(match esc {
                b'u' => {
                    let mut cp = self.hex();
                    if (0xd800..=0xdbff).contains(&cp) {
                        assert!(self.eat("\\u"));
                        let lo = self.hex();
                        assert!((0xdc00..=0xdfff).contains(&lo));
                        cp = 0x10000 + (cp - 0xd800) * 1024 + (lo - 0xdc00);
                    }
                    char::from_u32(cp).unwrap()
                }
                b'n' => '\n',
                b't' => '\t',
                b'r' => '\r',
                b'b' => '\x08',
                b'f' => '\x0c',
                b'/' | b'"' | b'\\' => esc as char,
                _ => panic!("bad escape"),
            })
        }
    }
    fn value(&mut self) -> Json {
        if self.eat("{") {
            let mut o = HashMap::new();
            if !self.eat("}") {
                loop {
                    let k = self.string();
                    assert!(self.eat(":"));
                    o.insert(k, self.value());
                    if self.eat("}") {
                        break;
                    }
                    assert!(self.eat(","));
                }
            }
            Json::Object(o)
        } else if self.eat("[") {
            let mut v = Vec::new();
            if !self.eat("]") {
                loop {
                    v.push(self.value());
                    if self.eat("]") {
                        break;
                    }
                    assert!(self.eat(","));
                }
            }
            Json::Array(v)
        } else if self.0.starts_with('"') {
            Json::Text(self.string())
        } else if self.eat("true") {
            Json::Bool(true)
        } else if self.eat("false") {
            Json::Bool(false)
        } else if self.eat("null") {
            Json::Null
        } else {
            let end = self
                .0
                .find(|c: char| !matches!(c, '0'..='9' | '+' | '-' | '.' | 'E' | 'e'))
                .unwrap_or(self.0.len());
            let n = &self.0[..end];
            self.0 = &self.0[end..];
            if let Ok(i) = n.parse() {
                Json::Integer(i)
            } else {
                Json::Float(n.parse().unwrap())
            }
        }
    }
}

fn polygon(poly: &Json, v: &mut [i64]) {
    v[0] += 1;
    for ring in poly.array() {
        for p in ring.array() {
            v[1] += 1;
            for (i, axis) in p.array().iter().enumerate() {
                let x = (axis.number() * 1e6).round() as i64;
                v[2 + i] = v[2 + i].min(x);
                v[4 + i] = v[4 + i].max(x);
            }
        }
    }
}
fn project(name: &str, data: &str) -> u64 {
    let mut reader = Reader(data);
    let doc = reader.value();
    assert!(reader.0.trim().is_empty());
    let mut v = [0i64; 6];
    match name {
        "canada" => {
            v[2..].copy_from_slice(&[180000000, 90000000, -180000000, -90000000]);
            for f in doc.field("features").array() {
                let g = f.field("geometry");
                let coords = g.field("coordinates");
                if matches!(g.field("type"),Json::Text(t) if t=="Polygon") {
                    polygon(coords, &mut v)
                } else {
                    for poly in coords.array() {
                        polygon(poly, &mut v)
                    }
                }
            }
        }
        "twitter" => {
            for p in doc.field("statuses").array() {
                v[0] += 1;
                if matches!(p.field("user").field("verified"), Json::Bool(true)) {
                    v[1] += 1
                }
                if let Json::Text(s) = p.field("text") {
                    v[2] += s.len() as i64;
                    v[3] += s.bytes().filter(|b| matches!(b, 10 | 34 | 92)).count() as i64;
                }
            }
        }
        _ => {
            if let Json::Object(events) = doc.field("events") {
                v[0] = events.len() as i64
            }
            for show in doc.field("performances").array() {
                v[1] += 1;
                for p in show.field("prices").array() {
                    v[2] += 1;
                    if let Json::Integer(i) = p.field("amount") {
                        v[3] += i
                    }
                }
            }
        }
    }
    v[..if name == "canada" { 6 } else { 4 }]
        .iter()
        .copied()
        .fold(OFFSET, fold)
}
const OFFSET: u64 = 14695981039346656037;
fn fold(mut h: u64, n: i64) -> u64 {
    for b in n.to_le_bytes() {
        h = (h ^ b as u64).wrapping_mul(1099511628211)
    }
    h
}

enum Node {
    Lit(i64),
    X,
    Binary(u8, Box<Node>, Box<Node>),
    If(Box<Node>, Box<Node>, Box<Node>),
}
impl Node {
    fn parse(it: &mut std::str::Bytes) -> Box<Self> {
        let op = it.next().unwrap();
        Box::new(match op {
            b'0'..=b'9' => Self::Lit((op - b'0') as i64),
            b'x' => Self::X,
            b'?' => Self::If(Self::parse(it), Self::parse(it), Self::parse(it)),
            _ => Self::Binary(op, Self::parse(it), Self::parse(it)),
        })
    }
    fn eval(&self, x: i64) -> i64 {
        match self {
            Self::Lit(n) => *n,
            Self::X => x,
            Self::If(a, b, c) => {
                if a.eval(x) != 0 {
                    b.eval(x)
                } else {
                    c.eval(x)
                }
            }
            Self::Binary(op, a, b) => {
                let l = a.eval(x);
                match op {
                    b'L' => b.eval(l),
                    b'+' => l + b.eval(x),
                    b'-' => l - b.eval(x),
                    b'*' => l * b.eval(x),
                    b'<' => i64::from(l < b.eval(x)),
                    _ => panic!("operator"),
                }
            }
        }
    }
}
fn ast(data: &str) -> u64 {
    let mut batch = Vec::new();
    let mut h = OFFSET;
    for line in data.lines() {
        let tree = Node::parse(&mut line.bytes());
        h = fold(h, tree.eval(0));
        batch.push(tree);
    }
    drop(batch);
    h
}
fn main() {
    for (name, path) in [
        ("canada", "canada_like.json"),
        ("twitter", "twitter_like.json"),
        ("citm_catalog", "citm_like.json"),
        ("ast-eval", "expressions.txt"),
    ] {
        let input = fs::read_to_string(path).unwrap();
        let start = Instant::now();
        let h = if name == "ast-eval" {
            ast(&input)
        } else {
            project(name, &input)
        };
        println!("{name} {h} {}", start.elapsed().as_nanos());
    }
}
