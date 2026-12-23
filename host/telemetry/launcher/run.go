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
	"path/filepath"
	"runtime"
	"time"
)

const (
	scanEvery = 5 * time.Second
	// the data disk's limit: Prometheus's own retention.size keeps it there
	maxDiskPercent = 87
	listenWait     = 60 * time.Second
)

func run(ctx context.Context, kit, data string) error {
	if err := os.MkdirAll(data, 0o755); err != nil {
		return err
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
	for _, p := range pins {
		if _, err := os.Stat(filepath.Join(installDir(data, p), ".installed")); err != nil {
			return fmt.Errorf("%s %s is not installed: run setup first", p.Name, p.Version)
		}
	}
	al, err := loadAliases(filepath.Join(data, "aliases.json"))
	if err != nil {
		return err
	}
	t := newTracker(s, al, filepath.Join(data, "aliases.json"), filepath.Join(data, "targets.json"))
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

// startStack starts both programs, then waits until each listens, and only
// on loopback. Anything else stops both.
func startStack(p paths, s settings) ([]*child, error) {
	cmd, err := prometheusCommand(p, s)
	if err != nil {
		return nil, err
	}
	prom, err := startChild("prometheus", cmd, p.data)
	if err != nil {
		return nil, err
	}
	graf, err := startChild("grafana", grafanaCommand(p), p.data)
	if err != nil {
		stopAll([]*child{prom})
		return nil, err
	}
	children := []*child{prom, graf}
	for _, c := range children {
		if err := waitLoopback(c); err != nil {
			stopAll(children)
			return nil, err
		}
	}
	return children, nil
}

// waitLoopback waits until c listens, and fails as soon as it listens
// anywhere but loopback, or exits.
func waitLoopback(c *child) error {
	deadline := time.Now().Add(listenWait)
	for time.Now().Before(deadline) {
		select {
		case <-c.done:
			return fmt.Errorf("%s exited at start (%v): see logs/%s.log", c.name, c.err, c.name)
		default:
		}
		ok, err := onlyLoopback(c.cmd.Process.Pid)
		if errors.Is(err, errNotLoopback) {
			return fmt.Errorf("%s: %w", c.name, err)
		}
		if ok {
			return nil
		}
		time.Sleep(200 * time.Millisecond)
	}
	return fmt.Errorf("%s does not listen after %s: see logs/%s.log", c.name, listenWait, c.name)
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
			return fmt.Errorf("%s exited (%v): see logs/%s.log", c.name, c.err, c.name)
		case <-tick.C:
			t.scan(ctx)
		}
	}
}

func stopAll(children []*child) {
	for i := len(children) - 1; i >= 0; i-- {
		children[i].stop()
	}
}
