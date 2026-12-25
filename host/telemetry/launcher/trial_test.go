// SPDX-FileCopyrightText: Copyright (c) 2026 Kebag-Logic
// SPDX-License-Identifier: Apache-2.0

package main

import (
	"context"
	"errors"
	"fmt"
	"net/url"
	"os"
	"path/filepath"
	"regexp"
	"slices"
	"strings"
	"syscall"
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

// reportLine is every line a report may hold. A new kind of line has to be
// added here: numbers, USB IDs and our own words only.
var reportLine = regexp.MustCompile(`^(` + strings.Join([]string{
	`milan-telemetry [0-9a-z.-]+, [a-z]+ ([0-9.]+|unknown), [a-z0-9]+ with [0-9]+ CPUs, [0-9-]{10}`,
	` *[0-9]+ s  programs: (installed|running, on loopback only)`,
	` *[0-9]+ s  adapters: [0-9]+ on USB(, [a-z-]+(, system error [0-9]+)?)?`,
	` *[0-9]+ s  adapter [0-9]+: (USB [0-9a-f]{4}:[0-9a-f]{4}|gone|no board, [a-z-]+)`,
	` *[0-9]+ s  board [0-9]+: (found on adapter [0-9]+|left, [0-9]+ pages served, [0-9]+ scrapes failed)`,
	` *[0-9]+ s  end: (stopped as asked|failed, [a-z-]+(, system error [0-9]+)?)`,
}, "|") + `)$`)

// steps returns the report's lines without their times, each one checked.
func steps(t *testing.T, data string) string {
	t.Helper()
	text := readReport(t, data)
	var found []string
	for _, line := range strings.Split(strings.TrimSpace(text), "\n") {
		if line != "" && !reportLine.MatchString(line) {
			t.Errorf("the report holds %q", line)
		}
		if _, step, ok := strings.Cut(line, " s  "); ok {
			found = append(found, step)
		}
	}
	return strings.Join(found, "; ")
}

func newReport(t *testing.T) (*trialReport, string) {
	t.Helper()
	data := t.TempDir()
	r, err := startReport(data)
	if err != nil {
		t.Fatal(err)
	}
	return r, data
}

// Every name around the launcher is one that somebody chose: none may reach
// the file that is sent to us, and it still has to tell what happened.
func TestTheReportTellsTheStoryWithoutAName(t *testing.T) {
	const adapterName, serial, alias = "Studio Maple", "SN-ZX54321", "Juniper-Room7"
	board := usbAdapter(adapterName+" "+serial, 4, mac1)
	other := usbAdapter("Al Example's dock", 5, mac2)
	other.USB = "0bda:8153"
	w := newWorld(board, other)
	w.board(at(mac1, board.Name), "maple-model")
	tr := fakeTracker(t, w)
	tr.aliases[mac1] = alias
	r, data := newReport(t)
	tr.report = r
	searchErr := error(nil)
	tr.list = func() ([]adapter, error) { return w.plugged, searchErr }

	tr.scan(context.Background())
	tr.scan(context.Background()) // nothing new: nothing told
	w.plugged = []adapter{other}
	tr.scan(context.Background())
	w.plugged = []adapter{board, other}
	delete(w.answers, at(mac1, board.Name))
	tr.scan(context.Background()) // back, its exporter not there yet
	tr.scan(context.Background())
	w.board(at(mac1, board.Name), "maple-model")
	searchErr = fmt.Errorf(`key {%s} of %s: %w`, serial, "Al Example", syscall.Errno(5))
	tr.scan(context.Background())
	tr.scan(context.Background())
	tr.closeAll()
	tr.boards = map[string]*tracked{}
	end := coded(downloadFailed, &url.Error{Op: "Get", URL: "https://proxy.office.example/x", Err: errors.New("lookup proxy.office.example")})
	err := r.finish(end)

	want := "adapters: 2 on USB; adapter 1: USB 1d6b:0104; adapter 2: USB 0bda:8153; board 1: found on adapter 1; " +
		"adapters: 1 on USB; adapter 1: gone; board 1: left, 0 pages served, 0 scrapes failed; " +
		"adapters: 2 on USB; adapter 1: USB 1d6b:0104; adapter 1: no board, no-answer; " +
		"adapters: 2 on USB, adapters-unknown, system error 5; board 1: found on adapter 1; " +
		"board 1: left, 0 pages served, 0 scrapes failed; end: failed, download"
	if got := steps(t, data); got != want {
		t.Errorf("report:\n%s\nwant:\n%s", got, want)
	}
	text := strings.ToLower(readReport(t, data))
	for _, private := range []string{"maple", serial, "juniper", "example", "proxy", mac1, mac2, "fe80", filepath.Base(data)} {
		if strings.Contains(text, strings.ToLower(private)) {
			t.Errorf("the report holds %q:\n%s", private, text)
		}
	}
	// the user's own window still has the whole message, the file's name last
	if err == nil || !strings.Contains(err.Error(), "proxy.office.example") || !strings.HasSuffix(err.Error(), filepath.Join(data, "trial-report.txt")) {
		t.Errorf("finish = %v", err)
	}
	if w.said("adapter search") != 1 {
		t.Errorf("one search error told %d times", w.said("adapter search"))
	}
}

// Each probe failure in our words: one left out would read as "other".
func TestEveryProbeFailureHasItsWord(t *testing.T) {
	for kind := noAnswer; kind <= adapterChanged; kind++ {
		if probeOutcome[kind] == "" {
			t.Errorf("failure %d has none", kind)
		}
	}
	for _, name := range []string{"prometheus", "grafana"} {
		if childFailed[name] == "" {
			t.Errorf("%s has none", name)
		}
	}
}

// trialFolder is a new trial's folder, made as run makes it.
func trialFolder(t *testing.T) string {
	t.Helper()
	data := filepath.Join(t.TempDir(), "trial")
	if err := makeTrialFolder(data); err != nil {
		t.Fatal(err)
	}
	return data
}

// The end is written from what run returns: a trial that failed must not say
// that it was stopped.
func TestAFailedTrialSaysWhatFailed(t *testing.T) {
	broken := t.TempDir()
	os.WriteFile(filepath.Join(broken, "versions.txt"), []byte("broken\n"), 0o644)
	good, _ := kit(t, newRelease(t, "1.0", "one"))
	old := fetch
	t.Cleanup(func() { fetch = old })
	for _, c := range []struct {
		kit      string
		fetch    func(context.Context, string, string) error
		settings string
		want     string
	}{
		{kit: broken, want: "end: failed, kit-files"},
		{kit: good, settings: `{"tokens": {"S3cretToken": "x"}}`, want: "end: failed, settings"},
		{kit: good, want: "end: failed, download, system error 7",
			fetch: func(context.Context, string, string) error { return syscall.Errno(7) }},
		{kit: good, want: "end: failed, archive-hash",
			fetch: func(_ context.Context, _, path string) error {
				os.MkdirAll(filepath.Dir(path), 0o700)
				return os.WriteFile(path, []byte("another file"), 0o600)
			}},
	} {
		data := trialFolder(t)
		if c.settings != "" {
			os.WriteFile(filepath.Join(data, "settings.json"), []byte(c.settings), 0o600)
		}
		fetch = c.fetch
		err := run(context.Background(), c.kit, data, true)
		if got := steps(t, data); got != c.want {
			t.Errorf("report %q, want %q (run = %v)", got, c.want, err)
		}
		if err == nil || !strings.HasSuffix(err.Error(), filepath.Join(data, "trial-report.txt")) {
			t.Errorf("run = %v: the report's name is not the last thing said", err)
		}
	}
}

// A Ctrl-C during the download is the user's choice, not a fault.
func TestATrialStoppedDuringTheDownloadIsNoFailure(t *testing.T) {
	k, _ := kit(t, newRelease(t, "1.0", "one"))
	ctx, cancel := context.WithCancel(context.Background())
	old := fetch
	fetch = func(ctx context.Context, _, _ string) error { cancel(); return ctx.Err() }
	t.Cleanup(func() { fetch = old })
	data := trialFolder(t)
	if err := run(ctx, k, data, true); err != nil {
		t.Errorf("run = %v", err)
	}
	if got := steps(t, data); got != "end: stopped as asked" {
		t.Errorf("report %q", got)
	}
}

// The sheet tells the user to delete the trial's folder: it may never be one
// that was there before.
func TestATrialTakesOnlyAFolderOfItsOwn(t *testing.T) {
	theirs := t.TempDir()
	note := filepath.Join(theirs, "settings.json")
	os.WriteFile(note, []byte("mine"), 0o600)
	err := run(context.Background(), t.TempDir(), theirs, true)
	if err == nil || !strings.Contains(err.Error(), "no trial made it") {
		t.Errorf("run in a folder of the user's = %v", err)
	}
	if left, _ := os.ReadDir(theirs); len(left) != 1 {
		t.Errorf("the user's folder now holds %v", left)
	}
	if err := makeTrialFolder(trialFolder(t)); err != nil {
		t.Errorf("an earlier trial's folder: %v", err)
	}
	for _, name := range []string{"HOME", "LOCALAPPDATA", "XDG_DATA_HOME"} {
		t.Setenv(name, t.TempDir())
	}
	usual, err1 := dataFolder(false)
	trials, err2 := dataFolder(true)
	if err1 != nil || err2 != nil || usual == trials || filepath.Dir(usual) != filepath.Dir(trials) {
		t.Errorf("dataFolder: %q %v, a trial's %q %v", usual, err1, trials, err2)
	}
}

// Windows can print a user's own greeting before its version.
func TestTheSystemsVersionIsANumber(t *testing.T) {
	for text, want := range map[string]string{
		"Welcome to Maple Studio\r\nMicrosoft Windows [Version 10.0.22631.4602]\r\n": "10.0.22631.4602", "14.5\n": "14.5", "no version": "",
	} {
		if got := string(versionNumber.Find([]byte(text))); got != want {
			t.Errorf("%q: version %q, want %q", text, got, want)
		}
	}
	if !slices.Contains(versionCommand["windows"], "/d") {
		t.Error("Windows runs the user's own start commands with the version's")
	}
	if v := systemVersion(); v != "unknown" && !versionNumber.MatchString(v) {
		t.Errorf("systemVersion = %q", v)
	}
}

// The sheet asks for a second start: its story stands after the first one's.
func TestASecondRunIsAddedToTheReport(t *testing.T) {
	data := t.TempDir()
	for run := 0; run < 2; run++ {
		r, err := startReport(data)
		if err != nil {
			t.Fatal(err)
		}
		r.running()
		r.finish(nil)
	}
	one := "programs: running, on loopback only; end: stopped as asked"
	if got := steps(t, data); got != one+"; "+one || strings.Count(readReport(t, data), "milan-telemetry dev, ") != 2 {
		t.Fatalf("report:\n%s", readReport(t, data))
	}
}
