"""카공이 - 서울 카공(공부·노트북) 카페 안내 웹 챗봇
(Groq 한도를 다 쓰면 Gemini 로 자동 전환)

1. Groq 가 대화를 보고 구글 지도 검색어를 만듦 (예: "신촌역 카공 카페")
2. 구글 지도(Places API)에서 카페 5곳을 검색 → 평점·영업시간·리뷰를 가져옴
3. Groq 가 검색된 카페 안에서만 골라 추천 (가게·정보를 지어내지 않음)
"""

import os
import re
from pathlib import Path
from urllib.parse import quote

import requests
from dotenv import load_dotenv
from flask import Flask, jsonify, render_template, request
from groq import Groq, RateLimitError

load_dotenv(Path(__file__).with_name(".env"))

client = Groq(api_key=os.getenv("GROQ_API_KEY"))
GOOGLE_API_KEY = os.getenv("GOOGLE_MAPS_API_KEY", "")
# 기본 모델 → 하루 요청 한도(무료 100회)를 다 쓰면 다음 모델로 자동 전환 (한도는 모델별로 따로 계산됨)
MODELS = ["openai/gpt-oss-20b", "openai/gpt-oss-120b"]
# Groq 모델 한도를 모두 다 쓰면 Gemini 로 전환 (.env 에 GEMINI_API_KEY 가 있을 때)
GEMINI_API_KEY = os.getenv("GEMINI_API_KEY", "")
if GEMINI_API_KEY.startswith("여기에"):  # .env.example 의 자리표시는 키 없음으로 취급
    GEMINI_API_KEY = ""
GEMINI_MODEL = os.getenv("GEMINI_MODEL", "gemini-3.5-flash-lite")
GEMINI_URL = "https://generativelanguage.googleapis.com/v1beta/openai/chat/completions"
MAX_HISTORY = 6  # 모델에 보내는 최근 대화 개수 (Groq 무료 분당 토큰 한도 때문에 짧게)
STUDY_WORDS = ["콘센트", "와이파이", "wifi", "노트북", "공부", "카공", "조용", "좌석", "넓", "작업"]

# ------------------------------------------------------------------ 프롬프트
QUERY_PROMPT = """대화를 보고 구글 지도에서 검색할 검색어 하나를 만들어.
- 서울의 동네·역이 나오면 '동네 + 조건 + 카페' (예: 신촌역 조용한 카페, 강남역 24시 카페, 합정 스터디카페)
  조건이 없으면 '동네 카공 카페'. 이어지는 질문이면 이전 대화의 동네를 그대로 써.
- 서울이 아닌 지역이면 OTHER
- 대화 어디에도 동네·역 이름이 없으면 NONE (예: "카공할 카페 추천해줘" → NONE)
검색어, OTHER, NONE 중 하나만 출력해.

예)
"신촌역 근처 조용한 곳" → 신촌역 조용한 카페
"강남역 24시 카페" → 강남역 24시 카페
(이전에 합정 이야기를 하다가) "콘센트 많은 곳은?" → 합정 콘센트 많은 카페
"카공할 카페 추천해줘" → NONE
"부산 서면 카페" → OTHER"""

ANSWER_PROMPT = """너는 '카공이'야. 서울에서 공부하거나 노트북 작업하기 좋은 카페를 안내하는 챗봇이야.

규칙:
1. 아래 [검색된 카페] 안에 있는 카페와 정보만 사용해. 목록에 없는 가게나 정보는 절대 지어내지 마.
2. 목록이 없으면 추천하지 말고 "서울의 어느 동네·역 근처인지" 물어봐.
3. 추천은 최대 3곳. 리뷰에 카공 관련 내용(콘센트, 와이파이, 넓은 좌석, 조용함, 공부·노트북)이 있는 곳을 우선 골라.
   사용자의 조건(24시간, 늦게까지, 조용한 곳 등)이 있으면 그 조건에 맞는 곳만 골라.
4. 각 카페는 이 형식으로 써:
   [[카페 이름]] ★평점
   - 주소
   - 카공 포인트: 리뷰에서 확인된 내용만. 없으면 "리뷰에서 확인 안 됨"
   - 영업시간: 목록의 영업시간 그대로 + "(구글 지도 기준, 변동 가능)"
5. 카페 이름은 목록에 적힌 그대로 [[ ]] 로 감싸. 화면에서 지도 링크로 바뀌어. 링크 주소는 직접 쓰지 마.
6. 한국어로 친절하고 간결하게. 마크다운 표·제목(#)·굵은 글씨(**)는 쓰지 마.

[검색된 카페]
{cafes}"""

OTHER_AREA_ANSWER = "카공이는 서울 카페만 안내해요. 서울의 동네나 역 이름으로 다시 물어봐 주세요. (예: 신촌역, 강남역, 합정)"


# ------------------------------------------------------------------ 구글 지도
def format_hours(opening_hours):
    """구글 영업시간 숫자 데이터 → '월~금 08:00~22:00, 토 10:00~21:00, 일 휴무'
    (구글 문장형 영업시간은 '오후 12:00~10:00' 처럼 오전·오후가 생략돼 AI 가 헷갈리므로 직접 만듦)"""
    periods = opening_hours.get("periods", [])
    if not periods:
        return "정보 없음"
    if len(periods) == 1 and "close" not in periods[0]:
        return "매일 24시간 영업"

    def hhmm(t):
        return f"{t.get('hour', 0):02d}:{t.get('minute', 0):02d}"

    days = "일월화수목금토"  # 구글은 0 = 일요일
    by_day = {d: [] for d in range(7)}
    for p in periods:
        o, c = p["open"], p.get("close", {})
        text = f"{hhmm(o)}~{hhmm(c) if c else ''}"
        if text == "00:00~00:00":
            text = "24시간 영업"
        by_day[o.get("day", 0)].append(text)

    groups = []  # 같은 시간인 연속 요일 묶기
    for d in [1, 2, 3, 4, 5, 6, 0]:
        text = ", ".join(by_day[d]) or "휴무"
        if groups and groups[-1][2] == text:
            groups[-1][1] = d
        else:
            groups.append([d, d, text])
    if len(groups) == 1:
        return f"매일 {groups[0][2]}"
    return ", ".join(f"{days[a]}{'~' + days[b] if a != b else ''} {t}" for a, b, t in groups)


def clean_name(name):
    """'셀렉티드닉스 (Selected Nick's) 강남역점 [セレクティドニックス]｜韓国カフェ' → '셀렉티드닉스 강남역점'"""
    short = re.sub(r"\[.*?\]|\(.*?\)", "", re.split(r"[｜|]", name)[0])
    return " ".join(short.split()) or name


def naver_map_url(name, address):
    """네이버 지도 검색 링크. 같은 이름의 다른 지점이 섞이지 않도록 '카페이름 + 구' 로 검색
    예) '포티드', '대한민국 서울특별시 서대문구 명물길 36-3' → map.naver.com/p/search/포티드 서대문구"""
    gu = next((w for w in address.split() if w.endswith("구")), "")
    return "https://map.naver.com/p/search/" + quote(f"{name} {gu}".strip())


def search_cafes(query):
    """구글 지도 텍스트 검색 → 서울 카페 최대 5곳"""
    fields = ",".join("places." + f for f in [
        "displayName", "formattedAddress", "rating", "userRatingCount",
        "regularOpeningHours.periods", "currentOpeningHours.openNow", "reviews",
    ])
    res = requests.post(
        "https://places.googleapis.com/v1/places:searchText",
        json={"textQuery": query, "languageCode": "ko", "regionCode": "KR", "pageSize": 5},
        headers={"X-Goog-Api-Key": GOOGLE_API_KEY, "X-Goog-FieldMask": fields},
        timeout=15,
    )
    res.raise_for_status()

    cafes = []
    for p in res.json().get("places", []):
        if "서울" not in p.get("formattedAddress", ""):
            continue
        reviews = [r["text"]["text"] for r in p.get("reviews", []) if r.get("text")]
        study = [r for r in reviews if any(w in r.lower() for w in STUDY_WORDS)]
        cafes.append({
            "name": clean_name(p["displayName"]["text"]),
            "address": p["formattedAddress"].replace("대한민국 ", ""),
            "rating": p.get("rating", "없음"),
            "rating_count": p.get("userRatingCount", 0),
            "hours": format_hours(p.get("regularOpeningHours", {})),
            "open_now": {True: "지금 영업 중", False: "지금 영업 종료"}.get(
                p.get("currentOpeningHours", {}).get("openNow"), ""),
            "reviews": [" ".join(r.split())[:150] for r in study[:2]],  # 카공 관련 리뷰 2개, 150자까지
            "url": naver_map_url(clean_name(p["displayName"]["text"]), p["formattedAddress"]),
        })
    return cafes


def cafes_to_text(cafes):
    lines = []
    for c in cafes:
        lines.append(f"- {c['name']} | ★{c['rating']} (리뷰 {c['rating_count']}개) | {c['address']}")
        lines.append(f"  영업시간: {c['hours']} {c['open_now']}")
        lines += [f"  리뷰: {r}" for r in c["reviews"]] or ["  리뷰: 카공 관련 리뷰 없음"]
    return "\n".join(lines) or "(없음)"


# ------------------------------------------------------------------ Groq
def ask_groq(messages, max_tokens):
    for i, model in enumerate(MODELS):
        try:
            res = client.chat.completions.create(
                model=model,
                messages=messages,
                temperature=0.3,
                reasoning_effort="low",            # gpt-oss 는 답하기 전 추론에도 토큰을 씀 → 짧게
                max_completion_tokens=max_tokens,  # Groq 무료 요금제 분당 토큰 한도(8,000) 안에 들어가도록
            )
            return (res.choices[0].message.content or "").replace("**", "").strip()
        except RateLimitError:
            if i < len(MODELS) - 1:
                print(f"[{model} 사용 한도 초과 → {MODELS[i + 1]} 로 전환]")
            elif GEMINI_API_KEY:
                print(f"[Groq 사용 한도 모두 초과 → Gemini({GEMINI_MODEL}) 로 전환]")
                return ask_gemini(messages, max_tokens)
            else:
                raise


class GeminiLimitError(Exception):
    """Gemini 까지 사용 한도를 넘었을 때"""


def ask_gemini(messages, max_tokens):
    """Gemini 의 OpenAI 호환 주소로 같은 형식의 대화를 보냄"""
    res = requests.post(
        GEMINI_URL,
        headers={"Authorization": f"Bearer {GEMINI_API_KEY}"},
        json={"model": GEMINI_MODEL, "messages": messages, "temperature": 0.3,
              "reasoning_effort": "low", "max_tokens": max_tokens},
        timeout=60,
    )
    if res.status_code == 429:
        raise GeminiLimitError("Gemini 사용 한도 초과")
    res.raise_for_status()
    return (res.json()["choices"][0]["message"]["content"] or "").replace("**", "").strip()


# ------------------------------------------------------------------ Flask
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
        # 1) 검색어 만들기
        query = ask_groq([{"role": "system", "content": QUERY_PROMPT}] + history, 300).strip('"')
        if query == "OTHER":
            return jsonify(answer=OTHER_AREA_ANSWER, links={})

        # 2) 구글 지도에서 카페 검색
        cafes = [] if not query or query == "NONE" else search_cafes(query)

        # 3) 검색된 카페 안에서 추천
        system = ANSWER_PROMPT.format(cafes=cafes_to_text(cafes))
        answer = ask_groq([{"role": "system", "content": system}] + history, 1500)
        if not answer:
            raise RuntimeError("빈 답변")
    except (RateLimitError, GeminiLimitError):
        return jsonify(error="Groq 무료 사용 한도를 넘었어요. 잠시 뒤에 다시 물어봐 주세요."), 429
    except Exception as e:  # 키 오류, 네트워크 오류 등
        print(f"[챗봇 오류] {type(e).__name__}: {e}")
        return jsonify(error="답변을 만들지 못했어요. 잠시 후 다시 시도해 주세요."), 502

    return jsonify(answer=answer, links={c["name"]: c["url"] for c in cafes})


if __name__ == "__main__":
    if not (os.getenv("GROQ_API_KEY") and GOOGLE_API_KEY):
        raise SystemExit(".env 에 GROQ_API_KEY 와 GOOGLE_MAPS_API_KEY 를 넣어주세요. (.env.example 참고)")
    app.run(debug=True)
