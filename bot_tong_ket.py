#!/usr/bin/env python3
"""
Bot tong ket: /tongket, lich su, xoa tong ket, phien hom nay, v.v.
Chay rieng: python bot_tong_ket.py
"""

import logging
import os

from bot_common import build_application_tong_ket, init_database


def main():
    logging.basicConfig(format="%(asctime)s %(levelname)s %(name)s: %(message)s", level=logging.INFO)
    init_database()
    token = os.getenv("BOT_TONG_KET_TOKEN", "").strip()
    if not token:
        raise SystemExit("Thieu BOT_TONG_KET_TOKEN trong .env")
    app = build_application_tong_ket(token)
    print("🚀 Bot tong ket dang chay...")
    app.run_polling(drop_pending_updates=True)


if __name__ == "__main__":
    main()
