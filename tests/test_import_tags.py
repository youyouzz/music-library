"""入库标签测试只生成短静音文件，不接触真实曲库。"""
import csv
import json
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from mutagen.id3 import APIC, TLAN, USLT

from tools.library import import_plan, import_tags
from tools.library.inventory import decoded
from tools.matching.catalog import REQUIRED


@unittest.skipUnless(shutil.which('ffmpeg') and shutil.which('ffprobe'), '需要 FFmpeg')
class ImportTagsTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.inbox = self.root / 'Inbox'
        self.inbox.mkdir()
        self.config = {'languages': {'eng': '英文'}, 'genres': ['独奏'], 'overrides': {}}
        self.config_path = self.root / 'import-tags.local.json'
        self.catalog = self.root / 'QQ音乐歌单_测试.csv'
        fields = [*REQUIRED, '播放版格式', '平均码率 (kbps)', '采样率 (Hz)']
        with self.catalog.open('w', newline='', encoding='utf-8') as f:
            writer = csv.DictWriter(f, fieldnames=fields)
            writer.writeheader()
            writer.writerow({'歌名': '空白测试', '歌手': '测试组', '专辑': '样本集', '歌曲链接': 'sample-001',
                             '歌单': '自选', '序号': '1', '入库状态': '缺失'})

    def configure(self):
        self.config_path.write_text(json.dumps(self.config), encoding='utf-8')

    def sample(self, ext='.mp3', language='eng'):
        path = self.inbox / ('sample' + ext)
        codec = {'.mp3': ['-c:a', 'libmp3lame', '-b:a', '192k', '-id3v2_version', '3'],
                 '.ogg': ['-c:a', 'vorbis', '-strict', 'experimental'],
                 '.m4a': ['-c:a', 'aac']}[ext]
        subprocess.run(['ffmpeg', '-nostdin', '-v', 'error', '-f', 'lavfi', '-i',
                        'anullsrc=r=44100:cl=stereo', '-t', '1', *codec, '-metadata', 'title=空白测试',
                        '-metadata', 'artist=测试组', '-metadata', 'album=样本集', str(path)], check=True)
        if ext == '.mp3':
            audio = import_tags.read_audio(path)
            audio.tags.add(APIC(encoding=1, mime='image/png', type=3, desc='art', data=b'dummy'))
            audio.tags.add(USLT(encoding=1, lang='eng', desc='note', text='test'))
            if language:
                audio.tags.add(TLAN(encoding=0, text=language))
            audio.save(v2_version=3)
        return path

    def test_preview_and_import(self):
        self.configure()
        src = self.sample(language='ENG')
        before, pcm = src.read_bytes(), decoded(src)
        src.with_suffix('.lrc').write_bytes(b'example')
        plans, problems, rows, catalog = import_plan.plan(self.root)
        self.assertEqual(problems, [])
        self.assertEqual(plans[0]['目标语言'], '英文')
        self.assertEqual(src.read_bytes(), before)
        result = import_plan.apply(self.root, plans, rows, catalog)
        self.assertEqual(result['入库数'], 1)
        dest = self.root / plans[0]['目标路径']
        self.assertEqual(decoded(dest), pcm)
        tags = import_tags.read_audio(dest).tags
        self.assertEqual(tags.version[:2], (2, 3))
        self.assertEqual(tags['TLAN'].encoding, 1)
        self.assertEqual(tags['TLAN'].text, ['英文'])
        self.assertNotIn('TCON', tags)
        self.assertEqual(tags['APIC:art'].data, b'dummy')
        self.assertEqual(tags['USLT:note:eng'].text, 'test')
        self.assertEqual(dest.with_suffix('.lrc').read_bytes(), b'example')
        self.assertEqual(rows[0]['入库状态'], '已有')
        self.assertFalse(list(self.inbox.iterdir()))

    def test_unknown_code_needs_review_no_guess(self):
        src = self.sample(language='zho')
        self.configure()
        plans, problems, *_ = import_plan.plan(self.root)
        self.assertFalse(plans)
        self.assertIn(import_tags.digest(src), problems[0]['问题'])
        self.assertTrue(src.exists())
        self.config['overrides'][import_tags.digest(src)] = {'language': '', 'genre': '独奏'}
        self.configure()
        plans, problems, rows, catalog = import_plan.plan(self.root)
        self.assertFalse(problems)
        import_plan.apply(self.root, plans, rows, catalog)
        audio = import_tags.read_audio(self.root / plans[0]['目标路径'])
        self.assertEqual(import_tags.values(audio, '.mp3'), ('', '独奏'))

    def test_unchanged_and_opt_out(self):
        src = self.sample(language='')
        plans, problems, *_ = import_plan.plan(self.root)
        self.assertFalse(problems)
        self.assertNotIn('标签操作', plans[0])
        self.config['languages'] = {'eng': 'eng'}
        self.configure()
        self.assertFalse(import_plan.plan(self.root)[0])
        self.assertTrue(src.exists())

    def test_roundtrip_containers_and_no_rewrite(self):
        for ext in ('.m4a', '.ogg'):
            with self.subTest(ext=ext):
                src = self.sample(ext)
                self.assertEqual(import_plan.probe(src)['标签曲名'], '空白测试')
                sha = import_tags.digest(src)
                self.config['overrides'][sha] = {'language': '英文', 'genre': '独奏'}
                item = import_tags.propose(src, self.config)
                dest = import_tags.stage(src, self.root, item)
                self.assertEqual(import_tags.digest(src), sha)
                self.assertEqual(import_tags.values(import_tags.read_audio(dest), ext), ('英文', '独奏'))
                new = import_tags.propose(dest, self.config)
                self.assertEqual(new['标签操作'], '沿用')
                self.assertIsNone(import_tags.stage(dest, self.inbox, new))

    def test_decode_mismatch_preserves_source_and_catalog(self):
        self.configure()
        src = self.sample()
        before = src.read_bytes(), self.catalog.read_bytes()
        args = import_plan.plan(self.root)
        with patch.object(import_tags, 'decoded', side_effect=[('different', 1), ('input', 1)]):
            with self.assertRaisesRegex(ValueError, '解码音频'):
                import_plan.apply(self.root, args[0], args[2], args[3])
        self.assertEqual(before, (src.read_bytes(), self.catalog.read_bytes()))
        self.assertEqual(list(self.inbox.iterdir()), [src])
        self.assertFalse((self.root / 'Library').exists())

    def test_replaced_source_and_config_errors(self):
        self.configure()
        src = self.sample()
        plans, _, rows, catalog = import_plan.plan(self.root)
        src.write_bytes(b'different')
        with self.assertRaisesRegex(ValueError, '已变化'):
            import_plan.apply(self.root, plans, rows, catalog)
        self.assertEqual(src.read_bytes(), b'different')
        self.config['overrides']['sample.mp3'] = {'language': '英文'}
        self.configure()
        with self.assertRaisesRegex(ValueError, 'overrides'):
            import_plan.plan(self.root)
