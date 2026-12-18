# Reference selection and review preparation

이번 명시적 구현 요청 범위만 수행한다. 설치·네트워크·이미지 생성·동의 수정은 없다. 실제 사진의 구도/검수/승인은 AI가 추론하지 않는다.

Design: 기존 SubjectStore의 불변 catalog와 역할·선택 검증을 유지하고 review 모듈을 추가한다. JPEG/PNG 헤더에서 저장 해상도와 용량을 읽고 SHA256을 확인하여 실제 8장과 AI 2장을 별도 목록으로 조회한다. 목록은 ID/메타데이터만 표시하고 EXIF/경로를 로그로 출력하지 않는다. 지원하지 않거나 손상된 헤더는 미확인으로 표시한다.

새 세트는 기존 schema_version=1에 review_schema_version=1, version, parent_reference_set_id, reviews를 추가한다. 리뷰는 unreviewed/approved/excluded. 사용자 명시 확인 플래그가 있는 리뷰 변경만 허용한다. 승인 상태와 역할을 가진 실제 사진만 ordered selected_image_ids에 들어갈 수 있다. 기존 세트는 그대로 두고 새로운 ID로 버전을 저장한다. 목록 조회는 읽기 전용이며 초기 legacy 세트는 전부 미검수로 표시한다. AI는 별도 제외 분류로 표시하고 참조 역할/검수 승인/선택을 거절한다. 분류 변경 인터페이스는 제공하지 않는다.

CLI: list-images, show-set, save-set --base-set --new-set [--role image=front] [--review image=approved --user-confirmed] [--select image repeated]. --clear-selection으로 빈 선택을 명시한다. save-set은 미지정 리뷰와 역할을 상속하며 승인 철회 시 선택에서 제외한다. 일괄 명령으로 역할·리뷰·순서를 한 번에 저장한다. 리뷰 승인은 외부 전송 동의와 무관하다.

- [x] 새 테스트 RED
- [x] metadata/review schema/store/CLI 최소 구현
- [x] 실제 조회 CLI·빈 검수 준비 버전 생성·기존 파일 해시 보호 확인
- [x] 87개 회귀 포함 전체 네트워크 차단 테스트·코드 검토·문서 기록

## 검증 기록 (2026-12-02)

- 신규 11개 + 기존 87개 = 전체 98개 테스트 통과, 112.825초, skip 없음. 기존 FFmpeg 회귀 포함. socket/socket.create_connection/getaddrinfo 금지 상태에서 OUTER_NETWORK_ATTEMPTS=0, 신규 각 테스트 자체 네트워크 시도 0.
- 실제 CLI list-images에서 8개 JPEG 실제 사진과 2개 PNG AI 이미지의 해상도/용량/SHA256 확인. 내용·구도·인물 여부는 추론하지 않았다.
- review_v001 신규 생성·show-set 재조회: 부모 identity_v001, version 1, 실제 8개 모두 unreviewed, roles null, selected_image_ids 빈 목록. AI는 이 세트에 들어가지 않는다.
- 작업 전 assets/jobs/output 91개 SHA256 전부 유지. 새로운 비공개 review_v001.json 1개만 추가. 실제 동의 approved=false, scopes 빈 목록, approved_at=null 그대로. Git 미추적/ignore 확인.
- 읽기 전용 독립 검토에서 중요한 결함 없음. 목록 조회의 종료 코드만으로 무결성을 판단하지 말고 integrity_valid 또는 기존 verify 명령을 사용한다.
