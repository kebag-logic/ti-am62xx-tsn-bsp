// SPDX-FileCopyrightText: Copyright (c) 2026 Kebag-Logic
// SPDX-License-Identifier: Apache-2.0

package main

// Prometheus on 127.0.0.1:9090 answers any program of the computer, and a web
// page that reaches it by DNS rebinding: unlike Grafana and the relays, it
// checks no Host header. So each start draws a new password. Prometheus holds
// only its bcrypt hash (--web.config.file); Grafana's datasource gets the
// password through Grafana's environment; the user finds it in the data
// folder, for curl -K - to read on its input (on its command line, any user
// of the computer could read it).

import (
	"crypto/rand"
	"encoding/base64"
	"fmt"
	"path/filepath"

	"golang.org/x/crypto/bcrypt"
)

const (
	prometheusUser         = "milan"
	prometheusWebFile      = "prometheus-web.yml"
	prometheusPasswordFile = "prometheus.password"
)

// webAuth is one start's password and the web configuration holding its hash.
type webAuth struct {
	password   string
	configPath string
}

// newWebAuth draws a password of 32 random bytes and writes it and the web
// configuration to the data folder, each mode 0600 (writeAtomic's).
func newWebAuth(data string) (webAuth, error) {
	raw := make([]byte, 32)
	if _, err := rand.Read(raw); err != nil {
		return webAuth{}, err
	}
	password := base64.RawURLEncoding.EncodeToString(raw)
	hash, err := bcrypt.GenerateFromPassword([]byte(password), bcrypt.DefaultCost)
	if err != nil {
		return webAuth{}, err
	}
	// a bcrypt hash holds only $, ., /, letters and digits: quoted, it is one YAML string
	conf := fmt.Sprintf("# milan-telemetry writes this at each start: the password's bcrypt hash\n"+
		"basic_auth_users:\n  %s: %q\n", prometheusUser, hash)
	a := webAuth{password: password, configPath: filepath.Join(data, prometheusWebFile)}
	if err := writeAtomic(filepath.Join(data, prometheusPasswordFile), []byte(password+"\n")); err != nil {
		return webAuth{}, err
	}
	if err := writeAtomic(a.configPath, []byte(conf)); err != nil {
		return webAuth{}, err
	}
	return a, nil
}
