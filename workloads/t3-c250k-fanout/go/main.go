// T3 C250K High-Density Idle Connection & Topic Pub/Sub Fan-Out Server — Go stdlib.
package main

import (
	"bufio"
	"fmt"
	"net"
	"os"
	"path/filepath"
	"strconv"
	"strings"
	"sync"
	"sync/atomic"
)

const mask30 int64 = (1 << 30) - 1

type topicHub struct {
	mu   sync.Mutex
	subs []net.Conn
}

func main() {
	host := "127.0.0.1"
	port := 0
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
		case "--port-dir":
			if i+1 < len(args) {
				i++
				portDir = args[i]
			}
		}
	}

	ln, err := net.Listen("tcp", fmt.Sprintf("%s:%d", host, port))
	if err != nil {
		os.Exit(1)
	}
	defer ln.Close()

	actualPort := ln.Addr().(*net.TCPAddr).Port
	if portDir != "" {
		_ = os.MkdirAll(portDir, 0755)
		_ = os.WriteFile(filepath.Join(portDir, "ready.port"), []byte(fmt.Sprintf("%d\n", actualPort)), 0644)
	}
	fmt.Printf("READY %d\n", actualPort)

	var topics [4]topicHub
	var stopping atomic.Bool

	handleConn := func(c net.Conn) {
		defer c.Close()
		sc := bufio.NewScanner(c)
		for sc.Scan() {
			line := strings.TrimSpace(sc.Text())
			if line == "" {
				continue
			}
			if strings.HasPrefix(line, "IDLE ") {
				cid := line[5:]
				_, _ = fmt.Fprintf(c, "OK IDLE %s\n", cid)
			} else if strings.HasPrefix(line, "PING ") {
				seed, _ := strconv.ParseInt(strings.TrimSpace(line[5:]), 10, 64)
				dg := ((seed * 257) + 13) & mask30
				_, _ = fmt.Fprintf(c, "PONG %d\n", dg)
			} else if strings.HasPrefix(line, "SUB ") {
				tidx, _ := strconv.ParseInt(strings.TrimSpace(line[4:]), 10, 64)
				t := tidx & 3
				topics[t].mu.Lock()
				topics[t].subs = append(topics[t].subs, c)
				topics[t].mu.Unlock()
				_, _ = fmt.Fprintf(c, "OK SUB %d\n", t)
				select {}
			} else if strings.HasPrefix(line, "PUB ") {
				parts := strings.Fields(line[4:])
				if len(parts) != 3 {
					return
				}
				tidx, _ := strconv.ParseInt(parts[0], 10, 64)
				t := tidx & 3
				seq, _ := strconv.ParseInt(parts[1], 10, 64)
				seed, _ := strconv.ParseInt(parts[2], 10, 64)
				dg := ((t * 131071) + (seq * 40503) + ((seed * 6789) & mask30) + 29) & mask30
				frame := []byte(fmt.Sprintf("MSG %d %d %d\n", t, seq, dg))
				topics[t].mu.Lock()
				for _, sub := range topics[t].subs {
					_, _ = sub.Write(frame)
				}
				topics[t].mu.Unlock()
				_, _ = fmt.Fprintf(c, "ACK %d %d\n", seq, dg)
			} else if line == "SHUTDOWN" {
				stopping.Store(true)
				_, _ = c.Write([]byte("BYE\n"))
				_ = ln.Close()
				os.Exit(0)
			}
		}
	}

	for !stopping.Load() {
		conn, err := ln.Accept()
		if err != nil {
			break
		}
		go handleConn(conn)
	}
}
