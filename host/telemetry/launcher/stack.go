// SPDX-FileCopyrightText: Copyright (c) 2026 Kebag-Logic
// SPDX-License-Identifier: Apache-2.0

package main

// Prometheus and Grafana run as the launcher's children, as the user, with
// no service, and stop with it. Both listen on 127.0.0.1 only: the USB
// adapter is a layer 2 view of the Milan Ethernet, so a service listening
// there could be reached from it.

import (
	"context"
	"errors"
	"fmt"
	"os"
	"os/exec"
	"path/filepath"
	"runtime"
	"strings"
	"time"
)

const (
	prometheusAddr = "127.0.0.1:9090"
	grafanaAddr    = "127.0.0.1:3000"
	// Go's soft memory limits, as measured in the desk run
	prometheusMemory = "48MiB"
	grafanaMemory    = "96MiB"
	stopGrace        = 10 * time.Second
)

// errNotLoopback is a child listening anywhere but 127.0.0.1 or ::1.
var errNotLoopback = errors.New("listens beyond loopback")

// child is one running program. done closes when it has exited, and err
// then holds how.
type child struct {
	name string
	cmd  *exec.Cmd
	done chan struct{}
	err  error
}

// paths gathers the folders the children are started with.
type paths struct {
	kit, data, prometheus, grafana string
}

func newPaths(kit, data string, pins []pin) paths {
	p := paths{kit: kit, data: data}
	for _, pin := range pins {
		switch pin.Name {
		case "prometheus":
			p.prometheus = installDir(data, pin)
		case "grafana":
			p.grafana = installDir(data, pin)
		}
	}
	return p
}

// prometheusCommand runs Prometheus on a copy of the kit's prometheus.yml in
// the data folder, beside the targets file it names, behind a's password.
func prometheusCommand(p paths, s settings, a webAuth) (*exec.Cmd, error) {
	conf, err := os.ReadFile(filepath.Join(p.kit, "prometheus.yml"))
	if err != nil {
		return nil, err
	}
	if err := writeAtomic(filepath.Join(p.data, "prometheus.yml"), conf); err != nil {
		return nil, err
	}
	cmd := exec.Command(filepath.Join(p.prometheus, exe("prometheus")),
		"--config.file="+filepath.Join(p.data, "prometheus.yml"),
		"--storage.tsdb.path="+filepath.Join(p.data, "tsdb"),
		"--storage.tsdb.retention.time="+s.RetentionTime,
		"--storage.tsdb.retention.size="+s.RetentionSize,
		"--web.listen-address="+prometheusAddr,
		"--web.config.file="+a.configPath)
	cmd.Env = childEnv("GOMEMLIMIT=" + prometheusMemory)
	return cmd, nil
}

// grafanaCommand runs Grafana on the kit's grafana.ini. The variables give it
// its folders, the provisioning and the dashboards staying in the kit,
// read-only, and the datasource its password.
func grafanaCommand(p paths, a webAuth) *exec.Cmd {
	cmd := exec.Command(filepath.Join(p.grafana, "bin", exe("grafana")), "server",
		"--homepath", p.grafana, "--config", filepath.Join(p.kit, "grafana.ini"))
	cmd.Env = childEnv(
		"GOMEMLIMIT="+grafanaMemory,
		"GF_PATHS_DATA="+filepath.Join(p.data, "grafana"),
		"GF_PATHS_LOGS="+filepath.Join(p.data, "logs"),
		"GF_PATHS_PLUGINS="+filepath.Join(p.data, "grafana", "plugins"),
		"GF_PATHS_PROVISIONING="+filepath.Join(p.kit, "provisioning"),
		"MILAN_DASHBOARDS="+filepath.Join(p.kit, "dashboards"),
		"MILAN_PROMETHEUS_URL=http://"+prometheusAddr,
		"MILAN_PROMETHEUS_PASSWORD="+a.password)
	return cmd
}

// childEnv is the user's environment without what would override the kit's
// configuration (GF_*, the memory limit), then ours.
func childEnv(ours ...string) []string {
	var env []string
	for _, kv := range os.Environ() {
		if !strings.HasPrefix(kv, "GF_") && !strings.HasPrefix(kv, "GOMEMLIMIT=") {
			env = append(env, kv)
		}
	}
	return append(env, ours...)
}

// startChild starts cmd with its output in the data folder's logs, which
// name the board's addresses: for this user only. The last thing before the
// start is a look at ctx: nothing starts after a stop, however long the steps
// before it took.
func startChild(ctx context.Context, name string, cmd *exec.Cmd, data string) (*child, error) {
	logs := filepath.Join(data, "logs")
	if err := os.MkdirAll(logs, 0o700); err != nil {
		return nil, err
	}
	out, err := os.OpenFile(filepath.Join(logs, name+".log"), os.O_WRONLY|os.O_CREATE|os.O_APPEND, 0o600)
	if err != nil {
		return nil, err
	}
	cmd.Stdout, cmd.Stderr = out, out
	if err := tieToParent(cmd); err != nil {
		out.Close()
		return nil, fmt.Errorf("%s: %w", name, err)
	}
	err = ctx.Err()
	if err == nil {
		err = cmd.Start()
	}
	if err != nil {
		out.Close()
		return nil, fmt.Errorf("%s: %w", name, err)
	}
	c := &child{name: name, cmd: cmd, done: make(chan struct{})}
	go func() {
		c.err = cmd.Wait()
		out.Close()
		close(c.done)
	}()
	return c, nil
}

// stop asks the child to end, then kills it after stopGrace.
func (c *child) stop() {
	askToStop(c.cmd.Process)
	select {
	case <-c.done:
	case <-time.After(stopGrace):
		c.cmd.Process.Kill()
		<-c.done
	}
}

// exe adds Windows' file extension to a program's name.
func exe(name string) string {
	if runtime.GOOS == "windows" {
		return name + ".exe"
	}
	return name
}
