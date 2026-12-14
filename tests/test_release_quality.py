import unittest

from mikan115 import releases
from mikan115.errors import AppError


class ReleaseQualityTests(unittest.TestCase):
    def item(self,title,**kwargs):
        return {'key':title,'title':title,'release':releases.parse(title,kwargs.pop('group_id','g'))}

    def test_repeated_season_markers_never_silently_select_first_episode(self):
        same=releases.parse('Show S02E03-S02E05 [1080p]')
        self.assertEqual((same['season'],same['episodes'],same['batch']),(2,[3,4,5],True))
        for title in ('Show S01E12-S02E03 [1080p]', 'Show S01E12 + S02E01 全13集',
                      'Show S02E06-S02E03', 'Show S01E01-S01E999'):
            with self.subTest(title=title):
                item=self.item(title)
                release=item['release']
                self.assertEqual((release['season'],release['episodes'],release['batch']),(None,[],True))
                self.assertTrue(releases.admit(item,releases.rules({'allow_batches':True})))

    def test_audio_language_does_not_fabricate_subtitles(self):
        for label in ('日语音轨','Audio: Japanese','JPN Audio'):
            self.assertEqual(releases.parse(f'[G] S02E02-E03 [{label}][1080p]')['version'],'unknown')
        data=releases.parse('[G] S02E02-E03 [日语音轨][CHS][1080p]')
        self.assertEqual((data['season'],data['episodes'],data['version'],data['resolution']),(2,[2,3],'chs','1080p'))
        self.assertEqual(releases.parse('[G] Example [1100] [CHT-JP]')['episodes'],[1100])
        self.assertEqual(releases.parse('[G] Example [2026] [1080p]')['episodes'],[])

    def test_quality_score_orders_known_attributes_and_keeps_unknown_low(self):
        low=self.item('[G] Demo - 01 [720p][H264][WEB].mkv')
        high=self.item('[G] Demo - 01 [1080p][H265][BluRay].mkv')
        self.assertGreater(releases.quality_score(high['release']),releases.quality_score(low['release']))
        self.assertEqual(releases.quality_score(releases.parse('Demo - 01')),0)

    def test_quality_target_is_a_hard_minimum_and_unknown_does_not_pass(self):
        rule=releases.rules({'quality_target':{'resolution':'1080p','codec':'h265','profile':'web'}})
        accepted=self.item('[G] Demo - 01 [1080p][H265][WEB].mkv')
        lower=self.item('[G] Demo - 01 [720p][H265][WEB].mkv')
        unknown=self.item('[G] Demo - 01.mkv')
        self.assertEqual(releases.admit(accepted,rule),'')
        self.assertEqual(releases.admit(lower,rule),'资源质量未达到目标')
        self.assertEqual(releases.admit(unknown,rule),'资源质量未达到目标')

    def test_configured_weights_can_prefer_codec_over_default_resolution(self):
        high_resolution=self.item('[G] Demo - 01 [1080p][H264][WEB].mkv')
        high_codec=self.item('[G] Demo - 01 [720p][H265][WEB].mkv')
        rules=releases.rules({'quality_weights':{'resolution':0,'codec':100}})
        self.assertLess(releases.priority(high_codec,rules),releases.priority(high_resolution,rules))
        rules['resolution_priority']=['1080p']
        self.assertLess(releases.priority(high_resolution,rules),releases.priority(high_codec,rules))

    def test_quality_min_score_is_validated(self):
        self.assertEqual(releases.rules({'quality_min_score':100})['quality_min_score'],100)
        with self.assertRaises(AppError):
            releases.rules({'quality_min_score':1401})
        weighted=releases.rules({'quality_weights':{'resolution':0,'codec':100}})
        self.assertEqual(releases.quality_score(releases.parse('Demo - 01 [720p][H264]'),weighted['quality_weights']),200)
        with self.assertRaises(AppError):
            releases.rules({'quality_weights':{'codec':101}})

    def test_upgrade_requires_same_group_and_improves_target(self):
        rule=releases.rules({'revision_upgrade':True,'quality_target':{'resolution':'1080p'}})
        old=releases.parse('[G] Demo - 01 [720p][H264][WEB].mkv','g')
        new=releases.parse('[G] Demo - 01 [1080p][H264][WEB].mkv','g')
        self.assertTrue(releases.upgrade_allowed(new,old,rule))
        other=releases.parse('[H] Demo - 01 [1080p][H264][WEB].mkv','h')
        self.assertFalse(releases.upgrade_allowed(other,old,rule))

    def test_multiple_episode_and_collected_episode_parsing(self):
        parsed=releases.parse('[G] Demo S01E01E02E03 [1080p].mkv')
        self.assertEqual(parsed['episodes'],[1,2,3])
        parsed=releases.parse('[G] Demo S01E01E02-E04 [1080p].mkv')
        self.assertEqual(parsed['episodes'],[1,2,3,4])
        parsed=releases.parse('[G] Demo [01+02+04][1080p].mkv')
        self.assertEqual(parsed['episodes'],[1,2,4])
        self.assertEqual(releases.parse('[G] Demo EP01-EP03 [1080p].mkv')['episodes'],[1,2,3])
        self.assertEqual(releases.parse('[G] Demo E01E02E03 [1080p].mkv')['episodes'],[1,2,3])
        self.assertEqual(releases.parse('[G] Demo 2026-01-03 [1080p].mkv')['episodes'],[])


if __name__=='__main__':
    unittest.main()
