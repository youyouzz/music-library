"""按清单核对并下载有损音频，优先 256–340 kbps，只落 Inbox/，不改曲库和歌单。

各音源默认会优先抓 FLAC，体积几十到上百 MB。这里在创建客户端前改写音质参数，
让咪咕只要 HQ、网易云只要 exhigh、酷我要 320k mp3，并关掉会返回无损的第三方解析。
下载后再用 ffprobe 复核，按 fallback_ok 判断是否接收。
"""
import copy
import json
import os
import re
import shutil
import subprocess
import tempfile
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from .quality import (album_key, artist_alias_names, bad_candidate, consensus_seconds, duration_ok,
                      estimated_kbps, ext_allowed, fallback_ok, hint_list, match_text,
                      prefilter_ok, quality_ok, rank_key, search_title, studio_substitute,
                      title_key, title_matches, track_aliases, track_matches, traditional,
                      version_conflict)

if __package__ and '.' in __package__:
    from ..matching.catalog import version_hint
else:
    from matching.catalog import version_hint

# 音源名 -> 排序优先级。客户端类在首次联网时才导入，离线测试不加载 musicdl。
SOURCES = {
    'MiguMusicClient': 1,
    'NeteaseMusicClient': 2,
    'KuwoMusicClient': 3,
    'QQMusicClient': 4,
    'KugouMusicClient': 5,
}
# 默认仍只查四个常用源；酷狗等备用源需要 --sources 明确指定。
DEFAULT_SOURCES = ('MiguMusicClient', 'NeteaseMusicClient', 'KuwoMusicClient', 'QQMusicClient')
CODECS = {'mp3', 'aac', 'vorbis', 'opus'}
# 每源搜索条数。咪咕会先列出同专辑其他曲目，条数太少会把目标曲挤掉。
DEFAULT_SIZE = 10
# 首选源实测超标时最多再试几个候选。
MAX_ATTEMPTS = 4
UNSAFE = re.compile(r'[/\\:*?"<>|\x00-\x1f]')
_patched = False


def _empty_song(source):
    from musicdl.modules.utils import SongInfo
    return SongInfo(source=source)


def apply_quality_patches():
    """全局改写 musicdl 的取源策略。重复调用无副作用。"""
    global _patched
    if _patched:
        return
    import musicdl.modules.sources.kuwo as kuwo_module
    import musicdl.modules.sources.netease as netease_module
    from musicdl.modules.sources.kuwo import KuwoMusicClient
    from musicdl.modules.sources.migu import MiguMusicClient
    from musicdl.modules.sources.netease import NeteaseMusicClient
    from musicdl.modules.sources.qq import QQMusicClient
    from musicdl.modules.utils.qqutils import EncryptedSongFileType, SongFileType

    # 酷我官方接口支持 br 参数，直接要 320k mp3，避免回落到 flac。
    kuwo_module.KuwoMusicClient.MUSIC_QUALITIES = [(320, 'mp3&br=320kmp3')]
    # 网易云只请求 exhigh(320)，它排在 hires/lossless 之后，必须收窄。
    netease_module.MUSIC_QUALITIES[:] = ['exhigh']
    # QQ 官方接口按 SORTED_QUALITIES 顺序取，只留 320k mp3。
    SongFileType.SORTED_QUALITIES.value[:] = [("M800", ".mp3")]
    EncryptedSongFileType.SORTED_QUALITIES.value[:] = []

    # 这些第三方解析只回无损，直接停用。
    for client in (KuwoMusicClient, NeteaseMusicClient, QQMusicClient):
        client._parsewiththirdpartapis = lambda self, search_result=None, request_overrides=None: _empty_song(self.source)

    # 咪咕按码率降序试格式，只保留 HQ（320k mp3）。
    original = MiguMusicClient._parsewithofficialapiv1

    def migu_hq_only(self, search_result=None, **kwargs):
        if isinstance(search_result, dict):
            search_result = dict(search_result)
            for key in ('rateFormats', 'newRateFormats', 'audioFormats'):
                if search_result.get(key):
                    search_result[key] = [f for f in search_result[key]
                                          if isinstance(f, dict) and str(f.get('formatType')) == 'HQ']
        return original(self, search_result=search_result, **kwargs)

    MiguMusicClient._parsewithofficialapiv1 = migu_hq_only
    _patched = True


def build_clients(work_dir, sources=None, size=DEFAULT_SIZE):
    apply_quality_patches()
    from musicdl.modules.sources.kugou import KugouMusicClient
    from musicdl.modules.sources.kuwo import KuwoMusicClient
    from musicdl.modules.sources.migu import MiguMusicClient
    from musicdl.modules.sources.netease import NeteaseMusicClient
    from musicdl.modules.sources.qq import QQMusicClient
    classes = {'MiguMusicClient': MiguMusicClient, 'NeteaseMusicClient': NeteaseMusicClient,
               'KuwoMusicClient': KuwoMusicClient, 'QQMusicClient': QQMusicClient,
               'KugouMusicClient': KugouMusicClient}
    clients = {}
    for name in (sources or DEFAULT_SOURCES):
        if name not in classes:
            raise ValueError(f'不认识的音源 {name}')
        clients[name] = (classes[name](work_dir=str(work_dir), search_size_per_source=size,
                                       disable_print=True, max_retries=1), SOURCES[name])
    return clients


def candidate_row(source, priority, item, target):
    seconds = float(item.duration_s or 0) or None
    kbps = estimated_kbps(item.file_size_bytes, seconds)
    matched = track_matches(target.get('歌手') or '', target.get('歌名') or '',
                            item.singers or '', item.song_name or '')
    return {'音源': source, '优先级': priority, '曲名': item.song_name or '',
            '歌手': item.singers or '', '专辑': item.album or '',
            '编码': str(item.ext or '').lower().lstrip('.'),
            '预估码率': kbps, '时长秒': round(seconds, 1) if seconds else None,
            '大小字节': item.file_size_bytes, '标识': item.identifier,
            '曲名匹配': matched, '歌手匹配': matched,
            '版本冲突': '', '_item': item}


def search_keywords(target):
    """首选搜索词：清单写法和已有的艺人异名，各配原曲名和去掉首尾修饰的曲名。"""
    artist, title = target.get('歌手') or '', target.get('歌名') or ''
    titles = [title]
    cleaned = search_title(title)
    if cleaned and cleaned != title:
        titles.append(cleaned)
    words = []

    def add(word):
        word = ' '.join(str(word).split())
        if word and match_text(word) not in {match_text(w) for w in words}:
            words.append(word)

    for name in [artist] + artist_alias_names(artist):
        for text in titles:
            add(f'{name} {text}')
    for alias_artist, alias_title in track_aliases(artist, title):
        add(f'{alias_artist} {alias_title}')
        add(f'{alias_title} {alias_artist}')
    return words


def fallback_keywords(target, primary=()):
    """没有候选对得上时再试：只搜曲名、简转繁写法。"""
    artist, title = target.get('歌手') or '', target.get('歌名') or ''
    seen = {match_text(w) for w in primary}
    words = []

    def add(word):
        word = ' '.join(str(word).split())
        key = match_text(word)
        if word and key not in seen:
            seen.add(key)
            words.append(word)

    cleaned = search_title(title)
    for text in (cleaned, title):
        if not text:
            continue
        add(text)
        converted = traditional(text)
        if converted and converted != text:
            add(converted)
    converted_artist = traditional(artist)
    if converted_artist and converted_artist != artist:
        for text in (cleaned, title):
            if text:
                add(f'{converted_artist} {text}')
    return words


def _search_words(clients, words, target):
    def run(pair):
        name, (client, priority) = pair
        rows, seen = [], set()
        for word in words:
            try:
                items = client.search(keyword=word) or []
            except Exception:
                continue
            for item in items:
                ident = str(item.identifier or f'{item.song_name}|{item.singers}|{item.album}')
                if ident in seen:
                    continue
                seen.add(ident)
                rows.append(candidate_row(name, priority, item, target))
        return rows

    with ThreadPoolExecutor(max_workers=max(1, len(clients))) as pool:
        return [row for batch in pool.map(run, clients.items()) for row in batch]


def search_target(clients, target, keyword=None):
    """并发搜索各源，返回该曲目的候选列表（含被筛掉的，便于报告）。"""
    if keyword is not None:
        rows = _search_words(clients, [keyword], target)
    else:
        primary = search_keywords(target)
        rows = _search_words(clients, primary, target)
        if not any(r['曲名匹配'] and r['歌手匹配'] for r in rows):
            extra = fallback_keywords(target, primary)
            if extra:
                known = {(r['音源'], str(r['标识'])) for r in rows}
                for row in _search_words(clients, extra, target):
                    key = (row['音源'], str(row['标识']))
                    if key not in known:
                        known.add(key)
                        rows.append(row)
    for row in rows:
        row['版本冲突'] = version_conflict(target.get('版本线索') or [], _hints(row))
        # 清单要现场版而候选是录音室版时标记，排序时排在真现场版之后。
        row['替代正式版'] = int(studio_substitute(target.get('版本线索') or [], _hints(row)))
    return rows


def _hints(row):
    return hint_list(version_hint(row['曲名'], row['专辑']))


def select(rows, target):
    """按清单挑一个候选。返回 (候选或 None, 说明)。"""
    attempts, reason = select_all(rows, target)
    return (attempts[0] if attempts else None), reason


def select_all(rows, target, limit=4):
    """返回按优先级排好的全部合格候选，供下载失败或实测超标时依次尝试。

    专辑与清单完全一致时直接采信：同一场演唱会会有多首现场曲目，
    不同场次之间时长差异很大，用中位数过滤反而会误杀正确场次。
    专辑对上的候选也以专辑标注的版本为准（如翻唱系列里的 Live 标注）。
    """
    matched = [r for r in rows if r['曲名匹配'] and r['歌手匹配']]
    if not matched:
        return [], '没有曲名和歌手都对得上的候选'
    target_album = target.get('专辑') or ''
    target_title = target.get('歌名') or ''
    artist = target.get('歌手') or ''
    context = f"{target.get('歌单及序号') or ''} {target_title}"

    def bad(row):
        return bad_candidate(row['曲名'], row.get('专辑') or '', target_album, artist, context)

    # 清单专辑与候选专辑完全一致时优先，且不再用标题里的 Live 等标记判冲突。
    album_all = [r for r in matched
                 if target_album and album_key(r.get('专辑') or '') == album_key(target_album)]
    if album_all:
        album_clean = [r for r in album_all if not bad(r)]
        album_usable = [r for r in album_clean if prefilter_ok(r['编码'], r['预估码率'])]
        if album_usable:
            album_usable.sort(key=lambda r: rank_key(r, target_album, target_title))
            exact_ids = {id(r) for r in album_usable}
            others = [r for r in matched
                      if id(r) not in exact_ids and not r['版本冲突'] and not bad(r)
                      and prefilter_ok(r['编码'], r['预估码率'])]
            consensus = consensus_seconds(others)
            others = [r for r in others if duration_ok(r['时长秒'], consensus)]
            others.sort(key=lambda r: rank_key(r, target_album, target_title))
            return ((album_usable + others)[:limit],
                    f'共 {len(album_usable)} 个专辑完全一致的候选')
        album_relaxed = [r for r in album_clean if fallback_ok(r['编码'], r['预估码率'])]
        if album_relaxed:
            album_relaxed.sort(key=lambda r: (-(r['预估码率'] or 0), r['优先级']))
            return (album_relaxed[:limit],
                    f'专辑一致，无 256–340 kbps 候选，改用低码率版本（约 {album_relaxed[0]["预估码率"]} kbps）')

    exact = [r for r in matched if not r['版本冲突']]
    if not exact:
        return [], '没有曲名和歌手都对得上的候选'
    # 片段、伴奏、DJ、Remix 等一律不要；清单本身要这些版本时另论。
    clean = [r for r in exact if not bad(r)]
    if not clean:
        marks = {bad(r) for r in exact if bad(r)}
        return [], f"候选都是片段或改编版（{ '、'.join(sorted(marks)) }），不下载"
    usable = [r for r in clean if prefilter_ok(r['编码'], r['预估码率'])]
    consensus = consensus_seconds(usable)
    allowed = [r for r in usable if duration_ok(r['时长秒'], consensus)]
    if allowed:
        allowed.sort(key=lambda r: rank_key(r, target_album, target_title))
        return allowed[:limit], f'共 {len(clean)} 个精确候选，其中 {len(allowed)} 个符合码率'
    # 首选区间没候选：先有再优，放宽到低码率有损版本。
    relaxed = [r for r in clean if fallback_ok(r['编码'], r['预估码率'])
               and duration_ok(r['时长秒'], consensus)]
    if relaxed:
        relaxed.sort(key=lambda r: (-(r['预估码率'] or 0), r['优先级']))
        return relaxed[:limit], f'无 256–340 kbps 候选，改用低码率版本（约 {relaxed[0]["预估码率"]} kbps）'
    lossless = [r for r in clean if not ext_allowed(r['编码'])]
    if lossless and len(lossless) == len(clean):
        return [], '只有无损候选，按不抓无损的要求跳过'
    if consensus and any(not duration_ok(r['时长秒'], consensus) for r in usable):
        return [], f'候选时长与同一录音的 {consensus:.0f} 秒不一致，可能剪辑或错歌'
    return [], '候选码率都不在可接受范围内'


def verify_audio(path):
    """只解码音频流，内嵌封面损坏不影响判断。

    不用 -xerror：酷我等源文件末尾常有坏帧，严格模式会整首判失败，
    但解码出的样本数与时长完全对得上。改为比对样本总量，能发现真正截断的文件。
    """
    probe = json.loads(subprocess.run(
        ['ffprobe', '-v', 'error', '-select_streams', 'a:0', '-show_entries',
         'stream=codec_name,sample_rate,channels,duration,bit_rate:format=duration', '-of', 'json', str(path)],
        capture_output=True, text=True, timeout=60, check=True).stdout)
    if not probe.get('streams'):
        raise ValueError('没有音轨')
    stream = probe['streams'][0]
    seconds = float(probe.get('format', {}).get('duration') or stream.get('duration') or 0)
    if seconds <= 0:
        raise ValueError('时长无效')
    rate, channels = int(stream['sample_rate']), int(stream['channels'])
    decoded = subprocess.run(['ffmpeg', '-nostdin', '-v', 'quiet', '-i', str(path),
                              '-map', '0:a:0', '-f', 's32le', '-'],
                             capture_output=True, timeout=300, check=True).stdout
    expected = seconds * rate * channels * 4
    if not decoded or abs(len(decoded) - expected) / expected > 0.01:
        raise ValueError(f'解码样本数 {len(decoded)} 与时长推算的 {int(expected)} 相差过大，文件可能不完整')
    size = Path(path).stat().st_size
    # 实测码率只算音频流：网易云等源会内嵌几 MB 的封面 PNG，按文件总大小算会虚高。
    measured = size * 8 / seconds / 1000
    try:
        audio_kbps = float(stream.get('bit_rate') or 0) / 1000
    except (TypeError, ValueError):
        audio_kbps = 0
    if audio_kbps > 0:
        measured = audio_kbps
    return {'编码': stream['codec_name'], '采样率': rate, '声道': channels,
            '时长秒': round(seconds, 3), '大小字节': size,
            '实测码率': round(measured, 1)}


# 流行歌曲极少短于 60 秒；低于这个值基本是试听片段或截断。
MIN_FULL_SECONDS = 60


def too_short(seconds):
    return bool(seconds) and seconds < MIN_FULL_SECONDS


def safe_name(text, limit=120):
    return UNSAFE.sub('_', str(text)).strip().strip('.').strip()[:limit] or '未命名'


def reserve_name(inbox, base, suffix):
    """用 O_EXCL 抢占文件名，多个进程同时补歌时不会互相覆盖。"""
    index = 1
    while True:
        name = f'{base}{suffix}' if index == 1 else f'{base} ({index}){suffix}'
        target = inbox / name
        try:
            handle = os.open(target, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
        except FileExistsError:
            index += 1
            continue
        os.close(handle)
        return target


def stage(source_path, inbox, artist, title):
    """把下载结果和同名歌词移入 Inbox，不覆盖已有文件。"""
    inbox.mkdir(mode=0o700, parents=True, exist_ok=True)
    source_path = Path(source_path)
    base = safe_name(f'{artist} - {title}')
    target = reserve_name(inbox, base, source_path.suffix.lower())
    shutil.move(str(source_path), str(target))
    lyric = source_path.with_suffix('.lrc')
    if lyric.exists():
        shutil.move(str(lyric), str(target.with_suffix('.lrc')))
    return target


def already_in_inbox(inbox, artist, title, seconds):
    """Inbox 里已有同一录音时返回路径，避免中断重跑时重复下载。

    判据是歌名歌手一致、时长相差不到 1 秒，避免把同名的现场版当重复。
    """
    if not inbox.is_dir():
        return None
    base = safe_name(f'{artist} - {title}')
    pattern = re.compile(rf'^{re.escape(base)}(?: \((\d+)\))?\.(?:mp3|m4a|aac|ogg|opus)$', re.I)
    for path in sorted(inbox.iterdir()):
        if not pattern.match(path.name):
            continue
        try:
            probe = json.loads(subprocess.run(
                ['ffprobe', '-v', 'error', '-show_entries', 'format=duration',
                 '-of', 'json', str(path)], capture_output=True, text=True, timeout=30,
                check=True).stdout)
            existing = float(probe.get('format', {}).get('duration') or 0)
        except (subprocess.SubprocessError, ValueError, OSError):
            continue
        if existing and abs(existing - seconds) < 1.0:
            return path
    return None


def fetch_one(clients, target, inbox, work_root, dry_run=False):
    """搜索、挑选、（可选）下载并复核一首。

    首选源实测超标（如网易云标称 320 实际 370 kbps）时自动换下一个候选，
    最多试 MAX_ATTEMPTS 个，避免整首放弃。
    """
    row = {'歌手': target['歌手'], '歌名': target['歌名'], '专辑': target.get('专辑', ''),
           '版本线索': target.get('版本线索') or '未标注', '歌曲链接': target.get('歌曲链接', '')}
    candidates = search_target(clients, target)
    row['候选数'] = len(candidates)
    row['候选摘要'] = ' | '.join(
        f"{c['音源'].replace('MusicClient','')}:{c['曲名']}/{c['编码']}/{c['预估码率']}kbps"
        for c in candidates if c['曲名匹配'] and c['歌手匹配'])
    attempts, reason = select_all(candidates, target)
    row['筛选说明'] = reason
    if not attempts:
        row.update(状态='无合格候选', 来源='', 路径='', 实测码率=None, 时长秒=None)
        return row
    existing = already_in_inbox(inbox, target['歌手'], target['歌名'],
                                attempts[0]['时长秒'] or 0)
    if existing:
        row.update(状态='Inbox 已有同一录音，未重复下载', 路径=str(existing),
                   实测码率=None, 时长秒=attempts[0]['时长秒'])
        return row
    if dry_run:
        row.update(状态='仅筛选未下载', 路径='', 实测码率=None, 时长秒=None,
                   来源=attempts[0]['音源'], 候选专辑=attempts[0]['专辑'],
                   预估码率=attempts[0]['预估码率'])
        return row

    rejected = []
    for attempt in attempts[:MAX_ATTEMPTS]:
        row.update(来源=attempt['音源'], 候选专辑=attempt['专辑'], 预估码率=attempt['预估码率'])
        status, audio, path = download_candidate(clients, attempt, work_root)
        if status == 'ok':
            row.update({k: audio[k] for k in ('编码', '采样率', '声道', '时长秒', '实测码率', '大小字节')})
            staged = stage(path, inbox, target['歌手'], target['歌名'])
            shutil.rmtree(path.parent, ignore_errors=True)
            row.update(状态='已入 Inbox', 路径=str(staged))
            if rejected:
                row['筛选说明'] += '；' + '，'.join(rejected)
            return row
        if status == 'bad':
            # 实测超标：记下并换下一个候选，不留文件。
            rejected.append(f"{attempt['音源'].replace('MusicClient','')} 实测 {audio['实测码率']} kbps 已弃用")
            continue
        if status == 'short':
            rejected.append(f"{attempt['音源'].replace('MusicClient','')} 实测仅 {audio['时长秒']:.0f} 秒，疑为片段")
            continue
        row.update(状态=status, 路径='', 实测码率=None, 时长秒=None)
        return row
    row.update(状态='所有候选实测都不合格', 路径='', 实测码率=None, 时长秒=None,
               筛选说明=row['筛选说明'] + '；' + '，'.join(rejected))
    return row


def download_candidate(clients, attempt, work_root):
    """下载一个候选到临时目录并校验。返回 (状态, 音频信息, 路径)。"""
    client = clients[attempt['音源']][0]
    scratch = Path(tempfile.mkdtemp(dir=work_root, prefix='item-'))
    item = copy.deepcopy(attempt['_item'])
    item.work_dir = str(scratch)
    item._save_path = None
    try:
        saved = client.download([item], num_threadings=1)
    except Exception as exc:
        shutil.rmtree(scratch, ignore_errors=True)
        return f'下载出错：{exc}', None, None
    path = Path(getattr(saved[0], 'save_path', '')) if saved else None
    if not path or not path.exists():
        shutil.rmtree(scratch, ignore_errors=True)
        return '下载失败', None, None
    try:
        audio = verify_audio(path)
    except (subprocess.SubprocessError, ValueError, OSError) as exc:
        shutil.rmtree(scratch, ignore_errors=True)
        return f'校验失败：{exc}', None, None
    if audio['编码'] not in CODECS or not fallback_ok(audio['编码'], audio['实测码率']):
        shutil.rmtree(scratch, ignore_errors=True)
        return 'bad', audio, None
    # 下载后仍要拦一次：元数据时长可能不准，实测才发现是片段。
    if too_short(audio['时长秒']):
        shutil.rmtree(scratch, ignore_errors=True)
        return 'short', audio, None
    return 'ok', audio, path


def run(targets, root, dry_run=False, sources=None, size=DEFAULT_SIZE):
    """同一录音只下载一次：先按歌名、歌手、专辑和版本合并，再逐组处理。"""
    inbox = Path(root) / 'Inbox'
    rows = []
    work_root = Path(tempfile.mkdtemp(prefix='musicdl-'))
    try:
        clients = build_clients(work_root, sources, size)
        for group in group_targets(targets):
            primary = group[0]
            row = fetch_one(clients, primary, inbox, work_root, dry_run)
            row['同录音其他链接'] = ' | '.join(t['歌曲链接'] for t in group[1:])
            rows.append(row)
    finally:
        shutil.rmtree(work_root, ignore_errors=True)
    return rows


def group_targets(targets):
    """清单里同一录音可能有多行（不同专辑标注或空专辑），合并成一组只下一次。

    分组只看歌手、曲名和版本线索，不看专辑：同一首歌在不同合集里仍是同一录音。
    """
    groups, index = [], {}
    for target in targets:
        key = (match_text(target['歌手']), title_key(target['歌名']),
               tuple(sorted(hint_list(target.get('版本线索')))))
        if key in index:
            groups[index[key]].append(target)
            continue
        index[key] = len(groups)
        groups.append([target])
    return groups
