// SPDX-FileCopyrightText: Copyright (c) 2026 Kebag-Logic
// SPDX-License-Identifier: Apache-2.0

package main

// A system counts as supported once the kit has run on a real computer with
// it, a board on its USB. Until then it is a trial: the launcher starts there
// only when asked to, in a folder of its own, and writes a report to send back.

import (
	"errors"
	"fmt"
	"io/fs"
	"os"
	"path/filepath"
	"regexp"
	"runtime"
	"slices"
	"syscall"
	"time"
)

// supported holds the systems with such a run.
var supported = []string{"linux"}

// allowed refuses a system on trial unless the user asked for the trial.
func allowed(goos string, trial bool) error {
	if trial || slices.Contains(supported, goos) {
		return nil
	}
	return fmt.Errorf("%s is on trial: this kit was built and checked for it, but never run on such a computer with a board. "+
		"To try it, start with -trial (TRIAL.md)", goos)
}

// trialMarker is the file that says a folder is a trial's own.
const trialMarker = "made-by-the-trial"

// makeTrialFolder makes the trial's folder. One that is there already must be
// an earlier trial's: the user is told to delete the folder afterwards, so it
// must never be one that holds anything else.
func makeTrialFolder(data string) error {
	if err := os.MkdirAll(filepath.Dir(data), 0o700); err != nil {
		return err
	}
	marker := filepath.Join(data, trialMarker)
	err := os.Mkdir(data, 0o700)
	if errors.Is(err, fs.ErrExist) {
		if info, err := os.Lstat(marker); err != nil || !info.Mode().IsRegular() {
			return fmt.Errorf("%s is there already, and no trial made it: give a new folder with -data", data)
		}
		return nil
	}
	if err != nil {
		return err
	}
	return os.WriteFile(marker, nil, 0o600)
}

// outcome is how a step went. The report takes these words and numbers, and no
// other text: a message, a log or a name can hold what tells one user, computer
// or board from another, and no filter knows every form of that.
type outcome string

const (
	dataFolderFailed outcome = "data-folder"
	diskFull         outcome = "disk-full"
	settingsRefused  outcome = "settings"
	kitBroken        outcome = "kit-files"
	downloadFailed   outcome = "download"
	archiveWrong     outcome = "archive-hash"
	unpackFailed     outcome = "unpack"
	installFailed    outcome = "install"
	prometheusFailed outcome = "prometheus"
	grafanaFailed    outcome = "grafana"
	listensWide      outcome = "listens-beyond-loopback"
	listenersUnknown outcome = "listeners-unknown"
	adaptersUnknown  outcome = "adapters-unknown"
	noRelayPort      outcome = "no-relay-port"
	noAnswerThere    outcome = "no-answer"
	tokenWanted      outcome = "token-wanted"
	noExporterPage   outcome = "no-exporter-page"
	otherHTTPStatus  outcome = "other-http-status"
	adapterWasRemade outcome = "adapter-changed"
	otherOutcome     outcome = "other"
)

// childFailed names the program that failed.
var childFailed = map[string]outcome{"prometheus": prometheusFailed, "grafana": grafanaFailed}

// probeOutcome is each probe failure in the report's words.
var probeOutcome = map[failure]outcome{noAnswer: noAnswerThere, tokenRefused: tokenWanted, notABoard: noExporterPage,
	otherStatus: otherHTTPStatus, adapterChanged: adapterWasRemade}

// codedError is an error with its outcome.
type codedError struct {
	code outcome
	err  error
}

func (e *codedError) Error() string { return e.err.Error() }
func (e *codedError) Unwrap() error { return e.err }

// coded gives err its outcome for the report; no error stays none.
func coded(code outcome, err error) error {
	if err == nil {
		return nil
	}
	return &codedError{code, err}
}

// describe is an error in the report's words: its outcome, and the system's
// error number when there is one.
func describe(err error) string {
	code := otherOutcome
	var c *codedError
	if errors.As(err, &c) {
		code = c.code
	}
	var number syscall.Errno
	if errors.As(err, &number) {
		return fmt.Sprintf("%s, system error %d", code, uint(number))
	}
	return string(code)
}

// trialReport is the one file a user sends back. Its methods do nothing on a
// nil report, that of a run that is no trial.
type trialReport struct {
	file     *os.File
	start    time.Time
	adapters map[string]int  // each adapter's number, by its MAC, in the order seen
	plugged  map[string]bool // the adapters of the last search
	boards   map[string]int  // each board's number, by its adapter's MAC
	search   string          // how the last search went
}

// startReport adds a run to trial-report.txt.
func startReport(data string) (*trialReport, error) {
	f, err := os.OpenFile(filepath.Join(data, "trial-report.txt"), os.O_WRONLY|os.O_CREATE|os.O_APPEND, 0o600)
	if err != nil {
		return nil, err
	}
	r := &trialReport{file: f, start: time.Now(), adapters: map[string]int{}, plugged: map[string]bool{}, boards: map[string]int{}}
	fmt.Fprintf(f, "\nmilan-telemetry %s, %s %s, %s with %d CPUs, %s\n", version, runtime.GOOS, systemVersion(),
		runtime.GOARCH, runtime.NumCPU(), r.start.Format(time.DateOnly))
	return r, nil
}

// line adds one line, with the seconds since the start. Its arguments are
// outcomes, numbers and USB IDs, nothing else.
func (r *trialReport) line(format string, args ...any) {
	if r != nil {
		fmt.Fprintf(r.file, "%6.0f s  %s\n", time.Since(r.start).Seconds(), fmt.Sprintf(format, args...))
	}
}

// installed and running are the two steps before the boards.
func (r *trialReport) installed() { r.line("programs: installed") }
func (r *trialReport) running()   { r.line("programs: running, on loopback only") }

// searched tells which USB network adapters the system showed, each time that
// changes. A board not found is then either not there or not recognised.
func (r *trialReport) searched(all []adapter, err error) {
	if r == nil {
		return
	}
	how := fmt.Sprintf("%d on USB", len(all))
	if err != nil {
		how += ", " + describe(coded(adaptersUnknown, err))
	}
	if how != r.search {
		r.search = how
		r.line("adapters: %s", how)
	}
	now := map[string]bool{}
	for _, a := range all {
		mac := a.MAC.String()
		now[mac] = true
		if !r.plugged[mac] {
			r.line("adapter %d: USB %s", number(r.adapters, mac), a.USB)
		}
	}
	for mac := range r.plugged {
		if !now[mac] {
			r.line("adapter %d: gone", number(r.adapters, mac))
		}
	}
	r.plugged = now
}

// found, refused and left tell of the board behind the adapter with this MAC.
func (r *trialReport) found(mac string) {
	if r != nil {
		r.line("board %d: found on adapter %d", number(r.boards, mac), number(r.adapters, mac))
	}
}

func (r *trialReport) refused(mac string, code outcome) {
	if r != nil {
		r.line("adapter %d: no board, %s", number(r.adapters, mac), code)
	}
}

func (r *trialReport) left(mac string, pages, failures int64) {
	if r != nil {
		r.line("board %d: left, %d pages served, %d scrapes failed", number(r.boards, mac), pages, failures)
	}
}

// number gives key its number, the next one when it has none.
func number(numbers map[string]int, key string) int {
	if numbers[key] == 0 {
		numbers[key] = len(numbers) + 1
	}
	return numbers[key]
}

// finish writes how the run ended and closes the report. The file's name is
// the last thing the user reads, after a failure too: it ends the error.
func (r *trialReport) finish(err error) error {
	defer r.file.Close()
	if err == nil {
		r.line("end: stopped as asked")
		fmt.Println("The trial's report, to send back:", r.file.Name())
		return nil
	}
	r.line("end: failed, %s", describe(err))
	return fmt.Errorf("%w\nThe trial's report, to send back: %s", err, r.file.Name())
}

// versionNumber is all that is taken from a system's own words: Windows runs
// the user's own start commands for some shells, and they can print anything.
var versionNumber = regexp.MustCompile(`[0-9]+(\.[0-9]+)+`)

// versionCommand asks each system for its version; /d is without those start
// commands.
var versionCommand = map[string][]string{
	"darwin":  {"/usr/bin/sw_vers", "-productVersion"},
	"linux":   {"uname", "-r"},
	"windows": {"cmd", "/d", "/c", "ver"},
}

func systemVersion() string {
	command := versionCommand[runtime.GOOS]
	if command == nil {
		return "unknown"
	}
	out, _ := ask(command[0], command[1:]...)
	if found := versionNumber.Find(out); found != nil {
		return string(found)
	}
	return "unknown"
}
