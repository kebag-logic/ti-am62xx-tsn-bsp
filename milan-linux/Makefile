# SPDX-FileCopyrightText: Copyright (c) 2026 Kebag-Logic
# SPDX-License-Identifier: Apache-2.0
#
# The PocketBeagle 2 USB-to-Milan bridge daemons.
#
#   make MILAN_FPGA=<milan-fpga tree at the pinned revision>     # host build
#   make MILAN_FPGA=... CC=aarch64-linux-gnu-gcc \
#        CFLAGS=-I<sysroot>/include LDFLAGS=-L<sysroot>/lib       # cross build
#   make MILAN_FPGA=... check                                     # host tests
#   make MILAN_FPGA=... LA_AVDECC_SRC=... LA_AVDECC_BUILD=... check-compat
#   make MILAN_FPGA=... check-milan-roundtrip                     # at Milan's 2 ms PTO
#   sudo make MILAN_FPGA=... check-xdp                            # AF_XDP steering, as root
#
# milan-mediad links alsa-lib: a cross build needs the target's (a sysroot
# holding alsa/asoundlib.h and libasound.so). check-compat enumerates the
# entity with la_avdecc's controller (tests/milan-compat/README.md).
#
# The Mark II control-plane firmware is compiled from the milan-fpga tree,
# unmodified, with the flags its own gate uses (sw/firmware/ctrl/test/
# ctrl_build.py: C11, -Wall -Wextra -Werror -pedantic), and the units the split
# platform's image links: the portable set (ctrl_build.py PORTABLE, with the
# TSN stack's ADP, ACMP and MAAP), AECP with its adapter, face and saved-state
# owner and its bridge (ctrl_srp_image.py aecp_inputs), and the store. Every
# unit, the firmware's and this directory's, is compiled with the board's shape
# header force-included, as srp_arms.prepared does for an image
# (config/srp_entity_gen.h), and with CTRL_HOST_PLATFORM, the define that
# selects the host platform's row of THE SHAPES (ctrl_loop.h; milan-fpga#983),
# and CTRL_LOOP_MRP_FIRST, the board's traffic order in the loop: SRP's MSRP and
# MVRP records, MRPDU builds and polls before ATDECC's (ctrl_loop.h, MRP FIRST,
# patches/milan-fpga/0016; docs/traffic-priority.md).
# The Linux side is GNU C11, since it needs the system's socket, epoll and
# netlink headers. tools/fetch-milan-fpga.sh fetches the pinned tree
# (milan-fpga.pin); tools/gen-config.sh writes config/ from the board's
# end-station config.
#
# CFG names the entity the daemons are built for: the directory of its
# generated headers and entity.conf. config/ is the PocketBeagle 2 bridge's;
# config/sk-am62b the SK-AM62B-P1's, the same plus its headphone jack's two
# clusters (make CFG=config/sk-am62b O=build/sk). The tests below run on
# config/ unless they say otherwise.

MILAN_FPGA ?= .milan-fpga
CFG ?= config
CC ?= cc
O ?= build
PREFIX ?= /usr
DESTDIR ?=

CTRL := $(MILAN_FPGA)/sw/firmware/ctrl
NVM := $(MILAN_FPGA)/sw/firmware/ctrl_nvm
STACK := $(MILAN_FPGA)/third_party/tsn-c-stack
LWSRP := $(MILAN_FPGA)/third_party/lwSRP
FW_DIRS := mbx host port loop adp maap acmp app aecp srp
# $(CFG) holds the generated headers: the AEM image, the shape, the store's shape
FW_INC := $(addprefix -I$(CTRL)/,$(FW_DIRS)) -I$(STACK)/include -I$(LWSRP)/src/include -I$(LWSRP)/src \
	-I$(NVM) -I$(CFG) -DLWSRP_MILAN=1
SHAPE := -include $(CFG)/srp_entity_gen.h -DCTRL_HOST_PLATFORM -DCTRL_LOOP_MRP_FIRST
FW_SRCS := $(addprefix $(CTRL)/,mbx/mbx.c loop/ctrl_loop.c port/ctrl_pool.c port/ctrl_debug.c port/shlan_port.c) \
	$(STACK)/src/adp.c $(CTRL)/adp/adp_mbx.c $(STACK)/src/maap.c $(CTRL)/maap/maap_mbx.c \
	$(CTRL)/maap/maap_csr.c $(STACK)/src/acmp.c $(addprefix $(CTRL)/,acmp/acmp_mbx.c acmp/acmp_nvm.c \
	app/ctrl_app.c host/mbx_model.c) \
	$(addprefix $(CTRL)/aecp/,aecp.c aecp_commands.c aecp_maps.c aecp_image.c aecp_state.c aecp_mbx.c \
	aecp_nvm.c aecp_face.c) $(CTRL)/app/ctrl_app_aecp.c \
	$(CTRL)/srp/srp_mbx.c $(CTRL)/app/ctrl_app_srp.c \
	$(addprefix $(NVM)/,nvm_klj2.c nvm_store.c)
FW_OBJS := $(addprefix $(O)/fw/,$(notdir $(FW_SRCS:.c=.o)))
# SRP's MRP machines: lwSRP at the pin, its Milan build, with its own flags
# (milan-fpga srp_arms.py LWSRP_SOURCES, twin_fw.py LWSRP_FLAGS)
LWSRP_SRCS := $(addprefix $(LWSRP)/src/,core/mrp_mad.c core/mrp_pdu.c ports/timer.c modules/msrp.c modules/mvrp.c)
LWSRP_OBJS := $(addprefix $(O)/lwsrp/,$(notdir $(LWSRP_SRCS:.c=.o)))
GEN := $(CFG)/srp_entity_gen.h $(CFG)/aecp_entity_gen.h $(CFG)/nvm_shape_gen.h

FW_CFLAGS := -std=c11 -O2 -DNDEBUG -Wall -Wextra -Werror -pedantic $(FW_INC) $(SHAPE)
LWSRP_CFLAGS := -std=c11 -O2 -Wall -Wextra -Wpedantic $(FW_INC) $(SHAPE)
# Linux headers before 6.12 do not name the clock of PTP_SYS_OFFSET_EXTENDED (src/gptp_time.c ask_for_clock)
PTP_CLOCKID := $(shell printf '\043include <linux/ptp_clock.h>\nstruct ptp_sys_offset_extended e = {.clockid = 1};\n' | \
	$(CC) $(CFLAGS) -x c -fsyntax-only - 2>/dev/null || echo -DPTP_CLOCKID_IN_RSV)
OWN_CFLAGS := -std=gnu11 -O2 -Wall -Wextra -Werror -Isrc $(FW_INC) $(SHAPE) $(PTP_CLOCKID) $(CFLAGS)

CTRLD_SRCS := src/identify.c src/identify_button.c src/led.c src/tracing_switch.c src/milan_ctrld.c src/usb_control.c src/softfab.c src/gptp_shm.c src/datapath.c src/shmblk.c src/entity_conf.c \
	src/nvm_file.c src/aecp_far.c src/media.c src/cbs_qdisc.c src/binding_log.c src/crc32.c src/model_update.c src/maap_store.c \
	src/cluster_names.c
CTRLD_OBJS := $(addprefix $(O)/,$(notdir $(CTRLD_SRCS:.c=.o)))
MEDIAD_SRCS := src/milan_mediad.c src/talker.c src/listener.c src/playout.c src/audio_ring.c src/xsk.c src/crf_rx.c src/rxsock.c src/aaf.c src/crf.c src/pace.c src/servo.c src/talker_fifo.c src/cushion.c \
	src/gptp_time.c src/alsa_port.c src/audio_alsa.c src/audio_sim.c src/asrc.c src/jack_in.c src/loopback.c src/datapath.c src/media.c \
	src/shmblk.c src/media_clock.c src/rtc_poll.c src/loop_prof.c src/media_mode.c src/talker_stats.c src/listener_stats.c \
	src/playout_stats.c src/crc32.c src/media_tm.c src/talker_tm.c src/talker_tm_stats.c \
	src/listener_tm.c src/listener_tm_stats.c
MEDIAD_OBJS := $(addprefix $(O)/,$(notdir $(MEDIAD_SRCS:.c=.o)))
DP_SRCS := $(addprefix src/,milan_dp.c media_tm_print.c datapath.c media.c media_mode.c shmblk.c gptp_shm.c usb_missed.c)
DP_OBJS := $(addprefix $(O)/,$(notdir $(DP_SRCS:.c=.o)))

all: $(O)/milan-ctrld $(O)/milan-mediad $(O)/milan-dp $(O)/milan-gptp-watch $(O)/milan-napi $(O)/milan-phyreg \
	$(O)/avb-tm-save

$(CTRL)/mbx/mbx.c:
	@echo "no milan-fpga tree at MILAN_FPGA=$(MILAN_FPGA): run tools/fetch-milan-fpga.sh" >&2; exit 1

$(O)/fw/%.o: $(GEN) | $(CTRL)/mbx/mbx.c
	@mkdir -p $(dir $@)
	$(CC) $(FW_CFLAGS) -c $(filter %/$(notdir $(@:.o=.c)),$(FW_SRCS)) -o $@

$(O)/lwsrp/%.o: $(GEN) | $(CTRL)/mbx/mbx.c
	@mkdir -p $(dir $@)
	$(CC) $(LWSRP_CFLAGS) -c $(filter %/$(notdir $(@:.o=.c)),$(LWSRP_SRCS)) -o $@

$(O)/%.o: src/%.c src/*.h $(GEN) | $(CTRL)/mbx/mbx.c
	@mkdir -p $(dir $@)
	$(CC) $(OWN_CFLAGS) -c $< -o $@

$(O)/milan-ctrld: $(CTRLD_OBJS) $(FW_OBJS) $(LWSRP_OBJS)
	$(CC) $(LDFLAGS) -o $@ $^ -lpthread -lrt

# the loops' threads with AVB_LOOP_STATS's counts: talker.c and listener.c again (loop_prof.h prof_stats), and the
# playouts' writer thread with its copy's (prof_copy): playout.c again
$(O)/talker_stats.o: src/talker.c
$(O)/listener_stats.o: src/listener.c
$(O)/playout_stats.o: src/playout.c
# the media threads with the media telemetry, and those with the loops' counts too (media_tm.h)
$(O)/talker_tm.o $(O)/talker_tm_stats.o: src/talker.c
$(O)/listener_tm.o $(O)/listener_tm_stats.o: src/listener.c

# on arm64, the sample decode must be vectorized in the object linked here
$(O)/aaf.checked: $(O)/aaf.o scripts/check-decode-vector.sh
	scripts/check-decode-vector.sh "$(CC)" $<
	@touch $@

$(O)/milan-mediad: $(MEDIAD_OBJS) | $(O)/aaf.checked
	$(CC) $(LDFLAGS) -o $@ $^ -lasound -lpthread -lm -lrt

$(O)/milan-dp: $(DP_OBJS)
	$(CC) $(LDFLAGS) -o $@ $^ -lrt

# which kernel thread serves each queue (avb-irq.sh pins them): stands alone
$(O)/milan-napi: src/napi_list.c
	@mkdir -p $(O)
	$(CC) -std=gnu11 -O2 -Wall -Wextra -Werror $(CFLAGS) $(LDFLAGS) -o $@ $<

# the PHY's registers (avb-link.sh reads the link policy with it): stands alone
$(O)/milan-phyreg: src/phy_reg.c
	@mkdir -p $(O)
	$(CC) -std=gnu11 -O2 -Wall -Wextra -Werror $(CFLAGS) $(LDFLAGS) -o $@ $<

# its reads against a modelled PHY, phylib's accesses coming between the steps
$(O)/test_phy_reg: tests/test_phy_reg.c src/phy_reg.c
	@mkdir -p $(O)
	$(CC) -std=gnu11 -O2 -Wall -Wextra -Werror -o $@ tests/test_phy_reg.c

check-phyreg: $(O)/test_phy_reg
	$(O)/test_phy_reg

# the cluster names milan-ctrld leaves for the USB gadget (docs/usb-names.md)
$(O)/test_cluster_names: tests/test_cluster_names.c src/cluster_names.c src/cluster_names.h
	@mkdir -p $(O)
	$(CC) -std=gnu11 -O2 -Wall -Wextra -Werror -Isrc -Wl,--wrap=clock_gettime -o $@ tests/test_cluster_names.c src/cluster_names.c -lpthread

check-cluster-names: $(O)/test_cluster_names
	$(O)/test_cluster_names
check-programs: check-cluster-names

# the gPTP judge stands alone: it needs neither the firmware nor the daemons
$(O)/milan-gptp-watch: src/gptp_watch.c
	@mkdir -p $(O)
	$(CC) $(OWN_CFLAGS) $(LDFLAGS) -o $@ $<

# config/ and config/sk-am62b are what each board's end-station config
# generates at the pinned milan-fpga (tools/gen-config.sh); the generators need
# the tree's protocol-processor and gptp-processor (tools/fetch-milan-fpga.sh
# --with-submodules)
check-config:
	tools/gen-config.sh --check $(MILAN_FPGA)
	tools/gen-config.sh --check $(MILAN_FPGA) config/sk-am62b/endstation_sk_am62b_bridge.yaml

# the entity as a la_avdecc 4.3.x controller sees it: a source tree and its
# CMake build of la_avdecc_controller_static (tests/milan-compat/build.sh)
check-compat: all
	tests/milan-compat/build.sh $(LA_AVDECC_SRC) $(LA_AVDECC_BUILD) $(O)/milan-compat
	tests/milan-compat/run-netns-compat.sh $(O) $(O)/milan-compat config/entity.conf 15
	tests/milan-compat/run-netns-compat.sh $(O) $(O)/milan-compat config/entity.conf 15 streams

# the round trip at Milan's 2 ms PTO and 0.5 ms playout queues, as the boards
# run it, through a looping peer with its own 20 ms delay
# (tests/run-netns-roundtrip.sh). A playout stall longer than its 0.5 ms queue
# fails it, and a host without real-time scheduling has such stalls, so it is
# not in check: a run whose failures all follow a playout's underrun (an
# input's lost frames on A, the peer's playout check on B) is the host's
check-milan-roundtrip: all
	tests/run-netns-roundtrip.sh $(O) 10 milan

# Scope diagnostic evidence to the lifetime of the qualification processes.
check check-programs check-control check-streams check-timing check-journal check-process-exit check-wallclock: export AVB_DIAGNOSTICS = 1
# The plain media threads, a release's own, whatever the caller has set; the runs below with AVB_MEDIA_TELEMETRY=1 have the
# builds that measure themselves (src/media_tm.h).
check check-programs check-control check-streams check-timing: export AVB_MEDIA_TELEMETRY = 0

# make check in its four parts, which CI runs side by side (tools/local-ci.sh). A new test goes into one of them:
# check-programs has the test programs, each by a line "check-programs: check-NAME" beside its rule
.PHONY: check-programs
check: check-programs
	$(MAKE) check-control
	$(MAKE) check-streams
	$(MAKE) check-timing

check-programs: all check-playout-sampling check-backpressure check-phyreg check-journal check-config check-identify check-identify2 check-identify-integration $(O)/test_media $(O)/test_gptp $(O)/test_clock $(O)/test_xsk $(O)/test_pace $(O)/test_usb_missed $(O)/test_talker_fifo $(O)/test_cushion $(O)/test_rtc_poll_order $(O)/test_binding_log \
		$(O)/test_audio_sim $(O)/test_audio_alsa $(O)/rxfail.so $(O)/slowsync.so \
		$(O)/exitcheck.so $(O)/test_softfab_order $(O)/test_loop_order $(O)/test_loop_order_plant
	$(O)/test_loop_order
	@if $(O)/test_loop_order_plant; then echo "test_loop_order: the plant passed: the test does not see THE TIERS' order" >&2; \
		exit 1; else echo "test_loop_order: the plant (THE TIERS' order) fails it, as it must"; fi
	$(O)/test_media
	$(O)/test_gptp
	$(O)/test_clock
	$(O)/test_xsk
	$(O)/test_pace
	$(O)/test_usb_missed
	$(O)/test_talker_fifo
	$(O)/test_cushion
	$(O)/test_rtc_poll_order
	$(O)/test_binding_log
	$(O)/test_audio_sim
	$(O)/test_audio_alsa
	tests/test_loop_mark.sh
	python3 -I tests/test_licence.py
	python3 -I tests/test_jack_counts.py
	python3 -I tests/test_talker_wait.py
	python3 -I tests/test_check_order.py MILAN_FPGA=$(MILAN_FPGA)
# the daemons on links of their own, each script in a private network namespace: what a controller and the bridges see
# (check-control), and the streams (check-streams)
DAEMON_TESTS := all $(O)/rxfail.so $(O)/slowsync.so $(O)/exitcheck.so $(O)/test_softfab_order $(O)/syslogcap.so \
	$(O)/milan-mediad-fake-start $(O)/playout-pitch-reader
.PHONY: check-control check-streams daemon-tests
# only builds what these two and check-timing run: on many CPUs, before those take a few quiet ones
daemon-tests: $(DAEMON_TESTS)
check-control: $(DAEMON_TESTS)
	tests/run-netns.sh $(O)/milan-ctrld $(O)/milan-dp config/entity.conf
	tests/run-netns-aecp.sh $(O)/milan-ctrld $(O)/milan-dp config/entity.conf
	$(MAKE) check-adp-ready
# a new entity model beside the previous one's journal: defaults, saved, the old file untouched,
# and the previous image's milan-ctrld falling back onto what this one leaves
	tests/run-netns-model-change.sh $(O)/milan-ctrld config/entity.conf $(PREVIOUS)/build/milan-ctrld \
		$(PREVIOUS)/config/entity.conf
	tests/run-netns-entity-strings.sh $(O)/milan-ctrld config/entity.conf
	tests/run-netns-srp.sh $(O)/milan-ctrld $(O)/milan-dp config/entity.conf
	tests/run-netns-srp-unbound.sh $(O)/milan-ctrld $(O)/milan-dp config/entity.conf
	tests/run-netns-srp-redeclare.sh $(O)/milan-ctrld $(O)/milan-dp config/entity.conf
	tests/run-netns-maap-reprobe.sh $(O)/milan-ctrld $(O)/milan-dp config/entity.conf
	rm -rf $(O)/maap-persistence
	sh tests/in-netns.sh python3 -I tests/maap-persistence.py $(O)/milan-ctrld config/entity.conf $(O)/maap-persistence
	tests/run-netns-srp-leaveall.sh $(O)/milan-ctrld $(O)/milan-dp config/entity.conf
	tests/run-netns-acmp-bind-probe.sh $(O)/milan-ctrld config/entity.conf
	tests/run-netns-shaper.sh $(O)/milan-ctrld $(O)/milan-dp config/entity.conf
	tests/run-netns-rate-readmit.sh $(O)/milan-ctrld $(O)/milan-dp config/entity.conf
	tests/run-netns-nvm.sh $(O)
	tests/run-netns-nvm-slow.sh $(O)
	tests/run-netns-cluster-names.sh $(O)
	tests/run-netns-acmp-stall.sh $(O)
	tests/run-netns-maap-stall.sh $(O)
	tests/run-netns-aecp-storm.sh $(O)/milan-ctrld config/entity.conf
	tests/run-netns-aecp-mrp-storm.sh $(O)/milan-ctrld $(O)/milan-dp config/entity.conf
	tests/run-netns-inventory.sh $(O)
	$(MAKE) check-sk

check-streams: $(DAEMON_TESTS)
	tests/run-netns-talker-return.sh $(O) config/entity.conf
	tests/run-netns-medialock.sh $(O) config/entity.conf
	tests/run-netns-rxfail.sh $(O) config/entity.conf
	tests/run-netns-loops-refused.sh $(O)
	tests/run-netns-loops-stop.sh $(O)
	tests/run-netns-media-mode.sh $(O)
	$(MAKE) check-media-tm-live
	tests/run-netns-xsk-fault.sh $(O)
	tests/run-netns-softfab.sh $(O)/test_softfab_order

# last, the scripts the host may refuse (exit 3, tests/host_ready.py), together:
# a refusal stops make, so it hides no script that needs no host check
# (tests/test_check_order.py)
.PHONY: check-timing
# the listener's threads of check-loop-syscalls with LOOP_STATS: they read back a record of every slow pass, and on a
# host that wakes threads late the slow passes outnumber the ring (PROF_STATS_RING)
SLOW_RECORDS := $(O)/test_loop_stats_2 $(O)/test_loop_tm_stats_2
check-timing daemon-tests: $(SLOW_RECORDS)
# The scripts of one test are a dozen threads and programs, and each daemon thread has work every 125 us
check-timing: $(DAEMON_TESTS)
	python3 -I tests/host_ready.py timing --cpus 8
	python3 -I tests/host_ready.py slow-records
	$(O)/test_loop_stats_2
	$(O)/test_loop_tm_stats_2
	$(MAKE) CFG=config/sk-am62b O=$(O)/sk all
	tests/test_record_bracket.sh
	tests/run-netns-nvm-board.sh $(O)
	tests/run-netns-clock.sh $(O)
	AVB_DIAGNOSTICS=0 AVB_MEDIA_TELEMETRY=1 tests/run-netns-clock.sh $(O)
	tests/run-netns-media-tm-listener.sh $(O)
	tests/run-netns-counters.sh $(O) config/entity.conf
	tests/run-netns-talker-stop.sh $(O)
	AVB_DIAGNOSTICS=0 AVB_MEDIA_TELEMETRY=1 tests/run-netns-talker-stop.sh $(O)
	tests/run-netns-talker-ring.sh $(O)
	tests/run-netns-loops-fallback.sh $(O)
	tests/run-netns-tu.sh $(O)
	tests/run-netns-talker.sh $(O)
	AVB_DIAGNOSTICS=0 AVB_MEDIA_TELEMETRY=1 tests/run-netns-talker.sh $(O)
	tests/run-netns-4x4.sh $(O)
	tests/run-netns-roundtrip.sh $(O)
	tests/run-netns-maps.sh $(O)
	tests/run-netns-loop.sh $(O)
	tests/run-netns-loop.sh $(O) 10 restart
	tests/run-netns-listener.sh $(O)
	tests/run-netns-loopback-map.sh $(O) pb2
	tests/run-netns-loopback-map.sh $(O) pb2-mic
	tests/run-netns-loopback-map.sh $(O) pb2 2 race
	$(MAKE) check-sk-host

$(O)/test_gptp: tests/test_gptp.c src/gptp_time.c src/gptp_shm.c src/gptp_time.h src/gptp_shm.h
	@mkdir -p $(O)
	$(CC) $(OWN_CFLAGS) -Wl,--wrap=ioctl -o $@ tests/test_gptp.c src/gptp_time.c src/gptp_shm.c -lpthread -lrt

# the PHC's measurement built with today's Linux headers and with those before 6.12, by the rules of a normal build:
# from nothing each time, since no object depends on the headers, and with the made header ahead of any in CFLAGS
.PHONY: check-gptp-headers
check-gptp-headers:
	rm -rf $(O)/gptp-old $(O)/gptp-new
	tests/old-ptp-header.sh "$(CC)" $(O)/ptp-headers
	$(MAKE) O=$(O)/gptp-old CFLAGS="-I$(abspath $(O))/ptp-headers/old $(CFLAGS)" $(O)/gptp-old/test_gptp
	$(O)/gptp-old/test_gptp
	$(MAKE) O=$(O)/gptp-new CFLAGS="-I$(abspath $(O))/ptp-headers/new $(CFLAGS)" $(O)/gptp-new/test_gptp
	$(O)/gptp-new/test_gptp

$(O)/test_xsk: tests/test_xsk.c src/xsk.c src/xsk.h
	@mkdir -p $(O)
	$(CC) $(OWN_CFLAGS) -o $@ tests/test_xsk.c

$(O)/test_pace: tests/test_pace.c src/pace.c src/pace.h
	@mkdir -p $(O)
	$(CC) $(OWN_CFLAGS) -o $@ tests/test_pace.c

$(O)/test_usb_missed: tests/test_usb_missed.c src/usb_missed.c src/usb_missed.h
	@mkdir -p $(O)
	$(CC) $(OWN_CFLAGS) -o $@ tests/test_usb_missed.c src/usb_missed.c

$(O)/test_talker_fifo: tests/test_talker_fifo.c src/talker_fifo.c src/talker_fifo.h
	@mkdir -p $(O)
	$(CC) $(OWN_CFLAGS) -o $@ tests/test_talker_fifo.c src/talker_fifo.c

# the AF_XDP steering program run by the kernel: needs root (tests/run-netns-xdp.sh)
$(O)/test_xdp_steer: tests/test_xdp_steer.c src/xsk.c src/xsk.h
	@mkdir -p $(O)
	$(CC) $(OWN_CFLAGS) -o $@ tests/test_xdp_steer.c

check-xdp: $(O)/test_xdp_steer
	tests/run-netns-xdp.sh $(O)/test_xdp_steer

$(O)/test_binding_log: config/nvm_shape_gen.h tests/test_binding_log.c src/binding_log.c src/binding_log.h src/crc32.c src/crc32.h
	@mkdir -p $(O)
	$(CC) $(OWN_CFLAGS) -o $@ tests/test_binding_log.c src/binding_log.c src/crc32.c -lpthread

$(O)/test_rtc_poll_order: tests/test_rtc_poll_order.c src/rtc_poll.c src/rtc_poll.h src/xsk.c src/xsk.h \
		src/loop_prof.c src/loop_prof.h src/crc32.c
	@mkdir -p $(O)
	$(CC) $(OWN_CFLAGS) -o $@ tests/test_rtc_poll_order.c src/rtc_poll.c src/xsk.c src/loop_prof.c src/crc32.c

# milan-mediad -Z's host-testable parts (loop.h): the USB ring, the socket mode's map, the work statistics
LOOPS_SRCS := src/audio_ring.c src/rtc_poll.c src/xsk.c src/gptp_time.c src/gptp_shm.c src/loop_prof.c src/crc32.c
$(O)/test_loops: tests/test_loops.c $(LOOPS_SRCS) src/audio_ring.h src/loop.h src/rtc_poll.h src/xsk.h src/gptp_time.h \
	src/loop_prof.h
	@mkdir -p $(O)
	$(CC) $(OWN_CFLAGS) -o $@ tests/test_loops.c $(LOOPS_SRCS) -lpthread -lrt
check-programs: check-loops
.PHONY: check-loops
check-loops: $(O)/test_loops
	$(O)/test_loops

# milan-dp prints a whole page or none: a block it cannot read is named, exit status 1
$(O)/test_milan_dp: tests/test_milan_dp.c src/datapath.c src/datapath.h src/media.c src/media.h src/shmblk.c src/shmblk.h
	@mkdir -p $(O)
	$(CC) $(OWN_CFLAGS) -o $@ tests/test_milan_dp.c src/datapath.c src/media.c src/shmblk.c -lpthread
check-programs: check-milan-dp
.PHONY: check-milan-dp
check-milan-dp: $(O)/test_milan_dp $(O)/milan-dp
	sh tests/in-netns.sh $(O)/test_milan_dp $(O)/milan-dp

# how milan-mediad says the mode it runs in, the loops or their fallback (media_mode.h)
$(O)/test_media_mode: tests/test_media_mode.c src/media_mode.c src/media_mode.h src/media.h
	@mkdir -p $(O)
	$(CC) $(OWN_CFLAGS) -o $@ tests/test_media_mode.c src/media_mode.c
check-programs: check-media-mode
.PHONY: check-media-mode
check-media-mode: $(O)/test_media_mode
	$(O)/test_media_mode

# milan-mediad -Z killed: the next start puts back what it changed (rtc_poll.h RTC_POLL_UNDO_FILE)
$(O)/test_loops_undo: tests/test_loops_undo.c src/rtc_poll.c src/rtc_poll.h src/loop.h src/xsk.c src/loop_prof.c \
		src/crc32.c
	@mkdir -p $(O)
	$(CC) $(OWN_CFLAGS) -o $@ tests/test_loops_undo.c src/xsk.c src/loop_prof.c src/crc32.c -lpthread
check-programs: check-loops-undo
.PHONY: check-loops-undo
check-loops-undo: $(O)/test_loops_undo
	$(O)/test_loops_undo

# milan-mediad -Z on a veth in a user namespace (tests/run-netns-loops-fallback.sh): rtc_poll.c but the driver's part
# of the start, the netdev family's answers from a file (tests/rtc_poll_fake_start.c)
$(O)/milan-mediad-fake-start: $(filter-out $(O)/rtc_poll.o,$(MEDIAD_OBJS)) tests/rtc_poll_fake_start.c \
		tests/fake_netdev.h src/rtc_poll.c src/rtc_poll.h | $(O)/aaf.checked
	$(CC) $(OWN_CFLAGS) $(LDFLAGS) -o $@ $(filter %.o,$^) tests/rtc_poll_fake_start.c \
		-Wl,--wrap=xsk_set_busy,--wrap=pthread_attr_setinheritsched,--wrap=talker_start,--wrap=listener_start \
		-Wl,--wrap=pthread_create,--wrap=pthread_join,--wrap=sched_setaffinity \
		-lasound -lpthread -lm -lrt

# milan-mediad -Z: the check of the talker's fallback NAPI thread, on a fake netdev family (rtc_poll.c fallback_check)
$(O)/test_loops_fallback: tests/test_loops_fallback.c tests/fake_netdev.h src/rtc_poll.c src/rtc_poll.h src/loop.h \
		src/xsk.c src/loop_prof.c src/loop_prof.h src/crc32.c
	@mkdir -p $(O)
	$(CC) $(OWN_CFLAGS) -o $@ tests/test_loops_fallback.c src/xsk.c src/loop_prof.c src/crc32.c -lpthread
check-programs: check-loops-fallback
.PHONY: check-loops-fallback
check-loops-fallback: $(O)/test_loops_fallback
	$(O)/test_loops_fallback

# milan-mediad -Z: each loop's 10 s lines (rtc_poll.c prof_log), with and without its stats (AVB_LOOP_STATS); the loop's
# passes put around housekeeping's requests by a wrapper of prof_bank_request, and while it waits at the stop by one of
# clock_nanosleep; a line refused by wrappers of prof_file_text and prof_file_line; the run id's random bits refused by
# one of getrandom
$(O)/test_prof_log: tests/test_prof_log.c src/rtc_poll.c src/rtc_poll.h src/loop.h src/xsk.c src/loop_prof.c \
		src/loop_prof.h src/crc32.c
	@mkdir -p $(O)
	$(CC) $(OWN_CFLAGS) -o $@ tests/test_prof_log.c src/xsk.c src/loop_prof.c src/crc32.c -lpthread \
		-Wl,--wrap=prof_bank_request -Wl,--wrap=clock_nanosleep -Wl,--wrap=prof_file_text -Wl,--wrap=prof_file_line \
		-Wl,--wrap=getrandom
check-programs: check-prof-log
.PHONY: check-prof-log
check-prof-log: $(O)/test_prof_log
	$(O)/test_prof_log
	$(O)/test_prof_log norun

# a whole run through that logger, read whole by the gate's reader (../validation/pb2-tsn/margin-gate.py), and refused
# without its last bank, cut short or without its end line
check-programs: check-prof-log-run
.PHONY: check-prof-log-run
check-prof-log-run: $(O)/test_prof_log
	$(O)/test_prof_log run $(O)/prof-log-run.log
	python3 ../validation/pb2-tsn/test-margin-gate.py $(O)/prof-log-run.log

# the banks' handoff as an ARMv8.3 core orders it (tests/loop-prof-asm.sh)
.PHONY: check-loop-prof-asm
check-loop-prof-asm:
	tests/loop-prof-asm.sh $(O)/loop-prof-asm
check-programs: check-loop-prof-asm

# the pitch writer's thread takes no signal (alsa_port.c)
$(O)/test_alsa_pitch: tests/test_alsa_pitch.c src/alsa_port.c src/alsa_port.h
	@mkdir -p $(O)
	$(CC) $(OWN_CFLAGS) -o $@ tests/test_alsa_pitch.c -lasound -lpthread
check-programs: check-alsa-pitch
.PHONY: check-alsa-pitch
check-alsa-pitch: $(O)/test_alsa_pitch
	$(O)/test_alsa_pitch

# milan-mediad -Z's per-pass record (loop_prof.h): the counts, the ring between two threads, the log line
$(O)/test_loop_prof: tests/test_loop_prof.c src/loop_prof.c src/loop_prof.h src/loop_prefetch.h
	@mkdir -p $(O)
	$(CC) $(OWN_CFLAGS) -DPROF_PUBLISH=publish_seen -o $@ tests/test_loop_prof.c src/loop_prof.c -lpthread
check-programs: check-loop-prof
.PHONY: check-loop-prof
check-loop-prof: $(O)/test_loop_prof
	$(O)/test_loop_prof

# the media telemetry's rings (media_tm_thread.h) between a media thread's side and the main thread's; and with
# ThreadSanitizer, which does not know the fence that only a reader a ring's length late needs
MEDIA_TM_SRCS := src/media_tm.c src/media_clock.c src/shmblk.c src/media.c
# both tests include src/media_tm.c
$(O)/test_media_tm: tests/test_media_tm.c $(MEDIA_TM_SRCS) src/*.h
	@mkdir -p $(O)
	$(CC) $(OWN_CFLAGS) -o $@ tests/test_media_tm.c $(filter-out src/media_tm.c,$(MEDIA_TM_SRCS)) -lpthread -lm -lrt
# milan-dp -t on that block, plain and under the sanitizers. Both are built from the sources alone: this check needs no
# milan-fpga tree
$(O)/fixture-blocks: telemetry/tests/fixture_blocks.c src/shmblk.c src/*.h $(GEN)
	@mkdir -p $(O)
	$(CC) $(OWN_CFLAGS) -o $@ telemetry/tests/fixture_blocks.c src/shmblk.c -lrt
$(O)/milan-dp-plain $(O)/milan-dp-sanitized: $(DP_SRCS) src/*.h $(GEN)
	@mkdir -p $(O)
	$(CC) $(OWN_CFLAGS) $(DP_CHECK_CFLAGS) -o $@ $(DP_SRCS) -lrt
$(O)/milan-dp-sanitized: DP_CHECK_CFLAGS := -g -fsanitize=address,undefined -fno-sanitize-recover=undefined
check-programs: check-media-tm
.PHONY: check-media-tm
check-media-tm: $(O)/test_media_tm $(O)/fixture-blocks $(O)/milan-dp-plain $(O)/milan-dp-sanitized
	$(O)/test_media_tm
	python3 -I tests/test_milan_dp_timing.py $(O)/fixture-blocks $(O)/milan-dp-plain $(O)/milan-dp-sanitized
# and the daemons themselves, on a veth pair: what a run leaves in the block, in milan-dp -t and on the telemetry page.
# CI runs it too (part_media of tools/local-ci.sh)
.PHONY: check-media-tm-live
check-media-tm-live: $(O)/milan-ctrld $(O)/milan-mediad $(O)/milan-dp
	$(MAKE) -C telemetry O=$(abspath $(O))/telemetry $(abspath $(O))/telemetry/milan-telemetryd-test
	tests/run-netns-media-tm.sh $(O)
$(O)/test_tm_ring $(O)/test_tm_ring_tsan: tests/test_tm_ring.c $(MEDIA_TM_SRCS) src/media_tm.h src/media_tm_thread.h \
		src/media_tm_roll.h src/media.h src/shmblk.h src/loop_prof.h
	@mkdir -p $(O)
	$(CC) $(OWN_CFLAGS) $(if $(findstring _tsan,$@),-fsanitize=thread -Wno-tsan) -o $@ tests/test_tm_ring.c \
		$(filter-out src/media_tm.c,$(MEDIA_TM_SRCS)) -lpthread -lm -lrt
check-programs: check-tm-ring
.PHONY: check-tm-ring
check-tm-ring: $(O)/test_tm_ring $(O)/test_tm_ring_tsan
	$(O)/test_tm_ring
	$(O)/test_tm_ring_tsan

# and what a record costs its thread, in instructions
$(O)/test_tm_writer: tests/test_tm_writer.c src/media_tm_thread.h
	@mkdir -p $(O)
	$(CC) $(OWN_CFLAGS) -o $@ $<
check-programs: check-tm-writer
.PHONY: check-tm-writer
check-tm-writer: $(O)/test_tm_writer
	$(O)/test_tm_writer

# avb-tm-save: the rings to a file when a fault comes. Its test includes the program, for a clock and a card of its own
TM_SAVE_SRCS := src/avb_tm_save.c src/tm_save_copy.c src/tm_save_watch.c src/tm_save_file.c src/crc32.c src/shmblk.c \
	src/media.c src/gptp_shm.c src/usb_missed.c
$(O)/avb-tm-save: $(TM_SAVE_SRCS) src/*.h
	@mkdir -p $(O)
	$(CC) $(OWN_CFLAGS) -o $@ $(TM_SAVE_SRCS) -lrt
$(O)/test_tm_save: tests/test_tm_save.c $(TM_SAVE_SRCS) src/*.h
	@mkdir -p $(O)
	$(CC) $(OWN_CFLAGS) -o $@ $< $(filter-out src/avb_tm_save.c src/tm_save_copy.c src/tm_save_file.c,$(TM_SAVE_SRCS)) -lrt
check-programs: check-tm-save
.PHONY: check-tm-save
check-tm-save: $(O)/test_tm_save $(O)/avb-tm-save
	$(O)/test_tm_save

# milan-mediad -Z's loops make no system call but their socket's (loop.h): the real threads under a seccomp filter,
# 1 the talker, 2 the listener with the CRF input inline
LOOP_SYSCALLS_SRCS := $(addprefix src/,aaf.c crf.c pace.c servo.c media_clock.c media.c datapath.c shmblk.c gptp_time.c \
	gptp_shm.c loop_prof.c)
LOOP_SYSCALLS_SRCS_1 := $(addprefix src/,talker_fifo.c audio_ring.c audio_alsa.c alsa_port.c)
LOOP_SYSCALLS_SRCS_2 := $(addprefix src/,playout.c crf_rx.c loopback.c)
LOOP_SYSCALLS_LIBS_1 := -lasound
$(O)/test_loop_syscalls_%: tests/test_loop_syscalls.c tests/syscall_trap.h src/talker.c src/listener.c \
		$(LOOP_SYSCALLS_SRCS) $(LOOP_SYSCALLS_SRCS_1) $(LOOP_SYSCALLS_SRCS_2) src/*.h
	@mkdir -p $(O)
	$(CC) $(OWN_CFLAGS) -DLOOP=$* -ffunction-sections -fdata-sections -Wl,--gc-sections -o $@ $< $(LOOP_SYSCALLS_SRCS) \
		$(LOOP_SYSCALLS_SRCS_$*) $(LOOP_SYSCALLS_LIBS_$*) -lpthread -lm -lrt
# the same threads with LOOP_STATS (talker_stats.c, listener_stats.c): the lines a prefetch left out, counted
$(O)/test_loop_stats_%: tests/test_loop_syscalls.c tests/syscall_trap.h src/talker.c src/listener.c \
		$(LOOP_SYSCALLS_SRCS) $(LOOP_SYSCALLS_SRCS_1) $(LOOP_SYSCALLS_SRCS_2) src/*.h
	@mkdir -p $(O)
	$(CC) $(OWN_CFLAGS) -DLOOP=$* -DLOOP_STATS=1 -ffunction-sections -fdata-sections -Wl,--gc-sections -o $@ $< \
		$(LOOP_SYSCALLS_SRCS) $(LOOP_SYSCALLS_SRCS_$*) $(LOOP_SYSCALLS_LIBS_$*) -lpthread -lm -lrt
# and with MEDIA_TM (talker_tm.c, listener_tm.c), without and with LOOP_STATS: the media telemetry
$(O)/test_loop_tm_1 $(O)/test_loop_tm_2 $(O)/test_loop_tm_stats_1 $(O)/test_loop_tm_stats_2: tests/test_loop_syscalls.c \
		tests/syscall_trap.h src/talker.c src/listener.c src/media_tm.c $(LOOP_SYSCALLS_SRCS) \
		$(LOOP_SYSCALLS_SRCS_1) $(LOOP_SYSCALLS_SRCS_2) src/*.h
	@mkdir -p $(O)
	$(CC) $(OWN_CFLAGS) -DLOOP=$(lastword $(subst _, ,$@)) -DMEDIA_TM=1 $(if $(findstring stats,$@),-DLOOP_STATS=1) \
		-ffunction-sections -fdata-sections -Wl,--gc-sections -o $@ $< $(LOOP_SYSCALLS_SRCS) src/media_tm.c \
		$(LOOP_SYSCALLS_SRCS_$(lastword $(subst _, ,$@))) $(LOOP_SYSCALLS_LIBS_$(lastword $(subst _, ,$@))) \
		-lpthread -lm -lrt
check-programs: check-loop-syscalls
.PHONY: check-loop-syscalls
check-loop-syscalls: $(O)/test_loop_syscalls_1 $(O)/test_loop_syscalls_2 $(O)/test_loop_stats_1 \
		$(O)/test_loop_tm_1 $(O)/test_loop_tm_2 $(O)/test_loop_tm_stats_1
	$(O)/test_loop_syscalls_1
	$(O)/test_loop_syscalls_2
	$(O)/test_loop_stats_1
	$(O)/test_loop_tm_1
	$(O)/test_loop_tm_2
	$(O)/test_loop_tm_stats_1

# milan-mediad -Z's prefetch in the loops' spin (loop_prefetch.h): which lines for which pass
$(O)/test_loop_prefetch: tests/test_loop_prefetch.c src/loop_prefetch.h src/xsk.c src/xsk.h src/audio_ring.c \
		src/audio_ring.h src/playout.c src/playout.h
	@mkdir -p $(O)
	$(CC) $(OWN_CFLAGS) -ffunction-sections -fdata-sections -Wl,--gc-sections -o $@ tests/test_loop_prefetch.c \
		src/audio_ring.c src/playout.c src/media.c src/media_clock.c src/shmblk.c src/servo.c -lpthread -lm
check-programs: check-loop-prefetch
.PHONY: check-loop-prefetch
check-loop-prefetch: $(O)/test_loop_prefetch
	$(O)/test_loop_prefetch

$(O)/test_cushion: tests/test_cushion.c src/cushion.c src/cushion.h src/servo.c src/servo.h src/talker_fifo.c src/talker_fifo.h
	@mkdir -p $(O)
	$(CC) $(OWN_CFLAGS) -o $@ tests/test_cushion.c src/cushion.c src/servo.c src/talker_fifo.c -lm

# the SK-AM62B-P1's headphone jack (config/sk-am62b): its model built into
# $(O)/sk, its cluster names, maps and drift on two bridges (run-netns-jack.sh),
# and its microphone mapped into a stream, a crystal fast and slow
# (run-netns-jack-in.sh). The codec registering after milan-mediad, as on the
# board: the streams run without it and the jack is attached when it appears,
# with a map that survived a reboot (run-netns-jack-late.sh, both orders), and
# the microphone's capture the same way (run-netns-jack-in.sh JAPPEAR). Their
# drift is timed against the host clock, so check
# runs them last, from the end of its recipe, with no other test beside them.
# The stream-port loopback on this model too, with and without the microphone:
# its clusters stay each port's last two (run-netns-loopback-map.sh).
# The image these models replace (models 0x024B4C4250420204 and
# 0x024B4C534B000104, four stream ports each way, before one stream port per
# direction changed them), whose
# milan-ctrld the model-change tests start after this one, as a fallback to
# the other slot would: this directory at PREVIOUS_REV, from this clone's
# history, built with the same milan-fpga tree, which its pin and patches
# must match (checked). PREVIOUS_DROPPED names the patches dropped since,
# each gone from this directory and used by none of PREVIOUS_REV's sources.
# PREVIOUS_ADDED names the patches added since, each absent at PREVIOUS_REV:
# they change no interface PREVIOUS_REV's sources use. 0025 changes only how
# long a withdrawn Talker waits before a changed destination; 0026 adds the
# builder's one-port layout, which PREVIOUS_REV's configurations do not select;
# 0027 only tests; 0028 only when the AECP core's IDENTIFY deadline reads the
# clock; 0029 only when its waits count as over.
PREVIOUS_REV ?= bd78b147d9394ca48b24c1a6343acc250d7cb473
PREVIOUS_DROPPED :=
PREVIOUS_ADDED := 0025-srp-redeclare-hold-off-margin.patch 0026-builder-single-stream-port.patch \
	0027-aecp-tests-one-stream-port.patch 0028-aecp-identify-clock.patch \
	0029-aecp-waits-end-for-good.patch
PREVIOUS := $(O)/previous-$(PREVIOUS_REV)
$(PREVIOUS)/config/entity.conf:
	@git cat-file -e $(PREVIOUS_REV)^{commit} || \
		{ echo "PREVIOUS_REV $(PREVIOUS_REV) is not in this clone's history: fetch it" >&2; exit 1; }
	@git diff --quiet $(PREVIOUS_REV) -- milan-fpga.pin patches/milan-fpga \
		$(patsubst %,':!patches/milan-fpga/%',$(PREVIOUS_DROPPED) $(PREVIOUS_ADDED)) || \
		{ echo "the milan-fpga pin or patches differ from PREVIOUS_REV's" >&2; exit 1; }
	@for p in $(PREVIOUS_DROPPED); do \
		test ! -e patches/milan-fpga/$$p && git cat-file -e $(PREVIOUS_REV):milan-linux/patches/milan-fpga/$$p || \
		{ echo "PREVIOUS_DROPPED: $$p is not a patch dropped since PREVIOUS_REV" >&2; exit 1; }; \
	done
	@for p in $(PREVIOUS_ADDED); do \
		test -e patches/milan-fpga/$$p && ! git cat-file -e $(PREVIOUS_REV):milan-linux/patches/milan-fpga/$$p 2>/dev/null || \
		{ echo "PREVIOUS_ADDED: $$p is not a patch added since PREVIOUS_REV" >&2; exit 1; }; \
	done
	mkdir -p $(PREVIOUS)
	git -C "$$(git rev-parse --show-toplevel)" archive $(PREVIOUS_REV):milan-linux | tar -x -C $(PREVIOUS)
	test -f $@
$(PREVIOUS)/build/milan-ctrld: $(PREVIOUS)/config/entity.conf
	$(MAKE) -C $(PREVIOUS) MILAN_FPGA=$(abspath $(MILAN_FPGA)) O=build build/milan-ctrld
$(PREVIOUS)/build/sk/milan-ctrld: $(PREVIOUS)/config/entity.conf
	$(MAKE) -C $(PREVIOUS) MILAN_FPGA=$(abspath $(MILAN_FPGA)) CFG=config/sk-am62b O=build/sk build/sk/milan-ctrld
check-control daemon-tests: $(PREVIOUS)/build/milan-ctrld

# the SK-AM62B-P1's build and its scripts that need no host check; check-sk-jack
# adds those the host may refuse, last
.PHONY: check-sk check-sk-host check-sk-jack
check-sk: $(PREVIOUS)/build/sk/milan-ctrld
	$(MAKE) CFG=config/sk-am62b O=$(O)/sk all
	tests/run-netns-model-change.sh $(O)/sk/milan-ctrld config/sk-am62b/entity.conf \
		$(PREVIOUS)/build/sk/milan-ctrld $(PREVIOUS)/config/sk-am62b/entity.conf
# the SK model's scripts the host may refuse, together as in check: they need the build of check-sk
check-sk-host:
	tests/run-netns-loopback-map.sh $(O)/sk sk
	tests/run-netns-loopback-map.sh $(O)/sk sk-mic
	tests/run-netns-jack-retry.sh $(O)/sk
	JAPPEAR=0 tests/run-netns-jack-late.sh $(O)/sk
	JAPPEAR=20000 tests/run-netns-jack-late.sh $(O)/sk
	JPPM=150 tests/run-netns-jack-in.sh $(O)/sk
	JPPM=-150 tests/run-netns-jack-in.sh $(O)/sk
	JPPM=150 JAPPEAR=5000 tests/run-netns-jack-in.sh $(O)/sk
	tests/run-netns-jack.sh $(O)/sk
check-sk-jack: check-sk
	$(MAKE) check-sk-host

# the ALSA glue (alsa_port.h) on alsa-lib's null PCM, its xruns and suspends
# injected; and no ALSA call outside it
.PHONY: check-alsa-port
check-programs: check-alsa-port
check-alsa-port: $(O)/test_alsa_port
	$(O)/test_alsa_port
	tests/check-alsa-glue.sh src
$(O)/test_alsa_port: tests/test_alsa_port.c src/alsa_port.c src/alsa_port.h
	@mkdir -p $(O)
	$(CC) $(OWN_CFLAGS) -o $@ tests/test_alsa_port.c src/alsa_port.c \
		-Wl,--wrap=snd_pcm_avail,--wrap=snd_pcm_readi,--wrap=snd_pcm_writei,--wrap=snd_pcm_start \
		-Wl,--wrap=snd_pcm_prepare,--wrap=snd_pcm_resume,--wrap=snd_pcm_state -lasound -lpthread

# the microphone tap (jack_in.h) on a fake codec, slot by slot: priming, drift, xruns
.PHONY: check-jack-in
check-programs: check-jack-in
# milan-mediad's retry of each direction of the jack's codec (jack_retry.h).
$(O)/test_jack_retry: tests/test_jack_retry.c src/jack_retry.h
	@mkdir -p $(O)
	$(CC) $(OWN_CFLAGS) -o $@ tests/test_jack_retry.c

check-jack-retry: $(O)/test_jack_retry
	$(O)/test_jack_retry

check-programs: check-jack-retry

check-jack-in: $(O)/test_jack_in
	$(O)/test_jack_in
$(O)/test_jack_in: tests/test_jack_in.c src/jack_in.c src/jack_in.h src/asrc.c src/asrc.h src/servo.c src/shmblk.c
	@mkdir -p $(O)
	$(CC) $(OWN_CFLAGS) -o $@ tests/test_jack_in.c src/jack_in.c src/asrc.c src/servo.c src/shmblk.c -lm

# the stream-port loopback's line (loopback.h), written and read by hand and by two threads
.PHONY: check-loopback
check-programs: check-loopback
check-loopback: $(O)/test_loopback
	$(O)/test_loopback
	python3 tests/loopback_map.py --selftest
$(O)/test_loopback: tests/test_loopback.c src/loopback.c src/loopback.h src/talker_tap.h src/datapath.h
	@mkdir -p $(O)
	$(CC) $(OWN_CFLAGS) -o $@ tests/test_loopback.c -lpthread

# the headphone jack's rate converter (asrc.h) on a fake codec: its rate, response, delay and errors
.PHONY: check-asrc
check-programs: check-asrc
check-asrc: $(O)/test_asrc
	$(O)/test_asrc
$(O)/test_asrc: tests/test_asrc.c src/asrc.c src/asrc.h src/audio_src.h
	@mkdir -p $(O)
	$(CC) $(OWN_CFLAGS) -o $@ tests/test_asrc.c src/asrc.c -lm

$(O)/test_audio_sim: tests/test_audio_sim.c src/audio_sim.c src/audio_src.h src/gptp_time.h
	@mkdir -p $(O)
	$(CC) $(OWN_CFLAGS) -o $@ tests/test_audio_sim.c src/audio_sim.c -lm -lpthread

# The simulated host's pitch set by one thread while another takes its frames: the count itself, and ThreadSanitizer's word
SIM_PITCH := tests/test_audio_sim_pitch.c src/audio_sim.c
$(O)/test_audio_sim_pitch: $(SIM_PITCH) src/audio_src.h src/gptp_time.h
	@mkdir -p $(O)
	$(CC) $(OWN_CFLAGS) -o $@ $(SIM_PITCH) -lm -lpthread

$(O)/test_audio_sim_pitch_tsan: $(SIM_PITCH) src/audio_src.h src/gptp_time.h
	@mkdir -p $(O)
	$(CC) $(OWN_CFLAGS) $(TSAN_FLAGS) -o $@ $(SIM_PITCH) -lm -lpthread

.PHONY: check-audio-sim-pitch check-audio-sim-pitch-race
check-audio-sim-pitch: $(O)/test_audio_sim_pitch
	$(O)/test_audio_sim_pitch
check-programs: check-audio-sim-pitch check-audio-sim-pitch-race

# the gadget's pitch controls on alsa-lib's null PCM, their writes replaced by slow ones (the test's own)
$(O)/test_audio_alsa: tests/test_audio_alsa.c tests/kept_waiting.h tests/syscall_trap.h src/audio_alsa.c src/alsa_port.c src/alsa_port.h src/audio_src.h
	@mkdir -p $(O)
	$(CC) $(OWN_CFLAGS) -o $@ tests/test_audio_alsa.c src/audio_alsa.c src/alsa_port.c -Wl,--wrap=snd_pcm_state,--wrap=snd_pcm_prepare -lasound -lpthread

$(O)/test_clock: tests/test_clock.c src/media_clock.c src/shmblk.c src/media_clock.h src/shmblk.h
	@mkdir -p $(O)
	$(CC) $(OWN_CFLAGS) -o $@ tests/test_clock.c src/media_clock.c src/shmblk.c -lm -lrt

# the AAF inputs' MEDIA_LOCKED and MEDIA_UNLOCKED: listener.c itself, included by the test, with what it links
LISTENER_LOCK_SRCS := src/aaf.c src/playout.c src/servo.c src/media_clock.c src/datapath.c src/media.c src/shmblk.c \
	src/crf_rx.c src/crf.c src/rxsock.c src/xsk.c src/gptp_time.c src/loopback.c src/loop_prof.c
$(O)/test_listener_lock: tests/test_listener_lock.c src/listener.c $(LISTENER_LOCK_SRCS) src/*.h
	@mkdir -p $(O)
	$(CC) $(OWN_CFLAGS) -o $@ tests/test_listener_lock.c $(LISTENER_LOCK_SRCS) -lm -lpthread -lrt
check-programs: check-listener-lock
.PHONY: check-listener-lock
check-listener-lock: $(O)/test_listener_lock
	$(O)/test_listener_lock

# a medium slow to sync, for the saved state's step 5 (tests/run-netns-nvm.sh), ACMP's answers and MAAP's PROBEs
# while it stalls (tests/run-netns-acmp-stall.sh, tests/run-netns-maap-stall.sh)
$(O)/slowsync.so: tests/slowsync.c
	@mkdir -p $(O)
	$(CC) -std=gnu11 -O2 -Wall -Wextra -Werror -shared -fPIC -o $@ $< -ldl
$(O)/exitcheck.so: tests/exitcheck.c
	@mkdir -p $(O)
	$(CC) -std=gnu11 -O2 -Wall -Wextra -Werror -shared -fPIC -o $@ $< -ldl -lpthread
# the syslog lines with their severity (tests/run-netns-xsk-fault.sh)
$(O)/syslogcap.so: tests/syslogcap.c
	@mkdir -p $(O)
	$(CC) -std=gnu11 -O2 -Wall -Wextra -Werror -shared -fPIC -o $@ $<
check-programs: $(O)/syslogcap.so

# adjtimex refused (EPERM): the boot summary's wall clock state unknown (tests/run-netns-wallclock.sh)
$(O)/adjtimex_fail.so: tests/adjtimex_fail.c
	@mkdir -p $(O)
	$(CC) -std=gnu11 -O2 -Wall -Wextra -Werror -shared -fPIC -o $@ $<
.PHONY: check-wallclock
check-programs: check-wallclock
check-wallclock: $(O)/milan-ctrld $(O)/adjtimex_fail.so
	tests/run-netns-wallclock.sh $(O)/milan-ctrld $(O)/adjtimex_fail.so config/entity.conf

# the soft fabric reads MRP before ATDECC (the traffic order; tests/run-netns-softfab.sh)
$(O)/test_softfab_order: tests/test_softfab_order.c $(O)/softfab.o $(O)/gptp_shm.o $(O)/fw/mbx_model.o
	$(CC) $(OWN_CFLAGS) $(LDFLAGS) -o $@ $^ -lrt

# the firmware's loop serves MRP before ATDECC (the traffic order; patches/milan-fpga/0016): the loop as
# milan-ctrld links it, and THE TIERS' loop, built without CTRL_LOOP_MRP_FIRST, which must fail it (the plant)
LOOP_ORDER_FW := $(O)/fw/mbx.o $(O)/fw/mbx_model.o
$(O)/test_loop_order: tests/test_loop_order.c $(O)/fw/ctrl_loop.o $(LOOP_ORDER_FW)
	$(CC) $(OWN_CFLAGS) $(LDFLAGS) -o $@ $^

$(O)/plant/ctrl_loop.o: $(GEN) | $(CTRL)/mbx/mbx.c
	@mkdir -p $(dir $@)
	$(CC) $(filter-out -DCTRL_LOOP_MRP_FIRST,$(FW_CFLAGS)) -c $(CTRL)/loop/ctrl_loop.c -o $@

$(O)/test_loop_order_plant: tests/test_loop_order.c $(O)/plant/ctrl_loop.o $(LOOP_ORDER_FW)
	$(CC) $(filter-out -DCTRL_LOOP_MRP_FIRST,$(OWN_CFLAGS)) $(LDFLAGS) -o $@ $^

# a media input's receive socket setup made to fail, one step in one thread (tests/rxfail.py)
$(O)/rxfail.so: tests/rxfail.c
	@mkdir -p $(O)
	$(CC) -std=gnu11 -O2 -Wall -Wextra -Werror -shared -fPIC -o $@ $< -ldl

$(O)/test_media: tests/test_media.c src/aaf.c src/crf.c src/servo.c src/media.c src/shmblk.c src/aaf.h src/crf.h \
		src/servo.h src/media.h
	@mkdir -p $(O)
	$(CC) $(OWN_CFLAGS) -o $@ tests/test_media.c src/aaf.c src/crf.c src/servo.c src/media.c src/shmblk.c -lm -lrt

# the sample decode against the plain rule, inside guard pages; the same as arm64 code, where the object must also be
# vectorized (skipped without aarch64-linux-gnu-gcc); its mutants, by hand
$(O)/test_aaf_decode: tests/test_aaf_decode.c src/aaf.c src/aaf.h
	@mkdir -p $(O)
	$(CC) $(OWN_CFLAGS) -o $@ tests/test_aaf_decode.c src/aaf.c
check-programs: check-aaf-decode check-aaf-decode-arm64 check-aaf-decode-mutants
.PHONY: check-aaf-decode check-aaf-decode-arm64 check-aaf-decode-mutants
check-aaf-decode: $(O)/test_aaf_decode
	$(O)/test_aaf_decode
check-aaf-decode-arm64:
	tests/aaf-decode-arm64.sh $(O)/aaf-decode-arm64
check-aaf-decode-mutants:
	tests/aaf-decode-mutants.sh

# the AAF inputs' receive path, listener.c itself included by the test, fed
# replays of the REFERENCE's stream (receiver regression), with what it links
LISTENER_RX_SRCS := src/aaf.c src/playout.c src/servo.c src/media_clock.c src/datapath.c src/media.c src/shmblk.c \
	src/crf_rx.c src/crf.c src/rxsock.c src/xsk.c src/gptp_time.c src/loopback.c src/loop_prof.c
# also as it is with the media telemetry (_tm): the same PDUs, the same frames to the USB host
check-programs: check-listener-rx
$(O)/test_listener_rx $(O)/test_listener_rx_tm: tests/test_listener_rx.c src/listener.c src/media_tm.c \
		$(LISTENER_RX_SRCS) src/*.h
	@mkdir -p $(O)
	$(CC) $(OWN_CFLAGS) $(if $(findstring _tm,$(notdir $@)),-DMEDIA_TM=1 src/media_tm.c) -o $@ tests/test_listener_rx.c \
		$(LISTENER_RX_SRCS) -lm -lpthread -lrt
.PHONY: check-listener-rx
check-listener-rx: $(O)/test_listener_rx $(O)/test_listener_rx_tm
	$(O)/test_listener_rx
	$(O)/test_listener_rx_tm

# its loop with and without MEDIA_TM (listener_tm.c, listener.c) on the same PDUs: the same decisions, line by line
LISTENER_SAME := $(O)/test_listener_same $(O)/test_listener_same_tm
$(LISTENER_SAME): tests/test_listener_same.c src/listener.c src/media_tm.c $(LISTENER_RX_SRCS) src/*.h
	@mkdir -p $(O)
	$(CC) $(OWN_CFLAGS) $(if $(findstring _tm,$(notdir $@)),-DMEDIA_TM=1 src/media_tm.c) -o $@ tests/test_listener_same.c \
		$(filter-out src/xsk.c src/rxsock.c,$(LISTENER_RX_SRCS)) -lm -lpthread -lrt
check-programs: check-listener-same
.PHONY: check-listener-same
check-listener-same: $(LISTENER_SAME)
	tests/run-listener-same.sh $(O)

# what its thread keeps of each PDU with MEDIA_TM (listener_tm.c), on every way out of it
$(O)/test_listener_tm: tests/test_listener_tm.c src/listener.c src/media_tm.c $(LISTENER_RX_SRCS) src/*.h
	@mkdir -p $(O)
	$(CC) $(OWN_CFLAGS) -o $@ tests/test_listener_tm.c src/media_tm.c $(LISTENER_RX_SRCS) -lm -lpthread -lrt
check-programs: check-listener-tm
.PHONY: check-listener-tm
check-listener-tm: $(O)/test_listener_tm
	$(O)/test_listener_tm

install: all
	install -D -m 0755 $(O)/milan-ctrld $(DESTDIR)$(PREFIX)/sbin/milan-ctrld
	install -D -m 0755 $(O)/milan-mediad $(DESTDIR)$(PREFIX)/sbin/milan-mediad
	install -D -m 0755 $(O)/milan-dp $(DESTDIR)$(PREFIX)/sbin/milan-dp
	install -D -m 0755 $(O)/avb-tm-save $(DESTDIR)$(PREFIX)/sbin/avb-tm-save
	install -D -m 0755 $(O)/milan-gptp-watch $(DESTDIR)$(PREFIX)/bin/milan-gptp-watch
	install -D -m 0755 $(O)/milan-napi $(DESTDIR)$(PREFIX)/sbin/milan-napi
	install -D -m 0755 $(O)/milan-phyreg $(DESTDIR)$(PREFIX)/sbin/milan-phyreg

clean:
	rm -rf $(O)

.PHONY: all check check-phyreg check-cluster-names check-compat check-config check-milan-roundtrip check-xdp install clean

IDENTIFY_TEST_FW = $(addprefix $(O)/fw/,aecp.o aecp_commands.o aecp_maps.o aecp_image.o aecp_state.o)
$(O)/test_identify: tests/test_identify.c src/identify_button.c $(IDENTIFY_TEST_FW)
	$(CC) $(OWN_CFLAGS) $(LDFLAGS) -o $@ tests/test_identify.c src/identify_button.c $(IDENTIFY_TEST_FW) -lpthread

$(O)/test_identify_button: tests/test_identify_button.c src/identify_button.c src/identify.h
	@mkdir -p $(O)
	$(CC) $(OWN_CFLAGS) $(LDFLAGS) -o $@ $(filter %.c,$^)

$(O)/test_tracing_switch: tests/test_tracing_switch.c src/tracing_switch.c src/tracing_switch.h src/identify.h src/led.h
	@mkdir -p $(O)
	$(CC) $(OWN_CFLAGS) $(LDFLAGS) -o $@ $(filter %.c,$^)

check-identify: $(O)/test_identify $(O)/test_identify_button $(O)/test_tracing_switch
	$(O)/test_identify
	$(O)/test_identify_button
	d=$$(mktemp -d) && $(O)/test_tracing_switch "$$d" && rm -rf "$$d"

$(O)/identify_evdev.so: tests/identify_evdev.c
	@mkdir -p $(O)
	$(CC) -std=gnu11 -Wall -Wextra -Werror -shared -fPIC -o $@ $< -ldl

# A refreshed firmware tree must not leave objects of the old one: the fetch
# script writes the tree's .pin last (Buildroot's tree has none, its builds are
# clean).
$(FW_OBJS) $(LWSRP_OBJS) $(CTRLD_OBJS) $(MEDIAD_OBJS) $(DP_OBJS): $(wildcard $(MILAN_FPGA)/.pin)
$(FW_OBJS) $(CTRLD_OBJS): $(CTRL)/aecp/aecp.h $(STACK)/include/adp.h $(STACK)/include/maap.h
$(O)/fw/adp.o: $(STACK)/src/adp.c
$(O)/fw/maap.o: $(STACK)/src/maap.c
$(O)/fw/aecp.o: $(CTRL)/aecp/aecp.c

check-identify-integration: $(O)/milan-ctrld $(O)/identify_evdev.so
	tests/run-netns-identify.sh $(O)/milan-ctrld $(O)/identify_evdev.so config/entity.conf

.PHONY: check-identify check-identify-integration

$(O)/test_identify_timeout: tests/test_identify_timeout.c tests/test_identify.c src/identify_button.c $(IDENTIFY_TEST_FW)
	$(CC) $(OWN_CFLAGS) $(LDFLAGS) -o $@ tests/test_identify_timeout.c src/identify_button.c $(IDENTIFY_TEST_FW) -lpthread

$(O)/test_identify_led: tests/test_identify_led.c src/identify.c src/led.c src/identify_button.c src/tracing_switch.c $(IDENTIFY_TEST_FW)
	$(CC) $(OWN_CFLAGS) $(LDFLAGS) -o $@ tests/test_identify_led.c src/identify_button.c src/tracing_switch.c $(IDENTIFY_TEST_FW) -lpthread

check-identify2: $(O)/test_identify_timeout $(O)/test_identify_led $(O)/test_identify_config
	$(O)/test_identify_config config/entity.conf
	$(O)/test_identify_timeout
	python3 tests/identify_led_fixture.py $(O)/test_identify_led

.PHONY: check-identify2

$(O)/test_identify_config: tests/test_identify_config.c src/entity_conf.c
	@mkdir -p $(O)
	$(CC) $(OWN_CFLAGS) $(LDFLAGS) -o $@ $^

$(O)/journal_driver: tests/journal_driver.c src/model_update.c src/crc32.c $(NVM)/nvm_klj2.c src/model_update.h $(GEN)
	@mkdir -p $(O)
	$(CC) $(OWN_CFLAGS) $(LDFLAGS) -o $@ $(filter %.c,$^) -lpthread

check-journal: $(O)/journal_driver
	python3 tests/journal_migration.py $(O)/journal_driver
	python3 tests/journal_init.py

.PHONY: check-journal

$(O)/test_binding_burst: tests/test_binding_burst.c src/binding_log.c src/binding_log.h src/crc32.c src/crc32.h
	@mkdir -p $(O)
	$(CC) $(OWN_CFLAGS) -o $@ tests/test_binding_burst.c src/binding_log.c src/crc32.c -lpthread -Wl,--wrap=fdatasync

check-binding-burst: $(O)/test_binding_burst
	@d=$$(mktemp -d) || exit 1; $(O)/test_binding_burst "$$d/bindings"

check-programs: check-binding-burst

$(O)/test_talker_recovery: tests/test_talker_recovery.c src/talker.c src/talker.h src/gptp_time.h src/gptp_shm.h $(addprefix src/,aaf.c crf.c pace.c servo.c talker_fifo.c media_clock.c media.c datapath.c shmblk.c gptp_time.c gptp_shm.c xsk.c loop_prof.c audio_ring.c)
	@mkdir -p $(O)
	$(CC) $(OWN_CFLAGS) -ffunction-sections -fdata-sections -Wl,--gc-sections -o $@ $(filter-out src/talker.c %.h,$^) -lpthread -lm -lrt

check-talker-recovery: $(O)/test_talker_recovery
	$(O)/test_talker_recovery

# the talker across steps of gPTP time, on the time model and a simulated PHC: its thread, and its loop (_busy); and
# both with the media telemetry (_tm)
TALKER_STEP := $(addprefix $(O)/test_talker_step,_busy _tm _busy_tm) $(O)/test_talker_step
$(TALKER_STEP): tests/test_talker_step.c tests/talker_step_records.h src/talker.c src/talker.h src/gptp_time.h src/gptp_shm.h $(wildcard src/media_tm*.h) $(addprefix src/,media_tm.c aaf.c crf.c pace.c servo.c talker_fifo.c media_clock.c media.c datapath.c shmblk.c gptp_time.c gptp_shm.c xsk.c loop_prof.c audio_ring.c)
	@mkdir -p $(O)
	$(CC) $(OWN_CFLAGS) $(if $(findstring _busy,$(notdir $@)),-DTALKER_BUSY) $(if $(findstring _tm,$(notdir $@)),-DMEDIA_TM=1) -ffunction-sections -fdata-sections -Wl,--gc-sections,--wrap=clock_gettime,--wrap=clock_nanosleep -o $@ $(filter-out src/talker.c %.h,$^) -lpthread -lm -lrt

.PHONY: check-talker-step
check-talker-step: $(TALKER_STEP)
	$(O)/test_talker_step
	$(O)/test_talker_step_busy
	$(O)/test_talker_step_tm
	$(O)/test_talker_step_busy_tm

check-programs: check-talker-step

# which cluster each tap takes on both models, with and without the loopback (talker.c cluster_source)
$(O)/test_talker_taps: tests/test_talker_taps.c src/talker.c src/talker.h $(addprefix src/,aaf.c crf.c pace.c servo.c talker_fifo.c media_clock.c media.c datapath.c shmblk.c gptp_time.c gptp_shm.c xsk.c loop_prof.c audio_ring.c)
	@mkdir -p $(O)
	$(CC) $(OWN_CFLAGS) -ffunction-sections -fdata-sections -Wl,--gc-sections -o $@ $(filter-out src/talker.c src/talker.h,$^) -lpthread -lm -lrt

.PHONY: check-talker-taps
check-talker-taps: $(O)/test_talker_taps
	$(O)/test_talker_taps

check-programs: check-talker-taps

# a held talker sends no stream, its outputs stopped within DP_SLOTS slots or at once with no snapshot, and sends
# again once released (talker.c streams_of, run, talker_hold)
$(O)/test_talker_hold: tests/test_talker_hold.c src/talker.c src/talker.h $(addprefix src/,aaf.c crf.c pace.c servo.c talker_fifo.c media_clock.c media.c datapath.c shmblk.c gptp_time.c gptp_shm.c xsk.c loop_prof.c audio_ring.c)
	@mkdir -p $(O)
	$(CC) $(OWN_CFLAGS) -ffunction-sections -fdata-sections -Wl,--gc-sections -o $@ $(filter-out src/talker.c src/talker.h,$^) -lpthread -lm -lrt

.PHONY: check-talker-hold
check-talker-hold: $(O)/test_talker_hold
	$(O)/test_talker_hold

check-programs: check-talker-hold

# a default map's USB run, and the default maps milan-ctrld refuses (default_run.h)
$(O)/test_default_run: tests/test_default_run.c src/default_run.h
	@mkdir -p $(O)
	$(CC) $(OWN_CFLAGS) -Isrc -o $@ $<

.PHONY: check-default-run
check-default-run: $(O)/test_default_run
	$(O)/test_default_run

check-programs: check-default-run

check-programs: check-talker-recovery
check-programs: check-crf-handoff
.PHONY: check-crf-handoff
check-crf-handoff: $(O)/test_crf_handoff
	$(O)/test_crf_handoff
$(O)/test_crf_handoff: tests/test_crf_handoff.c src/crf_rx.c src/crf.c src/aaf.c src/media.c src/shmblk.c src/media_clock.c src/datapath.c src/gptp_time.c src/*.h
	@mkdir -p $(O)
	$(CC) $(OWN_CFLAGS) -o $@ tests/test_crf_handoff.c src/crf.c src/aaf.c src/media.c src/shmblk.c src/media_clock.c src/datapath.c src/gptp_time.c -lm -lpthread -lrt

# Shared receive queues must preserve the samples of unchanged bindings.
check-programs: check-listener-isolation
.PHONY: check-listener-isolation
check-listener-isolation: $(O)/test_listener_isolation
	$(O)/test_listener_isolation
$(O)/test_listener_isolation: tests/test_listener_isolation.c src/listener.c $(LISTENER_RX_SRCS) src/*.h
	@mkdir -p $(O)
	$(CC) $(OWN_CFLAGS) -o $@ tests/test_listener_isolation.c $(LISTENER_RX_SRCS) -lm -lpthread -lrt
$(O)/test_softfab_backpressure: tests/test_softfab_backpressure.c $(O)/softfab.o $(O)/usb_control.o $(O)/gptp_shm.o $(O)/fw/mbx_model.o $(O)/fw/mbx.o $(O)/fw/adp.o
	$(CC) $(OWN_CFLAGS) -o $@ $^ -lpthread -lrt

check-programs: check-usb-absent
.PHONY: check-usb-absent
check-usb-absent: $(O)/test_usb_absent $(O)/test_usb_refresh $(O)/test_usb_fds
	$(O)/test_usb_absent
	$(O)/test_usb_refresh
	$(O)/test_usb_fds
$(O)/test_usb_absent: tests/test_usb_absent.c $(O)/softfab.o $(O)/usb_control.o $(O)/gptp_shm.o $(O)/fw/mbx_model.o $(O)/fw/mbx.o $(O)/fw/adp.o
	$(CC) $(OWN_CFLAGS) -o $@ $^ -Wl,--wrap=if_nametoindex -lpthread -lrt
$(O)/test_usb_refresh: tests/test_usb_refresh.c $(O)/softfab.o $(O)/usb_control.o $(O)/gptp_shm.o $(O)/fw/mbx_model.o $(O)/fw/mbx.o $(O)/fw/adp.o
	$(CC) $(OWN_CFLAGS) -o $@ $^ -Wl,--wrap=recvmsg -lpthread -lrt
$(O)/test_usb_fds: tests/test_usb_fds.c $(O)/softfab.o $(O)/usb_control.o $(O)/gptp_shm.o $(O)/fw/mbx_model.o $(O)/fw/mbx.o $(O)/fw/adp.o
	$(CC) $(OWN_CFLAGS) -o $@ $^ -Wl,--wrap=usleep -lpthread -lrt

# the saved state's flash port on a file: a slow write or sync fails no page
# program, an erase follows a sync of everything before it, a power cut at any
# write or sync leaves a whole save, a failed write or sync is done again before
# anything after it, the file only ever holds a state the flash held, the
# exit's drain keeps its budget, and the writer's failures are told on the
# caller's thread only (src/nvm_file.h)
check-programs: check-nvm-file
.PHONY: check-nvm-file
check-nvm-file: $(O)/test_nvm_file $(O)/test_nvm_file_order $(O)/test_nvm_file_report $(O)/test_nvm_file_reopen
	$(O)/test_nvm_file
	$(O)/test_nvm_file_order
	$(O)/test_nvm_file_report
	$(O)/test_nvm_file_reopen
$(O)/test_nvm_file: tests/test_nvm_file.c $(O)/nvm_file.o tests/kept_waiting.h
	$(CC) $(OWN_CFLAGS) -o $@ $(filter-out %.h,$^) -Wl,--wrap=pwrite,--wrap=fdatasync -lpthread
$(O)/test_nvm_file_order: tests/test_nvm_file_order.c $(O)/nvm_file.o tests/kept_waiting.h
	$(CC) $(OWN_CFLAGS) -o $@ $(filter-out %.h,$^) -Wl,--wrap=pwrite,--wrap=fdatasync -lpthread
$(O)/test_nvm_file_report: tests/test_nvm_file_report.c $(O)/nvm_file.o
	$(CC) $(OWN_CFLAGS) -o $@ $^ -Wl,--wrap=pwrite,--wrap=fdatasync -lpthread
$(O)/test_nvm_file_reopen: tests/test_nvm_file_reopen.c $(O)/nvm_file.o
	$(CC) $(OWN_CFLAGS) -o $@ $^ -Wl,--wrap=pthread_mutex_init,--wrap=pthread_mutex_destroy \
		-Wl,--wrap=pthread_cond_init,--wrap=pthread_cond_destroy -lpthread

check-backpressure: $(O)/test_softfab_backpressure
	tests/run-netns-backpressure.sh $(O)/test_softfab_backpressure

# the playouts' copy with AVB_LOOP_STATS (loop_prof.h prof_copy): 1, timed in playout_stats.c's build of the writer
# thread; 2, that thread taken by the start for a playout with the counts only
$(O)/test_playout_copy_%: tests/test_playout_copy.c src/playout.c src/playout_stats.c src/loop_prof.c src/*.h
	@mkdir -p $(O)
	$(CC) $(OWN_CFLAGS) -DCOPY=$* -o $@ tests/test_playout_copy.c src/media.c src/media_clock.c src/shmblk.c src/servo.c \
		$(if $(filter 1,$*),src/loop_prof.c) -lpthread -lm
check-programs: check-playout-copy
.PHONY: check-playout-copy
check-playout-copy: $(O)/test_playout_copy_1 $(O)/test_playout_copy_2
	$(O)/test_playout_copy_1
	$(O)/test_playout_copy_2

$(O)/test_playout_sampling: tests/test_playout_sampling.c src/playout.c src/media.c src/media_clock.c src/shmblk.c src/servo.c
	$(CC) $(OWN_CFLAGS) -o $@ tests/test_playout_sampling.c src/media.c src/media_clock.c src/shmblk.c src/servo.c -lpthread -lm

check-playout-sampling: $(O)/test_playout_sampling
	$(O)/test_playout_sampling

# the playout takes no frame of a PDU the listener's 125 us drain still holds:
# on-time PDUs at every phase of its wake, and the playout's (playout_drained)
.PHONY: check-playout-drain
check-programs: check-playout-drain
$(O)/test_playout_drain: tests/test_playout_drain.c src/playout.c src/media.c src/media_clock.c src/shmblk.c src/servo.c src/*.h
	@mkdir -p $(O)
	$(CC) $(OWN_CFLAGS) -o $@ tests/test_playout_drain.c src/media.c src/media_clock.c src/shmblk.c src/servo.c -lpthread -lm
check-playout-drain: $(O)/test_playout_drain
	$(O)/test_playout_drain

.PHONY: check-media-diag
check-programs: check-media-diag
check-media-diag: $(O)/test_media_diag $(O)/test_playout_diag
	$(O)/test_media_diag
	$(O)/test_playout_diag
$(O)/test_media_diag: tests/test_media_diag.c src/media.c src/shmblk.c src/media.h
	@mkdir -p $(O)
	$(CC) $(OWN_CFLAGS) -o $@ tests/test_media_diag.c src/media.c src/shmblk.c -pthread -lrt

$(O)/test_playout_diag: tests/test_playout_diag.c src/playout.c src/*.h
	@mkdir -p $(O)
	$(CC) $(OWN_CFLAGS) -o $@ tests/test_playout_diag.c src/media.c src/shmblk.c src/media_clock.c src/gptp_time.c src/servo.c -pthread -lm -lrt

.PHONY: check-process-exit
check-programs: check-process-exit
check-process-exit:
	python3 tests/test_process_exit.py

# the daemons' command lines milan-bridge.sh builds
.PHONY: check-bridge-args
check-programs: check-bridge-args
check-bridge-args: $(O)/milan-mediad
	tests/run-bridge-args.sh
	tests/run-bridge-log-full.sh $(O)

# Exercise the real media seqlock, face poller and mailbox event publisher.
$(O)/test_aecp_snapshot: tests/test_aecp_snapshot.c $(filter-out $(O)/milan_ctrld.o,$(CTRLD_OBJS)) $(FW_OBJS) $(LWSRP_OBJS)
	$(CC) $(OWN_CFLAGS) $(LDFLAGS) -o $@ $^ -lpthread -lrt

check-aecp-snapshot: $(O)/test_aecp_snapshot
	$(O)/test_aecp_snapshot

check-programs: check-aecp-snapshot
.PHONY: check-aecp-snapshot

# the AECP core's waits against a last time weeks ago (patches/milan-fpga/0029): the core alone, on the test's clock
$(O)/test_aecp_notice_clock: tests/test_aecp_notice_clock.c $(IDENTIFY_TEST_FW)
	$(CC) $(OWN_CFLAGS) $(LDFLAGS) -o $@ $^

check-aecp-notice-clock: $(O)/test_aecp_notice_clock
	$(O)/test_aecp_notice_clock

check-programs: check-aecp-notice-clock
.PHONY: check-aecp-notice-clock

# a withdrawn Talker's hold-off before a changed destination (patches/milan-fpga/0009 and 0025): its value and the
# gap on the wire it gives at this build's spread, and its count on lwSRP and the mailbox model, in the firmware's
# srp_mbx.c as built here; the test includes srp_mbx.c, so it and the headers that set the hold-off and the spread
# are prerequisites, and without a tree they print the hint to fetch one
HOLDOFF_OBJS := $(addprefix $(O)/fw/,mbx.o ctrl_loop.o ctrl_pool.o ctrl_debug.o shlan_port.o mbx_model.o) $(LWSRP_OBJS)
$(O)/test_srp_holdoff: tests/test_srp_holdoff.c $(CTRL)/srp/srp_mbx.c $(CTRL)/srp/srp_mbx.h $(CTRL)/loop/ctrl_loop.h \
		$(CTRL)/host/ctrl_loop_host.h $(HOLDOFF_OBJS) $(GEN) | $(CTRL)/mbx/mbx.c
	$(CC) $(FW_CFLAGS) $(LDFLAGS) -o $@ tests/test_srp_holdoff.c $(HOLDOFF_OBJS)

$(CTRL)/srp/srp_mbx.c $(CTRL)/srp/srp_mbx.h $(CTRL)/loop/ctrl_loop.h $(CTRL)/host/ctrl_loop_host.h: | $(CTRL)/mbx/mbx.c

check-srp-holdoff: $(O)/test_srp_holdoff
	$(O)/test_srp_holdoff

check-programs: check-srp-holdoff
.PHONY: check-srp-holdoff

# GPTP_GM_CHANGED through the real gPTP status reader (softfab.c poll_gptp)
$(O)/test_gm_changed: tests/test_gm_changed.c $(filter-out $(O)/milan_ctrld.o,$(CTRLD_OBJS)) $(FW_OBJS) $(LWSRP_OBJS)
	$(CC) $(OWN_CFLAGS) $(LDFLAGS) -o $@ $^ -lpthread -lrt

check-gm-changed: $(O)/test_gm_changed
	$(O)/test_gm_changed

check-programs: check-gm-changed
.PHONY: check-gm-changed

# without SRP: an ENTITY_AVAILABLE at the edge of valid_time, and a binding changed in the same pass
$(O)/test_talker_watch: tests/test_talker_watch.c src/milan_ctrld.c $(filter-out $(O)/milan_ctrld.o,$(CTRLD_OBJS)) $(FW_OBJS) $(LWSRP_OBJS)
	$(CC) $(OWN_CFLAGS) $(LDFLAGS) -o $@ $(filter-out src/milan_ctrld.c,$^) -lpthread -lrt

check-talker-watch: $(O)/test_talker_watch
	$(O)/test_talker_watch

check-programs: check-talker-watch
.PHONY: check-talker-watch

# the link rate read again: at the mailbox clock's wrap, and after a loss that was over before a look
$(O)/test_link_rate: tests/test_link_rate.c src/milan_ctrld.c $(filter-out $(O)/milan_ctrld.o,$(CTRLD_OBJS)) $(FW_OBJS) $(LWSRP_OBJS)
	$(CC) $(OWN_CFLAGS) $(LDFLAGS) -o $@ $(filter-out src/milan_ctrld.c,$^) -lpthread -lrt

check-link-rate: $(O)/test_link_rate
	$(O)/test_link_rate

check-programs: check-link-rate
.PHONY: check-link-rate

# Expiry must revalidate a binding changed during the receive wait.
check-programs: check-crf-unbind
.PHONY: check-crf-unbind
check-crf-unbind: $(O)/test_crf_unbind
	$(O)/test_crf_unbind
$(O)/test_crf_unbind: tests/test_crf_unbind.c src/crf_rx.c src/crf.c src/aaf.c src/media.c src/shmblk.c src/media_clock.c src/datapath.c src/gptp_time.c src/rxsock.c src/*.h
	@mkdir -p $(O)
	$(CC) $(OWN_CFLAGS) -o $@ tests/test_crf_unbind.c src/crf.c src/aaf.c src/media.c src/shmblk.c src/media_clock.c src/datapath.c src/gptp_time.c src/rxsock.c -lm -lpthread -lrt

.PHONY: check-clock-snapshot
check-programs: check-clock-snapshot
check-clock-snapshot: $(O)/test_clock_snapshot
	$(O)/test_clock_snapshot
$(O)/test_clock_snapshot: tests/test_clock_snapshot.c src/milan_mediad.c src/listener.c src/media_clock.c src/shmblk.c src/datapath.c src/*.h
	@mkdir -p $(O)
	$(CC) $(OWN_CFLAGS) -ffunction-sections -fdata-sections -Wl,--gc-sections -o $@ tests/test_clock_snapshot.c src/media_clock.c src/shmblk.c src/datapath.c -lm -pthread -lrt

.PHONY: check-crf-bind-setup
check-programs: check-crf-bind-setup
check-crf-bind-setup: $(O)/test_crf_bind_setup
	sh tests/in-netns.sh sh -c 'ip link set lo up; ip link add veth0 type veth peer name veth1; ip link set veth0 up; ip link set veth1 up; "$$1"' _ $(abspath $(O))/test_crf_bind_setup
$(O)/test_crf_bind_setup: tests/test_crf_bind_setup.c src/crf_rx.c src/crf.c src/aaf.c src/media.c src/shmblk.c src/media_clock.c src/datapath.c src/gptp_time.c src/rxsock.c src/*.h
	@mkdir -p $(O)
	$(CC) $(OWN_CFLAGS) -o $@ tests/test_crf_bind_setup.c src/crf.c src/aaf.c src/media.c src/shmblk.c src/media_clock.c src/datapath.c src/gptp_time.c src/rxsock.c -lm -lpthread -lrt

# Fixture replacement must preserve any inode still mapped by a daemon.
check-programs: check-fake-media
.PHONY: check-fake-media
check-fake-media:
	python3 tests/test_fake_media.py

# A deliberate backoff stops the PCM; USB microframes still quantize pitch.
$(O)/test_playout_backoff: tests/test_playout_backoff.c src/playout.c src/audio_sim.c src/media.c src/media_clock.c src/shmblk.c src/servo.c
	@mkdir -p $(O)
	$(CC) $(OWN_CFLAGS) -o $@ tests/test_playout_backoff.c src/media.c src/media_clock.c src/shmblk.c src/servo.c -lpthread -lm

check-playout-backoff: $(O)/test_playout_backoff
	$(O)/test_playout_backoff

check-programs: check-playout-backoff

# A sinkless playout is not placed and refuses writes until its sink is attached.
$(O)/test_playout_attach: tests/test_playout_attach.c src/playout.c src/audio_sim.c src/media.c src/media_clock.c src/shmblk.c src/servo.c
	@mkdir -p $(O)
	$(CC) $(OWN_CFLAGS) -o $@ tests/test_playout_attach.c src/media.c src/media_clock.c src/shmblk.c src/servo.c -lpthread -lm

check-playout-attach: $(O)/test_playout_attach
	$(O)/test_playout_attach

check-programs: check-playout-attach

# The same handover on real threads under ThreadSanitizer: no input write may
# overlap the writer's clear of the ring at the first placement. Skipped where
# the compiler has no ThreadSanitizer runtime.
TSAN_OK = $(shell printf 'int main(void){return 0;}' | $(CC) -fsanitize=thread -x c -o /dev/null - 2>/dev/null && echo 1)
# GCC warns that ThreadSanitizer does not model atomic_thread_fence (-Wtsan);
# a compiler without that warning (Clang) is not given its option
TSAN_FLAGS = -O1 -g -fsanitize=thread $(shell printf 'int x;' | $(CC) -Werror -Wno-tsan -x c -c -o /dev/null - 2>/dev/null && echo -Wno-tsan)
$(O)/test_playout_attach_race: tests/test_playout_attach_race.c src/playout.c src/audio_sim.c src/media.c src/media_clock.c src/shmblk.c src/servo.c
	@mkdir -p $(O)
	$(CC) $(OWN_CFLAGS) $(TSAN_FLAGS) -o $@ tests/test_playout_attach_race.c src/audio_sim.c src/media.c src/media_clock.c src/shmblk.c src/servo.c -lpthread -lm

# A capture that loses its device, handed back from the talker's thread to the
# housekeeping thread (jack_in.h), on real threads: no race, nothing freed
# while the talker may read it
$(O)/test_jack_in_loss_race: tests/test_jack_in_loss_race.c src/jack_in.c src/jack_in.h src/asrc.c src/servo.c src/shmblk.c
	@mkdir -p $(O)
	$(CC) $(OWN_CFLAGS) $(TSAN_FLAGS) -o $@ tests/test_jack_in_loss_race.c src/jack_in.c src/asrc.c src/servo.c src/shmblk.c -lpthread -lm

.PHONY: check-playout-attach-race check-jack-in-loss-race check-loop-prof-race
# test_loop_prof under ThreadSanitizer: with stats, a loop thread's banks handed over to a main thread's
# (prof_bank_take), and the rings
$(O)/test_loop_prof_race: tests/test_loop_prof.c src/loop_prof.c src/loop_prof.h src/loop_prefetch.h
	@mkdir -p $(O)
	$(CC) $(OWN_CFLAGS) $(TSAN_FLAGS) -DPROF_PUBLISH=publish_seen -o $@ tests/test_loop_prof.c src/loop_prof.c -lpthread
ifeq ($(TSAN_OK),1)
check-audio-sim-pitch-race: $(O)/test_audio_sim_pitch_tsan
	$(O)/test_audio_sim_pitch_tsan
check-playout-attach-race: $(O)/test_playout_attach_race
	TSAN_OPTIONS=halt_on_error=1 $(O)/test_playout_attach_race
check-jack-in-loss-race: $(O)/test_jack_in_loss_race
	TSAN_OPTIONS=halt_on_error=1 $(O)/test_jack_in_loss_race
check-loop-prof-race: $(O)/test_loop_prof_race
	TSAN_OPTIONS=halt_on_error=1 $(O)/test_loop_prof_race
else
# REQUIRE_TSAN=1 (tools/local-ci.sh): no ThreadSanitizer is a failure, not a skip
check-audio-sim-pitch-race:
	@if [ -n "$(REQUIRE_TSAN)" ]; then echo "check-audio-sim-pitch-race: FAIL, $(CC) has no ThreadSanitizer" >&2; exit 1; fi
	@echo "check-audio-sim-pitch-race: SKIP, $(CC) has no ThreadSanitizer"
check-playout-attach-race:
	@if [ -n "$(REQUIRE_TSAN)" ]; then echo "check-playout-attach-race: FAIL, $(CC) has no ThreadSanitizer" >&2; exit 1; fi
	@echo "check-playout-attach-race: SKIP, $(CC) has no ThreadSanitizer"
check-jack-in-loss-race:
	@echo "check-jack-in-loss-race: SKIP, $(CC) has no ThreadSanitizer"
check-loop-prof-race:
	@echo "check-loop-prof-race: SKIP, $(CC) has no ThreadSanitizer"
endif

check-programs: check-playout-attach-race check-jack-in-loss-race check-loop-prof-race

# The retry after a failure on a virtual clock: the gap on the host's own
# timeline, the failure clock, the demand's stops, and the calls of each tick
$(O)/test_playout_retry: tests/test_playout_retry.c src/playout.c src/media_clock.c src/shmblk.c src/servo.c src/*.h
	@mkdir -p $(O)
	$(CC) $(OWN_CFLAGS) -o $@ tests/test_playout_retry.c src/media_clock.c src/shmblk.c src/servo.c -lpthread -lm

# The reset's gate at each step of a write and of the placement, scripted on
# two threads
$(O)/test_playout_gate: tests/test_playout_gate.c src/playout.c src/media_clock.c src/shmblk.c src/servo.c src/*.h
	@mkdir -p $(O)
	$(CC) $(OWN_CFLAGS) -o $@ tests/test_playout_gate.c src/media_clock.c src/shmblk.c src/servo.c -lpthread -lm

# Real threads and the real clock, failures injected at random
$(O)/test_playout_stress: tests/test_playout_stress.c src/playout.c src/media_clock.c src/shmblk.c src/servo.c src/*.h
	@mkdir -p $(O)
	$(CC) $(OWN_CFLAGS) -o $@ tests/test_playout_stress.c src/media_clock.c src/shmblk.c src/servo.c -lpthread -lm

# A frame whole or silent (#151): the take at exact points inside a write, and
# a write inside the take, on one thread
$(O)/test_playout_torn: tests/test_playout_torn.c src/playout.c src/media_clock.c src/shmblk.c src/servo.c src/*.h
	@mkdir -p $(O)
	$(CC) $(OWN_CFLAGS) -o $@ tests/test_playout_torn.c src/media_clock.c src/shmblk.c src/servo.c -lpthread -lm

# The horizons' short path (#179) against the plain rule: fixed cases and random
# writes, on one thread
$(O)/test_playout_horizon: tests/test_playout_horizon.c src/playout.c src/media_clock.c src/shmblk.c src/servo.c src/*.h
	@mkdir -p $(O)
	$(CC) $(OWN_CFLAGS) -o $@ tests/test_playout_horizon.c src/media_clock.c src/shmblk.c src/servo.c -lpthread -lm

# An input's map prepared once a change (#179): each write by it against the
# routed write of the same routes
$(O)/test_playout_map: tests/test_playout_map.c src/playout.c src/media_clock.c src/shmblk.c src/servo.c src/*.h
	@mkdir -p $(O)
	$(CC) $(OWN_CFLAGS) -o $@ tests/test_playout_map.c src/media_clock.c src/shmblk.c src/servo.c -lpthread -lm

# A write's stores into the ring (#179) against one slot at a time, in their
# order, for every start slot and length of a small ring, with a guard page
# after the ring and after the records, and in S4 one before them
$(O)/test_playout_stretch: tests/test_playout_stretch.c src/playout.c src/media_clock.c src/shmblk.c src/servo.c src/*.h
	@mkdir -p $(O)
	$(CC) $(OWN_CFLAGS) -o $@ tests/test_playout_stretch.c src/media_clock.c src/shmblk.c src/servo.c -lpthread -lm

# A frame's publication under ThreadSanitizer (#151), ordered by nothing else;
# its positive control must be reported (exit 66)
$(O)/test_playout_publish: tests/test_playout_publish.c src/playout.c src/media_clock.c src/shmblk.c src/servo.c src/*.h
	@mkdir -p $(O)
	$(CC) $(OWN_CFLAGS) $(TSAN_FLAGS) -o $@ tests/test_playout_publish.c src/media_clock.c src/shmblk.c src/servo.c -lpthread -lm

# The gate under ThreadSanitizer, ordered by nothing else; its positive control
# must be reported (exit 66)
$(O)/test_playout_gate_race: tests/test_playout_gate_race.c src/playout.c src/media_clock.c src/shmblk.c src/servo.c src/*.h
	@mkdir -p $(O)
	$(CC) $(OWN_CFLAGS) $(TSAN_FLAGS) -o $@ tests/test_playout_gate_race.c src/media_clock.c src/shmblk.c src/servo.c -lpthread -lm

.PHONY: check-playout-retry check-playout-gate check-playout-stress check-playout-gate-race check-playout-mutants
.PHONY: check-playout-torn check-playout-publish check-playout-horizon check-playout-map check-playout-stretch
check-playout-retry: $(O)/test_playout_retry
	$(O)/test_playout_retry
check-playout-torn: $(O)/test_playout_torn
	$(O)/test_playout_torn
check-playout-horizon: $(O)/test_playout_horizon
	$(O)/test_playout_horizon
check-playout-map: $(O)/test_playout_map
	$(O)/test_playout_map
check-playout-stretch: $(O)/test_playout_stretch
	$(O)/test_playout_stretch
check-playout-gate: $(O)/test_playout_gate
	$(O)/test_playout_gate
check-playout-stress: $(O)/test_playout_stress
	$(O)/test_playout_stress
ifeq ($(TSAN_OK),1)
check-playout-gate-race: $(O)/test_playout_gate_race
	$(O)/test_playout_gate_race
	@$(O)/test_playout_gate_race control 2>$(O)/test_playout_gate_race.control; rc=$$?; \
	if [ $$rc -ne 66 ]; then cat $(O)/test_playout_gate_race.control >&2; \
	echo "check-playout-gate-race: FAIL, the positive control exited $$rc, not 66" >&2; exit 1; fi; \
	awk '/WARNING: ThreadSanitizer: data race/ { on = 1 } on && /^$$/ && ++blank == 2 { exit } on' \
	$(O)/test_playout_gate_race.control >$(O)/test_playout_gate_race.stacks; \
	if ! grep -qE '^    #[0-9]+ playout_main ' $(O)/test_playout_gate_race.stacks || \
	! grep -qE '^    #[0-9]+ input_thread ' $(O)/test_playout_gate_race.stacks; then \
	cat $(O)/test_playout_gate_race.control >&2; \
	echo "check-playout-gate-race: FAIL, the positive control's race is not its store against the clear" >&2; exit 1; fi; \
	echo "check-playout-gate-race: the positive control reported its store against the clear (exit 66)"
check-playout-publish: $(O)/test_playout_publish
	$(O)/test_playout_publish
	@$(O)/test_playout_publish control 2>$(O)/test_playout_publish.control; rc=$$?; \
	if [ $$rc -ne 66 ]; then cat $(O)/test_playout_publish.control >&2; \
	echo "check-playout-publish: FAIL, the positive control exited $$rc, not 66" >&2; exit 1; fi; \
	awk '/WARNING: ThreadSanitizer: data race/ { on = 1 } on && /^$$/ && ++blank == 2 { exit } on' \
	$(O)/test_playout_publish.control >$(O)/test_playout_publish.stacks; \
	if ! grep -qE '^    #[0-9]+ (take|take_frame) ' $(O)/test_playout_publish.stacks || \
	! grep -qE '^    #[0-9]+ routed ' $(O)/test_playout_publish.stacks; then \
	cat $(O)/test_playout_publish.control >&2; \
	echo "check-playout-publish: FAIL, the positive control's race is not the take's copy against a write" >&2; exit 1; fi; \
	echo "check-playout-publish: the positive control reported the take's copy against a write (exit 66)"
else
# Not skipped where there is no ThreadSanitizer, unless PLAYOUT_GATE_RACE=skip
check-playout-gate-race:
	@if [ "$(PLAYOUT_GATE_RACE)" != skip ]; then echo "check-playout-gate-race: FAIL, $(CC) has no ThreadSanitizer (PLAYOUT_GATE_RACE=skip to skip)" >&2; exit 1; fi
	@echo "check-playout-gate-race: SKIP, $(CC) has no ThreadSanitizer"
check-playout-publish:
	@if [ "$(PLAYOUT_GATE_RACE)" != skip ]; then echo "check-playout-publish: FAIL, $(CC) has no ThreadSanitizer (PLAYOUT_GATE_RACE=skip to skip)" >&2; exit 1; fi
	@echo "check-playout-publish: SKIP, $(CC) has no ThreadSanitizer"
endif
# Each mutant of src/playout.c in tests/playout-mutants.sh must fail its test
# with its own evidence; the runner first shows it counts its own bad mutants
# (one that does not build, crashes, fails elsewhere or survives) as failed
check-programs: check-playout-mutants
check-playout-mutants:
	tests/playout-mutants.sh --self-test
	tests/playout-mutants.sh

# The gate's instructions on an ARMv8.3 core: V and the quiet load as LDAR, no
# exclusive pair (skipped without aarch64-linux-gnu-gcc)
.PHONY: check-playout-asm
check-playout-asm:
	tests/playout-asm.sh $(O)/playout-asm

check-programs: check-playout-retry check-playout-gate check-playout-stress check-playout-gate-race check-playout-asm
check-programs: check-playout-torn check-playout-publish check-playout-horizon check-playout-map check-playout-stretch

# A codec path's fixed latency is measured at placement; a 3 ms step still jumps.
$(O)/test_playout_latency: tests/test_playout_latency.c src/playout.c src/audio_sim.c src/asrc.c src/asrc.h src/media.c src/media_clock.c src/shmblk.c src/servo.c
	@mkdir -p $(O)
	$(CC) $(OWN_CFLAGS) -o $@ tests/test_playout_latency.c src/asrc.c src/media.c src/media_clock.c src/shmblk.c src/servo.c -lpthread -lm

check-playout-latency: $(O)/test_playout_latency
	$(O)/test_playout_latency

check-programs: check-playout-latency

.PHONY: check-playout-pitch
check-programs: check-playout-pitch
check-playout-pitch: $(O)/playout-pitch-reader
	python3 tests/test_playout_pitch.py $<
# one process that reads the playout's pitch for a whole window (tests/playout-pitch.py)
$(O)/playout-pitch-reader: tests/playout_pitch_reader.c src/media.c src/shmblk.c src/media.h src/shmblk.h
	@mkdir -p $(O)
	$(CC) $(OWN_CFLAGS) -o $@ $(filter %.c,$^) -lrt

# milan-mediad -P against the spellings avb-irq.sh takes for AVB_MEDIAD_PRIO
# (validation/pb2-tsn/test-irq-napi.sh reads the same table).
.PHONY: check-fifo-prio
check-programs: check-fifo-prio
check-fifo-prio: $(O)/test_fifo_prio
	$(O)/test_fifo_prio tests/fifo-prio.txt

$(O)/test_fifo_prio: tests/test_fifo_prio.c src/milan_mediad.c src/*.h
	@mkdir -p $(O)
	$(CC) $(OWN_CFLAGS) -ffunction-sections -fdata-sections -Wl,--gc-sections -o $@ $< -lpthread

# Loaded-failure regressions exercise the production receive and publication paths.
.PHONY: check-load3967
check-programs: check-load3967
check-load3967: check-receive-trace $(O)/test_crf_stop_start $(O)/test_link_poll $(O)/test_report_names $(O)/test_trace_ring check-trace-stop
	sh tests/in-netns.sh sh -c 'ip link set lo up; ip link add veth0 type veth peer name veth1; ip link set veth0 up; ip link set veth1 up; "$$1"' _ $(O)/test_crf_stop_start
	$(O)/test_link_poll
	$(O)/test_report_names
	$(O)/test_trace_ring

.PHONY: check-receive-trace
check-receive-trace: $(O)/test_receive_trace
	$(O)/test_receive_trace

$(O)/test_crf_stop_start: tests/test_crf_stop_start.c src/crf_rx.c src/crf.c src/aaf.c src/media.c src/shmblk.c src/media_clock.c src/datapath.c src/gptp_time.c src/rxsock.c src/*.h
	@mkdir -p $(O)
	$(CC) $(OWN_CFLAGS) -o $@ $< src/crf.c src/aaf.c src/media.c src/shmblk.c src/media_clock.c src/datapath.c src/gptp_time.c src/rxsock.c -lm -lpthread -lrt

$(O)/test_receive_trace: $(O)/%: tests/%.c src/listener.c $(LISTENER_RX_SRCS) src/*.h
	@mkdir -p $(O)
	$(CC) $(OWN_CFLAGS) -o $@ $< $(LISTENER_RX_SRCS) -lm -lpthread -lrt

$(O)/test_link_poll: tests/test_link_poll.c src/milan_mediad.c src/*.h
	@mkdir -p $(O)
	$(CC) $(OWN_CFLAGS) -ffunction-sections -fdata-sections -Wl,--gc-sections -o $@ $< -lpthread

$(O)/test_report_names: tests/test_report_names.c src/milan_mediad.c src/media.c src/shmblk.c src/gptp_time.c src/audio_sim.c src/*.h
	@mkdir -p $(O)
	$(CC) $(OWN_CFLAGS) -ffunction-sections -fdata-sections -Wl,--gc-sections -o $@ $< src/media.c src/shmblk.c src/gptp_time.c src/audio_sim.c -lm -lpthread -lrt

$(O)/test_trace_ring: tests/test_trace_ring.c src/media.c src/shmblk.c src/*.h
	@mkdir -p $(O)
	$(CC) $(OWN_CFLAGS) -o $@ $< src/media.c src/shmblk.c -lpthread -lrt

.PHONY: check-trace-stop
check-trace-stop: $(O)/test_trace_stop
	$(O)/test_trace_stop
	$(O)/test_trace_stop asked

$(O)/test_trace_stop: tests/test_trace_stop.c src/media.c src/shmblk.c src/*.h
	@mkdir -p $(O)
	$(CC) $(OWN_CFLAGS) -o $@ $< src/media.c src/shmblk.c -lpthread -lrt
check-programs: check-maap-store
.PHONY: check-maap-store
check-maap-store: $(O)/test_maap_store
	$(O)/test_maap_store
$(O)/test_maap_store: tests/test_maap_store.c src/maap_store.c src/binding_log.c src/crc32.c
	@mkdir -p $(O)
	$(CC) $(OWN_CFLAGS) -o $@ $^ -lpthread

# Verify the actual worker entry points, including inherited FIFO scheduling.
.PHONY: check-worker-scheduling
check-programs: check-worker-scheduling
check-worker-scheduling: $(O)/test_worker_scheduling_1 $(O)/test_worker_scheduling_2 $(O)/test_worker_scheduling_3 \
	$(O)/test_worker_scheduling_4
	$(O)/test_worker_scheduling_1
	$(O)/test_worker_scheduling_2
	$(O)/test_worker_scheduling_3
	$(O)/test_worker_scheduling_4

$(O)/test_worker_scheduling_%: tests/test_worker_scheduling.c src/media.c src/crf_rx.c src/milan_mediad.c src/listener.c \
	src/datapath.c src/shmblk.c src/xsk.c src/*.h
	@mkdir -p $(O)
	$(CC) $(OWN_CFLAGS) -DWORKER=$* -ffunction-sections -fdata-sections -Wl,--gc-sections -o $@ $< src/datapath.c src/shmblk.c src/xsk.c -lpthread

.PHONY: check-adp-ready
.PHONY: check-ethernet-adp
check-programs: check-ethernet-adp
check-ethernet-adp: $(O)/test_ethernet_adp
	$(O)/test_ethernet_adp

$(O)/test_ethernet_adp: tests/test_ethernet_adp.c src/milan_ctrld.c $(O)/fw/adp.o
	$(CC) $(OWN_CFLAGS) -ffunction-sections -fdata-sections -Wl,--gc-sections -o $@ $< $(O)/fw/adp.o

# the ENTITY_AVAILABLEs a far side sees when it passes frames seconds after
# the local carrier returns, and after one ENTITY_DISCOVER (Milan v1.2 5.6.3.5.3, 5.6.3.5.4)
.PHONY: check-adp-link-return
check-programs: check-adp-link-return
check-adp-link-return: $(O)/test_adp_link_return
	$(O)/test_adp_link_return

$(O)/test_adp_link_return: tests/test_adp_link_return.c $(O)/fw/adp.o
	$(CC) $(OWN_CFLAGS) -o $@ $< $(O)/fw/adp.o
check-adp-ready: $(O)/milan-ctrld
	tests/run-netns-adp.sh $(O)/milan-ctrld config/entity.conf

# with SRP an output sends only while it is licensed, stops when its licence goes and starts when it is back (talker.c
# streams_of, run)
$(O)/test_talker_licence: tests/test_talker_licence.c src/talker.c src/talker.h $(addprefix src/,aaf.c crf.c pace.c servo.c talker_fifo.c media_clock.c media.c datapath.c shmblk.c gptp_time.c gptp_shm.c xsk.c loop_prof.c audio_ring.c)
	@mkdir -p $(O)
	$(CC) $(OWN_CFLAGS) -ffunction-sections -fdata-sections -Wl,--gc-sections -o $@ $(filter-out src/talker.c src/talker.h,$^) -lpthread -lm -lrt

.PHONY: check-talker-licence
check-talker-licence: $(O)/test_talker_licence
	$(O)/test_talker_licence

check-programs: check-talker-licence
