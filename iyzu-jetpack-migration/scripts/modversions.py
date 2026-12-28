#!/usr/bin/env python3
"""Compare symbol CRCs (MODVERSIONS __versions sections) between module sets and Module.symvers.

  modversions.py --symvers <kernel>/Module.symvers [--symvers more] --ko a.ko b.ko ... [--objcopy X]
Reports, for every CRC each module imports, whether the provider CRC (from the given Module.symvers
files or other given modules' exports) matches. Used to check that modules built against a locally
rebuilt kernel tree are CRC-compatible with the kernel/modules that will actually be flashed.
"""
import argparse, json, struct, subprocess, sys, tempfile
from pathlib import Path

def versions(ko, objcopy):
    # objcopy may replace or delete its output file (e.g. empty section): use a private dir and read by path
    with tempfile.TemporaryDirectory() as td:
        outp = Path(td) / 'versions.bin'
        subprocess.run([objcopy, '-O', 'binary', '--only-section=__versions', str(ko), str(outp)], check=True, capture_output=True)
        data = outp.read_bytes() if outp.exists() else b''
    out = {}
    # Variable-length layout (Ubuntu/Canonical kernels, e.g. 6.8.12-*-tegra noble):
    #   struct { u32 next; u32 crc; char name[]; }  where next = entry size (4-byte aligned)
    i, ok = 0, True
    while i + 8 <= len(data):
        nxt, crc = struct.unpack_from('<II', data, i)
        if nxt < 9 or i + nxt > len(data) or nxt % 4:
            # trailing padding/garbage after the last entry is acceptable; anything else is not this layout
            ok = len(data) - i < 9 or not data[i:].strip(b'\0')
            break
        try:
            name = data[i + 8:i + nxt].split(b'\0')[0].decode()
        except UnicodeDecodeError:
            ok = False
            break
        out[name] = crc
        i += nxt
    if ok and out:
        return out
    out = {}
    for i in range(0, len(data) - 63, 64):  # upstream: struct modversion_info { unsigned long crc; char name[56]; }
        crc = struct.unpack_from('<Q', data, i)[0]
        name = data[i + 8:i + 64].split(b'\0')[0].decode(errors='replace')
        if name:
            out[name] = crc & 0xffffffff
    return out

def symvers(p):
    d = {}
    for l in Path(p).read_text().splitlines():
        f = l.split('\t')
        if len(f) >= 2:
            d[f[1]] = int(f[0], 16)
    return d

ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
ap.add_argument('--symvers', action='append', default=[]); ap.add_argument('--ko', nargs='+', required=True)
ap.add_argument('--objcopy', default=None, help='default: cross objcopy from discovered toolchains, else aarch64-linux-gnu-objcopy, else objcopy'); ap.add_argument('--json')
a = ap.parse_args()
import shutil as _sh
sys.path.insert(0, str(Path(__file__).resolve().parent))
from common import toolchain_candidates, workspace_root  # noqa: E402
OBJCOPY = next((c + 'objcopy' for c in toolchain_candidates(workspace_root(), workspace_root() / 'bsps')
                + [str(p)[:-3] for p in workspace_root().glob('bsps/*/x-tools/*/bin/aarch64*-gcc')]
                if Path(c + 'objcopy').exists()), None) or _sh.which('aarch64-linux-gnu-objcopy') or 'objcopy'
# A symbol name can be exported by more than one provider with different CRCs (observed on L4T 39.2.x:
# host1x_* exported by the in-tree kernel host1x and by NVIDIA OOT host1x). The module binds to whichever
# provider is loaded, so an import is consistent if its CRC equals ANY provider's CRC; such names are
# listed in multi_provider (with the provider files) instead of being reported as mismatches.
prov = {}      # name -> {crc: [symvers files]}
for s in a.symvers:
    for name, crc in symvers(s).items():
        prov.setdefault(name, {}).setdefault(crc, []).append(s)
rows = []
for ko in a.ko:
    v = versions(ko, a.objcopy or OBJCOPY)
    mism = sorted(s for s, c in v.items() if s in prov and c not in prov[s])
    multi = {s: {'imported_crc': hex(c), 'matched': [f for f in prov[s][c]],
                 'other_providers': {hex(k): f for k, f in prov[s].items() if k != c}}
             for s, c in sorted(v.items()) if s in prov and len(prov[s]) > 1 and c in prov[s]}
    unknown = sorted(s for s in v if s not in prov)
    rows.append({'module': ko, 'imports': len(v), 'checked': len(v) - len(unknown), 'crc_mismatches': mism,
                 'multi_provider': multi, 'provider_unknown': unknown[:20]})
res = {'modules': rows, 'status': 'PASS' if all(not r['crc_mismatches'] for r in rows) else 'FAIL'}
if a.json: Path(a.json).write_text(json.dumps(res, indent=2) + '\n')
print(json.dumps(res, indent=2)); sys.exit(0 if res['status'] == 'PASS' else 1)
