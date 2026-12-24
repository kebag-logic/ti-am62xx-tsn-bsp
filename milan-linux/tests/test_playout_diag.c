// SPDX-License-Identifier: Apache-2.0
#include "../src/playout.c"
#include <assert.h>
#include <stdio.h>
int main(void)
{
	media_diagnostics = true;
	struct playout p = {0};
	p.cfg.channels = 2;
	p.cfg.guard_frames = 12; // the lateness and overrun counts below assume a 12-frame guard
	p.ring_frames = 32;
	if (playout_alloc(&p) != 0)
		abort();
	atomic_store(&p.running, true);
	atomic_store(&p.gate, 1); // placed: writes admitted
	int32_t samples[] = {10, 20, 30, 40, 50, 60};
	struct playout_route r0 = {0, 0}, r1 = {0, 1};
	assert(playout_write_path(&p, 0, 12, &r0, 1, 1, samples, 6) == 6);
	assert(playout_write_path(&p, 1, 12, &r1, 1, 1, samples, 3) == 3);
	for (unsigned i = 0; i < 6; ++i)
		assert(p.ring[(12 + i) * 2] == samples[i]);
	struct milan_media_playout rep = {0};
	assert(take(&p, p.cfg.snk, 12, 18, &rep));
	assert(media_diag_read(0, MEDIA_RX_RING_UNDER).count == 0);
	assert(media_diag_read(1, MEDIA_RX_RING_UNDER).count == 3);
	assert(media_diag_read(2, MEDIA_RX_RING_UNDER).count == 0); // never primed
	assert(playout_write_path(&p, 0, 28, &r0, 1, 1, samples, 6) == 4);
	assert(media_diag_read(0, MEDIA_RX_LATE_DROP).count == 2);
	assert(playout_write_path(&p, 1, 48, &r1, 1, 1, samples, 6) == 2);
	assert(media_diag_read(1, MEDIA_RX_RING_OVER).count == 4);
	// Stop/rebind suppresses expected silence, never resets lifetime counts.
	playout_diag_bind(&p, 1);
	uint64_t count = media_diag_read(1, MEDIA_RX_RING_UNDER).count;
	assert(take(&p, p.cfg.snk, 50, 56, &rep));
	assert(media_diag_read(1, MEDIA_RX_RING_UNDER).count == count);
	assert(media_diag_read(1, MEDIA_RX_RING_OVER).last_ns > 0);
	// The jack's writes note nothing on any path, CRF's included, even when
	// they are trimmed (a repeat) or past the ring
	struct playout j = {0};
	j.cfg.channels = 2;
	j.cfg.guard_frames = 1;
	j.ring_frames = 1024;
	if (playout_alloc(&j) != 0)
		abort();
	atomic_store(&j.running, true);
	atomic_store(&j.gate, 1);
	static const enum media_diag_kind kinds[] = {MEDIA_RX_LATE_DROP, MEDIA_RX_RING_OVER, MEDIA_RX_RING_UNDER};
	uint64_t before[MILAN_MEDIA_DIAG_PATHS][3];
	for (unsigned d = 0; d < MILAN_MEDIA_DIAG_PATHS; ++d)
		for (unsigned k = 0; k < 3; ++k)
			before[d][k] = media_diag_read(d, kinds[k]).count;
	assert(playout_write_row(&j, 0, 20, &r0, 1, 1, samples, 6) == 6);
	assert(playout_write_row(&j, 0, 20, &r0, 1, 1, samples, 6) == 0);
	assert(playout_write_row(&j, 0, 1024, &r0, 1, 1, samples, 6) == 0);
	for (unsigned d = 0; d < MILAN_MEDIA_DIAG_PATHS; ++d)
		for (unsigned k = 0; k < 3; ++k)
			if (media_diag_read(d, kinds[k]).count != before[d][k]) {
				printf("playout real ring: FAIL, the jack's writes noted %llu on path %u, kind %u\n",
				       (unsigned long long)(media_diag_read(d, kinds[k]).count - before[d][k]), d, k);
				return 1;
			}
	// while the USB playout's input still counts its own
	assert(playout_write_path(&p, 0, 50, &r0, 1, 1, samples, 6) == 0);
	assert(media_diag_read(0, MEDIA_RX_LATE_DROP).count == 8);
	playout_free(&j);
	playout_free(&p);
	puts("playout real ring: per-path gaps, late/early rejection, rebind, unchanged samples, no jack notes PASS");
}
