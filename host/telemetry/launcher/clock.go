// SPDX-FileCopyrightText: Copyright (c) 2026 Kebag-Logic
// SPDX-License-Identifier: Apache-2.0

package main

// The board has no battery clock: the launcher gives it this computer's date
// (milan-linux/board-clock/README.md), at the first contact and every ten
// minutes after. It asks each adapter with the board's USB IDs, whether or not
// the telemetry answers there: a release has the telemetry off.

import (
	"context"
	"net/http"
	"net/netip"
	"strconv"
	"time"
)

const (
	clockPort    = 9102
	clockTimeout = time.Second // the date is as old as the answer is late
	clockEvery   = 10 * time.Minute
)

// dated is what became of the date at one adapter.
type dated struct {
	ident string    // the candidate's: another one is a board plugged in again, or restarted
	next  time.Time // not before this; zero: at the next scan
	told  int       // the last answer told
}

// dates gives each candidate the date.
type dates struct {
	boards map[string]dated // by the candidate's key
	// sendDate and time.Now; tests replace them
	send func(context.Context, boardAt) (int, error)
	now  func() time.Time
}

func newDates() *dates {
	return &dates{boards: map[string]dated{}, send: sendDate, now: time.Now}
}

// What the board's answer means for the user. Any other answer, or none, is
// not told: the board still starts, takes its date from NTP or is an older one.
var dateOutcome = map[int]string{
	http.StatusOK:           "the board has this computer's date",
	http.StatusUnauthorized: "the board wants a token for its date, or another one (\"tokens\" in settings.json)",
	http.StatusForbidden:    "the board refused this computer's date: is it right?",
}

// give sends c the date if it is due, and says what came of it once.
func (d *dates) give(ctx context.Context, c candidate, logf func(string, ...any)) {
	b := d.boards[c.key]
	if b.ident != c.ident {
		b = dated{ident: c.ident}
	}
	if d.now().Before(b.next) {
		return
	}
	status, err := d.send(ctx, c.board)
	if text, ok := dateOutcome[status]; err == nil && ok {
		b.next = d.now().Add(clockEvery)
		if b.told != status {
			logf("%s: %s", c.where, text)
			b.told = status
		}
	}
	d.boards[c.key] = b
}

// forget drops the adapters that are gone.
func (d *dates) forget(seen map[string]bool) {
	for key := range d.boards {
		if !seen[key] {
			delete(d.boards, key)
		}
	}
}

// sendDate sends b this computer's date, and returns the answer's status.
func sendDate(ctx context.Context, b boardAt) (int, error) {
	b.Addr = netip.AddrPortFrom(b.Addr.Addr(), clockPort)
	return putDate(ctx, b, time.Now())
}

func putDate(ctx context.Context, b boardAt, now time.Time) (int, error) {
	path := "/clock/" + strconv.FormatInt(now.Unix(), 10)
	req, err := http.NewRequestWithContext(ctx, http.MethodPut, boardURL(b.Addr, path), nil)
	if err != nil {
		return 0, err
	}
	if b.Token != "" {
		req.Header.Set("Authorization", "Bearer "+b.Token)
	}
	resp, err := boardClient(b, clockTimeout).Do(req)
	if err != nil {
		return 0, err
	}
	resp.Body.Close()
	return resp.StatusCode, nil
}
