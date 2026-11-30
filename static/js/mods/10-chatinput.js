/* 聊天输入：附件 / 范围选择 / 知识库选择
 * 由 static/index.html 巨型 inline script 机械切分而来
 * 原行号 4535-5202  ·  全局作用域（非 module），内联 onclick 依赖全局函数名
 */
function toggleAttachMenu(btn){
  const menu = document.getElementById('attach-menu');
  if(!menu) return;
  if(menu.style.display === 'block'){ closeAttachMenu(); return; }
  // 先显示以获取尺寸，再定位到按钮右上方（空间不足时落到按钮下方）
  menu.style.display = 'block';
  closeAttachProject();
  closeAttachKb();
  // 2026-09-28（用户反馈）：**未关联工程的会话不提供「当前工程文件」入口** ——
  // 工程实体引用的前提是"这个会话有工程归属"，未关联时展示入口只会引用到来历不明的工程数据。
  // 判据（与顶栏「本任务未关联工程 · 归入」同源）：已选会话看 _curConvProjectId（''=未关联）；
  // 草稿态（尚未建会话）看 _pendingProjectId（从项目「＋新建任务」发起时带走归属）。
  // 每次**打开菜单时**求值（不缓存），会话切换/归入操作后天然刷新。
  const eng = document.getElementById('am-engineering');
  if(eng){
    const pid = (typeof currentConvId !== 'undefined' && currentConvId)
      ? String(window._curConvProjectId || '')
      : String(window._pendingProjectId || '');
    eng.style.display = pid ? 'flex' : 'none';
  }
  // 每次打开菜单都按「当前所选模型」刷新上传能力提示（模型切换后不会沿用旧结论）
  refreshUploadCapabilityHint();
  const r = btn.getBoundingClientRect();
  const mw = menu.offsetWidth, mh = menu.offsetHeight;
  let left = r.left, top = r.top - mh - 8;
  if(left + mw > window.innerWidth - 8) left = window.innerWidth - mw - 8;
  if(top < 8) top = r.bottom + 8;
  menu.style.left = left + 'px';
  menu.style.top = top + 'px';
  // 点击菜单外关闭（一次性监听，避免堆积）
  setTimeout(()=>{
    document.addEventListener('click', closeAttachMenu, {once:true});
  }, 0);
}
function closeAttachMenu(){
  const menu = document.getElementById('attach-menu');
  if(menu) menu.style.display = 'none';
  closeAttachProject();
  closeAttachEngineering();
  closeAttachKb();
}
// 二级面板：当前项目文件清单
function toggleAttachProject(ev){
  ev.stopPropagation();
  const menu = document.getElementById('attach-menu');
  const pop = document.getElementById('attach-project-pop');
  if(!menu || !pop) return;
  if(pop.style.display === 'block'){ closeAttachProject(); return; }
  closeAttachEngineering();
  pop.style.display = 'block';
  positionSubPop(menu, pop);
  loadAttachProjectFiles();
  setTimeout(()=>{
    document.addEventListener('click', closeAttachAll, {once:true});
  }, 0);
}
function closeAttachProject(){
  const pop = document.getElementById('attach-project-pop');
  if(pop) pop.style.display = 'none';
}
function closeAttachAll(){ closeAttachMenu(); }
// 二级面板：当前工程文件（MBSE 工程树：类型 → 实例，点击实例注入引用）
function toggleAttachEngineering(ev){
  ev.stopPropagation();
  const menu = document.getElementById('attach-menu');
  const pop = document.getElementById('attach-eng-pop');
  if(!menu || !pop) return;
  if(pop.style.display === 'block'){ closeAttachEngineering(); return; }
  closeAttachProject();
  pop.style.display = 'block';
  positionSubPop(menu, pop);
  loadAttachEngTree();
  setTimeout(()=>{
    document.addEventListener('click', closeAttachAll, {once:true});
  }, 0);
}
function closeAttachEngineering(){
  const pop = document.getElementById('attach-eng-pop');
  if(pop) pop.style.display = 'none';
}
// ── 二级面板：引用知识库文件（2026-09-28 用户反馈：# 引用入口从「打字」移入「＋」菜单；
//    打字 # 触发的弹层保留作快捷方式，两者共用 ensureKbTagsCache 同一数据源）──
let _attachKbAll = [];      // 全量候选（快捷控制标签在前）
let _attachKbShown = [];    // 当前过滤后展示的候选（点击按展示序号取项，避免过滤后索引错位）
async function toggleAttachKb(ev){
  ev.stopPropagation();
  const menu = document.getElementById('attach-menu');
  const pop = document.getElementById('attach-kb-pop');
  if(!menu || !pop) return;
  if(pop.style.display === 'block'){ closeAttachKb(); return; }
  closeAttachProject();
  closeAttachEngineering();
  pop.style.display = 'block';
  positionSubPop(menu, pop);
  await loadAttachKbList();
  setTimeout(()=>{
    document.addEventListener('click', closeAttachAll, {once:true});
  }, 0);
}
function closeAttachKb(){
  const pop = document.getElementById('attach-kb-pop');
  if(pop) pop.style.display = 'none';
}
async function loadAttachKbList(){
  const listEl = document.getElementById('attach-kb-list');
  const searchEl = document.getElementById('attach-kb-search');
  if(!listEl) return;
  listEl.innerHTML = '<div style="color:var(--mut);font-size:13.5px;padding:8px;">加载中…</div>';
  if(searchEl) searchEl.value = '';
  let tags = [];
  try{ tags = (typeof ensureKbTagsCache === 'function') ? (await ensureKbTagsCache() || []) : []; }
  catch(e){ tags = []; }
  // 与打字 # 弹层同构：快捷控制标签（工程数据/知识库）在前，其后为知识文件标签
  _attachKbAll = [
    { key:'工程数据', icon:'📊', name:'工程数据', desc:'引用全部工程数据（控制标签）', tag:'快捷' },
    { key:'知识库', icon:'🧬', name:'知识库', desc:'引用全部已发布知识库（控制标签）', tag:'快捷' },
  ].concat((tags || []).map(t=>({
    key:t.name, icon:'📄', name:t.name,
    desc:(t.branch||'') + (t.status ? ' · ' + t.status : ''), tag:'文档',
    /* ★ 2026-10-20：必须透传 doc_id/status——attachKbDocToBar 靠它挂附件栏；
       旧 map 丢掉这两个字段 ⇒ 永远走"只拼 #文本"分支（实测 toast 一直显示旧文案）。 */
    doc_id:t.doc_id || 0, status:t.status || '',
  })));
  renderAttachKbList();
}
function renderAttachKbList(){
  const listEl = document.getElementById('attach-kb-list');
  if(!listEl) return;
  const kw = (document.getElementById('attach-kb-search')?.value || '').trim().toLowerCase();
  _attachKbShown = _attachKbAll.filter(t => !kw || t.name.toLowerCase().includes(kw));
  listEl.innerHTML = _attachKbShown.length ? _attachKbShown.map((it, i) => `
    <div onclick="attachKbPick(${i})" style="display:flex;align-items:center;gap:8px;padding:7px 10px;border-radius:7px;cursor:pointer;" onmouseover="this.style.background='var(--bg-soft,#f5f5f2)'" onmouseout="this.style.background=''">
      <span style="flex:none;">${it.icon}</span>
      <span style="flex:1;min-width:0;overflow:hidden;text-overflow:ellipsis;white-space:nowrap;font-size:13.5px;color:var(--txt);">${esc(it.name)}</span>
      <span style="font-size:12px;color:var(--mut);flex:none;">${esc(it.tag)}</span>
    </div>`).join('')
    : '<div style="color:var(--mut);font-size:13.5px;padding:8px;">无匹配项</div>';
}
/* ★ 2026-10-20（用户报"知识库引用后 AI 检索不到"）：知识库引用统一走这里——
   #文本（触发后端知识检索路由）**加上**挂附件（doc_id ⇒ 后端把文档全文注入
   上下文 + 编排子任务按白名单拿到）。旧实现各入口只拼 #文本，发送时
   attachments=[]（消息 4683 实测），AI 只能答"检索不到"。 */
function attachKbDocToBar(it){
  if(!it || !it.doc_id) return false;
  if(pendingAttachments.some(a=>a.doc_id===it.doc_id)) return false;
  pendingAttachments.push({url:'', filename:it.name, size:0, is_image:false,
                           doc_id:it.doc_id, parse_status:it.status || 'completed',
                           from_kb:true});
  renderAttachBar();
  return true;
}
function attachKbPick(i){
  const it = _attachKbShown[i];
  if(!it) return;
  const ta = document.getElementById('chat-input');
  if(ta){
    // 与打字 # 选中同效：在光标处插入 #标签 文本（发送时由后端知识检索消费）
    const pos = ta.selectionStart || 0;
    const end = ta.selectionEnd || pos;
    const tag = '#' + it.key + ' ';
    ta.value = ta.value.slice(0, pos) + tag + ta.value.slice(end);
    const p = pos + tag.length;
    ta.focus(); ta.setSelectionRange(p, p);
  }
  // ★ 2026-10-20（用户报"知识库引用后 AI 检索不到"）：引用必须**同时进附件列表**。
  //   旧实现只拼 #文本（toast 却说"已引用"）——pendingAttachments 纹丝不动，
  //   发送时 attachments=[]（消息 4683 实测）⇒ 后端拿不到文档，AI 只能说检索不到。
  //   tags 接口现带 doc_id ⇒ 挂附件后：①附件栏可见（用户知道自己引用了什么）；
  //   ②后端 _load_attachment_text 能加载文档全文注入（上传资料首要依据）；
  //   ③编排子任务也按白名单拿到附件。#文本保留（继续触发知识检索路由）。
  const attached = attachKbDocToBar(it);
  closeAttachMenu();
  toast('已引用：' + it.name + (attached ? '（已挂附件栏，模型将直接读取）' : '（补充问题后发送）'));
}
// 二级面板统一定位：一级菜单右侧弹出，放不下翻左侧，垂直不超视口
function positionSubPop(menu, pop){
  const mr = menu.getBoundingClientRect();
  const pw = pop.offsetWidth;
  let left = mr.right + 6;
  if(left + pw > window.innerWidth - 8) left = mr.left - pw - 6;
  if(left < 8) left = Math.max(8, (window.innerWidth - pw) / 2);
  let top = mr.top;
  if(top + pop.offsetHeight > window.innerHeight - 8) top = window.innerHeight - pop.offsetHeight - 8;
  pop.style.left = left + 'px';
  pop.style.top = Math.max(8, top) + 'px';
}
// 点击「上传附件」：直接触发系统文件选择框（不限类型）
function pickLocalFile(){
  document.getElementById('file-input').click();
  closeAttachMenu();
}
let _attachProjectDocs = [];   // 2026-09-04 缓存当前会话文件清单，供本地搜索过滤
// 「当前会话的文件」：**会话附件 + 会话产物** 合并清单（去重）
//
// ★★ 2026-10-30（用户报「选『当前会话的文件』列表为空，但产物里明明有代码文件」）：
//   原实现只扫 `messages[].attachments` —— 那是**用户上传的附件**。
//   而本平台把 AI 产出的代码/文档/视图登记在 `artifacts` 表（另一个数据源），
//   两者互不相通。实测 conv 9779：`messages.attachments` 命中 0 条，
//   而 `artifacts` 有 9 条（3 个代码文件 + 6 个 SysML 视图）
//   ⇒ 面板显示「当前会话还没有文件」，用户看到的是"列表空了但产物明明在"。
//   这不只是漏一类数据：**"会话里有哪些文件"这个概念被拆成了两半**，
//   用户无法从同一个入口引用自己刚产出的代码。
//   现合并：上传附件（可走 doc_id/静态文件通道）+ 产物（走正文引用通道，
//   见 attachConvFile 的说明——产物没有稳定静态地址，只有库内正文）。
async function loadAttachProjectFiles(){
  const listEl = document.getElementById('attach-project-list');
  const emptyEl = document.getElementById('attach-project-empty');
  const searchEl = document.getElementById('attach-project-search');
  if(!listEl || !emptyEl) return;
  listEl.innerHTML = '<div style="color:var(--mut);font-size:13.5px;padding:8px;">加载中…</div>';
  emptyEl.style.display = 'none';
  if(searchEl) searchEl.value = '';
  _attachProjectDocs = [];
  // ⚠️ `seen` 必须声明在**两个数据源之外**：第一版把它留在第一个 try 里，
  //   而产物扫描在 catch 之后 ⇒ `ReferenceError: seen is not defined` ⇒ 被外层
  //   try/catch 吞掉 ⇒ **产物一条都不出现，且控制台之外无任何痕迹**。
  //   这正是"加了等于没加"的典型形态：不报错、不生效。
  const seen = {};
  if(typeof currentConvId !== 'undefined' && currentConvId){
    try{
      const mr = await api(`/api/conversations/${currentConvId}/messages?limit=50`);
      ((mr && mr.messages) || []).forEach(mm => {
        let atts = [];
        try{ atts = mm.attachments ? (typeof mm.attachments==='string' ? JSON.parse(mm.attachments) : mm.attachments) : []; }catch(e){ atts = []; }
        (atts || []).forEach(a => {
          if(!a) return;                      // 先判空再取字段：null 条目会让 a.filename 直接抛 TypeError
          const key = a.filename || a.url || '';
          if(!key || seen[key]) return;
          seen[key] = 1;
          // ★ G-2（2026-10-15）：补 `doc_id` 字段 —— 下面 attachConvFile 读的是 **`d.doc_id`**，
          //   而这里 push 的字段名是 `id` ⇒ 永远 undefined ⇒
          //     · url 退化成 ''（d.url 为空且 doc_id 判不出）；
          //     · **B5-9 后端的 doc_id 取 chunk 通道收不到 id** ⇒ "从产物选文件"依旧异常。
          //   （与 file_type 等同放一行；两个字段都带，旧代码读 id 的不受影响。）
          _attachProjectDocs.push({id:a.doc_id||'', doc_id:a.doc_id||'', filename:key, url:a.url||'', size:a.size||0, is_image:!!a.is_image, file_type:key.split('.').pop()||'文件'});
        });
      });
    }catch(e){}
    // 会话产物（AI 产出的代码 / 文档 / 视图）—— 第二个数据源，必须合并进来
    try{
      const arts = await api(`/api/artifacts?conversation_id=${currentConvId}`);
      (arts || []).forEach(a => {
        if(!a || !a.id) return;             // 先判空：下面 `'art:' + a.id` 在 null 条目上会抛错
        const key = 'art:' + a.id;
        if(seen[key]) return;
        seen[key] = 1;
        _attachProjectDocs.push({
          kind: 'artifact', art_id: a.id,
          // 产物没有静态文件地址（库里 file_url 实测为空串），
          // 所以 url 留空 + 由 attachConvFile 走正文引用通道。
          doc_id: '', url: '',
          filename: a.title || ('产物#' + a.id),
          size: a.size || 0, is_image: false,
          file_type: (a.kind_label || a.kind || '产物'),
          art_kind: a.kind || '',
          from_artifact: true,
        });
      });
    }catch(e){}
  }
  renderAttachProjectList();
}
function renderAttachProjectList(){
  const listEl = document.getElementById('attach-project-list');
  const emptyEl = document.getElementById('attach-project-empty');
  const emptyTxt = document.getElementById('attach-project-empty-txt');
  if(!listEl || !emptyEl) return;
  const kw = (document.getElementById('attach-project-search')?.value || '').trim().toLowerCase();
  const docs = _attachProjectDocs.filter(d=>{
    if(!kw) return true;
    return String(d.filename||'').toLowerCase().includes(kw);
  });
  if(!_attachProjectDocs.length){
    listEl.innerHTML = '';
    if(emptyTxt) emptyTxt.textContent = '当前会话还没有文件';
    emptyEl.style.display = 'flex';
    return;
  }
  if(!docs.length){
    listEl.innerHTML = '';
    if(emptyTxt) emptyTxt.textContent = '没有匹配「'+kw+'」的文件';
    emptyEl.style.display = 'flex';
    return;
  }
  emptyEl.style.display = 'none';
  listEl.innerHTML = docs.map((d,i)=>{
    // 索引必须回到**全量**数组：过滤后 i 是 docs 的下标，直接喂给
    // attachConvFile 会取错项（搜索后点第一条，实际添加的是未过滤的第一条）。
    const gi = _attachProjectDocs.indexOf(d);
    const isArt = d.kind === 'artifact';
    const icon = d.is_image ? '🖼' : (isArt ? (d.art_kind === 'sysml' ? '🧩' : d.art_kind === 'code' ? '💻' : '📦') : fileIcon(d.filename || ''));
    const src = isArt ? ('会话产物 · ' + (d.file_type || '产物'))
                      : ('会话附件' + (d.doc_id ? ' · 已入库' : ''));
    return `<div onclick="attachConvFile(${gi})" style="display:flex;align-items:center;gap:10px;padding:9px 12px;border:1px solid var(--line);border-radius:8px;cursor:pointer;transition:background .12s;" title="${escA(d.filename||'')}">
      <span style="font-size:19.5px;">${icon}</span>
      <div style="flex:1;min-width:0;">
        <div style="font-size:13.5px;color:var(--txt);white-space:nowrap;overflow:hidden;text-overflow:ellipsis;">${esc(d.filename || '未命名')}</div>
        <div style="font-size:12px;color:var(--mut);">${esc(src)}</div>
      </div>
      <span onclick="event.stopPropagation();previewConvFile(${gi})" title="预览内容" style="font-size:14.5px;color:var(--mut);flex-shrink:0;padding:0 4px;">👁</span>
      <span style="font-size:13.5px;color:var(--blue-d);flex-shrink:0;">添加</span>
    </div>`;
  }).join('');
}
// 预览：会话文件清单里每一项都能"只看看"，不必先加入会话。
// 为什么必须单独给（用户原话「产物文件中又代码文件，为啥无法查看」）：
// 清单此前只有「添加」一个动作，想确认"这是不是我要的那个代码文件"必须
// 先加进会话（会改上下文）——把只读诉求和写入动作用同一个按钮绑在一起。
function previewConvFile(i){
  const d = _attachProjectDocs[i];
  if(!d) return;
  if(d.kind === 'artifact'){
    api('/api/artifacts/' + d.art_id).then(a => {
      if(!a || a.error){ toast('预览失败：' + ((a && a.error) || '产物不存在')); return; }
      if(typeof openPreviewTab === 'function') openPreviewTab(a);
      else if(a.preview_content) window.open('/api/artifacts/' + d.art_id + '/download', '_blank');
      else toast('该产物没有可预览内容');
    }).catch(e => toast('预览失败：' + (e && (e.message || e))));
    return;
  }
  const u = d.url || (d.doc_id ? '/api/documents/' + d.doc_id + '/download' : '');
  if(u) window.open(u, '_blank');
  else toast('该附件没有可预览地址（仅存在于历史消息中）');
}
function attachConvFile(i){
  const d = _attachProjectDocs[i];
  if(!d) return;
  // ★★ 2026-10-30：**产物走"正文引用"通道，不进附件栏**。
  //   理由（可验证，不是偏好）：后端 `_load_attachment_text` 只认两种附件来源 ——
  //     · `doc_id`（文档库已解析 chunk）；
  //     · `url` 以 `/static/` 开头（上传文件）。
  //   而 `artifacts` 行的 `file_url` 实测**是空串**、`doc_id` 也没有
  //   ⇒ 硬塞进附件栏会被后端判为「不支持的地址」进 skipped
  //   ⇒ 模型说"没收到附件"（这正是 B5-9 记录过的老坑）。
  //   产物的内容在库里（`preview_content`），所以走 `artAddToChat`：
  //   它读详情 → 注入 chatRefs → 发送时作为正文前置，一定到得了模型。
  if(d.kind === 'artifact'){
    closeAttachMenu();
    if(typeof artAddToChat === 'function'){ artAddToChat(d.art_id); }
    else { toast('产物引用通道不可用（页面未加载完成，请刷新后重试）'); }
    return;
  }
  if(pendingAttachments.some(a=>a.filename===d.filename)){ toast('该文件已在附件栏'); closeAttachMenu(); return; }
  pendingAttachments.push({
    url: d.url || (d.doc_id ? '/api/documents/'+d.doc_id+'/download' : ''),
    filename: d.filename,
    size: d.size || 0,
    is_image: !!d.is_image,
    doc_id: d.doc_id || undefined,
    source: 'conversation'
  });
  renderAttachBar();
  closeAttachMenu();
  toast('已添加会话文件：'+d.filename);
}
// ── 「当前工程文件」：MBSE 工程树（类型 → 实例），点击实例注入 Cursor 式引用 ──
let _attachEngNodes = [];      // 缓存工程实体
let _attachEngCollapsed = new Set();
async function loadAttachEngTree(){
  const treeEl = document.getElementById('attach-eng-tree');
  const emptyEl = document.getElementById('attach-eng-empty');
  const searchEl = document.getElementById('attach-eng-search');
  if(!treeEl || !emptyEl) return;
  treeEl.innerHTML = '<div style="color:var(--mut);font-size:13.5px;padding:8px;">加载中…</div>';
  emptyEl.style.display = 'none';
  if(searchEl) searchEl.value = '';
  try{
    const br = (typeof getCurrentBranch==='function') ? getCurrentBranch() : '';
    const g = await api('/api/knowledge/graph?branch=' + encodeURIComponent(br||'') + '&status=all');
    _attachEngNodes = (g && g.entities) || [];
  }catch(e){ _attachEngNodes = []; }
  renderAttachEngTree();
}
function renderAttachEngTree(){
  const treeEl = document.getElementById('attach-eng-tree');
  const emptyEl = document.getElementById('attach-eng-empty');
  const emptyTxt = document.getElementById('attach-eng-empty-txt');
  if(!treeEl || !emptyEl) return;
  const kw = (document.getElementById('attach-eng-search')?.value || '').trim().toLowerCase();
  const nodes = _attachEngNodes.filter(n=>{
    if(!kw) return true;
    return String(n.name||'').toLowerCase().includes(kw) || String(n.entity_type||'').toLowerCase().includes(kw);
  });
  if(!_attachEngNodes.length){
    treeEl.innerHTML = '';
    if(emptyTxt) emptyTxt.textContent = '当前工程暂无实体';
    emptyEl.style.display = 'flex';
    return;
  }
  if(!nodes.length){
    treeEl.innerHTML = '';
    if(emptyTxt) emptyTxt.textContent = '没有匹配「'+kw+'」的实体';
    emptyEl.style.display = 'flex';
    return;
  }
  emptyEl.style.display = 'none';
  // 按类型分组（类型 → 实例），支持点击类型名折叠
  const byType = {};
  nodes.forEach(n=>{ const t=n.entity_type||'未分类'; (byType[t]=byType[t]||[]).push(n); });
  treeEl.innerHTML = Object.keys(byType).sort().map(t=>{
    const collapsed = _attachEngCollapsed.has(t) && !kw;
    const rows = byType[t].map(n=>`
      <div onclick="attachEngEntity('${escQ(n.id)}','${escQ(n.name||'')}','${escQ(n.entity_type||'')}')" style="display:flex;align-items:center;gap:8px;padding:6px 10px 6px 26px;border-radius:7px;cursor:pointer;" onmouseover="this.style.background='var(--bg-soft,#f5f5f2)'" onmouseout="this.style.background=''">
        <span style="width:7px;height:7px;border-radius:50%;background:${graphColor(t)};display:inline-block;flex:none;"></span>
        <span style="flex:1;min-width:0;overflow:hidden;text-overflow:ellipsis;white-space:nowrap;font-size:13.5px;color:var(--txt);">${esc(n.name||n.id)}</span>
        <span style="font-size:12px;color:var(--blue-d);flex-shrink:0;">添加</span>
      </div>`).join('');
    return `<div style="margin-bottom:2px;">
      <div onclick="_attachEngCollapsed.has('${escQ(t)}')?_attachEngCollapsed.delete('${escQ(t)}'):_attachEngCollapsed.add('${escQ(t)}');renderAttachEngTree()" style="display:flex;align-items:center;gap:8px;padding:6px 10px;cursor:pointer;position:sticky;top:0;background:var(--panel,#fff);">
        <span style="color:var(--mut);font-size:11.5px;width:10px;flex:none;">${collapsed?'▸':'▾'}</span>
        <span style="width:9px;height:9px;border-radius:50%;background:${graphColor(t)};display:inline-block;flex:none;"></span>
        <span style="flex:1;font-size:13.5px;font-weight:600;color:var(--txt);overflow:hidden;text-overflow:ellipsis;white-space:nowrap;">${esc(t)}</span>
        <span class="tag" style="font-size:12px;">${byType[t].length}</span>
      </div>
      ${collapsed?'':rows}
    </div>`;
  }).join('');
}
async function attachEngEntity(id, name, type){
  // 把工程实体摘要注入 Cursor 式引用（chatRefs），随消息发送给 AI
  try{
    const r = await api('/api/knowledge/entities/'+encodeURIComponent(id));
    const n = (r && (r.entity || r)) || {};
    let props = {};
    try{ props = typeof n.properties==='string' ? JSON.parse(n.properties||'{}') : (n.properties||{}); }catch(e){}
    const lines = [
      'MBSE 工程实体引用',
      '- 名称：'+(n.name||name||id),
      '- 类型：'+(n.entity_type||type||'-'),
      '- 状态：'+(n.status||'-'),
      Object.keys(props).length ? '- 属性：'+JSON.stringify(props) : ''
    ].filter(Boolean);
    chatRefs.push({label:'🧬 '+(n.name||name||id), text:lines.join('\n')});
    renderRefBar();
    closeAttachMenu();
    toast('已引用工程实体：'+(n.name||name||id));
  }catch(e){
    // 详情拉取失败 → 退化为纯文本标记插入输入框
    const ta = document.getElementById('chat-input');
    if(ta){ const tag='【MBSE实体：'+(type?type+'/':'')+name+'】'; ta.value += tag; ta.focus(); }
    closeAttachMenu();
    toast('实体详情读取失败，已在输入框插入标记');
  }
}
function fileIcon(name){
  const ext = (name.split('.').pop() || '').toLowerCase();
  if(['png','jpg','jpeg','gif','webp','bmp','svg'].includes(ext)) return '🖼';
  if(['pdf'].includes(ext)) return '📕';
  if(['doc','docx'].includes(ext)) return '📘';
  if(['xls','xlsx','csv'].includes(ext)) return '📊';
  if(['ppt','pptx'].includes(ext)) return '📽';
  if(['txt','md','json','xml','yaml','yml','py','js','ts','html','css'].includes(ext)) return '📝';
  if(['zip','rar','7z','tar','gz'].includes(ext)) return '📦';
  return '📄';
}

let pendingAttachments = [];  // V2.3 富输入：待发送附件 [{url, filename, size, is_image}]
// 2026-08-28 补齐附件上传链路（函数历史丢失）：上传 → /api/upload（文档类自动入资料库，
// ingest_upload_document 共用入口）→ attach-bar chips（文件名+入库标记+可移除）→ 随消息发送
// ── 2026-11-26 上传能力门禁：判据全部来自服务端，不再按模型名在本地猜 ──
// 唯一真源：GET /api/upload/capabilities?model_id=…
// （后端用 core.config.vision.enabled + llm.provider_supports_vision，与实际注入图片的是同一判据）。
// 旧前端有模型名正则（如 kimi/gpt-4o 一律算「支持」），会出现"界面说支持、后端静默丢弃"，
// 正是用户传了图却被答复「没收到附件」的成因。此处只做展示与预检，拒绝权在后端。
let _uploadCapsCache = {key:'', data:null};
function currentChatProvider(){
  const id = Number(document.getElementById('llm-providers')?.value) || 0;
  if(id) return _chatProvidersCache.find(p=>p.id===id) || null;
  // 未显式选择 → 会话实际用的就是「全局默认对话模型」（后端 llm._load_provider_cfg 的选取规则：
  // model_type IN ('chat','multimodal') AND is_default=1，多模态可对话故同池）。原先直接 return null，
  // 会让下面 modelSupportsVision 的 `if(!p) return true` 静默放行 → 提示说的和实际会不会发图对不上。回落以对齐二者。
  return _chatProvidersCache.find(p=>(p.model_type==='chat'||p.model_type==='multimodal') && p.is_default===1)
      || _chatProvidersCache.find(p=>p.model_type==='chat'||p.model_type==='multimodal') || null;
}
function _currentModelId(){
  const p = currentChatProvider();
  return p && p.id ? Number(p.id) : 0;
}
function invalidateUploadCapabilities(){
  // 模型配置保存后必须失效：能力缓存只按 model_id 分键，
  // 改了「支持图片理解 / 模型类型」而 id 不变时，旧结论会一直生效。
  _uploadCapsCache = {key:'', data:null};
}
async function fetchUploadCapabilities(force){
  const mid = _currentModelId();
  const key = mid ? String(mid) : 'default';
  if(!force && _uploadCapsCache.key === key && _uploadCapsCache.data) return _uploadCapsCache.data;
  const q = mid ? ('?model_id=' + encodeURIComponent(mid)) : '';
  const r = await fetch('/api/upload/capabilities' + q).then(x => x.json());
  if(!r || r.error) throw new Error((r && r.error) || '上传能力查询失败');
  _uploadCapsCache = {key, data:r};
  return r;
}
// ★ 2026-11-28：会话图片上传的“最后一米”——开关开了但当前模型不支持时自动切模型。
// 用户开了 OCR / 视觉开关后仍被前端挡住，根因是默认对话模型（deepseek-v4-flash）
// 没有 vision 标签；这里从已加载的模型列表里挑一个 chat/多模态且 tags 含 vision 的，
// 显式切换并提示，避免“开关已开但图片按钮还是不能用”的体验断点。
// 拒绝权仍在服务端 capabilities / /api/upload，前端只做自动切换与提示。
function _visionCapableChatProvider(){
  const arr = _chatProvidersCache || [];
  return arr.find(p => {
    if(!p || !Number(p.id)) return false;
    if(String(p.status || '') === 'disabled') return false;   // 停用模型不在下拉里，切了也白切
    const mt = String(p.model_type || '');
    if(mt && mt !== 'chat' && mt !== 'multimodal') return false;
    // 与后端 llm.provider_supports_vision 同一口径：**model_type 为 multimodal 即算**，
    // 或 tags 命中 vision/image/multimodal/多模态/图片。
    // ⚠️ 只认字面量 'vision' 会漏掉「类型设成多模态但没勾图片理解」的模型（qwen-vl-max / gpt-4o）。
    if(mt === 'multimodal') return true;
    if(typeof hasVisionTag === 'function') return hasVisionTag(p);
    let tags = p.tags;
    if(!Array.isArray(tags)){ try{ tags = JSON.parse(String(tags || '[]')); }catch(e){ tags = []; } }
    return Array.isArray(tags) && tags.some(t => /vision|image|multimodal|多模态|图片/i.test(String(t)));
  }) || null;
}
async function _ensureVisionModel(){
  // 先读缓存（不强制刷新）：uploadFileObjects 里文件已经选完，这里晚几十毫秒不影响体验；
  // 缓存按 model_id 分键，切模型后天然失效。真正的权威校验仍是服务端 capabilities。
  const caps = await fetchUploadCapabilities();
  if(caps && caps.image_upload_allowed) return caps;
  const vp = _visionCapableChatProvider();
  const sel = document.getElementById('llm-providers');
  const hasOption = !!(sel && sel.querySelector('option[value="' + vp?.id + '"]'));
  // 假成功切换的两道前提：全局视觉通道开着；目标模型在下拉里真实存在。
  if(vp && sel && caps && caps.vision_enabled && !caps.provider_vision && hasOption
     && String(sel.value) !== String(vp.id)){
    if(typeof pickLLMModel === 'function'){
      pickLLMModel(vp.id);          // 走既有入口：刷新标签 + 重拉该模型的会话设置
    }else{
      sel.value = String(vp.id);
      try{ if(typeof syncLLMPickerLabel === 'function') syncLLMPickerLabel(); }catch(e){}
      try{ sel.dispatchEvent(new Event('change', {bubbles:true})); }catch(e){}
    }
    if(String(sel.value) !== String(vp.id)) return caps;   // 赋值没生效 ⇒ 不谎报成功
    const next = await fetchUploadCapabilities(true);
    try{ refreshUploadCapabilityHint(); }catch(e){}
    if(next && next.image_upload_allowed){
      toast('已切换到支持图片的模型：' + (vp.name || vp.model_name || vp.id), 4000);
    }
    return next;
  }
  return caps;
}
function refreshUploadCapabilityHint(){
  const el = document.getElementById('am-cap-hint');
  if(!el) return;
  fetchUploadCapabilities().then(c => {
    el.textContent = c.image_upload_allowed
      ? (c.image_mode === 'vision'
          ? ('当前模型支持看图 · 可传图片与文档（' + c.supported_formats.length + ' 种格式）')
          : ('当前模型不直接看图 · 图片将以 OCR 文本提供（' + c.supported_formats.length + ' 种格式）'))
      : ('图片能力不可用 · 仅可传文档（' + c.document_formats.length + ' 种格式）');
    el.title = c.image_reason || '';
    el.style.color = c.image_upload_allowed ? 'var(--grn,#2f855a)' : 'var(--amb,#b7791f)';
    const img = document.getElementById('am-image');
    if(img){
      img.style.opacity = c.image_upload_allowed ? '1' : '.45';
      img.title = c.image_reason || '上传图片';
    }
  }).catch(e => {
    el.textContent = '无法确认当前模型的附件能力';
    el.title = (e && e.message) || '上传能力查询失败';
    el.style.color = 'var(--amb,#b7791f)';
  });
}
function pickImageFile(){
  // ⚠️ 文件选择器必须在用户点击的同一拍弹出：先 await 网络会让 WebKit/iOS 的
  //    transient activation 过期，`click()` 被静默忽略（表现为「点了没反应」）。
  // 这里只用**同步可得**的缓存拦住「明确不可用」，权威校验交给 change → uploadFileObjects。
  const inp = document.getElementById('img-input');
  if(!inp){ toast('⛔ 页面未就绪，请刷新后重试', 4000); return; }
  const _mid = _currentModelId();
  const _key = _mid ? String(_mid) : 'default';
  const c = (_uploadCapsCache && _uploadCapsCache.key === _key) ? _uploadCapsCache.data : null;
  if(c && !c.image_upload_allowed && !_visionCapableChatProvider()){
    toast('⛔ ' + (c.image_reason || '当前模型不支持图片'), 6000);
    return;
  }
  inp.click();
  closeAttachMenu();
  try{ refreshUploadCapabilityHint(); }catch(e){}   // 非阻塞：只刷新提示文案
}
function attachFormatFeedback(f, r){
  if(r && r.mode === 'image_ocr'){ toast('🖼 '+f.name+' 已上传；发送时复用文档库 OCR 转成文本提供（当前模型不直接看图）', 5000); return; }
  if(r && r.mode === 'image_vision'){ toast('🖼 '+f.name+' 已随消息提供给模型识别', 3500); return; }
  if(r && r.inline_supported === false){
    toast('⚠ '+f.name+' 已入文档库，可作为知识引用；该格式不能作为会话正文直接读取', 5000); return;
  }
  if(r && r.mode === 'document_inline'){ toast('📎 '+f.name+' 已作为会话正文附件就绪', 3000); return; }
  if(r && r.doc_id){ toast('📎 '+f.name+' 已入文档库（解析 '+(r.chunk_count||0)+' 块）', 3500); return; }
  toast('⚠ '+f.name+' 已上传，但未确认可消费方式', 4000);
}
// ★ 2026-11-06：把「上传循环」抽成可复用函数 —— 粘贴/拖入的文件没有 <input> 元素，
//   若继续只认 input.files，Ctrl+V 贴图片、拖文档进输入框就永远无处落地。
//   三种入口（文件选择 / 粘贴 / 拖放）共用这一条链路 ⇒ 产物形态（url/doc_id/is_image）
//   与既有后端注入逻辑完全一致，不会引入「贴进来了但模型读不到」的新形态（历史坑）。
async function uploadFileObjects(files){
  // 能力预检：不支持的图片在发请求前就挡住，不再"传上去再让 AI 说没收到"。
  // 2026-11-28：若开关已开但当前模型不支持图片，自动切到 vision 模型（仅当本批含图片）。
  const _hasImage = Array.from(files || []).some(f => /\.(png|jpe?g|gif|webp|bmp)$/i.test(String(f.name || '')));
  let caps = null;
  try{ caps = _hasImage ? await _ensureVisionModel() : await fetchUploadCapabilities(); }
  catch(e){ caps = null; }
  if(!caps){
    toast('⛔ 无法确认当前模型的附件能力，已阻止上传（避免文件传上去却读不到）', 6000);
    return;
  }
  const mid = _currentModelId();
  const allowed = new Set(caps.supported_formats || []);
  const imageSet = new Set(caps.image_formats || []);
  let blocked = 0;
  for(const f of files){
    const ext = '.' + (String(f.name).split('.').pop()||'').toLowerCase();
    if(imageSet.has(ext) && !caps.image_upload_allowed){
      toast('⛔ '+f.name+'：'+caps.image_reason, 6000); blocked++; continue;
    }
    if(!allowed.has(ext)){
      toast('⛔ '+f.name+'：不支持的格式 '+ext+'。支持：'+caps.supported_formats.join('、'), 6000);
      blocked++; continue;
    }
    const fd = new FormData();
    fd.append('file', f);
    if(mid) fd.append('model_id', String(mid));
    try{
      const r = await fetch('/api/upload', {method:'POST', body: fd}).then(x=>x.json());
      if(r.error){ toast('上传失败：'+r.error, r.code==='IMAGE_NOT_ALLOWED' ? 6000 : 4000); blocked++; continue; }
      pendingAttachments.push({url:r.url, filename:r.filename, size:r.size, is_image:r.is_image, doc_id:r.doc_id, parse_status:r.parse_status, mode:r.mode, inline_supported:r.inline_supported});
      renderAttachBar();
      attachFormatFeedback(f, r);   // 按服务端判定的实际消费方式提示
    }catch(e){ toast('上传失败：'+(e.message||e)); blocked++; }
  }
  if(blocked) toast('已阻止 '+blocked+' 个不支持的附件（未上传）', 5000);
}
async function uploadFiles(input, kind){
  const files = Array.from(input.files || []);
  input.value = '';
  if(!files.length) return;
  return uploadFileObjects(files);
}
function renderAttachBar(){
  const bar = document.getElementById('attach-bar');
  if(!bar) return;
  if(!pendingAttachments.length){ bar.style.display='none'; bar.innerHTML=''; return; }
  bar.style.display='flex';
  bar.innerHTML = pendingAttachments.map((a,i)=>`
    <span class="attach-chip"${pvDataAttrs({doc_id:a.doc_id, filename:a.filename||'', url:a.url||''})} onclick="pvOpenFromEl(this)" title="点击预览源文件：${escA(a.filename||'')}" style="cursor:pointer;">${a.is_image?`<img src="${escA(a.url)}" alt="">`:'📄'}<span class="an" title="${escA(a.filename)}">${esc(a.filename)}</span>${a.doc_id?'<span style="font-size:12px;color:var(--grn,#2f855a);flex:none;">已入库</span>':''}<span class="rm" onclick="event.stopPropagation();removeAttach(${i})" title="移除附件">✕</span></span>`).join('');
}
function removeAttach(i){ pendingAttachments.splice(i,1); renderAttachBar(); }
let activeScopes = [];                 // 当前选择的多个建模范围 [{id,name,mode,doc_names}]
let _scopeDraft = null;
let _scopeDocChunks = [];
let _scopeHits = [];                 // 文本圈定：待确认的命中片段 [{doc,section,content,on}]
function renderScopeChip(){
  const bar = document.getElementById('scope-chip-bar');
  if(!bar) return;
  if(!activeScopes.length){ bar.style.display='none'; bar.innerHTML=''; return; }
  bar.style.display='flex';
  bar.innerHTML = activeScopes.map((s,i)=>`<span class="attach-chip"><span class="an">🎯 范围：${esc(s.name)}${s.mode!=='doc'?'（片段）':''}</span><span class="rm" onclick="scopeUnselect(${i})" title="取消该范围">✕</span></span>`).join('');
}
function scopeUnselect(i){ activeScopes.splice(i,1); renderScopeChip(); }
function scopeIsSel(id){ return activeScopes.some(s=>s.id===id); }
function scopeTab(pane){
  document.querySelectorAll('.scope-tab-btn').forEach(b=>{
    const on = b.dataset.pane===pane;
    b.classList.toggle('on', on);
    b.style.background = on ? 'var(--blue-l)' : '';
    b.style.color = on ? 'var(--blue-d)' : '';
  });
  document.querySelectorAll('.scope-tab-pane').forEach(pp=>{ pp.style.display = (pp.id==='scope-pane-'+pane) ? 'block' : 'none'; });
}
async function scopeLoadSaved(){
  const el = document.getElementById('scope-pane-saved'); if(!el) return;
  try{
    const scopes = (await api('/api/scopes')) || [];
    let h;
    if(!scopes.length){ h = '<div style="color:var(--mut);font-size:13.5px;padding:10px 2px;">暂无已保存范围。切到「文本圈定」或「文档切片圈定」新建。</div>'; }
    else{
      h = '<div style="color:var(--mut);font-size:12.5px;margin-bottom:6px;">全局范围（所有用户可见）· 勾选多个可叠加，点击「应用」即选中</div>';
      scopes.forEach(s=>{
        const sel = scopeIsSel(s.id);
        const meta = `<div style="font-size:12px;color:var(--mut);">创建 ${esc(s.created_by||'-')} · ${esc((s.created_at||'').slice(0,16))} · ${(s.doc_names||[]).length} 篇</div>`;
        h += `<div style="display:flex;align-items:center;gap:8px;margin-bottom:6px;background:#fff;border:1px solid var(--line);border-radius:6px;padding:6px 10px;">
<label style="display:flex;align-items:center;gap:6px;"><input type="checkbox" class="scope-sel-cb" value="${s.id}" ${sel?'checked':''} onchange="scopeSavedCount()"></label>
<div style="flex:1;min-width:0;"><b style="font-size:13.5px;">${esc(s.name)}</b><span class="st ok" style="margin-left:6px;">${esc(s.mode)}</span>${meta}</div>
<button class="btn sm ghost" onclick="scopeDelete(${s.id})">删除</button></div>`;
      });
      h += `<div style="margin-top:8px;display:flex;gap:8px;align-items:center;justify-content:flex-end;">
<button class="btn ghost" onclick="scopeSavedClearAll()">清空已选</button>
<button class="btn" onclick="scopeApplySaved()">应用已选（<span id="scope-saved-n">0</span>）</button></div>`;
    }
    el.innerHTML = h;
    scopeSavedCount();
  }catch(e){ el.innerHTML = '<div style="color:var(--red);font-size:13.5px;">加载失败：'+esc(e.message)+'</div>'; }
}
function scopeSavedCount(){
  const n = document.querySelectorAll('#scope-pane-saved .scope-sel-cb:checked').length;
  const el = document.getElementById('scope-saved-n'); if(el) el.textContent = n;
}
function scopeSavedClearAll(){ document.querySelectorAll('#scope-pane-saved .scope-sel-cb').forEach(c=>c.checked=false); scopeSavedCount(); }
async function scopeApplySaved(){
  const ids = [...document.querySelectorAll('#scope-pane-saved .scope-sel-cb:checked')].map(c=>+c.value);
  const scopes = (await api('/api/scopes')) || [];
  const picked = (scopes||[]).filter(s=> ids.includes(s.id)).map(s=>({id:s.id, name:s.name, mode:s.mode, doc_names:s.doc_names||[]}));
  if(!picked.length){ toast('请至少勾选一个范围'); return; }
  activeScopes = picked;
  renderScopeChip(); closeModal(); toast('已应用 '+picked.length+' 个范围');
}
function scopeBuildTextPane(){
  const el = document.getElementById('scope-pane-text'); if(!el) return;
  el.innerHTML = `<div style="margin-bottom:6px;"><b>范围名称</b></div>
<input id="scope-text-name" placeholder="范围名称（默认取输入开头）" style="border:1px solid var(--line);border-radius:6px;padding:5px 10px;font-size:14.5px;width:100%;box-sizing:border-box;margin-bottom:8px;">
<textarea id="scope-text" style="width:100%;min-height:64px;box-sizing:border-box;border:1px solid var(--line);border-radius:6px;padding:6px;font-size:13.5px;" placeholder="引用文档的描述，例：《宽带载荷需求》第2节性能指标"></textarea>
<div id="scope-parse-res" style="margin-top:8px;min-height:22px;"></div>`;
  const ta = document.getElementById('scope-text'); if(ta) ta.oninput = ()=>scopeParseText();
}
async function scopeParseText(){
  const res = document.getElementById('scope-parse-res'); if(!res) return;
  const text = (document.getElementById('scope-text')||{}).value||'';
  if(!text.trim()){ res.innerHTML=''; return; }
  try{
    const draft = await api('/api/scopes/from-text',{method:'POST',body:JSON.stringify({text})});
    _scopeDraft = draft;
    let hits = [];
    let pv = '<span class="tag">'+esc(draft.reason||'')+'</span>';
    if(draft.doc_names && draft.doc_names.length){
      try{
        const pp = await api('/api/scopes/preview',{method:'POST',body:JSON.stringify({scope:{mode:draft.mode||'doc',doc_names:draft.doc_names}})});
        const sm = (pp&&pp.samples)||[];
        hits = sm.map(x=>({doc:x.doc, section:x.section, content:x.content, on:true}));
        pv += '<div style="margin-top:6px;max-height:150px;overflow-y:auto;border:1px dashed var(--line);border-radius:6px;padding:6px;"><div style="font-size:12.5px;color:var(--mut);margin-bottom:4px;">命中片段（勾选要纳入范围的，默认全选）</div>';
        sm.forEach((x,i)=>{
          pv += `<label style="display:flex;gap:6px;align-items:flex-start;font-size:12.5px;padding:3px 4px;cursor:pointer;">
<input type="checkbox" class="scope-pick-cb" data-i="${i}" checked>
<span style="color:var(--mut);flex:1;word-break:break-all;"><b>📄 ${esc(x.doc||'')}</b>${x.section?' <span class="tag">'+esc(x.section)+'</span>':''}<br>${esc((x.content||'').slice(0,90))}</span></label>`;
        });
        pv += '</div><div style="margin-top:4px;display:flex;gap:6px;"><button class="btn sm ghost" onclick="scopePickAll(true)">全选</button><button class="btn sm ghost" onclick="scopePickAll(false)">全不选</button></div>';
      }catch(_e){ pv += '<div style="color:var(--mut);font-size:12.5px;margin-top:4px;">命中片段预览不可用</div>'; }
    } else {
      pv += '<div style="color:var(--mut);font-size:12.5px;margin-top:4px;">未命中具体文档，请补充文档名</div>';
    }
    _scopeHits = hits;
    pv += '<div style="margin-top:8px;display:flex;gap:8px;align-items:center;"><button class="btn" onclick="scopeSaveThis()">保存并使用</button><span style="color:var(--mut);font-size:12.5px;">仅保存勾选的片段</span></div>';
    res.innerHTML = pv;
  }catch(e){ res.innerHTML = '<span style="color:var(--red)">'+esc(e.message)+'</span>'; }
}
function scopePickAll(on){ document.querySelectorAll('.scope-pick-cb').forEach(cb=> cb.checked = on); }
async function scopeSaveThis(){
  const text = (document.getElementById('scope-text')||{}).value||'';
  let chosen;
  const hasPick = document.querySelectorAll('.scope-pick-cb').length > 0;
  if(hasPick){
    chosen = [...document.querySelectorAll('.scope-pick-cb:checked')].map(cb=> (_scopeHits||[])[+cb.dataset.i]).filter(Boolean);
    if(!chosen.length){ toast('未勾选任何命中片段'); return; }
  } else {
    chosen = (_scopeHits || []).filter(Boolean);
  }
  const docset = [...new Set(chosen.map(x=>x.doc).filter(Boolean))];
  if(!docset.length){ toast('未命中文档'); return; }
  const fragment_text = chosen.map(x=>x.content||'').filter(Boolean).join('\n\n');
  const mode = fragment_text ? 'fragment_group' : 'doc';
  const name = ((document.getElementById('scope-text-name')||{}).value||'').trim() || (text.trim().match(/^\S+/)||[''])[0].slice(0,16) || '文本范围';
  const saved = await api('/api/scopes',{method:'POST',body:JSON.stringify({name, mode, doc_names: docset, fragment_text})});
  activeScopes = [{id:saved.id, name:saved.name, mode, doc_names: docset}];
  renderScopeChip(); closeModal(); toast('已保存并使用：'+saved.name);
}


async function scopeUse(id){
  const rows = (await api('/api/scopes')) || [];
  const s = rows.find(x=>x.id===id);
  if(!s){ toast('范围不存在'); return; }
  const idx = activeScopes.findIndex(a=>a.id===id);
  if(idx>=0){ activeScopes.splice(idx,1); }
  else { activeScopes.push({id:s.id,name:s.name,mode:s.mode,doc_names:s.doc_names||[]}); }
  renderScopeChip();
  if(activeScopes.length){ toast('已选范围：'+activeScopes.map(a=>a.name).join('、')); }
}
async function scopeDelete(id){
  if(!confirm('删除该建模范围？')) return;
  await api('/api/scopes/'+id,{method:'DELETE'});
  activeScopes = activeScopes.filter(a=>a.id!==id);
  renderScopeChip();
  scopeLoadSaved();
}
function scopeChunkCount(){
  const n = document.querySelectorAll('.scope-chunk-cb:checked').length;
  const el = document.getElementById('scope-chunk-sel-n'); if(el) el.textContent = '已选 '+n+' 切片';
}
function scopeSelectAll(on){ document.querySelectorAll('.scope-chunk-cb').forEach(cb=> cb.checked = on); scopeChunkCount(); }
function scopeSelectSection(btn, on){
  const sec = btn.closest('.scope-sec'); if(!sec) return;
  sec.querySelectorAll('.scope-chunk-cb').forEach(cb=> cb.checked = on);
  scopeChunkCount();
}
async function scopeBuildChunkPane(){
  const el = document.getElementById('scope-pane-chunk'); if(!el) return;
  let _opts = '<option value="">选择文档…</option>';
  try{ const _dd = (await api('/api/documents')) || []; _scopeDocChunks = []; _opts += _dd.map(d=>`<option value="${d.id}::${escA(d.filename)}">${esc(d.filename)}</option>`).join(''); }catch(_e){}
  el.innerHTML = `<div style="margin-bottom:6px;"><b>范围名称</b></div>
<input id="scope-chunk-name" placeholder="范围名称（默认=文档名）" style="border:1px solid var(--line);border-radius:6px;padding:5px 10px;font-size:14.5px;width:100%;box-sizing:border-box;margin-bottom:8px;">
<div style="margin-bottom:6px;"><b>文档切片</b><span style="color:var(--mut);font-size:12.5px;"> 选文档→加载分片→勾选切片（可「全选全部」）</span></div>
<select id="scope-doc-select" style="border:1px solid var(--line);border-radius:6px;padding:4px 8px;font-size:13.5px;max-width:220px;">${_opts}</select> <button class="btn sm" onclick="scopeLoadDoc()">加载切片</button>
<div id="scope-chunk-tree" style="margin-top:6px;max-height:220px;overflow-y:auto;border:1px solid var(--line);border-radius:6px;padding:6px;"><div style="color:var(--mut);font-size:13.5px;padding:6px;">选择文档并「加载切片」后，此处按章节显示切片供勾选。</div></div>`;
}
async function scopeLoadDoc(){
  const sel = document.getElementById('scope-doc-select');
  const v = (sel && sel.value || '').split('::');
  const did = v[0], fn = v[1] || '';
  if(!did){ toast('请先选择文档'); return; }
  const tree = document.getElementById('scope-chunk-tree');
  if(!tree) return;
  tree.innerHTML = '<div class="loading">加载切片…</div>';
  try{
    const chunks = (await api('/api/scopes/docs/'+did+'/chunks')) || [];
    chunks.forEach(c=> c.document_id = c.document_id || did);
    _scopeDocChunks = chunks;
    if(!chunks.length){ tree.innerHTML = '<div style="color:var(--mut);font-size:13.5px;">该文档暂无分片（未完成解析/分块）</div>'; return; }
    const groups = {};
    chunks.forEach(c=>{ const k=c.section||'（无章节）'; (groups[k]=groups[k]||[]).push(c); });
    let g = '<div style="margin-bottom:6px;display:flex;align-items:center;gap:8px;flex-wrap:wrap;"><b>'+escQ(fn)+'</b> <button class="btn sm" onclick="scopeSelectAll(true)">全选全部</button><button class="btn sm ghost" onclick="scopeSelectAll(false)">清空</button> <span id="scope-chunk-sel-n" style="color:var(--mut);font-size:12.5px;">已选 0 切片</span></div>';
    Object.entries(groups).forEach(([sec,arr])=>{
      g += '<div class="scope-sec" style="margin-bottom:4px;">';
      g += `<div style="margin:6px 0 2px;display:flex;align-items:center;gap:6px;"><b style="font-size:12.5px;">${esc(sec)}</b><button class="btn sm ghost" onclick="scopeSelectSection(this,true)">本节约</button><button class="btn sm ghost" onclick="scopeSelectSection(this,false)">本节清空</button></div>`;
      arr.forEach(c=>{
        const cc = c.content || '';
        g += `<label style="display:flex;gap:6px;align-items:flex-start;font-size:12.5px;padding:2px 4px;cursor:pointer;">
<input type="checkbox" class="scope-chunk-cb" data-idx="${c.chunk_index}" onchange="scopeChunkCount()">
<span style="color:var(--mut);flex:1;word-break:break-all;">${esc(cc.slice(0,60))}${cc.length>60?'…':''}</span>
<span class="tag">§${c.chunk_index}</span></label>`;
      });
      g += '</div>';

    });
    g += `<div style="margin-top:8px;display:flex;gap:8px;align-items:center;"><button class="btn" onclick="scopeSaveChunks()">保存为范围并选中</button><span style="color:var(--mut);font-size:12.5px;">保存后加入所选范围</span></div>`;
    tree.innerHTML = g;
  }catch(e){ tree.innerHTML = '<div style="color:var(--red);font-size:13.5px;">加载失败：'+esc(e.message)+'</div>'; }
}
async function scopeSaveChunks(){
  const fn = ((document.getElementById('scope-doc-select')||{}).value||'').split('::')[1] || '';
  const cbs = [...document.querySelectorAll('.scope-chunk-cb:checked')];
  if(!cbs.length){ toast('请至少勾选一个切片'); return; }
  const idxs = new Set(cbs.map(cb=>+cb.dataset.idx));
  const chunk_ids = _scopeDocChunks.filter(c=> idxs.has(c.chunk_index))
    .map(c=>({document_id:c.document_id, chunk_index:c.chunk_index, section:c.section, content:c.content}));
  const fragment_text = chunk_ids.map(c=>c.content||'').join('\n\n');
  const name = ((document.getElementById('scope-chunk-name')||{}).value||'').trim() || fn;
  const saved = await api('/api/scopes',{method:'POST',body:JSON.stringify({name, mode:'chunk', doc_names:[fn], fragment_text, chunk_ids})});
  activeScopes.push({id:saved.id, name:saved.name, mode:'chunk', doc_names:[fn]});
  renderScopeChip(); closeModal(); toast('已保存并加入：'+saved.name);
}


function updateKBPickCount() {
  const n = document.querySelectorAll('.kb-pick-cb:checked').length;
  const btn = document.getElementById('kb-pick-confirm');
  if(btn) btn.textContent = n ? `插入所选（${n}）` : '插入所选';
}
async function pickKBTags() {
  const picked = [...document.querySelectorAll('.kb-pick-cb:checked')].map(c=>c.value);
  const inp = document.getElementById('chat-input');
  if(!inp) return;
  if(picked.length) {
    inp.value = (inp.value ? inp.value + ' ' : '') + picked.map(n=>'#' + n + ' ').join('');
    // ★ 与 attachKbPick 同语义：引用必须**同时挂附件栏**。旧实现只拼 #文本，
    //   发送时 attachments=[] ⇒ 后端拿不到文档正文 ⇒「知识库引用后 AI 检索不到」。
    //   控制标签（工程数据/知识库）没有 doc_id，只拼文本即可。
    let tags = [];
    try{ tags = (typeof ensureKbTagsCache === 'function') ? (await ensureKbTagsCache() || []) : []; }catch(e){ tags = []; }
    const byName = {};
    (Array.isArray(tags)?tags:[]).forEach(t=>{ if(t && t.name) byName[t.name] = t; });
    let attachedN = 0;
    picked.forEach(n=>{
      const t = byName[n];
      if(t && attachKbDocToBar({name:t.name, doc_id:t.doc_id||0, status:t.status||''})) attachedN++;
    });
    toast(`已引用 ${picked.length} 个知识库文件` + (attachedN?`（${attachedN} 个已挂附件栏，模型将直接读取）`:''));
  }
  inp.focus();
  closeModal();
}
function closeToolPop() {
  const pop = document.getElementById('tool-pop');
  const btn = document.getElementById('tool-btn');
  if(pop) pop.classList.remove('show');
  if(btn) btn.classList.remove('on');
}
document.addEventListener('click', e => {
  const pop = document.getElementById('tool-pop');
  if(!pop || !pop.classList.contains('show')) return;
  if(pop.contains(e.target) || e.target.id==='tool-btn') return;
  closeToolPop();
});

// V2.3 语音输入：Web Speech API（中文）,识别结果填入输入框
let voiceRec = null;
function toggleVoice() {
  const SR = window.SpeechRecognition || window.webkitSpeechRecognition;
  const btn = document.getElementById('tool-btn');  // V2.3.1: 录音中态绑定到 ➕ 主按钮
  if(!SR) { toast('当前浏览器不支持语音输入（建议 Chrome/Edge）'); return; }
  if(!voiceRec) {
    voiceRec = new SR();
    voiceRec.lang = 'zh-CN';
    voiceRec.interimResults = false;
    voiceRec.continuous = false;
    voiceRec.onresult = e => {
      const txt = e.results[0][0].transcript;
      const inp = document.getElementById('chat-input');
      inp.value = (inp.value ? inp.value + ' ' : '') + txt;
      toast('语音已识别');
    };
    voiceRec.onerror = e => { toast(`语音识别失败：${e.error}`); btn && btn.classList.remove('on'); };
    voiceRec.onend = () => btn && btn.classList.remove('on');
  }
  if(btn && btn.classList.contains('on')) { try{voiceRec.stop();}catch(e){} btn.classList.remove('on'); }
  else { try { voiceRec.start(); if(btn) btn.classList.add('on'); } catch(e) { toast('启动语音识别失败：'+e.message); } }
}

// V2.4 执行过程全部内联会话流（proc-box），右侧执行面板已移除；此处仅重置内联执行过程

// ── 2026-11-06 富输入补齐：Ctrl+V 贴图片 / 贴文件、拖放文件进输入框 ──
// 背景：此前只有「＋ → 上传附件」按钮（<input type=file>），输入框本身没有
//       paste / drop / dragover 监听 ⇒ 贴截图、拖文档进来什么都不会发生，
//       用户看到的就是「输入框不支持贴入图片和附件文档」。
// 处置：复用 uploadFileObjects，与按钮上传共用同一落盘 / 解析入库 / 附件栏链路。
function normalizePastedFile(f, i){
  let n = String(f.name || '');
  // 剪贴板图片常给 name='image.png' 甚至空名；统一成带时间戳的可辨识文件名，
  // 否则 /api/upload 靠扩展名判类型，空名会被判「不支持的文件类型」。
  if(!n || n === 'image.png' || /^blob$/i.test(n)){
    let ext = (String(f.type||'').split('/')[1] || 'png').toLowerCase();
    if(ext === 'jpeg') ext = 'jpg';
    ext = ext.replace(/[^a-z0-9]/g,'') || 'png';
    n = 'pasted-' + new Date().toISOString().replace(/[-:T]/g,'').slice(0,14) + '-' + i + '.' + ext;
  }
  if(n === f.name) return f;
  try{ return new File([f], n, {type: f.type || 'application/octet-stream'}); }
  catch(e){ return f; }
}
function handleDroppedOrPastedFiles(rawFiles){
  const files = Array.from(rawFiles || []).map(normalizePastedFile);
  if(!files.length) return;
  uploadFileObjects(files);
  toast('📎 已添加 ' + files.length + ' 个附件（上传完成后会出现在附件栏）');
}
function initChatPasteDrop(){
  const ta = document.getElementById('chat-input');
  const dock = document.getElementById('chat-input-dock');
  if(!ta || ta.dataset.pasteDropBound === '1') return;
  ta.dataset.pasteDropBound = '1';
  // ① 粘贴：只在剪贴板里真的有文件时拦截；纯文本保持浏览器默认粘贴行为。
  ta.addEventListener('paste', e => {
    const dt = e.clipboardData;
    if(!dt) return;
    const files = [];
    for(const it of Array.from(dt.items || [])){
      if(it.kind === 'file'){ const f = it.getAsFile(); if(f) files.push(f); }
    }
    if(!files.length && dt.files && dt.files.length) files.push(...Array.from(dt.files));
    if(!files.length) return;
    e.preventDefault();
    handleDroppedOrPastedFiles(files);
  });
  // ② 拖放：绑整个输入区（textarea 的 drop 会冒泡上来），仅当拖的是文件才接管。
  const target = dock || ta;
  const mark = on => {
    target.style.outline = on ? '2px dashed var(--acc, #4a90e2)' : '';
    target.style.outlineOffset = on ? '-4px' : '';
  };
  target.addEventListener('dragover', e => {
    const types = Array.from((e.dataTransfer && e.dataTransfer.types) || []);
    if(!types.includes('Files')) return;         // 拖纯文本不拦截
    e.preventDefault(); mark(true);
  });
  target.addEventListener('dragleave', e => {
    if(!target.contains(e.relatedTarget)) mark(false);
  });
  target.addEventListener('drop', e => {
    e.preventDefault(); mark(false);
    const files = (e.dataTransfer && e.dataTransfer.files) || [];
    if(files.length) handleDroppedOrPastedFiles(files);
  });
}
// 本文件由 index.html 以 defer 加载：DOM 已就绪；仍做一次兼容判断防止加载顺序变化。
if(document.readyState === 'loading') document.addEventListener('DOMContentLoaded', initChatPasteDrop);
else initChatPasteDrop();
