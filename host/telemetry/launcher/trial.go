// SPDX-FileCopyrightText: Copyright (c) 2026 Kebag-Logic
// SPDX-License-Identifier: Apache-2.0

package main

// A system counts as supported once the kit has run on a real computer with
// it, a board on its USB. Until then it is a trial: the launcher starts there
// only when asked to, and writes a report to send back.

import (
	"bytes"
	"fmt"
	"io"
	"log"
	"os"
	"os/exec"
	"path/filepath"
	"runtime"
	"slices"
	"strings"
	"time"
)

// supported holds the systems with such a run.
var supported = []string{"linux"}

// logTail is how much of each program's log a failed trial's report ends with.
const logTail = 30

// allowed refuses a system on trial unless the user asked for the trial.
func allowed(goos string, trial bool) error {
	if trial || slices.Contains(supported, goos) {
		return nil
	}
	return fmt.Errorf("%s is on trial: this kit was built and checked for it, but never run on such a computer with a board. "+
		"To try it, start with -trial (TRIAL.md)", goos)
}

// trialReport copies what the launcher logs to a file made to be sent: see
// redactor for what it leaves out.
type trialReport struct {
	file *os.File
	hide *redactor
	data string
	usb  string // the USB adapters last told
}

// startReport adds a run to trial-report.txt, and the log to that file.
func startReport(kit, data string) (*trialReport, error) {
	f, err := os.OpenFile(filepath.Join(data, "trial-report.txt"), os.O_WRONLY|os.O_CREATE|os.O_APPEND, 0o600)
	if err != nil {
		return nil, err
	}
	r := &trialReport{file: f, hide: newRedactor(kit, data), data: data}
	fmt.Fprintf(r, "\nmilan-telemetry %s on %s/%s, %s, %s\n", version, runtime.GOOS, runtime.GOARCH, systemVersion(), time.Now().Format(time.DateOnly))
	log.SetOutput(io.MultiWriter(os.Stderr, r))
	return r, nil
}

// Write adds text to the report, the private parts taken out.
func (r *trialReport) Write(text []byte) (int, error) {
	if _, err := r.file.WriteString(r.hide.clean(string(text))); err != nil {
		return 0, err
	}
	return len(text), nil
}

// finish writes how the run ended; after a failure, with the end of both
// programs' logs.
func (r *trialReport) finish(err error) {
	log.SetOutput(os.Stderr)
	defer r.file.Close()
	if err == nil {
		fmt.Fprintln(r, "stopped as asked")
	} else {
		fmt.Fprintf(r, "failed: %v\n", err)
		for _, name := range []string{"prometheus", "grafana"} {
			fmt.Fprintf(r, "the end of %s.log:\n%s\n", name, lastLines(filepath.Join(r.data, "logs", name+".log"), logTail))
		}
	}
	fmt.Println("The trial's report, to send back:", r.file.Name())
}

// listAdapters is the usual search; it also tells which USB network adapters
// the system showed, by their IDs, each time they change. A board not found
// is then either not there or not recognised.
func (r *trialReport) listAdapters() ([]adapter, error) {
	all, err := usbAdapters()
	var ids []string
	for _, a := range all {
		ids = append(ids, a.USB)
	}
	if seen := fmt.Sprintf("%d %s", len(ids), strings.Join(ids, " ")); seen != r.usb {
		r.usb = seen
		log.Printf("USB network adapters: %s", seen)
	}
	return boardsOf(all), err
}

// systemVersion asks the system for its version, in its own words.
func systemVersion() string {
	ask := map[string][]string{
		"darwin":  {"/usr/bin/sw_vers", "-productVersion"},
		"linux":   {"uname", "-r"},
		"windows": {"cmd", "/c", "ver"},
	}[runtime.GOOS]
	if ask == nil {
		return "version unknown"
	}
	out, err := exec.Command(ask[0], ask[1:]...).Output()
	if err != nil {
		return "version unknown: " + err.Error()
	}
	return strings.TrimSpace(string(out))
}

// lastLines returns a file's last n lines, or why it cannot be read.
func lastLines(path string, n int) string {
	data, err := os.ReadFile(path)
	if err != nil {
		return err.Error()
	}
	lines := bytes.Split(bytes.TrimSpace(data), []byte("\n"))
	return string(bytes.Join(lines[max(0, len(lines)-n):], []byte("\n")))
}
