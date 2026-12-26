"""修正在源站被写成乱码或别名的标签，再按清单入库。

只处理能唯一确定清单行的文件：曲名（含繁简归一）对上、且清单里只有一行匹配。
写回标签用清单里的原文，文件名同步，随后交给 import 正常入库。
"""
import csv
import json
import subprocess
from pathlib import Path

from .import_plan import safe

if __package__ and '.' in __package__:
    from ..sources.quality import primary_artist, track_matches
else:
    from sources.quality import primary_artist, track_matches


def read_tags(path):
    raw = subprocess.run(
        ['ffprobe', '-v', 'error', '-show_entries', 'format_tags=title,artist,album',
         '-of', 'json', str(path)], capture_output=True, text=True, timeout=30, check=True).stdout
    tags = json.loads(raw).get('format', {}).get('tags', {})
    return {k.lower(): v for k, v in tags.items()}


def write_tags(path, title, artist, album):
    """用 ffmpeg 复制音频流、只改标签，避免重新编码。"""
    temp = path.with_name(f'.{path.stem}.tmp{path.suffix}')
    command = ['ffmpeg', '-nostdin', '-v', 'error', '-y', '-i', str(path), '-map', '0',
               '-c', 'copy', '-metadata', f'title={title}', '-metadata', f'artist={artist}']
    if album:
        command += ['-metadata', f'album={album}']
    command.append(str(temp))
    subprocess.run(command, capture_output=True, timeout=120, check=True)
    temp.replace(path)


def plan_fixes(root):
    """返回 (可修列表, 待人工列表)。"""
    root = Path(root)
    inbox = root / 'Inbox'
    catalog = sorted(root.glob('QQ音乐歌单*.csv'))
    if len(catalog) != 1:
        raise ValueError('根目录应有唯一一份 QQ音乐歌单*.csv')
    with catalog[0].open('r', encoding='utf-8-sig', newline='') as f:
        rows = list(csv.DictReader(f, strict=True))

    fixes, manual = [], []
    for path in sorted(inbox.glob('*.mp3')):
        tags = read_tags(path)
        title, artist = tags.get('title', ''), tags.get('artist', '')
        # 文件名的「歌手 - 曲名」是下载时按清单写的，比标签可靠。
        stem_artist, _, stem_title = path.stem.partition(' - ')
        hits = [r for r in rows if track_matches(r['歌手'], r['歌名'],
                                                primary_artist(stem_artist), stem_title)]
        if not hits:
            # 文件名可能因过长被截断，再用标签里的歌手和曲名找一次。
            hits = [r for r in rows if track_matches(r['歌手'], r['歌名'],
                                                    primary_artist(artist), title)]
        links = {r['歌曲链接'].strip() for r in hits}
        item = {'文件': path.name, '标签曲名': title, '标签歌手': artist,
                '清单曲名': hits[0]['歌名'] if hits else '',
                '清单歌手': hits[0]['歌手'] if hits else '',
                '匹配行数': len(hits)}
        if not hits:
            item['原因'] = '清单里没有唯一对应行'
            manual.append(item)
            continue
        if len(links) > 1:
            item['原因'] = f'清单有 {len(hits)} 行不同版本'
            manual.append(item)
            continue
        row = hits[0]
        needs = (title != row['歌名'] or artist != row['歌手'])
        item['需要修改'] = '是' if needs else '否'
        fixes.append((path, row, item))
    return fixes, manual


def apply_fixes(root, fixes):
    done = []
    for path, row, item in fixes:
        write_tags(path, row['歌名'], row['歌手'], row['专辑'])
        target = path.with_name(f"{safe(row['歌手'])} - {safe(row['歌名'])}{path.suffix}")
        if target != path and not target.exists():
            path.rename(target)
            lyric = path.with_suffix('.lrc')
            if lyric.exists():
                lyric.rename(target.with_suffix('.lrc'))
        done.append(item)
    return done
