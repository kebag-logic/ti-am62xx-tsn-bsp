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

// Prometheus answered any page that reached 127.0.0.1:9090 by DNS rebinding
// (#160): it checks no Host header, as Grafana and the relays do.
func TestEachStartDrawsAPasswordPrometheusHoldsAsItsHash(t *testing.T) {
	data := t.TempDir()
	a, err := newWebAuth(data)
	if err != nil {
		t.Fatal(err)
	}
	conf, err := os.ReadFile(a.configPath)
	if err != nil {
		t.Fatal(err)
	}
	m := webUser.FindSubmatch(conf)
	if m == nil {
		t.Fatalf("web configuration %q", conf)
	}
	if err := bcrypt.CompareHashAndPassword(m[1], []byte(a.password)); err != nil {
		t.Fatalf("the hash is not the password's: %v", err)
	}
	if strings.Contains(string(conf), a.password) {
		t.Fatal("the web configuration holds the password itself")
	}
	saved, err := os.ReadFile(filepath.Join(data, prometheusPasswordFile))
	if err != nil || string(saved) != a.password+"\n" {
		t.Fatalf("the password file holds %q (%v)", saved, err)
	}
	if len(a.password) < 43 { // 32 random bytes, base64url without padding
		t.Fatalf("password of %d characters", len(a.password))
	}
	if runtime.GOOS != "windows" {
		for _, f := range []string{a.configPath, filepath.Join(data, prometheusPasswordFile)} {
			if st, err := os.Stat(f); err != nil || st.Mode().Perm() != 0o600 {
				t.Fatalf("%s: mode %v (%v)", f, st.Mode().Perm(), err)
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
	if !slices.Contains(prom.Args, "--web.config.file="+a.configPath) {
		t.Fatalf("Prometheus starts with %q", prom.Args)
	}
	secret := "MILAN_PROMETHEUS_PASSWORD=" + a.password
	if slices.Contains(prom.Env, secret) {
		t.Fatal("Prometheus is given the password itself")
	}
	if !slices.Contains(grafanaCommand(p, a).Env, secret) {
		t.Fatal("Grafana is not given the password")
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
