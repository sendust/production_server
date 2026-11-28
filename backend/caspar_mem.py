"""CasparCG process memory trend for the launcher: RSS of the server process (+ its children, e.g.
CEF helpers) sampled once a minute, kept for the life of that process (up to 48 h) in
data/caspar_mem.json so a backend restart keeps the curve. The growth rate is the least-squares
slope over the last RATE_WINDOW (bytes per hour) -- a slow leak shows as a steady positive number."""
import json
import logging
import time

import psutil

log = logging.getLogger("caspar_mem")

SAMPLE_SEC = 60
KEEP = 48 * 60            # samples (48 h)
RATE_WINDOW = 6 * 3600    # slope over the last 6 h
RATE_MIN_SPAN = 15 * 60   # no rate before 15 min of samples


def tree_rss(pid: int) -> int | None:
    try:
        p = psutil.Process(pid)
        rss = p.memory_info().rss
        for c in p.children(recursive=True):
            try:
                rss += c.memory_info().rss
            except psutil.Error:
                pass
        return rss
    except psutil.Error:
        return None


def slope_per_hour(samples: list) -> float | None:
    if len(samples) < 3 or samples[-1][0] - samples[0][0] < RATE_MIN_SPAN:
        return None
    n = len(samples)
    t0 = samples[0][0]
    mx = sum(s[0] - t0 for s in samples) / n
    my = sum(s[1] for s in samples) / n
    sxx = sum((s[0] - t0 - mx) ** 2 for s in samples)
    if not sxx:
        return None
    sxy = sum((s[0] - t0 - mx) * (s[1] - my) for s in samples)
    return sxy / sxx * 3600


class CasparMem:
    def __init__(self, path):
        self.path = path
        self.key = None           # (pid, started) of the process the samples belong to
        self.samples: list = []   # [[t, rss], ...]
        self.rss = None
        self._last_sample = 0.0
        self._last_save = 0.0
        try:
            d = json.loads(path.read_text())
            self.key = tuple(d["key"]) if d.get("key") else None
            self.samples = [s for s in d.get("samples", []) if isinstance(s, list) and len(s) == 2][-KEEP:]
            if self.samples:
                self._last_sample = self.samples[-1][0]
        except (OSError, ValueError, KeyError, TypeError):
            pass

    def tick(self, pid: int | None, started: float | None):
        """Called once a second (sys message)."""
        if not pid:
            self.rss = None
            return
        key = (pid, round(started or 0))
        if key != self.key:   # another CasparCG process: start a new curve
            self.key, self.samples, self._last_sample = key, [], 0.0
        self.rss = tree_rss(pid)
        now = time.time()
        if self.rss is not None and now - self._last_sample >= SAMPLE_SEC:
            self._last_sample = now
            self.samples.append([round(now), self.rss])
            del self.samples[:-KEEP]
            if now - self._last_save >= 300:
                self.save()

    def rate(self) -> float | None:
        if not self.samples:
            return None
        cut = self.samples[-1][0] - RATE_WINDOW
        return slope_per_hour([s for s in self.samples if s[0] >= cut])

    def msg(self) -> dict | None:
        if self.rss is None:
            return None
        win = 0
        if self.samples:
            win = min(RATE_WINDOW, self.samples[-1][0] - self.samples[0][0])
        return {"rss": self.rss, "rate_h": self.rate(), "window_s": win,
                "last": self.samples[-1] if self.samples else None}

    def save(self):
        self._last_save = time.time()
        try:
            tmp = self.path.with_suffix(".tmp")
            tmp.write_text(json.dumps({"key": list(self.key) if self.key else None, "samples": self.samples}))
            tmp.replace(self.path)
        except OSError as e:
            log.warning("caspar memory history not saved: %s", e)
