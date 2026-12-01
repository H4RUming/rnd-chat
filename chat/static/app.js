// 채팅 화면. 모델의 답과 도구 결과는 신뢰할 수 없는 글이므로 innerHTML 을 쓰지 않고 DOM 노드로만 그린다.
'use strict';

const API_HEADERS = {'Content-Type': 'application/json', 'X-Requested-With': 'rnd-chat'};
const SVG = 'http://www.w3.org/2000/svg';
const $ = (id) => document.getElementById(id);
const root = document.documentElement;
const state = {conversation: null, conversations: [], fresh: null, limit: 4000, name: '', attachments: [], uploading: 0,      // fresh: 새 대화에서 보낸 답(번호를 받기 전). busy 는 아래 streams 에서
               sources: new Map(),           // sources: 이 대화에서 도구가 찾은 자료(번호 → 자료). 답의 [번호] 가 가리킨다.
               view: null, title: '', kind: '', desk: null,      // view: 메뉴에서 연 화면(search | docs | tools …). 없으면 대화를 보고 있다. desk: 에이전트의 상태
               drawer: null, plan: null, planId: '',         // drawer: 오른쪽에 연 것(desk = 챙기는 것 | plan = 준비할 것), plan: 열어 둔 준비할 것
               added: new Set(), agentEmpty: false, account: null};   // added: 에이전트가 스스로 데일리 보고에 넣은 주제
const KIND = {pdf: 'PDF', docx: '워드 문서', xlsx: '엑셀', hwp: '한글 문서', hwpx: '한글 문서'};
const hasTable = (text) => /\|[^\n]*\n\s*\|?\s*:?-{2,}/.test(text || '');
const TOOLS = {
  search: '공고 검색', fetch: '공고 본문 읽기', search_notices: '진행 중 공고 검색', get_notice: '공고 상세 확인', read_document: '첨부 문서 읽기',
  open_link: '링크 열기', view_link: '링크 화면 보기', search_history: '공고 이력 검색', count_history: '공고 이력 집계',
  get_history_notice: '이력 공고 상세 확인', read_history_document: '이력 첨부 읽기', view_history_document: '이력 첨부 보기',
  history_status: '이력 자료 범위 확인', search_projects: 'NTIS 과제 검색', count_projects: 'NTIS 과제 집계', get_project: 'NTIS 과제 상세 확인',
  search_results: 'NTIS 성과 검색', count_results: 'NTIS 성과 집계', search_reports: 'NTIS 연구보고서 검색', lookup_term: 'NTIS 용어사전 조회',
  save_task: '맡긴 일 저장', delete_task: '맡긴 일 지우기', save_note: '메모 적기', delete_note: '메모 지우기', lookup_class_code: 'NTIS 분류코드 조회', ntis_status: 'NTIS 연결 확인', create_document: '워드 문서 만들기', create_spreadsheet: '엑셀 파일 만들기',
  edit_document: '문서 고치기', inspect_document: '문서 들여다보기', review_all: '전체 결과 확인', related_terms: 'NTIS 가까운 검색어',
  send_mail: '메일 보내기', run_task_now: '지금 해 보기', ask_user: '물어보기', save_checklist: '준비할 것 정리', search_web: '웹 검색',
  get_history_requirements: '이력 공고 자격 확인', update_profile: '내 정보 저장',
};
// 답을 기다리는 동안의 진행 줄: 도구 → 지금 하는 일
const STAGES = {
  search: '공고 찾는 중', search_notices: '공고 찾는 중', fetch: '공고문 읽는 중', get_notice: '공고문 읽는 중', read_document: '첨부 읽는 중',
  search_history: '지난 공고 찾는 중', count_history: '지난 공고 세는 중', get_history_notice: '지난 공고 읽는 중', get_history_requirements: '지난 공고 자격 보는 중',
  read_history_document: '지난 공고 첨부 읽는 중', view_history_document: '지난 공고 첨부 보는 중', history_status: '자료 범위 보는 중',
  search_web: '웹에서 찾는 중', open_link: '원문 여는 중', view_link: '원문 화면 보는 중',
  search_projects: 'NTIS 과제 찾는 중', count_projects: 'NTIS 과제 세는 중', get_project: 'NTIS 과제 읽는 중', search_results: 'NTIS 성과 찾는 중',
  count_results: 'NTIS 성과 세는 중', search_reports: 'NTIS 보고서 찾는 중', lookup_term: '용어 찾는 중', related_terms: '검색어 넓히는 중',
  review_all: '전체 결과 확인하는 중', ask_user: '물어볼 것 정리하는 중', save_checklist: '준비할 것 정리하는 중', send_mail: '메일 보내는 중',
  run_task_now: '맡긴 일 시작하는 중', save_task: '맡긴 일 저장하는 중', delete_task: '맡긴 일 지우는 중', save_note: '메모 적는 중', delete_note: '메모 지우는 중', update_profile: '내 정보 저장하는 중',
  create_document: '문서 만드는 중', create_spreadsheet: '엑셀 만드는 중', edit_document: '문서 고치는 중', inspect_document: '문서 살펴보는 중',
};
const SERVERS = {bizinfo: '진행 중 공고', history: '공고 이력', ntis: 'NTIS 과제·성과', linkreader: '링크·첨부 읽기'};
const ARGS = {
  query: '검색어', query_text: '검색어', limit: '개수', offset: '건너뛰기', year_from: '시작 연도', year_to: '끝 연도', ministry: '부처', organization: '기관',
  region: '지역', category: '분야', group_by: '묶는 기준', notice_id: '공고 번호', project_number: '과제 번호', url: '주소', kind: '종류', file_id: '파일',
  filename: '파일 이름', edits: '고칠 곳', sheets: '시트', blocks: '내용', markdown: '내용', status: '상태', sort: '정렬', search_in: '찾는 범위', table: '표',
  pages: '쪽', title: '제목', what: '할 일', days: '요일', time: '시각', notify: '알림', mail: '메일', paused: '멈춤', task_id: '일', note_id: '메모', text: '내용', from_paragraph: '시작 문단', attachment_id: '첨부', publisher: '발행처', program: '사업', id: '번호', agency: '소관',
  and_text: '함께 있는 말', criteria: '조건', tool: '검색 도구', arguments: '검색 조건', words: '낱말',
  subject: '제목', body: '내용', questions: '질문', items: '항목', due: '마감', date: '날짜', topics: '주제',
};

function el(tag, props, ...children) {
  const node = document.createElement(tag);
  for (const [key, value] of Object.entries(props || {})) {
    if (key === 'class') node.className = value; else if (key === 'text') node.textContent = value; else node.setAttribute(key, value);
  }
  for (const child of children) if (child) node.append(child);
  return node;
}

function icon(name) {
  const svg = document.createElementNS(SVG, 'svg'), use = document.createElementNS(SVG, 'use');
  use.setAttribute('href', '#i-' + name);
  svg.setAttribute('aria-hidden', 'true');
  svg.append(use);
  return svg;
}

function iconButton(name, label, handler) {
  const button = el('button', {type: 'button', class: 'icon', 'aria-label': label, title: label}, icon(name));
  button.addEventListener('click', handler);
  return button;
}

function seal() {
  const mark = icon('logo');
  mark.classList.add('logo');
  return mark;
}

async function api(path, options) {
  const response = await fetch(path, options);
  if (response.status === 401) { location.assign('/login'); throw new Error('login'); }
  return response;
}

async function copyText(text) {
  try {
    await navigator.clipboard.writeText(text);            // https 나 localhost 에서만 된다
  } catch {
    const area = el('textarea', {class: 'offscreen'});     // 내부망 http 주소에서는 옛 방식으로
    area.value = text;
    document.body.append(area);
    area.select();
    document.execCommand('copy');
    area.remove();
  }
}

function flash(button, name) {                             // 복사 버튼을 잠깐 체크 표시로
  button.replaceChildren(icon('check'));
  setTimeout(() => button.replaceChildren(icon(name)), 1200);
}

// ── 마크다운을 DOM 으로 ────────────────────────────────────────────────
function safeUrl(url) {
  try {
    const parsed = new URL(url, location.origin);
    return parsed.protocol === 'http:' || parsed.protocol === 'https:' ? parsed.href : null;
  } catch { return null; }
}

function link(text, url) {
  const href = safeUrl(url);
  return href ? el('a', {href, target: '_blank', rel: 'noopener noreferrer', text}) : document.createTextNode(text);
}

const INLINE = /(`[^`\n]+`)|(\*\*[^*\n]+\*\*)|(\[[^\]\n]+\]\((?:[^()\s]|\([^()\s]*\))+\))|(https?:\/\/[^\s<>()"']+[^\s<>()"'.,;:!?])/g;
const CITE = /((?:\[\d{1,3}(?:\s*,\s*\d{1,3})*\])+)(?!\()/g;       // [3] · [3][5] · [3, 5]  (마크다운 링크 [글](주소) 는 아니다)

function plain(parent, text) {
  let last = 0;
  for (const match of text.matchAll(INLINE)) {
    if (match.index > last) parent.append(text.slice(last, match.index));
    const token = match[0];
    if (match[1]) parent.append(el('code', {text: token.slice(1, -1)}));
    else if (match[2]) parent.append(plain(el('strong'), token.slice(2, -2)));
    else if (match[3]) { const cut = token.indexOf(']('); parent.append(link(token.slice(1, cut), token.slice(cut + 2, -1))); }
    else parent.append(link(token, token));
    last = match.index + token.length;
  }
  if (last < text.length) parent.append(text.slice(last));
  return parent;
}

function sentenceStart(text) {
  // 형광펜을 시작할 자리: 번호 바로 앞 문장의 처음. 굵은 글·링크 한가운데나 날짜("2026. 12. 17.")에서는 끊지 않는다.
  const spans = [...text.matchAll(INLINE)].map((match) => [match.index, match.index + match[0].length]);
  let start = 0;
  for (const match of text.matchAll(/[.!?](\s+)(?=\S)/g)) {
    const at = match.index;
    if (text[at] === '.' && /\d/.test(text[at - 1] || '')) continue;
    if (spans.some(([from, to]) => at >= from && at < to)) continue;
    start = at + 1 + match[1].length;
  }
  return start;
}

// 도구가 매긴 번호는 대화 전체에서 이어지므로 크고 들쭉날쭉하다. 화면에는 답마다 처음 나온 순서대로 1, 2, 3 … 으로 보여 준다.
let shownAs = new Map();
const shown = (number) => String(shownAs.get(number) || number);

function citedNumbers(text) {                               // 답에서 가리킨 자료 번호(처음 나온 순서)
  const numbers = [];
  for (const match of (text || '').matchAll(CITE)) {
    for (const digits of match[1].match(/\d+/g)) if (state.sources.has(Number(digits)) && !numbers.includes(Number(digits))) numbers.push(Number(digits));
  }
  return numbers;
}

function refChip(number) {
  const source = state.sources.get(number);
  return el('a', {class: 'ref', href: safeUrl(source.url) || '#', target: '_blank', rel: 'noopener noreferrer', 'data-n': String(number), text: shown(number),
                  'aria-label': `출처 ${shown(number)}: ${source.title}`});
}

function inline(parent, text) {
  // 출처 번호가 붙은 문장은 형광펜으로 칠하고 번호를 단다. 모르는 번호는 글 그대로 둔다.
  let last = 0;
  for (const match of text.matchAll(CITE)) {
    const numbers = [...new Set(match[1].match(/\d+/g).map(Number))].filter((number) => state.sources.has(number));
    if (!numbers.length) continue;
    const segment = text.slice(last, match.index), cut = sentenceStart(segment);
    plain(parent, segment.slice(0, cut));
    const marked = segment.slice(cut).replace(/\s+$/, '');
    if (marked.trim()) parent.append(plain(el('span', {class: 'hl', tabindex: '0', role: 'link', 'data-n': numbers.join(' ')}), marked));
    for (const number of numbers) parent.append(refChip(number));
    last = match.index + match[0].length;
  }
  plain(parent, text.slice(last));
  return parent;
}

const cells = (line) => line.trim().replace(/^\||\|$/g, '').split('|').map((cell) => cell.trim());
const isRule = (line) => /^\s*\|?\s*:?-{2,}:?\s*(\|\s*:?-{2,}:?\s*)*\|?\s*$/.test(line);
const LIST = /^\s*([-*•]|\d+[.)])\s+/;

// 글자 폭으로 센 길이: 한글·한자는 두 칸, 나머지는 한 칸(화면 글꼴이 고정폭이라 칸 수가 곧 너비다).
const columns = (text) => { let n = 0; for (const ch of text) n += ch.codePointAt(0) >= 0x1100 ? 2 : 1; return n; };

function markdown(text) {
  shownAs = new Map(citedNumbers(text).map((number, index) => [number, index + 1]));
  const fragment = document.createDocumentFragment();
  const lines = text.replace(/\r/g, '').split('\n');
  let i = 0;
  while (i < lines.length) {
    const line = lines[i];
    if (!line.trim()) { i++; continue; }
    if (line.trim().startsWith('```')) {                         // 코드 블록
      const language = line.trim().slice(3).trim(), body = [];
      for (i++; i < lines.length && !lines[i].trim().startsWith('```'); i++) body.push(lines[i]);
      i++;
      const code = body.join('\n');
      const copy = iconButton('copy', '코드 복사', () => { copyText(code); flash(copy, 'copy'); });
      fragment.append(el('div', {class: 'code'}, el('div', {class: 'code-head'}, el('span', {text: language || '코드'}), copy),
                         el('pre', null, el('code', {text: code}))));
    } else if (/^#{1,6}\s/.test(line)) {                          // 제목
      const level = Math.min(line.match(/^#+/)[0].length + 2, 5);
      fragment.append(inline(el('h' + level), line.replace(/^#+\s*/, '').replace(/\s*#+\s*$/, '')));
      i++;
    } else if (/^\s*(-{3,}|\*{3,}|_{3,})\s*$/.test(line)) {       // 가로줄
      fragment.append(el('hr')); i++;
    } else if (line.includes('|') && i + 1 < lines.length && isRule(lines[i + 1])) {   // 표
      const head = el('tr');
      for (const cell of cells(line)) head.append(inline(el('th'), cell));
      const body = el('tbody');
      for (i += 2; i < lines.length && lines[i].includes('|') && lines[i].trim(); i++) {
        const row = el('tr');
        for (const cell of cells(lines[i])) row.append(inline(el('td', columns(cell) <= 26 ? {class: 'tight'} : null), cell));   // 짧은 칸(날짜·금액)은 줄을 바꾸지 않는다
        body.append(row);
      }
      fragment.append(el('div', {class: 'table'}, el('table', null, el('thead', null, head), body)));
    } else if (/^\s*>/.test(line)) {                              // 인용
      const quote = el('blockquote');
      for (; i < lines.length && /^\s*>/.test(lines[i]); i++) {
        const content = lines[i].replace(/^\s*>\s?/, '');
        if (content.trim()) quote.append(inline(el('p'), content));
      }
      fragment.append(quote);
    } else if (LIST.test(line)) {                                 // 목록(들여쓰기로 한 단계 중첩)
      const ordered = /^\s*\d+[.)]\s+/.test(line), list = el(ordered ? 'ol' : 'ul'), base = line.search(/\S/);
      let item = null, nested = null;
      for (; i < lines.length && LIST.test(lines[i]); i++) {
        const content = lines[i].replace(LIST, '');
        if (lines[i].search(/\S/) > base + 1 && item) {
          if (!nested) { nested = el(/^\s*\d+[.)]\s+/.test(lines[i]) ? 'ol' : 'ul'); item.append(nested); }
          nested.append(inline(el('li'), content));
        } else {
          item = inline(el('li'), content);
          nested = null;
          list.append(item);
        }
      }
      fragment.append(list);
    } else {                                                       // 문단
      const paragraph = el('p');
      let first = true;
      for (; i < lines.length && lines[i].trim() && !/^(#{1,6}\s|\s*>|\s*```)/.test(lines[i]) && !LIST.test(lines[i])
             && !(lines[i].includes('|') && i + 1 < lines.length && isRule(lines[i + 1])); i++) {
        if (!first) paragraph.append(el('br'));
        inline(paragraph, lines[i]);
        first = false;
      }
      fragment.append(paragraph);
    }
  }
  return fragment;
}

// ── 출처 카드(형광펜에 마우스를 올리면 뜬다) ───────────────────────────
const card = {timer: 0, number: null, scope: null};

function light(scope, number, on) {
  if (!scope) return;
  for (const node of scope.querySelectorAll('[data-n]')) if (node.dataset.n.split(' ').includes(String(number))) node.classList.toggle('on', on);
}

function showCard(anchor, number, x, y) {
  const source = state.sources.get(number), box = $('sourcecard');
  if (!source) return;
  const label = (anchor.closest('.msg') && anchor.closest('.msg').querySelector(`.ref[data-n="${number}"]`) || {}).textContent || '';
  clearTimeout(card.timer);
  if (card.number !== null) light(card.scope, card.number, false);
  card.number = number;
  card.scope = anchor.closest('.msg');
  light(card.scope, number, true);
  const facts = el('dl', {class: 'card-facts'});
  for (const [label, value] of source.facts || []) facts.append(el('dt', {text: label}), el('dd', {text: value, title: value}));
  const href = safeUrl(source.url) || '#';
  box.replaceChildren(...[                                 // 없는 부분(null)은 걸러 낸다 — 그대로 넘기면 'null' 이라는 글자로 찍힌다
    el('div', {class: 'card-top'}, el('span', {text: source.site || '자료'}), label ? el('span', {class: 'ref', text: label}) : null),
    el('div', {class: 'card-title', text: source.title}),
    (source.facts || []).length ? facts : null,
    source.snippet ? el('p', {class: 'card-snippet', text: source.snippet}) : null,
    el('a', {class: 'card-open', href, target: '_blank', rel: 'noopener noreferrer'}, el('span', {text: href.replace(/^https?:\/\//, '')}), el('span', {text: '새 탭에서 열기'}), icon('out'))].filter(Boolean));
  box.hidden = false;
  // 가리킨 줄 바로 아래(자리가 없으면 위)에, 화면 밖으로 나가지 않게 놓는다
  const rects = [...anchor.getClientRects()];
  const rect = rects.find((item) => y >= item.top - 2 && y <= item.bottom + 2) || rects[0] || anchor.getBoundingClientRect();
  const width = box.offsetWidth, height = box.offsetHeight, margin = 12;
  const left = Math.max(margin, Math.min((x === undefined ? rect.left : x) - 36, innerWidth - width - margin));
  let top = rect.bottom + 8;
  if (top + height > innerHeight - margin) top = Math.max(margin, rect.top - height - 8);
  box.style.left = left + 'px';
  box.style.top = top + 'px';
}

function hideCard(now) {
  clearTimeout(card.timer);
  card.timer = setTimeout(() => {
    $('sourcecard').hidden = true;
    if (card.number !== null) light(card.scope, card.number, false);
    card.number = null;
  }, now ? 0 : 180);
}

function citeTarget(event) {
  const node = event.target.closest ? event.target.closest('[data-n]') : null;
  return node && node.closest('#thread') ? node : null;
}

function bindCitations() {
  const thread = $('thread'), box = $('sourcecard');
  thread.addEventListener('pointerover', (event) => {
    const node = citeTarget(event);
    if (node && event.pointerType !== 'touch') showCard(node, Number(node.dataset.n.split(' ')[0]), event.clientX, event.clientY);
  });
  thread.addEventListener('pointerout', (event) => { if (citeTarget(event)) hideCard(); });
  thread.addEventListener('focusin', (event) => { const node = citeTarget(event); if (node) showCard(node, Number(node.dataset.n.split(' ')[0])); });
  thread.addEventListener('focusout', (event) => { if (citeTarget(event)) hideCard(); });
  thread.addEventListener('click', (event) => {
    const node = citeTarget(event);
    if (!node || !node.classList.contains('hl') || event.target.closest('a')) return;
    const number = Number(node.dataset.n.split(' ')[0]), source = state.sources.get(number);
    if (matchMedia('(hover: none)').matches && card.number !== number) return showCard(node, number, event.clientX, event.clientY);   // 터치 화면: 먼저 카드를 보여 준다
    const href = source && safeUrl(source.url);
    if (href) window.open(href, '_blank', 'noopener,noreferrer');
  });
  thread.addEventListener('keydown', (event) => {
    if (event.key !== 'Enter' || !event.target.classList || !event.target.classList.contains('hl')) return;
    const source = state.sources.get(Number(event.target.dataset.n.split(' ')[0])), href = source && safeUrl(source.url);
    if (href) window.open(href, '_blank', 'noopener,noreferrer');
  });
  box.addEventListener('pointerenter', () => clearTimeout(card.timer));
  box.addEventListener('pointerleave', () => hideCard());
  $('scroll').addEventListener('scroll', () => { if (!box.hidden) hideCard(true); }, {passive: true});
  document.addEventListener('pointerdown', (event) => { if (!box.hidden && !box.contains(event.target) && !citeTarget(event)) hideCard(true); });
}

function renderSources(view) {
  const numbers = citedNumbers(view.text);
  shownAs = new Map(numbers.map((number, index) => [number, index + 1]));
  if (view.sourceBox) view.sourceBox.remove();
  view.sourceBox = null;
  if (!numbers.length) return;
  const LIMIT = 5, box = el('div', {class: 'sources'}, el('span', {class: 'sources-label', text: `출처 ${numbers.length}`}));
  const chip = (number) => {
    const source = state.sources.get(number);
    return el('a', {class: 'source', href: safeUrl(source.url) || '#', target: '_blank', rel: 'noopener noreferrer', 'data-n': String(number)},
              el('span', {class: 'ref', text: shown(number)}), el('span', {text: source.title}));
  };
  for (const number of numbers.slice(0, LIMIT)) box.append(chip(number));
  if (numbers.length > LIMIT) {
    const more = el('button', {type: 'button', class: 'more', text: `외 ${numbers.length - LIMIT}건`});
    more.addEventListener('click', () => more.replaceWith(...numbers.slice(LIMIT).map(chip)));
    box.append(more);
  }
  view.sourceBox = box;
  view.files.before(box);
}

// ── 대화 목록 ───────────────────────────────────────────────────────────
function groupOf(updated) {
  const day = 86400000, start = new Date(); start.setHours(0, 0, 0, 0);
  const age = start.getTime() - updated * 1000;
  if (age <= 0) return '오늘';
  if (age <= day) return '어제';
  if (age <= 7 * day) return '지난 7일';
  if (age <= 30 * day) return '지난 30일';
  return '이전';
}

function renderList() {
  const list = $('list');
  list.replaceChildren();
  let group = null;
  for (const item of state.conversations) {
    if (item.kind === 'assistant') continue;                 // 에이전트 대화는 메뉴의 에이전트로 연다
    const name = groupOf(item.updated);
    if (name !== group) {
      const head = el('p', {class: 'group'}, el('span', {text: name}));
      if (group === null) {                                  // 첫 묶음 머리에: 보통 대화를 모두 지우기
        const wipe = el('button', {type: 'button', class: 'group-clear', text: '모두 지우기'});
        wipe.addEventListener('click', async () => {
          if (!await confirmPop(wipe, {title: '대화를 모두 지울까요?', text: '에이전트 대화는 남습니다.', ok: '모두 지우기'})) return;
          const response = await api('/api/conversations', {method: 'DELETE', headers: API_HEADERS});
          if (!response.ok) return alert('지우지 못했습니다.');
          const reply = await response.json().catch(() => ({}));
          const plain = state.conversation && state.kind !== 'assistant';
          if (reply.conversations) { state.conversations = reply.conversations; forgetDrafts(new Set(reply.conversations.map((entry) => entry.id))); renderList(); } else loadList();
          if (plain) openDesk().catch(() => {});
        });
        head.append(wipe);
      }
      list.append(head);
      group = name;
    }
    list.append(conversationRow(item));
  }
  for (const button of document.querySelectorAll('.side-nav [data-view]')) {
    button.classList.toggle('current', button.dataset.view === state.view);
  }
  $('nav-desk').classList.toggle('current', onDesk());
  paintDeskMark();
}

function paintDeskMark() {                                  // 메뉴의 에이전트 옆 표시: 맡긴 일을 하는 중이거나 그 대화가 답하는 중이면 돌고, 새 결과가 있으면 점
  const info = state.desk;
  if (!info) return;
  const answering = streams.has(info.conversation_id) && !onDesk();
  $('deskmark').hidden = !(info.running || answering || state.deskFresh);
  $('deskmark').classList.toggle('busy', Boolean(info.running || answering));
}

function conversationRow(item) {
  const open = el('button', {type: 'button', class: 'open', title: item.title, text: item.title || '대화'});
  open.addEventListener('click', () => openConversation(item.id));
  const row = el('div', {class: 'item' + (item.id === state.conversation && !state.view ? ' current' : '')}, open);
  if (streams.has(item.id)) row.append(el('span', {class: 'live', 'aria-hidden': 'true'}));            // 답하는 중(돌아가는 표시)
  else if (unread.has(item.id)) row.append(el('span', {class: 'unread', 'aria-hidden': 'true'}));      // 보지 않는 사이에 답이 끝났다
  const rename = iconButton('edit', '제목 바꾸기', () => {
    const input = el('input', {class: 'rename', maxlength: '80', 'aria-label': '대화 제목'});
    input.value = item.title;
    let finished = false;
    const finish = async (save) => {
      if (finished) return;
      finished = true;
      const title = input.value.trim();
      if (save && title && title !== item.title) {
        const response = await api('/api/conversations/' + encodeURIComponent(item.id), {method: 'PATCH', headers: API_HEADERS, body: JSON.stringify({title})});
        if (response.ok) { item.title = (await response.json()).title; if (item.id === state.conversation) setTitle(item.title); }
      }
      renderList();
    };
    input.addEventListener('keydown', (event) => { if (event.key === 'Enter') finish(true); else if (event.key === 'Escape') finish(false); });
    input.addEventListener('blur', () => finish(true));
    row.replaceChildren(input);
    input.focus();
    input.select();
  });
  const remove = iconButton('trash', '대화 지우기', async () => {
    if (!confirm(`"${item.title}" 대화를 지울까요?`)) return;
    await api('/api/conversations/' + encodeURIComponent(item.id), {method: 'DELETE', headers: API_HEADERS});
    if (state.conversation === item.id) newConversation();
    loadList();
  });
  row.append(el('span', {class: 'row-actions'}, rename, remove));
  return row;
}

// ── 쓰던 글(초안): 대화마다 이 브라우저에 남겨, 새로고침하거나 다른 대화를 다녀와도 되살린다 ──
const draftKey = (id = state.conversation) => `draft:${state.name}:${id || 'new'}`;
function saveDraft() {
  try {
    const text = $('input').value;
    if (text.trim()) localStorage.setItem(draftKey(), text.slice(0, state.limit)); else localStorage.removeItem(draftKey());
  } catch { /* 저장 못 해도 쓰는 데는 지장이 없다 */ }
}
function loadDraft() {
  let text = '';
  try { text = localStorage.getItem(draftKey()) || ''; } catch { /* 무시 */ }
  const input = $('input');
  input.value = text;
  input.style.height = '';
  if (text) input.style.height = Math.min(input.scrollHeight, 220) + 'px';
  updateSend();
}
function forgetDrafts(keep) {                               // keep: 남길 대화 번호들(없으면 이 계정의 초안을 모두 지운다)
  try {
    const mine = `draft:${state.name}:`;
    for (const key of Object.keys(localStorage)) {
      if (key.startsWith(mine) && !(keep && (key === mine + 'new' || keep.has(key.slice(mine.length))))) localStorage.removeItem(key);
    }
  } catch { /* 무시 */ }
}

async function loadList() {
  state.conversations = (await (await api('/api/conversations')).json()).conversations;
  forgetDrafts(new Set(state.conversations.map((item) => item.id)));      // 지운 대화의 초안은 남기지 않는다
  for (const item of state.conversations) if (item.running && !streams.has(item.id)) resumeStream(item.id);      // 새로고침 전·다른 창에서 시작한 답
  for (const id of unread) if (!state.conversations.some((item) => item.id === id)) unread.delete(id);
  renderList();
}

// ── 대화 화면 ───────────────────────────────────────────────────────────
function setTitle(title) {                                 // 메뉴에서 연 화면을 보는 동안에는 그 화면의 이름이 제목이다
  if (title !== undefined) state.title = title || '';
  const shown = state.view ? VIEWS[state.view].title : state.title;
  $('title').textContent = shown || '새 대화';
  document.title = shown ? `${shown} · R&D 검색` : 'R&D 검색';
}

function nearBottom() {
  const box = $('scroll');
  return box.scrollHeight - box.scrollTop - box.clientHeight < 120;
}

function scrollDown(force) {
  const box = $('scroll');
  if (force || nearBottom()) box.scrollTop = box.scrollHeight;
}

function clearThread() {
  for (const rec of [...streams.values(), state.fresh]) {   // 그리던 답은 화면에서만 뗀다(받기는 뒤에서 이어진다)
    if (rec && rec.ui) { rec.ui.close(); rec.ui = null; }
  }
  $('thread').replaceChildren();
  document.body.classList.add('empty');
  hideCard(true);
}

function size(bytes) {
  return bytes >= 1048576 ? (bytes / 1048576).toFixed(1) + 'MB' : Math.max(1, Math.round(bytes / 1024)) + 'KB';
}

const fileUrl = (file, rest) => '/api/files/' + encodeURIComponent(file.id) + (rest || '');

function thumbnail(file, name) {                            // 첫 쪽 그림. 못 그리면 아이콘으로 남는다.
  const image = el('img', {class: name || '', src: fileUrl(file, '/pages/1?size=thumb'), alt: '', loading: 'lazy'});
  image.addEventListener('error', () => image.replaceWith(icon(file.kind === 'xlsx' ? 'sheet' : 'file')));
  return image;
}

function fileCard(file) {                                   // 올린 문서, 모델이 고치거나 만든 파일
  const view = el('button', {type: 'button', class: 'thumb', 'aria-label': `${file.name} 미리보기`, title: '미리보기'},
                  thumbnail(file), el('span', {class: 'kind', text: file.kind.toUpperCase()}));
  view.addEventListener('click', () => openViewer(file));
  const detail = [KIND[file.kind] || file.kind, file.pages ? `${file.pages}쪽` : '', size(file.size)].filter(Boolean).join(' · ');
  const main = el('div', {class: 'file-main'}, el('strong', {text: file.name, title: file.name}), el('span', {class: 'file-detail', text: detail}));
  if (file.origin === 'edited') {
    main.append(el('span', {class: 'file-badge', text: `원본에 ${file.applied}곳 고침`}));
    if (file.failed) main.append(el('span', {class: 'file-badge warn', text: `${file.failed}곳은 고치지 못함`}));
  }
  const preview = el('button', {type: 'button', class: 'pill'}, icon('eye'), el('span', {text: file.origin === 'edited' ? '확인하기' : '미리보기'}));
  preview.addEventListener('click', () => openViewer(file));
  main.append(el('div', {class: 'file-actions'}, preview,
                 el('a', {class: 'pill', href: fileUrl(file), download: file.name}, icon('download'), el('span', {text: '내려받기'}))));
  const node = el('div', {class: 'filecard ' + file.kind}, view, main);
  node.dataset.id = file.id;
  return node;
}

function addFile(view, file) {                               // 같은 문서를 다시 고친 것이면 앞의 카드를 갈아 끼운다
  const earlier = file.previous && [...view.files.children].find((node) => node.dataset.id === file.previous);
  if (earlier) earlier.replaceWith(fileCard(file)); else view.files.append(fileCard(file));
}

function addUser(text, files, index) {
  document.body.classList.remove('empty');
  const node = el('article', {class: 'msg user'});
  if (files && files.length) node.append(el('div', {class: 'files'}, ...files.map(fileCard)));
  node.append(el('div', {class: 'bubble', text}));
  $('thread').append(node);
  if (index !== undefined) userActions(node, index);
  return node;
}

function userActions(node, index) {                                // 에이전트 대화에서는 내가 쓴 말도 하나씩 지울 수 있다
  if (state.kind !== 'assistant' || index === null || index === undefined || node.querySelector('.user-actions')) return;
  const remove = iconButton('trash', '지우기', () => deleteMessage(remove, index));
  node.append(el('div', {class: 'actions user-actions'}, remove));
}

function addAnswers(answers, index) {                              // 질문 카드에 한 답: 말풍선 대신 왼쪽 선이 있는 짧은 묶음
  document.body.classList.remove('empty');
  const node = el('div', {class: 'answered'}, ...(answers || []).map((entry) => el('div', null, el('span', {text: entry.question || ''}), ' ',
                                                                                  el('b', {text: answerText(entry.answer) || '건너뜀'}))));
  if (index !== undefined && index !== null) node.dataset.at = String(index);
  $('thread').append(node);
  return node;
}

function dayLabel(day) {                                            // "오늘" · "어제" · "12월 1일"
  const found = /^(\d{4})-(\d{2})-(\d{2})/.exec(day || '');
  if (!found) return '';
  const date = new Date(Number(found[1]), Number(found[2]) - 1, Number(found[3])), today = new Date();
  today.setHours(0, 0, 0, 0);
  const gap = Math.round((today - date) / 86400000);
  return gap === 0 ? '오늘' : gap === 1 ? '어제' : `${date.getMonth() + 1}월 ${date.getDate()}일`;
}

function addAuto(auto, index, answer) {                            // 맡긴 일을 한 차례: 말풍선 대신 "오늘 10:00 · 데일리 보고 · 메일 보냄" 한 줄
  document.body.classList.remove('empty');
  const clock = auto.at ? new Date(auto.at * 1000) : null;
  const at = [dayLabel(auto.day), clock ? `${String(clock.getHours()).padStart(2, '0')}:${String(clock.getMinutes()).padStart(2, '0')}` : ''].filter(Boolean).join(' ');
  const line = el('div', {class: 'auto', 'data-at': String(index)}, el('span', {text: [at, auto.title || '맡긴 일'].filter(Boolean).join(' · ')}));
  if (answer && answer.mailed) line.append(el('span', {class: 'sent'}, '· ', icon('mail'), el('span', {text: '메일 보냄'})));
  $('thread').append(line);
  return null;
}

function addAssistant(message, index, auto) {
  document.body.classList.remove('empty');
  message = message || {};
  const body = el('div', {class: 'body'}), meta = el('span', {class: 'meta-info'}), actions = el('div', {class: 'actions'}), made = el('div', {class: 'files'});
  const next = el('div', {class: 'next'});
  const node = el('article', {class: 'msg assistant'}, seal(),
                  el('div', {class: 'content'}, el('div', {class: 'meta'}, el('strong', {text: 'R&D 검색'}), meta), body, made, next, actions));
  const view = {node, body, meta, actions, files: made, next, text: message.content || '', steps: null, stepList: null, sourceBox: null,
                index: index === undefined ? null : index, auto: Boolean(auto), ask: message.ask || null, checklist: message.checklist || '',
                topic: message.added_topic || ''};
  $('thread').append(node);
  for (const step of message.steps || []) { addStep(view, step); finishStep(view, step); }
  if (message.steps && message.steps.length) finishSteps(view, false);
  for (const file of message.files || []) made.append(fileCard(file));
  if (message.seconds) meta.textContent = [metaText(message.seconds, (message.steps || []).length), contextText(message.context)].filter(Boolean).join(' · ');
  if (view.text) { body.append(markdown(view.text)); renderSources(view); addActions(view); }
  paintNext(view);
  return view;
}

// 답 아래의 알약: 맡긴 일의 결과에는 다음에 할 일, 에이전트가 스스로 넣은 주제에는 빼기, 준비할 것을 만든 답에는 열기
function nextChip(name, label, handler, kind) {
  const button = el('button', {type: 'button', class: kind || ''}, icon(name), el('span', {text: label}));
  button.addEventListener('click', () => handler(button));
  return button;
}

function paintNext(view) {
  const chips = [];
  if (view.checklist) chips.push(nextChip('list', '준비할 것 열기', () => openPlan(view.checklist), 'open-plan'));
  if (view.topic) {
    const daily = dailyTask(), kept = !daily || (daily.topics || []).includes(view.topic);
    if (kept) {
      chips.push(nextChip('x', '빼기', async (button) => {
        button.disabled = true;
        if (await deskAction({action: 'topic_remove', topic: view.topic})) { state.added.delete(view.topic); paintNext(view); } else button.disabled = false;
      }));
    }
    chips.push(nextChip('edit', '조건 고치기', () => propose(`데일리 보고의 "${view.topic}" 조건을 이렇게 바꿔줘: `)));
  }
  if (view.auto && view.text) {
    chips.push(nextChip('bell', '마감 알림 받기', () => propose('마감 3일 전에 알려줘: ')),
               nextChip('check', '나한테 맞는지 보기', () => propose('나한테 맞는지 봐줘: ')),
               nextChip('clip', '신청서 양식 채우기', () => propose('신청서 양식 채워줘: ')));
  }
  view.next.replaceChildren(...chips);
}

const kilo = (tokens) => (tokens >= 1000 ? `${Math.round(tokens / 1000)}k` : String(tokens));      // 152k
const contextText = (context) => (context && context.tokens > 0 ? `문맥 ${kilo(context.tokens)}` : '');
const metaText = (seconds, steps) => (Number(seconds) < 60 ? `${Number(seconds).toFixed(1)}초` : tookText(Number(seconds))) + (steps ? ` · 작업 ${steps}단계` : '');      // 1분이 넘으면 "6분 2초"

function exportLink(view, format, name, label) {
  const href = `/api/conversations/${encodeURIComponent(state.conversation)}/export?index=${view.index}&format=${format}`;
  return el('a', {class: 'icon', href, download: '', 'aria-label': label, title: label}, icon(name));
}

function addActions(view) {
  const copy = iconButton('copy', '답 복사', () => {
    const numbers = citedNumbers(view.text), order = new Map(numbers.map((number, index) => [number, index + 1]));
    const body = view.text.replace(CITE, (whole) => whole.replace(/\d+/g, (digits) => order.get(Number(digits)) || digits));   // 화면에 보이는 번호로 맞춘다
    const cited = numbers.map((number) => `[${order.get(number)}] ${state.sources.get(number).title} — ${state.sources.get(number).url}`);
    copyText(body + (cited.length ? '\n\n출처\n' + cited.join('\n') : ''));
    flash(copy, 'copy');
  });
  view.actions.replaceChildren(copy);
  if (state.conversation && view.index !== null) {
    view.actions.append(exportLink(view, 'docx', 'file', '답을 워드 문서로 내보내기'));
    if (hasTable(view.text)) view.actions.append(exportLink(view, 'xlsx', 'sheet', '답의 표를 엑셀로 내보내기'));
  }
  if (state.kind === 'assistant' && view.index !== null) {
    const remove = iconButton('trash', '지우기', () => deleteMessage(remove, view.index));
    remove.classList.add('remove');
    view.actions.append(remove);
  }
  for (const old of $('thread').querySelectorAll('.regenerate')) old.remove();     // 다시 생성은 마지막 답에만
  const made = (state.kind === 'brief' && view.index === 1) || view.auto;      // 브리핑 글 자체는 다시 생성하지 않는다(브리핑 화면의 지금 받기로 새로 만든다)
  if (state.conversation && view.node === $('thread').lastElementChild && !made && !(view.ask && !view.ask.answered)) {
    const again = iconButton('refresh', '다시 생성', () => regenerate(view));
    again.classList.add('regenerate');
    const remove = view.actions.querySelector('.remove');           // 지우기는 늘 맨 끝(손가락 화면에서는 숨어 있다가 눌러야 보인다)
    if (remove) remove.before(again); else view.actions.append(again);
  }
}

// ── 작업 단계(모델이 어떤 도구를 어떻게 썼는지) ─────────────────────────
function brief(value) {
  if (Array.isArray(value)) return `${value.length}건`;
  if (value && typeof value === 'object') {              // 검색 조건처럼 한 겹 안에 든 값은 풀어서 보여 준다
    const inner = Object.entries(value).filter(([, item]) => ['string', 'number', 'boolean'].includes(typeof item) && item !== '').map(([key, item]) => `${ARGS[key] || key} ${item}`).join(', ');
    return inner ? (inner.length > 160 ? inner.slice(0, 160) + '…' : inner) : '{…}';
  }
  const text = TOOLS[value] || String(value);          // 도구 이름이 값으로 오면(전체 확인의 검색 도구) 한글 이름으로
  return text.length > 120 ? text.slice(0, 120) + '…' : text;
}

function resultText(summary, isError) {
  summary = summary || {};
  if (isError || summary.error) return '실패';
  if (summary.saved) return `${summary.applied}곳 고침` + (summary.failed ? ` · ${summary.failed}곳 실패` : '');
  if (summary.created) return '파일 만듦';
  if (summary.task) return summary.deleted ? '지움' : (summary.when || '저장');
  if (summary.note) return summary.deleted ? '지움' : '적음';
  if (summary.inspected) return summary.pages ? `${summary.pages}쪽 확인` : '확인';
  if (typeof summary.checked === 'number') return `${summary.checked.toLocaleString()}건 확인 · ${(summary.matched || 0).toLocaleString()}건 해당`;
  const found = (summary.items || []).length + (summary.more || 0);
  if (typeof summary.total === 'number') return `${summary.total.toLocaleString()}건` + (found && found < summary.total ? ` 중 ${found}건` : '');
  if (summary.groups) return `${summary.groups}개 묶음`;
  if (found) return `${found}건`;
  return '완료';
}

// 걸린 시간: 진행 줄의 전체 시간은 "1:23", 단계마다는 "4.2초" · "38초" · "1분 5초"
const clockText = (seconds) => { const whole = Math.max(0, Math.floor(seconds)); return `${Math.floor(whole / 60)}:${String(whole % 60).padStart(2, '0')}`; };
const tookText = (seconds, whole) => {                     // whole: 아직 하는 중인 단계(1초씩 올라가는 정수로)
  if (seconds < 10 && !whole) return `${Math.max(0.1, seconds).toFixed(1)}초`;
  const round = whole ? Math.floor(seconds) : Math.round(seconds);
  return round < 60 ? `${round}초` : `${Math.floor(round / 60)}분 ${round % 60}초`;
};
const clip = (text, size = 28) => { text = String(text || '').replace(/\s+/g, ' ').trim(); return text.length > size ? text.slice(0, size - 1) + '…' : text; };
const hostOf = (url) => { try { return new URL(url).hostname.replace(/^www\./, ''); } catch { return ''; } };
const sourceBy = (test) => { for (const source of state.sources.values()) if (test(source)) return source; return null; };

function stageSubject(name, args) {                         // 진행 줄에 붙일 짧은 대상: 검색어 · 공고 제목 · 주소의 호스트 · 파일 이름
  args = args || {};
  const inner = args.arguments && typeof args.arguments === 'object' ? args.arguments : {};
  if (typeof args.notice_id === 'string') {
    const source = sourceBy((item) => String(item.url || '').includes(args.notice_id));
    if (source) return clip(source.title);
  }
  if (typeof args.url === 'string' && args.url) {
    if (/^(read_document|read_history_document|view_history_document)$/.test(name) && args.filename) return clip(args.filename);
    if (name === 'open_link' || name === 'view_link') return hostOf(args.url);
    const source = sourceBy((item) => item.url === args.url);
    return source ? clip(source.title) : hostOf(args.url);
  }
  const text = args.query || args.query_text || inner.query || inner.query_text || args.title || args.filename || args.subject || args.project_number || args.words || '';
  return typeof text === 'string' || typeof text === 'number' ? clip(text) : '';
}

function ensureSteps(view, live) {                          // 작업 단계 묶음. live 면 머리줄이 답을 기다리는 동안의 진행 줄이다
  if (view.steps) return view.steps;
  view.stepList = el('ol');
  const caret = icon('right');
  caret.classList.add('caret');
  view.steps = el('details', {class: 'steps' + (live ? ' live empty' : '')},
                  el('summary', null, el('span', {class: 'spinner'}), el('span', {class: 'steps-label', text: live ? '생각하는 중' : '작업 중'}),
                     el('span', {class: 'steps-detail'}), el('span', {class: 'steps-clock'}), el('span', {class: 'steps-context'}), caret), view.stepList);
  if (!live) view.steps.open = true;
  view.steps.firstElementChild.addEventListener('click', (event) => { if (view.steps && view.steps.classList.contains('empty')) event.preventDefault(); });
  view.body.before(view.steps);
  return view.steps;
}

function setStage(view, label, detail) {
  if (!view.steps) return;
  view.steps.querySelector('.steps-label').textContent = label;
  view.steps.querySelector('.steps-detail').textContent = detail || '';
}

function addStep(view, event) {
  ensureSteps(view, false);
  view.steps.classList.remove('empty');
  const args = Object.entries(event.arguments || event.args || {}).filter(([, value]) => value !== '' && value !== 0 && value !== null && value !== false);
  const headline = args.filter(([key]) => !['limit', 'offset', 'file_id', 'blocks', 'sheets', 'markdown', 'search_in', 'sort'].includes(key)).slice(0, 3).map(([, value]) => brief(value)).join(' · ');
  const list = el('dl');
  for (const [key, value] of args) list.append(el('dt', {text: ARGS[key] || key}), el('dd', {text: brief(value)}));
  const step = el('details', {class: 'step running'},
                  el('summary', null, el('span', {class: 'step-name', text: TOOLS[event.name] || event.name}),
                     headline ? el('span', {class: 'step-args', text: headline}) : null, el('span', {class: 'step-result'}), el('span', {class: 'step-time'})),
                  el('div', {class: 'step-body'}, list));
  view.stepList.append(el('li', null, step));
  if (!view.steps.classList.contains('live')) view.steps.querySelector('.steps-label').textContent = `${TOOLS[event.name] || event.name} 중`;
  return step;
}

function finishStep(view, event) {
  const step = view.stepList && view.stepList.lastElementChild && view.stepList.lastElementChild.firstElementChild;
  if (!step) return;
  const summary = event.summary || {};
  step.className = 'step ' + (event.is_error ? 'error' : 'done');
  step.querySelector('.step-result').textContent = resultText(summary, event.is_error);
  if (typeof event.seconds === 'number') step.querySelector('.step-time').textContent = tookText(event.seconds);
  const body = step.querySelector('.step-body');
  if (summary.error) body.append(el('p', {class: 'error', text: summary.error}));
  if ((summary.items || []).length) {
    const found = el('ul');
    for (const item of summary.items) {
      const source = state.sources.get(item.n);
      found.append(el('li', null, source ? link(item.title, source.url) : el('span', {text: item.title})));
    }
    if (summary.more) found.append(el('li', {class: 'note', text: `외 ${summary.more}건`}));
    body.append(found);
  }
}

function finishSteps(view, stopped) {                       // 답이 오면 진행 줄은 "작업 n단계" 한 줄로 접힌다(도구를 쓰지 않았으면 없앤다)
  if (view.hint) { view.hint.remove(); view.hint = null; }
  if (!view.steps) return;
  const count = view.stepList.childElementCount;
  if (!count) { view.steps.remove(); view.steps = view.stepList = null; return; }
  view.steps.classList.remove('live', 'empty');
  for (const item of view.stepList.querySelectorAll('.running')) item.className = 'step ' + (stopped ? 'stopped' : 'done');
  const mark = view.steps.querySelector('.spinner');
  if (mark) mark.replaceWith(icon(stopped ? 'alert' : 'check'));
  setStage(view, `작업 ${count}단계` + (stopped ? ' (중단)' : ''), '');
  view.steps.querySelector('.steps-clock').textContent = '';
  view.steps.querySelector('.steps-context').textContent = '';
  view.steps.removeAttribute('open');
}

let opening = 0;
async function openConversation(id) {
  const showing = currentStream();
  if (id === state.conversation && showing && showing.ui) {        // 답을 받으며 보고 있는 대화: 다시 그리지 않는다
    if (state.view) setView(null);
    closeSidebarOnMobile();
    return;
  }
  const ticket = ++opening;                                  // 연달아 열면 마지막 것만 그린다
  const response = await api('/api/conversations/' + encodeURIComponent(id));
  if (ticket !== opening) return;
  if (!response.ok) return loadList();
  const item = await response.json();
  if (ticket !== opening) return;
  // 답을 받는 중인 대화(다른 창·새로고침 전에 시작한 것 포함): 저장된 글을 그린 뒤 받는 중인 답을 이어 그린다
  const rec = streams.get(item.id) || (item.running ? resumeStream(item.id) : null);
  if (rec && !rec.info && !rec.done) {
    await Promise.race([rec.ready, sleep(5000)]);
    if (ticket !== opening) return;
  }
  if (rec && rec.done) return openConversation(id);         // 기다리는 사이에 끝났다: 저장된 것을 다시 받는다
  const regenerating = Boolean(rec && rec.info && rec.info.regenerate);
  const same = state.conversation === item.id && !state.view, keep = same ? $('scroll').scrollTop : null, stick = !same || nearBottom();
  if (!same) closeDrawer();
  state.conversation = item.id;
  state.fresh = null;
  unread.delete(item.id);
  remember(item.id);
  loadDraft();
  state.kind = item.kind || '';
  state.view = null;
  document.body.classList.remove('paged');
  state.sources = new Map((item.sources || []).map((source) => [source.n, source]));
  setTitle(item.kind === 'assistant' ? '에이전트' : item.title);
  clearThread();
  let last = null, auto = null, pending = null;
  if (item.kind === 'assistant') state.added = new Set();
  item.messages.forEach((message, index) => {
    if (item.kind === 'brief' && index === 0) return;          // 브리핑의 머리 글은 사용자가 쓴 것이 아니다
    if (regenerating && index === item.messages.length - 1) return;      // 다시 만드는 중인 답은 새 답이 대신한다
    if (message.role === 'user') {
      auto = message.auto || null;
      if (auto) last = addAuto(auto, index, item.messages[index + 1]);
      else if (message.answers) last = addAnswers(message.answers, index);
      else last = addUser(message.content, message.files, index);
      return;
    }
    last = addAssistant(message, index, auto);
    if (message.added_topic) state.added.add(message.added_topic);
    pending = message.ask && !message.ask.answered ? message.ask : null;     // 마지막 답이 물어본 채로 끝났으면 질문 카드를 띄운다
  });
  if (last && last.node) addActions(last);
  if (item.kind === 'assistant') {
    state.agentEmpty = !item.messages.length && !rec;
    if (state.desk) {                                                    // 어디까지 그렸고 어디까지 봤는지
      state.deskShown = state.desk.delivered;
      deskSeen(state.desk.delivered);
      state.deskFresh = false;
    }
    if (firstMeeting()) { $('thread').append(firstCard()); document.body.classList.remove('empty'); }
  }
  if (rec) { attach(rec); pending = null; }
  if (pending) showQuestion(pending); else hideQuestion();
  setBusy();
  deskChrome();
  paintWorking();
  closeSidebarOnMobile();
  renderList();
  if (keep !== null && !stick) $('scroll').scrollTop = keep; else scrollDown(true);
  if (state.drawer === 'desk') paintDrawer();
}

function newConversation() {                               // 답을 받는 중인 대화가 있어도 새 대화를 연다(그 답은 뒤에서 이어진다)
  opening++;                                                // 열던 대화가 늦게 와서 덮어 그리지 않게
  closeDrawer();
  hideQuestion();
  state.conversation = null;
  state.fresh = null;
  remember('');
  loadDraft();
  state.kind = '';
  state.view = null;
  document.body.classList.remove('paged');
  state.sources = new Map();
  setTitle('');
  clearThread();
  deskChrome();
  setBusy();
  closeSidebarOnMobile();
  renderList();
  $('input').focus();
}

function setBusy() {                                        // 입력창의 보내기/중단: 지금 보는 대화가 답을 받는 중일 때만 중단
  const busy = state.busy;
  $('sendicon').setAttribute('href', busy ? '#i-stop' : '#i-up');
  $('send').setAttribute('aria-label', busy ? '중단' : '보내기');
  $('send').title = busy ? '중단' : '보내기';
  $('send').classList.toggle('stop', busy);
  updateSend();
}

function propose(question) {                               // 예시를 누르면 바로 보내지 않고 입력창에 채운다(조건을 보고 고친 뒤 보내게)
  const input = $('input');
  input.value = question;
  input.dispatchEvent(new Event('input'));
  input.focus();
  input.setSelectionRange(question.length, question.length);
}

// ── 검색 조건(지역·분야·기간): 입력창 아래 한 줄. 계정에 저장되고 공고를 찾는 질문마다 적용된다 ──
const fieldsLabel = (fields) => (fields.length <= 2 ? fields.join('·') : `${fields[0]} 외 ${fields.length - 1}`);
const PERIOD_NAMES = {open: '접수 중', '1m': '최근 1개월', '3m': '최근 3개월', '1y': '최근 1년', year: '올해'};
const periodLabel = (period) => {                           // 서버의 conditions.period_label 과 같다
  if (period.kind !== 'custom') return PERIOD_NAMES[period.kind] || '접수 중';
  return period.from && period.to ? `${period.from}~${period.to}` : period.from ? `${period.from}부터` : `${period.to}까지`;
};

function periodRange(period) {                              // 직접 지정: 시작일 ~ 끝일(공고 등록일) + 적용
  const today = dayKey(new Date());
  const start = el('input', {type: 'date', 'aria-label': '시작일', max: today}), end = el('input', {type: 'date', 'aria-label': '끝일', max: today});
  start.value = period.kind === 'custom' ? period.from || '' : '';
  end.value = period.kind === 'custom' ? period.to || '' : '';
  const apply = el('button', {type: 'button', class: 'pill keep solid'}, el('span', {text: '적용'}));
  const check = () => { apply.disabled = !(start.value || end.value) || Boolean(start.value && end.value && start.value > end.value); };
  for (const input of [start, end]) input.addEventListener('input', check);
  check();
  apply.addEventListener('click', () => { state.periodDraft = false; setCondition({period: {kind: 'custom', from: start.value, to: end.value}}, 'period'); });
  return el('div', {class: 'period-range'}, start, el('span', {class: 'dash', text: '~'}), end, apply);
}
const regionsOf = (now) => (Array.isArray(now && now.region) ? now.region : now && now.region ? [now.region] : []);      // 예전 모양(한 지역)도 받는다
const regionLabel = (now) => {                              // 검색 조건 줄의 지역: 전국 | 강원·충북 · 전국 포함 | 서울·부산 외 3
  const list = regionsOf(now);
  if (!list.length) return '전국';
  return (list.length > 3 ? `${list.slice(0, 2).join('·')} 외 ${list.length - 2}` : list.join('·')) + (now.nationwide ? ' · 전국 포함' : '');
};

// 켜고 끄는 줄(글 + 스위치). 줄 전체가 하나의 스위치다
function switchRow(text, on, disabled, change) {
  const row = el('button', {type: 'button', class: 'switchrow', role: 'switch', 'aria-checked': String(Boolean(on))}, el('span', {text}), el('span', {class: 'switch', 'aria-hidden': 'true'}));
  row.disabled = Boolean(disabled);
  row.addEventListener('click', () => change(!on));
  return row;
}

function renderFilters(open) {                             // open: 다시 그린 뒤에도 열어 둘 창(지역은 여러 시도를 이어서 고른다)
  const box = $('filters'), now = state.conditions, choices = state.choices;
  if (!now || !choices) return box.replaceChildren();
  if (open === undefined) open = (box.querySelector('.filter-menu:not([hidden])') || {dataset: {}}).dataset.key;      // 상태를 다시 받아 그려도 열어 둔 창은 그대로
  if (open !== 'period') state.periodDraft = false;        // 직접 지정을 열어 두고 적용하지 않은 채 닫았으면 버린다
  const picked = regionsOf(now);
  const buttons = () => [...box.querySelectorAll('button')];
  const focused = box.contains(document.activeElement) ? buttons().indexOf(document.activeElement) : -1;      // 다시 그려도 누른 단추에 초점을 둔다
  // 시도는 여럿 고를 수 있다. 전국(지역 제한이 없는 공고)은 시도 목록과 따로 둔 스위치로, 처음부터 켜져 있고 시도를 고른 뒤에만 끌 수 있다
  const flip = (name) => {
    const region = choices.regions.filter((other) => (other === name ? !picked.includes(name) : picked.includes(other)));
    setCondition(region.length ? {region} : {region, nationwide: true}, 'region');
  };
  // 분야: 내 정보의 관심 분야 가운데 여럿. 관심 분야가 없으면 내 정보로 가는 단추만
  const tags = state.tags || [], fields = (now.fields || []).filter((field) => tags.includes(field));
  const toggleField = (tag) => setCondition({fields: tags.filter((other) => (other === tag ? !fields.includes(tag) : fields.includes(other)))}, 'fields');
  const toProfile = (text) => {
    const go = el('button', {type: 'button', class: 'menu-link'}, icon(tags.length ? 'edit' : 'plus'), el('span', {text}));
    go.addEventListener('click', () => { for (const menu of document.querySelectorAll('.menu')) menu.hidden = true; setView('profile'); });
    return go;
  };
  // 기간: 접수 중(기본) | 최근 1개월·3개월·1년 | 올해(등록일 기준, 마감 포함) | 직접 지정(시작일~끝일)
  const period = now.period || {kind: 'open'};
  const periods = choices.periods || [];
  const custom = period.kind === 'custom' || state.periodDraft;
  const groups = [
    {key: 'region', title: '지역', label: regionLabel(now), set: true, options: choices.regions.map((name) => ({name, on: picked.includes(name), pick: () => flip(name)})),
     extra: () => switchRow('전국 공고도 포함', now.nationwide || !picked.length, !picked.length, (on) => setCondition({nationwide: on}, 'region'))},
    {key: 'fields', title: '분야', label: fields.length ? fieldsLabel(fields) : '분야', set: Boolean(fields.length),
     options: tags.map((tag) => ({name: tag, on: fields.includes(tag), pick: () => toggleField(tag)})),
     extra: () => toProfile(tags.length ? '관심 분야 고치기' : '관심 분야 추가')},
    {key: 'period', title: '기간', label: periodLabel(period), set: true,
     options: periods.map((entry) => ({name: entry.name, on: entry.kind === 'custom' ? custom : period.kind === entry.kind && !state.periodDraft,
                                       pick: () => {
                                         if (entry.kind === 'custom') { state.periodDraft = true; renderFilters('period'); return; }
                                         state.periodDraft = false;
                                         setCondition({period: {kind: entry.kind, from: '', to: ''}}, 'period');
                                       }})),
     extra: () => (custom ? periodRange(period) : '')},
  ];
  box.replaceChildren();
  for (const group of groups) {
    const button = el('button', {type: 'button', class: 'filter' + (group.set ? ' set' : ''), 'aria-haspopup': 'true', 'aria-expanded': 'false', 'aria-label': `${group.title}: ${group.label}`},
                      el('span', {text: group.label}), icon('chevron'));
    const menu = el('div', {class: 'menu filter-menu', role: 'menu', 'data-key': group.key}, el('p', {class: 'menu-title', text: group.title}),
                    el('div', {class: 'choices'}, ...group.options.map((choice) => {
                      const option = el('button', {type: 'button', 'aria-pressed': String(choice.on)}, el('span', {text: choice.name}));
                      option.addEventListener('click', choice.pick);
                      return option;
                    })), group.extra ? group.extra() : '');
    menu.hidden = true;
    bindMenu(button, menu);
    const place = () => {                                  // 단추 아래(첫 화면) 또는 입력창 위(대화 중)에, 줄 밖으로 나가지 않게
      menu.style.left = Math.max(0, Math.min(button.offsetLeft, box.clientWidth - menu.offsetWidth)) + 'px';
      menu.style.bottom = document.body.classList.contains('empty') ? '' : (box.offsetHeight + $('composer').offsetHeight + 12) + 'px';
    };
    button.addEventListener('click', () => { if (!menu.hidden) place(); });
    box.append(button, menu);
    if (open === group.key) { menu.hidden = false; button.setAttribute('aria-expanded', 'true'); place(); }
  }
  if (focused >= 0 && buttons()[focused] && !buttons()[focused].closest('[hidden]')) buttons()[focused].focus({preventScroll: true});
}

async function setCondition(changes, open) {
  const before = state.conditions;
  state.conditions = {...before, ...changes};
  renderFilters(open);
  const stillOpen = () => (open && !$('filters').querySelector('.filter-menu:not([hidden])') ? undefined : open);      // 그사이 닫았으면 다시 열지 않는다
  // 저장이 끝나야 다음 질문에 적용된다: 보내기는 이것을 기다린다
  const saving = state.saving = api('/api/conditions', {method: 'POST', headers: API_HEADERS, body: JSON.stringify(state.conditions)})
    .then(async (response) => { if (!response.ok) throw new Error('save'); if (state.saving === saving) state.conditions = (await response.json()).conditions; })
    .catch((error) => { if (error.message !== 'login' && state.saving === saving) state.conditions = before; })
    .finally(() => { if (state.saving === saving) { state.saving = null; renderFilters(stillOpen()); } });
  await saving;
}

function updateSend() {
  const length = $('input').value.trim().length;
  $('send').disabled = !state.busy && (!length || length > state.limit || state.uploading > 0);
  const counter = $('counter');
  counter.hidden = $('input').value.length < state.limit * 0.8;
  counter.textContent = `${$('input').value.length} / ${state.limit}`;
  counter.classList.toggle('over', $('input').value.length > state.limit);
}

async function regenerate(view) {
  if (state.busy || !state.conversation) return;
  view.node.remove();
  await run({conversation_id: state.conversation, regenerate: true}, {regenerate: true});
}

async function ask(question) {
  question = question.trim();
  if (state.busy || !question || question.length > state.limit) return;
  const attached = state.attachments;
  state.attachments = [];
  renderAttachments();
  const first = $('thread').querySelector('.first');          // 첫 만남 카드 대신 말로 시작했다
  if (first) first.remove();
  await run({message: question, conversation_id: state.conversation, attachments: attached.map((file) => file.id)}, {question, files: attached});
}

// ── 답 받기: 대화마다 따로 받는다. 다른 대화로 옮겨도 서버는 답을 계속 만들고, 돌아오거나 새로고침하면 처음부터 다시 받아 이어 그린다 ──
// 받는 중인 답(rec): {id, payload, info(질문·첨부·카드 답·다시 생성), events(받은 것 전부), ui(지금 화면에 그리는 중이면), done, ...}
const streams = new Map();                                  // 대화 id → 받는 중인 답
const unread = new Set();                                   // 보지 않는 사이에 끝난 대화(목록 줄에 점)
const ENDS = ['done', 'error', 'stopped'];
const sleep = (ms) => new Promise((resolve) => setTimeout(resolve, ms));
function currentStream() { return (state.conversation ? streams.get(state.conversation) : state.fresh) || null; }
function remember(id) {                                     // 이 창에서 보던 대화(새로고침하면 답을 받던 그 대화로 돌아간다)
  try { if (id) sessionStorage.setItem('open', id); else sessionStorage.removeItem('open'); } catch { /* 무시 */ }
}
Object.defineProperty(state, 'busy', {get: () => Boolean(currentStream())});      // 지금 보는 대화가 답을 받는 중인지(다른 대화는 상관없다)

function makeStream(payload, info, resumed) {
  const rec = {id: null, payload, info: info || null, events: [], ui: null, done: false, resumed: Boolean(resumed), startedAt: performance.now(),
               stopWanted: false, kind: '', checklist: ''};
  rec.ready = new Promise((resolve) => { rec.resolveReady = resolve; });     // 첫 이벤트(대화 id·질문)를 받으면
  return rec;
}

async function run(payload, info) {                         // info: 화면에 먼저 그릴 질문 {question, files} | {answers} | {regenerate}
  const rec = makeStream(payload, info);
  rec.kind = state.kind;
  if (payload.conversation_id) { rec.id = payload.conversation_id; streams.set(rec.id, rec); } else state.fresh = rec;
  attach(rec);
  setBusy();
  renderList();
  if (state.saving) await state.saving;                     // 방금 바꾼 조건이 저장된 뒤에 보낸다
  await follow(rec, () => api('/api/chat', {method: 'POST', headers: API_HEADERS, body: JSON.stringify(payload)}));
}

function resumeStream(id) {                                 // 다른 창이나 새로고침 전에 시작한 답: 처음부터 다시 받는다
  if (streams.has(id)) return streams.get(id);
  const rec = makeStream(null, null, true);
  rec.id = id;
  streams.set(id, rec);
  follow(rec, () => api('/api/chat/stream?conversation_id=' + encodeURIComponent(id)));
  return rec;
}

async function follow(rec, request, tries = 0) {             // 이벤트를 받아 모은다. 연결만 끊겼으면 다시 붙는다(서버는 답을 계속 만든다)
  let ended = false;
  try {
    const response = await request();
    if (!response.ok) {
      if (rec.resumed && response.status === 404) return settle(rec, null, true);      // 그사이 끝났다: 저장된 대화를 보면 된다
      return settle(rec, {type: 'error', message: (await response.json().catch(() => ({}))).error || '요청이 실패했습니다.', refused: true});
    }
    const reader = response.body.getReader(), decoder = new TextDecoder();
    let pending = '';
    for (;;) {
      const {value, done} = await reader.read();
      if (done) break;
      pending += decoder.decode(value, {stream: true});
      let cut;
      while ((cut = pending.indexOf('\n\n')) >= 0) {
        const chunk = pending.slice(0, cut);
        pending = pending.slice(cut + 2);
        if (!chunk.startsWith('data: ')) continue;
        const event = JSON.parse(chunk.slice(6));
        receive(rec, event);
        if (ENDS.includes(event.type)) ended = true;
      }
    }
  } catch (error) {
    if (error.message === 'login') return;
  }
  if (ended || rec.done) return settle(rec);
  if (rec.id && tries < 5) {
    await sleep(1000 * (tries + 1));
    if (rec.done) return;
    restart(rec);
    return follow(rec, () => api('/api/chat/stream?conversation_id=' + encodeURIComponent(rec.id)), tries + 1);
  }
  settle(rec, {type: 'error', message: '연결이 끊겼습니다. 다시 시도해 주세요.'});
}

function restart(rec) {                                     // 다시 붙으면 서버가 처음부터 다시 보낸다: 받은 것과 그린 것을 비운다
  rec.events = [];
  rec.resumed = true;
  if (rec.ui) { rec.ui.remove(); rec.ui = null; attach(rec); }
}

function receive(rec, event) {
  if (event.type === 'conversation') {
    rec.info = {...(rec.info || {}), ...event};
    rec.kind = event.kind || '';
    if (rec.resumed && typeof event.elapsed === 'number') rec.startedAt = performance.now() - event.elapsed * 1000;
    if (!rec.id) {                                           // 새 대화에 번호가 붙었다
      rec.id = event.id;
      streams.set(rec.id, rec);
      if (state.fresh === rec) {
        state.fresh = null;
        if (rec.ui) {                                        // 아직 보고 있다: 답을 기다리며 쓰던 글을 그 대화의 초안으로 옮긴다
          try { localStorage.removeItem(draftKey()); } catch { /* 무시 */ }
          state.conversation = rec.id;
          remember(rec.id);
          saveDraft();
          setTitle(event.title);
        }
      }
      if (!state.conversations.some((item) => item.id === rec.id)) state.conversations.unshift({id: rec.id, title: event.title, updated: Date.now() / 1000, kind: rec.kind});
      if (rec.stopWanted) stopStream(rec);
      renderList();
    }
    rec.resolveReady();
  } else if (event.type === 'checklist' && event.checklist && event.checklist.id) {
    rec.checklist = event.checklist.id;
    noteChecklist(event.checklist);
  }
  rec.events.push(event);
  if (rec.ui) rec.ui.apply(event);
}

function settle(rec, event, quiet) {                         // 답이 끝났다(다 받음 · 실패 · 멈춤)
  if (rec.done) return;
  if (event) { rec.events.push(event); if (rec.ui) rec.ui.apply(event); }
  const last = rec.events[rec.events.length - 1] || {};
  rec.done = true;
  rec.resolveReady();
  if (rec.id && streams.get(rec.id) === rec) streams.delete(rec.id);
  if (state.fresh === rec) state.fresh = null;
  const shown = Boolean(rec.ui);
  if (rec.ui) rec.ui.close();
  rec.ui = null;
  if (last.dropped) {                                        // 새 대화가 답을 못 얻어 서버가 자리를 거뒀다
    state.conversations = state.conversations.filter((item) => item.id !== rec.id);
    if (state.conversation === rec.id) { state.conversation = null; remember(''); }      // 다시 보내면 새 대화로 간다
  } else if (!shown && rec.id && state.conversation === rec.id && !state.view) {
    openConversation(rec.id).catch(() => {});                // 열던 중에 끝났다: 저장된 것을 다시 그린다
  } else if (!shown && rec.id && !quiet) {
    unread.add(rec.id);
    if (rec.id === (state.desk && state.desk.conversation_id)) state.deskFresh = true;
  }
  setBusy();
  renderList();
  loadList().catch(() => {});
  if (rec.kind === 'assistant' || rec.checklist) watchDesk().catch(() => {});     // 일·메모·준비할 것이 바뀌었을 수 있다
  if (shown && rec.id === state.conversation && !state.view) { if (document.body.classList.contains('asking')) focusQuestion(); else $('input').focus(); }
}

async function stopStream(rec) {                             // 이 대화의 답만 멈춘다(서버가 "멈춤"을 보내면 화면이 접힌다)
  if (!rec || rec.done) return;
  if (!rec.id) { rec.stopWanted = true; return; }          // 번호를 받으면 바로 멈춘다
  await postJson('/api/chat/stop', {conversation_id: rec.id});
}

function retryPayload(rec) {                                 // 저장되지 않은 질문을 같은 내용으로 다시 보낼 요청
  if (rec.payload) return rec.payload;
  const info = rec.info || {};
  if (info.regenerate) return {conversation_id: rec.id, regenerate: true};
  if (info.answers || !info.question) return null;           // 카드의 답은 카드에서 다시 고른다
  return {message: info.question, conversation_id: info.fresh ? null : rec.id, attachments: (info.files || []).map((file) => file.id)};
}

function attach(rec) {                                      // 이 대화를 보고 있다: 질문과 답 자리를 그리고, 받은 이벤트를 모두 그린 뒤 앞으로 오는 것도 그린다
  const info = rec.info || {};
  const working = $('working');
  if (working) working.remove();
  const sent = info.regenerate ? null : info.answers ? addAnswers(info.answers) : addUser(info.question || '', info.files || []);
  const view = addAssistant();
  view.node.classList.add('pending');
  for (const old of $('thread').querySelectorAll('.regenerate')) old.remove();      // 답을 받는 동안은 앞선 답을 다시 만들지 않는다
  const clock = el('span', {class: 'clock'});
  let buffer = '', scheduled = false, calls = 0, finished = false, replaying = true;
  // 진행 줄: 지금 하는 일 · 대상 · 전체 시간 · 단계 수. 한 단계가 1분을 넘기면 한 번만 짧게 알린다
  const live = {kind: 'thinking', label: '생각하는 중', since: performance.now(), hinted: false, queued: false, step: null, stepAt: null, stepClient: 0, context: null, seconds: null};
  // 답이 끝난 뒤의 머리 줄: 걸린 시간 · 작업 단계 · 마지막 모델 호출이 읽은 문맥
  const showMeta = () => { view.meta.textContent = [metaText(live.seconds, calls), contextText(live.context)].filter(Boolean).join(' · '); };
  ensureSteps(view, true);
  const stage = (kind, label, detail) => {
    Object.assign(live, {kind, label, since: performance.now()});
    setStage(view, label, detail);
    if (view.hint) { view.hint.remove(); view.hint = null; }
  };
  const tick = () => {
    const seconds = (performance.now() - rec.startedAt) / 1000;
    if (clock.isConnected) clock.textContent = `${Math.floor(seconds)}초`;
    if (!view.steps || !view.steps.classList.contains('live') || live.queued) return;
    view.steps.querySelector('.steps-clock').textContent = clockText(seconds) + (calls ? ` · ${calls}단계` : '');
    if (live.step && live.step.classList.contains('running')) live.step.querySelector('.step-time').textContent = tookText((performance.now() - live.stepClient) / 1000, true);
    if (!live.hinted && performance.now() - live.since > 60000) {
      live.hinted = true;
      view.hint = el('span', {class: 'steps-hint', text: '자료가 많아 시간이 걸리고 있습니다'});
      view.steps.firstElementChild.append(view.hint);
    }
  };
  tick();
  const ticking = setInterval(tick, 1000);
  const afterResult = (event) => {                          // 도구 결과를 받은 뒤 모델이 그것을 읽는 동안
    const summary = event.summary || {}, found = (summary.items || []).length + (summary.more || 0);
    if (event.is_error || summary.error) return '생각하는 중';
    if (typeof summary.total === 'number' && summary.total > 1) return `결과 ${summary.total.toLocaleString()}건 확인 중`;
    if (typeof summary.checked === 'number') return `추린 ${(summary.matched || 0).toLocaleString()}건 정리하는 중`;
    if (found > 1) return `결과 ${found}건 확인 중`;
    return '생각하는 중';
  };
  scrollDown(true);
  const paint = () => {
    scheduled = false;
    if (finished) return;
    const stick = nearBottom();
    view.body.replaceChildren(markdown(buffer));
    if (stick) scrollDown(true);
  };
  const again = () => {                                     // 저장되지 않은 질문을 같은 내용으로 다시 보낸다
    const payload = retryPayload(rec);
    if (!payload) return '';
    const button = el('button', {type: 'button', class: 'pill retry'}, icon('refresh'), el('span', {text: '다시 시도'}));
    button.addEventListener('click', () => {
      if (state.busy) return;
      view.node.remove();
      if (sent) sent.remove();
      run(payload, rec.info);
    });
    return button;
  };
  const fail = (message) => {
    finished = true;
    finishSteps(view, true);
    view.node.classList.remove('pending');
    view.node.classList.add('failed');
    view.body.replaceChildren(buffer ? markdown(buffer) : '', el('p', {class: 'error'}, icon('alert'), message), again());
  };
  const apply = (event) => {
    if (live.queued && event.type !== 'queued') {           // 차례가 왔다: 기다림 안내를 거두고 진행 줄을 다시 보인다
      live.queued = false;
      if (view.steps) view.steps.hidden = false;
      if (!buffer) view.body.replaceChildren();
    }
    if (event.type === 'queued') {
      live.queued = true;
      if (view.steps) view.steps.hidden = true;
      const cancel = el('button', {type: 'button', class: 'pill retry'}, icon('x'), el('span', {text: '취소'}));
      cancel.addEventListener('click', () => stopStream(rec));
      view.body.replaceChildren(el('p', {class: 'thinking'}, el('span', {class: 'spinner'}), '다른 질문을 처리하고 있어 차례를 기다립니다', clock), cancel);
    } else if (event.type === 'delta') {
      buffer += event.text;
      if (live.kind !== 'writing') stage('writing', '답 쓰는 중');
      if (!scheduled && !replaying) { scheduled = true; requestAnimationFrame(paint); }
    } else if (event.type === 'reset') {
      buffer = '';
      view.body.replaceChildren();
      stage('thinking', '생각하는 중');
    } else if (event.type === 'stage') {                     // 서버가 알려 주는 단계(있으면): 생각 · 답 쓰기 · 전체 확인 · 답 확인
      if (event.stage === 'writing' && live.kind !== 'writing') stage('writing', '답 쓰는 중');
      else if (event.stage === 'reviewing' && live.kind !== 'reviewing') stage('reviewing', '답 확인하는 중');     // 쓴 답을 다시 맞춰 보는 중(글은 그대로 보인다)
      else if (event.stage === 'checking' && live.label !== STAGES.review_all) stage('tool', STAGES.review_all, event.detail ? clip(event.detail) : '');
      else if (event.stage === 'thinking' && (event.detail || !['result', 'thinking'].includes(live.kind))) stage('thinking', '생각하는 중', event.detail ? clip(event.detail) : '');
      else if (event.stage === 'compressing' && live.kind !== 'compressing') stage('compressing', '대화 정리하는 중');      // 문맥이 차서 앞선 자료를 줄이는 중
    } else if (event.type === 'context') {                   // 방금 모델 호출이 읽은 문맥(토큰)과 한도: 진행 줄 끝에, 답이 끝나면 머리 줄에
      const tokens = Number(event.tokens) || 0, limit = Number(event.limit) || 0;
      if (tokens > 0) {
        live.context = {tokens, limit};
        const meter = view.steps && view.steps.querySelector('.steps-context');
        if (meter && view.steps.classList.contains('live')) {
          meter.replaceChildren(contextText(live.context), limit ? el('span', {class: 'of', text: ` / ${kilo(limit)}`}) : '');      // 좁은 화면에서는 한도를 뺀다
          meter.classList.toggle('hot', Boolean(limit) && tokens / limit > 0.7);
        }
        if (live.seconds !== null) showMeta();
      }
    } else if (event.type === 'sources') {
      for (const source of event.sources) state.sources.set(source.n, source);
    } else if (event.type === 'tool_call') {
      calls++;
      const stick = nearBottom();
      live.step = addStep(view, event);
      live.stepAt = typeof event.at === 'number' ? event.at : null;
      // 다시 그릴 때는 서버 시각으로 그 단계가 시작된 때를 맞춘다
      live.stepClient = replaying && live.stepAt !== null && info.started ? rec.startedAt + (live.stepAt - info.started) * 1000 : performance.now();
      stage('tool', STAGES[event.name] || `${TOOLS[event.name] || event.name} 중`, stageSubject(event.name, event.arguments));
      tick();
      if (!buffer) view.body.replaceChildren();
      if (stick && !replaying) scrollDown(true);
    } else if (event.type === 'file') {
      const stick = nearBottom();
      addFile(view, event.file);
      if (stick && !replaying) scrollDown(true);
    } else if (event.type === 'tool_progress') {
      const running = view.stepList && view.stepList.lastElementChild && view.stepList.lastElementChild.querySelector('.step.running .step-result');
      const counted = `${event.checked.toLocaleString()} / ${event.total.toLocaleString()}건`;
      if (running) running.textContent = counted;
      setStage(view, live.label, counted);
    } else if (event.type === 'tool_result') {
      // 단계마다 걸린 시간: 서버 시각(at)이 양쪽에 있으면 그것으로, 아니면 이 화면이 받은 시각으로 잰다
      event.seconds = typeof event.at === 'number' && live.stepAt !== null ? event.at - live.stepAt : (performance.now() - live.stepClient) / 1000;
      finishStep(view, event);
      stage('result', afterResult(event));
    } else if (event.type === 'ask') {                       // 모델이 물어본다: 답이 끝나면 입력창 자리에 질문 카드를 띄운다
      view.ask = event.ask || null;
    } else if (event.type === 'checklist') {                 // 준비할 것을 만들거나 고쳤다
      const summary = event.checklist || {};
      if (summary.id) { view.checklist = summary.id; paintNext(view); }
    } else if (event.type === 'answer') {
      finished = true;
      const stick = nearBottom();
      view.text = event.text || '';
      finishSteps(view, false);
      if (!replaying) view.node.classList.add('fresh');
      view.body.replaceChildren(markdown(view.text || '(빈 답)'));
      renderSources(view);
      if (event.stopped === 'max_steps') view.body.append(el('p', {class: 'note', text: '조회 횟수 상한에 걸려 여기까지 찾은 내용으로 답했습니다.'}));
      if (event.stopped === 'length') view.body.append(el('p', {class: 'note', text: '답이 길이 상한에서 끊겼습니다.'}));
      view.node.classList.remove('pending');
      live.seconds = (performance.now() - rec.startedAt) / 1000;
      showMeta();
      if (stick && !replaying) scrollDown(true);
    } else if (event.type === 'done') {
      view.index = event.index;
      setTitle(state.kind === 'assistant' ? '에이전트' : event.title);
      addActions(view);
      paintNext(view);
      if (sent && typeof event.index === 'number') userActions(sent, event.index - 1);
      if (state.kind === 'assistant') state.agentEmpty = false;
      if (view.ask && !view.ask.answered) showQuestion(view.ask);
    } else if (event.type === 'stopped') {                   // 멈추기: 이 질문은 저장되지 않았다
      finished = true;
      finishSteps(view, true);
      view.node.classList.remove('pending');
      view.body.replaceChildren(buffer ? markdown(buffer) : '', el('p', {class: 'note', text: '답을 중단했습니다. 이 질문은 대화에 저장되지 않았습니다.'}), again());
    } else if (event.type === 'error') fail(event.message);
  };
  for (const event of rec.events) apply(event);             // 지금까지 받은 것(다른 대화를 보던 사이에 온 것까지)
  replaying = false;
  if (buffer && !finished) paint();
  tick();
  scrollDown(true);
  rec.ui = {
    apply,
    close: () => clearInterval(ticking),
    remove: () => { clearInterval(ticking); view.node.remove(); if (sent) sent.remove(); },
  };
  return rec.ui;
}

// ── 첨부 ────────────────────────────────────────────────────────────────
function attachedInfo(file) {
  const parts = [file.kind.toUpperCase(), file.pages ? `${file.pages}쪽` : ''];
  if (file.editable) parts.push('원본을 직접 고칩니다');
  else if (file.kind === 'pdf') parts.push('모양을 따라 새 문서로 만듭니다');
  else if (file.edit_error) parts.push('읽기만 됩니다');
  return parts.filter(Boolean).join(' · ');
}

function renderAttachments(message) {
  const box = $('attachments');
  box.replaceChildren();
  for (const file of state.attachments) {
    const remove = iconButton('x', '첨부 빼기', () => { state.attachments = state.attachments.filter((item) => item !== file); renderAttachments(); });
    const mini = thumbnail(file, 'mini');
    mini.addEventListener('click', () => openViewer(file));
    box.append(el('span', {class: 'attached'}, mini, el('span', {class: 'attached-text'}, el('span', {class: 'attached-name', text: file.name, title: file.name}),
                                                          el('span', {class: 'attached-info', text: attachedInfo(file)})), remove));
  }
  if (state.uploading) box.append(el('span', {class: 'attached busy'}, el('span', {class: 'spinner'}), el('span', {text: '올리는 중… 쪽 모양을 그리느라 몇 초 걸립니다'})));
  if (message) box.append(el('span', {class: 'attached error'}, icon('alert'), el('span', {text: message})));
  updateSend();
}

async function upload(file) {
  if (!file) return;
  if (state.attachments.length >= 3) return renderAttachments('첨부는 3개까지입니다.');
  if (!/\.(pdf|hwp|hwpx|docx)$/i.test(file.name)) return renderAttachments('HWP, HWPX, DOCX, PDF 파일만 첨부할 수 있습니다.');
  if (file.size > 15 * 1024 * 1024) return renderAttachments('파일이 너무 큽니다(15MB 이하).');
  state.uploading++;
  renderAttachments();
  let message = '';
  try {
    const form = new FormData();
    form.append('file', file, file.name);
    const response = await api('/api/files', {method: 'POST', headers: {'X-Requested-With': 'rnd-chat'}, body: form});
    const result = await response.json().catch(() => ({}));
    if (response.ok) state.attachments.push(result); else message = result.error || '파일을 올리지 못했습니다.';
  } catch (error) {
    if (error.message !== 'login') message = '파일을 올리지 못했습니다.';
  }
  state.uploading--;
  renderAttachments(message);
  $('input').focus();
}

// ── 문서 미리보기(쪽 그림, 원본과 비교, 바뀐 내용) ──────────────────────
const viewing = {file: null, pages: 0, original: false, observer: null};

function changeRow(change) {
  const where = {
    set_cell: () => `표 ${Number(change.table) + 1} · ${Number(change.row) + 1}행 ${Number(change.col) + 1}열`,
    replace_text: () => `글 바꾸기` + (change.replaced ? ` · ${change.replaced}곳` : ''),
    set_paragraph: () => `본문 ${Number(change.paragraph) + 1}번째 문단`,
    add_paragraphs: () => `본문 ${Number(change.after) + 1}번째 문단 뒤에 ${change.added || ''}줄 추가`,
    add_row: () => `표 ${Number(change.table) + 1} · ${Number(change.row) + 1}행 아래에 행 추가`,
    fill_field: () => `입력 칸 "${change.name}"`,
  }[change.op];
  const row = el(change.page ? 'button' : 'div', {class: 'change' + (change.ok ? '' : ' failed'), ...(change.page ? {type: 'button', title: `${change.page}쪽으로 가기`} : {})},
                 el('div', {class: 'where'}, el('span', {text: (where ? where() : change.op) + (change.ok ? '' : ' · 고치지 못함')}),
                    change.page ? el('span', {class: 'at', text: `${change.page}쪽`}) : null));
  if (change.page) row.addEventListener('click', () => goToPage(change.page));
  const before = change.op === 'replace_text' ? change.find : change.old, after = change.op === 'replace_text' ? change.replace : change.new;
  if (!change.ok) row.append(el('p', {text: change.error || ''}));
  else {
    if (before) row.append(el('p', null, el('span', {class: 'was', text: before})));
    if (after) row.append(el('p', null, el('span', {class: 'now', text: after})));
    if (change.overflow) row.append(el('p', {class: 'note', text: '칸보다 길어 줄이 넘어갈 수 있습니다.'}));
  }
  return row;
}

function pageUrl(number) {
  const file = viewing.original && viewing.file.root ? {id: viewing.file.root} : viewing.file;
  return fileUrl(file, `/pages/${number}?size=full`);
}

function currentPage() {
  const box = $('viewerpages'), top = box.getBoundingClientRect().top;
  let best = 1;
  for (const page of box.querySelectorAll('.page')) if (page.getBoundingClientRect().top - top < box.clientHeight / 2) best = Number(page.dataset.n);
  return best;
}

function goToPage(number) {
  const target = $('viewerpages').querySelector(`.page[data-n="${Math.max(1, Math.min(viewing.pages, number))}"]`);
  if (!target) return;
  target.scrollIntoView({block: 'start', behavior: 'smooth'});
  target.classList.remove('flash');
  void target.offsetWidth;
  target.classList.add('flash');                           // 찾아간 쪽을 잠깐 표시한다
}

function turnPage(delta) { goToPage(currentPage() + delta); }

function fillPages() {
  const box = $('viewerpages');
  if (viewing.observer) viewing.observer.disconnect();
  viewing.observer = new IntersectionObserver((entries) => {
    for (const entry of entries) {
      if (!entry.isIntersecting) continue;
      const image = entry.target.querySelector('img');
      if (!image.getAttribute('src')) image.src = pageUrl(Number(entry.target.dataset.n));
      viewing.observer.unobserve(entry.target);
    }
  }, {root: box, rootMargin: '900px 0px'});
  const keep = box.scrollTop;
  box.replaceChildren();
  for (let number = 1; number <= viewing.pages; number++) {
    const image = el('img', {alt: `${number}쪽`});
    const page = el('div', {class: 'page loading'}, image, el('span', {class: 'num', text: String(number)}));
    page.dataset.n = String(number);
    image.addEventListener('load', () => { page.classList.remove('loading'); image.classList.add('ready'); });
    image.addEventListener('error', () => { page.classList.remove('loading'); image.replaceWith(el('p', {class: 'notice', text: '이 쪽은 그리지 못했습니다.'})); });
    box.append(page);
    viewing.observer.observe(page);
  }
  box.scrollTop = keep;
  box.classList.toggle('original', viewing.original);
  $('viewerpage').textContent = `${currentPage()} / ${viewing.pages}`;
}

function aimDownload() {                                  // 내려받기는 지금 보고 있는 쪽을 준다(원본을 보는 중이면 원본)
  const file = viewing.file, link = $('viewerdownload');
  if (!file) return;
  const original = Boolean(viewing.original && file.root);
  link.href = original ? fileUrl({id: file.root}) : fileUrl(file);
  link.setAttribute('download', original ? (file.root_name || '') : file.name);
  link.lastElementChild.textContent = file.root ? (original ? '원본 내려받기' : '수정본 내려받기') : '내려받기';
}

async function openViewer(file) {
  const dialog = $('viewer'), box = $('viewerpages');
  viewing.file = file; viewing.pages = 0; viewing.original = false;
  $('viewername').textContent = file.name;
  $('viewerinfo').textContent = '불러오는 중';
  aimDownload();
  for (const id of ['viewercompare', 'viewerchanges', 'viewerside', 'viewerpager']) $(id).hidden = true;
  box.replaceChildren(el('p', {class: 'notice'}, el('span', {class: 'spinner'})));
  if (!dialog.open) dialog.showModal();
  let info;
  try {
    info = await (await api(fileUrl(file, '/info'))).json();
  } catch { info = {error: '파일 정보를 받지 못했습니다.'}; }
  if (viewing.file !== file) return;                        // 그사이 다른 파일을 열었다
  if (info.error || info.preview_error || !info.pages) {
    $('viewerinfo').textContent = KIND[file.kind] || file.kind;
    box.replaceChildren(el('p', {class: 'notice', text: (info.error || info.preview_error || '쪽 모양을 그리지 못했습니다.') + ' 내려받아 확인해 주세요.'}));
    return;
  }
  delete file.root; delete file.root_name;                  // 그사이 원본을 지웠으면 견줄 것이 없다
  viewing.file = Object.assign(file, info);
  aimDownload();
  viewing.pages = Math.min(info.pages, 60);
  $('viewerinfo').textContent = [KIND[info.kind] || info.kind, `${info.pages}쪽`, size(info.size)].join(' · ') + (info.pages > 60 ? ' · 앞 60쪽만 표시' : '');
  $('viewerpager').hidden = false;
  if (info.root) {
    $('viewercompare').hidden = false;
    $('viewercompare').setAttribute('aria-pressed', 'false');
    $('viewercompare').lastElementChild.textContent = '원본 보기';
  }
  if ((info.changes || []).length) {
    const side = $('viewerside');
    side.replaceChildren(el('h3', {text: `바뀐 내용 ${info.changes.length}건`}), ...info.changes.map(changeRow));
    side.hidden = matchMedia('(max-width: 820px)').matches;
    $('viewerchanges').hidden = false;
    $('viewerchanges').setAttribute('aria-pressed', String(!side.hidden));
  }
  box.scrollTop = 0;
  fillPages();
  box.focus();
}

function bindViewer() {
  const dialog = $('viewer'), box = $('viewerpages');
  $('viewerclose').addEventListener('click', () => dialog.close());
  dialog.addEventListener('close', () => { if (viewing.observer) viewing.observer.disconnect(); box.replaceChildren(); viewing.file = null; });
  $('viewerprev').addEventListener('click', () => turnPage(-1));
  $('viewernext').addEventListener('click', () => turnPage(1));
  $('viewercompare').addEventListener('click', () => {
    viewing.original = !viewing.original;
    $('viewercompare').setAttribute('aria-pressed', String(viewing.original));
    $('viewercompare').lastElementChild.textContent = viewing.original ? '원본 보는 중' : '원본 보기';
    aimDownload();
    fillPages();
  });
  $('viewerchanges').addEventListener('click', () => {
    $('viewerside').hidden = !$('viewerside').hidden;
    $('viewerchanges').setAttribute('aria-pressed', String(!$('viewerside').hidden));
  });
  let ticking = false;
  box.addEventListener('scroll', () => {
    if (ticking) return;
    ticking = true;
    requestAnimationFrame(() => { ticking = false; if (viewing.pages) $('viewerpage').textContent = `${currentPage()} / ${viewing.pages}`; });
  }, {passive: true});
  dialog.addEventListener('keydown', (event) => {
    if (event.key === 'ArrowRight' || event.key === 'PageDown') { event.preventDefault(); turnPage(1); }
    else if (event.key === 'ArrowLeft' || event.key === 'PageUp') { event.preventDefault(); turnPage(-1); }
    else if (event.key.toLowerCase() === 'o' && !$('viewercompare').hidden) $('viewercompare').click();
  });
}

// ── 사이드바·메뉴·테마 ──────────────────────────────────────────────────
const mobile = () => matchMedia('(max-width: 820px)').matches;

function setSidebar(open) {
  if (mobile()) document.body.classList.toggle('side-open', open);
  else {
    if (open) delete root.dataset.sidebar; else root.dataset.sidebar = 'closed';
    try { localStorage.setItem('sidebar', open ? 'open' : 'closed'); } catch { /* 저장 못 해도 동작은 한다 */ }
  }
}

function closeSidebarOnMobile() { document.body.classList.remove('side-open'); }

function bindMenu(button, menu) {
  button.addEventListener('click', (event) => {
    event.stopPropagation();
    const open = menu.hidden;
    for (const other of document.querySelectorAll('.menu')) other.hidden = true;
    for (const other of document.querySelectorAll('[aria-expanded]')) other.setAttribute('aria-expanded', 'false');
    menu.hidden = !open;
    button.setAttribute('aria-expanded', String(open));
  });
  menu.addEventListener('click', (event) => event.stopPropagation());
}

function applyTheme(theme) {
  if (theme === 'light' || theme === 'dark') root.dataset.theme = theme; else delete root.dataset.theme;
  try { if (theme === 'system') localStorage.removeItem('theme'); else localStorage.setItem('theme', theme); } catch { /* 무시 */ }
  $('themeicon').setAttribute('href', {light: '#i-sun', dark: '#i-moon', system: '#i-monitor'}[theme]);
  $('themelabel').textContent = '화면: ' + {light: '밝게', dark: '어둡게', system: '시스템 설정'}[theme];
  $('theme').dataset.theme = theme;
}

// ── 시작 ────────────────────────────────────────────────────────────────
$('composer').addEventListener('submit', (event) => {
  event.preventDefault();
  if (state.busy) { stopStream(currentStream()); return; }      // 이 대화의 답만 멈춘다
  const input = $('input'), question = input.value;
  if (!question.trim() || question.trim().length > state.limit) return;
  input.value = '';
  input.style.height = '';
  saveDraft();
  updateSend();
  ask(question);
});
$('input').addEventListener('keydown', (event) => {
  if (event.key === 'Enter' && !event.shiftKey && !event.isComposing) { event.preventDefault(); if (!state.busy) $('composer').requestSubmit(); }
});
$('input').addEventListener('input', (event) => {
  event.target.style.height = '';
  event.target.style.height = Math.min(event.target.scrollHeight, 220) + 'px';
  saveDraft();
  updateSend();
});
$('attach').addEventListener('click', () => $('file').click());
$('file').addEventListener('change', (event) => { upload(event.target.files[0]); event.target.value = ''; });

// 파일을 화면 어디에 끌어다 놓아도 첨부된다
let dragDepth = 0;
const hasFiles = (event) => event.dataTransfer && [...event.dataTransfer.types].includes('Files');
addEventListener('dragenter', (event) => { if (hasFiles(event) && !$('viewer').open) { dragDepth++; $('drop').hidden = false; } });
addEventListener('dragleave', (event) => { if (hasFiles(event) && --dragDepth <= 0) { dragDepth = 0; $('drop').hidden = true; } });
addEventListener('dragover', (event) => { if (hasFiles(event)) event.preventDefault(); });
addEventListener('drop', (event) => {
  if (!hasFiles(event)) return;
  event.preventDefault();
  dragDepth = 0;
  $('drop').hidden = true;
  if (!$('viewer').open) upload(event.dataTransfer.files[0]);
});

$('new').addEventListener('click', newConversation);
$('newtop').addEventListener('click', newConversation);
$('collapse').addEventListener('click', () => setSidebar(false));
$('expand').addEventListener('click', () => setSidebar(true));
$('backdrop').addEventListener('click', closeSidebarOnMobile);
$('tobottom').addEventListener('click', () => scrollDown(true));
$('scroll').addEventListener('scroll', () => { $('tobottom').hidden = nearBottom(); });
for (const button of document.querySelectorAll('.suggestions button, .can button')) {
  button.addEventListener('click', () => { if (button.dataset.action === 'attach') $('file').click(); else propose(button.dataset.q); });
  if (button.dataset.action === 'attach') {              // 양식 알약에 올리면 입력창의 첨부 단추가 움직여, 같은 일을 하는 곳을 알려 준다
    for (const [name, on] of [['pointerenter', true], ['focus', true], ['pointerleave', false], ['blur', false]]) button.addEventListener(name, () => $('attach').classList.toggle('nudge', on));
  }
}
bindMenu($('user'), $('usermenu'));
$('settings').addEventListener('click', () => {
  $('usermenu').hidden = true;
  $('user').setAttribute('aria-expanded', 'false');
  setView('settings');
});
document.querySelector('form[action="/logout"]').addEventListener('submit', () => forgetDrafts());      // 함께 쓰는 컴퓨터에 쓰던 글을 남기지 않는다
$('status').addEventListener('click', () => setView(state.view === 'tools' ? null : 'tools'));
$('nav-desk').addEventListener('click', () => openDesk().catch(() => {}));
document.querySelector('.brand').addEventListener('click', (event) => {      // 이름을 누르면 에이전트로 돌아간다
  if (!state.desk || !state.desk.available || event.ctrlKey || event.metaKey || event.shiftKey) return;
  event.preventDefault();
  openDesk().catch(() => {});
});
$('deskpill').addEventListener('click', () => { if (state.drawer) closeDrawer(); else openDrawer(); });
for (const button of document.querySelectorAll('.side-nav [data-view]')) button.addEventListener('click', () => setView(state.view === button.dataset.view ? null : button.dataset.view));
bindCitations();
bindViewer();
// 손가락으로 쓰는 화면(마우스 올리기가 없다): 메시지·서랍 줄의 지우기 같은 단추는 숨겨 두고, 그 줄을 누르거나 길게 누르면 보인다.
// 다른 곳을 누르면 다시 숨는다. 초점이 들어가도 보인다(CSS 의 :focus-within).
const touchOnly = matchMedia('(hover: none)');
function touchRow(event) {
  if (!touchOnly.matches) return;
  const row = event.target.closest && event.target.closest('.msg, .thing, .memo-line');
  for (const other of document.querySelectorAll('.touched')) if (other !== row) other.classList.remove('touched');
  if (row && !row.classList.contains('first')) row.classList.add('touched');
}
document.addEventListener('click', touchRow, true);
document.addEventListener('contextmenu', touchRow, true);
document.addEventListener('click', () => {
  for (const menu of document.querySelectorAll('.menu')) menu.hidden = true;
  for (const button of document.querySelectorAll('[aria-expanded]')) button.setAttribute('aria-expanded', 'false');
});
$('theme').addEventListener('click', () => applyTheme({system: 'light', light: 'dark', dark: 'system'}[$('theme').dataset.theme]));
document.addEventListener('keydown', (event) => {
  if (event.key === 'Escape') {
    closeSidebarOnMobile(); hideCard(true);
    for (const menu of document.querySelectorAll('.menu')) menu.hidden = true;
    if (state.drawer && !$('viewer').open && !(document.activeElement && document.activeElement.closest('#drawer .note-form'))) { closeDrawer(); return; }
    if (state.view && !$('viewer').open && !document.querySelector('.topic-form, .pref-form')) setView(null);      // 쓰던 칸(비밀번호 등)이 열려 있으면 닫지 않는다
  }
  if (document.body.classList.contains('asking') && !$('viewer').open && questionKey(event)) return;
  if ((event.ctrlKey || event.metaKey) && !event.shiftKey && event.key.toLowerCase() === 'k') { event.preventDefault(); setView('search'); }
  if ((event.ctrlKey || event.metaKey) && event.shiftKey && event.key.toLowerCase() === 'o') { event.preventDefault(); newConversation(); }
  const typing = /^(INPUT|TEXTAREA|SELECT)$/.test(document.activeElement.tagName) || document.activeElement.isContentEditable;
  if (event.key === '/' && !typing && !$('viewer').open && !event.ctrlKey && !event.metaKey) { event.preventDefault(); $('input').focus(); }
});
applyTheme(root.dataset.theme || 'system');

async function loadStatus() {
  const me = await (await api('/api/me')).json();
  state.name = me.name;
  state.limit = me.max_question_chars;
  state.conditions = me.conditions || null;
  state.choices = me.choices || null;
  state.tags = Array.isArray(me.tags) ? me.tags : [];       // 관심 분야(내 정보): 입력창 아래 "분야"에서 고른다
  renderFilters();
  $('who').textContent = me.name;
  $('initial').textContent = me.name.slice(0, 1).toUpperCase();
  const down = me.servers.filter((server) => !server.ok).length;
  $('status').className = 'chip ' + (!me.servers.length ? 'wait' : down ? 'warn' : 'ok');
  $('statuslabel').textContent = !me.servers.length ? `${me.model} · 확인 중` : `${me.model} · 자료 ${me.servers.length - down}/${me.servers.length}`;
  state.admin = Boolean(me.admin);                           // 가입 신청을 검토하는 계정에게만 계정 메뉴가 보인다
  $('nav-accounts').hidden = !me.admin;
  $('accountmark').hidden = !me.signups;
  return me.servers.length;
}

// ── 메뉴에서 여는 화면 ──────────────────────────────────────────────────
// 대화 자리에 겹쳐 보인다. 같은 메뉴를 다시 누르거나 Esc 를 누르면 보던 대화로 돌아간다(답을 받는 중이어도 끊기지 않는다).
const VIEWS = {search: {title: '검색', open: openSearch}, docs: {title: '문서', open: openDocs},
               tools: {title: '도구 상태', open: openTools}, accounts: {title: '계정', open: openAccounts}, settings: {title: '계정 설정', open: openSettings}};

function setView(name) {
  if (name) closeDrawer();
  state.view = name || null;
  document.body.classList.toggle('paged', Boolean(name));
  $('page').replaceChildren();
  setTitle();
  deskChrome();
  renderList();
  closeSidebarOnMobile();
  if (name) VIEWS[name].open($('page')); else if (!state.busy) $('input').focus();
}

function when(seconds) {                                   // 오늘이면 시각, 올해면 날짜, 그 전이면 연도까지
  const moment = new Date(seconds * 1000), now = new Date();
  if (moment.toDateString() === now.toDateString()) return `${String(moment.getHours()).padStart(2, '0')}:${String(moment.getMinutes()).padStart(2, '0')}`;
  const day = `${moment.getMonth() + 1}월 ${moment.getDate()}일`;
  return moment.getFullYear() === now.getFullYear() ? day : `${moment.getFullYear()}년 ${day}`;
}

function marked(parent, text, words) {                     // 찾은 낱말에 형광펜
  const low = text.toLowerCase();
  let at = 0;
  while (at < text.length) {
    let next = -1, size = 0;
    for (const word of words) {
      const found = low.indexOf(word, at);
      if (found >= 0 && (next < 0 || found < next)) { next = found; size = word.length; }
    }
    if (next < 0) break;
    if (next > at) parent.append(text.slice(at, next));
    parent.append(el('mark', {text: text.slice(next, next + size)}));
    at = next + size;
  }
  if (at < text.length) parent.append(text.slice(at));
  return parent;
}

function openSearch(page) {
  const input = el('input', {type: 'search', placeholder: '대화 검색', 'aria-label': '대화 검색', autocomplete: 'off', maxlength: '200'});
  const box = el('div', {class: 'results'});
  let ticket = 0, timer = 0;
  const show = async () => {
    const text = input.value.trim(), words = text.toLowerCase().split(/\s+/).filter(Boolean), mine = ++ticket;
    let items = state.conversations;                         // 찾는 말이 없으면 모든 대화를 최근 것부터
    if (text) {
      const response = await api('/api/search?q=' + encodeURIComponent(text));
      if (mine !== ticket || !response.ok) return;
      items = (await response.json()).results;
    }
    box.replaceChildren(...items.map((item) => {
      const row = el('button', {type: 'button', class: 'result' + (item.kind === 'brief' ? ' brief' : '')},
                     el('div', {class: 'result-top'}, marked(el('strong'), item.title || '대화', words), el('span', {class: 'result-side', text: when(item.updated)})));
      if (item.snippet) row.append(marked(el('p'), item.snippet, words));
      row.addEventListener('click', () => openConversation(item.id));
      return row;
    }));
    if (!items.length) box.append(el('p', {class: 'none', text: text ? '찾는 대화가 없습니다.' : '아직 대화가 없습니다.'}));
  };
  input.addEventListener('input', () => { clearTimeout(timer); timer = setTimeout(show, 140); });
  input.addEventListener('keydown', (event) => { if (event.key === 'Enter' && box.firstElementChild && box.firstElementChild.click) box.firstElementChild.click(); });
  page.append(el('div', {class: 'sheet'}, el('label', {class: 'page-search'}, icon('search'), input), box));
  show();
  input.focus();
}

// ── 에이전트: 메인 화면. 말로 일을 맡기고 결과를 받는 대화 하나와, 오른쪽 서랍(챙기는 것 · 준비할 것 · 메모 · 메일 · 기록) ──
let deskTimer = 0;
const onDesk = () => state.kind === 'assistant' && !state.view;
const dailyTask = () => ((state.desk && state.desk.tasks) || []).find((task) => task.kind === 'daily') || null;
const AGENT_HINTS = ['에이전트에게 말하기', '직접 말해도 됩니다'];

function deskSeen(stamp) {                                 // 마지막으로 본 결과의 시각(새 결과가 오면 메뉴에 점이 뜬다)
  try { if (stamp) localStorage.setItem('deskSeen', String(stamp)); return Number(localStorage.getItem('deskSeen') || 0); } catch { return Number(stamp || 0); }
}

function firstMeeting() {                                  // 아직 아무것도 맡기지 않았고 대화도 없다: 대화 안에 첫 만남 카드를 띄운다
  const info = state.desk;
  if (state.kind !== 'assistant' || !info || !info.available) return false;
  return info.started === false || (info.started === undefined && !info.tasks.length && state.agentEmpty);
}

function addedTopics() {                                   // 에이전트가 데일리 보고에 스스로 넣은 주제: 서버가 일마다 기억한다(added). 없으면 대화에서 모은 것
  const daily = dailyTask();
  return daily && Array.isArray(daily.added) ? new Set(daily.added) : state.added;
}

function deskCount() {                                     // 챙기는 것: 맡긴 일과, 에이전트가 데일리 보고에 스스로 넣은 주제
  if (!state.desk) return 0;
  const daily = dailyTask();
  return state.desk.tasks.length + (daily ? (daily.topics || []).filter((topic) => addedTopics().has(topic)).length : 0);
}

const progressOf = (plan) => { const items = (plan && plan.items) || []; return {done: items.filter((item) => item.done).length, total: items.length}; };
const typingIn = (where) => { const active = document.activeElement; return Boolean(active && active.closest && active.closest(where) && /INPUT|TEXTAREA/.test(active.tagName)); };

function deskChrome() {                                    // 에이전트에서만 보이는 것들: 머리의 알약, 입력창 안내, 할 수 있는 일
  const desk = onDesk(), first = desk && firstMeeting();
  document.body.classList.toggle('desk', desk);
  document.body.classList.toggle('meeting', Boolean(first));
  const pill = $('deskpill');
  pill.hidden = !state.drawer && !(desk && !first && state.desk);
  pill.setAttribute('aria-pressed', String(Boolean(state.drawer)));
  if (state.drawer === 'plan') {
    const sum = state.plan && !state.plan.error ? progressOf(state.plan) : null;
    $('deskpilltext').textContent = sum ? `준비할 것 ${sum.done}/${sum.total}` : '준비할 것';
  } else {
    const count = deskCount();
    $('deskpilltext').textContent = count ? `챙기는 것 ${count}` : '챙기는 것';
  }
  const input = $('input');
  if (state.kind === 'assistant') input.placeholder = first ? AGENT_HINTS[1] : AGENT_HINTS[0];
  else if (AGENT_HINTS.includes(input.placeholder)) input.placeholder = '무엇이든 물어보세요';
}

// 맡긴 일이 얼마나 걸리고 있는지: data-since(시작 시각, 초)가 붙은 곳을 1초마다 고친다
let elapsedTimer = 0;
function elapsedMark(since) {
  const mark = el('span', {class: 'elapsed'});
  mark.dataset.since = String(since);
  mark.textContent = clockText(Date.now() / 1000 - since);
  if (!elapsedTimer) {
    elapsedTimer = setInterval(() => {
      const marks = document.querySelectorAll('[data-since]');
      if (!marks.length) { clearInterval(elapsedTimer); elapsedTimer = 0; return; }
      for (const node of marks) node.textContent = clockText(Date.now() / 1000 - Number(node.dataset.since));
    }, 1000);
  }
  return mark;
}

function paintWorking() {                                  // 맡긴 일을 하는 동안 대화 끝에 한 줄
  const old = $('working');
  const running = onDesk() && state.desk && !state.busy ? state.desk.tasks.filter((task) => task.running) : [];
  const busy = running.map((task) => task.title);
  if (!busy.length && !(onDesk() && state.desk && state.desk.running && !state.busy)) {
    if (old) { old.remove(); if (!$('thread').childElementCount) document.body.classList.add('empty'); }
    return;
  }
  const text = `${busy.length ? busy.join(', ') : '맡긴 일'} 하는 중`;
  const since = Math.min(...running.map((task) => Number(task.started) || Infinity));
  if (old && old.dataset.text === text && old === $('thread').lastElementChild && old.dataset.started === String(since)) return;
  if (old) old.remove();
  const line = el('div', {id: 'working', class: 'working'}, el('span', {class: 'spinner'}), el('span', {text}), Number.isFinite(since) ? elapsedMark(since) : null);
  line.dataset.text = text;
  line.dataset.started = String(since);
  document.body.classList.remove('empty');
  const stick = nearBottom();
  $('thread').append(line);
  if (stick) scrollDown(true);
}

let deskTicket = 0;
async function watchDesk() {                                // 일을 하는 중이면 5초마다, 아니면 1분마다 상태를 본다
  clearTimeout(deskTimer);
  const ticket = ++deskTicket;
  const info = await (await api('/api/assistant')).json();
  if (ticket !== deskTicket) return;                         // 그사이 더 새 상태를 받았다(지우기·처음부터 다시 등)
  state.desk = info;
  $('nav-desk').hidden = !info.available;
  if (onDesk() && state.deskShown !== undefined && info.delivered !== state.deskShown && !state.busy && !document.body.classList.contains('asking')) {
    await openConversation(info.conversation_id);           // 화면에 그린 뒤에 새 결과가 올라왔다
  }
  state.deskFresh = info.delivered > deskSeen(onDesk() ? info.delivered : 0);
  paintDeskMark();
  if (onDesk() && !state.busy) { const card = $('thread').querySelector('.first'); if (card && !firstMeeting() && !card.contains(document.activeElement)) card.remove(); }
  deskChrome();
  paintWorking();
  if (state.drawer === 'desk' && !typingIn('#drawer')) paintDrawer();
  renderList();
  deskTimer = setTimeout(() => watchDesk().catch(() => {}), info.running ? 5000 : 60000);
}

async function openDesk() {
  if (!state.desk) await watchDesk();
  if (!state.desk || !state.desk.available) return newConversation();
  if (state.kind === 'assistant' && state.conversation === state.desk.conversation_id) {
    if (state.view) setView(null);
    closeSidebarOnMobile();
    return;
  }
  await openConversation(state.desk.conversation_id);
}

async function deskAction(body) {
  deskTicket++;                                               // 이 요청 전에 떠난 상태 확인은 버린다
  const [reply, failed] = await postJson('/api/assistant', body);
  if (!reply) return false;
  if (failed) { alert(failed); return false; }
  if (Array.isArray(reply.tasks)) state.desk = reply;
  deskChrome();
  if (state.drawer === 'desk') paintDrawer();
  if (body.action === 'run' || body.action === 'start' || reply.running) watchDesk().catch(() => {});
  return true;
}

async function deleteMessage(anchor, index) {
  if (state.busy) return;
  if (!await confirmPop(anchor, {title: '이 메시지를 지울까요?', ok: '지우기'})) return;
  if (await deskAction({action: 'message_delete', index})) await openConversation(state.conversation);
}

// 작은 확인 창: 누른 단추 곁에 뜬다. typed 를 주면 그 말을 적어야 확인 단추가 켜진다(되돌릴 수 없는 일).
function confirmPop(anchor, {title, text, ok, typed}) {
  const pop = $('pop');
  if (pop.done) pop.done(false);
  return new Promise((resolve) => {
    const field = typed ? el('input', {type: 'text', placeholder: `"${typed}" 라고 적기`, 'aria-label': `확인하려면 ${typed} 라고 적기`, autocomplete: 'off'}) : null;
    const go = pillButton(ok || '확인', 'danger solid', () => done(true));
    const outside = (event) => { if (!pop.contains(event.target) && !anchor.contains(event.target)) done(false); };
    const keys = (event) => { if (event.key === 'Escape') { event.stopPropagation(); event.preventDefault(); done(false); } };
    function done(value) {
      pop.hidden = true;
      pop.replaceChildren();
      pop.done = null;
      document.removeEventListener('pointerdown', outside, true);
      document.removeEventListener('keydown', keys, true);
      anchor.classList.remove('hot');
      resolve(value);
    }
    if (field) {
      go.disabled = true;
      field.addEventListener('input', () => { go.disabled = field.value.trim() !== typed; });
      field.addEventListener('keydown', (event) => { if (event.key === 'Enter' && !go.disabled) done(true); });
    }
    pop.replaceChildren(...[el('p', {text: title}), text ? el('small', {text}) : null, field,
                            el('div', {class: 'btns'}, pillButton('취소', '', () => done(false)), go)].filter(Boolean));
    pop.done = done;
    pop.hidden = false;
    anchor.classList.add('hot');
    const rect = anchor.getBoundingClientRect(), width = Math.min(300, innerWidth - 24);
    pop.style.width = width + 'px';
    pop.style.left = Math.min(Math.max(12, rect.right - width), innerWidth - width - 12) + 'px';
    const height = pop.offsetHeight;
    pop.style.top = (rect.bottom + 6 + height > innerHeight - 12 ? Math.max(12, rect.top - height - 6) : rect.bottom + 6) + 'px';
    setTimeout(() => document.addEventListener('pointerdown', outside, true));
    document.addEventListener('keydown', keys, true);
    (field || go).focus();
  });
}

// ── 첫 만남: 지역 · 관심 분야(태그) · 기업 형태를 고르고 시작 ──
const APPLICANTS = ['예비창업자', '개인사업자', '법인 중소기업', '중견기업', '대학·연구기관'];
function firstCard() {
  const choices = state.choices || {regions: []}, now = state.conditions || {};
  const pick = {regions: new Set(regionsOf(now)), nationwide: now.nationwide !== false, open: false, applicant: '', touched: false};
  const box = el('div', {class: 'ask'});
  const daily = state.desk && /^\d{1,2}:\d{2}$/.test(state.desk.time || '') ? `매일 ${state.desk.time}에` : '매일 아침';
  const intro = `어떤 공고를 챙길까요? 고르면 바로 찾아보고, ${daily} ` + (state.desk && state.desk.mail ? '메일로 보내 드립니다.' : '여기에 정리해 드립니다.');
  const node = el('article', {class: 'msg assistant first'}, seal(), el('div', {class: 'content'}, el('div', {class: 'body'}, el('p', {text: intro})), box));
  // 관심 분야는 비워 둔 채로 시작한다. 적으면 정해 둔 분야가 뜬다(내 정보의 관심 분야와 같은 것)
  const taxonomy = () => (profileCache.data ? profileCache.data.choices.taxonomy : ((state.desk && state.desk.fields) || []).map((name) => ({name, words: []})));
  const tagBox = tagInput({tags: [], taxonomy, label: '분야'});
  loadProfile().then((data) => {                           // 내 정보에 적어 둔 기업 형태를 미리 고른다
    if (data && !pick.touched && data.company.applicant) { pick.applicant = data.company.applicant; paint(); }
  });
  const chip = (label, on, handler) => {
    const button = el('button', {type: 'button', 'aria-pressed': String(on)}, el('span', {text: label}));
    button.addEventListener('click', () => { handler(); paint(); });
    return button;
  };
  const group = (label, ...rows) => el('div', {role: 'group', 'aria-label': label}, el('div', {class: 'label', text: label}), ...rows);
  const go = el('button', {type: 'button', class: 'pill keep solid go'}, el('span', {text: '시작'}));
  const paint = () => {
    const focused = box.contains(document.activeElement) ? [...box.querySelectorAll('button, input')].indexOf(document.activeElement) : -1;      // 다시 그려도 누른 단추에 초점을 둔다
    const regions = pick.open ? choices.regions : choices.regions.filter((name) => ['서울', '경기', '강원', '충북'].includes(name) || pick.regions.has(name));
    const regionRow = el('div', {class: 'choices'}, ...regions.map((name) => chip(name, pick.regions.has(name), () => {
      if (pick.regions.has(name)) pick.regions.delete(name); else pick.regions.add(name);
    })));
    if (!pick.open && choices.regions.length > regions.length) {
      const more = el('button', {type: 'button', class: 'more'}, el('span', {text: '그 밖의 지역'}));
      more.addEventListener('click', () => { pick.open = true; paint(); });
      regionRow.append(more);
    }
    const applicants = (profileCache.data && profileCache.data.choices.applicants) || APPLICANTS;
    const applicantRow = el('div', {class: 'choices'}, ...applicants.map((name) => chip(name, pick.applicant === name, () => { pick.applicant = pick.applicant === name ? '' : name; pick.touched = true; })));
    // 전국 공고는 시도 목록과 따로: 시도를 고르지 않으면 지역을 가리지 않으므로 끌 수 없다
    const nationwide = switchRow('전국 공고도 포함', pick.nationwide || !pick.regions.size, !pick.regions.size, (on) => { pick.nationwide = on; paint(); });
    box.replaceChildren(group('지역', regionRow, nationwide), group('분야', tagBox), group('기업 형태', applicantRow), go);
    if (focused >= 0) { const again = box.querySelectorAll('button, input')[focused]; if (again) again.focus({preventScroll: true}); }
  };
  go.addEventListener('click', async () => {
    if (go.disabled || state.busy) return;
    go.disabled = true;
    go.replaceChildren(el('span', {class: 'spinner'}), el('span', {text: '시작'}));
    const ok = await deskAction({action: 'start', regions: choices.regions.filter((name) => pick.regions.has(name)), nationwide: pick.nationwide,
                                 tags: [...tagBox.tags(), tagBox.pending()].filter(Boolean), applicant: pick.applicant});
    if (!ok) { go.disabled = false; go.replaceChildren(el('span', {text: '시작'})); return; }
    state.agentEmpty = false;
    profileCache.data = null;                                // 관심 분야·기업 형태가 내 정보에 들어갔다
    loadStatus().catch(() => {});                            // 고른 지역이 검색 조건이, 고른 분야가 관심 분야가 됐다
    await openConversation(state.desk.conversation_id);
  });
  paint();
  return node;
}

// ── 서랍: 챙기는 것 · 준비할 것 · 메모 · 메일 · 기록 ──
function keepBottom(change) {                               // 서랍을 열고 닫으면 대화 폭이 바뀐다: 맨 아래를 보고 있었으면 그대로 맨 아래에 둔다
  const stick = nearBottom();
  change();
  if (stick) scrollDown(true);
}

function openDrawer(kind = 'desk') {
  state.drawer = kind;
  keepBottom(() => { document.body.classList.add('drawer-open'); document.body.classList.toggle('plan-open', kind === 'plan'); });
  $('drawer').hidden = false;
  $('drawer').setAttribute('aria-label', kind === 'plan' ? '준비할 것' : '에이전트');
  if (kind === 'desk') {
    state.plan = null;
    state.planId = '';
    paintDrawer();
    loadAccount();
    watchDesk().catch(() => {});
  }
  deskChrome();
}

function closeDrawer() {
  if (!state.drawer) return;
  state.drawer = null;
  state.plan = null;
  state.planId = '';
  keepBottom(() => document.body.classList.remove('drawer-open', 'plan-open'));
  $('drawer').hidden = true;
  $('drawer').replaceChildren();
  if ($('pop').done) $('pop').done(false);
  deskChrome();
}

async function loadAccount() {                              // 메일 주소와 메일 받기(계정 설정과 같은 값)
  try {
    const response = await api('/api/account');
    if (response.ok) state.account = await response.json();
  } catch { return; }
  if (state.drawer === 'desk' && !typingIn('#drawer')) paintDrawer();
}

function drawerHead(title, ...extra) {
  return el('div', {class: 'drawer-head'}, el('strong', {text: title}), el('span', {class: 'spacer'}), ...extra, iconButton('x', '닫기', closeDrawer));
}

function kindIcon(name) {
  const mark = icon(name);
  mark.classList.add('kind');
  if (name === 'logo') mark.classList.add('logo');
  return mark;
}

function paintDrawer() {
  if (state.drawer !== 'desk') return;
  const box = $('drawer'), info = state.desk;
  if (!info) return box.replaceChildren(drawerHead('에이전트'), el('p', {class: 'waiting'}, el('span', {class: 'spinner'})));
  const count = deskCount(), parts = [drawerHead('에이전트'), el('h2', null, '챙기는 것', el('span', {class: 'count', text: count ? String(count) : ''}))];
  for (const task of info.tasks) {
    parts.push(taskRow(task));
    if (task.kind === 'daily') for (const topic of (task.topics || []).filter((name) => addedTopics().has(name))) parts.push(topicRow(topic));
  }
  if (!info.tasks.length) parts.push(el('p', {class: 'none', text: '챙기는 것이 없습니다.'}));
  if ((info.checklists || []).length) {
    parts.push(el('h2', null, '준비할 것', el('span', {class: 'count', text: String(info.checklists.length)})));
    for (const summary of info.checklists) parts.push(checklistRow(summary));
  }
  parts.push(el('h2', null, '메모', el('span', {class: 'count', text: info.notes.length ? String(info.notes.length) : ''})), ...info.notes.map(noteRow), noteForm(null));
  parts.push(el('h2', null, '메일'), mailRow(), el('h2', null, '기록'), wipeRows());
  repaint(box, parts);
}

// 서랍을 다시 그려도 보던 자리와 초점(같은 줄의 같은 단추)을 지킨다. 줄은 data-key 로 알아본다
function repaint(box, parts) {
  const active = document.activeElement, row = active && box.contains(active) && active.closest('[data-key]');
  const mark = row ? {key: row.dataset.key, at: [...row.querySelectorAll('button, input')].indexOf(active)} : null;
  const keep = box.scrollTop;
  box.replaceChildren(...parts);
  box.scrollTop = keep;
  if (!mark) return;
  const again = [...box.querySelectorAll('[data-key]')].find((node) => node.dataset.key === mark.key);
  const target = again && (mark.at < 0 ? again : again.querySelectorAll('button, input')[mark.at] || again.querySelector('button, input'));
  if (target) target.focus({preventScroll: true});        // 줄의 단추는 투명하게 숨어 있을 뿐이라 초점을 받으면 보인다
}

function taskRow(task) {
  const daily = task.kind === 'daily';
  let sub = task.when || '';
  if (daily) {
    const own = (task.topics || []).filter((topic) => !addedTopics().has(topic));
    sub = [task.when, regionsOf(state.conditions).join('·'), own.join(', ')].filter(Boolean).join(' · ');
  }
  const last = task.last || {};
  const status = task.running ? el('span', {class: 'state'}, el('span', {class: 'spinner'}), el('span', {text: '하는 중'}), task.started ? elapsedMark(Number(task.started)) : null)
    : task.paused ? el('span', {class: 'state', text: '멈춤'})
    : last.status === 'error' ? el('span', {class: 'state bad', text: '실패' + (last.note ? ` · ${last.note}` : '')}) : null;
  const actions = el('span', {class: 'row-actions'});
  const now = iconButton('refresh', '지금 하기', () => { now.disabled = true; deskAction({id: task.id, action: 'run'}); });
  now.disabled = Boolean(task.running);
  actions.append(now, iconButton(task.paused ? 'play' : 'pause', task.paused ? '다시' : '멈추기', () => deskAction({id: task.id, action: task.paused ? 'resume' : 'pause'})));
  if (state.desk.mail && !daily) {
    const mail = iconButton('mail', task.mail ? '메일로 받지 않기' : '메일로도 받기', () => deskAction({id: task.id, action: task.mail ? 'mail_off' : 'mail_on'}));
    mail.setAttribute('aria-pressed', String(Boolean(task.mail)));
    actions.append(mail);
  }
  const remove = iconButton('trash', '지우기', async () => {
    if (await confirmPop(remove, {title: '이 일을 지울까요?', text: task.title, ok: '지우기'})) deskAction({id: task.id, action: 'delete'});
  });
  actions.append(remove);
  const row = el('div', {class: 'thing' + (task.paused ? ' off' : '') + (task.running ? ' busy' : ''), title: task.what || ''},
                 kindIcon(daily ? 'mail' : task.date ? 'bell' : 'clock'), el('div', {class: 'what'}, el('b', {text: task.title}), sub ? el('span', {text: sub}) : null, status), actions);
  row.dataset.key = 'task:' + task.id;
  return row;
}

function topicRow(topic) {                                  // 에이전트가 데일리 보고에 스스로 넣은 주제
  const remove = iconButton('x', '빼기', async () => {
    remove.disabled = true;
    if (await deskAction({action: 'topic_remove', topic})) { state.added.delete(topic); paintDrawer(); deskChrome(); } else remove.disabled = false;
  });
  return el('div', {class: 'thing sub', 'data-key': 'topic:' + topic}, kindIcon('logo'), el('div', {class: 'what'}, el('b', {text: topic}), el('span', {class: 'self', text: '데일리 보고에 포함 · 에이전트가 추가'})),
            el('span', {class: 'row-actions'}, remove));
}

function checklistRow(summary) {
  const due = dueInfo(summary.due);
  const row = el('button', {type: 'button', class: 'thing plan-row', 'data-key': 'plan:' + summary.id}, kindIcon('list'),
                 el('div', {class: 'what'}, el('b', {text: summary.title || '준비할 것'}),
                    el('span', {text: [`${summary.done || 0}/${summary.total || 0}`, due ? due.badge : ''].filter(Boolean).join(' · ')})));
  row.addEventListener('click', () => openPlan(summary.id));
  return row;
}

function noteForm(note) {                                   // note 가 없으면 새 메모
  const input = el('input', {maxlength: '200', placeholder: '메모 추가', 'aria-label': note ? '메모 고치기' : '메모 추가', autocomplete: 'off'});
  input.value = note ? note.text : '';
  const form = el('form', {class: 'note-form' + (note ? ' editing' : '')}, icon(note ? 'edit' : 'plus'), input);
  form.addEventListener('submit', async (event) => {
    event.preventDefault();
    const text = input.value.trim();
    if (!text) return note ? paintDrawer() : input.focus();
    input.blur();
    if (!await deskAction({id: note ? note.id : '', action: 'note_save', text})) return input.focus();
    if (!note) { const fresh = $('drawer').querySelector('.note-form:not(.editing) input'); if (fresh) fresh.focus(); }
  });
  input.addEventListener('keydown', (event) => { if (event.key === 'Escape') { event.stopPropagation(); input.blur(); if (note) paintDrawer(); else input.value = ''; } });
  return form;
}

function noteRow(note) {
  const row = el('div', {class: 'memo-line', 'data-key': 'note:' + note.id}, el('span', {class: 'text', text: note.text, title: `${note.by === 'user' ? '직접 적음' : '에이전트가 적음'} · ${when(note.at)}`}),
                 el('span', {class: 'row-actions'},
                    iconButton('edit', '메모 고치기', () => { const form = noteForm(note); row.replaceWith(form); form.querySelector('input').focus(); }),
                    iconButton('trash', '메모 지우기', () => deskAction({id: note.id, action: 'note_delete'}))));
  return row;
}

function maskedMail(address) {
  const [name, domain] = String(address || '').split('@');
  return domain ? `${name.slice(0, 1)}•••@${domain}` : '';
}

function mailRow() {
  const account = state.account, info = state.desk, email = account ? account.email : '';
  const address = info.to || maskedMail(email);
  const ready = account ? Boolean(account.mail_ready && email) : Boolean(info.mail);
  const on = account ? Boolean(account.mail && email) : Boolean(info.mail);
  const toggle = el('button', {type: 'button', class: 'switch', role: 'switch', 'aria-checked': String(on), 'aria-label': '메일 받기'});
  toggle.disabled = !ready;
  toggle.addEventListener('click', async () => {
    toggle.disabled = true;
    const [reply, failed] = await postJson('/api/account', {action: 'mail', on: !on});
    if (failed) alert(failed); else if (reply) state.account = reply;
    await watchDesk().catch(() => {});
    paintDrawer();
  });
  let label;
  if (address) label = el('span', {class: 'addr', text: address});
  else {
    label = el('button', {type: 'button', class: 'addr', text: account && !account.mail_ready ? '메일 발송 설정 없음' : '메일 주소 없음'});
    label.addEventListener('click', () => setView('settings'));
  }
  const row = el('div', {class: 'mailrow'}, label, toggle);
  row.dataset.key = 'mail';
  return row;
}

function wipeRows() {
  const clear = el('button', {type: 'button'}, icon('trash'), el('span', {text: '대화 기록 비우기'}));
  clear.addEventListener('click', async () => {
    if (!await confirmPop(clear, {title: '대화 기록을 비울까요?', text: '챙기는 것과 메모는 남습니다.', ok: '비우기'})) return;
    if (!await deskAction({action: 'clear'})) return;
    state.added = new Set();
    try { localStorage.removeItem(draftKey(state.desk.conversation_id)); } catch { /* 무시 */ }
    hideQuestion();
    await openConversation(state.desk.conversation_id);
  });
  const reset = el('button', {type: 'button', class: 'danger'}, icon('refresh'), el('span', {text: '처음부터 다시'}));
  reset.addEventListener('click', async () => {
    if (!await confirmPop(reset, {title: '처음부터 다시 할까요?', text: '대화 · 문서 · 챙기는 것 · 메모 · 준비할 것 · 내 정보가 모두 지워집니다. 계정과 메일 설정만 남습니다.', ok: '모두 지우기', typed: '처음부터'})) return;
    if (!await deskAction({action: 'reset'})) return;
    forgetDrafts();
    closeDrawer();
    hideQuestion();
    Object.assign(state, {added: new Set(), conversation: null, kind: '', deskShown: undefined, agentEmpty: true});
    await Promise.all([loadStatus().catch(() => {}), loadList().catch(() => {})]);
    await watchDesk().catch(() => {});
    await openDesk();
  });
  return el('div', {class: 'wipe'}, clear, reset);
}

// ── 질문 카드: 모델이 ask_user 로 물으면 입력창 자리에 뜬다(1–9 로 고르고 Enter 로 다음) ──
const quiz = {ask: null, step: 0, picks: []};

function showQuestion(ask) {
  if (!ask || !Array.isArray(ask.questions) || !ask.questions.length) return hideQuestion();
  if (!quiz.ask || quiz.ask.id !== ask.id) { quiz.step = 0; quiz.picks = ask.questions.map(() => ({sel: new Set(), text: ''})); }
  quiz.ask = ask;
  document.body.classList.add('asking');
  $('qcard').hidden = false;
  $('qcard').tabIndex = -1;
  paintQuestion();
}

function hideQuestion() {
  quiz.ask = null;
  document.body.classList.remove('asking');
  $('qcard').hidden = true;
  $('qcard').replaceChildren();
}

function focusQuestion() { if (quiz.ask && !mobile()) $('qcard').focus({preventScroll: true}); }

function paintQuestion() {
  const questions = quiz.ask.questions, total = questions.length, step = quiz.step, question = questions[step], pick = quiz.picks[step];
  const options = Array.isArray(question.options) ? question.options : [];
  const list = el('div', {class: 'qopts', role: question.multi ? 'group' : 'radiogroup', 'aria-label': question.question || '질문'});
  options.forEach((option, index) => {
    const on = pick.sel.has(index);
    const button = el('button', {type: 'button', class: 'qopt' + (on ? ' sel' : ''), role: question.multi ? 'checkbox' : 'radio', 'aria-checked': String(on), 'data-i': String(index)},
                      el('span', {class: 'num', text: String(index + 1)}), el('span', {class: 'qlabel', text: option}));
    button.addEventListener('click', () => choose(index));
    list.append(button);
  });
  const free = el('input', {type: 'text', class: 'free-input', placeholder: '직접 적기', 'aria-label': '직접 적기', maxlength: '300', autocomplete: 'off'});
  free.value = pick.text;
  const freeRow = el('label', {class: 'qopt free' + (pick.text.trim() ? ' sel' : '')}, el('span', {class: 'num', text: String(options.length + 1)}), free);
  free.addEventListener('input', () => {
    pick.text = free.value;
    if (!question.multi && pick.text.trim() && pick.sel.size) {
      pick.sel.clear();
      for (const button of list.querySelectorAll('button.qopt')) { button.classList.remove('sel'); button.setAttribute('aria-checked', 'false'); }
    }
    freeRow.classList.toggle('sel', Boolean(pick.text.trim()));
  });
  list.append(freeRow);
  const skip = el('button', {type: 'button', class: 'pill keep ghost'}, el('span', {text: '건너뛰기'}));
  skip.addEventListener('click', () => { pick.sel.clear(); pick.text = ''; nextQuestion(); });
  const back = el('button', {type: 'button', class: 'pill keep back', 'aria-label': '이전', title: '이전'}, icon('left'));
  back.disabled = step === 0;
  back.addEventListener('click', () => { if (quiz.step > 0) { quiz.step--; paintQuestion(); focusQuestion(); } });
  const go = el('button', {type: 'button', class: 'pill keep solid'}, el('span', {text: step === total - 1 ? '보내기' : '다음'}));
  go.addEventListener('click', nextQuestion);
  $('qcard').replaceChildren(...[
    el('div', {class: 'qbar', 'aria-hidden': 'true'}, ...questions.map((_, index) => el('i', {class: index < step ? 'done' : index === step ? 'now' : ''}))),
    el('div', {class: 'qhead'}, el('span', {text: `질문 ${step + 1}/${total}`}), el('span', {class: 'spacer'}), iconButton('x', '그만 묻기', () => submitAnswers())),
    el('p', {class: 'qtext', text: question.question || ''}),
    question.why ? el('p', {class: 'qwhy', text: question.why}) : null,
    list,
    el('div', {class: 'qfoot'}, skip, el('span', {class: 'spacer'}), back, go)].filter(Boolean));
}

function choose(index) {
  const question = quiz.ask.questions[quiz.step], pick = quiz.picks[quiz.step];
  if (question.multi) { if (pick.sel.has(index)) pick.sel.delete(index); else pick.sel.add(index); }
  else { pick.sel = new Set([index]); pick.text = ''; }
  paintQuestion();
  focusQuestion();
}

function nextQuestion() {
  if (!quiz.ask || state.busy) return;
  if (quiz.step < quiz.ask.questions.length - 1) { quiz.step++; paintQuestion(); focusQuestion(); } else submitAnswers();
}

function answerOf(index) {
  const question = quiz.ask.questions[index], pick = quiz.picks[index], options = question.options || [];
  const chosen = [...pick.sel].sort((a, b) => a - b).map((at) => options[at]).filter(Boolean), text = pick.text.trim();
  return question.multi ? [...chosen, text].filter(Boolean) : (text || chosen[0] || '');      // 여럿 고르는 질문은 목록으로 보낸다(없으면 빈 목록 = 건너뜀)
}
const answerText = (answer) => (Array.isArray(answer) ? answer.join(', ') : String(answer || ''));

async function submitAnswers() {                            // ✕ 는 남은 질문을 건너뛴 채로 보낸다
  if (state.busy || !quiz.ask) return;
  const ask = quiz.ask, answers = ask.questions.map((question, index) => ({id: question.id, answer: answerOf(index)}));
  hideQuestion();
  ask.answered = true;
  for (const old of $('thread').querySelectorAll('.regenerate')) old.remove();
  for (const entry of answers) if (Array.isArray(entry.answer) && !entry.answer.length) entry.answer = '';
  const shown = ask.questions.map((question, index) => ({question: question.question, answer: answerText(answers[index].answer)}));
  await run({conversation_id: state.conversation, ask_id: ask.id, answers, message: ''}, {answers: shown});
}

function questionKey(event) {                                // 질문 카드가 떠 있을 때의 글쇠: 1–9 고르기, Enter 다음
  if (!quiz.ask || event.ctrlKey || event.metaKey || event.altKey || event.isComposing) return false;
  const target = event.target, inCard = $('qcard').contains(target);
  if (!inCard && (/^(INPUT|TEXTAREA|SELECT)$/.test(target.tagName) || target.isContentEditable)) return false;
  if (!$('pop').hidden || state.drawer && $('drawer').contains(target)) return false;
  if (target.tagName === 'BUTTON' && !(inCard && target.classList.contains('qopt'))) return false;
  const question = quiz.ask.questions[quiz.step], options = question.options || [];
  if (event.key === 'Enter') {
    event.preventDefault();
    if (target.classList.contains('qopt') && target.dataset.i !== undefined && !quiz.picks[quiz.step].sel.has(Number(target.dataset.i))) choose(Number(target.dataset.i));
    nextQuestion();
    return true;
  }
  if (/^[1-9]$/.test(event.key) && !target.classList.contains('free-input')) {
    const number = Number(event.key);
    if (number <= options.length) { event.preventDefault(); choose(number - 1); return true; }
    if (number === options.length + 1) { event.preventDefault(); $('qcard').querySelector('.free-input').focus(); return true; }
  }
  return false;
}

// ── 준비할 것(체크리스트): 오른쪽 패널(휴대폰에서는 화면 전체) ──
function dueInfo(due) {                                     // "2026-12-12T18:00" → {badge: "D-12", text: "12월 12일 (금) 18:00 마감"}
  const found = /^(\d{4})-(\d{2})-(\d{2})(?:T(\d{2}):(\d{2}))?/.exec(due || '');
  if (!found) return null;
  const day = new Date(Number(found[1]), Number(found[2]) - 1, Number(found[3])), today = new Date();
  today.setHours(0, 0, 0, 0);
  const left = Math.round((day - today) / 86400000);
  return {left, badge: left > 0 ? `D-${left}` : left === 0 ? 'D-day' : '마감 지남',
          text: `${day.getMonth() + 1}월 ${day.getDate()}일 (${'일월화수목금토'[day.getDay()]})` + (found[4] ? ` ${found[4]}:${found[5]}` : '') + ' 마감'};
}

const shortDate = (text) => { const found = /^\d{4}-(\d{2})-(\d{2})$/.exec(text || ''); return found ? `${found[1]}-${found[2]}` : String(text || ''); };

function noteChecklist(summary) {                           // 준비할 것이 새로 생기거나 바뀌었다: 요약을 고치고, 열어 둔 패널이면 다시 받는다
  if (state.desk) {
    const list = state.desk.checklists || (state.desk.checklists = []);
    const at = list.findIndex((entry) => entry.id === summary.id);
    if (at >= 0) list[at] = {...list[at], ...summary}; else list.unshift(summary);
  }
  if (state.drawer === 'plan' && state.planId === summary.id) openPlan(summary.id, true);
  else if (state.drawer === 'desk') paintDrawer();
  deskChrome();
}

function syncSummary(plan) {
  const {done, total} = progressOf(plan);
  const entry = state.desk && (state.desk.checklists || []).find((item) => item.id === plan.id);
  if (entry) Object.assign(entry, {done, total});
  deskChrome();
}

async function openPlan(id, quiet) {
  if (state.drawer !== 'plan') openDrawer('plan');
  if (!quiet || state.planId !== id) { state.planId = id; state.plan = null; paintPlan(); }
  let plan = null;
  try {
    const response = await api('/api/checklists/' + encodeURIComponent(id));
    if (response.ok) plan = await response.json();
  } catch { plan = null; }
  if (state.drawer !== 'plan' || state.planId !== id) return;
  state.plan = plan && Array.isArray(plan.items) ? plan : {error: true};
  paintPlan();
  if (!state.plan.error) syncSummary(state.plan);
  deskChrome();
}

let toggling = 0;
async function toggleItem(item) {                           // 바로 칠하고(낙관적), 실패하면 되돌린다
  const plan = state.plan, before = Boolean(item.done), ticket = ++toggling;
  item.done = !before;
  paintPlan();
  syncSummary(plan);
  const [reply, failed] = await postJson('/api/checklists/' + encodeURIComponent(plan.id), {action: 'toggle', item: item.id, done: item.done});
  if (state.plan !== plan) return;
  if (!reply || failed) {
    item.done = before;
    paintPlan();
    syncSummary(plan);
    if (failed) alert(failed);
    return;
  }
  if (ticket === toggling && Array.isArray(reply.items)) { state.plan = reply; paintPlan(); syncSummary(reply); }
}

async function runAction(action) {
  if (action.kind === 'file' && action.file_id) return openViewer({id: action.file_id, name: action.label || '문서', kind: ''});
  if (action.kind === 'link') { const href = safeUrl(action.url); if (href) window.open(href, '_blank', 'noopener,noreferrer'); return; }
  if (action.kind === 'draft' && action.prompt) {
    if (mobile()) closeDrawer();
    await openDesk();
    if (state.busy) return propose(action.prompt);
    ask(action.prompt);
  }
}

function checkRow(item) {
  const box = el('button', {type: 'button', class: 'box', role: 'checkbox', 'aria-checked': String(Boolean(item.done)), 'aria-label': item.text}, icon('check'));
  box.addEventListener('click', () => toggleItem(item));
  const text = el('span', {class: 't'}, el('b', {text: item.text}), item.note ? el('span', {text: item.note}) : null);
  text.addEventListener('click', () => toggleItem(item));
  const action = item.action;
  let go = null;
  if (action && action.kind) {
    go = el('button', {type: 'button', class: 'go' + (action.kind === 'link' ? '' : ' ai'), text: action.label || {file: '열기', link: '열기', draft: '초안 쓰기'}[action.kind] || '열기'});
    go.addEventListener('click', () => runAction(action));
  }
  const row = el('div', {class: 'check' + (item.done ? ' done' : '')}, box, text, go);
  row.dataset.key = 'item:' + (item.id || item.text);
  return row;
}

function paintPlan() {
  if (state.drawer !== 'plan') return;
  const box = $('drawer'), plan = state.plan;
  if (!plan) return box.replaceChildren(drawerHead('준비할 것'), el('p', {class: 'waiting'}, el('span', {class: 'spinner'})));
  if (plan.error) return box.replaceChildren(drawerHead('준비할 것'), el('p', {class: 'none', text: '준비할 것을 불러오지 못했습니다.'}));
  const remove = iconButton('trash', '준비할 것 지우기', async () => {
    if (!await confirmPop(remove, {title: '준비할 것을 지울까요?', text: plan.title, ok: '지우기'})) return;
    const [reply, failed] = await postJson('/api/checklists/' + encodeURIComponent(plan.id), {action: 'delete'});
    if (failed) return alert(failed);
    if (!reply) return;
    if (state.desk) state.desk.checklists = (state.desk.checklists || []).filter((entry) => entry.id !== plan.id);
    closeDrawer();
  });
  const due = dueInfo(plan.due), {done, total} = progressOf(plan);
  const fill = el('span', {class: 'fill'});
  fill.style.width = (total ? Math.round((done / total) * 100) : 0) + '%';
  const parts = [drawerHead('준비할 것', remove), el('h3', {text: plan.title || '준비할 것'})];
  if (due) parts.push(el('div', {class: 'due'}, el('span', {class: 'd' + (due.left < 0 ? ' over' : ''), text: due.badge}), el('span', {text: due.text})));
  parts.push(el('div', {class: 'progress', role: 'progressbar', 'aria-valuemin': '0', 'aria-valuemax': String(total), 'aria-valuenow': String(done)},
                el('span', {class: 'track'}, fill), el('span', {text: `${done} / ${total}`})),
             el('div', {class: 'checks'}, ...(plan.items || []).map(checkRow)));
  if ((plan.schedule || []).length) parts.push(el('h2', {text: '일정'}), el('div', {class: 'sched'}, ...plan.schedule.flatMap((entry) => [el('span', {text: shortDate(entry.date)}), el('span', {text: entry.text})])));
  const href = plan.url && safeUrl(plan.url);
  if (href) parts.push(el('div', {class: 'foot'}, el('a', {class: 'pill keep', href, target: '_blank', rel: 'noopener noreferrer'}, icon('out'), el('span', {text: '공고문'}))));
  repaint(box, parts);
}

// ── 문서: 올린 문서와 모델이 만들거나 고친 문서를 대화와 상관없이 모아 본다 ──
const ORIGIN = {upload: '올린 문서', generated: '만든 문서', edited: '고친 문서'};

async function openDocs(page) {
  const sheet = el('div', {class: 'sheet'}, el('p', {class: 'waiting'}, el('span', {class: 'spinner'})));
  page.append(sheet);
  let info;
  try {
    info = await (await api('/api/files')).json();
  } catch { info = null; }
  if (state.view !== 'docs') return;
  if (!info || !info.files) return sheet.replaceChildren(el('p', {class: 'none', text: '문서 목록을 받지 못했습니다.'}));
  const input = el('input', {type: 'search', placeholder: '문서 검색', 'aria-label': '문서 검색', autocomplete: 'off', maxlength: '200'});
  const box = el('div', {class: 'results'}), count = el('span', {class: 'count'});
  let only = '';
  const tabs = [['', '전체'], ['upload', '올린 문서'], ['made', '만든 문서']].map(([key, label]) => {
    const tab = el('button', {type: 'button', class: 'pill keep', 'aria-pressed': String(key === only)}, el('span', {text: label}));
    tab.addEventListener('click', () => { only = key; for (const other of tabs) other.setAttribute('aria-pressed', String(other === tab)); show(); });
    return tab;
  });
  const row = (file, words) => {
    const detail = [ORIGIN[file.origin] || '', KIND[file.kind] || file.kind, file.pages ? `${file.pages}쪽` : '', size(file.size)].filter(Boolean).join(' · ');
    const open = el('button', {type: 'button', class: 'doc-open', title: '미리보기'},
                    el('span', {class: 'doc-kind ' + file.kind, text: file.kind.toUpperCase()}),
                    el('span', {class: 'doc-main'}, marked(el('strong'), file.name, words), el('span', {text: detail})));
    open.addEventListener('click', () => openViewer(file));
    const actions = el('span', {class: 'row-actions'});
    if (file.conversation) {
      actions.append(iconButton('out', '대화로 가기', async () => {
        await openConversation(file.conversation.id);
        const made = [...document.querySelectorAll('#thread .filecard')].find((node) => node.dataset.id === file.id);
        if (made) made.scrollIntoView({block: 'center'});
      }));
    }
    if (file.editable) {                                    // 이 문서가 붙은 새 대화를 연다: 파일 이름을 다시 적지 않고 고칠 내용만 말하면 된다
      actions.append(iconButton('edit', '이 문서 고치기', () => {
        if (state.busy) return;
        newConversation();
        state.attachments = [file];
        renderAttachments();
        $('input').placeholder = '어떻게 고칠지 말해 주세요';
      }));
    }
    if (file.root) {                                        // 고친 문서: 수정본과 원본 가운데 무엇을 받을지 글로 고른다
      const pick = iconButton('download', '내려받기', () => {});
      const menu = el('div', {class: 'menu down'},
                      el('a', {href: fileUrl(file), download: file.name}, icon('download'), el('span', {text: '수정본 내려받기'})),
                      el('a', {href: fileUrl({id: file.root}), download: file.root_name || ''}, icon('file'), el('span', {text: '원본 내려받기'})));
      menu.hidden = true;
      bindMenu(pick, menu);
      menu.addEventListener('click', () => { menu.hidden = true; pick.setAttribute('aria-expanded', 'false'); });
      actions.append(el('span', {class: 'pick'}, pick, menu));
    } else actions.append(el('a', {class: 'icon', href: fileUrl(file), download: file.name, title: '내려받기', 'aria-label': '내려받기'}, icon('download')));
    actions.append(
                   iconButton('trash', '문서 지우기', async () => {
                     if (!confirm(`"${file.name}" 문서를 지울까요?`)) return;
                     const response = await api(fileUrl(file), {method: 'DELETE', headers: API_HEADERS});
                     if (!response.ok) return;
                     info.files = info.files.filter((other) => other !== file);
                     for (const made of document.querySelectorAll('#thread .filecard')) if (made.dataset.id === file.id) made.remove();
                     show();
                   }));
    return el('div', {class: 'doc'}, open, el('span', {class: 'result-side', text: when(file.created)}), actions);
  };
  const show = () => {
    const words = input.value.trim().toLowerCase().split(/\s+/).filter(Boolean);
    const kept = info.files.filter((file) => (!only || (only === 'upload') === (file.origin === 'upload')) && words.every((word) => file.name.toLowerCase().includes(word)));
    box.replaceChildren(...kept.map((file) => row(file, words)));
    if (!kept.length) box.append(el('p', {class: 'none', text: info.files.length ? '찾는 문서가 없습니다.' : '아직 문서가 없습니다.'}));
    count.textContent = info.files.length ? `${info.files.length}개 · ${size(info.files.reduce((sum, file) => sum + (file.size || 0), 0))}` : '';
  };
  input.addEventListener('input', show);
  sheet.replaceChildren(el('label', {class: 'page-search'}, icon('search'), input), el('div', {class: 'doc-bar'}, ...tabs, count), box);
  show();
  if (!mobile()) input.focus();
}

function stamp(text) {                                     // "2026-11-21T09:00:02" → "11월 21일 09:00"
  const found = /^(\d{4})-(\d{2})-(\d{2})T(\d{2}):(\d{2})/.exec(text || '');
  return found ? `${Number(found[2])}월 ${Number(found[3])}일 ${found[4]}:${found[5]}` : '';
}

function took(from, to) {
  const seconds = Math.round((new Date(to) - new Date(from)) / 1000);
  if (!(seconds >= 0)) return '';
  return seconds >= 60 ? `${Math.floor(seconds / 60)}분 ${seconds % 60}초` : `${seconds}초`;
}

function toolGroup(name, tools, ok, note) {
  const head = el('summary', {class: 'line ' + (ok ? 'ok' : 'down')}, el('span', {class: 'dot'}), el('span', {class: 'name', text: name}),
                  el('span', {class: 'note', text: note}), icon('right'));
  head.lastElementChild.classList.add('caret');
  if (!tools.length) return el('div', {class: 'line ' + (ok ? 'ok' : 'down')}, el('span', {class: 'dot'}), el('span', {class: 'name', text: name}), el('span', {class: 'note', text: note}));
  return el('details', {class: 'server'}, head, el('div', {class: 'toolchips'}, ...tools.map((tool) => el('span', {text: TOOLS[tool] || tool}))));
}

async function openTools(page) {
  const sheet = el('div', {class: 'sheet'}, el('p', {class: 'waiting'}, el('span', {class: 'spinner'})));
  page.append(sheet);
  let info;
  try {
    info = await (await api('/api/status')).json();
  } catch { info = null; }
  if (state.view !== 'tools') return;
  if (!info) return sheet.replaceChildren(el('p', {class: 'none', text: '상태를 받지 못했습니다.'}));
  const model = info.model.ok === false ? 'down' : info.model.ok ? 'ok' : '';
  sheet.replaceChildren(
    el('h2', null, '모델'),
    el('div', {class: 'line ' + model}, el('span', {class: 'dot'}), el('span', {class: 'name', text: info.model.name}),
       el('span', {class: 'note', text: info.model.ok === false ? '마지막 요청 실패' : ''})),
    el('h2', null, '자료 서버'),
    ...info.servers.map((server) => toolGroup(SERVERS[server.name] || server.name, server.tools, server.ok, server.ok ? `도구 ${server.tools.length}` : '연결 안 됨')),
    ...(info.local.length ? [toolGroup('문서 작업 · 전체 확인', info.local, true, `도구 ${info.local.length}`)] : []));
  if (info.refresh) {
    const done = info.refresh.finished ? took(info.refresh.started, info.refresh.finished) : '진행 중';
    sheet.append(el('h2', null, '자료 갱신', el('span', {text: [stamp(info.refresh.started), done].filter(Boolean).join(' · ')})));
    for (const step of info.refresh.steps) {
      sheet.append(el('div', {class: 'line ' + (step.ok ? 'ok' : 'down')}, el('span', {class: 'dot'}), el('span', {class: 'name', text: step.name}),
                      el('span', {class: 'note', text: step.note || (step.ok ? '' : '실패')})));
    }
  }
  loadStatus().catch(() => {});                              // 방금 다시 확인한 연결 상태를 위쪽 표시에도 반영한다
}

// ── 계정 화면들이 함께 쓰는 것 ──────────────────────────────────────────
async function postJson(path, body) {                      // → [답, 실패 문구(성공이면 '')]. 로그인이 풀렸으면 답이 null(로그인 화면으로 넘어가는 중)
  try {
    const response = await api(path, {method: 'POST', headers: API_HEADERS, body: JSON.stringify(body)});
    const reply = await response.json().catch(() => ({}));
    return [reply, response.ok ? '' : reply.error || '처리하지 못했습니다.'];
  } catch (error) {
    return error.message === 'login' ? [null, ''] : [{}, '연결이 끊겼습니다. 다시 해 보세요.'];
  }
}

function pillButton(label, kind, handler) {                // kind: '' | 'solid' | 'danger' | 'danger solid'
  const button = el('button', {type: handler ? 'button' : 'submit', class: 'pill keep' + (kind ? ' ' + kind : '')}, el('span', {text: label}));
  if (handler) button.addEventListener('click', () => handler(button));
  return button;
}

function flag(text, kind) { return el('span', {class: 'flag' + (kind ? ' ' + kind : ''), text}); }

function ago(seconds) {                                    // "방금" · "5분 전" · "3시간 전" · "2일 전" · 그 전은 날짜
  const gap = Date.now() / 1000 - seconds;
  if (gap < 60) return '방금';
  if (gap < 3600) return `${Math.floor(gap / 60)}분 전`;
  if (gap < 86400) return `${Math.floor(gap / 3600)}시간 전`;
  if (gap < 7 * 86400) return `${Math.floor(gap / 86400)}일 전`;
  return when(seconds);
}

function stampOf(seconds) {                                // "오늘 09:12" · "11월 29일 09:12"
  const at = new Date(seconds * 1000), clock = `${String(at.getHours()).padStart(2, '0')}:${String(at.getMinutes()).padStart(2, '0')}`;
  return (at.toDateString() === new Date().toDateString() ? '오늘' : `${at.getMonth() + 1}월 ${at.getDate()}일`) + ' ' + clock;
}

function shortNumber(number) {                             // 12,345 → "1.2만", 123,456,789 → "1.2억"
  const trim = (value) => (value >= 100 ? String(Math.round(value)) : value.toFixed(1).replace(/\.0$/, ''));
  number = Number(number) || 0;
  return number >= 1e8 ? trim(number / 1e8) + '억' : number >= 1e4 ? trim(number / 1e4) + '만' : number.toLocaleString();
}

const dayKey = (date) => `${date.getFullYear()}-${String(date.getMonth() + 1).padStart(2, '0')}-${String(date.getDate()).padStart(2, '0')}`;
const tokens = (usage) => (Number(usage.prompt_tokens) || 0) + (Number(usage.completion_tokens) || 0);

// ── 계정(관리자): 가입 신청 검토, 계정마다의 접속·사용량, 정지·해제·재설정 메일·지우기 ──
async function openAccounts(page) {
  const sheet = el('div', {class: 'sheet wide'}, el('p', {class: 'waiting'}, el('span', {class: 'spinner'})));
  page.append(sheet);
  const opened = new Set(), details = new Map();          // 펼친 계정, 받아 둔 접속 기록·날별 사용량
  let info = null;

  const decide = async (name, action) => {
    const [reply, failed] = await postJson('/api/accounts', {name, action});
    if (!reply) return;
    if (failed) { alert(failed); return reply.pending ? paint(reply) : load(); }
    if (action === 'remove' || action === 'reject') { opened.delete(name); details.delete(name); }
    paint(reply);
  };

  const actions = (person) => {
    const box = el('div', {class: 'person-actions'});
    const signup = person.kind === 'signup';
    if (signup && person.status === 'active') {
      box.append(pillButton('정지', '', (button) => {
        if (!confirm(`"${person.name}" 계정을 정지할까요? 바로 로그아웃되고, 해제할 때까지 로그인할 수 없습니다.`)) return;
        button.disabled = true;
        decide(person.name, 'suspend');
      }));
    }
    if (signup && person.status === 'suspended') box.append(pillButton('정지 해제', 'solid', (button) => { button.disabled = true; decide(person.name, 'resume'); }));
    if (person.status === 'active' && person.email && !person.passkey_only) {
      box.append(pillButton('재설정 메일', '', async (button) => {
        if (!confirm(`${person.email} 로 비밀번호 재설정 링크를 보낼까요?`)) return;
        button.disabled = true;
        const [reply, failed] = await postJson('/api/accounts', {name: person.name, action: 'reset'});
        if (!reply) return;
        if (failed) { button.disabled = false; return alert(failed); }
        button.lastElementChild.textContent = '보냈습니다';
      }));
    }
    if (signup) {
      box.append(pillButton('지우기', 'danger', (button) => {
        if (!confirm(`"${person.name}" 계정을 지울까요?\n대화·문서·맡긴 일·기록이 모두 지워지고 되돌릴 수 없습니다.`)) return;
        button.disabled = true;
        decide(person.name, 'remove');
      }));
    }
    return box.childElementCount ? box : null;
  };

  const history = (data) => {                              // 최근 30일 사용량 막대와 접속 기록
    const days = new Map((data.usage || []).map((row) => [row.day, row]));
    const slots = [];
    for (let back = 29; back >= 0; back--) { const date = new Date(); date.setDate(date.getDate() - back); slots.push(date); }
    const rows = slots.map((date) => days.get(dayKey(date)) || {questions: 0, runs: 0, mails: 0, prompt_tokens: 0, completion_tokens: 0});
    const sum = (key) => rows.reduce((total, row) => total + (Number(row[key]) || 0), 0);
    const total = `질문 ${sum('questions').toLocaleString()} · 토큰 ${shortNumber(rows.reduce((all, row) => all + tokens(row), 0))} · 에이전트 ${sum('runs')} · 메일 ${sum('mails')}`;
    const peak = Math.max(1, ...rows.map((row) => Number(row.questions) || 0));
    const readout = el('span', {text: total});
    const bars = el('div', {class: 'bars'});
    rows.forEach((row, index) => {
      const date = slots[index], text = `${date.getMonth() + 1}월 ${date.getDate()}일 · 질문 ${row.questions} · 토큰 ${shortNumber(tokens(row))} · 에이전트 ${row.runs} · 메일 ${row.mails}`;
      const fill = el('i');
      fill.style.height = (row.questions ? Math.max(6, (row.questions / peak) * 100) : 0) + '%';
      const slot = el('span', {title: text}, fill);
      slot.addEventListener('pointerenter', () => { readout.textContent = text; });
      bars.append(slot);
    });
    bars.addEventListener('pointerleave', () => { readout.textContent = total; });
    const visits = data.visits || [];
    const visitRow = (visit) => el('div', {class: 'visit'},
      el('span', {class: 'at', text: stampOf(visit.last)}), el('span', {class: 'ip', text: visit.ip}),
      el('span', {text: (info.located && visit.place) || '—'}), el('span', {text: visit.agent || '—'}),
      el('span', {class: 'hits', text: `${visit.hits}회`, title: `처음 ${stampOf(visit.first)}`}));
    const list = el('div', {class: 'visits'}, ...visits.slice(0, 8).map(visitRow));
    if (visits.length > 8) {
      const more = el('button', {type: 'button', class: 'visits-more', text: `${visits.length - 8}건 더 보기`});
      more.addEventListener('click', () => more.replaceWith(...visits.slice(8).map(visitRow)));
      list.append(more);
    }
    return [el('h3', null, '최근 30일', readout), bars,
            el('div', {class: 'bars-axis'}, el('span', {text: `${slots[0].getMonth() + 1}월 ${slots[0].getDate()}일`}), el('span', {text: '오늘'})),
            el('h3', null, '접속 기록', el('span', {text: visits.length ? `${visits.length}건` : ''})),
            visits.length ? list : el('p', {class: 'person-none', text: '기록 없음'})];
  };

  const personRow = (person) => {
    const month = person.month || {}, today = person.today || {};
    const name = el('span', {class: 'person-name'}, el('strong', {text: person.name}));
    if (person.kind === 'config') name.append(flag('관리자', 'key'));
    if (person.status === 'suspended') name.append(flag('정지', 'bad'));
    if (person.passkeys) name.append(flag(person.passkey_only ? '패스키만' : '패스키'));
    const mail = el('span', {class: 'person-mail', text: person.email || '메일 없음'});
    if (person.email && !person.verified) mail.append(flag('확인 전'));
    const last = person.last;
    const seen = el('span', {class: 'person-seen'}, el('span', {text: last ? ago(last.last) : '—'}),
                    last ? el('span', {class: 'sub', text: `${(info.located && last.place) || '—'} · ${last.ip}`, title: last.agent || ''}) : null);
    const stat = (label, text, zero, title) => el('span', {class: 'num' + (zero ? ' zero' : ''), 'data-label': label, ...(title ? {title} : {})}, text);
    const used = tokens(month);
    const stats = el('span', {class: 'person-stats'},
      stat('질문', `${today.questions || 0} / ${month.questions || 0}`, !month.questions, '오늘 / 이번 달'),
      stat('토큰', shortNumber(used), !used, `이번 달 · 입력 ${(month.prompt_tokens || 0).toLocaleString()} · 출력 ${(month.completion_tokens || 0).toLocaleString()}`),
      stat('에이전트', String(month.runs || 0), !month.runs, '이번 달 에이전트 실행'),
      stat('메일', String(month.mails || 0), !month.mails, '이번 달 보낸 메일'),
      stat('파일', person.files ? size(person.files) : '—', !person.files));
    const caret = icon('right');
    const row = el('button', {type: 'button', class: 'person-row', 'aria-expanded': 'false'}, el('span', {class: 'person-id'}, name, mail), seen, stats, caret);
    const detail = el('div', {class: 'person-detail'});
    const node = el('div', {class: 'person' + (person.status === 'suspended' ? ' off' : '')}, row, detail);
    const fill = async () => {
      const head = actions(person);
      const known = details.get(person.name);
      detail.replaceChildren(...[head, ...(known ? history(known) : [el('p', {class: 'waiting'}, el('span', {class: 'spinner'}))])].filter(Boolean));
      if (known) return;
      let data = null;
      try {
        const response = await api('/api/accounts?name=' + encodeURIComponent(person.name));
        if (response.ok) data = await response.json();
      } catch { data = null; }
      if (!detail.isConnected) return;
      if (!data) return detail.replaceChildren(...[head, el('p', {class: 'person-none', text: '기록을 받지 못했습니다.'})].filter(Boolean));
      details.set(person.name, data);
      detail.replaceChildren(...[head, ...history(data)].filter(Boolean));
    };
    const show = (open) => {
      node.classList.toggle('open', open);
      row.setAttribute('aria-expanded', String(open));
      detail.hidden = !open;
      if (open) { opened.add(person.name); fill(); } else opened.delete(person.name);
    };
    row.addEventListener('click', () => show(!opened.has(person.name)));
    show(opened.has(person.name));
    return node;
  };

  const paint = (next) => {
    if (state.view !== 'accounts') return;
    if (next) info = next;
    if (!info || !info.pending) return sheet.replaceChildren(el('p', {class: 'none', text: '계정 목록을 받지 못했습니다.'}));
    $('accountmark').hidden = !info.pending.length;
    const pendingRow = (account) => el('div', {class: 'topic'},
      el('div', {class: 'topic-main'}, el('strong', {text: account.name}), el('span', {text: account.email})),
      el('span', {class: 'result-side', text: when(account.created)}),
      el('span', {class: 'account-actions'}, pillButton('승인', 'solid', (button) => { button.disabled = true; decide(account.name, 'approve'); }),
                                                pillButton('거절', '', (button) => { button.disabled = true; decide(account.name, 'reject'); })));
    const people = info.people || [];
    const head = el('div', {class: 'people-head', 'aria-hidden': 'true'}, el('span', {text: '아이디'}), el('span', {text: '최근 접속'}),
                    el('span', {class: 'person-stats'}, el('span', {class: 'num', text: '질문 오늘/월'}), el('span', {class: 'num', text: '토큰/월'}),
                       el('span', {class: 'num', text: '에이전트/월'}), el('span', {class: 'num', text: '메일/월'}), el('span', {class: 'num', text: '파일'})), el('span'));
    sheet.replaceChildren(...[
      el('h2', null, '가입 신청', el('span', {text: info.pending.length ? `${info.pending.length}건` : ''})),
      ...info.pending.map(pendingRow),
      info.pending.length ? null : el('p', {class: 'none', text: '기다리는 신청이 없습니다.'}),
      el('h2', null, '계정', el('span', {text: `${people.length}개`})),
      el('div', {class: 'people'}, head, ...people.map(personRow)),
      info.located && info.credit ? el('p', {class: 'credit'}, el('a', {href: safeUrl(info.credit_url) || '#', target: '_blank', rel: 'noopener noreferrer', text: info.credit})) : null,
    ].filter(Boolean));                                       // 빈 자리(null)를 그대로 넣으면 글자로 찍힌다
  };
  const load = async () => {
    let next;
    try { next = await (await api('/api/accounts')).json(); } catch { next = null; }
    paint(next);
  };
  load();
}

// ── 계정 설정: 메일 주소·메일 받기·비밀번호·패스키·계정 지우기 ──────────
const b64url = {
  bytes(text) {
    const plain = atob(String(text).replace(/-/g, '+').replace(/_/g, '/') + '==='.slice((String(text).length + 3) % 4));
    return Uint8Array.from(plain, (char) => char.charCodeAt(0));
  },
  text(buffer) {
    let plain = '';
    for (const byte of new Uint8Array(buffer)) plain += String.fromCharCode(byte);
    return btoa(plain).replace(/\+/g, '-').replace(/\//g, '_').replace(/=+$/, '');
  },
};

async function makePasskey() {                            // → [계정 정보, 실패 문구]. 사용자가 취소하면 둘 다 비어 있다
  const [start, refused] = await postJson('/api/passkey', {step: 'options'});
  if (!start || refused) return [null, refused];
  const options = start.options;
  const publicKey = {...options, challenge: b64url.bytes(options.challenge), user: {...options.user, id: b64url.bytes(options.user.id)},
                     excludeCredentials: (options.excludeCredentials || []).map((item) => ({...item, id: b64url.bytes(item.id)}))};
  let made;
  try {
    made = await navigator.credentials.create({publicKey});
  } catch (error) {
    if (error.name === 'InvalidStateError') return [null, '이 기기에는 이미 등록한 패스키가 있습니다.'];
    if (error.name === 'NotAllowedError' || error.name === 'AbortError') return [null, ''];
    return [null, '패스키를 만들지 못했습니다.'];
  }
  if (!made) return [null, ''];
  const response = made.response;
  const credential = {id: made.id, rawId: b64url.text(made.rawId), type: made.type,
                      response: {clientDataJSON: b64url.text(response.clientDataJSON), attestationObject: b64url.text(response.attestationObject),
                                 transports: response.getTransports ? response.getTransports() : []},
                      clientExtensionResults: made.getClientExtensionResults ? made.getClientExtensionResults() : {},
                      authenticatorAttachment: made.authenticatorAttachment || undefined};
  const [account, failed] = await postJson('/api/passkey', {step: 'finish', credential});
  return [failed ? null : account, failed];
}

async function openSettings(page) {
  const sheet = el('div', {class: 'sheet'}, el('p', {class: 'waiting'}, el('span', {class: 'spinner'})));
  page.append(sheet);
  let info = null;
  try {
    const response = await api('/api/account');
    if (response.ok) info = await response.json();
  } catch { info = null; }
  if (state.view !== 'settings') return;
  if (!info || !info.name) return sheet.replaceChildren(el('p', {class: 'none', text: '계정 정보를 받지 못했습니다.'}));
  // open: 펼친 칸(email · password · delete) · step: 메일 칸의 단계(address · code) · done: 칸마다 잠깐 보일 완료 문구 · error: 칸 밖의 실패 문구
  const ui = {open: info.pending_email ? 'email' : '', step: info.pending_email ? 'code' : 'address', done: {}, error: {}};

  const act = async (body) => {                            // 계정 정보를 고치고 다시 그린다. 실패하면 [답, 문구] 를 돌려준다
    const [reply, failed] = await postJson('/api/account', body);
    if (!reply) return {error: ''};
    if (failed) return {error: failed, field: reply.field};
    info = reply;
    return null;
  };

  const row = (label, value, ...side) => el('div', {class: 'pref'}, el('span', {class: 'pref-label', text: label}),
                                             el('div', {class: 'pref-value'}, ...value.filter(Boolean)), el('span', {class: 'pref-side'}, ...side.filter(Boolean)));
  const open = (name, step) => pillButton('바꾸기', '', () => { ui.open = name; ui.step = step || ui.step; ui.done = {}; paint(name); });
  const input = (name, label, type, extra) => el('input', {name, type, 'aria-label': label, placeholder: label, ...extra});

  const form = (inputs, buttons, submit) => {               // submit: 성공하면 null, 실패하면 {error, field}
    const error = el('p', {class: 'pref-error', role: 'alert'});
    error.hidden = true;
    const cancel = pillButton('취소', '', () => { ui.open = ''; paint(); });
    const node = el('form', {class: 'pref-form', novalidate: ''}, el('div', {class: 'pref-inputs'}, ...inputs), el('div', {class: 'pref-buttons'}, ...buttons, cancel), error);
    node.addEventListener('submit', async (event) => {
      event.preventDefault();
      for (const item of inputs) item.removeAttribute('aria-invalid');
      error.hidden = true;
      for (const button of node.querySelectorAll('button')) button.disabled = true;
      const problem = await submit(event.submitter);
      if (!node.isConnected) return;
      for (const button of node.querySelectorAll('button')) button.disabled = false;
      if (!problem || !problem.error) return;
      error.textContent = problem.error;
      error.hidden = false;
      const bad = inputs.find((item) => item.name === problem.field);
      if (bad) { bad.setAttribute('aria-invalid', 'true'); bad.focus(); bad.select(); }
    });
    return node;
  };

  const emailForm = () => {
    if (ui.step === 'code' && info.pending_email) {
      const code = input('code', '확인 코드 6자리', 'text', {inputmode: 'numeric', autocomplete: 'one-time-code', maxlength: '6'});
      const again = pillButton('다시 보내기', '', async (button) => {
        button.disabled = true;
        const problem = await act({action: 'email_code', email: info.pending_email});
        button.disabled = false;
        ui.done.email = problem ? '' : '코드를 다시 보냈습니다.';
        if (problem) { ui.error.email = problem.error; } else ui.error.email = '';
        paint('email');
      });
      const node = form([code], [pillButton('확인', 'solid'), again], async () => {
        if (!/^\d{6}$/.test(code.value.trim())) return {error: '메일로 받은 6자리 숫자를 넣어 주세요.', field: 'code'};
        const problem = await act({action: 'email_confirm', code: code.value.trim()});
        if (problem) return problem;
        ui.open = ''; ui.step = 'address'; ui.done.email = '메일 주소를 바꿨습니다.';
        paint();
        return null;
      });
      node.prepend(el('p', {class: 'pref-hint'}, el('strong', {text: info.pending_email}), ' 로 보낸 코드'));
      if (ui.error.email) { const error = node.querySelector('.pref-error'); error.textContent = ui.error.email; error.hidden = false; ui.error.email = ''; }
      return node;
    }
    const address = input('email', '새 메일 주소', 'email', {autocomplete: 'email', maxlength: '120'});
    return form([address], [pillButton('코드 보내기', 'solid')], async () => {
      const value = address.value.trim();
      if (!/^[^\s@]+@[^\s@]+\.[^\s@]+$/.test(value)) return {error: '메일 주소를 확인해 주세요.', field: 'email'};
      const problem = await act({action: 'email_code', email: value});
      if (problem) return problem;
      ui.step = 'code';
      paint('email');
      return null;
    });
  };

  const passwordForm = () => {
    const current = input('current', '지금 비밀번호', 'password', {autocomplete: 'current-password'});
    const fresh = input('password', '새 비밀번호 (8자 이상)', 'password', {autocomplete: 'new-password'});
    const again = input('again', '새 비밀번호 다시', 'password', {autocomplete: 'new-password'});
    return form([current, fresh, again], [pillButton('바꾸기', 'solid')], async () => {
      if (!current.value) return {error: '지금 비밀번호를 넣어 주세요.', field: 'current'};
      if (fresh.value.length < 8) return {error: '새 비밀번호는 8자 이상이어야 합니다.', field: 'password'};
      if (fresh.value !== again.value) return {error: '새 비밀번호가 서로 다릅니다.', field: 'again'};
      const problem = await act({action: 'password', current: current.value, password: fresh.value});
      if (problem) return problem;
      ui.open = ''; ui.done.password = '바꿨습니다. 다른 기기에서는 로그아웃되었습니다.';
      paint();
      return null;
    });
  };

  const deleteForm = () => {
    const password = input('password', '비밀번호', 'password', {autocomplete: 'current-password'});
    return form([password], [pillButton('계정 지우기', 'danger solid')], async () => {
      if (!password.value) return {error: '비밀번호를 넣어 주세요.', field: 'password'};
      if (!confirm('계정을 지울까요?\n대화·문서·맡긴 일이 모두 지워지고 되돌릴 수 없습니다.')) return null;
      const [reply, failed] = await postJson('/api/account', {action: 'delete', password: password.value});
      if (!reply) return {error: ''};
      if (failed) return {error: failed, field: reply.field === 'current' ? 'password' : reply.field};
      forgetDrafts();
      location.assign('/login');
      return null;
    });
  };

  const toggle = (on, label, disabled, change) => {
    const button = el('button', {type: 'button', class: 'switch', role: 'switch', 'aria-checked': String(Boolean(on)), 'aria-label': label});
    button.disabled = Boolean(disabled);
    button.addEventListener('click', async () => {
      button.disabled = true;
      const problem = await change(!on);
      if (problem && problem.error) alert(problem.error);
      ui.focus = `.switch[aria-label="${label}"]`;           // 다시 그린 뒤에도 같은 스위치에 초점을 둔다
      paint();
    });
    return button;
  };

  const passkeyRow = (key) => {
    const last = info.passkeys.length === 1 && info.passkey_only;
    const remove = iconButton('trash', '패스키 지우기', async () => {
      if (!confirm(`"${key.name}" 패스키를 지울까요?` + (last ? '\n마지막 패스키라 비밀번호 로그인이 다시 켜집니다.' : ''))) return;
      remove.disabled = true;
      const problem = await act({action: 'passkey_remove', id: key.id});
      if (problem && problem.error) alert(problem.error);
      ui.focus = '.pref-add';
      paint();
    });
    const name = el('strong', {text: key.name || '패스키'});
    const rename = iconButton('edit', '이름 바꾸기', () => {          // 이름 자리에서 바로 고친다: Enter · 칸 밖을 누르면 저장, Esc 는 그대로
      const field = el('input', {class: 'key-name', maxlength: '40', 'aria-label': '패스키 이름', autocomplete: 'off'});
      field.value = key.name || '';
      let finished = false;
      const finish = async (save) => {
        if (finished) return;
        finished = true;
        const value = field.value.trim();
        ui.focus = `[data-key="${CSS.escape(key.id)}"] .rename`;
        if (save && value && value !== key.name) {
          field.disabled = true;
          const problem = await act({action: 'passkey_rename', id: key.id, name: value});
          if (problem && problem.error) ui.error.passkey = problem.error;
        }
        paint();
      };
      field.addEventListener('keydown', (event) => {
        if (event.key === 'Enter' && !event.isComposing) { event.preventDefault(); finish(true); }
        else if (event.key === 'Escape') { event.preventDefault(); event.stopPropagation(); finish(false); }
      });
      field.addEventListener('blur', () => finish(true));
      name.replaceWith(field);
      rename.hidden = true;
      field.focus();
      field.select();
    });
    rename.classList.add('rename');
    const node = el('div', {class: 'pref key'}, icon('key'),
                    el('div', {class: 'pref-value'}, name,
                       el('span', {class: 'sub', text: `등록 ${new Date(key.created * 1000).toDateString() === new Date().toDateString() ? '오늘' : when(key.created)} · ` + (key.used ? `사용 ${ago(key.used)}` : '쓴 적 없음')})),
                    el('span', {class: 'pref-side'}, rename, remove));
    node.dataset.key = key.id;
    return node;
  };

  const paint = (focus) => {
    if (state.view !== 'settings') return;
    const noMail = !info.mail_ready;
    const email = row('메일', [
      el('span', null, info.email || '없음', info.email && !info.verified ? flag('확인 전') : null),
      ui.done.email ? el('span', {class: 'pref-done', text: ui.done.email}) : null,
      noMail ? el('span', {class: 'sub', text: '메일 발송 설정 없음'}) : null],
      ui.open === 'email' || noMail ? null : open('email', 'address'));
    if (noMail) email.lastElementChild.append(Object.assign(pillButton('바꾸기', '', () => {}), {disabled: true}));
    const passkeys = window.PublicKeyCredential ? el('button', {type: 'button', class: 'pref-add'}, icon('plus'), el('span', {text: '패스키 추가'})) : null;
    if (passkeys) {
      passkeys.addEventListener('click', async () => {
        passkeys.disabled = true;
        const [account, failed] = await makePasskey();
        if (account) info = account;
        ui.error.passkey = failed;
        paint();
      });
    }
    const keyBox = el('div', {class: 'prefs'}, ...info.passkeys.map(passkeyRow), passkeys,
                      ui.error.passkey ? el('p', {class: 'pref-error pad', role: 'alert', text: ui.error.passkey}) : null);
    ui.error.passkey = '';
    const parts = [
      el('h2', null, '계정'),
      el('div', {class: 'prefs'},
         row('아이디', [el('strong', {text: info.name})]),
         email,
         ui.open === 'email' ? emailForm() : null,
         row('메일 받기', [noMail ? el('span', {class: 'sub', text: '메일 발송 설정 없음'}) : null],
             toggle(info.mail && !noMail, '메일 받기', noMail, (on) => act({action: 'mail', on})))),
      el('h2', null, '로그인'),
      el('div', {class: 'prefs'},
         row('비밀번호', [
           el('span', {text: info.passkey_only ? '로그인에는 쓰지 않음' : '••••••••'}),
           ui.done.password ? el('span', {class: 'pref-done', text: ui.done.password}) : null],
           ui.open === 'password' ? null : open('password')),
         ui.open === 'password' ? passwordForm() : null,
         info.configured ? row('패스키로만', [el('span', {class: 'sub', text: info.passkeys.length ? '비밀번호 로그인 끄기' : '먼저 패스키를 등록해 주세요'})],
                               toggle(info.passkey_only, '비밀번호 로그인 끄기 (패스키로만)', !info.passkey_only && !info.passkeys.length, (on) => {
                                 if (on && !confirm('비밀번호로는 로그인할 수 없게 됩니다. 등록한 패스키로만 들어올 수 있습니다.\n끌까요?')) return null;
                                 return act({action: 'passkey_only', on});
                               })) : null),
      el('h2', null, '패스키', el('span', {text: info.passkeys.length ? `${info.passkeys.length}개` : ''})),
      keyBox,
      info.deletable ? el('div', {class: 'prefs danger-zone'},
                          row('계정 지우기', [], ui.open === 'delete' ? null : pillButton('지우기', 'danger', () => { ui.open = 'delete'; paint('delete'); })),
                          ui.open === 'delete' ? deleteForm() : null) : null,
    ].filter(Boolean);
    sheet.replaceChildren(...parts);
    if (focus) { const first = sheet.querySelector('.pref-form input'); if (first) first.focus(); }
    else if (ui.focus) { const back = sheet.querySelector(ui.focus); if (back) back.focus(); }
    ui.focus = '';
  };
  paint();
}

(async () => {
  try {
    const desk = watchDesk().catch(() => {});
    if (!await loadStatus()) setTimeout(() => loadStatus().catch(() => {}), 2500);     // 서버가 막 떴으면 자료 서버 확인이 조금 늦다
    let opened = false;
    if (state.admin) {
      setInterval(() => loadStatus().catch(() => {}), 300000);                            // 새 가입 신청이 왔는지 가끔 본다
      if (new URLSearchParams(location.search).get('view') === 'accounts') { history.replaceState(null, '', '/'); setView('accounts'); opened = true; }      // 알림 메일의 링크
    }
    await loadList();
    await desk;
    let reopen = '';
    try { reopen = sessionStorage.getItem('open') || ''; } catch { /* 무시 */ }
    const answering = state.conversations.find((item) => item.id === reopen && item.running);
    if (!opened && answering) await openConversation(answering.id);                  // 답을 받던 대화에서 새로고침했으면 그 대화로 돌아가 이어 받는다
    else if (!opened && state.desk && state.desk.available) await openDesk();         // 들어오면 에이전트 대화부터
    else if (!opened) { loadDraft(); $('input').focus(); }
  } catch { /* 로그인 화면으로 넘어가는 중 */ }
})();
