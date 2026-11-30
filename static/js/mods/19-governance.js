/* 治理：闸口 / 发布 / 去重合并
 * 由 static/index.html 巨型 inline script 机械切分而来
 * 原行号 8701-8989  ·  全局作用域（非 module），内联 onclick 依赖全局函数名
 */
async function openGovPanel(){
  openPanel('🛡 知识治理健康度', '<div class="loading">指标计算中…</div>');
  const r = await api('/api/governance/metrics?run_shacl=true');
  if(r.error){ document.getElementById('panel-body').innerHTML = `<div class="fempty">加载失败：${esc(r.error)}</div>`; return; }
  const color = {ok:['#2F855A','#E8F5E9'], warn:['#B7791F','#FFF7E0'], alert:['#C53030','#FDE8E8']};
  // P0 反馈（2026-09-09）：每项指标补数据来源口径说明（悬停 ⓘ 查看），消除"一头雾水"
  const srcMap = {
    shacl_violations:   '来源：SHACL 门禁校验结果表（shacl_findings，近 7 天）。本体约束（必填/取值/domain-range）违规在入库闸门记录。',
    trace_coverage:     '来源：查询链路表（query_trace）。有 Trace 记录的查询 / 总查询数——低说明多数查询未走归一化管线。',
    orphan_rate:        '来源：relations 表。一端实体已删除/不存在的关系占比——高说明关系完整性有问题。',
    mapping_coverage:   '来源：词典概念（glossary_concepts）的本体映射字段（maps_to_class/prop/inst 非空占比）。低 = 概念层刚建立，属预期。',
    pending_candidates: '来源：图谱候选（v2g_candidates）中 status=pending 的数量——审核积压指示。',
    low_confidence:     '来源：三元组（triples）confidence<0.7 的占比。',
    deprecated_residue: '来源：已弃用概念（deprecated）的术语仍被图库实体/关系引用的数量——需要迁移到替代概念。',
    homonym_terms:      '来源：同一术语名指向多个概念（glossary_terms 自连接判定）——消歧待处理。',
    mirror_sync:        '来源：triples 中 graph_stored 标记与图库实体/关系的水位差——三元组审核通过后未落图的部分。',
  };
  const label = {ok:'正常', warn:'预警', alert:'告警'};
  const cards = r.items.map(i=>{
    const c = color[i.status]||color.warn;
    return `<div style="border:1px solid var(--line);border-radius:10px;padding:10px 12px;background:#fff;">
      <div style="display:flex;align-items:center;gap:6px;">
        <b style="font-size:13.5px;">${esc(i.name)}</b>
        <span class="info-tip" title="${escA(srcMap[i.key] || '来源：治理指标实时计算（governance.compute_metrics）')}" style="cursor:help;color:var(--blue);font-size:12px;">ⓘ</span>
        <span style="flex:1"></span>
        <span style="font-size:12px;padding:1px 8px;border-radius:8px;background:${c[1]};color:${c[0]};font-weight:600;">${label[i.status]||i.status}</span>
      </div>
      <div style="margin-top:4px;font-size:21px;font-weight:700;color:var(--blue-d);">${i.value!==null&&i.value!==undefined?i.value:'—'}<span style="font-size:12.5px;color:var(--mut);font-weight:400;"> ${i.unit||''}</span></div>
      <div style="font-size:12px;color:var(--mut);">阈值: ${esc(i.threshold||'-')}${i.detail?` · ${esc(i.detail)}`:''}</div>
    </div>`;}).join('');
  const sm = r.summary||{};
  const gm = r.gate_mode||'warn';
  document.getElementById('panel-body').innerHTML = `
    <div style="font-size:13.5px;line-height:1.7;">
      <div style="margin-bottom:10px;padding:8px 12px;background:var(--blue-l);border-radius:8px;font-size:12.5px;color:var(--blue-d);line-height:1.8;">
        <b>本页是什么：</b>知识资产的健康度体检——9 项指标全部<b style="text-decoration:underline;">实时计算自系统数据库</b>（不是外部数据）：词典概念表、图库实体/关系表、三元组表、查询链路表、SHACL 校验结果表。
        每张卡悬停 ⓘ 可看该指标的具体数据来源与口径。阈值触发 预警/告警 状态；SHACL 门禁模式决定违规是仅记录还是阻断入库。
      </div>
      <div style="display:flex;align-items:center;gap:8px;flex-wrap:wrap;margin-bottom:10px;">
        <span class="tag">正常 ${sm.ok||0} · 预警 ${sm.warn||0} · 告警 ${sm.alert||0}</span>
        <span style="flex:1"></span>
        <span style="font-size:12.5px;color:var(--mut);">SHACL 门禁</span>
        <select id="gov-gate-mode" onchange="govSetGateMode(this.value)" style="border:1px solid var(--line);border-radius:6px;padding:3px 6px;font-size:13.5px;">
          ${['off','warn','enforce'].map(m=>`<option value="${m}" ${m===gm?'selected':''}>${m==='off'?'off 关闭':m==='warn'?'warn 记录':'enforce 阻断'}</option>`).join('')}
        </select>
      </div>
      <div style="display:grid;grid-template-columns:1fr 1fr;gap:8px;">${cards}</div>
      <div style="margin-top:12px;font-size:12.5px;color:var(--mut);">生成时间 ${esc(r.generated_at||'')} · 追溯覆盖度/映射覆盖率低 = 概念层刚上线，属预期；孤立率高 = 检查导入的关系完整性。</div>
      <div style="margin-top:10px;display:flex;gap:8px;flex-wrap:wrap;">
        <button class="btn sm" onclick="govReleaseModal()">🏷 本体发布快照</button>
        <button class="btn sm ghost" onclick="govShaclCheck()">🔍 SHACL 校验</button>
        <button class="btn sm ghost" onclick="openGovPanel()">🔄 刷新</button>
      </div>
    </div>`;
}
async function govSetGateMode(mode){
  const r = await api('/api/governance/gate-mode', {method:'PUT', body:JSON.stringify({mode})});
  if(r.error){ toast('失败：'+r.error); return; }
  toast(`✅ 门禁模式 = ${mode}${mode==='enforce'?'（违规将阻断审批）':''}`);
}
// ── 2026-09-13 SHACL 全量数据校验分析界面（复用后端 /api/governance/shacl-check）──
async function govShaclCheck(){
  const panel = document.getElementById('panel-body'); if(!panel) return;
  const old = document.getElementById('gov-shacl-r'); if(old) old.remove();
  const wrap = document.createElement('div'); wrap.id='gov-shacl-r';
  wrap.style.cssText='margin-top:12px;border:1px solid var(--line);border-radius:10px;overflow:hidden;background:#fff;';
  panel.appendChild(wrap);
  wrap.innerHTML = '<div class="loading" style="padding:20px;text-align:center;">SHACL 全量校验中（含必填/取值/domain-range/基数）…</div>';
  const r = await api('/api/governance/shacl-check', {method:'POST', body:'{}'});   // 该端点为 POST
  if(r.error){ wrap.innerHTML = `<div style="padding:16px;color:#C53030;">校验失败：${esc(r.error)}</div>`; return; }
  const okC = r.conforms === true;
  const vs = r.violations || [];
  const dist = r.distribution || [];
  const dl = '/api/knowledge/ontology/shacl';
  wrap.innerHTML = `
    <div style="padding:10px 12px;display:flex;align-items:center;gap:10px;border-bottom:1px solid var(--line);background:${okC?'#E8F5E9':'#FDE8E8'};">
      <b style="font-size:14.5px;color:${okC?'#2F855A':'#A31F1F'};">${okC?'✅ 数据符合本体约束':'⚠ 发现 '+esc(String(r.violation_n||vs.length))+' 条 SHACL 违规'}</b>
      <span style="flex:1"></span>
      <a class="btn sm ghost" href="${dl}" target="_blank" download="shacl-shapes.ttl">⤓ 导出 SHACL shapes (Turtle)</a>
      <button class="btn sm" onclick="govShaclCheck()">🔄 重新校验</button>
      <button class="btn sm ghost" onclick="govShaclClose()">✕</button>
    </div>
    <div style="padding:8px 12px;font-size:12.5px;color:var(--mut);border-bottom:1px solid var(--line);">
      门禁模式 <b>${esc(r.mode||'-')}</b>
      ${r.skipped ? (' · 校验已跳过（'+esc(r.reason||'')+'）') : (' · 检查 <b>'+(r.total_checked!=null?r.total_checked:0)+'</b> 三元组 · 违规 <b>'+(r.violation_n||0)+'</b>')}
    </div>
    ${dist.length?`
    <div style="padding:8px 12px;border-bottom:1px solid var(--line);">
      <b style="font-size:12.5px;">违规分布（Top）</b>
      <div style="margin-top:4px;">${dist.map(([k,n])=>`<div style="font-size:12.5px;color:#444;line-height:1.7;"><span style="color:var(--mut);">${esc(String(n))}×</span>　${esc(k)}</div>`).join('')}</div>
    </div>`:''}
    <div style="padding:8px 12px;max-height:300px;overflow:auto;">
      <b style="font-size:12.5px;">违规明细</b>
      ${vs.length ? vs.map(v=>`<div style="margin-top:6px;padding:6px 8px;background:#FFF9FB;border:1px solid #F3D0D0;border-radius:6px;font-size:12.5px;line-height:1.6;">
        <div><b style="color:#A31F1F;">${esc(v.subject||'-')}</b> <span style="color:var(--mut);">· ${esc(v.severity||'Violation')}</span></div>
        <div style="color:#5a3b3b;">${esc(v.message||'')}</div>
        <div style="color:var(--mut);font-size:12px;">path: ${esc(v.path||'-')}</div>
        ${govIsEntitySubject(v.subject) ? `<div style="margin-top:5px;text-align:right;"><button class="btn sm ghost" style="color:var(--blue-d);padding:1px 8px;" onclick="govOpenFix('${escQ(v.subject)}')">📌 定位修复</button></div>` : ''}
      </div>`).join('')
      : (r.skipped ? '' : '<div style="padding:8px;color:var(--mut);">✅ 无违规</div>')}
    </div>`;
}
function govShaclClose(){ const el=document.getElementById('gov-shacl-r'); if(el) el.remove(); }

// ── 2026-09-13 SHACL 违规「定位修复」：从违规 subject IRI 反查实体 → 复用图谱实例编辑 Schema+保存 API ──
function govIsEntitySubject(sub){ return String(sub||'').indexOf('ent/') >= 0; }
function govEntityIdFromSubject(sub){
  const s = String(sub||''), i = s.indexOf('ent/');
  if(i < 0) return '';
  const raw = s.slice(i+4);
  try{ return decodeURIComponent(raw); }catch(e){ return raw; }
}
function govFixPropRow(p, val){
  const required = p.required ? '<span style="color:var(--amb);margin-left:2px;">*</span>' : '';
  const typeLabel = p.type && p.type!=='xsd:string' ? `<span title="本体类型 ${escA(p.type)}" style="font-size:12px;color:var(--blue-d);margin-left:2px;">${esc(p.type.replace('xsd:',''))}</span>` : '';
  const unit = p.unit ? `<span title="单位 ${escA(p.unit)}" style="font-size:12px;color:var(--amber-d,#8a5a00);margin-left:3px;">${esc(p.unit)}</span>` : '';
  let input;
  if((p.allowed_values||[]).length){
    input = `<select class="govfx-val" data-name="${escA(p.name)}" style="border:1px solid var(--line);border-radius:5px;padding:4px 8px;font-size:12.5px;flex:1;background:#fff;">
      ${p.allowed_values.map(v=>`<option value="${escA(v)}" ${String(v)===String(val)?'selected':''}>${esc(v)}</option>`).join('')}
    </select>`;
  } else {
    const m={'xsd:int':'number','xsd:decimal':'number','xsd:float':'number','xsd:double':'number','xsd:dateTime':'datetime-local','xsd:date':'date','xsd:boolean':'checkbox','int':'number','decimal':'number','float':'number','double':'number','dateTime':'datetime-local','date':'date','boolean':'checkbox','bool':'checkbox'};
    const t = m[p.type]||'text';
    if(t==='checkbox'){
      input = `<input type="checkbox" class="govfx-val" data-name="${escA(p.name)}" ${String(val)==='true'||val===true?'checked':''} style="flex:1;">`;
    } else {
      const step = (p.type==='xsd:decimal'||p.type==='xsd:float'||p.type==='xsd:double') ? ' step="any"' : '';
      input = `<input class="govfx-val" data-name="${escA(p.name)}" type="${t}"${step} value="${escA(val==null?'':String(val))}" placeholder="${escA(p.description||'')}" style="border:1px solid var(--line);border-radius:5px;padding:4px 8px;font-size:12.5px;flex:1;">`;
    }
  }
  const help = p.description ? `<span class="info-tip" title="${escA(p.description)}">ⓘ</span>` : '';
  return `<div style="display:flex;gap:6px;margin-bottom:5px;align-items:center;">
    <span style="width:84px;font-size:12.5px;color:var(--blue-d);white-space:nowrap;overflow:hidden;text-overflow:ellipsis;" title="${escA(p.name)}">${esc(p.name)}${required}</span>
    ${input}${typeLabel}${unit}${help}
  </div>`;
}
async function govOpenFix(subject){
  const id = govEntityIdFromSubject(subject);
  if(!id){ toast('该违规非实体实例级（subject 无法解析），请到本体模型/数据整理页处理'); return; }
  const wrap = document.getElementById('gov-shacl-r'); if(!wrap) return;
  wrap.innerHTML = '<div class="loading" style="padding:20px;text-align:center;">加载实体与本体属性 Schema…</div>';
  try{
    const e = await api('/api/knowledge/entities/' + encodeURIComponent(id));
    if(e.error){ wrap.innerHTML = `<div style="padding:16px;color:#C53030;">实体不存在：${esc(String(e.error))}</div>`; return; }
    const type = e.entity_type || '';
    const schema = await api('/api/knowledge/graph/data-properties?type=' + encodeURIComponent(type));
    let cur = {}; try{ cur = JSON.parse(e.properties||'{}')||{}; }catch(x){}
    const rows = schema.length ? schema.map(p=>govFixPropRow(p, cur[p.name])).join('')
      : '<div style="color:var(--mut);font-size:12.5px;padding:6px 0;">该实体类型未定义本体数据属性，可直接保存或到知识图谱操作。</div>';
    wrap.innerHTML = `
      <div style="padding:10px 12px;display:flex;align-items:center;gap:8px;border-bottom:1px solid var(--line);background:var(--blue-l);">
        <b style="font-size:14.5px;color:var(--blue-d);">📌 修复违规实体 · ${esc(e.name||id)}</b>
        <span style="flex:1"></span>
        <button class="btn sm ghost" onclick="govShaclCheck()">↩ 返回校验结果</button>
      </div>
      <div style="padding:10px 12px;font-size:12.5px;color:#444;line-height:1.8;">
        <div>🧬 类型 <span class="tag" style="color:var(--blue-d);">${esc(type||'(未标注)')}</span> · <span style="color:var(--mut);">id ${esc(id)}</span></div>
        <div style="margin-top:8px;"><b style="color:var(--blue-d);">🏷 本体受控属性（属性名与取值受本体约束）</b></div>
        <div style="margin-top:4px;">${rows}</div>
        <input type="hidden" id="gov-fix-id" value="${escA(id)}">
        <div style="margin-top:10px;text-align:right;"><button class="btn grn" onclick="govSaveFix()">💾 保存并重新校验</button></div>
      </div>`;
  }catch(err){ wrap.innerHTML = `<div style="padding:16px;color:#C53030;">修复面板加载失败：${esc(err.message||err)}</div>`; }
}
async function govSaveFix(){
  const idEl = document.getElementById('gov-fix-id'); if(!idEl) return;
  const id = idEl.value; if(!id){ toast('缺少实体 id'); return; }
  if(typeof branchWritable==='function' && !branchWritable()) return;
  const props = {};
  const touched = [];
  document.querySelectorAll('#gov-shacl-r .govfx-val').forEach(el=>{
    const k = el.dataset.name; if(!k) return;
    touched.push(k);
    let v = el.type==='checkbox' ? (el.checked?'true':'false') : el.value;
    // 显式判空（不用 != null）：空串表示「清空该属性」，必须与「未渲染」区分开——
    // 旧实现 v !== '' 直接跳过 ⇒ SHACL 报「必须为空/缺失」的违规永远修不掉。
    if(v !== null && v !== undefined && String(v).trim() !== '') props[k] = v;
  });
  const e = await api('/api/knowledge/entities/' + encodeURIComponent(id));
  if(e.error){ toast('实例加载失败：'+(e.error||'')); return; }
  // ★ 2026-11-30：PUT 是整表替换。旧实现只把「本体 schema 渲染出的字段」当 properties 发上去，
  //   任何 schema 之外既有属性（导入附加属性、别名等）都会被静默抹掉——用户只想修一条 SHACL 违规，
  //   却丢了数据。这里以库里现有 properties 为底，只覆盖用户实际编辑的键，清空的键才删除。
  let curProps = {};
  try{
    curProps = (typeof e.properties === 'string' ? JSON.parse(e.properties||'{}') : (e.properties||{})) || {};
  }catch(x){ curProps = {}; }
  const merged = Object.assign({}, curProps);
  Object.keys(props).forEach(k=>{ merged[k] = props[k]; });
  touched.forEach(k=>{ if(!(k in props)) delete merged[k]; });
  const br = (typeof getCurrentBranch==='function') ? getCurrentBranch() : 'dev';
  const r = await api('/api/knowledge/graph/nodes/' + encodeURIComponent(id), {method:'PUT', body:JSON.stringify({name:e.name||id, entity_type:e.entity_type||'', properties:merged, branch:br})});
  if(r.error){ toast('保存失败：'+(typeof r.error==='string'?r.error:JSON.stringify(r.error))); return; }
  toast('✅ 实体已更新，重新校验中…');
  govShaclCheck();
}

function govReleaseModal(){
  const html = `<div style="font-size:13.5px;line-height:1.7;">
    <div style="background:#FFF7E0;border-radius:8px;padding:8px 10px;margin-bottom:10px;font-size:12.5px;">
      发布 = 冻结当前 OWL + SHACL 产物为不可变快照。存在 SHACL Violation 时会被拦截。
      major=语义变更（改定义/公理）· minor=新增 · patch=笔误。
    </div>
    <div><b>版本（SemVer）*</b></div>
    <input id="gov-rel-ver" placeholder="1.0.0" style="width:100%;border:1px solid var(--line);border-radius:6px;padding:6px 10px;margin-top:4px;">
    <div style="margin-top:8px;"><b>发布说明</b></div>
    <textarea id="gov-rel-note" rows="2" style="width:100%;border:1px solid var(--line);border-radius:6px;padding:6px 10px;margin-top:4px;"></textarea>
    <div style="margin-top:12px;text-align:right;"><button class="btn" onclick="govReleaseSubmit()">发布</button></div>
  </div>`;
  openPanel('本体发布快照', html);
}
async function govReleaseSubmit(){
  const body = { version:(document.getElementById('gov-rel-ver')||{}).value||'',
                 note:(document.getElementById('gov-rel-note')||{}).value||'' };
  const r = await api('/api/governance/ontology/release', {method:'POST', body:JSON.stringify(body)});
  if(r.error){ toast('失败：'+(typeof r.error==='string'?r.error:JSON.stringify(r.error))); return; }
  toast(`✅ 已发布 ${r.version}（OWL ${Math.round((r.owl_bytes||0)/1024)}KB · SHACL ${Math.round((r.shacl_bytes||0)/1024)}KB）`);
  closePanel();
}

let dupFilter = 'pending';
let dupChannel = '';   // S5：灰区来源筛选 ''|doc|sysml|cross（SysML 通道入库后自动生效）
let _dup = { page:1, size:15 };
async function loadDuplicates(status, channel) {
  dupFilter = status || dupFilter;
  if(channel !== undefined) dupChannel = channel;
  const el = document.getElementById('dup-panel');
  el.innerHTML = '<div class="loading">加载中…</div>';
  try {
    const [dups, merges] = await Promise.all([
      api(`/api/knowledge/entity-dups`),
      api('/api/knowledge/entity-merges?limit=500'),
    ]);
    // ★ 2026-11-30：api() 在非 2xx 时 resolve {error}，旧实现直接当数据用 ⇒ 空数组 +
    //   「✅ 重复消歧已清零」的假全清。治理页面上的假全清比报错更危险，必须先判错。
    const _dupErr = dups && dups.error, _mrgErr = merges && merges.error;
    if(_dupErr || _mrgErr){
      el.innerHTML = `<div style="padding:12px;color:#C53030;font-size:13px;line-height:1.8;">
        ⚠ 去重数据加载失败：${esc(String(_dupErr || _mrgErr))}
        <div style="color:var(--mut);font-size:12.5px;margin-top:4px;">此处不显示「已清零」——请稍后重试。</div></div>`;
      return;
    }
    // Q2：统一口径（entity-dups 待审全量 pending；entity-merges 返回 {items,total}）
    const mergeList = Array.isArray(merges) ? merges : (merges.items||[]);
    const autoAll = mergeList.filter(m=>m.operator==='auto'&&m.status==='merged');
    const autoM = autoAll.slice(0,10);
    const history = mergeList.slice(0,500);
    // S5：channel 解析与过滤（提升至 filterRow 之前供计数使用；channel 字段后端入库后自动生效）
    const chOf = d => { try{ const ev=JSON.parse(d.evidence||'{}'); const a=ev.a&&ev.a.channel, b=ev.b&&ev.b.channel;
      if(a&&b) return a!==b ? 'cross' : a; return b||a||'doc'; }catch(e){ return 'doc'; } };
    const pendingAll = (dups.duplicates||[]).filter(d=>d.status==='pending');
    const chCount = {doc:0, sysml:0, cross:0};
    pendingAll.forEach(d=>{ chCount[chOf(d)] = (chCount[chOf(d)]||0)+1; });
    const pending = pendingAll.filter(d=>!dupChannel || chOf(d)===dupChannel);
    // 过滤按钮组
    const filterRow = `<div style="display:flex;gap:6px;align-items:center;margin-bottom:10px;flex-wrap:wrap;">
      <button class="btn sm ${dupFilter==='pending'?'':'ghost'}" onclick="loadDuplicates('pending')">⏳ 待审（${pending.length}）</button>
      <button class="btn sm ${dupFilter==='auto'?'':'ghost'}" onclick="loadDuplicates('auto')">🤖 自动合并（${autoAll.length}）</button>
      <button class="btn sm ${dupFilter==='history'?'':'ghost'}" onclick="loadDuplicates('history')">📋 合并历史（${mergeList.length}）</button>
      <button class="btn sm" onclick="triggerDupDetect()">🔍 触发检测</button>
      <span style="flex:1"></span>
      <span style="font-size:12.5px;color:var(--mut);">${
        pendingAll.length ? (pending.length > 0 ? pending.length+' 候选待审' : '✅ 全部已处理') : '暂无数据'
      }</span>
    </div>`;
    if(dupFilter==='pending') {
      // S5：来源筛选行（channel 计数见上；SysML 通道入库后自动生效）
      const chRow = `<div style="display:flex;gap:6px;align-items:center;margin-bottom:8px;flex-wrap:wrap;">
        <span style="font-size:12.5px;color:var(--mut);">来源：</span>
        ${[['','全部'],['doc','📄 文档'],['sysml','⌨ SysML'],['cross','🔗 跨源']].map(([v,l])=>
          `<button class="fchip ${dupChannel===v?'on':''}" onclick="loadDuplicates('pending','${v}')" title="${v==='cross'?'两侧来源通道不同（如 文档⇄SysML）：跨源对齐卡片':v==='sysml'?'SysML 建模通道候选（锚点直通，正常不进重复消歧队列）':'文档抽取通道候选'}">${l} <b>${v===''?pendingAll.length:chCount[v]||0}</b></button>`).join('')}
      </div>`;
      if(!pending.length) { el.innerHTML = filterRow + chRow + '<div class="fempty">✅ <b style="color:var(--grn,#2f855a);font-weight:500;">重复消歧已清零</b>——身份判定完成，下一步处理属性矛盾；无待落图则走「发布」站。<br><button class="btn sm" onclick="fusNav(Array.from(document.querySelectorAll(\'.fus-nav-btn\')).find(b=>b.dataset.fpane===\'conflict\'),\'conflict\')">去属性融合 →</button> <button class="btn sm ghost" onclick="fusNav(Array.from(document.querySelectorAll(\'.fus-nav-btn\')).find(b=>b.dataset.fpane===\'pub\'),\'pub\')">去发布 →</button></div>'; return; }
      // 批量操作栏（行业：高相似度批量合并降低人工瓶颈；合并属破坏性操作需确认）
      const pPages = Math.max(1, Math.ceil(pending.length / _dup.size));
      if(_dup.page > pPages) _dup.page = pPages;
      const items = pending.slice((_dup.page-1)*_dup.size, _dup.page*_dup.size);
      const batchBar = `<div style="display:flex;gap:8px;align-items:center;margin-bottom:8px;font-size:12.5px;flex-wrap:wrap;">
        <label style="display:flex;align-items:center;gap:4px;"><input type="checkbox" id="dup-check-all" onchange="dupToggleAll(this)"> 全选</label>
        <button class="btn sm grn" onclick="dupBatchReview('confirm')">✅ 批量合并</button>
        <button class="btn sm red" onclick="dupBatchReview('reject')">🚫 批量驳回</button>
        <span style="color:var(--mut);">勾选后按「保留方优先」规则批量处理（属性融合 + 关系重指向，可审计撤销）</span>
      </div>`;
      // P1-4：从后端取真实分档阈值（消除前后端两份口径）
    try {
      const th = await api('/api/knowledge/fusion/status');
      if(th && th.thresholds){
        window.__dupThresholds = th.thresholds;
      }
    }catch(e){ /* 读不到则用前端回落值 0.9/0.7 */ }
    el.innerHTML = filterRow + batchBar + items.map(d=>{
        const ev = JSON.parse(d.evidence||'{}');
        const keepN = ev.keep_name || d.keep_id.slice(0,10);
        const dupN = ev.dup_name || d.dup_id.slice(0,10);
        const score = parseFloat(d.score||0);
        // P1-4（2026-10-11）：分档阈值与后端同源，不再各写一份。
        //   此前前端硬编码 0.9/0.75、后端实际 0.9/0.7（staging_fuse 的 DB settings
        //   覆盖了 entity_resolver 内置的 0.92/0.62）⇒ 0.70~0.75 的候选在界面显示「中」
        //   但后端按「低」处理，用户看到的分档与真实判定不一致。
        //   优先读后端返回的 thresholds（_entity_merge_thresholds），
        //   读不到再回落 0.9/0.7（与后端默认同值）。
        const _TH = window.__dupThresholds || {auto: 0.9, flag: 0.7};
        const lvl = score>=_TH.auto ? ['high','var(--red)','高']
                  : score>=_TH.flag ? ['mid','var(--amb)','中']
                  : ['low','var(--grn)','低'];
        // S5：来源通道徽标（SysML 通道候选入库后自动显示；两侧通道不同 = 跨源对齐卡片）
        const _ch = chOf(d);
        // 工序② LLM 成对判定（消歧+对齐+冲突裁决+理由+置信度）——审核溯源
        const lv = ev.llm_verdict;
        let llmHtml = '';
        if(lv && lv.verdict){
          const vColor = lv.verdict==='merge' ? 'var(--grn)' : 'var(--blue-d)';
          const vLabel = lv.verdict==='merge' ? '🤖 建议合并' : '✅ 不同实体';
          const aligns = lv.alignment||{};
          const conflicts = (lv.conflict||[]).map(c=>`<span style="font-size:12px;color:var(--amb);">⚔️${esc(c.field||'')}→采纳${esc(c.take||'')}</span>`).join(' ') || '';
          llmHtml = `<div style="margin-top:4px;border:1px dashed ${vColor}66;border-radius:6px;padding:5px 8px;background:#fafaf7;font-size:12.5px;">
            <div><span class="tag" style="border-color:${vColor};color:${vColor};font-size:12px;">${vLabel}</span> <span style="color:var(--mut);font-size:12px;">置信度 ${(lv.confidence||0).toFixed(2)}</span> ${conflicts}</div>
            <div style="color:var(--mut);margin-top:2px;">消歧：${esc(lv.disambiguation||'')}</div>
            ${aligns.reason?`<div style="color:var(--mut);">对齐：${esc(aligns.reason)}</div>`:''}
            ${lv.degraded?`<div style="color:var(--red);font-size:12px;">⚠ LLM 不可用，已降级人工裁决</div>`:''}
          </div>`;
        } else if(lv && lv.degraded){
          llmHtml = `<div style="margin-top:4px;border:1px dashed var(--amb);border-radius:6px;padding:5px 8px;background:#fafaf7;font-size:12px;color:var(--red);">⚠ LLM 不可用，已降级：人工直接裁决（不影响流程）</div>`;
        }
        return `<div class="fcard ${_ch==='cross'?'cross':lvl[0]}" id="gc-${d.id}">
          <div style="display:flex;gap:8px;align-items:flex-start;">
          <input type="checkbox" class="dup-check" value="${d.id}" style="margin-top:3px;">
          <div style="flex:1;">
            <div style="display:flex;align-items:center;gap:6px;flex-wrap:wrap;margin-bottom:3px;">
              <span class="fpill ${_ch==='cross'?'amb':_ch==='sysml'?'':'gray'}">${_ch==='cross'?'🔗 跨源对齐':_ch==='sysml'?'⌨ SysML 通道':'📄 文档'}</span>
              <span class="fpill ${lvl[0]==='hi'?'amb':lvl[0]==='low'?'grn':'gray'}" title="档位切分点（不是精度百分比）。Neo4j 官方口径：score cutoff ≠ precision；详见「📊 评分卡」">档位${lvl[2]}</span>
              <button class="btn sm ghost" style="padding:1px 6px;font-size:12px;" onclick="dupScoreToggle(${d.id})" title="逐维度得分明细：哪个维度把分数推上去的">📊 评分卡</button>
            </div>
            <div style="font-size:13.5px;"><b style="color:var(--grn,#2f855a);">${esc(keepN)}</b> <span style="color:var(--mut);font-size:12.5px;">(${esc(d.keep_id.slice(0,10))})</span> <span style="color:var(--mut);">⇄</span> <b style="color:var(--red);">${esc(dupN)}</b> <span style="color:var(--mut);font-size:12.5px;">(${esc(d.dup_id.slice(0,10))})</span></div>
            ${dupScoreCard(d, ev, _TH)}
            ${llmHtml}
          </div>
          <div style="display:flex;flex-direction:column;gap:4px;align-items:flex-end;">
            <button class="btn sm ghost" onclick="dupEvidence('${escQ(d.keep_id)}','${escQ(d.dup_id)}')" title="查看完整证据与来源上下文">📋 证据</button>
            ${lv && lv.verdict==='separate'
              ? `<button class="btn sm grn" onclick="dupReview(${d.id},'reject')" title="LLM 判定为不同实体：采纳即驳回合并候选">✅ 采纳(不同)</button>`
              : `<button class="btn sm grn" onclick="dupReview(${d.id},'confirm')" title="采纳 LLM/规则建议：合并候选（属性融合+关系重指向）">✅ 采纳</button>`}
            <button class="btn sm ghost" style="color:var(--blue-d);" onclick="dupReview(${d.id},'relate')" title="P2-7：两者相关但**不是同一实体**（如部件⊂分系统、母子公司），标记为关联而非合并">🔗 判为相关</button>
            <button class="btn sm ghost" style="color:var(--red);" onclick="dupReview(${d.id},'reject')">🚫 驳回</button>
          </div>
          </div>
        </div>`;
      }).join('') + `<div style="display:flex;justify-content:flex-end;margin-top:6px;"><div id="dup-pager" style="display:flex;align-items:center;gap:6px;flex-wrap:wrap;"></div></div>`;
      renderPagerBar({
        el: document.getElementById('dup-pager'), total: pending.length, page: _dup.page, size: _dup.size,
        onPage: p => { _dup.page = p; loadDuplicates('pending'); },
        onSize: s => { _dup.size = s; _dup.page = 1; loadDuplicates('pending'); }
      });
    } else if(dupFilter==='auto') {
      if(!autoM.length) { el.innerHTML = filterRow + '<div style="color:var(--mut);font-size:13.5px;">暂无自动合并记录</div>'; return; }
      const hint = autoAll.length > autoM.length ? `<div style="font-size:12.5px;color:var(--mut);margin-bottom:6px;">共 ${autoAll.length} 条自动合并，显示最近 ${autoM.length} 条</div>` : '';
      el.innerHTML = filterRow + hint + autoM.map(m=>`
        <div style="border:1px solid var(--grn);border-radius:8px;padding:6px 10px;margin-bottom:4px;display:flex;gap:8px;align-items:center;font-size:13.5px;background:var(--green-l);">
          <span style="flex:1;"><b>${esc(m.keep_name||m.keep_id.slice(0,10))}</b> ← <b style="color:var(--red);">${esc(m.dup_name||m.dup_id.slice(0,10))}</b> · score ${m.score} · ${m.method} · <small style="color:var(--mut);">${(m.created_at||'').slice(0,16)}</small></span>
          <button class="btn sm red" onclick="rollbackMerge(${m.id})">↩ 撤销</button>
        </div>`).join('');
    } else {
      if(!history.length) { el.innerHTML = filterRow + '<div style="color:var(--mut);font-size:13.5px;">暂无合并记录</div>'; return; }
      const hint = merges.length > history.length ? `<div style="font-size:12.5px;color:var(--mut);margin-bottom:6px;">共 ${merges.length} 条合并记录，显示最近 ${history.length} 条</div>` : '';
      el.innerHTML = filterRow + hint + history.map(m=>`
        <div style="border:1px solid var(--line);border-radius:8px;padding:6px 10px;margin-bottom:4px;font-size:12.5px;display:flex;gap:8px;align-items:center;">
          <span class="st ${m.status==='merged'?'ok':'w'}">${m.status==='merged'?'已合并':'已撤销'}</span>
          <span style="flex:1;"><b>${esc(m.keep_name||m.keep_id.slice(0,10))}</b> ← ${esc(m.dup_name||m.dup_id.slice(0,10))} · ${m.operator} · <small style="color:var(--mut);">${(m.created_at||'').slice(0,16)}</small></span>
          ${m.status==='merged'?`<button class="btn sm red" onclick="rollbackMerge(${m.id})">↩ 撤销</button>`:''}
        </div>`).join('');
    }
    // 🏷 实体别名面板（与重复消歧同屏加载）——2026-10-11 新增
    try { loadEntityAliases(); } catch(e) { /* 面板不在 DOM 时静默跳过 */ }
  } catch(e) { el.innerHTML = `<div style="color:var(--red);font-size:13.5px;">加载失败：${e.message}</div>`; }
}
// 批量处理消歧候选（confirm=合并 / reject=驳回；逐条调用后端，任一失败不影响其余）
function dupToggleAll(cb) {
  document.querySelectorAll('.dup-check').forEach(x=>{ x.checked = cb.checked; });
}
async function dupBatchReview(action) {
  if(!branchWritable()) return;
  const ids = Array.from(document.querySelectorAll('.dup-check:checked')).map(x=>parseInt(x.value));
  if(!ids.length) { toast('请勾选要处理的消歧候选'); return; }
  if(action==='confirm' && !(await confirmDialog(`批量合并 ${ids.length} 对候选实体？\n将按「保留方优先」规则融合属性、关系重指向、源实体软删除（可审计、可撤销）。`, {okText:'批量合并'}))) return;
  if(action==='reject' && !(await confirmDialog(`批量驳回 ${ids.length} 条消歧候选？`, {okText:'批量驳回'}))) return;
  let ok = 0, auto = 0, fail = 0; const fails = [];
  for(const cid of ids){
    try {
      const r = await api(`/api/knowledge/entity-dups/${cid}/review`, {method:'POST', body:JSON.stringify({action})});
      if(r && !r.error && r.auto_rejected) { auto++; continue; }
      if(r && !r.error) { ok++; continue; }
      fail++; fails.push((r&&r.error)||'未知错误');
    } catch(e) { fail++; fails.push(e.message||'网络错误'); }
  }
  let tip = ok>0 ? `✅ 批量${action==='confirm'?'合并':'驳回'} ${ok} 条` : `🚫 批量${action==='confirm'?'合并':'驳回'}未生效`;
  if(auto>0) tip += `；${auto} 条源实体缺失已自动清理`;
  if(fail>0) tip += `；${fail} 条失败${fails.length?`（${fails[0]}${fails.length>1?'等':''}）`:''}`;
  toast(tip);
  loadDuplicates(); loadReviewQueue(); loadKBStats();
}
async function triggerDupDetect() {
  if(!branchWritable()) return;
  toast('🔍 正在检测重复实体（blocking + 双判据评分）…');
  try {
    const r = await api('/api/knowledge/entity-dups/detect', {method:'POST'});
    toast(`🔍 检测完成：候选 ${r.candidates} / 自动合并 ${r.auto_merged}`);
    loadDuplicates();
    loadReviewQueue();
  } catch(e) { toast('检测失败：'+e.message); }
}
async function dupReview(cid, action) {
  if(!branchWritable()) return;
  // P2-4（2026-10-11）：**单条采纳/关联加二次确认**。
  //   此前单条 dupReview 直接发请求（批量 dupBatchReview 反而有确认）——
  //   行业反模式「接受比驳回容易」：一键误触就软删实体（虽可撤销，但需再走流程）。
  //   确认文案把**不可逆后果**写清（软删除 + 关系重指向），降低 automation bias
  //   （Thematic/JAMIA 实证：默认动作 + 无确认会显著推高误操作率）。
  if(action==='confirm'){
    const ok = await confirmDialog(
      '确认合并这两个实体？\n\n' +
      '· 保留方属性保持，合并方缺失属性将补入\n' +
      '· 合并方的关系会**重指向**到保留实体\n' +
      '· 合并实体被**软删除**（可审计、可撤销，但需走「合并历史 → 撤销」）\n\n' +
      '若二者其实是「相关但不同实体」（如部件 ⊂ 分系统），请改用「🔗 判为相关」。');
    if(!ok) return;
  }else if(action==='relate'){
    const ok = await confirmDialog(
      '标记为「相关但不是同一实体」？\n\n' +
      '两个实体都会保留，不做任何合并。\n' +
      '用于表达层级关系（部件 ⊂ 分系统）或同族关系（母公司 / 子公司）——\n' +
      '这类关系**不该合并**（Neo4j 官方：不应因共享名称而合并）。');
    if(!ok) return;
  }
  const r = await api(`/api/knowledge/entity-dups/${cid}/review`, {method:'POST', body:JSON.stringify({action})});
  if(r.error) { toast('操作失败：'+r.error); return; }
  toast(action==='confirm' ? '✅ 已合并'
      : action==='relate' ? '🔗 已标记为相关（非同一实体）'
      : '🚫 已驳回');
  loadDuplicates();
  loadReviewQueue();
}
// 消歧证据对比：右侧面板并排展示保留/合并两实体属性 + 合并预览（对齐行业消歧决策视图）
async function dupEvidence(keepId, dupId) {
  try {
    const [k, d] = await Promise.all([
      api('/api/knowledge/entities/' + encodeURIComponent(keepId)),
      api('/api/knowledge/entities/' + encodeURIComponent(dupId)),
    ]);
    // 错误 payload 若被当成实体：parseP 返回 {}、relations 为空 ⇒ 预览显示「无属性差异、无关系」，
    // 用户会据此点合并。必须先拦截（同为 2026-11-30 的「假全清」同类修复）。
    const _evErr = (k && k.error) || (d && d.error);
    if(_evErr){ toast('证据加载失败：' + _evErr); return; }
    const parseP = e => { try { return JSON.parse(e.properties||'{}'); } catch(x) { return {}; } };
    const kp = parseP(k), dp = parseP(d);
    const allKeys = [...new Set([...Object.keys(kp), ...Object.keys(dp)])];
    const rows = allKeys.map(key=>`<tr><td>${esc(key)}</td><td>${esc(kp[key]!==undefined?String(kp[key]):'-')}</td><td>${esc(dp[key]!==undefined?String(dp[key]):'-')}</td></tr>`).join('');
    const relsOf = e => (e.relations||[]).map(r=>`${r.source_name||r.source_id} ${r.relation_type} ${r.target_name||r.target_id}`).join('；') || '无';
    // 合并预览：幸存值规则（保留方优先，缺失由合并方补齐；别名并入）
    const newKeys = Object.keys(dp).filter(kk=>kp[kk]===undefined);
    // P2-3（2026-10-11）：补「**受影响实体清单**」。
    //   此前预览只有 3 个计数（属性 N / 补入 M / 关系重指向 X），用户看不到
    //   「**到底哪些实体会被改动**」——dry-run 的核心诉求是影响面可评估。
    //   参照 Neo4j consolidation「always dry-run first → inspect candidates before applying」。
    const _relList = (arr, who) => (arr||[]).map(r => {
      const s = r.source_name || r.source_id || '?', t = r.target_name || r.target_id || '?';
      return `<li style="margin:1px 0;"><span style="color:var(--mut);">[${esc(who)}]</span> ${esc(s)} <span style="color:var(--mut);">—</span>${esc(r.relation_type||'')}<span style="color:var(--mut);">→</span> ${esc(t)}</li>`;
    }).join('');
    const _relKeep = _relList(k.relations, '保留');
    const _relDup  = _relList(d.relations, '合并');
    const _affected = (k.relations||[]).length + (d.relations||[]).length;
    const mergePreview = `<div style="border:1px dashed var(--blue);border-radius:6px;padding:8px 10px;margin:8px 0;font-size:12.5px;line-height:1.7;">
      <b style="color:var(--blue-d);">🧩 合并预览（幸存值规则：保留方优先，缺失项由合并方补齐）</b>
      <div style="margin-top:4px;">合并后属性 <b>${allKeys.length}</b> 项 · 合并方补入 <b style="color:var(--grn);">${newKeys.length}</b> 项（${newKeys.map(x=>esc(x)).join('、')||'无'}）</div>
      <div>🔗 关系重指向：保留实体关系 ${(k.relations||[]).length} 条 + 合并实体关系 ${(d.relations||[]).length} 条</div>
      <details style="margin-top:6px;border-top:1px dashed var(--line);padding-top:5px;">
        <summary style="cursor:pointer;color:var(--blue-d);font-size:12px;">⚠️ 受影响实体清单（${_affected + 2} 个：1 被软删 + 1 被改写 + ${_affected} 条关系改指向）</summary>
        <div style="margin-top:4px;font-size:12px;">
          <div style="color:var(--red);margin-bottom:2px;">🗑 将被软删除：<b>${esc(d.name)}</b>（${esc(d.id)}）· ${esc(d.entity_type)}</div>
          <div style="color:var(--amb);margin-bottom:4px;">✏️ 属性被改写：<b>${esc(k.name)}</b>（${esc(k.id)}）${newKeys.length?`，补入 ${newKeys.length} 项属性`:'（无新增属性）'}</div>
          <b style="font-size:12px;">🔗 关系端点将被改指向：</b>
          ${_affected ? `<ul style="margin:2px 0 0 14px;padding:0;">${_relKeep}${_relDup}</ul>`
                      : '<div style="color:var(--mut);">无关联关系，不受影响</div>'}
        </div>
      </details>
      <div style="margin-top:4px;">确认合并后：属性融合、关系重指向到保留实体、源实体软删除（可审计、可撤销）。</div>
    </div>`;
    openPanel('🔀 消歧证据对比', `
      ${mergePreview}
      <table class="t">
        <tr><th style="width:90px;">属性</th><th style="color:var(--grn);">保留 ${esc(k.name)}</th><th style="color:var(--red);">合并 ${esc(d.name)}</th></tr>
        ${rows || '<tr><td colspan="3" style="color:var(--mut);">两实体无属性差异</td></tr>'}
      </table>
      <div style="margin-top:8px;font-size:12.5px;color:var(--mut);">
        <div>🧬 保留实体：${esc(k.entity_type)} · 来源 ${esc(k.source_doc||k.source_type||'-')} · 状态 ${esc(k.status)}</div>
        <div>🧬 合并实体：${esc(d.entity_type)} · 来源 ${esc(d.source_doc||d.source_type||'-')} · 状态 ${esc(d.status)}</div>
        <div style="margin-top:4px;">🔗 关系：保留 ${relsOf(k)}</div>
        <div>🔗 关系：合并 ${relsOf(d)}</div>
      </div>
      <div style="margin-top:10px;text-align:right;">
        <button class="btn sm grn" onclick="closePanel();mergeEntities('${escQ(k.id)}','${escQ(d.id)}','${escQ(d.name)}')">✅ 确认合并</button>
      </div>`);
  } catch(e) { toast('证据加载失败：'+e.message); }
}
async function rollbackMerge(mid) {
  if(!(await confirmDialog('撤销合并将恢复被合并实体（软删除→恢复、关系回指）。确认？'))) return;
  const r = await api(`/api/knowledge/entity-merges/${mid}/rollback`, {method:'POST'});
  if(r.error) { toast('撤销失败：'+r.error); return; }
  toast('↩ 合并已撤销');
  loadDuplicates();
}
async function mergeEntities(keep, dup, dupName) {
  if(!(await confirmDialog(`确认将「${dupName}」合并到目标实体？\n属性融合、关系重指向、源实体软删除（可审计）。`))) return;
  const r = await api('/api/knowledge/entities/merge', {method:'POST', body:JSON.stringify({keep_id:keep, dup_id:dup})});
  if(r.error) { toast('合并失败：'+r.error); return; }
  toast(`✅ 已合并：属性融合 ${r.merged_props.length} 项`);
  loadDuplicates(); loadReviewQueue(); loadKBStats();
}

// ── KB-P0：文档管道管理（上传流程 + 进度 + 列表 + 追溯 + 元数据表单）──
let pendingDocFiles = [];   // S4：批量上传队列
let pendingDocFile = null;

// ── 🏷 实体别名管理（entity_aliases）——2026-10-11 新增 ──
// 背景：该表此前**只有写入、没有读取端点也没有 UI**（暗表），真库恒 0 行 ⇒
//      「别名覆盖率」指标一直 N/A、AI 检索的别名召回通道（agent/rag.py:661）恒空。
// 标杆：IBM WKC 官方「术语可编辑 + 改完立刻生效 + 驳回可撤销」。
// 本实现给出最小闭环：列出 → 补录 → 删除 → 一键同步进受控词库。
//
// ⚠️ 口径说明（与术语库 glossary_terms 的关系）：
//    entity_aliases = **运行时别名**（entity_id → mention 原文），随合并/对齐自动产生；
//    glossary_terms  = **受控词表术语**（concept → term），人工维护、跨域通用；
//    两者通过「🔄 同步到词库」单向流动：运行时别名 → 受控词表。
let _aliasData = [];

// ── P2-1（2026-10-11）：逐维度评分卡 ────────────────────────────────────
// 依据 Neo4j 官方「Review needs more than a similarity score」与 Senzing `how`
// 决策树：不要只给一个总分，要让用户看到**哪个维度把分数推上去的**。
//
// 设计要点：
// 1. 三个维度都列出来（含此前**从未渲染**的 nb_score 图邻域），不过滤 0 值；
// 2. 每维标出是否**过 floor**（红/绿），一眼看出"是哪一维拖累了"；
// 3. 折算成 bar 宽度，横向可比；
// 4. 底部注明"分数档位 ≠ 精度保证"（Neo4j 官方口径），防止把 cutoff 读成百分比。
let _dupScoreOpen = {};
const _DUP_FLOOR = { vec: 0.6, fuzzy: 0.6, nb: 0.0 };  // 与后端 _FLOOR_VEC/_FLOOR_FUZZY 同源
function dupScoreToggle(id){
  _dupScoreOpen[id] = !_dupScoreOpen[id];
  loadDuplicates();   // 重渲染（状态挂在闭包，页面级）
}
function dupScoreCard(d, ev, TH){
  if(!_dupScoreOpen[d.id]) return '';
  const _num = v => (v===undefined||v===null||v==='') ? null : parseFloat(v);
  const dims = [
    {k:'向量', key:'vec',      v:_num(ev.vec_score),    floor:_DUP_FLOOR.vec,    tip:'bigram TF 余弦相似度（字符分布接近程度）'},
    {k:'模糊', key:'fuzzy',    v:_num(ev.fuzzy_score), floor:_DUP_FLOOR.fuzzy,  tip:'字符集重叠率 / token 排序 / 部分匹配的加权'},
    {k:'邻域', key:'nb',       v:_num(ev.nb_score),    floor:_DUP_FLOOR.nb,     tip:'图邻域 Jaccard：两者连接的邻居集合重合度（仅当邻域非空时参与打分）'},
  ];
  const rows = dims.map(x => {
    const has = x.v !== null;
    const pass = has && x.v >= x.floor;
    const bar = has ? Math.max(2, Math.round(x.v * 100)) : 0;
    const color = !has ? 'var(--mut)' : pass ? 'var(--grn)' : 'var(--red)';
    const bg = !has ? 'var(--line)' : pass ? '#eaf7ec' : '#fdecec';
    return `<tr title="${escA(x.tip)}">
      <td style="padding:2px 6px;font-size:12px;color:var(--mut);white-space:nowrap;">${x.k}</td>
      <td style="padding:2px 4px;width:96px;">
        <div style="background:${bg};border-radius:3px;height:12px;overflow:hidden;">
          <div style="width:${bar}%;height:100%;background:${color};opacity:.75;"></div>
        </div>
      </td>
      <td style="padding:2px 6px;font-size:12px;color:${color};text-align:right;white-space:nowrap;">${has ? x.v.toFixed(2) : '—'}</td>
      <td style="padding:2px 6px;font-size:12px;white-space:nowrap;">${!has ? '<span style="color:var(--mut)">未参与</span>' : pass ? '<span style="color:var(--grn)">✓ 过阈</span>' : `<span style="color:var(--red)">✗ 低于 ${x.floor}</span>`}</td>
    </tr>`;
  }).join('');
  const _src = (ev.a && ev.a.source_doc) || (ev.b && ev.b.source_doc) || '';
  return `<div style="margin-top:5px;border:1px solid var(--line);border-radius:6px;padding:6px 8px;background:#fbfcfd;">
    <div style="display:flex;align-items:center;gap:6px;margin-bottom:4px;">
      <b style="font-size:12px;color:var(--mut);">📊 逐维度评分明细</b>
      <span class="fpill" title="判定方法（matching method）">${esc(d.method||'-')}</span>
      <span class="fpill ${parseFloat(d.score||0)>=TH.auto?'amb':'gray'}" title="总分">总分 ${d.score}</span>
      <span style="flex:1"></span>
      <span style="font-size:11.5px;color:var(--mut);">阈值档位：自动合并≥${TH.auto} / 待审≥${TH.flag}</span>
    </div>
    <table style="width:100%;border-collapse:collapse;">${rows}</table>
    <div style="font-size:11.5px;color:var(--mut);margin-top:4px;line-height:1.6;">
      ⚠️ 分数是<b>档位切分点</b>，不是精度保证（Neo4j 官方口径）。任一维度低于阈值即不算匹配。
      ${_src ? `<br>📄 来源：${esc(_src)}` : ''}
    </div>
  </div>`;
}
async function loadEntityAliases(entityId) {
  const el = document.getElementById('alias-panel');
  if(!el) return;
  try {
    const q = entityId ? `?entity_id=${encodeURIComponent(entityId)}` : '';
    const r = await api(`/api/knowledge/entity-aliases${q}`);
    // {error} 不能被当成「没有别名」——治理页面上静默清空等于谎报状态。
    if(r && r.error){
      el.innerHTML = `<div style="padding:10px;color:#C53030;font-size:13px;">⚠ 别名加载失败：${esc(String(r.error))}</div>`;
      return;
    }
    _aliasData = r.aliases || [];
    if(!_aliasData.length) {
      el.innerHTML = `<div style="padding:10px;color:var(--mut);font-size:13.5px;">
        暂无别名记录。别名会在<b>实体合并</b>或<b>候选对齐</b>时自动产生（被合并方原名 → 保留方别名）；
        也可在上方手动补录。补录后点「🔄 同步到词库」即可对全量抽取归一生效。</div>`;
      return;
    }
    const rows = _aliasData.map(a => {
      const dang = a._dangling;
      return `<div style="border:1px solid ${dang?'var(--amb)':'var(--line)'};border-radius:8px;padding:6px 10px;margin-bottom:4px;font-size:12.5px;display:flex;gap:8px;align-items:center;">
        <span class="fpill" title="来源通道">${esc(a.source_type||'?')}</span>
        <span style="flex:1;">
          <b>${esc(a.entity_name||'(实体已删除)')}</b>
          <span style="color:var(--mut)">${esc(a.entity_id||'')}</span>
          <span class="fpill">分支 ${esc(a.branch||'-')}</span>
          ← 别名 <b style="color:var(--grn)">${esc(a.alias_name)}</b>
          ${dang?'<span class="fpill" style="color:var(--amb)">⚠ 实体已不存在</span>':''}
          <small style="color:var(--mut)">${esc((a.created_by||'')+' '+(a.created_at||'').slice(0,16))}</small>
        </span>
        <button class="btn sm red" onclick="aliasDel('${escQ(a.entity_id)}','${escQ(a.alias_name)}')" title="删除该别名（可再补录回来）">🗑</button>
      </div>`;
    }).join('');
    const stat = `共 ${_aliasData.length} 条 · 覆盖实体 ${new Set(_aliasData.map(a=>a.entity_id)).size} 个` +
                 `${_aliasData.some(a=>a._dangling)?` · <span style="color:var(--amb)">悬空 ${_aliasData.filter(a=>a._dangling).length} 条</span>`:''}`;
    el.innerHTML = `<div style="padding:6px 10px;font-size:12.5px;color:var(--mut);">${stat}</div>` + rows;
  } catch(e) {
    el.innerHTML = `<div style="padding:10px;color:var(--red);font-size:13.5px;">别名加载失败：${esc(e.message||e)}</div>`;
  }
}

async function aliasAdd() {
  const eidEl = document.getElementById('alias-new-eid');
  const nmEl  = document.getElementById('alias-new-name');
  const eid = (eidEl && eidEl.value || '').trim();
  const nm  = (nmEl  && nmEl.value  || '').trim();
  if(!eid || !nm) { toast('请填写实体 ID 与别名'); return; }
  const r = await api('/api/knowledge/entity-aliases', {method:'POST', body:JSON.stringify({entity_id:eid, alias_name:nm})});
  if(r.error) { toast('补录失败：'+r.error); return; }
  toast('✅ 已补录别名：'+nm+' → '+(r.branch||''));
  if(eidEl) eidEl.value=''; if(nmEl) nmEl.value='';
  loadEntityAliases(); loadKBStats && loadKBStats();
}

async function aliasDel(entityId, aliasName) {
  if(!(await confirmDialog(`删除别名「${aliasName}」？\n删除后该 mention 不再召回此实体（可随时补录回来）。`))) return;
  const q = `?entity_id=${encodeURIComponent(entityId)}&alias_name=${encodeURIComponent(aliasName)}`;
  const r = await api('/api/knowledge/entity-aliases' + q, {method:'DELETE'});
  toast(r.deleted ? '🗑 已删除 '+r.deleted+' 条' : '未找到该别名');
  loadEntityAliases(); loadKBStats && loadKBStats();
}

async function aliasSyncToGlossary() {
  if(!(await confirmDialog('把运行时别名同步进受控词库（glossary_terms）？\n\n同步后别名对**全量抽取归一**生效——这是别名的正式生效路径。\n已存在的词条不会被覆盖（INSERT OR IGNORE）。'))) return;
  const r = await api('/api/glossary/sync-aliases', {method:'POST'});
  if(r.error) { toast('同步失败：'+r.error); return; }
  toast(`🔄 已同步 ${r.synced} 条${r.skipped?`，跳过 ${r.skipped} 条（分支副本缺失）`:''}`, 4000);
}
