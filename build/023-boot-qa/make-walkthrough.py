#!/usr/bin/python3
"""Assemble an honest, captioned walkthrough from reviewed live-VM captures.

The original PNGs are never modified. The output is a sequence of still VM
captures, not continuous screen recording or a performance measurement.
"""
import argparse
import hashlib
import json
from pathlib import Path
import shutil
import subprocess
import tempfile
import textwrap

ISO_SHA256 = '1d4ae08a64c0f6666f9fee92462bfd80b4f8ffda3b2e65b76e30d739e79e0c29'
FONT = Path('/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf')
FOOTER = 'SolarOS+ 0.2.3 | Actual UEFI VM captures | 2 GiB RAM | No performance benchmark'
OUTPUTS = ('solaros-plus-walkthrough.mp4', 'solaros-plus-walkthrough.png',
           'solaros-plus-walkthrough.vtt', 'walkthrough-proof.json')


def sha256(path):
    digest = hashlib.sha256()
    with Path(path).open('rb') as source:
        for block in iter(lambda: source.read(1024 * 1024), b''):
            digest.update(block)
    return digest.hexdigest()


def run(arguments, **kwargs):
    result = subprocess.run(list(map(str, arguments)), capture_output=True, text=True,
                            timeout=180, check=False, **kwargs)
    if result.returncode:
        raise RuntimeError('Media tool failed: ' + result.stderr[-1600:])
    return result.stdout


def timestamp(seconds):
    total = round(seconds * 1000)
    hours, total = divmod(total, 3600000)
    minutes, total = divmod(total, 60000)
    whole, millis = divmod(total, 1000)
    return '%02d:%02d:%02d.%03d' % (hours, minutes, whole, millis)


def inputs(plan_path, proof_path):
    proof_path = proof_path.resolve()
    proof = json.loads(proof_path.read_text())
    if (proof.get('iso_sha256') != ISO_SHA256
            or proof.get('architecture') != 'amd64'
            or proof.get('target_component_version') != '0.2.3'
            or proof.get('uefi_live_desktop_verified') is not True
            or proof.get('component_version_verified') is not True):
        raise ValueError('A reviewed, passing AMD64 0.2.3 boot proof for this ISO is required.')
    launch_path = proof_path.with_name('launch.json')
    launch = json.loads(launch_path.read_text())
    if launch.get('memory_mib') != 2048 or launch.get('iso_sha256') != ISO_SHA256:
        raise ValueError('This walkthrough is labeled for the verified 2 GiB AMD64 VM only.')
    plan = json.loads(plan_path.read_text())
    if not isinstance(plan, dict) or not isinstance(plan.get('scenes'), list) or not 3 <= len(plan['scenes']) <= 12:
        raise ValueError('Provide 3–12 actual VM screenshot scenes.')
    scenes = []
    for item in plan['scenes']:
        if not isinstance(item, dict) or set(item) != {'image', 'caption', 'seconds'}:
            raise ValueError('Each scene needs only image, caption and seconds.')
        if not isinstance(item['image'], str):
            raise ValueError('Scene image must be a relative PNG filename.')
        original = proof_path.parent / item['image']
        image = original.resolve()
        if original.is_symlink() or not image.is_relative_to(proof_path.parent) or not image.is_file():
            raise ValueError('Scene screenshots must be inside the reviewed VM evidence directory.')
        with image.open('rb') as source:
            if source.read(8) != b'\x89PNG\r\n\x1a\n':
                raise ValueError('A scene is not a PNG screenshot.')
        caption = item['caption']
        seconds = item['seconds']
        if (not isinstance(caption, str) or not 1 <= len(caption) <= 180
                or any(ord(c) < 32 for c in caption) or '-->' in caption):
            raise ValueError('Use a short, plain single-paragraph scene caption.')
        if isinstance(seconds, bool) or not isinstance(seconds, (int, float)) or not 2 <= seconds <= 8:
            raise ValueError('Use a scene duration of 2–8 seconds.')
        lines = textwrap.wrap(caption, width=92)
        if len(lines) > 2:
            raise ValueError('Scene caption must fit within two lines.')
        scenes.append({'image': str(image), 'caption': caption, 'seconds': seconds,
                       'image_sha256': sha256(image), 'lines': '\n'.join(lines)})
    duration = sum(scene['seconds'] for scene in scenes)
    if not 12 <= duration <= 60:
        raise ValueError('Use a walkthrough duration of 12–60 seconds.')
    return scenes, duration


def build(plan_path, proof_path, output_dir, check=False):
    scenes, duration = inputs(plan_path, proof_path)
    if check:
        return {'mode': 'validated_only', 'scenes': len(scenes), 'duration': duration,
                'iso_sha256': ISO_SHA256}
    for executable in ('ffmpeg', 'ffprobe'):
        if not shutil.which(executable):
            raise RuntimeError('Missing media tool: ' + executable)
    if not FONT.is_file():
        raise RuntimeError('Missing caption font.')
    output_dir.mkdir(parents=True, exist_ok=True)
    if any((output_dir / name).exists() for name in OUTPUTS):
        raise ValueError('Choose a fresh media output directory; existing results are preserved.')
    with tempfile.TemporaryDirectory(prefix='.walkthrough-', dir=output_dir) as temporary:
        work = Path(temporary)
        clips = []
        for index, scene in enumerate(scenes):
            clip_dir = work / ('scene-%02d' % index)
            clip_dir.mkdir()
            (clip_dir / 'caption.txt').write_text(scene['lines'])
            (clip_dir / 'footer.txt').write_text(FOOTER)
            filters = ('scale=1280:624:force_original_aspect_ratio=decrease:flags=lanczos,'
                       'pad=1280:624:(ow-iw)/2:(oh-ih)/2:color=black,'
                       'pad=1280:720:0:0:color=black,'
                       'drawtext=fontfile=%s:textfile=caption.txt:expansion=none:fontsize=22:'
                       'fontcolor=white:x=24:y=637:line_spacing=5,'
                       'drawtext=fontfile=%s:textfile=footer.txt:expansion=none:fontsize=14:'
                       'fontcolor=0xabb8ce:x=24:y=696') % (FONT, FONT)
            clip = work / ('scene-%02d.mp4' % index)
            run(['ffmpeg', '-hide_banner', '-loglevel', 'error', '-nostdin',
                 '-loop', '1', '-framerate', '24', '-i', scene['image'], '-t', scene['seconds'],
                 '-vf', filters, '-an', '-c:v', 'libx264', '-preset', 'veryfast', '-tune', 'stillimage',
                 '-crf', '23', '-pix_fmt', 'yuv420p', '-threads', '2', clip], cwd=clip_dir)
            clips.append(clip)
        (work / 'concat.txt').write_text(''.join("file '%s'\n" % clip.name for clip in clips))
        video = work / OUTPUTS[0]
        run(['ffmpeg', '-hide_banner', '-loglevel', 'error', '-nostdin',
             '-f', 'concat', '-safe', '1', '-i', 'concat.txt', '-c', 'copy',
             '-movflags', '+faststart', video], cwd=work)
        poster = work / OUTPUTS[1]
        run(['ffmpeg', '-hide_banner', '-loglevel', 'error', '-nostdin', '-i', video,
             '-frames:v', '1', poster])
        probe = json.loads(run(['ffprobe', '-v', 'error', '-show_entries',
                               'format=duration,size:stream=codec_name,width,height,r_frame_rate',
                               '-of', 'json', video]))
        stream = probe['streams'][0]
        if (stream['codec_name'] != 'h264' or stream['width'] != 1280 or stream['height'] != 720
                or abs(float(probe['format']['duration']) - duration) > .2):
            raise RuntimeError('Rendered video does not match the planned format or duration.')
        captions = ['WEBVTT', '', 'NOTE',
                    'Actual SolarOS+ 0.2.3 AMD64 UEFI live-VM screenshot sequence, 2 GiB RAM.',
                    'This is not continuous recording, an installation test or a performance benchmark.', '']
        elapsed = 0
        for index, scene in enumerate(scenes, 1):
            captions.extend([str(index), timestamp(elapsed) + ' --> ' + timestamp(elapsed + scene['seconds']),
                             scene['lines'], ''])
            elapsed += scene['seconds']
        (work / OUTPUTS[2]).write_text('\n'.join(captions) + '\n')
        evidence = {'kind': 'actual_vm_screenshot_sequence', 'version': '0.2.3', 'architecture': 'amd64',
                    'memory_mib': 2048, 'iso_sha256': ISO_SHA256, 'duration_seconds': duration,
                    'continuous_recording': False, 'installation_test': False, 'performance_benchmark': False,
                    'boot_proof_sha256': sha256(proof_path), 'ffprobe': probe,
                    'scenes': [{k: v for k, v in scene.items() if k != 'lines'} for scene in scenes],
                    'files': {name: {'sha256': sha256(work / name), 'bytes': (work / name).stat().st_size}
                              for name in OUTPUTS[:3]}}
        (work / OUTPUTS[3]).write_text(json.dumps(evidence, indent=2) + '\n')
        for name in OUTPUTS:
            (work / name).replace(output_dir / name)
    return {'output_dir': str(output_dir), 'duration_seconds': duration, 'scenes': len(scenes),
            'files': OUTPUTS, 'iso_sha256': ISO_SHA256}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--plan', type=Path, required=True)
    parser.add_argument('--boot-proof', type=Path, required=True)
    parser.add_argument('--output-dir', type=Path, required=True)
    parser.add_argument('--check', action='store_true')
    args = parser.parse_args()
    try:
        print(json.dumps(build(args.plan.resolve(), args.boot_proof.resolve(), args.output_dir.resolve(), args.check)))
    except (OSError, ValueError, RuntimeError, subprocess.SubprocessError) as error:
        parser.exit(1, str(error) + '\n')


if __name__ == '__main__':
    main()
