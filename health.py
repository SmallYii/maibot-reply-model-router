"""被动健康监控：从 MaiBot 日志里识别模型失败，为路由提供熔断依据。

为什么读日志：宿主没有暴露「模型请求失败」的 Hook，`maisaka.replyer.before_request`
只在请求前触发，失败信息只落在日志里（`llm_models` logger 的 `遇到可重试的HTTP错误` /
`用尽重试次数后仍然失败`）。插件运行器与宿主在同一个容器/实例目录下，因此可以被动跟随
最新日志文件，零成本地拿到失败事件。

设计取舍：
  * 只读文件尾部，按字节偏移增量读取，避免每次轮询全量扫描；
  * 文件轮转（新 `app_*.log.jsonl`）时自动切换并只读最后若干 KB，不重放历史；
  * 任何异常都吞掉并降级为「没有失败信息」，绝不影响正常路由。
"""

from __future__ import annotations

import asyncio
import json
import logging
import re
import time
from pathlib import Path
from typing import Dict, List, Optional

logger = logging.getLogger(__name__)

# 宿主 llm_models 日志里的失败文案
_FAIL_PATTERNS = (
    re.compile(r"模型 '([^']+)' 遇到可重试的"),
    re.compile(r"模型 '([^']+)' 在遇到 \d+ 错误并用尽重试次数"),
    re.compile(r"模型 '([^']+)' 重试耗尽"),
)

# 首次接入时只回看文件末尾这么多字节，避免把历史故障也算进窗口
_TAIL_BYTES = 200_000
_CHUNK_BYTES = 256_000


class ModelHealth:
    """按模型记录失败时间戳，超过阈值就熔断一段时间。"""

    def __init__(self, threshold: int = 2, window_seconds: float = 300.0, cooldown_seconds: float = 300.0) -> None:
        self.threshold = max(1, int(threshold))
        self.window_seconds = max(10.0, float(window_seconds))
        self.cooldown_seconds = max(10.0, float(cooldown_seconds))
        self._failures: Dict[str, List[float]] = {}
        self._open_until: Dict[str, float] = {}

    def configure(self, threshold: int, window_seconds: float, cooldown_seconds: float) -> None:
        self.threshold = max(1, int(threshold))
        self.window_seconds = max(10.0, float(window_seconds))
        self.cooldown_seconds = max(10.0, float(cooldown_seconds))

    def mark_failure(self, model: str, at: Optional[float] = None) -> bool:
        """记一次失败；返回本次是否刚好触发熔断。"""
        model = str(model or "").strip()
        if not model:
            return False
        now = float(at if at is not None else _now())
        stamps = [t for t in self._failures.get(model, []) if now - t <= self.window_seconds]
        stamps.append(now)
        self._failures[model] = stamps
        if len(stamps) >= self.threshold:
            self._open_until[model] = now + self.cooldown_seconds
            self._failures[model] = []
            logger.warning(
                "模型 %r 在 %d 秒内失败 %d 次，熔断 %d 秒，期间改用兜底模型。",
                model,
                int(self.window_seconds),
                len(stamps),
                int(self.cooldown_seconds),
            )
            return True
        return False

    def is_open(self, model: str) -> bool:
        model = str(model or "").strip()
        if not model:
            return False
        until = self._open_until.get(model)
        if not until:
            return False
        if _now() >= until:
            self._open_until.pop(model, None)
            self._failures.pop(model, None)
            logger.info("模型 %r 熔断结束，恢复使用。", model)
            return False
        return True

    def snapshot(self) -> Dict[str, float]:
        return dict(self._open_until)


def _now() -> float:
    return time.time()


class LogWatcher:
    """增量读取最新日志文件，把失败事件喂给 ModelHealth。"""

    def __init__(self, health: ModelHealth, pattern: str = "app_*.log.jsonl", poll_seconds: float = 10.0) -> None:
        self.health = health
        self.pattern = pattern
        self.poll_seconds = max(3.0, float(poll_seconds))
        self._path: str = ""
        self._offset: int = 0
        self._buffer: str = ""

    def _newest(self, log_dirs: List[str]) -> str:
        best = ""
        best_mtime = -1.0
        for directory in log_dirs:
            try:
                for candidate in Path(directory).glob(self.pattern):
                    try:
                        mtime = candidate.stat().st_mtime
                    except OSError:
                        continue
                    if mtime > best_mtime:
                        best_mtime = mtime
                        best = str(candidate)
            except OSError:
                continue
        return best

    def scan_once(self, log_dirs: List[str]) -> int:
        """读一次增量内容，返回本条新增识别到的失败条数。"""
        path = self._newest(log_dirs)
        if not path:
            return 0
        if path != self._path:
            self._path = path
            self._buffer = ""
            try:
                size = Path(path).stat().st_size
            except OSError:
                size = 0
            self._offset = max(0, size - _TAIL_BYTES)
            if size == 0:
                return 0

        try:
            with open(path, "rb") as handle:
                handle.seek(self._offset)
                chunk = handle.read(_CHUNK_BYTES)
                new_offset = self._offset + len(chunk)
        except OSError:
            return 0
        if not chunk:
            return 0

        text = self._buffer + chunk.decode("utf-8", "ignore")
        lines = text.split("\n")
        self._buffer = lines.pop()
        self._offset = max(0, new_offset - len(self._buffer.encode("utf-8", "ignore")))

        found = 0
        for line in lines:
            line = line.strip()
            if not line or "模型" not in line:
                continue
            event = line
            if line.startswith("{"):
                try:
                    payload = json.loads(line)
                except ValueError:
                    continue
                event = str(payload.get("event") or payload.get("message") or "")
            for pattern in _FAIL_PATTERNS:
                match = pattern.search(event)
                if match:
                    self.health.mark_failure(match.group(1))
                    found += 1
                    break
        return found

    async def run(self, dirs_provider) -> None:
        while True:
            try:
                dirs = list(dirs_provider() or [])
                if dirs:
                    self.scan_once(dirs)
            except asyncio.CancelledError:
                raise
            except Exception as exc:  # noqa: BLE001 - 监控失败不能影响路由
                logger.debug("健康监控读取日志失败：%s", exc)
            await asyncio.sleep(self.poll_seconds)
