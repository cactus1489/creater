# Script JSON Video Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** 기존 jobs/latest/script.json을 읽어 계획한 24초·5장면을 한국어 하단 자막과 배경색으로 렌더링하고 규격·전체 디코딩을 검증한다.

**Architecture:** 새 `app/editor/script_reel.py`가 기존 planner의 JSON 검증과 local_reel의 도구 실행·글꼴 설정을 재사용한다. 기존 `validate_probe()`에 기본값 15초를 유지하는 선택 인자 `expected_duration`을 추가한다. 자막·배경 타임라인은 JSON에서 읽으며 영상 생성 후 검증에 성공한 MP4만 게시한다.

**Tech Stack:** Python 3.12 표준 라이브러리, FFmpeg/libass/libx264, ffprobe, Malgun Gothic.

**Spec:** 이번 사용자 요청: script.json 입력 → 장면 시간/자막/배경 → 1080×1920, 30fps, H.264/yuv420p → 별도 작업 폴더 저장 → ffprobe 및 전체 디코딩. 기존 22개 테스트와 test_reel.mp4 보존.

## Global Constraints

- 프로젝트 루트 확인: D:/dev/AI/Sunny-AI-Reels. 별도 checkout·설치·외부 API·개인 자료 합성·Git 커밋 없음.
- 기존 planner·Provider·JSON·22개 테스트를 수정하지 않는다. 기존 영상 CLI의 15초 기본 동작을 유지한다.
- 입력은 프로젝트 jobs/ 안의 schema_version 1 Mock JSON이다. 기존 validate_plan으로 장면 연속성·전체 길이를 확인한다.
- 출력은 output/ 안의 새 작업 폴더이며 입력 경로와 SHA256·원본 바이트 사본을 남긴다. 기본 폴더 이름은 입력 SHA256 일부+UUID를 사용한다. 명시한 --job-dir이 이미 있으면 거절한다.
- 기존 맑은 고딕 ASS 스타일과 하단 여백을 유지한다. 긴 한글 자막은 화면 너비에 맞춰 자동 줄바꿈한다.
- 장면별 영상 설명과 프롬프트는 원본 사본으로 보존하고 이번 렌더링에서는 로컬 배경색과 자막만 사용한다.

## Review Focus

- 입력 JSON의 자막 문자열이 ASS 스타일 명령으로 해석되지 않아야 한다.
- JSON의 변경된 장면 시간과 subtitle을 사용해야 하며 기본 대본/시간을 재생성하지 않는다.
- 잘못된 JSON·실행 파일·글꼴은 렌더링 전 검증하고 기존 작업 폴더/MP4를 보호한다.
- 24초를 15초로 오판하지 않으며 30fps 및 무음·규격을 확인한다.
- 전체 디코딩 실패 시 성공 결과로 게시하지 않는다. 실행 실패 시 새 작업 폴더의 입력/자막은 진단용으로 남을 수 있다.

## Task 1: JSON 렌더러 연결

**Files:** Create `app/editor/script_reel.py`, `tests/test_script_reel.py`; Modify `app/editor/local_reel.py`(길이 검증 선택 인자), `README.md`.

**Interfaces:** `load_script(path: Path) -> tuple[dict, bytes]`; `build_ass(plan: dict) -> str`; `format_subtitle(text: str) -> str`; `validate_render_probe(data: dict, expected_duration: int) -> dict`; `render_script(script: Path, ffmpeg: str, ffprobe: str | None = None, font: Path = DEFAULT_FONT, job_dir: Path | None = None) -> dict`.

- [x] 새 테스트 작성 후 모듈 부재로 RED 확인. 기존 22개 통과 확인.
- [x] 선택적 길이 검증 인자와 새 렌더러·CLI 구현 후 전체 테스트 GREEN 확인.
- [x] 실제 CLI로 기존 JSON 렌더링. ffprobe·전체 디코딩 성공과 각 장면 중간/경계 이미지에서 자막·배경 변화 확인.
- [x] 기존 MP4·JSON·planner·기존 테스트 SHA256 보존, 문서·검토 기록 갱신.

## 보존 기준 SHA256

- output/test_reel.mp4: BF95C2D1E82C10308BECC1DBEF9B10D3BEBDF8A9D43DF28604306ED0E46426AD
- jobs/latest/script.json: 9BD694895588779BDA7C3803026400923FB32D93F6C12FC4179C406C9A4ADFB9
- app/planner/reel_plan.py: F6A780FAA71DFDEA47C99B1D22C5E5FE64D62BACBF097D0712306560E23CF4A6
- tests/test_local_reel.py: 02916C2435446A8B1BBFB0B0D62EE0251F2398D55FECE3935FD29F2E63301A47
- tests/test_reel_plan.py: 4160B00447ACEEF9011E854FCAA4D761F71D200C52BE0D2232035D62021F641B

## 진행 기록

- 사용자가 구현·실제 렌더링·검증을 명시적으로 승인했다. 요청 범위 내에서 진행한다.
- Task 1: complete — 신규 모듈 부재로 RED 확인 후 전체 unittest 32/32 GREEN(기존 22 + 신규 10).
- 실제 CLI 출력: output/latest-script-9bd69489/reel.mp4, 124,248바이트. ffprobe 24초·1080×1920·30fps·h264·yuv420p, 전체 디코딩 성공.
- 5개 중간 장면 및 4개 전환 경계의 한글 자막·배경을 이미지로 확인. 프레임 89/90, 209/210, 389/390, 599/600의 픽셀 검사로 3·7·13·20초 배경 전환 확인.
- 별도 읽기 전용 리뷰에서 기본 24초 경로의 차단 결함은 발견되지 않았다. 리뷰어의 승인 범위 질문에는 이번 사용자의 명시적 영상 생성 요청이 권한임을 설명했다.
