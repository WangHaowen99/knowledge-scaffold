"""Print the SQL that points the DA knowledge pipeline (platform knowledge service) at the kb-suite model endpoint.

The service reads its models from settings(key='providers') at start-up, so ./kbsuite.sh up-dap
runs this once the schema exists and before the service starts:

    python3 providers.py | docker compose exec -T dap-postgres psql -U deepanalyze -d deepanalyze

Reads KBS_LLM_BASE_URL, KBS_LLM_API_KEY and optionally DA_KB_CHAT_MODEL,
DA_KB_EMBED_MODEL from the environment. The SQL goes to stdout only (the key
never appears on a command line). DA's vector column is fixed at 1024 dimensions.
"""

from __future__ import annotations

import json
import logging
import os
import sys


class MissingSettings(RuntimeError):
    pass


def provider_sql(env=None) -> str:
    env = os.environ if env is None else env
    base = (env.get("KBS_LLM_BASE_URL") or "").rstrip("/")
    key = env.get("KBS_LLM_API_KEY", "")
    if not base or not key:
        raise MissingSettings("KBS_LLM_BASE_URL and KBS_LLM_API_KEY must be set")
    chat = env.get("DA_KB_CHAT_MODEL", "qwen-plus")
    embed = env.get("DA_KB_EMBED_MODEL", "text-embedding-v4")
    value = {
        "providers": [
            {"id": "main-llm", "name": "main-llm", "type": "openai-compatible", "endpoint": base, "apiKey": key,
             "model": chat, "maxTokens": 0, "supportsToolUse": True, "enabled": True},
            {"id": "remote-embedding", "name": "remote-embedding", "type": "openai-compatible", "endpoint": base,
             "apiKey": key, "model": embed, "supportsToolUse": False, "enabled": True, "dimension": 1024},
        ],
        "defaults": {"main": "main-llm", "summarizer": "main-llm", "embedding": "remote-embedding", "vlm": "",
                     "tts": "", "image_gen": "", "video_gen": "", "music_gen": "", "audio_transcribe": "",
                     "video_understand": ""},
    }
    literal = json.dumps(value, ensure_ascii=False).replace("'", "''")
    return ("INSERT INTO settings (key, value) VALUES ('providers', '" + literal + "'::jsonb)\n"
            "ON CONFLICT (key) DO UPDATE SET value = EXCLUDED.value;")


if __name__ == "__main__":
    try:
        sql = provider_sql()
    except MissingSettings as exc:
        sys.exit(str(exc))
    # the SQL is this script's output, handed to psql through the pipe
    output = logging.Logger("providers.sql", logging.INFO)
    output.addHandler(logging.StreamHandler(sys.stdout))
    output.info(sql)
