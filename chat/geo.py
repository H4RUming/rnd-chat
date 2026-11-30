"""접속 IP 로 대략적인 위치를 짐작한다(관리 화면용). 외부 서비스에 묻지 않고 서버에 받아 둔 무료 DB(DB-IP Lite)만 쓴다.

    python -m chat.geo update [--dir data]     # 이달의 DB 를 받아 <dir>/dbip-city-lite.mmdb 로 둔다(한 달에 한 번이면 된다)

DB 가 없으면 위치는 빈 글이다. 정확도는 시·도, 잘 맞으면 시·군 정도이고 휴대폰 데이터 접속은 엉뚱한 곳으로 나오기 쉽다.
DB-IP Lite 는 CC BY 4.0 이라 위치를 보여 주는 화면에 출처(DB-IP)를 적는다.
"""
from __future__ import annotations

import argparse
from datetime import date, timedelta
import functools
import gzip
import ipaddress
from pathlib import Path
import shutil
import sys
import tempfile
import urllib.request

FILE = 'dbip-city-lite.mmdb'
URL = 'https://download.db-ip.com/free/dbip-city-lite-{month}.mmdb.gz'
CREDIT = 'IP Geolocation by DB-IP'
CREDIT_URL = 'https://db-ip.com'

_REGIONS = (('seoul', '서울'), ('busan', '부산'), ('daegu', '대구'), ('incheon', '인천'), ('gwangju', '광주'), ('daejeon', '대전'),
            ('ulsan', '울산'), ('sejong', '세종'), ('gyeonggi', '경기'), ('gangwon', '강원'), ('jeju', '제주'))
_HALVES = (('chungcheong', '충'), ('chungbuk', '충북'), ('chungnam', '충남'), ('jeolla', '전'), ('jeonbuk', '전북'), ('jeonnam', '전남'),
           ('gyeongsang', '경'), ('gyeongbuk', '경북'), ('gyeongnam', '경남'))


def _region(name: str) -> str:
    low = name.lower()
    for key, korean in _REGIONS:
        if key in low:
            return korean
    for key, korean in _HALVES:
        if key in low:
            if len(korean) == 2:
                return korean
            return korean + ('북' if 'north' in low or 'buk' in low else '남' if 'south' in low or 'nam' in low else '')
    return name


class Places:
    def __init__(self, path: str | Path | None):
        self.path = Path(path) if path else None
        self._reader = None
        self._mtime = 0.0

    def _open(self):
        if self.path is None or not self.path.is_file():
            return None
        mtime = self.path.stat().st_mtime
        if self._reader is None or mtime != self._mtime:         # 새 달의 DB 로 바뀌었으면 다시 연다
            import maxminddb
            self._reader, self._mtime = maxminddb.open_database(str(self.path)), mtime
            self.lookup.cache_clear()
        return self._reader

    @functools.lru_cache(maxsize=4096)
    def lookup(self, ip: str) -> str:
        try:
            address = ipaddress.ip_address(ip)
        except ValueError:
            return ''
        if address.is_private or address.is_loopback or address.is_link_local:
            return '내부망'
        if address.version == 4 and address in ipaddress.ip_network('100.64.0.0/10'):
            return '내부망'
        reader = self._reader
        if reader is None:
            return ''
        try:
            record = reader.get(ip) or {}
        except ValueError:
            return ''
        names = lambda part: (part or {}).get('names', {}).get('en', '')
        country = (record.get('country') or {}).get('iso_code', '')
        region = names((record.get('subdivisions') or [{}])[0])
        city = names(record.get('city')).split(' (')[0]
        if country == 'KR':
            return ' '.join(part for part in (_region(region), city) if part)
        return ' '.join(part for part in (country, city) if part)

    def __call__(self, ip: str) -> str:
        if self._open() is None:
            return ''
        return self.lookup(ip)


def update(folder: Path, today: date | None = None) -> Path:
    today = today or date.today()
    months = [today.strftime('%Y-%m'), (today.replace(day=1) - timedelta(days=1)).strftime('%Y-%m')]
    folder.mkdir(parents=True, exist_ok=True)
    for month in months:                                         # 이달 것이 아직 안 올라왔으면 지난달 것
        try:
            response = urllib.request.urlopen(urllib.request.Request(URL.format(month=month), headers={'User-Agent': 'rnd-chat'}), timeout=120)
        except Exception:
            continue
        with tempfile.NamedTemporaryFile(dir=folder, delete=False) as handle, gzip.GzipFile(fileobj=response) as unpacked:
            shutil.copyfileobj(unpacked, handle)
        target = folder / FILE
        Path(handle.name).chmod(0o600)
        Path(handle.name).replace(target)
        return target
    raise RuntimeError('DB-IP Lite 를 받지 못했습니다')


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog='python -m chat.geo', description='접속 IP 위치 DB(DB-IP Lite) 받기')
    parser.add_argument('action', choices=['update'])
    parser.add_argument('--dir', type=Path, default=Path('data'))
    args = parser.parse_args(argv)
    try:
        print(f'받았습니다: {update(args.dir)}')
    except RuntimeError as exc:
        print(exc, file=sys.stderr)
        return 1
    return 0


if __name__ == '__main__':
    sys.exit(main())
