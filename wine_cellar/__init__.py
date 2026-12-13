"""Климат-контроль винного погреба на контроллере Wiren Board."""
import os

VERSION = "1.0.0"
# Папка с настройками и состоянием. Установщик кладёт туда и саму программу.
DATA_DIR = os.environ.get("WINE_CELLAR_DIR", "/mnt/data/wb-winecellar")


def data_file(name, env=None):
    """Путь к файлу в папке данных; переменная окружения env, если задана, важнее."""
    return (env and os.environ.get(env)) or os.path.join(DATA_DIR, name)
