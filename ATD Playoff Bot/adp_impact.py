"""Read-only ADP rank snapshots; exact, unambiguous names only."""
import json
from pathlib import Path
import historical


def attach(players):
    snapshot = json.loads(Path(__file__).with_name('adp_snapshot.json').read_text(encoding='utf-8'))
    for player in players:
        record = snapshot['players'].get(historical.normalized(player['name']))
        if record:
            player['profile'].update(adp=record['adp'], adp_source=snapshot['source'],
                                     adp_as_of=snapshot['as_of'])
    return players
