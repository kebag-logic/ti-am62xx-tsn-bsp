// SPDX-FileCopyrightText: Copyright (c) 2026 Kebag-Logic
// SPDX-License-Identifier: Apache-2.0

package main

import (
	"context"
	"errors"
	"fmt"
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
// plays a child program that listens as the variable says. Its listeners
// stay open until it exits: one the collector closed would not be seen.
func TestHelperChild(t *testing.T) {
	var held []net.Listener
	switch os.Getenv("MILAN_HELPER") {
	case "":
		return
	case "loopback":
		held = append(held, listen("127.0.0.1:0"))
	case "wide":
		held = append(held, listen("0.0.0.0:0"))
	case "late-wide":
		// starts well, then opens a listener beyond loopback once the test
		// creates the file MILAN_HELPER_WIDEN names: after the start, however
		// long the start's check takes. With no file, it says so and exits
		// instead: a wide listener the test did not ask for would let it pass.
		held = append(held, listen("127.0.0.1:0"))
		widen := os.Getenv("MILAN_HELPER_WIDEN")
		if !waitForFile(widen, widenWait) {
			fmt.Fprintf(os.Stderr, "late-wide: no %s within %s: the wait timed out, no wide listener\n", widen, widenWait)
			os.Exit(4)
		}
		held = append(held, listen("0.0.0.0:0"))
	case "exit":
		os.Exit(3)
	}
	time.Sleep(time.Minute)
	runtime.KeepAlive(held)
	os.Exit(0)
}

// listen opens a listener for the helper, or ends it: a bind that failed
// would leave nothing for the check to see.
func listen(addr string) net.Listener {
	l, err := net.Listen("tcp", addr)
	if err != nil {
		os.Exit(5)
	}
	return l
}

// widenWait is how long the late-wide helper waits for the test's file.
const widenWait = time.Minute

// waitForFile reports whether path came to exist within limit.
func waitForFile(path string, limit time.Duration) bool {
	for end := time.Now().Add(limit); time.Now().Before(end); time.Sleep(10 * time.Millisecond) {
		if _, err := os.Stat(path); err == nil {
			return true
		}
	}
	return false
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
	return startHelpersIn(t, t.TempDir(), modes...)
}

// startHelpersIn starts the helpers with data as their data folder: each
// one's output is in logs/MODE.log there.
func startHelpersIn(t *testing.T, data string, modes ...string) ([]*child, error) {
	t.Helper()
	var cmds []namedCmd
	for _, m := range modes {
		cmds = append(cmds, helper(m))
	}
	children, err := startChildren(context.Background(), cmds, data, 10*time.Second)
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
	data := t.TempDir()
	// added after TempDir's, so it runs before the folder goes: any failure,
	// at the start or in serve, shows what the helper said
	t.Cleanup(func() {
		if t.Failed() {
			said, _ := os.ReadFile(filepath.Join(data, "logs", "late-wide.log"))
			t.Logf("the helper said: %q", said)
		}
	})
	widen := filepath.Join(data, "widen")
	t.Setenv("MILAN_HELPER_WIDEN", widen)
	children, err := startHelpersIn(t, data, "late-wide")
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
	err = run(context.Background(), t.TempDir(), data, false)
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
	if err := run(context.Background(), k, data, false); err == nil || !strings.Contains(err.Error(), "run setup first") {
		t.Fatalf("run with nothing installed = %v", err)
	}
	if err := setup(context.Background(), k, data, from); err != nil {
		t.Fatal(err)
	}
	// the same version, re-pinned: what is installed is no longer what is pinned
	k, _ = kit(t, newRelease(t, "1.0", "two"))
	if err := run(context.Background(), k, data, false); err == nil || !strings.Contains(err.Error(), "run setup first") {
		t.Fatalf("run on a re-pinned kit = %v", err)
	}
}

func TestTheDataFolderIsTheUsersAlone(t *testing.T) {
	if runtime.GOOS == "windows" {
		t.Skip("Windows has no such mode: the profile's own rights hold there")
	}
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

// A check that cannot tell stops the start as a wide listener does, and says
// that it was the check: the program's own log would hold nothing.
func TestAListenerCheckThatFailsStopsTheStart(t *testing.T) {
	old := listenCheck
	listenCheck = func(int) (bool, error) { return false, errors.New("no lsof here") }
	t.Cleanup(func() { listenCheck = old })
	children, err := startChildren(context.Background(), []namedCmd{helper("loopback")}, t.TempDir(), 500*time.Millisecond)
	if err == nil || !strings.Contains(err.Error(), "cannot be checked: no lsof here") || children != nil {
		t.Fatalf("startChildren = %v, %v", children, err)
	}
}

// Ctrl-C in a terminal reaches the children too. When their end is seen
// first, the run was still stopped as asked: a trial's report must not say
// that it failed. Twenty times, since select picks at random.
func TestAChildEndedByTheStopIsNoFailure(t *testing.T) {
	ctx, cancel := context.WithCancel(context.Background())
	cancel()
	for i := 0; i < 20; i++ {
		c := &child{name: "grafana", done: make(chan struct{}), err: errors.New("interrupt")}
		close(c.done)
		tr := fakeTracker(t, newWorld())
		tr.list = func() ([]adapter, error) {
			time.Sleep(5 * time.Millisecond) // the first scan ends with both seen
			return nil, nil
		}
		if err := serve(ctx, tr, []*child{c}); err != nil {
			t.Fatal(err)
		}
	}
}

// A check that stopped working is no check: the kit must not go on for days
// with a listener that nobody looks at.
func TestAListenerCheckThatGoesBlindStopsTheKit(t *testing.T) {
	ok, blind, silent := func() (bool, error) { return true, nil }, func() (bool, error) { return false, errors.New("no table") },
		func() (bool, error) { return false, nil }
	old := listenCheck
	t.Cleanup(func() { listenCheck = old })
	for name, c := range map[string]struct {
		checks []func() (bool, error)
		stops  bool
	}{
		"three in a row":               {[]func() (bool, error){ok, blind, blind, blind}, true},
		"no listener at all":           {[]func() (bool, error){silent, silent, silent}, true},
		"two, one that tells, and two": {[]func() (bool, error){blind, blind, ok, blind, blind}, false},
	} {
		w := &listenerWatch{children: []*child{{name: "grafana", cmd: &exec.Cmd{Process: &os.Process{Pid: 1}}}}, blind: map[*child]int{}}
		var err error
		for n, check := range c.checks {
			if err != nil {
				t.Errorf("%s: stopped before check %d: %v", name, n, err)
			}
			listenCheck = func(int) (bool, error) { return check() }
			err = w.check()
		}
		if c.stops && (err == nil || describe(err) != "listeners-unknown" || !strings.Contains(err.Error(), "may be open to the network")) {
			t.Errorf("%s: check = %v", name, err)
		}
		if !c.stops && err != nil {
			t.Errorf("%s: check = %v", name, err)
		}
	}
}

// A stop that comes while the kit starts: no program may start after it.
func TestAStopBeforeTheStartStartsNothing(t *testing.T) {
	ctx, cancel := context.WithCancel(context.Background())
	cancel()
	data := t.TempDir()
	children, err := startChildren(ctx, []namedCmd{helper("loopback")}, data, time.Minute)
	if children != nil || !errors.Is(err, context.Canceled) {
		t.Fatalf("startChildren = %v, %v", children, err)
	}
	if _, err := os.Stat(filepath.Join(data, "logs")); err == nil {
		t.Fatal("a program was started after the stop")
	}
}

// Nor may the wait for a program that does not listen yet hold the stop up.
func TestAStopDuringTheStartEndsTheWait(t *testing.T) {
	old := listenCheck
	t.Cleanup(func() { listenCheck = old })
	ctx, cancel := context.WithCancel(context.Background())
	listenCheck = func(int) (bool, error) { cancel(); return false, nil }
	started := helper("loopback")
	start := time.Now()
	_, err := startChildren(ctx, []namedCmd{started}, t.TempDir(), time.Minute)
	if !errors.Is(err, context.Canceled) || time.Since(start) > 30*time.Second {
		t.Fatalf("startChildren = %v after %s", err, time.Since(start))
	}
	if started.cmd.ProcessState == nil {
		t.Fatal("the program was left running")
	}
}
