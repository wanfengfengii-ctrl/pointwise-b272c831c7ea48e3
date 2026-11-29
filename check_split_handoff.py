"""End-to-end check of the split zone handoff described in ZONE_HANDOFF.md."""
import json
from pathlib import Path
from tempfile import TemporaryDirectory

from contracts import BusinessError
from tests.support import Lab

CASE = Path(__file__).resolve().parent / 'samples' / 'split-handoff.json'


def exercise(lab, case, proof):
    _, recipe = lab.proof_and_freeze(proof)
    paper = lab.desk('/issue', {**case['issue'], 'recipe_id': recipe['recipe_id']})
    mount = paper['mount']

    prefix = [lab.lamp('/local-flash', {**step, 'mount': mount})
              for step in case['full_prefix']]
    assert [flash['dose'] for flash in prefix] == [[1, 1], [2, 2]]

    # Right side seals first; the desk-side answer is lost, so R1 stays pending there.
    lab.link.lose_next_reply('/seal')
    first = lab.desk('/develop', {**case['right'], 'mount': mount})
    assert first['state'] == 'pending'
    try:
        lab.desk('/develop', {'mount': mount, 'handoff_id': 'whole-blocked'})
    except BusinessError as error:
        assert (error.status, error.code) == (409, 'zone_handoff_pending')
    else:
        raise AssertionError('whole-paper handoff passed while a zone request was pending')

    raised_both = lab.desk('/amend', {**case['raise_both'], 'paper_id': mount['paper_id']})
    assert raised_both['state'] == 'rejected'
    assert raised_both['outcome']['reason'] == 'zone_sealed'
    amendment = lab.desk('/amend', {**case['raise_left'], 'paper_id': mount['paper_id']})
    assert amendment['state'] == 'accepted'
    assert amendment['outcome']['recipe']['target'] == [4, 2]

    blocked = lab.lamp('/local-flash', {**case['next_full'], 'mount': mount})
    assert (blocked['state'], blocked['reason']) == ('rejected', 'zone_sealed')
    for step in case['left_flashes']:
        assert lab.lamp('/local-flash', {**step, 'mount': mount})['state'] == 'flashed'

    left = lab.desk('/develop', {**case['left'], 'mount': mount})
    assert left['state'] == 'signed' and left['dose'] == 4
    assert [flash['operation_id'] for flash in left['flashes']] == ['F1', 'F2', 'F4', 'F5']
    try:
        lab.desk('/develop', {'mount': mount, 'handoff_id': 'whole-again'})
    except BusinessError as error:
        assert (error.status, error.code) == (409, 'handoff_mode_conflict')
    else:
        raise AssertionError('whole-paper handoff passed after a zone was sealed')

    lab.reopen()
    right = lab.desk('/develop', {**case['right'], 'mount': mount})
    assert right['state'] == 'signed' and right['dose'] == 2
    assert right['recipe'] == recipe
    assert [flash['operation_id'] for flash in right['flashes']] == ['F1', 'F2']
    assert [flash['flash_id'] for flash in right['flashes']] == \
        [flash['flash_id'] for flash in left['flashes'][:2]]
    for handoff in (right, left):
        assert lab.desk('/artifact',
                        {'artifact_id': handoff['artifact_id']}) == handoff
    assert lab.desk('/develop', {**case['right'], 'mount': mount}) == right
    assert lab.desk('/develop', {**case['left'], 'mount': mount}) == left
    assert lab.desk('/status', {'paper_id': mount['paper_id']})['state'] == 'handed_off'
    return {'right_dose': right['dose'], 'left_dose': left['dose'],
            'right_flashes': [f['operation_id'] for f in right['flashes']],
            'left_flashes': [f['operation_id'] for f in left['flashes']]}


def main():
    case = json.loads(CASE.read_text(encoding='utf-8'))
    proof = json.loads((CASE.parent / case['proof_file']).read_text(encoding='utf-8'))
    with TemporaryDirectory(prefix='darkroom-zone-check-') as directory, Lab(directory) as lab:
        result = exercise(lab, case, proof)
    print(json.dumps(result, sort_keys=True))


if __name__ == '__main__':
    main()
