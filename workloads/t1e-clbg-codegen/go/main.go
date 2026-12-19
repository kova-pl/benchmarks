package main

import (
	"bytes"
	"encoding/binary"
	"fmt"
	"math"
	"os"
	"runtime"
	"time"
)

type node struct{ left, right *node }

func tree(d int) *node {
	if d == 0 {
		return &node{}
	}
	return &node{tree(d - 1), tree(d - 1)}
}
func check(p *node) int {
	if p.left == nil {
		return 1
	}
	return 1 + check(p.left) + check(p.right)
}
func trees(depth int) int {
	total := check(tree(depth + 1))
	live := tree(depth)
	for d := 4; d <= depth; d += 2 {
		for i := 0; i < 1<<(depth-d+4); i++ {
			total += check(tree(d))
		}
	}
	total += check(live)
	runtime.KeepAlive(live)
	return total
}
func fannkuch(n int) (sum, best int) {
	perm := [11]int{0, 1, 2, 3, 4, 5, 6, 7, 8, 9, 10}
	var count [11]int
	sign := 1
	for {
		p := perm
		flips := 0
		for p[0] != 0 {
			for i, j := 0, p[0]; i < j; i, j = i+1, j-1 {
				p[i], p[j] = p[j], p[i]
			}
			flips++
		}
		if flips > best {
			best = flips
		}
		sum += flips * sign
		sign = -sign
		k := 1
		for ; k < n; k++ {
			first := perm[0]
			copy(perm[:k], perm[1:k+1])
			perm[k] = first
			count[k]++
			if count[k] <= k {
				break
			}
			count[k] = 0
		}
		if k == n {
			return
		}
	}
}

type body struct {
	x, v [3]float64
	mass float64
}

func nbody(steps int) int64 {
	p := [5]body{
		{[3]float64{0.0, 0.0, 0.0}, [3]float64{0.0, 0.0, 0.0}, 39.47841760435743},
		{[3]float64{4.841431442464721, -1.1603200440274284, -0.10362204447112311}, [3]float64{0.606326392995832, 2.81198684491626, -0.02521836165988763}, 0.03769367487038949},
		{[3]float64{8.34336671824458, 4.124798564124305, -0.4035234171143214}, [3]float64{-1.0107743461787924, 1.8256623712304119, 0.008415761376584154}, 0.011286326131968767},
		{[3]float64{12.894369562139131, -15.111151401698631, -0.22330757889265573}, [3]float64{1.0827910064415354, 0.8687130181696082, -0.010832637401363636}, 0.0017237240570597112},
		{[3]float64{15.379697114850917, -25.919314609987964, 0.17925877295037118}, [3]float64{0.979090732243898, 0.5946989986476762, -0.034755955504078104}, 0.0020336868699246304},
	}
	for k := 0; k < 3; k++ {
		momentum := 0.0
		for i := 1; i < 5; i++ {
			momentum += float64(p[i].v[k] * p[i].mass)
		}
		p[0].v[k] = -momentum / p[0].mass
	}
	energy := 0.0
	for step := 0; step <= steps; step++ {
		for i := range p {
			a := &p[i]
			for j := i + 1; j < 5; j++ {
				b := &p[j]
				var delta [3]float64
				r2 := 0.0
				for k := range delta {
					delta[k] = a.x[k] - b.x[k]
					r2 += float64(delta[k] * delta[k])
				}
				if step == steps {
					energy -= a.mass * b.mass / math.Sqrt(r2)
					continue
				}
				mag := 0.01 / (r2 * math.Sqrt(r2))
				for k, x := range delta {
					a.v[k] -= float64(x * b.mass * mag)
					b.v[k] += float64(x * a.mass * mag)
				}
			}
			for k, v := range a.v {
				if step == steps {
					energy += float64(0.5 * a.mass * v * v)
				} else {
					a.x[k] += float64(0.01 * v)
				}
			}
		}
	}
	return int64(energy * 1e9)
}
func multiply(src, dst []float64, transpose bool) {
	for i := range dst {
		sum := 0.0
		for j, x := range src {
			s, row := i+j, i
			if transpose {
				row = j
			}
			sum += x / float64(s*(s+1)/2+row+1)
		}
		dst[i] = sum
	}
}
func spectral(n int) int64 {
	u, v, tmp := make([]float64, n), make([]float64, n), make([]float64, n)
	for i := range u {
		u[i] = 1
	}
	for i := 0; i < 10; i++ {
		multiply(u, tmp, false)
		multiply(tmp, v, true)
		multiply(v, tmp, false)
		multiply(tmp, u, true)
	}
	uv, vv := 0.0, 0.0
	for i := range u {
		uv += float64(u[i] * v[i])
		vv += float64(v[i] * v[i])
	}
	return int64(math.Sqrt(uv/vv) * 1e9)
}

const offset uint64 = 14695981039346656037

func fold(h, v uint64) uint64 { return (h ^ v) * 1099511628211 }
func extension(dst []byte, n int) []byte {
	if n >= 15 {
		for n -= 15; n >= 255; n -= 255 {
			dst = append(dst, 255)
		}
		dst = append(dst, byte(n))
	}
	return dst
}
func compress(data []byte) []byte {
	table := make([]int, 65536)
	for i := range table {
		table[i] = -65536
	}
	dst := make([]byte, 0, len(data))
	anchor, i := 0, 0
	for {
		m, dist := 4, 0
		if i+12 <= len(data) {
			w := binary.LittleEndian.Uint32(data[i:])
			key := w * 2654435761 >> 16
			prev := table[key]
			table[key] = i
			dist = i - prev
			if dist > 65535 || binary.LittleEndian.Uint32(data[prev:]) != w {
				i++
				continue
			}
			for i+m < len(data)-5 && data[i+m] == data[prev+m] {
				m++
			}
		} else {
			i = len(data)
		}
		lit := i - anchor
		dst = append(dst, byte(min(lit, 15)*16+min(m-4, 15)))
		dst = extension(dst, lit)
		dst = append(dst, data[anchor:i]...)
		if i == len(data) {
			return dst
		}
		dst = append(dst, byte(dist), byte(dist>>8))
		dst = extension(dst, m-4)
		i += m
		anchor = i
	}
}
func decompress(src []byte, size int) []byte {
	dst := make([]byte, 0, size)
	length := func(n int) int {
		if n == 15 {
			for {
				b := src[0]
				src = src[1:]
				n += int(b)
				if b != 255 {
					break
				}
			}
		}
		return n
	}
	for len(src) > 0 {
		token := int(src[0])
		src = src[1:]
		lit := length(token >> 4)
		dst = append(dst, src[:lit]...)
		src = src[lit:]
		if len(src) == 0 {
			break
		}
		dist := int(binary.LittleEndian.Uint16(src))
		src = src[2:]
		for m := 4 + length(token&15); m > 0; m-- {
			dst = append(dst, dst[len(dst)-dist])
		}
	}
	return dst
}
func block(size int) uint64 {
	data := make([]byte, size)
	for i := 0; i < size; i += 64 {
		binary.LittleEndian.PutUint32(data[i:], uint32(i/64))
		copy(data[i+4:], "The swift fox crosses the river. {\"type\":\"event\",\"ok\":true}\n")
	}
	packed := compress(data)
	decoded := decompress(packed, size)
	if !bytes.Equal(data, decoded) {
		panic("LZ4 roundtrip")
	}
	h := offset
	for _, b := range decoded {
		h = fold(h, uint64(b))
	}
	return fold(fold(offset, uint64(len(packed))), h)
}
func main() {
	depth, n, steps, dim, size := 16, 11, 5000000, 2000, 4194304
	if len(os.Args) != 1 {
		if len(os.Args) != 3 || os.Args[1] != "--scale" {
			os.Exit(2)
		}
		switch os.Args[2] {
		case "small":
			depth, n, steps, dim, size = 12, 9, 100000, 250, 262144
		case "default":
		default:
			os.Exit(2)
		}
	}
	a := time.Now()
	t := trees(depth)
	b := time.Now()
	f, best := fannkuch(n)
	c := time.Now()
	e := nbody(steps)
	d := time.Now()
	s := spectral(dim)
	g := time.Now()
	lz := block(size)
	end := time.Now()
	h := fold(fold(fold(offset, uint64(t)), uint64(f)), uint64(best))
	fmt.Printf("METRICS {\"wall_ns\":%d,\"binary_trees_ns\":%d,\"fannkuch_ns\":%d,\"nbody_ns\":%d,\"spectral_ns\":%d,\"lz4_ns\":%d,\"lz4_mib_s\":%.3f,\"binary_trees\":%d,\"fannkuch\":%d,\"max_flips\":%d,\"nbody\":%d,\"spectral\":%d,\"lz4\":%d}\n", end.Sub(a), b.Sub(a), c.Sub(b), d.Sub(c), g.Sub(d), end.Sub(g), float64(size)/end.Sub(g).Seconds()/1048576, t, f, best, e, s, lz)
	fmt.Println(fold(fold(fold(h, uint64(e)), uint64(s)), lz))
}
