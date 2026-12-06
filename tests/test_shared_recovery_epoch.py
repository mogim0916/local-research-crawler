"""A delayed remote release must not authorize two active execution gates."""
import hashlib
import json
from pathlib import Path
import sqlite3

import httpx
import pytest

from local_crawler.desktop.managed import AdmissionGate
from local_crawler.desktop.ownership import OwnershipBusy, OwnershipUnavailable, SharedOwnership


ROOT = Path(__file__).resolve().parents[1] / 'services/pc-lock-coordinator'


async def test_timed_out_release_cannot_remove_restarted_execution_epoch():
    queries = json.loads((ROOT / 'queries.json').read_text(encoding='utf-8'))
    db = sqlite3.connect(':memory:')
    db.row_factory = sqlite3.Row
    db.executescript((ROOT / 'schema.sql').read_text(encoding='utf-8'))
    pending = []

    def execute(action, body):
        proof_hash = hashlib.sha256(body['proof'].encode()).hexdigest()
        row = db.execute(queries[action], [body['owner_id'], proof_hash,
            body['device_label'] if action == 'claim' else body['generation']]).fetchone()
        db.commit()
        return dict(row) if row else None

    async def transport(request):
        action = request.url.path.rsplit('/', 1)[1]
        body = json.loads(request.content)
        if action == 'release' and not pending:
            pending.append(body)
            raise httpx.ReadTimeout('Synthetic response loss', request=request)
        row = execute(action, body)
        if row is None:
            return httpx.Response(409, json={'error': 'not_owned'})
        return httpx.Response(200, json={
            'status': 'released' if action == 'release' else 'owned',
            'automatic_takeover': False, **row})

    async with httpx.AsyncClient(transport=httpx.MockTransport(transport), trust_env=False) as client:
        def owner(letter):
            return SharedOwnership('https://synthetic.invalid', 's' * 32, 'k' * 32,
                                   letter * 32, letter * 43, 'Synthetic PC', client=client)

        try:
            original = owner('a')
            first = await original.claim()
            with pytest.raises(OwnershipUnavailable):
                await original.release_after_stop(quiesced=True)
            recovered = owner('a')
            current = await recovered.claim()
            assert current['generation'] > first['generation']
            gate_a = AdmissionGate(recovered)
            gate_a.open()
            contender = owner('b')
            async with gate_a.admitted():
                assert execute('release', pending[0]) is None
                with pytest.raises(OwnershipBusy):
                    await contender.claim()
                assert gate_a.active == 1 and not contender.owned
                assert await recovered.verify()
            assert gate_a.active == 0
            assert await recovered.release_after_stop(quiesced=True)
            following = await contender.claim()
            assert following['generation'] > current['generation']
            gate_b = AdmissionGate(contender)
            gate_b.open()
            async with gate_b.admitted():
                assert gate_a.active == 0 and gate_b.active == 1
        finally:
            db.close()
