#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""한·일 포카 시세표 — 일본 응모(raffles.json) 자동 정리·수집기 v26 (Python 표준 라이브러리만)

하는 일
  1) 기존 raffles.json 을 읽는다.
  2) 마감(deadline)이 현재 KST 시각보다 지난 항목을 자동 제거한다. (deadline 이 없는 상시·초대 항목은 유지)
  3) 공개 소스(chusen-board.com 메인 — 일반 HTTP GET 가능)에서 포켓몬/원피스 정가 추첨·초대 후보를 파싱한다.
     - article.card 의 data-* 속성(data-id·data-game·data-dl·data-apply·data-recv·data-region 등)과
       h3(매장명)·p.prod(상품명·가격)·a.go(응모 URL) 만 사용한다.
     - Amazon 초대 리스트(a.azi)는 ASIN 만 뽑아 정규 URL(https://www.amazon.co.jp/dp/{ASIN})로 정리한다.
  4) 검증: https URL 형식 · 중복(id/url) 제거 · 마켓플레이스/리셀 키워드 제외 · 가격 이상치 제거 · 마감 지난 후보 제외.
     지어낸 URL·가격은 넣지 않는다. 페이지에 실제로 적힌 값만 옮긴다.
  5) 마감 임박순(마감 있는 항목 오름차순 → 상시·미정은 뒤)으로 정렬한다.
  6) 안전장치(가드) — 하나라도 걸리면 safe=false → --apply 여도 파일을 쓰지 않는다.
     - 기존 파일을 읽거나 해석하지 못함(치명 오류)
     - 모든 소스가 HTTP/네트워크 실패
     - 파싱된 후보가 0건(레이아웃 변경·차단 등 파싱 실패 의심)
     - 정리 후 항목이 0건이거나, 기존 유효 항목의 50% 미만으로 급감
     - 후보 항목에 필수 필드(id/game/type/title/url)·https URL 위반이 남음
     새 후보가 --max-new(기본 40)를 넘으면 마감 임박순으로 상한까지만 반영하고 나머지는 다음 회차로 넘긴다(가드 아님).
  7) 기본은 --dry-run(저장 안 함). --apply 일 때만 원자적(tmp → os.replace)으로 저장한다.

사용 예
  python3 scripts/update_raffles.py --dry-run
  python3 scripts/update_raffles.py --apply
  python3 scripts/update_raffles.py --dry-run --report /tmp/raffles_report.json --max-new 20
"""
import argparse
import datetime
import html
from html.parser import HTMLParser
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
DEFAULT_FILE = os.path.join(REPO_ROOT, 'raffles.json')

# ⚠️ User-Agent 에 서비스 이름을 넣지 않는다. 평범한 브라우저 UA 만 사용.
UA = ('Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 '
      '(KHTML, like Gecko) Chrome/124.0.0.0 Safari/537.36')
KST = datetime.timezone(datetime.timedelta(hours=9))
DEFAULT_SOURCES = ['https://chusen-board.com/']

GAME_MAP = {'poke': 'pokemon', 'op': 'onepiece'}
GAME_SHORT = {'pokemon': 'poke', 'onepiece': 'op'}
APPLY_LABEL = {'web': 'Web', 'store_qr': '매장 QR', 'store': '매장', 'app': '앱'}
RECV_LABEL = {'store': '매장 수령', 'ship': '배송'}
CHIP_LABEL = {
    '会員登録': '회원등록', '本人確認': '본인확인', 'アプリ': '앱 필요', 'LivePocket': 'LivePocket',
    '開封して渡す': '개봉 후 전달', 'シュリンクを外して販売': '슈링크 제거 후 판매',
}
CHIP_SKIP = {'Web応募', '店頭応募(QR)', '店頭受取', '配送', '抽選'}

# 마켓플레이스·리셀 키워드/호스트 제외 필터
RESALE_KEYWORDS = [
    'メルカリ', 'mercari', 'ヤフオク', 'yahoo!オークション', 'auctions.yahoo', 'スニダン', 'snkrdunk',
    '転売', 'せどり', 'プレ値', '高額買取', 'eBay', 'ラクマ', 'paypayフリマ', 'マーケットプレイス',
]
MARKETPLACE_HOSTS = (
    'mercari.com', 'auctions.yahoo.co.jp', 'snkrdunk.com', 'ebay.com',
    'rakuma.rakuten.co.jp', 'paypayfleamarket.yahoo.co.jp',
)

WD_KR = ['월', '화', '수', '목', '금', '토', '일']
MIN_PRICE_JPY, MAX_PRICE_JPY = 50, 100000


# ---------------------------------------------------------------- 시간 유틸
def now_kst(override=None):
    if override:
        s = override.strip()
        if re.match(r'^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}(:\d{2})?$', s):
            s += '+09:00'
        d = datetime.datetime.fromisoformat(s)
        if d.tzinfo is None:
            d = d.replace(tzinfo=KST)
        return d.astimezone(KST)
    return datetime.datetime.now(KST)


def parse_deadline(s):
    """deadline 문자열 → KST aware datetime (없거나 해석 불가면 None)."""
    if not s:
        return None
    s = str(s).strip()
    try:
        if re.match(r'^\d{4}-\d{2}-\d{2}$', s):
            d = datetime.datetime.strptime(s, '%Y-%m-%d').replace(hour=23, minute=59, tzinfo=KST)
            return d
        if re.match(r'^\d{4}-\d{2}-\d{2}[ T]\d{2}:\d{2}$', s):
            d = datetime.datetime.strptime(s.replace('T', ' '), '%Y-%m-%d %H:%M').replace(tzinfo=KST)
            return d
        if re.match(r'^\d{4}-\d{2}-\d{2}[ T]\d{2}:\d{2}:\d{2}$', s):
            d = datetime.datetime.strptime(s.replace('T', ' '), '%Y-%m-%d %H:%M:%S').replace(tzinfo=KST)
            return d
        v = s.replace('Z', '+00:00')
        d = datetime.datetime.fromisoformat(v)
        if d.tzinfo is None:
            d = d.replace(tzinfo=KST)
        return d.astimezone(KST)
    except Exception:
        return None


def deadline_label(d):
    return '%d/%d(%s) %02d:%02d' % (d.month, d.day, WD_KR[d.weekday()], d.hour, d.minute)


# ---------------------------------------------------------------- HTML 파서 (표준 html.parser)
class ChusenParser(HTMLParser):
    """chusen-board.com 메인 페이지에서 article.card(추첨)와 a.azi(Amazon 초대)만 뽑는다."""

    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.articles = []
        self.amazon = []
        self._cur = None
        self._cur_az = None
        self._amazon_sec = False
        self._cap_tag = None
        self._cap_key = None
        self._cap_buf = []
        self._li_buf = None
        self._li_depth = 0
        self._az_cap_tag = None

    def handle_starttag(self, tag, attrs):
        a = dict(attrs)
        cls = (a.get('class') or '').split()
        if tag == 'section' and a.get('id') == 'amazon-invite':
            self._amazon_sec = True
        if tag == 'article' and 'card' in cls:
            self._cur = {'attrs': a, 'chips': [], 'h3': '', 'prod': '', 'go': ''}
            return
        if self._cur is not None:
            if tag == 'h3' and self._cap_key is None:
                self._cap_key, self._cap_tag, self._cap_buf = 'h3', 'h3', []
            elif tag == 'p' and 'prod' in cls and self._cap_key is None:
                self._cap_key, self._cap_tag, self._cap_buf = 'prod', 'p', []
            elif tag == 'a' and 'go' in cls:
                self._cur['go'] = a.get('href') or ''
            elif tag == 'li' and self._li_buf is None:
                self._li_buf, self._li_depth = [], 1
            elif self._li_buf is not None:
                self._li_depth += 1
            return
        if self._amazon_sec and tag == 'a' and 'azi' in cls:
            self._cur_az = {'href': a.get('href') or '', 'b': '', 'i': ''}
            return
        if self._cur_az is not None and tag in ('b', 'i') and self._az_cap_tag is None:
            self._az_cap_tag = tag

    def handle_data(self, data):
        if self._cap_key is not None:
            self._cap_buf.append(data)
        elif self._li_buf is not None:
            self._li_buf.append(data)
        elif self._az_cap_tag is not None and self._cur_az is not None:
            self._cur_az[self._az_cap_tag] += data

    def handle_endtag(self, tag):
        if tag == 'section' and self._amazon_sec:
            self._amazon_sec = False
        if self._cur is not None:
            if self._cap_key is not None and tag == self._cap_tag:
                self._cur[self._cap_key] = ''.join(self._cap_buf)
                self._cap_key = self._cap_tag = None
                self._cap_buf = []
            elif self._li_buf is not None:
                self._li_depth -= 1
                if self._li_depth <= 0:
                    txt = re.sub(r'\s+', ' ', ''.join(self._li_buf)).strip()
                    if txt:
                        self._cur['chips'].append(txt)
                    self._li_buf = None
            elif tag == 'article':
                self.articles.append(self._cur)
                self._cur = None
            return
        if self._cur_az is not None and tag in ('b', 'i') and tag == self._az_cap_tag:
            self._az_cap_tag = None
        elif self._cur_az is not None and tag == 'a':
            self.amazon.append(self._cur_az)
            self._cur_az = None


def clean_text(s, limit=None):
    t = re.sub(r'\s+', ' ', html.unescape(str(s or ''))).strip()
    if limit and len(t) > limit:
        t = t[:limit - 1].rstrip() + '…'
    return t


# ---------------------------------------------------------------- URL · 가격
def normalize_url(u):
    u = str(u or '').strip()
    if not u or re.search(r'\s', u):
        return ''
    try:
        p = urllib.parse.urlsplit(u)
    except Exception:
        return ''
    if p.scheme.lower() != 'https':
        return ''
    host = (p.hostname or '').lower()
    if not host or '.' not in host:
        return ''
    m = re.match(r'^/(?:gp/product|dp)/([A-Z0-9]{10})(?:/|$)', p.path)
    if host in ('www.amazon.co.jp', 'amazon.co.jp') and m:
        return 'https://www.amazon.co.jp/dp/' + m.group(1)
    return urllib.parse.urlunsplit(('https', p.netloc.lower(), p.path, p.query, p.fragment))


def is_resale(url='', *texts):
    host = ''
    try:
        host = (urllib.parse.urlsplit(url).hostname or '').lower()
    except Exception:
        pass
    if any(host == h or host.endswith('.' + h) for h in MARKETPLACE_HOSTS):
        return True
    joined = ' '.join(str(t or '') for t in texts).lower()
    return any(k.lower() in joined for k in RESALE_KEYWORDS)


def parse_price_jpy(text):
    """상품 설명에서 엔화 가격을 뽑는다. 없으면 (None, False), 이상치면 (None, True)."""
    m = re.search(r'([0-9][0-9,]{1,9})\s*円', str(text or ''))
    if not m:
        return None, False
    try:
        v = int(m.group(1).replace(',', ''))
    except Exception:
        return None, True
    if v < MIN_PRICE_JPY or v > MAX_PRICE_JPY:
        return None, True
    return v, False


# ---------------------------------------------------------------- 후보 생성
def build_lottery_candidate(raw, now, verified_date):
    """article.card 하나 → raffles.json 항목(또는 None + 사유)."""
    attrs = raw['attrs']
    game = GAME_MAP.get((attrs.get('data-game') or '').strip())
    if not game:
        return None, 'game_filtered'
    did = (attrs.get('data-id') or '').strip()
    if not did or not re.match(r'^[0-9A-Za-z_-]{1,24}$', did):
        return None, 'bad_id'
    dl = parse_deadline(attrs.get('data-dl'))
    if dl is None:
        return None, 'bad_deadline'
    if dl <= now:
        return None, 'expired'
    url = normalize_url(raw.get('go'))
    if not url:
        return None, 'bad_url'
    if 'chusen-board.com' in (urllib.parse.urlsplit(url).hostname or ''):
        return None, 'self_url'
    h3 = clean_text(raw.get('h3'), 140)
    prod = clean_text(raw.get('prod'), 180)
    if not h3 and not prod:
        return None, 'empty_title'
    if is_resale(url, h3, prod, ' '.join(raw.get('chips') or [])):
        return None, 'resale_filtered'
    price, bad_price = parse_price_jpy(prod)
    if bad_price:
        return None, 'price_outlier'
    title = prod or h3
    shop = re.split(r'[（(]', h3, 1)[0].strip() if h3 else ''
    if not shop:
        shop = '일본 응모처'
    if len(shop) > 60:
        shop = shop[:59].rstrip() + '…'
    chips = raw.get('chips') or []
    if re.search(r'先着', h3 + ' ' + prod + ' ' + ' '.join(chips)) and not re.search(r'抽選', h3 + ' ' + prod):
        rtype = 'preorder'
    else:
        rtype = 'lottery'
    note_parts = []
    recv = RECV_LABEL.get((attrs.get('data-recv') or '').strip())
    if recv:
        note_parts.append(recv)
    region = clean_text(attrs.get('data-region'), 12)
    if region:
        note_parts.append('지역 ' + region)
    conds = []
    for c in chips:
        if c in CHIP_SKIP or c.endswith('抽選一覧') or c in ('', region):
            continue
        lab = CHIP_LABEL.get(c, c)
        if lab not in conds:
            conds.append(lab)
    if conds:
        note_parts.append('·'.join(conds[:4]))
    note_parts.append('출처 chusen-board.com 자동 수집 후보')
    note = clean_text(' · '.join(note_parts), 160)
    item = {
        'id': 'cb-%s-%s' % (GAME_SHORT[game], did),
        'game': game,
        'type': rtype,
        'title': title,
        'shop': shop,
        'priceJpy': price,
        'deadline': dl.isoformat(timespec='seconds'),
        'deadlineLabel': deadline_label(dl),
        'method': APPLY_LABEL.get((attrs.get('data-apply') or '').strip(), 'Web'),
        'url': url,
        'note': note,
        'verifiedAt': verified_date,
    }
    return item, None


def guess_game_from_title(title):
    t = str(title or '')
    if re.search(r'ONE PIECE|ワンピース|ワンピ|ルフィ|EAST BLUE|応答せよ|決戦の刻|神の支配|世界最強の戦士|Heroines|ROMANCE DAWN|OP-\d|EB-\d|ST-\d', t, re.I):
        return 'onepiece'
    if re.search(r'ポケモン|ポケカ|30th|メガ|MEGA|拡張パック|ハイクラス|ムニキス|ニンジャ|ハドウ|ドリーム|イーブイ|スタートデッキ', t, re.I):
        return 'pokemon'
    return None


def build_amazon_candidate(az, verified_date):
    """a.azi 하나 → Amazon 초대 항목(또는 None)."""
    url = normalize_url(az.get('href'))
    m = re.search(r'/dp/([A-Z0-9]{10})$', url)
    if not m:
        return None
    asin = m.group(1)
    title = clean_text(az.get('b'), 80)
    if not title:
        return None
    # 초대 리스트의 아마존 링크는 전부 상품 링크지만, 안내 문구(マーケットプレイス出品)는 제외한다.
    if is_resale(url, title, az.get('i')):
        return None
    game = guess_game_from_title(title)
    if not game:
        return None
    return {
        'id': 'amazon-' + asin,
        'game': game,
        'type': 'invite',
        'title': title,
        'shop': 'Amazon.co.jp',
        'priceJpy': None,
        'deadline': None,
        'deadlineLabel': '상시 초대 접수',
        'method': '초대 요청',
        'url': url,
        'note': '당첨 시 메일 안내 · 판매처 Amazon.co.jp 확인 필수',
        'verifiedAt': verified_date,
    }


# ---------------------------------------------------------------- HTTP
def http_get(url, timeout=25.0, attempts=2, wait=2.0):
    """(status, bytes, text, error) 반환. HTTP 오류도 status 를 남긴다."""
    last_err = None
    for i in range(attempts):
        req = urllib.request.Request(url, headers={
            'User-Agent': UA,
            'Accept': 'text/html,application/xhtml+xml;q=0.9,*/*;q=0.8',
            'Accept-Language': 'ja,en;q=0.8',
        })
        try:
            with urllib.request.urlopen(req, timeout=timeout) as r:
                raw = r.read()
                cs = r.headers.get_content_charset() or 'utf-8'
                try:
                    text = raw.decode(cs, errors='replace')
                except LookupError:
                    text = raw.decode('utf-8', errors='replace')
                return r.status, raw, text, None
        except urllib.error.HTTPError as e:
            last_err = 'HTTP %s' % e.code
            if 400 <= e.code < 500 and e.code not in (408, 425, 429):
                return e.code, b'', '', last_err
        except Exception as e:  # URLError, timeout, ssl ...
            last_err = '%s: %s' % (type(e).__name__, e)
        if i + 1 < attempts:
            time.sleep(wait)
    return None, b'', '', last_err


# ---------------------------------------------------------------- 정렬·검증
def sort_key(it):
    d = parse_deadline(it.get('deadline'))
    if d is None:
        return (1, 0.0, str(it.get('id') or ''))
    return (0, d.timestamp(), str(it.get('id') or ''))


def validate_items(items):
    errs = []
    seen_ids, seen_urls = set(), set()
    for i, it in enumerate(items):
        if not isinstance(it, dict):
            errs.append('item[%d] not object' % i)
            continue
        for k in ('id', 'game', 'type', 'title', 'url'):
            if not str(it.get(k) or '').strip():
                errs.append('item[%d] missing %s' % (i, k))
        if it.get('game') not in ('pokemon', 'onepiece', 'other'):
            errs.append('item[%d] bad game %r' % (i, it.get('game')))
        if it.get('type') not in ('lottery', 'invite', 'preorder'):
            errs.append('item[%d] bad type %r' % (i, it.get('type')))
        u = str(it.get('url') or '')
        if not u.startswith('https://') or re.search(r'\s', u):
            errs.append('item[%d] bad url %r' % (i, u[:80]))
        if it.get('id') in seen_ids:
            errs.append('dup id %r' % it.get('id'))
        seen_ids.add(it.get('id'))
        uk = (str(it.get('url') or '').strip(), str(it.get('id') or ''))
        if uk in seen_urls:
            errs.append('dup url %r' % u[:80])
        seen_urls.add(uk)
    return errs


# ---------------------------------------------------------------- 메인
def main():
    ap = argparse.ArgumentParser(description='한·일 포카 시세표 일본 응모(raffles.json) 자동 정리·수집기')
    ap.add_argument('--file', default=DEFAULT_FILE, help='raffles.json 경로 (기본: 저장소 루트)')
    ap.add_argument('--source', action='append', default=None, help='공개 소스 URL (여러 번 지정 가능)')
    ap.add_argument('--apply', action='store_true', help='가드를 통과했을 때 실제로 파일 저장')
    ap.add_argument('--dry-run', action='store_true', help='저장하지 않고 결과만 출력 (기본 동작)')
    ap.add_argument('--max-new', type=int, default=40, help='한 회차에 새로 반영할 최대 후보 수 (기본 40)')
    ap.add_argument('--timeout', type=float, default=25.0)
    ap.add_argument('--now', default=None, help='현재 시각 덮어쓰기 (ISO, 테스트용)')
    ap.add_argument('--report', default=None, help='결과 JSON 저장 경로')
    args = ap.parse_args()

    apply_mode = bool(args.apply) and not bool(args.dry_run)
    now = now_kst(args.now)
    verified_date = now.strftime('%Y-%m-%d')
    sources = args.source or DEFAULT_SOURCES
    report = {
        'mode': 'apply' if apply_mode else 'dry-run',
        'now': now.strftime('%Y-%m-%d %H:%M KST'),
        'file': os.path.abspath(args.file),
        'sources': [], 'guards': [], 'anomalies': [],
        'existing': 0, 'expiredRemoved': 0, 'kept': 0,
        'candidatesParsed': 0, 'candidatesValid': 0, 'candidatesNew': 0,
        'candidatesFiltered': {}, 'added': 0, 'skippedByCap': 0,
        'totalAfter': 0, 'safe': False, 'changed': False, 'wrote': False,
    }

    # 1) 기존 파일 읽기
    try:
        with open(args.file, 'r', encoding='utf-8') as f:
            doc = json.load(f)
        if not isinstance(doc, dict) or not isinstance(doc.get('items'), list):
            raise ValueError('items 배열이 없습니다')
        old_items = doc['items']
    except Exception as e:
        print('[update_raffles] 기존 파일을 읽지 못했습니다: %s (%s)' % (e, args.file))
        report['guards'].append('existing_unreadable')
        report['fatal'] = True
        _write_report(args.report, report)
        return 1

    report['existing'] = len(old_items)

    # 2) 마감 지난 항목 제거
    kept, expired = [], []
    for it in old_items:
        d = parse_deadline(it.get('deadline')) if isinstance(it, dict) else None
        if d is not None and d <= now:
            expired.append({'id': it.get('id'), 'deadline': it.get('deadline'), 'title': str(it.get('title') or '')[:60]})
        else:
            kept.append(it)
    report['expiredRemoved'] = len(expired)
    report['expired'] = expired[:30]
    report['kept'] = len(kept)

    # 3) 공개 소스 파싱
    any_source_ok = False
    candidates = []
    for src in sources:
        sr = {'url': src, 'status': None, 'bytes': 0, 'articles': 0, 'matched': 0, 'error': None}
        status, raw, text, err = http_get(src, timeout=args.timeout)
        sr['status'], sr['bytes'], sr['error'] = status, len(raw), err
        if status == 200 and text:
            any_source_ok = True
            p = ChusenParser()
            try:
                p.feed(text)
                p.close()
            except Exception as e:
                sr['error'] = 'parse error: %s' % e
                report['sources'].append(sr)
                continue
            sr['articles'] = len(p.articles)
            for art in p.articles:
                cls = (art['attrs'].get('class') or '').split()
                # 마감된 지난 추첨(closed)과 상품 이벤트(ev, 마감 없음)는 후보에서 뺀다.
                if 'closed' in cls or 'ev' in cls:
                    continue
                if GAME_MAP.get((art['attrs'].get('data-game') or '').strip()):
                    sr['matched'] += 1
                    item, reason = build_lottery_candidate(art, now, verified_date)
                    if item is None:
                        report['candidatesFiltered'][reason] = report['candidatesFiltered'].get(reason, 0) + 1
                        if reason in ('price_outlier', 'bad_url', 'bad_deadline', 'bad_id'):
                            report['anomalies'].append({'reason': reason, 'id': art['attrs'].get('data-id')})
                    else:
                        candidates.append(item)
            for az in p.amazon:
                item = build_amazon_candidate(az, verified_date)
                if item is None:
                    report['candidatesFiltered']['amazon_skipped'] = report['candidatesFiltered'].get('amazon_skipped', 0) + 1
                else:
                    candidates.append(item)
        report['sources'].append(sr)

    report['candidatesParsed'] = len(candidates)

    # 4) 중복 제거(id/url) + 검증
    existing_ids = set(str(it.get('id') or '') for it in kept)
    existing_urls = set(str(it.get('url') or '') for it in kept)
    existing_keys = set(
        (str(it.get('game') or ''), clean_text(it.get('shop')).lower(), clean_text(it.get('title')).lower())
        for it in kept
    )
    seen_ids, seen_urls, seen_keys = set(), set(), set()
    valid_new = []
    for it in candidates:
        if it['id'] in existing_ids or it['url'] in existing_urls or it['id'] in seen_ids or it['url'] in seen_urls:
            report['candidatesFiltered']['duplicate'] = report['candidatesFiltered'].get('duplicate', 0) + 1
            continue
        key = (it['game'], it['shop'].lower(), it['title'].lower())
        if key in existing_keys or key in seen_keys:
            report['candidatesFiltered']['duplicate_key'] = report['candidatesFiltered'].get('duplicate_key', 0) + 1
            continue
        seen_ids.add(it['id'])
        seen_urls.add(it['url'])
        seen_keys.add(key)
        valid_new.append(it)
    report['candidatesValid'] = len(valid_new)
    report['candidatesNew'] = len(valid_new)

    # 마감 임박순으로 상한까지만 반영
    valid_new.sort(key=sort_key)
    cap = max(0, int(args.max_new))
    if cap and len(valid_new) > cap:
        report['skippedByCap'] = len(valid_new) - cap
        add_list = valid_new[:cap]
    else:
        add_list = valid_new
    report['added'] = len(add_list)
    report['addedSample'] = [
        {'id': it['id'], 'game': it['game'], 'type': it['type'], 'deadline': it['deadline'],
         'priceJpy': it['priceJpy'], 'shop': it['shop'], 'url': it['url']}
        for it in add_list[:12]
    ]

    merged = kept + add_list
    merged.sort(key=sort_key)
    report['totalAfter'] = len(merged)

    # 5) 가드
    if not any_source_ok:
        report['guards'].append('no_source_ok')
    if report['candidatesParsed'] == 0:
        report['guards'].append('zero_candidates')
    if report['totalAfter'] == 0:
        report['guards'].append('zero_result')
    if report['kept'] > 0 and report['totalAfter'] < report['kept'] * 0.5:
        report['guards'].append('too_many_removed')
    sanity = validate_items(merged)
    if sanity:
        report['guards'].append('validation_failed')
        report['anomalies'].extend(sanity[:10])
    report['safe'] = len(report['guards']) == 0

    old_sig = json.dumps([{k: it.get(k) for k in ('id', 'deadline', 'url', 'priceJpy', 'title', 'verifiedAt')} for it in old_items],
                         ensure_ascii=False, sort_keys=True)
    new_sig = json.dumps([{k: it.get(k) for k in ('id', 'deadline', 'url', 'priceJpy', 'title', 'verifiedAt')} for it in merged],
                         ensure_ascii=False, sort_keys=True)
    report['changed'] = (old_sig != new_sig) or (bool(doc.get('updatedAt')) is False)

    # 6) 저장 (--apply && safe && changed)
    if apply_mode and report['safe'] and report['changed']:
        new_doc = {'updatedAt': now.strftime('%Y-%m-%d %H:%M KST'), 'items': merged}
        tmp = args.file + '.tmp'
        try:
            with open(tmp, 'w', encoding='utf-8') as f:
                json.dump(new_doc, f, ensure_ascii=False, indent=2, allow_nan=False)
                f.write('\n')
            with open(tmp, 'r', encoding='utf-8') as f:
                chk = json.load(f)
            if not isinstance(chk.get('items'), list) or len(chk['items']) != len(merged):
                raise ValueError('roundtrip mismatch')
            os.replace(tmp, args.file)
            report['wrote'] = True
        except Exception as e:
            report['guards'].append('write_failed')
            report['safe'] = False
            report['writeError'] = '%s: %s' % (type(e).__name__, e)
            try:
                if os.path.exists(tmp):
                    os.remove(tmp)
            except Exception:
                pass

    _write_report(args.report, report)

    # 7) 출력
    print('[update_raffles] mode=%s now=%s' % (report['mode'], report['now']))
    for s in report['sources']:
        print('  source %s -> HTTP %s (%d bytes) articles=%d matched=%d%s' % (
            s['url'], s['status'], s['bytes'], s['articles'], s['matched'],
            (' error=' + str(s['error'])) if s['error'] else ''))
    print('  existing=%d expiredRemoved=%d kept=%d' % (report['existing'], report['expiredRemoved'], report['kept']))
    print('  candidates: parsed=%d valid=%d new=%d added=%d skippedByCap=%d' % (
        report['candidatesParsed'], report['candidatesValid'], report['candidatesNew'], report['added'], report['skippedByCap']))
    print('  filtered=%s' % json.dumps(report['candidatesFiltered'], ensure_ascii=False, sort_keys=True))
    print('  totalAfter=%d safe=%s changed=%s wrote=%s guards=%s' % (
        report['totalAfter'], report['safe'], report['changed'], report['wrote'], report['guards']))
    if report['anomalies']:
        print('  anomalies(%d): %s' % (len(report['anomalies']), json.dumps(report['anomalies'][:8], ensure_ascii=False)))
    if report['addedSample']:
        print('  addedSample: %s' % json.dumps(report['addedSample'][:5], ensure_ascii=False))
    if not apply_mode:
        print('  (dry-run: 파일을 저장하지 않았습니다. 실제 저장은 --apply)')
    return 0


def _write_report(path, report):
    if not path:
        return
    try:
        with open(path, 'w', encoding='utf-8') as f:
            json.dump(report, f, ensure_ascii=False, indent=1, allow_nan=False)
    except Exception as e:
        print('[update_raffles] report 저장 실패: %s' % e, file=sys.stderr)


if __name__ == '__main__':
    sys.exit(main())
