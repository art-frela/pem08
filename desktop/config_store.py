"""
Хранение настроек приложения: ~/.competitormonitor/config.json
"""
import json
import logging
from pathlib import Path

CONFIG_DIR = Path.home() / ".competitormonitor"
CONFIG_FILE = CONFIG_DIR / "config.json"

DEFAULTS = {
    "backend_url": "http://localhost:8000",
}

logger = logging.getLogger("competitor_monitor.desktop.config")


def load_config() -> dict:
    """Прочитать настройки; при первом запуске создать каталог и файл с дефолтами"""
    if not CONFIG_FILE.exists():
        save_config(DEFAULTS)
        return dict(DEFAULTS)
    try:
        with open(CONFIG_FILE, "r", encoding="utf-8") as f:
            data = json.load(f)
    except (json.JSONDecodeError, OSError) as e:
        logger.warning("config.json повреждён (%s), сброшен к дефолтам", e)
        save_config(DEFAULTS)
        return dict(DEFAULTS)
    
    config = dict(DEFAULTS)
    config.update(data)
    return config


def save_config(config: dict) -> None:
    """Сохранить настройки, при необходимости создав каталог"""
    CONFIG_DIR.mkdir(parents=True, exist_ok=True)
    tmp = CONFIG_FILE.with_suffix(".json.tmp")
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(config, f, ensure_ascii=False, indent=2)
    tmp.replace(CONFIG_FILE)
