#!/usr/bin/env python3
"""Device-tree porting helper (read-only except `check` temp files).

  analyze  : for a DTB patch, list new/modified files; for each new overlay resolve #includes,
             macros, &label references and absolute node paths against the TARGET BSP; compare the
             node skeleton with the closest NVIDIA reference overlay in the target overlay dir.
  skeleton : print node-path skeleton of a .dts/.dtsi (for manual source/target comparison)
  check    : apply compiled .dtbo files with fdtoverlay onto base .dtb files; report errors,
             unresolved fixups and properties that were requested; also dtc warnings via -I dtb.
"""
import argparse
import json
import re
import subprocess
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from common import parse_patch, sha256, write_json  # noqa: E402

TOK = re.compile(r'//[^\n]*|/\*.*?\*/|"(?:\\.|[^"\\])*"|[{};]|[^{};"/]+|/', re.S)


def strip_comments(t):
    return re.sub(r'//[^\n]*|/\*.*?\*/', lambda m: re.sub(r'[^\n]', ' ', m[0]), t, flags=re.S)


def skeleton(text):
    """Return list of node paths (brace structure) and per-node property names."""
    t = strip_comments(text)
    t = re.sub(r'^\s*#[^\n]*', '', t, flags=re.M)
    nodes, stack, props = [], [], {}
    buf = ''
    for ch in re.split(r'([{};])', t):
        if ch == '{':
            name = buf.strip().split('\n')[-1].strip()
            name = re.sub(r'^.*?:\s*', '', name) if ':' in name and not name.startswith('/') else name
            name = name.split('=')[0].strip() or '?'
            stack.append(name)
            path = '/'.join(stack)
            nodes.append(path)
            props.setdefault(path, [])
            buf = ''
        elif ch == '}':
            if stack:
                stack.pop()
            buf = ''
        elif ch == ';':
            stmt = buf.strip()
            if stack and stmt:
                key = stmt.split('=')[0].strip()
                props.setdefault('/'.join(stack), []).append(key)
            buf = ''
        else:
            buf += ch
    return nodes, props


def resolve_include(name, search):
    for d in search:
        p = d / name
        if p.is_file():
            return p
    return None


def analyze(a):
    files = parse_patch(a.patch.read_text(errors='replace'))
    tree = a.tree.resolve()                       # Linux_for_Tegra/source of TARGET
    # SoC dir(s) come from the patch paths (hardware/nvidia/<soc>/...), else --soc, else every SoC dir
    socs = sorted({f.path.split('/')[2] for f in files if f.path.startswith('hardware/nvidia/') and len(f.path.split('/')) > 3})
    socs = [a.soc] if a.soc else (socs or sorted(p.parent.parent.name for p in tree.glob('hardware/nvidia/*/nv-public/overlay')))
    ovl = tree / f'hardware/nvidia/{socs[0]}/nv-public/overlay' if socs else tree
    search = [ovl]
    for s in socs + ['tegra']:
        base = tree / f'hardware/nvidia/{s}/nv-public'
        search += [base / 'include/platforms', base / 'include/kernel', base / 'include', base]
    search += [p for p in tree.glob('hardware/nvidia/*/nv-public/include*') if p.is_dir()]
    search += [p for p in tree.glob('hardware/nvidia/*/nv-public/include/*') if p.is_dir()]
    if a.kernel_src:
        search += [a.kernel_src / 'include', a.kernel_src / 'scripts/dtc/include-prefixes']
    report = {'patch': str(a.patch), 'patch_sha256': sha256(a.patch), 'target_tree': str(tree), 'soc_dirs': socs, 'files': [], 'blockers': []}
    new_text = {}
    for f in files:
        if f.is_new:
            new_text[Path(f.path).name] = '\n'.join(l[1:] for h in f.hunks for l in h.lines if l.startswith('+'))
    # macros defined anywhere in the target include graph (approximate: all headers found)
    for f in files:
        e = {'path': f.path, 'new': f.is_new}
        target = tree / f.path
        if not f.is_new:
            e['target_exists'] = target.is_file()
            if target.is_file():
                tl = target.read_text(errors='replace')
                e['added'] = [h.added for h in f.hunks]
                e['already_in_target'] = all(all(l.strip() in tl for l in h.added if l.strip()) for h in f.hunks)
            report['files'].append(e)
            continue
        e['target_exists'] = target.exists()
        text = new_text[Path(f.path).name]
        if not f.path.endswith(('.dts', '.dtsi')):
            report['files'].append(e)
            continue
        incs = re.findall(r'^\s*#include\s*[<"]([^>"]+)[>"]', text, re.M)
        res = []
        defined = set()
        for inc in incs:
            p = resolve_include(inc, search)
            if p is None and inc in new_text:
                res.append({'include': inc, 'resolved': 'from same patch'})
                continue
            res.append({'include': inc, 'resolved': str(p) if p else None})
            if p:
                defined |= set(re.findall(r'^\s*#define\s+(\w+)', p.read_text(errors='replace'), re.M))
                for sub in re.findall(r'^\s*#include\s*[<"]([^>"]+)[>"]', p.read_text(errors='replace'), re.M):
                    q = resolve_include(sub, search + [p.parent])
                    if q:
                        defined |= set(re.findall(r'^\s*#define\s+(\w+)', q.read_text(errors='replace'), re.M))
            else:
                report['blockers'].append(f'{f.path}: include <{inc}> not found in target BSP')
        e['includes'] = res
        body = strip_comments(text)
        body_noinc = re.sub(r'^\s*#[^\n]*', '', body, flags=re.M)
        body_nostr = re.sub(r'"(?:\\.|[^"\\])*"', '""', body_noinc)
        macros = sorted(set(re.findall(r'\b([A-Z][A-Z0-9_]{2,})\b', body_nostr)) - {'DPHY', 'CPHY'})
        local_defs = set(re.findall(r'^\s*#define\s+(\w+)', text, re.M))
        for other in new_text.values():
            local_defs |= set(re.findall(r'^\s*#define\s+(\w+)', other, re.M))
        e['macros'] = {m: ('patch' if m in local_defs else 'target' if m in defined else 'UNRESOLVED') for m in macros}
        for m, s in e['macros'].items():
            if s == 'UNRESOLVED':
                report['blockers'].append(f'{f.path}: macro {m} not defined in target includes')
        e['label_refs'] = sorted(set(re.findall(r'&([A-Za-z_][\w]*)', body_nostr)))
        e['labels_defined_here'] = sorted(set(re.findall(r'^\s*([A-Za-z_]\w*)\s*:\s*[\w@,.-]+\s*\{', body_noinc, re.M)))
        e['target_paths'] = sorted(set(re.findall(r'target-path\s*=\s*"([^"]+)"', text)))
        e['compatible'] = sorted(set(re.findall(r'compatible\s*=\s*([^;]+);', text)))
        e['firmware_names'] = sorted(set(re.findall(r'(?:mcu_fw_name|firmware-name)\s*=\s*"([^"]+)"', text)))
        nodes, _ = skeleton(text)
        e['node_paths'] = nodes
        report['files'].append(e)
    # reference overlay comparison for each new .dts
    refs = sorted(ovl.glob('*.dts')) if ovl.is_dir() else []
    for e in report['files']:
        if not (e['new'] and e['path'].endswith('.dts')):
            continue
        name = Path(e['path']).name
        prefix = re.match(r'(tegra\d+-p\d+-camera-p\d+)-', name)
        cands = [r for r in refs if prefix and r.name.startswith(prefix[1]) and r.name != name]
        best, score, detail = None, -1, None
        mine = set(n.split('/', 1)[-1] for n in e['node_paths'])
        for r in cands:
            nodes, _ = skeleton(r.read_text(errors='replace'))
            theirs = set(n.split('/', 1)[-1] for n in nodes)
            s = len(mine & theirs) / max(1, len(mine | theirs))
            if s > score:
                best, score = r, s
                detail = {'only_in_customer': sorted(mine - theirs)[:60], 'only_in_reference': sorted(theirs - mine)[:60]}
        e['closest_target_reference'] = {'file': str(best) if best else None, 'node_jaccard': round(score, 3), **(detail or {})}
        if best:
            rt = best.read_text(errors='replace')
            e['closest_target_reference']['target_paths'] = sorted(set(re.findall(r'target-path\s*=\s*"([^"]+)"', rt)))
            e['closest_target_reference']['includes'] = re.findall(r'^\s*#include\s*[<"]([^>"]+)[>"]', rt, re.M)
            e['closest_target_reference']['label_refs'] = sorted(set(re.findall(r'&([A-Za-z_]\w*)', strip_comments(rt))))
    # labels must exist in the base DT (checked later by fdtoverlay); list where target defines them
    labels = sorted({l for e in report['files'] for l in e.get('label_refs', [])} -
                    {l for e in report['files'] for l in e.get('labels_defined_here', [])})
    found = {}
    if labels:
        srcs = [s for soc in socs + ['tegra'] for s in tree.glob(f'hardware/nvidia/{soc}/nv-public/**/*.dts*')]
        if a.kernel_src:
            srcs += list((a.kernel_src / 'arch/arm64/boot/dts/nvidia').glob('tegra*.dtsi'))
        for l in labels:
            pat = re.compile(rf'^\s*{re.escape(l)}\s*:', re.M)
            hits = [str(s.relative_to(tree)) if tree in s.parents else str(s) for s in srcs if pat.search(s.read_text(errors='replace'))]
            found[l] = hits[:5]
            if not hits:
                report['blockers'].append(f'label &{l} not defined in target DT sources searched')
    report['external_labels'] = found
    if a.json:
        write_json(a.json, report)
    print(json.dumps(report, indent=2))


def cmd_skeleton(a):
    nodes, props = skeleton(a.file.read_text(errors='replace'))
    for n in nodes:
        print(n, ' ', ','.join(sorted(set(props.get(n, [])))) if a.props else '')


def root_props(dts_text):
    """Root-level compatible / jetson-header-name / overlay-name from `dtc -O dts` output."""
    def one(name):
        m = re.search(r'^\t' + re.escape(name) + r'\s*=\s*(.+?);\s*$', dts_text, re.M)
        return [x for q in re.findall(r'"([^"]*)"', m[1]) for x in q.split('\\0') if x] if m else []
    return {'compatible': one('compatible'), 'jetson-header-name': (one('jetson-header-name') or [None])[0],
            'overlay-name': (one('overlay-name') or [None])[0]}


def jetson_io_headers(l4t):
    """Connector names the TARGET Jetson-IO accepts (Headers/*.py HeaderDef first argument)."""
    d = Path(l4t) / 'rootfs/opt/nvidia/jetson-io/Headers'
    names = {}
    for f in sorted(d.glob('*.py')) if d.is_dir() else []:
        m = re.search(r"HeaderDef\(\s*\\?\s*(?:#[^\n]*\n\s*)*'([^']+)'", f.read_text(errors='replace'))
        if m:
            names[m[1]] = f.name
    return names


def target_overlay_props(l4t, dtc, ignore=()):
    import fnmatch
    out = []
    seen = set()
    for d in (Path(l4t) / 'kernel/dtb', Path(l4t) / 'rootfs/boot'):
        for f in sorted(d.glob('*.dtbo')) if d.is_dir() else []:
            if f.name in seen or any(fnmatch.fnmatch(f.name, g) for g in ignore):
                continue
            seen.add(f.name)
            p = subprocess.run([dtc, '-I', 'dtb', '-O', 'dts', str(f)], capture_output=True, text=True)
            if p.returncode == 0:
                out.append(dict(root_props(p.stdout), file=f.name))
    return out


def jetson_io_check(dtbo_props, l4t, dtc, base_compat, ignore=()):
    """Problems that hide an overlay from the target's Jetson-IO or stop it from applying to the board."""
    known = jetson_io_headers(l4t)
    peers = [t for t in target_overlay_props(l4t, dtc, ignore) if t['file'] != dtbo_props['file']]
    hdr, name, comp = dtbo_props['jetson-header-name'], dtbo_props['overlay-name'], dtbo_props['compatible']
    same_board = [t for t in peers if set(t['compatible']) & set(comp) and t['jetson-header-name']]
    peer_hdrs = sorted({t['jetson-header-name'] for t in same_board})
    r = {'jetson_header_name': hdr, 'overlay_name': name, 'jetson_io_headers': sorted(known),
         'target_overlays_same_board_headers': peer_hdrs, 'problems': [], 'notes': []}
    if base_compat and comp and not set(comp) & set(base_compat):
        r['problems'].append(f'compatible {comp} matches none of the base DTB compatibles {base_compat}')
    if hdr is None:
        r['notes'].append('no jetson-header-name: Jetson-IO will not list this overlay (extlinux OVERLAYS still works)')
        return r
    if not known:
        r['notes'].append('target rootfs has no Jetson-IO Headers/: header name compared with target overlays only')
        if peer_hdrs and hdr not in peer_hdrs:
            r['problems'].append(f"jetson-header-name '{hdr}' is not used by any target overlay for this board "
                                 f'(target uses {peer_hdrs})')
    elif hdr not in known:
        kind = [h for h in peer_hdrs if any(w in h for w in hdr.split() if w.isupper() and len(w) > 2)] or peer_hdrs
        r['problems'].append(f"jetson-header-name '{hdr}' is unknown to the target Jetson-IO (known: {sorted(known)}): "
                             f'the overlay will not be listed. Target overlays for this board use {kind}')
        r['suggested_header_name'] = kind[0] if len(kind) == 1 else None
    dup = [t['file'] for t in peers if t['overlay-name'] == name and t['jetson-header-name'] == hdr]
    if name and dup:
        r['problems'].append(f"overlay-name '{name}' duplicates target overlay(s) {dup} on the same header "
                             '(Jetson-IO refuses duplicates)')
    if not name:
        r['problems'].append('jetson-header-name set but overlay-name missing (Jetson-IO raises an error)')
    return r


def check(a):
    res = []
    for dtbo in a.dtbo:
        for base in a.base:
            with tempfile.NamedTemporaryFile(suffix='.dtb') as out:
                p = subprocess.run([a.fdtoverlay, '-i', str(base), '-o', out.name, str(dtbo)], capture_output=True, text=True)
                row = {'dtbo': str(dtbo), 'base': str(base), 'rc': p.returncode, 'stderr': p.stderr.strip()[-1500:]}
                if p.returncode == 0:
                    b = subprocess.run([a.dtc, '-I', 'dtb', '-O', 'dts', str(base)], capture_output=True, text=True)
                    d = subprocess.run([a.dtc, '-I', 'dtb', '-O', 'dts', out.name], capture_output=True, text=True)
                    base_nodes, _ = skeleton(b.stdout)
                    merged_nodes, _ = skeleton(d.stdout)
                    created = sorted(set(merged_nodes) - set(base_nodes))
                    # Top-most created nodes only: these are new subtrees the overlay introduces.
                    tops = [n for n in created if '/'.join(n.split('/')[:-1]) not in set(created)]
                    row['created_subtrees'] = tops
                    row['note'] = ('Review created_subtrees: a subtree under an existing controller path that does not '
                                   'exist in the base DT usually means a wrong unit address/path for this release.')
                    row['dtc_warnings'] = [l for l in d.stderr.splitlines() if 'Warning' in l][:40]
                    row['dtc_warning_count'] = sum(1 for l in d.stderr.splitlines() if 'Warning' in l)
                    for probe in a.expect:
                        row.setdefault('expect', {})[probe] = probe in d.stdout
                res.append(row)
    for dtbo in a.dtbo:
        d = subprocess.run([a.dtc, '-I', 'dtb', '-O', 'dts', str(dtbo)], capture_output=True, text=True)
        fix = re.search(r'__fixups__\s*\{(.*?)\};', d.stdout, re.S)
        row = {'dtbo': str(dtbo), 'sha256': sha256(dtbo), 'unresolved_label_fixups':
               sorted(set(re.findall(r'(\w+)\s*=', fix[1]))) if fix else [],
               'overlay_name': (re.search(r'overlay-name\s*=\s*"([^"]+)"', d.stdout) or [None, None])[1],
               'compatible': (re.search(r'^\s*compatible\s*=\s*([^;]+);', d.stdout, re.M) or [None, None])[1]}
        if a.target_l4t:
            base_compat = []
            for base in a.base:
                b = subprocess.run([a.dtc, '-I', 'dtb', '-O', 'dts', str(base)], capture_output=True, text=True)
                base_compat += root_props(b.stdout)['compatible']
            row['jetson_io'] = jetson_io_check(dict(root_props(d.stdout), file=Path(dtbo).name), a.target_l4t, a.dtc,
                                               sorted(set(base_compat)), a.ignore_peer + [Path(x).name for x in a.dtbo])
        res.append(row)
    ok = all(r.get('rc', 0) == 0 and not (r.get('jetson_io') or {}).get('problems') for r in res)
    out = {'results': res, 'status': 'PASS' if ok else 'FAIL'}
    if a.json:
        write_json(a.json, out)
    print(json.dumps(out, indent=2))
    sys.exit(0 if ok else 1)


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    s = ap.add_subparsers(dest='cmd', required=True)
    c = s.add_parser('analyze'); c.add_argument('--patch', type=Path, required=True)
    c.add_argument('--tree', type=Path, required=True, help='TARGET Linux_for_Tegra/source')
    c.add_argument('--kernel-src', type=Path); c.add_argument('--soc', help='SoC dir override (default: from patch paths)')
    c.add_argument('--json', type=Path); c.set_defaults(fn=analyze)
    c = s.add_parser('skeleton'); c.add_argument('file', type=Path); c.add_argument('--props', action='store_true')
    c.set_defaults(fn=cmd_skeleton)
    c = s.add_parser('check'); c.add_argument('--dtbo', type=Path, action='append', required=True)
    c.add_argument('--base', type=Path, action='append', required=True)
    c.add_argument('--fdtoverlay', default='fdtoverlay'); c.add_argument('--dtc', default='dtc')
    c.add_argument('--expect', action='append', default=[], help='String expected in merged DT (e.g. imx662_a@42)')
    c.add_argument('--target-l4t', type=Path, help='TARGET Linux_for_Tegra: check jetson-header-name / overlay-name / '
                   'compatible against its Jetson-IO Headers and its own overlays')
    c.add_argument('--ignore-peer', action='append', default=[],
                   help="glob of target DTBOs that are not stock (e.g. the package's own, already installed): not samples")
    c.add_argument('--json', type=Path); c.set_defaults(fn=check)
    a = ap.parse_args()
    a.fn(a)


if __name__ == '__main__':
    main()
