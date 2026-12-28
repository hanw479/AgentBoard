"""Optional owner-authored voice_examples on one existing member profile.

The host resolves the exact member ID and keeps personality and style authoritative.
An omitted key preserves existing data on edit. Validate an explicit replacement
before saving it. An empty object clears only this field. No memory is involved.
"""

SITUATIONS = ("casual", "disagree", "game_loss", "complex")
MAX_PER_SITUATION = 2
MAX_EXAMPLE_CHARS = 60


def validate_voice_examples(value):
    """Return a fresh JSON object of single-line replies, in the owner's order."""
    if not isinstance(value, dict):
        raise ValueError("voice_examples 应为按情境分组的对象")
    result = {}
    for situation, lines in value.items():
        if situation not in SITUATIONS:
            raise ValueError("voice_examples 含未知情境")
        if not isinstance(lines, list) or not 1 <= len(lines) <= MAX_PER_SITUATION:
            raise ValueError(f"{situation} 需要 1 至 {MAX_PER_SITUATION} 条例句")
        replies = []
        for line in lines:
            if (not isinstance(line, str) or len(line) > MAX_EXAMPLE_CHARS
                    or not line.isprintable() or not line.strip()):
                raise ValueError(f"{situation} 例句须为 1 至 {MAX_EXAMPLE_CHARS} 个可打印字符")
            text = " ".join(line.split())
            if text in replies:
                raise ValueError(f"{situation} 例句重复")
            replies.append(text)
        result[situation] = replies
    return result


def select_voice_examples(profile, situation):
    """Project only this speaker's matching replies for compile_voice_prompt.

    The host supplies the situation from visible facts, separately from the
    prompt's task (private, free, game_dialogue, ...). Never infer a game result.
    """
    if not isinstance(profile, dict) or situation not in SITUATIONS:
        return ()
    try:
        examples = validate_voice_examples(profile.get("voice_examples", {}))
    except ValueError:
        # Invalid optional data must not interrupt generation or alter the card.
        return ()
    return tuple(examples.get(situation, ()))
