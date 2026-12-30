#!/bin/sh
# Host checks for a branch before a build or merge.
# Usage: PATCHED_KERNEL=/path/to/patched/linux FLEXPTP_TREE=/path/to/flexptp BR_SRC=/path/to/buildroot tools/local-ci.sh [--part PART] [BASE]
# The checks are in three parts of about equal time, and CI runs each as a job of its own (docs/developer/ci.md).
# Without --part, all of them run, in this order. tools/test_local_ci_parts.py: each check is in exactly one part.
# FLEXPTP_TREE is a clone of the flexPTP fork that holds the pinned revision.
# BR_SRC is a Buildroot checkout at buildroot.pin: only its Kconfig runs, on each defconfig.
# CI_OUTPUT_DIR optionally names a new directory for retained test receipts.
# Root-only fixtures use noninteractive sudo when invoked without root.
set -eu
PARTS='scripts kernel media'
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
PATCHED_KERNEL=${PATCHED_KERNEL:?set PATCHED_KERNEL to the NCM/UAC2-patched kernel source}
[ -f "$PATCHED_KERNEL/drivers/usb/gadget/u_ms_os_20.h" ] || {
    echo "missing NCM serializer in PATCHED_KERNEL=$PATCHED_KERNEL" >&2
    exit 1
}
FLEXPTP_TREE=${FLEXPTP_TREE:?set FLEXPTP_TREE to a clone of the flexPTP fork (br2-external/package/flexptp-gptp/flexptp.pin)}
BR_SRC=${BR_SRC:?set BR_SRC to a Buildroot checkout at buildroot.pin}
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

# the version gate, the build's and the documents' tools, the board scripts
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
    sh validation/pb2-tsn/selftest.sh
}

# the patched kernel tree, the PHY, the packet filters
part_kernel() {
    python3 validation/pb2-tsn/test-cpsw-q8.py "$PATCHED_KERNEL"
    python3 validation/pb2-tsn/test-q8-lifecycle.py "$PATCHED_KERNEL"
    python3 validation/pb2-tsn/test-cbs-restore.py "$PATCHED_KERNEL"
    python3 validation/pb2-tsn/test-q8-regdump.py "$PATCHED_KERNEL"
    python3 validation/pb2-tsn/test-q8-patch-prefix.py "$PATCHED_KERNEL"
    python3 validation/pb2-tsn/test-napi-dump.py "$PATCHED_KERNEL"
    python3 validation/pb2-tsn/test-ale-classifier.py "$PATCHED_KERNEL" "$CI_OUTPUT_DIR/ale-classifier"
    python3 validation/pb2-tsn/test-cpsw-strict.py "$PATCHED_KERNEL"
    python3 validation/pb2-tsn/test-cpsw-lifecycle.py "$PATCHED_KERNEL"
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

# flexPTP, USB, milan-linux, the telemetry and the control relay
part_media() {
    python3 tools/test_flexptp.py "$FLEXPTP_TREE" "$CI_OUTPUT_DIR/flexptp"
    sh validation/usb-ncm/selftest.sh "$PATCHED_KERNEL" "$CI_OUTPUT_DIR/usb-ncm"
    cc -std=c11 -O2 -Wall -Wextra -Werror -I"$PATCHED_KERNEL/drivers/usb/gadget/function" \
        validation/pb2-tsn/test-uac-diag.c -o "$CI_OUTPUT_DIR/test-uac-diag"
    "$CI_OUTPUT_DIR/test-uac-diag"
    cc -std=gnu11 -O2 -Wall -Wextra -Werror -Imilan-linux/src milan-linux/tests/test_pace.c -o "$CI_OUTPUT_DIR/test_pace"
    "$CI_OUTPUT_DIR/test_pace"
    cc -std=gnu11 -O2 -Wall -Wextra -Werror -Imilan-linux/src milan-linux/tests/test_usb_missed.c \
        milan-linux/src/usb_missed.c -o "$CI_OUTPUT_DIR/test_usb_missed"
    "$CI_OUTPUT_DIR/test_usb_missed"
    # the loops' profile and its settings line, with diagnostics on and off
    make -C milan-linux O="$CI_OUTPUT_DIR/loop-prof" check-loop-prof
    make -C milan-linux/telemetry O="$CI_OUTPUT_DIR/telemetry" check
    make -C milan-linux/board-clock O="$CI_OUTPUT_DIR/board-clock" check
    # the PHC's measurement builds with Linux headers from before 6.12 too, and asks for the same clock
    make -C milan-linux O="$CI_OUTPUT_DIR/ptp" check-gptp-headers
    # the received samples' decode: its values, its bounds, and vectorized on arm64. GitHub's job installs
    # an arm64 emulator and runs that object too; REQUIRE_ARM64_RUN=1 makes the run a must, AARCH64_RUN names another
    make -C milan-linux O="$CI_OUTPUT_DIR/milan-linux-decode" check-aaf-decode check-aaf-decode-arm64
    # milan-linux's playout unit tests: a virtual clock, and ThreadSanitizer on real threads,
    # which must be present; no milan-fpga tree and no network namespace needed
    mkdir "$CI_OUTPUT_DIR/milan-linux"
    make -C milan-linux O="$CI_OUTPUT_DIR/milan-linux" REQUIRE_TSAN=1 check-playout-sampling check-playout-drain \
        check-playout-backoff check-playout-attach check-playout-attach-race check-playout-latency check-playout-pitch \
        check-playout-retry check-playout-gate check-playout-gate-race check-playout-stress check-playout-asm \
        check-playout-torn check-playout-publish check-playout-horizon check-playout-map check-listener-rx \
        check-listener-lock check-listener-isolation check-receive-trace check-playout-stretch \
        check-audio-sim-pitch check-audio-sim-pitch-race
    # the record that the media threads keep of each pass, what the main thread makes of it, and what it costs them
    make -C milan-linux O="$CI_OUTPUT_DIR/milan-linux" check-media-tm check-tm-writer check-tm-save check-talker-step check-listener-tm
    # socket mode's check of the talker's fallback NAPI thread on a fake netdev family, and the talker's hold; no
    # milan-fpga tree and no network namespace needed either
    make -C milan-linux O="$CI_OUTPUT_DIR/milan-linux" check-loops check-loops-fallback check-talker-hold
    # the journals of other entity models and the Identify button: built with the firmware's own sources, the
    # milan-fpga tree at its pin, which is fetched into milan-linux/.milan-fpga unless it is there already
    sh milan-linux/tools/fetch-milan-fpga.sh
    JOURNAL_TEST_DIR="$CI_OUTPUT_DIR" make -C milan-linux O="$CI_OUTPUT_DIR/milan-linux" check-journal check-identify
    # with that tree, milan-mediad itself on a veth pair: its media telemetry and the telemetry page, in each mode
    make -C milan-linux O="$CI_OUTPUT_DIR/milan-linux" check-media-tm-live
    python3 validation/pb2-tsn/test-eight-channel-routes.py
    python3 validation/pb2-tsn/test-uac-completion-hooks.py "$PATCHED_KERNEL/drivers/usb/gadget/function/u_audio.c" "$CI_OUTPUT_DIR/uac-hooks"
    python3 validation/host-linux/test_host_kit.py
    # the USB audio A/B reader and grader on synthetic captures: closure under mutation, attribution, regressions
    bash validation/usb-audio-ab/test/run.sh "$CI_OUTPUT_DIR/usb-audio-ab"
    # the loops' 10 s lines and a whole run read by #179's gate, in the environment milan-linux's make check gives them
    # (it exports AVB_DIAGNOSTICS=1 to every recipe), which this list does not run
    AVB_DIAGNOSTICS=1 make -C milan-linux O="$CI_OUTPUT_DIR/milan-linux" check-prof-log check-prof-log-run
    python3 tools/test_go_toolchain.py
    sh host/telemetry/check.sh "$CI_OUTPUT_DIR/telemetry-launcher"
    python3 validation/control-relay/test_verifiers.py --output "$CI_OUTPUT_DIR/relay-verifiers"
    as_root unshare -nm python3 validation/control-relay/test_netns.py --output "$CI_OUTPUT_DIR/relay-netns"
}

for part in $run; do
    "part_$part"
done
