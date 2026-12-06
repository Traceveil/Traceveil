try:
    import flask  # noqa: F401
except ModuleNotFoundError as exc:
    if exc.name != "flask":
        raise
    raise ImportError(
        'The Flask integration needs Flask. Install it with: pip install "traceveil-py[flask]"'
    ) from exc

from traceveil.flask.main import FlaskTraceveil, IgnoredPath

__all__ = ["FlaskTraceveil", "IgnoredPath"]
