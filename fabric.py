#!/usr/bin/env python3
"""Intent-based EVPN/VXLAN leaf-spine generator (pre-sales DC design accelerator).

  python fabric.py intent.yaml -o build/
Produces per-device configs (Jinja2), ip_plan.csv, and topology.mmd (Mermaid diagram for the proposal).
Validates intent first: pool capacity, VLAN/VNI uniqueness, gateway syntax, ASN ranges.
Generated NX-OS style config is a starting point - always validate in a lab (EVE-NG/CML) before customer use.
"""
import argparse, csv, ipaddress, sys
from datetime import datetime
from pathlib import Path

import yaml
from jinja2 import Environment, FileSystemLoader, StrictUndefined


class IntentError(Exception):
    pass


def validate(i: dict) -> None:
    errs = []
    n_sp, n_lf = i["spine"]["count"], i["leaf"]["count"]
    p2p = ipaddress.ip_network(i["underlay"]["p2p_pool"]); lo = ipaddress.ip_network(i["underlay"]["loopback_pool"])
    if n_sp * n_lf * 2 > p2p.num_addresses:
        errs.append(f"p2p pool {p2p} too small for {n_sp * n_lf} links (/31 each)")
    if n_sp + n_lf > lo.num_addresses - 2:
        errs.append(f"loopback pool {lo} too small")
    seen_vlan, seen_vni = set(), set()
    for t in i["tenants"]:
        if t["vrf_vni"] in seen_vni: errs.append(f"duplicate VNI {t['vrf_vni']}")
        seen_vni.add(t["vrf_vni"])
        for v in t["vlans"]:
            if not 2 <= v["id"] <= 4094: errs.append(f"VLAN {v['id']} out of range")
            if v["id"] in seen_vlan: errs.append(f"duplicate VLAN {v['id']}")
            if v["vni"] in seen_vni: errs.append(f"duplicate VNI {v['vni']}")
            seen_vlan.add(v["id"]); seen_vni.add(v["vni"])
            try: ipaddress.ip_interface(v["gateway"])
            except ValueError: errs.append(f"bad gateway {v['gateway']}")
    if i["spine"]["asn"] >= i["leaf"]["asn_base"]: errs.append("leaf asn_base should be above spine ASN")
    if errs:
        raise IntentError("\n  - ".join(["Intent validation failed:"] + errs))


def build_model(i: dict) -> list:
    p2p = ipaddress.ip_network(i["underlay"]["p2p_pool"]).subnets(new_prefix=31)
    loops = ipaddress.ip_network(i["underlay"]["loopback_pool"]).hosts()
    spines = [dict(name=f"{i['fabric']}-SPINE{n+1}", role="spine", asn=i["spine"]["asn"], loopback=str(next(loops)), links=[])
              for n in range(i["spine"]["count"])]
    leaves = [dict(name=f"{i['fabric']}-LEAF{n+1}", role="leaf", asn=i["leaf"]["asn_base"] + n, loopback=str(next(loops)), links=[])
              for n in range(i["leaf"]["count"])]
    for sp in spines:
        for lf in leaves:  # full mesh
            a, b = _pair(next(p2p))
            sp["links"].append(dict(peer=lf["name"], local_ip=a, peer_ip=b, peer_asn=lf["asn"]))
            lf["links"].append(dict(peer=sp["name"], local_ip=b, peer_ip=a, peer_asn=sp["asn"]))
    return spines + leaves


def _pair(net31):
    base = int(net31.network_address)
    return str(ipaddress.ip_address(base)), str(ipaddress.ip_address(base + 1))


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("intent"); ap.add_argument("-o", "--out", default="build")
    a = ap.parse_args()
    intent = yaml.safe_load(Path(a.intent).read_text())
    try:
        validate(intent)
    except IntentError as e:
        sys.exit(str(e))
    devices = build_model(intent)
    env = Environment(loader=FileSystemLoader(Path(__file__).parent / "templates"), undefined=StrictUndefined, trim_blocks=True, lstrip_blocks=True)
    out = Path(a.out); out.mkdir(exist_ok=True)
    ts = datetime.now().strftime("%Y-%m-%d %H:%M")
    for d in devices:
        (out / f"{d['name']}.cfg").write_text(env.get_template(f"{d['role']}.j2").render(d=d, tenants=intent["tenants"], ts=ts))
    with open(out / "ip_plan.csv", "w", newline="") as f:
        w = csv.writer(f); w.writerow(["device", "role", "asn", "loopback0", "interface", "ip", "peer"])
        for d in devices:
            w.writerow([d["name"], d["role"], d["asn"], d["loopback"], "", "", ""])
            for n, l in enumerate(d["links"], 1):
                w.writerow([d["name"], d["role"], d["asn"], "", f"Eth1/{n}", f"{l['local_ip']}/31", l["peer"]])
    mm = ["graph TD"] + [f"  {s['name']} --- {l['peer']}" for s in devices if s["role"] == "spine" for l in s["links"]]
    (out / "topology.mmd").write_text("\n".join(mm) + "\n")
    print(f"Generated {len(devices)} device configs + ip_plan.csv + topology.mmd in {out}/")


if __name__ == "__main__":
    main()
