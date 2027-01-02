#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""한·일 포카 시세표 — KR(한글판)/EN(북미판) 자동 시세 갱신기 v31 (Python 표준 라이브러리만 · AI 토큰 0)

대상 파일
  · data_kr.json : 한글판 PSA 10 — 크림(KREAM) 일반배송(빠른배송·PSA 9 이하 제외)
  · data_en.json : 북미판 PSA 10 — 크림(KREAM) 일반배송 + eBay BIN 최저가 실착지

갱신 항목
  KR/EN 공통(크림 공개 상품 페이지 · translate.goog 경유)
    - __NUXT_DATA__ transaction_history → PSA 10 일반배송(is_immediate_delivery_item == false)만 사용
      · 최근 체결(rn·rd) : 최신 PSA10 일반배송 체결가·날짜      (목록 앞 5건 안에 있을 때만 갱신)
      · 구매입찰(bid)     : PSA10 일반배송 최고 구매입찰          (앞 5건 안에 있을 때만 갱신)
      · 판매입찰(ask·ask2): PSA10 일반배송 최저·2호가            (앞 5건 안에 있을 때만 갱신, 없으면 기존값 보존)
      · 'PSA 10 (Pack Ver.)' 옵션은 제외, 빠른배송(is_immediate_delivery_item=true) 제외
      · 비로그인 공개 페이지만 사용하므로 일반배송 판매입찰 전체 목록은 보이지 않을 수 있음 → 기존값 보존
  EN 추가(eBay BIN)
    - eBay 검색을 translate.goog 로 조회, 즉시구매(BIN)·PSA 10·영문판·해당 카드만 제목 매칭으로 골라
      미국(United States) 판매자 최저가(가격+배송비) 1건 → ebayItemId/ebayUrl/ebayMinUsd/ebayShipUsd
    - eBay 실착지 = (BIN가 + 미국 배송비) + ($200 초과 시 부가세 10%) → ×1.01 해외결제 수수료 → 원화(USD/KRW)
  환율
    - 1USD→KRW : open.er-api.com/v6/latest/USD (실패 시 api.frankfurter.dev/v1/latest?base=USD&symbols=KRW)
  파생값(추천가)
    - KR : rec = floor(rn × 등급비율 / 100) → 1만 원 내림   (A 90% · B 85% · C 80%)
    - EN : recEbay = floor(eBay 실착지 × 등급비율 / 100) → 1만 원 내림, rec = min(recEbay, rn 1만 원 내림)
    - askSettle = round(ask × 1.03 + 3,000), pctAsk/pctTrade/pctBid, sig(buy_ask/near/bidok/wait)

안전장치
  · 도메인별 연속 실패 --circuit-fail 회(기본 4) → 해당 도메인 즉시 중단(나머지 카드 기존값 유지)
  · 직전값 대비 |변동률| > --anomaly-pct(기본 45%) → 덮어쓰지 않고 pendingAnomaly 로 격리(리포트)
  · 성공률 70% 미만이면 safe=false → 워크플로가 커밋을 건너뜀
  · 값이 실제로 바뀐 것이 없으면 changed=false → 파일을 쓰지 않음(빈 커밋 방지)
  · JSON 왕복·필수 필드·추천가 공식 검산(sanity), 카드 수 감소 금지

사용 예
  python3 scripts/update_prices_kren.py --dry-run --limit 3
  python3 scripts/update_prices_kren.py --report /tmp/kren_report.json
"""
import argparse
import datetime
import json
import os
import re
import sys
import time
import urllib.error
import urllib.parse
import urllib.request

HERE = os.path.dirname(os.path.abspath(__file__))
REPO_ROOT = os.path.dirname(HERE)
DEFAULT_KR = os.path.join(REPO_ROOT, 'data_kr.json')
DEFAULT_EN = os.path.join(REPO_ROOT, 'data_en.json')

UA = ('Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 '
      '(KHTML, like Gecko) Chrome/139.0.0.0 Safari/537.36')
TZ_KST = datetime.timezone(datetime.timedelta(hours=9))
TIER_PCT = {'A': 90, 'B': 85, 'C': 80}
FX_SOURCES = [
    ('open.er-api.com', 'https://open.er-api.com/v6/latest/USD', lambda d: d['rates']['KRW']),
    ('api.frankfurter.dev', 'https://api.frankfurter.dev/v1/latest?base=USD&symbols=KRW', lambda d: d['rates']['KRW']),
]
FX_MIN, FX_MAX = 500.0, 3000.0
KREAM_TMPL = 'https://kream-co-kr.translate.goog/products/{kid}?_x_tr_sl=auto&_x_tr_tl=en&_x_tr_hl=ko'
EBAY_TMPL = ('https://www-ebay-com.translate.goog/sch/i.html?_nkw={q}&LH_BIN=1&_sop=15'
             '&_x_tr_sl=auto&_x_tr_tl=en&_x_tr_hl=ko')
EBAY_EXCLUDE = [r'not\s*psa', r'psa\s*10\s*\?', r'worthy', r'crossover', r'beckett', r'\braw\b',
                r'japanese', r'jpn', r'korean', r'portuguese', r'spanish', r'german', r'french',
                r'italian', r'simplified', r'traditional', r'thai', r'indonesian', r'reprint',
                r'proxy', r'custom', r'pack\s*art', r'no\s*back', r'sticker', r'metal', r'\blot\b',
                r'bgs', r'cgc', r'psa\s*9', r'psa\s*8', r'psa\s*7']


class Breaker:
    """도메인별 연속 실패 서킷 브레이커."""
    def __init__(self, fail_limit):
        self.fail_limit = fail_limit
        self.state = {}

    def allow(self, dom):
        return not self.state.get(dom, {}).get('open')

    def ok(self, dom):
        self.state[dom] = {'fails': 0, 'open': False}

    def fail(self, dom):
        s = self.state.setdefault(dom, {'fails': 0, 'open': False})
        s['fails'] += 1
        if s['fails'] >= self.fail_limit:
            s['open'] = True
        return s['open']


def http_get(url, timeout=45, retries=2, sleep=1.5):
    last = None
    for i in range(retries + 1):
        try:
            req = urllib.request.Request(url, headers={
                'User-Agent': UA,
                'Accept-Language': 'ko-KR,ko;q=0.9,en;q=0.8',
                'Accept': 'text/html,application/json;q=0.9,*/*;q=0.8',
            })
            with urllib.request.urlopen(req, timeout=timeout) as r:
                return r.read().decode('utf-8', 'replace')
        except Exception as e:  # noqa: BLE001
            last = e
            code = getattr(e, 'code', None)
            if code in (401, 403, 429):
                break
            time.sleep(sleep * (i + 1))
    raise last if last else RuntimeError('http_get failed')


def hyd(A, i, depth=0):
    if depth > 60:
        return None
    v = A[i]
    if isinstance(v, (str, int, float, bool)) or v is None:
        return v
    if isinstance(v, list):
        if v and isinstance(v[0], str):
            if v[0] in ('Reactive', 'ShallowReactive', 'Ref', 'ShallowRef', 'EmptyRef'):
                return hyd(A, v[1], depth + 1)
            if v[0] == 'Date':
                return v[1]
            if v[0] in ('Set', 'Map'):
                return [hyd(A, x, depth + 1) for x in v[1:]]
            return None
        return [hyd(A, x, depth + 1) for x in v]
    if isinstance(v, dict):
        return {k: hyd(A, val, depth + 1) for k, val in v.items()}
    return None


def is_psa10_general(opt, imm):
    u = str(opt or '').upper().strip()
    if 'PACK VER' in u:
        return False
    return u.startswith('PSA 10') and not bool(imm)


def parse_kream_html(html):
    """상품 페이지 __NUXT_DATA__ → PSA10 일반배송 sales / asks / bids."""
    out = {'sales': [], 'asks': [], 'bids': []}
    m = re.search(r'<script[^>]*id="__NUXT_DATA__"[^>]*>(.*?)</script>', html, re.S)
    if not m:
        raise ValueError('no __NUXT_DATA__')
    A = json.loads(m.group(1))
    th = None
    for k, v in enumerate(A):
        if isinstance(v, dict) and 'transaction_history' in v:
            o = hyd(A, k)
            th = o.get('transaction_history')
            break
    if not th:
        raise ValueError('no transaction_history')
    for sec in ('sales', 'asks', 'bids'):
        for s in ((th.get(sec) or {}).get('items') or []):
            opt = (s.get('product_option') or {}).get('name', '')
            imm = s.get('is_immediate_delivery_item')
            if not is_psa10_general(opt, imm):
                continue
            price = s.get('price')
            if not isinstance(price, (int, float)) or price <= 0:
                continue
            rec = {'price': int(price), 'date': s.get('date_created'), 'dt': s.get('date_created_display_text')}
            out[sec].append(rec)
    return out


def kream_date_kst(date_iso, fallback_dt=None):
    """date_created(ISO UTC) → 'YY/MM/DD' (KST)."""
    if date_iso:
        try:
            s = str(date_iso).replace('Z', '+00:00')
            d = datetime.datetime.fromisoformat(s)
            if d.tzinfo is None:
                d = d.replace(tzinfo=datetime.timezone.utc)
            k = d.astimezone(TZ_KST)
            return k.strftime('%y/%m/%d')
        except Exception:  # noqa: BLE001
            pass
    if fallback_dt:
        m = re.search(r'(\d{2})/(\d{2})/(\d{2})', str(fallback_dt))
        if m:
            return m.group(0)
    return None


def parse_ebay_html(html):
    out = []
    blocks = html.split('su-card-container__content')
    for b in blocks[1:]:
        b = b[:9000]
        m = re.search(r'class="s-card__title">\s*<span[^>]*>(.*?)</span>', b, re.S)
        if not m:
            continue
        title = re.sub(r'<[^>]+>', '', m.group(1))
        title = (title.replace('&amp;', '&').replace('&#39;', "'").replace('&quot;', '"')
                 .replace('&lt;', '<').replace('&gt;', '>')).strip()
        pm = re.search(r's-card__price[^>]*>(.*?)</span>', b, re.S)
        price = re.sub(r'<[^>]+>', '', pm.group(1)).strip() if pm else ''
        im = re.search(r'/itm/(\d{12})', b)
        iid = im.group(1) if im else ''
        txt = re.sub(r'\s+', ' ', re.sub(r'<[^>]+>', ' | ', b))
        ship = re.search(r'\+?\$([\d.,]+) (?:delivery|shipping)', txt)
        if ship:
            shipv = float(ship.group(1).replace(',', ''))
        elif ('Free delivery' in txt or 'Free International Shipping' in txt or 'Free shipping' in txt):
            shipv = 0.0
        else:
            shipv = None
        loc = re.search(r'Located in ([A-Za-z .]+)', txt)
        out.append({'id': iid, 'title': title, 'price': price, 'ship': shipv,
                    'loc': loc.group(1).strip() if loc else ''})
    return out


def ebay_main_and_num(card):
    name = str(card.get('name') or '')
    code = str(card.get('code') or '')
    main = re.match(r'[A-Za-z]+', name)
    main = main.group(0).lower() if main else ''
    parts = code.split()
    num = parts[1].split('/')[0] if len(parts) > 1 else ''
    return main, num


def pick_ebay(listings, card):
    main, num = ebay_main_and_num(card)
    name_l = str(card.get('name') or '').lower()
    ok = {}
    for r in listings:
        tl = r['title'].lower()
        if not r['id'] or not r['title']:
            continue
        if main and main not in tl:
            continue
        if num and num not in tl:
            continue
        if 'grey felt' in name_l and not ('grey felt' in tl or 'van gogh' in tl):
            continue
        if any(re.search(p, tl) for p in EBAY_EXCLUDE):
            continue
        if 'psa 10' not in tl and 'psa10' not in tl:
            continue
        pm = re.search(r'\$([\d,]+(?:\.\d+)?)', r['price'] or '')
        if not pm:
            continue
        usd = float(pm.group(1).replace(',', ''))
        if usd <= 20 or usd > 30000:
            continue
        r2 = dict(r)
        r2['usd'] = usd
        ok.setdefault(r['id'], r2)
    rows = sorted(ok.values(), key=lambda x: x['usd'] + (x['ship'] or 0))
    us = [x for x in rows if x['loc'] == 'United States' and x['ship'] is not None]
    best = (us or [x for x in rows if x['ship'] is not None] or rows or [None])[0]
    return best


def floor10k(v):
    return int(v) // 10000 * 10000


def anomaly(prev, new, pct_limit):
    if prev in (None, 0) or new in (None, 0):
        return False
    return abs((float(new) - float(prev)) / float(prev)) * 100.0 > pct_limit


def apply_guard(card, field, new, anomalies, pct_limit, tag):
    """이상치면 적용하지 않고 격리 기록."""
    if new is None:
        return False
    prev = card.get(field)
    if anomaly(prev, new, pct_limit):
        anomalies.append({'kid': card.get('kid'), 'edition': tag, 'field': field, 'prev': prev, 'new': new,
                          'pct': round((float(new) - float(prev)) / float(prev) * 100.0, 1)})
        return False
    return True


def recompute(card, fx_usd):
    """파생값(askSettle·rec·pct·sig·recBasis) 재계산 (build 스크립트와 동일 공식)."""
    pct = TIER_PCT.get(card.get('tier') or 'B', 85)
    card['tierPct'] = pct
    ask = card.get('ask')
    rn = card.get('rn')
    bid = card.get('bid')
    if ask:
        card['askSettle'] = round(ask * 1.03 + 3000)
    else:
        card['askSettle'] = None
    if card.get('lang') == 'kr':
        rec = floor10k(rn * pct // 100) if rn else None
        card['rec'] = rec
        if rec and rn:
            card['recBasis'] = ('크림 최근 일반 체결 %s원 × %d%% (%s급) = %s원 → 1만 원 내림 %s원'
                                % (format(rn, ','), pct, card.get('tier'), format(rn * pct // 100, ','), format(rec, ',')))
    elif card.get('lang') == 'en':
        usd = card.get('ebayMinUsd')
        ship = card.get('ebayShipUsd') or 0
        landedKrw = card.get('ebayLandedKrw')
        if usd is not None and landedKrw:
            base = float(usd) + float(ship)
            vat = round(base * 0.10, 2) if base > 200 else 0.0
            landedUsd = round(base + vat, 2)
            card['ebayLandedUsd'] = landedUsd
            card['ebayLandedKrw'] = round(landedUsd * 1.01 * fx_usd) if fx_usd else landedKrw
            landedKrw = card['ebayLandedKrw']
        recE = floor10k(landedKrw * pct // 100) if landedKrw else None
        recRn = floor10k(rn) if rn else None
        rec = min(recE, recRn) if (recE is not None and recRn is not None) else (recE if recE is not None else recRn)
        card['rec'] = rec
        card['capped'] = bool(recE is not None and recRn is not None and recRn < recE)
        if landedKrw:
            basis = ('eBay 실착지 %s원 × %d%% (%s급) = %s원 → 1만 원 내림 %s원'
                     % (format(landedKrw, ','), pct, card.get('tier'), format(landedKrw * pct // 100, ','), format(recE or 0, ',')))
            if card['capped']:
                basis += ' · 크림 최근 일반 체결 %s원 상한 적용 → %s원' % (format(rn, ','), format(rec, ','))
            elif rn:
                basis += ' · 크림 최근 일반 체결 %s원보다 낮아 상한 미적용' % format(rn, ',')
            else:
                basis += ' · 크림 체결 기록 없음(상한 없음)'
            card['recBasis'] = basis
    rec = card.get('rec')
    askSettle = card.get('askSettle')
    card['pctAsk'] = round(askSettle / rec * 100, 1) if askSettle and rec else None
    card['pctTrade'] = round(rn / rec * 100, 1) if rn and rec else None
    card['pctBid'] = round(bid / rec * 100, 1) if bid and rec else None
    if card['pctAsk'] is not None:
        card['sig'] = 'buy_ask' if card['pctAsk'] <= 100 else ('near' if card['pctAsk'] <= 115 else 'wait')
    elif card['pctBid'] is not None:
        card['sig'] = 'bidok' if card['pctBid'] <= 100 else 'wait'
    else:
        card['sig'] = 'wait'
    card['recentOk'] = False


def main():
    ap = argparse.ArgumentParser(description='한·일 포카 시세표 KR/EN 자동 갱신')
    ap.add_argument('--kr', default=DEFAULT_KR)
    ap.add_argument('--en', default=DEFAULT_EN)
    ap.add_argument('--dry-run', action='store_true', help='파일을 쓰지 않고 점검만')
    ap.add_argument('--limit', type=int, default=0, help='판본별 처리할 최대 카드 수(0=전체)')
    ap.add_argument('--circuit-fail', type=int, default=4, help='도메인 연속 실패 시 중단 횟수')
    ap.add_argument('--anomaly-pct', type=float, default=45.0, help='이 값(%%) 넘는 변동은 격리')
    ap.add_argument('--min-rate', type=float, default=0.70, help='최소 성공률')
    ap.add_argument('--report', default='', help='리포트 JSON 경로')
    args = ap.parse_args()

    t0 = time.time()
    started = datetime.datetime.now(TZ_KST).replace(microsecond=0).isoformat()
    rep = {'startedAt': started, 'dryRun': bool(args.dry_run), 'fx': {},
           'kr': {'attempted': 0, 'ok': 0, 'failed': 0, 'blocked': 0, 'aborted': 0,
                  'rnChanged': 0, 'bidChanged': 0, 'askChanged': 0},
           'en': {'attempted': 0, 'ok': 0, 'failed': 0, 'blocked': 0, 'aborted': 0,
                  'rnChanged': 0, 'bidChanged': 0, 'askChanged': 0},
           'ebay': {'attempted': 0, 'ok': 0, 'failed': 0, 'blocked': 0, 'aborted': 0, 'changed': 0},
           'anomalies': [], 'failures': [], 'written': [], 'cardsChanged': []}

    kr_doc = json.load(open(args.kr, encoding='utf-8'))
    en_doc = json.load(open(args.en, encoding='utf-8'))
    kr_before = json.dumps(kr_doc.get('cards'), ensure_ascii=False, sort_keys=True)
    en_before = json.dumps(en_doc.get('cards'), ensure_ascii=False, sort_keys=True)
    n_kr0, n_en0 = len(kr_doc.get('cards') or []), len(en_doc.get('cards') or [])

    # ---- 환율 (USD→KRW) ----
    fx_usd = None
    fx_src = None
    for name, url, pick in FX_SOURCES:
        try:
            data = json.loads(http_get(url, timeout=25, retries=1))
            v = float(pick(data))
            if FX_MIN <= v <= FX_MAX:
                fx_usd = v
                fx_src = name
                break
        except Exception as e:  # noqa: BLE001
            rep['failures'].append({'stage': 'fx', 'src': name, 'err': str(e)[:160]})
    if fx_usd:
        rep['fx'] = {'usdKrw': round(fx_usd, 4), 'source': fx_src}
    else:
        rep['fx'] = {'usdKrw': None, 'source': None}

    br = Breaker(args.circuit_fail)

    def update_kream(cards, tag, counter):
        limit = args.limit if args.limit and args.limit > 0 else len(cards)
        for c in cards[:limit]:
            if c.get('kreamBidIgnore'):
                skip_bid = True
            else:
                skip_bid = False
            dom = 'kream-co-kr.translate.goog'
            counter['attempted'] += 1
            if not br.allow(dom):
                counter['aborted'] += 1
                continue
            try:
                html = http_get(KREAM_TMPL.format(kid=c.get('kid')), timeout=45, retries=2)
                parsed = parse_kream_html(html)
                br.ok(dom)
                counter['ok'] += 1
            except Exception as e:  # noqa: BLE001
                counter['failed'] += 1
                code = getattr(e, 'code', None)
                if code in (401, 403, 429):
                    counter['blocked'] += 1
                opened = br.fail(dom)
                rep['failures'].append({'stage': 'kream', 'edition': tag, 'kid': c.get('kid'),
                                        'err': str(e)[:160], 'breakerOpen': opened})
                continue
            # 최근 체결(최신 PSA10 일반배송 1건)
            if parsed['sales']:
                s0 = parsed['sales'][0]
                dt = kream_date_kst(s0.get('date'), s0.get('dt'))
                if apply_guard(c, 'rn', s0['price'], rep['anomalies'], args.anomaly_pct, tag):
                    if c.get('rn') != s0['price']:
                        counter['rnChanged'] += 1
                    c['rn'] = s0['price']
                    if dt:
                        c['rd'] = dt
            # 구매입찰(최고 PSA10 일반배송)
            if parsed['bids'] and not skip_bid:
                b0 = max(parsed['bids'], key=lambda x: x['price'])
                if apply_guard(c, 'bid', b0['price'], rep['anomalies'], args.anomaly_pct, tag):
                    if c.get('bid') != b0['price']:
                        counter['bidChanged'] += 1
                    c['bid'] = b0['price']
            # 판매입찰(최저·2호가 PSA10 일반배송)
            if parsed['asks']:
                prices = []
                for a in sorted(parsed['asks'], key=lambda x: x['price']):
                    if a['price'] not in prices:
                        prices.append(a['price'])
                if prices:
                    new_ask = prices[0]
                    if apply_guard(c, 'ask', new_ask, rep['anomalies'], args.anomaly_pct, tag):
                        if c.get('ask') != new_ask:
                            counter['askChanged'] += 1
                        c['ask'] = new_ask
                        c['ask2'] = prices[1] if len(prices) > 1 else None
            recompute(c, fx_usd)

    kr_cards = kr_doc.get('cards') or []
    en_cards = en_doc.get('cards') or []
    update_kream(kr_cards, 'kr', rep['kr'])
    update_kream(en_cards, 'en', rep['en'])

    # ---- eBay BIN (EN) ----
    limit_en = args.limit if args.limit and args.limit > 0 else len(en_cards)
    for c in en_cards[:limit_en]:
        dom = 'www-ebay-com.translate.goog'
        rep['ebay']['attempted'] += 1
        if not br.allow(dom):
            rep['ebay']['aborted'] += 1
            continue
        q = c.get('ebayQuery') or (str(c.get('name') or '') + ' ' + str(c.get('code') or '') + ' PSA 10')
        try:
            html = http_get(EBAY_TMPL.format(q=urllib.parse.quote_plus(q)), timeout=45, retries=2)
            best = pick_ebay(parse_ebay_html(html), c)
            br.ok(dom)
            if not best:
                raise ValueError('no matching BIN listing')
            rep['ebay']['ok'] += 1
        except Exception as e:  # noqa: BLE001
            rep['ebay']['failed'] += 1
            code = getattr(e, 'code', None)
            if code in (401, 403, 429):
                rep['ebay']['blocked'] += 1
            opened = br.fail(dom)
            rep['failures'].append({'stage': 'ebay', 'edition': 'en', 'kid': c.get('kid'), 'err': str(e)[:160],
                                    'breakerOpen': opened})
            continue
        usd = best['usd']
        ship = float(best['ship'] or 0.0)
        if apply_guard(c, 'ebayMinUsd', usd, rep['anomalies'], args.anomaly_pct, 'en'):
            if c.get('ebayItemId') != best['id'] or c.get('ebayMinUsd') != usd:
                rep['ebay']['changed'] += 1
            c['ebayItemId'] = best['id']
            c['ebayUrl'] = 'https://www.ebay.com/itm/' + str(best['id'])
            c['ebayTitle'] = best['title']
            c['ebayMinUsd'] = usd
            c['ebayShipUsd'] = ship
        if fx_usd:
            base = float(c.get('ebayMinUsd') or 0) + float(c.get('ebayShipUsd') or 0)
            vat = round(base * 0.10, 2) if base > 200 else 0.0
            landed_usd = round(base + vat, 2)
            landed_krw = round(landed_usd * 1.01 * fx_usd)
            if apply_guard(c, 'ebayLandedKrw', landed_krw, rep['anomalies'], args.anomaly_pct, 'en'):
                c['ebayLandedUsd'] = landed_usd
                c['ebayLandedKrw'] = landed_krw
        recompute(c, fx_usd)

    # ---- 성공률 · 검산 ----
    def rate(ok, att):
        return round(ok / att, 3) if att else None
    kr_r = rate(rep['kr']['ok'], rep['kr']['attempted'])
    en_r = rate(rep['en']['ok'], rep['en']['attempted'])
    eb_r = rate(rep['ebay']['ok'], rep['ebay']['attempted'])
    rates = [x for x in (kr_r, en_r, eb_r) if x is not None]
    overall = round(sum(rates) / len(rates), 3) if rates else None
    rep['success'] = {'krRate': kr_r, 'enRate': en_r, 'ebayRate': eb_r, 'overallRate': overall,
                      'minRate': args.min_rate}
    safe = bool(overall is None or overall >= args.min_rate)
    rep['safe'] = safe

    errors = []
    for tag, doc in (('kr', kr_doc), ('en', en_doc)):
        for c in doc.get('cards') or []:
            if c.get('lang') != tag:
                errors.append('%s %s lang mismatch' % (tag, c.get('kid')))
            if c.get('rec') is not None and c.get('tier'):
                pct = TIER_PCT.get(c['tier'], 85)
                if tag == 'kr' and c.get('rn'):
                    if c['rec'] != floor10k(c['rn'] * pct // 100):
                        errors.append('kr %s rec mismatch' % c.get('kid'))
                if tag == 'en':
                    recE = floor10k(c['ebayLandedKrw'] * pct // 100) if c.get('ebayLandedKrw') else None
                    recRn = floor10k(c['rn']) if c.get('rn') else None
                    exp = min(recE, recRn) if (recE is not None and recRn is not None) else (recE if recE is not None else recRn)
                    if c['rec'] != exp:
                        errors.append('en %s rec mismatch' % c.get('kid'))
    if len(kr_doc.get('cards') or []) < n_kr0:
        errors.append('kr card count decreased')
    if len(en_doc.get('cards') or []) < n_en0:
        errors.append('en card count decreased')
    rep['sanity'] = {'ok': not errors, 'errors': errors}

    kr_after = json.dumps(kr_doc.get('cards'), ensure_ascii=False, sort_keys=True)
    en_after = json.dumps(en_doc.get('cards'), ensure_ascii=False, sort_keys=True)
    changed = (kr_after != kr_before) or (en_after != en_before)
    rep['changed'] = bool(changed and safe and not errors)
    rep['wouldChange'] = bool(changed)

    # ---- 저장 ----
    written = []
    if rep['changed'] and not args.dry_run:
        now = datetime.datetime.now(datetime.timezone.utc).replace(microsecond=0).strftime('%Y-%m-%dT%H:%M:%SZ')
        if kr_after != kr_before:
            kr_doc['updatedAt'] = now
            kr_doc['count'] = len(kr_doc.get('cards') or [])
            tmp = args.kr + '.tmp'
            json.dump(kr_doc, open(tmp, 'w', encoding='utf-8'), ensure_ascii=False, indent=1)
            json.load(open(tmp, encoding='utf-8'))
            os.replace(tmp, args.kr)
            written.append(os.path.basename(args.kr))
        if en_after != en_before:
            en_doc['updatedAt'] = now
            en_doc['count'] = len(en_doc.get('cards') or [])
            if fx_usd:
                en_doc['fxUsd'] = round(fx_usd, 4)
                en_doc['fxUsdSource'] = 'open.er-api.com %s' % datetime.datetime.now(datetime.timezone.utc).strftime('%Y-%m-%dT%H:%M:%SZ')
            tmp = args.en + '.tmp'
            json.dump(en_doc, open(tmp, 'w', encoding='utf-8'), ensure_ascii=False, indent=1)
            json.load(open(tmp, encoding='utf-8'))
            os.replace(tmp, args.en)
            written.append(os.path.basename(args.en))
    rep['written'] = written
    changed_cards = []
    for tag, before, doc in (('kr', json.loads(kr_before), kr_doc), ('en', json.loads(en_before), en_doc)):
        bmap = {c.get('kid'): c for c in before}
        for c in doc.get('cards') or []:
            b = bmap.get(c.get('kid'))
            if b and any(b.get(k) != c.get(k) for k in ('rn', 'rd', 'bid', 'ask', 'ask2', 'ebayMinUsd', 'ebayLandedKrw', 'rec')):
                changed_cards.append('%s:%s' % (tag, c.get('kid')))
    rep['cardsChanged'] = changed_cards
    rep['durationSec'] = round(time.time() - t0, 1)

    if args.report:
        json.dump(rep, open(args.report, 'w', encoding='utf-8'), ensure_ascii=False, indent=1)
    # 요약 출력
    print('[update_prices_kren] dryRun=%s limit=%s changed=%s safe=%s sanity=%s written=%s' % (
        args.dry_run, args.limit, rep['changed'], rep['safe'], rep['sanity']['ok'], written))
    print('  fx USD->KRW:', rep['fx'])
    print('  kr: attempted=%s ok=%s failed=%s blocked=%s aborted=%s rnChg=%s bidChg=%s askChg=%s' % (
        rep['kr']['attempted'], rep['kr']['ok'], rep['kr']['failed'], rep['kr']['blocked'], rep['kr']['aborted'],
        rep['kr']['rnChanged'], rep['kr']['bidChanged'], rep['kr']['askChanged']))
    print('  en: attempted=%s ok=%s failed=%s blocked=%s aborted=%s rnChg=%s bidChg=%s askChg=%s' % (
        rep['en']['attempted'], rep['en']['ok'], rep['en']['failed'], rep['en']['blocked'], rep['en']['aborted'],
        rep['en']['rnChanged'], rep['en']['bidChanged'], rep['en']['askChanged']))
    print('  ebay: attempted=%s ok=%s failed=%s blocked=%s aborted=%s changed=%s' % (
        rep['ebay']['attempted'], rep['ebay']['ok'], rep['ebay']['failed'], rep['ebay']['blocked'],
        rep['ebay']['aborted'], rep['ebay']['changed']))
    print('  success:', rep['success'])
    if rep['anomalies']:
        print('  anomalies:', len(rep['anomalies']), rep['anomalies'][:5])
    if rep['sanity']['errors']:
        print('  SANITY ERRORS:', rep['sanity']['errors'][:5])
    return 0


if __name__ == '__main__':
    sys.exit(main())
