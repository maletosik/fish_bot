#!/usr/bin/env python3
# coding: utf-8
"""
Автокликер с меню, логированием, динамическим ROI и фоновым многокадровым монитором NOT-шаблонов.
+ Автообновление .exe с GitHub Releases.

Зависимости:
    pip install opencv-python mss numpy pyautogui keyboard
"""

import atexit
import signal
import random
import time
import sys
import json
import logging
import threading
import shutil
import tempfile
import os
import subprocess
from pathlib import Path
from typing import Tuple, Optional, Dict, Any, List
from urllib import request, error as urlerror
import platform
from fnmatch import fnmatch

import cv2
import numpy as np
from mss import mss
import pyautogui

# -------------------- ВЕРСИЯ / GITHUB --------------------
# Текущая версия приложения (обновляй при релизах)
CURRENT_VERSION = "4.2.0"

# Укажи репозиторий в формате "owner/repo"
GITHUB_REPO = "maletik/fish_bot"  # TODO: замените на ваш, например "myteam/autoclicker"

# Если знаешь точное имя .exe в релизе — укажи его. Иначе оставь None — возьмется первый .exe
ASSET_EXE_NAME: Optional[str] = None  # например: "autoclicker.exe"

# Таймауты сети для обновлений
HTTP_TIMEOUT = 30

# Флаг, чтобы не чистить TEMP при самих обновлениях
_SKIP_TEMP_CLEANUP = False

# --- РЯДОМ С ИМПОРТАМИ ---
def _get_app_root() -> Path:
    """
    Возвращает корень с «оригиналами» при разных способах запуска:
      - для .py: текущая рабочая папка
      - для .exe (PyInstaller): временная распаковка (_MEIPASS)
    """
    if getattr(sys, "frozen", False) and hasattr(sys, "_MEIPASS"):
        return Path(sys._MEIPASS)
    return Path.cwd()

# --- глобальные клавиши (Space) ---
_HAVE_KEYBOARD = False
try:
    import keyboard as _kb  # pip install keyboard
    _HAVE_KEYBOARD = True
except Exception:
    try:
        import msvcrt  # type: ignore
    except Exception:
        msvcrt = None  # type: ignore

# --- Windows звук (попапы не используем) ---
_IS_WINDOWS = platform.system().lower().startswith("win")
if _IS_WINDOWS:
    try:
        import winsound
    except Exception:
        winsound = None

pyautogui.FAILSAFE = True

# ---------- Временное рабочее место ----------
ORIG_ROOT = _get_app_root()
ORIG_TEMPLATES_DIR = ORIG_ROOT / "templates"
ORIG_CONFIG_FILE   = ORIG_ROOT / "config.json"
ORIG_ROI_FILE      = ORIG_ROOT / "roi.json"

TEMP_BASE = Path(tempfile.gettempdir()) / "autoclicker_workspace"
TEMP_TEMPLATES_DIR = TEMP_BASE / "templates"
TEMP_CONFIG_FILE = TEMP_BASE / "config.json"
TEMP_ROI_FILE = TEMP_BASE / "roi.json"

def _close_logging_handlers():
    try:
        for h in list(LOGGER.handlers):
            try:
                h.flush()
            except Exception:
                pass
            try:
                h.close()
            except Exception:
                pass
            LOGGER.removeHandler(h)
    except Exception:
        pass
    try:
        logging.shutdown()
    except Exception:
        pass

def _safe_rmtree(path: Path, retries: int = 5, delay: float = 0.2) -> bool:
    for _ in range(retries):
        try:
            if path.exists():
                shutil.rmtree(path)
            return True
        except Exception:
            time.sleep(delay)
    try:
        shutil.rmtree(path, ignore_errors=True)
        return True
    except Exception:
        return False

def cleanup_temp_workspace():
    global _SKIP_TEMP_CLEANUP
    try:
        print(f"[temp] очищаю: {TEMP_BASE}")
        _close_logging_handlers()
        if _SKIP_TEMP_CLEANUP:
            print("[temp] пропускаю удаление рабочей папки (идёт обновление)")
            return
        ok = _safe_rmtree(TEMP_BASE)
        if ok:
            print("[temp] временная папка удалена")
        else:
            print("[temp] не удалось удалить временную папку (возможно, занята другим процессом)")
    except Exception as e:
        print(f"[temp] ошибка при удалении временной папки: {e}")

def _sync_tree(src: Path, dst: Path, patterns: Optional[Tuple[str, ...]] = None) -> None:
    if not src.exists():
        return
    for root, dirs, files in os.walk(src):
        rel = Path(root).relative_to(src)
        out_dir = dst / rel
        out_dir.mkdir(parents=True, exist_ok=True)
        for f in files:
            if patterns and not any(fnmatch(f, pat) for pat in patterns):
                continue
            s = Path(root) / f
            d = out_dir / f
            if not d.exists():
                try:
                    shutil.copy2(s, d)
                except Exception as e:
                    print(f"[temp] не удалось скопировать {s} -> {d}: {e}")

def ensure_temp_workspace() -> None:
    TEMP_BASE.mkdir(parents=True, exist_ok=True)
    TEMP_TEMPLATES_DIR.mkdir(parents=True, exist_ok=True)

    # Копирование шаблонов (рекурсивно, все файлы)
    if ORIG_TEMPLATES_DIR.exists():
        _sync_tree(ORIG_TEMPLATES_DIR, TEMP_TEMPLATES_DIR, patterns=None)

    # Копирование config.json / roi.json
    if ORIG_CONFIG_FILE.exists() and not TEMP_CONFIG_FILE.exists():
        try:
            shutil.copy2(ORIG_CONFIG_FILE, TEMP_CONFIG_FILE)
        except Exception as e:
            print(f"[temp] не удалось скопировать config.json: {e}")

    if ORIG_ROI_FILE.exists() and not TEMP_ROI_FILE.exists():
        try:
            shutil.copy2(ORIG_ROI_FILE, TEMP_ROI_FILE)
        except Exception as e:
            print(f"[temp] не удалось скопировать roi.json: {e}")

    print(f"[temp] рабочая папка: {TEMP_BASE}")
    print(f"[temp] шаблоны:       {TEMP_TEMPLATES_DIR}")
    print(f"[temp] config.json:   {TEMP_CONFIG_FILE}{' (нет)' if not TEMP_CONFIG_FILE.exists() else ''}")
    print(f"[temp] roi.json:      {TEMP_ROI_FILE}{' (нет)' if not TEMP_ROI_FILE.exists() else ''}")

# Инициализация временной папки
ensure_temp_workspace()
# Авто-очистка TEMP при завершении процесса
atexit.register(cleanup_temp_workspace)

# Перехват сигналов — для корректной очистки
def _signal_handler(signum, frame):
    try:
        cleanup_temp_workspace()
    finally:
        os._exit(0)

for _sig in ("SIGINT", "SIGTERM", "SIGBREAK"):
    if hasattr(signal, _sig):
        try:
            signal.signal(getattr(signal, _sig), _signal_handler)
        except Exception:
            pass

# ---------- Пути (теперь — ТОЛЬКО во временной папке) ----------
TEMPLATES_DIR = TEMP_TEMPLATES_DIR
ROI_FILE = TEMP_ROI_FILE
CONFIG_FILE = TEMP_CONFIG_FILE

KRK_FILE = TEMPLATES_DIR / "krk.png"
MOUSE_FILE = TEMPLATES_DIR / "mouse.png"
NOT1_FILE = TEMPLATES_DIR / "not1.png"
NOT2_FILE = TEMPLATES_DIR / "not2.png"

# ---------- Конфиг по умолчанию ----------
DEFAULT_CONFIG: Dict[str, Any] = {
    "match_threshold": 0.75,
    "search_timeout": 120.0,
    "search_interval": 0.05,
    "roi_dynamic": True,
    "roi_margin": 100,
    "delay_after_single_click": 40.0,
    "click_delay_between": 0.12,
    "not_enabled": True,
    "not_threshold": 0.75,
    "not_consecutive_frames": 3,
    "not_search_interval": 0.08,
    "not_cooldown_sec": 2.0,
    "console_mode": "guide",   # dev | guide
    "enable_logging": True,
    "log_file": str(TEMP_BASE / "autoclicker.log"),
    "log_level": "INFO",
}

LOGGER = logging.getLogger("autoclicker")

# ---------- Исключение для рестарта итерации ----------
class RestartCycle(Exception):
    pass

# Глобальный флаг от NOT-сторожа
_NOT_ALERT_EVENT = threading.Event()
_NOT_ALERT_TEXT = ""

# ---------- Горячая клавиша (Space) + фоновый флаг ----------
def _space_pressed() -> bool:
    if _HAVE_KEYBOARD:
        try:
            return _kb.is_pressed("space")
        except Exception:
            return False
    if 'msvcrt' in globals() and msvcrt:
        try:
            fired = False
            while msvcrt.kbhit():
                ch = msvcrt.getch()
                if ch in (b' ',):
                    fired = True
            return fired
        except Exception:
            return False
    return False

def _check_hotkeys_and_maybe_restart():
    if _space_pressed():
        time.sleep(0.15)
        raise RestartCycle
    if _NOT_ALERT_EVENT.is_set():
        _NOT_ALERT_EVENT.clear()
        raise RestartCycle

def _sleep_with_hotkey(total_sec: float, step: float = 0.05):
    t0 = time.time()
    while time.time() - t0 < total_sec:
        _check_hotkeys_and_maybe_restart()
        time.sleep(min(step, max(0.0, total_sec - (time.time() - t0))))

# ---------- Логирование ----------
def setup_logging(cfg: Dict[str, Any]) -> None:
    LOGGER.handlers.clear()
    LOGGER.setLevel(logging.DEBUG)
    if cfg.get("enable_logging", True):
        log_file = cfg.get("log_file", str(TEMP_BASE / "autoclicker.log"))
        if not os.path.isabs(log_file):
            log_file = str((TEMP_BASE / log_file).resolve())
            cfg["log_file"] = log_file

        level = getattr(logging, str(cfg.get("log_level","INFO")).upper(), logging.INFO)
        fh = logging.FileHandler(log_file, encoding="utf-8")
        fh.setLevel(level)
        fh.setFormatter(logging.Formatter("%(asctime)s [%(levelname)s] %(message)s"))
        LOGGER.addHandler(fh)
        if level == logging.DEBUG:
            sh = logging.StreamHandler(sys.stdout)
            sh.setLevel(logging.DEBUG)
            sh.setFormatter(logging.Formatter("[%(levelname)s] %(message)s"))
            LOGGER.addHandler(sh)
        LOGGER.info("=== Logging started ===")

# ---------- Конфиг ----------
def load_config() -> Dict[str, Any]:
    def _deep_update(dst: dict, src: dict):
        for k, v in src.items():
            if isinstance(v, dict) and isinstance(dst.get(k), dict):
                _deep_update(dst[k], v)
            else:
                dst[k] = v

    def _clamp01(x: float) -> float:
        try:
            return max(0.0, min(1.0, float(x)))
        except Exception:
            return 0.0

    cfg = DEFAULT_CONFIG.copy()

    if CONFIG_FILE.exists():
        try:
            on_disk = json.loads(CONFIG_FILE.read_text(encoding="utf-8"))
            if isinstance(on_disk, dict):
                _deep_update(cfg, on_disk)
        except Exception as e:
            print(f"[config] не удалось прочитать {CONFIG_FILE}: {e}. Использую значения по умолчанию.")
    else:
        try:
            CONFIG_FILE.write_text(json.dumps(cfg, ensure_ascii=False, indent=2), encoding="utf-8")
            print(f"[config] создан дефолтный {CONFIG_FILE}")
        except Exception as e:
            print(f"[config] не удалось создать {CONFIG_FILE}: {e}")

    cfg["match_threshold"] = _clamp01(cfg.get("match_threshold", 0.75))
    cfg["not_threshold"]   = _clamp01(cfg.get("not_threshold", 0.75))

    for k in ("search_timeout","search_interval","delay_after_single_click","click_delay_between",
              "not_search_interval","not_cooldown_sec"):
        try:
            v = float(cfg.get(k, 0.0))
            cfg[k] = max(0.0, v)
        except Exception:
            pass

    for k in ("roi_margin","not_consecutive_frames"):
        try:
            cfg[k] = int(cfg.get(k, int(DEFAULT_CONFIG.get(k, 0))))
        except Exception:
            if k in DEFAULT_CONFIG: cfg[k] = int(DEFAULT_CONFIG[k])

    for k in ("roi_dynamic","enable_logging","not_enabled"):
        cfg[k] = bool(cfg.get(k, bool(DEFAULT_CONFIG.get(k, False))))

    mode = str(cfg.get("console_mode","dev")).lower().strip()
    cfg["console_mode"] = "guide" if mode == "guide" else "dev"

    lvl = str(cfg.get("log_level","INFO")).upper()
    cfg["log_level"] = "DEBUG" if lvl == "DEBUG" else "INFO"

    lf = cfg.get("log_file", str(TEMP_BASE / "autoclicker.log"))
    if not os.path.isabs(lf):
        lf = str((TEMP_BASE / lf).resolve())
    cfg["log_file"] = lf

    return cfg

def save_config(cfg: Dict[str, Any]) -> None:
    CONFIG_FILE.write_text(json.dumps(cfg, ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"[config] сохранено в {CONFIG_FILE}")

# ---------- ScreenGrabber ----------
class ScreenGrabber:
    def __init__(self, cfg: Dict[str, Any]) -> None:
        self._sct = mss()
        self.mon = self._sct.monitors[1]
        self.base_left = self.mon["left"]
        self.base_top  = self.mon["top"]

    def close(self) -> None:
        try: self._sct.close()
        except Exception: pass

    def _post(self, img_bgr: np.ndarray) -> np.ndarray:
        return np.ascontiguousarray(img_bgr)

    def shot_full_bgr(self) -> np.ndarray:
        s = self._sct.grab({
            "top": self.mon["top"], "left": self.mon["left"],
            "width": self.mon["width"], "height": self.mon["height"]
        })
        img = np.array(s, dtype=np.uint8)[:, :, :3]
        return self._post(img)

    def shot_roi_bgr(self, left: int, top: int, w: int, h: int) -> np.ndarray:
        bbox = {"left": self.base_left + left, "top": self.base_top + top, "width": w, "height": h}
        s = self._sct.grab(bbox)
        img = np.array(s, dtype=np.uint8)[:, :, :3]
        return self._post(img)

# ---------- ROI файлы ----------
def save_roi(path: Path, roi: Tuple[int, int, int, int]) -> None:
    data = {"left": roi[0], "top": roi[1], "width": roi[2], "height": roi[3]}
    path.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
    LOGGER.info(f"ROI saved: {data}")

def load_roi(path: Path) -> Optional[Tuple[int, int, int, int]]:
    if not path.exists():
        return None
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        return (int(data["left"]), int(data["top"]), int(data["width"]), int(data["height"]))
    except Exception as e:
        print(f"[roi] не удалось прочитать {path}: {e}")
        LOGGER.error(f"Failed to read ROI: {e}")
        return None

# ---------- Вспомогательная: ROI вокруг mouse ----------
def expand_rect_around_mouse(mouse_rect: Tuple[int,int,int,int], margin: int,
                             screen_w: int, screen_h: int) -> Tuple[int,int,int,int]:
    mx, my, mw, mh = mouse_rect
    l = max(0, mx - margin)
    t = max(0, my - margin)
    r = min(screen_w, mx + mw + margin)
    b = min(screen_h, my + mh + margin)
    w = max(1, r - l)
    h = max(1, b - t)
    return (l, t, w, h)

# ---------- Загрузка шаблонов ----------
def _load_template(path: Path, label: str, *, is_guide: bool) -> np.ndarray:
    if not path.exists():
        raise FileNotFoundError(f"Файл {path} не найден")
    tpl = cv2.imread(str(path), cv2.IMREAD_COLOR)
    if tpl is None:
        raise RuntimeError(f"Не удалось загрузить шаблон: {path}")
    if not is_guide:
        print(f"Загружен {label}: {path.name} ({tpl.shape[1]}x{tpl.shape[0]})")
    LOGGER.info(f"Template loaded [{label}]: {path.name} {tpl.shape[1]}x{tpl.shape[0]}")
    return tpl

def load_mouse_template(path: Path, *, is_guide: bool) -> np.ndarray:
    return _load_template(path, "mouse", is_guide=is_guide)

def load_krk_template(path: Path, *, is_guide: bool) -> np.ndarray:
    return _load_template(path, "krk", is_guide=is_guide)

def load_not_template(path: Path, label: str, *, is_guide: bool) -> Optional[np.ndarray]:
    try:
        return _load_template(path, label, is_guide=is_guide)
    except FileNotFoundError:
        print(f"[warn] {label} отсутствует: {path} (проверка будет пропущена)")
        LOGGER.warning(f"{label} not found: {path}")
        return None

# ---------- Анимация в консоль ----------
class ConsoleAnimator:
    FRAMES = ("⠋","⠙","⠹","⠸","⠼","⠴","⠦","⠧","⠇","⠏")
    def __init__(self, text: str):
        self.text = text
        self.i = 0
        self._stopped = False
    def tick(self):
        if self._stopped:
            return
        f = ConsoleAnimator.FRAMES[self.i % len(ConsoleAnimator.FRAMES)]
        msg = f"\r{self.text} {f} "
        pad = " " * 8
        print(msg + pad, end="", flush=True)
        self.i += 1
    def stop(self):
        if self._stopped:
            return
        self._stopped = True
        print("\r" + " " * 120 + "\r", end="", flush=True)

# ---------- Матчинг ----------
def _match_template(img_gray: np.ndarray, tpl_gray: np.ndarray):
    res = cv2.matchTemplate(img_gray, tpl_gray, cv2.TM_CCOEFF_NORMED)
    _, max_val, _, max_loc = cv2.minMaxLoc(res)
    return max_val, max_loc, res

# ---------- Поиск по экрану / в ROI ----------
def find_template_on_screen(
    grabber: ScreenGrabber,
    template: np.ndarray,
    threshold: float,
    timeout: float,
    interval: float,
    animator: Optional[ConsoleAnimator] = None,
    verbose: bool = True,
) -> Optional[Tuple[int, int, int, int]]:
    tpl_gray = cv2.cvtColor(template, cv2.COLOR_BGR2GRAY)
    th, tw = tpl_gray.shape[:2]
    start = time.time()
    while True:
        _check_hotkeys_and_maybe_restart()
        img = grabber.shot_full_bgr()
        img_gray = cv2.cvtColor(img, cv2.COLOR_BGR2GRAY)
        score, loc, _ = _match_template(img_gray, tpl_gray)
        if score >= threshold:
            LOGGER.debug(f"Template found score={score:.3f} at {loc}")
            if verbose:
                print(f"[find] найден (score={score:.3f}) в {loc}")
            return (loc[0], loc[1], tw, th)
        if time.time() - start > timeout:
            LOGGER.info(f"Find timeout after {timeout}s (threshold={threshold})")
            if verbose:
                print(f"[find] таймаут {timeout}s — шаблон не найден.")
            return None
        if animator:
            animator.tick()
        time.sleep(interval)

def find_template_in_roi(
    grabber: ScreenGrabber,
    roi: Tuple[int,int,int,int],
    template: np.ndarray,
    threshold: float,
    timeout: float,
    interval: float,
    animator: Optional[ConsoleAnimator] = None,
    verbose: bool = True,
) -> Optional[Tuple[int,int,int,int]]:
    tpl_gray = cv2.cvtColor(template, cv2.COLOR_BGR2GRAY)
    th, tw = tpl_gray.shape[:2]
    l, t, w, h = roi
    start = time.time()
    while True:
        _check_hotkeys_and_maybe_restart()
        img_roi = grabber.shot_roi_bgr(l, t, w, h)
        img_gray = cv2.cvtColor(img_roi, cv2.COLOR_BGR2GRAY)
        score, loc, _ = _match_template(img_gray, tpl_gray)
        if score >= threshold:
            ax, ay = l + loc[0], t + loc[1]
            LOGGER.debug(f"KRK found score={score:.3f} at ROI({ax},{ay})")
            if verbose:
                print(f"[find-krk] найден (score={score:.3f}) в ({ax},{ay})")
            return (ax, ay, tw, th)
        if time.time() - start > timeout:
            LOGGER.info(f"KRK timeout after {timeout}s (threshold={threshold})")
            if verbose:
                print(f"[find-krk] таймаут {timeout}s — krk не найден в ROI.")
            return None
        if animator:
            animator.tick()
        time.sleep(interval)

# ---------- Клики ----------
def click_at_center(clicks: int = 1, interval_between: float = 0.1):
    for i in range(clicks):
        _check_hotkeys_and_maybe_restart()
        pyautogui.click()
        LOGGER.info(f"Click {i+1}/{clicks}")
        if i < clicks - 1:
            _sleep_with_hotkey(max(0.0, interval_between))

# ---------- Фоновый сторож NOT (многокадровый) ----------
class NotWatcher:
    def __init__(self, cfg: Dict[str, Any], tpl_not1: Optional[np.ndarray], tpl_not2: Optional[np.ndarray]):
        self.enabled = bool(cfg.get("not_enabled", True))
        self.thr = float(cfg.get("not_threshold", cfg.get("match_threshold", 0.75)))
        self.need = int(cfg.get("not_consecutive_frames", 3))
        self.interval = float(cfg.get("not_search_interval", 0.08))
        self.cooldown = float(cfg.get("not_cooldown_sec", 2.0))
        self.tpl_not1 = tpl_not1
        self.tpl_not2 = tpl_not2
        self._stop = threading.Event()
        self._thread: Optional[threading.Thread] = None
        self._cfg = cfg

    def start(self):
        if not self.enabled:
            return
        if self._thread and self._thread.is_alive():
            return
        if (self.tpl_not1 is None) and (self.tpl_not2 is None):
            LOGGER.warning("NotWatcher: both NOT templates are missing — watcher not started.")
            return
        self._stop.clear()
        self._thread = threading.Thread(target=self._run, name="NotWatcher", daemon=True)
        self._thread.start()
        LOGGER.info("NotWatcher started")

    def stop(self):
        self._stop.set()
        if self._thread:
            self._thread.join(timeout=1.0)
        LOGGER.info("NotWatcher stopped")

    def _run(self):
        global _NOT_ALERT_TEXT
        if (self.tpl_not1 is None) and (self.tpl_not2 is None):
            return
        grabber = ScreenGrabber(self._cfg)
        try:
            tpl1g = cv2.cvtColor(self.tpl_not1, cv2.COLOR_BGR2GRAY) if self.tpl_not1 is not None else None
            tpl2g = cv2.cvtColor(self.tpl_not2, cv2.COLOR_BGR2GRAY) if self.tpl_not2 is not None else None

            c1 = c2 = 0
            last_fire = 0.0
            while not self._stop.is_set():
                try:
                    if time.time() - last_fire < self.cooldown:
                        time.sleep(self.interval); continue

                    frame = grabber.shot_full_bgr()
                    gray = cv2.cvtColor(frame, cv2.COLOR_BGR2GRAY)

                    fired = False
                    if tpl1g is not None:
                        s1, _, _ = _match_template(gray, tpl1g)
                        c1 = c1 + 1 if s1 >= self.thr else 0
                        if c1 >= self.need:
                            LOGGER.warning(f"NOT1 fired (score≈≥{self.thr}, frames={self.need})")
                            _NOT_ALERT_TEXT = "Сменилась зона нереста"
                            _NOT_ALERT_EVENT.set()
                            last_fire = time.time()
                            c1 = c2 = 0
                            fired = True

                    if (not fired) and tpl2g is not None:
                        s2, _, _ = _match_template(gray, tpl2g)
                        c2 = c2 + 1 if s2 >= self.thr else 0
                        if c2 >= self.need:
                            LOGGER.warning(f"NOT2 fired (score≈≥{self.thr}, frames={self.need})")
                            _NOT_ALERT_TEXT = "Рыба здесь закончилась"
                            _NOT_ALERT_EVENT.set()
                            last_fire = time.time()
                            c1 = c2 = 0
                except Exception as e:
                    LOGGER.exception(f"NotWatcher loop error: {e}")
                    time.sleep(self.interval)
        finally:
            grabber.close()

# ---------- Основной цикл ----------
def run_main_loop(cfg: Dict[str, Any]):
    setup_logging(cfg)
    grabber = ScreenGrabber(cfg)
    console_mode = str(cfg.get("console_mode", "dev")).lower().strip()
    is_guide = (console_mode == "guide")
    try:
        tpl1 = load_mouse_template(MOUSE_FILE, is_guide=is_guide)
        tpl_krk = load_krk_template(KRK_FILE, is_guide=is_guide)
        tpl_not1 = load_not_template(NOT1_FILE, "not1", is_guide=is_guide)
        tpl_not2 = load_not_template(NOT2_FILE, "not2", is_guide=is_guide)
    except Exception as e:
        print("Ошибка загрузки шаблонов:", e if not is_guide else "ошибка загрузки шаблонов")
        LOGGER.error(f"Template load error: {e}")
        grabber.close()
        return

    watcher = NotWatcher(cfg, tpl_not1, tpl_not2)
    watcher.start()

    static_roi = load_roi(ROI_FILE) if not cfg.get("roi_dynamic", True) else None
    if not cfg.get("roi_dynamic", True) and not static_roi:
        print("[ошибка] ROI не задан. Меню → «2. Выбор области ROI», либо включите roi_dynamic=True в настройках.")
        LOGGER.error("ROI not set and roi_dynamic is False. Abort main loop.")
        watcher.stop()
        grabber.close()
        return

    if not is_guide:
        print("\nСтарт цикла. Mouse → ROI → KRK в ROI → клики.\n"
              "ПРОБЕЛ — новая итерация. Фоновый монитор NOT активен.\n")
    LOGGER.info("Main loop started")

    screen_w, screen_h = grabber.mon["width"], grabber.mon["height"]
    margin = int(cfg.get("roi_margin", 50))
    roi_dynamic = bool(cfg.get("roi_dynamic", True))
    thr = float(cfg["match_threshold"])

    try:
        while True:
            try:
                anim1 = ConsoleAnimator("поиск индикатора заброса") if is_guide else None
                found1 = find_template_on_screen(
                    grabber, template=tpl1, threshold=thr,
                    timeout=cfg["search_timeout"], interval=cfg["search_interval"],
                    animator=anim1, verbose=not is_guide
                )
                if anim1: anim1.stop()
                if not found1:
                    LOGGER.info("Template1 not found; restarting.")
                    continue

                if roi_dynamic:
                    roi = expand_rect_around_mouse(found1, margin, screen_w, screen_h)
                    LOGGER.debug(f"Dynamic ROI: {roi} (margin={margin})")
                    if not is_guide:
                        print(f"[roi] динамический: left={roi[0]} top={roi[1]} w={roi[2]} h={roi[3]}")
                else:
                    roi = static_roi  # type: ignore
                    if not is_guide:
                        print(f"[roi] статический: left={roi[0]} top={roi[1]} w={roi[2]} h={roi[3]}")

                anim_cast = ConsoleAnimator("поиск индикатора заброса") if is_guide else None
                found_krk = find_template_in_roi(
                    grabber, roi=roi, template=tpl_krk,
                    threshold=thr, timeout=cfg["search_timeout"], interval=cfg["search_interval"],
                    animator=anim_cast, verbose=not is_guide
                )
                if anim_cast: anim_cast.stop()
                if not found_krk:
                    LOGGER.info("KRK not found in ROI; restarting cycle.")
                    continue

                time.sleep(random.uniform(0.1, 0.5))

                if not is_guide:
                    print("[click] клик по krk")
                click_at_center(clicks=1, interval_between=0)
                if is_guide:
                    print("заброс выполнен")

                if not is_guide:
                    print(f"[wait] пауза {cfg['delay_after_single_click']:.2f}с…")
                _sleep_with_hotkey(cfg["delay_after_single_click"])

                anim2 = ConsoleAnimator("поиск индикатора подсечки") if is_guide else None
                found1_b = find_template_on_screen(
                    grabber, template=tpl1, threshold=thr,
                    timeout=cfg["search_timeout"], interval=cfg["search_interval"],
                    animator=anim2, verbose=not is_guide
                )
                if anim2: anim2.stop()
                if not found1_b:
                    LOGGER.info("Template1 not found after delay; restarting.")
                    continue

                if not is_guide:
                    print("[click] выполняю 7 кликов по шаблону1")
                click_at_center(clicks=7, interval_between=float(cfg["click_delay_between"]))
                if is_guide:
                    print("подсечка успешно выполнена")
                _sleep_with_hotkey(0.2)

            except RestartCycle:
                txt = _NOT_ALERT_TEXT
                globals()['_NOT_ALERT_TEXT'] = ""
                if txt:
                    if console_mode == "guide":
                        print(txt)
                    LOGGER.info(f"Restart by NOT event: {txt}")
                else:
                    LOGGER.info("Restart by SPACE")
                continue
    except KeyboardInterrupt:
        print("\n[loop] прервано пользователем. Возврат в меню.")
        LOGGER.info("Main loop interrupted by user")
    finally:
        watcher.stop()
        grabber.close()

# ---------- Тест поиска (по группам) ----------
def _draw_labeled_rect(img, tl, w, h, color, label: str):
    x,y = tl
    cv2.rectangle(img, (x,y), (x+w, y+h), color, 2)
    cv2.putText(img, label, (x, max(20, y-10)), cv2.FONT_HERSHEY_SIMPLEX, 0.7, color, 2, cv2.LINE_AA)

def test_templates(cfg: Dict[str, Any]):
    setup_logging(cfg)
    grabber = ScreenGrabber(cfg)
    try:
        tpl1 = load_mouse_template(MOUSE_FILE, is_guide=False)
        tpl_krk = load_krk_template(KRK_FILE, is_guide=False)
        tpl_not1 = load_not_template(NOT1_FILE, "not1", is_guide=False)
        tpl_not2 = load_not_template(NOT2_FILE, "not2", is_guide=False)
    except Exception as e:
        print("Ошибка загрузки шаблонов:", e)
        LOGGER.error(f"Template load error (test): {e}")
        grabber.close()
        return

    static_roi = load_roi(ROI_FILE)
    screen_w, screen_h = grabber.mon["width"], grabber.mon["height"]
    margin = int(cfg.get("roi_margin", 50))
    roi_dynamic = bool(cfg.get("roi_dynamic", True))

    print("\n=== Тест шаблонов (по группам) ===")
    print("1. Мониторинг mouse по экрану")
    print("2. KRK в ROI + подсветка NOT по экрану (без модалок)")
    choice = input("Выберите режим (1/2): ").strip()

    if choice == "1":
        tpl_gray = cv2.cvtColor(tpl1, cv2.COLOR_BGR2GRAY)
        th, tw = tpl_gray.shape[:2]
        win = "Монитор mouse — Esc/Close для выхода"
        cv2.namedWindow(win, cv2.WINDOW_NORMAL)
        try:
            while True:
                frame = grabber.shot_full_bgr()
                img_gray = cv2.cvtColor(frame, cv2.COLOR_BGR2GRAY)
                score, loc, _ = _match_template(img_gray, tpl_gray)
                color = (0, 255, 0) if score >= cfg["match_threshold"] else (0, 0, 255)
                cv2.rectangle(frame, loc, (loc[0]+tw, loc[1]+th), color, 2)
                cv2.putText(frame, f"score={score:.3f}", (10,30), cv2.FONT_HERSHEY_SIMPLEX, 1.0, (50,200,50), 2, cv2.LINE_AA)
                cv2.imshow(win, frame)
                key = cv2.waitKey(int(max(1, cfg["search_interval"]*1000))) & 0xFF
                try:
                    visible = cv2.getWindowProperty(win, cv2.WND_PROP_VISIBLE) >= 1
                except cv2.error:
                    visible = False
                if key in (27, ord('q'), ord('Q')) or not visible:
                    break
        finally:
            try: cv2.destroyWindow(win)
            except cv2.error: pass

    elif choice == "2":
        tpl_mouse_gray = cv2.cvtColor(tpl1, cv2.COLOR_BGR2GRAY)
        mh, mw = tpl_mouse_gray.shape[:2]
        tpl_krk_gray = cv2.cvtColor(tpl_krk, cv2.COLOR_BGR2GRAY)
        tpl_not1_gray = cv2.cvtColor(tpl_not1, cv2.COLOR_BGR2GRAY) if tpl_not1 is not None else None
        tpl_not2_gray = cv2.cvtColor(tpl_not2, cv2.COLOR_BGR2GRAY) if tpl_not2 is not None else None
        win = "ROI: krk; Global: NOT — Esc/Close для выхода"
        cv2.namedWindow(win, cv2.WINDOW_NORMAL)
        try:
            while True:
                full = grabber.shot_full_bgr()
                frame_gray = cv2.cvtColor(full, cv2.COLOR_BGR2GRAY)
                score_m, loc_m, _ = _match_template(frame_gray, tpl_mouse_gray)
                if score_m >= cfg["match_threshold"]:
                    mouse_rect = (loc_m[0], loc_m[1], mw, mh)
                    if roi_dynamic:
                        l,t,w,h = expand_rect_around_mouse(mouse_rect, margin, screen_w, screen_h)
                    else:
                        if not static_roi:
                            cv2.putText(full, "Static ROI not set (roi.json).", (10,30), cv2.FONT_HERSHEY_SIMPLEX, 1.0, (0,0,255), 2, cv2.LINE_AA)
                            cv2.imshow(win, full)
                            key = cv2.waitKey(int(max(1, cfg["search_interval"]*1000))) & 0xFF
                            try:
                                visible = cv2.getWindowProperty(win, cv2.WND_PROP_VISIBLE) >= 1
                            except cv2.error:
                                visible = False
                            if key in (27, ord('q'), ord('Q')) or not visible:
                                break
                            continue
                        l,t,w,h = static_roi

                    roi_img = full[t:t+h, l:l+w].copy()
                    roi_gray = cv2.cvtColor(roi_img, cv2.COLOR_BGR2GRAY)
                    score_k, loc_k, _ = _match_template(roi_gray, tpl_krk_gray)
                    colk = (0,255,0) if score_k >= cfg["match_threshold"] else (0,0,255)
                    kh, kw = tpl_krk_gray.shape[:2]
                    cv2.rectangle(full, (l+loc_k[0], t+loc_k[1]), (l+loc_k[0]+kw, t+loc_k[1]+kh), colk, 2)

                    txt_not = []
                    if tpl_not1_gray is not None:
                        score_n1, loc_n1, _ = _match_template(frame_gray, tpl_not1_gray)
                        hn1, wn1 = tpl_not1_gray.shape[:2]
                        coln1 = (0,0,255) if score_n1 >= cfg.get("not_threshold", 0.75) else (120,120,120)
                        cv2.rectangle(full, (loc_n1[0], loc_n1[1]), (loc_n1[0]+wn1, loc_n1[1]+hn1), coln1, 2)
                        txt_not.append(f"not1={score_n1:.3f}")
                    if tpl_not2_gray is not None:
                        score_n2, loc_n2, _ = _match_template(frame_gray, tpl_not2_gray)
                        hn2, wn2 = tpl_not2_gray.shape[:2]
                        coln2 = (0,0,255) if score_n2 >= cfg.get("not_threshold", 0.75) else (120,120,120)
                        cv2.rectangle(full, (loc_n2[0], loc_n2[1]), (loc_n2[0]+wn2, loc_n2[1]+hn2), coln2, 2)
                        txt_not.append(f"not2={score_n2:.3f}")

                    cv2.rectangle(full, (loc_m[0], loc_m[1]), (loc_m[0]+mw, loc_m[1]+mh), (0,255,0), 2)
                    cv2.rectangle(full, (l,t), (l+w, t+h), (255,0,0), 2)
                    cv2.putText(full, f"mouse={score_m:.3f}  krk={score_k:.3f}  " + "  ".join(txt_not),
                                (10,30), cv2.FONT_HERSHEY_SIMPLEX, 1.0, (50,200,50), 2, cv2.LINE_AA)
                else:
                    cv2.putText(full, f"mouse score={score_m:.3f} (< thr)", (10,30), cv2.FONT_HERSHEY_SIMPLEX, 1.0, (0,0,255), 2, cv2.LINE_AA)

                cv2.imshow(win, full)
                key = cv2.waitKey(int(max(1, cfg["search_interval"]*1000))) & 0xFF
                try:
                    visible = cv2.getWindowProperty(win, cv2.WND_PROP_VISIBLE) >= 1
                except cv2.error:
                    visible = False
                if key in (27, ord('q'), ord('Q')) or not visible:
                    break
        finally:
            try: cv2.destroyWindow(win)
            except cv2.error: pass
    else:
        print("Неверный выбор.")
    grabber.close()

# =========================================================
#                  А В Т О О Б Н О В Л Е Н И Е
# =========================================================

def _parse_semver(v: str) -> Tuple[int,int,int]:
    """
    Простейший разбор семантической версии "X.Y.Z".
    Игнорируем префикс 'v' и постфиксы.
    """
    v = v.strip()
    if v.lower().startswith("v"):
        v = v[1:]
    parts = "".join([c if (c.isdigit() or c=='.') else ' ' for c in v]).split()
    nums = parts[0].split(".") if parts else ["0","0","0"]
    a = int(nums[0]) if len(nums)>0 and nums[0].isdigit() else 0
    b = int(nums[1]) if len(nums)>1 and nums[1].isdigit() else 0
    c = int(nums[2]) if len(nums)>2 and nums[2].isdigit() else 0
    return a,b,c

def _is_newer(ver_remote: str, ver_local: str) -> bool:
    return _parse_semver(ver_remote) > _parse_semver(ver_local)

def _http_json(url: str) -> dict:
    req = request.Request(url, headers={
        "Accept": "application/vnd.github+json",
        "User-Agent": "autoclicker-updater",
    })
    with request.urlopen(req, timeout=HTTP_TIMEOUT) as resp:
        data = resp.read()
        return json.loads(data.decode("utf-8", errors="replace"))

def _download_file(url: str, dst: Path):
    req = request.Request(url, headers={
        "Accept": "application/octet-stream",
        "User-Agent": "autoclicker-updater",
    })
    with request.urlopen(req, timeout=HTTP_TIMEOUT) as resp, open(dst, "wb") as f:
        shutil.copyfileobj(resp, f)

def _get_latest_release(repo: str) -> Optional[dict]:
    try:
        data = _http_json(f"https://api.github.com/repos/{repo}/releases/latest")
        return data
    except urlerror.HTTPError as e:
        print(f"[update] HTTP error: {e}")
    except Exception as e:
        print(f"[update] Ошибка сети: {e}")
    return None

def _pick_exe_asset(assets: List[dict]) -> Optional[dict]:
    # если задано точное имя — ищем его
    if ASSET_EXE_NAME:
        for a in assets:
            if str(a.get("name","")).lower() == ASSET_EXE_NAME.lower():
                return a
    # иначе — берем первый .exe
    for a in assets:
        name = str(a.get("name","")).lower()
        if name.endswith(".exe"):
            return a
    return None

def _current_executable_path() -> Optional[Path]:
    """
    Возвращает путь к .exe если программа запущена из PyInstaller.
    Для .py — None (обновлять нечего).
    """
    if getattr(sys, "frozen", False):
        return Path(sys.executable)
    return None

def _write_update_batch(old_exe: Path, new_exe: Path) -> Path:
    """
    Создает .bat, который после завершения текущего процесса:
      - заменит старый exe новым
      - запустит обновленный exe
      - удалит себя
    """
    bat_path = Path(tempfile.gettempdir()) / f"autoclicker_upd_{int(time.time())}.bat"
    oldq = str(old_exe)
    newq = str(new_exe)
    bat = f"""@echo off
setlocal enableextensions
echo Updating...
REM Ждём, пока процесс отпустит файл
ping 127.0.0.1 -n 2 >nul

REM Переименование старого в .old (на всякий случай)
if exist "{oldq}" (
  move /Y "{oldq}" "{oldq}.old" >nul
)

REM Копируем новый на место
copy /Y "{newq}" "{oldq}" >nul

REM Запуск обновлённой версии
start "" "{oldq}"

REM Удаляем временный новый файл и .old
del /F /Q "{newq}" >nul
if exist "{oldq}.old" del /F /Q "{oldq}.old" >nul

REM Удаляем сам батник
del "%~f0"
"""
    bat_path.write_text(bat, encoding="utf-8", newline="\r\n")
    return bat_path

def run_update_from_github():
    """
    Основной сценарий обновления:
      - работает ТОЛЬКО для .exe (PyInstaller)
      - тянет releases/latest, сверяет версию, скачивает .exe-актив
      - создаёт .bat и завершает текущий процесс (батник делает замену и перезапуск)
    """
    exe_path = _current_executable_path()
    if not exe_path:
        print("[update] Обновление поддерживается только для .exe сборки (PyInstaller).")
        return

    if GITHUB_REPO == "owner/repo":
        print("[update] Сначала укажите ваш репозиторий в переменной GITHUB_REPO (формат owner/repo).")
        return

    rel = _get_latest_release(GITHUB_REPO)
    if not rel:
        print("[update] Не удалось получить информацию о релизе.")
        return

    tag = str(rel.get("tag_name","")).strip()
    if not tag:
        print("[update] В релизе нет tag_name.")
        return

    if not _is_newer(tag, CURRENT_VERSION):
        print(f"[update] Актуальная версия уже установлена ({CURRENT_VERSION}). Последний релиз: {tag}.")
        return

    assets = rel.get("assets", [])
    asset = _pick_exe_asset(assets)
    if not asset:
        print("[update] Не найден .exe среди ассетов последнего релиза.")
        return

    url = asset.get("browser_download_url")
    name = asset.get("name","autoclicker_update.exe")
    if not url:
        print("[update] У ассета нет browser_download_url.")
        return

    # Скачиваем во временный файл НЕ в нашу рабочую TEMP-папку
    dst = Path(tempfile.gettempdir()) / f"{int(time.time())}_{name}"
    print(f"[update] Скачиваю {name} …")
    try:
        _download_file(url, dst)
    except Exception as e:
        print(f"[update] Ошибка скачивания: {e}")
        if dst.exists():
            try: dst.unlink()
            except Exception: pass
        return
    print(f"[update] Загружено: {dst}")

    # Готовим батник
    bat = _write_update_batch(exe_path, dst)
    print(f"[update] Подготовлен скрипт обновления: {bat}")

    # Сигналим очистке TEMP, что мы обновляемся — не удалять рабочую папку
    global _SKIP_TEMP_CLEANUP
    _SKIP_TEMP_CLEANUP = True

    # Запускаем батник и выходим
    print("[update] Перезапуск для завершения обновления…")
    try:
        subprocess.Popen(['cmd', '/c', str(bat)], close_fds=True, creationflags=subprocess.DETACHED_PROCESS | subprocess.CREATE_NEW_PROCESS_GROUP)
    except Exception as e:
        print(f"[update] Не удалось запустить обновление: {e}")
        _SKIP_TEMP_CLEANUP = False
        return

    # Корректно завершаем текущий процесс
    try:
        _close_logging_handlers()
    except Exception:
        pass
    sys.exit(0)

# ---------- Промпты/меню ----------
def prompt_float(name: str, current: float, min_val: Optional[float], max_val: Optional[float]) -> float:
    while True:
        raw = input(f"{name} [{current}]: ").strip()
        if raw == "":
            return current
        try:
            v = float(raw.replace(",", "."))
            if (min_val is not None and v < min_val) or (max_val is not None and v > max_val):
                rng = []
                if min_val is not None: rng.append(f">={min_val}")
                if max_val is not None: rng.append(f"<={max_val}")
                print("  Неверное значение. Требуется: " + " и ".join(rng))
                continue
            return v
        except ValueError:
            print("  Введите число или оставьте пустым, чтобы сохранить текущее.")

def prompt_bool(name: str, current: bool) -> bool:
    while True:
        raw = input(f"{name} [{'y' if current else 'n'}] (y/n): ").strip().lower()
        if raw == "": return current
        if raw in ("y","yes","д","да"): return True
        if raw in ("n","no","н","нет"): return False
        print("  Введите y/n.")

def prompt_int(name: str, current: int, min_val: Optional[int], max_val: Optional[int]) -> int:
    while True:
        raw = input(f"{name} [{current}]: ").strip()
        if raw == "":
            return current
        try:
            v = int(raw)
            if (min_val is not None and v < min_val) or (max_val is not None and v > max_val):
                rng = []
                if min_val is not None: rng.append(f">={min_val}")
                if max_val is not None: rng.append(f"<={max_val}")
                print("  Неверное значение. Требуется: " + " и ".join(rng))
                continue
            return v
        except ValueError:
            print("  Введите целое число или оставьте пустым.")

def prompt_str(name: str, current: str) -> str:
    raw = input(f"{name} [{current}]: ").strip()
    return current if raw == "" else raw

def show_settings(cfg: Dict[str, Any]) -> Dict[str, Any]:
    print("\n--- Текущие настройки ---")
    for k in DEFAULT_CONFIG.keys():
        print(f"{k}: {cfg[k]}")
    print("-------------------------")
    print("Введите новые значения или оставьте пустым, чтобы сохранить текущее.")
    new_cfg = cfg.copy()

    new_cfg["match_threshold"]          = prompt_float("match_threshold (0..1)", cfg["match_threshold"], 0.0, 1.0)
    new_cfg["search_timeout"]           = prompt_float("search_timeout (сек)",    cfg["search_timeout"], 0.0, None)
    new_cfg["search_interval"]          = prompt_float("search_interval (сек)",   cfg["search_interval"], 0.0, None)

    new_cfg["roi_dynamic"]              = prompt_bool("roi_dynamic (динамический ROI вокруг mouse)", cfg.get("roi_dynamic", True))
    new_cfg["roi_margin"]               = prompt_int("roi_margin (пиксели)", cfg.get("roi_margin", 50), 0, None)

    new_cfg["not_enabled"]              = prompt_bool("not_enabled (фон. монитор NOT)", cfg.get("not_enabled", True))
    new_cfg["not_threshold"]            = prompt_float("not_threshold (0..1)", cfg.get("not_threshold", new_cfg["match_threshold"]), 0.0, 1.0)
    new_cfg["not_consecutive_frames"]   = int(prompt_int("not_consecutive_frames (≥1)", cfg.get("not_consecutive_frames", 3), 1, None))
    new_cfg["not_search_interval"]      = prompt_float("not_search_interval (сек)", cfg.get("not_search_interval", 0.08), 0.0, None)
    new_cfg["not_cooldown_sec"]         = prompt_float("not_cooldown_sec (сек)",    cfg.get("not_cooldown_sec", 2.0), 0.0, None)

    new_cfg["delay_after_single_click"] = prompt_float("delay_after_single_click (сек)", cfg["delay_after_single_click"], 0.0, None)
    new_cfg["click_delay_between"]      = prompt_float("click_delay_between (сек)",      cfg["click_delay_between"], 0.0, None)

    while True:
        mode = prompt_str("console_mode (dev/guide)", cfg.get("console_mode", "dev")).strip().lower()
        if mode in ("dev","guide"):
            new_cfg["console_mode"] = mode
            break
        print("  Допустимые значения: dev или guide")

    new_cfg["enable_logging"]           = prompt_bool("enable_logging", cfg["enable_logging"])
    lf = prompt_str("log_file (имя файла, будет в TEMP)", Path(cfg["log_file"]).name)
    new_cfg["log_file"] = str((TEMP_BASE / lf).resolve())
    level = prompt_str("log_level (INFO/DEBUG)", cfg["log_level"]).upper()
    new_cfg["log_level"]                = "DEBUG" if level == "DEBUG" else "INFO"

    return new_cfg

# ---------- Меню ----------
def menu():
    cfg = load_config()
    setup_logging(cfg)
    print(f"\nВерсия приложения: {CURRENT_VERSION}")
    while True:
        print("\n=== Меню ===")
        print("1. Основной цикл (mouse → ROI → krk → клики)")
        print("2. Выбор области ROI (используется ТОЛЬКО если roi_dynamic=False)")
        print("3. Выход")
        print("4. Настройки")
        print("5. Тест поиска/шаблонов (mouse / KRK+NOT)")
        print("6. Проверить и обновить с GitHub")
        choice = input("Ваш выбор (1/2/3/4/5/6): ").strip()

        if choice == "1":
            run_main_loop(cfg)
        elif choice == "2":
            grabber = ScreenGrabber(cfg)
            try:
                winname = "Select ROI — Enter/Space для подтверждения, ESC — отмена"
                img = grabber.shot_full_bgr()
                cv2.namedWindow(winname, cv2.WINDOW_NORMAL)
                cv2.imshow(winname, img)
                roi = cv2.selectROI(winname, img, showCrosshair=True, fromCenter=False)
                cv2.destroyWindow(winname)
                l, t, w, h = map(int, roi)
                if w == 0 or h == 0:
                    raise RuntimeError("ROI не выбрана.")
                save_roi(ROI_FILE, (l, t, w, h))
                print(f"[roi] сохранён в {ROI_FILE}: left={l}, top={t}, w={w}, h={h}")
            except Exception as e:
                print("Ошибка выбора ROI:", e)
                LOGGER.error(f"ROI selection error: {e}")
            finally:
                grabber.close()
        elif choice == "3":
            print("Выход.")
            LOGGER.info("Exit selected from menu.")
            return
        elif choice == "4":
            new_cfg = show_settings(cfg)
            save_config(new_cfg)
            cfg = new_cfg
            setup_logging(cfg)
        elif choice == "5":
            test_templates(cfg)
        elif choice == "6":
            run_update_from_github()
        else:
            print("Неверный выбор. Введите 1, 2, 3, 4, 5 или 6.")

# ---------- Точка входа ----------
if __name__ == "__main__":
    try:
        menu()
    except KeyboardInterrupt:
        print("\nЗавершение по Ctrl+C.")
        sys.exit(0)
