// SPDX-FileCopyrightText: Copyright (c) 2026 Kebag-Logic
// SPDX-License-Identifier: Apache-2.0

package main

// run starts Prometheus and Grafana, checks where they listen, then serves
// the boards it finds until it is told to stop or a child exits.

import (
	"context"
	"errors"
	"fmt"
	"log"
	"os"
	"os/exec"
	"path/filepath"
	"runtime"
	"time"
)

// scanEvery is how often the boards are looked for; tests shorten it.
var scanEvery = 5 * time.Second

const (
	// the data disk's limit: Prometheus's own retention.size keeps it there
	maxDiskPercent = 87
	// Grafana's first start prepares its database: 30 to 40 s on a fast disk
	listenWait    = 180 * time.Second
	listenPatient = 10 * time.Second
)

// makeDataFolder makes the data folder, for this user only: it holds MACs,
// addresses and tokens.
func makeDataFolder(data string) error {
	if err := os.MkdirAll(data, 0o700); err != nil {
		return err
	}
	return os.Chmod(data, 0o700)
}

func run(ctx context.Context, kit, data string, trial bool) (err error) {
	if err := allowed(runtime.GOOS, trial); err != nil {
		return err
	}
	if err := makeDataFolder(data); err != nil {
		return err
	}
	release, err := lockData(data)
	if err != nil {
		return err
	}
	defer release()
	list := listAdapters
	if trial {
		report, err := startReport(kit, data)
		if err != nil {
			return err
		}
		defer func() { report.finish(err) }()
		list = report.listAdapters
	}
	if used, err := diskUsedPercent(data); err != nil {
		return err
	} else if used > maxDiskPercent {
		return fmt.Errorf("the disk of %s is %.0f %% full, above %d %%: free space first", data, used, maxDiskPercent)
	}
	s, err := loadSettings(filepath.Join(data, "settings.json"))
	if err != nil {
		return err
	}
	all, err := readPins(filepath.Join(kit, "versions.txt"))
	if err != nil {
		return err
	}
	pins, err := pinsFor(all, runtime.GOOS, runtime.GOARCH, "prometheus", "grafana")
	if err != nil {
		return err
	}
	if trial {
		// one command for the tester, and a failed download is in the report
		if err := setup(ctx, kit, data, ""); err != nil {
			return err
		}
	}
	for _, p := range pins {
		if !installedIs(data, p) {
			return fmt.Errorf("%s %s is not installed as versions.txt pins it: run setup first", p.Name, p.Version)
		}
	}
	al, err := loadAliases(filepath.Join(data, "aliases.json"))
	if err != nil {
		return err
	}
	t := newTracker(s, al, filepath.Join(data, "aliases.json"), filepath.Join(data, "targets.json"))
	t.list = list
	defer t.closeAll()
	// Prometheus reads the targets file at start: it must exist, empty
	if err := writeTargets(t.targetsPath, nil); err != nil {
		return err
	}
	children, err := startStack(newPaths(kit, data, pins), s)
	if err != nil {
		return err
	}
	defer stopAll(children)
	fmt.Println("Grafana: http://" + grafanaAddr + "/ (Ctrl-C stops everything)")
	return serve(ctx, t, children)
}

// namedCmd is a program to start, and the name its log takes.
type namedCmd struct {
	name string
	cmd  *exec.Cmd
}

// startStack starts Prometheus and Grafana; see startChildren.
func startStack(p paths, s settings) ([]*child, error) {
	a, err := newWebAuth(p.data)
	if err != nil {
		return nil, fmt.Errorf("Prometheus's password: %w", err)
	}
	cmd, err := prometheusCommand(p, s, a)
	if err != nil {
		return nil, err
	}
	return startChildren([]namedCmd{{"prometheus", cmd}, {"grafana", grafanaCommand(p, a)}}, p.data, listenWait)
}

// startChildren starts each program, then waits until each listens, and
// only on loopback. Anything else stops them all.
func startChildren(cmds []namedCmd, data string, wait time.Duration) ([]*child, error) {
	var children []*child
	for _, nc := range cmds {
		c, err := startChild(nc.name, nc.cmd, data)
		if err != nil {
			stopAll(children)
			return nil, err
		}
		children = append(children, c)
	}
	for _, c := range children {
		if err := waitLoopback(c, wait); err != nil {
			stopAll(children)
			return nil, err
		}
	}
	return children, nil
}

// listenCheck is onlyLoopback; tests replace it.
var listenCheck = onlyLoopback

// waitLoopback waits until c listens, and fails as soon as it listens
// anywhere but loopback, or exits.
func waitLoopback(c *child, wait time.Duration) error {
	start := time.Now()
	told := false
	var checkErr error // why the last check could not tell
	for time.Since(start) < wait {
		select {
		case <-c.done:
			return fmt.Errorf("%s exited at start (%v): see logs/%s.log", c.name, c.err, c.name)
		default:
		}
		ok, err := listenCheck(c.cmd.Process.Pid)
		if errors.Is(err, errNotLoopback) {
			return fmt.Errorf("%s: %w", c.name, err)
		}
		if ok {
			return nil
		}
		checkErr = err
		if !told && time.Since(start) > listenPatient {
			log.Printf("%s is still starting (on a first run Grafana prepares its database)", c.name)
			told = true
		}
		time.Sleep(200 * time.Millisecond)
	}
	if checkErr != nil {
		return fmt.Errorf("where %s listens cannot be checked: %w", c.name, checkErr)
	}
	return fmt.Errorf("%s does not listen after %s: see logs/%s.log", c.name, wait, c.name)
}

// stillLoopback checks every child's listeners again: one opened after
// start, anywhere but loopback, stops everything.
func stillLoopback(children []*child) error {
	for _, c := range children {
		if _, err := listenCheck(c.cmd.Process.Pid); errors.Is(err, errNotLoopback) {
			return fmt.Errorf("%s: %w: stopping everything", c.name, err)
		}
	}
	return nil
}

// serve scans for boards every scanEvery until ctx ends or a child exits.
func serve(ctx context.Context, t *tracker, children []*child) error {
	exited := make(chan *child, len(children))
	for _, c := range children {
		go func(c *child) {
			<-c.done
			exited <- c
		}(c)
	}
	tick := time.NewTicker(scanEvery)
	defer tick.Stop()
	t.scan(ctx)
	for {
		select {
		case <-ctx.Done():
			log.Print("stopping")
			return nil
		case c := <-exited:
			if ctx.Err() != nil {
				return nil // a terminal's Ctrl-C reaches the children too
			}
			return fmt.Errorf("%s exited (%v): see logs/%s.log", c.name, c.err, c.name)
		case <-tick.C:
			if err := stillLoopback(children); err != nil {
				return err
			}
			t.scan(ctx)
		}
	}
}

func stopAll(children []*child) {
	for i := len(children) - 1; i >= 0; i-- {
		children[i].stop()
	}
}
