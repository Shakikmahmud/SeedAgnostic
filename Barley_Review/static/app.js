'use strict';
const $ = id => document.getElementById(id);
const csrf = document.querySelector('meta[name="csrf-token"]').content;
const names = {
  germinated: 'Germinated',
  in_progress: 'In progress',
  not_germinated: 'Not germinated'
};
const symbols = {
  germinated: '✿',
  in_progress: '◔',
  not_germinated: '○'
};
const stateOrder = ['germinated', 'in_progress', 'not_germinated'];
const S = {
  boot: null,
  study: 'study-main',
  tray: null,
  row: 1,
  column: 1,
  sequence: [],
  review: null,
  draft: null,
  dirty: false,
  view: 'overview',
  summary: null,
  plan: null,
  cloudPlan: null,
  job: null,
  datasetOffset: 0,
  reviewRequest: 0,
  prediction: null,
  readyModel: null
};
try {
  Object.assign(S, JSON.parse(localStorage.getItem('barley-review-selection') || '{}'));
} catch {}

function persist() {
  localStorage.setItem('barley-review-selection', JSON.stringify({
    study: S.study,
    tray: S.tray,
    row: S.row,
    column: S.column,
    observationId: S.review?.current.id || S.observationId
  }));
}

function node(tag, attrs = {}, ...children) {
  const n = document.createElement(tag);
  for (const [k, v] of Object.entries(attrs)) {
    if (v === null || v === undefined) continue;
    if (k === 'class') n.className = v;
    else if (k === 'text') n.textContent = v;
    else if (k === 'onclick') n.addEventListener('click', v);
    else if (k === 'style') Object.assign(n.style, v);
    else if (k === 'disabled') n.disabled = !!v;
    else n.setAttribute(k, String(v));
  }
  for (const c of children.flat(Infinity)) {
    if (c === null || c === undefined) continue;
    n.append(c instanceof Node ? c : document.createTextNode(String(c)));
  }
  return n;
}

function text(id, value) {
  $(id).textContent = value ?? '';
}

function show(id, visible = true) {
  $(id).classList.toggle('hidden', !visible);
}

function number(value) {
  return Number(value || 0).toLocaleString();
}

function percent(value, digits = 1) {
  return (Number(value || 0) * 100).toFixed(digits) + '%';
}

function media(asset, size = 600) {
  return asset ? `/media/${asset.id}?v=${asset.sha256||''}${size?'&size='+size:''}` : '';
}

function selectedStudy() {
  return S.boot.studies.find(s => s.id === S.study);
}

function trays() {
  return S.boot.trays.filter(t => t.study_id === S.study);
}

function activeModel() {
  return S.boot.models.find(m => m.active);
}
let toastTimer;

function toast(message, error = false) {
  text('toast', message);
  $('toast').className = 'toast' + (error ? ' error' : '');
  clearTimeout(toastTimer);
  toastTimer = setTimeout(() => show('toast', false), error ? 11000 : 4500);
}
async function api(path, options = {}) {
  const headers = {
    ...(options.headers || {}),
    'X-CSRF-Token': csrf
  };
  if (options.body && !(options.body instanceof FormData)) {
    headers['Content-Type'] = 'application/json';
    options.body = JSON.stringify(options.body);
  }
  const response = await fetch(path, {
    ...options,
    headers
  });
  let data;
  try {
    data = await response.json();
  } catch {
    throw Error('The local server did not return a response. Reopen the app if it has stopped.');
  }
  if (!response.ok) throw Error(data.error || `Request failed (${response.status})`);
  return data;
}

function action(fn) {
  return async event => {
    try {
      await fn(event);
    } catch (e) {
      toast(e.message, true);
    }
  };
}

function option(value, label) {
  return node('option', {
    value,
    text: label
  });
}

function stateTag(state, stale = false) {
  return node('span', {
    class: 'state-tag ' + (stale ? '' : state || ''),
    text: stale ? 'Review again' : names[state] || 'Awaiting review'
  });
}

function discard() {
  if (S.savingReview) {
    toast('Wait for this review to finish saving.');
    return false;
  }
  if (!S.dirty) return true;
  if (!window.confirm('This review has unsaved changes. Leave without saving?')) return false;
  S.dirty = false;
  return true;
}

function safeDialog(id) {
  const dialog = $(id);
  if (!dialog.open) dialog.showModal();
}
S.finishedJobs = new Set();
async function bootstrap() {
  S.boot = await api('/api/bootstrap');
  if (!S.boot.studies.some(s => s.id === S.study)) S.study = S.boot.studies[0].id;
  const selector = $('study-select');
  selector.replaceChildren(...S.boot.studies.map(s => option(s.id, s.name)));
  selector.value = S.study;
  renderSettings();
  renderTraySelectors();
  renderModels();
  updateExports();
  text('workspace-path', S.boot.workspace);
  text('avatar', (selectedStudy().protocol.reviewer || 'R').slice(0, 1).toUpperCase());
  show('workspace-warning', !!S.boot.csv_export_error);
  text('workspace-warning', S.boot.csv_export_error || '');
  text('cloud-prefix', S.boot.cloud.prefix);
  $('cloud-prefix').value = $('cloud-prefix').value || S.boot.cloud.prefix || '';
  if (S.boot.active_job && !S.job && !S.finishedJobs.has(S.boot.active_job)) watchJob(S.boot.active_job);
}

function updateExports() {
  for (const id of ['download-csv', 'settings-export-csv']) $(id).href = '/api/annotations.csv?study_id=' +
    encodeURIComponent(S.study);
  $('download-history').href = '/api/history.csv';
}

function renderTraySelectors() {
  const available = trays();
  if (!available.some(t => t.tray_id === S.tray)) S.tray = available[0]?.tray_id || null;
  $('review-tray').replaceChildren(...available.map(t => option(t.tray_id, t.name)));
  $('review-tray').value = S.tray || '';
  const reportTray = $('report-tray').value;
  $('report-tray').replaceChildren(...available.map(t => option(t.tray_id, t.name)));
  $('report-tray').value = available.some(t => t.tray_id === reportTray) ? reportTray : (S.tray || '');
  const selected = $('dataset-tray').value;
  $('dataset-tray').replaceChildren(option('', 'All trays'), ...available.map(t => option(t.tray_id, t.name)));
  if (available.some(t => t.tray_id === selected)) $('dataset-tray').value = selected;
}
async function loadSummary() {
  S.summary = await api('/api/summary?study_id=' + encodeURIComponent(S.study));
  renderOverview();
  renderTrainingCounts();
  const day = $('dataset-day').value;
  $('dataset-day').replaceChildren(option('', 'All days'), ...S.summary.by_day.map(x => option(x.day, 'Day ' + x
    .day)));
  $('dataset-day').value = day;
  await loadTrayReport();
}
async function navigate(view) {
  if (!['overview', 'import', 'review', 'dataset', 'models', 'settings'].includes(view)) view = 'overview';
  if (S.view === 'review' && view !== 'review' && !discard()) return;
  S.view = view;
  document.querySelectorAll('.view').forEach(n => n.classList.toggle('hidden', n.id !== 'view-' + view));
  document.querySelectorAll('.nav').forEach(n => n.classList.toggle('active', n.dataset.view === view));
  text('view-name', {
    overview: 'Overview',
    import: 'Import & sync',
    review: 'Review seeds',
    dataset: 'Dataset',
    models: 'Models',
    settings: 'Settings'
  } [view]);
  history.replaceState(null, '', '#' + view);
  if (view === 'review') await loadReviewSeed();
  if (view === 'dataset') await loadDataset();
  if (view === 'models') renderModels();
  if (view === 'settings') renderSettings();
}
document.querySelectorAll('[data-view]').forEach(b => b.onclick = action(() => navigate(b.dataset.view)));
document.querySelectorAll('[data-go]').forEach(b => b.onclick = action(() => navigate(b.dataset.go)));
document.querySelectorAll('.close-dialog').forEach(b => b.onclick = () => b.closest('dialog').close());
$('study-select').onchange = action(async () => {
  if (!discard()) {
    $('study-select').value = S.study;
    return;
  }
  S.study = $('study-select').value;
  S.tray = null;
  S.sequence = [];
  S.review = null;
  S.observationId = null;
  S.plan = null;
  S.cloudPlan = null;
  S.datasetOffset = 0;
  await bootstrap();
  await loadSummary();
  await navigate(S.view);
  persist();
});

function renderOverview() {
  const c = S.summary;
  show('empty-overview', !c.observations);
  text('stat-images', number(c.observations));
  text('stat-reviewed', number(c.reviewed));
  text('stat-review-percent', c.observations ? percent(c.reviewed / c.observations, 0) + ' of observations reviewed' :
    'Ready for your first review');
  text('stat-seeds', number(c.seeds));
  text('stat-trays', number(c.trays) + ' tray' + (c.trays === 1 ? '' : 's') + ' in this experiment');
  text('stat-masks', number(c.masks));
  text('footer-progress', `${number(c.reviewed)} / ${number(c.observations)} observations reviewed`);
  const maximum = Math.max(1, ...c.by_day.map(d => d.total));
  $('day-chart').replaceChildren(...c.by_day.map(d => node('div', {
    class: 'day-bar',
    title: `Day ${d.day}: ${d.reviewed} / ${d.total} reviewed`
  }, node('span', {
    class: 'day-value',
    text: number(d.total)
  }), node('div', {
    class: 'bar-column',
    style: {
      height: (d.total / maximum * 105) + 'px'
    }
  }, node('div', {
    class: 'bar-reviewed',
    style: {
      height: percent(d.reviewed / d.total, 2)
    }
  })), node('span', {
    class: 'day-name',
    text: 'Day ' + d.day
  }))));
  if (!c.by_day.length) $('day-chart').append(node('p', {
    class: 'small',
    text: 'Your daily observation counts will appear here.'
  }));
  $('state-summary').replaceChildren(...stateOrder.map(state => node('div', {
    class: 'state-row ' + state
  }, node('span', {
    class: 'state-dot',
    text: symbols[state]
  }), node('span', {
    text: names[state]
  }), node('strong', {
    text: number(c.states[state])
  }))));
  $('tray-cards').replaceChildren(...trays().map(t => node('button', {
    class: 'tray-tile',
    onclick: action(async () => {
      S.tray = t.tray_id;
      S.observationId = null;
      await navigate('review');
    })
  }, node('strong', {
    text: t.name
  }), node('span', {
    text: `${t.rows} × ${t.columns} positions · ${t.start_clock?'start '+t.start_clock.slice(0,2)+':'+t.start_clock.slice(2,4):'start time not set'}`
  }))));
  if (!trays().length) $('tray-cards').append(node('p', {
    class: 'small',
    text: 'Trays are added automatically when you import their images.'
  }));
  const model = activeModel();
  text('overview-model-title', model ? 'Your active model.' : 'Build from your own data.');
  text('overview-model-text', model ? model.name + ' · predictions are available in seed review.' :
    'Review images first. Prepare a balanced training set when all three states are represented.');
}

function renderSettings() {
  if (!S.boot) return;
  const cf = $('cloud-form');
  for (const name of ['url', 'bucket', 'prefix']) cf.elements[name].value = S.boot.cloud[name] || '';
  cf.elements.secret_key.value = '';
  text('saved-key-state', S.boot.cloud.key_configured ? 'A key is saved locally. Leave the field blank to keep it.' :
    'No server-side key has been saved on this computer.');
  $('cloud-connection').replaceChildren(node('span', {
    class: 'local-dot'
  }), node('span', {
    text: S.boot.cloud.key_configured ? 'Private bucket configured · ' + S.boot.cloud.bucket :
      'Configure Supabase in Settings'
  }));
  const p = selectedStudy().protocol,
    pf = $('protocol-form');
  for (const state of stateOrder) pf.elements[state].value = p.definitions[state];
  pf.elements.criterion.value = p.criterion || '';
  pf.elements.reviewer.value = p.reviewer || 'Researcher';
  pf.elements.confirmed.checked = !!p.confirmed;
  if (!$('reviewer-name').value) $('reviewer-name').value = p.reviewer || 'Researcher';
  $('settings-trays').replaceChildren(...trays().map(t =>
    node('div', {
        class: 'settings-tray'
      },
      node('div', {}, node('strong', {
        text: t.name
      }), node('span', {
        text: `Tray ${t.tray_id} · ${t.rows} × ${t.columns} · Day 1 start: ${t.start_clock?t.start_clock.slice(0,2)+':'+t.start_clock.slice(2,4):'not set'}`
      })),
      node('div', {
          class: 'button-row'
        },
        node('button', {
          text: 'Edit',
          onclick: () => openTray(t)
        }),
        node('button', {
          class: 'danger-text',
          text: 'Delete tray',
          onclick: action(() => openDeleteTray(t))
        })
      )
    )
  ));
  renderDeletedTrays();
}

function openTray(tray = null) {
  const f = $('tray-form');
  f.reset();
  for (const [k, v] of Object.entries(tray || {
      rows: 4,
      columns: 6
    }))
    if (f.elements[k]) f.elements[k].value = v ?? '';
  f.elements.tray_id.readOnly = !!tray;
  if (tray?.start_clock) f.elements.start_clock.value = tray.start_clock.slice(0, 2) + '.' + tray.start_clock.slice(2,
    4);
  if (tray?.dry_reference_clock) {
    const clock = tray.dry_reference_clock;
    f.elements.dry_reference_clock.value = clock.slice(0, 2) + ':' + clock.slice(2, 4) + ':' + clock.slice(4, 6);
  }
  safeDialog('tray-dialog');
}
document.querySelectorAll('.add-tray').forEach(b => b.onclick = () => openTray());
$('tray-form').onsubmit = action(async e => {
  e.preventDefault();
  const f = e.currentTarget;
  const data = Object.fromEntries(new FormData(f));
  data.study_id = S.study;
  await api('/api/trays', {
    method: 'POST',
    body: data
  });
  $('tray-dialog').close();
  await bootstrap();
  await loadSummary();
  if (S.view === 'review') await loadReviewSeed();
  toast('Tray saved.');
});
$('add-study').onclick = () => safeDialog('study-dialog');
$('study-form').onsubmit = action(async e => {
  e.preventDefault();
  const result = await api('/api/studies', {
    method: 'POST',
    body: Object.fromEntries(new FormData(e.currentTarget))
  });
  S.study = result.id;
  S.tray = null;
  S.plan = null;
  S.review = null;
  S.sequence = [];
  $('study-dialog').close();
  e.currentTarget.reset();
  await bootstrap();
  await loadSummary();
  await navigate('import');
  persist();
});
$('protocol-form').onsubmit = action(async e => {
  e.preventDefault();
  const f = e.currentTarget;
  const payload = {
    reviewer: f.elements.reviewer.value,
    criterion: f.elements.criterion.value,
    confirmed: f.elements.confirmed.checked,
    definitions: Object.fromEntries(stateOrder.map(s => [s, f.elements[s].value]))
  };
  await api('/api/studies/' + S.study + '/protocol', {
    method: 'PUT',
    body: payload
  });
  S.plan = null;
  await bootstrap();
  toast('Review protocol saved.');
});
$('cloud-form').onsubmit = action(async e => {
  e.preventDefault();
  S.boot.cloud = await api('/api/cloud', {
    method: 'PUT',
    body: Object.fromEntries(new FormData(e.currentTarget))
  });
  S.cloudPlan = null;
  renderSettings();
  $('cloud-prefix').value = S.boot.cloud.prefix || '';
  toast('Connection saved on this computer.');
});
$('test-connection').onclick = action(async () => {
  text('connection-test', 'Checking the private bucket…');
  const result = await api('/api/cloud/check', {
    method: 'POST',
    body: {}
  });
  $('cloud-prefix-list').replaceChildren(...result.prefixes.map(p => option(p, p)));
  text('connection-test', 'Connected. Experiment folders: ' + (result.prefixes.join(', ') || 'none found'));
  toast('Private bucket connection works.');
});
$('copy-workspace').onclick = action(async () => {
  try {
    await navigator.clipboard.writeText(S.boot.workspace);
    toast('Workspace path copied.');
  } catch {
    window.prompt('Copy your workspace path:', S.boot.workspace);
  }
});

function jobTitle(kind) {
  return {
    import: 'Importing your dataset',
    example: 'Loading the example tray',
    cloud_preview: 'Comparing cloud observations',
    sync: 'Filling the local gaps',
    prepare_dataset: 'Preparing a balanced dataset',
    train: 'Training from your own labels'
  } [kind] || 'Working';
}
async function watchJob(id) {
  S.job = {
    id
  };
  show('job-banner');
  const poll = async () => {
    if (S.job?.id !== id) return;
    try {
      const j = await api('/api/jobs/' + id);
      text('job-title', jobTitle(j.kind));
      text('job-message', j.message);
      $('job-progress').value = j.progress;
      if (['done', 'error', 'interrupted', 'cancelled'].includes(j.status)) {
        S.job = null;
        S.finishedJobs.add(id);
        show('job-banner', false);
        if (j.status !== 'done') {
          toast(j.message, true);
          return;
        }
        await bootstrap();
        await loadSummary();
        await jobDone(j);
      } else setTimeout(poll, 850);
    } catch (e) {
      S.job = null;
      show('job-banner', false);
      toast(e.message, true);
    }
  };
  await poll();
}
async function jobDone(j) {
  const r = j.result || {};
  if (['import', 'sync', 'example'].includes(j.kind)) {
    if (j.kind === 'example') {
      S.study = 'study-example';
      S.tray = null;
      await bootstrap();
      await loadSummary();
      await navigate('review');
    } else {
      renderImportReport(r);
      if (S.view === 'dataset') await loadDataset();
      if (S.view === 'review') await loadReviewSeed();
    }
    toast(
      `${number(r.added)} images added · ${number(r.duplicate)} matches skipped${r.conflict?' · '+r.conflict+' conflicts to review':''}`
    );
  }
  if (j.kind === 'cloud_preview') {
    S.cloudPlan = r;
    renderCloudPreview();
    toast('Cloud comparison is ready.');
  }
  if (j.kind === 'prepare_dataset') {
    S.plan = r;
    renderModels();
    await navigate('models');
    toast('Balanced dataset prepared. Training needs your approval.');
  }
  if (j.kind === 'train') {
    S.readyModel = r.model_id;
    renderModels();
    renderReadyModel(r);
    safeDialog('model-ready-dialog');
    toast('Training finished. Review the held-out results before activation.');
  }
}
$('cancel-job').onclick = action(async () => {
  if (S.browserImport) {
    S.cancelBrowserImport = true;
    return;
  }
  if (S.job) {
    await api('/api/jobs/' + S.job.id + '/cancel', {
      method: 'POST',
      body: {}
    });
    text('job-message', 'Cancellation requested; finishing the current image…');
  }
});

function renderImportReport(r) {
  const host = $('import-result');
  host.replaceChildren(node('div', {
    class: 'section-title'
  }, node('h2', {
    text: 'Merge completed'
  }), node('button', {
    class: 'primary',
    text: 'Review the seeds →',
    onclick: action(() => navigate('review'))
  })));
  const values = node('div', {
    class: 'three-columns'
  });
  for (const [title, value] of [
      ['Images added', r.added],
      ['Matching files skipped', r.duplicate],
      ['Different versions retained', r.conflict]
    ]) values.append(node('p', {}, node('strong', {
    text: number(value)
  }), node('br'), title));
  host.append(values);
  if (r.errors) host.append(node('div', {
    class: 'notice warning',
    text: `${r.errors} images could not be imported. Completed images are saved; check the details below.`
  }));
  if (r.issues?.length) {
    const details = node('details', {}, node('summary', {
      text: 'Import details'
    }));
    for (const issue of r.issues) details.append(node('p', {
      class: 'small',
      text: issue
    }));
    host.append(details);
  }
  show('import-result');
}
async function importZip(file) {
  if (!file) return;
  const data = new FormData();
  data.set('study_id', S.study);
  data.set('file', file);
  const result = await api('/api/import/zip', {
    method: 'POST',
    body: data
  });
  await watchJob(result.job_id);
}
$('choose-zip').onclick = () => $('zip-file').click();
$('zip-file').onchange = action(e => importZip(e.target.files[0]));
const drop = $('zip-drop');
for (const event of ['dragenter', 'dragover']) drop.addEventListener(event, e => {
  e.preventDefault();
  drop.classList.add('dragover');
});
for (const event of ['dragleave', 'drop']) drop.addEventListener(event, e => {
  e.preventDefault();
  drop.classList.remove('dragover');
});
drop.addEventListener('drop', action(e => importZip(e.dataTransfer.files[0])));
$('choose-folder').onclick = () => $('folder-files').click();
$('folder-files').onchange = action(async e => {
  if (S.job || S.browserImport) throw Error('Wait for the current operation to finish.');
  const files = [...e.target.files].filter(f => /\.(png|jpe?g|webp|json)$/i.test(f.name));
  if (!files.length) throw Error('No supported images were found in that folder.');
  S.browserImport = true;
  S.cancelBrowserImport = false;
  show('job-banner');
  text('job-title', 'Importing the selected folder');
  const total = {
    added: 0,
    duplicate: 0,
    conflict: 0,
    repaired: 0,
    skipped: 0,
    errors: 0,
    issues: []
  };
  try {
    for (let i = 0; i < files.length; i += 75) {
      if (S.cancelBrowserImport) break;
      const batch = files.slice(i, i + 75),
        form = new FormData();
      form.set('study_id', S.study);
      form.set('paths', JSON.stringify(batch.map(f => f.webkitRelativePath || f.name)));
      for (const f of batch) form.append('files', f);
      text('job-message', `${Math.min(i+batch.length,files.length)} / ${files.length} files`);
      $('job-progress').value = i / files.length;
      const result = await api('/api/import/files', {
        method: 'POST',
        body: form
      });
      for (const k of ['added', 'duplicate', 'conflict', 'repaired', 'skipped', 'errors']) total[k] += result[
        k] || 0;
      total.issues.push(...(result.issues || []).slice(0, Math.max(0, 25 - total.issues.length)));
    }
    await bootstrap();
    await loadSummary();
    renderImportReport(total);
    toast(S.cancelBrowserImport ? 'Import paused. Completed files remain saved.' : 'Folder import finished.');
  } finally {
    S.browserImport = false;
    show('job-banner', false);
  }
});
$('import-folder-path').onclick = action(async () => {
  const result = await api('/api/import/folder', {
    method: 'POST',
    body: {
      study_id: S.study,
      path: $('local-folder-path').value
    }
  });
  await watchJob(result.job_id);
});
$('load-example').onclick = action(async () => {
  const r = await api('/api/import/example', {
    method: 'POST',
    body: {}
  });
  await watchJob(r.job_id);
});
$('check-cloud').onclick = action(async () => {
  S.cloudPlan = null;
  show('sync-preview', false);
  show('sync-cloud', false);
  const r = await api('/api/cloud/preview', {
    method: 'POST',
    body: {
      study_id: S.study,
      prefix: $('cloud-prefix').value,
      include_context: $('include-context').checked
    }
  });
  await watchJob(r.job_id);
});

function renderCloudPreview() {
  const r = S.cloudPlan;
  if (!r) return;
  $('sync-preview').replaceChildren(node('div', {
    class: 'sync-numbers'
  }, ...[
    [r.objects, 'Cloud images'],
    [r.already_local, 'Already local'],
    [r.to_check_or_download, 'To check / download']
  ].map(([n, label]) => node('div', {}, node('strong', {
    text: number(n)
  }), node('span', {
    text: label
  })))), node('p', {
    class: 'small',
    text: `Trays: ${r.trays.join(', ')||'none'} · ${r.verified_inventory?'Completion checksums available':'Image listing; files will be downloaded once for comparison'}`
  }));
  if (r.issues?.length) $('sync-preview').append(node('p', {
    class: 'small',
    text: r.issues.join('\n')
  }));
  show('sync-preview');
  show('sync-cloud', r.objects > 0);
}
for (const id of ['cloud-prefix', 'include-context']) $(id).addEventListener('change', () => {
  S.cloudPlan = null;
  show('sync-preview', false);
  show('sync-cloud', false);
});
$('sync-cloud').onclick = action(async () => {
  if (!S.cloudPlan) throw Error('Check the cloud inventory first.');
  const r = await api('/api/cloud/sync', {
    method: 'POST',
    body: {
      plan_id: S.cloudPlan.plan_id
    }
  });
  await watchJob(r.job_id);
});

async function loadReviewSeed(preferredId = null) {
  const available = trays();
  if (!available.some(t => t.tray_id === S.tray)) S.tray = available[0]?.tray_id || null;
  $('review-tray').value = S.tray || '';
  if (!S.tray) {
    S.review = null;
    updateSaveButtons();
    show('review-empty');
    show('review-workspace', false);
    return;
  }
  const seeds = await api('/api/seeds?' + new URLSearchParams({
    study_id: S.study,
    tray_id: S.tray
  }));
  show('review-empty', !seeds.length);
  show('review-workspace', !!seeds.length);
  if (!seeds.length) {
    S.review = null;
    updateSaveButtons();
    return;
  }
  S.seedStats = seeds;
  if (!seeds.some(s => s.row === S.row && s.column === S.column)) {
    S.row = seeds[0].row;
    S.column = seeds[0].column;
  }
  renderSeedGrid();
  S.sequence = await api('/api/timeline?' + new URLSearchParams({
    study_id: S.study,
    tray_id: S.tray,
    row: S.row,
    column: S.column
  }));
  const id = preferredId || S.observationId;
  const wanted = S.sequence.find(o => o.id === id) || S.sequence.find(o => !o.state || o.needs_review) || S.sequence[
    0];
  if (wanted) await openObservation(wanted.id, false);
}

function renderSeedGrid() {
  const tray = trays().find(t => t.tray_id === S.tray);
  if (!tray) return;
  text('seed-sidebar-title', tray.name);
  const grid = $('seed-position-grid');
  grid.style.gridTemplateColumns = `repeat(${tray.columns},minmax(0,1fr))`;
  grid.replaceChildren();
  for (let r = 1; r <= tray.rows; r++)
    for (let c = 1; c <= tray.columns; c++) {
      const seed = S.seedStats.find(s => s.row === r && s.column === c);
      const ratio = seed ? seed.reviewed / seed.total : 0;
      grid.append(node('button', {
        class: 'seed-position' + (ratio === 1 ? ' done' : ratio > 0 ? ' some' : '') + (r === S.row && c === S
          .column ? ' selected' : ''),
        text: r + '×' + c,
        disabled: !seed,
        title: seed ? `${r}×${c}: ${seed.reviewed} / ${seed.total} reviewed` : 'No RGB observations imported',
        onclick: action(async () => {
          if (!discard()) return;
          S.row = r;
          S.column = c;
          S.observationId = null;
          await loadReviewSeed();
        })
      }));
    }
}
$('review-tray').onchange = action(async () => {
  if (!discard()) {
    $('review-tray').value = S.tray;
    return;
  }
  S.tray = $('review-tray').value;
  S.observationId = null;
  await loadReviewSeed();
});
async function openObservation(id, checkDirty = true) {
  if (S.savingReview) {
    toast('Wait for this review to finish saving.');
    return;
  }
  if (checkDirty && !discard()) return;
  const ticket = ++S.reviewRequest;
  S.reviewLoading = true;
  updateSaveButtons();
  try {
    const review = await api('/api/review/' + id);
    if (ticket !== S.reviewRequest) return;
    S.review = review;
    S.observationId = id;
    S.prediction = null;
    S.acceptedPrediction = false;
    S.draft = review.current.label && !review.current.label.needs_review ? review.current.label.state : null;
    S.dirty = false;
    renderReview();
    persist();
  } finally {
    if (ticket === S.reviewRequest) {
      S.reviewLoading = false;
      updateSaveButtons();
    }
  }
}

function updateSaveButtons() {
  const disabled = S.savingReview || S.reviewLoading || !S.review || !S.draft;
  $('save-review').disabled = disabled;
  $('save-next').disabled = disabled;
}

function fillImage(which, observation) {
  const current = which === 'current';
  const kind = current ? $('review-image-type').value : 'rgb';
  const asset = observation?.selected[kind];
  const image = $(which === 'day' ? 'day-image' : which + '-image');
  const link = $(which === 'day' ? 'day-image-link' : which + '-image-link');
  image.classList.toggle('empty', !asset);
  if (asset) {
    image.src = media(asset);
    link.href = media(asset, 0);
    link.style.pointerEvents = '';
  } else {
    image.removeAttribute('src');
    link.removeAttribute('href');
    link.style.pointerEvents = 'none';
  }
}

function renderReview() {
  const {
    current,
    previous,
    previous_day
  } = S.review;
  text('seed-title', `Tray ${current.tray_id} · Seed ${current.row_no}×${current.column_no}`);
  $('download-seed-csv').href = '/api/annotations.csv?' + new URLSearchParams({
    study_id: S.study,
    tray_id: current.tray_id,
    row: current.row_no,
    column: current.column_no
  });
  text('observation-title',
    `Day ${current.day} · ${current.time}${current.capture_date?' · '+current.capture_date:''}`);
  text('current-caption', `Day ${current.day} · ${current.time}`);
  text('current-filename',
    `${current.tray_id}_${current.row_no}x${current.column_no}_Day${current.day}_${current.clock}${current.selected.rgb?.ext||'.png'}`
  );
  fillImage('current', current);
  for (const [type, observation] of [
      ['previous', previous],
      ['day', previous_day]
    ]) {
    text(type + '-caption', observation ? `Day ${observation.day} · ${observation.time}` : 'No earlier image');
    text(type + '-gap', observation ?
      `${observation.gap_hours.toFixed(2).replace(/\.00$/,'')} hours earlier${observation.exact_target?'':' · nearest available'}` :
      '');
    fillImage(type, observation);
    $(type + '-state').replaceChildren(observation ? stateTag(observation.label?.state, observation.label
      ?.needs_review) : node('span', {
      text: type === 'day' ? 'No image on the previous day' : 'First available observation'
    }));
  }
  const whole = S.review.whole_tray?.selected;
  const full = whole?.rectified || whole?.full_tray;
  show('whole-tray-link', !!full);
  if (full) $('whole-tray-link').href = media(full, 0);
  $('time-select').replaceChildren(...S.sequence.map(o => option(o.id,
    `Day ${o.day} · ${o.time}${o.state&&!o.needs_review?' · ✓':''}`)));
  $('time-select').value = current.id;
  const index = S.sequence.findIndex(o => o.id === current.id);
  $('time-slider').max = Math.max(0, S.sequence.length - 1);
  $('time-slider').value = index;
  text('timeline-count', `${index+1} / ${S.sequence.length}`);
  $('previous-time').disabled = index <= 0;
  $('next-time').disabled = index >= S.sequence.length - 1;
  const notices = $('review-notices');
  notices.replaceChildren();
  if (current.conflict) notices.append(node('div', {
    class: 'notice warning',
    text: 'This observation has different image versions. Compare and choose one before training or prediction.'
  }));
  if (current.label?.needs_review) notices.append(node('div', {
    class: 'notice warning',
    text: 'The selected RGB image changed after its review. Reconfirm the state for this version.'
  }));
  for (const flag of current.features?.flags || []) notices.append(node('div', {
    class: 'notice warning small',
    text: flag
  }));
  show('show-variants', current.assets.length > Object.keys(current.selected).length);
  $('review-note').value = current.label?.note || '';
  $('reviewer-name').value = current.label?.reviewer || selectedStudy().protocol.reviewer || 'Researcher';
  $('saved-label').replaceChildren(stateTag(current.label?.state, current.label?.needs_review));
  $('undo-review').disabled = !current.label;
  text('save-status', current.label ?
    `Saved by ${current.label.reviewer} · ${new Date(current.label.updated).toLocaleString()}` :
    'Choose a state, then save your review.');
  renderStateChoices();
  renderMeasures();
  renderPairCharts();
  const reviewedSeed = S.seedStats?.find(s => s.row === S.row && s.column === S.column);
  const seedComplete = !!reviewedSeed && reviewedSeed.reviewed === reviewedSeed.total;
  show('seed-completion-note', seedComplete);
  text('seed-completion-note', seedComplete ?
    'All imported observations for this seed are reviewed. Its full history charts are shown below.' : '');
  text('trend-summary', seedComplete ? 'Seed review complete — full history across all parameters' :
    'Explore this seed’s measurements over time');
  const wasOpen = $('trend-details').open;
  $('trend-details').open = seedComplete;
  $('trend-charts').replaceChildren();
  if (seedComplete && wasOpen) loadSeedTrends().catch(e => toast(e.message, true));
  $('prediction-result').replaceChildren(node('p', {
    class: 'small',
    text: activeModel() ? 'Run the active model for a suggestion. Your manual label stays separate.' :
      'Train or upload and activate a model in the model workbench first.'
  }));
  text('prediction-model-name', activeModel()?.name || 'A second opinion, when you are ready.');
  $('predict-current').disabled = !activeModel();
  loadTrayReport(S.tray, 'review-tray-summary').catch(e => toast(e.message, true));
}
$('review-image-type').onchange = () => S.review && fillImage('current', S.review.current);

function renderMeasures() {
  const columns = [S.review.previous, S.review.current, S.review.previous_day];
  const table = node('table', {
    class: 'measurement-table'
  }, node('thead', {}, node('tr', {}, ...['Measurement', 'Previous', 'Current', 'Previous day'].map(t => node(
    'th', {
      text: t
    })))));
  const body = node('tbody');
  for (const m of S.review.comparison_metrics || []) body.append(node('tr', {}, node('td', {
      text: m.label + ' · ' + m.unit
    }),
    ...['previous', 'current', 'previous_day'].map((key, i) => node('td', {
      class: i === 1 ? 'current-value' : '',
      text: formatMeasure(m[key], m)
    }))));
  const c = columns[1]?.features;
  table.append(body);
  $('comparison-measures').replaceChildren(table);
  if (c?.valid && columns.some(o => o?.features?.valid && (o.features.width !== c.width || o.features.height !== c
      .height))) $('comparison-measures').append(node('p', {
    class: 'small',
    text: 'Crop dimensions differ. Apparent pixel-area changes may reflect framing or segmentation as well as growth.'
  }));
}

function renderStateChoices() {
  document.querySelectorAll('.state-choice').forEach(b => b.classList.toggle('selected', b.dataset.state === S.draft));
  updateSaveButtons();
}
document.querySelectorAll('.state-choice').forEach(b => b.onclick = () => {
  if (!S.review || S.reviewLoading) return;
  S.draft = b.dataset.state;
  S.dirty = true;
  renderStateChoices();
});
for (const id of ['review-note', 'reviewer-name']) $(id).addEventListener('input', () => {
  if (S.review) S.dirty = true;
});
async function saveReview(next = false) {
  if (!S.review || !S.draft || S.reviewLoading || S.savingReview) return;
  const current = S.review.current,
    wasReviewed = !!current.label && !current.label.needs_review;
  S.savingReview = true;
  updateSaveButtons();
  try {
    const result = await api('/api/review/' + current.id + '/label', {
      method: 'POST',
      body: {
        state: S.draft,
        reviewer: $('reviewer-name').value,
        note: $('review-note').value,
        image_sha: current.selected.rgb.sha256,
        revision: current.label?.revision || 0,
        source: S.acceptedPrediction ? 'accepted_prediction' : 'manual'
      }
    });
    S.acceptedPrediction = false;
    S.dirty = false;
    S.review.current.label = result.label;
    const point = S.sequence.find(o => o.id === current.id);
    if (point) {
      point.state = result.label.state;
      point.needs_review = false;
    }
    const seed = S.seedStats.find(s => s.row === S.row && s.column === S.column);
    if (seed && !wasReviewed) seed.reviewed = Math.min(seed.total, seed.reviewed + 1);
    renderSeedGrid();
    text('save-status', 'Saved to the local database and annotation CSV.');
    if (result.csv_export_error) toast(result.csv_export_error, true);
    else toast('Review saved.');
    await loadSummary();
    S.savingReview = false;
    if (next) {
      const target = nextPoint(1);
      if (target) await openObservation(target.id, false);
      else {
        await openObservation(current.id, false);
        toast('You reached the last available observation for this seed.');
      }
    } else await openObservation(current.id, false);
  } finally {
    S.savingReview = false;
    updateSaveButtons();
  }
}

function nextPoint(direction) {
  if (!S.review) return null;
  let index = S.sequence.findIndex(o => o.id === S.review.current.id) + direction;
  while (index >= 0 && index < S.sequence.length) {
    const value = S.sequence[index];
    if (!$('only-unreviewed').checked || !value.state || value.needs_review) return value;
    index += direction;
  }
  return null;
}
async function moveTime(direction) {
  const point = nextPoint(direction);
  if (point) await openObservation(point.id);
}
$('save-review').onclick = action(() => saveReview(false));
$('save-next').onclick = action(() => saveReview(true));
$('previous-time').onclick = action(() => moveTime(-1));
$('next-time').onclick = action(() => moveTime(1));
$('time-select').onchange = action(async () => {
  const id = Number($('time-select').value);
  await openObservation(id);
  if (S.review) $('time-select').value = S.review.current.id;
});
$('time-slider').onchange = action(async () => {
  const point = S.sequence[Number($('time-slider').value)];
  if (point) await openObservation(point.id);
});
$('undo-review').onclick = action(async () => {
  if (!S.review) return;
  await api('/api/review/' + S.review.current.id + '/undo', {
    method: 'POST',
    body: {}
  });
  S.dirty = false;
  await loadReviewSeed(S.review.current.id);
  await loadSummary();
  toast('Last review change undone.');
});
document.addEventListener('keydown', action(async e => {
  if (S.view !== 'review' || !S.review || S.reviewLoading || document.querySelector('dialog[open]')) return;
  const input = ['INPUT', 'TEXTAREA', 'SELECT'].includes(document.activeElement?.tagName);
  if (e.ctrlKey && e.key === 'Enter') {
    e.preventDefault();
    await saveReview(true);
    return;
  }
  if (input) return;
  if (['1', '2', '3'].includes(e.key)) {
    e.preventDefault();
    S.draft = stateOrder[Number(e.key) - 1];
    S.dirty = true;
    renderStateChoices();
  }
  if (e.key === 'ArrowLeft') {
    e.preventDefault();
    await moveTime(-1);
  }
  if (e.key === 'ArrowRight') {
    e.preventDefault();
    await moveTime(1);
  }
}));
async function loadSeedTrends() {
  if (!$('trend-details').open || !S.review) return;
  const id = S.review.current.id;
  $('trend-charts').replaceChildren(node('p', {
    class: 'small',
    text: 'Measuring the local sequence…'
  }));
  const result = await api('/api/trends?' + new URLSearchParams({
    study_id: S.study,
    tray_id: S.tray,
    row: S.row,
    column: S.column
  }));
  if (S.review?.current.id === id) drawTrends(result.points);
}
$('trend-details').addEventListener('toggle', action(loadSeedTrends));

function drawTrends(points) {
  const host = $('trend-charts');
  host.replaceChildren();
  if (!points.length) {
    host.append(node('p', {
      class: 'small',
      text: 'No reliable measurements are available.'
    }));
    return;
  }
  for (const spec of S.boot.metrics) host.append(lineChart(points, spec));
}

async function loadDataset() {
  const params = new URLSearchParams({
    study_id: S.study,
    offset: S.datasetOffset,
    limit: 60,
    tray_id: $('dataset-tray').value,
    day: $('dataset-day').value,
    state: $('dataset-state').value
  });
  const r = await api('/api/observations?' + params);
  S.datasetTotal = r.total;
  text('dataset-total', number(r.total) + ' observations');
  const tbody = $('dataset-rows');
  tbody.replaceChildren();
  for (const o of r.rows) {
    const button = node('button', {
      text: 'Review →',
      onclick: action(async () => {
        if (!discard()) return;
        S.tray = o.tray_id;
        S.row = o.row_no;
        S.column = o.column_no;
        S.observationId = o.id;
        await navigate('review');
      })
    });
    tbody.append(node('tr', {}, node('td', {}, node('img', {
      class: 'table-image',
      src: `/media/${o.asset_id}?size=150`,
      alt: 'Seed ' + o.row_no + '×' + o.column_no,
      loading: 'lazy'
    })), node('td', {}, node('strong', {
      text: o.tray_id + ' / ' + o.row_no + '×' + o.column_no
    })), node('td', {}, node('span', {
      text: 'Day ' + o.day + ' · ' + o.time
    })), node('td', {}, stateTag(o.state, o.needs_review)), node('td', {
      text: o.reviewer || '—'
    }), node('td', {}, button)));
  }
  if (!r.rows.length) tbody.append(node('tr', {}, node('td', {
    colspan: 6,
    class: 'small',
    text: 'No observations match these filters.'
  })));
  text('dataset-page', r.total ?
    `${S.datasetOffset+1}–${Math.min(S.datasetOffset+60,r.total)} of ${number(r.total)}` : 'No observations');
  $('dataset-prev').disabled = S.datasetOffset === 0;
  $('dataset-next').disabled = S.datasetOffset + 60 >= r.total;
}
for (const id of ['dataset-tray', 'dataset-day', 'dataset-state']) $(id).onchange = action(async () => {
  S.datasetOffset = 0;
  await loadDataset();
});
$('dataset-prev').onclick = action(async () => {
  S.datasetOffset = Math.max(0, S.datasetOffset - 60);
  await loadDataset();
});
$('dataset-next').onclick = action(async () => {
  S.datasetOffset += 60;
  await loadDataset();
});
async function openConflicts(single = null) {
  const observations = single ? [single] : await api('/api/conflicts?study_id=' + S.study);
  const host = $('conflict-content');
  host.replaceChildren();
  if (!observations.length) host.append(node('p', {
    class: 'small',
    text: 'There are no unresolved image conflicts in this experiment.'
  }));
  for (const o of observations) {
    const section = node('section', {
      class: 'variant-group'
    }, node('h3', {
      text: `Tray ${o.tray_id} · ${o.row_no?o.row_no+'×'+o.column_no:'Whole tray'} · Day ${o.day} ${o.time}`
    }));
    const grid = node('div', {
      class: 'variant-grid'
    });
    for (const a of o.assets) {
      if (o.assets.filter(x => x.kind === a.kind).length < 2) continue;
      grid.append(node('article', {
        class: 'variant-card' + (a.active ? ' selected' : '')
      }, node('img', {
        src: media(a, 300),
        alt: a.kind + ' version'
      }), node('div', {
        class: 'small',
        text: a.kind + ' · ' + a.sha256.slice(0, 15) + '…' + (a.active ? ' · selected' : '')
      }), node('button', {
        text: a.active ? 'Confirm this version' : 'Use this version',
        onclick: action(async () => {
          await api('/api/assets/' + a.id + '/select', {
            method: 'POST',
            body: {}
          });
          toast('Selected image version saved.');
          await loadSummary();
          if (S.review?.current.id === o.id) await openObservation(o.id, false);
          await openConflicts(single ? S.review?.current || await api('/api/review/' + o.id).then(r => r
            .current) : null);
        })
      })));
    }
    section.append(grid);
    host.append(section);
  }
  safeDialog('conflict-dialog');
}
$('review-conflicts').onclick = action(() => openConflicts());
$('show-variants').onclick = action(() => openConflicts(S.review.current));

function renderTrainingCounts() {
  if (!S.summary) return;
  $('training-class-counts').replaceChildren(...stateOrder.map(s => node('div', {
    class: 'class-count-row'
  }, node('span', {
    text: names[s]
  }), node('strong', {
    text: number(S.summary.states[s])
  }))));
}

function planTable(plan) {
  const table = node('table', {
    class: 'plan-table'
  }, node('thead', {}, node('tr', {}, ...['State', 'Train', 'Holdout'].map(t => node('th', {
    text: t
  })))));
  const body = node('tbody');
  for (const s of stateOrder) body.append(node('tr', {}, node('td', {
    text: names[s]
  }), node('td', {
    text: plan.train_counts[s]
  }), node('td', {
    text: plan.validation_counts[s]
  })));
  table.append(body);
  return table;
}

function renderModels() {
  if (!S.boot) return;
  renderTrainingCounts();
  const model = activeModel();
  text('active-model-summary', model ? model.name + ' · ' + model.adapter : 'No active model yet.');
  $('training-plan').replaceChildren();
  if (S.plan) {
    $('training-plan').append(planTable(S.plan), node('p', {
      class: 'small',
      text: `${S.plan.train_seed_groups} training seeds · ${S.plan.validation_seed_groups} held-out seeds. ${S.plan.split}`
    }));
    const excluded = Object.entries(S.plan.excluded).filter(([, v]) => v);
    if (excluded.length) $('training-plan').append(node('p', {
      class: 'small',
      text: 'Excluded/capped: ' + excluded.map(([k, v]) => k.replaceAll('_', ' ') + ': ' + v).join('; ')
    }));
    $('approve-training').disabled = false;
    show('download-training');
    $('download-training').href = '/api/dataset/plans/' + S.plan.id + '/download';
  } else {
    $('training-plan').append(node('p', {
      text: 'Prepare a dataset to see exact class counts and the seed-separated evaluation split.'
    }));
    $('approve-training').disabled = true;
    show('download-training', false);
  }
  const host = $('model-list');
  host.replaceChildren();
  for (const m of S.boot.models) {
    const card = node('article', {
      class: 'model-card' + (m.active ? ' active' : '')
    }, node('div', {
      class: 'section-title'
    }, node('h3', {
      text: m.name
    }), node('span', {
      class: 'pill',
      text: m.active ? 'Active' : m.trained === false ? 'Framework' : 'Saved'
    })), node('p', {
      class: 'small',
      text: ({
        numpy_softmax_v1: 'From-scratch feature baseline',
        rbf_svm_sequence_v1: 'Binary RBF SVM · RGB, mask and capture history',
        onnx_image_v1: 'Uploaded image-model adapter'
      })[m.adapter]
    }));
    if (m.metrics) {
      card.append(node('div', {
        class: 'metrics'
      }, ...[
        [percent(m.metrics.accuracy), 'Holdout accuracy'],
        [m.metrics.macro_f1.toFixed(3), 'Macro F1'],
        [number(m.metrics.validation_images), 'Holdout images']
      ].map(([v, t]) => node('div', {
        class: 'metric'
      }, node('strong', {
        text: v
      }), node('span', {
        text: t
      })))));
      card.append(node('p', {
        class: 'small',
        text: m.metrics.scope
      }));
      const details = node('details', {}, node('summary', {
        text: 'Per-state evaluation'
      }));
      const table = node('table', {}, node('thead', {}, node('tr', {}, ...['State', 'Precision', 'Recall', 'F1', 'n']
        .map(t => node('th', {
          text: t
        })))));
      for (const row of m.metrics.by_class) table.append(node('tr', {}, node('td', {
        text: names[row.state] || 'Not yet germinated'
      }), ...['precision', 'recall', 'f1'].map(k => node('td', {
        text: row[k].toFixed(3)
      })), node('td', {
        text: row.support
      })));
      details.append(table);
      card.append(details);
    } else card.append(node('p', {
      class: 'small',
      text: m.trained === false ? 'Upload a fitted ZIP after training this framework externally.' : 'Evaluation metadata was not supplied by this model author.'
    }));
    card.append(node('p', {
      class: 'small',
      text: m.timing_model?.available ?
        `Cohort timing baseline: ${m.timing_model.eligible_seeds} training seeds, ${m.timing_model.observed_events} observed events.` :
        m.timing_model?.reason || 'No timing model supplied.'
    }), node('div', {
      class: 'button-row'
    }, node('button', {
      class: m.active ? '' : 'primary',
      text: m.active ? 'Activated' : 'Activate model',
      disabled: m.active || m.trained === false,
      onclick: action(async () => {
        await api('/api/models/' + m.id + '/activate', {
          method: 'POST',
          body: {}
        });
        await bootstrap();
        renderModels();
        toast('Model activated. Predictions are available in seed review.');
      })
    }), node('a', {
      class: 'button',
      href: '/api/models/' + m.id + '/download',
      text: 'Export model'
    })));
    host.append(card);
  }
  if (!S.boot.models.length) host.append(node('div', {
    class: 'empty-state'
  }, node('h3', {
    text: 'Your models will appear here.'
  }), node('p', {
    text: 'Train from your reviewed images or upload your own compatible model.'
  })));
}
$('prepare-dataset').onclick = action(async () => {
  S.plan = null;
  renderModels();
  const result = await api('/api/dataset/prepare', {
    method: 'POST',
    body: {
      study_id: S.study
    }
  });
  await watchJob(result.job_id);
});
$('approve-training').onclick = () => {
  if (!S.plan) return;
  $('training-approval-summary').replaceChildren(planTable(S.plan), node('p', {
    class: 'small',
    text: `${S.plan.train_images} local training images · ${S.plan.validation_images} held-out images. Only the training subset is balanced. All hours of a seed and duplicate image content stay in one split.`
  }), node('p', {
    class: 'small',
    text: 'Training uses this reviewed snapshot. A change to images, labels or protocol requires a fresh request.'
  }));
  $('training-consent').checked = false;
  $('confirm-training').disabled = true;
  safeDialog('training-dialog');
};
$('training-consent').onchange = () => $('confirm-training').disabled = !$('training-consent').checked;
$('confirm-training').onclick = action(async () => {
  if (!S.plan || !$('training-consent').checked) return;
  const result = await api('/api/models/train', {
    method: 'POST',
    body: {
      plan_id: S.plan.id,
      approved: true
    }
  });
  $('training-dialog').close();
  await watchJob(result.job_id);
});
$('open-model-upload').onclick = () => safeDialog('model-upload-dialog');
$('model-upload-form').onsubmit = action(async e => {
  e.preventDefault();
  const uploadForm = e.currentTarget;
  const submit = uploadForm.querySelector('button[type="submit"]');
  if (submit.disabled) return;
  const form = new FormData(uploadForm);
  form.set('study_id', S.study);
  form.set('own_data_confirmed', uploadForm.elements.own_data_confirmed.checked ? 'true' : 'false');
  submit.disabled = true;
  try {
    const result = await api('/api/models/upload', {
      method: 'POST',
      body: form
    });
    uploadForm.reset();
    $('model-upload-dialog').close();
    await bootstrap();
    if (result.trained === false) {
      toast('Blank framework saved. The fitted ZIP enables predictions.');
      return;
    }
    S.readyModel = result.model_id;
    renderReadyModel(result);
    safeDialog('model-ready-dialog');
  } finally {
    submit.disabled = false;
  }
});

function renderReadyModel(result) {
  const host = $('model-ready-summary');
  host.replaceChildren(node('p', {
    text: result.name
  }));
  if (result.metrics) host.append(node('p', {
    text: `Held-out accuracy ${percent(result.metrics.accuracy)} · Macro F1 ${result.metrics.macro_f1.toFixed(3)} · ${result.metrics.validation_images} images.`
  }));
  host.append(node('p', {
    class: 'small',
    text: 'State scores are model suggestions, not a biological certification. Reviewer labels remain under your control.'
  }));
}
$('activate-ready-model').onclick = action(async () => {
  if (!S.readyModel) return;
  await api('/api/models/' + S.readyModel + '/activate', {
    method: 'POST',
    body: {}
  });
  $('model-ready-dialog').close();
  await bootstrap();
  renderModels();
  toast('Model activated. Open a seed observation to predict.');
});
$('predict-current').onclick = action(async () => {
  if (!S.review) return;
  const id = S.review.current.id;
  $('predict-current').disabled = true;
  try {
    const result = await api('/api/review/' + id + '/predict', {
      method: 'POST',
      body: {}
    });
    if (S.review?.current.id !== id) return;
    S.prediction = result;
    renderPrediction(result);
  } finally {
    $('predict-current').disabled = !activeModel();
  }
});

function renderPrediction(p) {
  if (p.adapter === 'rbf_svm_sequence_v1') {
    renderSvmPrediction(p);
    return;
  }
  const host = $('prediction-result');
  host.replaceChildren(node('p', {}, node('strong', {
    text: names[p.state]
  }), ` · ${percent(p.confidence)} model score`));
  host.append(node('div', {
    class: 'score-bars'
  }, ...stateOrder.map(s => node('div', {
    class: 'score-row'
  }, node('span', {
    text: names[s]
  }), node('div', {
    class: 'score-track'
  }, node('div', {
    class: 'score-fill',
    style: {
      width: percent(p.scores[s], 3)
    }
  })), node('span', {
    text: percent(p.scores[s])
  })))));
  host.append(node('p', {
    class: 'small',
    text: `${p.confidence_calibrated?'Calibration declared by the model author.':'Scores are uncalibrated and are not measured accuracy.'} Sample: ${p.sample_role}.`
  }));
  if (p.sample_role === 'training') host.append(node('div', {
    class: 'notice warning small',
    text: 'This image was used to train the model. Its suggestion is not a held-out evaluation result.'
  }));
  const f = p.forecast;
  const forecast = node('div', {
    class: 'forecast-result'
  });
  if (f.available) {
    forecast.append(node('strong', {
      text: f.method
    }), node('div', {
      text: f.median_hours === null ? 'Median remaining time was not reached during the observed follow-up.' :
        `Possible median remaining time: ${f.median_hours.toFixed(1)} hours.`
    }));
    if (f.lower_hours !== null && f.lower_hours !== undefined && f.upper_hours !== null && f.upper_hours !== undefined)
      forecast.append(node('div', {
        text: `25–75% timing window: ${f.lower_hours.toFixed(1)}–${f.upper_hours.toFixed(1)} hours.`
      }));
    if (f.probability_next_24h !== null && f.probability_next_24h !== undefined) forecast.append(node('div', {
      text: 'Conditional probability within 24 hours: ' + percent(f.probability_next_24h)
    }));
    forecast.append(node('p', {
      class: 'small',
      text: f.note
    }));
  } else forecast.append(node('span', {
    text: f.reason
  }));
  host.append(forecast, node('button', {
    text: 'Use this suggestion in my draft review',
    onclick: () => {
      S.draft = p.state;
      S.acceptedPrediction = true;
      S.dirty = true;
      renderStateChoices();
      toast('Suggestion selected. Save the review to confirm your judgement.');
    }
  }));
}

function renderSvmPrediction(prediction) {
  const host = $('prediction-result');
  host.replaceChildren(node('p', {}, node('strong', {text: prediction.display_label})));
  host.append(node('p', {class: 'small', text: 'Binary decision · ' + prediction.binary_label}));
  host.append(node('p', {class: 'small',
    text: [prediction.binary_reason, prediction.display_reason].filter(Boolean).join(' · ')}));
  if (Number.isFinite(prediction.germination_score)) {
    const bars = [
      ['Germinated', prediction.germination_score],
      ['Not yet germinated', 1 - prediction.germination_score]
    ].map(([label, score]) => node('div', {class: 'score-row'},
      node('span', {text: label}),
      node('div', {class: 'score-track'},
        node('div', {class: 'score-fill', style: {width: percent(score, 3)}})),
      node('span', {text: percent(score)})));
    host.append(node('div', {class: 'score-bars'}, ...bars),
      node('p', {class: 'small', text: 'Model scores · root threshold ' + percent(prediction.threshold)}));
  }
  if (Number.isFinite(prediction.four_hour_index)) {
    host.append(node('p', {class: 'small',
      text: 'Four-hour change index · ' + prediction.four_hour_index.toFixed(2)}));
  }
  if (prediction.sample_role === 'training') {
    host.append(node('div', {class: 'notice warning small', text: 'This image was used to train the model.'}));
  }
  if (prediction.state) {
    host.append(node('button', {
      text: 'Use this suggestion in my draft review',
      onclick: () => {
        S.draft = prediction.state;
        S.acceptedPrediction = true;
        S.dirty = true;
        renderStateChoices();
        toast('Suggestion selected. Save the review to confirm your judgement.');
      }
    }));
  }
}

function formatMeasure(value, spec) {
  return value === null || value === undefined || !Number.isFinite(value) ? '—' : Number(value).toLocaleString(
    undefined, {
      maximumFractionDigits: spec.digits ?? 2
    });
}

function svgNode(tag, attrs = {}, value = null) {
  const n = document.createElementNS('http://www.w3.org/2000/svg', tag);
  for (const [k, v] of Object.entries(attrs)) n.setAttribute(k, String(v));
  if (value !== null) n.textContent = value;
  return n;
}

function renderPairCharts() {
  const host = $('pair-charts');
  host.replaceChildren();
  const previous = S.review.previous,
    current = S.review.current;
  if (!previous) host.append(node('p', {
    class: 'small pair-first-note',
    text: 'This is the first available observation. Previous values are unavailable; no zero-valued earlier seed is assumed.'
  }));
  for (const metric of S.review.comparison_metrics || []) {
    const points = [metric.previous, metric.current];
    const upper = metric.maximum || Math.max(1, ...points.filter(v => v !== null).map(v => Math.abs(v))) * 1.18;
    const chart = svgNode('svg', {
      viewBox: '0 0 240 115',
      role: 'img',
      'aria-label': `${metric.label}: previous ${formatMeasure(metric.previous,metric)}, current ${formatMeasure(metric.current,metric)} ${metric.unit}`
    });
    chart.append(svgNode('line', {
      x1: 25,
      y1: 82,
      x2: 225,
      y2: 82,
      stroke: '#dce5d6'
    }));
    for (let i = 0; i < 2; i++) {
      const value = points[i],
        x = 65 + i * 100;
      if (value !== null) {
        const height = Math.max(0, value / upper * 60);
        const bar = svgNode('rect', {
          x: x - 23,
          y: 82 - height,
          width: 46,
          height,
          rx: 4,
          fill: i ? '#6f9864' : '#9baebe'
        });
        bar.append(svgNode('title', {}, `${i?'Current':'Previous'}: ${formatMeasure(value,metric)} ${metric.unit}`));
        chart.append(bar);
      }
      chart.append(svgNode('text', {
        x,
        y: value === null ? 72 : Math.max(12, 76 - value / upper * 60),
        'text-anchor': 'middle',
        'font-size': 12,
        fill: '#304d3b'
      }, formatMeasure(value, metric)));
      chart.append(svgNode('text', {
        x,
        y: 104,
        'text-anchor': 'middle',
        'font-size': 11,
        fill: '#708078'
      }, i ? 'Current' : 'Previous'));
    }
    const absolute = metric.change === null ? 'No earlier comparison' :
      `Δ ${metric.change>0?'+':''}${formatMeasure(metric.change,metric)}${metric.unit==='%'?' percentage points':metric.unit==='px'?' px':''}`;
    const relative = metric.relative_change_percent === null ? '' :
      ` · ${metric.relative_change_percent>0?'+':''}${metric.relative_change_percent.toFixed(1)}% relative`;
    host.append(node('article', {
      class: 'parameter-card'
    }, node('div', {
      class: 'parameter-title'
    }, node('strong', {
      text: metric.label
    }), node('span', {
      text: metric.unit
    })), chart, node('div', {
      class: 'parameter-delta',
      text: absolute + relative
    })));
  }
}

function lineChart(points, spec) {
  const card = node('article', {
    class: 'history-parameter'
  }, node('div', {
    class: 'parameter-title'
  }, node('strong', {
    text: spec.label
  }), node('span', {
    text: spec.unit
  })));
  const samples = points.filter(p => Number.isFinite(p[spec.id]));
  if (!samples.length) {
    card.append(node('p', {
      class: 'small',
      text: 'No valid measurements.'
    }));
    return card;
  }
  const numbers = samples.map(p => p[spec.id]),
    lo = Math.min(...numbers),
    hi = Math.max(...numbers),
    span = Math.max(hi - lo, hi === 0 ? 1 : Math.abs(hi) * .05);
  const minimum = Math.max(0, lo - span * .08),
    maximum = hi + span * .08;
  const x0 = points[0].axis_seconds,
    x1 = points[points.length - 1].axis_seconds;
  const x = p => 42 + (p.axis_seconds - x0) / Math.max(1, x1 - x0) * 270,
    y = p => 95 - (p[spec.id] - minimum) / Math.max(.001, maximum - minimum) * 74;
  const svg = svgNode('svg', {
    viewBox: '0 0 325 132',
    role: 'img',
    'aria-label': `${spec.label} over ${samples.length} observations, ${formatMeasure(lo,spec)} to ${formatMeasure(hi,spec)} ${spec.unit}`
  });
  svg.append(svgNode('line', {
    x1: 42,
    y1: 95,
    x2: 312,
    y2: 95,
    stroke: '#dce5d6'
  }), svgNode('text', {
    x: 37,
    y: 23,
    'text-anchor': 'end',
    'font-size': 9,
    fill: '#73816c'
  }, formatMeasure(maximum, spec)), svgNode('text', {
    x: 37,
    y: 98,
    'text-anchor': 'end',
    'font-size': 9,
    fill: '#73816c'
  }, formatMeasure(minimum, spec)));
  svg.append(svgNode('polyline', {
    points: samples.map(p => `${x(p)},${y(p)}`).join(' '),
    fill: 'none',
    stroke: '#6f9864',
    'stroke-width': 2
  }));
  for (const p of samples) {
    const dot = svgNode('circle', {
      cx: x(p),
      cy: y(p),
      r: 4,
      fill: 'transparent'
    });
    dot.append(svgNode('title', {}, `Day ${p.day} ${p.time}: ${formatMeasure(p[spec.id],spec)} ${spec.unit}`));
    svg.append(dot);
  }
  const selected = samples.find(p => p.axis_seconds === S.review?.current.axis_seconds);
  if (selected) {
    svg.append(svgNode('line', {
      x1: x(selected),
      x2: x(selected),
      y1: 15,
      y2: 95,
      stroke: '#355f47',
      'stroke-dasharray': '3 3'
    }), svgNode('circle', {
      cx: x(selected),
      cy: y(selected),
      r: 3,
      fill: '#285b3f'
    }));
  }
  for (const [p, anchor] of [
      [points[0], 'start'],
      [points[points.length - 1], 'end']
    ]) svg.append(svgNode('text', {
    x: x(p),
    y: 116,
    'text-anchor': anchor,
    'font-size': 9,
    fill: '#73816c'
  }, `D${p.day} ${p.time.slice(0,5)}`));
  svg.append(svgNode('text', {
    x: 42,
    y: 130,
    'font-size': 9,
    fill: '#7c8975'
  }, `${samples.length} valid observations · hover a point for values`));
  card.append(svg);
  return card;
}
const reportRequests = {};
async function loadTrayReport(trayId = null, hostId = 'overview-tray-summary') {
  const host = $(hostId);
  if (!host) return;
  const ticket = (reportRequests[hostId] || 0) + 1;
  reportRequests[hostId] = ticket;
  trayId = trayId || $('report-tray').value;
  if (!trayId) {
    host.replaceChildren(node('p', {
      class: 'small',
      text: 'Import a tray to track completion and view its overall results.'
    }));
    if (hostId === 'review-tray-summary') show(hostId, false);
    return;
  }
  const study = S.study;
  const result = await api('/api/trays/report?' + new URLSearchParams({
    study_id: study,
    tray_id: trayId
  }));
  if (ticket !== reportRequests[hostId] || study !== S.study) return;
  if (hostId === 'review-tray-summary') {
    show(hostId, result.ready);
    if (result.ready) {
      show('seed-completion-note');
      text('seed-completion-note',
        'All seeds in this tray are reviewed. Overall state and measurement charts are shown below.');
    }
  }
  renderTrayReport(host, result);
}

function renderTrayReport(host, report) {
  host.replaceChildren();
  if (!report.ready) {
    host.append(node('div', {
      class: 'completion-status'
    }, node('strong', {
      text: `${report.completed_seeds} / ${report.expected_seeds} seeds fully reviewed`
    }), node('p', {
      text: `${number(report.reviewed)} / ${number(report.observations)} imported observations reviewed. Overall charts appear after every configured seed position and imported observation is reviewed${report.conflicts?', and image conflicts are resolved':''}.`
    })));
    return;
  }
  host.append(node('div', {
    class: 'section-title'
  }, node('div', {}, node('div', {
    class: 'eyebrow',
    text: 'REVIEW COMPLETE'
  }), node('h2', {
    text: report.tray_name + ' · Overall results'
  })), node('span', {
    class: 'pill',
    text: `${report.seeds} seeds · ${number(report.observations)} reviewed observations`
  })), node('p', {
    class: 'small',
    text: report.note
  }));
  host.append(node('div', {
    class: 'final-state-counts'
  }, ...stateOrder.map(state => node('div', {
    class: 'final-state-count ' + state
  }, node('span', {
    text: names[state]
  }), node('strong', {
    text: report.latest_states[state] || 0
  })))), node('p', {
    class: 'small',
    text: 'Counts above use each seed’s latest imported observation. The timeline below uses the actual labelled seeds available at each capture time.'
  }));
  const svg = svgNode('svg', {
      viewBox: '0 0 900 180',
      role: 'img',
      'aria-label': 'Reviewer states over capture times'
    }),
    points = report.points;
  const x0 = points[0].axis_seconds,
    x1 = points[points.length - 1].axis_seconds,
    x = p => 40 + (p.axis_seconds - x0) / Math.max(1, x1 - x0) * 830,
    y = n => 135 - n / Math.max(1, report.expected_seeds) * 110;
  svg.append(svgNode('line', {
    x1: 40,
    y1: 135,
    x2: 870,
    y2: 135,
    stroke: '#dce5d6'
  }), svgNode('text', {
    x: 30,
    y: 140,
    'text-anchor': 'end',
    'font-size': 11,
    fill: '#708078'
  }, '0'), svgNode('text', {
    x: 30,
    y: 29,
    'text-anchor': 'end',
    'font-size': 11,
    fill: '#708078'
  }, report.expected_seeds));
  for (const [state, colour] of [
      ['germinated', '#4c8350'],
      ['in_progress', '#ba913d'],
      ['not_germinated', '#8b9baa']
    ]) {
    svg.append(svgNode('polyline', {
      points: points.map(p => `${x(p)},${y(p.states[state]||0)}`).join(' '),
      fill: 'none',
      stroke: colour,
      'stroke-width': 2
    }));
    for (const p of points) {
      const dot = svgNode('circle', {
        cx: x(p),
        cy: y(p.states[state] || 0),
        r: 5,
        fill: 'transparent'
      });
      dot.append(svgNode('title', {},
        `Day ${p.day} ${p.time}: ${names[state]} ${p.states[state]||0}; ${p.observed_seeds}/${report.expected_seeds} seeds captured`
        ));
      svg.append(dot);
    }
  }
  for (const [p, anchor] of [
      [points[0], 'start'],
      [points[points.length - 1], 'end']
    ]) svg.append(svgNode('text', {
    x: x(p),
    y: 160,
    'text-anchor': anchor,
    'font-size': 11,
    fill: '#708078'
  }, `Day ${p.day} ${p.time}`));
  host.append(node('h3', {
    text: 'Seed states over time'
  }), node('div', {
    class: 'report-state-legend'
  }, ...stateOrder.map(state => node('span', {
    class: state,
    text: names[state]
  }))), svg, node('h3', {
    text: 'Overall measurements across all seeds'
  }), node('p', {
    class: 'small',
    text: 'Each point is the mean of valid seed measurements at that capture time. Missing images or invalid masks do not contribute. Crop dimensions are framing measurements, and pixel area is not a calibrated physical size.'
  }));
  const charts = node('div', {
    class: 'parameter-grid overall-charts'
  });
  const means = points.map(p => ({
    ...p,
    ...p.means
  }));
  for (const spec of report.metrics) charts.append(lineChart(means, spec));
  host.append(charts);
  if (report.invalid_measurements) host.append(node('p', {
    class: 'small',
    text: `${report.invalid_measurements} observations had invalid measurements and were excluded from measurement means; their human labels remain in the state chart.`
  }));
}
$('report-tray').onchange = action(() => loadTrayReport());

function renderDeletedTrays() {
  const host = $('deleted-trays'),
    deleted = (S.boot.deleted_trays || []).filter(t => t.study_id === S.study);
  host.replaceChildren();
  if (deleted.length) {
    host.append(node('h3', {
      text: 'Deleted tray numbers'
    }), node('p', {
      class: 'small',
      text: 'Only these IDs are retained to prevent accidental re-import. Deleted data cannot be restored here.'
    }));
    for (const tray of deleted) host.append(node('div', {
      class: 'settings-tray'
    }, node('span', {
      text: 'Tray ' + tray.tray_id
    }), node('button', {
      text: 'Allow importing again',
      onclick: action(async () => {
        await api('/api/trays/allow-import', {
          method: 'POST',
          body: {
            study_id: S.study,
            tray_id: tray.tray_id
          }
        });
        await bootstrap();
        toast('Importing is allowed again. Import the original dataset to bring its images back.');
      })
    })));
  }
  show('cleanup-warning', !!S.boot.pending_cleanup);
}
async function openDeleteTray(tray) {
  if (S.job || S.browserImport) throw Error('Finish or cancel the current job before deleting a tray.');
  if (!discard()) return;
  S.deletePreview = await api('/api/trays/delete-preview?' + new URLSearchParams({
    study_id: S.study,
    tray_id: tray.tray_id
  }));
  const p = S.deletePreview;
  text('delete-tray-title', 'Permanently delete ' + p.name + '?');
  $('delete-tray-summary').replaceChildren(node('div', {
    class: 'notice warning',
    text: `${number(p.images)} image versions · ${number(p.reviews)} saved reviews · ${number(p.seed_observations)} seed observations`
  }), node('p', {
    text: `This also removes ${p.training_plans} prepared dataset(s) and ${p.models} model(s) that used this tray, or lack recorded ownership. Their predictions and exported copies inside the workspace are removed.`
  }));
  if (p.model_names.length) $('delete-tray-summary').append(node('p', {
    class: 'small',
    text: 'Models: ' + p.model_names.join(', ')
  }));
  $('delete-tray-confirmation').value = '';
  $('confirm-delete-tray').disabled = true;
  safeDialog('delete-tray-dialog');
}
$('delete-tray-confirmation').oninput = () => $('confirm-delete-tray').disabled = $('delete-tray-confirmation').value
  .trim() !== S.deletePreview?.tray_id;

function clearAfterTrayDeletion() {
  S.reviewRequest++;
  S.tray = null;
  S.observationId = null;
  S.sequence = [];
  S.seedStats = [];
  S.review = null;
  S.prediction = null;
  S.draft = null;
  S.dirty = false;
  S.plan = null;
  S.readyModel = null;
  S.cloudPlan = null;
  S.deletePreview = null;
  S.datasetOffset = 0;
  for (const host of ['overview-tray-summary', 'review-tray-summary']) {
    reportRequests[host] = (reportRequests[host] || 0) + 1;
    $(host).replaceChildren();
  }
  for (const id of ['current-image', 'previous-image', 'day-image']) $(id).removeAttribute('src');
  for (const id of ['review-note', 'reviewer-name']) $(id).value = '';
  for (const id of ['dataset-rows', 'pair-charts', 'trend-charts', 'comparison-measures', 'prediction-result',
      'seed-position-grid', 'time-select'
    ]) $(id).replaceChildren();
  localStorage.removeItem('barley-review-selection');
}
$('delete-tray-form').onsubmit = action(async event => {
  event.preventDefault();
  if (!S.deletePreview) return;
  $('confirm-delete-tray').disabled = true;
  try {
    const p = S.deletePreview,
      result = await api('/api/trays/delete', {
        method: 'POST',
        body: {
          study_id: S.study,
          tray_id: p.tray_id,
          confirmation: $('delete-tray-confirmation').value,
          revision: p.revision
        }
      });
    $('delete-tray-dialog').close();
    clearAfterTrayDeletion();
    await bootstrap();
    await loadSummary();
    await navigate('settings');
    persist();
    toast(result.cleanup.complete ? 'Tray deleted permanently from the local app. Cloud originals are kept.' :
      result.cleanup.message, !result.cleanup.complete);
  } finally {
    $('confirm-delete-tray').disabled = false;
  }
});
$('finish-cleanup').onclick = action(async () => {
  const result = await api('/api/cleanup/finish', {
    method: 'POST',
    body: {}
  });
  await bootstrap();
  toast(result.complete ? 'Local deletion cleanup finished.' : result.message, !result.complete);
});

window.addEventListener('beforeunload', e => {
  if (S.dirty) {
    e.preventDefault();
    e.returnValue = '';
  }
});
(async () => {
  try {
    await bootstrap();
    await loadSummary();
    const initial = location.hash.slice(1) || 'overview';
    await navigate(initial);
  } catch (e) {
    toast(e.message, true);
  }
})();
