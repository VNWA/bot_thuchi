from __future__ import annotations

from telegram.error import BadRequest
from telegram import InlineKeyboardButton, InlineKeyboardMarkup, Update
from telegram.ext import ContextTypes

from database.models import DB
from utils import SUPER_ADMIN, auth_required, is_super_admin

USER_FLOW_KEY = "user_mgmt_flow"


def _clean_username(raw: str) -> str:
    return raw.strip().lstrip("@")


def _is_env_super(username: str | None) -> bool:
    return bool(username and SUPER_ADMIN and username.lower() == SUPER_ADMIN.lower())


def _is_db_super(username: str | None) -> bool:
    return bool(username and DB.table("super_admins").where("username", username).exists())


def _is_admin_or_higher(username: str | None) -> bool:
    return bool(
        username
        and (
            _is_env_super(username)
            or _is_db_super(username)
            or DB.table("admins").where("username", username).exists()
        )
    )


def _role_of(username: str | None) -> str:
    if _is_env_super(username):
        return "env_super_admin"
    if _is_db_super(username):
        return "super_admin"
    if username and DB.table("admins").where("username", username).exists():
        return "admin"
    return "none"


def _menu_keyboard(role: str) -> InlineKeyboardMarkup:
    rows = [
        [InlineKeyboardButton("➕ Them user", callback_data="um:add")],
        [InlineKeyboardButton("➖ Xoa user", callback_data="um:delete")],
        [InlineKeyboardButton("📋 Danh sach user", callback_data="um:list_users")],
    ]
    if role in ("super_admin", "env_super_admin"):
        rows.append([InlineKeyboardButton("🛠 Sua role user", callback_data="um:edit_role")])
        rows.append([InlineKeyboardButton("📋 Danh sach admin", callback_data="um:list_admins")])
        rows.append([InlineKeyboardButton("📋 Danh sach super admin", callback_data="um:list_supers")])
    rows.append([InlineKeyboardButton("❌ Dong", callback_data="um:close")])
    return InlineKeyboardMarkup(rows)


class User:
    @staticmethod
    async def _safe_edit(query, text: str, reply_markup: InlineKeyboardMarkup | None = None, parse_mode=None):
        try:
            return await query.edit_message_text(text, reply_markup=reply_markup, parse_mode=parse_mode)
        except BadRequest as e:
            if "Message is not modified" in str(e):
                await query.answer("Khong co thay doi moi.")
                return None
            raise

    @auth_required
    async def show_user_menu(self, update: Update, context: ContextTypes.DEFAULT_TYPE):
        username = update.effective_user.username if update.effective_user else None
        role = _role_of(username)
        if role == "none":
            return await update.message.reply_text("❌ Chi admin/super admin moi duoc dung /lenh_user.")
        context.user_data.pop(USER_FLOW_KEY, None)
        await update.message.reply_text(
            "👥 Quan ly user - chon chuc nang:",
            reply_markup=_menu_keyboard(role),
        )

    async def handle_menu_callback(self, update: Update, context: ContextTypes.DEFAULT_TYPE):
        query = update.callback_query
        if not query or not query.data.startswith("um:"):
            return
        await query.answer()
        username = update.effective_user.username if update.effective_user else None
        role = _role_of(username)
        if role == "none":
            return await self._safe_edit(query, "❌ Ban khong co quyen.")

        action = query.data.split(":", 1)[1]
        if action == "close":
            context.user_data.pop(USER_FLOW_KEY, None)
            return await self._safe_edit(query, "✅ Da dong menu user.")

        if action == "list_users":
            return await self._safe_edit(query, self._render_users_list(), reply_markup=_menu_keyboard(role))
        if action == "list_admins":
            if role not in ("super_admin", "env_super_admin"):
                return await query.answer("Khong co quyen.", show_alert=True)
            return await self._safe_edit(query, self._render_admins_list(), reply_markup=_menu_keyboard(role))
        if action == "list_supers":
            if role not in ("super_admin", "env_super_admin"):
                return await query.answer("Khong co quyen.", show_alert=True)
            return await self._safe_edit(query, self._render_supers_list(), reply_markup=_menu_keyboard(role))

        if action == "add":
            prompt_msg = await query.message.reply_text(
                "Nhap username can them (vi du: @abc).\nVui long *reply truc tiep* tin nhan nay.",
                parse_mode="Markdown",
            )
            context.user_data[USER_FLOW_KEY] = {
                "step": "await_add_username",
                "role": role,
                "prompt_message_id": prompt_msg.message_id if prompt_msg else None,
            }
            return await query.answer("Da bat che do them user.")

        if action == "delete":
            msg = "Nhap username can xoa (vi du: @abc)."
            if role == "admin":
                msg += "\n(Admin chi xoa duoc user do minh tao.)"
            msg += "\nVui long *reply truc tiep* tin nhan nay."
            prompt_msg = await query.message.reply_text(msg, parse_mode="Markdown")
            context.user_data[USER_FLOW_KEY] = {
                "step": "await_delete_username",
                "role": role,
                "prompt_message_id": prompt_msg.message_id if prompt_msg else None,
            }
            return await query.answer("Da bat che do xoa user.")

        if action == "edit_role":
            if role not in ("super_admin", "env_super_admin"):
                return await query.answer("Khong co quyen.", show_alert=True)
            prompt_msg = await query.message.reply_text(
                "Nhap username can sua role (vi du: @abc).\nVui long *reply truc tiep* tin nhan nay.",
                parse_mode="Markdown",
            )
            context.user_data[USER_FLOW_KEY] = {
                "step": "await_edit_role_username",
                "role": role,
                "prompt_message_id": prompt_msg.message_id if prompt_msg else None,
            }
            return await query.answer("Da bat che do sua role.")

    @auth_required
    async def handle_user_input(self, update: Update, context: ContextTypes.DEFAULT_TYPE) -> bool:
        flow = context.user_data.get(USER_FLOW_KEY)
        if not flow:
            return False
        username = update.effective_user.username if update.effective_user else None
        role = _role_of(username)
        if role == "none":
            context.user_data.pop(USER_FLOW_KEY, None)
            await update.message.reply_text("❌ Ban khong con quyen thao tac user manager.")
            return True

        text = (update.message.text or "").strip()
        if not text:
            return True

        step = flow.get("step")
        prompt_id = flow.get("prompt_message_id")
        if step in ("await_add_username", "await_delete_username", "await_edit_role_username") and prompt_id:
            reply_to = update.message.reply_to_message
            if not reply_to or int(reply_to.message_id) != int(prompt_id):
                await update.message.reply_text(
                    "↩️ Hay reply dung tin nhan bot dang hoi de tiep tuc thao tac user."
                )
                return True

        if step == "await_add_username":
            target = _clean_username(text)
            if not target:
                await update.message.reply_text("⚠️ Username khong hop le, nhap lai.")
                return True
            if DB.table("users").where("username", target).exists():
                await update.message.reply_text(f"⚠️ @{target} da ton tai.")
                return True
            flow["new_username"] = target
            flow["step"] = "await_add_role"
            if role == "env_super_admin":
                kb = InlineKeyboardMarkup(
                    [
                        [InlineKeyboardButton("user", callback_data="um:role:user")],
                        [InlineKeyboardButton("admin", callback_data="um:role:admin")],
                        [InlineKeyboardButton("super_admin", callback_data="um:role:super_admin")],
                    ]
                )
            else:
                kb = InlineKeyboardMarkup(
                    [
                        [InlineKeyboardButton("user", callback_data="um:role:user")],
                        [InlineKeyboardButton("admin", callback_data="um:role:admin")],
                    ]
                )
            await update.message.reply_text(f"Chon role cho @{target}:", reply_markup=kb)
            return True

        if step == "await_delete_username":
            target = _clean_username(text)
            if not target:
                await update.message.reply_text("⚠️ Username khong hop le, nhap lai.")
                return True
            result = self._delete_user_with_policy(
                actor=username or "",
                actor_role=role,
                target=target,
            )
            context.user_data.pop(USER_FLOW_KEY, None)
            await update.message.reply_text(result, reply_markup=_menu_keyboard(role))
            return True

        if step == "await_edit_role_username":
            if role not in ("super_admin", "env_super_admin"):
                context.user_data.pop(USER_FLOW_KEY, None)
                await update.message.reply_text("❌ Chi super admin moi duoc sua role.")
                return True
            target = _clean_username(text)
            if not target:
                await update.message.reply_text("⚠️ Username khong hop le, nhap lai.")
                return True
            if SUPER_ADMIN and target.lower() == SUPER_ADMIN.lower():
                context.user_data.pop(USER_FLOW_KEY, None)
                await update.message.reply_text("❌ Khong duoc sua role SUPER_ADMIN trong .env.")
                return True
            if not DB.table("users").where("username", target).exists():
                await update.message.reply_text(f"⚠️ Khong tim thay @{target}.")
                return True
            flow["edit_target_username"] = target
            flow["step"] = "await_edit_role_pick"
            if role == "env_super_admin":
                kb = InlineKeyboardMarkup(
                    [
                        [InlineKeyboardButton("user", callback_data="um:role:user")],
                        [InlineKeyboardButton("admin", callback_data="um:role:admin")],
                        [InlineKeyboardButton("super_admin", callback_data="um:role:super_admin")],
                    ]
                )
            else:
                kb = InlineKeyboardMarkup(
                    [
                        [InlineKeyboardButton("user", callback_data="um:role:user")],
                        [InlineKeyboardButton("admin", callback_data="um:role:admin")],
                    ]
                )
            await update.message.reply_text(f"Chon role moi cho @{target}:", reply_markup=kb)
            return True

        return False

    async def handle_role_callback(self, update: Update, context: ContextTypes.DEFAULT_TYPE):
        query = update.callback_query
        if not query or not query.data.startswith("um:role:"):
            return
        await query.answer()
        flow = context.user_data.get(USER_FLOW_KEY)
        if not flow or flow.get("step") not in ("await_add_role", "await_edit_role_pick"):
            return await query.answer("Khong co thao tac them user dang cho.", show_alert=True)

        actor = update.effective_user.username if update.effective_user else None
        role = _role_of(actor)
        is_edit = flow.get("step") == "await_edit_role_pick"
        target = flow.get("edit_target_username") if is_edit else flow.get("new_username")
        if not target:
            context.user_data.pop(USER_FLOW_KEY, None)
            return await self._safe_edit(query, "⚠️ Thieu thong tin, huy thao tac.")

        picked_role = query.data.split(":")[-1]
        if picked_role == "super_admin" and role != "env_super_admin":
            context.user_data.pop(USER_FLOW_KEY, None)
            return await self._safe_edit(
                query,
                "❌ Ban khong co quyen tao super admin. Chi SUPER_ADMIN trong .env duoc phep."
            )

        if (not is_edit) and DB.table("users").where("username", target).exists():
            context.user_data.pop(USER_FLOW_KEY, None)
            return await self._safe_edit(query, f"⚠️ @{target} da ton tai.")

        if not is_edit:
            DB.table("users").insert({"username": target})
            DB.table("user_creators").insert(
                {"username": target, "created_by": actor or "", "created_role": role}
            )

        # Reset roles first, then apply new role.
        DB.table("super_admins").where("username", target).delete()
        DB.table("admins").where("username", target).delete()
        if picked_role in ("admin", "super_admin"):
            DB.table("admins").insert({"username": target})
        if picked_role == "super_admin":
            DB.table("super_admins").insert({"username": target})

        context.user_data.pop(USER_FLOW_KEY, None)
        if is_edit:
            await self._safe_edit(
                query,
                f"✅ Da cap nhat role cho @{target} -> `{picked_role}`.",
                parse_mode="Markdown",
            )
        else:
            await self._safe_edit(
                query,
                f"✅ Da them @{target} voi role `{picked_role}`.",
                parse_mode="Markdown",
            )

    def _render_users_list(self) -> str:
        users = DB.table("users").get()
        if not users:
            return "📭 Chua co user nao."
        lines = ["📋 Danh sach user (tat ca trong DB):"]
        for u in users:
            un = u.get("username")
            if un:
                lines.append(f"- @{un}")
        return "\n".join(lines)

    def _render_admins_list(self) -> str:
        admins = DB.table("admins").get()
        if not admins:
            return "📭 Chua co admin nao."
        lines = ["📋 Danh sach admin (tat ca trong DB):"]
        for a in admins:
            un = a.get("username")
            if un:
                lines.append(f"- @{un}")
        return "\n".join(lines)

    def _render_supers_list(self) -> str:
        supers = DB.table("super_admins").get()
        lines = ["📋 Danh sach super admin:"]
        if SUPER_ADMIN:
            lines.append(f"- @{SUPER_ADMIN} (.env, cao nhat)")
        seen = {SUPER_ADMIN.lower()} if SUPER_ADMIN else set()
        for s in supers:
            un = s.get("username")
            if un and un.lower() not in seen:
                lines.append(f"- @{un}")
        if len(lines) == 1:
            lines.append("(chua co)")
        return "\n".join(lines)

    def _delete_user_with_policy(self, actor: str, actor_role: str, target: str) -> str:
        if SUPER_ADMIN and target.lower() == SUPER_ADMIN.lower():
            return "❌ Khong duoc xoa SUPER_ADMIN trong .env."

        u = DB.table("users").where("username", target).first()
        if not u:
            return f"⚠️ Khong tim thay @{target}."

        if actor_role == "admin":
            creator = DB.table("user_creators").where("username", target).first()
            if not creator or (creator.get("created_by") or "").lower() != actor.lower():
                made_by = (creator or {}).get("created_by") or "khong ro"
                return f"❌ Admin chi xoa duoc user do minh tao. @{target} duoc tao boi: @{made_by}."

        if DB.table("sessions").where("user_id", u["id"]).count() > 0:
            return f"⚠️ Khong the xoa @{target}: da co sessions."
        if DB.table("transactions").where("user_id", u["id"]).count() > 0:
            return f"⚠️ Khong the xoa @{target}: da co transactions."

        if actor_role != "env_super_admin" and DB.table("super_admins").where("username", target).exists():
            return "❌ Chi SUPER_ADMIN trong .env moi duoc xoa super admin."

        DB.table("super_admins").where("username", target).delete()
        DB.table("admins").where("username", target).delete()
        DB.table("user_creators").where("username", target).delete()
        DB.table("users").where("username", target).delete()
        return f"✅ Da xoa @{target}."
