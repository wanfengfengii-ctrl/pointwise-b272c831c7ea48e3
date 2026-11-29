from dataclasses import dataclass

from contracts import BusinessError, identifier
from lamp.dose import sum_dose
from paper.mount import MountIdentity, matches_mount

ZONES = ('left', 'right')


@dataclass(frozen=True, slots=True)
class SealCommand:
    operation_id: str
    mount: MountIdentity
    zone: str

    @classmethod
    def from_payload(cls, body):
        operation_id = identifier(body.get('operation_id'), 'operation_id')
        mount = MountIdentity.from_payload(body.get('mount'))
        zone = body.get('zone')
        if zone not in ZONES:
            raise BusinessError('invalid_zone', 400)
        return cls(operation_id, mount, zone)

    def as_payload(self):
        return {'mount': self.mount.as_payload(), 'operation_id': self.operation_id,
                'zone': self.zone}


def zone_flashes(flashes, zone):
    index = ZONES.index(zone)
    return [flash for flash in flashes if flash['increment'][index] > 0]


def _first_seal(journal, command):
    state = journal.get_mount_state(command.mount.paper_id)
    if state is None:
        return {'state': 'rejected', 'operation_id': command.operation_id,
                'mount': command.mount.as_payload(), 'zone': command.zone,
                'reason': 'paper_not_on_lamp'}
    if not matches_mount(state['mount'], command.mount):
        return {'state': 'rejected', 'operation_id': command.operation_id,
                'mount': command.mount.as_payload(), 'zone': command.zone,
                'reason': 'mount_mismatch'}

    sealed = journal.get_zone_seal(command.mount.paper_id, command.zone)
    if sealed is not None:
        if sealed['operation_id'] != command.operation_id:
            raise BusinessError('zone_already_sealed')
        return sealed['result']

    active = state['recipe']
    flashes = journal.list_flashes(command.mount.paper_id)
    dose = sum_dose(flashes)
    index = ZONES.index(command.zone)
    if active['target'][index] != dose[index]:
        # The lamp adjudicates with the recipe and dose actually in force on acceptance,
        # even when flash commands or amendments are still in flight.
        return {'state': 'rejected', 'operation_id': command.operation_id,
                'mount': command.mount.as_payload(), 'zone': command.zone,
                'reason': 'zone_not_at_target'}

    result = {'state': 'sealed', 'operation_id': command.operation_id,
              'mount': command.mount.as_payload(), 'zone': command.zone,
              'recipe': active, 'dose': list(dose), 'zone_dose': dose[index],
              'flashes': zone_flashes(flashes, command.zone)}
    journal.record_zone_seal(command.mount.paper_id, command.zone,
                             command.operation_id, result)
    return result


def accept_seal(journal, body):
    command = SealCommand.from_payload(body)
    request = command.as_payload()
    with journal.unit_of_work():
        original = journal.lookup_operation('seal', command.operation_id)
        if original is not None:
            if original['request'] != request:
                raise BusinessError('seal_parameters_conflict')
            return original['result']
        result = _first_seal(journal, command)
        journal.record_outcome('seal', command.operation_id, request, result)
        return result
