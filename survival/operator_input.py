"""Send a one-time instruction to the current local-plan controller."""
import argparse
import json
from pathlib import Path
from uuid import uuid4


def instruction_reader(path):
    seen = None

    def read():
        nonlocal seen
        try:
            message = json.loads(path.read_text(encoding="utf8"))
        except (FileNotFoundError, json.JSONDecodeError):
            return None
        if not isinstance(message, dict):
            return None
        identifier, text = message.get("id"), message.get("instruction")
        if (not isinstance(identifier, str) or identifier == seen or
                not isinstance(text, str) or not 1 <= len(text.strip()) <= 1000):
            return None
        seen = identifier
        return text.strip()

    return read


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("path", type=Path)
    parser.add_argument("instruction")
    args = parser.parse_args()
    text = args.instruction.strip()
    if not 1 <= len(text) <= 1000:
        parser.error("instruction must be 1 to 1000 characters")
    identifier = uuid4().hex
    args.path.parent.mkdir(parents=True, exist_ok=True)
    temp = args.path.with_name(args.path.name + "." + identifier + ".tmp")
    temp.write_text(json.dumps(dict(id=identifier,instruction=text),ensure_ascii=False),encoding="utf8")
    temp.replace(args.path)


if __name__ == "__main__":
    main()
