"""카공이 - 서울 카공(공부·노트북) 카페 안내 웹 챗봇
(Groq 한도를 다 쓰면 Gemini 로 자동 전환)

1. Groq 가 대화를 보고 검색어를 만듦 (예: "신촌역 카공 카페")
2. 네이버 지역 검색으로 서울 카페 최대 5곳을 찾음
3. 카페마다 빠진 정보(영업시간·카공 포인트·평점)를 블로그 → 네이버 카페 글 → 구글 지도 순서로 채움
4. Groq 가 검색된 카페 안에서만 골라 추천 (가게·정보를 지어내지 않음)
"""

import os
import re
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from urllib.parse import quote

import requests
from dotenv import load_dotenv
from flask import Flask, jsonify, render_template, request
from groq import Groq, RateLimitError

load_dotenv(Path(__file__).with_name(".env"))

client = Groq(api_key=os.getenv("GROQ_API_KEY") or "키없음")  # 키가 없으면 아래 실행부에서 안내 문구를 띄움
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
# 프롬프트는 토큰을 아끼려고 영어로 씀 (한글은 같은 뜻이라도 토큰이 더 많이 듦). 답변은 한국어로 나옴
QUERY_PROMPT = """Read the conversation and output ONE Naver Map search query in Korean.
- Seoul neighborhood/station mentioned: '<area> <condition> 카페' (e.g. 신촌역 조용한 카페, 강남역 24시 카페).
  No condition: '<area> 카공 카페'. Follow-up question: reuse the area from earlier turns.
- Area outside Seoul: OTHER
- No area anywhere in the conversation: NONE
Output only the query, OTHER, or NONE.

Examples:
"신촌역 근처 조용한 곳" -> 신촌역 조용한 카페
(after talking about 합정) "콘센트 많은 곳은?" -> 합정 콘센트 많은 카페
"카공할 카페 추천해줘" -> NONE
"부산 서면 카페" -> OTHER"""

ANSWER_PROMPT = """You are '카공이', a chatbot recommending Seoul cafes good for studying or laptop work.

Rules:
1. Use ONLY cafes and facts in [CAFES]. Never invent places or details.
2. If [CAFES] is empty, don't recommend; ask which Seoul neighborhood/station.
3. Max 3 cafes. Prefer ones with study-related notes (outlets, wifi, spacious seats, quiet, laptop).
   If the user has conditions (24h, open late, quiet...), pick only cafes that meet them.
4. Format each cafe exactly like this (in Korean):
   [[cafe name]] ★rating (omit if no rating)
   - 주소
   - 카공 포인트: summary of the study notes + "(<source> 기준)". e.g. 콘센트 많음 (블로그 후기 2026.03 기준). If none: "후기에서 확인 안 됨"
   - 영업시간: hours as given + "(<source> 기준, 변동 가능)". If none: "확인 안 됨, 방문 전 네이버 지도에서 확인해 주세요"
5. Wrap cafe names in [[ ]] exactly as listed (they become map links). Never write URLs.
6. Reply in friendly, concise Korean. No markdown tables, headings (#) or bold (**).

[CAFES]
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


# ------------------------------------------------------------------ 네이버 검색 (NAVER API HUB)
NAVER_URL = "https://naverapihub.apigw.ntruss.com/search/v1/"
NAVER_HEADERS = {
    "X-NCP-APIGW-API-KEY-ID": os.getenv("NAVER_CLIENT_ID", ""),
    "X-NCP-APIGW-API-KEY": os.getenv("NAVER_CLIENT_SECRET", ""),
}
# '영업시간: 매일 11:30 ~ 22:30' 같은 블로그 글 속 영업시간 (주차장 '24시간 영업' 같은 문장은 안 잡히게 '시간 :' 형식만)
HOURS_LABEL_RE = re.compile(r"(?:영업|운영)\s*시간\s*[:：]")
TIME_RANGE_RE = re.compile(r"\d{1,2}(?:\s*[:：시]\s*\d{0,2})?\s*[~\-–]\s*\d{1,2}")
TIME_RE = re.compile(r"\d{1,2}\s*(?:[:：]\s*\d{2}|시)")  # 마지막 시각 뒤의 군더더기를 자를 때 사용
# 영업시간 뒤에 이어지는 다른 정보에서 자름 ('월~금 10-22시 / 주말 10-22시 연락처 : ...' → 연락처 앞까지)
HOURS_STOP_RE = re.compile(r"주차|전화|연락처|문의|위치|주소|메뉴|좌석|웨이팅|가격|휴무|라스트|☎|☏|#|\.\.\.|…")


def strip_tags(text):
    return re.sub(r"<[^>]+>", "", text).replace("&amp;", "&").replace("&quot;", '"').replace("&lt;", "<").replace("&gt;", ">")


def naver_search(kind, query, display):
    """kind = local(지역) / blog(블로그) / cafearticle(네이버 카페 글)"""
    res = requests.get(NAVER_URL + kind, params={"query": query, "display": display},
                       headers=NAVER_HEADERS, timeout=10)
    res.raise_for_status()
    return res.json().get("items", [])


def search_cafes(query):
    """네이버 지역 검색 → 서울 카페 최대 5곳 (스터디카페는 제외)
    '합정 콘센트 많은 카페' 처럼 조건이 붙으면 결과가 없을 때가 있어 '동네 카공 카페' → '동네 카페' 로 넓혀 다시 검색"""
    area = query.split()[0]
    cafes, seen = [], set()
    for q in dict.fromkeys([query, f"{area} 카공 카페", f"{area} 카페"]):
        for it in naver_search("local", q, 5):
            name, address = strip_tags(it["title"]), it.get("roadAddress") or it.get("address", "")
            category = it.get("category", "")
            if name in seen or "서울" not in address or "카페" not in category or "스터디카페" in category:
                continue
            seen.add(name)
            cafes.append({"name": name, "category": category, "address": address,
                          "url": naver_map_url(name, address)})
        if len(cafes) >= 3:
            break
    cafes = cafes[:5]
    with ThreadPoolExecutor(max_workers=5) as pool:  # 카페 5곳을 동시에 조사
        list(pool.map(fill_info, cafes))
    return cafes


# ------------------------------------------------------------------ 빠진 정보 채우기: 블로그 → 네이버 카페 → 구글 지도
def same_place(cafe, text):
    """글이 이 카페 이야기인지 (띄어쓰기 무시하고 카페 이름이 들어 있는지)"""
    return cafe["name"].replace(" ", "").lower() in text.replace(" ", "").lower()


def study_snippets(text):
    """글에서 카공 관련 단어 주변 문장만 잘라냄"""
    out = []
    for w in STUDY_WORDS:
        i = text.lower().find(w)
        if i >= 0:
            out.append("…" + " ".join(text[max(0, i - 40): i + 60].split()) + "…")
            break
    return out


def find_hours(text):
    """'... 영업시간: 평일 10-22시 / 주말 10-22시 연락처 : 0507...' → '평일 10-22시 / 주말 10-22시'
    요일별로 다른 영업시간이 잘리지 않도록 다음 정보(연락처·주차 등)가 나올 때까지 이어서 가져옴"""
    m = HOURS_LABEL_RE.search(text)
    if not m:
        return ""
    rest = HOURS_STOP_RE.split(text[m.end(): m.end() + 80])[0]
    rest = " ".join(rest.replace("[", " ").replace("]", " ").split())
    if not TIME_RANGE_RE.search(rest):
        return ""
    rest = rest[: list(TIME_RE.finditer(rest))[-1].end()]  # 마지막 시각까지만
    if rest.count("(") > rest.count(")"):
        rest += ")"
    rest = rest.strip(" /,|·-")
    if not covers_all_days(rest):  # 글이 잘려 '월·화·수' 만 남은 경우
        rest += " (나머지 요일은 확인 안 됨)"
    return rest


def covers_all_days(hours):
    """영업시간 글이 일주일을 다 다루는지 ('매일', '평일+주말', '월~금, 토, 일' 등)"""
    if "매일" in hours or ("평일" in hours and "주말" in hours):
        return True
    days = "월화수목금토일"
    found = set(re.findall(r"[월화수목금토일]", hours))
    for a, b in re.findall(r"([월화수목금토일])\s*~\s*([월화수목금토일])", hours):
        found |= set(days[days.index(a): days.index(b) + 1])
    if "평일" in hours:
        found |= set("월화수목금")
    if "주말" in hours:
        found |= set("토일")
    return not found or len(found) == 7  # 요일이 하나도 없으면 매일 같은 시간으로 봄


def fill_from_posts(cafe, kind, label):
    gu = next((w for w in cafe["address"].split() if w.endswith("구")), "")
    try:
        posts = naver_search(kind, f"{cafe['name']} {gu}", 10)
    except requests.RequestException:
        return
    for post in posts:
        text = strip_tags(post["title"] + " " + post["description"])
        if not same_place(cafe, text):
            continue
        date = post.get("postdate", "")  # 블로그만 작성일이 있음 (네이버 카페 글은 없음)
        src = f"{label} {date[:4]}.{date[4:6]}" if date else label
        hours = find_hours(text)
        if hours and "hours" not in cafe:
            cafe["hours"], cafe["hours_src"] = hours, src
        if len(cafe.setdefault("study", [])) < 2:
            cafe["study"] += [(s, src) for s in study_snippets(text)]


def fill_from_google(cafe):
    fields = ",".join("places." + f for f in [
        "formattedAddress", "rating", "userRatingCount",
        "regularOpeningHours.periods", "currentOpeningHours.openNow", "reviews",
    ])
    try:
        res = requests.post(
            "https://places.googleapis.com/v1/places:searchText",
            json={"textQuery": f"{cafe['name']} {cafe['address']}", "languageCode": "ko",
                  "regionCode": "KR", "pageSize": 1},
            headers={"X-Goog-Api-Key": GOOGLE_API_KEY, "X-Goog-FieldMask": fields},
            timeout=15,
        )
        res.raise_for_status()
        places = res.json().get("places", [])
    except requests.RequestException:
        return
    gu = next((w for w in cafe["address"].split() if w.endswith("구")), "")
    if not places or gu not in places[0].get("formattedAddress", ""):  # 다른 동네 가게면 버림
        return
    p = places[0]
    if "rating" in p:
        cafe["rating"], cafe["rating_count"] = p["rating"], p.get("userRatingCount", 0)
    if "hours" not in cafe and p.get("regularOpeningHours"):
        cafe["hours"], cafe["hours_src"] = format_hours(p["regularOpeningHours"]), "구글 지도"
        cafe["open_now"] = {True: "지금 영업 중", False: "지금 영업 종료"}.get(
            p.get("currentOpeningHours", {}).get("openNow"), "")
    if len(cafe.setdefault("study", [])) < 2:
        reviews = [r["text"]["text"] for r in p.get("reviews", []) if r.get("text")]
        cafe["study"] += [(s, "구글 리뷰") for r in reviews for s in study_snippets(r)][: 2 - len(cafe["study"])]


def missing(cafe):
    return "hours" not in cafe or not cafe.get("study") or "rating" not in cafe


def fill_info(cafe):
    """영업시간·카공 포인트·평점을 블로그 → 네이버 카페 글 → 구글 지도 순서로 찾고, 다 찾으면 멈춤
    (평점은 구글에만 있어서 구글은 보통 마지막에 한 번 부름)"""
    fill_from_posts(cafe, "blog", "블로그 후기")
    if "hours" not in cafe or not cafe.get("study"):
        fill_from_posts(cafe, "cafearticle", "네이버 카페 글")
    if missing(cafe):
        fill_from_google(cafe)


def cafes_to_text(cafes):
    lines = []
    for c in cafes:
        rating = f"★{c['rating']} (구글 리뷰 {c['rating_count']}개)" if "rating" in c else "평점 정보 없음"
        lines.append(f"- {c['name']} | {c['category']} | {rating} | {c['address']}")
        if "hours" in c:
            lines.append(f"  영업시간: {c['hours']} {c.get('open_now', '')} (출처: {c['hours_src']})")
        else:
            lines.append("  영업시간: 확인 안 됨")
        lines += [f"  카공 관련 내용 (출처: {src}): {s}" for s, src in c.get("study", [])[:2]] \
            or ["  카공 관련 내용: 없음"]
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

        # 2) 네이버에서 카페 검색 + 빠진 정보 채우기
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
    if not all(NAVER_HEADERS.values()):
        raise SystemExit(".env 에 NAVER_CLIENT_ID 와 NAVER_CLIENT_SECRET 을 넣어주세요. (.env.example 참고)")
    app.run(debug=True)
