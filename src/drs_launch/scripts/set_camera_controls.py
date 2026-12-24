#!/usr/bin/env python3
"""Set the V4L2 controls of a TIER IV GMSL camera before it starts streaming.

tier4-camera-gmsl v3.x replaced the kernel module parameters (trigger_mode,
enable_distortion_correction, shutter_time_min/max, fsync_mfp) with V4L2
controls, and it can set the readout delay of C2 (imx490) cameras by itself.
This script applies the values that the DRS used to pass as module parameters,
and the readout delay, so that they take effect at the next STREAMON.

With a driver that does not have these controls (v2.x), it does nothing and
exits successfully.
"""

import argparse
import pathlib
import subprocess
import sys

# Values that used to be passed as module parameters (/etc/modprobe.d/tier4-*.conf).
COMMON_CONTROLS = {
    't4_trigger_mode': 3,  # Slave mode 20FPS (external trigger)
    't4_ldc': 0,  # lens distortion correction off
    't4_shutter_time_min_us': 11000,
    't4_shutter_time_max_us': 11000,
    't4_fsync_mfp': 7,
}
SENSOR_CONTROLS = {
    'imx728': {'t4_auto_exposure': 1},
    'imx490': {},
}


def log(level, msg):
    print(f'[set_camera_controls] [{level}] {msg}', flush=True)


def sensor_of(video_device):
    name_file = pathlib.Path('/sys/class/video4linux') / pathlib.Path(video_device).name / 'name'
    try:
        name = name_file.read_text().strip()
    except OSError as e:
        log('ERROR', f'cannot read {name_file}: {e}')
        return None, None
    for sensor in SENSOR_CONTROLS:
        if sensor in name:
            return sensor, name
    return None, name


def available_controls(video_device):
    out = subprocess.run(['v4l2-ctl', '-d', video_device, '-l'],
                         capture_output=True, text=True, check=False).stdout
    return {line.split()[0] for line in out.splitlines() if line.strip()}


def main():
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument('--video-device', required=True)
    parser.add_argument('--readout-delay-us', type=int, default=None,
                        help='readout delay of a C2 (imx490) camera; omit to leave it unchanged')
    args = parser.parse_args()

    sensor, name = sensor_of(args.video_device)
    if sensor is None:
        log('WARN', f'{args.video_device} ({name}): not a supported camera, nothing to do')
        return 0

    controls = dict(COMMON_CONTROLS, **SENSOR_CONTROLS[sensor])
    if args.readout_delay_us is not None:
        if sensor == 'imx490':
            controls['t4_readout_delay_us'] = args.readout_delay_us
        else:
            log('WARN', f'{args.video_device} ({name}): readout delay is not supported, ignored')

    available = available_controls(args.video_device)
    if 't4_trigger_mode' not in available:
        log('WARN', f'{args.video_device} ({name}): the driver has no t4_* controls '
                    '(tier4-camera-gmsl v2.x?); module parameters are used instead')
        return 0
    missing = [c for c in controls if c not in available]
    if missing:
        log('ERROR', f'{args.video_device} ({name}): missing controls: {", ".join(missing)}')
        return 1

    value = ','.join(f'{k}={v}' for k, v in controls.items())
    result = subprocess.run(['v4l2-ctl', '-d', args.video_device, '-c', value],
                            capture_output=True, text=True, check=False)
    if result.returncode != 0:
        log('ERROR', f'{args.video_device} ({name}): v4l2-ctl -c {value} failed: '
                     f'{result.stderr.strip()}')
        return 1
    log('INFO', f'{args.video_device} ({name}): {value}')
    return 0


if __name__ == '__main__':
    sys.exit(main())
