"""Generate separate thematic NotebookLM pack folders based on DATABASE/channel_families.json."""
import argparse
import json
from pathlib import Path

import pipeline_core as pc


def generate_family_packs(runtime, family_name, prefixes, word_limit=pc.DEFAULT_PACK_WORDS):
    pc.packs(runtime, word_limit, family=family_name, prefixes=prefixes)


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--word-limit", type=int, default=pc.DEFAULT_PACK_WORDS)
    args = parser.parse_args()
    runtime = pc.Runtime(Path(__file__).resolve().parent.parent)
    path = runtime.database_dir / "channel_families.json"
    if not path.is_file():
        parser.error("Créer DATABASE/channel_families.json à partir de channel_families.example.json")
    families = json.loads(path.read_text(encoding="utf-8-sig"))
    for fam_name, prefixes in families.items():
        generate_family_packs(runtime, fam_name, prefixes, word_limit=args.word_limit)


if __name__ == "__main__":
    main()
