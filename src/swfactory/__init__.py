"""swfactory: a method and a CLI to build software with coding agents on Orca."""

from typing import Any


def __getattr__(name: str) -> Any:
    """`__version__` is looked up on first use: `importlib.metadata` costs about 50 ms at import."""
    if name != "__version__":
        raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
    from importlib.metadata import PackageNotFoundError, version

    try:
        return version("swfactory")
    except PackageNotFoundError:  # running from a source tree that is not installed
        return "0.0.0"
