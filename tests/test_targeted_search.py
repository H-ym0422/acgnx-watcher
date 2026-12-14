import unittest
from unittest.mock import patch
import acgnx_watch as aw


def item(title, ep, ident, author='Primary'):
    return dict(title=title, episode=ep, btih=str(ident).zfill(40), pub_dt=None, author=author)


class TargetedSearch(unittest.TestCase):
    def collect(self, feeds, rules):
        queries = []
        def get(base, q, *args, **kwargs):
            queries.append(q)
            return q
        with patch.object(aw, 'pick_base', return_value=('mock', None)), patch.object(
                aw, 'valid_feed', return_value=True), patch.object(aw.time, 'sleep'), patch(
                'watcher_core.collection.fetch_search_feed', side_effect=get), patch.object(
                aw, 'parse_feed', side_effect=lambda q: feeds.get(q, [])):
            return aw.collect(dict(settings={}, rules=rules)), queries

    def test_full_feed_combines_season_and_group_across_rules(self):
        broad = item('[Primary] demo [55]', '55', 55)
        feeds = {'demo': [broad] * 50,
                 'demo S3': [item('[Other] demo S3 [01(49)]', '49', 91, 'Other'),
                             item('[Other] demo S3 [07(55)]', '55', 97, 'Other')],
                 'demo Primary': [broad, item('[Primary] demo [49]', '49', 49),
                                  item('[Primary] demo [48]', '48', 48)]}
        rule = dict(id='r', keywords=['demo'], include_any=['demo'], season=3,
                    group=['Primary'], fallback_any_group=False)
        result, queries = self.collect(feeds, [rule, dict(rule, id='s', from_episode=3)])
        self.assertEqual(queries, ['demo', 'demo S3', 'demo Primary'])
        self.assertCountEqual([(x['_rid'], x['episode']) for x in result],
                              [('r','01'), ('r','07'), ('s','07')])
        self.assertEqual(result.ambiguous, {})
        self.assertEqual(result.rule_sources['s']['successful_sources'], 3)

    def test_any_group_and_short_feed(self):
        rule = dict(id='r', keywords=['demo'], include_any=['demo'])
        raw = item('【绿茶字幕组】demo [07]', '07', 7, '绿茶字幕组')
        self.assertEqual(self.collect({'demo': [raw]}, [rule])[1], ['demo'])
        self.assertEqual(self.collect({'demo': [raw]*50}, [rule])[1], ['demo', 'demo 绿茶字幕组'])
