from typing import Literal

Operation = Literal[
    "goto",
    "click",
    "fill",
    "select",
    "press",
    "wait",
    "eval",
    "field_state",
    "check",
    "scroll",
    "hover",
    "back",
    "reload",
]
MapMode = Literal["find", "trace", "impact", "unresolved", "context"]
