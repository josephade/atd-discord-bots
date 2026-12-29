import copy
import tempfile
from pathlib import Path
import unittest
from unittest.mock import patch,AsyncMock

import memberships
import workflow
from store import Store
from test_workflow import teams,SOURCE


class GmImportTests(unittest.IsolatedAsyncioTestCase):
    def test_exact_names_duos_trios_mentions_and_unknown(self):
        aliases={'admiral ackbar':123456789012345678,'liam':223456789012345678,'axyr':323456789012345678}
        self.assertEqual(memberships.resolve('Admiral Ackbar / Liam / Axyr',aliases),sorted(aliases.values()))
        self.assertEqual(memberships.resolve('<@123456789012345678> / <@!223456789012345678>',aliases),sorted(aliases.values())[:2])
        with self.assertRaisesRegex(ValueError,'Unlinked GM'):
            memberships.resolve('Admiral Akbar',aliases)
        with self.assertRaises(ValueError):memberships.resolve('',aliases)

    def test_same_account_cannot_own_opponents(self):
        with self.assertRaisesRegex(ValueError,'both'):
            memberships.assign([dict(name='A',gm_names='Liam'),dict(name='B',gm_names='Liam')],{'liam':223456789012345678})

    async def test_unlinked_setup_is_atomic_and_alias_survives_restart(self):
        with tempfile.TemporaryDirectory() as tmp:
            path=Path(tmp)/'db.sqlite3';db=Store(path);data=teams()
            data[0]['gm_names']='Brand New GM'
            with patch.object(workflow,'read_setup',return_value=(data,copy.deepcopy(SOURCE))):
                with self.assertRaisesRegex(ValueError,'Brand New GM'):
                    await workflow.setup(db,1,99,'ATD 113',[],'unused',Path(tmp)/'cache',AsyncMock())
            with self.assertRaises(ValueError):db.season(1)
            db.link_gm(1,'Brand New GM',123456789012345678,99)
            memberships.assign(data,Store(path).gm_aliases(1))
            self.assertEqual(data[0]['gm_ids'],[123456789012345678])

    async def test_missing_owner_blocks_new_game_before_reading_sheet(self):
        with tempfile.TemporaryDirectory() as tmp:
            db=Store(Path(tmp)/'db.sqlite3');data=teams()
            for team in data:team['gm_ids']=[int(team['gm_names'])]
            data[0]['gm_ids']=[]
            db.install_setup(1,113,data,copy.deepcopy(SOURCE),99)
            sid=db.all_series(1)[0]['id']
            with patch.object(workflow,'read_lineups',new_callable=AsyncMock) as read:
                with self.assertRaisesRegex(ValueError,'Register GMs'):
                    await workflow.play(db,1,sid,1,99,'unused',Path(tmp)/'cache')
                read.assert_not_called()
            self.assertEqual(db.games(1,sid),[])
