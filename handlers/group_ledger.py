"""
Phiên ghi sổ trong nhóm: +/-/u+/u- với cập nhật tổng O(1) (ledger_totals).
"""

from __future__ import annotations

import asyncio
import json
import os
import re
import time
from datetime import datetime, timedelta, timezone
from typing import Any
from zoneinfo import ZoneInfo

from psycopg2 import errors as pg_errors
from telegram import InlineKeyboardButton, InlineKeyboardMarkup, Update
from telegram.constants import ParseMode
from telegram.ext import ContextTypes

from database.models import (
    DB,
    bank_daily_global_summary,
    bank_range_global_summary,
    bank_sessions_closed_in_range_detail,
    bank_sessions_closed_on_day_detail,
    bank_sessions_today_global,
    ledger_apply_entries_atomic,
    ledger_close_session,
    ledger_daily_global_summary,
    ledger_range_global_summary,
    ledger_delete_session_by_id,
    ledger_delete_tongket_history_by_id,
    ledger_ensure_source_chat_meta,
    ledger_get_open_session_row,
    ledger_insert_tongket_history,
    ledger_update_tongket_history_note,
    ledger_list_open_sessions_global,
    ledger_sessions_closed_on_day_detail,
    ledger_sessions_closed_in_range_detail,
    ledger_sessions_today_global,
    ledger_tongket_history_list,
    ledger_tongket_history_page,
    ledger_open_session,
    ledger_reopen_latest_closed_session,
    ledger_set_ckv_for_open_session,
)
from utils import auth_required, is_env_super_admin, is_super_admin

DEFAULT_LEDGER_CKV = float(os.getenv("LEDGER_DEFAULT_CKV", "0") or "0")
SUMMARY_CHAT_ENV = os.getenv("LEDGER_SUMMARY_CHAT_ID", "").strip()
VN_TZ = ZoneInfo("Asia/Ho_Chi_Minh")
TONGKET_NOTE_TTL_SEC = float(os.getenv("TONGKET_NOTE_TTL_SEC", "180") or "180")
TONGKET_NOTE_MAX_LEN = int(os.getenv("TONGKET_NOTE_MAX_LEN", "1500") or "1500")

_LINE_RE_U = re.compile(r"^\s*(u)\s*([+-])\s*([\d\s.,]+)\s*$", re.IGNORECASE)
_LINE_RE_VND = re.compile(r"^\s*([+-])\s*([\d\s.,]+)\s*$")


def parse_decimal_amount(num_raw: str) -> float:
    s = re.sub(r"\s+", "", num_raw.strip())
    if not s or not re.fullmatch(r"[\d.,]+", s):
        raise ValueError("invalid")
    if "," in s and "." in s:
        if s.rfind(",") > s.rfind("."):
            s = s.replace(".", "").replace(",", ".")
        else:
            s = s.replace(",", "")
    elif s.count(",") == 1:
        a, b = s.split(",")
        s = (a.replace(".", "") + "." + b) if (len(b) <= 2 and b.isdigit()) else s.replace(",", "")
    elif "." in s:
        p = s.split(".")
        s = (p[0].replace(",", "") + "." + p[1]) if (len(p) == 2 and len(p[1]) <= 2 and p[1].isdigit()) else s.replace(".", "")
    return float(s)


def parse_ledger_message_lines(text: str) -> tuple[list[tuple[str, str, float]], list[str]] | tuple[None, None]:
    lines = [ln.strip() for ln in text.splitlines() if ln.strip()]
    if not lines:
        return None, None
    items: list[tuple[str, str, float]] = []
    errors: list[str] = []
    for ln in lines:
        m = _LINE_RE_U.match(ln)
        if m:
            typ = "u_plus" if m.group(2) == "+" else "u_minus"
            try:
                amt = parse_decimal_amount(m.group(3))
                if amt <= 0:
                    raise ValueError("non-positive")
                items.append((typ, ln, amt))
            except ValueError:
                errors.append(ln)
            continue
        m2 = _LINE_RE_VND.match(ln)
        if m2:
            typ = "plus" if m2.group(1) == "+" else "minus"
            try:
                amt = parse_decimal_amount(m2.group(2))
                if amt <= 0:
                    raise ValueError("non-positive")
                items.append((typ, ln, amt))
            except ValueError:
                errors.append(ln)
            continue
        errors.append(ln)
    if errors:
        return [], errors
    return items, []


def _fmt_vnd(v: float) -> str:
    return f"{v:,.0f} ₫"


def _fmt_phien_hom_nay_totals(r: dict[str, Any]) -> str:
    """Tổng vào chưa CK, sau CK, phần nhận (CK) — dùng cho /phien_hom_nay."""
    raw = float(r.get("doanh_thu_chua_ck") or 0)
    after = float(r.get("doanh_thu_sau_ck") or 0)
    ckv = float(r.get("ckv_percent") or 0)
    fee = raw - after
    return (
        f"\n  💰 Tổng vào (chưa CK): `{_fmt_vnd(raw)}`\n"
        f"  📊 Tổng vào sau chiết khấu: `{_fmt_vnd(after)}`\n"
        f"  🏦 Phần nhận (tổng vào − sau CK): `{_fmt_vnd(fee)}` · CKV `{ckv:.2f}%`"
    )


def _fmt_vn_dt(dt: Any) -> str:
    if not dt:
        return "—"
    if getattr(dt, "tzinfo", None) is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(VN_TZ).strftime("%d/%m %H:%M")


def _session_sort_ts(row: dict[str, Any]) -> float:
    """Sort key an toan: ledger/bank tra ve datetime naive hoac aware khac nhau."""
    dt = row.get("closed_at") or row.get("opened_at")
    if not dt:
        return -1e18
    if getattr(dt, "tzinfo", None) is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt.timestamp()


def _per_group_for_history(rows: list[dict]) -> list[dict]:
    out: list[dict] = []
    for r in rows:
        out.append(
            {
                "chat_id": int(r["chat_id"]),
                "source_group_code": r.get("source_group_code"),
                "source_chat_title": r.get("source_chat_title"),
                "sessions_count": int(r.get("sessions_count") or 0),
                "total_plus": float(r.get("total_plus") or 0),
                "total_minus": float(r.get("total_minus") or 0),
                "total_u_plus": float(r.get("total_u_plus") or 0),
                "total_u_minus": float(r.get("total_u_minus") or 0),
                "entry_count": int(r.get("entry_count") or 0),
                "fee_received": float(r.get("fee_received") or 0),
                "avg_ckv_percent": float(r.get("avg_ckv_percent") or 0),
            }
        )
    return out


def _sessions_for_history(rows: list[dict]) -> list[dict]:
    out: list[dict] = []
    for r in rows:
        o = r.get("opened_at")
        c = r.get("closed_at")
        out.append(
            {
                "session_id": int(r["session_id"]),
                "chat_id": int(r["chat_id"]),
                "source_group_code": r.get("source_group_code"),
                "source_chat_title": r.get("source_chat_title"),
                "ckv_percent": float(r.get("ckv_percent") or 0),
                "opened_at": o.isoformat() if o else None,
                "closed_at": c.isoformat() if c else None,
                "total_plus": float(r.get("total_plus") or 0),
                "total_minus": float(r.get("total_minus") or 0),
                "total_u_plus": float(r.get("total_u_plus") or 0),
                "total_u_minus": float(r.get("total_u_minus") or 0),
                "entry_count": int(r.get("entry_count") or 0),
            }
        )
    return out


def _totals_for_history(total: dict) -> dict:
    tp = float(total["total_plus"])
    fee = float(total["fee_received"])
    return {
        "total_plus": tp,
        "total_minus": float(total["total_minus"]),
        "total_u_plus": float(total["total_u_plus"]),
        "total_u_minus": float(total["total_u_minus"]),
        "entry_count": int(total["entry_count"]),
        "fee_received": fee,
        "total_after_ck": tp - fee,
    }


def _merge_daily_rows(ledger_rows: list[dict], bank_rows: list[dict]) -> list[dict]:
    merged: dict[int, dict] = {}
    for src in ledger_rows + bank_rows:
        chat_id = int(src.get("chat_id"))
        if chat_id not in merged:
            merged[chat_id] = {
                "chat_id": chat_id,
                "source_chat_title": src.get("source_chat_title"),
                "source_group_code": src.get("source_group_code"),
                "sessions_count": 0,
                "total_plus": 0.0,
                "total_minus": 0.0,
                "total_u_plus": 0.0,
                "total_u_minus": 0.0,
                "entry_count": 0,
                "fee_received": 0.0,
                "_ckv_weighted_sum": 0.0,
            }
        d = merged[chat_id]
        d["sessions_count"] += int(src.get("sessions_count") or 0)
        d["total_plus"] += float(src.get("total_plus") or 0)
        d["total_minus"] += float(src.get("total_minus") or 0)
        d["total_u_plus"] += float(src.get("total_u_plus") or 0)
        d["total_u_minus"] += float(src.get("total_u_minus") or 0)
        d["entry_count"] += int(src.get("entry_count") or 0)
        d["fee_received"] += float(src.get("fee_received") or 0)
        d["_ckv_weighted_sum"] += float(src.get("avg_ckv_percent") or 0) * int(src.get("sessions_count") or 0)
    out = []
    for d in merged.values():
        cnt = d["sessions_count"] or 1
        d["avg_ckv_percent"] = d["_ckv_weighted_sum"] / cnt
        d.pop("_ckv_weighted_sum", None)
        out.append(d)
    out.sort(key=lambda x: str(x.get("source_chat_title") or ""))
    return out


def format_ledger_summary(row: dict[str, Any], *, closed: bool = False) -> str:
    tp = float(row.get("total_plus") or 0)
    tm = float(row.get("total_minus") or 0)
    up = float(row.get("total_u_plus") or 0)
    um = float(row.get("total_u_minus") or 0)
    ec = int(row.get("entry_count") or 0)
    ckv = float(row.get("ckv_percent") or 0)
    net = tp * (100.0 - ckv) / 100.0
    fee = tp - net
    status = "đã đóng" if closed else "đang mở"
    return (
        f"📒 *Phiên ghi sổ* ({status})\n"
        f"🆔 Phiên: `{row.get('id')}`\n"
        f"➕ Tổng vào: `{_fmt_vnd(tp)}`\n"
        f"➖ Tổng ra: `{_fmt_vnd(tm)}`\n"
        f"📊 Chênh VND: `{_fmt_vnd(tp - tm)}`\n"
        f"💱 Sau CKV `{ckv:.2f}%`: `{_fmt_vnd(net)}`\n"
        f"🧾 Phí nhận: `{_fmt_vnd(fee)}`\n"
        f"💵 U+: `{up:,.2f}` | 💸 U-: `{um:,.2f}` | Chênh U: `{(up - um):,.2f}`\n"
        f"🔢 Số dòng: `{ec}`"
    )


def format_group_close_notify(row: dict[str, Any]) -> str:
    code = (row.get("source_group_code") or "").strip()
    name = row.get("source_chat_title") or f"chat:{row.get('chat_id')}"
    title = f"[{code}] {name}" if code else name
    tp = float(row.get("total_plus") or 0)
    ckv = float(row.get("ckv_percent") or 0)
    net = tp * (100.0 - ckv) / 100.0
    fee = tp - net
    return (
        f"📣 *Đóng phiên nhóm*\n"
        f"• Nhóm: *{title}*\n"
        f"• Tổng vào: `{_fmt_vnd(tp)}`\n"
        f"• Sau chiết khấu: `{_fmt_vnd(net)}` (CKV: `{ckv:.2f}%`)\n"
        f"• Khoản phí nhận: `{_fmt_vnd(fee)}`\n"
        f"• Chênh VND (+ − -): `{_fmt_vnd(tp - float(row.get('total_minus') or 0))}`\n"
        f"• U+ / U-: `{float(row.get('total_u_plus') or 0):,.2f}` / `{float(row.get('total_u_minus') or 0):,.2f}`"
    )


TONGKET_PENDING_KEY = "tongket_note_pending"
TONGKET_DELETE_PAGE_SIZE = 6


def _reply_kwargs(reply_to_message_id: int | None) -> dict[str, Any]:
    if reply_to_message_id:
        return {"reply_to_message_id": int(reply_to_message_id)}
    return {}


class GroupLedger:
    @staticmethod
    def _tongket_delete_label(h: dict) -> str:
        day_d = h.get("day_ymd")
        day_s = str(day_d) if day_d is not None else "?"
        at = h.get("summary_at")
        at_s = _fmt_vn_dt(at) if at else "—"
        who = h.get("issued_by_username") or "?"
        return f"#{h.get('id')} · {day_s} · {at_s} · @{who}"

    async def _render_tongket_delete_page(
        self,
        *,
        offset: int,
    ) -> tuple[str, InlineKeyboardMarkup]:
        offset = max(0, int(offset))
        rows = await asyncio.to_thread(
            ledger_tongket_history_page,
            TONGKET_DELETE_PAGE_SIZE + 1,
            offset,
        )
        has_next = len(rows) > TONGKET_DELETE_PAGE_SIZE
        rows = rows[:TONGKET_DELETE_PAGE_SIZE]
        if not rows:
            return (
                "📭 Không có lịch sử tổng kết để xóa.",
                InlineKeyboardMarkup([]),
            )

        keyboard: list[list[InlineKeyboardButton]] = []
        for h in rows:
            hid = int(h.get("id"))
            keyboard.append(
                [
                    InlineKeyboardButton(
                        self._tongket_delete_label(h),
                        callback_data=f"tkdel:pick:{hid}:{offset}",
                    )
                ]
            )

        nav: list[InlineKeyboardButton] = []
        if offset > 0:
            prev_offset = max(0, offset - TONGKET_DELETE_PAGE_SIZE)
            nav.append(InlineKeyboardButton("⬅️ Trước", callback_data=f"tkdel:page:{prev_offset}"))
        if has_next:
            next_offset = offset + TONGKET_DELETE_PAGE_SIZE
            nav.append(InlineKeyboardButton("Tiếp ➡️", callback_data=f"tkdel:page:{next_offset}"))
        if nav:
            keyboard.append(nav)

        text = (
            "🗑️ Chọn tổng kết cần xóa:\n"
            "(Bấm vào 1 dòng để xác nhận xóa)"
        )
        return text, InlineKeyboardMarkup(keyboard)

    async def _show_tongket_delete_page_message(self, message, offset: int):
        text, markup = await self._render_tongket_delete_page(offset=offset)
        await message.reply_text(text, reply_markup=markup)

    @staticmethod
    def _admin_ok(username: str | None) -> bool:
        return bool(username and is_super_admin(username))

    @staticmethod
    async def _ensure_user(update: Update):
        user = update.effective_user
        if not user or not user.username:
            return None
        return DB.table("users").where("username", user.username).first()

    @staticmethod
    async def _notify_summary_group(context: ContextTypes.DEFAULT_TYPE, _source_chat_id: int, row: dict[str, Any]):
        if not SUMMARY_CHAT_ENV:
            return
        try:
            summary_chat_id = int(SUMMARY_CHAT_ENV)
        except ValueError:
            return
        try:
            await context.bot.send_message(
                chat_id=summary_chat_id,
                text=format_group_close_notify(row),
                parse_mode=ParseMode.MARKDOWN,
            )
        except Exception:
            pass

    @auth_required
    async def phien_mo(self, update: Update, context: ContextTypes.DEFAULT_TYPE):
        if not self._admin_ok(update.effective_user.username):
            return await update.message.reply_text("❌ Chỉ admin bot mới được mở phiên sổ.")
        chat = update.effective_chat
        if chat.type not in ("group", "supergroup"):
            return await update.message.reply_text("⚠️ Lệnh chỉ dùng trong nhóm.")
        if not await self._require_thu_chi_group(update):
            return
        db_user = await self._ensure_user(update)
        if not db_user:
            return await update.message.reply_text("⚠️ Bạn chưa có trong hệ thống.")

        ckv = DEFAULT_LEDGER_CKV
        if context.args:
            try:
                ckv = float(context.args[0].replace("%", ""))
            except ValueError:
                return await update.message.reply_text("⚠️ CKV không hợp lệ. Ví dụ: /phien_mo 1.6")
        if ckv < 0 or ckv > 100:
            return await update.message.reply_text("⚠️ CKV phải trong khoảng 0..100.")

        title = (chat.title or "").strip() or f"chat:{chat.id}"
        await asyncio.to_thread(ledger_ensure_source_chat_meta, chat.id, title)
        try:
            sid = await asyncio.to_thread(ledger_open_session, chat.id, db_user["id"], title, ckv)
        except pg_errors.UniqueViolation:
            return await update.message.reply_text("⚠️ Nhóm đã có phiên sổ đang mở.")

        await update.message.reply_text(
            f"✅ Đã mở *phiên ghi sổ* #{sid} (CKV `{ckv:.2f}%`).\n\n"
            "Ghi theo dòng: `+số`, `-số`, `u+số`, `u-số`.\n"
            "Xem: `/phien_xem` | Đóng: `/phien_dong` | Mở lại phiên gần nhất: `/phien_mo_lai`.",
            parse_mode=ParseMode.MARKDOWN,
        )

    @auth_required
    async def phien_mo_lai(self, update: Update, context: ContextTypes.DEFAULT_TYPE):
        if not self._admin_ok(update.effective_user.username):
            return await update.message.reply_text("❌ Chỉ admin bot mới được mở lại phiên.")
        if not await self._require_thu_chi_group(update):
            return
        chat = update.effective_chat
        row = await asyncio.to_thread(ledger_reopen_latest_closed_session, chat.id)
        if not row:
            return await update.message.reply_text("⚠️ Không có phiên đã đóng để mở lại, hoặc đang có phiên mở.")
        await update.message.reply_text(
            f"✅ Đã mở lại phiên gần nhất: #{row['id']}.\nTiếp tục gửi `+/-/u+/u-` như bình thường."
        )

    @auth_required
    async def phien_dong(self, update: Update, context: ContextTypes.DEFAULT_TYPE):
        if not self._admin_ok(update.effective_user.username):
            return await update.message.reply_text("❌ Chỉ admin bot mới được đóng phiên sổ.")
        if not await self._require_thu_chi_group(update):
            return
        chat = update.effective_chat
        row = await asyncio.to_thread(ledger_get_open_session_row, chat.id)
        if not row:
            return await update.message.reply_text("⚠️ Không có phiên sổ đang mở.")
        ok = await asyncio.to_thread(ledger_close_session, chat.id)
        if not ok:
            return await update.message.reply_text("⚠️ Không đóng được phiên.")
        await update.message.reply_text("✅ Đã đóng phiên.\n\n" + format_ledger_summary(row, closed=True), parse_mode=ParseMode.MARKDOWN)
        await self._notify_summary_group(context, chat.id, row)

    @auth_required
    async def phien_xem(self, update: Update, context: ContextTypes.DEFAULT_TYPE):
        if not await self._require_thu_chi_group(update):
            return
        row = await asyncio.to_thread(ledger_get_open_session_row, update.effective_chat.id)
        if not row:
            return await update.message.reply_text("📭 Nhóm không có phiên sổ đang mở.")
        await update.message.reply_text(format_ledger_summary(row), parse_mode=ParseMode.MARKDOWN)

    @auth_required
    async def set_ckv_phien(self, update: Update, context: ContextTypes.DEFAULT_TYPE):
        if not self._admin_ok(update.effective_user.username):
            return await update.message.reply_text("❌ Chỉ admin bot mới được chỉnh CKV phiên.")
        if not await self._require_thu_chi_group(update):
            return
        if not context.args:
            return await update.message.reply_text("⚠️ Cú pháp: /set_ckv_phien <percent>")
        try:
            ckv = float(context.args[0].replace("%", ""))
        except ValueError:
            return await update.message.reply_text("⚠️ CKV không hợp lệ.")
        if ckv < 0 or ckv > 100:
            return await update.message.reply_text("⚠️ CKV phải trong khoảng 0..100.")
        ok = await asyncio.to_thread(ledger_set_ckv_for_open_session, update.effective_chat.id, ckv)
        if not ok:
            return await update.message.reply_text("⚠️ Không có phiên mở để cập nhật CKV.")
        await update.message.reply_text(f"✅ CKV phiên hiện tại: {ckv:.2f}%")

    @staticmethod
    def _super_admin_ok(username: str | None) -> bool:
        if not username:
            return False
        if is_env_super_admin(username):
            return True
        return DB.table("super_admins").where("username", username).exists()

    async def _require_thu_chi_group(self, update: Update) -> bool:
        chat = update.effective_chat
        if chat.type not in ("group", "supergroup"):
            await update.message.reply_text("⚠️ Lệnh chỉ dùng trong nhóm.")
            return False
        return True

    @auth_required
    async def ds_phien_mo(self, update: Update, context: ContextTypes.DEFAULT_TYPE):
        if not self._super_admin_ok(update.effective_user.username):
            return await update.message.reply_text("❌ Chỉ super admin.")
        rows = await asyncio.to_thread(ledger_list_open_sessions_global, None)
        if not rows:
            return await update.message.reply_text("📭 Không có phiên sổ nào đang mở.")
        lines = ["📂 *Phiên đang mở*", ""]
        for r in rows:
            code = r.get("source_group_code") or ""
            title = r.get("source_chat_title") or ""
            lines.append(f"• `[{code}]` {title} — phiên `#{r.get('session_id')}`")
        await update.message.reply_text("\n".join(lines), parse_mode=ParseMode.MARKDOWN)

    @auth_required
    async def phien_hom_nay(self, update: Update, context: ContextTypes.DEFAULT_TYPE):
        if not self._super_admin_ok(update.effective_user.username):
            return await update.message.reply_text("❌ Chỉ super admin.")
        rows_ledger = await asyncio.to_thread(ledger_sessions_today_global, None)
        rows_bank = await asyncio.to_thread(bank_sessions_today_global, None)
        if not rows_ledger and not rows_bank:
            return await update.message.reply_text("📭 Hôm nay (giờ VN) chưa có phiên nào.")
        lines = ["📅 *Phiên trong ngày (VN)*", ""]
        if rows_ledger:
            lines.append("*A. Phiên ghi sổ (phien_mo/phien_dong)*")
        for r in rows_ledger:
            code = r.get("source_group_code") or ""
            title = r.get("source_chat_title") or ""
            st = "đang mở" if r.get("is_open") else "đã đóng"
            head = f"• `[{code}]` {title} — {st} `#{(r.get('session_id'))}`"
            lines.append(head + _fmt_phien_hom_nay_totals(r))
        if rows_bank:
            lines.append("")
            lines.append("*B. Phiên ngân hàng (start/close)*")
        for r in rows_bank:
            title = r.get("source_chat_title") or ""
            st = "đang mở" if r.get("is_open") else "đã đóng"
            head = f"• {title} — {st} `#{(r.get('session_id'))}`"
            lines.append(head + _fmt_phien_hom_nay_totals(r))
        await update.message.reply_text("\n".join(lines), parse_mode=ParseMode.MARKDOWN)

    async def _tongket_with_scope(
        self,
        update: Update,
        context: ContextTypes.DEFAULT_TYPE,
        *,
        day: str,
        period_key: str,
        period_label: str,
        from_ts: datetime,
        to_ts: datetime,
    ):
        sid = None
        open_rows = await asyncio.to_thread(ledger_list_open_sessions_global, sid)
        if open_rows:
            parts = [
                f"⚠️ *Chưa thể tổng kết* `{period_label}` — còn *{len(open_rows)}* phiên chưa đóng:",
                "",
            ]
            for r in open_rows:
                code = r.get("source_group_code") or ""
                title = r.get("source_chat_title") or ""
                parts.append(f"• `[{code}]` {title}")
            parts.append("")
            parts.append("Đóng hết phiên ở các nhóm nguồn rồi thử lại.")
            return await update.message.reply_text("\n".join(parts), parse_mode=ParseMode.MARKDOWN)

        rows_ledger, total_ledger = await asyncio.to_thread(ledger_range_global_summary, from_ts, to_ts, sid)
        rows_bank, total_bank = await asyncio.to_thread(bank_range_global_summary, from_ts, to_ts, sid)
        rows = _merge_daily_rows(rows_ledger, rows_bank)
        if not rows:
            return await update.message.reply_text(f"📭 Không có phiên *đã đóng* trong `{period_label}`.")

        total = {
            "total_plus": float((total_ledger or {}).get("total_plus", 0)) + float((total_bank or {}).get("total_plus", 0)),
            "total_minus": float((total_ledger or {}).get("total_minus", 0)) + float((total_bank or {}).get("total_minus", 0)),
            "total_u_plus": float((total_ledger or {}).get("total_u_plus", 0)) + float((total_bank or {}).get("total_u_plus", 0)),
            "total_u_minus": float((total_ledger or {}).get("total_u_minus", 0)) + float((total_bank or {}).get("total_u_minus", 0)),
            "entry_count": int((total_ledger or {}).get("entry_count", 0)) + int((total_bank or {}).get("entry_count", 0)),
            "fee_received": float((total_ledger or {}).get("fee_received", 0)) + float((total_bank or {}).get("fee_received", 0)),
        }
        sessions_detail = sorted(
            [
                *await asyncio.to_thread(ledger_sessions_closed_in_range_detail, from_ts, to_ts, sid),
                *await asyncio.to_thread(bank_sessions_closed_in_range_detail, from_ts, to_ts, sid),
            ],
            key=_session_sort_ts,
        )

        db_user = await self._ensure_user(update)
        issuer_id = int(db_user["id"]) if db_user else None
        issuer_username = update.effective_user.username
        lines = [
            f"📊 *Tổng kết {period_label}*",
            f"🕐 `{datetime.now(VN_TZ).strftime('%d/%m/%Y %H:%M')} (VN)` · 👤 `@{issuer_username or '?'}`",
            "",
            "🏷️ *Theo nhóm (đã đóng trong khoảng):*",
        ]
        grouped: dict[str, dict] = {}
        group_order: list[str] = []
        for s in sessions_detail:
            code = str(s.get("source_group_code") or ("N" + str(s.get("chat_id"))))
            title = str((s.get("source_chat_title") or f"chat:{s.get('chat_id')}"))[:60]
            key = f"{title}::{code}"
            if key not in grouped:
                grouped[key] = {"title": title, "code": code, "items": []}
                group_order.append(key)
            grouped[key]["items"].append(s)

        for key in group_order:
            g = grouped[key]
            lines.append(f"📋 {g['title']} [{g['code']}]")
            for s in g["items"]:
                tp = float(s.get("total_plus") or 0)
                ckv = float(s.get("ckv_percent") or 0)
                net = tp * (100.0 - ckv) / 100.0
                fee = tp - net
                lines.append(
                    f"  => {_fmt_vn_dt(s.get('opened_at'))} - {_fmt_vn_dt(s.get('closed_at'))} "
                    f"(CK: {ckv:.2f}%) {_fmt_vnd(tp)} - {_fmt_vnd(net)} = {_fmt_vnd(fee)}"
                )
            lines.append("")
        lines.append("")
        tong_vao = float(total["total_plus"])
        tien_nhan = float(total["fee_received"])
        tong_sau_ck = tong_vao - tien_nhan
        lines.append(
            "🧾 *TỔNG*\n"
            f"💰 Tổng vào chưa CK `{_fmt_vnd(tong_vao)}`\n"
            f"💸 Tổng vào sau CK `{_fmt_vnd(tong_sau_ck)}`\n"
            f"🏦 Tiền nhận `{_fmt_vnd(tien_nhan)}`"
        )
        text_out = "\n".join(lines)
        if len(text_out) > 3900:
            text_out = text_out[:3850] + "\n… _(rút gọn)_"
        await update.message.reply_text(text_out, parse_mode=ParseMode.MARKDOWN)

        try:
            hid = await asyncio.to_thread(
                ledger_insert_tongket_history,
                day,
                period_key,
                period_label,
                from_ts,
                to_ts,
                update.effective_chat.id,
                issuer_id,
                issuer_username,
                "",
                _totals_for_history(total),
                _per_group_for_history(rows),
                _sessions_for_history(sessions_detail),
            )
        except Exception:
            await update.message.reply_text(
                "❌ Đã gửi bản tổng kết nhưng *không lưu được* lịch sử DB. Kiểm tra DB rồi chạy lại.",
                parse_mode=ParseMode.MARKDOWN,
            )
            return

        prompt_msg = await update.message.reply_text(
            "📝 *Ghi chú tổng kết?*\n"
            f"Lịch sử đã lưu `#{hid}`.\n"
            "• *Reply* đúng tin nhắn này để ghi / sửa ghi chú.\n"
            "• Không cần ghi chú: đợi hết hạn hoặc gõ /bo_qua_ghi_chu.\n"
            f"_(hết hạn sau ~{int(TONGKET_NOTE_TTL_SEC)}s)_",
            parse_mode=ParseMode.MARKDOWN,
        )
        context.chat_data[TONGKET_PENDING_KEY] = {
            "expires": time.monotonic() + TONGKET_NOTE_TTL_SEC,
            "user_id": update.effective_user.id,
            "username": issuer_username,
            "day": day,
            "history_id": hid,
            "prompt_message_id": prompt_msg.message_id if prompt_msg else None,
        }

    @auth_required
    async def tongket_bo_qua_ghi_chu(self, update: Update, context: ContextTypes.DEFAULT_TYPE):
        if not self._super_admin_ok(update.effective_user.username):
            return await update.message.reply_text("❌ Chỉ super admin.")
        p = context.chat_data.get(TONGKET_PENDING_KEY)
        if not p or update.effective_user.id != p.get("user_id"):
            return await update.message.reply_text("⚠️ Không có bước ghi chú dành cho bạn.")
        reply_kw = _reply_kwargs(p.get("prompt_message_id"))
        if p.get("history_id") is None:
            context.chat_data.pop(TONGKET_PENDING_KEY, None)
            return await update.message.reply_text(
                "⚠️ Phiên chờ ghi chú cũ; chạy lại /tongket.",
                **reply_kw,
            )
        if time.monotonic() > float(p.get("expires", 0)):
            hid = p.get("history_id")
            context.chat_data.pop(TONGKET_PENDING_KEY, None)
            tail = f" Lịch sử `#{hid}` đã lưu trước đó." if hid is not None else ""
            return await update.message.reply_text(
                f"⚠️ Đã hết hạn nhập ghi chú.{tail}",
                parse_mode=ParseMode.MARKDOWN,
                **reply_kw,
            )
        hid = int(p["history_id"])
        context.chat_data.pop(TONGKET_PENDING_KEY, None)
        day_show = p["day"]
        await update.message.reply_text(
            f"ℹ️ Giữ lịch sử `#{hid}` (ngày `{day_show}`) *không* ghi chú.",
            parse_mode=ParseMode.MARKDOWN,
            **reply_kw,
        )

    @auth_required
    async def try_consume_tongket_note(self, update: Update, context: ContextTypes.DEFAULT_TYPE) -> bool:
        """Tin nhắn thường (không phải /command): nhận ghi chú nếu đang chờ."""
        chat = update.effective_chat
        if chat.type not in ("group", "supergroup"):
            return False
        p = context.chat_data.get(TONGKET_PENDING_KEY)
        if not p:
            return False
        if update.effective_user.id != p.get("user_id"):
            return False
        reply_kw = _reply_kwargs(p.get("prompt_message_id"))
        if p.get("history_id") is None:
            context.chat_data.pop(TONGKET_PENDING_KEY, None)
            await update.message.reply_text(
                "⚠️ Phiên chờ ghi chú cũ; chạy lại /tongket.",
                **reply_kw,
            )
            return True
        now = time.monotonic()
        if now > float(p.get("expires", 0)):
            hid = p.get("history_id")
            context.chat_data.pop(TONGKET_PENDING_KEY, None)
            tail = f" Lịch sử `#{hid}` đã lưu trước đó." if hid is not None else ""
            await update.message.reply_text(
                f"⚠️ Hết thời gian nhập ghi chú.{tail}",
                parse_mode=ParseMode.MARKDOWN,
                **reply_kw,
            )
            return True
        prompt_mid = p.get("prompt_message_id")
        rtm = update.message.reply_to_message
        if prompt_mid and (not rtm or rtm.message_id != int(prompt_mid)):
            return False
        raw = (update.message.text or "").strip()
        if not raw:
            return True
        note = raw[:TONGKET_NOTE_MAX_LEN]
        hid = int(p["history_id"])
        day_show = p["day"]
        ok = await asyncio.to_thread(ledger_update_tongket_history_note, hid, note)
        context.chat_data.pop(TONGKET_PENDING_KEY, None)
        if not ok:
            await update.message.reply_text(
                "❌ Không cập nhật được ghi chú (không tìm thấy lịch sử).",
                **reply_kw,
            )
            return True
        await update.message.reply_text(
            f"✅ Đã cập nhật ghi chú cho lịch sử `#{hid}` (ngày `{day_show}`).",
            parse_mode=ParseMode.MARKDOWN,
            **reply_kw,
        )
        return True

    @auth_required
    async def tongket(self, update: Update, context: ContextTypes.DEFAULT_TYPE):
        if not self._super_admin_ok(update.effective_user.username):
            return await update.message.reply_text("❌ Chỉ super admin mới xem tổng kết nhóm tổng.")
        day = datetime.now().strftime("%Y-%m-%d")
        if context.args:
            raw = context.args[0].strip()
            try:
                if "/" in raw:
                    day = datetime.strptime(raw, "%d/%m/%Y").strftime("%Y-%m-%d")
                else:
                    day = datetime.strptime(raw, "%Y-%m-%d").strftime("%Y-%m-%d")
            except ValueError:
                return await update.message.reply_text("⚠️ Cú pháp: /tongket [YYYY-MM-DD | DD/MM/YYYY]")
        start = datetime.strptime(day, "%Y-%m-%d").replace(tzinfo=VN_TZ)
        end = start + timedelta(days=1)
        return await self._tongket_with_scope(
            update,
            context,
            day=day,
            period_key=f"day:{day}",
            period_label=f"ngày {day}",
            from_ts=start,
            to_ts=end,
        )

    @auth_required
    async def tongket_homqua(self, update: Update, context: ContextTypes.DEFAULT_TYPE):
        if not self._super_admin_ok(update.effective_user.username):
            return await update.message.reply_text("❌ Chỉ super admin.")
        now = datetime.now(VN_TZ)
        y0 = (now - timedelta(days=1)).replace(hour=0, minute=0, second=0, microsecond=0)
        return await self._tongket_with_scope(
            update,
            context,
            day=y0.strftime("%Y-%m-%d"),
            period_key=f"since-yesterday:{y0.strftime('%Y-%m-%d')}",
            period_label=f"từ hôm qua 00:00 đến {now.strftime('%d/%m %H:%M')}",
            from_ts=y0,
            to_ts=now,
        )

    @auth_required
    async def tongket_ca(self, update: Update, context: ContextTypes.DEFAULT_TYPE):
        if not self._super_admin_ok(update.effective_user.username):
            return await update.message.reply_text("❌ Chỉ super admin.")
        txt = (update.message.text or "").strip()
        m = re.search(r"(\d{1,2}/\d{1,2})\s+(\d{1,2}:\d{2})-(\d{1,2}/\d{1,2})\s+(\d{1,2}:\d{2})", txt)
        if not m:
            return await update.message.reply_text("⚠️ Cú pháp: /tongket_ca 08/04 07:00-09/04 01:00")
        year = datetime.now(VN_TZ).year
        from_ts = datetime.strptime(f"{m.group(1)}/{year} {m.group(2)}", "%d/%m/%Y %H:%M").replace(tzinfo=VN_TZ)
        to_ts = datetime.strptime(f"{m.group(3)}/{year} {m.group(4)}", "%d/%m/%Y %H:%M").replace(tzinfo=VN_TZ)
        if to_ts <= from_ts:
            return await update.message.reply_text("⚠️ Khoảng thời gian không hợp lệ (to phải lớn hơn from).")
        label = f"ca {m.group(1)} {m.group(2)}-{m.group(3)} {m.group(4)}"
        return await self._tongket_with_scope(
            update,
            context,
            day=from_ts.strftime("%Y-%m-%d"),
            period_key=f"ca:{from_ts.strftime('%Y%m%d%H%M')}-{to_ts.strftime('%Y%m%d%H%M')}",
            period_label=label,
            from_ts=from_ts,
            to_ts=to_ts,
        )

    @auth_required
    async def lich_su_tongket(self, update: Update, context: ContextTypes.DEFAULT_TYPE):
        if not self._super_admin_ok(update.effective_user.username):
            return await update.message.reply_text("❌ Chỉ super admin.")
        n = 8
        if context.args:
            try:
                n = int(context.args[0])
            except ValueError:
                return await update.message.reply_text("⚠️ Cú pháp: /lich_su_tongket [số_dòng tối đa 20]")
        n = max(1, min(n, 20))
        hist = await asyncio.to_thread(ledger_tongket_history_list, n)
        if not hist:
            return await update.message.reply_text("📭 Chưa có lịch sử tổng kết.")
        parts = ["📜 Lịch sử tổng kết (mới nhất trước)", ""]
        for h in hist:
            totals = h.get("totals_json") or {}
            if isinstance(totals, str):
                totals = json.loads(totals)
            tp = float(totals.get("total_plus") or 0)
            fee = float(totals.get("fee_received") or 0)
            sau = totals.get("total_after_ck")
            sau_f = float(sau) if sau is not None else (tp - fee)
            at = h.get("summary_at")
            at_s = _fmt_vn_dt(at) if at else "—"
            who = h.get("issued_by_username") or "?"
            note = (h.get("note") or "").strip()
            note_s = (note[:160] + "…") if len(note) > 160 else (note or "(không)")
            day_d = h.get("day_ymd")
            day_s = str(day_d) if day_d is not None else "?"
            parts.append(
                f"#{h['id']} ngày {day_s} · {at_s} · @{who}\n"
                f"  💰 Tổng vào (chưa CK): {_fmt_vnd(tp)}\n"
                f"  📊 Tổng vào sau CK: {_fmt_vnd(sau_f)}\n"
                f"  🏦 Tiền nhận: {_fmt_vnd(fee)}\n"
                f"  📝 Ghi chú: {note_s}"
            )
            parts.append("")
        if parts[-1] == "":
            parts.pop()
        await update.message.reply_text("\n".join(parts))

    @auth_required
    async def xoa_phien(self, update: Update, context: ContextTypes.DEFAULT_TYPE):
        if not self._super_admin_ok(update.effective_user.username):
            return await update.message.reply_text("❌ Chỉ super admin.")
        if not context.args:
            return await update.message.reply_text("⚠️ Cú pháp: /xoa_phien <session_id>\n(xóa phiên ghi sổ + mọi dòng; dùng khi phiên test)")
        try:
            session_id = int(context.args[0])
        except ValueError:
            return await update.message.reply_text("⚠️ session_id phải là số nguyên.")
        ok = await asyncio.to_thread(ledger_delete_session_by_id, session_id)
        if not ok:
            return await update.message.reply_text(f"⚠️ Không có phiên `#{session_id}`.")
        await update.message.reply_text(
            f"✅ Đã xóa phiên `#{session_id}` (và các dòng ghi sổ liên quan).",
            parse_mode=ParseMode.MARKDOWN,
        )

    @auth_required
    async def xoa_tongket(self, update: Update, context: ContextTypes.DEFAULT_TYPE):
        if not self._super_admin_ok(update.effective_user.username):
            return await update.message.reply_text("❌ Chỉ super admin.")
        if not context.args:
            return await self._show_tongket_delete_page_message(update.message, 0)
        try:
            history_id = int(context.args[0])
        except ValueError:
            return await update.message.reply_text("⚠️ history_id phải là số nguyên.")
        ok = await asyncio.to_thread(ledger_delete_tongket_history_by_id, history_id)
        if not ok:
            return await update.message.reply_text(f"⚠️ Không tìm thấy tổng kết `#{history_id}`.")
        await update.message.reply_text(f"✅ Đã xóa lịch sử tổng kết `#{history_id}`.")

    @auth_required
    async def handle_tongket_delete_callback(self, update: Update, context: ContextTypes.DEFAULT_TYPE):
        q = update.callback_query
        if not q or not q.data or not q.data.startswith("tkdel:"):
            return
        await q.answer()
        if not self._super_admin_ok(update.effective_user.username):
            return await q.answer("Chỉ super admin.", show_alert=True)

        parts = q.data.split(":")
        action = parts[1] if len(parts) > 1 else ""

        if action == "page" and len(parts) >= 3:
            try:
                offset = max(0, int(parts[2]))
            except ValueError:
                return await q.answer("Trang không hợp lệ.", show_alert=True)
            text, markup = await self._render_tongket_delete_page(offset=offset)
            return await q.edit_message_text(text, reply_markup=markup)

        if action == "pick" and len(parts) >= 4:
            try:
                history_id = int(parts[2])
                offset = max(0, int(parts[3]))
            except ValueError:
                return await q.answer("Dữ liệu không hợp lệ.", show_alert=True)
            kb = InlineKeyboardMarkup(
                [
                    [
                        InlineKeyboardButton("✅ Xác nhận xóa", callback_data=f"tkdel:confirm:{history_id}:{offset}"),
                        InlineKeyboardButton("↩️ Quay lại", callback_data=f"tkdel:page:{offset}"),
                    ]
                ]
            )
            return await q.edit_message_text(
                f"Bạn chắc chắn muốn xóa tổng kết `#{history_id}`?",
                parse_mode=ParseMode.MARKDOWN,
                reply_markup=kb,
            )

        if action == "confirm" and len(parts) >= 4:
            try:
                history_id = int(parts[2])
                offset = max(0, int(parts[3]))
            except ValueError:
                return await q.answer("Dữ liệu không hợp lệ.", show_alert=True)
            ok = await asyncio.to_thread(ledger_delete_tongket_history_by_id, history_id)
            notice = (
                f"✅ Đã xóa lịch sử tổng kết #{history_id}.\n\n"
                if ok
                else f"⚠️ Không tìm thấy tổng kết #{history_id}.\n\n"
            )
            text, markup = await self._render_tongket_delete_page(offset=offset)
            return await q.edit_message_text(notice + text, reply_markup=markup)


async def try_handle_ledger_multiline(update: Update, context: ContextTypes.DEFAULT_TYPE) -> bool:
    chat = update.effective_chat
    if chat.type not in ("group", "supergroup"):
        return False
    row = await asyncio.to_thread(ledger_get_open_session_row, chat.id)
    if not row:
        return False

    parsed = parse_ledger_message_lines((update.message.text or "").strip())
    if parsed == (None, None):
        return False
    items, errors = parsed
    if errors:
        await update.message.reply_text(
            "⚠️ Dòng không hợp lệ. Chỉ nhận `+số`, `-số`, `u+số`, `u-số`:\n"
            + "\n".join(f"• `{e}`" for e in errors[:15]),
            parse_mode=ParseMode.MARKDOWN,
        )
        return True
    if not items:
        return False

    user = update.effective_user
    if not user or not user.username:
        await update.message.reply_text("⚠️ Cần username Telegram để ghi sổ.")
        return True
    db_user = DB.table("users").where("username", user.username).first()
    if not db_user:
        await update.message.reply_text("⚠️ Bạn chưa được đăng ký trong hệ thống.")
        return True

    sid, totals = await asyncio.to_thread(ledger_apply_entries_atomic, chat.id, db_user["id"], items)
    if sid is None:
        await update.message.reply_text("⚠️ Phiên sổ đã đóng hoặc không tồn tại.")
        return True
    merged = {**row, **totals, "id": sid}
    await update.message.reply_text(
        f"✅ Đã ghi *{len(items)}* dòng.\n\n{format_ledger_summary(merged)}",
        parse_mode=ParseMode.MARKDOWN,
    )
    return True
