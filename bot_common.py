"""
Logic dùng chung cho bot thu chi và bot tong ket (handlers, /lenh, router tin nhan).
"""

from __future__ import annotations

import asyncio
import logging
import os
import re

from dotenv import load_dotenv

load_dotenv()

from telegram import ReplyKeyboardMarkup, ReplyKeyboardRemove
from telegram.ext import (
    Application,
    ApplicationBuilder,
    CallbackQueryHandler,
    CommandHandler,
    MessageHandler,
    filters,
)

from database.models import DB, init_db, purge_closed_ledger_sessions_older_than_days, purge_closed_sessions_older_than_days
from handlers.group_ledger import GroupLedger
from handlers.session import Session
from handlers.transaction import Transaction
from handlers.user import User

SUPER_ADMIN = os.getenv("SUPER_ADMIN")
PURGE_CLOSED_DAYS = int(os.getenv("PURGE_CLOSED_DAYS", "3"))
PURGE_INTERVAL_SEC = int(os.getenv("PURGE_INTERVAL_SEC", "3600"))
PURGE_START_DELAY_SEC = int(os.getenv("PURGE_START_DELAY_SEC", "120"))
LEDGER_PURGE_DAYS = int(os.getenv("LEDGER_PURGE_DAYS", "7"))
LEDGER_PURGE_INTERVAL_SEC = int(os.getenv("LEDGER_PURGE_INTERVAL_SEC", "86400"))

logger = logging.getLogger(__name__)

user_handler = User()
session_handler = Session()
ledger_handler = GroupLedger()


def init_database():
    init_db()
    if SUPER_ADMIN and not DB.table("users").where("username", SUPER_ADMIN).exists():
        DB.table("users").insert({"username": SUPER_ADMIN})
        print(f"✅ Added Super Admin: {SUPER_ADMIN}")


async def purge_closed_sessions_loop():
    await asyncio.sleep(PURGE_START_DELAY_SEC)
    next_ledger_at = 0.0
    while True:
        try:
            n_sess, n_tx = await asyncio.to_thread(purge_closed_sessions_older_than_days, PURGE_CLOSED_DAYS)
            if n_sess or n_tx:
                logger.info("DB purge sessions: %s session(s), %s tx row(s)", n_sess, n_tx)
        except Exception:
            logger.exception("DB purge (sessions) failed")

        now = asyncio.get_running_loop().time()
        if now >= next_ledger_at:
            try:
                n_led = await asyncio.to_thread(purge_closed_ledger_sessions_older_than_days, LEDGER_PURGE_DAYS)
                if n_led:
                    logger.info("DB purge ledger: removed %s closed session(s)", n_led)
            except Exception:
                logger.exception("DB purge (ledger) failed")
            next_ledger_at = now + LEDGER_PURGE_INTERVAL_SEC
        await asyncio.sleep(PURGE_INTERVAL_SEC)


async def handle_transaction_message(update, context):
    text = (update.message.text or "").strip()
    m = re.match(r"^(u?[+-])(\d+(?:\.\d+)?)$", text)
    if not m:
        return
    raw_sign = m.group(1).lower()
    number = float(m.group(2))
    currency = "usdt" if raw_sign.startswith("u") else "vnd"
    sign = raw_sign[1:] if currency == "usdt" else raw_sign
    await Transaction().add_manual(update, context, sign, number, currency)


async def lenh_thu_chi(update, _context):
    """Chi text + go lenh nhu cu; khong ReplyKeyboard (lenh_user van dung nut inline)."""
    lines = [
        "🤖 Lệnh bot thu chi",
        "/start, /close, /data",
        "/ckv <x>, /ckr <x>, /ck <x>, /tigia <x>",
        "Giao dịch: +số, -số, u+số, u-số (sau khi /start phiên)",
        "/lenh_user — menu quản lý user (nút chọn trong tin nhắn)",
    ]
    await update.message.reply_text("\n".join(lines), reply_markup=ReplyKeyboardRemove())


async def lenh_tong_ket(update, _context):
    lines = [
        "📊 Lenh bot tong ket",
        "/tongket [ngay] - tong ket ngay (tu luu DB, co the them ghi chu)",
        "/tongket_homqua - tong ket tu 00:00 hom qua den hien tai",
        "/lich_su_tongket [n] - lich su tong ket",
        "/xoa_tongket - chon va xoa lich su tong ket",
        "/phien_hom_nay - danh sach phien trong ngay (VN)",
        "/xoa_phien <id> - xoa phien test",
        "/lenh_user - menu quan ly user",
    ]
    kb = [
        ["/tongket", "/tongket_homqua"],
        ["/phien_hom_nay", "/lich_su_tongket"],
        ["/xoa_tongket", "/xoa_phien"],
        ["/lenh_user"],
    ]
    await update.message.reply_text(
        "\n".join(lines),
        reply_markup=ReplyKeyboardMarkup(kb, resize_keyboard=True, one_time_keyboard=False),
    )


def wire_user_handlers(app: Application, text_handler):
    app.add_handler(CommandHandler(["lenh_user", "lenhuser"], user_handler.show_user_menu))
    app.add_handler(
        CallbackQueryHandler(
            user_handler.handle_menu_callback,
            pattern=r"^um:(add|delete|edit_role|list_users|list_admins|list_supers|close)$",
        )
    )
    app.add_handler(CallbackQueryHandler(user_handler.handle_role_callback, pattern=r"^um:role:(user|admin|super_admin)$"))
    app.add_handler(MessageHandler(filters.TEXT & ~filters.COMMAND, text_handler))


async def handle_text_thu_chi(update, context):
    text = (update.message.text or "").strip()
    if not text:
        return
    if await user_handler.handle_user_input(update, context):
        return

    normalized = text[1:] if text.startswith("/") else text
    parts = normalized.strip().split()
    if not parts:
        return
    context.args = parts[1:]
    command = parts[0].lower()

    if command in ("lenh_user", "lenhuser") and len(parts) == 1:
        await user_handler.show_user_menu(update, context)
        return
    if command == "lenh" and len(parts) == 1:
        await lenh_thu_chi(update, context)
        return
    if command == "start" and len(parts) == 1:
        await session_handler.start(update, context)
        return
    if command == "close" and len(parts) == 1:
        await session_handler.close(update, context)
        return
    if command == "data" and len(parts) == 1:
        await session_handler.data(update, context)
        return
    if command in ("ckv", "ck") and len(parts) >= 2:
        await session_handler.edit_chiet_khau_vao(update, context)
        return
    if command == "ckr" and len(parts) >= 2:
        await session_handler.edit_chiet_khau_ra(update, context)
        return
    if command == "tigia" and len(parts) >= 2:
        await session_handler.edit_ti_gia(update, context)
        return
    await handle_transaction_message(update, context)


async def handle_text_tong_ket(update, context):
    text = (update.message.text or "").strip()
    if not text:
        return
    if await user_handler.handle_user_input(update, context):
        return
    if not text.startswith("/") and await ledger_handler.try_consume_tongket_note(update, context):
        return

    normalized = text[1:] if text.startswith("/") else text
    parts = normalized.strip().split()
    if not parts:
        return
    context.args = parts[1:]
    command = parts[0].lower()

    if command in ("lenh_user", "lenhuser") and len(parts) == 1:
        await user_handler.show_user_menu(update, context)
        return
    if command == "lenh" and len(parts) == 1:
        await lenh_tong_ket(update, context)
        return
    if command == "tongket" and len(parts) <= 2:
        await ledger_handler.tongket(update, context)
        return
    if command in ("tongket_homqua", "tongkethomqua") and len(parts) == 1:
        await ledger_handler.tongket_homqua(update, context)
        return
    if command in ("phien_hom_nay", "phienhomnay") and len(parts) == 1:
        await ledger_handler.phien_hom_nay(update, context)
        return
    if command == "bo_qua_ghi_chu" and len(parts) == 1:
        await ledger_handler.tongket_bo_qua_ghi_chu(update, context)
        return
    if command in ("lich_su_tongket", "lichsutongket") and len(parts) <= 2:
        await ledger_handler.lich_su_tongket(update, context)
        return
    if command in ("xoa_tongket", "xoatongket"):
        await ledger_handler.xoa_tongket(update, context)
        return
    if command in ("xoa_phien", "xoaphien") and len(parts) >= 2:
        await ledger_handler.xoa_phien(update, context)
        return
    await update.message.reply_text("ℹ️ Day la bot tong ket. Xem /lenh.")


def build_application_thu_chi(token: str, post_init=None) -> Application:
    b = (
        ApplicationBuilder()
        .token(token)
        .connect_timeout(30.0)
        .read_timeout(60.0)
        .write_timeout(60.0)
        .pool_timeout(30.0)
    )
    if post_init is not None:
        b = b.post_init(post_init)
    app = b.build()
    app.add_handler(CommandHandler("lenh", lenh_thu_chi))
    app.add_handler(CommandHandler("start", session_handler.start))
    app.add_handler(CommandHandler("close", session_handler.close))
    app.add_handler(CommandHandler("data", session_handler.data))
    app.add_handler(CommandHandler("ckv", session_handler.edit_chiet_khau_vao))
    app.add_handler(CommandHandler("ckr", session_handler.edit_chiet_khau_ra))
    app.add_handler(CommandHandler("ck", session_handler.edit_chiet_khau_vao))
    app.add_handler(CommandHandler("tigia", session_handler.edit_ti_gia))
    wire_user_handlers(app, handle_text_thu_chi)
    return app


def build_application_tong_ket(token: str, post_init=None) -> Application:
    b = (
        ApplicationBuilder()
        .token(token)
        .connect_timeout(30.0)
        .read_timeout(60.0)
        .write_timeout(60.0)
        .pool_timeout(30.0)
    )
    if post_init is not None:
        b = b.post_init(post_init)
    app = b.build()
    app.add_handler(CommandHandler("lenh", lenh_tong_ket))
    app.add_handler(CommandHandler("tongket", ledger_handler.tongket))
    app.add_handler(CommandHandler(["tongket_homqua", "tongkethomqua"], ledger_handler.tongket_homqua))
    app.add_handler(CommandHandler(["phien_hom_nay", "phienhomnay"], ledger_handler.phien_hom_nay))
    app.add_handler(CommandHandler("bo_qua_ghi_chu", ledger_handler.tongket_bo_qua_ghi_chu))
    app.add_handler(CommandHandler(["lich_su_tongket", "lichsutongket"], ledger_handler.lich_su_tongket))
    app.add_handler(CommandHandler(["xoa_tongket", "xoatongket"], ledger_handler.xoa_tongket))
    app.add_handler(CommandHandler(["xoa_phien", "xoaphien"], ledger_handler.xoa_phien))
    app.add_handler(CallbackQueryHandler(ledger_handler.handle_tongket_delete_callback, pattern=r"^tkdel:(page|pick|confirm):"))
    wire_user_handlers(app, handle_text_tong_ket)
    return app
