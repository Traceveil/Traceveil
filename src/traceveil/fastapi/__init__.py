try:
    import fastapi  # noqa: F401
except ModuleNotFoundError as exc:
    if exc.name != "fastapi":
        raise
    raise ImportError(
        'The FastAPI integration needs FastAPI. Install it with: pip install "traceveil-py[fastapi]"'
    ) from exc

from traceveil.fastapi.main import FastAPITraceveil, IgnoredPath

__all__ = ["FastAPITraceveil", "IgnoredPath"]
