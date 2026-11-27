"""桌面 GUI 页面(HTML+CSS+JS 一体),从 app.py 迁出以便维护。
纯静态字符串:无插值、无导入;web_app 复用同一页面并注入 bridge.js。"""
HTML = r"""<!DOCTYPE html>
<html lang="zh"><head><meta charset="utf-8">
<style>
  :root { --bg:#f6f7f9; --panel:#ffffff; --side:#f0f1f4; --line:#e4e7ea; --fg:#24292f;
          --dim:#8b949e; --acc:#2f6fed; --warn:#b45309; --ok:#1a7f37; --hover:#e8eaee;
          --sel:#dfe7f8; }
  * { box-sizing:border-box; margin:0; }
  body { background:var(--bg); color:var(--fg);
         font-family:"Segoe UI","Microsoft YaHei",sans-serif; height:100vh;
         display:flex; flex-direction:column; }
  header { display:flex; align-items:center; gap:10px; padding:9px 14px;
           background:var(--panel); border-bottom:1px solid var(--line); }
  header b { font-size:14.5px; } .v { color:var(--dim); font-size:12px; }
  select,button { background:#fff; color:var(--fg); border:1px solid var(--line);
                  border-radius:6px; padding:5px 11px; cursor:pointer; font-size:13px; }
  button:hover { border-color:var(--acc); color:var(--acc); }
  #main { flex:1; display:flex; overflow:hidden; }
  #side { width:235px; background:var(--side); border-right:1px solid var(--line);
          display:flex; flex-direction:column; }
  #side .hd { display:flex; align-items:center; justify-content:space-between;
              padding:10px 12px 6px; font-size:12.5px; color:var(--dim); }
  #side .hd button { padding:2px 9px; font-size:12px; }
  #proj { flex:1; overflow-y:auto; }
  .a-item { display:flex; align-items:center; gap:6px; padding:6px 10px; cursor:pointer;
            font-size:12.5px; border-left:3px solid transparent; }
  .a-item:hover { background:var(--hover); }
  .a-item.cur { background:var(--sel); border-left-color:var(--acc); }
  .a-item .dot { color:var(--dim); flex:none; }
  .a-item .dot.run { color:var(--ok); }
  .a-item .dot.wait { color:var(--warn); }
  .a-item .tt { flex:1; overflow:hidden; text-overflow:ellipsis; white-space:nowrap; }
  .a-item .cx { color:var(--dim); font-size:11px; padding:0 2px; }
  .a-item .cx:hover { color:#cf222e; }
  .p-item { display:flex; align-items:center; gap:6px; padding:7px 10px 7px 8px;
            cursor:pointer; font-size:13px; user-select:none; }
  .p-item:hover { background:var(--hover); }
  .p-item.sel { background:var(--sel); }
  .p-item .tw { width:12px; color:var(--dim); font-size:10px; flex:none; }
  .p-item .ic { flex:none; }
  .p-item .pn { flex:1; overflow:hidden; text-overflow:ellipsis; white-space:nowrap; }
  .p-item .cnt { color:var(--dim); font-size:11px; flex:none; }
  .p-item .rm { display:none; color:var(--dim); font-size:11px; padding:0 3px; }
  .p-item:hover .rm { display:inline; }
  .p-item .rm:hover { color:#cf222e; }
  .s-item { display:flex; align-items:center; justify-content:space-between; gap:6px;
            padding:6px 10px 6px 30px; cursor:pointer; font-size:12.5px;
            color:#3a4350; }
  .s-item:hover { background:var(--hover); }
  .s-item .t { flex:1; overflow:hidden; text-overflow:ellipsis; white-space:nowrap; }
  .s-item .r { color:var(--dim); font-size:11px; flex:none; }
  .more { padding:6px 30px; font-size:12px; color:var(--acc); cursor:pointer; }
  .more:hover { text-decoration:underline; }
  #empty { padding:14px 12px; font-size:12px; color:var(--dim); line-height:1.7; }
  #chat { flex:1; display:flex; flex-direction:column; overflow:hidden; }
  #jump { display:none; position:absolute; left:12px; bottom:12px; z-index:5;
          align-items:center; gap:6px; background:var(--panel); color:var(--acc);
          border:1px solid var(--acc); border-radius:16px; padding:5px 12px;
          font-size:12px; cursor:pointer; box-shadow:0 2px 8px rgba(0,0,0,.15); }
  #jump:hover { background:var(--sel); }
  #jump .dotp { width:8px; height:8px; border-radius:50%; background:var(--acc); }
  #activity { color:var(--acc); font-size:12px; min-width:120px;
              font-variant-numeric:tabular-nums; }
  #thinkbox { display:none; background:#fbfbfc; border-top:1px solid var(--line);
              padding:6px 14px; font:11.5px/1.6 Consolas,monospace; color:var(--dim);
              max-height:140px; overflow-y:auto; white-space:pre-wrap; }
  #thinkbox .tlabel { color:var(--acc); font-weight:600; }
  #planbox { display:none; background:var(--panel); border-bottom:1px solid var(--line);
             padding:8px 14px; font-size:12.5px; max-height:180px; overflow-y:auto; }
  #planbox .plan-head { display:flex; align-items:center; justify-content:space-between;
                        gap:8px; font-weight:600; margin-bottom:4px; color:var(--fg); }
  #planbox .plan-close { padding:1px 8px; font-size:11.5px; flex:none; }
  #planbox .plan-step { padding:1px 0; color:var(--dim); }
  #planbox .plan-step.in_progress { color:var(--acc); font-weight:600; }
  #planbox .plan-step.completed { color:var(--ok); }
  #planbox .plan-step.blocked { color:#cf222e; font-weight:600; }
  #planbox .plan-note { color:#cf222e; margin-top:4px; }
  #planbox .plan-actions { display:flex; gap:8px; margin-top:8px; }
  #planbox .plan-actions button { border-color:var(--acc); color:var(--acc); }
  #log { flex:1; overflow-y:auto; padding:14px 16px; font:12.5px/1.7 Consolas,monospace;
         white-space:pre-wrap; word-break:break-all; background:var(--bg);
         user-select:text; -webkit-user-select:text; cursor:text; }
  #input, .s-item .t, .prov .nm { user-select:text; -webkit-user-select:text; }
  #log .in { color:var(--acc); } #log .err { color:var(--warn); }
  #log .stream { color:var(--fg); }
  /* 迷你 markdown 渲染（流式结束后生效）：全部 DOM API 构建，无 innerHTML */
  #log .md-code { background:#f6f8fa; border:1px solid #e1e4e8; border-radius:6px;
                  padding:8px 10px; margin:6px 0; font-family:ui-monospace,Consolas,monospace;
                  font-size:12.5px; white-space:pre-wrap; word-break:break-all; overflow-x:auto; }
  #log .md-code .mcl { color:#657185; font-size:11px; }
  #log code.md-inline { background:#eef0f3; padding:1px 5px; border-radius:4px;
                        font-family:ui-monospace,Consolas,monospace; font-size:.92em; }
  #log .md-h { font-weight:600; margin:8px 0 2px; }
  #log .md-li { margin-left:14px; }
  #log .t-call { color:#7c5cff; }
  #log .t-result { color:var(--dim); }
  #log .edit-line { color:var(--dim); font-size:12px; padding:1px 0; }
  #log .edit-line .ef { color:var(--fg); font-weight:600; }
  #log .edit-line .ea { color:var(--ok); font-weight:600; }
  #log .edit-line .ed { color:#cf222e; font-weight:600; }
  #log .t-user { color:var(--acc); font-weight:600; }
  #log .t-assist { color:var(--fg); }
  #log .t-done { color:var(--ok); text-align:center; font-size:12px; padding:6px 0; }
  #log .toolcall { margin:1px 0; }
  #log .toolcall summary { color:var(--dim); cursor:pointer; list-style:none;
                           font-size:12px; padding:1px 0; }
  #log .toolcall summary::-webkit-details-marker { display:none; }
  #log .toolcall summary::before { content:'▸ '; }
  #log .toolcall[open] summary::before { content:'▾ '; }
  #log .toolcall summary:hover { color:var(--acc); }
  #log .toolcall pre { margin:4px 0 4px 14px; padding:8px 10px;
                       background:#fff; border:1px solid var(--line);
                       border-radius:6px; font:11.5px/1.55 Consolas,monospace;
                       white-space:pre-wrap; word-break:break-all;
                       max-height:320px; overflow-y:auto; }
  #log .stream::after { content:'▍'; color:var(--acc); animation:piblink 1s steps(1) infinite; }
  #log .stream.stream-md::after { content:none; }   /* 已渲染成 markdown：光标退场 */
  @keyframes piblink { 50% { opacity:0; } }
  #bar { display:flex; flex-direction:column; align-items:stretch; gap:2px;
         margin:10px 14px 12px; position:relative;
         background:var(--panel); border:1px solid var(--line); border-radius:12px;
         padding:4px 10px 8px; }
  #bar:focus-within { border-color:var(--acc); }
  #input { flex:1; background:transparent; color:var(--fg); border:none; outline:none;
           padding:9px 4px 5px; font-size:13.5px; resize:none; height:46px; }
  #toolbar { display:flex; align-items:center; gap:4px; }
  #toolbar .spacer { flex:1; }
  #toolbar button { background:transparent; border:none; color:var(--dim);
                    padding:4px 7px; font-size:12.5px; border-radius:6px; cursor:pointer; }
  #toolbar button:hover { background:var(--hover); color:var(--acc); }
  #amode { background:transparent; border:none; color:var(--acc); font-weight:600;
           font-size:12.5px; padding:4px 2px; cursor:pointer; max-width:150px; }
  #status { font-size:12px; color:var(--dim); }
  #status.run { color:var(--ok); animation: pulse-dot 1.2s ease-in-out infinite; }
  @keyframes pulse-dot { 0%,100%{opacity:1} 50%{opacity:0.25} }
  #modelTag { color:var(--dim); font-size:12.5px; cursor:pointer; user-select:none;
              max-width:240px; overflow:hidden; text-overflow:ellipsis; white-space:nowrap; }
  #modelTag b { color:var(--fg); font-weight:600; }
  #modelTag:hover b { color:var(--acc); }
  #modelMenu { position:absolute; bottom:calc(100% + 8px); right:14px; width:360px;
               max-height:340px; overflow-y:auto; background:var(--panel);
               border:1px solid var(--line); border-radius:10px; z-index:60;
               box-shadow:0 6px 24px rgba(15,20,26,.18); padding:6px; display:none; }
  #modelMenu .mm-head { font-size:12px; color:var(--dim); padding:4px 8px 6px; }
  #modelMenu .mm-item { display:flex; align-items:center; gap:8px; padding:7px 8px;
                        border-radius:7px; cursor:pointer; font-size:13px; }
  #modelMenu .mm-item:hover { background:var(--hover); }
  #modelMenu .mm-item.act { background:var(--sel); }
  #modelMenu .mm-item .mt { flex:1; overflow:hidden; text-overflow:ellipsis;
                            white-space:nowrap; }
  #modelMenu .mm-item .mt b { font-weight:600; }
  #modelMenu .mm-item .ms { color:var(--dim); font-size:11.5px; flex:none; }
  #modelMenu .mm-sep { border-top:1px solid var(--line); margin:5px 0; }
  #modelMenu .mm-item.mg { color:var(--dim); font-size:12.5px; }
  #go { width:30px; height:30px; border-radius:9px; background:var(--fg); color:var(--panel);
        border:none; font-size:13px; cursor:pointer; flex:none; line-height:1; }
  #go:hover { background:var(--acc); color:#fff; }
  #go.stop { background:#cf222e; color:#fff; }
  #go.stop:hover { background:#a40e26; }
  #imgs { padding:0 14px 6px; display:none; }
  #imgs .imgw { position:relative; display:inline-block; margin-right:8px; }
  #imgs img { width:56px; height:56px; object-fit:cover; border-radius:6px;
              border:1px solid var(--line); }
  #imgs .x { position:absolute; top:-6px; right:-6px; background:#cf222e; color:#fff;
             border-radius:50%; width:16px; height:16px; font-size:10px; line-height:16px;
             text-align:center; cursor:pointer; }
  #approve { display:none; gap:8px; padding:9px 14px; background:#fdf3e0;
             border-top:1px solid #ecd9b0; align-items:center; }
  #approve span { color:var(--warn); font-size:13px; flex:1; }
  #approve button.y { border-color:var(--ok); color:var(--ok); }
  #approve button.n { border-color:#cf222e; color:#cf222e; }
  #modal { display:none; position:fixed; inset:0; background:rgba(15,20,26,.45);
           z-index:50; align-items:center; justify-content:center; }
  #modal .card { background:var(--panel); border:1px solid var(--line); border-radius:10px;
                 width:560px; max-height:80vh; overflow-y:auto; padding:16px 18px; }
  #modal h3 { font-size:15px; margin-bottom:10px; }
  #modal .hint { color:var(--dim); font-size:12px; margin-bottom:10px; line-height:1.6; }
  .prov { display:flex; align-items:center; gap:8px; padding:9px 12px;
          border:1px solid var(--line); border-radius:8px; margin-bottom:8px; }
  .prov.act { border-color:var(--acc); }
  .prov .nm { flex:1; font-size:13.5px; }
  .prov .nm small { display:block; color:var(--dim); font-size:11px; margin-top:2px; }
  .prov .badge { color:var(--acc); font-size:11px; border:1px solid var(--acc);
                 border-radius:4px; padding:1px 6px; flex:none; }
  .prov button { padding:3px 9px; font-size:12px; }
  .prov .use { border-color:var(--acc); color:var(--acc); }
  .prov .del { border-color:#cf222e; color:#cf222e; }
  #form { display:none; border-top:1px solid var(--line); margin-top:10px;
          padding-top:10px; }
  #form label { display:block; font-size:12px; color:var(--dim); margin:8px 0 3px; }
  #form input { width:100%; box-sizing:border-box; border:1px solid var(--line);
                border-radius:6px; padding:7px 10px; font-size:13px; background:#fff; }
  #form input:focus { outline:none; border-color:var(--acc); }
  #form .row { display:flex; gap:8px; margin-top:12px; justify-content:flex-end; }
  #form .err { color:#cf222e; font-size:12px; margin-top:6px; display:none; }
  #form .err.ok { color:var(--ok); }
  #f_sugs { border:1px solid var(--acc); border-radius:6px; margin-top:4px;
            max-height:150px; overflow-y:auto; background:#fff; }
  #f_sugs .sug { padding:6px 10px; font-size:13px; cursor:pointer; }
  #f_sugs .sug:hover { background:var(--sel); color:var(--acc); }
  .closebtn { padding:4px 12px; font-size:12.5px; border-color:var(--line); }
  #dlg { display:none; position:fixed; inset:0; background:rgba(15,20,26,.45);
         z-index:120; align-items:center; justify-content:center; }
  #dlg .card { background:var(--panel); border:1px solid var(--line); border-radius:10px;
               width:min(440px, 86vw); padding:16px 18px; }
  #dlg h3 { font-size:15px; margin-bottom:10px; }
  #dlgMsg { font-size:13px; line-height:1.6; color:var(--fg); white-space:pre-wrap;
            word-break:break-all; max-height:260px; overflow-y:auto; }
  #dlgInput { width:100%; box-sizing:border-box; border:1px solid var(--line);
              border-radius:6px; padding:7px 10px; font-size:13px; background:#fff;
              margin-top:12px; display:none; }
  #dlgInput:focus { outline:none; border-color:var(--acc); }
  #dlg .row { display:flex; gap:8px; margin-top:14px; justify-content:flex-end; }
  .closebtn:hover { border-color:#cf222e; color:#cf222e; }
  #chgs { display:none; position:fixed; inset:0; background:rgba(15,20,26,.45);
          z-index:50; align-items:center; justify-content:center; }
  #chgs .card { background:var(--panel); border:1px solid var(--line); border-radius:10px;
                width:620px; max-height:80vh; overflow-y:auto; padding:16px 18px; }
  .chg { border:1px solid var(--line); border-radius:8px; padding:8px 10px;
         margin-bottom:8px; font-size:12px; }
  .chg .ph { display:flex; justify-content:space-between; color:var(--fg); }
  .chg .ph small { color:var(--dim); }
  .chg pre.diff { padding:4px 0; }
  .chg .d-add { background:#e6ffec; color:#116329; }
  .chg .d-del { background:#ffebe9; color:#a40e26; }
  .chg .d-hunk { background:#f1f3f5; color:#57606a; }
  .chg .d-file { color:var(--dim); }
  .chg pre { margin:6px 0 0; background:var(--bg); padding:6px 8px; border-radius:6px;
             font:11px/1.5 Consolas,monospace; white-space:pre-wrap; word-break:break-all;
             max-height:160px; overflow-y:auto; }
  #tl { display:none; position:fixed; inset:0; background:rgba(15,20,26,.45);
        z-index:50; align-items:center; justify-content:center; }
  #tl .card { background:var(--panel); border:1px solid var(--line); border-radius:10px;
              width:720px; max-height:82vh; overflow-y:auto; padding:16px 18px; }
  .tl-sum { display:flex; gap:16px; flex-wrap:wrap; color:var(--dim); font-size:12px;
            margin-bottom:10px; }
  .tl-sum b { color:var(--fg); }
  .tl-row { display:flex; align-items:center; gap:8px; font-size:11.5px;
            padding:2px 0; font-family:Consolas,monospace; }
  .tl-row .tm { color:var(--dim); flex:none; width:52px; }
  .tl-row .lb { flex:none; width:210px; overflow:hidden; text-overflow:ellipsis;
                white-space:nowrap; color:var(--fg); }
  .tl-row .barwrap { flex:1; height:9px; background:var(--bg); border-radius:4px;
                     overflow:hidden; min-width:60px; }
  .tl-row .bar { height:100%; border-radius:4px; background:var(--acc); }
  .tl-row.tool .bar { background:#8a94a6; }
  .tl-row.tool.bad .bar { background:#cf222e; }
  .tl-row.blocked .bar { background:#cf222e; }
  .tl-row .ms { color:var(--dim); flex:none; width:70px; text-align:right; }
  .tl-row .tk { color:var(--dim); flex:none; width:150px; text-align:right; }
  .tl-row.bad .lb { color:#cf222e; }
  .tl-row.end { border-top:1px dashed var(--line); margin-top:6px; padding-top:6px;
                color:var(--dim); font-family:inherit; }
  #tlsvc { border:1px solid var(--line); border-radius:8px; padding:6px 8px;
           margin-bottom:8px; font-size:11.5px; }
  #tlsvc .svc-h { color:var(--fg); font-weight:600; margin-bottom:4px; }
  #tlsvc .svc { color:var(--dim); font-family:Consolas,monospace; padding:1px 0;
                white-space:nowrap; overflow:hidden; text-overflow:ellipsis; }
  #tlsvc .svc b { color:var(--acc); font-weight:600; }
  #undo { display:none; position:fixed; inset:0; background:rgba(15,20,26,.45);
          z-index:50; align-items:center; justify-content:center; }
  #undo .card { background:var(--panel); border:1px solid var(--line); border-radius:10px;
                width:600px; max-height:80vh; overflow-y:auto; padding:16px 18px; }
  #undo .snap { display:flex; align-items:center; gap:8px; padding:6px 8px;
                border:1px solid var(--line); border-radius:6px; margin-bottom:6px;
                font-size:12px; font-family:Consolas,monospace; }
  #undo .snap .s-tm { color:var(--dim); flex:none; width:100px; }
  #undo .snap .s-p { color:var(--fg); flex:1; overflow:hidden; text-overflow:ellipsis;
                      white-space:nowrap; }
  #undo .snap .s-kind { color:var(--dim); flex:none; }
  #undo .snap:hover { background:var(--hover); }
</style></head><body>
<header>
  <b>jm · 编码智能体</b><span class="v" id="ver"></span>
  <select id="mode"><option value="agent">单智能体</option><option value="team">团队</option></select>
  <button data-act="checkUpdate">检查更新</button>
</header>
<div id="main">
  <div id="side">
    <div class="hd"><span>工作区</span><button data-act="pick">＋ 打开项目</button></div>
    <div class="hd" style="border-top:1px solid var(--line); margin-top:2px;"><span>进行中的会话</span>
      <button data-act="newSess">＋ 新会话</button></div>
    <div id="active"></div>
    <div class="hd"><span>历史会话</span></div>
    <div id="proj">
      <div id="empty">点击「＋ 打开项目」添加你的项目文件夹；<br><br>
        每个项目有自己的会话历史，点击会话即可带着上下文继续。</div>
    </div>
    <div style="padding:8px 10px; border-top:1px solid var(--line);">
      <button style="width:100%;" data-act="openSettings">⚙ 设置（模型提供商）</button>
    </div>
  </div>
  <div id="chat">
    <div id="planbox"></div>
    <div style="position:relative; flex:1; display:flex; overflow:hidden;">
    <div id="log"></div>
    <div id="jump" data-act="jumpToLast" title="回到我上一条消息">
      <span class="dotp"></span>上一条消息
    </div>
  </div>
    <div id="thinkbox"></div>
    <div id="approve"><span id="approveMsg">⚠ 引擎在等待操作审批（危险命令 / 测试文件 / 依赖变更）</span>
      <button class="y" data-act="answer" data-arg="y">批准</button>
      <button class="n" data-act="answer" data-arg="n">拒绝</button></div>
    <div id="imgs"></div>
  <div id="bar">
    <textarea id="input" placeholder="输入任务，Enter 发送（Shift+Enter 换行）；运行中输入将排队为后续修改…"></textarea>
    <div id="toolbar">
      <button id="plus" data-act="pickImage"
              title="附加图片（≤4MB，最多4张）">＋</button>
      <select id="amode" title="会话权限模式（对新会话生效）">
        <option value="ask">🛡 工作区内修改</option>
        <option value="readonly">👁 仅可查看</option>
        <option value="plan">📋 计划（先出计划）</option>
        <option value="yolo">🛡 完全权限</option>
      </select>
      <button data-act="reviewChanges" title="独立审查者复核最近改动（约1-2分钟）">审查</button>
      <button data-act="showChanges" title="查看文件改动（人工复核）">改动</button>
      <button data-act="showTimeline" title="执行轨迹：每轮模型/工具调用的耗时与 token">轨迹</button>
      <button data-act="rewindChat" title="回退对话：撤销最近的 N 个任务对话（不改动文件，区别于「回滚」）">回退对话</button>
      <button data-act="showUndo" title="回滚：撤销工具的文件改动（LIFO 快照）">回滚</button>
      <button data-act="copyLog" title="复制全部输出">复制</button>
      <span class="spacer"></span>
      <span id="status">空闲</span>
      <span id="activity"></span>
      <span id="modelTag" data-act="toggleModelMenu" title="点击切换模型">…</span>
      <div id="modelMenu"></div>
      <input type="file" id="imgfile" accept="image/*" multiple style="display:none">
      <button id="go" data-act="goOrStop" title="发送">➤</button>
    </div>
  </div>
  </div>
</div>
<div id="undo">
  <div class="card">
    <div style="display:flex; align-items:center; justify-content:space-between;">
      <h3>回滚（撤销工具改动，LIFO 快照）</h3>
      <button class="closebtn" data-act="closeUndo" title="关闭（Esc）">✕ 关闭</button>
    </div>
    <div class="hint">每次写/改文件前自动快照。选择一行回滚到该状态之前；多选则从最早到最新逐条撤销。</div>
    <div style="margin-bottom:8px;">
      <button data-act="undoSnap" data-arg="1" style="border-color:var(--acc);color:var(--acc);">撤销最近 1 次</button>
      <button data-act="undoSnap" data-arg="3" style="border-color:#cf222e;color:#cf222e;">撤销最近 3 次</button>
      <button data-act="undoSnap" data-arg="5">撤销最近 5 次</button>
    </div>
    <div id="snlist"></div>
  </div>
</div>
<div id="chgs">
  <div class="card">
    <div style="display:flex; align-items:center; justify-content:space-between;">
      <h3>工作区内修改（人工复核）</h3>
      <button class="closebtn" data-act="closeChanges" title="关闭（Esc）">✕ 关闭</button>
    </div>
    <div class="hint">列出手动复核所需的最近改动。回滚用 <b>python agent.py --undo</b>。</div>
    <div id="chglist"></div>
  </div>
</div>
<div id="tl">
  <div class="card">
    <div style="display:flex; align-items:center; justify-content:space-between;">
      <h3>执行轨迹（最近一次任务的逐轮耗时与 token）</h3>
      <button class="closebtn" data-act="closeTimeline" title="关闭（Esc）">✕ 关闭</button>
    </div>
    <div class="hint">蓝色=模型调用，灰色=工具调用，红色=失败/阻塞。条形长度按耗时等比缩放；输入 token 含整段上下文，缓存命中越多越省。</div>
    <div id="tlsvc"></div>
    <div id="tlsum" class="tl-sum"></div>
    <div id="tllist"></div>
  </div>
</div>
<div id="modal">
  <div class="card">
    <div style="display:flex; align-items:center; justify-content:space-between;">
      <h3>设置 · 模型提供商</h3>
      <button class="closebtn" data-act="closeSettings" title="关闭（Esc）">✕ 关闭</button>
    </div>
    <div class="hint">填入各提供商的 BASE_URL / API_KEY / 模型即可使用；点亮「使用中」的提供商对<b>新启动的会话</b>生效（运行中的会话不受影响）。配置保存在本程序同目录的 settings.json。</div>
    <div id="provs"></div>
    <div class="prov" style="margin-top:6px;">
      <span class="nm" style="flex:1;">沙箱模式（Docker 容器内运行引擎）
        <small id="sbHint">隔离宿主机文件与 Docker：模型只能操作所选项目目录</small>
      </span>
      <button id="sbBtn" data-act="toggleSandbox">检查中…</button>
    </div>
    <button style="width:100%; border-style:dashed;" data-act="showForm" data-arg="-1">＋ 添加模型提供商</button>
    <div id="form">
      <input type="hidden" id="f_index">
      <label>名称（自定义，如 DeepSeek / GLM / 千问）</label>
      <input id="f_name" placeholder="DeepSeek">
      <label>BASE_URL</label>
      <input id="f_url" placeholder="https://api.deepseek.com">
      <label>API_KEY</label>
      <input id="f_key" type="password" placeholder="sk-...">
      <label>模型（可点「获取模型」下拉选择，也可手动输入）</label>
      <div style="display:flex; gap:6px;">
        <input id="f_model" list="f_models_list" placeholder="deepseek-chat" style="flex:1;">
        <button data-act="fetchModels" style="flex:none;">获取模型</button>
      </div>
      <div id="f_sugs" style="display:none;"></div>
      <datalist id="f_models_list"></datalist>
      <label>规划模型（可选，留空则与模型一致）</label>
      <input id="f_planner" list="f_models_list2" placeholder="例: deepseek-reasoner">
      <datalist id="f_models_list2"></datalist>
      <label>推理强度（可选，支持 o1/o3/deepseek-reasoner）</label>
      <select id="f_reasoning" style="width:100%; box-sizing:border-box; border:1px solid var(--line);
        border-radius:6px; padding:7px 10px; font-size:13px; background:#fff;">
        <option value="">不设置（默认）</option>
        <option value="low">low（快速）</option>
        <option value="medium">medium（均衡）</option>
        <option value="high">high（深度推理）</option>
      </select>
      <div class="err" id="f_err"></div>
      <div class="row">
        <button data-act="hideForm">取消</button>
        <button style="border-color:var(--acc); color:var(--acc);" data-act="saveProv">保存</button>
      </div>
    </div>
  </div>
</div>
<div id="dlg">
  <div class="card">
    <h3 id="dlgTitle">确认</h3>
    <div id="dlgMsg"></div>
    <input id="dlgInput" type="text">
    <div class="row">
      <button id="dlgCancel">取消</button>
      <button id="dlgOk" style="border-color:var(--acc); color:var(--acc);">确定</button>
    </div>
  </div>
</div>
<script>
window.__jsErrors = [];
window.onerror = function(msg, src, line){
  var t = msg + ' @' + String(src || '').split('/').pop() + ':' + line;
  window.__jsErrors.push(t);
  try { add(['[界面脚本错误] ' + t]); } catch(_) {}
  return true;
};
window.addEventListener('unhandledrejection', function(ev){
  var m = (ev.reason && ev.reason.message) ? ev.reason.message : String(ev.reason);
  window.__jsErrors.push(m);
  try { add(['[界面调用失败] ' + m]); } catch(_) {}
});
</script>
<script>
let awaiting = false;
let stick = true;
let projects = [], selected = null;
let expanded = new Set(), showAll = new Set();
const PREVIEW = 5;
const log = document.getElementById('log');
log.addEventListener('scroll', function(){
  stick = log.scrollHeight - log.scrollTop - log.clientHeight < 40;
  if(stick) unseenAssistant = false;
  refreshJump();
});
function refreshJump(){
  const j = document.getElementById('jump');
  j.style.display = (!stick && (lastUserEl || unseenAssistant)) ? 'flex' : 'none';
  j.title = unseenAssistant ? '有新输出，点击跳到最新' : '回到我上一条消息';
  if(j.lastChild) j.lastChild.nodeValue = unseenAssistant ? '有新输出，点击查看' : '上一条消息';
}
function jumpToLast(){
  if(unseenAssistant){
    unseenAssistant = false;
    stick = true;
    log.scrollTop = log.scrollHeight;
    refreshJump();
    return;
  }
  stick = false;
  if(lastUserEl) lastUserEl.scrollIntoView({block: 'start'});
  refreshJump();
}
let lastUserEl = null;
let unseenAssistant = false;                     // 新输出到达但用户没在底部
let doneAt = 0;                                  // 最近一次"本轮完成"时间（状态栏提示）
let streamEl = null;                             // 当前流式增量块（打字机）
const DELTA = '@@PI-DELTA@@';
const TOOL = '@@PI-TOOL@@';
const STATUS = '@@PI-STATUS@@';
const THINK = '@@PI-THINK@@';
const EDIT = '@@PI-EDIT@@';
let pendingDiff = null;                           // 最近收到的 diff（待审批时渲染）
// CSP 硬化：静态 HTML 与模板串里的 onclick 全部改为 data-act 事件委托。
// 处理函数在点击时经 window 名字解析——bridge.js 对 openSettings/
// toggleModelMenu/checkUpdate/pick 等的运行时覆盖因此保持生效。
// 数字形 data-arg（undoSnap/showForm 的 1/-1）自动转 Number，其余原样传字符串。
document.addEventListener('click', function(e){
  const el = e.target.closest('[data-act]');
  if(!el) return;
  const fn = window[el.dataset.act];
  if(typeof fn !== 'function') return;
  let arg = el.dataset.arg;
  if(arg !== undefined && arg !== '' && !isNaN(arg)) arg = Number(arg);
  fn(arg, el, e);
});
function pickImage(){ document.getElementById('imgfile').click(); }
function showDiffCard(data, container){
  const card = document.createElement('div');
  card.className = 'chg';
  card.style.margin = '4px 0 6px 0';
  card.style.borderLeft = '3px solid var(--acc)';
  const det = document.createElement('details');
  det.open = true;                              // 默认展开，用户看完可折叠
  det.style.padding = '6px 10px';
  const sum = document.createElement('summary');
  sum.style.cursor = 'pointer';
  sum.style.outline = 'none';
  sum.style.fontSize = '12px';
  sum.innerHTML = '<b></b> <small></small>';
  sum.querySelector('b').textContent = data.file;
  sum.querySelector('small').textContent = '+' + data.added + '/' + '-' + data.deleted
    + (data.hunks && data.hunks.length > 1 ? ' · ' + data.hunks.length + ' 块' : '');
  det.appendChild(sum);
  const pre = document.createElement('pre');
  pre.className = 'diff';
  // 逐块渲染：有 hunks 数组时每块标号，单块/无 hunks 时退回整体渲染
  if(data.hunks && data.hunks.length > 1){
    data.hunks.forEach(function(h, i){
      const hdr = document.createElement('div');
      hdr.className = 'd-hunk';
      hdr.textContent = '[' + (i + 1) + '] ' + h.header;
      pre.appendChild(hdr);
      h.body.forEach(function(line){
        const row = document.createElement('div');
        if(line.charAt(0) === '+') row.className = 'd-add';
        else if(line.charAt(0) === '-') row.className = 'd-del';
        row.textContent = line.length ? line : ' ';
        pre.appendChild(row);
      });
    });
  } else {
    renderDiffLines(pre, data.preview || '');
  }
  det.appendChild(pre);
  card.appendChild(det);
  container.appendChild(card);
}
function addEditLine(ev){
  const d = document.createElement('div');
  d.className = 'edit-line';
  d.appendChild(document.createTextNode('✏ 编辑 '));
  const f = document.createElement('span');
  f.className = 'ef'; f.textContent = ev.file || '';
  d.appendChild(f);
  if(ev.added){
    const a = document.createElement('span');
    a.className = 'ea'; a.textContent = ' +' + ev.added;
    d.appendChild(a);
  }
  if(ev.deleted){
    const del = document.createElement('span');
    del.className = 'ed'; del.textContent = ' -' + ev.deleted;
    d.appendChild(del);
  }
  log.appendChild(d);
}
const MD_TICK = String.fromCharCode(96);      // 反引号（避免正则字面量中出现反引号）
const MD_INLINE_RE = new RegExp(
    '(' + MD_TICK + '[^' + MD_TICK + '\n]+' + MD_TICK + '|\\*\\*[^*\\n]+\\*\\*)', 'g');
function mdInline(parent, text){
  // 行内标记：`code` 与 **bold**；逐段 DOM 构建，零 innerHTML（不扩注入面）
  const parts = String(text).split(MD_INLINE_RE);
  for(const p of parts){
    if(!p) continue;
    if(p.length > 2 && p[0] === MD_TICK && p[p.length-1] === MD_TICK){
      const c = document.createElement('code'); c.className = 'md-inline';
      c.textContent = p.slice(1, -1); parent.appendChild(c);
    } else if(p.length > 4 && p.slice(0,2) === '**' && p.slice(-2) === '**'){
      const b = document.createElement('b'); b.textContent = p.slice(2, -2);
      parent.appendChild(b);
    } else {
      parent.appendChild(document.createTextNode(p));
    }
  }
}
function renderMarkdownInto(el, text){
  // 迷你 markdown：围栏代码块/行内码/加粗/标题/列表。流式过程中保持原始
  // 打字机文本，本轮流结束（首个非增量行）时把累积文本重建为结构化 DOM。
  // 解析或构建出任何异常 → 退化为原始纯文本（不丢内容）。
  try {
    el.textContent = '';
    const lines = String(text).split('\n');
    let code = null, mcl = null;
    for(const raw of lines){
      const l = raw.replace(/\s+$/, '');
      if(l.trim().slice(0,3) === '```'){
        if(code){ el.appendChild(code); code = null; mcl = null; }
        else {
          code = document.createElement('pre'); code.className = 'md-code';
          mcl = document.createElement('span'); mcl.className = 'mcl';
          mcl.textContent = l.trim().slice(3) || '代码';
          code.appendChild(mcl);
          code.appendChild(document.createTextNode('\n'));
        }
        continue;
      }
      if(code){ code.appendChild(document.createTextNode(raw + '\n')); continue; }
      if(!l.trim()){ el.appendChild(document.createElement('br')); continue; }
      const h = l.match(/^(#{1,4})\s+(.*)$/);
      if(h){
        const d = document.createElement('div'); d.className = 'md-h';
        d.style.fontSize = (17 - h[1].length) + 'px';
        mdInline(d, h[2]); el.appendChild(d); continue;
      }
      const li = l.match(/^\s*([-*•]|\d+\.)\s+(.*)$/);
      if(li){
        const d = document.createElement('div'); d.className = 'md-li';
        d.textContent = '• '; mdInline(d, li[2]); el.appendChild(d); continue;
      }
      const d = document.createElement('div');
      mdInline(d, l); el.appendChild(d);
    }
    if(code) el.appendChild(code);        // 未闭合代码块原样收尾，不吞内容
  } catch(e) { el.textContent = text; }
}
function handleLine(l){
  // 引擎提示符（"任务> "）在管道模式无回显换行，协议行可能挂在它后面 → 先剥离
  l = l.replace(/^\s*任务>\s?/, '');
  const ti = l.indexOf('@@PI-TOOL@@');
  const di = l.indexOf(DELTA);
  // 哨兵不要求行首（防御性：任何前缀残留都能正确处理）
  if(di >= 0 && (ti < 0 || di < ti)){
    let chunk = '';
    try { chunk = JSON.parse(l.slice(di + DELTA.length)); } catch(e) { return; }
    hideThink(); activityStart('正在输出', false);
    if(!streamEl){
      streamEl = document.createElement('div');
      streamEl.className = 'stream';
      log.appendChild(streamEl);
    }
    streamEl.textContent += chunk;
    return;
  }
  if(streamEl){
    renderMarkdownInto(streamEl, streamEl.textContent);
    streamEl.classList.add('stream-md');      // 渲染完成后撤掉打字机光标
    streamEl = null;
  }          // 非增量行 = 本轮流式结束 → 累积文本渲染成 markdown
  if(l.indexOf('@@PI-PLAN@@') >= 0){ refreshPlan(); return; }
  if(l.indexOf('@@PI-STATUS@@') >= 0){
    let st = null;
    try { st = JSON.parse(l.slice(l.indexOf(STATUS) + STATUS.length)); } catch(e) { return; }
    if(st.state === 'thinking'){ activityStart('正在思考', true); }
    else if(st.state === 'idle'){
      activityStop(); hideThink();
      doneAt = Date.now();
      const d = document.createElement('div');
      d.className = 't-done';
      d.textContent = '── 本轮完成 ──';
      log.appendChild(d);
      if(stick) log.scrollTop = log.scrollHeight;
      refreshJump();
    }
    return;
  }
  if(l.indexOf('@@PI-THINK@@') >= 0){
    activityStart('正在思考', false);
    try { showThink(JSON.parse(l.slice(l.indexOf(THINK) + THINK.length))); } catch(e) {}
    return;
  }
  if(ti >= 0){
    let ev = null;
    try { ev = JSON.parse(l.slice(ti + TOOL.length)); } catch(e) { return; }
    activityStart('执行 ' + ev.tool, true);
    hideThink();
    const det = document.createElement('details');
    det.className = 'toolcall';
    const sum = document.createElement('summary');
    sum.textContent = '[' + ev.agent + '] ' + ev.tool + '(' + ev.preview + ')';
    const cpy = document.createElement('span');
    cpy.textContent = ' 复制';
    cpy.style.cssText = 'color:var(--acc);font-size:11px;cursor:pointer;margin-left:8px;';
    cpy.onclick = function(e){
      e.preventDefault();
      e.stopPropagation();
      var text = (ev.full || '') + String.fromCharCode(10);
      var ta = document.createElement('textarea');
      ta.value = text; ta.style.position = 'fixed'; ta.style.left = '-9999px';
      document.body.appendChild(ta);
      ta.select();
      try { document.execCommand('copy'); cpy.textContent = ' ✓已复制'; }
      catch(_) { cpy.textContent = ' 复制失败'; }
      document.body.removeChild(ta);
      setTimeout(function(){ cpy.textContent = ' 复制'; }, 1200);
    };
    sum.appendChild(cpy);
    det.appendChild(sum);
    const pre = document.createElement('pre');
    pre.textContent = ev.chars > 6000
      ? ev.full + String.fromCharCode(10) + '…（共 ' + ev.chars + ' 字符，仅显示前 6000）'
      : ev.full;
    det.appendChild(pre);
    log.appendChild(det);
    return;
  }
  const ei = l.indexOf(EDIT);
  if(ei >= 0){
    // 编辑完成事件 → 紧凑的「编辑 <文件> +N -N」列表行（参考主流客户端的改动流）
    try { addEditLine(JSON.parse(l.slice(ei + EDIT.length))); } catch(e){}
    return;
  }
  const df = l.indexOf('@@PI-DIFF@@');
  if(df >= 0){
    try {
      pendingDiff = JSON.parse(l.slice(df + 11));
      // 把 diff 卡片直接渲染到聊天日志里（Codex 风格）
      showDiffCard(pendingDiff, log);
      if(stick) log.scrollTop = log.scrollHeight;
    } catch(e){}
    return;
  }
  const d = document.createElement('div');
  if(l.indexOf('> ') === 0){ d.className = 'in'; lastUserEl = d; }
  else if(l.indexOf('[调用]') === 0) d.className = 't-call';
  else if(l.indexOf('    └') === 0) d.className = 't-result';
  else if(l.indexOf('[用户]') === 0) d.className = 't-user';
  else if(l.indexOf('[助手]') === 0) d.className = 't-assist';
  log.appendChild(d); d.textContent = l;
}
function add(lines){
  if(!lines.length) return;
  for(const l of lines){
    try { handleLine(l); }
    catch(e) {
      window.__jsErrors.push('handleLine: ' + (e && e.message ? e.message : e));
    }
  }
  if(stick) log.scrollTop = log.scrollHeight;
}
const SPIN = ['⠋','⠙','⠹','⠸','⠼','⠴','⠦','⠧','⠇','⠏'];
let actTimer = null, actLabel = '', actStart = 0, actSpin = 0, thinkText = '';
let lastLineAt = Date.now(), isRunning = false, pollFails = 0;
let engineBusy = false;                          // 引擎在执行（thinking/idle 事件驱动）
function activityStart(label, reset){
  actLabel = label;
  if(reset || !actStart) actStart = Date.now();
  renderActivity();
  if(!actTimer) actTimer = setInterval(renderActivity, 110);
}
function renderActivity(){
  const el = document.getElementById('activity');
  if(!actStart){ el.textContent = ''; return; }
  // 引擎还活着、但长时间没有任何输出：明确提示，而不是一直"等待模型"
  if(isRunning && Date.now() - lastLineAt > 90000){
    const idle = Math.floor((Date.now() - lastLineAt) / 1000);
    const what = actLabel && actLabel !== '启动中…' ? actLabel : '引擎';
    el.textContent = '⚠ ' + what + ' 已 ' + idle +
      's 无输出（工具或模型可能仍在运行；可点停止）';
    return;
  }
  actSpin = (actSpin + 1) % SPIN.length;
  const secs = Math.floor((Date.now() - actStart) / 1000);
  el.textContent = SPIN[actSpin] + ' ' + actLabel + (secs >= 1 ? ' ' + secs + 's' : '');
}
function activityStop(){
  if(actTimer){ clearInterval(actTimer); actTimer = null; }
  actStart = 0; actLabel = ''; actSpin = 0;
  document.getElementById('activity').textContent = '';
}
function showThink(text){
  const box = document.getElementById('thinkbox');
  thinkText = (thinkText + text).slice(-4000);      // 只保留最近 4000 字符
  box.style.display = 'block';
  box.textContent = '';
  const lab = document.createElement('span');
  lab.className = 'tlabel';
  lab.textContent = '正在思考';
  box.appendChild(lab);
  box.appendChild(document.createTextNode(String.fromCharCode(10) + thinkText));
  box.scrollTop = box.scrollHeight;
}
function hideThink(){
  const box = document.getElementById('thinkbox');
  box.style.display = 'none'; box.textContent = ''; thinkText = '';
}
function setStatus(r){
  const s = document.getElementById('status');
  const busy = !!r.busy;                        // 引擎在执行（≠ 进程存活：空闲等待时也能发）
  if(awaiting) s.textContent = '待审批';
  else if(busy) s.textContent = '● 工作中';
  else if(doneAt && Date.now() - doneAt < 60000) s.textContent = '空闲 · 本轮完成';
  else s.textContent = r.running ? '待输入' : '空闲';
  s.className = busy ? 'run' : '';
  // 右下角单按钮：空闲/待输入=发送；执行中/待审批=停止
  // （进程存活但空闲时必须能直接发，否则只能"停止再发送"——回归 R68）
  const go = document.getElementById('go');
  const stop = awaiting || busy;
  go.textContent = stop ? '■' : '➤';
  go.className = stop ? 'stop' : '';
  go.title = stop ? '停止引擎进程树' : '发送';
}
function goOrStop(){
  if(awaiting || engineBusy){ stopAll(); } else { send(); }
}
function effortLabel(e){
  return ({low:'低', medium:'中', high:'最高'})[e] || '';
}
async function refreshModelTag(){
  try {
    const m = await pywebview.api.active_model();
    const el = document.getElementById('modelTag');
    el.textContent = '';
    const b = document.createElement('b');
    b.textContent = m.model || '未配置模型';
    el.appendChild(b);
    const eff = effortLabel(m.effort);
    if(eff) el.appendChild(document.createTextNode(' ' + eff));
  } catch(e) {}
}
function closeModelMenu(){
  const m = document.getElementById('modelMenu');
  if(m) m.style.display = 'none';
}
async function toggleModelMenu(){
  const m = document.getElementById('modelMenu');
  if(m.style.display === 'block'){ m.style.display = 'none'; return; }
  m.style.display = 'block';
  await renderModelMenu();
}
async function renderModelMenu(){
  // 快速切换菜单：列出已配置的提供商一键切换；不再让"换个模型"被迫进设置弹窗
  const m = document.getElementById('modelMenu');
  m.innerHTML = '';
  const head = document.createElement('div');
  head.className = 'mm-head';
  head.textContent = '切换模型（对新启动的会话生效）';
  m.appendChild(head);
  const list = await pywebview.api.list_providers();
  if(!list.length){
    const empty = document.createElement('div');
    empty.className = 'mm-head';
    empty.textContent = '还没有配置提供商——点下方「管理提供商」添加。';
    m.appendChild(empty);
  }
  for(const p of list){
    const it = document.createElement('div');
    it.className = 'mm-item' + (p.active ? ' act' : '');
    const mt = document.createElement('span');
    mt.className = 'mt';
    const b = document.createElement('b');
    b.textContent = p.model || '（未填模型）';
    mt.appendChild(b);
    if(p.name){
      const s = document.createElement('span');
      s.className = 'ms'; s.textContent = ' · ' + p.name;
      mt.appendChild(s);
    }
    it.appendChild(mt);
    if(p.active){
      const ck = document.createElement('span');
      ck.className = 'ms'; ck.textContent = '✓ 当前';
      it.appendChild(ck);
    }
    it.onclick = async function(){
      await pywebview.api.set_active_provider(p.index);
      add(['[模型切换] ' + (p.model || '') + '（对新启动的会话生效）']);
      refreshModelTag();
      closeModelMenu();
    };
    m.appendChild(it);
  }
  const sep = document.createElement('div');
  sep.className = 'mm-sep';
  m.appendChild(sep);
  const more = document.createElement('div');
  more.className = 'mm-item mg';
  more.textContent = '⇅ 更换当前厂商的模型…';
  more.onclick = function(){ pickActiveProviderModel(); };
  m.appendChild(more);
  const manage = document.createElement('div');
  manage.className = 'mm-item mg';
  manage.textContent = '⚙ 管理提供商（增删改）…';
  manage.onclick = function(){ closeModelMenu(); openSettings(); };
  m.appendChild(manage);
}
async function pickActiveProviderModel(){
  // 拉取当前激活厂商的 /models 列表，选一个直接改写该提供商的 model 字段
  const m = document.getElementById('modelMenu');
  m.innerHTML = '';
  const head = document.createElement('div');
  head.className = 'mm-head';
  head.textContent = '正在获取模型列表…';
  m.appendChild(head);
  const list = await pywebview.api.list_providers();
  const p = list.find(x => x.active);
  if(!p){
    head.textContent = '请先添加并启用一个提供商';
    return;
  }
  const key = await pywebview.api.get_provider_key(p.index);
  const r = await pywebview.api.fetch_models(p.base_url, key);
  m.innerHTML = '';
  const back = document.createElement('div');
  back.className = 'mm-item mg';
  back.textContent = '‹ 返回';
  back.onclick = function(){ renderModelMenu(); };
  m.appendChild(back);
  if(!r.ok){
    const err = document.createElement('div');
    err.className = 'mm-head';
    err.textContent = '获取失败：' + r.msg + '（可在设置中手动填写模型名）';
    m.appendChild(err);
    return;
  }
  const head2 = document.createElement('div');
  head2.className = 'mm-head';
  head2.textContent = (p.name || p.base_url) + ' · ' + r.models.length + ' 个模型';
  m.appendChild(head2);
  for(const name of r.models){
    const it = document.createElement('div');
    it.className = 'mm-item' + (name === p.model ? ' act' : '');
    const mt = document.createElement('span');
    mt.className = 'mt';
    mt.textContent = name;
    it.appendChild(mt);
    if(name === p.model){
      const ck = document.createElement('span');
      ck.className = 'ms'; ck.textContent = '✓ 当前';
      it.appendChild(ck);
    }
    it.onclick = async function(){
      const full = await pywebview.api.get_provider_key(p.index);
      await pywebview.api.save_provider(p.index, {
        name: p.name, base_url: p.base_url, api_key: full, model: name,
        planner_model: p.planner_model || '',
        reasoning_effort: p.reasoning_effort || ''});
      add(['[模型已切换] ' + name + '（对新启动的会话生效）']);
      refreshModelTag();
      closeModelMenu();
    };
    m.appendChild(it);
  }
}
// web 模式下这些轮询走 HTTP：上一帧未返回时不能重入——setInterval 不等
// await，公网 RTT 超过间隔时会用同一游标并发 poll，同一批行渲染两次
function guarded(fn){
  let busy = false;
  return async function(...args){
    if(busy) return;
    busy = true;
    try { return await fn(...args); }
    finally { busy = false; }
  };
}
const tick = guarded(async function(){
  try {
    const r = await pywebview.api.poll();
    awaiting = r.awaiting; isRunning = !!r.running; engineBusy = !!r.busy;
    if(r.lines && r.lines.length){
      lastLineAt = Date.now();
      if(!stick) unseenAssistant = true;     // 用户没在底部 → 提示有新输出
    }
    add(r.lines); setStatus(r.running);
    // 引擎已退出（点停止 / 崩溃）：不会再有 idle 信号，必须在这里复位，
    // 否则最后一次 thinking 会让指示器永远转下去（用户看到"已退出却还在思考"）。
    if(!r.running){ activityStop(); hideThink(); }
    document.getElementById('approve').style.display = r.awaiting ? 'flex' : 'none';
    if(r.awaiting && pendingDiff){
      document.getElementById('approveMsg').textContent =
        '⚠ ' + pendingDiff.file + '（+' + pendingDiff.added + '/' + pendingDiff.deleted + '），确认修改？';
    } else if(!r.awaiting){
      pendingDiff = null;
      document.getElementById('approveMsg').textContent =
        '⚠ 引擎在等待操作审批（危险命令 / 测试文件 / 依赖变更）';
    }
    refreshJump();
    pollFails = 0;
  } catch(e) {
    pollFails += 1;
    if(pollFails === 3){
      const msg = e && e.message ? e.message : String(e);
      window.__jsErrors.push('poll: ' + msg);
      add(['[界面轮询失败] ' + msg + '（自动重试中；若持续请重启程序）']);
    }
  }
});
let pendingImages = [];
function addImages(files){
  for(const f of files){
    if(!f.type || !f.type.startsWith('image/')){ add(['[跳过非图片文件] ' + f.name]); continue; }
    if(f.size > 4 * 1024 * 1024){ add(['[图片超 4MB 已跳过] ' + f.name]); continue; }
    if(pendingImages.length >= 4){ add(['[单条消息最多 4 张图片]']); break; }
    const rd = new FileReader();
    rd.onload = function(){ pendingImages.push(rd.result); renderImgs(); };
    rd.readAsDataURL(f);
  }
}
function renderImgs(){
  const box = document.getElementById('imgs');
  box.style.display = pendingImages.length ? 'block' : 'none';
  box.textContent = '';
  pendingImages.forEach(function(d, i){
    const w = document.createElement('span'); w.className = 'imgw';
    const im = document.createElement('img'); im.src = d;
    const x = document.createElement('span'); x.textContent = '✕';
    x.onclick = function(){ pendingImages.splice(i, 1); renderImgs(); };
    w.appendChild(im); w.appendChild(x); box.appendChild(w);
  });
}
async function send(){
  const t = document.getElementById('input');
  const text = t.value.trim();
  if(!text && !pendingImages.length) return;
  stick = true; streamEl = null; unseenAssistant = false; doneAt = 0;
  const imgs = pendingImages.slice();
  // 审批等待中：直接输入 y/n 走审批通道，不当作新任务
  if(awaiting && /^(y|yes|n|no)$/i.test(text) && !imgs.length){
    pendingDiff = null;
    await pywebview.api.answer(text.toLowerCase().charAt(0));
    t.value = '';
    document.getElementById('approve').style.display = 'none';
    awaiting = false;
    return;
  }
  const wasBusy = !!actStart;
  lastLineAt = Date.now();
  try {
    if(!awaiting){ await pywebview.api.ensure(); }
    const r = await pywebview.api.send(text, JSON.stringify(imgs));
    if(!r || !r.ok){
      t.value = text;                       // 发送失败不能静默丢输入
      pendingImages = imgs; renderImgs();
      activityStop(); setStatus(false);
      add(['[发送失败] ' + ((r && r.msg) || '引擎未运行，请稍后重试')]);
      return;
    }
  } catch(e) {
    t.value = text;
    pendingImages = imgs; renderImgs();
    activityStop(); setStatus(false);
    add(['[发送失败] ' + (e && e.message ? e.message : String(e))]);
    return;
  }
  pendingImages = []; renderImgs();
  t.value = '';
  activityStart(wasBusy ? '已送达当前任务' : '启动中…', true);
  if(wasBusy){
    const head = (text || '（图片）').split(String.fromCharCode(10))[0].slice(0, 60);
    add(['[已加入当前任务] ' + head + '（工具执行中会立即打断，否则稍后处理）']);
  }
  tick();
}
async function answer(c){ await pywebview.api.answer(c); }
async function pick(){
  const r = await pywebview.api.pick_folder();
  if(r.error){ add(['[打开项目失败] ' + r.error]); return; }
  if(!r.path) return;
  add(['[已打开项目] ' + r.path]);
  selected = r.path; expanded.add(r.path);
  refreshProjects();
}
async function selectProject(p){
  selected = p.path; expanded.add(p.path);
  const r = await pywebview.api.select_project(p.path);
  log.innerHTML = '';
  if(r.ok && r.trust === 'unknown'){
    const yes = await askConfirm('首次在此项目使用 jm。信任「' + p.name + '」吗？其 AGENTS.md 等指令文件将注入系统提示词（可能影响智能体行为）。', '信任项目');
    if(yes){
      await pywebview.api.trust_project(p.path, true);
      add(['[已信任项目] ' + p.name + '，项目指令将注入。']);
    } else {
      await pywebview.api.trust_project(p.path, false);
      add(['[未信任] ' + p.name + '，AGENTS.md 不会注入。']);
    }
  } else if(r.ok && r.trust === 'untrusted'){
    add(['[未信任项目] ' + p.name + '，AGENTS.md 未注入。']);
  }
  add(['[已切换到项目] ' + p.name]);
  refreshProjects();
}
async function removeProject(p, ev){
  ev.stopPropagation();
  const yes = await askConfirm('从工作区列表移除「' + p.name + '」？（不会删除磁盘上的任何文件）', '移除项目');
  if(!yes) return;
  await pywebview.api.remove_project(p.path);
  if(selected === p.path) selected = null;
  refreshProjects();
}
async function loadSess(file){
  log.innerHTML = ''; lastUserEl = null; streamEl = null; stick = true;
  const r = await pywebview.api.load_session(file);
  if(r.ok){ add(r.lines || []); }
  else { add(['[载入失败] ' + r.msg]); }   // 成功时转写本身就是反馈，不再刷提示行
  refreshJump();
}
async function newSess(){
  const am = document.getElementById('amode').value;
  const planMode = am === 'plan';
  const key = await pywebview.api.create_session(
    document.getElementById('mode').value,
    planMode ? 'ask' : am,
    am === 'readonly' || planMode,
    planMode ? 'plan' : '');          // 计划模式必须传 plan_phase，否则计划链路不启动
  log.innerHTML = ''; stick = true;
  const m = document.getElementById('amode').value;
  add(['[新会话] 权限模式：' + (m==='readonly'?'仅可查看':m==='yolo'?'完全权限':'工作区内修改') + '。发送任务后启动。']);
  refreshActive();
}
const refreshActive = guarded(async function(){
  const list = await pywebview.api.list_active();
  const box = document.getElementById('active'); box.innerHTML = '';
  for(const s of list){
    const d = document.createElement('div');
    d.className = 'a-item' + (s.current ? ' cur' : '');
    d.innerHTML = '<span class="dot"></span><span class="tt"></span><span class="cx" title="结束并移除">✕</span>';
    d.querySelector('.dot').textContent = s.awaiting ? '⏸' : (s.running ? '●' : '○');
    if(s.awaiting) d.querySelector('.dot').className = 'dot wait';
    else if(s.running) d.querySelector('.dot').className = 'dot run';
    d.querySelector('.tt').textContent = s.title;
    d.title = (s.mode==='team'?'团队':'单智能体') + ' · ' +
      (s.readonly ? '仅可查看' : s.approval==='yolo' ? '完全权限' : '工作区内修改');
    d.onclick = async function(){
      const r = await pywebview.api.switch_session(s.key);
      log.innerHTML = ''; lastUserEl = null; streamEl = null; stick = true;
      add(r.lines || []);                          // 渲染该会话全部可见历史
      add(['[已切换会话] ' + s.title]);
      refreshJump();
    };
    d.querySelector('.cx').onclick = async function(ev){
      ev.stopPropagation();
      await pywebview.api.close_session(s.key);
      add(['[已结束会话] ' + s.title]);
      refreshActive();
    };
    box.appendChild(d);
  }
});
async function openSettings(){
  document.getElementById('modal').style.display = 'flex';
  await renderProvs();
  refreshSandbox();
}
function closeSettings(){
  document.getElementById('modal').style.display = 'none';
  hideForm();
}
function closeChanges(){
  document.getElementById('chgs').style.display = 'none';
}
function anyOverlayOpen(){
  return document.getElementById('modal').style.display === 'flex' ||
         document.getElementById('chgs').style.display === 'flex' ||
         document.getElementById('tl').style.display === 'flex' ||
         document.getElementById('undo').style.display === 'flex';
}
function closeTopOverlay(){
  const und = document.getElementById('undo');
  if(und.style.display === 'flex'){ closeUndo(); return; }
  const tl = document.getElementById('tl');
  if(tl.style.display === 'flex'){ closeTimeline(); return; }
  const chg = document.getElementById('chgs');
  if(chg.style.display === 'flex'){ closeChanges(); return; }
  if(document.getElementById('modal').style.display === 'flex') closeSettings();
}
const _chgsEl = document.getElementById('chgs');
if(_chgsEl) _chgsEl.addEventListener('click', function(e){
  if(e.target === this) closeChanges();      // 点遮罩空白处关闭
});
const _modal = document.getElementById('modal');
if(_modal) _modal.addEventListener('click', function(e){
  if(e.target === this) closeSettings();          // 只在点到遮罩本身时关闭
});
const _tlEl = document.getElementById('tl');
if(_tlEl) _tlEl.addEventListener('click', function(e){
  if(e.target === this) closeTimeline();
});
const _undoEl = document.getElementById('undo');
if(_undoEl) _undoEl.addEventListener('click', function(e){
  if(e.target === this) closeUndo();
});
document.addEventListener('keydown', function(e){
  if(e.key === 'Escape'){
    const dlg = document.getElementById('dlg');
    if(dlg && dlg.style.display === 'flex'){ dlgClose(false); return; }
    const mm = document.getElementById('modelMenu');
    if(mm && mm.style.display === 'block'){ closeModelMenu(); return; }
    if(anyOverlayOpen()) closeTopOverlay();
  }
});
document.addEventListener('click', function(e){
  // 点菜单/模型标签以外的地方：收起快速切换菜单
  const mm = document.getElementById('modelMenu');
  if(mm && mm.style.display === 'block' && !mm.contains(e.target)
     && !(e.target.closest && e.target.closest('#modelTag'))){
    closeModelMenu();
  }
});
function hideForm(){
  document.getElementById('form').style.display = 'none';
  document.getElementById('f_err').style.display = 'none';
}
async function renderProvs(){
  const list = await pywebview.api.list_providers();
  const box = document.getElementById('provs'); box.innerHTML = '';
  if(!list.length){
    box.innerHTML = '<div class="hint">还没有提供商——点下方添加，或把 .env 放到本程序同目录。</div>';
  }
  for(const p of list){
    const d = document.createElement('div');
    d.className = 'prov' + (p.active ? ' act' : '');
    d.innerHTML = '<span class="nm"></span>'
      + (p.active ? '<span class="badge">使用中</span>' : '<button class="use" data-act="useProv" data-arg="' + p.index + '">使用</button>')
      + '<button data-act="editProv" data-arg="' + p.index + '">编辑</button>'
      + '<button class="del" data-act="delProv" data-arg="' + p.index + '">删除</button>';
    const nm = d.querySelector('.nm');
    nm.textContent = p.name;          // textContent：name/url 来自 settings.json，防注入
    const small = document.createElement('small');
    small.textContent = p.model + ' · ' + p.base_url + ' · ' + p.key_hint;
    nm.appendChild(small);
    box.appendChild(d);
  }
}
function showForm(index, p){
  document.getElementById('form').style.display = 'block';
  document.getElementById('f_index').value = (p ? index : '');
  document.getElementById('f_name').value = p ? p.name : '';
  document.getElementById('f_url').value = p ? p.base_url : '';
  document.getElementById('f_key').value = p ? p.api_key : '';
  document.getElementById('f_model').value = p ? p.model : '';
  document.getElementById('f_planner').value = p ? (p.planner_model || '') : '';
  document.getElementById('f_reasoning').value = p ? (p.reasoning_effort || '') : '';
  document.getElementById('f_err').style.display = 'none';
}
async function editProv(index){
  const list = await pywebview.api.list_providers();
  const p = list.find(x => x.index === index);
  if(!p) return;
  const full = await pywebview.api.get_provider_key(index);   // 取完整 Key 回填
  showForm(index, {...p, api_key: full});
}
async function delProv(index){
  if(!(await askConfirm('删除该提供商？', '删除提供商'))) return;
  await pywebview.api.delete_provider(index);
  renderProvs();
  refreshModelTag();
}
async function useProv(index){
  await pywebview.api.set_active_provider(index);
  add(['[模型切换] 对新启动的会话生效。']);
  renderProvs();
  refreshModelTag();
}
async function fetchModels(){
  const url = document.getElementById('f_url').value;
  const key = document.getElementById('f_key').value;
  const err = document.getElementById('f_err');
  err.style.display = 'block'; err.style.color = 'var(--dim)';
  err.textContent = '正在获取模型列表…';
  const r = await pywebview.api.fetch_models(url, key);
  const dl = document.getElementById('f_models_list'); dl.innerHTML = '';
  const sugs = document.getElementById('f_sugs'); sugs.innerHTML = '';
  if(!r.ok){
    err.className = 'err'; err.style.color = '#cf222e';
    err.textContent = '获取失败：' + r.msg + '（仍可手动输入模型名）';
    sugs.style.display = 'none';
    return;
  }
  for(const m of r.models){
    const o = document.createElement('option'); o.value = m; dl.appendChild(o);
    const o2 = document.createElement('option'); o2.value = m;
    document.getElementById('f_models_list2').appendChild(o2);
  }
  // 自定义建议列表：不依赖原生 datalist 弹层（WebView2 下偶发不显示）
  // 点击后同时填入模型和规划模型两个字段
  for(const m of r.models){
    const it = document.createElement('div');
    it.className = 'sug'; it.textContent = m;
    it.onclick = function(){
      document.getElementById('f_model').value = m;
      document.getElementById('f_planner').value = m;
      sugs.style.display = 'none';
    };
    sugs.appendChild(it);
  }
  sugs.style.display = 'block';
  err.className = 'err ok';
  err.textContent = '获取到 ' + r.models.length + ' 个模型，点击下方列表选择（或手动输入）';
}
async function saveProv(){
  const payload = {
    name: document.getElementById('f_name').value,
    base_url: document.getElementById('f_url').value,
    api_key: document.getElementById('f_key').value,
    model: document.getElementById('f_model').value,
    planner_model: document.getElementById('f_planner').value,
    reasoning_effort: document.getElementById('f_reasoning').value,
  };
  const idx = document.getElementById('f_index').value;
  const r = await pywebview.api.save_provider(idx === '' ? null : parseInt(idx), payload);
  if(!r.ok){
    const e = document.getElementById('f_err');
    e.textContent = r.msg; e.style.display = 'block';
    return;
  }
  hideForm(); renderProvs();
  refreshModelTag();
}
async function reviewChanges(){
  add(['[审查中] 独立审查者（强模型+只读）正在复核最近改动，约 1~2 分钟…']);
  const r = await pywebview.api.run_review();
  if(r.verdict === 'PASS'){
    add(['[审查结论] PASS —— ' + (r.issues ? '' : '未发现高信号问题。')]);
  } else {
    add(['[审查结论] ' + r.verdict + ' —— 建议阅读审查报告并要求修复，必要时 --undo 回滚。']);
  }
  if(r.text) add(r.text.split(String.fromCharCode(10)));
  if(r.file) add(['[审查报告] ' + r.file]);
}
let sandboxOn = false;
async function refreshSandbox(){
  const st = await pywebview.api.sandbox_status();
  sandboxOn = !!st.enabled;
  const btn = document.getElementById('sbBtn');
  const hint = document.getElementById('sbHint');
  if(!st.ok){
    btn.textContent = '不可用';
    btn.disabled = true;
    hint.textContent = st.msg;
  } else {
    btn.disabled = false;
    btn.textContent = sandboxOn ? '已开启 ✓' : '已关闭';
    btn.style.color = sandboxOn ? 'var(--ok)' : '';
    hint.textContent = sandboxOn
      ? (st.hint || '引擎在容器内运行（仅挂载项目目录，无 Docker/数据库访问）')
      : '隔离宿主机文件与 Docker：模型只能操作所选项目目录';
  }
}
async function toggleSandbox(){
  if(!sandboxOn){
    const st = await pywebview.api.sandbox_status();
    if(!st.ok || !st.image){
      add(['[沙箱] ' + (st.msg || '') + (st.hint ? ' ' + st.hint : '')]);
      return;
    }
  }
  await pywebview.api.set_sandbox(!sandboxOn);
  await refreshSandbox();
  add(['[沙箱] ' + (sandboxOn ? '已开启：新会话的引擎将在容器内运行' : '已关闭：引擎直接在宿主机运行')]);
}
function renderDiffLines(container, text){
  container.textContent = '';
  const lines = text.split(String.fromCharCode(10));
  for(const line of lines){
    const row = document.createElement('div');
    if(line.indexOf('+++') === 0 || line.indexOf('---') === 0){
      row.className = 'd-file';
    } else if(line.indexOf('@@') === 0){
      row.className = 'd-hunk';
    } else if(line.charAt(0) === '+'){
      row.className = 'd-add';
    } else if(line.charAt(0) === '-'){
      row.className = 'd-del';
    }
    row.textContent = line.length ? line : ' ';
    container.appendChild(row);
  }
}
let dismissedPlanSig = '';            // 用户手动关闭的计划签名：内容不变就不再弹回
function planSig(r){
  const p = r && r.plan;
  return p ? ((p.updated || '') + ':' + r.done + '/' + r.total) : '';
}
const refreshPlan = guarded(async function(){
  const r = await pywebview.api.get_plan();
  const box = document.getElementById('planbox');
  // 引擎停止 / 计划已全部完成 / 用户关闭过这一版本 → 不显示
  // （此前"继续规划"只隐藏 3 秒就被下一轮轮询弹回，卡片永远挂在顶部）
  if(!r || !r.plan || !isRunning || r.complete || planSig(r) === dismissedPlanSig){
    box.style.display = 'none'; return;
  }
  box.style.display = 'block';
  const p = r.plan;
  box.innerHTML = '';
  const head = document.createElement('div');
  head.className = 'plan-head';
  const ht = document.createElement('span');
  ht.textContent = '计划 ' + r.done + '/' + r.total +
    (p.approved ? ' · 已批准' : '') + (r.blocked ? ' · 需要人工介入' : '');
  head.appendChild(ht);
  const close = document.createElement('button');
  close.className = 'plan-close';
  close.textContent = '✕ 关闭';
  close.title = '关闭卡片（计划内容有变化时会再次显示）';
  close.onclick = function(){ dismissedPlanSig = planSig(r); box.style.display = 'none'; };
  head.appendChild(close);
  box.appendChild(head);
  const ul = document.createElement('div');
  ul.className = 'plan-steps';
  for(const s of p.steps){
    const d = document.createElement('div');
    d.className = 'plan-step ' + s.status;
    d.textContent = (s.status === 'completed' ? '☑ ' :
                     s.status === 'in_progress' ? '◐ ' :
                     s.status === 'blocked' ? '⛔ ' : '☐ ') + s.id + '. ' + s.step +
                     (s.status === 'blocked' && s.reason ? '（阻塞: ' + s.reason + '）' : '');
    ul.appendChild(d);
  }
  box.appendChild(ul);
  if(r.blocked){
    const note = document.createElement('div');
    note.className = 'plan-note';
    const b = (r.blocked_steps && r.blocked_steps.length) ? r.blocked_steps[0] : null;
    note.textContent = '需要人工介入' + (b ? '：第 ' + b.id + ' 步「' + b.step + '」' +
      (b.reason ? ' — ' + b.reason : '') : '') + '。处理后让智能体继续，或继续规划调整步骤。';
    box.appendChild(note);
    const bar = document.createElement('div');
    bar.className = 'plan-actions';
    const b3 = document.createElement('button');
    b3.textContent = '继续规划';
    b3.onclick = function(){ dismissedPlanSig = planSig(r); box.style.display = 'none'; };
    bar.appendChild(b3);
    box.appendChild(bar);
  } else if(!r.complete && !p.approved){
    const bar = document.createElement('div');
    bar.className = 'plan-actions';
    const b1 = document.createElement('button');
    b1.textContent = '执行（保留上下文）';
    b1.onclick = function(){ approvePlan('keep'); };
    const b2 = document.createElement('button');
    b2.textContent = '清空上下文执行';
    b2.onclick = function(){ approvePlan('clear'); };
    const b3 = document.createElement('button');
    b3.textContent = '继续规划';
    b3.onclick = function(){ dismissedPlanSig = planSig(r); box.style.display = 'none'; };
    bar.appendChild(b1); bar.appendChild(b2); bar.appendChild(b3);
    box.appendChild(bar);
  }
});

async function approvePlan(mode){
  const r = await pywebview.api.approve_plan(mode);
  if(!r.ok){ add(['[执行计划失败] ' + r.msg]); return; }
  log.innerHTML = ''; lastUserEl = null; streamEl = null; stick = true;
  add([mode === 'clear'
        ? '[已批准] 在新会话中执行（上下文已清空，只带计划契约）'
        : '[已批准] 在当前上下文继续执行']);
  await pywebview.api.ensure();
  await pywebview.api.send('按已批准的计划开始实施。完成一步就用 update_plan 更新状态。');
  refreshActive(); refreshPlan(); tick();
}
async function rewindChat(){
  if(engineBusy || awaiting){
    add(['[回退对话] 引擎正在运行，无法回退——请先点右下角 ■ 停止当前任务再回退。']);
    return;
  }
  const n = await askPrompt('回退对话：撤销最近几个任务？\n\n仅回退对话历史，不会改动磁盘上的文件（回文件用「回滚」）。', '1', '回退对话');
  if(n === null) return;
  const k = parseInt(n) || 1;
  if(k < 1 || k > 9){ add(['[回退对话] 请输入 1-9 的数字']); return; }
  document.getElementById('input').value = '/rewind ' + k;
  await send();
}

async function showUndo(){
  const r = await pywebview.api.list_snapshots();
  const box = document.getElementById('snlist'); box.innerHTML = '';
  const list = r.snapshots || [];
  box.appendChild(document.createTextNode('共 ' + r.total + ' 个快照' +
    (list.length < r.total ? '（仅显示最近 ' + list.length + '）' : '')));
  if(!list.length){
    box.innerHTML += '<div class="hint" style="margin-top:6px;">还没有快照——开始编辑文件后自动生成。</div>';
  }
  box.appendChild(document.createElement('div'));
  for(const s of list){
    const d = document.createElement('div'); d.className = 'snap';
    d.innerHTML = '<span class="s-tm"></span><span class="s-p"></span><span class="s-kind"></span>';
    d.querySelector('.s-tm').textContent = s.time.slice(11, 19);
    d.querySelector('.s-p').textContent = s.file;
    d.querySelector('.s-kind').textContent = s.is_new ? '新建' : (s.kind === 'dir' ? '目录' : '文件');
    d.onclick = async function(){
      if(!(await askConfirm('回滚到该快照之前的状态，并撤销其后所有改动？', '回滚'))) return;
      const idx = list.indexOf(s);    // 列表 newest-first：点第 idx 项 = 撤销其后 idx+1 条
      const n = idx + 1;
      await undoSnap(n);
    };
    box.appendChild(d);
  }
  document.getElementById('undo').style.display = 'flex';
}

function closeUndo(){
  document.getElementById('undo').style.display = 'none';
}

async function undoSnap(n){
  n = parseInt(n) || 1;
  if(!(await askConfirm('撤销最近 ' + n + ' 次工具改动？文件会回到之前的版本。', '回滚'))) return;
  add(['[回滚中] 正在撤销最近 ' + n + ' 次改动…']);
  const r = await pywebview.api.restore_snapshot(n);
  if(r.ok){
    add((r.lines || ['[完成]']).map(function(l){ return '[回滚] ' + l; }));
  } else {
    add(['[回滚失败] ' + r.msg]);
  }
  await showUndo();
  refreshPlan();
}

async function showChanges(){
  const list = await pywebview.api.run_changes();
  const box = document.getElementById('chglist'); box.innerHTML = '';
  if(!list.length){
    box.innerHTML = '<div class="hint">还没有文件改动记录。</div>';
    document.getElementById('chgs').style.display = 'flex';
    return;
  }
  const hd = document.createElement('div');
  hd.className = 'ph';
  hd.innerHTML = '<b>' + list.length + ' 处改动</b><small>点击可复制 diff 文本</small>';
  box.appendChild(hd);
  const sr = document.createElement('div');
  sr.className = 'plan-actions';
  const rb = document.createElement('button');
  rb.textContent = '回滚面板';
  rb.onclick = function(){ closeChanges(); showUndo(); };
  sr.appendChild(rb);
  box.appendChild(sr);
  for(const e of list){
    const d = document.createElement('div'); d.className = 'chg';
    d.innerHTML = '<div class="ph"><b></b><small></small></div><pre></pre>';
    d.querySelector('b').textContent = e.path;
    d.querySelector('small').textContent = e.agent;
    const pre = d.querySelector('pre'); pre.className = 'diff';
    // 点击 diff 直接复制
    const diffText = e.diff || '（无 diff）';
    renderDiffLines(pre, diffText);
    pre.title = '点击复制 diff';
    pre.onclick = function(){
      copyText('diff ' + e.path + String.fromCharCode(10) + diffText);
      (function(){
        pre.title = '已复制';
        setTimeout(function(){ pre.title = '点击复制 diff'; }, 1500);
      })();
    };
    box.appendChild(d);
  }
  document.getElementById('chgs').style.display = 'flex';
}
function fmtTok(n){
  n = n || 0;
  if(n >= 1000000) return (n / 1000000).toFixed(1) + 'M';
  if(n >= 1000) return (n / 1000).toFixed(1) + 'k';
  return String(n);
}
function fmtMs(ms){
  ms = ms || 0;
  return ms >= 1000 ? (ms / 1000).toFixed(1) + 's' : ms + 'ms';
}
async function showTimeline(){
  const rows = await pywebview.api.run_timeline();
  const svc = await pywebview.api.list_services();
  renderServices(svc);
  const box = document.getElementById('tllist');
  const sum = document.getElementById('tlsum');
  box.innerHTML = ''; sum.innerHTML = '';
  if(!rows || !rows.length){
    box.innerHTML = '<div class="hint">还没有执行记录——跑一个任务后再看。</div>';
    document.getElementById('tl').style.display = 'flex';
    return;
  }
  let last = null;
  for(const r of rows){ if(r.kind === 'run_end') last = r; }
  const run = last
    ? rows.filter(function(r){ return !r.run_id || r.run_id === last.run_id; })
    : rows;
  let maxMs = 1, turns = 0, tools = 0, bad = 0;
  for(const r of run){
    if(r.kind === 'turn') turns++;
    if(r.kind === 'tool'){ tools++; if(!r.ok) bad++; }
    if((r.ms || 0) > maxMs) maxMs = r.ms;
  }
  function chip(label, value){
    const d = document.createElement('span');
    d.innerHTML = label + ' <b></b>';
    d.querySelector('b').textContent = value;
    sum.appendChild(d);
  }
  chip('总耗时', fmtMs(last ? last.ms : 0));
  chip('模型调用', turns + ' 次');
  chip('工具调用', tools + ' 次' + (bad ? '（失败 ' + bad + '）' : ''));
  chip('输入', fmtTok(last ? last.tokens_in : 0) + ' token');
  chip('输出', fmtTok(last ? last.tokens_out : 0) + ' token');
  let seq = 0;
  for(const r of run){
    if(r.kind === 'run_end'){
      const d = document.createElement('div');
      d.className = 'tl-row end';
      d.textContent = '任务结束：' + (r.status || '?') + ' · ' + (r.turns || 0) +
        ' 轮 · ' + fmtMs(r.ms) + ' · 共 ' + fmtTok(r.tokens_in) + ' in / ' +
        fmtTok(r.tokens_out) + ' out';
      box.appendChild(d);
      continue;
    }
    const d = document.createElement('div');
    d.className = 'tl-row ' + (r.kind === 'tool' ? 'tool' :
                               (r.kind === 'blocked' ? 'blocked' : 'model'));
    if(r.kind === 'tool' && !r.ok) d.className += ' bad';
    const tm = document.createElement('span'); tm.className = 'tm';
    tm.textContent = (r.time || '').length >= 19 ? r.time.slice(11, 19) : '';
    const lb = document.createElement('span'); lb.className = 'lb';
    if(r.kind === 'turn'){
      seq++;
      lb.textContent = '模型调用 #' + seq + (r.tools ? ' → ' + r.tools + ' 个工具' : '');
    } else if(r.kind === 'tool'){
      lb.textContent = (r.ok ? '' : '✗ ') + r.tool;
    } else {
      lb.textContent = '⛔ 计划阻塞（第 ' + r.step + ' 步）' +
        (r.reason ? ': ' + r.reason : '');
    }
    const bw = document.createElement('span'); bw.className = 'barwrap';
    const bar = document.createElement('span'); bar.className = 'bar';
    bar.style.width = Math.max(2, Math.round((r.ms || 0) / maxMs * 100)) + '%';
    bw.appendChild(bar);
    const ms = document.createElement('span'); ms.className = 'ms';
    ms.textContent = fmtMs(r.ms);
    const tk = document.createElement('span'); tk.className = 'tk';
    if(r.kind === 'turn'){
      tk.textContent = fmtTok(r.tokens_in) + ' in / ' + fmtTok(r.tokens_out) + ' out';
    } else if(r.kind === 'tool'){
      tk.textContent = (r.chars || 0) + ' 字符';
    }
    d.appendChild(tm); d.appendChild(lb); d.appendChild(bw); d.appendChild(ms); d.appendChild(tk);
    box.appendChild(d);
  }
  document.getElementById('tl').style.display = 'flex';
}
function renderServices(s){
  const box = document.getElementById('tlsvc');
  box.innerHTML = '';
  const list = (s && s.services) || [];
  const head = document.createElement('div');
  head.className = 'svc-h';
  head.textContent = '后台服务（' + list.length + '）' +
    (s && s.stale ? ' · 记录已过期' : '');
  box.appendChild(head);
  if(!list.length){
    const d = document.createElement('div');
    d.className = 'svc';
    d.textContent = '无。命令启动的后台进程会被引擎纳入管理，退出时自动清理。';
    box.appendChild(d);
    return;
  }
  if(s && s.stale){
    const d = document.createElement('div');
    d.className = 'svc';
    d.textContent = list.some(function(x){ return x.kept; })
      ? '其中标记「已保留」的服务在 jm 退出后仍在运行（PID 可能已变化，需手动停止）。'
      : '这些记录来自已退出的引擎，进程可能已被系统清理。';
    box.appendChild(d);
  }
  for(const it of list){
    const d = document.createElement('div');
    d.className = 'svc';
    const n = document.createElement('b');
    n.textContent = it.id + ' ';
    d.appendChild(n);
    d.appendChild(document.createTextNode(
      'pid ' + ((it.pids || []).join(',') || '-') +
      ((it.ports && it.ports.length) ? ' · 端口 ' + it.ports.join(',') : '') +
      (it.kept ? ' · 已保留（退出后继续运行）' : '') +
      ' · ' + (it.started || '') + ' · ' + (it.cmd || '')));
    box.appendChild(d);
  }
}
function closeTimeline(){
  document.getElementById('tl').style.display = 'none';
}
async function checkUpdate(silent){
  const r = await pywebview.api.check_update();
  if(r.status === 'latest' && !silent){
    add(['[更新] 已是最新版本 v' + VERSION]);
  }
  if(r.status === 'update'){
    add(['[更新] ' + r.msg + '（点击下载）']);
    if(r.url && await askConfirm(r.msg + ' 是否打开下载页？', '发现新版本')) window.open(r.url);
  }
  if(r.status === 'error' && !silent){
    add(['[更新] ' + r.msg]);
  }
}
let VERSION = '';

// 自定义模态对话框：pywebview 的 WebView 默认不启用原生 alert/confirm/prompt
// （EdgeChromium 下 prompt 直接返回 null、confirm 行为也不稳定，导致「点了没反应」），
// 统一换成 HTML 模态框——跨平台一致、样式可控、与整体 UI 风格统一。
let dlgResolve = null;
function askConfirm(msg, title){
  return new Promise(function(resolve){
    document.getElementById('dlgTitle').textContent = title || '确认';
    document.getElementById('dlgMsg').textContent = msg;
    document.getElementById('dlgInput').style.display = 'none';
    dlgResolve = resolve;
    document.getElementById('dlg').style.display = 'flex';
    document.getElementById('dlgOk').focus();
  });
}
function askPrompt(msg, def, title){
  return new Promise(function(resolve){
    document.getElementById('dlgTitle').textContent = title || '输入';
    document.getElementById('dlgMsg').textContent = msg;
    const inp = document.getElementById('dlgInput');
    inp.style.display = 'block';
    inp.value = def || '';
    dlgResolve = function(ok){ resolve(ok ? inp.value : null); };
    document.getElementById('dlg').style.display = 'flex';
    inp.focus(); inp.select();
  });
}
function dlgClose(ok){
  document.getElementById('dlg').style.display = 'none';
  if(dlgResolve){ const r = dlgResolve; dlgResolve = null; r(ok); }
}
document.getElementById('dlgOk').addEventListener('click', function(){ dlgClose(true); });
document.getElementById('dlgCancel').addEventListener('click', function(){ dlgClose(false); });
document.getElementById('dlgInput').addEventListener('keydown', function(e){
  if(e.key === 'Enter'){ e.preventDefault(); dlgClose(true); }
  else if(e.key === 'Escape'){ dlgClose(false); }
});
document.getElementById('dlg').addEventListener('click', function(e){
  if(e.target === this) dlgClose(false);      // 点遮罩取消
});

function copyText(text){
  var ta = document.createElement('textarea');
  ta.value = text; ta.style.position = 'fixed'; ta.style.left = '-9999px';
  document.body.appendChild(ta); ta.select();
  try { document.execCommand('copy'); return true; } catch(_) { return false; }
  finally { document.body.removeChild(ta); }
}

function copyLog(){
  const text = log.innerText;
  if(copyText(text)){ add(['[已复制输出到剪贴板]']); }
  else { fallbackCopy(text); }
}
function fallbackCopy(text){
  const ta = document.createElement('textarea');
  ta.value = text; document.body.appendChild(ta); ta.select();
  try { document.execCommand('copy'); add(['[已复制输出到剪贴板]']); }
  catch(e) { add(['[复制失败] ' + e]); }
  document.body.removeChild(ta);
}
log.addEventListener('keydown', function(e){
  if((e.ctrlKey || e.metaKey) && e.key === 'a'){
    e.preventDefault();
    const range = document.createRange();
    range.selectNodeContents(log);
    const sel = window.getSelection(); sel.removeAllRanges(); sel.addRange(range);
  }
});
function stopAll(){
  pywebview.api.stop().then(function(){
    awaiting = false;
    activityStop(); hideThink(); setStatus(false);
    document.getElementById('approve').style.display = 'none';
    document.getElementById('planbox').style.display = 'none';
    add(['[已停止当前引擎进程树]']);
    tick();
  });
}
const refreshProjects = guarded(async function(){
  try { projects = await pywebview.api.list_projects(); } catch(e) { return; }
  if(!selected && projects.length){
    selected = projects[0].path;
    expanded.add(selected);
    await pywebview.api.select_project(selected);
  }
  const box = document.getElementById('proj'); box.innerHTML = '';
  if(!projects.length) return;
  for(const p of projects){
    const row = document.createElement('div');
    row.className = 'p-item' + (p.path === selected ? ' sel' : '');
    const open = expanded.has(p.path);
    row.innerHTML = '<span class="tw">' + (open ? '▾' : '▸') + '</span>'
      + '<span class="ic">' + (open ? '📂' : '📁') + '</span>'
      + '<span class="pn"></span><span class="cnt"></span>'
      + '<span class="rm" title="从列表移除">✕</span>';
    row.children[2].textContent = p.name;
    row.children[3].textContent = p.sessions || '';
    row.onclick = function(){ selectProject(p); };
    row.children[4].onclick = function(ev){ removeProject(p, ev); };
    box.appendChild(row);
    if(p.path === selected && open){
      const ss = await pywebview.api.list_sessions();
      const shown = showAll.has(p.path) ? ss : ss.slice(0, PREVIEW);
      for(const s of shown){
        const it = document.createElement('div'); it.className = 's-item';
        it.innerHTML = '<span class="t"></span><span class="r"></span>'
          + '<span class="cx" title="删除此会话">✕</span>';
        it.children[0].textContent = s.title;
        it.children[1].textContent = s.rel;
        it.title = s.title + '（' + s.model + '）';
        it.onclick = function(){ loadSess(s.file); };
        it.children[2].onclick = async function(ev){
          ev.stopPropagation();
          if(!(await askConfirm('删除该会话？', '删除会话'))) return;
          await pywebview.api.delete_session(s.file);
          refreshProjects();
        };
        box.appendChild(it);
      }
      if(ss.length > PREVIEW && !showAll.has(p.path)){
        const more = document.createElement('div'); more.className = 'more';
        more.textContent = '展开其余 ' + (ss.length - PREVIEW) + ' 个会话';
        more.onclick = function(){ showAll.add(p.path); refreshProjects(); };
        box.appendChild(more);
      }
      if(ss.length > 0){
        const clr = document.createElement('div'); clr.className = 'more';
        clr.style.color = '#cf222e';
        clr.textContent = '清除全部 ' + ss.length + ' 个会话';
        clr.onclick = async function(){
          if(!(await askConfirm('永久删除该项目全部 ' + ss.length + ' 个历史会话？不可恢复。', '清除会话'))) return;
          const r = await pywebview.api.delete_sessions();
          add(['[会话清理] 已删除 ' + r.count + ' 个会话']);
          refreshProjects();
        };
        box.appendChild(clr);
      }
      if(!ss.length){
        const it = document.createElement('div'); it.className = 's-item';
        it.innerHTML = '<span class="t" style="color:var(--dim)">尚无会话——发送第一条任务吧</span>';
        box.appendChild(it);
      }
    }
  }
});


document.getElementById('input').addEventListener('keydown', function(e){
  if(e.key === 'Enter' && !e.shiftKey){ e.preventDefault(); send(); }
});
document.getElementById('input').addEventListener('paste', function(e){
  const items = (e.clipboardData || {}).items || [];
  const files = [];
  for(const it of items){
    if(it.type && it.type.indexOf('image/') === 0){
      const f = it.getAsFile(); if(f) files.push(f);
    }
  }
  if(files.length){ e.preventDefault(); addImages(files); }
});
document.getElementById('imgfile').addEventListener('change', function(){
  addImages(Array.from(this.files || [])); this.value = '';
});
window.addEventListener('pywebviewready', async function(){
  try {
    document.getElementById('ver').textContent = 'v' + await pywebview.api.version();
    VERSION = await pywebview.api.version();
    const e = await pywebview.api.env_check();
    if(!e.has_key){
      add(['[首次使用] 请添加模型提供商（API Key + BASE_URL）']);
      openSettings();                           // 直接打开设置，不用看文字说明
    }
  } catch(err) { add(['[初始化警告] ' + err]); }
  if(window.__jsErrors.length){
    add(['[启动脚本错误] ' + window.__jsErrors.join(' | ')]);
  }
  setInterval(tick, 400);
  setInterval(refreshProjects, 4000);
  setInterval(refreshActive, 2000);
  setInterval(refreshPlan, 3000);
  refreshProjects();
  refreshActive();
  refreshModelTag();
  checkUpdate(true);                    // 静默检查，有新版本才通知
});

</script>

</body></html>"""
