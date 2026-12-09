const $ = (selector, root = document) => root.querySelector(selector);
const $$ = (selector, root = document) => [...root.querySelectorAll(selector)];
const notificationStorageKey = 'auto-chaoxing-seen-items';
const reviewNotificationStorageKey = 'auto-chaoxing-seen-quiz-reviews';
let savedNotificationIds = {};
try { savedNotificationIds = JSON.parse(localStorage.getItem(notificationStorageKey) || '{}') || {}; } catch { savedNotificationIds = {}; }
let seenQuizReviews = [];
try { const saved = JSON.parse(localStorage.getItem(reviewNotificationStorageKey) || '[]'); if (Array.isArray(saved)) seenQuizReviews = saved; } catch { /* Keep notifications available for this page session. */ }
const state = { status: {}, account: {}, settings: {}, courses: [], activities: [], homework: [], quizzes: [], logs: [], currentView: 'overview', signFilter: 'all', activeHomework: null, activeQuiz: null, activeSign: null, qrStream: null, qrScanTimer: null, confirmAction: null, seenItems: { activities: Array.isArray(savedNotificationIds.activities) ? savedNotificationIds.activities : null, homework: Array.isArray(savedNotificationIds.homework) ? savedNotificationIds.homework : null, quizzes: Array.isArray(savedNotificationIds.quizzes) ? savedNotificationIds.quizzes : null }, notificationQueue: [] };
const titles = { overview: '学习总览', courses: '我的课程', signs: '签到记录', homework: '作业管理', quizzes: '课堂练习', settings: '偏好设置', logs: '运行日志' };
const escapeHtml = (value) => String(value ?? '').replace(/[&<>"']/g, (c) => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[c]));

function manualVerificationRequired(detail = {}) {
  const message = String(detail.message || '');
  return Boolean(detail.requires_captcha || detail.blocks_automation)
    || ['环境异常', '重新进入签到页', '滑块', '验证码', '安全验证'].some((keyword) => message.includes(keyword));
}

function needsManualVerificationFor(detail = {}) {
  return manualVerificationRequired(detail);
}

function faceVerificationRequired(detail = {}) {
  return Boolean(detail.requires_face);
}

function officialSignUrl(activity) {
  const query = new URLSearchParams({
    courseId: activity.course_id,
    classId: activity.class_id,
    activePrimaryId: activity.active_id,
    general: '1',
    sys: '1',
    ls: '1',
    appType: '15',
    ut: 's',
  });
  return `https://mobilelearn.chaoxing.com/newsign/preSign?${query.toString()}`;
}

function manualVerificationUrl(activity) {
  return `https://passport2.chaoxing.com/mlogin?fid=&t=mobile&refer=${encodeURIComponent(officialSignUrl(activity))}`;
}

async function openManualSignWindow(activeId, trigger) {
  const original = trigger?.innerHTML;
  if (trigger) {
    trigger.disabled = true;
    trigger.textContent = '正在处理…';
  }
  try {
    const result = await api(`/activities/${activeId}/open-mobile-window`, { method: 'POST' });
    if (result.status === 'success') {
      toast('人脸＋滑块签到已自动完成');
    } else if (result.status === 'blocked') {
      toast(result.message || '学习通风控拦截，请稍后重试', true);
    } else if (result.status === 'captcha_required') {
      toast('已通过人脸校验，请在弹出的窗口中拖动滑块完成签到');
    } else {
      toast('已打开固定尺寸的学习通签到窗口');
    }
  } catch (error) {
    toast(error.message, true);
  } finally {
    if (trigger) {
      trigger.disabled = false;
      trigger.innerHTML = original;
    }
  }
}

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

function showNotifications() {
  $('#notification-list').innerHTML = state.notificationQueue.map((item) => `<li><strong>${escapeHtml(item.kind)}</strong><span>${escapeHtml(item.title)}</span>${item.course ? `<small>${escapeHtml(item.course)}</small>` : ''}</li>`).join('');
  $('#notification-count').textContent = `${state.notificationQueue.length} 项提醒`;
  openModal('notification-modal');
}

function notifyNewItems(kind, items, enabled) {
  const ids = items.map((item) => String(item.id));
  const previous = state.seenItems[kind];
  const fresh = previous === null ? [] : items.filter((item) => !previous.includes(String(item.id)));
  state.seenItems[kind] = ids;
  try { localStorage.setItem(notificationStorageKey, JSON.stringify(state.seenItems)); } catch { /* Notifications still work for this page session. */ }
  if (!enabled || !fresh.length) return;
  const labels = { activities: '新签到', homework: '新作业', quizzes: '新课堂练习' };
  state.notificationQueue.push(...fresh.map((item) => ({
    kind: labels[kind],
    title: item.title || (kind === 'activities' ? item.kind : '未命名'),
    course: item.course_id ? `课程 ${item.course_id}` : '',
  })));
  showNotifications();
}

function notifyQuizReviews(items) {
  const notices = [];
  for (const quiz of items) {
    if (quiz.status !== 'pending') continue;
    const detail = JSON.parse(quiz.detail || '{}');
    if (!detail.ai_review_required || !detail.ai_review_notice) continue;
    const noticeId = `${quiz.id}:${detail.ai_review_notice}`;
    if (seenQuizReviews.includes(noticeId)) continue;
    seenQuizReviews.push(noticeId);
    const questions = detail.ai_review_questions || [];
    notices.push({ kind: 'AI 草稿需要核对', title: quiz.title || '课堂练习', course: questions.length ? `第 ${questions.join('、')} 题需要核对，未自动提交` : '题目未读取完整，未自动提交' });
  }
  if (!notices.length) return;
  seenQuizReviews = seenQuizReviews.slice(-200);
  try { localStorage.setItem(reviewNotificationStorageKey, JSON.stringify(seenQuizReviews)); } catch { /* Avoid repeated notifications in this session. */ }
  state.notificationQueue.push(...notices);
  showNotifications();
}

async function refresh(quiet = false, notifyNew = false) {
  try {
    const [status, account, settings] = await Promise.all([api('/status'), api('/account'), api('/settings')]);
    Object.assign(state, { status, account, settings });
    renderStatus();
    if (!quiet) await Promise.all([loadCourses(), loadActivities(notifyNew), loadHomework(notifyNew), loadQuizzes(notifyNew), loadLogs()]);
    else await Promise.all([loadActivities(true), loadHomework(true), loadQuizzes(true)]);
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

async function loadCourses() { state.courses = await api('/courses'); renderCourses(); renderSigns(); }
async function loadActivities(notify = false) { state.activities = await api('/activities'); notifyNewItems('activities', state.activities, notify); renderSigns(); }
async function loadHomework(notify = false) { state.homework = await api('/homework'); notifyNewItems('homework', state.homework, notify); renderHomework(); }
async function loadQuizzes(notify = false) { state.quizzes = await api('/quizzes'); notifyNewItems('quizzes', state.quizzes, notify); notifyQuizReviews(state.quizzes); renderQuizzes(); }
async function loadLogs() { state.logs = await api('/logs'); renderLogs(); }

function renderQuestionAnswers(detail, answers = {}) {
  const items = Array.isArray(detail.question_items) ? detail.question_items : [];
  const list = $('#question-answer-list');
  const legacy = $('#legacy-answer-field');
  if (!items.length) {
    list.innerHTML = '';
    list.style.display = 'none';
    legacy.style.display = 'flex';
    $('#detail-content').style.display = 'block';
    return;
  }
  legacy.style.display = 'none';
  $('#detail-content').style.display = 'none';
  list.style.display = 'grid';
  list.innerHTML = items.map((item) => {
    const type = Number(item.type);
    const objective = [0, 1, 2, 3, 16].includes(type);
    const options = (item.options || []).map((option) => `<li><strong>${escapeHtml(option.name || '')}</strong>${escapeHtml(option.content || '')}</li>`).join('');
    const value = answers[String(item.number)] || '';
    const control = objective
      ? `<input data-question-answer="${item.number}" value="${escapeHtml(value)}" placeholder="${type === 1 ? '例如：ABC' : type === 3 || type === 16 ? '请输入：正确 或 错误' : type === 2 ? '请输入填空答案' : '请输入选项字母'}">`
      : `<textarea data-question-answer="${item.number}" rows="4" placeholder="请输入这道题的完整答案">${escapeHtml(value)}</textarea>`;
    return `<article class="question-answer-card"><div class="question-meta"><span>第 ${item.number} 题</span><strong>${escapeHtml(item.type_label || '其他题型')}</strong></div><div class="question-prompt">${escapeHtml(item.content || '未读取到题干')}</div>${options ? `<ul class="question-options">${options}</ul>` : ''}<label class="question-answer-field">答案${control}</label></article>`;
  }).join('');
}

function collectQuestionAnswers() {
  const answers = {};
  $$('[data-question-answer]').forEach((input) => {
    const value = input.value.trim();
    if (value) answers[input.dataset.questionAnswer] = value;
  });
  return answers;
}

function fillQuestionAnswers(answers = {}) {
  $$('[data-question-answer]').forEach((input) => {
    input.value = answers[String(input.dataset.questionAnswer)] || '';
  });
}

function updateSubmitButton() {
  const button = $('#submit-answers');
  if (!button) return;
  const homeworkReady = Boolean(
    state.activeHomework
    && Array.isArray(state.homeworkDetail?.question_items)
    && state.homeworkDetail.question_items.length
    && !state.homeworkDetail.requires_full_load
  );
  const enabled = homeworkReady || Boolean(state.activeQuiz && state.settings.allow_quiz_submit);
  button.hidden = !enabled;
  button.textContent = '提交到学习通';
}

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
    const course = state.courses.find((entry) => String(entry.course_id) === String(item.course_id) && String(entry.class_id) === String(item.class_id));
    const courseName = course?.name?.trim() || '未知课程';
    const needsParameters = [2, 5].includes(Number(detail.other_id));
    const needsGestureReview = Number(detail.other_id) === 3;
    const needsFaceVerification = faceVerificationRequired(detail);
    const needsManualVerification = needsManualVerificationFor(detail);
    const primaryAction = item.status !== 'success'
      ? `<button class="btn btn-light" data-sign="${escapeHtml(item.active_id)}">${needsParameters ? '填写签到参数' : needsGestureReview ? '提交手势签到' : item.status === 'failed' ? '重试签到' : '立即签到'}</button>`
      : '';
    const manualAction = needsManualVerification
      ? `<button class="btn btn-accent manual-sign-link" type="button" data-manual-verify="${escapeHtml(item.active_id)}" title="打开学习通官方签到页，由你本人完成验证">人工验证 ↗</button>`
      : needsFaceVerification
      ? '<span class="btn btn-light" title="人脸签到会自动使用账号里已采集的人脸照片换取凭据，无需摄像头">自动人脸签到</span>'
      : '';
    const checkAction = needsManualVerification
      ? `<button class="btn btn-light" data-check-sign="${escapeHtml(item.active_id)}">检查结果</button>`
      : '';
    const action = item.status === 'success'
      ? '<span class="table-sub">无需操作</span>'
      : `<div class="table-actions">${primaryAction}${manualAction}${checkAction}</div>`;
    return `<tr><td><div class="table-title">${escapeHtml(item.title)}</div><div class="table-sub">${formatTime(item.created_at)}</div></td><td>${escapeHtml(courseName)}</td><td>${escapeHtml(item.kind)}</td><td><span class="status-badge ${item.status}">${labels[item.status] || item.status}</span>${detail.message ? `<div class="table-sub">${escapeHtml(detail.message)}</div>` : ''}</td><td>${action}</td></tr>`;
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
    const review = quiz.status === 'pending' && detail.ai_review_required ? '<p>AI 草稿需要核对，未自动提交</p>' : '';
    return `<article class="homework-card"><span class="work-icon">✓</span><div class="work-main"><h3>${escapeHtml(quiz.title)}</h3><p>课程 ${escapeHtml(quiz.course_id)} · ${kind} · ${formatTime(quiz.created_at)} 发现</p>${review}</div><span class="work-deadline">${escapeHtml(quiz.deadline || '待核对截止时间')}</span><span class="status-badge ${quiz.status === 'submitted' ? 'success' : 'pending'}">${quiz.status === 'submitted' ? '已完成' : detail.ai_review_required ? '需核对' : '待完成'}</span><button class="btn btn-light" data-quiz="${quiz.id}">查看题目</button></article>`;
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

const automationPresets = {
  recommended: {
    auto_sign: false, require_sign_approval: true, auto_homework: true, auto_quiz: true,
    auto_answer: true, allow_quiz_submit: false, auto_quiz_submit: false,
  },
  'hands-off': {
    auto_sign: true, require_sign_approval: false, auto_homework: true, auto_quiz: true,
    auto_answer: true, allow_quiz_submit: true, auto_quiz_submit: true,
  },
};

function applyAutomationPreset(name) {
  const preset = automationPresets[name];
  if (!preset) return;
  const form = $('#settings-form');
  for (const [key, value] of Object.entries(preset)) {
    const input = form.elements.namedItem(key);
    if (input) input.checked = value;
  }
  $('#save-state').textContent = '方案已填入，请保存';
  toast(name === 'hands-off' ? '省心模式已填入，请确认后保存' : '推荐模式已填入，请确认后保存');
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
  try { const result = await api('/scan', { method: 'POST' }); toast(`扫描完成：${result.new_signs} 个签到，${result.new_homework} 个作业，${result.new_quizzes} 个练习`); await refresh(false, true); }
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
  const needsSignCode = [3, 5].includes(otherId);
  $('#sign-code-field').style.display = needsSignCode ? 'flex' : 'none';
  $('#sign-code-label').textContent = otherId === 3 ? '手势轨迹编码' : '签到码';
  form.sign_code.placeholder = otherId === 3 ? '例如：12369（1→2→3→6→9）' : '请输入老师公布的签到码';
  $('#sign-enc-field').style.display = otherId === 2 ? 'flex' : 'none';
  form.sign_code.required = needsSignCode;
  form.enc.required = otherId === 2;
  $('#sign-location-toggle').style.display = [2, 3, 4, 5].includes(otherId) ? 'flex' : 'none';
  $('#sign-use-location').checked = otherId === 4 || Boolean(detail.requires_location);
  $('#sign-use-location').disabled = otherId === 4;
  const savedLat = Number(state.settings.latitude);
  const savedLon = Number(state.settings.longitude);
  form.latitude.value = savedLat >= 0 ? state.settings.latitude : (detected.latitude ?? detected.lat ?? '');
  form.longitude.value = savedLon >= 0 ? state.settings.longitude : (detected.longitude ?? detected.lng ?? detected.lon ?? '');
  form.address.value = state.settings.address || detected.address || detected.location || detected.locationName || '';
  $('#sign-manual-link').href = manualVerificationUrl(activity);
  $('#sign-manual-link').dataset.manualVerify = activity.active_id;
  $('#sign-manual-link').hidden = !needsManualVerificationFor(detail);
  stopQrCamera();
  $('#sign-qr-status').textContent = '优先使用摄像头直接扫码；视频只在本机处理，不会上传或保存。';
  $('#sign-qr-status').classList.remove('warning');
  updateSignLocationState();
  const help = {
    0: '普通签到：确认后直接提交。',
    2: detail.requires_location ? '二维码签到＋位置：请识别二维码，并确认位置坐标在老师设置的范围内。' : '二维码签到：请识别二维码或粘贴二维码链接；如果老师同时限制位置，请勾选“同时使用位置”。',
    3: detail.requires_location ? '手势签到＋位置：请输入九宫格手势轨迹编码，例如 12369；确认后会连同下方位置一起提交。' : '手势签到：请输入九宫格手势轨迹编码，例如 12369，然后确认提交。',
    4: '位置签到：将使用下方地址和坐标提交，请确认处于老师设置的范围内。',
    5: detail.requires_location ? '签到码＋位置：请输入老师公布的签到码，并确认位置坐标。' : '签到码签到：请输入老师公布的签到码；如果同时限制位置，请勾选“同时使用位置”。',
  };
  $('#sign-help').textContent = help[otherId] || '请确认当前签到信息后提交。';
  if (manualVerificationRequired(detail)) {
    $('#sign-help').textContent = '该活动开启了防作弊或滑块验证，学习通会拒绝网页端的自动提交。请点击“人工验证”打开官方签到页，由你本人完成滑块后签到。';
  } else if (faceVerificationRequired(detail)) {
    $('#sign-help').textContent = '本次签到要求人脸＋滑块校验。点击“人工验证”会打开官方签到页并自动注入人脸凭据（无需摄像头），随后自动解滑块完成签到；前提是账号此前在学习通 App 里完成过人脸采集。';
  }
  openModal('sign-modal');
}

$('#sign-table').addEventListener('click', (event) => {
  const manualLink = event.target.closest('.manual-sign-link');
  if (manualLink) {
    event.preventDefault();
    openManualSignWindow(manualLink.dataset.manualVerify, manualLink);
    return;
  }
  const checkButton = event.target.closest('[data-check-sign]');
  if (checkButton) {
    checkButton.disabled = true;
    api(`/activities/${checkButton.dataset.checkSign}/check-sign-status`, { method: 'POST' })
      .then(async (result) => { toast(result.message); await loadActivities(); await refresh(true); })
      .catch((error) => toast(error.message, true))
      .finally(() => { checkButton.disabled = false; });
    return;
  }
  const button = event.target.closest('[data-sign]'); if (!button) return;
  const activity = state.activities.find((item) => item.active_id === button.dataset.sign);
  if (activity) openSignModal(activity);
});
$('#sign-manual-link').addEventListener('click', (event) => {
  event.preventDefault();
  openManualSignWindow(event.currentTarget.dataset.manualVerify, event.currentTarget);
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

function stopQrCamera() {
  if (state.qrScanTimer) clearTimeout(state.qrScanTimer);
  state.qrScanTimer = null;
  if (state.qrStream) state.qrStream.getTracks().forEach((track) => track.stop());
  state.qrStream = null;
  const video = $('#sign-camera-video');
  if (video) video.srcObject = null;
  const panel = $('#sign-camera-panel');
  if (panel) panel.hidden = true;
  const start = $('#sign-camera-start');
  const stop = $('#sign-camera-stop');
  if (start) start.hidden = false;
  if (stop) stop.hidden = true;
}

function useQrResult(data) {
  if (!data.enc) throw new Error('二维码中缺少 enc 参数');
  $('#sign-enc').value = data.enc;
  state.qrActiveId = data.active_id;
  const mismatch = data.active_id && String(data.active_id) !== String(state.activeSign.active_id);
  $('#sign-qr-status').textContent = mismatch
    ? `识别到的活动 ${data.active_id} 与当前活动不一致，请重新扫描。`
    : '二维码识别成功，已填入 enc 参数。';
  $('#sign-qr-status').classList.toggle('warning', Boolean(mismatch));
  stopQrCamera();
}

async function scanCameraFrame() {
  const video = $('#sign-camera-video');
  if (!state.qrStream || !video || video.readyState < HTMLMediaElement.HAVE_CURRENT_DATA) {
    state.qrScanTimer = setTimeout(scanCameraFrame, 180);
    return;
  }
  try {
    let raw = '';
    if ('BarcodeDetector' in window) {
      try {
        state.qrDetector ||= new window.BarcodeDetector({ formats: ['qr_code'] });
        const codes = await state.qrDetector.detect(video);
        raw = codes[0]?.rawValue || '';
      } catch { /* Fall back to the bundled local decoder when native QR detection is unavailable. */ }
    }
    if (!raw) {
      const canvas = scanCameraFrame.canvas ||= document.createElement('canvas');
      const scale = Math.min(1, 1280 / Math.max(video.videoWidth, video.videoHeight));
      canvas.width = Math.max(1, Math.round(video.videoWidth * scale));
      canvas.height = Math.max(1, Math.round(video.videoHeight * scale));
      const context = canvas.getContext('2d', { willReadFrequently: true });
      context.drawImage(video, 0, 0, canvas.width, canvas.height);
      const frame = context.getImageData(0, 0, canvas.width, canvas.height);
      raw = window.jsQR(frame.data, frame.width, frame.height, { inversionAttempts: 'attemptBoth' })?.data || '';
    }
    if (raw) {
      try { useQrResult(parseQrText(raw)); }
      catch (error) { $('#sign-qr-status').textContent = error.message; $('#sign-qr-status').classList.add('warning'); }
      return;
    }
  } catch (error) {
    $('#sign-qr-status').textContent = `摄像头扫码失败：${error.message || '请检查摄像头权限'}`;
    $('#sign-qr-status').classList.add('warning');
    stopQrCamera();
    return;
  }
  state.qrScanTimer = setTimeout(scanCameraFrame, 180);
}

$('#sign-camera-start').addEventListener('click', async () => {
  const button = $('#sign-camera-start');
  button.disabled = true;
  $('#sign-qr-status').textContent = '正在请求摄像头权限…';
  try {
    if (!navigator.mediaDevices?.getUserMedia) throw new Error('当前浏览器或页面不支持摄像头，请使用 localhost / HTTPS 的现代浏览器。');
    state.qrStream = await navigator.mediaDevices.getUserMedia({ video: { facingMode: { ideal: 'environment' } }, audio: false });
    const video = $('#sign-camera-video');
    video.srcObject = state.qrStream;
    $('#sign-camera-panel').hidden = false;
    button.hidden = true;
    $('#sign-camera-stop').hidden = false;
    $('#sign-qr-status').textContent = '摄像头已开启，请将学习通二维码对准取景框。视频只在本机处理。';
    scanCameraFrame();
  } catch (error) {
    stopQrCamera();
    $('#sign-qr-status').textContent = error.name === 'NotAllowedError'
      ? '摄像头权限未开启，请在浏览器地址栏允许摄像头后重试。'
      : `无法开启摄像头：${error.message || '请检查摄像头是否可用'}`;
    $('#sign-qr-status').classList.add('warning');
  } finally { button.disabled = false; }
});
$('#sign-camera-stop').addEventListener('click', () => {
  stopQrCamera();
  $('#sign-qr-status').textContent = '摄像头已关闭。视频只在本机处理，不会上传或保存。';
});
$('#sign-modal').addEventListener('close', stopQrCamera);

$('#sign-use-location').addEventListener('change', updateSignLocationState);
$('#sign-enc').addEventListener('input', () => {
  state.qrActiveId = '';
  $('#sign-qr-status').textContent = '优先使用摄像头直接扫码；视频只在本机处理，不会上传或保存。';
  $('#sign-qr-status').classList.remove('warning');
});
$('#sign-qr-decode').addEventListener('click', async () => {
  const file = $('#sign-qr-file').files[0];
  const button = $('#sign-qr-decode');
  button.disabled = true; button.textContent = '正在识别…';
  try {
    useQrResult(await decodeQrImage(file));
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
  } catch (error) {
    if (manualVerificationRequired({ message: error.message })) {
      $('#sign-manual-link').hidden = false;
      $('#sign-help').textContent = '学习通要求人工完成安全验证。请点击“人工验证”，首次使用先登录学习通，登录后在官方页面拖动滑块并完成位置签到。';
    }
    toast(error.message, true);
  }
  finally { button.disabled = false; }
});

$('#sync-homework').addEventListener('click', async (event) => {
  const button = event.currentTarget; button.disabled = true; button.textContent = '正在扫描…';
  try { await api('/scan', { method: 'POST' }); await refresh(false, true); toast('作业清单已刷新'); }
  catch (error) { toast(error.message, true); }
  finally { button.disabled = false; button.innerHTML = '↻ 刷新作业'; }
});
$('#sync-quizzes').addEventListener('click', async (event) => {
  const button = event.currentTarget; button.disabled = true; button.textContent = '正在扫描…';
  try { await api('/scan', { method: 'POST' }); await refresh(false, true); toast('课堂练习清单已刷新'); }
  catch (error) { toast(error.message, true); }
  finally { button.disabled = false; button.innerHTML = '↻ 刷新练习'; }
});
$('#homework-list').addEventListener('click', async (event) => {
  const button = event.target.closest('[data-work]'); if (!button) return;
  state.activeHomework = Number(button.dataset.work); state.activeQuiz = null;
  state.homeworkDetail = null;
  const work = state.homework.find((item) => item.id === state.activeHomework);
  $('#detail-kind').textContent = '作业详情';
  $('#detail-title').textContent = work.title;
  $('#platform-link').href = work.url || 'https://mobile.chaoxing.com/';
  $('#detail-content').textContent = '正在读取题目…';
  $('#homework-load-all').hidden = true;
  $('#question-answer-list').innerHTML = '';
  $('#question-answer-list').style.display = 'none';
  $('#legacy-answer-field').style.display = 'flex';
  $('#answer-editor').value = '';
  $('#submit-answers').hidden = true;
  openModal('detail-modal'); button.disabled = true;
  try {
    const detail = await api(`/homework/${work.id}/detail`, { method: 'POST' });
    state.homeworkDetail = detail;
    $('#detail-content').textContent = detail.text || '未读取到题目文本，请打开学习通查看。';
    const history = await api(`/homework/${work.id}/answers`);
    const payload = history.length ? JSON.parse(history[0].payload) : {};
    renderQuestionAnswers(detail, payload);
    updateSubmitButton();
    $('#homework-load-all').hidden = !detail.requires_full_load;
    if (detail.requires_full_load) {
      $('#homework-load-all-note').textContent = `目前已读取 ${detail.question_items?.length || 0} / ${detail.question_count} 题。点击重试补齐后续题目。`;
    }
    if (!Array.isArray(detail.question_items) || !detail.question_items.length) {
      $('#answer-editor').value = Object.entries(payload).map(([key, value]) => `${key} = ${value}`).join('\n');
    }
  } catch (error) { $('#detail-content').textContent = error.message; }
  finally { button.disabled = false; }
});
$('#load-all-homework-questions').addEventListener('click', () => {
  const button = $('#load-all-homework-questions');
  const localAnswers = collectQuestionAnswers();
  button.disabled = true; button.textContent = '正在读取…';
  api(`/homework/${state.activeHomework}/detail/load-all`, { method: 'POST' }).then((detail) => {
    state.homeworkDetail = detail;
    $('#detail-content').textContent = detail.text || '未读取到题目文本，请打开学习通查看。';
    renderQuestionAnswers(detail, localAnswers);
    updateSubmitButton();
    $('#homework-load-all').hidden = !detail.requires_full_load;
    if (detail.requires_full_load) {
      $('#homework-load-all-note').textContent = `目前已读取 ${detail.question_items?.length || 0} / ${detail.question_count} 题。点击重试补齐后续题目。`;
      button.textContent = '重试读取剩余题目';
    } else {
      button.textContent = '读取剩余题目';
      toast(`已读取全部 ${detail.question_items?.length || 0} 道题目`);
    }
  }).catch((error) => {
    toast(error.message, true);
    button.textContent = '重试读取剩余题目';
  }).finally(() => { button.disabled = false; });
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
  $('#homework-load-all').hidden = true;
  $('#question-answer-list').innerHTML = '';
  $('#question-answer-list').style.display = 'none';
  $('#legacy-answer-field').style.display = 'none';
  $('#answer-editor').value = '';
  updateSubmitButton();
  openModal('detail-modal'); button.disabled = true;
  try {
    const detail = await api(`/quizzes/${quiz.id}/detail`, { method: 'POST' });
    if (detail.url) $('#platform-link').href = detail.url;
    const history = await api(`/quizzes/${quiz.id}/answers`);
    const payload = history.length ? JSON.parse(history[0].payload) : {};
    renderQuestionAnswers(detail, payload);
    $('#detail-content').textContent = detail.text || '未读取到题目文本，请打开学习通查看。';
    updateSubmitButton();
  } catch (error) { $('#detail-content').textContent = error.message; }
  finally { button.disabled = false; }
});
$('#generate-answers').addEventListener('click', async () => {
  const button = $('#generate-answers');
  const quizId = state.activeQuiz;
  if (!quizId && state.homeworkDetail?.requires_full_load) {
    toast('请先读取全部作业题目，再生成整份草稿', true);
    return;
  }
  const provider = state.settings.ai_provider === 'anthropic' ? 'Anthropic' : '配置的 AI 接口';
  askConfirm('使用 AI 生成答案草稿', `题目内容将发送给${provider}，可能产生费用。生成的答案需要人工核对，不会自动提交。`, async () => {
    button.disabled = true; button.textContent = '正在生成…';
    try {
      const path = quizId ? `/quizzes/${quizId}/generate` : `/homework/${state.activeHomework}/generate`;
      const result = await api(path, { method: 'POST' });
      if (quizId && result.answers) fillQuestionAnswers(result.answers);
      else if (result.answers && Object.keys(result.answers).length) fillQuestionAnswers(result.answers);
      else $('#answer-editor').value = result.draft;
      toast('AI 答案草稿已生成并保存，请核对');
    } catch (error) { toast(error.message, true); }
    finally { button.disabled = false; button.textContent = 'AI 生成草稿'; }
  });
});
$('#save-answers').addEventListener('click', async () => {
  const quizId = state.activeQuiz;
  const structured = $$('[data-question-answer]').length > 0;
  const answers = structured ? collectQuestionAnswers() : {};
  if (!structured) for (const line of $('#answer-editor').value.split('\n')) {
    const match = line.match(/^\s*([^=]+?)\s*=\s*(.+)$/); if (match) answers[match[1].trim()] = match[2].trim();
  }
  if (!Object.keys(answers).length) { toast('请至少填写一道题的答案', true); return; }
  const path = quizId ? `/quizzes/${quizId}/answers` : `/homework/${state.activeHomework}/answers`;
  try { await api(path, { method: 'POST', body: JSON.stringify({ answers }) }); toast('答案草稿已保存到本机'); closeModal('detail-modal'); }
  catch (error) { toast(error.message, true); }
});

$('#submit-answers').addEventListener('click', () => {
  const quizId = state.activeQuiz;
  const homeworkId = state.activeHomework;
  if (!quizId && !homeworkId) return;
  const detail = quizId
    ? JSON.parse((state.quizzes.find((item) => item.id === quizId) || {}).detail || '{}')
    : (state.homeworkDetail || {});
  const items = Array.isArray(detail.question_items) ? detail.question_items : $$('[data-question-answer]').map((input) => ({ number: input.dataset.questionAnswer }));
  const answers = collectQuestionAnswers();
  const missing = items.filter((item) => !String(answers[String(item.number)] || '').trim()).map((item) => item.number);
  if (missing.length) { toast(`请先填写第 ${missing.join('、')} 题`, true); return; }
  const isHomework = Boolean(homeworkId);
  askConfirm(isHomework ? '提交作业' : '提交课堂小测', '答案将提交到学习通。提交后可能影响成绩，确定继续吗？', async () => {
    const button = $('#submit-answers');
    button.disabled = true; button.textContent = '正在提交…';
    try {
      const path = isHomework ? `/homework/${homeworkId}/submit` : `/quizzes/${quizId}/submit`;
      await api(path, { method: 'POST', body: JSON.stringify({ answers }) });
      toast(isHomework ? '作业已提交到学习通' : '课堂小测已提交到学习通');
      closeModal('detail-modal');
      if (isHomework) await loadHomework(); else await loadQuizzes();
      renderStatus();
    } catch (error) { toast(error.message, true); }
    finally { button.disabled = false; button.textContent = '提交到学习通'; }
  });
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
$$('[data-automation-preset]').forEach((button) => button.addEventListener('click', () => applyAutomationPreset(button.dataset.automationPreset)));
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
function closeNotifications() { state.notificationQueue = []; closeModal('notification-modal'); }
$('#notification-close').addEventListener('click', closeNotifications);
$('#notification-ok').addEventListener('click', closeNotifications);
$('#notification-modal').addEventListener('close', () => { state.notificationQueue = []; });
$$('[data-close]').forEach((button) => button.addEventListener('click', () => closeModal(button.dataset.close)));
$$('dialog').forEach((dialog) => dialog.addEventListener('click', (event) => { if (event.target === dialog) { const rect = dialog.getBoundingClientRect(); if (event.clientX < rect.left || event.clientX > rect.right || event.clientY < rect.top || event.clientY > rect.bottom) dialog.close(); } }));

$('#today').textContent = new Date().toLocaleDateString('zh-CN', { year: 'numeric', month: 'long', day: 'numeric', weekday: 'long' });
refresh();
setInterval(() => { if (!document.hidden) refresh(true); }, 20000);
