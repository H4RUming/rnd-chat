// 로그인 화면: 빈 칸 안내, 비밀번호 보기, Caps Lock 알림, 보내는 동안의 표시, 패스키 로그인. 배경과 화면 밝기 전환은 backdrop.js 에 있다.
(function () {
  'use strict';
  const $ = (id) => document.getElementById(id);
  const form = $('login'), name = $('username'), password = $('password'), go = $('go');

  // 이미 로그인돼 있으면 이 화면을 보일 까닭이 없다: 가려던 곳으로 보낸다. 메일의 링크처럼 다른 사이트에서 넘어온 첫 요청에는
  // 브라우저가 세션 쿠키를 싣지 않아 로그인돼 있어도 여기로 오는데, 이 화면에서 보내는 요청에는 쿠키가 실린다.
  const ONWARD = {accounts: '/?view=accounts', profile: '/?profile=1'};      // 메일의 "검토하러 가기" · "회사 정보 고르기"
  const wanted = new URLSearchParams(location.search).get('next') || '';
  const daily = /^daily-(20\d{2}-\d{2}-\d{2})$/.exec(wanted);      // 메일의 "전체 목록 보기"
  const rfp = /^rfp(?:-(\d{1,12}))?$/.exec(wanted);                 // IRIS 인터넷 공시 화면(목록, 공시 하나)
  const onward = Object.hasOwn(ONWARD, wanted) || daily || rfp ? wanted : '';
  const target = daily ? `/daily/${daily[1]}` : rfp ? (rfp[1] ? `/rfp/${rfp[1]}` : '/rfp') : onward ? ONWARD[onward] : '/';
  $('next').value = onward;
  fetch('/api/me', {credentials: 'same-origin'}).then((response) => {
    if (response.ok) location.replace(target);
  }).catch(() => { /* 연결이 안 되면 그대로 로그인 화면이다 */ });
  const fields = [[name, $('namehelp')], [password, $('passwordhelp')]];

  const mark = (input, help, bad) => {
    input.closest('.field').classList.toggle('bad', bad);
    input.setAttribute('aria-invalid', bad ? 'true' : 'false');
    help.hidden = !bad;
  };
  const settle = () => {                                   // 보내기 전 모습으로
    go.disabled = false;
    $('golabel').textContent = '로그인';
    $('progress').hidden = true;
  };

  // 서버가 거절한 뒤 돌아온 화면이면(이름·비밀번호 불일치, 잠김) 두 칸에 표시한다.
  const refusal = form.querySelector('.alert:not(#passkeyhelp)');
  if (refusal) form.classList.add('refused');

  for (const [input, help] of fields) {
    input.addEventListener('input', () => { mark(input, help, false); form.classList.remove('refused'); $('passkeyhelp').hidden = true; });
  }

  // 이름 칸에서 Enter: 비밀번호가 비어 있으면 보내지 않고 다음 칸으로 간다.
  name.addEventListener('keydown', (event) => {
    if (event.key !== 'Enter' || event.isComposing || password.value) return;
    event.preventDefault();
    if (name.value.trim()) password.focus(); else mark(name, $('namehelp'), true);
  });

  form.addEventListener('submit', (event) => {
    const empty = fields.filter(([input]) => !(input === name ? input.value.trim() : input.value));
    for (const [input, help] of fields) mark(input, help, empty.some(([missing]) => missing === input));
    if (empty.length) {
      event.preventDefault();
      if (refusal) refusal.hidden = true;                  // 지난 시도의 안내와 겹치지 않게
      form.classList.remove('refused');
      empty[0][0].focus();
      return;
    }
    $('passkeyhelp').hidden = true;
    go.disabled = true;
    $('golabel').textContent = '확인하는 중';
    $('progress').hidden = false;
  });
  window.addEventListener('pageshow', (event) => { if (event.persisted) settle(); });    // 뒤로 가기로 돌아온 화면

  $('reveal').addEventListener('click', () => {
    const shown = password.type === 'password';
    const caret = [password.selectionStart, password.selectionEnd];
    password.type = shown ? 'text' : 'password';
    $('reveal').setAttribute('aria-pressed', String(shown));
    $('reveal').setAttribute('aria-label', shown ? '비밀번호 숨기기' : '비밀번호 보기');
    $('reveal').title = shown ? '비밀번호 숨기기' : '비밀번호 보기';
    $('revealicon').setAttribute('href', shown ? '#i-eye-off' : '#i-eye');
    password.focus();
    try { password.setSelectionRange(caret[0], caret[1]); } catch (error) { /* 자리를 못 되돌려도 입력은 된다 */ }
  });

  const caps = (event) => { if (event.getModifierState) $('caps').hidden = !event.getModifierState('CapsLock'); };
  password.addEventListener('keydown', caps);
  password.addEventListener('keyup', caps);
  password.addEventListener('blur', () => { $('caps').hidden = true; });

  // ── 패스키: 기기(키체인, 휴대폰, 보안 키)에 둔 열쇠로 비밀번호 없이 들어온다 ──
  // 서버가 준 확인 값(challenge)을 미리 받아 둔다: 누르자마자 브라우저 창을 띄워야 Safari 가 "사용자가 누른 동작"으로 인정한다.
  // 아이디 칸을 누르면 저장된 비밀번호와 함께 패스키도 고를 수 있게(조건부 표시) 같은 확인 값으로 기다려 둔다.
  if (!window.PublicKeyCredential || !navigator.credentials || !window.fetch) return;
  const key = $('passkey');
  key.hidden = false;
  const FRESH = 240000;                                    // 서버가 확인 값을 5분 동안 받아 주므로 4분이 지나면 새로 받는다
  let ready = null, waiting = null, pressed = false;       // ready: {token, options, at}, waiting: 조건부 요청 {stop, done}, pressed: 버튼으로 하는 중

  const bytes = (text) => {
    const plain = text.replace(/-/g, '+').replace(/_/g, '/');
    const raw = atob(plain + '='.repeat((4 - plain.length % 4) % 4));
    return Uint8Array.from(raw, (letter) => letter.charCodeAt(0));
  };
  const text = (buffer) => {
    if (!buffer) return null;
    const view = new Uint8Array(buffer);
    let raw = '';
    for (let at = 0; at < view.length; at += 0x8000) raw += String.fromCharCode.apply(null, view.subarray(at, at + 0x8000));
    return btoa(raw).replace(/\+/g, '-').replace(/\//g, '_').replace(/=+$/, '');
  };
  const call = async (body) => {
    const response = await fetch('/api/passkey', {method: 'POST', headers: {'Content-Type': 'application/json', 'X-Requested-With': 'rnd-chat'},
                                                  body: JSON.stringify(body), credentials: 'same-origin'});
    let reply = {};
    try { reply = await response.json(); } catch (error) { /* 아래에서 알린다 */ }
    if (!response.ok || reply.error) throw Object.assign(new Error(reply.error || ''), {server: true});
    return reply;
  };
  const prepare = async () => {
    if (ready && Date.now() - ready.at < FRESH) return ready;
    const reply = await call({step: 'login_options'});
    ready = {token: reply.token, options: reply.options, at: Date.now()};
    return ready;
  };
  const request = (options) => ({
    challenge: bytes(options.challenge),
    rpId: options.rpId,
    timeout: options.timeout,
    userVerification: options.userVerification || 'required',
    allowCredentials: (options.allowCredentials || []).map((entry) => ({type: entry.type, id: bytes(entry.id), transports: entry.transports})),
  });
  const plain = (credential) => ({
    id: credential.id,
    rawId: text(credential.rawId),
    type: credential.type,
    response: {
      clientDataJSON: text(credential.response.clientDataJSON),
      authenticatorData: text(credential.response.authenticatorData),
      signature: text(credential.response.signature),
      userHandle: text(credential.response.userHandle),
    },
    clientExtensionResults: credential.getClientExtensionResults ? credential.getClientExtensionResults() : {},
    authenticatorAttachment: credential.authenticatorAttachment || null,
  });

  const quiet = () => {
    key.disabled = false;
    $('passkeylabel').textContent = '패스키로 로그인';
    if (!go.disabled) $('progress').hidden = true;
  };
  const tell = (message) => { $('passkeyhelp').textContent = message; $('passkeyhelp').hidden = false; };
  const failed = (error) => {
    ready = null;                                          // 쓴 확인 값은 다시 쓰지 못한다
    if (error && (error.name === 'NotAllowedError' || error.name === 'AbortError')) return;      // 창을 닫았거나 시간이 지났다
    if (error && error.server) tell(error.message || '패스키를 확인하지 못했습니다.');
    else if (error && error.name === 'SecurityError') tell('이 주소에서는 패스키를 쓸 수 없습니다.');
    else if (error instanceof TypeError) tell('연결하지 못했습니다. 잠시 뒤 다시 해 보세요.');
    else tell('패스키를 확인하지 못했습니다.');
  };
  const finish = async (prepared, credential) => {
    key.disabled = true;
    $('passkeylabel').textContent = '확인하는 중';
    $('progress').hidden = false;
    await call({step: 'login', token: prepared.token, credential: plain(credential)});
    location.replace(target);
  };

  // 조건부 표시: 아이디 칸의 자동 채우기 목록에 패스키가 함께 뜬다. 고르면 그대로 들어온다.
  const listen = async () => {
    if (waiting || pressed || !PublicKeyCredential.isConditionalMediationAvailable) return;
    try { if (!await PublicKeyCredential.isConditionalMediationAvailable()) return; } catch (error) { return; }
    let prepared;
    try { prepared = await prepare(); } catch (error) { return; }      // 조건부 표시는 덤이다: 못 해도 알리지 않는다
    if (waiting || pressed) return;
    const stop = new AbortController();
    const refresh = setTimeout(() => stop.abort(), Math.max(FRESH - (Date.now() - prepared.at), 1000));
    const done = navigator.credentials.get({mediation: 'conditional', publicKey: request(prepared.options), signal: stop.signal})
      .then(async (credential) => {
        clearTimeout(refresh);
        waiting = null;
        if (!credential) return;
        try { await finish(prepared, credential); } catch (error) { failed(error); quiet(); listen(); }
      }, (error) => {
        clearTimeout(refresh);
        if (waiting && waiting.stop === stop) waiting = null;
        if (pressed) return;                                                   // 버튼을 눌러 비켜 준 것
        if (stop.signal.aborted) { ready = null; listen(); }                   // 확인 값이 오래돼 새로 받는다
      });
    waiting = {stop, done};
  };
  const yieldTo = async () => {                            // 버튼을 누르면 기다리던 조건부 요청을 먼저 거둔다(둘이 함께 떠 있을 수 없다)
    if (!waiting) return;
    const {stop, done} = waiting;
    waiting = null;
    stop.abort();
    await Promise.race([done, new Promise((resolve) => setTimeout(resolve, 1000))]);     // 거둬지지 않는 브라우저에서 버튼이 멈춰 있지 않게
  };

  key.addEventListener('click', async () => {
    $('passkeyhelp').hidden = true;
    if (refusal) refusal.hidden = true;
    form.classList.remove('refused');
    for (const [input, help] of fields) mark(input, help, false);
    key.disabled = true;
    pressed = true;
    let prepared;
    try {
      prepared = await prepare();
      await yieldTo();
      const credential = await navigator.credentials.get({publicKey: request(prepared.options)});
      if (!credential) throw Object.assign(new Error(''), {name: 'NotAllowedError'});
      await finish(prepared, credential);
    } catch (error) {
      pressed = false;
      failed(error);
      quiet();
      listen();
    }
  });
  window.addEventListener('pageshow', (event) => { if (event.persisted) { pressed = false; quiet(); ready = null; listen(); } });
  prepare().then(listen, () => { /* 누를 때 다시 받는다 */ });
})();
