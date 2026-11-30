/* 渲染：Markdown / 表格 / 图表
 * 由 static/index.html 巨型 inline script 机械切分而来
 * 原行号 2300-2525  ·  全局作用域（非 module），内联 onclick 依赖全局函数名
 */
/* ★ 2026-11-18（米爸报「AI 输出放代码块就固定会有视图，这不合理」）：
   视图可用性判据 —— **所有视图的 nodes 与 edges 全为空 ⇒ 没有可用视图**。
   为什么不能只看 `Object.keys(views).length`：空壳视图（msg#7008 的 BDD/IBD
   都是 nodes=[] edges=[]）同样占用 key，会让前端声称「视图 2」。
   为什么放在 05（最先加载的渲染模块）：05 的 hasViews 决定**是否剥离正文围栏**，
   06 的 cardSysmlTabs 决定**是否渲染视图卡** —— 两处必须同一判据，否则会出现
   「正文被剥走、卡片又不渲染」⇒ 内容凭空消失。 */
function sysmlViewsUsable(cd){
  const sv = cd && cd.sysml_views;
  if(!sv || !sv.views) return false;
  const entries = Object.entries(sv.views);
  if(!entries.length) return false;
  return entries.some(([k, v]) => !!(v && ((v.nodes && v.nodes.length) || (v.edges && v.edges.length))));
}

function escMd(s){ return String(s==null?'':s).replace(/&/g,'&amp;').replace(/</g,'&lt;').replace(/>/g,'&gt;').replace(/"/g,'&quot;'); }
/* ★ 2026-11-15（米爸报「知识库检索 引用的片段 输出正文没有展示引用标识」的真根治）：
   从 citations 的 `anchor` 建「条款号 → 最小编号」索引（1-based，与 [n] 同序）。

   为什么必须做这一层（而不是继续加强提示词）：
     提示词已写成**硬性要求**（`_build_citation_rules` + 检索数据尾部的 `_citation_footer`
     都在说"凡写出条款号必须紧跟 [n]"），但真机 msg 6614 实测：
       正文 §5.2.5 出现 **20 次**、§x.y 合计 41 次，而 `[n]`（扣除摘要里的批量标注）**0 处**。
     原因不是"没要求到"，而是**结构化输出时模型天然写条款号**：
       JSON 的 `clause_ref` 是"放条款引用的字段"，语义上就该写
       `"ISO 29148:2011 §5.2.5 Unambiguous"`，让它在那儿拼 `[1]` 是反直觉的。
     ⇒ 结论：**这类事不该指望模型自觉**。锚点本来就已在 citations 里（后端算好的），
       前端直接用它在正文里把 `§x.y` 变成可点入口 —— 模型写多写少都能点。

   可靠性边界（刻意保守）：
     只链接**anchor 里真实存在**的条款号。模型自己写出来的、检索没命中过的号
     （msg 6614 里的 §5.2.6 / §5.2.7 / §5.2.8）**不链接** —— 因为我们没有它的片段，
     链过去只会打开空内容。这与 `source_anchor`「只说真话、不冒充」同一口径。 */
function _citeClauseIndex(cites){
  const idx = {};
  if(!cites || !cites.length) return idx;
  cites.forEach((c, k)=>{
    const m = String((c && c.anchor) || '').match(/§\s*(\d+(?:\.\d+){1,4})/);
    if(!m) return;
    // 同一条款可能对应多个片段（真机 msg 6614：[1][2][3][4] 的 anchor 全是 §5.2.5）
    // ⇒ 取**最小编号**，保证同一条款每次点开的都是同一份，不让用户看到编号乱跳。
    if(idx[m[1]] === undefined) idx[m[1]] = k + 1;
  });
  return idx;
}
/* ★ 2026-11-16（用户报「最新会话显示引用了 5 条，页面只找到 4 条，1,2,3,5，第 4 条没看到」）：
   **引用编号必须与"正文实际引用到的来源"一一对应，且连续无断号。**

   根因（node 跑真函数实测 msg 6674）：
     `citations` 是**检索命中**的 N 条（按 score 降序编号 1..N），而模型只引用其中
     一部分（该条 N=5，正文只标了 [1][2][3][5]）。原实现把 `[n]` 直接当 citations
     下标渲染、折叠区标题又用 `cites.length` ⇒ 「标题说 5 条」与「正文只 4 个编号」
     永久对不上，并且出现断号 [4]。

   这一层做「**引用视图**」，是纯函数（无副作用、可被门禁直接断言）：
     · 收集口径 = 正文 `[n]` 标记 ∪ 正文 `§x.y` 命中 anchor 的原编号
       （后者必须算 —— `§x.y` 会渲染成可点的 cite-sec，漏算会让它指向被裁掉的条目）；
     · 保留被引用到的来源，**按原编号升序**重编号 1..K
       （按原编号排序 = 保持 score 相关度顺序，用户看到的排序语义不变）；
     · K==N 时原样返回（不做无谓重排，历史消息渲染逐字节不变）；
     · 正文一个标记都没有 ⇒ 退回全量（此时没有编号可依据，裁掉会让
       「检索到了什么」彻底不可见 —— 与 msg 6614 那种"正文没标 [n]"的情况对应）。

   返回 {list, renum, k, n, trimmed}：
     list   引用视图后的 citations 子集（openCitation 用它，`data-i-1` 索引）
     renum  原编号(1-based) → 新编号(1-based)
     k/n    引用条数 / 本次检索条数（标题两个数都报，不掩盖检索面） */
function _citeView(cites, body){
  const n = (cites && cites.length) || 0;
  if(!n) return {list: [], renum: {}, k: 0, n: 0, trimmed: false};
  const txt = String(body || '');
  const want = [];                                   // 原编号（1-based）
  const add = x => { if(x >= 1 && x <= n && want.indexOf(x) < 0) want.push(x); };
  let mm;
  const reN = /\[(\d+(?:[,，]\s*\d+)*)\]/g;
  while((mm = reN.exec(txt))){
    mm[1].split(/[,，]\s*/).forEach(x => { const v = parseInt(x, 10); if(!isNaN(v)) add(v); });
  }
  // §x.y 命中的 anchor 原编号（_citeClauseIndex 返回的是 citations 的 1-based 下标）
  const _ci = _citeClauseIndex(cites);
  Object.keys(_ci).forEach(key => {
    const reS = new RegExp('§\\s*' + key.replace(/\./g, '\\.') + '(?![\\d.])');
    if(reS.test(txt)) add(_ci[key]);
  });
  if(!want.length){
    return {list: cites.slice(), renum: {}, k: n, n: n, trimmed: false};
  }
  want.sort((a, b) => a - b);                        // 保持原相关度顺序
  const renum = {};
  want.forEach((old, i) => { renum[old] = i + 1; });
  return {
    list: want.map(x => cites[x - 1]),
    renum: renum,
    k: want.length,
    n: n,
    trimmed: want.length < n,
  };
}
/* ★ 2026-11-16：引用替换（§ 条款号 + [n] 编号）的**单一真源**。

   为什么抽出来：`renderTable` 原先只用 `escMd` ⇒ 表格单元格里的 `§8.3.26.2 [1]`
   全是纯文本、点不动（实测 msg 6674：正文 8 个引用标记在表格内，用户"数"不到）。
   两套实现必然漂移，故 inlineMd 与 renderTable 共用这一处。

   契约：入参 `o` 是**已 escMd 过**的字符串（可含 `<code>`/`<a>` 标签），
   出参仍安全（只替换 § 与 [n] 两种模式，不引入 bold/italic）。
   顺序敏感：必须在 link 替换之后 —— 否则 `[x](url)` 的方括号会被 [n] 误伤。 */
function _citeSub(o, cites, renum){
  if(!cites || !cites.length) return o;
  // ① 条款号自动链接（先做：它不产生方括号数字，不会被 ② 误伤）
  if(cites && cites.length){
    const _ci = _citeClauseIndex(cites);
    const _keys = Object.keys(_ci);
    if(_keys.length){
      // 长的优先（§5.2.5 排在同前缀短号之前）；`(?![\d.])` 防部分匹配
      // —— 否则 `§5.2.55` 会被 `§5.2.5` 命中并留下一个孤零零的 `5`。
      _keys.sort((a,b)=>b.length-a.length);
      const _re = new RegExp('§\\s*(' + _keys.map(k=>k.replace(/\./g,'\\.')).join('|') + ')(?![\\d.])', 'g');
      o = o.replace(_re, (mm, key)=>{
        const n = _ci[key];
        // ⚠️⚠️ title 里**绝对不能出现 `[数字]`**（2026-11-15 实测踩坑）：
        //   § 替换先执行、[n] 替换后执行；若 title 写成 `…片段 [1]`，
        //   后面那条 `/\[(\d+...)\]/g` 会把 title 里的 `[1]` 也换成 `<sup>`，
        //   ⇒ HTML 变成 `title="…片段 <sup …>[1]</sup>"`，**标签被塞进属性里**，
        //   §5.2.5 直接点不动（门禁 A8 锁死这条）。
        //   编号信息用户点开就能看到，没必要塞在 tooltip 里。
        return `<sup class="cite cite-sec" data-i="${n}" onclick="openCitation(this)" title="查看该条款对应的来源片段">§${key}</sup>`;
      });
    }
  }
  // ② [n] / [n,m] 引用标注 → 可点击来源链接（需 message 附带 citations 数据）
  if(cites && cites.length){
    o = o.replace(/\[(\d+(?:[,，]\s*\d+)*)\]/g, (mm, idxs)=>{
      // ★ 2026-11-16：编号解析**只认一个口径**，避免两套范围判断打架。
      //   ⚠️ 第一版此处写成 `.filter(n=>n<=cites.length)` 再 map —— 但 `cites` 此时已是
      //      **视图后的 list（K 条）**，而 `[n]` 里写的是**原编号（1..N）**：
      //      真机 msg6674 的 `[5]` 因 5 > K=4 被误滤掉，R1 只剩 [1][2][3]（自测抓出）。
      //   现口径：有 renum 就以 renum 为准 —— 命中即映射为新编号；
      //   不在 renum 里 ⇒ 必是越界编号（renum 由同一份正文收集而来，
      //   正文里出现的合法编号不可能缺席）⇒ 丢弃，原样留成纯文本。
      //   我们手里没有越界编号的片段，链过去只会打开空内容 —— 与 §x.y 只链真 anchor 同口径。
      const _pickCite = n => (renum ? (renum[n] || 0) : ((n >= 1 && n <= cites.length) ? n : 0));
      const nums = idxs.split(/[,，]\s*/).map(n=>parseInt(n,10))
        .map(_pickCite)
        .filter(n=>n > 0);
      if(!nums.length) return mm;
      return nums.map(n=>`<sup class="cite" data-i="${n}" onclick="openCitation(this)" title="查看引用来源 [${n}]">[${n}]</sup>`).join('');
    });
  }
  return o;
}
function inlineMd(s, cites, renum){
  let o = escMd(s);
  o = o.replace(/`([^`]+)`/g, '<code class="md-ic">$1</code>');
  o = o.replace(/\[([^\]]+)\]\((https?:\/\/[^)\s]+)\)/g, '<a href="$2" target="_blank" rel="noopener">$1</a>');
  // 引用替换（§ 条款号 + [n] 编号）走单一真源，见 _citeSub
  o = _citeSub(o, cites, renum);
  o = o.replace(/\*\*([^*]+)\*\*/g, '<b>$1</b>');
  o = o.replace(/(^|[^*])\*([^*\n]+)\*(?!\*)/g, '$1<i>$2</i>');
  return o;
}
function renderMdLine(line, cites, renum){
  const t = line.trim();
  if(!t) return '';
  const hm = t.match(/^(#{1,6})\s+(.*)$/);
  if(hm){ const lv = Math.min(hm[1].length,4); return `<h${lv} class="md-h">${inlineMd(hm[2], cites, renum)}</h${lv}>`; }
  if(t.startsWith('>')){
    const qt = t.replace(/^>\s?/,'');
    // 提示块（GitHub Alerts 风格）：[!信息]/[!警告]/[!注意]/[!错误]/[!成功]
    const am = qt.match(/^\[!(INFO|NOTE|信息|注意|WARNING|警告|错误|DANGER|成功|SUCCESS)\]\s*(.*)$/i);
    if(am){
      const k = am[1].toUpperCase();
      const clsMap = {INFO:'qi',NOTE:'qi',信息:'qi',警告:'qw',注意:'qw',WARNING:'qw',错误:'qe',DANGER:'qe',成功:'qo',SUCCESS:'qo'};
      const icoMap = {INFO:'ℹ️',NOTE:'📝',信息:'ℹ️',注意:'📌',警告:'⚠️',WARNING:'⚠️',错误:'🚫',DANGER:'🚫',成功:'✅',SUCCESS:'✅'};
      return `<blockquote class="md-q ${clsMap[k]||''}"><b>${icoMap[k]||'ℹ️'} ${esc(am[1])}：</b>${inlineMd(am[2], cites, renum)}</blockquote>`;
    }
    return `<blockquote class="md-q">${inlineMd(qt, cites, renum)}</blockquote>`;
  }
  if(/^(-{3,}|\*{3,})$/.test(t)) return '<hr class="md-hr">';
  if(/^[-*•]\s+/.test(t)) return `<div class="md-li">• ${inlineMd(t.replace(/^[-*•]\s+/,''), cites, renum)}</div>`;
  if(/^\d+[.、)]\s+/.test(t)) return `<div class="md-li">${t.match(/^\d+/)[0]}. ${inlineMd(t.replace(/^\d+[.、)]\s+/,''), cites, renum)}</div>`;
  return `<p class="md-p">${inlineMd(t, cites, renum)}</p>`;
}
function _mdCells(line){ return line.trim().replace(/^\|/,'').replace(/\|$/,'').split('|').map(c=>c.trim()); }
// 2026-09-29（用户反馈）：移除表格下方「📊 柱状图」切换按钮——数字表格自动配图表入口
// 属于过度设计（多数工程表格的"数字列"是编号/严重程度，画柱状图毫无意义），预览页共用同一
// 渲染函数一并生效。svgBarChart / toggleMdChart / _findNumericColumn 已随之删除（无其他调用者）。
/* ★ 2026-11-16：cites/renum 可选 —— 传了就做 § 与 [n] 替换（与正文同一真源），
   不传保持原样（04-artifacts.js 的报告表格没有引用上下文，行为不变）。
   刻意**只**做引用替换：表格里的 bold/italic 仍按原样不渲染，
   避免"有的格子渲染有的不渲染"造成新的不一致。 */
function renderTable(rows, cites, renum){
  const cell = c => (cites && cites.length) ? _citeSub(escMd(c), cites, renum) : escMd(c);
  const head = rows[0]||[];
  const data = rows.slice(2).filter(r=>r.some(c=>c!==''));
  let t = '<div class="md-table-wrap"><table class="md-table"><thead><tr>'+head.map(c=>`<th>${cell(c)}</th>`).join('')+'</tr></thead><tbody>';
  t += data.map(r=>'<tr>'+r.map(c=>`<td>${cell(c)}</td>`).join('')+'</tr>').join('');
  t += '</tbody></table></div>';
  return t;
}
function renderMarkdown(text, cites, view){
  if(!text) return '';
  // ★ 2026-11-16：引用视图（只留有被引用的来源 + 连续重编号）。
  //   调用方（renderMessage）已算过就复用，避免同一份纯函数重复跑；
  //   没传则现算 —— 单测/其它入口直接调 renderMarkdown 也不会漏掉这一步。
  const _cv = view || _citeView(cites, text);
  cites = _cv.list;
  const _renum = _cv.renum;
  // V2.6 代码块折叠卡：默认展开（2026-10-27 用户要求；头部=语言+行数+复制，点击可收起）
  function _codeFold(lines){
    const lang = (lines[0]||'').match(/^```(\w+)/);
    const body = lines.slice(1, lines.length && /^```\s*$/.test(lines[lines.length-1]) ? -1 : undefined);
    const n = body.length;
    const langName = (lang&&lang[1])||'code';
    // 2026-09-16：mermaid 代码块 → 视图渲染（懒加载 mermaid 库）+ 源码切换，不再是纯文本
    if(langName === 'mermaid' && body.length <= 120){
      const mid = 'mmd-view-' + Math.floor(Math.random()*1e6);
      setTimeout(mermaidAutoRender, 400); setTimeout(mermaidAutoRender, 1500);
      return `<div class="code-fold open">`
        + `<div class="cf-head"><span class="cf-lang">mermaid 图</span>`
        + `<span class="cf-meta">${n} 行</span>`
        + `<span class="cf-act" onclick="event.stopPropagation();mermaidToggle(this)">🔀 视图/源码</span>`
        + `<span class="cf-act" onclick="event.stopPropagation();codeFoldCopy(this)">📋 复制</span></div>`
        + `<div class="mermaid-view" id="${mid}"><div style="padding:10px;font-size:12.5px;color:var(--mut);">Mermaid 视图渲染中…</div></div>`
        + `<pre class="md-code" style="display:none;"><code>${escMd(body.join('\n'))}</code></pre></div>`;
    }
    // ★ 2026-10-27（用户："输出的代码块需要支持展开/收起能力，默认展开"）：
    //   原实现**默认收起**（`.code-fold` 不带 open ⇒ `.md-code{display:none}`），
    //   用户要复制/阅读得先点一下，7 个代码块就是 7 次点击；且收起态只剩 29px 的头部，
    //   长代码完全看不见。
    //   现在默认 `open`：代码**默认完整可见**，点头部可收起 ——
    //   与 B5-8 的「最终输出不许收起来」同向（默认可见是底线，收起是用户主动选择）。
    //   高度仍受 `.md-code{max-height:340px;overflow:auto}` 约束 ⇒ 超长代码内滚，
    //   不会把页面拉长（这正是"可滑动查看完整内容"）。
    //   ★ 2026-11-03（米爸纠正）：**这条限制保持不变**。我一度把它删掉，理由是
    //   把「每一段 AI 正式内容输出不用滚动条」扩大到了代码块 —— 米爸明确否定：
    //   「代码块滚动条为什么去掉了，我有这条指令吗？」⇒ 已恢复。正文才是这次的范围。
    return `<div class="code-fold open">`
      + `<div class="cf-head" onclick="codeFoldToggle(this)" title="点击收起 / 展开"><span class="cf-lang">${escMd(langName)}</span>`
      + `<span class="cf-meta">${n} 行</span>`
      + `<span class="cf-act" onclick="event.stopPropagation();codeFoldCopy(this)">📋 复制</span>`
      + `<span class="chev">▾</span></div>`
      + `<pre class="md-code"><code>${escMd(body.join('\n'))}</code></pre></div>`;
  }
  /*★ B5-8（2026-10-14 米爸明确要求，撤销 B5-6/A-2）：**正文一律不折叠**。
   *
   * B5-6 我曾按"页面被撑太长"给正文加了 `body-fold` 折叠（24 行以上自动收起）。
   * 米爸验收时的原话：「**最终输出结果不要收起来，也不允许收起来**」。
   * ⇒ 已移除 `_wrapBodyFold` 的调用与 `.body-fold` 全部样式。
   *
   * 保留原样、**不动**的部分：
   *   · `_codeFold`（代码块折叠）—— 那是 2026-09-16 就有的既有行为，与本次无关；
   *     **2026-10-27 变更**：用户要求「代码块支持展开/收起，默认展开」⇒ 默认态由收起改为展开，
   *     与上面"正文不折叠"的纪律同向（默认可见是底线，收起只由用户主动触发）。
   *   · 引用来源折叠区（`cite-src-body`，`static/js/mods/05-markdown.js` 内）——
   *     它是**用户主动点开的抽屉**，不是"默认收起的正文"。
   *
   * ⚠️ 教训（与本仓既有教训同族）：我上一轮把"页面太长"当成**产品缺陷**直接加了折叠，
   *    却没问米爸"长输出你希望怎么处理"。**"能展开/收起"不是需求，"必须能一直看全"才是。**
   *    ⇒ 这类**改变用户可见信息默认状态**的改动，先问，不要自己决定。
   */
  const lines = String(text).replace(/\r\n/g,'\n').split('\n');
  let html='', i=0, inCode=false, codeBuf=[];
  while(i<lines.length){
    const line = lines[i];
    if(/^```/.test(line.trim())){
      if(!inCode){ inCode=true; codeBuf=[line]; }
      else { codeBuf.push(line); inCode=false; html += _codeFold(codeBuf); }
      i++; continue;
    }
    if(inCode){ codeBuf.push(line); i++; continue; }
    if(/^\s*\|/.test(line) && i+1<lines.length && /^\s*\|[\s:|-]+\|?\s*$/.test(lines[i+1]) && lines[i+1].includes('-')){
      const rows=[];
      while(i<lines.length && /^\s*\|/.test(lines[i])){ rows.push(_mdCells(lines[i])); i++; }
      if(rows.length>=2){ html += renderTable(rows, cites, _renum); continue; }
    }
    html += renderMdLine(line, cites, _renum);
    i++;
  }
  if(inCode) html += _codeFold(codeBuf);
  // B5-8：正文**不折叠**，原样返回（米爸明确要求「最终输出结果不要收起来」）
  return html;
}
/* ── 2026-09-16 Mermaid 视图渲染：```mermaid 代码块 → 平台内渲染成图（懒加载 mermaid 库）── */
let _mermaidLoading = false;
function ensureMermaid(cb){
  if(window.mermaid) return cb();
  if(_mermaidLoading){
    const t = setInterval(()=>{ if(window.mermaid){ clearInterval(t); cb(); } }, 200);
    setTimeout(()=>clearInterval(t), 15000);
    return;
  }
  _mermaidLoading = true;
  const s = document.createElement('script');
  s.src = '/static/lib/mermaid.min.js';
  s.onload = ()=>{ try{ window.mermaid.initialize({startOnLoad:false, securityLevel:'strict', theme:'neutral'}); }catch(e){} cb(); };
  s.onerror = ()=>{ _mermaidLoading = false; toast('Mermaid 库加载失败（/static/lib/mermaid.min.js）'); };
  document.head.appendChild(s);
}
function mermaidRenderInto(container, code){
  ensureMermaid(()=>{
    try{
      const id = 'mmd-' + Date.now() + '-' + Math.floor(Math.random()*1e4);
      const out = window.mermaid.render(id, code);
      if(out && typeof out.then === 'function'){          // mermaid v10：Promise<{svg}>
        out.then(r=>{ container.innerHTML = (r && r.svg) || r; })
           .catch(e=>{ container.innerHTML = '<div style="padding:8px;font-size:12.5px;color:var(--red);">Mermaid 渲染失败：'+escMd(e && e.message || e)+'</div>'; });
      } else {                                            // mermaid v8/9：同步返回 html/svg
        container.innerHTML = (out && out.svg) || out || '';
      }
    }catch(e){
      container.innerHTML = '<div style="padding:8px;font-size:12.5px;color:var(--red);">Mermaid 渲染失败：'+escMd(e && e.message || e)+'</div>';
    }
  });
}
function mermaidAutoRender(root){
  (root||document).querySelectorAll('.mermaid-view').forEach(v=>{
    if(v.dataset.rendered) return;
    const fold = v.closest('.code-fold');
    const pre = fold && fold.querySelector('pre.md-code code');
    const code = pre && pre.textContent.trim();
    if(!code) return;
    v.dataset.rendered = '1';
    mermaidRenderInto(v, code);
  });
}
function mermaidToggle(actEl){
  const fold = actEl.closest('.code-fold');
  if(!fold) return;
  const showingSrc = fold.classList.toggle('show-src');
  const view = fold.querySelector('.mermaid-view');
  const pre = fold.querySelector('pre.md-code');
  if(view) view.style.display = showingSrc ? 'none' : '';
  if(pre) pre.style.display = showingSrc ? '' : 'none';
  if(!showingSrc){ delete fold.querySelector('.mermaid-view').dataset.rendered; mermaidAutoRender(fold); }
}
// V2.6 代码折叠卡：展开/收起（非 mermaid 块沿用）
function codeFoldToggle(headEl){
  const fold = headEl.closest('.code-fold');
  if(!fold) return;
  const open = fold.classList.toggle('open');
  headEl.querySelector('.chev').textContent = open ? '▾' : '▸';
}
// V2.6 引用内容折叠区切换（条目点击走 openCitation 看 chunk 详情）
function citeSrcToggle(headEl){
  const body = headEl.parentElement ? headEl.parentElement.querySelector('.cite-src-body') : null;
  if(!body) return;
  const open = body.style.display !== 'none';
  body.style.display = open ? 'none' : 'block';
  const ch = headEl.querySelector('.chev');
  if(ch){ ch.style.transform = open ? '' : 'rotate(90deg)'; }
}
function codeFoldCopy(actEl){
  const code = actEl.closest('.code-fold')?.querySelector('.md-code code');
  if(!code) return;
  navigator.clipboard.writeText(code.textContent||'').then(()=>toast('代码已复制')).catch(()=>toast('复制失败'));
}

// ── 用户输入折叠（2026-10-28，用户反馈「输入内容多导致页面很长」）──────────────
// ★ 只折「用户输入」，**绝不折 AI 输出正文** —— 见 renderMessage 内的区分说明。
// 行数阈值：约 8 行（≈ 屏幕上一屏的 1/4，足够看出这轮问了什么）。
const USER_FOLD_LINES = 8;
// 折叠条上的字数提示（用户据此判断要不要展开）
function _raw_len_hint(s){
  const n = String(s||'').length;
  return n >= 1000 ? (n/1000).toFixed(1) + 'k' : String(n);
}
// 展开/收起用户输入
function toggleUserFold(btn){
  const bar = btn && btn.closest ? btn.closest('.uf-bar') : null;
  const box = bar ? bar.previousElementSibling : null;
  if(!box) return;
  const collapsed = box.classList.toggle('collapsed');
  const n = box.getAttribute('data-lines') || '';
  btn.textContent = collapsed
    ? `展开全部（共约 ${n} 行，${_raw_len_hint(box.textContent)} 字）`
    : '收起';
}

function renderMessage(m) {
  const cls = m.role==='user' ? 'u' : 'ai';
  const who = m.role==='user' ? '王' : 'AI';
  let cd = null;
  if(m.card_data) {
    try { cd = typeof m.card_data==='string' ? JSON.parse(m.card_data) : m.card_data; } catch(e){ cd = null; }
  }
  // AI 消息 → markdown 渲染（标题/表格/代码块/列表/图表）；user 消息保持原样（调用方已转义）
  // 问答可解释性：card_data.citations → 答案内 [n] 引用链接（按消息 id 缓存供 openCitation 跳转）
  let cites = (cd && Array.isArray(cd.citations)) ? cd.citations : [];
  // 建模输出（含 sysml_views）：正文剥离代码块（代码收敛到下方「代码/视图」整合卡 tab 内，聚焦同步查看）
  // ★ 2026-11-18：改用「至少一个视图有元素」判据 —— 空壳视图不再剥离正文
  const hasViews = sysmlViewsUsable(cd);
  const codeFound = (hasViews && m.role==='assistant') ? extractSysmlCode(m.content||'') : null;
  const bodySrc = codeFound ? stripFencedCode(m.content||'') : (m.content||'');
  /* ★ 2026-11-16：引用视图必须在**正文确定之后**算（要扫正文里的 [n]），
     并且 `_msgCites` 必须存**视图后的 list** —— `openCitation` 用 `data-i-1` 索引它，
     存原始 cites 会让新编号指向错误条目（视图第 4 条应打开原始第 5 条，不是原始第 4 条）。 */
  const _cv = (m.role==='assistant') ? _citeView(cites, bodySrc) : null;
  if(m.role==='assistant' && m.id && cites.length) {
    (window._msgCites = window._msgCites || {})[m.id] = _cv ? _cv.list : cites;
  }
  // ★ 2026-11-30（OCR high）：user 消息统一在这里转义。
  //   历史加载（03-chat renderMessagesChunked）传服务端原文，live-send（12-chatsend）
  //   此前传 esc(msg) 预转义 —— 两条路径口径不一致，历史里的 `<img onerror=...>` 会
  //   直接进 innerHTML。改为渲染层单点负责：原文一律 esc()，调用方不得预转义。
  const contentHtml = m.role==='assistant' ? renderMarkdown(bodySrc, cites, _cv)
                    : esc(bodySrc);
  let html = `<div class="msg ${cls}"${m.id?` id="msg-${m.id}" data-mid="${m.id}"`:''}><span class="who">${who}</span><div class="msg-inner">`;

  /* ★ 2026-10-28（用户反馈「用户输入内容较多，直接都展示出来，导致页面拉的很长，
        应该默认展示几行上下的收起来，支持展开查看」）：
     **只对「用户输入」折叠，绝不折 AI 输出正文。**
     这个区分是刻意的、有先例的 —— 本仓用户此前明确要求
     「最终输出结果不要收起来，也不允许收起来」，所以此处折叠范围严格限定
     `m.role==='user'`。若将来要给 AI 输出加折叠，那是**另一条需求**，须先经确认。

     判据：按**估算行数**而非字符数决定是否折叠 —— 同样 300 字，
     有换行会占 20 行、无换行只占 4 行，按字符数会误折短消息。
     估算口径：显式换行数 + 每个「按容器宽度折行」的折算行数，取较大者。 */
  let _userFold = null;
  // ⚠️ `_raw` 必须在**块外**声明：折叠条拼接在 if 块之外引用它。
  //   第一版写在 if 块内 ⇒ ReferenceError: _raw is not defined
  //   ⇒ 所有用户消息渲染直接抛异常（门禁 verify_ux_four_fixes.js 抓到）。
  const _raw = String(bodySrc || '');
  if(m.role === 'user' && !m.__noFold){
    const _nl = (_raw.match(/\n/g) || []).length;
    // 用户气泡宽度有限（约 60 字符/行），按 60 折算软换行
    const _soft = Math.ceil(_raw.replace(/\n/g, '').length / 60);
    const _lines = Math.max(_nl + 1, _soft);
    if(_lines > USER_FOLD_LINES){
      _userFold = { lines: _lines };
    }
  }

  // ★ 2026-10-28（用户报「已完成环节卡片被移动到代码块上方了，之前是在最上方的」）：
  //   **顺序必须与流式一致** —— 直播时 DOM 是
  //     `<div class="proc"></div><div class="body streaming">`
  //   即「执行过程在上、正文在下」；而历史渲染此前是「正文先、proc 后」⇒ 同一份消息
  //   在"收口那一瞬"卡片会从上跳到下（或反之），刷新后又一种顺序。
  //   现在统一为 **先 proc（收口条 + 时间线）、后正文**：
  //     · 与直播同构 ⇒ 收口不跳位；
  //     · 也符合用户预期「最上方」。
  //   `procHtmlNow` 在正文之前先算出来（历史路径与流式快照都用它）。
  const _procHtmlNow = m.process_html
    ? `<div class="proc">${m.process_html}</div>`
    : ((cd && cd.exec) ? `<div class="proc">${procBlocksHtml(cd.exec, m.id)}</div>` : '');
  // card_data 按消息 id 缓存（「🔍 执行详情」面板据此读落库原始数据，与渲染顺序无关）
  if(m.id && cd) { (window._msgCardCache = window._msgCardCache || {})[m.id] = cd; }
  html += _procHtmlNow;              // ① 执行过程（最上方）
  html += `<div class="body" style="min-width:0;">`;   // ② 正文
  if(_userFold){
    // 折叠容器：默认只显示 USER_FOLD_LINES 行高度，点「展开」看全文
    html += `<div class="user-fold collapsed" id="uf-${escA(String(m.id||Math.random().toString(36).slice(2,8)))}"`
          + ` data-lines="${_userFold.lines}">${contentHtml}</div>`
          + `<div class="uf-bar"><button class="uf-btn" onclick="toggleUserFold(this)">`
          + `展开全部（共约 ${_userFold.lines} 行，${_raw_len_hint(_raw)} 字）</button></div>`;
  } else {
    html += contentHtml;
  }
  // V2.4 会话内执行过程：思考 → 子智能体 → 工具调用
  // ⚠️ 2026-10-28：**已上移到正文之前**（见 `_procHtmlNow`），此处**不得**再渲染一次
  //   —— 否则同一份执行过程会出现两遍（第一版改顺序时漏删，正是这种"两处各写一份"的坑）。
  if(m.process_html) { /* 已前置渲染 */ }
  else if(cd && cd.exec) { /* 已前置渲染 */ }
  // ★ 2026-10-17（米爸反馈1）：同轮澄清卡合并渲染 —— 由 03-chat.js 预处理挂到
  //   续答消息的 _clarify_prev 上（clarify 消息本身不再独立成气泡）。渲染为
  //   本消息流程时间线上的「确认环节」：问题清单 + 用户实际回答（card_data.answered，
  //   由 /clarify-answer 回写）+ 已继续执行标记。直播路径的同构块见
  //   11-pipeline.js 的 procAddClarifyGate。
  if(m.role==='assistant' && m._clarify_prev){
    const _cq = m._clarify_prev || {};
    let _ccd = {};
    try { _ccd = _cq.card_data ? (typeof _cq.card_data==='string' ? JSON.parse(_cq.card_data) : _cq.card_data) : {}; } catch(e){ _ccd = {}; }
    const _qs = (_ccd && _ccd.questions) || [];
    const _ans = _ccd && _ccd.answered;
    const _qHtml = _qs.map(q=>{
      const opts = (q.options||[]).map(o=>
        `<span style="display:inline-block;border:1px solid var(--line);border-radius:4px;padding:1px 8px;margin:2px 4px 2px 0;font-size:12px;background:#fff;">${esc(o)}</span>`).join('');
      return `<div style="margin-top:6px;"><div style="font-size:12.5px;"><b>${esc(q.question||'')}</b></div><div style="margin-top:3px;">${opts}</div></div>`;
    }).join('');
    let _ansHtml = '';
    if(_ans){
      if(_ans.skipped){
        _ansHtml = `<div style="margin-top:6px;font-size:12.5px;color:var(--mut);">已跳过确认，按现有信息继续执行</div>`;
      } else if((_ans.answers_detail||[]).length){
        const _parts = (_ans.answers_detail||[]).map(x=>{
          const _q = x.question ? esc(x.question)+' → ' : '';
          return _q + '<b>' + esc(x.value||'') + '</b>';
        });
        _ansHtml = `<div style="margin-top:6px;font-size:12.5px;">✓ 已回答：${_parts.join('；')}</div>`;
      } else if((_ans.answers||[]).length){
        _ansHtml = `<div style="margin-top:6px;font-size:12.5px;">✓ 已回答：<b>${esc((_ans.answers||[]).join('；'))}</b></div>`;
      }
    }
    html += `<div class="proc-block clarify done collapsed" data-depth="0">
      <div class="proc-head" onclick="toggleProc(this)" title="点击展开详情"><span>❓</span><span class="proc-title">等待用户确认${_ans?'<span class="proc-sub"> · ' + (_ans.skipped?'已跳过':'已回答') + '</span>':''}</span><span class="st ok" style="margin-left:auto;">✓ 已确认</span><span class="chev">▾</span></div>
      <div class="proc-body"><div style="font-size:12.5px;line-height:1.7;">${_qHtml}${_ansHtml}<div style="color:var(--mut);margin-top:6px;">已在原输出流程内继续执行（本卡为流程中的一个确认环节）</div></div></div>
    </div>`;
  }
  // body 容器已在上方按「是否折叠」分别拼接（含折叠条），此处不再重复开标签
  // V2.3 富输入：user 消息附件渲染（图片内联 / 文件链接）
  if(m.attachments) {
    let atts = [];
    try { atts = typeof m.attachments==='string' ? JSON.parse(m.attachments) : m.attachments; } catch(e){ atts = []; }
    if(atts.length) {
      // 2026-09-18：附件统一可点即预览源文件。
      // 此前：图片只是 target=_blank 打开原图、非图片仅展示文件名（完全无预览入口）。
      // 现统一走 openFilePreview：有 doc_id 走原件直出 /raw，纯图片/未入库附件走其落盘 url。
      html += '<div style="margin-top:8px;display:flex;flex-wrap:wrap;gap:6px;">' + atts.map(a=>{
        const _at = pvDataAttrs({doc_id:a.doc_id, filename:a.filename||'', url:a.url||''});
        const _tip = '点击预览源文件：' + esc(a.filename||'附件');
        if(a.is_image) return `<img src="${escA(a.url)}" alt="${escA(a.filename||'image')}"${_at} onclick="pvOpenFromEl(this)" title="${_tip}" style="max-width:160px;max-height:120px;border-radius:8px;border:1px solid var(--line);cursor:zoom-in;">`;
        return `<span class="attach-chip"${_at} onclick="pvOpenFromEl(this)" title="${_tip}" style="cursor:pointer;"><span class="an">📄 ${esc(a.filename||'附件')}</span></span>`;
      }).join('') + '</div>';
    }
  }
  if(cd) {
      // V2.6 参考来源折叠区：citations 存在即展示（不依赖正文 [n] 标注），点击条目打开 chunk 详情
      if(m.role==='assistant' && cites.length){
        // ★ 2026-11-16：列表只列**被正文引用到**的来源（与正文编号一一对应，连续 1..K）。
        //   标题同时报「引用 K 条 / 本次检索 N 条」—— 不把检索面藏起来，也不让两个数打架。
        const _clist = (_cv && _cv.list && _cv.list.length) ? _cv.list : cites;
        const items = _clist.map((c,i)=>`<div class="cite-row" data-i="${i+1}" onclick="openCitation(this)" style="cursor:pointer;padding:5px 8px;border-top:1px solid var(--line,#e5e8ee);font-size:12.5px;"
          onmouseover="this.style.background='#f4f8ff'" onmouseout="this.style.background=''">
          <b style="color:var(--blue-d,#3478f6);">[${i+1}]</b> ${esc(c.source_doc||'')}${c.section?` · ${esc(c.section)}`:''}
          <span style="color:var(--mut);font-size:12px;">· 相关度 ${c.score}${c.confidence_level?`（${esc(c.confidence_level)}）`:''}${c.reranked?' · LLM重排':''}</span>
          <div style="color:var(--mut);font-size:12px;margin-top:2px;overflow:hidden;text-overflow:ellipsis;white-space:nowrap;">${esc((c.content||'').slice(0,120))}</div>
        </div>`).join('');
        // 2026-10-16（米爸实测「引用卡上下方边距太大」·截图复现）：.msg .body 设了
        //   white-space:pre-wrap（为用户消息原样换行），该属性**可继承**——本卡容器是多行
        //   模板，缩进产生的两个 "\n+空格" 文本节点在 pre-wrap 下各自撑成一条可见空行
        //   （浏览器实测各 ~42px），把 30px 的卡撑到 113px。结构化卡片必须显式复位
        //   white-space:normal（同 app.css:294 .nr-inline / chat.css:245 .art-card 先例）。
        html += `<div style="margin-top:8px;border:1px solid var(--line,#e5e8ee);border-radius:8px;overflow:hidden;white-space:normal;">
          <div style="display:flex;align-items:center;gap:6px;padding:5px 10px;background:#fafbfc;font-size:12.5px;color:var(--mut);cursor:pointer;user-select:none;" onclick="citeSrcToggle(this)">
          <span class="chev" style="font-size:11.5px;">▸</span>📚 检索引用（${(_cv && _cv.trimmed) ? `引用 ${_cv.k} 条 / 本次检索 ${_cv.n} 条` : `${_clist.length} 条 chunk`}，回答中标注的来源；点击条目查看详情）</div>
          <div class="cite-src-body" style="display:none;max-height:280px;overflow:auto;background:#fff;">${items}</div></div>`;
      }
      if(cd.intent) {
        const hl = (cd.hil_level||'').toLowerCase();
        const hilBadge = cd.hil_level ? `<span class="hil ${hl.startsWith('l2')?'l2':hl.startsWith('l1')?'l1':'l0'}">HIL ${esc(cd.hil_level)}</span>` : '';
        const kb = (cd.kb_tags||[]).length ? ` ｜ 知识库：${cd.kb_tags.map(t=>'#'+esc(t)).join(' ')}` : '';
        // ★★ 2026-10-29（实测 conv 9751，排查时我自己都误读过一次）：
        //   `cd.confidence` 是**检索置信度**（retrieval.confidence），不是意图置信度；
        //   而意图置信度在 `cd.intent_confidence`。原实现把「置信度 x.xx」紧跟在
        //   「意图：xxx ｜ 来源：xxx」之后，读起来就是"意图置信度" ——
        //   实测该会话 cd.confidence=0.00 而真实意图置信度是 0.80（intent_samples 实证），
        //   于是界面显示「意图：knowledge_qa … 置信度 0.00」，与事实相反。
        //   修法：两个置信度**分别标注用途**，意图置信度单独渲染；检索置信度改名「检索置信度」。
        const iconf = (cd.intent_confidence != null) ? Number(cd.intent_confidence) : null;
        const rconf = (cd.confidence != null) ? Number(cd.confidence) : null;
        const intentPart = iconf != null
          ? ` 意图：${esc(cd.intent)}（意图置信 ${iconf.toFixed(2)}）`
          : ` 意图：${esc(cd.intent)}`;
        const retrPart = `来源：${esc(cd.source)}（图谱${cd.graph_count||0} / 向量${cd.vector_count||0}）`
          + (rconf != null ? ` 检索置信 ${rconf.toFixed(2)}` : '');
        html += `<div style="margin-top:8px;font-size:12.5px;color:var(--mut);">${cd.agent?`<b>${esc(cd.agent)}</b> `:''}${hilBadge}${intentPart} ｜ ${retrPart}${kb}</div>`;
      }
      // P0：结论速览面板（资料库与AI建模优化 §2）—— 默认展开，集中阅读最终结论
      const summaryHtml = renderSummaryPanel(cd);
      if(summaryHtml) html += summaryHtml;
      // 富卡片：按 msg_type 渲染结构化数据（传入消息正文，供代码/视图整合卡提取 V2 代码）
      const cardHtml = renderRichCard(m.msg_type || cd.intent, cd, m.content);
      if(cardHtml) html += `<div class="rc">${cardHtml}</div>`;
      // P0-1/P0-2：编排卡（子任务轨迹摘要 + 沉淀流程入口）
      if(cd.orchestrated && (cd.plan||[]).length){
        html += renderOrchCard(cd);
      }
      // ★ 2026-11-03（FR-MG-6）：多方案对比卡**提升为消息级独立卡片**。
      //   为什么不在执行过程区里（`procBlocksHtml`）：那个区**默认收起**，
      //   实测浏览器 E2E 抓出：表格在 DOM 里（5维×3方案、内容全对），
      //   但 `.proc-timeline` 是 display:none ⇒ rect 全 0 ⇒ **用户根本看不见**。
      //   多方案对比是本轮的**核心产出**，不该藏在过程区里（与编排卡同样的处理）。
      //   ⚠️ 仍是平台化：判据是「工具结果形状」，不认识"多方案"这个业务概念 ——
      //   altCardFromTools 遍历 card_data.exec.tools，按**工具名**取结果并渲染。
      const altHtml = (typeof altCardFromTools === 'function') ? altCardFromTools(cd) : null;
      if(altHtml) html += `<div class="rc">${altHtml}</div>`;
  }
  // ABORT_CONTINUE_V1（2026-11-24）：abort 固化消息（card_data.exec.abort_reason，
  // "本轮未产出正文，已中止…"）是一条**死胡同消息** —— 用户刷新回来只能看到它，
  // 正文永远不会有进展。补一键继续：取本轮提问重发（显式点击 = 用户同意，
  // 不违反"不自动重生成烧 token"原则）。共享内核见 12-chatsend.js _continueReask。
  if(m.role==='assistant' && cd && cd.exec && cd.exec.abort_reason && m.id){
    html += `<div class="abort-continue" data-mid="${m.id}" style="margin-top:8px;">`
          + `<button class="btn btn-sm btn-outline-primary" onclick="abortContinueReask(this)">继续执行本轮提问</button>`
          + `</div>`;
  }
  // P0-3 会话产物（规范06 产物即界面）：产物卡片网格（图标+标题+类型+操作），≥3 横滑
  if(m.role==='assistant' && cd) {
    html += artGridHtml(m, cd);
  }
  // 内容级澄清消息（msg_type='clarify'）：历史还原
  //  2026-09-29（用户五轮反馈2）：确认卡**不再常驻消息流** —— 可作答的紧凑卡由
  //  setPendingClarify（loadMessages 回传 pending_clarify 时）挂在输入框上方（dock），
  //  这里只渲染紧凑只读指引（此前流内整卡 + dock 提示条两处重复、且占高）。
  if(m.role==='assistant' && m.msg_type==='clarify'){
    const cqs = (cd && cd.questions) || [];
    // 不在文案里断言"待答/已答"：renderMessage 先于 setPendingClarify 执行，此处读到的
    // _pendingClarify 是旧值（竞态）。作答入口是否在，以输入框上方的确认卡为准。
    html += `<div class="clarify-inline-note hist" style="margin-top:8px;">
      ❓ AI 发起了 <b>${cqs.length}</b> 项确认
      ${cqs.map((q,i)=>`<span style="color:var(--mut);">· ${esc(String(q.question||'').slice(0,40))}${String(q.question||'').length>40?'…':''}</span>`).join(' ')}
    </div>`;
  }
  if(m.feedback) {
    const fbMap = {approve:'已采纳', reject:'已拒绝', modify:'已修订'};
    const fbCls = m.feedback==='approve'?'ok':m.feedback==='reject'?'r':'w';
    html += `<div style="margin-top:6px;"><span class="st ${fbCls} hil-fb">${fbMap[m.feedback]||m.feedback}</span></div>`;
  }
  // ── 消息质量信号（👍/👎）2026-10-29 新增 ──
  // 与上面 `m.feedback`（**评审动作**：采纳/拒绝/修订）**语义不同**，分列显示：
  //   feedback = 流程裁决（这份产物我批不批）
  //   quality  = 质量评价（这条回答好不好）← 后者才是驱动进化的方向信号
  // ⚠️ 合并成一套会让"评审拒绝"被当成"用户差评"，进化系统会去修没坏的东西。
  // 取值集合从后端单一真源下发（GET /api/feedback-types），此处仅做兜底默认。
  if(m.role==='assistant' && m.id){
    const _q = String(m.quality||'');
    html += `<div class="msg-qc" data-mid="${m.id}">
      <button class="msg-qc-btn${_q==='up'?' on':''}" data-q="up" title="这条回答有帮助（用于优化检索与回答质量）">👍 有帮助</button>
      <button class="msg-qc-btn${_q==='down'?' on is-down':''}" data-q="down" title="这条回答有问题（会成为改进信号）">👎 有问题</button>
    </div>`;
  }
  // V3.0 去消息级采纳/拒绝按钮：确认动作收敛到关键环节（确认写入/审核通过）。
  // 2026-09-17 移除「⚠ 需要确认 · SysML 产物入库」审批卡（用户确认移除）：
  //   该卡早已与架构脱节——14-sysml.js 顶部即注明「旧单版本入库入口已移除，AI 建模代码不再直接入库，
  //   归档收敛为工程级一次性操作」，卡内「批准」实际只写 localStorage + 提示去版本历史点「📦 工程入库」，
  //   属于滞留的伪闸门（点了没有真实入库动作），留在消息流里造成「必须确认才能入库」的误导。
  //   入库真实入口保留在：图谱工作区 · 版本历史 →「📦 工程入库」。
  // 无 SysML 产物 → 直出，不渲染任何操作按钮（需修订直接在输入框提出，AI 生成新版本）。
  html += '</div>';  // 关闭 body
  // 用户消息：时间 + 复制按钮（body 外部，hover 时显示；按钮默认仅 icon，hover 展开文字）
  if(m.role==='user'){
    const timeStr = formatMsgTime(m.created_at);
    html += `<div class="msg-footer"><span class="msg-time">${timeStr}</span><button class="msg-copy-btn" onclick="copyMsg(this)" title="复制"><svg width="13" height="13" viewBox="0 0 16 16" fill="none" stroke="currentColor" stroke-width="1.4" stroke-linecap="round" stroke-linejoin="round" style="flex:none;"><rect x="6" y="6" width="8" height="8" rx="1.5"></rect><path d="M4 10 H3.5 A1.5 1.5 0 0 1 2 8.5 v-5 A1.5 1.5 0 0 1 3.5 2 h5 A1.5 1.5 0 0 1 10 3.5 V4"></path></svg><span class="cp-txt">复制</span></button></div>`;
  }
  html += '</div></div>';  // 关闭 msg-inner 和 msg
  return html;
}

// ── 消息时间格式化：当日的 HH:MM，之前的 MM-DD HH:MM ──
function formatMsgTime(ts){
  // ★ 2026-10-28（用户反馈「系统的时间不是北京时间」）：统一走 fmtServerTime，
  //   原实现 `new Date(ts)` 对 `2026-10-28 05:44:52` 会按**本地时间**解析
  //   （V8 宽松解析）或直接 Invalid Date（严格内核）⇒ 早 8 小时或空白。
  return fmtServerTime(ts);
}
// ── 复制消息内容（按钮默认仅 icon，hover 展开文字；成功反馈显示 ✓ 已复制）──
function copyMsg(btn){
  // 2026-10-16 修（米爸实测「复制用户输入无效」）：复制按钮渲染在 .msg-footer 里，
  //   是 .body 的**兄弟节点**而非子节点 ⇒ 原实现 btn.closest('.body') 恒为 null →
  //   静默 return，无提示无反应。改为先取消息容器（.msg）再在其内查 .body。
  const msg = btn.closest('.msg');
  const body = msg ? msg.querySelector('.body') : null;
  if(!body){ toast('未找到消息内容'); return; }
  const clone = body.cloneNode(true);
  const footer = clone.querySelector('.msg-footer');
  if(footer) footer.remove();
  const text = clone.textContent.trim();
  if(!text){ toast('无可复制内容'); return; }
  const _done = () => {
    btn.innerHTML = '<span class="cp-txt" style="display:inline;">✓ 已复制</span>';
    btn.classList.add('copied');
    setTimeout(()=>{
      btn.classList.remove('copied');
      btn.innerHTML = '<svg width="13" height="13" viewBox="0 0 16 16" fill="none" stroke="currentColor" stroke-width="1.4" stroke-linecap="round" stroke-linejoin="round" style="flex:none;"><rect x="6" y="6" width="8" height="8" rx="1.5"></rect><path d="M4 10 H3.5 A1.5 1.5 0 0 1 2 8.5 v-5 A1.5 1.5 0 0 1 3.5 2 h5 A1.5 1.5 0 0 1 10 3.5 V4"></path></svg><span class="cp-txt">复制</span>';
    }, 1500);
  };
  // 剪贴板 API 在非安全上下文/被拒绝时不可用 → execCommand 兜底（与 copyExecDetail 同套路）
  if(navigator.clipboard && navigator.clipboard.writeText){
    navigator.clipboard.writeText(text).then(_done, ()=>{
      if(typeof fallbackCopy === 'function'){ try{ fallbackCopy(text); _done(); return; }catch(e){} }
      toast('复制失败');
    });
  } else if(typeof fallbackCopy === 'function'){
    try{ fallbackCopy(text); _done(); }catch(e){ toast('复制失败，请手动选择'); }
  } else {
    toast('当前浏览器不支持自动复制，请手动选择文本');
  }
}

// ── V3 会话内执行过程：持久化数据（card_data.exec）→ 时间线顺序 HTML ──

// ══════════════════════════════════════════════════════════════════════
// 消息质量信号（👍/👎）—— 交互与取值目录（2026-10-29）
// ══════════════════════════════════════════════════════════════════════
// 为什么单独一个文件段落：质量信号是**显式负反馈的唯一入口**，
// 在此之前前端没有任何可点的反馈入口，而后端 badcase / online_eval
// 只认 modify/wrong/corrected ⇒ 显式负反馈常年 0 条、采样队列 0 行。
//
// ★ 取值集合**从后端单一真源下发**（GET /api/feedback-types），
//   这里的数组只是**兜底默认**（API 不可用时不至于按钮全废）。
//   两端集合相等由 tests/test_feedback_type_consistency.py 断言。
const FB_QUALITY_TYPES_DEFAULT = ['up', 'down'];
let FB_TYPES_CATALOG = null;   // {review_types:[], quality_types:[], ...}

function fbQualityTypes(){
  if(FB_TYPES_CATALOG && Array.isArray(FB_TYPES_CATALOG.quality_types) && FB_TYPES_CATALOG.quality_types.length){
    return FB_TYPES_CATALOG.quality_types;
  }
  return FB_QUALITY_TYPES_DEFAULT;
}

// 拉一次取值目录（失败静默：走兜底默认，不阻断聊天）
(function loadFbTypes(){
  if(typeof api!=='function') return;
  try{
    api('/api/feedback-types').then(function(r){
      if(r && Array.isArray(r.quality_types)) FB_TYPES_CATALOG = r;
    }).catch(function(){});
  }catch(e){ /* 兜底默认 */ }
})();

// ── 点击处理：事件委托（消息流是动态插入的，不能逐条绑定）──
document.addEventListener('click', function(e){
  const btn = e.target && e.target.closest ? e.target.closest('.msg-qc-btn') : null;
  if(!btn) return;
  const wrap = btn.closest('.msg-qc');
  if(!wrap) return;
  const mid = parseInt(wrap.getAttribute('data-mid')||'0', 10);
  const q = btn.getAttribute('data-q')||'';
  if(!mid || fbQualityTypes().indexOf(q)<0) return;
  e.preventDefault();
  e.stopPropagation();

  const isDown = btn.classList.contains('is-down');
  const cur = btn.classList.contains('on') ? (isDown ? 'down' : 'up') : '';
  const next = (cur===q) ? '' : q;          // 再次点击同一项 = 取消评价

  btn.disabled = true;
  api(`/api/messages/${mid}/quality`, {method:'POST', body: JSON.stringify({quality: next})})
    .then(function(r){
      // ★ 2026-11-06 P0：后端 400 会返 {error}，旧写法仍提示「已记录」= 说谎。
      if(r && r.error) throw new Error(r.error);
      const got = (r && r.quality!=null) ? String(r.quality) : next;
      wrap.querySelectorAll('.msg-qc-btn').forEach(function(b){
        b.classList.remove('on','is-down');
        const bq = b.getAttribute('data-q');
        if(bq===got){
          b.classList.add('on');
          if(bq==='down') b.classList.add('is-down');
        }
      });
      // 回执常驻在按钮下方（toast 3 秒就消失，承载不了「可追踪」）
      let rc = wrap.querySelector('.mfb-receipt');
      if(!rc){
        rc = document.createElement('div');
        rc.className = 'mfb-receipt';
        wrap.appendChild(rc);
      }
      const fid = r && r.feedback_id;
      if(fid){
        rc.innerHTML = '<div class="note" style="margin-top:6px;padding:6px 9px;font-size:12.5px;">'
          + '<span class="st ok">已记录 feedback#' + esc(String(fid)) + '</span> '
          + '<span style="color:var(--mut);">待采样</span> '
          + '<button class="btn sm" style="margin-left:8px;" onclick="go(\'my-feedback\')">查看进度</button></div>';
        if(typeof toast==='function') toast('已记录 feedback#' + fid + '，可在「我的反馈」追踪');
      } else {
        rc.innerHTML = '';
        if(typeof toast==='function') toast(got ? '已记录：这条回答有帮助' : '已取消评价');
      }
    })
    .catch(function(err){
      if(typeof toast==='function') toast('反馈提交失败：' + ((err && err.message) || '请重试'));
    })
    .finally(function(){ btn.disabled = false; });
});
