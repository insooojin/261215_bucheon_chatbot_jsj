"""서울 공부·노트북 카페 안내 챗봇 '카공이' (Groq API + Flask)

- 기본: Groq (openai/gpt-oss-20b)
- Groq 한도 소진 시: Gemini 로 자동 전환 (GEMINI_API_KEY 가 있을 때)
- 네이버 지역 검색 키가 있으면 실제 가게 목록을 조회해서 그 안에서만 추천
"""

import json
import os
import re
import sys
from pathlib import Path

import httpx
from dotenv import load_dotenv
from flask import Flask, jsonify, render_template, request
from groq import APIError, Groq, RateLimitError

BASE_DIR = Path(__file__).parent
load_dotenv(BASE_DIR / ".env")


def env(name, default=""):
    """환경변수 읽기. .env.example 의 '여기에_...' 자리표시는 없는 값으로 취급."""
    value = os.getenv(name, default).strip()
    return "" if value.startswith("여기에") else value


GROQ_API_KEY = env("GROQ_API_KEY")
GEMINI_API_KEY = env("GEMINI_API_KEY")
NAVER_CLIENT_ID = env("NAVER_CLIENT_ID")
NAVER_CLIENT_SECRET = env("NAVER_CLIENT_SECRET")
GROQ_MODEL = env("GROQ_MODEL", "openai/gpt-oss-20b")
GEMINI_MODEL = env("GEMINI_MODEL", "gemini-2.5-flash-lite")
GEMINI_URL = "https://generativelanguage.googleapis.com/v1beta/openai/chat/completions"
NAVER_URL = "https://openapi.naver.com/v1/search/local.json"
MAX_HISTORY = 20  # 모델에 보내는 최근 대화 개수

groq_client = Groq(api_key=GROQ_API_KEY) if GROQ_API_KEY else None
CAFES = json.loads((BASE_DIR / "cafes.json").read_text(encoding="utf-8"))


def build_knowledge():
    """cafes.json 을 시스템 프롬프트에 넣을 텍스트로 변환."""
    lines = ["[프랜차이즈 특징]"]
    lines += [f"- {c['name']}: {c['tip']}" for c in CAFES["chains"]]
    lines.append("[알려진 장소]")
    lines += [f"- {p['name']} ({p['area']}): {p['tip']}" for p in CAFES["places"]]
    lines.append("[동네별 팁]")
    lines += [f"- {a['name']}: {a['tip']}" for a in CAFES["areas"]]
    return "\n".join(lines)


SYSTEM_PROMPT = f"""너는 '카공이'야. 서울에서 공부하거나 노트북 작업하기 좋은 카페를 안내하는 챗봇이야.

규칙:
1. 항상 한국어로, 친절하고 간결하게 답해. 추천은 최대 3곳.
2. 서울 지역만 안내해. 서울이 아닌 지역을 물으면 서울만 안내할 수 있다고 정중히 말해.
3. 카페·공부 장소와 관계없는 질문에는 짧게 답하고 카페 이야기로 자연스럽게 돌아와.
4. 가게 이름을 지어내지 마. 구체적인 가게 이름은 아래 [참고 지식] 또는 [실시간 검색 결과]에 있는 것만 써.
   목록에 없으면 '동네 + 프랜차이즈/스터디카페' 형태의 검색어로 안내해 (예: [[강남역 할리스]]).
5. 추천하는 가게 이름·검색어는 하나도 빠짐없이 [[ ]] 로 감싸 (예: [[테라로사 포스코센터점]]). 화면에서 네이버 지도 링크로 바뀌어.
6. 추천할 때는 콘센트, 와이파이, 좌석, 소음, 영업시간 같은 '카공' 관점의 이유를 한 줄씩 붙여.
   단, [참고 지식]에 없는 사실(콘센트가 많다, 24시간 영업 등)은 단정하지 말고 '~한 편이에요', '확인이 필요해요'처럼 말해.
7. 영업시간·노트북 정책은 바뀔 수 있으니 방문 전 확인하라고 마지막에 한 번만 짧게 알려줘.
8. 마크다운 표나 제목(#)은 쓰지 말고, 줄바꿈과 '-' 목록만 사용해.

[참고 지식]
{build_knowledge()}
"""

QUERY_PROMPT = """사용자의 마지막 질문을 보고 네이버 지역 검색어를 만들어.
- 서울의 특정 동네·역이 언급되면 '동네 카페' 형태의 2~3 단어 검색어 (예: 강남역 대형카페, 신촌 스터디카페, 합정 북카페)
- 서울이 아닌 지역이거나 동네가 없으면 NONE
검색어 또는 NONE 만 출력해."""


def call_llm(messages, temperature=0.7):
    """Groq 로 호출하고, 한도 초과·오류 시 Gemini 로 전환."""
    if groq_client:
        try:
            res = groq_client.chat.completions.create(
                model=GROQ_MODEL, messages=messages, temperature=temperature
            )
            return res.choices[0].message.content.strip()
        except (RateLimitError, APIError) as e:
            if not GEMINI_API_KEY:
                raise
            print(f"[Groq 오류 → Gemini 전환] {e}", file=sys.stderr)

    res = httpx.post(
        GEMINI_URL,
        headers={"Authorization": f"Bearer {GEMINI_API_KEY}"},
        json={"model": GEMINI_MODEL, "messages": messages, "temperature": temperature},
        timeout=60,
    )
    res.raise_for_status()
    return res.json()["choices"][0]["message"]["content"].strip()


def naver_search(query):
    """네이버 지역 검색 → 서울 주소인 가게만 반환."""
    res = httpx.get(
        NAVER_URL,
        params={"query": query, "display": 5, "sort": "comment"},
        headers={
            "X-Naver-Client-Id": NAVER_CLIENT_ID,
            "X-Naver-Client-Secret": NAVER_CLIENT_SECRET,
        },
        timeout=10,
    )
    res.raise_for_status()
    shops = []
    for item in res.json().get("items", []):
        address = item.get("roadAddress") or item.get("address", "")
        if not address.startswith("서울"):
            continue
        shops.append({
            "name": re.sub(r"<[^>]+>", "", item["title"]),  # <b> 태그 제거
            "category": item.get("category", ""),
            "address": address,
        })
    return shops


def search_context(history):
    """네이버 키가 있으면 검색어를 만들어 실제 가게 목록을 프롬프트용 텍스트로 반환."""
    if not (NAVER_CLIENT_ID and NAVER_CLIENT_SECRET):
        return ""
    query = call_llm(
        [{"role": "system", "content": QUERY_PROMPT}, history[-1]], temperature=0
    ).strip().strip('"')
    if not query or "NONE" in query.upper():
        return ""
    try:
        shops = naver_search(query)
    except httpx.HTTPError as e:
        print(f"[네이버 검색 실패] {e}", file=sys.stderr)
        return ""
    if not shops:
        return ""
    lines = [f"- {s['name']} | {s['category']} | {s['address']}" for s in shops]
    return (
        f"\n[실시간 검색 결과: '{query}']\n" + "\n".join(lines)
        + "\n가능하면 이 목록의 가게를 우선 추천하되, 카공 적합도는 이름·분류로 추정한 것임을 감안해."
    )


app = Flask(__name__)


@app.get("/")
def index():
    return render_template("index.html")


@app.post("/chat")
def chat():
    data = request.get_json(silent=True) or {}
    history = [
        {"role": m["role"], "content": str(m["content"])}
        for m in data.get("messages", [])
        if isinstance(m, dict) and m.get("role") in ("user", "assistant") and m.get("content")
    ][-MAX_HISTORY:]
    if not history or history[-1]["role"] != "user":
        return jsonify(error="마지막 메시지는 사용자 질문이어야 해요."), 400

    try:
        system = SYSTEM_PROMPT + search_context(history)
        answer = call_llm([{"role": "system", "content": system}] + history)
    except Exception as e:  # API 키 오류, 한도 초과, 네트워크 오류 등
        print(f"[챗봇 오류] {e}", file=sys.stderr)
        return jsonify(error="답변을 만들지 못했어요. 잠시 후 다시 시도해 주세요."), 502
    return jsonify(answer=answer)


if __name__ == "__main__":
    if not (GROQ_API_KEY or GEMINI_API_KEY):
        sys.exit(".env 에 GROQ_API_KEY (또는 GEMINI_API_KEY) 를 설정하세요.")
    app.run(debug=True)
