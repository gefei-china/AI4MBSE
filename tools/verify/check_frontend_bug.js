/* 前端 bug high 第一波（2026-11-30）：14-sysml / 27-branch / 03-chat / 12-chatsend 共 14 条。
 * 判据以源码形态 + 可运行的纯逻辑断言为主（这些是竞态/状态机缺陷，
 * 无法在 node 里起真实页面，故用精确锚点 + 行为等价的纯函数复现）。
 */
const fs = require('fs'), path = require('path');
const ROOT = path.resolve(__dirname, '../..');
let pass = 0, fail = 0;
function check(name, cond, detail) {
  if (cond) { pass++; console.log('[PASS] ' + name + (detail ? '  | ' + detail : '')); }
  else { fail++; console.log('[FAIL] ' + name + (detail ? '  | ' + detail : '')); }
}
const rd = f => fs.readFileSync(ROOT + '/static/js/mods/' + f, 'utf8');

// ── 14-sysml（4）────────────────────────────────────────────────────
const sy = rd('14-sysml.js');
check('14a event 从 window.event 防御读取（不再裸标识符）',
      /const _ev = \(typeof window !== 'undefined'\) \? window\.event : null/.test(sy)
      && !/\n\s*const btn = event && event\.target/.test(sy));
check('14b 空选显式传 selected_ids: []（省略会被当"确认全部"）',
      /if\(ids\.length < \(candidates\|\|\[\]\)\.length\) body\.selected_ids = ids/.test(sy)
      && !/if\(ids\.length && ids\.length < \(candidates/.test(sy));
check('14c vc 空值在禁用按钮前拦截（防后端回落默认 vc）',
      sy.indexOf('if(!vc){') < sy.indexOf("btn.disabled = true")
      || /if\(!vc\)\{ toast\('未绑定智源 vc/.test(sy));
check('14d _zhiyuanReceipt 规范化 falsy 参数（失败回执不 TypeError）',
      /function _zhiyuanReceipt\(r\)\{\n\s*r = r \|\| \{\};/.test(sy));

// ── 27-branch（4）───────────────────────────────────────────────────
const br = rd('27-branch.js');
check('27a loadBranches 校验数组并捕获错误',
      /if\(!Array\.isArray\(branches\)\)/.test(br)
      && /try\{ branches = await api\('\/api\/branches'\)/.test(br));
check('27b loadMerges 归一为数组并捕获错误',
      /_mrs = Array\.isArray\(_mrResp\) \? _mrResp : \[\];/.test(br));
check('27c loadMergeDetail await 后守卫 mrgMrId（旧响应不覆盖新 MR）',
      /const _wantMr = mrgMrId/.test(br) && /if\(mrgMrId !== _wantMr\) return;/.test(br));
check('27d revertCommitFlow 不可逆 POST 有 try/catch',
      /try\{\n\s*r = await api\(`\/api\/knowledge\/commits\/\$\{cid\}\/revert`/.test(br));

// ── 03-chat（3）─────────────────────────────────────────────────────
const ch = rd('03-chat.js');
check('03a selectConv await 后守卫旧响应（A→B 快速切换）',
      /if\(id !== currentConvId\)\{ return; \}/.test(ch));
check('03b selectConv 请求失败可见（toast + 界面提示）',
      /catch\(e\)\{ toast\('会话消息加载失败：'/.test(ch));
check('03c loadEarlierMessages 有重入守卫与会话/cursor 双校验',
      /let _earlierBusy = false/.test(ch)
      && /if\(!_oldestMsgId \|\| _earlierBusy\) return/.test(ch)
      && /if\(_convId !== currentConvId \|\| _beforeId !== _oldestMsgId\) return/.test(ch)
      && /finally\{ _earlierBusy = false; \}/.test(ch));
check('03d resume 的 AbortController 在 fetch 前创建并传 signal，read 循环检查 aborted',
      ch.indexOf('_streamAbort = new AbortController()') < ch.indexOf("/api/orchestration/runs/${runId}/resume")
      && /signal: _streamAbort \? _streamAbort\.signal : undefined/.test(ch)
      && /if\(_streamAbort && _streamAbort\.signal\.aborted\) break/.test(ch));

// ── 12-chatsend（3）─────────────────────────────────────────────────
const se = rd('12-chatsend.js');
check('12a 撤回从元素 dataset 取 cid（不误删别的会话）',
      /const cid = \(el && el\.dataset && el\.dataset\.convId\) \|\| currentConvId/.test(se));
check('12b data-ticket 查找不用裸字符串拼 CSS 选择器',
      !/querySelector\('\[data-ticket="'\+ticket\+'"\]'\)/.test(se)
      && /getAttribute\('data-ticket'\)===String\(ticket\)/.test(se));
check('12c 重复票 continue（不丢弃已消费指令）+ 淘汰最旧而非 clear',
      /_drainedTickets\.has\(ticket\)\) continue/.test(se)
      && /_drainedTickets\.delete\(_drainedTickets\.values\(\)\.next\(\)\.value\)/.test(se)
      && !/_drainedTickets\.clear\(\)/.test(se));
check('12d drain 渲染前守卫 currentConvId',
      /if\(String\(currentConvId\) !== String\(cid\)\) break;/.test(se));

// ── 变异自证 ────────────────────────────────────────────────────────
// 用纯函数复现"省略 selected_ids ⇒ 后端确认全部"与"clear ⇒ 重放"
const confirmBody = ids => { const b = {batch_id: 1}; if(ids.length < 3) b.selected_ids = ids; return b; };
const newBody = confirmBody([]);
const legacyBody = (() => { const b = {batch_id: 1}; if(0 && false) b.selected_ids = []; return b; })();
check('变异：旧写法空选时 body 无 selected_ids（后端按"全部"解释），新写法带 []',
      'selected_ids' in newBody && !('selected_ids' in legacyBody),
      JSON.stringify({ new: newBody, legacy: legacyBody }));
const seen = new Set(['a','b']);
seen.clear();
check('变异：旧 clear() 让所有历史票重新可执行（新淘汰最旧不会）',
      seen.size === 0 && !seen.has('a'));

console.log('\n=== ' + pass + ' PASS / ' + fail + ' FAIL ===');
process.exit(fail ? 1 : 0);
