// SPDX-FileCopyrightText: Copyright (c) 2026 Kebag-Logic
// SPDX-License-Identifier: Apache-2.0

package main

import (
	"context"
	"os"
	"os/exec"
	"path/filepath"
	"strings"
	"syscall"
	"testing"
	"time"
)

// The whole of a trial, through the program's own entry: it finds no board,
// and its terminal's window is closed.
func TestATrialEndsWithItsWindow(t *testing.T) {
	if kit := os.Getenv("MILAN_TRIAL_KIT"); kit != "" {
		sysfsRoot = os.Getenv("MILAN_TRIAL_SYSFS")
		if err := launch([]string{"-kit", kit, "-data", os.Getenv("MILAN_TRIAL_DATA"), "-trial"}); err != nil {
			t.Fatal(err)
		}
		return
	}
	program := "#!/bin/sh\nexec '" + os.Args[0] + "' '-test.run=^TestHelperChild$'\n"
	r := release{version: "1.0", prom: tarGz(t, entry{name: "p/prometheus", body: program}), graf: tarGz(t, entry{name: "g/bin/grafana", body: program})}
	r.promSum, r.grafSum = sum(r.prom), sum(r.graf)
	k, from := kit(t, r)
	os.WriteFile(filepath.Join(k, "prometheus.yml"), nil, 0o600)
	data, sysfs := trialFolder(t), t.TempDir()
	os.MkdirAll(filepath.Join(sysfs, "class/net"), 0o700)
	if err := setup(context.Background(), k, data, from); err != nil {
		t.Fatal(err)
	}
	launcher := exec.Command(os.Args[0], "-test.run=^TestATrialEndsWithItsWindow$")
	launcher.Env = append(os.Environ(), "MILAN_TRIAL_KIT="+k, "MILAN_TRIAL_DATA="+data, "MILAN_TRIAL_SYSFS="+sysfs, "MILAN_HELPER=loopback")
	var said strings.Builder
	launcher.Stdout, launcher.Stderr = &said, &said
	if err := launcher.Start(); err != nil {
		t.Fatal(err)
	}
	for end := time.Now().Add(30 * time.Second); time.Now().Before(end); time.Sleep(20 * time.Millisecond) {
		if files, _ := filepath.Glob(filepath.Join(data, "trial-report-*.txt")); len(files) == 1 && strings.Contains(readReport(t, data), "adapters:") {
			break
		}
	}
	launcher.Process.Signal(syscall.SIGHUP)
	if err := launcher.Wait(); err != nil {
		t.Fatalf("%v, it said:\n%s", err, said.String())
	}
	if got, want := steps(t, data), "programs: installed; programs: running, on loopback only; adapters: 0 on USB; end: stopped as asked"; got != want {
		t.Errorf("report %q, want %q", got, want)
	}
	if !strings.Contains(said.String(), "the one file to send: "+reportFile(t, data)+"\n") {
		t.Errorf("it said:\n%s", said.String())
	}
}

// A program that ends at once: the report names it, and none of its words.
func TestAProgramThatEndsAtTheStartIsNamed(t *testing.T) {
	noFetch(t)
	program := "#!/bin/sh\necho 'Maple Studio SN-ZX54321'\nexit 3\n"
	r := release{version: "1.0", prom: tarGz(t, entry{name: "p/prometheus", body: program}), graf: tarGz(t, entry{name: "g/bin/grafana", body: program})}
	r.promSum, r.grafSum = sum(r.prom), sum(r.graf)
	k, from := kit(t, r)
	os.WriteFile(filepath.Join(k, "prometheus.yml"), nil, 0o600)
	data := trialFolder(t)
	if err := setup(context.Background(), k, data, from); err != nil {
		t.Fatal(err)
	}
	err := run(context.Background(), k, data, true)
	if got := steps(t, data); err == nil || got != "programs: installed; end: failed, prometheus" {
		t.Errorf("run = %v, report %q", err, got)
	}
}
