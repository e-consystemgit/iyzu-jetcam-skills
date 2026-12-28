#!/usr/bin/env python3
"""Verify built kernel modules against the target kernel (read-only).

For each .ko: ELF architecture, vermagic vs kernel.release, depends, freshness (mtime newer
than --since file or epoch), signature presence, and undefined symbols that are not exported
by the kernel (Module.symvers), by the given extra Module.symvers files, or by other checked
modules. Also reports the e-con <-> OOT symbol contract (econ_* exports) when present.
"""
import argparse
import json
import re
import subprocess
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from common import elf_arch, sha256, write_json  # noqa: E402


def sh(cmd):
    return subprocess.run(cmd, capture_output=True, text=True).stdout


def symvers(path):
    syms = {}
    for line in Path(path).read_text(errors='replace').splitlines():
        parts = line.split('\t')
        if len(parts) >= 3:
            syms[parts[1]] = parts[2]
    return syms


def main():
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument('ko', nargs='+', type=Path)
    ap.add_argument('--kernel-out', type=Path, required=True, help='Kernel build dir (kernel.release, Module.symvers)')
    ap.add_argument('--symvers', type=Path, action='append', default=[], help='Extra Module.symvers (nvidia-oot etc.)')
    ap.add_argument('--nm', default='nm', help='nm binary (cross nm recommended)')
    ap.add_argument('--since', type=float, help='Epoch seconds; artifacts must be newer (freshness)')
    ap.add_argument('--since-file', type=Path, help='Artifacts must be newer than this file')
    ap.add_argument('--json', type=Path)
    a = ap.parse_args()

    krel = (a.kernel_out / 'include/config/kernel.release').read_text().strip()
    provided = set(symvers(a.kernel_out / 'Module.symvers'))
    for s in a.symvers:
        provided |= set(symvers(s))
    since = a.since or (a.since_file.stat().st_mtime if a.since_file else None)
    exports = {}
    for ko in a.ko:
        exports[ko] = set(re.findall(r'__ksymtab_(\w+)', sh([a.nm, str(ko)])))
    all_exports = set().union(*exports.values())
    rows, fail = [], False
    for ko in a.ko:
        info = {k: sh(['modinfo', '-F', k, str(ko)]).strip() for k in ('vermagic', 'depends', 'name', 'license', 'sig_id', 'signer')}
        und = set(re.findall(r'^\s+U (\S+)$', sh([a.nm, '-u', str(ko)]), re.M))
        missing = sorted(s for s in und if s not in provided and s not in all_exports and not s.startswith('__this_module'))
        r = {'module': str(ko), 'sha256': sha256(ko), 'arch': elf_arch(ko), 'vermagic': info['vermagic'],
             'vermagic_ok': info['vermagic'].split(' ')[0] == krel, 'depends': [d for d in info['depends'].split(',') if d],
             'license': info['license'], 'signed': bool(info['sig_id']), 'undefined_symbols': len(und),
             'unresolved_symbols': missing, 'exports_econ': sorted(s for s in exports[ko] if 'econ' in s or s == 'total_connected_cam'),
             'mtime': ko.stat().st_mtime}
        r['fresh'] = (since is None) or ko.stat().st_mtime > since
        r['ok'] = r['arch'] == 'aarch64' and r['vermagic_ok'] and not missing and r['fresh']
        fail |= not r['ok']
        rows.append(r)
    out = {'kernel_release': krel, 'modules': rows, 'status': 'FAIL' if fail else 'PASS',
           'note': 'Unsigned modules load only if the target kernel does not enforce signatures (CONFIG_MODULE_SIG_FORCE) '
                   'and secure boot policy allows it; check before flashing.'}
    if a.json:
        write_json(a.json, out)
    print(json.dumps(out, indent=2))
    sys.exit(1 if fail else 0)


if __name__ == '__main__':
    main()
