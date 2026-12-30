# Peer delay requester checks

Build the real requester against deterministic timestamp and transmit stubs. No sockets, clocks, interfaces, or hardware are accessed.

```sh
sh validation/gptp-ascapable/run.sh FLEXPTP OUTPUT_BINARY PROFILE
```

Use the fully patched flexPTP source and the installed flexptpd configuration. Omitting PROFILE runs the requester checks without configuration checks.

The checks cover the fifth loss, missing Follow_Up, response deadlines, duplicate responses, cease duration, recovery, and unchanged 802.1AS-2020 defaults.

The Milan profile selects `ptp gptp pdelay2011 on` and `ptp gptp lostresp 3`. Changing the transmitted minor version alone does not select requester behavior.

IEEE 802.1AS-2011 Figure 11-8, including both corrigenda, compares lostResponses before incrementing. Thus four losses retain asCapable, and the fifth clears it.

Milan v1.2 4.2.6.2.6 permits an implementation choice for late responses. This profile takes a response up to half the current Pdelay_Req interval after its request (500 milliseconds at the 1 second interval, never less than 15.006181 milliseconds), and counts a later one as lost. The half interval is not from a clause: conformance testing separates late responses there. It is stricter than 4.2.6.2.6 recommends, which is that responses before the next request should not clear asCapable.

A port reset does not restart the Pdelay_Req sequenceId, and no answer is taken between a reset and the first request after it. An answer to a request from before the reset completes no newer exchange and is not counted. Each run of flexptpd starts the sequenceId from a different value.

The stub clock steps two intervals at each reading, so no request here waits for its interval to end. The fork's `test_pdelay_negative` tests that wait, and `tools/test_flexptp.py` runs it on the patched source.

The clock is never stepped here either. The fork's `test_pdelay_step` covers a step in the middle of an exchange, and runs with it.

A duplicate invalidates its exchange. It counts as one loss, including duplicates arriving after completion. Three successive requests answered by different clocks start the configured cease.

The link delay floor clears asCapable when the median of the last seven exchanges falls below -150 ns. Milan v1.2 4.2.6.2.7 asks that a delay down to -80 ns not clear it; -150 ns keeps that with a margin. From a full history the fourth exchange below the floor clears asCapable, and the fourth back at or above it recovers. Exchanges below the floor are still answered. The checks read the floor from the installed configuration, -150 ns otherwise.

The default requester retains its existing 802.1AS-2020 behavior. The profile option is independent of minorVersionPTP and the cease interval.
