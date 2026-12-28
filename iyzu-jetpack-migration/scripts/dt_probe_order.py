#!/usr/bin/env python3
"""Show the child-node order an overlay produces in the MERGED device tree (the order the kernel probes
I2C children in), and optionally prove two overlays differ only in that order.

fdtoverlay (and UEFI on Jetson) add an overlay's child nodes in REVERSE source order. A driver whose
first node resets a shared deserializer (e-con GMSL: PHY_A -> "Issuing CHIP reset for Deserializer")
then probes last and breaks the other cameras at stream-on. See references/10-hw-debugging.md section 3.

  # merged order under every node whose name matches --parent-match
  dt_probe_order.py --base <base.dtb> --dtbo <overlay.dtbo> --parent-match tca954
  # old vs new overlay: order per parent + remote-endpoint links compared by node PATH (phandles differ)
  dt_probe_order.py --base <base.dtb> --dtbo <old.dtbo> --compare <new.dtbo> --parent-match tca954

Needs fdtoverlay and dtc on PATH (or --fdtoverlay/--dtc). Exit 0 = links identical (or no --compare),
1 = links differ, 2 = tool error.
"""
import argparse
import json
import os
import re
import subprocess
import sys
import tempfile


def merged_dts(base, dtbo, fdtoverlay, dtc, tmp):
    out = os.path.join(tmp, os.path.basename(dtbo) + '.merged.dtb')
    subprocess.run([fdtoverlay, '-i', base, '-o', out, dtbo], check=True, capture_output=True)
    return subprocess.run([dtc, '-q', '-I', 'dtb', '-O', 'dts', out], check=True,
                          capture_output=True, text=True).stdout


def parse(dts):
    """Return (children: {parent_path: [child names in order]}, links: sorted [(endpoint_path, target_path)])."""
    path, children, ph, refs = [], {}, {}, []
    for line in dts.split('\n'):
        s = line.strip()
        m = re.match(r'([^\s]+) \{$', s)
        if m:
            parent = '/' + '/'.join(path[1:])
            children.setdefault(parent, []).append(m.group(1))
            path.append(m.group(1))
            continue
        if s == '};':
            path.pop()
            continue
        here = '/' + '/'.join(path[1:])
        m = re.match(r'phandle = <(0x[0-9a-f]+)>;', s)
        if m:
            ph[m.group(1)] = here
        m = re.match(r'remote-endpoint = <(0x[0-9a-f]+)>;', s)
        if m:
            refs.append((here, m.group(1)))
    links = sorted((a, ph.get(r, 'UNRESOLVED ' + r)) for a, r in refs)
    return children, links


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument('--base', required=True)
    ap.add_argument('--dtbo', required=True)
    ap.add_argument('--compare', help='second overlay: compare order and endpoint links')
    ap.add_argument('--parent-match', default='i2c', help='regex on the parent node path (default: i2c)')
    ap.add_argument('--fdtoverlay', default='fdtoverlay')
    ap.add_argument('--dtc', default='dtc')
    ap.add_argument('--json')
    a = ap.parse_args()
    rx = re.compile(a.parent_match)
    res = {}
    try:
        with tempfile.TemporaryDirectory() as tmp:
            for tag, f in (('dtbo', a.dtbo), ('compare', a.compare)):
                if f:
                    res[tag] = parse(merged_dts(a.base, f, a.fdtoverlay, a.dtc, tmp))
    except (subprocess.CalledProcessError, FileNotFoundError) as e:
        print('ERROR: %s %s' % (e, getattr(e, 'stderr', '') or ''), file=sys.stderr)
        return 2
    report = {'base': a.base, 'overlays': {}}
    for tag, (children, links) in res.items():
        order = {p: c for p, c in children.items() if rx.search(p) and not p.endswith('/ports') and any('@' in x for x in c)}
        report['overlays'][tag] = {'file': a.dtbo if tag == 'dtbo' else a.compare, 'order': order,
                                   'endpoint_links': len(links)}
        print('== %s (%s)' % (tag, report['overlays'][tag]['file']))
        for p, c in sorted(order.items()):
            print('  %s: %s' % (p, ' '.join(c)))
    rc = 0
    if 'compare' in res:
        same = res['dtbo'][1] == res['compare'][1]
        report['endpoint_links_identical_by_path'] = same
        print('endpoint links: %d vs %d, identical by path: %s'
              % (len(res['dtbo'][1]), len(res['compare'][1]), same))
        if not same:
            rc = 1
            for x in sorted(set(res['dtbo'][1]) ^ set(res['compare'][1]))[:20]:
                print('  differs:', x)
    if a.json:
        with open(a.json, 'w') as fh:
            json.dump(report, fh, indent=2)
    return rc


if __name__ == '__main__':
    sys.exit(main())
