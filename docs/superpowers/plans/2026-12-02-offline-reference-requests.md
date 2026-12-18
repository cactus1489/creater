# Offline reference request assembly

사용자 명시 요청 범위: 검수된 실제 사진의 ID/역할/순서/SHA256 연결과 장면별 요청 조립만 구현한다. 이미지 생성, API 키 접근, HTTP, 사진 전송, 동의 변경은 없다.

Design: 기존 Mock pipeline/prompt/provider는 보존한다. Base ImageRequest에 선택적 역할 쌍, 유지 특징, 장면 변경 구조, 비율을 추가한다. 새 identity reference resolver는 review 형식의 승인된 실제 사진만 순서대로 해석하며 원본 경로는 내부 메모리에만 둔다. 바이트 payload는 만들지 않는다. 요청 검증은 ID/역할/순서가 세트와 정확히 일치하는지 확인한다. 새 real-person prompt는 얼굴·피부색·기타 외모를 유지하며 명시한 변경만 적용한다. 헤어는 허용 플래그와 명시 변경값이 함께 있어야 변경 지침이 생긴다.

별도 offline_requests CLI: load_script → resolver → 실제 인물 프롬프트 → 장면별 ImageRequest → JSON 미리보기. provider=gemini도 문자열 메타데이터로만 취급한다. select_provider/generate/key/transport를 호출하지 않는다. 출력은 선택적 새 jobs JSON이며 원본 경로/사진 바이트/API key는 저장하지 않는다. 동의는 소유자와 상태를 읽기만 하며 요청 조립은 전송 허가로 해석하지 않는다. 기존 모델/해상도 검증을 재사용한다.

Git 개인정보 검사에서 전체 환경변수를 Python dict로 복사하는 기존 코드를 제거하고 읽기 전용 Git 명령은 OS 환경을 기본 상속한다. 이로써 참조 검증 경로가 API 키 값을 명시적으로 읽지 않는다.

장면 변경값은 별도 입력으로 clothing/background/location/pose/action/hairstyle을 지원한다. 지정하지 않은 외모·의상·배경은 유지하며 action 기본값만 기존 video_description에서 가져온다. request report는 참조 SHA/역할, 유지 항목, 변경값, 모델·규격과 offline/외부실행false를 기록한다. 새 요청 검증기와 보고서는 향후 Provider 연결 지점이며 현재 실제 API 지침으로 전송하지 않는다.

- [x] 기존 코드/테스트/보호 대상 확인, 신규 테스트 RED
- [x] 참조 resolver·실제 인물 프롬프트·오프라인 조립/CLI 구현
- [x] fixture 및 실제 review_v002 요청 조립 검증(이미지 생성 없음)
- [x] 독립 코드 검토·전체 회귀·네트워크/키 접근 차단·SHA 보존·문서 보고

## Verification (2026-12-02)

- Python 3.12.13, -B로 바이트코드 기록 비활성화. 외부 패키지 설치 없음.
- 신규 fixture 테스트 12개 통과 후 미승인 선택 상태 손상 케이스까지 추가 확인했다. 기존 98 + 신규 12 = 전체 110개, 311.056초, OK, skip 없음. SUNNY_TEST_FFMPEG 지정으로 기존 실제 FFmpeg 회귀 포함.
- 전체 suite는 socket.socket/create_connection/getaddrinfo/urllib.request.urlopen 차단 상태에서 OUTER_NETWORK_ATTEMPTS=0. 신규 오프라인 테스트는 API key __getitem__까지 감시하여 키/네트워크 접근 시도 0을 확인했다. 기존 Gemini 경계 테스트는 기존 가짜 인증값을 사용한다.
- 실제 CLI도 동일한 소켓/HTTP/키 조회 및 Mock/Gemini generate 금지 wrapper로 실행했다. 요청 5개, 참조 4개, images_generated=0, network=0, keys=0, generation=0.
- 결과: jobs/offline_reference_check/image_requests.json. scene_changes.json은 명시적으로 테스트용 예시이며 실제 사용자 의상/장소 선택으로 간주하지 않는다. 이미지·MP4 생성 없음.
- 실제 참조: real_01/front, real_03/left_45, real_05/upper_body, real_07/full_body. 세트 순서/승인/역할 및 원본 SHA256 확인.
- 작업 전 assets/jobs/output 94개 SHA256 모두 유지. 새 작업 JSON 2개만 추가. consent_v001, review_v002, 원본 사진·기존 이미지/MP4/연락처 시트 보존.
- 독립 읽기 전용 코드 검토에서 중요한 결함 없음. Provider dispatch/키/transport/이미지 바이트 로딩 없이 오프라인 요청만 조립한다.
