#!/bin/sh
# Host checks for a branch before a build or merge.
# Usage: PATCHED_KERNEL=/path/to/patched/linux FLEXPTP_TREE=/path/to/flexptp BR_SRC=/path/to/buildroot tools/local-ci.sh [--part PART] [BASE]
# The checks are in parts, and CI runs each as a job of its own (docs/developer/ci.md#the-parts-of-make-check).
# Without --part, all of them run, in this order. tools/test_local_ci_parts.py: each check is in exactly one part.
# tools/test_every_check_runs.py: each test of the tree is in one of them, or is named there with the reason why not.
# FLEXPTP_TREE is a clone of the flexPTP fork that holds the pinned revision.
# BR_SRC is a Buildroot checkout at buildroot.pin: only its Kconfig runs, on each defconfig.
# TIMING_CPUS optionally names CPUs for the part timing, a list as taskset -c takes it. Nothing else must run on them:
# the part's checks refuse CPUs that wake them up too late.
# CI_OUTPUT_DIR optionally names a new directory for retained test receipts.
# Root-only fixtures use noninteractive sudo when invoked without root.
set -eu
PARTS='scripts board kernel media programs control streams timing'
run=$PARTS
if [ "${1:-}" = --part ]; then
    run=${2:?"--part takes one of: $PARTS"}
    case " $PARTS " in
    *" $run "*) shift 2 ;;
    *) echo "$0: no part '$run'; the parts are: $PARTS" >&2; exit 2 ;;
    esac
fi
BASE=${1:-origin/main}
cd "$(dirname "$0")/.."
# asked for before the first check, and only by the parts that read them
case " $run " in *' kernel '* | *' media '*)
    PATCHED_KERNEL=${PATCHED_KERNEL:?set PATCHED_KERNEL to the NCM/UAC2-patched kernel source}
    [ -f "$PATCHED_KERNEL/drivers/usb/gadget/u_ms_os_20.h" ] || {
        echo "missing NCM serializer in PATCHED_KERNEL=$PATCHED_KERNEL" >&2
        exit 1
    }
esac
case " $run " in *' media '*)
    FLEXPTP_TREE=${FLEXPTP_TREE:?set FLEXPTP_TREE to a clone of the flexPTP fork (br2-external/package/flexptp-gptp/flexptp.pin)}
esac
case " $run " in *' scripts '*)
    BR_SRC=${BR_SRC:?set BR_SRC to a Buildroot checkout at buildroot.pin}
esac
if [ -n "${CI_OUTPUT_DIR:-}" ]; then
    mkdir "$CI_OUTPUT_DIR"
else
    CI_OUTPUT_DIR=$(mktemp -d "${TMPDIR:-/tmp}/bsp-local-ci.XXXXXX")
fi
CI_OUTPUT_DIR=$(CDPATH= cd -- "$CI_OUTPUT_DIR" && pwd)
echo "Local CI receipts: $CI_OUTPUT_DIR"
as_root() {
    if [ "$(id -u)" -eq 0 ]; then
        "$@"
    else
        sudo -n "$@"
    fi
}

# the version gate, the build's and the documents' tools
part_scripts() {
    python3 tools/version.py check --base "$BASE"
    python3 tools/check_board_confs.py
    sh tools/check-tdm8-env.sh
    python3 tools/test_version.py
    python3 tools/test_provision.py
    python3 tools/test_runtime_cleanup.py
    python3 tools/test_kernel_fetch.py
    python3 tools/test_qemu_smoke.py
    python3 tools/test_install_kernel_modules.py
    python3 validation/pb2-tsn/test-board-findings.py
    python3 validation/pb2-tsn/test-margin-gate.py
    python3 tools/test_boot_tree.py
    python3 tools/test_sk_rootfs_check.py
    python3 tools/test_makefile.py
    python3 tools/test_local_ci_parts.py
    python3 tools/test_every_check_runs.py
    python3 tools/test_fetch_milan_fpga.py
    python3 tools/test_release_guard.py
    python3 tools/test_release_packages.py
    python3 tools/test_dev_piece.py
    python3 tools/test_build_receipt.py
    python3 tools/test_package_hashes.py
    python3 tools/test_check_image_files.py
    python3 tools/check_image_files.py config br2-external/configs/*_defconfig
    sh tools/test-check-host-python.sh "$BR_SRC" "$CI_OUTPUT_DIR/host-python"
    python3 tools/test_check_privacy.py
    as_root python3 tools/test_growrootfs.py
    python3 tools/test_doc_checks.py
    python3 tools/check_doc_links.py
    python3 tools/check_doc_style.py
    python3 tools/check_doc_placeholders.py
    python3 validation/pb2-tsn/test-linkpol-dt.py "$CI_OUTPUT_DIR/linkpol-dt"
    python3 validation/pb2-tsn/test-built-dtb.py "$CI_OUTPUT_DIR/built-dtb"
    python3 validation/pb2-tsn/test-phy-dt.py "$CI_OUTPUT_DIR/phy-dt"
}

# the board scripts, on stand-ins for the board
part_board() {
    sh validation/pb2-tsn/selftest.sh
    # gPTP's packets through the board's own filters and queues, on a veth pair
    bash validation/pb2-tsn/test-avb-egress.sh
    # avb.env's cushion rides a host's gap of 2 ms, and avb-shaper.sh reads the port's strict mode in one go
    sh validation/pb2-tsn/test-cushion.sh
    sh validation/pb2-tsn/test-strict-snapshot.sh
}

# the patched kernel tree, the PHY, the packet filters
part_kernel() {
    python3 validation/pb2-tsn/test-cpsw-q8.py "$PATCHED_KERNEL"
    python3 validation/pb2-tsn/test-q8-lifecycle.py "$PATCHED_KERNEL"
    python3 validation/pb2-tsn/test-cbs-restore.py "$PATCHED_KERNEL"
    python3 validation/pb2-tsn/test-q8-cmdline.py "$PATCHED_KERNEL" res/kernel/bosphorus_am62x_defconfig
    python3 validation/pb2-tsn/test-q8-regdump.py "$PATCHED_KERNEL"
    python3 validation/pb2-tsn/test-q8-patch-prefix.py "$PATCHED_KERNEL"
    python3 validation/pb2-tsn/test-napi-dump.py "$PATCHED_KERNEL"
    python3 validation/pb2-tsn/test-ale-classifier.py "$PATCHED_KERNEL" "$CI_OUTPUT_DIR/ale-classifier"
    python3 validation/pb2-tsn/test-cpsw-strict.py "$PATCHED_KERNEL"
    python3 validation/pb2-tsn/test-cpsw-lifecycle.py "$PATCHED_KERNEL"
    python3 validation/pb2-tsn/test-cpsw-prio-default.py "$PATCHED_KERNEL"
    python3 validation/pb2-tsn/test-cpsw-rx-port.py "$PATCHED_KERNEL"
    python3 validation/pb2-tsn/test-cpsw-rx-cut.py "$PATCHED_KERNEL"
    python3 validation/pb2-tsn/test-pmic-irq-ack.py "$PATCHED_KERNEL" "$CI_OUTPUT_DIR/pmic-irq-ack"
    python3 validation/pb2-tsn/test-sk-phy-int-output.py "$PATCHED_KERNEL" "$CI_OUTPUT_DIR/sk-phy-int-output"
    python3 validation/pb2-tsn/test-dp83867-mdio-check.py "$PATCHED_KERNEL" "$CI_OUTPUT_DIR/dp83867-mdio-check"
    python3 validation/pb2-tsn/test-boot-training.py "$PATCHED_KERNEL"
    python3 validation/pb2-tsn/test-dp83867-id-check.py "$PATCHED_KERNEL" "$CI_OUTPUT_DIR/dp83867-id-check"
    python3 validation/pb2-tsn/test-rtl8211f.py "$PATCHED_KERNEL" "$CI_OUTPUT_DIR/rtl8211f"
    python3 validation/pb2-tsn/test-rtl8211f-poll.py "$PATCHED_KERNEL" "$CI_OUTPUT_DIR/rtl8211f-poll"
    python3 tools/test_dt_schema.py
    python3 validation/pb2-tsn/test-dt-schema.py "$PATCHED_KERNEL" "$CI_OUTPUT_DIR/dt-schema"
    python3 validation/pb2-tsn/test-mdio-manual-timing.py "$PATCHED_KERNEL" "$CI_OUTPUT_DIR/mdio-manual-timing"
    sh validation/pb2-tsn/test-bridge-identify.sh
    python3 validation/pb2-tsn/test-management.py
    python3 validation/pb2-tsn/test-prio-bpf.py
    python3 validation/pb2-tsn/test-nft-kernel.py "$PATCHED_KERNEL" "$CI_OUTPUT_DIR/nft-kernel"
}

# flexPTP, USB, the telemetry and the control relay
part_media() {
    python3 tools/test_flexptp.py "$FLEXPTP_TREE" "$CI_OUTPUT_DIR/flexptp"
    # single functions of that patched source against stubs: they break when a new pin changes what they call
    sh validation/gptp-ascapable/run.sh "$CI_OUTPUT_DIR/flexptp/patched" "$CI_OUTPUT_DIR/test-pdelay"
    python3 validation/pb2-tsn/test-phc-step.py "$CI_OUTPUT_DIR/flexptp/patched"
    python3 validation/pb2-tsn/test-initial-phase.py "$CI_OUTPUT_DIR/flexptp/patched"
    python3 validation/pb2-tsn/test-announce-clock.py "$CI_OUTPUT_DIR/flexptp/patched"
    sh validation/usb-ncm/selftest.sh "$PATCHED_KERNEL" "$CI_OUTPUT_DIR/usb-ncm"
    cc -std=c11 -O2 -Wall -Wextra -Werror -I"$PATCHED_KERNEL/drivers/usb/gadget/function" \
        validation/pb2-tsn/test-uac-diag.c -o "$CI_OUTPUT_DIR/test-uac-diag"
    "$CI_OUTPUT_DIR/test-uac-diag"
    make -C milan-linux/telemetry O="$CI_OUTPUT_DIR/telemetry" check
    make -C milan-linux/board-clock O="$CI_OUTPUT_DIR/board-clock" check
    python3 validation/pb2-tsn/test-eight-channel-routes.py
    python3 validation/pb2-tsn/test-uac-completion-hooks.py "$PATCHED_KERNEL/drivers/usb/gadget/function/u_audio.c" "$CI_OUTPUT_DIR/uac-hooks"
    python3 validation/host-linux/test_host_kit.py
    # the USB audio A/B reader and grader on synthetic captures: closure under mutation, attribution, regressions
    bash validation/usb-audio-ab/test/run.sh "$CI_OUTPUT_DIR/usb-audio-ab"
    python3 tools/test_go_toolchain.py
    sh host/telemetry/check.sh "$CI_OUTPUT_DIR/telemetry-launcher"
    python3 validation/control-relay/test_verifiers.py --output "$CI_OUTPUT_DIR/relay-verifiers"
    as_root unshare -nm python3 validation/control-relay/test_netns.py --output "$CI_OUTPUT_DIR/relay-netns"
}

# milan-linux's test programs: no network and no other process. ThreadSanitizer must be present.
# An arm64 emulator runs the received samples' decode as the board has it: REQUIRE_ARM64_RUN=1 makes that run a must
part_programs() {
    sh milan-linux/tools/fetch-milan-fpga.sh --with-submodules
    mkdir "$CI_OUTPUT_DIR/programs"
    JOURNAL_TEST_DIR="$CI_OUTPUT_DIR" make -C milan-linux -j4 O="$CI_OUTPUT_DIR/programs" REQUIRE_TSAN=1 check-programs
    # the PHC's measurement builds with Linux headers from before 6.12 too, and asks for the same clock
    make -C milan-linux O="$CI_OUTPUT_DIR/ptp" check-gptp-headers
}

# milan-linux's daemons on links of their own: what a controller and the bridges see
part_control() {
    sh milan-linux/tools/fetch-milan-fpga.sh --with-submodules
    make -C milan-linux -j4 O="$CI_OUTPUT_DIR/control" daemon-tests
    make -C milan-linux O="$CI_OUTPUT_DIR/control" check-control
}

# the same daemons' streams, and the board observer
part_streams() {
    sh milan-linux/tools/fetch-milan-fpga.sh --with-submodules
    make -C milan-linux -j4 O="$CI_OUTPUT_DIR/streams" daemon-tests "$CI_OUTPUT_DIR/streams/test_xdp_steer"
    make -C milan-linux O="$CI_OUTPUT_DIR/streams" check-streams
    # the AF_XDP steering program, in the kernel: root's, on what this user has built
    as_root make -C milan-linux O="$CI_OUTPUT_DIR/streams" check-xdp
    make -C milan-obs O="$CI_OUTPUT_DIR/milan-obs" test
}

# the tests that the host may refuse, because its CPUs wake up too late (milan-linux/tests/host_ready.py)
part_timing() {
    sh milan-linux/tools/fetch-milan-fpga.sh --with-submodules
    make -C milan-linux -j4 O="$CI_OUTPUT_DIR/timing" daemon-tests
    sh tools/on-cpus.sh "${TIMING_CPUS:-}" make -C milan-linux O="$CI_OUTPUT_DIR/timing" check-timing
}

for part in $run; do
    "part_$part"
done
