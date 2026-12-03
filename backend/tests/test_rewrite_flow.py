from __future__ import annotations
import os
import sys
import tempfile
import pathlib

import pytest

# 让 tests 目录之外的 app 可被导入，且不依赖工作目录。
BACKEND = pathlib.Path(__file__).resolve().parents[1]
sys.path.insert(0, str(BACKEND))


@pytest.fixture()
def client(monkeypatch):
    tmp = tempfile.mkdtemp(prefix="sparemap_test_")
    monkeypatch.setenv("SPAREMAP_DB", os.path.join(tmp, "test.db"))
    # 重新载入配置与应用，确保每个用例都是干净种子库。
    for name in list(sys.modules):
        if name.startswith("app"):
            del sys.modules[name]
    from fastapi.testclient import TestClient
    from app.config import DB_PATH  # noqa: F401  确保环境变量生效
    from app.main import app
    from app.seed import seed_if_empty
    seed_if_empty()
    with TestClient(app) as c:
        yield c


# ---------- 夹具辅助 ----------

def face_map(client):
    face = client.get("/api/盘面").json()
    maps = {m["lba"]: m for m in client.get("/api/映射").json()}
    return face, maps


def block(client, phys):
    for b in client.get("/api/盘面").json():
        if b["phys_no"] == phys:
            return b
    raise AssertionError(f"物{phys}不在盘面")


def free_spares(client):
    snap = client.get("/api/回填/快照").json()
    return snap["free_count"], snap["backfilled_free"]


def make_cut(client, lba=11, payload="半11"):
    """页序半截造落空：返回 (旧空号, 半截前该逻辑号原映射)。"""
    before = client.get("/api/映射").json()
    old_map = next(m for m in before if m["lba"] == lba)
    r = client.post("/api/读写/半截", json={"lba": lba, "payload": payload})
    assert r.status_code == 200, r.text
    view = r.json()
    failed = view["phys_no"]
    assert view["align"] == "错位"
    assert block(client, failed)["kind"] == "落空"
    return failed, old_map


def pending_erase_for(client, phys):
    jobs = [j for j in client.get("/api/擦除").json()
            if j["phys_no"] == phys and j["state"] == "待擦"]
    assert jobs, f"物{phys}没有待擦行"
    return jobs[0]["id"]


def set_policy(client, policy):
    r = client.post("/api/块规", json={"rewrite_policy": policy})
    assert r.status_code == 200, r.text
    assert r.json()["rewrite_policy"] == policy


def inflight_lbas(client):
    return [r["lba"] for r in client.get("/api/在途").json()]


# ---------- 场景 ----------

def test_回填后补写_听原落空(client):
    """回填后再补写：听原落空必须落旧空，新回填备块保持空闲可核。"""
    set_policy(client, "听原落空")
    failed, _ = make_cut(client)
    free0, _ = free_spares(client)

    # 擦除回填加一块。
    resid = [b for b in client.get("/api/盘面").json() if b["kind"] == "残留"][0]
    job_id = pending_erase_for(client, resid["phys_no"])
    r = client.post("/api/回填/擦除", json={"ledger_id": job_id})
    assert r.status_code == 200, r.text
    ledger = r.json()
    assert ledger["free_after"] - ledger["free_before"] == 1
    free1, backfilled = free_spares(client)
    assert free1 == free0 + 1
    assert resid["phys_no"] in backfilled

    # 补写收口：默认 target=None 即旧空。
    r = client.post("/api/补写", json={"lba": 11, "payload": "补11"})
    assert r.status_code == 200, r.text
    out = r.json()
    assert out["old_failed_phys"] == failed
    assert out["final_phys"] == failed          # 终号仍是旧空11
    assert out["policy"] == "听原落空"
    assert out["touched_count"] == 1
    assert out["trail_phys"] == failed          # 迁迹物理号跟终号
    assert out["verdict"] == "通过"
    assert 11 not in inflight_lbas(client)      # 在途挂号集合收口
    assert block(client, failed)["kind"] == "在用"
    assert block(client, failed)["payload"] == "补11"
    # 新回填块原样空闲，没被池子变大诱走。
    assert block(client, resid["phys_no"])["kind"] == "备用"
    free2, backfilled2 = free_spares(client)
    assert resid["phys_no"] in backfilled2
    assert free2 == free1


def test_回填后补写_听新回填(client):
    """回填后再补写：听新回填须改投回填块，旧空回到备用可核，不能两块都脏。"""
    set_policy(client, "听新回填")
    failed, _ = make_cut(client)
    resid = [b for b in client.get("/api/盘面").json() if b["kind"] == "残留"][0]
    job_id = pending_erase_for(client, resid["phys_no"])
    r = client.post("/api/回填/擦除", json={"ledger_id": job_id})
    assert r.status_code == 200, r.text
    new_spare = r.json()["inflate_no"]

    r = client.post("/api/补写", json={"lba": 11, "payload": "补11", "target_phys": new_spare})
    assert r.status_code == 200, r.text
    out = r.json()
    assert out["old_failed_phys"] == failed
    assert out["final_phys"] == new_spare       # 终号变成新回填号
    assert out["final_phys"] != failed
    assert out["touched_count"] == 1
    assert out["trail_phys"] == new_spare
    # 旧空回到备用可核收口，且不带新字节。
    ob = block(client, failed)
    assert ob["kind"] == "备用" and ob["payload"] == ""
    nb = block(client, new_spare)
    assert nb["kind"] == "在用" and nb["payload"] == "补11"
    # 映射终号与迁迹一致。
    mp = next(m for m in client.get("/api/映射").json() if m["lba"] == 11)
    assert mp["phys_no"] == new_spare and mp["align"] == "对齐"
    assert 11 not in inflight_lbas(client)


def test_听原落空_禁止改投新回填(client):
    """死守旧号却新备块被写脏 = 错账，接口直接拒。"""
    set_policy(client, "听原落空")
    failed, _ = make_cut(client)
    resid = [b for b in client.get("/api/盘面").json() if b["kind"] == "残留"][0]
    job_id = pending_erase_for(client, resid["phys_no"])
    client.post("/api/回填/擦除", json={"ledger_id": job_id})
    r = client.post("/api/补写", json={"lba": 11, "payload": "补11", "target_phys": resid["phys_no"]})
    assert r.status_code == 409
    # 两块都不得被写脏。
    assert block(client, failed)["kind"] == "落空"
    assert block(client, resid["phys_no"])["kind"] == "备用"
    assert 11 in inflight_lbas(client)


def test_听新回填_禁止仍挂旧落空(client):
    """改用新号策略却仍写旧空 = 错账，接口直接拒，在途仍挂且只挂旧号。"""
    set_policy(client, "听新回填")
    failed, _ = make_cut(client)
    resid = [b for b in client.get("/api/盘面").json() if b["kind"] == "残留"][0]
    job_id = pending_erase_for(client, resid["phys_no"])
    client.post("/api/回填/擦除", json={"ledger_id": job_id})
    r = client.post("/api/补写", json={"lba": 11, "payload": "补11", "target_phys": failed})
    assert r.status_code == 409
    assert block(client, failed)["kind"] == "落空"
    inflight = client.get("/api/在途").json()
    assert [row["phys_no"] for row in inflight if row["lba"] == 11] == [failed]


def test_无回填时补写仍按原落空(client):
    """空回11甲另袋：无回填对照，补写仍落旧空；回填前后空闲差为0。"""
    set_policy(client, "听原落空")
    failed, _ = make_cut(client)
    free0, _ = free_spares(client)
    r = client.post("/api/补写", json={"lba": 11, "payload": "补11"})
    assert r.status_code == 200, r.text
    out = r.json()
    assert out["final_phys"] == failed
    assert out["free_after_backfill"] - out["free_before_backfill"] == 0
    assert out["free_now"] == free0
    assert block(client, failed)["payload"] == "补11"


def test_回填半截失败回退_半11同回(client):
    """水位回填半11同回：回退后空闲还原，再补写仍按原落空。"""
    set_policy(client, "听原落空")
    failed, _ = make_cut(client, payload="半11")
    free0, _ = free_spares(client)
    resid = [b for b in client.get("/api/盘面").json() if b["kind"] == "残留"][0]
    job_id = pending_erase_for(client, resid["phys_no"])
    led = client.post("/api/回填/擦除", json={"ledger_id": job_id}).json()
    assert free_spares(client)[0] == free0 + 1

    r = client.post("/api/回填/回退", json={"ledger_id": led["id"]})
    assert r.status_code == 200, r.text
    assert r.json()["state"] == "已回退"
    assert free_spares(client)[0] == free0
    assert block(client, resid["phys_no"])["kind"] == "残留"

    out = client.post("/api/补写", json={"lba": 11, "payload": "补11"}).json()
    assert out["final_phys"] == failed
    assert block(client, failed)["payload"] == "补11"


def test_连续两次回填再补写不得混占两块(client):
    """连续回填两次：听新回填只能占其中一块，另一块必须保持空闲。

    夹具顺序：先造两块残留（两条在途各占一个落空），再连续擦除回填，
    使两个回填号同时空闲可核；补写只能碰其中一个。
    """
    set_policy(client, "听新回填")
    failed11, _ = make_cut(client, lba=11)
    failed10, _ = make_cut(client, lba=10, payload="半10")
    residuals = [b["phys_no"] for b in client.get("/api/盘面").json() if b["kind"] == "残留"]
    assert len(residuals) >= 2
    j1 = pending_erase_for(client, residuals[0])
    led1 = client.post("/api/回填/擦除", json={"ledger_id": j1}).json()
    j2 = pending_erase_for(client, residuals[1])
    led2 = client.post("/api/回填/擦除", json={"ledger_id": j2}).json()
    pick = led1["inflate_no"]
    other = led2["inflate_no"]
    assert pick != other
    _, backfilled = free_spares(client)
    assert {pick, other} <= set(backfilled)

    out = client.post("/api/补写", json={"lba": 11, "payload": "补11", "target_phys": pick}).json()
    assert out["final_phys"] == pick and out["touched_count"] == 1
    assert block(client, pick)["kind"] == "在用"
    assert block(client, other)["kind"] == "备用"     # 第二回填号不被混占
    assert block(client, failed11)["kind"] == "备用"  # 旧空收口
    # lba10 仍在在途，挂号集合里只剩它一个。
    assert inflight_lbas(client) == [10]
    assert failed10 in [r["phys_no"] for r in client.get("/api/在途").json()]


def test_副卡擦除回填不被主卡补写带走(client):
    """副卡回填旁读可核对，但主卡补写不得改写副卡块。"""
    # 切到副卡造半截并回填。
    media = client.get("/api/介质").json()
    sub = next(m for m in media if m["name"] == "副卡")
    client.post("/api/介质/切换", json={"media_id": sub["id"]})
    r = client.post("/api/读写/半截", json={"lba": 3, "payload": "副半"})
    assert r.status_code == 200
    sub_failed = r.json()["phys_no"]
    resid = [b for b in client.get("/api/盘面").json() if b["kind"] == "残留"][0]
    j = pending_erase_for(client, resid["phys_no"])
    sub_led = client.post("/api/回填/擦除", json={"ledger_id": j}).json()
    sub_spare = sub_led["inflate_no"]

    # 回主卡造半截+回填+补写。
    main = next(m for m in media if m["name"] == "主存卡")
    client.post("/api/介质/切换", json={"media_id": main["id"]})
    set_policy(client, "听新回填")
    main_failed, _ = make_cut(client)
    mresid = [b for b in client.get("/api/盘面").json() if b["kind"] == "残留"][0]
    mj = pending_erase_for(client, mresid["phys_no"])
    main_led = client.post("/api/回填/擦除", json={"ledger_id": mj}).json()
    out = client.post("/api/补写", json={"lba": 11, "payload": "补11",
                                         "target_phys": main_led["inflate_no"]}).json()
    assert out["final_phys"] == main_led["inflate_no"]

    # 副卡旁读：半截仍在、回填块仍备用，未被主卡补写带走。
    client.post("/api/介质/切换", json={"media_id": sub["id"]})
    assert block(client, sub_failed)["kind"] == "落空"
    assert block(client, sub_spare)["kind"] == "备用"
    sub_snap = client.get("/api/回填/快照").json()
    assert sub_spare in sub_snap["backfilled_free"]
    assert 3 in inflight_lbas(client)


def test_逻辑号2直写不受影响(client):
    """直写旁路：不经过在途/回填/补写，映射保持对齐。"""
    before = next(m for m in client.get("/api/映射").json() if m["lba"] == 2)
    r = client.post("/api/读写/写入", json={"lba": 2, "payload": "直写2"})
    assert r.status_code == 200
    after = next(m for m in client.get("/api/映射").json() if m["lba"] == 2)
    assert after["align"] == "对齐"
    assert after["phys_no"] == before["phys_no"]
    assert block(client, after["phys_no"])["payload"] == "直写2"
    assert inflight_lbas(client) == []
    # 对一个对齐逻辑号调补写应当被拒。
    r = client.post("/api/补写", json={"lba": 2, "payload": "x"})
    assert r.status_code == 409


def test_缺擦除或补写钮对拍先红(client):
    """缺擦除回填或补写动作时，对拍总核无最新补写账，all_green=None（先红/不出具绿账）。"""
    make_cut(client)
    red = client.get("/api/补写/对拍").json()
    assert red["latest_audit"] is None and red["all_green"] is None
    # 只回填不补写，仍然没有补写核验账。
    resid = [b for b in client.get("/api/盘面").json() if b["kind"] == "残留"][0]
    j = pending_erase_for(client, resid["phys_no"])
    client.post("/api/回填/擦除", json={"ledger_id": j})
    red = client.get("/api/补写/对拍").json()
    assert red["latest_audit"] is None and red["all_green"] is None


def test_禁止改取备顺序冒充回填(client):
    """页序不得插入改取备顺序：对非残留块走回填必须被拒，台账不增、空闲不变。"""
    make_cut(client)
    free0, _ = free_spares(client)
    inuse = next(b for b in client.get("/api/盘面").json() if b["kind"] == "在用")
    # 没有该物理块的待擦行，构造一个非法回填请求。
    r = client.post("/api/回填/擦除", json={"ledger_id": 999999})
    assert r.status_code in (404, 409)
    # 手工塞一条指向在用块的待擦行，再回填也必须因“非残留”被拒。
    import sqlite3
    from app.config import DB_PATH
    conn = sqlite3.connect(DB_PATH)
    cur_media = conn.execute("SELECT id FROM media WHERE active='是'").fetchone()[0]
    conn.execute(
        "INSERT INTO erase_jobs(media_id, phys_no, state, at) VALUES (?,?, '待擦', 't')",
        (cur_media, inuse["phys_no"]),
    )
    conn.commit()
    bad_job = conn.execute("SELECT last_insert_rowid()").fetchone()[0]
    conn.close()
    r = client.post("/api/回填/擦除", json={"ledger_id": bad_job})
    assert r.status_code == 409
    assert free_spares(client)[0] == free0
    assert block(client, inuse["phys_no"])["kind"] == "在用"
    assert client.get("/api/回填/台账").json() == []


def test_进程重开后旧空与终号仍可读(client):
    """持久化：重开进程（重新 seed/连接同一库）后旧空11与终号四格仍可读。"""
    set_policy(client, "听原落空")
    failed, _ = make_cut(client)
    resid = [b for b in client.get("/api/盘面").json() if b["kind"] == "残留"][0]
    j = pending_erase_for(client, resid["phys_no"])
    led = client.post("/api/回填/擦除", json={"ledger_id": j}).json()
    out = client.post("/api/补写", json={"lba": 11, "payload": "补11"}).json()

    import app.config as cfg
    db_path = str(cfg.DB_PATH)
    # 新进程视角：全新连接直接读库。
    import sqlite3
    conn = sqlite3.connect(db_path)
    conn.row_factory = sqlite3.Row
    audit = conn.execute("SELECT * FROM rewrite_audit ORDER BY id DESC LIMIT 1").fetchone()
    assert audit["old_failed_phys"] == failed
    assert audit["final_phys"] == failed
    assert audit["free_before_backfill"] == led["free_before"]
    assert audit["free_after_backfill"] == led["free_after"]
    ledger = conn.execute("SELECT * FROM backfill_ledger ORDER BY id DESC LIMIT 1").fetchone()
    assert ledger["free_after"] - ledger["free_before"] == 1
    conn.close()


def test_补写成功后在途挂号集合大小收口(client):
    """纸面最后一格：补写后抄终号，且该在途行挂号集合大小只能为1→收口后为0。"""
    set_policy(client, "听原落空")
    failed, _ = make_cut(client)
    # 补写前该 lba 在在途里恰好一行。
    assert [r["lba"] for r in client.get("/api/在途").json()] == [11]
    out = client.post("/api/补写", json={"lba": 11, "payload": "补11"}).json()
    assert out["final_phys"] == failed
    assert inflight_lbas(client) == []
    red = client.get("/api/补写/对拍").json()
    assert red["all_green"] is True
    for c in red["checks"]:
        assert c["ok"], c["name"]
