"""按本地配置核对新文件的语言和流派。只在 Inbox 的临时副本上写标签。"""
import hashlib
import json
import re
import shutil

from .inventory import decoded


KEYS = {
    '.mp3': ('TLAN', 'TCON'),
    '.m4a': ('----:com.apple.iTunes:LANGUAGE', '©gen'),
    '.ogg': ('language', 'genre'),
    '.oga': ('language', 'genre'),
    '.opus': ('language', 'genre'),
}


def load_config(root):
    path = root / 'import-tags.local.json'
    if path.is_symlink():
        raise ValueError('标签配置不能是符号链接')
    if not path.exists():
        return None
    data = json.loads(path.read_text(encoding='utf-8-sig'))
    if not isinstance(data, dict) or set(data) - {'languages', 'genres', 'overrides'}:
        raise ValueError('入库标签配置字段有误')
    languages, genres = data.get('languages'), data.get('genres')
    if (not isinstance(languages, dict) or not isinstance(genres, list)
            or not all(isinstance(v, str) and v and v == v.strip()
                       for v in [*languages, *languages.values(), *genres])):
        raise ValueError('languages 应为语言别名映射，genres 应为已核实流派列表')
    normalized = {key.casefold(): value for key, value in languages.items()}
    if len(languages) != len(normalized) or any(
            normalized.get(v.casefold(), v) != v for v in languages.values()):
        raise ValueError('语言别名有冲突，目标值必须能直接沿用')
    data['languages'] = normalized
    overrides = data.get('overrides', {})
    if not isinstance(overrides, dict):
        raise ValueError('overrides 应按文件 SHA-256 指定语言或流派')
    for digest, entry in overrides.items():
        if (not re.fullmatch('[0-9a-f]{64}', digest) or not isinstance(entry, dict)
                or not entry or set(entry) - {'language', 'genre'}
                or entry.get('language', '') not in ['', *languages.values()]
                or entry.get('genre', '') not in ['', *genres]):
            raise ValueError('入库标签 overrides 的文件摘要或分类有误')
    return data


def digest(path):
    with path.open('rb') as f:
        return hashlib.file_digest(f, 'sha256').hexdigest()


def read_audio(path):
    import mutagen
    from mutagen import mp3, mp4, oggopus, oggvorbis

    ext = path.suffix.lower()
    if ext not in KEYS:
        raise ValueError(f'尚未验证 {ext} 的语言和流派写入')
    try:
        audio = mutagen.File(path)
        expected = {'.mp3': mp3.MP3, '.m4a': mp4.MP4}.get(ext, (oggvorbis.OggVorbis, oggopus.OggOpus))
        if not isinstance(audio, expected):
            raise ValueError('容器与扩展名不一致')
        if audio.tags is None:
            audio.add_tags()
        return audio
    except mutagen.MutagenError as exc:
        raise ValueError(f'标签读取失败：{exc}') from exc


def values(audio, ext):
    def text(key):
        tag = audio.tags.get(key, [])
        items = getattr(tag, 'text', tag)
        if len(items) > 1:
            raise ValueError(f'{key} 有多个值，需核对')
        if not items:
            return ''
        return items[0].decode('utf-8') if isinstance(items[0], bytes) else str(items[0])
    return tuple(text(key) for key in KEYS[ext])


def propose(path, config):
    """只认实际标签和逐文件审定值，不用歌手名、目录或文字脚本猜语种。"""
    old_lang, old_genre = values(read_audio(path), path.suffix.lower())
    sha = digest(path)
    override = config.get('overrides', {}).get(sha, {})
    mapping = config['languages']
    lang = override.get('language', mapping.get(old_lang.strip().casefold(), old_lang.strip()))
    genre = override.get('genre', old_genre)
    if (lang and lang not in mapping.values()) or (not lang and genre not in config['genres']):
        raise ValueError(f'需核对语言或流派（原值 {old_lang!r}、{old_genre!r}，SHA-256 {sha}）')
    return {'原语言': old_lang, '原流派': old_genre, '目标语言': lang, '目标流派': genre,
            '标签操作': '沿用' if (old_lang, old_genre) == (lang, genre) else '写入',
            '源文件SHA256': sha}


def write_fields(audio, ext, old, new):
    import mutagen
    from mutagen.id3 import TCON, TLAN
    from mutagen.mp4 import MP4FreeForm

    for i, key in enumerate(KEYS[ext]):
        if old[i] == new[i]:
            continue
        if not new[i]:
            audio.tags.pop(key, None)
        elif ext == '.mp3':
            audio.tags[key] = (TLAN, TCON)[i](encoding=1, text=[new[i]])
        elif ext == '.m4a' and i == 0:
            audio.tags[key] = [MP4FreeForm(new[i].encode('utf-8'))]
        else:
            audio.tags[key] = [new[i]]
    try:
        if ext == '.mp3':
            audio.save(v2_version=4 if audio.tags.version[:2] == (2, 4) else 3)
        else:
            audio.save()
    except mutagen.MutagenError as exc:
        raise ValueError(f'标签写入失败：{exc}') from exc


def stage(source, folder, item):
    """临时副本通过回读和解码比对后才可用于入库，任一步失败保留原件。"""
    if source.is_symlink() or digest(source) != item['源文件SHA256']:
        raise ValueError(f'{source.name} 已变化，请重新核对')
    if item['标签操作'] == '沿用':
        return None
    ext = source.suffix.lower()
    old = item['原语言'], item['原流派']
    new = item['目标语言'], item['目标流派']
    copy = folder / source.name
    shutil.copy2(source, copy)
    audio = read_audio(copy)
    if values(audio, ext) != old:
        raise ValueError(f'{source.name} 的原标签与方案不符')

    # 包括内嵌封面、歌词、曲序及不属于本次修改的扩展字段。
    def untouched(tags):
        return ({k: v for k, v in tags.items() if k not in KEYS[ext]},
                getattr(tags, 'unknown_frames', []))

    original = untouched(read_audio(source).tags)
    write_fields(audio, ext, old, new)
    check = read_audio(copy)
    if values(check, ext) != new or untouched(check.tags) != original:
        raise ValueError(f'{source.name} 标签回读不符或其他标签发生变化')
    if decoded(copy) != decoded(source):
        raise ValueError(f'{source.name} 的解码音频有变化，停止入库')
    return copy
