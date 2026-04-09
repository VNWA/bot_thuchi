"""
Stub tương thích: kiến trúc 2 bot không còn singleton “nhóm tổng” trong DB.
"""


def invalidate_summary_chat_cache() -> None:
    """Không còn cache chat_id nhóm tổng; giữ hàm để tránh lỗi import cũ."""
    return None
