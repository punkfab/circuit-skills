#!/usr/bin/python3
"""Is each regulator's inductor and input capacitor on the side of the chip its pin is on?

  /usr/bin/python3 check_power_placement.py board.kicad_pcb [--sw-max 4] [--cap-max 3] [--json out.json]

Run it on the PLACED board, before any routing. It needs no schematic: it reads nets from the board.

  switch nodes   a net that joins an IC pad to exactly one inductor pad (ref L*) and little else.
                 Reports the pad-edge distance from the IC pin to the inductor pad, and which side of
                 the IC the pin is on against the side the inductor is on.
  supply pins    every pad of those ICs on a net named like a supply (VCC, VIN, VDD, PVIN, V5, VBUS, VBAT,
                 VSYS, 3V3): distance to the nearest capacitor pad on the same net. A pin on the IC's own
                 output rail (the far side of its inductor) is its feedback pin: listed "fb", not judged.

A regulator turned 180 degrees from what its support parts were placed for passes DRC, passes the
ratsnest check and routes (as 0.09 mm tracks the long way round the chip). It shows here as switch
pins marked ACROSS THE CHIP. fm36 (RK809 + 5 bucks) had exactly that for two
days of routing work: 5 of 5 switch nodes 8-16 mm from their inductors.

Exit status 1 when anything is over its limit.
"""
import argparse
import json
import math
import re
import sys

import pcbnew

MM = pcbnew.ToMM
SUPPLY = re.compile(r"(^|[_/+-])(VCC|VIN|VDD|PVIN|AVIN|V5|5V|VBUS|VBAT|VSYS|3V3|V3V3)", re.I)
GND = re.compile(r"^(GND|VSS|AGND|PGND|DGND)", re.I)


def box(pad):
    bb = pad.GetBoundingBox()
    return MM(bb.GetLeft()), MM(bb.GetTop()), MM(bb.GetRight()), MM(bb.GetBottom())


def gap(a, b):
    dx = max(a[0] - b[2], b[0] - a[2], 0.0)
    dy = max(a[1] - b[3], b[1] - a[3], 0.0)
    return math.hypot(dx, dy)


def mid(bx):
    return (bx[0] + bx[2]) / 2, (bx[1] + bx[3]) / 2


def compass(dx, dy):
    """Screen sense: N is smaller y."""
    if abs(dx) >= abs(dy):
        return "E" if dx > 0 else "W"
    return "S" if dy > 0 else "N"


def faces(fp_box, pin, target):
    """True when the target lies outward from the pin: not across or behind the chip."""
    cx, cy = mid(fp_box)
    px, py = mid(pin)
    tx, ty = mid(target)
    return (px - cx) * (tx - px) + (py - cy) * (ty - py) > 0


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("board")
    ap.add_argument("--sw-max", type=float, default=4.0, help="switch pin to inductor pad, mm (default 4)")
    ap.add_argument("--cap-max", type=float, default=3.0, help="supply pin to its nearest capacitor pad, mm")
    ap.add_argument("--json")
    a = ap.parse_args()
    b = pcbnew.LoadBoard(a.board)
    nets = {}
    fbox = {}
    for f in b.GetFootprints():
        ref = f.GetReference()
        pads = [p for p in f.Pads() if p.GetNetname() or p.GetNumber()]
        if not pads:
            continue
        bs = [box(p) for p in pads]
        fbox[ref] = (min(x[0] for x in bs), min(x[1] for x in bs), max(x[2] for x in bs), max(x[3] for x in bs))
        for p in pads:
            if p.GetNetname():
                nets.setdefault(p.GetNetname(), []).append((ref, p.GetNumber(), box(p), len(pads)))
    kind = lambda ref: re.match(r"[A-Za-z]+", ref).group(0).upper() if re.match(r"[A-Za-z]+", ref) else ""
    is_ic = lambda ref, n: kind(ref) in ("U", "IC", "Q") and n >= 5
    sw, sw_ics, outputs = [], set(), set()
    for net, pp in nets.items():
        if GND.match(net):
            continue
        inductors = [q for q in pp if kind(q[0]) in ("L", "FB") and q[3] == 2]
        ics = [q for q in pp if is_ic(q[0], q[3])]
        if len({q[0] for q in inductors}) == 1 and ics and len({q[0] for q in pp}) <= 4:
            ic = min(ics, key=lambda q: gap(q[2], inductors[0][2]))
            d = min(gap(q[2], inductors[0][2]) for q in ics)
            ib = inductors[0][2]
            c0, p0, i0 = mid(fbox[ic[0]]), mid(ic[2]), mid(ib)
            facing = faces(fbox[ic[0]], ic[2], ib)
            sw.append(dict(net=net, ic=ic[0], pin=ic[1], inductor=inductors[0][0], mm=round(d, 2),
                           pin_side=compass(p0[0] - c0[0], p0[1] - c0[1]),
                           inductor_side=compass(i0[0] - c0[0], i0[1] - c0[1]), facing=facing,
                           ok=d <= a.sw_max and facing))
            sw_ics.add(ic[0])
            ind_ref = inductors[0][0]                # the net on the inductor's other pad is this IC's output
            for onet, opp in nets.items():
                if onet != net and any(q[0] == ind_ref for q in opp):
                    outputs.add((ic[0], onet))
    caps = []
    for net, pp in nets.items():
        if GND.match(net) or not SUPPLY.search(net):
            continue
        cc = [q for q in pp if kind(q[0]) == "C" and q[3] == 2]
        for q in pp:
            if q[0] in sw_ics and is_ic(q[0], q[3]):
                if not cc:
                    caps.append(dict(net=net, ic=q[0], pin=q[1], cap=None, mm=None, ok=False))
                    continue
                c = min(cc, key=lambda k: gap(q[2], k[2]))
                d = gap(q[2], c[2])
                fb = (q[0], net) in outputs          # the IC's own output: this pin is its feedback / sense
                caps.append(dict(net=net, ic=q[0], pin=q[1], cap=c[0], mm=round(d, 2), feedback=fb,
                                 ok=fb or d <= a.cap_max))
    bad = 0
    print(f"switch nodes (limit {a.sw_max} mm, inductor outward from its pin):")
    for r in sorted(sw, key=lambda r: (r["ic"], r["net"])):
        bad += not r["ok"]
        print(f"  {'ok ' if r['ok'] else 'BAD'} {r['net']:16s} {r['ic']}.{r['pin']:<4s} on {r['pin_side']} -> "
              f"{r['inductor']:5s} to the {r['inductor_side']}  {r['mm']:6.2f} mm"
              + ("" if r["facing"] else "   ACROSS THE CHIP"))
    if not sw:
        print("  none found (no net joins an IC pad to a single inductor)")
    print(f"supply pins of those ICs to their nearest capacitor (limit {a.cap_max} mm):")
    for r in sorted(caps, key=lambda r: (r["ic"], r["net"], r["pin"])):
        bad += not r["ok"]
        where = f"{r['cap']:5s} {r['mm']:6.2f} mm" if r["cap"] else "no capacitor on this net"
        tag = "fb " if r.get("feedback") else ("ok " if r["ok"] else "BAD")
        print(f"  {tag} {r['net']:16s} {r['ic']}.{r['pin']:<4s} {where}")
    print(f"{bad} over the limits" if bad else "all within the limits")
    if a.json:
        json.dump(dict(switch=sw, supply=caps), open(a.json, "w"), indent=1)
    sys.stdout.flush()
    return 1 if bad else 0


if __name__ == "__main__":
    import os
    rc = main()
    os._exit(rc)          # pcbnew's wrappers can crash the interpreter on normal exit
