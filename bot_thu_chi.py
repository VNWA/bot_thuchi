#!/usr/bin/env python3
"""
Bot thu chi: phien ghi so, start/close, giao dich +/-/u+/u-.
Chay rieng: python bot_thu_chi.py
"""

import asyncio
import logging
import os

from bot_common import build_application_thu_chi, init_database, purge_closed_sessions_loop


async def post_init(_application):
    asyncio.create_task(purge_closed_sessions_loop())


def main():
    logging.basicConfig(format="%(asctime)s %(levelname)s %(name)s: %(message)s", level=logging.INFO)
    init_database()
    token = os.getenv("BOT_THU_CHI_TOKEN", "").strip()
    if not token:
        raise SystemExit("Thieu BOT_THU_CHI_TOKEN trong .env")
    app = build_application_thu_chi(token, post_init=post_init)
    print("🚀 Bot thu chi dang chay...")
    app.run_polling(drop_pending_updates=True)


if __name__ == "__main__":
    main()
