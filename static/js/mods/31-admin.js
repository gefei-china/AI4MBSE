/* 管理：用户 / 角色 / 权限 / 审计 / 运维
 * 由 static/index.html 巨型 inline script 机械切分而来
 * 原行号 20185-20909  ·  全局作用域（非 module），内联 onclick 依赖全局函数名
 */
function setCurrentUser(id){
  localStorage.setItem('mbse_user_id', String(id));
  closePanel();
  loadCurrentUser();
  toast('已切换账号');
}
function logoutUser(){
  /* 2026-09-23：接入真实会话登出 —— 原仅删 mbse_user_id 后弹「选择账号」模拟弹窗，
     未调 /api/auth/logout（服务端会话仍在）、不清 mbse_session。loginEntryClick（01-core.js）
     已实现完整登出链：服务端删会话 + IAM 全局登出 + 清态 + 跳登录页。 */
  loginEntryClick();
}
function loadURTab(id) {
  if(id==='ur-a') loadUsers();
  if(id==='ur-b') loadRoles();
  if(id==='ur-c') loadPermPanel();
  if(id==='ur-d') loadDepartments();
}
// ── 全局状态：用户/角色缓存 + 分页 + 弹窗编辑模式 ──
let UR_USERS=[], UR_ROLES=[], UR_PERM_DOMAINS=[], UR_DEPTS=[];
const UR_PAGE={users:1, roles:1, depts:1};
let UR_SIZE={users:15, roles:15, depts:15};
let _urEdit={mode:null,id:null};   // mode: 'user'|'role'；id=null 表示新增
let _permDirty=false;

function renderPager(kind,total,pages){
  const el=document.getElementById(kind+'-pager');
  if(!el) return;
  const refresh=()=>{ if(kind==='users') renderUsers(); else if(kind==='roles') renderRoles(); else renderDepartments(); };
  renderPagerBar({
    el, total, page:UR_PAGE[kind], size:UR_SIZE[kind],
    onPage:p=>{ UR_PAGE[kind]=p; refresh(); },
    onSize:s=>{ UR_SIZE[kind]=s; UR_PAGE[kind]=1; refresh(); }
  });
}

async function loadUsers() {
  try{ UR_USERS = await api('/api/users'); renderUsers(); }
  catch(e){ toast('加载用户失败'); }
}
function renderUsers() {
  const kw=(document.getElementById('user-search')?.value||'').trim().toLowerCase();
  const rfilter=document.getElementById('user-role-filter')?.value||'';
  let list=UR_USERS;
  if(kw) list=list.filter(u=>(u.display_name||'').toLowerCase().includes(kw)||(u.username||'').toLowerCase().includes(kw)||(u.department||'').toLowerCase().includes(kw));
  if(rfilter==='with') list=list.filter(u=>(u.role_name||'').trim());
  if(rfilter==='none') list=list.filter(u=>!(u.role_name||'').trim());
  const total=list.length, pages=Math.max(1,Math.ceil(total/UR_SIZE.users));
  if(UR_PAGE.users>pages) UR_PAGE.users=pages;
  const items=list.slice((UR_PAGE.users-1)*UR_SIZE.users, UR_PAGE.users*UR_SIZE.users);
  const cur=currentUserId();
  document.getElementById('user-table').innerHTML=`<table class="t">
    <tr><th>用户</th><th>部门</th><th>角色</th><th>工作空间</th><th>来源</th><th>状态</th><th>操作</th></tr>`+
    (items.length?items.map(u=>`<tr>
      <td><b>${esc(u.display_name)}</b><br><small style="color:var(--mut);">@${esc(u.username)}</small></td>
      <td>${esc(u.department||'-')}</td>
      <td><span class="st b">${esc(u.role_name||'-')}（${esc(u.role_type||'-')}）</span></td>
      <td>${esc(u.workspace||'-')}</td>
      <td>${esc(u.source||'-')}</td>
      <td><span class="st ${u.status==='active'?'ok':'g'}">${u.status==='active'?'启用':'停用'}</span></td>
      <td style="white-space:nowrap;">
        <button class="btn sm ghost" onclick="editUser(${u.id})">编辑</button>
        <button class="btn sm ghost" onclick="toggleUserStatus(${u.id})">${u.status==='active'?'停用':'启用'}</button>
        ${u.id===cur?'<span class="st g">当前</span>':`<button class="btn sm red" onclick="deleteUser(${u.id})">删除</button>`}
      </td>
    </tr>`).join(''):'<tr><td colspan="7" style="text-align:center;color:var(--mut);padding:16px;">无匹配用户</td></tr>')+
  '</table>';
  renderPager('users',total,pages);
}
async function loadRoleOptions() {
  if(!UR_ROLES.length) { try{ UR_ROLES = await api('/api/roles'); }catch(e){ return; } }
  const sel=document.getElementById('f-role');
  if(sel) sel.innerHTML='<option value="">未分配</option>'+UR_ROLES.map(r=>`<option value="${escA(r.id)}">${esc(r.name)}</option>`).join('');
}
function editUser(id){
  const u=UR_USERS.find(x=>x.id===id); if(!u) return;
  showModal('user');                       // 规则经验：先渲染表单再填充
  document.getElementById('user-form-title').textContent='编辑用户';
  const un=document.getElementById('f-username');
  un.value=u.username; un.disabled=true;
  document.getElementById('f-display').value=u.display_name||'';
  document.getElementById('f-ws').value=u.workspace||'';
  document.getElementById('f-status').value=u.status||'active';
  _urEdit={mode:'user',id:u.id};
  loadDepartmentOptions(u.department||'');   // 部门下拉：受控词表
  loadRoleOptions().then(()=>{ document.getElementById('f-role').value=(u.role_id??''); });
}
async function saveUser() {
  const username=(document.getElementById('f-username').value||'').trim();
  const display_name=(document.getElementById('f-display').value||'').trim();
  const department=(document.getElementById('f-dept').value||'').trim();
  const role_id=parseInt(document.getElementById('f-role').value)||null;
  const workspace=(document.getElementById('f-ws').value||'').trim();
  const status=document.getElementById('f-status').value||'active';
  if(!username||!display_name){ toast('用户名和显示名必填'); return; }
  const payload={username,display_name,department,role_id,workspace,status};
  try{
    let r;
    if(_urEdit.mode==='user'&&_urEdit.id){
      r=await api('/api/users/'+_urEdit.id,{method:'PUT',body:JSON.stringify(payload)});
      if(r.error){ toast(r.error); return; }
      toast('用户已更新');
    }else{
      r=await api('/api/users',{method:'POST',body:JSON.stringify(payload)});
      if(r.error){ toast(r.error); return; }
      toast('用户已创建');
    }
    closeModal(); _urEdit={mode:null,id:null};
    await loadUsers();
  }catch(e){ toast('保存失败'); }
}
async function toggleUserStatus(id){
  const u=UR_USERS.find(x=>x.id===id); if(!u) return;
  const next=u.status==='active'?'disabled':'active';
  const r=await api(`/api/users/${id}/status`,{method:'PATCH',body:JSON.stringify({status:next})});
  if(r.error){ toast(r.error); return; }
  toast(next==='disabled'?'已停用':'已启用'); await loadUsers();
}
async function deleteUser(id){
  const u=UR_USERS.find(x=>x.id===id);
  if(!(await confirmDialog(`确认删除用户「${u?u.display_name:''}」？\n删除后不可恢复。`))) return;
  const r=await api('/api/users/'+id,{method:'DELETE'});
  if(r.error){ toast(r.error); return; }
  toast('用户已删除'); await loadUsers();
}
// 清理无角色用户（2026-09-01）：批量删除未分配角色用户；跳过当前用户与内置种子账号
async function cleanNoRoleUsers(){
  const cur=currentUserId();
  const protect=new Set(['admin','wang','li','chen']);   // 内置种子账号保护（避免误删系统账号）
  const noRole=UR_USERS.filter(u=>!(u.role_name||'').trim());
  const targets=noRole.filter(u=>u.id!==cur && !protect.has(u.username));
  if(!targets.length){ toast('没有可清理的无角色用户'); return; }
  const names=targets.slice(0,8).map(u=>u.display_name||u.username).join('、')+(targets.length>8?' 等':'');
  if(!(await confirmDialog(`将删除 ${targets.length} 个未分配角色的用户（已跳过当前用户与内置账号）：\n${names}\n\n删除后不可恢复，确定继续？`))) return;
  let ok=0, fail=0;
  for(const u of targets){
    const r=await api('/api/users/'+u.id,{method:'DELETE'});
    if(r.error){ fail++; } else { ok++; }
  }
  toast(`清理完成：删除 ${ok} 个${fail?'，失败 '+fail+' 个（请逐个处理）':''}`);
  await loadUsers();
}

// ── 部门设置（受控词表：用户表单部门下拉 + 部门管理）──
async function loadDepartments() {
  try{ UR_DEPTS = await api('/api/departments'); renderDepartments(); }
  catch(e){ toast('加载部门失败'); }
}
function renderDepartments() {
  const total=UR_DEPTS.length, pages=Math.max(1,Math.ceil(total/UR_SIZE.depts));
  if(UR_PAGE.depts>pages) UR_PAGE.depts=pages;
  const items=UR_DEPTS.slice((UR_PAGE.depts-1)*UR_SIZE.depts, UR_PAGE.depts*UR_SIZE.depts);
  document.getElementById('dept-table').innerHTML=`<table class="t">
    <tr><th>部门名称</th><th>描述</th><th>排序</th><th>使用人数</th><th>状态</th><th>操作</th></tr>`+
    (items.length?items.map(d=>`<tr>
      <td><b>${esc(d.name)}</b></td>
      <td><small style="color:var(--mut);">${esc(d.description||'-')}</small></td>
      <td>${d.sort_order||0}</td>
      <td><span class="st ${d.user_count>0?'ok':'g'}">${d.user_count}</span></td>
      <td><span class="st ${d.status==='active'?'ok':'g'}">${d.status==='active'?'启用':'停用'}</span></td>
      <td style="white-space:nowrap;">
        <button class="btn sm ghost" onclick="editDepartment(${d.id})">编辑</button>
        <button class="btn sm ghost" onclick="toggleDeptStatus(${d.id})">${d.status==='active'?'停用':'启用'}</button>
        <button class="btn sm red" onclick="deleteDepartment(${d.id})">删除</button>
      </td>
    </tr>`).join(''):'<tr><td colspan="6" style="text-align:center;color:var(--mut);padding:16px;">暂无部门，点击右上角「＋ 新增部门」创建</td></tr>')+
  '</table>';
  renderPager('depts',total,pages);
}
async function loadDepartmentOptions(selected) {
  // 用户表单「部门」下拉：受控词表（含当前用户归属但不在表中的历史值兜底）
  let list;
  try{ list = await api('/api/departments'); UR_DEPTS = list; }
  catch(e){ list = UR_DEPTS; }
  const sel=document.getElementById('f-dept');
  if(!sel) return;
  let html='<option value="">未分配</option>';
  (list||[]).filter(d=>d.status==='active').forEach(d=>{
    html+=`<option value="${escA(d.name)}">${esc(d.name)}</option>`;
  });
  if(selected && !(list||[]).some(d=>d.name===selected)) html+=`<option value="${escA(selected)}">${esc(selected)}（历史）</option>`;
  sel.innerHTML=html;
  sel.value=selected||'';
}
function editDepartment(id){
  const d=UR_DEPTS.find(x=>x.id===id); if(!d) return;
  showModal('department');
  document.getElementById('dept-form-title').textContent='编辑部门';
  document.getElementById('f-dname').value=d.name||'';
  document.getElementById('f-ddesc').value=d.description||'';
  document.getElementById('f-dorder').value=d.sort_order||0;
  document.getElementById('f-dstatus').value=d.status||'active';
  _urEdit={mode:'department',id:d.id};
}
async function saveDepartment() {
  const name=(document.getElementById('f-dname').value||'').trim();
  const description=(document.getElementById('f-ddesc').value||'').trim();
  const sort_order=parseInt(document.getElementById('f-dorder').value)||0;
  const status=document.getElementById('f-dstatus').value||'active';
  if(!name){ toast('部门名称必填'); return; }
  try{
    let r;
    if(_urEdit.mode==='department'&&_urEdit.id){
      r=await api('/api/departments/'+_urEdit.id,{method:'PUT',body:JSON.stringify({name,description,sort_order,status})});
      if(r.error){ toast(r.error); return; }
      toast('部门已更新');
    }else{
      r=await api('/api/departments',{method:'POST',body:JSON.stringify({name,description,sort_order,status})});
      if(r.error){ toast(r.error); return; }
      toast('部门已创建');
    }
    closeModal(); _urEdit={mode:null,id:null};
    await loadDepartments();
    await loadUsers();   // 部门改名同步后刷新用户列表
  }catch(e){ toast('保存失败'); }
}
async function toggleDeptStatus(id){
  const d=UR_DEPTS.find(x=>x.id===id); if(!d) return;
  const next=d.status==='active'?'disabled':'active';
  const r=await api('/api/departments/'+id,{method:'PUT',body:JSON.stringify({name:d.name,description:d.description||'',sort_order:d.sort_order||0,status:next})});
  if(r.error){ toast(r.error); return; }
  toast(next==='disabled'?'已停用':'已启用'); await loadDepartments();
}
async function deleteDepartment(id){
  const d=UR_DEPTS.find(x=>x.id===id);
  if(!(await confirmDialog(`确认删除部门「${d?d.name:''}」？\n部门下有用户时不可删除。`))) return;
  const r=await api('/api/departments/'+id,{method:'DELETE'});
  if(r.error){ toast(r.error); return; }
  toast('部门已删除'); await loadDepartments();
}

async function loadRoles() {
  try{ UR_ROLES = await api('/api/roles'); renderRoles(); }
  catch(e){ toast('加载角色失败'); }
}
function renderRoles() {
  const kw=(document.getElementById('role-search')?.value||'').trim().toLowerCase();
  let list=UR_ROLES;
  if(kw) list=list.filter(r=>(r.name||'').toLowerCase().includes(kw)||(r.description||'').toLowerCase().includes(kw));
  const total=list.length, pages=Math.max(1,Math.ceil(total/UR_SIZE.roles));
  if(UR_PAGE.roles>pages) UR_PAGE.roles=pages;
  const items=list.slice((UR_PAGE.roles-1)*UR_SIZE.roles, UR_PAGE.roles*UR_SIZE.roles);
  document.getElementById('role-table').innerHTML=`<table class="t">
    <tr><th>角色名</th><th>类型</th><th>人数</th><th>操作</th></tr>`+
    (items.length?items.map(r=>`<tr>
      <td><b>${esc(r.name)}</b>${r.description?'<br><small style="color:var(--mut);">'+esc(r.description)+'</small>':''}</td>
      <td><span class="st b">${r.type==='preset'?'预置':'自定义'}</span></td>
      <td>${r.user_count}</td>
      <td style="white-space:nowrap;">
        <button class="btn sm ghost" onclick="editRole(${r.id})">编辑</button>
        <button class="btn sm ghost" onclick="copyRole(${r.id})">复制</button>
        <button class="btn sm ghost" onclick="editPerms(${r.id})">权限</button>
        ${r.type!=='preset'?`<button class="btn sm red" onclick="deleteRole(${r.id})">删除</button>`:'<span class="st g">预置</span>'}
      </td>
    </tr>`).join(''):'<tr><td colspan="4" style="text-align:center;color:var(--mut);padding:16px;">无匹配角色</td></tr>')+
  '</table>';
  renderPager('roles',total,pages);
}
function editRole(id){
  const role=UR_ROLES.find(r=>r.id===id); if(!role) return;
  if(role.type==='preset'){ toast('预置角色不可修改，请先复制为新角色'); return; }
  showModal('role');
  document.getElementById('role-form-title').textContent='编辑角色';
  document.getElementById('f-name').value=role.name;
  document.getElementById('f-desc').value=role.description||'';
  _urEdit={mode:'role',id:role.id};
}
function copyRole(id){
  const role=UR_ROLES.find(r=>r.id===id); if(!role) return;
  showModal('role');
  document.getElementById('role-form-title').textContent='复制角色（另存为新角色）';
  document.getElementById('f-name').value=role.name+' 副本';
  document.getElementById('f-desc').value=role.description||'';
  window._copyPerms=_safePerms(role.permissions);   // 继承源角色权限（坏 JSON 不炸复制流程）
  _urEdit={mode:'role',id:null};
}
async function saveRole() {
  const name=(document.getElementById('f-name').value||'').trim();
  const description=(document.getElementById('f-desc').value||'').trim();
  if(!name){ toast('角色名必填'); return; }
  const perms=window._copyPerms||{};
  window._copyPerms=null;
  try{
    let r;
    if(_urEdit.mode==='role'&&_urEdit.id){
      r=await api('/api/roles/'+_urEdit.id,{method:'PUT',body:JSON.stringify({name,description,permissions:perms})});
      if(r.error){ toast(r.error); return; }
      toast('角色已更新');
    }else{
      r=await api('/api/roles',{method:'POST',body:JSON.stringify({name,description,permissions:perms})});
      if(r.error){ toast(r.error); return; }
      toast('角色已创建');
    }
    closeModal(); _urEdit={mode:null,id:null};
    await loadRoles();
  }catch(e){ toast('保存失败'); }
}
async function deleteRole(id) {
  const role=UR_ROLES.find(r=>r.id===id);
  if(!(await confirmDialog(`确认删除角色「${role?role.name:''}」？\n删除后不可恢复。`))) return;
  const r=await api('/api/roles/'+id,{method:'DELETE'});
  if(r.error){ toast(r.error); return; }
  toast('已删除'); await loadRoles();
}
async function editPerms(id) {
  // 角色列表「权限」→ 直接进入权限配置 Tab 并选中该角色（可编辑矩阵；预置角色只读有提示）
  const tabEl=[...document.querySelectorAll('[data-tabgrp="ur"]')].find(t=>(t.getAttribute('onclick')||'').includes("'ur-c'"));
  if(tabEl) tab(tabEl,'ur','ur-c');          // 切换 tab（loadURTab 会触发 loadPermPanel 异步填充下拉）
  const sel=document.getElementById('perm-role');
  if(!sel) return;
  // 首次进入时下拉 options 尚未填充（loadPermPanel 异步），轮询等待就绪后再选中目标角色
  const t0=Date.now();
  while(!sel.options.length && Date.now()-t0<3000) await new Promise(r=>setTimeout(r,50));
  if(UR_ROLES.some(r=>r.id===id)){ sel.value=id; }
  renderPermMatrix();
}

// ── 权限配置矩阵（FR-UI-7 可配置落地）──
async function loadPermPanel(){
  try{
    const [roles, dom] = await Promise.all([api('/api/roles'), api('/api/permissions/domains')]);
    UR_ROLES=roles; UR_PERM_DOMAINS=(dom&&dom.domains)||[];
    fillPermRoleSelect();
  }catch(e){ toast('加载权限配置失败'); }
}
function fillPermRoleSelect(){
  const sel=document.getElementById('perm-role');
  if(!sel) return;
  const cur=sel.value?parseInt(sel.value):null;
  sel.innerHTML=UR_ROLES.map(r=>`<option value="${r.id}">${esc(r.name)}${r.type==='preset'?'（预置）':''}</option>`).join('');
  if(cur&&UR_ROLES.some(r=>r.id===cur)) sel.value=cur;
  renderPermMatrix();
}
function currentPermRole(){
  const sel=document.getElementById('perm-role');
  if(!sel||!sel.value) return null;
  return UR_ROLES.find(r=>r.id===parseInt(sel.value))||null;
}
/* 角色权限 JSON 来自库/接口：可能为空串、坏 JSON，或某个域的值不是数组（历史脏数据）。
   旧实现直接 JSON.parse + checked.includes() ⇒ 一条坏数据就让整张矩阵渲染中断（白屏）。 */
function _safePerms(json){
  let o = null;
  try{ o = (typeof json === 'string' ? JSON.parse(json || '{}') : json); }catch(e){ o = null; }
  return (o && typeof o === 'object' && !Array.isArray(o)) ? o : {};
}
function renderPermMatrix(){
  const el=document.getElementById('perm-matrix');
  const role=currentPermRole();
  if(!role){ el.innerHTML='<div class="note">暂无角色，请先到「角色管理」创建角色</div>'; return; }
  const readonly=role.type==='preset';
  const perms=_safePerms(role.permissions);
  // 面板头徽章同步（角色状态一目了然，替代冗余顶部行）
  const badge=document.getElementById('perm-role-badge');
  if(badge) badge.innerHTML=`<span class="st ${readonly?'b':'ok'}">${readonly?'🔒 预置 · 只读（复制为新角色后可编辑）':'✓ 自定义 · 可编辑'}</span>`;
  let html=readonly?'<div class="note" style="margin-bottom:8px;">预置角色只读：请先在角色列表「复制」为新角色后再编辑权限。</div>':'';
  if(!UR_PERM_DOMAINS.length){ el.innerHTML=html+'<div class="loading">权限定义加载中…</div>'; return; }
  html+=`<table class="t"><tr><th>功能域</th><th>操作权限</th></tr>`;
  for(const dom of UR_PERM_DOMAINS){
    const checked=Array.isArray(perms[dom.key]) ? perms[dom.key] : [];
    html+=`<tr><td style="white-space:nowrap;"><b>${esc(dom.label)}</b><br><small style="color:var(--mut);">${esc(dom.key)}</small></td>
      <td>${dom.ops.map(o=>`<label style="display:inline-flex;align-items:center;gap:4px;margin:2px 12px 2px 0;font-size:13.5px;${readonly?'color:var(--mut);':''}"><input type="checkbox" data-dom="${escA(dom.key)}" data-op="${escA(o.key)}" ${checked.includes(o.key)?'checked':''} ${readonly?'disabled':''} onchange="onPermChange()"> ${esc(o.label)}</label>`).join('')}</td></tr>`;
  }
  html+='</table>';
  el.innerHTML=html;
  _permDirty=false;
}
function onPermChange(){ _permDirty=true; }
function resetPermMatrix(){ renderPermMatrix(); }   // 从已保存 role.permissions 重新渲染 = 还原
// ── 权限域管理（2026-09-01 权限域表化：openPermDomainMgr 面板，内置种子域受保护）──
async function openPermDomainMgr(){
  openPanel('⚙️ 权限域管理', '<div id="perm-dom-mgr" style="font-size:13.5px;"><div class="loading">加载中…</div></div>');
  await permDomMgrLoad();
}
async function permDomMgrLoad(){
  const d = await api('/api/permissions/domains').catch(()=>null);
  const doms = (d&&d.domains)||[];
  UR_PERM_DOMAINS = doms;
  const el = document.getElementById('perm-dom-mgr');
  if(!el) return;
  let h = '<div class="note" style="margin-bottom:8px;">🛡 内置种子域/操作项受保护不可删除；自定义域可增删（删除前校验角色引用）。变更后权限矩阵自动生效。</div>';
  h += '<div style="margin-bottom:10px;display:flex;gap:6px;align-items:center;flex-wrap:wrap;background:var(--bg2, #fafafa);padding:8px;border-radius:8px;">';
  h += '<b style="color:var(--blue-d);">＋ 新增域</b>';
  h += '<input id="pdm-key" placeholder="域键 kb_publish" style="width:130px;border:1px solid var(--line);border-radius:6px;padding:4px;font-size:13.5px;">';
  h += '<input id="pdm-label" placeholder="显示名" style="width:100px;border:1px solid var(--line);border-radius:6px;padding:4px;font-size:13.5px;">';
  h += '<button class="btn sm" onclick="permDomAdd()">创建</button></div>';
  h += '<div style="max-height:46vh;overflow:auto;">';
  h += doms.map(d=>{
    const ops = (d.ops||[]).map(o=>
      `<span style="display:inline-flex;align-items:center;gap:3px;background:var(--bg2,#f5f5f5);border:1px solid var(--line);border-radius:12px;padding:1px 8px;margin:2px;font-size:12.5px;">
         ${esc(o.label)}<small style="color:var(--mut);">(${esc(o.key)})</small>
         ${o.builtin?'':`<a style="color:var(--red);cursor:pointer;" title="删除操作项" onclick="permOpDel('${escQ(d.key)}','${escQ(o.key)}')">✕</a>`}
       </span>`).join('');
    const addOp = `<span style="display:inline-flex;gap:3px;margin:2px;"><input id="pop-${escQ(d.key)}" placeholder="操作key" style="width:86px;border:1px solid var(--line);border-radius:6px;padding:2px 4px;font-size:12.5px;"><input id="popl-${escQ(d.key)}" placeholder="显示名" style="width:64px;border:1px solid var(--line);border-radius:6px;padding:2px 4px;font-size:12.5px;"><button class="btn sm ghost" style="padding:1px 8px;" onclick="permOpAdd('${escQ(d.key)}')">＋</button></span>`;
    return `<div style="border:1px solid var(--line);border-radius:8px;padding:8px;margin-bottom:8px;">
      <div style="display:flex;align-items:center;gap:6px;">
        <b>${esc(d.label)}</b><small style="color:var(--mut);">${esc(d.key)}</small>
        ${d.builtin?'<span class="st b">🛡 内置</span>':`<button class="btn sm red" onclick="permDomDel('${escQ(d.key)}')">🗑 删域</button>`}
      </div>
      <div style="margin-top:6px;display:flex;flex-wrap:wrap;gap:2px;align-items:center;">${ops}${addOp}</div>
    </div>`;
  }).join('');
  h += '</div>';
  el.innerHTML = h;
}
async function permDomAdd(){
  const key = document.getElementById('pdm-key').value.trim();
  const label = document.getElementById('pdm-label').value.trim();
  if(!key || !label){ toast('请填写域键与显示名'); return; }
  const r = await api('/api/permissions/domains', {method:'POST', body:JSON.stringify({key, label, ops:[]})});
  if(r.error){ toast(r.error); return; }
  toast('权限域已创建');
  await permDomMgrLoad(); renderPermMatrix();
}
async function permDomDel(key){
  if(!confirm(`确认删除权限域「${key}」？相关操作项将一并删除`)) return;
  const r = await api('/api/permissions/domains/'+key, {method:'DELETE'});
  if(r.error){ toast(r.error); return; }
  toast('权限域已删除');
  await permDomMgrLoad(); renderPermMatrix();
}
async function permOpAdd(dkey){
  const k = document.getElementById('pop-'+dkey).value.trim();
  const l = document.getElementById('popl-'+dkey).value.trim();
  if(!k || !l){ toast('请填写操作键与显示名'); return; }
  const r = await api(`/api/permissions/domains/${dkey}/ops`, {method:'POST', body:JSON.stringify({key:k, label:l})});
  if(r.error){ toast(r.error); return; }
  toast('操作项已添加');
  await permDomMgrLoad(); renderPermMatrix();
}
async function permOpDel(dkey, opkey){
  if(!confirm(`确认删除操作项「${opkey}」？`)) return;
  const r = await api(`/api/permissions/domains/${dkey}/ops/${opkey}`, {method:'DELETE'});
  if(r.error){ toast(r.error); return; }
  toast('操作项已删除');
  await permDomMgrLoad(); renderPermMatrix();
}
async function savePerms(){
  const role=currentPermRole();
  if(!role){ toast('请先选择角色'); return; }
  if(role.type==='preset'){ toast('预置角色只读，请先复制为新角色'); return; }
  if(!_permDirty){ toast('权限未变更'); return; }
  const perms={};
  document.querySelectorAll('#perm-matrix input[data-dom]').forEach(cb=>{
    if(cb.checked){ const d=cb.getAttribute('data-dom'); (perms[d]=perms[d]||[]).push(cb.getAttribute('data-op')); }
  });
  const r=await api('/api/roles/'+role.id,{method:'PUT',body:JSON.stringify({name:role.name,description:role.description||'',permissions:perms})});
  if(r.error){ toast(r.error); return; }
  role.permissions=JSON.stringify(perms);
  _permDirty=false;
  toast('权限已保存');
  renderPermMatrix();
}

// ── 审计 ──
async function loadAudit() {
  const searchEl = document.getElementById('audit-search');
  const search = searchEl ? searchEl.value : '';
  const statsEl = document.getElementById('audit-stats');
  const tableEl = document.getElementById('audit-table');
  const d = await api(`/api/audit?limit=200${search?'&search='+encodeURIComponent(search):''}`);
  // 2026-10-03 根修：后端挂权限门后，无权限时回包是 {error:'无权限…'}（无 logs/stats）。
  //   原实现直接读 d.stats.today_llm → TypeError → 页面永远停在「加载中…」，表现为「审计日志打不开」。
  //   权限口径可能随时收紧，故前端一律先判错再渲染，不允许把页面卡在加载态。
  if(!d || d.error || !d.stats){
    const msg = (d && d.error) ? d.error : '审计数据暂不可用';
    if(statsEl) statsEl.innerHTML = '';
    if(tableEl) tableEl.innerHTML =
      `<div class="mut" style="padding:16px;font-size:13.5px;">⚠ ${esc(msg)}<br>
       <span style="color:var(--mut);">需要 admin:audit_view 或 audit:view 权限（当前角色未授予时请联系系统管理员）。</span></div>`;
    return;
  }
  const logs = Array.isArray(d.logs) ? d.logs : [];
  statsEl.innerHTML = `
    <div class="kpi"><div class="n">${d.stats.today_llm}</div><div class="l">今日 LLM 交互</div></div>
    <div class="kpi"><div class="n">${d.stats.today_upload}</div><div class="l">今日上传</div></div>
    <div class="kpi"><div class="n" style="color:var(--amb);">${d.stats.blocked}</div><div class="l">越权拦截</div></div>`;
  tableEl.innerHTML = logs.length ? `<table class="t">
    <tr><th>时间</th><th>用户</th><th>事件</th><th>详情</th><th>结果</th></tr>` +
    logs.map(l=>`<tr>
      <td>${(l.created_at||'').slice(0,19)}</td><td>${esc(l.user_name||'')}</td>
      <td><span class="st b">${esc(l.event_type||'')}</span></td><td>${esc(l.detail||'')}</td>
      <td><span class="st ${l.result==='success'?'ok':l.result==='blocked'?'r':'w'}">${esc(l.result||'')}</span></td>
    </tr>`).join('') + '</table>'
    : '<div class="mut" style="padding:16px;font-size:13.5px;">暂无审计记录</div>';
}

// ── 统一监控平台（D12） ──
async function loadOps() {
  // 事件驱动面板（2026-11-01，52-events.js）：**放在监控主数据之前**加载，
  // 且独立 try/catch —— 事件接口挂了不能拖垮监控页（与 UX 面板同思路）。
  try{ if(typeof loadEventPanel === 'function') loadEventPanel(); }catch(_){ }
  // 静默兜底台账（2026-11-25 P0）：全局视角的降级排行，独立接口独立降级 ——
  // 台账挂了不能拖垮监控主数据（与上面事件面板同一纪律）。
  try{ if(typeof loadDegradePanel === 'function') loadDegradePanel(); }catch(_){ }
  // UX规范§11（2026-10-03）：UX 指标第三路并行拉取，失败只降级不拖垮监控主数据
  const [d, m, ux] = await Promise.all([api('/api/monitor/dashboard?days=7'), api('/api/ops/metrics'),
    api('/api/ux-metrics/summary?days=7').catch(()=>null)]);
  // UX 交互指标面板：复用 29-flow.js 的 uxMetricsHtml（全局作用域；放在 ok 判定之前，UX 独立于监控接口可用性）
  const uxEl = document.getElementById('ops-ux');
  if(uxEl) uxEl.innerHTML = (ux && typeof uxMetricsHtml === 'function') ? uxMetricsHtml(ux)
    : '<div class="mut" style="padding:10px;font-size:13.5px;">UX 指标暂不可用</div>';
  const ok = d.runs && d.llm && d.trend;
  if(!ok){ document.getElementById('ops-kpis').innerHTML = '<div class="mut">监控接口不可用</div>'; return; }
  // KPI 四卡：真实聚合（成功率/平均耗时/LLM Mock率/开放告警）
  document.getElementById('ops-kpis').innerHTML = `
    <div class="kpi"><div class="n" style="color:${d.runs.total?((d.runs.success_rate<100)?'var(--amb)':'var(--grn)'):'var(--mut)'};">${d.runs.success_rate}<span style="font-size:14.5px;">%</span></div><div class="l">运行成功率 <span class="st ${d.runs.total?((d.runs.failed>0)?'w':'ok'):'g'}">${d.runs.total} 次 / ${d.runs.failed} 失败</span></div></div>
    <div class="kpi"><div class="n">${d.runs.avg_latency_ms}<span style="font-size:14.5px;">ms</span></div><div class="l">平均耗时 <span class="st b">近 7 天</span></div></div>
    <div class="kpi"><div class="n" style="color:${d.llm.calls?((d.llm.mock_rate>50)?'var(--amb)':'var(--grn)'):'var(--mut)'};">${d.llm.mock_rate}<span style="font-size:14.5px;">%</span></div><div class="l">LLM Mock 率 <span class="st g">${d.llm.calls} 次调用 / ${d.llm.total_tokens} Tokens</span></div></div>
    ${renderProbeSplit(d.llm)}
    <div class="kpi" style="cursor:pointer;" onclick="loadOpsAlerts()"><div class="n" style="color:${d.open_alerts>0?'var(--red)':'var(--grn)'};">${d.open_alerts}</div><div class="l">开放告警 <span class="st ${d.open_alerts>0?'r':'ok'}">${d.subs_active} 订阅活跃</span></div></div>`;
  document.getElementById('ops-alert-badge').textContent = `${d.open_alerts} 开放`;
  // 趋势 SVG（柱=运行数，折线=平均耗时）
  document.getElementById('ops-trend').innerHTML = renderOpsTrend(d.trend);
  // 节点耗时分布
  document.getElementById('ops-node-stats').innerHTML = renderOpsNodeStats(d.node_stats);
  // 最近告警
  renderOpsAlerts(d.recent_alerts);
  // 会话级监控（2026-10-18 v2 方案）：异常会话列表并行加载，失败只降级不拖垮监控主数据
  try{ loadOpsSessions(); }catch(e){}
  // 平台能力总览（2026-10-18 v2 方案收口）：四层健康度，同样 fire-and-forget 降级
  try{ loadOpsCapability(d); }catch(e){}
  // 资产长尾治理（2026-10-18 P0-1）：agents/skills 四档建议，独立端点独立降级
  try{ loadOpsLifecycle(); }catch(e){}
  // 分派依据（2026-11-26）：回答「这次为什么派给它」；未留痕与真 0 分分开显示
  try{ loadOpsAssignTrace(); }catch(e){}
  // Bad Case 台账（2026-10-18 P0-3）：LLM 失败/截断 + 负向反馈，独立端点独立降级
  try{ loadOpsBadCases(); }catch(e){}
  // P0-b 在线评测回流（2026-10-25）：待标注队列 + 三段 dry-run 操作，独立端点独立降级
  try{ loadOpsOnlineEval(); }catch(e){}
  // 配置变更台账 + 改后效果判定（2026-10-29）：P1-4 台账此前无前端入口
  try{ loadConfigHistory(); }catch(e){}
  // 系统信息（进程 PID / 运行时长 / DB 大小）挂到趋势面板右上角
  const sys = d.system || {};
  document.getElementById('ops-trend').insertAdjacentHTML('beforeend',
    `<div class="mut" style="font-size:12.5px;margin-top:6px;">PID ${sys.pid} · 运行 ${fmtUptime(sys.uptime_s)} · DB ${sys.db_size_kb} KB</div>`);
  // 错误码 + 备份容灾（沿用 7.1/7.2/7.3 运维信息）
  // 2026-10-03 根修：/api/ops/metrics 回包无 error_codes 字段，原 m.error_codes.map 每次进页必炸
  //   （控制台 toast「Cannot read properties of undefined (reading 'map')」）——守卫 + 空态
  document.getElementById('ops-errors').innerHTML = (m.error_codes || []).length ? `<table class="t">
    <tr><th>错误码</th><th>含义</th><th>解决方案</th></tr>` +
    m.error_codes.map(e=>`<tr><td>${e.code}</td><td>${e.desc}</td><td>${e.solution}</td></tr>`).join('') + '</table>'
    : '<div class="mut" style="padding:10px;font-size:13.5px;">错误码字典暂未接入（/api/ops/metrics 未返回 error_codes）</div>';
  const bk = m.backup || {};
  document.getElementById('ops-backup').innerHTML = `
    <div class="kv"><span>备份策略</span><b>${bk.strategy || '—'}</b></div>
    <div class="kv"><span>最近备份</span><b>${bk.last_backup || '—'}</b></div>
    <div class="kv"><span>下次维护</span><b>${bk.next_maintenance || '—'}</b></div>
    <div class="kv"><span>实体总数</span><b>${m.total_entities}</b></div>
    <div class="kv"><span>对话总数</span><b>${m.total_conversations}</b></div>
    <div class="kv"><span>消息总数</span><b>${m.total_messages}</b></div>
    <div class="kv"><span>审计日志</span><b>${m.total_audit_logs}</b></div>`;
}
function fmtUptime(sec){
  sec = Number(sec)||0;
  const h = Math.floor(sec/3600), mi = Math.floor(sec%3600/60);
  return h?`${h}h ${mi}m`:`${Math.floor(sec/60)}m`;
}
// ── 平台能力总览（2026-10-18《运行监控选型建议 v2》收口）──
// 四层能力一屏总览：LLM 调用健康（口径真源 core/llm_health.py）/ 编排运行（dashboard.runs + orphan-runs）/
// 会话排查（sessions 异常计数，点击下钻）/ 治理就绪（tenant-readiness + 开放告警）。
// 纪律：全部复用既有口径，不新造指标；补充取数各自 .catch 降级，单层缺失只显示「—」不拖垮整屏。
async function loadOpsCapability(d){
  const box = document.getElementById('ops-capability');
  if(!box) return;
  let orphan=null, sess=null, tenant=null;
  try{
    const rs = await Promise.all([
      api('/api/monitor/orphan-runs?limit=20').catch(()=>null),
      api('/api/monitor/sessions?days=7&limit=1').catch(()=>null),
      api('/api/monitor/tenant-readiness').catch(()=>null)
    ]);
    orphan=rs[0]; sess=rs[1]; tenant=rs[2];
  }catch(e){ /* 三路全失败也继续渲染：LLM/编排层来自 dashboard 主数据 */ }
  box.innerHTML = renderOpsCapability(d, orphan, sess, tenant);
}
function _capLayer(title, statusCls, statusTxt, rows, onclick){
  const rowHtml = rows.map(r=>`<div style="display:flex;justify-content:space-between;gap:8px;font-size:12.5px;padding:2.5px 0;border-bottom:1px dashed var(--line);">
      <span style="color:var(--mut);white-space:nowrap;">${r[0]}</span>
      <b style="text-align:right;${r[2]?'color:'+r[2]:''};">${r[1]}</b></div>`).join('');
  return `<div ${onclick?`style="cursor:pointer;" onmouseover="this.style.background='#f7f8fa'" onmouseout="this.style.background=''" onclick="${onclick}"`:''}>
    <div style="display:flex;align-items:center;gap:6px;margin-bottom:5px;">
      <b style="font-size:13.5px;">${title}</b><span class="st ${statusCls}">${statusTxt}</span>
    </div>${rowHtml}</div>`;
}
function renderOpsCapability(d, orphan, sess, tenant){
  const _g='var(--grn)', _a='var(--amb)', _r='var(--red)';
  const pct = v => (v===null||v===undefined) ? '—' : (v*100).toFixed(1)+'%';
  const num = v => (v===null||v===undefined) ? '—' : String(v);
  const layers = [];
  // ① LLM 调用健康（dashboard.llm_health，口径唯一真源；unknown=样本不足，不报 ok）
  const h = (d && d.llm_health) || {};
  const sum = h.summary || {};
  const contract = h.contract || {};
  const hs = h.status || 'unknown';
  layers.push(_capLayer('LLM 调用健康',
    hs==='alert'?'r':hs==='warn'?'w':hs==='ok'?'ok':'g', hs==='unknown'?'样本不足':hs, [
    ['调用（真实/Mock）', `${num(sum.calls)}（${num(sum.real_calls)}/${num(sum.mock_calls)}）`],
    ['截断 / 推理吃光', `${num(sum.truncated)} / ${num(sum.reasoning_eaten)}`,
      (sum.reasoning_eaten||0)>0?_r:((sum.truncated||0)>0?_a:null)],
    ['推理占比', pct(sum.reasoning_share)],
    ['缓存命中率', pct(sum.cache_hit_rate)],
    ['判据覆盖率', pct(sum.finish_coverage),
      (sum.finish_coverage===null||sum.finish_coverage<0.5)?_a:null],
    ['配置契约', contract.ok ? '通过' : '违规 '+(contract.violations||[]).length+' 项',
      contract.ok?null:_r]
  ]));
  // ② 编排运行（dashboard.runs + orphan-runs：孤儿=超 TTL 未终态任务，此前完全不可见）
  const runs = (d && d.runs) || {};
  const orph = orphan || {};
  const orphN = orph.orphan_tasks;
  layers.push(_capLayer('编排运行',
    (runs.failed||0)>0||(orphN||0)>0?'w':'ok',
    (runs.failed||0)>0||(orphN||0)>0?'需关注':'正常', [
    ['运行总数 / 失败', `${num(runs.total)} / ${num(runs.failed)}`, (runs.failed||0)>0?_a:null],
    ['成功率', `${num(runs.success_rate)}%`, (runs.total||0)>0&&runs.success_rate<100?_a:_g],
    ['非终态批次', num((orph.active||[]).length)],
    ['孤儿任务（超 TTL）', orphN===undefined?'—':num(orphN), (orphN||0)>0?_r:null],
    ['最老年龄 / TTL', orph.oldest_age_s===undefined?'—':
      `${Math.round((orph.oldest_age_s||0)/60)}m / ${Math.round((orph.ttl_s||0)/60)}m`]
  ]));
  // ③ 会话排查（sessions 异常计数；点击刷新并滚动到会话排查面板）
  const flagged = sess ? sess.flagged : null;
  layers.push(_capLayer('会话排查', (flagged||0)>0?'r':'ok', (flagged||0)>0?flagged+' 异常':'正常', [
    ['窗口内会话', num(sess?sess.total:null)],
    ['异常会话', num(flagged), (flagged||0)>0?_r:_g],
    ['时间窗', sess?`近 ${sess.days||7} 天`:'近 7 天']
  ], "loadOpsSessions();const _s=document.getElementById('ops-sessions');if(_s)_s.scrollIntoView({behavior:'smooth',block:'center'})"));
  // ④ 治理就绪（tenant-readiness：打开租户隔离前会不会漏数据 + 开放告警）
  const t = tenant || {};
  const blockers = (t.blockers||[]).length;
  layers.push(_capLayer('治理就绪', blockers>0?'w':'ok', blockers>0?blockers+' 项阻断':'就绪', [
    ['开放告警', num(d?d.open_alerts:null), (d&&d.open_alerts>0)?_r:_g],
    ['租户隔离', t.mode||'—'],
    ['数据阻断项', num(blockers), blockers>0?_a:null],
    ['实体挂错项目', num(t.entities?t.entities.orphan_project:null)]
  ]));
  return `<div style="display:grid;grid-template-columns:repeat(4,1fr);gap:10px;">
    ${layers.map(l=>`<div style="border:1px solid var(--line);border-radius:8px;padding:8px 10px;">${l}</div>`).join('')}
  </div>
  <div style="font-size:11.5px;color:var(--mut);margin-top:6px;">口径：LLM 层=core/llm_health.py（唯一真源）· 编排层=/api/monitor/orphan-runs · 会话层=/api/monitor/sessions · 治理层=/api/monitor/tenant-readiness；「样本不足」= 无真实调用样本，任何质量结论均不成立。</div>`;
}
/**
 * S0（2026-10-29）LLM 用量「业务 / 探针」双口径卡片。
 *
 * 为什么要在页面上分开（真库实测）：`chat_probe` 在近 7 天窗口里占了 LLM 成本的 51%。
 * 只看全量一个数，「这台机器一天花了多少」和「业务实际花了多少」会混成同一个数，
 * 既没法判断成本是否合理，也没法解释"为什么调用量很大但没产出内容"。
 *
 * 判据口径由后端给出（`core/probe_mark` 单一真源），前端**不自己再判**——
 * 在前端写一份"探针名字正则"必然与后端漂移（本仓已有同类教训）。
 *
 * 数据缺失（老后端）时**整块不渲染**，不显示 0 误导人。
 */
function renderProbeSplit(llm){
  const l = llm || {};
  if(l.calls_biz === undefined || l.calls_probe === undefined) return '';
  const tot = (l.calls_biz||0) + (l.calls_probe||0);
  const pr = tot ? (l.calls_probe*100/tot) : 0;
  // 视觉语义：探针占比高不是"错误"，而是"这个窗口的用量有水分"⇒ 用琥珀色提示，不用红色报警
  const col = pr >= 30 ? 'var(--amb)' : 'var(--grn)';
  const costAll = Number(l.estimated_cost||0), costBiz = Number(l.cost_biz||0);
  return `<div class="kpi" title="探针=健康巡检/自检调用（chat_probe 等），不计入业务统计。判定口径来自 core/probe_mark">
    <div class="n" style="color:${col};">${pr.toFixed(0)}<span style="font-size:14.5px;">%</span></div>
    <div class="l">探针占比 <span class="st ${pr>=30?'w':'ok'}">${l.calls_probe||0} / ${tot} 次</span></div>
    <div style="font-size:12.5px;color:var(--mut);margin-top:3px;line-height:1.5;">
      业务 <b>${l.calls_biz||0}</b> 次 · ${(l.tokens_biz||0).toLocaleString()} Tok · $${costBiz.toFixed(4)}<br>
      全量 $${costAll.toFixed(4)}（含探针）
    </div>
  </div>`;
}
function renderOpsTrend(trend){
  if(!trend || !trend.length) return '<div class="mut">暂无趋势数据</div>';
  const W=470,H=192,padL=38,padR=58,padT=16,padB=24;
  const n=trend.length, iw=W-padL-padR, ih=H-padT-padB;
  const maxR=Math.max(...trend.map(t=>t.runs),1);
  const maxM=Math.max(...trend.map(t=>t.avg_ms),1);
  const X=i=>padL+(n===1?0:i*(iw/(n-1)));
  const YR=v=>padT+ih-(v/maxR)*ih;
  const YM=v=>padT+ih-(v/maxM)*ih;
  let bars='', line='', dots='', msTxt='', labels='';
  trend.forEach((t,i)=>{
    const bx=X(i), bw=Math.max(3,iw/n*0.5);
    const bh=Math.max(2,padT+ih-YR(t.runs));
    bars += `<rect x="${(bx-bw/2).toFixed(1)}" y="${YR(t.runs).toFixed(1)}" width="${bw.toFixed(1)}" height="${bh.toFixed(1)}" rx="2" fill="#c9baff"></rect>`;
    bars += `<text x="${bx.toFixed(1)}" y="${(YR(t.runs)-3).toFixed(1)}" font-size="8.5" fill="#7c5cff" text-anchor="middle">${t.runs}</text>`;
    line += `${i?',':''}${bx.toFixed(1)},${YM(t.avg_ms).toFixed(1)}`;
    dots += `<circle cx="${bx.toFixed(1)}" cy="${YM(t.avg_ms).toFixed(1)}" r="2.5" fill="#ff7a45"></circle>`;
    msTxt += `<text x="${bx.toFixed(1)}" y="${(YM(t.avg_ms)-5).toFixed(1)}" font-size="8" fill="#ff7a45" text-anchor="middle">${t.avg_ms}ms</text>`;
    labels += `<text x="${bx.toFixed(1)}" y="${H-padB+12}" font-size="8.5" fill="#888" text-anchor="middle">${escMd(t.date.slice(5))}</text>`;
  });
  return `<svg viewBox="0 0 ${W} ${H}" style="width:100%;background:#fff;border:1px solid var(--line);border-radius:8px;display:block;">
    <text x="${padL}" y="12" font-size="10" fill="#888">近 7 天：运行数（柱） + 平均耗时 ms（折线）</text>
    <line x1="${padL}" y1="${H-padB}" x2="${W-padR}" y2="${H-padB}" stroke="#eee"></line>
    <text x="${W-padR+6}" y="30" font-size="8.5" fill="#ff7a45">avg_ms</text>
    <text x="${W-padR+6}" y="42" font-size="8.5" fill="#7c5cff">runs</text>
    ${bars}
    <polyline points="${line}" fill="none" stroke="#ff7a45" stroke-width="1.6"></polyline>${dots}${msTxt}${labels}
  </svg>`;
}
function renderOpsNodeStats(stats){
  if(!stats || !stats.length) return '<div class="mut" style="padding:10px;font-size:13.5px;">暂无节点执行数据</div>';
  const maxMs = Math.max(...stats.map(s=>s.avg_ms),1);
  return stats.map(s=>`
    <div style="display:flex;align-items:center;gap:8px;padding:5px 0;border-bottom:1px dashed var(--line);">
      <span class="badge" style="width:64px;text-align:center;">${escMd(s.type)}</span>
      <div style="flex:1;background:#f0f2f7;border-radius:4px;height:10px;overflow:hidden;">
        <div style="height:100%;width:${Math.min(100,(s.avg_ms/maxMs)*100).toFixed(1)}%;background:${s.errors>0?'var(--red)':'#7c5cff'};border-radius:4px;"></div>
      </div>
      <span style="width:70px;text-align:right;font-size:12.5px;color:#555;">${s.avg_ms}ms</span>
      <span class="st ${s.errors>0?'r':'ok'}">×${s.count}${s.errors?` ⚠${s.errors}`:''}</span>
    </div>`).join('');
}
function levelBadge(l){
  return l==='critical'?'<span class="st r">critical</span>':l==='warning'?'<span class="st w">warning</span>':'<span class="st g">info</span>';
}
// ── 告警状态（与后端 core/alert_state.py 单一真源对齐）──
// ⚠️ 2026-10-29：此前前端只有 open/acked 两态、非 open 一律显示 'acked'
//   （328 条真实状态全 open，掩盖了"从未处置"这一事实）。现按后端五态渲染。
const ALERT_STATUS_LABEL = {open:'未阅', acked:'已阅', triaged:'已归因', fixed:'已修', verified:'已验证'};
const ALERT_STATUS_CLS   = {open:'w', acked:'g', triaged:'b', fixed:'ok', verified:'ok'};
function alertStatusBadge(s){
  const k = (s||'open');
  return `<span class="st ${ALERT_STATUS_CLS[k]||'g'}">${ALERT_STATUS_LABEL[k]||k}</span>`;
}
function renderOpsAlerts(alerts){
  const box = document.getElementById('ops-alerts');
  if(!alerts || !alerts.length){ box.innerHTML = '<div class="mut" style="padding:10px;font-size:13.5px;">暂无告警事件</div>'; return; }
  box.innerHTML = `<table class="t"><tr><th>时间</th><th>规则</th><th>条件</th><th>触发值</th><th>命中</th><th>等级</th><th>状态</th><th></th></tr>` +
    alerts.map(a=>{
      const hit = Number(a.hit_count||1);
      // 折叠计数：同一告警被反复命中时不再新增行，而是累加计数 ⇒ 看板不被同因刷屏
      const hitCell = hit>1
        ? `<span title="同因告警已折叠为一行，累计命中 ${hit} 次">×${hit}</span>`
        : `<span style="color:var(--mut);">1</span>`;
      const seen = a.last_seen_at ? `<div style="font-size:12px;color:var(--mut);">最近 ${escMd(String(a.last_seen_at).slice(5,16))}</div>` : '';
      const note = a.note ? `<div style="font-size:12px;color:var(--mut);">备注：${escMd(a.note)}</div>` : '';
      const st = a.status||'open';
      let actions = '';
      if((a.conversation_id>0)) actions += `<button class="btn sm ghost" title="查看该告警所属会话的完整执行证据链" onclick="openSessionDrill(${a.conversation_id})">🔎 跳会话</button>`;
      if(st==='open') actions += `<button class="btn sm ghost" onclick="ackAlert(${a.id})">✅ 已知悉</button>`;
      if(st==='open'||st==='acked') actions += `<button class="btn sm ghost" onclick="advanceAlert(${a.id},'triaged')">🔬 归因</button>`;
      if(st==='open'||st==='acked'||st==='triaged') actions += `<button class="btn sm ghost" onclick="advanceAlert(${a.id},'fixed')">🔧 已修</button>`;
      if(st==='fixed') actions += `<button class="btn sm ghost" onclick="advanceAlert(${a.id},'verified')">✔️ 已验证</button>`;
      return `<tr>
      <td style="font-size:12.5px;">${escMd((a.created_at||'').slice(5,16))}${seen}</td>
      <td><b>${escMd(a.rule_name)}</b><div style="font-size:12px;color:var(--mut);">run#${a.run_id}${(a.conversation_id>0)?` · 会话#${a.conversation_id}`:''} ${escMd(a.flow_name||'')}</div>${note}</td>
      <td>${escMd(a.metric)} ${escMd(a.operator)} ${a.threshold}</td>
      <td style="color:${a.actual>=a.threshold?'var(--red)':'var(--amb)'};font-weight:600;">${a.actual}</td>
      <td style="font-size:12.5px;">${hitCell}</td>
      <td>${levelBadge(a.level)}</td>
      <td>${alertStatusBadge(st)}</td>
      <td style="white-space:nowrap;">${actions}</td>
    </tr>`;}).join('') + '</table>';
}
async function loadOpsAlerts(){
  const d = await api('/api/monitor/alerts');
  // 按状态汇总（后端 core/alert_state.py）："未处置数"比"总数"更能暴露
  // 「告警响了但没人管」——此前看板只给总数，328 条全 open 反而看不出来。
  let sum = null;
  try{ sum = await api('/api/monitor/alerts/summary'); }catch(e){}
  const badge = document.getElementById('ops-alert-badge');
  if(badge){
    if(sum) badge.textContent = `${sum.unhandled} 未处置 / ${sum.total} 事件`;
    else badge.textContent = `${d.total_open} 开放`;
  }
  renderOpsAlerts(d.alerts);
}
async function ackAlert(id){
  await api(`/api/monitor/alerts/${id}/ack`, {method:'POST'});
  toast('告警已确认');
  loadOpsAlerts();
}
// 状态流转（2026-10-29）：open → acked → triaged → fixed → verified
async function advanceAlert(id, to){
  let note = '';
  try{
    note = (prompt('处置备注（可留空）', '') || '').trim();
  }catch(e){ note=''; }
  const r = await api(`/api/monitor/alerts/${id}/status`, {method:'POST', body: JSON.stringify({status:to, note})});
  if(r && r.ok===false){ toast(`流转失败：${r.reason||'未知'}`); return; }
  toast(`告警已置为「${ALERT_STATUS_LABEL[to]||to}」`);
  loadOpsAlerts();
}
async function loadOpsLogs(){
  const p = new URLSearchParams();
  const rid = document.getElementById('ops-log-runid').value.trim();
  const nt = document.getElementById('ops-log-type').value;
  const st = document.getElementById('ops-log-status').value;
  const q = document.getElementById('ops-log-q').value.trim();
  if(rid) p.set('run_id', rid);
  if(nt) p.set('node_type', nt);
  if(st) p.set('status', st);
  if(q) p.set('q', q);
  const d = await api('/api/monitor/logs?'+p.toString());
  const box = document.getElementById('ops-log-list');
  if(!d.logs || !d.logs.length){ box.innerHTML = '<div class="mut" style="padding:10px;font-size:13.5px;">无匹配日志</div>'; return; }
  box.innerHTML = `<table class="t"><tr><th>Run</th><th>节点</th><th>类型</th><th>状态</th><th>耗时</th><th>内容</th></tr>` +
    d.logs.map(l=>`<tr>
      <td style="font-size:12.5px;">#${l.run_id}</td>
      <td><b>${escMd(l.node_label||l.node_id)}</b></td>
      <td>${escMd(l.node_type)}</td>
      <td>${l.status==='done'?'<span class="st ok">done</span>':l.status==='error'?'<span class="st r">error</span>':'<span class="st g">skipped</span>'}</td>
      <td>${l.latency_ms||0}ms</td>
      <td style="max-width:200px;overflow:hidden;text-overflow:ellipsis;white-space:nowrap;font-size:12.5px;">${escMd(String(l.content||'').slice(0,70))}</td>
    </tr>`).join('') + '</table>';
}
// ── 告警规则管理（弹窗） ──
async function openAlertRules(){
  const rules = await api('/api/monitor/alert-rules');
  const b = document.getElementById('modal-body');
  b.innerHTML = `
    <h3 style="margin:0 0 2px;">告警规则管理</h3>
    <div class="mut" style="font-size:13.5px;margin-bottom:10px;">运行结束后自动评估：success_rate / avg_latency / error_count / mock_rate，命中写入告警中心并可推送 A2A webhook</div>
    <div style="max-height:290px;overflow:auto;margin-bottom:12px;">
      <table class="t" id="ar-table"><tr><th>规则</th><th>条件</th><th>等级</th><th>通知</th><th>状态</th><th>最近触发</th><th></th></tr>
      ${rules.length?rules.map(r=>`<tr>
        <td><b>${escMd(r.name)}</b></td>
        <td>${escMd(r.metric)} ${escMd(r.operator)} ${r.threshold}</td>
        <td>${levelBadge(r.level)}</td>
        <td style="font-size:12.5px;max-width:110px;overflow:hidden;text-overflow:ellipsis;white-space:nowrap;">${escMd(r.notify_url||'—')}</td>
        <td>${r.status==='active'?'<span class="st ok">active</span>':'<span class="st w">paused</span>'}</td>
        <td style="font-size:12.5px;">${escMd((r.last_fired_at||'—').slice(0,16))}</td>
        <td style="white-space:nowrap;">
          <button class="btn sm ghost" onclick="toggleAlertRule(${r.id})" title="${r.status==='active'?'暂停':'激活'}">${r.status==='active'?'⏸':'▶'}</button>
          <button class="btn sm ghost" onclick="delAlertRule(${r.id})" title="删除">🗑</button>
        </td></tr>`).join(''):'<tr><td colspan="7" class="mut">暂无规则，请在下方新增</td></tr>'}
      </table>
    </div>
    <div style="border-top:1px solid var(--line);padding-top:10px;">
      <div class="ph" style="padding:0 0 8px;">➕ 新增规则</div>
      <div style="display:grid;grid-template-columns:repeat(3,1fr);gap:8px;margin-bottom:8px;">
        <input id="ar-name" placeholder="规则名" value="成功率过低">
        <select id="ar-metric">
          <option value="success_rate">success_rate 成功率%</option>
          <option value="avg_latency">avg_latency 平均耗时ms</option>
          <option value="error_count">error_count 错误数</option>
          <option value="mock_rate">mock_rate Mock占比%</option>
        </select>
        <div style="display:flex;gap:6px;"><select id="ar-op" style="width:64px;"><option>&gt;</option><option>&gt;=</option><option>&lt;</option><option>&lt;=</option></select><input id="ar-th" type="number" value="100" style="flex:1;"></div>
        <select id="ar-level"><option value="warning">warning</option><option value="critical">critical</option><option value="info">info</option></select>
        <input id="ar-url" placeholder="通知 webhook URL（可空）">
        <input id="ar-secret" placeholder="HMAC 签名密钥（可空）">
      </div>
      <button class="btn" onclick="saveAlertRule()">保存规则</button>
    </div>`;
  document.getElementById('modal').classList.add('show');
}
async function saveAlertRule(){
  const name = document.getElementById('ar-name').value.trim();
  const metric = document.getElementById('ar-metric').value;
  const op = document.getElementById('ar-op').value;
  const th = parseFloat(document.getElementById('ar-th').value) || 0;
  const level = document.getElementById('ar-level').value;
  const url = document.getElementById('ar-url').value.trim();
  const secret = document.getElementById('ar-secret').value.trim();
  if(!name){ toast('规则名必填'); return; }
  const r = await api('/api/monitor/alert-rules', {method:'POST', body:JSON.stringify({
    name, metric, operator:op, threshold:th, level, notify_url:url, secret, status:'active'})});
  if(r.error){ toast(r.error); return; }
  toast('规则已保存');
  openAlertRules();
  loadOps();
}
async function toggleAlertRule(id){
  await api(`/api/monitor/alert-rules/${id}/toggle`, {method:'POST'});
  openAlertRules();
  loadOps();
}
async function delAlertRule(id){
  if(!(await confirmDialog('确认删除该告警规则？'))) return;
  await api(`/api/monitor/alert-rules/${id}`, {method:'DELETE'});
  toast('规则已删除');
  openAlertRules();
  loadOps();
}

// ── 保存函数 ──
async function saveBranch() {
  const name = document.getElementById('f-name').value.trim();
  // 分支模型：个人分支从 dev/release 拉基线可合并回 dev；本地分支（local）离线/实验不可合并
  const type = document.getElementById('f-type').value;
  const parentEl = document.getElementById('f-parent');
  const parent = type==='local' ? '' : parentEl.value;
  const desc = document.getElementById('f-desc').value.trim();
  const editName = document.getElementById('f-edit-branch').value;
  if(!name) { toast('分支名必填'); return; }
  if(type==='personal' && !PROTECTED_BRANCHES.includes(parent)) { toast('个人分支基线来源只能是 dev 或 release'); return; }
  const payload = {name, branch_type:type, parent_branch:parent, description:desc};
  let r;
  if(editName) {
    const sr = document.getElementById('f-status');
    if(sr) payload.status = sr.value;
    r = await api('/api/branches/' + encodeURIComponent(editName), {method:'PUT', body:JSON.stringify(payload)});
  } else {
    r = await api('/api/branches', {method:'POST', body:JSON.stringify(payload)});
  }
  if(r && r.error) { toast('保存失败：' + r.error); return; }
  closeModal();
  toast(editName ? `分支已更新为 ${name}` : `分支 ${name} 已创建`);
  document.getElementById('f-edit-branch').value = '';
  // 若改名的分支是当前工作分支 → 同步本地记录
  if(editName && editName !== name && getCurrentBranch() === editName) {
    localStorage.setItem('mbse_branch', name);
  }
  loadBranches(); loadMerges(); loadGraph();
}
async function saveMerge() {
  const src = document.getElementById('f-src').value;
  const tgt = document.getElementById('f-tgt').value;
  if(!src||!tgt) { toast('请选择源分支与目标分支'); return; }
  if(src===tgt) { toast('源分支与目标分支不能相同'); return; }
  // 发布版本号：仅目标=release 时透传（后端自动生成 v{n} 兜底），合并到 dev 忽略
  const rvEl = document.getElementById('f-release-version');
  const rv = rvEl ? rvEl.value.trim() : '';
  // P1-1：标题 + 草稿复选（后端未升级时多余字段被忽略，向前兼容）
  const titleEl = document.getElementById('f-mr-title');
  const draftEl = document.getElementById('f-mr-draft');
  const r = await api('/api/branches/merge-requests', {method:'POST', body:JSON.stringify({
    source_branch:src, target_branch:tgt, release_version: tgt==='release' ? rv : '',
    title: titleEl ? titleEl.value.trim() : '', draft: draftEl ? draftEl.checked : false
  })});
  if(r && r.error) { toast('创建失败：' + r.error); return; }
  closeModal();
  toast(draftEl && draftEl.checked ? '草稿已创建，可在列表中「转评审」进入正式评审' : `合并请求已创建，检测到 ${r.conflicts} 处冲突`);
  loadMerges();
}

// ════════════ 审批管理（2026-10-23 已下线）════════════
// 该模块原为**纯前端原型**：审批类型 / 流程模板 / 审批流水全部硬编码在
// 32-approval.js（5 个类型 + 4 套模板 + 5 条编造流水，含虚构人名与审批意见），
// 存 localStorage；后端无任何审批 API，权限判定靠写死的「角色→当前用户」映射
// （AP_ROLE_USERS = 部门负责人→王工 / 平台管理员→赵管 …）。
// 米爸决策（2026-10-23）：仅移除入口与页面，后端另立需求重做。
// 此处保留一行说明，避免后人误以为"审批功能漏做了"而照抄原型。
// 待重做时的真数据来源：users/roles 表的真实用户-角色关系 + 后端审批表。


// ── §11 UX 指标面板渲染（2026-10-03 自 29-flow.js 迁入：29-flow 随编排孤页整页移除）──
// UX规范§11（2026-10-03）：六指标面板。判色口径与规范目标一致；rate=null → 样本不足。
function uxMetricsHtml(ux){
  const pct = r => (r === null || r === undefined) ? null : (r * 100).toFixed(1) + '%';
  // 判色必须用原始数值 —— pct() 返回 '85.0%'，'85.0%' >= 85 是 NaN 比较，恒 false（实测踩坑）
  const cell = (label, val, color, sub) =>
    `<div style="border:1px solid var(--line);border-radius:8px;padding:8px;text-align:center;">
       <div style="font-size:17.5px;font-weight:500;${color ? 'color:' + color : ''};">${val}</div>
       <div style="font-size:12px;color:var(--mut);">${esc(label)}</div>
       ${sub ? `<div style="font-size:11.5px;color:var(--mut);margin-top:2px;">${esc(sub)}</div>` : ''}
     </div>`;
  const t = ux.tasks || {}, cl = ux.clarify || {}, fr = ux.failure_recovery || {}, wa = ux.wait_abandon || {};
  const cr = pct(t.completion_rate), irl = pct((ux.interrupt || {}).rate),
        chr = pct(cl.hit_rate), war = pct(wa.rate), frr = pct(fr.rate);
  const steal = (ux.scroll_steal || {}).count || 0;
  const _g = 'var(--grn)', _a = 'var(--amb)', _r = 'var(--red)';
  const p100 = r => (r === null || r === undefined) ? null : r * 100;
  const crN = p100(t.completion_rate), irN = p100((ux.interrupt || {}).rate),
        chN = p100(cl.hit_rate), waN = p100(wa.rate), frN = p100(fr.rate);
  return `<div style="margin-top:14px;border-top:1px solid var(--line);padding-top:10px;">
    <div style="font-size:13.5px;font-weight:500;margin-bottom:6px;">UX 交互指标（近 ${ux.days || 7} 天）<span style="color:var(--mut);font-size:12px;font-weight:400;"> · 规范 §11 评估体系</span></div>
    <div style="display:grid;grid-template-columns:repeat(6,1fr);gap:6px;">
      ${cell('任务完成率', cr === null ? '样本不足' : cr, cr === null ? '' : (crN >= 85 ? _g : _a), (t.done||0) + '/' + (t.total||0))}
      ${cell('主动中断率', irl === null ? '样本不足' : irl, irl === null ? '' : (irN >= 15 && irN <= 25 ? _g : _a), (ux.interrupt||{}).count + '次')}
      ${cell('澄清命中率', chr === null ? '样本不足' : chr, chr === null ? '' : (chN >= 90 ? _g : _a), (cl.answered||0) + '/' + (cl.shown||0))}
      ${cell('等待放弃率', war === null ? '样本不足' : war, war === null ? '' : (waN < 5 ? _g : _a), (wa.abandoned||0) + '/' + (wa.waits||0))}
      ${cell('失败自恢复率', frr === null ? '样本不足' : frr, frr === null ? '' : (frN >= 70 ? _g : _a), (fr.recovered||0) + '/' + (fr.err_convs||0))}
      ${cell('滚动抢夺', String(steal), steal === 0 ? _g : _r, steal === 0 ? '守护通过' : '违反§8.4')}
    </div>
    <div style="font-size:11.5px;color:var(--mut);margin-top:5px;">目标：完成率≥85% · 中断率15–25% · 澄清命中≥90% · 等待放弃&lt;5% · 自恢复≥70% · 滚动抢夺=0</div>
  </div>`;
}

// ════════════ 会话级运行监控（2026-10-18《运行监控选型建议 v2》实施）════════════
// 目标：给定任一 conversation_id，两次点击内看到该会话的完整执行时间线
// （消息 → 编排 run → 子任务 → LLM 调用 → 工作流 → HIL），每段有耗时与错误证据。
// 渲染纪律：只读展示，不改任何数据；错误红 / 截断·回退·Mock 黄 / 正常绿。

function _sessBadge(n, label, color){
  return n > 0 ? `<span class="st ${color}" style="margin-right:4px;">${label}×${n}</span>` : '';
}
async function loadOpsSessions(){
  const box = document.getElementById('ops-sessions');
  if(!box) return;
  try{
    const p = new URLSearchParams();
    p.set('days', (document.getElementById('ops-sess-days')||{}).value || 7);
    p.set('limit', '30');
    const q = (document.getElementById('ops-sess-q')||{}).value || '';
    if(q.trim()) p.set('q', q.trim());
    const d = await api('/api/monitor/sessions?'+p.toString());
    const fb = document.getElementById('ops-sess-flagged');
    if(fb){ fb.style.display = d.flagged>0 ? '' : 'none'; fb.textContent = d.flagged+' 异常'; }
    if(!d.sessions || !d.sessions.length){
      box.innerHTML = '<div class="mut" style="padding:10px;font-size:13.5px;">该时间窗内无会话</div>'; return;
    }
    box.innerHTML = `<table class="t"><tr><th>最近活跃</th><th>会话</th><th>意图</th><th>问题信号</th><th>LLM</th><th>编排</th><th>成本</th></tr>` +
      d.sessions.map(s=>{
        const sig = [
          _sessBadge(s.llm_failed,'调用失败','r'), _sessBadge(s.failed_tasks,'任务失败','r'),
          _sessBadge(s.failed_runs,'run失败','r'), _sessBadge(s.llm_trunc,'截断','w'),
          _sessBadge(s.llm_fallback,'回退','w'), _sessBadge(s.llm_retries,'重试','w'),
          _sessBadge(s.hil,'HIL','b')
        ].filter(Boolean).join('') || '<span class="st ok">正常</span>';
        const cost = Number(s.llm_cost||0);
        return `<tr style="cursor:pointer;" onclick="openSessionDrill(${s.conversation_id})">
          <td style="font-size:12.5px;">${escMd((s.updated_at||'').slice(5,16))}</td>
          <td><b>${escMd(String(s.title||'').slice(0,28))}</b> <span style="color:var(--mut);font-size:12px;">#${s.conversation_id}</span></td>
          <td style="font-size:12.5px;">${escMd(s.intent||'')}</td>
          <td style="white-space:nowrap;">${sig}</td>
          <td style="font-size:12.5px;">${s.llm_calls} 次${s.llm_max_ms ? ` / 峰值 ${s.llm_max_ms}ms` : ''}</td>
          <td style="font-size:12.5px;">${s.runs} run / ${s.total_tasks} 任务</td>
          <td style="font-size:12.5px;">$${cost.toFixed(4)}</td>
        </tr>`;
      }).join('') + '</table>';
  }catch(e){
    box.innerHTML = '<div class="mut" style="padding:10px;font-size:13.5px;">会话列表加载失败：'+escMd(String(e).slice(0,80))+'</div>';
  }
}
function _tlEvent(t, kind, level, html, raw){
  // level: err | warn | ok | info
  const c = level==='err' ? 'var(--red)' : level==='warn' ? 'var(--amb)' : level==='ok' ? 'var(--grn)' : 'var(--line)';
  const body = raw
    ? `<details style="border-left:3px solid ${c};margin:0 0 6px 0;padding:4px 8px;background:#fff;border-radius:6px;">
         <summary style="cursor:pointer;font-size:13.5px;"><span class="st b" style="font-size:12px;">${escMd(t)}</span> <span class="badge" style="font-size:11.5px;">${escMd(kind)}</span> ${html}</summary>
         <pre style="font-size:12px;white-space:pre-wrap;word-break:break-all;margin:6px 0 0;color:#444;background:#f7f8fa;padding:6px;border-radius:6px;max-height:220px;overflow:auto;">${escMd(raw)}</pre>
       </details>`
    : `<div style="border-left:3px solid ${c};margin:0 0 6px 0;padding:4px 8px;background:#fff;border-radius:6px;font-size:13.5px;">
         <span class="st b" style="font-size:12px;">${escMd(t)}</span> <span class="badge" style="font-size:11.5px;">${escMd(kind)}</span> ${html}
       </div>`;
  return {t, body};
}
function _renderSessionDrill(d){
  const c = d.conversation || {};
  const p = d.error_profile || {};
  const head = `<div style="margin-bottom:10px;">
    <div style="font-size:15.5px;font-weight:600;">${escMd(c.title||'')} <span style="color:var(--mut);font-size:12.5px;">#${d.conversation_id} · ${escMd(c.status||'')} · ${escMd(c.main_agent||'')}</span></div>
    <div style="font-size:12.5px;color:var(--mut);margin-top:2px;">意图 ${escMd(c.current_intent||c.intent||'—')} · 创建 ${(c.created_at||'').slice(0,19)} · 最近活跃 ${(c.updated_at||'').slice(0,19)}</div>
  </div>
  <div style="display:flex;gap:6px;flex-wrap:wrap;margin-bottom:12px;">
    <span class="st ${p.llm_calls?'b':'g'}">LLM ${p.llm_calls||0} 次 / $${Number(p.llm_cost||0).toFixed(4)}</span>
    ${p.llm_calls_truncated?`<span class="st" style="background:var(--bg2,#f2f3f5);color:var(--mut);" title="统计口径是全量（与列表页一致）；时间线只渲染最近 ${p.llm_calls_shown||0} 条">明细 ${p.llm_calls_shown||0}/${p.llm_calls}</span>`:''}
    ${p.llm_failed?`<span class="st r">失败 ${p.llm_failed}</span>`:''}
    ${p.llm_trunc?`<span class="st w">截断 ${p.llm_trunc}</span>`:''}
    ${p.llm_fallback?`<span class="st w">回退 ${p.llm_fallback}</span>`:''}
    ${p.llm_retries?`<span class="st w">重试 ${p.llm_retries}</span>`:''}
    ${p.llm_mock?`<span class="st w">Mock ${p.llm_mock}</span>`:''}
    ${p.failed_tasks?`<span class="st r">任务失败 ${p.failed_tasks}</span>`:''}
    ${p.failed_runs?`<span class="st r">run 失败 ${p.failed_runs}</span>`:''}
    ${p.hil?`<span class="st b">HIL ${p.hil}</span>`:''}
    ${p.weight===0?'<span class="st ok">无异常信号</span>':''}
  </div>
  <div style="font-size:13.5px;font-weight:500;margin:8px 0 8px;">执行时间线 <span style="color:var(--mut);font-size:12px;font-weight:400;">（点条目展开原始数据）</span></div>`;
  const ev = [];
  (d.messages||[]).forEach(m => ev.push(_tlEvent((m.created_at||'').slice(0,19), '消息', 'info',
    `<b>${escMd(m.role||'')}</b> ${escMd(String(m.content||'').slice(0,70))}`, m.content)));
  (d.orch_runs||[]).forEach(r => ev.push(_tlEvent((r.created_at||'').slice(0,19), '编排run',
    (r.phase==='failed'||r.phase==='interrupted')?'err':((r.attempt_count||0)>0?'warn':'ok'),
    `<b>run#${r.run_id}</b> ${escMd(r.phase||'')} · 意图 ${escMd(r.intent||'—')}${(r.attempt_count||0)>0?` · resume×${r.attempt_count}`:''}${r.team?` · team=${escMd(r.team)}`:''}`,
    JSON.stringify(r, null, 1))));
  (d.agent_tasks||[]).forEach(t => ev.push(_tlEvent((t.created_at||'').slice(0,19), '子任务',
    (t.status==='failed'||t.status==='error')?'err':(t.status==='done'?'ok':'info'),
    `<b>${escMd(t.agent_name_snapshot||t.agent_id||'?')}</b> ${escMd(t.status||'')}${(t.retry_count||0)>0?` · retry×${t.retry_count}`:''}${t.error_class?` · ${escMd(t.error_class)}`:''}`,
    JSON.stringify(t, null, 1))));
  (d.llm_calls||[]).forEach(l => {
    const fail = l.call_failed || l.failure_kind;
    const warn = l.finish_reason==='length' || l.fallback_used || l.used_mock;
    const flags = [l.finish_reason==='length'?'截断(length)':'', l.fallback_used?`回退→provider#${l.fallback_provider_id}`:'',
                   (l.retry_count||0)>0?`重试×${l.retry_count}`:'', l.used_mock?'Mock':'',
                   l.failure_kind?`失败(${escMd(l.failure_kind)})`:'' ].filter(Boolean).join(' · ');
    ev.push(_tlEvent((l.created_at||'').slice(0,19), 'LLM', fail?'err':(warn?'warn':'ok'),
      `<b>${escMd(l.model_name||l.provider_name||'?')}</b> ${l.total_tokens||0}tok / ${l.latency_ms||0}ms / $${Number(l.estimated_cost||0).toFixed(5)}${flags?' · <span style="color:'+(fail?'var(--red)':'var(--amb)')+';">'+flags+'</span>':''}`,
      JSON.stringify(l, null, 1)));
  });
  (d.flow_runs||[]).forEach(f => {
    const steps = (d.flow_steps||[]).filter(s => s.run_id===f.id)
      .map(s => `  step#${s.seq} [${s.status}] ${s.node_type}/${s.node_label||s.node_id} ${s.latency_ms}ms`).join('\n');
    ev.push(_tlEvent((f.created_at||'').slice(0,19), '工作流',
      (f.status!=='completed'&&f.status!=='running')?'err':(f.error_count>0?'warn':'ok'),
      `<b>${escMd(f.flow_name||'flow#'+f.id)}</b> ${escMd(f.status||'')} · ${f.total_latency_ms||0}ms · 错误 ${f.error_count||0}`,
      JSON.stringify(f, null, 1) + (steps?'\nsteps:/n'+steps:'')));
  });
  (d.hil||[]).forEach(h => ev.push(_tlEvent((h.created_at||'').slice(0,19), 'HIL', 'warn',
    `<b>${escMd(h.agent_id||'')}</b> ${escMd(h.action||'')} · ${escMd(h.status||'')}`, JSON.stringify(h, null, 1))));
  ev.sort((a,b) => a.t < b.t ? -1 : a.t > b.t ? 1 : 0);
  return head + (ev.length ? ev.map(e => e.body).join('') : '<div class="mut" style="padding:8px;font-size:13.5px;">该会话暂无执行记录</div>');
}
async function openSessionDrill(cid){
  try{
    const d = await api('/api/monitor/session/'+cid);
    if(d.ok === false){ toast(d.error || '会话不存在'); return; }
    const b = document.getElementById('modal-body');
    b.innerHTML = _renderSessionDrill(d);
    const m = document.getElementById('modal');
    m.classList.add('show');
    m.onclick = e => { if(e.target===m) closeModal(); };  // 与 showModal 同款遮罩关闭
  }catch(e){ toast('会话详情加载失败'); }
}
// ── 资产长尾治理（2026-10-18 P0-1）：agents/skills 四档建议 ──
// 口径：GET /api/monitor/lifecycle（core/lifecycle.py + core.config lifecycle 组）。
// 纪律：只建议不自动执行——retire_candidate 也只提示「人工评估后停用」，不提供一键停用按钮。
async function loadOpsAssignTrace(){
  const box = document.getElementById('ops-assign-trace');
  if(!box) return;
  try{
    const cv = (document.getElementById('ops-at-conv')||{}).value || '';
    const p = new URLSearchParams({limit:'30'});
    if(String(cv).trim()) p.set('conv_id', String(cv).trim());
    const d = await api('/api/monitor/assignment-trace?'+p.toString());
    const sum = document.getElementById('ops-at-sum');
    if(sum && d.summary){
      const t = d.summary.traced||0, u = d.summary.untraced||0;
      sum.textContent = `有留痕 ${t} · 未留痕 ${u}` + (d.summary.avg_score===null||d.summary.avg_score===undefined
        ? '' : ` · 均分 ${d.summary.avg_score}`);
      sum.className = u>0 ? 'badge w' : 'badge';
    }
    if(!d.items || !d.items.length){
      box.innerHTML = '<div class="mut" style="padding:10px;font-size:13.5px;">暂无编排任务</div>'; return;
    }
    box.innerHTML = renderOpsAssignTrace(d);
  }catch(e){
    box.innerHTML = '<div class="mut" style="padding:10px;font-size:13.5px;">分派依据加载失败：'+escMd(String(e).slice(0,80))+'</div>';
  }
}
function renderOpsAssignTrace(d){
  const rows = (d.items||[]).map(it=>{
    // ★ 未留痕 ⇒ 一律「—（未留痕）」，**不显示 0**
    //   为什么：0 与 null 在 JS 里都是 falsy，但只要渲染成 "0"，用户就会读成"得分 0"，
    //   而事实上这一格根本没有分数。这两件事的含义相反（"没依据" vs "有依据：不匹配"）。
    const known = it.assign_known === true;
    const sc = known
      ? `<b style="color:${it.assign_score>=0.6?'var(--grn)':(it.assign_score>=0.3?'':'var(--mut)')};">${(it.assign_score).toFixed(3)}</b>`
      : '<span class="st g" title="该任务没有分派打分记录；0 分是"算出来不匹配"，与"没算过"完全不同">—（未留痕）</span>';
    const cap = known && it.capability_match!==null && it.capability_match!==undefined
      ? (it.capability_match).toFixed(2) : '—';
    const st = {done:['ok','完成'],failed:['r','失败'],running:['b','运行'],ready:['w','就绪'],
                planned:['g','待派'],blocked:['r','阻塞'],cancelled:['g','取消']}[it.status] || ['g', it.status||'—'];
    return `<tr>
      <td style="font-size:12.5px;white-space:nowrap;">${escMd(String(it.conversation_id||'') )}</td>
      <td style="font-size:12.5px;">${escMd(String(it.task_key||''))}</td>
      <td><b>${escMd(String(it.agent||'').slice(0,22))}</b></td>
      <td style="font-size:12.5px;color:var(--mut);">${escMd(String(it.title||'').slice(0,30))}</td>
      <td><span class="st ${st[0]}">${st[1]}</span></td>
      <td>${sc}</td>
      <td style="font-size:12.5px;">${cap}</td>
    </tr>`;
  }).join('');
  const note = (d.summary && d.summary.note) ? escMd(d.summary.note) : '';
  return `<table class="tb"><thead><tr>
      <th>会话</th><th>任务</th><th>Agent</th><th>标题</th><th>状态</th><th>分派分</th><th>专长匹配</th>
    </tr></thead><tbody>${rows}</tbody></table>
    ${note?`<div class="mut" style="padding:8px 10px;font-size:12px;line-height:1.6;">${note}</div>`:''}`;
}

async function loadOpsLifecycle(){
  const box = document.getElementById('ops-lifecycle');
  if(!box) return;
  try{
    const p = new URLSearchParams();
    const k = (document.getElementById('ops-lifecycle-kind')||{}).value || 'all';
    const v = (document.getElementById('ops-lifecycle-verdict')||{}).value || '';
    p.set('kind', k);
    if(v) p.set('verdict', v);
    const d = await api('/api/monitor/lifecycle?'+p.toString());
    const badge = document.getElementById('ops-lifecycle-retire');
    const nRet = (d.summary && d.summary.by_verdict && d.summary.by_verdict.retire_candidate) || 0;
    if(badge){ badge.style.display = nRet>0 ? '' : 'none'; badge.textContent = nRet+' 待评估'; }
    const thr = document.getElementById('ops-lifecycle-thr');
    if(thr && d.thresholds){
      thr.textContent = `判据：闲置≥${d.thresholds.idle_days}天 · 使用<${d.thresholds.min_uses}次 · 失败率≥${d.thresholds.fail_rate_pct}%（core.config lifecycle 组）`;
    }
    if(!d.items || !d.items.length){
      box.innerHTML = '<div class="mut" style="padding:10px;font-size:13.5px;">'+
        (v ? '该档位下无资产' : '暂无可分析资产')+'</div>'; return;
    }
    box.innerHTML = renderOpsLifecycle(d);
  }catch(e){
    box.innerHTML = '<div class="mut" style="padding:10px;font-size:13.5px;">长尾治理数据加载失败：'+escMd(String(e).slice(0,80))+'</div>';
  }
}
function _lcVerdictSt(v){
  const m = { retire_candidate:['r','待评估退役'], review:['w','需复核'], watch:['b','观察'], keep:['ok','健康'] };
  return `<span class="st ${m[v]?m[v][0]:'g'}">${m[v]?m[v][1]:v}</span>`;
}
function renderOpsLifecycle(d){
  const rows = (d.items||[]).map(it=>{
    const fail = it.fail_rate>=30 ? 'var(--red)' : (it.fail_rate>=15 ? 'var(--amb)' : 'var(--mut)');
    return `<tr>
      <td style="font-size:12.5px;white-space:nowrap;">${escMd(it.kind_label||it.kind)} #${it.id}</td>
      <td><b>${escMd(String(it.name||'').slice(0,24))}</b>${it.online===false?' <span class="st g">已下线</span>':''}</td>
      <td>${_lcVerdictSt(it.verdict)}</td>
      <td style="font-size:12.5px;">${it.uses} 次 / ${it.failures} 败</td>
      <td style="font-size:12.5px;color:${fail};">${it.fail_rate}%</td>
      <td style="font-size:12.5px;">${it.idle_days===null||it.idle_days===undefined?'—':it.idle_days+' 天'}</td>
      <td style="font-size:12.5px;color:var(--mut);">${escMd((it.reasons||[]).join('；')||'—')}</td>
    </tr>`;
  }).join('');
  const s = d.summary || {};
  const bv = s.by_verdict || {};
  const chips = [['retire_candidate','待评估退役','r'],['review','需复核','w'],['watch','观察','b'],['keep','健康','ok']]
    .map(([k,label,c])=>`<span class="st ${c}" style="margin-right:6px;">${label} ${bv[k]||0}</span>`).join('');
  return `<div style="margin-bottom:6px;font-size:12.5px;">${chips}<span class="mut">共 ${s.total||0} 项 · 生成于 ${escMd(d.generated_at||'')}</span></div>` +
    `<table class="t"><tr><th>资产</th><th>名称</th><th>档位</th><th>使用/失败</th><th>失败率</th><th>闲置</th><th>判定理由</th></tr>${rows}</table>`;
}

// ── P0-3 Bad Case 台账（core/badcase.py；收集默认 dry-run，triage 人工关口）──
function _bcSevSt(s){
  const m = { high:['r','高'], medium:['w','中'], low:['g','低'] };
  return `<span class="st ${m[s]?m[s][0]:'g'}">${m[s]?m[s][1]:escMd(s||'?')}</span>`;
}
function _bcStatusSt(s){
  const m = { open:['r','待处理'], resolved:['ok','已解决'], ignored:['g','已忽略'] };
  return `<span class="st ${m[s]?m[s][0]:'g'}">${m[s]?m[s][1]:escMd(s||'?')}</span>`;
}
async function loadOpsBadCases(){
  const box = document.getElementById('ops-badcases');
  if(!box) return;
  try{
    const p = new URLSearchParams();
    const k = (document.getElementById('ops-bc-kind')||{}).value || '';
    const st = (document.getElementById('ops-bc-status')||{}).value || '';
    if(k) p.set('kind', k);
    if(st) p.set('status', st);
    const d = await api('/api/monitor/badcases?'+p.toString());
    const badge = document.getElementById('ops-bc-open');
    const nOpen = (d.summary && d.summary.open) || 0;
    if(badge){ badge.style.display = nOpen>0 ? '' : 'none'; badge.textContent = nOpen+' 待处理'; }
    if(!d.items || !d.items.length){
      box.innerHTML = '<div class="mut" style="padding:10px;font-size:13.5px;">'+
        (d.note ? escMd(d.note) : '暂无 Bad Case（可点「试运行收集」扫描判据面）')+'</div>'; return;
    }
    box.innerHTML = renderOpsBadCases(d);
  }catch(e){
    box.innerHTML = '<div class="mut" style="padding:10px;font-size:13.5px;">Bad Case 数据加载失败：'+escMd(String(e).slice(0,80))+'</div>';
  }
}
function renderOpsBadCases(d){
  const rows = (d.items||[]).map(it=>`
    <tr>
      <td style="font-size:12.5px;white-space:nowrap;">${escMd(it.kind)}<br><span class="mut">${escMd(it.subject||'')}</span></td>
      <td><b>${escMd(String(it.title||'').slice(0,40))}</b><div class="mut" style="font-size:12px;max-width:340px;overflow:hidden;text-overflow:ellipsis;" title="${escMd(it.detail||'')}">${escMd(String(it.detail||'').slice(0,80))}</div></td>
      <td>${_bcSevSt(it.severity)}</td>
      <td style="font-size:12.5px;">×${it.occurrences}</td>
      <td style="font-size:12.5px;color:var(--mut);white-space:nowrap;">${escMd((it.first_seen_at||'').slice(0,10))}<br>→ ${escMd((it.last_seen_at||'').slice(0,10))}</td>
      <td>${_bcStatusSt(it.status)}${it.resolved_by?'<div class="mut" style="font-size:12px;">'+escMd(it.resolved_by)+'</div>':''}</td>
      <td style="white-space:nowrap;">
        ${it.status==='open'
          ? `<button class="btn sm ghost" onclick="triageBadcase(${it.id},'resolved')">解决</button>
             <button class="btn sm ghost" onclick="triageBadcase(${it.id},'ignored')">忽略</button>`
          : `<button class="btn sm ghost" onclick="triageBadcase(${it.id},'open')">重开</button>`}
      </td>
    </tr>`).join('');
  const s = d.summary || {};
  const chips = [['open','待处理','r'],['resolved','已解决','ok'],['ignored','已忽略','g']]
    .map(([k,label,c])=>`<span class="st ${c}" style="margin-right:6px;">${label} ${s[k]||0}</span>`).join('');
  return `<div style="margin-bottom:6px;font-size:12.5px;">${chips}<span class="mut">共 ${s.total||0} 条</span></div>` +
    `<table class="t"><tr><th>类型/主题</th><th>摘要与证据</th><th>严重度</th><th>复现</th><th>首现→最近</th><th>状态</th><th>处理</th></tr>${rows}</table>`;
}
async function runBadcaseCollect(apply){
  const dry = document.getElementById('ops-bc-dryrun');
  const applyBtn = document.getElementById('ops-bc-apply-btn');
  try{
    const r = await api('/api/monitor/badcases/collect', {method:'POST', body: JSON.stringify({apply: !!apply})});
    if(r.error){ toast(r.error); return; }
    if(!apply){
      const pl = r.plan || {};
      const nAct = (pl.new||0) + (pl.recur||0) + (pl.reopen||0);
      if(dry){
        dry.style.display = '';
        dry.innerHTML = `<div class="mut" style="font-size:12.5px;border:1px dashed var(--line);border-radius:6px;padding:8px;">
          试运行结果（未写库）：窗口 ${escMd(String(r.window_days))} 天 · 命中事件 ${(r.summary&&r.summary.total_events)||0} 起 · 主题 ${(r.candidates||[]).length} 个
          <span class="st b" style="margin-left:6px;">新建 ${pl.new||0}</span>
          <span class="st w" style="margin-left:4px;">复现累加 ${pl.recur||0}</span>
          <span class="st r" style="margin-left:4px;">重开 ${pl.reopen||0}</span>
          <span class="st g" style="margin-left:4px;">无新事件 ${pl.stale||0}</span>
          ${nAct>0 ? '<div style="margin-top:4px;">确认无误后点「✅ 确认入库」（同 kind 同 subject 去重累加 occurrences）。</div>' : '<div style="margin-top:4px;">没有需要入库的新事件。</div>'}
        </div>`;
      }
      if(applyBtn) applyBtn.style.display = nAct>0 ? '' : 'none';
    } else {
      const ar = r.apply_result || {};
      toast(ar.skipped ? '试运行未入库' : `已入库：新增 ${ar.inserted||0} · 累加 ${ar.updated||0} · 重开 ${ar.reopened||0}`);
      if(dry) dry.style.display = 'none';
      if(applyBtn) applyBtn.style.display = 'none';
      loadOpsBadCases();
    }
  }catch(e){ toast('收集失败：' + (e.message||e)); }
}
async function triageBadcase(id, status){
  try{
    const r = await api(`/api/monitor/badcases/${id}/triage`, {method:'POST', body: JSON.stringify({status})});
    if(r.error){ toast(r.error); return; }
    toast(status==='open' ? '已重开' : (status==='resolved' ? '已标记解决' : '已忽略'));
    loadOpsBadCases();
  }catch(e){ toast('处理失败：' + (e.message||e)); }
}

// ── P0-b 在线评测回流（core/online_eval.py；采样/自动评/转正全 dry-run 默认）──
async function loadOpsOnlineEval(){
  const box = document.getElementById('ops-online-eval');
  if(!box) return;
  try{
    const d = await api('/api/monitor/online-eval/queue?status=pending&limit=50');
    const badge = document.getElementById('ops-oe-pending');
    const nP = (d.summary && d.summary.by_status && d.summary.by_status.pending) || 0;
    if(badge){ badge.style.display = nP>0 ? '' : 'none'; badge.textContent = nP+' 待标注'; }
    if(!d.items || !d.items.length){
      box.innerHTML = '<div class="mut" style="padding:10px;font-size:13.5px;">'+
        (d.note ? escMd(d.note) : '暂无待标注样本（先「试运行采样」→「确认入队」）')+'</div>'; return;
    }
    box.innerHTML = renderOpsOnlineEval(d);
  }catch(e){
    box.innerHTML = '<div class="mut" style="padding:10px;font-size:13.5px;">加载失败：'+escMd(String(e).slice(0,80))+'</div>';
  }
}
function _oeTypeSt(t){
  const m = { intent:['b','意图'], retrieval:['w','检索'], generation:['g','生成'] };
  return `<span class="st ${m[t]?m[t][0]:'g'}">${m[t]?m[t][1]:escMd(t||'?')}</span>`;
}
function _oeReasonSt(r){
  const m = { neg_feedback:['r','负反馈'], low_conf:['w','低置信'], random_5pct:['b','随机5%'] };
  return `<span class="st ${m[r]?m[r][0]:'g'}">${m[r]?m[r][1]:escMd(r||'?')}</span>`;
}
// 2026-11-08：查询列。**优先显示用户原话**（trace_query_raw）。
// 历史样本（query_raw 列存在之前写入）原话不可恢复，只能显示归一化后的检索串
// —— 这种情况必须显式标注，否则标注员会把 `宽带通信载荷` 当成用户说的是这个词，
// 而用户其实说的是 `宽带载荷`。宁可显示"未记录"，也不要让替换后的串冒充原话。
function _oeQueryCell(it){
  const raw = it.trace_query_raw;
  if(raw){ const s = String(raw); return escMd(s.length>60 ? s.slice(0,60)+'…' : s); }
  const q = it.trace_query;
  if(!q) return '<span class="mut">—</span>';
  const s = String(q);
  return `<span class="mut">${escMd(s.length>40 ? s.slice(0,40)+'…' : s)}（原话未记录·此为归一化检索串）</span>`;
}
function renderOpsOnlineEval(d){
  const s = d.summary || {};
  const chips = Object.keys(s.by_status||{}).map(k=>
    `<span class="st b" style="margin-right:6px;">${escMd(k)} ${s.by_status[k]}</span>`).join('');
  const cov = s.auto_coverage==null ? '—' : Math.round(s.auto_coverage*100)+'%';
  const rows = (d.items||[]).map(it=>`
    <tr>
      <td style="font-size:12.5px;white-space:nowrap;">#${it.id} ${_oeTypeSt(it.sample_type)}<br>${_oeReasonSt(it.sample_reason)}</td>
      <td style="font-size:12.5px;color:var(--mut);">conv ${it.conversation_id||'-'} · msg ${it.message_id||'-'} · qt ${it.query_trace_id||'-'}</td>
      <td style="font-size:12.5px;">${_oeQueryCell(it)}</td>
      <td style="font-size:12.5px;">${it.auto_score==null?'<span class="mut">未评</span>':escMd(String(it.auto_score))}</td>
      <td style="white-space:nowrap;">
        <select id="oe-score-${it.id}" style="width:56px;font-size:12.5px;">
          <option value="">评分</option><option value="1">1</option><option value="2">2</option><option value="3">3</option><option value="4">4</option><option value="5">5</option>
        </select>
        <input id="oe-reason-${it.id}" placeholder="原因（可选）" style="width:90px;font-size:12.5px;">
        <button class="btn sm grn" onclick="submitEvalLabel(${it.id},true)">✓ 提交并批准</button>
        <button class="btn sm ghost" onclick="submitEvalLabel(${it.id},false)">✕ 驳回</button>
      </td>
    </tr>`).join('');
  return `<div style="margin-bottom:6px;font-size:12.5px;">${chips}<span class="mut">共 ${s.total||0} 条 · 自动评覆盖率 ${cov}（分母=可评样本）</span></div>` +
    `<table class="t"><tr><th>队列/类型/理由</th><th>溯源</th><th>查询</th><th>auto</th><th>人工标注（HIL 确认卡）</th></tr>${rows}</table>`;
}
// 标注提交：label 端点建 HIL 确认单（幂等）→ 同卡片按钮直接 decide（批准/驳回）。
async function submitEvalLabel(qid, approve){
  const sc = (document.getElementById('oe-score-'+qid)||{}).value || '';
  const rs = (document.getElementById('oe-reason-'+qid)||{}).value || '';
  if(approve && !sc){ toast('批准需选评分 1-5'); return; }
  try{
    const lr = await api('/api/monitor/online-eval/label',
      {method:'POST', body: JSON.stringify({queue_id: qid, score: parseInt(sc||'0',10)||0, reason: rs})});
    if(lr.error){ toast(lr.error); return; }
    if(lr.idempotent_hit){ toast('该样本已有待确认标注单（幂等命中 #'+lr.confirmation_id+'），请在 HIL 页面处理'); return; }
    const dr = await api(`/api/studio/hil-confirmations/${lr.confirmation_id}/decide`,
      {method:'POST', body: JSON.stringify({approve: !!approve})});
    toast(approve ? ('标注已生效（'+((dr.exec_result||{}).status||'')+'）') : '已驳回（labeled_rejected，不进 dataset）');
    loadOpsOnlineEval();
  }catch(e){ toast('标注失败：' + (e.message||e)); }
}
function _oeDryBox(html){ const d = document.getElementById('ops-oe-dryrun'); if(d){ d.style.display=''; d.innerHTML = html; } }
async function runOnlineEvalSample(apply){
  try{
    const r = await api('/api/monitor/online-eval/sample', {method:'POST', body: JSON.stringify({apply: !!apply})});
    if(r.error){ toast(r.error); return; }
    const btn = document.getElementById('ops-oe-sample-btn');
    if(!apply){
      const n = (r.candidates||[]).length;
      const byReason = {};
      (r.candidates||[]).forEach(c=>{ byReason[c.sample_reason]=(byReason[c.sample_reason]||0)+1; });
      _oeDryBox(`<div class="mut" style="font-size:12.5px;border:1px dashed var(--line);border-radius:6px;padding:8px;">
        试运行采样（未写库）：候选 ${n} 条
        ${Object.keys(byReason).map(k=>'<span class="st b" style="margin-left:6px;">'+escMd(k)+' '+byReason[k]+'</span>').join('')}
        <div style="margin-top:4px;">${n>0?'确认后入队（同键去重）。':'窗口内无候选。'}</div></div>`);
      if(btn) btn.style.display = n>0 ? '' : 'none';
    } else {
      const ar = r.apply_result || {};
      toast(ar.skipped ? '试运行未入队' : '已入队');
      _oeDryBox(''); const d=document.getElementById('ops-oe-dryrun'); if(d) d.style.display='none';
      if(btn) btn.style.display='none';
      loadOpsOnlineEval();
    }
  }catch(e){ toast('采样失败：' + (e.message||e)); }
}
async function runOnlineEvalAuto(apply){
  try{
    const r = await api('/api/monitor/online-eval/auto-eval', {method:'POST', body: JSON.stringify({apply: !!apply})});
    if(r.error){ toast(r.error); return; }
    const btn = document.getElementById('ops-oe-auto-btn');
    if(!apply){
      _oeDryBox(`<div class="mut" style="font-size:12.5px;border:1px dashed var(--line);border-radius:6px;padding:8px;">
        试运行自动评（未写库）：扫到 ${r.scanned||0} 条，可评分 ${(r.items||[]).length} 条
        ${(r.items||[]).slice(0,5).map(x=>'<div>#'+x.queue_id+' → '+escMd(String(x.auto_score))+'</div>').join('')}
        ${(r.failures||[]).length?'<div style="color:var(--orange,#B96A00);">失败 '+r.failures.length+' 条（记入 failures 不补零）</div>':''}</div>`);
      if(btn) btn.style.display = (r.items||[]).length>0 ? '' : 'none';
    } else {
      toast('已写分');
      const d=document.getElementById('ops-oe-dryrun'); if(d) d.style.display='none';
      if(btn) btn.style.display='none';
      loadOpsOnlineEval();
    }
  }catch(e){ toast('自动评失败：' + (e.message||e)); }
}
async function runOnlineEvalPromote(apply){
  try{
    const r = await api('/api/monitor/online-eval/promote', {method:'POST', body: JSON.stringify({apply: !!apply})});
    if(r.error){ toast(r.error); return; }
    const btn = document.getElementById('ops-oe-promote-btn');
    if(!apply){
      const n = (r.items||[]).length;
      _oeDryBox(`<div class="mut" style="font-size:12.5px;border:1px dashed var(--line);border-radius:6px;padding:8px;">
        试运行转正（未写库）：待转正 ${n} 条（仅 labeled_confirmed；auto 分永不自动转正）
        <div style="margin-top:4px;">${n>0?'确认后三分流：intent→intent_samples · retrieval→qrels.jsonl · generation→eval_gen_labels（幂等）。':'暂无 confirmed 样本。'}</div></div>`);
      if(btn) btn.style.display = n>0 ? '' : 'none';
    } else {
      toast(`已转正：intent ${r.intent_samples||0} · qrels ${r.qrels||0} · gen ${r.eval_gen_labels||0}`);
      const d=document.getElementById('ops-oe-dryrun'); if(d) d.style.display='none';
      if(btn) btn.style.display='none';
      loadOpsOnlineEval();
    }
  }catch(e){ toast('转正失败：' + (e.message||e)); }
}

/* ══════════════════════════════════════════════════════════════════
   配置变更台账 + 改后效果判定（2026-10-29）
   ══════════════════════════════════════════════════════════════════
   为什么加：P1-4 的晋升台账（config_history）**后端有、前端无入口**；
   而"改完有没有真的变好"此前无人回答 —— 沙箱只证明"改前没改坏"，
   覆盖不到长尾。判定口径见 core/config_effect.py（前后等长窗口、
   方向敏感：direction=low 越低越好 / high 越高越好）。
   四态：effective 有效 / ineffective 劣化(建议回滚) / mixed 各半需权衡 /
        no_data 无数据 / inconclusive 样本不足。 */
const CFG_EFFECT_LABEL = {
  effective:'有效', ineffective:'劣化·建议回滚', mixed:'有得有失',
  no_data:'无数据', inconclusive:'样本不足', '':'未判定'
};
const CFG_EFFECT_CLS = {
  effective:'ok', ineffective:'r', mixed:'w', no_data:'g', inconclusive:'w', '':'g'
};
async function loadConfigHistory(){
  const box = document.getElementById('ops-config-history');
  const badge = document.getElementById('ops-cfg-badge');
  if(!box) return;
  try{
    const d = await api('/api/config/history?limit=20');
    const rows = (d && d.history) || [];
    if(badge) badge.textContent = `${rows.length} 条`;
    if(!rows.length){
      box.innerHTML = '<div class="mut" style="padding:10px;font-size:13.5px;">暂无配置变更（变更须经 HIL 批准，见 core/config_promotion.py）</div>';
      return;
    }
    box.innerHTML = `<table class="t"><tr><th>时间</th><th>配置项</th><th>旧值 → 新值</th><th>来源</th><th>效果</th><th>操作</th></tr>` +
      rows.map(h=>{
        const v = h.effect_verdict || '';
        const cls = CFG_EFFECT_CLS[v] || 'g';
        const lbl = CFG_EFFECT_LABEL[v] || v;
        const tip = h.effect_detail ? ` title="${escMd(h.effect_detail)}"` : '';
        const checked = h.effect_checked_at ? `<div style="font-size:11.5px;color:var(--mut);">判定于 ${escMd(String(h.effect_checked_at).slice(5,16))}</div>` : '';
        const canRollback = (h.applied !== 0 && h.applied !== false);
        return `<tr>
          <td style="font-size:12.5px;">${escMd(String(h.applied_at||'').slice(5,16))}</td>
          <td><b>${escMd(h.section||'')}.${escMd(h.key||'')}</b></td>
          <td style="font-size:12.5px;">${escMd(String(h.old_value||'').slice(0,18))} → <b>${escMd(String(h.new_value||'').slice(0,18))}</b></td>
          <td style="font-size:12px;color:var(--mut);">${escMd(h.source||'')}${h.applied_by?'·'+escMd(h.applied_by):''}</td>
          <td><span class="st ${cls}"${tip}>${escMd(lbl)}</span>${checked}</td>
          <td>${canRollback ? `<button class="btn sm red" onclick="requestConfigRollback(${Number(h.id)})">回滚</button>` : '<span style="font-size:12px;color:var(--mut);">未应用</span>'}</td>
        </tr>`;
      }).join('') + '</table>';
  }catch(e){
    box.innerHTML = '<div class="mut" style="padding:10px;font-size:13.5px;">台账加载失败</div>';
  }
}
// ★ 2026-11-06 P2：回滚入口。后端 POST /api/config/rollback 已存在，
//   它只会把请求放进 HIL 待批准队列（config_rollback），**批准后才真正回滚**。
async function requestConfigRollback(historyId){
  if(!confirm('确认对该条台账发起回滚？将进入 HIL 待批准队列，批准后才真正生效。')) return;
  try{
    const d = await api('/api/config/rollback', {method:'POST', body: JSON.stringify({history_id: historyId})});
    if(!d || d.ok===false){ toast('回滚申请失败：'+((d&&d.error)||'未知')); return; }
    toast('已入 HIL 待批准队列' + (d.confirmation_id ? ('（确认单 #'+d.confirmation_id+'）') : ''));
    loadConfigHistory();
  }catch(e){ toast('回滚申请失败：'+((e&&e.message)||'请重试')); }
}
async function runConfigEffectCheck(){
  try{
    const d = await api('/api/config/effect-check', {method:'POST', body: JSON.stringify({apply:true})});
    if(!d || d.ok===false){ toast('判定失败：'+((d&&d.reason)||'未知')); return; }
    const c = d.counts || {};
    const summary = Object.keys(c).map(k=>`${CFG_EFFECT_LABEL[k]||k} ${c[k]}`).join(' / ') || '无可判定的变更';
    toast(`判定完成：${summary}`);
    loadConfigHistory();
  }catch(e){
    toast('判定失败，请重试');
  }
}
