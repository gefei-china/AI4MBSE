/* Agent：提示词 / 技能 / MCP / 工具 / LLM
 * 由 static/index.html 巨型 inline script 机械切分而来
 * 原行号 18755-20184  ·  全局作用域（非 module），内联 onclick 依赖全局函数名
 */
async function loadPrompts() {
  const items = await api('/api/studio/prompts');
  document.getElementById('prompt-table').innerHTML = `<table class="t">
    <tr><th>名称</th><th>场景</th><th>变量</th><th>版本</th><th>状态</th><th>操作</th></tr>` +
    items.map(p=>`<tr>
      <td><b>${p.name}</b></td><td>${p.scenario}</td><td>${JSON.parse(p.variables||'[]').length}</td>
      <td>${p.version}</td><td><span class="st ${p.status==='published'?'ok':'w'}">${p.status}</span></td>
      <td><button class="btn sm ghost" onclick="editPrompt(${p.id})">编辑</button>
      ${p.status!=='published'?`<button class="btn sm" onclick="publishPrompt(${p.id})">发布</button>`:''}
      <button class="btn sm red" onclick="deletePrompt(${p.id})">删除</button></td>
    </tr>`).join('') + '</table>';
}
async function savePrompt() {
  const name = document.getElementById('f-name').value;
  const scenario = document.getElementById('f-scenario').value;
  const content = document.getElementById('f-content').value;
  if(!name||!content) { toast('名称和内容必填'); return; }
  await api('/api/studio/prompts', {method:'POST', body:JSON.stringify({name, scenario, content, variables:['ontology_profile','linked_data_scope']})});
  closeModal(); toast('提示词已保存'); loadPrompts();
}
async function editPrompt(id) {
  const items = await api('/api/studio/prompts');
  const p = items.find(x=>x.id===id);
  if(!p) return;
  showModal('prompt');
  document.getElementById('f-name').value = p.name;
  document.getElementById('f-scenario').value = p.scenario;
  document.getElementById('f-content').value = p.content;
  // Override save to update
  window._editPromptId = id;
}
async function publishPrompt(id) {
  await api(`/api/studio/prompts/${id}/publish`, {method:'POST'});
  toast('已发布'); loadPrompts();
}
async function deletePrompt(id) {
  if(!(await confirmDialog('确认删除？'))) return;
  await api(`/api/studio/prompts/${id}`, {method:'DELETE'});
  toast('已删除'); loadPrompts();
}
async function loadSkills() {
  const items = await api('/api/studio/skills');
  _skillsCache = items || _skillsCache;  // V3：同步 /技能弹窗缓存
  // 状态筛选：按启用状态过滤（全部/启用/停用）
  const f = document.getElementById('skill-status-filter');
  const fv = f ? f.value : '';
  // 类型筛选：按内置标识过滤（全部/内置/自定义）
  const ft = document.getElementById('skill-type-filter');
  const ftv = ft ? ft.value : '';
  const filtered = items.filter(s => {
    if(fv==='enabled' && s.enabled===0) return false;
    if(fv==='disabled' && s.enabled!==0) return false;
    const builtin = s.builtin===1;
    if(ftv==='builtin' && !builtin) return false;
    if(ftv==='custom' && builtin) return false;
    return true;
  });
  // 卡片化：与 MCP / Agent 卡片风格一致（移除发布状态/发布按钮/触发词/依赖/白名单/分类展示）
  const box = document.getElementById('skill-table');
  if(!box) return;  // 旧 Skill 模板库已迁移到「技能」主菜单入口
  if(!filtered.length){
    box.innerHTML = `<div style="padding:36px;text-align:center;color:var(--mut);font-size:13.5px;">${items.length?'无匹配的 Skill（调整筛选条件）':'暂无 Skill'}</div>`;
    return;
  }
  box.innerHTML = `<div style="display:grid;grid-template-columns:repeat(4,1fr);gap:12px;">` +
    filtered.map(s=>`<div class="panel"><div class="ph">${esc(s.name)} ${s.builtin?'<span class="st b">内置</span>':''} <span class="st ${s.enabled===0?'r':'ok'}">${s.enabled===0?'停用':'启用'}</span></div>
    <div class="pb">
      <div style="font-size:12.5px;color:var(--mut);margin-bottom:6px;"><span class="st b">${esc(s.skill_type)}</span> v${esc(s.version||'1.0')}</div>
      <div style="font-size:13.5px;color:var(--mut);min-height:32px;">${esc(s.description||'-')}</div>

      <div style="margin-top:6px;display:flex;gap:6px;flex-wrap:wrap;">
        <button class="btn sm ghost" onclick="editSkill(${s.id})">✏️</button>
        <button class="btn sm ${s.enabled===0?'ok':'ghost amb'}" onclick="toggleSkillStatus(${s.id},${s.enabled===0?1:0},'${escQ(s.name)}')">${s.enabled===0?'启用':'停用'}</button>
        ${s.builtin?'<span style="font-size:12px;color:var(--mut);align-self:center;">内置不可删</span>':(s.scope==='public'?'<span class="st" style="background:#e8f5e9;color:#2e7d32;align-self:center;">市场在售</span>':`<button class="btn sm ghost" onclick="marketPublishFrom('skill','${escQ(s.name.replace(/'/g,"\\'"))}')">⬆ 发布</button><button class="btn sm red" onclick="deleteSkill(${s.id},'${escQ(s.name)}')">删除</button>`)}
      </div>
    </div></div>`).join('') + '</div>';
}
async function toggleSkillStatus(id, enabled, name) {
  if(!enabled && name && !(await _confirmImpact('skill', name, '停用'))) return;
  await api(`/api/studio/skills/${id}/${enabled?'enable':'disable'}`, {method:'POST'});
  toast(enabled ? '已启用' : '已停用');
  loadSkills();
  loadMinePlugins();
  loadMarket();
  loadMarketManage();
}
let skillEditId = null;
let skillPrevEnabled = 1;
let skillEditObj = null;   // P2-4：编辑时缓存原始技能对象，保存时合并，避免清空未展示字段
function editSkill(id) {
  skillEditId = id;
  showModal('skill');
  // 回填
  api('/api/studio/skills').then(items=>{
    const s = items.find(x=>x.id===id);
    if(!s) return;
    skillEditObj = s;   // P2-4：保留原始（含 triggers/frontmatter/references/examples/scripts…）
    document.getElementById('f-name').value = s.name;
    document.getElementById('f-desc').value = s.description||'';
    document.getElementById('f-content').value = s.content||'';
    skillPrevEnabled = s.enabled===0 ? 0 : 1;
    const en = document.getElementById('f-enabled');
    if(en) en.checked = skillPrevEnabled === 1;
  });
}
function openSkillForm(id) {
  // ★ 2026-11-20：支持带 id 打开编辑。此前签名无参 ⇒ 草稿箱的「✏️ 查看」
  //   调 openSkillForm(123) 时参数被静默丢弃，弹出一张**空白新建表单** ——
  //   用户以为在查看/编辑草稿，实际在新建；保存后凭空多出一条同名技能。
  if (id) { editSkill(Number(id)); return; }
  skillEditId = null;
  skillPrevEnabled = 1;
  showModal('skill');
  const en = document.getElementById('f-enabled');
  if(en) en.checked = true;
}
async function saveSkill() {
  const name = document.getElementById('f-name').value.trim();
  if(!name) { toast('名称必填'); return; }
  // P2-4（2026-10-27）：编辑时以原始技能对象为底，只覆盖界面展示的 3 个字段，
  //   保留 triggers / frontmatter / references / examples / scripts / allowed_tools /
  //   dependencies / skill_type / category 等未展示字段 —— 否则后端把这些字段按 None 清空。
  let body;
  if(skillEditId && skillEditObj) {
    body = Object.assign({}, skillEditObj, {
      name,
      description: document.getElementById('f-desc').value,
      content: document.getElementById('f-content').value,
    });
  } else {
    body = {
      name,
      description: document.getElementById('f-desc').value,
      content: document.getElementById('f-content').value,
    };
  }
  const enEl = document.getElementById('f-enabled');
  const wantEnabled = !enEl || enEl.checked ? 1 : 0;
  let sid = null;
  if(skillEditId) { await api('/api/studio/skills/'+skillEditId, {method:'PUT', body:JSON.stringify(body)}); sid = skillEditId; toast('已更新'); }
  else { const r = await api('/api/studio/skills', {method:'POST', body:JSON.stringify(body)}); sid = r && r.id; toast('已创建'); if(_mmCreate){ _mmCreate = null; await mmAutoPublish('skill', name); } }
  // 同步启用状态（后端 create/update 不接收 enabled，走独立 enable/disable 接口）
  if(sid && wantEnabled !== skillPrevEnabled) {
    await api('/api/studio/skills/'+sid+'/'+(wantEnabled?'enable':'disable'), {method:'POST'});
  }
  closeModal(); skillEditId = null; skillPrevEnabled = 1; skillEditObj = null; loadSkills(); loadMinePlugins(); loadMarket(); loadMarketManage();
}
async function deleteSkill(id, name) {
  if(name && !(await _confirmImpact('skill', name, '删除'))) return;
  if(!(await confirmDialog('确认删除该 Skill？'))) return;
  await api(`/api/studio/skills/${id}`, {method:'DELETE'});
  toast('已删除'); loadSkills(); loadMinePlugins(); loadMarket(); loadMarketManage();
}
// 2026-09-17：草稿箱「✓ 发布」——此前调用的是从未定义的 publishSkill()，按钮点了报错。
//   走 /api/studio/skills/{sid}/publish（含依赖校验：依赖技能须存在、已发布且版本达标）。
async function publishSkill(id) {
  if(!(await confirmDialog('确认发布该草稿为可用技能？\n\n发布后 AI 即可消费该技能；依赖未满足时会被拒绝并给出原因。'))) return;
  try{
    const r = await api(`/api/studio/skills/${id}/publish`, {method:'POST', body:'{}'});
    if(r.error){ toast('发布失败：' + r.error); return; }
    toast('已发布');
    loadSkillCombined();
  }catch(e){ toast('发布失败：' + (e.message||e)); }
}
async function uploadSkill(input) {
  const file = input.files[0];
  if(!file) return;
  const fd = new FormData();
  fd.append('file', file);
  const r = await fetch('/api/studio/skills/upload', {method:'POST', body:fd}).then(x=>x.json());
  input.value = '';
  if(r.error) { toast('解析失败：'+r.error); return; }
  // 预览确认后入库
  const ok = await confirmDialog(`技能包解析成功：\n名称：${r.name}\n描述：${r.description}\n触发词：${(r.triggers||[]).join(', ')||'-'}\n文件数：${r.file_count||0}\n\n确认入库？`, {title:'技能包解析成功', okText:'确认入库'});
  if(!ok) { _mmCreate = null; return; }
  const body = {
    name: r.name, description: r.description,
    triggers: r.triggers||[], category: r.category||'',
    content: r.content||'', skill_type: 'package',
    frontmatter: JSON.stringify(r),
  };
  await api('/api/studio/skills', {method:'POST', body:JSON.stringify(body)});
  if(_mmCreate){ _mmCreate = null; await mmAutoPublish('skill', body.name); }
  toast('技能包已入库'); loadSkills(); loadMinePlugins(); loadMarket(); loadMarketManage();
}
// 2026-08-11 优化：st-mcp 页内 Tab 切换（MCP 服务器 / 工具注册表），记忆上次停留页
let stmTab = 'stm-mcp';
function applyMCPTab() {
  document.querySelectorAll('#st-mcp .subtab span').forEach(s=>s.classList.toggle('on', s.dataset.tab===stmTab));
  const mcp = document.getElementById('stm-mcp-legacy'), tools = document.getElementById('stm-tools');
  if(mcp) mcp.classList.toggle('on', stmTab==='stm-mcp');
  if(tools) tools.classList.toggle('on', stmTab==='stm-tools');
}
async function loadMCPServers() {
  const all = await api('/api/studio/mcp-servers');
  const tabCount = document.getElementById('mcp-tab-count');
  if(tabCount) tabCount.textContent = all.length;
  // 状态筛选（启用/停用）+ 类型筛选（内置/自定义）
  const fs = document.getElementById('mcp-status-filter');
  const fsv = fs ? fs.value : '';
  const ft = document.getElementById('mcp-type-filter');
  const ftv = ft ? ft.value : '';
  const items = all.filter(s => {
    if(fsv==='enabled' && s.enabled===0) return false;
    if(fsv==='disabled' && s.enabled!==0) return false;
    const builtin = s.builtin===1;
    if(ftv==='builtin' && !builtin) return false;
    if(ftv==='custom' && builtin) return false;
    return true;
  });
  const sum = document.getElementById('mcp-summary');
  if(sum) sum.textContent = `共 ${items.length} 个服务器 · ${items.filter(s=>s.status==='online').length} 在线 · ${items.filter(s=>s.enabled!==0).length} 启用`;
  const box = document.getElementById('mcp-cards');
  if(!box) return;  // 旧 MCP 服务器管理已迁移到「MCP」主菜单入口
  if(!items.length){
    box.innerHTML = `<div style="grid-column:1/-1;padding:36px;text-align:center;color:var(--mut);font-size:13.5px;">${all.length?'无匹配的 MCP 服务器（调整筛选条件）':'暂无 MCP 服务器，点击「＋ 添加 MCP 服务器」创建'}</div>`;
    return;
  }
  box.innerHTML = items.map(s=>{
    const resN = (()=>{ try{return JSON.parse(s.resources||'[]').length;}catch(e){return 0;} })();
    const prmN = (()=>{ try{return JSON.parse(s.prompts||'[]').length;}catch(e){return 0;} })();
    const toolN = (()=>{ try{return JSON.parse(s.tools||'[]').length;}catch(e){return 0;} })();
    const proto = s.protocol_version?`<span class="st b">${s.protocol_version}</span>`:'';
    const err = s.last_error?`<div style="font-size:12.5px;color:var(--red);margin-top:4px;" title="${escA(s.last_error)}">⚠ ${esc(s.last_error).slice(0,80)}</div>`:'';
    // ★ 2026-10-23：状态徽章如实反映**探测结果**，不美化未知态。
    //   原：只有 online 显示徽章，offline/unknown 一律什么都不显示（用户看不出
    //   "是没检测"还是"检测失败"）。且延迟为 NULL 时会渲染成 "nullms"。
    //   现在：online→绿 / offline→红 / unknown（未检测）→灰「未检测」/ 其它→灰「未知」，
    //   延迟无值时显示「-」而不是 nullms。
    const _st = s.status || 'unknown';
    const statusBadge = _st==='online' ? '<span class="st ok">online</span>'
                      : _st==='offline' ? '<span class="st r">offline</span>'
                      : _st==='unknown' ? '<span class="st b">未检测</span>'
                      : `<span class="st b">${esc(_st)}</span>`;
    // ★ B5-3：内置 MCP 必须说清「它是什么」——
    //   此前卡片只有名字 +「内置不可删」，用户看不出这个条目指向哪、为什么删不掉。
    //   事实（据 audit_logs.event_type='mcp_tool_call' 审计）：它**被真实调用过 22 次**
    //   （2026-09-24 02:24~06:33，user=mcp-client，含成功与失败），
    //   但 **09-25 之后零调用** ⇒ 「建库时验证过、此后未被使用」。
    const builtinNote = s.builtin
      ? `<div class="kv"><span>用途</span><b>本平台<b style="color:var(--blue-d,#3478f6);">自己</b>的 MCP 网关（${esc(s.endpoint||'')}）
           —— 把 graphrag_search / impact_analysis / ontology_validate 通过 MCP 协议对外供给，
           再作为「内置 MCP」回注给 Agent</b></div>
         <div class="kv"><span>真实调用</span><b>${s.call_scope==='platform_gateway_all'
             ? `本平台 MCP 网关被调用 <b>${esc(s.call_total ?? 0)}</b> 次${s.call_last?('，末次 '+esc(String(s.call_last).slice(0,16))):''}
                <span style="font-size:12.5px;color:var(--mut);">（口径：audit_logs · mcp_tool_call，
                <b>尚未按服务器区分</b>，故不能归因到单个 MCP）</span>`
             : '统计不可用'}</b></div>`
      : '';
    return `<div class="panel"><div class="ph">${s.name} ${s.builtin?'<span class="st b">内置</span>':''} ${statusBadge} <span class="st ${s.enabled===0?'r':'ok'}">${s.enabled===0?'停用':'启用'}</span> ${proto}</div>
    <div class="pb"><div class="kv"><span>端点</span><b>${s.endpoint}</b></div>
    <div class="kv"><span>传输</span><b>${s.transport||'sse'}</b></div>
    <div class="kv"><span>清单</span><b>${toolN} 工具 / ${resN} 资源 / ${prmN} 提示词</b></div>
    <div class="kv"><span>延迟</span><b>${(s.latency_ms==null||s.latency_ms==='')?'-':esc(String(s.latency_ms))+'ms'}</b> <span style="font-size:12.5px;color:var(--mut);">巡检 ${(s.last_check||'').slice(5,19)||'未检测'}</span></div>
    ${builtinNote}
    ${err}
    <div style="margin-top:6px;display:flex;gap:6px;">
      <button class="btn sm ghost" onclick="testMCP(${s.id})" title="initialize + tools/list 连通测试，并刷新工具清单/参数契约">🔌 测试/发现</button>
      <button class="btn sm ghost" onclick="editMCP(${s.id})">✏️</button>
      <button class="btn sm ${s.enabled===0?'ok':'ghost amb'}" onclick="toggleMCPStatus(${s.id},${s.enabled===0?1:0},'${escQ(s.name)}')">${s.enabled===0?'启用':'停用'}</button>
      ${s.builtin?'<span style="font-size:12px;color:var(--mut);align-self:center;">内置不可删</span>':(s.scope==='public'?'<span class="st" style="background:#e8f5e9;color:#2e7d32;align-self:center;">市场在售</span>':`<button class="btn sm ghost" onclick="marketPublishFrom('mcp','${escQ(s.name.replace(/'/g,"\\'"))}')">⬆ 发布</button><button class="btn sm red" onclick="deleteMCP(${s.id},'${escQ(s.name)}')">删除</button>`)}
    </div></div></div>`;
  }).join('');
}
async function toggleMCPStatus(id, enabled, name) {
  if(!enabled && name && !(await _confirmImpact('mcp', name, '停用'))) return;
  await api(`/api/studio/mcp-servers/${id}/${enabled?'enable':'disable'}`, {method:'POST'});
  toast(enabled ? '已启用' : '已停用');
  loadMCPServers();
  loadMinePlugins();
  loadMarket();
  loadMarketManage();
}
async function readMCPResource(sid, uri) {
  if(!uri) return;
  try {
    const r = await api(`/api/studio/mcp-servers/${sid}/read-resource?uri=${encodeURIComponent(uri)}`);
    const ok = r.ok!==false && !r.is_error;
    toast(ok ? '资源读取成功' : '资源读取失败：'+(r.result||'').slice(0,80));
    if(ok) { const body = document.getElementById('mcp-detail-body'); if(body) body.innerHTML += `<div class="panel" style="margin-top:8px;"><div class="ph">资源内容</div><pre style="white-space:pre-wrap;font-size:12.5px;max-height:220px;overflow:auto;margin:0;">${esc(r.result)}</pre></div>`; }
  } catch(e) { toast('❌ 读取失败：'+e.message); }
}
let mcpEditId = null;
/** 安全回填 transport 下拉（★ B5-4）。
 *
 *  `<select>` 的铁律：**value 只能取现有 option 的 value**。
 *  设一个不存在的值，浏览器会**默默把 value 置成 ""**（不是报错、不是保持原值）——
 *  于是「编辑打开时下拉是空的 → 用户没管它 → 保存 → transport 被写成空串」。
 *  库里确实存在这种值（早期前端下发 `streamable_http`，而后端只认 `http`），
 *  所以**不能只对齐枚举**，还得防"库里出现下拉没有的值"—— 补一个临时 option 原样保留，
 *  用户看得见自己那台是什么、并且能主动改成别的（这才是"允许修正"而不是"静默改写"）。
 */
function setTransportSelect(sel, val) {
  if (!sel) return;
  const v = (val == null ? '' : String(val)).trim() || 'http';
  if (!Array.from(sel.options).some(o => o.value === v)) {
    const o = document.createElement('option');
    o.value = v; o.textContent = v + '（历史值，可改为 http / sse）';
    sel.appendChild(o);
  }
  sel.value = v;
}
/** MCP 编辑弹窗回填（★ B5-4）。
 *
 *  改前（米爸报「编辑后保存，页面内容还是展示默认信息」）的三个独立缺陷：
 *   ① `f-tool-desc` 被**硬编码成空串** —— 描述既不加载也无处保存（后端当时也没这列）。
 *   ② Headers 只调 `addToolHeader()` 铺一条**空行**，既没读 `headers_masked`，
 *      用户看到的是"我配的认证头不见了"（值确实脱敏了，但**key 名与"已配置"必须显示**）。
 *   ③ 重试/退避三框（`f-tool-retries` 等）**完全没管** —— 而 MCP 走的是
 *      `mcp-servers` 端点、根本没有 retry_policy 字段 ⇒ 展示的是纯装饰，
 *      用户改了以为生效、实际毫无作用。
 *
 *  判据纪律：脱敏 ≠ 不显示。凭据类字段的形态是
 *  **回显 key + 「已配置」标记 + 留空即"不改"**，而不是留一条空白输入框装作没配过。
 */
function editMCP(id) {
  toolEditId = id;
  mcpEditId = id;
  showModal('tool');
  document.getElementById('tool-modal-title').textContent = '编辑 MCP 服务器';
  api('/api/studio/mcp-servers').then(items=>{
    const s = items.find(x=>x.id===id);
    if(!s) { toast('未找到该 MCP 服务器，请刷新后重试'); return; }
    document.getElementById('f-tool-type').value = 'mcp';
    toggleToolType();
    document.getElementById('f-tool-name').value = s.name;
    document.getElementById('f-tool-name').disabled = true;
    // ★ 描述：此前恒为空串（用户"描述信息不见了"的直接原因）
    document.getElementById('f-tool-desc').value = s.description||'';
    setTransportSelect(document.getElementById('f-tool-transport'), s.transport);
    document.getElementById('f-tool-url-mcp').value = s.endpoint||'';
    // Headers：出参已脱敏（只有 {key: {set, len}}）⇒ 只读行显示 Key + 掩码
    _hdrDeleted = [];                      // 每次打开弹窗重置删除台账
    const hdrList = document.getElementById('tool-headers-list');
    if (hdrList) {
      hdrList.innerHTML = '';
      const masked = s.headers_masked || {};
      const keys = Object.keys(masked);
      if (!keys.length) {
        addToolHeader();                   // 一个都没有：给一条空行直接填
      } else {
        keys.forEach(k => {
          const info = masked[k] || {};
          const maskText = info.set ? ('******（' + info.len + ' 位）') : '（空值）';
          hdrList.appendChild(_hdrRow('masked', k, maskText));
        });
      }
    }
    // ★ 2026-11-06：把「当前生效状态」直接摆在编辑框里，用户不必回到卡片去看。
    renderMcpStatus(s);
    _curMcpId = id;
    // ★ 2026-11-06：工具清单入口的摘要（不展开也先告诉用户"有多少、几个是写"），
    //   并清掉上一次打开其它 MCP 时的缓存/面板状态（否则会串到上一个服务的工具）。
    _mcpToolsCache = null;
    (function(){
      const panel = document.getElementById('f-mcp-tools-panel');
      if(panel) panel.style.display = 'none';
      const list = document.getElementById('f-mcp-tools-list');
      if(list) list.innerHTML = '';
      const q = document.getElementById('f-mcp-tools-q'); if(q) q.value = '';
      const f = document.getElementById('f-mcp-tools-filter'); if(f) f.value = '';
      const sum = document.getElementById('f-mcp-tools-sum');
      if(sum){
        let n = 0;
        try{ const t = typeof s.tools === 'string' ? JSON.parse(s.tools||'[]') : (s.tools||[]); n = (t||[]).length; }catch(e){ n = 0; }
        sum.textContent = n ? ('服务端提供 ' + n + ' 个工具（点开可看档位与用途）') : '（尚无工具清单，先点上方测试连通）';
      }
    })();
  }).catch(e=>{ toast('加载 MCP 配置失败：'+(e && (e.message||e))); });
}

// ── MCP「是否还生效」的可见化（2026-11-06） ─────────────────────────────
// 用户诉求原话：「MCP 还是没看到测试入口，怎么简单进行测试看是否还生效」
// 关键点：用户要的是「还生效吗」，不只是「能连通吗」⇒ 状态与测试都要给。
//   生效判据（按后端真实消费口径）：mcp_servers.status='online' 且 enabled=1
//   —— 只有这两条同时成立，工具才会被注入会话（见 repositories/agent_repo.py）。
let _curMcpId = 0;

function renderMcpStatus(s) {
  const el = document.getElementById('f-mcp-status');
  if (!el) return;
  if (!s) { el.innerHTML = '<span style="color:var(--mut);">（新增后再测试）</span>'; return; }
  const online = s.status === 'online';
  const enabled = s.enabled !== 0;
  const toolN = (() => { try { const t = typeof s.tools === 'string' ? JSON.parse(s.tools || '[]') : (s.tools || []); return Array.isArray(t) ? t.length : 0; } catch (e) { return 0; } })();
  const eff = online && enabled;
  const badge = (ok, txt) => '<span class="badge ' + (ok ? 'g' : 'r') + '">' + txt + '</span>';
  el.innerHTML =
    '<div>生效状态：' + badge(eff, eff ? '✅ 生效中' : '❌ 未生效') +
      (eff ? '' : '<span style="margin-left:6px;color:var(--mut);">原因：' +
        (!enabled ? '已被停用' : 'MCP 服务离线（鉴权或连通失败）') + '</span>') + '</div>' +
    '<div style="margin-top:3px;">连接：' + badge(online, online ? '在线' : '离线') +
      ' · 工具 ' + toolN + ' 个' +
      (s.last_check ? ' · 上次巡检 ' + esc(String(s.last_check).slice(5, 19)) : '') + '</div>' +
    (!online && s.last_error
      ? '<div style="margin-top:3px;color:var(--red,#A32D2D);font-size:12px;word-break:break-all;">错误：' + esc(String(s.last_error).slice(0, 160)) + '</div>'
      : '');
}

async function testMcpFromForm() {
  const btn = document.getElementById('f-mcp-test-btn');
  const res = document.getElementById('f-mcp-test-result');
  if (!_curMcpId) {
    toast('先保存这个 MCP 服务器，再点测试（新增态还没有服务端记录）');
    return;
  }
  if (btn) { btn.disabled = true; btn.textContent = '⏳ 测试中…'; }
  if (res) { res.style.display = 'block'; res.style.background = 'var(--blue-l)'; res.style.color = 'var(--blue-d)'; res.textContent = '正在握手并拉取工具清单…'; }
  try {
    // 走 /discover：同时刷新在线状态、工具清单与参数契约（比只测 /test 更有用）
    const r = await api('/api/studio/mcp-servers/' + _curMcpId + '/discover', { method: 'POST' });
    if (r && r.ok !== false) {
      const n = (r.tools || []).length;
      if (res) {
        res.style.background = 'rgba(47,133,90,.10)';
        res.style.color = '#2f855a';
        res.textContent = '✅ 连通成功：' + n + ' 个工具 · ' + (r.latency_ms || '-') + 'ms'
          + (r.protocol ? ' · 协议 ' + r.protocol : '') + '。状态已刷新，本对话框下方「生效状态」同步更新。';
      }
      // 重新拉一次详情，让状态行立即反映新结果
      try {
        const items = await api('/api/studio/mcp-servers');
        const s = (items || []).find(x => x.id === _curMcpId);
        if (s) renderMcpStatus(s);
      } catch (e) {}
      if (typeof loadMCPServers === 'function') loadMCPServers();
      if (typeof capRender === 'function') { try { capRender('st-mcp'); } catch (e) {} }
    } else {
      if (res) {
        res.style.background = 'rgba(163,45,45,.08)';
        res.style.color = '#A32D2D';
        res.textContent = '❌ 失败：' + ((r && (r.error || r.note)) || '未知错误');
      }
    }
  } catch (e) {
    if (res) {
      res.style.background = 'rgba(163,45,45,.08)';
      res.style.color = '#A32D2D';
      res.textContent = '❌ 请求失败：' + (e && (e.message || e));
    }
  } finally {
    if (btn) { btn.disabled = false; btn.textContent = '🔌 测试连通并刷新'; }
  }
}
async function testMCP(id) {
  toast('正在测试连通并刷新工具清单…');
  // ★ 2026-11-06：端点从 /test 改为 /discover。实测原因：
  //   /test 成功路径调用 update_mcp_status(..., tools) 时拼出 `tools=?, , last_error=...`
  //   ⇒ SQLite `near ",": syntax error` ⇒ 502，且异常分支会把服务**标成 offline**
  //   （点一次「测试」反手把在线服务弄下线）。后端 studio_repo.py 已修，
  //   但运行中的服务仍加载旧代码（需重启才生效）⇒ 前端先走 /discover 绕过。
  //   /discover 同样做 initialize + tools/list，返回字段 tools/latency_ms/protocol 与 /test 兼容，
  //   且额外落库 tool_meta + last_discover ⇒ 一次点击同时完成「测试连通」与「动态发现」。
  try {
    const r = await api(`/api/studio/mcp-servers/${id}/discover`, {method:'POST'});
    if(r.ok!==false) toast(`✅ 连通并已发现：${(r.tools||[]).length} 工具 / ${r.latency_ms}ms${r.protocol?' / 协议 '+r.protocol:''}`);
    else toast(`❌ 失败：${r.error||r.note||''}`);
  } catch(e) { toast('❌ 测试失败：'+e.message); }
  loadMCPServers();
}
async function deleteMCP(id, name) {
  if(name && !(await _confirmImpact('mcp', name, '删除'))) return;
  if(!(await confirmDialog('确认删除？'))) return;
  await api(`/api/studio/mcp-servers/${id}`, {method:'DELETE'});
  toast('已删除'); loadMCPServers(); loadMinePlugins(); loadMarket(); loadMarketManage();
}

// ══════════════════════════════════════════════════════════════════════════
// MCP 工具清单查看（2026-11-06）
// 用户诉求：「MCP 的工具集合在哪里可以看到，是否可以在 MCP 的编辑页面提供查看入口」
//
// 为什么需要：工具清单此前只存库里（mcp_servers.tool_meta），界面只有能力中心卡片上
//   「工具 71 个」一个数字 ⇒ 无法回答"提供了什么、哪些是写操作"。
//   而 71 个里 **42 个非只读** —— 这恰恰是最该被看见的部分。
//
// 判据：清单来自 `/api/studio/mcp-servers/{id}/tools`，它合并
//   `tools` 表的 side_effect 标注 + `tool_meta` 的描述；
//   未同步过的工具用派生值兜底（避免"MCP 刚发现、界面显示空清单"）。
// ══════════════════════════════════════════════════════════════════════════
let _mcpToolsCache = null;

async function toggleMcpTools(){
  const panel = document.getElementById('f-mcp-tools-panel');
  if(!panel) return;
  if(panel.style.display !== 'none'){ panel.style.display = 'none'; return; }
  if(!_curMcpId){ toast('先保存这个 MCP 服务器，再查看工具清单'); return; }
  panel.style.display = 'block';
  await loadMcpTools();
}

async function loadMcpTools(){
  const list = document.getElementById('f-mcp-tools-list');
  const sum = document.getElementById('f-mcp-tools-sum');
  if(!list) return;
  list.innerHTML = '<div style="padding:12px;color:var(--mut);font-size:12.5px;">正在读取工具清单…</div>';
  try{
    const r = await api(`/api/studio/mcp-servers/${_curMcpId}/tools`);
    if(r && r.error){ list.innerHTML = '<div style="padding:12px;color:var(--red,#A32D2D);font-size:12.5px;">'+esc(r.error)+'</div>'; return; }
    _mcpToolsCache = r;
    if(sum){
      const c = r.counts || {};
      sum.innerHTML = '共 <b>'+ (r.total||0) +'</b> 个 · 只读 '+ (c.read||0)
        + ' · 写 <b style="color:#BA7517;">'+ (c.write||0) +'</b>'
        + ' · 破坏性 <b style="color:#A32D2D;">'+ (c.destructive||0) +'</b>'
        + (r.last_discover ? ' · 上次发现 '+esc(String(r.last_discover).slice(5,19)) : '');
    }
    renderMcpTools();
  }catch(e){
    list.innerHTML = '<div style="padding:12px;color:var(--red,#A32D2D);font-size:12.5px;">读取失败：'+esc(e.message||e)+'</div>';
  }
}

function renderMcpTools(){
  const list = document.getElementById('f-mcp-tools-list');
  if(!list || !_mcpToolsCache) return;
  const q = (document.getElementById('f-mcp-tools-q')||{}).value || '';
  const f = (document.getElementById('f-mcp-tools-filter')||{}).value || '';
  const ql = q.trim().toLowerCase();
  const items = (_mcpToolsCache.items || []).filter(it=>{
    if(f && (it.side_effect||'read') !== f) return false;
    if(!ql) return true;
    return (String(it.name||'').toLowerCase().includes(ql)
         || String(it.description||'').toLowerCase().includes(ql));
  });
  if(!items.length){
    list.innerHTML = '<div style="padding:12px;color:var(--mut);font-size:12.5px;">无匹配工具</div>';
    return;
  }
  const badge = (eff)=>{
    const m = {read:['#EAF3DE','#3B6D11','只读'], write:['#FAEEDA','#854F0B','写'],
               destructive:['#FCEBEB','#A32D2D','破坏性']}[eff] || ['#F1EFE8','#5F5E5A',eff||'-'];
    return '<span style="flex:none;background:'+m[0]+';color:'+m[1]+';border-radius:4px;padding:1px 6px;font-size:11.5px;white-space:nowrap;">'+m[2]+'</span>';
  };
  list.innerHTML = items.map(it=>{
    const src = it.side_effect_source === 'manual'
      ? '<span style="color:#185FA5;font-size:11.5px;" title="人工设定，MCP 升级也不会被覆盖">manual</span>'
      : '<span style="color:var(--mut);font-size:11.5px;" title="按平台契约自动派生，MCP 升级会跟着变">auto</span>';
    const dep = it.status === 'deprecated'
      ? '<span style="color:#A32D2D;font-size:11.5px;">（服务端已移除）</span>' : '';
    // ★ 2026-11-06（用户：「显示标 manual 怎么操作」）：上一版**只展示、没给操作入口**
    //   —— 用户能看到 manual/auto 标签，却无法把某个工具标成 manual（只能直接调接口）。
    //   这里每行右侧加一个紧凑下拉：自动 / 只读 / 写 / 破坏性。
    //   选「自动」= 交回派生（清掉 manual 标记并按当前规则重推）；
    //   选其它三个 = 写 side_effect_source='manual'，此后 discover 永不覆盖。
    const _eff = it.side_effect || 'read';
    const opts = [['auto','自动'],['read','只读'],['write','写'],['destructive','破坏性']];
    const selHtml = '<select class="mcp-eff-sel" data-name="' + escA(it.name) + '" '
      + 'onchange="onMcpEffectChange(this)" title="设定该工具的副作用档位；选「自动」= 交回按平台契约派生" '
      + 'style="flex:none;border:1px solid var(--line);border-radius:5px;padding:1px 3px;font-size:11.5px;'
      + 'background:#fff;color:var(--mut);cursor:pointer;max-width:74px;">'
      + opts.map(o=>'<option value="'+o[0]+'"'+(o[0]===_eff?' selected':'')+'>'+o[1]+'</option>').join('')
      + '</select>';
    return '<div style="display:flex;gap:8px;align-items:flex-start;padding:6px 10px;border-bottom:1px solid var(--line);">'
      + badge(it.side_effect)
      + '<div style="flex:1;min-width:0;">'
      +   '<div style="font-size:12.5px;word-break:break-all;"><b>'+esc(it.name)+'</b> '+dep
      +     '<span style="margin-left:6px;">'+src+'</span></div>'
      +   '<div style="font-size:11.5px;color:var(--mut);line-height:1.5;margin-top:1px;">'
      +     esc(String(it.description||'').slice(0,140) || '（无描述）')+'</div>'
      + '</div>'
      + selHtml + '</div>';
  }).join('');
}

// 改档：把某个工具的副作用标成人工设定（或交回自动派生）
// 判据：接口 POST /api/studio/mcp-servers/{sid}/tools/{name}/side-effect
//   body {"side_effect": "read|write|destructive|auto"}
//   返回 {"ok":true,"mode":"manual","side_effect":...} 或 {"ok":true,"mode":"auto",...}
async function onMcpEffectChange(sel){
  const name = sel.getAttribute('data-name') || '';
  const val = sel.value;
  if(!name || !_curMcpId) return;
  sel.disabled = true;
  try{
    const r = await api('/api/studio/mcp-servers/' + _curMcpId
      + '/tools/' + encodeURIComponent(name) + '/side-effect',
      { method:'POST', body: JSON.stringify({ side_effect: val }) });
    if(r && r.error){
      toast('改档失败：' + r.error);
      sel.disabled = false;
      return;
    }
    if(val === 'auto'){
      toast('已交回自动派生：' + name + '（会跟随平台契约变化）');
    }else{
      toast('已标为人工设定：' + name + ' → ' + val + '（此后 MCP 升级不会覆盖）');
    }
    // 原地刷新：保留搜索词 / 档位筛选 / 滚动位置，避免整块跳回顶部
    await reloadMcpToolsKeepView();
  }catch(e){
    toast('改档失败：' + (e && e.message || e));
    sel.disabled = false;
  }
}

// 重新拉清单但保留用户在工具栏上的输入与滚动位置（改档后调用）
async function reloadMcpToolsKeepView(){
  const list = document.getElementById('f-mcp-tools-list');
  const sc = list ? list.scrollTop : 0;
  const qEl = document.getElementById('f-mcp-tools-q');
  const fEl = document.getElementById('f-mcp-tools-filter');
  const qv = qEl ? qEl.value : '';
  const fv = fEl ? fEl.value : '';
  await loadMcpTools();          // 内部会 renderMcpTools()，用的是当前 input 值
  if(qEl) qEl.value = qv;
  if(fEl) fEl.value = fv;
  renderMcpTools();              // 按恢复后的条件再渲一次
  const l2 = document.getElementById('f-mcp-tools-list');
  if(l2) l2.scrollTop = sc;
}

// ── P0 平台化：Agent 管理 ──
let agentEditId = null;
let agentRunId = null;
// 优化1：工具调用日志（可观测）——独立 Tab + 筛选（Agent/类别/工具类型/成败）
let agentTab = 'sta-agents';
function switchAgentTab(el, id) {
  agentTab = id;
  document.querySelectorAll('#st-agent .subtab span').forEach(s=>s.classList.toggle('on', s.dataset.tab===id));
  const agents = document.getElementById('sta-agents'), logs = document.getElementById('sta-logs');
  if(agents) agents.classList.toggle('on', id==='sta-agents');
  if(logs) logs.classList.toggle('on', id==='sta-logs');
  if(id==='sta-logs') { loadLogFilterAgents(); loadToolLogs(); }
}
async function loadLogFilterAgents() {
  const sel = document.getElementById('log-filter-agent');
  if(!sel || sel.options.length > 1) return;
  try {
    const items = await api('/api/studio/agents');
    sel.innerHTML = '<option value="">全部 Agent</option>' +
      items.map(a=>`<option value="${escA(a.display_name||a.name)}">${esc(a.display_name||a.name)}</option>`).join('');
  } catch(e) {}
}
let _logs = { page:1, size:15 };
function logApplyFilter() { _logs.page = 1; loadToolLogs(); }
async function loadToolLogs() {
  const el = document.getElementById('tool-logs');
  const g = id => document.getElementById(id)?.value || '';
  const kind = g('log-filter-kind'), type = g('log-filter-type'), ok = g('log-filter-ok');
  const agent = encodeURIComponent(g('log-filter-agent'));
  const params = new URLSearchParams({page:_logs.page, limit:_logs.size});
  if(agent) params.set('agent', agent);
  if(kind) params.set('call_kind', kind);
  if(type) params.set('tool_type', type);
  if(ok !== '') params.set('ok', ok);
  try {
    const r = await api('/api/studio/tool-logs?' + params.toString());
    const logs = Array.isArray(r) ? r : ((r||{}).items||[]);
    const total = Array.isArray(r) ? r.length : ((r||{}).total||0);
    const cnt = document.getElementById('log-tab-count');
    if(cnt) cnt.textContent = total;
    const sum = document.getElementById('log-summary');
    if(sum) sum.textContent = `共 ${total} 条`;
    const pagerEl = document.getElementById('tool-logs-pager');
    if(!logs.length) {
      el.innerHTML = '<div style="padding:12px;color:var(--mut);font-size:13.5px;">暂无调用日志（Agent 执行工具 / 触发技能时自动记录）</div>';
      if(pagerEl) pagerEl.innerHTML = '';
      return;
    }
    el.innerHTML = `<table class="t">
      <tr><th>时间</th><th>Agent</th><th>名称</th><th>类别</th><th>类型</th><th>结果摘要</th><th>耗时</th><th>状态</th></tr>` +
      logs.map(l=>`<tr>
        <td style="font-size:12.5px;">${(l.created_at||'').slice(5,19)}</td>
        <td style="font-size:13.5px;">${esc(l.agent_name||'-')}</td>
        <td><b>${esc(l.tool_name)}</b></td>
        <td><span class="st ${l.call_kind==='skill'?'w':'b'}">${l.call_kind||'tool'}</span></td>
        <td><span class="tag">${l.tool_type||'-'}</span></td>
        <td style="font-size:12.5px;color:var(--mut);max-width:260px;overflow:hidden;text-overflow:ellipsis;white-space:nowrap;" title="${escA(l.result||'')}">${esc(l.result||'').slice(0,60)}</td>
        <td>${l.latency_ms}ms</td>
        <td><span class="st ${l.ok?'ok':'r'}">${l.ok?'成功':'失败'}</span></td>
      </tr>`).join('') + '</table>';
    if(pagerEl) renderPagerBar({
      el: pagerEl, total, page: _logs.page, size: _logs.size,
      onPage: p => { _logs.page = p; loadToolLogs(); },
      onSize: s => { _logs.size = s; _logs.page = 1; loadToolLogs(); }
    });
  } catch(e) { el.innerHTML = `<div style="color:var(--red);font-size:13.5px;">加载失败：${esc(e.message)}</div>`; }
}
async function toggleAgentStatus(id, cur) {
  const act = cur==='active' ? 'disable' : 'enable';
  await api(`/api/studio/agents/${id}/${act}`, {method:'POST'});
  toast(act==='enable' ? '已启用' : '已停用');
  loadAgents();
}

// ── 项目级持久记忆（Project Constitution）：规范/基线/决策/经验管理（st-projmem）──
let _pmEdit = {mode:null, id:null, projectId:''};
let _pmCache = [];
async function loadPMProjects(){
  const sel = document.getElementById('pm-project');
  if(!sel) return;
  try{
    const projects = await api('/api/projects');
    const def = await api('/api/projects/default');
    const defId = def ? def.id : (projects[0] ? projects[0].id : '');
    sel.innerHTML = (projects||[]).map(p=>`<option value="${escA(p.id)}">${esc(p.name)}${p.code?`（${esc(p.code)}）`:''}</option>`).join('');
    if(_pmEdit.projectId && [...sel.options].some(o=>o.value===_pmEdit.projectId)) sel.value = _pmEdit.projectId;
    else if(defId) sel.value = defId;
  }catch(e){ /* 静默 */ }
}
async function loadProjectMemories(){
  const el = document.getElementById('pm-cards');
  if(!el) return;
  let pid = document.getElementById('pm-project')?.value || '';
  if(!pid){ await loadPMProjects(); pid = document.getElementById('pm-project')?.value || ''; }  // 项目下拉未就绪先加载
  if(!pid){ el.innerHTML = '<div class="loading">请先选择项目</div>'; return; }
  const cat = document.getElementById('pm-category')?.value || '';
  try{
    const list = await api(`/api/projects/${encodeURIComponent(pid)}/memories?all=1${cat?`&category=${encodeURIComponent(cat)}`:''}`);
    _pmCache = list || [];
    const sum = document.getElementById('pm-summary');
    if(sum) sum.textContent = `共 ${_pmCache.length} 条 · ${_pmCache.filter(m=>m.enabled).length} 启用`;
    if(!_pmCache.length){ el.innerHTML = '<div class="loading">暂无记忆条目。<br>本页是<b>人工维护的项目台账</b>（规范/基线/决策/经验），<b>不会</b>从 AI 记忆自动生成 —— '
      + '只有在这里手工新增并启用的条目，才会作为「项目规范基线」注入该项目下 AI 会话的提示词。点击「＋ 新增记忆」开始。</div>'; return; }
    const catMeta = {规范:'#E6F1FB', 基线:'#FFF3E0', 决策:'#EDE7F6', 经验:'#EAF3DE'};
    el.innerHTML = _pmCache.map(m=>`
      <div class="panel">
        <div class="ph"><span class="st" style="background:${catMeta[m.category]||'#eef1f6'};color:var(--blue-d);">${esc(m.category)}</span> ${esc(m.title)} ${m.enabled?'':'<span class="st r">停用</span>'}
          <span style="flex:1"></span>
          <button class="btn sm ghost" onclick="toggleProjectMemory(${m.id},${m.enabled?0:1})" title="启用/停用">${m.enabled?'停用':'启用'}</button>
        </div>
        <div class="pb" style="font-size:13.5px;color:var(--ink);white-space:pre-wrap;word-break:break-all;max-height:160px;overflow-y:auto;">${esc(m.content||'-')}</div>
        <div style="display:flex;gap:6px;padding:8px 12px;border-top:1px solid var(--line);">
          <button class="btn sm ghost" onclick="editProjectMemory(${m.id})">✏️ 编辑</button>
          <button class="btn sm red" onclick="deleteProjectMemory(${m.id})">🗑 删除</button>
        </div>
      </div>`).join('');
  }catch(e){ el.innerHTML = `<div style="color:var(--red);font-size:13.5px;">加载失败：${esc(e.message)}</div>`; }
}
function openProjectMemoryForm(){
  _pmEdit = {mode:'create', id:null, projectId: document.getElementById('pm-project')?.value || ''};
  showModal('projmem');
  document.getElementById('pm-form-title').textContent = '新增项目记忆';
  document.getElementById('f-pm-category').value = '规范';
  document.getElementById('f-pm-title').value = '';
  document.getElementById('f-pm-content').value = '';
  document.getElementById('f-pm-enabled').value = '1';
}
function editProjectMemory(id){
  const m = (_pmCache||[]).find(x=>x.id===id);
  if(!m) return;
  _pmEdit = {mode:'edit', id, projectId: document.getElementById('pm-project')?.value || ''};
  showModal('projmem');
  document.getElementById('pm-form-title').textContent = '编辑项目记忆';
  document.getElementById('f-pm-category').value = m.category || '规范';
  document.getElementById('f-pm-title').value = m.title || '';
  document.getElementById('f-pm-content').value = m.content || '';
  document.getElementById('f-pm-enabled').value = m.enabled ? '1' : '0';
}
async function saveProjectMemory(){
  const title = document.getElementById('f-pm-title').value.trim();
  if(!title){ toast('标题必填'); return; }
  const body = {
    category: document.getElementById('f-pm-category').value,
    title,
    content: document.getElementById('f-pm-content').value,
    enabled: document.getElementById('f-pm-enabled').value === '1' ? 1 : 0,
  };
  const pid = _pmEdit.projectId;
  try{
    if(_pmEdit.mode === 'edit'){
      await api(`/api/projects/${encodeURIComponent(pid)}/memories/${_pmEdit.id}`, {method:'PUT', body:JSON.stringify(body)});
      toast('已更新');
    } else {
      await api(`/api/projects/${encodeURIComponent(pid)}/memories`, {method:'POST', body:JSON.stringify(body)});
      toast('已新增');
    }
    closeModal();
    loadProjectMemories();
  }catch(e){ toast('保存失败：' + e.message); }
}
async function toggleProjectMemory(id, enabled){
  await api(`/api/projects/${encodeURIComponent(_pmEdit.projectId || document.getElementById('pm-project')?.value || '')}/memories/${id}`, {method:'PUT', body:JSON.stringify({enabled})});
  toast(enabled ? '已启用' : '已停用');
  loadProjectMemories();
}
async function deleteProjectMemory(id){
  if(!(await confirmDialog('确认删除该记忆条目？删除后 AI 会话将不再注入。'))) return;
  await api(`/api/projects/${encodeURIComponent(_pmEdit.projectId || document.getElementById('pm-project')?.value || '')}/memories/${id}`, {method:'DELETE'});
  toast('已删除');
  loadProjectMemories();
}

// ── 确定性工具钩子（对齐 Claude Code PreToolUse）：工具调用前强制校验（st-hooks）──
let _hookEdit = {mode:null, id:null};
let _hookCache = [];
async function loadToolHooks(){
  const el = document.getElementById('hook-table');
  if(!el) return;
  try{
    const list = await api('/api/studio/tool-hooks');
    _hookCache = list || [];
    const sum = document.getElementById('hook-summary');
    if(sum) sum.textContent = `共 ${_hookCache.length} 条 · ${_hookCache.filter(h=>h.enabled).length} 启用`;
    const actMeta = {block:['⛔','r'], require_confirm:['🙋','a'], warn:['⚠️','w']};
    el.innerHTML = `<table class="t"><thead><tr><th>ID</th><th>名称</th><th>匹配工具</th><th>动作</th><th>参数条件</th><th>提示文案</th><th>状态</th><th>操作</th></tr></thead><tbody>` +
      (_hookCache.length ? _hookCache.map(h=>{
        const am = actMeta[h.action] || actMeta.warn;
        return `<tr>
          <td>#${h.id}</td>
          <td><b>${esc(h.name)}</b><br><span style="font-size:12.5px;color:var(--mut);">${esc(h.description||'')}</span></td>
          <td><code style="font-size:12.5px;">${esc(h.tool_pattern)}</code></td>
          <td><span class="st ${am[1]}">${am[0]} ${esc(h.action)}</span></td>
          <td style="font-size:12.5px;color:var(--mut);">${esc(h.condition_args||'-')}</td>
          <td style="font-size:12.5px;color:var(--mut);max-width:200px;overflow:hidden;text-overflow:ellipsis;white-space:nowrap;" title="${escA(h.message||'')}">${esc(h.message||'-')}</td>
          <td><span class="st ${h.enabled?'ok':'r'}">${h.enabled?'启用':'停用'}</span></td>
          <td style="white-space:nowrap;">
            <button class="btn sm ghost" onclick="toggleToolHook(${h.id},${h.enabled?0:1})">${h.enabled?'停用':'启用'}</button>
            <button class="btn sm ghost" onclick="editToolHook(${h.id})">✏️</button>
            <button class="btn sm red" onclick="deleteToolHook(${h.id})">🗑</button>
          </td></tr>`;}).join('')
        : '<tr><td colspan="8" style="text-align:center;color:var(--mut);padding:20px;">暂无工具钩子，点击「＋ 新增钩子」配置工具调用前的强制校验</td></tr>') +
      `</tbody></table>`;
  }catch(e){ el.innerHTML = `<div style="color:var(--red);font-size:13.5px;">加载失败：${esc(e.message)}</div>`; }
}
function openToolHookForm(){
  _hookEdit = {mode:'create', id:null};
  showModal('hook');
  document.getElementById('hook-form-title').textContent = '新增工具钩子';
  document.getElementById('f-hook-name').value = '';
  document.getElementById('f-hook-pattern').value = '';
  document.getElementById('f-hook-action').value = 'block';
  document.getElementById('f-hook-condition').value = '';
  document.getElementById('f-hook-message').value = '';
  document.getElementById('f-hook-desc').value = '';
  document.getElementById('f-hook-enabled').value = '1';
}
function editToolHook(id){
  const h = (_hookCache||[]).find(x=>x.id===id);
  if(!h) return;
  _hookEdit = {mode:'edit', id};
  showModal('hook');
  document.getElementById('hook-form-title').textContent = '编辑工具钩子';
  document.getElementById('f-hook-name').value = h.name || '';
  document.getElementById('f-hook-pattern').value = h.tool_pattern || '';
  document.getElementById('f-hook-action').value = h.action || 'block';
  document.getElementById('f-hook-condition').value = h.condition_args || '';
  document.getElementById('f-hook-message').value = h.message || '';
  document.getElementById('f-hook-desc').value = h.description || '';
  document.getElementById('f-hook-enabled').value = h.enabled ? '1' : '0';
}
async function saveToolHook(){
  const name = document.getElementById('f-hook-name').value.trim();
  const pattern = document.getElementById('f-hook-pattern').value.trim();
  if(!name || !pattern){ toast('名称与匹配工具必填'); return; }
  const condition = document.getElementById('f-hook-condition').value.trim();
  if(condition){
    try{ JSON.parse(condition); }catch(e){ toast('参数条件必须是合法 JSON（如 {"key":"path","contains":".sysml"}）'); return; }
  }
  const body = {
    name, tool_pattern: pattern,
    action: document.getElementById('f-hook-action').value,
    condition_args: condition,
    message: document.getElementById('f-hook-message').value,
    description: document.getElementById('f-hook-desc').value,
    enabled: document.getElementById('f-hook-enabled').value === '1' ? 1 : 0,
  };
  try{
    if(_hookEdit.mode === 'edit'){
      await api(`/api/studio/tool-hooks/${_hookEdit.id}`, {method:'PUT', body:JSON.stringify(body)});
      toast('已更新');
    } else {
      await api('/api/studio/tool-hooks', {method:'POST', body:JSON.stringify(body)});
      toast('已新增');
    }
    closeModal();
    loadToolHooks();
  }catch(e){ toast('保存失败：' + e.message); }
}
async function toggleToolHook(id, enabled){
  await api(`/api/studio/tool-hooks/${id}/${enabled?'enable':'disable'}`, {method:'POST'});
  toast(enabled ? '已启用' : '已停用');
  loadToolHooks();
}
async function deleteToolHook(id){
  if(!(await confirmDialog('确认删除该工具钩子？删除后工具调用将不再受该校验约束。'))) return;
  await api(`/api/studio/tool-hooks/${id}`, {method:'DELETE'});
  toast('已删除');
  loadToolHooks();
}

async function loadAgents() {
  const all = await api('/api/studio/agents');
  _agentsCache = all || _agentsCache;  // V3：同步 @智能体弹窗缓存
  const cnt = document.getElementById('agent-tab-count');
  if(cnt) cnt.textContent = all.length;
  // 整体筛选：角色（主/子）+ 类型（内置/自定义）+ 状态（启用=active）
  const fsv = document.getElementById('agent-status-filter')?.value || '';
  const ftv = document.getElementById('agent-type-filter')?.value || '';
  const frv = document.getElementById('agent-role-filter')?.value || '';
  const items = all.filter(a => {
    if(fsv==='enabled' && a.status!=='active') return false;
    if(fsv==='disabled' && a.status==='active') return false;
    const builtin = a.builtin===1;
    if(ftv==='builtin' && !builtin) return false;
    if(ftv==='custom' && builtin) return false;
    if(frv==='main' && a.agent_role!=='main') return false;
    if(frv==='sub' && a.agent_role==='main') return false;
    return true;
  });
  const mains = items.filter(a=>a.agent_role==='main');
  const subs = items.filter(a=>a.agent_role!=='main');
  const sum = document.getElementById('agent-summary');
  if(sum) sum.textContent = `共 ${items.length} 个 · ${mains.length} 主 / ${subs.length} 子 · ${items.filter(a=>a.status==='active').length} 启用`;
  const mcnt = document.getElementById('agent-main-count');
  if(mcnt) mcnt.textContent = mains.length;
  const scnt = document.getElementById('agent-sub-count');
  if(scnt) scnt.textContent = subs.length;
  const mbox = document.getElementById('agent-main-cards');
  const sbox = document.getElementById('agent-sub-cards');
  if(mbox) mbox.innerHTML = mains.length ? mains.map(agentCard).join('') : '<div style="grid-column:1/-1;padding:24px;text-align:center;color:var(--mut);font-size:13.5px;">暂无主 Agent — 点击「＋ 新建 Agent」创建（角色选「主 Agent」）</div>';
  if(sbox) sbox.innerHTML = subs.length ? subs.map(agentCard).join('') : '<div style="grid-column:1/-1;padding:24px;text-align:center;color:var(--mut);font-size:13.5px;">暂无子 Agent — 点击「＋ 新建 Agent」创建（角色选「子 Agent」）</div>';
}
// 主/子分区共用的 Agent 卡片（无「试运行」入口）
function agentCard(a){
  return `<div class="panel"><div class="ph">${a.icon||'🤖'} ${a.display_name||a.name} ${a.agent_role==='main'?'<span class="st" style="background:#fff3e0;color:#e65100;">👑 主</span>':'<span class="st b">🧩 子</span>'} ${a.builtin?'<span class="st b">内置</span>':''} <span class="st ${a.status==='active'?'ok':'r'}">${a.status}</span></div>
    <div class="pb">
      <div style="font-size:12.5px;color:var(--mut);margin-bottom:6px;"><span class="st b" title="内部标识名（路由/日志关联键），编辑页「基础信息」可改">🔑 ${a.name}</span> ${a.provider_name?`<span class="st b">⚙ ${a.provider_name}</span>`:''}</div>
      <div style="font-size:13.5px;color:var(--mut);min-height:32px;">${a.description||'-'}</div>
      <div class="kv"><span>绑定工具</span><b>${a.tool_count||0} 个</b></div>
      ${a.agent_role==='main'?`<div class="kv"><span>团队规模</span><b>${a.team_count||0} 人</b></div>`:''}
      <div style="margin-top:6px;display:flex;gap:6px;flex-wrap:wrap;">
        <button class="btn sm ghost" onclick="editAgent(${a.id})">✏️</button>
        <button class="btn sm ghost" title="复制为副本" onclick="copyAgent(${a.id})">📑 复制</button>
        <button class="btn sm ${a.status==='active'?'ghost amb':'ok'}" onclick="toggleAgentStatus(${a.id},'${a.status}')">${a.status==='active'?'停用':'启用'}</button>
        ${a.builtin?'<span style="font-size:12px;color:var(--mut);align-self:center;">内置不可删</span>':`<button class="btn sm red" onclick="deleteAgent(${a.id})">删除</button>`}
      </div>
    </div></div>`;
}
async function loadProviderOptions(selectedId) {
  try {
    const ps = await api('/api/llm/providers');
    const sel = document.getElementById('f-provider');
    if(!sel) return;
    sel.innerHTML = '<option value="">（全局默认）</option>' +
      ps.map(p=>`<option value="${p.id}" ${p.id===selectedId?'selected':''}>${p.name} · ${p.model_name}</option>`).join('');
  } catch(e) {}
}
function editAgent(id) {
  agentEditId = id;
  showModal('agent');
  // ★ 2026-11-06（用户：「agent 编辑页面顶部显示『新建 agent』表达不准确」）：
  //   标题此前是**写死的**「新建 Agent」⇒ 编辑既有 Agent 时也显示"新建"，
  //   用户无法判断这次保存是新增还是覆盖。
  //   与 MCP/工具弹窗同口径（30-agents.js:320 / :1633 都用 `*-modal-title` 切换）。
  //   ⚠️ 必须在 showModal 之后取（showModal 会重建 innerHTML）。
  //   ⚠️ 用裸 `_agentsCache`，**不能写 `window._agentsCache`** —— 它是 `let` 声明
  //      （12-chatsend.js:9），不会挂到 window 上，写 window 版恒为 undefined（静默失效）。
  (function(){
    const t = document.getElementById('agent-modal-title');
    if(!t) return;
    const by = (typeof _agentsCache !== 'undefined' && _agentsCache || []).find(x => x && x.id === id);
    const nm = by ? (by.display_name || by.name) : '';
    t.textContent = nm ? ('编辑 Agent「' + nm + '」') : '编辑 Agent';
  })();
  loadProviderOptions();
  api('/api/studio/agents').then(items=>{
    const a = items.find(x=>x.id===id);
    if(!a) return;
    // ★ 2026-11-06：异步回填时再设一次标题 —— 上面那处依赖 `_agentsCache`，
    //   首次直接打开编辑（列表还没加载过）时缓存为空 ⇒ 只能显示通用「编辑 Agent」。
    //   这里拿到真实对象后补精确名称（缓存为空也能显示对）。
    (function(){
      const t = document.getElementById('agent-modal-title');
      if(t) t.textContent = '编辑 Agent「' + (a.display_name || a.name || ('#' + id)) + '」';
    })();
    document.getElementById('f-name').value = a.name;
    document.getElementById('f-disp').value = a.display_name||'';
    _agentNameTouched = true;   // 编辑既有 Agent：标识名是路由键，绝不随展示名自动改写（要改由用户显式改）
    document.getElementById('f-desc').value = a.description||'';
    document.getElementById('f-provider').value = a.model_provider_id || '';
    // 2026-10-16：HIL 等级回填（此前表单未曝光该字段，PUT 时被 Pydantic 默认值静默改成 L0）
    document.getElementById('f-hil').value = a.hil_level || 'L0';
    document.getElementById('f-sp').value = a.system_prompt||'';
    // 主/子 Agent 角色回填 + 团队成员（主 Agent 才加载）
    document.getElementById('f-role').value = a.agent_role==='main' ? 'main' : 'sub';
    onAgentRoleChange((a.team_members||[]).map(m=>m.id));
    // 能力绑定回填（skill / mcp / tool，逐个添加列表）
    loadAgentBindOptions((a.tools||[]).map(t=>`${t.tool_type}:${t.tool_name}`));
    loadBindEffectiveness(id);
  });
}
// ── 主/子 Agent 团队：角色切换 → 团队成员候选加载（子 Agent 无成员区）──
// 2026-09-29 二版（用户反馈"组件变形了，支持下拉多选即可，不用默认都扑出来"）：
//   一版的常铺复选面板有 Two 个问题：① 18 个候选全铺开把抽屉表单撑变形；
//   ② 根因级 bug —— title="${escA(description)}" 里 esc() **不转义引号**（属性上下文必须用 escA），
//      描述含 " 即撑破 HTML 结构。本版改为下拉多选：默认收起一行（头部显示已选摘要），
//      点开才出选项面板（240px 内滚动），描述不再进任何 HTML 属性。
let _agentTeamSet = new Set();
let _agentTeamCands = [];   // 缓存候选列表（异步加载；加载前回填的已选 id 先兜底显示）
async function onAgentRoleChange(selectedMemberIds){
  const role = document.getElementById('f-role').value;
  const row = document.getElementById('f-team-row');
  if(role !== 'main'){ if(row) row.style.display = 'none'; _agentTeamSet.clear(); teamDdClose(); renderTeamChecks(); return; }
  if(!row) return;
  row.style.display = '';
  _agentTeamSet = new Set(selectedMemberIds||[]);
  teamDdClose();
  renderTeamChecks();   // 先渲染：头部摘要立即反映已选状态（候选未到时用 id 兜底）
  try{
    const exclude = agentEditId || 0;
    const cands = await api('/api/studio/agents/sub-candidates?exclude=' + exclude);
    _agentTeamCands = cands||[];
    if(!_agentTeamCands.length){ const box = document.getElementById('f-team-list'); if(box) box.innerHTML = '<div style="padding:8px 10px;color:var(--mut);font-size:12.5px;">暂无可用子 Agent（请先创建子 Agent 角色）</div>'; renderTeamChecks(); return; }
    renderTeamChecks();   // 候选到位后重渲染（摘要换真名 + 面板补全选项）
  }catch(e){ const box = document.getElementById('f-team-list'); if(box) box.innerHTML = '<div style="padding:8px 10px;color:var(--red);font-size:12.5px;">候选加载失败</div>'; }
}
// 头部摘要：未选=占位灰字；已选=前 2 个名称 + 剩余计数（候选到位前用 成员#id 兜底）
function _teamSumRefresh(){
  const sum = document.getElementById('f-team-dd-sum');
  if(!sum) return;
  if(!_agentTeamSet.size){ sum.textContent = '选择子 Agent…'; sum.style.color = 'var(--mut)'; return; }
  const names = [..._agentTeamSet].map(id=>{
    const c = _agentTeamCands.find(x=>x.id===id);
    return c ? (c.display_name||c.name) : ('成员#'+id);
  });
  sum.textContent = names.length<=2 ? names.join('、') : `${names.slice(0,2).join('、')} 等 ${names.length} 个`;
  sum.style.color = 'var(--ink)';
}
function renderTeamChecks(){
  _teamSumRefresh();
  const box = document.getElementById('f-team-list'); if(!box) return;
  // ⚠️ 选项 label 位于 .form-row 内 → 全局 `.form-row input{width:100%}` 会把 checkbox 撑满整行、
  //    把文字推到最右（2026-09-29 用户实测截图）。内联 width:auto;flex:none 压制，文字 flex:1 靠左。
  const _cb = 'width:auto;flex:none;margin:0;accent-color:var(--blue-d,#3478f6);cursor:pointer;';
  const _tx = 'flex:1;text-align:left;min-width:0;';
  if(!_agentTeamCands.length){
    box.innerHTML = _agentTeamSet.size
      ? [..._agentTeamSet].map(id=>`<label style="display:flex;align-items:center;gap:8px;padding:5px 10px;cursor:pointer;"><input type="checkbox" style="${_cb}" checked onchange="bindTeamToggle(${id},this.checked)"><span style="${_tx}">成员#${id} <span style="color:var(--mut);font-size:12px;">（候选加载中…）</span></span></label>`).join('')
      : '<div style="padding:8px 10px;color:var(--mut);font-size:12.5px;">加载候选…</div>';
    return;
  }
  box.innerHTML = _agentTeamCands.map(c=>{
    const on = _agentTeamSet.has(c.id);
    return `<label style="display:flex;align-items:center;gap:8px;padding:5px 10px;cursor:pointer;" onmouseover="this.style.background='#f4f6fa'" onmouseout="this.style.background=''">`
      + `<input type="checkbox" style="${_cb}" ${on?'checked':''} onchange="bindTeamToggle(${c.id},this.checked)">`
      + `<span style="${_tx}">${c.icon||'🤖'} <b>${esc(c.display_name||c.name)}</b> <span style="color:var(--mut);font-size:12px;">（${esc(c.name)}）</span></span></label>`;
  }).join('') || '<div style="padding:8px 10px;color:var(--mut);font-size:12.5px;">暂无可用子 Agent</div>';
}
// 勾选只更新集合与头部摘要，不重渲面板（保留滚动位置与连点手感）
function bindTeamToggle(id, checked){
  if(checked) _agentTeamSet.add(id); else _agentTeamSet.delete(id);
  _teamSumRefresh();
}
function teamDdToggle(ev){
  if(ev) ev.stopPropagation();
  const box = document.getElementById('f-team-list'); if(!box) return;
  box.style.display = box.style.display==='none' ? '' : 'none';
}
function teamDdClose(){
  const box = document.getElementById('f-team-list');
  if(box) box.style.display = 'none';
}
// 点外部收起（本模块为全局 script，顶层只挂一次）
document.addEventListener('click', (ev)=>{
  const dd = document.getElementById('f-team-dd');
  if(dd && !dd.contains(ev.target)) teamDdClose();
  // 能力绑定四个面板同样支持点外部收起（不选这个 if 分支会漏掉：它们各自独立容器）
  _BIND_KINDS.forEach(k=>{
    const b = document.getElementById('f-bind-'+k+'-dd');
    if(b && !b.contains(ev.target)) bindDdClose(k);
  });
});
function collectAgentTeam(){
  const role = document.getElementById('f-role').value;
  if(role !== 'main') return [];
  return [..._agentTeamSet];
}
async function syncAgentTeam(aid){
  const role = document.getElementById('f-role').value;
  if(role !== 'main') return;   // 子 Agent 不设置团队
  try{
    const r = await api(`/api/studio/agents/${aid}/team`, {method:'PUT', body:JSON.stringify({sub_agent_ids: collectAgentTeam()})});
    if(r && r.error) toast('⚠ 团队同步失败：' + r.error);
  }catch(e){ if(e && e.message) toast('⚠ 团队同步失败：' + e.message); }
}
// ── Agent 能力绑定（skill / MCP / tool）──
// 2026-09-30 用户反馈 3：**交互对齐「主 Agent 关联子 Agent」** —— 同款下拉多选面板。
//   原形态是「下拉单选 + ＋添加按钮 + chips 标签」：① 与团队区两种交互来回切；
//   ② 改一次要点两下（选 + 点添加）；③ 已选项只能挤成 chips 平铺，多选时越铺越长。
//   本版：头部一行显示已选摘要，点开面板勾选即生效，**不再有添加按钮与 chips**。
// ⚠️ 两个已知坑（照抄团队区踩过的处理）：
//   ① 选项 label 在 .form-row 内 → 全局 `.form-row input{width:100%}` 会把 checkbox 撑满整行
//      并把文字推到最右，必须内联 width:auto;flex:none 压制（见 _CB 常量）。
//   ② 候选 value（技能名/MCP 名/插件 id）可能含引号 → **不能直接写进 onclick 的属性里**，
//      走 data-v + escA()，回调里用 this.dataset.v 取（不要用 esc()，它不转义引号）。
// 2026-09-30（用户第 10 轮）：移除 'plugin' —— Agent 绑定能力收敛为 技能/MCP/工具 三类。
// 原「绑定插件 Plugins」面板已整体删除（前端字段 + 后端 plugin→skill/mcp 展开逻辑）。
// 原因：plugin 概念三重含义（插件本身/skill/mcp）导致面板候选混入 48 条无效项（详见 git 历史），
// 且 skill 型插件本来就走 `_global_skill_pool` 全局池、绑定纯属冗余。MCP 统一走「绑定 MCP 服务器」。
const _BIND_KINDS = ['skill','mcp','tool'];
const _BIND_LABEL = {skill:'技能', mcp:'MCP', tool:'工具'};
let _agentBindSets = {skill:new Set(), mcp:new Set(), tool:new Set()};
// ★ 2026-11-06（事故：Agent#735 智源对接agent 的 MCP + 技能在 16:35:04 被**一次保存**清空）：
//   `syncAgentBindings` 的语义是「按当前渲染状态做 diff」，旧绑定里没出现在当前集合中的
//   一律 DELETE。于是只要出现「弹窗已打开、绑定列表还没完整渲染/回填」就点保存，
//   就会把**用户根本没碰过**的绑定全部删掉（库里留下 agent_tool_unbind 审计，
//   而用户以为"我只是打开看了一眼"）。
//   ⇒ 只有用户在本轮**真的勾选/取消勾选过**（dirty）才允许执行删除；
//     没动过就只做新增、绝不删除。这样"打开→保存"变成幂等操作。
let _agentBindDirty = false;
let _agentBindCands = {skill:[], mcp:[], tool:[]};   // 缓存候选（异步加载；未到时用已选值兜底）
const _CB = 'width:auto;flex:none;margin:0;accent-color:var(--blue-d,#3478f6);cursor:pointer;';
const _TX = 'flex:1;text-align:left;min-width:0;';

// ══ 绑定生效状态（2026-10-30）══════════════════════════════════════
// 为什么必须加：编辑页只显示"已绑定 N"，用户无法知道其中几条运行时真的会生效。
// 实测真库 178 条绑定里 45 条挂在已停用的 Agent 上、11 条目标已停用、17 条
// "停用了但仍会被注入" —— 只给 N 不给 M，等于让用户以为全都生效。
// 判据在后端 `services/capability_graph.py`（单一真源），此处只做呈现。
function _bindEffBox(kind){
  let box = document.getElementById('f-bind-'+kind+'-eff');
  if(box) return box;
  // ⚠️ 容器 id 是 `f-bind-<kind>-dd`（01-core.js bindDropdown 的骨架），不是 `f-bind-<kind>`：
  //   第一版写成后者 ⇒ 取不到节点 ⇒ 提示条从不出现，而"没有报错"。
  //   这类错只能靠**真浏览器量 DOM**发现（API 层一切正常）。
  const dd = document.getElementById('f-bind-'+kind+'-dd');
  if(!dd || !dd.parentNode) return null;
  box = document.createElement('div');
  box.id = 'f-bind-'+kind+'-eff';
  box.style.cssText = 'margin-top:5px;font-size:12.5px;line-height:1.55;color:var(--mut);';
  dd.parentNode.insertBefore(box, dd.nextSibling);
  return box;
}
async function loadBindEffectiveness(aid){
  if(!aid) return;
  let got = null;
  try { got = await api('/api/studio/agents/'+aid+'/bindings'); } catch(e) { got = null; }
  (['skill','mcp','tool']).forEach(function(kind){
    const box = _bindEffBox(kind);
    if(!box) return;
    if(!got || !got.summary){ box.innerHTML = ''; return; }
    const k = (got.summary.by_kind||{})[kind] || {total:0, effective:0};
    if(!k.total){ box.innerHTML = ''; return; }
    const bad = (got.bindings||[]).filter(function(b){ return b.kind===kind && !b.effective; });
    let html = '已选 <b>'+k.total+'</b> · 生效 <b style="color:'+(k.effective===k.total?'#2e7d32':'#c9821a')+'">'+k.effective+'</b>';
    // 「有效但状态不干净」必须单列：bypass=停用了仍会被注入、draft=注入的是草稿。
    // 混进"生效"里，用户会以为停用成功（实测 17 条 bypass）。
    const dirty = (got.bindings||[]).filter(function(b){ return b.kind===kind && b.effective && b.state!=='effective'; });
    if(dirty.length){
      html += ' · <span style="color:#c9821a;" title="'+escA(dirty.map(function(b){ return b.name+'：'+(b.state_label||b.state); }).join('；'))+'">待治理 '+dirty.length+'</span>';
    }
    if(bad.length){
      html += ' · <span style="color:#c92a2a;">失效 '+bad.length+'</span>';
      html += '<div style="margin-top:2px;">' + bad.slice(0,4).map(function(b){
        return '<div title="'+escA(b.hint||b.reason||'')+'" style="color:#c92a2a;">· '+esc(b.name)+'：'+esc(b.state_label||b.state)+'</div>';
      }).join('') + (bad.length>4?'<div style="color:#c92a2a;">· 其余 '+(bad.length-4)+' 条…</div>':'') + '</div>';
    }
    box.innerHTML = html;
  });
}

// ══ 2026-11-20：勾选绑定时**即时预检**（用户第2点要求「关系判断在操作时就提示」）══
// 判据走后端 /api/studio/bindings/judge（services/capability_graph 单一真源），
// 前端不重算。勾选 → 防抖批量预检 → 在绑定下拉的 eff 条里当场显示"会不会生效 + 就地处理"。
let _bindJudge = {skill:{}, mcp:{}, tool:{}};   // kind -> name -> judge结果
let _bindJudgeSeq = 0;                          // 防抖序号：只应用最后一次结果
function _bindJudgeBox(kind){
  let box = document.getElementById('f-bind-'+kind+'-judge');
  if(box) return box;
  const dd = document.getElementById('f-bind-'+kind+'-dd');
  if(!dd || !dd.parentNode) return null;
  box = document.createElement('div');
  box.id = 'f-bind-'+kind+'-judge';
  box.style.cssText = 'margin-top:4px;';
  // 紧贴 eff 条之后；没有 eff 条就放 dd 之后
  const eff = document.getElementById('f-bind-'+kind+'-eff');
  (eff && eff.parentNode ? eff : dd).parentNode.insertBefore(box,
    (eff && eff.nextSibling) || dd.nextSibling);
  return box;
}
function _renderBindJudge(kind){
  const box = _bindJudgeBox(kind);
  if(!box) return;
  const set = _agentBindSets[kind] || new Set();
  const problems = [...set].map(n=>_bindJudge[kind][n]).filter(j=>j && (!j.effective || j.state!=='effective'));
  if(!problems.length){ box.innerHTML=''; return; }
  let html = '<div style="border:1px solid #e0b96a;background:rgba(201,130,26,.07);border-radius:6px;padding:6px 9px;font-size:12px;line-height:1.6;">'
    + '<div style="color:#a8760f;font-weight:600;margin-bottom:3px;">⚠ 已勾选 '+problems.length+' 项需关注（绑上去也不一定生效）</div>';
  problems.forEach(function(j){
    const col = j.effective ? '#c9821a' : '#c92a2a';
    html += '<div style="margin-top:3px;">· <b style="color:'+col+';">'+esc(j.name)+'</b> '
      + '<span class="capbadge '+(j.effective?'off':'off')+'" style="margin-left:4px;">'+esc(j.state_label||j.state)+'</span>'
      + '<div style="color:var(--mut);margin-left:10px;">'+esc(j.reason)+'</div>'
      + '<div style="color:var(--mut);margin-left:10px;">处理：'+esc(j.hint)+'</div>';
    // 就地处理动作（启用目标 / 测试 MCP）—— 点一下直接执行，不用来回切页面
    const acts = (j.actions||[]).filter(function(a){ return a.id==='enable_target' || a.id==='test_mcp'; });
    if(acts.length){
      html += '<div style="margin:3px 0 2px 10px;display:flex;gap:6px;flex-wrap:wrap;">'
        + acts.map(function(a,ai){
            return '<button class="btn sm ghost" style="font-size:11.5px;padding:1px 8px;"'
              + ' onclick="bindJudgeAct(\''+kind+'\',\''+escA(j.name)+'\','+ai+')">'+escQ(a.label)+'</button>';
          }).join('') + '</div>';
    }
    html += '</div>';
  });
  html += '</div>';
  box.innerHTML = html;
}
async function bindJudgeAct(kind, name, ai){
  const j = _bindJudge[kind][name];
  const a = j && (j.actions||[]).filter(function(v){ return v.id==='enable_target'||v.id==='test_mcp'; })[ai];
  if(!a) return;
  if(a.confirm && !(await confirmDialog(a.confirm,{title:'就地处理'}))) return;
  try{
    const r = await api(a.api,{method:a.method});
    if(r && r.error){ toast('处理失败：'+r.error); return; }
    toast('✓ '+a.label+' 已执行');
    // 重新预检这一条（状态可能已变）
    await runBindJudge([[kind,name]]);
  }catch(e){ toast('处理失败：'+String(e&&e.message||e)); }
}
async function runBindJudge(pairs){
  if(!pairs || !pairs.length) return;
  const seq = ++_bindJudgeSeq;
  let res = null;
  try{
    res = await api('/api/studio/bindings/judge',{method:'POST',body:JSON.stringify({
      items: pairs.map(function(p){ return {kind:p[0], name:p[1]}; })
    })});
  }catch(e){ return; }
  if(seq!==_bindJudgeSeq || !res || !res.results) return;   // 过期结果丢弃
  res.results.forEach(function(j){
    if(!_bindJudge[j.kind]) _bindJudge[j.kind]={};
    _bindJudge[j.kind][j.name]=j;
  });
  const byKind={};
  pairs.forEach(function(p){ (byKind[p[0]]=byKind[p[0]]||[]).push(p[1]); });
  Object.keys(byKind).forEach(function(k){ _renderBindJudge(k); });
}

// ══ 停用/删除前的影响面提示 ══════════════════════════════════════════
// 反向关系：这个能力被哪些 Agent 绑着。以前停用是"静默生效"——用户不知道
// 一按下去有几个 Agent 会当场失去该能力（实测 `变更影响分析` 绑了 4 个 Agent）。
async function _impactNames(kind, name){
  if(!name) return [];
  let u = null;
  try { u = await api('/api/studio/bindings/usage?kind='+kind+'&name='+encodeURIComponent(name)); } catch(e) { return []; }
  return (u && u.active_agents) || [];
}
async function _confirmImpact(kind, name, verb){
  const act = await _impactNames(kind, name);
  if(!act.length) return true;
  const head = act.slice(0,6).map(function(a){ return a.name; }).join('、') + (act.length>6?' 等':'');
  return await confirmDialog(verb+'「'+name+'」？\n\n当前有 '+act.length+' 个 Agent 依赖它生效：\n'+head+'\n\n'+verb+'后这些 Agent 会立即失去该能力（绑定关系保留，状态变为「不生效」）。');
}

async function loadAgentBindOptions(selected){
  const sel = new Set(selected||[]);
  _agentBindSets = {skill:new Set(), mcp:new Set(), tool:new Set()};
  _agentBindDirty = false;   // ★ 每次打开弹窗/回填都从"未改动"起算（见 _agentBindDirty 注释）
  [...sel].forEach(k=>{
    const [t, n] = k.split(/:(.*)/s);
    if(n && t in _agentBindSets) _agentBindSets[t].add(n);
  });
  _BIND_KINDS.forEach(bindDdClose);
  _BIND_KINDS.forEach(renderBindChecks);   // 先渲染：摘要立即反映已选（候选未到时按原值显示）
  try {
    // 2026-09-30：不再拉取 /api/plugins（「绑定插件」面板已移除）
    const [skills, mcps, tools] = await Promise.all([
      api('/api/studio/skills'), api('/api/studio/mcp-servers'), api('/api/studio/agent-tools'),
    ]);
    _agentBindCands.skill = (skills||[]).filter(s=>s.enabled!==0).map(s=>({value:s.name, disp:s.name, note:'', on:1}));
    // ★ B5-3：MCP 候选不再「不满足条件就悄悄消失」。
    //   修复前：`filter(m => m.status==='online' && m.enabled!==0)`
    //   ⇒ 新增的 MCP 只要还没测通（status=offline）或被停用（enabled=0），
    //     就**从下拉里彻底消失**，用户完全看不出"我配的 MCP 去哪了"。
    //   实测：`dev_ai_mcp`（status=online / enabled=0）⇒ 下拉里一个 MCP 都没有，
    //     界面上只剩内置那一条，像是"新增根本没生效"。
    //   现在：**全部列出**，用 note 标明状态（离线/已停用），并把原因挂在 title 上。
    //   ⚠️ 仍允许勾选离线项 —— 绑定的是"这个 MCP 服务器"，
    //     不是"此刻它通不通"（测试连通是 `/test` 的职责，不是绑定的门槛）。
    // ★ 2026-10-23（米爸截图报障）：折叠摘要此前"优先用 title"，而插件事代
    //   title=中文名的假设对 MCP 不成立 —— 本行把 title 拼成
    //   endpoint+状态+**完整 last_error**（含 Mozilla 文档链接的
    //   HTTPStatusError 长串）⇒ 编辑页"绑定 MCP 服务器"折叠摘要直接显示
    //   一长串 URL + 报错，名称反而看不见。修法：
    //   · disp = 名称（+短状态）—— 摘要与行内显示一律用它；
    //   · title 只做 hover 提示，last_error 截断 120 字符（全文去作业日志/
    //     运行监控看，不属于选择器的可见信息）。
    _agentBindCands.mcp = (mcps||[]).map(m=>{
      const dis = (m.enabled===0 || String(m.enabled)==='0');
      const off = m.status !== 'online';
      const err = m.last_error ? String(m.last_error) : '';
      // ★ 2026-11-06（用户：「agent 绑定 zhiyuan_dev_mcp 字段显示 mcp 下线，
      //   你不是验证了是可用的嘛」）：**只写「（离线）」等于把排查甩给用户**。
      //   实测那次是 Bearer 过期（401 invalid_token）—— 界面必须说出这个原因，
      //   否则用户只能怀疑"是不是平台在乱报"。
      //   口径：短因（鉴权 401 / 403 / 502 / 超时）→ 直接标在名称后面；
      //        其它错误 → 只挂 title（避免把 URL + Mozilla 文档链接塞进折叠摘要）。
      let _short = '';
      if (off && !dis) {
        if(/401/.test(err)) _short = '鉴权失败 401：凭据已失效，需重新签发';
        else if(/403/.test(err)) _short = '拒绝访问 403';
        else if(/502|Bad Gateway/i.test(err)) _short = '网关错误 502';
        else if(/timeout|timed out/i.test(err)) _short = '连接超时';
        else _short = '上次探测失败';
      }
      const note = dis ? '已停用（不参与发现）'
                : off ? ('离线：' + _short) : '';
      return {value:m.name,
              disp:m.name + (dis ? '（已停用）' : off ? ('（离线：' + _short + '）') : ''),
              note,
              title:[m.name, m.endpoint, note,
                     err ? ('上次错误：' + err.slice(0, 120) + (err.length > 120 ? '…' : '')) : ''
                    ].filter(Boolean).join(' · '),
              on:m.status};
    });
    // ⚠️「工具」候选口径（2026-09-30 更正 —— 上一版在这里过度收紧了，必须写清为什么）：
    //   上一版按运行时那条 SQL（tools.py:76，WHERE ... t.status='active' AND t.source!='builtin'）
    //   把 source==='builtin' 全排掉，判词是「内置绑定到不了运行时」。这个结论**是错的**，实测推翻：
    //     · design Agent 确实拿到了 source='builtin' 的 entity_create；
    //     · system_mgmt 只绑了 6 个 sys_query_*，运行时却能消费 15 个工具 —— 说明绑定不是唯一来源。
    //   运行时实际有两条独立注入路径：
    //     ① 内置工具经 registry 的 agent_def.tools 注入（pipeline_parts/tools.py:66-69）→ **绑内置有效**；
    //     ② 非内置工具经 tools.py:76 那条 SQL 注入（要求 status='active'）。
    //   而本接口的源 ToolRegistry._load_from_db 首行就是 SELECT * FROM tools WHERE status='active'，
    //   即**返回给前端的每一条都已经满足 status='active'**，前端不必也不能再按 source 二次过滤 ——
    //   过滤的唯一结果是：用户误删了某条内置绑定（如 system_mgmt 的 sys_query_*）就再也补不回来。
    _agentBindCands.tool = (tools||[]).filter(t=>t.type==='tool')
                                      .map(t=>({value:t.name, disp:t.name + (t.source==='builtin'?'（内置）':''), note:(t.source==='builtin'?'内置':''), on:1}));
    // 2026-09-30（用户第 10 轮）：此处原有 `_agentBindCands.plugin` 候选构建（第 9 轮曾收窄为
    //   type∈{skill,mcp} && (installed||平台内置)，命中 5 条）。现随「绑定插件」面板整体移除而删除。
    //   `/api/plugins` 的拉取也已从上面的 Promise.all 去掉 —— 该面板不再有任何数据源依赖。
    _BIND_KINDS.forEach(renderBindChecks);
  } catch(e) {
    _BIND_KINDS.forEach(k=>{
      const box = document.getElementById('f-bind-'+k+'-list');
      if(box) box.innerHTML = '<div style="padding:8px 10px;color:var(--red);font-size:12.5px;">候选加载失败</div>';
    });
  }
  // 2026-11-20：打开编辑时，对**已回填的勾选**也即时预检一次（不只是新勾的）
  _bindJudge = {skill:{}, mcp:{}, tool:{}};
  const allPairs = [];
  _BIND_KINDS.forEach(function(k){
    (_agentBindSets[k]||[]).forEach(function(n){ allPairs.push([k,n]); });
    _renderBindJudge(k);
  });
  if(allPairs.length) runBindJudge(allPairs);
}
// 头部摘要：未选=占位灰字；已选=前 2 个 + 剩余计数（与团队面板口径完全一致）
function _bindSumRefresh(kind){
  const sum = document.getElementById('f-bind-'+kind+'-dd-sum');
  if(!sum) return;
  const set = _agentBindSets[kind] || new Set();
  if(!set.size){ sum.textContent = '选择' + (_BIND_LABEL[kind]||'') + '…'; sum.style.color = 'var(--mut)'; return; }
  const names = [...set].map(v=>{
    const c = (_agentBindCands[kind]||[]).find(x=>x.value===v);
    // 2026-10-23：摘要一律用 disp（名称优先）。此前"优先用 title"是插件事代
    // 的假设（title=中文名），MCP 候选的 title 是 endpoint+错误串 ⇒ 折叠摘要
    // 显示一长串 URL + HTTPStatusError（米爸截图报障）。title 现在只做 hover。
    return (c && c.disp) || v;
  });
  sum.textContent = names.length<=2 ? names.join('、') : `${names.slice(0,2).join('、')} 等 ${names.length} 个`;
  sum.style.color = 'var(--ink)';
}
function renderBindChecks(kind){
  _bindSumRefresh(kind);
  const box = document.getElementById('f-bind-'+kind+'-list');
  if(!box) return;
  const set = _agentBindSets[kind] || new Set();
  const cands = _agentBindCands[kind] || [];
  if(!cands.length){
    // 候选还没到：把已选项先列出来（防止编辑回填的内容"看起来丢了"）
    box.innerHTML = set.size
      ? [...set].map(v=>`<label style="display:flex;align-items:center;gap:8px;padding:5px 10px;cursor:pointer;"><input type="checkbox" style="${_CB}" checked data-v="${escA(v)}" onchange="bindToggle('${kind}',this.dataset.v,this.checked)"><span style="${_TX}">${esc(v)} <span style="color:var(--mut);font-size:12px;">（候选加载中…）</span></span></label>`).join('')
      : '<div style="padding:8px 10px;color:var(--mut);font-size:12.5px;">加载候选…</div>';
    return;
  }
  // 已选但不在候选里的（停用 / 口径不符/被删）：必须照样列出来，
  // 否则用户既看不见也取消不掉，save 时还会被 syncAgentBindings 原样保留成死绑定。
  const _shown = new Set(cands.map(c=>c.value));
  const _orphans = [...set].filter(v=>!_shown.has(v));
  const _rowsHtml = cands.map(c=>{
    const on = set.has(c.value);
    // 候选 id 可能很长（插件 id 尤甚）：id 段允许省略号截断，note/中文名放到 title 里 hover 可见，
    // 否则长 id + 长 note 会把整行挤成两行（实测 zhiyuan-platform-mgmt 那行折行）。
    const _ttl = [c.value, c.title, c.note].filter(Boolean).join(' · ');
    return `<label style="display:flex;align-items:center;gap:8px;padding:5px 10px;cursor:pointer;" title="${escA(_ttl)}" onmouseover="this.style.background='#f4f6fa'" onmouseout="this.style.background=''">`
      + `<input type="checkbox" style="${_CB}" ${on?'checked':''} data-v="${escA(c.value)}" onchange="bindToggle('${kind}',this.dataset.v,this.checked)">`
      + `<span style="${_TX}"><b style="display:block;overflow:hidden;text-overflow:ellipsis;white-space:nowrap;">${esc(c.value)}</b>${c.note?`<span style="color:var(--mut);font-size:12px;">${esc(c.note)}</span>`:''}</span></label>`;
  }).join('');
  const _orphanHtml = _orphans.map(v=>
      `<label style="display:flex;align-items:center;gap:8px;padding:5px 10px;cursor:pointer;opacity:.72;" onmouseover="this.style.background='#f4f6fa'" onmouseout="this.style.background=''">`
    + `<input type="checkbox" style="${_CB}" checked data-v="${escA(v)}" onchange="bindToggle('${kind}',this.dataset.v,this.checked)">`
    + `<span style="${_TX}">${esc(v)} <span style="color:#c9821a;font-size:12px;" title="已绑定但不在当前候选内（工具被停用，或内置工具只能由 registry 声明），运行时不会被消费">（失效绑定 · 点击取消）</span></span></label>`
  ).join('');
  box.innerHTML = (_rowsHtml + _orphanHtml)
    || `<div style="padding:8px 10px;color:var(--mut);font-size:12.5px;">暂无可用${_BIND_LABEL[kind]||''}</div>`;
}
// 勾选只更新集合与摘要，不重渲面板（保留滚动位置与连点手感）—— 与 bindTeamToggle 同策略
function bindToggle(kind, value, checked){
  if(!(kind in _agentBindSets) || value==null) return;
  if(checked) _agentBindSets[kind].add(value); else _agentBindSets[kind].delete(value);
  // ★ 2026-11-06：记「用户这次真的动过绑定」。
  //   只有动过才允许 syncAgentBindings 做**删除**（见那里的护栏）。
  _agentBindDirty = true;
  _bindSumRefresh(kind);
  // 2026-11-20：勾选即时预检（操作时就提示，不让用户事后才发现死绑定）
  if(checked){
    clearTimeout(_bindJudge._t);
    (_bindJudge._pending=_bindJudge._pending||[]).push([kind,value]);
    const pending = _bindJudge._pending;
    _bindJudge._t = setTimeout(function(){ _bindJudge._pending=[]; runBindJudge(pending); }, 180);
  } else {
    if(_bindJudge[kind]) { delete _bindJudge[kind][value]; _renderBindJudge(kind); }
  }
}
function bindDdToggle(kind, ev){
  if(ev) ev.stopPropagation();
  const box = document.getElementById('f-bind-'+kind+'-list');
  if(!box) return;
  const opening = box.style.display === 'none';
  _BIND_KINDS.forEach(k=>{ if(k!==kind) bindDdClose(k); });   // 手风琴：一次只开一个
  box.style.display = opening ? '' : 'none';
}
function bindDdClose(kind){
  const box = document.getElementById('f-bind-'+kind+'-list');
  if(box) box.style.display = 'none';
}
function bindDdCloseAll(){ _BIND_KINDS.forEach(bindDdClose); }
function collectAgentBindings(){
  return {
    skills: [..._agentBindSets.skill],
    mcps: [..._agentBindSets.mcp],
    tools: [..._agentBindSets.tool],
  };
}
async function syncAgentBindings(aid){
  try {
    const a = await api(`/api/studio/agents/${aid}`);
    const old = (a.tools||[]).map(t=>`${t.tool_type}:${t.tool_name}`);
    const oldSet = new Set(old);
    const b = collectAgentBindings();
    const want = [...b.skills.map(n=>'skill:'+n), ...b.mcps.map(n=>'mcp:'+n), ...b.tools.map(n=>'tool:'+n)];
    const wantSet = new Set(want);
    // 新增：不在旧绑定中 → POST
    for(const key of want) if(!oldSet.has(key)) {
      const [t, n] = key.split(/:(.*)/s);
      await api(`/api/studio/agents/${aid}/tools`, {method:'POST', body:JSON.stringify({tool_type:t, tool_name:n})});
    }
    // 移除：旧绑定中但不在新选择 → DELETE（需先查 id）
    // ★ 2026-11-06：**只有用户这轮真动过绑定才允许删**（见 _agentBindDirty 注释）。
    //   事故：Agent#735 的 mcp+技能 在 16:35:04 被一次"打开就保存"清空，
    //   而它正是会话 990480 的主 Agent ⇒ 之后无论意图多准都没有工具可用。
    if(!_agentBindDirty){
      return;   // 没动过 ⇒ 只保留上面的"新增"，一条也不删（幂等保存）
    }
    if([...oldSet].some(k=>!wantSet.has(k))) {
      const stale = (a.tools||[]).filter(t=>!wantSet.has(`${t.tool_type}:${t.tool_name}`));
      for(const t of stale) await api(`/api/studio/agents/${aid}/tools/${t.id}`, {method:'DELETE'});
    }
  } catch(e) { /* 绑定同步失败不阻断主保存（toast 提示） */ if(e && e.message) toast('⚠ 能力绑定同步失败：'+e.message); }
}
function openAgentForm(){
  showModal('agent');
  // ★ 2026-11-06：新建态标题（编辑态会被 editAgent 覆盖成「编辑 Agent「xxx」」）
  (function(){
    const t = document.getElementById('agent-modal-title');
    if(t) t.textContent = '新建 Agent';
  })();
  _agentNameTouched = false;            // 新建时标识名尚未被手动改过 → 跟随展示名自动建议
  document.getElementById('f-name').value = '';
  document.getElementById('f-disp').value = '';
  document.getElementById('f-desc').value = '';
  document.getElementById('f-sp').value = '';
  document.getElementById('f-role').value = 'sub';      // 新建默认子 Agent
  document.getElementById('f-hil').value = 'L0';        // 新建默认 L0（纯问答直出）
  const row = document.getElementById('f-team-row');
  if(row) row.style.display = 'none';
  _agentTeamSet.clear(); _agentTeamCands = []; teamDdClose(); renderTeamChecks();
  _agentBindCands = {skill:[], mcp:[], tool:[]};   // 候选清空，避免串到上一次打开的结果
  bindDdCloseAll();
  loadProviderOptions();
  loadAgentBindOptions([]);
  (['skill','mcp','tool']).forEach(function(k){ const b=_bindEffBox(k); if(b) b.innerHTML=''; });
}
// ── 名称口径统一（2026-09-30 用户反馈 2）：标识名可编辑 ──
// 此前 `#f-name` 是 hidden input，`saveAgent` 里写死 `name = f-name || disp` →
// 编辑保存时 name **永不更新**（只能等于建时那一次的展示名），卡片却把这个 name 当 badge 展示，
// 于是"卡片看到的"和"编辑页设置的"永远对不上。现在两步：① 开放编辑 ② 改名级联同步历史引用。
let _agentNameTouched = false;   // 用户手动改过标识名后，就不再随展示名自动建议（避免覆盖用户输入）
function suggestAgentName(disp){
  // 纯 ASCII → 转小写蛇形（与库内 requirement_analysis / report_generation 一致）；
  // 含中文 → 原样保留（库内既有中文标识名，如「需求视图生成」，强行 slugging 反而失配）。
  const d = (disp||'').trim();
  if(!d) return '';
  if(/^[\x20-\x7e]+$/.test(d)) return d.toLowerCase().replace(/[^a-z0-9]+/g,'_').replace(/^_+|_+$/g,'');
  return d;
}
function onAgentDispInput(){
  const ne = document.getElementById('f-name');
  if(ne && !_agentNameTouched) ne.value = suggestAgentName(document.getElementById('f-disp').value);
}
function onAgentNameInput(){ _agentNameTouched = true; }
async function saveAgent() {
  const disp = document.getElementById('f-disp').value.trim();
  if(!disp) { toast('展示名称必填'); return; }
  const nameEl = document.getElementById('f-name');
  const name = (nameEl.value||'').trim() || suggestAgentName(disp);   // 未填则按展示名自动派生
  if(!name) { toast('标识名不能为空'); return; }
  const provVal = document.getElementById('f-provider').value;
  const role = document.getElementById('f-role').value === 'main' ? 'main' : 'sub';
  const body = {
    name,
    display_name: disp,
    description: document.getElementById('f-desc').value,
    model_provider_id: provVal ? parseInt(provVal) : null,
    hil_level: document.getElementById('f-hil').value || 'L0',   // 2026-10-16：显式携带，防保存时被默认值静默改写
    intent_keywords: [],
    system_prompt: document.getElementById('f-sp').value,
    kb_required: false,
    kb_scope: {},
    agent_role: role,
  };
  let aid = null, res = null;
  if(agentEditId) { res = await api(`/api/studio/agents/${agentEditId}`, {method:'PUT', body:JSON.stringify(body)}); aid = agentEditId; }
  else { res = await api('/api/studio/agents', {method:'POST', body:JSON.stringify(body)}); aid = res && res.id; }
  // ⚠️ `api()` 不抛异常：错误走返回体（业务错误={error}，HTTPException={detail}→已在 api() 归一为 error）。
  //    这里必须判 res.error，不能 try/catch —— 否则重名改名会被当成"保存成功"。
  if(!res || res.error){ toast('⚠ ' + ((res && res.error) || '保存失败')); return; }
  if(!aid){ toast('⚠ 保存未返回 Agent id'); return; }
  // 改名结果反馈：级联同步了多少历史引用 + 哪些地方同步不到（代码硬引用）
  const syncedN = (res && res.synced_total) || 0;
  toast((agentEditId ? '已更新' : '已创建') + (syncedN ? ` · 已同步历史引用 ${syncedN} 行` : ''));
  if(res && res.warnings && res.warnings.length){
    // 提示要够显眼：改名最大的坑恰恰是"看起来改成功了，其实代码里的硬引用还指旧名"
    setTimeout(()=>alert('⚠ 改名影像提示（以下部分无法自动同步，请人工复核）：\n\n· ' + res.warnings.join('\n\n· ')), 260);
  }
  await syncAgentBindings(aid);
  await syncAgentTeam(aid);   // 主 Agent 保存团队成员（子 Agent 跳过）
  closeModal(); agentEditId = null; loadAgents();
}
async function deleteAgent(id) {
  if(!(await confirmDialog('确认删除该 Agent？其工具绑定将级联清理。'))) return;
  await api(`/api/studio/agents/${id}`, {method:'DELETE'});
  toast('已删除'); loadAgents();
}
// ── Task 14：P2 意图路由规则配置（/api/studio/intent-rules CRUD）──
async function loadIntentRules() {
  const el = document.getElementById('intent-rules-table');
  const cnt = document.getElementById('rule-tab-count');
  const sum = document.getElementById('rule-summary');
  if(!el) return;
  try {
    const items = await api('/api/studio/intent-rules');
    if(cnt) cnt.textContent = items.length;
    if(sum) sum.textContent = `共 ${items.length} 条 · ${items.filter(r=>r.enabled).length} 启用`;
    if(!items.length){ el.innerHTML = '<div style="padding:12px;color:var(--mut);font-size:13.5px;">暂无意图规则，点击「＋ 新增规则」创建（trigger 匹配用户输入 → 按 weight 路由到 intent）</div>'; return; }
    el.innerHTML = `<table class="t"><tr><th>ID</th><th>触发词 trigger</th><th>定向意图 intent</th><th>权重</th><th>状态</th><th>操作</th></tr>` +
      items.map(r=>`<tr>
        <td>#${r.id}</td>
        <td><b>${esc(r.trigger)}</b></td>
        <td><span class="st b">${esc(r.intent)}</span></td>
        <td>${r.weight}</td>
        <td><span class="st ${r.enabled?'ok':''}" style="${r.enabled?'':'color:var(--mut);'}">${r.enabled?'启用':'停用'}</span></td>
        <td style="white-space:nowrap;">
          <button class="btn sm ghost" onclick="toggleIntentRule(${r.id},${r.enabled?1:0})">${r.enabled?'⏸ 停用':'▶ 启用'}</button>
          <button class="btn sm ghost" onclick="editIntentRule(${r.id})">✏️</button>
          <button class="btn sm red" onclick="deleteIntentRule(${r.id})">删除</button>
        </td></tr>`).join('') + '</table>';
  } catch(e){ el.innerHTML = `<div style="color:var(--red);font-size:13.5px;">加载失败：${esc(e.message)}</div>`; }
}
async function editIntentRule(id) {
  let cur = null;
  if(id !== null && id !== undefined){
    try { cur = (await api('/api/studio/intent-rules')).find(r=>r.id===id) || null; } catch(e){}
    if(!cur){ toast('规则不存在或已删除'); loadIntentRules(); return; }
  }
  const r = await promptDialog({
    title: id ? '编辑意图规则 #' + id : '新增意图规则',
    message: '每行一个值：第 1 行 trigger（匹配用户输入）、第 2 行 intent（定向意图）、第 3 行 weight（正数权重，可空默认 1）。\n示例：\n功耗校核\nimpact\n1.2',
    value: cur ? `${cur.trigger}\n${cur.intent}\n${cur.weight}` : '',
    placeholder: 'trigger\nintent\nweight', multiline: true, rows: 4, okText: '保存'
  });
  if(r === null || r === undefined) return;
  const lines = String(r).split('\n');
  const trig = (lines[0]||'').trim(), inte = (lines[1]||'').trim(), w = lines[2] ? lines[2].trim() : '';
  if(!trig || !inte){ toast('trigger 与 intent 均必填'); return; }
  const weight = w ? (parseFloat(w) || 1) : 1;
  try {
    const body = {trigger:trig, intent:inte, weight};
    if(id){ await api('/api/studio/intent-rules/' + id, {method:'PUT', body:JSON.stringify(body)}); toast('已更新'); }
    else { await api('/api/studio/intent-rules', {method:'POST', body:JSON.stringify(body)}); toast('已创建'); }
    loadIntentRules();
  } catch(e){ toast('保存失败：' + (e.message||'')); }
}
async function toggleIntentRule(id, curEnabled) {
  try {
    await api('/api/studio/intent-rules/' + id, {method:'PUT', body:JSON.stringify({enabled: curEnabled ? 0 : 1})});
    toast(curEnabled ? '已停用' : '已启用'); loadIntentRules();
  } catch(e){ toast('操作失败：' + (e.message||'')); }
}
async function deleteIntentRule(id) {
  let trigger = '#' + id;
  try { const list = await api('/api/studio/intent-rules'); const hit = list.find(r=>r.id===id); if(hit) trigger = hit.trigger; } catch(e){}
  if(!(await confirmDialog(`确认删除意图规则「${trigger}」？删除后不再参与意图路由。`))) return;
  try { await api('/api/studio/intent-rules/' + id, {method:'DELETE'}); toast('已删除'); loadIntentRules(); }
  catch(e){ toast('删除失败：' + (e.message||'')); }
}
// ── 工具表单：三种执行通道（内置代码 / HTTP / MCP）决定表单该露出哪些配置项 ──
// ⚠️ mode 以「后端判定的执行通道」为准，而不是只看下拉框：
//    内置工具（channel=builtin-code）压根没有 URL / 鉴权可填 —— 原先表单只留 MCP/HTTP 两类配置区，
//    内置工具点开就是一片空白，看起来像「没配好 / 不能用」，这正是 18 个内置工具被误删的起因。
//    改为按通道显示：内置工具显式告知「由代码执行、无需配置」，而不是留白让人猜。
function toolFormMode() {
  const chEl = document.getElementById('f-tool-channel');
  const ch = chEl ? (chEl.value || '') : '';
  if (ch) return ch;                                        // 编辑模式：后端已判定，直接采信
  const sel = document.getElementById('f-tool-type');
  return (sel && sel.value === 'mcp') ? 'mcp' : 'http';     // 新增模式：按下拉框选的类型
}
function toggleToolType() {
  const mode = toolFormMode();
  const builtin = (mode === 'builtin-code');
  const show = (id, on) => { const el = document.getElementById(id); if (el) el.style.display = on ? '' : 'none'; };
  show('tool-type-row', !builtin);            // 内置工具不存在「选类型」
  show('tool-mcp-fields', mode === 'mcp');
  show('tool-http-fields', mode === 'http');
  // 容错 / 请求头只对真正走网络的集成工具有意义；给内置工具保留只会让人以为「有哪些项漏配了」
  // ★ B5-4：容错策略（重试/退避）**只对 HTTP 工具有意义** —— MCP 走 `mcp-servers` 端点，
  //   该表**没有 retry_policy 字段** ⇒ 此前在 MCP 编辑弹窗里展示这三框纯属装饰，
  //   用户改了以为生效、实际毫无作用（本次一并藏起来，减少"改了没用"的困惑）。
  show('tool-resilience-box', !builtin && mode === 'http');
  show('tool-headers-box', !builtin);
  // ★ 2026-11-06（用户反馈「执行通道：空着的，没作用就移除」）：
  //   `renderToolChannel()` 只在**工具**编辑（showToolForm）里被调用，`editMCP()` 从不调用它
  //   ⇒ MCP 编辑弹窗里这一整块永远是空白（不是"留空待填"，是"没人往里面写"）。
  //   而 MCP 的"谁在执行"信息本来就在下面「传输方式」里（http/sse/stdio），
  //   再加一个空白区块只会让人以为漏配了东西 ⇒ **MCP 类型直接隐藏该区**。
  show('tool-channel-box', !builtin && mode !== 'mcp');
  // ⚠️ 这里曾因模板缺 #f-tool-name-hint 而拿到 null，紧接着 hint.title=... 抛出 TypeError，
  //    导致 showToolForm 后续回填一行都没跑 → 整个编辑表单空白。加空防御，别再让一个缺 id 炸掉全页。
  const hint = document.getElementById('f-tool-name-hint');
  if (hint) hint.title = (mode === 'mcp') ? '将作为运行时工具标识名' : '将作为运行时工具名，如 get_weather';
}
// ── 请求头编辑：三种行态（2026-11-06 重做） ───────────────────────────────
// 旧实现的困惑（用户原话：「内容已经添加了还有个输入框提示词『留空则保持原值』，
// 这个是什么意思，还可以编辑修改吗，有点奇怪」）：
//   已保存的行同时出现「******（92 位，已保存）」和一个**空值输入框**，
//   用户不知道这个空框该不该填、填了算修改还是算新增 ⇒ 语义冲突。
// 新设计（每行一个 data-mode，判据只有一处）：
//   · masked —— 已保存且未动：只读显示 Key + 掩码 + [改][✕]，**保存时不提交该 key**（后端保持原值）
//   · edit   —— 用户点了「改」：出现输入框，填了新值才提交；留空=放弃修改，保存时仍按原值
//   · new    —— 「＋ 添加一条」产生的空行：Key+Value 都填了才提交
// ⇒ 这样"留空则保持原值"这句含糊提示彻底消失，改成显式的「改」按钮。
let _hdrDeleted = [];   // 被用户删除的已保存 header key（提交 header_delete，由后端精确剔除）

function _hdrRow(mode, key, maskText) {
  const row = document.createElement('div');
  row.className = 'form-row hdr-row';
  row.dataset.mode = mode;
  row.dataset.key = key || '';
  row.style.cssText = 'display:flex;gap:6px;align-items:center;';
  const btnCss = 'padding:2px 8px;font-size:12.5px;';
  if (mode === 'masked') {
    // 已保存：只读。key 用灰色静态文本（不可编辑 —— 改名等于删旧建新，容易误会）
    row.innerHTML =
      '<span class="hdr-k" style="flex:1;font-family:monospace;font-size:13.5px;color:var(--fg);" title="请求头名称">' + esc(key) + '</span>' +
      '<span class="hdr-mask" style="flex:1.5;font-family:monospace;font-size:13.5px;color:var(--mut);" title="出于安全不回显明文，只显示长度">' + esc(maskText) + '</span>' +
      '<button type="button" class="btn sm ghost" onclick="hdrStartEdit(this)" style="' + btnCss + '" title="改成新值（不改就保持原样）">改</button>' +
      '<button type="button" class="btn sm ghost" onclick="hdrRemoveRow(this)" style="' + btnCss + ';color:var(--red,#A32D2D);" title="删除该请求头">✕</button>';
  } else if (mode === 'edit') {
    row.innerHTML =
      '<span class="hdr-k" style="flex:1;font-family:monospace;font-size:13.5px;">' + esc(key) + '</span>' +
      '<input class="tool-hdr-val" placeholder="输入新值（不填=放弃修改）" autocomplete="off" ' +
      'style="flex:1.5;border:1px solid var(--blue-bd,#8ab4f8);border-radius:6px;padding:4px 8px;font-size:13.5px;">' +
      '<button type="button" class="btn sm ghost" onclick="hdrCancelEdit(this)" style="' + btnCss + '" title="放弃修改，恢复原值">取消</button>' +
      '<button type="button" class="btn sm ghost" onclick="hdrRemoveRow(this)" style="' + btnCss + ';color:var(--red,#A32D2D);">✕</button>';
  } else {
    row.innerHTML =
      '<input class="tool-hdr-key" placeholder="Key，如 Authorization" autocomplete="off" style="flex:1;border:1px solid var(--line);border-radius:6px;padding:4px 8px;font-size:13.5px;">' +
      '<input class="tool-hdr-val" placeholder="Value，如 Bearer xxx" autocomplete="off" style="flex:1.5;border:1px solid var(--line);border-radius:6px;padding:4px 8px;font-size:13.5px;">' +
      '<button type="button" class="btn sm ghost" onclick="hdrRemoveRow(this)" style="' + btnCss + '">✕</button>';
  }
  return row;
}

function hdrStartEdit(btn) {
  const row = btn.closest('.hdr-row');
  if (!row) return;
  const key = row.dataset.key || '';
  const maskEl = row.querySelector('.hdr-mask');
  const maskText = maskEl ? maskEl.textContent : '******';
  row.replaceWith(_hdrRow('edit', key, maskText));
  const inp = document.querySelector('.hdr-row[data-mode="edit"] .tool-hdr-val');
  if (inp) inp.focus();
}
function hdrCancelEdit(btn) {
  const row = btn.closest('.hdr-row');
  if (!row) return;
  // 取消 = 回到 masked（保留原掩码文本，不用重新拉接口）
  const key = row.dataset.key || '';
  row.replaceWith(_hdrRow('masked', key, '******（已保存）'));
}
function hdrRemoveRow(btn) {
  const row = btn.closest('.hdr-row');
  if (!row) return;
  if (row.dataset.mode === 'masked' || row.dataset.mode === 'edit') {
    const k = row.dataset.key;
    if (k && _hdrDeleted.indexOf(k) < 0) _hdrDeleted.push(k);
  }
  row.remove();
}

function addToolHeader() {
  const list = document.getElementById('tool-headers-list');
  if (!list) return;
  const row = _hdrRow('new', '', '');
  list.appendChild(row);
  const inp = row.querySelector('.tool-hdr-key');
  if (inp) inp.focus();
}

const _PARAM_TYPE_ZH = {string:'字符串', integer:'整数', number:'数字', boolean:'布尔', array:'数组', object:'对象'};
// 「这个工具怎么用」的直白说明：不同通道需要用户做的事完全不同
function _toolUsageText(t) {
  if (t.channel === 'builtin-code')
    return '✅ <b>无需任何服务端配置</b> —— 执行逻辑就在平台代码里，下面的参数表是它唯一会接收的东西。<br>怎么用：① 到「Agent」把它绑定到某个 Agent，会话中模型会按这张参数表自动调用；② 或在「工作流」里作为工具节点编排。<b>只要它是「启用」状态就可用。</b>';
  if (t.channel === 'http')
    return '需要配置：填写下方「HTTP 接口配置」的 URL / Method / 参数映射，保存后即可被 Agent 或工作流调用。';
  if (t.channel === 'mcp')
    return '需要配置：真正调用的端点由其所属 <b>MCP Server</b> 维护（见「MCP 服务器」列表），Server 在线才可用。';
  return '⚠️ 查不到执行体：运行时会直接报「未知工具」。请补充 HTTP 配置，或删除该条目。';
}
function renderToolChannel(t) {
  const body = document.getElementById('tool-channel-body');
  const hid = document.getElementById('f-tool-channel');
  if (!body) return;
  if (hid) hid.value = (t && t.channel) || '';
  if (!t) {
    body.innerHTML = '<div style="font-size:12.5px;color:var(--mut);line-height:1.75;">新增工具：选定上方「类型」后，这里说明它由谁执行、需要配什么。</div>';
    return;
  }
  const cls = t.channel === 'builtin-code' ? 'g' : (t.channel === 'unbound' ? 'r' : 'a');
  const usageTxt = t.never_used
    ? '<span class="badge r">从未使用</span>'
    : `${t.usage_count || 0} 次 · 成功 ${t.usage_ok || 0}`;
  body.innerHTML =
    `<div class="kv"><span>执行通道</span><b><span class="badge ${cls}">${esc(t.channel_label || t.channel || '-')}</span></b></div>` +
    `<div class="kv"><span>执行入口</span><b style="font-family:monospace;font-size:12.5px;">${t.handler ? esc(t.handler) : '<span class="badge r">未找到执行入口</span>'}</b></div>` +
    `<div class="kv"><span>调用情况</span><b>${usageTxt}</b></div>` +
    `<div style="margin-top:8px;padding:7px 9px;border-radius:6px;background:var(--blue-l);color:var(--blue-d);font-size:12.5px;line-height:1.75;">${esc(t.handler_note || '')}</div>` +
    `<div style="margin-top:6px;padding:7px 9px;border-radius:6px;background:var(--bg-soft,#f7f8fa);border:1px solid var(--line);font-size:12.5px;line-height:1.75;">${_toolUsageText(t)}</div>`;
}
function renderToolParams(schema) {
  const boxEl = document.getElementById('tool-params-box');
  const body = document.getElementById('tool-params-body');
  if (!boxEl || !body) return;
  const props = (schema && schema.properties) || {};
  const req = (schema && schema.required) || [];
  const names = Object.keys(props);
  if (!names.length) { boxEl.style.display = 'none'; body.innerHTML = ''; return; }  // 确属无入参的工具不占版面
  boxEl.style.display = '';
  body.innerHTML =
    '<table class="t" style="width:100%;font-size:12.5px;"><thead><tr>' +
    '<th>参数名</th><th style="width:64px;">类型</th><th style="width:48px;">必填</th><th>说明</th>' +
    '</tr></thead><tbody>' +
    names.map(n => {
      const p = props[n] || {};
      const need = (req || []).indexOf(n) >= 0;
      const extra = Array.isArray(p.enum) ? `可选值：${p.enum.join(' / ')}` : '';
      const txt = [p.description || '', extra].filter(Boolean).join('　');
      return `<tr><td><code style="font-family:monospace;">${esc(n)}</code></td>` +
             `<td>${esc(_PARAM_TYPE_ZH[p.type] || p.type || '-')}</td>` +
             `<td>${need ? '<span class="badge r">必填</span>' : '<span style="color:var(--mut);">可选</span>'}</td>` +
             `<td style="color:var(--mut);">${txt ? esc(txt) : '—'}</td></tr>`;
    }).join('') + '</tbody></table>';
}
function renderToolMeta(t) {
  const el = document.getElementById('tool-meta-box');
  if (!el) return;
  if (!t) { el.style.display = 'none'; el.innerHTML = ''; return; }
  el.style.display = '';
  const seZh = {read:'只读', write:'写入', destructive:'高风险写'};
  const rkZh = {low:'低', medium:'中', high:'高'};
  const kv = (k, v) => `<div class="kv"><span>${k}</span><b>${v}</b></div>`;
  el.innerHTML =
    kv('注册来源', esc(t.source || '-')) +
    kv('副作用', seZh[t.side_effect] || t.side_effect || '-') +
    kv('风险等级', rkZh[t.risk_level] || t.risk_level || '-') +
    kv('版本', esc(t.version || '-')) +
    kv('归属', esc(t.owner || '—')) +
    '<div style="font-size:12px;color:var(--mut);margin-top:4px;line-height:1.65;">副作用 / 风险 / 版本 / 归属由注册来源管理，此处只读。</div>';
}

let toolEditId = null;
async function showToolForm(id) {
  toolEditId = id || null;
  showModal('tool');
  // ★ 2026-11-06：新增态必须清掉上一条 MCP 的残留（否则「生效状态」会显示错的对象，
  //   「测试连通」也会打到上一个服务器上）。这两项只对 MCP 编辑有意义。
  _curMcpId = 0;
  _hdrDeleted = [];
  if (typeof renderMcpStatus === 'function') renderMcpStatus(null);
  const _oldRes = document.getElementById('f-mcp-test-result');
  if (_oldRes) { _oldRes.style.display = 'none'; _oldRes.textContent = ''; }
  let t = (id && _toolsCache) ? _toolsCache.find(x=>x.id===id) : null;
  // 2026-09-30（用户报告「编辑页参数全空」的根因修复）：
  //   自 2026-09-16「工具移出插件市场」改造后，st-mcp 页的工具列表改由**能力中心**渲染
  //   （HTML 里只剩 #cap-zone-st-mcp，旧的 #tool-cards 容器已被删除），而能力中心入口
  //   capLoad() 只拉 /api/plugins/mine，**从不调用 loadTools()** —— 于是全局 _toolsCache
  //   永远停留在 []（loadTools 的 5 个调用点全在保存/删除后的刷新里，没有「进页面」时机）。
  //   后果：能力中心的「编辑」按钮 → capEdit(pid) → 正确解出 legacy_id=4047 →
  //   showToolForm(4047) → 这里 find() 落空 → t=null → 标题退化成「新增工具」，
  //   描述/input_schema/入参/执行通道全部按「新增」空渲染。数据本身完好，是**加载断链**。
  //   修法：缓存未命中时**主动回源**一次，兼容任何入口（能力中心 / 直连 / 深链）。
  if (id && !t) {
    try {
      const items = await api('/api/studio/tools');
      if (Array.isArray(items)) {
        _toolsCache = items;
        t = items.find(x => x.id === id) || null;
      }
    } catch (e) { /* 回源失败则维持空表单，下面按「新增」渲染 */ }
  }
  document.getElementById('tool-modal-title').textContent = t ? `编辑工具 #${id}` : '新增工具';
  // ⚠️ 顺序有讲究：三个渲染块必须跑在 toggleToolType 之前 —— renderToolChannel 会把后端判定的
  //    真实通道写进 #f-tool-channel，toggleToolType 据此决定露出哪些配置区；反过来会让内置工具
  //    依旧按 HTTP 形态显示（一片要填又填不上的空输入框）。
  renderToolChannel(t);
  renderToolMeta(t);
  let _sch = t ? t.input_schema : null;
  if (typeof _sch === 'string') { try { _sch = JSON.parse(_sch || '{}'); } catch(e) { _sch = {}; } }
  renderToolParams(_sch);
  // 判断类型：编辑模式下以上面渲染出的真实通道为准
  // （source/mcp_server_id 判断保留，用于兼容尚无 channel 字段的旧缓存/直连数据源）
  const isMcp = t ? (t.channel === 'mcp' || t.source === 'mcp' || !!t.mcp_server_id) : false;
  const cfg = (t && t.config) ? (typeof t.config==='string' ? (()=>{try{return JSON.parse(t.config);}catch(e){return{};}})() : t.config) : {};
  document.getElementById('f-tool-type').value = isMcp ? 'mcp' : 'http';
  toggleToolType();
  document.getElementById('f-tool-name').value = t ? t.name : '';
  document.getElementById('f-tool-name').disabled = !!t;
  document.getElementById('f-tool-desc').value = t ? (t.description||'') : '';
  // MCP 字段回填
  if (isMcp && t) {
    setTransportSelect(document.getElementById('f-tool-transport'), t.transport);
    document.getElementById('f-tool-url-mcp').value = t.endpoint || '';
  }
  // HTTP 字段回填
  document.getElementById('f-tool-method').value = cfg.method || 'GET';
  document.getElementById('f-tool-url-http').value = cfg.url || '';
  document.getElementById('f-tool-schema').value = t ? JSON.stringify(t.input_schema||{}, null, 1) : '';
  document.getElementById('f-tool-param-in').value = cfg.param_in ? JSON.stringify(cfg.param_in) : '';
  // ★ 2026-11-07（P1b）：新模板字段回填（留着空 = 编辑时不清空已有模板）
  const _fillJson = (id, v) => {
    const el = document.getElementById(id);
    if(el) el.value = (v && typeof v === 'object' && Object.keys(v).length) ? JSON.stringify(v, null, 1) : '';
  };
  _fillJson('f-tool-body', cfg.body);
  _fillJson('f-tool-query', cfg.query);
  _fillJson('f-tool-defaults', cfg.defaults);
  const _dpe = document.getElementById('f-tool-data-path');
  if(_dpe) _dpe.value = cfg.data_path || '';
  // 档位提示：说清"保存后会是什么档位、依据是什么"，避免用户以为自己选的 read 生效了
  const _seBox = document.getElementById('f-http-se');
  if(_seBox){
    const _m = (cfg.method || 'GET').toUpperCase();
    const _d = _m === 'DELETE' ? '破坏性'
             : (_m === 'POST' || _m === 'PUT' || _m === 'PATCH') ? '写'
             : (_m === 'GET' || _m === 'HEAD' || _m === 'OPTIONS') ? '只读' : '写（未知方法按写放行）';
    _seBox.innerHTML = `按 Method（${_m}）派生档位：<b>${_d}</b>`
      + (t && t.side_effect ? `；当前库内档位：<b>${t.side_effect}</b>（改严格会收紧、放宽会被拒）` : '');
  }
  const _tr = document.getElementById('f-http-test-result'); if(_tr) _tr.style.display = 'none';
  document.getElementById('f-tool-timeout').value = cfg.timeout || 15;
  // Headers 回填
  const hdrList = document.getElementById('tool-headers-list');
  hdrList.innerHTML = '';
  const hdrs = cfg.headers || {};
  Object.entries(hdrs).forEach(([k,v]) => {
    const row = document.createElement('div');
    row.className = 'form-row'; row.style.cssText = 'display:flex;gap:6px;align-items:center;';
    row.innerHTML = '<input class="tool-hdr-key" placeholder="Key" style="flex:1;border:1px solid var(--line);border-radius:6px;padding:4px 8px;font-size:13.5px;" value="'+k+'"><input class="tool-hdr-val" placeholder="Value" style="flex:1.5;border:1px solid var(--line);border-radius:6px;padding:4px 8px;font-size:13.5px;" value="'+v+'"><button class="btn sm ghost" onclick="this.parentElement.remove()" style="padding:2px 8px;font-size:12.5px;">✕</button>';
    hdrList.appendChild(row);
  });
  if (!Object.keys(hdrs).length) addToolHeader();
  // 容错策略回填
  const rp = (t && t.retry_policy) ? (typeof t.retry_policy==='string' ? (()=>{try{return JSON.parse(t.retry_policy);}catch(e){return{};}})() : t.retry_policy) : {};
  document.getElementById('f-tool-retries').value = rp.max_retries||0;
  document.getElementById('f-tool-backoff').value = rp.backoff_base_ms||500;
  document.getElementById('f-tool-backoff-mult').value = rp.backoff_multiplier||2;
  const _fbEl = document.getElementById('f-tool-fallback'); if(_fbEl) _fbEl.value = t ? (t.fallback_to||'') : '';
}
async function saveTool() {
  const name = document.getElementById('f-tool-name').value.trim();
  if(!name) { toast('名称必填'); return; }
  const desc = document.getElementById('f-tool-desc').value;
  // ── 内置工具：由平台代码执行，没有 URL / 鉴权可填 ──
  //    原先它掉进 HTTP 分支，被 `if(!url) toast('URL 必填'); return;` 挡回去 → 改什么都没法保存，
  //    用户只能看着一堆空框发呆。这里单独走一条只提交「可改字段」的路径。
  // ⚠️ PUT /api/studio/tools/{id} 是**全量覆盖**语义：不传的字段会被写成空值（input_schema→{}、
  //    retry_policy→{}、fallback_to→''），而这不报错。所以必须把当前值原样带上，
  //    否则点一次「保存」就把 Task #25 刚订正好的参数契约无声抹平了。
  if (toolFormMode() === 'builtin-code') {
    // ⚠️ 别写成 window._toolsCache —— 顶层用 let/const 声明的变量**不会**成为 window 的属性，
    //    那样取到的是空数组 → _cur 变 {} → 下面 PUT 就把 input_schema 提交成 {} 了。实测踩过：
    //    点一次「保存」，graph_retrieve 的参数契约就被无声抹平成 {}（E2E 用例 T3 抓到的）。
    const _cache = (typeof _toolsCache !== 'undefined' && Array.isArray(_toolsCache)) ? _toolsCache : [];
    const _cur = _cache.find(x=>x.id===toolEditId) || {};
    if (!_cur.input_schema) { toast('工具数据尚未加载，请重试'); return; }
    let _curSch = _cur.input_schema || {};
    if (typeof _curSch === 'string') { try { _curSch = JSON.parse(_curSch || '{}'); } catch(e) { _curSch = {}; } }
    const _rp = (typeof _cur.retry_policy === 'string')
      ? (()=>{ try { return JSON.parse(_cur.retry_policy || '{}'); } catch(e) { return {}; } })()
      : (_cur.retry_policy || {});
    const _r = await api(`/api/studio/tools/${toolEditId}`, {method:'PUT', body:JSON.stringify({
      name, description: desc, input_schema: _curSch, retry_policy: _rp, fallback_to: _cur.fallback_to || '',
    })});
    if (_r && _r.error) { toast('保存失败：' + _r.error); return; }
    toast('已更新'); closeModal(); toolEditId = null; loadTools(); loadMinePlugins(); return;
  }
  const type = document.getElementById('f-tool-type').value;
  // 收集 Headers
  // ★ 2026-11-06（三态行版）：按 **行的 data-mode** 决定去留，不再靠"值是否留空"猜意图。
  //   旧实现的判据是"值留空 ⇒ 不计入"，于是「已保存的行」和「新增未填的行」在数据上无法区分
  //   ⇒ 才需要那句含糊的"留空则保持原值"提示，也才会出现"填了一个新头顺手抹掉其它凭据"的风险。
  //   现在：masked=未动（不提交）/ edit=填了才算改 / new=填全才算新增。
  const hdrRows = document.querySelectorAll('#tool-headers-list .hdr-row');
  const headers = {};
  let halfFilled = 0;      // **新增行**只填了一半（有 Key 无 Value，或反之）
  hdrRows.forEach(row => {
    const mode = row.dataset.mode || 'new';
    if (mode === 'masked') return;                     // 未动 ⇒ 交给后端保持原值
    const keyEl = row.querySelector('.tool-hdr-key');
    const valEl = row.querySelector('.tool-hdr-val');
    const key = (keyEl ? keyEl.value : (row.dataset.key || '')).trim();
    const val = (valEl ? valEl.value : '').trim();
    if (key && val) { headers[key] = val; return; }
    // ⚠️ 只有 **new** 行才判"半填"。
    //   edit 行的 key 来自 dataset（本来就有），用户点了「改」却不填值 = **放弃修改**，
    //   这是合法操作（等价于没改），不能当成"填了一半"拦下 —— 否则用户点错「改」就被卡住、
    //   保存按钮永远报错。实测抓出：edit 留空时 halfFilled=1 ⇒ 保存被拒。
    if (mode === 'new' && (key || val)) halfFilled += 1;
  });
  if (type === 'mcp') {
    // MCP Server → 走 mcp-servers API
    const endpoint = document.getElementById('f-tool-url-mcp').value.trim();
    if(!endpoint) { toast('URL 必填'); return; }
    if (halfFilled > 0) {
      toast(`有 ${halfFilled} 条请求头只填了一半（Key 或 Value 缺一个），请补全或点 ✕ 删掉`);
      return;
    }
    const isMcpEdit = !!toolEditId;
    const _hasHdr = Object.keys(headers).length > 0;
    const _hasDel = _hdrDeleted.length > 0;
    // 只有在「真的改了/加了/删了」时才提交 headers；否则整个字段不提交（后端按 None 保持原值）。
    // ★ 删除已保存的头必须走 header_delete（前端拿不到其它头的明文，无法整体重写）。
    const body = {name, endpoint, transport: document.getElementById('f-tool-transport').value,
                  description: desc,
                  ...(_hasHdr ? {headers} : {}),
                  ...(_hasDel ? {header_delete: _hdrDeleted.slice()} : {})};
    // ★ B5-4：**编辑态不提交 tools / args / env / command** ——
    //   tools 是「探测发现的清单」，前端并不掌握；写回 `tools: []` 会把已发现的
    //   工具清单清空 ⇒ 该 MCP 对 Agent 彻底不可用（一次编辑保存就能触发）。
    //   后端对"未提供"保持原值；新增时这些字段本就为空，不影响。
    if (toolEditId) {
      const _r = await api(`/api/studio/mcp-servers/${toolEditId}`, {method:'PUT', body:JSON.stringify(body)});
      if (_r && _r.error) { toast('保存失败：' + _r.error); return; }
      toast('已更新');
    }
    else {
      await api('/api/studio/mcp-servers', {method:'POST', body:JSON.stringify(
        Object.assign({command:'', tools:[], args:[], env:{}}, body))});
      toast('已添加');
    }
    closeModal(); toolEditId = null; mcpEditId = null;
    loadMCPServers(); loadMCPCombined && loadMCPCombined(); loadMinePlugins(); loadMarket(); loadMarketManage();
  } else {
    // HTTP 接口 → 走 tools API
    const url = document.getElementById('f-tool-url-http').value.trim();
    if(!url) { toast('URL 必填'); return; }
    let schema = {};
    const raw = document.getElementById('f-tool-schema').value.trim();
    if(raw) { try { schema = JSON.parse(raw); } catch(e) { toast('input_schema 不是合法 JSON'); return; } }
    let paramIn = {};
    const piRaw = document.getElementById('f-tool-param-in').value.trim();
    if(piRaw) { try { paramIn = JSON.parse(piRaw); } catch(e) { toast('param_in 不是合法 JSON'); return; } }
    // ★ 2026-11-07（P1b）：body / query / defaults 三个模板 —— 没有它们，
    //   界面建出来的 HTTP 工具只能发"不带业务参数的空请求"（能连上、对方必报缺参）。
    const _jsonField = (id, label) => {
      const el = document.getElementById(id);
      const raw = (el && el.value || '').trim();
      if(!raw) return null;                       // null ⇒ 后端保留原值（不清空）
      try { return JSON.parse(raw); }
      catch(e) { toast(label + ' 不是合法 JSON'); throw new Error('__json__'); }
    };
    let bodyTpl = null, queryTpl = null, defaultsTpl = null;
    try {
      bodyTpl = _jsonField('f-tool-body', 'body 模板');
      queryTpl = _jsonField('f-tool-query', 'query 模板');
      defaultsTpl = _jsonField('f-tool-defaults', '参数缺省值');
    } catch(e) { return; }
    const dataPath = (document.getElementById('f-tool-data-path')||{value:''}).value.trim();
    const timeout = Math.max(1, parseInt(document.getElementById('f-tool-timeout').value)||15);
    const retry_policy = {
      max_retries: Math.max(0, parseInt(document.getElementById('f-tool-retries').value)||0),
      backoff_base_ms: Math.max(100, parseInt(document.getElementById('f-tool-backoff').value)||500),
      backoff_multiplier: Math.max(1, parseInt(document.getElementById('f-tool-backoff-mult').value)||2),
    };
    const body = {
      name, description: desc, source: 'http',
      input_schema: schema,
      method: document.getElementById('f-tool-method').value,
      url, param_in: paramIn, timeout, headers,
      // ★ 2026-11-07（P1b）：新模板字段（null = 不改，由后端保持原值）
      body: bodyTpl, query: queryTpl, defaults: defaultsTpl,
      data_path: dataPath,
      retry_policy,
      fallback_to: (document.getElementById('f-tool-fallback')||{value:''}).value.trim(),
    };
    if(toolEditId) {
      const _r = await api(`/api/studio/tools/${toolEditId}`, {method:'PUT', body:JSON.stringify(body)});
      if(_r && _r.error){ toast('保存失败：' + _r.error); return; }
      // 副作用若被自动收紧，必须说出来 —— 悄悄变档会让人以为"我选的 read 生效了"
      if(_r && _r.side_effect_rule && /user_looser_denied/.test(_r.side_effect_rule)){
        toast(`已更新；副作用按 Method 收紧为「${_r.side_effect}」（${_r.side_effect_rule}）`);
      } else { toast('已更新'); }
    }
    else {
      const _r2 = await api('/api/studio/tools', {method:'POST', body:JSON.stringify(body)});
      if(_r2 && _r2.error){ toast('注册失败：' + _r2.error); return; }
      toast(`已注册（副作用：${_r2.side_effect||'read'}）`);
      if(_mmCreate){ _mmCreate = null; await mmAutoPublish('tool', name); }
    }
    closeModal(); toolEditId = null; loadTools(); loadMinePlugins(); loadMarketManage();
  }
}
/**
 * HTTP 工具试跑（2026-11-07 P1b）
 *
 * 为什么必须"先保存再试跑"：试跑调的是**库里已存的 config**（那才是模型真正会执行的东西）。
 * 若拿表单里未保存的值去试，试通了也不代表模型调得通 —— 这正好是本仓反复踩的
 * "配了但没生效"同型问题。所以这里对未保存的编辑明确拦下并说明原因，而不是静默用旧配置。
 */
async function testHttpToolFromForm(){
  const box = document.getElementById('f-http-test-result');
  const btn = document.getElementById('f-http-test-btn');
  const show = (ok, text) => {
    if(!box) return;
    box.style.display = 'block';
    box.style.background = ok ? 'var(--green-l,#e8f5e9)' : 'var(--red-l,#fdecea)';
    box.style.color = ok ? '#1b5e20' : '#b71c1c';
    box.textContent = text;
  };
  if(!toolEditId){
    show(false, '请先保存，再试跑 —— 试跑执行的是库里已存的配置（模型实际会用的那份），未保存的表单值不参与。');
    return;
  }
  let args = {};
  const raw = (document.getElementById('f-http-test-args')||{value:''}).value.trim();
  if(raw){
    try { args = JSON.parse(raw); }
    catch(e){ show(false, '试跑参数不是合法 JSON'); return; }
  }
  if(btn){ btn.disabled = true; btn.textContent = '试跑中…'; }
  show(true, '正在真实调用接口…');
  try{
    const r = await api(`/api/studio/tools/${toolEditId}/test`, {
      method:'POST', body: JSON.stringify({arguments: args})
    });
    if(r && r.error){ show(false, '试跑被拒：' + r.error); return; }
    const _txt = typeof r.result === 'string' ? r.result : JSON.stringify(r.result, null, 2);
    show(!!r.ok, (r.ok ? '✅ 调用成功' : '❌ 调用失败') + `（档位 ${r.side_effect||'-'}）\n` + (_txt||'').slice(0, 2000));
  }catch(e){
    show(false, '试跑异常：' + e.message);
  }finally{
    if(btn){ btn.disabled = false; btn.textContent = '🌐 试跑'; }
  }
}

async function toggleToolStatus(id, enabled) {
  const t = _toolsCache.find(x=>x.id===id);
  if(enabled) {
    const r = await api(`/api/studio/tools/${id}/enable`, {method:'POST'});
    if(r && r.error){ toast('启用失败：' + r.error); return; }
    toast(`已启用「${t?t.name:''}」`);
  } else {
    // P0-5（2026-09-30）：停用前先算清影响面再让用户拍板。
    //   内置能力停用**不会报错** —— 依赖它的 Agent 只是悄悄拿不到这个工具；
    //   历史教训正是「页面看着空 → 以为没用 → 一把清掉 18 个内置工具」。
    let info = {count:0, refs:[], builtin:false, name:(t?t.name:'')};
    const _rr = await api(`/api/studio/tools/${id}/refs`);
    if(_rr && !_rr.error) info = _rr;
    const _names = (info.refs||[]).map(x=>x.display_name||x.name).filter(Boolean).slice(0,3).join('、');
    const _head = info.builtin
      ? `⚠️「${info.name}」是平台内置能力，停用后所有 Agent 都拿不到它（且不会报错）。`
      : `确认停用「${info.name}」？`;
    const _tail = info.count
      ? ` 当前有 ${info.count} 个在用 Agent 绑定它（${_names}${(info.count>3?' 等 '+info.count+' 个':'')}），停用后这些 Agent 将失去该能力。`
      : ' 当前没有 Agent 绑定它。';
    if(!(await confirmDialog(_head + _tail))) return;
    const r = await api(`/api/studio/tools/${id}/disable`, {method:'POST'});
    if(r && r.error){ toast('停用失败：' + r.error); return; }
    toast(`已停用「${t?t.name:''}」${r.note||''}`);
  }
  loadTools();
  loadMinePlugins();
}
async function deleteTool(id) {
  const t = _toolsCache.find(x=>x.id===id);
  if(!(await confirmDialog(`确认删除工具「${t?t.name:''}」？此操作不可恢复。`))) return;
  await api(`/api/studio/tools/${id}`, {method:'DELETE'});
  toast('已删除'); loadTools(); loadMinePlugins(); loadMarketManage();
}
let toolNeverFilter = false;
async function loadTools() {
  const items = await api('/api/studio/tools');
  _toolsCache = items;
  if(!document.getElementById('tool-cards')) return;  // 旧工具注册表已随「工具移出插件市场」隐藏
  renderToolCards();
}
// 2026-08-11 优化：工具注册表统一为卡片形式（与 MCP 服务器卡片一致，Dify/Coze 式）
function renderToolCards() {
  // 组合筛选：仅看未使用 + 状态（启用/停用）+ 类型（内置/自定义，source='builtin' 即内置）
  const fs = document.getElementById('tool-status-filter');
  const fsv = fs ? fs.value : '';
  const ft = document.getElementById('tool-type-filter');
  const ftv = ft ? ft.value : '';
  const items = (_toolsCache||[]).filter(t => {
    if(toolNeverFilter && !t.never_used) return false;
    if(fsv==='enabled' && t.status!=='active') return false;
    if(fsv==='disabled' && t.status==='active') return false;
    const builtin = t.source==='builtin' || t.builtin===1;
    if(ftv==='builtin' && !builtin) return false;
    if(ftv==='custom' && builtin) return false;
    return true;
  });
  const seZh = {read:'read 只读', write:'write 写入', destructive:'destructive 高风险'};
  const rkZh = {low:'低', medium:'中', high:'高'};
  const neverCount = (_toolsCache||[]).filter(t=>t.never_used).length;
  const tabCount = document.getElementById('tool-tab-count');
  if(tabCount) tabCount.textContent = (_toolsCache||[]).length;
  const sum = document.getElementById('tool-summary');
  if(sum) sum.innerHTML = `${(_toolsCache||[]).length} 个工具 · <span style="color:${neverCount?'var(--red)':'var(--mut)'};">从未使用 ${neverCount} 个</span>`;
  const btn = document.getElementById('tool-never-btn');
  if(btn) btn.style.background = toolNeverFilter ? 'var(--blue-l)' : '';
  const box = document.getElementById('tool-cards');
  if(!box) return;  // 旧工具注册表已随「工具移出插件市场」隐藏
  if(!items.length){
    const filteredEmpty = toolNeverFilter || fsv || ftv;
    box.innerHTML = `<div style="grid-column:1/-1;padding:36px;text-align:center;color:var(--mut);font-size:13.5px;">${toolNeverFilter?'🎉 未使用工具已清零':(filteredEmpty?'无匹配的工具（调整筛选条件）':'暂无工具，点击右上角「＋ 新增工具」注册')}</div>`;
    return;
  }
  box.innerHTML = items.map(t=>{
    const side = `<span class="st ${t.side_effect==='destructive'?'r':t.side_effect==='write'?'w':'b'}">${seZh[t.side_effect]||t.side_effect||'read'}</span>`;
    const risk = `<span class="st ${t.risk_level==='high'?'r':t.risk_level==='medium'?'w':'b'}">${rkZh[t.risk_level]||t.risk_level||'-'}</span>`;
    const st = `<span class="st ${t.status==='active'?'ok':'w'}">${t.status==='active'?'启用':'停用'}</span>${t.health&&t.health!=='ok'?` <span class="st r">${t.health}</span>`:''}`;
    const usage = t.never_used
      ? `<span class="st r" title="从未被任何会话调用，候选清理">未使用</span>`
      : `<span style="font-size:12.5px;color:var(--mut);">${t.usage_count} 次${t.last_used_at?` · 最近 ${(t.last_used_at||'').slice(5,16)}`:''}</span>`;
    return `<div class="panel">
      <div class="ph">${esc(t.name)} <span class="st b">${esc(t.source)}</span><span style="flex:1"></span>${st}</div>
      <div class="pb">
        <div style="display:flex;gap:6px;flex-wrap:wrap;margin-bottom:8px;">${side}${risk}${t.version?`<span class="st b">${esc(t.version)}</span>`:''}${t.owner?`<span class="tag">👤 ${esc(t.owner)}</span>`:''}</div>
        <div style="font-size:12.5px;color:var(--mut);line-height:1.5;min-height:34px;display:-webkit-box;-webkit-line-clamp:2;-webkit-box-orient:vertical;overflow:hidden;" title="${escA(t.description||'')}">${esc(t.description||'-')}</div>
        <div style="margin-top:10px;display:flex;justify-content:space-between;align-items:center;gap:6px;">
          <span style="font-size:12.5px;color:var(--mut);">📈 ${usage}</span>
          <span style="display:flex;gap:6px;flex-wrap:wrap;">
            <button class="btn sm ghost" onclick="showToolForm(${t.id})">✏️</button>
            <button class="btn sm ${t.status==='active'?'ghost amb':'ok'}" onclick="toggleToolStatus(${t.id},${t.status==='active'?0:1})">${t.status==='active'?'停用':'启用'}</button>
            ${(t.source==='builtin'||t.builtin===1)?'<span style="font-size:12px;color:var(--mut);">内置</span>':(t.scope==='public'?'<span class="st" style="background:#e8f5e9;color:#2e7d32;">市场在售</span>':`<button class="btn sm ghost" onclick="marketPublishFrom('tool','${escQ(t.name.replace(/'/g,"\\'"))}')">⬆ 发布</button><button class="btn sm red" onclick="deleteTool(${t.id})">删除</button>`)}
          </span>
        </div>
      </div>
    </div>`;
  }).join('');
}
let llmTypeFilter = 'all';
// ── 视觉（图片理解）能力标签：与后端 llm.provider_supports_vision 同套语义 ──
// 唯一事实源是 llm_providers.tags —— 工程 2026-09-04 起前端就按 tags 判能力
// （static/js/mods/10-chatinput.js 的 modelSupportsVision），此处对齐它，不另立字段。
const _VISION_TAG_RE = /vision|image|multimodal|多模态|图片/i;
function hasVisionTag(p){
  try{
    let t = (p && p.tags);
    if(typeof t === 'string') t = JSON.parse(t || '[]');   // 兼容字符串形态
    if(!Array.isArray(t)) t = t ? [t] : [];
    return t.some(x=>_VISION_TAG_RE.test(String(x)));
  }catch(e){ return false; }
}
// 表单 → 提交用 tags：保留已有其他标签，只增删视觉标签（不让复选框冲掉用户手写的标签）
function composeTagsFromForm(){
  const raw = (document.getElementById('f-tags')?.value || '');
  const rest = raw.split(',').map(s=>s.trim()).filter(Boolean).filter(t=>!_VISION_TAG_RE.test(t));
  const cb = document.getElementById('f-vision');
  return rest.concat(cb && cb.checked ? ['vision'] : []);
}
function setVisionCheckbox(on){
  const cb = document.getElementById('f-vision');
  if(cb) cb.checked = !!on;
}
function setLLMType(t, btn) {
  llmTypeFilter = t;
  document.querySelectorAll('#st-model [id^="llm-type-"]').forEach(b=>b.style.background='');
  if(btn) btn.style.background = 'var(--blue-l)';
  loadLLMProviders();
}
async function loadLLMProviders() {
  const url = llmTypeFilter==='all' ? '/api/llm/providers' : `/api/llm/providers?model_type=${llmTypeFilter}`;
  const items = await api(url);
  document.getElementById('llm-table').innerHTML = `<table class="t">
    <tr><th>名称</th><th>类型</th><th>模型</th><th>设为默认</th><th>状态</th><th>操作</th></tr>` +
    items.map(p=>{
      const disabled = p.status==='disabled';
      return `<tr>
      <td><b>${esc(p.name)}</b>${p.is_default===1?' <span class="st b" style="font-size:11.5px;">默认</span>':''}
        ${p.description?`<div style="font-size:11.5px;color:var(--mut);margin-top:2px;max-width:240px;line-height:1.45;">${esc(p.description)}</div>`:''}</td>
      <td>${p.model_type==='embedding'?'<span class="st b">向量</span>':(p.model_type==='multimodal'?'<span class="st" style="background:#f3e8ff;color:#7c3aed;">多模态</span>':'<span class="st g">对话</span>')}${p.model_type!=='embedding'&&p.model_type!=='multimodal'&&hasVisionTag(p)?' <span class="st" style="background:#eef2ff;color:#3f51b5;" title="支持图片理解：AI 建模会话中上传的图片会作为多模态内容送给该模型">🖼 视觉</span>':''}
        <div style="font-size:11.5px;color:var(--mut);margin-top:2px;">${fmtCtxTier(p.context_window)} · 思考:${esc((p.model_params&&(p.model_params.thinking_level||p.model_params.thinking_mode))||'模型默认')}</div></td>
      <td style="font-size:12.5px;">${esc(p.model_name)}</td>
      <td><label class="sw" title="设为该类型（对话/向量）的默认模型"><input type="checkbox" ${p.is_default===1?'checked':''} onchange="toggleLLMDefault(${p.id},this.checked)"><span class="sl"></span></label></td>
      <td>${disabled?'<span class="st g">停用</span>':'<span class="st ok">启用</span>'}</td>
      <td style="white-space:nowrap;"><button class="btn sm ghost" onclick="editLLM(${p.id})">编辑</button>
      <button class="btn sm ghost" onclick="testLLM(${p.id})">测试</button>
      ${disabled
        ? '<button class="btn sm grn" onclick="toggleLLMStatus('+p.id+',\'active\')">启用</button>'
        : '<button class="btn sm ghost" onclick="toggleLLMStatus('+p.id+',\'disabled\')">停用</button>'}
      <button class="btn sm red" onclick="deleteLLM(${p.id})">删除</button></td>
    </tr>`;}).join('') + '</table>';
}
function onLLMTypeChange(){
  const v = document.getElementById('f-model-type')?.value;
  const h = document.getElementById('f-embed-hint');
  if(h) h.style.display = (v==='embedding') ? 'block' : 'none';
}
function addLLM() {
  showModal('llm');
  document.getElementById('f-edit-llm').value = '';
  document.getElementById('llm-modal-title').innerText = '添加模型';
  ['f-name','f-url','f-key','f-model','f-tags','f-desc'].forEach(i=>{const el=document.getElementById(i); if(el) el.value='';});
  setVisionCheckbox(false);
  document.getElementById('f-model-type').value = 'chat';
  const dcb = document.getElementById('f-is-default');
  if(dcb) dcb.checked = false;
  document.getElementById('f-ctx').value = 8192;
  document.getElementById('f-ptype').value = 'openai';
  document.getElementById('f-maxt').value = 8192;
  document.getElementById('f-temp').value = 0.3;
  document.getElementById('f-priority').value = 0;
  document.getElementById('f-budget').value = 0;
  document.getElementById('f-top-p').value = '';
  document.getElementById('f-top-k').value = '';
  // 2026-11-13：新增 penalty 控件清空（空 = 不下发该字段）
  const _nfp = document.getElementById('f-freq-penalty'); if(_nfp) _nfp.value = '';
  const _npp = document.getElementById('f-pres-penalty'); if(_npp) _npp.value = '';
  setThinkingControl('tier');       // 默认按挡位（细粒度），用户可切按开关
  setThinkingLevel('模型默认');
  syncCtxTier(8192);
  const k = document.getElementById('f-key'); if(k) k.disabled = false;
  const kh = document.getElementById('f-key-hint'); if(kh) kh.style.display = 'none';
  onLLMTypeChange();
}

// ── 上下文档位 ↔ 数字输入 双向同步（2026-10-31）────────────────────────────
// 单一事实源 = #f-ctx（数字）。档位下拉只是"快捷赋值 + 回显"，不参与保存，
// 避免出现"下拉显示 1M，实际存 8192"的双事实源错位。
function onCtxTierChange(){
  const t = document.getElementById('f-ctx-tier');
  if(!t || t.value === 'custom') return;      // 自定义：不动数字框，让用户自己填
  const v = parseInt(t.value, 10);
  const ctx = document.getElementById('f-ctx');
  if(Number.isFinite(v) && ctx){
    ctx.value = v;
    // 输出上限保持 ≤ 输入：原先可能因为换小档位而变成非法（mt > cw ⇒ 保存被拦）
    const mt = document.getElementById('f-maxt');
    if(mt && (parseInt(mt.value,10)||0) > v) mt.value = Math.min(v, 8192);
  }
}
function syncCtxTier(n){
  const t = document.getElementById('f-ctx-tier');
  if(!t) return;
  const v = String(parseInt(n,10)||0);
  const hit = Array.from(t.options).some(o=>o.value === v);
  t.value = hit ? v : 'custom';
}
// ── 思考控制方式（2026-11-01 新增）──────────────────────────────────────────
// 两套粒度：
//   tier   = 按挡位：模型默认 / 关闭 / 低 / 中 / 高（细粒度，能控思考预算）
//   toggle = 按开关：模型默认 / 开启 / 关闭（与多数厂商控制台一致，不涉及预算）
// 为什么要做模型级开关（而不是全局只留一种）：
//   不同厂商对"思考"的暴露程度不同 —— 有的只有 enable/disable，有的支持 token 预算。
//   由用户按模型选择粒度，会话入口就按该粒度展示，避免"给 5 档但底层只认开关"的错位。
function getThinkingControl(){
  return document.querySelector('input[name="f-thinking-control"]:checked')?.value || 'tier';
}
function setThinkingControl(v){
  const el = document.querySelector(`input[name="f-thinking-control"][value="${v||'tier'}"]`);
  if(el) el.checked = true;
  onThinkControlChange();
}
const _THINK_BY_CONTROL = {
  tier:   { levels: ['模型默认','关闭','低','中','高'],
            hint: '预算参考：低 1024 · 中 4096 · 高 8192 tokens（思考与正文共享输出上限，给思考的额度越多，留给正文的越少）' },
  toggle: { levels: ['模型默认','开启','关闭'],
            hint: '按开关模式：只下发 开启 / 关闭，不控制思考预算。适合厂商只支持两态、或希望行为与厂商控制台完全一致的场景。' },
};
function renderThinkLevels(keep){
  const box = document.getElementById('f-think-levels');
  const hint = document.getElementById('f-think-hint');
  if(!box) return;
  const ctl = getThinkingControl();
  const cfg = _THINK_BY_CONTROL[ctl] || _THINK_BY_CONTROL.tier;
  // keep 优先（编辑回填时不丢当前值）；否则沿用已选值；再否则「模型默认」
  const cur = keep || document.querySelector('input[name="f-thinking-level"]:checked')?.value || '模型默认';
  const val = cfg.levels.includes(cur) ? cur : '模型默认';
  box.innerHTML = cfg.levels.map(v=>
    `<label style="display:flex;align-items:center;gap:4px;font-size:13.5px;font-weight:400;margin:0;cursor:pointer;">`
    + `<input type="radio" name="f-thinking-level" value="${v}" ${v===val?'checked':''} style="width:auto;"> ${v}</label>`
  ).join('');
  if(hint) hint.textContent = cfg.hint;
}
function onThinkControlChange(){ renderThinkLevels(); }
function setThinkingLevel(level){
  const v = level || '模型默认';
  // 先按目标值决定控制方式：「开启」只有 toggle 才有；低/中/高 只有 tier 才有。
  // 顺序必须先切控制方式再渲染 —— 否则在 tier 模式下选「开启」匹配不到，
  // 会静默回落成「模型默认」（用户看到"保存了但变回默认"）。
  if(v === '开启') setThinkingControl('toggle');
  else if(['低','中','高'].includes(v)) setThinkingControl('tier');
  else renderThinkLevels(v);        // 模型默认/关闭：两种粒度都有，只按当前粒度渲染
  const el = document.querySelector(`input[name="f-thinking-level"][value="${v}"]`);
  if(el) el.checked = true;
}
function getThinkingLevel(){
  return document.querySelector('input[name="f-thinking-level"]:checked')?.value || '模型默认';
}
async function editLLM(id) {
  const items = await api('/api/llm/providers');
  const p = items.find(x=>x.id===id);
  if(!p) return;
  showModal('llm');
  document.getElementById('f-edit-llm').value = id;
  document.getElementById('llm-modal-title').innerText = '编辑模型';
  document.getElementById('f-name').value = p.name;
  document.getElementById('f-url').value = p.base_url;
  document.getElementById('f-model').value = p.model_name;
  document.getElementById('f-model-type').value = p.model_type || 'chat';
  const dcb = document.getElementById('f-is-default');
  if(dcb) dcb.checked = (p.is_default === 1);
  document.getElementById('f-ctx').value = p.context_window || 8192;
  document.getElementById('f-ptype').value = p.provider_type || 'openai';
  document.getElementById('f-maxt').value = p.max_tokens || 8192;
  document.getElementById('f-temp').value = p.temperature ?? 0.3;
  document.getElementById('f-tags').value = (p.tags||[]).join(', ');
  const _d = document.getElementById('f-desc'); if(_d) _d.value = p.description || '';
  setVisionCheckbox(hasVisionTag(p));
  document.getElementById('f-priority').value = p.priority || 0;
  document.getElementById('f-budget').value = p.budget_tokens || 0;
  // 高级设置回填（上下文档位、思考强度、温度、TopP、TopK）
  const mp = p.model_params || {};
  document.getElementById('f-top-p').value = (mp.top_p ?? '');
  document.getElementById('f-top-k').value = (mp.top_k ?? '');
  // 2026-11-13：penalty 回填（空 = 不下发；null 显示为空而非 "null"）
  const _rfp = document.getElementById('f-freq-penalty'); if(_rfp) _rfp.value = (mp.frequency_penalty ?? '');
  const _rpp = document.getElementById('f-pres-penalty'); if(_rpp) _rpp.value = (mp.presence_penalty ?? '');
  syncCtxTier(p.context_window || 8192);
  // 思考控制方式回填：新字段 thinking_control；老数据没有该字段时按值推断 ——
  //   有 thinking_level 且是 低/中/高 ⇒ tier；否则看 thinking_mode：
  //     '开启' 且无 level ⇒ toggle（用户本来就只有开关语义，别擅自升级成挡位）
  let _ctl = mp.thinking_control;
  if(!_ctl){
    if(['低','中','高'].includes(mp.thinking_level)) _ctl = 'tier';
    else if(mp.thinking_mode === '开启' && !mp.thinking_level) _ctl = 'toggle';
    else _ctl = 'tier';
  }
  // 思考强度回填：优先 thinking_level；老数据只有 thinking_mode 时做兼容映射
  let _lv = mp.thinking_level;
  if(!_lv){
    if(mp.thinking_mode === '关闭') _lv = '关闭';
    else if(mp.thinking_mode === '开启') _lv = '开启';   // toggle 语义，不再擅自映射成「中」
    else _lv = '模型默认';
  }
  // ⚠️ 顺序：先 setThinkingControl 会触发一次渲染，再由 setThinkingLevel 覆盖为正确值。
  //    不要反过来（先 level 后 control 会把 level 重置掉 —— 典型的"回填丢失"）。
  setThinkingControl(_ctl);
  setThinkingLevel(_lv);
  // 密钥：已配置 → 默认展示点点且不可编辑修改（保存时也不回传）；未配置 → 可填写
  const k = document.getElementById('f-key');
  const kh = document.getElementById('f-key-hint');
  if(p.api_key_masked){ k.value = '••••••••'; k.disabled = true; if(kh) kh.style.display='inline'; }
  else { k.value = ''; k.disabled = false; if(kh) kh.style.display='none'; }
  onLLMTypeChange();
}
async function saveLLM() {
  const id = document.getElementById('f-edit-llm').value;
  const name = document.getElementById('f-name').value;
  const base_url = document.getElementById('f-url').value;
  const keyInput = document.getElementById('f-key');
  const api_key = keyInput.disabled ? '' : keyInput.value;
  const model_name = document.getElementById('f-model').value;
  const model_type = document.getElementById('f-model-type')?.value || 'chat';
  const is_default = document.getElementById('f-is-default')?.checked ? 1 : 0;
  const context_window = parseInt(document.getElementById('f-ctx').value)||8192;
  const maxtRaw = parseInt(document.getElementById('f-maxt').value);
  const tempRaw = parseFloat(document.getElementById('f-temp').value);
  // 温度 0 是合法值（贪心解码），不能用 || 兜底；仅当留空/NaN/越界时回落默认
  const temperature = (Number.isFinite(tempRaw) && tempRaw >= 0 && tempRaw <= 2) ? tempRaw : 0.3;
  let max_tokens = (Number.isFinite(maxtRaw) && maxtRaw > 0) ? maxtRaw : Math.min(context_window, 8192);
  if(max_tokens > context_window) { toast('输出上限不能超过上下文窗口'); return; }
  // ★ 2026-11-18（R3）：原来**只有**上面这一条校验，而它的判据是错的 ——
  //   `max_tokens` 是「一次响应的输出 token 数」，`context_window` 是「输入+输出的总容量」，
  //   两者量纲不同。实测 provider 1/71/109 配成 112000 / 128000，这条判据照样放行
  //   ⇒ 上游直接 400（`max_tokens 112000 exceeds ...`）。
  //   现在：超过窗口比例上限（与后端 `llm.output_ratio_cap` 同口径，默认 50%）时
  //   **如实警告**，不阻断保存 —— 真正生效的钳制在后端出站口（单一权威，一处管控）。
  const _RATIO_CAP = 0.5;
  if(max_tokens > context_window * _RATIO_CAP){
    const _sug = Math.floor(context_window * _RATIO_CAP);
    toast(`提示：输出上限 ${max_tokens} 已超过窗口的 ${Math.round(_RATIO_CAP*100)}%（约 ${_sug}）。`
        + `多数 chat 模型的真实输出上限更低（常见 8K~32K），超出会被上游拒绝（400）。`
        + `保存后实际发送时会被自动钳到 min(窗口×比例, llm.max_output_tokens)，并打 WARNING 留痕。`, 'warn');
  }
  // 高级设置：TopP（0~1）、TopK（整数 1~100）、思考模式（模型默认/开启/关闭）
  const topPRaw = parseFloat(document.getElementById('f-top-p').value);
  const topP = (Number.isFinite(topPRaw) && topPRaw >= 0 && topPRaw <= 1) ? topPRaw : null;
  const topKRaw = document.getElementById('f-top-k').value.trim();
  let topK = null;
  if(topKRaw !== ''){
    const tk = parseInt(topKRaw);
    if(!Number.isInteger(tk) || tk < 1 || tk > 100){ toast('TopK 需为 1~100 的整数'); return; }
    topK = tk;
  }
  const level = getThinkingLevel();                 // 模型默认 | 开启 | 关闭 | 低 | 中 | 高
  const control = getThinkingControl();             // tier(挡位) | toggle(开关)
  // 2026-11-13：penalty（-2~2，留空 = 不下发该字段）
  //   ⚠️ 与温度同理：0 是合法值，不能用 || 兜底；留空 → parseFloat('') = NaN → null
  const freqRaw = parseFloat(document.getElementById('f-freq-penalty')?.value);
  const freq = (Number.isFinite(freqRaw) && freqRaw >= -2 && freqRaw <= 2) ? freqRaw : null;
  const presRaw = parseFloat(document.getElementById('f-pres-penalty')?.value);
  const pres = (Number.isFinite(presRaw) && presRaw >= -2 && presRaw <= 2) ? presRaw : null;
  // thinking_mode 保持三态写入（**兼容**：后端旧链路仍读它，且历史数据/其他面板依赖该字段）
  // thinking_level 是新字段（后端优先消费），二者由同一选择推导，不会互相矛盾。
  const thinking_mode = level === '关闭' ? '关闭' : (level === '模型默认' ? '模型默认' : '开启');
  const body = {
    name, base_url, api_key, model_name, model_type, context_window, is_default,
    provider_type: document.getElementById('f-ptype').value || 'openai',
    max_tokens, temperature,
    tags: composeTagsFromForm(),
    description: (document.getElementById('f-desc')?.value || '').trim(),
    priority: parseInt(document.getElementById('f-priority').value)||0,
    budget_tokens: parseInt(document.getElementById('f-budget').value)||0,
  };
  if(!name||!base_url||!model_name) { toast('必填'); return; }
  let savedId = id;
  if(id) {
    await api(`/api/llm/providers/${id}`, {method:'PUT', body:JSON.stringify(body)});
  } else {
    const r = await api('/api/llm/providers', {method:'POST', body:JSON.stringify(body)});
    savedId = r.id || '';
  }
  // 高级参数（top_p/top_k/penalty/thinking_mode/thinking_level）落库 model_params
  // ⚠️ PATCH /params 是**整列覆盖**（后端直接存整个 JSON）⇒ 必须把已知键一次带全，
  //    漏一个就会把该键清掉（这正是"同一语义多处各写一份"的典型错位点）。
  if(savedId) await api(`/api/llm/providers/${savedId}/params`, {method:'PATCH', body:JSON.stringify({model_params:{top_p:topP, top_k:topK, frequency_penalty:freq, presence_penalty:pres, thinking_mode, thinking_level:level, thinking_control:control}})});
  closeModal(); toast(id ? '已保存' : '已添加'); loadLLMProviders(); loadHome();
  // 会话入口的模型切换面板与本表同源（都读 /api/llm/providers）⇒ 改完必须同步刷新，
  // 否则"改了描述但入口列表还是旧的"（双份缓存不同步的典型症状）。
  try{ if(typeof loadChatProviders === 'function') loadChatProviders(); }catch(e){}
  // 能力缓存按 model_id 分键，改「模型类型 / 图片理解」不改 id ⇒ 必须显式失效
  try{ if(typeof invalidateUploadCapabilities === 'function') invalidateUploadCapabilities(); }catch(e){}
  try{ if(typeof refreshUploadCapabilityHint === 'function') refreshUploadCapabilityHint(); }catch(e){}
}
// ★ 2026-11-27：模型「测试」= **功能自检**结果展示。
//   旧实现只 toast 一句「连接成功」——用户原话："只确认连接成功，功能是否正常其实无法知道"。
//   现在逐项列出判据 + 实际回显，让"能不能用"可读、可核（后端 llm/probe.py）。
function _probeLevelMark(level){
  return level === 'pass' ? '✅' : (level === 'warn' ? '⚠️' : '❌');
}
function _formatProbeResult(r){
  const lines = [];
  // summary 自带「可用/不可用」结论，别再叠一次（实测会输出「❌ 不可用：不可用（…）」）
  lines.push(r.summary ? `${r.ok ? '✅ ' : '❌ '}${r.summary}` : (r.ok ? '✅ 可用' : '❌ 不可用'));
  if(r.error) lines.push('错误：' + r.error);
  const checks = r.checks || [];
  if(checks.length){
    lines.push('');
    checks.forEach(c => {
      const req = c.required === false ? '（非必需）' : '';
      const lat = c.latency_ms ? ` ${c.latency_ms}ms` : '';
      lines.push(`${_probeLevelMark(c.level)} ${c.name}${req}${lat}`);
      if(c.detail) lines.push('   ' + c.detail);
      if(c.sample) lines.push('   实际返回：' + c.sample);
    });
  }
  if(r.latency_ms) lines.push(`\n总耗时 ${(r.latency_ms/1000).toFixed(1)}s`);
  // 探针本身花了真实 token，但标记 is_probe 不进业务成本口径 —— 如实说明，避免"测试不要钱"的误解
  if(r.provider_id) lines.push('（自检用量已记 is_probe=1，不计入业务成本统计）');
  return lines.join('\n');
}
async function _showProbeResult(title, r){
  await confirmDialog(_formatProbeResult(r || {}), {title, hideCancel: true, okText: '知道了'});
}
async function testLLM(id) {
  toast('正在做功能自检（按模型类型逐项真跑：对话/流式/工具/JSON/向量，约 5~30 秒）…');
  try {
    const r = await api(`/api/llm/providers/${id}/test`, {method:'POST'});
    await _showProbeResult('模型功能自检', r);
  } catch(e) { toast('❌ 自检失败：' + e.message); }
}
// 编辑表单内「测试」：用表单当前配置（名称/URL/Key/模型名）实时功能自检，未保存也可测；
// 编辑模式下表单 Key 为点点占位（已配置不可改）→ 回退用已保存的 provider 配置测试
async function testLLMFromForm() {
  const id = document.getElementById('f-edit-llm').value;
  const name = document.getElementById('f-name').value.trim();
  const base_url = document.getElementById('f-url').value.trim();
  const keyInput = document.getElementById('f-key');
  const api_key = keyInput.disabled ? '' : keyInput.value.trim();
  const model_name = document.getElementById('f-model').value.trim();
  if(!name || !base_url || !model_name) { toast('请先填写必填项：名称 / Base URL / 模型名'); return; }
  toast('正在做功能自检（按模型类型逐项真跑：对话/流式/工具/JSON/向量，约 5~30 秒）…');
  try {
    let r;
    if(id && !api_key) {
      // 编辑模式：Key 未改动（留空/点点占位）→ 用已保存配置测试
      r = await api(`/api/llm/providers/${id}/test`, {method:'POST'});
    } else {
      r = await api('/api/llm/providers/test', {method:'POST', body:JSON.stringify({
        name, base_url, api_key, model_name,
        model_type: document.getElementById('f-model-type')?.value || 'chat',
        tags: (typeof composeTagsFromForm === 'function' ? composeTagsFromForm() : []),
      })});
    }
    await _showProbeResult('模型功能自检（表单配置，未保存也生效）', r);
  } catch(e) { toast('❌ 测试失败：'+e.message); }
}
async function deleteLLM(id) {
  if(!(await confirmDialog(`确认删除该模型？\n删除后不可恢复。`))) return;
  await api(`/api/llm/providers/${id}`, {method:'DELETE'});
  toast('已删除'); loadLLMProviders(); loadHome();
}
// 设为默认开关：开 → PUT is_default=1（后端按 model_type 隔离清旧默认）；关 → PUT is_default=0
async function toggleLLMDefault(id, on) {
  const items = await api('/api/llm/providers');
  const p = items.find(x=>x.id===id);
  if(!p) return;
  await api(`/api/llm/providers/${id}`, {method:'PUT', body:JSON.stringify({
    name:p.name, base_url:p.base_url, api_key:'', model_name:p.model_name,
    model_type:p.model_type||'chat', context_window:p.context_window||8192,
    max_tokens:p.max_tokens||8192, temperature:p.temperature??0.3, is_default: on?1:0,
    tags:p.tags||[], priority:p.priority||0, budget_tokens:p.budget_tokens||0,
    provider_type:p.provider_type||'openai',
  })});
  toast(on ? `已将「${p.name}」设为${p.model_type==='embedding'?'向量':(p.model_type==='multimodal'?'多模态':'对话')}默认模型` : `已取消「${p.name}」的默认标记`);
  loadLLMProviders(); loadHome();
}
// 停用/启用：PATCH status（active|disabled）；停用后不参与调用与智能路由
async function toggleLLMStatus(id, status) {
  const items = await api('/api/llm/providers');
  const p = items.find(x=>x.id===id);
  if(!p) return;
  await api(`/api/llm/providers/${id}/status`, {method:'PATCH', body:JSON.stringify({status})});
  toast(status==='active' ? `已启用「${p.name}」` : `已停用「${p.name}」（不再参与调用/路由）`);
  loadLLMProviders(); loadHome();
}
async function loadRules() {
  const items = await api('/api/studio/rules');
  document.getElementById('rules-table').innerHTML = `<table class="t">
    <tr><th>规则键</th><th>当前值</th><th>说明</th><th>操作</th></tr>` +
    items.map(r=>`<tr>
      <td>${r.rule_key}</td><td><b>${r.rule_value}</b></td><td>${r.description}</td>
      <td><button class="btn sm ghost" onclick="editRule(${r.id},'${r.rule_key}','${r.rule_value}')">编辑</button></td>
    </tr>`).join('') + '</table>';
}
async function editRule(id, key, value) {
  const newVal = await promptDialog({title:'编辑规则', message:`编辑规则 ${key}：`, value});
  if(newVal===null) return;
  await api(`/api/studio/rules/${id}`, {method:'PUT', body:JSON.stringify({value:newVal})});
  toast('规则已更新'); loadRules();
}

// ── 用户与权限 ──
// 右上角账号：当前登录用户（localStorage 模拟登录态）/ 切换账号 / 退出登录
function currentUserId(){ return parseInt(localStorage.getItem('mbse_user_id')||'1',10); }
async function loadCurrentUser(){
  try{
    const users = await api('/api/users');
    const uid = currentUserId();
    const u = users.find(x=>x.id===uid) || users[0] || null;
    if(u){ localStorage.setItem('mbse_user_id', String(u.id)); setCurrentUserUI(u); }
    else showLoggedOutUI();
  }catch(e){ showLoggedOutUI(); }
}
function setCurrentUserUI(u){
  const av = document.getElementById('user-avatar');
  if(av) av.textContent = (u.display_name||'?').slice(0,1);
  const nm = document.getElementById('user-name');
  if(nm) nm.textContent = u.display_name || '未登录';
  const head = document.getElementById('user-menu-head');
  if(head) head.innerHTML = `<b>${esc(u.display_name)}</b><br><small>${esc(u.role_name||'未分配角色')}${u.department?' · '+esc(u.department):''}</small>`;
  const ua = document.getElementById('ufoot-avatar');
  if(ua) ua.textContent = (u.display_name||'?').slice(0,1);
  const un = document.getElementById('ufoot-name');
  if(un) un.textContent = u.display_name || '';
  const ur = document.getElementById('ufoot-role');
  if(ur) ur.textContent = u.role_name || '未分配角色';
  const ud = document.getElementById('ufoot-dept');
  if(ud) ud.textContent = u.department || '';
}
function showLoggedOutUI(){
  const av = document.getElementById('user-avatar');
  if(av) av.textContent = '登';
  const nm = document.getElementById('user-name');
  if(nm) nm.textContent = '未登录';
  const head = document.getElementById('user-menu-head');
  if(head) head.innerHTML = '<b>未登录</b><br><small>点击下方选择账号登录</small>';
  const ua = document.getElementById('ufoot-avatar');
  if(ua) ua.textContent = '登';
  const un = document.getElementById('ufoot-name');
  if(un) un.textContent = '未登录';
  const ur = document.getElementById('ufoot-role');
  if(ur) ur.textContent = '-';
  const ud = document.getElementById('ufoot-dept');
  if(ud) ud.textContent = '-';
}
function toggleUserMenu(ev){
  // 2026-09-04 v3：账号弹窗 fixed 定位，按 user-chip 位置计算，避免被 gnav overflow 裁剪左边框
  if(ev) ev.stopPropagation();
  const m = document.getElementById('user-menu');
  const chip = document.getElementById('user-chip');
  if(!m || !chip) return;
  const willOpen = !m.classList.contains('open');
  closeUserMenu();
  if(willOpen){
    const r = chip.getBoundingClientRect();
    m.style.left = 'auto'; m.style.right = 'auto'; m.style.bottom = 'auto'; m.style.top = 'auto';
    m.classList.add('open');
    m.style.left = Math.max(6, r.left) + 'px';
    const cr = chip.getBoundingClientRect();   // 重新取值（菜单打开不影响 chip）
    m.style.top = (cr.top - m.offsetHeight - 8) + 'px';
    setTimeout(()=>document.addEventListener('click', closeUserMenuOnce, {once:true}), 0);
  }
}
function closeUserMenu(){
  const m=document.getElementById('user-menu'); if(m) m.classList.remove('open');
}
function closeUserMenuOnce(){ closeUserMenu(); }
async function switchAccount(){
  /* 2026-09-23：统一身份认证后「切换账号」= 回登录页重新认证（体验模式输入显示名即换号；
     SSO 模式换 IAM 账号）。原实现为模拟登录弹窗（点本地用户即切号，绕过会话体系），已废弃。 */
  closeUserMenuOnce();
  location.href = '/static/login.html';
}
