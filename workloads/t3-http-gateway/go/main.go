// T3 HTTP/1.1 + H2-Frame Gateway with Bearer HMAC Auth, OTLP JSON Transform, and I-2 Observability Toggle — Go stdlib.
package main

import (
	"context"
	"encoding/hex"
	"encoding/json"
	"fmt"
	"io"
	"net"
	"net/http"
	"os"
	"path/filepath"
	"strconv"
	"strings"
	"sync"
	"sync/atomic"
	"time"
)

const mask30 int64 = (1 << 30) - 1

var (
	hmacSecret = []byte("kova-gw-hmac-key-2026")
	validToken = []byte("kova-gw-v1-prod-token-9f8e7d6c")
)

func keyedHmacFnv32(secret, msg []byte) uint32 {
	var keyBlk [64]byte
	copy(keyBlk[:], secret)
	var ih uint32 = 0x811c9dc5
	for i := 0; i < 64; i++ {
		ih = (ih ^ uint32(keyBlk[i]^0x36)) * 0x01000193
	}
	for _, b := range msg {
		ih = (ih ^ uint32(b)) * 0x01000193
	}
	var oh uint32 = 0x811c9dc5
	for i := 0; i < 64; i++ {
		oh = (oh ^ uint32(keyBlk[i]^0x5c)) * 0x01000193
	}
	for p := 0; p < 4; p++ {
		oh = (oh ^ ((ih >> uint(8*p)) & 0xff)) * 0x01000193
	}
	return oh
}

type otlpPayload struct {
	Service    string `json:"service"`
	DurationUs int64  `json:"duration_us"`
	Attrs      int64  `json:"attrs"`
}

func main() {
	host := "127.0.0.1"
	port := 0
	obsMode := os.Getenv("BENCH_T3_OBS_MODE")
	if obsMode == "" {
		obsMode = "off"
	}
	portDir := ""

	args := os.Args[1:]
	for i := 0; i < len(args); i++ {
		switch args[i] {
		case "--host":
			if i+1 < len(args) {
				i++
				host = args[i]
			}
		case "--port":
			if i+1 < len(args) {
				i++
				port, _ = strconv.Atoi(args[i])
			}
		case "--obs":
			if i+1 < len(args) {
				i++
				obsMode = args[i]
			}
		case "--port-dir":
			if i+1 < len(args) {
				i++
				portDir = args[i]
			}
		}
	}

	obsEnabled := obsMode == "prod-standard"
	expectedMac := keyedHmacFnv32(hmacSecret, validToken)
	var spansRecorded atomic.Int64
	var ringMu sync.Mutex
	obsRing := make([]string, 1024)

	ln, err := net.Listen("tcp", fmt.Sprintf("%s:%d", host, port))
	if err != nil {
		os.Exit(1)
	}
	actualPort := ln.Addr().(*net.TCPAddr).Port
	if portDir != "" {
		_ = os.MkdirAll(portDir, 0755)
		_ = os.WriteFile(filepath.Join(portDir, "ready.port"), []byte(fmt.Sprintf("%d\n", actualPort)), 0644)
	}
	fmt.Printf("READY %d\n", actualPort)

	var srv *http.Server
	mux := http.NewServeMux()
	mux.HandleFunc("/healthz", func(w http.ResponseWriter, _ *http.Request) {
		w.Header().Set("Content-Type", "application/json")
		fmt.Fprintf(w, `{"ok":true,"obs":%q}`, obsMode)
	})
	mux.HandleFunc("/obs/stats", func(w http.ResponseWriter, _ *http.Request) {
		w.Header().Set("Content-Type", "application/json")
		fmt.Fprintf(w, `{"obs":%q,"spans":%d}`, obsMode, spansRecorded.Load())
	})
	mux.HandleFunc("/admin/shutdown", func(w http.ResponseWriter, _ *http.Request) {
		w.Header().Set("Content-Type", "application/json")
		_, _ = w.Write([]byte(`{"shutdown":true}`))
		go func() {
			ctx, cancel := context.WithTimeout(context.Background(), 200*time.Millisecond)
			defer cancel()
			_ = srv.Shutdown(ctx)
		}()
	})
	mux.HandleFunc("/v1/", func(w http.ResponseWriter, r *http.Request) {
		var t0 time.Time
		if obsEnabled {
			t0 = time.Now()
		}
		w.Header().Set("Content-Type", "application/json")
		auth := strings.TrimSpace(r.Header.Get("Authorization"))
		authed := false
		if strings.HasPrefix(auth, "Bearer ") {
			tok := []byte(strings.TrimSpace(auth[7:]))
			authed = keyedHmacFnv32(hmacSecret, tok) == expectedMac
		}
		status := http.StatusNotFound
		resp := `{"error":"not found"}`
		body, _ := io.ReadAll(r.Body)

		if !authed {
			status = http.StatusUnauthorized
			resp = `{"error":"unauthorized"}`
		} else if r.Method == http.MethodPost && r.URL.Path == "/v1/otlp/traces" {
			var p otlpPayload
			if err := json.Unmarshal(body, &p); err != nil || p.Service == "" || p.DurationUs < 0 || p.Attrs < 0 {
				status = http.StatusBadRequest
				resp = `{"error":"bad otlp"}`
			} else {
				dg := ((p.DurationUs * 40503) + (p.Attrs * 97) + (int64(len(p.Service)) * 31) + 19) & mask30
				sh := dg & 15
				status = http.StatusOK
				resp = fmt.Sprintf(`{"accepted":true,"route":"otlp","shard":%d,"digest":%d}`, sh, dg)
			}
		} else if r.Method == http.MethodPost && r.URL.Path == "/v1/h2-frame" {
			raw, err := hex.DecodeString(strings.TrimSpace(string(body)))
			if err != nil || len(raw) < 9 {
				status = http.StatusBadRequest
				resp = `{"error":"bad hex"}`
			} else {
				len24 := (int(raw[0]) << 16) | (int(raw[1]) << 8) | int(raw[2])
				ft := int64(raw[3])
				sid := (int64(raw[5]&0x7f) << 24) | (int64(raw[6]) << 16) | (int64(raw[7]) << 8) | int64(raw[8])
				if (ft != 0 && ft != 1) || sid <= 0 || (sid&1) == 0 || 9+len24 != len(raw) {
					status = http.StatusBadRequest
					resp = `{"error":"bad h2"}`
				} else {
					var pxor int64
					for _, b := range raw[9:] {
						pxor = ((pxor * 3) ^ int64(b)) & 0xffff
					}
					dg := ((sid * 6789) + (int64(len24) * 257) + (ft * 53) + (pxor * 17)) & mask30
					status = http.StatusOK
					resp = fmt.Sprintf(`{"accepted":true,"route":"h2","stream":%d,"digest":%d}`, sid, dg)
				}
			}
		}

		if obsEnabled {
			elapsed := time.Since(t0).Nanoseconds()
			seq := spansRecorded.Add(1)
			line := fmt.Sprintf(`{"level":"info","msg":"gw_request","route":%q,"status":%d,"latency_ns":%d,"seq":%d}`, r.URL.Path, status, elapsed, seq)
			ringMu.Lock()
			obsRing[seq&1023] = line
			ringMu.Unlock()
		}
		w.WriteHeader(status)
		_, _ = w.Write([]byte(resp))
	})

	srv = &http.Server{Handler: mux}
	_ = srv.Serve(ln)
}
