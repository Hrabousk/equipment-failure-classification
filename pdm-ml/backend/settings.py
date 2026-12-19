from zoneinfo import ZoneInfo
import os


BASE_DIR = os.path.dirname(os.path.abspath(__file__))


DATABASE_URL = os.getenv("DATABASE_URL", "postgresql://pdm:pdm@localhost:5434/pdm")
GRAFANA_PUBLIC_URL = os.getenv("GRAFANA_PUBLIC_URL", "")
APP_TZ = ZoneInfo(os.getenv("APP_TZ", "Europe/Minsk"))


DEMO_MODE = os.getenv('DEMO_MODE', 'false').lower() == 'true'
SIMULATED_IDS = [int(x) for x in os.getenv('SIMULATED_EQUIPMENT_IDS', '1,2,3').split(',') if x.strip()]
