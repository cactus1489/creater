# Scene Media Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** 기존 5장면 script JSON에 image_path 또는 video_path를 추가해 실제 로컬 파일을 배경으로 렌더링한다.

**Architecture:** 새 `app/editor/scene_media.py`에서 경로 확인·누락 안내·원본 참조 기록·장면 정규화를 담당한다. 기존 script_reel의 자막·검증·게시 코드는 재사용하고, 미디어 장면들을 중앙 크롭·30fps로 정규화한 뒤 연결하여 기존 ASS를 합성한다.

**Tech Stack:** Python 3.12 표준 라이브러리, 기존 FFmpeg/ffprobe. 패키지 설치 없음.

**Spec:** 이번 사용자 요청: image_path/video_path, 종횡비 유지 중앙 크롭, 이미지 정지 유지, 영상 길이 맞춤, 명확한 누락 안내, 기존 자막·32개 테스트·MP4/JSON 보존, README 사용법.

## Global Constraints

- image_path/video_path는 장면의 선택적 필드이며 동시에 지정하지 않는다. 기존 planner와 schema_version 1은 그대로 둔다.
- 상대 경로는 입력 JSON의 부모 폴더 기준이다. 절대 경로도 프로젝트 내부 로컬 파일만 허용한다. URL·프로젝트 밖·지원하지 않는 확장자는 거절한다.
- 미디어가 없으면 기본 중단하고 모든 누락 장면·경로를 안내한다. 명시적 --allow-color-fallback에서만 경고 후 기존 배경 모드와 호환한다.
- 원본 이미지/영상은 읽기만 하며 복사하지 않는다. 작업 폴더에는 절대 참조 경로·SHA256·원본 JSON 위치를 기록한다.
- 이미지는 장면 시간 동안 유지한다. 영상은 시작부터 사용하며 짧으면 반복, 길면 자른다. 오디오를 제거하고 1080×1920·30fps·h264/yuv420p로 맞춘다.
- 외부 API·설치·합성 얼굴/음성·기존 파일 덮어쓰기 없음.

## Review Focus

- 누락 파일과 잘못된 경로를 구분하고 모든 누락을 모아 출력한다.
- 공백·한글 경로는 subprocess 인자 목록으로 전달한다.
- 원본 파일을 작업 폴더에 복사하지 않으며 변경 없이 SHA256을 유지한다.
- 영상 길이가 짧아도 마지막 장면이 일찍 끝나지 않아야 한다.
- 기존 무미디어 JSON은 자동 배경 대체 없이 안내하고, 명시 옵션으로 이전 렌더링이 가능해야 한다.

## Task 1: 미디어 경계와 렌더링 연결

**Files:** Create `app/editor/scene_media.py`, `tests/test_scene_media.py`; Modify `app/editor/script_reel.py`, `README.md`. 기존 planner/local_reel/기존 테스트 수정 없음.

**Interfaces:** `resolve_scene_media(plan: dict, script: Path, allow_color_fallback: bool = False) -> list[dict]`; `render_media_segments(media: list[dict], ffmpeg: Path, scratch: Path) -> Path`.

- [x] 미디어 경로·누락·경고·경계 검증 테스트 작성 후 RED 확인.
- [x] 미디어 정규화·합성·manifest 구현, 기존 32개 포함 전체 테스트 GREEN.
- [x] 이미지 1장 재사용·서로 다른 3장 전환·짧은 영상 반복의 실제 로컬 렌더링 및 자막 확인.
- [x] 원본과 기존 MP4/JSON SHA256 보존 확인, README와 최종 리뷰 기록.

## 진행 기록

- 사전 점검: 기존 원본은 assets/face/original/ 사진들. 테스트 이미지 선택을 사용자에게 질문하고 구현은 독립적으로 진행한다.
- 보존 기준: test_reel.mp4 BF95C2D1E82C10308BECC1DBEF9B10D3BEBDF8A9D43DF28604306ED0E46426AD; 이전 reel.mp4 8089995C9F3529400E7DB27C98B271F1F06B9BAF435F09399AE118E39C3762D2; jobs/latest/script.json 9BD694895588779BDA7C3803026400923FB32D93F6C12FC4179C406C9A4ADFB9.
- 선택 질문에 응답이 없어 개인정보 없는 테스트 패턴으로 진행한다고 알리고 검증했다. 개인 사진은 사용하지 않았다.
- Task 1: complete — 최초 모듈 부재 RED 후 기존 32 + 신규 경로 8 + 실제 FFmpeg 회귀 2 = 42/42 GREEN.
- 읽기 전용 리뷰의 긴 오디오/짧은 영상 반복 지적을 실제 실패로 재현하고, 무음 파생 클립 정규화 후 반복으로 수정했다. 해당 회귀 테스트 RED→GREEN. %02d 파일명은 현재 FFmpeg에서 원래 정상 처리돼 코드 변경 없이 회귀 테스트로 유지했다.
- 최초 3이미지 통합 검사의 픽셀이 공통 흰색 안내선에 놓여 전환 검사가 실패했다. 검사 위치를 수정하고 새 media_verified 작업공간에서 3개 시나리오 모두 통과했다. 초기 파일은 덮어쓰거나 삭제하지 않았다.
- 2026-12-02 통합 검증: output/media_verified-single-image, media_verified-three-images, media_verified-video-mixed의 reel.mp4 모두 24초·1080×1920·30fps·h264·yuv420p, 전체 디코딩 성공. 장면별 중앙 크롭·이미지/영상과 한글 자막 동시 표시를 이미지로 확인했다.
- 누락 미디어 CLI가 5장면 경로를 모두 출력하고 작업 폴더 없이 중단함을 확인했다. --allow-color-fallback 호환 렌더링은 output/media-color-compat에서 실제 성공했다.
