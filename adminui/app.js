/**
 * PyFlask 管理控制台前端（原生 JS 单页应用，零构建步骤）
 *
 * 约束与设计：
 * - CSP 为 script-src 'self'：本文件是唯一的脚本来源，index.html 零内联脚本；
 * - hash 路由（#/overview 等）：服务端只服务前缀页面与静态资源，不产生服务端路径；
 * - 认证：X-AUTH-TOKEN 头；token 存 sessionStorage（关标签页即失效——运维控制台
 *   默认取更安全的存储，取舍见 docs/admin-ui.md）；
 * - 所有动态内容经 esc() 转义后插入 DOM（XSS 防护）；权限的最终判定在服务端
 *   （require_perm），前端菜单裁剪只是体验优化；
 * - 数据接口统一响应 {code, msg, data}：code=0 成功；401 由 api() 统一处理
 *   （清会话 + 跳登录页）。
 */
'use strict';

(() => {
    const API = '/api/v1';
    const TOKEN_KEY = 'pyflask_admin_token';
    const ROUTES = ['overview', 'tasks', 'audit', 'api-keys', 'rbac'];

    const state = {
        token: sessionStorage.getItem(TOKEN_KEY) || '',
        user: null,        // {uid, username, roles: [], permissions: []}
        modules: {},       // overview.modules（导航与视图裁剪依据）
        overview: null,    // 最近一次 overview 数据
    };

    // ==================== 工具 ====================

    function esc(value) {
        return String(value === null || value === undefined ? '' : value)
            .replace(/[&<>"']/g, (c) => ({
                '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;',
            }[c]));
    }

    function fmtTime(iso) {
        if (!iso) return '-';
        return String(iso).replace('T', ' ').slice(0, 19);
    }

    function fmtDuration(seconds) {
        if (seconds === null || seconds === undefined) return '-';
        const s = Math.max(0, Math.floor(Number(seconds)));
        const d = Math.floor(s / 86400);
        const h = Math.floor((s % 86400) / 3600);
        const m = Math.floor((s % 3600) / 60);
        if (d > 0) return `${d}天 ${h}小时 ${m}分`;
        if (h > 0) return `${h}小时 ${m}分`;
        return `${m}分 ${s % 60}秒`;
    }

    function fmtBytes(n) {
        if (n === null || n === undefined) return '-';
        return String(n);
    }

    let toastTimer = null;
    function toast(message, kind) {
        let el = document.getElementById('toast');
        if (!el) {
            el = document.createElement('div');
            el.id = 'toast';
            document.body.appendChild(el);
        }
        el.textContent = message;
        el.className = `toast toast-${kind || 'info'} show`;
        clearTimeout(toastTimer);
        toastTimer = setTimeout(() => { el.className = 'toast'; }, 3500);
    }

    // 权限通配匹配的前端近似（精确 / resource:* / *）；服务端 require_perm 是最终判定
    function hasPerm(permission) {
        const perms = (state.user && state.user.permissions) || [];
        return perms.some((granted) => {
            if (granted === '*') return true;
            if (granted === permission) return true;
            const parts = granted.split(':');
            return parts.length === 2 && parts[1] === '*'
                && permission.split(':')[0] === parts[0];
        });
    }

    function badge(ok, okText, badText) {
        if (ok === null || ok === undefined) return '<span class="badge badge-muted">-</span>';
        return ok
            ? `<span class="badge badge-ok">${esc(okText || '正常')}</span>`
            : `<span class="badge badge-error">${esc(badText || '异常')}</span>`;
    }

    // ==================== API 客户端 ====================

    async function api(path, options) {
        const opts = options || {};
        const method = opts.method || 'GET';
        let url = API + path;
        if (opts.query) {
            const qs = new URLSearchParams();
            Object.entries(opts.query).forEach(([k, v]) => {
                if (v !== null && v !== undefined && v !== '') qs.set(k, String(v));
            });
            const s = qs.toString();
            if (s) url += '?' + s;
        }
        const headers = {};
        if (state.token) headers['X-AUTH-TOKEN'] = state.token;
        if (opts.body !== null && opts.body !== undefined) {
            headers['Content-Type'] = 'application/json';
        }
        let resp;
        try {
            resp = await fetch(url, {
                method,
                headers,
                body: (opts.body !== null && opts.body !== undefined)
                    ? JSON.stringify(opts.body) : undefined,
            });
        } catch (e) {
            throw new Error('网络错误：' + ((e && e.message) || e));
        }
        let data = null;
        try { data = await resp.json(); } catch (e) { /* 非 JSON 响应 */ }
        if (resp.status === 401) {
            // Token 失效：清本地会话并跳登录页（silent 标记让调用方不再重复提示）
            clearSession();
            if (location.hash !== '#/login') location.hash = '#/login';
            const err = new Error((data && data.msg) || '未登录或 Token 已过期');
            err.silent = true;
            throw err;
        }
        if (!resp.ok || (data && typeof data.code === 'number' && data.code !== 0)) {
            const err = new Error((data && data.msg) || ('HTTP ' + resp.status));
            err.status = resp.status;
            throw err;
        }
        return (data && 'data' in data) ? data.data : null;
    }

    // ==================== 认证 ====================

    function clearSession() {
        state.token = '';
        state.user = null;
        sessionStorage.removeItem(TOKEN_KEY);
    }

    async function doLogin(username, password) {
        const data = await api('/auth/login', {
            method: 'POST', body: { username, password },
        });
        state.token = data.token;
        sessionStorage.setItem(TOKEN_KEY, data.token);
        await loadMe();
    }

    async function doRegister(username, password) {
        // 注册接口默认开放（AUTH_APIS_ENABLED=true）；RBAC 启用时首个注册用户
        // 自动成为管理员（bootstrap 语义，见 docs/rbac.md）
        await api('/auth/register', { method: 'POST', body: { username, password } });
        await doLogin(username, password);
    }

    async function loadMe() {
        state.user = await api('/auth/me');
    }

    async function loadOverview() {
        try {
            state.overview = await api('/admin/overview');
            state.modules = (state.overview && state.overview.modules) || {};
        } catch (e) {
            if (!e.silent) toast('概览加载失败：' + e.message, 'error');
        }
    }

    function logout() {
        // 尽力吊销服务端会话（失败不阻塞 UI）；随后清本地状态回登录页
        if (state.token) {
            api('/auth/logout', { method: 'POST', body: {} }).catch(() => {});
        }
        clearSession();
        location.hash = '#/login';
        render();
    }

    // ==================== 壳渲染 ====================

    const NAV_ITEMS = [
        { view: 'overview', label: '概览' },
        { view: 'tasks', label: '任务队列' },
        { view: 'audit', label: '审计日志' },
        { view: 'api-keys', label: 'API Key', module: 'api_keys', perm: 'api-key:manage' },
        { view: 'rbac', label: 'RBAC', module: 'rbac', perm: 'rbac:manage' },
    ];

    function visibleNavItems() {
        return NAV_ITEMS.filter((item) => {
            if (item.module && !state.modules[item.module]) return false;
            // RBAC 关闭时 permissions 为空列表：不隐藏入口（服务端 require_perm 兜底）；
            // RBAC 开启时按权限裁剪（admin 的 '*' 自动通过）
            if (item.perm && state.modules.rbac && !hasPerm(item.perm)) return false;
            return true;
        });
    }

    function renderShell(activeView, contentHtml) {
        const app = document.getElementById('app');
        const navHtml = visibleNavItems().map((item) =>
            `<a class="nav-item${item.view === activeView ? ' active' : ''}" ` +
            `href="#/${item.view}">${esc(item.label)}</a>`).join('');
        const user = state.user || {};
        const rolesTitle = (user.roles && user.roles.length)
            ? '角色：' + user.roles.join(', ') : '角色：-（RBAC 未启用或无角色）';
        app.innerHTML =
            '<header class="topbar">' +
                '<div class="brand">PyFlask <span>管理控制台</span></div>' +
                `<nav class="nav">${navHtml}</nav>` +
                '<div class="user-area">' +
                    `<span class="user-name" title="${esc(rolesTitle)}">${esc(user.username || '')}</span>` +
                    '<button class="btn btn-ghost" id="btn-logout" type="button">登出</button>' +
                '</div>' +
            '</header>' +
            `<main class="content" id="view">${contentHtml}</main>`;
        const btn = document.getElementById('btn-logout');
        if (btn) btn.addEventListener('click', logout);
    }

    function renderLogin(error) {
        const app = document.getElementById('app');
        app.innerHTML =
            '<div class="login-wrap"><div class="login-card">' +
                '<h1>PyFlask <span>管理控制台</span></h1>' +
                '<p class="login-sub">请登录后继续（Token 仅存于当前标签页会话）</p>' +
                (error ? `<div class="form-error">${esc(error)}</div>` : '') +
                '<form id="login-form">' +
                    '<label>用户名<input name="username" autocomplete="username" required minlength="3"></label>' +
                    '<label>密码<input name="password" type="password" autocomplete="current-password" required minlength="6"></label>' +
                    '<button class="btn btn-primary" type="submit" style="width:100%">登 录</button>' +
                '</form>' +
                '<div class="login-alt"><a href="#" id="btn-show-register">没有账号？注册一个</a></div>' +
                '<form id="register-form" class="hidden" style="margin-top:16px">' +
                    '<p class="hint">注册后自动登录。RBAC 启用时，首个注册用户自动成为管理员；' +
                    '注册接口默认开放，不需要自助注册的项目请设 AUTH_APIS_ENABLED=false。</p>' +
                    '<label>用户名<input name="username" autocomplete="username" required minlength="3"></label>' +
                    '<label>密码<input name="password" type="password" autocomplete="new-password" required minlength="6"></label>' +
                    '<button class="btn" type="submit" style="width:100%">注册并登录</button>' +
                '</form>' +
            '</div></div>';

        const loginForm = document.getElementById('login-form');
        const registerForm = document.getElementById('register-form');
        document.getElementById('btn-show-register').addEventListener('click', (e) => {
            e.preventDefault();
            loginForm.classList.add('hidden');
            registerForm.classList.remove('hidden');
        });
        loginForm.addEventListener('submit', (e) => {
            e.preventDefault();
            const fd = new FormData(loginForm);
            submitAuth(fd.get('username'), fd.get('password'), loginForm, doLogin);
        });
        registerForm.addEventListener('submit', (e) => {
            e.preventDefault();
            const fd = new FormData(registerForm);
            submitAuth(fd.get('username'), fd.get('password'), registerForm, doRegister);
        });
    }

    async function submitAuth(username, password, form, action) {
        const btn = form.querySelector('button[type=submit]');
        btn.disabled = true;
        try {
            await action(username, password);
            await loadOverview();
            const target = ROUTES.includes(location.hash.replace(/^#\/?/, ''))
                ? location.hash : '#/overview';
            location.hash = target;
            render();
        } catch (e) {
            if (!e.silent) renderLogin(e.message);
        } finally {
            btn.disabled = false;
        }
    }

    // ==================== 视图：概览 ====================

    // 加载中标记：render 会在加载期间被反复触发（hashchange/状态清空后的重渲染），
    // 没有它则"渲染→自动加载→渲染→自动加载"无限递归，瞬间发出成百上千个请求
    let overviewLoading = false;

    function unavailableCard(title, block) {
        const err = (block && block.error) ? `<div class="error">${esc(block.error)}</div>` : '';
        return `<div class="card"><h3>${esc(title)}</h3>` +
            `<div class="card-unavailable">不可用${err}</div></div>`;
    }

    function renderOverview() {
        const ov = state.overview;
        if (!ov) {
            renderShell('overview', '<div class="loading">加载中…</div>');
            if (!overviewLoading) {
                overviewLoading = true;
                loadOverview().then(() => {
                    overviewLoading = false;
                    render();
                });
            }
            return;
        }
        const m = ov.modules || {};
        const moduleBadges = [
            m.auth ? '全局认证' : '全局认证(关)',
            m.rbac ? 'RBAC' : null,
            m.api_keys ? 'API Key' : null,
            m.mqtt ? 'MQTT' : null,
            m.audit_db ? '审计落库' : '审计(日志降级)',
        ].filter(Boolean).map((t) => `<span class="badge badge-info">${esc(t)}</span>`).join(' ');

        // 健康卡片
        let healthCard;
        const h = ov.health;
        if (h && h.available) {
            healthCard = `<div class="card"><h3>服务健康</h3><dl class="kv">` +
                `<dt>状态</dt><dd>${badge(h.status === 'up', '运行中', '异常')}</dd>` +
                `<dt>数据库</dt><dd>${badge(h.db === 'ok', '正常', '异常')}</dd>` +
                `<dt>Redis</dt><dd>${badge(h.redis === 'ok', '正常', '异常')}</dd>` +
                `<dt>版本</dt><dd class="mono">${esc(h.version)}</dd>` +
                `<dt>运行时长</dt><dd>${esc(fmtDuration(h.uptime))}</dd>` +
                `</dl></div>`;
        } else {
            healthCard = unavailableCard('服务健康', h);
        }

        // 队列卡片
        let queueCard;
        const q = ov.queue;
        if (q && q.available && q.stats) {
            const s = q.stats;
            queueCard = `<div class="card"><h3>任务队列</h3><dl class="kv">` +
                `<dt>后端</dt><dd class="mono">${esc(q.backend)}</dd>` +
                `<dt>Stream</dt><dd class="mono">${esc(q.stream)}</dd>` +
                `<dt>待处理</dt><dd>${esc(s.ready)}</dd>` +
                `<dt>处理中</dt><dd>${esc(s.pending)}</dd>` +
                `<dt>延迟</dt><dd>${esc(s.delayed)}</dd>` +
                `<dt>死信</dt><dd>${Number(s.dead) > 0 ? badge(false, '', Number(s.dead) + ' 条待处理') : '0'}</dd>` +
                `</dl></div>`;
        } else {
            queueCard = unavailableCard('任务队列', q);
        }

        // 调度器卡片
        let schedCard;
        const sc = ov.scheduler;
        if (sc && sc.available) {
            const jobs = sc.jobs && Object.keys(sc.jobs).length
                ? Object.keys(sc.jobs).join(', ') : (sc.registered || []).join(', ') || '-';
            schedCard = `<div class="card"><h3>定时调度器</h3><dl class="kv">` +
                `<dt>本进程</dt><dd>${sc.running ? badge(true, '运行中', '') : '<span class="badge badge-muted">未运行</span>'}</dd>` +
                `<dt>执行模式</dt><dd>${esc(sc.mode || '-')}</dd>` +
                `<dt>已触发</dt><dd>${esc(sc.fired)}</dd>` +
                `<dt>计划</dt><dd class="details">${esc(jobs)}</dd>` +
                (sc.note ? `<dt class="details">${esc(sc.note)}</dt>` : '') +
                `</dl></div>`;
        } else {
            schedCard = unavailableCard('定时调度器', sc);
        }

        // MQTT 卡片
        let mqttCard;
        const mq = ov.mqtt;
        if (mq && mq.available) {
            const rows = Object.entries(mq)
                .filter(([k]) => k !== 'available')
                .map(([k, v]) => `<dt>${esc(k)}</dt><dd class="mono">${esc(v)}</dd>`).join('');
            mqttCard = `<div class="card"><h3>MQTT Broker</h3><dl class="kv">${rows}</dl></div>`;
        } else {
            mqttCard = unavailableCard('MQTT Broker', mq);
        }

        // 最近审计卡片
        let auditCard;
        const ra = ov.recent_audit;
        if (ra && ra.available) {
            const rows = (ra.items || []).slice(0, 10).map((it) =>
                `<tr><td class="mono">${esc(fmtTime(it.create_time))}</td>` +
                `<td class="mono">${esc(it.action)}</td>` +
                `<td>${esc(it.username || '-')}</td>` +
                `<td>${badge(it.result === 'success', '成功', it.result === 'denied' ? '拒绝' : '失败')}</td></tr>`).join('');
            auditCard = `<div class="card" style="grid-column:1/-1"><h3>最近审计事件</h3>` +
                `<div class="table-wrap"><table><thead><tr><th>时间</th><th>动作</th><th>用户</th><th>结果</th></tr></thead>` +
                `<tbody>${rows || '<tr><td colspan="4" class="empty-row">暂无审计记录</td></tr>'}</tbody></table></div></div>`;
        } else {
            auditCard = unavailableCard('最近审计事件', ra);
        }

        const html =
            `<h2 class="page-title">概览</h2>` +
            `<p class="page-sub">模块状态：${moduleBadges || '-'}　` +
            `<button class="btn btn-sm" id="btn-refresh-overview" type="button">刷新</button></p>` +
            `<div class="cards">${healthCard}${queueCard}${schedCard}${mqttCard}</div>` +
            auditCard;
        renderShell('overview', html);
        const btn = document.getElementById('btn-refresh-overview');
        if (btn) btn.addEventListener('click', async () => {
            btn.disabled = true;
            await loadOverview();
            btn.disabled = false;
            render();
        });
    }

    // ==================== 视图：任务队列 ====================

    const tasksState = { limit: 20, data: null, error: null, loading: false };

    function renderTasks() {
        const q = state.overview && state.overview.queue;
        let statsHtml = '';
        if (q && q.available && q.stats) {
            const s = q.stats;
            statsHtml = `<div class="cards"><div class="card"><h3>队列统计（${esc(q.backend)}）</h3><dl class="kv">` +
                `<dt>待处理</dt><dd>${esc(s.ready)}</dd><dt>处理中</dt><dd>${esc(s.pending)}</dd>` +
                `<dt>延迟</dt><dd>${esc(s.delayed)}</dd><dt>死信</dt><dd>${esc(s.dead)}</dd>` +
                `</dl></div></div>`;
        }

        let tableHtml;
        if (tasksState.error) {
            tableHtml = `<div class="view-error">死信加载失败：${esc(tasksState.error)}</div>`;
        } else if (!tasksState.data) {
            tableHtml = '<div class="loading">加载中…</div>';
        } else {
            const items = tasksState.data.items || [];
            const rows = items.map((it, idx) => {
                const args = JSON.stringify(it.args || []);
                const kwargs = JSON.stringify(it.kwargs || {});
                return `<tr>` +
                    `<td class="mono">${idx}</td>` +
                    `<td class="mono">${esc(it.name || '-')}</td>` +
                    `<td class="details">args: ${esc(args)}<br>kwargs: ${esc(kwargs)}` +
                    (it.last_error ? `<br>error: ${esc(it.last_error)}` : '') + `</td>` +
                    `<td class="mono">${esc(it.status || '-')}</td>` +
                    `<td><button class="btn btn-sm btn-primary" data-replay="${idx}" type="button">重放</button></td>` +
                    `</tr>`;
            }).join('');
            tableHtml = `<div class="table-wrap"><table><thead><tr>` +
                `<th>下标</th><th>任务名</th><th>参数 / 错误</th><th>状态</th><th>操作</th>` +
                `</tr></thead><tbody>${rows || '<tr><td colspan="5" class="empty-row">死信队列是空的 🎉</td></tr>'}</tbody></table></div>` +
                `<p class="hint">下标 0 为最新一条（与列表顺序一致）。重放 = 按原参数重新入队，由 worker 重新执行——请确认任务逻辑幂等。</p>`;
        }

        const html =
            `<h2 class="page-title">任务队列</h2>` +
            `<p class="page-sub">死信管理（重放需 task:replay 权限）</p>` +
            statsHtml +
            `<div class="toolbar">` +
                `<label>条数上限<input id="dl-limit" type="number" min="1" max="200" value="${esc(tasksState.limit)}"></label>` +
                `<button class="btn" id="btn-dl-refresh" type="button">刷新</button>` +
            `</div>` + tableHtml;
        renderShell('tasks', html);

        document.getElementById('btn-dl-refresh').addEventListener('click', () => {
            tasksState.limit = Number(document.getElementById('dl-limit').value) || 20;
            loadDeadLetters();
        });
        document.querySelectorAll('[data-replay]').forEach((btn) => {
            btn.addEventListener('click', () => {
                const idx = btn.getAttribute('data-replay');
                const name = (tasksState.data.items[Number(idx)] || {}).name || idx;
                if (!window.confirm(`确认重放死信 #${idx}（任务 ${name}）？\n将按原参数重新入队。`)) return;
                replayDead(idx, btn);
            });
        });
        if (!tasksState.data && !tasksState.error && !tasksState.loading) loadDeadLetters();
    }

    async function loadDeadLetters() {
        tasksState.error = null;
        tasksState.data = null;
        tasksState.loading = true;
        render();
        try {
            tasksState.data = await api('/admin/dead-letters', { query: { limit: tasksState.limit } });
        } catch (e) {
            if (e.silent) return;
            tasksState.error = e.message;
        } finally {
            tasksState.loading = false;
        }
        render();
    }

    async function replayDead(index, btn) {
        btn.disabled = true;
        try {
            const data = await api(`/admin/dead-letters/${index}/replay`, { method: 'POST', body: {} });
            toast(`已重放，新任务 id：${data.task_id}`, 'success');
            await loadOverview();
            await loadDeadLetters();
        } catch (e) {
            if (!e.silent) toast('重放失败：' + e.message, 'error');
            btn.disabled = false;
        }
    }

    // ==================== 视图：审计日志 ====================

    const auditState = {
        page: 1, per_page: 20, action: '', username: '', result: '',
        start_time: '', end_time: '', data: null, error: null, loading: false,
    };

    function renderAudit() {
        let body;
        if (auditState.error) {
            // 503：审计查询需要数据库（未配置时事件降级为日志，不丢）
            body = `<div class="view-error">${esc(auditState.error)}</div>`;
        } else if (!auditState.data) {
            body = '<div class="loading">加载中…</div>';
        } else {
            const d = auditState.data;
            const rows = (d.items || []).map((it) =>
                `<tr><td class="mono">${esc(fmtTime(it.create_time))}</td>` +
                `<td class="mono">${esc(it.action)}</td>` +
                `<td>${esc(it.username || '-')}</td>` +
                `<td class="mono">${esc(it.resource || '-')}</td>` +
                `<td class="details">${esc(it.detail || '-')}</td>` +
                `<td>${badge(it.result === 'success', '成功', it.result === 'denied' ? '拒绝' : esc(it.result))}</td>` +
                `<td class="mono">${esc(it.ip || '-')}</td></tr>`).join('');
            const pages = d.pages || 0;
            body = `<div class="table-wrap"><table><thead><tr>` +
                `<th>时间</th><th>动作</th><th>用户</th><th>资源</th><th>详情</th><th>结果</th><th>IP</th>` +
                `</tr></thead><tbody>${rows || '<tr><td colspan="7" class="empty-row">无匹配记录</td></tr>'}</tbody></table></div>` +
                `<div class="pager">` +
                    `<button class="btn btn-sm" id="audit-prev" type="button" ${auditState.page <= 1 ? 'disabled' : ''}>上一页</button>` +
                    `<span>第 ${esc(d.page)} / ${esc(pages || 1)} 页（共 ${esc(d.total)} 条）</span>` +
                    `<button class="btn btn-sm" id="audit-next" type="button" ${auditState.page >= pages ? 'disabled' : ''}>下一页</button>` +
                `</div>`;
        }

        const html =
            `<h2 class="page-title">审计日志</h2>` +
            `<p class="page-sub">安全事件查询（需 audit:read 权限；数据库未配置时审计降级为日志、本查询不可用）</p>` +
            `<div class="toolbar">` +
                `<label>动作<input id="af-action" value="${esc(auditState.action)}" placeholder="如 auth.login"></label>` +
                `<label>用户<input id="af-username" value="${esc(auditState.username)}"></label>` +
                `<label>结果<select id="af-result">` +
                    `<option value="">全部</option>` +
                    ['success', 'failure', 'denied', 'error'].map((r) =>
                        `<option value="${r}"${auditState.result === r ? ' selected' : ''}>${r}</option>`).join('') +
                `</select></label>` +
                `<label>开始时间<input id="af-start" value="${esc(auditState.start_time)}" placeholder="2026-12-01T00:00:00"></label>` +
                `<label>结束时间<input id="af-end" value="${esc(auditState.end_time)}" placeholder="ISO 8601"></label>` +
                `<button class="btn btn-primary" id="af-query" type="button">查询</button>` +
            `</div>` + body;
        renderShell('audit', html);

        document.getElementById('af-query').addEventListener('click', () => {
            auditState.action = document.getElementById('af-action').value.trim();
            auditState.username = document.getElementById('af-username').value.trim();
            auditState.result = document.getElementById('af-result').value;
            auditState.start_time = document.getElementById('af-start').value.trim();
            auditState.end_time = document.getElementById('af-end').value.trim();
            auditState.page = 1;
            loadAudit();
        });
        const prev = document.getElementById('audit-prev');
        const next = document.getElementById('audit-next');
        if (prev) prev.addEventListener('click', () => { auditState.page -= 1; loadAudit(); });
        if (next) next.addEventListener('click', () => { auditState.page += 1; loadAudit(); });
        if (!auditState.data && !auditState.error && !auditState.loading) loadAudit();
    }

    async function loadAudit() {
        auditState.error = null;
        auditState.data = null;
        auditState.loading = true;
        render();
        try {
            auditState.data = await api('/audit/logs', { query: auditState });
        } catch (e) {
            if (e.silent) return;
            auditState.error = e.status === 503
                ? '审计查询不可用：' + e.message
                : '加载失败：' + e.message;
        } finally {
            auditState.loading = false;
        }
        render();
    }

    // ==================== 视图：API Key ====================

    const keysState = { data: null, error: null, newSecret: null, loading: false };

    function renderApiKeys() {
        let secretHtml = '';
        if (keysState.newSecret) {
            secretHtml = `<div class="secret-banner">` +
                `<strong>新 Key 创建成功——明文仅此一次显示，请立即保存：</strong>` +
                `<span class="secret-value">${esc(keysState.newSecret)}</span>` +
                `<button class="btn btn-sm" id="btn-copy-secret" type="button">复制</button>` +
                `</div>`;
        }
        let body;
        if (keysState.error) {
            body = `<div class="view-error">${esc(keysState.error)}</div>`;
        } else if (!keysState.data) {
            body = '<div class="loading">加载中…</div>';
        } else {
            const items = keysState.data.items || [];
            const rows = items.map((k) =>
                `<tr>` +
                `<td class="mono">${esc(k.key_id)}</td>` +
                `<td>${esc(k.name)}</td>` +
                `<td class="mono details">${esc((k.scopes || []).join(', ') || '-')}</td>` +
                `<td>${esc(k.created_by || '-')}</td>` +
                `<td class="mono">${esc(k.expires_at ? fmtTime(k.expires_at) : '永不过期')}</td>` +
                `<td>${k.revoked ? badge(false, '', '已撤销') : badge(true, '有效', '')}</td>` +
                `<td class="mono">${esc(fmtTime(k.create_time))}</td>` +
                `<td>${k.revoked ? '' : `<button class="btn btn-sm btn-danger" data-revoke="${esc(k.key_id)}" type="button">撤销</button>`}</td>` +
                `</tr>`).join('');
            body = `<div class="table-wrap"><table><thead><tr>` +
                `<th>ID</th><th>名称</th><th>Scopes</th><th>创建者</th><th>过期时间</th><th>状态</th><th>创建时间</th><th>操作</th>` +
                `</tr></thead><tbody>${rows || '<tr><td colspan="8" class="empty-row">暂无 API Key</td></tr>'}</tbody></table></div>` +
                `<p class="hint">Key 用于机器对机器认证（X-API-KEY 头）；scopes 复用 RBAC 权限语法（resource:action，支持 * 通配）。</p>`;
        }

        const html =
            `<h2 class="page-title">API Key</h2>` +
            `<p class="page-sub">机器凭据管理（需 api-key:manage 权限）</p>` +
            secretHtml +
            `<div class="toolbar">` +
                `<label>名称<input id="ak-name" placeholder="如 ci-deploy"></label>` +
                `<label>Scopes（逗号分隔）<input id="ak-scopes" placeholder="如 task:read, audit:read"></label>` +
                `<label>有效天数<input id="ak-days" type="number" min="1" placeholder="留空=永不过期"></label>` +
                `<button class="btn btn-primary" id="ak-create" type="button">创建</button>` +
                `<button class="btn" id="ak-refresh" type="button">刷新</button>` +
            `</div>` + body;
        renderShell('api-keys', html);

        document.getElementById('ak-refresh').addEventListener('click', loadApiKeys);
        document.getElementById('ak-create').addEventListener('click', createApiKey);
        const copyBtn = document.getElementById('btn-copy-secret');
        if (copyBtn) copyBtn.addEventListener('click', () => {
            if (navigator.clipboard && navigator.clipboard.writeText) {
                navigator.clipboard.writeText(keysState.newSecret)
                    .then(() => toast('已复制到剪贴板', 'success'))
                    .catch(() => toast('复制失败，请手动选中复制', 'error'));
            } else {
                toast('请手动选中复制（浏览器不支持剪贴板 API）', 'info');
            }
        });
        document.querySelectorAll('[data-revoke]').forEach((btn) => {
            btn.addEventListener('click', () => {
                const id = btn.getAttribute('data-revoke');
                if (!window.confirm(`确认撤销 API Key #${id}？撤销立即生效。`)) return;
                revokeApiKey(id, btn);
            });
        });
        if (!keysState.data && !keysState.error && !keysState.loading) loadApiKeys();
    }

    async function loadApiKeys() {
        keysState.error = null;
        keysState.data = null;
        keysState.loading = true;
        render();
        try {
            keysState.data = await api('/api-keys');
        } catch (e) {
            if (e.silent) return;
            keysState.error = e.status === 403
                ? '无权限：需要 api-key:manage 权限（当前账号未持有）'
                : '加载失败：' + e.message;
        } finally {
            keysState.loading = false;
        }
        render();
    }

    async function createApiKey() {
        const name = document.getElementById('ak-name').value.trim();
        const scopesRaw = document.getElementById('ak-scopes').value.trim();
        const daysRaw = document.getElementById('ak-days').value.trim();
        if (!name) { toast('请填写 Key 名称', 'error'); return; }
        const body = {
            name,
            scopes: scopesRaw ? scopesRaw.split(',').map((s) => s.trim()).filter(Boolean) : [],
        };
        if (daysRaw) body.expires_days = Number(daysRaw);
        try {
            const data = await api('/api-keys', { method: 'POST', body });
            keysState.newSecret = data.key;
            toast('创建成功（明文仅显示一次）', 'success');
            await loadApiKeys();
        } catch (e) {
            if (!e.silent) toast('创建失败：' + e.message, 'error');
        }
    }

    async function revokeApiKey(keyId, btn) {
        btn.disabled = true;
        try {
            await api(`/api-keys/${keyId}`, { method: 'DELETE' });
            toast('已撤销', 'success');
            await loadApiKeys();
        } catch (e) {
            if (!e.silent) toast('撤销失败：' + e.message, 'error');
            btn.disabled = false;
        }
    }

    // ==================== 视图：RBAC ====================

    const rbacState = { data: null, error: null, loading: false };

    function renderRbac() {
        let body;
        if (rbacState.error) {
            body = `<div class="view-error">${esc(rbacState.error)}</div>`;
        } else if (!rbacState.data) {
            body = '<div class="loading">加载中…</div>';
        } else {
            const roles = rbacState.data || {};
            const rows = Object.entries(roles).map(([name, info]) => {
                const perms = (info.permissions || []).join(', ') || '-';
                const builtin = info.is_builtin
                    ? '<span class="badge badge-muted">内置</span>' : '';
                const del = info.is_builtin ? '' :
                    `<button class="btn btn-sm btn-danger" data-del-role="${esc(name)}" type="button">删除</button>`;
                return `<tr><td class="mono">${esc(name)} ${builtin}</td>` +
                    `<td class="mono details">${esc(perms)}</td><td>${del}</td></tr>`;
            }).join('');
            body = `<div class="table-wrap"><table><thead><tr>` +
                `<th>角色</th><th>权限</th><th>操作</th>` +
                `</tr></thead><tbody>${rows || '<tr><td colspan="3" class="empty-row">暂无角色</td></tr>'}</tbody></table></div>` +
                `<p class="hint">权限语法：resource:action，支持 resource:* 与 * 通配。内置角色（admin/默认角色）不可覆盖或删除；` +
                `用户-角色分配请走 API（/api/v1/rbac/users/&lt;uid&gt;/roles）。</p>`;
        }

        const html =
            `<h2 class="page-title">RBAC 角色</h2>` +
            `<p class="page-sub">角色与权限管理（需 rbac:manage 权限）</p>` +
            `<div class="toolbar">` +
                `<label>新角色名<input id="role-name" placeholder="如 operator"></label>` +
                `<label>权限（逗号分隔）<input id="role-perms" placeholder="如 task:read, audit:read"></label>` +
                `<button class="btn btn-primary" id="role-create" type="button">创建/更新</button>` +
                `<button class="btn" id="role-refresh" type="button">刷新</button>` +
            `</div>` + body;
        renderShell('rbac', html);

        document.getElementById('role-refresh').addEventListener('click', loadRbac);
        document.getElementById('role-create').addEventListener('click', saveRole);
        document.querySelectorAll('[data-del-role]').forEach((btn) => {
            btn.addEventListener('click', () => {
                const name = btn.getAttribute('data-del-role');
                if (!window.confirm(`确认删除角色 ${name}？（连同用户关联）`)) return;
                deleteRole(name, btn);
            });
        });
        if (!rbacState.data && !rbacState.error && !rbacState.loading) loadRbac();
    }

    async function loadRbac() {
        rbacState.error = null;
        rbacState.data = null;
        rbacState.loading = true;
        render();
        try {
            rbacState.data = await api('/rbac/roles');
        } catch (e) {
            if (e.silent) return;
            rbacState.error = e.status === 403
                ? '无权限：需要 rbac:manage 权限（当前账号未持有）'
                : '加载失败：' + e.message;
        } finally {
            rbacState.loading = false;
        }
        render();
    }

    async function saveRole() {
        const name = document.getElementById('role-name').value.trim();
        const permsRaw = document.getElementById('role-perms').value.trim();
        if (!name) { toast('请填写角色名', 'error'); return; }
        const permissions = permsRaw ? permsRaw.split(',').map((s) => s.trim()).filter(Boolean) : [];
        try {
            const data = await api('/rbac/roles', { method: 'POST', body: { name, permissions } });
            toast(data.created ? `角色 ${name} 已创建` : `角色 ${name} 已更新`, 'success');
            await loadRbac();
        } catch (e) {
            if (!e.silent) toast('保存失败：' + e.message, 'error');
        }
    }

    async function deleteRole(name, btn) {
        btn.disabled = true;
        try {
            await api(`/rbac/roles/${encodeURIComponent(name)}`, { method: 'DELETE' });
            toast('已删除', 'success');
            await loadRbac();
        } catch (e) {
            if (!e.silent) toast('删除失败：' + e.message, 'error');
            btn.disabled = false;
        }
    }

    // ==================== 路由与启动 ====================

    const VIEW_RENDERERS = {
        overview: renderOverview,
        tasks: renderTasks,
        audit: renderAudit,
        'api-keys': renderApiKeys,
        rbac: renderRbac,
    };

    function currentView() {
        const hash = location.hash.replace(/^#\/?/, '');
        return ROUTES.includes(hash) ? hash : 'overview';
    }

    function render() {
        if (!state.token) {
            renderLogin(null);
            return;
        }
        if (!state.user) {
            // 有 token 但会话信息未加载（页面刷新/首次进入）：渲染占位并异步补齐
            renderShell(currentView(), '<div class="loading">正在恢复会话…</div>');
            ensureSession();
            return;
        }
        const view = currentView();
        // 导航裁剪：当前视图不可见（模块关闭/无权限）时回概览
        if (!visibleNavItems().some((item) => item.view === view)) {
            if (view !== 'overview') { location.hash = '#/overview'; return; }
        }
        (VIEW_RENDERERS[view] || renderOverview)();
    }

    let sessionStarted = false;
    function ensureSession() {
        if (sessionStarted) return;
        sessionStarted = true;
        (async () => {
            try {
                await loadMe();
                await loadOverview();
            } catch (e) {
                if (!e.silent) toast('会话恢复失败：' + e.message, 'error');
            }
            render();
        })();
    }

    window.addEventListener('hashchange', () => {
        if (state.token && state.user) render();
    });

    render();
})();