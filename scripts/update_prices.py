#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""한·일 포카 시세표 — 자동 시세 갱신기 v24.1 (GitHub Actions · Python 표준 라이브러리만)

갱신 항목 (공개 데이터만)
  1) 환율(1JPY→KRW) : 무료 공개 API (open.er-api.com → frankfurter.dev → currency-api 순 폴백)
  2) 스니커덩크      : /v1/apparels/{sid}/sales-history?condition_id=22
                         → PSA10 최저 판매호가(minPrice) = data.json 의 jpy
                       /v3/products/{catalogId}/trading-history?range=all
                         → PSA10 · 1枚(단일) 최근 체결가/체결일(KST) = snkTradeJpy / snkTradeDate
                       (catalogId 는 scripts/snk_catalog_ids.json 캐시. 없을 때만 /v1/apparels/{sid} 조회)
  3) 크림(공개 페이지) : 상품 페이지의 __NUXT_DATA__ transaction_history
                         → PSA 10 · 일반배송(is_immediate_delivery_item == false) 최근 체결(rn·rd) · 구매입찰(bid)
                       ※ 목록 표시 최저가(비PSA10 혼입)·빠른배송·PSA10 외 옵션은 사용하지 않음
                       ※ ask(일반배송 최저 판매호가)는 로그인 세션 전용이라 자동 갱신하지 않고 기존값 보존
                       ※ 차단(403/429/WAF·500)·파싱 실패 시 기존값 유지 + 로그만 남김

파생값(추천가) 재계산 — work/merge_data_v23.py 와 동일 공식
  snkSettle = round((jpy + 2500) * 1.035 * 1.10 * 1.01 * fx)
  snkExvat  = round(jpy * fx / 1000) * 1000
  recSnk    = (snkSettle * tierPct // 100) // 10000 * 10000
  rec       = min(recSnk, rn // 10000 * 10000)   (rn 없으면 recSnk)
  capped    = (rn // 10000 * 10000) < recSnk
  cons      = (int(snkSettle * 0.70) // 10000) * 10000   (기존 cons 가 이 공식값일 때만 갱신)
  askSettle = round(ask * 1.03 + 3000)
  pctAsk/pctTrade/pctBid = round(값 / rec * 100, 1)
  sig       = signal_of(c)

안전장치
  · 도메인별 연속 실패 --circuit-fail 회(기본 4) → 그 도메인만 즉시 중단, 나머지 카드는 기존값 유지
    (SNK sales-history·trading-history 모두 401/403/429 차단 시 즉시 중단, KREAM 동일)
  · 직전값 대비 |변동률| > --anomaly-pct(기본 45%) 은 덮어쓰지 않고 pendingAnomaly 로 격리(리포트)
  · pendingAnomaly 해제는 같은 방향·비슷한 수준이 seen>=2 이고 '최초 격리 후 6시간 이상 경과(또는 날짜 변경)'일 때만
  · 이상치(jpy<=0, 비정상 범위) 거부 · rn·bid 첫 값(old is None) sanity 가드 · 카드 수 감소 금지 · 필수 필드/추천가·snkSettle 공식 전수 검산 · JSON 왕복 검증
  · 전체 성공률 70% 미만이면 safe=false → 워크플로가 커밋을 건너뜀. changed = wouldChange AND safe
  · 값이 실제로 바뀐 것이 없으면 changed=false → 파일을 쓰지 않음(빈 커밋 방지)
  · catalogId 캐시(catalog_dirty)는 가격 변동이 없어도 새로 확보했으면 저장
  · movers(급등·락 10)는 snapshots/YYYY-MM-DD.json 의 직전 날짜부터 거슬러 올라가며 '같은 기준일 하나'와 비교,
    유효 비교 표본(compared)이 MOVERS_MIN_COMPARED(20) 이상인 가장 최근 기준일을 채택(하루 변동이 적어 표본이
    작으면 며칠 전 기준일로 넓힘 — 기준일은 모든 카드에 동일), 이상치 격리·NaN/0 이하 값 카드는 제외(v32)

사용 예
  python3 scripts/update_prices.py --dry-run --limit 5
  python3 scripts/update_prices.py --only-stale --batch-size 120 --offset 0
  python3 scripts/update_prices.py --offset 100 --batch-size 100 --kream-batch 10
"""
import argparse
import datetime
import json
import os
import random
import re
import sys
import time
import urllib.error
import urllib.request

HERE = os.path.dirname(os.path.abspath(__file__))
REPO_ROOT = os.path.dirname(HERE)
DEFAULT_DATA = os.path.join(REPO_ROOT, 'data.json')
DEFAULT_SNAP_DIR = os.path.join(REPO_ROOT, 'snapshots')
DEFAULT_CATALOG = os.path.join(HERE, 'snk_catalog_ids.json')

# ⚠️ User-Agent 에 특정 서비스 이름을 넣지 않는다. 평범한 브라우저 UA 만 사용.
UA = ('Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 '
      '(KHTML, like Gecko) Chrome/139.0.0.0 Safari/537.36')
UA_KO = ('Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 '
         '(KHTML, like Gecko) Chrome/139.0.0.0 Safari/537.36')

TIER_PCT = {'A': 85, 'B': 80, 'C': 70}
FX_SOURCES = [
    ('open.er-api.com', 'https://open.er-api.com/v6/latest/JPY', lambda d: d['rates']['KRW']),
    ('api.frankfurter.dev', 'https://api.frankfurter.dev/v1/latest?base=JPY&symbols=KRW', lambda d: d['rates']['KRW']),
    ('currency-api(jsdelivr)', 'https://cdn.jsdelivr.net/npm/@fawazahmed0/currency-api@latest/v1/currencies/jpy.json',
     lambda d: d['jpy']['krw']),
]
FX_MIN, FX_MAX = 5.0, 15.0

SNK_BASE = 'https://snkrdunk.com'
SNK_SALES = SNK_BASE + '/v1/apparels/{sid}/sales-history?condition_id=22&page=1&per_page=50'
SNK_TRADES = SNK_BASE + '/v3/products/{cat}/trading-history?range=all'
SNK_APPAREL = SNK_BASE + '/v1/apparels/{sid}'
KREAM_DIRECT = 'https://kream.co.kr/products/{pid}'
KREAM_PROXY = 'https://kream-co-kr.translate.goog/products/{pid}?_x_tr_sl=auto&_x_tr_tl=en&_x_tr_hl=ko'

MOVERS_TOP_N = 10
MOVERS_MIN_PCT = 1.0
MOVERS_MIN_COMPARED = 20     # v32: 같은 기준일 비교 표본이 이보다 작으면 더 이전 기준일 스냅샷으로 넓힌다
MOVERS_LOOKBACK_DAYS = 14    # v32: 기준일 탐색 최대 일수
SAFE_SUCCESS_RATE = 0.70
SNAP_FIELDS = ['rn', 'bid', 'jpy', 'rec', 'askSettle']   # snapshots/{date}.json 배열 순서
CHECKED_KEYS = ('snkCheckedAt', 'kreamCheckedAt')         # 값 변경 판정에서 제외(단순 점검 시각)
PA_RELEASE_MIN_SEC = 6 * 3600                            # pendingAnomaly 해제 최소 경과(6시간) 또는 날짜 변경
SNK_SETTLE_TOL_PCT = 0.01                                # snkSettle 공식 검산 허용오차(현재 fx 기준 1% — 과거 환율 배치 ≈0.42% 허용)
KREAM_FIRST_MAX_KRW = 100000000                          # rn·bid 첫 값 상한 sanity(1억 원)
KREAM_FIRST_MIN_KRW = 1000                               # rn·bid 첫 값 하한 sanity


# ----------------------------------------------------------------------------- 공통 유틸
def utc_now():
    return datetime.datetime.now(datetime.timezone.utc).replace(microsecond=0)


def iso_z(dt):
    return dt.isoformat().replace('+00:00', 'Z')


def kst_now():
    return utc_now() + datetime.timedelta(hours=9)


def kst_today():
    return kst_now().date().isoformat()


def kst_stamp(dt=None):
    d = (dt or kst_now())
    return '%s %s' % (d.strftime('%Y-%m-%d'), d.strftime('%H:%M'))


def md_label(s):
    try:
        d = datetime.date.fromisoformat(str(s))
        return '%d/%d' % (d.month, d.day)
    except Exception:
        return str(s or '직전')


def parse_rd(raw, data_date):
    """YY/MM/DD(또는 MM/DD) + dataDate(YYYY-MM-DD) → days (merge_data_v23 과 동일).
    · MM/DD 는 dataDate 의 연도 뒤 2자리를 붙인다(v24.1: '26/' 하드코딩 제거). dataDate 가 없으면 오늘(KST) 연도.
    · 연도 경계 보정: MM/DD 로 만든 날짜가 dataDate 보다 미래면 1년 앞(예: 2027-01-01 + '12/31' → 2026-12-31)."""
    if not raw:
        return None
    s = str(raw).strip()
    md_only = bool(re.match(r'^\d{2}/\d{2}$', s))
    base = None
    if data_date:
        try:
            base = datetime.date.fromisoformat(str(data_date)[:10])
        except Exception:
            base = None
    if md_only:
        if base is None:
            try:
                base = datetime.date.fromisoformat(kst_today())
            except Exception:
                return None
        s = base.strftime('%y') + '/' + s
    m = re.match(r'^(\d{2})/(\d{2})/(\d{2})$', s)
    if not m or base is None:
        return None
    try:
        d = datetime.date(2000 + int(m.group(1)), int(m.group(2)), int(m.group(3)))
        if md_only and d > base:
            try:
                d = d.replace(year=d.year - 1)
            except ValueError:
                return None
    except Exception:
        return None
    return (base - d).days


def rd_cmp(a, b):
    """'YY/MM/DD' 두 값 비교: a 가 b 보다 최신이면 >0, 같으면 0, 오래되면 <0, 비교 불가 None."""
    def to_d(s):
        m = re.match(r'^(\d{2})/(\d{2})/(\d{2})$', str(s or '').strip())
        if not m:
            return None
        try:
            return datetime.date(2000 + int(m.group(1)), int(m.group(2)), int(m.group(3)))
        except Exception:
            return None
    da, db = to_d(a), to_d(b)
    if da is None or db is None:
        return None
    return (da - db).days


def is_block_status(status):
    return status in (401, 403, 429)


def http_get(url, timeout=25, ua=UA, accept_lang='ja,en;q=0.8'):
    """→ dict(status:int, body:str, error:str|None). HTTP 오류도 status 로 돌려준다."""
    req = urllib.request.Request(url, headers={
        'User-Agent': ua,
        'Accept-Language': accept_lang,
        'Accept': 'application/json,text/html;q=0.9,*/*;q=0.8',
    })
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            body = r.read().decode('utf-8', 'replace')
            return {'status': getattr(r, 'status', 200) or 200, 'body': body, 'error': None}
    except urllib.error.HTTPError as e:
        return {'status': int(e.code or 0), 'body': '', 'error': 'HTTP %s' % e.code}
    except Exception as e:  # URLError, timeout, ssl ...
        return {'status': 0, 'body': '', 'error': '%s: %s' % (type(e).__name__, str(e)[:160])}


def http_get_retry(url, timeout=25, attempts=3, wait=2.0, ua=UA, accept_lang='ja,en;q=0.8'):
    """일시 오류(타임아웃·5xx)은 wait 초 쉬고 최대 attempts 회 시도. 401/403/429 차단은 재시도 없이 그대로 반환."""
    r = None
    for k in range(attempts):
        r = http_get(url, timeout=timeout, ua=ua, accept_lang=accept_lang)
        if r['status'] == 200 and not looks_blocked_page(200, r['body']):
            return r
        if r['status'] in (401, 403, 429):
            return r
        if k < attempts - 1:
            time.sleep(wait)
    return r


def looks_blocked_page(status, body):
    if is_block_status(status):
        return True
    head = (body or '')[:3000].lower()
    return any(x in head for x in ('captcha', 'just a moment', 'access denied', 'cf-challenge', 'verify you are human'))


# ----------------------------------------------------------------------------- 환율
def fetch_fx(timeout=25):
    for name, url, extract in FX_SOURCES:
        r = http_get(url, timeout=timeout)
        if r['status'] != 200:
            continue
        try:
            val = float(extract(json.loads(r['body'])))
        except Exception:
            continue
        if not (FX_MIN <= val <= FX_MAX):
            continue
        return {'ok': True, 'rate': round(val, 6), 'source': name, 'error': None}
    return {'ok': False, 'rate': None, 'source': None, 'error': 'all fx sources failed'}


KREAM_PSA10_RE = re.compile(r'^PSA\s*10(\s*\(Card Ver\.\))?$')  # 'PSA 10' · 'PSA 10 (Card Ver.)' 만 허용('PSA 10 (EN)' 등 타언어·변형 거부, 부분 문자열 매칭 금지)


def _median(vals):
    s = sorted(vals)
    n = len(s)
    if n == 0:
        return None
    return s[n // 2] if n % 2 else (s[n // 2 - 1] + s[n // 2]) / 2.0


# ----------------------------------------------------------------------------- 스니커덩크
def snk_parse_sales_history(body):
    """sales-history(condition_id=22=PSA10) → PSA10 최저 판매호가(minPrice).
    history 에 PSA10 만 있지 않으면(다른 등급 혼입 포함) 구조 변경·오염으로 보고 None(호가 없음 0 과 구분)."""
    d = json.loads(body)
    hist = d.get('history')
    if isinstance(hist, list) and hist:
        conds = {str(h.get('condition') or '') for h in hist if isinstance(h, dict)}
        if conds != {'PSA10'}:
            return None
    mp = d.get('minPrice')
    if mp is None:
        return None
    try:
        mp = int(mp)
    except Exception:
        return None
    return mp if mp > 0 else 0


def snk_parse_trades(body):
    """trading-history → PSA10 · 1枚(단일) 체결 목록·최신 1건.
    · title == 'PSA10' 완전일치, label == '1枚' 만 단일 체결(2枚·7枚·10枚 등 묶음 제외)
    · 정렬: soldAt 내림차순(stable) — 동시각은 API 응답 순서가 앞선 항목을 최신으로 고정(가격순 정렬 금지)
    · soldAt(UTC) → KST(+9) 변환한 날짜 YY/MM/DD
    · trades 는 최대 20건까지만 오므로 trades_n == 20 이면 '이후 이력만 확인' 임을 구분한다."""
    d = json.loads(body)
    trades = d.get('trades')
    if not isinstance(trades, list):
        return None, 'trades_key_missing'
    out = {'trades_n': len(trades), 'psa10_n': 0, 'bundle_n': 0, 'no_label_n': 0,
           'singles_n': 0, 'latest': None, 'median_single': None, 'truncated20': len(trades) >= 20}
    singles = []
    for i, t in enumerate(trades):
        if not isinstance(t, dict) or t.get('title') != 'PSA10':
            continue
        out['psa10_n'] += 1
        lab = t.get('label')
        if lab is None:
            out['no_label_n'] += 1
            continue
        if str(lab).strip() != '1枚':
            out['bundle_n'] += 1  # 묶음(N枚) 제외
            continue
        try:
            price = int(t.get('price'))
        except Exception:
            continue
        sold = t.get('soldAt')
        if price <= 0 or not sold:
            continue
        singles.append({'price': price, 'soldAt': str(sold), 'idx': i})
    singles.sort(key=lambda x: x['soldAt'], reverse=True)  # stable: 동시각은 API 순서 유지
    out['singles_n'] = len(singles)
    if singles:
        lt = singles[0]
        kst_date = None
        try:
            dt = datetime.datetime.fromisoformat(lt['soldAt'].replace('Z', '+00:00'))
            kst_date = (dt + datetime.timedelta(hours=9)).strftime('%y/%m/%d')
        except Exception:
            pass
        out['latest'] = {'price': lt['price'], 'soldAt': lt['soldAt'], 'date': kst_date,
                         'same_sec_n': sum(1 for s in singles if s['soldAt'] == lt['soldAt']),
                         'same_sec_prices': [s['price'] for s in singles if s['soldAt'] == lt['soldAt']]}
        pool = [s['price'] for s in singles[:10]]
        if len(pool) >= 3:
            out['median_single'] = _median(pool)
    return out, None


# ----------------------------------------------------------------------------- 크림 (공개 페이지)
def _nuxt_hydrate(A, i, depth=0):
    if depth > 60:
        return None
    v = A[i]
    if isinstance(v, (str, int, float, bool)) or v is None:
        return v
    if isinstance(v, list):
        if v and isinstance(v[0], str):
            if v[0] in ('Reactive', 'ShallowReactive', 'Ref', 'ShallowRef', 'EmptyRef'):
                return _nuxt_hydrate(A, v[1], depth + 1)
            if v[0] == 'Date':
                return v[1]
            if v[0] in ('Set', 'Map'):
                return [_nuxt_hydrate(A, x, depth + 1) for x in v[1:]]
            return None
        return [_nuxt_hydrate(A, x, depth + 1) for x in v]
    if isinstance(v, dict):
        return {k: _nuxt_hydrate(A, val, depth + 1) for k, val in v.items()}
    return None


def kream_parse_page(html):
    """상품 페이지 HTML(__NUXT_DATA__) → PSA 10 · 일반배송 최근 체결(rn, rd)·구매입찰(bid).
    판매호가(ask)는 로그인 세션 영역이라 사용하지 않는다. 목록 최저가도 사용하지 않는다."""
    m = re.search(r'<script[^>]*id="__NUXT_DATA__"[^>]*>(.*?)</script>', html or '', re.S)
    if not m:
        return None, 'no_nuxt_data'
    try:
        A = json.loads(m.group(1))
    except Exception as e:
        return None, 'nuxt_json_error: %s' % str(e)[:80]
    th = None
    for k, v in enumerate(A):
        if isinstance(v, dict) and 'transaction_history' in v:
            try:
                o = _nuxt_hydrate(A, k)
            except Exception:
                o = None
            if isinstance(o, dict) and isinstance(o.get('transaction_history'), dict):
                th = o['transaction_history']
                break
    if not th:
        return None, 'no_transaction_history'
    out = {'rn': None, 'rd': None, 'bid': None, 'sales_n': 0, 'bids_n': 0, 'variant': None,
           'variants': [], 'sales_fast_n': 0, 'bids_fast_n': 0, 'sales_unknown_n': 0, 'bids_unknown_n': 0}
    # 옵션 등급 판정: ^PSA\s*10(\s*\(Card Ver\.\))?$  ('PSA 10' · 'PSA 10 (Card Ver.)' 만, 부분 문자열 매칭 금지)
    #  · 'PSA 9' · 'Ungraded A' · 'BRG 9 영문' 등은 제외
    #  · 「95점 새상품(창고보관)」 캐러셀은 transaction_history 와 별개 영역이라 여기서 읽지 않음(asks·rec 에 미사용)
    #  · 목록·상단 '최저 표시가'는 옵션 통합 최저가라 절대 사용하지 않음
    def _opt_name(x):
        return str(((x.get('product_option') or {}).get('name')) or '').strip()

    sales_items = ((th.get('sales') or {}).get('items') or [])
    bid_items = ((th.get('bids') or {}).get('items') or [])
    variants = sorted({_opt_name(s) for s in list(sales_items) + list(bid_items) if KREAM_PSA10_RE.match(_opt_name(s))})
    out['variants'] = variants
    if variants:
        opt_use = 'PSA 10' if 'PSA 10' in variants else variants[0]
        out['variant'] = None if opt_use == 'PSA 10' else opt_use
    else:
        opt_use = None
    # 최근 일반 체결: 옵션 일치 & is_immediate_delivery_item is False (빠른배송은 메인 제외)
    sales = []
    for s in sales_items:
        if opt_use is None or _opt_name(s) != opt_use:
            continue
        # 빠른배송 플래그는 'False' 명시된 행만 일반배송으로 통과(True=빠른배송, None·누락은 보수적으로 제외)
        flag = s.get('is_immediate_delivery_item')
        if flag is not False:
            if flag is True:
                out['sales_fast_n'] += 1
            else:
                out['sales_unknown_n'] += 1
            continue
        price = s.get('price')
        if not price or price <= 0:
            continue
        sales.append((str(s.get('date_created') or ''), int(price), s.get('date_created_display_text')))
    out['sales_n'] = len(sales)
    if sales:
        # date_created 내림차순 stable 정렬(동시각은 응답 순서 유지), 응답 순서를 믿지 않음
        sales.sort(key=lambda x: x[0], reverse=True)
        newest, price, disp = sales[0]
        out['rn'] = price
        rd = None
        try:
            dt = datetime.datetime.fromisoformat(newest.replace('Z', '+00:00'))
            dt = dt if dt.tzinfo else dt.replace(tzinfo=datetime.timezone.utc)
            rd = (dt + datetime.timedelta(hours=9)).strftime('%y/%m/%d')  # UTC → KST
        except Exception:
            mm = re.match(r'^(\d{2})/(\d{2})/(\d{2})$', str(disp or '').strip())
            if mm:
                rd = '%s/%s/%s' % (mm.group(1), mm.group(2), mm.group(3))
        out['rd'] = rd
    bids = []
    for s in bid_items:
        if opt_use is None or _opt_name(s) != opt_use:
            continue
        flag = s.get('is_immediate_delivery_item')
        if flag is not False:
            if flag is True:
                out['bids_fast_n'] += 1
            else:
                out['bids_unknown_n'] += 1
            continue
        price = s.get('price')
        if not price or price <= 0:
            continue
        bids.append(int(price))
    out['bids_n'] = len(bids)
    if bids:
        out['bid'] = max(bids)
    return out, None


def fetch_kream_card(pid, mode='auto', timeout=35, retry_wait=12.0):
    """직접 → 안 되면 translate 프록시. → (status, parsed|None, detail)
    status: ok | blocked | fail.  429 는 retry_wait 초 쉬었다가 같은 경로를 1회만 재시도."""
    tries = []
    if mode in ('auto', 'direct'):
        tries.append(('direct', KREAM_DIRECT.format(pid=pid)))
    if mode in ('auto', 'proxy'):
        tries.append(('proxy', KREAM_PROXY.format(pid=pid)))
    last = ('fail', None, 'not tried')
    for name, url in tries:
        for attempt in range(2):
            r = http_get(url, timeout=timeout, ua=UA_KO, accept_lang='ko-KR,ko;q=0.9')
            if r['status'] == 429 and attempt == 0:
                time.sleep(retry_wait)
                continue
            if r['status'] != 200:
                st = 'blocked' if (is_block_status(r['status']) or r['status'] >= 500) else 'fail'
                last = (st, None, '%s %s' % (name, r['error'] or ('HTTP %s' % r['status'])))
                break
            if looks_blocked_page(200, r['body']):
                last = ('blocked', None, '%s blocked page' % name)
                break
            if len(r['body']) < 50000:
                last = ('fail', None, '%s short page %d' % (name, len(r['body'])))
                break
            parsed, err = kream_parse_page(r['body'])
            if parsed is None:
                last = ('fail', None, '%s %s' % (name, err))
                break
            parsed['via'] = name
            return 'ok', parsed, None
    return last


# ----------------------------------------------------------------------------- 파생값·신호
def signal_of(c):
    rec = c.get('rec')
    ask = c.get('askSettle')
    tr = c.get('rn')
    bid = c.get('bid')
    if rec is None:
        return 'none'
    if ask and ask <= rec:
        return 'buy_ask'
    if tr and tr <= rec:
        return 'buy_trade'
    if ask and ask <= rec * 1.15:
        return 'near'
    if bid and bid > rec:
        return 'caution'
    if bid and bid <= rec:
        return 'bidok'
    return 'wait'


def recompute_derived(c, fx, today=None):
    """jpy/rn/ask/bid/rd/dataDate 기준으로 파생값을 공식대로 다시 계산한다."""
    tier = c.get('tier')
    tier_pct = int(c.get('tierPct') or TIER_PCT.get(tier, 70))
    c['tierPct'] = tier_pct
    if c.get('jpy') is not None:
        c['rate'] = round(tier_pct / 100.0, 2)
    else:
        c['rate'] = None  # jpy 없음 → 기존처럼 비움(merge_data_v23 동일)
    # 체결일 → days/recentOk
    #  · 기준일은 카드의 dataDate(값이 마지막으로 갱신된 KST 날짜)이고, dataDate 가 없을 때만 today.
    #  · merge_data_v23 과 동일하게 '체결일 ~ 카드 기준일' 경과일수를 유지한다. 값 변동이 없는 카드는 날짜가
    #    지나도 recentOk 가 자동으로 늘어나지 않음(의도된 동작 — 시간 경과 반영은 값이 갱신될 때만).
    if c.get('rd'):
        dd = parse_rd(c.get('rd'), c.get('dataDate') or today)
        if dd is not None:
            c['days'] = dd
            c['recentOk'] = bool(dd <= 60)
    jpy = c.get('jpy')
    old_snk = c.get('snkSettle')
    if jpy is not None and fx is not None:
        snk = int(round((jpy + 2500) * 1.035 * 1.10 * 1.01 * fx))
        c['snkSettle'] = snk
        c['snkExvat'] = int(round(jpy * fx / 1000.0) * 1000)
        rec_snk = (snk * tier_pct // 100) // 10000 * 10000
        c['recSnk'] = rec_snk
        rn = c.get('rn')
        if rn:
            cap = rn // 10000 * 10000
            c['rec'] = min(rec_snk, cap)
            c['capped'] = bool(cap < rec_snk)
        else:
            c['rec'] = rec_snk
            c['capped'] = False
        # cons: 기존 값이 공식값(snkSettle×70%)과 일치할 때만 갱신(수동 보수값은 보존)
        new_cons = (int(snk * 0.70) // 10000) * 10000
        if c.get('cons') is not None and old_snk:
            old_cons_formula = (int(old_snk * 0.70) // 10000) * 10000
            if int(c['cons']) == old_cons_formula:
                c['cons'] = new_cons
        elif c.get('cons') is None and c.get('group') == 'invest30' and tier == 'A':
            c['cons'] = new_cons
    ask = c.get('ask')
    if ask is not None and ask > 0:
        c['askSettle'] = int(round(ask * 1.03 + 3000))
    rec = c.get('rec')
    for fld, src in (('pctAsk', 'askSettle'), ('pctTrade', 'rn'), ('pctBid', 'bid')):
        val = c.get(src)
        c[fld] = round(val / rec * 100, 1) if (val and rec) else None
    c['sig'] = signal_of(c)
    return c


# ----------------------------------------------------------------------------- 이상치 격리
def _pa_release_ok(prev_pa, now_iso):
    """pendingAnomaly 해제 가능 시점: 최초 격리 시각(prev_pa['at'])에서 now_iso 까지
    6시간 이상 경과했거나 UTC 날짜가 바뀌었을 때만 True. (같은 날 재실행 2회로 바로 해제되는 것을 방지)"""
    prev_at = str((prev_pa or {}).get('at') or '')
    if not prev_at or not now_iso:
        return False
    if prev_at[:10] < str(now_iso)[:10]:
        return True
    try:
        a = datetime.datetime.fromisoformat(prev_at.replace('Z', '+00:00'))
        b = datetime.datetime.fromisoformat(str(now_iso).replace('Z', '+00:00'))
        if a.tzinfo is None:
            a = a.replace(tzinfo=datetime.timezone.utc)
        if b.tzinfo is None:
            b = b.replace(tzinfo=datetime.timezone.utc)
        return (b - a).total_seconds() >= PA_RELEASE_MIN_SEC
    except Exception:
        return False


def consider_field(card, field, new, src, now_iso, report, anomaly_pct, precheck=None, rule_src=None):
    """새 값 검토 → 'applied' | 'same' | 'isolated' | 'invalid' | 'cleared'
    · 직전값 대비 |변동률| > anomaly_pct 이면 덮어쓰지 않고 pendingAnomaly 로 격리('isolated')
    · precheck(new) 가 규칙명을 돌려주면(예: 'low_lt_half_jpy') 그것도 이상치로 격리
    · 값이 같으면 'same' (이전에 격리된 같은 필드가 정상값으로 돌아왔으면 해제하고 'cleared')
    · 같은 방향·비슷한 수준(±10%)의 이상치가 seen>=2 이고 '최초 격리 후 6시간 이상 경과(또는 날짜 변경)'일 때만
      정상 반영하고 anomalyLog 에 기록"""
    if new is None:
        return 'invalid'
    try:
        new = int(new)
    except Exception:
        return 'invalid'
    if new <= 0:
        return 'invalid'
    old = card.get(field)
    pa = dict(card.get('pendingAnomaly') or {})
    if old == new:
        if field in pa:
            pa.pop(field)
            if pa:
                card['pendingAnomaly'] = pa
            else:
                card.pop('pendingAnomaly', None)
            return 'cleared'
        return 'same'
    pct = None
    if old is not None and old > 0:
        pct = round((new - old) / old * 100.0, 1)
    rule = None
    if old is not None and old > 0 and abs(pct) > anomaly_pct:
        rule = 'change_gt_%spct' % (('%g' % anomaly_pct))
    if precheck is not None:
        try:
            pr = precheck(new)
        except Exception:
            pr = None
        if pr:
            rule = pr
    if rule:
        prev_pa = pa.get(field) if isinstance(pa.get(field), dict) else None
        seen = 1
        same_prev = False
        if prev_pa:
            prev_new = prev_pa.get('new')
            same_dir = (prev_pa.get('pct') is None and pct is None) or \
                       (prev_pa.get('pct') is not None and pct is not None and (prev_pa['pct'] > 0) == (pct > 0))
            close = prev_new and abs(new - prev_new) <= max(1, prev_new * 0.10)
            if same_dir and close:
                seen = int(prev_pa.get('seen', 1)) + 1
                same_prev = True
        if seen >= 2 and same_prev and _pa_release_ok(prev_pa, now_iso):
            # 같은 방향·비슷한 수준이 2회 연속 확인 + 최소 6시간 경과(또는 날짜 변경) → 정상 반영
            card[field] = new
            pa.pop(field, None)
            if pa:
                card['pendingAnomaly'] = pa
            else:
                card.pop('pendingAnomaly', None)
            report.setdefault('anomalyLog', []).append({'kid': card.get('kid'), 'field': field, 'src': src,
                                                        'prev': old, 'new': new, 'pct': pct, 'rule': rule,
                                                        'action': 'released(2회 연속 확인·최소 경과 충족)', 'at': now_iso})
            return 'applied'
        # 최초 격리 시각은 유지(first_at), 같은 이상치가 반복 확인된 마지막 시각은 lastAt
        first_at = prev_pa.get('at') if (same_prev and prev_pa.get('at')) else now_iso
        pa[field] = {'prev': old, 'new': new, 'pct': pct, 'src': src, 'rule': rule, 'seen': seen, 'at': first_at}
        if same_prev:
            pa[field]['lastAt'] = now_iso
        card['pendingAnomaly'] = pa
        report['anomalies'].append({'kid': card['kid'], 'name': card.get('name'), 'field': field,
                                    'prev': old, 'new': new, 'pct': pct, 'src': src,
                                    'rule': rule if not rule_src else '%s (%s)' % (rule, rule_src), 'seen': seen,
                                    'heldByTime': bool(seen >= 2 and same_prev)})
        return 'isolated'
    card[field] = new
    if field in pa:
        pa.pop(field)
        if pa:
            card['pendingAnomaly'] = pa
        else:
            card.pop('pendingAnomaly', None)
    return 'applied'


def first_value_precheck(field, card):
    """old is None 인 첫 값에만 적용하는 sanity precheck(오파싱·과도값 방어).
    이후 값(old 있음)에는 None 을 돌려 기존 ±45% 이상치 규칙만 따르게 한다."""
    def _precheck(price):
        if card.get(field) is not None:
            return None
        if price < KREAM_FIRST_MIN_KRW:
            return 'first_low_lt_%d' % KREAM_FIRST_MIN_KRW
        if price > KREAM_FIRST_MAX_KRW:
            return 'first_high_gt_%d' % KREAM_FIRST_MAX_KRW
        ask = card.get('ask')
        rn = card.get('rn')
        snk = card.get('snkSettle')
        if field == 'rn':
            if ask and (price > ask * 3 or price < ask * 0.2):
                return 'first_rn_out_of_3x_ask'
            if snk and (price > snk * 5 or price < snk * 0.1):
                return 'first_rn_out_of_5x_snk'
        elif field == 'bid':
            if ask and price > ask * 2:
                return 'first_bid_gt_2x_ask'
            if rn and price > rn * 3:
                return 'first_bid_gt_3x_rn'
            if snk and price > snk * 5:
                return 'first_bid_gt_5x_snk'
        return None
    return _precheck


# ----------------------------------------------------------------------------- 스냅샷·movers
def snap_of_cards(cards):
    out = {}
    for c in cards:
        out[str(c['kid'])] = [c.get(f) for f in SNAP_FIELDS]
    return out


def load_snapshot_file(path):
    try:
        d = json.load(open(path, encoding='utf-8'))
        if isinstance(d, dict) and isinstance(d.get('cards'), dict):
            return d
    except Exception:
        pass
    return None


def list_snapshots(snap_dir):
    out = []
    if not os.path.isdir(snap_dir):
        return out
    for name in os.listdir(snap_dir):
        m = re.match(r'^(\d{4}-\d{2}-\d{2})\.json$', name)
        if m:
            out.append((m.group(1), os.path.join(snap_dir, name)))
    out.sort()
    return out


def compute_movers(cards, base, today):
    """v16 빌드의 급등·락 10 계산과 동일. base = {date, source, cards:{kid:[rn,bid,jpy,rec,askSettle]}}."""
    idx = {f: i for i, f in enumerate(SNAP_FIELDS)}
    up, down = [], []
    compared = 0
    new = 0
    for c in cards:
        kid = str(c['kid'])
        if c.get('pendingAnomaly'):
            continue  # 이상치 격리 카드는 movers 제외
        p = (base.get('cards') or {}).get(kid)
        if not p:
            new += 1
            continue
        p_rec = p[idx['rec']] if len(p) > idx['rec'] else None
        p_ask = p[idx['askSettle']] if len(p) > idx['askSettle'] else None
        p_rn = p[idx['rn']] if len(p) > idx['rn'] else None
        cand = {}
        for kind, a, b in (('rec', p_rec, c.get('rec')), ('ask', p_ask, c.get('askSettle'))):
            if a and b and int(a) != int(b):
                cand[kind] = (int(a), int(b))
        if not (p_ask and c.get('askSettle')):
            if p_rn and c.get('rn') and int(p_rn) != int(c.get('rn')):
                cand['rn'] = (int(p_rn), int(c.get('rn')))
        if not cand:
            continue
        best = None
        for kind in ('rec', 'ask', 'rn'):  # |변동률| 최대 · 동률이면 추천가 → 판매 실결제 → 최근 체결
            if kind not in cand:
                continue
            a, b = cand[kind]
            pct = round((b - a) / a * 100.0, 1)
            if best is None or abs(pct) > abs(best['pct']):
                best = {'kid': kid, 'kind': kind, 'pct': pct, 'prev': a, 'now': b}
        if best is None:
            continue
        compared += 1
        if abs(best['pct']) < MOVERS_MIN_PCT:
            continue
        best['name'] = c['name']
        best['group'] = c['group']
        (up if best['pct'] > 0 else down).append(best)
    up.sort(key=lambda x: (-x['pct'], -(x['now'] - x['prev']), x['kid']))
    down.sort(key=lambda x: (x['pct'], -(x['prev'] - x['now']), x['kid']))
    prev_label = md_label(base.get('date'))
    cur_label = md_label(today)
    period = '%s → %s' % (prev_label, cur_label)
    note = ('%s 실제 변동 · 카드마다 추천가 · 판매 실결제(크림 최저 판매입찰) · 최근 체결 중 변동률이 큰 지표 하나로 비교'
            ' · |변동률| %.1f%% 이상 · 기간 중 새로 추가된 %d종 제외') % (period, MOVERS_MIN_PCT, new)
    return {
        'date': today,
        'prevDate': base.get('date'),
        'prevSource': base.get('source', ''),
        'prevLabel': prev_label,
        'dateLabel': cur_label,
        'period': period,
        'minPct': MOVERS_MIN_PCT,
        'compared': compared,
        'newCount': new,
        'note': note,
        'up': up[:MOVERS_TOP_N],
        'down': down[:MOVERS_TOP_N],
    }


def select_movers_base(cards, snaps, today, min_compared=MOVERS_MIN_COMPARED, max_days=MOVERS_LOOKBACK_DAYS):
    """v32: 급등·락 비교 기준일 선택 — '같은 기준일 스냅샷 하나'를 모든 카드에 똑같이 적용한다.
    · 오늘 파일(같은 날 재실행)은 제외하고 직전 날짜부터 거슬러 올라가며,
      그 기준일과 비교했을 때 유효 비교 표본(compute_movers 의 compared)이 min_compared 이상인
      '가장 최근 기준일'을 채택한다(하루 변동이 거의 없어 표본이 작으면 며칠 전 기준일로 넓힘).
    · 어느 후보도 min_compared 를 못 넘으면 가장 최근 날짜 스냅샷을 그대로 쓴다.
    · max_days 보다 오래된 스냅샷은 후보에서 뺀다. → (base_doc|None, mv|None)"""
    try:
        tdate = datetime.date.fromisoformat(str(today)[:10])
    except Exception:
        tdate = None
    cands = []
    for d, path in reversed(snaps):
        if d >= today:
            continue  # 오늘 파일은 비교 기준에서 제외
        if tdate is not None:
            try:
                if (tdate - datetime.date.fromisoformat(d)).days > max_days:
                    continue
            except Exception:
                pass
        base_doc = load_snapshot_file(path)
        if not base_doc or not isinstance(base_doc.get('cards'), dict) or not base_doc['cards']:
            continue
        base_doc['date'] = base_doc.get('date') or d
        cands.append(base_doc)
    if not cands:
        return None, None
    fallback = None
    for base_doc in cands:
        mv = compute_movers(cards, base_doc, today)
        if fallback is None:
            fallback = (base_doc, mv)
        if mv['compared'] >= min_compared:
            return base_doc, mv
    return fallback


# ----------------------------------------------------------------------------- 검산
def validate_doc(doc, orig_count, orig_jpy_n, orig_null=None, fx=None):
    errs = []
    if fx is None:
        fx = doc.get('fx')
    cards = doc.get('cards')
    if not isinstance(cards, list):
        return ['cards 배열 없음']
    if len(cards) != orig_count:
        errs.append('카드 수 변경 %d → %d (금지)' % (orig_count, len(cards)))
    if doc.get('count') != len(cards):
        errs.append('count(%s) ≠ len(cards)(%d)' % (doc.get('count'), len(cards)))
    kids, sids = set(), set()
    jpy_n = 0
    for c in cards:
        kid = str(c.get('kid') or '')
        if not kid or kid in kids:
            errs.append('kid 누락/중복: %r' % kid)
        kids.add(kid)
        if c.get('sid') in (None, ''):
            pass
        elif str(c['sid']) in sids:
            errs.append('sid 중복: %s' % c['sid'])
        else:
            sids.add(str(c['sid']))
        for k in ('name', 'group', 'tier', 'tierPct'):
            if c.get(k) in (None, ''):
                errs.append('%s 필수 필드 누락: %s' % (kid, k))
        jpy = c.get('jpy')
        if jpy is not None:
            jpy_n += 1
            if not isinstance(jpy, int) or jpy <= 0:
                errs.append('%s jpy 이상치: %r' % (kid, jpy))
                continue
            if jpy > 50000000:
                errs.append('%s jpy 범위 초과(>¥50,000,000): %d' % (kid, jpy))
            snk = c.get('snkSettle')
            if fx:
                exp_snk = int(round((jpy + 2500) * 1.035 * 1.10 * 1.01 * fx))
                tol = max(1000, int(round(exp_snk * SNK_SETTLE_TOL_PCT)))
                try:
                    snk_ok_val = (snk is not None) and abs(int(snk) - exp_snk) <= tol
                except Exception:
                    snk_ok_val = False
                if not snk_ok_val:
                    errs.append('%s snkSettle 공식 불일치: %r (fx %s 기대 %d ±%d)' % (kid, snk, fx, exp_snk, tol))
            tier_pct = int(c.get('tierPct') or 0)
            rec_snk = (snk * tier_pct // 100) // 10000 * 10000 if snk else None
            if snk is None or rec_snk != c.get('recSnk'):
                errs.append('%s recSnk 불일치: %r ≠ %r' % (kid, c.get('recSnk'), rec_snk))
            rn = c.get('rn')
            exp_rec = min(rec_snk, rn // 10000 * 10000) if rn else rec_snk
            if exp_rec != c.get('rec'):
                errs.append('%s rec 불일치: %r ≠ %r' % (kid, c.get('rec'), exp_rec))
            exp_cap = bool(rn and (rn // 10000 * 10000) < rec_snk)
            if exp_cap != bool(c.get('capped')):
                errs.append('%s capped 불일치: %r ≠ %r' % (kid, c.get('capped'), exp_cap))
            if c.get('ask') is not None and int(round(c['ask'] * 1.03 + 3000)) != c.get('askSettle'):
                errs.append('%s askSettle 불일치' % kid)
            rec = c.get('rec')
            for fld, src in (('pctAsk', 'askSettle'), ('pctTrade', 'rn'), ('pctBid', 'bid')):
                val = c.get(src)
                exp = round(val / rec * 100, 1) if (val and rec) else None
                if c.get(fld) != exp:
                    errs.append('%s %s 불일치: %r ≠ %r' % (kid, fld, c.get(fld), exp))
            if c.get('sig') != signal_of(c):
                errs.append('%s sig 불일치: %r ≠ %r' % (kid, c.get('sig'), signal_of(c)))
        if c.get('rn') is not None and (not isinstance(c['rn'], int) or c['rn'] < 0):
            errs.append('%s rn 이상치: %r' % (kid, c.get('rn')))
        if c.get('bid') is not None and (not isinstance(c['bid'], int) or c['bid'] < 0):
            errs.append('%s bid 이상치: %r' % (kid, c.get('bid')))
        if c.get('snkTradeJpy') is not None and (not isinstance(c['snkTradeJpy'], int) or c['snkTradeJpy'] <= 0):
            errs.append('%s snkTradeJpy 이상치: %r' % (kid, c.get('snkTradeJpy')))
    if jpy_n < orig_jpy_n:
        errs.append('jpy 보유 카드 감소 %d → %d' % (orig_jpy_n, jpy_n))
    # null 급증 가드: jpy/rn null 비율이 직전 대비 +10%p 이상 커지면 구조 변경·차단을 의심 → 커밋 보류
    if orig_null and cards:
        for fld in ('jpy', 'rn'):
            new_r = sum(1 for c in cards if c.get(fld) is None) / float(len(cards))
            old_r = orig_null.get(fld, 0.0)
            if new_r - old_r >= 0.10:
                errs.append('%s null 비율 급증 %.1f%% → %.1f%% (+%.1f%%p)' % (fld, old_r * 100, new_r * 100, (new_r - old_r) * 100))
    # movers 구조
    mv = doc.get('movers')
    if mv is not None:
        if not isinstance(mv, dict) or not isinstance(mv.get('up'), list) or not isinstance(mv.get('down'), list):
            errs.append('movers 구조 오류')
        elif len(mv['up']) > MOVERS_TOP_N or len(mv['down']) > MOVERS_TOP_N:
            errs.append('movers 개수 초과')
    # JSON 왕복
    try:
        blob = json.dumps(doc, ensure_ascii=False, separators=(',', ':'), allow_nan=False)
        if 'NaN' in blob or 'Infinity' in blob:
            errs.append('NaN/Infinity 문자열 발견')
        back = json.loads(blob)
        if len(back.get('cards', [])) != len(cards):
            errs.append('JSON 왕복 후 카드 수 불일치')
    except Exception as e:
        errs.append('JSON 직렬화 오류(allow_nan=False): %s' % str(e)[:120])
    return errs[:40]


# ----------------------------------------------------------------------------- 카드 선택
def select_window(cards, args, today):
    idxs = list(range(len(cards)))
    if args.only_stale:
        def stale_rank(i):
            c = cards[i]
            dd = c.get('dataDate') or ''
            chk = c.get('snkCheckedAt') or ''
            stale = (not c.get('jpy')) or dd < today or (not chk) or chk[:10] < today
            return 0 if stale else 1
        idxs = [i for i in idxs if stale_rank(i) == 0]
        idxs.sort(key=lambda i: ((cards[i].get('snkCheckedAt') or ''), (cards[i].get('dataDate') or ''), i))
    if args.offset:
        idxs = idxs[args.offset:]
    size = None
    if args.batch_size:
        size = args.batch_size
    if size is None:
        size = args.limit if args.limit else None
    if size is not None:
        idxs = idxs[:size]
    if args.limit and len(idxs) > args.limit:
        idxs = idxs[:args.limit]
    return idxs


def select_kream_window(cards, idxs, n):
    """윈도우 안에서 kreamCheckedAt 이 오래된(없는) 카드부터 n장."""
    ranked = sorted(idxs, key=lambda i: ((cards[i].get('kreamCheckedAt') or ''), i))
    return ranked[:n] if n else []


# ----------------------------------------------------------------------------- 메인
def main():
    ap = argparse.ArgumentParser(description='한·일 포카 시세표 자동 시세 갱신기')
    ap.add_argument('--data', default=DEFAULT_DATA, help='data.json 경로')
    ap.add_argument('--snapshots-dir', default=DEFAULT_SNAP_DIR, help='일자별 스냅샷 폴더')
    ap.add_argument('--catalog-map', default=DEFAULT_CATALOG, help='SNK catalogId 캐시 JSON')
    ap.add_argument('--report', help='결과 JSON 저장 경로')
    ap.add_argument('--dry-run', action='store_true', help='파일을 쓰지 않고 결과만 출력')
    ap.add_argument('--limit', type=int, help='이번 실행에서 처리할 최대 카드 수')
    ap.add_argument('--batch-size', type=int, help='이번 실행 배치 크기(윈도우)')
    ap.add_argument('--offset', type=int, default=0, help='시작 위치')
    ap.add_argument('--only-stale', action='store_true', help='갱신이 오래된 카드만 대상')
    ap.add_argument('--sources', default='fx,snk,kream', help='수행할 소스 (fx,snk,kream)')
    ap.add_argument('--kream-batch', type=int, default=30, help='한 실행에서 크림 조회할 최대 카드 수')
    ap.add_argument('--kream-mode', choices=['auto', 'direct', 'proxy'], default='auto')
    ap.add_argument('--sleep-min', type=float, default=1.0, help='요청 간 최소 대기(초)')
    ap.add_argument('--sleep-max', type=float, default=2.0, help='요청 간 최대 대기(초, 랜덤 jitter)')
    ap.add_argument('--kream-sleep-min', type=float, default=3.0, help='크림 요청 간 최소 대기(초)')
    ap.add_argument('--kream-sleep-max', type=float, default=5.0, help='크림 요청 간 최대 대기(초, 랜덤 jitter)')
    ap.add_argument('--timeout', type=float, default=25.0)
    ap.add_argument('--anomaly-pct', type=float, default=45.0, help='직전값 대비 이 %% 초과 변동은 격리')
    ap.add_argument('--circuit-fail', type=int, default=4, help='도메인별 연속 실패 허용 횟수')
    ap.add_argument('--snapshot-keep-days', type=int, default=30)
    ap.add_argument('--min-success-rate', type=float, default=SAFE_SUCCESS_RATE)
    args = ap.parse_args()

    started = utc_now()
    t0 = time.time()
    today = kst_today()
    now_iso = iso_z(started)
    sources = [s.strip() for s in args.sources.split(',') if s.strip()]

    if not os.path.exists(args.data):
        print('오류: data.json 없음: %s' % args.data, file=sys.stderr)
        return 2
    doc = json.load(open(args.data, encoding='utf-8'))
    cards = doc['cards']
    orig_count = len(cards)
    orig_jpy_n = sum(1 for c in cards if c.get('jpy'))
    orig_cards = json.loads(json.dumps(cards, ensure_ascii=False))
    orig_meaning = json.loads(json.dumps([{k: v for k, v in c.items() if k not in CHECKED_KEYS} for c in orig_cards], ensure_ascii=False))

    report = {
        'startedAt': now_iso, 'dryRun': bool(args.dry_run), 'window': 0, 'sources': sources,
        'fx': {'used': doc.get('fx'), 'previous': doc.get('fx'), 'fetched': None, 'source': None},
        'snk': {'attempted': 0, 'ok': 0, 'noListing': 0, 'failed': 0, 'blocked': 0, 'aborted': False,
                'jpyChanged': 0, 'tradeChanged': 0, 'tradeChecked': 0, 'tradeNoTrades': 0, 'tradeNoPsa10': 0,
                'tradeNoPsa10Trunc20': 0, 'tradeNoSingle': 0, 'tradeBundles': 0, 'tradeLabelMissing': 0},
        'anomalyLog': [],
        'kream': {'attempted': 0, 'ok': 0, 'failed': 0, 'blocked': 0, 'aborted': False,
                  'rnChanged': 0, 'bidChanged': 0, 'viaDirect': 0, 'viaProxy': 0, 'variantCards': 0},
        'priceChanged': False,
        'anomalies': [], 'failures': [], 'changedCards': 0, 'cardsChanged': [], 'movers': None,
        'sanity': {'ok': False, 'errors': []}, 'safe': True, 'changed': False, 'wouldChange': False,
        'snkAborted': False, 'kreamAborted': False, 'written': [],
    }

    fx = doc.get('fx')
    fx_prev = doc.get('fx')

    # ---------- 1) 환율
    if 'fx' in sources:
        fxr = fetch_fx(timeout=args.timeout)
        report['fx']['fetched'] = fxr
        if fxr['ok']:
            fx = fxr['rate']
            report['fx']['used'] = fx
            report['fx']['source'] = fxr['source']
        else:
            report['failures'].append({'source': 'fx', 'reason': fxr['error'] or 'fx fetch failed'})
    if fx is None:
        report['failures'].append({'source': 'fx', 'reason': 'fx 없음 — 파생값 재계산 불가'})
        print('오류: 환율을 구할 수 없고 data.json 에도 fx 가 없습니다.', file=sys.stderr)
        _finish(report, args, t0, started)
        return 2

    window = select_window(cards, args, today)
    report['window'] = len(window)
    widx = set(window)
    touched_uidx = set()     # 이번에 값이 갱신/변경된 카드 index
    snk_ok_uidx = set()

    def sleep_polite(lo=None, hi=None):
        lo = args.sleep_min if lo is None else lo
        hi = args.sleep_max if hi is None else hi
        lo, hi = min(lo, hi), max(lo, hi)
        if hi > 0:
            time.sleep(random.uniform(lo, hi))

    # ---------- 2) 스니커덩크
    catalog = {}
    catalog_dirty = False
    if os.path.exists(args.catalog_map):
        try:
            catalog = json.load(open(args.catalog_map, encoding='utf-8'))
        except Exception:
            catalog = {}
    if 'snk' in sources and window:
        consec_fail = 0
        consec_trade_fail = 0   # trading-history 전용 연속 실패 카운터(sales-history 와 별개)
        snk = report['snk']
        for pos, i in enumerate(window):
            c = cards[i]
            sid = str(c.get('sid') or '').strip()
            if not sid:
                continue
            if pos > 0:
                sleep_polite()
            snk['attempted'] += 1
            # (a) PSA10 최저 판매호가 — /v1/apparels/{sid}/sales-history?condition_id=22 (PSA10 전용 JSON)
            r = http_get_retry(SNK_SALES.format(sid=sid), timeout=args.timeout)
            if r['status'] != 200 or looks_blocked_page(r['status'], r['body']):
                snk['failed'] += 1
                if is_block_status(r['status']) or looks_blocked_page(r['status'], r['body']):
                    snk['blocked'] += 1
                consec_fail += 1
                report['failures'].append({'kid': c['kid'], 'sid': sid, 'source': 'snk', 'phase': 'sales-history',
                                           'status': r['status'], 'reason': r['error'] or 'blocked', 'pos': pos})
                if consec_fail >= args.circuit_fail or is_block_status(r['status']):
                    snk['aborted'] = True
                    report['failures'].append({'source': 'snk', 'reason': 'circuit breaker: 연속 실패 %d회 / %s' % (consec_fail, r['error'] or 'blocked')})
                    break
                continue
            try:
                mp = snk_parse_sales_history(r['body'])
            except Exception as e:
                mp = None
                report['failures'].append({'kid': c['kid'], 'sid': sid, 'source': 'snk', 'phase': 'parse-sales',
                                           'reason': str(e)[:100]})
            if mp is None:
                snk['failed'] += 1
                consec_fail += 1
                if consec_fail >= args.circuit_fail:
                    snk['aborted'] = True
                    report['failures'].append({'source': 'snk', 'reason': 'circuit breaker: 연속 파싱 실패 %d회' % consec_fail})
                    break
                continue
            consec_fail = 0
            snk['ok'] += 1
            snk_ok_uidx.add(i)
            changed_this = False
            if mp == 0:
                snk['noListing'] += 1  # PSA10 판매호가 없음(무매물) → 기존값 유지(0을 값으로 쓰지 않음)
            else:
                res = consider_field(c, 'jpy', mp, 'snk', now_iso, report, args.anomaly_pct)
                if res == 'applied':
                    changed_this = True
                    snk['jpyChanged'] += 1
                elif res == 'cleared':
                    changed_this = True
            c['snkCheckedAt'] = now_iso
            trade_abort = False
            # (b) 최근 PSA10 · 1枚(단일) 체결가 — /v3/products/{catalogId}/trading-history?range=all
            cat = catalog.get(sid)
            if not cat:
                sleep_polite()
                ra = http_get_retry(SNK_APPAREL.format(sid=sid), timeout=args.timeout)
                if ra['status'] == 200:
                    try:
                        cat = str(json.loads(ra['body']).get('productCatalogId') or '') or None
                    except Exception:
                        cat = None
                    if cat:
                        catalog[sid] = cat
                        catalog_dirty = True
                else:
                    report['failures'].append({'kid': c['kid'], 'sid': sid, 'source': 'snk', 'phase': 'apparel',
                                               'status': ra['status'], 'reason': ra['error'] or 'fail'})
            if cat:
                sleep_polite()
                rt = http_get_retry(SNK_TRADES.format(cat=cat), timeout=args.timeout)
                if rt['status'] != 200 or looks_blocked_page(rt['status'], rt['body']):
                    blocked_here = bool(is_block_status(rt['status']) or looks_blocked_page(rt['status'], rt['body']))
                    if blocked_here:
                        snk['blocked'] += 1
                    report['failures'].append({'kid': c['kid'], 'sid': sid, 'source': 'snk', 'phase': 'trading-history',
                                               'status': rt['status'], 'reason': rt['error'] or 'blocked'})
                    consec_trade_fail += 1
                    if blocked_here or consec_trade_fail >= args.circuit_fail:
                        # sales-history 와 동일: 401/403/429 차단 또는 연속 실패 → SNK 도메인 즉시 중단(기존값 보존)
                        snk['aborted'] = True
                        report['failures'].append({'source': 'snk',
                                                   'reason': 'circuit breaker: trading-history %s (%d회 연속 실패)' % (
                                                       rt['error'] or ('blocked page' if looks_blocked_page(rt['status'], rt['body']) else ('HTTP %s' % rt['status'])),
                                                       consec_trade_fail)})
                        trade_abort = True
                else:
                    try:
                        tr, terr = snk_parse_trades(rt['body'])
                    except Exception as e:
                        tr, terr = None, str(e)[:80]
                    if tr is None:
                        consec_trade_fail += 1
                        report['failures'].append({'kid': c['kid'], 'sid': sid, 'source': 'snk', 'phase': 'parse-trades',
                                                   'reason': terr or 'parse error'})
                        if consec_trade_fail >= args.circuit_fail:
                            snk['aborted'] = True
                            report['failures'].append({'source': 'snk',
                                                       'reason': 'circuit breaker: trading-history 파싱 실패 %d회' % consec_trade_fail})
                            trade_abort = True
                    else:
                        consec_trade_fail = 0
                        snk['tradeChecked'] += 1
                        lt = tr.get('latest')
                        if lt is None:
                            # 0건(무거래)과 '최근 20건 안에 PSA10 단일 체결 없음'을 구분 — '이력 없음'으로 단정하지 않음
                            if tr['trades_n'] == 0:
                                snk['tradeNoTrades'] += 1
                            elif tr['psa10_n'] == 0:
                                snk['tradeNoPsa10'] += 1
                                if tr.get('truncated20'):
                                    snk['tradeNoPsa10Trunc20'] += 1
                            elif tr['singles_n'] == 0:
                                snk['tradeNoSingle'] += 1
                                snk['tradeBundles'] += tr.get('bundle_n', 0)
                            else:
                                snk['tradeLabelMissing'] += tr.get('no_label_n', 0)
                        else:
                            old_date = c.get('snkTradeDate')
                            cmpv = rd_cmp(lt.get('date'), old_date) if (lt.get('date') and old_date) else None
                            if old_date and cmpv is not None and cmpv < 0:
                                pass  # 기존 체결일이 더 최신 → 유지
                            else:
                                jpy_ref = c.get('jpy')
                                med = tr.get('median_single')

                                def _precheck(price, _jpy=jpy_ref, _med=med):
                                    if _jpy and price < _jpy * 0.5:
                                        return 'low_lt_half_jpy'
                                    if _jpy and price > _jpy * 3:
                                        return 'high_gt_3x_jpy'
                                    if _med and price > _med * 3:
                                        return 'high_gt_3x_median'
                                    if _med and price < _med * 0.5:
                                        return 'low_lt_half_median'
                                    return None

                                res = consider_field(c, 'snkTradeJpy', lt['price'], 'snk', now_iso, report,
                                                     args.anomaly_pct, precheck=_precheck)
                                if res == 'applied':
                                    if lt.get('date'):
                                        c['snkTradeDate'] = lt['date']
                                    changed_this = True
                                    snk['tradeChanged'] += 1
                                elif res == 'cleared':
                                    changed_this = True
            if changed_this:
                c['dataDate'] = today
                touched_uidx.add(i)
            if trade_abort:
                break

    # ---------- 3) 크림 (공개 페이지)
    if 'kream' in sources and window:
        kream = report['kream']
        kw = select_kream_window(cards, window, args.kream_batch)
        consec_fail = 0
        for pos, i in enumerate(kw):
            c = cards[i]
            pid = str(c.get('kid') or '')
            if not pid:
                continue
            # 자리 양보: SNK 요청이 없었던 경우에도 크림 전용 대기
            if pos > 0:
                sleep_polite(args.kream_sleep_min, args.kream_sleep_max)
            kream['attempted'] += 1
            status, parsed, detail = fetch_kream_card(pid, mode=args.kream_mode, timeout=max(args.timeout, 30))
            if status != 'ok':
                kream['failed'] += 1
                if status == 'blocked':
                    kream['blocked'] += 1
                report['failures'].append({'kid': pid, 'source': 'kream', 'status': status, 'reason': detail})
                consec_fail += 1
                if status == 'blocked' or consec_fail >= args.circuit_fail:
                    kream['aborted'] = True
                    report['failures'].append({'source': 'kream',
                                               'reason': 'circuit breaker: %s (%d회 연속 실패)' % (detail, consec_fail)})
                    break
                continue
            consec_fail = 0
            kream['ok'] += 1
            if parsed.get('via') == 'proxy':
                kream['viaProxy'] += 1
            else:
                kream['viaDirect'] += 1
            c['kreamCheckedAt'] = now_iso
            changed_this = False
            if parsed.get('variant'):
                # 'PSA 10 (Card Ver.)' 같은 괄호 변형만 있는 상품 — 어떤 옵션 문자열인지 기록
                if c.get('kreamOpt') != parsed['variant']:
                    c['kreamOpt'] = parsed['variant']
                    changed_this = True
                kream['variantCards'] = kream.get('variantCards', 0) + 1
            # 최근 일반 체결(rn·rd): 기존 체결일보다 오래된 값이면 무시
            if parsed.get('rn'):
                old_date = c.get('rd')
                cmpv = rd_cmp(parsed.get('rd'), old_date) if (parsed.get('rd') and old_date) else None
                if not (old_date and cmpv is not None and cmpv < 0):
                    res = consider_field(c, 'rn', parsed['rn'], 'kream', now_iso, report, args.anomaly_pct,
                                         precheck=first_value_precheck('rn', c))
                    if res == 'applied':
                        if parsed.get('rd'):
                            c['rd'] = parsed['rd']
                        changed_this = True
                        kream['rnChanged'] += 1
                    elif res == 'cleared':
                        changed_this = True
            if parsed.get('bid'):
                res = consider_field(c, 'bid', parsed['bid'], 'kream', now_iso, report, args.anomaly_pct,
                                     precheck=first_value_precheck('bid', c))
                if res == 'applied':
                    changed_this = True
                    kream['bidChanged'] += 1
                elif res == 'cleared':
                    changed_this = True
            if changed_this:
                c['dataDate'] = today
                touched_uidx.add(i)

    # 회로 차단으로 중단된 소스가 있으면 최상위 요약에도 눈에 띄게 남긴다
    report['snkAborted'] = bool(report['snk']['aborted'])
    report['kreamAborted'] = bool(report['kream']['aborted'])

    # ---------- 4) 파생값 재계산 (값이 바뀐 카드 + 환율이 바뀌면 406종 전부)
    fx_changed = (fx != fx_prev)
    for i, c in enumerate(cards):
        if fx_changed or i in touched_uidx or (i in widx):
            recompute_derived(c, fx, today)

    # ---------- 5) 변경 카드 집계
    #  · values_changed(any)  : pendingAnomaly 기록 포함, data.json 에 쓰고 커밋할지
    #  · price_changed        : 실제 가격/파생값 변경 — updatedAt·source·movers·스냅샷은 이때만 갱신
    new_meaning = json.loads(json.dumps([{k: v for k, v in c.items() if k not in CHECKED_KEYS} for c in cards], ensure_ascii=False, allow_nan=False))
    changed_kids, price_kids = [], []
    for a, b in zip(orig_meaning, new_meaning):
        if a != b:
            changed_kids.append(b.get('kid'))
            a2 = {k: v for k, v in a.items() if k != 'pendingAnomaly'}
            b2 = {k: v for k, v in b.items() if k != 'pendingAnomaly'}
            if a2 != b2:
                price_kids.append(b.get('kid'))
    report['changedCards'] = len(changed_kids)
    report['cardsChanged'] = changed_kids[:80]
    report['priceChangedCards'] = len(price_kids)
    values_changed = bool(changed_kids) or (fx != fx_prev)
    price_changed = bool(price_kids) or (fx != fx_prev)
    report['priceChanged'] = bool(price_changed)

    # ---------- 6) movers + 스냅샷 (가격이 실제로 바뀐 경우에만 갱신)
    if price_changed:
        snaps = list_snapshots(args.snapshots_dir)
        # v32: 직전 날짜 표본이 작으면 며칠 전 같은 기준일까지 넓혀 고른다(기준일은 모든 카드 동일)
        base_doc, mv = select_movers_base(cards, snaps, today)
        if base_doc is None:
            # 스냅샷이 없으면 기존 movers 를 그대로 유지(비교 기준 없음)
            report['movers'] = {'kept': True, 'reason': '이전 날짜 스냅샷 없음'}
        else:
            doc['movers'] = mv
            report['movers'] = {'date': today, 'previousDate': base_doc.get('date'), 'compared': mv['compared'],
                                'newCount': mv['newCount'], 'up': len(mv['up']), 'down': len(mv['down']),
                                'upTop': mv['up'][:3], 'downTop': mv['down'][:3]}

    # ---------- 7) 문서 메타 + 검산
    if price_changed:
        doc['fx'] = fx
        if report['fx']['source'] or doc.get('fxSource') is None:
            doc['fxSource'] = report['fx']['source'] or doc.get('fxSource') or 'seed'
        doc['fxUpdatedAt'] = now_iso if (fx != fx_prev) else (doc.get('fxUpdatedAt') or now_iso)
        doc['updatedAt'] = iso_z(utc_now())
        stamp = kst_stamp()
        doc['source'] = '한·일 포카 시세표 v24.1 · 자동 갱신 update_prices.py · %s KST · %d종' % (stamp, len(cards))
        doc['updater'] = {
            'name': 'update_prices.py', 'lastRunAt': now_iso,
            'snk': {k: report['snk'][k] for k in ('attempted', 'ok', 'failed', 'blocked', 'aborted')},
            'kream': {k: report['kream'][k] for k in ('attempted', 'ok', 'failed', 'blocked', 'aborted')},
        }
    doc['count'] = len(cards)
    doc.setdefault('schema', 1)

    orig_null = {'jpy': (orig_count - orig_jpy_n) / orig_count if orig_count else 0.0,
                 'rn': sum(1 for c in orig_cards for _ in [0] if c.get('rn') is None) / orig_count if orig_count else 0.0}
    errs = validate_doc(doc, orig_count, orig_jpy_n, orig_null=orig_null, fx=fx)
    report['sanity'] = {'ok': not errs, 'errors': errs}

    # ---------- 8) 성공률 → safe
    snk, kream = report['snk'], report['kream']
    att = snk['attempted'] + kream['attempted']
    okn = snk['ok'] + kream['ok']
    rate = (okn / att) if att else 1.0
    snk_rate = (snk['ok'] / snk['attempted']) if snk['attempted'] else None
    kream_rate = (kream['ok'] / kream['attempted']) if kream['attempted'] else None
    safe = (rate >= args.min_success_rate) and (snk_rate is None or snk_rate >= args.min_success_rate)
    report['success'] = {'overallRate': round(rate, 3), 'snkRate': None if snk_rate is None else round(snk_rate, 3),
                         'kreamRate': None if kream_rate is None else round(kream_rate, 3), 'minRate': args.min_success_rate}
    report['safe'] = bool(safe)
    # changed(GITHUB_OUTPUT·커밋 조건)는 실제 쓰기 조건과 같아야 한다: safe=False 로 쓰기를 보류하면 changed=False
    would_change = bool(values_changed and report['sanity']['ok'])
    report['wouldChange'] = would_change          # 성공률(safe)과 무관한 '값 변경 있음' (참고용)
    report['changed'] = bool(would_change and safe)

    # ---------- 9) 쓰기 (원자적: tmp → os.replace, NaN 금지, 검증 후 교체)
    if (not args.dry_run) and values_changed and report['sanity']['ok'] and safe:
        try:
            blob = json.dumps(doc, ensure_ascii=False, separators=(',', ':'), allow_nan=False)
            json.loads(blob)  # 왕복 확인
        except Exception as e:
            report['sanity'] = {'ok': False, 'errors': ['JSON 직렬화 실패: %s' % str(e)[:120]]}
            report['changed'] = False
            report['failures'].append({'source': 'commit', 'reason': 'JSON 직렬화 실패(NaN/Infinity 포함 의심) → 쓰기 보류'})
            _finish(report, args, t0, started)
            return 0
        tmp = args.data + '.tmp'
        with open(tmp, 'w', encoding='utf-8') as f:
            f.write(blob)
        os.replace(tmp, args.data)
        report['written'].append(args.data)
        if price_changed:
            # 오늘 스냅샷(일자별 1개, 덮어쓰기; {kid:[rn,bid,jpy,rec,askSettle]}) + 롤링 정리
            os.makedirs(args.snapshots_dir, exist_ok=True)
            snap = {'date': today, 'source': doc.get('source', ''), 'createdAt': now_iso, 'cards': snap_of_cards(cards)}
            sp = os.path.join(args.snapshots_dir, '%s.json' % today)
            with open(sp, 'w', encoding='utf-8') as f:
                json.dump(snap, f, ensure_ascii=False, separators=(',', ':'), allow_nan=False)
            report['written'].append(sp)
            try:
                keep_from = (datetime.date.fromisoformat(today) - datetime.timedelta(days=args.snapshot_keep_days)).isoformat()
                for d, path in list_snapshots(args.snapshots_dir):
                    if d < keep_from:
                        os.remove(path)
            except Exception as e:
                report['failures'].append({'source': 'snapshot', 'reason': 'rolling cleanup: %s' % str(e)[:80]})
    elif (not args.dry_run) and values_changed and not safe:
        report['failures'].append({'source': 'commit', 'reason': '성공률 %.1f%% < %.0f%% → 자동 커밋 보류' % (rate * 100, args.min_success_rate * 100)})
    elif (not args.dry_run) and values_changed and not report['sanity']['ok']:
        report['failures'].append({'source': 'commit', 'reason': '검산 실패 → 쓰기 보류'})

    # catalog 캐시는 가격 변동·쓰기 게이트와 무관하게 새로 확보했으면 저장(값 변경 없는 날에도 유지)
    if (not args.dry_run) and catalog_dirty:
        try:
            with open(args.catalog_map, 'w', encoding='utf-8') as f:
                json.dump(catalog, f, ensure_ascii=False, sort_keys=True, indent=0, allow_nan=False)
            report['written'].append(args.catalog_map)
        except Exception as e:
            report['failures'].append({'source': 'catalog', 'reason': str(e)[:80]})

    _finish(report, args, t0, started)
    return 0


def _finish(report, args, t0, started):
    ended = utc_now()
    report['finishedAt'] = iso_z(ended)
    report['durationSec'] = round(time.time() - t0, 1)
    if args.report:
        try:
            os.makedirs(os.path.dirname(os.path.abspath(args.report)), exist_ok=True)
            with open(args.report, 'w', encoding='utf-8') as f:
                json.dump(report, f, ensure_ascii=False, indent=1, allow_nan=False)
        except Exception as e:
            print('리포트 저장 실패: %s' % e, file=sys.stderr)
    out = os.environ.get('GITHUB_OUTPUT')
    if out:
        try:
            with open(out, 'a', encoding='utf-8') as f:
                f.write('changed=%s\n' % ('true' if report.get('changed') else 'false'))
                f.write('safe=%s\n' % ('true' if report.get('safe') else 'false'))
                f.write('sanity=%s\n' % ('true' if report.get('sanity', {}).get('ok') else 'false'))
                f.write('changed_cards=%s\n' % report.get('changedCards', 0))
                f.write('duration=%s\n' % report.get('durationSec', 0))
        except Exception:
            pass
    # 간단 요약(로그)
    snk = report.get('snk', {})
    kr = report.get('kream', {})
    print('== update_prices %s %s ==' % ('[dry-run]' if report.get('dryRun') else '', report.get('finishedAt')))
    print('fx: %s (prev %s, src %s)' % (report.get('fx', {}).get('used'), report.get('fx', {}).get('previous'), report.get('fx', {}).get('source')))
    print('window=%s changedCards=%s priceChangedCards=%s changed=%s wouldChange=%s priceChanged=%s safe=%s sanity=%s snkAborted=%s kreamAborted=%s %.1fs' % (
        report.get('window'), report.get('changedCards'), report.get('priceChangedCards'), report.get('changed'),
        report.get('wouldChange'), report.get('priceChanged'), report.get('safe'),
        'ok' if report.get('sanity', {}).get('ok') else 'FAIL', report.get('snkAborted'), report.get('kreamAborted'),
        report.get('durationSec', 0)))
    if report.get('kreamAborted'):
        print('⚠ kreamAborted: 크림 회로 차단으로 조회 중단 — 크림 값은 기존값 유지')
    if report.get('snkAborted'):
        print('⚠ snkAborted: 스니커덩크 회로 차단으로 조회 중단 — 해당 값은 기존값 유지')
    print('snk: attempted=%s ok=%s noListing=%s failed=%s blocked=%s aborted=%s | jpyChanged=%s tradeChanged=%s tradeChecked=%s (noTrades=%s noPsa10=%s[trunc20=%s] noSingle=%s bundles=%s labelMissing=%s)' % (
        snk.get('attempted'), snk.get('ok'), snk.get('noListing'), snk.get('failed'), snk.get('blocked'),
        snk.get('aborted'), snk.get('jpyChanged'), snk.get('tradeChanged'), snk.get('tradeChecked'),
        snk.get('tradeNoTrades'), snk.get('tradeNoPsa10'), snk.get('tradeNoPsa10Trunc20'), snk.get('tradeNoSingle'),
        snk.get('tradeBundles'), snk.get('tradeLabelMissing')))
    print('kream: attempted=%s ok=%s failed=%s blocked=%s aborted=%s | rnChanged=%s bidChanged=%s variantCards=%s direct=%s proxy=%s' % (
        kr.get('attempted'), kr.get('ok'), kr.get('failed'), kr.get('blocked'), kr.get('aborted'),
        kr.get('rnChanged'), kr.get('bidChanged'), kr.get('variantCards'), kr.get('viaDirect'), kr.get('viaProxy')))
    if report.get('success'):
        s = report['success']
        print('success: overall=%s snk=%s kream=%s (min %s)' % (s.get('overallRate'), s.get('snkRate'), s.get('kreamRate'), s.get('minRate')))
    if report.get('movers') and not report['movers'].get('kept'):
        m = report['movers']
        print('movers: prev=%s compared=%s new=%s up=%s down=%s' % (m.get('previousDate'), m.get('compared'), m.get('newCount'), m.get('up'), m.get('down')))
    if report.get('anomalies'):
        print('anomalies(%d): %s' % (len(report['anomalies']), json.dumps(report['anomalies'][:10], ensure_ascii=False)))
    if report.get('anomalyLog'):
        print('anomalyLog(%d): %s' % (len(report['anomalyLog']), json.dumps(report['anomalyLog'][:5], ensure_ascii=False)))
    if report.get('sanity', {}).get('errors'):
        print('sanity errors: %s' % json.dumps(report['sanity']['errors'][:10], ensure_ascii=False))
    if report.get('failures'):
        print('failures(%d): %s' % (len(report['failures']), json.dumps(report['failures'][:6], ensure_ascii=False)))
    if report.get('written'):
        print('written: %s' % report['written'])


if __name__ == '__main__':
    sys.exit(main())
