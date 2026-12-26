"""本地曲库盘点。按解码后的样本比对，不改标签或文件。"""
import hashlib
import json
import os
import subprocess
import tempfile
from collections import defaultdict
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

AUDIO = set('.mp3 .ogg .m4a .wav .flac .aac .aif .aiff .wma .opus .alac .ape .wv .mka .dsf .dff .mp2 .ac3 .caf .oga'.split())
VIDEO = set('.dat .mp4 .mov .mkv .avi .m4v .webm .vob .ts'.split())
SIDE = set('.nfo .m3u .m3u8 .jpg .jpeg .png .webp .lrc .txt .cue .pdf'.split())


def run(args):
    result = subprocess.run(args, capture_output=True, text=True, errors='replace', timeout=180)
    if result.returncode:
        raise ValueError(result.stderr.strip()[:300] or f'{args[0]} 退出 {result.returncode}')
    return result.stdout


def decoded(path):
    """解码音频流，返回 (PCM 的 SHA256, 解码字节数)。

    不用 -xerror：酷我等源文件末尾偶有坏帧，严格模式会整首判失败，
    但解码出的样本数与时长完全对得上。哈希用于去重，字节数用于判断是否完整。
    """
    result = subprocess.run(['ffmpeg', '-nostdin', '-v', 'quiet', '-protocol_whitelist', 'file',
                             '-threads', '1', '-i', str(path), '-map', '0:a:0', '-c:a', 'pcm_s32le',
                             '-f', 's32le', '-'], capture_output=True, timeout=300)
    if result.returncode:
        raise ValueError(f'ffmpeg 解码失败，退出 {result.returncode}')
    data = result.stdout
    if not data:
        raise ValueError('音频解码结果为空')
    return hashlib.sha256(data).hexdigest(), len(data)


def inspect_audio(path):
    probe = json.loads(run(['ffprobe', '-v', 'error', '-protocol_whitelist', 'file',
        '-select_streams', 'a:0', '-show_entries',
        'stream=codec_name,sample_rate,channels,duration:stream_tags=title,artist,album:format=duration:format_tags=artist,album,title',
        '-of', 'json', str(path)]))
    if not probe.get('streams'):
        raise ValueError('未找到音轨')
    stream = probe['streams'][0]
    fmt = probe.get('format', {})
    tags = {k.lower(): v for scope in (fmt, stream) for k, v in scope.get('tags', {}).items()}
    seconds = float(fmt.get('duration') or stream.get('duration') or 0)
    if seconds <= 0:
        raise ValueError('时长无效')
    # 解码一次，同时拿到去重哈希和用于判断完整性的字节数。
    pcm, size = decoded(path)
    expected = seconds * int(stream['sample_rate']) * int(stream['channels']) * 4
    if abs(size - expected) / expected > 0.01:
        raise ValueError(f'解码样本数 {size} 与时长推算的 {int(expected)} 相差过大，文件可能不完整')
    return {'歌名': tags.get('title', ''), '歌手': tags.get('artist', ''), '专辑': tags.get('album', ''),
            '编码': stream['codec_name'], '时长秒': round(seconds, 3), '采样率': int(stream['sample_rate']),
            '声道': stream['channels'], 'PCM_SHA256': pcm}


def inventory(root: Path, logs: Path, refresh=False, *, library_only=False):
    """只读播放库模式复用缓存，不扫描归档，也不覆盖全库缓存。"""
    cache_path = logs / 'inventory-v1.json'
    try:
        cache = {} if refresh else json.loads(cache_path.read_text(encoding='utf-8'))
        if not isinstance(cache, dict):
            cache = {}
    except (FileNotFoundError, ValueError):
        cache = {}
    work, rows, warnings = [], [], []
    areas = ('Library',) if library_only else ('Library', 'Archive')
    for name in areas:
        base = root / name
        if not base.is_dir() or base.is_symlink():
            raise ValueError(f'{name} 不存在或是符号链接，停止核对')
        for folder, dirs, files in os.walk(base, onerror=lambda error: warnings.append(str(error))):
            for d in list(dirs):
                if (Path(folder) / d).is_symlink():
                    dirs.remove(d)
                    warnings.append(f'跳过符号链接目录 {Path(folder, d).relative_to(root)}')
            for file in files:
                if file == '.DS_Store' or file.startswith('._'):
                    continue
                path = Path(folder, file)
                rel = str(path.relative_to(root))
                ext = path.suffix.lower()
                row = {'路径': rel, '区域': name}
                rows.append(row)
                if path.is_symlink() or not path.is_file():
                    row.update(类型='跳过', 问题='符号链接或非常规文件')
                    warnings.append(rel)
                    continue
                stat = path.stat()
                row['字节'] = stat.st_size
                if ext not in AUDIO:
                    row['类型'] = '视频' if ext in VIDEO else '附属' if ext in SIDE else '未知'
                    if row['类型'] == '未知':
                        warnings.append(f'未识别文件 {rel}')
                    continue
                row['类型'] = '音频'
                key = [stat.st_size, stat.st_mtime_ns, stat.st_ctime_ns, stat.st_ino]
                work.append((path, row, key))

    def read(job):
        path, row, key = job
        old = cache.get(row['路径'])
        if isinstance(old, dict) and old.get('key') == key and isinstance(old.get('data'), dict) and old['data'].get('PCM_SHA256'):
            return old['data']
        try:
            return inspect_audio(path)
        except (OSError, KeyError, ValueError, subprocess.TimeoutExpired) as exc:
            return {'问题': str(exc)}

    updated = {}
    with ThreadPoolExecutor(max_workers=3) as pool:
        for (_, row, key), data in zip(work, pool.map(read, work)):
            row.update(data)
            if '问题' in data:
                warnings.append(f"{row['路径']} {data['问题']}")
            else:
                updated[row['路径']] = {'key': key, 'data': data}
    if not library_only:
        with tempfile.NamedTemporaryFile('w', encoding='utf-8', dir=logs, delete=False) as tmp:
            json.dump(updated, tmp, ensure_ascii=False)
        os.replace(tmp.name, cache_path)
    return sorted(rows, key=lambda r: r['路径']), warnings


def duplicates(rows):
    groups = defaultdict(list)
    for row in rows:
        if row.get('PCM_SHA256'):
            groups[row['采样率'], row['声道'], row['PCM_SHA256']].append(row['路径'])
    return [paths for paths in groups.values() if len(paths) > 1]
