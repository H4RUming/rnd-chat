"""가입 신청을 터미널에서 다룬다(화면의 "계정" 메뉴와 같은 일).

    python -m chat.accounts list              # 기다리는 신청과 등록된 계정
    python -m chat.accounts approve 아이디     # 신청을 승인해 계정으로 등록한다(신청한 사람에게 승인 메일이 간다)
    python -m chat.accounts reject 아이디      # 신청을 거절한다(신청이 지워지고, 알리지 않는다)
    python -m chat.accounts password 아이디    # 비밀번호를 새로 정한다(화면에 들어갈 수 없을 때. 패스키를 잃은 관리자도)
    python -m chat.accounts passkeys 아이디 [--clear]   # 그 계정의 패스키를 보거나 모두 지운다(지우면 비밀번호 로그인이 되살아난다)

승인은 서버를 다시 띄울 필요가 없다: 승인된 계정은 그 사람이 처음 로그인할 때 서버가 알아본다.
password·passkeys 는 돌고 있는 서버가 모르므로 바꾼 뒤 서버를 다시 띄운다(systemctl --user restart rnd-chat).
등록된 계정을 지우는 일(대화·문서까지 함께 지운다)은 돌고 있는 서버가 해야 하므로 화면의 "계정" 메뉴에서 한다.
"""
from __future__ import annotations

import argparse
import getpass
from pathlib import Path
import sys
import time

from . import configfile, mailer, storage
from .auth import Users, hash_password
from .settings import Settings


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog='python -m chat.accounts', description='가입 신청 승인·거절')
    parser.add_argument('--config', type=Path, default=None)
    parser.add_argument('--no-mail', action='store_true', help='승인 메일을 보내지 않는다')
    parser.add_argument('--clear', action='store_true', help='passkeys: 모두 지운다')
    parser.add_argument('action', choices=['list', 'approve', 'reject', 'password', 'passkeys'])
    parser.add_argument('name', nargs='?', default='')
    args = parser.parse_args(argv)
    try:
        settings = Settings.load(args.config)
        users = Users(list(settings.users))
    except ValueError as exc:
        print(f'설정 오류: {exc}', file=sys.stderr)
        return 2
    database = storage.Database(Path(settings.data_dir) / 'chat.sqlite3')
    accounts = database.accounts()
    if args.action == 'list':
        for title, status in (('기다리는 신청', 'pending'), ('등록된 계정', 'active')):
            rows = [account for account in accounts if account['status'] == status]
            print(f'{title} {len(rows)}건')
            for account in rows:
                print(f'  {account["name"]}  {account["email"]}  {time.strftime("%Y-%m-%d %H:%M", time.localtime(account["created"]))}')
        return 0
    if args.action in ('password', 'passkeys'):
        return _recover(args, settings, users, database, accounts)
    account = next((entry for entry in accounts if entry['name'] == args.name), None)
    if account is None or account['status'] != 'pending':
        waiting = ', '.join(entry['name'] for entry in accounts if entry['status'] == 'pending') or '없음'
        print(f'기다리는 신청 가운데 "{args.name}" 이(가) 없습니다. 기다리는 신청: {waiting}', file=sys.stderr)
        return 1
    if args.action == 'reject':
        database.delete_account(account['name'])
        print(f'{account["name"]} 의 신청을 거절했습니다(신청을 지웠고, 신청한 사람에게 알리지 않습니다).')
        return 0
    if users.taken(account['name']):
        print(f'설정 파일의 계정과 이름이 겹쳐 등록할 수 없습니다: {account["name"]}. 거절한 뒤 다른 아이디로 신청받으세요.', file=sys.stderr)
        return 1
    database.activate_account(account['name'], time.time())
    print(f'{account["name"]} 을(를) 등록했습니다. 서버를 다시 띄울 필요 없이 바로 로그인할 수 있습니다.')
    if args.no_mail or not settings.mail.username:
        print('승인 메일은 보내지 않았습니다.' + ('' if args.no_mail else ' ([mail] 설정이 없습니다)'))
        return 0
    try:
        page, plain = mailer.notice('가입이 승인되었습니다', [('아이디', account['name'])], settings.briefing.app_url, '로그인하러 가기')
        mailer.send(settings.mail, account['email'], '가입이 승인되었습니다', page, plain)
        print(f'승인 메일을 보냈습니다: {account["email"]}')
    except Exception as exc:
        print(f'계정은 등록했지만 승인 메일은 보내지 못했습니다: {type(exc).__name__}', file=sys.stderr)
    return 0


def _recover(args: argparse.Namespace, settings: Settings, users: Users, database: storage.Database, accounts: list[dict]) -> int:
    configured = args.name in users.configured
    if not configured and not any(entry['name'] == args.name and entry['status'] != 'pending' for entry in accounts):
        print(f'"{args.name}" 계정이 없습니다.', file=sys.stderr)
        return 1
    config = settings.config or str(Path(__file__).resolve().parent.parent / 'config.toml')
    if args.action == 'passkeys':
        keys = database.passkeys(args.name)
        if not args.clear:
            for key in keys:
                print(f'  {key["name"] or "(이름 없음)"}  등록 {time.strftime("%Y-%m-%d", time.localtime(key["created"]))}')
            print(f'패스키 {len(keys)}개' + ('(패스키로만 로그인)' if args.name in users.passkey_only else ''))
            return 0
        database.delete_passkey(args.name)
        if configured and args.name in users.passkey_only:
            configfile.set_user(config, args.name, {'passkey_only': None})
        print(f'{args.name} 의 패스키 {len(keys)}개를 지웠고 비밀번호 로그인을 되살렸습니다. 서버를 다시 띄우세요: systemctl --user restart rnd-chat')
        return 0
    first = getpass.getpass('새 비밀번호: ')
    if getpass.getpass('한 번 더: ') != first:
        print('두 번 입력한 비밀번호가 다릅니다.', file=sys.stderr)
        return 1
    if len(first) < 8 or first.casefold() == args.name.casefold():
        print('비밀번호는 8자 이상이고 아이디와 달라야 합니다.', file=sys.stderr)
        return 1
    hashed = hash_password(first)
    if configured:
        configfile.set_user(config, args.name, {'password_hash': hashed, 'password': None})
    else:
        database.set_account(args.name, password_hash=hashed)
    print(f'{args.name} 의 비밀번호를 바꿨습니다. 서버를 다시 띄우면 적용됩니다(다른 곳의 로그인은 끊깁니다): systemctl --user restart rnd-chat')
    return 0


if __name__ == '__main__':
    sys.exit(main())
