"""Reviewed against Console pricing; never guess access from an ID suffix."""

DEFAULT = "opencode/deepseek-v4.1-flash-free"
LEVELS = ("none", "minimal", "low", "medium", "high", "xhigh", "max")
MODELS = {
    DEFAULT: ("low", "high", "max"),
    "opencode/muse-ember-1.1-free": LEVELS[1:],
    "opencode/nemotron-3.5-super-vl-free": LEVELS[:-1],
    "opencode/nemotron-3.5-lightning-free": (),
    "opencode/hy4-flash-free": ("none", "high"),
    "opencode/mimo-v2.6-flash-free": (),
    "opencode/flint-v1.1-free": (),
    "opencode/iceman-free": (),
    "opencode/subq-savant-1.4-free": ("low", "high", "max"),
    "opencode/big-pickle": (),
}


def available(values):
    return [name for name in MODELS if name in values]


def effort(requested, choices):
    if requested not in (None, "default", *LEVELS):
        raise ValueError("OpenWing: unknown reasoning effort")
    if not choices:
        return None
    if requested in choices:
        return requested
    if requested in LEVELS[1:]:
        supported = [x for x in LEVELS[1:] if x in choices]
        if supported:
            lower = [x for x in supported if LEVELS.index(x) <= LEVELS.index(requested)]
            if lower:
                return lower[-1]
    if "default" in choices:
        return "default"
    raise ValueError("OpenWing: no compatible reasoning effort")
