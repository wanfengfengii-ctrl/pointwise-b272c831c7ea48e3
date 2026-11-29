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
    assert paper['state'] == 'mounted'
    assert [flash['dose'] for flash in prefix] == [[1, 1], [2, 2]]
    try:
        lab.desk('/develop', {'mount': mount, 'handoff_id': 'whole-before-target'})
    except BusinessError as error:
        assert (error.status, error.code) == (409, 'paper_not_at_target')
    else:
        raise AssertionError('whole-paper handoff succeeded before both zones reached target')
    amendment = lab.desk('/amend', {**case['raise_both'], 'paper_id': mount['paper_id']})
    assert amendment['state'] == 'accepted'
    assert amendment['outcome']['at_sequence'] == 2
    assert amendment['outcome']['dose'] == [2, 2]
    after = lab.lamp('/local-flash', {**case['next_full'], 'mount': mount})
    assert after['state'] == 'flashed' and after['dose'] == [3, 3]
    return {'prefix_doses': [flash['dose'] for flash in prefix],
            'amended_target': amendment['outcome']['recipe']['target'],
            'next_full_dose': after['dose']}


def main():
    case = json.loads(CASE.read_text(encoding='utf-8'))
    proof = json.loads((CASE.parent / case['proof_file']).read_text(encoding='utf-8'))
    with TemporaryDirectory(prefix='darkroom-split-input-') as directory, Lab(directory) as lab:
        result = exercise(lab, case, proof)
    print(json.dumps(result, sort_keys=True))


if __name__ == '__main__':
    main()
