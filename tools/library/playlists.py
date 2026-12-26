"""按指定来源重建本地歌单，预览和写入使用同一份分组结果。"""
import os
import tempfile
from collections import Counter
from pathlib import Path

from .inventory import inventory
from .regroup import group, load_rules

if '.' in __package__:
    from ..matching.catalog import load_targets, path_key
else:
    from matching.catalog import load_targets, path_key


def build(root):
    root = Path(root)
    catalog = list(root.glob('QQ音乐歌单*.csv'))
    if len(catalog) != 1 or catalog[0].is_symlink():
        raise ValueError('根目录应有唯一一份 QQ音乐歌单*.csv 原文件')
    rows = [r for refs in load_targets(catalog[0]).values() for r in refs]
    rules = load_rules(root)
    files, warnings = inventory(root, root / 'logs', library_only=True)
    if warnings:
        raise ValueError('播放库扫描异常，未写入歌单：' + '、'.join(warnings[:5]))
    audio = {path_key(f['路径']): f for f in files if f['类型'] == '音频'}
    invalid = [r['播放文件相对路径'] or r['歌名'] for r in rows
               if r['入库状态'] == '已有' and path_key(r['播放文件相对路径']) not in audio]
    if invalid:
        raise ValueError('已入库路径失效，请先核对：' + '、'.join(invalid[:5]))
    grouped = group(rows, audio, rules)
    covered = {path_key(track['路径']) for tracks in grouped.values() for track in tracks}
    missing = Counter(r['歌单'] for r in rows if r['入库状态'] in ('缺失', '待核版'))
    report = {'歌单数': len(grouped), '条目': {k: len(v) for k, v in grouped.items()},
              '播放文件': len(audio), '已覆盖': len(covered),
              '未分组': sorted(audio.keys() - covered), '未入库': dict(missing)}
    return grouped, report


def render(tracks):
    lines = ['#EXTM3U']
    for track in tracks:
        path = track['路径']
        if '\n' in path or '\r' in path:
            raise ValueError(f'路径含换行，无法写入 M3U8：{path!r}')
        title = track.get('歌名') or Path(path).stem
        artist = track.get('歌手') or Path(path).parts[1]
        label = ' '.join(f'{artist} - {title}'.splitlines())
        lines.extend([f"#EXTINF:{round(track['时长秒'])},{label}", f'../{path}'])
    return '\n'.join(lines) + '\n'


def run(root, apply=False):
    playlists, report = build(root)
    if not apply:
        return report
    folder = Path(root) / 'Playlists'
    if folder.is_symlink():
        raise ValueError('Playlists 必须为本地目录')
    folder.mkdir(mode=0o700, exist_ok=True)
    with tempfile.TemporaryDirectory(dir=folder) as tmp:
        staged = []
        for name, tracks in playlists.items():
            target = folder / f'{name}.m3u8'
            if target.is_symlink() or (target.exists() and not target.is_file()):
                raise ValueError(f'歌单路径异常：{target}')
            content = render(tracks)
            if target.exists() and target.read_bytes() == content.encode('utf-8'):
                continue
            path = Path(tmp) / target.name
            path.write_text(content, encoding='utf-8')
            if target.exists():
                path.chmod(target.stat().st_mode & 0o777)
            staged.append((path, target))
        for path, target in staged:
            os.replace(path, target)
    report['已写入'] = [target.name for _, target in staged]
    return report
