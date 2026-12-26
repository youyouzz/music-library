"""QQ 歌单路由。来源按优先级排列，保留各来源原序和跨歌单收藏。"""
import json
import re
from collections import defaultdict
from pathlib import Path

if '.' in __package__:
    from ..matching.catalog import artist_key, path_key
else:
    from matching.catalog import artist_key, path_key


def load_rules(root):
    """分组和录音特例留在本机。没有配置时沿用 CSV 中的歌单名。"""
    path = root / 'playlists.local.json'
    if path.is_symlink():
        raise ValueError('歌单配置不能是符号链接')
    if not path.exists():
        return {}
    rules = json.loads(path.read_text(encoding='utf-8-sig'))
    if not isinstance(rules, dict) or set(rules) - {'sources', 'split_instrumental', 'guitar_exceptions'}:
        raise ValueError('歌单配置格式或字段有误')
    sources = rules.get('sources')
    if not isinstance(sources, dict) or not sources or not all(
        isinstance(names, list) and names and all(isinstance(n, str) and n.strip() for n in names)
        for names in sources.values()
    ):
        raise ValueError('sources 应为目标歌单名到非空来源列表的映射')
    split = rules.get('split_instrumental', False)
    if not isinstance(split, bool) or (split and not {'吉他', '轻音乐'} <= sources.keys()):
        raise ValueError('启用 split_instrumental 需要同时配置吉他和轻音乐')
    exceptions = rules.get('guitar_exceptions', [])
    if not isinstance(exceptions, list) or not all(
        isinstance(pair, list) and len(pair) == 2 and all(isinstance(v, str) and v for v in pair)
        for pair in exceptions
    ):
        raise ValueError('guitar_exceptions 应为 [歌手, 歌名] 的列表')
    return rules


def validate_names(names):
    # 名称来自外部 CSV，不能用作子目录或在不区分大小写的磁盘上互相覆盖。
    seen = set()
    for name in names:
        key = path_key(name).casefold()
        if (not name or name.startswith('.') or name != name.strip() or
                re.search(r'[/\\:\x00-\x1f]', name) or key in seen):
            raise ValueError(f'歌单名不安全或重名：{name!r}')
        seen.add(key)


# 只用于拆分纯音乐和识别本地收藏。流行歌单不按专辑名猜乐器。
GUITAR_ARTISTS = {artist_key(name) for name in (
    '岸部真明', '伍伍慧', '押尾光太郎', '小松原俊', '中川砂仁', '松井祐貴',
    '井草聖二', '井草聖二 × 松井祐貴', '古川忠義', '南澤大介', '奏有', '武士桑',
    'Depapepe', '郑成河', '金永所', '朱家明', '曹思义', '赖康康', '王开仲',
    'Trace Bundy', 'Luca Stricagnoli', 'Daniel Padim', 'Simon Dinnigan',
    'Nicolas De Angelas', 'GIN', '押尾コータロー', '中川イサト', '谷本光',
    'John H. Clarke', 'Pierre Bensusan', '宋依凡', '宋依凡(Ivan Song)',
    '潇潇指弹', '杨昊昆', '春畑道哉',
)}


def piano_solo(track):
    # 演奏者也可能发行钢琴独奏版，以明确标注的版本为准。
    title = f"{track.get('歌名', '')} {Path(track['路径']).stem}"
    return bool(re.search(r'\bpiano\s+solo\b|钢琴独奏|鋼琴獨奏|ピアノソロ', title, re.I))


def is_guitar(track):
    path = Path(track['路径'])
    artists = (track.get('歌手', ''), path.parts[1])
    if any(artist_key(a) in GUITAR_ARTISTS for a in artists):
        return True
    text = ' '.join((track.get('歌名', ''), track.get('专辑', ''), path.stem, path.parent.name))
    return bool(re.search(r'吉他|指弹|指彈|guitar|fingerstyle', text, re.I))


def instrumental_playlist(track, exceptions, source=None):
    recording = (artist_key(track.get('歌手', '')), track.get('歌名', '').strip().casefold())
    if recording in exceptions:
        return '吉他'
    if piano_solo(track):
        return '轻音乐'
    if source not in (None, '纯音乐') or is_guitar(track):
        return '吉他'
    return '轻音乐' if source == '纯音乐' else None


def group(rows, audio, rules=None):
    """默认按原歌单生成。配置分组后可合并来源，按需拆分器乐收藏。"""
    rules = rules or {}
    mapping = rules.get('sources')
    if mapping is None:
        mapping = {r['歌单'].strip(): [r['歌单'].strip()] for r in rows}
    validate_names(mapping)
    split = rules.get('split_instrumental', False)
    exceptions = {(artist_key(a), t.strip().casefold()) for a, t in rules.get('guitar_exceptions', [])}
    by_source = defaultdict(list)
    listed = set()
    for row in rows:
        key = path_key(row['播放文件相对路径'])
        listed.add(key)
        if row['入库状态'] == '已有' and key in audio:
            by_source[row['歌单'].strip()].append((int(row['序号']), key))
    for entries in by_source.values():
        entries.sort(key=lambda pair: pair[0])

    result = {}
    for name, sources in mapping.items():
        ordered = {}
        for source in sources:
            for _, key in by_source[source]:
                track = audio[key]
                if split and name in ('吉他', '轻音乐'):
                    if instrumental_playlist(track, exceptions, source) != name:
                        continue
                ordered[key] = track
        result[name] = list(ordered.values())

    if not split:
        return result
    for key in sorted(audio.keys() - listed):
        target = instrumental_playlist(audio[key], exceptions)
        if target:
            result[target].append(audio[key])
    return result
