"""下载层的离线测试：码率门槛、版本判断、同一录音合并。不联网。"""
import unittest

from tools.sources.fetch import group_targets, search_keywords, select_all
from tools.sources.quality import (album_score, artist_matches, bad_candidate, consensus_seconds,
                                   duration_ok, estimated_kbps, fallback_ok, hint_list,
                                   prefilter_ok, quality_ok, rank_key, search_title,
                                   studio_substitute, title_matches, track_matches,
                                   version_conflict)
from tools.matching.catalog import version_hint


def cand(**updates):
    base = {'音源': 'KuwoMusicClient', '优先级': 3, '曲名': '晴天', '歌手': '周杰伦', '专辑': '叶惠美',
            '编码': 'mp3', '预估码率': 321.0, '时长秒': 269.7}
    return dict(base, **updates)


class QualityTests(unittest.TestCase):
    def test_bitrate_window(self):
        self.assertTrue(quality_ok(256))
        self.assertTrue(quality_ok(320.5))
        self.assertTrue(quality_ok(340))
        self.assertFalse(quality_ok(255.9))
        self.assertFalse(quality_ok(340.1))
        self.assertFalse(quality_ok(None))

    def test_estimate_and_prefilter(self):
        # 10.29 MB / 270 秒 ≈ 320 kbps
        self.assertAlmostEqual(estimated_kbps(10_790_000, 269.7), 320.1, places=1)
        self.assertIsNone(estimated_kbps(0, 100))
        self.assertIsNone(estimated_kbps(1000, 0))
        self.assertTrue(prefilter_ok('mp3', 320.0))
        self.assertTrue(prefilter_ok('.m4a', 256.0))
        # 无损容器即便码率数字达标也不接受
        for ext in ('flac', 'wav', 'alac', 'ape', 'mflac', 'mgg'):
            self.assertFalse(prefilter_ok(ext, 900.0))
        self.assertFalse(prefilter_ok('mp3', 128.0))
        self.assertFalse(prefilter_ok('mp3', 1645.0))
        self.assertFalse(prefilter_ok('mp3', None))

    def test_fallback_accepts_low_bitrate(self):
        # 先有再优：首选区间没候选时，低码率有损版本也收
        self.assertFalse(prefilter_ok('mp3', 128.0))
        self.assertTrue(fallback_ok('mp3', 128.0))
        self.assertTrue(fallback_ok('mp3', 192.0))
        self.assertTrue(fallback_ok('aac', 96.0))
        # 太低（如 32 kbps 语音）仍然不要
        self.assertFalse(fallback_ok('mp3', 32.0))
        # 无损容器在兜底路径同样拒绝
        self.assertFalse(fallback_ok('flac', 320.0))
        self.assertFalse(fallback_ok('mp3', None))

    def test_title_and_artist(self):
        self.assertTrue(title_matches('晴天', '晴天'))
        self.assertTrue(title_matches('晴天', '晴天 (Live)'))
        self.assertFalse(title_matches('晴天', '雨天'))
        self.assertTrue(artist_matches('周杰伦', '周杰伦'))
        self.assertTrue(artist_matches('周杰伦, 五月天 阿信', '周杰伦, 五月天 阿信'))
        self.assertTrue(artist_matches('陈奕迅', '陈奕迅'))
        # 候选写出合作者时仍算原唱（千里之外 周杰伦&费玉清）
        self.assertTrue(artist_matches('周杰伦', '周杰伦&费玉清'))
        self.assertTrue(artist_matches('周杰伦', '周杰伦, 袁咏琳'))
        self.assertTrue(artist_matches('周杰伦', '周杰伦&张惠妹'))
        # 同名不同人、主唱不是清单歌手都不算
        self.assertFalse(artist_matches('陈奕迅', '许美静'))
        self.assertFalse(artist_matches('周杰伦', '费玉清, 周杰伦'))
        self.assertFalse(artist_matches('陈奕迅', ''))

    def test_traditional_title_matches(self):
        self.assertTrue(title_matches('让我留在你身边', '讓我留在你身邊 (歌詞)'))

    def test_artist_aliases(self):
        self.assertTrue(artist_matches('滨崎步', '浜崎あゆみ'))
        self.assertTrue(artist_matches('滨崎步', '浜崎あゆみ&SpeXial'))
        self.assertTrue(artist_matches('中岛美雪', '中島みゆき'))
        self.assertTrue(artist_matches('伍伍慧', '伍々慧'))
        self.assertTrue(artist_matches('押尾光太郎', '押尾コータロー'))
        self.assertTrue(artist_matches('南方之星', 'サザンオールスターズ'))
        self.assertTrue(artist_matches('SID', 'シド'))
        self.assertTrue(artist_matches('Lambsey', 'ラムジ'))
        self.assertTrue(artist_matches('Nicolas De Angelas', 'Nicolas de Angelis'))
        self.assertTrue(artist_matches('Mr.', 'Mr'))
        self.assertTrue(artist_matches('林韵乔', '叫我乔宝就好'))
        self.assertFalse(artist_matches('滨崎步', '仓木麻衣'))

    def test_loose_title_matches(self):
        self.assertTrue(title_matches("'-遠い空へ-", 'ヨスガノソラ メインテーマ -遠い空へ-'))
        self.assertTrue(title_matches("'-記憶-", '-記憶- (ヨスガノソラ メインテーマ)'))
        self.assertTrue(title_matches('LEspagnole', "L'Espagnole"))
        self.assertTrue(title_matches('3/8', '38'))
        self.assertTrue(title_matches('with...', 'with'))
        self.assertTrue(title_matches('手紙 〜拝啓 十五の君へ〜-strings version-',
                                      '手紙 〜拝啓 十五の君へ〜-strings version- (Strings Version)'))
        self.assertTrue(title_matches('翼 ~you are the HERO~', '翼~you are the HERO~'))
        self.assertFalse(title_matches('晴天', '雨天'))
        self.assertEqual(search_title("'-遠い空へ-"), '遠い空へ')
        self.assertEqual(search_title('with...'), 'with')

    def test_track_aliases(self):
        self.assertTrue(track_matches('玉香超级甜', '张学友《明日世界终结时》',
                                      '张学友', '明日世界终结时'))
        self.assertTrue(track_matches('我在网易云追新闻联播', '天之痕(钢琴版)-群星',
                                      '群星', '天之痕(钢琴版)'))
        self.assertTrue(track_matches('宝藏挖掘机', '《单鱼座》麦浚龙：无暇又辩证，谁人好 谁人差 早心领',
                                      '麦浚龙', '单鱼座'))
        self.assertTrue(track_matches('演奏曲', '【指弹 吉他】松井祐贵 -《魔女宅急便》插曲 - 临海的街道',
                                      '久石譲', '海の見える街'))
        self.assertFalse(track_matches('周杰伦', '晴天', '张学友', '明日世界终结时'))

    def test_live_show_albums_are_live_hints(self):
        for album in ('梦想的声音 第3期', '明日之子 第15期', '歌手 第10期', '歌手第二季 第1期',
                      '我是歌手第一季 第10期', '我是歌手第三季 第6期', '理性与感性 作品音乐会',
                      'JTBC 슈퍼밴드 Covers & Unreleased Songs'):
            self.assertIn('现场', version_hint('某歌', album), album)
        self.assertEqual(version_hint('晴天', '叶惠美'), '未标注')

    def test_soft_copy_allowed_for_pure_music(self):
        self.assertEqual(bad_candidate('残酷天使 (吉他版)', '', '', '南澤大介', '纯音乐 #88 残酷天使'), '')
        self.assertEqual(bad_candidate('Like A Star【吉他版】', '', '', '金永所', '纯音乐 #37'), '')
        self.assertEqual(bad_candidate('secret base (吉他版)', '', '', '日本群星', '纯音乐 #165'), '')
        self.assertEqual(bad_candidate('天之痕(钢琴版)', '热门华语218', '一些纯音乐。',
                                       '我在网易云追新闻联播', '纯音乐 #18 天之痕(钢琴版)-群星'), '')
        # 纯音乐语境也不放行片段、伴奏、DJ 等硬拒绝标记
        self.assertTrue(bad_candidate('晴天 (片段)', '', '', '伍伍慧', '纯音乐 #1'))
        self.assertTrue(bad_candidate('晴天 (伴奏)', '', '', '伍伍慧', '纯音乐 #1'))

    def test_search_keywords_cover_aliases_and_clean_title(self):
        words = search_keywords({'歌手': '滨崎步', '歌名': 'Secret'})
        self.assertIn('滨崎步 Secret', words)
        self.assertIn('浜崎あゆみ Secret', words)
        words = search_keywords({'歌手': '市川淳', '歌名': "'-遠い空へ-"})
        self.assertIn('市川淳 遠い空へ', words)
        words = search_keywords({'歌手': '演奏曲',
                                 '歌名': '【指弹 吉他】松井祐贵 -《魔女宅急便》插曲 - 临海的街道'})
        self.assertIn('久石让 海の見える街', words)

    def test_album_exact_trusts_live_marker(self):
        row = cand(曲名='明目张胆 (Live)', 专辑='Cover Me Up 陈伯翻唱系列', 编码='mp3',
                   预估码率=128.1, 时长秒=182, 曲名匹配=True, 歌手匹配=True,
                   版本冲突='候选是现场版，清单未要求', 替代正式版=0)
        attempts, reason = select_all([row], {'歌手': '陈柏宇', '歌名': '明目张胆',
                                              '专辑': 'Cover Me Up 陈伯翻唱系列'})
        self.assertEqual(len(attempts), 1)
        self.assertIn('专辑一致', reason)

    def test_rank_prefers_exact_version_title(self):
        rows = [cand(曲名='手紙 〜拝啓 十五の君へ〜', 专辑='アンサー', 预估码率=320.1),
                cand(曲名='手紙 〜拝啓 十五の君へ〜-strings version- (Strings Version)',
                     专辑='手紙〜拝啓 十五の君へ〜', 预估码率=321.0)]
        ranked = sorted(rows, key=lambda r: rank_key(r, 'Tegami - Haikei Jugo no Kimi e',
                                                      '手紙 〜拝啓 十五の君へ〜-strings version-'))
        self.assertIn('strings version', ranked[0]['曲名'])

    def test_album_aliases(self):
        self.assertEqual(album_score('カラーオブライフ', 'Color of Life'), 2)
        self.assertEqual(album_score('タッジーマッジー', 'tussie mussie'), 2)

    def test_duration_consensus(self):
        rows = [{'duration_s': 269}, {'duration_s': 270}, {'duration_s': 164}]
        self.assertEqual(consensus_seconds(rows), 269)
        self.assertTrue(duration_ok(270, 269))
        self.assertFalse(duration_ok(164, 269))
        self.assertTrue(duration_ok(None, 269))
        self.assertTrue(duration_ok(200, None))

    def test_consensus_uses_actual_candidate_field(self):
        # 回归：fetch 产出的候选行用「时长秒」，曾因读 duration_s 导致中位数恒为 None，
        # 时长过滤完全失效，56 秒片段也能通过。
        rows = [{'时长秒': 56.775}, {'时长秒': 310.0}, {'时长秒': 311.0}]
        self.assertEqual(consensus_seconds(rows), 310.0)
        self.assertFalse(duration_ok(56.775, consensus_seconds(rows)))
        self.assertTrue(duration_ok(311.0, consensus_seconds(rows)))
        # 两种字段名混用也要能算出来
        mixed = [{'时长秒': 200.0}, {'duration_s': 202.0}]
        self.assertEqual(consensus_seconds(mixed), 201.0)

    def test_bad_candidate_markers(self):
        for title in ['MY ALL (片段)', '预感(Kara)', '男孩(DJ版)', '理想三旬(无和声版)',
                      '晴天 (伴奏)', '富士山下 (3D环绕版)', '千本桜 (指弹)', '约定 (56秒片段)',
                      '我用什么把你留住 (Remix)', '某歌 (网友自制)', '霞光 (DJ Celes版)',
                      '我结婚了 (弹鼓版)(DJ AWM版)', 'Hall of Fame (Jimbo Remix)']:
            self.assertTrue(bad_candidate(title), title)
        for title in ['晴天', '最伟大的作品', 'Mojito', '富士山下 (Remastered)',
                      '倾城 (Live)', 'Let It Be']:
            self.assertEqual(bad_candidate(title), '', title)

    def test_adapted_album_is_allowed(self):
        # 整张都是吉他改编的专辑，Guitar Ver 就是目标版本
        self.assertEqual(bad_candidate('涙そうそう (Acoustic Guitar Ver.)',
                                       "HEAVEN'S GRACE", "HEAVEN'S GRACE"), '')
        self.assertEqual(bad_candidate('所念皆星河 ((Piano Ver))',
                                       '所念皆星河 ((Piano Ver))', '所念皆星河'), '')
        # 但片段、伴奏、DJ 即使专辑一致也不要
        self.assertTrue(bad_candidate('MY ALL (片段)', 'GUILTY', 'GUILTY'))
        self.assertTrue(bad_candidate('男孩(DJ版)', '歌手 第10期', '歌手 第10期'))
        self.assertTrue(bad_candidate('预感(Kara)', '酝酿', '酝酿'))

    def test_version_conflict(self):
        # 清单要现场版、候选是录音室版：不冲突，退而用正式版（用户认为正式版通常更好）
        self.assertEqual(version_conflict('现场', []), '')
        self.assertTrue(studio_substitute('现场', []))
        self.assertEqual(version_conflict('现场', ['现场']), '')
        self.assertFalse(studio_substitute('现场', ['现场']))
        # 清单没要求现场，现场候选不能顶替
        self.assertTrue(version_conflict([], ['现场']))
        self.assertTrue(version_conflict('未标注', '现场'))
        # 翻唱、伴奏仍然硬冲突
        self.assertTrue(version_conflict('翻唱', []))
        self.assertTrue(version_conflict([], ['伴奏']))
        self.assertEqual(version_conflict('重制', ['重制']), '')
        # 重制与改编不互斥
        self.assertEqual(version_conflict('重制', ['重制', '改编']), '')

    def test_hint_list(self):
        self.assertEqual(hint_list('现场'), ['现场'])
        self.assertEqual(hint_list('指弹、改编'), ['指弹', '改编'])
        self.assertEqual(hint_list('未标注'), [])
        self.assertEqual(hint_list(''), [])
        self.assertEqual(hint_list(['现场']), ['现场'])

    def test_album_score_and_rank(self):
        target = "What's Going On...? (Remastered 2019)"
        self.assertEqual(album_score(target, target), 2)
        self.assertEqual(album_score("What's Going On... (Remastered 2019)", target), 2)
        self.assertEqual(album_score("What's Going On…", target), 1)
        self.assertEqual(album_score('逛街随身听 BGM', target), 0)
        # 专辑对得上的优先于音源顺序
        ranked = sorted([cand(专辑='合集', 音源='MiguMusicClient', 优先级=1),
                         cand(专辑='叶惠美', 音源='KuwoMusicClient', 优先级=3)],
                        key=lambda c: rank_key(c, '叶惠美'))
        self.assertEqual(ranked[0]['音源'], 'KuwoMusicClient')


class GroupTests(unittest.TestCase):
    def test_same_recording_grouped_across_albums(self):
        rows = [{'歌手': '陈奕迅', '歌名': '倾城', '专辑': '', '版本线索': '未标注', '歌曲链接': 'a'},
                {'歌手': '陈奕迅', '歌名': '倾城', '专辑': '某合集', '版本线索': '未标注', '歌曲链接': 'b'},
                {'歌手': '陈奕迅', '歌名': '倾城', '专辑': '演唱会', '版本线索': '现场', '歌曲链接': 'c'}]
        groups = group_targets(rows)
        self.assertEqual([len(g) for g in groups], [2, 1])
        self.assertEqual(groups[0][0]['歌曲链接'], 'a')

    def test_different_artists_not_grouped(self):
        rows = [{'歌手': '许美静', '歌名': '倾城', '专辑': '', '版本线索': '未标注'},
                {'歌手': '陈奕迅', '歌名': '倾城', '专辑': '', '版本线索': '未标注'}]
        self.assertEqual(len(group_targets(rows)), 2)


if __name__ == '__main__':
    unittest.main()
