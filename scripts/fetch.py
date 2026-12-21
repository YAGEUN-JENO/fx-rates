"""서울외국환중개 매매기준율 자동 수집(미국 · 일본 · 유로 · 중국 · 영국).

사용:
  python scripts/fetch.py                       # 마지막 저장일 다음 날부터 오늘(한국 시간)까지 평일 받기(빠진 날 자동 보충)
  python scripts/fetch.py --start 2026-01-02 --end 2026-01-31   # 기간 채우기(평일만)
  python scripts/fetch.py --verify              # 마지막으로 저장된 날을 다시 받아 저장값과 비교(시험)

결과: rates.json(환율표), status.json(마지막 실행 결과 · 응답 일부)
"""
import argparse, datetime as dt, json, os, re, sys, time, urllib.request

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
RATES = os.path.join(ROOT, 'rates.json')
STATUS = os.path.join(ROOT, 'status.json')
URL = 'http://www.smbs.biz/Flash/TodayExRate_flash.jsp?tr_date={}'
KST = dt.timezone(dt.timedelta(hours=9))
CODES = ['USD', 'JPY', 'EUR', 'CNH', 'GBP']
ALIAS = {'CNY': 'CNH', 'RMB': 'CNH'}


def now_kst():
    return dt.datetime.now(KST)


def get(date):
    req = urllib.request.Request(URL.format(date.isoformat()), headers={
        'User-Agent': 'Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/124 Safari/537.36',
        'Referer': 'http://www.smbs.biz/ExRate/TodayExRate.jsp'})
    last = None
    for n in range(3):
        try:
            with urllib.request.urlopen(req, timeout=30) as r:
                raw = r.read()
            for enc in ('utf-8', 'cp949'):
                try:
                    return raw.decode(enc)
                except UnicodeDecodeError:
                    pass
            return raw.decode('utf-8', errors='replace')
        except Exception as e:  # 네트워크 오류는 세 번까지 다시 시도
            last = e
            time.sleep(5 * (n + 1))
    raise RuntimeError(f'접속 실패: {last}')


def parse(text):
    """응답에서 '통화코드=값' 짝을 찾습니다. 구분자(& && 등)가 조금 달라도 읽도록 느슨하게 찾습니다."""
    out = {}
    for code, val in re.findall(r'(?<![A-Z])([A-Z]{3})(?:\s*\(?\s*100\s*\)?)?\s*=\s*(-?[0-9][0-9,]*(?:\.[0-9]+)?)', text):
        code = ALIAS.get(code, code)
        if code in CODES and code not in out:
            try:
                out[code] = float(val.replace(',', ''))
            except ValueError:
                pass
    return out


def load():
    with open(RATES, encoding='utf-8') as f:
        return json.load(f)


def save(data):
    with open(RATES, 'w', encoding='utf-8') as f:
        json.dump(data, f, ensure_ascii=False, separators=(',', ':'))


def status(ok, mode, message, sample=''):
    with open(STATUS, 'w', encoding='utf-8') as f:
        json.dump({'checked': now_kst().isoformat(timespec='seconds'), 'mode': mode, 'ok': ok,
                   'message': message, 'response_sample': sample[:600]}, f, ensure_ascii=False, indent=1)


def fix_jpy(parsed, prev):
    """엔화가 1엔 기준으로 오면(예: 9.15) 100엔 기준으로 바꿉니다."""
    if 'JPY' in parsed and prev and prev.get('JPY'):
        if abs(parsed['JPY'] * 100 - prev['JPY']) < abs(parsed['JPY'] - prev['JPY']):
            parsed['JPY'] = round(parsed['JPY'] * 100, 2)
    return parsed


def row_at(data, i):
    return {c: data['rates'][c][i] for c in CODES}


def insert(data, date, vals):
    ds = data['dates']
    key = date.isoformat()
    if key in ds:
        i = ds.index(key)
        for c in CODES:
            data['rates'][c][i] = vals[c]
        return 'update'
    i = len([d for d in ds if d < key])
    ds.insert(i, key)
    for c in CODES:
        data['rates'][c].insert(i, vals[c])
    return 'add'


def plausible(vals, prev):
    if not prev:
        return True
    return all(0.8 < vals[c] / prev[c] < 1.25 for c in CODES if prev.get(c))


def fetch_day(data, date, mode):
    text = get(date)
    vals = parse(text)
    idx = [d for d in data['dates'] if d < date.isoformat()]
    prev = row_at(data, data['dates'].index(idx[-1])) if idx else None
    vals = fix_jpy(vals, prev)
    missing = [c for c in CODES if c not in vals]
    if missing:
        return False, f'{date} 응답에서 {",".join(missing)} 값을 찾지 못함', text
    if not plausible(vals, prev):
        return False, f'{date} 값이 직전 고시와 너무 다름: {vals} / 직전 {prev}', text
    if prev and all(abs(vals[c] - prev[c]) < 1e-9 for c in CODES):
        return True, f'{date} 직전 영업일과 5개 통화가 모두 같아 휴일(또는 아직 고시 전)로 보고 저장하지 않음', text
    how = insert(data, date, vals)
    return True, f'{date} 저장({how}): {vals}', text


def weekdays(a, b):
    d = a
    while d <= b:
        if d.weekday() < 5:
            yield d
        d += dt.timedelta(days=1)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument('--start', default='')
    ap.add_argument('--end', default='')
    ap.add_argument('--verify', action='store_true')
    a = ap.parse_args()
    data = load()

    if a.verify:
        last = dt.date.fromisoformat(data['dates'][-1])
        stored = row_at(data, len(data['dates']) - 1)
        try:
            text = get(last)
        except Exception as e:
            status(False, 'verify', f'서울외국환중개 접속 실패: {e}')
            print(e)
            return 1
        vals = fix_jpy(parse(text), stored)
        diff = {c: (vals.get(c), stored[c]) for c in CODES if vals.get(c) is None or abs(vals[c] - stored[c]) > 1e-6}
        ok = not diff
        msg = f'{last} 다시 받은 값이 저장값과 ' + ('모두 같음' if ok else f'다름: {diff}')
        status(ok, 'verify', msg, text)
        print(msg)
        return 0 if ok else 1

    today = now_kst().date()
    auto = not a.start
    if auto:
        # 예약이 빠진 날이 있어도 메워지도록 마지막 저장일 다음 날부터 받습니다. 이미 오늘까지 있으면 오늘만 다시 확인합니다.
        end = dt.date.fromisoformat(a.end) if a.end else today
        start = min(dt.date.fromisoformat(data['dates'][-1]) + dt.timedelta(days=1), end)
    else:
        start = dt.date.fromisoformat(a.start)
        end = dt.date.fromisoformat(a.end) if a.end else start
    msgs, ok_all, sample = [], True, ''
    for d in weekdays(start, end):
        try:
            ok, msg, text = fetch_day(data, d, 'fetch')
        except Exception as e:
            ok, msg, text = False, f'{d} 접속 실패: {e}', ''
        ok_all &= ok
        msgs.append(msg)
        sample = sample or text
        print(msg)
        if auto and not ok:
            # 뒤의 날을 먼저 저장하면 이 날이 빈 채로 넘어가므로 멈추고, 다음 실행이 이 날부터 다시 받습니다.
            break
        if start != end:
            time.sleep(1)
    if not msgs:
        msgs.append(f'{start} 평일 아님 — 받을 날 없음')
    data['last_date'] = data['dates'][-1]
    data['updated'] = now_kst().isoformat(timespec='seconds')
    save(data)
    status(ok_all, 'fetch' if auto else 'backfill', ' / '.join(msgs)[-1500:], sample)
    return 0 if ok_all else 1


if __name__ == '__main__':
    sys.exit(main())
