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
BLANK_LIMIT = 5   # 평일이 이만큼 이어서 비어 있으면 연휴로 보지 않고 알립니다(2026년 가장 긴 연휴는 평일 3일)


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


def is_blank(text):
    """정상 응답인데 환율이 하나도 없는 날인지 봅니다. 서울외국환중개는 휴일에 '...&loading=ok&'만 보냅니다.
    다른 통화라도 하나 있거나 loading=ok가 없으면 휴일로 보지 않습니다."""
    return 'loading=ok' in text and not re.search(r'[A-Z]{3}\s*(?:\(?\s*100\s*\)?)?\s*=', text)


def parse_diff(text):
    """응답에 함께 오는 '직전 고시 대비 증감'(diff)을 통화별로 찾습니다."""
    out = {}
    for code, val in re.findall(r'(?<![A-Z])([A-Z]{3})=[0-9.,]+&+updown\d+=\d*&+diff\d+=(-?[0-9,]*\.?[0-9]+)', text):
        code = ALIAS.get(code, code)
        if code in CODES and code not in out:
            out[code] = float(val.replace(',', ''))
    return out


def skipped_quote(text, vals, prev):
    """휴일로 보고 건너뛴 날에 사실은 고시가 있었는지 봅니다. (오늘 값 - 증감)이 직전 저장값과 다르면 있었던 것입니다."""
    return [c for c, d in parse_diff(text).items() if c in vals and abs(vals[c] - d - prev[c]) > 0.011]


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


def compare_last(data):
    """마지막 저장일을 다시 받아 저장값과 비교합니다. (다른 통화, 응답)을 돌려줍니다."""
    last = dt.date.fromisoformat(data['dates'][-1])
    stored = row_at(data, len(data['dates']) - 1)
    text = get(last)
    vals = fix_jpy(parse(text), stored)
    return {c: (vals.get(c), stored[c]) for c in CODES if vals.get(c) is None or abs(vals[c] - stored[c]) > 1e-6}, text


def check_blank_tail(data, blanks):
    """끝까지 빈 값이면 휴일인지 사이트 이상인지 가립니다. 마지막 저장일이 그대로 읽히면 사이트와 형식은 정상입니다."""
    last = data['dates'][-1]
    if len(blanks) >= BLANK_LIMIT:
        return False, f'{blanks[0]}부터 평일 {len(blanks)}일 연속 빈 값 — 연휴로 보기에는 길어 확인 필요'
    try:
        diff, _ = compare_last(data)
    except Exception as e:
        return False, f'빈 값이 휴일 때문인지 확인하려고 {last}을 다시 받다가 실패: {e}'
    if diff:
        return False, f'빈 값이 휴일 때문인지 확인하려고 {last}을 다시 받았더니 저장값과 다름(사이트 형식 변경 의심): {diff}'
    return True, f'{last}은 그대로 읽혀 사이트는 정상, 휴일(또는 아직 고시 전)로 봄'


def fetch_day(data, date, mode, blanks=()):
    """결과 첫 값: True 정상 · False 실패 · None 빈 값(휴일 후보). blanks는 바로 앞에서 비어 있던 날들입니다."""
    text = get(date)
    if is_blank(text):
        return None, f'{date} 빈 값 — 휴일(또는 아직 고시 전) 후보로 두고 넘어감', text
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
    msg = f'{date} 저장({how}): {vals}'
    if blanks and prev:
        bad = skipped_quote(text, vals, prev)
        if bad:
            return False, f'{msg} — 다만 {", ".join(map(str, blanks))} 중에 고시가 있었던 것으로 보임(증감이 맞지 않음: {",".join(bad)}). 그 기간을 다시 채워야 함', text
    return True, msg, text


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
        try:
            diff, text = compare_last(data)
        except Exception as e:
            status(False, 'verify', f'서울외국환중개 접속 실패: {e}')
            print(e)
            return 1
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
    msgs, ok_all, sample, blanks = [], True, '', []
    for d in weekdays(start, end):
        try:
            ok, msg, text = fetch_day(data, d, 'fetch', blanks if auto else ())
        except Exception as e:
            ok, msg, text = False, f'{d} 접속 실패: {e}', ''
        if ok is None:
            blanks.append(d)
        else:
            blanks = []
            ok_all &= ok
        msgs.append(msg)
        sample = sample or text
        print(msg)
        if auto and ok is False:
            # 뒤의 날을 먼저 저장하면 이 날이 빈 채로 넘어가므로 멈추고, 다음 실행이 이 날부터 다시 받습니다.
            break
        if start != end:
            time.sleep(1)
    if blanks:
        # 저장하지 않았으므로 다음 실행이 이 날들부터 다시 받습니다(늦게 고시돼도 빠지지 않음).
        ok, msg = check_blank_tail(data, blanks)
        ok_all &= ok
        msgs.append(msg)
        print(msg)
    if not msgs:
        msgs.append(f'{start} 평일 아님 — 받을 날 없음')
    data['last_date'] = data['dates'][-1]
    data['updated'] = now_kst().isoformat(timespec='seconds')
    save(data)
    status(ok_all, 'fetch' if auto else 'backfill', ' / '.join(msgs)[-1500:], sample)
    return 0 if ok_all else 1


if __name__ == '__main__':
    sys.exit(main())
