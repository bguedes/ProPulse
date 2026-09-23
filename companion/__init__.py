"""Companion: the single host-side process.

It holds key custody (the only code that imports ``keyring``), the visible Playwright form
driver, the Compose wrapper and the token-guarded loopback server. It never imports
LangGraph or a LangChain model client.
"""
