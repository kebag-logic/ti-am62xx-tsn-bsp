// SPDX-FileCopyrightText: Copyright (c) 2026 Kebag-Logic
// SPDX-License-Identifier: Apache-2.0

package main

import (
	"os"
	"path/filepath"
	"strings"
	"testing"
)

// Round 1 ignored what followed a command: "setup -from DIR" was a setup
// that downloaded.
func TestCommandsRefuseWhatTheyDoNotTake(t *testing.T) {
	noFetch(t)
	k := t.TempDir()
	os.WriteFile(filepath.Join(k, "versions.txt"), nil, 0o644)
	data := t.TempDir()
	// each refusal names the command's own rule, before the command runs
	for _, c := range []struct {
		args []string
		want string
	}{
		{[]string{"run", "now"}, "run takes no arguments"},
		{[]string{"version", "x"}, "version takes no arguments"},
		{[]string{"setup", "-from", t.TempDir(), "extra"}, "setup takes only -from DIR"},
		{[]string{"setup", "-bogus"}, "-bogus"},
		{[]string{"-trial", "setup"}, "-trial goes with run"},
		{[]string{"start"}, `unknown command "start"`},
	} {
		err := launch(append([]string{"-kit", k, "-data", data}, c.args...))
		if err == nil || !strings.Contains(err.Error(), c.want) {
			t.Errorf("launch %q = %v, want %q", c.args, err, c.want)
		}
	}
}

// Before a report exists, only the screen can tell what happened.
func TestATrialWithoutAReportSaysSo(t *testing.T) {
	k := t.TempDir()
	os.WriteFile(filepath.Join(k, "versions.txt"), nil, 0o644)
	for _, args := range [][]string{{"-kit", t.TempDir()}, {"-kit", k, "-data", t.TempDir()}} {
		err := launch(append(args, "-trial"))
		if err == nil || !strings.HasSuffix(err.Error(), "\nThere is no report: tell us the text above") {
			t.Errorf("launch %q = %v", args, err)
		}
	}
}

// With a report, its name is the last word, and nothing denies it.
func TestAFailedTrialEndsWithItsReportsName(t *testing.T) {
	k, data := t.TempDir(), trialFolder(t)
	os.WriteFile(filepath.Join(k, "versions.txt"), []byte("broken\n"), 0o644)
	err := launch([]string{"-kit", k, "-data", data, "-trial"})
	if err == nil || !strings.HasSuffix(err.Error(), "the one file to send: "+reportFile(t, data)) {
		t.Fatalf("launch = %v", err)
	}
}

func TestAKitWithoutVersionsIsRefused(t *testing.T) {
	err := launch([]string{"-kit", t.TempDir(), "-data", t.TempDir(), "version"})
	if err == nil || !strings.Contains(err.Error(), "no versions.txt") {
		t.Fatalf("launch = %v", err)
	}
}
