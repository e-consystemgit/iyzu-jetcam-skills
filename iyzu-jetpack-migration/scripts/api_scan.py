#!/usr/bin/env python3
"""Driver API compatibility scan against the TARGET kernel/OOT headers (read-only, release-agnostic).

Nothing here is a hardcoded list of "API changes between version X and Y": every finding comes from
comparing the driver source with the actual target (and optionally source) headers.

Findings:
  missing_identifiers   functions/macros the driver calls that appear in no target header (but do appear in
                        the source-release headers when --source-kernel/--source-oot are given) -> removed/renamed API
  struct_members        `.member =` designators in driver struct initializers that the target struct lacks
                        (catches i2c_driver/v4l2_subdev_*_ops/dev_pm_ops/tegracam/camera_common changes)
  i2c_callbacks         driver probe/remove signatures vs target `struct i2c_driver` probe/remove prototypes
  kconfig               CONFIG_* symbols the driver/Makefile depend on and their value in the target .config
  framework             tegracam / direct-v4l2 / mixed (same signals as the driver skill's classify)
Every finding is a candidate for manual migration using the TARGET reference drivers as the model.
"""
import argparse
import json
import re
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from common import write_json  # noqa: E402

C_KEYWORDS = set('if for while switch return sizeof typeof defined do else case goto break continue '
                 '__attribute__ __builtin_expect likely unlikely ARRAY_SIZE offsetof container_of '
                 'alignof _Static_assert static_assert'.split())
IDENT = re.compile(r'\b([A-Za-z_]\w*)\s*\(')


def strip_c(text):
    """Blank comments, string and char literals with a small lexer (keeps newlines and code)."""
    out, i, n = [], 0, len(text)
    while i < n:
        c = text[i]
        if c == '/' and text.startswith('/*', i):
            j = text.find('*/', i + 2)
            j = n if j < 0 else j + 2
            out.append('\n' * text.count('\n', i, j) or ' ')
            i = j
        elif c == '/' and text.startswith('//', i):
            j = text.find('\n', i)
            i = n if j < 0 else j
        elif c in '"\'':
            j = i + 1
            while j < n and text[j] != c and text[j] != '\n':
                j += 2 if text[j] == '\\' else 1
            out.append(c + c)
            i = j + 1
        else:
            out.append(c)
            i += 1
    return ''.join(out)


def header_dirs(kernel, oot):
    dirs = []
    if kernel:
        dirs += [kernel / 'include', kernel / 'arch/arm64/include']
    if oot:
        dirs += [oot / 'include', oot / 'drivers/media/platform/tegra', oot / 'drivers/media/i2c']
    return [d for d in dirs if d.is_dir()]


def header_files(dirs):
    for d in dirs:
        yield from d.rglob('*.h')


def token_index(dirs):
    toks = set()
    for h in header_files(dirs):
        try:
            toks.update(re.findall(r'\b[A-Za-z_]\w*\b', h.read_text(errors='replace')))
        except OSError:
            pass
    return toks


def struct_body(dirs, name, cache):
    if name in cache:
        return cache[name]
    pat = re.compile(r'\bstruct\s+' + re.escape(name) + r'\s*\{')
    for h in header_files(dirs):
        try:
            t = h.read_text(errors='replace')
        except OSError:
            continue
        m = pat.search(t)
        if not m:
            continue
        i, depth = m.end(), 1
        while i < len(t) and depth:
            depth += {'{': 1, '}': -1}.get(t[i], 0)
            i += 1
        cache[name] = (strip_c(t[m.end():i - 1]), str(h))
        return cache[name]
    cache[name] = (None, None)
    return cache[name]


def driver_sources(d):
    """Driver .c/.h files, excluding kbuild-generated ones (*.mod.c, .*.cmd, built-in, modules.order)."""
    return sorted(p for p in Path(d).rglob('*') if p.suffix in ('.c', '.h') and p.is_file()
                  and not p.name.endswith('.mod.c') and not p.name.startswith('.'))


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument('--driver', type=Path, required=True, help='Driver source dir (staged copy)')
    ap.add_argument('--target-kernel', type=Path, required=True, help='Target kernel source (or headers) dir')
    ap.add_argument('--target-oot', type=Path, help='Target nvidia-oot dir')
    ap.add_argument('--target-config', type=Path, help='Target kernel .config')
    ap.add_argument('--source-kernel', type=Path, help='Source-release kernel dir (optional, sharpens missing_identifiers)')
    ap.add_argument('--source-oot', type=Path, help='Source-release nvidia-oot dir (optional)')
    ap.add_argument('--json', type=Path)
    a = ap.parse_args()

    files = driver_sources(a.driver)
    texts = {str(f): strip_c(f.read_text(errors='replace')) for f in files}
    alltext = '\n'.join(texts.values())
    tdirs = header_dirs(a.target_kernel, a.target_oot)
    if not (a.target_kernel / 'include/linux/module.h').is_file():
        out = {'driver': str(a.driver), 'target_kernel': str(a.target_kernel), 'status': 'INCOMPLETE-TARGET-HEADERS',
               'detail': 'target kernel include/linux/module.h not found: kernel headers missing, scan would be meaningless. '
                         'Extract the target kernel source (or headers) first.'}
        if a.json:
            write_json(a.json, out)
        print(json.dumps(out, indent=2))
        sys.exit(2)
    tgt = token_index(tdirs)
    src = token_index(header_dirs(a.source_kernel, a.source_oot)) if (a.source_kernel or a.source_oot) else None
    src_full = bool(a.source_kernel and src)  # filter only when the source KERNEL headers are known

    # identifiers defined by the driver itself (functions, macros) are not APIs
    local = set(re.findall(r'^\s*#\s*define\s+([A-Za-z_]\w*)', alltext, re.M))
    local |= set(re.findall(r'^[A-Za-z_][\w\s\*]*?\b([A-Za-z_]\w*)\s*\([^;{]*\)\s*\{', alltext, re.M))
    local |= set(re.findall(r'^[A-Za-z_][\w\s\*]*?\b([A-Za-z_]\w*)\s*\([^;{]*\)\s*;', alltext, re.M))
    # definition headers split by preprocessor variants: "static int f(args)\n#else ...\n{"
    local |= set(re.findall(r'^(?:static\s+)?[A-Za-z_][\w\s\*]*?\b([A-Za-z_]\w*)\s*\([^;{]*\)\s*$', alltext, re.M))
    defined_macros = set(re.findall(r'^\s*#\s*define\s+(\w+)', alltext, re.M))
    for mk in Path(a.driver).rglob('Makefile'):
        defined_macros |= set(re.findall(r'-D\s*(\w+)', mk.read_text(errors='replace')))
    called, guards = {}, {}
    for f, t in texts.items():
        stack = []
        for ln in t.splitlines():
            s = ln.strip()
            if re.match(r'#\s*if', s):
                stack.append(s)
            elif re.match(r'#\s*endif', s) and stack:
                stack.pop()
            elif re.match(r'#\s*(else|elif)', s) and stack:
                stack[-1] = stack[-1] + ' /' + s
            for m in IDENT.finditer(ln):
                n = m[1]
                if n in C_KEYWORDS or n in local:
                    continue
                called.setdefault(n, set()).add(Path(f).name)
                guards.setdefault(n, []).append(list(stack))
    missing = []
    for n, where in sorted(called.items()):
        if n in tgt:
            continue
        if src_full and n not in src:
            continue  # not a header API in the source release either (driver-local helper)
        # every use inside #ifdef X / #if defined(X) where X is never defined by the driver/Makefile -> inactive feature
        def inactive(stack):
            for g in stack:
                m = re.match(r'#\s*if(?:def\s+|\s+defined\s*\(?\s*)(\w+)', g)
                if m and m[1] not in defined_macros and '/#' not in g and not m[1].startswith(('CONFIG_', 'NV_')):
                    return m[1]
            return None
        def build_guard(stack):
            for g in stack:
                m = re.search(r'\b((?:NV|CONFIG)_\w+)', g)
                if m:
                    return m[1]
            return None
        uses = guards.get(n, [[]])
        flags = [inactive(s) for s in uses]
        bflags = [build_guard(s) for s in uses]
        if all(flags):
            state = 'inactive-feature (guarded by ' + ', '.join(sorted(set(flags))) + ')'
        elif all(bflags):
            state = 'build-guarded (' + ', '.join(sorted(set(bflags))) + '): resolved by target conftest/Kconfig at build time'
        else:
            state = 'active'
        missing.append({'identifier': n, 'used_in': sorted(where), 'use_state': state,
                        'in_source_headers': (n in src) if src is not None else 'not checked'})

    # struct initializer designators vs target struct definitions
    cache, members = {}, []
    for f, t in texts.items():
        for m in re.finditer(r'\bstruct\s+(\w+)\s+\w+(?:\[\w*\])?\s*=\s*\{', t):
            sname, i, depth = m[1], m.end(), 1
            while i < len(t) and depth:
                depth += {'{': 1, '}': -1}.get(t[i], 0)
                i += 1
            body_init = t[m.end():i - 1]
            top, d = [], 0  # keep only depth-0 text: nested initializers belong to member structs
            for ch in body_init:
                if ch == '{':
                    d += 1
                elif ch == '}':
                    d -= 1
                elif d == 0:
                    top.append(ch)
            desig = set(re.findall(r'(?<![\w\]])\.\s*(\w+)\s*=', ''.join(top)))
            if not desig:
                continue
            body, hfile = struct_body(tdirs, sname, cache)
            if body is None:
                members.append({'struct': sname, 'file': Path(f).name, 'status': 'struct not found in target headers'})
                continue
            miss = sorted(d for d in desig if not re.search(r'\b' + re.escape(d) + r'\b', body))
            if miss:
                members.append({'struct': sname, 'file': Path(f).name, 'target_header': hfile, 'missing_members': miss})

    # i2c probe/remove signatures
    i2c = {}
    body, hfile = struct_body(tdirs, 'i2c_driver', cache)
    if body:
        pm = re.search(r'int\s*\(\s*\*\s*probe\s*\)\s*\(([^)]*)\)', body)
        rm = re.search(r'(\w+)\s*\(\s*\*\s*remove\s*\)\s*\(', body)
        i2c['target'] = {'header': hfile, 'probe_args': pm and len(pm[1].split(',')),
                         'remove_returns': rm and rm[1], 'has_probe_new': bool(re.search(r'\bprobe_new\b', body))}
        drv = {}
        for key in ('probe', 'probe_new', 'remove'):
            mm = re.search(r'\.\s*' + key + r'\s*=\s*(\w+)', alltext)
            if not mm:
                continue
            fn = mm[1]
            d = re.search(r'(?:^|\n)\s*(?:static\s+)?(\w+)\s+' + re.escape(fn) + r'\s*\(([^)]*)\)\s*\{', alltext)
            if d:
                drv[key] = {'function': fn, 'returns': d[1], 'args': len(d[2].split(','))}
        i2c['driver'] = drv
        issues = []
        t = i2c['target']
        if 'probe' in drv and t['probe_args'] and drv['probe']['args'] != t['probe_args']:
            issues.append(f"probe takes {drv['probe']['args']} args, target i2c_driver.probe takes {t['probe_args']}")
            # the body may still use the dropped i2c_device_id argument (e.g. id->driver_data): changing only the
            # signature then fails to build; on a 1-arg probe use i2c_client_get_device_id(client) (Linux 6.3+)
            if t['probe_args'] == 1 and drv['probe']['args'] == 2:
                fn = drv['probe']['function']
                dm = re.search(r'(?:^|\n)\s*(?:static\s+)?\w+\s+' + re.escape(fn) + r'\s*\(([^)]*)\)\s*\{', alltext)
                idp = re.search(r'i2c_device_id\s*\*\s*(\w+)', dm[1]) if dm else None
                if dm and idp:
                    i, depth = dm.end(), 1
                    while i < len(alltext) and depth:
                        depth += {'{': 1, '}': -1}.get(alltext[i], 0)
                        i += 1
                    pbody = alltext[dm.end():i - 1]
                    uses = re.findall(r'\b' + re.escape(idp[1]) + r'\s*->\s*(\w+)', pbody)
                    if uses:
                        drv['probe']['uses_id_arg'] = sorted(set(uses))
                        issues.append(f"probe body uses its i2c_device_id argument '{idp[1]}' "
                                      f"({', '.join(sorted(set(idp[1] + '->' + u for u in uses)))}): with the target's "
                                      f"1-arg probe derive it via i2c_client_get_device_id(client)")
        if 'probe_new' in drv and not t['has_probe_new']:
            issues.append('driver uses .probe_new, target struct i2c_driver has no probe_new')
        if 'remove' in drv and t['remove_returns'] and drv['remove']['returns'] != t['remove_returns']:
            issues.append(f"remove returns {drv['remove']['returns']}, target expects {t['remove_returns']}")
        i2c['issues'] = issues
        guarded = re.findall(r'#\s*if.*\b(NV_\w+)', '\n'.join(f.read_text(errors='replace') for f in files))
        i2c['conftest_guards_in_driver'] = sorted(set(guarded))

    # Kconfig dependencies
    cfgs = set(re.findall(r'\bCONFIG_\w+', '\n'.join(f.read_text(errors='replace') for f in files)))
    for mk in Path(a.driver).rglob('Makefile'):
        cfgs |= set(re.findall(r'\bCONFIG_\w+', mk.read_text(errors='replace')))
    kcfg = {}
    if a.target_config and a.target_config.is_file():
        ct = a.target_config.read_text(errors='replace')
        for c in sorted(cfgs):
            m = re.search(rf'^{c}=(.*)$', ct, re.M)
            kcfg[c] = m[1] if m else ('n' if f'# {c} is not set' in ct else 'absent (not a target Kconfig symbol: driver/vendor flag?)')

    sig = {k: bool(re.search(p, alltext)) for k, p in {
        'tegracam_device_register': r'\btegracam_device_register\s*\(',
        'tegracam_v4l2subdev_register': r'\btegracam_v4l2subdev_register\s*\(',
        'v4l2_i2c_subdev_init': r'\bv4l2_i2c_subdev_init\s*\(',
        'v4l2_async_register_subdev': r'\bv4l2_async_register_subdev(?:_sensor)?\s*\(',
        'media_entity_pads_init': r'\bmedia_entity_pads_init\s*\(',
        'request_firmware': r'\brequest_firmware\w*\s*\(',
        'mcu_or_isp_protocol_hint': r'\bmcu\w*\s*\(|\bisp_\w+\s*\(',
    }.items()}
    tc = sig['tegracam_device_register'] and sig['tegracam_v4l2subdev_register']
    direct = sig['v4l2_i2c_subdev_init'] or sig['v4l2_async_register_subdev']
    framework = 'mixed-review' if tc and direct else 'tegracam' if tc else 'direct-v4l2' if direct else 'support-or-unknown'

    out = {'driver': str(a.driver), 'target_kernel': str(a.target_kernel), 'target_oot': str(a.target_oot) if a.target_oot else None,
           'framework': framework, 'signals': sig, 'files': [str(f) for f in files],
           'missing_identifiers': missing, 'struct_members': members, 'i2c_callbacks': i2c, 'kconfig': kconfig_or(kcfg, cfgs),
           'summary': {'missing_identifiers': len(missing), 'struct_member_issues': len([m for m in members if m.get('missing_members')]),
                       'i2c_issues': len(i2c.get('issues', [])),
                       'kconfig_not_enabled': [k for k, v in kcfg.items() if v not in ('y', 'm')]}}
    active_missing = [m for m in missing if m['use_state'] == 'active']
    out['summary']['active_missing_identifiers'] = [m['identifier'] for m in active_missing]
    out['status'] = 'REVIEW' if (active_missing or out['summary']['struct_member_issues'] or i2c.get('issues')) else 'NO-API-FINDINGS'
    if a.json:
        write_json(a.json, out)
    print(json.dumps(out, indent=2, default=list))


def kconfig_or(kcfg, cfgs):
    return kcfg if kcfg else {c: 'target .config not given' for c in sorted(cfgs)}


if __name__ == '__main__':
    main()
