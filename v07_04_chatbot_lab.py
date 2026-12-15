"""카공이 - 서울 카공(공부·노트북) 카페 안내 챗봇

1. 사용자가 말한 위치(예: 강남역)를 구글 지도(Places API)로 찾아 좌표를 얻음
2. 그 근처(반경 1km) 카페를 구글 지도에서 검색해 가까운 순으로 정렬
   → 영업시간·지금 영업 중 여부·평점·방문자 리뷰를 함께 가져옴
3. 카페마다 네이버 블로그 후기·카페 글(NAVER API HUB)을 검색해 카공 정보(콘센트·분위기 등)를 보충 (선택)
4. Groq 가 '검색된 정보 안에서만' 골라 추천 (가게·정보를 지어내지 않음)
"""

import html
import json
import math
import os
import re

import requests
from dotenv import load_dotenv
from groq import Groq, RateLimitError

# 1. .env 의 키를 환경변수로 불러옴
load_dotenv()

client = Groq(api_key=os.getenv("GROQ_API_KEY"))
GOOGLE_API_KEY = os.getenv("GOOGLE_MAPS_API_KEY", "")
# 네이버 검색 API 는 2026-07-31 부터 NAVER API HUB(네이버 클라우드 플랫폼)에서만 신규 발급됨
NAVER_HEADERS = {
    "X-NCP-APIGW-API-KEY-ID": os.getenv("NAVER_CLIENT_ID", ""),
    "X-NCP-APIGW-API-KEY": os.getenv("NAVER_CLIENT_SECRET", ""),
}
# 네이버 키가 있을 때만 블로그 후기·카페 글 사용 ('여기에_...' 자리표시는 키 없음으로 취급)
USE_NAVER = all(v and not v.startswith("여기에") for v in NAVER_HEADERS.values())
MODEL = "openai/gpt-oss-20b"

RADIUS_M = 1000       # '근처' 기준: 반경 1km
MAX_CAFES = 5         # 모델에게 넘길 카페 수
STUDY_WORDS = ["콘센트", "와이파이", "wifi", "노트북", "공부", "카공", "조용", "좌석", "자리", "넓", "작업"]


# 2. 구글 지도 (Places API) -----------------------------------------------------
CAFE_FIELDS = ",".join("places." + f for f in [
    "id", "displayName", "formattedAddress", "location", "types", "primaryTypeDisplayName",
    "rating", "userRatingCount", "googleMapsUri",
    "regularOpeningHours.periods", "currentOpeningHours.openNow", "reviews",
])


def google_search(query, fields, center=None, size=10):
    """구글 지도 텍스트 검색. center 가 있으면 그 주변을 우선 검색"""
    body = {"textQuery": query, "languageCode": "ko", "regionCode": "KR", "pageSize": size}
    if center:
        body["locationBias"] = {"circle": {
            "center": {"latitude": center["lat"], "longitude": center["lng"]}, "radius": RADIUS_M}}
    res = requests.post(
        "https://places.googleapis.com/v1/places:searchText",
        json=body,
        headers={"X-Goog-Api-Key": GOOGLE_API_KEY, "X-Goog-FieldMask": fields},
        timeout=15,
    )
    res.raise_for_status()
    return res.json().get("places", [])


def find_location(name):
    """'강남역' 같은 지명 → 서울 안의 위치. 서울에서 못 찾으면 None"""
    fields = "places.displayName,places.formattedAddress,places.location"
    for p in google_search(name, fields, size=5):
        if "서울" in p.get("formattedAddress", ""):
            return {"name": p["displayName"]["text"], "address": p["formattedAddress"],
                    "lat": p["location"]["latitude"], "lng": p["location"]["longitude"]}
    return None


def distance_m(a, b):
    """두 좌표 사이 직선거리(m) - 하버사인 공식"""
    dlat = math.radians(b["lat"] - a["lat"])
    dlng = math.radians(b["lng"] - a["lng"])
    h = (math.sin(dlat / 2) ** 2
         + math.cos(math.radians(a["lat"])) * math.cos(math.radians(b["lat"])) * math.sin(dlng / 2) ** 2)
    return round(2 * 6371000 * math.asin(math.sqrt(h)))


def format_distance(m):
    return f"{m}m" if m < 1000 else f"{m / 1000:.1f}km"


def format_hours(opening_hours):
    """구글의 숫자형 영업시간(periods) → ['월: 08:00~22:00', ..., '일: 휴무']
    (문장형 영업시간은 '오후 12:00~10:00' 처럼 오전·오후가 생략돼 헷갈리므로 숫자 데이터로 직접 만듦)"""
    periods = opening_hours.get("periods", [])
    if not periods:
        return []
    if len(periods) == 1 and "close" not in periods[0]:
        return ["매일 24시간 영업"]

    def hhmm(t):
        return f"{t.get('hour', 0):02d}:{t.get('minute', 0):02d}"

    days = "일월화수목금토"  # 구글은 0 = 일요일
    by_day = {d: [] for d in range(7)}
    for period in periods:
        o, c = period["open"], period.get("close")
        if not c:
            text = f"{hhmm(o)}~"
        elif c.get("day") != o.get("day") and hhmm(c) == "00:00":
            text = "24시간 영업" if hhmm(o) == "00:00" else f"{hhmm(o)}~24:00"
        else:
            text = f"{hhmm(o)}~{hhmm(c)}" + ("(다음날)" if c.get("day") != o.get("day") else "")
        by_day[o.get("day", 0)].append(text)
    # 같은 시간인 연속 요일은 묶기: 월~금 12:00~22:00, 토 12:00~21:00, 일 휴무
    groups = []
    for d in [1, 2, 3, 4, 5, 6, 0]:
        text = ", ".join(by_day[d]) or "휴무"
        if groups and groups[-1][2] == text:
            groups[-1][1] = d
        else:
            groups.append([d, d, text])
    if len(groups) == 1:
        return [f"매일 {groups[0][2]}"]
    return [f"{days[a]}{'~' + days[b] if a != b else ''} {t}" for a, b, t in groups]


def is_cafe(p):
    kind = p.get("primaryTypeDisplayName", {}).get("text", "") + p["displayName"]["text"]
    return bool({"cafe", "coffee_shop"} & set(p.get("types", []))) or "카페" in kind or "스터디" in kind


def review_snippet(text, width=90):
    """리뷰에서 카공 관련 단어 주변만 잘라냄 (없으면 앞부분)"""
    text = " ".join(text.split())
    for w in STUDY_WORDS:
        i = text.lower().find(w)
        if i >= 0:
            start = max(0, i - width // 2)
            return ("…" if start else "") + text[start:start + width] + ("…" if start + width < len(text) else "")
    return text[:width] + ("…" if len(text) > width else "")


def clean_name(name):
    """'셀렉티드닉스 (Selected Nick's) 강남역점 [セレクティドニックス]｜韓国カフェ' → '셀렉티드닉스 강남역점'
    (가게 이름 뒤에 붙은 외국어 홍보 문구·괄호 별칭 제거, 괄호만 남는 경우엔 원래 이름 유지)"""
    short = re.split(r"[｜|]", name)[0]
    short = re.sub(r"\[.*?\]|\(.*?\)", "", short)
    short = " ".join(short.split())
    return short or name


def is_study_related(text):
    return any(w in text.lower() for w in STUDY_WORDS)


def find_cafes(location, keyword=""):
    """위치 근처(반경 1km) 카페를 구글 지도에서 검색 → 가까운 순"""
    queries = [f"{keyword}"] if keyword else []
    queries += ["노트북 하기 좋은 카페", "스터디카페"]

    cafes = {}
    for q in queries:
        for p in google_search(q, CAFE_FIELDS, center=location):
            if p["id"] in cafes or not is_cafe(p) or "서울" not in p.get("formattedAddress", ""):
                continue
            spot = {"lat": p["location"]["latitude"], "lng": p["location"]["longitude"]}
            dist = distance_m(location, spot)
            hours = format_hours(p.get("regularOpeningHours", {}))
            if dist > RADIUS_M:
                continue
            if "24" in keyword and not any("24시간" in h for h in hours):  # '24시 카페' 조건은 코드로 확실히 거름
                continue
            cafes[p["id"]] = {
                "name": clean_name(p["displayName"]["text"]),
                "address": p["formattedAddress"].replace("대한민국 ", ""),
                "distance": dist,
                "rating": p.get("rating"),
                "rating_count": p.get("userRatingCount", 0),
                "open_now": p.get("currentOpeningHours", {}).get("openNow"),
                "hours": hours,
                "reviews": [  # 카공 관련 단어가 있는 리뷰만 최대 3개 (토큰 절약)
                    f"({r.get('relativePublishTimeDescription', '')}, ★{r.get('rating', '?')}) "
                    + review_snippet(r["text"]["text"])
                    for r in p.get("reviews", []) if is_study_related(r.get("text", {}).get("text", ""))
                ][:3],
                "google_url": p.get("googleMapsUri", "").split("&")[0],  # 뒤의 추적용 값 제거 → 짧은 링크
            }
            if len(cafes) >= MAX_CAFES:
                break
        if len(cafes) >= MAX_CAFES:
            break
    return sorted(cafes.values(), key=lambda c: c["distance"])


# 3. 네이버 블로그 후기·카페 글 (선택) ----------------------------------------------
def clean(text):
    """<b> 같은 HTML 태그와 &amp; 같은 기호 정리"""
    return html.unescape(re.sub(r"<[^>]+>", "", text)).strip()


def name_variants(cafe_name):
    """글 속에서 찾을 카페 이름 후보: 'Cafe 4293 (카페4293)' → ['cafe4293', '카페4293'],
    '클로리스 신촌본점' → ['클로리스신촌본점', '클로리스']  (띄어쓰기 무시, 3글자 이상만)"""
    names = [re.sub(r"\(.*?\)", "", cafe_name)] + re.findall(r"\((.*?)\)", cafe_name)
    variants = set()
    for n in names:
        words = n.split()
        variants.add("".join(words).lower())
        if len(words) > 1 and words[-1].endswith("점"):  # 지점명 뺀 이름
            variants.add("".join(words[:-1]).lower())
    return [v for v in variants if len(v) >= 3]


def naver_reviews(kind, cafe_name, area):
    """카페 이름 + 동네로 네이버 글 검색. kind: 'blog'(블로그) 또는 'cafearticle'(네이버 카페 글)
    다른 가게 글이 섞이지 않도록 카페 이름이 실제로 들어 있는 글만 남김. 실패하면 빈 목록"""
    query = re.sub(r"\(.*?\)", "", cafe_name).strip() + " " + area  # 괄호 속 별칭은 빼고 검색
    try:
        res = requests.get(
            f"https://naverapihub.apigw.ntruss.com/search/v1/{kind}",
            params={"query": query, "display": 10},
            headers=NAVER_HEADERS,
            timeout=10,
        )
        res.raise_for_status()
    except requests.RequestException as e:
        print(f"   (네이버 {kind} 검색 실패: {e})")
        return []
    lines = []
    for p in res.json()["items"]:
        text = f"{clean(p['title'])} - {clean(p['description'])}"
        squashed = text.replace(" ", "").lower()
        # 짧은 이름(4글자 이하, 예: '카페문')은 '카페 문이 열려' 같은 오탐을 막기 위해 띄어쓰기까지 정확히 일치해야 인정
        named = any(v in squashed if len(v) > 4 else v in text.lower() for v in name_variants(cafe_name))
        if not named or not is_study_related(text):
            continue
        d = p.get("postdate", "")  # 카페 글은 작성일 정보가 없음
        date = f"{d[:4]}.{d[4:6]}.{d[6:]} 작성" if len(d) == 8 else "작성일 미상"
        lines.append(f"      · ({date}) {review_snippet(text, 110)}")
    return lines[:2]  # 카공 관련 글 최대 2개 (토큰 절약)


def build_context(location, cafes):
    """모델에게 넘길 '검색 결과' 텍스트"""
    lines = [f"[검색 기준 위치] {location['name']} ({location['address']})",
             f"[반경 {format_distance(RADIUS_M)} 이내 카페 검색 결과] (가까운 순)"]
    for c in cafes:
        rating = f"★{c['rating']} (리뷰 {c['rating_count']}개)" if c["rating"] else "평점 없음"
        open_now = {True: "지금 영업 중", False: "지금 영업 종료"}.get(c["open_now"], "영업 여부 정보 없음")
        lines += [
            f"- {c['name']} | 거리 약 {format_distance(c['distance'])} | {c['address']}",
            f"    구글 지도: {rating} | {open_now}",
            f"    영업시간(구글 지도): {', '.join(c['hours']) if c['hours'] else '정보 없음'}",
            "    구글 리뷰:",
            *([f"      · {r}" for r in c["reviews"]] or ["      · 카공 관련 리뷰 없음"]),
        ]
        if USE_NAVER:
            lines += ["    네이버 블로그 후기:", *(naver_reviews("blog", c["name"], location["name"]) or ["      · 카공 관련 후기 없음"])]
            lines += ["    네이버 카페 글:", *(naver_reviews("cafearticle", c["name"], location["name"]) or ["      · 카공 관련 글 없음"])]
        lines += [f"    구글 지도 링크: {c['google_url']}",
                  f"    네이버 지도 링크: https://map.naver.com/p/search/{c['name'].replace(' ', '%20')}"]
    return "\n".join(lines)


# 4. Groq 프롬프트 --------------------------------------------------------------
SYSTEM_PROMPT = """너는 '카공이'야. 서울에서 공부하거나 노트북 작업하기 좋은 카페를 안내하는 챗봇이야.

규칙:
1. 사용자 메시지에 [검색 결과]가 붙어 오면, 그 안에 있는 카페와 정보만 사용해. 검색 결과에 없는 가게나 정보는 절대 지어내지 마.
2. 아직 위치를 모르면 추천하지 말고 "서울의 어느 동네·역 근처인지" 먼저 물어봐.
3. 추천은 최대 3곳. 리뷰·후기에서 카공에 좋다는 언급(콘센트, 와이파이, 넓은 좌석, 조용함, 공부·노트북)이 있는 곳을 우선 골라.
4. 각 카페는 아래 형식으로 답해:
   ① 카페 이름 (약 OOOm) ★평점
   - 주소
   - 카공 포인트: 구글 리뷰·블로그 후기에서 확인된 내용만 (출처를 '구글 리뷰', '블로그 후기', '네이버 카페 글' 중 하나로 표시)
   - 영업시간: 구글 지도 영업시간을 짧게 요약하고 "(구글 지도 기준, 변동 가능)" + 지금 영업 중 여부. 정보가 없으면 "확인 안 됨"
   - 지도: 구글 지도 링크, 네이버 지도 링크를 한 글자도 바꾸지 말고 그대로 복사
5. 리뷰·후기에 근거가 없으면 "리뷰에서 확인 안 됨"이라고 솔직하게 말해.
   사용자가 조건(예: 24시간, 늦게까지, 조용한 곳)을 말하면 영업시간·리뷰로 그 조건을 만족하는 곳만 추천하고,
   만족하는 곳이 없으면 없다고 말해.
6. 마지막에 "거리는 직선거리 기준이에요. 길찾기는 지도 링크에서 확인하세요." 를 한 번만 덧붙여.
7. 서울이 아닌 지역은 서울만 안내할 수 있다고 정중히 말해.
8. 항상 한국어로 친절하게 답해. 마크다운 표나 제목(#), 굵은 글씨(**)는 쓰지 마."""

EXTRACT_PROMPT = """사용자의 마지막 메시지에서 다음을 뽑아 JSON 한 줄로만 출력해.
- place: 사용자가 있는 곳이나 찾고 싶은 동네·역·건물 이름. 없으면 "".
- keyword: 원하는 카페 조건을 지도 검색어로 (예: 조용한 카페, 24시 카페, 북카페, 스터디카페). 없으면 "".
예) {"place": "강남역", "keyword": "24시 카페"}"""


def extract(user_text):
    """질문에서 위치·조건 뽑기"""
    res = client.chat.completions.create(
        model=MODEL,
        messages=[{"role": "system", "content": EXTRACT_PROMPT}, {"role": "user", "content": user_text}],
        temperature=0,
        reasoning_effort="low",      # 간단한 추출이라 추론은 짧게
        max_completion_tokens=300,
    )
    match = re.search(r"\{.*\}", res.choices[0].message.content or "", re.S)
    try:
        data = json.loads(match.group()) if match else {}
    except json.JSONDecodeError:
        data = {}
    return str(data.get("place") or "").strip(), str(data.get("keyword") or "").strip()


CONTEXT_MARK = "\n\n[검색 결과]\n"


# 5. 대화 진행 -------------------------------------------------------------------
def main():
    messages = [{"role": "system", "content": SYSTEM_PROMPT}]
    location = None  # 현재 기준 위치 (대화 중 계속 기억)

    print("☕ 카공이: 안녕하세요! 서울에서 공부·노트북 작업하기 좋은 카페를 찾아드려요.")
    print("☕ 카공이: 지금 어디 근처에 계세요? (예: 강남역, 신촌, 합정)  — 종료: exit")

    while True:
        q = input("\n나: ").strip()
        if not q:
            continue
        if q.lower() == "exit":
            print("☕ 카공이: 공부 화이팅! 다음에 또 찾아주세요.")
            break

        try:
            # 5-1. 새 위치나 조건이 나오면 지도에서 다시 검색
            place, keyword = extract(q)
            if place:
                found = find_location(place)
                if not found:
                    print(f"☕ 카공이: 서울에서 '{place}'을(를) 찾지 못했어요. 서울의 동네·역 이름으로 알려주세요.")
                    continue
                location = found
            content = q
            if location and (place or keyword):
                print("   (구글 지도에서 주변 카페와 리뷰를 찾는 중…)")
                cafes = find_cafes(location, keyword)
                if not cafes:
                    print(f"☕ 카공이: {location['name']} 근처 {format_distance(RADIUS_M)} 안에서 카페를 찾지 못했어요.")
                    continue
                content = f"{q}{CONTEXT_MARK}{build_context(location, cafes)}"
                # 이전 검색 결과는 기록에서 빼서 요청 크기를 줄임 (최신 검색 결과만 유지)
                for m in messages:
                    if m["role"] == "user":
                        m["content"] = m["content"].split(CONTEXT_MARK)[0]

            # 5-2. 질문(+검색 결과)을 기록에 추가하고 답변 받기
            messages.append({"role": "user", "content": content})
            answer = ""
            for _ in range(2):  # 가끔 빈 답이 오면 한 번 더 요청
                res = client.chat.completions.create(
                    model=MODEL, messages=messages, temperature=0.3,
                    reasoning_effort="low",       # gpt-oss 는 답하기 전 추론에도 토큰을 쓰므로 짧게
                    max_completion_tokens=2500,   # 무료 분당 토큰 한도(8,000) 안에서 카페 3곳 답변이 잘리지 않도록
                )
                answer = (res.choices[0].message.content or "").replace("**", "").strip()  # 굵은 글씨 표시 제거
                if answer and res.choices[0].finish_reason == "length":
                    answer += "\n(답변이 길어서 일부 잘렸어요. 나머지는 지도 앱에서 검색해 주세요.)"
                if answer:
                    break
            if not answer:
                raise RuntimeError("답변이 비어 있어요. 질문을 조금 바꿔서 다시 물어봐 주세요.")
        except RateLimitError:  # Groq 무료 요금제의 분당 요청·토큰 한도 초과
            print("⚠️ Groq 무료 사용 한도(분당)를 넘었어요. 1분쯤 뒤에 다시 물어봐 주세요.")
            if messages[-1]["role"] == "user":
                messages.pop()
            continue
        except Exception as e:  # 키 오류, 네트워크 오류, 빈 답변 등
            print(f"⚠️ 오류가 발생했어요: {e}")
            if messages[-1]["role"] == "user":
                messages.pop()  # 실패한 질문은 기록에서 제거
            continue

        print(f"☕ 카공이: {answer}")
        messages.append({"role": "assistant", "content": answer})


if __name__ == "__main__":
    if not (os.getenv("GROQ_API_KEY") and GOOGLE_API_KEY):
        raise SystemExit(".env 에 GROQ_API_KEY, GOOGLE_MAPS_API_KEY 를 넣어주세요. (.env.example 참고)")
    main()
