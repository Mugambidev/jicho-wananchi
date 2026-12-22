// Jicho la Wananchi — dashboard client.
// Every piece of server data is escaped before it reaches innerHTML: scraped
// government pages are untrusted input.
'use strict';

const $ = (id) => document.getElementById(id);

const esc = (value) => String(value ?? '').replace(/[&<>"']/g, (c) => ({
  '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;',
}[c]));

// Only http(s) links may be rendered; anything else (javascript:, data:) is dropped.
const safeUrl = (url) => {
  try {
    const u = new URL(url, window.location.origin);
    return (u.protocol === 'https:' || u.protocol === 'http:') ? u.href : null;
  } catch { return null; }
};

const fmtDate = (d) => {
  if (!d) return '';
  const date = new Date(d.length === 10 ? `${d}T00:00:00` : d);
  return Number.isNaN(date.getTime()) ? ''
    : date.toLocaleDateString('en-KE', { day: 'numeric', month: 'short', year: 'numeric' });
};

const num = (n) => (typeof n === 'number' ? n.toLocaleString('en-KE') : '—');

async function getJSON(url) {
  const r = await fetch(url, { headers: { Accept: 'application/json' } });
  if (!r.ok) throw new Error(`HTTP ${r.status}`);
  return r.json();
}

const STATUS = {
  'passed': ['badge-passed', 'Passed'],
  'third-reading': ['badge-third', '3rd Reading'],
  'second-reading': ['badge-second', '2nd Reading'],
  'first-reading': ['badge-first', '1st Reading'],
  'committee': ['badge-committee', 'In Committee'],
  'withdrawn': ['badge-withdrawn', 'Withdrawn'],
  'published': ['badge-published', 'Published'],
};
const statusBadge = (s) => {
  const [cls, label] = STATUS[s] || ['badge-first', s];
  return `<span class="badge ${cls}">${esc(label)}</span>`;
};
const curatedBadge = (item) => item.origin === 'curated'
  ? '<span class="badge badge-curated" title="Hand-curated entry, not yet matched to a live source">Curated</span>'
  : '';
const sourceLink = (item) => {
  const url = safeUrl(item.source_url);
  return url ? `<a class="source-link" href="${esc(url)}" target="_blank" rel="noopener noreferrer">Source ↗</a>` : '';
};
const docLink = (item) => {
  const url = safeUrl(item.document_url);
  return url && url !== item.source_url
    ? `<a class="source-link" href="${esc(url)}" target="_blank" rel="noopener noreferrer">Bill PDF ↗</a>` : '';
};
// Cut long text at a word boundary and mark the cut.
const preview = (text, max) => {
  if (!text || text.length <= max) return text || '';
  const cut = text.slice(0, max);
  return `${cut.slice(0, Math.max(cut.lastIndexOf(' '), max * 0.6)).replace(/[\s,.;:]+$/, '')}…`;
};
const errorBox = (msg) => `<div class="error-msg">${esc(msg)}</div>`;

// ── Stats ──────────────────────────────────────────────────────────────────

async function loadStats() {
  try {
    const d = await getJSON('/api/stats');
    const days = num(d.days_to_election);
    ['days-countdown', 'stat-days', 'sc-days'].forEach((id) => { $(id).textContent = days; });
    if (d.election_date) {
      const label = new Date(`${d.election_date}T00:00:00`).toLocaleDateString('en-KE', { month: 'short', year: 'numeric' });
      $('countdown-sub').textContent = `days remaining to ${label}`;
    }
    const b = d.bills;
    const pending = b.committee + b.first_reading + b.second_reading + (b.third_reading || 0) + (b.published || 0);
    $('stat-bills').textContent = num(b.total);
    $('stat-passed').textContent = num(b.passed);
    $('stat-pending').textContent = num(pending);
    $('stat-bills-sub').textContent = `${b.passed} passed · ${pending} before Parliament`;

    const runs = Object.values(d.last_updated || {}).filter((r) => r.status === 'success').map((r) => r.last_run).filter(Boolean).sort();
    $('overview-updated').textContent = runs.length ? `Updated ${fmtDate(runs[runs.length - 1])}` : 'Awaiting first update';
  } catch (e) {
    console.warn('Stats load failed', e);
    $('stat-bills-sub').textContent = 'Could not load statistics';
  }
}

// ── Bills ──────────────────────────────────────────────────────────────────

const PAGE = 20;
const billState = { status: '', q: '', offset: 0, total: 0, seq: 0 };

function billCard(b) {
  const summary = b.summary_en || (b.raw_text ? preview(b.raw_text, 220)
    : 'A plain-language summary is not available yet. Read the official text using the links below.');
  const facts = (b.key_facts_list || []).slice(0, 4).map((f) => `<div class="key-fact">${esc(f)}</div>`).join('');
  const meta = [
    b.house && `<span class="bill-meta-item">🏛 ${esc(b.house)}</span>`,
    b.sponsor && `<span class="bill-meta-item">📋 ${esc(b.sponsor)}</span>`,
    b.date_tabled && `<span class="bill-meta-item">📅 ${esc(fmtDate(b.date_tabled))}</span>`,
    b.who_affected && `<span class="bill-meta-item">👥 ${esc(b.who_affected)}</span>`,
    b.vote_ayes > 0 && `<span class="bill-meta-item">🗳 Ayes ${num(b.vote_ayes)} · Nays ${num(b.vote_nays)}</span>`,
    docLink(b),
    sourceLink(b),
  ].filter(Boolean).join('');

  return `
    <article class="bill-card" data-status="${esc(b.status)}">
      <div class="bill-top">
        <h3 class="bill-name">${esc(b.title)}</h3>
        <div class="bill-badges">${curatedBadge(b)}${statusBadge(b.status)}</div>
      </div>
      <p class="bill-summary">${esc(summary)}</p>
      ${b.summary_sw ? `<p class="bill-sw" lang="sw">${esc(b.summary_sw)}</p>` : ''}
      ${facts ? `<div class="key-facts">${facts}</div>` : ''}
      <div class="bill-meta-row">${meta}</div>
    </article>`;
}

async function loadOverviewBills() {
  try {
    const d = await getJSON('/api/bills?limit=4');
    $('overview-bills').innerHTML = d.bills.length
      ? d.bills.map(billCard).join('')
      : '<div class="loading">No bills yet — the first data run is in progress.</div>';
  } catch (e) {
    $('overview-bills').innerHTML = errorBox(`Could not load bills (${e.message}).`);
  }
}

async function loadBills({ append = false } = {}) {
  const seq = ++billState.seq;  // ignore out-of-order responses while typing
  if (!append) billState.offset = 0;
  const params = new URLSearchParams({ limit: PAGE, offset: billState.offset });
  if (billState.status) params.set('status', billState.status);
  if (billState.q) params.set('q', billState.q);
  try {
    const d = await getJSON(`/api/bills?${params}`);
    if (seq !== billState.seq) return;
    billState.total = d.total;
    billState.offset += d.bills.length;
    const html = d.bills.map(billCard).join('');
    if (append) $('bills-list').insertAdjacentHTML('beforeend', html);
    else $('bills-list').innerHTML = html || '<div class="loading">No bills match your search.</div>';
    $('bills-count').textContent = `${num(d.total)} bill${d.total === 1 ? '' : 's'}`;
    $('bills-more').hidden = billState.offset >= billState.total;
  } catch (e) {
    if (seq === billState.seq) $('bills-list').innerHTML = errorBox(`Could not load bills (${e.message}).`);
  }
}

function initBillControls() {
  let timer;
  $('bill-search').addEventListener('input', (ev) => {
    clearTimeout(timer);
    timer = setTimeout(() => { billState.q = ev.target.value.trim(); loadBills(); }, 250);
  });
  $('bill-filters').addEventListener('click', (ev) => {
    const chip = ev.target.closest('.filter-chip');
    if (!chip) return;
    document.querySelectorAll('#bill-filters .filter-chip').forEach((c) => c.classList.toggle('active', c === chip));
    billState.status = chip.dataset.status;
    loadBills();
  });
  $('bills-more').addEventListener('click', () => loadBills({ append: true }));
}

// ── Projections ────────────────────────────────────────────────────────────

async function loadProjection(year) {
  document.querySelectorAll('.horizon-card').forEach((c) => c.classList.toggle('active', c.dataset.horizon === year));
  $('proj-table').innerHTML = '<div class="loading padded">Loading…</div>';
  try {
    const d = await getJSON(`/api/projections/${encodeURIComponent(year)}`);
    const rows = (d.rows || []).map((row) => `
      <div class="proj-row">
        <div class="proj-sector">${esc(row.sector)}</div>
        <div class="proj-content">${(row.items || []).map((i) => `<div class="proj-item">${esc(i)}</div>`).join('')}</div>
      </div>`).join('');
    $('proj-table').innerHTML = `
      <div class="proj-header">
        <div class="proj-title">${esc(d.label || year)}</div>
        <div class="proj-horizon-label">${esc(year)}</div>
      </div>${rows}`;
  } catch {
    $('proj-table').innerHTML = '<div class="error-msg inset">Could not load projections.</div>';
  }
}

// ── Gazette & executive ────────────────────────────────────────────────────

async function loadGazette() {
  try {
    const [g, e] = await Promise.all([getJSON('/api/gazette?limit=50'), getJSON('/api/executive?limit=50')]);
    const items = [
      ...(g.notices || []).map((n) => ({ ...n, _date: n.date_published })),
      ...(e.actions || []).map((a) => ({ ...a, _date: a.date_issued })),
    ].sort((a, b) => (b._date || '').localeCompare(a._date || ''));

    if (!items.length) { $('gazette-list').innerHTML = '<div class="loading">No notices found.</div>'; return; }
    $('gazette-list').innerHTML = items.map((item) => {
      const summary = item.summary_en || (item.raw_text ? preview(item.raw_text, 300) : '');
      return `
        <article class="gazette-item">
          <div class="gazette-date">${esc(fmtDate(item._date)) || 'Date n/a'}</div>
          <div>
            <h3 class="gazette-title">${esc(item.title)} ${curatedBadge(item)}</h3>
            ${summary ? `<p class="gazette-body">${esc(summary)}</p>` : ''}
            ${item.summary_sw ? `<div class="gazette-sw" lang="sw">${esc(item.summary_sw)}</div>` : ''}
            <div class="bill-meta-row">${sourceLink(item)}</div>
          </div>
        </article>`;
    }).join('');
  } catch (e) {
    $('gazette-list').innerHTML = errorBox(`Could not load gazette (${e.message}).`);
  }
}

// ── Scorecard ──────────────────────────────────────────────────────────────

const statRow = (label, value) =>
  `<div class="tracker-stat-row"><span class="tracker-stat-label">${esc(label)}</span><span class="tracker-stat-val">${esc(value)}</span></div>`;

async function loadScorecard() {
  try {
    const d = await getJSON('/api/scorecard');
    // Show everyone with tracked activity, plus current office holders with a note.
    const leaders = (d.leaders || []).filter((l) => !/impeached/i.test(l.role || ''));
    $('scorecard-grid').innerHTML = leaders.map((l) => {
      let stats = '';
      if (l.manifesto_pledges_tracked != null) {
        stats = [
          statRow('Manifesto pledges tracked', l.manifesto_pledges_tracked),
          statRow('Fully implemented', l.pledges_implemented),
          statRow('In progress', l.pledges_in_progress),
          statRow('Not started / reversed', l.pledges_not_started_or_reversed),
          statRow('Executive orders signed', l.executive_orders_signed),
          statRow('Bills assented to', l.bills_assented),
        ].join('');
      } else if (l.attendance_pct != null) {
        stats = [
          statRow('Attendance rate', `${l.attendance_pct}%`),
          statRow('Bills sponsored', l.bills_sponsored),
          statRow('Motions moved', l.motions_moved),
          statRow('Questions asked', l.questions_asked),
          statRow('Division votes', `${l.votes_participated}/${l.votes_total}`),
        ].join('');
      }
      return `
        <article class="tracker-card">
          <div class="tracker-person">
            <div class="tracker-avatar" aria-hidden="true">${esc(l.avatar_initials)}</div>
            <div>
              <h3 class="tracker-name">${esc(l.name)}</h3>
              <div class="tracker-role">${esc(l.role)}${l.party ? ` · ${esc(l.party)}` : ''}</div>
            </div>
          </div>
          <div class="tracker-stats">${stats}</div>
          ${l.note ? `<p class="tracker-note">${esc(l.note)}</p>` : ''}
          ${l.source ? `<p class="tracker-note">Source: ${esc(l.source)}</p>` : ''}
        </article>`;
    }).join('');
    if (d.methodology) {
      $('scorecard-method-text').textContent = d.methodology;
      $('scorecard-methodology').hidden = false;
    }
  } catch {
    $('scorecard-grid').innerHTML = errorBox('Could not load scorecard.');
  }
}

// ── Tabs ───────────────────────────────────────────────────────────────────

const loaders = {
  bills: () => loadBills(),
  projections: () => loadProjection('2027'),
  gazette: loadGazette,
  scorecard: loadScorecard,
};
const loaded = new Set(['overview']);

function showTab(name, { push = true } = {}) {
  if (!$(`panel-${name}`)) name = 'overview';
  document.querySelectorAll('.content-panel').forEach((p) => p.classList.toggle('active', p.id === `panel-${name}`));
  document.querySelectorAll('.nav-tab').forEach((t) => {
    const on = t.dataset.tab === name;
    t.classList.toggle('active', on);
    t.setAttribute('aria-selected', String(on));
  });
  if (push) history.replaceState(null, '', name === 'overview' ? '/' : `#${name}`);
  if (!loaded.has(name)) { loaded.add(name); loaders[name]?.(); }
}

// ── Init ───────────────────────────────────────────────────────────────────

document.addEventListener('DOMContentLoaded', () => {
  $('today-date').textContent = new Date().toLocaleDateString('en-KE', { day: 'numeric', month: 'long', year: 'numeric' }).toUpperCase();

  document.querySelector('.nav-tabs').addEventListener('click', (ev) => {
    const tab = ev.target.closest('.nav-tab');
    if (tab) { showTab(tab.dataset.tab); window.scrollTo({ top: 0, behavior: 'smooth' }); }
  });
  $('horizons').addEventListener('click', (ev) => {
    const card = ev.target.closest('.horizon-card');
    if (card) loadProjection(card.dataset.horizon);
  });
  initBillControls();

  loadStats();
  loadOverviewBills();
  const initial = window.location.hash.slice(1);
  if (initial) showTab(initial, { push: false });
});
