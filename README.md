# ☕ 카공이 - 서울 공부·노트북 카페 안내 챗봇

서울에서 **공부하거나 노트북 작업하기 좋은 카페**를 추천해 주는 웹 챗봇입니다.
Groq API(`openai/gpt-oss-20b`)로 답변을 만들고, 추천한 가게 이름을 누르면 **네이버 지도 검색**이 열립니다.

- 동네·역 이름으로 질문 → 콘센트·와이파이·좌석·소음·영업시간 관점으로 최대 3곳 추천
- 이전 대화를 기억해서 "그럼 밤늦게까지 하는 곳은?" 같은 이어지는 질문 가능
- 서울 외 지역 질문은 정중히 거절
- Groq 한도 소진 시 Gemini 로 자동 전환 (선택)
- 네이버 지역 검색 키가 있으면 실제 가게 목록을 조회해서 추천 (선택)

## 실행 방법

```bash
# 1. 패키지 설치
python -m pip install -r requirements.txt

# 2. 환경변수 파일 만들기 (.env.example 을 복사해서 키 입력)
copy .env.example .env        # Windows
# cp .env.example .env        # macOS / Linux

# 3. 실행
python app.py
```

4. 브라우저에서 http://127.0.0.1:5000 접속

### `.env` 설정

| 변수 | 필수 | 발급처 |
|------|:----:|--------|
| `GROQ_API_KEY` | ✅ | https://console.groq.com/keys |
| `GEMINI_API_KEY` | 선택 | https://aistudio.google.com/apikey (Groq 한도 소진 시 대체) |
| `NAVER_CLIENT_ID` / `NAVER_CLIENT_SECRET` | 선택 | https://developers.naver.com (애플리케이션 등록 → 검색 API) |
| `GROQ_MODEL` / `GEMINI_MODEL` | 선택 | 기본값 `openai/gpt-oss-20b` / `gemini-2.5-flash-lite` |

> `.env` 는 `.gitignore` 에 등록되어 있어 GitHub 에 올라가지 않습니다.

## 동작 방식

```
사용자 질문 ─▶ Flask /chat ─▶ (네이버 키 있으면) 검색어 생성 → 네이버 지역 검색 → 서울 주소만 남김
                              │
                              ▼
                 시스템 프롬프트 = 카공이 규칙 + cafes.json 지식 (+ 검색 결과)
                              │
                              ▼
                 Groq 호출 (실패 시 Gemini) ─▶ 답변 속 [[가게명]] → 네이버 지도 링크
```

- **가게 이름 지어내기 방지**: 구체적인 가게 이름은 `cafes.json` 이나 검색 결과에 있는 것만 쓰고, 없으면 `[[강남역 할리스]]` 같은 *동네 + 프랜차이즈* 검색어로 안내하도록 프롬프트에 규칙을 넣었습니다.
- **`cafes.json`**: 프랜차이즈별 카공 특징, 알려진 대형 매장, 동네별 팁을 담은 기본 지식입니다. 직접 수정해서 추천 내용을 바꿀 수 있습니다.

## 파일 구성

```
.
├─ app.py             Flask 서버 + Groq/Gemini 호출 + 네이버 검색
├─ cafes.json         카페·동네 기본 지식
├─ templates/
│  └─ index.html      채팅 화면 (다크 모드 지원)
├─ requirements.txt
├─ .env.example       환경변수 예시 (실제 키는 .env 에)
└─ .gitignore
```

## 주의

영업시간·좌석·노트북 사용 정책은 매장마다 다르고 바뀔 수 있습니다. 방문 전 지도 앱에서 확인하세요.
