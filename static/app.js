const $ = (selector, root = document) => root.querySelector(selector);
const $$ = (selector, root = document) => [...root.querySelectorAll(selector)];
const state = { status: {}, account: {}, settings: {}, courses: [], activities: [], homework: [], quizzes: [], logs: [], currentView: 'overview', signFilter: 'all', activeHomework: null, activeQuiz: null, activeSign: null, confirmAction: null };
const titles = { overview: '学习总览', courses: '我的课程', signs: '签到记录', homework: '作业管理', quizzes: '课堂练习', settings: '偏好设置', logs: '运行日志' };
const escapeHtml = (value) => String(value ?? '').replace(/[&<>"']/g, (c) => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[c]));

async function api(path, options = {}) {
  const response = await fetch('/api' + path, { ...options, headers: { 'Content-Type': 'application/json', ...(options.headers || {}) } });
  const data = await response.json().catch(() => ({}));
  if (!response.ok) throw new Error(data.detail || `请求失败（${response.status}）`);
  return data;
}

function toast(message, error = false) {
  const el = $('#toast');
  el.textContent = message;
  el.className = 'toast show' + (error ? ' error' : '');
  clearTimeout(toast.timer);
  toast.timer = setTimeout(() => el.className = 'toast', 3200);
}

function showView(view) {
  state.currentView = view;
  $$('.view').forEach((el) => el.classList.toggle('active', el.id === 'view-' + view));
  $$('.nav-item').forEach((el) => el.classList.toggle('active', el.dataset.view === view));
  $('#breadcrumb').textContent = titles[view];
  $('#sidebar').classList.remove('open');
  if (view === 'settings') fillSettings();
  if (view === 'logs') loadLogs();
  if (view === 'courses') renderCourses();
  if (view === 'signs') renderSigns();
  if (view === 'homework') renderHomework();
  if (view === 'quizzes') renderQuizzes();
}

function openModal(id) { const modal = $('#' + id); if (!modal.open) modal.showModal(); }
function closeModal(id) { $('#' + id).close(); }
function askConfirm(title, copy, action) {
  $('#confirm-title').textContent = title;
  $('#confirm-copy').textContent = copy;
  state.confirmAction = action;
  openModal('confirm-modal');
}

async function refresh(quiet = false) {
  try {
    const [status, account, settings] = await Promise.all([api('/status'), api('/account'), api('/settings')]);
    Object.assign(state, { status, account, settings });
    renderStatus();
    if (!quiet) await Promise.all([loadCourses(), loadActivities(), loadHomework(), loadQuizzes(), loadLogs()]);
  } catch (error) { if (!quiet) toast(error.message, true); }
}

function renderStatus() {
  const s = state.status, a = state.account;
  $('#metric-signs').textContent = s.activities?.pending || 0;
  $('#metric-homework').textContent = s.homework_pending || 0;
  $('#sign-count').textContent = s.activities?.total || 0;
  $('#work-count').textContent = s.homework_pending || 0;
  $('#quiz-count').textContent = s.quiz_pending || 0;
  $('#monitor-pill').classList.toggle('running', s.running);
  $('#monitor-label').textContent = s.running ? `监控运行中 · ${state.settings.poll_interval || 60}s` : '监控未启动';
  $('#sync-time').textContent = s.last_sync ? '上次同步 ' + formatTime(s.last_sync) : '尚未同步';
  $('#account-name').textContent = a.name || (a.configured ? '账号已保存' : '连接学习通');
  $('#account-state').textContent = a.authenticated ? '已登录 · 点击管理' : (a.configured ? '等待重新登录' : '点击保存账号');
  $('#avatar').textContent = a.name ? a.name.slice(0, 1) : '登';
  const connected = a.authenticated;
  $('#hero-status').textContent = s.running ? '自动监控中' : connected ? '账号已连接' : '等待连接';
  $('#hero-title').innerHTML = s.running ? '后台正在巡视，<br>你只管专心学习。' : '让学习通<br>不再错过任何提醒。';
  $('#hero-copy').textContent = s.running
    ? `已连接 ${s.course_count || 0} 门课程，正在检查签到、作业与课堂练习。${s.last_error ? ' 最近一次检查有异常，请查看运行日志。' : ' 一切正常。'}`
    : '保存账号并启动监控，系统会自动检查签到活动、待完成作业与课堂练习。';
  $('#hero-connect').textContent = connected ? '重新连接账号' : '连接学习通';
  $('#hero-start').innerHTML = s.running ? '暂停自动监控 <span>Ⅱ</span>' : '启动自动监控 <span>→</span>';
  const steps = { account: connected, courses: (s.course_count || 0) > 0, monitor: s.running };
  $$('#checklist li').forEach((li) => {
    const done = steps[li.dataset.step];
    li.classList.toggle('done', done);
    $('.check-dot', li).textContent = done ? '✓' : li.dataset.step === 'account' ? '1' : li.dataset.step === 'courses' ? '2' : '3';
  });
  $('#settings-account').innerHTML = a.configured
    ? `<strong>${escapeHtml(a.name || '学习通账号')}</strong><small>${escapeHtml(a.username)} · ${a.authenticated ? '已连接' : '待重新登录'}</small>`
    : '<strong>尚未保存账号</strong><small>保存后可自动登录</small>';
}

async function loadCourses() { state.courses = await api('/courses'); renderCourses(); }
async function loadActivities() { state.activities = await api('/activities'); renderSigns(); }
async function loadHomework() { state.homework = await api('/homework'); renderHomework(); }
async function loadQuizzes() { state.quizzes = await api('/quizzes'); renderQuizzes(); }
async function loadLogs() { state.logs = await api('/logs'); renderLogs(); }

function formatTime(value) {
  if (!value) return '—';
  const raw = String(value).replace(' ', 'T');
  const date = new Date(/(Z|[+-]\d{2}:?\d{2})$/.test(raw) ? raw : raw + 'Z');
  return Number.isNaN(date.getTime()) ? String(value) : date.toLocaleString('zh-CN', { month: '2-digit', day: '2-digit', hour: '2-digit', minute: '2-digit', hour12: false });
}

function renderCourses() {
  const query = ($('#course-search').value || '').toLowerCase();
  const courses = state.courses.filter((course) => course.name.toLowerCase().includes(query));
  $('#course-count').textContent = `${courses.length} 门课程`;
  $('#course-grid').innerHTML = courses.length ? courses.map((course, index) => `
    <article class="course-card ${course.enabled ? '' : 'disabled'}">
      <div class="course-top"><span class="course-icon">▤</span><label class="switch"><input type="checkbox" data-course="${course.id}" aria-label="监控${escapeHtml(course.name)}" ${course.enabled ? 'checked' : ''}><span></span></label></div>
      <h3>${escapeHtml(course.name)}</h3><p>${escapeHtml(course.teacher || '教师信息未提供')}</p>
      <div class="course-bottom"><span>${course.enabled ? '参与自动监控' : '已暂停监控'}</span><span>课程 ${String(index + 1).padStart(2, '0')}</span></div>
    </article>`).join('') : '<div class="empty-state panel">没有匹配的课程，试试其他关键词。</div>';
}

function renderSigns() {
  const items = state.activities.filter((item) => state.signFilter === 'all' || item.status === state.signFilter);
  const labels = { pending: '待处理', success: '已成功', failed: '失败' };
  $('#sign-table').innerHTML = items.map((item) => {
    const detail = JSON.parse(item.detail || '{}');
    const needsParameters = [2, 5].includes(Number(detail.other_id));
    const needsGestureReview = Number(detail.other_id) === 3;
    const action = item.status !== 'success'
      ? `<button class="btn btn-light" data-sign="${escapeHtml(item.active_id)}">${needsParameters ? '填写签到参数' : needsGestureReview ? '提交手势签到' : item.status === 'failed' ? '重试签到' : '立即签到'}</button>`
      : '<span class="table-sub">无需操作</span>';
    return `<tr><td><div class="table-title">${escapeHtml(item.title)}</div><div class="table-sub">${formatTime(item.created_at)}</div></td><td>${escapeHtml(item.course_id)}</td><td>${escapeHtml(item.kind)}</td><td><span class="status-badge ${item.status}">${labels[item.status] || item.status}</span>${detail.message ? `<div class="table-sub">${escapeHtml(detail.message)}</div>` : ''}</td><td>${action}</td></tr>`;
  }).join('');
  $('#sign-empty').style.display = items.length ? 'none' : 'block';
}

function renderHomework() {
  $('#homework-list').innerHTML = state.homework.length ? state.homework.map((work) =>
    `<article class="homework-card"><span class="work-icon">✎</span><div class="work-main"><h3>${escapeHtml(work.title)}</h3><p>课程 ${escapeHtml(work.course_id)} · ${formatTime(work.created_at)} 发现</p></div><span class="work-deadline">${escapeHtml(work.deadline || '待核对截止时间')}</span><span class="status-badge ${work.status === 'submitted' ? 'success' : 'pending'}">${work.status === 'submitted' ? '已提交' : '待完成'}</span><button class="btn btn-light" data-work="${work.id}">查看题目</button></article>`).join('') : '<div class="empty-state panel">暂无作业记录，扫描课程后会自动汇总。</div>';
}

function renderQuizzes() {
  $('#quiz-list').innerHTML = state.quizzes.length ? state.quizzes.map((quiz) => {
    const detail = JSON.parse(quiz.detail || '{}');
    const kind = detail.kind === '随堂练习' ? '随堂练习' : '课堂小测';
    return `<article class="homework-card"><span class="work-icon">✓</span><div class="work-main"><h3>${escapeHtml(quiz.title)}</h3><p>课程 ${escapeHtml(quiz.course_id)} · ${kind} · ${formatTime(quiz.created_at)} 发现</p></div><span class="work-deadline">${escapeHtml(quiz.deadline || '待核对截止时间')}</span><span class="status-badge ${quiz.status === 'submitted' ? 'success' : 'pending'}">${quiz.status === 'submitted' ? '已完成' : '待完成'}</span><button class="btn btn-light" data-quiz="${quiz.id}">查看题目</button></article>`;
  }).join('') : '<div class="empty-state panel">暂无课堂练习，扫描课程后会自动汇总。</div>';
}

function renderLogs() {
  $('#log-list').innerHTML = state.logs.length ? state.logs.map((item) => `<div class="log-item"><span class="log-time">${formatTime(item.created_at)}</span><span class="log-level ${item.level}">${escapeHtml(item.level)}</span><span class="log-message">${escapeHtml(item.message)}</span></div>`).join('') : '<div class="empty-state">暂无日志。</div>';
  const timeline = $('#timeline');
  timeline.innerHTML = state.logs.length ? state.logs.slice(0, 5).map((item) => `<div class="timeline-item"><span class="timeline-dot ${item.level === 'WARNING' ? 'warning' : item.level === 'INFO' ? 'success' : ''}"></span><div><strong>${escapeHtml(item.message)}</strong><small>${formatTime(item.created_at)}</small></div></div>`).join('') : '<div class="empty-state">连接账号后，这里会显示实时学习动态。</div>';
}

function fillSettings() {
  const form = $('#settings-form');
  for (const [key, value] of Object.entries(state.settings)) {
    const input = form.elements.namedItem(key);
    if (!input) continue;
    if (input.type === 'checkbox') input.checked = Boolean(value);
    else input.value = value;
  }
  $('#save-state').textContent = '设置已加载';
}

async function toggleMonitor() {
  try {
    if (!state.account.authenticated) { openModal('account-modal'); return; }
    await api(state.status.running ? '/monitor/stop' : '/monitor/start', { method: 'POST' });
    toast(state.status.running ? '监控已暂停' : '自动监控已启动');
    await refresh(true);
  } catch (error) { toast(error.message, true); }
}

$$('.nav-item, [data-view]').forEach((button) => button.addEventListener('click', (event) => { event.preventDefault(); showView(button.dataset.view); }));
$('#menu-btn').addEventListener('click', () => $('#sidebar').classList.toggle('open'));
$('#account-chip').addEventListener('click', () => openModal('account-modal'));
$('#hero-connect').addEventListener('click', () => openModal('account-modal'));
$('#hero-start').addEventListener('click', toggleMonitor);
$('#open-course-settings').addEventListener('click', () => showView('courses'));
$('#scan-btn').addEventListener('click', async () => {
  if (!state.account.authenticated) { openModal('account-modal'); return; }
  const button = $('#scan-btn'); button.disabled = true; button.textContent = '正在扫描…';
  try { const result = await api('/scan', { method: 'POST' }); toast(`扫描完成：${result.new_signs} 个签到，${result.new_homework} 个作业，${result.new_quizzes} 个练习`); await refresh(); }
  catch (error) { toast(error.message, true); }
  finally { button.disabled = false; button.innerHTML = '<span>↻</span>立即扫描'; }
});

$('#account-form').addEventListener('submit', async (event) => {
  event.preventDefault();
  const form = event.currentTarget;
  const button = $('button[type=submit]', form);
  button.disabled = true; button.textContent = '正在连接学习通…'; $('#account-error').textContent = '';
  try {
    await api('/account', { method: 'POST', body: JSON.stringify({ username: form.username.value.trim(), password: form.password.value }) });
    form.password.value = ''; closeModal('account-modal'); toast('账号已加密保存并登录');
    await refresh();
  } catch (error) { $('#account-error').textContent = error.message; }
  finally { button.disabled = false; button.textContent = '加密保存并登录'; }
});

$('#sync-courses').addEventListener('click', async (event) => {
  const button = event.currentTarget; button.disabled = true;
  try { const courses = await api('/courses/sync', { method: 'POST' }); toast(`已同步 ${courses.length} 门课程`); await refresh(true); }
  catch (error) { toast(error.message, true); }
  finally { button.disabled = false; }
});
$('#course-search').addEventListener('input', renderCourses);
$('#course-grid').addEventListener('change', async (event) => {
  const id = event.target.dataset.course; if (!id) return;
  try { await api('/courses/' + id, { method: 'PATCH', body: JSON.stringify({ enabled: event.target.checked }) }); await loadCourses(); }
  catch (error) { toast(error.message, true); event.target.checked = !event.target.checked; }
});

$('#sign-filters').addEventListener('click', (event) => {
  const button = event.target.closest('[data-filter]'); if (!button) return;
  state.signFilter = button.dataset.filter;
  $$('.filter-chip').forEach((el) => el.classList.toggle('active', el === button));
  renderSigns();
});
function updateSignLocationState() {
  const checked = $('#sign-use-location').checked;
  $('#sign-location-fields').classList.toggle('disabled', !checked);
  $$('#sign-location-fields input').forEach((input) => { input.disabled = !checked; });
}

function openSignModal(activity) {
  const form = $('#sign-form');
  const detail = JSON.parse(activity.detail || '{}');
  const otherId = Number(detail.other_id);
  const detected = detail.location || {};
  state.activeSign = activity;
  state.qrActiveId = '';
  form.reset();
  $('#sign-title').textContent = activity.title;
  $('#sign-code-field').style.display = otherId === 5 ? 'flex' : 'none';
  $('#sign-enc-field').style.display = otherId === 2 ? 'flex' : 'none';
  form.sign_code.required = otherId === 5;
  form.enc.required = otherId === 2;
  $('#sign-location-toggle').style.display = [2, 3, 4, 5].includes(otherId) ? 'flex' : 'none';
  $('#sign-use-location').checked = otherId === 4 || Boolean(detail.requires_location);
  $('#sign-use-location').disabled = otherId === 4;
  const savedLat = Number(state.settings.latitude);
  const savedLon = Number(state.settings.longitude);
  form.latitude.value = savedLat >= 0 ? state.settings.latitude : (detected.latitude ?? detected.lat ?? '');
  form.longitude.value = savedLon >= 0 ? state.settings.longitude : (detected.longitude ?? detected.lng ?? detected.lon ?? '');
  form.address.value = state.settings.address || detected.address || detected.location || detected.locationName || '';
  $('#sign-qr-status').textContent = '识别结果只在本机处理，不会保存图片。';
  $('#sign-qr-status').classList.remove('warning');
  updateSignLocationState();
  const help = {
    0: '普通签到：确认后直接提交。',
    2: detail.requires_location ? '二维码签到＋位置：请识别二维码，并确认位置坐标在老师设置的范围内。' : '二维码签到：请识别二维码或粘贴二维码链接；如果老师同时限制位置，请勾选“同时使用位置”。',
    3: detail.requires_location ? '手势签到＋位置：系统自动获取平台手势令牌并校验，无需输入手势轨迹；确认后会连同下方位置一起提交。' : '手势签到：系统自动获取平台手势令牌并校验，无需输入手势轨迹；请确认后提交。',
    4: '位置签到：将使用下方地址和坐标提交，请确认处于老师设置的范围内。',
    5: detail.requires_location ? '签到码＋位置：请输入老师公布的签到码，并确认位置坐标。' : '签到码签到：请输入老师公布的签到码；如果同时限制位置，请勾选“同时使用位置”。',
  };
  $('#sign-help').textContent = help[otherId] || '请确认当前签到信息后提交。';
  openModal('sign-modal');
}

$('#sign-table').addEventListener('click', (event) => {
  const button = event.target.closest('[data-sign]'); if (!button) return;
  const activity = state.activities.find((item) => item.active_id === button.dataset.sign);
  if (activity) openSignModal(activity);
});
function parseQrText(value) {
  let raw = String(value || '').trim();
  if (raw.startsWith('{')) {
    try { const payload = JSON.parse(raw); raw = String(payload.url || payload.link || payload.qrUrl || payload.enc || '').trim(); }
    catch { return { enc: '', active_id: '' }; }
  }
  const urlMatch = raw.match(/https?:\/\/[^\s"'<>]+/);
  const candidate = urlMatch ? urlMatch[0] : raw;
  if (/enc=|activeId=/.test(candidate) || candidate.startsWith('id=')) {
    const queryText = candidate.includes('?') ? candidate.split('?')[1] : candidate;
    const params = new URLSearchParams(queryText.split('#')[0]);
    return { enc: params.get('enc') || '', active_id: params.get('activeId') || params.get('id') || '' };
  }
  return { enc: candidate, active_id: '' };
}

async function decodeQrImage(file) {
  if (!file) throw new Error('请先选择二维码图片');
  if (file.size > 5 * 1024 * 1024) throw new Error('二维码图片不能超过 5 MB');
  const bitmap = await createImageBitmap(file);
  const scale = Math.min(1, 1600 / Math.max(bitmap.width, bitmap.height));
  const canvas = document.createElement('canvas');
  canvas.width = Math.max(1, Math.round(bitmap.width * scale));
  canvas.height = Math.max(1, Math.round(bitmap.height * scale));
  const context = canvas.getContext('2d', { willReadFrequently: true });
  context.drawImage(bitmap, 0, 0, canvas.width, canvas.height);
  bitmap.close();
  const image = context.getImageData(0, 0, canvas.width, canvas.height);
  const result = window.jsQR(image.data, image.width, image.height, { inversionAttempts: 'attemptBoth' });
  if (!result) throw new Error('没有识别到二维码，请裁剪图片后重试');
  return parseQrText(result.data);
}

$('#sign-use-location').addEventListener('change', updateSignLocationState);
$('#sign-enc').addEventListener('input', () => {
  state.qrActiveId = '';
  $('#sign-qr-status').textContent = '识别结果只在本机处理，不会保存图片。';
  $('#sign-qr-status').classList.remove('warning');
});
$('#sign-qr-decode').addEventListener('click', async () => {
  const file = $('#sign-qr-file').files[0];
  const button = $('#sign-qr-decode');
  button.disabled = true; button.textContent = '正在识别…';
  try {
    const data = await decodeQrImage(file);
    if (!data.enc) throw new Error('二维码中缺少 enc 参数');
    $('#sign-enc').value = data.enc;
    state.qrActiveId = data.active_id;
    const mismatch = data.active_id && String(data.active_id) !== String(state.activeSign.active_id);
    $('#sign-qr-status').textContent = mismatch ? `识别到的活动 ${data.active_id} 与当前活动不一致，请重新识别。` : '二维码识别成功，已填入 enc 参数。';
    $('#sign-qr-status').classList.toggle('warning', Boolean(mismatch));
  } catch (error) { toast(error.message, true); }
  finally { button.disabled = false; button.textContent = '识别二维码'; }
});
$('#sign-form').addEventListener('submit', async (event) => {
  event.preventDefault();
  const form = event.currentTarget;
  const button = $('button[type=submit]', form);
  if (state.qrActiveId && String(state.qrActiveId) !== String(state.activeSign.active_id)) {
    toast('二维码与当前签到活动不一致', true); return;
  }
  const useLocation = $('#sign-use-location').checked && $('#sign-location-toggle').style.display !== 'none';
  const numberOrNull = (value) => value === '' ? null : Number(value);
  button.disabled = true;
  try {
    const result = await api(`/activities/${state.activeSign.active_id}/sign`, {
      method: 'POST',
      body: JSON.stringify({
        sign_code: form.sign_code.value.trim(),
        enc: form.enc.value.trim(),
        use_location: useLocation,
        latitude: useLocation ? numberOrNull(form.latitude.value) : null,
        longitude: useLocation ? numberOrNull(form.longitude.value) : null,
        address: useLocation ? form.address.value.trim() : null,
      }),
    });
    toast(result.message); closeModal('sign-modal'); await loadActivities(); await refresh(true);
  } catch (error) { toast(error.message, true); }
  finally { button.disabled = false; }
});

$('#sync-homework').addEventListener('click', async (event) => {
  const button = event.currentTarget; button.disabled = true; button.textContent = '正在扫描…';
  try { await api('/scan', { method: 'POST' }); await refresh(); toast('作业清单已刷新'); }
  catch (error) { toast(error.message, true); }
  finally { button.disabled = false; button.innerHTML = '↻ 刷新作业'; }
});
$('#sync-quizzes').addEventListener('click', async (event) => {
  const button = event.currentTarget; button.disabled = true; button.textContent = '正在扫描…';
  try { await api('/scan', { method: 'POST' }); await refresh(); toast('课堂练习清单已刷新'); }
  catch (error) { toast(error.message, true); }
  finally { button.disabled = false; button.innerHTML = '↻ 刷新练习'; }
});
$('#homework-list').addEventListener('click', async (event) => {
  const button = event.target.closest('[data-work]'); if (!button) return;
  state.activeHomework = Number(button.dataset.work); state.activeQuiz = null;
  const work = state.homework.find((item) => item.id === state.activeHomework);
  $('#detail-kind').textContent = '作业详情';
  $('#detail-title').textContent = work.title;
  $('#platform-link').href = work.url || 'https://mobile.chaoxing.com/';
  $('#detail-content').textContent = '正在读取题目…';
  $('#answer-editor').value = '';
  openModal('detail-modal'); button.disabled = true;
  try {
    const detail = await api(`/homework/${work.id}/detail`, { method: 'POST' });
    $('#detail-content').textContent = detail.text || '未读取到题目文本，请打开学习通查看。';
    const history = await api(`/homework/${work.id}/answers`);
    if (history.length) { const payload = JSON.parse(history[0].payload); $('#answer-editor').value = Object.entries(payload).map(([key, value]) => `${key} = ${value}`).join('\n'); }
  } catch (error) { $('#detail-content').textContent = error.message; }
  finally { button.disabled = false; }
});
$('#quiz-list').addEventListener('click', async (event) => {
  const button = event.target.closest('[data-quiz]'); if (!button) return;
  state.activeQuiz = Number(button.dataset.quiz); state.activeHomework = null;
  const quiz = state.quizzes.find((item) => item.id === state.activeQuiz);
  const quizDetail = JSON.parse(quiz.detail || '{}');
  $('#detail-kind').textContent = quizDetail.kind === '随堂练习' ? '随堂练习' : '课堂小测';
  $('#detail-title').textContent = quiz.title;
  $('#platform-link').href = quiz.url || 'https://mobile.chaoxing.com/';
  $('#detail-content').textContent = '正在读取题目…';
  $('#answer-editor').value = '';
  openModal('detail-modal'); button.disabled = true;
  try {
    const detail = await api(`/quizzes/${quiz.id}/detail`, { method: 'POST' });
    $('#detail-content').textContent = detail.text || '未读取到题目文本，请打开学习通查看。';
    const history = await api(`/quizzes/${quiz.id}/answers`);
    if (history.length) { const payload = JSON.parse(history[0].payload); $('#answer-editor').value = Object.entries(payload).map(([key, value]) => `${key} = ${value}`).join('\n'); }
  } catch (error) { $('#detail-content').textContent = error.message; }
  finally { button.disabled = false; }
});
$('#generate-answers').addEventListener('click', async () => {
  const button = $('#generate-answers');
  const quizId = state.activeQuiz;
  askConfirm('使用 AI 生成答案草稿', '题目内容将发送给 Claude API，并可能产生费用。生成的答案需要人工核对，不会自动提交。', async () => {
    button.disabled = true; button.textContent = '正在生成…';
    try {
      const path = quizId ? `/quizzes/${quizId}/generate` : `/homework/${state.activeHomework}/generate`;
      const result = await api(path, { method: 'POST' });
      $('#answer-editor').value = result.draft;
      toast('AI 答案草稿已生成并保存，请核对');
    } catch (error) { toast(error.message, true); }
    finally { button.disabled = false; button.textContent = 'AI 生成草稿'; }
  });
});
$('#save-answers').addEventListener('click', async () => {
  const answers = {};
  for (const line of $('#answer-editor').value.split('\n')) {
    const match = line.match(/^\s*([^=]+?)\s*=\s*(.+)$/); if (match) answers[match[1].trim()] = match[2].trim();
  }
  if (!Object.keys(answers).length) { toast('请按“题目编号 = 答案”的格式填写', true); return; }
  const quizId = state.activeQuiz;
  const path = quizId ? `/quizzes/${quizId}/answers` : `/homework/${state.activeHomework}/answers`;
  try { await api(path, { method: 'POST', body: JSON.stringify({ answers }) }); toast('答案草稿已保存到本机'); closeModal('detail-modal'); }
  catch (error) { toast(error.message, true); }
});

$('#settings-form').addEventListener('submit', async (event) => {
  event.preventDefault();
  const values = {};
  for (const element of event.currentTarget.elements) {
    if (!element.name) continue;
    values[element.name] = element.type === 'checkbox' ? element.checked : (element.type === 'number' ? Number(element.value) : element.value);
  }
  try { state.settings = await api('/settings', { method: 'PUT', body: JSON.stringify(values) }); $('#save-state').textContent = '已保存'; toast('设置已保存'); renderStatus(); }
  catch (error) { toast(error.message, true); }
});
$('#settings-form').addEventListener('input', () => $('#save-state').textContent = '有未保存的修改');
$('#change-account').addEventListener('click', () => openModal('account-modal'));
$('#remove-account').addEventListener('click', () => askConfirm('移除本机账号', '这会删除加密凭据、课程、签到、作业和练习记录，且无法撤销。确定继续吗？', async () => {
  try { await api('/account', { method: 'DELETE' }); toast('本机账号与记录已移除'); await refresh(); }
  catch (error) { toast(error.message, true); }
}));
$('#refresh-logs').addEventListener('click', loadLogs);
$('#confirm-cancel').addEventListener('click', () => closeModal('confirm-modal'));
$('#confirm-ok').addEventListener('click', async () => {
  const action = state.confirmAction; closeModal('confirm-modal');
  if (action) { $('#confirm-ok').disabled = true; try { await action(); } finally { $('#confirm-ok').disabled = false; } }
});
$$('[data-close]').forEach((button) => button.addEventListener('click', () => closeModal(button.dataset.close)));
$$('dialog').forEach((dialog) => dialog.addEventListener('click', (event) => { if (event.target === dialog) { const rect = dialog.getBoundingClientRect(); if (event.clientX < rect.left || event.clientX > rect.right || event.clientY < rect.top || event.clientY > rect.bottom) dialog.close(); } }));

$('#today').textContent = new Date().toLocaleDateString('zh-CN', { year: 'numeric', month: 'long', day: 'numeric', weekday: 'long' });
refresh();
setInterval(() => { if (!document.hidden) refresh(true); }, 20000);
