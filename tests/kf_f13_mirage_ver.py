"""kilnfire-13 失败测乙 · 旧版被映成「现行可入仓」假绿盯防。

事故表象：出窑检选页只认 inspect_lots.aligned_seal 布尔（=1 即绿色「是」），
完全不比对该批次钉的封存版本与窑次现行封存版本。细项升版后，读旧版 V1 的
批次在页面上仍是绿色「已对齐 / 可入仓」—— 假绿。

本文件钉死读模型与页面契约：
  - GET /api/inspect 每行必须给出 seal_version_no / current_version_no /
    version_aligned / enterable；aligned_seal=1 不再等于可入仓；
  - GET /api/curves/{id} 必须给出现行 seal（is_current）与 seal_versions 序列；
  - 出窑检选页源码必须按 version_aligned/enterable 渲染红绿，禁止只把版本字
    样改个字就继续把旧版显示成可入仓（禁止单点抹齐）。
"""
from __future__ import annotations

import kf_f13_support as kf


def _stale_and_current_lots(client, h, run_prefix: str):
    """构造同一窑次下：旧版批次 L_old（钉 V1）+ 升版 V2 + 现行批次 L_new（钉 V2）。"""
    fid, seal_v1 = kf.create_sealed_firing(client, h, f"{run_prefix}-FID")
    v1_id = seal_v1["id"]
    lot_old = kf.create_inspect_lot(
        client, h, fid, qty=10, seal_version_id=v1_id,
        note="升版前检选页登记，页面仍持 V1 版本号",
    )
    _, up = kf.upgrade_seal(client, h, fid, change_note="假绿场景升版 V2")
    assert up.status_code == 200, up.text
    v2 = up.json()
    lot_new = kf.create_inspect_lot(
        client, h, fid, qty=6, seal_version_id=v2["id"],
        note="刷新后按现行 V2 登记",
    )
    return fid, seal_v1, v2, lot_old, lot_new


def test_inspect_list_does_not_fake_green_for_stale_version(client):
    """旧版批次 aligned_seal 仍为 1，但 version_aligned/enterable 必须为假。"""
    h = kf.auth_headers(client, "chief")
    fid, v1, v2, lot_old, lot_new = _stale_and_current_lots(client, h, "KF13-B-MIRAGE")

    res = client.get("/api/inspect", headers=h)
    assert res.status_code == 200, res.text
    items = {it["id"]: it for it in res.json()["items"]}

    old = items[lot_old["id"]]
    new = items[lot_new["id"]]

    # 版本身份字段必须齐
    assert old.get("seal_version_id") == v1["id"]
    assert old.get("seal_version_no") == 1
    assert old.get("current_seal_id") == v2["id"]
    assert old.get("current_version_no") == 2
    assert new.get("seal_version_id") == v2["id"]
    assert new.get("seal_version_no") == 2
    assert new.get("current_version_no") == 2

    # 关键：旧批的历史对齐戳仍是 1（事实），但现行对齐/可入仓必须为假 —— 破假绿
    assert old["aligned_seal"] == 1, "旧批确实曾对齐 V1，历史布尔保留"
    assert int(old.get("version_aligned", -1)) == 0, f"旧版不得判为现行对齐: {old}"
    assert int(old.get("enterable", -1)) == 0, f"旧版不得映成可入仓假绿: {old}"

    # 现行新版批次才允许绿/可入仓
    assert int(new.get("version_aligned", -1)) == 1, f"新版应判对齐: {new}"
    assert int(new.get("enterable", -1)) == 1, f"新版应可入仓: {new}"


def test_curve_detail_reports_current_version_and_history(client):
    """测温曲线详情：seal 指向现行 V2，seal_versions 含 V1/V2 且仅 V2 current。"""
    h = kf.auth_headers(client, "chief")
    fid, v1, v2, _, _ = _stale_and_current_lots(client, h, "KF13-B-CURVE")

    res = client.get(f"/api/curves/{fid}", headers=h)
    assert res.status_code == 200, res.text
    body = res.json()

    current = body.get("seal")
    versions = body.get("seal_versions")
    assert isinstance(versions, list) and len(versions) == 2, f"必须返回版本序列: {body}"
    by_no = {v["version_no"]: v for v in versions}
    assert set(by_no) == {1, 2}
    assert by_no[1]["id"] == v1["id"] and by_no[1]["is_current"] == 0
    assert by_no[2]["id"] == v2["id"] and by_no[2]["is_current"] == 1
    assert current is not None and current["id"] == v2["id"], "GET seal 必须是现行版本"


def test_inspect_page_renders_version_truth_not_aligned_boolean_only(client):
    """出窑检选页源码契约：红绿由版本对齐事实驱动，旧版显式标串版禁入仓。"""
    src = kf.read_repo_file("frontend/js/views/inspect_desk.js")

    # 必须消费版本真相字段（而不是只看 aligned_seal）
    assert "version_aligned" in src or "enterable" in src, (
        "检选页必须使用 version_aligned/enterable 判定可入仓，禁止只渲染 aligned_seal"
    )
    assert "current_version_no" in src or "seal_version_no" in src, (
        "检选页必须展示批次钉住的版本号与现行版本号"
    )
    assert "串版" in src, "检选页必须对串版旧版给出「串版」明示，不得假绿"
    assert "seal_version_id" in src, "检选提交必须把页面读到的封存版本号带给服务端"

    # 禁止把绿色 class 仅绑定在 aligned_seal 上的旧写法残留
    bad_pattern = ":class=\"it.aligned_seal ? 'tag-ok' : 'tag-bad'\""
    assert bad_pattern not in src, "不得继续用 aligned_seal 布尔单一渲染绿色对齐"


def test_audit_page_records_version_block_and_upgrade(client):
    """收工看操作审计页：升版与串版阻断动作必须进审计流（页面只读自动呈现）。"""
    h = kf.auth_headers(client, "chief")
    fid, v1, v2, lot_old, _ = _stale_and_current_lots(client, h, "KF13-B-AUDIT")

    _, pr = kf.put_stock(client, h, lot_old["id"], bay_code=kf.EMPTY_BAY, qty=10)
    assert pr.status_code == 409

    res = client.get("/api/audit?limit=200", headers=h)
    assert res.status_code == 200, res.text
    actions = {e["action"] for e in res.json()["items"]}
    assert "curve.seal.upgrade" in actions, f"升版必须审计，现有动作: {sorted(actions)}"
    assert "warehouse.put.blocked" in actions, f"串版阻断必须审计，现有动作: {sorted(actions)}"

    # 审计页源码无需新端点即可呈现新动作（动作名中文映射是加分项，这里只钉数据面）
    audit_src = kf.read_repo_file("frontend/js/views/audit_log.js")
    assert "/api/audit" in audit_src
