# Local Reel Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Python과 기존 FFmpeg로 15초, 1080×1920, 하단 한국어 자막이 있는 `output/test_reel.mp4`를 생성하고 ffprobe로 검증한다.

**Architecture:** 기존 `app/editor/`에 표준 라이브러리 기반 모듈과 CLI를 추가한다. 로컬 단색 배경과 ASS 자막을 임시 작업 폴더에서 합성하고 검증을 통과한 MP4만 최종 경로에 게시한다. 기존 결과는 덮어쓰지 않는다.

**Tech Stack:** Python >=3.12, subprocess, unittest, FFmpeg/libx264/libass, ffprobe, Malgun Gothic.

**Spec:** 사용자의 2026-12-01 최신 구현 요청. 이전 `../specs/2026-12-01-local-mock-reels-design.md`의 24초·4장면·실행별 경로 제안보다 최신 요청의 15초·2자막·고정 결과 경로가 우선한다.

## Global Constraints

- Git 루트가 프로젝트와 일치함을 확인한 뒤에만 수정한다. 확인 완료: D:/dev/AI/Sunny-AI-Reels.
- 프로젝트 안에서 직접 작업한다. 별도 작업 복사본, 설치, 다운로드, 외부 API, 개인 자료 사용, Git 커밋은 하지 않는다.
- 표준 라이브러리만 사용하며 H.264/yuv420p, 무음, 30fps로 생성한다.
- 샘플 자막 두 개를 각 7.5초 표시하고, 줄바꿈으로 문구를 바꾸지 않으면서 화면 하단에 배치한다.

## Review Focus

- 기존 출력 보호: 중복 출력은 명확한 오류로 종료하고 원본 바이트를 보존한다.
- 잘못된 경로: 실행 파일과 글꼴 누락은 렌더링 전에 설명한다.
- 검증 데이터: 영상 스트림 누락, 비정상 길이, 해상도·코덱·픽셀 형식 불일치를 거절한다.
- 공백·한글 경로: shell=False와 임시 폴더 내 상대 ASS 경로로 처리한다.
- 출력 범위: 프로젝트 output 밖으로 결과를 기록하지 않는다.

## Task 1: 로컬 렌더러와 CLI

**Files:** Create `app/editor/local_reel.py`, `tests/test_local_reel.py`; Modify `README.md`.

**Interfaces:** `render_reel(output: Path, ffmpeg: str, ffprobe: str | None, font: Path) -> dict` 및 `validate_probe(data: dict) -> dict`. CLI: `python -m app.editor.local_reel --ffmpeg PATH [--ffprobe PATH] [--font PATH] [--output PATH]`.

- [x] 테스트 먼저 작성: 정상 metadata 통과, 길이/크기/코덱/픽셀 형식/스트림 누락·NaN 거절, 누락 실행 파일, 기존 결과 보호, 출력 범위 보호.
- [x] `.venv/Scripts/python.exe -m unittest discover -s tests -v`로 기능 부재에 의한 실패 확인.
- [x] 단색 배경, ASS 하단 자막, Mock 표시, subprocess 타임아웃, ffprobe 검증과 안전한 결과 게시 구현.
- [x] 전체 unittest 통과 확인.
- [x] 실제 CLI로 `output/test_reel.mp4` 렌더링, ffprobe JSON과 전체 디코딩 확인, 양쪽 자막 장면 이미지 추출·육안 확인.
- [x] README의 현재 상태·실행 명령·검증 결과 수정 후 최종 리뷰.

## 진행 기록

- 사전 점검 완료: Python 3.12.13, FFmpeg/ffprobe 9.1, ass 필터, libx264, malgun.ttf.
- 최신 요청이 구현과 실행을 명시적으로 승인하므로 추가 설계 승인 대기 없이 이 범위를 수행한다.
- Task 1: complete — 처음에는 모듈 부재로 실패, 구현 후 unittest 8/8 통과. 실제 출력 70,041바이트, 15초·1080×1920·h264·yuv420p·30fps. 전체 디코딩 성공, 3초·10초 프레임에서 한국어 하단 자막과 Mock 표시 확인.
- Final review: 별도 읽기 전용 리뷰에서 기본 렌더링 경로의 차단 결함 없음.
- Final: minor (deferred): `--font` 파일과 ASS의 글꼴 이름은 별개이므로 다른 글꼴 계열 선택은 현재 지원하지 않는다. 맑은 고딕으로 실제 렌더링을 검증했고 이 제한은 README에 명시했다.
