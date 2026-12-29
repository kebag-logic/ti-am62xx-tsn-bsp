// SPDX-FileCopyrightText: Copyright (c) 2026 Kebag-Logic
// SPDX-License-Identifier: Apache-2.0

package main

import (
	"os"
	"path/filepath"
	"regexp"
	"runtime"
	"slices"
	"strings"
	"testing"

	"golang.org/x/crypto/bcrypt"
)

var webUser = regexp.MustCompile(`(?m)^  ` + prometheusUser + `: "(\$2[aby]\$[0-9]{2}\$[./A-Za-z0-9]{53})"$`)

// holding gives the indexes of list's items that contain password. A failure
// names only these and lengths: a test's log is no place for a password.
func holding(list []string, password string) []int {
	var at []int
	for i, item := range list {
		if strings.Contains(item, password) {
			at = append(at, i)
		}
	}
	return at
}

// Prometheus answered any page that reached 127.0.0.1:9090 by DNS rebinding
// (#160): it checks no Host header, as Grafana and the relays do.
func TestEachStartDrawsAPasswordPrometheusHoldsAsItsHash(t *testing.T) {
	data := t.TempDir()
	a, err := newWebAuth(data)
	if err != nil {
		t.Fatal(err)
	}
	if len(a.password) < 43 { // 32 random bytes, base64url without padding
		t.Fatalf("password of %d characters", len(a.password))
	}
	conf, err := os.ReadFile(a.configPath)
	if err != nil {
		t.Fatal(err)
	}
	if strings.Contains(string(conf), a.password) {
		t.Fatal("the web configuration holds the password itself")
	}
	m := webUser.FindSubmatch(conf)
	if m == nil {
		t.Fatalf("the web configuration (%d bytes) has no line for user %s with a bcrypt hash", len(conf), prometheusUser)
	}
	if err := bcrypt.CompareHashAndPassword(m[1], []byte(a.password)); err != nil {
		t.Fatalf("the hash is not the password's: %v", err)
	}
	saved, err := os.ReadFile(filepath.Join(data, prometheusPasswordFile))
	if err != nil {
		t.Fatal(err)
	}
	if string(saved) != a.password+"\n" {
		t.Fatalf("the password file holds %d bytes, not the password's %d and a newline", len(saved), len(a.password))
	}
	if runtime.GOOS != "windows" {
		for _, f := range []string{a.configPath, filepath.Join(data, prometheusPasswordFile)} {
			st, err := os.Stat(f)
			if err != nil {
				t.Fatal(err)
			}
			if st.Mode().Perm() != 0o600 {
				t.Fatalf("%s: mode %v", f, st.Mode().Perm())
			}
		}
	}
	b, err := newWebAuth(data)
	if err != nil || b.password == a.password {
		t.Fatalf("a second start kept the password (%v)", err)
	}
}

func TestPrometheusAsksForThePasswordAndGrafanaSendsIt(t *testing.T) {
	data := t.TempDir()
	a, err := newWebAuth(data)
	if err != nil {
		t.Fatal(err)
	}
	p := paths{kit: "..", data: data, prometheus: "prometheus", grafana: "grafana"}
	prom, err := prometheusCommand(p, defaultSettings(), a)
	if err != nil {
		t.Fatal(err)
	}
	graf := grafanaCommand(p, a)
	// argv is readable by any user of the computer; Prometheus needs only the hash
	for what, list := range map[string][]string{"Prometheus's arguments": prom.Args,
		"Prometheus's environment": prom.Env, "Grafana's arguments": graf.Args} {
		if at := holding(list, a.password); at != nil {
			t.Fatalf("the password is in %s, at %v", what, at)
		}
	}
	if !slices.Contains(prom.Args, "--web.config.file="+a.configPath) {
		t.Fatalf("Prometheus starts without --web.config.file=<the data folder's %s>", prometheusWebFile)
	}
	secret := "MILAN_PROMETHEUS_PASSWORD=" + a.password
	if at := holding(graf.Env, a.password); len(at) != 1 || graf.Env[at[0]] != secret {
		t.Fatalf("Grafana's environment holds the password at %v, not once as MILAN_PROMETHEUS_PASSWORD", at)
	}
	source, err := os.ReadFile("../provisioning/datasources/milan.yaml")
	if err != nil {
		t.Fatal(err)
	}
	for _, line := range []string{"    basicAuth: true\n", "    basicAuthUser: " + prometheusUser + "\n",
		"    secureJsonData:\n      basicAuthPassword: $MILAN_PROMETHEUS_PASSWORD\n"} {
		if !strings.Contains(string(source), line) {
			t.Fatalf("the datasource lacks %q", line)
		}
	}
}
