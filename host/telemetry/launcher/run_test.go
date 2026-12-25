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

// TestMain gives every test an empty disk: how full the computer's own is must
// not decide them.
func TestMain(m *testing.M) {
	spaceOn = func(string) (free, size uint64, err error) { return 1 << 40, 1 << 40, nil }
	os.Exit(m.Run())
}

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
	c, err := startChild(context.Background(), "exit", helper("exit").cmd, data)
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

// Ctrl-C in a terminal reaches the children too. When their end is seen
// first, the run was still stopped as asked: a trial's report must not say
// that it failed. Twenty times, since select picks at random.
func TestAChildEndedByTheStopIsNoFailure(t *testing.T) {
	for i := 0; i < 20; i++ {
		ctx, cancel := context.WithCancel(context.Background())
		c := &child{name: "grafana", done: make(chan struct{}), err: errors.New("interrupt")}
		tr := fakeTracker(t, newWorld())
		tr.list = func(context.Context) ([]adapter, error) {
			cancel() // during the first scan, which ends with both seen
			close(c.done)
			time.Sleep(5 * time.Millisecond)
			return nil, nil
		}
		if err := serve(ctx, tr, []*child{c}); err != nil {
			t.Fatal(err)
		}
	}
}

// checks plays one listener check after the other, and counts them.
func checks(t *testing.T, answers ...error) *int {
	t.Helper()
	n := 0
	old := listenCheck
	t.Cleanup(func() { listenCheck = old })
	listenCheck = func(context.Context, int) (bool, error) {
		n++
		switch err := answers[min(n, len(answers))-1]; err {
		case errSilent:
			return false, nil
		default:
			return err == nil, err
		}
	}
	return &n
}

// errSilent plays a child that listens nowhere: no error to the check.
var errSilent = errors.New("silent")

// A check that stopped working is no check: the kit must not go on for days
// with a listener that nobody looks at.
func TestAListenerCheckThatGoesBlindStopsTheKit(t *testing.T) {
	blind := errors.New("no table")
	c := []*child{{name: "grafana", cmd: &exec.Cmd{Process: &os.Process{Pid: 1}}}}
	for name, test := range map[string]struct {
		answers []error
		stops   int // the check that stops the kit
	}{
		"three in a row":     {[]error{nil, blind, blind, blind}, 4},
		"no listener at all": {[]error{errSilent, errSilent, errSilent}, 3},
		"both kinds":         {[]error{blind, errSilent, blind}, 3},
		"one that tells":     {[]error{blind, blind, nil, blind, blind, nil}, 0},
	} {
		checks(t, test.answers...)
		w := newListenerWatch(c)
		stopped := 0
		for n := 1; n <= len(test.answers) && stopped == 0; n++ {
			if err := w.check(context.Background()); err != nil {
				stopped = n
				if describe(err) != "listeners-unknown" || !strings.Contains(err.Error(), "may be open to the network") {
					t.Errorf("%s: check = %v", name, err)
				}
			}
		}
		if stopped != test.stops {
			t.Errorf("%s: stopped at check %d, want %d", name, stopped, test.stops)
		}
	}
}

// The start has the same limit. There, a program that listens nowhere yet is
// the usual case: Grafana prepares its database for minutes.
func TestAStartThatCannotBeCheckedStops(t *testing.T) {
	blind := errors.New("no lsof here")
	for name, test := range map[string]struct {
		answers []error
		checks  int
		starts  bool
	}{
		"three in a row":     {[]error{errSilent, blind, blind, blind, nil}, 4, false},
		"slow":               {[]error{errSilent, errSilent, errSilent, errSilent, nil}, 5, true},
		"blind now and then": {[]error{blind, blind, errSilent, blind, blind, nil}, 6, true},
	} {
		n := checks(t, test.answers...)
		children, err := startChildren(context.Background(), []namedCmd{helper("loopback")}, t.TempDir(), time.Minute)
		stopAll(children)
		if (err == nil) != test.starts || *n != test.checks {
			t.Errorf("%s: startChildren = %v after %d checks", name, err, *n)
		}
		if err != nil && (describe(err) != "listeners-unknown" || !strings.Contains(err.Error(), "no lsof here")) {
			t.Errorf("%s: startChildren = %v", name, err)
		}
	}
}

// A program is known to listen on loopback only before the next one starts.
func TestTheNextProgramWaitsForTheCheckOfTheFirst(t *testing.T) {
	checks(t, errNotLoopback)
	second := helper("loopback")
	_, err := startChildren(context.Background(), []namedCmd{helper("loopback"), second}, t.TempDir(), time.Minute)
	if !errors.Is(err, errNotLoopback) || second.cmd.Process != nil {
		t.Fatalf("startChildren = %v, the second program: %v", err, second.cmd.Process)
	}
}

// After a stop, neither the next child is checked nor the USB searched: on
// macOS each would start another program.
func TestNothingIsLookedAtAfterAStop(t *testing.T) {
	old := scanEvery
	scanEvery = time.Millisecond
	t.Cleanup(func() { scanEvery = old })
	ctx, cancel := context.WithCancel(context.Background())
	n := checks(t, nil)
	one := listenCheck
	listenCheck = func(ctx context.Context, pid int) (bool, error) { cancel(); return one(ctx, pid) }
	scans := 0
	tr := fakeTracker(t, newWorld())
	tr.list = func(context.Context) ([]adapter, error) { scans++; return nil, nil }
	running := make(chan struct{})
	defer close(running)
	c := &child{name: "grafana", done: running, cmd: &exec.Cmd{Process: &os.Process{Pid: 1}}}
	if err := serve(ctx, tr, []*child{c, c}); err != nil || *n != 1 || scans != 1 {
		t.Fatalf("serve = %v after %d checks and %d scans", err, *n, scans)
	}
	// nor the first one, when the stop comes with the tick
	if err := newListenerWatch([]*child{c}).check(ctx); err != nil || *n != 1 {
		t.Fatalf("check = %v after %d checks", err, *n)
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
}

// The look at the stop is the last thing before a start: here the stop comes
// while the log file, a pipe with no reader, takes its time to open.
func TestAStopWhileTheLogOpensStartsNothing(t *testing.T) {
	linuxOnly(t)
	data := t.TempDir()
	os.Mkdir(filepath.Join(data, "logs"), 0o700)
	pipe := filepath.Join(data, "logs", "loopback.log")
	if out, err := exec.Command("mkfifo", pipe).CombinedOutput(); err != nil {
		t.Skipf("no mkfifo: %s", out)
	}
	ctx, cancel := context.WithCancel(context.Background())
	program := helper("loopback")
	done := make(chan error, 1)
	go func() { _, err := startChildren(ctx, []namedCmd{program}, data, time.Minute); done <- err }()
	time.Sleep(100 * time.Millisecond)
	cancel()
	reader, err := os.Open(pipe)
	if err != nil {
		t.Fatal(err)
	}
	defer reader.Close()
	if err := <-done; !errors.Is(err, context.Canceled) || program.cmd.Process != nil {
		t.Fatalf("startChildren = %v, process %v", err, program.cmd.Process)
	}
}

func TestTheDiskNeedsRoomForTheProgramsOnce(t *testing.T) {
	const gb = 1_000_000_000
	for _, c := range []struct {
		free, size uint64
		installed  bool
		want       string
	}{
		{37 * gb, 256 * gb, false, ""}, {36 * gb, 256 * gb, false, "has 36 GB free and needs 37 GB"},
		{34 * gb, 256 * gb, true, ""}, {33 * gb, 256 * gb, true, "needs 34 GB"},
		{68 * gb, 500 * gb, false, ""}, {67 * gb, 500 * gb, false, "needs 68 GB"}, {0, 0, false, "needs 3 GB"},
	} {
		err := enoughSpace(c.free, c.size, c.installed)
		if (err == nil) != (c.want == "") || err != nil && !strings.Contains(err.Error(), c.want) {
			t.Errorf("%d of %d GB, installed %t: %v, want %q", c.free/gb, c.size/gb, c.installed, err, c.want)
		}
	}
	if free, size, err := diskSpace(t.TempDir()); err != nil || size == 0 || free > size {
		t.Errorf("diskSpace = %d of %d, %v", free, size, err)
	}
}

// Nor may the wait for a program that does not listen yet hold the stop up.
func TestAStopDuringTheStartEndsTheWait(t *testing.T) {
	old := listenCheck
	t.Cleanup(func() { listenCheck = old })
	ctx, cancel := context.WithCancel(context.Background())
	n := 0
	listenCheck = func(context.Context, int) (bool, error) { n++; cancel(); return false, nil }
	started := helper("loopback")
	start := time.Now()
	_, err := startChildren(ctx, []namedCmd{started}, t.TempDir(), time.Minute)
	if !errors.Is(err, context.Canceled) || n != 1 {
		t.Fatalf("startChildren = %v after %d checks and %s", err, n, time.Since(start))
	}
	if started.cmd.ProcessState == nil {
		t.Fatal("the program was left running")
	}
}
