"""Minimal command-line entry point."""

from __future__ import annotations

import argparse
import os

from .agent import Agent
from .core import AgentCore
from .memory import FileMemory
from .providers import EchoModel, OpenAIModel


def build_core(provider: str) -> AgentCore:
    memory = FileMemory(os.getenv("BIGBOX_MEMORY_DIR", "memory/data"))
    model = OpenAIModel() if provider == "openai" else EchoModel()
    core = AgentCore()
    core.register(
        Agent(
            name="assistant",
            instructions="You are a practical personal AI assistant.",
            model=model,
            memory=memory,
        )
    )
    core.register(
        Agent(
            name="researcher",
            instructions="You are a careful research assistant. State uncertainty clearly.",
            model=model,
            memory=memory,
        )
    )
    return core


def main() -> None:
    parser = argparse.ArgumentParser(description="Bigbox personal AI Agent")
    parser.add_argument("prompt", help="Task for the selected agent")
    parser.add_argument("--agent", default="assistant", help="Registered agent name")
    parser.add_argument("--provider", choices=["echo", "openai"], default="echo")
    args = parser.parse_args()
    print(build_core(args.provider).run(args.agent, args.prompt))


if __name__ == "__main__":
    main()

