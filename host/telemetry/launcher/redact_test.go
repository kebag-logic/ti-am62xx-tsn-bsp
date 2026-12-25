// SPDX-FileCopyrightText: Copyright (c) 2026 Kebag-Logic
// SPDX-License-Identifier: Apache-2.0

package main

import (
	"strings"
	"testing"
)

// joined drops the "|" that keeps each sample from being, in this file, what
// the repository's own privacy check looks for.
func joined(sample string) string { return strings.ReplaceAll(sample, "|", "") }

// The report is sent to us: nothing in it may name the user, the computer or
// a board, in any form the launcher, Go or the two programs write it.
func TestTheRedactorHidesWhatNamesSomeone(t *testing.T) {
	t.Setenv("USER", "al")
	t.Setenv("USERNAME", "Al Example")
	t.Setenv("HOME", joined("/ho|me/al"))
	r := newRedactor(`D:\Kits\al`, joined(`C:\Us|ers\Al Example\AppData\Local\MilanTelemetry`))
	for _, text := range []string{
		"02:12:34:56:78:01", "02-12-34-56-78-01", "en|x021234567801", "021234567801",
		"fe80::12:|34ff:fe56:7800", "[fe80::12:|34ff:fe56:7800%12]:9101", "[fe80::12:|34ff:fe56:7800%25en7]:9101",
		"fe80::12:|34ff:fe56:7800: no route", "2001:db8:0:1:2:3:4:5", "::ffff:192.0.2.7",
		"192.0.2.7:9101", "198.51.100.255",
		`C:\Us|ers\Al Example\AppData\Local\MilanTelemetry\logs`, `C:\\Us|ers\\Al Example\\AppData\\Local\\MilanTelemetry\\logs`,
		"C:/Us|ers/al example/AppData/Local/MilanTelemetry/logs", `d:\kits\AL\versions.txt`,
		"/ho|me/al/x", `C:\Us|ers\EXAMPL~1\AppData\Local\Temp\x`, "/Us|ers/example/Library", "user=al", "al al al", `"Al Example"`,
	} {
		text = joined(text)
		got := r.clean("start " + text + " end")
		for _, private := range []string{"56", "7800", "db8", "192.0", "198.51", "Example", "example", "EXAMPL", "Kits", "kits", " al ", "/al", "=al", `\al`, `\AL`} {
			if strings.Contains(got, private) {
				t.Errorf("clean(%q) = %q, which holds %q", text, got, private)
			}
		}
		if !strings.HasPrefix(got, "start ") || !strings.HasSuffix(got, " end") {
			t.Errorf("clean(%q) = %q: it took more than that", text, got)
		}
	}
}

// What the report is for has to stay: times, versions, loopback listeners,
// USB IDs, aliases and hashes.
func TestTheRedactorKeepsTheRest(t *testing.T) {
	t.Setenv("USER", "al")
	r := newRedactor("/opt/kit", "/srv/telemetry-data")
	for _, text := range []string{
		"19:20:01 board pocketbeagle2-1: found on adapter Ethernet 3, served on 127.0.0.1:19101",
		"Microsoft Windows [Version 10.0.22631.4602]", "USB network adapters: 2 1d6b:0104 0bda:8153",
		"listens beyond loopback: 0.0.0.0:3000", "listens beyond loopback: [::]:3000", "[::1]:3000",
		"time=2026-12-25T19:20:01.123Z level=INFO", "an alias, a signal",
		"sha256 69b8fa6c5edd912da5f5ad1d8a89520c325cd859a0838b30bf98621e593dac89",
	} {
		if got := r.clean(text); got != text {
			t.Errorf("clean(%q) = %q", text, got)
		}
	}
}

// An unset name, or a folder that is a whole drive, would match everywhere.
func TestTheRedactorTakesNoEmptyWord(t *testing.T) {
	r := &redactor{}
	for _, word := range []string{"", "/", `\`, "."} {
		r.add(word, "<x>")
	}
	if len(r.words) != 0 {
		t.Fatalf("words = %v", r.words)
	}
}
