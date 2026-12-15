# 261215_bucheon_chatbot_jsj

Groq API 로 만든 웹 챗봇 — 서울 카공(공부·노트북) 카페 안내 **카공이** ☕

동네·역 이름을 말하면 **네이버에서 실제 카페를 검색**하고, 빠진 정보(영업시간·카공 포인트·평점)는
**블로그 → 네이버 카페 글 → 구글 지도** 순서로 찾아 채운 뒤 공부나 노트북 작업하기 좋은 카페를 추천해 줍니다.
카페 정보를 미리 넣어 두거나 AI 가 지어내지 않고, 모든 정보에 출처(예: *블로그 후기 2026.11 기준, 변동 가능*)를 붙입니다.

## 기능

- 💬 웹 채팅 화면에서 "신촌역 근처 조용한 카페"처럼 자유롭게 질문
- 🔎 질문마다 **네이버 지역 검색**으로 서울 카페 최대 5곳을 실시간 검색 (스터디카페는 제외)
- 📝 카페마다 빠진 정보를 **블로그 → 네이버 카페 글 → 구글 지도** 순서로 찾고, 찾으면 다음 단계는 건너뜀 (5곳 동시 조사)
- ⭐ 영업시간·카공 포인트(콘센트·와이파이·조용함 등)·평점을 근거로 최대 3곳 추천, 정보마다 출처와 *변동 가능* 표시
- 🗺️ 추천된 카페 이름을 누르면 **네이버 지도**가 열림 (같은 이름의 다른 지점이 섞이지 않도록 '카페이름 + 구'로 검색)
- 🧠 이전 대화를 기억해서 "그 중에 콘센트 많은 곳은?" 같은 이어지는 질문 가능
- 📍 위치를 말하지 않으면 먼저 동네를 물어보고, 서울이 아닌 지역은 정중히 거절
- 🔁 Groq 무료 한도를 다 쓰면 `gpt-oss-20b` → `gpt-oss-120b` → Gemini 순서로 자동 전환

## 파일 구성

```
261215_bucheon_chatbot_jsj/
├─ app.py               Flask 서버: Groq 호출 + 네이버·구글 검색 + /chat API
├─ templates/
│  └─ index.html        채팅 화면 (카페 이름 → 네이버 지도 링크, 다크 모드 지원)
├─ requirements.txt     필요한 패키지
├─ .env.example         API 키 예시 (실제 키는 .env 에)
├─ .gitignore           .env 를 GitHub 에 올리지 않도록 제외
└─ README.md
```

## 설치

```bash
python -m pip install -r requirements.txt
```

`requirements.txt`: `flask`, `groq`, `python-dotenv`, `requests`

## API 키 설정

`.env.example` 을 복사해 `.env` 를 만들고 본인 키를 넣습니다.

```bash
copy .env.example .env        # Windows
# cp .env.example .env        # macOS / Linux
```

```
GROQ_API_KEY=gsk_여기에-본인-키
NAVER_CLIENT_ID=여기에_네이버_키_ID
NAVER_CLIENT_SECRET=여기에_네이버_시크릿
GOOGLE_MAPS_API_KEY=여기에_구글_API_키
GEMINI_API_KEY=여기에_gemini_키
```

| 키 | 필수 | 발급처 |
|----|:----:|--------|
| `GROQ_API_KEY` | ✅ | https://console.groq.com/keys |
| `NAVER_CLIENT_ID`, `NAVER_CLIENT_SECRET` | ✅ | [NAVER API HUB](https://www.ncloud.com) → 애플리케이션 등록 → 검색 API(지역·블로그·카페글) 선택 → 키 발급 (2026.07.31부터 네이버 개발자센터 대신 여기서 신청) |
| `GOOGLE_MAPS_API_KEY` | ✅ | [Google Cloud 콘솔](https://console.cloud.google.com) → 프로젝트 → 결제 계정 연결 → **Places API (New)** 사용 설정 → API 키 만들기 |
| `GEMINI_API_KEY` | 선택 | https://aistudio.google.com/apikey (Groq 한도를 다 쓰면 대신 사용) |

> `.env` 는 `.gitignore` 에 들어 있어 GitHub 에 올라가지 않습니다.

## 실행

```bash
python app.py
```

브라우저에서 http://127.0.0.1:5000 접속

## 동작 흐름도 (Flowchart)

```mermaid
flowchart TD
    A[사용자 질문<br/>예: 신촌역 근처 조용한 카페] --> B[Flask /chat]
    B --> C{Groq: 검색어 만들기}
    C -- 서울 밖 지역 --> D[서울만 안내한다고 답변]
    C -- 동네 모름 --> E[어느 동네인지 되묻기]
    C -- 신촌역 조용한 카페 --> F[네이버 지역 검색<br/>서울 카페 최대 5곳]
    F --> G1[① 네이버 블로그<br/>영업시간·카공 후기]
    G1 -- 빠진 정보 있음 --> G2[② 네이버 카페 글]
    G2 -- 빠진 정보 있음 --> G3[③ 구글 지도<br/>평점·영업시간·리뷰]
    G1 -- 다 찾음 --> H
    G2 -- 다 찾음 --> H
    G3 --> H[Groq: 검색된 카페 안에서만<br/>최대 3곳 추천 + 출처 표시]
    H --> I[화면에 답변 표시<br/>카페 이름 → 네이버 지도 링크]
    C -. Groq 한도 초과 .-> J[gpt-oss-120b → Gemini 로 자동 전환]
    H -. Groq 한도 초과 .-> J
```

## 실행 화면

![실행 화면](docs/screenshot.png)

## 사용 모델

| 용도 | 모델 / API |
|------|-----------|
| 대화·추천 (기본) | Groq `openai/gpt-oss-20b` |
| Groq 한도 초과 시 1차 대체 | Groq `openai/gpt-oss-120b` |
| Groq 한도 초과 시 2차 대체 | Google `gemini-3.5-flash-lite` (OpenAI 호환 API) |
| 카페 검색 | NAVER API HUB 검색 — 지역 |
| 정보 보충 ①② | NAVER API HUB 검색 — 블로그, 카페글 |
| 정보 보충 ③ | Google Places API (New) — Text Search |

> 프롬프트(AI 지시문)는 토큰을 아끼려고 영어로 작성했고, 답변은 한국어로 나옵니다. (한국어 대비 약 30% 적은 토큰)
