/* 消息卡：富卡片 / SysML 卡 / 回写
 * 由 static/index.html 巨型 inline script 机械切分而来
 * 原行号 2526-2855  ·  全局作用域（非 module），内联 onclick 依赖全局函数名
 */
function procBlocksHtml(ex, mid){
  if(!ex) return '';
  // ★ 2026-11-20（用户要求「调用的 agent/skill/tool 在对应环节标识出来」）：
  //   历史回放走的是 card_data.exec 重建，与实时路径是**两套代码**，必须成对维护。
  //   这里提供与 11-pipeline.js 同名的徽章函数（全局作用域，后加载者覆盖，实现逐字一致）。
  const _bd = (kind, name) => {
    if(!name) return '';
    const t = String(name);
    const c = kind === 'agent' ? 'ba' : (kind === 'skill' ? 'bs' : 'bm');
    const ic = kind === 'agent' ? '🤖' : (kind === 'skill' ? '🧩' : '🔌');
    const lbl = kind === 'agent' ? 'Agent' : (kind === 'skill' ? '技能' : 'MCP');
    return `<span class="proc-badge ${c}" title="${lbl}：${escA(t)}">${ic} ${esc(t)}</span>`;
  };
  const now = new Date().toLocaleTimeString('zh-CN',{hour12:false,hour:'2-digit',minute:'2-digit',second:'2-digit'});
  const uid = (mid || 'h' + Math.random().toString(36).slice(2,8));
  let steps = [];
  /* ★ 2026-10-27（用户："意图识别环节总是匹配到具体的 agent，不能提供更好理解的内容吗"）：
     历史消息也要有「意图理解」这一行 —— 否则**刷新前看得到、刷新后消失**，
     同一份数据两套呈现（本仓已因这类前后端不一致被反馈过多次）。
     数据源 = card_data.exec.brief（stream.py 阶段 4 随消息落库）；
     老消息没有这个键 ⇒ 不产生该行，行为与从前一致。 */
  if(ex.brief && (ex.brief.goal || ex.brief.followup)){
    steps.push({icon:'🔍', title:'意图识别', status:'done', cls:'stage',
      sub: ex.brief.goal ? ('理解：' + esc(String(ex.brief.goal))) : '按你的确认继续（本轮不重新分析目标）',
      body: (typeof _intentBriefBody === 'function') ? _intentBriefBody(ex.brief, {}) : esc(ex.brief.goal || '')});
  }
  /* ★ 2026-10-28（用户反馈「执行过程的秩序输出，不是强调收编到对应的执行环节吗，
        不用给出统一的思考过程的输出」）：
     原来这里无条件把 `ex.reasoning` 渲染成一个**大块「💭 思考过程」**，
     而 reasoning 里混着两类东西：模型真 CoT + 7 类系统进度提示
     （收到补充指令/判断要调工具/工具结果弱相关/重复调用收敛/写操作已记入/harness 持续工作）。
     ⇒ 用户看到的就是"一堆统一思考过程"，而不是各归各位。
     现在拆成两条通道（落库侧已分开：exec.reasoning / exec.notices）：
       · reasoning ⇒ 只在**确实是模型心智链**时渲染，且标题改为「模型思考」以示区分
       · notices   ⇒ 按 kind 收编到对应环节的展开区（不独立成大块） */
  const _notices = Array.isArray(ex.notices) ? ex.notices : [];
  // ★ 2026-11-27（方案 A）：思考与系统提示都**默认折叠**，与实时路径同口径。
  //   原来这里 reasoning 是一整块展开文本、notices 逐条平铺 —— 刷新后依旧"一大片"。
  if(ex.reasoning){
    const _rt = String(ex.reasoning);
    steps.push({icon:'💭', title:'模型思考', status:'done', sub:'（模型推理过程 · 点击展开）',
      body:`<details style="margin:4px 0;"><summary style="cursor:pointer;font-size:12.5px;color:var(--mut);">展开完整思考（${_rt.length} 字）</summary><div style="white-space:pre-wrap;font-size:12.5px;line-height:1.65;padding:6px 2px;">${esc(_rt)}</div></details>`,
      cls:'thinking'});
  }
  // 系统进度提示：一张「执行说明」卡，按来源分组折叠，不再逐条平铺
  if(_notices.length){
    const _ng = {};
    _notices.forEach(n=>{
      const t = (n && typeof n === 'object') ? (n.text || '') : String(n || '');
      if(!t) return;
      const m = t.match(/^\s*（([^）]{1,12})）/);
      const k = m ? ('（'+m[1]+'）')
                  : (((n && typeof n === 'object') && (n.kind || n.phase)) ? String(n.kind || n.phase) : '其他提示');
      (_ng[k] = _ng[k] || []).push(t);
    });
    const _ntBody = Object.keys(_ng).map(k=>{
      const lines = _ng[k].map(t=>`<div style="padding:2px 0;font-size:12.5px;color:var(--mut);">· ${esc(t)}</div>`).join('');
      return `<details style="margin:4px 0;"><summary style="cursor:pointer;font-size:12.5px;color:var(--mut);">${esc(k)} · ${_ng[k].length} 条</summary>${lines}</details>`;
    }).join('');
    if(_ntBody){
      const _nTotal = Object.keys(_ng).reduce((a,k)=>a+_ng[k].length,0);
      steps.push({icon:'📌', title:`执行说明（${_nTotal}）`, status:'done',
                  sub:'系统进度提示 · 按来源折叠', body:_ntBody, cls:'notice'});
    }
  }
  /* ★ 2026-11-19（结构对齐标杆）：历次生成尝试收进过程区，**正文一律不折叠**。
     数据源 = card_data.exec.attempts（产生时打标，见 core/attempt_trace.py）；
     老消息无该字段 ⇒ 不产生该行，刷新后与旧版逐字节一致。
     ⚠️ 用原生 <details> 折叠尝试正文，不给 .proc-body / .msg.ai .body 加任何
        max-height / overflow-y —— 门禁 verify_answer_no_inner_scroll 守着这条。 */
  const _attempts = Array.isArray(ex.attempts) ? ex.attempts : [];
  if(_attempts.length > 1){
    const _kLabel = {answer:'首次', continuation:'续写', retry:'重跑'};
    const _aBody = _attempts.map(a=>{
      const idx = Number((a && a.index) || 0) + 1;
      const k = _kLabel[(a && a.kind)] || ((a && a.kind) || '生成');
      const n = Number((a && a.chars) || 0);
      const txt = esc((a && a.content) || '');
      return `<details style="margin:5px 0;"><summary style="cursor:pointer;font-size:12.5px;color:var(--mut);">第 ${idx} 次 · ${esc(k)}${n?' · '+n+' 字':''}${(a && a.truncated)?'（已截断）':''}</summary><div style="white-space:pre-wrap;font-size:12px;line-height:1.6;padding:6px 2px;">${txt}</div></details>`;
    }).join('');
    steps.push({icon:'↻', title:`生成尝试（${_attempts.length}）`, status:'done', cls:'attempts',
      sub:_attempts.map(a=>_kLabel[(a && a.kind)] || '生成').join(' → '), body:_aBody});
  }
  /* ★ 2026-11-20：编排正文只留最终 SysML，中间版本/包树/确认单随消息落在
     card_data.exec.process_artifacts，这里以折叠块还原——过程可见但不抢正文。
     老消息无该字段 ⇒ 不产生该行，逐字节兼容。 */
  const _folded = Array.isArray(ex.process_artifacts) ? ex.process_artifacts : [];
  if(_folded.length){
    const _fBody = _folded.map((a,i)=>{
      const lang = esc((a && a.lang) || '文本');
      const txt = esc((a && a.text) || '');
      return `<details style="margin:5px 0;"><summary style="cursor:pointer;font-size:12.5px;color:var(--mut);">中间产物 ${i+1} · ${lang}${txt.length?' · '+txt.length+' 字':''}</summary><pre style="white-space:pre-wrap;font-size:12px;line-height:1.6;padding:6px 2px;margin:0;">${txt}</pre></details>`;
    }).join('');
    steps.push({icon:'🗂', title:`过程产物（${_folded.length}）`, status:'done', cls:'artifacts',
      sub:'中间版本/包树/确认单（正文只保留最终版本）', body:_fBody});
  }
  /* ★ 2026-11-19 P1-3：编排路径显式标记。此前用户只能从"attempts 为空"反推，
     很容易误以为是漏标；现在直接说明"本轮走的是多子任务编排，不适用单次尝试回放"。 */
  if(ex.flow_kind === 'orchestrated'){
    steps.push({icon:'🧩', title:'执行方式：多子任务编排', status:'done', cls:'flowkind',
      sub:'由多个子任务协作完成，不适用单次生成尝试回放', noBody: true});
  }
  if(ex.agent) steps.push({icon:'🤖', title:`子智能体：${esc(ex.agent)}`, status:'done', sub:'✓ 已完成', cls:'agent', noBody: true, badges: _bd('agent', ex.agent)});
  const subs = ex.subtasks||[];
  if(subs.length){
    const doneN = subs.filter(s=>s.status==='done').length;
    const failN = subs.length - doneN;
    // V2.7 文本计划清单（替代 DAG 画布）：每行 状态 + 标题 + Agent + 耗时
    const planList = '<div style="display:flex;flex-direction:column;gap:5px;padding:2px 0;">' +
      subs.map((s,i)=>{
        const run = s.status==='run';
        const stTxt = run ? '执行中' : (s.status==='failed' ? '失败' : (s.status==='partial' ? '部分完成' : '完成'));
        const stCls = run ? 'w' : (s.status==='failed' ? 'r' : 'ok');
        const spin = run ? '<span class="proc-spin"></span>' : '';
        const dep = (s.deps&&s.deps.length) ? '<span style="color:var(--mut);font-size:12px;">依赖: '+esc(s.deps.join('、'))+'</span>' : '';
        const lat = s.latency_ms ? '<span style="color:var(--mut);font-size:12px;">⏱ '+(s.latency_ms/1000).toFixed(1)+'s</span>' : '';
        return '<div style="display:flex;align-items:center;gap:6px;font-size:12.5px;flex-wrap:wrap;">'
          + '<span style="color:var(--mut);font-size:12px;min-width:16px;">'+(i+1)+'.</span>'
          + '<span class="st '+stCls+'" style="min-width:56px;text-align:center;">'+spin+stTxt+'</span>'
          + '<b style="min-width:0;overflow:hidden;text-overflow:ellipsis;white-space:nowrap;">'+esc(s.title||s.key||('t'+(i+1)))+'</b>'
          + (s.agent?'<span style="color:var(--mut);font-size:12px;">'+esc(s.agent)+'</span>':'')
          + lat + dep + '</div>';
      }).join('') + '</div>';
    /* ★ 2026-10-20（单点重跑）：run_id 存在时提供入口——默认预填失败/部分完成的
       第一个子任务，可改。rerun 只清状态，执行自动接既有 resume（其余任务复用）。
       ★ 2026-10-20（Task #43 观测性 trace）：「⏱ 执行轨迹」与重跑并排 ——
       回答"这次编排的时间花在哪、每个节点多少 token"（span 树，见 03-chat.js
       的 orchTracePanel；老批次无 span 时明说"上线前的批次"，不装空面板）。 */
    let rerunHtml = '';
    const _runId = ex.run_id || (window._lastOrchRunId || 0);
    if(_runId){
      const _bad = subs.find(s=>s.status && s.status!=='done' && s.status!=='run');
      rerunHtml = `<div style="margin-top:6px;display:flex;gap:6px;align-items:center;flex-wrap:wrap;">
        <button class="btn sm ghost" onclick="orchRerunPrompt(${_runId})">↻ 重跑子任务</button>
        <button class="btn sm ghost" onclick="orchTracePanel(${_runId}, this)" title="查看本次编排各阶段耗时与 token 成本">⏱ 执行轨迹</button>
        <span style="font-size:12px;color:var(--mut);">重跑会连同依赖它的下游一起重跑，其余任务复用结果</span>
      </div>`;
      window._orchRerunDefault = _bad ? (_bad.key || '') : '';
    }
    // ★ 2026-11-20：历史侧子任务卡补 skills（落库字段 subtasks[].skills），
    //   让展开体里也能看到"这一步用了哪些技能"。
    subs.forEach(s=>{ if(s && !Array.isArray(s.skills)) s.skills = []; });
    const body = planList + subs.map(s=>subtaskCardHtml(s)).join('') + rerunHtml;
    steps.push({icon:'📋', title:`计划清单（${subs.length} 任务：${doneN} 完成${failN?` / ${failN} 失败`:''}）`, status:'done', sub:`${doneN}/${subs.length}`, body, cls:'orchestrate'});
  }
  (ex.tools||[]).forEach((t, i)=>{
    const statusCls = t.ok===true ? 'ok' : (t.ok===false ? 'err' : 'run');
    const statusText = t.ok===true ? '✓ 成功' : (t.ok===false ? '✗ 失败' : '⏱ 执行中');
    const cls = 'tool' + (t.ok===true ? ' success' : (t.ok===false ? ' error' : ''));
    const res = t.error || t.result || '-';
    // 2026-09-25（对齐 Claude Code / Codex，且遵守"两条渲染路径成对维护"）：头部一行结果摘要。
    // ⚠️ ① 不加 ✓/✗ 前缀 —— 头部已有 statusText（"✓ 成功/✗ 失败"）与状态徽章，加了会三处重复；
    //    ② 这里 s.sub 在下面模板中是**未转义**插值（原有 sub 均为字面量），故必须先 esc()。
    const subTxt = (res && String(res) !== '-')
      ? ' · ' + esc(typeof _toolSumm === 'function' ? _toolSumm(res, 60) : String(res).slice(0, 60))
      : '';
    let body = (t.arguments?`<div class="proc-tool-param">参数：${esc(typeof t.arguments==='string'?t.arguments:JSON.stringify(t.arguments))}</div>`:'');
    // P0-2 历史工具失败：三段式错误面（why/next 由后端持久化或前端推断）
    if(t.ok===false && t.error){
      const what = String(t.error).slice(0,120);
      body += `<div class="errface">
        <div class="ef-row"><span class="ef-k">发生了什么：</span><span class="ef-v">${esc(what)}</span></div>
        <div class="ef-row"><span class="ef-k">为什么：</span><span class="ef-v">${esc(t.why || _toolErrWhy(t.error))}</span></div>
        <div class="ef-row"><span class="ef-k">下一步：</span><span class="ef-v">${esc(t.next || '可复制错误详情，在输入框反馈让 AI 换一种方式继续执行')}</span></div>
        <div class="ef-act"><span class="pr-act" style="color:var(--blue-d);" onclick="copyToolError(this)">📋 复制错误详情</span></div>
      </div>`;
    }
    // P0-2 历史工具结果：截断展示可展开/复制（truncated 标记随 card_data.exec 持久化）
    // V2.7：失败且已有错误面时跳过结果区（错误信息已在 errface 展示，避免重复占位）
    if(!(t.ok===false && t.error)){
      // SRS-GN-CO（2026-09-21）：覆盖性工具结果渲染为行业风格富组件（DOORS 矩阵/Cameo 链/Polarion 风险分级），
      // 内嵌「预览大图」入口；JSON 截断或非覆盖工具时回退原文本展示。
      // ⚠️ 2026-11-03（浏览器 E2E 实测）：多方案对比表**不在这里渲染**。
      //   原因：执行过程区**默认收起**（`.proc-timeline` display:none），
      //   实测表格在 DOM 里内容全对，但 rect 全 0 ⇒ **用户看不见**。
      //   ⇒ 已提升为**消息级独立卡片**（05-markdown.js 调 `altCardFromTools`），
      //      与编排卡 renderOrchCard 同样处理。此处若再渲染一份会**重复**。
      const covHtml = (typeof covTryCard === 'function') ? covTryCard(t.name, t.result, t.arguments) : null;
      if(covHtml){
        body += `<div class="proc-tool-result" style="border:none;padding:0;">${covHtml}</div>`;
      } else {
        body += `<div class="proc-tool-result ${t.truncated?'trunc':''}">
        <div class="pr-head"><span>结果</span>${t.truncated?`<span class="pr-act" onclick="toolExpand(this)">展开全文</span>`:''}<span class="pr-act" onclick="copyToolResult(this)">📋 复制</span></div>
        <div class="pr-body">${esc(String(res))}</div></div>`;
      }
    }
    // P0-1 历史工具耗时（exec 持久化 elapsed_ms 时显示）
    const elapsedSub = t.elapsed_ms ? ` · ⏱ ${(t.elapsed_ms/1000).toFixed(1)}s` : '';
    steps.push({icon:'🛠', title:`调用 ${esc(t.name)}`, status:t.ok===true?'done':(t.ok===false?'error':'run'), sub:statusText+elapsedSub+subTxt, body, cls, badge: statusText, badgeCls: statusCls,
      // ★ 2026-11-20：历史回放同样标出「谁调的 / 哪个技能指导的」，与实时路径一致。
      badges: _bd('agent', t.agent) + _bd('skill', t.skill || t.skill_guide)});
  });
  // 2026-11-20（米爸二次反馈）：移除历史侧「执行参与方」集中汇总块——
  //   与逐环节徽章（178 行的 badges）重复，且集中展示不需要。
  //   "谁在干活"由每个环节自身的 badge 回答，不再单列一张汇总卡。
  // V2.6 历史消息执行过程：统一收口条（默认收起）+ 时间线容器（点击展开按层级回看）
  const timeline = steps.map((s,i)=>`<div class="proc-block collapsed ${s.cls||''}"><div class="proc-head" onclick="toggleProc(this)"><span>${s.icon}</span><span class="proc-title">${s.title}</span>${s.sub?`<span class="proc-sub">${s.sub}</span>`:''}${s.badges||''}${s.badge?`<span class="tool-status ${s.badgeCls}">${s.badge}</span>`:''}<span class="chev">▾</span><span class="proc-time">${now}</span></div>${s.noBody?'':`<div class="proc-body">${s.body||''}</div>`}</div>`).join('');
  if(!steps.length) return '';
  const failN = (ex.tools||[]).filter(t=>t.ok===false).length;
  const sumTxt = `✓ 已完成 · ${steps.length} 环节${failN?` · ${failN} 失败`:''}`;
  // 2026-09-25：历史还原路径也要带「🔍 详情」入口 —— 此前只有流式当时的收口条注入了按钮，
// 刷新后（走本函数从 card_data.exec 还原）按钮消失，同一份数据两套呈现（前后端一致性缺口，实测）。
  return `<div class="hist-proc"><div class="proc-summary collapsed" onclick="histProcToggle(this)">${sumTxt}${(typeof _procDetailBtn === 'function') ? _procDetailBtn() : ''}<span class="chev">▾</span></div><div class="proc-timeline">${timeline}</div></div>`;
}

// ── P0-1/P0-2：编排结果卡（子任务轨迹摘要 + 另存为/打开流程） ──
function renderOrchCard(cd){
  const plan = cd.plan||[];
  const doneN = plan.filter(p=>p.status==='done').length;
  // ★ 2026-11-05（conv 990461 实测）：旧口径 `plan.length - doneN` 把 partial
  //   （依赖阻塞、根本没跑）和 skipped（主动放弃）全算成「失败」⇒ 1 个真失败
  //   被报成「0 完成 / 6 失败」。与 11-pipeline.js 实时 DAG 口径对齐：只数 failed，
  //   其余非 done 单独报「未完成」，不再把「没做」说成「做砸了」。
  const failN = plan.filter(p=>p.status==='failed').length;
  const pendingN = plan.filter(p=>p.status && p.status!=='done' && p.status!=='failed').length;
  const degraded = cd.degraded ? `<span class="st w" style="margin-left:4px;">降级</span>` : '';
  // Task 14：编排汇总状态徽章（card_data.orchestrated_status：full/partial/failed）
  const osc = cd.orchestrated_status;
  const oscBadge = osc==='full' ? '<span class="st ok" style="margin-left:4px;">✅ 完整</span>'
    : osc==='partial' ? '<span class="st w" style="margin-left:4px;">⚠️ 部分完成</span>'
    : osc==='failed' ? '<span class="st r" style="margin-left:4px;">✗ 失败</span>' : '';
  // Task 14：编排部分完成 → 交付物缺失提示（N = 非 done 子任务数）
  let partialHint = '';
  if(osc === 'partial'){
    const missN = plan.filter(p=>p.status && p.status!=='done').length;
    if(missN) partialHint = `<div style="margin-top:5px;color:var(--amb);font-size:12.5px;">⚠️ 编排部分完成，${missN} 个交付物缺失（建议补充缺失子任务后重跑或人工补录）</div>`;
  }
  // 子任务轨迹列表（状态徽章/专长标签/摘要前 60 字/耗时/错误）
  const rows = plan.map(p=>subtaskCardHtml(p)).join('');
  // ★ 2026-11-27（用户要求）：记忆沉淀告知。
  //   非流式编排没有 SSE，后端把「存了什么」塞进 `card_data.memory_notice`；
  //   空串 = 本次没存 / 子任务 / 不该打扰（后端已判过）⇒ 这里不需要再判一次。
  //   ⚠️ 必须 esc：notice 里含**用户/模型产出的原文摘要**，直接插 innerHTML 是可注入面。
  const memNotice = cd.memory_notice
    ? '<div style="margin-top:5px;font-size:12.5px;color:var(--mut);">' + esc(String(cd.memory_notice)) + '</div>'
    : '';
  // P1-2 历史编排：run 级预算进度条（done 事件 run_budget 已随 card_data 持久化）
  const rb = cd.run_budget;
  let budgetHtml = '';
  if(rb && (rb.used_tokens||0) > 0){
    const pct = Math.min(100, Math.round((rb.used_tokens||0)/(rb.budget||1)*100));
    budgetHtml = `<div style="display:flex;align-items:center;gap:6px;font-size:12px;color:var(--mut);margin-top:5px;">
      <span title="本运行 token 用量">🪙 ${Number(rb.used_tokens).toLocaleString()}/${Number(rb.budget||0).toLocaleString()} tokens</span>
      <span style="width:90px;height:5px;background:var(--line,#e5e8ee);border-radius:3px;overflow:hidden;display:inline-block;"><span style="display:block;height:100%;width:${pct}%;background:${pct>=100?'var(--red,#d93636)':pct>=70?'var(--amber,#c98a2e)':'var(--grn,#3b6d11)'};"></span></span>
      <span>${pct}%</span>${rb.hit?'<span class="st w">预算触顶</span>':''} · 子任务 ${rb.executed||0}/${rb.max_tasks||'-'}
    </div>`;
  }
  // P0-1（T9）：反思闭环评审展示（评分/通过/修订轮次/问题数）
  // ★★ 2026-10-30（用户「0/100 未通过 · 评审解析失败，这个评审的依据是什么，看不出来」）：
  //   原实现只显示「0/100 未通过 · 修订 2 轮 · 1 项问题」，**没有任何可判断的依据**：
  //     · 按什么标准评的？（criteria 从未出过服务器）
  //     · 多少分算过？（pass_score 默认 70，界面没写 ⇒ "72 未通过"看着像 bug）
  //     · "解析失败"是模型没吐 JSON，还是调用直接报错？（异常被吞，连类型都没留）
  //   现在：分数旁标出通过线；问题行始终展开；下面加一行可点的「依据 / 证据」，
  //   展开后能看到标准原文、输入规模、以及失败时的原始回包摘要。
  const ref = cd.reflection;
  let refHtml = '';
  if(ref && ref.enabled && ref.score !== undefined && ref.score !== null){
    const rOk = ref.passed;                     // true / false / null（null = 评审未完成）
    const _unknown = (ref.passed === null || ref.passed === undefined);
    const _ps = (ref.pass_score !== undefined && ref.pass_score !== null) ? ref.pass_score : null;
    const _ev = ref.eval || {};
    const _dg = _ev.diag || {};
    const _issues = ref.issues || [];
    // 依据与证据（默认收起）：这一段才是"凭什么给这个分"的答案
    const _crit = String(ref.criteria || '').trim();
    const _lines = [];
    if(_crit) _lines.push('<b>评审标准</b>（实际传给评审模型的标准原文）：<div style="white-space:pre-wrap;color:var(--ink,#333);margin:2px 0 6px;">' + esc(_crit) + '</div>');
    if(_ps !== null) _lines.push('通过线：<b>' + _ps + '</b> 分（' + (ref.score >= _ps ? '已达线' : '未达线') + '）');
    if(_ev.in_chars) _lines.push('评审输入：' + Number(_ev.in_chars).toLocaleString() + ' 字符' + (_ev.max_tokens ? ' · 输出上限 ' + _ev.max_tokens + ' tokens' : ''));
    if(_ev.rounds_used) _lines.push('评审轮次：首评 + ' + Math.max(0, _ev.rounds_used - 1) + ' 次修订');
    if(_dg.error_type) _lines.push('<span style="color:var(--red,#c92a2a);">调用异常：' + esc(_dg.error_type) + ' · ' + esc(_dg.error_msg || '无详情') + '</span>');
    if(_dg.raw_len !== undefined) _lines.push('<span style="color:var(--amber,#c9821a);">解析失败证据：回包 ' + _dg.raw_len + ' 字符' + (_dg.finish_reason ? ' · finish_reason=' + esc(_dg.finish_reason) : '') + '</span>');
    if(_dg.raw_head) _lines.push('<div style="white-space:pre-wrap;color:var(--mut);background:#f7f8fa;border-radius:4px;padding:4px 6px;margin-top:2px;max-height:90px;overflow:auto;">回包开头：' + esc(String(_dg.raw_head).slice(0, 240)) + '</div>');
    if(!_lines.length) _lines.push('本次未记录评审依据（该轮早于 2026-10-30 的依据落库改动）');
    const _bodyId = 'refwhy-' + Math.random().toString(36).slice(2, 8);
    refHtml = `<div class="proc-line" style="padding:2px 0;font-size:12.5px;color:var(--mut);">🔍 质量评审：${_unknown?`<b style="color:var(--mut);">未完成</b> <span class="st w">评审不可用</span>`:`<b style="color:${rOk?'var(--grn)':'var(--amb)'};">${ref.score}/100</b>${_ps!==null?`<span style="font-size:12px;">（通过线 ${_ps}）</span>`:''} ${rOk?'<span class="st ok">✓ 通过</span>':'<span class="st w">未通过</span>'}`}${ref.rounds>1?` · 修订 ${ref.rounds-1} 轮`:''}${!_unknown&&_issues.length?` · ${_issues.length} 项问题`:''}${ref.degraded?' · <span class="st w">降级</span>':''}`
      + `<span style="cursor:pointer;color:var(--blue-d,#3478f6);margin-left:6px;" onclick="(function(el){var b=document.getElementById('${_bodyId}');if(b){b.style.display=b.style.display==='none'?'block':'none';el.textContent=b.style.display==='none'?'依据 ›':'收起 ▾';}})(this)">依据 ›</span>`
      + (_issues.length?`<div style="color:var(--mut);font-size:12px;margin-top:2px;">${_issues.slice(0,3).map(x=>'· '+esc(x)).join('<br>')}${_issues.length>3?`<br>· 其余 ${_issues.length-3} 项…`:''}</div>`:'')
      + `<div id="${_bodyId}" style="display:none;font-size:12px;color:var(--mut);margin-top:4px;padding:6px 8px;border-left:2px solid var(--line,#e5e8ee);line-height:1.7;">${_lines.join('<br>')}</div></div>`;
  }
  // 2026-09-29（用户反馈）：AI 输出完成后，最下方平铺的子任务卡片"那一坨"默认收起 ——
  // ★ 2026-11-04：计划校验 + 重规划（此前只进 SSE 事件与日志，**刷新即丢**，事后无法回答
  //   "这轮计划合不合规""为什么少了几个任务"）。数据源：
  //     · card_data.plan_guard → core/plan_guard.py 的 {violations:[{code,severity,message,fix,...}]}
  //     · card_data.replan     → 本轮重规划动作摘要（含 action=none，"为什么不动"同样要留）
  //   两段都默认收起，只在一行 chip 里报数量 —— 与既有"汇总 chip + 展开明细"的交互一致。
  const _pgv = (cd.plan_guard && cd.plan_guard.violations) || [];
  const _rpv = Array.isArray(cd.replan) ? cd.replan : [];
  const _ACT_LABEL = {early_stop: '提前收敛', stop: '停止剩余', refine: '上下文精修', none: '无动作'};
  let planAuditHtml = '';
  if(_pgv.length || _rpv.length){
    const _errN = _pgv.filter(v=>v.severity==='error').length;
    const _acts = _rpv.filter(x=>x.action && x.action!=='none');
    const _head = [];
    if(_pgv.length) _head.push(`计划校验 ${_pgv.length} 项${_errN?`（${_errN} 项严重）`:''}`);
    if(_acts.length) _head.push(`执行中调整 ${_acts.length} 次`);
    const _id = 'pga-' + Math.random().toString(36).slice(2, 8);
    const _lines = [];
    _pgv.slice(0, 4).forEach(v=>{
      const c = v.severity==='error' ? 'var(--red,#c92a2a)' : 'var(--amb,#c9821a)';
      _lines.push(`<span style="color:${c};">${v.severity==='error'?'✗':'!'}</span> ${esc(v.message || v.code || '')}`
        + (v.fix ? `<span style="color:var(--mut);"> → ${esc(v.fix)}</span>` : ''));
    });
    if(_pgv.length > 4) _lines.push(`… 其余 ${_pgv.length-4} 项（完整清单见 card_data.plan_guard）`);
    _rpv.slice(-6).forEach(x=>{
      const lb = _ACT_LABEL[x.action] || x.action || '';
      const sk = (x.skipped||[]).length ? `（放弃 ${x.skipped.join('、')}）` : '';
      _lines.push(`<span style="color:var(--blue-d,#3478f6);">↻ ${esc(lb)}</span>${esc(String(x.reason||'').slice(0,140))}${esc(sk)}`);
    });
    planAuditHtml = `<div class="proc-line" style="padding:2px 0;font-size:12.5px;color:var(--mut);">🧭 ${_head.join(' · ')}`
      + `<span style="cursor:pointer;color:var(--blue-d,#3478f6);margin-left:6px;" onclick="(function(el){var b=document.getElementById('${_id}');if(b){b.style.display=b.style.display==='none'?'block':'none';el.textContent=b.style.display==='none'?'明细 ›':'收起 ▾';}})(this)">明细 ›</span>`
      + `<div id="${_id}" style="display:none;font-size:12px;color:var(--mut);margin-top:4px;padding:6px 8px;border-left:2px solid var(--line,#e5e8ee);line-height:1.7;">${_lines.join('<br>')}</div></div>`;
  }
  //   只留一行汇总 chip（🕸 自动编排 · N 个子任务 · 完成 M + 状态徽章），点击展开明细。
  //   此前 rows 默认展开，与已收起的执行过程收口条（V2.6）设计不一致，完成后霸屏。
  return `<div class="rc">
    <div class="rc-chip b" style="cursor:pointer;user-select:none;" title="点击展开/收起子任务明细" onclick="orchDetailToggle(this)">🕸 自动编排 · ${plan.length} 个子任务 · ${doneN} 完成${failN?` / ${failN} 失败`:''}${pendingN?` / ${pendingN} 未完成`:''}${degraded}${oscBadge}<span class="chev" style="margin-left:6px;font-size:11.5px;">▾</span></div>
    ${partialHint}
    ${memNotice}
    ${budgetHtml}
    ${refHtml}
    ${planAuditHtml}
    <div class="proc-body orch-detail" style="display:none;">${rows}</div>
  </div>`;
}
// 编排卡子任务明细：展开/收起（chip 行点击）
function orchDetailToggle(chipEl){
  const body = chipEl.parentElement && chipEl.parentElement.querySelector('.orch-detail');
  if(!body) return;
  const open = body.style.display === 'none';
  body.style.display = open ? '' : 'none';
  const ch = chipEl.querySelector('.chev');
  if(ch) ch.style.transform = open ? 'rotate(90deg)' : '';
}
/* ── 写操作待人工确认卡（HIL）────────────────────────────────────────────────
 * ★ 2026-11-13 新增。
 *
 * 【为什么必须有这个函数（真机实证 conv 990727）】
 *   此前**没有任何前端代码消费 `card_data.confirm`**：
 *     · 实时路径：`hil_confirm` 事件只进「执行过程时间线」（默认折叠在"详情"里）
 *       ⇒ 用户只看到 done 帧那句**不可点击**的文本「写操作已进入人工确认队列」；
 *     · 刷新路径：`msg_type='hil_confirm'` 的消息在 `renderRichCard` 里**没有分支**
 *       ⇒ 退化成普通文本气泡，**「批准/拒绝」按钮彻底消失**。
 *   两处叠加 ⇒ 用户**根本无法确认**，确认单一直挂在 `hil_confirmations` 表里（当时 19 条 pending）。
 *
 * 【数据来源】（两处都已完整，不需要后端改）
 *   · 历史：消息 `card_data.confirm`（id/tool/preview/arguments/timeout_at/… 全在）
 *   · 实时：`hil_confirm` SSE 事件（同名字段）
 *
 * 【可逆性独立判定】kind 来自后端双源分类，**不采信模型自述**。
 */
function hilConfirmCardHtml(c){
  c = c || {};
  const cid = parseInt(c.id || 0, 10);
  if(!cid) return '';
  // ★ id 前缀可配：时间线卡（hil）与消息流卡（hilmsg）会**同时存在**于同一页，
  //   用同一套 id ⇒ HTML id 重复 ⇒ `getElementById` 只命中第一个（时间线那张），
  //   处置时禁用按钮会漏掉消息流那张 ⇒ 用户能重复点。故用不同前缀隔开。
  const _p = c.idPrefix || 'hil';
  const irreversible = (c.kind === 'destructive');
  const border = irreversible ? '#F09595' : '#EF9F27';
  const bg    = irreversible ? '#FCEBEB' : '#FAEEDA';
  const title = irreversible ? '#A32D2D' : '#854F0B';
  const kindTxt = irreversible
    ? '<strong style="color:var(--red,#C0392B);">不可逆</strong>（删除/覆盖/导入类，出错无法回滚）'
    : '<strong style="color:var(--orange,#B96A00);">可逆写</strong>（创建/修改类，通常可撤销）';
  const bn = parseInt(c.batch_count || 1, 10);
  const batchTxt = bn > 1
    ? `<div style="margin-top:4px;"><b>本批共 ${bn} 项</b>（同类动作已合并，一次批准覆盖整批）</div>` : '';
  const args = c.arguments
    ? (typeof c.arguments === 'string' ? c.arguments : JSON.stringify(c.arguments, null, 1)) : '';
  const prev = c.preview || '';
  const tool = c.tool || '';
  // ★ 2026-11-27：批内逐条 —— batch_items 平铺，每项独立决策按钮。
  //   已决项只读展示，不再渲染按钮（刷页面也不会重复问）。
  let _items = c.batch_items || [];
  if(typeof _items === 'string'){ try{ _items = JSON.parse(_items)||[]; }catch(e){ _items = []; } }
  const _perItem = (Array.isArray(_items) && _items.length > 1) ? _items.map((it, i)=>{
    const _d = String(it.decision||'').trim();
    const _r = String(it.result||'').trim();
    const _label = esc(String(it.preview||it.target||it.tool||('第 '+(i+1)+' 项')).slice(0,90));
    if(_d || _r){
      const _st = _d === 'reject' ? '<span style="color:#A32D2D;">✕ 已拒绝</span>'
        : (_r ? '<span style="color:#3B6D11;">✓ 已执行</span>' : '<span style="color:#185FA5;">✓ 已批准</span>');
      return `<div style="margin-top:5px;font-size:12.5px;">${i+1}. ${_label}　${_st}${_r ? '　<span style="color:var(--mut);">'+esc(_r.slice(0,60))+'</span>' : ''}</div>`;
    }
    return `<div style="margin-top:5px;font-size:12.5px;display:flex;gap:6px;align-items:center;flex-wrap:wrap;">`
      + `<span>${i+1}. ${_label}</span>`
      + `<button class="btn sm ghost" id="${_p}-ok-${cid}-${i}" onclick="hilInlineDecide(${cid}, true, ${i})">批准</button>`
      + `<button class="btn sm ghost" id="${_p}-no-${cid}-${i}" onclick="hilInlineDecide(${cid}, false, ${i})">拒绝</button></div>`;
  }).join('') : '';
  return `<div class="hil-card" data-cid="${cid}" style="border:1px solid ${border};background:${bg};border-radius:10px;padding:10px 12px;margin-top:8px;">`
    + `<div style="font-size:13.5px;font-weight:500;color:${title};">⏸ 写操作待你确认</div>`
    + `<div style="font-size:12.5px;line-height:1.7;margin-top:6px;">`
    +   `<div><b>动作：</b>${esc(tool)}</div>`
    +   (prev ? `<div><b>影响面：</b>${esc(prev)}</div>` : '')
    +   `<div><b>性质：</b>${kindTxt}</div>`
     +   (c.reason ? `<div><b>依据：</b>${esc(String(c.reason).slice(0,90))}</div>` : '')
     +   batchTxt
     +   _perItem
     +   `<div style="color:var(--mut);margin-top:6px;">批准后才会真正执行；<b>在此之前不会产生任何副作用</b>。拒绝则该动作不生效。</div>`
    +   (args ? `<details style="margin-top:6px;"><summary style="cursor:pointer;color:var(--mut);font-size:12.5px;">查看原始参数</summary>`
    +        `<div style="max-height:120px;overflow:auto;white-space:pre-wrap;background:var(--bg,#f6f7f9);border:1px solid var(--line);border-radius:6px;padding:6px 8px;margin-top:4px;font-size:12px;">${esc(args)}</div></details>` : '')
    +   `<div style="margin-top:8px;display:flex;gap:8px;align-items:center;flex-wrap:wrap;">`
    +     `<button class="btn sm ${irreversible ? '' : 'grn'}" id="${_p}-ok-${cid}" onclick="hilInlineDecide(${cid}, true)">✓ 批准并执行</button>`
    +     `<button class="btn sm ghost" id="${_p}-no-${cid}" onclick="hilInlineDecide(${cid}, false)">✕ 拒绝</button>`
    +     `<span style="font-size:12px;color:var(--mut);">确认单 #${cid}${c.timeout_at ? ' · 超时 ' + esc(String(c.timeout_at).slice(5,16)) : ''}</span>`
    +   `</div></div></div>`;
}

/* ── 富卡片渲染（FR-HIL-1/2 中间结果逐条确认 · FR-CIA · FR-VR/VC 可视化） ── */
function renderRichCard(type, cd, content) {
  if(!cd) return '';
  // ★ 2026-11-13：写操作待人工确认卡（msg_type='hil_confirm'）。
  //   此前**没有**这个分支 ⇒ 刷新后确认卡退化成普通文本气泡、按钮全丢（真机 conv 990727）。
  //   数据已由后端完整落在 `card_data.confirm`（id/tool/preview/arguments/timeout_at…），前端只是没消费。
  // ★ 2026-11-13（门禁 verify_hil_ask_card 抓出）：**必须显式传 idPrefix='hilmsg'**。
  //   历史行的 `card_data.confirm` 来自后端，不含 idPrefix ⇒ 此前落到默认 'hil'，
  //   与时间线卡（procAddHilConfirm 里硬编码 'hil-'）**id 完全相同** ⇒ 同一页两张卡、
  //   `getElementById` 只命中第一张 ⇒ 处置时禁用按钮会漏掉另一张（用户可重复点）。
  //   实时插入（hilAppendMsgCard）本来就传 'hilmsg'，这里对齐后两处前缀一致。
  if(type==='hil_confirm' && cd.confirm) return hilConfirmCardHtml(Object.assign({}, cd.confirm, {idPrefix:'hilmsg'}));

  // ⚠️ 2026-11-03（平台化改造）：此处**不再**有"多方案对比卡"分支。
  //   多方案对比改由**平台工具** `alternatives_score` 的调用结果驱动 ——
  //   在工具事件流（11-pipeline.js）与历史回放（本文件 procBlocksHtml）里，
  //   按**工具名**统一渲染（与覆盖性工具 covTryCard 同款机制）。
  //   ⇒ 管线与本函数都**不认识**"多方案"这个概念 ⇒ 新增/变更该能力**不必改前端路由**。
  // 2026-09-16：impact 卡优先于 sysml_views 路由——影响分析不带「代码/视图/归一校验」
  // （那是 AI 建模能力；历史消息 card_data 里残留的 sysml_views 不再劫持渲染）
  if(type==='card_impact' || (type==='impact' && (cd.impact_nodes||cd.impact_edges))){
    if((cd.impact_nodes||[]).length && typeof cardImpactSummary === 'function'){
      return cardImpactSummary(cd);
    }
    return cardImpact(cd);   // 兜底：异常/空数据走旧简缩卡
  }
  // CIA 异常引导：无变更源 / 歧义等结构化错误（FR-CIA 场景级三段式反馈）
  if(cd.ok === false && cd.code) return cardImpactGuide(cd);
  // SysML v2 视图预览：AI 建模生成代码时随消息即时投影（优先展示；代码+视图 tab 整合，聚焦同步查看）
  if(cd.sysml_views) return cardSysmlTabs(cd, content);
  // 2026-09-23：需求分析卡「空态抑制」——candidates 与 conflicts 均为空时不渲染。
  // 原条件里的 `cd.candidates||cd.conflicts` 在空数组下也为真（JS 里 [] 是 truthy），
  // 于是每次都挂一张「0 条候选条目 / ✓无冲突 / 暂无候选条目」的空转卡。
  // 数据源见 agent/pipeline_parts/cards.py::_card_candidates（entities 需求候选 + CONFLICTS 关系），
  // 实测全库恒 0 行；将来候选需求生产链路跑通，卡片会自动恢复渲染，无需再改这里。
  if(type==='card_candidates' || type==='requirement_analysis'){
    if(!(cd.candidates||[]).length && !(cd.conflicts||[]).length) return '';
    return cardCandidates(cd);
  }
  if(type==='card_review' || (type==='review' && cd.score!==undefined)) return cardReview(cd);
  return '';
}

/* ── SysML v2 视图预览卡：按意图投影 → 缩略图网格 → 点击弹窗展示大图（不依赖知识库落库） ── */
/* 缩略图网格构建（视图 tab 与独立视图卡共用）：Cytoscape 迷你实例（可交互），点击打开大图弹窗 */
/* 时间戳使用局部变量：同一会话多条消息并发渲染时，若用共享全局会被后渲染的卡覆盖，
   导致先渲染卡片的 setTimeout 回调查不到容器而漏渲染（极端多卡场景实测暴露）。 */
/* P0 性能修复：
   1) 视图模型 JSON 不再 URI 编码内联到 data-v attribute（中文3倍膨胀、HTML 解析慢、内存翻倍），
      改存内存 store（_svmVmStore），DOM 只带轻量 data-vk 索引；
   2) 缩略图 Cytoscape 不再 setTimeout 一次性全量同步挂载（多卡场景主线程阻塞），
      改 IntersectionObserver 进入视口才挂载（对齐预览区 renderSysMLInPreview 的懒挂载模式）。 */
let _svmVmSeq = 0;
const _svmVmStore = new Map();          // key → 视图模型 vm（缩略图数据源）
function svmVmStorePrune(){ _svmVmStore.clear(); }
let _svmThumbObs = null;
function _svmThumbEnsureObs(){
  if(_svmThumbObs) return _svmThumbObs;
  _svmThumbObs = new IntersectionObserver((entries)=>{
    entries.forEach(en=>{
      if(!en.isIntersecting) return;
      const th = en.target;
      _svmThumbObs.unobserve(th);       // 只挂载一次
      svmThumbMount(th);
    });
  }, { root: null, threshold: 0 });
  return _svmThumbObs;
}
// 挂载单个缩略图的 Cytoscape（从 store 取视图数据；容器不可见/数据缺失时静默跳过）
function svmThumbMount(th){
  if(!th || !th.isConnected) return;
  const box = th.querySelector('.sv-thumb-svg');
  if(!box || box.childElementCount) return;             // 已挂载
  const vm = _svmVmStore.get(th.dataset.vk);
  if(!vm || !(vm.nodes||[]).length) return;
  if(!box.clientHeight) return;                          // 容器无尺寸（隐藏 pane）→ 由切 tab 兜底
  box.classList.add('cy-loading','cy-loading-thumb');    // v6.4：缩略图加载中显示 spinner
  // v6.4 P0：整体 idle 化（缩略图小但仍需 50-80ms init；批量挂载时不抢主线程）
  window.__cyIdleMount(box, ()=>{
    const cy = svmRenderCytoscape(box, vm);
    if(cy) window.__cyIdleRun(()=>{ try{ cy.fit(undefined, 20); }catch(e){} });
    return cy;
  }, null);
}
function svmVmFromEl(el){
  // 优先内存 store；无 data-vk 的历史 DOM（升级前渲染）回退解析 data-v
  const k = el && el.dataset ? el.dataset.vk : '';
  if(k && _svmVmStore.has(k)) return _svmVmStore.get(k);
  try{ return JSON.parse(decodeURIComponent(el.dataset.v||'')); }catch(e){ return null; }
}
/* ★ 2026-11-16（米爸报「视图需要展示对应的名称，和代码同样的逻辑，不能只给个笼统的描述」）：
   视图模型里 `view.name` 是**图类型名**（"状态机图"），所有人都一样；
   真正标识"这是哪个视图"的是 nodes[0].name —— 真机 conv 999999065 里是
   「驾驶员生命周期状态机」，而代码 pane 里写的也是 `state '驾驶员生命周期状态机'`。
   ⇒ 取 nodes 里的主定义名作为视图的**具体名称**，让代码 tab 与视图 tab 对得上。 */
function svmViewSubject(vm){
  if(!vm) return '';
  for(const n of (vm.nodes||[])){
    const nm = String((n && n.name) || '').trim();
    if(nm) return nm;
  }
  return String((vm.view && vm.view.name) || '').trim();
}
function svmThumbsHtml(sv) {
  const entries = Object.entries(sv.views||{});
  if(!entries.length) return '';
  const _ts = Date.now();
  const thumbs = entries.map(([t,v])=>{
    const cnt = (v.nodes||[]).length;
    const thumbId = 'svm-thumb-'+t+'-'+_ts;
    const vk = 'vmk-' + (_svmVmSeq++);
    _svmVmStore.set(vk, v);             // 视图数据入内存 store（DOM 只带轻量 key）
    const _type = String((v.view && v.view.name) || t).split('（')[0];
    const _subj = svmViewSubject(v);
    const _cap = (_subj && _subj !== _type) ? (_type + ' · ' + _subj) : _type;
    return `<div class="sv-thumb${cnt?'':' empty'}" title="${escA(_cap)}（${escA((v.view||{}).v1||'')}）· 点击查看大图" data-vk="${vk}" onclick="openSvmPreview(this)">
      <div class="sv-thumb-svg" id="${thumbId}" style="height:170px;"></div>
      <div class="sv-thumb-cap"><b>${t}</b><span title="${escA(_cap)}">${esc(_cap)}</span><i class="sv-cnt">${cnt} 元素</i></div>
    </div>`;
  }).join('');
  // 懒挂载：缩略图进入视口才创建 Cytoscape（消息流内大量缩略图不再一次性全挂）
  requestAnimationFrame(()=>{
    document.querySelectorAll('.sv-thumb[data-vk]:not([data-vk=""])').forEach(th=>{
      _svmThumbEnsureObs().observe(th);
    });
  });
  return `<div class="sv-thumbs">${thumbs}</div>`;
}
function cardSysmlViews(cd) {
  const sv = cd.sysml_views;
  if(!sv || !sv.views) return '';
  const parsed = sv.parsed || {nodes:0, edges:0};
  const entries = Object.entries(sv.views);
  if(!entries.length) return '';
  return `<div class="sv-card">
    <div class="rc-chip b">🧩 SysML 视图预览<span style="margin-left:6px;font-weight:400;color:var(--mut);">按「${esc(sv.intent||'模型')}」意图即时投影 · ${parsed.nodes} 元素 / ${parsed.edges} 关系 · 点击缩略图查看大图</span></div>
    ${svmThumbsHtml(sv)}
  </div>`;
}

/* ── 代码/视图 tab 整合卡：V2 代码与对应视图在同一卡片内 tab 切换（聚焦同步查看） ── */
/* 提取消息内容中的 SysML v2 代码块（与后端 _extract_sysml_code 逻辑对齐，返回拼接代码或 null）
   2026-09-17 修复：两遍策略——先精确匹配带 sysml/kerml 标签的围栏；无标签兜底时逐块校验 V2 语态，
   避免前文 mermaid 等围栏的闭合 ``` 被误判为开启围栏、吞掉真正的 sysml 块（与后端同步修复） */
function extractSysmlCode(text) {
  if(!text) return null;
  const featRe = /\b(?:part|requirement|action|attribute|interface|package|state|constraint|port)\s+(?:def|usage)\b| satisfies /;
  let m, code = [];
  const reLabeled = /```(?:sysml|kerml|SysML|SysMLv2|sysmlv2|kerml2|sysml_v2|sysmlv1)\s*\n([\s\S]*?)```/gi;
  while((m = reLabeled.exec(text))){ if(m[1] && m[1].trim()) code.push(m[1].trim()); }
  if(!code.length && featRe.test(text)){
    const rePlain = /```\s*\n([\s\S]*?)```/g;
    while((m = rePlain.exec(text))){
      if(m[1] && m[1].trim() && featRe.test(m[1])) code.push(m[1].trim());
    }
  }
  return code.length ? code.join('\n\n') : null;
}
/* 消息正文剥离代码块（仅剥离与 extractSysmlCode 捕获一致的 sysml/kerml/无标签块；其他语言代码块保留正文展示） */
function stripFencedCode(text) {
  if(!text) return text;
  return String(text).replace(/```(?:sysml|kerml|SysML|SysMLv2|sysmlv2|kerml2|sysml_v2|sysmlv1)?\s*\n[\s\S]*?```/gi, '');
}
/* 整合卡渲染：tab = 代码 | 视图（默认聚焦代码，视图一键切换查看） */
function cardSysmlTabs(cd, content) {
  const sv = cd.sysml_views;
  if(!sv || !sv.views) return '';
  // ★ 2026-11-18：空壳视图（所有视图 nodes/edges 皆空）不渲染视图卡。
  //   与 sysmlViewsUsable 同判据 —— 与 05-markdown.js 的正文剥离保持一致，
  //   避免「正文剥走了、卡又不画」导致内容消失（msg#7008 现象）。
  if(!sysmlViewsUsable(cd)) return '';
  const entries = Object.entries(sv.views);
  if(!entries.length) return '';
  const parsed = sv.parsed || {nodes:0, edges:0};
  // 视图栏展示**具体名称**（如「驾驶员生命周期状态机」），不再是
  // 「按 view_expansion 意图投影」那种对所有消息都一样的笼统描述。
  const _viewNames = entries.map(([k,v])=>{
    const _type = String((v.view && v.view.name) || k).split('（')[0];
    const _subj = svmViewSubject(v);
    return (_subj && _subj !== _type) ? _subj : _type;
  }).filter(Boolean).slice(0,3).join(' / ') || 'SysML 视图';
  const code = extractSysmlCode(content) || '';
  // ★ 2026-11-16（米爸报「代码块中数字显示 2，不合理，就是一段代码，不存在多个的说法」）：
  //   原实现 `codeCnt = 正文里所有 ``` 围栏数 / 2` —— 把 A 方案两段式输出里的
  //   **json 结论块**和 **sysml 代码块**都算成"代码"，tab 上就显示「代码 2」。
  //   但整合卡里的代码 pane 只有 `extractSysmlCode()` 拼出来的**那一段** SysML 代码，
  //   json 是给人看的结论、不是第二段代码 ⇒ 数字与内容根本对不上。
  //   既然只有一段，**不显示数字**（视图 tab 的数字保留：那确实可能有多个视图）。
  const codePane = code
    ? `<pre class="svm-code"><code>${escMd(code)}</code></pre>`
    : `<div style="color:var(--mut);font-size:13.5px;padding:14px;text-align:center;">未检测到 SysML v2 代码块</div>`;
  return `<div class="sv-card svm-card-wrap">
    <div class="svm-tabs">
      <span class="svm-tab active" data-tab="code" onclick="svmTabSwitch(this)" title="SysML v2 代码">代码</span>
      <span class="svm-tab" data-tab="view" onclick="svmTabSwitch(this)" title="本轮生成的视图">视图<i class="sv-cnt">${entries.length}</i></span>
      <span style="flex:1;display:flex;align-items:center;justify-content:flex-end;font-size:12px;color:var(--mut);padding-right:6px;" title="${escA(_viewNames)}">${esc(_viewNames)} · ${parsed.nodes} 元素 / ${parsed.edges} 关系</span>
      <button class="btn sm ghost" style="padding:1px 8px;font-size:12px;flex:none;" onclick="svmCopyCode(this)" title="复制本消息全部 SysML v2 代码">📋 复制</button>
    </div>
    <div class="svm-pane" data-pane="code">${codePane}</div>
    <div class="svm-pane" data-pane="view" style="display:none;">${svmThumbsHtml(sv)}</div>
    <!-- 2026-10-10（米爸反馈）：「归一校验」入口从卡头 tab 栏移到**卡片下方**。
         原因：卡头是「代码 / 视图」的视图切换区，塞一个会产生**副作用**（调后端生成清单）
         的操作按钮在里面，语义混淆且挤占切换区宽度。下方独立操作条语义清晰。
         onclick 仍传 this，但 openNormReport 的容器查找已改为「就近找 .msg[data-mid]」，
         不再依赖按钮在 .sv-card 内（按钮已移出卡片）。 -->
    <div class="svm-actions">
      <button class="btn sm ghost norm-btn" style="color:var(--grn,#2f855a);border-color:#C0DD97;"
        onclick="openNormReport(this)"
        title="全屏查看本次生成的归一校验报告（术语词典对齐 / 同名消歧 / 未命中建议）"><span class="nr-ico">🧹</span><span class="nr-txt">归一校验</span><span class="nr-badge" style="display:none;"></span></button>
      <span class="nr-hint"></span>
    </div>
  </div>`;
}
/* 2026-09-29（用户反馈）：AI 建模输出代码支持一键复制 —— 正文里的 sysml 代码块会被
   stripFencedCode 剥离进本卡（extractSysmlCode 提取），代码 tab 是唯一展示入口，故复制按钮挂这里。
   剪贴板 API 不可用（http 部署/旧内核）时回退 execCommand，不静默失败。 */
function svmCopyCode(btn){
  const card = btn.closest('.sv-card');
  const codeEl = card && card.querySelector('.svm-pane[data-pane="code"] code');
  const text = codeEl ? (codeEl.textContent||'') : '';
  if(!text.trim()){ toast('未检测到可复制的 SysML 代码'); return; }
  const done = ()=>{ const t = btn.textContent; btn.textContent = '✓ 已复制';
    setTimeout(()=>{ btn.textContent = t; }, 1500); };
  if(navigator.clipboard && navigator.clipboard.writeText){
    navigator.clipboard.writeText(text).then(done).catch(()=>_svmCopyFallback(text, done));
  } else {
    _svmCopyFallback(text, done);
  }
}
function _svmCopyFallback(text, done){
  try{
    const ta = document.createElement('textarea');
    ta.value = text; ta.style.cssText = 'position:fixed;opacity:0;';
    document.body.appendChild(ta); ta.select();
    const ok = document.execCommand('copy');
    document.body.removeChild(ta);
    if(ok) done(); else toast('复制失败，请手动选择代码复制');
  }catch(e){ toast('复制失败，请手动选择代码复制'); }
}
/* tab 切换：仅切换卡片内 .svm-tab / .svm-pane（不影响其他消息） */
function svmTabSwitch(tabEl) {
  const card = tabEl.closest('.sv-card');
  if(!card) return;
  const name = tabEl.dataset.tab;
  card.querySelectorAll('.svm-tab').forEach(t=>t.classList.toggle('active', t===tabEl));
  card.querySelectorAll('.svm-pane').forEach(p=>{ p.style.display = (p.dataset.pane===name) ? '' : 'none'; });
  // 切到视图 tab 时兜底渲染：若缩略图尚未挂载（懒加载观察器未触发或 pane 此前隐藏），按 store 补渲染
  if(name==='view'){
    card.querySelectorAll('.sv-thumb').forEach(th=>{ svmThumbMount(th); });
  }
}
// ★ 2026-10-23：删除「写回建模软件」前端演示（wbModalHtml / wbStart / wbDone /
//   wbSimulateFail）——它对外宣称「POST /api/model/writeback」，但**后端该端点不存在**
//   （全库 grep model/writeback 零命中），整个流程是 setInterval 逐行播放的**动画**，
//   校验结果（"对齐 5 · 消歧 2"、"1 处悬空引用（TWTA → ?）"）全是写死的。
//   性质：对外宣称的能力其实是假的 ⇒ 生产可用性谎言。
//   这 4 个函数此前无任何调用方（死代码），故删除不影响现有功能。
//   ⚠️ 真正的写回链路是 14-sysml.js 的「写回智源」（sysmlPushModal → push-zhiyuan），
//      那是真接口 —— 不要误删。
// ── 🧹 归一校验报告（2026-09-08 P0-1/P0-2 真实后端版）：
//    归一/消歧报告 → 人在回路确认 → 应用回 V2 代码与视图（新版本，不覆盖）→ 闸口② 写入建模软件
// 行匹配状态 → 色块（与后端 sysml_importer.build_normalize_report 输出对齐）
const _NR_STATUS_META = {
  matched_high: { color:'#2f855a', bg:'#f7fbee', bd:'#C0DD97', label:'已对齐', icon:'✅' },
  matched_low:  { color:'#c98a2e', bg:'#fffaf0', bd:'#FAC775', label:'低置信', icon:'⚠️' },
  dup_high:     { color:'#7c3aed', bg:'#f5f3ff', bd:'#DDD6FE', label:'建议合并', icon:'🔀' },
  dup_suspect:  { color:'#d97706', bg:'#fef3c7', bd:'#FCD9A1', label:'批内疑似', icon:'❓' },
  none:         { color:'#1d4ed8', bg:'#eff6ff', bd:'#93C5FD', label:'未命中', icon:'＋' },
  rejected:     { color:'#6b7280', bg:'#f3f4f6', bd:'#d1d5db', label:'校验拒', icon:'⛔' },
};
// 建议类型（AI 给出的人工可覆盖建议）：合并 / 新增 / 采用 / 不入图库 / 忽略
const _NR_SUGGEST = {
  matched_high: { l:'采用',   c:'#2f855a', bg:'#eaf7ec', bd:'#C0DD97' },
  matched_low:  { l:'采用?',  c:'#c98a2e', bg:'#fffaf0', bd:'#FAC775' },
  dup_high:     { l:'合并',   c:'#7c3aed', bg:'#f5f3ff', bd:'#DDD6FE' },
  dup_suspect:  { l:'合并?',  c:'#d97706', bg:'#fef3c7', bd:'#FCD9A1' },
  related:      { l:'相关(非同一实体)', c:'#0891b2', bg:'#ecfeff', bd:'#A5F3FC' },
  none:         { l:'新增',   c:'#1d4ed8', bg:'#eff6ff', bd:'#93C5FD' },
  rejected:     { l:'不入图库', c:'#6b7280', bg:'#f3f4f6', bd:'#d1d5db' },
  generic:      { l:'忽略',   c:'#6b7280', bg:'#f8fafc', bd:'#e2e8f0' },
};
const _NR_BLOCKING = ['matched_low','dup_high','dup_suspect','none','related','rejected'];

// P0 AI summary panel
function renderSummaryPanel(cd) {
  if (!cd) return '';
  var summary = cd.summary;
  var mid = (window._lastRenderedMsgId || cd.__mid || '');
  if (!summary || !summary.headline) {
    if (!mid) return '';
    return '<div class="summary-panel summary-empty" data-mid="' + esc(mid) + '">' +
      '<div style="display:flex;justify-content:space-between;align-items:center;">' +
      '<span style="font-size:12.5px;color:var(--mut);">💡 暂无结论速览</span>' +
      '<button class="btn sm ghost" onclick="generateMessageSummary(' + "'" +escQ(mid)+ "'" + ', this)" title="根据本次输出的子任务/工具调用规则生成结论速览">📝 生成结论</button>' +
      '</div></div>';
  }
  var s = summary;
  var headline = esc(s.headline || '任务已执行');
  var bullets = (s.bullets || []).slice(0, 5);
  var artifacts = (s.artifacts || []);
  var stats = s.stats || {};
  var bulletsHtml = bullets.map(function(b) { return '<li>' + esc(b) + '</li>'; }).join('');
  var artifactsHtml = artifacts.length
    ? artifacts.map(function(a) { return '<span class="tag" style="margin-right:4px;font-size:12px;background:var(--color-primary-bg,#e8f0fe);color:var(--color-primary,#2f6fed);" title="' + esc(a.ref || '') + '">' + esc(a.kind || '产物') + ': ' + esc(a.label || '') + '</span>'; }).join('')
    : '';
  var statsParts = [];
  if (stats.tokens) statsParts.push('🪙 ' + Number(stats.tokens).toLocaleString() + ' tokens');
  if (stats.elapsed_ms) statsParts.push('⏱ ' + (stats.elapsed_ms / 1000).toFixed(1) + 's');
  statsParts.push('🛠 ' + (stats.tool_calls || 0) + ' 工具调用');
  statsParts.push('📊 ' + (stats.subtasks || '0/0') + ' 子任务');
  return '<div class="summary-panel" data-mid="' + esc(mid) + '">' +
    '<div class="summary-head" onclick="toggleSummaryPanel(this)" title="点击折叠/展开">' +
    '<span class="summary-icon">💡</span>' +
    '<span class="summary-headline">' + headline + '</span>' +
    '<span class="summary-stats">' + statsParts.map(esc).join(' · ') + '</span>' +
    '<span class="summary-chev">▼</span>' +
    '</div>' +
    '<div class="summary-body">' +
    (bulletsHtml ? '<ul class="summary-bullets">' + bulletsHtml + '</ul>' : '') +
    (artifactsHtml ? '<div class="summary-artifacts" style="margin-top:6px;">' + artifactsHtml + '</div>' : '') +
    '<div style="display:flex;justify-content:space-between;align-items:center;margin-top:8px;padding-top:6px;border-top:1px dashed var(--line);">' +
    '<span style="font-size:12px;color:var(--mut);">来源：' + esc(s.source || 'rule') + ' · 生成于 ' + esc(s.generated_at || '-') + '</span>' +
    '<span style="font-size:12px;color:var(--color-muted,#888);">▼ 折叠展开下方推理过程</span>' +
    '</div>' +
    '</div></div>';
}

function toggleSummaryPanel(head) {
  var panel = head.closest('.summary-panel');
  if (!panel) return;
  var body = panel.querySelector('.summary-body');
  var chev = panel.querySelector('.summary-chev');
  if (!body) return;
  var collapsed = panel.classList.toggle('summary-collapsed');
  body.style.display = collapsed ? 'none' : '';
  if (chev) chev.textContent = collapsed ? '▶' : '▼';
}

async function generateMessageSummary(msgId, btn) {
  if (!msgId) return;
  if (btn) { btn.disabled = true; btn.textContent = '生成中…'; }
  try {
    var r = await api('/api/messages/' + msgId + '/summary', {method:'POST'});
    if (r.error) { toast('生成失败：' + r.error); return; }
    toast('✅ 结论速览已生成');
    if (typeof loadMessages === 'function') loadMessages();
  } catch (e) {
    toast('生成失败：' + e.message);
  } finally {
    if (btn) { btn.disabled = false; btn.textContent = '📝 生成结论'; }
  }
}
