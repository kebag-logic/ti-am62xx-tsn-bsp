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
	// what stays free on the data folder's disk, and what setup and the first
	// start need besides
	freePercent = 13
	setupBytes  = 3_000_000_000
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

func run(ctx context.Context, kit, data string, trial bool) error {
	if err := allowed(runtime.GOOS, trial); err != nil {
		return err
	}
	makeFolder := makeDataFolder
	if trial {
		makeFolder = makeTrialFolder
	}
	if err := makeFolder(data); err != nil {
		return err
	}
	release, err := lockData(data)
	if err != nil {
		return err
	}
	defer release()
	if !trial {
		return stopIsNoFailure(ctx, runKit(ctx, kit, data, nil))
	}
	report, err := startReport(ctx, data)
	if err != nil {
		return err
	}
	return report.finish(stopIsNoFailure(ctx, runKit(ctx, kit, data, report)))
}

// stopIsNoFailure drops the error of a step that the user's stop cut short.
func stopIsNoFailure(ctx context.Context, err error) error {
	if ctx.Err() != nil && errors.Is(err, context.Canceled) {
		log.Print("stopping")
		return nil
	}
	return err
}

// spaceOn is diskSpace; tests replace it.
var spaceOn = diskSpace

// enoughSpace refuses a disk with less than freePercent of it free, or less
// than that and setupBytes while the programs are not installed.
func enoughSpace(free, size uint64, installed bool) error {
	need := size / 100 * freePercent
	if !installed {
		need += setupBytes
	}
	if free >= need {
		return nil
	}
	const gb = 1_000_000_000
	return fmt.Errorf("has %d GB free and needs %d GB: free some space first", free/gb, (need+gb-1)/gb)
}

// runKit runs the programs and serves the boards until ctx ends. A trial,
// which has a report, installs the programs first: one command for its user.
func runKit(ctx context.Context, kit, data string, report *trialReport) error {
	s, err := loadSettings(filepath.Join(data, "settings.json"))
	if err != nil {
		return coded(settingsRefused, err)
	}
	all, err := readPins(filepath.Join(kit, "versions.txt"))
	if err != nil {
		return coded(kitBroken, err)
	}
	pins, err := pinsFor(all, runtime.GOOS, runtime.GOARCH, "prometheus", "grafana")
	if err != nil {
		return coded(kitBroken, err)
	}
	free, size, err := spaceOn(data)
	if err != nil {
		return coded(dataFolderFailed, err)
	}
	if err := enoughSpace(free, size, allInstalled(data, pins)); err != nil {
		return coded(diskFull, fmt.Errorf("the disk of %s %w", data, err))
	}
	if report != nil {
		if err := setup(ctx, kit, data, ""); err != nil {
			return err
		}
		report.installed()
	}
	for _, p := range pins {
		if !installedIs(data, p) {
			return fmt.Errorf("%s %s is not installed as versions.txt pins it: run setup first", p.Name, p.Version)
		}
	}
	al, err := loadAliases(filepath.Join(data, "aliases.json"))
	if err != nil {
		return coded(settingsRefused, err)
	}
	t := newTracker(s, al, filepath.Join(data, "aliases.json"), filepath.Join(data, "targets.json"))
	t.report = report
	defer t.closeAll()
	// Prometheus reads the targets file at start: it must exist, empty
	if err := writeTargets(t.targetsPath, nil); err != nil {
		return coded(dataFolderFailed, err)
	}
	children, err := startStack(ctx, newPaths(kit, data, pins), s)
	if err != nil {
		return err
	}
	defer stopAll(children)
	report.running()
	fmt.Println("Grafana: http://" + grafanaAddr + "/ (Ctrl-C stops everything)")
	return serve(ctx, t, children)
}

// namedCmd is a program to start, and the name its log takes.
type namedCmd struct {
	name string
	cmd  *exec.Cmd
}

// startStack starts Prometheus and Grafana; see startChildren.
func startStack(ctx context.Context, p paths, s settings) ([]*child, error) {
	a, err := newWebAuth(p.data)
	if err != nil {
		return nil, coded(dataFolderFailed, fmt.Errorf("Prometheus's password: %w", err))
	}
	cmd, err := prometheusCommand(p, s, a)
	if err != nil {
		return nil, coded(dataFolderFailed, err)
	}
	return startChildren(ctx, []namedCmd{{"prometheus", cmd}, {"grafana", grafanaCommand(p, a)}}, p.data, listenWait)
}

// startChildren starts the programs one after the other: each has to listen,
// and only on loopback, before the next one starts. Anything else stops them
// all, the end of ctx too.
func startChildren(ctx context.Context, cmds []namedCmd, data string, wait time.Duration) ([]*child, error) {
	var children []*child
	for _, nc := range cmds {
		c, err := startChild(ctx, nc.name, nc.cmd, data)
		if err != nil {
			stopAll(children)
			return nil, coded(childFailed[nc.name], err)
		}
		children = append(children, c)
		if err := waitLoopback(ctx, c, wait); err != nil {
			stopAll(children)
			return nil, err
		}
	}
	return children, nil
}

// listenCheck is onlyLoopback; tests replace it.
var listenCheck = onlyLoopback

// waitLoopback waits until c listens, and fails as soon as it listens
// anywhere but loopback, exits, or cannot be checked.
func waitLoopback(ctx context.Context, c *child, wait time.Duration) error {
	start := time.Now()
	told := false
	var blind blindness
	for time.Since(start) < wait {
		ok, err := listenCheck(ctx, c.cmd.Process.Pid)
		if ctx.Err() != nil {
			return ctx.Err() // before the child's end: a terminal's Ctrl-C reaches the children too
		}
		select {
		case <-c.done:
			return coded(childFailed[c.name], fmt.Errorf("%s exited at start (%v): see logs/%s.log", c.name, c.err, c.name))
		default:
		}
		if ok {
			return nil
		}
		if err := blind.saw(c, err); err != nil {
			return err
		}
		if !told && time.Since(start) > listenPatient {
			log.Printf("%s is still starting (on a first run Grafana prepares its database)", c.name)
			told = true
		}
		time.Sleep(200 * time.Millisecond)
	}
	return coded(childFailed[c.name], fmt.Errorf("%s does not listen after %s: see logs/%s.log", c.name, wait, c.name))
}

// blindness counts the checks in a row that could not say where a child
// listens. One can meet a socket that closes while it is read.
type blindness int

const blindLimit = 3

// saw takes a check's error, nil for a check that could tell. A listener
// beyond loopback ends everything at once, and so does the last blind check.
func (b *blindness) saw(c *child, err error) error {
	if err == nil {
		*b = 0
		return nil
	}
	if errors.Is(err, errNotLoopback) {
		return coded(listensWide, fmt.Errorf("stopping everything: %s: %w", c.name, err))
	}
	*b++
	log.Printf("where %s listens cannot be checked, %d of %d: %v", c.name, *b, blindLimit, err)
	if *b < blindLimit {
		return nil
	}
	return coded(listenersUnknown, fmt.Errorf("stopping everything: %s may be open to the network, "+
		"where it listens could not be checked %d times in a row: %w", c.name, blindLimit, err))
}

// listenerWatch checks every child's listeners again and again: one opened
// after start, anywhere but loopback, stops everything, and so does a check
// that can no longer tell. A child that listens nowhere is such a case here.
type listenerWatch struct {
	children []*child
	blind    []blindness // of each child
}

func newListenerWatch(children []*child) *listenerWatch {
	return &listenerWatch{children, make([]blindness, len(children))}
}

func (w *listenerWatch) check(ctx context.Context) error {
	for i, c := range w.children {
		if ctx.Err() != nil {
			return nil // stopping: the caller sees it too
		}
		ok, err := listenCheck(ctx, c.cmd.Process.Pid)
		if ctx.Err() != nil {
			return nil
		}
		if !ok && err == nil {
			err = errors.New("it listens nowhere")
		}
		if err := w.blind[i].saw(c, err); err != nil {
			return err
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
	watch := newListenerWatch(children)
	tick := time.NewTicker(scanEvery)
	defer tick.Stop()
	for {
		if ctx.Err() != nil {
			log.Print("stopping")
			return nil
		}
		t.scan(ctx)
		select {
		case <-ctx.Done():
		case c := <-exited:
			if ctx.Err() != nil {
				continue // a terminal's Ctrl-C reaches the children too
			}
			return coded(childFailed[c.name], fmt.Errorf("%s exited (%v): see logs/%s.log", c.name, c.err, c.name))
		case <-tick.C:
			if err := watch.check(ctx); err != nil {
				return err
			}
		}
	}
}

func stopAll(children []*child) {
	for i := len(children) - 1; i >= 0; i-- {
		children[i].stop()
	}
}
