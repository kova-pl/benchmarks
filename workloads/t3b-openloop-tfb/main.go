package main

import (
	"encoding/json"
	"fmt"
	"net"
	"net/http"
	"sort"
	"strings"
)

var messages = [...]string{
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
}

var escape = strings.NewReplacer("&", "&amp;", "<", "&lt;", ">", "&gt;", "\"", "&quot;", "'", "&#x27;")

func fortunes() string {
	type row struct {
		id   int
		text string
	}
	rows := make([]row, len(messages), len(messages)+1)
	for i, m := range messages {
		rows[i] = row{i + 1, m}
	}
	rows = append(rows, row{0, "Additional fortune added at request time."})
	sort.Slice(rows, func(i, j int) bool { return rows[i].text < rows[j].text })
	var b strings.Builder
	b.WriteString("<!DOCTYPE html><html><head><title>Fortunes</title></head><body><table><tr><th>id</th><th>message</th></tr>")
	for _, r := range rows {
		fmt.Fprintf(&b, "<tr><td>%d</td><td>%s</td></tr>", r.id, escape.Replace(r.text))
	}
	b.WriteString("</table></body></html>")
	return b.String()
}

func handle(w http.ResponseWriter, r *http.Request) {
	if r.Method != "GET" {
		http.NotFound(w, r)
		return
	}
	var body []byte
	switch r.URL.Path {
	case "/plaintext":
		w.Header().Set("Content-Type", "text/plain")
		body = []byte("Hello, World!")
	case "/json":
		w.Header().Set("Content-Type", "application/json")
		body, _ = json.Marshal(struct {
			Message string `json:"message"`
		}{"Hello, World!"})
	case "/fortunes":
		w.Header().Set("Content-Type", "text/html; charset=utf-8")
		body = []byte(fortunes())
	default:
		http.NotFound(w, r)
		return
	}
	w.Header()["Date"] = nil
	w.Header().Set("Connection", "keep-alive")
	w.Write(body)
}

func main() {
	l, err := net.Listen("tcp4", "127.0.0.1:0")
	if err != nil {
		panic(err)
	}
	fmt.Println("ready", l.Addr().(*net.TCPAddr).Port)
	panic(http.Serve(l, http.HandlerFunc(handle)))
}
