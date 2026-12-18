# 독립 Cost Ledger

## 범위와 구현 계획

신규 `app/flow/cost_ledger.py`와 `tests/test_cost_ledger.py`만으로 로컬 비용
예약·정산을 구현한다. 기존 Fake 비용 모델, JOBS_ROOT, Online 승인/Preflight,
Runner, Runtime, Pipeline, Sandbox 설정은 변경하지 않는다.

기존 공통 `file_lock(path, root=명시적 경로)`만 재사용한다. 다른 저장소의
원장이나 잠금 파일은 사용하지 않는다. 테스트 선행 → 원장 구현 → 신규
동시성/실패 테스트 → 전체 회귀 테스트 → 기존 파일 해시 비교 순서로 검증한다.

이 원장은 가격표·결제·승인 발급·원격 제출 기능이 아니다. 실제 서비스 가격과
과금 정책을 확인하지 않았고 실제 생성 차단도 해제하지 않는다. 이후 온라인
실행기는 승인 검증과 별도로 예약 및 제출 의도 저장을 연결해야 한다.

## 저장 경계와 예산

- 호출자가 기존의 신뢰하는 절대 로컬 디렉터리를 제공한다. 자동 기본 경로가 없다.
- UNC, 네트워크 드라이브, 상대 경로, 심볼릭 링크, reparse point 및 원장/잠금
  파일의 하드링크를 거부한다. 운영체제 수준의 디렉터리 접근 통제도 필요하다.
- 한 디렉터리는 한 통화와 **누적 총한도**를 소유한다. 날짜별 자동 초기화,
  환율 변환, 월별 예산, 여러 원장 간 총한도 조정은 구현하지 않는다.
- 통화는 `USD`, `KRW`, `FLOW_CREDIT` 같은 명시적 단위명이다. 이름의 유효성은
  실제 서비스가 그 단위로 과금한다는 증거가 아니다.
- 금액은 최대 정수 12자리·소수 6자리의 문자열이다. float, Decimal 객체,
  지수 표기, 음수, 비유한 값을 받지 않는다. 계산은 호출자 설정과 분리한
  40자리 정밀도의 Decimal 문맥에서 수행한다.
- `reserve()`의 `max_cost`는 호출자가 제공한 작업 한도다. 실제 승인이나
  가격의 진위를 원장이 확인하지 않는다. 향후 승인된 한도와 연결해야 한다.

## 주요 인터페이스

```python
from pathlib import Path
from app.flow.cost_ledger import CostLedger

# 사전에 준비한 전용 로컬 디렉터리. 최초 생성에서만 create=True.
ledger = CostLedger(Path('D:/dev/AI/Sunny-AI-Reels/jobs/online_cost_ledger'),
                    currency='TEST_CREDIT', total_limit='10', create=True)
reserved = ledger.reserve('job_001', amount='6', max_cost='6', reason='generation_budget')
intent = ledger.mark_submitted('job_001', expected_revision=reserved.revision,
                               reason='before_single_dispatch')
# 여기까지는 외부 동작이 없다. 이 예제도 실제 생성 함수를 호출하지 않는다.
settled = ledger.settle('job_001', actual_cost='4', evidence_id='billing_receipt_001',
                        expected_revision=intent.revision, reason='confirmed_charge')
balance = ledger.balance()
record = ledger.get('job_001')
history = ledger.history('job_001')
```

재시작/정상 운영에서는 `create`를 생략한다. 원장이 없으면 기본 거부하며
빈 예산으로 재생성하지 않는다. `create=True`는 신뢰하는 최초 초기화용이며
손실된 운영 원장을 재설정하는 복구 방법으로 사용하면 안 된다.

저장 파일은 `cost_ledger.json`, 공통 배타 잠금은 `cost_ledger.lock`이다.
통화와 총한도는 저장된 설정과 일치해야 하며 자동 변경되지 않는다.

## 상태와 재시도

```text
reserved -> submission_unknown -> settled
    |               |
    |               +-> cost_unknown -> settled
    +-> cost_unknown -> settled
    +-> released
```

- `reserved`: 예약액을 총한도에서 차감한다.
- `submission_unknown`: 단일 제출 **이전**에 의도를 영속화한다. 실제 전송이나
  성공의 증명이 아니다. 이후 자동 재제출을 결정하는 기능은 제공하지 않는다.
- `cost_unknown`: 실패 또는 중단으로 과금 여부가 불명확하다. 예약액을 유지한다.
- `settled`: 증거 ID와 실제 비용을 기록한다. 확정 차액만 가용 예산에 반영한다.
  확정된 무과금도 증거를 갖춘 `actual_cost='0'` 정산으로 기록한다.
- `released`: 제출 전 취소만 허용한다. 제출 의도/불명확 비용 상태에서 호출하면
  거부한다. 시간 경과, 오류, 재시작을 이유로 자동 반환하지 않는다.

`mark_uncertain(job_id, expected_revision=..., reason=...)`는 비용 불명확을,
`release(...)`는 제출 전 취소를 기록한다. 모든 변경 기록에 작업 ID, 통화,
예약액, 실제 비용(미확정이면 null), 상태, revision, 시각, 사유를 보존한다.

동일 작업의 같은 예약은 현재 기록을 반환한다. 이미 정산/취소된 작업도 새로
예약하지 않는다. 반환된 상태를 반드시 확인해야 하며, 반환 자체는 실행 허가가
아니다. 다른 요청으로 같은 작업 ID를 쓰면 충돌이다.

동일한 상태·사유·실제 금액·증거 ID의 재시도는 기존 기록을 반환하며 기록과
시간을 새로 만들지 않는다. 응답을 잃은 직전 revision으로도 동일 정산을
확인할 수 있다. 서로 다른 작업에 같은 정산 증거 ID를 쓰는 것은 거부한다.

예약액 초과 청구를 확인하면 실제 비용을 숨기거나 거부하지 않고 기록한다.
`CostRecord.overrun`으로 초과를 표시하고 이후 예약은 실제 지출이 반영된
잔액으로 검사한다. 총한도 초과 시 가용액은 0, `CostBalance.overrun`은 초과액이다.
이미 발생한 외부 비용을 원장이 취소하거나 상한으로 강제 축소할 수는 없다.

## 원자성·오류·복구

원장 전체에 대한 단일 프로세스 간 잠금 안에서 최신 기록을 읽고 한도를
계산하여 예약/정산한다. 임시 파일 쓰기·flush·fsync 후 같은 디렉터리에서
`os.replace`로 게시하고 잠금 안에서 다시 읽어 검증한다. 자동 재시도는 없다.
원장은 1 MiB로 제한하며 신규 예약 시 모든 미정산 작업의 최대 길이
제출·불명확 비용·정산 이벤트 공간을 먼저 확보한다. 공간이 부족하면
`COST_LEDGER_CAPACITY_REQUIRED`로 새 예약만 거부한다. 이 제한은 디스크의
실제 여유 공간까지 보증하지 않는다. 자동 압축이나 이력 삭제는 하지 않는다.

- `LedgerBusy`: 실제 네이티브 잠금 경합. 동일 로컬 요청 재시도 가능.
- `LedgerConflict`: revision/설정/동일 작업 내용/전이/증거 충돌. 조회·대조 필요.
- `LimitExceeded`: 작업 한도 또는 공통 잔액 부족.
- `LedgerError`: 안전한 코드로 입력·경로·손상·저장 오류를 알린다. 일반 권한
  오류를 잠금 경합으로 바꾸지 않는다.

쓰기 실패 시 이전 파일이 유지되거나 새 파일이 이미 커밋됐을 수 있다.
실패 응답만으로 비용 예약이 없다고 판단하지 않는다. 재시작 후 `get/history`
조회 또는 **동일한 로컬 요청만** 재시도한다. 원격 생성·다운로드는 재실행하지 않는다.
중단 직전 임시 파일은 확정 기록으로 읽지 않으며 다른 실행의 잔여 파일을
자동 삭제하지 않는다. JSON 손상은 기본 거부한다.

해시 체인은 변경 이력의 불일치를 탐지한다. 권한 있는 공격자의 전체 재작성,
백업 롤백, 전원 장애에 대한 디스크/디렉터리 영속성, 증거 ID의 진위까지
증명하지 않는다. 신뢰하는 로컬 저장소와 별도 백업 정책이 필요하다.

## 검증

```powershell
& '.\.venv\Scripts\python.exe' -B -m unittest discover -s tests -p test_cost_ledger.py -v
& '.\.venv\Scripts\python.exe' -B -m unittest discover -s tests -q
```

임시 디렉터리와 테스트 금액만 사용한다. 신규 테스트는 한도·경합·정산·재시작·
손상·커밋 전후 실패를 검증하고 실제 생성 차단이 유지되는지 확인한다.

## OnlineCostCoordinator: 로컬 비용·제출 의도 조정

`app/flow/online_cost_coordinator.py`는 기존 CostLedger와 OnlineRunStore의
공개 API를 연결한다. **외부 제출 기능은 없으며 대역 제출기도 호출하지 않는다.**
`submit()`은 항상 `ONLINE_COST_EXTERNAL_SUBMISSION_DISABLED`를 반환한다.
성공한 조정 결과도 `simulated_only=true`, `executed=false`,
`submission_allowed=false`다. 이 API의 영속화된 `local_simulation` 기록은
향후 온라인 제출 권한이나 실제 제출 증거로 사용할 수 없다.

### 바뀌지 않는 계약

- `run_online_prepare()`의 동작과 반환 계약을 변경하지 않는다. prepare에서
  비용 예약을 수행하지 않으며, 기존 generation 차단을 그대로 적용한다.
- 생성 동작을 요청하면 조정 계층에서도 기존 검증을 거쳐 거부된다.
- 로컬 시뮬레이션은 기존에 승인 검증을 통과한 비생성 계획으로만 진행한다.
- OnlineApproval의 금액 승인, 실제 가격·과금 검증은 구현하지 않는다.
- 기존 Fake/Offline/Engine/Pipeline/Browser/Sandbox 설정은 변경하지 않는다.

### 인터페이스

```python
from app.flow.online_cost_coordinator import CostBinding, OnlineCostCoordinator

# 기존에 준비한 전용 로컬 저장소들과 신뢰하는 clock을 명시적으로 주입한다.
# 실제 운영 비용 원장이 아닌, 격리된 시뮬레이션 원장으로 검증한다.
coordinator = OnlineCostCoordinator(
    coordination_directory, run_store=run_store, ledger=simulation_ledger,
    approval_store=approval_store, clock=clock, create=True)  # 최초 생성만
binding = CostBinding(
    job_id, logical_operation_id, prepared.plan_id, plan, preflight_request,
    'TEST_CREDIT', '6', '6')
result = coordinator.coordinate(binding)
record = coordinator.get(job_id)
# 중간 저장 장애 이후에는 동일 binding으로 명시적 로컬 복구만 수행한다.
recovered = coordinator.recover(binding)
# 합성 비용 정산; RunStore를 completed/registered로 만들지 않는다.
settled = coordinator.settle_local(binding, actual_cost='4', evidence_id='test_receipt')
blocked = coordinator.submit()  # 언제나 차단
```

CostBinding은 계획 ID, 논리 작업 ID, Online job ID, 계획과 요청의 범위,
승인 ID/revision, 통화·예약액·작업 한도 및 모드를 고정한다. 중첩 모델도
불변이며 프롬프트·사용자 파일 원문 대신 기존 요청의 해시·증거만 보관한다.
CoordinationRecord는 이 binding과 각 단계의 Cost Ledger revision,
Run Store revision·상태, 조정 revision, 시각 및 사유를 연결한다.
승인 revision, 비용 revision, 실행 기록 revision은 서로 대체하지 않는다.

동일 작업 또는 논리 작업을 다른 binding으로 재사용하면 충돌이다.
논리 작업 ID는 호출자가 안정적으로 부여해야 하며 승인 revision이 바뀌었다는
이유만으로 새 ID를 만들어 불명확 제출을 우회하면 안 된다.

### 잠금과 저장

조정·비용·Run·승인 저장소는 서로 겹치지 않는 명시적 로컬 디렉터리여야 한다.
조정 저장소는 `online_cost_coordination.json`과 별도 `submission.lock`을 사용한다.
같은 작업 집합은 반드시 같은 조정 저장소를 사용해야 한다. 서로 독립적으로
만든 여러 조정 저장소 전체의 논리 작업 유일성을 보장하는 중앙 서비스는 없다.

단일 조정 잠금으로 해당 저장소의 binding 등록과 단계 진행을 직렬화한다.
Job Lock과 Session Lock을 직접 잡거나 재사용하지 않는다. 잠금 순서는
조정 잠금 → 짧은 공개 Store 연산이며, Store 잠금을 잡은 채 조정 계층을
호출하면 안 된다. 자동 재시도나 외부 응답을 기다리는 잠금 구간은 없다.

각 기록은 hash chain으로 연결되고 임시 파일·flush·fsync·동일 디렉터리
replace·재조회로 저장된다. 저장소/통화/한도 바인딩을 재시작 때 대조한다.
1 MiB 저장소의 신규 binding 입장 검사에서 기존 미완료 작업의 후속 기록
공간도 보수적으로 확보한다. 디스크 공간·전원 장애 영속성·악의적인 전체
재작성·롤백까지 보증하지는 않는다.

### 단계와 복구

```text
bound → reservation_pending → reserved
      → ledger_intent_pending → ledger_intent_recorded
      → run_intent_pending → intent_recorded
      → settlement_pending → settled
```

각 `pending`은 해당 Store 변경 **이전**에 저장한다. 예약 반환값과 재조회가
일치하고 `reserved` revision 1인지 확인한다. 제출 의도도 반환값과 재조회,
예약 이력과 안정적인 사유를 대조하며, Run 전이도 결과와 재조회를 비교한다.
일반 `coordinate()` 중복 호출은 pending 단계를 진행하지 않는다.
명시적인 `recover()`만 이미 알려진 단계의 로컬 기록을 복구할 수 있다.

기존에 조정 소유권 없이 존재하던 예약, released/settled 결과, 서로 다른
revision·작업 연결은 신규 예약 또는 최초 제출 권한으로 인정하지 않는다.
Ledger의 멱등 반환만으로 새 실행자를 선출하지 않는다.

두 Store가 모순되면 **조정 기록의** `manual_review_required`로 보낸다.
원래 Run을 되돌리거나 임의로 상태를 진전시키지 않으며 비용을 반환하지 않는다.
저장소 자체가 손상/쓰기 불가라 수동 검토 기록을 저장할 수 없으면 결과의
`manual_review_persisted=false`로 구분한다. 이 경우에도 실행은 허용하지 않는다.

두 JSON 파일과 원격 서비스 사이의 단일 원자적 트랜잭션은 아니다.
저장 오류는 커밋 이전과 이후 모두 가능하므로 pending과 실제 Store를
재조회한다. 불명확한 제출·비용은 유지하고, 외부 재제출이나 생성·다운로드를
실행하지 않는다. 이미 정산된 비용에 같은 정산을 요청하면 기존 결과를
재사용하며 새 정산 이벤트를 만들지 않는다. 다른 금액/증거는 충돌이다.
실제 Store가 OS 저장 오류를 감싼 `LedgerError`/`RunStoreError`의 알려진
IO 오류 코드도 pending 복구 대상으로 분류한다. 이 모호한 오류만으로
커밋 실패나 데이터 모순을 단정하지 않는다. 구조·연결·해시 불일치가 확인되면
수동 검토로 차단한다. 정산 완료 후 재조회에서도 Store 모순을 검사한다.
기존 Store는 JSON 문법/인코딩 오류도 동일한 IO/data 복합 코드로 감쌀 수
있다. 따라서 읽을 수 없는 원장은 반복 `recovery_required`가 될 수 있으며,
이 결과를 자동 반복하거나 실행 허가로 해석하면 안 된다. 사람이 저장소를
점검해야 하며, 오류 원인을 분류하려고 기존 Store 인터페이스를 변경하지 않는다.

잠금 경합은 결과 `ONLINE_COST_BUSY`로 구분한다. 생성자에서 경합이 발생하면
`CoordinationBusy`를 발생시키며 일반 권한·파일 오류를 경합으로 바꾸지 않는다.

`settle_local()`은 새 권한을 부여하지 않는 로컬 회계 정리다. 원래 binding과
Store 연결이 맞으면 승인 철회·만료 후에도 합성 비용 정리를 마칠 수 있다.
사용자가 제공한 증거 ID의 진위를 서비스에 조회하거나 실제 결제하지 않는다.

### 테스트 명령

```powershell
& '.\.venv\Scripts\python.exe' -B -m unittest discover -s tests -p test_online_cost_coordinator.py -v
& '.\.venv\Scripts\python.exe' -B -m unittest discover -s tests -q
```

모든 예약·의도·정산은 격리된 임시 원장의 합성 데이터로만 검증한다.
운영 원장에 대한 실행 명령, 온라인 제출 명령, Sandbox 설정 변경은 없다.


### Coordinator full regression result

```json
{
  "started_at_utc": "2026-12-11T00:52:29.543322+00:00",
  "duration_seconds": 905.718,
  "command": "python -B -m unittest discover -s tests -q",
  "exit_code": 0,
  "tests_run": 845,
  "skipped": 18,
  "failures": 0,
  "errors": 0,
  "failed_tests": [],
  "passed": 827
}
```
