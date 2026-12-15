"""카공이 - 서울 카공(공부·노트북) 카페 안내 챗봇

1. 사용자가 말한 위치(예: 강남역)를 네이버 지역 검색으로 찾아 좌표를 얻음
2. 그 근처 카페를 네이버 지역 검색으로 찾고, 도보 20분 이내인 곳만 남김
3. 카페마다 네이버 블로그 후기를 검색해 영업시간·콘센트·분위기 정보를 모음
4. Groq 가 '검색된 정보 안에서만' 골라 추천 (가게·정보를 지어내지 않음)
"""

import html
import json
import math
import os
import re
from urllib.parse import quote

import requests
from dotenv import load_dotenv
from groq import Groq

# 1. .env 의 키를 환경변수로 불러옴
load_dotenv()

client = Groq(api_key=os.getenv("GROQ_API_KEY"))
NAVER_HEADERS = {
    "X-Naver-Client-Id": os.getenv("NAVER_CLIENT_ID", ""),
    "X-Naver-Client-Secret": os.getenv("NAVER_CLIENT_SECRET", ""),
}
MODEL = "openai/gpt-oss-20b"

WALK_LIMIT = 20       # 도보 제한(분)
WALK_M_PER_MIN = 70   # 걷는 속도: 분당 약 70m
DETOUR = 1.3          # 실제 길은 직선거리보다 약 30% 길다고 가정
MAX_CAFES = 5         # 블로그 후기까지 조사할 카페 수


# 2. 네이버 검색 API ------------------------------------------------------------
def naver(kind, query, display=5):
    """kind: 'local'(지역 검색) 또는 'blog'(블로그 검색)"""
    res = requests.get(
        f"https://openapi.naver.com/v1/search/{kind}.json",
        params={"query": query, "display": display},
        headers=NAVER_HEADERS,
        timeout=10,
    )
    res.raise_for_status()
    return res.json()["items"]


def clean(text):
    """<b> 같은 HTML 태그와 &amp; 같은 기호 정리"""
    return html.unescape(re.sub(r"<[^>]+>", "", text)).strip()


def to_place(item):
    """지역 검색 결과 → 이름·주소·좌표 (mapx, mapy 는 경도·위도 × 10,000,000)"""
    return {
        "name": clean(item["title"]),
        "category": item.get("category", ""),
        "address": item.get("roadAddress") or item.get("address", ""),
        "lat": int(item["mapy"]) / 1e7,
        "lng": int(item["mapx"]) / 1e7,
    }


def find_location(name):
    """'강남역' 같은 지명 → 서울 안의 위치. 서울에서 못 찾으면 None"""
    for item in naver("local", name):
        place = to_place(item)
        if place["address"].startswith("서울"):
            place["query"] = name
            return place
    return None


def walk_minutes(a, b):
    """두 좌표 사이 도보 시간 추정 (직선거리 × 1.3 ÷ 분당 70m)"""
    r = 6371000
    dlat = math.radians(b["lat"] - a["lat"])
    dlng = math.radians(b["lng"] - a["lng"])
    h = (math.sin(dlat / 2) ** 2
         + math.cos(math.radians(a["lat"])) * math.cos(math.radians(b["lat"])) * math.sin(dlng / 2) ** 2)
    meters = 2 * r * math.asin(math.sqrt(h))
    return max(1, round(meters * DETOUR / WALK_M_PER_MIN))


def find_cafes(location, keyword=""):
    """위치 근처 카페를 여러 검색어로 찾아 도보 20분 이내만 가까운 순으로"""
    base = location["query"]
    queries = [f"{base} {keyword}"] if keyword else []
    queries += [f"{base} 카공 카페", f"{base} 노트북 카페", f"{base} 스터디카페", f"{base} 대형 카페"]

    cafes = {}
    for q in queries:
        for item in naver("local", q):
            cafe = to_place(item)
            if "카페" not in cafe["category"] and "스터디" not in cafe["category"]:
                continue
            if not cafe["address"].startswith("서울") or cafe["name"] in cafes:
                continue
            cafe["walk"] = walk_minutes(location, cafe)
            if cafe["walk"] <= WALK_LIMIT:
                cafes[cafe["name"]] = cafe
    return sorted(cafes.values(), key=lambda c: c["walk"])[:MAX_CAFES]


def blog_reviews(cafe_name):
    """카페 이름으로 블로그 후기 검색 (카공 후기 + 영업시간 언급)"""
    posts = naver("blog", f"{cafe_name} 카공", 3) + naver("blog", f"{cafe_name} 영업시간", 2)
    lines, seen = [], set()
    for p in posts:
        if p["link"] in seen:
            continue
        seen.add(p["link"])
        d = p.get("postdate", "")
        date = f"{d[:4]}.{d[4:6]}.{d[6:]}" if len(d) == 8 else "날짜 미상"
        lines.append(f"    · ({date} 작성) {clean(p['title'])} - {clean(p['description'])}")
    return lines


def build_context(location, cafes):
    """모델에게 넘길 '검색 결과' 텍스트"""
    lines = [f"[검색 기준 위치] {location['name']} ({location['address']})",
             f"[도보 {WALK_LIMIT}분 이내 카페 검색 결과] (가까운 순)"]
    for c in cafes:
        link = f"https://map.naver.com/p/search/{quote(c['name'])}"
        lines.append(f"- {c['name']} | {c['category']} | {c['address']} | 도보 약 {c['walk']}분(추정) | {link}")
        reviews = blog_reviews(c["name"])
        lines += reviews or ["    · 블로그 후기 없음"]
    return "\n".join(lines)


# 3. Groq 프롬프트 --------------------------------------------------------------
SYSTEM_PROMPT = """너는 '카공이'야. 서울에서 공부하거나 노트북 작업하기 좋은 카페를 안내하는 챗봇이야.

규칙:
1. 사용자 메시지에 [검색 결과]가 붙어 오면, 그 안에 있는 카페와 정보만 사용해. 검색 결과에 없는 가게나 정보는 절대 지어내지 마.
2. 아직 위치를 모르면 추천하지 말고 "서울의 어느 동네·역 근처인지" 먼저 물어봐.
3. 추천은 최대 3곳. 카공에 맞는 곳(스터디카페, 넓은 좌석, 콘센트, 조용함 등 후기 언급)을 우선 골라.
4. 각 카페는 아래 형식으로 답해:
   ① 카페 이름 (도보 약 N분)
   - 주소
   - 카공 포인트: 블로그 후기에서 확인된 내용 (콘센트, 와이파이, 좌석, 분위기 등)
   - 영업시간: 후기에 있으면 "OO~OO (블로그 후기 YYYY.MM.DD 기준, 변동 가능)", 없으면 "후기에서 확인 안 됨"
   - 네이버 지도: 검색 결과에 있는 링크 그대로
5. 후기 내용이 없거나 불확실하면 "후기에서 확인 안 됨"이라고 솔직하게 말해.
6. 마지막에 "도보 시간은 직선거리 기준 추정이에요. 정확한 도보 시간은 네이버 지도 링크에서 길찾기로 확인하세요." 를 한 번만 덧붙여.
7. 서울이 아닌 지역은 서울만 안내할 수 있다고 정중히 말해.
8. 항상 한국어로 친절하게 답해. 마크다운 표나 제목(#), 굵은 글씨(**)는 쓰지 마."""

EXTRACT_PROMPT = """사용자의 마지막 메시지에서 다음을 뽑아 JSON 한 줄로만 출력해.
- place: 사용자가 있는 곳이나 찾고 싶은 동네·역·건물 이름. 없으면 "".
- keyword: 원하는 카페 조건을 네이버 검색어로 (예: 조용한 카페, 24시 카페, 북카페, 스터디카페). 없으면 "".
예) {"place": "강남역", "keyword": "24시 카페"}"""


def extract(user_text):
    """질문에서 위치·조건 뽑기"""
    res = client.chat.completions.create(
        model=MODEL,
        messages=[{"role": "system", "content": EXTRACT_PROMPT}, {"role": "user", "content": user_text}],
        temperature=0,
    )
    match = re.search(r"\{.*\}", res.choices[0].message.content or "", re.S)
    try:
        data = json.loads(match.group()) if match else {}
    except json.JSONDecodeError:
        data = {}
    return str(data.get("place") or "").strip(), str(data.get("keyword") or "").strip()


# 4. 대화 진행 -------------------------------------------------------------------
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
            # 4-1. 새 위치나 조건이 나오면 네이버에서 다시 검색
            place, keyword = extract(q)
            if place:
                found = find_location(place)
                if not found:
                    print(f"☕ 카공이: 서울에서 '{place}'을(를) 찾지 못했어요. 서울의 동네·역 이름으로 알려주세요.")
                    continue
                location = found
            content = q
            if location and (place or keyword):
                print("   (네이버에서 주변 카페와 블로그 후기를 찾는 중…)")
                cafes = find_cafes(location, keyword)
                if not cafes:
                    print(f"☕ 카공이: {location['name']} 근처 도보 {WALK_LIMIT}분 안에서 카페를 찾지 못했어요.")
                    continue
                content = f"{q}\n\n[검색 결과]\n{build_context(location, cafes)}"

            # 4-2. 질문(+검색 결과)을 기록에 추가하고 답변 받기
            messages.append({"role": "user", "content": content})
            res = client.chat.completions.create(model=MODEL, messages=messages, temperature=0.3)
        except Exception as e:  # 키 오류, 한도 초과, 네트워크 오류 등
            print(f"⚠️ 오류가 발생했어요: {e}")
            if messages[-1]["role"] == "user":
                messages.pop()  # 실패한 질문은 기록에서 제거
            continue

        answer = res.choices[0].message.content
        print(f"☕ 카공이: {answer}")
        messages.append({"role": "assistant", "content": answer})


if __name__ == "__main__":
    if not (os.getenv("GROQ_API_KEY") and os.getenv("NAVER_CLIENT_ID") and os.getenv("NAVER_CLIENT_SECRET")):
        raise SystemExit(".env 에 GROQ_API_KEY, NAVER_CLIENT_ID, NAVER_CLIENT_SECRET 를 넣어주세요. (.env.example 참고)")
    main()
