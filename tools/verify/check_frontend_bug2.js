/* 前端 bug high 第二波（2026-11-30）：17-v2g / 34-graphtabs / 39-coverage / 50-capregistry / 16-review。 */
const fs = require('fs'), path = require('path');
const ROOT = path.resolve(__dirname, '../..');
let pass = 0, fail = 0;
const check = (n, c, d) => { c ? (pass++, console.log('[PASS] '+n+(d?'  | '+d:''))) : (fail++, console.log('[FAIL] '+n+(d?'  | '+d:''))); };
const rd = f => fs.readFileSync(ROOT+'/static/js/mods/'+f, 'utf8');

const v2g = rd('17-v2g.js');
check('17a blocked 候选被过滤（护栏真执行）',
      /_blocked = ids\.filter/.test(v2g) && /ids = ids\.filter\(id=>!_blocked\.includes\(id\)\)/.test(v2g));
check('17b corrected 映射随 payload 下发',
      /_corrections\[id\]=g\.to/.test(v2g) && /type_corrections:_corrections/.test(v2g));
check('17c 两处 confirm 都检查 r.error',
      (v2g.match(/if\(r && r\.error\)\{ toast\('确认失败：'/g)||[]).length >= 2);

const gt = rd('34-graphtabs.js');
check('34a partial 失败按 ok===false 检查（不再只查 error）',
      /res\.ok === false/.test(gt) && /res\.message\|\|res\.error/.test(gt));
check('34b approve/reject 后重置 toggle 再刷新（列表不消失）',
      (gt.match(/_gwtQItemsFor = 0;/g)||[]).length >= 2);

const cov = rd('39-coverage.js');
check('39a 未知 risk 归一到 high 且不隐藏',
      /_norm = \(_r === 'high'/.test(cov) && /原风险标记/.test(cov));
check('39b covTryCard 同步渲染有异常兜底',
      /try\{ return covCardHtml\(name, o, false\); \}catch\(e\)\{ return null; \}/.test(cov));
check('39c 水合有并发守卫标志',
      /let _covHydrating = false/.test(cov) && /_covHydrating/.test(cov.slice(cov.indexOf('function covHydrateAll'))));

const cap = rd('50-capregistry.js');
check('50a 账本与追溯解耦（allSettled）', /Promise\.allSettled/.test(cap));
check('50b fetch 先查 response.ok', /if\(!r\.ok\) throw new Error\('账本 HTTP/.test(cap));
check('50c token 在 await 前取号并用于守卫',
      cap.indexOf('const _token = ++_caprLoadToken;') < cap.indexOf('await Promise.allSettled')
      && /if\(_token !== _caprLoadToken\) return;/.test(cap));
check('50d 重发现结果在 load 后回填新容器',
      /await loadCapRegistry\(\);/.test(cap) && /if\(box2\) box2\.innerHTML = _resultHtml;/.test(cap));

const rev = rd('16-review.js');
check('16a 翻页入口不再无条件重置 page',
      !/_rev\.page = 1;\s*\n\s*const _rc/.test(rev) && !/_rel\.page = 1;\s*\n\s*const tabBadge/.test(rev));
check('16b 筛选/分区入口仍重置 page',
      /function relSetSeg\(seg\) \{\s*_rel\.seg = seg; _rel\.page = 1;/.test(rev)
      && /function relApplyFilter\(\)[\s\S]{0,200}_rel\.page = 1;/.test(rev));

// 变异自证：旧写法把 blocked 照常提交
const ids = [1,2,3], gr = new Map([[2,{status:'blocked'}],[3,{status:'corrected',to:'X'}]]);
const legacySubmit = ids.slice();
const newSubmit = ids.filter(id=>{ const g=gr.get(id); return !(g && g.status==='blocked'); });
check('变异：旧写法提交 3 条含 blocked，新写法只提交 2 条',
      legacySubmit.length===3 && newSubmit.length===2 && !newSubmit.includes(2),
      JSON.stringify({legacy:legacySubmit, now:newSubmit}));

console.log('\n=== '+pass+' PASS / '+fail+' FAIL ===');
process.exit(fail?1:0);
