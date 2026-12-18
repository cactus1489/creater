"""Pure execution records; no stores, reservation, runtime or service calls."""
from dataclasses import replace
import importlib
import hashlib
import json
import unittest
from unittest.mock import patch


class ExecutionContractTests(unittest.TestCase):
    def setUp(self):
        self.mod = importlib.import_module('app.flow.online_execution_contract')
        self.binding = self.mod.ExecutionBinding(
            logical_job_id='logical_job',online_job_id='online_job',plan_id='online_plan_'+'a'*64,
            approval_id='approval',approval_revision=1,cost_reservation_id='reservation',
            generation_spec_hash='b'*64,submission_attempt_id='attempt',
            reservation_amount='6',approved_max_cost='6',reservation_currency='TEST_CREDIT',
            approved_currency='TEST_CREDIT')
        self.record = self.mod.OnlineExecutionContract.prepare(self.binding,ledger_revision=1)

    def step(self,record,state,**changes):
        return record.transition(state,expected_revision=record.revision,scope=self.binding,**changes)

    def intent(self):
        return self.step(self.step(self.record,'reserved'),'submission_intent')

    def consumed(self):
        return self.intent().consume_attempt(expected_revision=3,scope=self.binding,submission_attempt_id='attempt')

    def confirmed(self):
        return self.step(self.consumed(),'submitted_confirmed',remote_request_id='request',
            remote_job_id='remote_job',receipt_evidence_id='accepted_receipt')

    def completed(self):
        return self.step(self.confirmed(),'completed',receipt_evidence_id='completion_receipt')

    def test_normal_lifecycle_keeps_identifiers_and_independent_revisions(self):
        record = self.step(self.consumed(),'submitted_unknown')
        record = self.step(record,'submitted_confirmed',remote_request_id='request',
            remote_job_id='remote_job',receipt_evidence_id='accepted_receipt',ledger_revision=2)
        record = self.step(record,'completed',receipt_evidence_id='completion_receipt')
        record = self.step(record,'cost_unknown')
        record = self.step(record,'settled',receipt_evidence_id='billing_receipt',actual_cost='4',ledger_revision=3)
        self.assertEqual(record.state.value,'settled')
        self.assertEqual(record.binding,self.binding)
        self.assertEqual(record.ledger_revision,3)
        self.assertEqual(record.binding.approval_revision,1)
        self.assertTrue(record.attempt_consumed)
        self.assertTrue(record.generation_completed)
        self.assertEqual(record.remote_job_id,'remote_job')
        self.assertEqual(record.receipt_evidence_id,'billing_receipt')
        self.assertFalse(record.external_submission_allowed)

    def test_preparation_reservation_and_intent_do_not_authorize_submission(self):
        for record in (self.record,self.step(self.record,'reserved'),self.intent(),self.consumed()):
            self.assertFalse(record.external_submission_allowed)
            self.assertNotIn('submit_external',record.permitted_actions)

    def test_invalid_transitions_require_manual_review(self):
        for target in ('attempt_consumed','submitted_confirmed','completed','settled','submitted_unknown'):
            with self.subTest(target=target):
                result = self.step(self.record,target)
                self.assertEqual(result.state.value,'manual_review_required')
                self.assertFalse(result.external_submission_allowed)
        self.assertEqual(self.record.state.value,'prepared')

    def test_same_attempt_cannot_be_consumed_twice(self):
        record = self.consumed()
        again = record.consume_attempt(expected_revision=record.revision,scope=self.binding,submission_attempt_id='attempt')
        self.assertEqual(again.state.value,'manual_review_required')
        self.assertTrue(again.attempt_consumed)
        self.assertEqual(again.binding.submission_attempt_id,'attempt')

    def test_new_attempt_id_cannot_reopen_same_logical_job(self):
        record = self.intent()
        changed = replace(self.binding,submission_attempt_id='attempt_2')
        result = record.consume_attempt(expected_revision=record.revision,scope=changed,submission_attempt_id='attempt_2')
        self.assertEqual(result.state.value,'manual_review_required')
        self.assertEqual(result.binding.submission_attempt_id,'attempt')
        candidate = self.mod.OnlineExecutionContract.prepare(changed,ledger_revision=1)
        with self.assertRaises(self.mod.ExecutionContractError): self.mod.assert_successor(record,candidate)

    def test_attempt_id_argument_must_match_bound_attempt(self):
        result = self.intent().consume_attempt(expected_revision=3,scope=self.binding,submission_attempt_id='other')
        self.assertEqual(result.state.value,'manual_review_required')
        self.assertFalse(result.attempt_consumed)

    def test_approval_revision_change_invalidates_existing_attempt(self):
        changed = replace(self.binding,approval_revision=2)
        result = self.intent().consume_attempt(expected_revision=3,scope=changed,submission_attempt_id='attempt')
        self.assertEqual(result.state.value,'manual_review_required')
        self.assertEqual(result.reason,'EXECUTION_APPROVAL_CHANGED')

    def test_generation_spec_change_invalidates_existing_attempt(self):
        result = self.intent().consume_attempt(expected_revision=3,
            scope=replace(self.binding,generation_spec_hash='c'*64),submission_attempt_id='attempt')
        self.assertEqual(result.reason,'EXECUTION_SPEC_CHANGED')
        self.assertFalse(result.attempt_consumed)

    def test_reservation_amount_must_equal_approved_maximum_not_just_fit_under_it(self):
        for changes in ({'reservation_amount':'5'},{'reservation_amount':'7'},
                        {'approved_currency':'USD'}):
            with self.subTest(changes=changes):
                binding = replace(self.binding,**changes)
                record = self.mod.OnlineExecutionContract.prepare(binding,ledger_revision=1)
                result = record.transition('reserved',expected_revision=1,scope=binding)
                self.assertEqual(result.state.value,'manual_review_required')
                self.assertEqual(result.reason,'EXECUTION_COST_MISMATCH')

    def test_cost_binding_cannot_change_after_reservation(self):
        record = self.step(self.record,'reserved')
        changed = replace(self.binding,cost_reservation_id='different_reservation')
        result = record.transition('submission_intent',expected_revision=record.revision,scope=changed)
        self.assertEqual(result.state.value,'manual_review_required')

    def test_unknown_outcome_allows_only_observation_or_manual_review(self):
        unknown = self.step(self.consumed(),'submitted_unknown')
        self.assertIn('inspect_remote',unknown.permitted_actions)
        self.assertNotIn('consume_attempt',unknown.permitted_actions)
        self.assertEqual(self.step(unknown,'submission_intent').state.value,'manual_review_required')
        self.assertEqual(self.step(unknown,'cancelled').state.value,'manual_review_required')

    def test_remote_confirmation_requires_identifiers_and_evidence(self):
        for kwargs in ({},{'remote_request_id':'request','remote_job_id':'remote_job'},
                       {'remote_request_id':'request','receipt_evidence_id':'receipt'}):
            with self.subTest(kwargs=kwargs):
                self.assertEqual(self.step(self.consumed(),'submitted_confirmed',**kwargs).state.value,
                                 'manual_review_required')

    def test_remote_identifiers_cannot_change(self):
        record = self.confirmed()
        result = self.step(record,'completed',remote_job_id='other_job',receipt_evidence_id='done')
        self.assertEqual(result.state.value,'manual_review_required')
        self.assertEqual(result.remote_job_id,'remote_job')

    def test_completion_and_settlement_require_separate_evidence(self):
        confirmed = self.confirmed()
        self.assertEqual(self.step(confirmed,'completed').state.value,'manual_review_required')
        completed = self.completed()
        self.assertEqual(self.step(completed,'settled',actual_cost='4').state.value,'manual_review_required')
        settled = self.step(confirmed,'settled',actual_cost='4',receipt_evidence_id='bill')
        self.assertEqual(settled.state.value,'settled')
        self.assertFalse(settled.generation_completed)

    def test_cost_can_settle_before_generation_completes_without_reopening_attempt(self):
        settled = self.step(self.confirmed(),'settled',actual_cost='4',receipt_evidence_id='bill')
        self.assertFalse(settled.generation_completed)
        self.assertIn('inspect_remote',settled.permitted_actions)
        completed = self.step(settled,'completed',receipt_evidence_id='done')
        self.assertEqual(completed.state.value,'completed')
        self.assertTrue(completed.generation_completed)
        self.assertEqual(completed.actual_cost,'4')
        self.assertEqual(self.step(completed,'cost_unknown').state.value,'manual_review_required')

    def test_known_billing_does_not_claim_remote_acceptance(self):
        unknown = self.step(self.consumed(),'cost_unknown')
        settled = self.step(unknown,'settled',actual_cost='0',receipt_evidence_id='no_charge')
        self.assertEqual(settled.state.value,'settled')
        self.assertFalse(settled.generation_completed)
        confirmed = self.step(settled,'submitted_confirmed',remote_request_id='request',remote_job_id='remote_job',
            receipt_evidence_id='accepted')
        self.assertEqual(confirmed.state.value,'submitted_confirmed')
        self.assertEqual(confirmed.actual_cost,'0')
        self.assertFalse(confirmed.external_submission_allowed)

    def test_cost_unknown_retains_consumption_and_completion_facts(self):
        unknown = self.step(self.completed(),'cost_unknown')
        self.assertTrue(unknown.attempt_consumed)
        self.assertTrue(unknown.generation_completed)
        self.assertIsNone(unknown.actual_cost)
        self.assertEqual(self.step(unknown,'cancelled').state.value,'manual_review_required')
        settled = self.step(unknown,'settled',actual_cost='0',receipt_evidence_id='confirmed_no_charge')
        self.assertEqual(settled.state.value,'settled')

    def test_cancel_only_before_consumption(self):
        for record in (self.record,self.step(self.record,'reserved'),self.intent()):
            cancelled = self.step(record,'cancelled')
            self.assertEqual(cancelled.state.value,'cancelled')
            self.assertFalse(cancelled.attempt_consumed)
        self.assertEqual(self.step(self.consumed(),'cancelled').state.value,'manual_review_required')

    def test_roundtrip_consumed_snapshot_cannot_issue_another_attempt(self):
        consumed = self.consumed()
        restored = self.mod.OnlineExecutionContract.from_json(consumed.to_json())
        self.assertTrue(restored.recovery_required)
        recovered = restored.recover()
        self.assertTrue(recovered.attempt_consumed)
        self.assertIn('inspect_remote',recovered.permitted_actions)
        result = recovered.consume_attempt(expected_revision=recovered.revision,scope=self.binding,submission_attempt_id='attempt')
        self.assertEqual(result.state.value,'manual_review_required')

    def test_restored_unconsumed_or_stale_snapshot_never_automatically_resumes(self):
        original = self.intent().to_json()
        consumed = self.consumed()  # A stale JSON snapshot has no knowledge of this.
        restored = self.mod.OnlineExecutionContract.from_json(original)
        result = restored.recover()
        self.assertEqual(result.state.value,'manual_review_required')
        self.assertIsNone(result.attempt_consumed)
        self.assertTrue(consumed.attempt_consumed)
        self.assertFalse(result.external_submission_allowed)

    def test_unknown_consumption_is_sticky_and_cannot_cancel_or_resubmit(self):
        record = self.intent().require_manual_review('EXECUTION_CONSUMPTION_UNVERIFIED',consumption_unknown=True)
        self.assertIsNone(record.attempt_consumed)
        self.assertEqual(self.step(record,'cancelled').state.value,'manual_review_required')
        self.assertIsNone(record.recover().attempt_consumed)

    def test_stale_revision_and_ledger_rollback_are_refused(self):
        intent = self.intent()
        stale = intent.consume_attempt(expected_revision=2,scope=self.binding,submission_attempt_id='attempt')
        self.assertEqual(stale.state.value,'manual_review_required')
        record = self.step(self.consumed(),'submitted_unknown',ledger_revision=2)
        self.assertEqual(self.step(record,'cost_unknown',ledger_revision=1).state.value,'manual_review_required')

    def test_successor_validation_rejects_two_branches_against_current_record(self):
        intent = self.intent()
        first,second = self.consumed(),self.consumed()
        self.mod.assert_successor(intent,first)
        # The immutable model alone can calculate two successors. A future store
        # must run this check against its CURRENT row atomically, not a stale copy.
        with self.assertRaises(self.mod.ExecutionContractError): self.mod.assert_successor(first,second)
        self.assertFalse(first.external_submission_allowed)

    def test_unknown_schema_fields_tamper_and_bad_types_are_rejected(self):
        payload = json.loads(self.intent().to_json())
        for changes in ({'schema_version':2},{'unknown':True}):
            changed = {**payload,**changes}
            with self.assertRaises(self.mod.ExecutionContractError):
                self.mod.OnlineExecutionContract.from_json(json.dumps(changed))
        payload['binding']['submission_attempt_id'] = 'tampered'
        with self.assertRaises(self.mod.ExecutionContractError):
            self.mod.OnlineExecutionContract.from_json(json.dumps(payload))
        for changes in ({'approval_revision':True},{'reservation_amount':1.0},{'generation_spec_hash':'invalid'}):
            with self.subTest(changes=changes),self.assertRaises(self.mod.ExecutionContractError):
                replace(self.binding,**changes)

    def test_rehashed_history_cannot_invent_confirmation_or_completion_at_consumption(self):
        for confirmed,completed in ((True,False),(True,True)):
            with self.subTest(confirmed=confirmed,completed=completed):
                payload = json.loads(self.consumed().to_json())
                payload['events'][-1].update(submission_confirmed=confirmed,generation_completed=completed,
                    remote_request_id='request',remote_job_id='remote_job',receipt_evidence_id='one_receipt')
                content = {key:value for key,value in payload.items() if key != 'sha256'}
                payload['sha256'] = hashlib.sha256(json.dumps(content,sort_keys=True,separators=(',',':'),
                    ensure_ascii=True).encode()).hexdigest()
                with self.assertRaises(self.mod.ExecutionContractError):
                    self.mod.OnlineExecutionContract.from_json(json.dumps(payload))

    def test_rehashed_cost_unknown_history_cannot_invent_generation_completion(self):
        unknown = self.step(self.confirmed(),'cost_unknown')
        payload = json.loads(unknown.to_json())
        payload['events'][-1]['generation_completed'] = True
        content = {key:value for key,value in payload.items() if key != 'sha256'}
        payload['sha256'] = hashlib.sha256(json.dumps(content,sort_keys=True,separators=(',',':'),ensure_ascii=True).encode()).hexdigest()
        with self.assertRaises(self.mod.ExecutionContractError):
            self.mod.OnlineExecutionContract.from_json(json.dumps(payload))

    def test_state_matrix_keeps_nonmonotonic_steps_out(self):
        reserved = self.step(self.record,'reserved')
        consumed,confirmed,completed = self.consumed(),self.confirmed(),self.completed()
        records = {
            'prepared':(self.record,{'reserved','cancelled'}),
            'reserved':(reserved,{'submission_intent','cancelled'}),
            'submission_intent':(self.intent(),{'attempt_consumed','cancelled'}),
            'attempt_consumed':(consumed,{'submitted_unknown','submitted_confirmed','cost_unknown'}),
            'submitted_unknown':(self.step(consumed,'submitted_unknown'),{'submitted_confirmed','cost_unknown'}),
            'submitted_confirmed':(confirmed,{'completed','cost_unknown','settled'}),
            'completed':(completed,{'cost_unknown','settled'}),
            'cost_unknown':(self.step(completed,'cost_unknown'),{'settled'}),
            'settled':(self.step(completed,'settled',actual_cost='4',receipt_evidence_id='bill'),set()),
            'cancelled':(self.step(self.record,'cancelled'),set()),
            'manual_review_required':(self.record.require_manual_review('EXECUTION_TEST_REVIEW'),set()),
        }
        for source,(record,allowed) in records.items():
            for target in self.mod.ExecutionState:
                if target.value == 'manual_review_required': continue
                evidence = {}
                if target.value == 'attempt_consumed': evidence['submission_attempt_id']='attempt'
                if target.value in ('submitted_confirmed','completed','settled'): evidence['receipt_evidence_id']='evidence'
                if target.value == 'submitted_confirmed': evidence.update(remote_request_id='request',remote_job_id='remote_job')
                if target.value == 'settled': evidence['actual_cost']='4'
                with self.subTest(source=source,target=target.value):
                    result = self.step(record,target,**evidence)
                    self.assertEqual(result.state.value,target.value if target.value in allowed else 'manual_review_required')
                    self.assertFalse(result.external_submission_allowed)

    def test_no_external_side_effects_or_existing_store_calls(self):
        with patch('socket.socket',side_effect=AssertionError('network')), \
             patch('subprocess.Popen',side_effect=AssertionError('process')), \
             patch('app.flow.cost_ledger.CostLedger.reserve',side_effect=AssertionError('reserve')), \
             patch('app.flow.online_browser_port.OnlineBrowserPort.start',side_effect=AssertionError('browser')):
            completed = self.completed()
            restored = self.mod.OnlineExecutionContract.from_json(completed.to_json()).recover()
            self.assertTrue(restored.generation_completed)
            self.assertFalse(restored.external_submission_allowed)


if __name__ == '__main__':
    unittest.main()
