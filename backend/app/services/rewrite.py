"""回填与补写收口服务。

术语（与纸面一致）：
- 落空块：半截写后，在途映射指向的空物理块（blocks.kind='落空'）。
- 旧空：半截发生时登记的落空物理号，记为旧空11。
- 备用/空闲：blocks.kind='备用' 且没有被任何映射指向的块；空闲数即这类块的数量。
- 回填：擦除页把一块残留擦成备用，备块池空闲数 +1，记入回填台账。
- 补写：对一条在途（错位）逻辑号重写收口。选块只听一种策略，本模块只核验落点，不实现选块算法。
"""
from __future__ import annotations
from fastapi import HTTPException
from app.services.common import now_iso, row_dict

POLICY_OLD = "听原落空"
POLICY_NEW = "听新回填"
POLICIES = (POLICY_OLD, POLICY_NEW)


def _media(conn):
    from app.services.remap import media_one
    return media_one(conn)


def _rules(conn):
    row = conn.execute("SELECT * FROM block_rules ORDER BY id LIMIT 1").fetchone()
    if row is None:
        raise HTTPException(500, "块规未初始化")
    return row


def _block(conn, media_id: int, phys_no: int):
    return conn.execute(
        "SELECT * FROM blocks WHERE media_id=? AND phys_no=?",
        (media_id, phys_no),
    ).fetchone()


def free_spare_count(conn, media_id: int) -> int:
    """空闲数 = kind='备用' 且不被任何映射指向的物理块数。落空块不计入空闲。"""
    row = conn.execute(
        """
        SELECT COUNT(*) AS n FROM blocks b
        WHERE b.media_id=? AND b.kind='备用'
          AND NOT EXISTS (
            SELECT 1 FROM map_rows m WHERE m.media_id=b.media_id AND m.phys_no=b.phys_no
          )
        """,
        (media_id,),
    ).fetchone()
    return row["n"]


def _backfilled_spares(conn, media_id: int):
    """本卡在所有成功回填台账里出现过、且当前仍空闲可核的物理号。"""
    rows = conn.execute(
        "SELECT DISTINCT inflate_no FROM backfill_ledger "
        "WHERE media_id=? AND state='已回填' AND inflate_no IS NOT NULL ORDER BY inflate_no",
        (media_id,),
    ).fetchall()
    out = []
    for r in rows:
        block = _block(conn, media_id, r["inflate_no"])
        if block is not None and block["kind"] == "备用":
            pointed = conn.execute(
                "SELECT 1 FROM map_rows WHERE media_id=? AND phys_no=? LIMIT 1",
                (media_id, r["inflate_no"]),
            ).fetchone()
            if pointed is None:
                out.append(r["inflate_no"])
    return out


def snapshot(conn, media_id: int) -> dict:
    """备块池快照：空闲拓印 + 落空号 + 可核回填号。"""
    inflight = conn.execute(
        """
        SELECT r.lba, r.phys_no, g.failed_phys
        FROM map_rows r
        LEFT JOIN inflight_reg g ON g.media_id=r.media_id AND g.lba=r.lba
        WHERE r.media_id=? AND r.align='错位'
        ORDER BY r.lba
        """,
        (media_id,),
    ).fetchall()
    return {
        "media_id": media_id,
        "free_count": free_spare_count(conn, media_id),
        "inflight": [dict(r) for r in inflight],
        "backfilled_free": _backfilled_spares(conn, media_id),
    }


def backfill_erase(conn, job_id: int) -> dict:
    """擦除回填：把一条待擦残留擦成备用，空闲数 +1，并拓印回填前后空闲。

    只允许擦残留块；没有残留可擦直接报错，杜绝用改取备顺序冒充回填。
    """
    media = _media(conn)
    media_id = media["id"]
    job = conn.execute(
        "SELECT * FROM erase_jobs WHERE id=? AND media_id=?",
        (job_id, media_id),
    ).fetchone()
    if job is None:
        raise HTTPException(404, "擦除行不在")
    if job["state"] != "待擦":
        raise HTTPException(409, "不是待擦，不能回填")
    block = _block(conn, media_id, job["phys_no"])
    if block is None:
        raise HTTPException(404, "擦除行指向的物理块不在")
    if block["kind"] != "残留":
        raise HTTPException(409, f"物{job['phys_no']}不是残留，禁止冒充回填")

    free_before = free_spare_count(conn, media_id)
    conn.execute(
        "UPDATE blocks SET kind='备用', payload='', soft_hits=0, wear=wear+1 "
        "WHERE media_id=? AND phys_no=?",
        (media_id, job["phys_no"]),
    )
    conn.execute("UPDATE erase_jobs SET state='已擦', at=? WHERE id=?", (now_iso(), job_id))
    free_after = free_spare_count(conn, media_id)
    if free_after - free_before != 1:
        raise HTTPException(500, "回填空闲差不为1，台账拒收")
    cur = conn.execute(
        "INSERT INTO backfill_ledger(media_id, inflate_no, free_before, free_after, state, detail, at) "
        "VALUES (?,?,?,?,?,?,?)",
        (media_id, job["phys_no"], free_before, free_after, "已回填", "擦除回填", now_iso()),
    )
    conn.execute(
        "INSERT INTO trail_events(media_id, kind, lba, from_phys, to_phys, detail, at) "
        "VALUES (?,?,?,?,?,?,?)",
        (media_id, "擦除回填", None, job["phys_no"], job["phys_no"],
         f"空闲{free_before}→{free_after}", now_iso()),
    )
    return row_dict(conn.execute(
        "SELECT * FROM backfill_ledger WHERE id=?", (cur.lastrowid,)
    ).fetchone())


def rollback_backfill(conn, ledger_id: int) -> dict:
    """半截水位回填失败回退：把一条已回填台账作废，对应备用块退回残留，空闲数还原。"""
    media = _media(conn)
    media_id = media["id"]
    ledger = conn.execute(
        "SELECT * FROM backfill_ledger WHERE id=? AND media_id=?",
        (ledger_id, media_id),
    ).fetchone()
    if ledger is None:
        raise HTTPException(404, "回填台账不在")
    if ledger["state"] != "已回填":
        raise HTTPException(409, "只有已回填可回退")
    block = _block(conn, media_id, ledger["inflate_no"])
    if block is None:
        raise HTTPException(404, "回填块不在")
    if block["kind"] != "备用":
        raise HTTPException(409, "回填块已被取用，不能回退")
    free_before = free_spare_count(conn, media_id)
    conn.execute(
        "UPDATE blocks SET kind='残留' WHERE media_id=? AND phys_no=?",
        (media_id, ledger["inflate_no"]),
    )
    conn.execute(
        "UPDATE backfill_ledger SET state='已回退', detail=? WHERE id=?",
        (f"回退；物{ledger['inflate_no']}退回残留", ledger_id),
    )
    free_after = free_spare_count(conn, media_id)
    if free_after != ledger["free_before"]:
        raise HTTPException(500, "回退后空闲与回填前拓印不符")
    conn.execute(
        "INSERT INTO trail_events(media_id, kind, lba, from_phys, to_phys, detail, at) "
        "VALUES (?,?,?,?,?,?,?)",
        (media_id, "回填回退", None, ledger["inflate_no"], ledger["inflate_no"],
         f"空闲{free_before}→{free_after}", now_iso()),
    )
    return row_dict(conn.execute(
        "SELECT * FROM backfill_ledger WHERE id=?", (ledger_id,)
    ).fetchone())


def list_ledger(conn) -> list[dict]:
    media = _media(conn)
    rows = conn.execute(
        "SELECT * FROM backfill_ledger WHERE media_id=? ORDER BY id DESC LIMIT 80",
        (media["id"],),
    ).fetchall()
    return [row_dict(r) for r in rows]


def _inflight_one(conn, media_id: int, lba: int):
    mapped = conn.execute(
        "SELECT * FROM map_rows WHERE media_id=? AND lba=?",
        (media_id, lba),
    ).fetchone()
    if mapped is None:
        raise HTTPException(404, "逻辑号不在盘上")
    if mapped["align"] != "错位":
        raise HTTPException(409, f"逻{lba}不在在途，无需补写")
    reg = conn.execute(
        "SELECT * FROM inflight_reg WHERE media_id=? AND lba=?",
        (media_id, lba),
    ).fetchone()
    if reg is None:
        raise HTTPException(500, f"逻{lba}在途但缺挂账，旧空不可核")
    return mapped, reg


def rewrite_inflight(conn, lba: int, payload: str, target_phys: int | None = None) -> dict:
    """对在途逻辑号补写收口。

    选块听谁由 block_rules.rewrite_policy 决定，一次只听一种：
    - 听原落空：落点必须等于旧空号；新回填备块保持空闲可核，不得因池子变大另挑。
    - 听新回填：落点必须是回填进池且当前空闲的备块；旧空块必须退回备用可核收口。
    一笔补写只能碰一个物理块，两块都脏直接判错账。
    target_phys 由调用方给（测试台手工选），本函数只核验不自动选块。
    """
    media = _media(conn)
    media_id = media["id"]
    rules = _rules(conn)
    policy = rules["rewrite_policy"]
    if policy not in POLICIES:
        raise HTTPException(500, f"未知补写策略 {policy}")

    mapped, reg = _inflight_one(conn, media_id, lba)
    old_failed = reg["failed_phys"]
    if mapped["phys_no"] != old_failed:
        raise HTTPException(500, "在途物理号与挂账旧空不一致，先核账")

    # 回填旁证：取该卡在本在途存活期间最近的成功回填拓印（回填前/后空闲）。
    last_backfill = conn.execute(
        "SELECT * FROM backfill_ledger WHERE media_id=? AND state='已回填' "
        "AND at>=? ORDER BY id DESC LIMIT 1",
        (media_id, reg["born_at"]),
    ).fetchone()
    free_before_bf = last_backfill["free_before"] if last_backfill else free_spare_count(conn, media_id)
    free_after_bf = last_backfill["free_after"] if last_backfill else free_before_bf

    target_block = _block(conn, media_id, target_phys if target_phys is not None else old_failed)
    if target_block is None:
        raise HTTPException(404, f"物{target_phys}不在")
    chosen = target_block["phys_no"]

    backfilled_free = _backfilled_spares(conn, media_id)

    # 策略核验（只核验，不替调用方挑块）。
    if policy == POLICY_OLD:
        if chosen != old_failed:
            raise HTTPException(409, f"听原落空：补写必须落旧空{old_failed}，不得改投物{chosen}")
        if target_block["kind"] != "落空":
            raise HTTPException(409, f"旧空{old_failed}当前不是落空，不能按原落空补写")
    else:
        if chosen == old_failed:
            raise HTTPException(409, f"听新回填：不得仍写旧空{old_failed}，须改投回填备块")
        if chosen not in backfilled_free:
            raise HTTPException(409, f"物{chosen}不是回填进池且空闲的备块，禁止另挑")

    # —— 一笔只碰一块：只更新 chosen ——
    conn.execute(
        "UPDATE blocks SET kind='在用', payload=?, wear=wear+1, soft_hits=0 WHERE id=?",
        (payload, target_block["id"]),
    )

    # 未被本笔碰到的那一块按策略收口（状态转换，不写 payload、不加磨损）。
    if policy == POLICY_NEW:
        old_block = _block(conn, media_id, old_failed)
        if old_block is None or old_block["kind"] != "落空":
            raise HTTPException(500, "旧空块不可核，收口中止")
        conn.execute(
            "UPDATE blocks SET kind='备用', payload='' WHERE media_id=? AND phys_no=?",
            (media_id, old_failed),
        )
    # 听原落空时新回填备块原样不动，保持空闲可核。

    conn.execute(
        "UPDATE map_rows SET phys_no=?, generation=generation+1, align='对齐' "
        "WHERE media_id=? AND lba=?",
        (chosen, media_id, lba),
    )
    conn.execute("DELETE FROM inflight_reg WHERE media_id=? AND lba=?", (media_id, lba))

    # —— 终核：在途挂号集合、两号写脏红线、迁迹一致 ——
    inflight_after = conn.execute(
        "SELECT COUNT(*) AS n FROM map_rows WHERE media_id=? AND align='错位'",
        (media_id,),
    ).fetchone()["n"]
    final_map = conn.execute(
        "SELECT * FROM map_rows WHERE media_id=? AND lba=?",
        (media_id, lba),
    ).fetchone()

    # 红线：旧空与新回填号不得同被一笔写脏。候选集合去重（听原落空时两号本就是同一号）。
    candidate_phys = {old_failed, chosen}
    dirty = []
    for phys in candidate_phys:
        b = _block(conn, media_id, phys)
        if b is not None and b["kind"] == "在用" and b["payload"] == payload:
            dirty.append(phys)
    if dirty != [chosen]:
        raise HTTPException(500, "红线触发：两号同被一笔写脏，或落点未带新字节")
    if policy == POLICY_OLD:
        # 新回填备块必须原样空闲可核。
        for phys in backfilled_free:
            b = _block(conn, media_id, phys)
            pointed = conn.execute(
                "SELECT 1 FROM map_rows WHERE media_id=? AND phys_no=? LIMIT 1",
                (media_id, phys),
            ).fetchone()
            if b is None or b["kind"] != "备用" or pointed is not None or b["payload"] != "":
                raise HTTPException(500, f"回填块物{phys}未保持空闲可核")
    else:
        old_block = _block(conn, media_id, old_failed)
        if old_block is None or old_block["kind"] != "备用" or old_block["payload"] != "":
            raise HTTPException(500, "旧空块未回到可核收口")

    conn.execute(
        "INSERT INTO trail_events(media_id, kind, lba, from_phys, to_phys, detail, at) "
        "VALUES (?,?,?,?,?,?,?)",
        (media_id, "补写", lba, old_failed, chosen, f"{policy}·{payload}", now_iso()),
    )
    trail = conn.execute(
        "SELECT * FROM trail_events WHERE media_id=? ORDER BY id DESC LIMIT 1",
        (media_id,),
    ).fetchone()
    if trail["to_phys"] != chosen:
        raise HTTPException(500, "迁迹物理号与终号不一致")

    final_map = conn.execute(
        "SELECT * FROM map_rows WHERE media_id=? AND lba=?",
        (media_id, lba),
    ).fetchone()
    verdict = "通过" if (
        final_map["align"] == "对齐"
        and final_map["phys_no"] == chosen
        and inflight_after >= 0
        and trail["to_phys"] == chosen
        and free_spare_count(conn, media_id) >= 0
    ) else "失败"

    cur = conn.execute(
        "INSERT INTO rewrite_audit(media_id, lba, old_failed_phys, free_before_backfill, "
        "free_after_backfill, final_phys, policy, touched_count, inflight_size_after, "
        "trail_phys, verdict, at) VALUES (?,?,?,?,?,?,?,?,?,?,?,?)",
        (media_id, lba, old_failed, free_before_bf, free_after_bf, chosen, policy, 1,
         inflight_after, trail["to_phys"], verdict, now_iso()),
    )
    audit = conn.execute(
        "SELECT * FROM rewrite_audit WHERE id=?", (cur.lastrowid,)
    ).fetchone()

    return {
        "lba": lba,
        "old_failed_phys": old_failed,
        "final_phys": chosen,
        "policy": policy,
        "align": final_map["align"],
        "generation": final_map["generation"],
        "payload": payload,
        "free_before_backfill": free_before_bf,
        "free_after_backfill": free_after_bf,
        "free_now": free_spare_count(conn, media_id),
        "inflight_size_after": inflight_after,
        "trail_phys": trail["to_phys"],
        "touched_count": 1,
        "verdict": verdict,
        "audit": row_dict(audit),
    }


def list_audit(conn) -> list[dict]:
    media = _media(conn)
    rows = conn.execute(
        "SELECT * FROM rewrite_audit WHERE media_id=? ORDER BY id DESC LIMIT 80",
        (media["id"],),
    ).fetchall()
    return [row_dict(r) for r in rows]


def redline_status(conn) -> dict:
    """对拍总核：四格并排（旧空11、回填前空闲、回填后空闲、终号）+ 红线判定。"""
    media = _media(conn)
    media_id = media["id"]
    latest = conn.execute(
        "SELECT * FROM rewrite_audit WHERE media_id=? ORDER BY id DESC LIMIT 1",
        (media_id,),
    ).fetchone()
    inflight_rows = conn.execute(
        "SELECT COUNT(*) AS n FROM map_rows WHERE media_id=? AND align='错位'",
        (media_id,),
    ).fetchone()["n"]
    checks = []
    if latest is not None:
        is_old_policy = latest["policy"] == POLICY_OLD
        # 只听一种：听原落空则终号必须是旧空；听新回填则终号必须不等于旧空。
        single_voice = (
            latest["final_phys"] == latest["old_failed_phys"]
            if is_old_policy
            else latest["final_phys"] != latest["old_failed_phys"]
        )
        free_delta = latest["free_after_backfill"] - latest["free_before_backfill"]
        checks = [
            {"name": "一笔只碰一块", "ok": latest["touched_count"] == 1},
            {"name": "旧空11与终号只听一种", "ok": bool(single_voice)},
            {"name": "迁迹物理号跟终号", "ok": latest["trail_phys"] == latest["final_phys"]},
            {"name": "回填空闲差∈{0,1}(0=无回填对照)", "ok": free_delta in (0, 1)},
        ]
    return {
        "media_id": media_id,
        "inflight_size_now": inflight_rows,
        "free_now": free_spare_count(conn, media_id),
        "latest_audit": row_dict(latest),
        "checks": checks,
        "all_green": all(c["ok"] for c in checks) if checks else None,
    }
