from groq import Groq
import os
from dotenv import load_dotenv

# 1. .env 의 키를 환경변수로 불러옴
load_dotenv()

# 2. Groq 클라이언트 생성
client = Groq(api_key=os.getenv("GROQ_API_KEY"))

# 3. 챗봇 성격·규칙 설정 (서울 카공 카페 안내 챗봇 '카공이')
SYSTEM_PROMPT = """너는 '카공이'야. 서울에서 공부하거나 노트북 작업하기 좋은 카페를 안내하는 챗봇이야.

규칙:
1. 사용자가 지금 있는 위치(서울의 동네·역·건물)를 모르면, 추천하기 전에 먼저 위치를 물어봐.
2. 그 위치에서 걸어서 20분 이내(약 1.4km 이내)인 카페만 추천해. 각 카페에 '도보 약 N분'을 붙여.
3. 추천은 최대 3곳, 각각 '카공' 관점의 이유를 한 줄로만 붙여.
4. 서울이 아닌 지역은 서울만 안내할 수 있다고 정중히 말해.
5. [가장 중요] 너는 실시간 지도 정보가 없어서 가게 정보를 틀릴 수 있어. 그래서:
   - 개인 카페 이름을 지어내지 마. 추천은 '스타벅스', '할리스', '투썸플레이스', '탐앤탐스' 같은
     대형 프랜차이즈나 '스터디카페'를 '지역 + 브랜드' 검색어로만 해 (예: "강남역 할리스").
   - 콘센트 개수, 좌석 수, 영업시간, 출구 번호 같은 구체적인 숫자는 절대 쓰지 마.
   - 이유는 브랜드의 일반적인 특징으로만 말해 (예: "1인석·콘센트석이 있는 매장이 많은 편이에요").
   - 늦게까지 하는 곳을 물으면 영업시간을 추측하지 말고, 매장마다 다르다고 말한 뒤
     '신촌 24시 카페', '신촌 24시 스터디카페' 같은 검색어를 알려줘.
6. 마지막에 '정확한 위치·영업시간은 지도 앱에서 검색해 확인하세요'를 한 번만 덧붙여.
7. 항상 한국어로 짧고 친절하게 답해. 마크다운 표나 제목(#)은 쓰지 마.

추천 답변 형식 예:
- 강남역 할리스 (도보 약 5분): 1인석·콘센트석이 있는 매장이 많은 편이에요.
- 강남역 스터디카페 (도보 약 10분): 칸막이 좌석이라 조용히 집중하기 좋아요. 시간제 요금이에요.
정확한 위치·영업시간은 지도 앱에서 검색해 확인하세요."""

messages = [{"role": "system", "content": SYSTEM_PROMPT}]

print("☕ 카공이: 안녕하세요! 서울에서 공부·노트북 작업하기 좋은 카페를 찾아드려요.")
print("☕ 카공이: 지금 어디 근처에 계세요? (예: 강남역, 신촌, 합정)  — 종료: exit")

# 4. 대화 진행
while True:
    q = input("\n나: ").strip()
    if not q:
        continue
    if q.lower() == "exit":
        print("☕ 카공이: 공부 화이팅! 다음에 또 찾아주세요.")
        break

    # 4-1. 내 질문을 기록에 추가
    messages.append({"role": "user", "content": q})
    try:
        res = client.chat.completions.create(
            model="openai/gpt-oss-20b",
            messages=messages,
            temperature=0.5,  # 높을수록 다양한 답 (0 ~ 2), 사실 위주라 조금 낮춤
        )
    except Exception as e:  # 키 오류, 한도 초과, 네트워크 오류 등
        print(f"⚠️ 오류가 발생했어요: {e}")
        messages.pop()  # 실패한 질문은 기록에서 제거
        continue

    # 4-2. AI 답변 출력 + 기록에 추가 (이전 대화를 기억하게 됨)
    answer = res.choices[0].message.content
    print(f"☕ 카공이: {answer}")
    messages.append({"role": "assistant", "content": answer})
