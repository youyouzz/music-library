import csv
import json
import tempfile
import unittest
import wave
from pathlib import Path
from unittest.mock import patch

from tools.matching.catalog import REQUIRED, reconcile, version_hint, load_targets
from tools.music import scan


def target(**updates):
    return dict({'歌单':'示例', '序号':'1', '歌名':'Demo', '歌手':'Artist', '专辑':'Album',
                 '入库状态':'缺失', '歌曲链接':'track:1', '播放文件相对路径':'', '版本说明':''}, **updates)


def audio(path, seconds=12):
    return dict(路径=path, 区域=path.split('/')[0], 类型='音频', PCM_SHA256='dummy',
                歌手='Artist', 歌名='Demo', 时长秒=seconds)


class ReconcileTests(unittest.TestCase):
    def check(self, row, files, status, incomplete=False):
        result = reconcile({'id':[row]}, files, incomplete)[0]
        self.assertEqual(result['核对状态'], status)
        return result

    def test_confirmed_display_name(self):
        path = 'Library/Artist/Album/01 Demo（原名）.wav'
        row = target(入库状态='已有', 播放文件相对路径=path, 版本说明='人工显示名')
        out = self.check(row, [audio(path)], '已有')
        self.assertEqual(out['播放文件相对路径'], path)
        self.assertEqual(out['版本说明'], '人工显示名')
        self.check(row, [], '待核版')
        self.check(target(入库状态='已有', 播放文件相对路径='../other.wav'), [], '待核版')

    def test_edition_and_archive_are_not_auto_confirmed(self):
        self.check(target(), [audio('Library/Artist/Live/Demo (Live).wav')], '待核版')
        self.check(target(), [audio('Archive/Artist/Demo.wav')], '待核版')
        self.check(target(来源链接='https://example.org/demo'), [], '缺失')
        self.check(target(), [], '待核版', True)

    def test_manual_distinction_and_other_candidate(self):
        path = 'Library/Artist/Album/Demo.wav'
        row = target(版本说明=f'与 {path} 是不同录音')
        files = [audio(path), audio(path.replace('Library/', 'Archive/'), 12.1)]
        self.check(row, files, '缺失')
        files.append(audio('Library/Artist/Other/Demo.wav'))
        self.check(row, files, '待核版')
        files[1]['时长秒'] = 90
        self.check(row, files[:2], '待核版')

    def test_hints(self):
        for title, expected in [('Demo (Live)', '现场'), ('Demo (Cover)', '翻唱'),
                                ('【指弹】纯音', '指弹'), ('Demo 原版', '原版'),
                                ('她来听我的演唱会', '未标注')]:
            self.assertEqual(version_hint(title, ''), expected)
        self.assertEqual(version_hint('Demo', 'Live For Today'), '未标注')
        self.assertEqual(version_hint('Demo', '巡回演唱会'), '现场')

    def test_conflicting_rows(self):
        data = {'id':[target(), target(入库状态='已有')]}
        self.assertEqual(reconcile(data, [])[0]['核对状态'], '待核版')


class ScanTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        for name in ['Archive','Library']:
            (self.root / name).mkdir()
        self.source = self.root / 'QQ音乐歌单_测试.csv'
        self.save(target())

    def save(self, *rows):
        with self.source.open('w', encoding='utf-8-sig', newline='') as f:
            writer = csv.DictWriter(f, fieldnames=REQUIRED)
            writer.writeheader()
            writer.writerows(rows)

    def test_exact_duplicates_cache_and_cold_scan(self):
        p = self.root / 'Library/one.wav'
        with wave.open(str(p), 'wb') as f:
            f.setparams((1, 2, 8000, 0, 'NONE', ''))
            f.writeframes(b'\x02\x00' * 8000)
        (self.root / 'Archive/two.wav').write_bytes(p.read_bytes())
        self.save(target(入库状态='已有', 播放文件相对路径='Library/one.wav'),
                  target(歌单='其他', 入库状态='已有', 播放文件相对路径='Library/one.wav'),
                  target(歌曲链接='track:2', 歌名='=1+1'))
        before = (self.source.read_bytes(), p.read_bytes())
        result, folder = scan(self.root)
        self.assertEqual((result['已有'], result['缺失'], result['重复引用行数'], result['解码一致组数']), (1,1,1,1))
        self.assertEqual(json.loads((folder/'统计.json').read_text()), result)
        self.assertIn("'=1+1", (folder/'缺失.csv').read_text())
        with patch('tools.library.inventory.inspect_audio', side_effect=AssertionError('应复用缓存')):
            self.assertEqual(scan(self.root)[0]['已有'], 1)
        self.assertEqual(before, (self.source.read_bytes(), p.read_bytes()))
        p.write_bytes(b'broken')
        result, _ = scan(self.root)
        self.assertFalse(result['扫描完整'])
        self.assertEqual(result['已有'], 0)
        self.assertEqual(result['缺失'], 0)

    def test_missing_link_and_invalid_inputs(self):
        self.save(target(歌曲链接=''), target(歌曲链接=''))
        self.assertEqual(len(load_targets(self.source)), 2)
        self.assertEqual(scan(self.root)[0]['待核版'], 2)
        self.source.write_text('no,columns\n1,2\n')
        with self.assertRaises(ValueError):
            scan(self.root)
        self.save(target())
        (self.root/'QQ音乐歌单_copy.csv').touch()
        with self.assertRaises(ValueError):
            scan(self.root)

    def test_missing_dir_and_symlink(self):
        (self.root/'Library/link.wav').symlink_to(self.source)
        self.assertFalse(scan(self.root)[0]['扫描完整'])
        (self.root/'Archive').rmdir()
        with self.assertRaises(ValueError):
            scan(self.root)
