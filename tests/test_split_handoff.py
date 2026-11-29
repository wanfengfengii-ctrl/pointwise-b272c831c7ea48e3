import json
from pathlib import Path

from contracts import BusinessError
from tests.support import (WorkshopCase, amend_body, scenario, zone_handoff_body)


CASE_PATH = Path(__file__).resolve().parents[1] / 'samples' / 'split-handoff.json'


def load_case():
    case = json.loads(CASE_PATH.read_text(encoding='utf-8'))
    proof = json.loads((CASE_PATH.parent / case['proof_file']).read_text(encoding='utf-8'))
    return case, proof


def full_prefix(lab, mount, case):
    flashes = []
    for step in case['full_prefix']:
        flashes.append(lab.lamp('/local-flash', {**step, 'mount': mount}))
    return flashes


def issue_split_paper(lab, proof, case):
    _, recipe = lab.proof_and_freeze(proof)
    paper = lab.desk('/issue', {**case['issue'], 'recipe_id': recipe['recipe_id']})
    return paper, recipe


class SplitHandoffTests(WorkshopCase):
    def test_sealed_zone_signs_first_and_other_side_continues_after_reopen(self):
        case, proof = load_case()
        paper, recipe = issue_split_paper(self.lab, proof, case)
        mount = paper['mount']
        prefix = full_prefix(self.lab, mount, case)
        self.assertEqual([flash['dose'] for flash in prefix], [[1, 1], [2, 2]])

        # The right side reaches its zone target first; the desk reply is lost.
        self.lab.link.lose_next_reply('/seal')
        first = self.lab.desk('/develop', {**case['right'], 'mount': mount})
        self.assertEqual(first['state'], 'pending')
        self.assertNotIn('artifact_id', first)
        # The lamp already sealed the zone, so replaying the original number verifies
        # the outcome and signs the artifact instead of leaving the request pending.
        verified = self.lab.desk('/develop', {**case['right'], 'mount': mount})
        self.assertEqual(verified['state'], 'signed')
        self.assertEqual(verified['artifact_id'], 'artifact:R1')

        # [4,3] would move the already-sealed right target, so the lamp rejects it.
        raised_both = self.lab.desk('/amend', {**case['raise_both'],
                                               'paper_id': mount['paper_id']})
        self.assertEqual(raised_both['state'], 'rejected')
        self.assertEqual(raised_both['outcome']['reason'], 'zone_sealed')
        # [4,2] leaves the sealed right target untouched and remains reachable.
        amendment = self.lab.desk('/amend', {**case['raise_left'],
                                             'paper_id': mount['paper_id']})
        self.assertEqual(amendment['state'], 'accepted')
        self.assertEqual(amendment['outcome']['recipe']['target'], [4, 2])

        # A sealed zone cannot take any more light, even with an approved mask.
        blocked = self.lab.lamp('/local-flash', {**case['next_full'], 'mount': mount})
        self.assertEqual((blocked['state'], blocked['reason']), ('rejected', 'zone_sealed'))

        for step in case['left_flashes']:
            exposed = self.lab.lamp('/local-flash', {**step, 'mount': mount})
            self.assertEqual(exposed['state'], 'flashed')
        self.assertEqual(self.lab.snapshot(paper)['dose'], [4, 2])

        left = self.lab.desk('/develop', {**case['left'], 'mount': mount})
        self.assertEqual(left['state'], 'signed')
        self.assertEqual(left['artifact_id'], 'artifact:L1')
        self.assertEqual(left['dose'], 4)
        self.assertEqual(left['recipe']['target'], [4, 2])
        self.assertEqual([flash['operation_id'] for flash in left['flashes']],
                         ['F1', 'F2', 'F4', 'F5'])
        # Rejected flash commands do not consume a sequence number; only real flashes do.
        self.assertEqual([flash['sequence'] for flash in left['flashes']], [1, 2, 3, 4])
        self.assertEqual([flash['flash_id'] for flash in left['flashes']],
                         [f'flash:{mount["mount_id"]}:{flash["sequence"]}'
                          for flash in left['flashes']])

        # A whole-paper handoff can never pass while a zone is already sealed.
        self.assert_error(409, 'handoff_mode_conflict', self.lab.desk, '/develop',
                          {'mount': mount, 'handoff_id': 'whole-W1'})

        # Reopen the services; the signed right artifact remains retrievable by its number.
        self.lab.reopen()
        right = self.lab.desk('/develop', {**case['right'], 'mount': mount})
        self.assertEqual(right['state'], 'signed')
        self.assertEqual(right['artifact_id'], 'artifact:R1')
        self.assertEqual(right['dose'], 2)
        self.assertEqual(right['recipe'], recipe)
        self.assertEqual([flash['operation_id'] for flash in right['flashes']], ['F1', 'F2'])
        self.assertEqual([entry['flash_id'] for entry in right['flashes']],
                         [entry['flash_id'] for entry in left['flashes'][:2]])

        # Replaying the original handoff requests returns the same signed documents.
        self.assertEqual(self.lab.desk('/develop', {**case['right'], 'mount': mount}), right)
        self.assertEqual(self.lab.desk('/develop', {**case['left'], 'mount': mount}), left)
        for handoff in (right, left):
            fetched = self.lab.desk('/artifact', {'artifact_id': handoff['artifact_id']})
            self.assertEqual(fetched, handoff)

        status = self.lab.desk('/status', {'paper_id': mount['paper_id']})
        self.assertEqual(status['state'], 'handed_off')
        self.assert_error(409, 'paper_not_mounted', self.lab.desk, '/amend',
                          amend_body(paper, 'too-late', (5, 2)))
        scenario('v9.split', {'case': case['left']},
                 ['F1', 'F2'], [f['operation_id'] for f in right['flashes']],
                 ['F1', 'F2', 'F4', 'F5'],
                 [flash['operation_id'] for flash in left['flashes']],
                 ['lamp/sealing.py', 'lamp/exposure.py', 'lamp/activation.py',
                  'finish/intake.py', 'finish/zones.py'],
                 '右区先封后改方只动左区；重开凭 R1 续办，右件固定原配方与 F1、F2 出处。')

    def test_amendment_accepted_before_seal_rejects_later_attempt_on_old_target(self):
        case, proof = load_case()
        paper, _ = issue_split_paper(self.lab, proof, case)
        mount = paper['mount']
        full_prefix(self.lab, mount, case)
        amendment = self.lab.desk('/amend', {**case['raise_both'],
                                             'paper_id': mount['paper_id']})
        self.assertEqual(amendment['state'], 'accepted')
        self.assertEqual(amendment['outcome']['recipe']['target'], [4, 3])

        # With [4,3] in force, the right zone at 2 is no longer at its target.
        rejected = self.lab.desk('/develop', {**case['right'], 'mount': mount})
        self.assertEqual(rejected, {'state': 'rejected', 'mount': mount,
                                    'handoff_id': 'R1', 'zone': 'right',
                                    'reason': 'zone_not_at_target'})
        self.assert_error(404, 'artifact_not_found', self.lab.desk, '/artifact',
                          {'artifact_id': 'artifact:R1'})

        # A rejected zone request is terminal for that number but does not seal anything,
        # so a corrected request can still be made under a new number later.
        self.assertEqual(self.lab.snapshot(paper)['sealed_zones'], [])
        for _ in range(3):
            self.lab.lamp('/local-flash',
                          {'operation_id': f'F-r{_}', 'mask': 'full', 'mount': mount})
        caught_up = self.lab.desk('/develop',
                                  zone_handoff_body(paper, 'R2', 'right'))
        self.assertEqual((caught_up['state'], caught_up['dose']), ('signed', 3))

    def test_pending_zone_blocks_whole_paper_and_same_zone_second_number(self):
        case, proof = load_case()
        paper, _ = issue_split_paper(self.lab, proof, case)
        mount = paper['mount']
        full_prefix(self.lab, mount, case)
        self.lab.link.lose_next_reply('/seal')
        first = self.lab.desk('/develop', {**case['right'], 'mount': mount})
        self.assertEqual(first['state'], 'pending')

        self.assert_error(409, 'zone_handoff_pending', self.lab.desk, '/develop',
                          {'mount': mount, 'handoff_id': 'whole-W1'})
        self.assert_error(409, 'zone_handoff_pending', self.lab.desk, '/develop',
                          zone_handoff_body(paper, 'R2', 'right'))

        # Another zone can still be requested while the first is pending.
        other = self.lab.desk('/develop',
                              zone_handoff_body(paper, 'L-early', 'left'))
        self.assertEqual(other['state'], 'rejected')
        self.assertEqual(other['reason'], 'zone_not_at_target')

    def test_signed_zone_blocks_whole_paper_and_repeats_of_the_same_zone(self):
        case, proof = load_case()
        paper, _ = issue_split_paper(self.lab, proof, case)
        mount = paper['mount']
        full_prefix(self.lab, mount, case)
        right = self.lab.desk('/develop', {**case['right'], 'mount': mount})
        self.assertEqual(right['state'], 'signed')

        self.assert_error(409, 'zone_already_sealed', self.lab.desk, '/develop',
                          zone_handoff_body(paper, 'R2', 'right'))
        self.assert_error(409, 'handoff_mode_conflict', self.lab.desk, '/develop',
                          {'mount': mount, 'handoff_id': 'whole-W1'})
        # Rejected zone requests still leave the other side open.
        rejected = self.lab.desk('/develop',
                                 zone_handoff_body(paper, 'L-early', 'left'))
        self.assertEqual((rejected['state'], rejected['reason']),
                         ('rejected', 'zone_not_at_target'))

    def test_handoff_number_namespace_is_shared_and_same_id_rejects_changed_params(self):
        case, proof = load_case()
        paper, _ = issue_split_paper(self.lab, proof, case)
        mount = paper['mount']
        full_prefix(self.lab, mount, case)
        body = {**case['right'], 'mount': mount}
        right = self.lab.desk('/develop', body)
        self.assertEqual(self.lab.desk('/develop', body), right)

        wrong_mount = {**mount, 'mount_id': 'mount:other'}
        self.assert_error(409, 'handoff_parameters_conflict', self.lab.desk, '/develop',
                          {**case['right'], 'mount': wrong_mount})
        self.assert_error(409, 'handoff_parameters_conflict', self.lab.desk, '/develop',
                          {'mount': mount, 'handoff_id': 'R1'})
        self.assert_error(409, 'handoff_parameters_conflict', self.lab.desk, '/develop',
                          {'mount': mount, 'handoff_id': 'R1', 'zone': 'left'})
        self.assert_error(400, 'invalid_zone', self.lab.desk, '/develop',
                          {'mount': mount, 'handoff_id': 'bad-zone', 'zone': 'middle'})

    def test_lamp_sealed_zone_blocks_whole_paper_even_while_desk_is_pending(self):
        # Second worked example from ZONE_HANDOFF.md: two fulls then a left reaches [3,2].
        case, proof = load_case()
        paper, _ = issue_split_paper(self.lab, proof, case)
        mount = paper['mount']
        full_prefix(self.lab, mount, case)
        self.lab.lamp('/local-flash',
                      {'operation_id': 'F-left', 'mask': 'left', 'mount': mount})
        self.assertEqual(self.lab.snapshot(paper)['dose'], [3, 2])

        # The lamp seals the right zone but the answer never reaches the desk.
        self.lab.link.lose_next_reply('/seal')
        first = self.lab.desk('/develop',
                              zone_handoff_body(paper, 'R1', 'right'))
        self.assertEqual(first['state'], 'pending')
        self.assertEqual(self.lab.lamp('/snapshot',
                                       {'paper_id': mount['paper_id']})['sealed_zones'],
                         ['right'])

        # Even though the whole paper is at target, the sealed zone forbids a whole signing.
        with self.assertRaises(BusinessError) as blocked:
            self.lab.desk('/develop', {'mount': mount, 'handoff_id': 'whole-W1'})
        self.assertEqual(blocked.exception.status, 409)

        # After the desk comes back online, a whole request still cannot sign (HTTP 409):
        # the sealed zone is visible either via the pending row or the lamp snapshot.
        self.lab.reopen()
        with self.assertRaises(BusinessError) as still_blocked:
            self.lab.desk('/develop', {'mount': mount, 'handoff_id': 'whole-W2'})
        self.assertEqual(still_blocked.exception.status, 409)
        right = self.lab.desk('/develop', zone_handoff_body(paper, 'R1', 'right'))
        self.assertEqual(right['state'], 'signed')
        self.assert_error(404, 'artifact_not_found', self.lab.desk, '/artifact',
                          {'artifact_id': 'artifact:whole-W2'})

    def test_whole_paper_path_still_works_when_no_zone_was_registered(self):
        case, proof = load_case()
        paper, recipe = issue_split_paper(self.lab, proof, case)
        mount = paper['mount']
        full_prefix(self.lab, mount, case)
        left_only = self.lab.lamp('/local-flash',
                                  {'operation_id': 'F-left', 'mask': 'left', 'mount': mount})
        self.assertEqual(left_only['dose'], [3, 2])
        whole = self.lab.desk('/develop', {'mount': mount, 'handoff_id': 'whole-ok'})
        self.assertEqual((whole['state'], whole['dose']), ('signed', [3, 2]))
        self.assertEqual(whole['recipe'], recipe)
        self.assert_error(409, 'handoff_mode_conflict', self.lab.desk, '/develop',
                          zone_handoff_body(paper, 'R-late', 'right'))

    def test_zero_grid_zone_can_sign_without_any_flash(self):
        _, proof = load_case()
        case, _ = load_case()
        body = {**proof, 'readings': {'left': 12, 'right': 10}}
        paper, _ = issue_split_paper(self.lab, body, case)
        mount = paper['mount']
        right = self.lab.desk('/develop', zone_handoff_body(paper, 'R-zero', 'right'))
        self.assertEqual(right['state'], 'signed')
        self.assertEqual((right['dose'], right['flashes']), (0, []))
        self.assertEqual(right['recipe']['target'], [2, 0])
        self.assertEqual(right['receipt']['last_flash_sequence'], 0)
        self.assertEqual(self.lab.desk('/artifact',
                                       {'artifact_id': 'artifact:R-zero'}), right)

    def test_seal_operation_idempotency_and_flash_replay_keep_original_records(self):
        case, proof = load_case()
        paper, _ = issue_split_paper(self.lab, proof, case)
        mount = paper['mount']
        full_prefix(self.lab, mount, case)
        seal_body = {'mount': mount, 'operation_id': 'R1', 'zone': 'right'}
        first = self.lab.lamp('/seal', seal_body)
        self.assertEqual(first['state'], 'sealed')
        self.assertEqual(self.lab.lamp('/seal', seal_body), first)
        self.assert_error(409, 'seal_parameters_conflict', self.lab.lamp, '/seal',
                          {**seal_body, 'zone': 'left'})
        self.assert_error(409, 'zone_already_sealed', self.lab.lamp, '/seal',
                          {'mount': mount, 'operation_id': 'R-other', 'zone': 'right'})
        outcome = self.lab.lamp('/outcome', {'kind': 'seal', 'operation_id': 'R1'})
        self.assertEqual(outcome['outcome'], first)
        # A flash recorded before sealing still replays with its original result.
        replayed = self.lab.lamp('/local-flash',
                                 {**case['full_prefix'][0], 'mount': mount})
        self.assertEqual((replayed['state'], replayed['flash_id'], replayed['sequence']),
                         ('flashed',
                          self.lab.snapshot(paper)['flashes'][0]['flash_id'], 1))
