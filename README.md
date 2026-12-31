# 한·일 포카 시세표 — 정적 웹 v3

일본판 포켓몬 카드 PSA 10 통합 시세 DB **237종** + 전 세계 포켓몬 카드 **TCGdex 실시간 검색** + 계산기.

## 데이터 구성 (총 237종 · 크림 ID 중복 0)
| 그룹 | 종목 | 데이터 기준일 | 원본 |
|---|---:|---|---|
| 장기투자 TOP 22 | 22 | 2026-12-29 | `invest29/invest_rows29.json` |
| 태그팀 GX | 104 | 2026-12-26 | `tagteam_table_20261226.csv` |
| 재채점 후보 | 14 | 2026-12-29 | `work/cand/cand_scored.json` |
| 프로모·확장 | 8 | 2026-12-26 | `invest26/invest_rows.json` · `extra26/calc.json` |
| 뮤츠 55 | 45 (기존 중복 10종 제외) | 2026-11-27 | `mewtwo_psa10_kream_20261127.csv` |
| 뮤 51 | 44 (기존 중복 7종 제외) | 2026-12-07 | `mew_psa10_kream_20261207.csv` |

- **추천 매입가(☆☆☆) 유동성 3단계 등급** (2026-12-31 확정):
  - **A급 −15%**: 최근 2개월 내 크림 체결 + 대표 인기 캐릭터(리자몽·피카츄·뮤츠·뮤·레쿠쟈·블래키·팬텀) 또는 SA·특일 등급 / SNK 실착지 200만 원 이상 고가 프로모
  - **B급 −20%**: 최근 3개월 내 체결은 있으나 A 기준 미해당 (일반 SR·태그팀·중위 프로모 등)
  - **C급 −30%**: 최근 체결 없음 또는 3개월 이상 공백
  - 공통 상한: `추천가 = min(SNK 실착지 × 등급비율, 크림 최근 일반 체결가)` → 1만 원 단위 내림. 크림 체결 기록이 없을 때만 SNK 비례값 단독.
  - SNK 실착지가 없는 카드(뮤츠·뮤 확장 DB)는 등급만 표시하고 추천가는 산출하지 않음.
- **태그팀 55번(657525)·62번(657804)**: SNK PSA10 최저호가가 없어(SNK 페이지 PSA10 `hasListing=false`) 추천가 산출 불가. CSV에도 값 없음. 대신 SNK PSA10 최근 체결 실측(657525 ¥18,500 / 26-12-20, 657804 ¥18,000 / 26-11-02)을 상세 시트에 표시.
- 데이터 기준일은 카드별 `dataDate`로 구분. 뮤츠·뮤 확장 DB 가격은 11-27 / 12-07 기준으로 오래됐을 수 있음.

## 파일
- `index.html` — 앱 본체 (시세표·계산기·관심/보유·TCGdex 전체 카드 검색), 외부 CDN 없음
- `thumbs/card_01~22.jpg` — TOP 22, `thumbs/tt_{kid}.jpg` — 태그팀 GX, `thumbs/ext_{kid}.jpg` — 병합 카드(로컬 원본 있는 것만; 없으면 폴백)
- `_headers` — CSP(img-src assets.tcgdex.net, connect-src api.tcgdex.net 포함) · 캐시
- `robots.txt`

## 전체 카드 실시간 검색 (TCGdex)
- `https://api.tcgdex.net/v2/{en|ja}/cards?name=...` — CORS `*` 확인. 한국어판(`/ko`)은 239장만 있어 영문·일본판을 사용.
- 한글 포켓몬 이름은 내장 이름 맵(PokeAPI 1025종)으로 영문/일문으로 자동 변환 (예: 리자몽 → Charizard / リザードン).
- 결과 카드: 사진(`assets.tcgdex.net ... /low.webp`) · 이름 · 세트 · 번호 · 희귀도 · HP · 타입 · TCGdex 해외 참고 시세.
- 버튼: 크림 검색 / 스니커덩크 검색 / 이베이 검색 / 메루카리 검색(새 탭), 계산기로 가져오기(계산기 탭 + 카드 컨텍스트).
- 유저 검색마다 크림·SNK를 크롤링하지 않음(Cloudflare IP 차단).

## 모바일 뒤로가기 (history/popstate)
- 카드 상세 시트를 열면 `history.pushState({view:'sheet'})` → 뒤로가기 시 시트만 닫힘.
- 탭 이동 시 `#calc` / `#mine`, 전체 검색 시 `#search` 히스토리 → 뒤로가기 시 이전 탭(시세표)으로 복귀.
- 시세표 기본 화면(board)·시트 닫힘일 때만 페이지를 이탈.
- 닫기 버튼/배경 클릭은 `history.back()`으로 히스토리를 비워 중복을 남기지 않음.

## 링크
- 유튜브: https://www.youtube.com/@todaycarddrop
- 쿠팡 파트너스: 카드 슬리브 https://link.coupang.com/a/jRR7SXaGFU · 탑로더 https://link.coupang.com/a/jRR8UDvtx7 · 자석케이스 https://link.coupang.com/a/jRSal5FwbY
- 대가성 문구: "이 포스팅은 쿠팡 파트너스 활동의 일환으로, 이에 따른 일정액의 수수료를 제공받습니다."

## 개인정보
- 태그팀 CSV의 `상태`(보유 여부)·`비고` 등 개인 정보 컬럼은 공개 데이터에서 제외. 관심·보유·매입가는 방문자 브라우저 `localStorage`에만 저장.
