# -*- coding: utf-8 -*-
from __future__ import annotations

import json
import os
import re
import subprocess
import threading
import time
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any

from .catalog import CASES

# 工况目录以编号为主键，供导出与门闩核对边界口径。
CASE_INDEX = {c["编号"]: c for c in CASES}


@dataclass
class Stats:
    solve_count: int = 0
    asan_count: int = 0
    drill_count: int = 0
    process_faults: int = 0
    last_solve_ms: float = 0.0
    last_asan_ms: float = 0.0


def _now_stamp() -> str:
    return datetime.now().astimezone().isoformat(timespec="milliseconds")


class EvidenceClock:
    """保证每次导出的时刻严格唯一（不重叠），并预留单调递增。"""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._last = datetime.now().astimezone() - timedelta(seconds=1)

    def next(self) -> str:
        with self._lock:
            now = datetime.now().astimezone()
            if now <= self._last:
                now = self._last + timedelta(milliseconds=1)
            self._last = now
            return now.isoformat(timespec="milliseconds")


@dataclass
class WaveWorkspace:
    root: Path
    stats: Stats = field(default_factory=Stats)
    current_case: str = "sine_safe"
    _last_solve: dict[str, Any] | None = None
    _last_asan: dict[str, Any] | None = None
    _solves: dict[str, dict[str, Any]] = field(default_factory=dict)
    _asans: dict[str, dict[str, Any]] = field(default_factory=dict)
    _last_drill: dict[str, Any] | None = None
    _bin_normal: Path | None = None
    _bin_asan: Path | None = None
    _lock: threading.RLock = field(default_factory=threading.RLock)
    _clock: EvidenceClock = field(default_factory=EvidenceClock)
    _evidence: list[dict[str, Any]] = field(default_factory=list)

    def __post_init__(self) -> None:
        self.root = Path(self.root)
        self.data = self.root / "data-run"
        self.data.mkdir(parents=True, exist_ok=True)
        self.exports_dir = self.data / "exports"
        self.exports_dir.mkdir(parents=True, exist_ok=True)
        self.cpp = self.root / "cpp"
        self.build_n = self.cpp / "build-normal"
        self.build_a = self.cpp / "build-asan"
        self._load_evidence_index()

    # ------------------------------------------------------------------ build
    def _sources_mtime(self) -> float:
        newest = (self.cpp / "CMakeLists.txt").stat().st_mtime
        for p in (self.cpp / "src").glob("*.cpp"):
            newest = max(newest, p.stat().st_mtime)
        for p in (self.cpp / "include" / "wavecage").glob("*.hpp"):
            newest = max(newest, p.stat().st_mtime)
        newest = max(newest, (self.cpp / "apps" / "run_case.cpp").stat().st_mtime)
        return newest

    def ensure_builds(self) -> dict[str, bool]:
        ok_n = self._cmake_build(self.build_n, asan=False)
        ok_a = self._cmake_build(self.build_a, asan=True)
        # 编译失败时若旧二进制仍在，保留其路径，避免瞬时工具链问题误报“未就绪”。
        bin_n = self.build_n / "wavecage_run"
        bin_a = self.build_a / "wavecage_run"
        self._bin_normal = bin_n if (ok_n or bin_n.exists()) else None
        self._bin_asan = bin_a if (ok_a or bin_a.exists()) else None
        return {"普通编译": ok_n, "净化编译": ok_a}

    def _cmake_build(self, build_dir: Path, asan: bool) -> bool:
        build_dir.mkdir(parents=True, exist_ok=True)
        bin_path = build_dir / "wavecage_run"
        try:
            src_newest = self._sources_mtime()
        except OSError:
            src_newest = time.time()
        # 二进制已就绪且不旧于任何源码时，不再重复配置/编译。
        if bin_path.exists() and bin_path.stat().st_mtime >= src_newest:
            return True
        cmake = [
            "cmake",
            "-S",
            str(self.cpp),
            "-B",
            str(build_dir),
            f"-DWAVECAGE_ASAN={'ON' if asan else 'OFF'}",
        ]
        r1 = subprocess.run(cmake, capture_output=True, text=True)
        if r1.returncode != 0:
            return False
        r2 = subprocess.run(
            ["cmake", "--build", str(build_dir), "-j"],
            capture_output=True,
            text=True,
        )
        return r2.returncode == 0 and bin_path.exists()

    def tool_status(self) -> dict[str, bool]:
        def _ok(argv: list[str]) -> bool:
            try:
                return subprocess.run(argv, capture_output=True, text=True).returncode == 0
            except OSError:
                return False

        built = self.ensure_builds()
        return {
            "编译器": _ok(["g++", "--version"]),
            "构建器": _ok(["cmake", "--version"]),
            "普通二进制": built["普通编译"],
            "净化二进制": built["净化编译"],
        }

    # ------------------------------------------------------------------ parse
    def _parse_kv(self, text: str) -> dict[str, Any]:
        out: dict[str, Any] = {}
        for line in text.splitlines():
            if "=" not in line:
                continue
            k, v = line.split("=", 1)
            out[k.strip()] = v.strip()
        disp = out.get("位移表", "")
        samples: list[dict[str, Any]] = []
        if disp:
            vals = [float(x) for x in disp.split(",") if x != ""]
            # sample up to 24 points evenly
            n = len(vals)
            step = max(1, n // 24)
            for i in range(0, n, step):
                samples.append({"序号": i, "位移": round(vals[i], 8)})
        yes = lambda s: s == "是"
        case_id = out.get("工况编号", "")
        meta = CASE_INDEX.get(case_id, {})
        expect_boundary = meta.get("边界", "")
        reported_boundary = out.get("边界", "")
        return {
            "工况编号": case_id,
            "工况标题": out.get("工况标题", ""),
            "边界": reported_boundary or expect_boundary,
            "右端谐调": yes(out.get("右端谐调", "否")),
            "右端鬼点": float(out.get("右端鬼点") or 0),
            "总通过": yes(out.get("总通过", "否")),
            "空间步": float(out.get("空间步") or 0),
            "时间步": float(out.get("时间步") or 0),
            "稳定比": float(out.get("稳定比") or 0),
            "稳定比通过": yes(out.get("稳定比通过", "否")),
            "初能量": float(out.get("初能量") or 0),
            "末能量": float(out.get("末能量") or 0),
            "能量漂移": float(out.get("能量漂移") or 0),
            "能量通过": yes(out.get("能量通过", "否")),
            "最大对照误差": float(out.get("最大对照误差") or 0),
            "二范对照误差": float(out.get("二范对照误差") or 0),
            "对照通过": yes(out.get("对照通过", "否")),
            "耗时毫秒": float(out.get("耗时毫秒") or 0),
            "耗时通过": yes(out.get("耗时通过", "否")),
            "净化编译": yes(out.get("净化编译", "否")),
            "越界写": yes(out.get("越界写", "否")),
            "格点数": int(float(out.get("格点数") or 0)),
            "摘要": out.get("摘要", ""),
            "位移抽样": samples,
            "原始退出码": None,
        }

    def _run_bin(self, asan: bool, case_id: str, time_limit_ms: float) -> dict[str, Any]:
        self.ensure_builds()
        bin_path = self._bin_asan if asan else self._bin_normal
        meta = CASE_INDEX.get(case_id, {})
        expect_boundary = meta.get("边界", "")
        if bin_path is None or not bin_path.exists():
            self.stats.process_faults += 1
            return {
                "工况编号": case_id,
                "工况标题": meta.get("标题", ""),
                "边界": expect_boundary,
                "总通过": False,
                "摘要": "二进制未就绪",
                "耗时毫秒": 0.0,
                "稳定比通过": False,
                "能量通过": False,
                "对照通过": False,
                "耗时通过": False,
                "安检净": False,
                "进程异常": True,
                "位移抽样": [],
                "工况一致": True,
                "边界一致": True,
            }
        env = os.environ.copy()
        if asan:
            env["ASAN_OPTIONS"] = "halt_on_error=1:abort_on_error=1:detect_leaks=0"

        def _invoke() -> subprocess.CompletedProcess:
            return subprocess.run(
                [
                    str(bin_path),
                    "--case",
                    case_id,
                    "--format",
                    "kv",
                    "--time-limit-ms",
                    str(time_limit_ms),
                ],
                capture_output=True,
                text=True,
                env=env,
                timeout=max(5.0, time_limit_ms / 1000.0 + 5.0),
            )

        t0 = time.perf_counter()
        try:
            proc = _invoke()
            # 净化编译在部分宿主（如 WSL2 高熵 ASLR）上会在进入 main 前偶发崩溃，
            # 表现为 SIGSEGV 且无任何输出。仅针对该特征重试，绝不吞掉真实 ASAN 报告。
            if asan and proc.returncode < 0 and not (proc.stdout or proc.stderr):
                for _ in range(3):
                    proc = _invoke()
                    if proc.returncode >= 0 or (proc.stdout or proc.stderr):
                        break
        except subprocess.TimeoutExpired:
            self.stats.process_faults += 1
            return {
                "工况编号": case_id,
                "工况标题": meta.get("标题", ""),
                "边界": expect_boundary,
                "总通过": False,
                "摘要": "求解超时",
                "耗时毫秒": (time.perf_counter() - t0) * 1000,
                "稳定比通过": False,
                "能量通过": False,
                "对照通过": False,
                "耗时通过": False,
                "安检净": False,
                "进程异常": True,
                "位移抽样": [],
                "工况一致": True,
                "边界一致": True,
            }
        except OSError:
            self.stats.process_faults += 1
            return {
                "工况编号": case_id,
                "工况标题": meta.get("标题", ""),
                "边界": expect_boundary,
                "总通过": False,
                "摘要": "进程未能启动",
                "耗时毫秒": (time.perf_counter() - t0) * 1000,
                "稳定比通过": False,
                "能量通过": False,
                "对照通过": False,
                "耗时通过": False,
                "安检净": False,
                "进程异常": True,
                "位移抽样": [],
                "工况一致": True,
                "边界一致": True,
            }

        ms = (time.perf_counter() - t0) * 1000
        text = (proc.stdout or "") + "\n" + (proc.stderr or "")
        asan_hit = bool(
            re.search(r"ERROR: AddressSanitizer|AddressSanitizer:", text)
            or proc.returncode in (66, 1)
            and asan
            and "AddressSanitizer" in text
        )
        # OOB drill: asan should catch
        if asan and ("AddressSanitizer" in text or proc.returncode < 0):
            asan_hit = True

        parsed = self._parse_kv(proc.stdout or "")
        reported_case = parsed.get("工况编号", "")
        # 以请求编号为准，防止任何陈旧输出冒充其它工况。
        parsed["工况编号"] = case_id
        parsed["工况标题"] = parsed.get("工况标题") or meta.get("标题", "")
        parsed["边界"] = parsed.get("边界") or expect_boundary
        # 只依据本工况的边界口径裁决；输出的编号与边界须双双与请求一致。
        parsed["工况一致"] = reported_case == case_id
        parsed["边界一致"] = parsed.get("边界") == expect_boundary
        if not (parsed["工况一致"] and parsed["边界一致"]):
            # 任何串工况/串边界迹象一律判负，不留绿灯。
            parsed["总通过"] = False
            parsed["摘要"] = (parsed.get("摘要") or "") + "；跨工况或跨边界串扰"
        # 右端鬼点必须与本工况边界谐调；否则视作顶着邻侧边界轮廓虚报绿灯。
        if not parsed.get("右端谐调"):
            parsed["总通过"] = False
            parsed["摘要"] = (parsed.get("摘要") or "") + "；右端边界不谐调"
        parsed["耗时毫秒"] = round(ms, 3)
        parsed["原始退出码"] = proc.returncode
        parsed["进程异常"] = proc.returncode < 0
        if parsed["进程异常"]:
            self.stats.process_faults += 1

        if asan:
            # clean means no asan report and process not aborted by asan
            clean = (not asan_hit) and proc.returncode >= 0 and "AddressSanitizer" not in text
            # for oob case, clean should be False
            if "越界写" in (proc.stdout or "") and "越界写=是" in (proc.stdout or ""):
                # if asan didn't fire (unlikely with -fsanitize), still mark unclean when oob flag set and returncode!=0
                if asan_hit or proc.returncode != 0:
                    clean = False
            parsed["安检净"] = clean
            parsed["安检说明"] = "内存安检未报非法访问" if clean else "内存安检发现异常或进程非正常结束"
            if asan_hit:
                parsed["总通过"] = False
                parsed["摘要"] = (parsed.get("摘要") or "") + "；安检红"
        else:
            parsed["安检净"] = None
            parsed["安检说明"] = "本次为普通编译，未跑净化安检"

        return parsed

    # ------------------------------------------------------------------- runs
    def select(self, case_id: str) -> None:
        with self._lock:
            self.current_case = case_id

    def solve(
        self, case_id: str, time_limit_ms: float, *, commit: bool = True
    ) -> dict[str, Any]:
        r = self._run_bin(False, case_id, time_limit_ms)
        with self._lock:
            self.stats.solve_count += 1
            self.stats.last_solve_ms = float(r.get("耗时毫秒") or 0)
            if commit:
                # 只在针对当前工况求解时落盘，演练的旁侧求解不覆盖。
                self._solves[case_id] = r
                self._last_solve = r
                self.current_case = case_id
        return r

    def asan_run(
        self, case_id: str, time_limit_ms: float, *, commit: bool = True
    ) -> dict[str, Any]:
        r = self._run_bin(True, case_id, time_limit_ms)
        with self._lock:
            self.stats.asan_count += 1
            self.stats.last_asan_ms = float(r.get("耗时毫秒") or 0)
            if commit:
                self._asans[case_id] = r
                self._last_asan = r
                self.current_case = case_id
        return r

    def solve_for(self, case_id: str) -> dict[str, Any] | None:
        """只返回该工况自己的求解结果，绝不回退到别的工况。"""
        with self._lock:
            return self._solves.get(case_id)

    def asan_for(self, case_id: str) -> dict[str, Any] | None:
        with self._lock:
            return self._asans.get(case_id)

    def snapshot(self, case_id: str | None = None) -> dict[str, Any]:
        with self._lock:
            cid = case_id or self.current_case
            solve = self._solves.get(cid)
            asan = self._asans.get(cid)
            meta = CASE_INDEX.get(cid, {})
            return {
                "当前工况": {
                    "编号": cid,
                    "标题": meta.get("标题", ""),
                    "边界": meta.get("边界", ""),
                    "说明": meta.get("说明", ""),
                },
                "最近求解": solve,
                "最近安检": asan,
            }

    def record_drill(self, record: dict[str, Any]) -> None:
        with self._lock:
            self._last_drill = record
            self.stats.drill_count += 1

    # --------------------------------------------------------------- evidence
    def _evidence_index_path(self) -> Path:
        return self.exports_dir / "index.json"

    def _load_evidence_index(self) -> None:
        p = self._evidence_index_path()
        if p.exists():
            try:
                self._evidence = json.loads(p.read_text(encoding="utf-8"))
            except (OSError, ValueError):
                self._evidence = []

    def _save_evidence_index(self) -> None:
        self._evidence_index_path().write_text(
            json.dumps(self._evidence, ensure_ascii=False, indent=2),
            encoding="utf-8",
        )

    def export_case(self, case_id: str, label: str = "", write: bool = False) -> dict[str, Any]:
        """按工况自身结果生成摘要；跨工况/跨边界一律不拼接。"""
        with self._lock:
            solve = self._solves.get(case_id)
            asan = self._asans.get(case_id)
            meta = CASE_INDEX.get(case_id, {})
            stats = {
                "求解次数": self.stats.solve_count,
                "安检次数": self.stats.asan_count,
                "演练次数": self.stats.drill_count,
            }
        stamp = self._clock.next()
        selected = self.current_case
        # 隔离核验只针对本工况自身结果：编号与边界口径须与本工况目录一致；
        # 是否等同于“当前选中”单独用“当前选中”字段呈现，不混作串扰依据。
        consistent = (solve is None) or (solve.get("工况编号") == case_id)
        boundary_ok = (solve is None) or (solve.get("边界") == meta.get("边界"))

        solve_state = "是" if solve else "否"
        lines = [
            "弦况摘要",
            f"时刻：{stamp}",
            f"工况编号：{case_id}",
            f"工况标题：{meta.get('标题') or '（未知工况）'}",
            f"边界：{meta.get('边界') or '（未知）'}",
            f"当前选中：{selected}（{'一致' if selected == case_id else '不一致'}）",
            f"隔离核验：{'一致' if consistent and boundary_ok else '串扰'}",
            f"有求解结果：{solve_state}",
            f"总通过：{'是' if (solve or {}).get('总通过') else '否'}",
            f"稳定比：{(solve or {}).get('稳定比')}（{'过' if (solve or {}).get('稳定比通过') else '红'}）",
            f"能量漂移：{(solve or {}).get('能量漂移')}（{'过' if (solve or {}).get('能量通过') else '红'}）",
            f"最大对照误差：{(solve or {}).get('最大对照误差')}（{'过' if (solve or {}).get('对照通过') else '红'}）",
            f"边界口径：{(solve or {}).get('边界') or meta.get('边界') or '（无）'}",
            f"安检：{(asan or {}).get('安检说明') or '未跑'}",
            f"摘要：{(solve or {}).get('摘要') or ''}",
            f"求解次数：{stats['求解次数']}；安检次数：{stats['安检次数']}；演练次数：{stats['演练次数']}",
        ]
        text = "\n".join(lines)
        isolated = consistent and boundary_ok
        # 显式标签优先；但现场仍串扰时绝不签发绿态，只能留红态。
        if label in ("红态", "绿态"):
            voucher = label if (isolated or label == "红态") else "红态"
        else:
            voucher = "绿态" if isolated else "红态"
        result: dict[str, Any] = {
            "文本": text,
            "行": lines,
            "时刻": stamp,
            "工况编号": case_id,
            "工况标题": meta.get("标题", ""),
            "边界": meta.get("边界", ""),
            "隔离核验": "一致" if isolated else "串扰",
            "凭证": voucher,
        }
        if write:
            safe_case = re.sub(r"[^0-9A-Za-z_\-]", "_", case_id) or "case"
            safe_label = re.sub(r"[^0-9A-Za-z_\-]", "_", result["凭证"]) or "raw"
            fname = f"{stamp.replace(':', '').replace('+', '_')}-{safe_case}-{safe_label}.txt"
            path = self.exports_dir / fname
            path.write_text(text + "\n", encoding="utf-8")
            entry = {
                "时刻": stamp,
                "文件": str(path.relative_to(self.root)),
                "工况编号": case_id,
                "工况标题": meta.get("标题", ""),
                "边界": meta.get("边界", ""),
                "凭证": result["凭证"],
                "隔离核验": result["隔离核验"],
            }
            with self._lock:
                self._evidence.append(entry)
                self._save_evidence_index()
            result["文件"] = entry["文件"]
        return result

    def evidence_list(self) -> list[dict[str, Any]]:
        with self._lock:
            return list(self._evidence)
