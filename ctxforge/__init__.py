"""ctxforge: query-aware, token-budgeted context packing for LLMs."""

__version__ = "0.2.0"

__all__ = ["Forge", "PackOutput", "RankConfig", "Resolution", "__version__"]

# Lazy re-exports (PEP 562): keeps ``import ctxforge`` cheap and avoids import
# cycles (render/api import ``__version__`` from this package).
_LAZY = {
    "Forge": ".api",
    "PackOutput": ".api",
    "RankConfig": ".rank",
    "Resolution": ".models",
}


def __getattr__(name: str):
    mod = _LAZY.get(name)
    if mod is None:
        raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
    from importlib import import_module

    value = getattr(import_module(mod, __name__), name)
    globals()[name] = value
    return value


def __dir__() -> list[str]:
    return sorted(set(globals()) | set(__all__))
