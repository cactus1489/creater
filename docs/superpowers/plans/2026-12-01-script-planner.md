# Reel Script Planner Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** 주제와 20~30초 길이를 받아 한국어 Mock 대본·5장면·캡션·해시태그를 `jobs/latest/script.json`에 저장한다.

**Architecture:** `app/script_writer/providers.py`의 Protocol 및 대본 자료형을 `mock_provider.py`가 구현한다. `app/planner/reel_plan.py`는 주제 검증, 장면 시간 구성, JSON 검증·저장, CLI를 담당한다. 실제 영상 코드와 기존 MP4는 수정하거나 실행하지 않는다.

**Tech Stack:** Python 3.12 표준 라이브러리, dataclasses, typing.Protocol, argparse, json, unittest. 추가 의존성 없음.

**Spec:** 사용자의 이번 단계 요청: 첫 3초 후킹 → 공감 → 정보 → 실천 → 짧은 CTA, @in_._._sunny, 친근한 직장인 일상, 템플릿 Mock 및 향후 교체 가능한 Provider 경계.

## Global Constraints

- 작업 위치 D:/dev/AI/Sunny-AI-Reels. 유료/무료 외부 API·네트워크 호출 및 패키지 설치 없음.
- 기존 영상 모듈, 기존 8개 테스트, 기존 MP4 변경 없음. 저장 경로는 프로젝트 jobs/ 내부 JSON으로 제한.
- 길이는 기본 24초, 정수 20~30초. 5장면 중 첫 장면은 정확히 0~3초, 전체 장면은 공백·겹침 없이 이어진다.
- 제목, hook, full_script, scenes, caption, hashtags, provider/mode, schema_version, video_settings를 명시한다.
- duration은 계획한 시간이며 실제 발화 시간 측정값이 아니다. 실제 영상 연결은 후속 단계다.

## Review Focus

- 빈 주제·제어 문자·너무 긴 주제는 명확히 거절. 주제 1~40자, 줄바꿈/공백 정규화.
- 모든 길이 20~30에서 양의 장면 시간과 총합 유지.
- 잘못된 Provider 대본과 손상된 장면 데이터는 저장 전에 거절.
- jobs/ 외부 경로·기존 파일 보호, UTF-8 한글 저장과 재읽기.
- 템플릿 선택은 제한된 키워드 기준이며 일반 주제는 일반 습관 대본으로 처리. Mock임을 표시.

## Task 1: Provider 및 기획·저장 CLI

**Files:** Create `app/script_writer/providers.py`, `app/script_writer/mock_provider.py`, `app/planner/reel_plan.py`, `tests/test_reel_plan.py`; Modify `README.md`.

**Interfaces:** `ScriptProvider.generate(topic: str) -> ScriptDraft`; `create_plan(topic: str, duration: int = 24, provider: ScriptProvider | None = None) -> dict`; `validate_plan(plan: dict) -> None`; `save_plan(plan: dict, output: Path | None = None) -> Path`.

- [x] 작성한 테스트에서 신규 모듈 부재로 실패 확인.
- [x] Provider와 5장면 JSON 생성 구현, 기존 8개 포함 전체 테스트 통과.
- [x] CLI `python -m app.planner.reel_plan --topic '아침 챙겨 먹기' --duration 24` 실행 및 저장 JSON 재확인.
- [x] 기존 MP4·영상 코드·기존 테스트의 SHA256 보존 확인, 문서 갱신 및 최종 검토.

## 진행 기록

- 사용자가 기능 구현과 테스트를 명시적으로 요청했다. 이 범위 내에서 직접 구현하며 설치·영상 생성·Git 커밋은 하지 않는다.
- 사전 SHA256: MP4 BF95C2D1E82C10308BECC1DBEF9B10D3BEBDF8A9D43DF28604306ED0E46426AD; 영상 코드 7F260821993559E62684D588BDAE2DF9878D9276D5AAA7E7D9975588662AE6D9; 기존 테스트 02916C2435446A8B1BBFB0B0D62EE0251F2398D55FECE3935FD29F2E63301A47.
- Task 1: complete — 모듈 부재로 RED 확인 후 구현. 최종 전체 unittest 22/22 통과(기존 8 + 신규 14). jobs/latest/script.json에 24초·5장면·첫 3초 후킹의 UTF-8 JSON 저장 확인.
- Final review: 물 주제의 한국어 조사 처리와 일반 템플릿의 주제 반영 지적을 수용했다. 두 회귀 테스트에서 실패를 확인한 뒤 정규식 및 일반 실천 대사·영상 설명을 수정했다. 전체 suite 22/22 GREEN.
- 기존 영상 모듈과 MP4, 기존 테스트의 SHA256이 사전 기록과 동일함을 확인했다. 외부 API·FFmpeg 실행·추가 설치·Git 커밋 없음.
