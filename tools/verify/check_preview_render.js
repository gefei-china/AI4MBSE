// 校验 preview_ctxconfig_page.py 产物的**真实可渲染性**：不是看文件大小，
// 而是把页面里的脚本抽出来、在 DOM 桩上跑一遍，断言渲染结果。
//
// 用法: node tools/verify/check_preview_render.js <产物.html>
// 断言：脚本段数 / 每字段归属已定义簇 / 每簇至少 1 字段 / 每簇 checks 键都存在于 CTX_CHECKS /
//       取值无 NaN / 逐簇可视化与校验文案无 undefined / 真调一次 loadCtxConfig 的面板数 = 簇数 /
//       渲染产物里没有未转换的 markdown 粗体 **（本工程无 markdown 解析器）
//
// 2026-09-26：原断言把「簇数=7 / 字段数=32 / 面板数=7」**写死**，簇一增加就整条误报
//   （实测已漂移到 9 簇 / 43 字段而无人发现，校验等于失效）。改为**内部一致性**断言：
//   计数一律从模块自身取，校验真正的结构不变式。
const fs = require('fs');
const html = fs.readFileSync(process.argv[2], 'utf8');

const scripts = [...html.matchAll(/<script>([\s\S]*?)<\/script>/g)].map(m => m[1]);
if (scripts.length !== 3) { console.error('❌ 期望 3 段脚本，实际 ' + scripts.length); process.exit(1); }

// 极小 DOM 桩：只实现本页用到的 id 查找 + scrollIntoView
const stores = {};
const mkEl = () => ({
  innerHTML: '', value: '', textContent: '', style: {},
  scrollIntoView() {}, getAttribute: () => null,
});
global.document = {
  getElementById(id) { return stores[id] || (stores[id] = mkEl()); },
  styleSheets: [],
};
// ★ 2026-12-01（rest 扫描 high）：旧写法 `() => 0` 把回调整个丢掉——页面代码里
//   任何 `await new Promise(r => setTimeout(r, ms))` 永远 pending，后续分支被
//   静默跳过 ⇒ 门禁在"半执行"状态下仍可能全绿。用微任务同步放行回调，
//   语义等价于"定时器立即到期"，Promise 链能走完，且测试不需要真等待。
global.setTimeout = (fn, ms, ...a) => { if (typeof fn === 'function') queueMicrotask(() => fn(...a)); return 1; };
global.clearTimeout = () => {};

const fn = new Function(scripts.join('\n')
  + '\nreturn {CTX_CFG_CLUSTERS, CTX_CFG_FIELDS, CTX_CHECKS, ctxViz, ctxReadVals, loadCtxConfig};');
const M = fn();

const fails = [];
const ck = (cond, msg) => { if (!cond) fails.push(msg); };

const ids = new Set(M.CTX_CFG_CLUSTERS.map(c => c.id));
ck(M.CTX_CFG_CLUSTERS.length > 0 && M.CTX_CFG_FIELDS.length > 0, '簇/字段清单为空');
// 字段必须归属一个已定义的簇（拼错 cluster 会渲染成孤儿字段）
for (const f of M.CTX_CFG_FIELDS) ck(ids.has(f.cluster), '字段 ' + f.key + ' 的簇不存在: ' + f.cluster);
// 每个簇至少 1 个字段（空簇会渲染成一个空面板）
for (const c of M.CTX_CFG_CLUSTERS) {
  ck(M.CTX_CFG_FIELDS.some(f => f.cluster === c.id), '簇 ' + c.id + ' 没有任何字段（会渲染空面板）');
  // 簇引用的校验器必须存在（键拼错会让校验静默失效，正是本工具最该拦的一类）
  for (const k of (c.checks || [])) ck(!!M.CTX_CHECKS[k], '簇 ' + c.id + ' 引用了不存在的校验器: ' + k);
  if (c.viz && c.viz !== 'none') ck(typeof M.ctxViz === 'function', 'ctxViz 不存在');
}

(async () => {
  // 先跑真实入口：它会把 schema 存进模块内的 _ctxSchema，取值才不是空
  await M.loadCtxConfig();
  const body = stores['ctx-cfg-body'];
  const panels = (body.innerHTML.match(/class="panel"/g) || []).length;
  ck(panels === M.CTX_CFG_CLUSTERS.length,
     '渲染面板数应等于簇数 ' + M.CTX_CFG_CLUSTERS.length + '，实际 ' + panels);
  ck(!/undefined|NaN|加载失败/.test(body.innerHTML), '面板 HTML 含 undefined/NaN/加载失败');
  ck(!/\*\*/.test(body.innerHTML), '面板 HTML 含未转换的 markdown 粗体 **');

  const v = M.ctxReadVals();
  for (const k of Object.keys(v)) {
    ck(v[k] !== undefined && v[k] !== null && !Number.isNaN(v[k]), '取值异常 ' + k + '=' + v[k]);
  }

  // ── 2026-10-27（截断清单）本页必须表达的语义 ──────────────────────────────
  // 只断言"字段在清单里"不够：用户在界面上看到的是**渲染后的文案**。
  // ① 「单条消息上限」默认 0 = 不限 —— 渲染出来必须出现"不限"，不能显示成 "0 字符"
  //    （0 字符会被理解成"什么都不给"，与实现相反的误读）。
  // ② 新增的「语义拉回·分角色配额」必须真的在页面上（否则用户改不了它）。
  ck(M.CTX_CFG_FIELDS.some(f => f.key === 'context.topic_retrieve_per_role_cap'),
     '缺少字段 context.topic_retrieve_per_role_cap（分角色配额无法在界面调整）');
  const splitViz = M.ctxViz(M.CTX_CFG_CLUSTERS.find(c => c.id === 'split'), v);
  ck(/不限/.test(splitViz), '历史分配视图未把「单条消息上限=0」渲染成"不限"');
  ck(!/>0 字符</.test(splitViz), '历史分配视图把 0 渲染成了 "0 字符"（语义相反）');
  ck(/分角色配额|每角色/.test(splitViz), '历史分配视图未展示「分角色配额」');
  ck(/单条消息上限/.test(body.innerHTML), '字段标签未更新为「单条消息上限」');

  let htmlOut = '';
  for (const c of M.CTX_CFG_CLUSTERS) {
    // viz:'none' 的簇（融合公式与补召）有意不画耦合图，只要不抛错即可
    const viz = M.ctxViz(c, v);
    ck(typeof viz === 'string', '簇 ' + c.id + ' 可视化返回非字符串');
    ck(!!viz || c.viz === 'none', '簇 ' + c.id + '（viz=' + c.viz + '）未产出可视化');
    htmlOut += viz;
    for (const k of (c.checks || [])) {
      const r = M.CTX_CHECKS[k](v);
      ck(Array.isArray(r) && r.length > 0, '校验器 ' + k + ' 无返回');
      for (const x of r) {
        ck(['err', 'warn', 'ok', 'info'].includes(x.level), '校验等级非法: ' + x.level);
        htmlOut += x.text;
        ck(!/undefined|NaN/.test(x.text), '校验文案含 undefined/NaN: ' + x.text);
      }
    }
  }
  ck(!/undefined|NaN/.test(htmlOut), '渲染产物含 undefined/NaN');

  if (fails.length) {
    console.error('❌ ' + fails.length + ' 项失败：\n  ' + fails.join('\n  '));
    process.exit(1);
  }
  console.log('✅ 预览渲染校验通过：' + M.CTX_CFG_CLUSTERS.length + ' 簇 / '
    + M.CTX_CFG_FIELDS.length + ' 字段 / ' + panels + ' 面板 / 无 undefined');
})();
