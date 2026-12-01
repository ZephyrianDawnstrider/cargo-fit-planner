from datetime import datetime, timezone
from decimal import Decimal
from unittest.mock import patch

from django.test import SimpleTestCase

from . import ecb_fx


class ECBReferenceTests(SimpleTestCase):
    def test_parse_convert_cache_outage_and_expiry(self):
        body=(b'<Cube xmlns="http://www.ecb.int/vocabulary/2002-08-01/eurofxref"><Cube time="2026-11-27">'
              b'<Cube currency="USD" rate="1.25"/><Cube currency="TRY" rate="50"/></Cube></Cube>')
        snap=ecb_fx._parse(body)
        self.assertEqual(ecb_fx.units_per_usd(snap,'TRY'),Decimal('40'))
        self.assertIsNone(ecb_fx.units_per_usd(snap,'AED'))
        for value in (body.replace(b'1.25',b'0'), b'<!DOCTYPE x>'+body):
            with self.assertRaises(ValueError):
                ecb_fx._parse(value)
        with patch.object(ecb_fx,'_CACHE',{'snapshot':snap,'retry_at':0}), patch.object(ecb_fx,'_read',side_effect=OSError):
            with patch.object(ecb_fx.timezone,'now',return_value=datetime(2026,11,30,tzinfo=timezone.utc)):
                self.assertEqual(ecb_fx.latest_snapshot(),snap)
            with patch.object(ecb_fx.timezone,'now',return_value=datetime(2026,12,4,tzinfo=timezone.utc)):
                self.assertIsNone(ecb_fx.latest_snapshot())

    def test_reference_endpoint_discloses_only_dated_rates_and_pins_snapshot(self):
        current={'date':'2026-11-30','rates':{'EUR':'1','USD':'1.25','TRY':'50'}}
        with patch.object(ecb_fx,'latest_snapshot',return_value=current) as fetch:
            reply=self.client.get('/multi/fx-reference/',{'ignored':'no cargo inserted into response'})
        self.assertEqual(fetch.call_count,1)
        value=reply.json()
        self.assertEqual(value['date'],'2026-11-30')
        self.assertEqual(value['rates']['TRY'],'40.00000000')
        self.assertEqual(set(value),{'available','date','rates','snapshot'})
        self.assertEqual(ecb_fx.snapshot_for(value['snapshot'],False)[0],current)
        with patch.object(ecb_fx,'latest_snapshot',return_value=None):
            down=self.client.get('/multi/fx-reference/')
        self.assertEqual(down.status_code,503)
        self.assertEqual(down.json(),{'available':False,'rates':{}})
