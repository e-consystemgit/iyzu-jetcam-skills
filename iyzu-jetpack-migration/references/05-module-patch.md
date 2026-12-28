# Stage 9: Module patch integration

The module patch targets the customer driver tree, not NVIDIA sources. Keep it separate from OOT
and DT patches (own baseline dir, log, regenerated patch).

1. `oot_patch.py analyze --patch <module.patch> --tree <staging>/source/sensor_driver --brief`
   (new-file patches report NEW_FILE; existing files get hunk statuses).
2. Apply in staging: `patch -p1 -F0 -N -d <staging>/source/sensor_driver < <module.patch>`;
   copy the result to `<run>/baseline/module/` before editing (pristine customer source).
3. Check the module Makefile against the target build: include paths
   (`nvidia-oot/include`, conftest), `obj-m` name (must match what install scripts/udev/modprobe
   configs expect), optional objects (e.g. frame-sync helpers) and their headers. If the OOT migration
   adds a driver build target to `source/Makefile` (e.g. `sensor-driver` selecting
   `sensor_driver/$(SENSOR_DRIVER)`), build through it; otherwise build as an external module with
   the target's `KERNEL_OUTPUT`, OOT `Module.symvers` and include roots. Take the variable names from the
   target `nvidia-oot/Makefile` (`LINUXINCLUDE`, `srctree.*`); example verified on R39.2.0:
   ```bash
   S=$RUN/Linux_for_Tegra/source
   python3 scripts/porting.py build --workspace $RUN --cwd Linux_for_Tegra/source --stage customer --execute \
     --artifact Linux_for_Tegra/source/sensor_driver/<product>/<obj-m>.ko --log $RUN/logs/build-driver -- \
     make -C <kernel out from bsp_init> ARCH=arm64 CROSS_COMPILE=<toolchain prefix> M=$S/sensor_driver/<product> \
       srctree.nvidia-oot=$S/nvidia-oot srctree.nvconftest=$S/out/nvidia-conftest \
       KBUILD_EXTRA_SYMBOLS=$S/nvidia-oot/Module.symvers modules
   ```
   The driver Makefile then adds `LINUXINCLUDE += -I$(srctree.nvconftest) -I$(srctree.nvidia-oot)/include`.
   If the driver imports e-con OOT exports (`nm -u` shows `econ_*`), migrate and build the OOT first (stage 7, 11)
   and point `KBUILD_EXTRA_SYMBOLS` at that build's `Module.symvers`.
4. Port driver APIs (stage 6), then regenerate:
   `oot_patch.py regen --baseline <run>/baseline/module --tree <staging>/source/sensor_driver --out <run>/patches/module/<product>_L4T<target>_module.patch`
   For a new-file module patch the deliverable is a full new-file patch: regenerate with an empty
   baseline dir and `--new-file` for each file, then `verify` against an empty baseline.
5. Run `api_scan.py` on the staged driver (stage 6), build via the BSP's own build entry, verify with
   `verify_modules.py` and `modversions.py`.
