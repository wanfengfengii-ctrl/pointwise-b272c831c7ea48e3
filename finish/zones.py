import json

from contracts import BusinessError, dump
from paper.mount import MountIdentity


class ZoneHandoffRegistry:
    def __init__(self, db):
        self.db = db

    def initialize(self):
        self.db.execute('''CREATE TABLE IF NOT EXISTS zone_handoffs (
            paper_id TEXT NOT NULL REFERENCES papers(paper_id),
            handoff_id TEXT NOT NULL, zone TEXT NOT NULL,
            state TEXT NOT NULL, result TEXT NOT NULL,
            PRIMARY KEY (paper_id, zone, handoff_id)
        )''')

    @staticmethod
    def _row(row):
        return {'handoff_id': row['handoff_id'], 'zone': row['zone'],
                'state': row['state'], 'result': json.loads(row['result'])}

    def get_by_handoff(self, handoff_id):
        row = self.db.execute('SELECT * FROM zone_handoffs WHERE handoff_id = ?',
                              (handoff_id,)).fetchone()
        return None if row is None else self._row(row)

    def get_paper_handoffs(self, paper_id):
        rows = self.db.execute('SELECT * FROM zone_handoffs WHERE paper_id = ?',
                               (paper_id,))
        return [self._row(row) for row in rows]

    def get_zone(self, paper_id, zone):
        row = self.db.execute('''SELECT * FROM zone_handoffs
            WHERE paper_id = ? AND zone = ? ORDER BY rowid''', (paper_id, zone)).fetchone()
        return None if row is None else self._row(row)

    def get_pending(self, paper_id):
        rows = self.db.execute('''SELECT * FROM zone_handoffs
            WHERE paper_id = ? AND state = 'pending' ORDER BY rowid''', (paper_id,))
        return [self._row(row) for row in rows]

    def get_signed_zones(self, paper_id):
        rows = self.db.execute('''SELECT zone FROM zone_handoffs
            WHERE paper_id = ? AND state = 'signed' ORDER BY zone''', (paper_id,))
        return [row['zone'] for row in rows]

    def upsert(self, paper_id, handoff_id, zone, state, result):
        self.db.execute('''INSERT INTO zone_handoffs (paper_id, handoff_id, zone, state, result)
            VALUES (?, ?, ?, ?, ?)
            ON CONFLICT(paper_id, zone, handoff_id) DO UPDATE
                SET state = excluded.state, result = excluded.result''',
                        (paper_id, handoff_id, zone, state, dump(result)))

    def get_artifact(self, artifact_id):
        row = self.db.execute('''SELECT result FROM zone_handoffs
            WHERE state = 'signed'
              AND json_extract(result, '$.artifact_id') = ? LIMIT 1''',
                              (artifact_id,)).fetchone()
        if row is None:
            raise BusinessError('artifact_not_found', 404)
        return json.loads(row['result'])
