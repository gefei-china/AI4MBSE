/* 图谱：着/ 筛/ 骨架 / 布局算法
 * static/index.html 巨型 inline script 机械切分而来
 * 原行13272-13690  ·  全局作用域（module），内联 onclick 依赖全局函数
 */
/* ══ P0-1（2026-11-28）图谱样式单一真源 ══
   Cytoscape 的 style 数组不接受 var()，所以首次取色时把 CSS 变量实值读一次、
   缓存进 _gvTokens；主画布 SVG / SysML Cytoscape / 影响图 Cytoscape / minimap 全从这里取色。
   —— 换品牌色只改 tokens.css 一处；未覆盖类型仍走稳定色带 GRAPH_PALETTE。

   ⚠ 只读 --graph-*（图谱专用色板），**不得读 --color-***
   图谱画布是固定白纸面，不随 UI 主题明暗切换；--color-primary 在
   [data-theme="dark"] 里被覆盖成 #5b9ce6，读它会让白底画布出现色差。
   测试位：verify_graph_p0_render.py E 组（图谱色不随 data-theme 变化）。 */
let _gvTokens = null;
function graphTok(name){
  if(!_gvTokens){
    const pick = (v, fb) => {
      try{
        const got = getComputedStyle(document.documentElement).getPropertyValue(v).trim();
        return got || fb;
      }catch(e){ return fb; }
    };
    _gvTokens = {
      // 品牌 / 语义（tokens.css 的 --graph-* 专用色板；fallback 与 :root 同值）
      primary:   pick('--graph-primary',   '#185FA5'),
      primaryD:  pick('--graph-primary-d', '#0C447C'),
      primaryL:  pick('--graph-primary-l', '#E6F1FB'),
      green:     pick('--graph-green',     '#3B6D11'),
      greenL:    pick('--graph-green-l',   '#EAF3DE'),
      amber:     pick('--graph-amber',     '#BA7517'),
      amberL:    pick('--graph-amber-l',   '#FAEEDA'),
      red:       pick('--graph-red',       '#A32D2D'),
      redL:      pick('--graph-red-l',     '#FCEBEB'),
      ink:       pick('--graph-ink',       '#1a2332'),
      muted:     pick('--graph-muted',     '#5a6678'),
      line:      pick('--graph-line',      '#d5dce6'),
      // 图谱专用（tokens.css 无同名变量，集中在此；其它文件禁止再写死）
      canvas:    '#ffffff',
      grid:      '#ECEDE7',
      edge:      '#B4B2A9',
      edgeActive:'#D85A30',
      edgeInfer: '#E8912D',
      edgeLabel: '#5F5E5A',
      text:      '#444441',
      nodeSub:   '#888888',
      teal:      '#0F6E56',
      greenDeep: '#2E7D32',
      ground:    '#00796B',
      userSeg:   '#00838F',
      link:      '#7F77DD',
      rust:      '#993C1D',
      slate:     '#5E7A99',
      purple:    '#6B4FA1',
      purpleL:   '#F1E8F9',
      neutral:   '#5F5E5A',
      neutralL:  '#F2F4F8',
      selFill:   '#FAC775',
      nbrStroke: '#D85A30',
      nbrFill:   '#FFF1B8',
      skelFill:  '#FFF9EC',
      linkFill:  '#CFE8FF',
      miniNode:  '#9DB8D8',
      miniEdge:  '#C9CCC4',
      // 视图专用深浅（同一语义的多档色阶，集中在此避免各文件各写一份）
      reqFill:   '#FFF7E0',   // SysML 需求框底
      stateFill: '#FDF0F0',   // 状态/迁移底
      parentFill:'#F5F8FC',   // SysML 复合节点（父包）底
      nodeText:  '#1F2D3D',   // Cytoscape 节点文字
      edgeText:  '#555555',   // Cytoscape 边标签
      redDeep:   '#7A1F1F',   // 影响图变更源描边
      amberSoft: '#F8B24B',   // 影响图直接影响
      amberBd:   '#D98E10',
      slateLight:'#C7CFDA',   // 影响图间接影响
      slateMid:  '#8A94A2',
      traceFill: '#EDF1F6',   // 影响图追溯提示
      traceLine: '#9AA7B5',
      edgeImp:   '#B9C2CE',   // 影响图常规边
      amberEdge: '#F5A623',   // 影响图中风险边
      // 焦点压暗强度：三套画布**同一权重**（原 SysML 0.18 / 影响图 0.12 各写一份 ⇒ 语义漂移）
      // 取值 0.30 有真机对照：本系统节点是「白底 + 类型色描边」的浅填充，
      // 0.18 时非邻域节点整块结构基本消失（截图 focus_ab_018 vs focus_ab_030），
      // 0.30 既保住全局脉络又能明确读出焦点；深色填充的图库用 0.15~0.2 才够，此图不适用。
      dimOpacity: 0.30,
      // P1-5 标签密度阈值（唯一真源：主画布 SVG 与 SysML Cytoscape 共用，避免两侧各写一份）：
      // 缩小到 labelEdgeZoom 以下隐关系标签，labelNodeZoom 以下再隐节点名。
      labelEdgeZoom: 0.6,
      labelNodeZoom: 0.4,
      /* ══ 节点尺寸与聚焦（2026-11-28 米爸反馈「节点有点小，选中后应更大并移到中间」）══
         原值 base 13 / cap 13（13–26px 半径）。看似不小，但 gvFitView 会把 61 节点
         的 880×1280 画布压到 900×420 视口里 ⇒ scale≈0.33 ⇒ **屏幕直径只有 8–11px**，
         这才是「看不清」的真因。所以三件事一起做才有效：
         ① 半径上调（13→17）；② 选中放大 nodeSelScale；③ 点节点时把缩放拉回可读下限
         nodeFocusScale（只放大不缩小，见 gvRevealNode）。
         数值集中在此，渲染处一律 graphTok 取值（P0-1 单一真源）。
         测试位：verify_graph_p3_focus.py N 组。 */
      nodeBaseR: 17,          // 基础半径（无关系节点）
      nodeDegStep: 2.0,       // 每多一条关系增加的半径
      nodeDegCap: 16,         // 度数加成上限 ⇒ 最大 33
      skelBaseR: 26,          // 骨架聚合节点基础半径
      skelCountStep: 1.0,
      skelCountCap: 16,
      typeTextMinR: 21,       // 圆内类型文字的最小半径（太小放不下，宁可不画）
      nodeSelScale: 1.32,     // 选中节点放大系数
      nodeFocusScale: 0.9,    // 点节点查看时的缩放下限（低于此值看不清，拉回；高于则不动）
      // 布局碰撞最小中心距：节点变大后必须同步上调，否则会互相压盖（原 44/46 是按 13–26 半径定的）
      nodeCollideMinD: 56
    };
  }
  return name ? _gvTokens[name] : _gvTokens;
}
// 实体类型 → 语义色：全部由 token 派生（同一语义只有一处定义）
let _gvColorTable = null;
function graphColorTable(){
  if(_gvColorTable) return _gvColorTable;
  const k = graphTok();
  _gvColorTable = {
    '需求':k.primary,'利益相关方需求':k.primary,'系统需求':k.primary,'子系统需求':k.primary,'单元需求':k.primary,
    '部件':k.teal,'载荷':k.teal,'通信载荷':k.teal,'转发器':k.teal,'天线':k.teal,'相控阵天线':k.teal,'功率放大器':k.teal,'变频器':k.teal,'滤波器':k.teal,'TWTA':k.teal,
    '卫星系统':k.greenDeep,'卫星平台':k.greenDeep,'电源分系统':k.greenDeep,'姿轨控分系统':k.greenDeep,'测控分系统':k.greenDeep,'热控分系统':k.greenDeep,
    '地面段':k.ground,'信关站':k.ground,'测控站':k.ground,'地面站':k.ground,
    '用户段':k.userSeg,'用户终端':k.userSeg,
    '通信链路':k.link,'上行链路':k.link,'下行链路':k.link,'连接':k.link,'接口':k.link,
    '功能':k.amber,'用例':k.amber,'利益相关方':k.amber,
    '验证活动':k.rust,'约束':k.rust,
    '系统元素':k.slate
  };
  return _gvColorTable;
}
// 12 色稳定色带：未覆盖类型的确定性散列色（非品牌色，不随 token 变）
const GRAPH_PALETTE = ['#3F7CB8','#4E9A7A','#B0813C','#9C6BD6','#C36A9E','#5B8FB5',
'#8FA653','#C2764F','#6E6FC4','#4FA3A5','#A5679B','#7A8E6B'];
function graphHashColor(type){
  let h = 0;
  const s = String(type||'');
  for(let i=0;i<s.length;i++) h = (h*31 + s.charCodeAt(i)) >>> 0;
  return GRAPH_PALETTE[h % GRAPH_PALETTE.length];
}
function graphColor(type){
  const t = type || '';
  const T = graphColorTable();
  // 1) 精确匹配（本体类型名动态注册优先）
  if(T[t]) return T[t];
  // 2) 最长子串匹配（消除 includes 顺序歧义，系统需求/系统元素不再互相抢先）
  let best = null;
  for(const k in T){
    if(t.indexOf(k) >= 0 && (best===null || k.length > best.length)) best = k;
  }
  if(best) return T[best];
  // 3) 未知类型 → 稳定动态色（不再一律落灰）
  return graphHashColor(t);
}
/* ══ P2-1（2026-11-28）社区/模块聚类着色 ══
   目标：一眼看出图谱的「模块结构」，而不是只有类型色（同类型节点散落各处时看不出组团）。
   做法：纯 JS 模块度优化（Louvain 的 phase-1 局部移动），不引新库；
        另留「连通分量」作为退化/诊断模式（method='components'）。

   ⚠ 为什么不是方案原文写的「轻量标签传播（LPA）」
   实测：两个 4 节点团 + 一座桥，LPA 会把**整张连通图塌成 1 个社区**（标签沿桥传播后
   全图同标签），这正好是「模块结构」要解决的问题。LPA 只在**非连通图**上碰巧可用。
   改用模块度局部移动（Gephi 的「Modularity」同类算法）：以 ΔQ ∝ w_iC − tot_C·k_i/2m
   判断是否移动，桥上的权重打不过团内权重，两个团自然分开。

   确定性（关键）：
   - 每轮按 **节点 id 字典序** 轮转更新；候选社区也按字典序评估，平票取最小标签。
     （原版 Louvain 的节点顺序随机，同一份数据每次着色不同，用户会以为数据变了，
       门禁也无法断言。）
   - 迭代上限 20 轮或全图无人移动即停。
   - 社区身份 = 社区内**字典序最小的节点 id**（'c:'+minId）⇒ 成员增删时颜色不跳，
     与「按社区大小重新编号」相反（后者一加节点全图换色，视觉噪声极大）。

   孤立节点（度 0）：_community = null（不分社区）。
   —— 否则每个孤立点自成一个社区，图例被噪声淹没，也违背「模块」语义。

   与类型色**互斥**：view.colorBy === 'community' 时节点描边取社区色、类型色让位；
   默认 colorBy === 'type'，仍是白底 + 类型色框（方案 §P2-1 的「默认仍白底蓝框」）。
   测试位：verify_graph_p2_render.py C 组。 */
const GV_COMMUNITY_PALETTE = [
  '#5C7FA8', '#6E9C6B', '#B08A4F', '#8B7BB0', '#4F9A9A', '#B0757A',
  '#7A8FA0', '#A39A5A', '#6A86B8', '#9A7FA8', '#5F9C85', '#A8826A'
];
function gvCommunityColor(label){
  const s = String(label || '');
  let h = 0;
  for(let i=0;i<s.length;i++) h = (h*33 + s.charCodeAt(i)) >>> 0;
  return GV_COMMUNITY_PALETTE[h % GV_COMMUNITY_PALETTE.length];
}
/* 无向邻接表：多重边按条数累加权重（同一对节点两条不同关系 = 更强的连接）。
   返回 Map(id → [[nbrId, weight], ...])，邻居按 id 升序（保证遍历确定性）。 */
function gvAdjacency(nodes, edges){
  const adj = new Map();
  (nodes||[]).forEach(n=>adj.set(String(n.id), new Map()));
  (edges||[]).forEach(e=>{
    const a = String(e.source_id), b = String(e.target_id);
    if(a===b || !adj.has(a) || !adj.has(b)) return;
    adj.get(a).set(b, (adj.get(a).get(b)||0) + 1);
    adj.get(b).set(a, (adj.get(b).get(a)||0) + 1);
  });
  const out = new Map();
  adj.forEach((m, id)=>out.set(id, [...m.entries()].sort((x,y)=> x[0] < y[0] ? -1 : x[0] > y[0] ? 1 : 0)));
  return out;
}
/* 连通分量：BFS（确定性：起点与邻居均按 id 字典序） */
function gvComponents(nodes, edges){
  const adj = gvAdjacency(nodes, edges);
  const seen = new Set(), groups = [];
  [...adj.keys()].sort().forEach(start=>{
    if(seen.has(start)) return;
    const q = [start], mem = [];
    seen.add(start);
    while(q.length){
      const cur = q.shift();
      mem.push(cur);
      (adj.get(cur)||[]).forEach(([nx])=>{
        if(!seen.has(nx)){ seen.add(nx); q.push(nx); }
      });
    }
    groups.push(mem);
  });
  return groups;
}
function gvDetectCommunities(nodes, edges, opts){
  const o = opts || {};
  const method = o.method === 'components' ? 'components' : 'modularity';
  const maxIter = Math.max(1, Math.min(60, o.maxIter || 20));
  const list = (nodes||[]).filter(n=>n && n.id != null).map(n=>String(n.id));
  const adj = gvAdjacency(nodes, edges);
  const wdegOf = id => { let s = 0; (adj.get(id)||[]).forEach(([,w])=> s += w); return s; };
  const label = new Map();
  list.forEach(id=>label.set(id, id));

  if(method === 'components'){
    gvComponents(nodes, edges).forEach(mem=>{
      const anchor = mem.slice().sort()[0];
      mem.forEach(id=>label.set(id, 'c:' + anchor));
    });
  } else {
    // 模块度局部移动：只让「有边」的节点参与；孤立节点最后置 null
    const active = list.filter(id=>wdegOf(id) > 0).sort();
    if(active.length){
      // m2 = 2m（无向边在两侧邻接表各记一次，故邻接权重和即为 2m）
      let m2 = 0;
      active.forEach(id=>{ (adj.get(id)||[]).forEach(([,w])=> m2 += w); });
      const comm = new Map(active.map(id=>[id, id]));
      const tot = new Map();                       // 社区 → 加权度之和
      active.forEach(id=> tot.set(id, wdegOf(id)));
      for(let it=0; it<maxIter; it++){
        let moved = 0;
        active.forEach(id=>{
          const ci = comm.get(id), ki = wdegOf(id);
          tot.set(ci, (tot.get(ci)||0) - ki);      // 先把自己从原社区摘出
          const wc = new Map();                    // 邻居社区 → 连边权重和
          (adj.get(id)||[]).forEach(([nx, w])=>{
            const c = comm.get(nx);
            wc.set(c, (wc.get(c)||0) + w);
          });
          let best = ci, bestGain = 0;
          [...wc.keys()].sort().forEach(c=>{
            // ΔQ ∝ w_iC − tot_C·k_i / 2m（分母为 0 时不可能发生，防御一下）
            const gain = wc.get(c) - (tot.get(c)||0) * ki / (m2 || 1);
            if(gain > bestGain + 1e-12) { best = c; bestGain = gain; }
            else if(Math.abs(gain - bestGain) <= 1e-12 && gain > 0 && String(c) < String(best)) best = c;
          });
          tot.set(best, (tot.get(best)||0) + ki);
          if(best !== ci){ comm.set(id, best); moved++; }
        });
        if(!moved) break;                          // 无人移动 ⇒ 已收敛
      }
      // 规范化：社区身份 = 组内字典序最小节点 id（成员增删不换色）
      const groups = new Map();
      comm.forEach((lb, id)=>{ if(!groups.has(lb)) groups.set(lb, []); groups.get(lb).push(id); });
      groups.forEach((mem)=>{ const anchor = mem.slice().sort()[0]; mem.forEach(id=>label.set(id, 'c:' + anchor)); });
    }
  }

  list.forEach(id=>{ if(wdegOf(id) === 0) label.set(id, null); });
  const groups2 = new Map();
  label.forEach((lb, id)=>{
    if(lb == null) return;
    if(!groups2.has(lb)) groups2.set(lb, []);
    groups2.get(lb).push(id);
  });
  const out = [...groups2.entries()].map(([lb, mem])=>({ label: lb, size: mem.length, anchor: mem.slice().sort()[0], members: mem.slice().sort() }))
    .sort((a,b)=> b.size - a.size || (a.anchor < b.anchor ? -1 : a.anchor > b.anchor ? 1 : 0));
  return { method, of: label, list: out };
}
/* 把结果写回节点（doc 约定的 n._community）；返回统计供图例使用 */
function gvAssignCommunities(nodes, edges, opts){
  const r = gvDetectCommunities(nodes, edges, opts);
  (nodes||[]).forEach(n=>{ n._community = r.of.has(String(n.id)) ? r.of.get(String(n.id)) : null; });
  return r;
}
function graphCommunityStats(){
  const m = new Map();
  (graphState.nodes||[]).forEach(n=>{
    if(!n._community) return;
    if(!m.has(n._community)) m.set(n._community, 0);
    m.set(n._community, m.get(n._community) + 1);
  });
  return [...m.entries()].map(([label, count])=>({label, count, color: gvCommunityColor(label)}))
    .sort((a,b)=> b.count - a.count || (a.label < b.label ? -1 : 1));
}
function graphSetColorBy(on){
  const v = graphState.view;
  v.colorBy = on ? 'community' : 'type';
  // 首次开启时确保社区已算（通常 graphApplyView 已算过；此处防御 renderGraph 之外的调用）
  if(on && (graphState.nodes||[]).some(n=>n._community === undefined)) {
    gvAssignCommunities(graphState.nodes, graphState.edges);
  }
  renderGraph();
}
/* ══ P2-2（2026-11-28）视角/场景保存 ══
   存哪里：localStorage（**仅本机**，不上后端、不跨用户）——视角是个人工作习惯，
          放服务端反而引入「谁的视角覆盖谁的」问题。
   按什么分组：**分支名**。不同分支的图谱数据完全不同，同一份筛选/缩放在别的分支没有意义。
   存什么：view（筛选/布局/参数/着色维度）+ vp（缩放与平移）+ sk（骨架层级）
          + pos（节点坐标）。
   —— pos 是对方案原文的一处**补充**，理由：力导向布局每次重算都会得到不同坐标，
      只存 vp 会出现「恢复了缩放却对着另一张图」。带上坐标才能做到「恢复即所见」；
      坐标仅在 ≤400 节点时随快照保存（约 8KB，localStorage 5MB 配额下可接受）。
   恢复到「另一个数据集」时：逐项清洗（悬空类型/骨架焦点丢弃）+ 夹紧（缩放 0.3–3），
   并用返回值如实报告 applied/dropped，不静默假装成功。
   测试位：verify_graph_p2_render.py V 组。 */
const GV_VIEW_STORE_KEY = 'mbse_graph_views_v1';
const GV_VIEW_LIMIT = 12;
const GV_VIEW_POS_CAP = 400;
function gvViewStoreRead(){
  try{
    const raw = localStorage.getItem(GV_VIEW_STORE_KEY);
    const o = raw ? JSON.parse(raw) : null;
    return (o && typeof o === 'object' && !Array.isArray(o)) ? o : {};
  }catch(e){ return {}; }
}
function gvViewStoreWrite(store){
  // 返回是否真的写进去了：隐私模式 / 配额满 时 setItem 会抛异常，
  // 此时必须告知用户「没保存」，不能静默成功。
  try{ localStorage.setItem(GV_VIEW_STORE_KEY, JSON.stringify(store || {})); return true; }
  catch(e){ return false; }
}
function gvListSavedViews(branch){
  const br = branch || getCurrentBranch();
  const items = (gvViewStoreRead()[br] || {}).items;
  return Array.isArray(items) ? items.filter(v=> v && v.schema===1 && v.name) : [];
}
function gvSnapshotView(name){
  const v = graphState.view || {}, vp = graphState.vp || {}, sk = graphState.sk || {};
  const nodes = graphState.nodes || [];
  const pos = {};
  if(nodes.length <= GV_VIEW_POS_CAP){
    nodes.forEach(n=>{
      if(n && n.id != null && n.x != null && n.y != null && !n._skel) pos[String(n.id)] = [Math.round(n.x), Math.round(n.y)];
    });
  }
  return {
    schema: 1,
    name: String(name || '').trim(),
    branch: getCurrentBranch(),
    ts: Date.now(),
    view: {
      hideIsolated: !!v.hideIsolated,
      types: (v.types || []).slice(),
      layout: v.layout || 'force',
      layoutOpts: v.layoutOpts ? {sep:+v.layoutOpts.sep||80, rep:+v.layoutOpts.rep||26000, iters:+v.layoutOpts.iters||500} : null,
      colorBy: v.colorBy === 'community' ? 'community' : 'type'
    },
    vp: {scale:+(vp.scale||1), panX:+(vp.panX||0), panY:+(vp.panY||0)},
    sk: {on: !!sk.on, drill: sk.drill || null, focus: sk.focus || null},
    pos
  };
}
function gvSaveCurrentView(name){
  const nm = String(name || '').trim().slice(0, 24)
    || ('视角 ' + new Date().toLocaleTimeString('zh-CN', {hour:'2-digit', minute:'2-digit'}));
  const br = getCurrentBranch();
  const store = gvViewStoreRead();
  const bucket = (store[br] && typeof store[br] === 'object') ? store[br] : (store[br] = {});
  const items = Array.isArray(bucket.items) ? bucket.items : (bucket.items = []);
  const snap = gvSnapshotView(nm);
  const i = items.findIndex(x=> x && x.name === nm);
  if(i >= 0) items.splice(i, 1);
  items.unshift(snap);
  if(items.length > GV_VIEW_LIMIT) items.length = GV_VIEW_LIMIT;   // 上限：下拉过长不可用，且 localStorage 有配额
  const ok = gvViewStoreWrite(store);
  toast(ok
    ? ('💾 已保存视角「' + nm + '」（分支 ' + br + ' · 仅本机）')
    : '⚠ 视角未能写入本机存储（隐私模式或存储配额已满）');
  return ok ? snap : null;
}
function gvDeleteSavedView(name){
  const br = getCurrentBranch();
  const store = gvViewStoreRead();
  const bucket = store[br];
  if(!bucket || !Array.isArray(bucket.items)) return 0;
  const before = bucket.items.length;
  bucket.items = bucket.items.filter(x=> !(x && x.name === name));
  gvViewStoreWrite(store);
  return before - bucket.items.length;
}
/* 清洗快照：把「对当前数据集无意义」的部分丢掉，并夹紧数值。
   返回 {ok, reason, snap, dropped:{types, focus, drill, pos}} —— 调用方据此如实提示。 */
function gvSanitizeSnapshot(snap, nodes, allNodes){
  const dropped = {types: 0, focus: 0, drill: 0, pos: 0};
  if(!snap || snap.schema !== 1) return {ok:false, reason:'快照版本不兼容（schema≠1）', dropped};
  const br = getCurrentBranch();
  if(snap.branch && snap.branch !== br) return {ok:false, reason:'视角属于分支「'+snap.branch+'」，当前分支「'+br+'」不适用', dropped};
  const clamp = (v, lo, hi, fb) => { const n = Number(v); return Math.max(lo, Math.min(hi, isFinite(n) ? n : fb)); };
  const sv = snap.view || {}, svp = snap.vp || {}, ssk = snap.sk || {};
  const all = allNodes || nodes || [];
  const typesNow = new Set(all.map(n=>n && n.entity_type).filter(Boolean));
  const types = (sv.types || []).filter(t=> typesNow.has(t));
  dropped.types = (sv.types || []).length - types.length;
  const layout = ['layered','force','ring'].includes(sv.layout) ? sv.layout : 'force';
  const lo = sv.layoutOpts
    ? {sep: clamp(sv.layoutOpts.sep, 40, 200, 80), rep: clamp(sv.layoutOpts.rep, 10000, 60000, 26000), iters: clamp(sv.layoutOpts.iters, 100, 800, 500)}
    : null;
  const idsNow = new Set(all.map(n=> String(n && n.id)));
  let focus = ssk.focus ? String(ssk.focus) : null;
  if(focus && !idsNow.has(focus)){ dropped.focus = 1; focus = null; }
  let drill = ssk.drill ? String(ssk.drill) : null;
  if(drill && !typesNow.has(drill)){ dropped.drill = 1; drill = null; }
  const pos = {};
  const srcPos = snap.pos && typeof snap.pos === 'object' ? snap.pos : {};
  Object.keys(srcPos).forEach(id=>{
    const p = srcPos[id];
    if(!Array.isArray(p) || p.length < 2 || !isFinite(+p[0]) || !isFinite(+p[1])) return;
    if(!idsNow.has(String(id))){ dropped.pos++; return; }
    pos[String(id)] = [+p[0], +p[1]];
  });
  return {
    ok: true, dropped,
    snap: {
      schema: 1, name: String(snap.name || '').slice(0,24), branch: br, ts: snap.ts || Date.now(),
      view: {hideIsolated: !!sv.hideIsolated, types, layout, layoutOpts: lo,
             colorBy: sv.colorBy === 'community' ? 'community' : 'type'},
      vp: {scale: clamp(svp.scale, 0.3, 3, 1), panX: Number(svp.panX)||0, panY: Number(svp.panY)||0},
      sk: {on: !!ssk.on && all.length > 0, drill, focus},
      pos
    }
  };
}
/* 应用快照：坐标齐全 ⇒ 精确复原（含缩放平移）；坐标不全 ⇒ 重排 + 自适应，并如实告知 */
function gvApplySnapshot(snap){
  const s = gvSanitizeSnapshot(snap, graphState.nodes, graphState.all.nodes);
  if(!s.ok){ toast('视角未恢复：' + s.reason); return {ok:false, exact:false, reason:s.reason}; }
  const c = s.snap, v = graphState.view, sk = graphState.sk;
  v.hideIsolated = c.view.hideIsolated;
  v.types = c.view.types.slice();
  v.layout = c.view.layout;
  if(c.view.layoutOpts) v.layoutOpts = c.view.layoutOpts;
  v.colorBy = c.view.colorBy;
  sk.on = c.sk.on; sk.drill = c.sk.drill; sk.focus = c.sk.focus;
  // 临时态（折叠/路径/框选/当前选中）不随视角保存：它们绑具体节点，恢复意义不大且易串味
  graphState.fold = null; graphState.path = null; graphState.multiSel = new Set();
  graphState.sel = null; graphState.focusNid = null;
  graphApplyView();     // 过滤 + 骨架 + 社区（坐标此时还是旧值/默认值）
  const nodes = graphState.nodes || [];
  const missing = nodes.filter(n=> !c.pos[String(n.id)]).length;
  let exact = false;
  if(nodes.length && missing === 0){
    nodes.forEach(n=>{ const p = c.pos[String(n.id)]; n.x = p[0]; n.y = p[1]; });
    graphState.vp = {scale: c.vp.scale, panX: c.vp.panX, panY: c.vp.panY};
    exact = true;
  } else {
    graphLayout();
    graphState.vp = {scale: 1, panX: 0, panY: 0};
  }
  renderGraph();
  if(exact) gvApplyView(true); else gvFitView();
  gvEnsureMinimap(graphState.nodes, graphState.edges);
  const notes = [];
  if(s.dropped.types) notes.push('丢弃 ' + s.dropped.types + ' 个已不存在的类型筛选');
  if(s.dropped.focus || s.dropped.drill) notes.push('骨架焦点已失效');
  if(!exact) notes.push('数据集已变化，按新布局自适应');
  toast('✅ 已恢复视角「' + c.name + '」' + (notes.length ? '（' + notes.join('；') + '）' : ''));
  return {ok:true, exact, dropped: s.dropped, notes};
}
/* ══ P0-2（2026-11-28）三套画布统一邻域高亮 ══
   同一语义：选中/聚焦节点 ⇒ 1-hop 闭邻域保持清晰、其余压暗、焦点节点加光晕；
   点空白 ⇒ 全部恢复。Cytoscape 用 .dimmed / .focus-hi（三处样式表各自声明，色值同源）；
   手写 SVG 主画布复用既有 gvNodeHover / gvNodeHoverEnd（hover 与选中同一套视觉）。
   target：Cytoscape 实例，或 'svg'（主知识图谱画布）；id 为 null/'' 表示取消聚焦。

   ⚠ 能力判定只用 **Cytoscape core 真实存在**的方法
   2026-11-28 真机实测缺陷：原判定写作 `typeof target.closedNeighborhood === 'function'`，
   但 closedNeighborhood 是 **collection/元素** 的方法，core 上没有 ⇒ isCy 恒 false ⇒
   三个 Cytoscape 画布的焦点高亮全部静默失效（真机 dimmedCount 恒为 0）。
   现在按 core 的组合特征判定（elements + nodes + getElementById 三者同时存在）。
   测试位：verify_graph_p0_render.py C 组（桩必须与真实 API 一致，且不得自带 closedNeighborhood）。 */
function applyGraphFocus(target, id){
  if(!target) return;
  // Cytoscape core 的真实特征：elements()/nodes()/getElementById() 都是 core 方法
  const isCy = typeof target === 'object'
    && typeof target.elements === 'function'
    && typeof target.nodes === 'function'
    && typeof target.getElementById === 'function';
  if(isCy){
    try{
      target.elements().removeClass('dimmed focus-hi');
      if(id == null || id === '') return;
      const el = target.getElementById(String(id));
      if(!el || !el.length) return;
      target.elements().not(el.closedNeighborhood()).addClass('dimmed');
      el.addClass('focus-hi');
    }catch(e){}
    return;
  }
  try{
    if(id == null || id === ''){ if(typeof gvNodeHoverEnd === 'function') gvNodeHoverEnd(); return; }
    if(typeof gvNodeHover === 'function') gvNodeHover(id);
  }catch(e){}
}
/* ══ P0-4（2026-11-28）三画布统一交互提示 ══
   文案只描述**已实现**能力（P1 的框选/双击展开未落地，不得预告）。
   mode：'kg' 主知识图谱 | 'sysml' SysML 视图 | 'impact' 影响拓扑图 */
function gvHintBar(mode){
  const T = {
    kg:     '滚轮缩放 · 空白拖动平移 · 节点拖拽调整布局 · 点节点高亮上下游（点空白取消） · Shift+拖动框选 · 双击只看直接关联 · Tab+方向键导航 · 缩小到 60% 以下隐藏关系标签',
    sysml:  '滚轮缩放 · 空白拖动平移 · 节点可拖动 · 点节点高亮 1-hop 邻域（点空白取消）',
    impact: '滚轮缩放 · 画布拖拽平移 · 节点可拖动 · 点节点高亮上下游（点空白取消）'
  };
  const m = T[mode] ? mode : 'kg';   // 未知 mode 归一为 kg（data-mode 恒可枚举，便于样式/门禁）
  return `<span class="gv-hint" data-mode="${m}" style="color:${graphTok('muted')};font-size:12px;line-height:1.6;">💡 ${T[m]}</span>`;
}
// ── 图谱视图筛选（对齐行业图数据平台：状孤立/类型过滤 + 布局算法 + 类型图例）──
function graphDegreeMap(nodes, edges){
  const deg = {};
  nodes.forEach(n=>deg[n.id]=0);
  edges.forEach(e=>{ if(deg[e.source_id]!==undefined) deg[e.source_id]++; if(deg[e.target_id]!==undefined) deg[e.target_id]++; });
  return deg;
}
function graphApplyView(){
  const v = graphState.view;
  let nodes = graphState.all.nodes.slice();
  let edges = graphState.all.edges.slice();
  const linked = {};
  edges.forEach(e=>{ linked[e.source_id]=1; linked[e.target_id]=1; });
  if(v.status && v.status!=='all') nodes = nodes.filter(n=>n.status===v.status);
  if(v.hideIsolated) nodes = nodes.filter(n=>linked[n.id]);
  if(v.docs && v.docs.length) {
    const ds = new Set(v.docs);
    nodes = nodes.filter(n=>ds.has(n.source_doc||''));
  }
  if(v.types && v.types.length) {
    const ts = new Set(v.types);
    nodes = nodes.filter(n=>ts.has(n.entity_type));
  }
  const ids = new Set(nodes.map(n=>n.id));
  edges = edges.filter(e=>ids.has(e.source_id)&&ids.has(e.target_id));
  // 边去重（同一 (目标,类型) 多分多版本行只留一条，避免重复连线
  const seen = {};
  edges = edges.filter(e=>{
    const k = e.source_id+'|'+e.target_id+'|'+e.relation_type;
    if(seen[k]) return false; seen[k]=1; return true;
  });
  graphState.nodes = nodes; graphState.edges = edges;
  graphSkeletonApply();   // 骨架模式开启时，把过滤结果替换L1 类型聚合 / L2 实例
  // P2-1：社区聚类在「本次可见数据集」上算一次，结果写 n._community（渲染期零计算）。
  //       放在 skeletonApply 之后 —— 骨架会把 nodes 换成聚合节点，必须对最终渲染集算。
  gvAssignCommunities(graphState.nodes, graphState.edges);
}
// ── 骨架模式（万级图谱三级下钻）：L1 类型聚合点击类型节点下钻 L2 实例点击实例下钻 L3 邻域 ──
function graphSkeletonApply(){
  const sk = graphState.sk;
  if(!sk.on) return;
  const base = graphState.nodes, baseEdges = graphState.edges;
  if(!sk.drill){
    // L1 类型骨架：节实体类型（含实例计数），类型间聚合关系（关系类型×次数 聚合
    const tmap = {}; base.forEach(n=>tmap[n.id]=n.entity_type);
    const cnt = {}; base.forEach(n=>{ cnt[n.entity_type]=(cnt[n.entity_type]||0)+1; });
    const agg = {};
    baseEdges.forEach(e=>{
      const st=tmap[e.source_id], tt=tmap[e.target_id];
      if(!st||!tt) return;
      const k = st+'|'+tt+'|'+e.relation_type;
      agg[k]=(agg[k]||0)+1;
    });
    let ei = 0;
    graphState.nodes = Object.keys(cnt).map(t=>({id:'sk:t:'+t, name:t, entity_type:t, x:0, y:0, _skel:1, _count:cnt[t]}));
    graphState.edges = Object.entries(agg).map(([k,n])=>{
      const [st,tt,rel] = k.split('|');
      return {id:'sk:e:'+(ei++), source_id:'sk:t:'+st, target_id:'sk:t:'+tt, relation_type: rel+' ×'+n};
    });
    graphState._skTrunc = 0;
  } else if(!sk.focus || !base.some(n=>n.id===sk.focus)){
    // L2 实例束：下钻类型的实例节点（>100 截断保护 实例间关系；focus 失效时自动回L2
    const all = base.filter(n=>n.entity_type===sk.drill);
    const inst = all.slice(0,100);
    const ids = new Set(inst.map(n=>n.id));
    graphState.nodes = inst;
    graphState.edges = baseEdges.filter(e=>ids.has(e.source_id)&&ids.has(e.target_id));
    graphState._skTrunc = Math.max(0, all.length - inst.length);
  } else {
    // L3 邻域：焦点实+ 1-hop 邻居（从分支全量数据取，跨类型、不受视图过滤限制），边=邻域内部关系
    const srcN = graphState.all.nodes, srcE = graphState.all.edges;
    const focus = srcN.find(n=>n.id===sk.focus) || base.find(n=>n.id===sk.focus);
    if(!focus){ sk.focus = null; return; }
    const nbrs = [];
    const nbIds = new Set([focus.id]);
    const seenE = {};
    srcE.forEach(e=>{
      let other = null;
      if(e.source_id===focus.id) other = e.target_id;
      else if(e.target_id===focus.id) other = e.source_id;
      if(!other) return;
      const k = e.source_id+'|'+e.target_id+'|'+e.relation_type;
      if(seenE[k]) return; seenE[k]=1;
      if(!nbIds.has(other)) nbrs.push(other);
    });
    // 限制邻居数（0）防止超大节点画布爆
    const limited = nbrs.slice(0,60);
    graphState._skTrunc = Math.max(0, nbrs.length - limited.length);
    limited.forEach(id=>nbIds.add(id));
    const idset = nbIds;
    graphState.nodes = srcN.filter(n=>idset.has(n.id)).map(n=>({...n}));
    graphState.edges = srcE.filter(e=>idset.has(e.source_id)&&idset.has(e.target_id));
  }
}
function gvToggleSkeleton(){
  const sk = graphState.sk;
  sk.on = !sk.on; sk.drill = null; sk.focus = null;
  graphState.sel = null;
  applyGraphViewAndRender(); gvFitView();
}
function gvSkBack(){
  const sk = graphState.sk;
  if(sk.focus) sk.focus = null;          // L3 L2
  else if(sk.drill) sk.drill = null;     // L2 L1
  graphState.sel = null;
  applyGraphViewAndRender(); gvFitView();
}
function gvSkHome(){
  graphState.sk.drill = null; graphState.sk.focus = null;
  graphState.sel = null;
  applyGraphViewAndRender(); gvFitView();
}
function gvSkeletonBanner(){
  const sk = graphState.sk;
  if(!sk.on) return '';
  const crumb = sk.focus
    ? `<b>🦴 L3 邻域</b>：<b>${esc((graphState.nodes.find(n=>n.id===sk.focus)||{}).name||sk.focus)}</b> + ${graphState.nodes.length-1} 个邻居${graphState._skTrunc>0?`（已截断 ${graphState._skTrunc}）`:''}`
    : sk.drill
      ? `<b>🦴 L2 实例</b>：<b>${esc(sk.drill)}</b> ${graphState.nodes.length} 个实例${graphState._skTrunc>0?`，已截断 ${graphState._skTrunc}`:''}）点击实例下钻邻域`
      : `<b>🦴 L1 类型骨架</b> ${graphState.nodes.length} 个类型 · 点击类型节点下钻实例`;
  const crumbs = [];
  if(sk.drill) crumbs.push(`<span style="cursor:pointer;text-decoration:underline;" onclick="gvSkHome()">类型骨架</span>`);
  if(sk.focus) crumbs.push(`<span style="cursor:pointer;text-decoration:underline;" onclick="gvSkBack()">${esc(sk.drill)}</span>`);
  return `<div style="padding:5px 12px;font-size:12.5px;color:var(--blue-d);background:var(--blue-l,#E6F1FB);border-bottom:1px solid var(--line);display:flex;gap:10px;align-items:center;">
    ${crumbs.length?`<span style="color:var(--mut);">${crumbs.join(' / ')} /</span>`:''}${crumb}
    ${sk.drill?`<button class="btn sm ghost" style="padding:1px 8px;font-size:12.5px;" onclick="gvSkBack()">返回${sk.focus ? '实例' : '类型骨架'}</button>`:''}
    <span style="flex:1"></span>
    <span style="color:var(--mut);">点击 🦴 骨架 按钮退出</span>
  </div>`;
}
function graphTypeStats(){
  const m = {};
  graphState.nodes.forEach(n=>{ m[n.entity_type]=(m[n.entity_type]||0)+1; });
  return Object.entries(m).sort((a,b)=>b[1]-a[1]);
}
function graphToggleType(t){
  const v = graphState.view, i = v.types.indexOf(t);
  if(i>=0) v.types.splice(i,1); else v.types.push(t);
  applyGraphViewAndRender();
}
function _branchKind(b){ if(!b) return 'personal'; if(b==='release'||b.startsWith('release/')) return 'release'; if(b==='dev'||b.startsWith('dev/')) return 'dev'; return 'personal'; }
function branchPill(b){
  const k=_branchKind(b);
  // ★ 2026-11-30：旧串 title 属性没闭合（缺 ">），解析器把 </span> 吞进属性值 ⇒ 徽章不可见。
  if(k==='release') return '<span class="st ok" title="release 权威基线（已发布）">🏷 release</span>';
  if(k==='dev') return '<span class="st a" title="dev 分支（待发布 release）">🌿 dev</span>';
  return '<span class="st w" title="个人分支草稿（审核落图后未发布）">🕒 草稿</span>';
}
// 2026-09-10 状态机收口：graphSetStatus 已删——画布固reviewed（入图即确认），状态不可切
function graphToggleIsolated(cb){ graphState.view.hideIsolated=cb.checked; graphApplyView(); graphLayout(); renderGraph(); }
function graphSetLayout(l){ graphState.view.layout=l; graphLayout(); renderGraph(); gvEnsureMinimap(graphState.nodes, graphState.edges); }
function applyGraphViewAndRender(){ graphApplyView(); graphLayout(); renderGraph(); }

// P1-P3-helper-done
// ── P1/P2/P3 图谱页交互辅助（导出下拉／筛选抽屉／浮动状态条／大图上限条）──
// 2026-09-12：截断信息已并入 gv-stat-chip（唯一统计入口），横幅不再单独输出，消除重复统计
function gvLimitBanner(){ return ''; }
function gvUpdateStatusPill(){
  // 2026-09-12 统计唯一入口 = 工具栏 gv-stat-chip（原底部 gvLimitBanner 冗余节点计数已并入此 chip）
  const chip = document.getElementById('gv-stat-chip');
  if(!chip) return;
  const shown = graphState.nodes ? graphState.nodes.length : 0;
  const total = graphState.total || shown;
  const infN = (graphState._infEdges||[]).length;
  const truncated = total > shown && shown > 0;
  const nodeTxt = truncated ? '<b>'+shown+'</b> / '+total : '<b>'+shown+'</b>';
  chip.innerHTML = nodeTxt + ' 节点 · <b>'+(graphState.edges?graphState.edges.length:0)+'</b> 条关系'
    + (infN ? ' · <span style="color:#8A4B00;" title="橙色虚线边（⇢ 后缀）为推理引擎叠加的推断关系，未入库；点击边可查看推导路径">🧠 推断 <b>'+infN+'</b>（<span style="border-bottom:2px dashed #E8912D;">橙虚线</span>）</span>' : '');
  chip.title = truncated ? ('当前节点 ' + shown + ' / 后端匹配 ' + total + '（截断，切换状态或筛选可查看更多）') : (shown + ' 节点 · ' + (graphState.edges?graphState.edges.length:0) + ' 条关系' + (infN ? ' · 含 ' + infN + ' 条叠加推断边（橙色虚线，点击可看推导路径）' : ''));
  chip.style.display = 'inline-block';
}
function gvRenderFilterBadge(){
  const n = document.getElementById('gv-filter-n');
  if(!n) return;
  const v = graphState.view||{};
  // 2026-09-10 米爸裁剪：状态筛选退役，徽标仅统隐藏孤立节点"一
  let c = 0;
  if(v.hideIsolated) c++;
  n.textContent = c ? '('+c+')' : '';
}
function gvToggleMenu(id, ev){
  if(ev){ ev.preventDefault(); ev.stopPropagation(); }
  const panel = document.getElementById(id);
  if(!panel) return;
  const open = panel.style.display !== 'none';
  document.querySelectorAll('.gv-dd-panel').forEach(x=>x.style.display='none');
  panel.style.display = open ? 'none' : 'block';
}
function gvCloseMenu(id){ const el=document.getElementById(id); if(el) el.style.display='none'; }
function gvClearFilters(){
  // 2026-09-10 状态机收口：画布固reviewed（status 不再参与），清除只重置类孤立过滤
  const v = graphState.view;
  v.hideIsolated = false; v.types = [];
  loadGraph();
  gvRenderFilterBadge();
}
function toggleMenu(id, ev){
  if(ev){ ev.preventDefault(); ev.stopPropagation(); }
  const panel = document.getElementById(id);
  if(!panel) return;
  const open = panel.style.display !== 'none';
  document.querySelectorAll('.panel-dd, .gv-dd-panel').forEach(x=>x.style.display='none');
  panel.style.display = open ? 'none' : 'block';
}
document.addEventListener('click', function(e){
  if(!e.target.closest('.gv-dd') && !e.target.closest('.dd')){
    document.querySelectorAll('.panel-dd, .gv-dd-panel').forEach(x=>x.style.display='none');
  } else if(!e.target.closest('.gv-dd')){
    document.querySelectorAll('.gv-dd-panel').forEach(x=>x.style.display='none');
  } else if(!e.target.closest('.dd')){
    document.querySelectorAll('.panel-dd').forEach(x=>x.style.display='none');
  }
});

// 布局算法：分层（拓扑层级，适合需求金字塔/系统分解/ 力导向（F-R 简碰撞避免/ 环形（按类型分组
/* ══ 节点半径（尺寸语义的唯一实现处，2026-11-28 从 25-graphview.js 下移）══
   下移理由：布局层（graphCollide / graphSettleOverlaps）也必须知道半径 ——
   碰撞判定要按「两节点半径之和」算，而不是固定 minD。若半径只定义在渲染层，
   布局层就只能猜一个固定值，这正是残留重叠的根因（见 graphCollide 注释）。
   依赖只有 graphTok，无副作用；渲染层调用同一函数，尺寸不会两处漂移。 */
function gvNodeRadius(n, deg, sel){
  const rBase = n._skel
    ? graphTok('skelBaseR') + Math.min((n._count||1) * graphTok('skelCountStep'), graphTok('skelCountCap'))
    : graphTok('nodeBaseR') + Math.min(((deg && deg[n.id]) || 0) * graphTok('nodeDegStep'), graphTok('nodeDegCap'));
  return sel ? Math.round(rBase * graphTok('nodeSelScale')) : rBase;
}
/* 碰撞消除（环形/力导向/分层布局共用）。
   ⚠ 2026-11-28 修：原签名 graphCollide(nodes, minD) 用**固定**最小中心距，
   而节点半径是 17–33 ⇒ 两个最大节点需要 66 才不重叠，固定 56 时
   **有 10–12 对在数学上不可能被消掉**（真机连跑 6 轮仍停在 10 对，不再下降）。
   现在改为半径感知：每对实际需要的中心距 = max(minD, r_i + r_j + gap)。
   仍兼容旧的 graphCollide(nodes, 56) 调用形态（传数字时按固定值，但同样叠加半径约束）。
   返回被移动的节点对数 —— 外层据此判断是否收敛，不再靠固定轮数猜。 */
function graphCollide(nodes, opts){
  const o = (typeof opts === 'number') ? {minD: opts} : (opts || {});
  const minD = +o.minD || 0;
  const gap = (o.gap == null) ? 6 : +o.gap;
  const radiusOf = (typeof o.radiusOf === 'function') ? o.radiusOf : null;
  let movedPairs = 0;
  for(let i=0;i<nodes.length;i++) for(let j=i+1;j<nodes.length;j++){
    const dx=nodes[i].x-nodes[j].x, dy=nodes[i].y-nodes[j].y;
    const d=Math.sqrt(dx*dx+dy*dy);
    // 半径感知：两个大圆需要更远的中心距
    const need = radiusOf ? Math.max(minD, radiusOf(nodes[i]) + radiusOf(nodes[j]) + gap) : minD;
    /* 完全重合时推力方向未定义（原写 `||0.1` 只兜住了分母，但分子 dx=0 ⇒ 位移恒为 0，
       这对节点会永远叠在一起；真机实测出现过中心距 2.3~4.2px、其中一个根本点不到）。
       修法要分清两件事：**方向**在重合时按索引给一个确定值（黄金角，不用随机数），
       **推力**仍按真实距离 d 算 —— 若把「定方向用的 0.5」当成真实距离参与推力，
       会少推一半，最终只到 need-0.5（真机门禁 C3 就是这么抓到的）。 */
    if(d<need){
      let ux, uy;
      if(d < 1e-6){
        const a = ((i * 2.3999632 + j * 1.6180340) % (Math.PI * 2));
        ux = Math.cos(a); uy = Math.sin(a);
      } else {
        ux = dx/d; uy = dy/d;
      }
      const push=(need-d)/2;
      nodes[i].x+=ux*push; nodes[i].y+=uy*push;
      nodes[j].x-=ux*push; nodes[j].y-=uy*push;
      movedPairs++;
    }
  }
  return movedPairs;
}
/* 重叠消除的**收敛式**解法（彻底版，2026-11-28）。
   三件事必须一起做，缺一个就还会残留重叠：
   ① 迭代到收敛：collide 返回 movedPairs，为 0 即无重叠；上限 40 轮防死循环。
   ② 边界处理用**整体平移**，不用逐点夹紧 —— 逐点夹紧会改变节点间距离：
      真机实测「夹紧一次把最小中心距 53.9 压回 46.6」，等于把刚推开的又压回去，
      于是 collide → 夹紧 → 再重叠 反复振荡，永远收敛不了。
      整体平移只改全局偏移不改相对距离，因此不会破坏任何一对的间距。
   ③ 平移后若包围盒仍超出画布（说明画布塞不下），**扩大画布**后重来，
      而不是把节点硬夹回去 —— 这样也不会因此缩小缩放（节点不会变小）。
   返回 {overlaps, minCenterDist, expanded}，供门禁与排障使用。 */
function graphSettleOverlaps(nodes, edges, W, H){
  if(!nodes || !nodes.length) return { overlaps: 0, minCenterDist: null, expanded: 0 };
  const deg = graphDegreeMap(nodes, edges || []);
  const radiusOf = n => gvNodeRadius(n, deg, false);
  const countOverlaps = () => {
    let c = 0;
    for(let i=0;i<nodes.length;i++) for(let j=i+1;j<nodes.length;j++){
      const d = Math.hypot(nodes[i].x-nodes[j].x, nodes[i].y-nodes[j].y);
      if(d < radiusOf(nodes[i]) + radiusOf(nodes[j])) c++;
    }
    return c;
  };
  const minPairDist = () => {
    let m = Infinity;
    for(let i=0;i<nodes.length;i++) for(let j=i+1;j<nodes.length;j++){
      m = Math.min(m, Math.hypot(nodes[i].x-nodes[j].x, nodes[i].y-nodes[j].y));
    }
    return m === Infinity ? null : m;
  };
  let expanded = 0, Wc = W, Hc = H;
  const maxR = nodes.reduce((m, n)=> Math.max(m, radiusOf(n)), 0);
  const pad = Math.ceil(maxR + 10);          // 边界留白必须 ≥ 最大半径，否则节点被画框切掉
  const opt = { minD: graphTok('nodeCollideMinD'), gap: 6, radiusOf };

  for(let pass = 0; pass < 3; pass++){
    for(let it = 0; it < 40; it++){
      if(graphCollide(nodes, opt) === 0) break;   // 无对可推 ⇒ 收敛
    }
    // 整体平移进画布（不改变任何节点间距离）
    let minX = Infinity, minY = Infinity, maxX = -Infinity, maxY = -Infinity;
    nodes.forEach(n=>{ minX=Math.min(minX,n.x); maxX=Math.max(maxX,n.x); minY=Math.min(minY,n.y); maxY=Math.max(maxY,n.y); });
    const boxW = (maxX - minX) + 2*pad, boxH = (maxY - minY) + 2*pad;
    if(boxW > Wc || boxH > Hc){
      /* 画布塞不下：把坐标整体缩到能装的尺度再收敛（等比缩放不改变「是否重叠」的拓扑，
         但会缩小间距 ⇒ 必须重跑 collide 才能再次满足半径约束）。扩大画布由调用方同步。 */
      expanded++;
      Wc = Math.max(Wc, Math.ceil(boxW));
      Hc = Math.max(Hc, Math.ceil(boxH));
      continue;                                 // 用更大的画布重新收敛
    }
    const dx = pad - minX + Math.max(0, (Wc - boxW)/2);
    const dy = pad - minY + Math.max(0, (Hc - boxH)/2);
    if(Math.abs(dx) > 0.01 || Math.abs(dy) > 0.01) nodes.forEach(n=>{ n.x += dx; n.y += dy; });
    // 平移不改变距离 ⇒ 平移前无重叠则平移后也无重叠；再确认一次以防浮点/边界效应
    if(countOverlaps() === 0) break;
  }
  return { overlaps: countOverlaps(), minCenterDist: minPairDist(), expanded, W: Wc, H: Hc };
}
// 拓扑分层坐标：层自上而下（入0 的根在顶层，沿边逐层下推，环兜底），同层节点横向居中排列—
// 需求金字塔（利益相关方→系统→子系统→单元）与系统分解（卫星→平台/载荷→分系统/设备）的天然结构
function graphLayeredPos(nodes, edges, W, H){
  const inDeg = {}; nodes.forEach(n=>inDeg[n.id]=0);
  edges.forEach(e=>{ if(inDeg[e.target_id]!==undefined) inDeg[e.target_id]++; });
  const layer = {}; const assigned = {};
  let frontier = nodes.filter(n=>!inDeg[n.id]).map(n=>n.id);
  if(!frontier.length) frontier = [nodes[0].id];
  let L = 0;
  const adj = {};
  edges.forEach(e=>{ (adj[e.source_id]=adj[e.source_id]||[]).push(e.target_id); });
  while(frontier.length){
    const next = [];
    frontier.forEach(id=>{
      if(assigned[id]) return; assigned[id]=1; layer[id]=L;
      (adj[id]||[]).forEach(t=>{ if(!assigned[t]) next.push(t); });
    });
    const rest = nodes.filter(n=>!assigned[n.id]);
    if(!next.length && rest.length) next.push(rest[0].id);
    if(!next.length) break;
    frontier = next; L++;
  }
  const byLayer = {};
  nodes.forEach(n=>{ (byLayer[layer[n.id]||0]=byLayer[layer[n.id]||0]||[]).push(n); });
  Object.keys(byLayer).forEach(k=>byLayer[k].sort((a,b)=>a.name.localeCompare(b.name,'zh')));
  const layers = Object.keys(byLayer).map(Number).sort((a,b)=>a-b);
  const maxCol = Math.max(...layers.map(lk=>byLayer[lk].length), 1);
  // 铺满画布：层层间间距按画布尺寸均分（无紧上限，消节点聚中心、四周留；仅保最小间距防极端
  const colW = Math.max(80, W/maxCol);
  const rowH = Math.max(90, H/Math.max(layers.length,1));
  const oy = (H - rowH*layers.length)/2;
  layers.forEach((lk,ri)=>{
    const items = byLayer[lk];
    const ox = (W - colW*items.length)/2;                            // 每层水平居中
    items.forEach((n,ci)=>{ n.x = ox + colW*ci + colW/2; n.y = oy + rowH*ri + rowH/2; });
  });
}
// ── 2026-09-12 展示优化：布局算法切到成熟库（dagre 分层 / cose 力导向），手写算法仅作回退 ──
// 布局结果归一化到画布世界坐标（等比缩放不拉伸，保留现有 pad 语义）
function gvNormalize(nodes, W, H){
  if(!nodes.length) return;
  const xs=nodes.map(n=>n.x), ys=nodes.map(n=>n.y);
  const minX=Math.min(...xs), maxX=Math.max(...xs), minY=Math.min(...ys), maxY=Math.max(...ys);
  const sw=maxX-minX||1, sh=maxY-minY||1, pad=50;
  const sc=Math.min((W-2*pad)/sw,(H-2*pad)/sh);
  nodes.forEach(n=>{ n.x=pad+(n.x-minX)*sc+(W-(maxX-minX)*sc-2*pad)/2; n.y=pad+(n.y-minY)*sc+(H-(maxY-minY)*sc-2*pad)/2; });
}
// 离屏 Cytoscape 布局：headless 实例跑成熟布局（dagre 分层 / cose 力导向）→ 坐标回填 SVG 节点。
// headless + animate:false 在 layout().run() 内同步完成，保持调用方同步路径（graphSetLayout 等）不破；
// 任一环节失败则回退手写算法，不影响上游。输出仍是 n.x/n.y，下游 renderGraph/骨架/连线零改动。
function gvLayoutWith(algo, nodes, edges, opts){
  if(!window.cytoscape || !nodes.length) return false;
  // P1-3 布局参数：调用方可传 opts 覆盖；未传则读 graphState.view.layoutOpts；最后落回默认值。
  // 全部经过硬上限夹紧（斥力 10000–60000 / 迭代 100–800 / 间距 40–200），
  // 防止极端参数把节点弹出画布或让布局跑不完（方案 §P1-3 风险项）。
  const clamp = (v, lo, hi, fb) => { const n = Number(v); return Math.max(lo, Math.min(hi, isFinite(n) ? n : fb)); };
  const src = opts || (graphState.view && graphState.view.layoutOpts) || {};
  const sep = clamp(src.sep, 40, 200, 80);
  const rep = clamp(src.rep, 10000, 60000, 26000);
  const iters = clamp(src.iters, 100, 800, 500);
  const elNodes = nodes.map(n=>({data:{id:String(n.id)}}));
  const elEdges = edges.map((e,i)=>({data:{id:'gve'+i, source:String(e.source_id), target:String(e.target_id)}}));
  let cy = null;
  try{
    cy = cytoscape({headless:true, style:[{selector:'node', style:{'width':70,'height':56}}],
      elements:{nodes:elNodes, edges:elEdges}});
    const opt = (algo==='dagre')
      ? {name:'dagre', animate:false, nodeSep:sep, rankSep:sep+20, rankDir:'TB', edgeSep:Math.max(40, Math.round(sep*0.75)), margin:40}
      : {name:'cose', animate:false, nodeRepulsion:()=>rep, idealEdgeLength:sep+10, gravity:0.85,
         numIter:iters, initialTemp:200, coolingFactor:0.9, randomize:true, padding:40};
    cy.layout(opt).run();
    const pmap = {};
    cy.nodes().forEach(n=>{ pmap[n.id()] = {x:n.position('x'), y:n.position('y')}; });
    cy.destroy(); cy = null;
    let ok = false;
    nodes.forEach(n=>{ const p=pmap[String(n.id)]; if(p){ n.x=p.x; n.y=p.y; ok=true; } });
    return ok;
  }catch(e){
    console.warn('[gvLayoutWith] 布局失败回退手写：', algo, e);
    if(cy){ try{ cy.destroy(); }catch(_){} }
    return false;
  }
}
function graphLayout(){
  const nodes = graphState.nodes, edges = graphState.edges;
  if(!nodes.length) return;
  /* 画布高度自适应（2026-11-28）：原公式「每 4 个节点一排、每排 80px」与画布宽度无关，
     61 个节点在 880 宽的画布上也被算成 16 排 ⇒ 1280 高。而视口只有 ~848×619，
     gvFitView 只能压到 scale≈0.6 —— **这才是「节点看着小」的真正主因**（半径只是表象：
     半径 17 的圆在 0.6 缩放下屏幕直径仅 ~20px）。
     高度按**密度**反推：每个节点预留 (minD×1.6)² 的面积，再摊到画布宽度。
     —— 曾试过「每排 N 个」的写法，取 14 个/排时高只有 460、密度接近 collide 饱和，
        真机出现两节点中心距 2.3px（完全重叠，其中一个点不到）；按面积摊派后
        61 × (56×1.6)² ≈ 494k → 高 ≈ 561，密度约 39%，既有呼吸感又不至于把缩放压回去。
     下限保持 460，避免小图被压成一条。 */
  const _minD = graphTok('nodeCollideMinD');
  const W = graphState.svgW;                          // 必须先取宽度：下面的面积摊派要用它
  const _cell = _minD * 1.6;
  graphState.svgH = Math.max(460, Math.ceil(nodes.length * _cell * _cell / W / 10) * 10);
  const H = graphState.svgH;
  const cx = W/2, cy = H/2;
  const order = (graphState.view.layout==='ring')
    ? nodes.slice().sort((a,b)=>graphColor(a.entity_type).localeCompare(graphColor(b.entity_type)))
    : nodes.slice();
  if(graphState.view.layout==='ring'){
    const R = Math.min(W,H)/2 - 70;
    order.forEach((n,i)=>{ n.x = cx + R*Math.cos(2*Math.PI*i/order.length); n.y = cy + R*Math.sin(2*Math.PI*i/order.length); });
    // 环形布局同样要收敛式消除重叠（原来只跑一轮 collide，节点变大后不够）
    const st = graphSettleOverlaps(nodes, edges, W, H);
    if(st.expanded) graphState.svgH = Math.max(graphState.svgH, st.H);
    return;
  }
  if(graphState.view.layout==='layered'){
    // 成熟分层布局（dagre 离屏）→ 归一；失败回退手写 graphLayeredPos
    if(!gvLayoutWith('dagre', nodes, edges)) graphLayeredPos(nodes, edges, W, H);
    gvNormalize(nodes, W, H);
    /* ⚠ 原实现这里直接 return，**完全没做重叠消除** —— dagre 按节点宽度排版，
       而画布上画的是半径 17–33 的圆，切到「分层」布局就会出现整片贴压。
       现在与力导向走同一条收敛式消除。 */
    const st = graphSettleOverlaps(nodes, edges, W, H);
    if(st.expanded) graphState.svgH = Math.max(graphState.svgH, st.H);
    return;
  }
  // 成熟力导向（cose 离屏）→ 碰撞清除 + 边界夹紧；失败回退手写 graphForcePos
  if(!gvLayoutWith('cose', nodes, edges)){ graphForcePos(nodes, edges, W, H); }
  else { gvNormalize(nodes, W, H); }
  /* 重叠消除（2026-11-28 彻底版）：原实现是「12 轮 collide + 每轮逐点夹紧」，
     两个缺陷叠加导致永远残留 10–12 对重叠：
     ① collide 用固定 minD=56，而两个最大节点需要 66 ⇒ 数学上消不掉；
     ② 每轮都逐点夹紧，把刚推开的节点又压回边界 ⇒ 振荡，收敛不了。
     现在交给 graphSettleOverlaps：半径感知 + 迭代到收敛 + 整体平移（不是逐点夹）。
     若画布塞不下会扩大画布（只增不减），不会把节点硬夹回去。 */
  const settled = graphSettleOverlaps(nodes, edges, W, H);
  if(settled.expanded){
    graphState.svgH = Math.max(graphState.svgH, settled.H);
    // 画布变大后重新归一化一次，让图均匀铺开（否则会挤在左上角）
    gvNormalize(nodes, W, graphState.svgH);
    const again = graphSettleOverlaps(nodes, edges, W, graphState.svgH);
    if(again.expanded) graphState.svgH = Math.max(graphState.svgH, again.H);
  }
  // 诊断用：终态重叠数（0 才算真的解决了；门禁与真机都读这个值）
  graphState._layoutOverlaps = settled.overlaps;
  graphState._layoutMinDist = settled.minCenterDist;
}
// 公共力导向布局：分层坐标初始化 斥力+引力迭代（引力按节点对去重，高密度约束图不会重复拉近）→ 画布归一
function graphForcePos(nodes, edges, W, H){
  if(!nodes.length) return;
  graphLayeredPos(nodes, edges, W, H);
  const idx = {}; nodes.forEach((n,i)=>idx[n.id]=i);
  // 节点对去重：同一对节点多条边（不同关系类型）只算一条引力，避免高密度约束图把节点重复拉
  const pairSet = new Set(), pairs = [];
  edges.forEach(e=>{
    const key = e.source_id < e.target_id ? e.source_id+'|'+e.target_id : e.target_id+'|'+e.source_id;
    if(!pairSet.has(key)){ pairSet.add(key); pairs.push([e.source_id, e.target_id]); }
  });
  const k = Math.sqrt(W*H/Math.max(nodes.length,1));
  for(let it=0; it<60; it++){
    const cool = 1 - it/70;
    for(let i=0;i<nodes.length;i++) for(let j=i+1;j<nodes.length;j++){
      let dx = nodes[i].x-nodes[j].x, dy = nodes[i].y-nodes[j].y;
      const d = Math.sqrt(dx*dx+dy*dy)||1;
      const f = k*k/d * 0.09 * cool;
      nodes[i].x += dx/d*f; nodes[i].y += dy/d*f;
      nodes[j].x -= dx/d*f; nodes[j].y -= dy/d*f;
    }
    pairs.forEach(p=>{
      const a=idx[p[0]], b=idx[p[1]];
      if(a===undefined||b===undefined) return;
      let dx = nodes[b].x-nodes[a].x, dy = nodes[b].y-nodes[a].y;
      const d = Math.sqrt(dx*dx+dy*dy)||1;
      const f = d*d/k * 0.032 * cool;
      nodes[a].x += dx/d*f; nodes[a].y += dy/d*f;
      nodes[b].x -= dx/d*f; nodes[b].y -= dy/d*f;
    });
    if(it%6===5) graphCollide(nodes, graphTok('nodeCollideMinD')*(1-cool*0.4));
  }
  // 画布归一
  const xs = nodes.map(n=>n.x), ys = nodes.map(n=>n.y);
  const minX = Math.min(...xs), maxX = Math.max(...xs), minY = Math.min(...ys), maxY = Math.max(...ys);
  const sw = maxX-minX||1, sh = maxY-minY||1, pad = 50;
  const scale = Math.min((W-2*pad)/sw, (H-2*pad)/sh);
  nodes.forEach(n=>{ n.x = pad + (n.x-minX)*scale + (W-(maxX-minX)*scale-2*pad)/2; n.y = pad + (n.y-minY)*scale + (H-(maxY-minY)*scale-2*pad)/2; });
}
// ── 2026-09-12 从基线同步：把 dev/release 的新增实体/关系拉到当前 personal 分支（git merge：新增采纳、冲突保留本地）──
async function gvSyncFromBaseline(){
  const cur = getCurrentBranch();
  if(isReleaseBranch(cur)){ toast('🔒 发布分支只读，不可同步'); return; }
  const b = (Array.isArray(window._branches)?window._branches:[]).find(x=>x.name===cur);
  const defaultSrc = (b && b.parent_branch) ? (b.parent_branch === cur ? 'dev' : b.parent_branch) : 'dev';
  if(cur === 'dev'){ toast('dev 已是主开发基线，无需从其它分支同步'); return; }
  if(cur === defaultSrc){ /* personal 不应等于 dev；跳过 */ }
  try{
    if(typeof confirm==='function' && !confirm(`从基线分支「${defaultSrc}」同步到当前分支「${cur}」？\n将自动采纳基线新增的实体与关系，已存在但内容不同的将保留本分支（不覆盖本地修改）。`)) return;
  }catch(e){}
  try{
    const r = await api(`/api/branches/${encodeURIComponent(cur)}/sync`, {method:'POST', body: JSON.stringify({source: defaultSrc, adopt_modified: []})});
    if(r && r.ok){
      const conf=(r.entities_conflicts||[]).length;
      const removed=(r.entities_removed_in_source||[]).length;
      toast(`✅ 已从「${r.synced_from}」同步：新增实体 ${r.entities_added}、关系 ${r.relations_added}${r.entities_adopted?`、覆盖 ${r.entities_adopted}`:''}${conf?`、保留冲突 ${conf} 条（未覆盖本分支）`:''}${removed?`、基线已移除 ${removed} 条未删`:''}`);
      loadGraph();
    } else {
      toast('❌ 同步失败：'+(r && r.error || '未知错误'));
    }
  }catch(e){ toast('❌ 同步失败：'+(e.message||String(e))); }
}
async function loadBranchMaturity(branch){
  const el = document.getElementById('br-maturity-pill'); if(!el) return;
  try{
    const b = branch || getCurrentBranch();
    const [c, r] = await Promise.all([
      api('/api/knowledge/graph?branch=' + encodeURIComponent(b) + '&status=candidate').catch(()=>({total_entities:0})),
      api('/api/knowledge/graph?branch=' + encodeURIComponent(b) + '&status=reviewed').catch(()=>({total_entities:0})),
    ]);
    const cand = c.total_entities||0, rev = r.total_entities||0;
    el.title = '当前分支实体成熟度（候选待审 / 已入图确认后）；候选在「数据整理·审核队列」确认后入图';
    el.innerHTML = `<span title="候选态：抽取确认后待审核，审核通过即入图">候<b style="color:var(--amb);">${cand}</b></span>
      <span style="margin:0 7px;color:var(--line);">|</span>
      <span title="已入图：审核通过或图库内手动创建（创建即确认即入图）">已入<b style="color:var(--grn);">${rev}</b></span>`;
  }catch(e){ el.innerHTML = '成熟度统计加载失败'; }
}
async function loadGraph() {
  // 按所选分支（图谱页分支选择器优先，缺省回退工作分支）加载图谱（后端 LIMIT 200 兜底大图谱）
  const br = getCurrentBranch();   // 2026-09-11 单源收口：分支唯一来源 = localStorage.mbse_branch（gv-branch 已下线，graphState.branch 字段同步删除）
  const _prevBranch = graphState._viewBranch;   // P2-2：用于「视角按分支独立」的切换提示
  // 2026-09-10 状态机收口：图谱 = 确认后的数据。画布固定只拉 reviewed（入图即已审核）
  // candidate 在数据整理·审核队列确认后入图，raw_chunk 是抽取管道中间态——两者均不出现在画布
  // ★ 2026-11-30：api() 失败不抛、会 resolve {error}，而这里必须拿到结构化的 {entities,relations}。
  //   旧实现无 try/catch、且只对 g 判空后就直接读 g.entities ⇒ 失败/空响应时要么静默等待，
  //   要么 TypeError 中断整个图谱渲染。改为整体兜底：失败提示 + 保持画布可用。
  let g = null;
  try{
    g = await api('/api/knowledge/graph?branch=' + encodeURIComponent(br) + '&status=reviewed');
    if(!g || g.error) throw new Error((g && g.error) || '图谱数据为空');
  }catch(e){
    toast('图谱加载失败：' + ((e && e.message) || '未知错误'));
    return;
  }
  graphState.total = (g.total_entities != null) ? g.total_entities : 0;
  graphState.all.nodes = (g.entities||[]).map((n,i)=>({...n, x:n.graph_x||0, y:n.graph_y||0}));
  graphState.all.edges = (g.relations||[]).map(r=>({...r, id:r.id}));
  // P1（2026-11-28）：折叠/路径/框选都按节点 id 绑定具体数据集，换数据（切分支/刷新）后必须失效，
  // 否则旧 hidden 集合会把新数据里同名 id 以外的节点全部隐藏。layoutOpts 属用户偏好，保留。
  graphState.fold = null; graphState.path = null; graphState.multiSel = new Set(); graphState.sel = null;
  graphApplyView(); graphLayout(); renderGraph(); gvFitView(); gvEnsureMinimap(graphState.nodes, graphState.edges);   // 限高画布 + 缩略图总览同步
  gvLoadViews();  // 子图下拉（模板来源文档/已存子图）随图谱加载刷新
  // P2-2：视角按分支独立保存 —— 切分支时如实提示上一个分支还存着 N 个，避免用户以为「视角丢了」
  graphState._viewBranch = br;
  if(_prevBranch && _prevBranch !== br){
    const _n = gvListSavedViews(_prevBranch).length;
    if(_n) toast('ℹ 分支已切到「' + br + '」：视角按分支独立保存（「' + _prevBranch + '」有 ' + _n + ' 个，切回后可恢复）');
  }
  loadBranchMaturity(br);  // P1-②：按分支展示成熟度统计联动
  loadBranchCtxBar();      // GitHub 式分支上下文条：ahead/behind + 最近提交 + 进行 MR + 发起 MR
  renderEntityTree();      // 三栏化：左栏实体树随图谱数据刷新（类型继承树 + 实例挂载）
}
// ── 工作分支切换（闭环：分支选择 建模/导入/文档/实体/图谱/检索均基于当前分支）──
let RELEASE_BRANCH_NAMES = ['release'];   // 已发布（release）分支名缓存：写守卫 + 顶部选择器过滤用
function getCurrentBranch() {
  const saved = localStorage.getItem('mbse_branch');
  return saved || 'personal';   // 默认工作分支=个人分支（不存在时 initGlobalBranch 回退 dev）
}
function isReleaseBranch(name) {
  return RELEASE_BRANCH_NAMES.includes(name) || name === 'release' || (name||'').startsWith('release/');
}
// ── SysML v1/v2 视图预览（视图投SVG 渲染）──
let SVM_TYPES = [];
