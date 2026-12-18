# Read-only Flow status CLI

Scope: 기존 ledger 구조와 engine 동작을 변경하지 않고 status 조회만 추가한다. ledger.read/file_lock 대신 기존 JSON 하나를 읽고 기존 StateStore._jobs로 검증한다. 누락된 ledger를 빈 목록으로 간주하지 않는다. 출력 파일·잠금·폴더를 생성하지 않는다.

CLI: python -m app.flow status [--job-id ID | --all] [--json] [--ledger jobs/.../flow_state.json] [--page N] [--page-size N]. 기본 ledger는 기존 jobs/flow_local_demo/state/flow_state.json이며 경로를 표시한다. 기본값/--all은 전체 작업 대상이고 표는 페이지 단위, 상태 요약은 대상 전체 기준이다. 원자 교체 전후 중 하나의 JSON 스냅샷을 읽는다.

표시: ID/state/생성 설정 기준 목적/fake 서비스/제출 시각/최종 상태 변경 시각/시도/다운로드/비용. 실제 서비스와 승인 목적은 ledger에 없으므로 승인 정보로 오인시키지 않는다. 가짜 실행을 명시한다. 단위는 FLOW_CREDIT 그대로이며 환산·외부 단가 조회는 없다. 단가 snapshot 근거 미확인이면 예상액은 null/미확인, 기록 금액은 별도 보존한다. 소비 미기록은 null, 예약 자체가 없으면 0. submitted_unknown은 별도 목록/경고로 표시한다.

- [x] 기존 스키마 확인 및 신규 테스트 RED
- [x] read_snapshot, status, __main__ 추가
- [x] SHA/무생성/누락/손상/미확인 비용/페이지/JSON 검증
- [x] 코드 검토, 기존 141개 포함 전체 테스트, 문서 보고

검증 (2026-12-02): 신규 `test_flow_status.py` 15개 통과(6.217초). 기존 141개를 포함한 전체 156개 통과(350.582초, skip 없음). 전체 실행에 socket/socket.create_connection/getaddrinfo/urllib.request.urlopen 차단을 적용했으며 바깥 감시기의 네트워크 시도 0회. 기존 JSON 53개 SHA256 모두 동일하고 새 JSON 없음. 테스트에서 조회 전후 ledger SHA256·mtime 및 파일 목록 동일, 잠금 생성 없음과 writer lock 보유 중 조회를 검증했다. 기존 데모의 표 조회와 특정 작업 JSON CLI 실행도 확인했다. 읽기 전용 코드 검토에서 중요 결함은 발견되지 않았다.

실행: `& '.venv/Scripts/python.exe' -B -m unittest discover -s tests -p test_flow_status.py -v`. 전체 검증은 `unittest.defaultTestLoader.discover('tests')`를 `unittest.TextTestRunner(verbosity=2)`로 실행하고 위 네트워크 함수를 mock으로 차단했다. 기존 FFmpeg 검사를 위해 설치된 FFmpeg 경로를 `SUNNY_TEST_FFMPEG` 환경변수에 지정했으며 패키지 설치는 하지 않았다.
