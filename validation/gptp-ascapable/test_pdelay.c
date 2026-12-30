/* Exercise the real requester with deterministic timestamps and packet bodies. */
#include <inttypes.h>
#include <stdarg.h>
#include <stdio.h>
#include "gptp_pdelay.c"

PtpCoreState gPtpCoreState;
const TimestampI zeroTs = {0, 0};
extern void ptp_gptp_set_pdelay_2011(bool enabled) __attribute__((weak));
static unsigned failures;
static unsigned requests;
static int64_t floor_ns = -150; /* the packaged link delay floor */
static int64_t link_ns = 100;   /* the link delay each exchange measures */
int flexptpd_printf(const char *fmt, ...) { (void)fmt; return 0; }
void ptp_gptp_bmca_reselect(void) {}
bool ptp_event_enqueue(const PtpCoreEvent *event) { (void)event; return true; }
void ptp_gptp_publish_status(void) {}
void ptp_gptp_rate_history_cut(void) {}
void ptp_gptp_takeover_response_ingress(const TimestampI *t4) { (void)t4; }
void ptp_gptp_takeover_rate_point(const TimestampI *t3, double cf3, const TimestampI *t4) { (void)t3; (void)cf3; (void)t4; }
void ptp_invoke_user_event_cb(PtpUserEventCode event) { (void)event; }
uint32_t ptp_gptp_log_to_ticks(int8_t interval) { (void)interval; return 32; }
int64_t ptp_gptp_log_to_ns(int8_t interval) { (void)interval; return 1000000000; }
/* every reading is two intervals after the one before: no request is held */
int64_t ptp_monotonic_ns(void) { static int64_t t; return t += 2000000000; }
bool ptp_pdelay_timer_set(int64_t at) { (void)at; return true; }
/* the clock is never stepped here */
uint32_t ptp_clock_steps(void) { return 0; }
void ptp_gptp_fill_header(PtpHeader *h, PtpMessageType type, uint16_t length,
                          uint8_t domain, uint16_t seq, int8_t interval) {
    memset(h, 0, sizeof(*h));
    h->messageType = type;
    h->messageLength = length;
    h->domainNumber = domain;
    h->sequenceID = seq;
    h->logMessagePeriod = interval;
}
bool ptp_transmit_enqueue(const RawPtpMessage *msg) {
    RawPtpMessage sent = *msg;
    requests++;
    nsToTsI(&sent.ts, (int64_t)requests * 1000000000);
    msg->pTxCb(&sent);
    return true;
}
static void check(const char *name, bool ok) {
    printf("%s %s\n", ok ? "PASS" : "FAIL", name);
    failures += !ok;
}
static void next(void) {
    PD.tmr = 31;
    ptp_gptp_pdelay_tick();
}
static void start(unsigned allowed, unsigned minor) {
    memset(&S, 0, sizeof(S));
    requests = 0;
    S.hwoptions.clockIdentity = 1;
    S.gptp.linkUp = true;
    S.gptp.computeDelay = true;
    S.gptp.computeNrr = true;
    S.gptp.neighborPropDelayThresh_ns = 800;
    S.gptp.neighborPropDelayFloor_ns = floor_ns;
    S.gptp.allowedLostResponses = allowed;
    S.gptp.minorVersion = minor;
    if (ptp_gptp_set_pdelay_2011) {
        ptp_gptp_set_pdelay_2011(minor == 0);
    }
    S.gptp.ceaseS = 300;
    ptp_gptp_pdelay_reset();
    next();
}
static void packet(PtpMessageType type, uint64_t clock, int64_t delay) {
    RawPtpMessage raw = {0};
    PtpHeader h = {0};
    PtpDelay_RespIdentification id = {0};
    TimestampI stamp;
    h.messageType = type;
    h.sequenceID = PD.seq;
    h.clockIdentity = clock;
    h.sourcePortID = 1;
    h.flags.PTP_TWO_STEP = true;
    id.requestingSourceClockIdentity = S.hwoptions.clockIdentity;
    id.requestingSourcePortIdentity = PTP_PORT_ID;
    nsToTsI(&stamp, nsI(&PD.t1) + (type == PTP_MT_PDelay_Resp ? 100 : 100 + delay - 2 * link_ns));
    nsToTsI(&raw.ts, nsI(&PD.t1) + delay);
    ptp_write_binary_timestamps(raw.data, &stamp, 1);
    ptp_write_delay_resp_id_data(raw.data, &id);
    ptp_gptp_pdelay_rx(&raw, &h);
}
static void answer(int64_t delay) {
    packet(PTP_MT_PDelay_Resp, 2, delay);
    packet(PTP_MT_PDelay_Resp_Follow_Up, 2, delay);
}
static void ready(unsigned allowed, unsigned minor) {
    start(allowed, minor);
    for (unsigned i = 0; i < 3; i++) {
        answer(1000000);
        next();
    }
}
int main(int argc, char **argv) {
    if (argc > 1) {
        FILE *config = fopen(argv[1], "r");
        unsigned allowed = 9;
        bool selected = false;
        char line[256];
        if (!config) return 2;
        while (fgets(line, sizeof(line), config)) {
            sscanf(line, "ptp gptp lostresp %u", &allowed);
            sscanf(line, "ptp gptp nbfloor %" SCNd64, &floor_ns);
            if (!strcmp(line, "ptp gptp pdelay2011 on\n")) selected = true;
        }
        fclose(config);
        check("packaged profile selects 2011 with allowedLostResponses three", selected && allowed == 3);
        check("packaged link delay floor is -150 ns", floor_ns == -150);
        ready(allowed, 0);
        for (unsigned i = 0; i < 5; i++) next();
        check("packaged loss limit clears fifth loss", !PD.asCapable);
    }
    ready(3, 0);
    check("two exchanges establish asCapable", PD.asCapable);
    for (unsigned i = 0; i < 4; i++) next();
    check("four missing responses retain asCapable", PD.asCapable);
    next();
    check("fifth missing response clears asCapable", !PD.asCapable);
    answer(1000000);
    check("one exchange cannot recover", !PD.asCapable);
    next();
    answer(1000000);
    check("second exchange recovers", PD.asCapable);
    ready(3, 0);
    for (unsigned i = 0; i < 5; i++) { answer(650000000); next(); }
    check("five late responses clear asCapable", !PD.asCapable);
    ready(3, 0);
    for (unsigned i = 0; i < 6; i++) { answer(5000000); next(); }
    check("five millisecond responses remain valid", PD.asCapable);
    ready(3, 0);
    packet(PTP_MT_PDelay_Resp, 2, 1000000);
    packet(PTP_MT_PDelay_Resp, 3, 1000000);
    check("one duplicate exchange retains asCapable", PD.asCapable);
    next();
    packet(PTP_MT_PDelay_Resp, 2, 1000000);
    packet(PTP_MT_PDelay_Resp, 3, 1000000);
    next();
    check("two duplicate exchanges retain asCapable", PD.asCapable && !PD.ceased);
    packet(PTP_MT_PDelay_Resp, 2, 1000000);
    packet(PTP_MT_PDelay_Resp, 3, 1000000);
    next();
    check("third duplicate exchange ceases and clears", PD.ceased && !PD.asCapable);
    ready(3, 0);
    for (unsigned i = 0; i < 5; i++) {
        packet(PTP_MT_PDelay_Resp, 2, 1000000);
        packet(PTP_MT_PDelay_Resp, 2, 1000000);
        next();
    }
    check("identical duplicates clear without cease", !PD.asCapable && !PD.ceased);
    ready(3, 0);
    for (unsigned i = 0; i < 4; i++) {
        packet(PTP_MT_PDelay_Resp, 2, 1000000);
        next();
    }
    check("four missing Follow Ups retain asCapable", PD.asCapable);
    packet(PTP_MT_PDelay_Resp, 2, 1000000);
    next();
    check("fifth missing Follow Up clears asCapable", !PD.asCapable);
    ready(3, 0);
    for (unsigned i = 0; i < 6; i++) { answer(300000000); next(); }
    check("responses after 300 milliseconds remain valid", PD.asCapable);
    for (unsigned i = 0; i < 5; i++) { answer(500000000); next(); }
    check("response at bound stays valid", PD.asCapable);
    for (unsigned i = 0; i < 5; i++) { answer(500000001); next(); }
    check("response beyond bound counts as loss", !PD.asCapable);
    ready(3, 0);
    for (unsigned i = 0; i < 5; i++) {
        answer(1000000);
        packet(PTP_MT_PDelay_Resp, 2, 1000000);
        next();
    }
    check("duplicates after completion preserve loss history", !PD.asCapable);
    start(3, 0);
    uint16_t seq = PD.seq;
    ptp_gptp_pdelay_reset();
    packet(PTP_MT_PDelay_Resp, 2, 1000000);
    packet(PTP_MT_PDelay_Resp, 3, 1000000);
    check("answers between reset and next request are not counted", PD.responses == 0 && !PD.multipleResponders && PD.multipleTotal == 0);
    next();
    check("reset does not restart the sequenceId", PD.seq == (uint16_t)(seq + 1));
    check("first request after reset starts without loss", PD.lostTotal == 0 && PD.otherRun == 0);
    ready(3, 0);
    for (unsigned i = 0; i < 3; i++) {
        packet(PTP_MT_PDelay_Resp, 2, 1000000);
        packet(PTP_MT_PDelay_Resp, 3, 1000000);
        next();
    }
    unsigned before = requests;
    for (unsigned i = 0; i < 300 * 32 - 1; i++) ptp_gptp_pdelay_tick();
    check("cease lasts full 300 seconds", requests == before && PD.ceased);
    ptp_gptp_pdelay_tick();
    check("cease resumes at 300 seconds", requests == before + 1 && !PD.ceased);
    answer(1000000);
    check("cease recovery needs two exchanges", !PD.asCapable);
    next();
    answer(1000000);
    check("cease recovery succeeds after two exchanges", PD.asCapable);
    ready(9, 1);
    for (unsigned i = 0; i < 9; i++) next();
    check("modern profile retains ninth loss", PD.asCapable);
    next();
    check("modern profile clears tenth loss", !PD.asCapable);
    ready(3, 0);
    link_ns = -150;
    for (unsigned i = 0; i < 7; i++) { answer(1000000); next(); }
    check("link delay at the floor retains asCapable", PD.asCapable && PD.meanLinkDelay == -150);
    link_ns = -151;
    for (unsigned i = 0; i < 3; i++) { answer(1000000); next(); }
    check("three exchanges below the floor retain asCapable", PD.asCapable);
    answer(1000000);
    check("fourth exchange below the floor clears asCapable", !PD.asCapable && PD.meanLinkDelay == -151);
    check("exchanges below the floor are still answered", PD.lostResponses == 0 && PD.isMeasuringDelay);
    link_ns = 100;
    for (unsigned i = 0; i < 3; i++) { next(); answer(1000000); }
    check("three exchanges back above the floor do not recover", !PD.asCapable);
    next();
    answer(1000000);
    check("fourth exchange back above the floor recovers", PD.asCapable);
    return failures != 0;
}
