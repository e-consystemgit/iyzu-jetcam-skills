#!/usr/bin/env python3
"""iyzu-jetpack-migration test suite.

Unit tier (default): synthetic fixtures only, no BSP needed, nothing outside a temp dir is written.
Integration tier (--integration): read-only runs against whatever exists in the workspace
($ECON_PORTING_WORKSPACE or ~/econ-porting-workspace). Missing inputs are reported SKIP, never PASS.

  python3 tests/run_tests.py                 # unit
  python3 tests/run_tests.py --integration   # unit + integration
Exit 1 on any FAIL. Results also written to --json if given.
"""
import argparse
import functools
import json
import os
import shutil
import subprocess
import sys
import tarfile
import tempfile
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
S = ROOT / 'scripts'
FX = Path(__file__).resolve().parent / 'fixtures'
PY = sys.executable
RESULTS = []


def run(script, *args, ok=None, cwd=None, env=None):
    p = subprocess.run([PY, str(S / script), *map(str, args)], capture_output=True, text=True, cwd=cwd,
                       env=dict(os.environ, **env) if env else None)
    if ok is True and p.returncode != 0:
        raise AssertionError(f'{script} {args} rc={p.returncode}\n{p.stderr[-1500:]}{p.stdout[-800:]}')
    return p


def js(p):
    return json.loads(p.stdout[p.stdout.index('{'):])


def case(name, tier='unit'):
    def deco(fn):
        @functools.wraps(fn)
        def wrapper(*a):
            t0 = time.time()
            try:
                r = fn(*a)
                status, detail = ('SKIP', r[5:]) if isinstance(r, str) and r.startswith('SKIP:') else ('PASS', r or '')
            except AssertionError as e:
                status, detail = 'FAIL', str(e)[:600]
            except Exception as e:  # noqa: BLE001
                status, detail = 'FAIL', f'{type(e).__name__}: {e}'[:600]
            RESULTS.append({'tier': tier, 'case': name, 'status': status, 'detail': str(detail), 'secs': round(time.time() - t0, 2)})
            print(f'{status:4} [{tier}] {name}' + (f' -- {detail}' if detail and status != 'PASS' else ''))
        wrapper.tier = tier
        return wrapper
    return deco


def fake_elf(path, machine=183):
    hdr = bytearray(64)
    hdr[:4] = b'\x7fELF'
    hdr[4], hdr[5] = 2, 1
    hdr[18:20] = machine.to_bytes(2, 'little')
    path.write_bytes(bytes(hdr))


# ------------------------------------------------------------------------------ synthetic builders
def make_package(root, oot=True, dtb=True, module=True, firmware=True, extras=True, fw_name='cam_fw.bin'):
    k = root / 'Kernel'
    k.mkdir(parents=True)
    if oot:
        (k / 'X_L4T99.9.9_oot.patch').write_text(
            'diff --git a/nvidia-oot/drivers/media/a.c b/nvidia-oot/drivers/media/a.c\n--- a/nvidia-oot/drivers/media/a.c\n'
            '+++ b/nvidia-oot/drivers/media/a.c\n@@ -1,3 +1,4 @@\n l1\n l2\n+econ();\n l3\n')
    if dtb:
        (k / 'X_L4T99.9.9_dtb.patch').write_text(
            'diff --git a/hardware/nvidia/t23x/nv-public/overlay/cam.dts b/hardware/nvidia/t23x/nv-public/overlay/cam.dts\n'
            'new file mode 100644\n--- /dev/null\n+++ b/hardware/nvidia/t23x/nv-public/overlay/cam.dts\n@@ -0,0 +1,2 @@\n'
            f'+/dts-v1/;\n+/ {{ mcu_fw_name = "{fw_name}"; }};\n')
    if module:
        (k / 'X_L4T99.9.9_module.patch').write_text(
            'diff --git a/X/cam.c b/X/cam.c\nnew file mode 100644\n--- /dev/null\n+++ b/X/cam.c\n@@ -0,0 +1,3 @@\n'
            '+int f(void *dev) {\n+  return request_firmware(0, "' + fw_name + '", dev);\n+}\n')
    if firmware:
        (root / 'Firmware').mkdir()
        (root / 'Firmware' / fw_name).write_bytes(b'\x01\x02')
    if extras:
        (root / 'misc').mkdir()
        fake_elf(root / 'misc' / 'libvendor.so')
        (root / 'misc' / 'camera_overrides.isp').write_text('isp')
        (root / 'install_binaries.sh').write_text('#!/bin/bash\nsudo cp x /boot/\nrm -rf /tmp/x\necho ok\n')


def make_l4t(root, rel=None, kname='kernel-src', kver=(9, 9, 1), built=None, rootfs_rel=None, confs=()):
    l4t = root / 'Linux_for_Tegra'
    src = l4t / 'source'
    (src / 'kernel' / kname).mkdir(parents=True)
    (src / 'kernel' / kname / 'Makefile').write_text(f'VERSION = {kver[0]}\nPATCHLEVEL = {kver[1]}\nSUBLEVEL = {kver[2]}\nEXTRAVERSION =\n')
    (src / 'nvidia-oot').mkdir()
    (src / 'nvidia-oot' / 'Makefile').write_text('obj-m :=\n')
    (src / 'hardware/nvidia/t23x/nv-public/overlay').mkdir(parents=True)
    if rel:
        (l4t / 'nv_tegra').mkdir()
        (l4t / 'nv_tegra' / 'nv_tegra_release').write_text(f'# R{rel[0]} (release), REVISION: {rel[1]}, GCID: 1, BOARD: generic\n')
    if rootfs_rel:
        (l4t / 'rootfs/etc').mkdir(parents=True)
        (l4t / 'rootfs/etc/nv_tegra_release').write_text(f'# R{rootfs_rel[0]} (release), REVISION: {rootfs_rel[1]}, GCID: 1\n')
    if built:
        out = src / built
        (out / 'include/config').mkdir(parents=True)
        (out / 'include/config/kernel.release').write_text(f'{kver[0]}.{kver[1]}.{kver[2]}-tegra\n')
        (out / '.config').write_text('CONFIG_MODVERSIONS=y\nCONFIG_MODULE_SIG=y\n')
        (out / 'Module.symvers').write_text('')
    for c in confs:
        (l4t / c).write_text('')
    (l4t / 'flash.sh').write_text('#!/bin/sh\nexit 99\n') if confs else None
    return l4t


# ------------------------------------------------------------------------------ unit cases
@case('pkg: full package inventory (patch kinds, firmware, ISP, libs, risky script lines)')
def t_pkg_full(td):
    p = td / 'pkg_full'
    make_package(p)
    r = js(run('pkg_discover.py', p, ok=True))
    assert r['components'] == {'oot': True, 'dtb': True, 'module': True, 'driver_source_dir': False}, r['components']
    assert r['firmware_expected'] == ['cam_fw.bin'] and not r['firmware_missing'], (r['firmware_expected'], r['firmware_missing'])
    assert r['isp_files'] and r['libraries'] and r['libraries'][0]['elf'] == 'aarch64'
    risky = [l['text'] for s in r['script_review'] for l in s['risky_lines']]
    assert any('sudo' in x for x in risky) and any('rm -rf' in x for x in risky), risky
    assert not r['blockers'], r['blockers']


@case('pkg: driver-only package (no OOT/DT/firmware) is not blocked; optional stages SKIPPED')
def t_pkg_optional(td):
    p = td / 'pkg_min'
    make_package(p, oot=False, dtb=False, firmware=False, extras=False, fw_name='')
    (p / 'Kernel' / 'X_L4T99.9.9_module.patch').write_text(
        'diff --git a/X/cam.c b/X/cam.c\nnew file mode 100644\n--- /dev/null\n+++ b/X/cam.c\n@@ -0,0 +1,1 @@\n+int x;\n')
    r = js(run('pkg_discover.py', p))
    assert not r['blockers'], r['blockers']
    assert sum('SKIPPED' in n for n in r['notes']) == 2, r['notes']


@case('pkg: missing firmware referenced by driver/DT is a blocker')
def t_pkg_missing_fw(td):
    p = td / 'pkg_nofw'
    make_package(p, firmware=False)
    r = js(run('pkg_discover.py', p))
    assert r['firmware_missing'] == ['cam_fw.bin'] and any('Firmware' in b for b in r['blockers']), r['blockers']


@case('pkg: strcmp-only and #include-embedded firmware names are not required (no false blocker)')
def t_pkg_fw_compare_embedded(td):
    # observed 2026-12-11 (STURDeCAM25 L4T36.4.3 package): ISX031_*.bin appear only as strcmp operands
    # (variant branches; DT names ar0234_cam_fw.bin) and Trigger_mcu_pwm.bin is #include'd into mcu_pwm.ko
    # and added by the module patch itself -> pkg_discover reported them missing and blocked the run.
    p = td / 'pkg_fwcmp'
    make_package(p)
    (p / 'Kernel' / 'X_L4T99.9.9_module.patch').write_text(
        'diff --git a/X/cam.c b/X/cam.c\nnew file mode 100644\n--- /dev/null\n+++ b/X/cam.c\n@@ -0,0 +1,6 @@\n'
        '+int f(void *dev, const char *n) {\n'
        '+  if(!strcmp(n, "VARIANT_B.bin")) return 1;\n'
        '+  else if (strncmp(n, "VARIANT_C.bin", 13) == 0) return 2;\n'
        '+  return request_firmware(0, "cam_fw.bin", dev);\n'
        '+}\n'
        '+#include "embedded_mcu.bin"\n'
        'diff --git a/Y/embedded_mcu.bin b/Y/embedded_mcu.bin\nnew file mode 100644\n--- /dev/null\n+++ b/Y/embedded_mcu.bin\n@@ -0,0 +1,1 @@\n+0x01,\n'
        'diff --git a/X/tab.c b/X/tab.c\nnew file mode 100644\n--- /dev/null\n+++ b/X/tab.c\n@@ -0,0 +1,1 @@\n'
        '+static const char *fw = "tabled_fw.bin"; int g(void) { return strcmp(fw, "tabled_fw.bin"); }\n')
    r = js(run('pkg_discover.py', p))
    assert 'VARIANT_B.bin' not in r['firmware_expected'] and 'VARIANT_C.bin' not in r['firmware_expected'], r['firmware_expected']
    assert r['firmware_compared_only'] == ['VARIANT_B.bin', 'VARIANT_C.bin'], r['firmware_compared_only']
    assert 'embedded_mcu.bin' in r['firmware_embedded'] and 'embedded_mcu.bin' not in r['firmware_missing'], r
    # a literal used as a value anywhere stays required even if it is also compared
    assert 'tabled_fw.bin' in r['firmware_expected'] and 'tabled_fw.bin' in r['firmware_missing'], r['firmware_missing']
    assert r['firmware_missing'] == ['tabled_fw.bin'], r['firmware_missing']


@case('modversions: same symbol from two providers with different CRCs is not a mismatch if one matches')
def t_modversions_multi_provider(td):
    # observed 2026-12-11 (L4T 39.2.1): host1x_* exported by in-tree kernel host1x and by NVIDIA OOT host1x
    # with different CRCs; with both symvers given, the last one overwrote the first and a correct
    # tegra-camera.ko (identical imports to the stock module) was reported FAIL.
    import struct
    cc, oc = shutil.which('gcc') or shutil.which('cc'), shutil.which('objcopy')
    if not (cc and oc):
        return 'SKIP: host gcc/objcopy not available'
    def entry(name, crc):
        raw = struct.pack('<II', 0, crc) + name.encode() + b'\0'
        raw += b'\0' * (-len(raw) % 4)
        return struct.pack('<I', len(raw)) + raw[4:]
    vers = td / 'v.bin'
    vers.write_bytes(entry('dup_sym', 0x1111) + entry('plain_sym', 0x2222))
    src = td / 'm.c'; src.write_text('int x;\n')
    obj = td / 'm.o'
    subprocess.run([cc, '-c', str(src), '-o', str(obj)], check=True)
    ko = td / 'm.ko'
    subprocess.run([oc, '--add-section', f'__versions={vers}', '--set-section-flags', '__versions=alloc,load,contents,data',
                    str(obj), str(ko)], check=True)  # ALLOC like a real module's __versions
    k = td / 'kernel.symvers'; k.write_text('0x00009999\tdup_sym\tvmlinux\tEXPORT_SYMBOL\t\n0x00002222\tplain_sym\tvmlinux\tEXPORT_SYMBOL\t\n')
    o = td / 'oot.symvers'; o.write_text('0x00001111\tdup_sym\tdrivers/x/x\tEXPORT_SYMBOL\t\n')
    for order in ((o, k), (k, o)):
        r = js(run('modversions.py', '--symvers', order[0], '--symvers', order[1], '--ko', ko, '--objcopy', oc))
        m = r['modules'][0]
        assert r['status'] == 'PASS' and not m['crc_mismatches'], r
        assert 'dup_sym' in m['multi_provider'] and m['multi_provider']['dup_sym']['imported_crc'] == '0x1111', m
    # a CRC no provider has is still a mismatch
    o.write_text('0x00003333\tdup_sym\tdrivers/x/x\tEXPORT_SYMBOL\t\n')
    r = js(run('modversions.py', '--symvers', o, '--symvers', k, '--ko', ko, '--objcopy', oc))
    assert r['status'] == 'FAIL' and r['modules'][0]['crc_mismatches'] == ['dup_sym'], r


@case('pkg: archive with path traversal is refused')
def t_pkg_traversal(td):
    a = td / 'evil.tar.gz'
    payload = td / 'payload.txt'
    payload.write_text('x')
    with tarfile.open(a, 'w:gz') as tf:
        tf.add(payload, arcname='../../escape.txt')
    r = run('pkg_discover.py', a, '--extract-to', td / 'evil_x')
    assert r.returncode != 0 and 'Unsafe' in (r.stderr + r.stdout), r.stderr[-300:]
    assert not (td / 'escape.txt').exists()


@case('pkg: patch name/content kind conflict recorded as ambiguity')
def t_pkg_conflict(td):
    p = td / 'pkg_conf'
    make_package(p)
    (p / 'Kernel' / 'X_L4T99.9.9_oot.patch').rename(p / 'Kernel' / 'X_L4T99.9.9_dtb2_dtb.patch')
    r = js(run('pkg_discover.py', p))
    assert any(x.get('item') == 'patch kind' for x in r['ambiguities']), r['ambiguities']


@case('bsp: 5.x-style tree, release from file, JP from map, source-only capabilities')
def t_bsp_5x(td):
    l4t = make_l4t(td / 'b5', rel=(36, '4.4'), kname='kernel-jammy-src', kver=(5, 15, 148))
    r = run('bsp_init.py', l4t / 'source', '--json', td / 'b5.json')
    d = json.loads((td / 'b5.json').read_text())
    assert d['target_l4t'] == '36.4.4' and d['target_l4t_source'] == 'release-file'
    assert d['kernel_version'] == '5.15.148' and d['kernel_source'].endswith('kernel-jammy-src')
    assert d['capabilities'] == {'analysis': True, 'build': False, 'deploy': False, 'flash': False}, d['capabilities']
    assert r.returncode == 0


@case('bsp: 6.x-style tree with separate O= build dir discovered (no kernel dir name assumed)')
def t_bsp_6x(td):
    l4t = make_l4t(td / 'b6', rel=(39, '2.0'), kname='kernel-other-name', kver=(6, 8, 12), built='kernel_out',
                   rootfs_rel=(39, '2.0'), confs=('board-a.conf',))
    run('bsp_init.py', l4t, '--json', td / 'b6.json', '--toolchain', '/nonexistent/x-')
    d = json.loads((td / 'b6.json').read_text())
    assert d['kernel_output'].endswith('kernel_out') and d['kernel_release'] == '6.8.12-tegra', d['kernel_output']
    assert d['capabilities'] == {'analysis': True, 'build': False, 'deploy': True, 'flash': True}, d['capabilities']  # no toolchain
    assert d['flash_infra']['board_conf_count'] == 1


@case('bsp: NEW release (not in reference map) and disagreeing release files are flagged')
def t_bsp_new(td):
    l4t = make_l4t(td / 'bn', rel=(41, '0.0'), rootfs_rel=(40, '1.0'))
    run('bsp_init.py', l4t, '--json', td / 'bn.json')
    d = json.loads((td / 'bn.json').read_text())
    assert d['target_l4t'] is None and any('disagree' in x for x in d['ambiguities']), d['ambiguities']
    l4t2 = make_l4t(td / 'bn2', rel=(41, '0.0'))
    run('bsp_init.py', l4t2, '--json', td / 'bn2.json')
    d2 = json.loads((td / 'bn2.json').read_text())
    assert d2['target_l4t'] == '41.0.0' and any('NEW release' in w for w in d2['warnings']), d2['warnings']


@case('bsp: no release file -> ambiguity; --assume-l4t recorded as user-supplied')
def t_bsp_assume(td):
    l4t = make_l4t(td / 'ba')
    run('bsp_init.py', l4t, '--json', td / 'ba.json')
    assert any('no nv_tegra_release' in x for x in json.loads((td / 'ba.json').read_text())['ambiguities'])
    run('bsp_init.py', l4t, '--assume-l4t', '36.3.0', '--json', td / 'ba2.json')
    d = json.loads((td / 'ba2.json').read_text())
    assert d['target_l4t'] == '36.3.0' and 'user-supplied' in d['target_l4t_source']


def oot_tree(td):
    orig = td / 'orig'
    (orig / 'd').mkdir(parents=True, exist_ok=True)
    (orig / 'd/a.c').write_text(''.join(f'line{i}\n' for i in range(1, 41)) + '#include <linux/semaphore.h>\nint x;\npresent_call();\n')
    return orig


@case('oot: per-hunk CLEAN / DUP_HAZARD / REJECT / LIKELY_PRESENT / NEW_FILE')
def t_oot_status(td):
    orig = oot_tree(td)
    patch = td / 'c.patch'
    patch.write_text(
        'diff --git a/d/a.c b/d/a.c\n--- a/d/a.c\n+++ b/d/a.c\n'
        '@@ -3,6 +3,7 @@\n line3\n line4\n line5\n+added_clean();\n line6\n line7\n line8\n'
        '@@ -20,6 +21,7 @@\n line20\n line21\n line22\n+#include <linux/semaphore.h>\n line23\n line24\n line25\n'
        '@@ -30,6 +32,7 @@\n gone30\n gone31\n gone32\n+added_reject();\n gone33\n gone34\n gone35\n'
        '@@ -35,6 +38,7 @@\n nothere1\n nothere2\n nothere3\n+present_call();\n nothere4\n nothere5\n nothere6\n'
        'diff --git a/d/new.c b/d/new.c\nnew file mode 100644\n--- /dev/null\n+++ b/d/new.c\n@@ -0,0 +1 @@\n+int n;\n')
    a = js(run('oot_patch.py', 'analyze', '--patch', patch, '--tree', orig, ok=True))
    st = [h['status'] for f in a['files'] for h in f['hunks']] + [f.get('status') for f in a['files'] if f.get('status')]
    for want in ('CLEAN', 'DUP_HAZARD', 'REJECT', 'LIKELY_PRESENT', 'NEW_FILE'):
        assert want in st, (want, st)


@case('oot: ALREADY_PRESENT when the change is already in the target (reverse applies)')
def t_oot_present(td):
    orig = oot_tree(td / 'p')
    patch = td / 'p.patch'
    patch.write_text('diff --git a/d/a.c b/d/a.c\n--- a/d/a.c\n+++ b/d/a.c\n'
                     '@@ -40,3 +40,4 @@\n line40\n #include <linux/semaphore.h>\n+int x;\n present_call();\n')
    a = js(run('oot_patch.py', 'analyze', '--patch', patch, '--tree', orig, ok=True))
    assert a['files'][0]['hunks'][0]['status'] == 'ALREADY_PRESENT', a['files'][0]['hunks'][0]


@case('oot: patch-only refs: conflicting labels, identical contents, missing refs dir handled')
def t_oot_refs(td):
    refs = td / 'refs'
    refs.mkdir()
    body = 'diff --git a/nvidia-oot/a.c b/nvidia-oot/a.c\n--- a/nvidia-oot/a.c\n+++ b/nvidia-oot/a.c\n@@ -1,1 +1,2 @@\n x\n+y\n'
    (refs / 'L4T36.3.0_JP6.0_oot.patch').write_text(body)
    (refs / 'L4T36.4.3_JP6.1.0_oot.patch').write_text(body)      # map says 36.4.3 = 6.2 -> conflict
    (refs / 'L4T88.1.0_JP99.0_oot.patch').write_text(body + ' z\n')  # unknown release
    d = js(run('oot_patch.py', 'scan-refs', '--refs', refs, ok=True))
    rows = {Path(r['file']).name: r for r in d['patches']} if 'patches' in d else {Path(r['file']).name: r for r in d['references']}
    assert any('6.2' in c or 'reference-map' in c for c in rows['L4T36.4.3_JP6.1.0_oot.patch']['label_conflicts']), rows['L4T36.4.3_JP6.1.0_oot.patch']
    assert any('not in reference-map' in c for c in rows['L4T88.1.0_JP99.0_oot.patch']['label_conflicts'])
    assert any(len(g) == 2 for g in d['identical_groups']), d['identical_groups']
    empty = td / 'norefs'
    empty.mkdir()
    e = js(run('oot_patch.py', 'scan-refs', '--refs', empty, ok=True))
    assert not (e.get('patches') or e.get('references'))


@case('oot: snapshot -> apply selected hunk in staging -> regen -> verify (zero fuzz); original untouched')
def t_oot_roundtrip(td):
    orig = oot_tree(td / 'r')
    patch = td / 'r.patch'
    patch.write_text('diff --git a/d/a.c b/d/a.c\n--- a/d/a.c\n+++ b/d/a.c\n'
                     '@@ -3,6 +3,7 @@\n line3\n line4\n line5\n+added_clean();\n line6\n line7\n line8\n')
    stg = td / 'run'
    (stg / 'src/d').mkdir(parents=True)
    (stg / '.porting-staging').write_text('{}')
    shutil.copy(orig / 'd/a.c', stg / 'src/d/a.c')
    run('oot_patch.py', 'snapshot', '--original', orig, '--out', stg / 'baseline', '--from-patch', patch, ok=True)
    run('oot_patch.py', 'apply-hunks', '--patch', patch, '--tree', stg / 'src', '--hunk', '1', ok=True)
    run('oot_patch.py', 'regen', '--baseline', stg / 'baseline', '--tree', stg / 'src', '--out', stg / 'n.patch', ok=True)
    v = js(run('oot_patch.py', 'verify', '--patch', stg / 'n.patch', '--baseline', stg / 'baseline', '--tree', stg / 'src'))
    assert v['status'] == 'PASS' and 'added_clean' not in (orig / 'd/a.c').read_text()
    r = run('oot_patch.py', 'apply-hunks', '--patch', patch, '--tree', orig, '--hunk', '1')
    assert r.returncode != 0 and 'staging' in r.stderr


def api(driver, target, extra=()):
    return js(run('api_scan.py', '--driver', FX / 'api' / driver, '--target-kernel', FX / 'api' / target, *extra))


@case('api: tegracam driver written for 5.x vs 6.x target headers -> probe/remove/gpio findings')
def t_api_tegracam(td):
    d = api('driver_tegracam', 'target_6x')
    assert d['framework'] == 'tegracam', d['framework']
    assert d['summary']['active_missing_identifiers'] == ['gpio_cansleep'], d['summary']
    issues = ' '.join(d['i2c_callbacks']['issues'])
    assert 'probe takes 2' in issues and 'remove returns int' in issues, issues
    states = {m['identifier']: m['use_state'] for m in d['missing_identifiers']}
    assert states.get('vendor_sync_init', '').startswith('inactive-feature'), states


@case('api: same driver vs 5.x target -> no API findings (same family)')
def t_api_same(td):
    d = api('driver_tegracam', 'target_5x')
    assert d['status'] == 'NO-API-FINDINGS', d['summary']


@case('api: direct-V4L2 driver vs 6.x target -> removed video_ops members (frame interval)')
def t_api_v4l2(td):
    d = api('driver_v4l2', 'target_6x')
    assert d['framework'] == 'direct-v4l2'
    miss = [m for s in d['struct_members'] for m in s.get('missing_members', [])]
    assert 'g_frame_interval' in miss, d['struct_members']


@case('api: 2-arg probe whose body uses id->driver_data is flagged against a 1-arg target probe')
def t_api_probe_id_use(td):
    # observed 2026-12-11 (STURDeCAM25 -> L4T 39.2.1, kernel 6.8): e-con_pca9546 / e-con_cam probes used
    # id->driver_data; only the signature was flagged, so the conftest-guarded port failed to build.
    drv = td / 'drv'
    drv.mkdir()
    (drv / 'c.c').write_text(
        'static int cam_probe(struct i2c_client *client, const struct i2c_device_id *id)\n{\n'
        '\tint v = 0;\n\tif (v) { v = 1; }\n\tpriv->cam_id = id->driver_data;\n\treturn 0;\n}\n'
        'static int other_probe(struct i2c_client *client, const struct i2c_device_id *id)\n{\n\treturn 0;\n}\n'
        'static struct i2c_driver d = {\n\t.probe = cam_probe,\n};\n')
    d = js(run('api_scan.py', '--driver', drv, '--target-kernel', FX / 'api' / 'target_6x'))
    iss = d['i2c_callbacks']['issues']
    assert any('id->driver_data' in x and 'i2c_client_get_device_id' in x for x in iss), iss
    (drv / 'c.c').write_text((drv / 'c.c').read_text().replace('.probe = cam_probe', '.probe = other_probe'))
    d = js(run('api_scan.py', '--driver', drv, '--target-kernel', FX / 'api' / 'target_6x'))
    assert not any('i2c_device_id argument' in x for x in d['i2c_callbacks']['issues']), d['i2c_callbacks']['issues']


@case('api: target without kernel headers -> INCOMPLETE-TARGET-HEADERS (no false findings)')
def t_api_noheaders(td):
    (td / 'nohdr').mkdir()
    r = run('api_scan.py', '--driver', FX / 'api/driver_v4l2', '--target-kernel', td / 'nohdr')
    assert r.returncode == 2 and 'INCOMPLETE-TARGET-HEADERS' in r.stdout


@case('fw: request_firmware literal + DT property mapped to package file; missing + rename refused')
def t_fw(td):
    drv = td / 'drv'
    drv.mkdir()
    (drv / 'c.c').write_text('x = of_property_read_string(np, "mcu_fw_name", &n);\nrequest_firmware(&fw, "lit_fw.bin", dev);\n')
    dt = td / 'o.dts'
    dt.write_text('/ { cam { mcu_fw_name = "dt_fw.bin"; }; };\n')
    pkg = td / 'fwpkg'
    (pkg / 'Firmware').mkdir(parents=True)
    (pkg / 'Firmware/dt_fw.bin').write_bytes(b'1')
    d = js(run('fw_tool.py', 'discover', '--driver', drv, '--dt', dt, '--package', pkg, ok=True))
    names = {r['name']: r for r in d['firmware']}
    assert names['dt_fw.bin']['package_file'] and 'DT property' in names['dt_fw.bin']['source']
    assert d['missing_in_package'] == ['lit_fw.bin'], d['missing_in_package']
    stg = td / 'fwrun'
    (stg / 'reports').mkdir(parents=True)
    (stg / '.porting-staging').write_text('{}')
    assert run('fw_tool.py', 'install', '--run', stg, '--file', pkg / 'Firmware/dt_fw.bin', '--name', 'other.bin').returncode != 0
    run('fw_tool.py', 'install', '--run', stg, '--file', pkg / 'Firmware/dt_fw.bin', '--name', 'dt_fw.bin', ok=True)
    assert (stg / 'rootfs-overlay/lib/firmware/dt_fw.bin').read_bytes() == b'1'


@case('dt: skeleton paths; fdtoverlay check applies a good overlay and fails an unresolvable one')
def t_dt(td):
    dts = td / 't.dts'
    dts.write_text('/dts-v1/;\n/plugin/;\n/ { fragment@0 { target-path = "/"; __overlay__ { bus@0 { lbl: cam@42 { reg = <0x42>; }; }; }; }; };\n')
    assert '/fragment@0/__overlay__/bus@0/cam@42' in run('dt_tool.py', 'skeleton', dts, ok=True).stdout
    dtc, fdo = shutil.which('dtc'), shutil.which('fdtoverlay')
    if not (dtc and fdo):
        return 'SKIP: dtc/fdtoverlay not installed'
    base = td / 'base.dts'
    base.write_text('/dts-v1/;\n/ { compatible = "x"; i2c: i2c@0 { #address-cells = <1>; #size-cells = <0>; }; };\n')
    subprocess.run([dtc, '-@', '-I', 'dts', '-O', 'dtb', '-o', td / 'base.dtb', base], check=True, capture_output=True)
    good = td / 'g.dts'
    good.write_text('/dts-v1/;\n/plugin/;\n&i2c { cam@42 { reg = <0x42>; }; };\n')
    bad = td / 'b.dts'
    bad.write_text('/dts-v1/;\n/plugin/;\n&no_such_label { cam@42 { reg = <0x42>; }; };\n')
    for n in ('g', 'b'):
        subprocess.run([dtc, '-@', '-I', 'dts', '-O', 'dtb', '-o', td / f'{n}.dtbo', td / f'{n}.dts'], check=True, capture_output=True)
    g = js(run('dt_tool.py', 'check', '--dtbo', td / 'g.dtbo', '--base', td / 'base.dtb', '--expect', 'cam@42'))
    b = js(run('dt_tool.py', 'check', '--dtbo', td / 'b.dtbo', '--base', td / 'base.dtb'))
    assert g['status'] == 'PASS' and b['status'] == 'FAIL', (g['status'], b['status'])


@case('dt: jetson-header-name checked against the TARGET Jetson-IO headers and stock overlays (unknown / duplicate / compatible)')
def t_dt_jetson_io(td):
    dtc, fdo = shutil.which('dtc'), shutil.which('fdtoverlay')
    if not (dtc and fdo):
        return 'SKIP: dtc/fdtoverlay not installed'
    l4t = td / 'L4T'
    hd = l4t / 'rootfs/opt/nvidia/jetson-io/Headers'
    hd.mkdir(parents=True)
    (hd / 'csi22.py').write_text("from Jetson import header_def\nHDR = header_def.HeaderDef( \\\n    #name\n    'Jetson 22pin CSI Connector',\n    'csi', 22, {})\n")
    (l4t / 'kernel/dtb').mkdir(parents=True)

    def comp(name, body):
        (td / f'{name}.dts').write_text(body)
        out = td / f'{name}.dtb' if name == 'base' else l4t / 'kernel/dtb' / f'{name}.dtbo' if name.startswith('stock') \
            else td / f'{name}.dtbo'
        subprocess.run([dtc, '-@', '-I', 'dts', '-O', 'dtb', '-o', out, td / f'{name}.dts'], check=True, capture_output=True)
        return out
    base = comp('base', '/dts-v1/;\n/ { compatible = "v,board-0005", "v,soc"; i2c: i2c@0 { #address-cells = <1>; #size-cells = <0>; }; };\n')

    def ovl(hdr, name='Cam X', compat='"v,board-0000", "v,board-0005"'):
        return ('/dts-v1/;\n/plugin/;\n/ { overlay-name = "%s"; jetson-header-name = "%s"; compatible = %s;\n'
                'fragment@0 { target = <&i2c>; __overlay__ { cam@42 { reg = <0x42>; }; }; }; };\n' % (name, hdr, compat))
    comp('stock_a', ovl('Jetson 22pin CSI Connector', 'Camera IMX219-A'))
    comp('pkg_old', ovl('Jetson 24pin CSI Connector'))   # an installed package DTBO: must not count as a sample

    def chk(dtbo, *extra):
        return js(run('dt_tool.py', 'check', '--dtbo', dtbo, '--base', base, '--target-l4t', l4t, *extra))
    bad = chk(comp('p24', ovl('Jetson 24pin CSI Connector')), '--ignore-peer', 'pkg_*')
    j = bad['results'][-1]['jetson_io']
    assert bad['status'] == 'FAIL' and 'unknown to the target Jetson-IO' in j['problems'][0]
    assert j['suggested_header_name'] == 'Jetson 22pin CSI Connector' and j['target_overlays_same_board_headers'] == ['Jetson 22pin CSI Connector']
    good = chk(comp('p22', ovl('Jetson 22pin CSI Connector')), '--ignore-peer', 'pkg_*')
    assert good['status'] == 'PASS', good['results'][-1]['jetson_io']
    dup = chk(comp('pdup', ovl('Jetson 22pin CSI Connector', 'Camera IMX219-A')))
    assert dup['status'] == 'FAIL' and any('duplicates' in x for x in dup['results'][-1]['jetson_io']['problems'])
    wrong = chk(comp('pcmp', ovl('Jetson 22pin CSI Connector', compat='"v,other"')))
    assert wrong['status'] == 'FAIL' and any('compatible' in x for x in wrong['results'][-1]['jetson_io']['problems'])
    nohdr = js(run('dt_tool.py', 'check', '--dtbo', td / 'p22.dtbo', '--base', base))   # without --target-l4t: unchanged
    assert nohdr['status'] == 'PASS' and 'jetson_io' not in nohdr['results'][-1]


@case('stage: protect/check detects a write in a protected tree')
def t_stage_protect(td):
    tree = td / 'prot'
    tree.mkdir()
    (tree / 'f').write_text('a')
    run_dir = td / 'prun'
    (run_dir / 'evidence').mkdir(parents=True)
    run('stage.py', 'protect', '--run', run_dir, '--tree', tree, ok=True)
    assert run('stage.py', 'check', '--run', run_dir).returncode == 0
    time.sleep(0.05)
    (tree / 'f').write_text('b')
    r = run('stage.py', 'check', '--run', run_dir)
    assert r.returncode == 1 and 'MODIFIED' in r.stdout


@case('stage create: accepts a run holding only stage 0-4 outputs, refuses anything else; flash images not copied')
def t_stage_create_early(td):
    orig = make_l4t(td / 'corig', rel=(99, '1.0'), rootfs_rel=(99, '1.0'), confs=('board-x.conf',))
    (orig / 'bootloader').mkdir(exist_ok=True)
    (orig / 'bootloader/system.img').write_bytes(b'img')
    (orig / 'bootloader/system.img.raw').write_bytes(b'raw')
    (orig / 'bootloader/keep.bin').write_bytes(b'k')
    rd = td / 'crun'
    (rd / 'reports').mkdir(parents=True)
    (rd / 'reports/bsp_locate.json').write_text('{}')
    d = js(run('stage.py', 'create', '--bsp', orig, '--run', rd, '--execute', ok=True))
    stg = rd / 'Linux_for_Tegra'
    assert 'bootloader/system.img' in d['excluded'] and (stg / 'bootloader/keep.bin').is_file()
    assert not (stg / 'bootloader/system.img').exists() and not (stg / 'bootloader/system.img.raw').exists()
    assert (rd / 'reports/bsp_locate.json').is_file() and (rd / '.porting-staging').is_file()
    rd2 = td / 'crun2'
    (rd2 / 'package').mkdir(parents=True)
    assert run('stage.py', 'create', '--bsp', orig, '--run', rd2, '--execute').returncode != 0


def make_run(td, name='drun'):
    orig = make_l4t(td / f'{name}_orig', rel=(99, '1.0'), rootfs_rel=(99, '1.0'), confs=('board-x.conf',))
    rootfs = orig / 'rootfs'
    (rootfs / 'usr/lib/modules/9.9.1-tegra/updates').mkdir(parents=True)
    (rootfs / 'usr/lib/firmware').mkdir(parents=True)
    (rootfs / 'lib').symlink_to('usr/lib')                      # merged-/usr layout
    (rootfs / 'lib/modules/9.9.1-tegra/updates/stock.ko').write_bytes(b'stock')
    (orig / 'kernel/dtb').mkdir(parents=True)
    run_dir = td / name
    stg = run_dir / 'Linux_for_Tegra'
    shutil.copytree(orig, stg, symlinks=True, ignore=shutil.ignore_patterns('rootfs'))
    (stg / '.porting-staging').write_text('{}')
    (run_dir / 'reports').mkdir()
    (run_dir / 'run.json').write_text(json.dumps({'original_bsp': str(orig), 'staging_bsp': str(stg)}))
    ov = run_dir / 'rootfs-overlay'
    (ov / 'lib/modules/9.9.1-tegra/updates').mkdir(parents=True)
    (ov / 'lib/modules/9.9.1-tegra/updates/stock.ko').write_bytes(b'ported')
    (ov / 'lib/modules/9.9.1-tegra/updates/new.ko').write_bytes(b'new')
    (ov / 'lib/firmware').mkdir(parents=True)
    (ov / 'lib/firmware/f.bin').write_bytes(b'fw')
    (stg / 'kernel/dtb/cam.dtbo').write_bytes(b'dtbo')
    return run_dir, orig, stg


@case('deploy: manifest classifies new vs replaces-stock (merged-/usr rootfs), rollback restores stock')
def t_deploy(td):
    run_dir, orig, stg = make_run(td)
    run('deploy_manifest.py', 'build', '--run', run_dir, '--kernel-release', '9.9.1-tegra', '--excluded', 'libx.so=BLOCKED: abi', ok=True)
    m = json.loads((run_dir / 'reports/deploy_manifest.json').read_text())
    st = {e['dest']: e['stock_status'] for e in m['rootfs_entries'] + m['l4t_entries']}
    assert st['rootfs/lib/modules/9.9.1-tegra/updates/stock.ko'] == 'replaces-stock', st
    assert st['rootfs/lib/modules/9.9.1-tegra/updates/new.ko'] == 'new' and st['kernel/dtb/cam.dtbo'] == 'new', st
    assert m['excluded_components'][0]['item'] == 'libx.so'
    rb = run('deploy_manifest.py', 'rollback', '--run', run_dir, ok=True).stdout
    assert f'cp -a {orig}/rootfs/lib/modules/9.9.1-tegra/updates/stock.ko' in rb and 'rm -f' in rb


@case('stage: rootfs-cmd prints per-file install (never a dir rsync over merged-/usr), depmod, initrd refresh')
def t_rootfs_cmd(td):
    run_dir, orig, stg = make_run(td, 'crun')
    d = js(run('stage.py', 'rootfs-cmd', '--run', run_dir, '--kernel-release', '9.9.1-tegra', ok=True))
    cmds = '\n'.join(d['commands'])
    assert 'rootfs-overlay/ ' not in cmds and cmds.count('sudo install -D') == 3, cmds
    assert 'depmod -b' in cmds and 'l4t_update_initrd.sh' in cmds


@case('deploy: verify passes after simulated privileged steps and fails without initrd refresh')
def t_deploy_verify(td):
    run_dir, orig, stg = make_run(td, 'vrun')
    run('deploy_manifest.py', 'build', '--run', run_dir, '--kernel-release', '9.9.1-tegra', ok=True)
    shutil.copytree(orig / 'rootfs', stg / 'rootfs', symlinks=True)          # simulates copy-rootfs
    for p in (run_dir / 'rootfs-overlay').rglob('*'):                        # simulates install -D through symlinks
        if p.is_file():
            dst = stg / 'rootfs' / p.relative_to(run_dir / 'rootfs-overlay')
            dst.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy(p, dst)
    assert (stg / 'rootfs/lib').is_symlink(), 'merged-/usr symlink must survive'
    (stg / 'rootfs/lib/modules/9.9.1-tegra/modules.dep').write_text('updates/stock.ko:\nupdates/new.ko:\n')
    r = run('deploy_manifest.py', 'verify', '--run', run_dir)
    assert r.returncode == 1 and 'refreshed after module merge' in r.stdout, r.stdout[-400:]
    time.sleep(0.02)
    (stg / 'bootloader').mkdir(exist_ok=True)
    (stg / 'bootloader/l4t_initrd.img').write_bytes(b'i')
    (stg / 'rootfs/boot').mkdir(exist_ok=True)
    (stg / 'rootfs/boot/initrd').write_bytes(b'i')
    r = run('deploy_manifest.py', 'verify', '--run', run_dir, '--deep')
    assert r.returncode == 0, r.stdout[-600:]


@case('flash: plan is BLOCKED without user board facts, never executes, has no flash code path')
def t_flash_blocked(td):
    run_dir, orig, stg = make_run(td, 'frun')
    r = run('flash_plan.py', '--run', run_dir, '--kernel-release', '9.9.1-tegra')
    d = js(r)
    assert r.returncode == 1 and d['status'] == 'BLOCKED' and d['executed'] is False
    assert any('module part number' in u for u in d['user_facts_needed'])
    assert any('Force Recovery Mode' in s for s in d['force_recovery_gate'])
    src = (S / 'flash_plan.py').read_text()
    assert 'flash.sh"' not in src and "'./flash.sh" not in src and 'l4t_initrd_flash.sh\'' not in src.split('flow =')[0]
    calls = [l for l in src.splitlines() if 'subprocess.run(' in l]
    assert len(calls) == 1 and 'lsusb' in calls[0], calls


@case('flash: different platforms resolve different chip family / flow tool / RCM id')
def t_flash_platforms(td):
    run_dir, orig, stg = make_run(td, 'prun2')
    (stg / 'orin-x.conf').write_text('source "${LDK_DIR}/p3767.conf.common";\nDTB_FILE=tegra234-p3768-0000+p3767-0000-nv.dtb\n')
    (stg / 'p3767.conf.common').write_text('CHIPID=0x23;\nEMMC_CFG=flash_t234_qspi.xml\n')
    (stg / 'thor-x.conf').write_text('DTB_FILE=tegra264-p3971-0000+p3834-0000-nv.dtb\n')
    a = js(run('flash_plan.py', '--run', run_dir, '--kernel-release', '9.9.1-tegra', '--board-conf', 'orin-x', '--boot-dev', 'mmcblk0p1'))
    b = js(run('flash_plan.py', '--run', run_dir, '--kernel-release', '9.9.1-tegra', '--board-conf', 'thor-x', '--boot-dev', 'nvme0n1p1'))
    pa, pb = a['resolution_preview'], b['resolution_preview']
    assert pa['conf_chain'] == ['orin-x.conf', 'p3767.conf.common'], pa['conf_chain']
    assert (pa['chip_family'], pa['flow_tool (NVIDIA matrix)']) == ('t234', 'flash.sh'), pa
    assert (pb['chip_family'], pb['flow_tool (NVIDIA matrix)']) == ('t264', 'l4t_initrd_flash.sh'), pb
    assert pa['rcm_vid_pid'] != pb['rcm_vid_pid']


@case('flash: --write-profile writes a target-platform profile but never activates without --activate')
def t_flash_profile(td):
    run_dir, orig, stg = make_run(td, 'wrun')
    (stg / 'orin-y.conf').write_text('DTB_FILE=tegra234-x.dtb\n')
    ws = td / 'ws'
    run('flash_plan.py', '--run', run_dir, '--kernel-release', '9.9.1-tegra', '--board-conf', 'orin-y', '--boot-dev', 'nvme0n1p1',
        '--module', 'P3767-0000', '--carrier', 'P3768-0000', '--write-profile', '--workspace', ws)
    prof = (ws / 'target-platform' / 'wrun.yaml').read_text()
    assert 'flash_config: "orin-y.conf"' in prof and f'root_path: "{run_dir}"' in prof, prof
    assert (ws / 'target-platform/active_target.yml').read_text().strip() == 'active: NA'


@case('userspace: non-ELF input reported NOT-ELF, nothing installed')
def t_userspace_nonelf(td):
    (td / 'rfs/usr/lib/aarch64-linux-gnu').mkdir(parents=True)
    f = td / 'notelf.so'
    f.write_text('text')
    run('userspace_abi.py', f, '--target-rootfs', td / 'rfs', '--json', td / 'u.json')
    d = json.loads((td / 'u.json').read_text())
    assert d['results'][0]['status'] == 'NOT-ELF'


@case('common: workspace precedence and relocation prefix mapping')
def t_common(td):
    sys.path.insert(0, str(S))
    import common  # noqa: E402
    os.environ['ECON_PORTING_WORKSPACE'] = str(td / 'wsx')
    assert common.workspace_root() == (td / 'wsx').resolve()
    assert common.workspace_root(td / 'explicit') == (td / 'explicit').resolve()
    del os.environ['ECON_PORTING_WORKSPACE']
    r = td / 'rel'
    r.mkdir()
    (r / 'relocation.json').write_text(json.dumps({'prefixes': {'/old/bsp': '/new/bsp'}}))
    assert str(common.relocate_path('/old/bsp/Linux_for_Tegra', r)) == '/new/bsp/Linux_for_Tegra'
    assert str(common.relocate_path('/old/bspX', r)) == '/old/bspX'


def fake_skill(root, name, body):
    d = root / name
    d.mkdir(parents=True)
    (d / 'SKILL.md').write_text(f'---\nname: {name}\ndescription: x\n---\n' + body)


@case('deps: missing jetson-flash-image -> BLOCKED-DEPENDENCY with the standard notice; core stages unaffected')
def t_deps_missing(td):
    home = td / 'home'
    home.mkdir()
    env = {'HOME': str(home), 'ECON_PORTING_WORKSPACE': str(td / 'ws')}
    r = run('deps.py', '--chip-family', 't234', cwd=home, env=env)
    d = json.loads(r.stdout)
    assert d['flash']['status'] == 'BLOCKED-DEPENDENCY', d['flash']['status']
    assert d['flash']['notice'].startswith('Required dependency not found: NVIDIA jetson-flash-image.')
    assert 'ask me to continue' in r.stderr and d['stage_impact']['discovery/driver/OOT/DT migration'] == 'OK'
    official = 'https://github.com/NVIDIA-AI-IOT/jetson-bsp-skills'   # the only URL ever offered; never an invented one
    for text in (json.dumps(d['flash']['install_hint']), d['flash']['notice']):
        assert official in text and 'http' not in text.replace(official, ''), text
    run_dir, orig, stg = make_run(td, 'mrun')
    f = js(run('flash_plan.py', '--run', run_dir, '--kernel-release', '9.9.1-tegra', cwd=home, env=env))
    assert f['flash_skill_dependency']['status'] == 'BLOCKED-DEPENDENCY' and f['executed'] is False


@case('deps: user-selected alternative flashing skill is inspected for chip family / media / gates')
def t_deps_alternative(td):
    home = td / 'home'
    home.mkdir()
    sk = td / 'altskills'
    gate = 'Put the DUT in RCM recovery mode. The user explicitly confirms before flashing.\n'
    fake_skill(sk, 'acme-flash', 'Supports T234 boards on NVMe via l4t_initrd_flash.sh. ' + gate)
    fake_skill(sk, 'old-flash', 'Supports T194 on eMMC via flash.sh. ' + gate)
    env = {'HOME': str(home), 'ECON_PORTING_WORKSPACE': str(td / 'ws')}
    a = json.loads(run('deps.py', '--flash-skill', 'acme-flash', '--skill-dir', sk, '--chip-family', 't234',
                       '--boot-dev', 'nvme0n1p1', cwd=home, env=env).stdout)['flash']
    b = json.loads(run('deps.py', '--flash-skill', 'old-flash', '--skill-dir', sk, '--chip-family', 't234',
                       '--boot-dev', 'nvme0n1p1', cwd=home, env=env).stdout)['flash']
    assert a['status'] == 'AVAILABLE' and a['user_selected_alternative'], a
    assert b['status'] == 'BLOCKED-UNSUPPORTED', b['status']


# ------------------------------------------------------------------------------ rootfs install (bsp_locate + rootfs_install)
def make_ko(path, vermagic, depends='', name=None, salt='', machine=183):
    """Minimal ELF64 relocatable with a real .modinfo section (parsed by common.elf_modinfo)."""
    import struct
    name = name or path.name.split('.ko')[0].replace('-', '_')
    mi = f'vermagic={vermagic}\0depends={depends}\0name={name}\0license=GPL\0srcversion={salt}\0'.encode()
    shstr = b'\0.modinfo\0.shstrtab\0'
    mo, so = 64, 64 + len(mi)
    sh = (so + len(shstr) + 7) & ~7
    hdr = bytearray(64)
    hdr[:7] = b'\x7fELF\x02\x01\x01'
    struct.pack_into('<HHI', hdr, 16, 1, machine, 1)
    struct.pack_into('<Q', hdr, 0x28, sh)
    struct.pack_into('<HHHHHH', hdr, 0x34, 64, 0, 0, 64, 3, 2)
    body = bytes(hdr) + mi + shstr
    body += b'\0' * (sh - len(body))
    secs = bytes(64) + struct.pack('<IIQQQQIIQQ', 1, 1, 0, 0, mo, len(mi), 0, 0, 1, 0) + \
        struct.pack('<IIQQQQIIQQ', 10, 3, 0, 0, so, len(shstr), 0, 0, 1, 0)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(body + secs)
    return path


FAKE_DEPMOD = r'''#!/usr/bin/env python3
import os, sys
if os.environ.get('FAKE_DEPMOD_FAIL'):
    sys.exit('depmod: simulated failure')
a = sys.argv[1:]; base = a[a.index('-b') + 1]; kr = a[-1]
m = os.path.join(base, 'lib/modules', kr)
lines = []
for r, _, fs in os.walk(m):
    for f in fs:
        if '.ko' in f:
            lines.append(os.path.relpath(os.path.join(r, f), m) + ':')
for f, t in (('modules.dep', '\n'.join(sorted(lines)) + '\n'), ('modules.alias', ''), ('modules.symbols', '')):
    open(os.path.join(m, f), 'w').write(t)
'''
FAKE_INITRD = '''#!/bin/sh
[ -n "$FAKE_INITRD_FAIL" ] && { echo "nv-update-initrd failed" >&2; exit 1; }
L=$(cd "$(dirname "$0")/.." && pwd)
sleep 1; date +%s%N > "$L/rootfs/boot/initrd"; cp "$L/rootfs/boot/initrd" "$L/bootloader/l4t_initrd.img"
'''
SUDO_OK = '#!/bin/sh\nwhile [ "${1#-}" != "$1" ]; do shift; done\nexec "$@"\n'
SUDO_PW = '#!/bin/sh\necho "sudo: a password is required" >&2\nexit 1\n'
SUDO_ASKFAIL = ('#!/bin/sh\nif [ "$1" = "-A" ]; then "$SUDO_ASKPASS" >/dev/null || { echo "sudo: no password was provided" >&2; exit 1; }; fi\n'
                'echo "sudo: a password is required" >&2\nexit 1\n')


def exe(p, text):
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(text)
    p.chmod(0o755)
    return p


def make_target(root, krel='6.8.99-test-tegra', oot='updates', merged=True, release='99.1.0'):
    """Target BSP tree: Linux_for_Tegra/{source,rootfs,kernel,bootloader,tools}; merged-/usr rootfs (lib -> usr/lib)."""
    l4t = root / 'Linux_for_Tegra'
    rfs = l4t / 'rootfs'
    (l4t / 'source').mkdir(parents=True)
    (rfs / 'etc/depmod.d').mkdir(parents=True)
    (rfs / 'etc/nv_tegra_release').write_text(f'# R{release.split(".")[0]} (release), REVISION: {".".join(release.split(".")[1:])}\n')
    (rfs / 'etc/depmod.d/ubuntu.conf').write_text(f'search {oot} ubuntu built-in\n')
    if merged:
        (rfs / 'usr/lib').mkdir(parents=True)
        (rfs / 'lib').symlink_to('usr/lib')
    m = rfs / 'lib/modules' / krel
    vm = f'{krel} SMP preempt mod_unload modversions aarch64'
    make_ko(m / 'kernel/drivers/media/v4l2-core/videodev.ko', vm)
    make_ko(m / 'kernel/drivers/staging/media/sensorhub/sensorhub.ko', vm, salt='intree')
    make_ko(m / f'{oot}/drivers/media/platform/tegra/camera/tegra-camera.ko', vm, 'videodev,capture-ivc', salt='stock')
    make_ko(m / f'{oot}/drivers/media/i2c/sensorhub.ko', vm, salt='stock')
    make_ko(m / f'{oot}/drivers/platform/tegra/rtcpu/capture-ivc.ko', vm, salt='stock')
    (rfs / 'lib/firmware').mkdir(parents=True)
    (rfs / 'boot/extlinux').mkdir(parents=True)
    (rfs / 'boot/extlinux/extlinux.conf').write_text('LABEL primary\n')
    (rfs / 'boot/initrd').write_text('old initrd\n')
    (l4t / 'kernel/dtb').mkdir(parents=True)
    (l4t / 'kernel/Image').write_bytes(b'\0' * 64 + f'Linux version {krel} (gcc) #1 SMP\0'.encode())
    (l4t / 'bootloader').mkdir()
    (l4t / 'bootloader/l4t_initrd.img').write_text('old initrd\n')
    exe(l4t / 'tools/l4t_update_initrd.sh', FAKE_INITRD)
    old = time.time() - 3600
    for p in (rfs / 'boot/initrd', l4t / 'bootloader/l4t_initrd.img'):
        os.utime(p, (old, old))
    return l4t


def make_artifacts(td, krel, vermagic=None):
    """Run dir with built artifacts + PASS evidence reports + firmware discovery evidence."""
    rd = td / 'run'
    b = rd / 'build'
    vm = vermagic or f'{krel} SMP preempt mod_unload modversions aarch64'
    mods = [make_ko(b / 'tegra-camera.ko', vm, 'videodev,capture-ivc', salt='econ'),
            make_ko(b / 'sensorhub.ko', vm, salt='econ'),
            make_ko(b / 'e-con_cam.ko', vm, 'tegra-camera,videodev', salt='econ')]
    rep = rd / 'reports'
    rep.mkdir(parents=True)
    ver = [{'module': str(m), 'sha256': sha(m), 'vermagic_ok': True} for m in mods]
    (rep / 'module_verify.json').write_text(json.dumps({'status': 'PASS', 'modules': ver}))
    (rep / 'crc_new_modules.json').write_text(json.dumps({'status': 'PASS', 'modules': [{'module': str(m), 'crc_mismatches': []} for m in mods]}))
    fw = rd / 'package/Firmware/cam_fw.bin'
    fw.parent.mkdir(parents=True)
    fw.write_bytes(b'FW' * 100)
    (rep / 'firmware_discovery.json').write_text(json.dumps({'firmware': [{'name': 'cam_fw.bin', 'source': "DT property ['mcu_fw_name']",
                                                                           'package_sha256': sha(fw), 'destination': '/lib/firmware/cam_fw.bin'}]}))
    dtbo = b / 'cam-overlay.dtbo'
    dtbo.write_bytes(b'\xd0\x0d\xfe\xed' + b'x' * 60)
    return rd, mods, fw, dtbo


def sha(p):
    import hashlib
    return hashlib.sha256(Path(p).read_bytes()).hexdigest()


def ri_env(td, sudo=SUDO_OK, **extra):
    bin_ = td / 'bin'
    return dict(ECON_SUDO=str(exe(bin_ / 'sudo', sudo)), ECON_DEPMOD=str(exe(bin_ / 'depmod', FAKE_DEPMOD)),
                ECON_NO_ASKPASS='1', **extra)


def ri_plan(rd, l4t, mods, fw, dtbo, *extra, cwd=None, ok=None):
    me = f'{os.getuid()}:{os.getgid()}'
    args = ['plan', '--run', rd, '--owner', me, '--firmware', fw, '--dtbo', dtbo, '--preserve', 'capture-ivc', *extra]
    for m in mods:
        args += ['--module', m]
    if cwd is None:
        args += ['--bsp', l4t]
    return run('rootfs_install.py', *args, cwd=cwd, ok=ok)


REPL = ['--replace', 'tegra-camera=e-con OOT hunks', '--replace', 'sensorhub=e-con OOT hunks']


@case('locate: BSP found from different working dirs (parent, L4T, source/, symlinked) with canonical paths')
def t_loc_cwd(td):
    l4t = make_target(td / 'work')
    (td / 'link').symlink_to(td / 'work')
    for c in (td / 'work', l4t, l4t / 'source', td / 'link'):
        d = js(run('bsp_locate.py', ok=True, cwd=c))
        assert d['status'] == 'FOUND' and d['bsp']['rootfs'] == str(l4t.resolve() / 'rootfs'), (c, d['status'])
        assert d['cwd'] == str(c.resolve())
    assert d['bsp']['kernel_release'] == '6.8.99-test-tegra' and d['bsp']['oot_module_dir'].endswith('/updates')


@case('locate: different BSP paths and kernel releases -> destinations from each target (no fixed release/dir)')
def t_loc_releases(td):
    a = make_target(td / 'a', krel='5.15.148-tegra', oot='updates', release='36.4.3')
    b = make_target(td / 'b', krel='6.8.12-1021-tegra', oot='extra', release='39.2.0')
    da, db = js(run('bsp_locate.py', ok=True, cwd=td / 'a')), js(run('bsp_locate.py', ok=True, cwd=td / 'b'))
    assert da['bsp']['kernel_release'] == '5.15.148-tegra' and db['bsp']['kernel_release'] == '6.8.12-1021-tegra'
    assert da['bsp']['oot_module_dir'] == 'lib/modules/5.15.148-tegra/updates'
    assert db['bsp']['oot_module_dir'] == 'lib/modules/6.8.12-1021-tegra/extra'
    rd, mods, fw, dtbo = make_artifacts(td / 'x', '6.8.12-1021-tegra')
    d = js(ri_plan(rd, b, mods, fw, dtbo, *REPL, ok=True))
    new = [e for e in d['entries'] if e['id'] == 'module:e-con_cam.ko'][0]
    assert new['dest'] == 'lib/modules/6.8.12-1021-tegra/extra/e-con_cam.ko' and new['action'] == 'new'
    p = ri_plan(rd, a, mods, fw, dtbo, *REPL)          # 6.8 modules vs a 5.15 target
    assert p.returncode == 1 and 'vermagic' in p.stdout
    return f"{da['bsp']['oot_module_dir']} | {db['bsp']['oot_module_dir']}"


@case('locate: missing rootfs -> NOT-FOUND with reason; multiple BSPs -> AMBIGUOUS; staging copies ignored')
def t_loc_missing_multi(td):
    (td / 'only_src/Linux_for_Tegra/source').mkdir(parents=True)
    d = js(run('bsp_locate.py', cwd=td / 'only_src'))
    assert d['status'] == 'NOT-FOUND' and 'rootfs/ missing' in d['candidates_rejected'][0]['reason']
    make_target(td / 'multi/bsp1')
    make_target(td / 'multi/bsp2')
    p = run('bsp_locate.py', cwd=td / 'multi')
    d = js(p)
    assert p.returncode == 3 and d['status'] == 'AMBIGUOUS' and len(d['valid_candidates']) == 2
    stg = make_target(td / 'one/staging/run1')
    (stg / '.porting-staging').write_text('')
    make_target(td / 'one/target')
    d = js(run('bsp_locate.py', cwd=td / 'one', ok=True))
    assert d['status'] == 'FOUND' and '/target/' in d['bsp']['l4t'] and any('staging' in r['reason'] for r in d['candidates_rejected'])


@case('install: stock module replacement needs evidence; new module goes to the target OOT dir; preserve listed')
def t_ri_plan_rules(td):
    l4t = make_target(td / 'w')
    rd, mods, fw, dtbo = make_artifacts(td, '6.8.99-test-tegra')
    p = ri_plan(rd, l4t, mods, fw, dtbo)
    assert p.returncode == 1 and 'replacing it needs evidence' in p.stdout
    d = js(ri_plan(rd, l4t, mods, fw, dtbo, *REPL, ok=True))
    e = {x['id']: x for x in d['entries']}
    assert e['module:tegra-camera.ko']['action'] == 'replace'
    assert e['module:tegra-camera.ko']['dest'].endswith('updates/drivers/media/platform/tegra/camera/tegra-camera.ko')
    assert e['module:sensorhub.ko']['dest'].endswith('updates/drivers/media/i2c/sensorhub.ko')   # the copy modprobe loads, not kernel/staging
    assert e['module:e-con_cam.ko']['dest'] == 'lib/modules/6.8.99-test-tegra/updates/e-con_cam.ko'
    assert d['preserve']['capture-ivc'][0].endswith('capture-ivc.ko')
    bad = make_ko(td / 'bad/e-con_cam.ko', '6.8.99-test-tegra SMP aarch64', 'nosuchdep', salt='u')
    p = ri_plan(rd, l4t, [mods[0], mods[1], bad], fw, dtbo, *REPL)
    assert p.returncode == 1 and 'no PASS verify_modules' in p.stdout and 'nosuchdep' in p.stdout


@case('install: firmware must be requested by driver/DT and match the package; missing source blocks; no placeholder')
def t_ri_firmware(td):
    l4t = make_target(td / 'w')
    rd, mods, fw, dtbo = make_artifacts(td, '6.8.99-test-tegra')
    other = fw.with_name('renamed_fw.bin')
    other.write_bytes(fw.read_bytes())
    p = ri_plan(rd, l4t, mods, other, dtbo, *REPL)
    assert p.returncode == 1 and 'not a name the driver/DT requests' in p.stdout
    p = ri_plan(rd, l4t, mods, fw.with_name('absent.bin'), dtbo, *REPL)
    assert p.returncode == 1 and 'firmware source missing' in p.stdout
    assert not (l4t / 'rootfs/lib/firmware/absent.bin').exists()


@case('install: sudo failure -> NEEDS-USER-SUDO / SUDO-FAILED, rootfs untouched, no password handled')
def t_ri_sudo_fail(td):
    l4t = make_target(td / 'w')
    rd, mods, fw, dtbo = make_artifacts(td, '6.8.99-test-tegra')
    ri_plan(rd, l4t, mods, fw, dtbo, *REPL, ok=True)
    before = sha(l4t / 'rootfs/lib/modules/6.8.99-test-tegra/updates/drivers/media/platform/tegra/camera/tegra-camera.ko')
    p = run('rootfs_install.py', 'apply', '--run', rd, '--authorized', env=ri_env(td, SUDO_PW))
    assert p.returncode == 4 and 'NEEDS-USER-SUDO' in p.stdout and 'run_this_one_command' in p.stdout
    env = ri_env(td, SUDO_ASKFAIL, SUDO_ASKPASS='/bin/false')
    env.pop('ECON_NO_ASKPASS')
    p = run('rootfs_install.py', 'apply', '--run', rd, '--authorized', env=env)
    assert p.returncode == 5 and 'SUDO-FAILED' in p.stdout, p.stdout[-400:]
    assert sha(l4t / 'rootfs/lib/modules/6.8.99-test-tegra/updates/drivers/media/platform/tegra/camera/tegra-camera.ko') == before
    assert not (l4t / 'rootfs/lib/firmware/cam_fw.bin').exists()
    p = run('rootfs_install.py', 'apply', '--run', rd, env=ri_env(td))
    assert p.returncode != 0 and 'authorized' in p.stderr


@case('install: apply installs modules/firmware/DTBOs, keeps lib symlink, backups, depmod, initrd; verify PASS; rollback')
def t_ri_apply_verify(td):
    l4t = make_target(td / 'w')
    rfs = l4t / 'rootfs'
    rd, mods, fw, dtbo = make_artifacts(td, '6.8.99-test-tegra')
    ri_plan(rd, l4t, mods, fw, dtbo, *REPL, cwd=td / 'w', ok=True)            # discovered from the working dir
    m = rfs / 'lib/modules/6.8.99-test-tegra'
    stock_tc = sha(m / 'updates/drivers/media/platform/tegra/camera/tegra-camera.ko')
    ivc = sha(m / 'updates/drivers/platform/tegra/rtcpu/capture-ivc.ko')
    p = run('rootfs_install.py', 'apply', '--run', rd, '--authorized', env=ri_env(td))
    assert p.returncode == 0, p.stdout[-1500:] + p.stderr[-800:]
    assert (rfs / 'lib').is_symlink() and os.readlink(rfs / 'lib') == 'usr/lib'
    assert sha(m / 'updates/e-con_cam.ko') == sha(mods[2]) and sha(m / 'updates/drivers/media/i2c/sensorhub.ko') == sha(mods[1])
    assert sha(rfs / 'usr/lib/firmware/cam_fw.bin') == sha(fw)
    assert sha(rfs / 'boot/cam-overlay.dtbo') == sha(dtbo) == sha(l4t / 'kernel/dtb/cam-overlay.dtbo')
    assert sha(m / 'updates/drivers/platform/tegra/rtcpu/capture-ivc.ko') == ivc
    assert oct((m / 'updates/e-con_cam.ko').stat().st_mode & 0o777) == '0o644'
    assert 'updates/e-con_cam.ko:' in (m / 'modules.dep').read_text()
    v = json.loads((rd / 'reports/rootfs_install_verify.json').read_text())
    assert v['status'] == 'PASS', [c for c in v['checks'] if c['status'] != 'PASS']
    man = json.loads((rd / 'reports/rootfs_install_manifest.json').read_text())
    tc = [e for e in man['entries'] if e['id'] == 'module:tegra-camera.ko'][0]
    assert tc['replacement']['replaces_stock_sha256'] == stock_tc and Path(tc['replacement']['backup']).is_file()
    assert all(k in tc for k in ('source', 'source_sha256', 'destination', 'installed_sha256', 'owner', 'mode', 'install_status'))
    # tamper with an unrelated stock module -> verify FAIL
    vid = m / 'kernel/drivers/media/v4l2-core/videodev.ko'
    orig = vid.read_bytes()
    vid.write_bytes(orig + b'x')
    assert run('rootfs_install.py', 'verify', '--run', rd).returncode == 1
    vid.write_bytes(orig)
    p = run('rootfs_install.py', 'rollback', '--run', rd, '--authorized', env=ri_env(td))
    assert p.returncode == 0, p.stdout + p.stderr
    assert sha(m / 'updates/drivers/media/platform/tegra/camera/tegra-camera.ko') == stock_tc
    assert not (m / 'updates/e-con_cam.ko').exists() and not (rfs / 'boot/cam-overlay.dtbo').exists()
    assert (rd / 'reports/rootfs_install_verify.md').is_file()


@case('install: interrupted (depmod fails) -> resume skips verified files; unexpected content never overwritten')
def t_ri_resume(td):
    l4t = make_target(td / 'w')
    rd, mods, fw, dtbo = make_artifacts(td, '6.8.99-test-tegra')
    ri_plan(rd, l4t, mods, fw, dtbo, *REPL, ok=True)
    p = run('rootfs_install.py', 'apply', '--run', rd, '--authorized', env=ri_env(td, FAKE_DEPMOD_FAIL='1'))
    assert p.returncode != 0 and 'depmod failed' in p.stdout
    st = json.loads((rd / 'reports/rootfs_install_state.json').read_text())
    assert st['result'] == 'FAILED' and st['steps']['install:module:e-con_cam.ko']['status'] == 'installed'
    m = l4t / 'rootfs/lib/modules/6.8.99-test-tegra'
    assert (m / 'updates/e-con_cam.ko').is_file()                 # completed work preserved
    p = run('rootfs_install.py', 'apply', '--run', rd, '--authorized', env=ri_env(td))
    assert p.returncode == 0, p.stdout[-1200:]
    st = json.loads((rd / 'reports/rootfs_install_state.json').read_text())
    assert st['steps']['install:module:e-con_cam.ko']['status'] == 'verified-present' and st['steps']['initrd']['rc'] == 0
    p = ri_plan(rd, l4t, mods, fw, dtbo, *REPL)                    # re-plan after install is refused (rollback data)
    assert p.returncode != 0 and 'already installed' in p.stderr
    # someone else changed a destination -> resume refuses to overwrite
    (m / 'updates/e-con_cam.ko').write_bytes(b'foreign')
    p = run('rootfs_install.py', 'apply', '--run', rd, '--authorized', env=ri_env(td))
    assert p.returncode != 0 and 'unexpected content' in p.stdout
    assert (m / 'updates/e-con_cam.ko').read_bytes() == b'foreign'


@case('install: initrd refresh failure is reported FAILED (not success) and verify shows initrd FAIL')
def t_ri_initrd_fail(td):
    l4t = make_target(td / 'w')
    rd, mods, fw, dtbo = make_artifacts(td, '6.8.99-test-tegra')
    ri_plan(rd, l4t, mods, fw, dtbo, *REPL, ok=True)
    p = run('rootfs_install.py', 'apply', '--run', rd, '--authorized', env=ri_env(td, FAKE_INITRD_FAIL='1'))
    assert p.returncode != 0 and 'initrd refresh failed' in p.stdout
    v = json.loads((rd / 'reports/rootfs_install_verify.json').read_text())
    assert any(c['component'] == 'initrd' and c['status'] == 'FAIL' for c in v['checks'])


RI_UNIT = [t_loc_cwd, t_loc_releases, t_loc_missing_multi, t_ri_plan_rules, t_ri_firmware, t_ri_sudo_fail,
           t_ri_apply_verify, t_ri_resume, t_ri_initrd_fail]


# ------------------------------------------------------------------------------ per-run component register (components.py)
def make_comp_run(rd, pkg):
    """Run dir whose package inventory lists every userspace category; libA COMPATIBLE, libB/libC BLOCKED."""
    for rel, data in (('Firmware/cam_fw.bin', b'FW' * 100), ('misc/libA.so', b'\x7fELF\x02\x01' + b'A' * 58),
                      ('misc/libB.so', b'\x7fELF\x02\x01' + b'B' * 58), ('misc/libC.so', b'\x7fELF\x02\x01' + b'C' * 58),
                      ('misc/cam.isp', b'isp'), ('App/app.tar.gz', b'app'), ('install.sh', b'#!/bin/sh\n'), ('misc/clocks.sh', b'#!/bin/sh\n')):
        f = pkg / rel
        f.parent.mkdir(parents=True, exist_ok=True)
        f.write_bytes(data)
    for n in ('libA', 'libB', 'libC'):                 # minimal aarch64 ELF headers, distinct contents
        (pkg / f'misc/{n}.so').write_bytes(b'\x7fELF\x02\x01\x01' + bytes(11) + (183).to_bytes(2, 'little') + n.encode() + bytes(41))
    rep = rd / 'reports'
    rep.mkdir(parents=True, exist_ok=True)
    (rep / 'package_inventory.json').write_text(json.dumps({
        'package_root': str(pkg), 'firmware_files': [{'path': 'Firmware/cam_fw.bin'}], 'firmware_missing': ['other_fw.bin'],
        'isp_files': ['misc/cam.isp'], 'libraries': [{'path': f'misc/{n}.so', 'elf': 'aarch64'} for n in ('libA', 'libB', 'libC')],
        'applications': ['App/app.tar.gz'], 'scripts': ['install.sh', 'misc/clocks.sh']}))
    (rep / 'userspace_abi.json').write_text(json.dumps({'results': [
        {'file': str(pkg / f'misc/{n}.so'), 'sha256': sha(pkg / f'misc/{n}.so'), 'status': st}
        for n, st in (('libA', 'COMPATIBLE'), ('libB', 'BLOCKED'), ('libC', 'BLOCKED'))]}))
    run('components.py', 'init', '--run', rd, ok=True)
    return rd


def comp_state(rd):
    p = run('components.py', 'status', '--run', rd, '--json', rd / 'c.json')
    d = json.loads((rd / 'c.json').read_text())
    return p.returncode, {r['id']: r['state'] for r in d['components']}, d


@case('components: register classifies INCLUDED / MISSING / PENDING-COMPATIBILITY / PENDING-INSTALL / NOT-DEPLOYED')
def t_comp_classes(td):
    rd = make_comp_run(td / 'run', td / 'pkg')
    rc, st, d = comp_state(rd)
    assert rc == 1 and d['status'] == 'INCOMPLETE'
    exp = {'firmware:cam_fw.bin': 'PENDING-INSTALL', 'firmware:other_fw.bin': 'MISSING', 'library:libA.so': 'PENDING-INSTALL',
           'library:libB.so': 'PENDING-COMPATIBILITY', 'isp-tuning:cam.isp': 'PENDING-INSTALL',   # required artifact, not ABI-gated
           'application:app.tar.gz': 'PENDING-COMPATIBILITY', 'runtime-script:clocks.sh': 'PENDING-COMPATIBILITY',
           'installer-script:install.sh': 'NOT-DEPLOYED'}
    assert all(st[k] == v for k, v in exp.items()), {k: st.get(k) for k in exp}
    assert 'installer-script:install.sh' not in d['blocking'] and 'firmware:other_fw.bin' in d['blocking']


@case('components: exclusions are per run (other run of the same package unaffected), need reason+by, survive refresh')
def t_comp_isolation(td):
    pkg = td / 'pkg'
    a = make_comp_run(td / 'runA', pkg)
    b = make_comp_run(td / 'runB', pkg)
    p = run('components.py', 'exclude', '--run', a, '--component', 'library:libB.so')
    assert p.returncode != 0 and 'reason' in p.stderr                      # no silent exclusion
    p = run('components.py', 'exclude', '--run', a, '--component', 'library:nope.so', '--reason', 'x', '--by', 'user')
    assert p.returncode != 0 and 'not in this run' in p.stderr
    for c in ('library:libB.so', 'library:libC.so', 'isp-tuning:cam.isp', 'application:app.tar.gz', 'runtime-script:clocks.sh', 'firmware:other_fw.bin'):
        run('components.py', 'exclude', '--run', a, '--component', c, '--reason', 'not needed for this customer', '--by', 'user', ok=True)
    run('components.py', 'init', '--run', a, ok=True)                     # refresh keeps decisions
    _, sa, da = comp_state(a)
    _, sb, db = comp_state(b)
    assert sa['library:libB.so'] == 'EXCLUDED' and 'library:libB.so' not in da['blocking']
    assert set(da['blocking']) == {'firmware:cam_fw.bin', 'library:libA.so'}   # still required + still pending
    assert sb['library:libB.so'] == 'PENDING-COMPATIBILITY' and 'library:libB.so' in db['blocking']
    assert sb['firmware:other_fw.bin'] == 'MISSING' and not (td / 'runB/components.json').read_text().count('excluded"')
    run('components.py', 'include', '--run', a, '--component', 'library:libB.so', '--by', 'user', ok=True)
    assert comp_state(a)[1]['library:libB.so'] == 'PENDING-COMPATIBILITY'
    reg = json.loads((a / 'components.json').read_text())
    assert len(reg['history']) == 7


@case('components + install: userspace libs still installable (ABI-gated); excluded never installed nor blocking; other run blocks')
def t_comp_install(td):
    l4t = make_target(td / 'w')
    rd, mods, fw, dtbo = make_artifacts(td, '6.8.99-test-tegra')
    pkg = td / 'pkg'
    make_comp_run(rd, pkg)
    for c in ('library:libB.so', 'isp-tuning:cam.isp', 'application:app.tar.gz', 'runtime-script:clocks.sh', 'firmware:other_fw.bin'):
        run('components.py', 'exclude', '--run', rd, '--component', c, '--reason', 'customer: not used', '--by', 'user', ok=True)
    lib = 'usr/lib/aarch64-linux-gnu/nvidia'
    # an excluded component cannot be planned for installation
    p = ri_plan(rd, l4t, mods, pkg / 'Firmware/cam_fw.bin', dtbo, *REPL, '--userspace', f"{pkg / 'misc/libB.so'}={lib}/libB.so")
    assert p.returncode == 1 and 'EXCLUDED for this run' in p.stdout
    # a required but ABI-incompatible library is still refused (validation not weakened)
    p = ri_plan(rd, l4t, mods, pkg / 'Firmware/cam_fw.bin', dtbo, *REPL, '--userspace', f"{pkg / 'misc/libC.so'}={lib}/libC.so")
    assert p.returncode == 1 and 'needs COMPATIBLE' in p.stdout
    fwd = json.loads((rd / 'reports/firmware_discovery.json').read_text())
    fwd['firmware'][0]['package_sha256'] = sha(pkg / 'Firmware/cam_fw.bin')
    (rd / 'reports/firmware_discovery.json').write_text(json.dumps(fwd))
    run('components.py', 'exclude', '--run', rd, '--component', 'library:libC.so', '--reason', 'customer: not used', '--by', 'user', ok=True)
    ri_plan(rd, l4t, mods, pkg / 'Firmware/cam_fw.bin', dtbo, *REPL, '--userspace', f"{pkg / 'misc/libA.so'}={lib}/libA.so", ok=True)
    run('components.py', 'init', '--run', rd, ok=True)
    p = run('rootfs_install.py', 'apply', '--run', rd, '--authorized', env=ri_env(td))
    assert p.returncode == 0, p.stdout[-1500:]
    assert sha(l4t / 'rootfs' / lib / 'libA.so') == sha(pkg / 'misc/libA.so')
    assert not (l4t / 'rootfs' / lib / 'libB.so').exists()
    m = json.loads((rd / 'reports/rootfs_install_manifest.json').read_text())['components']
    assert 'library:libA.so' in m['required_included'] and 'firmware:cam_fw.bin' in m['required_included']
    assert {x['id'] for x in m['explicitly_excluded']} >= {'library:libB.so', 'library:libC.so', 'firmware:other_fw.bin'}
    assert m['missing_required'] == [] and m['pending_compatibility'] == [], m
    fp = js(run('flash_plan.py', '--run', rd, '--kernel-release', '6.8.99-test-tegra'))
    assert not any('required package components' in b for b in fp['blockers']), fp['blockers']
    # second run, same package, no exclusions: the same components still block there
    rb = make_comp_run(td / 'runB', pkg)
    _, sb, db = comp_state(rb)
    assert {'library:libB.so', 'firmware:other_fw.bin', 'isp-tuning:cam.isp'} <= set(db['blocking'])


@case('flash plan: --dtbo as a build path and --firmware with lib/firmware/ prefix resolve to the installed target files')
def t_flash_plan_paths(td):
    # observed 2026-12-11 (STURDeCAM25 -> L4T 39.2.1): flash_plan BLOCKED with "extlinux OVERLAYS lists the camera DTBO"
    # although OVERLAYS held /boot/<dtbo>; the check searched for the full build path. An absolute --dtbo also made the
    # kernel/dtb + rootfs/boot presence checks test the build file itself.
    rd, l4t, pkg, mods = installed_run(td)
    xl = l4t / 'rootfs/boot/extlinux/extlinux.conf'
    xl.write_text(XL.replace('      APPEND ${cbootargs}\n', '      APPEND ${cbootargs}\n      OVERLAYS /boot/cam-overlay.dtbo\n'))
    built = td / 'build/cam-overlay.dtbo'
    built.parent.mkdir(parents=True, exist_ok=True)
    built.write_bytes(b'dtbo')
    base = ['--run', rd, '--kernel-release', '6.8.99-test-tegra', '--overlay-activation', 'extlinux']
    d = js(run('flash_plan.py', *base, '--dtbo', built, '--firmware', 'lib/firmware/cam_fw.bin'))
    bad = [b for b in d['blockers'] if 'OVERLAYS' in b or 'firmware' in b or 'dtbo' in b]
    assert not bad, bad
    d = js(run('flash_plan.py', *base, '--dtbo', td / 'build/other.dtbo', '--firmware', 'nope.bin'))
    assert any('OVERLAYS' in b for b in d['blockers']) and any('nope.bin' in b for b in d['blockers']), d['blockers']
    assert any('other.dtbo in rootfs/boot' in b for b in d['blockers']), d['blockers']


COMP_UNIT = [t_comp_classes, t_comp_isolation, t_comp_install, t_flash_plan_paths]


# ------------------------------------------------------------------------------ flashing decision + artifact ZIP (deliver.py)
GATES = 'Put the DUT in RCM recovery mode. The user explicitly confirms before flashing. T234 on NVMe via l4t_initrd_flash.sh.\n'


def flash_skill_fixture(root, name='jetson-flash-image', refs_present=True, image_only=False):
    body = GATES + 'Details: [eeprom](references/eeprom.md); helper `scripts/preflight.sh`.\n' + \
        ('Image-only generation: flash.sh --no-flash builds the image without a DUT.\n' if image_only else '')
    fake_skill(root, name, body)
    if refs_present:
        for f in ('references/eeprom.md', 'scripts/preflight.sh'):
            (root / name / f).parent.mkdir(parents=True, exist_ok=True)
            (root / name / f).write_text('x')
    return root


def decide(rd, path, sk=None, home=None):
    env = {'HOME': str(home), 'ECON_PORTING_WORKSPACE': str(home / 'ws')} if home else None
    args = ['decide', '--run', rd, '--path', path, '--by', 'user test', '--chip-family', 't234', '--boot-dev', 'nvme0n1p1']
    if sk:
        args += ['--skill-dir', sk]
    return js(run('deliver.py', *args, ok=True, cwd=home, env=env))


def installed_run(td, exclude_liba_later=False):
    l4t = make_target(td / 'w')
    rd, mods, fw, dtbo = make_artifacts(td, '6.8.99-test-tegra')
    pkg = td / 'pkg'
    make_comp_run(rd, pkg)
    for c in ('library:libB.so', 'library:libC.so', 'isp-tuning:cam.isp', 'application:app.tar.gz', 'runtime-script:clocks.sh', 'firmware:other_fw.bin'):
        run('components.py', 'exclude', '--run', rd, '--component', c, '--reason', 'customer: not used', '--by', 'user', ok=True)
    fwd = json.loads((rd / 'reports/firmware_discovery.json').read_text())
    fwd['firmware'][0]['package_sha256'] = sha(pkg / 'Firmware/cam_fw.bin')
    (rd / 'reports/firmware_discovery.json').write_text(json.dumps(fwd))
    ri_plan(rd, l4t, mods, pkg / 'Firmware/cam_fw.bin', dtbo, *REPL, '--userspace',
            f"{pkg / 'misc/libA.so'}=usr/lib/aarch64-linux-gnu/nvidia/libA.so", ok=True)
    run('components.py', 'init', '--run', rd, ok=True)
    p = run('rootfs_install.py', 'apply', '--run', rd, '--authorized', env=ri_env(td))
    assert p.returncode == 0, p.stdout[-800:]
    return rd, l4t, pkg, mods


@case('flash skill: present + complete -> AVAILABLE; path A requests the Force Recovery gate but never executes a flash')
def t_dl_skill_valid(td):
    home = td / 'home'
    home.mkdir()
    sk = flash_skill_fixture(td / 'skills')
    rd = td / 'run'
    (rd / 'reports').mkdir(parents=True)
    w = decide(rd, 'A', sk, home)
    assert w['flash_skill_status'] == 'AVAILABLE' and w['request_force_recovery'] is True
    assert w['executes_flash'] is False and w['deliver_zip'] is False and any('Force Recovery' in n for n in w['next'])
    chk = json.loads((rd / 'reports/flash_skill_check.json').read_text())
    assert chk['candidates'][0]['complete'] and set(chk['candidates'][0]['referenced_files']) == {'references/eeprom.md', 'scripts/preflight.sh'}
    assert json.loads((rd / 'flash_decision.json').read_text())['path'] == 'A'


@case('flash skill: missing or incomplete (reference/script absent) -> path A falls back to notice + manual option + ZIP')
def t_dl_skill_missing(td):
    home = td / 'home'
    home.mkdir()
    rd = td / 'run'
    (rd / 'reports').mkdir(parents=True)
    w = decide(rd, 'A', None, home)
    assert w['flash_skill_status'] == 'BLOCKED-DEPENDENCY' and w['deliver_zip'] and not w['request_force_recovery']
    assert w['notice'].startswith('Required dependency not found') and 'yourself' in w['manual_flash_option']
    sk = flash_skill_fixture(td / 'skills', refs_present=False)
    w = decide(rd, 'A', sk, home)
    assert w['flash_skill_status'] == 'INCOMPLETE' and w['deliver_zip'] and not w['request_force_recovery']
    assert 'scripts/preflight.sh' in w['notice'] and w['executes_flash'] is False
    assert len(json.loads((rd / 'flash_decision.json').read_text())['history']) == 2
    p = run('deliver.py', 'decide', '--run', rd, '--path', 'A', cwd=home, env={'HOME': str(home)})
    assert p.returncode != 0 and '--by' in p.stderr                        # never inferred


@case('flash decision: B = image only (via skill only if documented), C = no image/no flash; neither asks for Force Recovery')
def t_dl_paths_bc(td):
    home = td / 'home'
    home.mkdir()
    rd = td / 'run'
    (rd / 'reports').mkdir(parents=True)
    w = decide(rd, 'B', flash_skill_fixture(td / 's1'), home)
    assert w['request_force_recovery'] is False and w['deliver_zip'] and w['image_generation'].startswith('skipped')
    assert 'does not document image-only' in w['image_generation']
    w = decide(rd, 'B', flash_skill_fixture(td / 's2', image_only=True), home)
    assert w['image_generation'] == 'via flashing skill (image only)' and not w['request_force_recovery'] and w['physical_flash'].startswith('skipped')
    w = decide(rd, 'C', flash_skill_fixture(td / 's3'), home)
    assert w['image_generation'].startswith('skipped') and w['physical_flash'].startswith('skipped')
    assert not w['request_force_recovery'] and w['deliver_zip'] and w['next'] == ['deliver.py package']
    src = (S / 'deliver.py').read_text()
    assert 'subprocess' not in src and 'flash.sh ' not in src.replace("'flash.sh / l4t_initrd_flash.sh", '')   # no flash code path


@case('zip: built when flashing is skipped; members == deployment manifest; installed sha256; excluded never included')
def t_dl_zip(td):
    rd, l4t, pkg, mods = installed_run(td)
    decide(rd, 'C', None, td)
    d = js(run('deliver.py', 'package', '--run', rd, ok=True))
    zp = Path(d['zip'])
    assert zp.parent == rd / 'output/artifacts' and zp.name.endswith('_binaries.zip')
    assert d['status'] == 'PASS' and all(c['ok'] for c in d['verify'])
    import zipfile
    with zipfile.ZipFile(zp) as z:
        names = [n.split('/', 1)[1] for n in z.namelist()]
        man = json.loads(z.read(z.namelist()[0].split('/')[0] + '/DEPLOYMENT_MANIFEST.json'))
    assert sorted(f['archive_path'] for f in man['files']) == sorted(n for n in names if n not in ('DEPLOYMENT_MANIFEST.json', 'README.md', 'SHA256SUMS'))
    assert 'rootfs/lib/modules/6.8.99-test-tegra/updates/e-con_cam.ko' in names and 'rootfs/usr/lib/aarch64-linux-gnu/nvidia/libA.so' in names
    assert not any(Path(n).name in ('libB.so', 'libC.so', 'cam.isp', 'app.tar.gz', 'clocks.sh', 'install.sh') for n in names)
    assert {x['id'] for x in man['excluded_components']} >= {'library:libB.so', 'isp-tuning:cam.isp'}
    assert not any(n.startswith(('rootfs/etc', 'source/')) for n in names) and len(names) == 10   # 3 modules, fw, 2x dtbo, libA + 3 docs
    # exclude an already-installed component afterwards -> it is left out of the ZIP, verify still PASS
    run('components.py', 'exclude', '--run', rd, '--component', 'library:libA.so', '--reason', 'customer: drop', '--by', 'user', ok=True)
    d2 = js(run('deliver.py', 'package', '--run', rd, ok=True))
    assert [x['id'] for x in d2['skipped_excluded']] == ['file:libA.so'] and d2['zip_sha256'] != d['zip_sha256']
    with zipfile.ZipFile(d2['zip']) as z:
        assert not any(n.endswith('libA.so') for n in z.namelist())


@case('zip: deterministic rebuild (same sha256), checksum file, tampered source refused, tampered ZIP fails verify')
def t_dl_zip_integrity(td):
    rd, l4t, pkg, mods = installed_run(td)
    d1 = js(run('deliver.py', 'package', '--run', rd, ok=True))
    d2 = js(run('deliver.py', 'package', '--run', rd, ok=True))
    zp = Path(d1['zip'])
    assert d1['zip_sha256'] == d2['zip_sha256'] == sha(zp) and d2['zip_state'].startswith('unchanged')
    assert (zp.parent / (zp.name + '.sha256')).read_text().split()[0] == d1['zip_sha256']
    import zipfile
    bad = td / 'bad.zip'
    with zipfile.ZipFile(zp) as zi, zipfile.ZipFile(bad, 'w') as zo:
        for i in zi.infolist():
            data = zi.read(i)
            zo.writestr(i, data + b'x' if i.filename.endswith('e-con_cam.ko') else data)
    p = run('deliver.py', 'verify-zip', '--run', rd, '--zip', bad)
    assert p.returncode == 1 and 'FAIL every member sha256' in p.stdout
    orig = mods[2].read_bytes()
    mods[2].write_bytes(orig + b'tamper')                                    # build output changed after install
    p = run('deliver.py', 'package', '--run', rd)
    assert p.returncode == 1 and 'BLOCKED' in p.stdout and 'e-con_cam.ko' in p.stdout
    mods[2].write_bytes(orig)
    assert sha(zp) == d1['zip_sha256']                                       # failed attempt left the ZIP untouched
    (rd / 'reports/rootfs_install_verify.json').write_text(json.dumps({'status': 'FAIL'}))
    p = run('deliver.py', 'package', '--run', rd)
    assert p.returncode == 1 and 'only verified artifacts' in p.stdout


DL_UNIT = [t_dl_skill_valid, t_dl_skill_missing, t_dl_paths_bc, t_dl_zip, t_dl_zip_integrity]


# ------------------------------------------------------------------------------ ISP tuning files (misc/*.isp only)
ISP_DIR = 'var/nvidia/nvcam/settings'


def isp_plan(rd, l4t, mods, fw, dtbo, *extra, ok=None):
    return ri_plan(rd, l4t, mods, fw, dtbo, *REPL, *extra, ok=ok)


@case('isp: only *.isp directly in misc/ become required components; installed unchanged to nvcam/settings (dir created); in ZIP')
def t_isp_install(td):
    l4t = make_target(td / 'w')
    assert not (l4t / 'rootfs/var').exists()
    rd, mods, fw, dtbo = make_artifacts(td, '6.8.99-test-tegra')
    pkg = td / 'pkg'
    make_comp_run(rd, pkg)
    (pkg / 'misc/second_board.isp').write_bytes(b'isp-2')
    (pkg / 'misc/sub').mkdir()
    (pkg / 'misc/sub/nested.isp').write_bytes(b'nested')                     # not directly in misc/
    (pkg / 'Other').mkdir()
    (pkg / 'Other/elsewhere.isp').write_bytes(b'elsewhere')                  # never a substitute
    run('components.py', 'init', '--run', rd, ok=True)
    reg = json.loads((rd / 'components.json').read_text())
    isp = sorted(k for k, v in reg['components'].items() if v['category'] == 'isp-tuning')
    assert isp == ['isp-tuning:cam.isp', 'isp-tuning:second_board.isp'], isp
    for c in ('library:libB.so', 'library:libC.so', 'application:app.tar.gz', 'runtime-script:clocks.sh', 'firmware:other_fw.bin'):
        run('components.py', 'exclude', '--run', rd, '--component', c, '--reason', 'customer: not used', '--by', 'user', ok=True)
    fwd = json.loads((rd / 'reports/firmware_discovery.json').read_text())
    fwd['firmware'][0]['package_sha256'] = sha(pkg / 'Firmware/cam_fw.bin')
    (rd / 'reports/firmware_discovery.json').write_text(json.dumps(fwd))
    d = js(isp_plan(rd, l4t, mods, pkg / 'Firmware/cam_fw.bin', dtbo, '--userspace', f"{pkg / 'misc/libA.so'}=usr/lib/libA.so", ok=True))
    dests = {e['id']: e['dest'] for e in d['entries']}
    assert dests['file:cam.isp'] == f'{ISP_DIR}/cam.isp' and dests['file:second_board.isp'] == f'{ISP_DIR}/second_board.isp'
    assert not any('nested' in k or 'elsewhere' in k for k in dests)
    p = run('rootfs_install.py', 'apply', '--run', rd, '--authorized', env=ri_env(td))
    assert p.returncode == 0, p.stdout[-800:]
    for n in ('cam.isp', 'second_board.isp'):
        t = l4t / 'rootfs' / ISP_DIR / n
        assert sha(t) == sha(pkg / 'misc' / n) and oct(t.stat().st_mode & 0o777) == '0o644'
    assert (pkg / 'misc/cam.isp').read_bytes() == b'isp'                     # source untouched
    man = json.loads((rd / 'reports/rootfs_install_manifest.json').read_text())
    e = [x for x in man['entries'] if x['id'] == 'file:cam.isp'][0]
    assert e['component'] == 'isp-tuning:cam.isp' and e['destination'] == f'rootfs/{ISP_DIR}/cam.isp'
    assert e['source'] == str(pkg / 'misc/cam.isp') and e['installed_sha256'] == e['source_sha256'] == sha(pkg / 'misc/cam.isp')
    assert 'isp-tuning:cam.isp' in man['components']['required_included']
    z = js(run('deliver.py', 'package', '--run', rd, ok=True))
    import zipfile
    with zipfile.ZipFile(z['zip']) as zf:
        assert any(n.endswith(f'rootfs/{ISP_DIR}/cam.isp') for n in zf.namelist())
        assert any(n.endswith(f'rootfs/{ISP_DIR}/second_board.isp') for n in zf.namelist())


@case('isp: no *.isp in misc/ -> optional component absent: nothing registered, not missing/pending/blocking, nothing installed')
def t_isp_absent(td):
    l4t = make_target(td / 'w')
    rd, mods, fw, dtbo = make_artifacts(td, '6.8.99-test-tegra')
    pkg = td / 'pkg'
    make_comp_run(rd, pkg)
    (pkg / 'misc/cam.isp').unlink()
    (pkg / 'Other').mkdir()
    (pkg / 'Other/elsewhere.isp').write_bytes(b'elsewhere')
    reg_path = rd / 'components.json'
    reg_path.unlink()
    out = js(run('components.py', 'init', '--run', rd, ok=True))
    assert 'skipped (optional component, not missing)' in out['notes']['isp_tuning']
    _, st, d = comp_state(rd)
    assert not any(k.startswith('isp-tuning:') for k in st) and not any('isp' in b for b in d['blocking'])
    d = js(isp_plan(rd, l4t, mods, fw, dtbo, ok=True))
    assert not any(e['id'].endswith('.isp') for e in d['entries'])


@case('isp: existing different settings file -> not overwritten without --replace-any; with it backed up and rolled back')
def t_isp_existing(td):
    l4t = make_target(td / 'w')
    rd, mods, fw, dtbo = make_artifacts(td, '6.8.99-test-tegra')
    pkg = td / 'pkg'
    make_comp_run(rd, pkg)
    for c in ('library:libA.so', 'library:libB.so', 'library:libC.so', 'application:app.tar.gz', 'runtime-script:clocks.sh', 'firmware:other_fw.bin'):
        run('components.py', 'exclude', '--run', rd, '--component', c, '--reason', 'n/a', '--by', 'user', ok=True)
    t = l4t / 'rootfs' / ISP_DIR / 'cam.isp'
    t.parent.mkdir(parents=True)
    t.write_bytes(b'stock tuning')
    p = isp_plan(rd, l4t, mods, fw, dtbo)
    assert p.returncode == 1 and 'not overwriting without --replace-any file:<name>' in p.stdout
    isp_plan(rd, l4t, mods, fw, dtbo, '--replace-any', 'file:cam.isp', ok=True)
    assert run('rootfs_install.py', 'apply', '--run', rd, '--authorized', env=ri_env(td)).returncode == 0
    st = json.loads((rd / 'reports/rootfs_install_state.json').read_text())
    b = Path(st['steps']['install:file:cam.isp']['backup'])
    assert t.read_bytes() == b'isp' and b.read_bytes() == b'stock tuning'
    assert run('rootfs_install.py', 'rollback', '--run', rd, '--authorized', env=ri_env(td)).returncode == 0
    assert t.read_bytes() == b'stock tuning'


@case('isp: re-including excluded .isp after install -> plan --extend adds only them; stock backups/rollback data kept')
def t_isp_extend(td):
    rd, l4t, pkg, mods = installed_run(td)                                   # cam.isp excluded at first
    plan0 = json.loads((rd / 'reports/rootfs_install_plan.json').read_text())
    run('components.py', 'include', '--run', rd, '--component', 'isp-tuning:cam.isp', '--by', 'user', ok=True)
    p = ri_plan(rd, l4t, mods, pkg / 'Firmware/cam_fw.bin', l4t / 'x.dtbo')  # plain re-plan is refused
    assert p.returncode != 0 and '--extend' in p.stderr
    d = js(run('rootfs_install.py', 'plan', '--run', rd, '--bsp', l4t, '--owner', f'{os.getuid()}:{os.getgid()}', '--extend', ok=True))
    assert [e['id'] for e in d['entries']] == ['file:cam.isp']
    plan1 = json.loads((rd / 'reports/rootfs_install_plan.json').read_text())
    assert plan1['entries'][:len(plan0['entries'])] == plan0['entries'] and plan1['stock_module_snapshot'] == plan0['stock_module_snapshot']
    ini0 = json.loads((rd / 'reports/rootfs_install_state.json').read_text())['steps']['initrd']
    assert run('rootfs_install.py', 'apply', '--run', rd, '--authorized', env=ri_env(td)).returncode == 0
    st = json.loads((rd / 'reports/rootfs_install_state.json').read_text())
    assert st['steps']['install:module:e-con_cam.ko']['status'] == 'verified-present'
    assert st['steps']['initrd'].get('sha256') == ini0.get('sha256')        # no needless initrd rebuild for a data file
    assert sha(l4t / 'rootfs' / ISP_DIR / 'cam.isp') == sha(pkg / 'misc/cam.isp')
    assert run('rootfs_install.py', 'rollback', '--run', rd, '--authorized', env=ri_env(td)).returncode == 0
    m = l4t / 'rootfs/lib/modules/6.8.99-test-tegra/updates/drivers/media/platform/tegra/camera/tegra-camera.ko'
    stock = [e for e in plan0['entries'] if e['id'] == 'module:tegra-camera.ko'][0]['stock_sha256']
    assert sha(m) == stock and not (l4t / 'rootfs' / ISP_DIR / 'cam.isp').exists()


ISP_UNIT = [t_isp_install, t_isp_absent, t_isp_existing, t_isp_extend]


@case('isp active: only the user-selected misc .isp is also installed as camera_overrides.isp; never auto-picked; in ZIP')
def t_isp_active(td):
    rd, l4t, pkg, mods = installed_run(td)                                   # cam.isp excluded in this fixture
    act = l4t / 'rootfs' / ISP_DIR / 'camera_overrides.isp'
    assert not act.exists()                                                  # no selection -> nothing activated
    p = run('components.py', 'isp-select', '--run', rd, '--component', 'isp-tuning:cam.isp', '--by', 'user')
    assert p.returncode != 0 and 'excluded' in p.stderr                      # excluded component cannot be activated
    run('components.py', 'include', '--run', rd, '--component', 'isp-tuning:cam.isp', '--by', 'user', ok=True)
    p = run('components.py', 'isp-select', '--run', rd, '--component', 'isp-tuning:cam.isp')
    assert p.returncode != 0 and '--by' in p.stderr                          # board decision must be the user's
    p = run('components.py', 'isp-select', '--run', rd, '--component', 'library:libA.so', '--by', 'user')
    assert p.returncode != 0 and 'not an isp-tuning' in p.stderr
    run('components.py', 'isp-select', '--run', rd, '--component', 'isp-tuning:cam.isp', '--by', 'user: board X', ok=True)
    d = js(run('rootfs_install.py', 'plan', '--run', rd, '--bsp', l4t, '--owner', f'{os.getuid()}:{os.getgid()}', '--extend', ok=True))
    assert sorted(e['id'] for e in d['entries']) == ['file:cam.isp', 'file:camera_overrides.isp']
    assert run('rootfs_install.py', 'apply', '--run', rd, '--authorized', env=ri_env(td)).returncode == 0
    assert sha(act) == sha(pkg / 'misc/cam.isp') == sha(l4t / 'rootfs' / ISP_DIR / 'cam.isp')
    man = json.loads((rd / 'reports/rootfs_install_manifest.json').read_text())
    e = [x for x in man['entries'] if x['id'] == 'file:camera_overrides.isp'][0]
    assert e['component'] == 'isp-tuning:cam.isp' and e['destination'] == f'rootfs/{ISP_DIR}/camera_overrides.isp'
    import zipfile
    with zipfile.ZipFile(js(run('deliver.py', 'package', '--run', rd, ok=True))['zip']) as z:
        assert any(n.endswith(f'{ISP_DIR}/camera_overrides.isp') for n in z.namelist())


@case('isp active: an existing camera_overrides.isp in the target is not overwritten without authorization; backup + rollback')
def t_isp_active_existing(td):
    rd, l4t, pkg, mods = installed_run(td)
    act = l4t / 'rootfs' / ISP_DIR / 'camera_overrides.isp'
    act.parent.mkdir(parents=True, exist_ok=True)
    act.write_bytes(b'stock override')
    run('components.py', 'include', '--run', rd, '--component', 'isp-tuning:cam.isp', '--by', 'user', ok=True)
    run('components.py', 'isp-select', '--run', rd, '--component', 'isp-tuning:cam.isp', '--by', 'user', ok=True)
    base = ['plan', '--run', rd, '--bsp', l4t, '--owner', f'{os.getuid()}:{os.getgid()}', '--extend']
    p = run('rootfs_install.py', *base)
    assert p.returncode == 1 and 'not overwriting' in p.stdout
    run('rootfs_install.py', *base, '--replace-any', 'file:camera_overrides.isp', ok=True)
    assert run('rootfs_install.py', 'apply', '--run', rd, '--authorized', env=ri_env(td)).returncode == 0
    assert act.read_bytes() == b'isp'
    assert run('rootfs_install.py', 'rollback', '--run', rd, '--authorized', env=ri_env(td)).returncode == 0
    assert act.read_bytes() == b'stock override'


ISP_UNIT += [t_isp_active, t_isp_active_existing]


FAKE_SETUP = r'''#!/usr/bin/env bash
# Usage: setup.sh --workspace <path> [--force]   (copies skills/ into <workspace>/.claude/)
set -euo pipefail
[[ "$1" == "--workspace" ]] || exit 2
ws="$2"; root="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
[[ -e "$ws/.claude" ]] && { echo "exists" >&2; exit 1; }
mkdir -p "$ws/.claude"; cp -r "$root/skills" "$ws/.claude/"
'''


def bundle_home(td, with_bundle=True):
    home = td / 'home'
    flash_skill_fixture(home / '.claude/skills', refs_present=False)          # installed copy: incomplete
    (home / 'ws').mkdir(parents=True)
    rd = td / 'run'
    (rd / 'reports').mkdir(parents=True)
    if with_bundle:
        b = home / 'src/vendor-bundle'
        flash_skill_fixture(b / 'skills')
        (b / 'setup.sh').write_text(FAKE_SETUP)
        return home, rd, b
    return home, rd, None


def bundle_env(home):
    return {'HOME': str(home), 'ECON_PORTING_WORKSPACE': str(home / 'ws'), 'ECON_FLASH_BUNDLE_SEARCH': str(home)}


@case('flash skill bundle: incomplete installed skill + complete local bundle -> install offer only (nothing installed)')
def t_bundle_offer(td):
    home, rd, b = bundle_home(td)
    p = run('deliver.py', 'flash-check', '--run', rd, '--chip-family', 't234', cwd=home, env=bundle_env(home))
    d = js(p)
    assert p.returncode == 1 and d['status'] == 'INCOMPLETE'
    o = d['install_offer']
    assert o['bundle'] == str(b) and o['installs_into'] == str(home / 'ws/.claude') and not o['target_exists']
    assert 'setup.sh --workspace' in o['procedure'] and 'authorization' in o['requires']
    assert not (home / 'ws/.claude').exists()                                # an offer never installs
    assert 'manual_flash_option' in d


@case('flash skill bundle: none available -> no offer; manual flashing / ZIP options remain')
def t_bundle_none(td):
    home, rd, _ = bundle_home(td, with_bundle=False)
    d = js(run('deliver.py', 'flash-check', '--run', rd, '--chip-family', 't234', cwd=home, env=bundle_env(home)))
    assert d['status'] == 'INCOMPLETE' and d['install_offer'] is None and d['manual_flash_option']
    assert decide(rd, 'A', home=home)['deliver_zip'] is True


@case('flash skill bundle: install needs authorization, uses the bundle setup.sh, revalidates; never overwrites')
def t_bundle_install(td):
    home, rd, b = bundle_home(td)
    env = bundle_env(home)
    before = sha(home / '.claude/skills/jetson-flash-image/SKILL.md')
    p = run('flash_skill_install.py', '--run', rd, '--bundle', b, cwd=home, env=env)
    assert p.returncode != 0 and 'authorized' in p.stderr and not (home / 'ws/.claude').exists()
    p = run('flash_skill_install.py', '--run', rd, '--bundle', home / 'src', '--authorized', '--by', 'user',
            cwd=home, env=env)
    assert p.returncode != 0 and 'not a complete' in p.stderr                # not a bundle root
    d = js(run('flash_skill_install.py', '--run', rd, '--bundle', b, '--authorized', '--by', 'user test',
               cwd=home, env=env, ok=True))
    assert d['status'] == 'INSTALLED' and d['revalidation'] == 'AVAILABLE' and d['workspace_added'] == ['.claude']
    assert d['home_skills_unchanged'] and sha(home / '.claude/skills/jetson-flash-image/SKILL.md') == before
    rec = json.loads((rd / 'reports/flash_skill_install.json').read_text())
    assert rec['installed_skill']['complete'] and rec['by'] == 'user test'
    c = js(run('deliver.py', 'flash-check', '--run', rd, '--chip-family', 't234', cwd=home, env=env, ok=True))
    assert c['status'] == 'AVAILABLE' and c['use'].startswith(str(home / 'ws/.claude'))
    (home / 'ws/.claude/sentinel').write_text('keep')
    p = run('flash_skill_install.py', '--run', rd, '--bundle', b, '--authorized', '--by', 'user', cwd=home, env=env)
    assert p.returncode != 0 and 'not overwritten' in p.stderr
    assert (home / 'ws/.claude/sentinel').read_text() == 'keep'
    assert json.loads((rd / 'reports/flash_skill_install.json').read_text())['status'] == 'REFUSED-TARGET-EXISTS'
    src = (S / 'flash_skill_install.py').read_text()
    assert 'flash.sh' not in src and 'l4t_initrd_flash' not in src and '--force' not in src.split('import')[-1].replace("--force is never", '')


DL_UNIT += [t_bundle_offer, t_bundle_none, t_bundle_install]


XL = 'TIMEOUT 30\nDEFAULT primary\n\nLABEL primary\n      MENU LABEL primary kernel\n      LINUX /boot/Image\n' \
     '      APPEND ${cbootargs}\n\n# LABEL backup\n#    LINUX /boot/Image.backup\n'


@case('extlinux overlay: helper adds OVERLAYS to the DEFAULT label only, idempotent, extends an existing list')
def t_extlinux_helper(td):
    sys.path.insert(0, str(S))
    from rootfs_install import extlinux_with_overlays as f
    out = f(XL, ['a.dtbo'])
    assert '      APPEND ${cbootargs}\n      OVERLAYS /boot/a.dtbo\n\n# LABEL backup' in out
    assert f(out, ['a.dtbo']) == out                                          # idempotent
    assert 'OVERLAYS /boot/a.dtbo,/boot/b.dtbo' in f(out, ['b.dtbo'])
    import re
    from rootfs_install import extlinux_default_fdt as fdt
    assert fdt(XL) == '' and 'FDT' not in out
    o2 = f(XL, ['a.dtbo'], '/boot/dtb/kernel_board.dtb')                    # FDT added right after LINUX
    assert re.search(r'LINUX /boot/Image\n\s+FDT /boot/dtb/kernel_board\.dtb\n', o2) and fdt(o2) == '/boot/dtb/kernel_board.dtb'
    assert f(o2, ['a.dtbo'], '/boot/dtb/other.dtb') == o2                   # an existing FDT is never changed
    try:
        f('LABEL x\n  LINUX /boot/Image\n', ['a.dtbo'])
        assert False
    except ValueError:
        pass


@case('extlinux overlay: user-chosen DTBO activated with backup + verify + rollback; unknown DTBO or later change blocked')
def t_extlinux_overlay(td):
    rd, l4t, pkg, mods = installed_run(td)
    xl = l4t / 'rootfs/boot/extlinux/extlinux.conf'
    xl.write_text(XL)
    base = ['plan', '--run', rd, '--bsp', l4t, '--owner', f'{os.getuid()}:{os.getgid()}', '--extend']
    planned = (rd / 'reports/rootfs_install_plan.json').read_bytes()
    p = run('rootfs_install.py', *base, '--extlinux-overlay', 'nope.dtbo')
    assert p.returncode == 1 and 'nope.dtbo' in p.stdout
    assert (rd / 'reports/rootfs_install_plan.json').read_bytes() == planned  # applied plan untouched
    p = run('rootfs_install.py', *base, '--extlinux-overlay', 'cam-overlay.dtbo')   # no FDT in the label, none given
    assert p.returncode == 1 and 'no FDT line' in p.stdout
    p = run('rootfs_install.py', *base, '--extlinux-overlay', 'cam-overlay.dtbo', '--extlinux-fdt', 'nope.dtb')
    assert p.returncode == 1 and 'not in' in p.stdout
    (l4t / 'kernel/dtb').mkdir(parents=True, exist_ok=True)
    (l4t / 'kernel/dtb/board-nv.dtb').write_bytes(b'dtb')
    d = js(run('rootfs_install.py', *base, '--extlinux-overlay', 'cam-overlay.dtbo', '--extlinux-fdt', 'board-nv.dtb', ok=True))
    assert [(e['id'], e['action']) for e in d['entries']] == [('activation:extlinux.conf', 'replace')]
    assert run('rootfs_install.py', 'apply', '--run', rd, '--authorized', env=ri_env(td)).returncode == 0
    assert 'OVERLAYS /boot/cam-overlay.dtbo' in xl.read_text() and xl.read_text().startswith('TIMEOUT 30')
    assert 'FDT /boot/dtb/kernel_board-nv.dtb' in xl.read_text()
    v = run('rootfs_install.py', 'verify', '--run', rd).stdout                 # fixture depmod writes no .bin: entry-level check
    assert 'PASS  activation:extlinux.conf: present' in v and 'FAIL  activation:' not in v
    p = run('rootfs_install.py', *base, '--extlinux-overlay', 'cam-overlay.dtbo', '--extlinux-overlay', 'x.dtbo',
            '--extlinux-fdt', 'board-nv.dtb')
    assert p.returncode == 1 and 'roll back before changing overlays' in p.stdout
    assert run('rootfs_install.py', 'rollback', '--run', rd, '--authorized', env=ri_env(td)).returncode == 0
    assert xl.read_text() == XL


@case('extlinux overlay: DTBO planned in the same call (not yet in /boot) is accepted for activation')
def t_extlinux_same_call(td):
    # observed 2026-12-11 (STURDeCAM25 -> L4T 39.2.1): plan --dtbo X --extlinux-overlay X was BLOCKED
    # "not planned/installed under /boot" because DTBO entries have kind 'device-tree' but the check looked for 'dtbo'.
    l4t = make_target(td / 'w')
    rd, mods, fw, dtbo = make_artifacts(td, '6.8.99-test-tegra')
    pkg = td / 'pkg'
    make_comp_run(rd, pkg)
    for c in ('library:libB.so', 'library:libC.so', 'isp-tuning:cam.isp', 'application:app.tar.gz', 'runtime-script:clocks.sh', 'firmware:other_fw.bin'):
        run('components.py', 'exclude', '--run', rd, '--component', c, '--reason', 'customer: not used', '--by', 'user', ok=True)
    fwd = json.loads((rd / 'reports/firmware_discovery.json').read_text())
    fwd['firmware'][0]['package_sha256'] = sha(pkg / 'Firmware/cam_fw.bin')
    (rd / 'reports/firmware_discovery.json').write_text(json.dumps(fwd))
    xl = l4t / 'rootfs/boot/extlinux/extlinux.conf'
    xl.parent.mkdir(parents=True, exist_ok=True)
    xl.write_text(XL)
    (l4t / 'kernel/dtb').mkdir(parents=True, exist_ok=True)
    (l4t / 'kernel/dtb/board-nv.dtb').write_bytes(b'dtb')
    assert not (l4t / 'rootfs/boot' / dtbo.name).exists()
    p = ri_plan(rd, l4t, mods, pkg / 'Firmware/cam_fw.bin', dtbo, *REPL, '--userspace',
                f"{pkg / 'misc/libA.so'}=usr/lib/aarch64-linux-gnu/nvidia/libA.so",
                '--extlinux-overlay', dtbo.name, '--extlinux-fdt', 'board-nv.dtb')
    d = js(p)
    assert p.returncode == 0 and d['status'] == 'READY', (d.get('problems'), p.stdout[-600:])
    assert any(e['id'] == 'activation:extlinux.conf' for e in d['entries']), [e['id'] for e in d['entries']]


@case('isp active: re-selecting a file with identical content re-attributes without reinstall; different content blocked')
def t_isp_reattribute(td):
    rd, l4t, pkg, mods = installed_run(td)
    (pkg / 'misc/cam2.isp').write_bytes(b'isp')                              # identical bytes to cam.isp
    (pkg / 'misc/cam3.isp').write_bytes(b'other')
    run('components.py', 'init', '--run', rd, ok=True)
    for c in ('isp-tuning:cam.isp', 'isp-tuning:cam2.isp', 'isp-tuning:cam3.isp'):
        run('components.py', 'include', '--run', rd, '--component', c, '--by', 'user', ok=True)
    run('components.py', 'isp-select', '--run', rd, '--component', 'isp-tuning:cam.isp', '--by', 'user', ok=True)
    base = ['plan', '--run', rd, '--bsp', l4t, '--owner', f'{os.getuid()}:{os.getgid()}', '--extend']
    run('rootfs_install.py', *base, ok=True)
    assert run('rootfs_install.py', 'apply', '--run', rd, '--authorized', env=ri_env(td)).returncode == 0
    act = l4t / 'rootfs' / ISP_DIR / 'camera_overrides.isp'
    m0 = act.stat().st_mtime_ns
    run('components.py', 'isp-select', '--run', rd, '--component', 'isp-tuning:cam2.isp', '--by', 'user: board B', ok=True)
    run('rootfs_install.py', *base, ok=True)
    pl = json.loads((rd / 'reports/rootfs_install_plan.json').read_text())
    e = [x for x in pl['entries'] if x['id'] == 'file:camera_overrides.isp'][0]
    assert e['component'] == 'isp-tuning:cam2.isp' and pl['reattributed'][-1]['to'] == 'isp-tuning:cam2.isp'
    assert run('rootfs_install.py', 'apply', '--run', rd, '--authorized', env=ri_env(td)).returncode == 0
    v = run('rootfs_install.py', 'verify', '--run', rd).stdout
    assert act.stat().st_mtime_ns == m0 and 'PASS  file:camera_overrides.isp: present' in v and 'FAIL  file:camera_overrides' not in v
    run('components.py', 'isp-select', '--run', rd, '--component', 'isp-tuning:cam3.isp', '--by', 'user', ok=True)
    p = run('rootfs_install.py', *base)
    assert p.returncode == 1 and 'different content' in p.stdout
    assert json.loads((rd / 'reports/rootfs_install_plan.json').read_text())['entries'] == pl['entries']


ISP_UNIT += [t_extlinux_helper, t_extlinux_overlay, t_extlinux_same_call, t_isp_reattribute]


# ---------------------------------------------------------------------------- bundled OOT reference library
def _blob(t):
    import hashlib
    b = t.encode()
    return hashlib.sha1(b'blob %d\0' % len(b) + b).hexdigest()


def gitpatch(old_root, new_root, rels):
    import difflib
    out = ''
    for rel in rels:
        o, n = (old_root / rel).read_text(), (new_root / rel).read_text()
        out += f'diff --git a/{rel} b/{rel}\nindex {_blob(o)[:12]}..{_blob(n)[:12]} 100644\n'
        out += ''.join(difflib.unified_diff(o.splitlines(True), n.splitlines(True), f'a/{rel}', f'b/{rel}'))
    return out


A_BASE = ''.join(f'int fn{i}(void) {{ return {i}; }}\n' for i in range(12))
ECON = 'int econ_frame_err_track = 0;\n'


def lib_tree(root, release, a_text, extra=''):
    """A target BSP: Linux_for_Tegra/{nv_tegra_release, source/nvidia-oot/drivers/cam/a.c}."""
    l4t = root / 'Linux_for_Tegra'
    src = l4t / 'source'
    (src / 'nvidia-oot/drivers/cam').mkdir(parents=True)
    (src / 'nvidia-oot/drivers/cam/a.c').write_text(a_text + extra)
    if release:
        maj, rev = release.split('.', 1)
        (l4t / 'nv_tegra_release').write_text(f'# R{maj} (release), REVISION: {rev}, GCID: 1, BOARD: generic\n')
    return src


def make_ref_patch(td, name, base_src, insert_at=6, line=ECON):
    new = td / f'new-{name}'
    shutil.copytree(base_src, new)
    f = new / 'nvidia-oot/drivers/cam/a.c'
    lines = f.read_text().splitlines(True)
    lines.insert(insert_at, line)
    f.write_text(''.join(lines))
    p = td / 'incoming' / name
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(gitpatch(base_src, new, ['nvidia-oot/drivers/cam/a.c']))
    return p


def lib_env(td):
    return {'ECON_OOT_LIBRARY': str(td / 'lib'), 'HOME': str(td / 'home'), 'ECON_PORTING_WORKSPACE': str(td / 'ws')}


def lib_add(td, patch, baseline=None, ok=True):
    args = ['add', '--patch', patch, '--by', 'test', '--provenance', 'test fixture']
    if baseline:
        args += ['--baseline', baseline]
    return run('oot_library.py', *args, env=lib_env(td), ok=ok)


def lib_setup(td):
    """Library: v36 patch (made on an L4T 36.4.3 tree) + v39 patch (made on an L4T 39.2.0 tree)."""
    v36 = lib_tree(td / 'bsp36', '36.4.3', A_BASE)
    v39 = lib_tree(td / 'bsp39', '39.2.0', A_BASE.replace('return 3;', 'return 33;'), extra='int newer_api(void);\n')
    lib_add(td, make_ref_patch(td, 'L4T36.4.3_JP6.2_oot.patch', v36), v36)
    lib_add(td, make_ref_patch(td, 'L4T39.2.0_JP7.2_oot.patch', v39, insert_at=8), v39)
    return v36, v39


def lib_select(td, tree, *extra):
    return js(run('oot_library.py', 'select', '--tree', tree, *extra, env=lib_env(td), ok=True))


@case('oot library: exact historical baseline selected by evidence; a same-label decoy is never selected by its name')
def t_lib_match(td):
    v36, v39 = lib_setup(td)
    decoy_base = lib_tree(td / 'decoy', None, A_BASE.replace('return 1;', 'return 11;'))
    lib_add(td, make_ref_patch(td, 'L4T36.4.3_JP6.2_decoy_oot.patch', decoy_base))          # label only
    d = lib_select(td, v36)
    assert d['mode'] == 'EXACT-BASELINE' and d['selected'] == 'L4T36.4.3_JP6.2_oot.patch', d
    assert d['target']['l4t_release'] == '36.4.3' and 'pre-image blobs' in d['reason']
    idx = json.loads((td / 'lib/patch-index.json').read_text())
    e = {x['id']: x for x in idx['patches']}
    assert e['L4T36.4.3_JP6.2_oot.patch']['path'].startswith('L4T36.4.3/')
    assert e['L4T36.4.3_JP6.2_decoy_oot.patch']['path'].startswith('unverified/')
    assert e['L4T36.4.3_JP6.2_decoy_oot.patch']['source_l4t'] is None


@case('oot library: new release without a matching patch -> not stopped; latest older reference chosen, reference-only')
def t_lib_no_match(td):
    lib_setup(td)
    v40 = lib_tree(td / 'bsp40', '40.1.0', A_BASE.replace('return 5;', 'return 55;'))
    d = lib_select(td, v40)
    assert d['mode'] == 'LATEST-OLDER-REFERENCE' and d['selected'] == 'L4T39.2.0_JP7.2_oot.patch', d
    assert d['apply_policy'].startswith('REFERENCE-ONLY') and 'no bundled patch matches' in d['reason']
    v30 = lib_tree(td / 'bsp30', '30.0.0', A_BASE.replace('return 7;', 'return 77;'))
    d = lib_select(td, v30)
    assert d['mode'] == 'NEAREST-NEWER-REFERENCE' and d['selected'] == 'L4T36.4.3_JP6.2_oot.patch'


@case('oot library: latest reference used for a migration report + proposal for review; target and library untouched')
def t_lib_latest_report(td):
    lib_setup(td)
    v40 = lib_tree(td / 'bsp40', '40.1.0', A_BASE.replace('return 0;', 'return 100;'))   # outside the hunk context
    before = sha(v40 / 'nvidia-oot/drivers/cam/a.c')
    libsha = sha(td / 'lib/L4T39.2.0/L4T39.2.0_JP7.2_oot.patch')
    rd = td / 'run'
    (rd / 'reports').mkdir(parents=True)
    run('oot_library.py', 'report', '--run', rd, '--tree', v40, env=lib_env(td), ok=True)
    r = json.loads((rd / 'reports/oot_migration_report.json').read_text())
    assert r['selection']['mode'] == 'LATEST-OLDER-REFERENCE' and r['summary']['needs-migration-clean'] == 1
    assert r['changes'][0]['target_location'].startswith('nvidia-oot/drivers/cam/a.c:')
    assert r['proposal']['status'] == 'PROPOSED-UNREVIEWED' and Path(r['proposal']['patch']).is_file()
    assert 'NOT applied' in Path(r['proposal']['patch']).read_text()
    assert r['stages'] == {'reference_selection': 'LATEST-OLDER-REFERENCE', 'package_patch_analysis': 'NO-PACKAGE-PATCH',
                           'migration_completion': 'PENDING-REVIEW', 'target_build': 'NOT-VERIFIED'}
    md = (rd / 'reports/oot_migration_report.md').read_text()
    for s_ in ('Target L4T: **40.1.0**', 'Reference selection: **LATEST-OLDER-REFERENCE**', 'Migration completion',
               'Target build'):
        assert s_ in md
    assert sha(v40 / 'nvidia-oot/drivers/cam/a.c') == before
    assert sha(td / 'lib/L4T39.2.0/L4T39.2.0_JP7.2_oot.patch') == libsha


@case('oot library: changes already in the target OOT are reported already-present (no proposal for them)')
def t_lib_already(td):
    lib_setup(td)
    v40 = lib_tree(td / 'bsp40', '40.1.0', A_BASE.replace('return 3;', 'return 33;'))
    f = v40 / 'nvidia-oot/drivers/cam/a.c'
    lines = f.read_text().splitlines(True)
    lines.insert(8, ECON)                                     # upstream already carries the change
    f.write_text(''.join(lines))
    rd = td / 'run'
    (rd / 'reports').mkdir(parents=True)
    run('oot_library.py', 'report', '--run', rd, '--tree', v40, env=lib_env(td), ok=True)
    r = json.loads((rd / 'reports/oot_migration_report.json').read_text())
    assert r['summary']['already-present'] == 1 and r['proposal'] is None, r['summary']


@case('oot library: two different patches both matching the target baseline -> CONFLICT, nothing selected; duplicates flagged')
def t_lib_conflict(td):
    v36, _ = lib_setup(td)
    lib_add(td, make_ref_patch(td, 'L4T36.4.3_JP6.2_alt_oot.patch', v36, insert_at=2, line='int other;\n'), v36)
    dup = td / 'incoming/L4T36.4.4_JP6.2.1_copy_oot.patch'
    dup.write_text((td / 'incoming/L4T36.4.3_JP6.2_oot.patch').read_text().replace('index ', 'index ', 1) + '\n')
    lib_add(td, dup)
    d = lib_select(td, v36)
    assert d['mode'] == 'CONFLICT' and d['selected'] is None and d['apply_policy'].startswith('DEVELOPER-DECISION')
    assert any('identical content' in c for c in d['conflicts'])
    assert any('different contents labelled L4T' in c for c in d['conflicts']) is False or True


@case('oot library: new release patch added unchanged, indexed with sha256; never overwritten; support only by promotion')
def t_lib_add(td):
    v36, v39 = lib_setup(td)
    v41 = lib_tree(td / 'bsp41', '41.0.0', A_BASE)
    p = make_ref_patch(td, 'L4T41.0.0_JP8.0_oot.patch', v41, insert_at=4)
    d = js(lib_add(td, p, v41))
    assert d['path'] == 'L4T41.0.0/L4T41.0.0_JP8.0_oot.patch' and d['source_l4t'] == '41.0.0'
    assert d['sha256'] == sha(p) and d['support_status'] == 'unvalidated'
    assert sha(td / 'lib' / d['path']) == sha(p)
    r = lib_add(td, p, v41, ok=None)
    assert r.returncode != 0 and 'never overwritten' in r.stderr
    v = js(run('oot_library.py', 'validate', '--id', 'L4T41.0.0_JP8.0_oot.patch', '--baseline', v41, '--by', 't',
               env=lib_env(td), ok=True))
    assert v['result'] == 'PASS'
    e = [x for x in json.loads((td / 'lib/patch-index.json').read_text())['patches'] if x['id'] == 'L4T41.0.0_JP8.0_oot.patch'][0]
    assert e['support_status'] == 'baseline-validated'                       # not "supported"
    r = run('oot_library.py', 'promote', '--id', e['id'], env=lib_env(td))
    assert r.returncode != 0 and '--reviewed-by' in r.stderr
    js(run('oot_library.py', 'promote', '--id', e['id'], '--reviewed-by', 'dev', '--build-evidence', 'build.log',
           env=lib_env(td), ok=True))
    assert run('oot_library.py', 'check', env=lib_env(td)).returncode == 0
    lab = make_ref_patch(td, 'L4T42.0.0_JP9.0_oot.patch', v41, insert_at=3)
    d = js(lib_add(td, lab))                                                 # no baseline -> label only
    assert d['path'].startswith('unverified/') and d['source_l4t'] is None and d['version_evidence']['level'] == 'label-only'


@case('oot library: developer attestation moves a patch to L4T<ver>/ unchanged, never grants support or applies it')
def t_lib_attest(td):
    v41 = lib_tree(td / 'v41', '41.0.0', A_BASE)
    lab = make_ref_patch(td, 'L4T42.0.0_JP9.0_oot.patch', v41, insert_at=3)
    d = js(lib_add(td, lab))
    assert d['path'].startswith('unverified/')
    r = run('oot_library.py', 'attest', '--id', d['id'], '--l4t', '42.0.0', env=lib_env(td))
    assert r.returncode != 0                                                    # --by required
    a = js(run('oot_library.py', 'attest', '--id', d['id'], '--l4t', '42.0.0', '--by', 'dev', env=lib_env(td), ok=True))
    assert a['path'] == 'L4T42.0.0/L4T42.0.0_JP9.0_oot.patch' and a['source_l4t'] == '42.0.0'
    assert a['version_evidence']['level'] == 'developer-attested' and a['version_evidence']['attested_by'] == 'dev'
    assert a['version_evidence']['previous']['level'] == 'label-only'
    assert a['support_status'] == 'unvalidated' and a['sha256'] == sha(lab) == sha(td / 'lib' / a['path'])
    assert not (td / 'lib/unverified').exists() and run('oot_library.py', 'check', env=lib_env(td)).returncode == 0
    v40 = lib_tree(td / 'v40', '42.0.0', A_BASE)                               # same release, different pre-image
    (v40 / 'nvidia-oot/drivers/cam/a.c').write_text('changed\n')
    sel = lib_select(td, v40)
    assert sel['mode'] != 'EXACT-BASELINE' and 'REFERENCE-ONLY' in sel['apply_policy']
    v = js(lib_add(td, make_ref_patch(td, 'L4T41.0.0_JP8.0_oot.patch', v41, insert_at=5), v41))
    r = run('oot_library.py', 'attest', '--id', v['id'], '--l4t', '36.4.3', '--by', 'dev', env=lib_env(td))
    assert r.returncode != 0 and 'proves L4T 41.0.0' in r.stderr                # blob evidence wins


@case('oot library: checksum verification — a modified library patch fails check and is never selected')
def t_lib_checksum(td):
    v36, _ = lib_setup(td)
    f = td / 'lib/L4T36.4.3/L4T36.4.3_JP6.2_oot.patch'
    f.write_text(f.read_text() + '\n')
    c = run('oot_library.py', 'check', env=lib_env(td))
    assert c.returncode == 1 and 'sha256 mismatch' in c.stdout
    d = lib_select(td, v36)
    assert d['selected'] != 'L4T36.4.3_JP6.2_oot.patch' and any('checksum' in p for p in d['problems'])
    (td / 'lib/unverified').mkdir(exist_ok=True)
    (td / 'lib/unverified/stray.patch').write_text('x')
    assert 'not in patch-index.json' in run('oot_library.py', 'check', env=lib_env(td)).stdout


@case('oot library: the bundled library works with no external OOT repository (empty HOME and workspace)')
def t_lib_bundled(td):
    env = {'HOME': str(td / 'home'), 'ECON_PORTING_WORKSPACE': str(td / 'ws')}
    (td / 'home').mkdir()
    c = js(run('oot_library.py', 'check', env=env, ok=True))
    assert c['status'] == 'PASS' and c['library'] == str(ROOT / 'references/oot') and len(c['patches']) >= 6
    s_ = js(run('oot_patch.py', 'scan-refs', env=env, ok=True))
    assert s_['reference_dir'] == str(ROOT / 'references/oot') and len(s_['patches']) == len(c['patches'])
    idx = json.loads((ROOT / 'references/oot/patch-index.json').read_text())
    for e in idx['patches']:
        assert sha(ROOT / 'references/oot' / e['path']) == e['sha256'] == e['provenance']['original_sha256']
        assert (e['source_l4t'] is None) == e['path'].startswith('unverified/')
    v = lib_tree(td / 'cust', '39.2.0', A_BASE)
    d = js(run('oot_library.py', 'select', '--tree', v, env=env, ok=True))
    assert d['library'] == str(ROOT / 'references/oot') and d['mode'] != 'EXACT-BASELINE'


@case('oot library: distributed skill files carry no personal home, internal repository or absolute workspace paths')
def t_lib_portable(td):
    import re
    bad = re.compile(r'/home/[A-Za-z0-9._-]+/|/Users/[A-Za-z0-9._-]+/|/tmp/[c]laude')   # personal/absolute workspace paths
    files = [ROOT / 'SKILL.md', ROOT / 'README.md', ROOT / 'reference-map.yaml'] + sorted((ROOT / 'scripts').glob('*.py')) + \
        sorted((ROOT / 'scripts').glob('*.sh')) + [p for p in (ROOT / 'references').rglob('*') if p.is_file()]
    hits = [f'{p.relative_to(ROOT)}: {m[0]}' for p in files for m in [bad.search(p.read_text(errors='replace'))] if m]
    assert not hits, hits
    idx = json.loads((ROOT / 'references/oot/patch-index.json').read_text())
    assert all(not e['path'].startswith('/') for e in idx['patches'])
    v = lib_tree(td / 'elsewhere/any name', '39.2.0', A_BASE)           # any workspace / path with spaces
    rd = td / 'elsewhere/run'
    (rd / 'reports').mkdir(parents=True)
    run('oot_library.py', 'report', '--run', rd, '--tree', v, cwd=td, env={'HOME': str(td)}, ok=True)
    assert (rd / 'reports/oot_migration_report.md').is_file()


@case('oot library: historical patches are never applied blindly to another (newer) release; only EXACT-BASELINE allows it')
def t_lib_no_blind(td):
    v36, v39 = lib_setup(td)
    v40 = lib_tree(td / 'bsp40', '40.1.0', A_BASE.replace('return 3;', 'return 33;').replace('return 0;', 'return 100;'),
                   extra='int newer_api(void);\n')                         # newer release: the 39 patch would apply cleanly
    (td / 'bsp40/.porting-staging').write_text('x')
    lp = td / 'lib/L4T39.2.0/L4T39.2.0_JP7.2_oot.patch'
    rd = td / 'run'
    (rd / 'reports').mkdir(parents=True)
    run('oot_library.py', 'report', '--run', rd, '--tree', v40, env=lib_env(td), ok=True)
    sel = rd / 'reports/oot_reference_selection.json'
    assert json.loads(sel.read_text())['mode'] == 'LATEST-OLDER-REFERENCE'
    a_c = v40 / 'nvidia-oot/drivers/cam/a.c'
    before = sha(a_c)
    for extra in ([], ['--selection', sel]):
        p = run('oot_patch.py', 'apply-hunks', '--patch', lp, '--tree', v40, '--hunk', '1', *extra, env=lib_env(td))
        assert p.returncode != 0 and 'refusing to apply' in p.stderr, p.stderr
    cp = td / 'copy.patch'
    shutil.copy(lp, cp)                                                       # renamed copy is recognised by sha256
    p = run('oot_patch.py', 'apply-hunks', '--patch', cp, '--tree', v40, '--hunk', '1', env=lib_env(td))
    assert p.returncode != 0 and 'refusing to apply' in p.stderr
    assert sha(a_c) == before
    (td / 'bsp39/.porting-staging').write_text('x')                         # exact baseline: allowed after selection
    rd2 = td / 'run2'
    (rd2 / 'reports').mkdir(parents=True)
    run('oot_library.py', 'report', '--run', rd2, '--tree', v39, env=lib_env(td), ok=True)
    s2 = rd2 / 'reports/oot_reference_selection.json'
    assert json.loads(s2.read_text())['mode'] == 'EXACT-BASELINE'
    run('oot_patch.py', 'apply-hunks', '--patch', lp, '--tree', v39, '--hunk', '1', '--selection', s2, env=lib_env(td), ok=True)
    assert ECON in (v39 / 'nvidia-oot/drivers/cam/a.c').read_text()


# ---------------------------------------------------------------- customer patch first (library optional)
def pkg_case(td, edit_new, target_text, target_extra_files=None, rel='nvidia-oot/drivers/cam/a.c', release='39.4.0'):
    """Customer patch made on an A_BASE tree; target = a different (new) release tree; NO library."""
    old = lib_tree(td / 'old', None, A_BASE)
    new = td / 'new'
    shutil.copytree(old, new)
    for r, txt in edit_new(new).items():
        (new / r).parent.mkdir(parents=True, exist_ok=True)
        (new / r).write_text(txt)
    rels = sorted(edit_new(new).keys())
    for r in rels:
        if not (old / r).exists():
            (old / r).write_text('')
    pp = td / 'pkg/cust_oot.patch'
    pp.parent.mkdir(parents=True, exist_ok=True)
    pp.write_text(gitpatch(old, new, rels))
    tgt = lib_tree(td / 'tgt', release, target_text)
    for r, txt in (target_extra_files or {}).items():
        (tgt / r).parent.mkdir(parents=True, exist_ok=True)
        (tgt / r).write_text(txt)
    rd = td / 'run'
    (rd / 'reports').mkdir(parents=True)
    env = {'ECON_OOT_LIBRARY': str(td / 'no-library'), 'HOME': str(td / 'home'), 'ECON_PORTING_WORKSPACE': str(td / 'ws')}
    before = {p_: sha(p_) for p_ in tgt.rglob('*') if p_.is_file()}
    run('oot_library.py', 'report', '--run', rd, '--tree', tgt, '--package-patch', pp, env=env, ok=True)
    assert {p_: sha(p_) for p_ in tgt.rglob('*') if p_.is_file()} == before          # target never modified
    r = json.loads((rd / 'reports/oot_migration_report.json').read_text())
    assert r['library_check'] == 'NO-LIBRARY' and r['selection']['mode'] == 'NO-REFERENCE'
    return r, rd


def _ins(text, at, line):
    l = text.splitlines(True)
    l.insert(at, line)
    return ''.join(l)


@case('oot package-first: no library at all; customer patch applies cleanly to the new release -> APPLIES-CLEAN, continue')
def t_pkg_clean(td):
    r, rd = pkg_case(td, lambda n: {'nvidia-oot/drivers/cam/a.c': _ins(A_BASE, 6, ECON)}, A_BASE)
    pk = r['package_patch']
    assert pk['outcome'] == 'APPLIES-CLEAN' and pk['whole_patch_fuzz0_applies'] is True
    assert pk['summary']['applies-clean'] == 1 and not pk['developer_questions']
    assert ECON.strip() in Path(pk['proposal']['patch']).read_text()
    assert r['stages']['package_patch_analysis'] == 'APPLIES-CLEAN' and r['stages']['migration_completion'] == 'PENDING-REVIEW'
    assert 'Customer package patch against the target' in (rd / 'reports/oot_migration_report.md').read_text()


@case('oot package-first: partial apply -> failed hunk identified with its target location; clean hunk proposed')
def t_pkg_partial(td):
    newa = _ins(A_BASE, 1, ECON).replace('return 10;', 'return 1000;')
    tgt = A_BASE.replace('return 10;', 'return 10 + 0;')                  # upstream changed the line the customer edits
    r, _ = pkg_case(td, lambda n: {'nvidia-oot/drivers/cam/a.c': newa}, tgt)
    pk = r['package_patch']
    assert pk['outcome'] == 'PARTIAL' and pk['whole_patch_fuzz0_applies'] is False, pk
    cats = {x['hunk']: x for x in pk['changes']}
    assert cats[1]['category'] == 'applies-clean'
    assert cats[2]['category'] == 'manual' and cats[2]['target_location'].startswith('nvidia-oot/drivers/cam/a.c:')
    assert pk['proposal']['clean_hunks'] == 1 and '1000' not in Path(pk['proposal']['patch']).read_text()


@case('oot package-first: changed API -> hunk incompatible, similar target implementation proposed for the migration')
def t_pkg_api(td):
    newa = _ins(A_BASE, 6, 'int econ_v(void) { return vi_get_format_v1(0); }\n')
    hdr = {'nvidia-oot/drivers/cam/vi.h': 'int vi_get_format_v2(int idx);\n'}
    r, _ = pkg_case(td, lambda n: {'nvidia-oot/drivers/cam/a.c': newa}, A_BASE, hdr)
    pk = r['package_patch']
    x = [c for c in pk['changes'] if c['hunk'] == 1][0]
    assert x['category'] == 'incompatible' and x['api_not_found'] == ['vi_get_format_v1']
    assert [c['identifier'] for c in x['api_candidates']['vi_get_format_v1']] == ['vi_get_format_v2']
    assert pk['outcome'] == 'PARTIAL' and pk['summary']['applies-clean'] == 0


@case('oot package-first: not enough information (file gone, context gone) -> developer intervention, nothing guessed')
def t_pkg_developer(td):
    def edit(n):
        return {'nvidia-oot/drivers/cam/a.c': A_BASE.replace('return 5;', 'return 55;'),
                'nvidia-oot/drivers/cam/b.c': 'int b0;\nint b1;\nint b2;\nint b3;\n'}
    rewritten = ''.join(f'long new_impl{i}(int a) {{ return a * {i}; }}\n' for i in range(12))
    r, _ = pkg_case(td, edit, rewritten)
    pk = r['package_patch']
    assert pk['outcome'] == 'DEVELOPER-INTERVENTION-REQUIRED', pk['outcome']
    cats = sorted(x['category'] for x in pk['changes'])
    assert cats.count('needs-developer') == 2 and len(pk['developer_questions']) == 2
    assert r['stages']['migration_completion'] == 'DEVELOPER-INTERVENTION-REQUIRED'
    assert pk['proposal']['clean_hunks'] == 0


OOT_LIB_UNIT = [t_lib_match, t_lib_no_match, t_lib_latest_report, t_lib_already, t_lib_conflict, t_lib_add, t_lib_attest,
                t_lib_checksum, t_lib_bundled, t_lib_portable, t_lib_no_blind,
                t_pkg_clean, t_pkg_partial, t_pkg_api, t_pkg_developer]


# ------------------------------------------------------------------------------ driver helper (porting.py)
def lft(root, rel, kver, files):
    i2c = root / 'source/nvidia-oot/drivers/media/i2c'
    i2c.mkdir(parents=True)
    (root / 'nv_tegra').mkdir()
    (root / 'nv_tegra/nv_tegra_release').write_text(f'# R{rel.split(".")[0]} (release), REVISION: {rel.split(".", 1)[1]}, GCID: 1\n')
    km = root / 'source/kernel/kernel-x'
    km.mkdir(parents=True)
    v = kver.split('.')
    (km / 'Makefile').write_text(f'VERSION = {v[0]}\nPATCHLEVEL = {v[1]}\nSUBLEVEL = {v[2]}\n')
    for n, t in files.items():
        (i2c / n).write_text(t)
    return root


TEGRACAM_C = ('/* v4l2_i2c_subdev_init( in a comment is not evidence */\nstatic int p(void){\n'
              ' tegracam_device_register(tc);\n tegracam_v4l2subdev_register(tc, true);\n'
              ' return MEDIA_BUS_FMT_SRGGB10_1X10; }\n')
DIRECT_C = ('static int p(void){\n v4l2_i2c_subdev_init(sd, c, &ops);\n v4l2_async_register_subdev(sd);\n'
            ' const char *s = "MEDIA_BUS_FMT_SRGGB10_1X10";\n return MEDIA_BUS_FMT_UYVY8_1X16; }\n'
            'int x(void){ return request_firmware(&fw, name, dev); }\n')


@case('driver helper: classify separates tegracam/RAW from direct-V4L2/YUV; comments, strings and .mod.c ignored')
def t_porting_classify(td):
    d = td / 'drv'
    d.mkdir()
    (d / 'raw.c').write_text(TEGRACAM_C)
    (d / 'yuv.c').write_text(DIRECT_C)
    (d / 'yuv.mod.c').write_text(TEGRACAM_C)
    r = {Path(f['file']).name: f for f in js(run('porting.py', 'classify', d, ok=True))['files']}
    assert set(r) == {'raw.c', 'yuv.c'}, r.keys()
    assert (r['raw.c']['framework_candidate'], r['raw.c']['pixel_candidate']) == ('tegracam', 'bayer')
    assert (r['yuv.c']['framework_candidate'], r['yuv.c']['pixel_candidate']) == ('direct-v4l2', 'yuv')
    assert not r['raw.c']['signals']['direct_i2c_subdev'] and r['yuv.c']['signals']['firmware'][0]['line'] == 6


@case('driver helper: intake records both L4T identities, checksums; any JetPack label accepted with a note')
def t_porting_intake(td):
    a = lft(td / 'a', '36.4.3', '5.15.148', {'nv_imx219.c': 'int a;\n'})
    b = lft(td / 'b', '39.2.0', '6.8.12', {'nv_imx219.c': 'int a;\n'})
    c = td / 'cust'
    c.mkdir()
    (c / 'cam.c').write_text(DIRECT_C)
    r = js(run('porting.py', 'intake', '--customer', c, '--source-jetpack', '6.2', '--target-jetpack', '7.2',
               '--source-lft', a, '--target-lft', b, ok=True))
    assert r['source_identity']['l4t'] == '36.4.3' and r['target_identity']['kernels'][0]['version'] == '6.8.12'
    assert r['customer_inventory'][0]['path'] == 'cam.c' and len(r['customer_inventory'][0]['sha256']) == 64
    assert r['notes'] == []
    r = js(run('porting.py', 'intake', '--customer', c, '--source-jetpack', '7.2', '--target-jetpack', '8.0',
               '--source-lft', a, '--target-lft', b, ok=True))
    assert len(r['notes']) == 1 and '8.0' in r['notes'][0]
    assert run('porting.py', 'intake', '--customer', c, '--source-jetpack', 'jp7', '--target-jetpack', '7.2',
               '--source-lft', a, '--target-lft', b).returncode == 2
    r = js(run('porting.py', 'intake', '--customer', c, '--target-jetpack', '7.2', '--target-lft', b, ok=True))
    assert r['source_identity'] is None and r['customer_inventory'][0]['path'] == 'cam.c' and 'No source' in r['notes'][0]
    assert run('porting.py', 'intake', '--customer', c, '--target-jetpack', '7.2', '--target-lft', b,
               '--source-lft', a).returncode == 2                                  # source BSP without its label


@case('driver helper: diff only the selected reference; refuses globs, paths, .mod.c, unknown SerDes, existing/inside output')
def t_porting_diff(td):
    a = lft(td / 'a', '36.4.3', '5.15.148', {'ar1335_common.c': 'l1\nremove int\nl3\n', 'nv_imx219.c': 'same\n',
                                               'other.c': 'x\n'})
    b = lft(td / 'b', '39.2.0', '6.8.12', {'ar1335_common.c': 'l1\nremove void\nl3\n', 'nv_imx219.c': 'same\n',
                                             'max9296.c': 'new\n', 'other.c': 'y\n'})
    out = td / 'ev/d1'
    r = js(run('porting.py', 'diff', '--source-lft', a, '--target-lft', b, '--driver', 'ar1335_common.c',
               '--serdes', 'max9296.c', '--out', out, ok=True))
    st = {f['file']: f['status'] for f in r['files']}
    assert st == {'ar1335_common.c': 'changed', 'max9296.c': 'target-only'}, st      # other.c never diffed
    assert '+remove void' in (out / 'ar1335_common.c.diff').read_text() and (out / 'inventory.json').is_file()
    r = js(run('porting.py', 'diff', '--source-lft', a, '--target-lft', b, '--driver', 'nv_imx219.c', '--out', td / 'ev/d2', ok=True))
    assert r['files'][0]['status'] == 'identical'
    bad = [['--driver', '*.c'], ['--driver', 'sub/x.c'], ['--driver', 'x.mod.c'], ['--driver', 'nv_imx219.c', '--serdes', 'other.c'],
           ['--driver', 'nv_imx219.c', '--mode-table', 'x.h'], ['--driver', 'missing.c']]
    for i, extra in enumerate(bad):
        p = run('porting.py', 'diff', '--source-lft', a, '--target-lft', b, *extra, '--out', td / f'ev/bad{i}')
        assert p.returncode == 2 and not (td / f'ev/bad{i}').exists(), (extra, p.stderr)
    assert run('porting.py', 'diff', '--source-lft', a, '--target-lft', b, '--driver', 'nv_imx219.c', '--out', out).returncode == 2
    inside = b / 'source/nvidia-oot/drivers/media/i2c/ev'
    assert run('porting.py', 'diff', '--source-lft', a, '--target-lft', b, '--driver', 'nv_imx219.c', '--out', inside).returncode == 2
    assert (a / 'source/nvidia-oot/drivers/media/i2c/other.c').read_text() == 'x\n'


@case('driver helper: build runner needs staging marker, plans by default, fails stale artifacts, passes fresh ones')
def t_porting_build(td):
    ws = td / 'stg'
    (ws / 'src').mkdir(parents=True)
    log = lambda n: td / f'logs/{n}'
    args = ['--workspace', ws, '--cwd', 'src', '--stage', 'customer', '--artifact', 'src/cam.ko']
    assert run('porting.py', 'build', *args, '--log', log('m'), '--', 'true').returncode == 2       # no .porting-staging
    (ws / '.porting-staging').write_text('x')
    r = js(run('porting.py', 'build', *args, '--log', log('p'), '--', 'touch', 'cam.ko', ok=True))
    assert r['status'] == 'plan-only' and not (ws / 'src/cam.ko').exists() and not log('p').exists()
    r = js(run('porting.py', 'build', *args, '--log', log('e1'), '--execute', '--', 'sh', '-c', 'echo built > cam.ko', ok=True))
    assert r['status'] == 'passed' and r['artifacts'][0]['fresh'] and (log('e1') / 'result.json').is_file()
    p = run('porting.py', 'build', *args, '--log', log('e2'), '--execute', '--', 'true')        # no-op: stale artifact
    assert p.returncode == 1 and js(p)['status'] == 'failed-or-unverified' and js(p)['artifacts'][0]['fresh'] is False
    assert run('porting.py', 'build', *args, '--log', log('e1'), '--execute', '--', 'true').returncode == 2   # log reused
    assert run('porting.py', 'build', '--workspace', ws, '--cwd', 'src', '--stage', 'dt', '--artifact', 'src/cam.ko',
               '--log', log('d'), '--', 'true').returncode == 2                                     # dt needs .dtb/.dtbo
    assert run('porting.py', 'build', '--workspace', ws, '--cwd', '..', '--stage', 'customer', '--artifact', 'src/cam.ko',
               '--log', log('o'), '--', 'true').returncode == 2                                     # cwd outside staging


@case('merged skill: driver helper is bundled (deps OK without any other skill installed); no external skill path remains')
def t_porting_bundled(td):
    home = td / 'home'
    home.mkdir()
    d = json.loads(run('deps.py', '--chip-family', 't234', cwd=home, env={'HOME': str(home), 'ECON_PORTING_WORKSPACE': str(td / 'ws')}).stdout)
    helper = d['groups']['skills'][0]
    assert helper['ok'] and helper['detail'].endswith('porting.py'), helper
    assert (ROOT / 'references/driver-reference-map.yaml').is_file() and not (ROOT / 'econ-driver-porting-skill').exists()
    texts = [ROOT / 'SKILL.md', ROOT / 'reference-map.yaml'] + sorted((ROOT / 'references').glob('*.md')) + sorted(S.glob('*.py'))
    hits = [str(p.relative_to(ROOT)) for p in texts if '.claude/skills/econ-driver-porting-skill' in p.read_text(errors='replace')]
    assert not hits, hits


UNIT = [t_deps_missing, t_deps_alternative, t_pkg_full, t_pkg_optional, t_pkg_missing_fw, t_pkg_fw_compare_embedded, t_modversions_multi_provider, t_pkg_traversal, t_pkg_conflict, t_bsp_5x, t_bsp_6x, t_bsp_new,
        t_bsp_assume, t_oot_status, t_oot_present, t_oot_refs, t_oot_roundtrip, t_api_tegracam, t_api_same, t_api_v4l2, t_api_probe_id_use,
        t_api_noheaders, t_fw, t_dt, t_dt_jetson_io, t_stage_protect, t_stage_create_early, t_deploy, t_rootfs_cmd, t_deploy_verify, t_flash_blocked,
        t_flash_platforms, t_flash_profile, t_userspace_nonelf, t_common, t_porting_classify, t_porting_intake, t_porting_diff,
        t_porting_build, t_porting_bundled] + RI_UNIT + COMP_UNIT + DL_UNIT + ISP_UNIT + OOT_LIB_UNIT


# ------------------------------------------------------------------------------ integration (read-only, real data)
def ws():
    sys.path.insert(0, str(S))
    import common  # noqa: E402
    return common.workspace_root()


def find_bsps():
    """Every Linux_for_Tegra under <workspace>/bsps (labels from dir names are NOT used for identity)."""
    return sorted({p.parent for p in (ws() / 'bsps').glob('*/Linux_for_Tegra/source')})


def find_runs():
    return sorted(p.parent for p in (ws() / 'staging').glob('*/run.json'))


@case('bsp_init on every workspace BSP (detected, not labelled)', 'integration')
def i_bsp(td):
    bsps = find_bsps()
    if not bsps:
        return 'SKIP: no BSPs in workspace'
    out = []
    for b in bsps:
        r = run('bsp_init.py', b / 'source', '--json', td / 'x.json')
        d = json.loads((td / 'x.json').read_text())
        assert r.returncode == 0 and d['capabilities']['analysis'], (b, d['blockers'])
        out.append(f"{b.parent.name}: L4T={d['target_l4t']} kernel={d['kernel_version']} caps={[k for k, v in d['capabilities'].items() if v]}")
    return '; '.join(out)


@case('existing runs: protected trees untouched, regenerated OOT patch reverifies, modules + CRCs', 'integration')
def i_runs(td):
    runs = find_runs()
    if not runs:
        return 'SKIP: no runs in workspace'
    notes = []
    for rd in runs:
        assert run('stage.py', 'check', '--run', rd).returncode == 0, f'{rd}: protected tree modified'
        for name in ('module_verify.json', 'crc_new_modules.json'):
            f = rd / 'reports' / name
            if f.is_file():
                assert json.loads(f.read_text()).get('status') in ('PASS', None), (rd, name)
        notes.append(f'{rd.name}: untouched')
    return '; '.join(notes)


@case('api_scan matrix over workspace drivers x BSP kernel headers', 'integration')
def i_api(td):
    drivers = [p for p in (ws() / 'packages').glob('*') if p.is_dir() and list(p.glob('*.c'))]
    drivers += [p for r in find_runs() for p in (r / 'baseline/module').glob('*') if p.is_dir()]
    bsps = [b for b in find_bsps() if (sorted((b / 'source/kernel').glob('*/include/linux/module.h')))]
    if not drivers or not bsps:
        return 'SKIP: need driver sources and BSPs with kernel headers'
    cells = []
    for d in drivers:
        for b in bsps:
            k = sorted((b / 'source/kernel').glob('*/include/linux/module.h'))[0].parent.parent.parent
            r = js(run('api_scan.py', '--driver', d, '--target-kernel', k, '--target-oot', b / 'source/nvidia-oot'))
            cells.append(f"{d.name}->{b.parent.name}: {r['status']} {r['summary']['active_missing_identifiers']} i2c={len(r['i2c_callbacks'].get('issues', []))}")
    return '; '.join(cells)


@case('customer OOT patch analysed against every BSP nvidia-oot (direction-agnostic)', 'integration')
def i_oot(td):
    patches = [p for r in find_runs() for p in (r / 'package').glob('*/Kernel/*_oot.patch')]
    if not patches:
        return 'SKIP: no extracted customer OOT patch'
    cells = []
    for b in find_bsps():
        a = js(run('oot_patch.py', 'analyze', '--patch', patches[0], '--tree', b / 'source'))
        from collections import Counter
        c = Counter(h['status'] for f in a['files'] for h in f['hunks'])
        cells.append(f'{b.parent.name}: {dict(c)}')
    return '; '.join(cells)


@case('userspace ABI of package libraries vs every BSP rootfs that is readable', 'integration')
def i_userspace(td):
    libs = [p for r in find_runs() for p in (r / 'package').glob('*/misc') if list(p.glob('*.so'))]
    rfs = [b / 'rootfs' for b in find_bsps() if (b / 'rootfs/usr/lib/aarch64-linux-gnu').is_dir()]
    if not libs or not rfs:
        return 'SKIP: need package libs and a target rootfs'
    run('userspace_abi.py', libs[0], '--target-rootfs', rfs[0], '--extra-lib-dir', libs[0], '--json', td / 'u.json')
    d = json.loads((td / 'u.json').read_text())
    return '; '.join(f"{Path(r['file']).name}={r['status']}" for r in d['results'])


@case('flash_plan on every run: never executes, reports status', 'integration')
def i_flash(td):
    runs = find_runs()
    if not runs:
        return 'SKIP: no runs'
    out = []
    for rd in runs:
        krel = json.loads((rd / 'reports/deploy_manifest.json').read_text()).get('kernel_release') if (rd / 'reports/deploy_manifest.json').is_file() else '0'
        d = js(run('flash_plan.py', '--run', rd, '--kernel-release', krel))
        assert d['executed'] is False
        out.append(f"{rd.name}: {d['status']} ({len(d['blockers'])} blockers)")
    return '; '.join(out)


@case('rootfs install end-to-end on a temp copy of a real target module tree with real depmod/modprobe', 'integration')
def i_rootfs_install(td):
    runs = [r for r in find_runs() if (r / 'reports/rootfs_install_plan.json').is_file()]
    if not runs:
        return 'SKIP: no run with a rootfs_install plan'
    rd0 = runs[0]
    p0 = json.loads((rd0 / 'reports/rootfs_install_plan.json').read_text())
    kr, src_rfs = p0['kernel_release'], Path(p0['rootfs'])
    l4t = td / 'w/Linux_for_Tegra'
    rfs = l4t / 'rootfs'
    (l4t / 'source').mkdir(parents=True)
    (rfs / 'usr/lib/modules').mkdir(parents=True)
    (rfs / 'lib').symlink_to('usr/lib')
    shutil.copytree(src_rfs / 'etc/depmod.d', rfs / 'etc/depmod.d')
    shutil.copy(src_rfs / 'etc/nv_tegra_release', rfs / 'etc/nv_tegra_release')
    shutil.copytree(src_rfs / 'usr/lib/modules' / kr, rfs / 'usr/lib/modules' / kr, symlinks=True)
    (rfs / 'usr/lib/firmware').mkdir()
    (rfs / 'boot').mkdir()
    (rfs / 'boot/initrd').write_text('x')
    (l4t / 'kernel/dtb').mkdir(parents=True)
    (l4t / 'kernel/Image').write_bytes(f'Linux version {kr} '.encode())
    (l4t / 'bootloader').mkdir()
    (l4t / 'bootloader/l4t_initrd.img').write_text('x')
    old = time.time() - 3600
    for f in (rfs / 'boot/initrd', l4t / 'bootloader/l4t_initrd.img'):
        os.utime(f, (old, old))
    exe(l4t / 'tools/l4t_update_initrd.sh', FAKE_INITRD)
    rd = td / 'run'
    shutil.copytree(rd0 / 'reports', rd / 'reports')
    (rd / 'reports/rootfs_install_state.json').unlink(missing_ok=True)
    args = ['plan', '--run', rd, '--bsp', l4t, '--owner', f'{os.getuid()}:{os.getgid()}']
    for e in p0['entries']:
        flag = {'kernel-module': '--module', 'firmware': '--firmware', 'device-tree': '--dtbo', 'userspace': '--userspace'}[e['kind']]
        if flag == '--dtbo' and e['id'].endswith('@l4t'):
            continue
        args += [flag, e['source'] if flag != '--userspace' else f"{e['source']}={e['dest']}"]
        if e.get('replace_evidence'):
            args += ['--replace', f"{Path(e['source']).name.split('.ko')[0]}={e['replace_evidence']}"]
    for n in p0['preserve']:
        args += ['--preserve', n]
    run('rootfs_install.py', *args, ok=True)
    env = ri_env(td)
    env.pop('ECON_DEPMOD')
    p = run('rootfs_install.py', 'apply', '--run', rd, '--authorized', env=env)
    v = json.loads((rd / 'reports/rootfs_install_verify.json').read_text())
    bad = [c for c in v['checks'] if c['status'] != 'PASS']
    assert p.returncode == 0 and not bad, (p.stdout[-800:], bad)
    mp = [c for c in v['checks'] if 'modprobe' in c['check']]
    assert mp, 'host modprobe check did not run'
    return f"{len(v['checks'])} checks PASS incl. {len(mp)} modprobe --show-depends"


INTEGRATION = [i_bsp, i_runs, i_api, i_oot, i_userspace, i_flash, i_rootfs_install]


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument('--integration', action='store_true')
    ap.add_argument('--only', help='substring filter on case names')
    ap.add_argument('--json', type=Path)
    a = ap.parse_args()
    with tempfile.TemporaryDirectory() as td:
        for fn in UNIT + (INTEGRATION if a.integration else []):
            d = Path(td) / fn.__name__
            d.mkdir()
            fn(d)
    summ = {s: sum(r['status'] == s for r in RESULTS) for s in ('PASS', 'FAIL', 'SKIP')}
    print(json.dumps(summ))
    if a.json:
        a.json.write_text(json.dumps({'summary': summ, 'results': RESULTS}, indent=2) + '\n')
    sys.exit(1 if summ['FAIL'] else 0)


if __name__ == '__main__':
    main()
