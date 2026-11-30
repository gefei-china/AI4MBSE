/* UX 埋点采集（规范 §11 评估体系）—— 2026-10-03
 * 前端行为事件 → 批量上报 /api/ux-metrics；summary 聚合见 repositories/ux_metrics_repo.py。
 *
 * 纪律（遥测三不）：
 * · 不阻塞 —— 采集与上报全部 try/catch 静默，任何异常不影响主链路；
 * · 不重试 —— 上报失败直接丢批（防放大：遥测风暴比丢数据更伤）；
 * · 不打扰 —— 批量 10 条或 4s 定时合并为一次请求，pagehide 时 sendBeacon 兜底。
 *
 * 六指标数据源：
 *   task_done / task_error（handleSSE 收口）→ 完成率、中断率基数
 *   interrupt（stopStream）                → 主动中断率
 *   clarify_shown / clarify_answered / clarify_skipped → 澄清命中率
 *   confirm_shown / confirm_decided        → 内联确认闸门转化（附赠）
 *   scroll_force（reason: user|clarify）   → 抢滚动守护（其余 reason 恒 0，>0 即 §8.4 红线被破坏）
 */
let _uxBuf = [];
let _uxTimer = 0;

function uxTrack(event, detail){
  try{
    _uxBuf.push({event: event,
                 conversation_id: (typeof currentConvId !== 'undefined' && currentConvId) || 0,
                 detail: detail ? JSON.stringify(detail).slice(0, 500) : ''});
    if(_uxBuf.length >= 10) uxFlush();
    else if(!_uxTimer) _uxTimer = setTimeout(uxFlush, 4000);
  }catch(e){}
}

async function uxFlush(){
  if(_uxTimer){ clearTimeout(_uxTimer); _uxTimer = 0; }
  const batch = _uxBuf; _uxBuf = [];
  if(!batch.length) return;
  try{
    if(typeof navigator !== 'undefined' && navigator.sendBeacon){
      // 页面卸载场景 fetch 会被杀 —— Beacon 兜底；后端该端点无权限门，可直投
      const ok = navigator.sendBeacon('/api/ux-metrics',
        new Blob([JSON.stringify({events: batch})], {type: 'application/json'}));
      if(ok) return;
    }
    // ★ 2026-11-30：这里**不能**复用 api()。api() 在收到 401 时会清登录态并
    //   location.href 跳登录页；埋点是「不打扰」链路，绝不能因为一次遥测请求
    //   把正在使用的用户踢走（不支持 sendBeacon 的浏览器才会走到这条分支，但风险真实）。
    //   裸 fetch + keepalive + 静默失败，符合遥测三不。
    if(typeof fetch === 'function'){
      await fetch('/api/ux-metrics', {
        method: 'POST',
        headers: {'Content-Type': 'application/json'},
        body: JSON.stringify({events: batch}),
        credentials: 'same-origin',
        keepalive: true,
      }).catch(()=>{});
    }
  }catch(e){ /* 静默丢批（遥测纪律） */ }
}

if(typeof window !== 'undefined'){
  window.addEventListener('pagehide', ()=>{ if(_uxBuf.length) uxFlush(); });
}
