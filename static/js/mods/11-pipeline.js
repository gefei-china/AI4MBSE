/* 执行流水线：阶段 / 工具 / 子任务 / DAG
 * 由 static/index.html 巨型 inline script 机械切分而来
 * 原行号 5203-5710  ·  全局作用域（非 module），内联 onclick 依赖全局函数名
 */
function resetPipeline(){ procReset(); }
// SSE stage 事件 → 管线阶段（内联渲染进 proc-box，随会话进程展示）
function onStageEvent(ev){
  const st = ev.status, name = ev.name;
  if(name === '意图识别'){
    // ★ 2026-10-17（米爸反馈1）：澄清续跑接管中（盒带 data-clarify-continue）——
    //   **不清时间线**：澄清是原输出流程的一个环节，续跑的「意图识别」及后续
    //   环节要接着往同一条时间线上追加（否则确认环节被抹掉，又裂成两轮）。
    const _ccBox = document.getElementById('stream-ai');
    const _cont = !!(_ccBox && _ccBox.dataset.clarifyContinue === '1');
    if(st === 'run'){
      if(_cont){ procAddStage('意图识别','run','按你的确认继续…'); }
      else { resetPipeline(); procAddStage('意图识别','run','正在识别意图…'); }
    }
    else {
      // ★ 2026-10-27（用户反馈）：「意图识别环节总是匹配到具体的 agent，不能提供更好理解的内容吗，
      //   比如对于用户意图的分析与总结 —— 用户到底想要什么」。
      //   原实现只显示 `→ 智源对接agent（HIL 2）` —— 那是**内部路由目标**，用户读不出"我要的东西对不对"。
      //   现在折叠态显示「理解：<goal>」（后端 brief.goal，建模意图取自 slots.goal，
      //   其余为忠实复述用户原话首句），展开可看「归类 / 判据 / 待确认 / 执行主体」。
      //   后端不下发 brief（老版本 / 配置关闭）⇒ 自动回退到旧的 agent 行，行为不变。
      const _b = ev.brief;
      if(_b && (_b.goal || _b.followup)){
        // goal 为空 + followup=true = 本轮是「回答澄清卡」，没有重新分析目标。
        //   这种情况下**不能**拿澄清壳当"理解"（实测出现过「理解：【澄清补充】用户在待澄清…」），
        //   如实说明这一轮的性质，比编一句理解更可信。
        const _line = _b.goal ? ('理解：' + _b.goal) : '按你的确认继续（本轮不重新分析目标）';
        procAddStage('意图识别','done', _line, '', _intentBriefBody(_b, ev));
      } else {
        // ★ 2026-10-28（用户反馈③「我只是输入一段V2代码让AI校验，他自动读取了智源的工程数据」）：
        //   真因是**会话绑定过主 Agent ⇒ 覆盖了意图路由**（R1 决策），
        //   而此前只在 reasoning 里说明一句（还落进"AI 思考"框看不见）
        //   ⇒ 用户以为系统自己跑去做智源对接了。
        //   现在把「执行主体 + 来源」直接显示在这一行，让"为什么是它"一眼可见。
        const _es = ev.exec_subject || null;
        let _subjLine = '';
        if(_es && _es.name){
          // ★ 2026-10-29：新增 team_route —— 本轮执行主体是**主 Agent 在团队内定向**的结果。
          //   旧实现没有这一档，团队定向被归成 manual（"你手动选择"），与事实相反
          //   （conv 9754：用户选的是主 Agent「智源对接agent」，系统定向给成员 design）。
          //   必须显式列出主 Agent 名，否则用户仍会问"这不是主 Agent，怎么是它在跑"。
          const _srcMap = {manual:'你手动选择', bound:'本会话已绑定', route:'按意图路由', team_route:'主 Agent 定向成员'};
          const _src = _srcMap[_es.source] || '';
          if(_es.source === 'team_route'){
            const _via = _es.main_agent ? `经由「${_es.main_agent}」` : '主 Agent';
            _subjLine = `→ ${_es.name}（${_via}定向，HIL ${ev.hil_level||'-'}）`;
          } else if(_es.source === 'route'){
            _subjLine = `→ ${_es.name}（${_src}，HIL ${ev.hil_level||'-'}）`;
          } else {
            // 非路由来的，必须显式说明"不是识别出来的"
            _subjLine = `→ ${_es.name}（${_src}${_src?'，':' '}非本轮识别结果，HIL ${ev.hil_level||'-'}）`;
          }
        } else {
          _subjLine = ev.intent ? `→ ${ev.agent||ev.intent}（HIL ${ev.hil_level||'-'}）` : '';
        }
        procAddStage('意图识别','done', _subjLine,
                     '', _es && _es.note ? `<div style="font-size:12.5px;color:var(--mut);margin-top:4px;">${esc(_es.note)}</div>` : '');
      }
    }
  } else if(name === '知识库检索'){
    if(st === 'run'){ procAddStage('知识库检索','run', ev.retrieved===false ? '按需检索未触发（纯问答）' : '图谱 / 向量检索中…'); }
    else {
      // 2026-09-01 ArcR-5 来源徽章：图谱 / 图谱+向量 / 向量（悬浮显示路由原因）
      const _srcMap = {graph:['图谱','#185FA5'], mixed:['图谱+向量','#534AB7'], vector:['向量','#BA7517']};
      let det = ev.retrieved===false ? '未引用' : '', detHtml = '';
      if(ev.route && _srcMap[ev.route]){
        const _lab = _srcMap[ev.route][0], _col = _srcMap[ev.route][1];
        // 2026-09-26 修复：徽章本身是 HTML —— 必须走 subHtml。原先进 sub 会被 esc() 转义，
        // 界面上直接把 `<span style=…>` 标签源码显示出来（实测截图反馈）。
        det = '';
        detHtml = `<span style="display:inline-block;padding:1px 8px;border-radius:10px;font-size:12.5px;color:#fff;background:${_col};" title="${escA(ev.route_reason||'')}">${_lab}</span>`;
      }
      procAddStage('知识库检索','done', det, detHtml);
    }
  } else if(name === '生成与校验'){
    if(st === 'run'){ procAddStage('生成与校验','run','正在流式生成…'); }
    else { procAddStage('生成与校验','done',''); }
  } else if(name === '写入会话'){
    if(st === 'run'){ procAddStage('写入会话','run'); }
    else { procAddStage('写入会话','done',''); }
  } else if(name === '任务完成度评估'){
    // ★ 2026-10-17（harness 持续工作）：评估器每轮收尾判定「完成/未完成」，
    //   done 事件的 detail 是四道闸给出的理由（为什么继续/为什么停）——必透传。
    if(st === 'run'){ procAddStage('任务完成度评估','run','评估器判定任务是否完成…'); }
    else { procAddStage('任务完成度评估','done', ev.detail||''); }
  } else if(name === '自主续跑'){
    // 续跑不是新会话盒：时间线继续追加（新轮工具事件自然接到下面），只提示用户「还在干活」
    if(st === 'run'){ procAddStage('自主续跑','run','准备继续…'); }
    else { procAddStage('自主续跑','done', ev.detail||''); }
  } else if(name === '取回模型文件'){
    // ★ 2026-10-17（米爸方案A1）：工具结果里识别出完整 SysML 文档并已自动存入产物——
    //   流内只发 done（无 run 态），detail 形如「xxx.sysml（24.1KB）已自动存入产物」
    if(st === 'done'){ procAddStage('取回模型文件','done', ev.detail||''); }
  } else if(name === '待办验收闸' || name === '验收未通过 · 继续工作'
            || name === '验收闸强制放行'){
    // ★ P0-1/P0-2（2026-10-28）持续自主执行的三个新阶段。
    //   为什么必须显式列出：本函数的 if-else 链**没有兜底分支**（见下方 else），
    //   未知 name 会被**静默丢弃** —— 用户看不到「为什么这轮没结束」。
    //   ⚠️ 这与本仓已记录的「静默丢弃」同族：不是报错，是"什么都没发生"。
    //   三者的语义不同，展示也要不同：
    //     · 待办验收闸        —— P0-1：待办清单对完成判定的结论（可能"全部通过"）
    //     · 验收未通过 · 继续工作 —— P0-2：闸拦住了本轮，AI 继续干活
    //     · 验收闸强制放行    —— P0-2：连续 N 次没通过，放行但**如实说未完成**
    if(name === '待办验收闸'){
      if(st === 'done'){ procAddStage('待办验收闸','done', ev.detail||'按待办清单判定完成度'); }
      else { procAddStage('待办验收闸','run','按待办清单判定完成度…'); }
    } else if(name === '验收未通过 · 继续工作'){
      procAddStage('验收未通过 · 继续工作','done',
                   ev.detail||'还有待办未通过验收，继续执行');
    } else {
      // 强制放行：文案已由后端保证含「未完成」，这里原样透传，不改写
      procAddStage('验收闸强制放行','done', ev.detail||'已达到阻断上限，如实告知未完成');
    }
  } else {
    // ★ 兜底（2026-10-28）：**任何未识别的 stage 名称都要可见**，不许静默丢弃。
    //   加这条的直接原因：本轮新增三个 stage 时发现原链没有 else ⇒
    //   新阶段在界面上完全消失（用户侧表现为"什么都没发生"，最难排查的一类）。
    //   兜底只做最小展示（名称 + detail），不猜测语义；有专门分支的仍走上面。
    if(name){
      procAddStage(String(name), st==='run' ? 'run' : 'done', ev.detail||'');
    }
  }
}

// ── V2.4 会话内执行过程（Trae 式时间线）：按事件到达顺序依次展示，进行中展开、完成自动收起 ──
// ★ 2026-10-16（会话 9362 实测修复）：procReset 与模块级初始化此前**各写一份字面量**，
//   procReset 漏了 subOutput/subOutputRaf ⇒ 第 2 条消息起 _procS.subOutput 为 undefined：
//   done 事件的 _forceFlushSubOutput 里 Object.keys(undefined) 抛
//   "Cannot convert undefined or null to object" → finishStream 永不执行 → 直播 proc 盒
//   卡在「执行中」、错误横条却已渲染（用户看到"失败但卡死"）。子任务 token 写入同样崩。
//   收敛为**单一工厂函数**，两处共用，杜绝再次漂移（同一状态写两份必对不上）。
function _newProcState(){
  return {timeline: [], thinking: '', thinkingRounds: {}, thinkingOrder: [], dag: {nodes:{}, order:[]}, dagDirty: false,
          startTime: null, endTime: null, summaryCollapsed: false, done: false, tokens: '', subChildren: {}, keyMarked: {},
          // ★ 2026-11-27（方案 A）：系统进度提示统一收编到一张「执行说明」卡。
          //   每条同时保留分组键，展开时按来源分组折叠；不再一条 delta 一张卡。
          notices: [],
          // ★ F-1：子任务实时输出缓冲 {task_key: 文本}。
          //   子任务的 token **绝不能**流进正文区（米爸需求3：最终输出正文在流程执行
          //   完成后再输出）—— 后端 subtask token 带 `key`、最终正文 token 不带，
          //   据此分流；此前无条件全进 _tokBuf，子任务产出与最终正文混在一起。
          subOutput: {}, subOutputRaf: 0,
          // ★ 2026-11-20：本轮参与方集合（Agent / 技能 / 工具），供「执行参与方」汇总行。
          //   Set 不能 JSON 序列化，故用普通对象做集合；重置由本工厂统一负责（防漂移）。
          agentsUsed: new Set(), skillsUsed: new Set(), toolsUsed: new Set()};
}
let _procS = _newProcState();
function toggleProc(headEl){
  const blk = headEl.closest('.proc-block');
  if(!blk) return;
  blk.classList.toggle('collapsed');
  // 2026-10-23：记住用户的手动折叠意图 —— procUpsert 不再对 run 态强制展开
  //（否则流式期间用户收起一个吵闹环节，下一条 delta 又把它弹开）。
  const pid = blk.getAttribute('data-pid');
  const it = pid && _procS.timeline.find(x=>x.id===pid);
  if(it){
    it._userCollapsed = blk.classList.contains('collapsed');
    if(!it._userCollapsed) it._userExpanded = true;   // 手动展开过的完成后也不自动收
  }
  // P0-1 展开时补渲染 DAG（收起时容器隐藏不可布局；展开后重建并 fit）
  if(!blk.classList.contains('collapsed')){
    const viz = blk.querySelector('.dag-viz');
    if(viz){
      if(viz.id === 'proc-dag-live' && _procS.dag && _procS.dag.order.length) dagBuild('proc-dag-live', _procS.dag);
      else {
        const raw = viz.getAttribute('data-dag');
        if(raw){ try{ dagBuild(viz.id, JSON.parse(decodeURIComponent(raw))); }catch(e){} }
      }
    }
  }
}
function procReset(){
  _procS = _newProcState();
  _procS.startTime = Date.now();
  const b = document.getElementById('proc-box'); if(b) b.innerHTML='';
}
// 按 id 更新或追加时间线步骤；status 离开 run（完成/失败）时自动收起，进行中保持展开
/** 归属徽章（★ 2026-11-20 用户要求「调用的 agent/skill/tool 要在对应环节标识出来」）。
 *
 * 为什么不能只靠缩进：缩进只能表达"挂在哪"，说不出"是谁"——用户要的是**看得见的名字**。
 * 三级各一个徽章，颜色区分（Agent 紫 / 技能青 / MCP 橙），历史回放同一套。
 */
function _procBadge(kind, name){
  if(!name) return '';
  const t = String(name);
  const c = kind === 'agent' ? 'ba' : (kind === 'skill' ? 'bs' : 'bm');
  const ic = kind === 'agent' ? '🤖' : (kind === 'skill' ? '🧩' : '🔌');
  const lbl = kind === 'agent' ? 'Agent' : (kind === 'skill' ? '技能' : 'MCP');
  return `<span class="proc-badge ${c}" title="${lbl}：${escA(t)}">${ic} ${esc(t)}</span>`;
}
/** 执行参与方汇总行（★ 2026-11-20）。
 *
 * 数据源 = `_procS.agentsUsed/skillsUsed/toolsUsed`（事件到达时累加）+ 时间线反查兜底
 * （历史回放路径不经过 procAddAgent/Tool，只能从 timeline 里扫）。
 * 为什么需要：逐环节徽章解决"这一步是谁做的"，但用户还常问"这一轮到底动了哪些东西"。
 * ⚠️ **纯函数**：只返回 HTML，绝不调 procUpsert —— 否则
 *    `procRender → _syncParticipants → procUpsert → procRender` 会无限递归把页面打死。
 */
function _participantsHtml(){
  const tl = _procS.timeline || [];
  tl.forEach(s=>{
    if(s.agent) _procS.agentsUsed.add(String(s.agent).replace(/^子智能体：/, ''));
    if(s.skill || s.skillGuide) _procS.skillsUsed.add(String(s.skill || s.skillGuide));
  });
  const a = Array.from(_procS.agentsUsed||[]).filter(Boolean);
  const k = Array.from(_procS.skillsUsed||[]).filter(Boolean);
  const t = Array.from(_procS.toolsUsed||[]).filter(Boolean);
  if(!(a.length + k.length + t.length)) return '';
  const list = (arr, kind) => (arr.length
    ? `<div style="display:flex;flex-wrap:wrap;gap:4px;margin-top:4px;">${arr.map(x=>_procBadge(kind, x)).join('')}</div>`
    : '<div style="font-size:12px;color:var(--mut);margin-top:4px;">无</div>');
  return `<div class="proc-block participants" data-pid="participants">
    <div class="proc-head" onclick="toggleProc(this)" title="点击展开/收起详情"><span>🧭</span>
      <span class="proc-title">执行参与方（Agent ${a.length} · 技能 ${k.length} · 工具 ${t.length}）
        <span class="proc-sub">${esc([...a.slice(0,3), ...k.slice(0,2)].join(' · ').slice(0,80))}</span></span>
      <span class="st ok" style="margin-left:auto;">本轮用到</span><span class="chev">▾</span></div>
    <div class="proc-body"><div style="font-size:12.5px;color:var(--mut);line-height:1.6;">
      <div><b>Agent（${a.length}）</b></div>${list(a,'agent')}
      <div style="margin-top:6px;"><b>技能（${k.length}）</b></div>${list(k,'skill')}
      <div style="margin-top:6px;"><b>工具（${t.length}）</b></div>${list(t,'tool')}
    </div></div></div>`;
}
function procUpsert(id, patch){
  let s = _procS.timeline.find(x=>x.id===id);
  if(!s){ s = Object.assign({id, type:'', icon:'•', title:'', sub:'', status:'run', statusText:'执行中…', detail:'', collapsed:false}, patch); _procS.timeline.push(s); }
  else { Object.assign(s, patch); }
  // ★ 2026-10-23（米爸参照 WorkBuddy 输出形态）：环节卡片三件套补齐 ——
  //   ① 完成/失败自动收起（既有）+ **头部摘要**：收起后 head 不能只有一行
  //     泛化的"✓ 完成"——把 detail 首句提炼到 sub（WorkBuddy 式"总结文案"）；
  //   ② **用户手动展开/收起被记住**：此前每次 delta 都强制 run=展开 ⇒ 用户在
  //     流式过程中手动收起一个吵闹的环节，下一条 delta 又把它弹开。
  //     toggleProc 现在记录 _userCollapsed / _userExpanded，这里不再无脑覆盖。
  if(s.status !== 'run'){
    if(!s._userCollapsed && !s._userExpanded) s.collapsed = true;
    if(!s.sub && !s.subHtml && s.detail) s.sub = _procSumText(String(s.detail));
  } else {
    // ★ 2026-11-27（方案 A）：思考节点默认收起 —— 不再让 36vh 内滚块常驻页面顶部。
    //   用户手动展开过（_userExpanded）仍保持展开；其他环节的旧语义逐字不变。
    s.collapsed = s.type === 'thinking' ? !s._userExpanded : !!s._userCollapsed;
  }
  procRender();
}
// V2.6 统一收口条：执行中显示 spinner+动态耗时；完成后「✓ 已完成 · N 环节 · 耗时」；点击展开/收起时间线
function procSummaryToggle(){
  _procS.summaryCollapsed = !_procS.summaryCollapsed;
  procRender();
}
function _procElapsedText(){
  const end = _procS.endTime || Date.now();
  const sec = Math.max(0, (end - (_procS.startTime || end)) / 1000);
  return sec >= 60 ? `${Math.floor(sec/60)}m${Math.round(sec%60)}s` : `${sec.toFixed(1)}s`;
}
/** 取执行过程时间线的 HTML：只取 .proc-block，**剔除 live 收口条**。
 *
 * 2026-09-26 修复（用户反馈「各环节都完成了，却还有一个节点显示执行中」）：
 * 收口（done / 停止）时原实现直接 `pb.innerHTML` 快照，会把 live 的收口条一起收进历史时间线，
 * 而该时刻 `_procS.done` 尚未置位 → 快照里那条是「⟳ 执行中」；历史区**自己又渲染一条**「✓ 已完成」
 * 收口条 ⇒ 同一段消息出现两条收口条，其中一条永远停在执行中（计时器已停、耗时冻结）。
 * 唯一真源：收口条由历史区按 `_sumTxt` 渲染，时间线里只保留各环节块。
 */
function _procBoxBlocksHtml(pb){
  if(!pb) return '';
  return [...pb.querySelectorAll('.proc-block')].map(b=>b.outerHTML).join('');
}
function procRender(){
  const b = document.getElementById('proc-box'); if(!b) return;
  // ── 收口条（V2.6）：时间线有内容才显示 ──
  let h = '';
  if(_procS.timeline.length){
    const runN = _procS.timeline.filter(x=>x.status==='run').length;
    const failN = _procS.timeline.filter(x=>x.status==='failed').length;
    /* ★ P0（2026-11-25）：降级汇总进收口条。
       why 不只靠卡片：卡片会随环节收起，而"这轮到底干净不干净"是用户扫一眼就要的结论。
       口径与后端一致 —— critical 单独计数（红色），其余降级合并（橙色），
       cosmetic 只给数字且不抢眼（它是纯观测失败，见 procAddDegrade 的分级说明）。 */
    const degCards = _procS.timeline.filter(x=>x.type==='degrade');
    const degCrit = degCards.filter(x=>x.degLevel==='critical').length;
    const degSoft = degCards.length - degCrit;
    const degC = Number(_procS.degCosmetic || 0);
    let degTxt = '';
    if(degCrit) degTxt += ` · <span style="color:#c92a2a;font-weight:600;">⚠ ${degCrit} 处结果不可信</span>`;
    if(degSoft) degTxt += ` · <span style="color:#b23c00;">${degSoft} 处降级</span>`;
    if(degC && !degCrit && !degSoft) degTxt += ` · <span style="color:var(--mut);">${degC} 项轻微</span>`;
    const running = !_procS.endTime && runN >= 0 && !_procS.done;   // 流式未结束
    const tokenTxt = _procS.tokens ? ` · ⚡ ${_procS.tokens}` : '';
    if(running){
      h += `<div class="proc-summary" onclick="procSummaryToggle()"><span class="proc-spin"></span>执行中… ${_procS.timeline.length} 个环节 · <span class="proc-sum-elapsed">${_procS.elapsedText||_procElapsedText()}</span>${failN?` · ${failN} 失败`:''}${degTxt}${_procDetailBtn()}<span class="chev">▾</span></div>`;
      ensureElapsedTimer();
    } else {
      h += `<div class="proc-summary ${_procS.summaryCollapsed?'collapsed':''}" onclick="procSummaryToggle()">✓ 已完成 · ${_procS.timeline.length} 环节 · 耗时 ${_procS.elapsedText||_procElapsedText()}${tokenTxt}${failN?` · ${failN} 失败`:''}${degTxt}${_procDetailBtn()}<span class="chev">▾</span></div>`;
    }
  }
  const hideBody = _procS.done && _procS.summaryCollapsed;
  if(!hideBody){
    // 2026-11-20（米爸二次反馈）：移除"执行参与方"集中汇总块——它默认展开、纵向间距大，
    // 且与逐环节的归属徽章重复。谁在干活由每个环节自身的 badge / 意图识别的 via 行回答。
    // _participantsHtml() 保留但不调用（数据流 agentsUsed 等仍可留作他用），避免动结构。
    _procS.timeline.forEach(s=>{
      const run = s.status==='run';
      // 五轮反馈5：stopped（已终止）用黄色警示但不转圈；只有 run 才有 spinner/呼吸
      const statusCls = run ? 'w' : (s.status==='failed' ? 'r' : (s.status==='stopped' ? 'w' : 'ok'));
      const sub = s.sub ? `<span class="proc-sub">${esc(s.sub)}</span>` : '';
      // subHtml：**白名单构造的可信 HTML**（当前仅「知识库检索」来源徽章）——不经过 esc，
      // 注意：普通文本一律走 sub（会被转义），切勿把后端字符串直接塞进这里。
      const subHtml = s.subHtml ? `<span class="proc-sub">${s.subHtml}</span>` : '';
      const elapsed = s.elapsedStart ? `<span class="tool-elapsed" data-start="${s.elapsedStart}">0.0s</span>`
        : ((s.elapsedMs!==undefined && s.elapsedMs!==null && s.elapsedMs>=0) ? `<span class="tool-elapsed done">⏱ ${(s.elapsedMs/1000).toFixed(1)}s</span>` : '');
      // V2.6 动态效果：运行中条目 running 类（呼吸边框）+ 状态徽章前 spinner
      const spin = run ? '<span class="proc-spin"></span>' : '';
      // ── 2026-11-11 三级层级展示（Agent → Skill → 工具/MCP）────────────────
      // 后端已在 skill/tool 事件里回填 `depth`（0=Agent / 1=Skill / 2=工具）与
      // `parent`（归属的上级 id）。此前所有 agent/skill/tool 各自 procUpsert 到**同一层**，
      // 用户看到的是一串平铺条目、看不出"这个工具是谁调的"。
      // 这里做**最小侵入**：不重构 timeline 结构，只按 depth 缩进 + 左侧归属线。
      const dp = s.depth|0;
      const parentId = s.parent ? ` data-parent="${escA(s.parent)}"` : '';
      const lvlCls = dp>0 ? ` proc-lv${Math.min(dp,2)}` : '';
      // ★ P0（2026-11-25）：降级卡按级别加类名，供 CSS 区分 critical（红）/ degraded（橙）
      const degCls = s.degLevel ? ` deg-${s.degLevel}` : '';
      const guide = dp>0 ? `<span class="proc-guide" aria-hidden="true"></span>` : '';
      // ★ 2026-11-20：归属徽章（Agent / 技能 / MCP）直接写在标题旁 —— 缩进只说"挂在哪"，
      //   说不出"是谁"，用户要的是看得见的名字。
      const badges = _procBadge('agent', s.agent)
        + _procBadge('skill', s.skill || s.skillGuide)
        + _procBadge('mcp', s.mcp);
      h += `<div class="proc-block ${s.type}${degCls}${run?' running':''}${s.collapsed?' collapsed':''}${lvlCls}" data-depth="${dp}"${parentId} data-pid="${escA(s.id)}">
        <div class="proc-head" onclick="toggleProc(this)" title="点击${s.collapsed?'展开':'收起'}详情">${guide}<span>${s.icon}</span><span class="proc-title">${esc(s.title)}${sub}${subHtml}</span>${badges}${elapsed}<span class="st ${statusCls}" style="margin-left:auto;">${spin}${esc(s.statusText)}</span><span class="chev">▾</span></div>
        ${s.detail?`<div class="proc-body">${s.detail}</div>`:''}
      </div>`;
    });
  }
  b.innerHTML = h;
  // 2026-11-18 18:00（米爸收敛到「仅思考节点容器化」）：running 卡片正文跟随到底。
  //   现仅 .proc-block.thinking .proc-body 有 36vh 限高内滚；其余环节正文不限高、
  //   clientHeight==scrollHeight，nearBottom 恒真、赋值无副作用（保留统一逻辑即可）。
  //   流式追加时视口停顶部会看到旧内容 ⇒ 已近底部才跟随，用户上滑查看时不强拽。
  b.querySelectorAll('.proc-block.running .proc-body').forEach(body=>{
    const nearBottom = body.scrollHeight - body.scrollTop - body.clientHeight < 48;
    if(nearBottom) body.scrollTop = body.scrollHeight;
  });
  // ★ 2026-11-18：整区限高已撤销（只思考节点容器化）⇒ .proc 自身不再内滚，
  //   这段「外层钉到底」现在是无副作用的兜底（scrollHeight==clientHeight）；保留以兼容
  //   将来若外层再出现可滚容器的情形，无需重新接线。
  try {
    const nearBottomBox = b.scrollHeight - b.scrollTop - b.clientHeight < 48;
    if(nearBottomBox) b.scrollTop = b.scrollHeight;
  } catch(e) {}
  // P0-1：编排 DAG 重建——数据更新（dagDirty）或展开态画布被时间线重绘清除（无 canvas）时重建
  if(!hideBody && _procS.dag && _procS.dag.order.length){
    const dagEl = document.getElementById('proc-dag-live');
    const needRebuild = _procS.dagDirty
      || (dagEl && dagEl.clientHeight > 0 && dagEl.querySelectorAll('canvas').length === 0);
    if(needRebuild){ _procS.dagDirty = false; dagBuild('proc-dag-live', _procS.dag); }
  }
  // 2026-09-29：改为「贴底才跟随」——执行过程时间线每帧长高时，只有视口本来就在
  //   底部附近才钉底；用户上滑查看上文后不再被强行拽回（原为无条件 scrollTop=scrollHeight）。
  stickBottom();
}
// ★ B2-10（2026-10-13）：系统进度提示单独成行，**不拼进思考流**。
//   为什么不用 procAddStage：那几处是「说明当前在做什么」，不是流程阶段（阶段有
//   run/done 生命周期、有固定图标语义）；混进 stage 会让"生成与校验"这类真实阶段
//   的完成判定受影响。独立行 + 顺序追加，最小侵入且不参与阶段状态机。
//   合并同一文案（planner 可能重复发同一句）⇒ 用文案做 key，重复则只更新不新增行。
function procAddSystemNotice(text, meta){
  // ★ 2026-11-27（方案 A）：整段自包含 —— verify_reasoning_kind.py 会**单独抽取本函数**执行，
  //   任何外部辅助函数（如 _noticeGroupOf）在它的沙箱里都不存在，必须内联。
  const t = String(text || '').trim();
  if(!t) return;
  if(!_procS.notices) _procS.notices = [];
  // 同一来源收进同一组：优先文案里的「（自动编排）/（续跑）」前缀，其次 kind/phase。
  const m = t.match(/^\s*（([^）]{1,12})）/);
  const group = m ? ('（' + m[1] + '）')
                  : ((meta && (meta.phase || meta.kind)) ? String(meta.phase || meta.kind) : '其他提示');
  // 同一文案只留一条（planner 会重复发同一句）；位置仍按首次出现时间。
  if(_procS.notices.some(n=>n.text === t)) return;
  _procS.notices.push({text:t, group});
  const _e = s => String(s).replace(/&/g,'&amp;').replace(/</g,'&lt;').replace(/>/g,'&gt;').replace(/"/g,'&quot;');
  const groups = {};
  _procS.notices.forEach(n=>{
    const k = n.group || '其他提示';
    (groups[k] = groups[k] || []).push(n.text);
  });
  const detail = Object.keys(groups).map(k=>{
    const lines = groups[k].map(x=>`<div style="padding:2px 0;font-size:12.5px;color:var(--mut);">· ${_e(x)}</div>`).join('');
    return `<details style="margin:4px 0;"><summary style="cursor:pointer;font-size:12.5px;color:var(--mut);">${_e(k)} · ${groups[k].length} 条</summary>${lines}</details>`;
  }).join('');
  procUpsert('notice_digest', {type:'notice', icon:'📌', title:`执行说明（${_procS.notices.length}）`,
    status:'done', statusText:'已收编', sub:'系统进度提示 · 点击展开明细', detail});
}

/* ★★ P0（2026-11-25）降级/静默兜底可见化 —— 执行过程卡片
 *
 * 为什么必须出现在**执行过程中**，而不是只写日志
 * ------------------------------------------------
 * 架构评估实测全仓 1361 处静默 `except`（69%）。用户反复报的那类现象
 * （"结果怪怪的""图库开着却查不到""为什么这次答得不一样"）大多来自这些兜底：
 * 系统退到了一个**能跑通但结果不同**的路径上，界面却一切正常。
 * 只把降级写进日志 = 只有开发者事后能查，用户当场无从判断"这份结果能不能采信"。
 *
 * 放在哪 / 为什么不弹窗
 * --------------------
 * 与 V2.4 的执行过程时间线同位置（`procUpsert`），因为它的语义就是"这一环怎么了"。
 * 不弹窗：降级是**常态**（可选增强失败很常见），弹窗会把注意力成本变成常数。
 * 卡片默认展开一次即可看见，收口后随其它环节一起收起。
 *
 * 分级在界面上的差异（与后端 core/degrade.py 三级一一对应）
 * --------------------------------------------------------
 *   critical → 红色徽章「结果不可信」，卡不收起（必须让人看到）
 *   degraded → 黄色徽章「功能降级」，正常随流收起
 *   cosmetic → **不建卡**，只在收口条累计一个数字（纯观测失败不配占一行）
 * 半途改了 `_procS` 的字段：`degCritical` / `degCosmetic` 供收口条汇总。
 */
function procAddDegrade(ev){
  const where = String(ev.where || 'unknown').slice(0, 120);
  const raw = String(ev.level || '').toLowerCase();
  const lv = (raw === 'critical' || raw === 'cosmetic') ? raw : 'degraded';
  const cnt = Math.max(1, Number(ev.count || 1));
  const impact = String(ev.impact || '').trim();
  const err = String(ev.error || '').trim();

  // cosmetic：不建卡，只计数（纯观测失败：写 trace/埋点失败等）
  if(lv === 'cosmetic'){
    _procS.degCosmetic = (_procS.degCosmetic || 0) + cnt;
    if(typeof procRender === 'function') procRender();
    return;
  }

  const icon = lv === 'critical' ? '🔴' : '🟠';
  const lvTxt = lv === 'critical' ? '结果不可信' : '功能降级';
  // 标题优先用「人话影响」，没有才退到 where —— 不编造（后端没给就如实显示标识）
  const title = impact || ('兜底生效：' + where);
  // 与后端 Collector 同口径：按 where 合并 ⇒ 同一个降级点重复发生时更新同一张卡
  const id = 'degrade_' + where;
  const body = '<div style="font-size:12.5px;line-height:1.75;">'
    + '<div><b>级别</b>：' + esc(lvTxt) + '（' + esc(lv) + '）</div>'
    + '<div><b>位置</b>：<code style="font-size:12px;">' + esc(where) + '</code></div>'
    + (err ? '<div><b>错误</b>：' + esc(err) + '</div>' : '')
    + (impact ? '<div><b>影响</b>：' + esc(impact) + '</div>' : '')
    + '<div style="color:var(--mut);margin-top:4px;">'
    + '这条来自系统内部的兜底路径（不是你的操作问题）。'
    + (lv === 'critical'
        ? '本轮结果**不可直接采信**，建议按上面的原因处理后重试。'
        : '结果仍可用，但比正常路径缺少了一部分能力。')
    + '</div></div>';

  procUpsert(id, {
    type: 'degrade', icon: icon, title: title,
    degLevel: lv,
    status: lv === 'critical' ? 'failed' : 'stopped',
    statusText: (cnt > 1 ? ('×' + cnt) : '') + lvTxt,
    // 折叠态也看得见「是什么级别 + 发生了几次」，不必展开才知道
    sub: cnt > 1 ? ('发生 ' + cnt + ' 次') : '',
    detail: body,
    // critical 不允许自动收起（procUpsert 在 status!=='run' 时会自动 collapsed=true，
    // 这里用 _userExpanded 顶住 —— 与「用户手动展开被记住」同一机制）
    ...(lv === 'critical' ? {_userExpanded: true} : {}),
  });
  if(lv === 'critical'){
    _procS.degCritical = (_procS.degCritical || 0) + 1;
  }
}
// ★ 2026-10-27：意图理解明细（展开体）。**白名单构造** —— 所有动态文本逐个 esc()，
//   因为 procUpsert 的 detail 是直接 innerHTML 的（与 subHtml 同一纪律）。
//   后端 agent/intent_brief.py 保证字段齐全且已截断，这里只做展示与兜底。
function _intentBriefBody(b, ev){
  if(!b) return '';
  const row = (k, v, cls) => (v === undefined || v === null || v === '')
    ? '' : `<div class="ib-row${cls?' '+cls:''}"><span class="ib-k">${esc(k)}</span><span class="ib-v">${esc(String(v))}</span></div>`;
  const basis = Array.isArray(b.basis) ? b.basis.filter(Boolean).join(' · ') : '';
  const miss = Array.isArray(b.missing) ? b.missing.filter(Boolean) : [];
  const who = [b.agent || ev.agent || '', ev.hil_level ? ('HIL ' + ev.hil_level) : '']
    .filter(Boolean).join(' ｜ ');
  let h = '<div class="ib-brief">';
  h += row('我理解你要的', b.goal || (b.followup ? '（本轮是在回答你的确认，没有重新分析目标）' : ''));
  h += row('归类', b.need);
  h += row('判断依据', basis);
  miss.forEach(m => { h += row('可能要补充', m, 'warn'); });
  h += row('执行主体', who, 'muted');
  // 「理解不对怎么办」必须给出**可操作的下一步**，否则用户只能干看着（本仓 UX 硬规则）
  h += '<div class="ib-tip">如果我理解偏了：直接在输入框补一句更具体的，或在下方澄清卡里改选——不用重开会话。</div>';
  h += '</div>';
  return h;
}

function procAddStage(name, status, detail, detailHtml, body){
  const iconMap = {'意图识别':'🔍','知识库检索':'📚','生成与校验':'✍️','写入会话':'💾',
                   '任务完成度评估':'⚖️','自主续跑':'🔄','取回模型文件':'📄'};
  // ★ 2026-11-18（米爸「知道每个环节做什么、输出什么」）：
  //   done 态把 detail 的**首句**提到折叠态头部（sub 通道）——
  //   此前 detail 只进展开体 ⇒ 折叠后头部只有「✓ 完成」，看不出这一环产出了什么。
  //   ⚠️ 判据：detail 是**后端给的纯文本**（本批只传产出概览），不是 HTML ⇒ 直接 esc。
  //   用 _procSumText 提炼首句（与工具卡 sub 同一口径，两处不各写一套词表）。
  const _doneSum = (status!=='run' && detail && !detailHtml) ? _procSumText(String(detail)) : '';
  procUpsert('stage_'+name, {type:'stage', icon: iconMap[name]||'🔍', title: name,
    status, statusText: status==='run'?'执行中…':'✓ 完成',
    sub: detail||_doneSum||'', subHtml: detailHtml||'',
    // body：展开区的可信 HTML（当前仅「意图识别」的意图理解明细使用）。
    //   与 subHtml 同为白名单构造，**不经过 esc** ⇒ 调用方必须自己转义所有动态文本。
    ...(body !== undefined ? {detail: body} : {})});
  // 生成与校验完成 → 自动收起思考过程（思考没有单独的事件"完成"）
  // ★ 2026-10-27：思考已按轮次拆成多个块（thinking / thinking_rN），这里必须**逐个收口**——
  //   只处理 id==='thinking' 会让第 2 轮之后的思考块永远停在「思考中…」的转圈态。
  // ★ 2026-11-05（conv 990461 实测）：后端 `_gen_stage_name()` 在非产码轮返回
  //   「生成汇总」而不是「生成与校验」（stream.py:38-60）。旧判据只认前者 ⇒
  //   这类轮次的思考块**永远收不了口**，停在「思考中…」。两个终态阶段名都认。
  if((name === '生成与校验' || name === '生成汇总') && status === 'done' && _procS.thinking) {
    const _nodes = _procS.timeline.filter(x=>x.type==='thinking' && x.status==='run');
    const _rounds = (_procS.thinkingOrder || []).length;
    if(_nodes.length) {
      // 2026-09-29（WorkBuddy 式环节总结）：完成时头部切为**首句总结**（浅色），
      //   状态文案带轮数；点击仍可展开完整思考流（轮次分隔保留）。
      _nodes.forEach(s=>{
        const _head = _procSumText(String(s.raw || '').replace(/\s+/g, ' ').trim());
        s.status = 'done';
        s.statusText = '✓ 已深度思考' + (_rounds > 1 ? ` ${_rounds} 轮` : '');
        if(_head) s.sub = _head;
        s.collapsed = true;
      });
      procRender();
    }
  }
}
function procAddThinking(delta, round, key){
  if(!delta) return;
  round = round || 0;
  if(!_procS.thinkingRounds) _procS.thinkingRounds = {};
  if(!_procS.thinkingOrder) _procS.thinkingOrder = [];
  if(!_procS.keyMarked) _procS.keyMarked = {};
  if(!(round in _procS.thinkingRounds)){
    _procS.thinkingRounds[round] = ''; _procS.thinkingOrder.push(round);
    // ★ 2026-11-27（方案 A）：新一轮开始即收口上一轮思考块 —— 时间线上同时只留
    //   当前一轮展开（且默认收起），不再出现多块「思考中…」并排刷屏。
    _procS.timeline.filter(x=>x.type==='thinking' && x.status==='run').forEach(x=>{
      x.status = 'done'; x.statusText = '✓ 已深度思考'; x.collapsed = true;
    });
  }
  // V2.6：子任务内部思考标注归属（每个 key 只标一次，避免逐 delta 重复）
  if(key && !_procS.keyMarked[key]){ _procS.thinkingRounds[round] += '【'+key+'】'; _procS.keyMarked[key] = true; }
  _procS.thinkingRounds[round] += delta;
  _procS.thinking = _procS.thinkingOrder.map(r=>_procS.thinkingRounds[r]).join(' ');
  /* ★ 2026-10-27（用户反馈）：「这里的内容之前提到过分散在具体环节输出，为撒总是在这一个位置输出」。
   *
   * 原实现：**所有轮次的思考全部 join 成一个 `thinking` 块** —— 第 1 轮 ReAct、第 2 轮、
   *   子任务的思考，全堆在时间线的同一个节点里。流式跑久了，那一个块就是"最下面一大坨文本"，
   *   而且看不出哪段思考属于哪个环节（用户原话"不清楚哪些内容是在什么情况下触发输出"）。
   *
   * 现在：**一轮思考 = 一个块**（round 0 是模型未分轮的首段 CoT）。
   *   · 块 id 按轮次稳定（`thinking` / `thinking_r2`…），跨 delta 原地增长、不新建；
   *   · 位置即语义：它出现在**该轮工具调用之前**，用户能顺着时间线看出"想 → 做 → 再想 → 再做"；
   *   · 每块正文默认全量展开；仅 `.proc-block.thinking .proc-body` 限高 36vh 内滚
   *     （2026-11-18：米爸要求只把思考节点容器化，其他环节不收进容器）。
   */
  const _txt = _procS.thinkingRounds[round];
  const _tail = String(_txt || '').replace(/\s+/g, ' ').trim();
  const _liveSum = _tail ? _toolSumm(_tail.slice(-90), 56) : '';
  const _id = round > 0 ? ('thinking_r' + round) : 'thinking';
  const _title = round > 0 ? ('思考 · 第 ' + round + ' 轮') : '思考过程';
  // detail 只放**本块自己的**文本（原来放的是全部轮次的拼接 —— 这正是"总在一个位置"的根源）
  procUpsert(_id, {type:'thinking', icon:'💭', title:_title, status:'run',
    statusText:'思考中… ' + String(_txt || '').length + ' 字', sub: _liveSum ? ('…' + _liveSum) : '', detail: esc(_txt),
    // raw = 本块**未转义**原文，供收口时提炼首句摘要（从 detail 反解 HTML 不可靠：
    //   esc 后是 &lt; 实体，任何标签剥离都会误伤正文）
    raw: _txt});
}
function procAddAgent(ev){
  const name = ev.display_name||ev.name||'-';
  const run = ev.status!=='done';
  try{ _procS.agentsUsed.add(String(name)); }catch(e){}
  // ★ 2026-11-11 三级层级：Agent 是**第 1 层容器**（depth=0），
  //   后续 skill/tool 事件靠后端回填的 `agent` 字段挂到这里（parent=agent_<key>）。
  procUpsert('agent_'+(ev.name||ev.intent||'agent'), {type:'agent', icon:'🤖', title:'子智能体：'+name,
    status: run?'run':'done', statusText: run?'执行中…':'✓ 已完成',
    depth: 0, parent: null, agentKey: ev.name||ev.intent||'agent', agent: name});
}
// V2.5：技能执行环节（SSE type=skill）——命中技能名 + 注入说明，可展开查看
function procAddSkill(ev){
  const names = (ev.names||[]).join('、') || '-';
  // ★ depth=1（第 2 层）挂 Agent 下；多技能时取**首个**名字做 key，
  //   保证「技能 → 其工具」有稳定父子锚点。
  const key = (ev.names&&ev.names[0]) || names;
  (ev.names||[]).forEach(n=>{ if(n) _procS.skillsUsed.add(String(n)); });
  procUpsert('skill_'+key, {type:'skill', icon:'🧩', title:'技能执行：'+names,
    status:'done', statusText:'✓ 已注入',
    depth: 1, parent: ev.agent ? 'agent_'+ev.agent : null, agent: ev.agent||null, skillKey: key,
    skill: key,
    detail: `<div style="font-size:12.5px;color:var(--mut);line-height:1.6;">${esc(ev.note||'技能指令已注入生成阶段')}</div>` +
      `<div style="font-size:12px;color:var(--mut);margin-top:4px;">触发方式：${ev.note&&ev.note.includes('指定')?'手动指定（/ 或 # 选择）':'触发词命中（消息含技能触发词）'}</div>`});
}
// V2.6 历史消息执行过程收口条：点击展开/收起时间线
function histProcToggle(sumEl){
  const wrap = sumEl.closest('.hist-proc');
  if(!wrap) return;
  wrap.classList.toggle('open');
  sumEl.classList.toggle('collapsed');
  // 展开时补渲染惰性 DAG
  if(wrap.classList.contains('open')){
    wrap.querySelectorAll('.dag-viz[data-dag]').forEach(viz=>{
      try{ dagBuild(viz.id, JSON.parse(decodeURIComponent(viz.getAttribute('data-dag')))); }catch(e){}
    });
  }
}
function procAddTool(ev){
  const rawName = ev.name || '';
  // V2.6：编排子任务内部工具（name 带 `t1:` 前缀）→ 归组挂到子任务卡内，不再平铺顶层
  const ci = rawName.indexOf(':');
  if(ci > 0){
    const pk = rawName.slice(0, ci);
    if(_procS.timeline.some(x=>x.id==='subtask_'+pk) || (_procS.dag.order||[]).includes(pk)){
      _procAddSubTool(pk, ev, rawName.slice(ci+1));
      return;
    }
  }
  const run = ev.status==='run';
  // UX规范·硬规则1（2026-10-02）：一动作一节点 —— 后端每笔调用带稳定 call_id（协议 tool_call id），
  // 同一 call_id 的 run/done 原地迁移同一节点；同名并发两笔调用是两个节点，不再互相覆盖结果。
  // 无 call_id 的旧事件/历史路径回退原逻辑（同名键 + 完成后再来另起新条）。
  let upsertId;
  if(ev.call_id){ upsertId = 'tool_'+ev.call_id; }
  else {
    upsertId = 'tool_'+ev.name;
    if(run){
      const cur = _procS.timeline.find(x=>x.id===upsertId);
      if(cur && cur.status!=='run') upsertId = upsertId+'_'+Date.now();
    }
  }
  let detail = '';
  if(ev.arguments) detail += `<div class="proc-tool-param">参数：${esc(typeof ev.arguments==='string'?ev.arguments:JSON.stringify(ev.arguments))}</div>`;
  // UX规范·硬规则2（2026-10-02）：标题=「动词+宾语」完整活动短语（命中映射表不带「调用」前缀）；
  // 结果摘要只出现在 sub 槽位（下方 '· xxx'），与标题互斥、永不拼接成一句。
  const patch = {type:'tool', icon:'🛠', title: _toolActivity(ev.name)};
  try{ _procS.toolsUsed.add(String(ev.name||'')); }catch(e){}
  // ★ 2026-11-11 三级层级（Agent → Skill → 工具/MCP）：
  //   后端已在 tool 事件回填 `agent`（谁调的）/ `skill`（命中哪个技能）/ `depth` / `mcp`。
  //   归属规则：**命中技能 ⇒ depth=2 挂技能下；未命中 ⇒ depth=1 直挂 Agent 下**。
  //   ⚠️ 后端给的是 `ev.skill`（技能名），而 timeline 里技能节点的 key 是
  //   `skill_<首个技能名>` ⇒ 这里拼同样的 key 才能挂对。
  //   `mcp` 字段：实测 `tools.mcp_server_id` 全库为空（41 个工具 0 条挂 MCP），
  //   故当前恒为 null；协议已留位，将来 MCP 接入后标题自动带「MCP:服务器名」，
  //   **前端无需再改**。
  if(ev.agent){
    patch.agent = ev.agent;
    patch.parent = ev.skill ? ('skill_'+ev.skill) : ('agent_'+ev.agent);
    patch.depth = ev.skill ? 2 : 1;
    if(ev.mcp) patch.sub = (patch.sub?patch.sub+' · ':'') + 'MCP:' + ev.mcp;
  }
  // ★ 2026-11-20：技能徽章。`skill`=真归属（该技能白名单覆盖本工具，层级也挂它下面）；
  //   `skill_guide`=本轮命中技能的**指导标识**（不改变层级，只让用户知道"这轮是哪套技能
  //   指令在指导工具选择"）。两者都写进徽章，取值优先级 真归属 > 指导。
  patch.skillGuide = ev.skill || ev.skill_guide || null;
  patch.mcp = ev.mcp || null;
  // 2026-09-25（对齐 Claude Code / Codex）：头部加**一行结果摘要**，折叠状态下也能一眼看出
  // "这个工具干了什么、成没成"；完整参数/结果仍在展开体里（信息密度与细节两者兼顾）。
  if(!run){
    const _res = String(ev.error || ev.result || '').replace(/\s+/g, ' ').trim();
    if(_res) patch.sub = ' · ' + _toolSumm(_res, 60);   // 不加 ✓/✗：头部已有状态徽章，避免重复标记
  }
  if(run){
    // P0-1 工具耗时：run 记起始，头部徽章实时计时。UX规范·硬规则1：键用 call_id（并发同名
    // 调用各记各的起点）；无 call_id 回退工具名（旧行为：同名重试沿用首次起点）。
    if(!_procS.toolStart) _procS.toolStart = {};
    const _tsk = ev.call_id || ev.name;
    if(!_procS.toolStart[_tsk]) _procS.toolStart[_tsk] = Date.now();
    patch.elapsedStart = _procS.toolStart[_tsk];
    ensureElapsedTimer();
  } else {
    const _tsk = ev.call_id || ev.name;
    // 耗时取值：优先后端回报的精确 latency_ms；缺省才用前端 run→done 测量值兜底
    if(ev.latency_ms){ patch.elapsedMs = ev.latency_ms; }
    else if(_procS.toolStart && _procS.toolStart[_tsk]){
      patch.elapsedMs = Date.now() - _procS.toolStart[_tsk];
    }
    if(_procS.toolStart) delete _procS.toolStart[_tsk];
    patch.elapsedStart = null;   // P0-1：完成定格——清实时标记，徽章切 ⏱ 定格态
    const res = ev.error || ev.result || '-';
    const trunc = !!ev.truncated;
    // P0-2 三段式错误面：发生了什么 / 为什么 / 下一步（后端可选 why/next 结构化字段，缺省前端推断）
    if(!ev.ok && ev.error){
      const what = String(ev.error).slice(0,120);
      detail += `<div class="errface">
        <div class="ef-row"><span class="ef-k">发生了什么：</span><span class="ef-v">${esc(what)}</span></div>
        <div class="ef-row"><span class="ef-k">为什么：</span><span class="ef-v">${esc(ev.why || _toolErrWhy(ev.error))}</span></div>
        <div class="ef-row"><span class="ef-k">下一步：</span><span class="ef-v">${esc(ev.next || '可复制错误详情，在输入框反馈让 AI 换一种方式继续执行')}</span></div>
        <div class="ef-act"><span class="pr-act" style="color:var(--blue-d);" onclick="copyToolError(this)">📋 复制错误详情</span></div>
      </div>`;
    }
    // P0-2：结果默认截断展示（max-height），超出部分可展开全文 / 复制（truncated 标记由后端透传）
    // V2.7：失败且已有错误面时跳过结果区（错误信息已在 errface 展示，避免重复占位）
    if(!(ev.ok === false && ev.error)){
      // SRS-GN-CO（2026-09-21）：覆盖性工具结果 → 行业风格富组件（与历史回放 06-cards 同一套 covTryCard）
      // ★ 2026-11-03：多方案对比（平台工具 alternatives_score）→ 对比表。
      //   走**同一套「按工具名渲染」机制** ⇒ 工具名不匹配时返回 null，自动回退通用文本展示。
      //   ⚠️ 三元表达式**必须加括号**（`?:` 优先级高于 `||`，否则 f1 返回 null 会短路掉 f2，
      //      表现为"工具结果卡片静默不渲染"）—— 详见 06-cards.js 同处注释。
      const richHtml = (typeof covTryCard === 'function' ? covTryCard(ev.name, ev.result, ev.arguments) : null)
                     || (typeof altTryCard === 'function' ? altTryCard(ev.name, ev.result, ev.arguments) : null);
      if(richHtml){
        detail += `<div class="proc-tool-result" style="border:none;padding:0;">${richHtml}</div>`;
      } else {
        detail += `<div class="proc-tool-result ${trunc?'trunc':''}">
        <div class="pr-head"><span>结果</span>${trunc?`<span class="pr-act" onclick="toolExpand(this)">展开全文</span>`:''}<span class="pr-act" onclick="copyToolResult(this)">📋 复制</span></div>
        <div class="pr-body">${esc(String(res))}</div></div>`;
      }
    }
  }
  patch.detail = detail;
  patch.status = run?'run':(ev.ok?'done':'failed');
  patch.statusText = run?'调用中…':(ev.ok?'✓ 成功':'✗ 失败');
  procUpsert(upsertId, patch);
  // UX规范 B3（2026-10-03）确认闸门内联化：工具结果含「确认单 #N」→ 时间线内联渲染确认卡
  // （批准/拒绝），复用工作流监控面板同一 decide API——不再强迫用户切面板找入口。
  // 放在工具卡 procUpsert 之后，保证时间线顺序 = 实际时序（工具入队 → 确认卡）。
  if(!run && ev.ok){
    const _cm = String(ev.result||'').match(/确认单\s*#(\d+)/);
    if(_cm) procAddConfirmGate(parseInt(_cm[1], 10), ev);
  }
}

// ── UX规范 D1（2026-10-03）上下文压缩三件套 ──
// 系统流单元（与模型产出区隔）：可展开详情（各档做了什么）+ 用量指示器（压缩前后 vs 预算）
// + 回退入口。回退语义：压缩只发生在 prompt 组装层，历史原文全部在库（档3 占位文案本身
// 就写"追问即可恢复"）→ 「追问恢复」把恢复性提问填入输入框，不伪造"撤销压缩"。
const _TIER_DESC = {1:'检索/历史降密度重裁（scale 0.6）',
                    2:'追加：附件块截断至 1200 tok',
                    3:'追加：更早对话摘要置一行占位（追问可恢复）',
                    4:'全量压缩：仅保 system 本体与当前输入'};
function procAddCompact(ev){
  const tier = ev.tier || 0, before = ev.before || 0, after = ev.after || before, cap = ev.cap || 0;
  const pct = cap ? Math.min(999, Math.round(before / cap * 100)) : 0;
  const afterPct = cap ? Math.min(100, Math.round(after / cap * 100)) : 0;
  const bar = `<div style="margin:6px 0 2px;">
    <div style="display:flex;align-items:center;gap:8px;font-size:12px;color:var(--mut);margin-bottom:3px;">
      <span style="min-width:44px;">压缩前</span>
      <span style="flex:1;height:6px;border-radius:3px;background:var(--line);overflow:hidden;display:inline-block;">
        <i style="display:block;height:100%;width:${Math.min(100, pct)}%;${pct > 100 ? 'background:var(--red);' : 'background:var(--blue-d);'}"></i></span>
      <span style="min-width:110px;text-align:right;${pct > 100 ? 'color:var(--red);font-weight:600;' : ''}">${before} tok · ${pct}% 预算</span></div>
    <div style="display:flex;align-items:center;gap:8px;font-size:12px;color:var(--mut);">
      <span style="min-width:44px;">压缩后</span>
      <span style="flex:1;height:6px;border-radius:3px;background:var(--line);overflow:hidden;display:inline-block;">
        <i style="display:block;height:100%;width:${afterPct}%;background:var(--green,#2F6F4F);"></i></span>
      <span style="min-width:110px;text-align:right;">${after} tok · ${afterPct}% 预算</span></div></div>`;
  let tiers = '';
  for(let i = 1; i <= tier; i++){
    tiers += `<div style="font-size:12.5px;color:var(--mut);line-height:1.8;"><b style="color:var(--fg);">档${i}</b>　${_TIER_DESC[i] || ''}${i === tier ? '　<span style="color:var(--green,#2F6F4F);">← 实际收敛档</span>' : ''}</div>`;
  }
  if(ev.tiers_planned && ev.tiers_planned > tier){
    tiers += `<div style="font-size:12px;color:var(--mut);">（计划档${ev.tiers_planned}，档${tier} 裁完已入预算，提前收敛）</div>`;
  }
  const detail = `<div style="font-size:12.5px;line-height:1.7;">`
    + `<div style="color:var(--mut);margin-bottom:2px;">输入估算 ${before} tok 超出总预算 ${cap} tok，自动分层压缩（system 本体/建模规则任何档不裁）：</div>`
    + bar + tiers
    + `<div style="margin-top:8px;"><span class="pr-act" style="color:var(--blue-d);" onclick="compactRecoveryAsk()">↩ 追问恢复被压缩的内容</span>`
    + `<span style="font-size:12px;color:var(--mut);margin-left:8px;">历史原文全部在库，压缩只影响本次 prompt 组装</span></div></div>`;
  procUpsert('compact', {type:'compact', icon:'🗜', title:'上下文已压缩 · 档' + tier,
    sub: `省 ${ev.trimmed || Math.max(0, before - after)} tok · 压后 ${afterPct}% 预算`,
    status:'done', statusText:'✓ 已压缩', detail});
}
// 回退入口：填入恢复性提问（用户可改写后发送），聚焦输入框——真正恢复靠下一轮
// _load_history 从库里拉全量原文，压缩占位文本本身也写着"追问即可恢复"
function compactRecoveryAsk(){
  const inp = document.getElementById('chat-input');
  const ask = '请把被压缩的更早对话摘要与关键上下文展开恢复，再继续当前任务。';
  if(inp){
    inp.value = inp.value ? inp.value + ' ' + ask : ask;
    try{ inp.focus(); }catch(e){}
  }
  if(window.toast && toast.info) toast.info('已填入恢复性提问，发送后 AI 将从会话库拉回完整上下文');
}

// ── 2026-10-17（米爸反馈1/2）：澄清确认环节（AI 输出流程时间线上的一个阶段）──
// 与 procAddConfirmGate（HIL 写操作闸门）同性质：timeline 上的一个块，run 态
// 常驻展开等用户作答；作答/跳过后由 procMarkClarifyAnswered 落终态。
// ★ 与旧形态的本质区别：澄清卡**不再是独立的 AI 消息气泡**，而是原输出流程
//   内的一个环节 —— 用户回答后流程在原盒内继续往下跑，最终收口条
//   「✓ 已完成 · N 环节」自然包含本环节（米爸："应该在原来的输出流程增加
//   阶段环节来承载这部分信息"）。
// ★ 卡片内容来自 AI 真的需要澄清的内容：阶段 1.4 意图确认 / 1.5 内容探测 /
//   ask_user 工具（执行中主动发起）三源共用本块与同一套续跑机制。
function procAddClarifyGate(ev){
  const qs = ev.questions || [];
  if(!qs.length) return;
  const id = 'clarify_ask_gate';
  if(_procS.timeline.some(x=>x.id === id)) return;   // 同一轮只建一次（续跑可能重发）
  const qHtml = qs.map(q=>{
    const opts = (q.options||[]).map(o=>
      `<span style="display:inline-block;border:1px solid var(--line);border-radius:4px;padding:1px 8px;margin:2px 4px 2px 0;font-size:12px;background:#fff;">${esc(o)}</span>`).join('');
    return `<div style="margin-top:6px;">
      <div style="font-size:12.5px;"><b>${esc(q.question||'')}</b></div>
      <div style="margin-top:3px;">${opts}${q.allow_custom!==false?'<span style="font-size:12px;color:var(--mut);">＋ 其他/自定义</span>':''}</div>
    </div>`;
  }).join('');
  const detail = `<div style="font-size:12.5px;line-height:1.7;">`
    + `<div style="color:var(--mut);">${esc(String(ev.title||'需要你确认以下内容才能继续').replace(/^❓\s*/,''))}</div>`
    + qHtml
    + `<div style="color:var(--mut);margin-top:8px;">请在<b>输入框上方</b>的确认卡中作答（或直接在输入框补充），回答后本流程继续。</div></div>`;
  procUpsert(id, {type:'clarify', icon:'❓', title:'等待用户确认',
                  status:'run', statusText:'⏸ 待确认', detail});
}
// 用户已作答/跳过：确认环节落终态。answerText = 用户答案摘要（显示在环节标题旁）。
function procMarkClarifyAnswered(answerText){
  const id = 'clarify_ask_gate';
  if(!_procS.timeline.some(x=>x.id === id)) return;
  procUpsert(id, {status:'done', statusText:'✓ 已确认',
                  sub: answerText ? (' · ' + String(answerText).slice(0, 40)) : ''});
}

/* ══════════════════════════════════════════════════════════════════════════
 * 通用「待用户处理」层（Ask）—— 澄清卡与写操作确认卡**共用同一套消费流程**
 * ══════════════════════════════════════════════════════════════════════════
 *
 * 【为什么是通用层而不是两套卡】
 *   两者**同构**：都是「中断本轮 → 挂一个待办 → 用户处理 → 回灌模型 → 另起一轮」。
 *   后端原文（agent/pipeline_parts/stream.py:4164）：
 *     「与 `clarify_required` 的关系：**同构但不同源**」
 *   用户口径（2026-11-13）：「确认卡与澄清卡应该用同一个前端，和消费逻辑，
 *     只是信息的来源和环节不同，尽量复用一致的、通用的流程」。
 *
 * 【统一生命周期：七步，每种 kind 都走全，缺一不可】
 *   ① 事件分派  handleAskEvent(kind, ev)
 *   ② dock 登记 setPendingAsk(kind, payload)  → 输入框上方的可处置卡
 *   ③ 流内指引 renderAskNote(kind, ev, host)  → 消息流里的一行指引
 *   ④ 时间线环节 procAddHilConfirm / procAddClarifyGate → 「执行过程」里的一个环节
 *   ⑤ 处置      clarify=作答　/　confirm=批准·拒绝
 *   ⑥ 回灌模型  _continueInSameBox(card, resume_text)
 *   ⑦ 历史还原  消息 card_data + 状态查询（刷新后仍可处置）
 *
 * 【两种 kind 的差异只在三处，其余全部共用】
 *   kind     来源             处置                状态载体
 *   clarify  模型要问的问题    作答(choices/note)  conversations.pending_clarify（单张）
 *   confirm  工具写操作被拦    批准 / 拒绝          hil_confirmations（**多张单**）
 *
 * ★ 代价（真机 conv 990727）：此前 confirm 只实现了 ④⑤ 两步 —— 卡片默认折叠在
 *   「详情」里、刷新后按钮全丢 ⇒ 用户**根本没法确认**，确认单一直挂 pending
 *   （当时全库 19 条 pending，其中 2 条正是 990727 这轮）。
 */
const ASK_KINDS = {
  clarify: {icon:'❓', dockId:'clarify-ask'},
  confirm: {icon:'🔐', dockId:'confirm-ask'}
};
// ② 统一登记：本会话「待用户处理」的待办清单
function setPendingAsk(kind, payload){
  window._pendingAsk = window._pendingAsk || {};
  if(kind === 'confirm'){
    const p = payload || {};
    const cid = parseInt(p.confirmation_id || p.id || 0, 10);
    if(cid){
      const list = window._pendingAsk.confirm || [];
      if(!list.some(x=>parseInt(x.id||0,10) === cid)){
        list.push(Object.assign({}, p, {id: cid}));
      }
      window._pendingAsk.confirm = list;
    }
  }
  updateAskHint(kind);
}
function updateAskHint(kind){
  if(kind === 'confirm') return updateConfirmHint();
  return updateClarifyHint();   // 澄清的老实现原样保留（经 2026-09-29 五轮反馈打磨）
}
// confirm 的 dock 卡：**复用澄清 dock 卡的同一套 DOM 与样式**（.clarify-ask-card.dock）
function updateConfirmHint(){
  const dock = document.getElementById('chat-input-dock');
  if(!dock) return;
  const list = (window._pendingAsk && window._pendingAsk.confirm) || [];
  let card = document.getElementById('confirm-ask');
  if(!list.length){
    if(card) card.remove();
    return;
  }
  if(!card){
    card = document.createElement('div');
    card.id = 'confirm-ask';
    card.className = 'clarify-ask-card dock';   // ★ 同一套前端：样式 / 位置 / 挂载点全同
    dock.insertBefore(card, dock.firstChild);
  }
  card.innerHTML = list.map(c => hilConfirmCardHtml(Object.assign({}, c, {idPrefix:'hildock'}))).join('');
}
// ③ 流内指引：两种 kind 同一句式（clarify 走老实现，文案与行为保持不变）
function renderAskNote(kind, ev, host){
  if(kind === 'clarify') return renderClarifyAsk(ev, host);
  const aiBox = document.getElementById('stream-ai');
  const bodyEl = host || (aiBox ? aiBox.querySelector('.body') : null);
  if(!bodyEl) return;
  if(bodyEl.querySelector('.ask-inline-note')) return;
  const note = document.createElement('div');
  note.className = 'ask-inline-note clarify-inline-note';
  note.innerHTML = '⏸ AI 有 <b>1</b> 个写操作待你确认 —— 请在<b>输入框上方</b>的确认卡中<b>批准</b>或<b>拒绝</b>。';
  bodyEl.appendChild(note);
  stickBottom();
}
// ① 统一事件入口：clarify_ask / hil_confirm 都从这里进（其余步骤由 kind 适配）
function handleAskEvent(kind, ev){
  if(kind === 'clarify'){
    setPendingClarify(ev);
    renderClarifyAsk(ev);
    procAddClarifyGate(ev);
    return;
  }
  if(kind === 'confirm'){
    setPendingAsk('confirm', ev);
    renderAskNote('confirm', ev);
    procAddHilConfirm(ev);              // ④ 时间线环节（老实现：含可点按钮）
    hilAppendMsgCard(ev);               // 消息流里再插一张**可点击**的卡（不依赖折叠的详情）
    return;
  }
}
// ⑦ 历史还原：刷新后把本会话仍 pending 的确认单重新挂回 dock
//   （后端已有接口 GET /api/studio/hil-confirmations?status=pending —— **不新增端点**）
async function loadPendingConfirms(cid){
  try{
    const rows = await api('/api/studio/hil-confirmations?status=pending&limit=100');
    const mine = (rows||[]).filter(r => parseInt(r.conversation_id||0,10) === parseInt(cid||0,10));
    window._pendingAsk = window._pendingAsk || {};
    window._pendingAsk.confirm = mine.map(r=>{
      const pl = r.payload || {};
      return {
        id: r.id, tool: pl.tool || r.action || '', tool_type: r.tool_type || '',
        level: r.level || 'confirm', match_key: pl.match_key || '',
        kind: pl.kind || '',
        // ★ 2026-11-13：历史行没有 `preview` 时用 payload.title 兜底（写产物类确认单
        //   的"影响面"就是**写到哪个产物**）。**不要**把 payload 整包塞进 arguments ——
        //   里面是完整 SysML 源码（可达数十 KB），展开会把卡片撑爆且无信息量。
        preview: r.preview || pl.preview || (pl.title ? ('写入产物：' + pl.title) : ''),
        arguments: pl.arguments || {}, batch_count: r.batch_count || 1,
        batch_merged: !!r.batch_merged, timeout_at: r.timeout_at || ''
      };
    });
    updateConfirmHint();
  }catch(e){}
}
// ── UX规范 B3（2026-10-03）内联确认闸门 ──
// 同一确认单在时间线上只允许一个节点（硬规则1）；确认卡 = 需要用户行动的单元，
// 保持 run 态常驻展开，直至批准/拒绝落终态。
/* ★ 2026-10-28（写前确认 HITL）：确认卡（计划级摘要，不是单条参数 JSON）
 *
 * ## 为什么必须"摘要"而不是"参数 JSON"（有实证，不是审美）
 * Anthropic 生产遥测：**计划级审批拒绝率 39%**，而**逐条权限请求拒绝率仅 3%**（差 13 倍）。
 * 受控实验（n=1,053）：人工拦下危险命令仅 **13.6%**，且会话越长越差（17% → 5%）。
 * ⇒ 逐条参数弹窗**几乎无筛选力**（approval fatigue）。
 * OWASP ASI09 原文：**"A human in the loop is not a control if the UI conceals the exact
 * effect or trains users to approve automatically."** —— 只给 JSON 就是"conceal the exact effect"。
 *
 * ## 所以这张卡必须回答四个问题（都是**系统算出来的事实**，不是模型的自述理由）
 *   ① 做什么（动作 + 目标对象）
 *   ② 影响多大（批次内 N 项 + 受影响对象清单）
 *   ③ 可逆吗（破坏性 vs 可逆写 —— 决定要不要看得更仔细）
 *   ④ 坐标/容器（写到哪儿）
 * 参数 JSON 折叠在「查看原始参数」里（要能查，但不该是默认视图）。
 */
/* ★ 2026-10-28（写前确认 HITL）：按**确认单号**取卡片 DOM 元素。
 *
 * ## 为什么不能用 getElementById('hil_' + cid)
 * `procRender()` 渲染的卡片是 `<div class="proc-block" data-pid="hil_<cid>">` ——
 * 元素**没有 id 属性**，只有 `data-pid`。
 * ⇒ `getElementById('hil_123')` **恒返回 null** ⇒ 依赖它的两处静默失效：
 *   ① `hil_confirm` 事件的「滚到可见」不执行（用户看不到卡已弹出）
 *   ② 批准后的回灌续跑拿到 `null` 卡片
 * 这个缺陷**只在真实浏览器里才暴露**：DOM 状态断言若写成 getElementById 会全红，
 * 而若只断言 `_procS.timeline` 会全绿 —— 两边都不指向真因。
 */
function _hilCardEl(cid){
  const n = parseInt(cid || 0, 10);
  if(!n) return null;
  return document.querySelector('[data-pid="hil_' + n + '"]');
}

function procAddHilConfirm(ev){
  const cid = parseInt(ev.confirmation_id || 0, 10);
  if(!cid) return;
  // 乐观锁基线：记下"用户看到这张卡时的版本坐标"，批准时回传比对（防坐标已过期）
  try{
    window._hilVerMap = window._hilVerMap || {};
    const _a = ev.arguments || {};
    const _v = (a => a && (a.versionId || a.version_id ||
                          (a.version && (a.version.versionId || a.version.id)) ||
                          (a.workspace && (a.workspace.versionId || a.workspace.id))))(_a);
    if(_v) window._hilVerMap[cid] = String(_v);
  }catch(e){}
  const id = 'hil_' + cid;
  if(_procS.timeline.some(x=>x.id === id)) return;   // 同一确认单不重复建卡
  const tool = ev.tool || '';
  const prev = ev.preview || '';
  const kind = ev.kind || '';
  const bn = parseInt(ev.batch_count || 1, 10);
  const merged = !!ev.batch_merged;
  // 可逆性是**独立算出**的判定（kind 来自后端双源分类），不采信模型自述
  const irreversible = (kind === 'destructive');
  const _kindTxt = irreversible
    ? '<strong style="color:var(--red,#C0392B);">不可逆</strong>（删除/覆盖/导入类，出错无法回滚）'
    : '<strong style="color:var(--orange,#B96A00);">可逆写</strong>（创建/修改类，通常可撤销）';
  const _batchTxt = bn > 1
    ? `<div style="margin-top:4px;"><b>本批共 ${bn} 项</b>（同类动作已合并，一次批准覆盖整批）</div>`
    : '';
  const args = ev.arguments ? (typeof ev.arguments === 'string' ? ev.arguments : JSON.stringify(ev.arguments, null, 1)) : '';
  const detail = `<div style="font-size:12.5px;line-height:1.7;">`
    + `<div><b>动作：</b>${esc(_toolActivity(tool) || tool)}</div>`
    + (prev ? `<div><b>影响面：</b>${esc(prev)}</div>` : '')
    + `<div><b>性质：</b>${_kindTxt}</div>`
    + _batchTxt
    + `<div style="color:var(--mut);margin-top:6px;">批准后才会真正执行；<b>在此之前不会产生任何副作用</b>。拒绝则该动作不生效。</div>`
    + (args ? `<details style="margin-top:6px;"><summary style="cursor:pointer;color:var(--mut);font-size:12.5px;">查看原始参数</summary>`
        + `<div style="max-height:120px;overflow:auto;white-space:pre-wrap;background:var(--bg,#f6f7f9);border:1px solid var(--line);border-radius:6px;padding:6px 8px;margin-top:4px;font-size:12px;">${esc(args)}</div></details>` : '')
    + `<div style="margin-top:8px;display:flex;gap:8px;align-items:center;flex-wrap:wrap;">`
      + `<button class="btn sm ${irreversible ? '' : 'grn'}" id="hil-ok-${cid}" onclick="hilInlineDecide(${cid}, true)">✓ 批准并执行</button>`
      + `<button class="btn sm ghost" id="hil-no-${cid}" onclick="hilInlineDecide(${cid}, false)">✕ 拒绝</button>`
    + `<span style="font-size:12px;color:var(--mut);">确认单 #${cid}${ev.timeout_at ? ' · 超时 ' + esc(String(ev.timeout_at).slice(5,16)) : ''}</span></div></div>`;
  procUpsert(id, {type:'confirm', icon: irreversible ? '⛔' : '🔐',
                  title: (irreversible ? '待确认（不可逆）：' : '待确认：') + (prev || _toolActivity(tool) || tool),
                  status:'run', statusText: merged ? `⏸ 待人工确认 · 同批 ${bn} 项` : '⏸ 待人工确认',
                  detail});
  uxTrack('confirm_shown', {cid, kind, batch: bn});
}

function procAddConfirmGate(cid, ev){
  const id = 'hil_' + cid;
  if(_procS.timeline.some(x=>x.id === id)) return;   // 同一确认单不重复建卡
  const name = ev.name || '';
  const args = ev.arguments ? (typeof ev.arguments === 'string' ? ev.arguments : JSON.stringify(ev.arguments)) : '';
  const detail = `<div style="font-size:12.5px;line-height:1.7;">`
    + `<div><b>工具：</b>${esc(name)}</div>`
    + (args ? `<div style="max-height:88px;overflow:auto;white-space:pre-wrap;background:var(--bg,#f6f7f9);border:1px solid var(--line);border-radius:6px;padding:6px 8px;margin-top:4px;font-size:12px;">${esc(args)}</div>` : '')
    + `<div style="color:var(--mut);margin-top:6px;">这是<strong style="color:var(--orange,#B96A00);">写操作 / 高风险动作</strong>：批准后自动执行并回写结果；拒绝则该动作不生效。</div>`
    + `<div style="margin-top:8px;display:flex;gap:8px;align-items:center;flex-wrap:wrap;">`
      + `<button class="btn sm grn" id="hil-ok-${cid}" onclick="hilInlineDecide(${cid}, true)">✓ 批准并执行</button>`
      + `<button class="btn sm ghost" id="hil-no-${cid}" onclick="hilInlineDecide(${cid}, false)">✕ 拒绝</button>`
    + `<span style="font-size:12px;color:var(--mut);">确认单 #${cid} · 也可在 工作流 → 执行监控 处理</span></div></div>`;
  procUpsert(id, {type:'confirm', icon:'🔐', title:'等待确认：' + _toolActivity(name),
                  status:'run', statusText:'⏸ 待人工确认', detail});
  uxTrack('confirm_shown', {cid});   // §11 埋点：确认闸门曝光（转化率分母）
}
/* ── 写操作待确认：往**消息流**插一张可点击的确认卡（2026-11-13 新增）─────
 * 为什么必须插在消息流里（而不是只进执行过程时间线）：
 *   时间线默认折叠在「详情」按钮后面 ⇒ 用户看不到「批准/拒绝」按钮，
 *   只能看到 done 帧那句不可点击的文本 ⇒ 等于"没有提示我确认"（真机 conv 990727 实证）。
 *
 * 为什么插成**独立消息块**（不在流式 aiBox 内）：
 *   done 帧会用 renderMessage 整体替换流式气泡的 outerHTML ⇒ 插在气泡内的卡会被冲掉。
 *
 * 幂等：同一确认单不重复插（实时事件与随后的历史回放可能都来）。
 */
function hilAppendMsgCard(ev){
  const cid = parseInt(ev.confirmation_id || 0, 10);
  if(!cid) return null;
  const area = document.getElementById('chat-area');
  if(!area) return null;
  if(area.querySelector('.hil-card[data-cid="' + cid + '"]')) return null;
  const html = renderMessage({
    role:'assistant', content:'', msg_type:'hil_confirm',
    card_data:{confirm:{
      id: cid, tool: ev.tool || '', tool_type: ev.tool_type || '',
      level: ev.level || 'confirm', match_key: ev.match_key || '',
      kind: ev.kind || '', preview: ev.preview || '',
      arguments: ev.arguments || {}, batch_count: ev.batch_count || 1,
      batch_merged: !!ev.batch_merged, timeout_at: ev.timeout_at || '',
      idPrefix: 'hilmsg'      // ★ 与时间线卡（hil）错开 id，避免重复 id 导致禁用漏掉本卡
    }}
  });
  area.insertAdjacentHTML('beforeend', html);
  try{ area.scrollTop = area.scrollHeight; }catch(e){}
  return cid;
}

// 批准/拒绝：同一 decide API；失败恢复按钮可重试。
// 函数名 hilInlineDecide（区别于聊天内联确认卡场景）：2026-10-03 29-flow.js 已随编排孤页移除，
// 原「与 29-flow 全局 hilDecide 同名冲突」的约束不复存在，保留现名避免无关 churn。
async function hilInlineDecide(cid, approve, itemIndex){
  // ★ 2026-11-13：同一张确认单在页面上可能同时存在**三处**载体（通用 Ask 层）：
  //   时间线卡(hil-*) / 消息流卡(hilmsg-*) / 输入框 dock 卡(hildock-*)，
  //   处置时三处按钮都要禁用 ⇒ 用**属性选择器按单号后缀**一次取全（不写死前缀清单）。
  // ★ 2026-11-27：逐项决策时 id 带 `-<index>` 后缀，选择器需同时兼容两种。
  const _idx = (typeof itemIndex === 'number') ? itemIndex : null;
  const _okBtns = document.querySelectorAll('[id$="-ok-' + cid + '"]');
  const _noBtns = document.querySelectorAll('[id$="-no-' + cid + '"]');
  const _sel = _idx === null ? null
    : document.querySelectorAll('[id$="-ok-' + cid + '-' + _idx + '"], [id$="-no-' + cid + '-' + _idx + '"]');
  const _disable = (els, dis) => { for(let i=0;i<els.length;i++){ els[i].disabled = dis; } };
  // ★ 逐项决策：只锁当前项按钮，其余项仍可点；整批决策才锁全部。
  if(_idx !== null){
    _disable(_sel, true);
  } else {
    _disable(_okBtns, true);
    _disable(_noBtns, true);
  }
  try{
    // ★ 2026-10-23：**不再传 decided_by**。
    //   原代码硬编码 decided_by:'王工'，会把虚构人名写进审计流水（"谁批准的"不可追责）。
    //   后端 P0-6（2026-10-06）已改为**以已认证用户身份为准**（display_name → username），
    //   body 的 decided_by 只在匿名兼容期兜底 ⇒ 前端再传只会污染兜底路径。
    //   前端不该自报身份：谁点的按钮由服务端从会话解析。
    //
    // ★ 2026-10-28（写前确认 HITL）：乐观锁 `expected_version` ——
    //   把"用户看到这张卡时的版本坐标"回传，后端比对确认单 payload 里的坐标；
    //   不一致 ⇒ 409 ⇒ **不执行**（防"确认单挂起期间版本已变、批准后写到错的地方"）。
    const _ev = (window._hilVerMap || {})[cid] || '';
    const _body = {approve: !!approve};
    // ★ 逐项决策：带 decisions 数组走后端 decide_items；无则整批（旧行为）
    if(_idx !== null) _body.decisions = [{item_index: _idx, approve: !!approve}];
    if(_ev) _body.expected_version = _ev;
    const r = await api('/api/studio/hil-confirmations/' + cid + '/decide',
                        {method:'POST', body:JSON.stringify(_body)});
    // 409 版本不一致：不执行，恢复按钮可重试（用户需重新定位）
    if(r && r.status === 'version_mismatch'){
      if(_idx !== null){ _disable(_sel, false); }
      else { _disable(_okBtns, false); _disable(_noBtns, false); }
      procUpsert('hil_' + cid, {status:'failed', statusText:'⚠ 确认单已过期 · 未执行'});
      if(window.toast && toast.error) toast.error(r.error || '确认单已过期，未执行');
      return;
    }
    const _execOk = !!(r && (r.executed ? (r.exec_result && r.exec_result.ok) : true));
    procUpsert('hil_' + cid, approve
      ? {status: _execOk ? 'done' : 'failed',
         statusText: _execOk ? '✓ 已批准 · 已执行' : '✗ 已批准 · 执行失败'}
      : {status:'failed', statusText:'✗ 已拒绝 · 动作不生效'});
    // ★ 2026-11-13（通用 Ask 层第⑥步）：处置完成 → **从待办清单移除**并重渲染 dock。
    //   为什么必须做（与澄清卡对齐）：`setPendingClarify(null)` 会把澄清 dock 收掉，
    //   而确认 dock 此前只把按钮置灰、卡片仍留在输入框上方 ⇒ 用户看不出「这张已经办完了」，
    //   且下次刷新 `loadPendingConfirms` 之前它会一直占位。
    try{
      if(window._pendingAsk && Array.isArray(window._pendingAsk.confirm)){
        window._pendingAsk.confirm = window._pendingAsk.confirm
          .filter(x => parseInt(x.id || 0, 10) !== parseInt(cid, 10));
        updateConfirmHint();
      }
    }catch(e){}
    uxTrack('confirm_decided', {cid, approve: !!approve, exec: _execOk});   // §11 埋点：闸门处置（分子）
    // ★ 2026-11-13：消息流里那张确认卡同步为「已处置」——
    //   否则用户看到按钮还在，会重复点（第二次 decide 会被后端判为已处理）。
    try{
      const _mc = document.querySelector('.hil-card[data-cid="' + cid + '"]');
      if(_mc){
        const _bs = _mc.querySelectorAll('button');
        for(let _i=0;_i<_bs.length;_i++){ _bs[_i].disabled = true; }
        const _tag = document.createElement('div');
        _tag.style.cssText = 'margin-top:8px;font-size:12.5px;font-weight:500;';
        _tag.textContent = approve
          ? (_execOk ? '✓ 已批准并执行' : '✗ 已批准 · 执行失败')
          : '✗ 已拒绝 · 该动作不生效';
        _mc.appendChild(_tag);
      }
    }catch(e){}
    if(window.toast && toast.success){
      if(!approve) toast.success('已拒绝确认单 #' + cid + '，该动作不生效');
      else if(_execOk) toast.success('已批准并执行（确认单 #' + cid + '）');
      else toast.error('已批准但执行失败（确认单 #' + cid + '），详见执行回执');
    }
    // ★ 2026-10-28（D-2 回灌）：把**真实执行结果**送回给模型。
    //   为什么必须做：批准执行发生在**原 ReAct 循环之外**（一次独立 HTTP 请求）⇒
    //   **LLM 永远收不到"工具已执行"的回执** ⇒ 它会重发同一操作、或宣称"尚未执行"
    //   （真机实测 E8：回执 SUCCEEDED、平台回读证实已建成，模型却断言「尚未写入平台」）。
    //   后端 `resume_text` 已含"原请求复述"+"不要重复发起"两条必需内容。
    if(r && r.resume_text && r.conversation_id &&
       parseInt(r.conversation_id, 10) === parseInt(window.currentConvId || 0, 10)){
      const _card = _hilCardEl(cid);
      _continueInSameBox(_card, r.resume_text, null,
                         approve ? '✓ 已批准' : '✗ 已拒绝');
    }
  }catch(e){
    _disable(_okBtns, false);
    _disable(_noBtns, false);
    if(window.toast && toast.error) toast.error('确认操作失败：' + (e && e.message || e));
  }
}
// V2.6：子任务内部工具事件归组（挂到 subtask 卡 children，随子任务卡展开查看）
function _procAddSubTool(pk, ev, displayName){
  if(!_procS.subChildren) _procS.subChildren = {};
  const arr = (_procS.subChildren[pk] = _procS.subChildren[pk] || []);
  const run = ev.status==='run';
  // UX规范·硬规则1（2026-10-02）：子任务内工具同样按 call_id 复用条目（并发同名调用各自成项）；
  // 无 call_id 回退「同名+运行中」匹配。
  let item = ev.call_id ? arr.find(x=>x.call_id===ev.call_id)
                        : arr.find(x=>x.name===ev.name && x.status==='run');
  if(item && !run){
    item.status='done'; item.ok=!!ev.ok;
    item.result=ev.result||''; item.error=ev.error||''; item.truncated=!!ev.truncated;
    item.latencyMs=ev.latency_ms||0; item.elapsedStart=null;
  } else if(!item){
    arr.push({name:ev.name, displayName, call_id:ev.call_id||'', arguments:ev.arguments, status: run?'run':'done',
              ok: !!ev.ok, result: ev.result||'', error: ev.error||'',
              // ★ 2026-11-20：子任务内部工具同样记录归属（谁调的 / 哪个技能指导）
              agent: ev.agent||null, skill: ev.skill||ev.skill_guide||null,
              truncated: !!ev.truncated, latencyMs: ev.latency_ms||0, elapsedStart: run?Date.now():null});
  }
  // 子任务卡执行明细变化 → 重渲染（保留其展开/收起状态）
  const card = _procS.timeline.find(x=>x.id==='subtask_'+pk);
  // ★ E-2：原来这里只传 5 个字段（key/title/agent/status/latency_ms）
  //   ⇒ 重渲染后 **ui_summary/input/output 全部丢失**，卡退化成只有标题。
  //   改为把 timeline 上已有的完整字段透传（card 本身就是 procAddSubtask 存的那个 s）。
  if(card){ card.detail = subtaskCardHtml(card) + _subChildrenHtml(pk); }
  procRender();
}
// V2.6：子任务内部执行明细 HTML（工具参数/结果/状态/耗时）
function _subChildrenHtml(key){
  const arr = (_procS.subChildren||{})[key] || [];
  if(!arr.length) return '';
  let h = '<div style="margin-top:6px;border-top:1px dashed var(--line);padding-top:6px;">'
    + '<div style="font-size:12px;color:var(--mut);margin-bottom:4px;font-weight:600;">内部执行（'+arr.length+'）</div>';
  arr.forEach(it=>{
    const run = it.status==='run';
    const stTxt = run ? '调用中…' : (it.ok ? '✓ 成功' : '✗ 失败');
    const stCls = run ? 'w' : (it.ok ? 'ok' : 'r');
    const spin = run ? '<span class="proc-spin"></span>' : '';
    const res = it.error || it.result || '-';
    const trunc = !!it.truncated;
    // 2026-09-29（细粒度补齐）：子任务内部工具结果此前只有截断展示，**没有展开/复制入口**
    //   （顶层工具卡有，这里漏了）—— 长结果（如 V2 代码校验返回）被截断后无法查看全文。
    //   现对齐顶层：>200 字或 truncated 时给「展开全文」，一律给「复制」。
    const _long = trunc || String(res).length > 200;
    h += '<div style="margin-bottom:6px;">'
      + '<div style="display:flex;align-items:center;gap:6px;font-size:12.5px;font-weight:600;color:var(--blue-d,#3478f6);flex-wrap:wrap;">🛠 '+esc(it.displayName||it.name)
      + ' <span class="st '+stCls+'">'+spin+stTxt+'</span>'
      + _procBadge('agent', it.agent) + _procBadge('skill', it.skill)
      + (it.latencyMs?'<span style="color:var(--mut);font-size:12px;">⏱ '+(it.latencyMs/1000).toFixed(1)+'s</span>':'')
      + '</div>'
      + (it.arguments?'<div class="proc-tool-param">参数：'+esc(typeof it.arguments==='string'?it.arguments:JSON.stringify(it.arguments))+'</div>':'')
      + '<div class="proc-tool-result '+(_long?'trunc':'')+'"><div class="pr-head"><span>结果</span>'
      + (_long?'<span class="pr-act" onclick="toolExpand(this)">展开全文</span>':'')
      + '<span class="pr-act" onclick="copyToolResult(this)">📋 复制</span></div><div class="pr-body">'+esc(String(res))+'</div></div>'
      + '</div>';
  });
  return h + '</div>';
}
// P0-1 工具耗时计时器：运行中工具 500ms 刷新头部徽章 + 汇总条实时耗时，全部完成后自动停止
let _toolElapsedTimer = null;
function ensureElapsedTimer(){
  if(_toolElapsedTimer) return;
  if(!_procS.startTime) _procS.startTime = Date.now();
  _toolElapsedTimer = setInterval(()=>{
    document.querySelectorAll('.tool-elapsed[data-start]').forEach(el=>{
      const st = Number(el.getAttribute('data-start')); if(!st) return;
      el.textContent = ((Date.now()-st)/1000).toFixed(1)+'s';
    });
    // V2.6：汇总条实时耗时（执行中）
    const se = document.querySelector('.proc-summary .proc-sum-elapsed');
    if(se) se.textContent = _procElapsedText();
    if(!_procS.timeline.some(x=>x.status==='run')) stopElapsedTimer();
  }, 500);
}
function stopElapsedTimer(){ if(_toolElapsedTimer){ clearInterval(_toolElapsedTimer); _toolElapsedTimer=null; } }
// P0-2 错误原因推断（无结构化 why 时按错误文本归类，供三段式错误面）
function _toolErrWhy(err){
  const e = String(err||'').toLowerCase();
  if(e.includes('timeout')||e.includes('超时')) return '目标服务或模型响应超时（多为临时性故障）';
  if(e.includes('network')||e.includes('econn')||e.includes('网络')) return '到目标服务的网络连接异常';
  if(e.includes('auth')||e.includes('401')||e.includes('403')||e.includes('权限')) return '访问凭据或权限不足';
  if(e.includes('not found')||e.includes('404')) return '目标资源不存在（ID 或路径可能已变更）';
  return '工具执行返回错误（入参或目标状态可能不满足）';
}
// P0-2 复制错误详情（三段文本）
function copyToolError(btn){
  const ef = btn.closest('.errface'); if(!ef) return;
  const txt = Array.from(ef.querySelectorAll('.ef-row')).map(r=>((r.querySelector('.ef-k')||{}).textContent||'')+' '+((r.querySelector('.ef-v')||{}).textContent||'')).join('\n');
  navigator.clipboard.writeText(txt).then(()=>toast('已复制错误详情')).catch(()=>toast('复制失败'));
}
// P0-2：工具结果展开/收起 + 复制
function toolExpand(btn){
  const pr = btn.closest('.proc-tool-result'); if(!pr) return;
  const open = pr.classList.toggle('open');
  btn.textContent = open ? '收起' : '展开全文';
}
function copyToolResult(btn){
  const pr = btn.closest('.proc-tool-result');
  const body = pr ? (pr.querySelector('.pr-body')?.textContent||'') : '';
  navigator.clipboard.writeText(body).then(()=>toast('已复制工具结果')).catch(()=>toast('复制失败'));
}
// Task 14：multi_intent 事件 → 阶段序列（仅首个保留，避免重复渲染同一次分解）
function procAddMultiIntent(ev){
  if(!ev || !(ev.sequence||[]).length) return;
  if(_procS.timeline.find(x=>x.id==='multi')) return;
  const seq = ev.sequence, raw = ev.raw_subtasks||[];
  const detail = '<div style="display:flex;flex-wrap:wrap;gap:4px;">' +
    seq.map((s,i)=>`<span class="hil l0" style="font-size:12px;background:var(--blue-l);">${i+1}. ${esc(raw[i]||s)}<span style="color:var(--mut);"> → </span>${esc(s)}</span>`).join('') + '</div>';
  _procS.timeline.push({id:'multi', type:'multi', icon:'🧩', title:`多意图分解（${seq.length} 个阶段）`,
    // 2026-09-26：由 `collapsed:true` 改为**默认展开** —— 多意图分解是"识别结果对用户可见"的关键信息，
    // 折叠状态下用户只看得到"多意图分解（3 个阶段）· 3 段"，根本不知道系统把话拆成了哪三步、
    // 各交给哪个 Agent（识别出来却看不见 ≈ 没识别）。代价是每次多占约 3 行高度。
    status:'done', statusText:`${seq.length} 段`, detail, collapsed:false});
  procRender();
}
// Task 14：子任务专长标签（从 Agent 缓存匹配 name/display_name，无缓存则静默无标签）
function capTagsFor(agentId){
  if(!agentId) return '';
  const a = (_agentsCache||[]).find(x=>x.name===agentId || x.display_name===agentId);
  const caps = (a && a.capabilities) || [];
  if(!caps.length) return '';
  return caps.slice(0,3).map(c=>`<span class="hil l0" style="font-size:11.5px;margin-left:4px;">${esc(c)}</span>`).join('');
}
// UX规范·硬规则2（2026-10-02）：工具卡标题=「动词+宾语」完整活动短语。
// 命中映射表 → 直接用短语；前缀族（file_* / zhiyuan_*）→ 按族生成；都未命中 → 回退「调用 工具名」。
// 与头部结果摘要（sub 槽）互斥：标题描述动作，摘要描述结果，二者永不拼接成一句。
function _toolActivity(name){
  const n = String(name||'');
  const MAP = {
    graph_retrieve:'检索知识图谱', conflict_check:'检测模型冲突', impact_analyze:'分析变更影响',
    validate:'校验模型规范性', entity_create:'创建知识实体', sysml_v2_validate:'校验 SysML V2 代码',
    mbse_pull_ingest:'拉取并入库工程数据', report_export:'导出报告文档',
    fetch_tool_result:'取回工具结果全文',
    file_list:'列出目录内容', file_read:'读取文件', file_write:'写入文件',
    file_append:'追加写入文件', file_mkdir:'创建目录', file_delete:'删除文件'
  };
  if(MAP[n]) return MAP[n];
  if(n.indexOf('file_')===0) return '文件操作 '+n.slice(5);
  if(n.indexOf('zhiyuan_')===0) return '同步智源平台 '+n.slice(8);
  return '调用 '+n;
}
// 2026-09-26：卡片摘要行**按句子收口**（原实现 `slice(0,60)` 硬切，实测断在词中间："职责是**产"）。
// 展示优先用后端 `ui_summary`（已剔除"承接上游/职责是"这类内部交接语）；老历史数据无此字段 →
// 回退到原 summary，此处只做「去 markdown + 首句收口」（内部黑话的剔除规则留在后端一处，避免两份词表漂移）。
function _procSumText(t){
  // ★ 2026-11-05（conv 990461 实测）：本函数会被 procUpsert 拿 `s.detail` 当输入，
  //   而 `detail` 是**可信 HTML**（planList / subtaskCardHtml 的返回值）。旧版只剥
  //   markdown 不剥标签 ⇒ 标题后出现 `<div style="display:flex;` 这类裸 HTML 文本；
  //   且截断正则含半角分号，正好停在 CSS 的第一个 `;`。修法：先解码实体再剥标签，
  //   让「HTML → 纯文本摘要」这一步真正成立（esc 显示的是文本，不是标签源码）。
  let s = String(t||'')
    .replace(/&lt;/g,'<').replace(/&gt;/g,'>').replace(/&amp;/g,'&')
    .replace(/<[^>]*>/g,' ')
    .replace(/\s+/g,' ')
    .replace(/\*\*(.+?)\*\*/g,'$1').replace(/`([^`]*)`/g,'$1').replace(/^\s*#{1,6}\s*/gm,'').trim();
  if(!s) return '';
  const m = s.match(/[。！？；!?;]/);
  if(m) s = s.slice(0, m.index + 1);
  if(s.length > 52){
    const cut = Math.max.apply(null, ['，',',','、','；',';','。','！','？','!','?',' '].map(c=>s.lastIndexOf(c, 52)));
    s = cut > 26 ? s.slice(0, cut+1).replace(/[，,、；;]$/,'') + '…' : s.slice(0, 52) + '…';
  }
  return s;
}
// Task 14：子任务卡片（状态徽章 done/failed/partial + 专长标签 + 重试标记 + 协议摘要徽章 + 耗时 + 错误）
function subtaskCardHtml(s){
  const run = s.status==='run';
  const stopped = s.status==='stopped';   // 五轮反馈5：用户终止 → 不再算"执行中"，也不误标失败
  // ★ P4（2026-10-21）：skipped = 提前收敛主动放弃（early_stop cancel 的非必需任务）。
  //   语义上**不是失败**（是"没必要做"而非"没做成"）⇒ 用灰徽章 .st.g，绝不用红。
  const skipSt = s.status==='skipped';
  const ok = s.status==='done' && !s.error;   // 2026-09-29：done 但带 error → 不算干净完成，避免"✓完成 + 红字失败"自相矛盾
  const part = s.status==='partial' || (s.status==='done' && !!s.error);
  const badge = ok ? '<span class="st ok">done</span>'
    : part ? '<span class="st w">partial</span>'
    : run ? '<span class="st w">run</span>'
    : stopped ? '<span class="st w">stopped</span>'
    : skipSt ? '<span class="st g">skipped</span>'
    : '<span class="st r">failed</span>';
  const caps = capTagsFor(s.agent);
  // Task 14：自动重试标记（retry_count>0 标黄显示重试次数）
  const retry = (s.retry_count||0) > 0 ? `<span class="st w" title="自动重试 ${s.retry_count} 次后完成">↻ 重试${s.retry_count}</span>` : '';
  // Task 14：协议摘要徽章（summary_status：full/partial/failed → 交付物完整性）
  const ss = s.summary_status;
  const sumBadge = ss==='full' ? '<span class="st ok" style="font-size:11.5px;">交付 full</span>'
    : ss==='partial' ? '<span class="st w" style="font-size:11.5px;">交付 partial</span>'
    : ss==='failed' ? '<span class="st r" style="font-size:11.5px;">交付 failed</span>' : '';
  // 摘要文本：优先后端**面向用户**的 ui_summary（2026-09-26；剔除内部交接语），回退旧 summary 字段
  const sumRaw = s.ui_summary || ((s.summary && typeof s.summary === 'object') ? (s.summary.summary||'') : (s.summary||''));
  // 2026-09-29（用户三轮反馈）：不再单行省略 + hover 看全文 —— 摘要**直接展示在框内**，
  // 左对齐、限高 96px、框内滚动看完整内容（title 弹层交互废弃）。
  const sum = sumRaw ? `<div style="color:var(--mut);font-size:12px;margin-top:3px;text-align:left;max-height:96px;overflow-y:auto;line-height:1.6;white-space:pre-wrap;word-break:break-word;">${esc(String(sumRaw))}</div>` : '';
  // 2026-09-29（用户三轮反馈"失败后系统在做什么"）：失败态补一行**系统行为说明**，
  // 语义与后端编排器一致（stream.py Task 7：自动重试 1 次 → 仍失败跳过 → 依赖任务受阻 → 已完成部分继续汇总）。
  const failNote = (s.status==='failed' && s.error) ? `<div style="color:var(--mut);font-size:12px;margin-top:2px;line-height:1.5;">系统已自动重试 1 次仍失败 → 本步跳过，依赖它的后续步骤受阻；编排会用已完成的部分继续汇总输出，不会卡住。</div>` : '';
  // P1-2：子任务 token 消耗（后端 subtask 事件 token_count 透传）
  const tk = (s.token_count||0) > 0 ? ` <span style="color:var(--mut);font-size:12px;" title="本子任务 token 消耗">🪙 ${Number(s.token_count).toLocaleString()}</span>` : '';
  // 2026-09-29（用户三轮反馈）：外层阶段卡头部已展示标题，展开详情内**不再重复渲染名称**
  // （此前第一行 <b>title</b> 与外层 head 完全一样，用户指出冗余）。本行只保留状态符号与徽章。

  // ★ F-2/F-3（2026-10-14 米爸重新明确，覆盖 E-2 的设计）：
  //   ① **默认就要显示真实执行摘要和结果** —— 不是只显示一句 ui_summary；
  //   ② 只显示**输出**，输入暂不展示（**工具执行除外**，工具的"参数"在 _subChildrenHtml 里）；
  //   ③ 内容显示卡片要**限高**（内滚看全，不把页面撑爆）；
  //   ④ 展开可查看**详情**（协议摘要里的 artifacts/claims/risks/missing 等结构化交付信息）。
  //
  //   ⚠️ E-2 那版把产出做成"默认折叠、点开再看"，米爸已明确否决：
  //     他要的是"每个环节默认要真实执行摘要和结果"。
  //     「默认折叠」只保留给**详情**（结构化交付清单），不用于摘要与结果本身。
  const _LIM = 'max-height:300px;overflow:auto;';
  // ── 结果块（默认展示，限高内滚）──
  const outRaw = s.output || s.liveOutput || '';
  // ★ 2026-10-22：输出框加 class `proc-out-box` —— 滚动条样式在 chat.css 里定制
  //   （默认 webkit 滚动条在高密度小字区太细，300px 高的框里 12k 字抓不住 ⇒ 用户观感「拖不动」）。
  const outHtml = outRaw ? `
    <div style="margin-top:4px;">
      <div style="font-size:12px;color:var(--mut);font-weight:600;margin-bottom:2px;">📤 执行结果（${String(outRaw).length} 字）</div>
      <div class="proc-out-box" style="padding:5px 7px;background:#f8fafc;border:1px solid var(--line);border-radius:6px;${_LIM}font-size:12px;line-height:1.6;white-space:pre-wrap;word-break:break-word;color:var(--fg);">${esc(String(outRaw))}</div>
    </div>` : '';
  // ── 详情块（默认折叠，点开再看）──
  //   来源：协议摘要 summary（artifacts/claims/risks/missing/evidence/confidence）。
  //   这些是"这一步交付了什么、缺什么、有什么风险"的结构化清单，属于**补充信息**，
  //   默认收起不碍事；米爸要求默认可见的是"摘要 + 结果"，不是这张清单。
  let detailHtml = '';
  const smObj = (s.summary && typeof s.summary === 'object') ? s.summary : null;
  if(smObj){
    const _row = (label, v) => {
      let txt = '';
      if(Array.isArray(v)) txt = v.map(x=>typeof x==='string'?x:JSON.stringify(x)).join('\n');
      else if(v && typeof v === 'object') txt = JSON.stringify(v, null, 1);
      else txt = (v===undefined||v===null||v==='') ? '' : String(v);
      return txt ? `<div style="margin-top:3px;"><b style="font-size:12px;color:var(--mut);">${label}</b><div style="font-size:12px;line-height:1.6;white-space:pre-wrap;word-break:break-word;">${esc(txt)}</div></div>` : '';
    };
    const _inner = _row('交付物 artifacts', smObj.artifacts)
      + _row('结论 claims', smObj.claims)
      + _row('证据 evidence', smObj.evidence)
      + _row('缺失 missing', smObj.missing)
      + _row('风险 risks', smObj.risks)
      + (smObj.confidence!==undefined ? `<div style="margin-top:3px;font-size:12px;color:var(--mut);">置信度：${esc(String(smObj.confidence))}</div>` : '');
    if(_inner.trim()){
      detailHtml = `
    <div class="io-fold" data-k="detail" style="margin-top:4px;">
      <div class="io-head" onclick="ioFoldToggle(this)" style="display:inline-flex;align-items:center;gap:5px;cursor:pointer;user-select:none;font-size:12px;color:var(--blue-d,#3478f6);">
        <span class="chev">▸</span><span>查看详情（交付物 / 结论 / 风险）</span>
      </div>
      <div class="io-body" style="display:none;margin-top:3px;padding:5px 7px;background:#f8fafc;border:1px solid var(--line);border-radius:6px;${_LIM}">${_inner}</div>
    </div>`;
    }
  }
  // ★ 2026-10-22（米爸反馈「阶段卡上方空白太多 / 输出内容看不完又拖不动滚动条」）——
  //   根因（真实浏览器量取，勿凭印象改）：
  //   ① `.proc-line` 在 app.css:402 / chat.css:196 是 **display:flex;align-items:center**
  //      的**横向行容器**（原本给「质量评审：62/100」这类**单行**摘要用的）。
  //      本函数返回的是**纵向多块**结构（状态行 / 摘要 / 执行结果 / 详情），
  //      塞进行容器 ⇒ 三个子块**横向并排**（实测 left=477/667/1083），
  //      执行结果块被挤到 **228px 宽**、详情块被挤到右侧 ⇒ 「上方空白」正是
  //      align-items:center 把矮块（摘要 34px）与高块（结果 432px）**垂直居中**留下的。
  //      ⇒ 这里**不能复用 .proc-line 的 flex 语义**，必须显式改回块级纵向流。
  //   ② 模板字符串里的换行 + 缩进（"\n    "）在 `white-space:pre-wrap`（.proc-body 继承）
  //      下会渲染成**可见空行** ⇒ 每个子块上方多出一段空白。
  //      ⇒ 显式 `white-space:normal` 复位（与 .rc / .art-card / 引用卡同款处置）。
  //   ③ 执行结果框 `max-height:300px;overflow:auto` 自身**能滚**（实测 scrollTop 可写），
  //      但它被塞进 228px 宽的格子里 ⇒ 滚动条细到抓不住，用户观感是「拖不动」。
  //      ⇒ 宽度恢复正常后即可正常拖动。
  return `<div class="proc-subtask" style="border:1px solid var(--line);border-radius:8px;padding:5px 8px;margin:3px 0;background:#fff;display:block;white-space:normal;align-items:stretch;">
    <div style="display:flex;align-items:center;gap:6px;flex-wrap:wrap;">${ok?'✓':part?'◐':run?'⟳':stopped?'⏹':skipSt?'⊘':'✗'}${badge}${s.agent?` <span class="tag" style="font-size:12px;">${esc(s.agent)}</span>`:''}${caps}${retry}${sumBadge}${s.latency_ms?` <span style="color:var(--mut);font-size:12px;">⏱ ${(s.latency_ms/1000).toFixed(1)}s</span>`:''}${tk}${run?' <span class="st w">执行中…</span>':''}${stopped?' <span class="st w">已终止</span>':''}${skipSt?' <span class="st g">主动放弃</span>':''}</div>
    ${sum}${outHtml}${detailHtml}${s.error?`<div style="color:var(--red);font-size:12px;margin-top:2px;">${esc(s.error)}</div>`:''}${failNote}</div>`;
}
// ★ F-2：子任务「详情」的展开-收起（摘要与结果是**默认展示**的，不在这里折叠）。
//   ⚠️ 与 B5-8 删除的 bodyFoldToggle **不是同一个东西**：那个折的是"最终输出正文"，
//      因米爸要求"不许收起"而撤销；这里折的是执行环节里的**结构化详情清单**，
//      米爸原话"展开可以查看详情"——即默认收起、点开再看。
function ioFoldToggle(el){
  const box = el && el.closest('.io-fold');
  if(!box) return;
  const on = box.classList.toggle('open');
  const body = box.querySelector('.io-body');
  const ch = el.querySelector('.chev');
  if(body) body.style.display = on ? 'block' : 'none';
  if(ch) ch.textContent = on ? '▾' : '▸';
}
// ── 五轮反馈5：终止/中断后，所有 run 态环节统一翻转为「⏹ 已终止」──
//  此前 finalizeStopped 只把块折叠，"执行中…/思考中…/执行中 1/1" 徽章原样进历史，
//  用户终止后界面仍显示一堆在跑的任务（截图实证）。现在：
//    ① timeline 各 run 块 → stopped（thinking 特判"思考已中断"），冻结实时计时；
//    ② 子任务卡重建内层 detail（原 detail HTML 里的"执行中…"徽章不会自己变）；
//    ③ 计划清单块整体重算（执行中 N/M → 已终止，未完成数可见）。
function procMarkStopped(){
  try{
    let flipped = 0;
    (_procS.timeline||[]).forEach(x=>{
      if(x.status !== 'run') return;
      x.status = 'stopped';
      // ★ 2026-11-05：思考块按轮次拆成 thinking / thinking_rN，只认 id==='thinking'
      //   会让第 2 轮之后的块显示「⏹ 已终止」而不是「⏹ 思考已中断」（与 335 行同型）。
      x.statusText = (x.type === 'thinking') ? '⏹ 思考已中断' : '⏹ 已终止';
      x.elapsedStart = null;
      x.collapsed = true;
      if(x.type === 'subtask' && x.key !== undefined){
        // ★ E-2：同样透传完整字段（原来只传 5 个，终止后 ui_summary/input/output 全丢）。
        //   status 改 'stopped' 是这里的**唯一**语义变化，其余字段原样带出。
        x.detail = subtaskCardHtml(Object.assign({}, x, {status:'stopped', error:''})) + _subChildrenHtml(x.key);
      }
      flipped++;
    });
    // 计划清单/子任务 DAG 节点同步翻转
    if(_procS.dag && _procS.dag.order && _procS.dag.order.length){
      let runN = 0;
      _procS.dag.order.forEach(k=>{
        const n = _procS.dag.nodes[k];
        if(n && n.status === 'run'){ n.status = 'stopped'; runN++; }
      });
      if(_procS.dag.order.length){
        const all = _procS.dag.order.map(k=>_procS.dag.nodes[k]);
        const doneN = all.filter(n=>n && n.status==='done').length;
        const stopN = all.filter(n=>n && n.status==='stopped').length;
        const failN = all.filter(n=>n && n.status==='failed').length;
        const skipN = all.filter(n=>n && n.status==='skipped').length;   // P4：主动放弃
        const planList = '<div style="display:flex;flex-direction:column;gap:5px;padding:2px 0;">' +
          _procS.dag.order.map((k,i)=>{
            const n = _procS.dag.nodes[k]||{};
            const isStop = n.status==='stopped';
            const skipSt = n.status==='skipped';   // P4：提前收敛主动放弃（灰，非失败）
            const stTxt = isStop ? '已终止' : (n.status==='failed' ? '失败' : (n.status==='partial' ? '部分完成' : (skipSt ? '主动放弃' : '完成')));
            const stCls = isStop ? 'w' : (n.status==='failed' ? 'r' : (skipSt ? 'g' : 'ok'));
            const dep = (n.deps&&n.deps.length) ? '<span style="color:var(--mut);font-size:12px;">依赖: '+esc(n.deps.join('、'))+'</span>' : '';
            const lat = n.latency_ms ? '<span style="color:var(--mut);font-size:12px;">⏱ '+(n.latency_ms/1000).toFixed(1)+'s</span>' : '';
            return '<div style="display:flex;align-items:center;gap:6px;font-size:12.5px;flex-wrap:wrap;">'
              + '<span style="color:var(--mut);font-size:12px;min-width:16px;">'+(i+1)+'.</span>'
              + '<span class="st '+stCls+'" style="min-width:56px;text-align:center;">'+stTxt+'</span>'
              + '<b style="min-width:0;overflow:hidden;text-overflow:ellipsis;white-space:nowrap;">'+esc(n.title||k)+'</b>'
              + (n.agent?'<span style="color:var(--mut);font-size:12px;">'+esc(n.agent)+'</span>':'')
              + lat + dep + '</div>';
          }).join('') + '</div>';
        procUpsert('plan', {type:'plan', icon:'📋', title:`计划清单（${all.length} 任务）`, status:'stopped',
          statusText:`⏹ 已终止${stopN?` · ${stopN} 项未完成`:''}${doneN?` · ${doneN} 完成`:''}${skipN?` · ${skipN} 主动放弃`:''}${failN?` · ${failN} 失败`:''}`,
          detail: planList, collapsed: true});
      }
      flipped++;
    }
  }catch(e){ /* 翻转失败不阻断收口 */
    // ★ 2026-10-16（会话 9362 实测）：收口三件套原在 try 内，翻转链任一步抛异常都会使
    //   done/endTime/stopElapsedTimer/procRender 不执行 ⇒ 汇总条永远停在「执行中…N 个环节」
    //   （用户看到"调用失败、顶部还在转、点不了新的"）。改为各自独立 try 无条件执行，
    //   任何单项失败都不能阻止其余项；procRender 也从 if(flipped) 改无条件——零翻转同样要收口。
  }
  try{ _procS.done = true; }catch(e){}
  try{ _procS.endTime = _procS.endTime || Date.now(); }catch(e){}
  try{ stopElapsedTimer(); }catch(e){}
  try{ procRender(); }catch(e){}
}
// ★ 2026-11-05（conv 990461 实测）：SSE `done` → finishStream 只置 `_procS.done`
//   并撤走终止按钮（showStopBtn(false) / _streaming=false），**不收敛 timeline 里
//   残留的 run 态环节** ⇒ 顶部「✓ 已完成」与「思考中…」转圈同屏，且没有任何入口
//   能把状态翻成终态；残影还被 `_procBoxBlocksHtml` 快照进 process_html 永久固化。
//   与 procMarkStopped 的区别：这是**正常结束**，不冒充「用户终止」，也不冒充「完成」：
//     · thinking → 已深度思考（思考确实发生过）
//     · 其它 run 态 → 中性「◦ 已结束」（流已关闭，但无成功证据，不谎报 done）
//     · DAG run 节点 → partial（未确认），subtask 卡重建以去掉内部「执行中」徽章
function procFinalizePending(){
  try{
    let flipped = 0;
    (_procS.timeline||[]).forEach(x=>{
      if(x.status !== 'run') return;
      if(x.type === 'thinking'){
        const _rounds = (_procS.thinkingOrder || []).length;
        x.status = 'done';
        x.statusText = '✓ 已深度思考' + (_rounds > 1 ? ` ${_rounds} 轮` : '');
        const _head = _procSumText(String(x.raw || '').replace(/\s+/g,' ').trim());
        if(_head) x.sub = _head;
      } else {
        x.status = 'stopped';
        x.statusText = '◦ 已结束';
      }
      x.elapsedStart = null;
      x.collapsed = true;
      if(x.type === 'subtask' && x.key !== undefined){
        x.detail = subtaskCardHtml(Object.assign({}, x, {status:'partial', error:''})) + _subChildrenHtml(x.key);
      }
      flipped++;
    });
    if(_procS.dag && _procS.dag.order){
      _procS.dag.order.forEach(k=>{
        const n = _procS.dag.nodes[k];
        if(n && n.status === 'run') n.status = 'partial';
      });
    }
    if(flipped) procRender();
    return flipped;
  }catch(e){ return 0; }
}
// P0-1：编排 DAG 轨迹图（Cytoscape + dagre，节点=子任务，边=deps 依赖，按状态着色）
function dagBuild(containerId, data){
  if(!window.cytoscape || !data || !containerId) return;
  const el = document.getElementById(containerId);
  if(!el || el.clientWidth === 0 || el.clientHeight === 0) return;   // 容器隐藏（折叠态）跳过，展开时由 toggleProc 补渲染
  if(_cyInstances[containerId]){ try{ _cyInstances[containerId].destroy(); }catch(e){} delete _cyInstances[containerId]; }
  // v6.4 P0：elements 构造 + cytoscape init 整体推到 idle（dagre 1555ms+init 212ms 拆两帧执行）
  window.__cyIdleMount(el, ()=>{
    const nodes = [], edges = [];
    (data.order || Object.keys(data.nodes||{})).forEach(k=>{
      const n = (data.nodes||{})[k]; if(!n) return;
      // ★ P4：skipped（提前收敛主动放弃）= 灰色虚线框——与 d-warn（partial，真出了岔）
      //   视觉上区分开：一个是"没必要做"，一个是"没做完"。
      nodes.push({data:{id:k, label:(n.title||k).slice(0,18)}, classes:(n.status==='done'?'d-ok':n.status==='failed'?'d-err':n.status==='partial'?'d-warn':(n.status==='skipped'?'d-skip':'d-run'))});
      (n.deps||[]).forEach(d=>{ if((data.nodes||{})[d]) edges.push({data:{id:'e_'+d+'_'+k, source:d, target:k}}); });
    });
    if(!nodes.length) return null;
    const cy = cytoscape({
      container: el,
      elements: {nodes, edges},
      style: [
        {selector:'node', style:{'content':'data(label)','background-color':'#E6F1FB','border-color':'#185FA5','border-width':1.5,'color':'#1F2D3D','font-size':10.5,'text-valign':'center','text-halign':'center','text-wrap':'wrap','text-max-width':100,'width':116,'height':40,'shape':'round-rectangle'}},
        {selector:'.d-run', style:{'background-color':'#E8F1FF','border-color':'#3478f6','border-width':2.2}},
        {selector:'.d-ok', style:{'background-color':'#EAF3DE','border-color':'#3B6D11'}},
        {selector:'.d-err', style:{'background-color':'#FDF0F0','border-color':'#A32D2D'}},
        {selector:'.d-warn', style:{'background-color':'#FFF7E0','border-color':'#BA7517'}},
        {selector:'.d-skip', style:{'background-color':'#EEF1F6','border-color':'#9aa7b5','border-width':1.5,'line-style':'dashed','color':'#5a6b7d'}},
        {selector:'edge', style:{'curve-style':'bezier','width':1.4,'line-color':'#9aa7b5','target-arrow-shape':'triangle','target-arrow-color':'#9aa7b5'}}
      ]
    });
    _cyInstances[containerId] = cy;
    // v6.3 P0 性能：layout.run + cy.fit 推迟到第二次 idle（dagre 是 CPU 重活，避免同帧 longtask 累计）
    window.__cyIdleRun(()=>{
      try{ cy.layout({name:'dagre', animate:false, rankDir:'TB', nodeSep:16, rankSep:34, padding:6}).run(); }
      catch(e){ try{ cy.layout({name:'grid', animate:false}).run(); }catch(e2){} }
      try{ cy.fit(undefined, 24); }catch(e){}
    });
    return cy;
  }, null);
}
// P0-2：编排子任务轨迹（subtask 事件 → DAG 数据 + 状态/耗时/错误实时刷新）
function procAddSubtask(ev){
  const key = ev.key||'t';
  const cur = _procS.timeline.find(x=>x.id==='subtask_'+key) || {};
  // ★ E-2：补 `ui_summary` / `input` / `output` 三个字段。
  //   原实现只取 11 个字段，**漏了 ui_summary** ⇒ 实时播放时子任务卡连短摘要都没有；
  //   E-2 又加了 input/output（后端 subtask 事件已一并透出），此处不接就等于实时路上永远看不到。
  //   ⚠️ 用 `ev.x!==undefined ? ev.x : cur.x` 而不是 `ev.x||cur.x` ——
  //      后者会把合法的空串/0 也判成"没带"，从而回退到旧值（本轮实测踩过）。
  const _pick = (k) => (ev[k]!==undefined ? ev[k] : cur[k]);
  const s = {key, title: ev.title||cur.title||key, agent: ev.agent||cur.agent||'',
    deps: ev.deps||cur.deps||[], status: ev.status, latency_ms: ev.latency_ms||cur.latency_ms||0,
    error: ev.error||cur.error||'', summary: ev.summary||cur.summary||'',
    ui_summary: _pick('ui_summary'),
    input: _pick('input'), output: _pick('output'),
    summary_status: ev.summary_status||cur.summary_status||'', retry_count: ev.retry_count||cur.retry_count||0,
    token_count: ev.token_count||cur.token_count||0,
    // ★ 2026-11-20：子任务用过的技能（后端 subtask 事件带 skills）⇒ 环节上标技能徽章
    skills: ev.skills || cur.skills || []};
  // 计划清单数据维护（V2.7 文本清单替代 DAG 画布；deps 驱动顺序展示）
  _procS.dag.nodes[key] = {title: s.title, status: s.status, deps: s.deps, latency_ms: s.latency_ms, agent: s.agent};
  if(!_procS.dag.order.includes(key)) _procS.dag.order.push(key);
  _procS.dagDirty = true;
  const all = _procS.dag.order.map(k=>_procS.dag.nodes[k]);
  const runN = all.filter(n=>n.status==='run').length;
  const doneN = all.filter(n=>n.status==='done').length;
  const failN = all.filter(n=>n.status==='failed').length;
  // ★ P4：主动放弃的任务单独计数——混进"完成"会谎报交付，混进"失败"会误报出错
  const skipN = all.filter(n=>n.status==='skipped').length;
  // V2.7 文本计划清单：每行 状态 + 任务标题 + Agent + 耗时 + 依赖
  const planList = '<div style="display:flex;flex-direction:column;gap:5px;padding:2px 0;">' +
    _procS.dag.order.map((k,i)=>{
      const n = _procS.dag.nodes[k]||{};
      const run = n.status==='run';
      const skipSt = n.status==='skipped';   // P4：提前收敛主动放弃（灰，非失败）
      const stTxt = run ? '执行中' : (n.status==='failed' ? '失败' : (n.status==='partial' ? '部分完成' : (skipSt ? '主动放弃' : '完成')));
      const stCls = run ? 'w' : (n.status==='failed' ? 'r' : (skipSt ? 'g' : 'ok'));
      const spin = run ? '<span class="proc-spin"></span>' : '';
      const dep = (n.deps&&n.deps.length) ? '<span style="color:var(--mut);font-size:12px;">依赖: '+esc(n.deps.join('、'))+'</span>' : '';
      const lat = n.latency_ms ? '<span style="color:var(--mut);font-size:12px;">⏱ '+(n.latency_ms/1000).toFixed(1)+'s</span>' : '';
      return '<div style="display:flex;align-items:center;gap:6px;font-size:12.5px;flex-wrap:wrap;">'
        + '<span style="color:var(--mut);font-size:12px;min-width:16px;">'+(i+1)+'.</span>'
        + '<span class="st '+stCls+'" style="min-width:56px;text-align:center;">'+spin+stTxt+'</span>'
        + '<b style="min-width:0;overflow:hidden;text-overflow:ellipsis;white-space:nowrap;">'+esc(n.title||k)+'</b>'
        + (n.agent?'<span style="color:var(--mut);font-size:12px;">'+esc(n.agent)+'</span>':'')
        + lat + dep + '</div>';
    }).join('') + '</div>';
  procUpsert('plan', {type:'plan', icon:'📋', title:`计划清单（${all.length} 任务）`, status: runN?'run':'done',
    statusText: runN?`执行中 ${runN}/${all.length}`:`${doneN} 完成${skipN?` / ${skipN} 主动放弃`:''}${failN?` / ${failN} 失败`:''}`, detail: planList});
  const run = s.status==='run';
  // 2026-09-29：done 但带 error → "◐ 完成（有异常）"，不再标"✓ 完成"（与卡内红字失败自相矛盾）
  const statusText = run ? '执行中…'
    : (s.status==='failed' ? '✗ 失败'
    : (s.status==='skipped' ? '⊘ 主动放弃'      // P4：目标已达成提前收敛，不是失败
    : (s.status==='partial' ? '◐ 部分完成'
    : (s.status==='done' && s.error ? '◐ 完成（有异常）' : '✓ 完成'))));
  // V2.6：子任务卡 = 汇总信息 + 内部执行明细（工具参数/结果，嵌套层级查看）
  // 2026-09-26（用户反馈"占用太多区域"）：**默认折叠成一行**，点开才看明细。
  //  摘要句同时上提到 head 的 `sub` 位（`.proc-title` 已具备单行省略）→ 折叠态仍能看到
  //  "这一步交付了什么"，不会因为折叠把上一轮刚修好的摘要藏掉。
  const _stId = 'subtask_'+key;
  const _stNew = !_procS.timeline.some(x=>x.id===_stId);
  const _stPatch = {type:'subtask', icon:'🕸', title: s.title||key, status: s.status,
    statusText, key,
    // ★ 2026-11-20：子任务卡直接标出执行它的 Agent（此前 agent 只藏在「计划清单」
    //   展开体里，折叠态完全看不出这一步是谁做的）。
    agent: s.agent || null,
    // 技能徽章：多个取首个（避免环节行被撑爆），完整清单在展开体里
    skill: (s.skills && s.skills.length) ? s.skills[0] : null,
    sub: _procSumText(s.ui_summary || ((s.summary&&typeof s.summary==='object')?(s.summary.summary||''):(s.summary||''))),
    detail: subtaskCardHtml(s) + _subChildrenHtml(key)};
  // ⚠️ 只在**首次创建**时置 collapsed —— 否则每来一次 run/done 事件都会把用户手动展开的卡重新折叠
  if(_stNew) _stPatch.collapsed = true;
  procUpsert(_stId, _stPatch);
}

/** ★ P2 replanning（2026-10-21）：计划修订卡 —— 执行中重画的用户可见面。
 *
 *  事件 payload（后端 services/replan_signal.py::plan_revised_payload + stream.py 补字段）：
 *    {type:'plan_revised', run_id, level, action, reason, signals[],
 *     updates:[key...], new_tasks:[key...], added:[key...](T3), dropped:[key...],
 *     inserted:[key...](P4), skipped:[key...](P4), retry_keys:[key...]}
 *
 *  展示口径：
 *    · 级别徽章（T2-light / T2-heavy / T3 / T0-early_stop）—— 用户一眼知道"图被改了"还是"原地重派"；
 *    · 原因全文（不截断）—— 计划为何变更是关键信息，藏在 tooltip 里等于没有；
 *    · 五类 key 清单分列：重派(updates) / 新增(new_tasks|added) / 插入(inserted)
 *      / 跳过(skipped) / 移除(dropped)；
 *    · **默认折叠**：修订是低频事件，不该在执行过程里持续占屏。
 *
 * ★ P4（2026-10-21）：新增「插入 inserted」「跳过 skipped」两类清单。
 *   颜色语义（与 Q3 双轨的质量口径对齐）：插入/新增=绿（建设性，每个新任务都须
 *   证明自己为什么存在）；跳过=灰 `.st.g`（主动战略放弃，**不是失败**——红色会把
 *   "没必要做"误读成"没做成"，early_stop 的设计核心就是这两者的区分）；
 *   移除=红（计划被削）。early_stop 的 level 是内部号 "T0"，直接展示是黑话 ⇒ 按
 *   `action==='early_stop'` 单独映射为人话徽章。
 */
function procAddPlanRevised(ev){
  try{
    const lvl = ev.level || 'T2';
    const lvTxt = (ev.action === 'early_stop') ? '提前收敛（目标已达成）'
      : {'T2-light':'局部重派（不改图结构）', 'T2-heavy':'局部重画（换任务+重映射依赖）',
         'T3':'LLM 整图重画（换任务+重映射依赖）',
         'T1.5':'跳过（叶子任务）'}[lvl] || lvl;
    const ups = (ev.updates||ev.retry_keys||[]);
    // T2/P2 路径发 new_tasks，T3 路径发 added（stream.py _pd3）—— 两个都接，
    // 否则 LLM 三动作重画的"新增"清单在前端是空的。
    const adds = (ev.new_tasks||ev.added||[]);
    const drops = (ev.dropped||[]);
    const skips = (ev.skipped||[]);
    const ins = (ev.inserted||[]);
    const sec = (title, arr, color) => {
      if(!arr || !arr.length) return '';
      return '<div style="display:flex;gap:6px;font-size:12.5px;line-height:1.7;">'
        + '<span style="color:var(--mut);min-width:52px;">'+title+'</span>'
        + '<span style="color:'+color+';">'+arr.map(k=>esc(k)).join('、')+'</span></div>';
    };
    const detail = '<div style="display:flex;flex-direction:column;gap:3px;padding:2px 0;">'
      + '<div style="font-size:12.5px;line-height:1.7;">' + esc(ev.reason||'（未提供原因）') + '</div>'
      + sec('重派', ups, 'var(--ok,#2e7d32)')
      + sec('新增', adds, 'var(--ok,#2e7d32)')
      + sec('插入', ins, 'var(--ok,#2e7d32)')
      + sec('跳过', skips, 'var(--mut)')
      + sec('移除', drops, 'var(--err,#c62828)')
      + '</div>';
    // id 并入 skips/ins：同一 run 连续多次修订（如早停后再精修）不能互相覆盖
    procUpsert('plan_revised_'+(ev.run_id||0)+'_'+(lvl||'')+'_'+(ups.concat(adds, skips, ins).join(',')),
      {type:'plan_revised', icon:'🧭', title:'计划修订 · '+lvTxt,
       status:'done', statusText:'计划已修订', sub: (ev.reason||'').slice(0,80),
       detail, collapsed:true});
  }catch(e){ /* 渲染失败不阻断执行轨迹 */ }
}

// ── P3 replanning（2026-10-21，v2 §4.8）：重画确认卡 ──
// 与 procAddPlanRevised 的分工：修订卡是**事后可见**（重画已发生），
//   确认卡是**事前否决权**（重画尚未发生，用户可批可拒）。
// ⚠️ 为什么默认不出现：`user_confirm_redraw` 默认关 ⇒ 后端从不发这个事件
//   ⇒ 本函数不命中，行为与从前完全一致（零行为变更纪律）。
// ⚠️ 超时文案必须来自后端 `timeout_behavior`（keep_original），**不许前端硬编码**
//   "超时自动批准"之类 —— 那是把"沉默行使否决权"写进 UI，用户会误以为
//   不点也会被重画（真实语义是超时维持原计划，v1 R10）。
function procAddRedrawConfirm(ev){
  try{
    const id = 'redraw_confirm_' + (ev.confirm_id || (ev.run_id||0));
    if(_procS.timeline.some(x=>x.id === id)) return;
    const sec = (title, arr, color) => {
      if(!arr || !arr.length) return '';
      return '<div style="display:flex;gap:6px;font-size:12.5px;line-height:1.7;">'
        + '<span style="color:var(--mut);min-width:52px;">'+title+'</span>'
        + '<span style="color:'+color+';">'+arr.map(k=>esc(k)).join('、')+'</span></div>';
    };
    const secs = sec('重派', (ev.retask||[]), 'var(--ok,#2e7d32)')
               + sec('新增', (ev.added||[]), 'var(--ok,#2e7d32)')
               + sec('移除', (ev.dropped||[]), 'var(--err,#c62828)');
    const ttl = (ev.ttl_sec || 60);
    const keepOnTimeout = (ev.timeout_behavior === 'keep_original');
    const actions = (ev.actions||[]).map(a=>
      '<button class="btn sm '+(a.primary?'grn':'ghost')+'" onclick="redrawConfirmDecide(\''
      + esc(ev.confirm_id||'') + '\',\'' + esc(a.id) + '\')">' + esc(a.label||a.id)
      + '</button>').join(' ');
    const detail = '<div style="font-size:12.5px;line-height:1.7;">'
      + '<div>' + esc(ev.reason||'（未提供原因）') + '</div>'
      + secs
      + '<div style="color:var(--mut);margin-top:6px;">'
      + '本卡将在 <b>' + ttl + ' 秒</b>后自动失效，'
      + (keepOnTimeout ? '失效后<strong>维持原计划</strong>继续执行（不会自动重画）。'
                       : '失效后按后端策略处理。')
      + '</div>'
      + '<div style="margin-top:8px;display:flex;gap:8px;align-items:center;flex-wrap:wrap;">'
      + (actions || '<span style="color:var(--mut);">（无可用动作，将按超时处理）</span>')
      + '</div></div>';
    procUpsert(id, {type:'redraw_confirm', icon:'🧭', title:'计划将被重画 · 待你确认',
                    status:'run', statusText:'⏸ 待确认', detail, collapsed:false});
  }catch(e){ /* 渲染失败不阻断执行轨迹 */ }
}

/* P3：用户对重画确认卡的应答（approve / keep / supplement）。
 *   ⚠️ 老服务端无此端点 ⇒ 失败时把卡片落终态并提示，不卡住流程。 */
async function redrawConfirmDecide(confirmId, action){
  try{
    const r = await fetch('/api/conversations/' + (_convId||0) + '/redraw-confirm',
      {method:'POST', headers:{'Content-Type':'application/json'},
       body: JSON.stringify({confirm_id: confirmId, action: action})});
    const j = await r.json().catch(()=>({}));
    procMarkRedrawConfirmed(confirmId, action, !j.ok);
  }catch(e){
    procMarkRedrawConfirmed(confirmId, action, true);
  }
}
function procMarkRedrawConfirmed(confirmId, action, failed){
  const id = 'redraw_confirm_' + (confirmId||'');
  if(!_procS.timeline.some(x=>x.id === id)) return;
  const txt = failed ? '（应答失败，已按维持原计划处理）'
    : ({approve:'✓ 已批准重画', keep:'✓ 已维持原计划',
        supplement:'✓ 已转为补充指令'}[action] || '✓ 已处理');
  procUpsert(id, {status: failed ? 'error' : 'done', statusText: txt});
}

// V2.3.2 流式输出：解析 SSE 事件行（event:/data:）
// ── P0-3 流式渲染合帧（2026-09-17）──
// 原实现每个 token 事件都 `bodyEl.textContent += delta` 后立刻读 `scrollHeight`，
// 每次都触发一次强制同步布局（reflow）；高事件密度下（短文本加速排空可达数百事件/秒）
// 会把主线程打满，反而让输出看起来一顿一顿。
// 改为「缓冲增量 + requestAnimationFrame 每帧 flush 一次」：
// 同一帧内的所有 token 合并为一次 textContent 写入 + 一次滚动赋值。
let _tokBuf = '';
let _tokRaf = 0;
let _tokEl = null;
// ★ 2026-11-28（米爸截图反馈「执行中输出连续堆砌、## 和 ** 都是字面量」）：
// 原实现 `_tokEl.textContent += txt` + CSS `.msg .body{white-space:normal}` ⇒
// 模型返回的换行被折叠成空格、Markdown 标记原样显示，整段糊成一坨；
// 只有流结束 finishStream→renderMessage 才重新按 Markdown 渲染，过程中体验很差。
// 现在保留**完整累积文本**，每帧用 renderMdLine（与最终渲染同一套行内/标题/列表解析）
// 重建流式正文；只做行级渲染，不触发代码块折叠/Mermaid，避免高频重建的重副作用。
let _tokText = '';
// ★ 2026-11-29（审查 #24）：正文已改成「渲染后的 HTML」，`bodyEl.textContent` 不再是原文。
// 下游（停止固化 / 停止后重绘）必须取原始 Markdown，否则换行与 # ** 标记会被吃掉。
// 用 WeakMap 按 DOM 节点存原文：节点被丢弃时自动回收，且不受 _tokEl 指向变化影响。
const _streamRawByEl = new WeakMap();
function _streamRawText(el){
  if(!el) return '';
  const raw = _streamRawByEl.get(el);
  if(typeof raw === 'string') return raw;
  return el.textContent || '';
}
// ★ 2026-11-29（审查 #22/#23）：原来每帧 `el.innerHTML = 整段重排`：
//   · O(n²)：第 k 帧要重排前 k 行，长回答越写越慢；
//   · innerHTML 整体替换会销毁全部 DOM ⇒ 流式中无法选中复制、滚动位置被打断；
//   · 逐行 renderMdLine 不识别代码围栏 ⇒ 代码里的 `#` 变标题、`-` 变列表。
// 改为**增量追加**：已完成的行只追加一次，只有正在生长的尾行每帧更新；
// 代码围栏内统一进 <pre class="md-code">，不参与行内 Markdown 解析。
const _streamRenderState = new WeakMap();
function _streamStateNew(){
  return {linesDone: 0, inFence: false, fenceEl: null, fenceBuf: [], tailEl: null, renderedLen: 0};
}
function _streamAppendHtml(el, st, html){
  if(!html) return;
  const anchor = st.tailEl || null;
  if(anchor) anchor.insertAdjacentHTML('beforebegin', html);
  else el.insertAdjacentHTML('beforeend', html);
}
function _streamAppendNode(el, st, node){
  const anchor = st.tailEl || null;
  if(anchor) el.insertBefore(node, anchor);
  else el.appendChild(node);
}
function _streamAppendLine(el, st, line){
  const t = String(line == null ? '' : line).replace(/\n$/, '');
  const isFence = /^\s*```/.test(t);
  if(st.inFence){
    if(isFence){                     // 收尾围栏：内容已在 fenceEl 里，直接退出
      // 尾行阶段曾把 ``` 一并写进 fenceEl.textContent（见下面的 tail 分支），
      // 这里必须用 fenceBuf 重写一次，否则 <pre> 末尾会残留一行 ```。
      if(st.fenceEl) st.fenceEl.textContent = st.fenceBuf.join('\n');
      st.inFence = false; st.fenceEl = null; st.fenceBuf = [];
      return;
    }
    st.fenceBuf.push(t);
    if(st.fenceEl) st.fenceEl.textContent = st.fenceBuf.join('\n');
    return;
  }
  if(isFence){                       // 开围栏：建一个 <pre>，语言标注只记在 dataset
    st.inFence = true; st.fenceBuf = [];
    st.fenceEl = document.createElement('pre');
    st.fenceEl.className = 'md-code';
    const lang = t.replace(/^\s*```/, '').trim();
    if(lang) st.fenceEl.dataset.lang = lang;
    _streamAppendNode(el, st, st.fenceEl);
    return;
  }
  _streamAppendHtml(el, st, renderMdLine(t, null, null));
}
function _renderStreamText(el, text){
  if(!el) return;
  if(typeof renderMdLine !== 'function'){ el.textContent = text; return; }
  const src = String(text || '').replace(/\r\n/g, '\n');
  let st = _streamRenderState.get(el);
  // 文本变短 ⇒ 同一节点被新流复用（或内容被回退），重建状态
  if(!st || src.length < st.renderedLen){
    el.innerHTML = '';
    st = _streamStateNew();
    _streamRenderState.set(el, st);
  }
  st.renderedLen = src.length;
  const lines = src.split('\n');
  const complete = Math.max(0, lines.length - 1);   // 最后一行仍在生长
  for(let i = st.linesDone; i < complete; i++) _streamAppendLine(el, st, lines[i]);
  if(complete > st.linesDone) st.linesDone = complete;
  const tail = lines.length ? lines[lines.length - 1] : '';
  if(st.inFence){
    // 尾行可能是：普通代码行 / 收尾围栏。收尾 ``` 不能留在 <pre> 里
    // （流正好停在收尾行、后面没有换行时，它永远不会走 _streamAppendLine 的闭合分支）。
    const _closing = /^\s*```/.test(tail);
    if(st.fenceEl){
      st.fenceEl.textContent = (_closing ? st.fenceBuf : st.fenceBuf.concat([tail])).join('\n');
    }
    if(st.tailEl) st.tailEl.innerHTML = '';
    return;
  }
  if(!st.tailEl){
    st.tailEl = document.createElement('div');
    st.tailEl.className = 'md-tail';
    el.appendChild(st.tailEl);
  }
  // 正在输入的围栏标记（``` 或 ```js）本身不该显示成段落
  st.tailEl.innerHTML = /^\s*```/.test(tail) ? '' : renderMdLine(tail, null, null);
}
function _flushTokens(){
  _tokRaf = 0;
  const txt = _tokBuf; _tokBuf = '';
  if(!txt) return;
  if(_tokEl && _tokEl.isConnected){
    _tokText += txt;
    _streamRawByEl.set(_tokEl, _tokText);   // 原文真源：下游停止固化/重绘都取它
    _renderStreamText(_tokEl, _tokText);
    // 2026-09-29：贴底才跟随（原为无条件钉底 → AI 输出期间用户上滑被强行拽回）。
    stickBottom();
  }
}
// 强制同步 flush：流结束 / 出错 / 澄清卡插入 / 用户中断前必须调用，
// 否则最后一帧缓冲会丢（且 finalizeStopped 读到的是未刷新前的 textContent）。
function _forceFlushTokens(){
  if(_tokRaf){ cancelAnimationFrame(_tokRaf); _tokRaf = 0; }
  _flushTokens();
}

// ★ F-1：子任务实时输出的合帧刷新（与 _flushTokens 同构，但写入子任务卡而非正文）。
//   用 rAF 合帧的原因同正文：子任务 token 也很密（实测两阶段编排 89 条 token 事件），
//   每条都写 DOM + 读 scrollHeight 会把执行过程拖卡。
function _scheduleSubOutputFlush(key){
  if(_procS.subOutputRaf) return;
  _procS.subOutputRaf = requestAnimationFrame(()=>{
    _procS.subOutputRaf = 0;
    const ks = Object.keys(_procS.subOutput || {});
    ks.forEach(k=>{
      const card = _procS.timeline.find(x=>x.id==='subtask_'+k);
      if(!card) return;                      // 卡还没建（subtask run 事件未到）→ 下轮再刷
      const txt = _procS.subOutput[k] || '';
      card.liveOutput = txt;
      // 只在"用户没有手动展开/收起"时重渲染 detail，避免打断交互
      if(!card.collapsed) card.detail = subtaskCardHtml(card) + _subChildrenHtml(k);
    });
    if(typeof procRender === 'function') procRender();
  });
}
// 流结束（done/error）时把残留的子任务输出一次性刷齐，防末帧丢失
function _forceFlushSubOutput(){
  if(_procS.subOutputRaf){ cancelAnimationFrame(_procS.subOutputRaf); _procS.subOutputRaf = 0; }
  Object.keys(_procS.subOutput || {}).forEach(k=>{
    const card = _procS.timeline.find(x=>x.id==='subtask_'+k);
    if(!card) return;
    card.liveOutput = _procS.subOutput[k] || '';
    if(!card.collapsed) card.detail = subtaskCardHtml(card) + _subChildrenHtml(k);
  });
}

function handleSSE(raw) {
  let evType = 'message', dataStr = '';
  raw.split('\n').forEach(line=>{
    if(line.startsWith('event:')) evType = line.slice(6).trim();
    else if(line.startsWith('data:')) dataStr += line.slice(5).trim();
  });
  if(!dataStr) return;
  let ev;
  try { ev = JSON.parse(dataStr); } catch(e) { return; }
  const aiBox = document.getElementById('stream-ai');
  if(!aiBox) return;
  const bodyEl = aiBox.querySelector('.body');
  if(evType === 'stage') {
    onStageEvent(ev);
  } else if(evType === 'agent') {
    procAddAgent(ev);      // V2.4 会话内执行过程：子智能体（内联会话流）
  } else if(evType === 'progress') {
    // ★ #10（2026-10-18）：系统进度提示拆为**独立 SSE 事件类型**。
    //   原与模型 CoT 同走 reasoning 事件、仅靠 kind 字段区分（B2-10）——前端分派、
    //   事件录制（orch_stream_events）、监控检索全都按 type 走，"事件名即语义"
    //   才能让思考时间线降噪（系统提示不再占用"AI 思考"框）。
    //   老服务端（仍发 reasoning+kind=progress）走下方兼容分支，行为不变。
    procAddSystemNotice(ev.delta || '', ev);
  } else if(evType === 'reasoning') {
    // ★ B2-10（2026-10-13）：`kind` 区分「模型 CoT」与「系统进度提示」。
    //   此前 26 处 reasoning 里，8 处是系统提示（"（自动编排）检测到多 Agent 协作需求"
    //   "（断点续跑）已从检查点恢复…"），却与真实思考流**拼进同一个思考框** ⇒
    //   用户看到的"AI 思考"里混着系统自述，**分不清哪句是模型想的、哪句是系统说的**。
    //   kind 缺失（老事件 / 未升级的服务端）按 CoT 处理 ⇒ 完全向后兼容。
    if(ev.kind === 'progress'){
      procAddSystemNotice(ev.delta || '', ev);
    } else {
      procAddThinking(ev.delta || '', ev.round, ev.key);   // V2.4 思考流（V2.6：带子任务归属标记）
    }
  } else if(evType === 'tool') {
    procAddTool(ev);       // V2.4 会话内执行过程：工具调用结果
  } else if(evType === 'compact') {
    procAddCompact(ev);    // UX规范 D1：上下文压缩系统标记（详情/用量/追问恢复）
  } else if(evType === 'subtask') {
    procAddSubtask(ev);    // P0-2：编排子任务轨迹（实时 DAG 状态）
  } else if(evType === 'plan_revised') {
    /* ★ P2 replanning（2026-10-21，v2 §4.3/§4.8）：执行中重规划的**计划修订卡**。
     *   为什么必须有：重画是"静默改图"——用户只看到某个子任务又跑了一遍，
     *   不知道计划被改过、为什么改、改了哪几条（R4 风险：用户体感"莫名等待"）。
     *   这里把「级别 / 原因 / 重派了谁 / 新增了谁 / 移除了谁」摊开成一张卡，
     *   与 P1 的 trace 面板 replan 节点（审计视角）形成"用户视角 + 审计视角"双通道。
     *   ⚠️ 老服务端不发这个事件 ⇒ 分支不命中，行为与从前完全一致。 */
    procAddPlanRevised(ev);
  } else if(evType === 'redraw_confirm') {
    /* ★ P3 replanning（2026-10-21，v2 §4.8）：重画**确认卡**（事前否决权）。
     *   与上面的计划修订卡是一对：修订卡事后展示"图被改成什么样"，
     *   确认卡事前给用户"批不批这次重画"。默认关（`user_confirm_redraw`）
     *   ⇒ 后端从不发这个事件 ⇒ 分支不命中，行为与从前完全一致。 */
    procAddRedrawConfirm(ev);
  } else if(evType === 'skill') {
    procAddSkill(ev);      // V2.5：技能执行环节（命中技能/指令注入可见）
  } else if(evType === 'multi_intent') {
    procAddMultiIntent(ev);  // Task 14：多意图分解 → 阶段序列 chips
  } else if(evType === 'ping') {
    /* P1-33（2026-10-10 执行过程可见性）：后端空闲心跳升级为可见事件帧（带当前阶段+已耗时）。
       实测背景：LLM 网关 / 内网 embedding 故障时，单步重试链可达数分钟且期间零事件 ——
       用户只看到无限转圈，无法区分"在正常跑"还是"挂了"。
       处理：把状态栏更新为「仍在执行：<阶段>（已等待 Ns）」。
       不动执行轨迹面板（阶段事件已驱动它）；ping 只在"长时间无事件"时才出现，
       任何后续真实事件都会照常推进轨迹，状态栏也会被后续流程覆盖。 */
    const _cs = document.getElementById('chat-status');
    if(_cs){
      // ★ 2026-11-06：切到别的会话后，旧流盒子被寄存到隐藏容器但仍在 DOM，
      //   它的心跳仍会命中这里 ⇒ 新会话状态栏一直显示「仍在执行：t1（已等待 125 秒）」。
      //   只让**归属当前会话**的流更新状态栏；别的心跳照常推进旧会话轨迹，但不污染本会话 UI。
      let _curCid = '';
      try{ _curCid = String((typeof currentConvId !== 'undefined' && currentConvId)
                            || window.currentConvId || ''); }catch(e){}
      const _boxCid = (aiBox && aiBox.dataset) ? String(aiBox.dataset.convId || '') : '';
      if(_boxCid && _curCid && _boxCid !== _curCid) return;
      const _st = ev.last_stage ? ('：' + ev.last_stage) : '';
      _cs.textContent = '仍在执行' + _st + '（已等待 ' + Math.round(ev.elapsed_s || 0) + ' 秒）';
    }
  } else if(evType === 'degrade') {
    /* ★★ P0（2026-11-25）：**内部降级/静默兜底**事件（与上面的 `degraded` 不同）。
       `degraded` 专指"模型不可用、正文由本地兜底生成"（P1-3，2026-10-03）；
       本事件是 P0 的通用通道：任何被 `except` 吞掉的失败、任何退到备用路径的环节，
       都会在执行过程中以一张卡的形式出现（级别 + 位置 + 错误 + 人话影响）。
       老服务端不发此事件 ⇒ 分支不命中，行为与从前完全一致。 */
    procAddDegrade(ev);
  } else if(evType === 'degraded') {
    /* P1-3（2026-10-03 降级显式化）：模型降级必须在 UI 上可见。
       背景（实测）：DeepSeek 402 余额不足 / 无 api_key / 调用异常三条路径都会**静默回落 Mock**——
       用户看到一段语法正常、语气正常的回答，其实不是任何模型生成的。评估把它列为 P1-3
       「外部依赖静默降级」，对标 Manus/Dify：模型不可用属**必须可见**的事件。
       这里不做弹窗（打断性太强），只在消息体下方挂一条橙红警示条，既可见又不妨碍阅读。 */
    _forceFlushTokens();
    const box = document.getElementById('stream-ai');
    if(box && !box.querySelector('.degraded-note')){
      const note = document.createElement('div');
      note.className = 'degraded-note';
      note.style.cssText = 'margin-top:8px;padding:6px 10px;border-left:3px solid #e8590c;'
        + 'background:rgba(232,89,12,.10);color:#b23c00;font-size:13.5px;line-height:1.6;';
      note.textContent = '⚠ ' + (ev.message || '本次回答降级由本地兜底生成，内容不可直接采信')
        + ' —— 请检查模型服务余额/密钥后重试';
      // 优先挂在正文容器之后；容器缺失时退回消息体末尾（DOM 变动是常态，两种都要能活）
      const body = box.querySelector('.body');
      (body ? body.parentNode : box).appendChild(note);
    }
  } else if(evType === 'interrupt') {
    /* ★ 2026-11-10（可中断策略）：用户中断后服务端发来的**确认事件**。
       为什么必须可见：中断的真相是"停止派发 + 已完成部分保留"，
       用户需要看到"停了几个、能不能接着跑"，而不是一条干巴巴的"已停止生成"。
       它与 `progress` 分开是刻意的 —— 后者是过程提示，前者是**状态变更**。 */
    const _n = Number(ev.cancelled || 0);
    procAddSystemNotice('⏸ 已中断：停止 ' + _n + ' 个未完成子任务'
      + (ev.instruction ? '；补充指令已记录' : '')
      + '。已完成部分保留，可点「继续编排」接着跑。');
    const _csI = document.getElementById('chat-status');
    if(_csI) _csI.textContent = '已中断';
  } else if(evType === 'token') {
    // ★ F-1（米爸需求3：最终输出正文在流程执行完成后再输出）：
    //   带 `key` 的 token 是**子任务的实时产出**，归到该子任务卡的"实时输出"区；
    //   不带 `key` 的才是**最终正文**（plan_summary 产出，时序上在所有子任务完成之后）。
    //   原实现无条件 `_tokBuf += delta` ⇒ 子任务产出直接流进正文区，
    //   与最终正文混在一起，用户看到的是"过程与结果糊成一片"。
    if(ev.key){
      const _k = String(ev.key);
      // 2026-10-16 防御：subOutput 缺失时自建（工厂修复后不该发生；真发生了也不能让
      //   整条流死在这里——子任务 token 丢失只是少一段实时输出，比会话崩掉轻得多）
      if(!_procS.subOutput) _procS.subOutput = {};
      _procS.subOutput[_k] = (_procS.subOutput[_k] || '') + (ev.delta || '');
      _scheduleSubOutputFlush(_k);
      return;
    }
    if(bodyEl.querySelector('.typing')) bodyEl.querySelector('.typing').remove();
    // P0-3：合帧渲染（详见 _flushTokens 注释）——不再每 token 写 DOM + 读 scrollHeight
    // ★ 2026-11-28：换了新的流式盒子（新一轮 / 续显接管）⇒ 清空累积文本，
    // 否则上一轮正文会被带进本轮的 Markdown 渲染里（重复输出）。
    if(_tokEl !== bodyEl){ _tokText = ''; _tokBuf = ''; }
    _tokEl = bodyEl;
    _tokBuf += ev.delta || '';
    // 兜底：后台标签页 rAF 不触发，缓冲不能无限增长 → 超阈值直接同步 flush
    if(_tokBuf.length >= 2000) _forceFlushTokens();
    else if(!_tokRaf) _tokRaf = requestAnimationFrame(_flushTokens);
  } else if(evType === 'clarify') {
    _forceFlushTokens();
    renderClarify(ev);   // P0-1 置信度三级决策：中置信 → 澄清条（可改选重发）
    // UX规范§8.4（2026-10-02）：需要用户行动的单元出现 = 唯一允许抢夺滚动的情况 ——
    // 澄清条插在消息体顶部，用户若停留在长输出中段会完全看不到它 → 这里强制滚到可见。
    uxTrack('scroll_force', {reason: 'clarify'});   // §11 埋点：合法抢滚动（守护指标白名单 reason）
    const _cb = document.getElementById('clarify-bar');
    if(_cb && _cb.scrollIntoView){ try{ _cb.scrollIntoView({block:'center'}); }catch(e){ _cb.scrollIntoView(); } }
  } else if(evType === 'clarify_ask') {
    _forceFlushTokens();
    // ★ 2026-11-13：统一走通用 Ask 层（澄清与写操作确认共用同一套消费流程）
    handleAskEvent('clarify', ev);
  } else if(evType === 'hil_confirm') {
    /* ★ 2026-10-28（写前确认 HITL）：**一等公民事件**，不再靠正则从工具结果文本抠单号。
       老前端无此分支 ⇒ `handleSSE` 是 if/else-if 链且**末尾无 else 兜底** ⇒ 静默忽略，
       行为与从前完全一致（与 `redraw_confirm` / `clarify_ask` 同一种兼容策略）。 */
    _forceFlushTokens();
    // ★ 2026-11-13：统一走通用 Ask 层（与 clarify_ask 同入口、同七步生命周期）
    handleAskEvent('confirm', ev);
    uxTrack('scroll_force', {reason: 'hil_confirm'});
    const _hc = _hilCardEl(ev.confirmation_id);
    if(_hc && _hc.scrollIntoView){ try{ _hc.scrollIntoView({block:'center'}); }catch(e){ _hc.scrollIntoView(); } }
  } else if(evType === 'done') {
    _forceFlushTokens();
    _forceFlushSubOutput();   // ★ F-1：子任务实时输出末帧刷齐（防 rAF 未触发丢尾巴）
    window._sseTerminal = Date.now();   // ★ 2026-11-06：收到终态帧（用于区分"服务端正常收口"与"流被掐断"）
    uxTrack('task_done');   // §11 埋点：任务完成率分子
    finishStream(ev.data, aiBox);
  } else if(evType === 'error') {
    _forceFlushTokens();
    _forceFlushSubOutput();   // ★ F-1：同上，中断时也不能丢子任务已产出的内容
    window._sseTerminal = Date.now();   // ★ 2026-11-06：同上
    showStopBtn(false); _streaming = false;
    uxTrack('task_error', {message: String(ev.message||'').slice(0,120)});   // §11 埋点：失败分母 + 失败类别
    // V2.6：中断也收口（汇总条切「已中断」，不停留"执行中"）
    if(typeof procMarkStopped === 'function') procMarkStopped();
    else {
      try{
        _procS.done = true; _procS.endTime = Date.now();
        _procS.timeline.forEach(x=>{ if(x.status==='run'){ x.status='failed'; x.statusText='✗ 中断'; } });
        stopElapsedTimer(); procRender();
      }catch(e){}
    }
    const bodyEl = aiBox ? aiBox.querySelector('.body') : document.querySelector('#stream-ai .body');
    // 2026-09-29（用户五轮反馈4）：不再整体覆盖 body —— 后端已在 error 路径固化已生成内容，
    //  前端保留流出的文字、把失败说明**追加**在下方（覆盖 = 刷新前内容先从 DOM 消失，观感即"输出全丢"）。
    const _typ = bodyEl ? bodyEl.querySelector('.typing') : null; if(_typ) _typ.remove();
    if(bodyEl) bodyEl.classList.remove('streaming');
    const errNote = document.createElement('div');
    errNote.style.cssText = 'margin-top:8px;';
    // 2026-09-29（用户三轮反馈"失败后系统在做什么"）：失败横条补齐三问 —— 发生了什么 / 系统现状 / 下一步
    errNote.innerHTML = `<div style="color:var(--red);font-size:12.5px;">调用失败：${esc(ev.message||'未知错误')}</div>`
      + `<div style="color:var(--mut);font-size:12px;margin-top:4px;line-height:1.6;">`
      + `本次执行已终止，不再有后台任务在跑。上方已生成内容与执行轨迹<b>已保留</b>（刷新不丢）；`
      + `确认原因（如网络波动）后，<b>直接重新发送消息</b>即可从头执行。</div>`;
    if(bodyEl) bodyEl.appendChild(errNote);
    const _cs = document.getElementById('chat-status'); if(_cs) _cs.textContent = '调用失败';
  }
}

// ── P0-1 置信度三级决策：中置信意图 → 澄清条（已按当前理解继续执行，可点选改选重发）──
function renderClarify(ev){
  const aiBox = document.getElementById('stream-ai');
  if(!aiBox || document.getElementById('clarify-bar')) return;
  const inner = aiBox.querySelector('.msg-inner');
  if(!inner) return;
  // ★ 2026-11-07（第 16 轮）：优先用**校准后**置信度展示。
  //   理由：`rule_scored` 等 route 的 confidence 是常量 0.95，而真库回放真实准确率
  //   只有 70% ⇒ 界面上的"把握 95%"等于对用户撒谎。calibrated_confidence 由
  //   core/route_calibration.py 按 route 真实命中率算，缺失时回落原值（老服务端兼容）。
  const pct = Math.round((ev.calibrated_confidence != null ? ev.calibrated_confidence : (ev.confidence||0)) * 100);
  const _det = ev.detected ? `<b>识别为「${esc(ev.detected)}」</b>，` : '';
  // ★ 2026-10-27：澄清条上先摊开「我的理解」，用户才能判断"要不要改"。
  //   原来只写"已按「intent_key」继续执行" —— 给的是内部 key，用户无法据此判断对错。
  //   brief 缺失（老服务端/配置关闭）时本行不出现，行为与从前一致。
  const _b = ev.brief;
  const _und = (_b && _b.goal)
    ? `<div style="margin-bottom:3px;color:var(--fg);">我的理解：<b>${esc(_b.goal)}</b>`
      + (_b.need ? `<span style="color:var(--mut);font-weight:400;">（归类：${esc(_b.need)}）</span>` : '') + '</div>'
    : '';
  const btns = (ev.candidates||[]).slice(0,4).map(c =>
    `<button onclick="pickIntent(this.dataset.m, this.dataset.i)" data-m="${escA(ev.message)}" data-i="${escA(c)}"
      style="border:1px solid var(--line);background:#fff;color:var(--pri,#3478f6);border-radius:4px;padding:1px 6px;font-size:12.5px;cursor:pointer;margin:2px 4px 0 0;">改选：${esc(c)}</button>`).join('');
  const bar = document.createElement('div');
  bar.id = 'clarify-bar';
  bar.style.cssText = 'border:1px dashed var(--line);background:#f7f8fa;border-radius:6px;padding:6px 8px;font-size:12.5px;color:var(--mut);margin-bottom:6px;';
  // ★ 2026-11-24（run 67 实证，用户报"0.95 置信还写把握不大，自相矛盾"）：措辞按校准置信分级。
  //   ≥85% 说「把握较高」，<85% 才说「把握不大」——原文案是写死的"把握不大"，
  //   高置信命中时等于界面在自我否定（后端同轮已做手选主 Agent 的弹出抑制）。
  const _confWord = pct >= 85 ? '把握较高' : '把握不大';
  bar.innerHTML = `${_und}⚠ ${_confWord}（${pct}%），${_det}已按「${esc(ev.intent)}」继续执行。理解有误？${btns}`;
  inner.insertBefore(bar, inner.firstChild);
  const st = document.getElementById('chat-status');
  if(st) st.textContent = _b && _b.goal
    ? `理解：${String(_b.goal).slice(0,30)} · 把握 ${pct}%（可点选改选重发）`
    : `意图置信度 ${pct}% · 已按「${ev.intent}」继续（可点选改选重发）`;
}
// 澄清改选：改判本轮意图 → **在原输出流内**重跑（不新起一轮）
// ★ 2026-10-16（米爸决策 R1）：改判意图只影响"谁理解"，不改"谁执行"（执行主体永远是 quick-team）。
// ★ 2026-10-16 Q2：原实现把原文塞回输入框再 sendChat() ⇒ 新建用户气泡 + 新 AI 气泡 = 新的一轮
//   （米爸："确认后会重新起一轮对话，应该在原来的输出流中继续后续环节"）。
//   现改为：复用**同一个 AI 输出盒**，abort 当前流后原地重置并续跑，不新建任何气泡。
async function pickIntent(msg, intent){
  window._intentOverride = intent || '';   // 一次性标记，pumpStream 读取后即清
  if(!requireMainAgent()) return;          // 主 Agent 闸（与发起同口径），不放行则不重置盒
  let box = document.getElementById('stream-ai');
  if(!box){                                 // 轮次已 done（bar 被 finishStream 摘除）→ 取最后一个 AI 盒复用
    const _all = Array.from(document.querySelectorAll('#chat-area .msg.ai'));
    box = _all[_all.length - 1];
  }
  if(!box) return;
  // 标记接管 + 中止旧流（旧流 cleanup 见 reuseForPick/_streamSuperseded 会跳过替换与状态抢占）
  box.dataset.reuseForPick = '1';
  window._streamSuperseded = true;
  if(_streaming && _streamAbort) _streamAbort.abort();
  box = _resetBoxForContinue(box);          // 原地重置为干净流式态（覆盖改选前的错误输出）
  const st = document.getElementById('chat-status');
  if(st) st.textContent = `已改选「${intent}」，正在按此意图重新执行…`;
  resetPipeline();
  pumpStream(box, msg, []);
}
// 把指定 AI 盒**原地**重置为干净流式态，供「澄清改选 / 澄清续答」续接（不新起一轮）。
//   返回同一 DOM 元素（id 复位为 stream-ai，保证 handleSSE 仍能命中），清除 finalizedId/committedId
//   防 commitPartialStream 短路、清 reuseForPick 之外的状态；调用方负责设 reuseForPick 与 abort。
function _resetBoxForContinue(box){
  box.className = 'msg ai';
  box.id = 'stream-ai';
  box.dataset.convId = String(currentConvId);
  box.removeAttribute('data-finalizedid');
  box.removeAttribute('data-committedid');
  box.dataset.reuseForPick = '1';          // 接管期间防旧流 cleanup 替换此盒
  box.innerHTML = '<span class="who">AI</span><div class="msg-inner">'
                + '<div class="proc" id="proc-box"></div>'
                + '<div class="body streaming"><span class="typing"></span></div></div>';
  return box;
}
// 取出会话区最后一个 AI 消息盒（即"发起了澄清确认"的那条），供澄清续答原地续接。
function _lastAiBox(){
  const _all = Array.from(document.querySelectorAll('#chat-area .msg.ai'));
  return _all[_all.length - 1] || null;
}
// ── 2026-10-17（米爸反馈1）澄清续答统一入口 ──────────────────────────
// 在**原 AI 输出盒**内续跑，不新建用户气泡、不新建 AI 盒，且**不清空原盒内容**：
// 澄清是原输出流程的一个「环节」—— 保留时间线（含「⏸ 等待确认」块，标记为
// ✓ 已确认）与已产出内容，body 复位为流式态，后续环节接着往里追加。
// 最终收口「✓ 已完成 · N 环节」中的 N 包含确认环节，刷新后历史渲染同构
// （renderMessage 的 _clarify_prev 合并路径）。
//   card 形参保留以便定位；兜底：取不到盒时退回原 sendResume（新气泡）。
//   resumeOf = {user_msg_id, append}（2026-10-17 米爸 Q1）：DB 层单轮化追认信息，
//     由 /clarify-answer 返回、原样转呈给 /chat/stream（追加进原 user 消息，不新起一轮）。
//   answerText = 用户答案摘要（显示在确认环节标题旁；空 = 跳过/未知）。
function _continueInSameBox(card, text, resumeOf, answerText){
  if(!requireMainAgent()) return;            // 主 Agent 闸（与发起同口径）；未选不放行、不扰动状态
  let box = _lastAiBox();
  if(!box){ sendResume(text); return; }      // 兜底（理论上不会走到）
  box.dataset.reuseForPick = '1';            // 防旧流 cleanup 替换此盒（pumpStream 启动时会清）
  box.dataset.clarifyContinue = '1';         // ★ 续跑不清时间线（onStageEvent 意图识别据此跳过 resetPipeline）
  window._streamSuperseded = true;
  if(_streaming && _streamAbort) _streamAbort.abort();   // 中止当前流（其 cleanup 见标记跳过替换）
  // ★ 不再 _resetBoxForContinue 清空整盒：确认环节 + 已产出内容保留在原位，
  //   只把确认块标记为已答、body 复位流式态（typing 占位），续跑 token 接着往里写。
  box.removeAttribute('data-finalizedid');
  box.removeAttribute('data-committedid');
  box.className = 'msg ai';
  box.id = 'stream-ai';
  box.dataset.convId = String(currentConvId);
  procMarkClarifyAnswered(answerText || '');
  const bodyEl = box.querySelector('.body');
  if(bodyEl){
    bodyEl.classList.add('streaming');
    if(!bodyEl.querySelector('.typing')){
      const _t = document.createElement('span'); _t.className = 'typing'; bodyEl.appendChild(_t);
    }
  }
  const st = document.getElementById('chat-status');
  if(st) st.textContent = '正在按你的确认继续…';
  pumpStream(box, text, [], resumeOf || null);
}

// ── 内容级澄清（clarify_ask）：信息不清晰 → 选择题确认（优先选择题，支持补充输入），回答后续答 ──
//  2026-09-25：卡内 HTML 抽成 clarifyCardInnerHtml()，供**流式当时的卡**与**历史消息还原的卡**
//  共用（此前历史只渲染只读文字 → 刷新后完全没有输入入口）。查询容器 id 也改为 class，
//  避免"流式卡 + 历史卡"同时存在时 id 冲突。
function clarifyCardInnerHtml(qs, title){
  // 2026-09-26：标题可由事件带（`clarify_ask.title`）—— 同一张卡现在也用于「意图确认」，
  //   硬编码"确认建模信息"会让"我不确定你想做什么"这类提问挂着错误的标题。缺省保留原文案。
  // 2026-09-28：改为「一次一题」向导式（stepper）。此前把所有题目一次铺开：
  //   · 题目一多卡片纵向撑得很长，提交按钮要滚动才看得见（用户反馈"占用较大篇幅"）；
  //   · 每题的输入框默认常显 —— 那是 2026-09-25 为修"没有输入入口"做的反向补偿，
  //     现在入口明确收敛为「选「其他 / 自定义」才展开该题输入框」，不再默认铺开。
  //   结构：题目 1..N 各一步 → 末步「补充说明（选填）」多行输入 → 提交。
  const n = (qs || []).length;
  // 卡级序号：radio 的 name 必须**卡内唯一**。此前 name 只按 question_id 生成，
  // 「历史卡 + 流式卡」同时存在时两卡 radio 同组 → 点选一张会顶掉另一张的选中项。
  const seq = (window._clarifySeq = (window._clarifySeq || 0) + 1);
  const steps = (qs || []).map((q, qi)=>`
      <div class="clarify-step clarify-q" data-idx="${qi}" data-qid="${escA(q.id)}" style="${qi===0?'':'display:none;'}">
        <div class="cq-h"><span class="cq-n">第 ${qi+1} / ${n} 题</span>${q.allow_custom?'<span class="cq-tag">可补充输入</span>':''}</div>
        <div class="cq-q">${esc(q.question||'')}</div>
        <div class="clarify-opts">
          ${(q.options||[]).map(o=>`<label class="cq-opt"><input type="radio" name="cq${seq}_${escQ(q.id)}" value="${escA(o)}" onchange="clarifyToggleCustom(this)"><span>${esc(o)}</span></label>`).join('')}
          <label class="cq-opt cq-opt-custom"><input type="radio" name="cq${seq}_${escQ(q.id)}" value="__custom__" onchange="clarifyToggleCustom(this)"><span>其他 / 自定义<span class="cq-hint2">（选中后展开输入框）</span></span></label>
        </div>
        <div class="cq-custom-box" style="display:none;">
          <input class="cq-custom" data-qid="${escA(q.id)}" placeholder="✎ 请填写你的答案（填写后以此为准）">
        </div>
      </div>`).join('');
  // 末步：补充说明（选填）—— 选项不足以表达时的兜底入口（多行）
  const noteIdx = n;
  const noteStep = `
      <div class="clarify-step clarify-note-step" data-idx="${noteIdx}" style="display:none;">
        <div class="cq-h"><span class="cq-n">补充说明</span><span class="cq-tag">选填</span></div>
        <div class="cq-q">上面的选项如果不足以表达你的意思，可以在这里补充说明（也可以直接跳过）。</div>
        <textarea class="cq-note" rows="3" placeholder="✎ 额外补充说明（选填）…"></textarea>
      </div>`;
  const total = n + 1;
  const dots = Array.from({length: total}, (_, i)=>
    `<span class="clarify-dot${i===0?' on':''}" data-idx="${i}" onclick="clarifyGoTo(this,${i})" title="跳到第 ${i+1} 步"></span>`).join('');
  return `
    <div class="clarify-card-head">
      <b class="cq-title">${esc(title || '❓ 需要确认建模信息')}</b>
      <span class="clarify-prog">第 1 / ${n} 题</span>
    </div>
    <div class="clarify-prog-bar"><i style="width:${Math.round(100/total)}%"></i></div>
    <div class="clarify-dots">${dots}</div>
    <div class="clarify-steps">${steps}${noteStep}</div>
    <div class="clarify-foot">
      <button class="btn ghost sm cq-prev" style="visibility:hidden;" onclick="clarifyGoStep(this,-1)">← 上一个</button>
      <button class="btn grn sm cq-next" onclick="clarifyGoStep(this,1)">下一个 →</button>
      <button class="btn grn sm cq-send" style="display:none;" onclick="clarifyAnswerSend()">✉ 发送补充信息</button>
      <button class="btn ghost sm" onclick="clarifySkipSend()">跳过（按现状继续）</button>
      <span class="cq-tail">共 ${n} 题 · 回答后继续执行</span>
    </div>`;
}
// ── stepper 导航：一次只显示一步 ──
function _clarifyCardOf(el){ return el ? el.closest('.clarify-ask-card') : null; }
function clarifyGoStep(el, delta){
  const card = _clarifyCardOf(el);
  if(!card) return;
  const cur = parseInt(card.dataset.step || '0', 10) || 0;
  clarifyGo(card, cur + delta);
}
function clarifyGoTo(el, idx){
  const card = _clarifyCardOf(el);
  if(card) clarifyGo(card, idx);
}
function _clarifyStepAnswered(step){
  if(!step) return false;
  const c = step.querySelector('.cq-custom');
  if(c && (c.value || '').trim()) return true;
  const r = step.querySelector('input[type=radio]:checked');
  return !!(r && r.value);
}
function clarifyGo(card, idx){
  if(!card) return;
  const steps = card.querySelectorAll('.clarify-step');
  const total = steps.length;
  if(!total) return;
  let i = idx | 0;
  if(i < 0) i = 0;
  if(i > total - 1) i = total - 1;
  steps.forEach((s, si)=>{ s.style.display = (si === i) ? '' : 'none'; });
  card.dataset.step = String(i);
  const n = total - 1;   // 末步是「补充说明」，题目数为 total-1
  const prog = card.querySelector('.clarify-prog');
  if(prog) prog.textContent = (i >= n) ? '补充说明（选填）' : `第 ${i + 1} / ${n} 题`;
  const bar = card.querySelector('.clarify-prog-bar > i');
  if(bar) bar.style.width = Math.round((i + 1) / total * 100) + '%';
  card.querySelectorAll('.clarify-dot').forEach((d, di)=>{
    d.classList.toggle('on', di === i);
    d.classList.toggle('done', di < i || (di < n && _clarifyStepAnswered(steps[di])));
  });
  const prev = card.querySelector('.cq-prev');
  const next = card.querySelector('.cq-next');
  const send = card.querySelector('.cq-send');
  if(prev) prev.style.visibility = (i === 0) ? 'hidden' : 'visible';
  if(next) next.style.display = (i >= total - 1) ? 'none' : '';
  if(send) send.style.display = (i >= total - 1) ? '' : 'none';
  // 2026-09-29：澄清步骤切换属内容高度变化（切换题目时卡片高度可能变），
  //   改为贴底才跟随 —— 用户在读上文时不被拽回；读题时（在底部）仍自动跟随。
  stickBottom();
}
// 选中「其他 / 自定义」才展开该题输入框（默认不展示）
function clarifyToggleCustom(radio){
  const step = radio.closest('.clarify-step');
  const card = radio.closest('.clarify-ask-card');
  const box = step ? step.querySelector('.cq-custom-box') : null;
  const show = (radio.value === '__custom__') && radio.checked;
  if(box){
    box.style.display = show ? '' : 'none';
    if(show){
      const inp = box.querySelector('.cq-custom');
      if(inp) setTimeout(()=>{ try{ inp.focus(); }catch(e){} }, 30);
    } else {
      const inp = box.querySelector('.cq-custom');
      if(inp) inp.value = '';   // 取消「其他」时清掉残留，避免误当成答案提交
    }
  }
  // 同步进度圆点（已答/未答）
  if(card) clarifyGo(card, parseInt(card.dataset.step || '0', 10));
}
function renderClarifyAsk(ev, host){
  // 2026-09-29（用户五轮反馈2）：确认卡不再整卡塞进会话流（此前"文字上下空旷区域太多"
  //  且常驻流中把输出顶得很长）。流内只留**一行指引**，可作答的紧凑卡挂在输入框上方
  //  （updateClarifyHint 已随 setPendingClarify 渲染，此处不重复渲染）。
  const aiBox = document.getElementById('stream-ai');
  const bodyEl = host || (aiBox ? aiBox.querySelector('.body') : null);
  if(!bodyEl) return;
  const qs = ev.questions || [];
  if(!qs.length) return;
  if(bodyEl.querySelector('.clarify-inline-note')) return;
  uxTrack('clarify_shown');   // §11 埋点：澄清命中率分母（去重后才计，同卡不重复计数）
  const note = document.createElement('div');
  note.className = 'clarify-inline-note';
  note.innerHTML = `❓ AI 发起了 <b>${qs.length}</b> 项确认（${esc(String(ev.title || '需要确认建模信息')).replace(/❓\s*/,'')}）—— 请在<b>输入框上方</b>的确认卡中作答，或在输入框直接补充。`;
  bodyEl.appendChild(note);
  stickBottom();
}
// 提交澄清答案 → 构造续答文本 → 作为新消息发送（走正常流式续答）
async function clarifyAnswerSend(){
  // 2026-09-25：优先取流式卡；没有则取历史消息还原的卡（刷新后作答路径）
  const card = document.getElementById('clarify-ask') || document.querySelector('.clarify-ask-card');
  if(!card) return;
  const answers = [];
  // 2026-09-28：选了「其他 / 自定义」却没填内容 → 定位到该题要求补填（此前会被静默丢弃，
  //   用户点了提交却什么都没提交，AI 继续追问 → 死循环感）
  let pendingIdx = -1;
  card.querySelectorAll('.clarify-q').forEach((qEl, qi)=>{
    const custom = qEl.querySelector('.cq-custom');
    const qid = custom ? custom.dataset.qid : (qEl.dataset.qid || '');
    const typed = ((custom && custom.value) || '').trim();
    if(typed){ answers.push({question_id: qid, value: typed}); return; }
    const sel = qEl.querySelector('input[type=radio]:checked');
    if(sel && sel.value === '__custom__'){ if(pendingIdx < 0) pendingIdx = qi; return; }
    if(sel && sel.value) answers.push({question_id: qid, value: sel.value});
  });
  const noteEl = card.querySelector('.cq-note');
  const note = ((noteEl && noteEl.value) || '').trim();
  if(pendingIdx >= 0){
    clarifyGo(card, pendingIdx);
    toast(`第 ${pendingIdx + 1} 题选了「其他 / 自定义」，请先填写具体内容（或改选其它选项）`);
    return;
  }
  if(!answers.length && !note){ toast('请至少选择一个选项，或在「补充说明」里写下你的答复'); return; }
  const btn = card.querySelector('.cq-send');
  if(btn){ btn.disabled = true; btn.textContent = '提交中…'; }
  try{
    const r = await api('/api/conversations/' + currentConvId + '/clarify-answer', {method:'POST', body:JSON.stringify({answers, note})});
    if(r && r.error){ toast(r.error); if(btn){ btn.disabled=false; btn.textContent='✉ 发送补充信息'; } return; }
    // 2026-09-29（五轮反馈2）：卡已挂 dock，setPendingClarify(null) 会直接撤卡 → 反馈走 toast
    uxTrack('clarify_answered');   // §11 埋点：澄清命中率分子
    toast('✓ 已提交，正在继续…');
    setPendingClarify(null);   // 2026-09-25：挂起已由后端清空 → 前端同步（撤掉输入框上方确认卡）
    // ★ 2026-10-16 Q2：在原输出盒内续接，不新起一轮（不再走 sendResume 新建气泡）
    // ★ 2026-10-17 Q1：resume_of_user_msg_id/append 转呈给 /chat/stream —— DB 层追加进
    //   触发本轮澄清的 user 消息（一轮 = 一条 user 消息），刷新后历史与直播一致。
    // ★ 2026-10-17 反馈1：answerText = 答案摘要 → 确认环节标记「✓ 已确认 · <答案>」。
    const _ansSummary = (answers.map(a=>a.value).join('；') || note || '').trim();
    _continueInSameBox(card, r.resume_text || '【已回答澄清】请继续', {
      user_msg_id: r.resume_of_user_msg_id || 0,
      append: r.append_text || '',
    }, _ansSummary);
  }catch(e){ toast('提交失败：' + (e.message||'')); if(btn){ btn.disabled=false; btn.textContent='✉ 发送补充信息'; } }
}
// 跳过澄清：按现有信息继续（含澄清标记，agent 侧不再提问，防循环）
async function clarifySkipSend(){
  const card = document.getElementById('clarify-ask') || document.querySelector('.clarify-ask-card');
  if(!card) return;
  // 2026-09-29（五轮反馈2）：卡已挂 dock，setPendingClarify(null) 会直接撤卡 → 反馈走 toast
  uxTrack('clarify_skipped');   // §11 埋点：跳过不算命中（区别于 answered）
  toast('已跳过澄清，按现有信息继续…');
  setPendingClarify(null);
  // ★ 2026-10-17：跳过也收口到 /clarify-answer（{skip:true}）——
  //   ① **清 pending_clarify**：此前跳过不走该接口 ⇒ 挂起永不清除，刷新后确认卡复活、
  //      下一条用户消息被当成"澄清补充"答进旧轮次（本地复现过）；
  //   ② 取 resume_of_user_msg_id/append ⇒ 与作答同口径单轮化（不新起 user 轮次）。
  let _text = '【澄清补充】用户选择跳过澄清，请按现有信息直接继续执行，不要再次提问。';
  let _resumeOf = null;
  try{
    const r = await api('/api/conversations/' + currentConvId + '/clarify-answer',
                        {method:'POST', body:JSON.stringify({skip:true})});
    if(r && r.resume_text){
      _text = r.resume_text;
      _resumeOf = {user_msg_id: r.resume_of_user_msg_id || 0, append: r.append_text || ''};
    }
  }catch(e){ /* 接口异常不阻断续答：用本地兜底文案直接跑（退回旧的"不清挂起"行为） */ }
  // ★ 2026-10-16 Q2：在原输出盒内续接，不新起一轮
  // ★ 2026-10-17 反馈1：确认环节标记「✓ 已确认 · 已跳过，按现有信息继续」
  _continueInSameBox(card, _text, _resumeOf, '已跳过，按现有信息继续');
}
// 续答流式请求（复用 chat/stream；user 消息显示简短摘要，完整补充见澄清卡）
async function sendResume(text){
  if(!currentConvId || !text) return;
  // ★ 2026-10-16（米爸决策 R1）：续答同样必须过主 Agent 闸。
  //   澄清续答是"同一会话的下一轮"，理应继承同一主 Agent；若下拉因刷新/切标签丢失，
  //   这里拦下来并提示，而不是静默用空 team 发出去（那正是事故 9372 的形态）。
  if(!requireMainAgent()) return;
  if(_streamAbort) _streamAbort.abort();
  const myAbort = new AbortController();
  _streamAbort = myAbort;
  _streaming = true; _stoppedManually = false;
  showStopBtn(true);
  const area = document.getElementById('chat-area');
  area.innerHTML += renderMessage({role:'user', content:'📎 已补充建模信息，请继续'});
  const aiBox = document.createElement('div');
  aiBox.className = 'msg ai';
  aiBox.id = 'stream-ai';
  aiBox.dataset.convId = String(currentConvId);   // 2026-09-29：流式现场归属会话（与 sendChat 同步，切会话寄存/挂回依赖此标记）
  aiBox.innerHTML = `<span class="who">AI</span><div class="msg-inner"><div class="proc" id="proc-box"></div><div class="body streaming"><span class="typing"></span></div></div>`;
  area.appendChild(aiBox);
  scrollChatToBottom();
  _bindStickDetach();   // 2026-09-29：绑定"上滑即脱离跟读"（幂等，见 03-chat.js）
  const _cs = document.getElementById('chat-status'); if(_cs) _cs.textContent = '正在继续执行…';
  resetPipeline();
  try{
    // P0-5：改走 streamHeaders()（01-core.js）——原先此处只带 Content-Type，连 X-User-Id 都没有，
    // 更不会有 X-Session-Token；enforce_login 一开，这条续答路径直接 401。
    // ★ 2026-10-16（米爸报「MCP 查工程列表无法返回」· 会话 9372 实证）：
    //   **必须带上 team / skill_name**。改前本请求体只有 {message, attachments, branch}，
    //   用户在 AI 会话页选的主 Agent（quick-team）在**澄清续答这一步被静默丢弃**
    //   ⇒ 后端失去 team 兜底，意图识别重新自由发挥
    //   ⇒ 实测：第一轮正确走「智源对接agent」（msg 4041），澄清后续答掉回
    //     「通用问答Agent」（msg 4045）⇒ 该 Agent 没绑 MCP ⇒ 工程列表查询必然失败。
    //   与 sendChat 同口径：执行主体唯一由 quick-team 承载，任何续答/改选路径都不得丢。
    const resp = await fetch(`/api/conversations/${currentConvId}/chat/stream`, {
      method:'POST', signal: myAbort.signal,
      headers: streamHeaders(),
      body: JSON.stringify({
        message:text, attachments:[], branch:getCurrentBranch(),
        team: document.getElementById('quick-team')?.value || '',
        skill_name: document.getElementById('quick-skill')?.value || '',
      })});
    // ★ H-1：404（会话不存在/登录态失效）给可操作文案 —— 与 12-chatsend 同口径。
    //   场景：服务重启后 session 失效 ⇒ B1-9 归属校验 404 ⇒ 笼统"调用失败"误导用户。
    if(!resp.ok || !resp.body){
      let _detail = '';
      try{ _detail = (await resp.json()).error || ''; }catch(e){}
      if(resp.status === 404){
        throw new Error('会话不存在或当前账号无权访问——请确认已登录正确账号后刷新页面'
                        + (_detail ? '［' + _detail + '］' : ''));
      }
      throw new Error('HTTP ' + resp.status + (_detail ? '：' + _detail : ''));
    }
    const reader = resp.body.getReader();
    const decoder = new TextDecoder();
    let buf = '';
    while(true){
      const {done, value} = await reader.read();
      if(done) break;
      buf += decoder.decode(value, {stream:true});
      let idx;
      while((idx = buf.indexOf('\n\n')) !== -1){
        handleSSE(buf.slice(0, idx));
        buf = buf.slice(idx+2);
      }
    }
    _forceFlushTokens();   // P0-3：流结束前清空合帧缓冲（含中断路径），防末帧丢失
    stickBottom();         // 2026-09-29：贴底才跟随（用户上滑阅读时不拽回）
    showStopBtn(false);
    _streaming = false;
    if(_streamAbort === myAbort) _streamAbort = null;
  }catch(e){
    _forceFlushTokens();
    showStopBtn(false);
    _streaming = false;
    if(_streamAbort === myAbort) _streamAbort = null;
    if(e && e.name === 'AbortError'){ finalizeStopped(aiBox); return; }
    const bodyEl = aiBox.querySelector('.body');
    // 2026-09-29（用户五轮反馈4）：网络错误不再整体覆盖 body，保留已生成内容 + 追加错误条 + 固化落库
    const _typ = bodyEl ? bodyEl.querySelector('.typing') : null; if(_typ) _typ.remove();
    if(bodyEl) bodyEl.classList.remove('streaming');
    if(typeof commitPartialStream === 'function') commitPartialStream(aiBox);
    if(typeof procMarkStopped === 'function') procMarkStopped();
    const errNote = document.createElement('div');
    errNote.style.cssText = 'margin-top:8px;';
    // 2026-09-29（用户三轮反馈）：失败横条补"系统现状 + 下一步"
    errNote.innerHTML = `<div style="color:var(--red);font-size:12.5px;">调用失败：${esc(e.message)}</div>`
      + `<div style="color:var(--mut);font-size:12px;margin-top:4px;line-height:1.6;">`
      + `本次执行已终止，不再有后台任务在跑。上方已生成内容与执行轨迹<b>已保留</b>；`
      + `确认原因（如网络波动）后，<b>直接重新发送消息</b>即可从头执行。</div>`;
    if(bodyEl) bodyEl.appendChild(errNote);
    const _cs2 = document.getElementById('chat-status'); if(_cs2) _cs2.textContent = '调用失败';
  }
}

// ── 快捷引用标签（V3：# 前缀插入知识库标签）──

// ══════════════════════════════════════════════════════════════════════════
// 2026-09-25 新增：①「待澄清」提示条（给用户明确的输入入口）
//                ②「🔍 执行详情」面板（把 Agent/技能/工具/思考/结果汇到一处查看）
// ══════════════════════════════════════════════════════════════════════════

// ── ⓪ AI 活动状态栏：让"AI 正在做什么"真正可见 ──
//  背景（2026-09-25 实测）：`#chat-status` / `#chat-conv-status` 这两个 id 在 index.html 里
//  **根本不存在**，而 03/11/12/13 等模块十余处往它们写文本（"正在识别意图并调度 Agent…"、
//  "已停止生成"、"调用失败"、意图置信度…）→ 全是空操作，对标 Codex/Claude Code 的实时状态行缺失。
//  修法：index.html 补真实元素 + 这里观察文本自动显隐（**不改动十余处既有写入点**，一处收口）。
function initChatStatusBar(){
  const el = document.getElementById('chat-status');
  const el2 = document.getElementById('chat-conv-status');
  const bar = document.getElementById('chat-status-bar');
  if(!el || !bar) return;
  const sync = ()=>{
    const t1 = (el.textContent || '').trim();
    const t2 = el2 ? (el2.textContent || '').trim() : '';
    bar.style.display = (t1 || t2) ? '' : 'none';
    // ⚠️ _streaming 定义在 12-chatsend.js（加载晚于本模块）：用 try 包住，
    //    避免 readyState 非 loading 时本模块立即执行、读到 TDZ 抛 ReferenceError
    let busy = false;
    try{ busy = (typeof _streaming !== 'undefined') && !!_streaming; }catch(e){ busy = false; }
    bar.classList.toggle('busy', busy);
    if(el2) el2.style.display = t2 ? '' : 'none';
  };
  new MutationObserver(sync).observe(el, {childList:true, characterData:true, subtree:true});
  if(el2) new MutationObserver(sync).observe(el2, {childList:true, characterData:true, subtree:true});
  sync();
}
if(document.readyState === 'loading') document.addEventListener('DOMContentLoaded', initChatStatusBar);
else initChatStatusBar();

// ── ① 待澄清状态：登记/撤销 + 输入框上方的「确认卡」──
//  为什么需要：澄清卡在被流式重建后会出现、刷新后又只读；而用户在**主输入框**打字时
//  既不知道"AI 正在等我确认"，也不清楚打进去算不算答复。这里把状态显式化：
//  pending 非空 → 提示条出现，且 sendChat 会把输入内容当作澄清补充走 clarify-answer。
//  2026-09-29（用户五轮反馈2）：确认卡**不再常驻会话输出流** —— 改挂输入框上方与输入框
//  衔接（dock 卡），并整体紧凑化。流内只留一行指引（renderClarifyAsk），交互集中在 dock 卡。
function setPendingClarify(p){
  window._pendingClarify = (p && (p.questions || []).length) ? p : null;
  updateClarifyHint();
}
function updateClarifyHint(){
  const dock = document.getElementById('chat-input-dock');
  if(!dock) return;
  let card = document.getElementById('clarify-ask');
  const oldBar = document.getElementById('clarify-hint');
  if(oldBar) oldBar.remove();   // 旧提示条被 dock 卡取代（一次性清理）
  const p = window._pendingClarify;
  if(!p){
    if(card) card.remove();
    return;
  }
  const qs = p.questions || [];
  const n = qs.length;
  // 已有同规模的卡 → 不重建（防重复事件把用户已选的选项抹掉）
  if(card && card.dataset.qcount === String(n)) { clarifyGo(card, parseInt(card.dataset.step||'0',10)); return; }
  if(!card){
    card = document.createElement('div');
    card.id = 'clarify-ask';
    card.className = 'clarify-ask-card dock';
    card.dataset.qcount = String(n);
    dock.insertBefore(card, dock.firstChild);
  }
  card.dataset.qcount = String(n);
  card.innerHTML = clarifyCardInnerHtml(qs, p.title);
  clarifyGo(card, 0);
}
// ── ② 执行详情面板：从该条 AI 消息已持久化的执行过程块还原结构化视图 ──
//  数据来源：消息内的 .proc 块（在线=实时时间线，历史=card_data.exec 还原），
//  因此**刷新后依然可查**，无需新增接口/新表。
// 工具结果一行摘要（截断 + 去换行）：**流式与刷新两条渲染路径共用**（见 AGENTS.md 坑 22）
function _toolSumm(s, n){
  const t = String(s == null ? '' : s).replace(/\s+/g, ' ').trim();
  return t.length > (n || 60) ? t.slice(0, n || 60) + '…' : t;
}
function _procDetailBtn(){
  return `<span class="proc-x" onclick="event.stopPropagation();openExecDetail(this)" title="查看本次执行详情（Agent / 技能 / 工具 / 思考 / 结果）">🔍 详情</span>`;
}
function _execCollect(msgEl){
  const out = {meta: [], stages: [], agents: [], skills: [], tools: [], thinking: [], plans: [], others: [], card: null};
  if(!msgEl) return out;
  // 2026-09-25：优先用**落库的原始 card_data**（renderMessage 时已按消息 id 缓存）。
  // 只从 DOM 刮会漏字段：技能命中/意图/来源/置信度/provider/是否 Mock 都在 card_data 里，
  // 而 exec 只含 reasoning/agent/tools(/subtasks) —— 实测真实一轮 skill_hits=1 却显示技能 0。
  const mid = msgEl.dataset ? msgEl.dataset.mid : null;
  if(mid && window._msgCardCache && window._msgCardCache[mid]) out.card = window._msgCardCache[mid];
  const sum = msgEl.querySelector('.hist-proc .proc-summary, .proc .proc-summary');
  if(sum) out.meta.push(sum.textContent.replace(/▾|🔍 详情/g, '').trim());
  // 同时覆盖两种历史形状：process_html 路径包在 .proc 内；card_data.exec 还原路径直接是 .hist-proc。
  // 此前只写 `.proc .proc-block` → 刷新后还原的执行块**一个都取不到**，面板静默不打开（实测缺口）。
  msgEl.querySelectorAll('.proc-block').forEach(blk => {
    const titleEl = blk.querySelector('.proc-title');
    const title = titleEl ? (titleEl.textContent || '').trim() : '';
    const statusEl = blk.querySelector('.st');
    const status = statusEl ? (statusEl.textContent || '').trim() : '';
    const elapsedEl = blk.querySelector('.tool-elapsed');
    const elapsed = elapsedEl ? (elapsedEl.textContent || '').trim() : '';
    const bodyEl = blk.querySelector('.proc-body');
    const body = bodyEl ? bodyEl.innerHTML : '';
    const item = {title, status, elapsed, body};
    if(blk.classList.contains('thinking')) out.thinking.push(item);
    else if(blk.classList.contains('tool')) out.tools.push(item);
    else if(blk.classList.contains('skill')) out.skills.push(item);
    else if(blk.classList.contains('agent')) out.agents.push(item);
    else if(blk.classList.contains('orchestrate')) out.plans.push(item);
    else if(blk.classList.contains('stage')) out.stages.push(item);
    else out.others.push(item);
  });
  return out;
}
function openExecDetail(el){
  const msgEl = el ? el.closest('.msg') : document.querySelector('#chat-area .msg.ai:last-of-type');
  const d = _execCollect(msgEl);
  const total = d.stages.length + d.agents.length + d.skills.length + d.tools.length
              + d.plans.length + d.thinking.length + d.others.length;
  // ★ B4-7（2026-10-14 真流量抓到）：原逻辑 `if(!total) return`，导致
  //   **模板复用路径的面板永远打不开** —— 该路径只 yield 一对 agent 占位事件，
  //   `total` 基本为 0 ⇒ 早退 ⇒ 用户点「执行」只看到一个 toast，
  //   **而 card_data 里恰恰有最该让他看到的东西**（capability_scope：
  //   「本次未执行子任务 / 结构化能力未应用」）。
  //   ⇒ 这是「用户看不见能力口径」的**直接原因**：不是没渲染，是压根没进渲染。
  //   修法：`total` 为 0 时**只要 card_data 有实质信息就仍然渲染**
  //   （capability_scope / orchestrated / 校验结果都算），
  //   只有连 card_data 都空才早退。
  const cd0 = d.card || {};
  const hasCardInfo = !!(cd0.capability_scope || cd0.orchestrated
                      || cd0.intent || cd0.provider || cd0.skill_hits);
  if(!total && !hasCardInfo){
    toast('本条回复没有可展示的执行过程（可能是直接问答或历史数据较早）');
    return;
  }
  const failN = d.tools.filter(t=>/✗|失败|error/i.test(t.status)).length;
  // 2026-09-25：以**落库 card_data** 为准补齐"调用与模型"一栏（技能/意图/来源/置信度/模型/Mock/HIL）。
  // 这些字段 exec 里没有，只从 DOM 刮必然漏（实测真实一轮 skill_hits=1 显示为 0）。
  const cd = d.card || {};
  const sk = (cd.skill_hits || []).length;
  const metaRows = [
    ['意图', cd.intent ? `${cd.intent}${cd.intent_confidence != null ? `（置信度 ${Math.round((cd.intent_confidence||0)*100)}%）` : ''}` : ''],
    ['智能体', cd.agent || d.agents.map(a=>a.title.replace('子智能体：','')).join('、')],
    ['技能命中', sk ? `${sk} 个` : '无'],
    ['检索来源', cd.source ? `${cd.source}${cd.graph_count || cd.vector_count ? `（图谱 ${cd.graph_count||0} / 向量 ${cd.vector_count||0}）` : ''}` : ''],
    ['模型', cd.provider ? `${cd.provider}${cd.used_mock ? '（Mock 回落）' : ''}` : ''],
    ['HIL 等级', cd.hil_level != null ? String(cd.hil_level) : ''],
    ['引用来源', (cd.citations || []).length ? `${(cd.citations||[]).length} 条` : ''],
  ].filter(r => r[1]);
  // ★ B4-7（2026-10-14）：渲染 card_data.capability_scope。
  //   后端 B4-2 已把「本次结构化能力有没有生效」落库（template_reuse / subtasks_executed /
  //   structure_checks_applied / conflict_verdict），但**前端从未消费它** ——
  //   实测：`grep capability_scope static/js/` 零命中，而真流量下命中已发布流程模板时
  //   该字段**确实存在** ⇒ 「后端做了、前端不显示，用户看不出这次能力没生效」。
  //   ⚠️ 这与 MEMORY 里「静态 grep 到 ≠ 用户看得见」同族，这次方向相反：
  //   **落库了 ≠ 用户看得见**。
  const cs = cd.capability_scope || null;
  let csHtml = '';
  if(cs && cs.mode){
    const applied = cs.structure_checks_applied;
    const badge = applied
      ? '<b style="color:#0a7">已应用</b>'
      : '<b style="color:#c60">未应用</b>';
    const rows = [
      ['本次模式', cs.mode === 'template_reuse' ? '沉淀流程模板复用' : '子任务实跑'],
      ['子任务', cs.subtasks_executed ? '已执行' : '<b style="color:#c60">未执行</b>'],
      ['结论分档 / 冲突检测 / 交付物结构校验', badge],
    ];
    if(cs.conflict_verdict){
      const vmap = { checkable:'已检查（无冲突）', 'no-data':'无可判数据（非"无冲突"）',
                     insufficient:'证据不足', skipped:'本路径不适用' };
      rows.push(['冲突检测口径', vmap[cs.conflict_verdict] || cs.conflict_verdict]);
    }
    csHtml = `<div class="xd-sec"><div class="xd-h">⚠️ 本次结构化能力口径</div>
      <div class="xd-meta">${rows.map(r=>`<div class="xd-mr"><span>${r[0]}</span><b>${r[1]}</b></div>`).join('')}</div>
      ${cs.note?`<div class="xd-tip">${esc(cs.note)}</div>`:''}</div>`;
  }
  const sec = (icon, name, arr, cls) => !arr.length ? '' :
    `<div class="xd-sec"><div class="xd-h">${icon} ${name}<span class="xd-n">${arr.length}</span></div>
      ${arr.map(t=>`<div class="xd-item ${cls}">
        <div class="xd-t"><b>${esc(t.title)}</b>${t.elapsed?`<span class="xd-e">${esc(t.elapsed)}</span>`:''}${t.status?`<span class="xd-s">${esc(t.status)}</span>`:''}</div>
        ${t.body?`<div class="xd-b">${t.body}</div>`:''}</div>`).join('')}</div>`;
  const html = `
    <div class="xd-ov">
      <div class="xd-ov-row"><span>执行概览</span><b>${esc(d.meta.join(' · ') || (total + ' 个环节'))}</b></div>
      <div class="xd-kv">
        <span>工具调用 <b>${d.tools.length}</b>${failN?`<i class="xd-bad">（${failN} 失败）</i>`:''}</span>
        <span>技能 <b>${sk || d.skills.length}</b></span>
        <span>子智能体 <b>${d.agents.length || (cd.agent?1:0)}</b></span>
        <span>阶段 <b>${d.stages.length}</b></span>
      </div>
      ${metaRows.length?`<div class="xd-meta">${metaRows.map(r=>`<div class="xd-mr"><span>${r[0]}</span><b>${esc(String(r[1]))}</b></div>`).join('')}</div>`:''}
      <div class="xd-tip">数据来自本条回复已落库的 card_data / exec（刷新后仍可查看）。跨会话/跨时间的统计请在「运行监控中心」「审计日志」查看。</div>
    </div>
    ${csHtml}
    ${(!d.agents.length && cd.agent)?sec('🤖','子智能体',[{title:'子智能体：'+cd.agent,status:'✓ 已完成',body:''}],'agent'):''}
    ${sec('🤖','子智能体', d.agents, 'agent')}
    ${sec('🧩','技能注入', d.skills, 'skill')}
    ${sec('📋','任务计划/子任务', d.plans, 'plan')}
    ${sec('🛠','工具调用', d.tools, 'tool')}
    ${sec('💭','LLM 思考', d.thinking, 'think')}
    ${sec('🔍','阶段', d.stages, 'stage')}
    ${sec('•','其它环节', d.others, 'other')}
    <div class="form-actions" style="justify-content:flex-start;gap:8px;">
      <button class="btn sm ghost" onclick="copyExecDetail()">📋 复制为 Markdown</button>
    </div>`;
  openPanel('🔍 执行详情', html);
  window._execLast = d;
}
function copyExecDetail(){
  const d = window._execLast;
  if(!d){ toast('无可复制内容'); return; }
  const L = [];
  if(d.meta.length) L.push('## 执行概览\n' + d.meta.join(' · '));
  const cd = d.card || {};
  const mv = [['意图', cd.intent], ['智能体', cd.agent],
              ['技能命中', (cd.skill_hits||[]).length ? `${(cd.skill_hits||[]).length} 个` : ''],
              ['检索来源', cd.source], ['模型', cd.provider ? `${cd.provider}${cd.used_mock?'（Mock 回落）':''}` : ''],
              ['HIL 等级', cd.hil_level]].filter(r=>r[1]!=null && r[1]!=='');
  if(mv.length) L.push('\n## 调用与模型\n' + mv.map(r=>`- ${r[0]}：${r[1]}`).join('\n'));
  const dump = (name, arr) => { if(arr.length){ L.push(`\n## ${name}`); arr.forEach(t=>{
    L.push(`- ${t.title}${t.status?' | '+t.status:''}${t.elapsed?' | '+t.elapsed:''}`); }); } };
  dump('子智能体', d.agents); dump('技能', d.skills); dump('任务计划', d.plans);
  dump('工具调用', d.tools); dump('阶段', d.stages); dump('其它', d.others);
  if(d.thinking.length){ L.push('\n## LLM 思考');
    d.thinking.forEach(t=>{ const div=document.createElement('div'); div.innerHTML=t.body||''; L.push(div.textContent||''); }); }
  const txt = L.join('\n');
  try{
    navigator.clipboard.writeText(txt).then(()=>toast('已复制执行详情'), ()=>fallbackCopy(txt));
  }catch(e){ fallbackCopy(txt); }
}
function fallbackCopy(txt){
  const ta = document.createElement('textarea');
  ta.value = txt; ta.style.position='fixed'; ta.style.left='-9999px';
  document.body.appendChild(ta); ta.select();
  try{ document.execCommand('copy'); toast('已复制执行详情'); }catch(e){ toast('复制失败，请手动选择'); }
  ta.remove();
}
