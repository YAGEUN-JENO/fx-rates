"""휴일 · 연휴 · 오류 상황 시험(사이트에 접속하지 않고 가짜 응답으로 돌림)."""
import datetime as dt, json, os, sys, tempfile, unittest
from unittest import mock

sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), 'scripts'))
import fetch

BLANK = '\r\n\r\n?test0=test&updown=0&loading=ok&'
BASE = {'USD': 1338.2, 'JPY': 826.79, 'EUR': 1428.39, 'CNH': 199.35, 'GBP': 1706.54}


def quote(add, diff=None, codes=fetch.CODES):
    """BASE에 add를 더한 날의 응답. diff는 직전 고시 대비 증감."""
    diff = add if diff is None else diff
    body = ''.join(f'{c}={BASE[c] + add:,.2f}&updown{i}=0&&diff{i}={diff:g}&'.replace('=0.', '=.') for i, c in enumerate(codes, 1))
    return '\r\n?test0=test&updown=0&' + body + 'loading=ok&'


class Case(unittest.TestCase):
    def run_main(self, today, responses, argv=(), last='2026-12-24'):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        rates, stat = os.path.join(tmp.name, 'r.json'), os.path.join(tmp.name, 's.json')
        with open(rates, 'w') as f:
            json.dump({'dates': [last], 'rates': {c: [v] for c, v in BASE.items()}}, f)
        responses = {last: quote(0), **responses}

        def get(d):
            r = responses[d.isoformat()]
            if isinstance(r, Exception):
                raise r
            return r
        now = dt.datetime.fromisoformat(today + 'T10:41:00+09:00')
        with mock.patch.multiple(fetch, RATES=rates, STATUS=stat, get=get, now_kst=lambda: now), \
                mock.patch.object(fetch.time, 'sleep'), mock.patch.object(sys, 'argv', ['fetch.py', *argv]), mock.patch('builtins.print'):
            code = fetch.main()
        with open(rates) as f, open(stat, encoding='utf-8') as g:
            return code, json.load(f)['dates'], json.load(g)['message']

    def test_holiday_today_is_quiet(self):
        code, dates, _ = self.run_main('2026-12-25', {'2026-12-25': BLANK})
        self.assertEqual((code, dates), (0, ['2026-12-24']))

    def test_next_business_day_is_saved(self):
        code, dates, _ = self.run_main('2026-12-28', {'2026-12-25': BLANK, '2026-12-28': quote(1.5)})
        self.assertEqual((code, dates), (0, ['2026-12-24', '2026-12-28']))

    def test_long_holiday_then_saved(self):
        days = {f'2026-02-{d}': BLANK for d in (16, 17, 18)}
        code, dates, _ = self.run_main('2026-02-18', days, last='2026-02-13')
        self.assertEqual((code, dates), (0, ['2026-02-13']))
        code, dates, _ = self.run_main('2026-02-19', {**days, '2026-02-19': quote(-.3)}, last='2026-02-13')
        self.assertEqual((code, dates), (0, ['2026-02-13', '2026-02-19']))

    def test_five_blank_weekdays_alert(self):
        days = {d: BLANK for d in ('2026-12-25', '2026-12-28', '2026-12-29', '2026-12-30', '2026-12-31')}
        self.assertEqual(self.run_main('2026-12-30', days)[0], 0)
        code, _, msg = self.run_main('2026-12-31', days)
        self.assertEqual(code, 1)
        self.assertIn('5일 연속', msg)

    def test_blank_everywhere_alerts_same_day(self):
        code, dates, _ = self.run_main('2026-12-25', {'2026-12-24': BLANK, '2026-12-25': BLANK})
        self.assertEqual((code, dates), (1, ['2026-12-24']))

    def test_recheck_connection_failure_alerts(self):
        self.assertEqual(self.run_main('2026-12-25', {'2026-12-24': RuntimeError('x'), '2026-12-25': BLANK})[0], 1)

    def test_not_holiday(self):
        for name, r in {'접속 실패': RuntimeError('x'), '일부 통화': quote(1, codes=['USD', 'CNH']), '다른 통화만': '?CAD=931.44&loading=ok&',
                        '오류 화면': '<html>error</html>', '빈 응답': ''}.items():
            with self.subTest(name):
                code, dates, _ = self.run_main('2026-12-28', {'2026-12-25': r, '2026-12-28': quote(1)})
                self.assertEqual((code, dates), (1, ['2026-12-24']))

    def test_skipped_real_quote_is_reported(self):
        # 25일에 실제 고시(+1)가 있었는데 빈 값으로 온 경우: 28일은 저장하되 알림
        code, dates, msg = self.run_main('2026-12-28', {'2026-12-25': BLANK, '2026-12-28': quote(3, diff=2)})
        self.assertEqual((code, dates), (1, ['2026-12-24', '2026-12-28']))
        self.assertIn('2026-12-25', msg)

    def test_late_quote_is_picked_up_next_day(self):
        code, dates, _ = self.run_main('2026-12-29', {'2026-12-25': BLANK, '2026-12-28': quote(1), '2026-12-29': quote(3, diff=2)})
        self.assertEqual((code, dates), (0, ['2026-12-24', '2026-12-28', '2026-12-29']))

    def test_backfill_over_holiday(self):
        r = {'2026-12-25': BLANK, '2026-12-28': quote(1)}
        code, dates, _ = self.run_main('2026-12-29', r, ['--start', '2026-12-25', '--end', '2026-12-28'])
        self.assertEqual((code, dates), (0, ['2026-12-24', '2026-12-28']))

    def test_verify(self):
        self.assertEqual(self.run_main('2026-12-25', {}, ['--verify'])[0], 0)
        self.assertEqual(self.run_main('2026-12-25', {'2026-12-24': quote(1)}, ['--verify'])[0], 1)

    def test_real_response_diff(self):
        # 2026-02-19 실제 응답 일부: 설 연휴(2/16~18) 뒤 증감은 2/13 고시와 이어짐
        t = '?test0=test&updown=0&USD=1,443.10&updown1=1&&diff1=-.3&JPY=932.63&updown2=1&&diff2=-12.1&loading=ok&'
        self.assertEqual(fetch.parse_diff(t), {'USD': -.3, 'JPY': -12.1})
        self.assertEqual(fetch.skipped_quote(t, {'USD': 1443.1, 'JPY': 932.63}, {'USD': 1443.4, 'JPY': 944.73}), [])


if __name__ == '__main__':
    unittest.main()
