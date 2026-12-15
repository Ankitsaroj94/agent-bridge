#!/usr/bin/env python3
"""Kept for compatibility: same as `agent-bridge hooks install` / `agent-bridge hooks remove`."""

import sys

from agent_bridge.hooks_setup import apply

if __name__ == "__main__":
    apply(remove="--remove" in sys.argv)
