# OnlineExecutionContract

## 범위

이 모듈은 상태와 증거의 **순수 계약 모델**이다. Runner, BrowserPort,
CostLedger, RunStore, 네트워크, 파일 저장소를 호출하지 않는다. 예약·정산·
취소 전이는 해당 사실의 후보 기록을 계산할 뿐 실제 비용 연산을 수행하지 않는다.
`external_submission_allowed`는 모든 상태에서 항상 `False`다.

신규 파일 3개만 추가하며 기존 실행 계층과 생성 차단 정책은 변경하지 않는다.
기존 파일 검증 기준은 아래와 같다. 신규 세 파일과 `__pycache__`를 제외한
app/tests/config/docs 파일의 경로별 SHA-256 사전을 정렬된 compact JSON으로
직렬화한 집합 해시다. 재시작 시에도 이 값을 기준으로 보존 여부를 확인한다.

- 기존 파일 수: 143
- 집합 SHA-256: `3d027901f1b954a1cefc38dbc393e4ee469a85c164e83fa2d7a78c542d986fed`

## 모델과 식별자

- `ExecutionBinding`: 논리 작업·Online job·계획·승인 ID/revision·예약 ID·생성 사양
  해시·제출 시도 ID·예약 금액/통화·승인 최대 금액/통화를 불변으로 연결한다.
- `ExecutionEvent`: 별도 계약 state/revision, 관측한 Ledger revision,
  attempt_consumed, 접수 확인·생성 완료 사실, 원격 request/job ID, 증거 ID,
  실제 비용과 사유를 기록한다. 기존 Ledger나 RunStore revision과 혼용하지 않는다.
- `OnlineExecutionContract`: 하나의 binding과 불변 이벤트 이력이다.
  서로 다른 시도 ID를 같은 작업 이력에 끼워 넣을 수 없다.
- `assert_successor(previous, candidate)`: 같은 binding과 정확한 다음 이력인지
  검사하는 순수 CAS 사전조건이다. **CAS 트랜잭션이나 영속 커밋이 아니다.**

생성 사양 해시는 외부에서 제공하는 SHA-256이다. 모델은 실제 프롬프트나
이미지·음성·모델 설정을 읽거나 해시의 원문을 검증하지 않는다. 향후 실행기는
모델·길이·해상도·출력 수량·입력 증거 등을 포함한 canonical 사양을 정의해야 한다.

금액은 정수 최대 12자리·소수 최대 6자리의 canonical 문자열이다. float,
지수 표기, 음수, 비유한 값은 거부한다. 예약 단계에서 예약 금액과 승인 최대
금액은 **작거나 같음이 아닌 정확한 일치**여야 하며 통화도 같아야 한다.
이 데이터가 실제 사용자 승인이나 유효한 예약이라는 인증은 별도 계층의 책임이다.

## 상태와 허용 전이

아래는 정상 전이다. 모든 상태에서 모순·금지 요청을 발견하면
`manual_review_required`로 보낸다. 해당 상태는 자동 진행을 허용하지 않는다.

| 계약 상태 | 의미 | 정상 다음 상태 |
| --- | --- | --- |
| prepared | 실행 대상과 식별자 준비. 예약·제출 권한 없음 | reserved, cancelled |
| reserved | 예약 증거를 대조한 후보 기록 | submission_intent, cancelled |
| submission_intent | 제출할 의도만 기록. 아직 미소비 | attempt_consumed, cancelled |
| attempt_consumed | 한 번의 시도가 소비된 기록. 실제 전송 증명 아님 | submitted_unknown, submitted_confirmed, cost_unknown |
| submitted_unknown | 접수 결과 불명확. 신규 제출 불가 | submitted_confirmed, cost_unknown |
| submitted_confirmed | 원격 request/job ID와 접수 증거 확보 | completed, cost_unknown, settled |
| completed | 별도 완료 증거 확보. 과금 확정과 독립 | cost_unknown, settled |
| cost_unknown | 비용 불명확. 소비·기존 접수/완료 사실 보존 | submitted_confirmed, completed, settled |
| settled | 정산 증거와 실제 비용 확보. 생성 완료를 뜻하지 않음 | 아직 미확인인 submitted_confirmed 또는 completed |
| cancelled | 시도 미소비 상태에서만 취소 기록 | 없음 |
| manual_review_required | 모순 또는 안전하게 복구할 수 없는 상태 | 없음 |

조건부 전이도 검사한다.

- submitted_confirmed는 원격 ID 두 개와 증거가 필요하며, 이미 확인된 접수를
  다시 확인된 상태로 돌려 이력 순환을 만들 수 없다.
- completed는 앞선 접수 확인 사실과 새로운 완료 증거 입력이 필요하다.
- settled는 정산 증거 ID와 0 이상 실제 비용이 필요하다. 외부 정산은 호출하지 않는다.
- 생성 완료와 비용 확정은 독립 사실이다. 과금이 먼저 확정돼도 재제출은 불가하고,
  나중에 완료 증거만 추가할 수 있다. 이미 알려진 실제 비용을 다시 unknown으로
  지우거나 다른 금액으로 바꾸지 않는다. 실제 초과 비용도 숨기지 않는다.
- cost_unknown에서 completed/settled로 가더라도 이미 확보한 접수/완료 사실을
  다시 검사한다. 생성 상태와 비용 상태를 서로의 증거로 사용하지 않는다.
- 취소는 실제 환불이 아니다. 소비 후에는 cancelled로 갈 수 없다.

`attempt_consumed=True`, 접수 확인, 생성 완료, 원격 ID, 확정 비용은 되돌리지
않는다. 불명확한 소비는 `None`이며 재제출이나 취소로 바뀌지 않는다.
증거 ID는 참조 데이터일 뿐 증거의 진위를 검증하지 않는다.
복원한 이력에서도 최초 소비는 attempt_consumed, 최초 접수 확인은
submitted_confirmed, 최초 완료 확인은 completed 전이에서만 허용한다.

## 제출 시도 소비

```python
from app.flow.online_execution_contract import ExecutionBinding, OnlineExecutionContract

binding = ExecutionBinding(
    logical_job_id='logical_job', online_job_id='online_job',
    plan_id='online_plan_' + 'a'*64, approval_id='approval', approval_revision=1,
    cost_reservation_id='reservation', generation_spec_hash='b'*64,
    submission_attempt_id='attempt', reservation_amount='6', approved_max_cost='6',
    reservation_currency='TEST_CREDIT', approved_currency='TEST_CREDIT')
record = OnlineExecutionContract.prepare(binding, ledger_revision=1)
record = record.transition('reserved', expected_revision=1, scope=binding)
record = record.transition('submission_intent', expected_revision=2, scope=binding)
candidate = record.consume_attempt(expected_revision=3, scope=binding,
                                   submission_attempt_id='attempt')
assert candidate.attempt_consumed is True
assert candidate.external_submission_allowed is False
```

이 예제는 메모리의 **커밋 후보**만 계산한다. 실제 제출 함수는 없다.
준비·예약·의도·소비 어느 단계도 외부 권한이 아니다.
`permitted_actions`의 inspect_remote도 조회 가능성에 대한 선언이며 실제
네트워크 허가나 원격 조회 구현이 아니다.

소비 시 계약 revision, 고정된 시도 ID, 승인 ID/revision, 생성 사양 및 비용
연결이 일치해야 한다. 변경이 있으면 기존 binding을 바꾸지 않고 수동 검토한다.
새 시도 ID로 바꾸어 같은 작업을 다시 소비하는 전이도 거부한다.

## 재시작과 영속성의 경계

`to_json()`은 이름공간·schema_version·binding·전체 이력과 무결성 해시를
직렬화한다. `from_json()`은 타입·필드·버전·해시·전이·불변 사실을 검사하고
항상 `recovery_required=True`로 복원한다. 알려지지 않은 필드/버전과 손상은
거부한다. 해시는 인증/서명·현재성·백업 롤백 방어가 아니다.

`recover()`의 기본 동작:

- 이미 소비된 기록: 소비 사실을 유지한다. 새 소비는 금지하며 증거·조회 계약만 계속 가능하다.
- 복원된 미소비 비종료 기록: 최신 스냅샷인지 증명할 Store가 없으므로
  소비 여부를 불명확으로 보고 manual_review_required로 보낸다. 자동 재개하지 않는다.
- 이미 취소/수동 검토인 기록: 종료 제약을 유지한다.

이미 소비된 기록의 오래된 **미소비 백업**만 읽으면 이 모델은 소비 사실을
알 수 없다. 따라서 이를 실행 가능한 새 시도로 복원하지 않는다. 순수 모델은
동일한 이전 객체로부터 두 개의 소비 후보를 계산할 수 있으며 이를 숨기지 않는다.
테스트도 두 번째 후보를 현재 레코드에 대한 successor로 커밋할 수 없는지 검사한다.

향후 영속 Store가 반드시 제공해야 할 보장:

1. 논리 작업 ID·Online job ID에 대한 유일성 및 binding/시도 ID 불변성.
2. 최신 authoritative 레코드 조회, revision 검사, 미소비→소비 변경을 하나의
   프로세스 간 원자적 트랜잭션으로 커밋. stale Python 객체끼리의 검사로 대체 금지.
3. 소비 기록 영속화 이후에만 별도 Executor가 단일 제출 여부를 결정.
4. 커밋 응답 유실·미확인 상태에서는 새로운 시도/자동 재제출 금지.
5. 백업 롤백·손상·소비 여부 불명확 시 거부 및 수동 검토.

이 단계에는 Store·프로세스 간 원자 소비·실제 재시작 안전 실행을 구현하지 않는다.
검증한 재시작 계약은 JSON 재구성과 보수적인 차단이며, 실제 디스크 장애나
여러 프로세스에 걸친 exactly-once 실행을 검증했다고 주장하지 않는다.

## 기존 모델과의 관계

동일한 이름의 상태도 별도 이름공간이다. 기존 OnlineRunStore의 prepared/1,
submitted_unknown/2와 직접 매핑하거나 같은 revision으로 비교하면 안 된다.
계약 reserved, submission_intent, attempt_consumed는 기존 RunStore에 없는 상태다.
CostLedger의 비용 상태 및 OnlineCostCoordinator의 local_simulation 체크포인트와도
별개다. 현재 모듈은 이 계층들을 import하거나 호출하지 않는다.

기존 generation 차단은 유지한다. 실제 연결 전에 최신 승인/권한 검증,
승인 비용의 신뢰 근거, 영속적인 유일성·CAS, 요청/영수증 인증,
브라우저·통신 경계 및 기존 상태 모델과의 명시적 매핑을 별도로 구현해야 한다.

## 테스트

```powershell
& '.\.venv\Scripts\python.exe' -B -m unittest discover -s tests -p test_online_execution_contract.py -v
& '.\.venv\Scripts\python.exe' -B -m unittest discover -s tests -q
```

순수 모델 전이, 중복 소비/다른 ID, 승인·사양·비용 변경, 원격 증거 모순,
직렬화·복원 및 stale 후보의 CAS 사전조건을 검증한다. 실제 Store 호출,
예약·정산·브라우저·네트워크·사용자 자료 접근은 수행하지 않는다.


## Full regression verification

```json
{
  "started_at_utc": "2026-12-11T01:52:04.954718+00:00",
  "duration_seconds": 906.922,
  "command": "python -B -m unittest discover -s tests -q",
  "exit_code": 0,
  "tests_run": 873,
  "skipped": 18,
  "failures": 0,
  "errors": 0,
  "failed_tests": [],
  "existing_files_count": 143,
  "existing_file_set_sha256": "3d027901f1b954a1cefc38dbc393e4ee469a85c164e83fa2d7a78c542d986fed",
  "passed": 855
}
```
