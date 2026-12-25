// SPDX-FileCopyrightText: Copyright (c) 2026 Kebag-Logic
// SPDX-License-Identifier: Apache-2.0

package main

import (
	"errors"
	"log"
	"os"
	"path/filepath"
	"strings"
	"testing"
)

// A system never tried must say so, not half work.
func TestASystemOnTrialStartsOnlyWhenAsked(t *testing.T) {
	for _, c := range []struct {
		goos  string
		trial bool
		ok    bool
	}{{"linux", false, true}, {"linux", true, true}, {"windows", false, false}, {"windows", true, true}, {"darwin", false, false}, {"freebsd", false, false}} {
		err := allowed(c.goos, c.trial)
		if (err == nil) != c.ok {
			t.Errorf("allowed(%s, %t) = %v", c.goos, c.trial, err)
		}
		if err != nil && (!strings.Contains(err.Error(), "never run") || !strings.Contains(err.Error(), "-trial")) {
			t.Errorf("%s: %v gives no reason, or no way on", c.goos, err)
		}
	}
}

func readReport(t *testing.T, data string) string {
	t.Helper()
	text, err := os.ReadFile(filepath.Join(data, "trial-report.txt"))
	if err != nil {
		t.Fatal(err)
	}
	return string(text)
}

// The report is the one file a user sends: it has to tell the story alone,
// a second run's beside the first's.
func TestTheReportHoldsTheLogWithoutTheMACs(t *testing.T) {
	data := t.TempDir()
	for run := 0; run < 2; run++ {
		r, err := startReport(t.TempDir(), data)
		if err != nil {
			t.Fatal(err)
		}
		log.Print(joined("adapter en|x021234567801: nothing answers"))
		r.finish(nil)
	}
	log.Print("after the end")
	got := readReport(t, data)
	if strings.Count(got, "adapter <MAC>: nothing answers") != 2 || strings.Count(got, "milan-telemetry dev on ") != 2 ||
		strings.Count(got, "stopped as asked") != 2 || strings.Contains(got, "after the end") {
		t.Fatalf("report:\n%s", got)
	}
}

// When a program fails to start, its own last words are the reason.
func TestAFailedTrialReportsTheEndOfTheLogs(t *testing.T) {
	data := t.TempDir()
	os.Mkdir(filepath.Join(data, "logs"), 0o700)
	lines := "the first line\n" + strings.Repeat("a line\n", logTail-1) + "cannot listen on 192.0.2.7\n"
	os.WriteFile(filepath.Join(data, "logs", "grafana.log"), []byte(lines), 0o600)
	r, err := startReport(t.TempDir(), data)
	if err != nil {
		t.Fatal(err)
	}
	r.finish(errors.New("grafana exited at start"))
	got := readReport(t, data)
	for _, want := range []string{"failed: grafana exited at start", "cannot listen on <address>", "the end of prometheus.log"} {
		if !strings.Contains(got, want) {
			t.Errorf("no %q in the report:\n%s", want, got)
		}
	}
	if strings.Contains(got, "the first line") {
		t.Errorf("more than the last %d lines:\n%s", logTail, got)
	}
}
