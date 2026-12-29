from __future__ import annotations

import argparse

from sqlalchemy.orm import Session

from .config import get_settings
from .database import make_engine
from .models import SyncRun
from .sports_sync import run_sync


def main() -> int:
    parser = argparse.ArgumentParser(description="手动同步 SX Bet 未来 36 小时赛程")
    parser.add_argument("sport", choices=("football", "nba"))
    args = parser.parse_args()
    settings = get_settings()
    engine = make_engine(settings)
    try:
        run_id = run_sync(
            engine,
            "sxbet",
            "",
            sport=args.sport,
            sx_api_base_url=settings.sx_api_base_url,
            default_base_token=settings.sx_default_base_token,
        )
        with Session(engine) as db:
            run = db.get(SyncRun, run_id)
            print(f"同步运行 {run_id}: {run.status}; 记录数 {run.items_upserted}; 错误 {run.error_code or '无'}")
            return 0 if run.status == "succeeded" else 1
    finally:
        engine.dispose()


if __name__ == "__main__":
    raise SystemExit(main())
