// fbarchive UI — plain JS, no build step. Talks to the JSON API in fbarchive/ui/server.py.

const $ = (s, el = document) => el.querySelector(s);
const $$ = (s, el = document) => [...el.querySelectorAll(s)];
const TZ = 'Europe/Budapest';
const NF = new Intl.NumberFormat('hu-HU');
const DTF = new Intl.DateTimeFormat('hu-HU', { timeZone: TZ, year: 'numeric', month: 'short', day: 'numeric', hour: '2-digit', minute: '2-digit' });
const DF = new Intl.DateTimeFormat('hu-HU', { timeZone: TZ, year: 'numeric', month: 'short', day: 'numeric' });
const DF_UTC = new Intl.DateTimeFormat('hu-HU', { timeZone: 'UTC', year: 'numeric', month: 'short', day: 'numeric' });
const MF_UTC = new Intl.DateTimeFormat('hu-HU', { timeZone: 'UTC', year: 'numeric', month: 'short' });
const REACTION = { like: '👍', love: '❤️', care: '🤗', haha: '😆', wow: '😮', sad: '😢', angry: '😠' };
const REACTION_HU = { like: 'Tetszik', love: 'Imádom', care: 'Törődöm', haha: 'Haha', wow: 'Hűha', sad: 'Szomorú', angry: 'Dühítő' };
const KEEP_HU = { page_author: 'az oldal hozzászólása', parent_of_page_reply: 'erre válaszolt az oldal', top: 'kiemelt hozzászólás' };
const DEFAULT_PAGE_SIZE = 50;
const LIST_KEYS = ['rep', 'party', 'page', 'has', 'flag', 'in'];

let META = null;
const reps = new Map();
const partyColors = new Map();
// `in` empty = search both the post text and the extras; `limit` empty = DEFAULT_PAGE_SIZE
const EMPTY = { q: '', rep: [], party: [], page: [], from: '', to: '', has: [], flag: [], author: '', sort: '', in: [], exact: '', limit: '' };
const state = structuredClone(EMPTY);
const pageSize = () => +state.limit || DEFAULT_PAGE_SIZE;
let view = 'posts';
let openPost = null;
let offset = 0;
let total = 0;
let loading = false;
let searchSeq = 0;
let pagesData = null;
let pagesSort = { key: 'rep', dir: 1 };

// --- helpers ---------------------------------------------------------------------

const esc = (s) => String(s ?? '').replace(/[&<>"']/g, (c) => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[c]));
const norm = (s) => String(s ?? '').normalize('NFD').replace(/\p{Diacritic}/gu, '').toLowerCase();
const fmtN = (n) => (n === null || n === undefined ? '–' : NF.format(n));
const fmtTs = (ts) => (ts ? DTF.format(new Date(ts * 1000)) : '–');
const fmtIso = (iso) => (iso ? DTF.format(new Date(iso)) : '–');
const fileUrl = (rel) => '/files/' + rel.split('/').map(encodeURIComponent).join('/');
const color = (party) => partyColors.get(party || '–') || '#888';
const mandateHu = (m) => (m && /^national list$/i.test(m) ? 'országos lista' : m);

function host(u) {
  try { return new URL(u).host.replace(/^www\./, ''); } catch { return u; }
}
function shortUrl(u) {
  try {
    const x = new URL(u);
    const q = x.search.length <= 24 ? x.search : '?…';   // keep profile.php?id=…
    const s = x.host.replace(/^www\./, '') + (x.pathname === '/' ? '' : x.pathname) + q;
    return s.length > 52 ? s.slice(0, 50) + '…' : s;
  } catch { return u; }
}

// Post text → HTML: escaped, links and hashtags marked, search hits (\x02…\x03) highlighted.
const URL_RE = /\bhttps?:\/\/[^\s<>"'\x02\x03]+/g;
function plain(s) {
  return esc(s).replace(/(^|[\s(])#([\p{L}\p{N}_]+)/gu, '$1<span class="tag">#$2</span>');
}
function rich(text) {
  if (!text) return '';
  let out = '';
  let last = 0;
  for (const m of text.matchAll(URL_RE)) {
    const url = m[0].replace(/[.,;:!?)\]]+$/, '');
    out += plain(text.slice(last, m.index));
    out += `<a href="${esc(url)}" target="_blank" rel="noopener noreferrer">${esc(shortUrl(url))}</a>`;
    last = m.index + url.length;
  }
  out += plain(text.slice(last));
  return out.replace(/\x02/g, '<mark>').replace(/\x03/g, '</mark>');
}

async function api(path, params) {
  const qs = params ? params.toString() : '';
  const r = await fetch(`/api/${path}${qs ? '?' + qs : ''}`, { headers: { Accept: 'application/json' } });
  const body = await r.json().catch(() => ({ error: r.statusText }));
  if (!r.ok) throw new Error(body.error || r.statusText);
  return body;
}

// --- state ↔ URL -----------------------------------------------------------------

function readURL() {
  const u = new URLSearchParams(location.search);
  for (const k of Object.keys(state)) {
    state[k] = LIST_KEYS.includes(k) ? u.getAll(k).flatMap((v) => v.split(',')).filter(Boolean) : (u.get(k) || '');
  }
  state.party = state.party.slice(0, 1);          // the panel picks one party
  view = u.get('view') === 'pages' ? 'pages' : 'posts';
  openPost = u.get('post');
}

function filterParams(extra = {}) {
  const u = new URLSearchParams();
  for (const [k, v] of Object.entries(state)) {
    if (Array.isArray(v)) v.forEach((x) => u.append(k, x));
    else if (v) u.set(k, v);
  }
  for (const [k, v] of Object.entries(extra)) if (v !== undefined && v !== null && v !== '') u.set(k, v);
  return u;
}

function writeURL() {
  const u = filterParams();
  if (view === 'pages') u.set('view', 'pages');
  if (openPost) u.set('post', openPost);
  const s = u.toString();
  history.replaceState(null, '', s ? '?' + s : location.pathname);
}

function setForm() {
  const form = $('#filter-form');
  $('#q').value = state.q;
  $('#from').value = state.from;
  $('#to').value = state.to;
  $('#sort').value = state.sort;
  $('#limit').value = String(pageSize());
  $('#author').value = state.author;
  $('#exact').checked = !!state.exact;
  $('#party').value = state.party[0] || '';
  $$('input[name=in]', form).forEach((el) => { el.checked = !state.in.length || state.in.includes(el.value); });
  $$('input[name=has]', form).forEach((el) => { el.checked = state.has.includes(el.value); });
  $$('input[name=flag]', form).forEach((el) => { el.checked = state.flag.includes(el.value); });
  renderSelected();
  updateFilterCount();
}

function updateFilterCount() {
  const n = state.rep.length + state.party.length + state.page.length + state.has.length + state.flag.length
    + (state.from ? 1 : 0) + (state.to ? 1 : 0) + (state.author ? 1 : 0) + (state.in.length ? 1 : 0)
    + (state.exact ? 1 : 0);
  $('#filters-toggle').textContent = n ? `Szűrők (${n})` : 'Szűrők';
}

function changed() {
  updateFilterCount();
  writeURL();
  search();
}

// --- meta: parties, representatives, status ------------------------------------------

async function loadMeta() {
  META = await api('meta');
  reps.clear();
  META.reps.forEach((r) => reps.set(r.id, r));
  partyColors.clear();
  META.parties.forEach((p) => partyColors.set(p.name, p.color));
  renderStatus();
}

function renderStatus() {
  const t = META.totals;
  const crawled = Object.values(META.pages).filter((p) => p.name).length;
  const active = Object.values(META.pages).filter((p) => p.active).length;
  const run = META.last_run;
  let s = `${fmtN(t.posts)} poszt · ${crawled}/${active} oldal mentve`;
  if (run) s += ` · utolsó futás: ${fmtIso(run.finished_at || run.started_at)}${run.status && run.status !== 'ok' ? ` (${esc(run.status)})` : ''}`;
  const ix = META.index || {};
  if (ix.building || ix.pending) s += ` · <span class="warn">keresőindex épül: ${fmtN(ix.indexed)}/${fmtN(ix.indexed + ix.pending)}</span>`;
  if (ix.error) s += ` · <span class="warn" title="${esc(ix.error)}">keresőindex hiba</span>`;
  $('#status').innerHTML = s;
}

function renderPartySelect() {
  const sel = $('#party');
  sel.innerHTML = '<option value="">Mind</option>' + META.parties.map((p) =>
    `<option value="${esc(p.name)}">${esc(p.name)} (${fmtN(p.posts)})</option>`).join('');
  sel.value = state.party[0] || '';
}

// The MP picker: a text box that lists matching MPs; picking one adds it to the
// filter (several can be picked), shown as removable chips under the panel.
let comboItems = [];
let comboIndex = -1;
function comboMatches() {
  const f = norm($('#rep-input').value.trim());
  const party = state.party[0];
  return META.reps.filter((r) => (!party || (r.party || '–') === party)
    && (!f || norm(r.name).includes(f) || norm(r.mandate).includes(f)));
}
function renderCombo(open = true) {
  const input = $('#rep-input');
  const list = $('#rep-list');
  if (!open) {
    list.hidden = true;
    input.setAttribute('aria-expanded', 'false');
    input.removeAttribute('aria-activedescendant');
    return;
  }
  comboItems = comboMatches();
  comboIndex = Math.min(comboIndex, comboItems.length - 1);
  list.innerHTML = comboItems.length ? comboItems.map((r, i) => `
    <div class="combo-item${r.resigned ? ' resigned' : ''}" role="option" id="rep-opt-${i}" data-id="${esc(r.id)}"
         aria-selected="${i === comboIndex}" title="${esc([r.party, mandateHu(r.mandate), r.status].filter(Boolean).join(' · '))}">
      <span class="tick" aria-hidden="true">${state.rep.includes(r.id) ? '✓' : ''}</span>
      <span class="dot" style="background:${color(r.party)}"></span>
      <span class="name">${esc(r.name)}${r.resigned ? ' (megbízatása megszűnt)' : ''}</span>
      <span class="meta">${esc([r.party, mandateHu(r.mandate)].filter(Boolean).join(' · '))} · ${fmtN(r.posts)} poszt</span>
    </div>`).join('') : '<div class="combo-empty">Nincs ilyen képviselő.</div>';
  list.hidden = false;
  input.setAttribute('aria-expanded', 'true');
  if (comboIndex >= 0) {
    input.setAttribute('aria-activedescendant', `rep-opt-${comboIndex}`);
    const opt = $(`#rep-opt-${comboIndex}`, list);
    if (opt) opt.scrollIntoView({ block: 'nearest' });
  } else input.removeAttribute('aria-activedescendant');
}
function pickRep(id) {
  toggle(state.rep, id);
  $('#rep-input').value = '';
  comboIndex = -1;
  renderCombo(false);
  renderSelected();
  changed();
}

function renderSelected() {
  const chips = state.rep.map((id) => {
    const r = reps.get(id);
    return `<button type="button" class="chip" aria-pressed="true" data-unrep="${esc(id)}" title="Eltávolítás"><span class="dot" style="background:${color(r && r.party)}"></span>${esc(r ? r.name : id)} <span class="x" aria-hidden="true">×</span></button>`;
  }).concat(state.page.map((url) => {
    const pg = META.pages[url] || {};
    return `<button type="button" class="chip" aria-pressed="true" data-unpage="${esc(url)}" title="Eltávolítás">Oldal: ${esc(pg.name || shortUrl(url))} <span class="x" aria-hidden="true">×</span></button>`;
  }));
  $('#rep-selected').innerHTML = chips.length ? `<span class="fp-inline-label">Kiválasztva:</span>${chips.join('')}` : '';
}

function toggle(list, value) {
  const i = list.indexOf(value);
  if (i >= 0) list.splice(i, 1); else list.push(value);
}

// --- posts --------------------------------------------------------------------------

function avatar(pageUrl) {
  const pg = (META && META.pages[pageUrl]) || {};
  if (pg.avatar) return `<img class="avatar" src="${fileUrl(pg.avatar)}" alt="" loading="lazy">`;
  return `<span class="avatar" aria-hidden="true">${esc(((pg.name || '?').trim()[0] || '?').toUpperCase())}</span>`;
}

function postReps(p) {
  const ids = [...new Set((p.pages || []).flatMap((pg) => pg.reps))];
  const pageName = norm((META.pages[p.page_url] || {}).name);
  return ids.map((id) => {
    const r = reps.get(id);
    if (!r) return '';
    // "Dúró Dóra" on the page "Dúró Dóra": the name once is enough
    const parts = [pageName.includes(norm(r.name)) && ids.length === 1 ? null : r.name, r.party, mandateHu(r.mandate)];
    return `<button type="button" data-rep="${esc(id)}" title="Csak ${esc(r.name)} posztjai"><span class="dot" style="background:${color(r.party)}"></span>${esc(parts.filter(Boolean).join(' · '))}</button>`;
  }).join('');
}

function badges(p) {
  const b = [];
  if (p.unavailable_at) b.push(`<span class="badge danger" title="A poszt oldala ekkor már nem volt elérhető: ${esc(fmtIso(p.unavailable_at))}">Törölve / nem elérhető</span>`);
  if (p.version_count > 1) b.push(`<span class="badge warn">Szerkesztve · ${p.version_count} verzió</span>`);
  if (p.author_count > 1) {
    const names = (p.actors || []).map((a) => a.name).filter(Boolean).join(', ');
    b.push(`<span class="badge info" title="${esc(names)}">Közös poszt · ${p.author_count} szerző</span>`);
  }
  if (p.is_page_author === 0) b.push(`<span class="badge">Más posztja: ${esc(p.author_name || '?')}</span>`);
  if (p.place && p.place.name) b.push(`<span class="badge">📍 ${esc(p.place.name)}</span>`);
  return b.length ? `<div class="badges">${b.join('')}</div>` : '';
}

function mediaGrid(p, limit = 4) {
  const items = (p.media || []).filter((m) => m.local_path || m.video_path || m.kind === 'video');
  const notSaved = (p.media || []).length - items.length;
  if (!items.length) {
    return notSaved ? `<div class="media n1"><div class="ph">${notSaved} kép (még nincs letöltve)</div></div>` : '';
  }
  const shown = items.slice(0, limit);
  const more = items.length - shown.length + Math.max(0, (p.media_count || 0) - (p.media || []).length);
  const n = shown.length;
  return `<div class="media n${n}" style="--cols:${n === 1 ? 1 : 2}">${shown.map((m, i) => {
    const img = m.local_path ? fileUrl(m.local_path) : null;
    const href = m.video_path ? fileUrl(m.video_path) : (img || m.fb_page_url || p.url || '#');
    const inner = img ? `<img src="${img}" alt="${esc(m.alt_text || '')}" loading="lazy">` : '<span class="ph">videó</span>';
    const play = m.kind === 'video' ? `<span class="play" aria-hidden="true">▶</span>` : '';
    const plus = i === n - 1 && more > 0 ? `<span class="moreimg">+${more}</span>` : '';
    const ext = href.startsWith('/') ? 'target="_blank" rel="noopener"' : 'target="_blank" rel="noopener noreferrer"';
    return `<a href="${esc(href)}" ${ext} title="${esc(m.alt_text || '')}">${inner}${play}${plus}</a>`;
  }).join('')}</div>`;
}

function linkCards(p) {
  return (p.link_cards || []).map((c) => `
    <a class="card" href="${esc(c.url)}" target="_blank" rel="noopener noreferrer">
      ${c.image ? `<img src="${fileUrl(c.image)}" alt="" loading="lazy">` : ''}
      <div class="body">
        <div class="src">${esc(c.source || host(c.url))}</div>
        <div class="t">${esc(c.title || shortUrl(c.url))}</div>
        ${c.description ? `<div class="d">${esc(c.description)}</div>` : ''}
      </div>
    </a>`).join('');
}

function sharedBlock(p, clamp = true) {
  const s = p.shared;
  if (!s) return '';
  const by = (s.actors || []).map((a) => a.name).filter(Boolean).join(', ');
  return `<div class="shared">
    <div class="by">Megosztott poszt${by ? ': <b>' + esc(by) + '</b>' : ''}${s.created_ts ? ' · ' + fmtTs(s.created_ts) : ''}${s.url ? ` · <a href="${esc(s.url)}" target="_blank" rel="noopener noreferrer">eredeti</a>` : ''}</div>
    ${s.text ? `<div class="text${clamp ? ' clamp' : ''}">${rich(s.text)}</div>` : ''}
  </div>`;
}

function reactionSummary(p) {
  const b = p.reaction_breakdown || {};
  const top = Object.entries(b).sort((x, y) => y[1] - x[1]);
  const icons = top.slice(0, 3).map(([k]) => REACTION[k] || '').join('');
  const title = top.map(([k, v]) => `${REACTION_HU[k] || k}: ${fmtN(v)}`).join(' · ');
  return `<span title="${esc(title || 'Reakciók')}">${icons || '👍'} ${fmtN(p.reactions)}</span>`;
}

function postCard(p) {
  const text = p.text_hl || p.text;
  const pcs = (p.page_comments || []).filter((c) => c.is_page_author);
  return `<article class="post${p.unavailable_at ? ' gone' : ''}" data-key="${esc(p.post_key)}">
    <div class="post-head">
      ${avatar(p.page_url)}
      <div class="who">
        <div class="page">${esc((META.pages[p.page_url] || {}).name || p.author_name || shortUrl(p.page_url))}</div>
        <div class="reps">${postReps(p)}</div>
      </div>
      <div class="when">${p.url ? `<a href="${esc(p.url)}" target="_blank" rel="noopener noreferrer" title="Megnyitás a Facebookon">${fmtTs(p.created_ts)}</a>` : fmtTs(p.created_ts)}</div>
    </div>
    ${badges(p)}
    ${p.title ? `<div class="title">${esc(p.title)}</div>` : ''}
    ${text ? `<div class="text clamp">${rich(text)}</div>` : ''}
    ${p.extra_hl ? `<div class="extra-hit">Találat a linkekben / az oldal hozzászólásaiban: ${rich(p.extra_hl)}</div>` : ''}
    ${mediaGrid(p)}
    ${linkCards(p)}
    ${sharedBlock(p)}
    ${pcs.length ? `<div class="pcomments">${pcs.map((c) => `<div class="pcomment"><span class="by">💬 Az oldal hozzászólása${c.created_ts ? ' · ' + fmtTs(c.created_ts) : ''}</span>${rich(c.text)}</div>`).join('')}</div>` : ''}
    <div class="post-foot">
      ${reactionSummary(p)}
      <span title="Hozzászólások">💬 ${fmtN(p.comments_count)}</span>
      <span title="Megosztások">↗ ${fmtN(p.shares)}</span>
      ${p.views ? `<span title="Megtekintések">▶ ${fmtN(p.views)}</span>` : ''}
      <span class="grow"></span>
      <button type="button" data-open="${esc(p.post_key)}">Részletek</button>
    </div>
  </article>`;
}

function addMoreButtons(root) {
  requestAnimationFrame(() => {
    $$('.text.clamp', root).forEach((el) => {
      if (el.dataset.checked) return;
      el.dataset.checked = '1';
      if (el.scrollHeight > el.clientHeight + 4) {
        el.insertAdjacentHTML('afterend', '<button type="button" class="text-more">Tovább</button>');
      }
    });
  });
}

async function search({ append = false } = {}) {
  const mySeq = append ? searchSeq : ++searchSeq;
  if (!append) {
    offset = 0;
    $('#summary').textContent = 'Keresés…';
  }
  loading = true;
  const postsP = api('posts', filterParams({ offset, limit: pageSize() }));
  const facetsP = append ? null : api('facets', filterParams());
  try {
    const res = await postsP;
    if (mySeq !== searchSeq) return;
    total = res.total;
    const html = res.posts.map(postCard).join('');
    const box = $('#posts');
    if (append) box.insertAdjacentHTML('beforeend', html);
    else box.innerHTML = html || `<div class="empty-state">Nincs a szűrőknek megfelelő poszt.${META.totals.posts ? '' : '<br>Az archívum még üres: a <code>fbarchive run</code> vagy <code>daemon</code> tölti fel.'}</div>`;
    offset += res.posts.length;
    if (!append) renderSummary(res);
    addMoreButtons(box);
    renderMore();
  } catch (e) {
    if (mySeq === searchSeq) $('#summary').innerHTML = `<span class="err">Hiba: ${esc(e.message)}</span>`;
  } finally {
    if (mySeq === searchSeq) loading = false;
  }
  if (facetsP) {
    try {
      const f = await facetsP;
      if (mySeq === searchSeq) renderFacets(f);
    } catch (e) {
      if (mySeq === searchSeq) $('#facets').innerHTML = '';
    }
  }
}

const SORT_HU = { relevance: 'relevancia', new: 'legújabb elöl', old: 'legrégebbi elöl', reactions: 'reakciók', comments: 'hozzászólások', shares: 'megosztások', views: 'megtekintések' };
function renderSummary(res, sums) {
  let s = `<strong>${fmtN(res.total)} találat</strong>`;
  if (sums) s += ` · 👍 ${fmtN(sums.reactions)} · 💬 ${fmtN(sums.comments)} · ↗ ${fmtN(sums.shares)}`;
  s += ` · <span title="Rendezés">${SORT_HU[res.sort] || ''}</span>`;
  $('#summary').innerHTML = s;
  $('#summary').dataset.sort = res.sort;
}

function renderMore() {
  const more = $('#more');
  if (offset < total) more.innerHTML = `<button type="button" id="load-more">További posztok (${fmtN(total - offset)})</button>`;
  else more.innerHTML = total > pageSize() ? 'Nincs több.' : '';
}

// --- facets: timeline, parties, most active reps ---------------------------------------

const DAY = 86400000;
const utc = (s) => new Date(s + 'T00:00:00Z');
const iso = (d) => d.toISOString().slice(0, 10);

function bucketize(days) {
  if (!days.length) return { unit: 'day', list: [] };
  const start = utc(state.from && state.from < days[0].day ? state.from : days[0].day);
  const endDay = days[days.length - 1].day;
  const end = utc(state.to && state.to > endDay ? state.to : endDay);
  const span = (end - start) / DAY + 1;
  const unit = span <= 92 ? 'day' : span <= 900 ? 'week' : 'month';
  const keyOf = (d) => {
    if (unit === 'day') return iso(d);
    if (unit === 'week') return iso(new Date(d - ((d.getUTCDay() + 6) % 7) * DAY));
    return iso(new Date(Date.UTC(d.getUTCFullYear(), d.getUTCMonth(), 1)));
  };
  const next = (d) => (unit === 'day' ? new Date(+d + DAY) : unit === 'week' ? new Date(+d + 7 * DAY)
    : new Date(Date.UTC(d.getUTCFullYear(), d.getUTCMonth() + 1, 1)));
  const counts = new Map();
  days.forEach(({ day, n }) => { const k = keyOf(utc(day)); counts.set(k, (counts.get(k) || 0) + n); });
  const list = [];
  for (let d = utc(keyOf(start)); d <= end && list.length < 2000; d = next(d)) {
    const to = new Date(+next(d) - DAY);
    list.push({ from: iso(d), to: iso(to), n: counts.get(iso(d)) || 0 });
  }
  return { unit, list };
}

function bucketLabel(b, unit) {
  if (unit === 'day') return DF_UTC.format(utc(b.from));
  if (unit === 'week') return `${DF_UTC.format(utc(b.from))} – ${DF_UTC.format(utc(b.to))}`;
  return MF_UTC.format(utc(b.from));
}

function renderFacets(f) {
  renderSummary({ total: f.totals.posts, sort: $('#summary').dataset.sort }, f.totals);
  if (!f.totals.posts) { $('#facets').innerHTML = ''; return; }
  const { unit, list } = bucketize(f.days);
  const max = Math.max(1, ...list.map((b) => b.n));
  const W = 1000;
  const H = 90;
  const bw = W / Math.max(1, list.length);
  const gap = bw > 4 ? 1.5 : 0;
  const bars = list.map((b, i) => {
    const h = b.n ? Math.max(2, (b.n / max) * (H - 4)) : 0;
    return `<rect class="bar" x="${(i * bw).toFixed(2)}" y="${(H - h).toFixed(2)}" width="${Math.max(0.5, bw - gap).toFixed(2)}" height="${h.toFixed(2)}" data-from="${b.from}" data-to="${b.to}"><title>${esc(bucketLabel(b, unit))}: ${fmtN(b.n)} poszt</title></rect>`;
  }).join('');
  const unitHu = { day: 'napi', week: 'heti', month: 'havi' }[unit];
  const partySum = f.parties.reduce((a, p) => a + p.n, 0) || 1;
  const partyBar = f.parties.map((p) => `<span data-party="${esc(p.party)}" style="width:${(100 * p.n / partySum).toFixed(2)}%;background:${color(p.party)}" title="${esc(p.party)}: ${fmtN(p.n)}"></span>`).join('');
  const legend = f.parties.map((p) => `<button type="button" data-party="${esc(p.party)}"><span class="dot" style="background:${color(p.party)}"></span>${esc(p.party)} ${fmtN(p.n)}</button>`).join('');
  const top = f.reps.slice(0, 10).map((r) => {
    const rep = reps.get(r.rep_id);
    return rep ? `<button type="button" data-rep="${esc(r.rep_id)}"><span class="dot" style="background:${color(rep.party)}"></span><b>${esc(rep.name)}</b> ${fmtN(r.n)}</button>` : '';
  }).join('');
  $('#facets').innerHTML = `
    <div class="chart">
      <svg viewBox="0 0 ${W} ${H}" preserveAspectRatio="none" role="img" aria-label="Posztok száma időben (${unitHu})">${bars}</svg>
      <div class="chart-axis"><span>${list.length ? esc(bucketLabel(list[0], unit)) : ''}</span><span>${unitHu} bontás · csúcs: ${fmtN(max)} · kattints egy oszlopra a szűréshez</span><span>${list.length ? esc(bucketLabel(list[list.length - 1], unit)) : ''}</span></div>
    </div>
    ${f.parties.length > 1 || state.party.length ? `<div class="partybar">${partyBar}</div><div class="legend">${legend}</div>` : ''}
    ${top ? `<div class="toprep"><span class="lbl">Legtöbb poszt:</span>${top}</div>` : ''}`;
}

// --- detail dialog ---------------------------------------------------------------------

function diffWords(a, b) {
  const A = (a || '').split(/(\s+)/);
  const B = (b || '').split(/(\s+)/);
  const n = A.length;
  const m = B.length;
  if (n * m > 2e6) return null;
  const dp = Array.from({ length: n + 1 }, () => new Uint32Array(m + 1));
  for (let i = n - 1; i >= 0; i--) {
    for (let j = m - 1; j >= 0; j--) dp[i][j] = A[i] === B[j] ? dp[i + 1][j + 1] + 1 : Math.max(dp[i + 1][j], dp[i][j + 1]);
  }
  let i = 0;
  let j = 0;
  let out = '';
  while (i < n && j < m) {
    if (A[i] === B[j]) { out += esc(A[i]); i++; j++; } else if (dp[i + 1][j] >= dp[i][j + 1]) { out += `<del class="diff">${esc(A[i])}</del>`; i++; } else { out += `<ins class="diff">${esc(B[j])}</ins>`; j++; }
  }
  while (i < n) out += `<del class="diff">${esc(A[i++])}</del>`;
  while (j < m) out += `<ins class="diff">${esc(B[j++])}</ins>`;
  return out;
}

function sparkline(points) {
  const pts = points.filter((p) => p.y !== null && p.y !== undefined);
  if (pts.length < 2) return '';
  const xs = pts.map((p) => p.x);
  const ys = pts.map((p) => p.y);
  const [x0, x1] = [Math.min(...xs), Math.max(...xs)];
  const [y0, y1] = [Math.min(...ys), Math.max(...ys)];
  const sx = (x) => (x1 === x0 ? 0 : ((x - x0) / (x1 - x0)) * 296 + 2);
  const sy = (y) => (y1 === y0 ? 24 : 46 - ((y - y0) / (y1 - y0)) * 44);
  const d = pts.map((p, i) => `${i ? 'L' : 'M'}${sx(p.x).toFixed(1)},${sy(p.y).toFixed(1)}`).join('');
  return `<svg class="spark" viewBox="0 0 300 48" preserveAspectRatio="none" role="img" aria-label="Reakciók száma időben"><path d="${d}"/></svg>`;
}

function commentsBlock(comments) {
  if (!comments.length) return '<p class="hint">Nincs mentett hozzászólás.</p>';
  const byKey = new Map(comments.map((c) => [c.comment_key, c]));
  const children = new Map();
  const roots = [];
  comments.forEach((c) => {
    if (c.parent_key && byKey.has(c.parent_key)) {
      if (!children.has(c.parent_key)) children.set(c.parent_key, []);
      children.get(c.parent_key).push(c);
    } else roots.push(c);
  });
  const sortTs = (a, b) => (a.created_ts || 0) - (b.created_ts || 0);
  const one = (c, reply) => {
    const hist = c.text_history && c.text_history.length
      ? `<details><summary class="hint">szerkesztve · korábbi szöveg</summary>${c.text_history.map((t) => `<div class="text">${rich(typeof t === 'string' ? t : t.text)}</div>`).join('')}</details>` : '';
    return `<div class="comment${reply ? ' reply' : ''}${c.is_page_author ? ' page' : ''}">
      <div class="ch"><b>${esc(c.author_name || (c.is_page_author ? 'Az oldal' : 'Hozzászóló'))}</b> · ${esc(KEEP_HU[c.keep_reason] || c.keep_reason || '')}${c.created_ts ? ' · ' + fmtTs(c.created_ts) : ''}${c.reactions ? ' · 👍 ' + fmtN(c.reactions) : ''}${c.url ? ` · <a href="${esc(c.url)}" target="_blank" rel="noopener noreferrer">FB</a>` : ''}</div>
      <div class="text">${rich(c.text) || '<span class="hint">(kép vagy matrica)</span>'}</div>${hist}
    </div>`;
  };
  const shown = new Set();
  const walk = (c, depth) => {
    if (shown.has(c.comment_key)) return '';
    shown.add(c.comment_key);
    return one(c, depth > 0) + (children.get(c.comment_key) || []).sort(sortTs).map((x) => walk(x, depth + 1)).join('');
  };
  roots.sort((a, b) => (b.is_page_author - a.is_page_author) || sortTs(a, b));
  // roots first; anything left (a parent cycle in old data) is still listed
  return roots.map((c) => walk(c, 0)).join('') + comments.map((c) => walk(c, 0)).join('');
}

function renderDetail(p) {
  const pg = META.pages[p.page_url] || {};
  const versions = p.versions || [];
  const versionsHtml = versions.length > 1 ? versions.map((v, i) => {
    const diff = i ? diffWords(versions[i - 1].text, v.text) : null;
    return `<div class="version"><div class="vh">${i ? `${v.version}. verzió` : 'Eredeti'} · először látva: ${fmtIso(v.seen_at)}${v.media ? ` · ${v.media} média` : ''}${v.links.length ? ` · ${v.links.length} link` : ''}</div>
      <div class="text">${diff ?? rich(v.text) ?? ''}</div></div>`;
  }).join('') : '';
  const sh = p.stats_history || [];
  const statsHtml = sh.length ? `${sparkline(sh.map((s) => ({ x: Date.parse(s.fetched_at), y: s.reactions })))}
    <table class="stats-table"><thead><tr><th>Időpont</th><th class="num">Reakció</th><th class="num">Hozzászólás</th><th class="num">Megosztás</th><th class="num">Megtekintés</th></tr></thead>
    <tbody>${sh.map((s) => `<tr><td>${fmtIso(s.fetched_at)}</td><td class="num">${fmtN(s.reactions)}</td><td class="num">${fmtN(s.comments)}</td><td class="num">${fmtN(s.shares)}</td><td class="num">${fmtN(s.views)}</td></tr>`).join('')}</tbody></table>` : '';
  const names = (xs) => (xs || []).map((x) => (x.url ? `<a href="${esc(x.url)}" target="_blank" rel="noopener noreferrer">${esc(x.name || x.id)}</a>` : esc(x.name || x.id))).join(', ');
  const rows = [
    ['Facebook-azonosító', esc(p.post_id || '–')],
    ['Archívum-kulcs', esc(p.post_key)],
    ['Eredeti', p.url ? `<a href="${esc(p.url)}" target="_blank" rel="noopener noreferrer">${esc(p.url)}</a>` : '–'],
    ['Közzétéve', fmtTs(p.created_ts)],
    ['Először mentve', fmtIso(p.first_seen_at)],
    ['Utoljára látva', fmtIso(p.last_seen_at)],
    ['Utoljára ellenőrizve', fmtIso(p.verified_at)],
    p.unavailable_at ? ['Nem elérhető', fmtIso(p.unavailable_at)] : null,
    ['Szerző(k)', names(p.actors) || esc(p.author_name || '–')],
    p.privacy ? ['Láthatóság', esc(p.privacy)] : null,
    p.tagged && p.tagged.length ? ['Megjelölve', names(p.tagged)] : null,
    p.mentions && p.mentions.length ? ['Említések', names(p.mentions)] : null,
    p.hashtags && p.hashtags.length ? ['Hashtagek', p.hashtags.map((h) => '#' + esc(h)).join(' ')] : null,
    p.links && p.links.length ? ['Linkek', p.links.map((u) => `<a href="${esc(u)}" target="_blank" rel="noopener noreferrer">${esc(u)}</a>`).join('<br>')] : null,
    p.media_count ? ['Média összesen', fmtN(p.media_count)] : null,
  ].filter(Boolean);
  return `<div class="dlg-head">
      ${avatar(p.page_url)}
      <div class="who">
        <div class="page">${esc(pg.name || p.author_name || '')}</div>
        <div class="reps">${postReps(p)}</div>
        <div class="hint">${p.url ? `<a href="${esc(p.url)}" target="_blank" rel="noopener noreferrer">${fmtTs(p.created_ts)} · Facebookon ↗</a>` : fmtTs(p.created_ts)}</div>
      </div>
      <button type="button" class="close" data-close aria-label="Bezárás">×</button>
    </div>
    <div class="dlg-body">
      ${badges(p)}
      ${p.title ? `<div class="title">${esc(p.title)}</div>` : ''}
      ${p.text ? `<div class="text">${rich(p.text)}</div>` : '<p class="hint">(nincs szöveg)</p>'}
      ${mediaGrid(p, 24)}
      ${linkCards(p)}
      ${sharedBlock(p, false)}
      <div class="post-foot">${reactionSummary(p)}<span>💬 ${fmtN(p.comments_count)}</span><span>↗ ${fmtN(p.shares)}</span>${p.views ? `<span>▶ ${fmtN(p.views)}</span>` : ''}</div>
      <h4>Mentett hozzászólások (${(p.comments || []).length} / ${fmtN(p.comments_count)})</h4>
      ${commentsBlock(p.comments || [])}
      ${versionsHtml ? `<h4>Verziók (${versions.length})</h4>${versionsHtml}` : ''}
      ${statsHtml ? `<h4>Elérés alakulása</h4>${statsHtml}` : ''}
      <h4>Adatok</h4>
      <table class="meta-table"><tbody>${rows.map(([k, v]) => `<tr><th>${k}</th><td>${v}</td></tr>`).join('')}</tbody></table>
    </div>`;
}

async function openDetail(key) {
  openPost = key;
  writeURL();
  const dlg = $('#detail');
  dlg.innerHTML = '<div class="dlg-body"><p>Betöltés…</p></div>';
  if (!dlg.open) dlg.showModal();
  try {
    const p = await api('post', new URLSearchParams({ key }));
    if (openPost !== key) return;
    dlg.innerHTML = renderDetail(p);
    dlg.scrollTop = 0;
  } catch (e) {
    dlg.innerHTML = `<div class="dlg-head"><span>Hiba</span><button type="button" class="close" data-close aria-label="Bezárás">×</button></div><div class="dlg-body"><p>${esc(e.message)}</p></div>`;
  }
}

// --- pages view ----------------------------------------------------------------------

function pageStatus(p) {
  if (!p.active) return '<span class="st">kivezetve</span>';
  if (!p.last_crawled_at) return '<span class="st">még nem mentve</span>';
  if (p.status === 'ok') return '<span class="st ok">rendben</span>';
  return `<span class="st bad">${esc(p.status || 'hiba')}</span>${p.last_error ? `<span class="err-line">${esc(p.last_error.slice(0, 240))}</span>` : ''}`;
}

function pageRow(p) {
  const rs = p.reps.map((id) => reps.get(id)).filter(Boolean);
  const growth = p.followers && p.followers_first && p.followers !== p.followers_first ? `<span class="growth"> ${p.followers > p.followers_first ? '+' : ''}${fmtN(p.followers - p.followers_first)}</span>` : '';
  return `<tr class="${p.active ? '' : 'inactive'}">
    <td>${rs.map((r) => `${esc(r.name)}${r.resigned ? ' <span class="hint">(megszűnt)</span>' : ''}`).join('<br>') || '–'}</td>
    <td>${[...new Set(rs.map((r) => r.party).filter(Boolean))].map((x) => `<span class="dot" style="background:${color(x)}"></span> ${esc(x)}`).join('<br>')}</td>
    <td><div class="pname">${p.posts ? `<button type="button" class="linkish" data-page="${esc(p.page_url)}" title="Az oldal posztjai">${esc(p.name || shortUrl(p.page_url))}</button>` : esc(p.name || '')}
      <small><a href="${esc(p.page_url)}" target="_blank" rel="noopener noreferrer">${esc(shortUrl(p.page_url))}</a>${p.category ? ' · ' + esc(p.category) : ''}</small></div></td>
    <td class="num">${fmtN(p.followers)}${growth}</td>
    <td class="num">${fmtN(p.posts)}</td>
    <td>${p.newest_ts ? fmtTs(p.newest_ts) : '–'}</td>
    <td>${fmtIso(p.last_crawled_at)}</td>
    <td>${pageStatus(p)}</td>
  </tr>`;
}

function sortValue(p, key) {
  const rs = p.reps.map((id) => reps.get(id)).filter(Boolean);
  if (key === 'rep') return norm(rs.map((r) => r.name).join(', ') || '~');
  if (key === 'party') return norm(rs.map((r) => r.party).join(', ') || '~');
  if (key === 'name') return norm(p.name || p.page_url);
  if (key === 'status') return p.active ? (p.last_crawled_at ? (p.status === 'ok' ? 2 : 0) : 1) : 3;
  return p[key] ?? -Infinity;
}

function renderPages() {
  if (!pagesData) return;
  const filt = norm($('#pages-filter').value.trim());
  const rows = pagesData.filter((p) => !filt || norm([p.name, p.page_url, ...p.reps.map((id) => (reps.get(id) || {}).name)].join(' ')).includes(filt));
  const { key, dir } = pagesSort;
  rows.sort((a, b) => {
    const x = sortValue(a, key);
    const y = sortValue(b, key);
    return (x < y ? -1 : x > y ? 1 : 0) * dir;
  });
  $('#pages-table tbody').innerHTML = rows.map(pageRow).join('');
  const crawled = pagesData.filter((p) => p.last_crawled_at).length;
  const failing = pagesData.filter((p) => p.active && p.last_crawled_at && p.status !== 'ok').length;
  $('#pages-count').textContent = `${rows.length} oldal · ${crawled} mentve · ${failing} hibás`;
  $$('#pages-table th').forEach((th) => {
    th.setAttribute('aria-sort', th.dataset.sort === key ? (dir > 0 ? 'ascending' : 'descending') : 'none');
  });
}

async function loadPages() {
  $('#pages-table tbody').innerHTML = '<tr><td colspan="8">Betöltés…</td></tr>';
  try {
    pagesData = await api('pages');
    renderPages();
  } catch (e) {
    $('#pages-table tbody').innerHTML = `<tr><td colspan="8">Hiba: ${esc(e.message)}</td></tr>`;
  }
}

function showView(v) {
  view = v;
  $('#view-posts').hidden = v !== 'posts';
  $('#view-pages').hidden = v !== 'pages';
  $$('.tab').forEach((t) => { if (t.dataset.view === v) t.setAttribute('aria-current', 'page'); else t.removeAttribute('aria-current'); });
  writeURL();
  if (v === 'pages') loadPages();
}

// --- events -----------------------------------------------------------------------------

let qTimer = null;
function wire() {
  const form = $('#filter-form');
  form.addEventListener('submit', (e) => e.preventDefault());
  $('#q').addEventListener('input', () => {
    clearTimeout(qTimer);
    qTimer = setTimeout(() => { state.q = $('#q').value.trim(); changed(); }, 300);
  });
  form.addEventListener('change', (e) => {
    const el = e.target;
    if (el.name === 'has' || el.name === 'flag') {
      state[el.name] = $$(`input[name=${el.name}]:checked`, form).map((x) => x.value);
    } else if (el.name === 'in') {
      const on = $$('input[name=in]:checked', form).map((x) => x.value);
      if (!on.length) { el.checked = true; return; }          // somewhere to search is needed
      state.in = on.length === 2 ? [] : on;
    } else if (el.name === 'exact') {
      state.exact = el.checked ? '1' : '';
    } else if (el.name === 'author') {
      state.author = el.value;
    } else if (el.name === 'from' || el.name === 'to') {
      state[el.name] = el.value;
    } else if (el.id === 'party') {
      state.party = el.value ? [el.value] : [];
      // MPs picked from other parties would make the filter match nothing
      if (el.value) state.rep = state.rep.filter((id) => (reps.get(id) || {}).party === el.value);
      renderSelected();
    } else if (el.id === 'limit') {
      state.limit = +el.value === DEFAULT_PAGE_SIZE ? '' : el.value;
    } else return;
    changed();
  });
  $('#rep-selected').addEventListener('click', (e) => {
    const r = e.target.closest('[data-unrep]');
    const pg = e.target.closest('[data-unpage]');
    if (r) toggle(state.rep, r.dataset.unrep);
    else if (pg) toggle(state.page, pg.dataset.unpage);
    else return;
    renderSelected();
    changed();
  });
  const repInput = $('#rep-input');
  repInput.addEventListener('focus', () => renderCombo(true));
  repInput.addEventListener('input', () => { comboIndex = repInput.value.trim() ? 0 : -1; renderCombo(true); });
  repInput.addEventListener('blur', () => renderCombo(false));
  repInput.addEventListener('keydown', (e) => {
    const open = !$('#rep-list').hidden;
    if (e.key === 'ArrowDown' || e.key === 'ArrowUp') {
      e.preventDefault();
      if (!open) { renderCombo(true); return; }
      const n = comboItems.length;
      if (!n) return;
      comboIndex = e.key === 'ArrowDown' ? (comboIndex + 1) % n : (comboIndex <= 0 ? n - 1 : comboIndex - 1);
      renderCombo(true);
    } else if (e.key === 'Enter') {
      e.preventDefault();
      if (open && comboItems[comboIndex]) pickRep(comboItems[comboIndex].id);
    } else if (e.key === 'Escape') {
      if (open) { e.preventDefault(); renderCombo(false); }
    } else if (e.key === 'Backspace' && !repInput.value && state.rep.length) {
      state.rep.pop();                                         // like removing the last chip
      renderSelected();
      changed();
    }
  });
  const repList = $('#rep-list');
  repList.addEventListener('mousedown', (e) => e.preventDefault());   // keep focus in the box
  repList.addEventListener('click', (e) => {
    const item = e.target.closest('[data-id]');
    if (item) pickRep(item.dataset.id);
  });
  $('#reset').addEventListener('click', () => {
    Object.assign(state, structuredClone(EMPTY));
    $('#rep-input').value = '';
    setForm();
    changed();
  });
  $('#sort').addEventListener('change', (e) => { state.sort = e.target.value; changed(); });
  $('#filters-toggle').addEventListener('click', () => {
    const open = $('#filter-form').classList.toggle('open');
    $('#filters-toggle').setAttribute('aria-expanded', String(open));
  });
  document.addEventListener('click', (e) => {
    const tips = $('#tips');
    if (tips.open && !tips.contains(e.target)) tips.open = false;
  });
  $$('.tab').forEach((t) => t.addEventListener('click', () => showView(t.dataset.view)));
  $('#brand').addEventListener('click', (e) => { e.preventDefault(); showView('posts'); });

  $('#facets').addEventListener('click', (e) => {
    const bar = e.target.closest('.bar');
    const party = e.target.closest('[data-party]');
    const rep = e.target.closest('[data-rep]');
    if (bar) { state.from = bar.dataset.from; state.to = bar.dataset.to; } else if (party) { state.party = state.party[0] === party.dataset.party ? [] : [party.dataset.party]; } else if (rep) { toggle(state.rep, rep.dataset.rep); } else return;
    setForm();
    changed();
  });

  const onPostClick = (e) => {
    const open = e.target.closest('[data-open]');
    const rep = e.target.closest('[data-rep]');
    const more = e.target.closest('.text-more');
    if (open) openDetail(open.dataset.open);
    else if (rep) {
      if (!state.rep.includes(rep.dataset.rep)) state.rep.push(rep.dataset.rep);
      if ($('#detail').open) $('#detail').close();
      setForm();
      changed();
    } else if (more) {
      const text = more.previousElementSibling;
      const clamped = text.classList.toggle('clamp');
      more.textContent = clamped ? 'Tovább' : 'Kevesebb';
    }
  };
  $('#posts').addEventListener('click', onPostClick);
  $('#more').addEventListener('click', (e) => { if (e.target.id === 'load-more' && !loading) search({ append: true }); });
  new IntersectionObserver((entries) => {
    if (entries.some((x) => x.isIntersecting) && !loading && offset < total && view === 'posts') search({ append: true });
  }, { rootMargin: '600px' }).observe($('#more'));

  const dlg = $('#detail');
  dlg.addEventListener('click', (e) => {
    if (e.target === dlg || e.target.closest('[data-close]')) dlg.close();
    else onPostClick(e);
  });
  dlg.addEventListener('close', () => { openPost = null; writeURL(); });

  $('#pages-filter').addEventListener('input', renderPages);
  $('#pages-table thead').addEventListener('click', (e) => {
    const th = e.target.closest('th[data-sort]');
    if (!th) return;
    const key = th.dataset.sort;
    pagesSort = { key, dir: pagesSort.key === key ? -pagesSort.dir : (['followers', 'posts', 'newest_ts', 'last_crawled_at'].includes(key) ? -1 : 1) };
    renderPages();
  });
  $('#pages-table tbody').addEventListener('click', (e) => {
    const b = e.target.closest('[data-page]');
    if (!b) return;
    Object.assign(state, { rep: [], party: [], page: [b.dataset.page] });
    setForm();
    showView('posts');
    changed();
  });
}

async function main() {
  readURL();
  wire();
  try {
    await loadMeta();
  } catch (e) {
    $('#summary').innerHTML = `<span class="err">Az archívum nem olvasható: ${esc(e.message)}</span>`;
    return;
  }
  renderPartySelect();
  setForm();
  showView(view);
  search();
  if (openPost) openDetail(openPost);
  setInterval(async () => {
    try { await loadMeta(); } catch { /* keep the old numbers */ }
  }, 60000);
}

main();
