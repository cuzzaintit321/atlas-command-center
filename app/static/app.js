const $ = (s) => document.querySelector(s);
const $$ = (s) => [...document.querySelectorAll(s)];
const label = (s) => String(s || '').replaceAll('_', ' ').replace(/\b\w/g, (c) => c.toUpperCase());
const date = (s) => (s ? new Date(s).toLocaleDateString(undefined, { month: 'short', day: 'numeric' }) : '—');
const safeClass = (s) => String(s || '').replace(/[^a-z0-9_-]/gi, '');
const safeColor = (c) => (/^#(?:[0-9a-fA-F]{3}|[0-9a-fA-F]{6})$/.test(String(c || '').trim()) ? String(c).trim() : '#6d7dff');

function el(tagName, props = {}, ...children) {
  const node = document.createElement(tagName);
  for (const [key, val] of Object.entries(props || {})) {
    if (val === undefined || val === null || val === false) continue;
    if (key === 'className') {
      node.className = val;
    } else if (key === 'style' && typeof val === 'object') {
      Object.assign(node.style, val);
    } else if (key === 'dataset' && typeof val === 'object') {
      for (const [dk, dv] of Object.entries(val)) {
        if (dv !== undefined && dv !== null) node.dataset[dk] = String(dv);
      }
    } else if (key.startsWith('on') && typeof val === 'function') {
      node.addEventListener(key.slice(2).toLowerCase(), val);
    } else if (key in node && key !== 'list' && !key.includes('-')) {
      node[key] = val;
    } else {
      node.setAttribute(key, val === true ? '' : String(val));
    }
  }
  const appendChild = (child) => {
    if (child === undefined || child === null || child === false) return;
    if (Array.isArray(child)) {
      child.forEach(appendChild);
    } else if (child instanceof Node) {
      node.appendChild(child);
    } else {
      node.appendChild(document.createTextNode(String(child)));
    }
  };
  appendChild(children);
  return node;
}

const tag = (s) => el('span', { className: `tag ${safeClass(s)}` }, label(s));

const api = async (path, opts = {}) => {
  const key = sessionStorage.getItem('atlas_api_key');
  const r = await fetch('/api/' + path, {
    ...opts,
    headers: {
      'Content-Type': 'application/json',
      ...(key ? { 'x-api-key': key } : {}),
      ...(opts.headers || {}),
    },
  });
  if (!r.ok) {
    let x = {};
    try {
      x = await r.json();
    } catch {
      x = {};
    }
    throw Error(typeof x.detail === 'string' ? x.detail : 'Request failed (' + r.status + ')');
  }
  return r.json();
};

const state = { view: 'overview', data: {}, overview: null, search: '', editing: null, modalTable: null };
let liveSocket = null;
let reconnectTimer = null;

const configs = {
  projects: {
    name: 'Projects',
    subtitle: 'Manage initiatives, roadmaps and delivery outcomes.',
    fields: [
      ['name', 'Project name', 'text', true],
      ['description', 'Description', 'textarea'],
      ['status', 'Status', 'select', ['active', 'paused', 'completed', 'archived']],
      ['color', 'Accent color', 'color'],
    ],
  },
  tasks: {
    name: 'Task Board',
    subtitle: 'Move work from idea to done. Drag cards to change status.',
    fields: [
      ['title', 'Task title', 'text', true],
      ['description', 'Description', 'textarea'],
      ['project_id', 'Project', 'project'],
      ['status', 'Status', 'select', ['backlog', 'todo', 'in_progress', 'review', 'done']],
      ['priority', 'Priority', 'select', ['low', 'medium', 'high', 'critical']],
      ['assignee', 'Assignee', 'text'],
      ['due_date', 'Due date', 'date'],
    ],
  },
  incidents: {
    name: 'Incident Center',
    subtitle: 'Capture outages, track severity and resolve problems.',
    fields: [
      ['title', 'Incident title', 'text', true],
      ['description', 'Description', 'textarea'],
      ['severity', 'Severity', 'select', ['low', 'medium', 'high', 'critical']],
      ['status', 'Status', 'select', ['open', 'investigating', 'mitigated', 'resolved']],
      ['service', 'Affected service', 'text'],
      ['resolution', 'Resolution', 'textarea'],
    ],
  },
  assets: {
    name: 'Infrastructure',
    subtitle: 'Your single source of truth for systems and services.',
    fields: [
      ['name', 'Asset name', 'text', true],
      ['kind', 'Asset type', 'select', ['server', 'workstation', 'service', 'database', 'network', 'container', 'other']],
      ['host', 'Hostname / endpoint', 'text'],
      ['environment', 'Environment', 'select', ['production', 'development', 'staging', 'testing']],
      ['status', 'Health', 'select', ['healthy', 'warning', 'critical', 'offline']],
      ['notes', 'Notes', 'textarea'],
    ],
  },
  automations: {
    name: 'Automation Engine',
    subtitle: 'Event-driven workflow rules that execute on record changes.',
    fields: [
      ['name', 'Rule name', 'text', true],
      ['trigger_event', 'When this happens', 'select', ['tasks.created', 'tasks.updated', 'incidents.created', 'incidents.updated', 'assets.created', 'assets.updated']],
      ['condition_field', 'Only if field (optional)', 'text'],
      ['condition_value', 'Equals value', 'text'],
      ['action', 'Action', 'select', ['log', 'set_priority', 'set_status']],
      ['action_value', 'Action value', 'text'],
      ['enabled', 'Enabled', 'select', ['1', '0']],
    ],
  },
};

function setConnectionStatus(live, text = 'OFFLINE') {
  const conn = $('#connection');
  if (!conn) return;
  if (live) {
    conn.replaceChildren(el('span', { className: 'pulse-dot', 'aria-hidden': 'true' }), ' LIVE');
  } else {
    conn.textContent = text;
  }
}

function toast(msg) {
  const t = $('#toast');
  t.textContent = msg;
  t.classList.add('show');
  clearTimeout(toast.timer);
  toast.timer = setTimeout(() => t.classList.remove('show'), 2900);
}

function header(title, kicker, sub) {
  return el(
    'div',
    { className: 'hero' },
    el(
      'div',
      {},
      el('div', { className: 'eyebrow' }, kicker),
      el('h1', { className: 'page-title' }, title),
      el('p', { className: 'lead' }, sub)
    ),
    el('div', { className: 'hero-badge' }, '● OPERATIONAL')
  );
}

async function load() {
  try {
    const tables = ['projects', 'tasks', 'incidents', 'assets', 'automations', 'activity'];
    const results = await Promise.all([api('meta/overview'), ...tables.map((t) => api(t + '?limit=500'))]);
    state.overview = results[0];
    tables.forEach((t, i) => {
      state.data[t] = results[i + 1].items;
    });
    render();
    setConnectionStatus(true);
    if (!liveSocket || liveSocket.readyState > WebSocket.OPEN) {
      connectLive();
    }
  } catch (e) {
    const keyInput = el('input', {
      id: 'apiKey',
      type: 'password',
      'aria-label': 'API key',
      autocomplete: 'off',
      required: true,
    });
    const keyForm = el(
      'form',
      {
        id: 'keyForm',
        onsubmit: (event) => {
          event.preventDefault();
          sessionStorage.setItem('atlas_api_key', keyInput.value);
          location.reload();
        },
      },
      keyInput,
      el('button', { type: 'submit' }, 'Connect')
    );
    const retryBtn = el('button', { type: 'button', className: 'primary', onclick: () => load() }, 'Retry');
    const panel = el(
      'div',
      { className: 'panel' },
      el('h2', {}, 'Could not connect'),
      el('p', {}, e.message),
      el(
        'p',
        {},
        'Make sure the server is running. For Docker or remote access, configure ATLAS_API_KEY on the server and enter it here.'
      ),
      keyForm,
      retryBtn
    );
    $('#content').replaceChildren(panel);
    setConnectionStatus(false, 'OFFLINE');
  }
}

function nav(view) {
  state.view = view;
  state.search = '';
  $$('.nav-item').forEach((n) => n.classList.toggle('active', n.dataset.view === view));
  $('#breadcrumb').textContent =
    view === 'overview'
      ? 'Overview'
      : view === 'analytics'
        ? 'Analytics'
        : view === 'activity'
          ? 'Activity Log'
          : configs[view]?.name || view;
  $('#createBtn').style.display = ['overview', 'analytics', 'activity'].includes(view) ? 'none' : '';
  render();
}

function render() {
  const v = state.view;
  const viewNodes =
    v === 'overview'
      ? overview()
      : v === 'analytics'
        ? analytics()
        : v === 'activity'
          ? activity()
          : v === 'tasks'
            ? board()
            : v === 'projects'
              ? projects()
              : tablePage(v);
  $('#content').replaceChildren(...(Array.isArray(viewNodes) ? viewNodes : [viewNodes]));
}

const barColors = ['#9381ff', '#43cbb5', '#ffac75', '#6faafb', '#c87dd9'];

function barlist(rows, total) {
  if (!rows.length) {
    return el('div', { className: 'empty' }, 'No data yet. Create your first record.');
  }
  return rows.map((r, i) => {
    const pct = (100 * r.count) / Math.max(1, total);
    return el(
      'div',
      { className: 'bar-row' },
      el(
        'div',
        { className: 'bar-top' },
        el('span', {}, label(r.label)),
        el('span', {}, `${r.count} · ${Math.round(pct)}%`)
      ),
      el(
        'div',
        { className: 'track' },
        el('div', { className: 'fill', style: { width: `${pct}%`, background: barColors[i % 5] } })
      )
    );
  });
}

function activityRows(rows) {
  if (!rows.length) {
    return el('div', { className: 'empty' }, 'No events recorded.');
  }
  return rows.map((x) => {
    const icon = x.event === 'created' ? '＋' : x.event === 'deleted' ? '×' : x.event === 'automation' ? '⌘' : '↗';
    const sub = `Record #${x.entity_id}${x.event === 'automation' ? ' · Rule executed' : ''}`;
    return el(
      'div',
      { className: 'activity-row' },
      el('div', { className: 'event-icon', 'aria-hidden': 'true' }, icon),
      el('div', {}, el('b', {}, `${label(x.entity)} · ${label(x.event)}`), el('small', {}, sub)),
      el('span', { className: 'event-time' }, date(x.created_at))
    );
  });
}

function overview() {
  const o = state.overview;
  if (!o) return [];
  const counts = o.counts;
  const cards = [
    ['Active projects', counts.projects, 'Initiatives in workspace', '▦'],
    ['Total tasks', counts.tasks, `${o.completed_tasks} completed so far`, '☷'],
    ['Open incidents', o.open_incidents, 'Issues requiring attention', '⚡'],
    ['Tracked assets', counts.assets, 'Infrastructure inventory', '▣'],
  ];
  return [
    header('Mission control', 'SYSTEM / OVERVIEW', 'Every system, project, and workflow. One command center.'),
    el(
      'div',
      { className: 'kpis' },
      cards.map((c) =>
        el(
          'div',
          { className: 'kpi' },
          el('div', { className: 'kpi-label' }, c[0].toUpperCase()),
          el('div', { className: 'kpi-icon', 'aria-hidden': 'true' }, c[3]),
          el('div', { className: 'kpi-value' }, c[1]),
          el('div', { className: 'kpi-sub' }, c[2])
        )
      )
    ),
    el('div', { className: 'section-head' }, el('h2', {}, 'Operational intelligence'), el('span', {}, 'LIVE WORKSPACE METRICS')),
    el(
      'div',
      { className: 'two-col' },
      el(
        'div',
        { className: 'panel' },
        el('div', { className: 'panel-title' }, el('h3', {}, 'Task pipeline'), el('span', {}, `${counts.tasks} TOTAL TASKS`)),
        barlist(o.tasks_by_status, counts.tasks)
      ),
      el(
        'div',
        { className: 'panel' },
        el('div', { className: 'panel-title' }, el('h3', {}, 'Latest activity'), el('span', {}, 'REAL-TIME AUDIT LOG')),
        activityRows(o.recent_activity.slice(0, 6))
      )
    ),
    el('div', { className: 'section-head' }, el('h2', {}, 'System health snapshot'), el('span', {}, 'INFRASTRUCTURE / INCIDENTS')),
    el(
      'div',
      { className: 'two-col' },
      el(
        'div',
        { className: 'panel' },
        el('div', { className: 'panel-title' }, el('h3', {}, 'Infrastructure states'), el('span', {}, `${counts.assets} TRACKED ASSETS`)),
        barlist(o.assets_by_status, counts.assets)
      ),
      el(
        'div',
        { className: 'panel' },
        el('div', { className: 'panel-title' }, el('h3', {}, 'Incident severity'), el('span', {}, `${counts.incidents} TOTAL INCIDENTS`)),
        barlist(o.incidents_by_severity, counts.incidents)
      )
    ),
  ];
}

function filterRows(table) {
  const field = table === 'tasks' || table === 'incidents' ? 'title' : 'name';
  return (state.data[table] || []).filter((r) => String(r[field]).toLowerCase().includes(state.search.toLowerCase()));
}

function toolbar(table) {
  const tableLabel = configs[table]?.name?.toLowerCase() || table;
  const searchInput = el('input', {
    className: 'search',
    id: 'searchInput',
    'aria-label': `Search ${tableLabel}`,
    placeholder: `Search ${tableLabel}…`,
    value: state.search,
    oninput: (e) => {
      const pos = e.target.selectionStart;
      state.search = e.target.value;
      render();
      const n = $('#searchInput');
      if (n) {
        n.focus();
        n.setSelectionRange(pos, pos);
      }
    },
  });
  return el(
    'div',
    { className: 'toolbar' },
    searchInput,
    el('span', { className: 'count' }, `${filterRows(table).length} RECORDS`)
  );
}

function projects() {
  const rows = filterRows('projects');
  const cardsContent = rows.length
    ? rows.map((x) => {
        const tasks = (state.data.tasks || []).filter((t) => t.project_id === x.id);
        const done = tasks.filter((t) => t.status === 'done').length;
        const pct = tasks.length ? Math.round((100 * done) / tasks.length) : 0;
        return el(
          'div',
          { className: 'detail-card' },
          el(
            'div',
            { style: { display: 'flex', justifyContent: 'space-between' } },
            el('span', { className: 'tag' }, `#${x.id}`),
            tag(x.status)
          ),
          el('h3', {}, x.name),
          el('p', {}, x.description || 'No description'),
          el('div', { className: 'meta' }, el('span', {}, `${tasks.length} tasks`), el('span', {}, `${pct}% complete`)),
          el(
            'div',
            { className: 'progress' },
            el('div', { style: { width: `${pct}%`, background: safeColor(x.color) } })
          ),
          el(
            'div',
            { className: 'buttons', style: { marginTop: '19px' } },
            el('button', { type: 'button', className: 'mini-btn', onclick: () => openModal('projects', x.id) }, 'Edit project'),
            el(
              'button',
              { type: 'button', className: 'mini-btn danger', onclick: () => removeRecord('projects', x.id) },
              'Delete'
            )
          )
        );
      })
    : [el('div', { className: 'empty' }, 'No projects match your search.')];

  return [
    header('Project portfolio', 'DELIVERY / PROJECTS', configs.projects.subtitle),
    toolbar('projects'),
    el('div', { className: 'cards' }, cardsContent),
  ];
}

function tablePage(table) {
  const rows = filterRows(table);
  const headers = {
    incidents: ['title', 'severity', 'status', 'service', 'created_at'],
    assets: ['name', 'kind', 'host', 'environment', 'status'],
    automations: ['name', 'trigger_event', 'action', 'enabled', 'executions'],
  }[table];

  const bodyRows = rows.length
    ? rows.map((r) =>
        el(
          'tr',
          {},
          headers.map((h) => {
            if (h === 'severity' || h === 'status') return el('td', {}, tag(r[h]));
            if (h === 'enabled') return el('td', {}, tag(r[h] ? 'active' : 'paused'));
            if (h === 'created_at') return el('td', {}, date(r[h]));
            return el('td', {}, el('strong', {}, r[h] ?? '—'));
          }),
          el(
            'td',
            {},
            el(
              'div',
              { className: 'table-actions' },
              el('button', { type: 'button', className: 'mini-btn', onclick: () => openModal(table, r.id) }, 'Edit'),
              el(
                'button',
                { type: 'button', className: 'mini-btn danger', onclick: () => removeRecord(table, r.id) },
                'Delete'
              )
            )
          )
        )
      )
    : [el('tr', {}, el('td', { colSpan: headers.length + 1 }, el('div', { className: 'empty' }, 'Nothing here yet.')))];

  return [
    header(configs[table].name, 'OPERATIONS / ' + table.toUpperCase(), configs[table].subtitle),
    toolbar(table),
    el(
      'div',
      { className: 'table-wrap' },
      el(
        'table',
        {},
        el(
          'thead',
          {},
          el('tr', {}, headers.map((h) => el('th', {}, label(h))), el('th', {}, 'ACTIONS'))
        ),
        el('tbody', {}, bodyRows)
      )
    ),
  ];
}

const lanes = ['backlog', 'todo', 'in_progress', 'review', 'done'];

function board() {
  const tasks = filterRows('tasks');
  return [
    header('Task command board', 'WORK MANAGEMENT / KANBAN', configs.tasks.subtitle),
    toolbar('tasks'),
    el(
      'div',
      { className: 'board' },
      lanes.map((status) => {
        const rows = tasks.filter((t) => t.status === status);
        const cards = rows.length
          ? rows.map((t) =>
              el(
                'div',
                {
                  className: 'task-card',
                  draggable: true,
                  dataset: { task: t.id },
                  ondragstart: (e) => e.dataTransfer.setData('text/plain', String(t.id)),
                },
                el(
                  'div',
                  { style: { display: 'flex', justifyContent: 'space-between' } },
                  tag(t.priority),
                  el(
                    'button',
                    {
                      type: 'button',
                      className: 'mini-btn',
                      'aria-label': `Edit ${t.title}`,
                      onclick: () => openModal('tasks', t.id),
                    },
                    '↗'
                  )
                ),
                el('h4', {}, t.title),
                el('p', {}, (t.description || 'No description').slice(0, 95)),
                el('div', { className: 'task-foot' }, `${t.assignee || 'Unassigned'}${t.due_date ? ' · Due ' + t.due_date : ''}`)
              )
            )
          : [el('div', { className: 'empty' }, 'Drop tasks here')];

        return el(
          'section',
          {
            className: 'lane',
            dataset: { status },
            ondragover: (e) => e.preventDefault(),
            ondrop: async (e) => {
              e.preventDefault();
              const id = Number(e.dataTransfer.getData('text/plain'));
              if (!id) return;
              try {
                await api('tasks/' + id, { method: 'PATCH', body: JSON.stringify({ data: { status } }) });
                toast('Task moved to ' + label(status));
                load();
              } catch (err) {
                toast(err.message);
              }
            },
          },
          el('div', { className: 'lane-head' }, label(status), ' ', el('span', {}, rows.length)),
          cards
        );
      })
    ),
  ];
}

function activity() {
  const rows = state.data.activity || [];
  return [
    header('Activity timeline', 'SYSTEM / AUDIT TRAIL', 'An immutable-style append-only record of workspace changes.'),
    el(
      'div',
      { className: 'panel' },
      el('div', { className: 'panel-title' }, el('h3', {}, 'Workspace events'), el('span', {}, `${rows.length} RECENT EVENTS`)),
      activityRows(rows)
    ),
  ];
}

function analytics() {
  const o = state.overview;
  if (!o) return [];
  const total = o.counts.tasks;
  const rate = total ? Math.round((o.completed_tasks / total) * 100) : 0;
  const executions = (state.data.automations || []).reduce((a, x) => a + x.executions, 0);
  const atRisk = (state.data.assets || []).filter((a) => a.status !== 'healthy').length;
  return [
    header('Analytics studio', 'INTELLIGENCE / INSIGHTS', 'Operational distribution, throughput, and system exposure.'),
    el(
      'div',
      { className: 'kpis' },
      el(
        'div',
        { className: 'kpi' },
        el('div', { className: 'kpi-label' }, 'TASK COMPLETION'),
        el('div', { className: 'kpi-value' }, `${rate}%`),
        el('div', { className: 'kpi-sub' }, `${o.completed_tasks} of ${total} tasks`)
      ),
      el(
        'div',
        { className: 'kpi' },
        el('div', { className: 'kpi-label' }, 'RULE EXECUTIONS'),
        el('div', { className: 'kpi-value' }, executions),
        el('div', { className: 'kpi-sub' }, 'All-time automation actions')
      ),
      el(
        'div',
        { className: 'kpi' },
        el('div', { className: 'kpi-label' }, 'UNRESOLVED INCIDENTS'),
        el('div', { className: 'kpi-value' }, o.open_incidents),
        el('div', { className: 'kpi-sub' }, 'Service incidents active')
      ),
      el(
        'div',
        { className: 'kpi' },
        el('div', { className: 'kpi-label' }, 'AT-RISK ASSETS'),
        el('div', { className: 'kpi-value' }, atRisk),
        el('div', { className: 'kpi-sub' }, 'Warning, critical or offline')
      )
    ),
    el('div', { className: 'section-head' }, el('h2', {}, 'Distribution analysis'), el('span', {}, 'BASED ON LIVE RECORDS')),
    el(
      'div',
      { className: 'two-col' },
      el(
        'div',
        { className: 'panel' },
        el('div', { className: 'panel-title' }, el('h3', {}, 'Priority distribution')),
        barlist(o.tasks_by_priority, total)
      ),
      el(
        'div',
        { className: 'panel' },
        el('div', { className: 'panel-title' }, el('h3', {}, 'Asset health profile')),
        barlist(o.assets_by_status, o.counts.assets)
      )
    ),
  ];
}

function fieldMarkup(def, val) {
  const [key, name, type, arg] = def;
  const v = val ?? '';
  const fieldId = 'field_' + key;
  const required = arg === true;
  let control;

  if (type === 'textarea') {
    control = el('textarea', { id: fieldId, name: key, value: String(v) });
  } else if (type === 'project') {
    control = el(
      'select',
      { id: fieldId, name: key },
      el('option', { value: '' }, 'No project'),
      (state.data.projects || []).map((p) =>
        el('option', { value: String(p.id), selected: String(v) === String(p.id) }, p.name)
      )
    );
  } else if (type === 'select') {
    control = el(
      'select',
      { id: fieldId, name: key },
      arg.map((o) => el('option', { value: o, selected: String(v) === String(o) }, label(o)))
    );
  } else {
    control = el('input', {
      id: fieldId,
      type,
      name: key,
      value: type === 'color' ? safeColor(v) : String(v),
      required,
    });
  }
  return el('div', { className: 'field' }, el('label', { htmlFor: fieldId }, name), control);
}

function openModal(table, id = null) {
  const cfg = configs[table];
  if (!cfg) return;
  state.modalTable = table;
  state.editing = id;
  const row = id ? (state.data[table] || []).find((r) => r.id === id) : null;
  $('#modalTitle').textContent = (id ? 'Edit ' : 'Create ') + cfg.name.replace('Task Board', 'Task');
  $('#formFields').replaceChildren(
    ...cfg.fields.map((f) => fieldMarkup(f, row?.[f[0]] ?? (f[2] === 'select' ? f[3][0] : '')))
  );
  $('#modal').classList.remove('hidden');
  $('#formFields input')?.focus();
}

function closeModal() {
  $('#modal').classList.add('hidden');
  state.editing = null;
  state.modalTable = null;
}

async function removeRecord(table, id) {
  if (!confirm('Permanently delete this record?')) return;
  try {
    await api(table + '/' + id, { method: 'DELETE' });
    toast('Record deleted');
    await load();
  } catch (err) {
    toast(err.message);
  }
}

$('#itemForm').addEventListener('submit', async (e) => {
  e.preventDefault();
  const table = state.modalTable;
  const id = state.editing;
  const cfg = configs[table];
  const fd = new FormData(e.target);
  const data = {};
  cfg.fields.forEach(([key, , type]) => {
    let v = fd.get(key);
    if (type === 'project') v = v ? Number(v) : null;
    if (key === 'enabled') v = Number(v);
    data[key] = v;
  });
  try {
    await api(table + (id ? '/' + id : ''), {
      method: id ? 'PATCH' : 'POST',
      body: JSON.stringify({ data }),
    });
    closeModal();
    toast(id ? 'Record updated' : 'Record created');
    await load();
  } catch (err) {
    toast(err.message);
  }
});

$('#closeModal').onclick = closeModal;
$('#cancelModal').onclick = closeModal;
$('#modal').addEventListener('click', (e) => {
  if (e.target === $('#modal')) closeModal();
});
document.addEventListener('keydown', (e) => {
  if (e.key === 'Escape') closeModal();
  if ((e.ctrlKey || e.metaKey) && e.key === 'k') {
    e.preventDefault();
    $('#searchInput')?.focus();
  }
});

$$('.nav-item').forEach((n) => {
  n.onclick = () => nav(n.dataset.view);
});
$('#createBtn').onclick = () => openModal(configs[state.view] ? state.view : 'tasks');
$('#exportBtn').onclick = async () => {
  const key = sessionStorage.getItem('atlas_api_key');
  try {
    const r = await fetch('/api/meta/export?format=json', { headers: key ? { 'x-api-key': key } : {} });
    if (!r.ok) throw Error('Export failed');
    const blob = await r.blob();
    const a = document.createElement('a');
    a.href = URL.createObjectURL(blob);
    a.download = 'atlas-backup-' + new Date().toISOString().slice(0, 10) + '.json';
    a.click();
    setTimeout(() => URL.revokeObjectURL(a.href), 1500);
    toast('Backup downloaded');
  } catch (e) {
    toast(e.message);
  }
};

function connectLive() {
  if (reconnectTimer) {
    clearTimeout(reconnectTimer);
    reconnectTimer = null;
  }
  const key = sessionStorage.getItem('atlas_api_key');
  const url = (location.protocol === 'https:' ? 'wss://' : 'ws://') + location.host + '/ws';
  const ws = new WebSocket(url);
  liveSocket = ws;
  ws.onopen = () => {
    if (key) ws.send(key);
    setConnectionStatus(true);
  };
  ws.onmessage = (e) => {
    if (e.data === 'pong') return;
    load();
  };
  ws.onclose = (event) => {
    if (liveSocket === ws) liveSocket = null;
    if (event.code === 1008) {
      setConnectionStatus(false, 'AUTH REQUIRED');
      return;
    }
    setConnectionStatus(false, 'RECONNECTING');
    reconnectTimer = setTimeout(connectLive, 3500);
  };
}

$('#clock').textContent = new Date().toLocaleString();
setInterval(() => {
  $('#clock').textContent = new Date().toLocaleString();
}, 60000);
load();
