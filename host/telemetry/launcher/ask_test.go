// SPDX-FileCopyrightText: Copyright (c) 2026 Kebag-Logic
// SPDX-License-Identifier: Apache-2.0

package main

import (
	"context"
	"os/exec"
	"testing"
	"time"
)

// A system program that hangs, or leaves a child holding its output, must not
// hang the launcher.
func TestAskEndsAProgramThatHangs(t *testing.T) {
	if _, err := exec.LookPath("sh"); err != nil {
		t.Skip("no sh to play the program")
	}
	old := askWait
	askWait = 100 * time.Millisecond
	t.Cleanup(func() { askWait = old })
	start := time.Now()
	if out, err := ask(context.Background(), "sh", "-c", "echo half; sleep 60 & sleep 60"); err == nil || out != nil {
		t.Errorf("ask = %q, %v", out, err)
	}
	if took := time.Since(start); took > 20*time.Second {
		t.Errorf("ask took %s", took)
	}
	askWait = old
	if out, err := ask(context.Background(), "sh", "-c", "echo all"); err != nil || string(out) != "all\n" {
		t.Errorf("ask = %q, %v", out, err)
	}
}
