// SPDX-FileCopyrightText: Copyright (c) 2026 Kebag-Logic
// SPDX-License-Identifier: Apache-2.0

package main

import (
	"archive/tar"
	"archive/zip"
	"bytes"
	"compress/gzip"
	"context"
	"crypto/sha256"
	"encoding/hex"
	"net/http"
	"net/http/httptest"
	"os"
	"path/filepath"
	"strings"
	"testing"
)

// entry is one member of a test archive; a link when link is set.
type entry struct{ name, body, link string }

func tarGz(t *testing.T, entries ...entry) []byte {
	t.Helper()
	var buf bytes.Buffer
	gz := gzip.NewWriter(&buf)
	tw := tar.NewWriter(gz)
	for _, e := range entries {
		h := &tar.Header{Name: e.name, Mode: 0o755, Size: int64(len(e.body)), Typeflag: tar.TypeReg}
		switch {
		case e.link != "":
			h.Typeflag, h.Linkname, h.Size = tar.TypeSymlink, e.link, 0
		case strings.HasSuffix(e.name, "/"):
			h.Typeflag, h.Size = tar.TypeDir, 0
		}
		if err := tw.WriteHeader(h); err != nil {
			t.Fatal(err)
		}
		tw.Write([]byte(e.body))
	}
	tw.Close()
	gz.Close()
	return buf.Bytes()
}

func sum(data []byte) string {
	h := sha256.Sum256(data)
	return hex.EncodeToString(h[:])
}

// offer serves data at /<name> and returns its URL.
func offer(t *testing.T, name string, data []byte) string {
	t.Helper()
	srv := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		if r.URL.Path != "/"+name {
			http.NotFound(w, r)
			return
		}
		w.Write(data)
	}))
	t.Cleanup(srv.Close)
	return srv.URL + "/" + name
}

func TestReadPinsTakesSixFieldsAndRefusesTheRest(t *testing.T) {
	dir := t.TempDir()
	good := "# comment\n\nprometheus 1.0 linux amd64 https://x/p.tar.gz " + strings.Repeat("a", 64) + "\n"
	os.WriteFile(filepath.Join(dir, "good"), []byte(good), 0o644)
	pins, err := readPins(filepath.Join(dir, "good"))
	if err != nil || len(pins) != 1 || pins[0].Name != "prometheus" || pins[0].Arch != "amd64" {
		t.Fatalf("readPins = %+v, %v", pins, err)
	}
	for _, bad := range []string{
		"prometheus 1.0 linux amd64 http://x/p.tar.gz " + strings.Repeat("a", 64),
		"prometheus 1.0 linux amd64 https://x/p.tar.gz abc",
		"prometheus 1.0 linux https://x/p.tar.gz " + strings.Repeat("a", 64),
	} {
		os.WriteFile(filepath.Join(dir, "bad"), []byte(bad+"\n"), 0o644)
		if _, err := readPins(filepath.Join(dir, "bad")); err == nil {
			t.Errorf("readPins took %q", bad)
		}
	}
}

func TestTheKitsVersionsFilePinsEveryProgramOnce(t *testing.T) {
	pins, err := readPins("../versions.txt")
	if err != nil {
		t.Fatal(err)
	}
	for _, target := range [][2]string{{"linux", "amd64"}, {"linux", "arm64"}, {"darwin", "amd64"}, {"darwin", "arm64"}} {
		if _, err := pinsFor(pins, target[0], target[1], "prometheus", "grafana"); err != nil {
			t.Error(err)
		}
	}
}

func TestInstallUnpacksWithoutTheTopFolder(t *testing.T) {
	archive := tarGz(t, entry{name: "prometheus-1.0/"}, entry{name: "prometheus-1.0/prometheus", body: "bin"},
		entry{name: "prometheus-1.0/conf/a.yml", body: "x: 1"})
	p := pin{Name: "prometheus", Version: "1.0", URL: offer(t, "p.tar.gz", archive), SHA256: sum(archive)}
	data := t.TempDir()
	if err := install(context.Background(), p, data); err != nil {
		t.Fatal(err)
	}
	dir := installDir(data, p)
	if got, _ := os.ReadFile(filepath.Join(dir, "prometheus")); string(got) != "bin" {
		t.Fatalf("prometheus = %q", got)
	}
	if info, _ := os.Stat(filepath.Join(dir, "prometheus")); info.Mode().Perm()&0o100 == 0 {
		t.Fatal("the program lost its execute bit")
	}
	if _, err := os.Stat(filepath.Join(dir, ".installed")); err != nil {
		t.Fatal("no .installed mark")
	}
	if _, err := os.Stat(filepath.Join(data, "downloads", "p.tar.gz")); err == nil {
		t.Fatal("the archive was kept")
	}
}

func TestAWrongHashInstallsNothing(t *testing.T) {
	archive := tarGz(t, entry{name: "g/bin/grafana", body: "bin"})
	p := pin{Name: "grafana", Version: "1.0", URL: offer(t, "g.tar.gz", archive), SHA256: strings.Repeat("0", 64)}
	data := t.TempDir()
	err := install(context.Background(), p, data)
	if err == nil || !strings.Contains(err.Error(), "sha256") {
		t.Fatalf("install = %v", err)
	}
	if _, err := os.Stat(installDir(data, p)); err == nil {
		t.Fatal("a folder was left for an archive with the wrong hash")
	}
}

func TestUnpackRefusesEscapesAndLinks(t *testing.T) {
	for name, archive := range map[string][]byte{
		"escape": tarGz(t, entry{name: "top/../../evil", body: "x"}),
		"link":   tarGz(t, entry{name: "top/bin/ln", link: "/etc/passwd"}),
	} {
		dir := t.TempDir()
		path := filepath.Join(dir, "a.tar.gz")
		os.WriteFile(path, archive, 0o644)
		if err := unpack(path, filepath.Join(dir, "out")); err == nil {
			t.Errorf("%s: unpack took it", name)
		}
		if _, err := os.Stat(filepath.Join(dir, "evil")); err == nil {
			t.Errorf("%s: a file landed outside the folder", name)
		}
	}
}

func TestUnzipUnpacksWithoutTheTopFolder(t *testing.T) {
	var buf bytes.Buffer
	zw := zip.NewWriter(&buf)
	w, _ := zw.Create("prometheus-1.0/prometheus.exe")
	w.Write([]byte("bin"))
	zw.Close()
	dir := t.TempDir()
	path := filepath.Join(dir, "p.zip")
	os.WriteFile(path, buf.Bytes(), 0o644)
	if err := unpack(path, filepath.Join(dir, "out")); err != nil {
		t.Fatal(err)
	}
	if got, _ := os.ReadFile(filepath.Join(dir, "out", "prometheus.exe")); string(got) != "bin" {
		t.Fatalf("prometheus.exe = %q", got)
	}
}
