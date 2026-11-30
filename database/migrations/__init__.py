"""database.migrations 包：原 database/migrations.py（2168 行 / 49 个顶层函数）纯搬运拆分。

对外导入契约不变：`from database.migrations import X` 与 `from .migrations import X` 照旧可用。
各子模块按功能域内聚：
- rebuild.py  表结构重建/外键修复/分支重命名（entities PK、relations/documents FK、release/dev 分支）
- columns.py  通用列补齐迁移（_migrate_columns）
- ontology.py  本体/语义层迁移（类型、变更表、版本表、去重、IRI、时态、SWRL、推理队列、实例迁移）
- graph.py  图谱与向量层迁移（pipeline 明细回填、graph/v2g 表、来源信息回填、三元组优化）
- documents.py  文档/产物链路迁移（staging、SysML、profile、入库日志、抽取设置、全局文档、生命周期、目录树、产物收编）
- glossary.py  词表与种子数据（术语表、变更日志、发现项、部门、知识分类）
- plugins.py  插件/工具/Agent 能力域迁移（内置标记、工具状态、团队、作用域、共享评审、来源、P0 能力、插件表与依赖、legacy 引用）
- misc.py  杂项迁移（MR 状态/评论、环境变量 key、评测表、知识库 v2 增强、提交基线回填）
"""

from .rebuild import (
    _rebuild_entities_pk,
    _repair_relations_fk,
    _rename_release_branch,
    _repair_documents_fk,
    _rename_dev_branch,
)
from .columns import (
    _migrate_columns,
    _migrate_branch_protection,
    _migrate_skill_revision_rejects,
    _migrate_run_dimension,         # 2026-11-10 run 维度下沉（判据面补批次坐标）
    _backfill_probe_marks,
)
from .ontology import (
    _ensure_ontology_types,
    _migrate_governance_tables,
    _migrate_ontology_change_tables,
    _migrate_ontology_version_tables,
    _dedupe_ontology_types,
    _migrate_ontology_iri,
    _migrate_entity_temporal,
    _migrate_swrl_tables,
    _migrate_reasoning_cohorts,
    _migrate_ontology_instance_migrations,
    _migrate_ontology_health_logs,
    _migrate_ontology_questions,
    _migrate_type_actions,          # 2026-11-22 P0-1 对象类型↔Action 绑定表
    _migrate_fuseki_replay,         # 2026-11-23 P0-0 第十批 写后投影失败重放队列
)
from .graph import (
    _backfill_pipeline_detail,
    _migrate_graph_tables,
    _migrate_v2g_tables,
    _backfill_graph_source_info,
    _migrate_triple_optimization,
)
from .documents import (
    _migrate_staging_tables,
    _migrate_sysml_tables,
    _migrate_profile_tables,
    _migrate_file_extract_settings,
    _migrate_docs_global,
    _migrate_doc_folders,
    _migrate_project_ingest_logs,
    _migrate_document_lifecycle,
    _migrate_artifact_ingest,
    _migrate_doc_dedupe,
)
from .glossary import (
    _migrate_glossary_tables,
    _migrate_domain_review_queue_orphans,
    _seed_departments,
    _seed_knowledge_categories,
    _migrate_glossary_changelog,
    _migrate_glossary_discoveries,
    _migrate_glossary_canonical_align,  # 2026-11-11 R2 规范名与首选术语对齐
)
from .memory import (
    _migrate_memory_layer,  # 2026-11-11 P0/P1 记忆层：evidence 列 + notes 视图 + 流水 FTS
)
from .plugins import (
    _migrate_builtin_flags,
    _migrate_tool_status,
    _migrate_agent_team,
    _migrate_plugin_scope,
    _migrate_share_review,
    _migrate_plugin_origin,
    _migrate_p0_capabilities,
    _migrate_plugin_tables,
    _migrate_plugin_dependencies,
    _migrate_legacy_refs,
    _migrate_builtin_tool_schemas,
)
from .misc import (
    _migrate_mr_status,
    _apply_env_keys,
    _migrate_eval_tables,
    _migrate_online_eval_tables,      # 2026-10-25 P0-b 生产回流两表（采样队列 + 生成标签）
    _migrate_agent_todos,             # 2026-10-28 P0-3 计划外化：agent_todos 表
    _migrate_tool_idempotency,        # 2026-10-30 P0-1 写类工具幂等键表
    _migrate_kb_v2_enhance,
    _backfill_commit_baseline,
    _migrate_mr_comments,
    _migrate_view_layout_checks,
    _migrate_data_sources,
    _migrate_intent_samples,
    _migrate_dashboard_snapshots,
    _migrate_drop_agent_tools_params,   # 2026-09-30 移除 agent_tools.params 废列（需 SQLite≥3.35）
    _migrate_tool_result_offloads,      # 2026-10-02 工具结果 offload 表（P1-4 Tier1 可寻址召回）
    _migrate_audit_chain,             # 2026-10-03 审计溯源列 + 哈希链（P0-a/P0-b）
    _retire_fake_conflict_check,       # 2026-10-13 conflict_check 假实现下线（置 disabled，不删行）
    _migrate_config_proposals,         # 2026-10-18 配置提案队列（P1-3，只提议不自动应用）
    _migrate_sandbox_p14,              # 2026-10-19 沙箱运行 + 配置台账（P1-4，晋升须过人）
    _migrate_misevolution_p21,         # 2026-10-19 安全信号基线 + 晋升复测（P2-1，红线 #5）
    _migrate_curriculum_p22,           # 2026-10-19 失败驱动任务提案队列（P2-2，只提议不自动执行）
    _migrate_agent_archive_p23,        # 2026-10-19 Agent 变体台账 + 死路记忆（P2-3，只记录不切换生效版本）
    _migrate_feedback_consumed_at_utc,  # 2026-11-06 feedback.consumed_at 本地→UTC 校正
    _migrate_feedback_link_sanity,  # 2026-11-06 解绑指向更早采样项的错误关联
    _migrate_orch_interrupts,       # 2026-11-10 编排可中断台账
    _migrate_requirement_acceptance,  # 2026-11-10 需求验收标准两列（P0-1）
)
from .events import (
    _migrate_event_tables,            # 2026-11-01 事件驱动底座三表（Super-agent 落地 P0-2/P0-4）
    _migrate_run_stream,              # 2026-11-19 方案B P0：帧日志地基（run_sessions/run_frames）
)
from .permissions import (
    _migrate_agent_tool_perm,         # 2026-10-06 Agent 工具链 RBAC + HIL 批准授权（P0-6/P0-2）
)

__all__ = [
    "_rebuild_entities_pk",
    "_repair_relations_fk",
    "_rename_release_branch",
    "_repair_documents_fk",
    "_rename_dev_branch",
    "_migrate_columns",
    "_migrate_agent_tool_perm",
    "_ensure_ontology_types",
    "_migrate_governance_tables",
    "_migrate_ontology_change_tables",
    "_migrate_ontology_version_tables",
    "_dedupe_ontology_types",
    "_migrate_ontology_iri",
    "_migrate_entity_temporal",
    "_migrate_swrl_tables",
    "_migrate_reasoning_cohorts",
    "_migrate_ontology_instance_migrations",
    "_migrate_ontology_health_logs",
    "_migrate_ontology_questions",
    "_backfill_pipeline_detail",
    "_migrate_graph_tables",
    "_migrate_v2g_tables",
    "_backfill_graph_source_info",
    "_migrate_triple_optimization",
    "_migrate_staging_tables",
    "_migrate_sysml_tables",
    "_migrate_profile_tables",
    "_migrate_file_extract_settings",
    "_migrate_docs_global",
    "_migrate_doc_folders",
    "_migrate_project_ingest_logs",
    "_migrate_document_lifecycle",
    "_migrate_artifact_ingest",
    "_migrate_glossary_tables",
    "_migrate_glossary_canonical_align",
    "_migrate_memory_layer",
    "_migrate_domain_review_queue_orphans",
    "_seed_departments",
    "_seed_knowledge_categories",
    "_migrate_glossary_changelog",
    "_migrate_glossary_discoveries",
    "_migrate_builtin_flags",
    "_migrate_tool_status",
    "_migrate_agent_team",
    "_migrate_plugin_scope",
    "_migrate_share_review",
    "_migrate_plugin_origin",
    "_migrate_p0_capabilities",
    "_migrate_plugin_tables",
    "_migrate_plugin_dependencies",
    "_migrate_legacy_refs",
    "_migrate_builtin_tool_schemas",
    "_migrate_mr_status",
    "_apply_env_keys",
    "_migrate_eval_tables",
    "_migrate_online_eval_tables",
    "_migrate_agent_todos",
    "_migrate_tool_idempotency",
    "_migrate_kb_v2_enhance",
    "_backfill_commit_baseline",
    "_migrate_mr_comments",
    "_migrate_view_layout_checks",
    "_migrate_data_sources",
    "_migrate_dashboard_snapshots",
    "_migrate_drop_agent_tools_params",
    "_migrate_tool_result_offloads",
    "_migrate_audit_chain",  # 2026-10-03 审计溯源列 + 哈希链（P0-a/P0-b）
    "_retire_fake_conflict_check",  # 2026-10-13 conflict_check 假实现下线
    "_migrate_config_proposals",  # 2026-10-18 配置提案队列（P1-3）
    "_migrate_sandbox_p14",  # 2026-10-19 沙箱运行 + 配置台账（P1-4）
    "_migrate_misevolution_p21",  # 2026-10-19 安全信号基线 + 晋升复测（P2-1）
    "_migrate_curriculum_p22",  # 2026-10-19 失败驱动任务提案队列（P2-2）
    "_migrate_agent_archive_p23",  # 2026-10-19 Agent 变体台账 + 死路记忆（P2-3）
    "_migrate_feedback_consumed_at_utc",  # 2026-11-06 feedback 时间基准校正
    "_migrate_feedback_link_sanity",  # 2026-11-06 错误关联自愈
    "_migrate_requirement_acceptance",  # 2026-11-10 需求验收标准
    "_migrate_event_tables",  # 2026-11-01 事件驱动底座三表（Super-agent 落地 P0-2/P0-4）
    "_migrate_run_stream",  # 2026-11-19 方案B P0：帧日志地基（run_sessions/run_frames）
]
