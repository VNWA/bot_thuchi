"""
Khoi chay bot (legacy): nen dung 2 tien trinh rieng de tranh timeout / xung dot.

  python bot_thu_chi.py
  python bot_tong_ket.py

File nay in huong dan; co the xoa sau.
"""

import os
import sys


def main():
    here = os.path.dirname(os.path.abspath(__file__))
    print(
        "Chay 2 bot trong 2 terminal (hoac systemd service rieng):\n"
        f"  {sys.executable} {os.path.join(here, 'bot_thu_chi.py')}\n"
        f"  {sys.executable} {os.path.join(here, 'bot_tong_ket.py')}\n"
        "\nCan BOT_THU_CHI_TOKEN va BOT_TONG_KET_TOKEN trong .env."
    )
    sys.exit(0)


if __name__ == "__main__":
    main()
