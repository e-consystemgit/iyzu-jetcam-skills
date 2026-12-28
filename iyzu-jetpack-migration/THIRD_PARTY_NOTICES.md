# Third-party notices — iyzu-jetpack-migration 1.0.0

IYZU_JetPack_Migration (`iyzu-jetpack-migration`) is licensed under the Apache License, Version 2.0 (`LICENSE.txt`,
`NOTICE`). The components below are **not** covered by that license. They remain under their own licenses.

## Bundled

### OOT reference patches (`references/oot/`)
- **What:** unified-diff patches against NVIDIA Jetson Linux out-of-tree kernel sources
  (`nvidia-oot`, `hardware/` device-tree trees) and the Linux kernel. They are indexed with SHA-256 in
  `references/oot/patch-index.json`.
- **License:** GNU General Public License, version 2 (GPL-2.0), the same license as the source files
  they modify. Where a patched file carries a different SPDX identifier (for example
  `GPL-2.0-only OR MIT` device-tree files), the patch to that file follows the file's own license.
- **Copyright:** NVIDIA CORPORATION & AFFILIATES, the Linux kernel contributors, and e-con Systems for
  its own changes.
- **License text:** <https://www.gnu.org/licenses/old-licenses/gpl-2.0.txt>, also in the target BSP at
  `Linux_for_Tegra/source/.../COPYING`.

## Required at run time (not bundled)
The user installs these separately. Their own licenses apply.

| Component | Used for | License |
|---|---|---|
| Python 3 | all scripts | PSF License |
| PyYAML | reading `reference-map.yaml` | MIT |
| NVIDIA Jetson Linux BSP, sample rootfs, public sources and toolchain | target of every port | NVIDIA Software License Agreement, GPL-2.0 (kernel) and others, as stated in the BSP |
| NVIDIA `jetson-flash-image` skill | image generation and flashing | as distributed by NVIDIA |
| GNU patch, diffutils, binutils, make, dtc, kmod, qemu-user-static, zenity/kdialog/ssh-askpass | build, install, verification | GPL-2.0 / GPL-3.0 / LGPL as stated by each project |
| Claude Code | runs the skill | Anthropic terms of service |

## e-con Systems release packages
Customer release packages (drivers, firmware, ISP files, libraries, apps) that the skill reads are
covered by the license distributed with each package. The skill does not change those terms.
