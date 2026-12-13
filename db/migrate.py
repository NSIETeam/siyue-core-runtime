"""独立迁移入口（不装包也能跑）。

    python3 db/migrate.py status
    python3 db/migrate.py up

真正的逻辑在 src/siyue/migrate.py，这里只做路径转发，避免两份实现漂移。
"""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from siyue.migrate import main  # noqa: E402

if __name__ == "__main__":
    sys.exit(main())
