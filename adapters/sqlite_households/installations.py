"""Installation ownership across accounting episodes."""
import json
import sqlite3
from datetime import date

from application.household_storage import MeterMetadata
from core.metering_records import StreamSnapshot


def episode_owners(conn: sqlite3.Connection, snapshot: StreamSnapshot) -> dict[str, str]:
    stream = snapshot.stream
    explicit = dict(conn.execute(
        'SELECT i.episode_id,i.installation_id FROM household_meter_installations i '
        'JOIN metering_episodes e USING(episode_id) WHERE e.stream_id=?',
        (stream.stream_id,),
    ))
    automatic = set()
    if any(e.closing and e.episode_id not in explicit for e in snapshot.episodes):
        for month, raw in conn.execute(
            'SELECT month,payload FROM household_charge_provenance WHERE household_id=?',
            (stream.household_id,),
        ):
            for saved in json.loads(raw).get('streams', ()):
                if saved['stream']['stream_id'] != stream.stream_id or saved['revision'] >= snapshot.revision:
                    continue
                for ep in saved['episodes']:
                    if ep['closing'] is not None:
                        continue
                    actual = next((e for e in snapshot.episodes if e.episode_id == ep['episode_id']), None)
                    if actual is None or actual.closing is None or actual.closing.month != month:
                        continue
                    if any(r['month'] == month and
                           {v['channel_id']: v['value'] for v in r['values']} ==
                           {v.channel_id: str(v.value) for v in actual.closing_values or ()}
                           for r in ep['readings']):
                        automatic.add(actual.episode_id)
    owners = {}
    previous = None
    for episode in snapshot.episodes:
        identity = episode.episode_id
        owner = explicit.get(identity, identity)
        if (identity not in explicit and previous is not None and previous.closing is not None
                and previous.closing.month < episode.opening.month and previous.episode_id in automatic):
            owner = owners[previous.episode_id]
        owners[identity] = owner
        previous = episode
    return owners


def insert_owner(conn: sqlite3.Connection, episode_id: str, owner: str, household: str,
                 metadata: MeterMetadata, resource_type: str | None = None) -> None:
    conn.execute(
        'INSERT OR IGNORE INTO household_meter_installations '
        '(episode_id,installation_id,household_id,name,serial_number,zone_names,installed_on,removed_on,resource_type) '
        'VALUES (?,?,?,?,?,?,?,?,?)',
        (episode_id, owner, household, metadata.name, metadata.serial_number, json.dumps(metadata.zone_names),
         metadata.installed_on.isoformat() if metadata.installed_on else None,
         metadata.removed_on.isoformat() if metadata.removed_on else None, resource_type),
    )


def read_metadata(row: sqlite3.Row) -> MeterMetadata:
    return MeterMetadata(
        row['name'], row['serial_number'], tuple(json.loads(row['zone_names'])),
        date.fromisoformat(row['installed_on']) if row['installed_on'] else None,
        date.fromisoformat(row['removed_on']) if row['removed_on'] else None,
    )
