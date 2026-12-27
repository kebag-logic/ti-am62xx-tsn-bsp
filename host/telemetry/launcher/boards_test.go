// SPDX-FileCopyrightText: Copyright (c) 2026 Kebag-Logic
// SPDX-License-Identifier: Apache-2.0

package main

import (
	"context"
	"errors"
	"fmt"
	"io"
	"net"
	"net/http"
	"net/netip"
	"os"
	"path/filepath"
	"strconv"
	"strings"
	"testing"
)

// world is what a fake tracker sees: the adapters plugged in, what answers
// at each address, every probe made and every line logged.
type world struct {
	plugged []adapter
	answers map[string]error // by address; nil is a board
	models  map[string]string
	probed  []boardAt
	logs    []string
}

func (w *world) probe(_ context.Context, b boardAt) (probeResult, error) {
	w.probed = append(w.probed, b)
	err, ok := w.answers[b.Addr.String()]
	if !ok {
		return probeResult{}, &probeError{noAnswer, "connection refused"}
	}
	if err != nil {
		return probeResult{}, err
	}
	return probeResult{Exporter: true, Model: w.models[b.Addr.String()]}, nil
}

// board makes addr answer as a board of model.
func (w *world) board(addr, model string) {
	w.answers[addr] = nil
	w.models[addr] = model
}

func (w *world) said(part string) int {
	n := 0
	for _, l := range w.logs {
		if strings.Contains(l, part) {
			n++
		}
	}
	return n
}

// fakeTracker scans w; its relays are real, on ports the system picks.
func fakeTracker(t *testing.T, w *world) *tracker {
	t.Helper()
	dir := t.TempDir()
	tr := newTracker(defaultSettings(), aliases{}, filepath.Join(dir, "aliases.json"), filepath.Join(dir, "targets.json"))
	tr.list = func(context.Context) ([]adapter, error) { return w.plugged, nil }
	tr.probe = w.probe
	tr.dates.send = func(context.Context, boardAt) (int, error) { return 0, errors.New("no date service") }
	tr.relay = func(_ int, b boardAt) (*relay, error) { return startRelay(0, b) }
	tr.logf = func(f string, a ...any) { w.logs = append(w.logs, fmt.Sprintf(f, a...)) }
	t.Cleanup(tr.closeAll)
	return tr
}

func newWorld(plugged ...adapter) *world {
	return &world{plugged: plugged, answers: map[string]error{}, models: map[string]string{}}
}

func usbAdapter(name string, index int, mac string) adapter {
	m, _ := net.ParseMAC(mac)
	return adapter{Name: name, USB: boardUSB, Zone: name, Index: index, MAC: m}
}

// at is the exporter's address behind an adapter with the computer's MAC
// hostMAC, named zone (the privacy check refuses such addresses as text).
func at(hostMAC, zone string) string {
	m, _ := net.ParseMAC(hostMAC)
	board, _ := boardMAC(m)
	return netip.AddrPortFrom(linkLocal(board, zone), exporterPort).String()
}

const (
	mac1 = "02:12:34:56:78:01"
	mac2 = "02:aa:bb:cc:dd:01"
)

func TestScanFindsBoardsAndDropsTheUnplugged(t *testing.T) {
	w := newWorld(usbAdapter("usb1", 4, mac1), usbAdapter("usb2", 5, mac2), usbAdapter("usb3", 6, "02:00:00:00:00:05"))
	w.board(at(mac1, "usb1"), "pocketbeagle2")
	w.board(at(mac2, "usb2"), "sk-am62b")
	tr := fakeTracker(t, w)
	if !tr.scan(context.Background()) {
		t.Fatal("the first scan found no board")
	}
	ports := tr.ports()
	if len(ports) != 2 || ports["pocketbeagle2-1"] == 0 || ports["sk-am62b-1"] == 0 {
		t.Fatalf("ports %v", ports)
	}
	if tr.scan(context.Background()) {
		t.Fatal("a scan with nothing new reported a change")
	}
	w.plugged = w.plugged[1:]
	if !tr.scan(context.Background()) || len(tr.ports()) != 1 {
		t.Fatalf("after unplugging usb1: %v", tr.ports())
	}
	data, _ := os.ReadFile(tr.targetsPath)
	if strings.Contains(string(data), "pocketbeagle2-1") || !strings.Contains(string(data), "sk-am62b-1") {
		t.Fatalf("targets file %s", data)
	}
}

// Round 1 kept a board by its MAC alone: replugged faster than a scan, the
// adapter came back under another name and the old relay led nowhere.
func TestAFastReplugGetsANewRelayOnTheNewAdapter(t *testing.T) {
	_, srv := newFakeBoard(t, servePage)
	var dialled []string
	old := dial
	dial = func(ctx context.Context, ifname string, _ netip.AddrPort) (net.Conn, error) {
		dialled = append(dialled, ifname)
		var d net.Dialer
		return d.DialContext(ctx, "tcp", srv.Listener.Addr().String())
	}
	t.Cleanup(func() { dial = old })

	w := newWorld(usbAdapter("usb1", 4, mac1))
	w.board(at(mac1, "usb1"), "pocketbeagle2")
	w.board(at(mac1, "usb7"), "pocketbeagle2")
	tr := fakeTracker(t, w)
	tr.scan(context.Background())
	// no scan between: the adapter is back as usb7
	w.plugged = []adapter{usbAdapter("usb7", 9, mac1)}
	if !tr.scan(context.Background()) {
		t.Fatal("the replug went unseen")
	}
	b := tr.boards[mac1]
	if b == nil || b.alias != "pocketbeagle2-1" || b.relay.Board().Adapter != "usb7" {
		t.Fatalf("after the replug: %+v", b)
	}
	resp, err := http.Get("http://127.0.0.1:" + strconv.Itoa(b.relay.Port()) + "/metrics")
	if err != nil {
		t.Fatal(err)
	}
	got, _ := io.ReadAll(resp.Body)
	resp.Body.Close()
	if string(got) != page || len(dialled) != 1 || dialled[0] != "usb7" {
		t.Fatalf("the new relay gave %q through %v", got, dialled)
	}
	if w.said("came back as adapter usb7") != 1 {
		t.Fatalf("logs %q", w.logs)
	}
}

func TestTheSameNameWithAnotherIndexIsAReplugToo(t *testing.T) {
	// as on Linux: the zone is the index
	indexed := func(index int) adapter {
		a := usbAdapter("usb1", index, mac1)
		a.Zone = strconv.Itoa(index)
		return a
	}
	w := newWorld(indexed(4))
	w.board(at(mac1, "4"), "pocketbeagle2")
	w.board(at(mac1, "11"), "pocketbeagle2")
	tr := fakeTracker(t, w)
	tr.scan(context.Background())
	first := tr.boards[mac1].relay
	w.plugged = []adapter{indexed(11)}
	if !tr.scan(context.Background()) || tr.boards[mac1].relay == first {
		t.Fatal("the relay of the renumbered adapter was kept")
	}
	if zone := tr.boards[mac1].relay.Board().Addr.Addr().Zone(); zone != "11" {
		t.Fatalf("the new relay dials zone %q", zone)
	}
}

// A board back on a new adapter is refused for a few seconds while its
// exporter binds to it: once, that is not a reason to name the diagnostics
// switch. A refusal at the next scan is.
func TestABoardBackOnANewAdapterGetsOneScanBeforeTheDiagHint(t *testing.T) {
	for _, c := range []struct {
		name     string
		answers  bool // the exporter listens by the scan after the replug
		hints    int
		retrying int
	}{{"listening by the next scan", true, 0, 1}, {"still refusing at the next scan", false, 1, 1}} {
		t.Run(c.name, func(t *testing.T) {
			w := newWorld(usbAdapter("usb1", 4, mac1))
			w.board(at(mac1, "usb1"), "pocketbeagle2")
			tr := fakeTracker(t, w)
			tr.scan(context.Background())
			w.plugged = []adapter{usbAdapter("usb7", 9, mac1)} // usb7 refuses: not yet bound there
			tr.scan(context.Background())
			if c.answers {
				w.board(at(mac1, "usb7"), "pocketbeagle2")
			}
			tr.scan(context.Background())
			if w.said("diagnostics switch") != c.hints || w.said("not listening yet") != c.retrying {
				t.Fatalf("logs %q", w.logs)
			}
			if found := tr.boards[mac1] != nil; found != c.answers {
				t.Fatalf("board tracked: %v", found)
			}
		})
	}
}

// The grace is for an exporter not yet bound to the new adapter. One that
// answered, here with a 401, was listening: its next refusal is the hint.
func TestAnAnswerSpendsTheGraceOfABoardBack(t *testing.T) {
	w := newWorld(usbAdapter("usb1", 4, mac1))
	w.board(at(mac1, "usb1"), "pocketbeagle2")
	tr := fakeTracker(t, w)
	tr.scan(context.Background())
	w.plugged = []adapter{usbAdapter("usb7", 9, mac1)}
	w.answers[at(mac1, "usb7")] = &probeError{tokenRefused, "401 Unauthorized"}
	tr.scan(context.Background())
	delete(w.answers, at(mac1, "usb7")) // now it refuses
	tr.scan(context.Background())
	if w.said("wants a token") != 1 || w.said("not listening yet") != 0 || w.said("diagnostics switch") != 1 {
		t.Fatalf("logs %q", w.logs)
	}
}

// The grace is per appearance: a board back, refusing, whose adapter goes
// again before the next scan (a flaky cable, the gadget remade while the
// board boots) gets it again when it comes back.
func TestEachReturnOfABoardGetsItsOwnGrace(t *testing.T) {
	w := newWorld(usbAdapter("usb1", 4, mac1))
	w.board(at(mac1, "usb1"), "pocketbeagle2")
	tr := fakeTracker(t, w)
	tr.scan(context.Background())
	back := []adapter{usbAdapter("usb7", 9, mac1)} // refusing: not yet bound there
	w.plugged = back
	tr.scan(context.Background())
	w.plugged = nil
	tr.scan(context.Background())
	w.plugged = back
	tr.scan(context.Background())
	if w.said("not listening yet") != 2 || w.said("diagnostics switch") != 0 {
		t.Fatalf("logs %q", w.logs)
	}
}

// The grace is per adapter too: a board back, refusing, whose adapter is
// remade by the next scan, with no scan in between that misses it, gets it
// again on the new one. Its next refusal there is the hint.
func TestEachAdapterOfABoardBackGetsItsOwnGrace(t *testing.T) {
	w := newWorld(usbAdapter("usb1", 4, mac1))
	w.board(at(mac1, "usb1"), "pocketbeagle2")
	tr := fakeTracker(t, w)
	tr.scan(context.Background())
	w.plugged = []adapter{usbAdapter("usb7", 9, mac1)} // refusing: not yet bound there
	tr.scan(context.Background())
	w.plugged = []adapter{usbAdapter("usb7", 11, mac1)} // remade, still refusing
	tr.scan(context.Background())
	if w.said("not listening yet") != 2 || w.said("diagnostics switch") != 0 {
		t.Fatalf("logs %q", w.logs)
	}
	tr.scan(context.Background())
	if w.said("not listening yet") != 2 || w.said("diagnostics switch") != 1 {
		t.Fatalf("logs %q", w.logs)
	}
}

func TestABoardNeverSeenGetsTheDiagHintAtOnce(t *testing.T) {
	w := newWorld(usbAdapter("usb1", 4, mac1))
	tr := fakeTracker(t, w)
	tr.scan(context.Background())
	if w.said("diagnostics switch") != 1 || w.said("not listening yet") != 0 {
		t.Fatalf("logs %q", w.logs)
	}
}

func TestARemadeAdapterIsNotADiagHint(t *testing.T) {
	w := newWorld(usbAdapter("usb1", 4, mac1))
	w.answers[at(mac1, "usb1")] = &probeError{adapterChanged, "connect: invalid argument"}
	tr := fakeTracker(t, w)
	tr.scan(context.Background())
	if w.said("the adapter changed") != 1 || w.said("diagnostics switch") != 0 {
		t.Fatalf("logs %q", w.logs)
	}
}

func TestEachTokenGoesToItsAdaptersBoardOnly(t *testing.T) {
	w := newWorld(usbAdapter("usb1", 4, mac1), usbAdapter("usb2", 5, mac2))
	tr := fakeTracker(t, w)
	tr.settings.Tokens = map[string]string{mac1: "t1"}
	tr.scan(context.Background())
	for _, b := range w.probed {
		want := ""
		if b.Adapter == "usb1" {
			want = "t1"
		}
		if b.Token != want {
			t.Errorf("probe through %s carried %q", b.Adapter, b.Token)
		}
	}
	if len(w.probed) != 2 {
		t.Fatalf("probed %+v", w.probed)
	}
}

func TestASettingsBoardNeedsItsAdapter(t *testing.T) {
	// another adapter with the board's IDs is there, not this board's
	w := newWorld(usbAdapter("usb2", 5, mac2))
	w.board("192.0.2.7:9101", "sk-am62b")
	tr := fakeTracker(t, w)
	tr.settings.Boards = []manualBoard{{Adapter: mac1, Address: "192.0.2.7"}}
	tr.scan(context.Background())
	for _, b := range w.probed {
		if b.Addr.String() == "192.0.2.7:9101" {
			t.Fatalf("probed without its adapter: %+v", w.probed)
		}
	}
	w.probed = nil
	w.plugged = []adapter{usbAdapter("usb1", 4, mac1)}
	tr.scan(context.Background())
	if _, ok := tr.ports()["sk-am62b-1"]; !ok {
		t.Fatalf("ports %v", tr.ports())
	}
	for _, b := range w.probed {
		if b.Adapter != "usb1" {
			t.Fatalf("probed through %q", b.Adapter)
		}
	}
	w.plugged = nil
	if !tr.scan(context.Background()) || len(tr.ports()) != 0 {
		t.Fatalf("its adapter gone, the board stayed: %v", tr.ports())
	}
}

func TestASettingsIPv6BoardTakesItsAdaptersZone(t *testing.T) {
	w := newWorld(usbAdapter("usb1", 4, mac1))
	tr := fakeTracker(t, w)
	tr.settings.Boards = []manualBoard{{Adapter: mac1, Address: "fe80::7"}}
	tr.scan(context.Background())
	found := false
	for _, b := range w.probed {
		found = found || b.Addr.String() == "[fe80::7%usb1]:9101"
	}
	if !found {
		t.Fatalf("probed %+v", w.probed)
	}
}

// Round 1 logged every failed probe, every 5 s, for ever.
func TestWhyThereIsNoBoardIsToldOnceAReason(t *testing.T) {
	w := newWorld(usbAdapter("usb1", 4, mac1))
	tr := fakeTracker(t, w)
	for range 3 {
		tr.scan(context.Background())
	}
	w.answers[at(mac1, "usb1")] = &probeError{tokenRefused, "401 Unauthorized"}
	for range 3 {
		tr.scan(context.Background())
	}
	if w.said("nothing answers") != 1 || w.said("wants a token") != 1 {
		t.Fatalf("logs %q", w.logs)
	}
}

func TestTheTokenHintNamesTheAdaptersMAC(t *testing.T) {
	w := newWorld(usbAdapter("usb1", 4, mac1))
	w.answers["192.0.2.7:9101"] = &probeError{tokenRefused, "401 Unauthorized"}
	tr := fakeTracker(t, w)
	tr.settings.Boards = []manualBoard{{Adapter: mac1, Address: "192.0.2.7"}}
	tr.scan(context.Background())
	if w.said(`"tokens": {"`+mac1+`": "..."}`) != 1 {
		t.Fatalf("logs %q", w.logs)
	}
}

func TestRelaysSkipHeldAndBusyPorts(t *testing.T) {
	w := newWorld(usbAdapter("usb1", 4, mac1), usbAdapter("usb2", 5, mac2))
	w.board(at(mac1, "usb1"), "pocketbeagle2")
	w.board(at(mac2, "usb2"), "pocketbeagle2")
	tr := fakeTracker(t, w)
	tried := map[string][]int{}
	tr.relay = func(port int, b boardAt) (*relay, error) {
		tried[b.Adapter] = append(tried[b.Adapter], port)
		if port == firstRelayPort {
			return nil, fmt.Errorf("another program has %d", port)
		}
		return startRelay(port, b)
	}
	tr.scan(context.Background())
	if len(tr.boards) != 2 {
		t.Fatalf("boards %v, ports tried %v", tr.ports(), tried)
	}
	for adapter, ports := range tried {
		if ports[0] != firstRelayPort {
			t.Errorf("%s: ports tried %v", adapter, ports)
		}
	}
	// usb1 is scanned first; usb2 never tries the port its board holds
	held := tr.boards[mac1].relay.Port()
	for _, p := range tried["usb2"] {
		if p == held {
			t.Fatalf("tried the held port %d again: %v", held, tried)
		}
	}
}

func TestAFailedTargetsWriteIsTriedAgain(t *testing.T) {
	w := newWorld(usbAdapter("usb1", 4, mac1))
	w.board(at(mac1, "usb1"), "pocketbeagle2")
	tr := fakeTracker(t, w)
	dir := filepath.Join(t.TempDir(), "later")
	tr.targetsPath = filepath.Join(dir, "targets.json")
	tr.scan(context.Background())
	if w.said("targets file") != 1 {
		t.Fatalf("logs %q", w.logs)
	}
	os.Mkdir(dir, 0o700)
	if tr.scan(context.Background()) {
		t.Fatal("a retry reported a change")
	}
	if data, err := os.ReadFile(tr.targetsPath); err != nil || !strings.Contains(string(data), "pocketbeagle2-1") {
		t.Fatalf("targets file %q, %v", data, err)
	}
}

// Round 1 said nothing when no board was plugged in.
func TestNoAdapterIsToldOnceUntilOneComes(t *testing.T) {
	w := newWorld()
	tr := fakeTracker(t, w)
	tr.scan(context.Background())
	tr.scan(context.Background())
	w.plugged = []adapter{usbAdapter("usb1", 4, mac1)}
	tr.scan(context.Background())
	w.plugged = nil
	tr.scan(context.Background())
	if n := w.said("no adapter with the board's USB IDs"); n != 2 {
		t.Fatalf("told %d times: %q", n, w.logs)
	}
}

// Round 2 kept the computed address and the settings one as two places: a
// board answering at both was two targets, with two aliases.
func TestADualStackBoardIsOneTarget(t *testing.T) {
	w := newWorld(usbAdapter("usb1", 4, mac1))
	w.board(at(mac1, "usb1"), "pocketbeagle2")
	w.board("192.0.2.7:9101", "pocketbeagle2")
	tr := fakeTracker(t, w)
	tr.aliases[mac1] = "desk-left"
	tr.settings.Boards = []manualBoard{{Adapter: mac1, Address: "192.0.2.7"}}
	tr.scan(context.Background())
	tr.scan(context.Background())
	if ports := tr.ports(); len(ports) != 1 || ports["desk-left"] == 0 {
		t.Fatalf("ports %v", ports)
	}
	for _, b := range w.probed {
		if b.Addr.String() != "192.0.2.7:9101" {
			t.Fatalf("probed the computed address too: %+v", w.probed)
		}
	}
	data, _ := os.ReadFile(tr.targetsPath)
	if strings.Count(string(data), `"targets"`) != 1 {
		t.Fatalf("targets file %s", data)
	}
}

func TestAnIPv4OnlyBoardGetsNoDiagHint(t *testing.T) {
	w := newWorld(usbAdapter("usb1", 4, mac1))
	w.board("192.0.2.7:9101", "sk-am62b")
	tr := fakeTracker(t, w)
	tr.settings.Boards = []manualBoard{{Adapter: mac1, Address: "192.0.2.7"}}
	tr.scan(context.Background())
	if len(tr.ports()) != 1 || w.said("nothing answers") != 0 {
		t.Fatalf("ports %v, logs %q", tr.ports(), w.logs)
	}
	w.plugged = nil
	tr.scan(context.Background())
	if data, _ := os.ReadFile(tr.targetsPath); string(data) != "[]\n" {
		t.Fatalf("after unplug, targets %s", data)
	}
}

// Where the zone is the adapter's name (macOS), only the index tells a
// remade adapter from the old one.
func TestTheSameNameAndZoneWithAnotherIndexIsAReplug(t *testing.T) {
	w := newWorld(usbAdapter("usb1", 4, mac1))
	w.board(at(mac1, "usb1"), "pocketbeagle2")
	tr := fakeTracker(t, w)
	tr.scan(context.Background())
	first := tr.boards[mac1].relay
	w.plugged = []adapter{usbAdapter("usb1", 11, mac1)}
	if !tr.scan(context.Background()) || tr.boards[mac1].relay == first {
		t.Fatal("the relay of the renumbered adapter was kept")
	}
}

// A search that fails says nothing: the board stays, and its relay with it.
func TestAFailedSearchDropsNoBoard(t *testing.T) {
	w := newWorld(usbAdapter("usb1", 4, mac1))
	w.board(at(mac1, "usb1"), "pocketbeagle2")
	tr := fakeTracker(t, w)
	r, data := newReport(t)
	tr.report = r
	tr.scan(context.Background())
	tr.list = func(context.Context) ([]adapter, error) { return nil, errors.New("ioreg took too long") }
	for i := 0; i < 2; i++ {
		if tr.scan(context.Background()) || len(tr.ports()) != 1 {
			t.Fatalf("after a failed search: %v", tr.ports())
		}
	}
	if w.said("adapter search") != 1 || w.said("no adapter with") != 0 {
		t.Errorf("logs %q", w.logs)
	}
	r.finish(nil)
	if got := steps(t, data); !strings.HasSuffix(got, "found on adapter 1; adapters: adapters-unknown; end: stopped as asked") {
		t.Errorf("report %q", got)
	}
}

// Nor does a probe that the user's stop cut short.
func TestAStopDuringAProbeIsNoSilentBoard(t *testing.T) {
	w := newWorld(usbAdapter("usb1", 4, mac1))
	tr := fakeTracker(t, w)
	r, data := newReport(t)
	tr.report = r
	ctx, cancel := context.WithCancel(context.Background())
	tr.probe = func(ctx context.Context, b boardAt) (probeResult, error) { cancel(); return w.probe(ctx, b) }
	tr.scan(ctx)
	r.finish(nil)
	if got := steps(t, data); strings.Contains(got, "no board") || w.said("nothing answers") != 0 {
		t.Errorf("report %q, logs %q", got, w.logs)
	}
}
