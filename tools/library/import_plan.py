"""把 Inbox 里已核实的文件按 Library 规则摆放，并回填清单。

默认只生成方案，不改任何文件。加 --apply 才移动文件、回填 CSV 和已存在的 M3U8。
码率、编码不合要求的文件不会被排入方案。
"""
import csv
import json
import os
import re
import shutil
import subprocess
import tempfile
from collections import defaultdict
from pathlib import Path

from . import import_tags
from .inventory import AUDIO

if __package__ and '.' in __package__:
    from ..sources.quality import (album_key, fallback_ok, hint_list, match_text, primary_artist,
                                   title_key, track_matches)
    from ..matching.catalog import REQUIRED, version_hint
else:
    from sources.quality import (album_key, fallback_ok, hint_list, match_text, primary_artist,
                                 title_key, track_matches)
    from matching.catalog import REQUIRED, version_hint

QUALITY_MIN, QUALITY_MAX = 256, 340
LOSSY_CODECS = {'mp3', 'aac', 'vorbis', 'opus'}
UNSAFE = re.compile(r'[/\\:*?"<>|\x00-\x1f]')
# 文件名里能安全保留、也不影响可读性的标点。
KEEP_PUNCT = {'?': '？', '*': '＊'}


def probe(path):
    raw = subprocess.run(
        ['ffprobe', '-v', 'error', '-select_streams', 'a:0', '-show_entries',
         'stream=codec_name,sample_rate,channels,bit_rate:stream_tags=title,artist,album:'
         'format=duration:format_tags=title,artist,album',
         '-of', 'json', str(path)], capture_output=True, text=True, timeout=60, check=True).stdout
    info = json.loads(raw)
    if not info.get('streams'):
        raise ValueError('没有音轨')
    stream = info['streams'][0]
    # MP3 的 ID3 标签在 format 层，个别容器写在 stream 层，两处都读。
    tags = {k.lower(): v for scope in (info.get('format', {}), stream)
            for k, v in (scope.get('tags') or {}).items()}
    seconds = float(info.get('format', {}).get('duration') or 0)
    size = Path(path).stat().st_size
    measured = round(size * 8 / seconds / 1000, 1) if seconds else 0
    try:
        audio_kbps = float(stream.get('bit_rate') or 0) / 1000
    except (TypeError, ValueError):
        audio_kbps = 0
    if audio_kbps > 0:
        measured = round(audio_kbps, 1)
    return {'编码': stream['codec_name'], '采样率': int(stream['sample_rate']),
            '声道': stream['channels'], '时长秒': round(seconds, 3), '字节': size,
            '实测码率': round(measured, 1),
            '标签曲名': tags.get('title', ''), '标签歌手': tags.get('artist', ''),
            '标签专辑': tags.get('album', '')}


SITE_TAG = re.compile(r'\[(?:music\.[a-z.]+|.*?\.com|.*?\.cn)\]', re.I)


def strip_site_tags(text):
    """去掉咪咕等源偶尔加进标签的站点后缀，如 周杰伦[music.migu.cn]。"""
    return SITE_TAG.sub('', str(text or '')).strip()


def safe(text, limit=100):
    """替换文件系统不接受的字符，并去掉首尾空白、点和下划线。

    `?` 这类标点在专辑名里常见（如 Shall We Dance? Shall We Talk!），
    换成全角形式保留可读性，不用下划线。
    """
    text = ''.join(KEEP_PUNCT.get(ch, ch) for ch in str(text))
    return UNSAFE.sub('_', text).strip().strip('. _').strip()[:limit]


# 版本线索对应的路径后缀，沿用库里已有的写法（如 第三者 (Live).mp3）。
VERSION_SUFFIX = {'现场': 'Live', '翻唱': 'Cover', '伴奏': '伴奏', '重制': 'Remastered',
                  '指弹': '指弹', '改编': '改编', '原版': '原版'}


def library_path(row, audio, ext, version, track_no=1):
    """按 歌手/专辑或单曲/NN - 曲名 (版本).扩展名 生成播放路径。

    专辑优先用清单的；但清单专辑与文件标签专辑完全不同时，说明拿到的是另一张专辑
    的录音（如清单要精选合集、实际下到原专辑），按文件标签归档更准确。
    """
    artist = safe(row['歌手'] or audio.get('标签歌手') or '未知歌手')
    album = album_for(row['专辑'], audio.get('标签专辑'))
    title = safe(row['歌名'] or audio.get('标签曲名') or Path(ext).stem)
    suffix = ''
    if version and version != '未标注':
        labels = [VERSION_SUFFIX.get(v, v) for v in hint_list(version)]
        suffix = f" ({', '.join(labels)})"
    return f'Library/{artist}/{album}/{track_no:02d} - {title}{suffix}{ext}'


def album_for(listed, tagged):
    """决定归档专辑：清单与标签一致或标签为空时用清单，否则用标签。"""
    if not tagged:
        return safe(listed or '单曲')
    if not listed or album_key(listed) == album_key(tagged):
        return safe(tagged if not listed else listed)
    return safe(tagged)


def match_rows(rows, name, artist, album):
    """按曲名、主唱和版本线索找清单行，现场版优先与同版本匹配。

    返回所有命中的行；调用方必须处理多行的情况，不能直接取第一条，
    否则同一链接会被不同文件覆盖，后写的顶掉先写的。
    """
    hints = hint_list(version_hint(name, album))
    hits = [r for r in rows if track_matches(r['歌手'], r['歌名'], artist, name)]
    if hints and hits:
        # 清单没有版本线索列，只能从歌名和专辑推，和扫描报告的判定方式一致。
        same = [r for r in hits
                if set(hint_list(version_hint(r['歌名'], r['专辑']))) == set(hints)]
        return same or hits
    return hits


def pick_row(hits, audio):
    """在多行同名记录里挑出这个文件对应的那行。

    同一歌曲链接的多行是同一条记录（只是被多个歌单引用），不算冲突。
    否则按文件标签的专辑匹配清单专辑；匹配不到唯一结果时返回 None，
    交由调用方报为需人工确认，避免直接取第一条把别的链接覆盖掉。
    """
    if len(hits) == 1:
        return hits[0]
    links = {r['歌曲链接'].strip() for r in hits}
    if len(links) == 1:
        return hits[0]
    tagged = audio.get('标签专辑') or ''
    if tagged:
        same = [r for r in hits if album_key(r['专辑']) == album_key(tagged)]
        if len({r['歌曲链接'] for r in same}) == 1 and same:
            return same[0]
        partial = [r for r in hits
                   if album_key(r['专辑']) and (album_key(r['专辑']) in album_key(tagged)
                                                or album_key(tagged) in album_key(r['专辑']))]
        if len({r['歌曲链接'] for r in partial}) == 1 and partial:
            return partial[0]
    return None


def existing_max_track(root, artist, album):
    """专辑目录里已有文件的最大曲序，新文件从它往后接。"""
    folder = Path(root) / 'Library' / safe(artist) / safe(album)
    if not folder.is_dir():
        return 0
    numbers = []
    for path in folder.iterdir():
        found = re.match(r'^(\d{1,3})\s*[-–]', path.name)
        if found:
            numbers.append(int(found.group(1)))
    return max(numbers, default=0)


def plan(root, refresh=False):
    """核对 Inbox 每个文件，给出可入库的方案和问题清单。"""
    root = Path(root)
    inbox = root / 'Inbox'
    if not inbox.is_dir() or inbox.is_symlink():
        raise ValueError('Inbox 必须为本地目录')
    tag_config = import_tags.load_config(root)
    catalog = sorted(root.glob('QQ音乐歌单*.csv'))
    if len(catalog) != 1 or catalog[0].is_symlink():
        raise ValueError('根目录应有唯一一份 QQ音乐歌单*.csv')
    with catalog[0].open('r', encoding='utf-8-sig', newline='') as f:
        reader = csv.DictReader(f, strict=True)
        fields = reader.fieldnames or []
        required = set(REQUIRED) | {'播放版格式', '平均码率 (kbps)', '采样率 (Hz)'}
        missing = required - set(fields)
        if missing or len(fields) != len(set(fields)):
            raise ValueError(f'入库清单列名缺失或重复 {sorted(missing)}')
        rows = []
        for row in reader:
            if None in row or None in row.values() or not row['歌曲链接'].strip():
                raise ValueError(f'清单第 {reader.line_num} 行列数不符或歌曲链接为空')
            rows.append(row)
        if not rows:
            raise ValueError('QQ 歌单为空')

    plans, problems = [], []
    for path in sorted(inbox.iterdir()):
        if path.name.startswith('.') or path.suffix.lower() not in AUDIO:
            continue
        if path.is_symlink() or not path.is_file():
            problems.append({'文件': path.name, '问题': '符号链接或非常规文件'})
            continue
        try:
            audio = probe(path)
        except (subprocess.SubprocessError, ValueError, OSError) as exc:
            problems.append({'文件': path.name, '问题': f'无法解析：{exc}'})
            continue
        if audio['编码'] not in LOSSY_CODECS:
            problems.append({'文件': path.name, '问题': f"编码 {audio['编码']} 不是有损，不入库"})
            continue
        # 先有再优：低码率有损版本也收，只是码率太高或太低的仍拒绝。
        if not fallback_ok(audio['编码'], audio['实测码率']):
            problems.append({'文件': path.name,
                             '问题': f"实测 {audio['实测码率']} kbps 不在可接受范围（96–400）"})
            continue
        # 用标签定位清单行：歌名 + 主唱都要对上；现场版标签常带 (Live)，按版本线索匹配。
        # 咪咕偶尔在标签里加 [music.migu.cn] 之类的站点后缀，比对前去掉。
        # 标签常把合作者也写进去（周杰伦, 袁咏琳），清单只记主唱，只比第一位。
        # 少数源把「歌名 - 歌手」写反，两种顺序都试一次。
        raw_title = strip_site_tags(audio['标签曲名'])
        raw_artist = strip_site_tags(audio['标签歌手'])
        name, artist = raw_title, primary_artist(raw_artist)
        hits = match_rows(rows, name, artist, audio['标签专辑'])
        if not hits:
            # 少数源把歌名和歌手整体写反（如 title=陈奕迅 artist=最佳损友）。
            hits = match_rows(rows, raw_artist, primary_artist(raw_title), audio['标签专辑'])
            if hits:
                name, artist = raw_artist, primary_artist(raw_title)
        if not hits and ' - ' in raw_title:
            swapped_title, _, swapped_artist = raw_title.partition(' - ')
            hits = match_rows(rows, swapped_title.strip(),
                              primary_artist(swapped_artist.strip()), audio['标签专辑'])
            if hits:
                name, artist = swapped_title.strip(), primary_artist(swapped_artist.strip())
        if not hits:
            problems.append({'文件': path.name, '问题': f'清单里没有 {artist} - {name}，需人工确认'})
            continue
        row = pick_row(hits, audio)
        if row is None:
            problems.append({'文件': path.name,
                             '问题': f'{artist} - {name} 在清单里有 {len(hits)} 行不同版本，无法判断归属'})
            continue
        tags = {}
        if tag_config is not None:
            try:
                tags = import_tags.propose(path, tag_config)
            except (OSError, ValueError) as exc:
                problems.append({'文件': path.name, '问题': str(exc)})
                continue
        version = version_hint(row['歌名'], row['专辑'])
        plans.append({'文件': path.name, '歌手': row['歌手'], '歌名': row['歌名'],
                      '专辑': row['专辑'], '版本线索': version,
                      '歌曲链接': row['歌曲链接'], '清单序号': int(row['序号'] or 0),
                      '编码': audio['编码'], '实测码率': audio['实测码率'],
                      '采样率': audio['采样率'], '时长秒': audio['时长秒'],
                      '清单行数': len(hits), '_row': row, '_audio': audio,
                      '_ext': path.suffix.lower(), **tags})

    # 曲序按同一专辑内的清单顺序排，并续接库里已有文件的最大编号，避免编号重复。
    order = defaultdict(list)
    for plan in plans:
        order[(plan['歌手'], plan['专辑'])].append(plan)
    for (artist, album), group in order.items():
        group.sort(key=lambda p: (p['清单序号'], p['歌名']))
        start = existing_max_track(root, artist, album)
        for offset, plan in enumerate(group, 1):
            plan['目标路径'] = library_path(plan['_row'], plan['_audio'], plan['_ext'],
                                          plan['版本线索'], start + offset)
    # 同一链接只能对应一个文件；多个文件争同一链接时报出来，不静默覆盖。
    final, seen, links = [], set(), {}
    for plan in plans:
        if plan['目标路径'] in seen:
            problems.append({'文件': plan['文件'],
                             '问题': f"与同批文件目标路径相同：{plan['目标路径']}"})
            continue
        link = plan['歌曲链接']
        if link in links:
            problems.append({'文件': plan['文件'],
                             '问题': f"与 {links[link]} 争同一个歌曲链接 {link}，需人工确认"})
            continue
        seen.add(plan['目标路径'])
        links[link] = plan['文件']
        final.append({k: v for k, v in plan.items() if not k.startswith('_')})
    return final, problems, rows, catalog[0]


def write_plan(folder, plans, problems):
    folder.mkdir(mode=0o700, parents=True, exist_ok=True)
    if plans:
        with (folder / '入库方案.csv').open('x', encoding='utf-8-sig', newline='') as f:
            writer = csv.DictWriter(f, fieldnames=list(plans[0]))
            writer.writeheader()
            writer.writerows(plans)
    if problems:
        with (folder / '入库问题.csv').open('x', encoding='utf-8-sig', newline='') as f:
            writer = csv.DictWriter(f, fieldnames=list(problems[0]))
            writer.writeheader()
            writer.writerows(problems)


def apply(root, plans, rows, catalog_path):
    """移动文件、回填清单、更新引用了这些路径的 M3U8。返回摘要。"""
    root = Path(root)
    # 所有待写文件先在 Inbox 内单独验证，避免 Primuse 读到未打完标签的文件。
    inbox = root / 'Inbox'
    if inbox.is_symlink() or (root / 'Library').is_symlink():
        raise ValueError('入库目录不能是符号链接')
    moved = {}
    destinations = set()
    for plan in plans:
        source = inbox / plan['文件']
        target = root / plan['目标路径']
        if source.parent != inbox or source.is_symlink() or not source.is_file():
            raise ValueError(f'入库来源无效：{source.name}')
        if not target.resolve().is_relative_to((root / 'Library').resolve()):
            raise ValueError('目标不在播放库内')
        if target in destinations or os.path.lexists(target):
            raise ValueError(f'目标已存在，停止：{plan["目标路径"]}')
        destinations.add(target)
        lyric = source.with_suffix('.lrc')
        if lyric.is_symlink() or (lyric.exists() and os.path.lexists(target.with_suffix('.lrc'))):
            raise ValueError(f'歌词路径冲突：{lyric.name}')
    with tempfile.TemporaryDirectory(dir=inbox, prefix='.tag-') as folder:
        staged = {}
        for item in plans:
            if '标签操作' in item:
                src = inbox / item['文件']
                staged[src] = import_tags.stage(src, Path(folder), item)
        for item in plans:
            source = inbox / item['文件']
            target = root / item['目标路径']
            if source.is_symlink() or (source in staged and import_tags.digest(source) != item['源文件SHA256']):
                raise ValueError(f'{source.name} 已变化，请重新核对')
            if os.path.lexists(target):
                raise ValueError(f'目标已存在，停止：{target.name}')
            target.parent.mkdir(parents=True, exist_ok=True)
            if staged.get(source):
                os.replace(staged[source], source)
            shutil.move(str(source), str(target))
            lyric = source.with_suffix('.lrc')
            if lyric.exists():
                shutil.move(str(lyric), str(target.with_suffix('.lrc')))
            moved[item['歌曲链接']] = item

    # 回填清单：同一链接的所有行一起更新。
    fields = list(rows[0]) if rows else []
    for row in rows:
        plan = moved.get(row['歌曲链接'].strip())
        if not plan:
            continue
        row['入库状态'] = '已有'
        row['播放版格式'] = plan['编码']
        row['平均码率 (kbps)'] = f"{plan['实测码率']:g}"
        row['采样率 (Hz)'] = str(plan['采样率'])
        row['播放文件相对路径'] = plan['目标路径']
        note = row.get('版本说明') or ''
        tag = f"本地 {plan['编码']} {plan['实测码率']:g} kbps"
        row['版本说明'] = f'{note}；{tag}' if note else tag
    tmp = catalog_path.with_suffix('.csv.tmp')
    with tmp.open('w', encoding='utf-8-sig', newline='') as f:
        writer = csv.DictWriter(f, fieldnames=fields)
        writer.writeheader()
        writer.writerows(rows)
    os.replace(tmp, catalog_path)

    # 只更新已经存在的歌单文件，不新建。
    touched = []
    for m3u in sorted((root / 'Playlists').glob('*.m3u8')):
        text = m3u.read_text(encoding='utf-8')
        changed = False
        for plan in plans:
            old = f'../Inbox/{plan["文件"]}'
            if old in text:
                text = text.replace(old, f"../{plan['目标路径']}")
                changed = True
        if changed:
            m3u.write_text(text, encoding='utf-8')
            touched.append(m3u.name)
    return {'入库数': len(moved), '更新歌单': touched}
