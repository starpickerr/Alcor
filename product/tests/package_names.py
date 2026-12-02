import json
from pathlib import Path

PUBLIC_NAMES = json.loads((Path(__file__).resolve().parents[2] / 'packages/dsh-alcor-organizer/src/package-names.json').read_text())
