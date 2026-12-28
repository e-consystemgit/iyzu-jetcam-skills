#!/usr/bin/env python3
"""Firmware discovery and staged integration.

  discover : find the firmware names a driver will request (request_firmware literal args,
             DT-provided names such as mcu_fw_name/firmware-name), map them to package files,
             and check whether the target rootfs already has them.
  install  : copy ONE firmware file, under its exact requested name, into the run's
             rootfs-overlay/lib/firmware (never into the original rootfs) and verify checksums.
"""
import argparse
import json
import re
import shutil
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from common import sha256, write_json  # noqa: E402


def discover(a):
    drv_text = ''.join(p.read_text(errors='replace') for d in a.driver for p in Path(d).rglob('*') if p.suffix in ('.c', '.h'))
    dt_text = ''.join(p.read_text(errors='replace') for d in a.dt for p in ([Path(d)] if Path(d).is_file() else Path(d).rglob('*.dts*')))
    calls = []
    for d in a.driver:
        for p in sorted(Path(d).rglob('*')):
            if p.suffix not in ('.c', '.h'):
                continue
            t = p.read_text(errors='replace')
            calls += [{'file': str(p), 'line': t[:m.start()].count('\n') + 1, 'call': m[0].strip()}
                      for m in re.finditer(r'request_firmware\w*\s*\([^;]*;', t)]
    literal = sorted(set(re.findall(r'request_firmware\w*\s*\([^,]+,\s*"([^"]+)"', drv_text)))
    dt_props = sorted(set(re.findall(r'of_property_read_string\s*\([^,]+,\s*"([^"]*fw[^"]*|firmware[^"]*)"', drv_text)))
    dt_names = {}
    for prop in dt_props + ['firmware-name']:
        for v in re.findall(rf'{re.escape(prop)}\s*=\s*"([^"]+)"', dt_text):
            dt_names.setdefault(v, set()).add(prop)
    expected = sorted(set(literal) | set(dt_names))
    pkg_fw = {p.name: p for p in Path(a.package).rglob('*') if p.is_file() and p.parent.name.lower() == 'firmware'} if a.package else {}
    rows = []
    for name in expected:
        src = pkg_fw.get(Path(name).name)
        tgt = Path(a.rootfs) / 'lib/firmware' / name if a.rootfs else None
        row = {'name': name, 'source': 'request_firmware literal' if name in literal else f'DT property {sorted(dt_names[name])}',
               'package_file': str(src) if src else None, 'package_sha256': sha256(src) if src else None,
               'destination': f'/lib/firmware/{name}',
               'target_rootfs_has': bool(tgt and tgt.exists()),
               'target_rootfs_sha256': sha256(tgt) if tgt and tgt.is_file() else None}
        if row['target_rootfs_has'] and src and row['target_rootfs_sha256'] != row['package_sha256']:
            row['conflict'] = 'target rootfs has a DIFFERENT file with this name; do not overwrite without approval'
        rows.append(row)
    out = {'request_firmware_calls': calls, 'dt_name_properties_read_by_driver': dt_props, 'firmware': rows,
           'unmatched_package_firmware': sorted(set(pkg_fw) - {Path(n).name for n in expected}),
           'missing_in_package': [r['name'] for r in rows if not r['package_file']]}
    if a.json:
        write_json(a.json, out)
    print(json.dumps(out, indent=2))


def install(a):
    run = a.run.resolve()
    if not (run / '.porting-staging').is_file():
        raise SystemExit('Run directory is not a staging workspace (.porting-staging missing)')
    src = a.file.resolve()
    if Path(a.name).name != Path(src).name and not a.allow_rename:
        raise SystemExit(f'Requested name {a.name} differs from package file {src.name}; firmware is never renamed '
                         'unless the driver/DT evidence requires it (--allow-rename with evidence)')
    dst = run / 'rootfs-overlay/lib/firmware' / a.name
    dst.parent.mkdir(parents=True, exist_ok=True)
    if dst.exists() and sha256(dst) != sha256(src):
        raise SystemExit(f'{dst} exists with different content; refusing to overwrite')
    shutil.copy2(src, dst)
    ok = sha256(dst) == sha256(src)
    res = {'source': str(src), 'destination_overlay': str(dst), 'rootfs_path': f'/lib/firmware/{a.name}',
           'sha256_source': sha256(src), 'sha256_installed': sha256(dst), 'status': 'PASS' if ok else 'FAIL'}
    log = run / 'reports' / 'firmware_install.json'
    prev = json.loads(log.read_text()) if log.exists() else []
    prev.append(res)
    write_json(log, prev)
    print(json.dumps(res, indent=2))
    sys.exit(0 if ok else 1)


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    s = ap.add_subparsers(dest='cmd', required=True)
    c = s.add_parser('discover'); c.add_argument('--driver', action='append', required=True, help='Driver source dir')
    c.add_argument('--dt', action='append', default=[], help='DT source file/dir (target staging overlays)')
    c.add_argument('--package', help='Package root (Firmware/ is searched)')
    c.add_argument('--rootfs', help='Target rootfs to check for existing files (read-only)')
    c.add_argument('--json', type=Path); c.set_defaults(fn=discover)
    c = s.add_parser('install'); c.add_argument('--run', type=Path, required=True)
    c.add_argument('--file', type=Path, required=True); c.add_argument('--name', required=True)
    c.add_argument('--allow-rename', action='store_true'); c.set_defaults(fn=install)
    a = ap.parse_args()
    a.fn(a)


if __name__ == '__main__':
    main()
