"""Chat with the agent in the terminal, with every tool call shown.

    .\\.venv\\Scripts\\python.exe -m shopassist.cli --customer 1
"""
import argparse
import json
import os

from dotenv import load_dotenv

from .agent import Agent, Conversation
from .db import make_engine, make_session_factory
from .llm import GeminiClient
from .tools import ToolContext


def main() -> None:
    load_dotenv()
    ap = argparse.ArgumentParser()
    ap.add_argument("--customer", type=int, default=1, help="customer id to sign in as (1 or 2 have demo orders)")
    ap.add_argument("--quiet", action="store_true", help="hide tool calls")
    args = ap.parse_args()

    llm = GeminiClient(os.getenv("GEMINI_API_KEY", ""), os.getenv("GEMINI_MODEL", "gemini-2.5-flash"))
    agent = Agent(llm)
    conv = Conversation(customer_id=args.customer)
    Session = make_session_factory(make_engine())
    print(f"ShopAssist ({llm.model}), signed in as customer #{args.customer}. Type 'exit' to quit.\n")

    while True:
        try:
            text = input("you > ").strip()
        except (EOFError, KeyboardInterrupt):
            break
        if text.lower() in ("exit", "quit"):
            break
        if not text:
            continue
        with Session() as s:
            for e in agent.run(conv, text, ToolContext(session=s, customer_id=args.customer)):
                if e["type"] == "tool_call" and not args.quiet:
                    print(f"   · {e['name']}({json.dumps(e['args'], ensure_ascii=False)})")
                elif e["type"] == "tool_result" and not args.quiet and not e["ok"]:
                    print(f"     ✗ {e['result'].get('error')}")
                elif e["type"] in ("message", "error"):
                    print(f"bot > {e.get('text') or e.get('message')}")
                elif e["type"] == "done" and not args.quiet:
                    print(f"   ({e['latency_ms']} ms, {e['llm_calls']} LLM calls)\n")


if __name__ == "__main__":
    main()
