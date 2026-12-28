#!/usr/bin/env python3
"""Userspace ABI check of package binaries (.so / executables) against a TARGET rootfs (read-only).

For each ELF: architecture, DT_NEEDED resolution in the target rootfs (system + NVIDIA lib dirs +
the package's own libs), undefined dynamic symbols resolved against the exported symbols of the
resolved libraries (with symbol versions), glibc/libstdc++ version requirements, and whether the
target already ships a file with the same name (which it would replace).

Status per binary:
  COMPATIBLE   every NEEDED lib found and every strong undefined symbol exported by a dependency
  BLOCKED      missing libraries or symbols -> needs a target-built binary from the vendor
  NOT-ELF / FOREIGN-ARCH
Weak undefined symbols (e.g. _ITM_*, __gmon_start__) are reported but never block.
Output: JSON + a markdown dependency report suitable to send to the vendor. Never installs anything.
"""
import argparse
import json
import re
import shutil
import subprocess
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from common import elf_arch, sha256, write_json  # noqa: E402

LIB_DIRS = ['lib/aarch64-linux-gnu', 'usr/lib/aarch64-linux-gnu', 'usr/lib/aarch64-linux-gnu/nvidia',
            'usr/lib/aarch64-linux-gnu/tegra', 'usr/lib/aarch64-linux-gnu/tegra-egl', 'usr/lib', 'lib',
            'usr/local/cuda/lib64', 'usr/lib/aarch64-linux-gnu/nvidia/wayland']


def readelf(args, path):
    exe = shutil.which('readelf') or shutil.which('aarch64-linux-gnu-readelf')
    if not exe:
        raise SystemExit('readelf not found')
    return subprocess.run([exe, '-W'] + args + [str(path)], capture_output=True, text=True).stdout


def needed(path):
    return re.findall(r'\(NEEDED\)\s+Shared library: \[([^\]]+)\]', readelf(['-d'], path))


def dynsyms(path):
    """(defined: {name: set(versions)}, undefined: [(name, version, weak)])"""
    defined, undef = {}, []
    for line in readelf(['--dyn-syms'], path).splitlines():
        f = line.split()
        if len(f) < 8 or not f[0].rstrip(':').isdigit():
            continue
        bind, ndx, name = f[4], f[6], f[7]
        ver = None
        if '@' in name:
            name, _, ver = name.partition('@')
            ver = ver.lstrip('@')
        if ndx == 'UND':
            if name:
                undef.append((name, ver, bind == 'WEAK'))
        elif bind in ('GLOBAL', 'WEAK', 'UNIQUE') and name:
            defined.setdefault(name, set()).add(ver)
    return defined, undef


def demangle(names):
    exe = shutil.which('c++filt')
    if not exe or not names:
        return {n: n for n in names}
    out = subprocess.run([exe], input='\n'.join(names), capture_output=True, text=True).stdout.splitlines()
    return dict(zip(names, out)) if len(out) == len(names) else {n: n for n in names}


def resolve(rootfs, name, extra_dirs):
    for d in list(extra_dirs) + [rootfs / x for x in LIB_DIRS]:
        p = Path(d) / name
        if p.exists():
            return p.resolve() if p.resolve().exists() else p
    return None


def analyze(binary, rootfs, extra_dirs, cache):
    r = {'file': str(binary), 'sha256': sha256(binary), 'arch': elf_arch(binary)}
    if r['arch'] is None:
        r['status'] = 'NOT-ELF'
        return r
    if r['arch'] != 'aarch64':
        r['status'] = 'FOREIGN-ARCH'
        return r
    r['needed'] = needed(binary)
    resolved, missing_libs = {}, []
    queue, seen = list(r['needed']), set()
    while queue:  # transitive closure of NEEDED in the target (what the loader would map)
        n = queue.pop(0)
        if n in seen:
            continue
        seen.add(n)
        p = resolve(rootfs, n, extra_dirs)
        if not p:
            if n in r['needed']:
                missing_libs.append(n)
            continue
        resolved[n] = str(p)
        if p not in cache:
            cache[p] = (dynsyms(p)[0], needed(p))
        queue += cache[p][1]
    r['resolved'] = resolved
    r['missing_libs'] = missing_libs
    exports = {}
    for p in resolved.values():
        for k, v in cache[Path(p)][0].items():
            exports.setdefault(k, set()).update(v)
    _, undef = dynsyms(binary)
    miss, weak_miss, reqver = [], [], set()
    for name, ver, weak in undef:
        if ver and re.match(r'(GLIBC|GLIBCXX|CXXABI)_', ver):
            reqver.add(ver)
        have = exports.get(name)
        ok = have is not None and (not ver or ver in have or None in have)
        if not ok:
            (weak_miss if weak else miss).append(name + (f'@{ver}' if ver else ''))
    dm = demangle([m.split('@')[0] for m in miss])
    r['missing_symbols'] = [{'symbol': m, 'demangled': dm.get(m.split('@')[0], m)} for m in sorted(set(miss))]
    r['weak_unresolved'] = sorted(set(weak_miss))
    r['required_versions'] = sorted(reqver)
    tgt = [str(p.relative_to(rootfs)) for d in LIB_DIRS for p in [rootfs / d / binary.name] if p.exists()]
    r['target_has_same_name'] = tgt
    if tgt:
        r['target_same_name_sha256'] = {t: sha256(rootfs / t) for t in tgt}
    if tgt:
        r['replacement_check'] = replacement_check(binary, rootfs, tgt, cache)
    broken = r.get('replacement_check', {}).get('symbols_target_consumers_lose')
    r['status'] = 'BLOCKED' if (missing_libs or r['missing_symbols'] or broken) else 'COMPATIBLE'
    return r


def replacement_check(binary, rootfs, tgt, cache):
    """The binary would replace a target file: every target ELF that NEEDs that name must still find the
    symbols it imports and that the stock file exports."""
    new_exports, _ = dynsyms(binary)
    stock_exports = {}
    for t in tgt:
        stock_exports.update(dynsyms(rootfs / t)[0])
    consumers, lost, seen_real = [], {}, set()
    for d in LIB_DIRS:
        base = rootfs / d
        if not base.is_dir():
            continue
        for f in base.iterdir():
            if not f.is_file() or f.is_symlink() or '.so' not in f.name or f.name == binary.name:
                continue
            if f.resolve() in seen_real:
                continue
            seen_real.add(f.resolve())
            try:
                if binary.name not in needed(f):
                    continue
            except OSError:
                continue
            consumers.append(str(f.relative_to(rootfs)))
            for name, ver, weak in dynsyms(f)[1]:
                if not weak and name in stock_exports and name not in new_exports:
                    lost.setdefault(name, []).append(f.name)
    dm = demangle(sorted(lost))
    return {'replaces': tgt, 'target_consumers': sorted(set(consumers)),
            'symbols_target_consumers_lose': [{'symbol': k, 'demangled': dm.get(k, k), 'needed_by': sorted(set(v))}
                                              for k, v in sorted(lost.items())],
            'stock_only_exports': len(set(stock_exports) - set(new_exports)),
            'new_only_exports': len(set(new_exports) - set(stock_exports))}


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument('paths', nargs='+', type=Path, help='ELF files or dirs (scanned for .so* and executables)')
    ap.add_argument('--target-rootfs', type=Path, required=True, help='Target BSP rootfs (read-only)')
    ap.add_argument('--extra-lib-dir', action='append', default=[], type=Path, help='Package lib dir searched first')
    ap.add_argument('--vendor', default='vendor', help='Name used in the dependency report')
    ap.add_argument('--json', type=Path)
    ap.add_argument('--md', type=Path)
    a = ap.parse_args()
    files = []
    for p in a.paths:
        if p.is_dir():
            files += [f for f in sorted(p.rglob('*')) if f.is_file() and not f.is_symlink()
                      and ('.so' in f.name or f.stat().st_mode & 0o111) and elf_arch(f)]
        else:
            files.append(p)
    cache, results = {}, []
    for f in files:
        results.append(analyze(f, a.target_rootfs.resolve(), a.extra_lib_dir, cache))
    out = {'target_rootfs': str(a.target_rootfs), 'results': results,
           'status': 'BLOCKED' if any(r['status'] == 'BLOCKED' for r in results) else 'COMPATIBLE'}
    md = [f'# Userspace ABI report ({a.vendor} dependency request)', '', f'Target rootfs: `{a.target_rootfs}`', '',
          '| Binary | Status | Missing libs | Missing symbols | Replaces target file |', '|---|---|---|---|---|']
    for r in results:
        md.append(f"| `{Path(r['file']).name}` | {r['status']} | {', '.join(r.get('missing_libs', [])) or '-'} | "
                  f"{'; '.join(m['demangled'] for m in r.get('missing_symbols', [])) or '-'} | "
                  f"{', '.join(r.get('target_has_same_name', [])) or '-'} |")
    for r in results:
        rc = r.get('replacement_check')
        if rc:
            md += ['', f"`{Path(r['file']).name}` would replace {', '.join(rc['replaces'])}; target consumers: "
                   f"{', '.join(Path(c).name for c in rc['target_consumers']) or 'none'}; symbols they would lose: "
                   f"{'; '.join(s['demangled'] + ' (' + ','.join(s['needed_by']) + ')' for s in rc['symbols_target_consumers_lose'][:15]) or 'none'}"
                   f"{' ...' if len(rc['symbols_target_consumers_lose']) > 15 else ''}; stock-only exports: {rc['stock_only_exports']}, "
                   f"new-only exports: {rc['new_only_exports']}"]
    md += ['', 'BLOCKED binaries must not be installed. Request target-release builds from the vendor, '
           'listing the missing libraries/symbols above. Weak unresolved symbols are informational only.']
    if a.json:
        write_json(a.json, out)
    if a.md:
        a.md.write_text('\n'.join(md) + '\n')
    print('\n'.join(md))
    sys.exit(1 if out['status'] == 'BLOCKED' else 0)


if __name__ == '__main__':
    main()
