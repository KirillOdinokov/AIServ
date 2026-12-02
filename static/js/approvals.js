(function () {
  const $ = (id) => document.getElementById(id);

  function esc(s) {
    return String(s == null ? '' : s)
      .replace(/&/g, '&amp;').replace(/</g, '&lt;').replace(/>/g, '&gt;')
      .replace(/"/g, '&quot;');
  }
  function fmtDate(ts) {
    if (!ts) return '—';
    const d = new Date(ts * 1000);
    return d.toLocaleDateString('ru-RU') + ' ' + d.toLocaleTimeString('ru-RU', { hour: '2-digit', minute: '2-digit' });
  }
  function statusLabel(s) {
    return {
      pending_approval: 'Ждёт визирования', queued: 'В очереди', running: 'Генерация',
      done: 'Готово', error: 'Ошибка', rejected: 'Отклонено', cancelled: 'Отменено',
    }[s] || s;
  }
  function badge(s) {
    const cls = s === 'done' ? 'bg-green-lt' : s === 'error' || s === 'rejected' ? 'bg-red-lt'
      : s === 'pending_approval' ? 'bg-orange-lt' : 'bg-blue-lt';
    return '<span class="badge ' + cls + '">' + esc(statusLabel(s)) + '</span>';
  }
  function modeLabel(m) {
    return { text: 'Текст', batch: 'Массово', upscale: 'Upscale', reference: 'Референс', storage: 'Склад', search: 'Поиск' }[m] || m;
  }

  function renderPending(jobs) {
    const box = $('pendingList');
    $('pendingCount').textContent = jobs.length ? 'Заявок: ' + jobs.length : '';
    if (!jobs.length) {
      box.innerHTML = '<div class="text-secondary">Нет заявок на визирование.</div>';
      return;
    }
    box.innerHTML = jobs.map(job => {
      const prompts = (job.items || []).map((it, i) =>
        '<div class="mb-2"><div class="text-secondary small">#' + (i + 1) + (it.title ? ' · ' + esc(it.title) : '') + '</div>' +
        '<pre class="mb-0 p-2 bg-light rounded" style="white-space:pre-wrap;max-height:180px;overflow:auto;">' + esc(it.prompt) + '</pre></div>'
      ).join('');
      return '<div class="border rounded p-3 mb-3" data-approval="' + esc(job.id) + '">' +
        '<div class="d-flex flex-wrap justify-content-between gap-2 mb-2">' +
        '<div><span class="fw-bold">' + esc(job.id) + '</span> · ' + esc(modeLabel(job.mode)) +
        ' · кадров: ' + job.frames + (job.credits ? ' · ≈ ' + job.credits + ' кред.' : '') + '</div>' +
        '<div class="text-secondary small">' + fmtDate(job.created_at) + '</div></div>' +
        prompts +
        '<div class="d-flex justify-content-end gap-2 mt-3">' +
        '<button class="btn btn-sm btn-outline-danger" data-reject="' + esc(job.id) + '">Отклонить</button>' +
        '<button class="btn btn-sm btn-success" data-accept="' + esc(job.id) + '">Принять</button>' +
        '</div></div>';
    }).join('');
  }

  function renderRecent(jobs) {
    const body = $('recentBody');
    if (!jobs.length) {
      body.innerHTML = '<tr><td colspan="6" class="text-secondary text-center py-4">Пока нет запросов</td></tr>';
      return;
    }
    body.innerHTML = jobs.map(job => {
      const prompt = (job.items || []).map(x => x.prompt).join(' / ');
      const models = (job.models || []).join(', ');
      return '<tr><td class="text-secondary">' + fmtDate(job.created_at) + '</td>' +
        '<td>' + esc(modeLabel(job.mode)) + '</td>' +
        '<td class="text-secondary">' + esc(models) + '</td>' +
        '<td>' + job.frames + '</td><td>' + badge(job.status) + '</td>' +
        '<td class="text-secondary" style="max-width:420px;white-space:nowrap;overflow:hidden;text-overflow:ellipsis;" title="' + esc(prompt) + '">' + esc(prompt) + '</td></tr>';
    }).join('');
  }

  async function load() {
    try {
      const data = await (await fetch('/api/approvals')).json();
      renderPending(data.pending || []);
      renderRecent(data.recent || []);
    } catch (e) {
      $('pendingList').innerHTML = '<div class="text-danger">Не удалось загрузить заявки</div>';
    }
  }

  $('pendingList').addEventListener('click', async (e) => {
    const accept = e.target.closest('[data-accept]');
    const reject = e.target.closest('[data-reject]');
    if (!accept && !reject) return;
    const id = (accept || reject).dataset.accept || (accept || reject).dataset.reject;
    const action = accept ? 'approve' : 'reject';
    if (action === 'reject' && !confirm('Отклонить заявку ' + id + '?')) return;
    if (action === 'approve' && !confirm('Принять заявку ' + id + ' и запустить генерацию?')) return;
    const btn = accept || reject;
    btn.disabled = true;
    btn.textContent = '…';
    try {
      const r = await fetch('/api/approvals/' + encodeURIComponent(id) + '/' + action, { method: 'POST' });
      if (!r.ok) throw new Error(await r.text());
      await load();
    } catch (err) {
      alert('Ошибка: ' + err.message);
      btn.disabled = false;
      btn.textContent = action === 'approve' ? 'Принять' : 'Отклонить';
    }
  });

  $('btnApprovalsRefresh').addEventListener('click', load);
  load();
})();
