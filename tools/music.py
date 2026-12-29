"""music-library 本地命令入口。scan 仅写入 logs/。"""
import argparse
import csv
import json
import os
import shutil
import subprocess
import sys
import tempfile
from collections import Counter, defaultdict
from datetime import datetime
from pathlib import Path

if __package__:
    from .library.inventory import inventory, duplicates
    from .matching.catalog import load_targets, reconcile, path_key
    from .sources import fetch
else:
    from library.inventory import inventory, duplicates
    from matching.catalog import load_targets, reconcile, path_key
    from sources import fetch

ROOT = Path(__file__).resolve().parents[1]


def write_csv(path, rows, fields):
    with path.open('x', encoding='utf-8-sig', newline='') as f:
        writer = csv.DictWriter(f, fieldnames=fields)
        writer.writeheader()
        for row in rows:
            # 只在报表中防止表格软件执行来自外部清单或音频标签的公式。
            writer.writerow({k: "'" + v if isinstance(v, str) and v.lstrip().startswith(
                ('=', '+', '-', '@')) else v for k, v in row.items()})


def scan(root, refresh=False):
    catalogs = list(root.glob('QQ音乐歌单*.csv'))
    if len(catalogs) != 1 or catalogs[0].is_symlink():
        raise ValueError('根目录应有唯一一份 QQ音乐歌单*.csv 原文件')
    groups = load_targets(catalogs[0])
    logs = root / 'logs'
    if logs.is_symlink():
        raise ValueError('logs 必须为本地目录')
    logs.mkdir(mode=0o700, exist_ok=True)
    files, warnings = inventory(root, logs, refresh)
    targets = reconcile(groups, files, bool(warnings))
    counts = Counter(t['核对状态'] for t in targets)
    refs = defaultdict(list)
    for t in targets:
        if t['核对状态'] == '已有':
            refs[path_key(t['播放文件相对路径'])].append(t['歌曲链接'])
    same = duplicates(files)
    group_ids = {p: i for i, paths in enumerate(same, 1) for p in paths}
    for f in files:
        f['关联QQ链接数'] = len(refs.get(path_key(f['路径']), []))
        f['相同音频组'] = group_ids.get(f['路径'], '')
    total = sum(map(len, groups.values()))
    stats = {'清单行数': total, '歌曲数': len(groups), '重复引用行数': total - len(groups),
             **{k: counts[k] for k in ('已有', '缺失', '待核版', '不收录')},
             '已有对应播放文件': len(refs), '多个链接共用文件数': sum(len(v) > 1 for v in refs.values()),
             '解码一致组数': len(same), '扫描完整': not warnings, '问题': warnings}
    for area in ('Library', 'Archive'):
        local = [f for f in files if f['区域'] == area]
        stats[area] = {'类型': dict(Counter(f['类型'] for f in local)),
                       '音频编码': dict(Counter(f['编码'] for f in local if '编码' in f)),
                       '音频字节': sum(f.get('字节', 0) for f in local if f['类型'] == '音频')}
    playlists = defaultdict(Counter)
    for entries, track in zip(groups.values(), targets, strict=True):
        for row in entries:
            playlists[row['歌单']][track['核对状态']] += 1
    stats['各歌单按原始行统计'] = {
        name: {'合计': c.total(), **{k: c[k] for k in ('已有', '缺失', '待核版', '不收录')}}
        for name, c in playlists.items()
    }
    timestamp = datetime.now().astimezone()
    stats['扫描时间'] = timestamp.isoformat(timespec='seconds')
    dest = logs / timestamp.strftime('scan-%Y%m%d-%H%M%S-%f')
    with tempfile.TemporaryDirectory(dir=logs) as tmp:
        folder = Path(tmp)
        for name in ('全部曲目','缺失','待核版','重复引用'):
            rows = [t for t in targets if name in ('全部曲目', t['核对状态']) or
                    (name == '重复引用' and t['清单行数'] > 1)]
            write_csv(folder / f'{name}.csv', rows, list(targets[0]))
        fields = ['区域','路径','类型','歌手','歌名','专辑','编码','时长秒','采样率','声道','字节',
                  '关联QQ链接数','相同音频组','PCM_SHA256','问题']
        write_csv(folder / '文件盘点.csv', files, fields)
        write_csv(folder / '相同音频.csv', [f for f in files if f['相同音频组']], fields)
        (folder / '统计.json').write_text(json.dumps(stats, ensure_ascii=False, indent=2) + '\n', encoding='utf-8')
        folder.rename(dest)
    return stats, dest


def latest_missing(root):
    """取最近一次扫描的缺失清单，作为下载需求。"""
    logs = root / 'logs'
    reports = sorted(p for p in logs.glob('scan-*') if (p / '缺失.csv').is_file())
    if not reports:
        raise ValueError('没有扫描报告，请先运行 scan')
    with (reports[-1] / '缺失.csv').open('r', encoding='utf-8-sig', newline='') as f:
        rows = list(csv.DictReader(f, strict=True))
    return reports[-1], rows


def pick_targets(rows, artists, songs, limit):
    """从缺失清单里挑要补的曲目。不收录的曲目不会出现在缺失清单里，天然被跳过。"""
    chosen = [r for r in rows
              if (not artists or r['歌手'] in artists) and (not songs or r['歌名'] in songs)]
    return chosen[:limit] if limit else chosen


def load_artist_file(path):
    """从文件读歌手名单，每行一个，避免命令行里带空格的歌手名被拆开。"""
    lines = Path(path).read_text(encoding='utf-8').splitlines()
    return [line.strip() for line in lines if line.strip() and not line.startswith('#')]


def fetch_command(root, args):
    folder, rows = latest_missing(root)
    artists = set(args.artist or [])
    for path in args.artist_file or []:
        artists.update(load_artist_file(path))
    targets = pick_targets(rows, artists, set(args.song or []), args.limit)
    if not targets:
        raise ValueError('没有符合筛选条件的缺失曲目')
    print(f'取自 {folder.name}，共 {len(targets)} 首，音源 {args.sources or "默认四源"}')
    rows = fetch.run(targets, root, dry_run=args.dry_run, sources=args.sources, size=args.size)
    timestamp = datetime.now().astimezone()
    dest = root / 'logs' / timestamp.strftime('fetch-%Y%m%d-%H%M%S-%f')
    dest.mkdir(mode=0o700)
    fields = ['歌手', '歌名', '专辑', '版本线索', '状态', '来源', '候选专辑', '预估码率', '实测码率',
              '编码', '采样率', '声道', '时长秒', '大小字节', '路径', '候选数', '筛选说明', '候选摘要',
              '同录音其他链接', '歌曲链接']
    write_csv(dest / '下载结果.csv', rows, fields)
    counts = Counter(r['状态'] for r in rows)
    return {'报告目录': str(dest), '曲目数': len(rows), **counts}


def import_command(root, args):
    if __package__:
        from .library.import_plan import apply, plan, write_plan
    else:
        from library.import_plan import apply, plan, write_plan
    plans, problems, rows, catalog = plan(root)
    dest = root / 'logs' / datetime.now().astimezone().strftime('import-%Y%m%d-%H%M%S-%f')
    write_plan(dest, plans, problems)
    result = {'报告目录': str(dest), '可入库': len(plans), '问题': len(problems)}
    if args.apply and plans:
        result.update(apply(root, plans, rows, catalog))
    elif not args.apply:
        result['说明'] = '仅生成方案，未改动文件；确认后加 --apply'
    return result


def playlists_command(root, args):
    if __package__:
        from .library.playlists import run
    else:
        from library.playlists import run
    return run(root, apply=args.apply)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest='task', required=True)
    sub = commands.add_parser('scan', help='离线核对 QQ 清单和曲库，生成独立报告')
    sub.add_argument('--refresh', action='store_true', help='忽略缓存，重新解码全部音频')
    commands.add_parser('check-musicdl', help='联网自检，仅使用固定的 CC0 测试音')
    sub = commands.add_parser('fetch', help='联网匹配授权曲目，优先选择 256–340 kbps 有损音频')
    sub.add_argument('--artist', action='append', help='只处理该歌手，可重复')
    sub.add_argument('--artist-file', action='append',
                     help='从文件读歌手名单，每行一个；歌手名含空格时用这个')
    sub.add_argument('--song', action='append', help='只处理该曲名，可重复')
    sub.add_argument('--limit', type=int, default=0, help='最多处理多少首')
    sub.add_argument('--sources', action='append', choices=list(fetch.SOURCES),
                     help='限定音源，可重复；默认咪咕、网易云、酷我、QQ')
    sub.add_argument('--size', type=int, default=fetch.DEFAULT_SIZE,
                     help='每源搜索条数，默认 10')
    sub.add_argument('--dry-run', action='store_true', help='只搜索筛选，不下载')
    sub = commands.add_parser('import', help='把 Inbox 已核实的文件按规则入库并回填清单')
    sub.add_argument('--apply', action='store_true', help='确认执行；不加只生成方案')
    sub = commands.add_parser('playlists', help='按清单生成或更新本地 M3U8 歌单')
    sub.add_argument('--apply', action='store_true', help='确认写入；不加只统计')
    args = parser.parse_args()
    os.umask(0o077)
    for program in ('ffprobe', 'ffmpeg'):
        if not shutil.which(program):
            parser.error(f'缺少 {program}')
    try:
        if args.task == 'check-musicdl':
            if __package__:
                from .sources.musicdl_adapter import check_musicdl
            else:
                from sources.musicdl_adapter import check_musicdl
            if (ROOT / 'logs').is_symlink():
                raise ValueError('logs 必须为本地目录')
            result = check_musicdl(ROOT / 'logs')
        elif args.task == 'fetch':
            if (ROOT / 'logs').is_symlink():
                raise ValueError('logs 必须为本地目录')
            result = fetch_command(ROOT, args)
        elif args.task == 'import':
            if (ROOT / 'logs').is_symlink():
                raise ValueError('logs 必须为本地目录')
            result = import_command(ROOT, args)
        elif args.task == 'playlists':
            result = playlists_command(ROOT, args)
        else:
            result, folder = scan(ROOT, args.refresh)
            print(folder)
        print(json.dumps(result, ensure_ascii=False, indent=2))
        return 0 if result.get('扫描完整', True) else 2
    except (ValueError, csv.Error, OSError, ImportError, subprocess.SubprocessError) as exc:
        print(f'操作未完成：{exc}', file=sys.stderr)
        return 1


if __name__ == '__main__':
    sys.exit(main())
