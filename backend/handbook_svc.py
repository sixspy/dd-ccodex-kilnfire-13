"""窑场操作手册条目（只读 API，供检选/司炉查阅）。"""
from __future__ import annotations

from fastapi import APIRouter, Depends, HTTPException

from backend import auth

router = APIRouter(prefix="/api/handbook", tags=["handbook"])

CHAPTERS = [
    {
        "id": "H1",
        "title": "装窑前检查",
        "bullets": [
            "确认窑车层板无釉滴残留",
            "核对釉料批号与匣钵编号",
            "测温仪空桩自检通过后方可合闸",
            "湿度空桩读数落入安全区间",
        ],
    },
    {
        "id": "H2",
        "title": "烧成中监窑",
        "bullets": [
            "按分钟轴写入测温点，禁止事后一次性补录冒充实时",
            "峰温逼近目标时缩短巡检间隔",
            "异常跳温立即停烧并记审计",
            "还原气氛段禁止私自延长保温",
        ],
    },
    {
        "id": "H3",
        "title": "曲线封存",
        "bullets": [
            "至少三笔测温点且时间轴单调",
            "封存后正式点禁改",
            "纠错走影子改点，不得与正式封存混写",
            "细项复核可封存升版：V1 留痕置为已取代，V2 成为现行",
            "升版与入仓共抢锁册键「版本入仓互斥」，持锁失败只记争用痕",
        ],
    },
    {
        "id": "H4",
        "title": "出窑检选",
        "bullets": [
            "必须对齐窑次现行封存版本并钉住版本外键",
            "等级仅允许优等/合格/次品/废品",
            "页面读到旧版号即串版：列表标红「禁入仓」，不得靠改版本字样假绿",
            "未对齐封存或串版的批次禁入货位",
            "废品须注明主要缺陷码",
        ],
    },
    {
        "id": "H5",
        "title": "货位与追溯",
        "bullets": [
            "入仓数量不得超过货位剩余容量",
            "版本对齐与正式入仓同事务：串版/新版外键缺失则正式货位零落笔",
            "正式入仓行必须钉现行新版 curve_seals 外键，货位码与检选批次双向可追",
            "釉料关闭后禁止新开窑次引用",
            "审计页保留封存、升版、检选、入仓与阻断关键动作",
        ],
    },
]


@router.get("")
def list_chapters(_user=Depends(auth.current_user)):
    return {"items": [{"id": c["id"], "title": c["title"]} for c in CHAPTERS]}


@router.get("/{chapter_id}")
def get_chapter(chapter_id: str, _user=Depends(auth.current_user)):
    for c in CHAPTERS:
        if c["id"] == chapter_id:
            return c
    raise HTTPException(status_code=404, detail="章节不存在")
