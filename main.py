"""Точка входа для Bothost (автоопределение главного файла)."""
from __future__ import annotations

import asyncio

from bot.main import main

if __name__ == "__main__":
    try:
        asyncio.run(main())
    except KeyboardInterrupt:
        pass
