"""서울 공부·노트북 카페 안내 챗봇 '카공이' (Groq API + 카카오 로컬 API + Flask)

1. 사용자 위치 파악: 브라우저 GPS 또는 질문 속 지역명("강남역") → 카카오 키워드 검색으로 좌표 변환
2. 도보 20분 이내 카페 실시간 검색: 카카오 카테고리 검색(CE7 카페) + 키워드 검색(스터디카페 등)
3. Groq(openai/gpt-oss-20b)가 검색된 목록 안에서만 공부·노트북 작업에 맞는 곳을 골라 추천
   - Groq 한도 소진 시 Gemini 로 자동 전환 (GEMINI_API_KEY 가 있을 때)
"""

import json
import math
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
KAKAO_REST_API_KEY = env("KAKAO_REST_API_KEY")
GROQ_MODEL = env("GROQ_MODEL", "openai/gpt-oss-20b")
GEMINI_MODEL = env("GEMINI_MODEL", "gemini-2.5-flash-lite")
GEMINI_URL = "https://generativelanguage.googleapis.com/v1beta/openai/chat/completions"
KAKAO_URL = "https://dapi.kakao.com/v2/local"

MAX_HISTORY = 20       # 모델에 보내는 최근 대화 개수
WALK_MINUTES = 20      # 도보 제한 시간
WALK_M_PER_MIN = 70    # 걷는 속도 (분당 약 70m ≈ 시속 4.2km)
DETOUR = 1.2           # 실제 길은 직선보다 약 20% 더 길다고 가정
RADIUS_M = int(WALK_MINUTES * WALK_M_PER_MIN / DETOUR)  # 직선 반경 약 1,166m
MAX_CANDIDATES = 30    # 모델에 넘기는 카페 후보 수

groq_client = Groq(api_key=GROQ_API_KEY) if GROQ_API_KEY else None


# ---------------------------------------------------------------- LLM 호출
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


# ---------------------------------------------------------------- 카카오 로컬 API
def kakao(path, **params):
    res = httpx.get(
        f"{KAKAO_URL}/{path}",
        params=params,
        headers={"Authorization": f"KakaoAK {KAKAO_REST_API_KEY}"},
        timeout=10,
    )
    res.raise_for_status()
    return res.json()


def geocode(place):
    """지역명 → 서울 안의 좌표. 서울 결과가 없으면 (None, 서울 밖 주소 또는 None)."""
    docs = kakao("search/keyword.json", query=place, size=5)["documents"]
    for d in docs:
        if d["address_name"].startswith("서울"):
            return {"lat": float(d["y"]), "lng": float(d["x"]), "label": d["place_name"]}, None
    return None, (docs[0]["address_name"] if docs else None)


def region_of(lat, lng):
    """GPS 좌표 → '서울특별시 강남구 역삼동' 같은 행정구역 이름."""
    docs = kakao("geo/coord2regioncode.json", x=lng, y=lat)["documents"]
    d = next((d for d in docs if d["region_type"] == "H"), docs[0] if docs else None)
    if not d:
        return ""
    return " ".join(d[k] for k in ("region_1depth_name", "region_2depth_name", "region_3depth_name") if d[k])


def walk_minutes(distance_m):
    return max(1, math.ceil(distance_m * DETOUR / WALK_M_PER_MIN))


def nearby_cafes(loc, keyword=""):
    """위치 주변 도보 20분 이내 카페 (가까운 순). 키워드가 있으면 키워드 검색 결과를 먼저."""
    common = dict(x=loc["lng"], y=loc["lat"], radius=RADIUS_M, sort="distance", size=15)
    found = []
    if keyword:
        found += kakao("search/keyword.json", query=keyword, **common)["documents"]
    for page in (1, 2):  # 카페 카테고리 가까운 순 30곳
        data = kakao("search/category.json", category_group_code="CE7", page=page, **common)
        found += data["documents"]
        if data["meta"]["is_end"]:
            break

    cafes, seen = [], set()
    for d in found:
        if d["id"] in seen or not d.get("distance"):
            continue
        seen.add(d["id"])
        distance = int(d["distance"])
        if distance > RADIUS_M:
            continue
        cafes.append({
            "name": d["place_name"],
            "category": d["category_name"].replace("음식점 > ", ""),
            "address": d["road_address_name"] or d["address_name"],
            "distance": distance,
            "walk": walk_minutes(distance),
            "url": d["place_url"],
        })
    cafes.sort(key=lambda c: c["distance"])
    return cafes[:MAX_CANDIDATES]


# ---------------------------------------------------------------- 프롬프트
EXTRACT_PROMPT = """사용자의 마지막 메시지에서 다음 두 가지를 뽑아 JSON 한 줄로만 출력해.
- place: 사용자가 '지금 있는 곳'이나 '찾고 싶은 동네·역·건물'로 말한 지명. 없으면 "".
- keyword: 원하는 카페 종류를 카카오맵 검색어 하나로 (예: 스터디카페, 북카페, 대형카페, 24시카페). 특별한 조건이 없으면 "".
예) {"place": "강남역", "keyword": "스터디카페"}"""

ANSWER_PROMPT = """너는 '카공이'야. 사용자가 있는 곳에서 걸어서 20분 이내인 카페 중
공부하거나 노트북 작업하기 좋은 곳을 골라주는 서울 카페 안내 챗봇이야.

규칙:
1. 항상 한국어로, 친절하고 간결하게. 추천은 최대 3곳.
2. 반드시 아래 [주변 카페 목록]에 있는 가게만 추천해. 목록에 없는 가게 이름은 절대 지어내지 마.
3. 가게 이름은 목록에 적힌 그대로 [[ ]] 로 감싸 (예: [[스타벅스 강남R점]]). 화면에서 카카오맵 링크로 바뀌어.
4. 각 가게마다 '도보 약 N분'과, 공부·노트북 작업에 맞는 이유를 한 줄 붙여.
   이유는 이름·분류(프랜차이즈, 스터디카페, 북카페 등)와 거리로 판단하고,
   콘센트·와이파이·영업시간처럼 목록에 없는 정보는 단정하지 마.
   좋은 예) "대형 프랜차이즈라 좌석이 넉넉한 편이에요. 콘센트 자리는 확인이 필요해요."
           "스터디카페라 칸막이 좌석에서 조용히 집중하기 좋아요. 시간제 요금이에요."
5. 사용자의 조건(조용한 곳, 늦게까지, 가까운 곳 등)이 있으면 그에 맞게 고르고, 맞는 곳이 없으면 솔직히 말해.
6. 마크다운 표나 제목(#), 굵은 글씨는 쓰지 말고 줄바꿈과 '-' 목록만 사용해.
7. 마지막에 '영업시간·노트북 정책은 방문 전 확인하세요' 를 한 번만 짧게 덧붙여.

[현재 위치] {label}
[주변 카페 목록] (도보 {minutes}분 이내, 가까운 순)
{cafes}
"""

ASK_LOCATION = (
    "어디 근처에서 찾으세요? 📍\n"
    "'현재 위치' 버튼을 누르거나, \"강남역 근처\"처럼 서울의 동네·역 이름을 알려주세요.\n"
    "걸어서 20분 안에 갈 수 있는 카페를 찾아드릴게요."
)


def extract(history):
    """마지막 질문에서 지명·검색 키워드 추출."""
    text = call_llm([{"role": "system", "content": EXTRACT_PROMPT}, history[-1]], temperature=0)
    match = re.search(r"\{.*\}", text, re.S)
    try:
        data = json.loads(match.group()) if match else {}
    except json.JSONDecodeError:
        data = {}
    return str(data.get("place") or "").strip(), str(data.get("keyword") or "").strip()


# ---------------------------------------------------------------- Flask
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

    loc = data.get("location") or None  # 이전에 정한 위치 또는 GPS
    try:
        place, keyword = extract(history)

        # 1) 위치 정하기: 질문 속 지명 > GPS·이전 위치
        if place:
            new_loc, other = geocode(place)
            if not new_loc:
                msg = (f"'{place}'은(는) 서울이 아닌 것 같아요 ({other}). 카공이는 서울 카페만 안내해요."
                       if other else f"'{place}' 위치를 찾지 못했어요. 역 이름이나 동네 이름으로 다시 알려주세요.")
                return jsonify(answer=msg, location=loc)
            loc = new_loc
        elif loc and not loc.get("label"):  # GPS 로 처음 들어온 좌표
            region = region_of(loc["lat"], loc["lng"])
            if not region.startswith("서울"):
                return jsonify(answer=f"현재 위치가 서울이 아니에요 ({region or '알 수 없음'}). "
                                      "서울의 동네·역 이름을 알려주시면 그 근처로 찾아드릴게요.", location=None)
            loc["label"] = f"{region} (현재 위치)"
        if not loc:
            return jsonify(answer=ASK_LOCATION, location=None)

        # 2) 도보 20분 이내 카페 검색
        cafes = nearby_cafes(loc, keyword)
        if not cafes:
            return jsonify(answer=f"{loc['label']} 주변 도보 {WALK_MINUTES}분 안에서 카페를 찾지 못했어요.", location=loc)

        # 3) 목록 안에서 추천
        lines = "\n".join(
            f"- {c['name']} | {c['category']} | 도보 약 {c['walk']}분({c['distance']}m) | {c['address']}"
            for c in cafes
        )
        system = ANSWER_PROMPT.format(label=loc["label"], minutes=WALK_MINUTES, cafes=lines)
        answer = call_llm([{"role": "system", "content": system}] + history)
    except Exception as e:  # API 키 오류, 한도 초과, 네트워크 오류 등
        print(f"[챗봇 오류] {type(e).__name__}: {e}", file=sys.stderr)
        return jsonify(error="답변을 만들지 못했어요. 잠시 후 다시 시도해 주세요."), 502

    links = {c["name"]: c["url"] for c in cafes}
    return jsonify(answer=answer, links=links, location=loc)


if __name__ == "__main__":
    missing = [k for k, v in {"GROQ_API_KEY(또는 GEMINI_API_KEY)": GROQ_API_KEY or GEMINI_API_KEY,
                              "KAKAO_REST_API_KEY": KAKAO_REST_API_KEY}.items() if not v]
    if missing:
        sys.exit(f".env 에 {', '.join(missing)} 를 설정하세요. (.env.example 참고)")
    app.run(debug=True)
