# ☕ 카공이 - 서울 근처 카공 카페 안내 챗봇

Groq API 로 만든 터미널 챗봇입니다.
사용자가 있는 서울의 동네·역을 알려주면, **근처(반경 1km)에서 공부나 노트북 작업하기 좋은 카페**를 추천해 줍니다.

카페 정보를 미리 넣어 두거나 AI 가 지어내지 않도록, 질문할 때마다 **구글 지도(Places API)에서 실제 카페·영업시간·리뷰를 검색**하고
그 안의 정보로만 답합니다.

- 📍 위치를 말하지 않으면 먼저 위치를 물어봄
- 🔎 구글 지도에서 근처 카페·스터디카페를 찾아 가까운 순으로 정렬 (거리 표시)
- ⭐ 평점, 영업시간, 지금 영업 중 여부, 방문자 리뷰를 함께 가져옴
- 📝 리뷰에서 콘센트·와이파이·좌석·조용함 같은 카공 관련 내용만 뽑아 '카공 포인트'로 정리 (출처 표시)
- 🕒 영업시간은 *구글 지도 기준, 변동 가능* 으로 표시. 정보가 없으면 "확인 안 됨"
- 🗺️ 카페마다 구글 지도·네이버 지도 링크
- 📰 (선택) 네이버 블로그 후기·네이버 카페 글로 카공 정보 보충
- 💬 이전 대화와 위치를 기억해서 "그 중에 지금 열려 있는 곳은?" 같은 이어지는 질문 가능
- 🚫 서울이 아닌 지역은 정중히 거절

## 사용 기술

| 항목 | 내용 |
|------|------|
| 언어 | Python 3.11 |
| LLM API | [Groq](https://console.groq.com) · 모델 `openai/gpt-oss-20b` |
| 지도 API | [Google Places API (New)](https://developers.google.com/maps/documentation/places/web-service/text-search) - Text Search |
| 검색 API (선택) | [NAVER API HUB](https://www.ncloud.com/product/applicationService/naverApiHub) - 블로그 검색 (`/search/v1/blog`), 카페글 검색 (`/search/v1/cafearticle`) |
| 라이브러리 | `groq`, `python-dotenv`, `requests` |

## 실행 방법

```bash
# 1. 패키지 설치
pip install -r requirements.txt

# 2. .env 파일 만들기 (.env.example 을 복사한 뒤 본인 키 입력)
copy .env.example .env        # Windows
# cp .env.example .env        # macOS / Linux

# 3. 실행
python v07_04_chatbot_lab.py
```

### `.env` 설정

```
GROQ_API_KEY=gsk_여기에-본인-키
GOOGLE_MAPS_API_KEY=여기에_구글_API_키
NAVER_CLIENT_ID=여기에_네이버_client_id          # 선택
NAVER_CLIENT_SECRET=여기에_네이버_client_secret  # 선택
```

| 키 | 필수 | 발급 방법 |
|----|:----:|-----------|
| `GROQ_API_KEY` | ✅ | https://console.groq.com/keys |
| `GOOGLE_MAPS_API_KEY` | ✅ | [Google Cloud 콘솔](https://console.cloud.google.com) → 프로젝트 만들기 → 결제 계정 연결 → **Places API (New)** 사용 설정 → 사용자 인증 정보 → API 키 만들기 |
| `NAVER_CLIENT_ID` / `NAVER_CLIENT_SECRET` | 선택 | [네이버 클라우드 플랫폼](https://www.ncloud.com) 가입 → 콘솔 → Application Services → **NAVER API HUB** → 서비스 이용 신청 → Application 등록(**블로그**, **카페** 검색 API 선택) → Client ID / Secret. 없으면 네이버 후기 없이 동작 |

> `.env` 는 `.gitignore` 에 등록되어 있어 GitHub 에 올라가지 않습니다.
> 구글 Places API 는 결제 계정 연결이 필요하지만, 월 무료 사용량 안에서 과제 수준으로는 비용이 들지 않습니다.
> API 키는 Google Cloud 콘솔에서 **Places API 만 쓰도록 제한**해 두는 것을 권장합니다.
> 네이버 검색 API 는 2026-07-31 부터 네이버 개발자센터에서 신규 신청이 막히고 **NAVER API HUB** 에서만 발급됩니다 ([공지](https://developers.naver.com/notice/article/32530)). 현재 한시적 무료입니다.

## 동작 방식

```
나: 강남역 근처 카공 카페 추천해줘
 │
 ① Groq: 질문에서 위치·조건 추출 → {"place": "강남역", "keyword": ""}
 ② 구글 지도 검색 "강남역" → 서울 주소인 결과의 좌표
 ③ 구글 지도 검색 "노트북 하기 좋은 카페", "스터디카페" (② 좌표 주변 우선)
      → 카페만, 반경 1km 이내만, 가까운 순 최대 5곳
      → 평점·영업시간·지금 영업 중·리뷰(카공 관련 문장만 발췌)
 ④ (선택) 카페마다 네이버 블로그·카페글 검색 "OO 카공" → 후기 요약 (블로그는 작성일 포함)
 ⑤ Groq: [검색 결과] 안에서만 최대 3곳 추천
```

## 실행 예시

```
☕ 카공이: 안녕하세요! 서울에서 공부·노트북 작업하기 좋은 카페를 찾아드려요.
☕ 카공이: 지금 어디 근처에 계세요? (예: 강남역, 신촌, 합정)  — 종료: exit

나: 강남역 근처 카공 카페 추천해줘
   (구글 지도에서 주변 카페와 리뷰를 찾는 중…)
☕ 카공이: ① OO카페 강남점 (약 170m) ★4.4
- 주소: 서울특별시 강남구 ...
- 카공 포인트: 2층에 콘센트 자리가 많아 노트북 작업하기 좋음 (구글 리뷰)
- 영업시간: 월~금 08:00~22:00, 토~일 10:00~21:00 (구글 지도 기준, 변동 가능) 지금 영업 중
- 지도: https://maps.google.com/?cid=..., https://map.naver.com/p/search/...
...
거리는 직선거리 기준이에요. 길찾기는 지도 링크에서 확인하세요.

나: 부산 서면은?
☕ 카공이: 서울에서 '부산 서면'을(를) 찾지 못했어요. 서울의 동네·역 이름으로 알려주세요.

나: exit
☕ 카공이: 공부 화이팅! 다음에 또 찾아주세요.
```

## 한계

- 영업시간·리뷰는 구글 지도에 등록된 정보 기준이라 실제와 다를 수 있습니다 (답변에 "변동 가능" 표시).
- 거리는 직선거리입니다. 실제 이동 경로는 지도 링크의 길찾기로 확인하세요.
- 구글 지도 검색은 검색어당 일부 결과만 주기 때문에, 근처의 모든 카페를 찾지는 못합니다.
- 네이버 지도는 가게 상세 정보(영업시간·리뷰)를 주는 공식 API 가 없고 자동 수집(크롤링)을 금지하고 있어, 링크로만 연결합니다.
