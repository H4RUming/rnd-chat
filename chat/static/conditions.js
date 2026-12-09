// 검색 조건(지역·분야·상태·기간)과 내 회사 요약. app.js · profile.js 다음에 읽혀 그 안의 el · icon · api · state · bindMenu · openSheet 등을 쓴다.
// - 빈 새 대화(첫 화면, body.empty): 입력창 아래 줄 안의 고르기 셋(지역 · 분야 · 상태·기간)과 그 아래 "내 회사" 줄.
// - 글이 있는 대화: 오른쪽 "내 조건" 패널(#conds). 좁은 화면에서는 입력창 위 한 줄(#condstrip)이 같은 패널을 아래 시트로 연다.
// 어느 쪽이든 같은 조건(/api/conditions 에 저장)을 고친다. 고르기·칩은 폭이 정해져 있어 무엇을 골라도 크기가 바뀌지 않는다.
'use strict';

const fieldsLabel = (fields) => (fields.length <= 2 ? fields.join('·') : `${fields[0]} 외 ${fields.length - 1}`);
const PERIOD_NAMES = {'1m': '최근 1개월', '3m': '최근 3개월', '1y': '최근 1년', year: '올해'};
const STATUS_NAMES = {open: '접수 중', soon: '접수 예정', closed: '마감'};
const DEFAULT_STATUS = ['open', 'soon'];
const periodLabel = (period) => {                           // 서버의 conditions.period_label 과 같다(전체면 빈 글)
  if (period.kind !== 'custom') return PERIOD_NAMES[period.kind] || '';
  return period.from && period.to ? `${period.from}~${period.to}` : period.from ? `${period.from}부터` : `${period.to}까지`;
};
const statusOf = (now) => (Array.isArray(now && now.status) && now.status.length ? now.status : DEFAULT_STATUS);
const statusLabel = (status) => {                           // 서버의 conditions.status_label 과 같다: 접수 중·예정 | 접수 예정·마감 | 마감
  const names = status.map((kind) => STATUS_NAMES[kind]).filter(Boolean);
  return names.map((name, at) => (at && names[0] === '접수 중' && name === '접수 예정' ? '예정' : name)).join('·');
};
const whenLabel = (now) => [statusLabel(statusOf(now)), periodLabel((now && now.period) || {kind: 'all'})].filter(Boolean).join(' · ');
const regionsOf = (now) => (Array.isArray(now && now.region) ? now.region : now && now.region ? [now.region] : []);      // 예전 모양(한 지역)도 받는다
const regionLabel = (now) => {                              // 전국 | 강원·충북 · 전국 포함 | 서울·부산 외 3
  const list = regionsOf(now);
  if (!list.length) return '전국';
  return (list.length > 3 ? `${list.slice(0, 2).join('·')} 외 ${list.length - 2}` : list.join('·')) + (now.nationwide ? ' · 전국 포함' : '');
};
const condUi = {periodDraft: false, regionsOpen: false, built: false};

// 켜고 끄는 줄(글 + 스위치). 줄 전체가 하나의 스위치다
function switchRow(text, on, disabled, change) {
  const row = el('button', {type: 'button', class: 'switchrow', role: 'switch', 'aria-checked': String(Boolean(on))}, el('span', {text}), el('span', {class: 'switch', 'aria-hidden': 'true'}));
  row.disabled = Boolean(disabled);
  row.addEventListener('click', () => change(!on));
  return row;
}

// 다시 그려도 누른 단추에 초점을 둔다(단추는 data-k 로 알아본다)
function keepFocus(box, paint) {
  const active = document.activeElement, key = active && box.contains(active) ? active.dataset.k : '';
  paint();
  if (!key) return;
  const again = [...box.querySelectorAll('[data-k]')].find((node) => node.dataset.k === key);
  if (again) again.focus({preventScroll: true});
}

function toggleButton(label, on, key, handler, extra) {
  const button = el('button', {type: 'button', class: extra || '', 'aria-pressed': String(Boolean(on)), 'data-k': key}, el('span', {text: label}));
  button.addEventListener('click', handler);
  return button;
}

// ── 고치기 ──
function pickRegion(name) {
  const picked = regionsOf(state.conditions);
  const region = state.choices.regions.filter((other) => (other === name ? !picked.includes(name) : picked.includes(other)));
  setCondition(region.length ? {region} : {region, nationwide: true});
}
function pickField(tag) {
  const tags = state.tags || [], fields = (state.conditions.fields || []).filter((field) => tags.includes(field));
  setCondition({fields: tags.filter((other) => (other === tag ? !fields.includes(tag) : fields.includes(other)))});
}
function pickStatus(kind) {                                 // 켜고 끈다. 마지막 하나는 끌 수 없다. 마감을 켤 때 기간이 전체면 최근 1년으로
  const now = statusOf(state.conditions), on = now.includes(kind);
  if (on && now.length === 1) return;
  const status = Object.keys(STATUS_NAMES).filter((other) => (other === kind ? !on : now.includes(other)));
  const period = state.conditions.period || {kind: 'all'};
  setCondition(kind === 'closed' && !on && period.kind === 'all' ? {status, period: {kind: '1y', from: '', to: ''}} : {status});
}
function pickPeriod(kind) {
  if (kind === 'custom') { condUi.periodDraft = true; paintConditions(); return; }
  condUi.periodDraft = false;
  setCondition({period: {kind, from: '', to: ''}});
}

async function setCondition(changes) {
  const before = state.conditions;
  state.conditions = {...before, ...changes};
  paintConditions();
  // 저장이 끝나야 다음 질문에 적용된다: 보내기는 이것을 기다린다
  const saving = state.saving = api('/api/conditions', {method: 'POST', headers: API_HEADERS, body: JSON.stringify(state.conditions)})
    .then(async (response) => { if (!response.ok) throw new Error('save'); if (state.saving === saving) state.conditions = (await response.json()).conditions; })
    .catch((error) => { if (error.message !== 'login' && state.saving === saving) state.conditions = before; })
    .finally(() => { if (state.saving === saving) { state.saving = null; paintConditions(); } });
  await saving;
}

function periodRange(period) {                              // 직접 지정: 시작일 ~ 끝일(공고 등록일) + 적용
  const today = dayKey(new Date());
  const start = el('input', {type: 'date', 'aria-label': '시작일', max: today}), end = el('input', {type: 'date', 'aria-label': '끝일', max: today});
  start.value = period.kind === 'custom' ? period.from || '' : '';
  end.value = period.kind === 'custom' ? period.to || '' : '';
  const apply = el('button', {type: 'button', class: 'pill keep solid'}, el('span', {text: '적용'}));
  const check = () => { apply.disabled = !(start.value || end.value) || Boolean(start.value && end.value && start.value > end.value); };
  for (const input of [start, end]) input.addEventListener('input', check);
  check();
  apply.addEventListener('click', () => { condUi.periodDraft = false; setCondition({period: {kind: 'custom', from: start.value, to: end.value}}); });
  return el('div', {class: 'period-range'}, start, el('span', {class: 'dash', text: '~'}), end, apply);
}

// ── 첫 화면: 입력창 안의 고르기 셋 ──
const SELECTORS = [{key: 'region', title: '지역'}, {key: 'fields', title: '분야'}, {key: 'period', title: '상태·기간'}];

function buildSelectors() {
  const row = $('selectors');
  for (const entry of SELECTORS) {
    const value = el('span', {class: 'sel-value'});
    const button = el('button', {type: 'button', class: 'sel', 'aria-haspopup': 'true', 'aria-expanded': 'false', 'data-key': entry.key},
                      el('small', {text: entry.title}), value, icon('chevron'));
    const menu = el('div', {class: 'menu selpop', role: 'dialog', 'aria-label': entry.title, 'data-key': entry.key});
    menu.hidden = true;
    bindMenu(button, menu);
    button.addEventListener('click', () => { if (!menu.hidden) placePop(button, menu); });
    row.append(button);
    $('dock').append(menu);
    entry.button = button;
    entry.value = value;
    entry.menu = menu;
  }
  addEventListener('resize', () => { for (const entry of SELECTORS) if (!entry.menu.hidden) placePop(entry.button, entry.menu); });
  // 좁은 화면(600px 이하)에서는 셋이 입력창 안에 들어가면 값이 잘린다: 입력창 아래에 한 줄씩 놓는다(#selslot)
  const narrow = matchMedia('(max-width: 600px)');
  const place = () => {
    const home = row.parentNode, spot = narrow.matches ? $('selslot') : $('composer').querySelector('.composer-foot');
    if (home === spot) return;
    closeMenus();
    if (narrow.matches) spot.append(row); else spot.insertBefore(row, spot.querySelector('.spacer'));
  };
  narrow.addEventListener('change', place);
  place();
  condUi.built = true;
}

function placePop(button, menu) {                          // 넓은 화면: 고르기 줄 바로 아래, 입력창 폭 안에. 좁은 화면: 누른 줄 바로 아래(모자라면 위)
  const dock = $('dock').getBoundingClientRect(), at = button.getBoundingClientRect();
  const listed = button.parentNode.parentNode === $('selslot');
  const box = (listed ? $('selslot') : $('composer')).getBoundingClientRect();
  const width = menu.offsetWidth, height = menu.offsetHeight;
  menu.style.left = (Math.max(box.left, Math.min(at.left, box.right - width)) - dock.left) + 'px';
  let top = (listed ? at.bottom : box.bottom) + 6;
  if (listed && top + height > innerHeight - 8 && at.top - 6 - height > 8) top = at.top - 6 - height;
  menu.style.top = (top - dock.top) + 'px';
}

function regionChoices(className) {
  const picked = regionsOf(state.conditions);
  return el('div', {class: className}, ...state.choices.regions.map((name) => toggleButton(name, picked.includes(name), 'r:' + name, () => pickRegion(name))));
}

function nationwideSwitch() {
  const now = state.conditions, picked = regionsOf(now);
  return switchRow('전국 공고도 포함', now.nationwide || !picked.length, !picked.length, (on) => setCondition({nationwide: on}));
}

function fieldChoices(className) {
  const tags = state.tags || [], fields = (state.conditions.fields || []).filter((field) => tags.includes(field));
  return el('div', {class: className}, ...tags.map((tag) => toggleButton(tag, fields.includes(tag), 'f:' + tag, () => pickField(tag))));
}

function statusChoices(className) {
  const status = statusOf(state.conditions);
  return el('div', {class: className}, ...Object.entries(STATUS_NAMES).map(([kind, name]) => toggleButton(name, status.includes(kind), 's:' + kind, () => pickStatus(kind))));
}

function periodChoices(className) {
  const period = state.conditions.period || {kind: 'all'}, custom = period.kind === 'custom' || condUi.periodDraft;
  return el('div', {class: className}, ...(state.choices.periods || []).map((entry) => toggleButton(
    entry.name, entry.kind === 'custom' ? custom : period.kind === entry.kind && !condUi.periodDraft, 'p:' + entry.kind, () => pickPeriod(entry.kind))));
}

function paintSelectors() {
  if (!condUi.built) buildSelectors();
  const now = state.conditions, tags = state.tags || [];
  const fields = (now.fields || []).filter((field) => tags.includes(field));
  const period = now.period || {kind: 'all'};
  const values = {region: regionLabel(now), fields: fields.length ? fieldsLabel(fields) : '전체', period: whenLabel(now)};
  for (const entry of SELECTORS) {
    entry.value.textContent = values[entry.key];
    entry.button.setAttribute('aria-label', `${entry.title}: ${values[entry.key]}`);
    entry.button.title = values[entry.key];
    keepFocus(entry.menu, () => {
      if (entry.key === 'region') entry.menu.replaceChildren(regionChoices('grid-chips'), nationwideSwitch());
      else if (entry.key === 'fields') {
        const edit = el('button', {type: 'button', class: 'menu-link', 'data-k': 'edit'}, icon(tags.length ? 'edit' : 'plus'), el('span', {text: tags.length ? '관심 분야 고치기' : '관심 분야 고르기'}));
        edit.addEventListener('click', () => { closeMenus(); openSheet('tags'); });
        entry.menu.replaceChildren(fieldChoices('choices'), edit);
      } else entry.menu.replaceChildren(statusChoices('grid-chips period status'), periodChoices('grid-chips period'), period.kind === 'custom' || condUi.periodDraft ? periodRange(period) : '');
    });
  }
}

function closeMenus() {
  for (const menu of document.querySelectorAll('.menu')) menu.hidden = true;
  for (const button of document.querySelectorAll('[aria-expanded]')) button.setAttribute('aria-expanded', 'false');
}

// ── 내 회사 요약(첫 화면의 줄, 패널, 좁은 화면의 한 줄이 함께 쓴다) ──
function companyData() { return profileCache.data || null; }

function paintMine() {
  const box = $('mine'), data = companyData();
  if (!data) { box.hidden = true; return; }
  box.hidden = false;
  const line = companyLine(data), tags = (data.tags || []).slice(0, 3);
  box.classList.toggle('blank', !line);
  box.setAttribute('aria-label', line ? `내 회사: ${line}` : '내 회사 고르기');
  box.replaceChildren(el('b', {text: '내 회사'}), el('span', {class: 'facts', text: line}),
                      ...tags.map((tag) => el('span', {class: 'tag', text: tag})), el('span', {class: 'edit', text: line ? '고치기' : '고르기'}));
}

// ── 대화 중: 오른쪽 "내 조건" 패널(좁은 화면에서는 아래 시트) ──
function segment(options, className) {                     // options: [{label, on, pick, disabled, key}]
  return el('div', {class: 'seg ' + (className || '')}, ...options.map((option) => {
    const button = el('button', {type: 'button', 'aria-pressed': String(Boolean(option.on)), 'data-k': option.key}, el('span', {text: option.label}));
    button.disabled = Boolean(option.disabled);
    button.addEventListener('click', option.pick);
    return button;
  }));
}

function paintPanel() {
  const box = $('conds'), now = state.conditions, data = companyData();
  const picked = regionsOf(now), tags = state.tags || [], fields = (now.fields || []).filter((field) => tags.includes(field));
  const period = now.period || {kind: 'all'}, status = statusOf(now);
  const edit = (section) => () => { closeCondSheet(); openSheet(section); };
  const head = el('div', {class: 'conds-head'}, el('strong', {text: '내 조건'}), el('span', {class: 'spacer'}));
  const all = el('button', {type: 'button', class: 'link', 'data-k': 'all', text: '모두 고치기'});
  all.addEventListener('click', edit());
  head.append(all, iconButton('x', '닫기', closeCondSheet));
  // 회사: 아는 것만 줄로. 누르면 설문 시트
  const rows = data ? companyRows(data) : [];
  const company = el('button', {type: 'button', class: 'kv-box' + (rows.length ? '' : ' blank'), 'data-k': 'company', 'aria-label': '회사 정보 고치기'},
                     rows.length ? el('dl', {class: 'kv'}, ...rows.flatMap(([label, value]) => [el('dt', {text: label}), el('dd', {text: value})]))
                       : el('span', {text: '고르기'}));
  company.addEventListener('click', edit());
  // 찾을 분야: 관심 분야 가운데 이번 검색에 쓸 것을 켜고 끈다(아무것도 켜지 않으면 분야를 가리지 않는다). ＋ 는 설문의 관심 분야로
  const more = (key, label, handler) => {
    const button = el('button', {type: 'button', class: 'add', 'data-k': key, 'aria-label': label, title: label}, icon('plus'));
    button.addEventListener('click', handler);
    return button;
  };
  const fieldBox = el('div', {class: 'chips'}, ...tags.map((tag) => toggleButton(tag, fields.includes(tag), 'f:' + tag, () => pickField(tag))),
                      more('f+', '관심 분야 더하기', edit('tags')));
  // 찾을 지역: 고른 시도(누르면 뺀다) + ＋(모든 시도를 펼친다), 전국 공고 포함 / 지역만
  const regionBox = condUi.regionsOpen ? regionChoices('grid-chips')
    : el('div', {class: 'chips'}, ...picked.map((name) => toggleButton(name, true, 'r:' + name, () => pickRegion(name))),
         more('r+', '지역 더하기', () => { condUi.regionsOpen = true; paintConditions(); }));
  const only = picked.length === 1 ? `${picked[0]}만` : picked.length ? '고른 지역만' : '지역만';
  const scope = segment([{label: '전국 공고 포함', on: now.nationwide || !picked.length, key: 'n:on', pick: () => setCondition({nationwide: true})},
                         {label: only, on: picked.length && !now.nationwide, disabled: !picked.length, key: 'n:off', pick: () => setCondition({nationwide: false})}], 'two');
  const fold = condUi.regionsOpen ? el('button', {type: 'button', class: 'link fold', 'data-k': 'fold', text: '접기'}) : null;
  if (fold) fold.addEventListener('click', () => { condUi.regionsOpen = false; paintConditions(); });
  const statuses = segment(Object.entries(STATUS_NAMES).map(([kind, name]) => ({label: name, on: status.includes(kind), key: 's:' + kind, pick: () => pickStatus(kind)})));
  const custom = period.kind === 'custom' || condUi.periodDraft;
  const periods = segment((state.choices.periods || []).map((entry) => ({
    label: entry.kind === '1m' || entry.kind === '3m' || entry.kind === '1y' ? entry.name.replace('최근 ', '') : entry.name,
    on: entry.kind === 'custom' ? custom : period.kind === entry.kind && !condUi.periodDraft, key: 'p:' + entry.kind, pick: () => pickPeriod(entry.kind)})), 'six');
  const block = (title, ...children) => el('section', {class: 'blk'}, el('p', null, el('span', {text: title}), ...(title === '찾을 지역' && fold ? [fold] : [])), ...children);
  keepFocus(box, () => {
    const scroll = box.scrollTop;
    box.replaceChildren(head, block('회사', company), block('찾을 분야', fieldBox), block('찾을 지역', regionBox, scope),
                        block('상태', statuses), block('기간', periods, custom ? periodRange(period) : ''));
    box.scrollTop = scroll;
  });
}

function paintStrip() {
  const strip = $('condstrip'), now = state.conditions, data = companyData();
  const tags = state.tags || [], fields = (now.fields || []).filter((field) => tags.includes(field));
  const who = data ? companyShort(data) : '';
  const rest = [regionLabel(now), fields.length ? fieldsLabel(fields) : '', whenLabel(now)].filter(Boolean).join(' · ');
  strip.replaceChildren(el('span', {class: 'strip-text'}, who ? el('b', {text: who}) : null, el('span', {text: (who ? ' · ' : '') + rest})), icon('sliders'));
  strip.setAttribute('aria-label', '내 조건');
}

function openCondSheet() {
  document.body.classList.add('conds-sheet');
  $('condsback').hidden = false;
  const first = $('conds').querySelector('button');
  if (first) first.focus({preventScroll: true});
}
function closeCondSheet() {
  if (!document.body.classList.contains('conds-sheet')) return;
  document.body.classList.remove('conds-sheet');
  $('condsback').hidden = true;
}

function paintConditions() {
  if (!state.conditions || !state.choices) return;
  paintSelectors();
  paintPanel();
  paintStrip();
  paintMine();
}

$('condstrip').addEventListener('click', openCondSheet);
$('condsback').addEventListener('click', closeCondSheet);
$('mine').addEventListener('click', () => openSheet());
document.addEventListener('keydown', (event) => {
  if (event.key === 'Escape' && document.body.classList.contains('conds-sheet') && !document.querySelector('.qsheet:not([hidden])')) { event.stopPropagation(); closeCondSheet(); }
}, true);
