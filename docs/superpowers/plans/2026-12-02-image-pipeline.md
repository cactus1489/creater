# Mock Image Pipeline Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** 기존 script.json에서 장면 프롬프트를 만들고, Mock PNG·실패/재시도 보고서·렌더링 가능한 별도 결과 JSON을 생성한다.

**Architecture:** `app/image_generator/`에 BaseImageProvider 및 ImageRequest, MockImageProvider, prompt_builder, pipeline을 추가한다. 기존 planner/editor와 테스트는 수정하지 않는다. 기존 load_script/validate_plan/resolve_scene_media를 재사용한다.

**Tech Stack:** Python 3.12 표준 라이브러리(ABC, dataclasses, json, struct, zlib, hashlib), 기존 FFmpeg는 최종 연결 검증에만 사용.

**Spec:** 사용자의 이번 요청 1~11. 이번 범위는 이미지 생성 부분이며 실제 외부 Provider·API·인물/음성 합성은 구현하지 않는다.

## Global Constraints

- Mock만 활성화. CLI --provider 또는 SUNNY_IMAGE_PROVIDER로 선택하며 mock 외에는 쓰기/호출 전에 거절한다. API 키를 읽거나 로그에 기록하지 않는다.
- 프롬프트에 메시지·인물 설정·행동·장소·시간대·구도·조명·분위기·9:16 및 글자/로고/워터마크 금지를 명시한다. 공통 스타일은 모든 장면에서 고정한다. 템플릿 분석이며 실제 의미 이해/인물 일관성 보장은 아니다.
- Mock PNG는 540×960의 비개인 기하학적 테스트 자료다. 얼굴을 만들지 않으며 실제 AI 이미지로 표시하지 않는다.
- 원본 입력은 jobs/ 내부만 읽고 출력도 jobs/ 내부 별도 폴더로 제한한다. 원본 JSON과 기존 이미지/MP4를 덮어쓰지 않는다.
- image_prompts.json과 원본 사본은 불변. report는 소유권/원본 해시를 확인하고 잠금 하에서 원자적으로 갱신하며 시도별 불변 보고서도 남긴다.
- 이미지 생성은 임시 파일에 수행하고 PNG 검증 후 최종 경로에 덮어쓰기 없이 게시한다. 성공 이미지의 파일·SHA256이 일치해야 건너뛴다. 임의의 기존/손상 이미지는 재생성하지 않고 안내한다.
- 모든 장면 성공 시에만 script.generated.json을 게시하고 기존 대본 검증+미디어 경로 검증을 수행한다. 원래 미디어 경로는 원본 사본에 보존한다.
- --only-failed는 기존 보고서가 필요하며 실패 장면만 선택한다. 변경된 입력·프롬프트·Provider는 새 출력 폴더를 요구한다. --dry-run은 파일 쓰기·Provider 호출 없음.
- 실제 Provider 연결 시 별도 승인, 공식 API/비용/약관 확인, 환경변수 인증·타임아웃·재시도·안전한 오류 코드와 비밀정보 비기록이 필요하다. 이번에는 SDK나 네트워크 구현 없음.

## Review Focus

- 외부 Provider를 쓰기 전에 거절하고 예외 원문/키를 보고서에 노출하지 않는다.
- 실패 장면 재시도에서 이미 성공한 이미지나 원본을 바꾸지 않는다.
- 출력 경로·symlink·이름 충돌·변경된 원본에 대해 안전하게 중단한다.
- 보고서 손상·실행 중단·기존 이미지 해시 불일치는 생성하지 말고 복구 방법을 안내한다.
- generated JSON의 상대 경로가 실제 출력 폴더를 기준으로 해석되어 렌더러와 호환된다.

## Task 1

**Files:** Create `app/image_generator/__init__.py`, `base.py`, `mock_provider.py`, `prompt_builder.py`, `pipeline.py`, `tests/test_image_generator.py`; Modify `README.md` only.

**Interfaces:** `BaseImageProvider.generate(request: ImageRequest, output: Path) -> None`; `build_prompts(plan: dict) -> dict`; `run_pipeline(script: Path, output_dir: Path | None = None, provider: BaseImageProvider | None = None, only_failed: bool = False, dry_run: bool = False) -> dict`.

- [x] 테스트 작성 → 미구현 RED 확인.
- [x] Provider·프롬프트·저장/재개 CLI 구현 → 전체 GREEN.
- [x] 실제 Mock CLI, dry-run, 성공 이미지 재사용과 renderer 연결 검증.
- [x] 기존 60개 이미지/JSON/MP4 SHA256 비교, README·최종 리뷰 결과 기록.

## 완료 기록

- Task 1: complete. 최초 모듈 부재로 RED 확인. 기존 42 + 신규 14 = 전체 unittest 56/56 GREEN. FFmpeg 실동작 회귀 테스트 2개 포함.
- 별도 코드 리뷰에서 부분 실패 보고서의 image_path가 장면 ID와 다르게 변경될 때 잘못된 이미지 연결을 허용하는 결함을 발견했다. 회귀 테스트 RED 후 성공 행의 정확한 상대 경로를 검사하도록 수정했고 전체 suite GREEN.
- CLI 생성 5장, 재실행 생성 0·재사용 5장. dry-run CLI 폴더 생성 없음. 실패 장면만 재시도하는 테스트 통과.
- jobs/image_pipeline_mock/script.generated.json을 변경 없는 렌더러에 전달해 output/image-pipeline-mock/reel.mp4 생성. 24초·1080×1920·30fps·h264·yuv420p, 전체 디코딩 성공, 장면 이미지와 한글 자막 육안 확인.
- 기존 이미지/JSON/MP4 60개 SHA256 전체 동일. 기존 planner/editor/테스트는 수정하지 않았고 README만 기존 파일 중 변경했다. 외부 API·설치·개인 얼굴/음성 생성·Git 커밋 없음.
