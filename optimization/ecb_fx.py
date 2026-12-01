"""Dated ECB references for estimates only. This endpoint receives no shipment data."""
from datetime import date
from decimal import Decimal
import re
from threading import Lock
from time import monotonic
from urllib.request import HTTPRedirectHandler, Request, build_opener
from xml.etree import ElementTree

from django.core import signing
from django.utils import timezone

URL = 'https://www.ecb.europa.eu/stats/eurofxref/eurofxref-daily.xml'
MAX_AGE_DAYS = 5
_CACHE = {'snapshot': None, 'retry_at': 0}
_LOCK = Lock()
_SALT = 'cargo-fit.ecb-fx.v1'
_NS = '{http://www.ecb.int/vocabulary/2002-08-01/eurofxref}'


class _NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


def _read():
    req = Request(URL, headers={'Accept': 'application/xml, text/xml', 'User-Agent': 'CargoFitPlanner/1.0'})
    with build_opener(_NoRedirect()).open(req, timeout=2.5) as response:
        data = response.read(16_385)
    if len(data) > 16_384 or b'<!' in data or not data.isascii():
        raise ValueError('Unexpected ECB XML')
    return data


def _parse(data):
    if len(data) > 16_384 or b'<!' in data or not data.isascii():
        raise ValueError('Unexpected ECB XML')
    root = ElementTree.fromstring(data)
    cubes = root.findall(f'.//{_NS}Cube[@time]')
    if len(cubes) != 1:
        raise ValueError('Expected a single dated ECB rate table')
    published = date.fromisoformat(cubes[0].attrib['time']).isoformat()
    rates = {'EUR': '1'}
    for cube in cubes[0]:
        code, value = cube.get('currency', ''), cube.get('rate', '')
        if not re.fullmatch(r'[A-Z]{3}',code) or not re.fullmatch(r'[0-9]{1,9}(?:\.[0-9]{1,8})?',value) or code in rates:
            raise ValueError('Invalid ECB rates')
        if Decimal(value) <= 0:
            raise ValueError('ECB rate must be positive')
        rates[code] = value
    if 'USD' not in rates:
        raise ValueError('ECB USD rate missing')
    return {'date': published, 'rates': rates}


def _fresh(snapshot):
    if not snapshot:
        return False
    age = (timezone.now().date()-date.fromisoformat(snapshot['date'])).days
    return 0 <= age <= MAX_AGE_DAYS


def latest_snapshot():
    now = monotonic()
    if now >= _CACHE['retry_at'] and _LOCK.acquire(blocking=False):
        try:
            now = monotonic()
            if now >= _CACHE['retry_at']:
                try:
                    fresh = _parse(_read())
                    if not _fresh(fresh):
                        raise ValueError('ECB table too old')
                    _CACHE.update(snapshot=fresh,retry_at=now+1800)
                except (OSError, ValueError, ElementTree.ParseError):
                    _CACHE['retry_at'] = now+300
        finally:
            _LOCK.release()
    candidate = _CACHE['snapshot']
    return candidate if _fresh(candidate) else None


def snapshot_for(token, fetch, *, strict_replay=False):
    if token:
        try:
            return signing.loads(token,salt=_SALT,max_age=86400), token
        except signing.BadSignature:
            if strict_replay:
                raise ValueError('This plan’s exchange-rate snapshot has expired or is no longer valid. Return to the planner and repack before exporting.') from None
            # Packing a new plan can fetch afresh. A valid signed None above
            # still pins an unavailable rate table rather than fetching again.
    snap = latest_snapshot() if fetch else None
    return snap, signing.dumps(snap,salt=_SALT)


def units_per_usd(snapshot, currency):
    if not snapshot or currency not in snapshot['rates']:
        return None
    return Decimal(snapshot['rates'][currency])/Decimal(snapshot['rates']['USD'])
