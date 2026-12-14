import unittest

from mikan115.errors import AppError
from mikan115.naming_templates import render, validate, values


class NamingTemplates(unittest.TestCase):
    def setUp(self):
        self.data = values(
            series_zh='弹珠汽水瓶里的千岁同学',
            work={'title_original':'千歳くんはラムネ瓶のなか','title_english':'Chitose Is in the Ramune Bottle','year':'2025'},
            season=1, episodes=[15,16,17], parsed={'group':'DMG&SumiSora','version':'chs-ja','version_label':'简日','resolution':'1080p'},
            extension='.mkv')

    def test_default_keeps_standard_shape(self):
        self.assertEqual(render({}, original_name='old.mkv', values_map=self.data),
                         '弹珠汽水瓶里的千岁同学 - S01E15-E17 [DMG&SumiSora] [CHS-JP] [1080p]')

    def test_formal_subtitle_codes_omit_unknown_fields(self):
        from mikan115.naming_templates import subtitle_code
        self.assertEqual(subtitle_code('chs'),'CHS')
        self.assertEqual(subtitle_code('cht-ja'),'CHT-JP')
        self.assertEqual(subtitle_code('unknown'),'')
        data={**self.data,'group':'','subtitle_code':'','resolution':''}
        self.assertEqual(render({},original_name='old.mkv',values_map=data),
                         '弹珠汽水瓶里的千岁同学 - S01E15-E17')

    def test_custom_is_data_only_and_supports_metadata(self):
        config=validate({'mode':'custom','template':'{series_zh} ({series_ja}) {season_number}{episode_range} [{codec}]'})
        self.assertEqual(render(config,original_name='old.mkv',values_map=self.data),
                         '弹珠汽水瓶里的千岁同学 (千歳くんはラムネ瓶のなか) S01E15-E17')

    def test_original_preserves_stem(self):
        self.assertEqual(render({'mode':'original'},original_name='[Group] file.MP4',values_map=self.data),'[Group] file')

    def test_invalid_template_cannot_execute_or_escape(self):
        for template in ('{__class__}', '{series_zh}/x', '{bad}', '{series_zh'):
            with self.assertRaises(AppError):validate({'mode':'custom','template':template})


if __name__ == '__main__':
    unittest.main()
