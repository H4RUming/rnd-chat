"""계정 설정(비밀번호·메일 주소·메일 받기·패스키·계정 지우기), 비밀번호 찾기, 관리 화면(정지·해제·재설정·접속 기록·사용량),
설정 파일 고쳐 쓰기, 접속 위치 이름, 복구 명령(python -m chat.accounts password·passkeys)."""
import asyncio
import base64
import contextlib
import dataclasses
import hashlib
import io
import json
import os
from pathlib import Path
import re
import shutil
import struct
import sys
import tempfile
import time
import tomllib
import unittest

import cbor2
from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.asymmetric import ec
from starlette.testclient import TestClient

from chat import accounts, agent, auth, configfile, geo, mailer, storage, tasks, web
from chat.settings import Briefing, Mail, Settings

ORIGIN = {'origin': 'http://localhost'}
API = {**ORIGIN, 'x-requested-with': 'rnd-chat'}
PASSWORD = 'correct horse battery'
HASH = auth.hash_password(PASSWORD)
PASSWORDS = {'kim': PASSWORD, 'lee': 'plain-password', 'park': 'park password'}

CONFIG = '''# 시험용 설정(주석과 다른 표가 그대로 남아야 한다)
[llm]
base_url = "http://llm.test/v1"
model = "hai"

# 관리자
[[users]]
name = "kim"    # 신청을 검토하는 사람
password_hash = "{hash}"
email = "kim@example.org"

[[users]]
name = "lee"
password = "plain-password"

# ── 메일(비밀값) ──
[mail]
username = "bot@gmail.com"
password = "app-password"

[briefing]
app_url = "https://rnd.test"

[signup]
enabled = true
admin = "kim"
'''


def b64(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).rstrip(b'=').decode()


class Later:
    """웹 서버의 모듈들(chat.web.*)이 보는 시각(time.time)만 앞당긴다. 나머지는 진짜 time 모듈 그대로."""

    def __init__(self, case: unittest.TestCase):
        self.offset = 0.0
        for name, module in list(sys.modules.items()):
            if name.startswith('chat.web.') and getattr(module, 'time', None) is time:
                case.addCleanup(setattr, module, 'time', time)
                module.time = self

    def __getattr__(self, name):
        return getattr(time, name)

    def time(self) -> float:
        return time.time() + self.offset


class Authenticator:
    """기기 안의 패스키 하나를 흉내 낸다: ES256 열쇠, 'none' 증명으로 등록하고 서명으로 로그인한다."""

    def __init__(self):
        self.key = ec.generate_private_key(ec.SECP256R1())
        self.id = os.urandom(16)
        self.count = 0

    def _public(self) -> bytes:
        numbers = self.key.public_key().public_numbers()
        return cbor2.dumps({1: 2, 3: -7, -1: 1, -2: numbers.x.to_bytes(32, 'big'), -3: numbers.y.to_bytes(32, 'big')})

    def register(self, options: dict, origin: str = 'http://localhost', rp_id: str = 'localhost') -> dict:
        client = json.dumps({'type': 'webauthn.create', 'challenge': options['challenge'], 'origin': origin, 'crossOrigin': False}).encode()
        data = (hashlib.sha256(rp_id.encode()).digest() + bytes([0x45]) + struct.pack('>I', 0)            # UP·UV·AT
                + bytes(16) + struct.pack('>H', len(self.id)) + self.id + self._public())
        attestation = cbor2.dumps({'fmt': 'none', 'attStmt': {}, 'authData': data})
        return {'id': b64(self.id), 'rawId': b64(self.id), 'type': 'public-key', 'clientExtensionResults': {},
                'response': {'clientDataJSON': b64(client), 'attestationObject': b64(attestation), 'transports': ['internal']}}

    def sign(self, options: dict, user_handle: str = '', origin: str = 'http://localhost', rp_id: str = 'localhost') -> dict:
        self.count += 1
        client = json.dumps({'type': 'webauthn.get', 'challenge': options['challenge'], 'origin': origin, 'crossOrigin': False}).encode()
        data = hashlib.sha256(rp_id.encode()).digest() + bytes([0x05]) + struct.pack('>I', self.count)       # UP·UV
        signature = self.key.sign(data + hashlib.sha256(client).digest(), ec.ECDSA(hashes.SHA256()))
        return {'id': b64(self.id), 'rawId': b64(self.id), 'type': 'public-key', 'clientExtensionResults': {},
                'response': {'clientDataJSON': b64(client), 'authenticatorData': b64(data), 'signature': b64(signature), 'userHandle': user_handle}}


class ConfigFileTests(unittest.TestCase):
    def setUp(self):
        self.folder = Path(tempfile.mkdtemp(prefix='rndchat-test-'))
        self.addCleanup(shutil.rmtree, self.folder, True)
        self.path = self.folder / 'config.toml'

    def entry(self, name):
        return next(user for user in tomllib.loads(self.path.read_text(encoding='utf-8'))['users'] if user['name'] == name)

    def test_only_the_given_keys_of_that_account_change(self):
        original = CONFIG.format(hash=HASH).replace('password_hash = "', 'password = "old-password"\nold_hash = "')
        self.path.write_text(original, encoding='utf-8')
        self.path.chmod(0o644)
        configfile.set_user(self.path, 'kim', {'password_hash': 'scrypt$new', 'password': None, 'email': 'k@example.org', 'passkey_only': True})
        text = self.path.read_text(encoding='utf-8')
        self.assertEqual((self.folder / 'config.toml.bak').read_text(encoding='utf-8'), original)          # 바꾸기 전 파일을 한 벌 남긴다
        kim = self.entry('kim')
        self.assertEqual((kim['password_hash'], 'password' in kim, kim['email'], kim['passkey_only'], kim['old_hash']), ('scrypt$new', False, 'k@example.org', True, HASH))
        self.assertEqual(self.entry('lee'), {'name': 'lee', 'password': 'plain-password'})                  # 다른 계정은 그대로
        for kept in ('# 시험용 설정', '# 관리자', 'name = "kim"    # 신청을 검토하는 사람', '# ── 메일(비밀값) ──', 'password = "app-password"', '[signup]'):
            self.assertIn(kept, text)
        # 더한 줄은 그 계정의 마지막 값 바로 뒤에 들어간다(다음 표 앞의 주석 뒤로 가지 않는다)
        self.assertLess(text.index('passkey_only = true'), text.index('[[users]]\nname = "lee"'))
        first = text
        configfile.set_user(self.path, 'lee', {'email': 'lee@example.org'})
        text = self.path.read_text(encoding='utf-8')
        self.assertIn('password = "plain-password"\nemail = "lee@example.org"\n\n# ── 메일(비밀값) ──\n[mail]', text)
        self.assertEqual(tomllib.loads(text)['mail'], {'username': 'bot@gmail.com', 'password': 'app-password'})
        backup = self.folder / 'config.toml.bak'
        self.assertEqual(backup.read_text(encoding='utf-8'), first)                                         # 바꾸기 바로 전 파일을 한 벌 남긴다
        self.assertEqual((self.path.stat().st_mode & 0o777, backup.stat().st_mode & 0o777), (0o600, 0o600))
        self.assertEqual(sorted(path.name for path in self.folder.iterdir()), ['config.toml', 'config.toml.bak'])       # 임시 파일이 남지 않는다
        configfile.set_user(self.path, 'kim', {'passkey_only': None, 'nothing_here': None})                 # 없는 키를 지우는 것은 그냥 넘어간다
        self.assertNotIn('passkey_only', self.path.read_text(encoding='utf-8'))
        self.assertEqual(backup.read_text(encoding='utf-8'), text)

    def test_bad_values_and_unknown_accounts_are_refused_without_touching_the_file(self):
        original = CONFIG.format(hash=HASH)
        self.path.write_text(original, encoding='utf-8')
        for name, values in (('kim', {'email': 'a@b.c\n[mail]'}), ('kim', {'email': 'tab\there'}), ('nobody', {'email': 'x@example.org'})):
            with self.assertRaises(configfile.ConfigError):
                configfile.set_user(self.path, name, values)
        self.assertEqual((self.path.read_text(encoding='utf-8'), (self.folder / 'config.toml.bak').exists()), (original, False))
        tricky = 'a "quoted" \\ back\\slash 한글'
        configfile.set_user(self.path, 'kim', {'email': tricky})
        self.assertEqual(self.entry('kim')['email'], tricky)

    def test_last_block_without_trailing_newline_and_a_commented_header(self):
        self.path.write_text('[llm]\nmodel = "hai"\n\n[[users]]  # 첫 계정\nname = "kim"\npassword = "x"\n\n[[users]]\nname = "lee"\npassword = "y"', encoding='utf-8')
        configfile.set_user(self.path, 'lee', {'email': 'lee@example.org'})
        configfile.set_user(self.path, 'kim', {'email': 'kim@example.org'})
        self.assertEqual((self.entry('lee'), self.entry('kim')['email']), ({'name': 'lee', 'password': 'y', 'email': 'lee@example.org'}, 'kim@example.org'))
        self.assertIn('[[users]]  # 첫 계정', self.path.read_text(encoding='utf-8'))


class GeoTests(unittest.TestCase):
    def test_korean_region_names(self):
        for english, korean in (('Seoul', '서울'), ('Busan', '부산'), ('Gyeonggi-do', '경기'), ('Gangwon-do', '강원'), ('Gangwon State', '강원'),
                                ('Jeju-do', '제주'), ('Sejong-si', '세종'), ('Chungcheongbuk-do', '충북'), ('Chungcheongnam-do', '충남'),
                                ('North Chungcheong', '충북'), ('South Jeolla', '전남'), ('Jeollabuk-do', '전북'), ('Jeonbuk State', '전북'),
                                ('Gyeongsangbuk-do', '경북'), ('Gyeongsangnam-do', '경남'), ('Incheon', '인천'), ('Daejeon', '대전'), ('Ulsan', '울산'),
                                ('Tokyo', 'Tokyo'), ('', '')):
            self.assertEqual(geo._region(english), korean, english)

    def test_without_a_database_only_private_addresses_are_named(self):
        places = geo.Places(None)
        self.assertEqual(places('8.8.8.8'), '')                                       # DB 가 없으면 빈 글
        self.assertEqual([places.lookup(ip) for ip in ('10.1.2.3', '192.168.0.9', '127.0.0.1', '100.64.3.4', '::1', 'testclient', '8.8.8.8')],
                         ['내부망', '내부망', '내부망', '내부망', '내부망', '', ''])
        self.assertEqual(geo.Places(self.id() + '-없는-파일.mmdb')('10.0.0.1'), '')


class AccountTests(unittest.TestCase):
    """설정 파일(임시)을 읽어 띄운 서버. kim 은 관리자(설정 파일, 해시와 메일 주소), lee 는 설정 파일의 평문 계정(메일 주소 없음)."""

    def setUp(self):
        self.folder = Path(tempfile.mkdtemp(prefix='rndchat-test-'))
        self.addCleanup(shutil.rmtree, self.folder, True)
        self.config = self.folder / 'config.toml'
        self.config.write_text(CONFIG.format(hash=HASH), encoding='utf-8')
        self.config.chmod(0o600)
        self.sent, self.attached = [], []
        self.addCleanup(setattr, mailer, 'send', mailer.send)
        mailer.send = lambda mail, to, subject, page, plain, **more: (self.sent.append((to, subject, page, plain)), self.attached.append(more.get("attachments") or []))
        self.usage = {}

        async def runner(messages, listener, local=None):
            await listener({'type': 'answer', 'text': '답입니다', 'stopped': ''})
            return agent.Outcome('답입니다', messages, 1, usage=dict(self.usage))
        self.runner = runner
        self.start()

    def start(self, **changes):
        """설정 파일을 다시 읽어 서버를 새로 띄운다(changes: 설정에서 바꿀 것)."""
        self.settings = Settings.load(self.config)
        if changes:
            self.settings = dataclasses.replace(self.settings, **changes)
        self.users = auth.Users(list(self.settings.users))
        self.throttle = auth.Throttle(limit=3)
        self.app = web.create_app(self.settings, self.users, runner=self.runner, throttle=self.throttle)
        return self.app

    def client(self, user=None, password=None, cookie=None):
        client = TestClient(self.app, base_url='http://localhost', follow_redirects=False)
        if cookie:
            client.cookies.set(web.guard.COOKIE, cookie)
        if user:
            self.assertEqual(self.login(user, password, client), '/')
        return client

    def login(self, user, password=None, client=None):
        client = client or TestClient(self.app, base_url='http://localhost', follow_redirects=False)
        return client.post('/login', data={'username': user, 'password': password or PASSWORDS[user]}, headers=ORIGIN).headers['location']

    def act(self, client, **body):
        return client.post('/api/account', json=body, headers=API)

    def admin(self, client, name, action):
        return client.post('/api/accounts', json={'name': name, 'action': action}, headers=API)

    def entry(self, name):
        return next(user for user in tomllib.loads(self.config.read_text(encoding='utf-8'))['users'] if user['name'] == name)

    def database(self):
        return storage.Database(Path(self.settings.data_dir) / 'chat.sqlite3')

    def member(self, name='park', email='park@example.org'):
        """회원가입 신청 → 관리자 승인으로 계정을 하나 만든다."""
        guest = self.client()
        self.assertEqual(guest.post('/api/signup', json={'username': name, 'email': email, 'password': PASSWORDS['park']}, headers=API).json(), {'ok': True, 'verify': True})
        self.assertEqual(guest.post('/api/signup', json={'username': name, 'code': self.sent[-1][1].rsplit(' ', 1)[1]}, headers=API).json(), {'ok': True})
        kim = self.client('kim')
        self.assertEqual([entry['name'] for entry in self.admin(kim, name, 'approve').json()['active'] if entry['name'] == name], [name])
        self.sent.clear()
        return self.client(name, PASSWORDS['park'])

    def mailed(self, pattern):
        """마지막 메일에서 pattern 의 첫 묶음을 꺼낸다."""
        found = re.search(pattern, self.sent[-1][3])
        self.assertIsNotNone(found, self.sent[-1][3])
        return found.group(1)

    # ── 비밀번호 바꾸기 ──
    def test_a_config_account_changes_its_password_in_the_config_file(self):
        here, there = self.client('kim'), self.client('kim')
        before = self.config.read_text(encoding='utf-8')
        for body, field in (({'current': 'wrong', 'password': 'new password 1'}, 'current'), ({'current': PASSWORD, 'password': 'short'}, 'password'),
                            ({'current': PASSWORD, 'password': 'KIM'}, 'password'), ({'current': PASSWORD, 'password': PASSWORD}, 'password')):
            response = self.act(here, action='password', **body)
            self.assertEqual((response.status_code, response.json()['field']), (400, field), body)
        self.assertEqual(self.config.read_text(encoding='utf-8'), before)
        self.assertEqual(here.post('/api/account', json={'action': 'password', 'current': PASSWORD, 'password': 'new password 1'}, headers=ORIGIN).status_code, 403)
        changed = self.act(here, action='password', current=PASSWORD, password='new password 1')
        self.assertEqual((changed.status_code, changed.json()['name'], web.guard.COOKIE in changed.headers.get('set-cookie', '')), (200, 'kim', True))
        # 바꾼 사람은 새 로그인으로 그대로 남고, 다른 곳의 로그인은 끊긴다
        self.assertEqual((here.get('/api/me').status_code, there.get('/api/me').status_code), (200, 401))
        stored = self.entry('kim')['password_hash']
        self.assertTrue(stored.startswith('scrypt$') and stored != HASH and auth._check_hash('new password 1', stored))
        text = self.config.read_text(encoding='utf-8')
        self.assertTrue('# 신청을 검토하는 사람' in text and '# ── 메일(비밀값) ──' in text and 'new password 1' not in text)
        self.assertEqual(((self.folder / 'config.toml.bak').read_text(encoding='utf-8'), self.config.stat().st_mode & 0o777), (before, 0o600))
        self.assertEqual((self.login('kim'), self.login('kim', 'new password 1')), ('/login?error=1', '/'))
        # 서버를 다시 띄우면 설정 파일의 새 해시를 읽고, 바꾼 사람의 로그인은 이어진다
        cookie = here.cookies.get(web.guard.COOKIE)
        self.start()
        self.assertEqual(self.client(cookie=cookie).get('/api/me').json()['name'], 'kim')
        self.assertEqual((self.login('kim'), self.login('kim', 'new password 1')), ('/login?error=1', '/'))
        # 평문으로 적혀 있던 계정은 해시로 바뀌고 평문 줄은 지워진다
        lee = self.client('lee')
        self.assertEqual(self.act(lee, action='password', current='plain-password', password='lee new password').status_code, 200)
        self.assertEqual(sorted(self.entry('lee')), ['name', 'password_hash'])
        self.assertEqual(self.login('lee', 'lee new password'), '/')

    def test_wrong_current_passwords_are_throttled(self):
        kim = self.client('kim')
        self.assertEqual([self.act(kim, action='password', current='wrong', password='new password 1').status_code for _ in range(3)], [400] * 3)
        locked = self.act(kim, action='password', current=PASSWORD, password='new password 1')
        self.assertEqual(locked.status_code, 429)                                      # 맞는 비밀번호여도 잠긴 동안은 받지 않는다
        self.assertEqual(self.entry('kim')['password_hash'], HASH)
        self.assertEqual(self.client('lee').get('/api/me').status_code, 200)          # 다른 계정은 상관없다

    def test_a_signup_account_changes_its_password_in_the_database(self):
        park = self.member()
        other = self.client('park', PASSWORDS['park'])
        before = self.config.read_text(encoding='utf-8')
        self.assertEqual(self.act(park, action='password', current=PASSWORDS['park'], password='park new password').status_code, 200)
        self.assertEqual((park.get('/api/me').status_code, other.get('/api/me').status_code, self.config.read_text(encoding='utf-8')), (200, 401, before))
        stored = next(account for account in self.database().accounts() if account['name'] == 'park')['password_hash']
        self.assertTrue(auth._check_hash('park new password', stored))
        self.assertEqual((self.login('park', PASSWORDS['park']), self.login('park', 'park new password')), ('/login?error=1', '/'))
        self.start()
        self.assertEqual(self.login('park', 'park new password'), '/')

    # ── 메일 주소 바꾸기 ──
    def test_a_new_email_address_is_confirmed_by_a_code_sent_to_it(self):
        clock = Later(self)
        kim = self.client('kim')
        for address, status in (('not-mail', 400), ('a@b.c, evil@example.org', 400), ('KIM@example.org', 400)):
            self.assertEqual(self.act(kim, action='email_code', email=address).status_code, status, address)
        asked = self.act(kim, action='email_code', email='new@example.org')
        self.assertEqual((asked.status_code, asked.json()['pending_email'], asked.json()['email']), (200, 'new@example.org', 'kim@example.org'))
        self.assertEqual((len(self.sent), self.sent[-1][0]), (1, 'new@example.org'))                     # 새 주소로 간다
        code = self.mailed(r'(\d{6})')
        self.assertIn(code, self.sent[-1][1])
        self.assertEqual(self.act(kim, action='email_code', email='new@example.org').status_code, 429)  # 곧바로 또 보내지 않는다
        wrong = f'{(int(code) + 1) % 10 ** 6:06d}'
        self.assertEqual([self.act(kim, action='email_confirm', code=wrong).json()['field'] for _ in range(5)], ['code'] * 5)
        self.assertEqual(self.act(kim, action='email_confirm', code=code).status_code, 400)            # 다섯 번 틀리면 맞는 코드도 소용없다
        self.assertEqual(self.entry('kim')['email'], 'kim@example.org')
        self.assertEqual(self.act(kim, action='email_code', email='new@example.org').status_code, 429)  # 버린 코드가 보낸 횟수를 지우지 않는다
        clock.offset += 61
        self.assertEqual(self.act(kim, action='email_code', email='new@example.org').status_code, 200)
        clock.offset += CODE_EXPIRY + 1
        self.assertEqual(self.act(kim, action='email_confirm', code=self.mailed(r'(\d{6})')).status_code, 400)   # 10분이 지나면 만료
        self.act(kim, action='email_code', email='new@example.org')
        done = self.act(kim, action='email_confirm', code=self.mailed(r'(\d{6})'))
        self.assertEqual((done.status_code, done.json()['email'], done.json()['pending_email']), (200, 'new@example.org', ''))
        self.assertEqual((self.entry('kim')['email'], kim.get('/api/account').json()['email']), ('new@example.org', 'new@example.org'))
        self.assertEqual(self.act(kim, action='email_confirm', code='000000').status_code, 400)
        # 바뀐 주소가 바로 쓰인다: 비밀번호 찾기는 새 주소로 찾고 새 주소로 보낸다
        self.sent.clear()
        self.client().post('/api/reset', json={'name': 'new@example.org'}, headers=API)
        self.assertEqual([to for to, *_ in self.sent], ['new@example.org'])

    def test_email_codes_are_limited_per_hour(self):
        clock = Later(self)
        lee = self.client('lee')                                                       # 메일 주소가 없던 설정 파일의 계정
        results = []
        for number in range(6):
            results.append(self.act(lee, action='email_code', email=f'lee{number}@example.org').status_code)
            clock.offset += 61
        self.assertEqual(results, [200] * 5 + [429])
        clock.offset += 3600
        self.assertEqual(self.act(lee, action='email_code', email='lee@example.org').status_code, 200)
        self.assertEqual(self.act(lee, action='email_confirm', code=self.mailed(r'(\d{6})')).json()['email'], 'lee@example.org')
        self.assertEqual(self.entry('lee'), {'name': 'lee', 'password': 'plain-password', 'email': 'lee@example.org'})

    def test_a_signup_account_email_change_is_kept_in_the_database(self):
        park = self.member()
        self.act(park, action='email_code', email='park2@example.org')
        self.assertEqual(self.act(park, action='email_confirm', code=self.mailed(r'(\d{6})')).json()['verified'], True)
        account = next(account for account in self.database().accounts() if account['name'] == 'park')
        self.assertEqual((account['email'], account['verified'] > 0), ('park2@example.org', True))
        self.start(mail=Mail())                                                        # 메일 설정이 없으면 확인할 수 없다
        park = self.client('park', PASSWORDS['park'])
        self.assertEqual((self.act(park, action='email_code', email='x@example.org').status_code, park.get('/api/account').json()['mail_ready']), (400, False))

    # ── 메일 받기 끄기 ──
    def test_turning_mail_off_stops_task_mail(self):
        app = self.start(briefing=Briefing(enabled=True, app_url='https://rnd.test'))
        kim = self.client('kim')
        task = tasks.clean({'what': '양자 과제 공고', 'mail': True})
        self.database().save_task('kim', task)
        off = self.act(kim, action='mail', on=False)
        self.assertEqual((off.json()['mail'], kim.get('/api/assistant').json()['mail']), (False, False))
        asyncio.run(web.taskrun.run_task(app.state.site, 'kim', task['id'], '2026-11-30', force=True))
        self.assertEqual(self.sent, [])
        self.assertEqual(self.act(kim, action='mail', on=True).json()['mail'], True)
        self.usage = {'prompt_tokens': 70, 'completion_tokens': 7}
        asyncio.run(web.taskrun.run_task(app.state.site, 'kim', task['id'], '2026-12-01', force=True))
        self.assertEqual([(to, subject) for to, subject, *_ in self.sent], [('kim@example.org', '양자 과제 공고 · 12월 1일')])
        today = self.database().usage('2000-01-01', 'kim')[0]
        self.assertEqual((today['runs'], today['mails'], today['prompt_tokens'], today['completion_tokens']), (2, 1, 70, 7))

    # ── 비밀번호 찾기 ──
    def test_password_reset_by_mail(self):
        clock = Later(self)
        guest, kim = self.client(), self.client('kim')
        self.assertEqual((guest.get('/reset').status_code, 'href="/reset"' in guest.get('/login').text), (200, True))
        ask = lambda body, headers=API: guest.post('/api/reset', json=body, headers=headers)
        self.assertEqual((ask({'name': 'kim'}, headers=ORIGIN).status_code, ask([1, 2]).status_code), (403, 400))
        self.assertEqual((ask({'name': 'nobody'}).json(), ask({'name': 'lee'}).json(), self.sent), ({'ok': True}, {'ok': True}, []))    # 없는 계정·주소 없는 계정도 같은 답
        self.assertEqual(ask({'name': 'kim'}).json(), {'ok': True})
        self.assertEqual(self.sent[-1][0], 'kim@example.org')
        first = self.mailed(r'https://rnd\.test/reset\?token=([\w-]+)')
        self.assertEqual(ask({'name': 'KIM@Example.org'}).json(), {'ok': True})       # 메일 주소로도 찾는다(대소문자 무관)
        second = self.mailed(r'https://rnd\.test/reset\?token=([\w-]+)')
        self.assertEqual(ask({'token': first, 'password': 'short'}).json()['field'], 'password')
        self.assertEqual(ask({'token': 'made-up', 'password': 'brand new password'}).status_code, 400)
        self.assertEqual(ask({'token': first, 'password': 'brand new password'}).json(), {'ok': True})
        self.assertTrue(auth._check_hash('brand new password', self.entry('kim')['password_hash']))
        self.assertEqual((kim.get('/api/me').status_code, self.login('kim'), self.login('kim', 'brand new password')), (401, '/login?error=1', '/'))
        self.assertEqual((ask({'token': first, 'password': 'another password'}).status_code,            # 링크는 한 번만
                          ask({'token': second, 'password': 'another password'}).status_code), (400, 400))     # 바뀌면 먼저 보낸 링크도 끝
        ask({'name': 'kim'})
        late = self.mailed(r'token=([\w-]+)')
        clock.offset += 1801
        self.assertEqual(ask({'token': late, 'password': 'another password'}).status_code, 400)       # 30분이 지나면 만료
        self.assertEqual(self.login('kim', 'brand new password'), '/')

    def test_password_reset_requests_are_limited(self):
        guest = self.client()
        self.assertEqual([guest.post('/api/reset', json={'name': 'kim'}, headers=API).status_code for _ in range(6)], [200] * 5 + [429])
        self.assertEqual(len(self.sent), 3)                                            # 한 계정에는 한 시간에 3통까지(답은 같다)
        # 접속 주소를 바꿔 가며 보내도 그 계정으로 가는 메일은 늘지 않는다
        self.start(web=dataclasses.replace(self.settings.web, trust_forwarded=True))
        self.sent.clear()
        tunnel = TestClient(self.app, base_url='http://localhost', follow_redirects=False, client=('127.0.0.1', 50000))
        answers = [tunnel.post('/api/reset', json={'name': 'kim'}, headers={**API, 'cf-connecting-ip': f'2001:db8:{number:x}::1'}).status_code for number in range(8)]
        self.assertEqual((answers, len(self.sent)), ([200] * 8, 3))
        self.start(mail=Mail())                                                        # 메일 설정이 없으면 비밀번호 찾기도 없다
        guest = self.client()
        self.assertEqual((guest.get('/reset').status_code, guest.post('/api/reset', json={'name': 'kim'}, headers=API).status_code,
                          'href="/reset"' in guest.get('/login').text), (404, 404, False))

    def test_config_accounts_cannot_be_reset_without_a_config_file(self):
        self.start(config='')                                                          # 설정 파일 없이 띄운 서버: 고쳐 쓸 곳이 없다
        guest, kim = self.client(), self.client('kim')
        self.assertEqual((guest.post('/api/reset', json={'name': 'kim'}, headers=API).json(), self.sent), ({'ok': True}, []))
        self.assertEqual(self.admin(kim, 'kim', 'reset').status_code, 400)
        refused = self.act(kim, action='password', current=PASSWORD, password='new password 1')
        self.assertEqual((refused.status_code, '설정 파일' in refused.json()['error'], self.entry('kim')['password_hash']), (500, True, HASH))
        self.assertEqual(self.login('kim'), '/')

    def test_a_removed_account_leaves_no_usable_reset_link(self):
        self.member()
        guest, kim = self.client(), self.client('kim')
        guest.post('/api/reset', json={'name': 'park'}, headers=API)
        token = self.mailed(r'token=([\w-]+)')
        self.admin(kim, 'park', 'remove')
        self.member()                                                                  # 같은 아이디로 다시 가입한 사람
        self.assertEqual(guest.post('/api/reset', json={'token': token, 'password': 'taken over'}, headers=API).status_code, 400)
        self.assertEqual(self.login('park', PASSWORDS['park']), '/')

    def test_signup_waiting_cannot_be_overwritten_by_another_ip_and_email(self):
        self.start(web=dataclasses.replace(self.settings.web, trust_forwarded=True))
        tunnel = TestClient(self.app, base_url='http://localhost', follow_redirects=False, client=('127.0.0.1', 50000))
        first = tunnel.post('/api/signup', json={'username': 'newbie', 'email': 'first@example.org', 'password': 'first password'},
                            headers={**API, 'cf-connecting-ip': '2001:db8:1::1'})
        self.assertEqual(first.status_code, 200)
        other = tunnel.post('/api/signup', json={'username': 'newbie', 'email': 'other@example.org', 'password': 'other password'},
                            headers={**API, 'cf-connecting-ip': '2001:db8:2::1'})
        self.assertEqual((other.status_code, other.json()['field']), (409, 'username'))
        same_ip = tunnel.post('/api/signup', json={'username': 'newbie', 'email': 'typo@example.org', 'password': 'first password'},
                              headers={**API, 'cf-connecting-ip': '2001:db8:1::1'})
        self.assertEqual(same_ip.status_code, 200)
        same_email = tunnel.post('/api/signup', json={'username': 'newbie', 'email': 'typo@example.org', 'password': 'first password'},
                                 headers={**API, 'cf-connecting-ip': '2001:db8:3::1'})
        self.assertEqual(same_email.status_code, 200)

    def test_reset_link_refuses_wildcard_allowed_hosts_without_app_url(self):
        from starlette.requests import Request
        from chat.web import members
        self.start(briefing=Briefing(enabled=True, app_url=''),
                   web=dataclasses.replace(self.settings.web, allowed_hosts=('*',)))
        site = self.app.state.site
        request = Request({'type': 'http', 'method': 'POST', 'scheme': 'https', 'path': '/api/reset',
                           'headers': [(b'host', b'evil.example')], 'client': ('127.0.0.1', 50000), 'app': self.app})
        self.assertIsNone(members.reset_link(site, 'kim', request))
        self.assertEqual(site.reset_tokens, {})

    # ── 패스키로만 로그인 ──
    def test_passkey_only_refuses_passwords_until_the_last_passkey_is_removed(self):
        park, lee = self.member(), self.client('lee')
        guest, kim = self.client(), self.client('kim')
        self.assertEqual(self.act(kim, action='passkey_only', on=True).status_code, 400)                # 패스키가 없으면 켤 수 없다
        guest.post('/api/reset', json={'name': 'kim'}, headers=API)
        early = self.mailed(r'token=([\w-]+)')
        self.database().add_passkey('cred-1', 'kim', b'public', 0, 'Mac', time.time())
        on = self.act(kim, action='passkey_only', on=True).json()
        self.assertEqual((on['passkey_only'], [key['name'] for key in on['passkeys']], 'public_key' in str(on)), (True, ['Mac'], False))
        self.assertEqual(self.entry('kim')['passkey_only'], True)
        self.assertEqual((self.login('kim'), kim.get('/api/me').status_code), ('/login?error=1', 200))   # 비밀번호가 맞아도 안 되고, 있던 로그인은 그대로
        # 메일만으로 비밀번호를 되살릴 수 없다: 새 링크를 보내지 않고, 먼저 보낸 링크도 받지 않는다
        self.sent.clear()
        self.assertEqual(guest.post('/api/reset', json={'name': 'kim'}, headers=API).json(), {'ok': True})
        self.assertEqual(self.sent, [])
        self.assertEqual(guest.post('/api/reset', json={'token': early, 'password': 'brand new password'}, headers=API).status_code, 400)
        self.assertEqual(self.admin(kim, 'kim', 'reset').status_code, 400)
        self.assertEqual((self.act(lee, action='passkey_only', on=True).status_code, self.act(park, action='passkey_only', on=True).status_code), (400, 400))
        self.start()                                                                   # 다시 띄워도 설정 파일에서 읽는다
        kim = self.client(cookie=kim.cookies.get(web.guard.COOKIE))
        self.assertEqual((self.login('kim'), kim.get('/api/account').json()['passkey_only']), ('/login?error=1', True))
        self.assertEqual(self.act(kim, action='passkey_remove', id='nope').status_code, 404)
        removed = self.act(kim, action='passkey_remove', id='cred-1').json()
        self.assertEqual((removed['passkey_only'], removed['passkeys'], 'passkey_only' in self.entry('kim')), (False, [], False))
        self.assertEqual(self.login('kim'), '/')                                       # 들어올 길이 없어지지 않게 비밀번호 로그인이 되살아난다

    def test_passkeys_of_others_cannot_be_removed(self):
        self.database().add_passkey('cred-k', 'kim', b'public', 0, 'Mac', time.time())
        lee = self.client('lee')
        self.assertEqual(self.act(lee, action='passkey_remove', id='cred-k').status_code, 404)
        self.assertEqual(len(self.database().passkeys('kim')), 1)

    def test_passkeys_can_be_renamed_by_their_owner_only(self):
        self.database().add_passkey('cred-k', 'kim', b'public', 0, 'Mac', time.time())
        kim, lee = self.client('kim'), self.client('lee')
        renamed = self.act(kim, action='passkey_rename', id='cred-k', name='  회사   맥북  ').json()
        self.assertEqual(([key['name'] for key in renamed['passkeys']], renamed['name']), (['회사 맥북'], 'kim'))      # 계정 정보를 그대로 돌려준다
        for name in ('', '   ', 'x' * 41, None):
            self.assertEqual(self.act(kim, action='passkey_rename', id='cred-k', name=name).status_code, 400)
        self.assertEqual(self.act(kim, action='passkey_rename', id='cred-k', name='가' * 40).status_code, 200)
        self.assertEqual((self.act(kim, action='passkey_rename', id='nope', name='a').status_code,
                          self.act(lee, action='passkey_rename', id='cred-k', name='남의 것').status_code), (404, 404))
        self.assertEqual(self.database().passkeys('kim')[0]['name'], '가' * 40)

    # ── 패스키 API ──
    def test_passkey_requests_are_checked_and_failed_logins_count_toward_the_ip_lock(self):
        guest = self.client()
        ask = lambda body, client=guest, headers=API: client.post('/api/passkey', json=body, headers=headers)
        self.assertEqual((ask({'step': 'options'}).status_code, ask({'step': 'finish'}).status_code), (401, 401))       # 등록은 로그인한 사람만
        self.assertEqual((ask({'step': 'login_options'}, headers=ORIGIN).status_code, ask({'step': 'nonsense'}).status_code), (403, 401))
        offered = ask({'step': 'login_options'}).json()
        self.assertEqual((len(offered['token']) > 20, offered['options']['rpId'], offered['options']['userVerification'], offered['options'].get('allowCredentials', [])),
                         (True, 'localhost', 'required', []))
        self.assertTrue(offered['options']['challenge'])
        self.assertEqual(ask({'step': 'login', 'token': offered['token'], 'credential': {'id': 'nope'}}).status_code, 400)
        self.assertEqual(ask({'step': 'login', 'token': offered['token'], 'credential': 'garbage'}).status_code, 400)        # 확인 하나는 한 번만 쓴다
        statuses = [ask({'step': 'login', 'token': 'made-up', 'credential': {}}).status_code for _ in range(12)]
        self.assertEqual((statuses[:10], statuses[-1]), ([400] * 10, 429))             # 실패는 접속 IP 의 잠금에 센다(한도 3×4)
        self.assertEqual(ask({'step': 'login_options'}).status_code, 429)
        self.assertEqual(self.login('kim'), '/login?error=locked')                     # 같은 IP 의 비밀번호 로그인도 잠긴다

    def test_a_real_passkey_registers_and_logs_in(self):
        kim, device = self.client('kim'), Authenticator()
        ask = lambda body, client=kim: client.post('/api/passkey', json=body, headers=API)
        options = ask({'step': 'options'}).json()['options']
        self.assertEqual((options['rp']['id'], options['user']['name'], options['authenticatorSelection']['residentKey'],
                          options['authenticatorSelection']['userVerification']), ('localhost', 'kim', 'required', 'required'))
        self.assertEqual(ask({'step': 'finish', 'credential': device.register(options, origin='http://evil.test')}).status_code, 400)   # 다른 사이트에서 만든 것
        self.assertEqual(ask({'step': 'finish', 'credential': device.register(options)}).status_code, 400)        # 확인은 한 번만(앞에서 썼다)
        options = ask({'step': 'options'}).json()['options']
        added = ask({'step': 'finish', 'name': 'YubiKey', 'credential': device.register(options)})
        self.assertEqual((added.status_code, [key['name'] for key in added.json()['passkeys']]), (200, ['YubiKey']))
        stored = self.database().passkeys('kim')[0]
        self.assertEqual((stored['id'], stored['sign_count']), (b64(device.id), 0))
        # 한 번 등록한 패스키는 다음 등록에서 빼 달라고 알리고, 같은 것을 다시(남이) 등록하지 못한다
        options = ask({'step': 'options'}).json()['options']
        self.assertEqual([entry['id'] for entry in options['excludeCredentials']], [b64(device.id)])
        lee = self.client('lee')
        theirs = ask({'step': 'options'}, client=lee).json()['options']
        self.assertEqual(ask({'step': 'finish', 'credential': device.register(theirs)}, client=lee).status_code, 409)
        self.assertEqual([key['user'] for key in self.database().passkeys('kim')], ['kim'])
        # 로그인하지 않은 사람이 패스키로 들어온다
        guest = self.client()
        offered = ask({'step': 'login_options'}, client=guest).json()
        for _ in range(2100):                                                          # 남이 확인 값을 쏟아 받아 가도 먼저 받은 것이 밀려나지 않는다
            ask({'step': 'login_options'}, client=guest)
        assertion = device.sign(offered['options'], user_handle=options['user']['id'])
        signed = ask({'step': 'login', 'token': offered['token'], 'credential': assertion}, client=guest)
        self.assertEqual((signed.status_code, web.guard.COOKIE in signed.headers.get('set-cookie', '')), (200, True))
        self.assertEqual(guest.get('/api/me').json()['name'], 'kim')
        self.assertEqual(ask({'step': 'login', 'token': offered['token'], 'credential': assertion}, client=self.client()).status_code, 400)      # 쓴 확인 값은 다시 못 쓴다
        self.assertEqual(ask({'step': 'login', 'token': offered['token'][:-2] + 'AA', 'credential': assertion}, client=self.client()).status_code, 400)
        stored = self.database().passkey(b64(device.id))
        self.assertEqual((stored['sign_count'], stored['used'] > 0), (1, True))
        # 같은 서명을 다시 쓰거나, 다른 사이트의 서명이거나, 다른 열쇠로 서명하면 받지 않는다
        offered = ask({'step': 'login_options'}, client=self.client()).json()
        self.assertEqual(ask({'step': 'login', 'token': offered['token'], 'credential': assertion}, client=self.client()).status_code, 400)
        offered = ask({'step': 'login_options'}, client=self.client()).json()
        self.assertEqual(ask({'step': 'login', 'token': offered['token'], 'credential': device.sign(offered['options'], origin='http://evil.test')},
                             client=self.client()).status_code, 400)
        impostor = Authenticator()
        impostor.id = device.id
        offered = ask({'step': 'login_options'}, client=self.client()).json()
        self.assertEqual(ask({'step': 'login', 'token': offered['token'], 'credential': impostor.sign(offered['options'])}, client=self.client()).status_code, 400)
        # 패스키로만 들어오게 해도 패스키 로그인은 된다
        self.assertEqual(self.act(kim, action='passkey_only', on=True).json()['passkey_only'], True)
        offered = ask({'step': 'login_options'}, client=self.client()).json()
        self.assertEqual(ask({'step': 'login', 'token': offered['token'], 'credential': device.sign(offered['options'])}, client=self.client()).status_code, 200)
        self.assertEqual(self.login('kim'), '/login?error=1')

    # ── 계정 지우기 ──
    def test_a_signup_account_can_delete_itself_but_a_config_account_cannot(self):
        park, kim = self.member(), self.client('kim')
        self.database().save('park', {'id': 'c1', 'title': '남긴 대화', 'messages': [], 'updated': 1.0})
        self.assertEqual((park.get('/api/account').json()['deletable'], kim.get('/api/account').json()['deletable']), (True, False))
        self.assertEqual(self.act(park, action='delete', password='wrong').json()['field'], 'current')
        gone = self.act(park, action='delete', password=PASSWORDS['park'])
        self.assertEqual((gone.json(), 'rnd_session=""' in gone.headers['set-cookie'] or 'Max-Age=0' in gone.headers['set-cookie']), ({'ok': True}, True))
        database = self.database()
        self.assertEqual((database.conversations().get('park'), [account['name'] for account in database.accounts()], self.login('park', PASSWORDS['park'])),
                         (None, [], '/login?error=1'))
        self.assertEqual((self.act(kim, action='delete', password=PASSWORD).status_code, kim.get('/api/me').status_code), (400, 200))

    # ── 관리 화면 ──
    def test_the_admin_sees_people_usage_and_visits_and_can_suspend_resume_and_reset(self):
        self.addCleanup(setattr, geo.Places, '__call__', geo.Places.__call__)
        geo.Places.__call__ = lambda places, ip: '서울 Seoul'
        park = self.member()
        self.usage = {'prompt_tokens': 120, 'completion_tokens': 30}
        response = park.post('/api/chat', json={'message': '양자 과제 찾아줘'}, headers=API)
        self.assertIn('"done"', response.text)
        self.database().save('park', {'id': 'c1', 'title': '남긴 대화', 'messages': [], 'updated': 1.0})
        kim, lee = self.client('kim'), self.client('lee')
        self.assertEqual((lee.get('/api/accounts').status_code, lee.get('/api/accounts?name=park').status_code, self.admin(lee, 'park', 'suspend').status_code),
                         (404, 404, 404))
        listing = kim.get('/api/accounts').json()
        people = {entry['name']: entry for entry in listing['people']}
        self.assertEqual(list(people), ['kim', 'lee', 'park'])
        self.assertEqual((people['kim']['kind'], people['kim']['verified'], people['kim']['email'], people['lee']['email']), ('config', True, 'kim@example.org', ''))
        mine = people['park']
        self.assertEqual((mine['kind'], mine['status'], mine['email'], mine['verified'], mine['passkeys'], mine['passkey_only'], mine['files']),
                         ('signup', 'active', 'park@example.org', True, 0, False, 0))      # 가입할 때 메일 주소를 확인했다
        self.assertEqual((mine['last']['place'], mine['last']['ip'], mine['last']['agent'], mine['last']['hits'] >= 1), ('서울 Seoul', 'testclient', 'testclient', True))
        self.assertEqual((mine['today']['questions'], mine['today']['prompt_tokens'], mine['today']['completion_tokens'], mine['month']['questions']), (1, 120, 30, 1))
        self.assertEqual((people['lee']['today']['questions'], listing['credit'], listing['located'], 'password_hash' in str(listing)), (0, geo.CREDIT, False, False))
        detail = kim.get('/api/accounts', params={'name': 'park'}).json()
        self.assertEqual(([visit['place'] for visit in detail['visits']], [(row['questions'], row['prompt_tokens']) for row in detail['usage']]), (['서울 Seoul'], [(1, 120)]))
        # 정지: 로그인과 있던 세션이 막히고, 남긴 것은 그대로
        suspended = self.admin(kim, 'park', 'suspend').json()
        self.assertEqual(([entry['name'] for entry in suspended['active']], {entry['name']: entry['status'] for entry in suspended['people']}['park']), ([], 'suspended'))
        self.assertEqual((park.get('/api/me').status_code, self.login('park', PASSWORDS['park']), self.admin(kim, 'park', 'suspend').status_code), (401, '/login?error=1', 404))
        self.assertEqual(self.database().conversations()['park']['c1']['title'], '남긴 대화')
        self.sent.clear()
        self.client().post('/api/reset', json={'name': 'park'}, headers=API)
        self.assertEqual(self.sent, [])                                                # 정지된 계정에는 재설정 링크도 가지 않는다
        self.start()                                                                   # 다시 띄워도 정지된 채다
        kim = self.client('kim')
        self.assertEqual(self.login('park', PASSWORDS['park']), '/login?error=1')
        # 해제: 다시 들어올 수 있고, 다시 띄운 뒤라도 메일 주소를 안다
        resumed = self.admin(kim, 'park', 'resume').json()
        self.assertEqual(([entry['name'] for entry in resumed['active']], self.admin(kim, 'park', 'resume').status_code), (['park'], 404))
        self.assertEqual(self.login('park', PASSWORDS['park']), '/')
        # 관리자가 재설정 링크를 보낸다
        self.assertEqual((self.admin(kim, 'nobody', 'reset').status_code, self.admin(kim, 'lee', 'reset').status_code), (400, 400))
        self.assertEqual(self.admin(kim, 'park', 'reset').status_code, 200)
        self.assertEqual(self.sent[-1][0], 'park@example.org')
        token = self.mailed(r'https://rnd\.test/reset\?token=([\w-]+)')
        self.assertEqual(self.client().post('/api/reset', json={'token': token, 'password': 'reset by admin'}, headers=API).json(), {'ok': True})
        self.assertEqual(self.login('park', 'reset by admin'), '/')
        # 정지한 계정도 지울 수 있다. 설정 파일의 계정은 지우거나 정지할 수 없다
        self.admin(kim, 'park', 'suspend')
        removed = self.admin(kim, 'park', 'remove').json()
        self.assertEqual(('park' in [entry['name'] for entry in removed['people']], self.database().conversations().get('park')), (False, None))
        self.assertEqual((self.admin(kim, 'lee', 'suspend').status_code, self.admin(kim, 'kim', 'remove').status_code), (404, 404))

    def test_visits_are_recorded_sparingly_and_old_ones_pruned(self):
        clock = Later(self)
        self.database().visit('kim', '2020-01-01', '10.0.0.1', '내부망', 'Mac · Chrome', 1.0)
        kim = self.client('kim')
        visits = self.database().visits('kim')
        self.assertEqual([(visit['day'], visit['hits']) for visit in visits], [(time.strftime('%Y-%m-%d'), 1)])     # 90일 넘은 기록은 지운다
        kim.get('/api/me')
        self.assertEqual(self.database().visits('kim')[0]['hits'], 1)                  # 10분 안의 요청은 고쳐 적지 않는다
        clock.offset += 601
        kim.get('/api/me')
        self.assertEqual(self.database().visits('kim')[0]['hits'], 2)
        self.assertEqual(web.guard.browser_name('Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0 Safari/537.36'), 'Mac · Chrome')
        self.assertEqual(web.guard.browser_name('Mozilla/5.0 (iPhone; CPU iPhone OS 18_0 like Mac OS X) AppleWebKit/605.1.15 Version/18.0 Mobile/15E148 Safari/604.1'), 'iPhone · Safari')


CODE_EXPIRY = web.members.CODE_SECONDS


class RecoveryCommandTests(unittest.TestCase):
    """서버 터미널에서 비밀번호를 다시 정하고 패스키를 지운다(화면에 들어갈 수 없을 때)."""

    def setUp(self):
        self.folder = Path(tempfile.mkdtemp(prefix='rndchat-test-'))
        self.addCleanup(shutil.rmtree, self.folder, True)
        self.config = self.folder / 'config.toml'
        self.config.write_text(CONFIG.format(hash=HASH).replace('email = "kim@example.org"', 'email = "kim@example.org"\npasskey_only = true'), encoding='utf-8')
        self.database = storage.Database(self.folder / 'data' / 'chat.sqlite3')
        self.typed = []
        import getpass
        self.addCleanup(setattr, getpass, 'getpass', getpass.getpass)
        getpass.getpass = lambda prompt='': self.typed.pop(0)

    def run_command(self, *arguments, typed=()):
        self.typed[:] = list(typed)
        out = io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(out):
            code = accounts.main(['--config', str(self.config), *arguments])
        return code, out.getvalue()

    def entry(self, name):
        return next(user for user in tomllib.loads(self.config.read_text(encoding='utf-8'))['users'] if user['name'] == name)

    def test_password(self):
        self.assertEqual(self.run_command('password', 'kim', typed=['new password 1', 'different 1'])[0], 1)
        self.assertEqual(self.run_command('password', 'kim', typed=['short', 'short'])[0], 1)
        self.assertEqual(self.run_command('password', 'nobody', typed=['new password 1', 'new password 1'])[0], 1)
        self.assertEqual(self.entry('kim')['password_hash'], HASH)
        code, said = self.run_command('password', 'kim', typed=['new password 1', 'new password 1'])
        self.assertTrue(code == 0 and 'systemctl --user restart rnd-chat' in said, said)
        self.assertTrue(auth._check_hash('new password 1', self.entry('kim')['password_hash']))
        self.assertIn('# ── 메일(비밀값) ──', self.config.read_text(encoding='utf-8'))
        self.assertEqual(self.run_command('password', 'lee', typed=['lee password', 'lee password'])[0], 0)
        self.assertEqual(sorted(self.entry('lee')), ['name', 'password_hash'])
        # 가입으로 생긴 계정은 저장소를 고친다. 아직 승인 전인 신청은 계정이 아니다
        self.database.add_account('park', 'park@example.org', HASH, 1.0)
        self.assertEqual(self.run_command('password', 'park', typed=['park password', 'park password'])[0], 1)
        self.database.activate_account('park', 2.0)
        before = self.config.read_text(encoding='utf-8')
        self.assertEqual(self.run_command('password', 'park', typed=['park password', 'park password'])[0], 0)
        stored = next(account for account in self.database.accounts() if account['name'] == 'park')['password_hash']
        self.assertEqual((auth._check_hash('park password', stored), self.config.read_text(encoding='utf-8')), (True, before))

    def test_passkeys_list_and_clear(self):
        self.database.add_passkey('cred-1', 'kim', b'public', 0, 'Mac', time.time())
        self.database.add_passkey('cred-2', 'kim', b'public', 0, '', time.time())
        self.database.add_passkey('cred-3', 'lee', b'public', 0, 'Phone', time.time())
        code, said = self.run_command('passkeys', 'kim')
        self.assertTrue(code == 0 and 'Mac' in said and '(이름 없음)' in said and '패스키 2개(패스키로만 로그인)' in said, said)
        self.assertEqual(len(self.database.passkeys('kim')), 2)
        code, said = self.run_command('--clear', 'passkeys', 'kim')
        self.assertTrue(code == 0 and '2개를 지웠고' in said, said)
        self.assertEqual((self.database.passkeys('kim'), len(self.database.passkeys('lee')), 'passkey_only' in self.entry('kim')), ([], 1, False))
        self.assertTrue(auth.Users(list(Settings.load(self.config).users)).verify('kim', PASSWORD))       # 비밀번호 로그인이 되살아난다
        self.assertEqual(self.run_command('passkeys', 'nobody')[0], 1)


if __name__ == '__main__':
    unittest.main()
