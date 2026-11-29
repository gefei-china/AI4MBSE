"""表结构重建/外键修复/分支重命名（entities PK、relations/documents FK、release/dev 分支）。

⚠️ 本模块的三处重建**曾经手抄列清单**，那是"当年 schema 的快照"：
   `documents` 抄了 17 列，真库已有 31 列（lifecycle_status / folder_id / summary /
   ocr_progress / content_sha256 / origin / source_artifact_id / deprecated_* …）；
   `entities` 抄了 19 列，真库 28 列（valid_from/valid_to/is_current/tx_*/canonical_id/
   sysml_version_id/acceptance_criteria …）。一旦老库触发这些迁移，
   `INSERT ... SELECT` 只搬清单里的列 —— 其余列**静默清零/丢默认值**，不报任何错，
   而 `DROP TABLE *_old` 之后原数据已不可恢复。
   ⇒ 现在统一改为「按 sqlite_master 里的原始 DDL 克隆」：列定义、默认值、CHECK、
   索引、触发器全部沿用，只摘掉指定的坏外键。新增列自动跟随，不需要再改本文件。
"""
import logging
import re

logger = logging.getLogger(__name__)

#: 列级 `REFERENCES <t>(...)` 及其后置动作（ON DELETE/UPDATE ...）。
_REF_RE = re.compile(
    r"\s*REFERENCES\s+([\"`\[]?)([A-Za-z0-9_]+)\1\s*\([^)]*\)"
    r"(?:\s+ON\s+(?:DELETE|UPDATE)\s+(?:CASCADE|SET\s+NULL|SET\s+DEFAULT|RESTRICT|NO\s+ACTION))*",
    re.I,
)
#: 表级 `PRIMARY KEY (id)` / 行内 `id TEXT PRIMARY KEY` —— 只给 entities 改复合主键用。
_PK_TABLE_RE = re.compile(r"PRIMARY\s+KEY\s*\(\s*id\s*\)", re.I)
_PK_INLINE_RE = re.compile(r"\bid\s+TEXT\s+PRIMARY\s+KEY\b", re.I)


def _strip_refs(sql: str, drop: set, fix: dict) -> str:
    """从 DDL 里摘掉指向 `drop` 的外键、把指向 `fix` 旧名的引用改回新名。"""
    def _sub(m):
        target = m.group(2)
        if target in fix:
            return m.group(0).replace(target, fix[target])
        if target in drop:
            return ""
        return m.group(0)

    # ⚠️ 顺序致命：**先删表级约束行，再做列级替换**。
    #   反过来会把 `FOREIGN KEY (source_id, branch) REFERENCES entities(id, branch),`
    #   的 REFERENCES 段先摘掉，该行只剩 `FOREIGN KEY (source_id, branch),` ——
    #   此时行内已无 "entities"，表级整行删除的判据不再成立，于是留下半句语法，
    #   `conn.execute(ddl)` 报 `near ",": syntax error`（实测把 init_db 整条打断）。
    kept = []
    for ln in sql.splitlines():
        up = ln.upper()
        if "FOREIGN KEY" in up and any(t.upper() in up for t in drop):
            continue          # 表级约束整行去掉
        kept.append(ln)
    out = _REF_RE.sub(_sub, "\n".join(kept))
    # 删掉最后一列/最后一条约束后可能留下悬空逗号（`... , )`），SQLite 不接受
    return re.sub(r",\s*\)", ")", out)


def _rebuild_table(conn, table: str, *, drop_ref=(), fix_ref=None, pk_cols=None) -> int:
    """按原 DDL 克隆重建一张表，保留**全部**列/索引/触发器，返回列数。

    :param drop_ref: 要摘掉的被引用表名（坏外键）
    :param fix_ref:  {旧名: 新名}，把因 RENAME 被 SQLite 改写的引用还原
    :param pk_cols: 需要重写主键时给出的列名（entities 的 (id, branch)）
    """
    row = conn.execute(
        "SELECT sql FROM sqlite_master WHERE type='table' AND name=?", (table,)).fetchone()
    if not row or not row[0]:
        return 0
    ddl = _strip_refs(row[0], set(drop_ref), dict(fix_ref or {}))
    if pk_cols:
        ddl = _PK_TABLE_RE.sub("PRIMARY KEY (%s)" % ", ".join(pk_cols), ddl)
        ddl = _PK_INLINE_RE.sub("id TEXT NOT NULL", ddl)
    info = conn.execute('PRAGMA table_info("%s")' % table).fetchall()
    cols = [c[1] for c in info]
    # NOT NULL 列在旧库里可能是 NULL（DEFAULT 不约束显式 NULL）⇒ 用默认值兜住，避免整迁移失败
    sel = []
    for c in info:
        name, dflt, notnull = c[1], c[4], c[3]
        if notnull and dflt is not None:
            sel.append('COALESCE("%s", %s)' % (name, dflt))
        else:
            sel.append('"%s"' % name)
    idx = [r[0] for r in conn.execute(
        "SELECT sql FROM sqlite_master WHERE type='index' AND tbl_name=? AND sql IS NOT NULL",
        (table,))]
    trg = [r[0] for r in conn.execute(
        "SELECT sql FROM sqlite_master WHERE type='trigger' AND tbl_name=? AND sql IS NOT NULL",
        (table,))]
    old = table + "_old"
    # ⚠️ `PRAGMA foreign_keys` 在**事务内是 no-op**（Python sqlite3 可能已有隐式事务），
    #   所以必须先 commit 再改；而且改完必须**还原**——本连接是全进程共享的，
    #   一旦停在 OFF，document_chunks/doc_metadata 的 ON DELETE CASCADE 与所有其它
    #   外键在后续运行期静默失效（迁移"顺手"把线上约束关掉了）。
    _prev = conn.execute("PRAGMA foreign_keys").fetchone()
    _prev_fk = int(_prev[0]) if _prev else 0
    conn.commit()
    conn.execute("PRAGMA foreign_keys=OFF")
    try:
        # 上次中断（重命名成功、建表成功、拷贝中断）会留下 `<table>_old`，
        # 不清掉就永久阻塞后续迁移（第二次跑到这里直接
        # "there is already another table or index with this name"）。
        # ⚠️ 不能一律 DROP 残留：中断点可能落在"新表已建但还没拷数据"，
        #    此时 `<table>` 是**空壳**、`_old` 才是真数据（就地丢 = 静默数据丢失）。
        #    判据：`_old` 有行而 `<table>` 为空 ⇒ 先把 `_old` 还原成 `<table>`。
        if conn.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name=?",
                        (old,)).fetchone():
            _n_old = conn.execute('SELECT COUNT(*) FROM "%s"' % old).fetchone()[0]
            _has_tbl = conn.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name=?",
                                    (table,)).fetchone()
            _n_cur = conn.execute('SELECT COUNT(*) FROM "%s"' % table).fetchone()[0] if _has_tbl else 0
            if _n_old and not _n_cur and _has_tbl:
                conn.execute('DROP TABLE "%s"' % table)
                conn.execute('ALTER TABLE "%s" RENAME TO "%s"' % (old, table))
                logger.warning("rebuild: %s 上次中断留下空壳，已从 %s 还原 %d 行",
                               table, old, _n_old)
            else:
                conn.execute('DROP TABLE "%s"' % old)
        conn.execute('ALTER TABLE "%s" RENAME TO "%s"' % (table, old))
        conn.execute(ddl)
        conn.execute('INSERT INTO "%s" (%s) SELECT %s FROM "%s"'
                     % (table, ", ".join('"%s"' % c for c in cols), ", ".join(sel), old))
        conn.execute('DROP TABLE "%s"' % old)
        for _sql in idx + trg:
            conn.execute(_sql)
        conn.commit()
    except Exception:
        # ⚠️ 失败必须回滚：否则"已 RENAME、新表未建"的半成品状态会落盘，
        #   下次进来连 ALTER 都做不了（残留 _old 撞名），整个 init_db 永久卡死。
        try:
            conn.rollback()
        except Exception as _re:      # noqa: BLE001
            logger.warning("rebuild: %s 回滚失败（连接可能已坏）: %s", table, _re)
        raise
    finally:
        # 还原同样必须先 commit：**PRAGMA 在事务内是 no-op**（重建过程里有 DML，
        # Python sqlite3 会处于未提交事务）—— 否则"恢复 ON"这句会被静默忽略，
        # 连接照样永久停在 OFF，而代码看起来是"已经还原了"。
        conn.execute("PRAGMA foreign_keys=ON" if _prev_fk else "PRAGMA foreign_keys=OFF")
    return len(cols)


def _sync_seq(conn, tables) -> None:
    for t in tables:
        try:
            conn.execute(
                "UPDATE sqlite_sequence SET seq=(SELECT COALESCE(MAX(id),0) FROM \"%s\") WHERE name=?"
                % t, (t,))
        except Exception as _se:      # noqa: BLE001
            # 非 AUTOINCREMENT / 无 sqlite_sequence 行 —— 正常情况，但仍留痕便于排查
            logger.debug("rebuild: 同步 %s 自增序列跳过: %s", t, _se)
def _rebuild_entities_pk(conn):
    """实体版本化迁移：entities 由 id 单列主键 → (id, branch) 复合主键。

    SQLite 不支持 ALTER 修改主键，采用「按原 DDL 克隆 + 改主键 + 拷全列」：
    - 幂等：检测到已是 id+branch 两列主键则跳过
    - 老库单列主键时重建（relations 的 REFERENCES 未启用外键约束，安全）
    - 必须在 _migrate_columns 之后执行（graph_source/graph_x/graph_y 等列已补齐）
    ⚠️ 不再手抄列清单：旧实现只搬 19 列，真库 28 列 ⇒ temporal / canonical_id /
    sysml_version_id / acceptance_criteria 等语义列会被静默丢掉。
    """
    cols = conn.execute("PRAGMA table_info(entities)").fetchall()
    pk_cols = [c["name"] for c in cols if c["pk"] > 0]
    if len(pk_cols) == 2:
        return  # 已是复合主键
    n = _rebuild_table(conn, "entities", pk_cols=["id", "branch"])
    _sync_seq(conn, ("entities",))
    conn.commit()
    print("[init_db] 迁移: entities 重建为复合主键 (id, branch)（实体版本化，保留 %d 列）" % n)


def _repair_relations_fk(conn):
    """修复 relations 表外键失效问题。

    根因：_rebuild_entities_pk 执行 `ALTER TABLE entities RENAME TO entities_old` 时，
    SQLite（≥3.25）会自动把 relations 表内 `REFERENCES entities(id)` 改写为
    `REFERENCES "entities_old"(id)`；随后 DROP entities_old，FK 目标表消失。
    连接开启 PRAGMA foreign_keys=ON 时，任何 INSERT INTO relations 都会报
    `no such table: main.entities_old`。
    修复：检测到 schema 含 entities_old 引用则重建 relations 表（去掉坏 FK）——
    实体版本化后 entities 主键为 (id, branch) 复合键，单列 FK REFERENCES entities(id)
    本就不能成立，直接移除。列/索引/触发器全部沿用原 DDL。
    """
    row = conn.execute(
        "SELECT sql FROM sqlite_master WHERE type='table' AND name='relations'").fetchone()
    if not row:
        return
    _ddl = row[0] or ""
    # ⚠️ 不能只看 `entities_old`：`_rebuild_entities_pk` 在 RENAME 之前就把
    #   `PRAGMA foreign_keys` 关了，SQLite 因此**不会**把 `REFERENCES entities(id)`
    #   改写成 entities_old ⇒ 这里的判据恒不成立，relations 留下「单列 FK 指向
    #   复合主键 (id, branch)」——没有唯一键可引用，之后每次 INSERT INTO relations
    #   都报 `foreign key mismatch - "relations" referencing "entities"`。
    if "entities_old" not in _ddl and "REFERENCES entities" not in _ddl:
        return
    # 实体已是复合主键 (id, branch)：单列 `REFERENCES entities(id)` 没有唯一键可引用，
    # 留着就会让每次 INSERT INTO relations 报 `foreign key mismatch`。⇒ 两种引用名都摘。
    n = _rebuild_table(conn, "relations", drop_ref=("entities_old", "entities"))
    _sync_seq(conn, ("relations",))
    conn.commit()
    print("[init_db] 迁移: relations 重建（移除失效的 entities_old 外键引用，保留 %d 列）" % n)


def _rename_release_branch(conn):
    """分支改名迁移：release/v1.2 → release（统一发布分支名）。

    幂等：branches 表无 release/v1.2 则跳过。
    级联改名所有引用旧名的行：branches(name/parent_branch)、entities、relations、
    documents、document_chunks、merge_requests(source/target)。先改 branches.name
    （UNIQUE 约束，旧名行先改走避免与已存在的 release 行冲突）。
    """
    if not conn.execute("SELECT 1 FROM branches WHERE name='release/v1.2'").fetchone():
        return
    # ⚠️ `branches.name` 是 UNIQUE：目标名已存在（种子默认分支、或上次跑到一半）
    #   时 `UPDATE ... SET name='release'` 直接抛 UNIQUE constraint failed，整个
    #   init_db 中止。此时旧行的**数据**已分别迁到 release（下面几条 UPDATE），
    #   所以只需删掉旧分支行；不存在同名行时才做改名。
    if conn.execute("SELECT 1 FROM branches WHERE name='release'").fetchone():
        conn.execute("UPDATE branches SET parent_branch='release' WHERE parent_branch='release/v1.2'")
        conn.execute("DELETE FROM branches WHERE name='release/v1.2'")
    else:
        conn.execute("UPDATE branches SET name='release' WHERE name='release/v1.2'")
        conn.execute("UPDATE branches SET parent_branch='release' WHERE parent_branch='release/v1.2'")
    conn.execute("UPDATE entities SET branch='release' WHERE branch='release/v1.2'")
    conn.execute("UPDATE relations SET branch='release' WHERE branch='release/v1.2'")
    conn.execute("UPDATE documents SET branch='release' WHERE branch='release/v1.2'")
    conn.execute("UPDATE document_chunks SET branch='release' WHERE branch='release/v1.2'")
    conn.execute("UPDATE merge_requests SET source_branch='release' WHERE source_branch='release/v1.2'")
    conn.execute("UPDATE merge_requests SET target_branch='release' WHERE target_branch='release/v1.2'")
    conn.commit()
    print("[init_db] 迁移: 发布分支 release/v1.2 → release（级联改名）")

def _repair_documents_fk(conn):
    """修复 documents 表失效外键（data_sources_old 引用）。

    根因：_migrate_data_source_tables 重建 data_sources 时执行
    `ALTER TABLE data_sources RENAME TO data_sources_old`，SQLite 会自动把
    documents 表的 `REFERENCES data_sources(id)` 改写为
    `REFERENCES data_sources_old(id)`；随后 DROP data_sources_old，FK 目标表消失。
    连接开启 PRAGMA foreign_keys=ON 时，任何 documents 写操作（文档上传、
    发布快照 snapshot_documents 的 DELETE/INSERT）都会报
    `no such table: main.data_sources_old`。
    修复：检测到该坏外键则按原 DDL 克隆重建 documents / document_chunks /
    doc_metadata（source_id 保留为普通列；chunks/metadata 的 document_id 外键
    重新指向新 documents 表，ON DELETE CASCADE 语义保持）。

    ⚠️ 旧实现手抄了 documents 的 17 列，真库 31 列 —— 一旦触发，lifecycle_status /
    folder_id / summary / ocr_progress / content_sha256 / origin 等列全部丢失
    （且这些列在克隆点之后才被其它迁移补上，所以"反正会补回来"不成立：
    补的是空默认值，不是原值）。
    """
    fks = conn.execute("PRAGMA foreign_key_list(documents)").fetchall()
    if not any(r["table"] == "data_sources_old" for r in fks):
        return
    n1 = _rebuild_table(conn, "documents", drop_ref=("data_sources_old",))
    # documents 已被 rename 过一次 ⇒ 另两表里对它的引用已被改写成 documents_old，需还原
    n2 = _rebuild_table(conn, "document_chunks", fix_ref={"documents_old": "documents"})
    n3 = _rebuild_table(conn, "doc_metadata", fix_ref={"documents_old": "documents"})
    # 老库可能根本没有这两张表（早期版本）—— 有才建索引，缺表不是失败
    if conn.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='document_chunks'"
                    ).fetchone():
        conn.execute("CREATE INDEX IF NOT EXISTS idx_chunks_doc ON document_chunks(document_id)")
    _sync_seq(conn, ("documents", "document_chunks", "doc_metadata"))
    conn.commit()
    print("[init_db] 迁移: documents 重建（移除失效的 data_sources_old 外键引用；"
          "documents %d 列 / chunks %d 列 / metadata %d 列）" % (n1, n2, n3))


def _rename_dev_branch(conn):
    """主开发分支改名：dev → dev（默认三分支 release / dev / personal）。

    幂等：branches 表无 dev 则跳过。级联改名所有引用旧名的行：
    branches(name/parent_branch)、entities、relations、documents、document_chunks、
    merge_requests(source/target)、settings(default_branch)。
    同时清理种子示例分支（dev/knowledge-jul，含其数据），并补默认 personal 分支。
    """
    if not conn.execute("SELECT 1 FROM branches WHERE name='dev/main'").fetchone():
        return
    # 同 _rename_release_branch：`branches.name` UNIQUE，目标已存在时改名为撞键。
    if conn.execute("SELECT 1 FROM branches WHERE name='dev'").fetchone():
        conn.execute("UPDATE branches SET parent_branch='dev' WHERE parent_branch='dev/main'")
        conn.execute("DELETE FROM branches WHERE name='dev/main'")
    else:
        conn.execute("UPDATE branches SET name='dev' WHERE name='dev/main'")
        conn.execute("UPDATE branches SET parent_branch='dev' WHERE parent_branch='dev/main'")
    conn.execute("UPDATE entities SET branch='dev' WHERE branch='dev/main'")
    conn.execute("UPDATE relations SET branch='dev' WHERE branch='dev/main'")
    conn.execute("UPDATE documents SET branch='dev' WHERE branch='dev/main'")
    conn.execute("UPDATE document_chunks SET branch='dev' WHERE branch='dev/main'")
    conn.execute("UPDATE merge_requests SET source_branch='dev' WHERE source_branch='dev/main'")
    conn.execute("UPDATE merge_requests SET target_branch='dev' WHERE target_branch='dev/main'")
    conn.execute("UPDATE settings SET value='dev' WHERE key='default_branch' AND value='dev/main'")
    # 默认三分支：清理种子示例分支 dev/knowledge-jul（含其数据）并补 personal
    conn.execute("DELETE FROM document_chunks WHERE branch='dev/knowledge-jul'")
    conn.execute("DELETE FROM documents WHERE branch='dev/knowledge-jul'")
    conn.execute("DELETE FROM relations WHERE branch='dev/knowledge-jul'")
    conn.execute("DELETE FROM entities WHERE branch='dev/knowledge-jul'")
    conn.execute("DELETE FROM branches WHERE name='dev/knowledge-jul'")
    conn.execute("INSERT OR IGNORE INTO branches (name, branch_type, parent_branch, description) "
                 "VALUES ('personal', 'personal', 'dev', '个人工作分支')")
    conn.commit()
    print("[init_db] 迁移: 主开发分支 dev/main → dev（级联改名 + 默认三分支 release/dev/personal）")
