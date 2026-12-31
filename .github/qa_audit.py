# -*- coding: utf-8 -*-
"""Post-render QA audit: contact sheet (qa_sheet.jpg) + audio/stream checks (qa_report.json).

Usage:
    python .github/scripts/qa_audit.py <out_dir> [optional_mp4_path]

Designed to be self-contained (Python stdlib + ffmpeg; uses ffprobe and Pillow when available)
and advisory (logs warnings and exits 0 on unexpected errors so releases are never blocked).
"""
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile


def find_ffmpeg():
    exe = shutil.which('ffmpeg')
    if exe:
        return exe
    try:
        import imageio_ffmpeg
        return imageio_ffmpeg.get_ffmpeg_exe()
    except Exception:
        return None


def find_mp4(out_dir, explicit=None):
    if explicit and os.path.isfile(explicit):
        return explicit
    info_path = os.path.join(out_dir, 'info.json')
    if os.path.isfile(info_path):
        try:
            info = json.load(open(info_path, encoding='utf-8'))
            if not info.get('ok'):
                return None
            f = info.get('file') or ''
            if f:
                cand = os.path.join(out_dir, f)
                if os.path.isfile(cand):
                    return cand
        except Exception:
            pass
    cands = [
        os.path.join(out_dir, n)
        for n in sorted(os.listdir(out_dir))
        if n.endswith('.mp4') and not n.endswith('_ngang_16x9.mp4')
    ]
    if cands:
        return cands[0]
    all_mp4 = [os.path.join(out_dir, n) for n in sorted(os.listdir(out_dir)) if n.endswith('.mp4')]
    return all_mp4[0] if all_mp4 else None


def probe_media(ffmpeg_exe, mp4_path):
    meta = {
        'duration_s': 0.0,
        'size_mb': round(os.path.getsize(mp4_path) / (1024 * 1024), 2),
        'width': 0,
        'height': 0,
        'fps': 0.0,
        'video_codec': '',
        'audio_codec': '',
        'sample_rate': 0,
        'channels': 0,
    }
    ffprobe_exe = shutil.which('ffprobe')
    if ffprobe_exe:
        try:
            r = subprocess.run(
                [
                    ffprobe_exe, '-v', 'error',
                    '-show_entries', 'format=duration:stream=codec_type,codec_name,width,height,r_frame_rate,sample_rate,channels',
                    '-of', 'json', mp4_path,
                ],
                capture_output=True, text=True, timeout=30,
            )
            if r.returncode == 0 and r.stdout.strip():
                data = json.loads(r.stdout)
                meta['duration_s'] = round(float(data.get('format', {}).get('duration') or 0.0), 2)
                for st in data.get('streams') or []:
                    if st.get('codec_type') == 'video' and not meta['video_codec']:
                        meta['video_codec'] = st.get('codec_name') or ''
                        meta['width'] = int(st.get('width') or 0)
                        meta['height'] = int(st.get('height') or 0)
                        rfr = str(st.get('r_frame_rate') or '')
                        if '/' in rfr:
                            a, b = rfr.split('/', 1)
                            if float(b) > 0:
                                meta['fps'] = round(float(a) / float(b), 2)
                    elif st.get('codec_type') == 'audio' and not meta['audio_codec']:
                        meta['audio_codec'] = st.get('codec_name') or ''
                        meta['sample_rate'] = int(st.get('sample_rate') or 0)
                        meta['channels'] = int(st.get('channels') or 0)
                if meta['duration_s'] > 0 and meta['width'] > 0:
                    return meta
        except Exception:
            pass

    # Fallback: parse `ffmpeg -i` stderr (works when only imageio-ffmpeg is installed)
    r = subprocess.run([ffmpeg_exe, '-hide_banner', '-i', mp4_path], capture_output=True, text=True, timeout=30)
    txt = (r.stderr or '') + '\n' + (r.stdout or '')
    m = re.search(r'Duration:\s*(\d+):(\d+):(\d+(?:\.\d+)?)', txt)
    if m:
        meta['duration_s'] = round(int(m.group(1)) * 3600 + int(m.group(2)) * 60 + float(m.group(3)), 2)
    mv = re.search(r'Video:\s*([a-zA-Z0-9_]+).*?(\d{2,5})x(\d{2,5})', txt)
    if mv:
        meta['video_codec'] = mv.group(1)
        meta['width'] = int(mv.group(2))
        meta['height'] = int(mv.group(3))
    mf = re.search(r'(\d+(?:\.\d+)?)\s*fps', txt)
    if mf:
        meta['fps'] = round(float(mf.group(1)), 2)
    ma = re.search(r'Audio:\s*([a-zA-Z0-9_]+).*?(\d+)\s*Hz,\s*(mono|stereo|\d+\s*channels)', txt)
    if ma:
        meta['audio_codec'] = ma.group(1)
        meta['sample_rate'] = int(ma.group(2))
        ch = ma.group(3)
        meta['channels'] = 1 if ch == 'mono' else 2 if ch == 'stereo' else int(re.findall(r'\d+', ch)[0])
    return meta


def audit_audio(ffmpeg_exe, mp4_path):
    res = {'lufs_i': None, 'true_peak_dbfs': None, 'lra_lu': None, 'dead_gaps': []}
    r = subprocess.run(
        [
            ffmpeg_exe, '-hide_banner', '-nostats', '-i', mp4_path,
            '-af', 'ebur128=peak=true,silencedetect=noise=-50dB:d=1.0',
            '-f', 'null', '-',
        ],
        capture_output=True, text=True, timeout=180,
    )
    txt = r.stderr or ''
    m_sum = re.search(r'Summary:([\s\S]*)$', txt)
    block = m_sum.group(1) if m_sum else txt
    mi = re.search(r'\bI:\s*(-?\d+(?:\.\d+)?)\s*LUFS', block)
    ml = re.search(r'\bLRA:\s*(-?\d+(?:\.\d+)?)\s*LU', block)
    mp = re.search(r'True peak:[\s\S]{0,60}?\bPeak:\s*(-?\d+(?:\.\d+)?)\s*dBFS', block)
    if not mp:
        mp = re.search(r'\bPeak:\s*(-?\d+(?:\.\d+)?)\s*dBFS', block)
    if mi:
        res['lufs_i'] = round(float(mi.group(1)), 1)
    if ml:
        res['lra_lu'] = round(float(ml.group(1)), 1)
    if mp:
        res['true_peak_dbfs'] = round(float(mp.group(1)), 1)

    cur_start = None
    for line in txt.splitlines():
        ms = re.search(r'silence_start:\s*(\d+(?:\.\d+)?)', line)
        me = re.search(r'silence_end:\s*(\d+(?:\.\d+)?)\s*\|\s*silence_duration:\s*(\d+(?:\.\d+)?)', line)
        if ms:
            cur_start = float(ms.group(1))
        elif me:
            end = float(me.group(1))
            dur = float(me.group(2))
            st = cur_start if cur_start is not None else max(0.0, end - dur)
            res['dead_gaps'].append({
                'start_s': round(st, 2),
                'end_s': round(end, 2),
                'duration_s': round(dur, 2),
            })
            cur_start = None
    return res


def fmt_ts(sec):
    m = int(sec // 60)
    s = sec - m * 60
    return f'{m}:{s:04.1f}'


def build_contact_sheet(ffmpeg_exe, mp4_path, meta, report, out_path):
    dur = max(0.5, float(meta.get('duration_s') or 1.0))
    cols, rows = 4, 3
    n_frames = cols * rows
    is_landscape = meta.get('width', 0) > meta.get('height', 0)
    tw = 420 if is_landscape else 320
    th = int(round(tw * (meta['height'] / meta['width']))) if meta.get('width', 0) > 0 and meta.get('height', 0) > 0 else (236 if is_landscape else 568)
    th += th % 2

    # Sample evenly across 0.0 -> 97% of duration (always catches start frame & end card)
    times = [0.0] + [round((dur * 0.97) * i / (n_frames - 1), 2) for i in range(1, n_frames)]

    try:
        from PIL import Image, ImageDraw, ImageFont
        has_pil = True
    except Exception:
        has_pil = False

    if has_pil:
        with tempfile.TemporaryDirectory() as tmp:
            frames = []
            for idx, ts in enumerate(times):
                fp = os.path.join(tmp, f'f_{idx:02d}.jpg')
                subprocess.run(
                    [
                        ffmpeg_exe, '-v', 'error', '-y',
                        '-ss', f'{ts:.2f}', '-i', mp4_path,
                        '-frames:v', '1', '-vf', f'scale={tw}:{th}',
                        '-q:v', '4', fp,
                    ],
                    capture_output=True, timeout=30,
                )
                if not os.path.isfile(fp) and idx > 0:
                    subprocess.run(
                        [
                            ffmpeg_exe, '-v', 'error', '-y',
                            '-sseof', '-0.15', '-i', mp4_path,
                            '-frames:v', '1', '-vf', f'scale={tw}:{th}',
                            '-q:v', '4', fp,
                        ],
                        capture_output=True, timeout=30,
                    )
                if os.path.isfile(fp):
                    frames.append((ts, Image.open(fp).convert('RGB')))
                else:
                    frames.append((ts, Image.new('RGB', (tw, th), (24, 24, 28))))

            pad = 8
            head_h = 56
            sw = cols * tw + (cols + 1) * pad
            sh = head_h + rows * th + (rows + 1) * pad
            sheet = Image.new('RGB', (sw, sh), (18, 20, 26))
            draw = ImageDraw.Draw(sheet)

            font_path = None
            for cand in (
                '/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf',
                'C:/Windows/Fonts/arialbd.ttf',
                'engine/assets/fonts/Montserrat.ttf',
            ):
                if os.path.isfile(cand):
                    font_path = cand
                    break
            f_hdr = ImageFont.truetype(font_path, 20) if font_path else ImageFont.load_default()
            f_ts = ImageFont.truetype(font_path, 16) if font_path else ImageFont.load_default()

            status = report.get('status', 'PASS')
            st_col = (74, 222, 128) if status == 'PASS' else (251, 191, 36)
            lufs = report['audio'].get('lufs_i')
            peak = report['audio'].get('true_peak_dbfs')
            hdr_txt = (
                f"QA {status}  |  {meta['width']}x{meta['height']} {meta['fps']}fps  |  "
                f"{meta['duration_s']:.1f}s  |  {meta['size_mb']:.2f} MB  |  "
                f"LUFS {lufs if lufs is not None else 'n/a'}  |  Peak {peak if peak is not None else 'n/a'} dBFS  |  "
                f"Silence {len(report['audio'].get('dead_gaps') or [])}"
            )
            draw.rectangle((0, 0, sw, head_h), fill=(26, 30, 40))
            draw.rectangle((0, 0, 10, head_h), fill=st_col)
            draw.text((22, 17), hdr_txt, fill=(242, 244, 248), font=f_hdr)

            for i, (ts, im) in enumerate(frames):
                c = i % cols
                r = i // cols
                x = pad + c * (tw + pad)
                y = head_h + pad + r * (th + pad)
                sheet.paste(im, (x, y))
                im.close()
                lbl = fmt_ts(ts)
                bbox = draw.textbbox((0, 0), lbl, font=f_ts)
                lw = bbox[2] - bbox[0]
                lh = bbox[3] - bbox[1]
                draw.rounded_rectangle((x + 8, y + 8, x + 20 + lw, y + 18 + lh), radius=6, fill=(14, 16, 22))
                draw.text((x + 14, y + 12), lbl, fill=(255, 255, 255), font=f_ts)

            sheet.save(out_path, 'JPEG', quality=86)
            return True

    # Pure ffmpeg fallback (when Pillow is not installed, e.g. anime.yml ghep job)
    fps_expr = f'{n_frames}/{dur:.3f}'
    r = subprocess.run(
        [
            ffmpeg_exe, '-v', 'error', '-y', '-i', mp4_path,
            '-vf', f'fps={fps_expr},scale={tw}:-1,pad=iw+12:ih+12:6:6:color=0x161822,tile={cols}x{rows}',
            '-frames:v', '1', '-q:v', '4', out_path,
        ],
        capture_output=True, timeout=60,
    )
    return r.returncode == 0 and os.path.isfile(out_path)


def build_checks(meta, audio):
    checks = []
    if meta['width'] > 0 and meta['height'] > 0:
        checks.append({'name': 'video_stream', 'level': 'PASS', 'detail': f"{meta['width']}x{meta['height']} @ {meta['fps']}fps ({meta['video_codec']})"})
    else:
        checks.append({'name': 'video_stream', 'level': 'WARN', 'detail': 'Missing video stream info'})

    if meta['audio_codec']:
        checks.append({'name': 'audio_stream', 'level': 'PASS', 'detail': f"{meta['audio_codec']} {meta['sample_rate']}Hz {meta['channels']}ch"})
    else:
        checks.append({'name': 'audio_stream', 'level': 'WARN', 'detail': 'No audio stream detected'})

    lufs = audio.get('lufs_i')
    if lufs is not None:
        ok = -18.5 <= lufs <= -12.0
        checks.append({'name': 'loudness', 'level': 'PASS' if ok else 'WARN', 'detail': f"{lufs} LUFS (target -18.5 to -12.0)"})
    else:
        checks.append({'name': 'loudness', 'level': 'WARN', 'detail': 'Could not measure LUFS'})

    peak = audio.get('true_peak_dbfs')
    if peak is not None:
        ok = peak <= -0.8
        checks.append({'name': 'true_peak', 'level': 'PASS' if ok else 'WARN', 'detail': f"{peak} dBFS (target <= -0.8)"})
    else:
        checks.append({'name': 'true_peak', 'level': 'WARN', 'detail': 'Could not measure True Peak'})

    gaps = audio.get('dead_gaps') or []
    if not gaps:
        checks.append({'name': 'dead_gaps', 'level': 'PASS', 'detail': 'No silence >= 1.0s below -50 dBFS'})
    else:
        txt = ', '.join(f"{fmt_ts(g['start_s'])} ({g['duration_s']}s)" for g in gaps[:5])
        checks.append({'name': 'dead_gaps', 'level': 'WARN', 'detail': f"{len(gaps)} silent gap(s): {txt}"})

    size_ok = meta['size_mb'] <= 100.0
    checks.append({'name': 'file_size', 'level': 'PASS' if size_ok else 'WARN', 'detail': f"{meta['size_mb']:.2f} MB"})
    return checks


def write_summary(report, mp4_name):
    summary_file = os.environ.get('GITHUB_STEP_SUMMARY')
    if not summary_file:
        return
    m = report['media']
    a = report['audio']
    lines = [
        f"## QA Audit: `{report['status']}` — `{mp4_name}`",
        "",
        "| Metric | Value |",
        "|---|---|",
        f"| Resolution | `{m['width']}x{m['height']}` @ `{m['fps']} fps` (`{m['video_codec']}`) |",
        f"| Duration / Size | `{m['duration_s']:.1f}s` / `{m['size_mb']:.2f} MB` |",
        f"| Audio | `{m['audio_codec']}` `{m['sample_rate']} Hz` `{m['channels']} ch` |",
        f"| Loudness / Peak | `{a['lufs_i']} LUFS` / `{a['true_peak_dbfs']} dBFS` (LRA `{a['lra_lu']} LU`) |",
        f"| Silent Gaps (>=1s) | `{len(a['dead_gaps'])}` |",
        "",
        "| Check | Status | Detail |",
        "|---|---|---|",
    ]
    for c in report['checks']:
        lines.append(f"| `{c['name']}` | **{c['level']}** | {c['detail']} |")
    lines.append("")
    lines.append("Contact sheet attached to the Release as `qa_sheet.jpg` (`qa_report.json` for full metrics).")
    with open(summary_file, 'a', encoding='utf-8') as f:
        f.write('\n'.join(lines) + '\n')


def main():
    if len(sys.argv) < 2:
        print('Usage: qa_audit.py <out_dir> [mp4_path]')
        return 0
    out_dir = sys.argv[1]
    explicit = sys.argv[2] if len(sys.argv) > 2 else None
    if not os.path.isdir(out_dir):
        print(f'[QA] skip: missing dir {out_dir}')
        return 0
    mp4_path = find_mp4(out_dir, explicit)
    if not mp4_path:
        print('[QA] skip: no rendered mp4 found')
        return 0
    ffmpeg_exe = find_ffmpeg()
    if not ffmpeg_exe:
        print('[QA] skip: ffmpeg not found')
        return 0

    print(f'[QA] auditing {mp4_path} with {ffmpeg_exe}')
    meta = probe_media(ffmpeg_exe, mp4_path)
    audio = audit_audio(ffmpeg_exe, mp4_path) if meta.get('audio_codec') else {'lufs_i': None, 'true_peak_dbfs': None, 'lra_lu': None, 'dead_gaps': []}
    checks = build_checks(meta, audio)
    status = 'WARN' if any(c['level'] != 'PASS' for c in checks) else 'PASS'
    report = {
        'status': status,
        'file': os.path.basename(mp4_path),
        'media': meta,
        'audio': audio,
        'checks': checks,
        'has_sheet': False,
    }
    sheet_path = os.path.join(out_dir, 'qa_sheet.jpg')
    try:
        report['has_sheet'] = build_contact_sheet(ffmpeg_exe, mp4_path, meta, report, sheet_path)
    except Exception as e:
        print(f'[QA] contact sheet warning: {e}')

    report_path = os.path.join(out_dir, 'qa_report.json')
    with open(report_path, 'w', encoding='utf-8') as f:
        json.dump(report, f, ensure_ascii=False, indent=2)

    # Merge compact QA summary into info.json so the web app can show PASS/WARN badges
    info_path = os.path.join(out_dir, 'info.json')
    if os.path.isfile(info_path):
        try:
            info = json.load(open(info_path, encoding='utf-8'))
            if info.get('ok'):
                info['qa'] = {
                    'status': status,
                    'has_sheet': report['has_sheet'],
                    'lufs': audio.get('lufs_i'),
                    'peak': audio.get('true_peak_dbfs'),
                    'gaps': len(audio.get('dead_gaps') or []),
                    'size_mb': meta.get('size_mb'),
                    'warns': [c['name'] for c in checks if c['level'] != 'PASS'],
                }
                with open(info_path, 'w', encoding='utf-8') as f:
                    json.dump(info, f, ensure_ascii=False)
        except Exception as e:
            print(f'[QA] info.json update skipped: {e}')

    try:
        write_summary(report, os.path.basename(mp4_path))
    except Exception as e:
        print(f'[QA] summary write skipped: {e}')

    print(f"[QA] {status}: {meta['width']}x{meta['height']} {meta['duration_s']}s {meta['size_mb']}MB | LUFS={audio['lufs_i']} Peak={audio['true_peak_dbfs']} Gaps={len(audio['dead_gaps'])} | sheet={report['has_sheet']}")
    return 0


if __name__ == '__main__':
    try:
        sys.exit(main())
    except Exception as exc:
        print(f'[QA] unexpected warning (non-fatal): {exc}')
        sys.exit(0)
