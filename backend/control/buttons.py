"""Translate timestamped digital input into configured actions."""
from __future__ import annotations

from dataclasses import dataclass


@dataclass
class ButtonState:
    down_at: float | None = None
    last_click: float | None = None
    long_fired: bool = False
    blocked: bool = False


class Buttons:
    def __init__(self, bindings, double_click_ms, long_press_ms):
        self.bindings = bindings
        self.double_click = double_click_ms / 1000
        self.long_press = long_press_ms / 1000
        self.state = {}
        self.reset()

    def reset(self):
        self.state = {name: ButtonState(blocked=True) for name in self.bindings}

    def update(self, values, now):
        for name, binding in self.bindings.items():
            state = self.state[name]
            down = values[name]
            if state.blocked:
                state.blocked = down
                continue
            if down and state.down_at is None:
                state.down_at = now
                state.long_fired = False
                if "press" in binding:
                    yield binding["press"]
            if state.down_at is None:
                continue
            if "long_press" in binding and not state.long_fired and now - state.down_at >= self.long_press:
                state.long_fired = True
                state.last_click = None
                yield binding["long_press"]
            if not down:
                if not state.long_fired and "double_click" in binding:
                    if state.last_click is not None and now - state.last_click <= self.double_click:
                        state.last_click = None
                        yield binding["double_click"]
                    else:
                        state.last_click = now
                state.down_at = None
