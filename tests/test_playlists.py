"""用临时曲库验证分组、写入和重复生成，不访问个人音乐文件。"""
import csv
import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from tools.library.playlists import run
from tools.library.regroup import group
from tools.matching.catalog import REQUIRED, path_key


RULES = {
    'sources': {
        '收藏': ['收藏', '旅行'], '粤语': ['粤语'], '英语': ['english'], '日语': ['日语'],
        '合辑': ['外语', '合唱'], '吉他': ['纯音乐', '指弹选集'], '轻音乐': ['纯音乐', '指弹选集'],
        '甲组': ['甲组'], '乙组': ['乙组'],
    },
    'split_instrumental': True,
    'guitar_exceptions': [['岸部真明', '例外曲目 (piano solo)']],
}


def row(source, path, number=1, status='已有'):
    return {'歌单': source, '序号': str(number), '入库状态': status, '歌曲链接': path,
            '播放文件相对路径': path, '歌手': '歌手', '歌名': '曲目', '专辑': '专辑', '版本说明': ''}


def track(path):
    return {'路径': path, '歌手': Path(path).parts[1], '歌名': Path(path).stem,
            '时长秒': 120, 'PCM_SHA256': 'test'}


class GroupTests(unittest.TestCase):
    def test_fixed_sources_keep_original_order_and_cross_references(self):
        songs = ['甲组', '乙组']
        rows = [row(name, f'Library/歌手/{name}.mp3') for name in songs]
        paths = ['Library/歌手/' + n + '.mp3' for n in '甲乙丙丁戊己']
        a, b, c, d, e, f = paths
        rows += [row('旅行', c), row('收藏', b, 2), row('收藏', a),
                 row('旅行', a, 2), row('粤语', a), row('english', d),
                 row('合唱', e), row('外语', f), row('合唱', f, 2)]
        audio = {r['播放文件相对路径']: track(r['播放文件相对路径']) for r in rows}
        audio[d]['专辑'] = 'Guitar Fever'
        grouped = group(rows, audio, RULES)
        self.assertEqual(set(grouped), set(songs + ['收藏','粤语','英语','日语','合辑','吉他','轻音乐']))
        for name in songs:
            self.assertEqual([x['歌名'] for x in grouped[name]], [name])
        self.assertEqual(grouped['收藏'], [audio[a], audio[b], audio[c]])
        self.assertEqual(grouped['粤语'], [audio[a]])
        self.assertEqual(grouped['英语'], [audio[d]])
        self.assertEqual(grouped['合辑'], [audio[f], audio[e]])
        self.assertFalse(grouped['吉他'])

    def test_instruments_and_exclusions(self):
        a = 'Library/Pianoboy高至豪/甲.mp3'
        b = 'Library/群星/乙 (指弹).ogg'
        c = 'Library/岸部真明/丙.m4a'
        d = 'Library/伍々慧/丁.mp3'
        e = 'Library/伍々慧/戊.m4a'
        f = 'Library/歌手/己.wav'
        audio = {p: track(p) for p in (a,b,c,d,e,f)}
        rows = [row('纯音乐', a), row('纯音乐', b, 2), row('指弹选集', b),
                row('纯音乐', d, status='不收录'), row('新歌单', f)]
        grouped = group(rows, audio, RULES)
        self.assertEqual(grouped['轻音乐'], [audio[a]])
        self.assertEqual(grouped['吉他'][0], audio[b])
        self.assertEqual({t['路径'] for t in grouped['吉他']}, {b,c,e})
        self.assertEqual(len(grouped['吉他']), 3)

    def test_explicit_piano_version_of_guitar_piece(self):
        first = 'Library/岸部真明/曲目.mp3'
        second = 'Library/岸部真明/曲目 (piano solo).m4a'
        audio = {p: track(p) for p in (first, second)}
        for rows in ([], [row('指弹选集', second)]):
            grouped = group(rows, audio, RULES)
            self.assertEqual(grouped['吉他'], [audio[first]])
            self.assertEqual(grouped['轻音乐'], [audio[second]])

    def test_piano_recording_kept_in_guitar_collection(self):
        path = 'Library/岸部真明/例外曲目 (piano solo).mp3'
        other = 'Library/其他演奏者/例外曲目 (piano solo).mp3'
        audio = {p: track(p) for p in (path, other)}
        for rows in ([], [row('纯音乐', path)], [row('指弹选集', path)]):
            grouped = group(rows, audio, RULES)
            self.assertEqual(grouped['吉他'], [audio[path]])
            self.assertEqual(grouped['轻音乐'], [audio[other]])

    def test_normalization_before_deduplication(self):
        path = 'Library/演奏者/Cafe\u0301.ogg'
        rows = [row('日语', path), row('日语', path_key(path), 2)]
        self.assertEqual(group(rows, {path_key(path): track(path)})['日语'], [track(path)])


class WriteTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.config = self.root / 'playlists.local.json'
        self.config.write_text(json.dumps(RULES), encoding='utf-8')
        self.folder = self.root / 'Playlists'
        self.song = 'Library/歌手/示例.mp3'
        for path in [self.song, 'Library/伍々慧/甲.M4A', 'Library/岸部真明/乙.ogg',
                     'Library/未归类/丙.flac', 'Archive/岸部真明/原件.m4a']:
            f = self.root / path
            f.parent.mkdir(parents=True, exist_ok=True)
            f.touch()
        with (self.root / 'QQ音乐歌单_test.csv').open('w', newline='', encoding='utf-8-sig') as f:
            writer = csv.DictWriter(f, fieldnames=REQUIRED)
            writer.writeheader()
            writer.writerow(row('旅行', self.song))
        probe = patch('tools.library.inventory.inspect_audio', side_effect=lambda p:
                      track(str(p.relative_to(self.root))))
        probe.start()
        self.addCleanup(probe.stop)

    def test_dry_run_and_idempotent_apply(self):
        report = run(self.root)
        self.assertEqual(report['播放文件'], 4)
        self.assertEqual(report['已覆盖'], 3)
        self.assertEqual(report['未分组'], ['Library/未归类/丙.flac'])
        self.assertFalse(self.folder.exists())
        self.assertFalse((self.root / 'logs').exists())
        self.assertEqual(len(run(self.root, apply=True)['已写入']), len(RULES['sources']))
        self.assertEqual(len(list(self.folder.glob('*.m3u8'))), len(RULES['sources']))
        self.assertFalse((self.folder / '旅行.m3u8').exists())
        self.assertIn('../' + self.song, (self.folder / '收藏.m3u8').read_text())
        content = (self.folder / '吉他.m3u8').read_text()
        self.assertIn('甲.M4A', content)
        self.assertIn('乙.ogg', content)
        self.assertNotIn('原件', content)
        self.assertFalse(run(self.root, apply=True)['已写入'])

    def test_without_config_uses_only_original_names(self):
        self.config.unlink()
        report = run(self.root, apply=True)
        self.assertEqual(report['条目'], {'旅行': 1})
        self.assertEqual(report['已写入'], ['旅行.m3u8'])
        self.assertIn('../' + self.song, (self.folder / '旅行.m3u8').read_text())

    def test_reject_invalid_rules_before_writing(self):
        for rules in [{'sources': {'../越界': ['旅行']}}, {'sources': {'A': ['旅行'], 'a': ['旅行']}},
                      {'sources': {'吉他': ['旅行']}, 'split_instrumental': True}, {'sources': {}}]:
            self.config.write_text(json.dumps(rules))
            with self.assertRaises(ValueError):
                run(self.root, apply=True)
            self.assertFalse(self.folder.exists())

    def test_reject_unsafe_csv_names(self):
        for name in ['../越界', '/tmp/demo', 'a\\b', 'x\ny', '', '.hidden']:
            with self.assertRaises(ValueError):
                group([row(name, self.song)], {self.song: track(self.song)})

    def test_stale_reference_preserves_previous_output(self):
        self.folder.mkdir()
        old = self.folder / '收藏.m3u8'
        old.write_text('original')
        (self.root / self.song).unlink()
        with self.assertRaisesRegex(ValueError, '已入库路径失效'):
            run(self.root, apply=True)
        self.assertEqual(old.read_text(), 'original')
