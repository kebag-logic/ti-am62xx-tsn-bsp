// SPDX-FileCopyrightText: Copyright (c) 2026 Kebag-Logic
// SPDX-License-Identifier: Apache-2.0
//
// test_alsa_pitch.c - the pitch writer's thread (alsa_port.c) takes no signal: SIGTERM and SIGINT reach milan-mediad's
// main thread, also while a start the loops were refused in starts again. The creator's own mask stays as it was.

#include "../src/alsa_port.c"

#include <signal.h>
#include <stdio.h>

int main(void)
{
	struct alsa_pitch p = {.want = NO_PITCH, .efd = -1};
	if (pitch_spawn(&p) != 0) {
		printf("FAIL the pitch writer did not start\n");
		return 1;
	}
	// to the thread itself: a thread that takes it ends the process by the default action
	bool held = pthread_kill(p.writer, SIGTERM) == 0 && pthread_kill(p.writer, SIGINT) == 0;
	(void)usleep(20000);
	sigset_t mine;
	pthread_sigmask(SIG_SETMASK, NULL, &mine);
	bool open = !sigismember(&mine, SIGTERM) && !sigismember(&mine, SIGINT);
	atomic_store(&p.stop, true);
	(void)eventfd_write(p.efd, 1);
	pthread_join(p.writer, NULL);
	close(p.efd);
	printf("%s: the pitch writer takes no signal, its creator still does\n", held && open ? "PASS" : "FAIL");
	return held && open ? 0 : 1;
}
