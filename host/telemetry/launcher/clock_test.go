// SPDX-FileCopyrightText: Copyright (c) 2026 Kebag-Logic
// SPDX-License-Identifier: Apache-2.0

package main

import (
	"context"
	"errors"
	"net/http"
	"net/http/httptest"
	"testing"
	"time"
)

// clockWorld is a board's date service as the tracker meets it, on a clock
// that the test moves.
type clockWorld struct {
	answer int // 0: nothing answers
	sent   []boardAt
	now    time.Time
}

func (w *clockWorld) send(_ context.Context, b boardAt) (int, error) {
	w.sent = append(w.sent, b)
	if w.answer == 0 {
		return 0, errors.New("connection refused")
	}
	return w.answer, nil
}

func datingTracker(t *testing.T, w *world, c *clockWorld) *tracker {
	tr := fakeTracker(t, w)
	c.now = time.Unix(1766829420, 0)
	tr.dates.send = c.send
	tr.dates.now = func() time.Time { return c.now }
	return tr
}

func TestABoardWithoutTelemetryGetsItsDate(t *testing.T) {
	w, c := newWorld(usbAdapter("usb1", 4, mac1)), &clockWorld{answer: http.StatusOK}
	tr := datingTracker(t, w, c)
	if tr.scan(context.Background()) {
		t.Fatal("a board was found where no telemetry answers")
	}
	if len(c.sent) != 1 || c.sent[0].Adapter != "usb1" || w.said("has this computer's date") != 1 {
		t.Fatalf("sent %v, logs %q", c.sent, w.logs)
	}
}

func TestTheDateIsSentAgainAfterTenMinutesAndAfterAReplug(t *testing.T) {
	w, c := newWorld(usbAdapter("usb1", 4, mac1)), &clockWorld{answer: http.StatusOK}
	tr := datingTracker(t, w, c)
	step := func(after time.Duration, want int, what string) {
		t.Helper()
		c.now = c.now.Add(after)
		tr.scan(context.Background())
		if len(c.sent) != want {
			t.Fatalf("%s: sent %d times, want %d", what, len(c.sent), want)
		}
	}
	step(0, 1, "first contact")
	step(clockEvery-time.Second, 1, "before the ten minutes are over")
	step(time.Second, 2, "after ten minutes")
	w.plugged[0].Index = 5
	step(scanEvery, 3, "the board restarted: its adapter has another index")
	adapters := w.plugged
	w.plugged = nil
	step(scanEvery, 3, "unplugged")
	w.plugged = adapters
	step(scanEvery, 4, "plugged in again")
	if w.said("has this computer's date") != 3 {
		t.Fatalf("told once for each contact, not each time: %q", w.logs)
	}
}

func TestABoardThatStillStartsIsAskedAtEachScan(t *testing.T) {
	w, c := newWorld(usbAdapter("usb1", 4, mac1)), &clockWorld{}
	tr := datingTracker(t, w, c)
	tr.scan(context.Background())
	c.answer = http.StatusTooManyRequests
	tr.scan(context.Background())
	if w.said("date") != 0 {
		t.Fatalf("told of a date that nobody took: %q", w.logs)
	}
	c.answer = http.StatusOK
	tr.scan(context.Background())
	tr.scan(context.Background())
	if len(c.sent) != 3 || w.said("has this computer's date") != 1 {
		t.Fatalf("sent %d times, logs %q", len(c.sent), w.logs)
	}
}

func TestARefusedDateIsToldOnce(t *testing.T) {
	for status, text := range map[int]string{http.StatusUnauthorized: "wants a token", http.StatusForbidden: "is it right?"} {
		w, c := newWorld(usbAdapter("usb1", 4, mac1)), &clockWorld{answer: status}
		tr := datingTracker(t, w, c)
		for range 3 {
			tr.scan(context.Background())
			c.now = c.now.Add(clockEvery)
		}
		if len(c.sent) != 3 || w.said(text) != 1 {
			t.Fatalf("%d: sent %d times, logs %q", status, len(c.sent), w.logs)
		}
	}
}

func TestTheRequestIsTheOneTheBoardKnows(t *testing.T) {
	var line, auth string
	srv := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		line, auth = r.Method+" "+r.RequestURI+" "+r.Proto, r.Header.Get("Authorization")
		w.WriteHeader(http.StatusForbidden)
	}))
	defer srv.Close()
	status, err := putDate(context.Background(), onLoopback(t, srv, "abc"), time.Unix(1766829420, 999e6))
	if err != nil || status != http.StatusForbidden || line != "PUT /clock/1766829420 HTTP/1.1" || auth != "Bearer abc" {
		t.Fatalf("%q, %q: %d, %v", line, auth, status, err)
	}
}
