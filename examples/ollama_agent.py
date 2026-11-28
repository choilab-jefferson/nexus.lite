#!/usr/bin/env python3
"""stdin -> local Ollama (GPU) -> stdout. Usable as a nexus-lite `cmd` agent.

Usage: echo "prompt" | python3 ollama_agent.py [--model qwen2.5:3b] [--system TEXT]
"""
import argparse, json, os, re, sys, urllib.request


def _default_ollama_host() -> str:
    host = (os.environ.get("OLLAMA_HOST") or "http://127.0.0.1:11434").strip().rstrip("/")
    if "://" not in host:
        host = f"http://{host}"
    return host


def build_body(model, prompt, system, max_tokens, think=False):
    # think=False by default: thinking models would otherwise spend the num_predict
    # budget on reasoning and return an empty answer.
    return {"model": model, "prompt": prompt, "system": system, "stream": False, "think": think,
            "options": {"num_predict": max_tokens, "temperature": 0.3}}


def extract_answer(resp):
    out = re.sub(r"<think>.*?</think>", "", resp.get("response") or "", flags=re.S).strip()
    if out:
        return out
    thinking = (resp.get("thinking") or "").strip()
    if thinking:  # never return silently empty when the model only produced thinking
        return thinking
    raise ValueError("model returned an empty response (raise --max-tokens?)")


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("--model", default="gemma4:12b")
    ap.add_argument("--system", default="")
    ap.add_argument("--host", default=_default_ollama_host())
    ap.add_argument("--max-tokens", type=int, default=600)
    ap.add_argument("--think", action="store_true", help="enable model thinking (off by default)")
    a = ap.parse_args()

    body = build_body(a.model, sys.stdin.read(), a.system, a.max_tokens, a.think)
    req = urllib.request.Request(a.host.rstrip("/") + "/api/generate", json.dumps(body).encode(),
                                 {"Content-Type": "application/json"})
    try:
        print(extract_answer(json.load(urllib.request.urlopen(req, timeout=600))))
    except Exception as e:
        print(f"ollama_agent error: {e}", file=sys.stderr)
        sys.exit(1)
