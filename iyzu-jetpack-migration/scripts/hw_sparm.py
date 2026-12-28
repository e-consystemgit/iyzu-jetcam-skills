#!/usr/bin/env python3
"""Set an exact V4L2 frame interval (VIDIOC_S_PARM num/den) on a capture node and print what the driver
returned. Runs ON THE KIT (python3 stdlib only; copy it over with scp).

Why: `v4l2-ctl --set-parm=60` sends 1000/60000. e-con drivers that match interval.denominator exactly
against their framerate list silently keep the current rate. This sends 1/60 exactly.
The setting persists in the driver, so stream afterwards WITHOUT --set-parm.

  python3 hw_sparm.py /dev/video0 1 60
"""
import argparse
import fcntl
import os
import struct

VIDIOC_S_PARM = 0xC0CC5616   # _IOWR('V', 22, struct v4l2_streamparm), sizeof = 204
VIDIOC_G_PARM = 0xC0CC5615   # _IOWR('V', 21, struct v4l2_streamparm)
CAPTURE = 1                  # V4L2_BUF_TYPE_VIDEO_CAPTURE


def _buf(num=0, den=0):
    # u32 type + union(200): capability, capturemode, timeperframe{num,den}, extendedmode, readbuffers, reserved[4]
    return bytearray(struct.pack('<I6I', CAPTURE, 0, 0, num, den, 0, 0) + bytes(200 - 24))


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument('dev')
    ap.add_argument('num', type=int, nargs='?')
    ap.add_argument('den', type=int, nargs='?')
    a = ap.parse_args()
    fd = os.open(a.dev, os.O_RDWR)
    try:
        if a.num is not None and a.den is not None:
            b = _buf(a.num, a.den)
            fcntl.ioctl(fd, VIDIOC_S_PARM, b)
            t = struct.unpack_from('<6I', b, 4)
            print('S_PARM %d/%d -> driver timeperframe %d/%d' % (a.num, a.den, t[2], t[3]))
        b = _buf()
        fcntl.ioctl(fd, VIDIOC_G_PARM, b)
        t = struct.unpack_from('<6I', b, 4)
        print('G_PARM timeperframe %d/%d (%.3f fps)' % (t[2], t[3], (t[3] / t[2]) if t[2] else 0.0))
    finally:
        os.close(fd)


if __name__ == '__main__':
    main()
