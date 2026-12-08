import json
from hashlib import sha256
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from tools.economic_history_v3 import build


class CachedHistoryTest(unittest.TestCase):
    def test_hash_and_series_identity_protect_the_cached_observations(self):
        series='NY.GDP.MKTP.CD'
        raw=json.dumps([{},[{'indicator':{'id':series},'country':{'id':'US'},'date':'2000','value':0}]]).encode()
        with TemporaryDirectory() as directory:
            root=Path(directory)
            (root/'source').write_bytes(raw)
            (root/'source.json').write_text(json.dumps({'url':'https://api.worldbank.org/v2/country/all/indicator/'+series,
                'sha256':sha256(raw).hexdigest(),'retrieved_at':'fixture'}))
            result=build(root)
            self.assertEqual(result['observations'][0]['value'],0)
            self.assertFalse(result['observations'][0]['missing'])
            (root/'source').write_bytes(raw+b' ')
            with self.assertRaisesRegex(ValueError,'checksum'):
                build(root)
