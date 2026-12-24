// SPDX-FileCopyrightText: Copyright (c) 2026 Kebag-Logic
// SPDX-License-Identifier: Apache-2.0

package main

import (
	"context"
	"errors"
	"net"
	"os"
	"os/exec"
	"path/filepath"
	"runtime"
	"strings"
	"testing"
	"time"
)

// TestHelperChild is not a test: run with MILAN_HELPER set, the test binary
// plays a child program that listens as the variable says.
func TestHelperChild(t *testing.T) {
	switch os.Getenv("MILAN_HELPER") {
	case "":
		return
	case "loopback":
		net.Listen("tcp", "127.0.0.1:0")
	case "wide":
		net.Listen("tcp", "0.0.0.0:0")
	case "late-wide":
		// starts well, then opens a listener beyond loopback once the test
		// creates the file MILAN_HELPER_WIDEN names: after the start, however
		// long the start's check takes
		net.Listen("tcp", "127.0.0.1:0")
		waitForFile(os.Getenv("MILAN_HELPER_WIDEN"), time.Minute)
		net.Listen("tcp", "0.0.0.0:0")
	case "exit":
		os.Exit(3)
	}
	time.Sleep(time.Minute)
	os.Exit(0)
}

// waitForFile waits until path exists, or for at most limit.
func waitForFile(path string, limit time.Duration) {
	for end := time.Now().Add(limit); time.Now().Before(end); time.Sleep(10 * time.Millisecond) {
		if _, err := os.Stat(path); err == nil {
			return
		}
	}
}

func helper(mode string) namedCmd {
	cmd := exec.Command(os.Args[0], "-test.run=^TestHelperChild$")
	cmd.Env = append(os.Environ(), "MILAN_HELPER="+mode)
	return namedCmd{mode, cmd}
}

func linuxOnly(t *testing.T) {
	if runtime.GOOS != "linux" {
		t.Skip("listeners are checked on Linux only")
	}
}

func startHelpers(t *testing.T, modes ...string) ([]*child, error) {
	t.Helper()
	var cmds []namedCmd
	for _, m := range modes {
		cmds = append(cmds, helper(m))
	}
	children, err := startChildren(cmds, t.TempDir(), 10*time.Second)
	t.Cleanup(func() { stopAll(children) })
	return children, err
}

func TestChildrenOnLoopbackStart(t *testing.T) {
	linuxOnly(t)
	if _, err := startHelpers(t, "loopback", "loopback"); err != nil {
		t.Fatal(err)
	}
}

func TestAChildListeningBeyondLoopbackStopsTheStart(t *testing.T) {
	linuxOnly(t)
	_, err := startHelpers(t, "loopback", "wide")
	if !errors.Is(err, errNotLoopback) {
		t.Fatalf("startChildren = %v", err)
	}
}

func TestAChildThatExitsAtStartStopsTheStart(t *testing.T) {
	linuxOnly(t)
	_, err := startHelpers(t, "exit")
	if err == nil || !strings.Contains(err.Error(), "exited at start") {
		t.Fatalf("startChildren = %v", err)
	}
}

// Round 1 checked the listeners once, at start: one opened later stayed.
// The later one opens when the test says, after the start: a start's check
// that takes long, on a host with a large TCP table, cannot see it first.
func TestServeStopsOnALaterListenerBeyondLoopback(t *testing.T) {
	linuxOnly(t)
	old := scanEvery
	scanEvery = 50 * time.Millisecond
	t.Cleanup(func() { scanEvery = old })
	widen := filepath.Join(t.TempDir(), "widen")
	t.Setenv("MILAN_HELPER_WIDEN", widen)
	children, err := startHelpers(t, "late-wide")
	if err != nil {
		t.Fatal(err)
	}
	if err := os.WriteFile(widen, nil, 0o600); err != nil {
		t.Fatal(err)
	}
	ctx, cancel := context.WithTimeout(context.Background(), 10*time.Second)
	defer cancel()
	err = serve(ctx, fakeTracker(t, newWorld()), children)
	if !errors.Is(err, errNotLoopback) {
		t.Fatalf("serve = %v", err)
	}
}

func TestServeStopsWhenAChildExits(t *testing.T) {
	c := &child{name: "grafana", done: make(chan struct{}), err: errors.New("exit status 1")}
	close(c.done)
	err := serve(context.Background(), fakeTracker(t, newWorld()), []*child{c})
	if err == nil || !strings.Contains(err.Error(), "grafana exited") {
		t.Fatalf("serve = %v", err)
	}
}

// Round 1 let a second launcher rewrite the first one's targets file.
func TestASecondLauncherStopsBeforeWritingAnything(t *testing.T) {
	linuxOnly(t)
	data := t.TempDir()
	release, err := lockData(data)
	if err != nil {
		t.Fatal(err)
	}
	defer release()
	targets := filepath.Join(data, "targets.json")
	os.WriteFile(targets, []byte("the first launcher's\n"), 0o600)
	err = run(context.Background(), t.TempDir(), data)
	if err == nil || !strings.Contains(err.Error(), "another milan-telemetry") {
		t.Fatalf("run = %v", err)
	}
	if got, _ := os.ReadFile(targets); string(got) != "the first launcher's\n" {
		t.Fatalf("targets file now %q", got)
	}
	err = setupCommand(context.Background(), paths{kit: t.TempDir(), data: data}, nil)
	if err == nil || !strings.Contains(err.Error(), "another milan-telemetry") {
		t.Fatalf("setup under a running launcher = %v", err)
	}
}

func TestTheLockIsFreeAgainOnRelease(t *testing.T) {
	data := t.TempDir()
	release, err := lockData(data)
	if err != nil {
		t.Fatal(err)
	}
	release()
	again, err := lockData(data)
	if err != nil {
		t.Fatal(err)
	}
	again()
}

func TestRunNeedsThePinnedInstallation(t *testing.T) {
	linuxOnly(t)
	noFetch(t)
	r := newRelease(t, "1.0", "one")
	k, from := kit(t, r)
	data := t.TempDir()
	if err := run(context.Background(), k, data); err == nil || !strings.Contains(err.Error(), "run setup first") {
		t.Fatalf("run with nothing installed = %v", err)
	}
	if err := setup(context.Background(), k, data, from); err != nil {
		t.Fatal(err)
	}
	// the same version, re-pinned: what is installed is no longer what is pinned
	k, _ = kit(t, newRelease(t, "1.0", "two"))
	if err := run(context.Background(), k, data); err == nil || !strings.Contains(err.Error(), "run setup first") {
		t.Fatalf("run on a re-pinned kit = %v", err)
	}
}

func TestTheDataFolderIsTheUsersAlone(t *testing.T) {
	data := filepath.Join(t.TempDir(), "data")
	os.Mkdir(data, 0o755)
	if err := makeDataFolder(data); err != nil {
		t.Fatal(err)
	}
	if info, _ := os.Stat(data); info.Mode().Perm() != 0o700 {
		t.Fatalf("data folder mode %v", info.Mode().Perm())
	}
}

func TestChildrenDoNotInheritGrafanaOrMemorySettings(t *testing.T) {
	t.Setenv("GF_SECURITY_ADMIN_PASSWORD", "x")
	t.Setenv("GF_SERVER_HTTP_ADDR", "0.0.0.0")
	t.Setenv("GOMEMLIMIT", "1TiB")
	t.Setenv("MILAN_KEEP", "1")
	env := strings.Join(childEnv("GOMEMLIMIT=48MiB"), "\n")
	if strings.Contains(env, "GF_") || strings.Contains(env, "1TiB") || !strings.Contains(env, "GOMEMLIMIT=48MiB") ||
		!strings.Contains(env, "MILAN_KEEP=1") {
		t.Fatalf("child environment:\n%s", env)
	}
}

func TestChildLogsAreTheUsersAlone(t *testing.T) {
	linuxOnly(t)
	data := t.TempDir()
	c, err := startChild("exit", helper("exit").cmd, data)
	if err != nil {
		t.Fatal(err)
	}
	<-c.done
	dir, _ := os.Stat(filepath.Join(data, "logs"))
	file, _ := os.Stat(filepath.Join(data, "logs", "exit.log"))
	if dir.Mode().Perm() != 0o700 || file.Mode().Perm() != 0o600 {
		t.Fatalf("logs %v, log %v", dir.Mode().Perm(), file.Mode().Perm())
	}
}
