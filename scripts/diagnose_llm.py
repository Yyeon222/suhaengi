"""추출이 왜 시간 초과로 실패하는지 숫자로 확인하는 진단 도구. (앱과 테스트에서는 쓰지 않는다)

같은 PDF를 생각 수준만 바꿔 한 번씩 보내고, 걸린 시간·끝난 이유·토큰 수를 표로 찍는다.
실제 AI를 부르므로 무료 한도를 설정 개수만큼 쓴다. 결과 내용(안내문 정보)은 출력하지 않는다.

실행 (프로젝트 폴더에서):
    python -m scripts.diagnose_llm "PDF 경로"
    python -m scripts.diagnose_llm "PDF 경로" --levels default,LOW,MINIMAL --timeout 180
    python -m scripts.diagnose_llm --list-models               (쓸 수 있는 모델 이름 보기)
    python -m scripts.diagnose_llm "PDF 경로" --model 모델이름 --levels default
"""
import argparse
from pathlib import Path

# AI SDK는 여기서 import하지 않는다. AI 호출은 core/llm_client.py 한 곳에만 두는 규칙 때문이다.
from core.llm_client import list_models, measure_extract

VALID_LEVELS = {"default", "MINIMAL", "LOW", "MEDIUM", "HIGH"}
COLUMNS = ["model", "thinking_level", "seconds", "ok", "finish_reason", "input_tokens", "output_tokens", "thinking_tokens", "error"]


def parse_levels(text: str) -> list:
    levels = [part.strip() for part in text.split(",") if part.strip()]
    unknown = [level for level in levels if level not in VALID_LEVELS]
    if unknown:
        raise argparse.ArgumentTypeError(f"알 수 없는 생각 수준: {unknown} (가능: {sorted(VALID_LEVELS)})")
    return levels


def main() -> None:
    parser = argparse.ArgumentParser(description="추출 요청의 시간·토큰 진단")
    parser.add_argument("pdf", type=Path, nargs="?", help="진단할 PDF 경로")
    parser.add_argument("--levels", type=parse_levels, default=["default", "LOW"], help="쉼표로 구분 (기본: default,LOW)")
    parser.add_argument("--timeout", type=int, default=180, help="요청 하나의 시간 제한(초), 기본 180")
    parser.add_argument("--model", default=None, help="비교할 모델 이름 (생략하면 앱과 같은 모델)")
    parser.add_argument("--list-models", action="store_true", help="쓸 수 있는 모델 이름만 보여주고 끝낸다")
    args = parser.parse_args()

    if args.list_models:
        for name in list_models():
            print(name)
        return
    if args.pdf is None:
        parser.error("PDF 경로가 필요합니다. (모델 목록만 볼 때는 --list-models)")

    pdf_bytes = args.pdf.read_bytes()
    print(f"파일 크기: {len(pdf_bytes) / 1024:.0f}KB, 설정 {len(args.levels)}개를 차례로 보냅니다. (요청마다 최대 {args.timeout}초)\n")

    rows = []
    for level in args.levels:
        print(f"- 생각 수준 {level} 보내는 중...", flush=True)
        thinking_level = None if level == "default" else level
        rows.append(measure_extract(pdf_bytes, thinking_level=thinking_level, timeout_ms=args.timeout * 1000, model=args.model))

    print()
    print(" | ".join(COLUMNS))
    for row in rows:
        print(" | ".join(str(row.get(column, "")) for column in COLUMNS))


if __name__ == "__main__":
    main()
