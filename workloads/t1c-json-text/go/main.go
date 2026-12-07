// T1-C JSON/text workload — Go implementation.
//
// Generates deterministic NDJSON, parses with encoding/json, filters, projects
// into a canonical struct, re-serializes, and hashes the output with FNV-1a 64.

package main

import (
	"bytes"
	"encoding/json"
	"flag"
	"fmt"
	"os"
	"strings"
	"time"
)

const (
	defaultRecords = 10000
	defaultRounds  = 5
)

var regions = []string{"us-east-1", "us-west-2", "eu-central-1", "ap-southeast-1"}

type Check struct {
	Name string `json:"name"`
	OK   bool   `json:"ok"`
}

type Record struct {
	ID      uint64   `json:"id"`
	Tenant  string   `json:"tenant"`
	Region  string   `json:"region"`
	Amount  uint64   `json:"amount"`
	Active  bool     `json:"active"`
	Tags    []string `json:"tags"`
	Checks  []Check  `json:"checks"`
	Message string   `json:"message"`
}

type Projection struct {
	ID       uint64   `json:"id"`
	Tenant   string   `json:"tenant"`
	Region   string   `json:"region"`
	Amount   uint64   `json:"amount"`
	Score    uint64   `json:"score"`
	Tags     []string `json:"tags"`
	ChecksOK int      `json:"checks_ok"`
	Message  string   `json:"message"`
}

func buildRecord(index int) Record {
	region := regions[index%len(regions)]
	amount := uint64((((index*48271)^(index<<7)^0x5a5a)%9000)+100)
	active := index%5 != 0
	status := "skip"
	if active {
		status = "ok"
	}
	message := fmt.Sprintf("row %d: said \"quoted\" and used \\ path C:\\tmp\\%d\n\tstatus=%s", index, index, status)
	return Record{
		ID:      uint64(index),
		Tenant:  fmt.Sprintf("tenant-%d", index%97),
		Region:  region,
		Amount:  amount,
		Active:  active,
		Tags:    []string{fmt.Sprintf("tag-%d", (index*3)%17), fmt.Sprintf("team-%d", index%11), region},
		Checks:  []Check{{Name: "schema", OK: index%7 != 0}, {Name: "policy", OK: index%13 != 0}},
		Message: message,
	}
}

func buildPayload(records int) (string, []string) {
	lines := make([]string, records)
	for index := 0; index < records; index++ {
		encoded, err := json.Marshal(buildRecord(index))
		if err != nil {
			panic(err)
		}
		lines[index] = string(encoded)
	}
	return strings.Join(lines, "\n") + "\n", lines
}

func includeRecord(record Record) bool {
	return record.Active && record.Amount >= 600
}

func projectRecord(record Record) Projection {
	checksOK := 0
	for _, check := range record.Checks {
		if check.OK {
			checksOK++
		}
	}
	return Projection{
		ID:       record.ID,
		Tenant:   record.Tenant,
		Region:   record.Region,
		Amount:   record.Amount,
		Score:    record.Amount/100 + uint64(len(record.Tags)*3+checksOK*7),
		Tags:     record.Tags,
		ChecksOK: checksOK,
		Message:  record.Message,
	}
}

func fnv1a64Update(state uint64, text []byte) uint64 {
	for _, value := range text {
		state ^= uint64(value)
		state *= 0x00000100000001b3
	}
	return state
}

func main() {
	records := flag.Int("records", defaultRecords, "number of records")
	rounds := flag.Int("rounds", defaultRounds, "number of parse rounds")
	flag.Parse()
	if *records < 1 {
		fmt.Fprintln(os.Stderr, "--records must be >= 1")
		os.Exit(2)
	}
	if *rounds < 1 {
		fmt.Fprintln(os.Stderr, "--rounds must be >= 1")
		os.Exit(2)
	}

	payload, lines := buildPayload(*records)
	inputBytes := len(payload)
	var checksum uint64 = 0xcbf29ce484222325
	var matched uint64
	var outputBytes uint64
	started := time.Now()

	for round := 0; round < *rounds; round++ {
		for _, line := range lines {
			var record Record
			if err := json.Unmarshal([]byte(line), &record); err != nil {
				fmt.Fprintln(os.Stderr, err)
				os.Exit(3)
			}
			if !includeRecord(record) {
				continue
			}
			projected, err := json.Marshal(projectRecord(record))
			if err != nil {
				fmt.Fprintln(os.Stderr, err)
				os.Exit(3)
			}
			checksum = fnv1a64Update(checksum, projected)
			checksum = fnv1a64Update(checksum, []byte("\n"))
			outputBytes += uint64(len(projected) + 1)
			matched++
		}
	}
	wallNs := uint64(time.Since(started).Nanoseconds())
	secs := float64(wallNs) / 1e9
	recordsPerSec := float64(matched) / secs
	miBPerSec := float64(inputBytes) / (1024.0 * 1024.0) / secs

	var metrics bytes.Buffer
	fmt.Fprintf(&metrics,
		`{"matched":%d,"records":%d,"rounds":%d,"input_bytes":%d,"output_bytes":%d,"records_per_sec":%g,"mi_b_per_sec":%g,"wall_ns":%d}`,
		matched, *records, *rounds, inputBytes, outputBytes, recordsPerSec, miBPerSec, wallNs)
	fmt.Fprintf(os.Stdout, "METRICS %s\n", metrics.String())
	fmt.Fprintln(os.Stdout, checksum)
}
