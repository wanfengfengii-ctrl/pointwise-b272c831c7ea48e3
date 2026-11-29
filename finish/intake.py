from contracts import BusinessError, Unavailable, identifier, transaction
from finish.manifest import build_manifest, build_zone_manifest
from finish.qualification import qualify_handoff
from lamp.sealing import ZONES
from paper.lifecycle import PaperState
from paper.mount import MountIdentity, matches_mount


def _recipe_in_lineage(store, paper_id, sealed_recipe):
    # A zone fixes the recipe in force when the lamp sealed it. Later legal amendments on
    # the other side advance the current recipe, whose previous_recipe_id chain still
    # contains the sealed recipe, so lineage membership (not equality) is the right check.
    current = store.get_current_recipe(paper_id)
    while True:
        if current == sealed_recipe:
            return True
        previous_id = current.get('previous_recipe_id')
        if previous_id is None:
            return False
        current = store.get_frozen(previous_id)


def _identity_payload(mount, handoff_id, zone):
    payload = {'mount': mount.as_payload(), 'handoff_id': handoff_id}
    if zone is not None:
        payload['zone'] = zone
    return payload


def _pending_result(mount, handoff_id, zone):
    return {'state': 'pending', **_identity_payload(mount, handoff_id, zone)}


def _rejected_result(mount, handoff_id, zone, reason):
    return {'state': 'rejected', 'reason': reason,
            **_identity_payload(mount, handoff_id, zone)}


def _lookup_handoff(archive, zones, mount, handoff_id, zone):
    whole = archive.get_by_handoff(handoff_id)
    if whole is not None:
        if whole['mount'] != mount.as_payload():
            raise BusinessError('handoff_parameters_conflict')
        return whole
    entry = zones.get_by_handoff(handoff_id)
    if entry is None:
        return None
    result = entry['result']
    if result['mount'] != mount.as_payload() or result.get('zone') != zone:
        raise BusinessError('handoff_parameters_conflict')
    if entry['state'] != 'pending':
        return result
    return None


def _reconcile_pending_zones(register, zones, lamp, paper_id):
    for entry in zones.get_pending(paper_id):
        mount = register.get_paper(paper_id)['mount']
        try:
            outcome = lamp.seal_zone(mount, entry['handoff_id'], entry['zone'])
        except Unavailable:
            continue
        if outcome['state'] == 'rejected':
            with transaction(zones.db):
                zones.upsert(paper_id, entry['handoff_id'], entry['zone'], 'rejected', outcome)


def _guard_zone_request(register, archive, zones, store, paper_id, mount):
    paper = register.get_paper(paper_id)
    if not matches_mount(paper['mount'], mount):
        raise BusinessError('mount_mismatch')
    if archive.get_by_paper(paper_id) is not None:
        raise BusinessError('handoff_mode_conflict')
    if paper['state'] != PaperState.MOUNTED:
        raise BusinessError('paper_not_mounted')
    if store.get_pending(paper_id) is not None:
        raise BusinessError('amendment_pending')
    return paper


def develop_zone(register, store, amendments, archive, zones, lamp, mount, handoff_id, zone):
    paper_id = mount.paper_id
    amendments.reconcile_pending(paper_id)
    _reconcile_pending_zones(register, zones, lamp, paper_id)
    with transaction(store.db, writing=False):
        paper = _guard_zone_request(register, archive, zones, store, paper_id, mount)
        zone_row = zones.get_zone(paper_id, zone)
        if zone_row is not None and zone_row['state'] == 'signed':
            raise BusinessError('zone_already_sealed')
        # A different number must wait; the original number is replayed to verify the outcome.
        if (zone_row is not None and zone_row['state'] == 'pending'
                and zone_row['handoff_id'] != handoff_id):
            raise BusinessError('zone_handoff_pending')
        recipe = store.get_current_recipe(paper_id)

    try:
        outcome = lamp.seal_zone(mount, handoff_id, zone)
    except Unavailable:
        with transaction(store.db):
            zones.upsert(paper_id, handoff_id, zone, 'pending',
                         _pending_result(mount, handoff_id, zone))
        return _pending_result(mount, handoff_id, zone)

    if outcome['state'] == 'rejected':
        result = _rejected_result(mount, handoff_id, zone, outcome['reason'])
        with transaction(store.db):
            zones.upsert(paper_id, handoff_id, zone, 'rejected', result)
        return result

    with transaction(store.db):
        _guard_zone_request(register, archive, zones, store, paper_id, mount)
        zone_row = zones.get_zone(paper_id, zone)
        if zone_row is not None and zone_row['state'] == 'signed':
            raise BusinessError('zone_already_sealed')
        if (zone_row is not None and zone_row['state'] == 'pending'
                and zone_row['handoff_id'] != handoff_id):
            raise BusinessError('zone_handoff_pending')
        if store.get_pending(paper_id) is not None:
            raise BusinessError('amendment_pending')
        if not _recipe_in_lineage(store, paper_id, outcome['recipe']):
            raise BusinessError('unverified_recipe')
        document = build_zone_manifest(outcome, handoff_id)
        zones.upsert(paper_id, handoff_id, zone, 'signed', document)
        signed_zones = zones.get_signed_zones(paper_id)
        register.record_zone_handoff(mount, handoff_id, document['artifact_id'], signed_zones)
        return document


def develop_whole(register, store, amendments, archive, zones, lamp, mount, handoff_id):
    paper_id = mount.paper_id
    amendments.reconcile_pending(paper_id)
    _reconcile_pending_zones(register, zones, lamp, paper_id)
    with transaction(store.db, writing=False):
        signed_zones = zones.get_signed_zones(paper_id)
        if signed_zones:
            raise BusinessError('handoff_mode_conflict')
        if zones.get_pending(paper_id):
            raise BusinessError('zone_handoff_pending')
        paper = register.get_mounted(paper_id)
        if not matches_mount(paper['mount'], mount):
            raise BusinessError('mount_mismatch')
        if store.get_pending(paper_id) is not None:
            raise BusinessError('amendment_pending')
        recipe = store.get_current_recipe(paper_id)

    # The lamp may already have sealed a zone whose answer never reached this desk.
    snapshot = lamp.read_snapshot(paper_id)
    if snapshot.sealed_zones:
        raise BusinessError('handoff_mode_conflict')

    qualified = qualify_handoff(mount, paper['mount'], recipe, snapshot)
    manifest = build_manifest(qualified, snapshot, handoff_id)
    with transaction(store.db):
        existing = archive.get_by_handoff(handoff_id)
        if existing is not None:
            if existing['mount'] != mount.as_payload():
                raise BusinessError('handoff_parameters_conflict')
            return existing
        if zones.get_signed_zones(paper_id) or zones.get_pending(paper_id):
            raise BusinessError('handoff_mode_conflict')
        paper = register.get_mounted(paper_id)
        if store.get_pending(paper_id) is not None:
            raise BusinessError('amendment_pending')
        if store.get_current_recipe(paper_id) != recipe:
            raise BusinessError('unverified_recipe')
        register.record_handoff(mount, handoff_id, manifest.artifact_id)
        store.record_verified_dose(paper_id, snapshot.sequence, snapshot.dose)
        return archive.save_signed(manifest)


def develop_paper(register, store, amendments, archive, zones, lamp, body):
    mount = MountIdentity.from_payload(body.get('mount'))
    handoff_id = identifier(body.get('handoff_id'), 'handoff_id')
    zone = body.get('zone')
    if zone is not None and zone not in ZONES:
        raise BusinessError('invalid_zone', 400)

    existing = _lookup_handoff(archive, zones, mount, handoff_id, zone)
    if existing is not None:
        return existing

    if zone is not None:
        return develop_zone(register, store, amendments, archive, zones, lamp,
                            mount, handoff_id, zone)
    return develop_whole(register, store, amendments, archive, zones, lamp, mount, handoff_id)
