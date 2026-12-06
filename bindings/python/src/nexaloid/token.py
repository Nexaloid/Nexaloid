from typing import Optional


class Token:
    """One token, aligned with the C `NxToken`.

    Hand-written with ``__slots__`` instead of ``@dataclass``: the tokenizer builds
    one of these per token, and a per-instance ``__dict__`` plus a frozen dataclass's
    generated ``__init__`` dominated the binding's cost once the core started running
    at tens of megabytes per second. Equality, hashing, and ``repr`` are preserved so
    tests can compare token lists.
    """

    __slots__ = (
        "text",
        "start_byte",
        "end_byte",
        "start_char",
        "end_char",
        "pos",
        "source",
        "score",
        "flags",
        "script",
    )

    def __init__(
        self,
        text: str,
        start_byte: int,
        end_byte: int,
        start_char: int,
        end_char: int,
        pos: Optional[str],
        source: str,
        score: float,
        flags: int = 0,
        script: int = 0,
    ) -> None:
        self.text = text
        self.start_byte = start_byte
        self.end_byte = end_byte
        self.start_char = start_char
        self.end_char = end_char
        self.pos = pos
        self.source = source
        self.score = score
        self.flags = flags
        self.script = script

    @property
    def script_name(self) -> str:
        """Writing system of the token's first cluster, e.g. ``Han`` or ``Latin``.

        Resolved through the core's UCD table so it matches the script ids the
        encoder and the plugin ABI use.
        """
        from .tokenizer import _script_name  # local import: tokenizer owns the binding

        return _script_name(self.script)

    def _key(self) -> tuple:
        return (
            self.text,
            self.start_byte,
            self.end_byte,
            self.start_char,
            self.end_char,
            self.pos,
            self.source,
            self.score,
            self.flags,
            self.script,
        )

    def __eq__(self, other: object) -> bool:
        if not isinstance(other, Token):
            return NotImplemented
        return self._key() == other._key()

    def __hash__(self) -> int:
        return hash(self._key())

    def __repr__(self) -> str:
        return (
            f"Token(text={self.text!r}, start_byte={self.start_byte}, "
            f"end_byte={self.end_byte}, start_char={self.start_char}, "
            f"end_char={self.end_char}, pos={self.pos!r}, source={self.source!r}, "
            f"score={self.score}, flags={self.flags})"
        )
