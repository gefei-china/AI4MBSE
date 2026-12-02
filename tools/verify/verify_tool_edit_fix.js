// CI-OPTIONAL: [local] tier=local（见 tools/gates_manifest.json）：真实浏览器门禁——需本机 Chromium（agent-browser）+ 8000 真实服务/真库，CI runner 无该组合 ⇒ 本机跑；改法须同步改清单 tier 并接线，不允许只删这行
// 修复验证：能力中心点「编辑」→ 应显示「编辑工具 #xxxx」+ 完整数据
// ★ 2026-12-02（rest 扫描 high）三处硬伤：
//   ① spawnSync 结果被丢弃——BIN 不存在/崩溃/180s 超时与"跑成功"不可区分，
//     输出空串也照样走完 ⇒ 门禁形同虚设。现在检查 result.error/status 并标记 [AB-ERR]。
//   ② 从不设非零退出码——T1..T13 只是 console.log，「验证失败」与「验证通过」退出码相同。
//     现在解析 T 系列结果计算 verdict，失败 exit(1)。
//   ③ BIN/OUT 硬编码机器路径——改由环境变量 AGENT_BROWSER_BIN / MBSE_REPO 覆盖，
//     默认回落到仓库相对路径与本机已知安装点。
const { spawnSync } = require("child_process");
const fs = require("fs"); const path = require("path");
const REPO = process.env.MBSE_REPO || path.resolve(__dirname, "..", "..");
const BIN = process.env.AGENT_BROWSER_BIN
  || "C:/Users/gefei/AppData/Roaming/npm/node_modules/agent-browser/bin/agent-browser.js";
const OUT = path.join(REPO, "outputs");
const TMP = __dirname; let seq = 0;
function ab(...args) {
  const o = path.join(TMP, `_ab_out_${seq}.txt`), e = path.join(TMP, `_ab_err_${seq}.txt`); seq++;
  const r = spawnSync(process.execPath, [BIN, ...args],
                      { stdio: ["ignore", fs.openSync(o, "w"), fs.openSync(e, "w")], timeout: 180000 });
  let out = (fs.existsSync(o) ? fs.readFileSync(o, "utf8") : "")
          + (fs.existsSync(e) ? fs.readFileSync(e, "utf8") : "");
  out = out.trim();
  // spawnSync 失败必须可见：缺二进制 / 命令非零退出 / 超时，不能静默变空串
  if (r.error) out += `\n[AB-ERR] ${r.error.code || ""} ${r.error.message}`;
  else if (r.status !== 0) out += `\n[AB-ERR] exit=${r.status}${r.signal ? " signal=" + r.signal : ""}`;
  return out;
}
const step = (l, v) => console.log(`[${l}]\n${String(v).slice(0, 3000)}\n`);

try {
  ab("open", "http://127.0.0.1:8000");
  ab("wait", "--load", "networkidle");

  // 用 --no-cache 强制取新 JS
  const P = `(async()=>{
    window.__errs=[]; window.addEventListener('error',e=>window.__errs.push('ERR:'+e.message));
    const sleep=ms=>new Promise(r=>setTimeout(r,ms));
    const L=[];
    document.querySelector('a[data-page="studio"]').click(); await sleep(1200);
    document.querySelector('[data-pane="st-mcp"]').click(); await sleep(4000);
    // 断言1：_toolsCache 已预热
    let n=-1; try{ n = Array.isArray(_toolsCache)?_toolsCache.length:-1; }catch(e){}
    L.push('[T1] _toolsCache 长度 = '+n+'  (期望 >0)');
    // 断言2：点第一个「编辑」
    const eb=[...document.querySelectorAll('button')].filter(b=>/编辑/.test(b.textContent||'')&&/capEdit/.test(b.getAttribute('onclick')||''));
    L.push('[T2] capEdit 按钮数 = '+eb.length);
    if(!eb.length){ L.push('!! 无编辑按钮'); return L.join('\\n'); }
    const oc=eb[0].getAttribute('onclick');
    L.push('[T3] 点击 '+oc);
    eb[0].click(); await sleep(1800);
    const ttl=(document.getElementById('tool-modal-title')||{}).textContent;
    const g=id=>{const el=document.getElementById(id);return el?((el.value===undefined?'':el.value)):'NULL';};
    L.push('[T4] 弹窗标题 = '+JSON.stringify(ttl)+'  (期望「编辑工具 #xxxx」)');
    L.push('[T5] f-tool-name = '+JSON.stringify(g('f-tool-name')));
    L.push('[T6] f-tool-desc = '+JSON.stringify(g('f-tool-desc')).slice(0,140));
    L.push('[T7] f-tool-channel = '+JSON.stringify(g('f-tool-channel')));
    L.push('[T8] f-tool-schema 长度 = '+(g('f-tool-schema')+'').length+'  (期望 >0)');
    const cb=(document.getElementById('tool-channel-body')||{}).textContent||'';
    L.push('[T9] 执行通道区文本 = '+JSON.stringify(cb.trim().slice(0,180)));
    const pb=document.getElementById('tool-params-body');
    const rows=pb&&pb.querySelector('tbody')?pb.querySelector('tbody').rows.length:0;
    L.push('[T10] 输入参数行数 = '+rows+'  (期望 >0)');
    L.push('[T11] 输入参数区内容 = '+JSON.stringify(((pb||{}).textContent||'').trim().slice(0,200)));
    const mb=document.getElementById('tool-meta-box');
    L.push('[T12] 只读元数据 disp = '+(mb?mb.style.display:'NULL')+'  (期望 非 none)');
    L.push('[T13] 名称是否禁用(编辑态) = '+((document.getElementById('f-tool-name')||{}).disabled));
    L.push('[errs] '+JSON.stringify(window.__errs));
    return L.join('\\n');
  })()`;
  const verifyOut = ab("eval", P);
  step("verify", verifyOut);
  step("shot", ab("screenshot", OUT + "/verify_tool_edit_fixed.png"));

  // ── verdict：机器可判的退出码（旧版从不设非零 ⇒ 失败与成功同码）──
  // 注意 ab("eval") 返回的是 eval 结果的 JSON 字面量：引号是 \" 转义形态。
  const t1 = /_toolsCache 长度 = (\d+)/.exec(verifyOut),
        t4 = /弹窗标题 = \\?"编辑工具 #\d+/.exec(verifyOut);
  const t8 = /f-tool-schema 长度 = (\d+)/.exec(verifyOut), t10 = /输入参数行数 = (\d+)/.exec(verifyOut);
  // disp='' = 默认可见；只有 'none'（显式隐藏）与 'NULL'（元素不存在）算失败
  const m12 = /只读元数据 disp = ([^\n]*)/.exec(verifyOut);
  const t12v = m12 ? m12[1].trim() : null;
  const t12ok = m12 && t12v !== "none" && t12v !== "NULL";
  const errs = /\[errs\] (\[[^\]]*\])/.exec(verifyOut);
  const checks = [
    ["agent-browser 全程无错误", !verifyOut.includes("[AB-ERR]")],
    ["T1 _toolsCache 已预热", !!t1 && +t1[1] > 0],
    ["T4 编辑弹窗标题为「编辑工具 #xxxx」", !!t4],
    ["T8 schema 非空", !!t8 && +t8[1] > 0],
    ["T10 参数行 > 0", !!t10 && +t10[1] > 0],
    ["T12 只读元数据可见", t12ok],
    ["无页面 JS 错误", !!errs && errs[1] === "[]"],
  ];
  let bad = 0;
  console.log("[verdict]");
  for (const [name, ok] of checks) { console.log(`  ${ok ? "PASS" : "FAIL"} ${name}`); if (!ok) bad++; }
  console.log(`结果：${checks.length - bad} pass / ${bad} fail`);
  // 用 exitCode 而非 process.exit：exit 会跳过 finally ⇒ ab("close") 不执行
  process.exitCode = bad ? 1 : 0;
} finally {
  ab("close");   // 异常路径也必须收会话，防 agent-browser 会话泄漏
}
