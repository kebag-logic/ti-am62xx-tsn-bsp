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
	"errors"
	"fmt"
	"net/http"
	"net/http/httptest"
	"os"
	"path/filepath"
	"runtime"
	"strings"
	"testing"
	"time"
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

// release is one version of both programs, as a kit pins and ships them:
// the archives' bodies say which.
type release struct {
	version          string
	prom, graf       []byte
	promSum, grafSum string
}

func newRelease(t *testing.T, version, tag string) release {
	prom := tarGz(t, entry{name: "prometheus-x/prometheus", body: "prometheus " + tag})
	graf := tarGz(t, entry{name: "grafana-x/bin/grafana", body: "grafana " + tag})
	return release{version: version, prom: prom, graf: graf, promSum: sum(prom), grafSum: sum(graf)}
}

// kit writes a versions.txt for this computer pinning r, and puts r's
// archives in a folder for -from; it returns the kit and that folder.
func kit(t *testing.T, r release) (string, string) {
	t.Helper()
	k, from := t.TempDir(), t.TempDir()
	lines := fmt.Sprintf("prometheus %[1]s %[2]s %[3]s https://example.invalid/p-%[1]s.tar.gz %[4]s\n"+
		"grafana %[1]s %[2]s %[3]s https://example.invalid/g-%[1]s.tar.gz %[5]s\n",
		r.version, runtime.GOOS, runtime.GOARCH, r.promSum, r.grafSum)
	os.WriteFile(filepath.Join(k, "versions.txt"), []byte(lines), 0o644)
	os.WriteFile(filepath.Join(from, "p-"+r.version+".tar.gz"), r.prom, 0o644)
	os.WriteFile(filepath.Join(from, "g-"+r.version+".tar.gz"), r.graf, 0o644)
	return k, from
}

// noFetch fails the test on any download.
func noFetch(t *testing.T) {
	old := fetch
	fetch = func(_ context.Context, url, _ string) error {
		t.Errorf("downloaded %s", url)
		return fmt.Errorf("no download in this test")
	}
	t.Cleanup(func() { fetch = old })
}

func installed(t *testing.T, data, name, version, file string) string {
	t.Helper()
	got, _ := os.ReadFile(filepath.Join(data, "opt", name+"-"+version, file))
	return string(got)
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
	for _, target := range [][2]string{{"linux", "amd64"}, {"linux", "arm64"}, {"darwin", "amd64"}, {"darwin", "arm64"},
		{"windows", "amd64"}, {"windows", "arm64"}} {
		if _, err := pinsFor(pins, target[0], target[1], "prometheus", "grafana"); err != nil {
			t.Error(err)
		}
	}
}

// Round 1 had no way to install without the internet.
func TestSetupFromAFolderNeverDownloads(t *testing.T) {
	noFetch(t)
	r := newRelease(t, "1.0", "one")
	k, from := kit(t, r)
	data := t.TempDir()
	if err := setup(context.Background(), k, data, from); err != nil {
		t.Fatal(err)
	}
	if installed(t, data, "prometheus", "1.0", "prometheus") != "prometheus one" ||
		installed(t, data, "grafana", "1.0", "bin/grafana") != "grafana one" {
		t.Fatal("not installed from the folder")
	}
	if info, err := os.Stat(filepath.Join(data, "opt", "prometheus-1.0", "prometheus")); err != nil || info.Mode().Perm()&0o100 == 0 {
		t.Fatal("the program lost its execute bit")
	}
	if strings.TrimSpace(installed(t, data, "prometheus", "1.0", ".installed")) != r.promSum {
		t.Fatal("the marker does not hold the pin's hash")
	}
}

func TestAnArchiveMissingFromTheFolderSaysWhereToGetIt(t *testing.T) {
	noFetch(t)
	k, from := kit(t, newRelease(t, "1.0", "one"))
	os.Remove(filepath.Join(from, "g-1.0.tar.gz"))
	err := setup(context.Background(), k, t.TempDir(), from)
	if err == nil || !strings.Contains(err.Error(), "no g-1.0.tar.gz in") || !strings.Contains(err.Error(), "https://example.invalid/g-1.0.tar.gz") {
		t.Fatalf("setup = %v", err)
	}
}

func TestAWrongHashInstallsNothing(t *testing.T) {
	noFetch(t)
	k, from := kit(t, newRelease(t, "1.0", "one"))
	os.WriteFile(filepath.Join(from, "g-1.0.tar.gz"), tarGz(t, entry{name: "g/bin/grafana", body: "evil"}), 0o644)
	data := t.TempDir()
	err := setup(context.Background(), k, data, from)
	if err == nil || !strings.Contains(err.Error(), "sha256") {
		t.Fatalf("setup = %v", err)
	}
	// prometheus was good, but nothing is put in place before everything is
	opt, _ := os.ReadDir(filepath.Join(data, "opt"))
	if len(opt) != 0 {
		t.Fatalf("left in opt: %v", opt)
	}
}

// notes puts a user's file in a folder where setup would put its own; marker
// is what the folder has under the name of setup's marker.
func notes(t *testing.T, dir, marker string) {
	t.Helper()
	os.MkdirAll(dir, 0o700)
	os.WriteFile(filepath.Join(dir, "note"), []byte("mine"), 0o600)
	switch marker {
	case "none":
	case "folder":
		os.Mkdir(filepath.Join(dir, ".installed"), 0o700)
	default:
		os.WriteFile(filepath.Join(dir, ".installed"), []byte(marker), 0o600)
	}
}

// Setup deletes and replaces nothing: what is in a program's place and is not
// what versions.txt pins stays, an older install of ours too. It looks at both
// places before it installs either.
func TestSetupLeavesWhatIsInItsPlace(t *testing.T) {
	noFetch(t)
	k, from := kit(t, newRelease(t, "1.0", "one"))
	for _, marker := range []string{"none", "folder", "another tool's", strings.Repeat("a", 64)} {
		for _, name := range []string{"prometheus-1.0", "grafana-1.0"} {
			data := t.TempDir()
			dir := filepath.Join(data, "opt", name)
			notes(t, dir, marker)
			err := setup(context.Background(), k, data, from)
			if err == nil || !strings.Contains(err.Error(), "move it away") || describe(err) != "install" {
				t.Errorf("%s, marker %q: setup = %v", name, marker, err)
			}
			if got, _ := os.ReadFile(filepath.Join(dir, "note")); string(got) != "mine" {
				t.Errorf("%s, marker %q: the note is gone", name, marker)
			}
			if opt, _ := os.ReadDir(filepath.Join(data, "opt")); len(opt) != 1 {
				t.Errorf("%s, marker %q: opt now holds %v", name, marker, opt)
			}
		}
	}
	// a marker that leads to a file of ours elsewhere is not ours either
	if err := os.Symlink("x", filepath.Join(t.TempDir(), "link")); err == nil {
		mine, theirs := t.TempDir(), t.TempDir()
		if err := setup(context.Background(), k, mine, from); err != nil {
			t.Fatal(err)
		}
		dir := filepath.Join(theirs, "opt", "grafana-1.0")
		notes(t, dir, "none")
		os.Symlink(filepath.Join(mine, "opt", "grafana-1.0", ".installed"), filepath.Join(dir, ".installed"))
		if err := setup(context.Background(), k, theirs, from); err == nil {
			t.Error("a folder with a link for a marker was taken as installed")
		}
	}
	// beside its own place, whatever the name, nothing is touched either
	data := t.TempDir()
	for _, name := range []string{"grafana-1.0.old", ".setup-1", "grafana"} {
		notes(t, filepath.Join(data, "opt", name), "none")
	}
	if err := setup(context.Background(), k, data, from); err != nil {
		t.Fatal(err)
	}
	if opt, _ := os.ReadDir(filepath.Join(data, "opt")); len(opt) != 5 {
		t.Errorf("opt now holds %v", opt)
	}
}

func TestADownloadNeverOverwrites(t *testing.T) {
	srv := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, _ *http.Request) { w.Write([]byte("archive")) }))
	defer srv.Close()
	path := filepath.Join(t.TempDir(), "a.tar.gz")
	os.WriteFile(path, []byte("mine"), 0o600)
	err := download(context.Background(), srv.URL, path)
	if got, _ := os.ReadFile(path); err == nil || string(got) != "mine" {
		t.Fatalf("download = %v, the file holds %q", err, got)
	}
}

func TestSetupDownloadsWhatItLacks(t *testing.T) {
	r := newRelease(t, "1.0", "one")
	k, _ := kit(t, r)
	old := fetch
	fetch = func(_ context.Context, url, path string) error {
		body := r.prom
		if strings.Contains(url, "/g-") {
			body = r.graf
		}
		os.MkdirAll(filepath.Dir(path), 0o700)
		return os.WriteFile(path, body, 0o600)
	}
	t.Cleanup(func() { fetch = old })
	data := t.TempDir()
	if err := setup(context.Background(), k, data, ""); err != nil {
		t.Fatal(err)
	}
	if opt, _ := os.ReadDir(filepath.Join(data, "opt")); len(opt) != 2 {
		t.Fatalf("opt holds more than the two programs: %v", opt)
	}
}

func TestAFailedDownloadLeavesNoFile(t *testing.T) {
	srv := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		switch r.URL.Path {
		case "/cut":
			// a length the body never reaches: the copy fails midway
			w.Header().Set("Content-Length", "1000000")
			w.Write([]byte("part"))
		default:
			http.NotFound(w, r)
		}
	}))
	defer srv.Close()
	dir := t.TempDir()
	for _, name := range []string{"cut", "missing"} {
		path := filepath.Join(dir, name)
		if err := download(context.Background(), srv.URL+"/"+name, path); err == nil {
			t.Errorf("%s: download succeeded", name)
		}
		if _, err := os.Stat(path); err == nil {
			t.Errorf("%s: a partial file was left", name)
		}
	}
}

func TestAStalledDownloadEnds(t *testing.T) {
	old := downloadIdle
	downloadIdle = 200 * time.Millisecond
	t.Cleanup(func() { downloadIdle = old })
	srv := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		w.Header().Set("Content-Length", "1000000")
		w.Write([]byte("part"))
		w.(http.Flusher).Flush()
		<-r.Context().Done()
	}))
	defer srv.Close()
	path := filepath.Join(t.TempDir(), "stall")
	err := download(context.Background(), srv.URL+"/stall", path)
	if err == nil || !strings.Contains(err.Error(), "nothing received") {
		t.Fatalf("download = %v", err)
	}
	if _, err := os.Stat(path); err == nil {
		t.Fatal("a partial file was left")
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
		if err := unpack(context.Background(), path, filepath.Join(dir, "out")); err == nil {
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
	if err := unpack(context.Background(), path, filepath.Join(dir, "out")); err != nil {
		t.Fatal(err)
	}
	if got, _ := os.ReadFile(filepath.Join(dir, "out", "prometheus.exe")); string(got) != "bin" {
		t.Fatalf("prometheus.exe = %q", got)
	}
}

func TestAStopEndsTheUnpacking(t *testing.T) {
	ctx, cancel := context.WithCancel(context.Background())
	cancel()
	dir := t.TempDir()
	path := filepath.Join(dir, "a.tar.gz")
	os.WriteFile(path, tarGz(t, entry{name: "top/file", body: "x"}), 0o644)
	if err := unpack(ctx, path, filepath.Join(dir, "out")); !errors.Is(err, context.Canceled) {
		t.Fatalf("unpack = %v", err)
	}
}
