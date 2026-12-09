// 내 정보 설문: 회사 · 하는 일 · 인증·대표자 · 관심 분야 · 받아 보기를 고르는 한 가지 화면.
// 에이전트 대화 끝에 처음 한 번 뜨고("이대로 찾기"는 저장한 뒤 바로 찾기 시작, "나중에"는 다시 띄우지 않음), 그 밖에는 시트로 연다
// (첫 화면의 "내 회사" 줄, 오른쪽 "내 조건" 패널, 계정 메뉴의 내 정보, /?profile=1). 시트의 단추는 저장만 한다.
// app.js 다음에 읽혀 그 안의 el · icon · api · postJson · state · seal 등을 쓴다.
'use strict';

const profileCache = {data: null, loading: null};

async function loadProfile(force) {                        // → {company, tags, age, conditions, onboarding, receive, choices}. 실패하면 null
  if (profileCache.data && !force) return profileCache.data;
  if (!profileCache.loading || force) {
    profileCache.loading = api('/api/profile').then((response) => (response.ok ? response.json() : null)).catch(() => null)
      .then((data) => { if (data) profileCache.data = data; profileCache.loading = null; return data; });
  }
  return profileCache.loading;
}

function profileApplied(data) {                             // 저장된 내 정보를 화면의 다른 곳(고르기·패널·내 회사 줄)에도 알린다
  profileCache.data = data;
  state.tags = data.tags;
  if (data.conditions) state.conditions = data.conditions;
  paintConditions();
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

// ── 요약: 패널의 줄, 첫 화면의 "내 회사" 한 줄 ──
const CERT_SHORT = {벤처기업: '벤처', 기업부설연구소: '연구소', 연구전담부서: '전담부서', '특허 보유': '특허'};
const bandName = (list, value) => ((list || []).find((entry) => entry.value === value) || {}).name || '';
// 상시근로자·매출: 적은 수(12 → "12명", 3.5 → "3.5억 원", 0 → "매출 없음"). 예전에 구간을 골라 둔 계정은 구간 키가 글로 남아 있어 그 이름(10–49명)
function sizeText(choices, key, value) {
  if (typeof value === 'string') return bandName(choices[key], value);
  if (typeof value !== 'number' || !Number.isFinite(value)) return '';
  if (key === 'revenue' && value === 0) return '매출 없음';
  return value.toLocaleString('ko-KR', {maximumFractionDigits: 4}) + (key === 'employees' ? '명' : '억 원');
}
function sizeNumber(text, key) {                            // "1,200명" · "3억" · "3.5억 원" → 수(휴대폰 자판으로 단위·쉼표까지 적는다). 비면 '', 읽을 수 없으면 null
  const bare = String(text || '').replace(/[\s,]/g, '').replace(key === 'employees' ? /(?:명|인)$/ : /(?:억원|억|원)$/, '');
  if (!bare) return '';
  if (!/^\d+(?:\.\d+)?$/.test(bare)) return null;
  const number = Number(bare);
  return key === 'employees' && !Number.isInteger(number) ? null : number;
}

const placeNames = (company) => (company.places || []).map((place) => [place.region, place.city].filter(Boolean).join(' '));
const placeShort = (company) => {                           // 춘천 | 북구 외 2(첫 곳 + 나머지 수)
  const places = company.places || [], first = places[0];
  return first ? (first.city || first.region) + (places.length > 1 ? ` 외 ${places.length - 1}` : '') : '';
};

function companyRows(data) {                                // [[이름, 값]] — 아는 것만
  const company = data.company, choices = data.choices, rows = [];
  const add = (label, value) => { if (value) rows.push([label, value]); };
  add('소재지', placeNames(company).join(' · '));
  add('형태', company.applicant);
  add('업력', ageText(company.founded).replace('업력 ', ''));
  add('인원', sizeText(choices, 'employees', company.employees));
  add('매출', sizeText(choices, 'revenue', company.revenue));
  add('업종', company.industry.join(' · '));
  add('제품', company.product);
  add('인증', company.certs.map((cert) => CERT_SHORT[cert] || cert).join(' · '));
  add('대표자', company.leader.join(' · '));
  return rows;
}

function companyLine(data) {                                // 춘천 · 법인 중소기업 · 업력 4년 9개월 · 10–49명 · 벤처·연구소
  const company = data.company, choices = data.choices;
  return [placeShort(company), company.applicant, ageText(company.founded), sizeText(choices, 'employees', company.employees),
          company.certs.filter((cert) => cert !== choices.no_cert).map((cert) => CERT_SHORT[cert] || cert).join('·')].filter(Boolean).join(' · ');
}

function companyShort(data) { return [placeShort(data.company), data.company.applicant].filter(Boolean).join(' · '); }

// ── 설문 임시 저장: 고르는 대로 브라우저에 남겨, 새로고침하거나 창을 잘못 닫아도 다시 열면 이어서 고른다(하루 동안). 저장하면 지운다 ──
const DRAFT_HOURS = 24;
const qDraftKey = () => `qdraft:${state.name}`;               // 이름을 아직 모르면 남기지도 읽지도 않는다
function readQDraft() {
  if (!state.name) return null;
  try {
    const draft = JSON.parse(localStorage.getItem(qDraftKey()) || 'null');
    return draft && Date.now() - draft.at < DRAFT_HOURS * 3600e3 ? draft : null;
  } catch { return null; }
}
function writeQDraft(draft) { if (!state.name) return; try { if (draft) localStorage.setItem(qDraftKey(), JSON.stringify({...draft, at: Date.now()})); else localStorage.removeItem(qDraftKey()); } catch { /* 저장 못 해도 설문은 된다 */ } }

// ── 설문 ──
// mode: inline(에이전트 대화 안) | sheet. submit(kind, payload) → [답, 실패 문구]. kind: go(이대로 찾기) | later | save
function questionnaire(data, mode, submit) {
  const choices = data.choices, receive = data.receive || {available: false};
  const company = {...data.company, certs: [...data.company.certs], leader: [...data.company.leader], industry: [...(data.company.industry || [])],
                   places: (data.company.places || []).map((place) => ({...place}))};
  const earlier = regionsOf(data.conditions || state.conditions);
  if (!company.places.length && earlier.length === 1) company.places = [{region: earlier[0], city: ''}];       // 예전 첫 만남에서 고른 지역 하나
  let tags = [...data.tags];
  const pick = {time: receive.off ? '' : receive.time || '', mail: Boolean(receive.mail && receive.mail_ok), touched: false};
  const born = /^(\d{4})-(\d{2})(-\d{2})?$/.exec(company.founded || '');
  const when = {year: born ? born[1] : '', month: born ? String(Number(born[2])) : '', day: born && born[3] ? born[3] : ''};
  const errors = {}, paints = [];
  const snapshot = () => JSON.stringify({company: {...company, product: (company.product || '').trim()}, tags, time: pick.time, mail: pick.mail, year: when.year, month: when.month});
  const saved = snapshot();
  const draft = readQDraft();
  if (draft) {
    for (const key of Object.keys(company)) if (key in (draft.company || {})) company[key] = Array.isArray(company[key]) ? (Array.isArray(draft.company[key]) ? [...draft.company[key]] : company[key]) : draft.company[key] ?? '';      // 매출 0(매출 없음)도 남긴다
    if (Array.isArray(draft.tags)) tags = [...draft.tags];
    if (receive.available && (draft.time !== pick.time || draft.mail !== pick.mail)) Object.assign(pick, {time: draft.time || '', mail: Boolean(draft.mail && receive.mail_ok), touched: true});
    when.year = draft.year || ''; when.month = draft.month || '';
  }
  const dirty = () => snapshot() !== saved;
  const keepDraft = () => writeQDraft(dirty() ? JSON.parse(snapshot()) : null);
  const known = new Set(choices.taxonomy.map((entry) => tagKey(entry.name)));
  const grouped = new Set(choices.tag_groups.flatMap((group) => group.tags.map(tagKey)));
  const hasTag = (name) => tags.some((tag) => tagKey(tag) === tagKey(name));
  const stem = (city) => String(city || '').replace(/\s+/g, '').replace(/(.{2,})[시군구]$/, '$1');
  const form = el('div', {class: 'qform ' + (mode === 'inline' ? 'inline' : 'modal')});

  // 설립 연월 → "YYYY-MM"(전에 날까지 적었고 연월이 같으면 날도 둔다). 비우면 모름, 틀리면 null
  const foundedValue = () => {
    const year = when.year.trim(), month = when.month.trim();
    if (!year && !month) return '';
    const y = Number(year), m = Number(month), now = new Date();
    if (!/^\d{4}$/.test(year) || !/^\d{1,2}$/.test(month) || m < 1 || m > 12 || y < 1900) return null;
    if (y > now.getFullYear() || (y === now.getFullYear() && m > now.getMonth() + 1)) return null;
    const head = `${y}-${String(m).padStart(2, '0')}`;
    return born && head === `${born[1]}-${born[2]}` && when.day ? head + when.day : head;
  };
  const answered = {
    region: () => company.places.length > 0, applicant: () => Boolean(company.applicant), founded: () => Boolean(foundedValue()),
    employees: () => company.employees !== '', revenue: () => company.revenue !== '', industry: () => company.industry.length > 0,
    product: () => Boolean(company.product.trim()), certs: () => company.certs.length > 0, leader: () => company.leader.length > 0,
    tags: () => tags.length > 0, time: () => receive.available && pick.touched, mail: () => receive.available && pick.touched,
  };
  const SECTIONS = [
    {key: 'company', title: '회사', rows: ['applicant', 'founded', 'employees', 'revenue', 'region']},      // 소재지 칩(17개)은 자리를 많이 차지해 맨 아래로
    {key: 'work', title: '하는 일', rows: ['industry', 'product']},
    {key: 'certs', title: '인증·대표자', rows: ['certs', 'leader']},
    {key: 'tags', title: '관심 분야', rows: ['tags']},
    ...(receive.available ? [{key: 'receive', title: '받아 보기', rows: ['time', 'mail']}] : []),
  ];

  const repaint = () => {
    const active = document.activeElement, key = active && form.contains(active) ? active.dataset.k : '';
    for (const paint of paints) paint();
    if (key && document.activeElement !== active) {
      const again = [...form.querySelectorAll('[data-k]')].find((node) => node.dataset.k === key);
      if (again) again.focus({preventScroll: true});
    }
  };
  // 칩 묶음. options() → [{value, name, soft, disabled}], on(option), choose(option)
  const chips = (key, options, on, choose, className) => {
    const box = el('div', {class: 'qchips' + (className ? ' ' + className : ''), role: 'group'});
    paints.push(() => box.replaceChildren(...options().map((option) => {
      const button = el('button', {type: 'button', class: 'qchip' + (option.soft ? ' soft' : ''), 'aria-pressed': String(Boolean(on(option))),
                                   'data-k': `${key}:${option.value}`}, el('span', {text: option.name}));
      button.disabled = Boolean(option.disabled);
      button.addEventListener('click', () => { choose(option); delete errors[key]; repaint(); });
      return button;
    })));
    return box;
  };
  const single = (key, list, unknown) => chips(key, () => [...list.map((entry) => (typeof entry === 'string' ? {value: entry, name: entry} : entry)),
                                                            ...(unknown ? [{value: '', name: unknown, soft: true}] : [])],
                                               (option) => company[key] === option.value,
                                               (option) => { company[key] = company[key] === option.value && option.value ? '' : option.value; });
  const multi = (key, list, none) => chips(key, () => [...list.map((entry) => (typeof entry === 'string' ? {value: entry, name: entry} : entry)), {value: none, name: none, soft: true}],
                                           (option) => company[key].includes(option.value),
                                           (option) => {
                                             const on = company[key].includes(option.value);
                                             if (on) company[key] = company[key].filter((value) => value !== option.value);
                                             else company[key] = option.value === none ? [none] : [...company[key].filter((value) => value !== none), option.value];
                                           });
  const errorLine = (key) => {
    const line = el('p', {class: 'qerr', role: 'alert'});
    paints.push(() => { line.textContent = errors[key] || ''; line.hidden = !errors[key]; });
    return line;
  };
  const row = (key, label, ...content) => el('div', {class: 'qrow', 'data-row': key}, el('div', {class: 'qlabel', text: label}), el('div', {class: 'qvalue'}, ...content, errorLine(key)));

  // 회사
  // 소재지: 여러 곳(본사·지사·공장 등). 시도를 여러 개 고르고, 고른 시도마다 시군구도 여러 개 고를 수 있다(안 고르면 시도만)
  const pickedRegions = () => [...new Set(company.places.map((place) => place.region))];
  const setCities = (region, cities) => {                    // 그 시도의 곳들을 첫 자리에서 바꾼다(첫 곳이 본래 자리를 지키게)
    const at = company.places.findIndex((place) => place.region === region);
    const rest = company.places.filter((place) => place.region !== region);
    const mine = cities.length ? cities.map((city) => ({region, city})) : [{region, city: ''}];
    rest.splice(at < 0 ? rest.length : at, 0, ...mine);
    company.places = rest;
  };
  const cityBox = el('div', {class: 'qsubs'});
  paints.push(() => {
    const pickedCities = (region) => company.places.filter((place) => place.region === region && place.city).map((place) => stem(place.city));
    const cityNames = (region) => {                          // 목록의 시군 + 목록에 없는데 적혀 있는 것(예: 광역시의 구를 대화에서 저장한 것)
      const listed = choices.cities[region] || [];
      return [...listed, ...pickedCities(region).filter((name) => !listed.includes(name))];
    };
    const shown = pickedRegions().filter((region) => cityNames(region).length);
    cityBox.hidden = !shown.length;
    cityBox.replaceChildren(...shown.map((region) => {
      const picked = pickedCities(region);
      const box = el('div', {class: 'qchips', role: 'group', 'aria-label': `${region} 시군구`}, ...cityNames(region).map((name) => {
        const button = el('button', {type: 'button', class: 'qchip', 'aria-pressed': String(picked.includes(name)), 'data-k': `city:${region}:${name}`}, el('span', {text: name}));
        button.addEventListener('click', () => {
          setCities(region, picked.includes(name) ? picked.filter((city) => city !== name) : [...picked, name]);
          delete errors.region;
          repaint();
        });
        return button;
      }));
      return el('div', {class: 'qsub'}, ...(shown.length > 1 ? [el('div', {class: 'qsubhead', text: region})] : []), box);
    }));
  });
  const regionChips = chips('region', () => choices.regions.map((name) => ({value: name, name})), (option) => company.places.some((place) => place.region === option.value),
                            (option) => {
                              const on = company.places.some((place) => place.region === option.value);
                              company.places = on ? company.places.filter((place) => place.region !== option.value) : [...company.places, {region: option.value, city: ''}];
                            });
  const yearInput = el('input', {type: 'text', inputmode: 'numeric', maxlength: '4', class: 'qinput year', 'aria-label': '설립 연도', autocomplete: 'off', 'data-k': 'year'});
  const monthInput = el('input', {type: 'text', inputmode: 'numeric', maxlength: '2', class: 'qinput month', 'aria-label': '설립 월', autocomplete: 'off', 'data-k': 'month'});
  yearInput.value = when.year;
  monthInput.value = when.month;
  const ageLine = el('span', {class: 'qcalc'});
  const foundedChanged = () => {
    when.year = yearInput.value.replace(/\D/g, '');
    when.month = monthInput.value.replace(/\D/g, '');
    const value = foundedValue();
    ageLine.textContent = value ? ageText(value) : '';
    delete errors.founded;
    paintProgress();
  };
  yearInput.addEventListener('input', () => { foundedChanged(); if (yearInput.value.length === 4 && !monthInput.value) monthInput.focus(); });
  monthInput.addEventListener('input', foundedChanged);
  ageLine.textContent = foundedValue() ? ageText(foundedValue()) : '';
  // 상시근로자·매출: 수를 적는다(비우면 모름). 예전에 구간을 골라 둔 계정은 칸을 비우고 그 구간 이름을 흐리게 보인다: 비운 채 두면 구간을
  // 그대로 두고, 수를 적으면 그 수로 바꾸며, 빈 칸에서 지우기 키를 누르면 구간도 지운다(모름). 읽을 수 없는 글은 그대로 두었다가 저장할 때 알린다
  const isBand = (key, value) => typeof value === 'string' && Boolean(bandName(choices[key], value));
  const sizeInputs = {};
  const sizeRow = (key, unit, mode) => {
    let band = isBand(key, company[key]) ? company[key] : company[key] !== '' && isBand(key, data.company[key]) ? data.company[key] : '';
    const input = el('input', {type: 'text', inputmode: mode, maxlength: '14', class: 'qinput size', 'aria-label': key === 'employees' ? '상시근로자 수' : '최근 매출',
                               autocomplete: 'off', 'data-k': key});
    input.value = typeof company[key] === 'number' ? String(company[key]) : isBand(key, company[key]) ? '' : company[key];
    input.placeholder = bandName(choices[key], band).replace(/\s*(?:명|인|억|억 원)$/, '');     // 단위는 칸 옆에 따로 있다("10–49명 명"이 되지 않게)
    const changed = () => {
      const number = sizeNumber(input.value, key);
      company[key] = number === '' ? band : number === null ? input.value : number;
      if (errors[key]) { delete errors[key]; repaint(); } else paintProgress();
    };
    input.addEventListener('input', changed);
    input.addEventListener('blur', () => {                     // 적은 단위·쉼표는 칸에서 덜어 수만 남긴다("1,200명" 옆에 "명"이 겹치지 않게)
      const number = sizeNumber(input.value, key);
      if (typeof number === 'number') input.value = String(number);
    });
    input.addEventListener('keydown', (event) => {
      if (!band || input.value || (event.key !== 'Backspace' && event.key !== 'Delete')) return;
      band = '';
      input.placeholder = '';
      changed();
    });
    sizeInputs[key] = input;
    return el('div', {class: 'qinline'}, input, el('span', {text: unit}));
  };
  // 하는 일
  const industries = () => [...choices.industries, ...company.industry.filter((name) => !choices.industries.includes(name))];
  const productInput = el('input', {type: 'text', class: 'qinput wide', maxlength: String(choices.product_chars || 80), 'aria-label': '주력 제품·기술', autocomplete: 'off', 'data-k': 'product'});
  productInput.value = company.product || '';
  productInput.addEventListener('input', () => { company.product = productInput.value; delete errors.product; paintProgress(); });
  // 관심 분야: 묶음마다 칩. 목록에 없는 태그는 마지막 묶음 끝에, 그 뒤에 "직접 적기"
  const max = choices.max_tags || 20;
  const toggleTag = (name) => { tags = hasTag(name) ? tags.filter((tag) => tagKey(tag) !== tagKey(name)) : [...tags, name]; };
  const tagOption = (name) => ({value: name, name, disabled: !hasTag(name) && tags.length >= max});
  const groups = choices.tag_groups.map((group, index) => {
    const last = index === choices.tag_groups.length - 1;
    const box = chips('tag', () => [...group.tags.map(tagOption), ...(last ? tags.filter((tag) => !grouped.has(tagKey(tag))).map(tagOption) : [])],
                      (option) => hasTag(option.value), (option) => toggleTag(option.value));
    if (last) box.classList.add('custom-end');
    return el('div', {class: 'qgroup'}, el('p', {text: group.name}), box);
  });
  const adder = el('span', {class: 'qadd'});
  const lastBox = groups.length ? groups[groups.length - 1].querySelector('.qchips') : null;
  let adding = false;
  const paintAdder = () => {
    if (adding) {
      const field = el('input', {type: 'text', class: 'qinput tagfield', maxlength: '20', 'aria-label': '관심 분야 직접 적기', autocomplete: 'off', 'data-k': 'tagfield'});
      const finish = (keep) => {
        if (!adding) return;
        adding = false;
        const text = field.value.replace(/\s+/g, ' ').trim();
        if (keep && text && !hasTag(text) && tags.length < max) {
          const hit = choices.taxonomy.find((entry) => tagKey(entry.name) === tagKey(text));
          tags = [...tags, hit ? hit.name : text];
        }
        repaint();
      };
      field.addEventListener('keydown', (event) => {
        if (event.isComposing) return;
        if (event.key === 'Enter') { event.preventDefault(); finish(true); setTimeout(() => { const again = form.querySelector('[data-k="tag:+"]'); if (again) again.focus(); }); }
        else if (event.key === 'Escape') { event.stopPropagation(); finish(false); }
      });
      field.addEventListener('blur', () => finish(true));
      adder.replaceChildren(field);
      setTimeout(() => field.focus());
    } else {
      const open = el('button', {type: 'button', class: 'qchip soft', 'data-k': 'tag:+'}, el('span', {text: '＋ 직접 적기'}));
      open.disabled = tags.length >= max;
      open.addEventListener('click', () => { adding = true; paintAdder(); });
      adder.replaceChildren(open);
    }
    if (lastBox && adder.parentNode !== lastBox) lastBox.append(adder);
  };
  paints.push(() => { if (!adding) paintAdder(); else if (lastBox && adder.parentNode !== lastBox) lastBox.append(adder); });
  const tagCount = el('small');
  paints.push(() => { tagCount.textContent = tags.length ? `${tags.length}개 고름` : ''; });
  // 받아 보기: 데일리 보고 시각(받지 않음 = 멈춤)과 메일
  const times = () => {
    const list = [...(receive.times || [])];
    if (pick.time && !list.includes(pick.time)) list.push(pick.time);
    return [...list.sort().map((time) => ({value: time, name: time})), {value: '', name: '받지 않음', soft: true}];
  };
  const timeChips = chips('time', times, (option) => pick.time === option.value, (option) => { pick.time = option.value; pick.touched = true; });
  const mailChips = chips('mail', () => [{value: 'on', name: '메일로도 받기', disabled: !receive.mail_ok || !pick.time}, {value: 'off', name: '여기에서만', disabled: !pick.time}],
                          (option) => pick.time !== '' && (option.value === 'on') === pick.mail, (option) => { pick.mail = option.value === 'on'; pick.touched = true; });

  const rows = {
    region: row('region', '소재지', regionChips, cityBox),
    applicant: row('applicant', '기업 형태', single('applicant', choices.applicants, '모름')),
    founded: row('founded', '설립', el('div', {class: 'qinline'}, yearInput, el('span', {text: '년'}), monthInput, el('span', {text: '월'}), ageLine)),
    employees: row('employees', '상시근로자', sizeRow('employees', '명', 'numeric')),
    revenue: row('revenue', '최근 매출', sizeRow('revenue', '억 원', 'decimal')),
    industry: row('industry', '업종', chips('industry', () => industries().map((name) => ({value: name, name})), (option) => company.industry.includes(option.value),
                                            (option) => { company.industry = company.industry.includes(option.value) ? company.industry.filter((name) => name !== option.value) : [...company.industry, option.value]; })),
    product: row('product', '주력 제품·기술', productInput),
    certs: row('certs', '인증·보유', multi('certs', choices.certs, choices.no_cert)),
    leader: row('leader', '대표자', multi('leader', choices.leaders.map((entry) => ({value: entry.value, name: entry.name})), choices.no_leader)),
    tags: el('div', {class: 'qtags', 'data-row': 'tags'}, ...groups, errorLine('tags')),
    time: row('time', '데일리 보고', timeChips),
    mail: row('mail', '메일', mailChips),
  };
  // 단계 표시: 고른 것이 있는 묶음은 채운다. 누르면 그 묶음으로
  const steps = el('div', {class: 'qsteps'});
  const stepButtons = SECTIONS.map((section, index) => {
    const button = el('button', {type: 'button', 'data-k': 'step:' + section.key}, el('b', {text: String(index + 1)}), el('span', {text: section.title}));
    button.addEventListener('click', () => { const target = form.querySelector(`[data-sec="${section.key}"]`); if (target) target.scrollIntoView({block: 'start', behavior: 'smooth'}); });
    steps.append(button);
    return button;
  });
  const count = el('span', {class: 'qcount'});
  const paintProgress = () => {
    SECTIONS.forEach((section, index) => stepButtons[index].classList.toggle('done', section.rows.some((key) => answered[key]())));
    const total = Object.keys(answered).filter((key) => answered[key]()).length;
    count.textContent = total ? `${total}개 항목 고름` : '';
    keepDraft();
  };
  paints.push(paintProgress);
  const sections = SECTIONS.map((section) => el('section', {class: 'qsec', 'data-sec': section.key},
                                                el('h3', null, el('span', {text: section.title}), section.key === 'tags' ? tagCount : null),
                                                ...section.rows.map((key) => rows[key])));

  // 단추
  const formError = errorLine('form');
  const busy = (button, on) => { button.disabled = on; button.classList.toggle('waiting', on); };
  const collect = () => ({company: {...company, product: company.product.trim(), founded: foundedValue() || ''},
                          tags: [...tags], ...(receive.available ? {receive: {time: pick.time, mail: pick.mail}} : {})});
  const send = async (kind, button) => {
    if (button.disabled) return;
    if (kind !== 'later' && foundedValue() === null) {
      errors.founded = '설립 연월을 확인해 주세요.';
      repaint();
      rows.founded.scrollIntoView({block: 'center', behavior: 'smooth'});
      return;
    }
    const unreadable = kind === 'later' ? '' : ['employees', 'revenue'].find((key) => sizeNumber(sizeInputs[key].value, key) === null);
    if (unreadable) {
      errors[unreadable] = unreadable === 'employees' ? '상시근로자 수를 확인해 주세요.' : '최근 매출을 확인해 주세요.';
      repaint();
      rows[unreadable].scrollIntoView({block: 'center', behavior: 'smooth'});
      return;
    }
    busy(button, true);
    const [reply, failed] = await submit(kind, kind === 'later' ? {} : collect());
    busy(button, false);
    if (!failed) { writeQDraft(null); return; }
    const field = reply && reply.field === 'city' ? 'region' : reply && reply.field === 'receive' ? 'time' : reply && rows[reply.field] ? reply.field : 'form';
    errors[field] = failed;
    repaint();
    (field === 'form' ? formError : rows[field]).scrollIntoView({block: 'center', behavior: 'smooth'});
  };
  const main = el('button', {type: 'button', class: 'pill solid keep qgo', 'data-k': 'go'}, el('span', {text: mode === 'inline' ? '이대로 찾기' : '저장'}));
  main.addEventListener('click', () => send(mode === 'inline' ? 'go' : 'save', main));
  const foot = el('div', {class: 'qfoot'}, main);
  if (mode === 'inline') {
    const later = el('button', {type: 'button', class: 'pill keep ghost', 'data-k': 'later'}, el('span', {text: '나중에'}));
    later.addEventListener('click', () => send('later', later));
    foot.append(later);
  }
  foot.append(el('span', {class: 'spacer'}), count);
  form.append(steps, ...sections, formError, foot);
  repaint();
  form.isDirty = dirty;
  form.forgetDraft = () => writeQDraft(null);
  form.nudge = () => { main.classList.remove('nudge'); void main.offsetWidth; main.classList.add('nudge'); main.focus({preventScroll: true}); };
  form.scrollToSection = (key) => { const target = form.querySelector(`[data-sec="${key}"]`); if (target) target.scrollIntoView({block: 'start'}); };
  return form;
}

// ── 에이전트 대화 끝에 뜨는 설문 ──
function questionnaireCard() {
  const slot = el('div', {class: 'qslot'}, el('p', {class: 'waiting'}, el('span', {class: 'spinner'})));
  const node = el('article', {class: 'msg assistant onboard'}, seal(), el('div', {class: 'content'}, el('p', {class: 'lead', text: '회사에 맞는 공고만 골라 드릴게요.'}), slot));
  const submit = async (kind, payload) => {
    if (kind === 'later') {
      const [reply, failed] = await postJson('/api/profile', {onboarding: 'later'});
      if (!reply || failed) return [reply, failed || '저장하지 못했습니다.'];
      profileApplied(reply);
      if (state.desk) state.desk.questionnaire = false;
      dropQuestionnaire();
      return [reply, ''];
    }
    const now = state.conditions || {}, regions = regionsOf(now);
    const [reply, failed] = await postJson('/api/assistant', {action: 'start', ...payload, nationwide: now.nationwide !== false,
                                                              regions: regions.length ? regions : [...new Set(payload.company.places.map((place) => place.region))]});
    if (!reply || failed) return [reply, failed || '저장하지 못했습니다.'];
    if (Array.isArray(reply.tasks)) state.desk = reply;
    const fresh = await loadProfile(true);
    if (fresh) profileApplied(fresh);
    loadStatus().catch(() => {});                           // 고른 지역이 검색 조건이, 고른 분야가 관심 분야가 됐다
    watchDesk().catch(() => {});
    await openConversation(state.desk.conversation_id);     // 첫 보고를 하는 중인 것이 대화 끝에 보인다
    return [reply, ''];
  };
  loadProfile(true).then((data) => {
    if (!data) { slot.replaceChildren(el('p', {class: 'none', text: '내 정보를 받지 못했습니다.'})); return; }
    profileApplied(data);
    slot.replaceChildren(questionnaire(data, 'inline', submit));
    if (node.isConnected) node.scrollIntoView({block: 'start'});      // 대화 기록이 있어도 설문의 처음부터 보인다
  });
  return node;
}

function dropQuestionnaire() {                              // 대화 끝의 설문을 거둔다(고르거나 미뤘다, 또는 시트에서 저장했다)
  const card = $('thread').querySelector('.onboard');
  if (card) card.remove();
  if (!$('thread').childElementCount) document.body.classList.add('empty');
  deskChrome();
}

// ── 시트: 어디서 열든 같은 설문. 저장만 한다 ──
const sheetUi = {back: null, form: null};

async function openSheet(section) {
  const sheet = $('qsheet'), body = $('qsheetbody');
  if (sheet.hidden) sheetUi.back = document.activeElement;
  closeMenus();
  sheet.hidden = false;
  document.body.classList.add('sheet-open');
  body.replaceChildren(el('p', {class: 'waiting'}, el('span', {class: 'spinner'})));
  $('qsheetbox').focus({preventScroll: true});
  const data = await loadProfile(true);
  if (sheet.hidden) return;
  if (!data) { body.replaceChildren(el('p', {class: 'none', text: '내 정보를 받지 못했습니다.'})); return; }
  profileApplied(data);
  const form = questionnaire(data, 'sheet', async (kind, payload) => {
    const [reply, failed] = await postJson('/api/profile', {...payload, ...(data.onboarding ? {} : {onboarding: 'done'})});
    if (!reply || failed) return [reply, failed || '저장하지 못했습니다.'];
    profileApplied(reply);
    closeSheet();
    watchDesk().catch(() => {});                             // 데일리 보고의 시각·메일, 대화 끝의 설문을 다시 본다
    return [reply, ''];
  });
  sheetUi.form = form;
  body.replaceChildren(form);
  body.scrollTop = 0;
  if (section) form.scrollToSection(section);
}

function closeSheet() {
  const sheet = $('qsheet');
  if (sheet.hidden) return;
  sheetUi.form = null;
  sheet.hidden = true;
  document.body.classList.remove('sheet-open');
  $('qsheetbody').replaceChildren();
  if (sheetUi.back && document.contains(sheetUi.back)) sheetUi.back.focus({preventScroll: true});
  sheetUi.back = null;
}

function softClose() {                                      // 바깥 누르기 · Esc: 고친 것이 있으면 닫지 않고 저장 단추를 흔든다
  if (sheetUi.form && sheetUi.form.isDirty()) sheetUi.form.nudge(); else closeSheet();
}
$('qsheetclose').addEventListener('click', () => { if (sheetUi.form) sheetUi.form.forgetDraft(); closeSheet(); });
$('qsheet').addEventListener('click', (event) => { if (event.target === $('qsheet')) softClose(); });
document.addEventListener('keydown', (event) => {
  if (event.key !== 'Escape' || $('qsheet').hidden || (document.activeElement && document.activeElement.classList.contains('tagfield'))) return;
  event.stopPropagation();
  event.preventDefault();
  softClose();
}, true);
$('profile-open').addEventListener('click', () => {
  $('usermenu').hidden = true;
  $('user').setAttribute('aria-expanded', 'false');
  openSheet();
});
