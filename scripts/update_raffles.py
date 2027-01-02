#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""한·일 포카 시세표 — 일본 응모(raffles.json) 자동 정리·수집기 v26.1 (Python 표준 라이브러리만)

비서2 파싱 예외·검증 체크리스트(2027-01-02, 485줄) 핵심 규칙 반영.

하는 일
  1) 기존 raffles.json 을 읽는다(실패 시 파일을 건드리지 않고 종료).
  2) 마감(deadline)이 현재 KST 시각보다 지난 항목을 제거한다. (deadline 이 없는 상시·초대 항목은 유지)
     - 시각은 정밀 비교(now < deadline)만 사용하고 23:59 로 반올림하지 않는다.
  3) 공개 소스(chusen-board.com 메인 — 일반 HTTP GET 가능)를 파싱한다.
     - 선택자: article.card[data-tap][data-id] 만 사용(Amazon PR 배너 .amc-c 등 제외).
     - data-game ∈ {poke, op} (다른 게임 dbfw·ua·ygo 등 제외, 제목보다 data-game 우선).
     - data-dl 은 타임존 없는 JST → +09:00 부착. data-st > now 면 아직 접수 전이므로 보류(skip).
     - 마감된 지난 추첨(article.card.closed)·상품 이벤트(article.card.ev)는 제외.
     - 가격은 data-q(없으면 p.prod) 자유문에서 `([\\d,]+)\\s*円` 추출. ＋送料 이하는 잘라낸다.
     - 한 항목에 여러 상품·복수 가격(택1)은 합치지 않고 priceJpy=null + note.
     - Amazon 초대(a.azi)는 역할 분담상 신규 수집 대상에서 제외(기존 raffles.json 의 초대 항목은 그대로 유지).
  4) 하드 제외(후보 미포함):
     - 리셀·마켓플레이스·중고(メルカリ/ヤフオク/ラクマ/転売/中古/開封済/ジャンク …, host: amazon.co.jp·rakuten.co.jp·
       mercari.com·auctions.yahoo.co.jp·item.rakuma.rakuten.co.jp)
     - 상품 판매가 아닌 이벤트·경품(発売記念/プレゼント/賞品/ギフト/抽選でN名様/当たる …)
     - 선착 판매(先着/先着順/先着販売)
     - 입점·입장 대기(入店…申し込み / 購入が約束されるものではありません)
     - X 포스트(x.com/twitter.com) 본문은 긁지 않는다. 원문 링크만 보존하고 flags·note 로 표시.
  5) 포함하되 flags·note 로 분리: 점내 QR·방문 필수, 앱 전용, X 응모, 구매 이력, 회원·ID, 신분증,
     전액 선불, 통판(발송)만, 배송비 별도.
  6) 정가(priceJpy) 가드:
     - 단일 확정값이고 1,000 ≤ v ≤ 10,000 이며 실측 정가 화이트리스트 안일 때만 저장.
     - 범위 밖은 price_anomaly(로컬 격리·로그), 화이트리스트 밖은 pendingPriceReview(격리·로그) → null + note.
     - 복수 가격·미표기·택1·묶음(단일 가격) 의심은 null + note.
  7) 검증: https URL · id/url 중복 0 · deadline 은 전부 +09:00 ISO-8601 · deadlineLabel 파생값 일치.
  8) 마감 임박순(마감 오름차순 → 상시·미정은 뒤) 정렬.
  9) 안전장치(가드) — 하나라도 걸리면 safe=false → --apply 여도 파일을 쓰지 않는다.
     - 기존 파일을 읽거나 해석하지 못함(치명 오류)
     - 모든 소스가 HTTP/네트워크 실패 · 파싱 후보 0건(레이아웃 변경·차단 의심)
     - 정리 후 0건이거나 기존 유효 항목의 50% 미만으로 급감
     - 정가 null 비율 급증(추첨 항목 기준 +35%p 이상, 신규 5건 이상일 때)
     - 검증 실패(필수 필드·URL·deadline 형식·라벨·중복)
     새 후보가 --max-new(기본 40)를 넘으면 마감 임박순으로 상한까지만 반영(가드 아님).
     실패한 소스·항목(HTTP 403/404/410 등)은 그 항목만 skip + 로그. 우회·프록시 시도 없음.
 10) 기본은 --dry-run(저장 안 함). --apply 일 때만 원자적(tmp → os.replace)으로 저장한다.

참고: instock.jp 도 일반 GET 200(서버 렌더)이지만, 이 스크립트의 파서는 chusen-board.com 구조 전용이다.
      다른 구조의 소스를 추가하려면 별도 파서를 붙여야 한다.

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
CHIP_SKIP = {'Web応募', '店頭応募(QR)', '店頭応募', '店頭受取', '配送', '抽選', '通販'}

# ---- 하드 제외 (응모 목록에 넣지 않음) -----------------------------------------
# 리셀·마켓플레이스·중고
RE_RESALE = re.compile(
    r'(メルカリ|ヤフオク|Yahoo!?\s*オークション|ラクマ|リセール|転売|中古|開封済|傷あり|ジャンク|純正外|社外|'
    r'리셀|메루카리|중고|마켓플레이스)', re.I)
# 상품 판매가 아닌 이벤트·경품
RE_EVENT = re.compile(
    r'(発売記念|発売を記念|プレゼント|賞品|ギフト|抽選で\s*[0-9]+\s*名様|当たる|フォロー.?リポスト.*プレゼント|'
    r'경품|증정|발매\s*기념)', re.I)
# 선착(추첨 아님)
RE_SENCHAKU = re.compile(r'(先着|先着順|先着販売)', re.I)
# 입점·입장 대기(구매 보장 아님)
RE_ENTRY_WAIT = re.compile(
    r'((入店|入場).{0,10}(申し込み|申込|抽選)|購入が約束されるものではありません)', re.I)
# Amazon PR 배너 등 마켓플레이스 호스트
MARKETPLACE_HOSTS = (
    'amazon.co.jp', 'rakuten.co.jp', 'mercari.com', 'auctions.yahoo.co.jp',
    'item.rakuma.rakuten.co.jp', 'snkrdunk.com', 'ebay.com', 'paypayfleamarket.yahoo.co.jp',
)
X_HOSTS = ('x.com', 'twitter.com')

# ---- 포함하되 플래그로 분리 ----------------------------------------------------
FLAG_RULES = [
    ('visit_required', re.compile(
        r'(店頭.{0,6}QR|店内.{0,6}QR|QRコード.{0,12}(掲示|店頭|店内)|来店|店頭応募|店頭のみ|店頭申込|店頭にて|'
        r'점내\s*.{0,4}QR|방문\s*필수)', re.I)),
    ('app_only', re.compile(
        r'(アプリ.{0,8}(限定|のみ|で応募|から応募)|アプリ会員|会員証.{0,6}提示|iAEON|ミスターマックスアプリ|PUSH|'
        r'앱\s*회원\s*전용|앱에서만)', re.I)),
    ('x_entry', re.compile(r'(フォロー|リポスト|リツイート|DM|팔로우.{0,6}리포스트)', re.I)),
    ('purchase_history', re.compile(
        r'(購入履歴|購入歴|購入実績|購入者限定|買い物履歴|購入条件|[0-9,]+円以上.{0,8}購入|구매\s*이력)', re.I)),
    ('member_id', re.compile(
        r'(会員カード|会員登録|会員限定|プレイヤーズクラブ|マイナンバーカード|LINE会員|会員番号|회원\s*카드)', re.I)),
    ('id_required', re.compile(r'(顔写真|本人確認|運転免許証|公的証明書|신분증)', re.I)),
    ('prepay', re.compile(r'(全額前金|前払い|先払い|전액\s*선불)', re.I)),
    ('shipping_only', re.compile(r'(通販のみ|発送のみ|店頭受取不可|통판\s*발송만)', re.I)),
    ('shipping_fee', re.compile(r'(＋送料|\+送料|送料別|배송비\s*별도)', re.I)),
]
FLAG_LABEL = {
    'visit_required': '점내 QR·방문 필수', 'app_only': '앱 전용', 'x_entry': 'X 팔로우/리포스트',
    'purchase_history': '구매 이력 조건', 'member_id': '회원·ID 필요', 'id_required': '신분증 확인',
    'prepay': '전액 선불', 'shipping_only': '통판 발송만', 'shipping_fee': '배송비 별도',
}

# ---- 정가 가드 ------------------------------------------------------------------
PRICE_MIN, PRICE_MAX = 1000, 10000
# 2027-01-02 실측 정가(체크리스트 4-7). 이 밖의 값은 null + pendingPriceReview 로 격리한다.
KNOWN_PRICE_WHITELIST = {2200, 4752, 4950, 5253, 5400, 5500, 5755, 5760, 5800, 6000, 6200, 7200}

WD_KR = ['월', '화', '수', '목', '금', '토', '일']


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
            return datetime.datetime.strptime(s, '%Y-%m-%d').replace(hour=23, minute=59, tzinfo=KST)
        if re.match(r'^\d{4}-\d{2}-\d{2}[ T]\d{2}:\d{2}$', s):
            return datetime.datetime.strptime(s.replace('T', ' '), '%Y-%m-%d %H:%M').replace(tzinfo=KST)
        if re.match(r'^\d{4}-\d{2}-\d{2}[ T]\d{2}:\d{2}:\d{2}$', s):
            return datetime.datetime.strptime(s.replace('T', ' '), '%Y-%m-%d %H:%M:%S').replace(tzinfo=KST)
        v = s.replace('Z', '+00:00')
        d = datetime.datetime.fromisoformat(v)
        if d.tzinfo is None:
            d = d.replace(tzinfo=KST)
        return d.astimezone(KST)
    except Exception:
        return None


def parse_start(s):
    """data-st(접수 시작) → KST aware datetime. 날짜만 있으면 그날 00:00."""
    if not s:
        return None
    s = str(s).strip()
    if re.match(r'^\d{4}-\d{2}-\d{2}$', s):
        try:
            return datetime.datetime.strptime(s, '%Y-%m-%d').replace(tzinfo=KST)
        except Exception:
            return None
    return parse_deadline(s)


def deadline_label(d):
    return '%d/%d(%s) %02d:%02d' % (d.month, d.day, WD_KR[d.weekday()], d.hour, d.minute)


# ---------------------------------------------------------------- HTML 파서 (표준 html.parser)
class ChusenParser(HTMLParser):
    """chusen-board.com 메인에서 article.card(속성·h3·p.prod·a.go·chips)와 Amazon a.azi 개수만 뽑는다."""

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


def host_of(url):
    try:
        return (urllib.parse.urlsplit(str(url or '')).hostname or '').lower()
    except Exception:
        return ''


def is_blocked_host(url):
    host = host_of(url)
    return any(host == h or host.endswith('.' + h) for h in MARKETPLACE_HOSTS)


def parse_price_jpy(text):
    """자유문(data-q/p.prod)에서 정가를 읽는다 → dict(value, reason, values).

    reason: ok | tax_excluded | no_price | multi_price | out_of_range | pending_price_review
    """
    s = str(text or '')
    # 부가비용(送料) 표기 이후는 가격 후보에서 잘라낸다.
    s_cut = re.split(r'[＋+]?\s*送料', s, 1)[0]
    hits = re.findall(r'([0-9][0-9,]{0,9})\s*(?:円|엔|yen)', s_cut, flags=re.I)
    vals = sorted({int(h.replace(',', '')) for h in hits if re.match(r'^[0-9,]+$', h)})
    if not vals:
        return {'value': None, 'reason': 'no_price', 'values': []}
    if len(vals) > 1:
        return {'value': None, 'reason': 'multi_price', 'values': vals}
    raw_v = vals[0]
    tax_mark = bool(re.search(r'税込|税込み|세금\s*포함', s_cut))
    tax_excl = bool(re.search(r'税別|税抜', s_cut)) and not tax_mark
    v = raw_v
    if tax_excl:
        v = int(round(raw_v * 1.10))
    if not (PRICE_MIN <= v <= PRICE_MAX):
        return {'value': None, 'reason': 'out_of_range', 'values': [raw_v]}
    if v not in KNOWN_PRICE_WHITELIST:
        return {'value': None, 'reason': 'pending_price_review', 'values': [v]}
    return {'value': v, 'reason': ('tax_excluded' if tax_excl else 'ok'), 'values': [v]}


def looks_multi_product(prod_text):
    """한 항목에 여러 상품이 묶였는데 가격이 하나만 있는지 의심되는 제목."""
    t = str(prod_text or '')
    if '|' in t and t.count('「') >= 2:
        return True
    if t.count('「') >= 2 and re.search(r'(いずれか|から\s*1\s*つ|から一つ|[・／/].{0,6}「)', t):
        return True
    return False


# ---------------------------------------------------------------- 후보 생성
def build_lottery_candidate(raw, now, verified_date):
    """article.card 하나 → (raffles.json 항목, None) 또는 (None, 제외 사유)."""
    attrs = raw['attrs']
    # 선택자: article.card[data-tap][data-id] 만
    if 'data-tap' not in attrs or not (attrs.get('data-id') or '').strip():
        return None, 'not_card_selector'
    game = GAME_MAP.get((attrs.get('data-game') or '').strip())
    if not game:
        return None, 'game_filtered'
    did = (attrs.get('data-id') or '').strip()
    if not re.match(r'^[0-9A-Za-z_-]{1,24}$', did):
        return None, 'bad_id'

    # 접수 시작 전(data-st > now)은 보류
    st = parse_start(attrs.get('data-st'))
    if st is not None and st > now:
        return None, 'not_started'

    # 마감: data-dl 은 타임존 없는 JST(YYYY-MM-DDTHH:MM) → +09:00 부착, 정밀 비교
    dl_raw = (attrs.get('data-dl') or '').strip()
    if not re.match(r'^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}(:\d{2})?$', dl_raw):
        return None, 'bad_deadline'
    dl = parse_deadline(dl_raw)
    if dl is None:
        return None, 'bad_deadline'
    if dl <= now:
        return None, 'expired'

    url = normalize_url(raw.get('go'))
    if not url:
        return None, 'bad_url'
    if 'chusen-board.com' in host_of(url):
        return None, 'self_url'
    if is_blocked_host(url):
        return None, 'blocked_host'

    h3 = clean_text(raw.get('h3'), 140)
    prod = clean_text(raw.get('prod'), 200)
    data_q = clean_text(attrs.get('data-q'), 400)
    chips = raw.get('chips') or []
    blob = ' '.join([h3, prod, data_q, ' '.join(chips)])
    if not h3 and not prod and not data_q:
        return None, 'empty_title'

    # 하드 제외
    if RE_SENCHAKU.search(blob):
        return None, 'drop_senchaku'
    if RE_ENTRY_WAIT.search(blob):
        return None, 'drop_entry_wait'
    if RE_EVENT.search(blob):
        return None, 'drop_event'
    if RE_RESALE.search(blob):
        return None, 'drop_resale'

    # 정가: data-q 우선(없으면 p.prod)
    price_src = data_q or prod
    pinfo = parse_price_jpy(price_src)
    price = pinfo['value']
    price_reason = pinfo['reason']
    if price is not None and looks_multi_product(prod):
        # 묶음 상품인데 가격이 하나뿐 → 자동 확정하지 않고 격리
        price = None
        price_reason = 'price_check_needed'

    title = prod or h3
    shop = re.split(r'[（(]', h3, 1)[0].strip() if h3 else ''
    if not shop:
        shop = '일본 응모처'
    if len(shop) > 60:
        shop = shop[:59].rstrip() + '…'

    # 플래그(포함하되 분리)
    flags = set()
    for name, rx in FLAG_RULES:
        if rx.search(blob):
            flags.add(name)
    apply_kind = (attrs.get('data-apply') or '').strip()
    recv_kind = (attrs.get('data-recv') or '').strip()
    tags = set((attrs.get('data-tags') or '').split())
    if apply_kind in ('store_qr', 'store'):
        flags.add('visit_required')
    if apply_kind == 'app':
        flags.add('app_only')
    if recv_kind == 'ship':
        flags.add('shipping_only')
    if 'history' in tags:
        flags.add('purchase_history')
    if 'x' in tags or 'xf' in tags or any(host_of(url) == h or host_of(url).endswith('.' + h) for h in X_HOSTS):
        flags.add('x_entry')
    if tags & {'member', 'lp', 'id'}:
        flags.add('member_id')
    flags = sorted(flags, key=lambda f: [n for n, _ in FLAG_RULES].index(f) if f in [n for n, _ in FLAG_RULES] else 99)

    note_parts = []
    recv = RECV_LABEL.get(recv_kind)
    if recv:
        note_parts.append(recv)
    region = clean_text(attrs.get('data-region'), 12)
    if region:
        note_parts.append('지역 ' + region)
    if flags:
        note_parts.append(' · '.join(FLAG_LABEL.get(f, f) for f in flags))
    # 정가 미반영 사유를 note 에 남긴다
    if price_reason == 'multi_price':
        note_parts.append('복수 가격(택1 등) ' + '/'.join('%d엔' % v for v in pinfo['values']) + ' → priceJpy 미반영')
    elif price_reason == 'out_of_range':
        note_parts.append('가격 확인 필요(페이지 표기 %d엔)' % pinfo['values'][0])
    elif price_reason == 'pending_price_review':
        note_parts.append('정가 재확인 필요(페이지 표기 %d엔)' % pinfo['values'][0])
    elif price_reason == 'price_check_needed':
        note_parts.append('묶음 상품 가격 재확인 필요(페이지 표기 %d엔)' % pinfo['values'][0])
    elif price_reason == 'no_price':
        note_parts.append('가격 표기 없음')
    elif price_reason == 'tax_excluded':
        note_parts.append('세전 표기 → 세후 환산')
    if any(host_of(url) == h or host_of(url).endswith('.' + h) for h in X_HOSTS):
        note_parts.append('원문 X 포스트(본문 자동 확인 불가)')
    note_parts.append('출처 chusen-board.com 자동 수집 후보')

    item = {
        'id': 'cb-%s-%s' % (GAME_SHORT[game], did),
        'game': game,
        'type': 'lottery',
        'title': title,
        'shop': shop,
        'priceJpy': price,
        'deadline': dl.isoformat(timespec='seconds'),
        'deadlineLabel': deadline_label(dl),
        'method': APPLY_LABEL.get(apply_kind, 'Web'),
        'url': url,
        'note': clean_text(' · '.join(note_parts), 220),
        'verifiedAt': verified_date,
    }
    if flags:
        item['flags'] = flags
    return item, price_reason


# ---------------------------------------------------------------- HTTP
def http_get(url, timeout=25.0, wait=1.5):
    """(status, bytes, text, error). 200 만 파싱 대상. 4xx(408/425/429 제외)는 재시도 없음, 429/5xx 는 백오프 2회."""
    last_err = None
    delays = [0.0, wait * 2, wait * 5]
    for i in range(3):
        if i:
            time.sleep(delays[i])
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
            if e.code in (403, 404, 410, 400, 401, 405):
                return e.code, b'', '', last_err
            if e.code in (408, 425, 429) or e.code >= 500:
                continue
            return e.code, b'', '', last_err
        except Exception as e:  # URLError, timeout, ssl ...
            last_err = '%s: %s' % (type(e).__name__, e)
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
        if u in seen_urls:
            errs.append('dup url %r' % u[:80])
        seen_urls.add(u)
        dl_s = it.get('deadline')
        if dl_s:
            if not re.match(r'^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}\+09:00$', str(dl_s)):
                errs.append('item[%d] deadline not +09:00 ISO %r' % (i, str(dl_s)[:40]))
            else:
                d = datetime.datetime.fromisoformat(str(dl_s))
                if str(it.get('deadlineLabel') or '') != deadline_label(d):
                    errs.append('item[%d] deadlineLabel mismatch %r' % (i, str(it.get('deadlineLabel'))))
        pj = it.get('priceJpy')
        if pj is not None:
            if not isinstance(pj, int) or isinstance(pj, bool) or pj < PRICE_MIN or pj > PRICE_MAX:
                errs.append('item[%d] priceJpy out of guard %r' % (i, pj))
    return errs


def lottery_null_ratio(items):
    """마감이 있는(추첨) 항목 중 priceJpy null 비율."""
    lot = [it for it in items if isinstance(it, dict) and it.get('deadline')]
    if not lot:
        return 0.0
    return sum(1 for it in lot if it.get('priceJpy') is None) / float(len(lot))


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
        'candidatesFiltered': {}, 'priceReasons': {},
        'added': 0, 'skippedByCap': 0, 'totalAfter': 0,
        'nullPriceRatio': {}, 'safe': False, 'changed': False, 'wrote': False,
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

    # 2) 마감 지난 항목 제거 (now < deadline 정밀 비교)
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
        sr = {'url': src, 'status': None, 'bytes': 0, 'articles': 0, 'selected': 0,
              'matched': 0, 'amazonBanners': 0, 'error': None}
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
            sr['amazonBanners'] = len(p.amazon)  # 역할 분담상 신규 수집 제외
            for art in p.articles:
                attrs = art['attrs']
                cls = (attrs.get('class') or '').split()
                # 선택자: article.card[data-tap][data-id] — Amazon PR(.amc-c)는 article 이 아니므로 애초에 없음
                if 'data-tap' not in attrs or not (attrs.get('data-id') or '').strip():
                    continue
                # 마감된 지난 추첨(closed)과 상품 이벤트(ev)는 후보에서 뺀다.
                if 'closed' in cls or 'ev' in cls:
                    continue
                sr['selected'] += 1
                if not GAME_MAP.get((attrs.get('data-game') or '').strip()):
                    report['candidatesFiltered']['game_filtered'] = report['candidatesFiltered'].get('game_filtered', 0) + 1
                    continue
                sr['matched'] += 1
                item, reason = build_lottery_candidate(art, now, verified_date)
                if item is None:
                    report['candidatesFiltered'][reason] = report['candidatesFiltered'].get(reason, 0) + 1
                    if reason in ('price_outlier', 'bad_url', 'bad_deadline', 'bad_id', 'not_started'):
                        report['anomalies'].append({'reason': reason, 'id': attrs.get('data-id')})
                else:
                    report['priceReasons'][reason] = report['priceReasons'].get(reason, 0) + 1
                    candidates.append(item)
            if sr['amazonBanners']:
                report['candidatesFiltered']['amazon_role_excluded'] = (
                    report['candidatesFiltered'].get('amazon_role_excluded', 0) + sr['amazonBanners'])
        report['sources'].append(sr)

    report['candidatesParsed'] = len(candidates)

    # 4) 중복 제거(id/url) + 같은 (game, shop, title) 중복 제거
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
         'priceJpy': it['priceJpy'], 'shop': it['shop'], 'url': it['url'],
         'flags': it.get('flags', [])}
        for it in add_list[:12]
    ]
    merged = kept + add_list
    merged.sort(key=sort_key)
    report['totalAfter'] = len(merged)

    # 5) 가드
    before_null = lottery_null_ratio(kept)
    after_null = lottery_null_ratio(merged)
    report['nullPriceRatio'] = {'before': round(before_null, 3), 'after': round(after_null, 3)}
    if not any_source_ok:
        report['guards'].append('no_source_ok')
    if report['candidatesParsed'] == 0:
        report['guards'].append('zero_candidates')
    if report['totalAfter'] == 0:
        report['guards'].append('zero_result')
    if report['kept'] > 0 and report['totalAfter'] < report['kept'] * 0.5:
        report['guards'].append('too_many_removed')
    if report['added'] >= 5 and (after_null - before_null) > 0.35:
        report['guards'].append('null_price_spike')
    sanity = validate_items(merged)
    if sanity:
        report['guards'].append('validation_failed')
        report['anomalies'].extend(sanity[:10])
    report['safe'] = len(report['guards']) == 0

    old_sig = json.dumps([{k: it.get(k) for k in ('id', 'deadline', 'url', 'priceJpy', 'title', 'verifiedAt')} for it in old_items],
                         ensure_ascii=False, sort_keys=True)
    new_sig = json.dumps([{k: it.get(k) for k in ('id', 'deadline', 'url', 'priceJpy', 'title', 'verifiedAt')} for it in merged],
                         ensure_ascii=False, sort_keys=True)
    report['changed'] = (old_sig != new_sig)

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
        print('  source %s -> HTTP %s (%d bytes) articles=%d selected=%d matched=%d amazon(banners,excluded)=%d%s' % (
            s['url'], s['status'], s['bytes'], s['articles'], s['selected'], s['matched'], s['amazonBanners'],
            (' error=' + str(s['error'])) if s['error'] else ''))
    print('  existing=%d expiredRemoved=%d kept=%d' % (report['existing'], report['expiredRemoved'], report['kept']))
    print('  candidates: parsed=%d valid=%d new=%d added=%d skippedByCap=%d' % (
        report['candidatesParsed'], report['candidatesValid'], report['candidatesNew'], report['added'], report['skippedByCap']))
    print('  filtered=%s' % json.dumps(report['candidatesFiltered'], ensure_ascii=False, sort_keys=True))
    print('  priceReasons=%s nullPriceRatio=%s' % (
        json.dumps(report['priceReasons'], ensure_ascii=False, sort_keys=True), json.dumps(report['nullPriceRatio'], ensure_ascii=False)))
    print('  totalAfter=%d safe=%s changed=%s wrote=%s guards=%s' % (
        report['totalAfter'], report['safe'], report['changed'], report['wrote'], report['guards']))
    if report['anomalies']:
        print('  anomalies(%d): %s' % (len(report['anomalies']), json.dumps(report['anomalies'][:8], ensure_ascii=False)))
    if report['addedSample']:
        print('  addedSample: %s' % json.dumps(report['addedSample'][:4], ensure_ascii=False))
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
