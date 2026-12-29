# SPDX-License-Identifier: Apache-2.0
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from drawio_lib import Diagram  # noqa: E402
"""The software on the board, top to bottom: scripts, daemons, kernel, hardware."""

d = Diagram("software-stack", 900, 430)
d.box("init", "Boot and admission scripts: S05avb-link, S07avb-early, S95avb, S99bootgood", 20, 20, 860, 50, "note")
d.box("media", "milan-mediad<br>AAF and CRF streams", 20, 110, 200, 70, "board")
d.box("gptp", "flexptpd<br>gPTP end station", 240, 110, 200, 70, "board")
d.box("ctrl", "milan-ctrld<br>ADP, ACMP, AECP, MAAP", 460, 110, 200, 70, "board")
d.box("relay", "control relay<br>AVDECC + filtered IP", 680, 110, 200, 70, "board")
d.box("uac2", "UAC2 gadget<br>32 x 32 audio", 20, 230, 200, 70, "kernel")
d.box("cpsw", "CPSW3G driver + BSP patches: eth0<br>strict queues, CBS, admission gate", 240, 230, 420, 70, "kernel")
d.box("ncm", "NCM gadget: usb0<br>at most 50 Mb/s", 680, 230, 200, 70, "kernel")
d.box("hw", "AM6254 (4 x Cortex-A53)   |   DP83867 PHY on eth0   |   USB-C in device role", 20, 350, 860, 50, "plain")
d.arrow("init", "ctrl", "starts")
d.arrow("media", "uac2")
d.arrow("media", "cpsw", extra="exitX=0.9;exitY=1;entryX=0.05;entryY=0;")
d.arrow("gptp", "cpsw")
d.arrow("ctrl", "cpsw")
d.arrow("relay", "ncm")
d.arrow("relay", "cpsw", extra="exitX=0.1;exitY=1;entryX=0.95;entryY=0;")
d.write(__file__)
