"""Local Streamlit dashboard helpers for smart-wallet research artifacts.

The dashboard layer is intentionally local/read-only: it loads CSV/JSON/Markdown
reports already written by the research pipeline and never reaches authenticated
endpoints or execution/paper trading modules.
"""

__all__ = [
    "smart_wallet_loaders",
    "smart_wallet_metrics",
    "smart_wallet_components",
]
