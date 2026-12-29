// SPDX-FileCopyrightText: Copyright (c) 2026 Kebag-Logic
// SPDX-License-Identifier: Apache-2.0

package main

import (
	"encoding/json"
	"os"
	"path/filepath"
	"testing"
)

func TestAliasesNumberEachModelAndKeepTheirNames(t *testing.T) {
	path := filepath.Join(t.TempDir(), "aliases.json")
	a, err := loadAliases(path)
	if err != nil {
		t.Fatal(err)
	}
	steps := []struct{ mac, model, want string }{
		{"m1", "pocketbeagle2", "pocketbeagle2-1"},
		{"m2", "sk-am62b", "sk-am62b-1"},
		{"m3", "pocketbeagle2", "pocketbeagle2-2"},
		{"m1", "pocketbeagle2", "pocketbeagle2-1"},
		{"m4", "", "board-1"},
	}
	for _, s := range steps {
		if got, _ := a.aliasFor(s.mac, s.model); got != s.want {
			t.Errorf("aliasFor(%s, %s) = %s, want %s", s.mac, s.model, got, s.want)
		}
	}
	if err := a.save(path); err != nil {
		t.Fatal(err)
	}
	// a rename by the user is kept, and its old name is free again
	a["m1"] = "desk-left"
	a.save(path)
	b, err := loadAliases(path)
	if err != nil || b["m1"] != "desk-left" {
		t.Fatalf("reloaded %v, %v", b, err)
	}
	if got, _ := b.aliasFor("m5", "pocketbeagle2"); got != "pocketbeagle2-1" {
		t.Fatalf("a new board after a rename got %s", got)
	}
}

func TestTargetsAreSortedLoopbackPortsLabelledWithTheAlias(t *testing.T) {
	path := filepath.Join(t.TempDir(), "targets.json")
	if err := writeTargets(path, map[string]int{"sk-am62b-1": 19102, "pocketbeagle2-1": 19101}); err != nil {
		t.Fatal(err)
	}
	var got []target
	data, _ := os.ReadFile(path)
	if err := json.Unmarshal(data, &got); err != nil {
		t.Fatal(err)
	}
	if len(got) != 2 || got[0].Targets[0] != "127.0.0.1:19101" || got[0].Labels["board"] != "pocketbeagle2-1" ||
		got[0].Labels["instance"] != "pocketbeagle2-1" || got[1].Targets[0] != "127.0.0.1:19102" {
		t.Fatalf("targets %+v", got)
	}
}

func TestNoBoardIsAnEmptyList(t *testing.T) {
	path := filepath.Join(t.TempDir(), "targets.json")
	if err := writeTargets(path, nil); err != nil {
		t.Fatal(err)
	}
	if data, _ := os.ReadFile(path); string(data) != "[]\n" {
		t.Fatalf("targets file %q", data)
	}
}

// Round 1 took any table: two boards with one alias shared their series.
func TestAnAliasTableThatMixesBoardsIsRefused(t *testing.T) {
	for name, text := range map[string]string{
		"null":      "null",
		"empty":     `{"m1": " "}`,
		"duplicate": `{"m1": "desk", "m2": "desk"}`,
	} {
		path := filepath.Join(t.TempDir(), "aliases.json")
		os.WriteFile(path, []byte(text), 0o600)
		if _, err := loadAliases(path); err == nil {
			t.Errorf("%s: taken", name)
		}
	}
}

func TestAGenericAliasTakesTheModelOnceKnown(t *testing.T) {
	a := aliases{}
	if got, _ := a.aliasFor("m1", ""); got != "board-1" {
		t.Fatalf("no model: %s", got)
	}
	got, changed := a.aliasFor("m1", "sk-am62b")
	if got != "sk-am62b-1" || !changed {
		t.Fatalf("model known: %s, %v", got, changed)
	}
	// a name the user chose is never replaced
	a["m1"] = "desk-left"
	if got, changed := a.aliasFor("m1", "sk-am62b"); got != "desk-left" || changed {
		t.Fatalf("user's name: %s, %v", got, changed)
	}
}
