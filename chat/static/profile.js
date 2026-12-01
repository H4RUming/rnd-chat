// 내 정보: 기업 정보와 관심 분야 태그. app.js 다음에 읽혀 그 안의 el · icon · api · state · VIEWS · setView · renderFilters 를 쓴다.
// 고치면 바로(글은 잠깐 멈춘 뒤) 저장한다. 서버가 받지 않은 값은 그 칸 아래에 이유를 보인다.
'use strict';

const profileCache = {data: null, loading: null};

async function loadProfile(force) {                        // → {company, tags, age, conditions, choices}. 실패하면 null
  if (profileCache.data && !force) return profileCache.data;
  if (!profileCache.loading || force) {
    profileCache.loading = api('/api/profile').then((response) => (response.ok ? response.json() : null)).catch(() => null)
      .then((data) => { if (data) profileCache.data = data; profileCache.loading = null; return data; });
  }
  return profileCache.loading;
}

function profileApplied(data) {                             // 저장된 내 정보를 화면의 다른 곳(분야 고르기)에도 알린다
  profileCache.data = data;
  state.tags = data.tags;
  if (data.conditions) state.conditions = data.conditions;
  renderFilters();
}

const tagKey = (text) => String(text || '').replace(/[\s·ㆍ.,/]+/g, '').toLowerCase();

function ageText(founded) {                                 // "2022-03" · "2022-03-15" → "업력 4년 9개월" (서버의 interests.age 와 같은 셈)
  const found = /^(\d{4})-(\d{2})(?:-(\d{2}))?$/.exec(founded || '');
  if (!found) return '';
  const now = new Date(), day = Number(found[3] || 1);
  let months = (now.getFullYear() - Number(found[1])) * 12 + (now.getMonth() + 1 - Number(found[2])) - (now.getDate() < day ? 1 : 0);
  if (months < 0) return '';
  const years = Math.floor(months / 12);
  months %= 12;
  return '업력 ' + [years ? `${years}년` : '', months || !years ? `${months}개월` : ''].filter(Boolean).join(' ');
}

// ── 관심 분야 태그 입력: 칩(×로 빼기) + 글 칸. 적으면 정해 둔 분야가 아래에 뜬다(같은 말로도 찾는다) ──
function tagInput({tags, taxonomy, max = 20, label = '관심 분야', onChange}) {
  let list = [...tags], open = [], at = -1;
  const box = el('div', {class: 'tags', role: 'group', 'aria-label': label});
  const field = el('input', {type: 'text', class: 'tag-field', maxlength: '20', autocomplete: 'off', role: 'combobox', 'aria-autocomplete': 'list',
                             'aria-expanded': 'false', 'aria-label': `${label} 더하기`, placeholder: '분야 더하기'});
  const listbox = el('div', {class: 'tag-suggest', role: 'listbox', 'aria-label': `${label} 추천`});
  listbox.id = 'tag-suggest-' + Math.random().toString(36).slice(2, 8);
  field.setAttribute('aria-controls', listbox.id);
  listbox.hidden = true;
  const wrap = el('div', {class: 'tag-input'}, box, listbox);
  const known = () => (typeof taxonomy === 'function' ? taxonomy() : taxonomy) || [];
  const named = (text) => { const key = tagKey(text); const hit = known().find((entry) => tagKey(entry.name) === key); return hit ? hit.name : text.replace(/\s+/g, ' ').trim(); };
  const has = (text) => list.some((tag) => tagKey(tag) === tagKey(text));

  const close = () => { open = []; at = -1; listbox.hidden = true; field.setAttribute('aria-expanded', 'false'); field.removeAttribute('aria-activedescendant'); };
  const suggest = () => {
    const key = tagKey(field.value);
    if (!key) return close();
    // 이름에 적은 말이 들어 있으면 맨 위의 것을 고른 채로 둔다(Enter 로 그것을 더한다). 같은 말로만 맞으면 보이기만 한다(Enter 는 적은 그대로, ↓ 로 고른다)
    const exact = [], starts = [], word = [], contains = [], prefix = [];
    for (const entry of known()) {
      if (has(entry.name)) continue;
      const name = tagKey(entry.name), words = (entry.words || []).map(tagKey);
      if (name === key) exact.push(entry.name);
      else if (name.startsWith(key)) starts.push(entry.name);
      else if (words.includes(key)) word.push(entry.name);
      else if (name.includes(key)) contains.push(entry.name);
      else if (words.some((one) => one.startsWith(key))) prefix.push(entry.name);
    }
    open = [...exact, ...starts, ...word, ...contains, ...prefix].slice(0, 8);
    at = exact.length || starts.length || contains.length ? 0 : -1;
    paintList();
  };
  const paintList = () => {
    listbox.replaceChildren(...open.map((name, index) => {
      const option = el('div', {class: 'tag-option', role: 'option', id: `${listbox.id}-${index}`, 'aria-selected': String(index === at)}, el('span', {text: name}));
      option.addEventListener('pointerdown', (event) => { event.preventDefault(); add(name); });      // 칸의 초점을 잃지 않게
      return option;
    }));
    listbox.hidden = !open.length;
    field.setAttribute('aria-expanded', String(Boolean(open.length)));
    if (at >= 0) field.setAttribute('aria-activedescendant', `${listbox.id}-${at}`); else field.removeAttribute('aria-activedescendant');
  };
  const changed = () => { paint(); if (onChange) onChange([...list]); };
  const add = (text) => {
    const tag = named(String(text || ''));
    field.value = '';
    close();
    if (!tag || has(tag) || list.length >= max) return paint();
    list.push(tag);
    changed();
    field.focus();
  };
  const remove = (tag) => { list = list.filter((other) => other !== tag); changed(); field.focus(); };
  const paint = () => {
    const chips = list.map((tag) => {
      const out = el('button', {type: 'button', class: 'tag-x', 'aria-label': `${tag} 빼기`, title: '빼기'}, icon('x'));
      out.addEventListener('click', () => remove(tag));
      return el('span', {class: 'tag'}, el('span', {text: tag}), out);
    });
    field.disabled = list.length >= max;
    box.replaceChildren(...chips, field);
  };
  field.addEventListener('input', suggest);
  field.addEventListener('keydown', (event) => {
    if (event.isComposing) return;
    if (event.key === 'ArrowDown' && open.length) { event.preventDefault(); at = (at + 1) % open.length; paintList(); }
    else if (event.key === 'ArrowUp' && open.length) { event.preventDefault(); at = (at - 1 + open.length) % open.length; paintList(); }
    else if (event.key === 'Enter' || event.key === ',') {
      if (!field.value.trim()) return;
      event.preventDefault();
      add(at >= 0 && open[at] ? open[at] : field.value);
    } else if (event.key === 'Escape' && open.length) { event.stopPropagation(); close(); }
    else if (event.key === 'Backspace' && !field.value && list.length) remove(list[list.length - 1]);
  });
  field.addEventListener('blur', () => setTimeout(() => { if (document.activeElement !== field) close(); }, 120));      // 칩을 다시 그리며 잠깐 잃은 초점은 빼고
  box.addEventListener('click', (event) => { if (event.target === box) field.focus(); });
  paint();
  wrap.tags = () => [...list];
  wrap.set = (next) => { if (next.join('\n') !== list.join('\n')) { list = [...next]; paint(); } };      // 서버가 다듬은 이름으로
  wrap.pending = () => field.value.trim();                  // 적고 Enter 를 누르지 않은 것
  return wrap;
}

// ── 내 정보 화면 ──
async function openProfile(page) {
  const sheet = el('div', {class: 'sheet profile'}, el('p', {class: 'waiting'}, el('span', {class: 'spinner'})));
  page.append(sheet);
  const data = await loadProfile(true);
  if (state.view !== 'profile') return;
  if (!data) return sheet.replaceChildren(el('p', {class: 'none', text: '내 정보를 받지 못했습니다.'}));
  const choices = data.choices;
  const company = {...data.company};
  let tags = [...data.tags];
  const errors = {};                                        // 칸 → 받지 않은 이유
  const status = el('span', {class: 'saved', 'aria-live': 'polite'});
  let timer = 0, chain = Promise.resolve(), stamp = 0;

  const save = (part) => {                                  // part: {company} | {tags}. 차례대로 보내고, 마지막 답으로 화면을 맞춘다
    const ticket = ++stamp;
    status.textContent = '저장 중';
    chain = chain.then(async () => {
      const [reply, failed] = await postJson('/api/profile', part);
      if (!reply) return;
      for (const key of Object.keys(errors)) delete errors[key];
      if (failed) {
        errors[reply.field || 'form'] = failed;
        status.textContent = '';
      } else {
        profileApplied(reply);
        if (part.tags && ticket === stamp) tagBox.set(reply.tags);
        if (ticket === stamp) status.textContent = '저장됨';
      }
      paintErrors();
    });
  };
  const saveCompany = (delay) => {                          // 글 칸은 잠깐 멈춘 뒤에, 고르는 칸은 바로
    clearTimeout(timer);
    timer = setTimeout(() => save({company: {...company}}), delay || 0);
  };

  const errorLine = (key) => el('p', {class: 'pref-error pad', role: 'alert', 'data-error': key, hidden: ''});
  const paintErrors = () => {
    for (const line of sheet.querySelectorAll('[data-error]')) {
      const text = errors[line.dataset.error] || '';
      line.textContent = text;
      line.hidden = !text;
    }
    for (const input of sheet.querySelectorAll('[data-field]')) {
      if (errors[input.dataset.field]) input.setAttribute('aria-invalid', 'true'); else input.removeAttribute('aria-invalid');
    }
  };
  const row = (label, ...value) => el('div', {class: 'pref'}, el('span', {class: 'pref-label', text: label}), el('div', {class: 'pref-value'}, ...value));
  const textInput = (key, label, extra) => {
    const input = el('input', {type: 'text', 'data-field': key, 'aria-label': label, autocomplete: 'off', ...extra});
    input.value = company[key] === null || company[key] === undefined ? '' : String(company[key]);
    input.addEventListener('input', () => { company[key] = input.value.trim(); saveCompany(700); });
    return input;
  };
  const numberInput = (key, label, unit, extra) => {
    const input = el('input', {type: 'number', min: '0', inputmode: 'decimal', 'data-field': key, 'aria-label': label, ...extra});
    input.value = company[key] === null || company[key] === undefined ? '' : String(company[key]);
    input.addEventListener('input', () => { company[key] = input.value === '' ? null : input.value; saveCompany(700); });
    return el('span', {class: 'with-unit'}, input, el('span', {class: 'unit', text: unit}));
  };
  const chips = (key, options, multi, none) => {           // options: [{value, name}] · none: 다른 것과 함께 고를 수 없는 값(없음)
    const group = el('div', {class: 'choices', role: 'group', 'data-field': key});
    const paint = () => group.replaceChildren(...options.map((option) => {
      const on = multi ? company[key].includes(option.value) : company[key] === option.value;
      const button = el('button', {type: 'button', 'aria-pressed': String(on)}, el('span', {text: option.name}));
      button.addEventListener('click', () => {
        if (!multi) company[key] = on ? '' : option.value;
        else if (on) company[key] = company[key].filter((value) => value !== option.value);
        else company[key] = option.value === none ? [none] : [...company[key].filter((value) => value !== none), option.value];
        paint();
        saveCompany();
      });
      return button;
    }));
    paint();
    return group;
  };

  // 소재지: 시도 고르기 + 시군(적기)
  const region = el('select', {'data-field': 'region', 'aria-label': '소재지 시도'},
                    el('option', {value: '', text: '시도'}), ...choices.regions.map((name) => el('option', {value: name, text: name})));
  region.value = company.region || '';
  const city = textInput('city', '소재지 시군', {maxlength: '20', placeholder: '시·군'});
  city.disabled = !company.region;
  region.addEventListener('change', () => {
    company.region = region.value;
    city.disabled = !region.value;
    if (!region.value) { company.city = ''; city.value = ''; }
    saveCompany();
  });
  // 설립일: 업력은 저장하지 않고 그날그날 셈한다
  const founded = el('input', {type: 'date', 'data-field': 'founded', 'aria-label': '설립일', max: new Date().toISOString().slice(0, 10)});
  founded.value = /^\d{4}-\d{2}-\d{2}$/.test(company.founded || '') ? company.founded : /^\d{4}-\d{2}$/.test(company.founded || '') ? company.founded + '-01' : '';
  const age = el('span', {class: 'sub age', text: ageText(company.founded)});
  founded.addEventListener('change', () => { company.founded = founded.value; age.textContent = ageText(founded.value); saveCompany(); });

  const tagBox = tagInput({tags, taxonomy: choices.taxonomy, max: choices.max_tags, onChange: (next) => { tags = next; save({tags}); }});
  const applicants = choices.applicants.map((name) => ({value: name, name}));
  const certs = [...choices.certs.map((name) => ({value: name, name})), {value: choices.no_cert, name: choices.no_cert}];
  const leaders = [...choices.leaders, {value: choices.no_leader, name: choices.no_leader}];

  sheet.replaceChildren(
    el('div', {class: 'profile-head'}, status),
    el('h2', null, '기업'),
    el('div', {class: 'prefs'},
       row('소재지', el('span', {class: 'inline'}, region, city)), errorLine('region'), errorLine('city'),
       row('기업 형태', chips('applicant', applicants, false)), errorLine('applicant'),
       row('설립일', el('span', {class: 'inline'}, founded, age)), errorLine('founded'),
       row('상시근로자', numberInput('employees', '상시근로자 수', '명', {step: '1', inputmode: 'numeric'})), errorLine('employees'),
       row('최근 매출', numberInput('revenue', '최근 매출', '억 원', {step: '0.1'})), errorLine('revenue'),
       row('업종', textInput('industry', '업종', {maxlength: '40'})), errorLine('industry')),
    el('h2', null, '인증·보유'),
    el('div', {class: 'prefs'}, el('div', {class: 'pref wide'}, chips('certs', certs, true, choices.no_cert)), errorLine('certs')),
    el('h2', null, '대표자'),
    el('div', {class: 'prefs'}, el('div', {class: 'pref wide'}, chips('leader', leaders, true, choices.no_leader)), errorLine('leader')),
    el('h2', null, '관심 분야'),
    el('div', {class: 'prefs'}, el('div', {class: 'pref wide'}, tagBox), errorLine('tags')),
    errorLine('form'));
  paintErrors();
}

VIEWS.profile = {title: '내 정보', open: openProfile};
$('profile-open').addEventListener('click', () => {
  $('usermenu').hidden = true;
  $('user').setAttribute('aria-expanded', 'false');
  setView('profile');
});
