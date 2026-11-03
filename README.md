# 수행이 (Suhaengi)

수행이는 수행평가 안내문 PDF를 올리면 마감일, 배점, 채점 기준을 읽어내고, 기준에서 역산한 준비 계획을 날짜별로 짜주는 AI 에이전트입니다. 결과물을 대신 써주지 않고, 학생이 스스로 준비하도록 돕는 코치 역할만 합니다.

자세한 내용은 [docs/PLAN.md](docs/PLAN.md)를 보세요.

## 실행

```bash
pip install -r requirements.txt
cp secrets.toml.example .streamlit/secrets.toml   # 키 입력
python -m pytest                                  # 테스트
streamlit run app.py                              # 앱 실행 (app.py는 개발 중)
```

## 구조

```
app.py                 Streamlit 화면 (개발 예정)
core/schemas.py        데이터 구조 (AI 출력 형식)
core/llm_client.py     AI 호출 (이 파일만 고치면 모델 교체 가능)
core/scheduler.py      일정 배치 알고리즘 (개발 예정)
tests/                 테스트
data/samples/          안내문 샘플 PDF (GitHub에 올리지 않음)
data/labels/           샘플별 정답 JSON (정확도 측정용)
docs/                  기획서, AI 활용 기록
```

## 개발 상태

- [x] 기획서, 스키마, AI 호출 코드
- [x] 업로드·추출·확인 화면
- [x] 준비 작업 분해
- [x] 스케줄러
- [ ] 정확도 측정과 사용자 테스트
