#!/usr/bin/env python3
"""Stage-6 driver evidence helpers: intake, classify, reference diff, freshness-checked build runner.

No network, patch application, or automatic API rewrites. See references/02-driver-porting.md."""
import argparse
import difflib
import hashlib
import json
import re
import subprocess
import sys
from pathlib import Path

REF = Path('source/nvidia-oot/drivers/media/i2c')


def digest(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def read(path):
    return path.read_text(errors='replace')


def reference(root):
    path = root.resolve() / REF
    if not path.is_dir():
        raise ValueError(f'Missing sole reference directory: {path}')
    return path


def identity(root):
    root = root.resolve()
    release = root / 'nv_tegra/nv_tegra_release'
    text = read(release) if release.is_file() else ''
    match = re.search(r'# R(\d+).*REVISION:\s*([\d.]+)', text)
    kernels = []
    for path in sorted((root / 'source/kernel').glob('*/Makefile')):
        values = dict(re.findall(r'^(VERSION|PATCHLEVEL|SUBLEVEL)\s*=\s*(\d+)\s*$', read(path), re.M))
        if len(values) == 3:
            kernels.append({'path': str(path), 'version': '.'.join(values[k] for k in ('VERSION', 'PATCHLEVEL', 'SUBLEVEL'))})
    return {'l4t_root': str(root), 'l4t': match[1] + '.' + match[2] if match else None,
            'release_file': str(release), 'release_header': text.splitlines()[:2],
            'kernels': kernels, 'jetpack_mapping': 'user supplied; not inferred from directory names'}


def clean_c(text):
    # Remove comments and literals together; retain newlines for source line evidence.
    pattern = r'"(?:\\.|[^"\\])*"|\'(?:\\.|[^\'\\])*\'|/\*.*?\*/|//[^\n]*'
    return re.sub(pattern, lambda m: ''.join('\n' if c == '\n' else ' ' for c in m[0]), text, flags=re.S)


def classify_file(path):
    raw = read(path)
    text = clean_c(raw)
    patterns = {
        'tegracam_device_register': r'\btegracam_device_register\s*\(',
        'tegracam_subdev_register': r'\btegracam_v4l2subdev_register\s*\(',
        'direct_i2c_subdev': r'\bv4l2_i2c_subdev_init\s*\(',
        'direct_async_register': r'\bv4l2_async_register_subdev(?:_sensor)?\s*\(',
        'yuv': r'\b(?:MEDIA_BUS_FMT_(?:UYVY|YUYV|YVYU|VYUY)\w*|V4L2_PIX_FMT_(?:UYVY|YUYV|YVYU|VYUY))\b',
        'bayer': r'\b(?:MEDIA_BUS_FMT_S(?:RGGB|GRBG|GBRG|BGGR)\w*|V4L2_PIX_FMT_S(?:RGGB|GRBG|GBRG|BGGR)\w*)\b',
        'firmware': r'\brequest_firmware\s*\(',
    }
    signals = {}
    for name, pattern in patterns.items():
        signals[name] = [{'line': text[:m.start()].count('\n') + 1, 'match': m[0]} for m in re.finditer(pattern, text)]
    tc = bool(signals['tegracam_device_register'] and signals['tegracam_subdev_register'])
    direct = bool(signals['direct_i2c_subdev'] and signals['direct_async_register'])
    framework = 'mixed-review' if tc and direct else 'tegracam' if tc else 'direct-v4l2' if direct else 'support-or-unknown'
    pixel = 'mixed-review' if signals['yuv'] and signals['bayer'] else 'yuv' if signals['yuv'] else 'bayer' if signals['bayer'] else 'unresolved'
    return {'file': str(path.resolve()), 'framework_candidate': framework, 'pixel_candidate': pixel,
            'signals': signals, 'limitation': 'Lexical candidates; inspect active preprocessor paths, device role, and DT/MCU formats. Preprocessor branches are not evaluated.'}


def source_files(folder):
    if not folder.is_dir():
        raise ValueError(f'Source directory missing: {folder}')
    return sorted(p for p in folder.rglob('*.c') if not p.name.endswith('.mod.c') and not p.is_symlink())


def emit(value):
    print(json.dumps(value, indent=2))


def intake(args):
    if not args.customer.is_dir():
        raise ValueError('Customer source directory missing')
    notes = []
    if bool(args.source_lft) != bool(args.source_jetpack):
        raise ValueError('Give --source-lft and --source-jetpack together, or neither (target-only intake)')
    for version in [v for v in (args.source_jetpack, args.target_jetpack) if v]:
        if not re.fullmatch(r'\d+(\.\d+){0,2}', version):
            raise ValueError(f'JetPack label must look like 6.2 or 7.2.1, got {version!r}')
        if not (6, 0) <= tuple(map(int, version.split('.'))) <= (7, 2, 1):
            notes.append(f'JetPack {version} is outside the releases with recorded port evidence (6.0-7.2.1); '
                         'the target BSP decides, verify every change against it')
    if not args.source_lft:
        notes.append('No source Linux_for_Tegra: reference diff unavailable; api_scan.py against the target decides')
    emit({'customer': str(args.customer.resolve()), 'source_jetpack': args.source_jetpack,
          'target_jetpack': args.target_jetpack,
          'source_identity': identity(args.source_lft) if args.source_lft else None,
          'target_identity': identity(args.target_lft),
          'source_reference': str(reference(args.source_lft)) if args.source_lft else None,
          'target_reference': str(reference(args.target_lft)),
          'customer_inventory': [{'path': str(p.relative_to(args.customer)), 'sha256': digest(p), 'bytes': p.stat().st_size}
                                 for p in sorted(args.customer.rglob('*')) if p.is_file() and not p.is_symlink()],
          'notes': notes,
          'unresolved': ['Verify user JetPack labels against exact L4T releases; no release mapping is hard-coded',
                         'Confirm board, DT sources, firmware, kernel output/config, toolchain and build commands']})


def diff_refs(args):
    old, new = reference(args.source_lft), reference(args.target_lft)
    # Only the classifier-selected driver and explicitly used dependencies.
    names = [args.driver]
    if args.mode_table:
        names.append(args.mode_table)
    allowed_serdes = {'max9295.c', 'max9296.c', 'max96712.c', 'max96712.h', 'max929x.c', 'max929x.h'}
    if any(name not in allowed_serdes for name in args.serdes):
        raise ValueError('SerDes files must be explicitly used max9295/max9296/max96712/max929x sources or headers')
    names.extend(args.serdes)
    if not args.driver.endswith('.c') or args.driver.endswith('.mod.c'):
        raise ValueError('Select a single non-generated reference driver .c file')
    if args.mode_table and not args.mode_table.endswith('_mode_tbls.h'):
        raise ValueError('Mode table must be the selected driver\'s *_mode_tbls.h')
    for name in names:
        if Path(name).name != name or name.endswith('.mod.c') or any(c in name for c in '*?[]'):
            raise ValueError('Use explicit reference basenames; no paths, globs or generated .mod.c files')
        paths = (old / name, new / name)
        if any(p.is_symlink() for p in paths) or not any(p.is_file() for p in paths):
            raise ValueError(f'Reference must exist in at least one tree and cannot be a symlink: {name}')
    if args.out.exists():
        raise ValueError('Diff output must be a new directory; existing evidence will not be overwritten')
    # Never write evidence into the reference directories.
    out = args.out.resolve()
    for root in (old, new):
        if out == root or root in out.parents:
            raise ValueError('Diff output must be outside the reference directories')
    args.out.mkdir(parents=True)
    rows = []
    for name in sorted(set(names)):
        a, b = old / name, new / name
        row = {'file': name, 'source_sha256': digest(a) if a.is_file() else None,
               'target_sha256': digest(b) if b.is_file() else None}
        row['status'] = 'target-only' if not a.exists() else 'source-only' if not b.exists() else 'identical' if a.read_bytes() == b.read_bytes() else 'changed'
        if row['status'] == 'changed':
            delta = ''.join(difflib.unified_diff(read(a).splitlines(True), read(b).splitlines(True), fromfile=str(a), tofile=str(b)))
            (args.out / (name + '.diff')).write_text(delta)
        rows.append(row)
    report = {'source': identity(args.source_lft), 'target': identity(args.target_lft), 'files': rows,
              'warning': 'Local changes and sensor behavior changes are not automatically release API migrations. Inspect identical target references too.'}
    (args.out / 'inventory.json').write_text(json.dumps(report, indent=2) + '\n')
    emit(report)


def build(args):
    work = args.workspace.resolve()
    if not work.is_dir() or not (work / '.porting-staging').is_file():
        raise ValueError('Build workspace must be a copied staging tree containing .porting-staging')
    cwd = (work / args.cwd).resolve()
    if not cwd.is_relative_to(work) or not cwd.is_dir():
        raise ValueError('Build cwd must be inside staging workspace')
    command = args.command
    if command and command[0] == '--':
        command = command[1:]
    if not command:
        raise ValueError('Provide a reviewed build command after --')
    if not args.artifact:
        raise ValueError('Specify expected fresh .ko or .dtb/.dtbo artifacts')
    paths = [(work / item).resolve() for item in args.artifact]
    if any(not p.is_relative_to(work) or p.suffix not in ('.ko', '.dtb', '.dtbo') for p in paths):
        raise ValueError('Artifacts must be .ko/.dtb/.dtbo paths inside staging workspace')
    expected_suffixes = ('.dtb', '.dtbo') if args.stage == 'dt' else ('.ko',)
    if any(p.suffix not in expected_suffixes for p in paths):
        raise ValueError('DT stage requires DT artifacts; module stages require .ko artifacts')
    before = {str(p): (p.stat().st_mtime_ns, digest(p)) if p.exists() else None for p in paths}
    record = {'stage': args.stage, 'cwd': str(cwd), 'command': command, 'expected_artifacts': list(before),
              'warning': 'This runner is not a sandbox. Review command, environment, symlinks and absolute build paths before --execute.'}
    if not args.execute:
        emit(dict(record, status='plan-only'))
        return
    if args.log.exists():
        raise ValueError('Log directory already exists; choose a new path')
    args.log.mkdir(parents=True)
    with (args.log / 'build.log').open('w') as stream:
        proc = subprocess.run(command, cwd=cwd, stdout=stream, stderr=subprocess.STDOUT)
    artifacts = []
    for path in paths:
        exists = path.is_file()
        after = (path.stat().st_mtime_ns, digest(path)) if exists else None
        artifacts.append({'path': str(path), 'exists': exists, 'fresh': exists and before[str(path)] != after,
                          'sha256': after[1] if after else None})
    ok = proc.returncode == 0 and all(p['fresh'] for p in artifacts)
    record.update(status='passed' if ok else 'failed-or-unverified', returncode=proc.returncode, artifacts=artifacts,
                  hardware_streaming='not tested')
    (args.log / 'result.json').write_text(json.dumps(record, indent=2) + '\n')
    emit(record)
    if not ok:
        raise SystemExit(1)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    subs = parser.add_subparsers(dest='action', required=True)
    p = subs.add_parser('intake')
    for name in ('customer', 'target-lft'):
        p.add_argument('--' + name, type=Path, required=True)
    p.add_argument('--target-jetpack', required=True)
    p.add_argument('--source-lft', type=Path, help='Source Linux_for_Tegra (optional; with --source-jetpack)')
    p.add_argument('--source-jetpack', help='Source JetPack label (optional; with --source-lft)')
    p.set_defaults(run=intake)
    p = subs.add_parser('classify')
    p.add_argument('folder', type=Path)
    p.set_defaults(run=lambda a: emit({'files': [classify_file(p) for p in source_files(a.folder)],
                                       'note': 'Combine related translation units; confirm pixels/role separately.'}))
    p = subs.add_parser('diff')
    for name in ('source-lft', 'target-lft', 'out'):
        p.add_argument('--' + name, type=Path, required=True)
    p.add_argument('--driver', required=True, help='Single classifier-selected reference driver basename')
    p.add_argument('--mode-table', help='Its mode table, if used')
    p.add_argument('--serdes', action='append', default=[], help='Explicitly used SerDes file; repeat as needed')
    p.set_defaults(run=diff_refs)
    p = subs.add_parser('build')
    p.add_argument('--workspace', type=Path, required=True)
    p.add_argument('--cwd', default='.')
    p.add_argument('--stage', choices=('oot-before-port', 'oot-after-port', 'customer', 'dt'), required=True)
    p.add_argument('--artifact', action='append', default=[])
    p.add_argument('--log', type=Path, required=True)
    p.add_argument('--execute', action='store_true')
    p.add_argument('command', nargs=argparse.REMAINDER)
    p.set_defaults(run=build)
    args = parser.parse_args()
    try:
        args.run(args)
    except (ValueError, OSError) as error:
        parser.exit(2, f'Error: {error}\n')


if __name__ == '__main__':
    main()
