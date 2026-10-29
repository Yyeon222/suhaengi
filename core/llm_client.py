"""AI 호출을 이 파일 한 곳에 모은다.

다른 모델(Claude 등)로 바꿀 때는 이 파일만 고치면 된다.
나머지 코드는 extract_handout()만 부르고, 어떤 모델인지 모른다.

무료 한도를 아끼기 위해 세 가지를 한다.
1. 같은 PDF + 같은 프롬프트면 .cache/ 의 저장된 결과를 재사용한다.
2. 실패하면 간격을 늘려가며 재시도한다. (한도 오류 대비)
3. 호출마다 토큰 사용량을 .cache/usage.jsonl 에 기록한다. (비용·한도 측정용)
"""
import datetime
import hashlib
import json
import os
import time
from pathlib import Path
from typing import Optional

from core.schemas import Handout

CACHE_DIR = Path(".cache")
# AI Studio에서 쓸 수 있는 모델 이름으로 바꿔도 된다. 환경 변수 LLM_MODEL 로도 지정 가능.
# 2.5 계열은 예전부터 쓰던 사용자에게만 열려 있어 새 키로는 404가 나서, 무료 티어가 되는 정식 모델로 바꿨다. (2026-10-30)
DEFAULT_MODEL = "gemini-3.8-flash"
MAX_RETRIES = 3


class ApiKeyError(RuntimeError):
    """API 키가 설정되지 않았을 때 던진다.

    화면에서 '키 설정 문제'(개발자가 고칠 것)와 '호출 실패'(잠시 후 재시도)를
    오류 문구 비교 없이 예외 종류로 구분하기 위해 따로 만들었다.
    RuntimeError를 상속하므로 기존처럼 RuntimeError로 잡는 코드도 그대로 동작한다.
    """


def build_prompt() -> str:
    """추출 지시문. 연도가 없는 날짜를 해석할 수 있도록 올해 연도를 넣는다."""
    year = datetime.date.today().year
    return f"""너는 한국 고등학교 수행평가 안내문을 구조화하는 도우미다.
첨부된 PDF에서 지정된 JSON 스키마에 맞게 정보를 추출해라.

규칙:
- 안내문에 적힌 내용만 사용한다. 없는 값은 추측하지 말고 null로 둔다.
- 날짜는 YYYY-MM-DD 형식이다. 연도가 적혀 있지 않으면 {year}년으로 간주하고, uncertain_fields에 "due_date"를 넣는다.
- 채점 기준(rubric)은 표의 각 행을 하나의 항목으로 분리한다. 배점은 숫자만 쓴다.
- 교사 이름, 학생 이름 등 개인정보는 출력하지 않는다.
- 값이 불확실하거나 안내문이 모호한 필드 이름은 uncertain_fields에 넣는다.
- 안내문을 요약하거나 평가하지 말고, 있는 정보만 옮겨 담는다."""


def _cache_path(pdf_bytes: bytes, model: str) -> Path:
    """PDF 내용, 모델, 프롬프트가 모두 같을 때만 같은 캐시 파일이 되도록 해시를 만든다."""
    material = pdf_bytes + model.encode("utf-8") + build_prompt().encode("utf-8")
    return CACHE_DIR / f"{hashlib.sha256(material).hexdigest()}.json"


def _get_api_key() -> str:
    """환경 변수 GEMINI_API_KEY, 없으면 Streamlit secrets에서 읽는다. 코드에 키를 쓰지 않는다."""
    key = os.environ.get("GEMINI_API_KEY")
    if key:
        return key
    try:
        import streamlit as st

        return st.secrets["GEMINI_API_KEY"]
    except Exception:
        raise ApiKeyError("GEMINI_API_KEY가 설정되지 않았습니다. .streamlit/secrets.toml 또는 환경 변수를 확인하세요.")


def _log_usage(model: str, response) -> None:
    """토큰 사용량을 기록한다. 정확도 보고서의 '비용' 근거로 쓴다."""
    usage = getattr(response, "usage_metadata", None)
    if usage is None:
        return
    CACHE_DIR.mkdir(exist_ok=True)
    row = {
        "time": datetime.datetime.now().isoformat(timespec="seconds"),
        "model": model,
        "input_tokens": getattr(usage, "prompt_token_count", None),
        "output_tokens": getattr(usage, "candidates_token_count", None),
    }
    with open(CACHE_DIR / "usage.jsonl", "a", encoding="utf-8") as f:
        f.write(json.dumps(row, ensure_ascii=False) + "\n")


def extract_handout(pdf_bytes: bytes, model: Optional[str] = None) -> Handout:
    """수행평가 안내문 PDF를 받아 Handout으로 돌려준다."""
    model = model or os.environ.get("LLM_MODEL", DEFAULT_MODEL)

    cache_file = _cache_path(pdf_bytes, model)
    if cache_file.exists():
        return Handout.model_validate_json(cache_file.read_text(encoding="utf-8"))

    # 무거운 라이브러리는 실제로 호출할 때만 불러온다. (테스트가 가벼워진다)
    from google import genai
    from google.genai import types

    client = genai.Client(api_key=_get_api_key())
    config = types.GenerateContentConfig(
        response_mime_type="application/json",
        response_schema=Handout,
        temperature=0,  # 같은 입력에는 같은 결과가 나오도록
    )
    contents = [
        types.Part.from_bytes(data=pdf_bytes, mime_type="application/pdf"),
        build_prompt(),
    ]

    last_error: Optional[Exception] = None
    for attempt in range(MAX_RETRIES):
        try:
            response = client.models.generate_content(model=model, contents=contents, config=config)
            handout = Handout.model_validate_json(response.text)  # 스키마에 안 맞으면 여기서 오류
            _log_usage(model, response)
            CACHE_DIR.mkdir(exist_ok=True)
            cache_file.write_text(handout.model_dump_json(), encoding="utf-8")
            return handout
        except Exception as e:  # 한도 오류, 네트워크 오류, 형식 오류 모두 재시도 대상
            last_error = e
            if attempt < MAX_RETRIES - 1:
                time.sleep(2 ** (attempt + 1))  # 2초, 4초 간격으로 재시도

    raise RuntimeError(f"AI 호출에 {MAX_RETRIES}번 실패했습니다: {last_error}")
