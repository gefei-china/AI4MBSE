// ── 设置·意图样本（st-intent-samples tab）──
// 2026-09-26：意图识别**评测样本池**的维护入口（产品闭环 = 采样 → 标注 → 评测）。
// 数据源：GET /api/intent-samples（列表 + stats）、POST .../import|suggest|run-eval、
//         PUT/DELETE /api/intent-samples/{id}、GET .../export。
// 为什么页面必须把状态口径摆在最显眼处（这决定标注有没有意义）：
//   status = new（仅采集，系统还没给建议）/ suggested（系统给了建议，等人确认，**只是待办**）
//          / silver（双视图独立标注一致 → **银标**，进回归集，不进金标评测）
//          / synth（手写改写 → **合成集**，测边界覆盖与改写鲁棒性）
//          / confirmed（**人工确认，才会进金标评测集**）/ rejected（人工判定不是有效样本）。
//   ⚠️ 2026-11-07（第 19 轮）之前 silver/synth 都挤在 suggested 里，页面把两档**已定档**
//      的样本也算成人工待办（实测 491 → 真实待办 127，虚高 3.8 倍）。现在状态与评测
//      跑批器的 gold/silver/synth 三集**同构**，页面上的"待确认"才等于真人工工作量。
//   `intent` 在 suggested/silver 阶段存的是**机器给的判定**，`hit_intent`/`hit_route`/`hit_conf`
//   是**采集当时**的系统判定，两者分列存储，才能让"人要标的"与"机器猜的"同屏对照。
//   ⚠️ 把 suggested/silver 直接当标签去跑金标评测 = 拿系统判定评系统自己 → 指标永远 100%
//      （银标更隐蔽：它有两个视图互证，但仍与路由器同源，绝对准确率会被系统性高估）。
//      所以「运行评测」只消费 confirmed（后端 confirmed_cases() 同口径），本页也据此解释空池原因。
// 约束：本页只维护样本池，**不改路由规则/词表**（那只在「意图规则」配置里改），避免越权。

// ── 静态元数据（意图/状态的中文名与配色）────────────────────────────────────
// 后端 `intents` 是唯一事实源（**B5-2 起是动态派生**：agents.status='active' ∪
// 样本池已用值 ∪ 下面这份兜底常量）。实测硬编码 9 个时，库里 19 个真实意图里有
// **10 个在下拉里选不到**（8 阶段 Agent 全家 + 主 Agent + 多方案生成），
// 一旦标注这些意图就无法复核/改判。
// 下方常量**只作首次请求返回前的兜底**，不承担"合法值"语义（写入侧也从不校验 intent）。
const IS_INTENTS = ['requirement_analysis', 'requirement_quality', 'design', 'impact',
  'review', 'report_generation', 'system_mgmt', 'knowledge_qa', 'chat'];
// ⚠️ 中文名同样必须能动态扩展：后端返回的新 intent（自定义 Agent 名）没有对应中文标签，
//   isIntentLabel 会回落显示英文原名（`IS_INTENT_LABEL[k] || k`）⇒ 不阻塞使用，
//   但可读性差。⇒ 后端会一并返回 `intent_labels`（有 display_name 的用它），此处合并。
const IS_INTENT_LABEL = {
  requirement_analysis: '需求分析', requirement_quality: '需求质量', design: '设计/建模',
  impact: '影响分析', review: '评审', report_generation: '报告生成',
  system_mgmt: '系统管理', knowledge_qa: '知识问答', chat: '闲聊',
  // 8 阶段建模流水线（B5-2 补：这些意图真实可路由，但此前下拉里根本没有）
  methodology_resolver: '方法论解析', requirement_structuring: '需求结构化',
  architecture_skeleton: '架构骨架生成', view_expansion: '视图展开',
  model_validation_repair: '模型校验修复', trace_verification: '追溯核验',
  change_safety_gate: '变更安全门', model_release: '模型发布',
  多方案生成: '多方案生成', 'MBSE建模总体负责人': 'MBSE 建模总体负责人',
};
// cls 用既有 .st 配色（ok=绿已确认 / w=黄待确认 / g=灰新采集 / r=红已驳回），与全站状态徽章同一视觉语言
const IS_STATUS_META = {
  new: { label: '新采集', cls: 'g', hint: '仅采集进池，系统尚未给建议' },
  suggested: { label: '待确认', cls: 'w', hint: '系统已给建议标签，需人工确认后才进金标评测' },
  // 银标用灰（不是黄）：它不是"待办"，是**已定档**的第二档标签
  silver: { label: '银标', cls: 'g', hint: '双视图独立标注一致（非人工）。用于回归检测；与路由器同源，绝对准确率会被高估，不进金标评测' },
  synth: { label: '合成', cls: 'g', hint: '手写改写样本，标签由构造决定。用于边界覆盖/改写鲁棒性，不代表生产分布，不进金标评测' },
  confirmed: { label: '已确认', cls: 'ok', hint: '人工确认的人工标签，唯一进金标评测的部分' },
  rejected: { label: '已驳回', cls: 'r', hint: '人工判定不是有效样本，永不进评测' },
};

let _isIntents = IS_INTENTS.slice();   // 来自后端 intents（兜底为内置 9 个）
let _isQTimer = null;                  // 关键词输入防抖（服务端筛选，避免每敲一键都打接口）

function isIntentLabel(k) { return IS_INTENT_LABEL[k] || k || '—'; }
function isStatusBadge(s) {
  const m = IS_STATUS_META[s] || { label: s || '—', cls: 'g', hint: '' };
  return `<span class="st ${m.cls}" title="${escA(m.hint)}">${esc(m.label)}</span>`;
}
/** 后端失败响应的统一取文案顺序：message（人话）> error > reason（机器码）。 */
function _isErrMsg(r) {
  if (!r) return '无响应';
  return r.message || r.error || r.reason || '未知原因';
}
/* ★ 2026-11-30：api() 在非 2xx 时 resolve {error}（不抛异常），
   所以「只看 ok===false」会把错误 payload 当成功（评测/导入/补建议都会渲染假结果）。
   所有写操作统一用 _isFail 判定。 */
function _isFail(r){ return !r || r.ok === false || !!r.error; }

// ── 加载与渲染 ─────────────────────────────────────────────────────────────
async function loadIntentSamples() {
  const body = document.getElementById('intent-sample-body');
  if (!body) return;
  // 骨架只建一次：评测结果卡片独立占位，刷新列表时不会被清掉（否则刚跑完的分就被自己刷没了）
  if (!document.getElementById('is-list')) {
    body.innerHTML = '<div id="is-stats"></div><div id="is-eval"></div>'
      + '<div id="is-list"><div class="loading">加载中…</div></div>';
  }
  const val = id => { const el = document.getElementById(id); return el ? el.value : ''; };
  const qs = new URLSearchParams();
  if (val('is-f-status')) qs.set('status', val('is-f-status'));
  if (val('is-f-intent')) qs.set('intent', val('is-f-intent'));
  const q = String(val('is-f-q') || '').trim();
  if (q) qs.set('q', q);
  qs.set('limit', '200');
  try {
    const d = await api('/api/intent-samples?' + qs.toString());
    if (d && d.error) { toast.error('加载失败：' + d.error); return; }
    if (d && d.intents && d.intents.length) _isIntents = d.intents;
    // B5-2：后端一并给中文标签（Agent 的 display_name）——合并到静态字典，
    //   后端有的以**后端为准**（那是用户自己起的名字，更贴近他的叫法）。
    if (d && d.intent_labels && typeof d.intent_labels === 'object') {
      try { Object.assign(IS_INTENT_LABEL, d.intent_labels); } catch(e){}
    }
    isFillIntentFilter();
    isRenderStats(d);
    isRenderList(d);
  } catch (e) {
    const box = document.getElementById('is-list');
    if (box) box.innerHTML = '<div class="loading">加载失败：' + esc(e.message || e) + '</div>';
    toast.error('加载失败：' + (e.message || e));
  }
}

/** 意图筛选下拉的选项来自后端 intents；只填一次并保留用户当前选中值（重复刷新不打断筛选）。 */
function isFillIntentFilter() {
  const sel = document.getElementById('is-f-intent');
  if (!sel) return;
  const cur = sel.value;
  const sig = _isIntents.join(',');
  if (sel.dataset.sig === sig) return;
  sel.innerHTML = '<option value="">意图：全部</option>'
    + _isIntents.map(k => `<option value="${escA(k)}">${esc(isIntentLabel(k))}</option>`).join('');
  sel.dataset.sig = sig;
  if (cur) sel.value = cur;
}

/** 顶部统计徽章：stats.by_status 是**全池口径**（不受筛选影响），故筛选后数字不变 —— 这是刻意的。 */
function isRenderStats(d) {
  const el = document.getElementById('is-stats');
  if (!el) return;
  const bs = (d && d.stats && d.stats.by_status) || {};
  const n = k => bs[k] || 0;
  // 人工待办**只用后端 pending_human**，不在前端自己拼 new+suggested ——
  // 口径写两处必然漂移（第 19 轮前正是这里把 silver/synth 混进 suggested，导致待办数虚高 3.8 倍）。
  const pend = (d && d.stats && d.stats.pending_human !== undefined)
    ? Number(d.stats.pending_human) : (n('new') + n('suggested'));
  const total = Object.keys(bs).reduce((a, k) => a + (bs[k] || 0), 0);
  el.innerHTML = `<div style="display:flex;gap:8px;align-items:center;flex-wrap:wrap;margin-bottom:8px;">
    <span class="badge a" title="new（仅采集未给建议）+ suggested（有弱建议）—— 这才是真正需要人工的行">待确认 ${pend}</span>
    <span class="badge" title="双视图独立标注一致（非人工）；进回归集，不进金标评测">银标 ${n('silver')}</span>
    <span class="badge" title="手写改写样本；测边界覆盖，不代表生产分布">合成 ${n('synth')}</span>
    <span class="badge g" title="人工确认过，唯一进金标评测的部分">已确认 ${n('confirmed')}</span>
    <span class="badge r" title="人工判定为无效样本">已驳回 ${n('rejected')}</span>
    <span class="badge" title="样本池总行数（按不同说法去重计数）">总数 ${total}</span>
    <span style="font-size:12.5px;color:var(--mut);">只有「已确认」进金标评测 —— 银标/合成/系统建议都只做对照，拿它们当金标是自我循环</span>
  </div>`;
}

function isRenderList(d) {
  const el = document.getElementById('is-list');
  if (!el) return;
  const items = (d && d.items) || [];
  const total = (d && d.total) || 0;
  if (!items.length) {
    el.innerHTML = '<div class="panel"><div class="ph">样本列表 <span class="badge">0</span></div>'
      + '<div class="pb" style="text-align:center;color:var(--mut);padding:18px;font-size:13.5px;">'
      + '没有匹配的样本 —— 可先点上方「从内置 29 例导入」建立评测基线，或「从历史回填」把线上真实说法采进来</div></div>';
    return;
  }
  el.innerHTML = `<div class="panel">
    <div class="ph">样本列表 <span class="badge">${items.length} / ${total}</span>
      <span style="flex:1"></span>
      <span style="font-size:12px;font-weight:400;color:var(--mut);">按「待标注优先 + 高频优先」排序：先标真实高频说法，性价比最高</span></div>
    <div class="pb" style="padding:0;"><table class="t">
      <tr><th style="min-width:260px;">用户说法</th><th>标签（人工）</th><th>状态</th><th>来源</th>
        <th>频次</th><th>系统判定对照</th><th style="white-space:nowrap;">操作</th></tr>
      ${items.map(isRow).join('')}
    </table></div></div>`;
}

function isRow(s) {
  const label = s.intent || '';
  // 对照列在"还没人工确认"时都有意义 —— silver/synth 的 intent 同样是**机器给的**，
  // 所以只有 confirmed（人标的就是基准）与 rejected（已否掉）才不显示对照。
  const pend = s.status !== 'confirmed' && s.status !== 'rejected';
  let cmp = '<span style="color:var(--mut);">—</span>';
  if (pend) {
    const hit = s.hit_intent || '';
    if (!hit) cmp = '<span style="font-size:12px;color:var(--mut);">无历史判定</span>';
    else {
      const same = hit === label;
      cmp = `<span class="st ${same ? 'ok' : 'w'}" title="采集当时的系统判定：${escA(isIntentLabel(hit))}">`
        + `${esc(isIntentLabel(hit))}${same ? '' : ' ≠ 标签'}</span>`
        + `<div style="font-size:12px;color:var(--mut);margin-top:2px;">${esc(s.hit_route || '—')}`
        + ` · 置信 ${(Number(s.hit_conf) || 0).toFixed(2)}</div>`;
    }
  }
  // 标签下拉**不给空值选项**：空标签一旦提交会在后端把已有标注清空（intent='' 是有效赋值）。
  // 未标注的行用 disabled 占位项表达"还没选"，用户一旦选中就只能选到 9 个合法意图之一。
  // ★ 2026-11-07（米爸第 17 轮）：意图不再"只能单选" —— 下拉旁加「+」入口，
  //   可当场新增一个意图（写进意图字典 intent_taxonomy），新增后立即出现在所有下拉里。
  //   为什么不做成"下拉里直接输入"：canonical 名是路由/历史样本的键，随手输入的
  //   自由文本会立刻造成同义分裂（"需求分析" vs "需求解析" vs "requirement_analysis"）。
  //   走字典新增 = 强制填中文名/别名/示例说法，从源头避免分裂。
  const _inList = !!label && _isIntents.indexOf(label) >= 0;
  const opts = _isIntents.map(k =>
    `<option value="${escA(k)}"${k === label ? ' selected' : ''}>${esc(isIntentLabel(k))}</option>`).join('')
    // ★ 2026-11-30：存量标签可能不在当前意图字典里（意图下线/自定义）。旧实现不渲染
    //   任何 selected 项，浏览器默认选中第一项 ⇒ 用户不动下拉直接点「确认」，
    //   就会把存储的标签静默改成列表里的第一个意图。这里显式补一项并标为选中。
    + ((label && !_inList)
        ? `<option value="${escA(label)}" selected>${esc(isIntentLabel(label))}（不在当前意图表中）</option>`
        : '');
  const ph = label ? '' : '<option value="" selected disabled>（未标注）</option>';
  // 真实次数（后端 real 字段）；缺失时回落 seen_count 并标注为"含回填"
  const _real = (s.real !== undefined && s.real !== null) ? Number(s.real) : null;
  const _seen = Number(s.seen_count) || 0;
  const cntCell = _real !== null
    ? `<div>${_real}</div>${_seen > _real ? `<div style="font-size:11.5px;color:var(--mut);" title="seen_count 含历史回填，不等于真实使用次数">采集${_seen}</div>` : ''}`
    : `${_seen}`;
  return `<tr>
    <td style="max-width:420px;">
      <div style="overflow:hidden;text-overflow:ellipsis;white-space:nowrap;" title="${escA(s.text)}">${esc(s.text)}</div>
      ${s.note ? `<div style="font-size:12px;color:var(--mut);">备注：${esc(s.note)}</div>` : ''}</td>
    <td style="white-space:nowrap;">
      <select id="is-int-${s.id}" onchange="isSetIntent(${s.id},this.value)"
        style="border:1px solid var(--line);border-radius:6px;padding:3px 6px;font-size:12.5px;max-width:130px;">
        ${ph}${opts}</select>
      <button class="btn sm ghost" title="新增一个意图（写进意图字典）"
        onclick="isNewIntent('${escQ(s.text || '')}')"
        style="padding:2px 6px;margin-left:2px;">＋</button>
    </td>
    <td>${isStatusBadge(s.status)}</td>
    <td style="font-size:12.5px;color:var(--mut);">${esc(s.source || '—')}</td>
    <td style="font-size:12.5px;text-align:center;">${cntCell}</td>
    <td>${cmp}</td>
    <td style="white-space:nowrap;">
      <button class="btn sm" onclick="isConfirm(${s.id})"${s.status === 'confirmed' ? ' disabled' : ''}>确认</button>
      <button class="btn sm ghost" onclick="isReject(${s.id})"${s.status === 'rejected' ? ' disabled' : ''}>驳回</button>
      <button class="btn sm red ghost" onclick="isDelete(${s.id})">删除</button>
    </td></tr>`;
}

// ── 行内操作 ───────────────────────────────────────────────────────────────
/** 标签下拉变更：**只改标签、不改状态** —— 标注与确认是两件事，合并会让"确认"这个人工动作消失。 */
async function isSetIntent(id, v) {
  if (!v) return;
  try {
    const r = await api('/api/intent-samples/' + id, { method: 'PUT', body: JSON.stringify({ intent: v }) });
    if (_isFail(r)) { toast.error('改标签失败：' + _isErrMsg(r)); return; }
    toast.success('标签已更新：' + isIntentLabel(v));
    loadIntentSamples();
  } catch (e) { toast.error('改标签失败：' + (e.message || e)); }
}

/** 确认：把下拉里选中的值一并提交，避免被后端 confirm_requires_intent 挡回时用户不知道要干什么。 */
async function isConfirm(id) {
  const sel = document.getElementById('is-int-' + id);
  const v = sel ? String(sel.value || '').trim() : '';
  if (!v) {
    toast.warn('请先在下拉里选择意图再点确认 —— 空标签进评测会产生"期望为空"的用例');
    if (sel) sel.focus();
    return;
  }
  try {
    // 只传非空 intent：后端 update() 把 intent='' 也当有效赋值，传空会把已有标注清掉
    const r = await api('/api/intent-samples/' + id, { method: 'PUT', body: JSON.stringify({ status: 'confirmed', intent: v }) });
    if (_isFail(r)) { toast.error('确认失败：' + _isErrMsg(r)); return; }
    toast.success('已确认「' + isIntentLabel(v) + '」，进评测集');
    loadIntentSamples();
  } catch (e) { toast.error('确认失败：' + (e.message || e)); }
}

async function isReject(id) {
  try {
    const r = await api('/api/intent-samples/' + id, { method: 'PUT', body: JSON.stringify({ status: 'rejected' }) });
    if (_isFail(r)) { toast.error('驳回失败：' + _isErrMsg(r)); return; }
    toast.success('已驳回（该说法不进评测集）');
    loadIntentSamples();
  } catch (e) { toast.error('驳回失败：' + (e.message || e)); }
}

async function isDelete(id) {
  if (!(await confirmDialog('确认删除这条样本？\n删除后不可恢复（同一说法再次被采集时会重新进池）。'))) return;
  try {
    const r = await api('/api/intent-samples/' + id, { method: 'DELETE' });
    if (_isFail(r)) { toast.error('删除失败：' + _isErrMsg(r)); return; }
    toast.success('已删除');
    loadIntentSamples();
  } catch (e) { toast.error('删除失败：' + (e.message || e)); }
}

// ── 工具栏动作（长耗时的禁用 + 文案切换在此统一处理）────────────────────────
/** 请求期间禁用按钮并改文案：suggest/run-eval 单次可跑数十秒，不给反馈会被当成"点了没反应"。 */
function _isBtn(id, busy, text) {
  const b = document.getElementById(id);
  if (!b) return;
  if (busy) {
    // 用 dataset 暂存原文案：用 "undefined 判定"而非真值判定 —— 否则原文案恰好为空串时会还原成空按钮
    if (b.dataset.orig === undefined) b.dataset.orig = b.innerHTML;
    b.disabled = true;
    b.style.opacity = '.65';
    b.innerHTML = text || '处理中…';
  } else {
    b.disabled = false;
    b.style.opacity = '';
    if (b.dataset.orig !== undefined) b.innerHTML = b.dataset.orig;
  }
}
function _isNum(id, dft) {
  const el = document.getElementById(id);
  const n = el ? parseInt(el.value, 10) : NaN;
  return (isFinite(n) && n > 0) ? n : dft;
}

/** 导入：builtin（内置 29 例，以 confirmed 入库，可直接评测）/ messages / query_trace（回填，落 suggested/new）。 */
async function isImport(src) {
  const isBuiltin = src === 'builtin';
  const btnId = isBuiltin ? 'is-btn-builtin' : 'is-btn-import';
  const body = { source: isBuiltin ? 'builtin' : (document.getElementById('is-import-src') || {}).value || 'messages' };
  if (!isBuiltin) body.limit = _isNum('is-import-limit', 200);
  _isBtn(btnId, true, isBuiltin ? '⏳ 导入中…' : '⏳ 回填中…');
  try {
    const r = await api('/api/intent-samples/import', { method: 'POST', body: JSON.stringify(body) });
    if (_isFail(r)) { toast.error('导入失败：' + _isErrMsg(r) + (r && r.path ? '（' + r.path + '）' : '')); return; }
    const extra = isBuiltin ? ''
      : `，扫描 ${r.scanned || 0} 条，命中历史判定 ${r.hint_hit || 0} 条`;
    toast.success(`${isBuiltin ? '内置 29 例' : '历史回填（' + body.source + '）'}：新增 ${r.added || 0} / 更新 ${r.updated || 0}${extra}`);
    await loadIntentSamples();
  } catch (e) { toast.error('导入失败：' + (e.message || e)); }
  finally { _isBtn(btnId, false); }
}

/** 补建议：对**还没有标签**的前 N 条跑真实识别写建议值（→ suggested），仍等人确认。
 *  判据是"有没有标签"而不是"状态是不是 new" —— 第 19 轮修的死区：
 *  实测 118 条处于「已是 suggested 但 intent 为空」，旧判据扫不到它们，
 *  点"确认"又会报 confirm_requires_intent ⇒ 那批行永远卡在中间。 */
async function isSuggest() {
  const n = _isNum('is-suggest-limit', 40);
  _isBtn('is-btn-suggest', true, '⏳ 正在识别…');
  try {
    const r = await api('/api/intent-samples/suggest', { method: 'POST', body: JSON.stringify({ limit: n }) });
    if (_isFail(r)) { toast.error('补建议失败：' + _isErrMsg(r)); return; }
    const k = r.updated || 0;
    if (k) toast.success(`本次为 ${k} 条样本给出建议标注（还需人工确认才进评测）`);
    else toast('没有待补建议的样本（缺标签的行已清空）—— 可先「从历史回填」再补建议');
    await loadIntentSamples();
  } catch (e) { toast.error('补建议失败：' + (e.message || e)); }
  finally { _isBtn('is-btn-suggest', false); }
}

async function isRunEval() {
  const box = document.getElementById('is-eval');
  _isBtn('is-btn-eval', true, '⏳ 评测中…');
  // 先在卡片位置给出"在被处理"的说明：逐条真实识别、每条都可能走 embedding，秒数不好预估
  if (box) box.innerHTML = '<div class="panel"><div class="ph">评测结果</div>'
    + '<div class="pb" style="font-size:13.5px;color:var(--mut);">⏳ 正在用「已确认」样本逐条真实识别（并绕开意图缓存，避免测到历史结论）…请稍候。</div></div>';
  try {
    const m = await api('/api/intent-samples/run-eval', { method: 'POST', body: '{}' });
    if (_isFail(m)) {
      if (box) box.innerHTML = isEvalHtml(m);
      toast.warn(_isErrMsg(m));
      return;
    }
    if (box) box.innerHTML = isEvalHtml(m);
    toast.success(`评测完成：n=${m.n} 准确率 ${(Number(m.accuracy) * 100).toFixed(1)}% · macro-F1 ${m.macro_f1}`);
  } catch (e) {
    if (box) box.innerHTML = '';
    toast.error('评测失败：' + (e.message || e));
  } finally { _isBtn('is-btn-eval', false); }
}

function isEvalHtml(m) {
  if (_isFail(m)) {
    return `<div class="panel"><div class="ph">评测结果</div>
      <div class="pb" style="font-size:13.5px;color:var(--amb);">⚠️ ${esc(_isErrMsg(m))}
        <div style="color:var(--mut);font-size:12.5px;margin-top:6px;line-height:1.65;">
          评测只消费「已确认」样本。可先点「从内置 29 例导入」—— 那 29 例本就是人工整理的标注，入库即 confirmed、直接可评测；
          或给列表里的待确认样本选好标签后逐条「确认」。</div></div></div>`;
  }
  const per = m.per_class || [];
  const cm = m.confusion || {};
  const rows = Object.keys(cm);
  const cols = [];
  rows.forEach(a => Object.keys(cm[a] || {}).forEach(b => { if (cols.indexOf(b) < 0) cols.push(b); }));
  const wrong = m.wrong || [];
  const cell = (a, b) => {
    const v = (cm[a] || {})[b] || 0;   // 只列非零：全零格留空，一眼看出误差集中在哪
    const bg = a === b ? 'background:var(--grn-l);font-weight:600;' : (v ? 'background:var(--red-l);' : '');
    return `<td style="text-align:center;${bg}">${v || ''}</td>`;
  };
  return `<div class="panel">
    <div class="ph">评测结果
      <span class="badge">n=${m.n}</span>
      <span class="badge g">准确率 ${(Number(m.accuracy) * 100).toFixed(1)}%</span>
      <span class="badge a">macro-F1 ${m.macro_f1}</span>
      <span style="flex:1"></span>
      <span style="font-size:12px;font-weight:400;color:var(--mut);">口径与 tests/manual_verify/eval_intent_routing.py 一致，并与命令行复跑可对齐</span></div>
    <div class="pb">
      <div style="font-size:12.5px;color:var(--mut);margin-bottom:5px;">分意图指标（n=该意图的期望样本数）</div>
      <table class="t" style="margin-bottom:12px;">
        <tr><th>意图</th><th>precision</th><th>recall</th><th>f1</th><th>n</th></tr>
        ${per.map(p => `<tr><td>${esc(isIntentLabel(p.intent))}
          <span style="font-size:12px;color:var(--mut);font-family:monospace;">${esc(p.intent)}</span></td>
          <td>${p.precision}</td><td>${p.recall}</td>
          <td style="font-weight:600;">${p.f1}</td><td>${p.n}</td></tr>`).join('')}
      </table>
      <div style="font-size:12.5px;color:var(--mut);margin-bottom:5px;">混淆矩阵（行 = 期望，列 = 实得；只列非零）</div>
      <table class="t" style="margin-bottom:12px;">
        <tr><th>期望 ＼ 实得</th>${cols.map(c => `<th style="text-align:center;">${esc(isIntentLabel(c))}</th>`).join('')}</tr>
        ${rows.map(a => `<tr><td>${esc(isIntentLabel(a))}</td>${cols.map(b => cell(a, b)).join('')}</tr>`).join('')}
      </table>
      <div style="font-size:12.5px;color:var(--mut);margin-bottom:5px;">错例（${wrong.length} 条；route/置信 是判定当时的实际路径）</div>
      ${wrong.length ? `<table class="t">
        <tr><th style="min-width:240px;">用户说法</th><th>期望</th><th>实得</th><th>route</th><th>置信</th></tr>
        ${wrong.map(w => `<tr>
          <td style="max-width:360px;"><div style="overflow:hidden;text-overflow:ellipsis;white-space:nowrap;" title="${escA(w.text)}">${esc(w.text)}</div></td>
          <td><span class="st ok">${esc(isIntentLabel(w.want))}</span></td>
          <td><span class="st r">${esc(isIntentLabel(w.got))}</span></td>
          <td style="font-size:12.5px;color:var(--mut);">${esc(w.route || '—')}</td>
          <td style="font-size:12.5px;">${(Number(w.confidence) || 0).toFixed(2)}</td></tr>`).join('')}
      </table>` : '<div style="font-size:13.5px;color:var(--grn);">✅ 没有错例</div>'}
    </div></div>`;
}

/** 导出评测集：只含 confirmed（可直接进版本库做回归基线），页面直接落盘 JSON。 */
async function isExport() {
  _isBtn('is-btn-export', true, '⏳ 导出中…');
  try {
    const d = await api('/api/intent-samples/export');
    if (!d || d.error) { toast.error('导出失败：' + _isErrMsg(d)); return; }
    const blob = new Blob([JSON.stringify(d, null, 2)], { type: 'application/json;charset=utf-8' });
    const a = document.createElement('a');
    a.href = URL.createObjectURL(blob);
    a.download = `intent-samples-${new Date().toISOString().slice(0, 10)}.json`;
    a.click();
    setTimeout(() => URL.revokeObjectURL(a.href), 2000);
    toast.success(`已导出 ${((d && d.cases) || []).length} 条已确认用例`);
  } catch (e) { toast.error('导出失败：' + (e.message || e)); }
  finally { _isBtn('is-btn-export', false); }
}

// ── 筛选 ───────────────────────────────────────────────────────────────────
function isFilterChanged() { loadIntentSamples(); }
/** 关键词走服务端 LIKE：加防抖，免得每敲一个字符就打一次接口。 */
function isFilterQ() {
  clearTimeout(_isQTimer);
  _isQTimer = setTimeout(loadIntentSamples, 300);
}
// ── 意图字典维护（2026-11-07 米爸第 17 轮）────────────────────────────────
// 为什么要有：此前意图清单是从 agents 表**派生**的，中文名硬编码在本文件、
// 示例说法硬编码在 agent/intent.py ⇒ 用户反馈「只能单选、无法新增和编辑」。
// 现在意图是独立实体（intent_taxonomy：canonical 名 + 中文名 + scope note +
// 别名 + 示例说法 + 版本 + 弃用）。本组函数就是它的维护入口。
// 设计取舍：**不做下拉内自由输入** —— canonical 名是路由键，随手输入会立刻造成
// 同义分裂（"需求分析"/"需求解析"/"requirement_analysis"）。新增必须走这里，
// 强制填中文名与示例说法，从源头收敛。

let _isTax = [];        // 意图字典缓存
let _isTaxEditName = ''; // 正在编辑的 canonical 名（空=新增）

async function isLoadTaxonomy() {
  try {
    const d = await api('/api/intent-taxonomy');
    if (_isFail(d)) { toast.error('加载意图字典失败：' + _isErrMsg(d)); return; }
    _isTax = d.items || [];
    isRenderTaxonomy(d.missing || []);
  } catch (e) { toast.error('加载意图字典失败：' + (e.message || e)); }
}

/** 渲染字典列表 + 「建议补入」（库里已标注但字典里没有的意图名）。 */
function isRenderTaxonomy(missing) {
  const box = document.getElementById('is-tax-list');
  if (!box) return;
  const rows = _isTax.map(t => `
    <tr>
      <td style="font-family:monospace;font-size:12.5px;">${esc(t.name)}</td>
      <td>${esc(t.label || '—')}</td>
      <td style="font-size:12.5px;color:var(--mut);max-width:260px;overflow:hidden;text-overflow:ellipsis;white-space:nowrap;"
          title="${escA(t.scope_note || '')}">${esc(t.scope_note || '—')}</td>
      <td style="font-size:12.5px;">${(t.aliases || []).length}</td>
      <td style="font-size:12.5px;">${(t.examples || []).length}</td>
      <td style="font-size:12px;color:var(--mut);">${esc(t.cluster || '—')}</td>
      <td>${t.status === 'active' ? '<span class="st ok">活跃</span>'
           : t.status === 'deprecated' ? '<span class="st w">已弃用</span>'
           : `<span class="st g">已并入 ${esc(t.merged_into || '?')}</span>`}</td>
      <td style="white-space:nowrap;">
        <button class="btn sm ghost" onclick="isEditTax('${escQ(t.name)}')">编辑</button>
        ${t.status === 'active'
          ? `<button class="btn sm ghost" onclick="isDeprecateTax('${escQ(t.name)}')">停用</button>`
          : `<button class="btn sm ghost" onclick="isActivateTax('${escQ(t.name)}')">启用</button>`}
      </td>
    </tr>`).join('');
  const miss = (missing || []).length
    ? `<div style="margin:6px 0;padding:6px 8px;border:1px dashed var(--line);border-radius:6px;font-size:12.5px;">
         发现 ${missing.length} 个「已被标注但字典里没有」的意图名，建议补入：
         ${missing.map(m => `<button class="btn sm ghost" onclick="isNewIntent('', '${escQ(m.name)}')"
            style="margin:2px 4px 0 0;">＋${esc(m.name)}（${m.count}）</button>`).join('')}
       </div>` : '';
  box.innerHTML = `${miss}
    <table class="tbl" style="width:100%;">
      <thead><tr><th>canonical</th><th>中文名</th><th>scope note</th><th>别名</th>
        <th>示例</th><th>能力族</th><th>状态</th><th></th></tr></thead>
      <tbody>${rows || '<tr><td colspan="8" class="empty">字典为空，点上方「+ 新增意图」</td></tr>'}</tbody>
    </table>`;
}

/** 打开新增/编辑表单。`name` 为空 = 新增；`prefillName` 供"建议补入"预填。 */
function isNewIntent(prefillExample, prefillName) {
  _isTaxEditName = prefillName || '';
  const t = _isTaxEditName ? (_isTax.find(x => x.name === _isTaxEditName) || {}) : {};
  const f = (id, v) => { const el = document.getElementById(id); if (el) el.value = v || ''; };
  f('is-tax-name', _isTaxEditName);
  f('is-tax-label', t.label || '');
  f('is-tax-note', t.scope_note || '');
  f('is-tax-alias', (t.aliases || []).join('，'));
  f('is-tax-ex', (t.examples || []).join('\n') || (prefillExample ? prefillExample : ''));
  f('is-tax-cluster', t.cluster || '');
  f('is-tax-agent', t.agent_name || '');
  const nm = document.getElementById('is-tax-name');
  if (nm) nm.disabled = !!_isTaxEditName;   // canonical 名不可改
  const title = document.getElementById('is-tax-form-title');
  if (title) title.textContent = _isTaxEditName ? `编辑意图：${_isTaxEditName}` : '新增意图';
  const box = document.getElementById('is-tax-form');
  if (box) box.style.display = '';
  box && box.scrollIntoView({ block: 'nearest' });
}
function isEditTax(name) { isNewIntent('', name); }
function isCloseTaxForm() {
  const box = document.getElementById('is-tax-form');
  if (box) box.style.display = 'none';
}

function _isTaxPayload() {
  const g = id => (document.getElementById(id) || {}).value || '';
  const split = (s, sep) => String(s || '').split(sep).map(x => x.trim()).filter(Boolean);
  return {
    name: _isTaxEditName || g('is-tax-name').trim(),
    label: g('is-tax-label').trim(),
    scope_note: g('is-tax-note').trim(),
    aliases: split(g('is-tax-alias'), /[，,]/),
    examples: split(g('is-tax-ex'), /\n/),
    cluster: g('is-tax-cluster').trim(),
    agent_name: g('is-tax-agent').trim(),
  };
}

async function isSaveTax() {
  const p = _isTaxPayload();
  if (!p.name) { toast.error('canonical 名必填（机器用，建议 snake_case）'); return; }
  if (!p.label) { toast.error('中文名必填（下拉里显示的就是它）'); return; }
  try {
    const r = _isTaxEditName
      ? await api('/api/intent-taxonomy/' + encodeURIComponent(_isTaxEditName),
                  { method: 'PUT', body: JSON.stringify(p) })
      : await api('/api/intent-taxonomy', { method: 'POST', body: JSON.stringify(p) });
    if (_isFail(r)) { toast.error('保存失败：' + _isErrMsg(r)); return; }
    toast.success(_isTaxEditName ? '已更新意图' : '已新增意图：' + p.name);
    isCloseTaxForm();
    await isLoadTaxonomy();
    loadIntentSamples();      // 下拉立即刷新
  } catch (e) { toast.error('保存失败：' + (e.message || e)); }
}

async function _isSetTaxStatus(name, status) {
  try {
    const r = await api('/api/intent-taxonomy/' + encodeURIComponent(name),
                        { method: 'PUT', body: JSON.stringify({ status }) });
    if (_isFail(r)) { toast.error('操作失败：' + _isErrMsg(r)); return; }
    toast.success(status === 'active' ? '已启用' : '已停用（历史样本仍可解析）');
    await isLoadTaxonomy();
    loadIntentSamples();
  } catch (e) { toast.error('操作失败：' + (e.message || e)); }
}
function isDeprecateTax(name) { _isSetTaxStatus(name, 'deprecated'); }
function isActivateTax(name) { _isSetTaxStatus(name, 'active'); }

// ── 词表自举：覆盖度 + 从数据派生补齐（2026-11-07 第 19 轮遗留项）──────────────
// 背景：22 条意图字典里 13 条 aliases / examples 为空。**手工补写示例属于硬编码知识**：
//   · aliases 与 agents.intent_keywords 是同一件事的两份副本 ⇒ 必然漂移；
//   · examples 被 fewshot_map 直接喂 LLM ⇒ 编造示例会污染识别。
// 所以只做**派生**（来源仅两处真实数据），派生不出来就如实报缺口 —— 页面职责是把
// 「为什么这条是空的」讲清楚，避免被当成 bug 反复排查（实测缺口主因是"无绑定 Agent"
// 和"无 confirmed 样本"，都不是代码问题）。
// 纪律：补齐**默认只出计划**，落库必须用户在确认框里点过；人工维护过的项后端不覆盖。

/** 覆盖度：只读快照，不改任何数据。 */
async function isLoadTaxCoverage() {
  const box = document.getElementById('is-tax-cov');
  if (box) { box.style.display = ''; box.innerHTML = '<div class="loading">统计中…</div>'; }
  try {
    const d = await api('/api/intent-taxonomy/coverage');
    if (_isFail(d)) { toast.error('取覆盖度失败：' + _isErrMsg(d)); return; }
    isRenderTaxCoverage(d);
  } catch (e) { toast.error('取覆盖度失败：' + (e.message || e)); }
}

/** 渲染覆盖度：覆盖率用**后端算的**，不在前端重算（两处算必然漂移）。 */
function isRenderTaxCoverage(d) {
  const box = document.getElementById('is-tax-cov');
  if (!box) return;
  const s = d.stats || {};
  const gaps = d.gaps || [];
  const drift = d.drift || [];
  const pct = v => (Number(v || 0) * 100).toFixed(0) + '%';
  const pend = Number(s.changes || 0);
  const badge = (txt, tip, cls) =>
    `<span class="badge${cls ? ' ' + cls : ''}" title="${escA(tip)}">${esc(txt)}</span>`;
  // 缺口分两类展示（别名缺 / 示例缺）：用户按这两列分别找原因，比一串混合文案好定位
  const gapRows = gaps.map(g => {
    const al = (g.missing || []).filter(x => x.indexOf('aliases:') === 0).join('；') || '—';
    const ex = (g.missing || []).filter(x => x.indexOf('examples:') === 0).join('；') || '—';
    return `<tr>
      <td><span style="font-family:monospace;font-size:12px;">${esc(g.name)}</span>
        <div style="font-size:12px;color:var(--mut);">${esc(isIntentLabel(g.name))}</div></td>
      <td style="font-size:12.5px;">${esc(g.agent_name || '—')}</td>
      <td style="font-size:12.5px;color:${al === '—' ? 'var(--mut)' : 'var(--amb)'};">${esc(al.replace(/^aliases:/, ''))}</td>
      <td style="font-size:12.5px;color:${ex === '—' ? 'var(--mut)' : 'var(--amb)'};">${esc(ex.replace(/^examples:/, ''))}</td>
    </tr>`;
  }).join('');
  const driftRows = drift.map(x => `<li style="margin:2px 0;">
    <span class="st w">${esc(x.kind === 'agent_without_taxonomy' ? 'Agent 无字典条' : '字典指向停用 Agent')}</span>
    <span style="font-family:monospace;font-size:12px;">${esc(x.agent || x.name || '')}</span>
    <span style="font-size:12px;color:var(--mut);">${esc(x.hint || '')}</span></li>`).join('');
  box.innerHTML = `<div class="panel"><div class="ph">词表覆盖度
      ${badge('字典 ' + (s.taxonomy_total || 0) + ' 条', '意图字典总条数')}
      ${badge('别名覆盖 ' + pct(s.alias_coverage), '有多少条意图已有别名（用于归一化同义说法）', 'g')}
      ${badge('示例覆盖 ' + pct(s.example_coverage), '有多少条意图已有示例说法（会并入 LLM few-shot）', 'g')}
      ${pend ? badge('可自动补 ' + pend + ' 条', '这两个来源现在就能派生出来的条数，点「⚡ 从数据派生补齐」', 'a')
             : badge('无待补项', '当前数据已派生完；缺口需人工或后续流量补')}
      ${gaps.length ? badge('缺口 ' + gaps.length + ' 条', '派生不出来，原因见下表', 'w') : ''}
      <span style="flex:1"></span>
      <button class="btn sm ghost" onclick="document.getElementById('is-tax-cov').style.display='none'">收起</button>
    </div><div class="pb">
      <div style="font-size:12.5px;color:var(--mut);margin-bottom:6px;line-height:1.7;">
        别名只从 <b>Agent 的意图关键词</b>派生、示例只从 <b>已确认样本原话</b>派生（<b>不生成任何新句子</b>）；
        覆盖率是按字典条数算的，缺口不是缺陷 —— 下表每行都给了具体原因。
      </div>
      ${gaps.length ? `<table class="t"><tr><th>意图</th><th>绑定 Agent</th><th>别名缺口原因</th><th>示例缺口原因</th></tr>
        ${gapRows}</table>`
        : '<div style="font-size:13.5px;color:var(--grn);">✅ 没有缺口：每条意图的别名与示例都有来源</div>'}
      ${drift.length ? `<div style="margin-top:10px;font-size:12.5px;color:var(--mut);">配置漂移（${drift.length} 条）</div>
        <ul style="margin:4px 0 0;padding-left:18px;">${driftRows}</ul>` : ''}
    </div></div>`;
}

/** 派生补齐：先取计划（dry-run）→ 确认框带明细 → 再落库。
 *  为什么必须两步：这是**写库**动作，且会改变喂给 LLM 的 few-shot（影响识别结果），
 *  不给明细的"一键补齐"等于让用户盲签。确认框里只报数量与首几条，避免弹窗过长。 */
async function isTaxSync() {
  _isBtn('is-btn-taxsync', true, '⏳ 计算中…');
  try {
    const p = await api('/api/intent-taxonomy/sync', { method: 'POST', body: JSON.stringify({ apply: false }) });
    if (_isFail(p)) { toast.error('计算派生计划失败：' + _isErrMsg(p)); return; }
    const n = Number(p.planned || 0);
    const gaps = (p.gaps || []).length, drift = (p.drift || []).length;
    if (!n) {
      toast(`没有可自动补齐的条目（缺口 ${gaps} 条 / 漂移 ${drift} 条需人工或后续流量补）`);
      await isLoadTaxCoverage();
      return;
    }
    const sample = (p.changes || []).slice(0, 6).map(c =>
      '· ' + isIntentLabel(c.name) + '：'
      + [c.aliases ? ('别名 ' + c.aliases.length + ' 个') : '',
         c.examples ? ('示例 ' + c.examples.length + ' 条') : ''].filter(Boolean).join(' + ')).join('\n');
    const more = n > 6 ? `\n…另有 ${n - 6} 条` : '';
    const ok = await confirmDialog(
      `将要补齐 ${n} 条意图：\n\n${sample}${more}\n\n`
      + `约束：只填空值，**人工改过的项不覆盖**；来源仅 Agent 关键词与已确认样本，不生成新句子。\n`
      + `缺口 ${gaps} 条 / 漂移 ${drift} 条不会被处理（需人工或后续流量）。\n\n继续写入？`);
    if (!ok) return;
    const r = await api('/api/intent-taxonomy/sync', { method: 'POST', body: JSON.stringify({ apply: true }) });
    if (_isFail(r)) { toast.error('补齐失败：' + _isErrMsg(r)); return; }
    toast.success(`已补齐：计划 ${r.planned || 0} 条 / 实改 ${r.changed || 0} 行；剩余缺口 ${r.gaps || 0} 条`);
    await isLoadTaxonomy();
    await isLoadTaxCoverage();
    loadIntentSamples();
  } catch (e) { toast.error('补齐失败：' + (e.message || e)); }
  finally { _isBtn('is-btn-taxsync', false); }
}
