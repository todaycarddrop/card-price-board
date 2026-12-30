# 한·일 포카 시세표 — 정적 웹 배포 패키지 v2

일본판 포켓몬 카드 PSA 10 통합 시세표 (**총 126종**)
- 장기투자 TOP 22종 — 데이터 기준 **2026-12-29** (`invest29/invest_rows29.json`)
- 태그팀 GX 104종 — 데이터 기준 **2026-12-26** (`tagteam_table_20261226.csv`, 크림 값은 12/25 21:45 수집)

외부 CDN·서버·빌드 없이 `index.html` + `thumbs/`만으로 열립니다.

## 구성
- `index.html` — 앱 본체 (통합 검색·필터·정렬, 카드 상세 시트, 실결제·역산 계산기, 관심·보유)
- `thumbs/card_01~22.jpg` — 장기투자 TOP 22 썸네일 (가로 320px JPEG)
- `thumbs/tt_{크림ID}.jpg` — 태그팀 GX 104종 썸네일 (약 216×300 JPEG, 크림 crop 원본 축소)
- `robots.txt` — 검색 크롤링 허용
- `_headers` — Cloudflare Pages용 보안(CSP)·캐시 헤더 (GitHub Pages에서는 무시됨)
- `README.md` — 이 문서

## 1) Cloudflare Pages (드래그 앤 드롭)
1. https://dash.cloudflare.com → Workers & Pages → Create → Pages → Upload assets
2. 프로젝트 이름 입력(예: `card-price-board`) → Create project
3. 이 폴더 내용물(`index.html`, `thumbs/`, `robots.txt`, `_headers`)을 통째로 드래그 앤 드롭 — ZIP(`card_price_board_web_v2_20261231.zip`)을 올려도 됨
4. Deploy site → `https://<프로젝트>.pages.dev` 접속

## 2) GitHub Pages
1. github.com에서 새 저장소(Public) 생성
2. 이 폴더 안 파일 전체(`index.html`, `thumbs/`, `robots.txt`, `README.md`)를 저장소 루트에 업로드
3. Settings → Pages → Source: Deploy from a branch → Branch: `main` / `(root)` → Save
4. 1~2분 뒤 `https://<아이디>.github.io/<저장소>/` 접속

## 메모
- **검색**: 카드명(한글)·번호(`095/081`, `056/054`)·세트명(`태그볼트`)·등급(`SA`/`SR`/`RR`)·크림 ID 즉시 검색. `＆`/`&`, 공백은 무시.
- **필터**: 전체 / 장기투자 TOP 22 / 태그팀 GX + 등급(SA·SR·RR·프로모·기타) + `☆☆☆ 추천 이하` 토글
- **정렬**: 추천순 / 할인율(근접도)순 / 추천가 높은순 / 낮은순 / 팝수 적은순
- **추천가(☆☆☆)**: SNK 실착지 200만↑ ×75% · 200만↓ ×80% (1만 원 단위 내림). 장기투자 TOP 22는 크림 최근 체결가 상한을 씌운 `min` 값.
- **자료 없음 2종**(크림 657525·657804): SNK PSA 10 호가가 없어 추천가 없이 목록·상세에 `자료 없음`으로 표시됩니다.
- 태그팀 GX의 `상태`(보유 여부) 컬럼은 공개 페이지에 넣지 않았습니다. 관심·보유는 방문자 브라우저에서 직접 체크합니다.
- **관심·보유·매입가**는 방문자 브라우저 `localStorage`에만 저장됩니다(서버 없음).
- **데이터 갱신**: `index.html` 안 `const CARDS = [...]` 배열만 교체하고 `thumbs/` 이미지를 바꾸면 됩니다.
- 도메인이 정해지면 `index.html`의 주석 자리에 `og:url`·`og:image` 절대주소를 넣으면 공유 미리보기 카드가 붙습니다.
- 투자 판단 참고용 · 데이터 기준: 2026-12-29(TOP 22) / 2026-12-26(태그팀 GX)
