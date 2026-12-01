# 수행이 (Suhaengi)

수행이는 수행평가 안내문 PDF를 올리면 마감일, 배점, 채점 기준을 읽어내고, 기준에서 역산한 준비 계획을 날짜별로 짜주는 AI 에이전트입니다. 결과물을 대신 써주지 않고, 학생이 스스로 준비하도록 돕는 코치 역할만 합니다.

## 어떻게 동작하나

```
안내문 PDF 업로드
 → ① 추출: 마감일·배점·채점 기준을 JSON으로 구조화           (AI)
 → ② 확인: 학생이 추출 결과를 검토·수정하고 확정              (사람)
 → ③ 분해: 채점 기준마다 준비 작업과 예상 시간 생성            (AI)
 → ④ 배치: 요일별 공부 시간 안에서 날짜별로 작업 배치          (직접 만든 알고리즘)
```

- AI는 읽고 나누는 일만 하고, 날짜 배치는 `core/scheduler.py`의 순수 파이썬 함수가 합니다. 같은 입력이면 항상 같은 일정이 나오고, pytest로 검증합니다.
- 마감일과 배점은 학생이 확정해야 다음 단계로 넘어갑니다. AI 추출은 틀릴 수 있기 때문입니다.
- 마감 전에 다 넣을 수 없는 작업은 조용히 넘기지 않고 "배치 불가"로 알려줍니다.
- 완성된 계획은 구글 캘린더로 보내거나 `.ics` 파일로 내려받을 수 있습니다. 구글 연결은 수행이가 만든 "수행이" 캘린더에만 쓰고, 다시 보내도 일정이 겹치지 않고 고쳐집니다.

## 로컬에서 실행

```bash
pip install -r requirements.txt
cp secrets.toml.example .streamlit/secrets.toml   # 키 입력. 로컬에서는 RESULT_CACHE 줄을 "on"으로 바꿔도 된다
python -m pytest                                  # 테스트 (실제 AI·DB·구글은 부르지 않음)
streamlit run app.py                              # 앱 실행
```

평가 스크립트:

```bash
python -m scripts.evaluate simulate    # 마감순 vs 균형 배치 시뮬레이션 (AI 안 씀)
python -m scripts.evaluate check       # data/labels/ 정답 JSON 형식 점검 (AI 안 씀, accuracy 전에)
python -m scripts.evaluate accuracy    # data/samples/X.pdf 추출 결과를 data/labels/X.json과 비교 (AI 씀)
```

## 배포 (Streamlit Community Cloud)

1. GitHub에 push한다. `.streamlit/secrets.toml`, `.env`, `.cache/`, `data/samples/`는 `.gitignore`로 올라가지 않는다.
2. share.streamlit.io에서 저장소 `Yyeon222/suhaengi`, 브랜치 `main`, 파일 `app.py`를 고른다.
3. Advanced settings에서 Python 버전을 고른다. `requirements.txt`는 Python 3.14에서 확인한 버전으로 고정돼 있다. 3.14가 없으면 고를 수 있는 가장 높은 버전으로 하고, 배포 후 앱이 정상 동작하는지 확인한다.
4. 같은 화면의 Secrets 칸에 아래 7개를 넣는다. 값은 로컬 `secrets.toml`과 같고, **`RESULT_CACHE`는 반드시 `"off"`**, `GOOGLE_REDIRECT_URI`는 배포 주소로 둔다.

| 이름 | 설명 |
|---|---|
| `GEMINI_API_KEY` | Google AI Studio에서 받은 키 |
| `SUPABASE_URL` | Supabase 프로젝트 주소 |
| `SUPABASE_SECRET_KEY` | Supabase secret 키 (`sb_secret_…`). 서버에서만 쓴다 |
| `RESULT_CACHE` | `"off"`. 분석 결과를 서버 파일로 남기지 않는다 |
| `GOOGLE_CLIENT_ID` | Google Cloud OAuth 클라이언트 ID |
| `GOOGLE_CLIENT_SECRET` | Google Cloud OAuth 클라이언트 보안 비밀번호. 서버에서만 쓴다 |
| `GOOGLE_REDIRECT_URI` | 로컬 `http://localhost:8501`, 배포 `https://suhaengi.streamlit.app`. 끝에 `/`를 붙이지 않는다 |

5. 저장소가 비공개(private)이면 Streamlit이 GitHub 접근 권한을 요청한다. 앱 공개 범위는 앱 설정의 Sharing에서 정한다.
6. 기존 모듈을 고쳐 push한 뒤에는 앱 관리 화면에서 **Reboot app**을 하고 배포 사이트를 직접 열어 확인한다. 서버가 예전 모듈을 메모리에 들고 있어 `ImportError`가 날 수 있다. (2026-11-08에 실제로 겪음)

### 구글 캘린더 연결 설정 (Google Cloud Console)

구글 설정 3개가 없으면 연결 버튼이 숨겨지고 `.ics` 파일 내려받기만 보인다.

1. Google Calendar API를 사용 설정한다.
2. OAuth 동의 화면을 대상 "외부", 상태 "테스트"로 만들고, 범위에 `https://www.googleapis.com/auth/calendar.app.created`를 추가한다.
3. 연결을 쓸 구글 계정을 테스트 사용자로 등록한다. (최대 100명)
4. 유형이 "웹 애플리케이션"인 OAuth 클라이언트를 만들고, 승인된 리디렉션 URI에 위 `GOOGLE_REDIRECT_URI` 값 두 개를 넣는다.

### 회원 DB 표 만들기 (Supabase SQL Editor)

```sql
create table public.users (
  username        text primary key,
  password_hash   text not null,
  grade           int  not null check (grade between 1 and 3),
  weekday_minutes int[] not null check (array_length(weekday_minutes, 1) = 7)
);
alter table public.users enable row level security;   -- 정책을 만들지 않아 공개 키로는 아무것도 못 읽는다
grant select, insert, update on public.users to service_role;
```

> 마지막 `grant` 줄을 빠뜨리면 secret 키로도 403(42501) 오류가 난다. SQL로 만든 표에는 권한이 자동으로 붙지 않기 때문이다. (2026-11-03에 실제로 겪음)

## 구조

```
app.py                 Streamlit 화면 (배치와 Streamlit 호출만)
core/schemas.py        데이터 구조의 단일 출처 (AI 출력 형식, 회원 프로필, 캘린더 일정)
core/llm_client.py     AI 호출. 이 파일만 고치면 모델을 바꿀 수 있다
core/handout_form.py   추출 결과 확인·수정 폼 검증
core/tasks.py          준비 작업(분해 결과) 검증
core/scheduler.py      일정 배치 알고리즘 (AI 안 씀)
core/evaluation.py     정확도 비교·시뮬레이션 계산
core/auth.py           비밀번호 해시·검사 (순수 함수, scrypt + 솔트)
core/user_store.py     회원 DB(Supabase) 호출
core/calendar_export.py  계획을 일정 목록과 .ics 파일로 변환 (순수 함수)
core/calendar_client.py  구글 캘린더 호출과 OAuth(PKCE) 처리
styles/tokens.css      화면 색·글꼴 값 (값은 이 파일에만)
styles/app.css         화면 규칙 (app.py가 읽어서 넣는다)
scripts/evaluate.py    평가 실행 스크립트
scripts/diagnose_llm.py  AI 응답 속도 진단
tests/                 테스트
data/samples/          안내문 샘플 PDF (GitHub에 올리지 않음)
data/labels/           샘플별 정답 JSON (정확도 측정용)
```

## 화면 디자인

컨셉은 **말수 적은 코치**다. 학생이 채점 기준표에 볼펜으로 적고 형광펜을 긋는 모습에서 색을 가져왔다.

- **색**: 볼펜 남색 한 계열을 진하기 3단계로 나눠 위계를 만든다(진함: 제목·버튼, 중간: 부담 막대, 옅음: 바탕). 형광펜 노랑은 배점 지도에서 배점이 가장 큰 기준 하나에만 쓴다. 빨간색은 배치 실패와 부담 80% 이상인 날에만 쓴다.
- **글꼴**: 2종이고 역할이 하나씩이다. 제목과 숫자는 명조 계열 함렛(Hahmlet), 본문은 IBM Plex Sans KR이다. 제목 크기는 1.2배씩 커지는 고정 비율이다.
- **숫자가 먼저**: 남은 일수와 총점은 큰 숫자로 보여준다. 날짜별 계획은 날짜, 할 일, 하루 부담 막대를 한 줄에 둔 장부 하나로 보여준다.
- **피한 것**: 이모지 아이콘, 가운뎃점으로 이어 붙인 정보(`A · B · C`), 같은 카드 반복, 상자 안의 상자, 크림색 바탕. 흔히 AI가 만든 화면처럼 보이게 하는 기본값들이다.
- **CSS**: 처음(11/04)에는 Streamlit 설정(`.streamlit/config.toml`)만 썼다. 그런데 설정만으로는 같은 정보가 두 번 나오는 화면과 너무 튀는 경고 색을 고칠 수 없어서, 12/01에 CSS를 허용했다. 색·글꼴 값은 `styles/tokens.css`에만, 규칙은 `styles/app.css`에만 둔다. Streamlit은 CSS 파일을 직접 연결하지 못해서 `app.py`가 두 파일을 읽어 `<style>`로 넣는다.
- **보안**: 장부의 할 일 제목은 AI가 안내문에서 만든 글이라 믿을 수 없다. 그래서 `html.escape`로 태그를 글자로 바꿔서 넣는다.

## 개인정보와 무료 한도

- 저장하는 것은 아이디, 비밀번호 해시, 학년, 요일별 공부 시간뿐이다. 비밀번호 원문, 업로드한 PDF, 분석 결과는 저장하지 않는다.
- 구글 캘린더 토큰은 DB에 저장하지 않는다. 접속 중인 세션 메모리에만 두고, 만료되면 다시 연결한다. 오래 살아 있는 refresh token은 요청하지 않는다.
- 구글 권한은 가장 좁은 `calendar.app.created`만 받아서, 학생의 다른 일정을 읽지 않는다. 캘린더 일정에 알림은 넣지 않는다.
- 분석 결과는 브라우저 세션에만 있고, 탭을 닫으면 사라진다. 배포 서버에서는 `RESULT_CACHE = "off"`로 결과 파일 캐시를 끈다.
- 업로드 전에 이름·학번을 지우라는 안내를 화면에 둔다. 무료 AI 서비스라 입력 내용이 서비스 개선에 쓰일 수 있다는 점도 함께 알린다.
- 무료 한도를 지키려고 세션당 분석 횟수를 5회로 제한하고, 한도 초과·서버 혼잡(429/500/503)만 간격을 늘려 재시도한다. 서버 사정으로 실패한 경우에는 횟수를 차감하지 않는다.

## 평가 결과

### 일정 균형: 마감순 단순 배치 vs 균형 배치(v1)

가상 시나리오 100개(seed=0). "몰리는 날"은 하루 부담 0.8 이상인 날이다.

| 방식 | 평균 최대 부담 | 평균 몰리는 날 수 | 배치 실패 수 |
|---|---|---|---|
| 마감순 단순 배치 | 0.97 | 3.20 | 61 |
| 균형 배치 (역산 추가 전) | 0.85 | 1.17 | 165 |
| 균형 배치 (역산 추가 후, 현재) | 0.87 | 1.57 | 66 |

**1차 결과에서 발견한 문제.** 처음 균형 배치는 부담은 낮았지만 배치 실패가 단순 배치의 2.7배였다. 원인: 주말은 가용 시간이 커서 같은 작업을 넣어도 부담 비율이 낮다. 그래서 첫 작업이 마감 직전 주말로 가고, 작업 순서(order)를 지켜야 하는 뒤 작업들이 그 뒤 며칠에 몰려 들어갈 자리가 없어졌다. "부담이 가장 낮은 날"만 보고 "뒤 작업이 들어갈 날이 남는가"는 보지 않았기 때문이다.

**고친 방법(역산).** 작업을 놓기 전에, 남은 작업들을 마감 전날부터 거꾸로 최대한 늦게 채워 본다. 그러면 지금 작업의 '마지막 가능일'이 나오고, 그날까지만 부담이 가장 낮은 날을 고른다. 다 넣을 방법이 아예 없으면 최대한 많이 넣도록 들어가는 가장 이른 날에 놓는다.

**고친 뒤.** 배치 실패가 165 → 66건으로 줄어 단순 배치(61건)와 비슷해졌고, 부담은 여전히 더 낮다. 최대 부담은 53개 시나리오에서 더 낮고(같음 43, 높음 4), 몰리는 날 수는 82개에서 더 적다(같음 15, 높음 3). 실패 수가 서로 다른 시나리오는 6개뿐이다. 남은 5건 차이와 부담이 약간 오른 이유(0.85 → 0.87)는 아직 분석하지 않았다.

### 추출 정확도

측정 예정. `data/labels/`에 정답 JSON을 만들고 `check`로 점검한 뒤, `python -m scripts.evaluate accuracy`로 마감일·배점 일치율과 채점 항목 누락률을 잰다. (목표: 마감일 95%, 배점 90%, 누락률 10% 이하)

## 한계

- 새로고침하면 로그아웃되고, 세션당 분석 횟수 제한도 새로고침으로 초기화된다.
- 비밀번호 찾기가 없고, 로그인 시도 횟수 제한이 없다.
- 균형 배치는 역산을 추가한 뒤에도 시뮬레이션에서 배치 실패가 단순 배치보다 5건 많다(66 vs 61).
- 무료 티어 모델(`gemini-3.5-flash-lite`)을 쓴다. 혼잡한 시간에는 응답이 늦거나 실패할 수 있다.
- 구글 앱 검증을 받지 않아, 등록한 테스트 사용자(최대 100명)만 캘린더를 연결할 수 있고 "확인되지 않은 앱" 경고가 뜬다. 다른 사용자는 `.ics` 파일을 쓴다.
- 구글 캘린더 연결은 약 1시간 뒤 만료되어 다시 연결해야 한다. 만료 처리는 테스트로만 확인했다.
- 작업을 줄인 뒤 다시 보내도, 이미 캘린더에 넣은 일정은 지워지지 않는다. 넣거나 고치기만 한다.
- 화면 CSS는 Streamlit 내부 구조(`data-testid`)를 고른다. Streamlit 버전을 올리면 화면이 깨질 수 있어서 `requirements.txt`에서 버전을 고정했고, 올린 뒤에는 화면을 눈으로 확인해야 한다.
- 확인 화면의 "⚠️ 확인 필요" 표시는 `core/handout_form.py`가 붙이는데, 아직 이모지가 남아 있다.

## 개발 상태

- [x] 기획서, 스키마, AI 호출 코드
- [x] 업로드·추출·확인 화면
- [x] 준비 작업 분해
- [x] 스케줄러 v1 + 테스트 (역산으로 배치 실패 수정)
- [x] 로그인·회원가입 (학년, 요일별 공부 시간)
- [x] 구글 캘린더 연결과 `.ics` 내보내기 (로컬·배포 확인)
- [x] 평가: 시뮬레이션 완료, 추출 정확도 측정 예정
- [x] 배포와 사용자 테스트(11/05)
