'use strict';

const $ = id => document.getElementById(id);
const page = document.body.dataset.page;
const query = new URLSearchParams(location.search);
const segments = location.pathname.split('/');
const groupPage = page === 'group';
const roomsPage = page === 'rooms';
const cabinetsPage = roomsPage && location.pathname === '/cabinets';
const isCatalog = page === 'groups' || roomsPage;
const selection = (segments[1] === 'g' || segments[1] === 'r') ?
  decodeURIComponent(segments[2]) : query.get(groupPage ? 'group' : 'room');
const state = { data: null, filter: '' };
const readableDate = new Intl.DateTimeFormat('ru-RU', {
  weekday: 'long', day: 'numeric', month: 'long', timeZone: 'UTC'
});
const weekday = new Intl.DateTimeFormat('ru-RU', { weekday: 'long', timeZone: 'UTC' });
const month = new Intl.DateTimeFormat('ru-RU', { day: 'numeric', month: 'long', year: 'numeric', timeZone: 'UTC' });

function node(tag, value = '', className = '') {
  const item = document.createElement(tag);
  item.textContent = value;
  if (className) item.className = className;
  return item;
}

function route(kind, value, day = query.get('date')) {
  const path = kind === 'group' ? '/g/' + encodeURIComponent(value) :
    kind === 'room' ? '/r/' + encodeURIComponent(value) :
      kind === 'rooms' ? (cabinetsPage ? '/cabinets' : '/rooms') : '/';
  return path + (day ? '?' + new URLSearchParams({ date: day }) : '');
}

function link(value, href, className = '') {
  const anchor = node('a', value, className);
  anchor.href = href;
  return anchor;
}

function dateObject(day) {
  return new Date(day + 'T12:00:00Z');
}

function normal(value) {
  return value.toLocaleLowerCase('ru').replace(/[^a-zа-яё\d]+/g, '');
}

function applyTheme(theme) {
  document.documentElement.dataset.theme = theme;
  document.querySelector('meta[name="theme-color"]').content = theme === 'dark' ? '#121210' : '#f6f5f1';
  const label = theme === 'dark' ? 'Светлая тема' : 'Тёмная тема';
  $('theme').textContent = label;
  $('theme').setAttribute('aria-label', label);
}

try {
  applyTheme(localStorage.getItem('tyum-paper-theme') === 'dark' ? 'dark' : 'light');
} catch {
  applyTheme('light');
}
$('theme').onclick = () => {
  const theme = document.documentElement.dataset.theme === 'dark' ? 'light' : 'dark';
  applyTheme(theme);
  try { localStorage.setItem('tyum-paper-theme', theme); } catch { /* Storage is optional. */ }
};

if (cabinetsPage) {
  $('rooms-title').textContent = 'Кабинеты';
  document.title = 'Кабинеты · ТюмКЭУП';
  $('catalog-search').placeholder = 'Найти кабинет';
  $('catalog-search').labels[0].textContent = 'Найти кабинет';
  document.querySelector('.nav a[href="/rooms"]').removeAttribute('aria-current');
  document.querySelector('.nav a[href="/cabinets"]').setAttribute('aria-current', 'page');
}

function selectedDay() {
  return state.data.days.find(day => day.date === query.get('date')) || state.data.days[0];
}

function renderDates(day) {
  $('masthead-date').textContent = day ? day.date.split('-').reverse().join('.') : '';
  $('dates').replaceChildren(...state.data.days.map(entry => {
    const text = readableDate.format(dateObject(entry.date));
    const label = entry.date === state.data.today ? 'Сегодня, ' + text : text;
    const anchor = link(label, route(page, selection, entry.date), 'chip');
    if (entry === day) anchor.setAttribute('aria-current', 'date');
    return anchor;
  }));
  $('dates').hidden = !day;
}

function courseFor(group, day) {
  const entered = group.match(/-(\d{2})-\d{2}[а-яa-z]?$/i);
  if (!entered || !day) return 0;
  const dt = dateObject(day);
  const studyYear = dt.getUTCFullYear() - (dt.getUTCMonth() < 8 ? 1 : 0);
  return studyYear - 2000 - Number(entered[1]) + 1;
}

function roomsIn(day) {
  const rooms = new Map();
  for (const [group, lessons] of Object.entries(day?.groups || {})) {
    for (const item of lessons) {
      if (!item.room || item.cancelled) continue;
      for (const raw of item.room.split(' / ')) {
        const numeric = raw.match(/\d+[а-яa-z]?/i)?.[0];
        const id = numeric || raw.toLocaleLowerCase('ru');
        const prefix = raw.match(/^(каб|лаб|ауд|к\/л)/i)?.[1]?.toLowerCase();
        const kind = { каб: 'Кабинет', лаб: 'Лаборатория', ауд: 'Аудитория', 'к/л': 'Аудитория' }[prefix] ||
          (/с\s*\/\s*з/i.test(raw) ? 'Спортивный зал' : 'Аудитория');
        if (!rooms.has(id)) rooms.set(id, { id, label: numeric || (kind === 'Спортивный зал' ? kind : raw), kinds: new Set(), lessons: [] });
        const room = rooms.get(id);
        room.kinds.add(kind);
        room.lessons.push({ ...item, group });
      }
    }
  }
  return rooms;
}

function setCatalogFilters(options) {
  const values = [['', 'Все'], ...options];
  if (!values.some(([value]) => value === state.filter)) state.filter = '';
  $('catalog-filters').replaceChildren(...values.map(([value, name]) => {
    const button = node('button', name, 'chip');
    button.type = 'button';
    button.setAttribute('aria-pressed', String(value === state.filter));
    button.onclick = () => {
      state.filter = value;
      renderCatalog();
      [...$('catalog-filters').children].find(control => control.textContent === name)?.focus();
    };
    return button;
  }));
  $('catalog-filters').hidden = options.length === 0;
}

function groupRow(group, course, day) {
  const row = node('article', '', 'group-row');
  const main = node('div', '', 'group-row__main');
  const code = node('div', '', 'group-row__code');
  code.append(link(group, route('group', group, day?.date)));
  main.append(code);
  const facts = node('div', course ? course + ' курс' : '', 'group-row__facts');
  const pairs = day?.groups[group]?.length;
  const status = node('span', pairs ? 'Пар: ' + pairs : 'Нет данных на выбранный день', 'group-row__value');
  row.append(main, facts, status);
  return row;
}

function roomTile(room, day) {
  const item = node('article', '', 'room-tile');
  const top = node('div', '', 'room-tile__top');
  const anchor = link('', route('room', room.id, day?.date), 'room-tile__name');
  anchor.setAttribute('aria-label', 'Расписание аудитории: ' + room.label);
  anchor.append(node('span', room.label, 'room-tile__num'));
  top.append(anchor);
  const kinds = [...room.kinds].filter(kind => kind !== room.label).join(' / ');
  if (kinds) top.append(node('span', kinds, 'room-tile__kind'));
  item.append(top, node('div', 'Пар: ' + room.lessons.length, 'room-tile__meta'));
  return item;
}

function renderCatalog() {
  const day = selectedDay();
  const search = normal($('catalog-search').value);
  let entries;
  let total;
  if (roomsPage) {
    const rooms = [...roomsIn(day).values()].filter(room => !cabinetsPage || room.kinds.has('Кабинет'))
      .sort((a, b) => a.id.localeCompare(b.id, 'ru', { numeric: true }));
    setCatalogFilters([...new Set(rooms.flatMap(room => [...room.kinds]))].sort().map(kind => [kind, kind]));
    total = rooms.length;
    entries = rooms.filter(room => (!state.filter || room.kinds.has(state.filter)) &&
      normal([room.id, room.label, ...room.kinds].join(' ')).includes(search)).map(room => roomTile(room, day));
  } else {
    const groups = [...state.data.groups].sort((a, b) => Number(Boolean(day?.groups[b])) -
      Number(Boolean(day?.groups[a])) || a.localeCompare(b, 'ru', { numeric: true }));
    const byCourse = group => courseFor(group, day?.date || state.data.today);
    const courses = [...new Set(groups.map(byCourse))].filter(course => course >= 1 && course <= 4).sort();
    setCatalogFilters(courses.map(course => [String(course), course + ' курс']));
    total = groups.length;
    entries = groups.filter(group => (!state.filter || String(byCourse(group)) === state.filter) &&
      normal(group).includes(search)).map(group => groupRow(group, byCourse(group), day));
  }
  $('search-count').textContent = total ? String(entries.length) : '';
  $('catalog-count').textContent = total ? String(total) : '';
  $('catalog-list').replaceChildren(...(entries.length ? entries : [
    node('p', total ? 'По запросу ничего не найдено.' : 'Пока нет данных.', 'empty')
  ]));
}

function lessonCard(item, day) {
  const row = node('li', '', 'tl');
  const time = node('div', '', 'tl__time');
  time.append(node('span', String(item.number), 'tl__pair'));
  const intervals = item.times || [];
  if (intervals.length === 1) {
    const [start, end] = intervals[0].split('–');
    time.append(node('span', start, 'tl__start'), node('span', end, 'tl__end'));
  } else {
    for (const interval of intervals) time.append(node('span', interval, 'schedule-interval'));
  }
  const body = node('div', '', 'tl__body');
  const card = node('article', '', 'class-card');
  card.append(node('h3', item.cancelled ? 'Пара отменена' : item.subject, 'class-card__subject'));
  if (item.changed && !item.cancelled) card.append(node('p', 'Изменение', 'class-card__teacher'));
  const foot = node('div', '', 'class-card__foot');
  if (groupPage && item.room && !item.cancelled) {
    for (const raw of item.room.split(' / ')) {
      const room = raw.match(/\d+[а-яa-z]?/i)?.[0] || raw.toLocaleLowerCase('ru');
      foot.append(link(raw, route('room', room, day.date), 'class-card__room'));
    }
  } else if (item.group) {
    foot.append(link(item.group, route('group', item.group, day.date), 'class-card__group'));
  }
  if (foot.childElementCount) card.append(foot);
  body.append(card);
  row.append(time, body);
  return row;
}

function renderDetail(day) {
  const room = groupPage ? null : roomsIn(day).get(selection);
  const title = groupPage ? selection : room?.label || selection;
  const course = groupPage && selection ? courseFor(selection, day?.date || state.data.today) : 0;
  $('entity-title').textContent = title || (groupPage ? 'Группа' : 'Аудитория');
  $('entity-meta').textContent = course > 0 && course <= 4 ? course + ' курс' :
    [...(room?.kinds || [])].filter(kind => kind !== title).join(' / ');
  if (title) document.title = title + ' · ТюмКЭУП';
  $('day-title').textContent = day ? readableDate.format(dateObject(day.date)) : 'Расписание на день';
  const lessons = (groupPage ? day?.groups[selection] : room?.lessons) || [];
  const sorted = [...lessons].sort((a, b) => a.number - b.number ||
    (a.times?.[0] || '').localeCompare(b.times?.[0] || ''));
  $('day-stats').textContent = sorted.length ? 'Пар: ' + sorted.length : '';
  $('status').textContent = !day ? 'Расписание ещё не опубликовано.' :
    sorted.length ? (day.has_document ? '' : 'На эту дату опубликованы только изменения.') :
      'На этот день нет данных о занятиях.';
  $('status').hidden = !$('status').textContent;
  $('timeline').replaceChildren(...sorted.map(item => lessonCard(item, day)));
}

function render() {
  const day = selectedDay();
  renderDates(day);
  if (!isCatalog) {
    renderDetail(day);
    return;
  }
  $('status').textContent = day ? '' : 'Расписание ещё не опубликовано.';
  $('status').hidden = !$('status').textContent;
  if (!roomsPage) {
    $('hero-date').hidden = !day;
    if (day) {
      const calendar = dateObject(day.date);
      $('hero-number').textContent = String(calendar.getUTCDate());
      $('hero-weekday').textContent = weekday.format(calendar);
      $('hero-month').textContent = month.format(calendar).replace(/^\d+\s+/, '').replace(/\s+г\.$/, '');
    }
  }
  renderCatalog();
}

if (isCatalog) {
  $('catalog-search').addEventListener('input', () => { if (state.data) renderCatalog(); });
  $('catalog-search').form.onsubmit = event => event.preventDefault();
} else {
  $('copy-link').onclick = async () => {
    try {
      await navigator.clipboard.writeText(location.href);
      $('copy-status').textContent = 'Ссылка скопирована.';
    } catch {
      $('copy-status').textContent = 'Скопируйте адрес страницы из браузера.';
    }
  };
}

async function refresh() {
  try {
    const response = await fetch('/api/schedule', { cache: 'no-store' });
    if (!response.ok) throw new Error('HTTP ' + response.status);
    const { today, groups, days } = await response.json();
    const data = { today, groups, days };
    if (JSON.stringify(data) === JSON.stringify(state.data) && !$('status').dataset.error) return;
    state.data = data;
    delete $('status').dataset.error;
    render();
  } catch {
    $('status').dataset.error = 'true';
    $('status').hidden = false;
    $('status').textContent = 'Не удалось обновить расписание. Повторим через минуту.';
  }
}

if (page === 'groups' && (query.get('group') || query.get('room'))) {
  const kind = query.get('group') ? 'group' : 'room';
  location.replace(route(kind, query.get(kind)));
} else {
  refresh();
  setInterval(refresh, 60_000);
}
