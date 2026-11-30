// ── 设置·AI 上下文管理（st-ctx tab）──
// 2026-09-14：T6 token 预算 + 历史压缩 + 语义拉回（embedding/bigram 双路）配置入口。
// 2026-09-21 P1-4b：**按耦合度重组为参数簇**（原 4 个松散分区），簇内项强相关、
//   必须同屏调（改一个必须看另一个），并为每簇提供"耦合关系可视化 + 约束校验"。
// 2026-09-26：新增「🧠 长期记忆」簇（第 10 簇），暴露 memory.* 六项（含新增 scope_boost/backend）；
//   渲染器补 type:'str' 文本输入（作用域加成/后端名是字符串而非数字）。
//   依据：docs/AI上下文配置项-依据与行业对标-20260921.md（含各项行业对标值与理想区间）。
// 数据源：GET /api/system/config/schema（core/config.py CONFIG_SCHEMA，含当前值/默认值）；
// 保存：PUT /api/system/config/static → core.config.save_override（写 ~/.workbuddy/mbse_config.json 并即时 reload）。
// 每项配置附「📖 解读」与「⚖️ 调整影响」，字段定义是唯一事实源。

// ══ 参数簇定义 ══════════════════════════════════════════════════════════════
// viz：该簇顶部渲染的耦合关系视图（funnel/weights/order/budget/split/dual）
// checks：该簇的约束校验器 key
const CTX_CFG_CLUSTERS = [
  {
    id: 'funnel', title: '🎯 检索漏斗分层（四层逐级收窄）', viz: 'funnel', checks: ['ladder'],
    hint: '🔗 这四项是<b>同一条漏斗</b>的四个截面，改任何一个都会改变其余层的实际容量，必须一起看：'
      + '每路召回 → RRF 融合池 → 送 LLM 重排 → 注入 prompt。行业标准是「广召回 20–50 → 重排 20–50 → 窄注入 3–8」。',
  },
  {
    id: 'route', title: '🧭 图谱路由判定（三因子加权 + 阈值）', viz: 'weights', checks: ['weights'],
    hint: '🔗 三个权重先合成「图谱置信度」，再与路由阈值比较决定走向：≥阈值走纯图路由（跳过向量检索），'
      + '否则向量混合检索补召。<b>权重合计必须 ≈1.0</b>，否则置信度量纲失衡、阈值失去意义。',
  },
  {
    id: 'conf', title: '🏷️ 命中置信分级（展示用序关系）', viz: 'order', checks: ['order'],
    hint: '🔗 两项定义「高/中/低」两处分界，<b>必须满足 高 > 中</b>。仅影响引用与 recall_reason 的展示，不改检索排序。',
  },
  {
    id: 'fuse', title: '🔀 融合公式与补召', viz: 'none', checks: ['hyde'],
    hint: '🔗 RRF 是融合主公式，HyDE 是叠加其上的补充分。<b>补充分权重设 0 与关闭补召开关语义重叠</b>，'
      + '两者只留一个表达即可（建议用开关）。',
  },
  {
    id: 'budget', title: '📦 上下文 Token 预算（两套口径）', viz: 'budget', checks: ['budget'],
    hint: '🔗 检索区与历史区<b>共享同一个上下文窗口</b>，此消彼长。此处提供两套口径：'
      + '绝对值（token 数）与占比制（窗口百分比）。<b>占比 > 0 时覆盖绝对值</b>（换模型自适应），占比 = 0 时用绝对值。',
  },
  {
    id: 'split', title: '📜 历史注入内分配（瓜分历史区预算）', viz: 'split', checks: [],
    hint: '🔗 这七项<b>共同瓜分历史区预算</b>，注入顺序与占比是固定结构：当前话题原文（约 50%）→ 语义拉回片段（用至 75%）'
      + '→ 其他话题摘要（剩余）。<b>2026-10-27 起「单条消息上限」默认 0 = 不限</b> —— '
      + '原因是原 1500 字固定上限把 21.7% 的历史消息裁掉（含用户贴的代码），'
      + '而历史预算实测只用了 18.5%；现在改由「预算 + 用户/助手分级份额」决定长度，裁剪必带标记。',
  },
  {
    id: 'dual', title: '🔍 语义判定双路阈值（同量纲对照）', viz: 'dual', checks: ['dual'],
    hint: '🔗 embedding 与 bigram 两路<b>量纲完全不同</b>（BGE 类中文模型相关文本 0.5+、无关 0.2 以下；bigram 量纲小得多），'
      + '所以同一判定要两套阈值。下表把「同一判定的两条路」并排，便于对照调。',
  },
  {
    id: 'vision', title: '🖼 会话图片附件（视觉通道）', viz: 'none', checks: [],
    hint: '🔗 这是「AI 建模」里传<b>架构图 / 连线图 / 截图</b>的通路：图片以多模态内容随消息一起送给模型，'
      + '由模型自己看图（<b>而不是 OCR</b> —— 架构图的语义在拓扑里，OCR 只给出几个孤立词，对建模几乎无价值）。'
      + '<b>需两处同时满足才生效</b>：① 本组总开关开启；② 会话所选的模型已在「模型配置」里勾选「支持图片理解」。'
      + '任一不满足都会在响应里<b>明确写明原因</b>（不静默丢弃）。',
  },
  {
    id: 'ocr', title: '📄 文档解析 OCR（扫描件 / 图片兜底 + 结果质量门禁）', viz: 'none', checks: [],
    hint: '🔗 这是<b>文档库</b>里传扫描版 PDF / 图片的通路（与上一组的"会话看图"是两条不同的路：'
      + '这里要的是<b>可检索的文字</b>，会话那边要的是<b>模型理解拓扑</b>）。'
      + '核心策略是「<b>文本层优先 + 稀疏页补 OCR</b>」，<b>绝不可无差别全量 OCR</b>（慢 50~200 倍，且版面顺序反而更差）。'
      + '⑤⑥ 两项是<b>结果质量门禁</b>，双条件同时满足才入库 —— 防止低质截图被 OCR 成几百字错字后混进向量库、'
      + '再被检索召回去误导回答（2026-09-21 实测事故）。',
  },
  {
    id: 'mem', title: '🧠 长期记忆（作用域优先级 + 维护引擎）', viz: 'none', checks: ['mem'],
    hint: '🔗 这一簇管 <b>agent_memory 长期记忆</b>：写入时按<b>作用域</b>隔离（工程 / 用户 / Agent / 全局），'
      + '由<b>维护引擎</b>周期做「软遗忘 + 同作用域合并」，检索时按<b>作用域优先级加成</b>软重排（不是硬分桶）。'
      + '工程槽来自<b>会话所属工程</b>，用户槽来自当前登录用户身份；存量老记忆（作用域为空）按 Agent 槽召回，不会丢。'
      + '记忆只作「参考对齐」，System Prompt 硬约束「不得虚构扩展」，不会被当作事实检索结果引用。',
  },
  {
    id: 'autoexec', title: '🤖 持续自主执行（完成判定 / 强制闸 / 障碍恢复）', viz: 'none', checks: [],
    hint: '🔗 这一簇回答「AI 为什么老是自己停下来」：把<b>「完成」的定义权</b>从模型手里挪到<b>可执行验收</b>手里。'
      + '三件事必须一起看：①<b>待办清单</b>（多步任务外化成可验收的条目）；'
      + '②<b>harness 强制闸</b>（有未通过验收的待办就<b>不许结束本轮</b>，不依赖模型配合）；'
      + '③<b>障碍恢复</b>（工具失败时按错误类型自动换路径，而不是直接问人）。'
      + '⚠️ <b>三项默认关闭</b> —— 关闭时行为与改造前<b>完全一致</b>（逐字节兼容），'
      + '打开后才会启用新机制。建议先在测试会话开「待办清单 + 强制闸」观察，再开障碍恢复。'
      + '⚠️ <b>改完即时生效，无需重启服务</b>。',
  },
  {
    id: 'replan', title: '🔁 执行中重规划（ReAct 的编排层）', viz: 'none', checks: [],
    hint: '🔗 这一簇回答「子任务结果回到主 Agent 之后，要不要重新评估并调整计划」。'
      + '这正是 ReAct 的<b>编排层</b>形态：观察（子任务结果）→ 再判断（是否仍匹配目标）→ 调整（补派 / 重排 / 提前收尾）。'
      + '⚠️ <b>总闸 enabled 同时管三件事</b>：健康巡检、提前收敛、停滞重画 —— 只想开其中一件时，'
      + '必须把另外两件的分闸<b>显式关掉</b>（尤其「停滞重画」默认是开的，开总闸会连带开启）。'
      + '⚠️ <b>2026-11-04 起两条编排路径都生效</b>：流式（`stream.py`）与非流式（`_planner_core`，'
      + 'Flow 节点 / 直调 / API）共用同一个决策器 `services/replan_loop`，闸门只有一处。'
      + '⚠️ <b>改完即时生效，无需重启服务</b>。',
  },
];

// ══ 字段定义（按簇归属）══════════════════════════════════════════════════════
const CTX_CFG_FIELDS = [
  // ── 簇 1：检索漏斗分层 ──
  { cluster:'funnel', sec:'rag', key:'rag.recall_k', type:'int', label:'① 每路召回宽度 (recall_k)',
    desc:'BM25 与向量<b>各自</b>召回的条数，两者都进 RRF 融合。0 = 回落旧行为 top_k×2。',
    impact:'调大：融合池候选更全、RRF 排序更稳（只增检索计算，不增 LLM 调用）；调小：更快，但融合可能缺好候选。行业下界 20。' },
  { cluster:'funnel', sec:'rag', key:'rag.top_k', type:'int', label:'② RRF 融合池 (top_k)',
    desc:'RRF 融合后保留的候选数，即<b>送进 LLM 重排的池子</b>。',
    impact:'必须 ≥ 重排窗口，否则重排无选择空间（这正是 09-21 修掉的倒挂）。调大：重排有得挑、注入更准；调小：重排退化为摆设。' },
  { cluster:'funnel', sec:'rag', key:'rag.rerank_enabled', type:'bool', label:'③ 启用 LLM 重排',
    desc:'融合池 → LLM 相关性打分（0-10）重排。LLM 不可用/超时/解析失败自动静默回退原排序。',
    impact:'开启：注入段落更相关（每次检索多一次 LLM 调用，延迟 +2~5s）；关闭：纯 RRF 排序，下方重排窗口项失去意义。' },
  { cluster:'funnel', sec:'rag', key:'rag.rerank_max_candidates', type:'int', label:'③ 重排窗口上限',
    desc:'送 LLM 打分的候选条数上限（其余按原排序排在后面）。0 = 全部候选。',
    impact:'应 ≤ 融合池 top_k，否则上限形同虚设（这是此前的倒挂缺陷）。行业甜点区 20–50，本工程按注入数×2~3 取值即可。' },
  { cluster:'funnel', sec:'rag', key:'rag.inject_k', type:'int', label:'④ 注入 prompt 条数',
    desc:'最终写入提示词【来源n】的片段条数，也是前端引用编号 [n] 的上限。',
    impact:'调大：依据更全但 prompt 更长（对齐 Lost-in-the-Middle：关键内容宜少而精、放头部）；调小：更聚焦。行业常见 3–5。' },
  { cluster:'funnel', sec:'rag', key:'rag.fallback_top_k', type:'int', label:'降级路径条数',
    desc:'混合检索异常（如 embedding 服务不可用）时，降级 search_chunks 兜底的条数。',
    impact:'独立于上面的漏斗，一般保持 5；仅在降级路径检索质量不满意时调整。' },

  // ── 簇 2：图谱路由判定 ──
  { cluster:'route', sec:'rag', key:'rag.route_threshold', type:'float', label:'路由阈值',
    desc:'图谱置信度 ≥ 该阈值 → 纯图路由（直接用图谱命中，跳过向量检索）；低于则向量混合检索补召。',
    impact:'调低：更容易走纯图路由（响应快，但图谱弱命中也会独占答案依据）；调高：更多提问走向量检索（依据更全，延迟略增）。' },
  { cluster:'route', sec:'rag', key:'rag.w_coverage', type:'float', label:'权重·实体覆盖度',
    desc:'三因子之一：命中实体数 min(命中数/5, 1) 的权重。',
    impact:'调大：命中实体数量对路由判定的影响更强（多实体命中更容易独占依据）。' },
  { cluster:'route', sec:'rag', key:'rag.w_relations', type:'float', label:'权重·关系连接度',
    desc:'三因子之一：命中实体的关系连接数 min(关系数/3, 1) 的权重。',
    impact:'调大：子图完整的强命中更可信（带丰富关系的命中更容易独占答案依据）。' },
  { cluster:'route', sec:'rag', key:'rag.w_typing', type:'float', label:'权重·类型完整度',
    desc:'三因子之一：命中实体中有类型标注（且类型≠名称）的占比权重。',
    impact:'调大：类型标注规范的图谱更容易达到路由阈值。三因子权重合计应保持 ≈1.0。' },

  // ── 簇 3：命中置信分级 ──
  { cluster:'conf', sec:'rag', key:'rag.confidence_high', type:'float', label:'「高」分界',
    desc:'引用上显示「置信 高」的最低真向量相似度（0.70 与中文 embedding 经验表「明显相关」档起界吻合）。',
    impact:'仅影响展示口径，不影响检索排序。换 embedding 模型后量纲变了才需重标。' },
  { cluster:'conf', sec:'rag', key:'rag.confidence_mid', type:'float', label:'「中」分界',
    desc:'低于此值显示「置信 低」。当前 0.45 落在经验表「关联很弱」档内，可接受。',
    impact:'同上，仅影响展示。必须小于「高」分界。' },

  // ── 簇 4：融合公式与补召 ──
  { cluster:'fuse', sec:'rag', key:'rag.rrf_k', type:'int', label:'RRF 融合常数 (k)',
    desc:'Reciprocal Rank Fusion 公式 Σ1/(k+rank) 中的 k，调和 BM25 排名与向量排名的贡献。',
    impact:'调小：头部排名（rank#1、#2）优势放大；调大：排名差异被抹平、两路更"平权"。<b>行业通用 60，一般不动</b>。' },
  { cluster:'fuse', sec:'rag', key:'rag.hyde_enabled', type:'bool', label:'HyDE 补召开关',
    desc:'用 chunk 的假设问题（hyde_questions/hyde_embedding）与查询匹配，用户措辞≠文档措辞时补召回。',
    impact:'⚠️ 文献提示：EACL 2024 实测「查询扩展收益与检索器强度<b>负相关</b>」，强检索器上可能加噪；'
      + '本工程索引期 HyDE 使向量化请求数翻倍。<b>建议做 A/B 后再定，或改条件触发</b>。' },
  { cluster:'fuse', sec:'rag', key:'rag.hyde_weight', type:'float', label:'HyDE 补充分权重',
    desc:'HyDE 相似分叠加进融合分的权重（0~0.2）。默认 0.05 = 弱辅助，只起打破平局作用。',
    impact:'调大：HyDE 命中对排序影响更强；<b>设 0 等效关闭补充分</b>（此时建议直接用上方开关表达，避免两处语义重叠）。' },

  // ── 簇 5：上下文 Token 预算 ──
  { cluster:'budget', sec:'context', key:'context.budget_window_tokens', type:'int', label:'窗口基准 (token)',
    desc:'占比制的分母：当前 LLM provider 的上下文窗口大小（换模型时同步改）。',
    impact:'只影响占比制的计算结果。当前 provider 实测窗口 65536。' },
  { cluster:'budget', sec:'context', key:'context.budget_retrieval_tokens', type:'int', label:'检索区预算 (绝对值)',
    desc:'知识库检索结果注入 prompt 的 token 上限（超限从尾部裁剪，保留最相关头部）。占比为 0 时生效。',
    impact:'调大：检索依据更全；调小：只保留最相关头部。实测检索段实际用量约 458 token，当前值留有余量。' },
  { cluster:'budget', sec:'context', key:'context.budget_retrieval_ratio', type:'float', label:'检索区占比',
    desc:'检索区预算 = 窗口基准 × 本比例。<b>>0 时覆盖左侧绝对值</b>；0 = 关闭占比制。<b>默认 0.15</b>。',
    impact:'换成大窗口模型时不用手改绝对值（行业做法：Codex 按窗口 50% 设压缩阈值）。'
      + '实测检索段实际只用约 458 token ⇒ 0.10~0.20 都够；<b>不建议 <0.05</b>（长文档多来源时会被压掉）。' },
  { cluster:'budget', sec:'context', key:'context.budget_history_tokens', type:'int', label:'历史区预算 (绝对值)',
    desc:'会话历史注入总预算：当前话题原文占 50%，语义拉回片段用至 75%，剩余给其他话题摘要。占比为 0 时生效。',
    impact:'调大：长对话更连贯、旧话题细节更多；调小：更省 token，旧话题靠摘要兜底。' },
  { cluster:'budget', sec:'context', key:'context.budget_history_ratio', type:'float', label:'历史区占比',
    desc:'历史区预算 = 窗口基准 × 本比例。<b>>0 时覆盖左侧绝对值</b>；0 = 关闭占比制。<b>默认 0.35</b>（2026-10-27 由 0.25 上调）。',
    impact:'上调依据（真库实测）：取消「单条 1500 字硬截」后历史区真的用满了 —— 会话里用户两次贴代码共 14,810 token，'
      + '0.25 时老那条仍被裁、0.35 时两条完整进入。窗口 128k 下 0.15(检索)+0.35(历史) = 50%，'
      + '距总闸（total_budget_window_ratio 0.75）仍有余量。<b>换小窗口模型时请下调</b>（如 256k→保持，8k→0.2 以下）。' },

  // ── 簇 6：历史注入内分配 ──
  { cluster:'split', sec:'context', key:'context.topic_current_max_msgs', type:'int', label:'当前话题原文条数',
    desc:'当前话题逐字注入的最大消息数（倒序填充至历史预算的 50%）。<b>默认 20</b>（2026-10-27 由 8 上调）：'
      + '实测 8 条窗口下，用户 17 条之前定下的工程名已滑出窗口 ⇒ 模型重新乱选工程。',
    impact:'调大：当前讨论原文更完整、指代（"刚才那个"）更可靠；调小：省预算给语义拉回与摘要。'
      + '注意：工程/分支/版本这类<b>会话级事实</b>已另由「会话坐标锚点」持久化（agent/conv_anchors.py），与窗口解耦，本项是第二道。' },
  { cluster:'split', sec:'context', key:'context.topic_boundary_keep', type:'int', label:'话题切换边界保留',
    desc:'刚切话题且新话题很短时，补注入上一话题末尾 N 条原文，保证切换语义连续。',
    impact:'调大：切换更自然；调小：更"干净"，但可能丢上一话题的关键收尾。' },
  { cluster:'split', sec:'context', key:'context.topic_retrieve_topk', type:'int', label:'语义拉回条数',
    desc:'切回旧话题/回指历史时，从全部历史中语义检索并注入原文的片段条数（用至历史预算的 75%）。',
    impact:'调大："之前说的XX"类回指命中更多；调小：省预算，但可能漏拉关键历史。' },
  { cluster:'split', sec:'context', key:'context.history_summary_chars', type:'int', label:'分话题摘要上限 (字符)',
    desc:'其他话题由 LLM 压缩生成的摘要长度上限（保留决策/实体/约束/待办，丢客套话）。',
    impact:'调大：摘要细节更全；调小：更精炼但可能丢细节。摘要按话题缓存、段变化才重算，不影响响应速度。' },
  { cluster:'split', sec:'context', key:'context.history_msg_max_chars', type:'int', label:'单条消息上限 (字符)',
    desc:'参与注入/摘要的单条历史消息<b>固定</b>上限。<b>0 = 不限（默认）</b> —— 长度改由「历史预算 + 份额」决定。'
      + '填 &gt;0 才恢复固定字符上限（仅调试用）。',
    impact:'<b>保留 0（推荐）</b>：原 1500 实测裁掉 21.7% 的消息、累计丢 46.9 万字，用户贴 V2 代码（12,476 字）只剩 12%；'
      + '而放开后总长度仍受历史预算约束，且裁剪必带「因预算省略 N 字」标记，不会静默。'
      + '调小：相当于人为压紧，只在"刻意做小上下文"的对照实验里用。' },
  { cluster:'split', sec:'context', key:'context.topic_retrieve_per_role_cap', type:'int', label:'语义拉回·分角色配额',
    desc:'语义拉回的块数配额：user / assistant 各最多 N 条（0 = 不限制）。<b>默认 5</b>（2026-10-27 由 3 上调）。',
    impact:'为什么要分：短文本余弦系统性偏高（实测 13 字的「继续」得 0.988），不分配额时混合 top-k 会被用户侧通吃、'
      + '助手此前产出的结论一条都进不来。调大：单一角色不易被卡；调小：另一角色更容易进榜。' },
  { cluster:'split', sec:'context', key:'context.model_context_chars', type:'int', label:'建模工作记忆 (字符)',
    desc:'MBSE 特有：注入当前模型状态（活跃实体/视图/最近变更/会话产物）的字符上限，来自模型库实时查询。'
      + '<b>默认 1500</b>（2026-10-27 由 800 上调）。',
    impact:'调大：AI 对模型现状感知更全（原 800 常把"最近变更"腰斩 ⇒ 重复建模已存在元素）；'
      + '调小：省预算但可能漏掉已建元素导致重复建模。' },

  // ── 簇 7：语义判定双路阈值 ──
  { cluster:'dual', sec:'embedding', key:'embedding.enabled', type:'bool', label:'语义出口总开关',
    desc:'开启后语义判定走真 embedding（需 llm_providers 配向量模型且 api_key 非空）；关闭强制 bigram 词面匹配。',
    impact:'开启：语义理解强（"水冷板"能匹配"液冷板"），每次请求多一次 embedding API 调用（有缓存）；'
      + '关闭：零外部依赖、离线确定性回归可用，但只能词面匹配 —— 此时下方 dense 列全部失效。' },
  { cluster:'dual', sec:'context', key:'context.topic_sim_threshold', type:'float', label:'话题切分·bigram 路',
    desc:'判「相邻用户消息是否仍属同一话题」的相似度阈值，低于则开新话题段（决定话题分段粒度）。'
      + '⚠️ 这是 <b>bigram 路独有项</b>——话题组匹配与语义拉回才有双路，本项没有 dense 版本。',
    impact:'调高：更容易开新话题（话题段更碎、语义拉回范围更小）；调低：更容易并入当前话题（历史更连贯但可能混入旧题内容）。' },
  { cluster:'dual', sec:'context', key:'context.topic_group_match_dense', type:'float', label:'话题组匹配·dense 路',
    desc:'embedding 路判定「当前输入属于哪个话题组」的最低余弦（决定切回旧话题时能否命中旧组），低于则视为新话题。',
    impact:'✅ 2026-09-21 已标定修订：原 0.30 实测<b>判定通过率 100%</b>（等于不设限）；'
      + '分位等价映射值 0.6023 → 按行业经验表「有一定关联」档取<b>下沿 0.50</b>。' },
  { cluster:'dual', sec:'context', key:'context.topic_retrieve_threshold', type:'float', label:'语义拉回·bigram 路',
    desc:'bigram 降级路的语义拉回最低相似度（含话题域加权后），低于不注入。',
    impact:'调高：拉回更少更准；调低：召回更多但可能混入弱相关内容。仅 bigram 路生效。' },
  { cluster:'dual', sec:'context', key:'context.topic_retrieve_threshold_dense', type:'float', label:'语义拉回·dense 路',
    desc:'embedding 路的语义拉回最低余弦。中文 embedding 相关文本通常 0.5+、无关 0.2 以下。',
    impact:'✅ 2026-09-21 已标定修订：原 0.35 实测<b>通过率 99.3%</b>（≈形同虚设，几乎每次都拉满 top-k）；'
      + '等价映射值 0.6022（下界，bigram 路话题域加权未复现）→ 取下沿 0.50。' },
  { cluster:'dual', sec:'context', key:'context.semantic_fallback_gate_dense', type:'float', label:'流程补召门·dense 路',
    desc:'流程匹配语义补召的触发门（dense 路）。✅ <b>已用分位等价映射标定</b>：'
      + '实测 bigram 0.5 的等价 dense 分位 = 0.7855，取 0.79。',
    impact:'这是本组<b>唯一有标定依据</b>的 dense 阈值，可作其余两项的标定参照锚。一般不动。' },

  // ── 簇 8：会话图片附件（视觉通道）2026-09-21 新增 ──
  { cluster:'vision', sec:'vision', key:'vision.enabled', type:'bool', label:'视觉通道总开关',
    desc:'开启后，「AI 建模」会话里上传的图片会作为<b>多模态内容</b>随消息一起送给模型（而非仅内联展示）。',
    impact:'关 = 与改动前行为逐字节等价（图片只展示、模型看不见）。<b>开启前必须先确认</b>所选模型已在「模型配置」里勾选「支持图片理解」，否则图片不会被注入。' },
  { cluster:'vision', sec:'vision', key:'vision.max_images', type:'int', label:'单次最多注入图片数',
    desc:'一次请求里最多带几张图（超出部分跳过并留痕）。',
    impact:'调大：可一次给多张图，但视觉 token 线性增长、挤占上下文预算；调小：更省，可能漏看部分图。默认 2。' },
  { cluster:'vision', sec:'vision', key:'vision.max_side', type:'int', label:'图片长边像素上限',
    desc:'超过则等比缩小后再编码。<b>该值直接决定视觉 token 量</b>（约 长×宽÷750）。',
    impact:'调大：小字/细线更清楚，token 更多；调小：省 token，但架构图上的标注文字可能糊掉。默认 1280。' },
  { cluster:'vision', sec:'vision', key:'vision.max_bytes', type:'int', label:'单图字节上限',
    desc:'重编码后的字节上限，超过则该图跳过并留痕（不阻断其余图）。',
    impact:'一般无需调整；上游对 base64 请求体有硬限制时调小。默认 4MB（4×1024×1024）。' },

  // ── 簇：文档解析 OCR（扫描件 / 图片兜底 + 结果质量门禁）────────────────────
  // ⚠️ 纪律（2026-09-21 补）：后端注册 CONFIG_SCHEMA **不等于界面可见** ——
  // 字段清单是前端硬编码的，只改后端会让界面一片空白（本组此前正是漏了这一处，
  // 导致「OCR 总开关」这个故障回退开关在界面上根本改不了）。
  { cluster:'ocr', sec:'extract', key:'extract.ocr_enabled', type:'bool', label:'① OCR 兜底总开关',
    desc:'对<b>扫描版 PDF（无文本层）</b>与<b>图片</b>启用离线 OCR（RapidOCR / ONNX，模型内置、零网络）。',
    impact:'关闭 = 完全回到接入 OCR 前的行为（图片与扫描件判"解析失败"并给出原因），用于 A/B 对比与故障回退。默认开。' },
  { cluster:'ocr', sec:'extract', key:'extract.ocr_min_chars_per_page', type:'int', label:'② 稀疏页判定阈值（字/页）',
    desc:'某页 PDF 文本层字数<b>低于</b>此值即视为"稀疏页"，该页才补 OCR；其余页直接用文本层。',
    impact:'★ 这是"要不要付 OCR 成本"的决定性判据：文本层 0.01~0.06 s/页，OCR 1.4~4.7 s/页（慢 50~200 倍）。'
      + '调大：更多页走 OCR（更慢、可能引入识别误差）；调小：省时间，但图内文字可能漏掉。默认 100。' },
  { cluster:'ocr', sec:'extract', key:'extract.ocr_max_pages', type:'int', label:'③ 单次入库 OCR 页数上限',
    desc:'稀疏页超过此数时，只 OCR 前 N 页（在解析详情里留痕说明丢弃了哪些页）。0 = 不限。',
    impact:'防超大扫描件拖垮入库（实测 691 页规范全量 OCR 要 30~50 分钟）。<b>默认 0 = 不限</b>'
      + '（2026-10-27 与后端对齐：此前此处标的是 50，而后端 DEFAULT_CONFIG 实际为 0 —— 标错会让人以为已设硬上限）。' },
  { cluster:'ocr', sec:'extract', key:'extract.ocr_render_scale', type:'float', label:'④ PDF 渲染倍率',
    desc:'PDF 页渲染成位图的放大倍率（2.0 ≈ 1224×1584 px）。<b>仅影响 PDF</b>，图片走原图。',
    impact:'★ 实测：放大<b>并不能</b>提升质量（2x/3x 反而从 0.595 降到 0.645/0.623，且耗时翻倍）—— '
      + '识别率瓶颈在字形清晰度而非像素数。默认 2.0 是识别率与耗时的平衡点，一般不动。' },
  { cluster:'ocr', sec:'extract', key:'extract.ocr_min_avg_score', type:'float', label:'⑤ 结果门禁：平均置信度下限',
    desc:'OCR 结果的<b>逐行平均置信度</b>低于此值 → 判"质量不合格"，<b>不入库</b>（文档显示解析失败并写明原因）。',
    impact:'★ 这是防"乱码污染检索"的关键闸门：OCR 对低质截图照样能吐出几百字，只是全是错字。'
      + '实测基线：清晰图/扫描件 0.87~0.94，低质截图 0.60~0.68 → 默认 0.70 留出足够余量。'
      + '调低会放更多可疑文本进库（可能被检索召回去误导回答）。' },
  { cluster:'ocr', sec:'extract', key:'extract.ocr_max_low_score_ratio', type:'float', label:'⑥ 结果门禁：低置信行占比上限 %',
    desc:'OCR 结果中<b>置信度 <0.7 的行</b>占比超过此值 → 判"质量不合格"，不入库。与上一项是<b>双条件</b>，需同时满足。',
    impact:'★ 兜住"平均看着还行、实际一半行是错的"这种情况（实测某截图灰度后均分 0.675 已接近阈值，'
      + '但其低置信行占 51.9%，正是靠这一项挡下）。默认 50%。' },
  { cluster:'ocr', sec:'extract', key:'extract.ocr_dense_min_lines', type:'float', label:'⑥b 密集文本放行：行数下限',
    desc:'OCR 识别<b>行数</b>达到此值、且均分达下一项下限时，即使未过⑤/⑥常规门禁也<b>放行入库</b>，并打"低质放行"标（质量分如实写入 quality_score）。',
    impact:'★ 救密集界面截图：实测某截图 84 行、均分 0.696（差 0.004 被常规门禁拒），行数多本身就是真实内容的证据——纯图形/照片吐不出几十行。默认 30。' },
  { cluster:'ocr', sec:'extract', key:'extract.ocr_dense_min_avg', type:'float', label:'⑥c 密集文本放行：均分下限',
    desc:'密集文本放行的<b>平均置信度</b>下限（低于常规⑤的 0.70）。',
    impact:'★ 默认 0.65：真乱码图（实测 0.595、低置信 95.7%）仍被挡。风险提示：均分 0.65~0.675 的低质图也会被放进，如遇污染可调高到 0.68（历史乱码上界 0.675 之上）。' },
  { cluster:'ocr', sec:'extract', key:'extract.ocr_grayscale', type:'bool', label:'⑦ 识别前转灰度',
    desc:'OCR 前把图像转为灰度。',
    impact:'实测<b>又快又好</b>：均分 0.595 → 0.675，耗时还降约 0.14 s/页。默认开，无需关闭。' },

  // ── 簇 10：长期记忆（作用域优先级 + 维护引擎）──────────────────────────────
  // ⚠️ 纪律（复述）：后端注册 CONFIG_SCHEMA 不等于界面可见——字段清单是前端硬编码的，
  //    新增 memory.* 后必须同步补在这里，否则界面上改不了（见 OCR 组的历史教训）。
  { cluster:'mem', sec:'memory', key:'memory.forget_enabled', type:'bool', label:'① 遗忘引擎开关',
    desc:'开启后，<b>激活度</b>（使用频率 × 最近访问 × 时效衰减）衰减到阈值以下的记忆被<b>软遗忘</b>：'
      + '置 forgotten=1，检索跳过、<b>可恢复</b>，不物理删除。',
    impact:'关：记忆只增不减（库缓慢膨胀，但一条都不丢）；开：长期不用的自动沉底。'
      + '行业实践（Mem0）更倾向「不硬删、只软重排」，本开关即软删档，可按需关闭。' },
  { cluster:'mem', sec:'memory', key:'memory.forget_threshold', type:'float', label:'② 遗忘激活度阈值',
    desc:'衰减后激活度 <b>低于</b> 该值时软遗忘。默认 0.2（建议 0.1–0.3）。',
    impact:'调大：更激进（0.5 会把刚沉淀不久的记忆也沉底）；调小：更保守。仅在①开启时生效。' },
  { cluster:'mem', sec:'memory', key:'memory.consolidate_threshold', type:'float', label:'③ 合并相似度阈值',
    desc:'<b>同一作用域内</b>两条记忆相似度 ≥ 该值 → 保留较新、旧条目标记遗忘（防重复膨胀）。'
      + '真向量路按此阈值；bigram 降级路自动放宽到 0.5（量纲不同）。',
    impact:'调大：更难合并（同一事实的多条改写会并存）；调小：更易合并，过低会把不同事实误合并。建议 0.8–0.9。'
      + '跨作用域永不合（工程 A 与工程 B 的相似记忆互不影响）。' },
  { cluster:'mem', sec:'memory', key:'memory.maintain_every', type:'int', label:'④ 周期维护间隔（每 N 次沉淀）',
    desc:'每 N 次记忆沉淀触发一次维护（遗忘 + 合并）。0 = 关闭周期维护。默认 50。',
    impact:'调小：维护更及时但更频繁；调大：更省，但噪声积累更久才被清理。' },
  { cluster:'mem', sec:'memory', key:'memory.scope_boost', type:'str', label:'⑤ 作用域优先级加成（4 段，逗号分隔）',
    desc:'检索槽位顺序<b>固定</b>为 project → user → agent → global；此处按槽位依次给加成，'
      + '参与排序键 <code>语义分 × 时间衰减 × 加成</code>。默认 <code>1.35,1.18,1.06,1.0</code>。',
    impact:'加成<b>只改排序</b>、不改写返回的相关度分数（注入文案口径不变），也不做硬分桶——'
      + '即「工程内记忆优先，但语义明显更相关的全局记忆仍可能胜出」。'
      + '调大首段＝更强的工程局部性；四段全设 1.0 ＝退回纯语义排序。' },
  { cluster:'mem', sec:'memory', key:'memory.backend', type:'str', label:'⑥ 记忆后端（预留挂载点）',
    desc:'<code>sqlite</code> = 内置实现（MemoryService，默认）。填其它值时会尝试加载 '
      + '<code>memory_backend_&lt;名字&gt;</code> 模块的 <code>BACKEND</code> 对象，失败自动回落 sqlite（不抛）。',
    impact:'为将来接 mem0 / Graphiti 这类外部记忆引擎预留的接口缝（届时只需新增一个适配模块，'
      + '领域层不改）。当前<b>没有</b>其它可用实现 —— 除非已部署对应模块，否则保持 sqlite。' },

  // ── 簇：持续自主执行（2026-10-28）──
  // ⚠️ 这三项默认关闭是**刻意的**：关闭时行为与改造前逐字节一致，
  //    打开才启用新机制。顺序建议：先 todo_enabled，观察待办清单生成质量；
  //    再 harness_enabled（会真正拦人）；最后 obstacle_recovery_enabled。
  { cluster:'autoexec', sec:'agent', key:'agent.todo_enabled', type:'bool', label:'① 计划外化（待办清单）',
    desc:'开启后模型可调用 <b>todo_write</b> 建待办清单，并把「完成」的判定改为<b>所有待办都通过验收</b>；'
      + '关闭则无待办、走原有评估器路径。',
    impact:'开启：多步任务有客观进度可查，缓解「把建议当完成」（实测样本 3985：模型说"建议下一步执行校验"却被判完成）；'
      + '关闭：行为与改造前完全一致，无待办清单。' },
  { cluster:'autoexec', sec:'agent', key:'agent.harness_enabled', type:'bool', label:'② harness 强制闸（不达验收不许结束）',
    desc:'对齐 Claude Code 的 <b>Stop hook</b>：存在未通过验收的待办时，<b>不允许结束本轮</b>，'
      + '把失败明细回灌让 AI 继续做。由 harness 执行，<b>不依赖模型配合</b>。',
    impact:'开启：真正能拦住「看起来完成了」；代价是每次拦截要多跑一轮（真机实测 <b>一次拦截 ≈17 秒</b>）。'
      + '关闭：只做判定不强制。' },
  { cluster:'autoexec', sec:'agent', key:'agent.harness_max_blocks', type:'int', label:'② 连续阻断上限',
    desc:'连续拦截多少次后<b>强制放行</b>并如实说明「未完成，卡在 X」。对齐官方 8 次。',
    impact:'必须有上限：MAST 数据显示「该停不停」12.4% 高于「过早终止」6.20%，只堵早停会加剧停不下来。'
      + '0 = 不阻断（等于关闭强制）。' },
  { cluster:'autoexec', sec:'agent', key:'agent.harness_max_stall', type:'int', label:'② 无进展检测阈值',
    desc:'同一批待办连续 N 次拦截后<b>完全没变化</b> ⇒ 判定模型卡死，<b>提前</b>强制放行（优先于次数上限）。',
    impact:'真机实测依据：只靠次数上限 8 时，模型反复说要完成同一待办、待办毫无变化，'
      + '<b>连续拦截 8 次、耗时约 2.3 分钟，结果与立刻放行完全相同</b>。默认 2 可把最坏耗时压到约 1/4。' },
  { cluster:'autoexec', sec:'agent', key:'agent.budget_degrade_ratio', type:'float', label:'③ 预算降级收尾阈值',
    desc:'token 预算用到该比例时<b>主动收尾</b>：停止新开子任务、写「待续清单」、告知还差什么。',
    impact:'替代原来的「预算耗尽硬停」（实测 89 次评估中 11 次即 12% 是硬停，用户感知"突然断了"）。'
      + '0.7 = 用掉七成时收尾；0 = 关闭降级。' },
  { cluster:'autoexec', sec:'agent', key:'agent.obstacle_recovery_enabled', type:'bool', label:'④ 障碍恢复矩阵',
    desc:'工具失败时按错误特征分类（auth / not_found / precondition / capability / transient），'
      + '前四类<b>自动换路径重试而不是问人</b>；权限类失败仍然问人。',
    impact:'开启：减少「可自己解决却来问你」（实测样本 3173 的 next_step 就是"刷新凭据后重新调用"，'
      + '说明模型知道该自恢复、只是没人给它这个信号）；关闭：沿用现有行为（失败即问人）。' },

  // ── 簇 12：执行中重规划（ReAct 编排层）──
  { cluster:'replan', sec:'replanning', key:'replanning.enabled', type:'bool', label:'① 总闸（enabled）',
    desc:'重规划总开关。关 ⇒ 整段逻辑 no-op（<b>零行为变化</b>）。',
    impact:'开：解锁巡检 / 早停 / 重画三类动作；关：一切照旧。⚠️ 开它等于同时放行三类动作 —— '
      + '只想观测就把「停滞重画」显式关掉，否则会被连带开启。' },
  { cluster:'replan', sec:'replanning', key:'replanning.health_probe', type:'bool', label:'② 健康巡检（S10）',
    desc:'每 N 个任务完成时检查计划健康度（M1 完成率 / M2 失败 / M4 耗时），判定结果落 replan_decisions。',
    impact:'开：能拿到「计划还健康吗」的信号（规则判定、不调 LLM，成本极低）；关：无信号。'
      + '⚠️ 巡检判定为「需精修」时会向剩余任务写入调整说明（<b>不改拓扑</b>）。' },
  { cluster:'replan', sec:'replanning', key:'replanning.health_probe_llm', type:'bool', label:'③ 巡检升级 LLM',
    desc:'巡检判定升级为一次轻量 LLM 调用，判断剩余计划是否仍匹配目标。',
    impact:'开：判得更准，但每次巡检多一次 LLM 调用（延迟与成本）；关：纯规则阈值。' },
  { cluster:'replan', sec:'replanning', key:'replanning.early_stop', type:'bool', label:'④ 提前收敛',
    desc:'required 为真的任务全部完成且零失败 ⇒ 主动放弃剩余非必需任务。',
    impact:'开：省掉非必需任务的白跑（实测 5 任务计划省 1 个）；关：全部跑完。'
      + '⚠️ 依赖模型给任务标 required，无标则不动作（不猜目标边界）。' },
  { cluster:'replan', sec:'replanning', key:'replanning.probe_every_tasks', type:'int', label:'⑤ 巡检节奏（每 N 个任务）',
    desc:'每完成 N 个任务做一次巡检 / 早停判定。',
    impact:'调大：判定稀疏、早停更晚；调小（含 1）：判定更勤、早停更及时，代价是判定次数增加（规则判定，成本极低）。'
      + '3 任务的小计划 + N=3 ⇒ 第 3 个完成才判，结构上不可能早停。' },
  { cluster:'replan', sec:'replanning', key:'replanning.retry_once', type:'bool', label:'⑥ 失败补跑一次（T1）',
    desc:'timeout / transient / internal 类失败，同 key 自动补跑一次（刻意排除 interrupted —— 那是进程重启的孤儿标记）。',
    impact:'开：抗瞬时故障；关：失败即 blocked。这是本簇唯一<b>默认开</b>的项。' },
  { cluster:'replan', sec:'replanning', key:'replanning.redraw_on_stall', type:'bool', label:'⑦ 停滞重画（T2）',
    desc:'收敛点判定「卡住了」时重画剩余计划。',
    impact:'⚠️ <b>默认开</b>，但被总闸挡着；一旦开总闸而本项未关，就会连带开启重画。'
      + '想「只观测、不改图」必须把它关掉。' },
  { cluster:'replan', sec:'replanning', key:'replanning.redraw_light', type:'bool', label:'⑧ 轻量重画优先',
    desc:'重画优先同 key 原地重派（不动图拓扑）；关则走新 key。',
    impact:'开：改动小、可回滚；关：新 key 会改变图结构，调试更难。' },
  { cluster:'replan', sec:'replanning', key:'replanning.heavy_redraw', type:'bool', label:'⑨ 重量级重画',
    desc:'新 key + lineage 的重画方式。',
    impact:'开：表达力强但拓扑变化大；建议先只用轻量。' },
  { cluster:'replan', sec:'replanning', key:'replanning.llm_redraw', type:'bool', label:'⑩ LLM 整图重画（T3）',
    desc:'让 LLM 直接重写整个剩余计划。',
    impact:'开：最灵活也最不可控（多一次 LLM 调用、结果不确定）；规则重画更确定，建议保持关。' },
  { cluster:'replan', sec:'replanning', key:'replanning.max_redraw_rounds', type:'int', label:'⑪ 重画轮次上限',
    desc:'单次编排最多重画几轮（防无限重画）。',
    impact:'调大：允许多次自我修正；调小：更快收敛但容错低。0 = 不允许重画。' },

];

// ══ 耦合约束校验器 ═══════════════════════════════════════════════════════════
// 返回 [{level:'err'|'warn'|'ok', text}]；level=err 会阻止保存
const CTX_CHECKS = {
  ladder(v) {
    const r = [], rk = v['rag.recall_k'], tk = v['rag.top_k'],
          rc = v['rag.rerank_max_candidates'], ik = v['rag.inject_k'], on = v['rag.rerank_enabled'];
    const num = x => typeof x === 'number' && isFinite(x);
    if (num(rk) && rk > 0 && num(tk) && tk > rk) r.push({ level:'err', text:`融合池 top_k(${tk}) > 每路召回 recall_k(${rk})：池子不可能大于召回来源` });
    if (num(tk) && num(ik) && ik > tk) r.push({ level:'err', text:`注入条数 inject_k(${ik}) > 融合池 top_k(${tk})：注入不出池子` });
    if (on && num(rc) && rc > 0 && num(tk) && rc > tk) r.push({ level:'err', text:`重排窗口(${rc}) > 融合池 top_k(${tk})：上限形同虚设，重排无选择空间（即此前的倒挂缺陷）` });
    if (on && num(rc) && num(ik) && rc > 0 && rc < ik) r.push({ level:'warn', text:`重排窗口(${rc}) < 注入条数(${ik})：注入的片段未全部经过重排` });
    if (!r.length) r.push({ level:'ok', text:'漏斗四层自洽' });
    return r;
  },
  weights(v) {
    const a = +v['rag.w_coverage'] || 0, b = +v['rag.w_relations'] || 0, c = +v['rag.w_typing'] || 0;
    const s = a + b + c, r = [];
    if (Math.abs(s - 1.0) > 0.02) r.push({ level:'err', text:`三因子合计 = ${s.toFixed(2)}，偏离 1.0：置信度量纲失衡，路由阈值将失去原有含义` });
    if (Math.abs(s - 1.0) <= 0.02) r.push({ level:'ok', text:`三因子合计 = ${s.toFixed(2)}，量纲自洽` });
    return r;
  },
  order(v) {
    const h = +v['rag.confidence_high'], m = +v['rag.confidence_mid'], r = [];
    if (h <= m) r.push({ level:'err', text:`「高」分界(${h}) 必须大于「中」分界(${m})，否则等级判定会全部落进同一档` });
    else r.push({ level:'ok', text:`序关系正确（高 ${h} > 中 ${m}）` });
    return r;
  },
  hyde(v) {
    const on = v['rag.hyde_enabled'], w = +v['rag.hyde_weight'], r = [];
    if (!on && w > 0) r.push({ level:'warn', text:`补召开关已关闭，但权重 ${w} 仍 >0：权重不会生效（开关优先），建议一并置 0 以免误导` });
    if (on && w === 0) r.push({ level:'warn', text:'开关开启但权重为 0：等效关闭，建议直接用开关表达' });
    if (!r.length) r.push({ level:'ok', text:'开关与权重语义一致' });
    return r;
  },
  budget(v) {
    const win = +v['context.budget_window_tokens'] || 0, rt = +v['context.budget_retrieval_tokens'] || 0,
          ht = +v['context.budget_history_tokens'] || 0, rr = +v['context.budget_retrieval_ratio'] || 0,
          hr = +v['context.budget_history_ratio'] || 0, r = [];
    const effR = rr > 0 ? Math.round(win * rr) : rt, effH = hr > 0 ? Math.round(win * hr) : ht;
    if (win > 0 && effR + effH > win) r.push({ level:'err', text:`检索区 + 历史区 = ${effR + effH} token，已超窗口基准 ${win}` });
    r.push({ level:'info', text:`实际生效：检索区 ${effR} token（${rr > 0 ? '占比制' : '绝对值'}）`
      + ` ｜ 历史区 ${effH} token（${hr > 0 ? '占比制' : '绝对值'}）`
      + (win > 0 ? ` ｜ 合计占窗口 ${(((effR + effH) / win) * 100).toFixed(1)}%` : '') });
    return r;
  },
  dual(v) {
    const on = v['embedding.enabled'], r = [];
    if (!on) r.push({ level:'warn', text:'语义出口已关闭：右侧 dense 路三项全部失效，实际只按 bigram 阈值判定' });
    const ds = ['context.topic_group_match_dense', 'context.topic_retrieve_threshold_dense'];
    const low = ds.filter(k => (+v[k] || 0) < 0.5);
    if (on && low.length) r.push({ level:'warn', text:`dense 路有 ${low.length} 项低于 0.5（中文 embedding 经验表「关联很弱」档）：`
      + `${low.map(k => k.split('.').pop() + '=' + v[k]).join('、')}，偏松，建议分位等价映射重标` });
    if (!r.length) r.push({ level:'ok', text:'双路阈值均在合理档位' });
    return r;
  },
  mem(v) {
    const fe = v['memory.forget_enabled'], ft = +v['memory.forget_threshold'],
          ct = +v['memory.consolidate_threshold'], me = +v['memory.maintain_every'],
          sb = String(v['memory.scope_boost'] == null ? '' : v['memory.scope_boost']).trim(),
          be = String(v['memory.backend'] == null ? '' : v['memory.backend']).trim(), r = [];
    if (isFinite(ct) && (ct <= 0 || ct > 1)) r.push({ level:'err', text:`合并相似度阈值(${ct}) 必须在 (0,1]：>1 永不触发合并、≤0 会把无关记忆误合并` });
    else if (isFinite(ct) && ct < 0.7) r.push({ level:'warn', text:`合并阈值(${ct}) 偏低：bigram 降级路会自动放宽到 0.5，更易把不同事实误合并（真向量路建议 0.8–0.9）` });
    if (isFinite(ft) && ft > 0.5) r.push({ level:'warn', text:`遗忘激活度阈值(${ft}) 偏激进：近期沉淀的记忆也会被软遗忘（建议 0.1–0.3）` });
    if (!fe) r.push({ level:'info', text:`遗忘引擎已关闭 → 阈值 ${isFinite(ft) ? ft : '-'} 不生效（记忆只增不减、不物理删除）` });
    if (isFinite(me) && me === 0) r.push({ level:'info', text:'周期维护已关闭（=0）：遗忘与合并需手动触发' });
    const parts = sb.split(',').map(x => Number(String(x).trim())).filter(x => isFinite(x));
    if (!parts.length) r.push({ level:'err', text:'作用域加成格式非法：应为逗号分隔的数字，如 1.35,1.18,1.06,1.0' });
    else if (parts.some(x => x <= 0)) r.push({ level:'err', text:`作用域加成必须为正数（当前 ${sb}）：非正数会把命中的记忆压到选不中` });
    else if (parts.length < 4) r.push({ level:'warn', text:`只给了 ${parts.length} 段（槽位 project→user→agent→global 共 4 段）：不足的槽位沿用最后一段` });
    else if (parts[parts.length - 1] !== 1.0) r.push({ level:'info', text:`末段（global 槽）当前 ${parts[parts.length - 1]}：设 1.0 表示「全局记忆不额外加权」，作为其余槽位的基准更直观` });
    if (be && be.toLowerCase() !== 'sqlite') r.push({ level:'warn', text:`后端已指向 ${be}：需存在 memory_backend_${be}.py 的 BACKEND 对象，否则运行时静默回落 sqlite` });
    if (!r.length) r.push({ level:'ok', text:'记忆作用域与维护参数自洽' });
    return r;
  },
};

const CTX_LV_STYLE = {
  err:  'background:#fdeaea;border-color:#e6a6a6;color:#a33;',
  warn: 'background:#fdf6e3;border-color:#e8d49a;color:#8a6d1f;',
  ok:   'background:#eef7ee;border-color:#b7d8b7;color:#2f6b2f;',
  info: 'background:var(--blue-l,#f4f8ff);border-color:var(--line);color:var(--mut);',
};

let _ctxSchema = {};

// ══ 取值 ═══════════════════════════════════════════════════════════════════
function ctxSchemaVal(key) {
  const [s, k] = key.split('.');
  const m = ((_ctxSchema[s] || {})[k]) || {};
  return m.current;
}
/** 读某字段「将生效」的值：输入框有内容取输入值，留空则取当前生效值（供校验用）。 */
function ctxFieldVal(f) {
  const el = document.getElementById('ctx-' + f.key);
  if (f.type === 'bool') {
    if (el) return el.value === '1';
    const cur = ctxSchemaVal(f.key);
    return cur === true || cur === 'true' || cur === 1;
  }
  // 2026-09-26：字符串型（如 memory.scope_boost / memory.backend）原样返回，不做 Number 转换
  if (f.type === 'str') {
    if (el) { const raw = String(el.value).trim(); if (raw !== '') return raw; }
    const cur = ctxSchemaVal(f.key);
    return cur == null ? '' : String(cur);
  }
  if (el) {
    const raw = String(el.value).trim();
    if (raw !== '') return Number(raw);
  }
  const cur = ctxSchemaVal(f.key);
  return typeof cur === 'number' ? cur : Number(cur);
}
function ctxReadVals() {
  const v = {};
  for (const f of CTX_CFG_FIELDS) v[f.key] = ctxFieldVal(f);
  return v;
}

// ══ 簇内耦合视图 ════════════════════════════════════════════════════════════
const _bar = (n, max, color) => {
  const w = max > 0 ? Math.max(Math.min(n / max, 1), 0.02) * 100 : 2;
  return `<div style="height:9px;border-radius:4px;background:${color};width:${w}%;min-width:3px;"></div>`;
};

function ctxViz(c, v) {
  const g = 'display:grid;grid-template-columns:118px 1fr 62px;gap:8px;align-items:center;font-size:12.5px;';
  if (c.viz === 'funnel') {
    const rk = +v['rag.recall_k'] || 0, tk = +v['rag.top_k'] || 0,
          rc = +v['rag.rerank_max_candidates'] || 0, ik = +v['rag.inject_k'] || 0,
          on = v['rag.rerank_enabled'], base = Math.max(rk, tk, rc, ik, 1);
    const rows = [
      ['每路召回', rk, '#4a7ebb', `BM25 + 向量 各 ${rk} 条`],
      ['融合池', tk, '#3f8f6f', `RRF 融合后 ${tk} 条`],
      ['送重排', on ? (rc || tk) : 0, '#8a6dbb', on ? `LLM 打分前 ${rc || tk} 条` : '重排已关闭'],
      ['注入 prompt', ik, '#c07a3a', `【来源1..${ik}】`],
    ];
    return `<div style="border:1px solid var(--line);border-radius:8px;padding:10px 12px;background:var(--bg2,#fafbfc);margin-bottom:10px;">`
      + `<div style="font-size:12.5px;color:var(--mut);margin-bottom:7px;">漏斗容量（条）</div>`
      + rows.map(([n, val, col, note]) => `<div style="${g}margin-bottom:6px;">`
          + `<div style="color:var(--mut);">${n}</div>${_bar(val, base, col)}`
          + `<div style="text-align:right;font-weight:600;">${on || n !== '送重排' ? val : '—'}</div></div>`
          + `<div style="grid-column:2 / 4;font-size:12px;color:var(--mut);margin:-3px 0 5px;">${note}</div>`).join('')
      + `</div>`;
  }
  if (c.viz === 'weights') {
    const a = +v['rag.w_coverage'] || 0, b = +v['rag.w_relations'] || 0, cc = +v['rag.w_typing'] || 0;
    const s = a + b + cc, th = +v['rag.route_threshold'] || 0;
    const w = x => `${(x / Math.max(s, 0.01) * 100).toFixed(0)}%`;
    return `<div style="border:1px solid var(--line);border-radius:8px;padding:10px 12px;background:var(--bg2,#fafbfc);margin-bottom:10px;">`
      + `<div style="font-size:12.5px;color:var(--mut);margin-bottom:6px;">置信度合成式 → 与路由阈值比较</div>`
      + `<div style="display:flex;height:16px;border-radius:5px;overflow:hidden;margin-bottom:6px;">`
      + `<div style="width:${w(a)};background:#4a7ebb;color:#fff;font-size:12px;text-align:center;line-height:16px;">覆盖 ${a}</div>`
      + `<div style="width:${w(b)};background:#3f8f6f;color:#fff;font-size:12px;text-align:center;line-height:16px;">关系 ${b}</div>`
      + `<div style="width:${w(cc)};background:#8a6dbb;color:#fff;font-size:12px;text-align:center;line-height:16px;">类型 ${cc}</div></div>`
      + `<div style="font-size:12.5px;color:var(--mut);">合计 <b style="color:var(--fg,#222);">${s.toFixed(2)}</b>`
      + ` ｜ 判定：置信度 ≥ <b style="color:var(--fg,#222);">${th}</b> → 纯图路由，否则向量补召</div>`
      + `</div>`;
  }
  if (c.viz === 'order') {
    const h = +v['rag.confidence_high'] || 0, m = +v['rag.confidence_mid'] || 0;
    return `<div style="border:1px solid var(--line);border-radius:8px;padding:10px 12px;background:var(--bg2,#fafbfc);margin-bottom:10px;">`
      + `<div style="display:flex;height:16px;border-radius:5px;overflow:hidden;margin-bottom:5px;">`
      + `<div style="width:${Math.min(h, 1) * 100}%;background:#3f8f6f;"></div>`
      + `<div style="width:${Math.max(Math.min(h - m, 1) * 100, 0)}%;background:#c9a227;"></div>`
      + `<div style="flex:1;background:#b96a5a;"></div></div>`
      + `<div style="display:flex;justify-content:space-between;font-size:12px;color:var(--mut);">`
      + `<span>0</span><span>中 ${m}</span><span>高 ${h}</span><span>1.0</span></div>`
      + `<div style="font-size:12.5px;color:var(--mut);margin-top:5px;">绿=高 黄=中 红=低（仅展示口径，不影响排序）</div></div>`;
  }
  if (c.viz === 'budget') {
    const win = +v['context.budget_window_tokens'] || 0, rt = +v['context.budget_retrieval_tokens'] || 0,
          ht = +v['context.budget_history_tokens'] || 0, rr = +v['context.budget_retrieval_ratio'] || 0,
          hr = +v['context.budget_history_ratio'] || 0;
    const eR = rr > 0 ? Math.round(win * rr) : rt, eH = hr > 0 ? Math.round(win * hr) : ht;
    const base = win || (eR + eH) || 1;
    return `<div style="border:1px solid var(--line);border-radius:8px;padding:10px 12px;background:var(--bg2,#fafbfc);margin-bottom:10px;">`
      + `<div style="font-size:12.5px;color:var(--mut);margin-bottom:6px;">预算占用（窗口基准 ${win || '—'} token）</div>`
      + `<div style="display:flex;height:16px;border-radius:5px;overflow:hidden;background:var(--line);">`
      + `<div style="width:${(eR / base) * 100}%;background:#4a7ebb;"></div>`
      + `<div style="width:${(eH / base) * 100}%;background:#3f8f6f;"></div></div>`
      + `<div style="font-size:12.5px;color:var(--mut);margin-top:5px;">`
      + `<span style="color:#4a7ebb;">■</span> 检索区 ${eR}（${rr > 0 ? '占比 ' + rr : '绝对值'}）`
      + ` ｜ <span style="color:#3f8f6f;">■</span> 历史区 ${eH}（${hr > 0 ? '占比 ' + hr : '绝对值'}）`
      + ` ｜ 合计 ${(((eR + eH) / base) * 100).toFixed(1)}%</div></div>`;
  }
  if (c.viz === 'split') {
    const msgs = +v['context.topic_current_max_msgs'] || 0, keep = +v['context.topic_boundary_keep'] || 0,
          topk = +v['context.topic_retrieve_topk'] || 0, sum = +v['context.history_summary_chars'] || 0,
          msgc = +v['context.history_msg_max_chars'] || 0, modc = +v['context.model_context_chars'] || 0,
          prc = +v['context.topic_retrieve_per_role_cap'] || 0;
    // 0 = 不限：不能在界面上显示成 "0 字符"（那会被理解成"什么都不给"）
    const msgcTxt = msgc > 0 ? `${msgc} 字符` : '不限（由预算与份额决定）';
    return `<div style="border:1px solid var(--line);border-radius:8px;padding:10px 12px;background:var(--bg2,#fafbfc);margin-bottom:10px;">`
      + `<div style="font-size:12.5px;color:var(--mut);margin-bottom:6px;">历史区预算的固定分配结构</div>`
      + `<div style="display:flex;height:16px;border-radius:5px;overflow:hidden;margin-bottom:5px;">`
      + `<div style="width:50%;background:#4a7ebb;color:#fff;font-size:11.5px;text-align:center;line-height:16px;">当前话题原文 ≤50%</div>`
      + `<div style="width:25%;background:#3f8f6f;color:#fff;font-size:11.5px;text-align:center;line-height:16px;">语义拉回→75%</div>`
      + `<div style="flex:1;background:#c9a227;color:#fff;font-size:11.5px;text-align:center;line-height:16px;">其他话题摘要</div></div>`
      + `<div style="font-size:12.5px;color:var(--mut);line-height:1.7;">`
      + `当前话题原文 ≤ <b>${msgs}</b> 条（+切换边界保留 <b>${keep}</b> 条）`
      + ` ｜ 语义拉回 <b>${topk}</b> 条（每角色 ≤ <b>${prc > 0 ? prc : '不限'}</b>）`
      + ` ｜ 摘要上限 <b>${sum}</b> 字符<br>`
      + `前置上限：单条消息 <b>${msgcTxt}</b> ｜ 建模工作记忆 <b>${modc}</b> 字符（独立来源、同样占预算）`
      + (msgc > 0
          ? `<br><span style="color:#8a6d1f;">⚠️ 单条消息上限 >0 会按字符数硬裁（用户贴长文时丢细节）；建议保持 0</span>`
          : '')
      + `</div></div>`;
  }
  if (c.viz === 'dual') {
    const on = v['embedding.enabled'];
    const dim = on ? '' : 'opacity:.4;';
    // 值行：bigram/dense 都可配
    const row = (label, bk, dk) => `<tr>`
      + `<td style="padding:4px 8px;color:var(--mut);">${label}</td>`
      + `<td style="padding:4px 8px;text-align:center;font-weight:600;">${+v[bk] || 0}</td>`
      + `<td style="padding:4px 8px;text-align:center;font-weight:600;${dim}">${+v[dk] || 0}</td></tr>`;
    // 死值行：bigram 路为代码硬编码、页面不可配
    const hardRow = (label, bTxt, dk) => `<tr>`
      + `<td style="padding:4px 8px;color:var(--mut);">${label}</td>`
      + `<td style="padding:4px 8px;text-align:center;color:var(--mut);">${bTxt}</td>`
      + `<td style="padding:4px 8px;text-align:center;font-weight:600;${dim}">${+v[dk] || 0}</td></tr>`;
    return `<div style="border:1px solid var(--line);border-radius:8px;padding:10px 12px;background:var(--bg2,#fafbfc);margin-bottom:10px;">`
      + `<div style="font-size:12.5px;color:var(--mut);margin-bottom:6px;">同一判定的两条路（量纲不同，数值不可互抄）</div>`
      + `<table style="width:100%;border-collapse:collapse;font-size:12.5px;">`
      + `<tr style="color:var(--mut);font-size:12px;">`
      + `<th style="text-align:left;padding:3px 8px;">判定</th>`
      + `<th style="padding:3px 8px;">bigram 路</th>`
      + `<th style="padding:3px 8px;">embedding 路</th></tr>`
      + hardRow('话题组匹配', '0.12（硬编码）', 'context.topic_group_match_dense')
      + row('语义拉回', 'context.topic_retrieve_threshold', 'context.topic_retrieve_threshold_dense')
      + hardRow('流程补召门', '0.5（硬编码）', 'context.semantic_fallback_gate_dense')
      + `${on ? '' : '<tr><td colspan="3" style="padding:5px 8px;color:#8a6d1f;font-size:12px;">总开关已关闭 → embedding 列全部不生效，仅按 bigram 判定</td></tr>'}`
      + `</table>`
      + `<div style="font-size:12px;color:var(--mut);margin-top:6px;line-height:1.6;">`
      + `✅ 三项 dense 阈值现已<b>全部按分位等价映射标定</b>（脚本 <code>tools/_topic_threshold_calibrate.py</code>）：`
      + `流程补召门 0.79（等价点 0.7855）｜话题组匹配 0.50（等价点 0.6023，原值 0.30 通过率 100%）｜`
      + `语义拉回 0.50（等价点 0.6022 下界，原值 0.35 通过率 99.3%）。</div></div>`;
  }
  return '';
}

function ctxChecksHtml(c, v) {
  const out = [];
  for (const k of (c.checks || [])) {
    if (CTX_CHECKS[k]) out.push(...CTX_CHECKS[k](v));
  }
  if (!out.length) return '';
  return `<div style="margin-top:8px;display:flex;flex-direction:column;gap:4px;">`
    + out.map(x => `<div style="font-size:12.5px;padding:5px 9px;border:1px solid;border-radius:6px;${CTX_LV_STYLE[x.level]}">`
        + `${x.level === 'ok' ? '✅' : x.level === 'err' ? '⛔' : x.level === 'warn' ? '⚠️' : 'ℹ️'} ${x.text}</div>`).join('')
    + `</div>`;
}

// ══ 渲染 ═══════════════════════════════════════════════════════════════════
async function loadCtxConfig() {
  const body = document.getElementById('ctx-cfg-body');
  if (!body) return;
  let schema = {};
  try {
    const d = await api('/api/system/config/schema');
    schema = d.schema || {};
    _ctxSchema = schema;
  } catch (e) {
    body.innerHTML = '<div class="loading">加载失败：' + (e.message || e) + '</div>';
    return;
  }
  const secOf = k => k.split('.')[0], keyOf = k => k.split('.')[1];
  body.innerHTML = CTX_CFG_CLUSTERS.map(c => {
    const fields = CTX_CFG_FIELDS.filter(f => f.cluster === c.id);
    const n = fields.length;
    return `
    <div class="panel" style="margin-bottom:12px;">
      <div class="ph">${c.title}
        <span style="font-size:12px;font-weight:400;color:var(--mut);margin-left:8px;">🔗 ${n} 项耦合参数</span></div>
      <div class="pb">
        ${c.hint ? `<div style="font-size:12.5px;color:var(--mut);margin-bottom:9px;line-height:1.65;">${c.hint}</div>` : ''}
        <div id="ctx-viz-${c.id}">${ctxViz(c, ctxReadVals())}</div>
        ${fields.map(f => {
          const meta = ((schema[secOf(f.key)] || {})[keyOf(f.key)]) || {};
          const cur = meta.current, def = meta.default;
          let input;
          if (f.type === 'bool') {
            const on = (cur === true || cur === 'true' || cur === 1);
            // ★ 2026-10-28（conv 9726 实证）：布尔开关**改完立即落盘**。
            //   此前 onchange 只做联动预览（ctxRecheck），真正落盘要另外点「💾 保存配置」
            //   ⇒ 用户把下拉改成「开启」就以为生效了，服务端读到的仍是 false
            //   ⇒ 「计划外化 / harness 强制闸」这两个安全闸**静默失效**，
            //     而用户坚信自己开了（排障时双方各信一半）。
            //   `data-prev` 用于保存失败时**回退到改之前的值**，绝不让界面显示一个
            //   没生效的状态。
            input = `<select id="ctx-${f.key}" data-prev="${on ? '1' : '0'}"
              onchange="ctxAutoSaveBool(this)" style="border:1px solid var(--line);border-radius:6px;padding:4px 8px;font-size:13.5px;width:100px;">
              <option value="1"${on ? ' selected' : ''}>开启</option><option value="0"${on ? '' : ' selected'}>关闭</option></select>`;
          } else if (f.type === 'str') {
            input = `<input id="ctx-${f.key}" type="text" value="${cur ?? ''}"
              oninput="ctxRecheck()" placeholder="留空=不改"
              style="border:1px solid var(--line);border-radius:6px;padding:4px 8px;font-size:13.5px;width:100px;">`;
          } else {
            input = `<input id="ctx-${f.key}" type="number" step="${f.type === 'float' ? '0.01' : '1'}" value="${cur ?? ''}"
              oninput="ctxRecheck()" placeholder="留空=不改"
              style="border:1px solid var(--line);border-radius:6px;padding:4px 8px;font-size:13.5px;width:100px;">`;
          }
          return `<div style="display:grid;grid-template-columns:200px 110px 1fr;gap:12px;padding:8px 0;border-bottom:1px dashed var(--line);align-items:start;">
            <div style="font-size:13.5px;font-weight:600;">${f.label}
              <div style="font-weight:400;font-size:12px;color:var(--mut);font-family:monospace;">${f.key}</div></div>
            <div>${input}
              <div style="font-size:12px;color:var(--mut);margin-top:3px;">默认 ${def ?? '—'}</div></div>
            <div style="font-size:12.5px;line-height:1.55;color:var(--mut);">
              <div>📖 ${f.desc}</div>
              <div style="color:var(--amb);margin-top:2px;">⚖️ ${f.impact}</div></div>
          </div>`;
        }).join('')}
        <div id="ctx-ck-${c.id}">${ctxChecksHtml(c, ctxReadVals())}</div>
      </div>
    </div>`;
  }).join('');
}

/** 输入变化时刷新各簇的耦合视图与约束提示（不重渲染字段，避免打断输入）。 */
function ctxRecheck() {
  const v = ctxReadVals();
  for (const c of CTX_CFG_CLUSTERS) {
    const viz = document.getElementById('ctx-viz-' + c.id);
    if (viz) viz.innerHTML = ctxViz(c, v);
    const ck = document.getElementById('ctx-ck-' + c.id);
    if (ck) ck.innerHTML = ctxChecksHtml(c, v);
  }
}

/** 保存前校验：任一簇出现 err 级约束即阻断，并滚动定位到该簇。 */
function ctxValidate() {
  const v = ctxReadVals();
  for (const c of CTX_CFG_CLUSTERS) {
    const errs = [];
    for (const k of (c.checks || [])) {
      if (!CTX_CHECKS[k]) continue;
      errs.push(...CTX_CHECKS[k](v).filter(x => x.level === 'err'));
    }
    if (errs.length) {
      toast('⛔ 「' + c.title.replace(/^[^\s]+\s*/, '') + '」存在冲突配置：' + errs[0].text);
      const el = document.getElementById('ctx-ck-' + c.id);
      if (el && el.scrollIntoView) el.scrollIntoView({ behavior: 'smooth', block: 'center' });
      return false;
    }
  }
  return true;
}

/** 单个布尔开关**改完立刻落盘 + 回读校验**（2026-10-28，conv 9726 实证）。

 * 为什么不能再依赖「💾 保存配置」按钮：那是全局提交，用户改了一个安全闸的开关
 * 却忘了点按钮（或点了但被别簇的 err 约束拦下），界面显示"开启"、服务端仍是 false。
 * 后果不是"配置没保存"，而是**强制闸静默失效**——有未完成的活也不会拦。
 *
 * 三道自证（缺一就会重犯）：
 *   ① 写后**回读** `/api/system/config`，值不一致就报错（不信 PUT 的 200）；
 *   ② 失败**回退界面**到改之前的值（绝不显示一个没生效的状态）；
 *   ③ 成功 toast 里写明"已即时生效"，与"保存成功"区分开。
 */
async function ctxAutoSaveBool(el) {
  const key = String(el.id || '').replace(/^ctx-/, '');
  if (!key) return;
  const want = el.value === '1';
  const prev = el.getAttribute('data-prev') === '1';
  const norm = v => (v === true || v === 'true' || v === 1 || v === '1');
  try {
    const r = await api('/api/system/config/static', {
      method: 'PUT', body: JSON.stringify({ updates: { [key]: want } }) });
    if (r && r.ok === false) throw new Error(r.error || '保存失败');
    const cfg = await api('/api/system/config');
    const [sec, k2] = key.split('.');
    const actual = (((cfg || {}).static || {})[sec] || {})[k2];
    if (norm(actual) !== want) {
      throw new Error('回读不一致（服务端实际=' + JSON.stringify(actual) + '）');
    }
    el.setAttribute('data-prev', want ? '1' : '0');
    toast((want ? '✅ 已开启 ' : '✅ 已关闭 ') + k2 + '（已即时生效，下一轮对话起按此执行）');
  } catch (e) {
    el.value = prev ? '1' : '0';
    toast('⛔ 未生效，已回退：' + (e.message || e));
  }
  ctxRecheck();
}

async function saveCtxConfig() {
  if (!ctxValidate()) return;
  const updates = {};
  for (const f of CTX_CFG_FIELDS) {
    const el = document.getElementById('ctx-' + f.key);
    if (!el) continue;
    if (f.type === 'bool') { updates[f.key] = el.value === '1'; continue; }
    const v = String(el.value).trim();
    if (v === '') continue;              // 留空 = 不修改该项
    updates[f.key] = v;                  // int/float 由后端 _coerce 校验（填 0 = token 项回退字符版）
  }
  if (!Object.keys(updates).length) { toast('没有修改的配置项'); return; }
  try {
    const r = await api('/api/system/config/static', { method: 'PUT', body: JSON.stringify({ updates }) });
    if (r && r.ok === false) throw new Error(r.error || '保存失败');
    // ★ 2026-10-28：**回读校验**——PUT 返回 200 不等于值真落盘。
    //   "声称已生效"必须有回读证据（否则又是一个"我以为开了"）。
    const cfg = await api('/api/system/config');
    const st = (cfg || {}).static || {};
    const norm = v => (v === true || v === 'true' || v === 1 || v === '1');
    const bad = [];
    for (const k of Object.keys(updates)) {
      const [sec, k2] = k.split('.');
      const actual = (st[sec] || {})[k2];
      const want = updates[k];
      // ★ 2026-11-30：回读比较必须按字段类型来。updates 存的是输入框原文，
      //   服务端会做类型强制转换（0.50→0.5、1.0→1、'1.35, 1.18'→规整串），
      //   旧实现一律 String(actual)===String(want) ⇒ 值明明写成功却报「保存失败：回读不一致」。
      const _f = CTX_CFG_FIELDS.find(x => x.key === k) || {};
      let same;
      if (typeof want === 'boolean') {
        same = (norm(actual) === want);
      } else if (_f.type === 'int' || _f.type === 'float') {
        const a = Number(actual), w = Number(want);
        same = Number.isFinite(a) && Number.isFinite(w) && a === w;
      } else {
        const _n = s => String(s == null ? '' : s).replace(/\s+/g, '');
        same = (_n(actual) === _n(want));
      }
      if (!same) bad.push(k + '（实际=' + JSON.stringify(actual) + '）');
    }
    if (bad.length) throw new Error('回读不一致：' + bad.join('；'));
    toast('✅ AI 上下文配置已保存并即时生效（' + Object.keys(updates).length + ' 项，已回读核对）');
    loadCtxConfig();
  } catch (e) {
    toast('保存失败：' + (e.message || e));
  }
}
