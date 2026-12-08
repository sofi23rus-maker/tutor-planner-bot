"""Start the tutor planner. Configuration is loaded only during explicit startup."""
import asyncio
import sys
from pathlib import Path

# Support both `python -m bot.main` and `python bot/main.py`.
if __package__ in (None, ''):
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from bot.application import run


if __name__ == "__main__":
    asyncio.run(run())
