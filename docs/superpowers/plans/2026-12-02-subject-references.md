# Subject Reference Management Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** 실제 사진 8장과 AI 이미지 2장을 명시적으로 분류하고 원본 SHA256, 프로필·역할 미지정 참조 세트·미승인 동의를 로컬에서 관리한다.

**Architecture:** 새 app/identity 패키지의 store/authorization/cli를 사용한다. 비공개 데이터는 Git 제외된 assets/subjects/ 아래에 저장한다. 원본 경로·해시는 catalog에만 보관하고 일반 출력에는 인물 ID·개수·상태 코드만 표시한다. 기존 ImageRequest에는 선택적 식별자 3개와 작업별 헤어 변경 플래그를 추가한다.

**Tech Stack:** Python 3.12 표준 라이브러리, 기존 Git(읽기 전용). 설치·네트워크·실제 Provider 없음.

**Spec:** 이번 사용자의 인물 프로필/실사진 분류/동의 관리/파이프라인 연결 요청. 기존 56개 테스트와 기존 파일을 보호한다.

## Global Constraints

- 분류는 사용자 확인 manifest만 사용한다. 파일명으로 새 사진의 종류나 참조 역할을 추론하지 않는다. 미분류 파일·SHA 불일치는 등록을 거절한다.
- real_photo만 얼굴 정체성 후보. ai_generated는 catalog의 별도 분류로 보존하며 참조 선택·역할 지정에서 거절한다.
- 원본을 이동·복사·수정·삭제하거나 파일 속성을 바꾸지 않는다. 읽기 및 SHA256 검증만 수행한다.
- profile.json, catalog.json, reference_sets/<id>.json, consents/<id>.json은 불변 기록이다. 역할 변경은 새 세트 ID, 동의 철회는 별도 revocations/<id>.json을 만든다.
- 기본 동의는 approved=false, allowed_services=[], allowed_purposes=[], approved_at=null, revoked=false. 서비스·목적·승인 시각·철회를 매번 검사하며 동의 부재는 PermissionError로 차단한다.
- 승인된 동의 기록이 있어도 이번 단계는 외부 Provider 실행을 항상 차단한다. 승인 기능 테스트는 비개인 임시 fixture에서만 수행한다.
- 역할은 미지정, 선택 목록은 비어 있게 등록한다. 헤어 변경은 작업마다 명시한 bool 값만 반영하며 기본 false다.
- 프로필/사진/동의 JSON과 jobs 출력은 Git 제외 및 미추적을 확인한다. 키·사진 바이트·원본 파일명·특징 값을 일반 CLI 로그에 출력하지 않는다.
- identity 옵션을 사용하지 않는 기존 Mock 실행의 context hash와 출력 형식은 유지한다.

## Review Focus

- AI 이미지를 참조 세트에 넣거나 역할을 지정할 수 없어야 한다.
- 원본 변경, 미분류 파일, Git 추적 상태, 경로 이탈은 사용 전에 차단한다.
- 미승인·범위 불일치·다른 인물 동의·철회·잘못된 시각은 전송 허용으로 해석하지 않는다.
- 재실행에서 동의 철회 및 원본 무결성을 다시 검사한다.
- Mock은 식별자만 받으며 실제 사진이나 프로필 내용을 Provider에 전달하지 않는다.

## Task 1

**Files:** Create app/identity/{__init__,store,authorization,cli}.py, tests/test_identity.py, assets/subjects/sunny/import_manifest.json 및 비공개 등록 데이터. Modify app/image_generator/base.py, pipeline.py, README.md.

- [x] 테스트 먼저 작성하고 미구현 RED 확인.
- [x] 저장소·참조 역할·동의 검사·ImageRequest/Mock 연결 구현 후 전체 GREEN.
- [x] 실제 10장 등록 및 8실사진 후보/2AI 제외/역할 미지정/미승인 동의 확인.
- [x] 기존 파일 SHA256·Git 제외·기존 Mock 호환성 검증 및 문서 갱신.

## 진행 기록

- 서버 재시작 후 새 구현 파일이 아직 없음을 확인했다. 원본 파일은 변경하지 않았다.
- 2026-12-02: Python 3.12.13, SUNNY_TEST_FFMPEG 지정 후 unittest 전체 73개(기존 56 + 신규 17) 통과, skip 없음. 신규 테스트는 비개인 임시 fixture만 사용했다.
- 실제 등록 결과: sunny / identity_v001 / consent_v001. 실제 8장 후보, AI 2장 제외, 역할 전부 null, 선택 0장, 동의 미승인. 10장 SHA256 검증 성공.
- 읽기 전용 코드 검토 후 잘못된 참조 JSON 타입을 안전한 ValueError로 정규화했다. 회귀 테스트 RED 확인 후 수정하여 GREEN 확인했다.
- 기존 assets/jobs/output의 85개 파일 SHA256은 모두 유지됐다. 새 파일은 assets/subjects/sunny의 비공개 JSON 5개이며 Git 추적되지 않고 /assets/ 규칙으로 제외된다.
- 실제 등록 ID로 Mock CLI dry-run 성공. 식별자 전달·결과 JSON의 기존 렌더러 경계 검증은 신규 파이프라인 테스트에서도 통과했다. 외부 API/설치/개인 자료 전송/실제 인물 합성 없음.
