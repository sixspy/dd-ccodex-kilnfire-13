"""窑场文案与状态机说明（供页面/报表引用）。"""
from __future__ import annotations

STATE_LABELS = {
    "draft": "草稿",
    "ready": "待烧",
    "firing": "烧成中",
    "sealed": "曲线已封",
    "finished": "已出窑",
    "void": "作废",
}

KILN_STATUS_LABELS = {
    "idle": "空闲",
    "firing": "在烧",
    "cooling": "冷却",
    "maintenance": "检修",
}

HELP = {
    "seal": "曲线封存后正式测温点不可改；封存按版本号留存，细项复核可在「版本入仓互斥」锁内升版（V1→V2…），旧版置为已取代但留痕。",
    "inspect": "正式检选必须对齐窑次现行封存版本并钉住 seal_version_id；读到旧版的批次会被标「串版·禁入仓」，不得只改页面版本字。",
    "stubs": "外置测温仪空桩与窑内湿度空桩未接通时，禁止起烧，也禁止用历史缓存顶替实时读数。",
    "warehouse": "货位入仓在同一事务内比对检选钉版与现行封存版本：串版或新版外键缺失则整笔拒绝、正式货位零落笔；合规入仓行钉现行新版外键，并持「版本入仓互斥」锁。",
}


def label_state(state: str) -> str:
    return STATE_LABELS.get(state, state)


def label_kiln_status(status: str) -> str:
    return KILN_STATUS_LABELS.get(status, status)


def help_text(key: str) -> str:
    return HELP.get(key, "")


PAGE_BLURBS = {
    "firing": "开立窑次、起烧与结束。起烧前空桩必须接通；看板显示现行封存版本号。",
    "curve": "测温点采集、封存与细项升版；封存后正式点只读，版本序列可溯。",
    "inspect": "出窑检选。正式批次钉住读到的封存版本，旧版串版标红禁入仓。",
    "glaze": "釉料批号与关闭。关闭后勿再引用。",
    "cart": "窑车主档与装窑占用。",
    "loading": "匣钵层位明细，供装窑密度核对。",
    "warehouse": "检选入仓与货位容量；版本对齐与正式入仓同事务，串版零落笔。",
    "stubs": "测温仪/湿度空桩桥接状态。",
    "handbook": "窑场操作章节速查。",
    "audit": "关键写操作审计只读。",
}


def page_blurb(page_id: str) -> str:
    return PAGE_BLURBS.get(page_id, "")
