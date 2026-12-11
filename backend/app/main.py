# -*- coding: utf-8 -*-
from __future__ import annotations

import os
from pathlib import Path
from typing import Any

from fastapi import FastAPI, HTTPException
from fastapi.middleware.cors import CORSMiddleware
from pydantic import BaseModel, Field

from .catalog import CASES, DRILLS
from .workspace import CASE_INDEX, WaveWorkspace

ROOT = Path(
    os.environ.get("弦笼目录")
    or os.environ.get("WAVECAGE_ROOT")
    or str(Path(__file__).resolve().parents[2])
)
SOLVE_MS_LIMIT = float(os.environ.get("求解耗时上限毫秒") or 15000)
ASAN_MS_LIMIT = float(os.environ.get("安检耗时上限毫秒") or 30000)

app = FastAPI(title="弦笼")
app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_methods=["*"],
    allow_headers=["*"],
)

ws = WaveWorkspace(ROOT)


class CaseBody(BaseModel):
    编号: str = Field(min_length=1)


class DrillBody(BaseModel):
    编号: str = Field(min_length=1)


class EvidenceBody(BaseModel):
    编号: str = Field(min_length=1)
    标签: str = "自动"


def _gates(
    solve: dict[str, Any] | None, asan: dict[str, Any] | None, case_id: str | None = None
) -> dict[str, Any]:
    """只依据本工况自己的求解/安检结果裁决，绝不回退到其它工况。"""
    s = solve or {}
    a = asan or {}
    # 只按本工况自己的结果判断进程是否异常；旁侧越界演练的合法中止不得污染此处。
    proc_fault = bool(s.get("进程异常")) or bool(a.get("进程异常"))
    solve_ms = float(s.get("耗时毫秒") or 0)
    asan_ms = float(a.get("耗时毫秒") or 0)
    asan_clean = a.get("安检净") if asan is not None else None
    expect_bc = CASE_INDEX.get(case_id, {}).get("边界") if case_id else None
    case_ok = (not s) or (s.get("工况编号") == case_id) if case_id else True
    bc_ok = (not s) or (expect_bc is None) or (s.get("边界") == expect_bc)
    asan_case_ok = (asan is None) or (case_id is None) or (a.get("工况编号") == case_id)
    return {
        "工况一致": {
            "通过": bool(s) and case_ok and asan_case_ok,
            "实际": {"求解": s.get("工况编号"), "安检": a.get("工况编号")},
            "期望": case_id,
            "说明": "闸列只认当前工况自己的结果",
        },
        "边界一致": {
            "通过": bool(s) and bc_ok,
            "实际": s.get("边界"),
            "期望": expect_bc,
            "说明": "求解与安检须按当前工况的边界口径",
        },
        "进程异常": {
            "通过": not proc_fault,
            "实际": 1 if proc_fault else 0,
            "上限": 0,
            "说明": "求解/安检不得异常退出",
        },
        "稳定比": {
            "通过": bool(s.get("稳定比通过")),
            "实际": s.get("稳定比"),
            "说明": "稳定比须落在门内",
        },
        "能量漂移": {
            "通过": bool(s.get("能量通过")),
            "实际": s.get("能量漂移"),
            "说明": "能量漂移须落在门内",
        },
        "对照误差": {
            "通过": bool(s.get("对照通过")),
            "实际": s.get("最大对照误差"),
            "说明": "与参考解最大误差须落在门内",
        },
        "右端谐调": {
            "通过": bool(s.get("右端谐调")),
            "实际": s.get("右端鬼点"),
            "说明": "固定端鬼点归零，松弛端鬼点与末内点镜像",
        },
        "求解耗时": {
            "通过": bool(s) and solve_ms <= SOLVE_MS_LIMIT,
            "实际毫秒": round(solve_ms, 2),
            "上限毫秒": SOLVE_MS_LIMIT,
            "说明": "单次求解耗时",
        },
        "内存安检": {
            "通过": bool(asan_clean) if asan_clean is not None else False,
            "实际": "净" if asan_clean else ("未跑" if asan_clean is None else "红"),
            "说明": "净化编译下不得非法访问",
        },
        "安检耗时": {
            "通过": bool(a) and asan_ms <= ASAN_MS_LIMIT,
            "实际毫秒": round(asan_ms, 2) if a else None,
            "上限毫秒": ASAN_MS_LIMIT,
            "说明": "单次安检耗时",
        },
    }


def _batch() -> dict[str, int]:
    return {
        "求解次数": ws.stats.solve_count,
        "安检次数": ws.stats.asan_count,
        "演练次数": ws.stats.drill_count,
    }


def _case_or_400(case_id: str) -> dict[str, Any]:
    if case_id not in CASE_INDEX:
        raise HTTPException(400, "未知工况")
    return CASE_INDEX[case_id]


@app.on_event("startup")
def _startup() -> None:
    ws.ensure_builds()


@app.get("/api/health")
def health():
    return {"状态": "正常", "服务": "弦笼"}


@app.get("/api/status")
def status():
    tools = ws.tool_status()
    cur = CASE_INDEX.get(ws.current_case, {})
    return {
        "求解次数": ws.stats.solve_count,
        "安检次数": ws.stats.asan_count,
        "演练次数": ws.stats.drill_count,
        "进程异常": ws.stats.process_faults,
        "工况数": len(CASES),
        "当前工况": {
            "编号": ws.current_case,
            "标题": cur.get("标题", ""),
            "边界": cur.get("边界", ""),
        },
        "编译器就绪": tools["编译器"],
        "构建器就绪": tools["构建器"],
        "普通二进制就绪": tools["普通二进制"],
        "净化二进制就绪": tools["净化二进制"],
        "说明": "弦笼实验台运行中。左侧弦册选工况，中间弦床看轮廓，右侧闸列看裁决，底栏跑演练与摘要。",
    }


@app.get("/api/catalog")
def catalog():
    return {"工况": CASES, "演练": DRILLS, "当前工况": ws.current_case}


@app.post("/api/select")
def select(body: CaseBody):
    _case_or_400(body.编号)
    ws.select(body.编号)
    snap = ws.snapshot(body.编号)
    return {
        **snap,
        "门闩": _gates(snap["最近求解"], snap["最近安检"], body.编号),
        "班次": _batch(),
    }


@app.post("/api/solve")
def solve(body: CaseBody):
    _case_or_400(body.编号)
    r = ws.solve(body.编号, SOLVE_MS_LIMIT)
    snap = ws.snapshot(body.编号)
    return {
        **snap,
        "结果": r,
        "门闩": _gates(r, ws.asan_for(body.编号), body.编号),
        "班次": _batch(),
    }


@app.post("/api/asan")
def asan(body: CaseBody):
    _case_or_400(body.编号)
    ws.asan_run(body.编号, ASAN_MS_LIMIT)
    snap = ws.snapshot(body.编号)
    return {
        **snap,
        "结果": snap["最近安检"],
        "门闩": _gates(snap["最近求解"], snap["最近安检"], body.编号),
        "班次": _batch(),
    }


@app.post("/api/drill")
def drill(body: DrillBody):
    d = next((x for x in DRILLS if x["编号"] == body.编号), None)
    if not d:
        raise HTTPException(400, "未知演练")
    case_id = d["工况"]
    if case_id not in CASE_INDEX:
        raise HTTPException(400, "演练工况未知")
    # 演练在旁路执行：只核该演练自己的工况与边界，不写回当前工况的弦况缓存，
    # 避免“烫手稳定比”或“细网格弦”等旁侧演练改写当前固定端摘要。
    solve_r = ws.solve(case_id, SOLVE_MS_LIMIT, commit=False)
    asan_r = None
    if d.get("要安检"):
        asan_r = ws.asan_run(case_id, ASAN_MS_LIMIT, commit=False)

    checks: list[dict[str, Any]] = []
    checks.append({"项": "工况一致", "通过": solve_r.get("工况编号") == case_id,
                   "实际": solve_r.get("工况编号"), "期望": case_id})
    expect_bc = CASE_INDEX[case_id]["边界"]
    checks.append({"项": "边界一致", "通过": solve_r.get("边界") == expect_bc,
                   "实际": solve_r.get("边界"), "期望": expect_bc})
    if "期望总通过" in d:
        checks.append({"项": "总通过", "通过": bool(solve_r.get("总通过")) == bool(d["期望总通过"]),
                       "实际": bool(solve_r.get("总通过")), "期望": bool(d["期望总通过"])})
    if d.get("期望稳定比红"):
        checks.append({"项": "稳定比红", "通过": not bool(solve_r.get("稳定比通过")),
                       "实际": not bool(solve_r.get("稳定比通过"))})
    if d.get("期望稳定比通过") is not None:
        checks.append({"项": "稳定比通过", "通过": bool(solve_r.get("稳定比通过")) == bool(d["期望稳定比通过"]),
                       "实际": bool(solve_r.get("稳定比通过")), "期望": bool(d["期望稳定比通过"])})
    if d.get("期望对照通过") is not None:
        checks.append({"项": "对照通过", "通过": bool(solve_r.get("对照通过")) == bool(d["期望对照通过"]),
                       "实际": bool(solve_r.get("对照通过")), "期望": bool(d["期望对照通过"])})
    if d.get("期望能量通过") is not None:
        checks.append({"项": "能量通过", "通过": bool(solve_r.get("能量通过")) == bool(d["期望能量通过"]),
                       "实际": bool(solve_r.get("能量通过")), "期望": bool(d["期望能量通过"])})
    if "期望安检净" in d and asan_r is not None:
        checks.append({"项": "安检净", "通过": bool(asan_r.get("安检净")) == bool(d["期望安检净"]),
                       "实际": bool(asan_r.get("安检净")), "期望": bool(d["期望安检净"])})
    if asan_r is not None:
        checks.append({"项": "安检工况一致", "通过": asan_r.get("工况编号") == case_id,
                       "实际": asan_r.get("工况编号"), "期望": case_id})
    passed = all(ok for c in checks for ok in [c["通过"]]) if checks else bool(solve_r.get("总通过"))

    record = {
        "演练": d,
        "演练通过": passed,
        "核对": checks,
        "求解": solve_r,
        "安检": asan_r,
    }
    ws.record_drill(record)

    # 当前工况的快照保持独立，演练结果只在本演练面板内呈现。
    snap = ws.snapshot()
    return {
        **record,
        "门闩": _gates(solve_r, asan_r, case_id),
        "当前工况": snap["当前工况"],
        "班次": _batch(),
    }


@app.get("/api/last")
def last(case: str | None = None):
    snap = ws.snapshot(case)
    return {
        **snap,
        "门闩": _gates(snap["最近求解"], snap["最近安检"], snap["当前工况"]["编号"]),
    }


def _export_one(case_id: str, label: str, write: bool) -> dict[str, Any]:
    _case_or_400(case_id)
    ex = ws.export_case(case_id, label=label, write=write)
    return ex


@app.get("/api/export")
def export(case: str | None = None, label: str = "", write: int = 0):
    return _export_one(case or ws.current_case, label, bool(write))


@app.post("/api/evidence")
def evidence(body: EvidenceBody):
    _case_or_400(body.编号)
    label = "" if body.标签 in ("", "自动") else body.标签
    ex = ws.export_case(body.编号, label=label, write=True)
    # 当前选中与实际写出工况须同轮一致，便于回读核对。
    return {
        "文本": ex["文本"],
        "行": ex["行"],
        "凭证": ex["凭证"],
        "时刻": ex["时刻"],
        "文件": ex.get("文件"),
        "工况编号": ex["工况编号"],
        "工况标题": ex["工况标题"],
        "边界": ex["边界"],
        "隔离核验": ex["隔离核验"],
        "当前工况": ws.snapshot()["当前工况"],
    }


@app.get("/api/evidence")
def evidence_list():
    return {"凭证": ws.evidence_list()}
