// 비밀번호 찾기 화면. 주소에 token 이 없으면 아이디나 메일을 받아 재설정 링크를 보내 달라고 하고(계정이 있든 없든 같은 답이 온다),
// 메일의 링크(/reset?token=…)로 들어왔으면 새 비밀번호를 받는다. 배경과 화면 밝기 전환은 backdrop.js 에 있다.
(function () {
  'use strict';
  const $ = (id) => document.getElementById(id);
  const MIN = 8;
  const token = new URLSearchParams(location.search).get('token') || '';
  if (token) history.replaceState(null, '', location.pathname);      // 링크의 값은 주소창·방문 기록에 남기지 않는다

  const mark = (input, help, message) => {
    input.closest('.field').classList.toggle('bad', Boolean(message));
    input.setAttribute('aria-invalid', message ? 'true' : 'false');
    help.textContent = message || '';
    help.hidden = !message;
  };
  const whole = (help, message) => { help.textContent = message || ''; help.hidden = !message; };
  const busy = (button, label, text) => {
    button.disabled = Boolean(text);
    label.textContent = text || label.dataset.idle;
    $('progress').hidden = !text;
  };
  const show = (from, to) => {
    from.hidden = true;
    to.hidden = false;
    const target = to.querySelector('input, a');
    if (target) target.focus();
  };
  const send = async (body) => {
    let status = 0, reply = {};
    try {
      const response = await fetch('/api/reset', {method: 'POST', headers: {'Content-Type': 'application/json', 'X-Requested-With': 'rnd-chat'},
                                                  body: JSON.stringify(body), credentials: 'same-origin'});
      status = response.status;
      reply = await response.json();
    } catch (error) { /* 아래에서 알린다 */ }
    return {status, reply};
  };
  for (const label of [$('askgolabel'), $('setgolabel')]) label.dataset.idle = label.textContent;

  // ── 링크 받기 ──
  const name = $('name');
  name.addEventListener('input', () => { mark(name, $('namehelp'), ''); whole($('askhelp'), ''); });
  $('ask').addEventListener('submit', async (event) => {
    event.preventDefault();
    whole($('askhelp'), '');
    const wanted = name.value.trim();
    if (!wanted) { mark(name, $('namehelp'), '아이디 또는 메일을 입력하세요.'); return name.focus(); }
    busy($('askgo'), $('askgolabel'), '보내는 중');
    const {status, reply} = await send({name: wanted});
    busy($('askgo'), $('askgolabel'), '');
    if (status === 200 && reply.ok) return show($('ask'), $('sent'));
    whole($('askhelp'), reply.error || '보내지 못했습니다. 잠시 뒤 다시 해 보세요.');
  });

  // ── 새 비밀번호 ──
  const password = $('password'), confirm = $('confirm');
  for (const input of [password, confirm]) input.addEventListener('input', () => { mark(input, $(input.id + 'help'), ''); whole($('sethelp'), ''); });
  $('set').addEventListener('submit', async (event) => {
    event.preventDefault();
    whole($('sethelp'), '');
    const value = password.value;
    const problem = !value ? '새 비밀번호를 입력하세요.' : value.length < MIN ? `${MIN}자 이상으로 정하세요.` : '';
    const differ = !problem && confirm.value !== value ? (confirm.value ? '비밀번호가 서로 다릅니다.' : '한 번 더 입력하세요.') : '';
    mark(password, $('passwordhelp'), problem);
    mark(confirm, $('confirmhelp'), differ);
    if (problem) return password.focus();
    if (differ) return confirm.focus();
    busy($('setgo'), $('setgolabel'), '바꾸는 중');
    const {status, reply} = await send({token, password: value});
    busy($('setgo'), $('setgolabel'), '');
    if (status === 200 && reply.ok) return show($('set'), $('changed'));
    const message = reply.error || '바꾸지 못했습니다. 잠시 뒤 다시 해 보세요.';
    if (reply.field === 'password') { mark(password, $('passwordhelp'), message); return password.focus(); }
    whole($('sethelp'), message);
    if (status === 400) $('again').hidden = false;          // 링크가 만료됐다: 다시 받으러 간다
  });

  for (const button of document.querySelectorAll('.reveal')) {
    button.addEventListener('click', () => {
      const input = $(button.dataset.for), shown = input.type === 'password';
      const caret = [input.selectionStart, input.selectionEnd];
      input.type = shown ? 'text' : 'password';
      button.setAttribute('aria-pressed', String(shown));
      button.setAttribute('aria-label', shown ? '비밀번호 숨기기' : '비밀번호 보기');
      button.title = shown ? '비밀번호 숨기기' : '비밀번호 보기';
      button.querySelector('use').setAttribute('href', shown ? '#i-eye-off' : '#i-eye');
      input.focus();
      try { input.setSelectionRange(caret[0], caret[1]); } catch (error) { /* 자리를 못 되돌려도 입력은 된다 */ }
    });
  }

  if (token) { $('ask').hidden = true; $('set').hidden = false; password.focus(); }
})();
