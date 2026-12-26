"""优先选择 256–340 kbps 有损音频，并判断候选是否与清单是同一录音。

下载层的判断全在这里，保持纯函数，便于离线测试。
"""
import re
import unicodedata

QUALITY_MIN = 256
QUALITY_MAX = 340
# 先有再优：首选区间没候选时，接受更低码率的有损版本，先补齐再谈音质。
FALLBACK_MIN = 96
FALLBACK_MAX = 400
# 预筛放宽，真正的门槛是下载后 ffprobe 实测。元数据里的体积和时长都有误差。
ESTIMATE_MIN = 235
ESTIMATE_MAX = 365
# 只认这几种有损容器；无损一律不下载，避免再出现几十上百 MB 的文件。
LOSSY_EXT = {'mp3', 'm4a', 'aac', 'ogg', 'opus'}
LOSSLESS_EXT = {'flac', 'wav', 'alac', 'ape', 'wv', 'tta', 'dsf', 'dff', 'aif', 'aiff',
                'mflac', 'mgg', 'qmcflac', 'qmc0', 'qmc3', 'qmcogg', 'm4a_lossless'}
# 清单里指向这些版本的曲目，必须拿到对应版本才算命中。
STRICT_CATEGORIES = ('现场', '翻唱', '伴奏')
# 候选标题里出现这些词就说明不是普通录音室版，清单没要求时一律不采用。
# 片段和伴奏最危险：时长过滤对小片段无效，靠这里挡住。
BAD_CANDIDATE = re.compile(
    r'片段|试听|截取|kara|伴奏|伴唱|纯音乐|instrumental'
    r'|dj|慢摇|咚鼓|remix|club\s*mix|混音|混搭|变速|加速|减速|升调|降调|降速|变调'
    r'|\bcover\b|翻唱|翻自|翻彈|翻弹'
    r'|钢琴版|piano\s*ver|吉他版|guitar\s*ver|指弹|指彈|fingerstyle|器乐|インスト'
    r'|架子鼓|鼓版|弹鼓|8d|3d环绕|环绕|黑胶版|无和声|伴读|朗读'
    r'|meme|恶搞|搞笑|网友自制|饭制|粉丝|自制|扒带|扒帶'
    r'|剧场版|劇場版|demo版|副歌|0\.8x|1\.2x',
    re.I)
# 专辑与清单一致时可以放行的改编标记（整张专辑都是这种版本）。
# 其余标记一律视为可疑。
HARD_REJECT = re.compile(
    r'片段|试听|截取|kara|伴奏|伴唱|instrumental'
    r'|dj|慢摇|咚鼓|remix|club\s*mix|混音|混搭'
    r'|变速|加速|减速|升调|降调|降速|变调|架子鼓|弹鼓|8d|3d环绕|环绕|无和声'
    r'|meme|恶搞|搞笑|网友自制|饭制|粉丝|自制|扒带|扒帶|伴读|朗读'
    r'|副歌|0\.8x|1\.2x|加速版|版副歌',
    re.I)
# 专辑名里出现这些词说明是合集/现场，不能用来确认是清单要的原始录音。
COMPILATION_HINT = re.compile(r'精选|精選|合集|合辑|合輯|大全|畅销|暢銷|collection|best|greatest', re.I)
ARTIST_SPLIT = re.compile(r'[,，、/&;；+]|\s+feat\.?\s+|\s+ft\.?\s+')
WHITESPACE = re.compile(r'\s+')
TRAILING_BRACKET = re.compile(r'\s*[（(【\[].+?[）)】\]]\s*$')
TITLE_NOISE_SUFFIX = re.compile(
    r'[-‐–—]?\s*(?:strings?\s*(?:version|ver\.?)|弦乐版|弦樂版)\s*[-‐–—]?$')
# 清单里的中文/别名写法与各音源实际写法不同。仅用于匹配和搜索，不改显示名。
# 键使用 match_text 归一后的写法（小写、简体）。
ARTIST_ALIASES = {
    '滨崎步': ('浜崎あゆみ',),
    '中岛美雪': ('中島みゆき',),
    '南方之星': ('サザンオールスターズ',),
    'sid': ('シド',),
    'lambsey': ('ラムジ',),
    '押尾光太郎': ('押尾コータロー',),
    '伍伍慧': ('伍々慧',),
    'angela aki': ('アンジェラ・アキ',),
    'nicolas de angelas': ('nicolas de angelis',),
    '林韵乔': ('叫我乔宝就好',),
    'mr.': ('mr',),
    '久石让': ('久石譲',),
    '金永所': ('Youngso Kim', '김영소'),
    ('дважды краснознамённый ордена красной звезды академический ансамбль песни и пляски '
     'советской армии им. а. в. александрова'): ('俄罗斯军队模范亚历山德罗夫红旗歌舞团',),
}
# 电台、个人上传或带署名的条目：清单只记上传者和长标题时，对应原曲或指定演奏版本。
TRACK_ALIASES = (
    (('玉香超级甜', '张学友《明日世界终结时》'), (('张学友', '明日世界终结时'),)),
    (('我在网易云追新闻联播', '天之痕(钢琴版)-群星'), (('群星', '天之痕(钢琴版)'),)),
    (('宝藏挖掘机', '《单鱼座》麦浚龙：无暇又辩证，谁人好 谁人差 早心领'), (('麦浚龙', '单鱼座'),)),
    (('演奏曲', '【指弹 吉他】松井祐贵 -《魔女宅急便》插曲 - 临海的街道'),
     (('久石让', '海の見える街'),)),
)
# 这些演奏者的吉他/指弹版本就是清单要的纯音乐版本。
GUITAR_INSTRUMENTALISTS = {
    '伍伍慧', '押尾光太郎', '南澤大介', '松井祐貴', '朱家明', '金永所', '岸部真明',
    '小松原俊', '谷本光', '岡崎倫典', 'depapepe', '王开仲', '任重',
}

_opencc = None
_opencc_checked = False
_s2t = None
_s2t_checked = False


def simplified(text):
    """繁转简，只用于比对。原歌名、标签和文件名始终保留原文。"""
    global _opencc, _opencc_checked
    if not _opencc_checked:
        _opencc_checked = True
        try:
            from opencc import OpenCC
            _opencc = OpenCC('t2s')
        except Exception:
            _opencc = None
    return _opencc.convert(text) if _opencc else text


def traditional(text):
    """简转繁，只在搜索兜底时尝试，不用于显示或入库。"""
    global _s2t, _s2t_checked
    if not _s2t_checked:
        _s2t_checked = True
        try:
            from opencc import OpenCC
            _s2t = OpenCC('s2t')
        except Exception:
            _s2t = None
    return _s2t.convert(text) if _s2t else text


def normalized(text):
    return WHITESPACE.sub(' ', unicodedata.normalize('NFKC', str(text or '')).casefold()).strip()


def match_text(text):
    return normalized(simplified(str(text or '')))


def title_key(text):
    """去掉结尾的括注，只用于找候选，不改显示名。"""
    return TRAILING_BRACKET.sub('', match_text(text)).strip()


def loose_title_key(text):
    """比对用曲名：再去掉 -strings version- 这类版本后缀，不改显示名。"""
    key = title_key(text)
    return TITLE_NOISE_SUFFIX.sub('', key).strip(' -‐–—_')


def title_core(text):
    return re.sub(r'[\W_]+', '', loose_title_key(text))


def search_title(title):
    """搜索用曲名：去掉首尾引号、破折号和省略点，保留正文。"""
    text = str(title or '').strip()
    cleaned = text.strip(" \t.-–—_'\"“”‘’「」『』~〜")
    return cleaned or text


def artist_alias_names(artist):
    """清单歌手的其他写法，用于搜索候选。"""
    key = match_text(artist)
    return [alias for alias in ARTIST_ALIASES.get(key, ())
            if match_text(alias) != key]


def artist_names(artist):
    key = match_text(artist)
    names = {key}
    if key.endswith('.'):
        names.add(key.rstrip('.'))
    names.update(match_text(alias) for alias in ARTIST_ALIASES.get(key, ()))
    return names


def track_aliases(artist, title):
    key = (match_text(artist), title_key(title))
    found = []
    for (alias_artist, alias_title), targets in TRACK_ALIASES:
        if (match_text(alias_artist), title_key(alias_title)) == key:
            found.extend(targets)
    return tuple(found)


def artist_tokens(text):
    return {t.strip() for t in ARTIST_SPLIT.split(match_text(text)) if t.strip()}


def estimated_kbps(size_bytes, seconds):
    if not size_bytes or not seconds or seconds <= 0:
        return None
    return round(size_bytes * 8 / seconds / 1000, 1)


def ext_allowed(ext):
    return str(ext or '').lower().lstrip('.') in LOSSY_EXT


def quality_ok(kbps):
    return kbps is not None and QUALITY_MIN <= kbps <= QUALITY_MAX


def prefilter_ok(ext, kbps):
    """下载前的宽松筛选：排除无损容器和明显不合码率的候选。"""
    return ext_allowed(ext) and kbps is not None and ESTIMATE_MIN <= kbps <= ESTIMATE_MAX


def fallback_ok(ext, kbps):
    """先有再优：首选区间没候选时，接受更低码率的有损版本。"""
    return ext_allowed(ext) and kbps is not None and FALLBACK_MIN <= kbps <= FALLBACK_MAX


def title_matches(target_title, cand_title):
    target, cand = loose_title_key(target_title), loose_title_key(cand_title)
    if target == cand:
        return True
    core_target, core_cand = re.sub(r'[\W_]+', '', target), re.sub(r'[\W_]+', '', cand)
    if core_target and core_target == core_cand:
        return True
    raw = match_text(target_title).strip()
    # 清单标题带 '-…-'、「…」等修饰时，允许它出现在候选更长的正式标题里，
    # 例如 OST 版以「作品名 -曲名-」命名。
    if core_target and len(core_target) >= 2 and raw:
        if raw[0] in "'\"-–—―「『《" or raw[-1] in "'\"-–—―」』》":
            return core_target in core_cand
    return False


def track_matches(target_artist, target_title, cand_artist, cand_title):
    if artist_matches(target_artist, cand_artist) and title_matches(target_title, cand_title):
        return True
    for alias_artist, alias_title in track_aliases(target_artist, target_title):
        if artist_matches(alias_artist, cand_artist) and title_matches(alias_title, cand_title):
            return True
    return False


def primary_artist(text):
    tokens = ARTIST_SPLIT.split(match_text(text))
    return next((t.strip() for t in tokens if t.strip()), '')


def artist_matches(target_artist, cand_singers):
    """清单歌手必须出现在候选演唱者里，且是第一位。

    候选常把合作者一起写上（如 周杰伦&费玉清、周杰伦&袁咏琳），
    清单只记主唱，因此不要求人数一致，但第一位必须相同，
    避免把同名不同人（许美静 vs 陈奕迅 的《倾城》）或群星翻唱当原唱。
    """
    target = [t.strip() for t in ARTIST_SPLIT.split(match_text(target_artist)) if t.strip()]
    cand = [t.strip() for t in ARTIST_SPLIT.split(match_text(cand_singers)) if t.strip()]
    return bool(target) and bool(cand) and cand[0] in artist_names(target[0])


def duration_ok(seconds, consensus, tolerance=None):
    """同一录音跨源时长应基本一致，明显不同多半是剪辑版或错歌。"""
    if not seconds or not consensus:
        return True
    return abs(seconds - consensus) <= (tolerance or max(6.0, consensus * 0.02))


def candidate_seconds(row):
    """候选时长。内部行用「时长秒」，兼容旧字段名 duration_s。"""
    value = row.get('时长秒')
    if value is None:
        value = row.get('duration_s')
    try:
        return float(value) if value else None
    except (TypeError, ValueError):
        return None


def consensus_seconds(candidates):
    values = sorted(v for v in (candidate_seconds(c) for c in candidates) if v and v > 0)
    if not values:
        return None
    middle = len(values) // 2
    return values[middle] if len(values) % 2 else (values[middle - 1] + values[middle]) / 2


def hint_list(value):
    """版本线索可能是 '现场'、'指弹、改编' 这样的字符串，也可能已经是列表。"""
    if isinstance(value, (list, tuple, set)):
        return [str(v).strip() for v in value if str(v).strip()]
    text = str(value or '').strip()
    return [] if text in ('', '未标注') else [h.strip() for h in text.split('、') if h.strip()]


def _soft_copy_allowed(mark, target_artist, target_context):
    """纯音乐、吉他歌单和吉他演奏者的改编版标记可以放行（不影响片段/伴奏等硬拒绝）。"""
    mark_text = match_text(mark)
    soft = ('吉他版', '吉他曲', '指弹', '指彈', 'fingerstyle', '器乐', 'インスト',
            '钢琴版', 'piano ver')
    if not any(term in mark_text for term in soft):
        return False
    context = str(target_context or '')
    context_text = match_text(context)
    if any(term in context_text for term in soft):
        return True
    if '纯音乐' in context or '吉他' in context or '伍伍慧' in context:
        return True
    return match_text(target_artist) in {match_text(name) for name in GUITAR_INSTRUMENTALISTS}


def bad_candidate(title, album='', target_album='', target_artist='', target_context=''):
    """标题带片段、伴奏、DJ、Remix 等标记时返回命中的词。

    专辑与清单一致时放行：整张都是吉他或钢琴改编的专辑（如谷本光的
    《HEAVEN'S GRACE》每首都是 Guitar Ver），标记本身就是目标版本。
    纯音乐/吉他歌单里的吉他、钢琴、指弹版本也是目标本身，同样放行。
    但片段、伴奏、DJ 这类即使专辑一致也不要，它们不是完整原曲。
    """
    text = str(title or '')
    found = BAD_CANDIDATE.search(text)
    if not found:
        return ''
    # 这几类永远不要：不是完整原曲。
    if HARD_REJECT.search(text):
        return found.group(0)
    # 专辑名里也带同样标记时（如专辑就叫「所念皆星河 (Piano Ver)」），说明整张如此。
    if target_album and album:
        target_key = album_key(target_album)
        if target_key and (target_key in album_key(album) or album_key(album) in target_key):
            return ''
    if _soft_copy_allowed(found.group(0), target_artist, target_context):
        return ''
    return found.group(0)


def version_conflict(target_hints, cand_hints):
    """返回冲突原因；没有冲突返回空串。

    「清单要现场版、候选是录音室版」不算硬冲突：用户认为正式版通常比现场版更好，
    所以没有现场版时会改用录音室版。反向（清单要录音室版却给现场版）仍然拒绝。
    """
    target_hints, cand_hints = set(hint_list(target_hints)), set(hint_list(cand_hints))
    for category in STRICT_CATEGORIES:
        if category in cand_hints and category not in target_hints:
            return f'候选是{category}版，清单未要求'
        if category in target_hints and category not in cand_hints:
            # 现场版可以退而用录音室版；翻唱和伴奏不能顶替。
            if category == '现场':
                continue
            return f'清单要求{category}版，候选不是'
    return ''


def studio_substitute(target_hints, cand_hints):
    """清单要现场版、候选是录音室版时返回 True，用于排序时降级处理。"""
    target, cand = set(hint_list(target_hints)), set(hint_list(cand_hints))
    return '现场' in target and '现场' not in cand


ALBUM_ALIASES = {
    # 日文原版专辑名与 QQ 清单里的英文写法。
    'coloroflife': 'カラーオブライフ',
    'tussiemussie': 'タッジーマッジー',
}


def album_key(text):
    """专辑比对忽略标点和空白，`What's Going On...?` 与 `What's Going On...` 视为同一张。"""
    key = re.sub(r'[\W_]+', '', match_text(text))
    return ALBUM_ALIASES.get(key, key)


def album_score(candidate_album, target_album):
    cand, target = album_key(candidate_album), album_key(target_album)
    if not cand or not target:
        return 0
    if cand == target:
        return 2
    return 1 if cand in target or target in cand else 0


def rank_key(candidate, target_album, target_title=''):
    """按清单专辑、版本吻合度、编码、码率接近 320 的程度和音源优先级排序。

    清单要现场版时，现场版排在录音室版前面；都没有现场版才用录音室版。
    """
    return (-album_score(candidate.get('专辑') or '', target_album),
            -int(bool(target_title) and
                 title_key(candidate.get('曲名') or '') == title_key(target_title)),
            int(candidate.get('替代正式版') or 0),
            -int(str(candidate.get('编码', '')).lower() == 'mp3'),
            abs((candidate.get('预估码率') or 0) - 320), candidate.get('优先级', 9),
            candidate.get('时长秒') or 0)
