"""按歌曲链接合并需求，只有人工确认的有效播放路径计入已有。"""
import csv
import re
import unicodedata
from collections import defaultdict
from pathlib import Path

REQUIRED = ('歌单', '序号', '歌名', '歌手', '专辑', '歌曲链接', '入库状态', '播放文件相对路径', '版本说明')
VERSIONS = {
    '现场': (r'\blive(?:\s*(?:$|[)\]】!]|版)|\s+(?:in|at|tour|lounge|concert)\b)'
            r'|现场|現場|ライブ|\bconcert\b|\bduo\b|\btour\b'
            r'|梦想的声音|明日之子|我是歌手|我是唱作人|乐队的夏天|草莓星球来的人|蒙面歌王'
            r'|中国新歌声|梦响新歌声|歌手\s*第|歌手第[一二三四五六七八九十\d]+季'
            r'|理性与感性.*音乐会|슈퍼밴드'),
    '翻唱': r'翻唱|\bcover\b',
    '指弹': r'指弹|指彈|\bfingerstyle\b',
    '改编': r'改编|改編|钢琴版|\bacoustic\b|\bremix\b',
    '伴奏': r'伴奏|\binstrumental\b',
    '重制': r'重制|\bremaster(?:ed)?\b',
    '原版': r'原版|原唱|\boriginal (?:mix|version)\b',
}


def version_hint(title, album):
    title, album = normalized(title), normalized(album)
    hints = [v for v, pattern in VERSIONS.items() if re.search(pattern, title) or re.search(pattern, album)]
    # “演唱会”可能只是歌名的一部分，“Live”也可能是英语动词。
    if '现场' not in hints and re.search(r'演唱[会會]', album):
        hints.insert(0, '现场')
    return '、'.join(hints) or '未标注'


DIFFERENT = re.compile(r'不同录音|不同版本|不是同一录音|非同一录音|已排除|确认不匹配')


def normalized(s):
    return ' '.join(unicodedata.normalize('NFKC', s).casefold().split())


def path_key(path):
    return unicodedata.normalize('NFC', path)


def artist_key(s):
    return normalized(s).replace('伍々慧', '伍伍慧')


def title_key(s):
    # 只用于找候选，原名、人工显示名和版本说明全部保留。
    return re.sub(r'\s*[（(【\[].+?[）)】\]]\s*$', '', normalized(s)).strip()


def load_targets(path):
    groups = defaultdict(list)
    with path.open('r', encoding='utf-8-sig', newline='') as f:
        reader = csv.DictReader(f, strict=True)
        fields = reader.fieldnames or []
        missing = set(REQUIRED) - set(fields)
        if missing or len(fields) != len(set(fields)):
            raise ValueError(f'清单列名缺失或重复 {sorted(missing)}')
        for row in reader:
            if None in row or None in row.values():
                raise ValueError(f'清单第 {reader.line_num} 行列数不符')
            link = row['歌曲链接'].strip()
            # 缺链接时独立保留，不把所有空值当同一首。
            groups[link or reader.line_num].append(row)
    if not groups:
        raise ValueError('QQ 歌单为空')
    return groups


def candidate_index(files):
    by_name = defaultdict(set)
    by_path = {}
    for f in files:
        if f['类型'] != '音频' or not f.get('PCM_SHA256'):
            continue
        path = f['路径']
        by_path[path_key(path)] = f
        titles = {f.get('歌名', ''), re.sub(r'^\d{1,3}(?:\s*-\s*|\s+)', '', Path(path).stem)}
        artists = {f.get('歌手', ''), Path(path).parts[1]}
        for artist in artists:
            for title in titles:
                if artist_key(artist) and title_key(title):
                    by_name[artist_key(artist), title_key(title)].add(path)
    return by_path, by_name


def excluded_paths(paths, note, valid):
    """排除已明确否定的版本和同位置、同时长的归档对应件。"""
    note = path_key(note)
    skipped = {p for p in paths if path_key(p) in note}
    for path in paths:
        if not path.startswith('Archive/'):
            continue
        twin = 'Library/' + path.split('/', 1)[1]
        archived, played = valid[path_key(path)], valid.get(path_key(twin))
        if (path_key(twin) in note and played and
                abs(archived['时长秒'] - played['时长秒']) < 0.5):
            skipped.add(path)
    return skipped


def reconcile(groups, files, incomplete=False):
    valid, index = candidate_index(files)
    output = []
    for key, entries in groups.items():
        item = entries[0]
        name, artist = item['歌名'], item['歌手']
        saved = item['播放文件相对路径']
        note = ' | '.join(dict.fromkeys(r['版本说明'] for r in entries if r['版本说明']))
        old = item['入库状态']
        target = valid.get(path_key(saved))
        paths = sorted(index.get((artist_key(artist), title_key(name)), set()))
        if DIFFERENT.search(note):
            paths = sorted(set(paths) - excluded_paths(paths, note, valid))
        status, reason = '待核版', ''
        if not isinstance(key, str) or not name.strip() or not artist.strip():
            reason = '缺歌曲链接、歌名或歌手'
        elif old == '不收录':
            # 用户明确不要的曲目，不再核对也不补下载。
            status, reason = '不收录', '用户明确不收录'
            paths = []
        elif any(len({r[k] for r in entries}) > 1 for k in ('入库状态','播放文件相对路径','歌名','歌手','专辑')):
            reason = '同一链接的记录冲突'
        elif old == '已有' and target and target['区域'] == 'Library':
            status, reason = '已有', '已确认的播放文件可解码'
            paths = []
        elif saved or old != '缺失':
            reason = '已有路径失效或非播放文件' if old == '已有' else '保留原记录待核对'
        elif paths:
            reason = '同歌手同曲名，录音待核对'
            if all(p.startswith('Archive/') for p in paths):
                reason = '仅发现归档候选，未计入播放库'
            elif version_hint(name, item['专辑']) != '未标注' or any(version_hint(p, '') != '未标注' for p in paths):
                reason = '涉及现场、改编或其他版本，需逐版核对'
        elif incomplete:
            reason = '扫描不完整，不能确认缺失'
        else:
            status, reason = '缺失', '人工排除过其他录音' if DIFFERENT.search(note) else '未发现匹配的本地播放文件'
        output.append({'核对状态': status, '歌手': artist, '歌名': name, '专辑': item['专辑'],
                       '版本线索': version_hint(name, item['专辑']), '歌单及序号': ' | '.join(f"{r['歌单']} #{r['序号']}" for r in entries),
                       '清单行数': len(entries), '歌曲链接': item['歌曲链接'], '原入库状态': old,
                       '播放文件相对路径': saved, '版本说明': note, '判定依据': reason,
                       '本地候选': ' | '.join(paths), '来源链接': item.get('来源链接', '')})
    return output
