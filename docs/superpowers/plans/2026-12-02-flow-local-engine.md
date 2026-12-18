# Flow local engine implementation plan

Scope: 사용자 명시 요청의 로컬 엔진만 구현한다. 실제 브라우저/계정/API/개인 사진·음성 파일을 접근하지 않는다. 동의·참조 세트·기존 모듈/테스트는 수정하지 않는다. 표준 라이브러리만 사용한다.

Reuse: 기존 ImageRequest와 identifier, JOBS_ROOT를 재사용한다. Flow 입력은 이미 검증된 요청의 해시/규격 메타데이터만 받는다. SubjectStore/authorize_transfer를 호출하면 실제 사진을 해시 확인하므로 이번 엔진에서는 호출하지 않는다. 향후 실서비스 연결 전 해당 검사를 별도로 연계해야 한다.

Architecture: models/policy/state_store/adapter/fake_adapter와 실행 흐름을 담당하는 engine을 추가한다. jobs 아래 JSON ledger 하나에 작업 상태와 비용 예약을 함께 저장한다. 파일 잠금은 OS 잠금으로 프로세스 종료 시 해제되며 JSON은 임시 파일 fsync 후 os.replace한다. 작업별 잠금으로 동시 실행을 막고 전역 ledger 잠금 안에서 중복/일일 한도/예산을 검사·예약한다.

Input fingerprint는 날짜·job_id·scene_id를 제외한 프롬프트/순서 있는 참조 해시/모델/출력 설정/프로젝트로 만든다. 같은 입력은 날짜를 바꿔도 중복 등록을 거절한다. 신규 시도마다 operation_key를 부여하고 제출 전 submitted 상태와 예약을 저장한다. submitted/generating/submitted_unknown 복구는 조회만 하며 자동 재생성하지 않는다. 다운로드 실패는 completed 상태와 asset ID를 유지해 다운로드만 재시도한다.

Policy: 참조 검수, 업로드 동의, 생성 승인을 별도 조건으로 검사한다. 가짜 승인 snapshot은 synthetic_only 범위/입력 fingerprint에 묶이며 실제 사용자 동의와 무관하다. 실제 자료와 FakeFlowAdapter가 아닌 어댑터는 무조건 차단한다. 실제 Flow 업로드나 생성 허용 스위치는 없다. 가격은 명시한 양수 단가·규격·단위가 있는 경우만 인정한다. KRW/USD 환산은 구현하지 않으며 미지원 단위는 차단한다. 단위는 Flow credit의 가짜 시뮬레이션. 미확인/실패 시 예약은 자동 환불하지 않아 예산을 보수적으로 유지한다.

Fake adapter는 별도 로컬 JSON backend에 operation별 가짜 영수증/상태를 보존한다. 결과 다운로드는 이미지/영상이 아닌 fake_artifact.json 메타데이터만 만든다. 정상·지연·로그인 만료·생성 실패·다운로드 실패·제출 응답 불명·중복 operation을 재현한다. 런타임 실행기는 FakeFlowAdapter의 정확한 타입만 허용한다.

- [x] 신규 테스트 RED
- [x] 모델·정책·원자 저장·가짜 어댑터·엔진 구현
- [x] 가짜 정상/복구 CLI 및 독립 검토
- [x] 신규/기존 전체 테스트·네트워크 차단·JSON 보호·문서 보고

## 검증 기록 (2026-12-02)

- 신규 31개 + 기존 110개 = 전체 141개, 282.713초, OK, skip 없음. Python 3.12.13 -B, 기존 FFmpeg 회귀 포함. socket.socket/create_connection/getaddrinfo/urllib.request.urlopen 금지 상태에서 OUTER_NETWORK_ATTEMPTS=0.
- 독립 코드 검토에서 발견한 needs_login의 진행 슬롯 해제와 다운로드 부분 JSON 문제를 각각 실패 테스트로 재현한 뒤 수정했다. 재검토에서 두 문제 해결 및 추가 중요 결함 없음 확인.
- 승인·가격 타입 및 예약 없는 submitted 상태도 RED 후 강화. 병렬 예약 예산, 입력 날짜로 회계 날짜 우회 차단, 실제 자식 프로세스 os._exit 후 OS 잠금 해제 테스트 통과.
- 실제 Flow가 아닌 로컬 CLI 실행: flow_local_demo 정상 downloaded, flow_recovery_demo completed/DOWNLOAD_FAILED 뒤 재개 downloaded. 가짜 생성 시도 1회 유지. JSON metadata artifact만 생성했다.
- 기존 metadata JSON 47개 SHA256 유지, 동의/참조 세트 변경 없음. 실제 사진·음성 파일은 해시 점검 대상으로도 열지 않았다. 기존 app/identity/image_generator/editor/planner와 기존 테스트 파일 수정 없음.
- 새 jobs 데모 JSON 6개와 잠금 파일만 추가, Git 제외 확인. 패키지 설치·브라우저·Google 로그인/API·실제 생성·크레딧 소비·결제 변경 없음.
