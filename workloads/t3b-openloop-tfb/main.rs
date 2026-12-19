use std::{
    io::{self, BufRead, BufReader, Write},
    net::{TcpListener, TcpStream},
    thread,
};
const MESSAGES: [&str; 12] = [
    "fortune: No such file or directory",
    "A computer scientist is someone who fixes things that aren't broken.",
    "After enough decimal places, nobody gives a damn.",
    "A bad random number generator: 1, 1, 1, 1, 1, 4.33e+67, 1, 1, 1",
    "A computer program does what you tell it to do, not what you want it to do.",
    "Emacs is a nice operating system, but I prefer UNIX. — Tom Christaensen",
    "Any program that runs right is obsolete.",
    "A list is only as strong as its weakest link. — Donald Knuth",
    "Feature: A bug with seniority.",
    "Computers make very fast, very accurate mistakes.",
    "<script>alert(\"This should not be displayed in a browser alert box.\");</script>",
    "フレームワークのベンチマーク",
];

fn fortunes() -> String {
    let mut rows: Vec<_> = MESSAGES
        .iter()
        .enumerate()
        .map(|(i, &s)| (i + 1, s))
        .collect();
    rows.push((0, "Additional fortune added at request time."));
    rows.sort_unstable_by_key(|&(_, s)| s);
    let mut body=String::from("<!DOCTYPE html><html><head><title>Fortunes</title></head><body><table><tr><th>id</th><th>message</th></tr>");
    for (id, text) in rows {
        body.push_str(&format!("<tr><td>{id}</td><td>"));
        for c in text.chars() {
            match c {
                '&' => body.push_str("&amp;"),
                '<' => body.push_str("&lt;"),
                '>' => body.push_str("&gt;"),
                '"' => body.push_str("&quot;"),
                '\'' => body.push_str("&#x27;"),
                _ => body.push(c),
            }
        }
        body.push_str("</td></tr>");
    }
    body.push_str("</table></body></html>");
    body
}

fn serve(stream: TcpStream) -> io::Result<()> {
    stream.set_nodelay(true)?;
    let mut reader = BufReader::new(stream);
    let mut line = String::new();
    loop {
        line.clear();
        if reader.read_line(&mut line)? == 0 {
            return Ok(());
        }
        let (mime, body) = match line.as_str() {
            "GET /plaintext HTTP/1.1\r\n" => ("text/plain", "Hello, World!".to_string()),
            // Debug string quoting is JSON-compatible for this ASCII payload.
            "GET /json HTTP/1.1\r\n" => (
                "application/json",
                format!(r#"{{"message":{:?}}}"#, "Hello, World!"),
            ),
            "GET /fortunes HTTP/1.1\r\n" => ("text/html; charset=utf-8", fortunes()),
            _ => return Ok(()),
        };
        loop {
            line.clear();
            if reader.read_line(&mut line)? == 0 {
                return Ok(());
            }
            if line == "\r\n" {
                break;
            }
        }
        let response=format!("HTTP/1.1 200 OK\r\nContent-Type: {mime}\r\nContent-Length: {}\r\nConnection: keep-alive\r\n\r\n{body}",body.len());
        reader.get_mut().write_all(response.as_bytes())?;
    }
}
fn main() -> io::Result<()> {
    let listener = TcpListener::bind("127.0.0.1:0")?;
    println!("ready {}", listener.local_addr()?.port());
    for stream in listener.incoming() {
        let stream = stream?;
        thread::spawn(move || {
            let _ = serve(stream);
        });
    }
    Ok(())
}
