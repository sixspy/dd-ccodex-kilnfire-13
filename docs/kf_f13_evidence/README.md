# kilnfire-13 证据索引

题号 `kilnfire-13` ｜ 能力主链「检选串版封存禁入仓」｜ 选定写法：**甲（同事务版本对齐，串版正式货位零落笔）**。

| 文件 | 内容 |
| --- | --- |
| `pytest_red.log` | 改库码前运行三文件的红相：13 failed / 1 passed；含升版端点 404、缺列、无锁双成 `[200,200]`、双入仓 `ok:true`、页面缺版本契约 |
| `pytest_green.log` | 联改后三文件绿相：`14 passed` |
| `repro_before.log` | 事故夹具「检选读旧封存版仍正式入仓」修复前：`INCIDENT_REPRODUCED`，正式入仓行 1 笔、W-A1 40→52、无版本外键 |
| `repro_after.log` | 同一夹具修复后：`BLOCKED_ZERO_WRITE`，409 点名 `V1#2 → 现行 V2#3`，warehouse_puts 0 行、used 不变、`warehouse.put.blocked` 留痕 |
| `race_dual_after.log` | `scripts/kf_f13_race_dual.py` 对真实 uvicorn + 临时库卷的双会话并发：13 项 PASS，`KF13_DUAL_VERDICT=OK`；并发抢锁一胜一败、争用痕 won/lost 各一、正式册仅一笔、容量只加一次 |
| `race_dual_server.log` | 双会话脚本所启 uvicorn 子进程的服务日志 |
| `kilnfire.db.prekf13.bak` | 现网库卷 `data/kilnfire.db` 迁移前原件备份（旧单版本 `curve_seals` schema，种子封存行 id=1） |

## 复跑命令

```bash
# 三红测（指定文件名，工单口径）
/workspace/.venv/bin/python -m pytest \
  tests/kf_f13_ver_mismatch.py tests/kf_f13_mirage_ver.py tests/kf_f13_race_ver.py -v

# 全量（pytest.ini 已把三个 kf_f13 文件纳入 python_files）
/workspace/.venv/bin/python -m pytest

# 事故夹具前后对比
/workspace/.venv/bin/python scripts/kf_f13_repro_incident.py

# 双会话并发脚本（自起 uvicorn + 临时库卷）
/workspace/.venv/bin/python scripts/kf_f13_race_dual.py
```

现网库卷迁移为幂等增量迁移（`backend/db.py::_migrate_kf_f13`）：
旧 `curve_seals` 重建为版本表并把旧封存迁为 V1 现行，`inspect_lots` /
`warehouse_puts` 增 `seal_version_id` 外键列；容器以 root 启动时会自动执行同一迁移。
