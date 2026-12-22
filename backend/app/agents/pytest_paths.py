"""Top-level imports which project code must not replace when pytest starts."""

# The host and Docker can run different Python versions. Include startup modules,
# pytest's own packages and its conditional dependencies on supported platforms.
_RESERVED = frozenset({
    "pytest", "_pytest", "pytest_asyncio", "pluggy", "py", "iniconfig", "packaging",
    "colorama", "pygments", "tomli", "exceptiongroup", "sitecustomize", "usercustomize",
})


def shadows_pytest(entry: str) -> bool:
    name, _, suffix = entry.casefold().partition(".")
    return name in _RESERVED and (not suffix or suffix in {"py", "pyc", "pyd", "so"}
                                  or suffix.endswith((".so", ".pyd")))
