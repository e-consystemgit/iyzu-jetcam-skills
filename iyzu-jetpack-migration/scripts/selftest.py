#!/usr/bin/env python3
"""Self-test of helper logic on synthetic fixtures (no BSP needed). Run: python3 scripts/selftest.py"""
import json
import subprocess
import sys
import tempfile
from pathlib import Path

HERE = Path(__file__).resolve().parent
PY = sys.executable
FAILS = []


def run(*args, ok=True):
    p = subprocess.run([PY, *map(str, args)], capture_output=True, text=True)
    if ok and p.returncode != 0:
        raise AssertionError(f'{args} rc={p.returncode}\n{p.stderr}{p.stdout[-800:]}')
    return p


def check(name, cond):
    print(('PASS ' if cond else 'FAIL ') + name)
    if not cond:
        FAILS.append(name)


with tempfile.TemporaryDirectory() as td:
    td = Path(td)
    orig = td / 'orig'; (orig / 'd').mkdir(parents=True)
    (orig / 'd/a.c').write_text(''.join(f'line{i}\n' for i in range(1, 41)) + '#include <linux/semaphore.h>\nint x;\n')
    # customer patch: hunk1 clean insert, hunk2 re-adds existing include (dup), hunk3 rejected context
    patch = td / 'cust.patch'
    patch.write_text(
        'diff --git a/d/a.c b/d/a.c\n--- a/d/a.c\n+++ b/d/a.c\n'
        '@@ -3,6 +3,7 @@\n line3\n line4\n line5\n+added_clean();\n line6\n line7\n line8\n'
        '@@ -20,6 +21,7 @@\n line20\n line21\n line22\n+#include <linux/semaphore.h>\n line23\n line24\n line25\n'
        '@@ -30,6 +32,7 @@\n gone30\n gone31\n gone32\n+added_reject();\n gone33\n gone34\n gone35\n')
    a = json.loads(run(HERE / 'oot_patch.py', 'analyze', '--patch', patch, '--tree', orig).stdout)
    st = [h['status'] for h in a['files'][0]['hunks']]
    check('analyze CLEAN/DUP_HAZARD/REJECT', st == ['CLEAN', 'DUP_HAZARD', 'REJECT'])
    # already present: patch whose result exists
    pre = td / 'pre.patch'
    pre.write_text('diff --git a/d/a.c b/d/a.c\n--- a/d/a.c\n+++ b/d/a.c\n@@ -1,2 +1,1 @@\n-removed_before\n line1\n')
    a2 = json.loads(run(HERE / 'oot_patch.py', 'analyze', '--patch', pre, '--tree', orig).stdout)
    check('analyze REJECT for missing removed line', a2['files'][0]['hunks'][0]['status'] in ('REJECT', 'ALREADY_PRESENT'))
    # staging + apply-hunks + regen + verify roundtrip
    stg = td / 'run'; (stg / 'src/d').mkdir(parents=True)
    (stg / '.porting-staging').write_text('{}')
    (stg / 'src/d/a.c').write_text((orig / 'd/a.c').read_text())
    run(HERE / 'oot_patch.py', 'snapshot', '--original', orig, '--out', stg / 'baseline', '--from-patch', patch)
    run(HERE / 'oot_patch.py', 'apply-hunks', '--patch', patch, '--tree', stg / 'src', '--hunk', '1')
    out = stg / 'new.patch'
    run(HERE / 'oot_patch.py', 'regen', '--baseline', stg / 'baseline', '--tree', stg / 'src', '--out', out)
    v = run(HERE / 'oot_patch.py', 'verify', '--patch', out, '--baseline', stg / 'baseline', '--tree', stg / 'src', ok=False)
    check('regen+verify PASS', json.loads(v.stdout)['status'] == 'PASS')
    check('original untouched', 'added_clean' not in (orig / 'd/a.c').read_text())
    # apply-hunks refuses non-staging tree
    r = run(HERE / 'oot_patch.py', 'apply-hunks', '--patch', patch, '--tree', orig, '--hunk', '1', ok=False)
    check('apply-hunks refuses non-staging', r.returncode != 0 and 'staging' in r.stderr)
    # firmware: no rename, overlay only
    fw = td / 'Firmware'; fw.mkdir(); (fw / 'x_fw.bin').write_text(':00000001FF\n')
    r = run(HERE / 'fw_tool.py', 'install', '--run', stg, '--file', fw / 'x_fw.bin', '--name', 'y_fw.bin', ok=False)
    check('fw install refuses rename', r.returncode != 0)
    (stg / 'reports').mkdir(exist_ok=True)
    r = run(HERE / 'fw_tool.py', 'install', '--run', stg, '--file', fw / 'x_fw.bin', '--name', 'x_fw.bin')
    check('fw install into overlay', (stg / 'rootfs-overlay/lib/firmware/x_fw.bin').is_file())
    # dt skeleton
    dts = td / 't.dts'
    dts.write_text('/dts-v1/;\n/plugin/;\n/ { fragment@0 { target-path = "/"; __overlay__ { bus@0 { lbl: cam@42 { reg = <0x42>; }; }; }; }; };\n')
    sk = run(HERE / 'dt_tool.py', 'skeleton', dts).stdout
    check('dt skeleton paths', '/fragment@0/__overlay__/bus@0/cam@42' in sk)

print(json.dumps({'failures': FAILS}))
sys.exit(1 if FAILS else 0)
