"""入库方案的离线测试：码率门槛、版本后缀、路径生成。不联网、不移动真实文件。"""
import csv
import tempfile
import unittest
from pathlib import Path

from tools.library.import_plan import library_path, plan, safe
from tools.matching.catalog import REQUIRED


def row(**updates):
    base = {'歌名': '晴天', '歌手': '周杰伦', '专辑': '叶惠美'}
    return dict(base, **updates)


class CatalogTests(unittest.TestCase):
    def test_incomplete_catalog_fails_before_moving_files(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / 'Inbox').mkdir()
            source = root / 'Inbox' / 'test.mp3'
            source.touch()
            catalog = root / 'QQ音乐歌单_test.csv'
            with catalog.open('w', encoding='utf-8', newline='') as f:
                csv.writer(f).writerow(REQUIRED)
            with self.assertRaisesRegex(ValueError, '播放版格式'):
                plan(root)
            self.assertTrue(source.exists())
            self.assertFalse((root / 'Library').exists())


class PathTests(unittest.TestCase):
    def test_plain_path(self):
        path = library_path(row(), {'标签歌手': '', '标签曲名': '', '标签专辑': ''}, '.mp3', '未标注')
        self.assertEqual(path, 'Library/周杰伦/叶惠美/01 - 晴天.mp3')

    def test_live_suffix_follows_existing_style(self):
        # 库里已有 第三者 (Live).mp3，沿用英文标记
        path = library_path(row(专辑='2007世界巡回演唱会'), {}, '.mp3', '现场')
        self.assertEqual(path, 'Library/周杰伦/2007世界巡回演唱会/01 - 晴天 (Live).mp3')

    def test_multiple_hints(self):
        path = library_path(row(), {}, '.m4a', '指弹、改编')
        self.assertEqual(path, 'Library/周杰伦/叶惠美/01 - 晴天 (指弹, 改编).m4a')

    def test_album_falls_back_to_tag(self):
        path = library_path(row(专辑=''), {'标签专辑': '单曲专辑', '标签歌手': '', '标签曲名': ''},
                            '.mp3', '未标注')
        self.assertEqual(path, 'Library/周杰伦/单曲专辑/01 - 晴天.mp3')

    def test_listed_album_wins_when_matching(self):
        # 清单和标签是同一张（忽略标点差异），用清单写法
        path = library_path(row(专辑="What's Going On...? (Remastered 2019)"),
                            {'标签专辑': "What's Going On... (Remastered 2019)"}, '.mp3', '未标注')
        self.assertIn("What's Going On...？ (Remastered 2019)", path)

    def test_tagged_album_wins_when_different(self):
        # 清单要精选合集，实际下到原专辑：按原专辑归档，避免把录音室版塞进演唱会目录
        path = library_path(row(歌名='爱的代价', 专辑='男人三十'),
                            {'标签专辑': '爱情论'}, '.mp3', '未标注')
        self.assertEqual(path, 'Library/周杰伦/爱情论/01 - 爱的代价.mp3')

    def test_missing_album_uses_single(self):
        path = library_path(row(专辑=''), {'标签专辑': ''}, '.mp3', '未标注')
        self.assertEqual(path, 'Library/周杰伦/单曲/01 - 晴天.mp3')

    def test_unsafe_characters_replaced(self):
        # 路径分隔符必须换掉；? 和 * 换成全角，保留专辑名可读性
        path = library_path(row(歌名='A/B:C*D?'), {}, '.mp3', '未标注')
        self.assertEqual(path, 'Library/周杰伦/叶惠美/01 - A_B_C＊D？.mp3')
        self.assertEqual(library_path(row(专辑='Shall We Dance? Shall We Talk!'), {}, '.mp3', '未标注'),
                         'Library/周杰伦/Shall We Dance？ Shall We Talk!/01 - 晴天.mp3')
        # 首尾的点和下划线都去掉，避免生成隐藏文件或空名
        self.assertEqual(safe('  ..x  '), 'x')
        self.assertEqual(safe('...'), '')
        self.assertEqual(safe(''), '')


if __name__ == '__main__':
    unittest.main()
