"""웹 채팅 서버:  python -m chat.web

읽는 차례: `server.py`(조립과 실행) → `site.py`(함께 쓰는 것) → 고치려는 화면의 파일.

- 화면·API 함수는 `async def 이름(request)` 이고, 파일 맨 아래 `ROUTES` 에 주소와 함께 적는다. 첫 줄에서 `site = site_of(request)` 로
  함께 쓰는 것을 받는다. 그 밖의 함수는 필요하면 첫 인자로 `site` 를 받는다.
- 여러 화면이 함께 쓰는 상태는 `Site` 에만 둔다(모듈 전역에 두지 않는다: 시험은 서버를 여러 개 띄운다).

로그인한 사람만 쓸 수 있다. 외부에 공개할 것을 전제로 다음을 지킨다.
- 기본은 127.0.0.1 에만 연다. 밖에서는 터널(Cloudflare 등)을 거쳐서만 들어온다. 내부망에 직접 열 때는
  설정의 tls_cert / tls_key 로 https 를 켠다.
- 로그인·정적 파일 말고는 모두 세션이 있어야 한다. 쿠키에는 무작위 토큰만 싣는다(HttpOnly, SameSite=Strict, https 면 Secure).
- 상태를 바꾸는 요청은 Origin 이 같은 호스트여야 하고, API 는 전용 헤더까지 있어야 한다(CSRF 방지).
- 로그인 실패는 계정별로, 그리고 더 느슨한 한도로 접속 IP 별로 세어 잠근다. 실패 이유는 구분해 알려 주지 않는다.
- 모든 응답에 보안 헤더(CSP 는 인라인 스크립트 금지)를 붙인다. 모델의 답은 브라우저에서 DOM 으로만 그린다.
"""
from .server import create_app, main

__all__ = ['create_app', 'main']
