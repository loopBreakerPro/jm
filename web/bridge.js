'use strict';
// 为复用的桌面页面提供受限的同源浏览器桥，不暴露桌面密钥接口。
(async function () {
  const identity = await fetch('/auth/me', {credentials: 'same-origin'});
  if (!identity.ok) { location.replace('/login'); return; }
  const me = await identity.json();
  async function rpc(method, args) {
    const response = await fetch('/api/' + method, {
      method: 'POST', credentials: 'same-origin',
      headers: {'Content-Type': 'application/json', 'X-CSRF-Token': me.csrf},
      body: JSON.stringify({args: args || []})
    });
    if (response.status === 401) { location.replace('/login'); throw new Error('登录已失效'); }
    const data = await response.json();
    if (!response.ok) throw new Error(data.detail || '操作失败');
    return data;
  }
  const methods = ['version','env_check','active_model','list_projects','select_project',
    'create_project','reset_project','remove_project','create_session','switch_session',
    'close_session','list_active','ensure','send','answer','poll','stop','list_sessions',
    'load_session','delete_session','delete_sessions','get_plan','approve_plan',
    'run_changes','run_timeline','list_snapshots','restore_snapshot','state'];
  const api = {};
  methods.forEach(function (name) { api[name] = (...args) => rpc(name, args); });
  api.list_services = async () => ({services: [], running: false, stale: false});
  window.pywebview = {api: api};
  const reportError = err => add(['[Web 操作失败] ' + (err.message || String(err))]);
  window.addEventListener('unhandledrejection', function (event) {
    event.preventDefault(); reportError(event.reason || new Error('连接失败'));
  });
  document.querySelector('#amode option[value="yolo"]')?.remove();
  ['plus','imgs','imgfile','modal','modelMenu'].forEach(function (id) {
    const item = document.getElementById(id); if (item) item.hidden = true;
  });
  addImages = function () { add(['[Web 演示] 首版只支持文本任务，不上传图片。']); };
  openSettings = async function () {
    const model = await api.active_model();
    add(['[服务器模型] ' + model.model + '；接口与密钥由管理员配置，网页不读取密钥。']);
  };
  toggleModelMenu = openSettings;
  checkUpdate = async function () {};
  reviewChanges = async function () { add(['[Web 演示] 独立自动审查入口暂未开放，请通过“改动”人工复核。']); };
  pick = async function () {
    const name = await askPrompt('项目名仅允许字母、数字、短横线和下划线；新建空工作区，不访问服务器任意目录。', '', '新建演示项目');
    if (!name) return;
    try {
      await api.create_project(name);
      selected = name; expanded.add(name); log.textContent = '';
      add(['[已创建服务器项目] ' + name]); await refreshProjects();
    } catch (err) { reportError(err); }
  };
  // 首次发送必须使用权限下拉框的实际值，而不是后端默认权限。
  const originalEnsure = api.ensure;
  api.ensure = async function () {
    const active = await api.list_active();
    if (!active.some(s => s.current)) {
      const value = document.getElementById('amode').value;
      await api.create_session(document.getElementById('mode').value, 'ask',
        value === 'readonly' || value === 'plan', value === 'plan' ? 'plan' : '');
    }
    return originalEnsure();
  };
  // 多标签页：各持 poll 游标非消费读取（修复两标签页瓜分输出——旧的全局
  // drain 游标是先到先得，第二个标签页只能看到一半聊天流）。环形缓冲覆盖
  // 丢行时重建本地转写（> 你说 等回显服务端会随缓冲重放）。
  let pollCursor = null;
  api.poll = async function () {
    const data = await rpc('poll', pollCursor == null ? [] : [pollCursor]);
    if (typeof data.total === 'number') {
      if (pollCursor != null) {
        const expected = data.total - pollCursor;
        const got = (data.lines || []).length;
        if (got < expected) {
          log.textContent = '';
          data.lines.unshift('[部分早期输出已超出服务器缓冲（' + (expected - got)
            + ' 行），已重建转写]');
        }
      }
      pollCursor = data.total;
    }
    return data;
  };
  // 会话/项目被切换后服务端会重放历史并重置基线：客户端游标必须同步作废，
  // 否则新会话的输出会被 peek(旧游标) 静默吞掉（游标超前时 peek 返回空）。
  // 注意不含 stop/restore_snapshot：它们不换会话槽位，重置反而会重放已渲染行。
  for (const name of ['create_session', 'switch_session', 'load_session',
                      'close_session', 'delete_session', 'delete_sessions',
                      'reset_project', 'select_project']) {
    const original = api[name];
    if (original) api[name] = async (...args) => {
      const result = await original(...args);
      pollCursor = null;
      return result;
    };
  }
  const header = document.querySelector('header');
  const logout = document.createElement('button'); logout.textContent = '退出登录';
  logout.onclick = async function () {
    try {
      const response = await fetch('/auth/logout', {method:'POST', credentials:'same-origin',
        headers:{'Content-Type':'application/json','X-CSRF-Token':me.csrf},body:'{}'});
      if (response.ok || response.status === 401) location.replace('/login');
      else throw new Error('退出失败，请重试');
    } catch (err) { reportError(err); }
  };
  header.appendChild(logout);
  const hint = document.createElement('button'); hint.textContent = '填入示例任务';
  hint.onclick = async function () {
    const state = await api.state();
    const projects = await api.list_projects();
    const project = projects.find(p => p.name === state.project);
    document.getElementById('input').value = project?.task || '说明当前项目结构，不修改文件。';
  };
  header.appendChild(hint);
  const reset = document.createElement('button'); reset.textContent = '重置当前示例';
  reset.onclick = async function () {
    try {
      const state = await api.state();
      if (!await askConfirm('将停止当前登录的引擎并删除此示例的改动、历史及快照。只允许重置预置演示项目。', '重置示例')) return;
      const confirmation = await askPrompt('输入项目名 ' + state.project + ' 再次确认', '', '确认重置');
      if (confirmation !== state.project) return;
      await api.reset_project(state.project, confirmation);
      log.textContent = ''; add(['[已重置示例] ' + state.project]);
      await refreshProjects();
    } catch (err) { reportError(err); }
  };
  header.appendChild(reset);
  const state = await api.state();
  selected = state.project; expanded.add(selected);
  add(['[Web 演示] 操作服务器工作区；模型调用会消耗管理员配置的额度。',
       '[建议] 选择 bugfix，点击“填入示例任务”，再发送；危险操作仍需审批。']);
  add(state.lines || []);
  window.dispatchEvent(new Event('pywebviewready'));
})().catch(function (err) {
  const box = document.getElementById('log');
  if (box) box.textContent = 'Web 初始化失败：' + err.message;
});
