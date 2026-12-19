package main

import (
	"encoding/json"
	"fmt"
	"math"
	"os"
	"runtime"
	"time"
)

const offset uint64 = 14695981039346656037

func fold(h uint64, n int64) uint64 {
	for i := 0; i < 8; i++ {
		h = (h ^ uint64(byte(n))) * 1099511628211
		n >>= 8
	}
	return h
}

type object = map[string]any
type array = []any

func project(name string, doc object) []int64 {
	switch name {
	case "canada":
		v := []int64{0, 0, 180000000, 90000000, -180000000, -90000000}
		for _, feature := range doc["features"].(array) {
			geom := feature.(object)["geometry"].(object)
			polys := geom["coordinates"].(array)
			if geom["type"] == "Polygon" {
				polys = array{polys}
			}
			v[0] += int64(len(polys))
			for _, poly := range polys {
				for _, ring := range poly.(array) {
					for _, point := range ring.(array) {
						v[1]++
						for i, num := range point.(array) {
							u := int64(math.Round(num.(float64) * 1e6))
							v[2+i] = min(v[2+i], u)
							v[4+i] = max(v[4+i], u)
						}
					}
				}
			}
		}
		return v
	case "twitter":
		posts := doc["statuses"].(array)
		v := []int64{int64(len(posts)), 0, 0, 0}
		for _, item := range posts {
			post := item.(object)
			if post["user"].(object)["verified"].(bool) {
				v[1]++
			}
			text := post["text"].(string)
			v[2] += int64(len(text))
			for i := 0; i < len(text); i++ {
				switch text[i] {
				case 10, 34, 92:
					v[3]++
				}
			}
		}
		return v
	default:
		shows := doc["performances"].(array)
		v := []int64{int64(len(doc["events"].(object))), int64(len(shows)), 0, 0}
		for _, show := range shows {
			for _, p := range show.(object)["prices"].(array) {
				v[2]++
				v[3] += int64(p.(object)["amount"].(float64))
			}
		}
		return v
	}
}

type node struct {
	op      byte
	a, b, c *node
}

func parse(data *[]byte) *node {
	n := &node{op: (*data)[0]}
	*data = (*data)[1:]
	if n.op != 'x' && (n.op < '0' || n.op > '9') {
		n.a = parse(data)
		n.b = parse(data)
		if n.op == '?' {
			n.c = parse(data)
		}
	}
	return n
}
func (n *node) eval(x int64) int64 {
	switch n.op {
	case 'x':
		return x
	case 'L':
		return n.b.eval(n.a.eval(x))
	case '?':
		if n.a.eval(x) != 0 {
			return n.b.eval(x)
		}
		return n.c.eval(x)
	case '+':
		return n.a.eval(x) + n.b.eval(x)
	case '-':
		return n.a.eval(x) - n.b.eval(x)
	case '*':
		return n.a.eval(x) * n.b.eval(x)
	case '<':
		if n.a.eval(x) < n.b.eval(x) {
			return 1
		}
		return 0
	default:
		return int64(n.op - '0')
	}
}
func ast(data []byte) uint64 {
	h := offset
	var batch []*node
	for len(data) > 0 {
		root := parse(&data)
		batch = append(batch, root)
		h = fold(h, root.eval(0))
		data = data[1:]
	}
	runtime.KeepAlive(batch)
	return h
}
func run(name, path string) {
	data, err := os.ReadFile(path)
	if err != nil {
		panic(err)
	}
	if name == "ast-eval" {
		runtime.GC()
	} // Collect JSON garbage outside the AST interval.
	start := time.Now()
	h := offset
	if name == "ast-eval" {
		h = ast(data)
		runtime.GC()
	} else {
		var doc object
		if err := json.Unmarshal(data, &doc); err != nil {
			panic(err)
		}
		for _, v := range project(name, doc) {
			h = fold(h, v)
		}
	}
	fmt.Println(name, h, time.Since(start).Nanoseconds())
}
func main() {
	run("canada", "canada_like.json")
	run("twitter", "twitter_like.json")
	run("citm_catalog", "citm_like.json")
	run("ast-eval", "expressions.txt")
}
